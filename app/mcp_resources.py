"""MCP resources: a thin, read-only map onto the existing read-only tools (docs/specs/assistants.md section 11.3.1).

`resources/read` parses the URI and calls the read-only tool function directly (`server.tools[name].fn`), so
validation, size caps, the image pipeline and the allow-lists are the tools' own code. Nothing is written except
one Activity entry per read. ISOs, model files, videos, bundles, backups, Mixtape files and drive state are never
exposed.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import time
from typing import Any, Optional
from urllib.parse import unquote

from fastapi import HTTPException

try:
    from mcp_media import MediaError
    from mcp_server import RpcError, ToolError, ToolResult, call_endpoint
except ImportError:  # pragma: no cover - package-style import
    from app.mcp_media import MediaError
    from app.mcp_server import RpcError, ToolError, ToolResult, call_endpoint

MCP_RESOURCES_PAGE = 100
MAX_JSON_BYTES = 256 * 1024
MAX_URI_LEN = 600
IMAGE_MAX_PX = 1024
PREFIX = "holoburn://"
_SEG = re.compile(r"^[A-Za-z0-9._-]{1,200}$")

JSON = "application/json"
# (template, name, mime, description) for every parametrized resource (RFC 6570 level 1).
TEMPLATES = [
    ("holoburn://library/{id}", "library-item", JSON, "Metadata of one Asset Library item"),
    ("holoburn://library/{id}/thumb.png", "library-thumb", "image/png", "Thumbnail of a library item"),
    ("holoburn://library/{id}/image", "library-image", "image/png", "The image of a library image item (images only)"),
    ("holoburn://library/{id}/depth.png", "library-depth", "image/png", "Depth map of a library image item"),
    ("holoburn://library/{id}/file/{file}", "library-file", "image/png", "An image file inside a library item"),
    ("holoburn://outputs/{id}", "output", JSON, "One generated output (as list_isos shows it)"),
    ("holoburn://outputs/{id}/preview/{file}", "output-preview", "image/png", "A preview PNG of an output"),
    ("holoburn://outputs/{id}/hologram.png", "output-hologram", "image/png", "Server-side Physical LED render of an output (default LED)"),
    ("holoburn://projects/{id}", "project", JSON, "One saved project"),
    ("holoburn://projects/{id}/thumb.png", "project-thumb", "image/png", "Thumbnail of a project"),
    ("holoburn://jobs/{job_id}", "job", JSON, "Status and the last 50 log lines of a job"),
]
STATIC = [
    ("holoburn://status", "status", "HoloBurn status", "Version, readiness and job counts"),
    ("holoburn://settings", "settings", "Settings", "HoloBurn settings (allow-listed fields)"),
    ("holoburn://presets", "presets", "Disc presets", "Disc presets and their geometry"),
    ("holoburn://batch", "batch", "Disc batch", "The selected disc batch and its history"),
]


def _seg(value: str, uri: str) -> str:
    v = unquote(value)
    if not _SEG.match(v) or v in (".", ".."):
        raise RpcError(-32602, f"Malformed resource URI: {uri[:120]}")
    return v


def _file(parts: list[str], uri: str) -> str:
    segs = [unquote(p) for p in parts]
    flat = [x for s in segs for x in s.split("/")]
    if not flat or any(not _SEG.match(x) or x in (".", "..") for x in flat):
        raise RpcError(-32602, f"Malformed resource URI: {uri[:120]}")
    return "/".join(flat)


def _cap_json(obj: Any) -> str:
    """JSON text of at most MAX_JSON_BYTES: lists are sliced and "truncated": true is added."""
    text = json.dumps(obj, ensure_ascii=False, default=str)
    if len(text.encode("utf-8")) <= MAX_JSON_BYTES or not isinstance(obj, dict):
        return text
    obj = dict(obj)
    obj["truncated"] = True
    for _ in range(40):
        lists = [k for k, v in obj.items() if isinstance(v, list) and len(v) > 1]
        if not lists:
            break
        k = max(lists, key=lambda x: len(json.dumps(obj[x], default=str)))
        obj[k] = obj[k][: len(obj[k]) // 2]
        text = json.dumps(obj, ensure_ascii=False, default=str)
        if len(text.encode("utf-8")) <= MAX_JSON_BYTES:
            return text
    return json.dumps({"truncated": True}) if len(text.encode("utf-8")) > MAX_JSON_BYTES else text


class Resources:
    def __init__(self, server: Any):
        self.server = server

    # ───────────────────────── dispatch ─────────────────────────

    async def handle(self, method: str, params: dict[str, Any], actor: Any) -> dict[str, Any]:
        if method == "resources/list":
            return await self._list(params.get("cursor"))
        if method == "resources/templates/list":
            return {"resourceTemplates": [{"uriTemplate": t, "name": n, "title": n.replace("-", " ").capitalize(), "mimeType": m, "description": d}
                                          for t, n, m, d in TEMPLATES]}
        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri or len(uri) > MAX_URI_LEN or any(ord(c) < 32 for c in uri):
                raise RpcError(-32602, "uri must be a string")
            return await self._read_logged(uri, actor)
        raise RpcError(-32601, f"Method not found: {method}")

    # ───────────────────────── list ─────────────────────────

    async def _entries(self) -> list[dict[str, Any]]:
        srv = self.server.srv
        out: list[dict[str, Any]] = [{"uri": u, "name": n, "title": t, "mimeType": JSON, "description": d} for u, n, t, d in STATIC]
        lib = (await call_endpoint(srv.list_library, kind=None, q=None, tag=None)).get("items") or []
        for m in sorted(lib, key=lambda x: str(x.get("created_at") or ""), reverse=True):
            id_ = str(m.get("id") or "")
            if not _SEG.match(id_):
                continue
            name = str(m.get("name") or id_)[:120]
            out.append({"uri": f"{PREFIX}library/{id_}", "name": id_, "title": name, "mimeType": JSON,
                        "description": f"Library item ({m.get('kind', 'asset')})"})
            out.append({"uri": f"{PREFIX}library/{id_}/thumb.png", "name": f"{id_}-thumb", "title": f"{name} (thumbnail)",
                        "mimeType": "image/png", "description": "Thumbnail"})
        for o in (await call_endpoint(srv.list_outputs)).get("items") or []:
            id_ = str(o.get("id") or "")
            if not _SEG.match(id_):
                continue
            name = str(o.get("name") or id_)[:120]
            out.append({"uri": f"{PREFIX}outputs/{id_}", "name": id_, "title": name, "mimeType": JSON,
                        "description": f"Output ({o.get('kind', 'disc')})"})
            first = next((p.rsplit("/", 1)[-1] for p in o.get("previews") or [] if p.lower().endswith(".png")), None)
            if first and _SEG.match(first):
                out.append({"uri": f"{PREFIX}outputs/{id_}/preview/{first}", "name": f"{id_}-preview", "title": f"{name} (preview)",
                            "mimeType": "image/png", "description": "First preview image"})
        return out

    async def _list(self, cursor: Any) -> dict[str, Any]:
        offset = 0
        if cursor is not None:
            try:
                raw = base64.b64decode(str(cursor), validate=True).decode("ascii")
                if not raw.startswith("o:"):
                    raise ValueError
                offset = int(raw[2:])
                if offset < 0:
                    raise ValueError
            except (binascii.Error, ValueError, UnicodeError):
                raise RpcError(-32602, "Invalid cursor") from None
        entries = await self._entries()
        page = entries[offset: offset + MCP_RESOURCES_PAGE]
        res: dict[str, Any] = {"resources": page}
        if offset + MCP_RESOURCES_PAGE < len(entries):
            res["nextCursor"] = base64.b64encode(f"o:{offset + MCP_RESOURCES_PAGE}".encode()).decode()
        return res

    # ───────────────────────── read ─────────────────────────

    def _route(self, uri: str) -> tuple[str, dict[str, Any], str]:
        """(tool name, tool arguments, kind: json|image) for a URI; RpcError for malformed or unknown ones."""
        if not uri.startswith(PREFIX):
            raise RpcError(-32002, f"Resource not found: {uri[:120]}")
        if "?" in uri or "#" in uri:
            raise RpcError(-32602, f"Malformed resource URI: {uri[:120]}")
        parts = uri[len(PREFIX):].split("/")
        head, rest = parts[0], parts[1:]
        notfound = RpcError(-32002, f"Resource not found: {uri[:120]}")
        if head in ("status", "settings", "batch", "presets") and not rest:
            if head == "presets":
                return "list_presets", {}, "json"
            return "lookup", {"what": head}, "json"
        if head not in ("library", "outputs", "projects", "jobs") or not rest:
            raise notfound
        id_ = _seg(rest[0], uri)
        tail = rest[1:]
        px = {"max_px": IMAGE_MAX_PX}
        if head == "library":
            if not tail:
                return "get_asset", {"id": id_}, "json"
            if tail == ["thumb.png"]:
                return "view", {"target": "asset_thumb", "id": id_, **px}, "image"
            if tail == ["image"]:
                return "view", {"target": "asset_image", "id": id_, **px}, "image"
            if tail == ["depth.png"]:
                return "view", {"target": "depth_map", "id": id_, **px}, "image"
            if tail[0] == "file" and len(tail) > 1:
                return "view", {"target": "asset_file", "id": id_, "file": _file(tail[1:], uri), **px}, "image"
        elif head == "outputs":
            if not tail:
                return "lookup", {"what": "output", "id": id_}, "json"
            if tail[0] == "preview" and len(tail) == 2:
                return "view", {"target": "output_preview", "id": id_, "file": _seg(tail[1], uri), **px}, "image"
            if tail == ["hologram.png"]:
                return "view", {"target": "output_hologram", "id": id_}, "image"  # default render (768 px)
        elif head == "projects":
            if not tail:
                return "lookup", {"what": "project", "id": id_}, "json"
            if tail == ["thumb.png"]:
                return "view", {"target": "project_thumb", "id": id_, **px}, "image"
        elif head == "jobs" and not tail:
            return "job_status", {"job_id": id_, "log_lines": 50}, "json"
        for t in tail:  # validate what is left so a malformed tail is -32602, not "not found"
            _seg(t, uri)
        raise notfound

    async def _read_logged(self, uri: str, actor: Any) -> dict[str, Any]:
        t0 = time.monotonic()
        error: Optional[str] = None
        status = None
        try:
            contents, status = await self._read(uri)
            return {"contents": [contents]}
        except RpcError as exc:
            error = exc.message
            raise
        except Exception as exc:  # unexpected: keep the message short, report it as an internal error
            error = f"{type(exc).__name__}: {exc}"[:300]
            raise RpcError(-32603, error) from exc
        finally:
            srv = self.server
            if srv._should_log_read(actor, "resources/read", {"uri": uri}, status, not error):
                srv.activity.append(
                    source="mcp", key_id=actor.key_id, key_name=actor.key_name, tool="resources/read", args={"uri": uri},
                    result="error" if error else "ok", error=error, destructive=False,
                    duration_ms=int((time.monotonic() - t0) * 1000))

    async def _read(self, uri: str) -> tuple[dict[str, Any], Any]:
        name, args, kind = self._route(uri)
        tool = self.server.tools[name]
        try:
            result = await tool.fn(args)
        except HTTPException as exc:
            raise RpcError(-32002, f"Resource not found: {uri[:120]}" if exc.status_code == 404 else str(exc.detail)) from exc
        except (ToolError, MediaError) as exc:
            msg = str(exc)
            low = msg.lower()
            raise RpcError(-32002, f"Resource not found: {uri[:120]}" if "not found" in low or "no preview" in low else msg) from exc
        if kind == "image":
            images = result.images if isinstance(result, ToolResult) else []
            if not images:
                raise RpcError(-32002, f"{uri[:120]} is not an image")
            mime, raw, _meta = images[0]
            return {"uri": uri, "mimeType": mime, "blob": base64.b64encode(raw).decode("ascii")}, None
        data = result.data if isinstance(result, ToolResult) else result
        return {"uri": uri, "mimeType": JSON, "text": _cap_json(data)}, (data.get("status") if isinstance(data, dict) else None)
