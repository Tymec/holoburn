"""An album uploaded as a folder: which of its files are the songs, in which order, and which picture is its cover.

The files are stored under names of our own; the paths they had in the folder only sort and name them.
"""

from __future__ import annotations

import io
import re
import subprocess
import threading
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, Optional, Sequence

from PIL import Image, ImageOps

AUDIO_EXTS = frozenset({".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".oga", ".opus", ".wma", ".aif", ".aiff", ".alac"})
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
COVER_NAMES = ("cover", "folder", "front", "albumart", "album")  # best first
MAX_TRACKS = 400
MAX_COVER_BYTES = 50 * 1024 * 1024
MAX_COVER_PIXELS = 20_000_000
MAX_JPEG_PIXELS = 60_000_000  # Pillow reads a big JPEG at a smaller scale, which takes far less memory
PROBE_TIMEOUT_S = 20

_decode_lock = threading.Lock()  # one cover at a time: a big one takes a few hundred MB


class AlbumError(Exception):
    """The files are not an album. The message is for the person using the app."""


class Track(NamedTuple):
    rel: PurePosixPath  # where it was in the folder
    path: Path  # where it is stored
    info: dict[str, Any]


def natural_key(name: str) -> list[tuple[int, int, str]]:
    """2 before 10, and capitals make no difference."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p.casefold()) for p in re.split(r"(\d+)", name) if p]


def _path_key(rel: PurePosixPath) -> tuple[Any, ...]:
    """Files of a folder before the ones in its subfolders."""
    return tuple(natural_key(p) for p in rel.parent.parts), natural_key(rel.name)


def clean_path(rel: str) -> PurePosixPath:
    """The path a browser gave, with only its real parts. It is never opened."""
    parts = [p for p in re.split(r"[/\\]", re.sub(r"[\x00-\x1f\x7f]", "", str(rel or ""))) if p.strip() and p not in (".", "..")]
    return PurePosixPath(*parts) if parts else PurePosixPath("file")


def pick(rels: Sequence[PurePosixPath]) -> tuple[list[int], list[int]]:
    """Indexes of (the songs in folder and file name order, the pictures with the best cover first). All else is left out."""
    # ".cache" and macOS's "._01.mp3" are hidden; "...And Justice for All" is an album
    seen = [i for i, r in enumerate(rels) if not any(p.startswith(".") and not p.startswith("..") for p in r.parts)]
    songs = sorted((i for i in seen if rels[i].suffix.lower() in AUDIO_EXTS), key=lambda i: _path_key(rels[i]))
    pictures = sorted((i for i in seen if rels[i].suffix.lower() in IMAGE_EXTS), key=lambda i: _path_key(rels[i]))

    def rank(i: int) -> int:
        stem = rels[i].stem.casefold()
        return COVER_NAMES.index(stem) if stem in COVER_NAMES else len(COVER_NAMES)

    pictures.sort(key=rank)
    if not songs:
        raise AlbumError("There is no music in this folder.")
    if len(songs) > MAX_TRACKS:
        raise AlbumError(f"This folder has {len(songs)} songs. An album can have {MAX_TRACKS} at most.")
    return songs, pictures


def folder_name(rels: Sequence[PurePosixPath]) -> str:
    """The deepest folder all songs are in, or "" if they came without one."""
    common = list(rels[0].parent.parts)
    for r in rels[1:]:
        parts = r.parent.parts
        n = next((i for i, (a, b) in enumerate(zip(common, parts)) if a != b), min(len(common), len(parts)))
        common = common[:n]
    return common[-1] if common else ""


def title_and_artist(tracks: Sequence[Track]) -> tuple[str, str]:
    """From the tags, if the songs agree; a folder of mixed songs is named after the folder."""
    def one(tag: str) -> str:
        found = {str((t.info.get("tags") or {}).get(tag) or "").strip() for t in tracks}
        return found.pop() if len(found) == 1 else ""

    return one("album") or folder_name([t.rel for t in tracks]) or "Music", one("artist")


def in_track_order(tracks: list[Track]) -> list[Track]:
    """Each folder (disc) by its track number tags, if every file has its own. Else the file names decide."""
    folders: dict[PurePosixPath, list[Track]] = {}
    for t in tracks:
        folders.setdefault(t.rel.parent, []).append(t)
    out: list[Track] = []
    for items in folders.values():
        numbers = [(t.info.get("tags") or {}).get("track") for t in items]
        if all(numbers) and len(set(numbers)) == len(numbers):
            items = [t for _, t in sorted(zip(numbers, items), key=lambda pair: pair[0])]
        out += items
    return out


def _embedded_cover(song: Track) -> Optional[bytes]:
    if not song.info.get("has_cover"):
        return None
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(song.path), "-map", f"0:{song.info['cover_index']}",
             "-frames:v", "1", "-c:v", "copy", "-f", "image2pipe", "pipe:1"],
            capture_output=True, timeout=PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout if res.returncode == 0 and res.stdout else None


def cover_jpeg(picture: Optional[Path], first: Track, max_side: int) -> Optional[bytes]:
    """The album's cover, made into a new JPEG (never the file as it is): the picture from the folder, else the one in
    the first song. None: there is no cover that can be read."""
    data: Optional[bytes] = None
    if picture and picture.stat().st_size <= MAX_COVER_BYTES:
        data = picture.read_bytes()
    for raw in (data, None):
        if raw is None:
            raw = _embedded_cover(first)
        if not raw:
            continue
        try:
            with _decode_lock, Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP", "BMP", "GIF")) as im:
                if im.width * im.height > (MAX_JPEG_PIXELS if im.format == "JPEG" else MAX_COVER_PIXELS):
                    continue
                im.draft("RGB", (max_side, max_side))
                im = ImageOps.exif_transpose(im)
                if im.mode in ("RGBA", "LA", "P"):
                    im = im.convert("RGBA")
                    flat = Image.new("RGB", im.size, "white")
                    flat.paste(im, mask=im.getchannel("A"))
                    im = flat
                im = im.convert("RGB")
                im.thumbnail((max_side, max_side))
                out = io.BytesIO()
                im.save(out, "JPEG", quality=92)
                return out.getvalue()
        except Exception:  # Pillow raises many kinds for a broken picture
            continue
    return None
