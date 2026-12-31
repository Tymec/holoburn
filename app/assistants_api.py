"""Wires assistant keys, the activity log and the MCP endpoint into the FastAPI app.

server.py calls `install_assistants(app, <server module>)` once at import time.
Spec: docs/specs/assistants.md.
"""

from __future__ import annotations

import asyncio
import functools
import json
import time
import weakref
from types import ModuleType
from typing import Any, Optional
from urllib.parse import parse_qsl, urlsplit

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

try:
    import agent_setup
    import key_scope
    from assistants import (MAY_BURN_REMOVED, BURN_NOTE_MAX, BURN_REASON_MAX, Actor, ActivityLog, BurnRequestStore, KeyStore, KeyStoreError,
                            current_actor, parse_bearer, summarize_args)
    from mcp_burn import BURN_ENGINES, _output_meta, build_burn_tools, request_burn
    import mcp_session
    from mcp_session import CallContext, SessionStore, Transport, current_call, current_transport
    from mcp_tools import current_origin
    from mcp_server import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, McpServer, _job_summary, call_endpoint
except ImportError:  # pragma: no cover - package-style import
    from app import agent_setup, key_scope
    from app.assistants import (MAY_BURN_REMOVED, BURN_NOTE_MAX, BURN_REASON_MAX, Actor, ActivityLog, BurnRequestStore, KeyStore,
                                KeyStoreError, current_actor, parse_bearer, summarize_args)
    from app.mcp_burn import BURN_ENGINES, _output_meta, build_burn_tools, request_burn
    from app import mcp_session
    from app.mcp_session import CallContext, SessionStore, Transport, current_call, current_transport
    from app.mcp_tools import current_origin
    from app.mcp_server import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, McpServer, _job_summary, call_endpoint

# Routes a key may never reach over REST, even a valid Script key: key management, the audit
# log, settings (they hold third-party API tokens) and the data backup (contains settings).
KEYED_DENY_PREFIXES = ("/api/assistants", "/api/activity", "/api/settings", "/api/backup", "/api/render-worker", "/api/burn-helper", "/api/site-auth", "/api/ai/test")
# Activity entries of keyed reads: a repeat of the same read within this time is not logged again, and only this much of
# the query is kept.
READ_REPEAT_S = 600
READ_QUERY_MAX = 200
# /mcp request body cap (M4.5): base64 uploads are <= 8 MiB decoded (~11.2 MB encoded) plus JSON-RPC overhead.
MCP_BODY_MAX = 12 * 1024 * 1024
# Bodies over 1 MiB (base64 uploads) are read and handled at most 2 at a time (RAM); a third waits
# up to 10 s for a slot, then gets 503.
MCP_BIG_BODY = 1024 * 1024
MCP_BIG_BODY_SLOTS = 2
MCP_BIG_BODY_WAIT_S = 10.0

_big_body_sems: "weakref.WeakKeyDictionary[Any, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _big_body_semaphore() -> asyncio.Semaphore:
    """Per event loop, so test clients with their own loops work."""
    loop = asyncio.get_running_loop()
    sem = _big_body_sems.get(loop)
    if sem is None:
        sem = _big_body_sems[loop] = asyncio.Semaphore(MCP_BIG_BODY_SLOTS)
    return sem


class _Ctx:
    keys: KeyStore
    activity: ActivityLog
    mcp: McpServer
    burns: BurnRequestStore
    sessions: SessionStore
    approve_burn: Any  # functools.partial(approve_burn, srv, ctx)
    approve_eject: Any  # functools.partial(approve_eject, srv, ctx)


def _err(status: int, detail: str, headers: Optional[dict[str, str]] = None) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def authenticate(ctx: _Ctx, header: Optional[str], expected_type: str) -> tuple[Optional[dict[str, Any]], Optional[JSONResponse]]:
    """Return (key record, None) or (None, error response)."""
    www = {"WWW-Authenticate": 'Bearer realm="holoburn"'}
    secret = parse_bearer(header)
    if secret is None:
        return None, _err(401, "Missing Authorization: Bearer <key>", www)
    rec = ctx.keys.verify(secret) if secret else None
    if rec is None:
        return None, _err(401, "Invalid key", {"WWW-Authenticate": 'Bearer realm="holoburn", error="invalid_token"'})
    if rec.get("revoked"):
        return None, _err(401, "Key has been revoked", {"WWW-Authenticate": 'Bearer realm="holoburn", error="invalid_token"'})
    if rec.get("type") != expected_type:
        kind = "an Assistant (MCP) key; use it at /mcp" if rec.get("type") == "mcp" else "a Script (REST) key; use it on /api"
        return None, _err(403, f"This is {kind}")
    ctx.keys.touch(rec["id"])
    return rec, None


