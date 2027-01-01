"""Burn tools for the MCP endpoint (M4.5, docs/specs/assistants.md §10.3; M4.6 §11.2).

A real burn is never started by a key on its own. `burn_iso` with dry_run:false creates a burn
request. When the client can show forms (MCP elicitation), the user confirms it right there and a
yes runs the same approve path as HoloBurn (`ctx.approve_burn`); otherwise, or when the form gets
no answer, the owner approves it in HoloBurn (`POST /api/assistants/burn-requests/{id}/approve`).
Only that approve path can pass the `POST /api/burn` gate. Simulated (laser-off) burns and dry
runs stay free. `install_assistants` registers these tools with
`ctx.mcp.tools.update(build_burn_tools(srv, ctx))`.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Optional

from fastapi import HTTPException

try:
    from assistants import BURN_NOTE_MAX, EJECT_ISO_ID, Actor, BurnRequestError, BurnRequestStore, current_actor
    from mcp_server import Tool, ToolError, _job_summary, call_endpoint
    from bluray import pick_burn_engine
    import audio_cd
    import mcp_session
except ImportError:  # pragma: no cover - package-style import
    from app.assistants import BURN_NOTE_MAX, EJECT_ISO_ID, Actor, BurnRequestError, BurnRequestStore, current_actor
    from app.mcp_server import Tool, ToolError, _job_summary, call_endpoint
    from app.bluray import pick_burn_engine
    from app import audio_cd, mcp_session

BURN_ENGINES = ("auto", "growisofs", "xorriso")
DRIVE_FIELDS = ("device_present", "busy", "message", "media_type", "is_blank", "no_disc", "guardrail",
                "disc_id", "disc_serial", "disc_id_status", "disc_match")
DRY_RUN_NEXT_STEP = "Show this to the user. To burn, call burn_iso with dry_run:false; the owner then approves it in HoloBurn"
REQUEST_NEXT_STEP = (
    "Ask the user to approve the burn in HoloBurn (a prompt appears at the top of the window). "
    "Poll burn_request_status every 15-30 s"
)
NO_ANSWER_NEXT_STEP = "No answer in the agent. The owner can still approve it in HoloBurn; poll burn_request_status"
DISMISSED_NEXT_STEP = ("The confirmation was dismissed in the agent. Nothing is burned unless the owner approves it in "
                       "HoloBurn; poll burn_request_status")
PIN_NEXT_STEP = (
    "Ask the user to approve the burn in HoloBurn with their Burn PIN (a prompt appears at the top of the window). "
    "Never ask for the PIN yourself. Poll burn_request_status every 15-30 s"
)
REFUSED_NEXT_STEP = "Fix it, then approve in HoloBurn"
FORM_OPEN_ERROR = "A burn confirmation is already open in your client; answer it first"
DECLINED_ERROR = "Not burned: the user declined. The request is denied; do not request this burn again unless the user asks."
CONFIRM_TITLE = "Yes, burn this disc now"
CONFIRM_DESCRIPTION = "Choose it and accept to start the burn. Decline, and nothing is burned."
EJECT_NEXT_STEP = (
    "Ask the user to approve the eject in HoloBurn (a prompt appears at the top of the window). "
    "Poll burn_request_status every 15-30 s"
)
EJECT_DISMISSED_NEXT_STEP = ("The confirmation was dismissed in the agent. The tray stays closed unless the owner approves "
                             "it in HoloBurn; poll burn_request_status")
EJECT_DECLINED_ERROR = "Not ejected: the user declined. The request is denied; do not request this eject again unless the user asks."
EJECT_CONFIRM_TITLE = "Yes, eject the tray"
EJECT_CONFIRM_DESCRIPTION = "Choose it and accept to open the tray. Decline, and it stays closed."


CD_CALIBRATION_ID = "__calibration_random_cd__"


def _is_cd_burn(iso_id: str, fmt: Optional[str], drive: Optional[dict[str, Any]] = None) -> bool:
    """True when this burn is a CD one: a CD image, the CD calibration image, or a CD in the drive (as the REST burn decides)."""
    return iso_id == CD_CALIBRATION_ID or fmt == "cd" or ((drive or {}).get("guardrail") or {}).get("format") == "cd"


def burn_params(srv: ModuleType, speed: Optional[int], engine: Optional[str], eject_after: Optional[bool], cd: bool = False,
                iso_id: str = "", fmt: Optional[str] = None, drive: Optional[dict[str, Any]] = None) -> tuple[int, str, bool]:
    """Resolve omitted burn parameters from Settings, the same defaults the dry run reports. CD speeds go 1..52 (xorriso counts
    in 1x = 176.4 kB/s steps), others 1..16, and a CD burn is xorriso (growisofs cannot write CD): the REST burn's rules."""
    settings = srv._load_settings()
    guardrail = (drive or {}).get("guardrail") or {}
    default_speed = settings.get("burn_speed")
    if iso_id in srv.CALIBRATION_RANDOM_ISOS:  # as the Calibrate tab burns them; the drive's lowest CD speed replaces 1x
        default_speed = {srv.CALIBRATION_RANDOM_CD: 1, srv.CALIBRATION_RANDOM_BD: 2}.get(iso_id, settings.get("cal_burn_speed"))
    spd = int(speed or default_speed or 2)
    eng = engine or settings.get("burn_engine") or "auto"
    if eng not in BURN_ENGINES:
        eng = "auto"
    ej = bool(settings.get("burn_eject", True)) if eject_after is None else bool(eject_after)
    if cd:
        eng = "xorriso"
    elif eng == "auto" and (fmt != "bdr" or guardrail.get("status", "empty") != "empty"):  # a BD without a disc to look at: the burn itself decides
        eng = pick_burn_engine(fmt, bool(guardrail.get("is_rewritable")))
    return max(1, min(52 if cd else 16, spd)), eng, ej


