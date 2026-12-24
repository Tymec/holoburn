"""How much one request may send, checked while it arrives.

Starlette writes a whole form to temporary files before a route sees it, so a limit inside a route comes too late.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException

MB = 1_000_000
GB = 1000 * MB
SLACK = MB  # the form's own fields and separators
FREE_RESERVE = 200 * MB  # disk space an upload leaves for everything else
CHECK_ROOM_EVERY = 64 * MB

DEFAULT_LIMIT = 100 * MB
# The first pattern that matches the path counts.
LIMITS = [
    (re.compile(p), limit)
    for p, limit in (
        (r"/api/mixtape/staging/upload", 30 * GB),  # more than the biggest disc (25 GB) holds
        (r"/api/mixtape/staging/album", 30 * GB),  # more than the biggest disc (25 GB) holds
        (r"/api/mixtape/staging/convert", 100 * GB),  # a film before it is made small enough for the disc
        (r"/api/presets/upload", 10 * MB),
        (r"/api/backup/restore", 50 * MB),
        (r"/api/projects/import", 1100 * MB),  # it may unpack to 1 GiB
        (r"/api/library/[^/]+/depth|/api/depth/estimate|/api/ai/generate-3d", 250 * MB),  # one picture
        (r"/api/library/(import|create-compound)|/api/preview/(mesh|zoetrope)|/api/generate/.*", 2 * GB),
    )
]


def limit_for(path: str) -> int:
    return next((limit for pattern, limit in LIMITS if pattern.fullmatch(path)), DEFAULT_LIMIT)


def _size(n: int) -> str:
    return f"{n / GB:g} GB" if n >= GB else f"{n / MB:g} MB"


class UploadLimitMiddleware:
    """Pure ASGI. Too much: 413. No room on the disk for it: 507. `data_dir` is where the routes keep what they get."""

    def __init__(self, app: Any, data_dir: Callable[[], Path]):
        self.app = app
        self.data_dir = data_dir

    def _ensure_room(self, coming: int) -> None:
        """Room for `coming` more bytes in the temporary folder and, as the route copies them, in the data folder."""
        tmp, data = Path(tempfile.gettempdir()), self.data_dir()
        try:
            same = tmp.stat().st_dev == data.stat().st_dev
            short = any(
                shutil.disk_usage(folder).free < need + FREE_RESERVE
                for folder, need in ((tmp, coming * (2 if same else 1)), (data, coming))
            )
        except OSError:
            return
        if short:
            raise HTTPException(status_code=507, detail="Not enough free disk space for this upload. Delete old outputs or assets first.")

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        limit = limit_for(path)
        headers = dict(scope.get("headers") or [])
        try:
            announced = int(headers.get(b"content-length", b"0"))
        except ValueError:
            announced = 0
        got = 0
        checked = max(announced, 0)  # bytes known to have room

        def refuse_too_big() -> None:
            raise HTTPException(status_code=413, detail=f"This upload is too big: at most {_size(limit)} are allowed here.")

        async def counted() -> dict[str, Any]:
            # The errors are raised here, where the route reads: FastAPI then answers with them.
            nonlocal got, checked
            if got == 0:
                if announced > limit + SLACK:
                    refuse_too_big()
                if announced > CHECK_ROOM_EVERY:
                    self._ensure_room(announced)
            message = await receive()
            if message["type"] == "http.request":
                got += len(message.get("body") or b"")
                if got > limit + SLACK:
                    refuse_too_big()
                if got > checked + CHECK_ROOM_EVERY:
                    self._ensure_room(CHECK_ROOM_EVERY)
                    checked = got
            return message

        await self.app(scope, counted, send)