def bearer_header(scope: dict[str, Any]) -> Optional[str]:
    """The request's Authorization header when it is a key request, else None.

    Only Bearer headers are key requests; e.g. proxy Basic auth passes through as a UI call. The site
    password gate (site_auth.py) uses this same test, so a request it admits for its key is never
    handled as a UI call here.
    """
    for k, v in scope.get("headers") or []:
        if k == b"authorization":
            val = v.decode("latin-1")
            return val if val.strip().lower().startswith("bearer ") else None
    return None


class KeyedRestMiddleware:
    """Pure ASGI middleware for /api/*.

    - No Authorization header: the web UI. Passes through unchanged (a site password, when set, is
      checked before this by SiteAuthMiddleware);
      DELETE requests are recorded in the activity log as destructive UI actions.
    - Authorization header present: must be a valid, unrevoked Script (rest) key, else 401/403.
      Key management, activity, settings and backup routes are refused (403). The call is
      logged with the key, and endpoints see the key via `current_actor` (burn gating).
    """

    def __init__(self, app: Any, ctx: _Ctx):
        self.app = app
        self.ctx = ctx
        self._last_read: dict[str, tuple[Any, float]] = {}  # key id -> the last logged read and when

    def _log_read(self, key_id: str, method: str, sig: Any) -> bool:
        """Whether to log this call: scripts poll, and one entry for a run of the same read is enough (as for MCP)."""
        if method not in ("GET", "HEAD"):
            self._last_read.pop(key_id, None)
            return True
        prev, now = self._last_read.get(key_id), time.monotonic()
        if prev is not None and prev[0] == sig and now - prev[1] < READ_REPEAT_S:
            return False
        self._last_read[key_id] = (sig, now)
        return True

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/api" or path.startswith("/api/")):
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET")
        auth = bearer_header(scope)

        status_box = {"status": 500}

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status_box["status"] = message["status"]
            await send(message)

        if auth is None:
            await self.app(scope, receive, send_wrapper if method == "DELETE" else send)
            if method == "DELETE" and not path.startswith("/api/assistants"):
                st = status_box["status"]
                self.ctx.activity.append(source="ui", tool=f"DELETE {path}", result="ok" if st < 400 else "error",
                                         error=None if st < 400 else f"HTTP {st}", destructive=True)
            return

        rec, err = authenticate(self.ctx, auth, "rest")
        if err is None and any(path == p or path.startswith(p + "/") for p in KEYED_DENY_PREFIXES):
            err = _err(403, "Keys cannot access this route; use the HoloBurn web UI")
            self.ctx.activity.append(source="rest", key_id=rec["id"], key_name=rec.get("name"), tool=f"{method} {path}",
                                     result="error", error="Keys cannot access this route", destructive=False)
        if err is None and not key_scope.rest_allowed(self.ctx, scope, rec):
            detail = "This key is read-only: it can only read (GET requests)"
            self.ctx.activity.append(source="rest", key_id=rec["id"], key_name=rec.get("name"), tool=f"{method} {path}",
                                     result="error", error=detail, destructive=False)
            err = _err(403, detail)
        if err is not None:
            await err(scope, receive, send)
            return
        assert rec is not None
        actor = Actor(source="rest", key=rec)
        token = current_actor.set(actor)
        t0 = time.monotonic()
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            current_actor.reset(token)
            st = status_box["status"]
            qs = dict(parse_qsl((scope.get("query_string") or b"").decode("latin-1")))
            if self._log_read(rec["id"], method, (method, path, scope.get("query_string"), st)):
                args = summarize_args(qs)
                if method in ("GET", "HEAD") and len(json.dumps(args, ensure_ascii=False)) > READ_QUERY_MAX:
                    args = {"_truncated": json.dumps(args, ensure_ascii=False)[:READ_QUERY_MAX] + "…"}
                self.ctx.activity.append(
                    source="rest", key_id=rec["id"], key_name=rec.get("name"), tool=f"{method} {path}", args=args,
                    result="ok" if st < 400 else "error", error=None if st < 400 else f"HTTP {st}",
                    job_id=actor.job_ids[-1] if actor.job_ids else None,
                    destructive=actor.destructive or method == "DELETE",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )


# ───────────────────────── burn approval (HoloBurn and agent form) ─────────────────────────


def _drive_job_active(srv: ModuleType) -> bool:
    return any(j.uses_drive and j.status in ("queued", "running") for j in list(srv.JOBS.values()))


async def _wait_for_drive_probe(srv: ModuleType, timeout_s: float = 20.0) -> None:
    if not srv.DRIVE_LOCK.locked() or _drive_job_active(srv):
        return

    async def _wait() -> None:
        async with srv.DRIVE_LOCK:
            pass

    try:
        await asyncio.wait_for(_wait(), timeout_s)
    except asyncio.TimeoutError:
        pass  # still locked: reported as busy by the caller


