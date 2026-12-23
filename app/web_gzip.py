"""gzip for the page and its scripts and styles only. A blanket GZipMiddleware would also compress ISO downloads."""

from __future__ import annotations

import gzip
import hashlib
import os
import stat
from typing import Callable

import anyio
from fastapi import Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.staticfiles import NotModifiedResponse

SUFFIXES = (".js", ".css", ".svg")
_cache: dict[str, tuple[object, bytes]] = {}  # one entry per file (and one for the page)


def accepts_gzip(headers: Headers) -> bool:
    """A Range request is answered from the uncompressed file."""
    if "range" in headers:
        return False
    weights: dict[str, float] = {}
    for part in headers.get("accept-encoding", "").lower().split(","):
        name, _, param = part.partition(";")
        key, _, value = param.partition("=")
        try:
            weights[name.strip()] = float(value) if key.strip() == "q" else 1.0
        except ValueError:
            weights[name.strip()] = 0.0
    return weights.get("gzip", weights.get("*", 0.0)) > 0


async def _compressed(name: str, version: object, read: Callable[[], bytes]) -> bytes:
    """Compressed once per version, off the event loop."""
    hit = _cache.get(name)
    if hit and hit[0] == version:
        return hit[1]
    data = await anyio.to_thread.run_sync(lambda: gzip.compress(read(), 6, mtime=0))
    _cache[name] = (version, data)
    return data


def _gzip_response(data: bytes, headers: dict[str, str], method: str) -> Response:
    headers = {**headers, "content-encoding": "gzip", "content-length": str(len(data))}
    return Response(b"" if method == "HEAD" else data, headers=headers)


async def page_response(page: str, request: Request) -> Response:
    """The start page, with an ETag of its own for each of the two forms."""
    body = page.encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()[:32]
    packed = accepts_gzip(request.headers)
    etag = f'"{digest}-gz"' if packed else f'"{digest}"'
    headers = {"etag": etag, "vary": "Accept-Encoding", "content-type": "text/html; charset=utf-8"}
    asked = [t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")]
    if etag in asked:
        return NotModifiedResponse(Headers(headers))
    if packed:
        return _gzip_response(await _compressed("/", digest, lambda: body), headers, request.method)
    return Response(body, headers=headers)


def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


class GzipStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        if not path.lower().endswith(SUFFIXES) or scope["method"] not in ("GET", "HEAD"):
            return await super().get_response(path, scope)
        request = Headers(scope=scope)
        if accepts_gzip(request):
            try:
                full, info = await anyio.to_thread.run_sync(self.lookup_path, path)
            except (OSError, ValueError):
                info = None  # the plain path below answers it
            if info and stat.S_ISREG(info.st_mode):
                plain = FileResponse(full, stat_result=info)  # for its headers
                headers = {
                    "etag": plain.headers["etag"][:-1] + '-gz"',
                    "last-modified": plain.headers["last-modified"],
                    "content-type": plain.headers["content-type"],
                    "vary": "Accept-Encoding",
                }
                if self.is_not_modified(Headers(headers), request):
                    return NotModifiedResponse(Headers(headers))
                data = await _compressed(os.fspath(full), (info.st_mtime_ns, info.st_size), lambda: _read(full))
                return _gzip_response(data, headers, scope["method"])
        response = await super().get_response(path, scope)
        response.headers["vary"] = "Accept-Encoding"
        return response
