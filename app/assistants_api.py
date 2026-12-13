"""Wires assistant keys, the activity log and the MCP endpoint into the FastAPI app.

server.py calls `install_assistants(app, <server module>)` once at import time.
Spec: docs/specs/assistants.md.
"""

from __future__ import annotations

import json
import time
from types import ModuleType
from typing import Any, Optional
from urllib.parse import parse_qsl, urlsplit

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

try:
    import agent_setup
    from assistants import Actor, ActivityLog, KeyStore, KeyStoreError, current_actor, parse_bearer
    from mcp_server import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, McpServer
except ImportError:  # pragma: no cover - package-style import
    from app import agent_setup
    from app.assistants import Actor, ActivityLog, KeyStore, KeyStoreError, current_actor, parse_bearer
    from app.mcp_server import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, McpServer

# Routes a key may never reach over REST, even a valid Script key: key management, the audit
# log, settings (they hold third-party API tokens) and the data backup (contains settings).
KEYED_DENY_PREFIXES = ("/api/assistants", "/api/activity", "/api/settings", "/api/backup")


class _Ctx:
    keys: KeyStore
    activity: ActivityLog
    mcp: McpServer


def _err(status: int, detail: str, headers: Optional[dict[str, str]] = None) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def authenticate(ctx: _Ctx, header: Optional[str], expected_type: str) -> tuple[Optional[dict[str, Any]], Optional[JSONResponse]]:
    """Return (key record, None) or (None, error response)."""
    www = {"WWW-Authenticate": 'Bearer realm="holodisc"'}
    secret = parse_bearer(header)
    if secret is None:
        return None, _err(401, "Missing Authorization: Bearer <key>", www)
    rec = ctx.keys.verify(secret) if secret else None
    if rec is None:
        return None, _err(401, "Invalid key", {"WWW-Authenticate": 'Bearer realm="holodisc", error="invalid_token"'})
    if rec.get("revoked"):
        return None, _err(401, "Key has been revoked", {"WWW-Authenticate": 'Bearer realm="holodisc", error="invalid_token"'})
    if rec.get("type") != expected_type:
        kind = "an Assistant (MCP) key; use it at /mcp" if rec.get("type") == "mcp" else "a Script (REST) key; use it on /api"
        return None, _err(403, f"This is {kind}")
    ctx.keys.touch(rec["id"])
    return rec, None


class KeyedRestMiddleware:
    """Pure ASGI middleware for /api/*.

    - No Authorization header: the web UI. Passes through unchanged (no auth exists today);
      DELETE requests are recorded in the activity log as destructive UI actions.
    - Authorization header present: must be a valid, unrevoked Script (rest) key, else 401/403.
      Key management, activity, settings and backup routes are refused (403). The call is
      logged with the key, and endpoints see the key via `current_actor` (burn gating).
    """

    def __init__(self, app: Any, ctx: _Ctx):
        self.app = app
        self.ctx = ctx

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/api" or path.startswith("/api/")):
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET")
        auth = None
        for k, v in scope.get("headers") or []:
            if k == b"authorization":
                val = v.decode("latin-1")
                # Only Bearer headers are key requests; e.g. proxy Basic auth passes through as a UI call.
                if val.strip().lower().startswith("bearer "):
                    auth = val
                break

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
            err = _err(403, "Keys cannot access this route; use the HoloDisc web UI")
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
            self.ctx.activity.append(
                source="rest", key_id=rec["id"], key_name=rec.get("name"), tool=f"{method} {path}", args=qs,
                result="ok" if st < 400 else "error", error=None if st < 400 else f"HTTP {st}",
                job_id=actor.job_ids[-1] if actor.job_ids else None,
                destructive=actor.destructive or method == "DELETE",
                duration_ms=int((time.monotonic() - t0) * 1000),
            )


def _mcp_url(srv: ModuleType, request: Request) -> str:
    return srv._resolve_public_origin(request) + "/mcp"


