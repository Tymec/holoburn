"""Burn tools for the MCP endpoint (M4.5, docs/specs/assistants.md §10.3).

A real burn is never started by a key. `burn_iso` with dry_run:false only creates a pending
burn request; the owner approves it in the Studio (`POST /api/assistants/burn-requests/{id}/approve`),
and only that handler can pass the `POST /api/burn` gate. Simulated (laser-off) burns and dry
runs stay free. `install_assistants` registers these tools with
`ctx.mcp.tools.update(build_burn_tools(srv, ctx))`.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Optional

try:
    from assistants import BURN_NOTE_MAX, Actor, BurnRequestError, BurnRequestStore, current_actor
    from mcp_server import Tool, ToolError, _job_summary, call_endpoint
except ImportError:  # pragma: no cover - package-style import
    from app.assistants import BURN_NOTE_MAX, Actor, BurnRequestError, BurnRequestStore, current_actor
    from app.mcp_server import Tool, ToolError, _job_summary, call_endpoint

BURN_ENGINES = ("growisofs", "xorriso")
DRIVE_FIELDS = ("device_present", "busy", "message", "media_type", "is_blank", "no_disc", "guardrail")
DRY_RUN_NEXT_STEP = "Show this to the user. To burn, call burn_iso with dry_run:false; the owner then approves it in HoloDisc Studio"
REQUEST_NEXT_STEP = (
    "Ask the user to approve the burn in HoloDisc Studio (a prompt appears at the top of the window). "
    "Poll burn_request_status every 15-30 s"
)


def burn_params(srv: ModuleType, speed: Optional[int], engine: Optional[str], eject_after: Optional[bool]) -> tuple[int, str, bool]:
    """Resolve omitted burn parameters from Settings, the same defaults the dry run reports."""
    settings = srv._load_settings()
    spd = int(speed or settings.get("burn_speed") or 2)
    eng = engine or settings.get("burn_engine") or "growisofs"
    if eng not in BURN_ENGINES:
        eng = "growisofs"
    ej = bool(settings.get("burn_eject", True)) if eject_after is None else bool(eject_after)
    return max(1, min(16, spd)), eng, ej


def _output_meta(iso_path: Path) -> dict[str, Any]:
    mf = iso_path.parent / "meta.json"
    if mf.exists():
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
            return meta if isinstance(meta, dict) else {}
        except Exception:
            return {}
    return {}


async def burn_preflight(srv: ModuleType, iso_id: str) -> dict[str, Any]:
    """Resolve the ISO (HTTPException 404 if missing) and read the drive. Touches nothing."""
    iso_path = srv._resolve_iso(iso_id)
    meta = _output_meta(iso_path)
    drive = await call_endpoint(srv.drive_info)
    fmt = srv.detect_iso_media_format(iso_path, meta)
    problems: list[str] = []
    writer = srv._iso_busy_job(iso_path, burns=False)
    if writer is not None:
        problems.append(f"the ISO is being written by a {writer.status} {writer.kind} job ({writer.id}); it can be burned after that job finishes")
    if not drive.get("device_present"):
        problems.append("optical drive not available")
    elif drive.get("busy"):
        problems.append("drive is busy with another job")
    else:
        gr = drive.get("guardrail") or {}
        if gr.get("status") == "empty":
            problems.append("no disc in the drive")
        elif gr.get("status") == "block":
            problems.append(f"media guardrail blocks: {gr.get('title')}: {gr.get('detail')}")
        if gr.get("format") and gr["format"] != fmt:
            problems.append(f"disc format mismatch: ISO is {fmt}, drive holds {gr.get('media_type') or gr['format']}")
    return {"iso_path": iso_path, "meta": meta, "media_type": fmt, "drive": drive, "problems": problems}


async def request_burn(
    srv: ModuleType,
    store: BurnRequestStore,
    actor: Actor,
    iso_id: str,
    speed: Optional[int] = None,
    engine: Optional[str] = None,
    eject_after: Optional[bool] = None,
    note: Optional[str] = None,
) -> dict[str, Any]:
    """Snapshot the ISO and the burn parameters into a new pending request (public shape).

    Raises HTTPException (bad ISO) or BurnRequestError (limit, cooldown).
    """
    pre = await burn_preflight(srv, iso_id)
    iso_path: Path = pre["iso_path"]
    st = iso_path.stat()
    meta = pre["meta"]
    spd, eng, ej = burn_params(srv, speed, engine, eject_after)
    if iso_id == "__calibration_random__":
        output_name = "Calibration Random Data Disc"
    else:
        output_name = str(meta.get("name") or iso_path.parent.name)
    previews = sorted(p.name for p in iso_path.parent.glob("*.png")) if iso_id != "__calibration_random__" else []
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
        "preview": previews[0] if previews else None,
        "iso_path": str(iso_path),
        "mtime_ns": st.st_mtime_ns,
    }
    return store.create(key=actor.key, source=actor.source, snapshot=snapshot)


def _with_expiry(req: dict[str, Any]) -> dict[str, Any]:
    out = dict(req)
    out["expires_in_s"] = max(0, int(req["expires_at"] - time.time())) if req.get("status") == "pending" else 0
    return out


def build_burn_tools(srv: ModuleType, ctx: Any) -> dict[str, Tool]:
    store: BurnRequestStore = ctx.burns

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
            "dry_run": {"type": "boolean", "description": "Only check the ISO and the drive, touch nothing (default true)"},
            "simulate": {"type": "boolean", "description": "Laser-off test burn: starts at once, writes nothing, no approval needed (default false)"},
            "speed": {"type": "integer", "description": "Burn speed (default: Settings)", "minimum": 1, "maximum": 16},
            "engine": {"type": "string", "description": "Burn engine (default: Settings)", "enum": list(BURN_ENGINES)},
            "eject_after": {"type": "boolean", "description": "Eject after burning (default: Settings)"},
            "note": {"type": "string", "description": "Short note shown to the owner in the approval prompt", "maxLength": BURN_NOTE_MAX},
        },
    }

    async def t_burn_iso(args: dict[str, Any]) -> Any:
        actor = _actor()
        iso_id = args["iso_id"]
        dry_run = args.get("dry_run", True)
        simulate = bool(args.get("simulate", False))
        speed, engine, eject_after = burn_params(srv, args.get("speed"), args.get("engine"), args.get("eject_after"))
        if dry_run:
            pre = await burn_preflight(srv, iso_id)
            iso_path: Path = pre["iso_path"]
            drive = pre["drive"]
            return {
                "dry_run": True,
                "would_burn": {"iso_id": iso_id, "iso": iso_path.name, "size_bytes": iso_path.stat().st_size,
                               "media_type": pre["media_type"], "speed": speed, "engine": "xorriso" if simulate else engine,
                               "simulate": simulate, "eject_after": eject_after},
                "approval_required": not simulate,
                "drive": {k: drive[k] for k in DRIVE_FIELDS if k in drive},
                "ready": not pre["problems"],
                "problems": pre["problems"],
                "next_step": DRY_RUN_NEXT_STEP,
            }
        if simulate:
            # Laser-off: writes nothing, so it needs no approval. The endpoint still applies
            # its own checks; force_override is never reachable from a key.
            job = await call_endpoint(srv.burn_iso, item_id=iso_id, speed=speed, engine=engine,
                                      dummy=True, eject_after=eject_after, force_override=False)
            return _job_summary(job)
        try:
            req = await request_burn(srv, store, actor, iso_id, args.get("speed"), args.get("engine"),
                                     args.get("eject_after"), args.get("note"))
        except BurnRequestError as exc:
            raise ToolError(exc.detail)
        out = _with_expiry(req)
        return {
            "request_id": req["id"],
            "status": req["status"],
            "expires_at": req["expires_at"],
            "expires_in_s": out["expires_in_s"],
            "problems": req["problems"],
            "next_step": REQUEST_NEXT_STEP,
        }

    async def t_burn_request_status(args: dict[str, Any]) -> Any:
        actor = _actor()
        rid = args.get("request_id")
        if not rid:
            return {"items": [_with_expiry(r) for r in store.list("all", 10, key_id=actor.key_id)]}
        r = store.get(rid)
        if r is None or r["key_id"] != actor.key_id:
            raise ToolError("Burn request not found (the Studio restarted or it expired); request again")
        out = _with_expiry(BurnRequestStore.public(r))
        job = srv.JOBS.get(r["job_id"]) if r.get("job_id") else None
        if job is not None:
            out["job"] = {"status": job.status, "returncode": job.returncode}
        return out

    tools = [
        Tool("burn_iso", "Burn an ISO to disc (needs the owner's approval)",
             "Burn a generated ISO. DRY RUN BY DEFAULT: it only checks the ISO and the drive. dry_run:false only "
             "REQUESTS a real burn: the owner must approve it in the HoloDisc Studio window, then it starts; poll "
             "burn_request_status. simulate:true with dry_run:false runs a laser-off test burn at once.",
             burn_schema, t_burn_iso, destructive=True),
        Tool("burn_request_status", "Burn request status",
             "Status of a burn request from burn_iso (pending, approved, denied, expired, superseded), with the job "
             "once the burn started. Without request_id: this key's last 10 requests.",
             {"type": "object", "additionalProperties": False,
              "properties": {"request_id": {"type": "string", "description": "Request id from burn_iso", "maxLength": 40}}},
             t_burn_request_status, read_only=True),
    ]
    return {t.name: t for t in tools}


__all__ = ["build_burn_tools", "burn_preflight", "burn_params", "request_burn"]