async def approve_burn(srv: ModuleType, ctx: "_Ctx", req: dict[str, Any], *, via: str, source: str, pin_ok: bool = False) -> tuple[int, dict[str, Any]]:
    """Start an approved burn request. `req` is the record `begin_approve` returned (status "starting").

    Returns (200, {request, job}) or (409, {detail, request}). The HoloBurn route calls it with
    via="studio", source="ui"; burn_iso's confirmation form with via="elicitation", source="mcp".
    `pin_ok`: the caller checked the Burn PIN. Without it, an approval is refused while a PIN is set.
    Never leaves the request in "starting".
    """
    try:
        return await _approve_burn(srv, ctx, req, via=via, source=source, pin_ok=pin_ok)
    except BaseException:
        # Never leave a request stuck in "starting" (it would never expire or be decided).
        cur = ctx.burns.get(req["id"])
        if cur is not None and cur["status"] == "starting":
            ctx.burns.finish_retry(req["id"], "Approval was interrupted; try again")
        raise


async def _approve_burn(srv: ModuleType, ctx: "_Ctx", req: dict[str, Any], *, via: str, source: str, pin_ok: bool) -> tuple[int, dict[str, Any]]:
    rid = req["id"]
    log_args = {"request_id": rid, "iso": req["iso_name"], "speed": req["speed"], "engine": req["engine"], "via": via}

    def log(error: Optional[str] = None, job_id: Optional[str] = None) -> None:
        ctx.activity.append(source=source, tool="burn_request.approve", key_id=req["key_id"], key_name=req["key_name"],
                            args=log_args, result="error" if error else "ok", error=error, job_id=job_id,
                            destructive=error is None, request_id=rid, via=via if via != "studio" else None)

    def refused(detail: str, pub: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        log(error=detail)
        return 409, {"detail": detail, "request": pub}

    if srv.app.state.site_auth.store.pin_set and not pin_ok:  # e.g. the PIN was set while the agent's form was open
        detail = "The Burn PIN is needed: approve this burn in HoloBurn"
        return refused(detail, ctx.burns.finish_retry(rid, detail))
    # POST /api/burn skips its media guardrail check whenever DRIVE_LOCK is held, and the UI
    # path then queues behind the running job. An approved burn must never skip that check, so
    # first let a short drive probe (HoloBurn's own live drive check) finish; a queued or
    # running drive job is refused below. From here on there is no await before the endpoint's
    # own `DRIVE_LOCK.locked()` test, so neither the lock nor the checked ISO can change in between.
    await _wait_for_drive_probe(srv)
    # The key must still be active: a revoked or deleted key's request is denied, never burned.
    try:
        rec: Optional[dict[str, Any]] = ctx.keys.get(req["key_id"])
    except KeyStoreError:
        rec = None
    if rec is None or rec.get("revoked"):
        return refused("Key revoked", ctx.burns.finish_denied(rid, "key revoked", via=via))
    if rec.get("scope") == "read":
        return refused("Key is Read Only now", ctx.burns.finish_denied(rid, "key is Read Only now", via=via))
    # Approval is immutable: the owner approves exactly this file.
    try:
        iso_path = srv._resolve_iso(req["iso_id"])
        st = iso_path.stat()
        same = str(iso_path) == req["iso_path"] and st.st_size == req["size_bytes"] and st.st_mtime_ns == req["mtime_ns"]
    except (HTTPException, OSError):
        same = False
    if not same:
        reason = "ISO changed or deleted since the request"
        return refused(reason, ctx.burns.finish_denied(rid, reason, via=via))
    try:
        if srv.DRIVE_LOCK.locked() or _drive_job_active(srv):
            raise HTTPException(status_code=409, detail="Drive is busy with another job; approve again when it is free")
        # A queued or running job that writes this ISO (generator, in-place Mixtape splice,
        # calibrate-random) could change it under the burn. POST /api/burn checks this too.
        srv._refuse_if_iso_written(iso_path)
        named = {"named_disc": req["named_disc"]} if req.get("named_disc") else {}
        actor = Actor(source=req["source"], key=rec, approved_burn={"request_id": rid, "iso_id": req["iso_id"], **named, **({"pin_ok": True} if pin_ok else {})})
        token = current_actor.set(actor)
        try:
            # Looked up at call time (tests monkeypatch srv.burn_iso). The job-start hook attributes
            # the job to the requesting key, so no separate "job:burn" UI entry is written.
            job = await call_endpoint(srv.burn_iso, item_id=req["iso_id"], speed=int(req["speed"]), engine=req["engine"],
                                      dummy=False, eject_after=bool(req["eject_after"]), force_override=False,
                                      **({"disc": str(req["disc"])} if req.get("disc") else {}))
        finally:
            current_actor.reset(token)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail, default=str)
        return refused(detail, ctx.burns.finish_retry(rid, detail))
    except Exception as exc:
        detail = f"Could not start the burn ({type(exc).__name__})"
        return refused(detail, ctx.burns.finish_retry(rid, detail))
    job_sum = _job_summary(job)
    pub = ctx.burns.finish_approved(rid, job_sum["job_id"], via=via)
    log(job_id=job_sum["job_id"])
    return 200, {"request": pub, "job": job_sum}