def install_assistants(app: FastAPI, srv: ModuleType) -> _Ctx:
    ctx = _Ctx()
    ctx.keys = KeyStore(srv.DATA_DIR / "assistants.json")
    ctx.activity = ActivityLog(srv.DATA_DIR / "activity.jsonl")
    ctx.mcp = McpServer(srv, ctx.activity, version=str(app.version))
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

    # ── key management (web UI only; keyed requests are refused by the middleware) ──

    @app.get("/api/assistants")
    async def api_list_assistant_keys(request: Request) -> dict[str, Any]:
        return {"keys": ctx.keys.list(), "mcp_url": _mcp_url(srv, request)}

    @app.post("/api/assistants", status_code=201)
    async def api_create_assistant_key(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        if payload.get("may_burn"):
            raise HTTPException(status_code=400, detail="Keys cannot be allowed to burn. Burns are requested by the assistant and approved by you in Studio.")
        agent = payload.get("agent", agent_setup.DEFAULT_AGENT)
        if agent not in agent_setup.AGENT_IDS:
            raise HTTPException(status_code=400, detail=f"Unknown agent. Use one of: {', '.join(agent_setup.AGENT_IDS)}")
        rec, secret = _keystore_call(ctx.keys.create, payload.get("name"), payload.get("where", ""), payload.get("type", "mcp"))
        url = _mcp_url(srv, request)
        origin = url[: -len("/mcp")]
        ctx.activity.append(source="ui", tool="assistants.create", args={"key": rec["display"], "name": rec["name"], "type": rec["type"]})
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
        ctx.activity.append(source="ui", tool="assistants.update", args={"key": rec["display"], **{k: payload[k] for k in payload if k in ("name", "may_burn")}})
        return {"key": rec}

    @app.post("/api/assistants/{key_id}/revoke")
    async def api_revoke_assistant_key(key_id: str) -> dict[str, Any]:
        rec = _keystore_call(ctx.keys.revoke, key_id)
        ctx.activity.append(source="ui", tool="assistants.revoke", args={"key": rec["display"], "name": rec["name"]})
        return {"key": rec}

    @app.delete("/api/assistants/{key_id}")
    async def api_delete_assistant_key(key_id: str) -> dict[str, Any]:
        rec = KeyStore.public(_keystore_call(ctx.keys.get, key_id))
        _keystore_call(ctx.keys.delete, key_id)
        ctx.activity.append(source="ui", tool="assistants.delete", args={"key": rec["display"], "name": rec["name"]})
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

    # ── MCP (streamable HTTP, stateless, JSON responses) ──

    @app.post("/mcp")
    async def mcp_post(request: Request) -> Response:
        origin = request.headers.get("origin")
        if origin:
            # DNS-rebinding guard (spec MUST): a browser page may only call us from our own origin.
            o = urlsplit(origin)
            host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
            if o.netloc != host:
                return _err(403, "Origin not allowed")
        rec, err = authenticate(ctx, request.headers.get("authorization"), "mcp")
        if err is not None:
            return err
        assert rec is not None
        pv = request.headers.get("mcp-protocol-version")
        if pv and pv not in SUPPORTED_PROTOCOL_VERSIONS:
            return _err(400, f"Unsupported MCP-Protocol-Version {pv}; supported: {', '.join(SUPPORTED_PROTOCOL_VERSIONS)}")
        try:
            body = json.loads(await request.body() or b"null")
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status_code=400)
        actor = Actor(source="mcp", key=rec)
        token = current_actor.set(actor)
        try:
            if isinstance(body, list):  # JSON-RPC batch (2025-03-26 clients)
                if not body:
                    return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}, status_code=400)
                replies = [r for r in [await ctx.mcp.handle_message(m, actor) for m in body] if r is not None]
                return JSONResponse(replies) if replies else Response(status_code=202)
            reply = await ctx.mcp.handle_message(body, actor)
        finally:
            current_actor.reset(token)
        if reply is None:
            return Response(status_code=202)
        return JSONResponse(reply)

    @app.get("/mcp")
    @app.delete("/mcp")
    async def mcp_other() -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    return ctx


__all__ = ["install_assistants", "LATEST_PROTOCOL_VERSION"]