def _output_meta(iso_path: Path) -> dict[str, Any]:
    mf = iso_path.parent / "meta.json"
    if mf.exists():
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
            return meta if isinstance(meta, dict) else {}
        except Exception:
            return {}
    return {}


def _disc_slot_check(srv: ModuleType, disc: Optional[str], fmt: str, drive: dict[str, Any]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the slot this burn would go to, a problem sentence) for a rewritable batch: the `disc` asked for, else the disc found by
    its serial, else the preselected slot. (None, None) when the batch is write-once or holds another kind of disc."""
    b = srv._load_batch()
    ask = (disc or "").strip()
    if not b.get("rewritable"):
        return None, (f"batch {b.get('id')} is write-once: it has no disc slots, so `disc` does not apply" if ask else None)
    gr = drive.get("guardrail") or {}
    if srv._batch_media(b) != fmt or gr.get("is_rewritable") is False:
        return None, None
    try:
        return srv.resolve_rw_slot(b, ask, str(drive.get("disc_serial") or "")), None
    except ValueError as exc:
        return None, str(exc)


def _slot_view(slot: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if slot is None:
        return None
    return {"id": slot["id"], "no": slot["no"], "holding": slot["holding"] or None, "used": slot["used"], "how": slot["how"],
            "text": f"{slot['id']}, " + (f"holding {slot['holding']}" if slot["used"] else "not used yet")}


async def burn_preflight(srv: ModuleType, iso_id: str, disc: Optional[str] = None) -> dict[str, Any]:
    """Resolve the ISO (HTTPException 404 if missing) and read the drive. Touches nothing."""
    iso_path = srv._resolve_iso(iso_id)
    meta = _output_meta(iso_path)
    drive = await call_endpoint(srv.drive_info)
    fmt = "cd" if iso_id == CD_CALIBRATION_ID else "bdr" if iso_id == srv.CALIBRATION_RANDOM_BD else srv.detect_iso_media_format(iso_path, meta)  # as REST: a CD is never guessed from the size
    warnings = [w for w in [srv.preset_mismatch(str(meta.get("preset") or "")), srv.reburn_warning(iso_id), srv.other_kind_note(srv._load_batch(), fmt)] if w]
    if iso_id not in (CD_CALIBRATION_ID, srv.CALIBRATION_RANDOM_BD) and (large := srv._output_large_file_warning(iso_path.parent)):
        warnings.append(large)
    if old := srv.old_bdr_warning(meta, fmt):
        warnings.append(old)
    problems: list[str] = []
    if srv.simulation_notice():
        problems.append(srv.SIMULATION_REMOVED)
    writer = srv._iso_busy_job(iso_path, burns=False)
    if writer is not None:
        problems.append(f"the ISO is being written by a {writer.status} {writer.kind} job ({writer.id}); it can be burned after that job finishes")
    if not drive.get("device_present"):
        problems.append("optical drive not available")
    elif drive.get("not_answering"):
        problems.append(drive["message"])
    elif drive.get("busy"):
        problems.append("drive is busy with another job")
    else:
        gr = drive.get("guardrail") or {}
        if gr.get("status") == "empty":
            problems.append("no disc in the drive")
        elif gr.get("status") == "block":
            problems.append(f"media guardrail blocks: {gr.get('title')}: {gr.get('detail')}")
        if drive.get("disc_id_status") == "stamped" and drive.get("disc_id_message") and not gr.get("is_rewritable"):
            problems.append(f"the disc in the drive is already burned: {drive['disc_id_message']}")
        elif gr.get("status") == "warn" and gr.get("burn_allowed") is False:
            problems.append(f"the disc in the drive is not blank ({gr.get('title') or 'already written'})")
        if gr.get("format") and gr["format"] != fmt:
            problems.append(f"disc format mismatch: ISO is {fmt}, drive holds {gr.get('media_type') or gr['format']}")
        audio = audio_cd.marker_of(meta)
        if audio and gr.get("is_cd") and drive.get("is_blank") is False and gr.get("is_rewritable"):
            problems.append("an audio CD with a picture needs a blank disc: this CD-RW is not blank")
        cap = drive.get("capacity_sectors")
        if fmt == "cd" and gr.get("is_cd") and isinstance(cap, int) and cap > 0:
            try:
                srv._check_cd_image_fits(-(-iso_path.stat().st_size // 2048), cap, "the CD-R in the drive",
                                          audio_cd.POST_GAP_SECTORS if audio else 0)
            except HTTPException as exc:
                problems.append(str(exc.detail))
    slot, slot_problem = _disc_slot_check(srv, disc, fmt, drive)
    if slot_problem:
        problems.append(slot_problem)
    return {"iso_path": iso_path, "meta": meta, "media_type": fmt, "drive": drive, "problems": problems, "warnings": warnings,
            "disc_slot": _slot_view(slot)}


def _named_disc(pre: dict[str, Any]) -> Optional[dict[str, Any]]:
    """What the drive held when the burn was asked for: `burn_iso` refuses if another disc is in the drive by the time the
    owner says yes. None when the check found a problem (no usable disc yet, so there is none to compare with)."""
    drive = pre["drive"]
    if pre["problems"] or not isinstance(drive.get("is_blank"), bool):
        return None
    rw = bool((drive.get("guardrail") or {}).get("is_rewritable"))
    return {"blank": drive["is_blank"],
            "serial": str(drive.get("disc_serial") or "") if drive.get("disc_id_status") == "stamped" else "",
            "slot": pre["disc_slot"]["id"] if rw and pre["disc_slot"] else None}


async def request_burn(
    srv: ModuleType,
    store: BurnRequestStore,
    actor: Actor,
    iso_id: str,
    speed: Optional[int] = None,
    engine: Optional[str] = None,
    eject_after: Optional[bool] = None,
    note: Optional[str] = None,
    strict_speed: bool = False,
    disc: Optional[str] = None,
) -> dict[str, Any]:
    """Snapshot the ISO and the burn parameters into a new pending request (public shape).

    Raises HTTPException (bad ISO; with `strict_speed` a speed over the limit for the image and the disc in the drive) or
    BurnRequestError (limit, cooldown).
    """
    req, _pre = await _request_burn(srv, store, actor, iso_id, speed, engine, eject_after, note, strict_speed=strict_speed, disc=disc)
    return req


async def _request_burn(
    srv: ModuleType,
    store: BurnRequestStore,
    actor: Actor,
    iso_id: str,
    speed: Optional[int] = None,
    engine: Optional[str] = None,
    eject_after: Optional[bool] = None,
    note: Optional[str] = None,
    awaiting_agent: bool = False,
    strict_speed: bool = False,
    disc: Optional[str] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """request_burn plus the preflight. `awaiting_agent` applies only when the preflight found no problems."""
    pre = await burn_preflight(srv, iso_id, disc)
    iso_path: Path = pre["iso_path"]
    st = iso_path.stat()
    meta = pre["meta"]
    cd = _is_cd_burn(iso_id, pre["media_type"], pre["drive"])  # the image or the disc in the drive, from the one preflight probe
    if strict_speed and speed is not None and speed > (52 if cd else 16):
        raise HTTPException(status_code=400, detail=f"speed must be an integer 1-{52 if cd else 16}")
    spd, eng, ej = burn_params(srv, speed, engine, eject_after, cd=cd, iso_id=iso_id, fmt=pre["media_type"])  # no drive: the disc may be changed before the approval
    if iso_id in srv.CALIBRATION_RANDOM_ISOS:
        output_name = "Calibration Random Data Disc"
    else:
        output_name = str(meta.get("name") or iso_path.parent.name)
    previews = sorted(p.name for p in iso_path.parent.glob("*.png")) if iso_id not in srv.CALIBRATION_RANDOM_ISOS else []
    snapshot = {
        "iso_id": iso_id,
        "iso_name": iso_path.name,
        "output_name": output_name,
        "library_item_name": meta.get("library_item_name") or None,
        "size_bytes": st.st_size,
        "media_type": pre["media_type"],
        "speed": spd,
        "engine": eng,
        "eject_after": ej,
        "note": (note or "").strip()[:BURN_NOTE_MAX],
        "problems": pre["problems"],
        "warnings": pre["warnings"],
        "preview": previews[0] if previews else None,
        "iso_path": str(iso_path),
        "mtime_ns": st.st_mtime_ns,
        # Which disc of a rewritable batch: what the assistant asked for (burn_iso decides again at the burn, by the disc's
        # serial, when it is left out), and what the owner sees in the approval prompt.
        "disc": (disc or "").strip() or None,
        "disc_note": (_slot_view(pre["disc_slot"]) or {}).get("text"),
        "named_disc": _named_disc(pre),
    }
    req = store.create(key=actor.key, source=actor.source, snapshot=snapshot, awaiting_agent=awaiting_agent and not pre["problems"])
    return req, pre


def _size_text(n: Any) -> str:
    try:
        b = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit, div in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if b >= div:
            return f"{b / div:.2f} {unit}"
    return f"{int(b)} B"


def _q(value: Any, limit: int = 120) -> str:
    """One-line, quote-free text for the form message."""
    s = " ".join(str(value if value is not None else "").split()).replace('"', "'")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def burn_form_message(srv: ModuleType, req: dict[str, Any], pre: dict[str, Any]) -> str:
    """The burn confirmation text (spec §11.2.3), built only from the snapshot, the dry run and the batch.
    The agent's note comes last and is labelled unverified."""
    drive = pre.get("drive") or {}
    gr = drive.get("guardrail") or {}
    disc = _q(gr.get("media_type") or drive.get("media_type") or "unknown disc", 40)
    blank = "blank" if drive.get("is_blank") is not False else "not blank"
    lines = [
        f'Burn "{_q(req.get("iso_name"))}" to the disc in the drive now?',
        *[f"WARNING: {_q(w, 220)}" for w in pre.get("warnings") or []],
        f'Output: {_q(req.get("output_name"))} · Asset: {_q(req.get("library_item_name") or "-")}',
        f'ISO: {_q(req.get("media_type") or "?", 20).upper()} {_size_text(req.get("size_bytes"))} · Drive: {disc}, {blank}',
        *([f'Disc: {_q(req["disc_note"], 120)}'] if req.get("disc_note") else []),
        f'Speed {req.get("speed")}x · {"cdrdao" if audio_cd.marker_of(pre.get("meta")) else "automatic engine" if req.get("engine") == "auto" else _q(req.get("engine"), 20)} · eject after: {"yes" if req.get("eject_after") else "no"}',
    ]
    try:
        b = srv._load_batch()
    except Exception:
        b = None
    if isinstance(b, dict) and b.get("name"):
        try:
            nxt = int(b.get("burned_good") or 0) + 1
            lines.append(f'Batch: {_q(b["name"], 80)}, next disc {nxt} of {int(b.get("total") or 0)}')
        except (TypeError, ValueError):
            pass
    # The request id keeps every message unique, so a client's "always allow" cannot answer a later burn.
    lines.append(f'Requested by key "{_q(req.get("key_name"), 60)}" ({_q(req.get("key_display"), 20)}). '
                 f'Request {_q(req.get("id"), 40)}.')
    lines.append("This permanently writes the disc and cannot be undone.")
    if req.get("note"):
        lines.append(f'Assistant\'s note (unverified): "{_q(req["note"], 200)}"')
    return mcp_session.clean_text("\n".join(lines), 1000)


