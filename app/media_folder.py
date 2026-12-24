"""The media folder: music that is already on the network (the files a Plex, Jellyfin or NAS share serves), mounted
into the container and only ever read. Lists folders, and finds an album: its tracks in order, and its cover.

Every path a caller gives is relative to the media folder. It is resolved first, so neither `..` nor a symlink leads out.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageOps

import mixtape_media

AUDIO_EXTS = frozenset({".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".oga", ".opus", ".wma", ".aif", ".aiff", ".alac"})
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
COVER_NAMES = ("cover", "folder", "front", "albumart", "album")  # best first
MAX_ENTRIES = 5000  # folders shown at one level
MAX_TRACKS = 400
MAX_COVER_BYTES = 50 * 1024 * 1024
MAX_COVER_PIXELS = 20_000_000
MAX_JPEG_PIXELS = 60_000_000  # Pillow reads a big JPEG at a smaller scale, which takes far less memory
PROBE_TIMEOUT_S = 20

# "CD1", "Disc 2", "disk-3", "CD 1 - The Beginning": the discs of one album
_DISC_DIR = re.compile(r"^(?:cd|disc|disk)[\s._-]*\d+", re.IGNORECASE)
_decode_lock = threading.Lock()  # one cover at a time: a big one takes a few hundred MB


class MediaFolderError(Exception):
    """The folder can't be used. The message is for the person using the app."""


class NotThere(MediaFolderError):
    """The path is not in the media folder."""


def natural_key(name: str) -> list[tuple[int, int, str]]:
    """2 before 10, and capitals make no difference."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p.casefold()) for p in re.split(r"(\d+)", name) if p]


def _hidden(name: str) -> bool:
    """".cache" is hidden; "...And Justice for All" is an album."""
    return name.startswith(".") and not name.startswith("..")


def _readable(name: str) -> bool:
    """False for a name that is not UTF-8 (from an old system): it can't be shown or sent to a browser."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _inside(path: Path, base: Path) -> Optional[Path]:
    """The real path, if it is inside the real `base`."""
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    return real if real == base or base in real.parents else None


def resolve(root: Path, rel: str) -> Path:
    """The real folder `rel` stands for."""
    try:
        base = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise MediaFolderError("The media folder is not there. Check that the share is mounted.") from exc
    parts = [p for p in str(rel or "").split("/") if p]
    if any(p in (".", "..") or _hidden(p) for p in parts):  # hidden folders, "." and ".."
        raise NotThere("This folder is not in the media folder.")
    real = _inside(base.joinpath(*parts), base)
    if real is None or not real.is_dir():
        raise NotThere("This folder is not in the media folder.")
    return real


def _scan(folder: Path, base: Path) -> tuple[list[str], list[Path]]:
    """Names of the subfolders, and the files, that stay inside the media folder. Hidden ones are left out."""
    dirs: list[str] = []
    files: list[Path] = []
    try:
        with os.scandir(folder) as it:
            for e in it:
                if _hidden(e.name):
                    continue
                try:
                    if e.is_symlink() and _inside(Path(e.path), base) is None:
                        continue
                    if e.is_dir():
                        dirs.append(e.name)
                    elif e.is_file():
                        files.append(Path(e.path))
                except OSError:
                    continue
    except OSError as exc:
        raise MediaFolderError("This folder can't be read. Check the rights of the share.") from exc
    dirs.sort(key=natural_key)
    files.sort(key=lambda p: natural_key(p.name))
    return dirs, files


def _album_files(folder: Path, base: Path, scanned: Optional[tuple[list[str], list[Path]]] = None) -> tuple[list[Path], list[Path]]:
    """(audio files in order, pictures) of the album in `folder`, with its CD1, CD2... subfolders."""
    dirs, files = scanned or _scan(folder, base)
    audio = [p for p in files if p.suffix.lower() in AUDIO_EXTS]
    images = [p for p in files if p.suffix.lower() in IMAGE_EXTS]
    for name in dirs:
        if _DISC_DIR.match(name):
            sub = _scan(folder / name, base)[1]
            audio += [p for p in sub if p.suffix.lower() in AUDIO_EXTS]
            images += [p for p in sub if p.suffix.lower() in IMAGE_EXTS]
    return audio, images


