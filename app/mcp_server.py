"""MCP server (Streamable HTTP) for HoloBurn.

Implements initialize, notifications/*, ping, tools/*, resources/* and prompts/*. POST /mcp answers with JSON,
or upgrades to an SSE stream while a tool asks the user in an elicitation form (sessions: app/mcp_session.py;
DELETE /mcp ends a session; GET answers 405). Tools call the existing FastAPI endpoint functions directly;
see docs/specs/assistants.md §7, §10 and §11.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Awaitable, Callable, Optional

from fastapi import HTTPException
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

try:
    from assistants import Actor, current_actor
except ImportError:  # pragma: no cover - package-style import
    from app.assistants import Actor, current_actor

try:
    import mcp_session
except ImportError:  # pragma: no cover - package-style import
    from app import mcp_session
try:
    import gen_limits
except ImportError:  # pragma: no cover - package-style import
    from app import gen_limits

try:
    import mcp_media
    from mcp_media import MediaError, _host_is_public  # noqa: F401  (re-exported for callers and tests)
except ImportError:  # pragma: no cover - package-style import
    from app import mcp_media
    from app.mcp_media import MediaError, _host_is_public  # noqa: F401

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
SERVER_INSTRUCTIONS = (
    "HoloBurn turns 3D models and images into holographic CD/DVD/BD-R disc images (ISOs) and burns them. "
    "Typical flow: list_library or import_asset -> optionally edit_asset / estimate_depth -> generate_hologram / "
    "generate_tilt / generate_art2d / generate_zoetrope (returns job_id) -> job_status until done -> view "
    "target=output_preview to check the disc layout -> burn_iso. Use lookup for settings, projects, shaders, batches "
    "and Mixtape, and view to see images. burn_iso is a dry run by default. With dry_run:false it only REQUESTS a "
    "burn: the owner must approve it in the HoloBurn window, and then it starts. Poll burn_request_status "
    "and never try to work around the approval. delete and cancel_job cannot be undone, and ai_generate spends the "
    "owner's paid AI credits: ask the user first. A finished burn is already in the batch log: after "
    "the user inspects the disc, find its entry with lookup what=batch and call log_batch_outcome with that entry_id."
)
READ_ONLY_INSTRUCTIONS = (
    " This key is read-only: you can look at everything but cannot change anything, and tools that change "
    "things are not listed."
)


_BURN_SENTENCE_START = "burn_iso is a dry run by default."
_BURN_SENTENCE_END = "never try to work around the approval."
_BURN_SENTENCE_ELICIT = (
    "burn_iso is a dry run by default. With dry_run:false it asks the user to confirm in a form from HoloBurn, "
    "which you cannot fill in for them. If they dismiss it or do not answer, the owner can still approve it "
    "in the HoloBurn window; poll burn_request_status. delete, and cancelling a running burn, also ask the user "
    "in a form."
)


def instructions_for(elicitation: bool, scope: str = "full") -> str:
    """Server instructions for one session (spec §11.2.5): the §10.2.5 text, with the burn sentence
    replaced when the client can show confirmation forms."""
    text = SERVER_INSTRUCTIONS
    if elicitation:
        a = text.index(_BURN_SENTENCE_START)
        b = text.index(_BURN_SENTENCE_END) + len(_BURN_SENTENCE_END)
        text = text[:a] + _BURN_SENTENCE_ELICIT + text[b:]
    if scope == "read":
        text += READ_ONLY_INSTRUCTIONS
    return text


class ToolError(Exception):
    """Reported to the client as a tool result with isError:true.

    `request_id` ties a failed burn_iso call to its burn request in the Activity log.
    """

    def __init__(self, message: str, *, request_id: Optional[str] = None) -> None:
        super().__init__(message)
        self.request_id = request_id


@dataclass
class ToolResult:
    """A tool result with image blocks. `images` holds (mime, bytes, meta) with meta = {name, width, height, url}."""

    data: dict[str, Any]
    images: list[tuple[str, bytes, dict[str, Any]]] = field(default_factory=list)


# ───────────────────────── endpoint call helper ─────────────────────────


async def call_endpoint(fn: Callable[..., Any], **kwargs: Any) -> Any:
    """Call a FastAPI endpoint function directly (async def, or plain def in a worker thread).

    FastAPI parameters declared as `x: int = Form(3)` have a FieldInfo object as their Python
    default, so a direct call must pass every parameter. Fill omitted ones from the FieldInfo
    default; fail loudly if a required one is missing or an unknown one is passed.
    """
    sig = inspect.signature(fn)
    unknown = set(kwargs) - set(sig.parameters)
    if unknown:
        raise TypeError(f"{fn.__name__}: unknown parameters {sorted(unknown)}")
    call: dict[str, Any] = {}
    for name, p in sig.parameters.items():
        if name in kwargs:
            call[name] = kwargs[name]
            continue
        d = p.default
        if isinstance(d, FieldInfo):
            if d.default is PydanticUndefined or d.default is Ellipsis:
                if d.default_factory is not None:
                    call[name] = d.default_factory()  # type: ignore[call-arg]
                    continue
                raise TypeError(f"{fn.__name__}: missing required parameter {name}")
            call[name] = d.default
        elif d is inspect.Parameter.empty:
            raise TypeError(f"{fn.__name__}: missing required parameter {name}")
        else:
            call[name] = d

    async def run() -> Any:
        if inspect.iscoroutinefunction(fn):
            return await fn(**call)
        return await asyncio.to_thread(fn, **call)

    return await with_iso_clean_ask(run)


async def with_iso_clean_ask(run: Callable[[], Awaitable[Any]]) -> Any:
    """Run a call; when it is refused because ISO storage is full and Settings say "Ask" before cleaning old ISOs,
    ask the user in the client's form, delete the ISOs the refusal listed, and run it once more. No form (the client
    cannot show one), a declined form or no answer: nothing is deleted and the call stays refused. The storage limit
    is never changed."""
    try:
        return await run()
    except HTTPException as exc:
        plan = getattr(exc, "plan", None)
        if getattr(exc, "mode", None) != "ask" or not plan:
            raise
        names = ", ".join(str(r.get("name") or r["id"]) for r in plan[:6]) + (f" and {len(plan) - 6} more" if len(plan) > 6 else "")
        freed = sum(int(r["size_bytes"]) for r in plan)
        msg = (f"ISO storage is full. Delete the ISO files of the {len(plan)} oldest burned disc(s) ({names}), "
               f"{freed / 1e9:.1f} GB, to make room for this build? Their projects, previews, disc IDs and burn history stay, "
               "and each can be rebuilt from its project.")
        try:
            ans = await mcp_session.elicit(mcp_session.clean_text(msg, 980), mcp_session.confirm_schema(
                "Yes, delete them and build", "Accept to delete those ISOs and build. Decline or cancel, and nothing is deleted or built."),
                kind="delete")
        except mcp_session.ElicitUnavailable:
            raise exc  # no form here: the refusal stands (the owner can clean up in the app)
        except (mcp_session.ElicitTimeout, mcp_session.ElicitClientGone, mcp_session.ElicitError):
            raise ToolError(f"{exc.detail} The clean-up was not confirmed (no answer), so nothing was deleted or built.")
        if not ans.confirmed:
            raise ToolError(f"{exc.detail} The user declined the clean-up, so nothing was deleted or built.")
        await asyncio.to_thread(exc.clean)
        call, actor = mcp_session.current_call.get(), current_actor.get()
        if call is not None:  # ISOs were deleted: the Activity row says so, and that the user confirmed it
            call.via = "elicitation"
        if actor is not None:
            actor.destructive = True
        return await run()


def _pick(d: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: d[k] for k in keys if k in d}


# ───────────────────────── schema helpers ─────────────────────────


def _s(desc: str, **kw: Any) -> dict[str, Any]:
    return {"type": "string", "description": desc, **kw}


def _n(desc: str, **kw: Any) -> dict[str, Any]:
    return {"type": "number", "description": desc, **kw}


def _i(desc: str, **kw: Any) -> dict[str, Any]:
    return {"type": "integer", "description": desc, **kw}


def _b(desc: str, **kw: Any) -> dict[str, Any]:
    return {"type": "boolean", "description": desc, **kw}


def _obj(props: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    o: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        o["required"] = list(required)
    return o


_TYPE_CHECK = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def validate_args(schema: dict[str, Any], args: Any) -> dict[str, Any]:
    """Validate against the small JSON-Schema subset our tool schemas use."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")
    props = schema.get("properties", {})
    for r in schema.get("required", []):
        if r not in args:
            raise ToolError(f"missing required argument '{r}'")
    for k, v in args.items():
        ps = props.get(k)
        if ps is None:
            raise ToolError(f"unknown argument '{k}'")
        t = ps.get("type")
        if t and not _TYPE_CHECK[t](v):
            raise ToolError(f"argument '{k}' must be of type {t}")
        if "enum" in ps and v not in ps["enum"]:
            raise ToolError(f"argument '{k}' must be one of {ps['enum']}")
        if t in ("integer", "number"):
            if not math.isfinite(v):
                raise ToolError(f"argument '{k}' must be a finite number")
            if "minimum" in ps and v < ps["minimum"]:
                raise ToolError(f"argument '{k}' must be >= {ps['minimum']}")
            if "maximum" in ps and v > ps["maximum"]:
                raise ToolError(f"argument '{k}' must be <= {ps['maximum']}")
        if t == "string" and "maxLength" in ps and len(v) > ps["maxLength"]:
            raise ToolError(f"argument '{k}' is too long (max {ps['maxLength']})")
        if t == "array":
            if "maxItems" in ps and len(v) > ps["maxItems"]:
                raise ToolError(f"argument '{k}' has too many items (max {ps['maxItems']})")
            if "minItems" in ps and len(v) < ps["minItems"]:
                raise ToolError(f"argument '{k}' needs at least {ps['minItems']} items")
            it = (ps.get("items") or {}).get("type")
            if it and not all(_TYPE_CHECK[it](x) for x in v):
                raise ToolError(f"items of '{k}' must be of type {it}")
    return args