def eject_busy(srv: ModuleType) -> Optional[str]:
    """Why the tray cannot move now (a queued or running drive job, or the drive lock), or None. The same check, and
    the same words, as every other tray path (server.drive_busy_reason)."""
    return srv.drive_busy_reason()


def eject_form_message(req: dict[str, Any]) -> str:
    """The eject confirmation text. The request id keeps every message unique (no stale "always allow")."""
    return mcp_session.clean_text(
        f'Eject the disc tray?\nRequested by key "{_q(req.get("key_name"), 60)}" ({_q(req.get("key_display"), 20)}). '
        f'Request {_q(req.get("id"), 40)}.', 1000)


def _with_expiry(req: dict[str, Any]) -> dict[str, Any]:
    out = dict(req)
    out["expires_in_s"] = max(0, int(req["expires_at"] - time.time())) if req.get("status") == "pending" else 0
    return out


def build_burn_tools(srv: ModuleType, ctx: Any) -> dict[str, Tool]:
    store: BurnRequestStore = ctx.burns

    def _state(rid: str) -> dict[str, Any]:
        """The request's current state for the agent (it changed while the form was open)."""
        r = store.get(rid)
        if r is None:
            raise ToolError("Burn request not found (HoloBurn restarted or it expired); request again")
        out = _with_expiry(BurnRequestStore.public(r))
        res: dict[str, Any] = {"request_id": rid, "status": out["status"], "decided_via": out.get("decided_via")}
        if out["status"] == "pending":
            res.update(expires_at=out["expires_at"], expires_in_s=out["expires_in_s"], next_step=REQUEST_NEXT_STEP)
        if out.get("deny_reason"):
            res["deny_reason"] = out["deny_reason"]
        if out.get("result"):
            res["result"] = out["result"]
        job = srv.JOBS.get(r["job_id"]) if r.get("job_id") else None
        if job is not None:
            res["job"] = _job_summary(job.to_dict())
        elif r.get("job_id"):
            res["job"] = {"job_id": r["job_id"]}
        return res

    def _hand_to_studio(rid: str, confirmation: str, next_step: str) -> dict[str, Any]:
        """The form got no decision: the request waits for the owner in HoloBurn."""
        pub = store.release_to_studio(rid)
        if pub is None or pub["status"] != "pending":
            return _state(rid)
        out = _with_expiry(pub)
        return {"request_id": rid, "status": "pending", "expires_at": pub["expires_at"], "expires_in_s": out["expires_in_s"],
                "problems": pub["problems"], "warnings": pub["warnings"], "confirmation": confirmation, "next_step": next_step}

    async def _confirm_in_agent(actor: Actor, req: dict[str, Any], pre: dict[str, Any]) -> dict[str, Any]:
        """Ask the user in the client's form and act on the answer (spec §11.2.1)."""
        rid = req["id"]
        try:
            ans = await mcp_session.elicit(burn_form_message(srv, req, pre),
                                           mcp_session.confirm_schema(CONFIRM_TITLE, CONFIRM_DESCRIPTION), kind="burn")
        except (mcp_session.ElicitTimeout, mcp_session.ElicitClientGone, mcp_session.ElicitError, mcp_session.ElicitUnavailable):
            return _hand_to_studio(rid, "no_answer", NO_ANSWER_NEXT_STEP)
        if ans.confirmed:
            try:
                started = store.begin_approve(rid)
            except BurnRequestError:  # HoloBurn decided first, or it expired
                return _state(rid)
            status, body = await ctx.approve_burn(started, via="elicitation", source="mcp")
            pub = body.get("request") or {}
            if status == 200:
                job = body.get("job") or {}
                if job.get("job_id"):
                    actor.job_ids.append(job["job_id"])
                return {"request_id": rid, "status": "approved", "job": job, "decided_via": "elicitation"}
            if pub.get("status") == "pending":
                return {"request_id": rid, "status": "pending", "last_error": pub.get("last_error") or body.get("detail"),
                        "next_step": REFUSED_NEXT_STEP}
            raise ToolError(f"Not burned: {body.get('detail') or pub.get('deny_reason') or pub.get('status')}", request_id=rid)
        # "cancel" is no decision (MCP): some clients send it at once, without showing the form.
        if ans.action == "cancel":
            return _hand_to_studio(rid, "dismissed", DISMISSED_NEXT_STEP)
        reason = "Declined in the agent"
        try:
            pub = store.deny(rid, reason, via="elicitation")
        except BurnRequestError:  # no longer pending: report what happened instead
            return _state(rid)
        ctx.activity.append(source="mcp", tool="burn_request.deny", key_id=pub["key_id"], key_name=pub["key_name"],
                            args={"request_id": rid, "reason": reason}, request_id=rid, via="elicitation")
        raise ToolError(DECLINED_ERROR, request_id=rid)

    async def _confirm_eject_in_agent(actor: Actor, req: dict[str, Any]) -> dict[str, Any]:
        """Ask the user in the client's form and act on the answer, like a burn (spec §11.2.1)."""
        rid = req["id"]
        try:
            ans = await mcp_session.elicit(eject_form_message(req),
                                           mcp_session.confirm_schema(EJECT_CONFIRM_TITLE, EJECT_CONFIRM_DESCRIPTION), kind="eject")
        except (mcp_session.ElicitTimeout, mcp_session.ElicitClientGone, mcp_session.ElicitError, mcp_session.ElicitUnavailable):
            return _hand_to_studio(rid, "no_answer", NO_ANSWER_NEXT_STEP)
        if ans.confirmed:
            try:
                started = store.begin_approve(rid)
            except BurnRequestError:  # HoloBurn decided first, or it expired
                return _state(rid)
            status, body = await ctx.approve_eject(started, via="elicitation", source="mcp")
            pub = body.get("request") or {}
            if status == 200:
                return {"request_id": rid, "status": "approved", "result": body.get("result"), "decided_via": "elicitation"}
            if pub.get("status") == "pending":
                return {"request_id": rid, "status": "pending", "last_error": pub.get("last_error") or body.get("detail"),
                        "next_step": "Fix it, then approve in HoloBurn"}
            raise ToolError(f"Not ejected: {body.get('detail') or pub.get('deny_reason') or pub.get('status')}", request_id=rid)
        if ans.action == "cancel":  # no decision (MCP): some clients send it at once, without showing the form
            return _hand_to_studio(rid, "dismissed", EJECT_DISMISSED_NEXT_STEP)
        reason = "Declined in the agent"
        try:
            pub = store.deny(rid, reason, via="elicitation")
        except BurnRequestError:
            return _state(rid)
        ctx.activity.append(source="mcp", tool="burn_request.deny", key_id=pub["key_id"], key_name=pub["key_name"],
                            args={"request_id": rid, "reason": reason, "kind": "eject"}, request_id=rid, via="elicitation")
        raise ToolError(EJECT_DECLINED_ERROR, request_id=rid)

    base_tray = ctx.mcp.tools.get("drive_tray")

    async def t_drive_tray(args: dict[str, Any]) -> Any:
        busy = eject_busy(srv)  # a burn or any drive job: the tray stays shut, with or without approval
        if args["action"] != "eject" or not srv.eject_needs_approval():
            # close needs no approval; eject needs none either once Test close has worked on this drive
            if busy:
                raise ToolError(f"Not {'ejected' if args['action'] == 'eject' else 'closed'}: {busy}")
            assert base_tray is not None
            return await base_tray.fn(args)
        actor = _actor()
        if busy:
            raise ToolError(f"Not ejected: {busy}")
        try:
            srv._require_drive()
        except HTTPException as exc:
            raise ToolError(f"Not ejected: {exc.detail}")
        use_form = mcp_session.can_elicit()
        try:
            req = store.create(key=actor.key, source=actor.source, snapshot={"iso_id": EJECT_ISO_ID}, awaiting_agent=use_form, kind="eject")
        except BurnRequestError as exc:
            raise ToolError(exc.detail)
        if use_form:
            return await _confirm_eject_in_agent(actor, req)
        out = _with_expiry(req)
        return {"request_id": req["id"], "status": req["status"], "expires_at": req["expires_at"],
                "expires_in_s": out["expires_in_s"], "next_step": EJECT_NEXT_STEP}

    def _actor() -> Actor:
        actor = current_actor.get()
        if actor is None:  # /mcp always sets one; never run a burn tool anonymously
            raise ToolError("No key in context")
        return actor

    burn_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["iso_id"],
        "properties": {
            "iso_id": {"type": "string", "description": "ISO id from list_isos", "maxLength": 200},
            "dry_run": {"type": "boolean", "description": "Only check the ISO and the drive: no burn of any kind, nothing is written (default true). This is not the laser-off test burn, see simulate"},
            "simulate": {"type": "boolean", "description": "Laser-off test burn (writes nothing, needs dry_run:false, no approval). Not offered in the normal app. Mock drive only: a real drive refuses it (default false)"},
            "speed": {"type": "integer", "description": "Burn speed (default: Settings). DVD/BD-R 1-16; a CD goes up to 52", "minimum": 1, "maximum": 52},
            "engine": {"type": "string", "description": "Burn engine (default: Settings)", "enum": list(BURN_ENGINES)},
            "eject_after": {"type": "boolean", "description": "Eject after burning (default: Settings)"},
            "note": {"type": "string", "description": "Short note shown to the owner in the approval prompt", "maxLength": BURN_NOTE_MAX},
            "disc": {"type": "string", "description": "Rewritable batch: 2 or ONYX-5·2"},
        },
    }

    def _rw_auto_approves(pre: dict[str, Any], pin_set: bool) -> bool:
        """The owner's rw_burn_approval = "never": a disc that can be rewritten needs no approval (a Burn PIN still does)."""
        return (not pin_set and srv._rw_burn_needs_no_approval()
                and bool(((pre.get("drive") or {}).get("guardrail") or {}).get("is_rewritable")))

    async def t_burn_iso(args: dict[str, Any]) -> Any:
        actor = _actor()
        iso_id = args["iso_id"]
        dry_run = args.get("dry_run", True)
        simulate = bool(args.get("simulate", False))
        if dry_run:
            pre = await burn_preflight(srv, iso_id, args.get("disc"))
            speed, engine, eject_after = burn_params(srv, args.get("speed"), args.get("engine"), args.get("eject_after"),
                                                     cd=_is_cd_burn(iso_id, pre["media_type"], pre["drive"]), iso_id=iso_id,
                                                     fmt=pre["media_type"], drive=pre["drive"])
            iso_path: Path = pre["iso_path"]
            drive = pre["drive"]
            auto = _rw_auto_approves(pre, srv.app.state.site_auth.store.pin_set)
            return {
                "dry_run": True,
                "would_burn": {"iso_id": iso_id, "iso": iso_path.name, "size_bytes": iso_path.stat().st_size,
                               "media_type": pre["media_type"], "speed": speed, "engine": "cdrdao" if audio_cd.marker_of(pre["meta"]) else "xorriso" if simulate else engine,
                               "simulate": simulate, "eject_after": eject_after,
                               **({"disc": pre["disc_slot"]} if pre["disc_slot"] else {})},
                "approval_required": not simulate and not auto,
                "drive": {k: drive[k] for k in DRIVE_FIELDS if k in drive},
                "ready": not pre["problems"],
                "problems": pre["problems"],
                "warnings": pre["warnings"],
                "next_step": DRY_RUN_NEXT_STEP,
            }
        if simulate:
            sim_path = srv._resolve_iso(iso_id)
            speed, engine, eject_after = burn_params(srv, args.get("speed"), args.get("engine"), args.get("eject_after"),
                                                     cd=_is_cd_burn(iso_id, None if iso_id == CD_CALIBRATION_ID else srv.detect_iso_media_format(sim_path, _output_meta(sim_path))), iso_id=iso_id)
            # Laser-off: writes nothing, so it needs no approval. The endpoint still applies
            # its own checks; force_override is never reachable from a key.
            job = await call_endpoint(srv.burn_iso, item_id=iso_id, speed=speed, engine=engine,
                                      dummy=True, eject_after=eject_after, force_override=False)
            return _job_summary(job)
        # One burn form per key: a second request would supersede the one the user is looking at.
        if ctx.sessions.key_open_kind(actor.key_id) == "burn":
            raise ToolError(FORM_OPEN_ERROR)
        # With a Burn PIN, a yes in the agent's form is not enough, and a PIN must not be typed into an agent.
        pin_set = srv.app.state.site_auth.store.pin_set
        use_form = mcp_session.can_elicit() and not pin_set
        try:
            req, pre = await _request_burn(srv, store, actor, iso_id, args.get("speed"), args.get("engine"),
                                           args.get("eject_after"), args.get("note"), awaiting_agent=use_form,
                                           disc=args.get("disc"))
        except BurnRequestError as exc:
            raise ToolError(exc.detail)
        if _rw_auto_approves(pre, pin_set) and not req["problems"]:
            # The owner's setting: no approval for a rewritable disc (a Burn PIN always wins).
            try:
                started = store.begin_approve(req["id"])
            except BurnRequestError:  # HoloBurn decided first, or it expired
                return _state(req["id"])
            status, body = await ctx.approve_burn(started, via="setting", source="mcp")
            pub = body.get("request") or {}
            if status == 200:
                job = body.get("job") or {}
                if job.get("job_id"):
                    actor.job_ids.append(job["job_id"])
                return {"request_id": req["id"], "status": "approved", "job": job, "decided_via": "setting"}
            if pub.get("status") == "pending":
                return {"request_id": req["id"], "status": "pending", "last_error": pub.get("last_error") or body.get("detail"),
                        "next_step": REFUSED_NEXT_STEP}
            raise ToolError(f"Not burned: {body.get('detail') or pub.get('deny_reason') or pub.get('status')}", request_id=req["id"])
        if req.get("awaiting_agent"):
            return await _confirm_in_agent(actor, req, pre)
        out = _with_expiry(req)
        next_step = PIN_NEXT_STEP if pin_set else REQUEST_NEXT_STEP
        if use_form and req["problems"]:
            # HoloBurn's modal has the live drive check; a yes in the form could not start this burn anyway.
            next_step = f"Fix: {'; '.join(req['problems'])}. Then call burn_iso again to confirm here, or approve it in HoloBurn"
        return {
            "request_id": req["id"],
            "status": req["status"],
            "expires_at": req["expires_at"],
            "expires_in_s": out["expires_in_s"],
            "problems": req["problems"],
            "warnings": req["warnings"],
            "next_step": next_step,
        }

    async def t_burn_request_status(args: dict[str, Any]) -> Any:
        actor = _actor()
        rid = args.get("request_id")
        if not rid:
            return {"items": [_with_expiry(r) for r in store.list("all", 10, key_id=actor.key_id)]}
        r = store.get(rid)
        if r is None or r["key_id"] != actor.key_id:
            raise ToolError("Burn request not found (HoloBurn restarted or it expired); request again")
        out = _with_expiry(BurnRequestStore.public(r))
        job = srv.JOBS.get(r["job_id"]) if r.get("job_id") else None
        if job is not None:
            out["job"] = {"status": job.status, "returncode": job.returncode}
        return out

    tools = [
        *([Tool("drive_tray", base_tray.title, base_tray.description, base_tray.schema, t_drive_tray)] if base_tray else []),
        Tool("burn_iso", "Burn an ISO to disc (needs the owner's approval)",
             "Burn a generated ISO. DRY RUN BY DEFAULT: only checks. dry_run:false only "
             "REQUESTS a real burn: the user confirms it in a form from HoloBurn when the client can show one, "
             "otherwise the owner approves it in the HoloBurn window; then it starts. Poll burn_request_status "
             "if it is pending. dry_run never burns. simulate:true with dry_run:false runs a laser-off test burn at once (mock drive only).",
             burn_schema, t_burn_iso, destructive=True),
        Tool("burn_request_status", "Burn request status",
             "Status of a request from burn_iso or drive_tray eject (pending, approved, denied, expired, superseded), "
             "with the job once started. Without request_id: this key's last 10 requests.",
             {"type": "object", "additionalProperties": False,
              "properties": {"request_id": {"type": "string", "description": "Request id from burn_iso", "maxLength": 40}}},
             t_burn_request_status, read_only=True),
    ]
    return {t.name: t for t in tools}


__all__ = ["build_burn_tools", "burn_preflight", "burn_params", "request_burn"]
