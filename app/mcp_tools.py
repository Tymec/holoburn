"""MCP tools that give agents everything the HoloBurn UI can do (M4.5, docs/specs/assistants.md section 10).

Every tool calls an existing endpoint function through `call_endpoint`; there is no generator, library or
file logic here. `build_extra_tools(srv)` is called by `mcp_server.build_tools`. `PARITY` maps every HTTP
route to the tool that covers it (or to an exclusion with a reason); a test fails when a route is missing.
"""

from __future__ import annotations

import asyncio
import collections
import contextvars
import inspect
import json
import os
import re
import secrets
import threading
import time
import typing
from pathlib import Path
from types import ModuleType
from typing import Any, Callable
from urllib.parse import quote, urlsplit

try:
    from mcp_server import (
        LIB_FIELDS, Tool, ToolError, ToolResult, _b, _i, _job_summary, _n, _obj, _pick, _s, call_endpoint, check_queue,
        current_actor,
    )
    import holo_preview
    import mcp_media
    from media_kinds import MEDIA_KINDS
except ImportError:  # pragma: no cover - package-style import
    from app.media_kinds import MEDIA_KINDS
    from app.mcp_server import (
        LIB_FIELDS, Tool, ToolError, ToolResult, _b, _i, _job_summary, _n, _obj, _pick, _s, call_endpoint, check_queue,
        current_actor,
    )
    from app import holo_preview, mcp_media

try:
    import mcp_session
except ImportError:  # pragma: no cover - package-style import
    from app import mcp_session

# Public origin of HoloBurn for links in tool results; /mcp may set it per request. Falls back to
# HOLOBURN_PUBLIC_URL, and finally to a path the user can open on the HoloBurn host.
current_origin: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_origin", default="")

MAX_OBJ_BYTES = 8192

# view output_hologram: uncached LED renders a key may start per minute. Renders run one at a time,
# so without a cap one key (even read-only) could keep the CPU busy with ever-new parameters.
LED_RENDERS_PER_MIN = 20
_led_renders: dict[str, collections.deque[float]] = {}
_led_lock = threading.Lock()


def _led_budget_take(key_id: str) -> int:
    """Count one new LED render for this key. Returns 0 when allowed, else the seconds to wait."""
    now = time.monotonic()
    with _led_lock:
        q = _led_renders.setdefault(key_id, collections.deque())
        while q and now - q[0] >= 60:
            q.popleft()
        if len(q) >= LED_RENDERS_PER_MIN:
            return max(1, int(60 - (now - q[0])) + 1)
        q.append(now)
        return 0

# ───────────────────────── parity table ─────────────────────────

PARITY: dict[str, str] = {
    "GET /": "excluded: the HTML page",
    "GET /api/mode": "excluded: tells the web UI whether this is the mock drive",
    "GET /mock": "excluded: mock only, the mock drive control page (web UI only)",
    "GET /api/mock/state": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/drive": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/tray": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/disc": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/seed": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/fault": "excluded: mock only, web UI only (keys get 403)",
    "DELETE /api/mock/fault": "excluded: mock only, web UI only (keys get 403)",
    "DELETE /api/mock/fault/{name}": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/speed": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/reset": "excluded: mock only, web UI only (keys get 403)",
    "GET /api/mock/scenarios": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/scenario": "excluded: mock only, web UI only (keys get 403)",
    "GET /api/mock/scenario/export": "excluded: mock only, web UI only (keys get 403)",
    "POST /api/mock/scenario/save": "excluded: mock only, web UI only (keys get 403)",
    "GET /api/mock/events": "excluded: mock only, web UI only (keys get 403)",
    "GET /api/drive/info": "drive_info",
    "GET /api/drive/disc-id": "drive_info",
    "GET /api/drive/tray-caps": "drive_info",
    "GET /api/drive/setup": "drive_info",
    "POST /api/drive/setup": "excluded: owner only, in the web UI (drive_info `setup` has the result)",
    "POST /api/drive/tray-test": "excluded: owner only, in the web UI (drive_info `tray` has the result)",
    "POST /api/drive/tray-caps": "excluded: owner only, in the web UI (drive_info `tray` has the result)",
    "POST /api/drive/{action}": "drive_tray",
    "GET /api/bluray/carriers": "lookup",
    "GET /api/settings": "lookup",
    "POST /api/settings": "update_settings",
    "POST /api/settings/lr-pair": "preset",
    "POST /api/settings/simulation-ack": "excluded: owner only, in the web UI (the owner confirms that Burn writes a real disc)",
    "GET /api/batches": "lookup",
    "GET /api/batch": "lookup",
    "POST /api/batches": "batch",
    "POST /api/batches/select": "batch",
    "POST /api/batch": "batch",
    "POST /api/batches/entry/{entry_id}": "log_batch_outcome",
    "DELETE /api/batches/entry/{entry_id}": "delete",
    "GET /api/presets": "list_presets",
    "POST /api/presets/upload": "preset",
    "POST /api/presets/assign": "preset",
    "POST /api/presets/rename": "preset",
    "DELETE /api/presets/{preset_id}": "delete",
    "GET /api/backup/download": "excluded: the backup contains settings with API tokens",
    "POST /api/backup/restore": "excluded: replaces settings and API tokens",
    "GET /api/samples": "excluded: covered by list_library kind=sample",
    "GET /api/samples/file/{name}": "excluded: covered by view(asset_image)",
    "GET /api/calibrate/status": "lookup",
    "POST /api/calibrate/random": "calibrate",
    "POST /api/calibrate/timing": "calibrate",
    "POST /api/calibrate/geo": "calibrate",
    "POST /api/calibrate/export": "calibrate",
    "POST /api/generate/diffraction-test": "calibrate",
    "POST /api/generate/hologram": "generate_hologram",
    "POST /api/generate/tilt": "generate_tilt",
    "POST /api/generate/art2d": "generate_art2d",
    "POST /api/generate/zoetrope": "generate_zoetrope",
    "POST /api/preview/zoetrope": "view",
    "GET /api/outputs": "list_isos",
    "GET /api/outputs/{item_id}/file/{filename}": "view",
    "POST /api/outputs/{item_id}/rename": "output",
    "DELETE /api/outputs/{item_id}": "delete",
    "GET /api/iso-cleanup": "lookup",
    "DELETE /api/iso-cleanup": "delete",
    "POST /api/outputs/{item_id}/apply-mixtape": "output",
    "GET /api/outputs/{item_id}/mixtape": "lookup",
    "GET /api/outputs/{item_id}/project": "lookup",
    "GET /api/outputs/{item_id}/export-project": "project",
    "POST /api/projects/export": "excluded: web UI only, the unsaved form; the project tool exports saved projects",
    "POST /api/burn": "burn_iso",
    "GET /api/jobs": "job_status",
    "GET /api/jobs/{job_id}": "job_status",
    "POST /api/jobs/{job_id}/cancel": "cancel_job",
    "GET /api/jobs/{job_id}/stream": "excluded: SSE; job_status log_lines covers it",
    "GET /api/library": "list_library",
    "GET /api/library/{item_id}": "get_asset",
    "POST /api/library/import": "import_asset",
    "POST /api/library/import-url": "import_asset",
    "PATCH /api/library/{item_id}": "edit_asset",
    "POST /api/library/{item_id}/auto-level": "edit_asset",
    "POST /api/library/{item_id}/optimize": "edit_asset",
    "POST /api/library/{item_id}/profiles": "edit_asset",
    "DELETE /api/library/{item_id}/profiles/{profile_id}": "delete",
    "DELETE /api/library/{item_id}": "delete",
    "GET /api/library/{item_id}/thumb": "view",
    "GET /api/library/{item_id}/asset": "view",
    "GET /api/library/{item_id}/file/{subpath}": "view",
    "POST /api/library/{item_id}/depth": "set_depth_map",
    "POST /api/library/{item_id}/depth/generate": "estimate_depth",
    "DELETE /api/library/{item_id}/depth": "delete",
    "POST /api/library/create-compound": "create_compound_asset",
    "POST /api/library/{item_id}/preview": "excluded: WebGL vertex payload (MBs of JSON); view(asset_thumb) shows the model",
    "POST /api/preview/mesh": "excluded: WebGL vertex payload (MBs of JSON); view(asset_thumb) shows the model",
    "POST /api/library/{item_id}/pose_vertices": "excluded: WebGL vertex payload (MBs of JSON); view(asset_thumb) shows the model",
    "GET /holoburn-sketchfab.user.js": "excluded: browser userscript installer for humans",
    "GET /api/library/userscript": "excluded: browser userscript installer for humans",
    "GET /api/shaders": "lookup",
    "POST /api/shaders": "shader",
    "POST /api/shaders/import": "shader",
    "DELETE /api/shaders/{shader_id}": "delete",
    "GET /api/projects": "lookup",
    "GET /api/projects/{project_id}": "lookup",
    "POST /api/projects": "project",
    "PATCH /api/projects/{project_id}": "project",
    "DELETE /api/projects/{project_id}": "delete",
    "GET /api/projects/{project_id}/thumbnail": "view",
    "GET /api/projects/{project_id}/export": "project",
    "POST /api/projects/import": "project",
    "GET /api/depth/status": "lookup",
    "GET /api/ai/status": "lookup",
    "POST /api/depth/estimate": "excluded: preview-only variant; estimate_depth then view(depth_map) does the same",
    "POST /api/ai/test": "excluded: settings diagnostics that exercise the stored keys",
    "POST /api/ai/generate-art": "ai_generate",
    "POST /api/ai/generate-3d": "ai_generate",
    "GET /api/mixtape/staging": "lookup",
    "POST /api/mixtape/staging/config": "mixtape",
    "POST /api/mixtape/staging/upload": "mixtape",
    "POST /api/mixtape/staging/from-library": "mixtape",
    "POST /api/mixtape/staging/convert": "excluded: a long background job; no assistant tool for it yet",
    "POST /api/mixtape/staging/album": "excluded: uploads a whole folder from the browser; mixtape add_file adds single files",
    "PATCH /api/mixtape/staging/file/{file_id}": "mixtape",
    "DELETE /api/mixtape/staging/file/{file_id}": "delete",
    "DELETE /api/mixtape/staging/tree": "excluded: removes an uploaded folder, and an assistant cannot upload a folder",
    "DELETE /api/mixtape/staging": "delete",
    "GET /api/render-worker/config": "excluded: carries the worker token; lookup(status) shows enabled and host only",
    "POST /api/render-worker/config": "excluded: carries the worker token; lookup(status) shows enabled and host only",
    "POST /api/render-worker/test": "excluded: carries the worker token; lookup(status) shows enabled and host only",
    "GET /api/render-worker/setup": "excluded: carries the worker token",
    "POST /api/render-worker/discover": "excluded: LAN scan for the HoloBurn UI; the worker URL and token are the owner's to set",
    "GET /api/burn-helper": "excluded: pairing the burn helper is the owner's to do",
    "POST /api/burn-helper/pair": "excluded: pairing the burn helper is the owner's to do",
    "POST /api/burn-helper/unpair": "excluded: pairing the burn helper is the owner's to do",
    **{f"POST /api/burn-helper/agent/{n}": "excluded: for the paired burn helper only, signed with its key" for n in ("hello", "poll", "result", "log", "file")},
    "GET /api/assistants": "excluded: key management stays human-only",
    "POST /api/assistants": "excluded: key management stays human-only",
    "PATCH /api/assistants/{key_id}": "excluded: key management stays human-only",
    "POST /api/assistants/{key_id}/revoke": "excluded: key management stays human-only",
    "DELETE /api/assistants/{key_id}": "excluded: key management stays human-only",
    "GET /api/activity": "excluded: the audit log stays human-only",
    "POST /api/burn-requests": "burn_iso",
    "GET /api/burn-requests/{request_id}": "burn_request_status",
    "GET /api/assistants/burn-requests": "excluded: approval is human-only by design",
    "POST /api/assistants/burn-requests/{request_id}/approve": "excluded: approval is human-only by design",
    "POST /api/assistants/burn-requests/{request_id}/deny": "excluded: approval is human-only by design",
    "GET /login": "excluded: the login page",
    "GET /healthz": "excluded: liveness check for containers and monitors",
    "GET /api/site-auth": "excluded: the site password and Burn PIN are human-only by design",
    "POST /api/site-auth/login": "excluded: the site password and Burn PIN are human-only by design",
    "POST /api/site-auth/logout": "excluded: the site password and Burn PIN are human-only by design",
    "POST /api/site-auth/password": "excluded: the site password and Burn PIN are human-only by design",
    "POST /api/site-auth/password/remove": "excluded: the site password and Burn PIN are human-only by design",
    "POST /api/site-auth/pin": "excluded: the site password and Burn PIN are human-only by design",
    "POST /api/site-auth/pin/remove": "excluded: the site password and Burn PIN are human-only by design",
    "POST /mcp": "n/a: the MCP endpoint itself",
    "GET /mcp": "n/a: the MCP endpoint itself",
    "DELETE /mcp": "n/a: the MCP endpoint itself",
    "GET /openapi.json": "excluded: API docs",
    "GET /docs": "excluded: API docs",
    "GET /docs/oauth2-redirect": "excluded: API docs",
    "GET /redoc": "excluded: API docs",
}