_PRESET = _s("Disc preset id from list_presets. Leave it out: the batch's measured preset is used (else the app's default). "
             "Another preset for the same kind of disc is refused unless off_calibration is true", maxLength=80)
_OFF_CALIBRATION = _b("Build with a preset other than the batch's measured one. Only when the user asked for that preset")
_NAME = lambda d: _s(f"Output name (default '{d}')", maxLength=80)  # noqa: E731
_MIXTAPE = _b("Splice staged Mixtape into the ISO (default false)")


# ───────────────────────── tools ─────────────────────────


class Tool:
    def __init__(self, name: str, title: str, description: str, schema: dict[str, Any], fn: Callable[..., Awaitable[Any]], read_only: bool = False, destructive: bool = False, open_world: bool = False):
        self.name = name
        self.title = title
        self.description = description
        self.schema = schema
        self.fn = fn
        self.read_only = read_only
        self.destructive = destructive
        self.open_world = open_world

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "openWorldHint": self.open_world,
            },
        }


LIB_FIELDS = ("id", "name", "kind", "tags", "builtin", "has_depth", "created_at", "source", "source_url", "author", "notes", "stereo_layout", "frame_count")
ISO_FIELDS = ("id", "name", "kind", "preset", "preset_warning", "bdr_warning", "media_type", "iso_name", "size_bytes", "mtime", "library_item_id", "library_item_name", "has_project", "parallax_axis", "key_text")


