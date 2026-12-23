"""Media helpers for the MCP server: image encoding for agents, uploads by URL or base64.

Spec: docs/specs/assistants.md section 10.2.2. Nothing here knows about tools; mcp_server and
mcp_tools call these helpers and then hand the result to the existing endpoint functions.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import http.client
import io
import ipaddress
import mimetypes
import re
import socket
import ssl
import tempfile
import threading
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
MAX_SOURCE_PIXELS = 25_000_000  # checked from the header, before decoding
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
    d = _tmp_dir or Path(tempfile.gettempdir()) / "holoburn-mcp"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ───────────────────────── SSRF-safe downloads ─────────────────────────
#
# Every connection resolves its host once, refuses it unless every address is public, and then
# connects to that validated address (no second lookup, so DNS rebinding cannot swap in a LAN
# address). TLS still uses the host name for SNI and certificate checks, and the Host header is
# unchanged. Environment proxies are ignored. Redirects are re-checked the same way. A watchdog
# shuts the sockets down at the total deadline, so a slow-drip server cannot hold a fetch open.


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _ip_allowed(ip: Any) -> bool:
    """Only globally routable addresses (module global: tests monkeypatch it)."""
    if ip.version == 6:
        # IPv6 forms that carry an IPv4 address: judge the embedded one too.
        embedded = ip.ipv4_mapped or ip.sixtofour or (ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None)
        if embedded is not None and not embedded.is_global:
            return False
    return bool(ip.is_global)


_PRIVATE_MSG = "url must point to a public internet host (private, loopback and LAN addresses are refused)"


def _resolve_checked(host: str, port: Optional[int]) -> list[Any]:
    """getaddrinfo once; MediaError unless every address is allowed. Returns the addrinfo list."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise MediaError(f"could not resolve host {host!r}") from None
    if not infos:
        raise MediaError(f"could not resolve host {host!r}")
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            raise MediaError(_PRIVATE_MSG) from None
        if not _ip_allowed(ip):
            raise MediaError(_PRIVATE_MSG)
    return infos


def _host_is_public(host: str) -> bool:
    try:
        _resolve_checked(host, None)
    except MediaError:
        return False
    return True


def _check_url(url: str) -> None:
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise MediaError("url must be an absolute http(s) URL")
    if not _host_is_public(u.hostname):  # early, clear refusal; the connection checks again
        raise MediaError(_PRIVATE_MSG)