# `delete` types -> (endpoint function name, argument mapping). Checked by introspection in the tests.
DELETE_MAP: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "asset": ("delete_library_item", (("item_id", "id"),)),
    "asset_depth": ("delete_library_depth", (("item_id", "id"),)),
    "asset_profile": ("delete_library_profile", (("item_id", "id"), ("profile_id", "profile_id"))),
    "output": ("delete_output", (("item_id", "id"),)),
    "isos": ("iso_cleanup_run", ()),
    "project": ("api_delete_project", (("project_id", "id"),)),
    "shader": ("api_delete_shader", (("shader_id", "id"),)),
    "preset": ("delete_preset", (("preset_id", "id"),)),
    "batch_entry": ("delete_batch_entry", (("entry_id", "id"),)),
    "batch_reset": ("update_batch", ()),
    "mixtape_file": ("api_mixtape_delete_file", (("file_id", "id"),)),
    "mixtape_staging": ("api_mixtape_clear_staging", ()),
}

# Settings an agent may change. Never tokens, keys, ai_* or render_worker_* fields, and not
# burn_dummy (the owner's "simulate burns by default" safety switch).
SETTINGS_WRITE_FIELDS = (
    "burn_engine", "burn_speed", "cal_burn_speed", "burn_eject", "show_all_presets",
    "cal_timing_speed", "cal_geo_speed", "cal_preset_name", "cal_quadratic", "default_preset",
    "default_patterns", "default_off_mode", "default_detail", "default_distance", "default_coverage",
    "default_views", "default_turn", "default_no_test", "disc_grid_mm", "preview_quality",
    "model_optimize_budget", "depth_engine", "ui_theme", "ui_scheme",
)
# Settings an agent may read: the writable ones plus burn_dummy, delete_iso_after_burn, iso_auto_clean and rw_burn_approval (the owner's switches).
SETTINGS_FIELDS = SETTINGS_WRITE_FIELDS + ("burn_dummy", "delete_iso_after_burn", "iso_auto_clean", "rw_burn_approval")

_TAGS = {"type": "array", "items": {"type": "string"}, "maxItems": 12, "description": "Tags"}
_B64 = mcp_media.BASE64_SCHEMA_MAXLEN
_URL_OR_DATA = {
    "url": _s("Public http(s) URL to download", maxLength=2000),
    "data_base64": _s("File content, base64 (max 8 MiB; bigger files need url)", maxLength=_B64),
    "filename": _s("File name for data_base64, with extension", maxLength=200),
}
_CROP_KEYS = ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max")
_OUT_ID = "Output id from list_isos"


# What each action of the action-style tools reads. Anything else is refused, so it is never dropped without a word.
_PROJECT_FIELDS = ("name", "kind", "mode", "preset", "library_item_id", "shader_id", "params", "shader_params")
_UPLOAD = ("url", "data_base64", "filename")
_UPDATE_BATCH = ("code", "name", "total", "burned_good", "void_discs", "in_drive", "notes", "media_id", "media", "rewritable", "archived")
ACTION_ARGS: dict[str, dict[str, tuple[str, ...]]] = {
    "project": {
        "save": _PROJECT_FIELDS, "update": ("id", *_PROJECT_FIELDS), "save_from_output": ("output_id", *_PROJECT_FIELDS),
        "export": ("id", "output_id"), "import": _UPLOAD,
        "regenerate": ("id", "output_id", "overrides", *_PROJECT_FIELDS),  # it names what it cannot apply itself
    },
    "shader": {"save": ("id", "label", "description", "params"), "import": ("import_json",)},
    "preset": {
        "upload": ("scope", *_UPLOAD), "assign": ("preset_id", "assign_action", "target_batch_id"),
        "rename": ("preset_id", "new_name"), "set_lr_pair": ("preset_id", "pair"),
    },
    "output": {
        "rename": ("id", "name"),
        "apply_mixtape": ("id", "in_place", "volume_label", "zone", "include_guide", "outer_max_mb", "inner_max_mb",
                          "hidden", "share", "middle_mm"),
    },
    "mixtape": {
        "config": ("preset", "enabled", "volume_label", "zone", "include_guide", "include_playlist", "outer_max_mb", "inner_max_mb",
                   "player_auto", "dvd_player", "cd_player", "bd_player", "tv", "aspect", "keep_originals", "hidden", "share", "middle_mm"),
        "add_from_library": ("preset", "library_item_id", "folder"), "add_file": ("preset", "folder", *_UPLOAD),
        "update_file": ("preset", "file_id", "folder", "name"),
    },
    "batch": {
        "create": ("name", "total", "code", "notes", "media_id", "media", "in_drive", "from_drive", "rewritable"),
        "select": ("batch_id",), "update": _UPDATE_BATCH, "count": ("counter", "label"),
    },
    "calibrate": {
        "make_random_iso": ("media",), "timing": ("speed",), "geo": ("speed", "media", "ref_lba", "ranges", "max_targets"),
        "export_preset": ("preset_name", "sectors", "quadratic", "media"),
        "diffraction_test": ("name", "preset", "off_calibration", "pattern", "bdr_band_mode"),
    },
}


def _only(tool: str, args: dict[str, Any]) -> None:
    action = args["action"]
    extra = sorted(k for k, v in args.items() if k != "action" and v not in (None, "") and k not in ACTION_ARGS[tool][action])
    if extra:
        raise ToolError(f"{tool} action '{action}' does not take: {', '.join(extra)}")


def _need(action: str, args: dict[str, Any], *names: str) -> None:
    missing = [n for n in names if args.get(n) in (None, "")]
    if missing:
        raise ToolError(f"action '{action}' needs: {', '.join(names)}")


def _cap(value: Any, name: str) -> Any:
    if len(json.dumps(value, default=str)) > MAX_OBJ_BYTES:
        raise ToolError(f"'{name}' is too large (max {MAX_OBJ_BYTES // 1024} KB of JSON)")
    return value