def _job_summary(job: dict[str, Any]) -> dict[str, Any]:
    meta = job.get("meta") or {}
    out = {
        "job_id": job.get("id"),
        "kind": job.get("kind"),
        "title": job.get("title"),
        "status": job.get("status"),
        "returncode": job.get("returncode"),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "queue_position": job.get("queue_position"),
    }
    if meta.get("output_dir"):
        out["iso_id"] = meta["output_dir"]
    for k in ("media_type", "dummy", "bdr_note"):
        if k in meta:
            out[k] = meta[k]
    if meta.get("disc_slot"):  # a burn onto a rewritable batch: which disc it went to (and how it was picked)
        out["disc"] = {"id": meta["disc_slot"], "no": meta.get("disc_no"), "how": meta.get("disc_slot_how")}
    return out


async def check_queue(srv: ModuleType) -> None:
    """Refuse a new disc build over the owner's queue or storage limit (Settings) before the tool does anything.
    The generate endpoints check the same limits (with the real disc type); an HTTPException's text goes to the assistant."""
    async def run() -> None:
        srv.check_generation_limits()

    await with_iso_clean_ask(run)


def build_tools(srv: ModuleType) -> dict[str, Tool]:
    tools: list[Tool] = []

    def tool(name: str, title: str, description: str, schema: dict[str, Any], **kw: Any):
        def deco(fn):
            tools.append(Tool(name, title, description, schema, fn, **kw))
            return fn
        return deco

    async def _check_queue() -> None:
        await check_queue(srv)

    async def _start(fn, **kw: Any) -> dict[str, Any]:
        await _check_queue()
        job = await call_endpoint(fn, **kw)
        return _job_summary(job)

    @tool("list_library", "List library assets",
          "List assets in the Asset Library (3D models, images, stereo pairs, frame sets, videos, tilt sets). "
          "Returns id, name, kind, tags and has_depth per item; use the id with generate_* tools.",
          _obj({
              "kind": _s("Filter by kind", enum=["model", "image", "stereo", "frames", "video", "tilt_set", "sample", "depth", "hologram3d", "tilt"]),
              "q": _s("Case-insensitive search text", maxLength=120),
              "tag": _s("Filter by tag", maxLength=60),
              "limit": _i("Max items (default 50)", minimum=1, maximum=200),
          }), read_only=True)
    async def t_list_library(args: dict[str, Any]) -> Any:
        res = await call_endpoint(srv.list_library, kind=args.get("kind"), q=args.get("q"), tag=args.get("tag"))
        items = res.get("items") or []
        limit = int(args.get("limit") or 50)
        return {"total": len(items), "items": [_pick(m, LIB_FIELDS) for m in items[:limit]]}

    @tool("get_asset", "Get one library asset", "Full metadata of one Asset Library item.",
          _obj({"id": _s("Library item id", maxLength=120)}, ("id",)), read_only=True)
    async def t_get_asset(args: dict[str, Any]) -> Any:
        return await call_endpoint(srv.get_library_item, item_id=args["id"])

    @tool("import_asset", "Import an asset",
          "Add a file to the Asset Library: a public http(s) url (max 250 MB; private/LAN addresses are refused) or "
          "data_base64+filename (max 8 MiB). Model archives, .glb/.obj/.stl/.ply, images, videos and splats work. "
          "An optional texture can be given the same way (texture_url, or texture_base64+texture_filename).",
          _obj({
              "url": _s("Public http(s) download URL", maxLength=2000),
              "data_base64": _s("File content, base64 (max 8 MiB; bigger files need url)", maxLength=mcp_media.BASE64_SCHEMA_MAXLEN),
              "filename": _s("File name for data_base64, with extension", maxLength=200),
              "texture_url": _s("Optional texture image URL", maxLength=2000),
              "texture_base64": _s("Optional texture image, base64", maxLength=mcp_media.BASE64_SCHEMA_MAXLEN),
              "texture_filename": _s("File name for texture_base64", maxLength=200),
              "name": _s("Display name", maxLength=120),
              "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 12, "description": "Tags"},
              "notes": _s("Notes", maxLength=1000),
              "author": _s("Author / credit", maxLength=120),
              "source_url": _s("Page the asset came from (for credit)", maxLength=2000),
          }), open_world=True)
    async def t_import_asset(args: dict[str, Any]) -> Any:
        up = tex = None
        try:
            up = await mcp_media.upload_from_args(args, mcp_media.CAP_ASSET)
            tex = await mcp_media.upload_from_args(
                args, mcp_media.CAP_IMAGE, mcp_media.IMAGE_EXTS,
                url_key="texture_url", b64_key="texture_base64", name_key="texture_filename", required=False)
            if args.get("url") and up is not None and not Path(up.filename or "").suffix:
                up.filename = f"{up.filename or 'download'}.zip"  # extension-less download links are archives
            res = await call_endpoint(
                srv.import_library_item, file=up, texture_file=tex,
                name=args.get("name", ""),
                source="assistant",
                source_url=args.get("source_url") or args.get("url") or "",
                author=args.get("author", ""),
                tags=",".join(str(t).replace(",", " ") for t in (args.get("tags") or [])),
                notes=args.get("notes", ""),
            )
        finally:
            await mcp_media.close_uploads(up, tex)
        return {"ok": True, "item": _pick(res.get("item") or {}, LIB_FIELDS)}

    @tool("estimate_depth", "Estimate a depth map",
          "Run AI depth estimation on an Image asset and save the depth map on the item, so generate_hologram "
          "can use it. Takes seconds to a minute. Built-in samples cannot be modified.",
          _obj({
              "id": _s("Library item id of an image", maxLength=120),
              "engine": _s("Depth engine (default: Settings choice)", enum=["auto", "local", "hf_api"]),
              "contrast": _n("Depth contrast (default 1.0)", minimum=0.1, maximum=5),
              "near_clip": _n("Near clip 0..1 (default 0)", minimum=0, maximum=1),
              "far_clip": _n("Far clip 0..1 (default 1)", minimum=0, maximum=1),
              "smooth": _n("Smoothing (default 1.0)", minimum=0, maximum=10),
              "invert": _b("Invert depth (default false)"),
          }, ("id",)))
    async def t_estimate_depth(args: dict[str, Any]) -> Any:
        kw = {k: args[k] for k in ("engine", "contrast", "near_clip", "far_clip", "smooth", "invert") if k in args}
        res = await call_endpoint(srv.generate_library_depth, item_id=args["id"], **kw)
        return {"ok": True, "engine": res.get("engine"), "cached": res.get("cached"), "item": _pick(res.get("item") or {}, LIB_FIELDS)}

    @tool("list_presets", "List disc presets",
          "Disc presets (DVD-R / BD-R / CD-R geometry and calibration; CD presets are usable for 2D Art and Zoetrope). "
          "Use an id as `preset` in generate_* tools.",
          _obj({}), read_only=True)
    async def t_list_presets(args: dict[str, Any]) -> Any:
        return await call_endpoint(srv.list_presets)

    def _r(key: str) -> dict[str, float]:
        lo, hi = gen_limits.LIMITS[key]
        return {"minimum": lo, "maximum": hi}

    _BDR = {
        "bdr_carrier": _s("BD-R carrier byte, hex (default 11)", maxLength=8),
        "bdr_dark_carrier": _s("BD-R dark carrier byte, hex (default aa)", maxLength=8),
        "bdr_band_mode": _s("BD-R band mode (default compact)", enum=["compact", "full", "lab"]),
    }
    _PARALLAX = _s("horizontal (default): the views change as the disc tilts left/right. vertical: they change as it tilts "
                   "toward/away, with the disc turned a quarter turn clockwise; DVD presets only, not for test-patches",
                   enum=["horizontal", "vertical"])
    _BDR_NO_CARRIER = {k: v for k, v in _BDR.items() if k != "bdr_carrier"}

    @tool("generate_hologram", "Generate a 3D hologram ISO",
          "DVD/BD-R only; CD batches use generate_art2d / generate_zoetrope (a CD gets a 400 with the reason). "
          "Start building a 3D hologram disc image from a library asset (model, image with depth, stereo pair or "
          "frame set; the mode is picked from the asset). library_item_id is required unless mode=test-patches or "
          "left+right_library_item_id are both set. parallax_axis=vertical makes a disc to be viewed turned a quarter turn "
          "clockwise, lamp above, and tilted toward/away: the picture then sits at 3 o'clock, there is no left/right depth, "
          "and width/move_x/move_y are as seen on the turned disc (0,0 = 3 o'clock). Fields left out follow Settings. "
          "Returns a job_id; poll job_status.",
          _obj({
              "library_item_id": _s("Library item id", maxLength=120),
              "mode": _s("auto (default: picked from the asset) or test-patches", enum=["auto", "test-patches"]),
              "name": _NAME("hologram"),
              "preset": _PRESET,
              "off_calibration": _OFF_CALIBRATION,
              "views": _i("Number of views", **_r("views")),
              "turn": _n("Total turn across views, degrees", **_r("turn")),
              "yaw": _n("Model yaw, degrees", **_r("yaw")),
              "pitch": _n("Model pitch, degrees", **_r("pitch")),
              "zoom": _n("Zoom (default 1)", **_r("zoom")),
              "strength": _n("Depth strength (default 3)", **_r("strength")),
              "focus": _n("Focus plane 0..1 (default 0.5)", **_r("focus")),
              "distance": _n("Viewing distance, cm", **_r("distance")),
              "width": _n("Image width in mm (26 leaves room for 700 MB of Mixtape on a DVD)", minimum=8, maximum=116),
              "large": _b("Large layout"),
              "full_disc": _b("Experimental: centred on the disc, up to 116 x 116 mm (moves up to 40 mm); the hub cuts its middle. "
                              "One copy, no test tiles"),
              "fit_ring": _b("Largest uncut size between hub and rim (sets width, moves)"),
              "move_x": _n("Offset X in mm", **_r("move")),
              "move_y": _n("Offset Y in mm", **_r("move")),
              "parallax_axis": _PARALLAX,
              "focus_front": _b("3D model: nearest part, not the middle, on the disc"),
              "copies": _i("Copies around the disc (default 1)", **_r("copies")),
              "render_textured": _b("Render textured model views"),
              "grating_pair": _s("L/R grating pair or 'AUTO' (default: the preset's)", maxLength=10),
              "invert_depth": _b("Invert depth"), "squeezed": _b("Squeezed side-by-side"), "cross_eyed": _b("Cross-eyed order"),
              "upright_bottom": _b("Keep the bottom upright"), "swap": _b("Swap left/right"), "no_test": _b("Skip the test tile"),
              "mirror_copies": _b("Even copies: mirror every second one"),
              "patterns": _s("Pattern type", enum=["classic", "ladder"]),
              "off_mode": _s("Off mode", enum=["mix", "fixed", "dark"]),
              "seam_feather": _n("Seam feather", **_r("seam_feather")), "detail": _n("Detail", **_r("detail")),
              "depth_map_library_item_id": _s("Depth map (library_item_id is the colour image)", maxLength=120),
              "sbs_library_item_id": _s("Side-by-side image item", maxLength=120),
              "left_library_item_id": _s("Left image item", maxLength=120), "right_library_item_id": _s("Right image item", maxLength=120),
              "shader_mode": _s("Shader id (lookup shaders)", maxLength=64),
              "splat_render_mode": _s("Splat rendering (default frames)", enum=["frames", "depth"]),
              **_BDR,
              "mixtape_enabled": _MIXTAPE,
          }))
    async def t_generate_hologram(args: dict[str, Any]) -> Any:
        kw = dict(args)
        mode = kw.pop("mode", "auto")
        two = bool(kw.get("left_library_item_id") and kw.get("right_library_item_id"))
        if mode == "test-patches":
            kw["mode"] = "test-patches"
        else:
            if not kw.get("library_item_id") and not two:
                raise ToolError("library_item_id is required (unless mode=test-patches or both left_library_item_id and right_library_item_id are set)")
            if kw.get("depth_map_library_item_id"):
                kw["mode"] = "depth"
            elif two and not kw.get("library_item_id"):
                kw["mode"] = "two"
            elif kw.get("sbs_library_item_id") and not kw.get("library_item_id"):
                kw["mode"] = "sbs"
        return await _start(srv.generate_hologram, **kw)

    @tool("generate_tilt", "Generate a tilt-image ISO",
          "DVD/BD-R only; CD batches use generate_art2d / generate_zoetrope (a CD gets a 400 with the reason). "
          "Start building a tilt disc (1-4 images that switch as the disc tilts) from library images, or from one "
          "tilt_set item. parallax_axis=vertical makes a disc to be viewed turned a quarter turn clockwise, lamp above, and "
          "tilted toward/away; width/move_x/move_y/rotate are as seen on the turned disc, and the images switch best at 3 and "
          "9 o'clock, so move smaller pictures there (3 o'clock: move_x 41, move_y -41). Returns a job_id.",
          _obj({
              "library_item_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4,
                                   "description": "1-4 image item ids in tilt order, or a single tilt_set id"},
              "name": _NAME("tilt-disc"),
              "preset": _PRESET,
              "off_calibration": _OFF_CALIBRATION,
              "threshold": _n("Black/white threshold 0..1 (default: auto)", **_r("threshold")),
              "width": _n("Image width in mm (default 116)", **_r("tilt_width")),
              "move_x": _n("Offset X in mm", **_r("move")),
              "move_y": _n("Offset Y in mm (default -41)", **_r("move")),
              "rotate": _n("Rotation in degrees", **_r("rotate")),
              "parallax_axis": _PARALLAX,
              "gratings": _s("Grating list for the images (default: automatic)", maxLength=60),
              **_BDR_NO_CARRIER,
              "mixtape_enabled": _MIXTAPE,
          }, ("library_item_ids",)))
    async def t_generate_tilt(args: dict[str, Any]) -> Any:
        kw = {k: v for k, v in args.items() if k != "library_item_ids"}
        ids = args["library_item_ids"]
        for i, lid in enumerate(ids, start=1):
            kw[f"library_item_id_{i}"] = lid
        if "threshold" in kw:
            kw["threshold"] = str(kw["threshold"])
        return await _start(srv.generate_tilt, **kw)

    @tool("generate_art2d", "Generate a 2D art ISO",
          "Start building a flat 2D diffraction art disc from a library image. The picture can be resized, moved, "
          "rotated and repeated over the disc (mm from the centre, x right, y up). Returns a job_id.",
          _obj({
              "library_item_id": _s("Library image item id", maxLength=120),
              "name": _NAME("disc-art"),
              "preset": _PRESET,
              "off_calibration": _OFF_CALIBRATION,
              "width": _n("Longer side of the picture in mm (default 116: covers the disc; a CD takes at most 115, default the data ring)", **_r("art_width")),
              "move_x": _n("Offset X in mm", **_r("move")),
              "move_y": _n("Offset Y in mm", **_r("move")),
              "rotate": _n("Rotation in degrees, clockwise", **_r("rotate")),
              "fit_ring": _b("Largest uncut size between hub and rim (sets width, moves)"),
              "repeat": _s("none, grid (tiles over the disc) or ring (copies around the centre; move_y is the radius)",
                           enum=["none", "grid", "ring"]),
              "repeat_count": _i("Copies in the ring (default 6)", **_r("repeat_count")),
              "repeat_gap": _n("Gap between grid tiles in mm (default 0)", **_r("repeat_gap")),
              "shades": _b("DVD only: render greys as fine dots (experimental). Default false: grey 128 and up is lit, "
                           "the rest dark. BD-R always renders greys"),
              **_BDR,
              "mixtape_enabled": _MIXTAPE,
          }, ("library_item_id",)))
    async def t_generate_art2d(args: dict[str, Any]) -> Any:
        kw = dict(args)
        return await _start(srv.generate_art2d, **kw)

    @tool("generate_zoetrope", "Generate a zoetrope ISO",
          "Start building a zoetrope (animation ring) disc from a library video/GIF. Returns a job_id.",
          _obj({
              "library_item_id": _s("Library video/GIF item id", maxLength=120),
              "name": _NAME("zoetrope-disc"),
              "preset": _PRESET,
              "off_calibration": _OFF_CALIBRATION,
              "frames": _i("Frame count (default 16)", **_r("frames")),
              "invert": _b("Invert"),
              "threshold": _n("Black/white threshold 0..1 (default 0.5)", **_r("threshold")),
              "engine": _s("Encoder (default tilt)", enum=["tilt", "art2d"]),
              **_BDR,
              "mixtape_enabled": _MIXTAPE,
          }, ("library_item_id",)))
    async def t_generate_zoetrope(args: dict[str, Any]) -> Any:
        kw = dict(args)
        if "threshold" in kw:
            kw["threshold"] = str(kw["threshold"])
        return await _start(srv.generate_zoetrope, **kw)

    @tool("job_status", "Job status",
          "Status of a generate or burn job (queued, running, done, failed, cancelled) with the last log lines. "
          "Without job_id: the newest 20 jobs. When a generate job is done, iso_id is the id for burn_iso. Jobs are "
          "kept in memory (last 50, lost on restart).",
          _obj({
              "job_id": _s("Job id (omit to list jobs)", maxLength=40),
              "log_lines": _i("How many trailing log lines (default 20)", minimum=0, maximum=200),
          }), read_only=True)
    async def t_job_status(args: dict[str, Any]) -> Any:
        if not args.get("job_id"):
            res = await call_endpoint(srv.list_jobs)
            return {"jobs": [_job_summary(j) for j in (res.get("jobs") or [])[:20]]}
        job = srv.JOBS.get(args["job_id"])
        if not job:
            raise ToolError("Job not found (it may have finished before a server restart)")
        out = _job_summary(job.to_dict())
        n = int(args.get("log_lines", 20))
        out["logs"] = job.logs[-n:] if n else []
        return out

    @tool("list_isos", "List generated ISOs",
          "Generated disc images (newest first). Use an id with burn_iso. all:true also lists outputs without an ISO. "
          "previews are PNG file names for view target=output_preview.",
          _obj({"limit": _i("Max items (default 30)", minimum=1, maximum=200),
                "all": _b("Include outputs without an ISO (default false)")}), read_only=True)
    async def t_list_isos(args: dict[str, Any]) -> Any:
        res = await call_endpoint(srv.list_outputs)
        items = [i for i in (res.get("items") or []) if args.get("all") or i.get("iso_name")]
        limit = int(args.get("limit") or 30)
        out = []
        for i in items[:limit]:
            row = _pick(i, ISO_FIELDS)
            row["previews"] = [p.rsplit("/", 1)[-1] for p in i.get("previews") or []]
            out.append(row)
        return {"total": len(items), "items": out}

    @tool("drive_info", "Optical drive status",
          "Drive presence, loaded media type, blank/used state and the media guardrail verdict (guardrail.status is ok, info for a note about the disc type, "
          "or warn for a written write-once disc; burn_allowed is false only for that). Any disc type may be burned. For a used DVD-R it also "
          "reads the HoloBurn disc ID (disc_id, disc_serial, media_id, disc_id_status, disc_match: the ISO, burn date and outcome). "
          "`mid` is the media ID the drive reads. `batch_match` names the batch that has this disc's MID "
          "(id, name, active), or is null: for a blank disc with a MID, null means a new spindle no batch knows yet. "
          "`tray` says what the tray can do: eject and close are works or failed (tested here), reported_yes or "
          "reported_no (only what the kernel says), or unknown; close is marked_unable when the owner says the drive "
          "cannot close its tray; eject_needs_approval is false once close was tested and works. "
          "`setup` is the drive setup the owner does once in HoloBurn: state (no_drive, needs_setup, in_progress, complete, "
          "skipped), calibration_ready (true once the setup is complete or skipped, or the tray was tested), steps, "
          "capabilities (per media: writes, reads, no or unknown), speeds (write speeds in x per media), summary and "
          "last_test_burn. For a CD it adds capacity_sectors (the ATIP capacity), capacity_source and track_free_blocks "
          "(what the drive counts for packet writing, fewer than capacity_sectors).",
          _obj({"read_disc_id": _b("Read the disc ID of a used disc (default true; false skips the read of the disc)")}),
          read_only=True)
    async def t_drive_info(args: dict[str, Any]) -> Any:
        return await call_endpoint(srv.drive_info, read_disc_id=bool(args.get("read_disc_id", True)))

    @tool("log_batch_outcome", "Record a burned disc's outcome",
          "Record how a burned disc turned out in the active disc batch. With entry_id, re-grade an existing "
          "history entry (e.g. one created automatically by a burn); without it, add a new entry.",
          _obj({
              "outcome": _s("Outcome", enum=["good", "void", "calibration", "bad"]),
              "label": _s("Short label / note", maxLength=160),
              "entry_id": _s("Existing batch history entry id", maxLength=20),
              "library_item_id": _s("Link the entry to a library item", maxLength=120),
          }, ("outcome",)))
    async def t_log_batch_outcome(args: dict[str, Any]) -> Any:
        entry_id = args.get("entry_id")
        if not entry_id:
            if (args.get("library_item_id") or "").strip():
                srv._load_library_meta(args["library_item_id"].strip())  # 404 here, before the disc is counted
            b = await call_endpoint(srv.update_batch, action=f"add_{args['outcome']}", label=args.get("label"))
            hist = b.get("history") or []
            entry_id = hist[-1]["id"] if hist else None
            if entry_id and args.get("library_item_id"):
                await call_endpoint(srv.update_batch_entry, entry_id=entry_id, library_item_id=args["library_item_id"])
        else:
            await call_endpoint(srv.update_batch_entry, entry_id=entry_id, outcome=args["outcome"],
                                label=args.get("label"), library_item_id=args.get("library_item_id"))
        b = srv._batch_of_entry(entry_id) if entry_id else srv._load_batch()
        return {"ok": True, "entry_id": entry_id, "batch": _pick(b, ("id", "name", "total", "burned_good", "void_discs"))}

    try:
        from mcp_tools import build_extra_tools
    except ImportError:  # pragma: no cover - package-style import
        from app.mcp_tools import build_extra_tools
    mcp_media.configure(srv.DATA_DIR / "tmp" / "mcp")
    tools.extend(build_extra_tools(srv))
    return {t.name: t for t in tools}


