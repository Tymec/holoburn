"""Media helpers for the MCP server: image encoding for agents, uploads by URL or base64.

Spec: docs/specs/assistants.md section 10.2.2. Nothing here knows about tools; mcp_server and
mcp_tools call these helpers and then hand the result to the existing endpoint functions.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import ipaddress
import mimetypes
import re
import socket
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import weakref
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import unquote, urlsplit

from starlette.datastructures import UploadFile

MCP_BASE64_MAX = 8 * 1024 * 1024  # decoded bytes
BASE64_SCHEMA_MAXLEN = 11184812  # ceil(MCP_BASE64_MAX / 3) * 4
MAX_SOURCE_PIXELS = 40_000_000
MAX_IMAGE_BYTES = 1_500_000
MAX_REDIRECTS = 5
MIN_MAX_PX = 16  # spec says 128; 16 lets agents ask for tiny previews (and tests use 32)
CONNECT_TIMEOUT = 30
TOTAL_TIMEOUT = 600
SPOOL_MAX = 1024 * 1024

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")

# Cap per upload target, in bytes.
CAP_ASSET = 250 * 1024 * 1024
CAP_IMAGE = 32 * 1024 * 1024
CAP_PRESET = 1024 * 1024
CAP_PROJECT = 200 * 1024 * 1024
CAP_MIXTAPE = 1024 * 1024 * 1024


class MediaError(Exception):
    """User-facing media problem; mcp_server re-raises it as a ToolError."""


_tmp_dir: Optional[Path] = None


def configure(tmp_dir: Path) -> None:
    """Where URL downloads are streamed to (DATA_DIR/tmp/mcp)."""
    global _tmp_dir
    _tmp_dir = Path(tmp_dir)


def _work_dir() -> Path:
    d = _tmp_dir or Path(tempfile.gettempdir()) / "holodisc-mcp"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ───────────────────────── SSRF-safe downloads ─────────────────────────


def _host_is_public(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    if not infos:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if not ip.is_global:
            return False
    return True


_PRIVATE_MSG = "url must point to a public internet host (private, loopback and LAN addresses are refused)"


def _check_url(url: str) -> None:
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise MediaError("url must be an absolute http(s) URL")
    if not _host_is_public(u.hostname):  # module global: tests monkeypatch it
        raise MediaError(_PRIVATE_MSG)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        try:
            _check_url(newurl)
        except MediaError as exc:
            raise urllib.error.URLError(f"redirect refused: {exc}") from exc
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _filename_from(url: str, content_disposition: str) -> str:
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', content_disposition or "", re.I)
    name = unquote(m.group(1)) if m else unquote(Path(urlsplit(url).path).name)
    name = Path(name.replace("\\", "/")).name.strip()
    return name[:200] or "download"


def fetch_public_url(url: str, cap_bytes: int, dest_dir: Optional[Path] = None) -> tuple[Path, str]:
    """Blocking: stream a public http(s) URL to a temp file under dest_dir. Returns (path, filename).

    The caller must delete the file. Host checks run on the first host and on every redirect.
    """
    _check_url(url)
    dest = (dest_dir or _work_dir())
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / uuid.uuid4().hex
    opener = urllib.request.build_opener(_SafeRedirect())
    req = urllib.request.Request(url, headers={"User-Agent": "HoloDiscStudio/1.0"})
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=CONNECT_TIMEOUT) as resp:
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > cap_bytes:
                raise MediaError(f"remote file is {int(cl) // (1024 * 1024)} MB; the limit is {cap_bytes // (1024 * 1024)} MB")
            name = _filename_from(resp.geturl() or url, resp.headers.get("Content-Disposition", ""))
            total = 0
            with path.open("wb") as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > cap_bytes:
                        raise MediaError(f"remote file exceeds the {cap_bytes // (1024 * 1024)} MB limit")
                    if time.monotonic() - t0 > TOTAL_TIMEOUT:
                        raise MediaError("download took longer than 10 minutes")
                    out.write(chunk)
        return path, name
    except MediaError:
        path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        path.unlink(missing_ok=True)
        reason = getattr(exc, "reason", None) or exc
        raise MediaError(f"download failed: {reason}") from exc


# ───────────────────────── uploads ─────────────────────────


def _check_ext(name: str, allowed_ext: Optional[Iterable[str]]) -> None:
    if allowed_ext is None:
        return
    allowed = tuple(allowed_ext)
    if Path(name).suffix.lower() not in allowed:
        raise MediaError(f"file type not allowed; expected one of {', '.join(allowed)}")


async def upload_from_args(
    args: dict[str, Any],
    cap_bytes: int,
    allowed_ext: Optional[Iterable[str]] = None,
    *,
    url_key: str = "url",
    b64_key: str = "data_base64",
    name_key: str = "filename",
    required: bool = True,
) -> Optional[UploadFile]:
    """Build a Starlette UploadFile from `url` or `data_base64`+`filename` tool arguments.

    Exactly one source must be given. The caller closes the result (`await up.close()`).
    Data lives in a spooled temp file (RAM up to 1 MiB, then disk); URL downloads are streamed to
    disk and the temp file is unlinked as soon as it is open, so nothing is left behind.
    """
    url = args.get(url_key)
    b64 = args.get(b64_key)
    fname = args.get(name_key)
    if url and b64:
        raise MediaError(f"give either {url_key} or {b64_key}, not both")
    if not url and not b64:
        if required:
            raise MediaError(f"provide {url_key}, or {b64_key} together with {name_key}")
        return None
    if url:
        path, name = await asyncio.to_thread(fetch_public_url, str(url).strip(), cap_bytes)
        try:
            _check_ext(name, allowed_ext)
            fh = path.open("rb")
        except Exception:
            path.unlink(missing_ok=True)
            raise
        path.unlink(missing_ok=True)  # the open handle keeps the data until closed
        return UploadFile(file=fh, filename=name, size=None)
    if not fname:
        raise MediaError(f"{b64_key} needs {name_key}")
    name = Path(str(fname).replace("\\", "/")).name.strip()
    if not name:
        raise MediaError(f"invalid {name_key}")
    _check_ext(name, allowed_ext)
    raw = str(b64)
    # Check the size before decoding anything.
    if len(raw) > (min(cap_bytes, MCP_BASE64_MAX) // 3 + 2) * 4:
        raise MediaError(f"data_base64 is over {min(cap_bytes, MCP_BASE64_MAX) // (1024 * 1024)} MiB; use url for bigger files")
    try:
        data = base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise MediaError(f"{b64_key} is not valid base64") from exc
    if len(data) > min(cap_bytes, MCP_BASE64_MAX):
        raise MediaError(f"decoded data is over {min(cap_bytes, MCP_BASE64_MAX) // (1024 * 1024)} MiB; use url for bigger files")
    if not data:
        raise MediaError(f"{b64_key} is empty")
    spool = tempfile.SpooledTemporaryFile(max_size=SPOOL_MAX)
    spool.write(data)
    spool.seek(0)
    return UploadFile(file=spool, filename=name, size=len(data))


async def close_uploads(*ups: Optional[UploadFile]) -> None:
    for up in ups:
        if up is not None:
            try:
                await up.close()
            except Exception:
                pass


# ───────────────────────── response bytes ─────────────────────────


def response_bytes(resp: Any) -> tuple[Any, str]:
    """(bytes | Path, mime) of a FileResponse or Response returned by an endpoint function."""
    path = getattr(resp, "path", None)
    if path is not None:
        p = Path(path)
        mime = getattr(resp, "media_type", None) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        return p, str(mime)
    body = getattr(resp, "body", None)
    if body is None:
        raise MediaError("endpoint returned no file content")
    return bytes(body), str(getattr(resp, "media_type", None) or "application/octet-stream")


# ───────────────────────── image encoding ─────────────────────────

_sems: "weakref.WeakKeyDictionary[Any, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _decode_semaphore() -> asyncio.Semaphore:
    """One decode at a time (RAM). Kept per event loop so test clients with their own loops work."""
    loop = asyncio.get_running_loop()
    sem = _sems.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(1)
        _sems[loop] = sem
    return sem


def _to_displayable(im: Any) -> Any:
    from PIL import Image

    if im.mode == "F":
        return im.convert("L")
    if im.mode in ("I;16", "I;16L", "I;16B", "I"):
        import numpy as np

        arr = np.clip(np.asarray(im), 0, 65535).astype(np.uint16)
        # 16-bit depth maps map linearly to 8-bit; plain 8-bit-range data in an I image stays as it is.
        out = (arr // 257).astype(np.uint8) if int(arr.max() or 0) > 255 else arr.astype(np.uint8)
        return Image.fromarray(out, "L")
    if im.mode in ("P", "PA"):
        return im.convert("RGBA")
    if im.mode == "LA":
        return im.convert("RGBA")
    if im.mode in ("CMYK", "YCbCr", "LAB", "HSV"):
        return im.convert("RGB")
    if im.mode not in ("L", "RGB", "RGBA"):
        return im.convert("RGB")
    return im


def _encode_sync(src: Any, max_px: int) -> tuple[str, bytes, int, int]:
    from PIL import Image, ImageOps

    max_px = max(MIN_MAX_PX, min(1568, int(max_px)))
    try:
        im = Image.open(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else str(src))
    except Image.DecompressionBombError as exc:
        raise MediaError("image is too large (over 40 megapixels)") from exc
    except Exception as exc:
        raise MediaError(f"not a readable image: {exc}") from exc
    try:
        w, h = im.size
        if w * h > MAX_SOURCE_PIXELS:
            raise MediaError(f"image is {w * h / 1e6:.0f} megapixels; the limit is 40")
        if getattr(im, "n_frames", 1) > 1:
            im.seek(0)
        im = ImageOps.exif_transpose(im) or im
        im = _to_displayable(im)
        im.thumbnail((max_px, max_px), Image.LANCZOS)
        size = im.size
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=False)
        if buf.tell() <= MAX_IMAGE_BYTES:
            return "image/png", buf.getvalue(), size[0], size[1]
        flat = im
        if im.mode == "RGBA":
            flat = Image.new("RGB", im.size, (255, 255, 255))
            flat.paste(im, mask=im.getchannel("A"))
        cur = flat
        for attempt in range(3):
            buf = io.BytesIO()
            cur.save(buf, "JPEG", quality=85)
            if buf.tell() <= MAX_IMAGE_BYTES or attempt == 2:
                return "image/jpeg", buf.getvalue(), cur.size[0], cur.size[1]
            cur = cur.resize((max(1, cur.size[0] // 2), max(1, cur.size[1] // 2)), Image.LANCZOS)
        raise MediaError("could not encode image")  # pragma: no cover
    finally:
        try:
            im.close()
        except Exception:
            pass


async def encode_image(src: Any, max_px: int = 1024) -> tuple[str, bytes, int, int]:
    """Decode `src` (Path or bytes) and return (mime, bytes, width, height), downscaled to max_px.

    Runs in a worker thread, one decode at a time.
    """
    async with _decode_semaphore():
        return await asyncio.to_thread(_encode_sync, src, max_px)