def _slug_name(name: Any, fallback: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", str(name or fallback)).strip("-") or "project"


def _coerce(value: Any, ann: Any) -> Any:
    """Coerce a stored project value to the endpoint parameter's annotation (bool/int/float/str)."""
    if value is None:
        return None
    origin = typing.get_origin(ann)
    if origin is typing.Union:
        inner = [a for a in typing.get_args(ann) if a is not type(None)]
        ann = inner[0] if inner else str
    if isinstance(ann, str):  # postponed annotation
        ann = bool if "bool" in ann else int if "int" in ann else float if "float" in ann else str
    if ann is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if ann in (int, float):
        if isinstance(value, str) and not value.strip():
            return None
        try:
            return ann(float(value)) if ann is int else float(value)
        except (TypeError, ValueError):
            raise ToolError(f"cannot use {value!r} as a number")
    return str(value)


def _form_kwargs(fn: Callable[..., Any], merged: dict[str, Any]) -> dict[str, Any]:
    """Keep only the Form(...) parameters of an endpoint (drops File parameters and unknown keys)."""
    kw: dict[str, Any] = {}
    for name, p in inspect.signature(fn).parameters.items():
        if type(p.default).__name__ != "Form" or name not in merged:
            continue
        v = _coerce(merged[name], p.annotation)
        if v is not None:
            kw[name] = v
    return kw


# The assets a generator takes besides library_item_id. A project stores them in its params.
_SLOT_IDS = tuple(f"library_item_id_{n}" for n in range(1, 5)) + tuple(
    f"{role}_library_item_id" for role in ("depth_image", "depth_map", "sbs", "left", "right"))


def _regenerate_values(proj: dict[str, Any], kind: str, holo_old: dict[str, Any] | None = None) -> dict[str, Any]:
    """A saved project's values under the generator's Form names, so the build makes the same disc. Projects saved in
    the web UI keep some of them under the UI's names, and older projects miss the newer keys."""
    merged: dict[str, Any] = dict(proj.get("params") or {})
    mode = proj.get("mode") or merged.get("mode")
    if kind == "hologram":
        if mode:
            merged["mode"] = mode
        # Saved without a value: the old default (width: 50 mm, as the UI loads it), never today's Settings.
        for k, v in {**(holo_old or {}), "width": 50.0, "seam_feather": 0.0}.items():
            if merged.get(k) in (None, ""):
                merged[k] = v
        if proj.get("shader_id"):
            merged["shader_mode"] = proj["shader_id"]
        if mode == "depth" and merged.get("views_depth"):
            merged["views"] = merged["views_depth"]
        if merged.get("grating_pair") == "" and merged.get("grating_pair_source") == "explicit":
            merged["grating_pair"] = "AUTO"  # saved before AUTO was kept
    if kind == "zoetrope" and merged.get("sample_media"):
        merged["sample_video"] = merged["sample_media"]
    for k in ("preset", "library_item_id", "name"):
        if proj.get(k):
            merged[k] = proj[k]
    return merged


def _clamp_saved_place(merged: dict[str, Any], asked: dict[str, Any], limits: ModuleType, *, bdr: bool) -> None:
    """An older project can hold a hologram size or place past the limits. The disc builder stopped at them, so the limit
    itself makes the same disc. What the caller asks for now is left alone, and refused when it is too much."""
    full, large = (str(merged.get(k) or "").lower() in ("1", "true", "on", "yes") for k in ("full_disc", "large"))
    x, y = limits.hologram_moves(bdr=bdr, vertical=merged.get("parallax_axis") == "vertical", full=full)
    for k, (lo, hi) in {"width": limits.hologram_width(bdr=bdr, large=full or large), "move_x": x, "move_y": y}.items():
        try:
            value = float(merged[k])
        except (KeyError, TypeError, ValueError):
            continue
        if k not in asked and (value < lo or value > hi):
            merged[k] = min(hi, max(lo, value))


def _ignored_fields(patch: dict[str, Any], item: dict[str, Any]) -> list[str]:
    """The edit_asset fields the library did not take: an unknown shader, stereo flags on another kind, a built-in's name."""
    wrong = [k for k in ("name", "author", "notes") if k in patch and str(patch[k] or "").strip() != str(item.get(k) or "").strip()]
    if "tags" in patch and [str(t).strip() for t in patch["tags"] or [] if str(t).strip()][:12] != list(item.get("tags") or []):
        wrong.append("tags")
    wrong += [k for k in ("squeezed", "cross_eyed", "depth_invert") if k in patch and bool(patch[k]) != bool(item.get(k))]
    if "shader_mode" in patch and str(patch["shader_mode"]).strip().lower() != item.get("shader_mode"):
        wrong.append("shader_mode")
    return wrong


def _batch_view(b: dict[str, Any]) -> dict[str, Any]:
    out = _pick(b, ("id", "name", "total", "burned_good", "void_discs", "in_drive", "notes", "calibrated_preset", "media_id", "media", "rewritable", "archived"))
    if b.get("discs"):  # a rewritable batch: its disc slots and what each holds
        out["discs"] = [{k: d[k] for k in ("no", "id", "used", "holding", "outcome") if k in d} for d in b["discs"]]
    out["history"] = (b.get("history") or [])[-10:]
    return out


def _slim(res: Any, drop: tuple[str, ...] = ("projects", "presets", "shaders", "builtin", "custom")) -> Any:
    return {k: v for k, v in res.items() if k not in drop} if isinstance(res, dict) else res


def _origin() -> str:
    return (current_origin.get() or os.environ.get("HOLOBURN_PUBLIC_URL", "")).strip().rstrip("/")


def _output_url(output_id: str, filename: str) -> str:
    return f"/api/outputs/{quote(output_id)}/file/{quote(filename)}"


def build_extra_tools(srv: ModuleType) -> list[Tool]:
    tools: list[Tool] = []

    def tool(name: str, title: str, description: str, schema: dict[str, Any], **kw: Any):
        def deco(fn):
            tools.append(Tool(name, title, description, schema, fn, **kw))
            return fn
        return deco

    def default_preset() -> str:
        return srv.work_preset()

    def settings_view() -> dict[str, Any]:
        s = srv._load_settings()
        out = {k: s[k] for k in SETTINGS_FIELDS if k in s}
        out["lr_pairs"] = s.get("lr_pairs") if isinstance(s.get("lr_pairs"), dict) else {}
        return out

    def item_view(meta: dict[str, Any]) -> dict[str, Any]:
        return _pick(meta, LIB_FIELDS)

    # ───────────────────────── lookup ─────────────────────────

    @tool("lookup", "Look things up",
          "Read HoloBurn state. what=status (version, depth/AI/worker readiness, job counts); settings; shaders; "
          "shader (needs id); projects; project (id); output (id; full list_isos entry); output_project (id); "
          "output_mixtape (id, verify); iso_cleanup (room the ISOs take, and what deleting burned, rebuildable ones frees); "
          "batches; batch; calibration; mixtape (preset); bluray_carriers.",
          _obj({
              "what": _s("What to read", enum=["status", "settings", "shaders", "shader", "projects", "project", "output",
                                              "output_project", "output_mixtape", "iso_cleanup", "batches", "batch", "calibration",
                                              "mixtape", "bluray_carriers"]),
              "id": _s("Its id", maxLength=200),
              "preset": _s("Preset", maxLength=80),
              "verify": _b("Check the ISO too (slow)"),
              "include_unburned": _b("Count unburned ISOs too"),
          }, ("what",)), read_only=True)
    async def t_lookup(args: dict[str, Any]) -> Any:
        what = args["what"]
        id_ = args.get("id")
        if what in ("shader", "project", "output", "output_project", "output_mixtape") and not id_:
            raise ToolError(f"what '{what}' needs: id")
        if what == "status":
            s = srv._load_settings()
            ai = await call_endpoint(srv.api_ai_status)
            url = str(s.get("render_worker_url") or "")
            jobs = list(srv.JOBS.values())
            return {
                "version": str(getattr(srv.app, "version", "")),
                "depth": await call_endpoint(srv.api_depth_status),
                "ai": {
                    "enabled": ai.get("enabled"), "image_provider": ai.get("image_provider"),
                    "model3d_provider": ai.get("mesh_provider"), "image_configured": ai.get("image_configured"),
                    "model3d_configured": ai.get("mesh_configured"),
                },
                "render_worker": {"enabled": bool(s.get("render_worker_enabled")), "host": urlsplit(url).netloc if url else ""},
                "jobs": {"queued": sum(j.status == "queued" for j in jobs), "running": sum(j.status == "running" for j in jobs)},
            }
        if what == "settings":
            return settings_view()
        if what == "shaders":
            return {"shaders": (await call_endpoint(srv.api_list_shaders))["shaders"]}
        if what == "shader":
            found = next((x for x in (await call_endpoint(srv.api_list_shaders))["shaders"] if x.get("id") == str(id_).lower()), None)
            if not found:
                raise ToolError("Shader not found")
            return found
        if what == "projects":
            return await call_endpoint(srv.api_list_projects)
        if what == "project":
            return await call_endpoint(srv.api_get_project, project_id=id_)
        if what == "output":
            found = next((x for x in (await call_endpoint(srv.list_outputs))["items"] if x.get("id") == id_), None)
            if not found:
                raise ToolError("Output not found")
            return found
        if what == "output_project":
            return await call_endpoint(srv.api_get_output_project, item_id=id_)
        if what == "output_mixtape":
            return await call_endpoint(srv.api_get_output_mixtape, item_id=id_, verify=bool(args.get("verify")))
        if what == "iso_cleanup":
            return await call_endpoint(srv.iso_cleanup_report, include_unburned=bool(args.get("include_unburned")))
        if what == "batches":
            return await call_endpoint(srv.list_batches)
        if what == "batch":
            return await call_endpoint(srv.get_batch)
        if what == "calibration":
            return await call_endpoint(srv.calibrate_status)
        if what == "mixtape":
            return await call_endpoint(srv.api_mixtape_get_staging, preset=args.get("preset") or default_preset())
        return await call_endpoint(srv.bluray_carriers)

    # ───────────────────────── view (images) ─────────────────────────

    async def encode_resp(resp: Any, max_px: int, name: str, url: str, images_only: bool = True) -> tuple[str, bytes, dict[str, Any]]:
        src, _mime = mcp_media.response_bytes(resp)
        if images_only and isinstance(src, os.PathLike) and src.suffix.lower() not in mcp_media.IMAGE_EXTS:
            raise ToolError(f"{src.name} is not an image; only images can be viewed (use asset_thumb for models and videos)")
        mime, data, w, h = await mcp_media.encode_image(src, max_px)
        return mime, data, {"name": name, "width": w, "height": h, "url": url}

    async def led_render(args: dict[str, Any], extra: dict[str, Any]) -> Any:
        """view output_hologram: the server-side Physical LED render of an output's disc-layout preview (spec 11.5)."""
        id_ = args["id"]
        entry = next((x for x in (await call_endpoint(srv.list_outputs))["items"] if x.get("id") == id_), None)
        if entry is None:
            raise ToolError("Output not found")
        available = [p.rsplit("/", 1)[-1] for p in entry.get("previews") or [] if p.lower().endswith(".png")]
        extra["available"] = available
        file = args.get("file") or (available[0] if available else None)
        if not file or str(file) not in available:
            raise ToolError("this output has no such preview image; see 'available'" if file else "this output has no preview images")
        out_dir = Path(srv.OUTPUTS_DIR) / id_
        is_bdr = str(entry.get("media_type") or "").lower().startswith("bd")
        off_mode = "dark" if is_bdr else args.get("off_mode")  # a BD-R background is always the dark carrier
        if not off_mode:
            off_mode = "dark"
            try:
                proj = out_dir / "project.json"
                if proj.is_file() and proj.stat().st_size <= 1_000_000:
                    om = ((json.loads(proj.read_text(encoding="utf-8")).get("params") or {}).get("off_mode"))
                    off_mode = om if om in ("dark", "fixed", "mix") else "dark"
            except (OSError, ValueError, AttributeError):
                pass
        size = holo_preview.clamp_size(args.get("max_px"))
        base = {"led_el_deg": int(args.get("led_el", 62)), "tilt_deg": float(args.get("tilt", 0)), "spin_deg": int(args.get("spin", 0)),
                "off_mode": off_mode, "view_dist_cm": 40, "is_bdr": is_bdr, "size": size}
        if entry.get("parallax_axis") == "vertical":  # the preview is already turned; tilt moves toward/away
            base["tilt_axis"] = "vertical"
        azimuths = [0, 90, 180, 270] if args.get("sweep") else [int(args.get("led_az", 0))]
        images: list[tuple[str, bytes, dict[str, Any]]] = []
        renders: list[dict[str, Any]] = []
        actor = current_actor.get()
        key_id = actor.key_id if actor is not None else ""
        for az in azimuths:
            params = {**base, "led_az_deg": az}
            src = out_dir / str(file)
            if not holo_preview.is_cached(Path(srv.DATA_DIR), id_, src, params):
                wait = _led_budget_take(key_id)
                if wait:
                    raise ToolError(f"Too many new LED renders: at most {LED_RENDERS_PER_MIN} a minute per key. "
                                    f"Wait {wait} s, or repeat earlier parameters (those come from the cache)")
            try:
                async with mcp_media._decode_semaphore():  # one image job at a time (RAM)
                    path, cached = await asyncio.to_thread(
                        holo_preview.render_to_cache, Path(srv.DATA_DIR), id_, out_dir / str(file), str(entry.get("kind") or ""), params)
            except holo_preview.PreviewError as exc:
                raise ToolError(str(exc)) from exc
            mime, data, w, h = await mcp_media.encode_image(path, size)
            images.append((mime, data, {"name": f"hologram-az{az}.png", "width": w, "height": h, "url": _output_url(id_, str(file))}))
            renders.append({"led_az": az, "led_el": base["led_el_deg"], "tilt": base["tilt_deg"], "spin": base["spin_deg"],
                            "off_mode": off_mode, "is_bdr": is_bdr, "disc_frac": holo_preview.DISC_FRAC[str(entry.get("kind"))],
                            "size": size, "cached": cached})
        extra["render"] = renders[0] if len(renders) == 1 else renders
        return ToolResult(extra, images)

    @tool("view", "View an image",
          "Return images you can look at. target: asset_thumb|asset_image|depth_map (id=library item), asset_file "
          "(id + file, e.g. depth.png or frame_3.png), output_preview (id=output; optional file, else the first "
          "max_images PNGs), output_hologram (id=output: a server-side Physical LED look of its disc layout; led_az, "
          "led_el, tilt, spin, off_mode, sweep for 4 LED angles; not a grating simulation), project_thumb "
          "(id=project), zoetrope_preview (id=library video; frames, invert, threshold).",
          _obj({
              "target": _s("What to view", enum=["asset_thumb", "asset_image", "asset_file", "depth_map", "output_preview",
                                                 "output_hologram", "project_thumb", "zoetrope_preview"]),
              "id": _s("Library item, output or project id", maxLength=200),
              "file": _s("File name inside the item (asset_file, output_preview)", maxLength=200),
              "max_images": _i("output_preview: how many PNGs (default 1)", minimum=1, maximum=4),
              "max_px": _i("Longest edge in pixels (default 1024)", minimum=16, maximum=1568),
              "frames": _i("zoetrope_preview frame count", minimum=6, maximum=120),
              "invert": _b("zoetrope_preview: invert"),
              "threshold": _n("zoetrope_preview threshold 0..1", minimum=0, maximum=1),
              "led_az": _i("output_hologram: LED azimuth degrees (default 0)", minimum=0, maximum=359),
              "led_el": _i("output_hologram: LED elevation degrees (default 62)", minimum=10, maximum=89),
              "tilt": _n("output_hologram: view tilt degrees (default 0)", minimum=-45, maximum=45),
              "spin": _i("output_hologram: disc spin degrees (default 0)", minimum=0, maximum=359),
              "off_mode": _s("output_hologram: off-state look (default: from the output)", enum=["dark", "fixed", "mix"]),
              "sweep": _b("output_hologram: 4 images at LED azimuths 0, 90, 180, 270"),
          }, ("target", "id")), read_only=True)
    async def t_view(args: dict[str, Any]) -> Any:
        target, id_ = args["target"], args["id"]
        max_px = int(args.get("max_px") or 1024)
        file = args.get("file")
        images: list[tuple[str, bytes, dict[str, Any]]] = []
        extra: dict[str, Any] = {"target": target, "id": id_}
        if target == "asset_thumb":
            resp = await call_endpoint(srv.get_library_thumb, item_id=id_)
            images.append(await encode_resp(resp, max_px, "thumb.png", f"/api/library/{quote(id_)}/thumb"))
        elif target == "asset_image":
            resp = await call_endpoint(srv.get_library_asset_file, item_id=id_)
            images.append(await encode_resp(resp, max_px, "asset", f"/api/library/{quote(id_)}/asset"))
        elif target in ("asset_file", "depth_map"):
            if target == "asset_file":
                _need(target, args, "file")
            file = file if target == "asset_file" else "depth.png"
            resp = await call_endpoint(srv.get_library_subfile, item_id=id_, subpath=file)
            images.append(await encode_resp(resp, max_px, _base_name(file), f"/api/library/{quote(id_)}/file/{quote(file)}"))
        elif target == "project_thumb":
            resp = await call_endpoint(srv.api_project_thumbnail, project_id=id_)
            images.append(await encode_resp(resp, max_px, "thumb.png", f"/api/projects/{quote(id_)}/thumbnail"))
        elif target == "zoetrope_preview":
            thr = args.get("threshold")
            resp = await call_endpoint(srv.preview_zoetrope, frames=int(args.get("frames") or 16), invert=bool(args.get("invert")),
                                       threshold=str(thr) if thr is not None else "0.5", library_item_id=id_)
            images.append(await encode_resp(resp, max_px, "zoetrope-preview.png", f"/api/library/{quote(id_)}/thumb", images_only=False))
        elif target == "output_hologram":
            return await led_render(args, extra)
        else:  # output_preview
            entry = next((x for x in (await call_endpoint(srv.list_outputs))["items"] if x.get("id") == id_), None)
            if entry is None:
                raise ToolError("Output not found")
            available = [p.rsplit("/", 1)[-1] for p in entry.get("previews") or [] if p.lower().endswith(".png")]
            extra["available"] = available
            if file:
                if not str(file).lower().endswith(".png"):
                    raise ToolError("only PNG previews can be viewed; burn_iso takes the output id for the ISO")
                names = [str(file)]
            else:
                names = available[: int(args.get("max_images") or 1)]
            if not names:
                raise ToolError("this output has no preview images")
            for fname in names:
                resp = await call_endpoint(srv.get_output_file, item_id=id_, filename=fname)
                images.append(await encode_resp(resp, max_px, fname, _output_url(id_, fname)))
        return ToolResult(extra, images)

    # ───────────────────────── library editing ─────────────────────────

    @tool("edit_asset", "Edit a library asset",
          "Change an Asset Library item: metadata, model pose/shader/front orientation, crop_box, then optionally "
          "level_floor, optimize_faces and save_profile (in that order; absent steps are skipped). preview:true also "
          "returns the new thumbnail. Built-ins keep name/notes/tags.",
          _obj({
              "id": _s("Library item id", maxLength=120),
              "name": _s("Name", maxLength=120), "notes": _s("Notes", maxLength=1000), "author": _s("Author", maxLength=120),
              "tags": _TAGS,
              "squeezed": _b("Stereo: squeezed side-by-side"), "cross_eyed": _b("Stereo: cross-eyed order"),
              "depth_invert": _b("Image: invert its depth map"),
              "pose_index": _i("Animation pose index", minimum=0), "pose_time": _n("Animation time 0..1", minimum=0, maximum=1),
              "hidden_parts": {"type": "array", "items": {"type": "string"}, "maxItems": 128, "description": "Hidden mesh part names"},
              "shader_mode": _s("Shader id from lookup(shaders)", maxLength=64),
              "front_yaw": _n("Front yaw degrees", minimum=-180, maximum=180),
              "front_pitch": _n("Front pitch degrees", minimum=-90, maximum=90),
              "front_roll": _n("Front roll degrees", minimum=-180, maximum=180),
              "crop_box": {"type": "object", "description": "Crop fractions 0..1: x_min x_max y_min y_max z_min z_max"},
              "level_floor": _b("Detect the floor and straighten pitch/roll (models)"),
              "optimize_faces": _i("Decimate the model to this many faces", minimum=10000, maximum=250000),
              "save_profile": {"type": "object", "description": "{id?, name, target_tab: hologram|tilt|art2d|zoetrope, mode, params{}}"},
              "preview": _b("Also return the new thumbnail"),
          }, ("id",)))
    async def t_edit_asset(args: dict[str, Any]) -> Any:
        id_ = args["id"]
        patch_keys = ("name", "notes", "author", "tags", "squeezed", "cross_eyed", "depth_invert", "pose_index", "pose_time",
                      "hidden_parts", "shader_mode", "front_yaw", "front_pitch", "front_roll", "crop_box")
        patch = {k: args[k] for k in patch_keys if k in args}
        if "crop_box" in patch:
            cb = _cap(patch["crop_box"], "crop_box")
            bad = [k for k in cb if k not in _CROP_KEYS]
            if bad:
                raise ToolError(f"crop_box: unknown keys {bad}; use {list(_CROP_KEYS)}")
            for k, v in cb.items():
                if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 1:
                    raise ToolError(f"crop_box.{k} must be a number from 0 to 1")
        prof = args.get("save_profile")
        if prof is not None:
            _cap(prof, "save_profile")
            if not isinstance(prof.get("name"), str) or not prof["name"].strip():
                raise ToolError("save_profile needs a name")
            if prof.get("target_tab", "hologram") not in ("hologram", "tilt", "art2d", "zoetrope"):
                raise ToolError("save_profile.target_tab must be hologram, tilt, art2d or zoetrope")
            if prof.get("params") is not None and not isinstance(prof["params"], dict):
                raise ToolError("save_profile.params must be an object")
        out: dict[str, Any] = {"ok": True, "thumb_updated": False}
        if patch:
            res = await call_endpoint(srv.update_library_item, item_id=id_, payload=patch)
            out["thumb_updated"] = bool(res.get("thumb_updated"))
        if args.get("level_floor"):
            res = await call_endpoint(srv.auto_level_library_item, item_id=id_, payload=None)
            out["level"] = {k: v for k, v in res.items() if k not in ("item", "ok")}
            out["thumb_updated"] = out["thumb_updated"] or bool(res.get("found"))
        if args.get("optimize_faces"):
            res = await call_endpoint(srv.optimize_library_item, item_id=id_, payload={"target_faces": int(args["optimize_faces"])})
            out["optimize"] = {k: v for k, v in res.items() if k not in ("item", "ok")}
            out["thumb_updated"] = True
        if prof is not None:
            res = await call_endpoint(srv.save_library_profile, item_id=id_, payload={k: prof[k] for k in ("id", "name", "target_tab", "mode", "params") if k in prof})
            out["profile"] = res.get("profile")
        out["item"] = (await call_endpoint(srv.get_library_item, item_id=id_))["item"]
        ignored = _ignored_fields(patch, out["item"])
        if ignored:
            out["ignored"] = ignored  # the rest was applied
        images = []
        if args.get("preview"):
            resp = await call_endpoint(srv.get_library_thumb, item_id=id_)
            images.append(await encode_resp(resp, 768, "thumb.png", f"/api/library/{quote(id_)}/thumb"))
        return ToolResult(out, images) if images else out

    @tool("create_compound_asset", "Create a compound asset",
          "Combine existing library images into a stereo pair (2 items; stereo_layout sbs or lr), frame set, "
          "tilt set or frame-animation video. To use new files, import them first.",
          _obj({
              "kind": _s("Compound kind", enum=["stereo", "frames", "tilt_set", "video"]),
              "source_item_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 120, "description": "Library image ids in order"},
              "name": _s("Name", maxLength=120), "notes": _s("Notes", maxLength=1000), "tags": _TAGS,
              "stereo_layout": _s("stereo: sbs (one image) or lr (two images)", enum=["sbs", "lr"]),
              "squeezed": _b("stereo sbs: squeezed"), "cross_eyed": _b("stereo: cross-eyed"),
              "fps": _n("video: frames per second", minimum=1, maximum=60),
          }, ("kind", "source_item_ids")))
    async def t_create_compound(args: dict[str, Any]) -> Any:
        kw: dict[str, Any] = {"kind": args["kind"], "source_item_ids": ",".join(args["source_item_ids"])}
        for k in ("name", "notes", "stereo_layout", "squeezed", "cross_eyed", "fps"):
            if k in args:
                kw[k] = args[k]
        if "tags" in args:
            kw["tags"] = ",".join(str(t).replace(",", " ") for t in args["tags"])
        res = await call_endpoint(srv.create_compound_library_item, **kw)
        return {"ok": True, "item": item_view(res.get("item") or {})}

    @tool("set_depth_map", "Attach a depth map",
          "Set the depth map of an Image asset from another library image (source_library_item_id), a url, or "
          "data_base64+filename (png/jpg/webp, max 32 MiB by url).",
          _obj({"id": _s("Image item id", maxLength=120),
                "source_library_item_id": _s("Library image to use as depth map", maxLength=120), **_URL_OR_DATA}, ("id",)),
          open_world=True)
    async def t_set_depth_map(args: dict[str, Any]) -> Any:
        src = args.get("source_library_item_id")
        if src and (args.get("url") or args.get("data_base64")):
            raise ToolError("give one of source_library_item_id, url, or data_base64+filename")
        up = None
        try:
            if not src:
                up = await mcp_media.upload_from_args(args, mcp_media.CAP_IMAGE, mcp_media.IMAGE_EXTS)
            res = await call_endpoint(srv.attach_library_depth, item_id=args["id"], depth_file=up, source_library_item_id=src)
        finally:
            await mcp_media.close_uploads(up)
        return {"ok": True, "item": item_view(res.get("item") or {})}

    @tool("ai_generate", "Generate art or a 3D model with AI",
          "Uses the OWNER'S PAID AI credits: ask the user first. kind=art makes a hologram-ready image (waits for it); "
          "kind=model3d starts a job that imports a GLB. Needs AI enabled in Settings (lookup status).",
          _obj({
              "kind": _s("What to generate", enum=["art", "model3d"]),
              "prompt": _s("Prompt", maxLength=2000),
              "name": _s("Library name", maxLength=120), "tags": _TAGS,
              "optimize_for_holo": _b("art: high-contrast hologram look (default true)"),
              "auto_depth": _b("art: also estimate a depth map (default true)"),
              "ref_library_item_id": _s("model3d: reference image item id", maxLength=120),
          }, ("kind", "prompt")), open_world=True)
    async def t_ai_generate(args: dict[str, Any]) -> Any:
        tags = ",".join(str(t).replace(",", " ") for t in (args.get("tags") or []))
        if args["kind"] == "art":
            res = await call_endpoint(srv.api_ai_generate_art, prompt=args["prompt"], name=args.get("name", ""), tags=tags,
                                      optimize_for_holo=args.get("optimize_for_holo", True), auto_depth=args.get("auto_depth", True))
        else:
            res = await call_endpoint(srv.api_ai_generate_3d, prompt=args["prompt"], name=args.get("name", ""), tags=tags,
                                      ref_library_item_id=args.get("ref_library_item_id"))
        if isinstance(res, dict) and res.get("status") and res.get("id") and "item" not in res:
            return _job_summary(res)
        res = res if isinstance(res, dict) else {}
        out: dict[str, Any] = {"ok": True, **{k: res[k] for k in ("job_id", "depth_attached", "depth_error") if k in res}}
        if res.get("item"):  # a 3D model is only a job so far
            out["item"] = item_view(res["item"])
        return out

    # ───────────────────────── projects, shaders, presets ─────────────────────────

    @tool("project", "Saved projects",
          "Manage saved projects. save (name, kind, params...); update (id + changed fields); save_from_output "
          "(output_id: save that disc's project); export (id or output_id: returns a download URL for the .holoburn "
          "bundle); import (url or data_base64+filename, max 200 MiB by url); regenerate (id or output_id, optional "
          "overrides{}: re-runs the build, returns a job).",
          _obj({
              "action": _s("What to do", enum=["save", "update", "save_from_output", "export", "import", "regenerate"]),
              "id": _s("Project id", maxLength=200), "output_id": _s(_OUT_ID, maxLength=200),
              "name": _s("Project name", maxLength=120),
              "kind": _s("Disc type", enum=["hologram", "tilt", "art2d", "zoetrope"]),
              "mode": _s("Mode (model, depth, sbs, two, frames, ...)", maxLength=40),
              "preset": _s("Disc preset", maxLength=80), "library_item_id": _s("Library item", maxLength=120),
              "shader_id": _s("Shader id", maxLength=64),
              "params": {"type": "object", "description": "Generator form values"},
              "shader_params": {"type": "object", "description": "Shader parameters"},
              "overrides": {"type": "object", "description": "regenerate: values replacing the project's"},
              **_URL_OR_DATA,
          }, ("action",)), open_world=True)
    async def t_project(args: dict[str, Any]) -> Any:
        _only("project", args)
        action = args["action"]
        for k in ("params", "shader_params", "overrides"):
            if k in args:
                _cap(args[k], k)
        body = {k: args[k] for k in _PROJECT_FIELDS if k in args}
        if action == "save":
            res = await call_endpoint(srv.api_save_project, payload=body)
            return {"ok": True, "project": res["project"]}
        if action == "update":
            _need(action, args, "id")
            if "params" in body or "library_item_id" in body:
                old = await call_endpoint(srv.api_get_project, project_id=args["id"])
                params = dict(old.get("params") or {})
                if body.get("library_item_id") not in (None, old.get("library_item_id")):
                    params = {k: v for k, v in params.items() if k not in _SLOT_IDS}  # they belonged to the old asset
                sent = body.get("params") or {}
                params.update(sent)
                if "views" in sent and "views_depth" not in sent and "views_depth" in params:
                    params["views_depth"] = sent["views"]
                body["params"] = params
                if sent.get("shader_mode") and "shader_id" not in body:
                    body["shader_id"] = sent["shader_mode"]
            res = await call_endpoint(srv.api_update_project, project_id=args["id"], payload=body)
            return {"ok": True, "project": res["project"]}
        if action == "save_from_output":
            _need(action, args, "output_id")
            proj = await call_endpoint(srv.api_get_output_project, item_id=args["output_id"])
            proj = {k: v for k, v in proj.items() if k != "id"}
            proj.update(body)
            res = await call_endpoint(srv.api_save_project, payload=proj)
            return {"ok": True, "project": res["project"]}
        if action == "export":
            if not args.get("id") and not args.get("output_id"):
                raise ToolError("action 'export' needs: id or output_id")
            if args.get("id"):
                proj = await call_endpoint(srv.api_get_project, project_id=args["id"])
                path = f"/api/projects/{quote(args['id'])}/export"
            else:
                proj = await call_endpoint(srv.api_get_output_project, item_id=args["output_id"])
                path = f"/api/outputs/{quote(args['output_id'])}/export-project"
            return {"ok": True, "download_url": _origin() + path, "filename": _slug_name(proj.get("name"), args.get("id") or args.get("output_id")) + ".holoburn",
                    "note": "Anonymous HoloBurn URL: it does not work behind proxy auth."}
        if action == "import":
            up = None
            try:
                up = await mcp_media.upload_from_args(args, mcp_media.CAP_PROJECT, (".holoburn", ".zip"))
                res = await call_endpoint(srv.api_import_project, file=up)
            finally:
                await mcp_media.close_uploads(up)
            return {"ok": True, "project": res["project"]}
        # regenerate
        if not args.get("id") and not args.get("output_id"):
            raise ToolError("action 'regenerate' needs: id or output_id")
        if args.get("id"):
            proj = await call_endpoint(srv.api_get_project, project_id=args["id"])
        else:
            proj = await call_endpoint(srv.api_get_output_project, item_id=args["output_id"])
        endpoints = {"hologram": srv.generate_hologram, "tilt": srv.generate_tilt, "art2d": srv.generate_art2d, "zoetrope": srv.generate_zoetrope}
        kind = str(proj.get("kind") or "hologram")
        fn = endpoints.get(kind)
        if fn is None:
            raise ToolError(f"project kind '{kind}' cannot be regenerated")
        merged = _regenerate_values(proj, kind, srv.HOLO_FIXED_DEFAULTS)
        forms = {n for n, p in inspect.signature(fn).parameters.items() if type(p.default).__name__ == "Form"}
        # What the caller changes: the top-level arguments first, then overrides.
        asked = {k: args[k] for k in ("name", "preset", "library_item_id") if k in args}
        asked.update(args.get("params") or {})
        if "mode" in args:
            asked["mode"] = args["mode"]
        if "shader_id" in args:
            asked["shader_mode"] = args["shader_id"]
        asked.update(args.get("overrides") or {})
        unknown = sorted(k for k in asked if k not in forms)
        unknown += ["shader_params"] if "shader_params" in args else []
        unknown += ["kind"] if args.get("kind") not in (None, kind) else []
        if unknown:
            raise ToolError(f"regenerate cannot apply: {', '.join(unknown)}. A {kind} disc takes: {', '.join(sorted(forms))}")
        if "library_item_id" in asked:
            merged = {k: v for k, v in merged.items() if k not in _SLOT_IDS}
        merged.update(asked)
        if kind == "hologram":
            _clamp_saved_place(merged, asked, srv.gen_limits, bdr=srv.is_bdr_preset(str(merged.get("preset") or ""), srv.PRESETS_DIR))
        kw = _form_kwargs(fn, merged)
        await check_queue(srv)
        return _job_summary(await call_endpoint(fn, **kw))

    @tool("shader", "Custom shaders",
          "save (label, optional id/description/params{}: creates or replaces a custom shader) or import "
          "(import_json: the JSON file the UI exports). Built-in shaders cannot be changed.",
          _obj({
              "action": _s("What to do", enum=["save", "import"]),
              "id": _s("Shader id (to replace one)", maxLength=64), "label": _s("Shader name", maxLength=64),
              "description": _s("Description", maxLength=180),
              "params": {"type": "object", "description": "Shader parameters"},
              "import_json": _s("Exported shader JSON as a string", maxLength=262144),
          }, ("action",)))
    async def t_shader(args: dict[str, Any]) -> Any:
        _only("shader", args)
        if args["action"] == "save":
            _need("save", args, "label")
            _cap(args.get("params") or {}, "params")
            res = await call_endpoint(srv.api_save_shader, payload={k: args[k] for k in ("id", "label", "description", "params") if k in args})
            return {"ok": True, "shader": res["shader"]}
        _need("import", args, "import_json")
        try:
            doc = json.loads(args["import_json"])
        except ValueError as exc:
            raise ToolError(f"import_json is not valid JSON: {exc}")
        res = await call_endpoint(srv.api_import_shaders, payload=doc)
        return {"ok": True, "imported": res.get("imported"), "count": res.get("count")}

    @tool("preset", "Disc presets",
          "upload (url or data_base64+filename .json, scope batch|shared); assign (preset_id, assign_action, "
          "target_batch_id); rename (preset_id, new_name); set_lr_pair (preset_id, pair; empty pair clears).",
          _obj({
              "action": _s("What to do", enum=["upload", "assign", "rename", "set_lr_pair"]),
              "preset_id": _s("Preset id", maxLength=80), "new_name": _s("New name", maxLength=80),
              "assign_action": _s("assign: how", enum=["make_shared", "make_batch", "duplicate"]),
              "target_batch_id": _s("Batch id", maxLength=40),
              "scope": _s("upload: batch or shared", enum=["batch", "shared"]),
              "pair": _s("L/R grating pair, e.g. 'B9,92'", maxLength=10),
              **_URL_OR_DATA,
          }, ("action",)), open_world=True)
    async def t_preset(args: dict[str, Any]) -> Any:
        _only("preset", args)
        action = args["action"]

        def brief(res: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True, "presets": [_pick(p, ("id", "name", "scope", "custom")) for p in res.get("presets") or []]}

        if action == "upload":
            up = None
            try:
                up = await mcp_media.upload_from_args(args, mcp_media.CAP_PRESET, (".json",))
                res = await call_endpoint(srv.upload_preset, file=up, scope=args.get("scope", "batch"))
            finally:
                await mcp_media.close_uploads(up)
            return {"ok": True, "presets": [p.get("id") for p in res.get("presets") or []]}
        if action == "assign":
            _need(action, args, "preset_id", "assign_action")
            if args["assign_action"] == "duplicate":
                _need(action, args, "target_batch_id")
            return brief(await call_endpoint(srv.assign_preset, preset_id=args["preset_id"], action=args["assign_action"],
                                             target_batch_id=args.get("target_batch_id")))
        if action == "rename":
            _need(action, args, "preset_id", "new_name")
            return brief(await call_endpoint(srv.rename_preset, preset_id=args["preset_id"], new_name=args["new_name"]))
        _need(action, args, "preset_id")
        return await call_endpoint(srv.post_settings_lr_pair, preset=args["preset_id"], pair=args.get("pair", ""))

    # ───────────────────────── outputs, mixtape, batches ─────────────────────────

    @tool("output", "Rename or splice an output",
          "rename (id, name) or apply_mixtape (id; ring limits in MB): "
          "splice staged Mixtape into the ISO (rebuilds a CD).",
          _obj({
              "action": _s("What to do", enum=["rename", "apply_mixtape"]),
              "id": _s(_OUT_ID, maxLength=200), "name": _s("New name", maxLength=80),
              "in_place": _b("false: make a copy"),
              "include_guide": {"type": "boolean"},
              "volume_label": {"type": "string", "maxLength": 32},
              "zone": _s("Ring", enum=["outer", "inner", "both", "middle"]),
              "outer_max_mb": {"type": "number"}, "inner_max_mb": {"type": "number"},
              "hidden": {"type": "boolean"}, "share": {"type": "number"}, "middle_mm": {"type": "number"},
          }, ("action", "id")))
    async def t_output(args: dict[str, Any]) -> Any:
        _only("output", args)
        if args["action"] == "rename":
            _need("rename", args, "name")
            return await call_endpoint(srv.rename_output, item_id=args["id"], name=args["name"])
        kw = {k: args[k] for k in ACTION_ARGS["output"]["apply_mixtape"][1:] if k in args}
        return _job_summary(await call_endpoint(srv.api_apply_mixtape_to_output, item_id=args["id"], **kw))

    @tool("mixtape", "Mixtape staging",
          "Stage data files for ISOs. config; add_from_library "
          "(library_item_id); add_file (url or data_base64+filename; url max 1 GiB); update_file "
          "(file_id, folder, name). dvd_player: DVD-Video. cd_player: audio CD. "
          "hidden (experimental): picture through the files, share 0.1-0.5. middle_mm 0: centred. "
          "bd_player: film (BD, AVCHD on DVD). player_auto picks one.",
          _obj({
              "action": _s("Action", enum=["config", "add_from_library", "add_file", "update_file"]),
              "preset": _s("Disc preset", maxLength=80),
              "enabled": _b("For new ISOs"), "include_guide": {"type": "boolean"}, "include_playlist": {"type": "boolean"},
              "volume_label": {"type": "string", "maxLength": 32}, "zone": _s("Ring", enum=["outer", "inner", "both", "middle"]),
              "outer_max_mb": {"type": "number"}, "inner_max_mb": {"type": "number"},
              "hidden": {"type": "boolean"}, "share": {"type": "number"}, "middle_mm": {"type": "number"},
              "player_auto": {"type": "boolean"}, "dvd_player": {"type": "boolean"}, "cd_player": {"type": "boolean"}, "bd_player": {"type": "boolean"}, "keep_originals": {"type": "boolean"},
              "tv": {"enum": ["pal", "ntsc"]}, "aspect": {"enum": ["16:9", "4:3"]},
              "library_item_id": _s("Library item", maxLength=120), "file_id": _s("File id", maxLength=40),
              "folder": _s("Or auto", maxLength=80), "name": _s("File name", maxLength=200),
              **_URL_OR_DATA,
          }, ("action",)), open_world=True)
    async def t_mixtape(args: dict[str, Any]) -> Any:
        _only("mixtape", args)
        action = args["action"]
        preset = args.get("preset") or default_preset()
        if action == "config":
            keys = ("enabled", "volume_label", "zone", "include_guide", "include_playlist", "outer_max_mb", "inner_max_mb",
                    "player_auto", "dvd_player", "cd_player", "bd_player", "tv", "aspect", "keep_originals",
                    "hidden", "share", "middle_mm")
            kw = {k: args[k] for k in keys if k in args}
            return await call_endpoint(srv.api_mixtape_update_config, preset=preset, **kw)
        if action == "add_from_library":
            _need(action, args, "library_item_id")
            return await call_endpoint(srv.api_mixtape_add_from_library, library_item_id=args["library_item_id"], folder=args.get("folder"), preset=preset)
        if action == "update_file":
            _need(action, args, "file_id")
            return await call_endpoint(srv.api_mixtape_update_file, file_id=args["file_id"], folder=args.get("folder"), name=args.get("name"), preset=preset)
        up = None
        try:
            up = await mcp_media.upload_from_args(args, mcp_media.CAP_MIXTAPE)
            return await call_endpoint(srv.api_mixtape_upload_files, files=[up], folder=args.get("folder"), preset=preset)
        finally:
            await mcp_media.close_uploads(up)

    @tool("batch", "Disc batches",
          "create (name, total, code, notes, media_id, media, in_drive; from_drive reads media ID, kind and rewritable "
          "from the disc in the drive); select (batch_id); update (code renames the active batch (RANDOM: word code); any other batch field); "
          "count (counter: add_good|add_void|add_calibration|add_bad|sub_good|sub_void, label). media_id is the "
          "spindle's MID (e.g. MCC 03RG20); media is dvd, bdr or cd (2D only). "
          "Resetting a batch is delete(batch_reset).",
          _obj({
              "action": _s("What to do", enum=["create", "select", "update", "count"]),
              "batch_id": _s("Batch id", maxLength=40), "name": _s("Name", maxLength=120), "code": _s("Batch code", maxLength=24),
              "notes": _s("Notes", maxLength=1000), "label": _s("History label", maxLength=160),
              "media_id": _s("The spindle's media ID (MID), up to 20 ASCII characters", maxLength=40),
              "media": _s("Kind of blank", enum=list(MEDIA_KINDS)),
              "from_drive": _b("create: read media_id and media from the disc in the drive"),
              "rewritable": _b("BD-RE, DVD±RW, CD-RW"), "archived": _b("Hidden"),
              "total": _i("Discs in the batch", minimum=0), "burned_good": _i("Good discs", minimum=0),
              "void_discs": _i("Void discs", minimum=0), "in_drive": _b("A disc is in the drive"),
              "counter": _s("count: which counter", enum=["add_good", "add_void", "add_calibration", "add_bad", "sub_good", "sub_void"]),
          }, ("action",)))
    async def t_batch(args: dict[str, Any]) -> Any:
        _only("batch", args)
        action, changed = args["action"], None
        if action == "create":
            await call_endpoint(srv.create_batch, **{k: args[k] for k in ("name", "total", "code", "notes", "media_id", "media", "in_drive", "from_drive", "rewritable") if k in args})
        elif action == "select":
            _need(action, args, "batch_id")
            await call_endpoint(srv.select_batch, batch_id=args["batch_id"])
        elif action == "count":
            _need(action, args, "counter")
            await call_endpoint(srv.update_batch, action=args["counter"], label=args.get("label"))
        else:
            kw = {k: args[k] for k in _UPDATE_BATCH if k in args}
            if not kw:
                raise ToolError("action 'update' needs at least one of: " + ", ".join(_UPDATE_BATCH))
            changed = await call_endpoint(srv.update_batch, **kw)  # an archived batch is not the active one any more
        return {"ok": True, "batch": _batch_view(srv._batch_out(changed or srv._load_batch()))}

    # ───────────────────────── calibration, settings, drive ─────────────────────────

    @tool("calibrate", "Calibration",
          "Job. make_random_iso (burn iso_id __calibration_random__; __calibration_random_cd__/_bd__ for cd/bdr); timing, "
          "geo READ a burned calibration disc. BD geo saves its preset (~10 min). "
          "CD geo: a ring per run (ref_lba, ranges). export_preset: DVD or CD preset (CD fits all rings); diffraction_test: test ISO.",
          _obj({
              "action": _s("What to do", enum=["make_random_iso", "timing", "geo", "export_preset", "diffraction_test"]),
              "speed": _s("Read speed", maxLength=8),
              "media": _s("make_random_iso, geo, export_preset: kind of disc (default: the disc in the drive for geo and export_preset)", enum=list(MEDIA_KINDS)), "preset_name": _s("export_preset: name", maxLength=80),
              "sectors": _i("export_preset: sector count", minimum=1), "quadratic": _b("export_preset: quadratic correction"),
              "ref_lba": _i("geo: ref LBA", minimum=0), "ranges": _s("geo: LBA a-b,c-d", maxLength=200),
              "max_targets": _i("geo: max rungs", minimum=4, maximum=60),
              "name": _s("diffraction_test: output name", maxLength=80),
              "preset": _s("diffraction_test: disc preset. Leave it out to use the batch's measured one", maxLength=80),
              "off_calibration": _b("diffraction_test: allow a preset other than the measured one (only when the user asked)"),
              "pattern": _s("diffraction_test: rainbow (default) compares 12 grating rings; track-alignment (DVD-R only) shows "
                            "whether neighbouring turns of the track line up; direction-test (DVD-R only) shows whether a disc can "
                            "change with both left/right and up/down head movement", enum=["rainbow", "track-alignment", "direction-test"]),
              "bdr_band_mode": _s("diffraction_test: BD-R band mode", enum=["compact", "full", "lab"]),
          }, ("action",)))
    async def t_calibrate(args: dict[str, Any]) -> Any:
        _only("calibrate", args)
        action = args["action"]
        if action == "make_random_iso":
            kw = {"media": args["media"]} if args.get("media") else {}
            return _job_summary(await call_endpoint(srv.calibrate_random, **kw))
        if action in ("timing", "geo"):
            fn = srv.calibrate_timing if action == "timing" else srv.calibrate_geo
            kw = {"speed": args.get("speed")}
            if action == "geo":
                kw.update({k: args[k] for k in ("media", "ref_lba", "ranges", "max_targets") if args.get(k) is not None})
            return _job_summary(await call_endpoint(fn, **kw))
        if action == "export_preset":
            kw = {k: args[k] for k in ("preset_name", "sectors", "quadratic", "media") if k in args}
            return _job_summary(await call_endpoint(srv.calibrate_export, **kw))
        await check_queue(srv)
        kw = {k: args[k] for k in ("name", "preset", "off_calibration", "pattern", "bdr_band_mode") if k in args}
        return _job_summary(await call_endpoint(srv.generate_diffraction_test, **kw))

    @tool("update_settings", "Change HoloBurn settings",
          "Change burn, calibration, default-generator and UI settings (only the fields you pass). Keys, tokens, AI "
          "and render-worker settings and the owner's simulate-by-default switch (burn_dummy) cannot be changed here. "
          "Returns the new settings.",
          _obj({
              "burn_engine": _s("Burn engine", enum=["auto", "growisofs", "xorriso"]),
              "burn_speed": _i("Burn speed", minimum=1, maximum=16), "cal_burn_speed": _i("Calibration burn speed", minimum=1, maximum=16),
              "burn_eject": _b("Eject after burning"),
              "show_all_presets": _b("Show every preset, not just this batch's"),
              "cal_timing_speed": _s("Timing read speed", maxLength=8), "cal_geo_speed": _s("Geometry read speed", maxLength=8),
              "cal_preset_name": _s("Calibration preset name", maxLength=80), "cal_quadratic": _b("Quadratic correction"),
              "default_preset": _s("Default disc preset", maxLength=80),
              "default_patterns": _s("Default patterns", enum=["classic", "ladder"]),
              "default_off_mode": _s("Default off mode", enum=["mix", "fixed", "dark"]),
              "default_detail": _n("Default detail"), "default_distance": _n("Default viewing distance cm"),
              "default_coverage": _s("Default coverage", maxLength=20),
              "default_views": _i("Default view count", minimum=2, maximum=7), "default_turn": _n("Default turn degrees"),
              "default_no_test": _b("Default: no test tile"), "disc_grid_mm": _n("Disc grid spacing mm"),
              "preview_quality": _s("3D preview quality", maxLength=20),
              "model_optimize_budget": _i("Default model optimize faces", minimum=15000, maximum=250000),
              "depth_engine": _s("Depth engine", enum=["auto", "local", "hf_api"]),
              "ui_theme": _s("UI theme", maxLength=20), "ui_scheme": _s("UI colour scheme", maxLength=30),
          }))
    async def t_update_settings(args: dict[str, Any]) -> Any:
        if not args:
            raise ToolError("pass at least one setting to change")
        bad = sorted(set(args) - set(SETTINGS_WRITE_FIELDS))
        if bad:  # the schema already refuses these; never let one reach post_settings
            raise ToolError(f"setting {bad[0]!r} cannot be changed by an assistant")
        await call_endpoint(srv.post_settings, **args)
        stored = settings_view()
        kept = [f"{k} is {stored[k]!r} (asked {v!r})" for k, v in args.items()
                if k in stored and stored[k] != (v.strip()[:80] if isinstance(v, str) else v)]
        if kept:
            raise ToolError(f"Not every value was taken: {'; '.join(kept)}. Other values were saved.")
        return {"ok": True, "settings": stored}

    @tool("drive_tray", "Open or close the tray",
          "Close or open the optical drive tray. Both are refused while a burn, calibration or other drive job is "
          "running (the answer names the job). Closing is best effort: some drives only close by hand (drive_info "
          "`tray` says whether close was tested here). Eject needs the owner's approval, like a burn, until Test close "
          "has worked on this drive (drive_info `tray.eject_needs_approval`): then it creates a request that the user "
          "confirms in a form from HoloBurn when the client can show one, otherwise in the HoloBurn window; poll "
          "burn_request_status. Once close is tested and works, eject runs at once, with no request.",
          _obj({"action": _s("Tray action", enum=["eject", "close"])}, ("action",)))
    async def t_drive_tray(args: dict[str, Any]) -> Any:
        busy = srv.drive_busy_reason()
        if busy:
            raise ToolError(f"Not moved: {busy}")
        if args["action"] == "eject" and srv.eject_needs_approval():
            # Replaced by mcp_burn's drive_tray once the assistants are installed; this stub never asks, so it never ejects.
            raise ToolError("Ejecting the tray needs the owner's approval, which is not available here")
        return await call_endpoint(srv.drive_tray, action=args["action"])

    # ───────────────────────── destructive ─────────────────────────

    @tool("cancel_job", "Cancel a job",
          "Cancel a queued or running job. Cancelling a running burn voids the disc. This cannot be undone.",
          _obj({"job_id": _s("Job id", maxLength=40)}, ("job_id",)), destructive=True)
    async def t_cancel_job(args: dict[str, Any]) -> Any:
        job = srv.JOBS.get(args["job_id"])
        if job is not None and job.uses_drive and job.status == "running":
            # A running burn or calibration: cancelling ruins the disc, so ask the user when the client can (§11.2.4).
            try:
                asked = await _confirm_in_form(
                    f'Cancel the running {_form_q(job.kind, 40)} job "{_form_q(job.title)}"? Cancelling a running burn ruins the disc in the drive.',
                    "Yes, cancel it", "Choose it and accept to cancel the job. Decline or cancel, and it keeps running.",
                    "Not cancelled", "cancel_job")
            except ToolError:
                actor = current_actor.get()
                if actor is not None:
                    actor.destructive = False  # nothing was cancelled
                raise
            actor = current_actor.get()
            if actor is not None:
                if asked:
                    actor.confirmed_cancel = job.id
                elif job.kind == "burn" and job.status == "running" and not job.meta.get("dummy"):
                    actor.destructive = False
                    raise ToolError("Not cancelled: this burn is writing a disc, and stopping it would ruin the disc. Your client "
                                    "cannot show the confirmation form, so ask the owner to cancel it in HoloBurn")
        return _job_summary(await call_endpoint(srv.cancel_job, job_id=args["job_id"]))

    @tool("delete", "Delete something",
          "PERMANENT. type: asset, asset_depth, asset_profile (id + profile_id), output, project, shader, preset, "
          "batch_entry, mixtape_file (id; preset) need id; batch_reset, mixtape_staging and isos do not. isos deletes the "
          "ISO files that lookup what=iso_cleanup lists as cleanable (burned, and the project can build them again; "
          "include_unburned adds never-burned ones) and keeps their projects, previews, disc IDs and history. "
          "confirm must be true after the user agreed.",
          _obj({
              "type": _s("What to delete", enum=list(DELETE_MAP)),
              "id": _s("Id of the thing to delete", maxLength=200), "profile_id": _s("asset_profile: profile id", maxLength=60),
              "preset": _s("mixtape types: disc preset", maxLength=80),
              "include_unburned": _b("isos: also delete rebuildable ISOs that were never burned"),
              "confirm": _b("Must be true"),
          }, ("type", "confirm")), destructive=True)
    async def t_delete(args: dict[str, Any]) -> Any:
        actor = current_actor.get()
        try:
            if args["confirm"] is not True:
                raise ToolError("Refusing to delete: pass confirm:true after the user agreed")
            typ = args["type"]
            fn_name, mapping = DELETE_MAP[typ]
            if mapping:
                _need(f"delete {typ}", args, "id", *(["profile_id"] if typ == "asset_profile" else []))
            kw = {param: args[src] for param, src in mapping}
            if typ == "batch_reset":
                active = srv._load_batch()
                kw.update(action="reset", batch_id=active["id"])
            if typ == "isos":
                kw.update(include_unburned=bool(args.get("include_unburned")), ids="")
            if typ in ("mixtape_file", "mixtape_staging"):
                kw["preset"] = args.get("preset") or default_preset()
            if _client_has_forms():
                # The client can show forms: the user confirms; the confirm flag alone is not enough (§11.2.4).
                if typ == "isos":  # delete exactly the ones the form names, not what is cleanable by the time it is answered
                    rep = await call_endpoint(srv.iso_cleanup_report, include_unburned=kw["include_unburned"])
                    rows = [r for r in rep["items"] if r["cleanable"]]
                    if not rows:  # an empty `ids` would mean all
                        raise ToolError("Nothing to delete: no ISO file can be cleaned up now")
                    kw["ids"] = ",".join(r["id"] for r in rows)
                    message = _isos_message(rows)
                else:
                    message = await _delete_message(typ, args)
                await _confirm_in_form(message, "Yes, delete it",
                                       "Choose it and accept to delete it. Decline or cancel, and nothing is deleted.",
                                       "Not deleted", "delete")
                if typ == "batch_reset" and srv._load_batch()["id"] != kw["batch_id"]:
                    raise ToolError(f"Not reset: batch {kw['batch_id']} is no longer the active batch")
        except ToolError:
            if actor is not None:
                actor.destructive = False  # a refused delete is not a destructive action
            raise
        res = await call_endpoint(getattr(srv, fn_name), **kw)
        return {"ok": True, **(_slim(res) if isinstance(res, dict) else {})}

    _DELETE_LABELS = {
        "asset": "asset", "asset_depth": "the depth map of asset", "asset_profile": "a profile of asset",
        "output": "output", "project": "project", "shader": "shader", "preset": "preset", "batch_entry": "batch entry",
        "mixtape_file": "Mixtape file",
    }

    async def _delete_message(typ: str, args: dict[str, Any]) -> str:
        if typ == "batch_reset":
            b = srv._load_batch()
            return (f'Permanently reset batch "{_form_q(b.get("name"))}" ({_form_q(b.get("id"), 40)})? Its counts ({b["burned_good"]} good, '
                    f'{b["void_discs"]} void) and its log of {len(b["history"])} disc(s) are cleared. This cannot be undone.')
        if typ == "mixtape_staging":
            return "Permanently delete all staged Mixtape files? This cannot be undone."
        oid = str(args.get("id") or "")
        name = await _delete_name(typ, oid)
        what = _DELETE_LABELS.get(typ, typ)
        if typ == "asset_profile":
            what = f"profile {_form_q(args.get('profile_id'), 60)} of asset"
        shown = f'"{_form_q(name)}" ({_form_q(oid, 200)})' if name else f'"{_form_q(oid, 200)}"'
        return f"Permanently delete {what} {shown}? This cannot be undone."

    async def _delete_name(typ: str, oid: str) -> str:
        """Best effort: a display name for the form, or "" (the id is shown either way)."""
        try:
            if typ in ("asset", "asset_depth", "asset_profile"):
                return str((await call_endpoint(srv.get_library_item, item_id=oid)).get("item", {}).get("name") or "")
            if typ == "output":
                res = await call_endpoint(srv.list_outputs)
                return str(next((i.get("name") for i in res.get("items") or [] if i.get("id") == oid), "") or "")
            if typ == "project":
                return str((await call_endpoint(srv.api_get_project, project_id=oid)).get("name") or "")
        except Exception:
            pass
        return ""

    return tools


def _isos_message(rows: list[dict[str, Any]]) -> str:
    names = ", ".join(f'"{_form_q(r.get("name") or r["id"], 60)}"' for r in rows[:6]) + (f" and {len(rows) - 6} more" if len(rows) > 6 else "")
    return (f"Permanently delete {len(rows)} ISO file(s) ({names}), {sum(int(r['size_bytes']) for r in rows) / 1e9:.1f} GB? "
            "Their projects, previews, disc IDs and burn history stay, and each can be rebuilt from its project.")


def _form_q(value: Any, limit: int = 120) -> str:
    """One-line, quote-free text for a confirmation form message."""
    s = " ".join(str(value if value is not None else "").split()).replace('"', "'")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _client_has_forms() -> bool:
    """This client declared that it can show forms, even if this one call cannot carry one."""
    if mcp_session.current_call.get() is not None:
        return True
    transport = mcp_session.current_transport.get()
    return transport is not None and transport.session is not None and transport.session.elicitation


async def _confirm_in_form(message: str, title: str, description: str, refused: str, kind: str) -> bool:
    """Ask the user to confirm a destructive call in the client's form (spec §11.2.4).

    True: the user confirmed (the call's Activity entry then gets via "elicitation"). False: this client has no
    forms, so nobody was asked. Raises ToolError for every other outcome.
    """
    call = mcp_session.current_call.get()
    if call is None:
        if _client_has_forms():
            raise ToolError(f"{refused}: the confirmation could not be shown. Send this as a single call that accepts text/event-stream")
        return False
    # A fresh reference keeps every message unique, so a client's "always allow" cannot answer a later one.
    text = f"{mcp_session.clean_text(message, 980)}\nRef {secrets.token_hex(3)}"
    try:
        ans = await mcp_session.elicit(text, mcp_session.confirm_schema(title, description), kind=kind)
    except mcp_session.ElicitBusy:
        raise ToolError("Another confirmation is open in your client; answer it first")
    except mcp_session.ElicitUnavailable:
        if not call.session.elicitation:
            return False
        raise ToolError(f"{refused}: too many confirmations are open. Try again in a moment")
    except (mcp_session.ElicitTimeout, mcp_session.ElicitClientGone):
        raise ToolError(f"{refused}: there was no answer")
    except mcp_session.ElicitError:
        raise ToolError(f"{refused}: the client could not show the confirmation")
    if not ans.confirmed:
        raise ToolError(f"{refused}: the user {'cancelled' if ans.action == 'cancel' else 'declined'}")
    call.via = "elicitation"
    return True


def _base_name(file: str) -> str:
    return str(file).replace("\\", "/").rsplit("/", 1)[-1]