# ───────────────────────── JSON-RPC dispatch ─────────────────────────


def _rpc_error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _rpc_result(id_: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


class RpcError(Exception):
    """A JSON-RPC error raised by the resources and prompts handlers (-32002, -32602, ...)."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class McpServer:
    def __init__(self, srv: ModuleType, activity: Any, version: str = "1.0"):
        self.srv = srv
        self.activity = activity
        self.version = version
        self.tools = build_tools(srv)
        # ActivityLog.append(request_id=...) arrives with package A; stay compatible until then.
        self._log_request_id = "request_id" in inspect.signature(activity.append).parameters
        # key_id -> (signature, monotonic time) of the last logged read-only call, to collapse polling
        self._last_read: dict[str, tuple[str, float]] = {}
        try:
            from mcp_prompts import Prompts
            from mcp_resources import Resources
        except ImportError:  # pragma: no cover - package-style import
            from app.mcp_prompts import Prompts
            from app.mcp_resources import Resources
        self.resources = Resources(self)
        self.prompts = Prompts()

    async def handle_message(self, msg: Any, actor: Actor) -> Optional[dict[str, Any]]:
        """Handle one JSON-RPC message; None for notifications/responses (-> HTTP 202)."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _rpc_error(None, -32600, "Invalid Request")
        method = msg.get("method")
        transport = mcp_session.current_transport.get()
        if method is None:
            # A response from the client: the answer to an elicitation/create we sent (§11.1.3).
            # Unknown, late or foreign answers are dropped; the route answers 202 either way.
            if transport is not None and "id" in msg and ("result" in msg or "error" in msg):
                transport.store.resolve(transport.session, msg)
            return None
        if "id" not in msg:
            if method == "notifications/cancelled" and transport is not None:
                p = msg.get("params")
                if isinstance(p, dict):
                    transport.store.cancel_call(transport.session, p.get("requestId"))
            return None  # notification (notifications/initialized, cancelled, ...)
        id_ = msg.get("id")
        if not isinstance(method, str):
            return _rpc_error(id_, -32600, "method must be a string")
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return _rpc_error(id_, -32602, "params must be an object")
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
            session = None
            if transport is not None and transport.can_create:  # a single initialize creates a session
                session = transport.created = transport.store.create(transport.key_id, version, params)
            return _rpc_result(id_, {
                "protocolVersion": version,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": "holoburn", "title": "HoloBurn", "version": self.version},
                "instructions": instructions_for(bool(session and session.elicitation), getattr(actor, "scope", "full")),
            })
        if method == "ping":
            return _rpc_result(id_, {})
        if method == "tools/list":
            return _rpc_result(id_, {"tools": [t.describe() for t in self.tools.values() if t.read_only or actor.scope != "read"]})
        if method == "tools/call":
            name = params.get("name")
            tool = self.tools.get(name) if isinstance(name, str) else None
            if tool is None:
                return _rpc_error(id_, -32602, f"Unknown tool: {name}")
            return _rpc_result(id_, await self.call_tool(tool, params.get("arguments"), actor))
        if method.startswith(("resources/", "prompts/")):
            try:
                handler = self.resources if method.startswith("resources/") else self.prompts
                return _rpc_result(id_, await handler.handle(method, params, actor))
            except RpcError as exc:
                return _rpc_error(id_, exc.code, exc.message)
        return _rpc_error(id_, -32601, f"Method not found: {method}")

    def _should_log_read(self, actor: Actor, name: str, args: Any, status: Any, read_only: bool = True) -> bool:
        """Whether to write an Activity entry for this call. Collapses polling: identical consecutive read-only
        calls (same args, same job status) from one key within 10 minutes are logged once."""
        if not read_only:
            self._last_read.pop(actor.key_id, None)
            return True
        sig = json.dumps([name, args, status], sort_keys=True, default=str)
        prev = self._last_read.get(actor.key_id)
        now = time.monotonic()
        if prev and prev[0] == sig and now - prev[1] < 600:
            return False
        self._last_read[actor.key_id] = (sig, now)
        return True

    async def call_tool(self, tool: Tool, raw_args: Any, actor: Actor) -> dict[str, Any]:
        t0 = time.monotonic()
        actor.job_ids.clear()
        actor.destructive = False
        if actor.scope == "read" and not tool.read_only:
            msg = (f"This key is read-only, so it cannot use {tool.name}. Ask the owner for a full-access key "
                   "(HoloBurn → Settings → Assistants).")
            self.activity.append(
                source="mcp", key_id=actor.key_id, key_name=actor.key_name, tool=tool.name,
                args=raw_args if isinstance(raw_args, dict) else {}, result="error", error=msg,
                destructive=False, duration_ms=int((time.monotonic() - t0) * 1000),
            )
            return {"content": [{"type": "text", "text": msg}], "isError": True}
        error: Optional[str] = None
        error_request_id: Optional[str] = None
        result: Any = None
        try:
            args = validate_args(tool.schema, raw_args)
            if tool.destructive and tool.name != "burn_iso":
                # burn_iso manages its own flag (dry runs and burn requests are not destructive).
                actor.destructive = True
            result = await tool.fn(args)
        except ToolError as exc:
            error = str(exc)
            error_request_id = exc.request_id
        except MediaError as exc:
            error = str(exc)
        except HTTPException as exc:
            error = str(exc.detail)
        except Exception as exc:  # unexpected: don't leak a traceback, keep the message short
            error = f"{type(exc).__name__}: {exc}"[:300]
        images: list[tuple[str, bytes, dict[str, Any]]] = []
        if isinstance(result, ToolResult):
            images = result.images
            result = dict(result.data)
            if images:
                result.setdefault("images", [
                    {"name": m.get("name"), "mime": mime, "width": m.get("width"), "height": m.get("height"),
                     "bytes": len(raw), "url": m.get("url")}
                    for mime, raw, m in images
                ])
        data = result if isinstance(result, dict) else None
        job_id = None
        if data and data.get("job_id"):
            job_id = data["job_id"]
        elif actor.job_ids:
            job_id = actor.job_ids[-1]
        request_id = data.get("request_id") if data else error_request_id
        skip_log = not self._should_log_read(actor, tool.name, raw_args, (data or {}).get("status"), tool.read_only and not error)
        if not skip_log:
            extra: dict[str, Any] = {"request_id": request_id} if request_id and self._log_request_id else {}
            call = mcp_session.current_call.get()
            if call is not None and call.via:
                extra["via"] = call.via  # the user confirmed this call in the agent's form (§11.2.4)
            self.activity.append(
                source="mcp", key_id=actor.key_id, key_name=actor.key_name, tool=tool.name,
                args=raw_args if isinstance(raw_args, dict) else {}, result="error" if error else "ok",
                job_id=job_id, error=error, destructive=actor.destructive,
                duration_ms=int((time.monotonic() - t0) * 1000), **extra,
            )
        if error:
            return {"content": [{"type": "text", "text": error}], "isError": True}
        text = json.dumps(result, ensure_ascii=False, default=str)
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        for mime, raw, _meta in images:
            content.append({"type": "image", "data": base64.b64encode(raw).decode("ascii"), "mimeType": mime})
        out: dict[str, Any] = {"content": content, "isError": False}
        if isinstance(result, dict):
            out["structuredContent"] = json.loads(text)
        return out