async def approve_eject(srv: ModuleType, ctx: "_Ctx", req: dict[str, Any], *, via: str, source: str) -> tuple[int, dict[str, Any]]:
    """Run an approved eject request (kind "eject"; `req` is the record `begin_approve` returned).

    Returns (200, {request, result}) or (409, {detail, request}). Same approve path as a burn: HoloBurn's route
    (via="studio", source="ui") or the agent's form (via="elicitation", source="mcp"). No Burn PIN: it writes
    nothing. The request is one-use (begin_approve) and never left in "starting".
    """
    try:
        return await _approve_eject(srv, ctx, req, via=via, source=source)
    except BaseException:
        cur = ctx.burns.get(req["id"])
        if cur is not None and cur["status"] == "starting":
            ctx.burns.finish_retry(req["id"], "Approval was interrupted; try again")
        raise


async def _approve_eject(srv: ModuleType, ctx: "_Ctx", req: dict[str, Any], *, via: str, source: str) -> tuple[int, dict[str, Any]]:
    rid = req["id"]

    def log(error: Optional[str] = None) -> None:
        ctx.activity.append(source=source, tool="burn_request.approve", key_id=req["key_id"], key_name=req["key_name"],
                            args={"request_id": rid, "kind": "eject", "via": via}, result="error" if error else "ok",
                            error=error, request_id=rid, via=via if via != "studio" else None)

    def refused(detail: str, pub: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        log(error=detail)
        return 409, {"detail": detail, "request": pub}

    await _wait_for_drive_probe(srv)  # a short drive probe (HoloBurn's own live check) is no reason to refuse
    try:
        rec: Optional[dict[str, Any]] = ctx.keys.get(req["key_id"])
    except KeyStoreError:
        rec = None
    if rec is None or rec.get("revoked"):
        return refused("Key revoked", ctx.burns.finish_denied(rid, "key revoked", via=via))
    if rec.get("scope") == "read":
        return refused("Key is Read Only now", ctx.burns.finish_denied(rid, "key is Read Only now", via=via))
    try:
        # Checked again here, with no await before the endpoint's own DRIVE_LOCK test, which holds the lock
        # for the eject itself: a burn or calibration that started since the request is never interrupted.
        busy = srv.drive_busy_reason()
        if busy:
            raise HTTPException(status_code=409, detail=busy)
        actor = Actor(source=req["source"], key=rec, approved_eject={"request_id": rid})
        token = current_actor.set(actor)
        try:
            res = await call_endpoint(srv.drive_tray, action="eject")
        finally:
            current_actor.reset(token)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail, default=str)
        return refused(detail, ctx.burns.finish_retry(rid, detail))
    except Exception as exc:
        detail = f"Could not eject the tray ({type(exc).__name__})"
        return refused(detail, ctx.burns.finish_retry(rid, detail))
    result = {"ok": bool(res.get("ok")), "output": str(res.get("output") or "")[:300], "tray": res.get("tray")}
    if not result["ok"]:
        detail = f"The eject command failed: {result['output'] or 'no output'}"
        return refused(detail, ctx.burns.finish_retry(rid, detail))
    pub = ctx.burns.finish_approved(rid, None, via=via, result=result)
    log()
    return 200, {"request": pub, "result": result}


# ───────────────────────── /mcp transport helpers (M4.6 §11.1) ─────────────────────────

_DONE = object()  # put in a call's outbox when its handler task finishes


def _sse(msg: Any) -> str:
    return "event: message\ndata: " + json.dumps(msg, ensure_ascii=False, separators=(",", ":"), default=str) + "\n\n"


def _progress_token(body: dict[str, Any]) -> Any:
    params = body.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    tok = meta.get("progressToken") if isinstance(meta, dict) else None
    return tok if isinstance(tok, (str, int)) and not isinstance(tok, bool) else None


def _origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    # DNS-rebinding guard (spec MUST): a browser page may only call us from our own origin.
    o = urlsplit(origin)
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    return o.netloc == host