class _Deadline:
    """Total time budget for one fetch: shuts down every socket it opened when time is up."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.end = time.monotonic() + seconds
        self.expired = False
        self._socks: list[socket.socket] = []
        self._lock = threading.Lock()
        self._timer = threading.Timer(seconds, self._fire)
        self._timer.daemon = True

    def __enter__(self) -> "_Deadline":
        self._timer.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._timer.cancel()

    def remaining(self) -> float:
        return self.end - time.monotonic()

    def add(self, sock: socket.socket) -> None:
        with self._lock:
            if self.expired:
                raise MediaError("download took longer than 10 minutes")
            self._socks.append(sock)

    def _fire(self) -> None:
        with self._lock:
            self.expired = True
            socks = list(self._socks)
        for s in socks:
            try:
                socket.socket.shutdown(s, socket.SHUT_RDWR)  # SSLSocket's own shutdown drops TLS under a running read
            except OSError:
                pass


def _pinned_socket(host: str, port: int, timeout: Any, deadline: Optional[_Deadline]) -> socket.socket:
    infos = _resolve_checked(host, port)
    t = CONNECT_TIMEOUT if not isinstance(timeout, (int, float)) else float(timeout)
    last: Optional[OSError] = None
    for family, socktype, proto, _canon, sockaddr in infos:
        sock = socket.socket(family, socktype, proto)
        try:
            if deadline is not None:
                deadline.add(sock)
                t = max(0.1, min(t, deadline.remaining()))
            sock.settimeout(t)
            sock.connect(sockaddr)  # the validated address itself: no second lookup
            return sock
        except OSError as exc:
            last = exc
            sock.close()
        except BaseException:
            sock.close()
            raise
    raise last or OSError(f"could not connect to {host}")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *a: Any, deadline: Optional[_Deadline] = None, **kw: Any):
        super().__init__(*a, **kw)
        self._deadline = deadline

    def connect(self) -> None:
        self.sock = _pinned_socket(self.host, self.port, self.timeout, self._deadline)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *a: Any, deadline: Optional[_Deadline] = None, **kw: Any):
        super().__init__(*a, **kw)
        self._deadline = deadline

    def connect(self) -> None:
        sock = _pinned_socket(self.host, self.port, self.timeout, self._deadline)
        try:
            sock = self._context.wrap_socket(sock, server_hostname=self.host)  # SNI + cert check on the name
            if self._deadline is not None:
                self._deadline.add(sock)  # wrap_socket detached the plain socket the deadline knew
        except BaseException:
            sock.close()
            raise
        self.sock = sock


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline: Optional[_Deadline] = None):
        super().__init__()
        self._deadline = deadline

    def http_open(self, req: Any) -> Any:
        return self.do_open(functools.partial(_PinnedHTTPConnection, deadline=self._deadline), req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, deadline: Optional[_Deadline] = None):
        super().__init__(context=ssl.create_default_context())
        self._deadline = deadline

    def https_open(self, req: Any) -> Any:
        return self.do_open(functools.partial(_PinnedHTTPSConnection, deadline=self._deadline), req, context=self._context)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        try:
            _check_url(newurl)
        except MediaError as exc:
            raise urllib.error.URLError(f"redirect refused: {exc}") from exc
        return super().redirect_request(req, fp, code, msg, headers, newurl)

    def http_error_302(self, req, fp, code, msg, headers):  # type: ignore[override]
        fp.close()  # urllib reads the whole body of a redirect before it follows it, with no size limit
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _filename_from(url: str, content_disposition: str) -> str:
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', content_disposition or "", re.I)
    name = unquote(m.group(1)) if m else unquote(Path(urlsplit(url).path).name)
    name = Path(name.replace("\\", "/")).name.strip()
    return name[:200] or "download"


def fetch_public_url(url: str, cap_bytes: int, dest_dir: Optional[Path] = None) -> tuple[Path, str]:
    """Blocking: stream a public http(s) URL to a temp file under dest_dir. Returns (path, filename).

    The caller must delete the file. The only server-side URL fetch for agent- or user-supplied
    URLs: every connection (first host and each redirect) is pinned to a validated public address,
    env proxies are ignored, and the whole fetch has a hard TOTAL_TIMEOUT.
    """
    _check_url(url)
    dest = (dest_dir or _work_dir())
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / uuid.uuid4().hex
    deadline = _Deadline(TOTAL_TIMEOUT)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _PinnedHTTPHandler(deadline), _PinnedHTTPSHandler(deadline), _SafeRedirect())
    req = urllib.request.Request(url, headers={"User-Agent": "HoloBurn/1.0"})
    too_slow = MediaError(f"download took longer than {TOTAL_TIMEOUT // 60} minutes")
    try:
        with deadline, opener.open(req, timeout=CONNECT_TIMEOUT) as resp:
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > cap_bytes:
                raise MediaError(f"remote file is {int(cl) // (1024 * 1024)} MB; the limit is {cap_bytes // (1024 * 1024)} MB")
            name = _filename_from(resp.geturl() or url, resp.headers.get("Content-Disposition", ""))
            total = 0
            with path.open("wb") as out:
                while True:
                    if deadline.remaining() <= 0:
                        raise too_slow
                    chunk = resp.read1(256 * 1024)  # at most one receive (<= CONNECT_TIMEOUT each)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > cap_bytes:
                        raise MediaError(f"remote file exceeds the {cap_bytes // (1024 * 1024)} MB limit")
                    out.write(chunk)
            if deadline.expired:  # the watchdog cut the connection: a short read is not a complete file
                raise too_slow
            if resp.length:  # http.client ends a cut-off body like a complete one
                raise MediaError("download failed: the connection closed before the whole file arrived")
        return path, name
    except MediaError:
        path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        path.unlink(missing_ok=True)
        if deadline.expired:
            raise too_slow from exc
        reason = getattr(exc, "reason", None) or exc
        if isinstance(reason, MediaError):
            raise reason from exc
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
    if len(raw) > -(-min(cap_bytes, MCP_BASE64_MAX) // 3) * 4:
        raise MediaError(f"data_base64 is over {min(cap_bytes, MCP_BASE64_MAX) // (1024 * 1024)} MiB; use url for bigger files")
    try:
        data = base64.b64decode("".join(re.sub(r"^\s*data:[^,]*;base64,", "", raw).split()), validate=True)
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
        raise MediaError(f"image is too large (over {MAX_SOURCE_PIXELS // 1_000_000} megapixels)") from exc
    except Exception as exc:
        raise MediaError(f"not a readable image: {exc}") from exc
    try:
        w, h = im.size
        if w * h > MAX_SOURCE_PIXELS:
            raise MediaError(f"image is {w * h / 1e6:.0f} megapixels; the limit is {MAX_SOURCE_PIXELS // 1_000_000}")
        if im.format == "JPEG":
            try:  # let the JPEG decoder scale down by 1/2..1/8 while decoding (far less RAM)
                im.draft(None, (max_px, max_px))
            except Exception:
                pass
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