def _cover_file(images: list[Path]) -> Optional[Path]:
    """cover.jpg, folder.jpg, front.jpg... or the only picture there is."""
    for want in COVER_NAMES:
        for p in images:
            if p.stem.casefold() == want:
                return p
    return images[0] if len(images) == 1 else None


def _probe_first(audio: list[Path]) -> dict[str, Any]:
    if not audio:
        return {}
    try:
        return mixtape_media.probe(audio[0], timeout=PROBE_TIMEOUT_S)
    except mixtape_media.MediaError:
        return {}


def browse(root: Path, rel: str) -> dict[str, Any]:
    """What is in a folder: its subfolders and, if there is music in it, the album. Only the first track is opened."""
    folder = resolve(root, rel)
    base = root.resolve()
    if not _readable(str(rel)):
        raise NotThere("This folder is not in the media folder.")
    parts = [p for p in str(rel or "").split("/") if p]
    dirs, files = _scan(folder, base)
    audio, images = _album_files(folder, base, (dirs, files))
    album = None
    if audio:
        info = _probe_first(audio)
        tags = info.get("tags") or {}
        size = 0
        for p in audio:
            try:
                size += p.stat().st_size
            except OSError:
                pass
        album = {
            "title": tags.get("album") or (parts[-1] if parts else "Music"),
            "artist": tags.get("artist") or "",
            "tracks": [p.name.encode("utf-8", "replace").decode() for p in audio[:MAX_TRACKS]],
            "track_count": len(audio),
            "size_bytes": size,
            "has_cover": _cover_file(images) is not None or bool(info.get("has_cover")),
        }
    dirs = [d for d in dirs if _readable(d)]
    return {
        "path": "/".join(parts),
        "parent": "/".join(parts[:-1]) if parts else None,
        "folders": dirs[:MAX_ENTRIES],
        "folder_count": len(dirs),
        "album": album,
    }


def album_tracks(root: Path, rel: str) -> list[Path]:
    """The album's audio files, in disc and file name order."""
    audio, _ = _album_files(resolve(root, rel), root.resolve())
    if not audio:
        raise MediaFolderError("There is no music in this folder.")
    if len(audio) > MAX_TRACKS:
        raise MediaFolderError(f"This folder has {len(audio)} tracks. An album can have {MAX_TRACKS} at most.")
    bad = next((p for p in audio if not _readable(str(p))), None)
    if bad:
        shown = bad.name.encode("utf-8", "replace").decode()
        raise MediaFolderError(f"The name of '{shown}' or its folder has characters that can't be read. Rename it, then try again.")
    return audio


def in_track_order(tracks: list[tuple[Path, dict[str, Any]]]) -> list[tuple[Path, dict[str, Any]]]:
    """Each folder (disc) by its track number tags, if every file has its own. Else the file names decide."""
    out: list[tuple[Path, dict[str, Any]]] = []
    folders: dict[Path, list[tuple[Path, dict[str, Any]]]] = {}
    for item in tracks:
        folders.setdefault(item[0].parent, []).append(item)
    for items in folders.values():
        numbers = [(info.get("tags") or {}).get("track") for _, info in items]
        if all(numbers) and len(set(numbers)) == len(numbers):
            items = [item for _, item in sorted(zip(numbers, items), key=lambda pair: pair[0])]
        out += items
    return out


def _embedded_cover(audio: Path) -> Optional[bytes]:
    info = _probe_first([audio])
    if not info.get("has_cover"):
        return None
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(audio), "-map", f"0:{info['cover_index']}",
             "-frames:v", "1", "-c:v", "copy", "-f", "image2pipe", "pipe:1"],
            capture_output=True, timeout=PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout if res.returncode == 0 and res.stdout else None


def cover_jpeg(root: Path, rel: str, max_side: int) -> Optional[bytes]:
    """The album's cover, made into a new JPEG (never the file as it is): a picture in the folder, else the one in
    the first track. None: there is no cover that can be read."""
    audio, images = _album_files(resolve(root, rel), root.resolve())
    found = _cover_file(images)
    data: Optional[bytes] = None
    try:
        if found and found.stat().st_size <= MAX_COVER_BYTES:
            data = found.read_bytes()
    except OSError:
        pass
    for raw in (data, None):
        if raw is None:
            raw = _embedded_cover(audio[0]) if audio else None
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