async def _mcp_call_upgradeable(ctx: "_Ctx", body: dict[str, Any], actor: Actor, session: Any) -> Response:
    """Run a tools/call that may ask the user (§11.1.2): plain JSON unless the handler sends a request first,
    then an SSE stream carrying the request(s), keepalives and finally the reply."""
    rpc_id = body.get("id")
    call = CallContext(store=ctx.sessions, session=session, rpc_id=rpc_id, progress_token=_progress_token(body))
    session.calls[rpc_id] = call
    ctoken = current_call.set(call)
    try:
        task = asyncio.create_task(ctx.mcp.handle_message(body, actor))  # copies the contextvars
    finally:
        current_call.reset(ctoken)

    def _finished(t: asyncio.Task) -> None:
        if not t.cancelled():
            t.exception()  # retrieve it: never "exception was never retrieved"
        if session.calls.get(rpc_id) is call:
            session.calls.pop(rpc_id, None)
        try:
            call.outbox.put_nowait(_DONE)
        except asyncio.QueueFull:
            pass  # the stream also notices task.done() on its next keepalive

    task.add_done_callback(_finished)
    try:
        first = await call.outbox.get()
    except BaseException:
        call.gone.set()  # this request was cancelled before anything was sent: let the task wind down
        raise
    if first is _DONE:
        reply = task.result()
        return JSONResponse(reply) if reply is not None else Response(status_code=202)

    async def gen():
        t0 = time.monotonic()
        try:
            yield _sse(first)
            while True:
                try:
                    msg = await asyncio.wait_for(call.outbox.get(), mcp_session.SSE_KEEPALIVE_S)
                except asyncio.TimeoutError:
                    if task.done() and call.outbox.empty():
                        break
                    if call.progress_token is not None:
                        yield _sse({"jsonrpc": "2.0", "method": "notifications/progress", "params": {
                            "progressToken": call.progress_token, "progress": round(time.monotonic() - t0, 3),
                            "message": "Waiting for the user's answer" if call.waiting else "Working"}})
                    else:
                        yield ": keepalive\n\n"
                    continue
                if msg is _DONE:
                    break
                yield _sse(msg)
            try:
                reply = task.result()
            except Exception:
                reply = {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32603, "message": "Internal error"}}
            if reply is not None:
                yield _sse(reply)
        finally:
            if not task.done():
                # The client went away mid-call. Never cancel the task: it must finish its bookkeeping
                # (hand the burn request to HoloBurn, write the Activity entry). An open form
                # resolves as "client gone".
                call.gone.set()
            if session.calls.get(rpc_id) is call:
                session.calls.pop(rpc_id, None)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _mcp_url(srv: ModuleType, request: Request) -> str:
    return srv._resolve_public_origin(request) + "/mcp"


def install_assistants(app: FastAPI, srv: ModuleType) -> _Ctx:
    ctx = _Ctx()
    ctx.keys = KeyStore(srv.DATA_DIR / "assistants.json")
    ctx.activity = ActivityLog(srv.DATA_DIR / "activity.jsonl")
    ctx.mcp = McpServer(srv, ctx.activity, version=str(app.version))

    def _log_expired(req: dict[str, Any]) -> None:
        ctx.activity.append(source="system", tool="burn_request.expire", key_id=req["key_id"], key_name=req["key_name"],
                            args={"request_id": req["id"], "iso": req["iso_name"]}, request_id=req["id"])

    ctx.burns = BurnRequestStore(on_expire=_log_expired)
    ctx.sessions = SessionStore()
    ctx.approve_burn = functools.partial(approve_burn, srv, ctx)
    ctx.approve_eject = functools.partial(approve_eject, srv, ctx)
    ctx.mcp.tools.update(build_burn_tools(srv, ctx))
    app.state.assistants = ctx

    # ── job hook: attribute jobs to the key that started them; log UI-started jobs ──
    def _on_job_start(job: Any) -> None:
        destructive = job.kind == "burn" and not (job.meta or {}).get("dummy")
        actor = current_actor.get()
        if actor is not None:
            actor.job_ids.append(job.id)
            actor.destructive = actor.destructive or destructive
            return
        ctx.activity.append(source="ui", tool=f"job:{job.kind}", args={"title": job.title}, job_id=job.id, destructive=destructive)

    srv.JOB_START_HOOKS.append(_on_job_start)

    app.add_middleware(KeyedRestMiddleware, ctx=ctx)

    def _keystore_call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except KeyStoreError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail)

    def deny_open_requests(key_id: str, reason: str) -> None:
        # Before drop_key: a form that closes with its session hands a pending request to HoloBurn.
        for r in ctx.burns.deny_for_key(key_id, reason):
            ctx.activity.append(source="ui", tool="burn_request.deny", key_id=r["key_id"], key_name=r["key_name"],
                                args={"request_id": r["id"], "reason": reason}, request_id=r["id"])

    # ── key management (web UI only; keyed requests are refused by the middleware) ──

    @app.get("/api/assistants")
    async def api_list_assistant_keys(request: Request) -> dict[str, Any]:
        return {"keys": ctx.keys.list(), "mcp_url": _mcp_url(srv, request)}

    @app.post("/api/assistants", status_code=201)
    async def api_create_assistant_key(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        if payload.get("may_burn"):
            raise HTTPException(status_code=400, detail=MAY_BURN_REMOVED)
        agent = payload.get("agent", agent_setup.DEFAULT_AGENT)
        agent = agent_setup.AGENT_ALIASES.get(agent, agent) if isinstance(agent, str) else agent
        if agent not in agent_setup.AGENT_IDS:
            raise HTTPException(status_code=400, detail=f"Unknown agent. Use one of: {', '.join(agent_setup.AGENT_IDS)}")
        rec, secret = _keystore_call(ctx.keys.create, payload.get("name"), payload.get("where", ""), payload.get("type", "mcp"), payload.get("scope", "full"))
        url = _mcp_url(srv, request)
        origin = url[: -len("/mcp")]
        ctx.activity.append(source="ui", tool="assistants.create", args={"prefix": rec["display"], "name": rec["name"], "type": rec["type"], "scope": rec["scope"]})
        out: dict[str, Any] = {"key": rec, "secret": secret, "mcp_url": url}
        if rec["type"] == "mcp":
            setups = agent_setup.build_setups(url, secret)
            out["setups"] = setups
            out["setup"] = next(b for b in setups if b["agent"] == agent)
            out["setup_command"] = setups[0]["text"]
        else:
            block = agent_setup.build_rest_block(origin, secret)
            out["setups"] = [block]
            out["setup"] = block
            out["setup_command"] = block["text"]
        return out

    @app.patch("/api/assistants/{key_id}")
    async def api_update_assistant_key(key_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        rec = _keystore_call(ctx.keys.update, key_id, payload)
        if payload.get("scope") == "read":
            deny_open_requests(key_id, "key is Read Only now")
            ctx.sessions.drop_key(key_id)  # end open sessions and forms started with full access
        ctx.activity.append(source="ui", tool="assistants.update", args={"prefix": rec["display"], "name": rec["name"], **({"scope": rec["scope"]} if "scope" in payload else {})})
        return {"key": rec}

    @app.post("/api/assistants/{key_id}/revoke")
    async def api_revoke_assistant_key(key_id: str) -> dict[str, Any]:
        rec = _keystore_call(ctx.keys.revoke, key_id)
        deny_open_requests(key_id, "key revoked")
        ctx.sessions.drop_key(key_id)  # hygiene: every POST re-authenticates the key anyway
        ctx.activity.append(source="ui", tool="assistants.revoke", args={"prefix": rec["display"], "name": rec["name"]})
        return {"key": rec}

    @app.delete("/api/assistants/{key_id}")
    async def api_delete_assistant_key(key_id: str) -> dict[str, Any]:
        rec = KeyStore.public(_keystore_call(ctx.keys.get, key_id))
        _keystore_call(ctx.keys.delete, key_id)
        ctx.activity.append(source="ui", tool="assistants.delete", args={"prefix": rec["display"], "name": rec["name"]})
        return {"ok": True}

    @app.get("/api/activity")
    async def api_activity(
        key: Optional[str] = None,
        tool: Optional[str] = None,
        source: Optional[str] = None,
        destructive: Optional[bool] = None,
        limit: int = 50,
        before: Optional[float] = None,
    ) -> dict[str, Any]:
        res = ctx.activity.query(key=key or None, tool=tool or None, source=source or None, limit=limit, before=before, destructive=destructive)
        # Facets for the filter dropdowns: all keys (incl. revoked) and the tool names in use.
        res["keys"] = [{"id": k["id"], "name": k["name"], "display": k["display"], "revoked": k["revoked"]} for k in ctx.keys.list()]
        res["tools"] = sorted(ctx.mcp.tools)
        return res

    # ── MCP (streamable HTTP: JSON responses, sessions, SSE only while asking the user; §11.1) ──

    @app.post("/mcp")
    async def mcp_post(request: Request) -> Response:
        if not _origin_ok(request):
            return _err(403, "Origin not allowed")
        cl = request.headers.get("content-length", "")
        if cl.strip().isdigit() and int(cl) > MCP_BODY_MAX:
            return _err(413, f"Request body too large (max {MCP_BODY_MAX // (1024 * 1024)} MiB); pass big files by url")
        rec, err = authenticate(ctx, request.headers.get("authorization"), "mcp")
        if err is not None:
            return err
        assert rec is not None
        pv = request.headers.get("mcp-protocol-version")
        if pv and pv not in SUPPORTED_PROTOCOL_VERSIONS:
            return _err(400, f"Unsupported MCP-Protocol-Version {pv}; supported: {', '.join(SUPPORTED_PROTOCOL_VERSIONS)}")
        ctx.sessions.sweep()
        sid = request.headers.get("mcp-session-id")
        session = ctx.sessions.get(sid, rec["id"])
        sem = _big_body_semaphore()
        held = False

        async def take_slot() -> bool:
            try:
                await asyncio.wait_for(sem.acquire(), MCP_BIG_BODY_WAIT_S)
            except asyncio.TimeoutError:
                return False
            return True

        busy = _err(503, "Busy with other large uploads; retry in a few seconds, or pass big files by url", {"Retry-After": "5"})
        try:
            if cl.strip().isdigit() and int(cl) > MCP_BIG_BODY:
                if not await take_slot():
                    return busy
                held = True
            raw = bytearray()
            async for chunk in request.stream():  # count while reading: Content-Length may be absent (chunked) or wrong
                raw += chunk
                if not held and len(raw) > MCP_BIG_BODY:
                    if not await take_slot():
                        return busy
                    held = True
                if len(raw) > MCP_BODY_MAX:
                    return _err(413, f"Request body too large (max {MCP_BODY_MAX // (1024 * 1024)} MiB); pass big files by url")
            try:
                body = json.loads(raw or b"null")  # json accepts bytearray: no extra copy
            except ValueError:
                return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status_code=400)
            del raw
            # Unknown, expired or another key's session id (a restart drops them all): 404, and the client
            # initializes again. Serving it without a session would leave it without forms until it reconnects.
            if sid and session is None and not (isinstance(body, dict) and body.get("method") == "initialize"):
                return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Session not found"}},
                                    status_code=404)
            actor = Actor(source="mcp", key=rec)
            transport = Transport(store=ctx.sessions, key_id=rec["id"], session=session, can_create=isinstance(body, dict))
            rpc_id = body.get("id") if isinstance(body, dict) else None
            upgradeable = (
                session is not None and session.elicitation and isinstance(body, dict)
                and body.get("method") == "tools/call"
                and isinstance(rpc_id, (str, int)) and not isinstance(rpc_id, bool) and rpc_id not in session.calls
                and "text/event-stream" in request.headers.get("accept", "")
                and not held  # a big body never upgrades: its slot is released when this handler returns
            )
            token = current_actor.set(actor)
            otoken = current_origin.set(srv._resolve_public_origin(request))
            ttoken = current_transport.set(transport)
            try:
                if isinstance(body, list):  # JSON-RPC batch (2025-03-26 clients); never upgrades
                    if not body:
                        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}, status_code=400)
                    replies = [r for r in [await ctx.mcp.handle_message(m, actor) for m in body] if r is not None]
                    return JSONResponse(replies) if replies else Response(status_code=202)
                if upgradeable:
                    return await _mcp_call_upgradeable(ctx, body, actor, session)
                reply = await ctx.mcp.handle_message(body, actor)
            finally:
                current_transport.reset(ttoken)
                current_origin.reset(otoken)
                current_actor.reset(token)
            if reply is None:
                return Response(status_code=202)
            if transport.created is not None:
                return JSONResponse(reply, headers={"Mcp-Session-Id": transport.created.id})
            return JSONResponse(reply)
        finally:
            if held:
                sem.release()

    @app.get("/mcp")
    @app.delete("/mcp")
    async def mcp_other(request: Request) -> Response:
        # GET stays 405: we only send requests on POST streams. DELETE ends the caller's session.
        sid = request.headers.get("mcp-session-id")
        if request.method != "DELETE" or not sid:
            return Response(status_code=405, headers={"Allow": "POST"})
        if not _origin_ok(request):
            return _err(403, "Origin not allowed")
        rec, err = authenticate(ctx, request.headers.get("authorization"), "mcp")
        if err is not None:
            return err
        assert rec is not None
        if not ctx.sessions.drop(sid, rec["id"]):
            return _err(404, "Session not found")
        return Response(status_code=204)

    # ── burn requests (M4.5, spec §10.3): keys request, only the owner in HoloBurn approves ──

    def _job_brief(job_id: Optional[str]) -> Optional[dict[str, Any]]:
        job = srv.JOBS.get(job_id) if job_id else None
        return _job_summary(job.to_dict()) if job is not None else None

    async def _call_burns(fn: Any, *a: Any) -> Any:
        try:
            return await fn(*a)
        except KeyStoreError as exc:  # BurnRequestError included
            raise HTTPException(status_code=exc.status, detail=exc.detail)

    @app.post("/api/burn-requests", status_code=202)
    async def api_create_burn_request(payload: Any = Body(...)) -> dict[str, Any]:
        actor = current_actor.get()
        if actor is None:
            raise HTTPException(status_code=401, detail="A Script (REST) key is required: Authorization: Bearer <key>",
                                headers={"WWW-Authenticate": 'Bearer realm="holoburn"'})
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object")
        unknown = set(payload) - {"iso_id", "speed", "engine", "eject_after", "note"}
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown fields: {', '.join(sorted(unknown))}")
        iso_id = payload.get("iso_id")
        if not isinstance(iso_id, str) or not iso_id or len(iso_id) > 200:
            raise HTTPException(status_code=400, detail="iso_id is required (an output id from GET /api/outputs)")
        speed = payload.get("speed")
        if speed is not None:
            # The upper limit (52 for a CD, 16 otherwise) depends on the image and on the disc in the drive: request_burn
            # checks it after its one drive probe (strict_speed).
            if not isinstance(speed, int) or isinstance(speed, bool) or not 1 <= speed <= 52:
                raise HTTPException(status_code=400, detail="speed must be an integer 1-52 (1-16 unless a CD is burned)")
        engine = payload.get("engine")
        if engine is not None and engine not in BURN_ENGINES:
            raise HTTPException(status_code=400, detail=f"engine must be one of {', '.join(BURN_ENGINES)}")
        eject_after = payload.get("eject_after")
        if eject_after is not None and not isinstance(eject_after, bool):
            raise HTTPException(status_code=400, detail="eject_after must be a boolean")
        note = payload.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > BURN_NOTE_MAX):
            raise HTTPException(status_code=400, detail=f"note must be a string of at most {BURN_NOTE_MAX} characters")
        req = await _call_burns(request_burn, srv, ctx.burns, actor, iso_id, speed, engine, eject_after, note, True)
        return {"request": req}

    @app.get("/api/burn-requests/{request_id}")
    async def api_get_burn_request(request_id: str) -> dict[str, Any]:
        actor = current_actor.get()
        r = ctx.burns.get(request_id)
        if r is None or (actor is not None and r["key_id"] != actor.key_id):  # a key sees only its own
            raise HTTPException(status_code=404, detail="Burn request not found (HoloBurn restarted or it expired); request again")
        out: dict[str, Any] = {"request": BurnRequestStore.public(r)}
        job = _job_brief(r.get("job_id"))
        if job is not None:
            out["job"] = job
        return out

    # UI only from here on: KeyedRestMiddleware refuses every /api/assistants* route to keyed requests.

    @app.get("/api/assistants/burn-requests")
    async def api_list_burn_requests(status: str = "pending", limit: int = 50) -> dict[str, Any]:
        if status not in ("pending", "all"):
            raise HTTPException(status_code=400, detail="status must be 'pending' or 'all'")
        items = ctx.burns.list(status, max(1, min(100, limit)))
        return {"items": items, "pending_count": ctx.burns.pending_count(), "server_time": time.time()}

    @app.post("/api/assistants/burn-requests/{request_id}/approve")
    async def api_approve_burn_request(request_id: str, payload: Any = Body(None)) -> Any:
        cur = ctx.burns.get(request_id)
        pin_ok = False
        is_eject = cur is not None and cur.get("kind") == "eject"  # an eject writes nothing: no Burn PIN
        if cur is not None and cur["status"] == "pending" and not is_eject:  # do not spend a PIN attempt on a request that is gone
            pin_ok = await srv.app.state.site_auth.check_approval_pin(payload.get("pin") if isinstance(payload, dict) else None)
        req = _keystore_call(ctx.burns.begin_approve, request_id)  # 404, or 409 "Request is <status>"
        if req.get("kind") == "eject":
            status, body = await approve_eject(srv, ctx, req, via="studio", source="ui")
        else:
            status, body = await approve_burn(srv, ctx, req, via="studio", source="ui", pin_ok=pin_ok)
        return body if status == 200 else JSONResponse(body, status_code=status)

    @app.post("/api/assistants/burn-requests/{request_id}/deny")
    async def api_deny_burn_request(request_id: str, payload: Any = Body(None)) -> dict[str, Any]:
        reason = payload.get("reason") if isinstance(payload, dict) else None
        if reason is not None and (not isinstance(reason, str) or len(reason) > BURN_REASON_MAX):
            raise HTTPException(status_code=400, detail=f"reason must be a string of at most {BURN_REASON_MAX} characters")
        reason = (reason or "").strip() or None
        pub = _keystore_call(ctx.burns.deny, request_id, reason, via="studio")
        ctx.activity.append(source="ui", tool="burn_request.deny", key_id=pub["key_id"], key_name=pub["key_name"],
                            args={"request_id": pub["id"], "reason": reason}, request_id=pub["id"])
        return {"request": pub}

    return ctx


__all__ = ["install_assistants", "LATEST_PROTOCOL_VERSION"]
