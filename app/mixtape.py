"""Mixtape Mode — Hybrid Playable ISO-9660 + Joliet Filesystem + Hologram Disc Builder.

Surgically splices a standards-compliant ECMA-119 (ISO-9660) + Joliet (UCS-2 Level 3)
filesystem into a DVD-R hologram ISO without disturbing the hologram grating sectors:

  * Outer Ring mode (default):
      LBA 0..M              System Area + PVD + Joliet SVD + Path Tables + Directories (<0.002 mm at hub)
      LBA M+1..D-1          Hologram grating sectors (100% bit-for-bit untouched)
      LBA D..N-1            Contiguous Mixtape file data extents (slim ring at outer rim)

  * Inner Ring mode:
      LBA 0..M              System Area + PVD + Joliet SVD + Path Tables + Directories
      LBA M+1..E            Contiguous Mixtape file data extents (inner ring from 24 mm)
      LBA E+1..N-1          Hologram grating sectors (100% bit-for-bit untouched)

  * Middle Ring mode:
      LBA 0..M              System Area + PVD + Joliet SVD + Path Tables + Directories
      LBA S..E              Contiguous Mixtape file data extents, from a chosen start radius outwards
      the rest              Hologram grating sectors on both sides (100% bit-for-bit untouched)

  * Hidden files (an option for DVD and Blu-ray, any ring): the ring becomes a wider area of many thin rings, one per
    file, with the picture untouched between them (spread_spans).

Because DVD-R drives add hardware LFSR scrambling and RS-PC ECC per 2048-byte logical
sector, both the spliced ISO-9660+Joliet files and the hologram diffraction sectors burn
cleanly together and mount natively on Windows, macOS, Linux, and media players.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import time
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

try:
    from disc_id import DISC_ID_SECTORS, stamp_iso, tail_state
except ImportError:  # run as a package
    from app.disc_id import DISC_ID_SECTORS, stamp_iso, tail_state

SECTOR_SIZE = 2048
MAX_SINGLE_EXTENT_BYTES = 0xFFFFF800  # 4 GiB - 2048 bytes (exact sector multiple)

# Canonical Mixtape folders (matching backlog spec)
MIXTAPE_FOLDERS: tuple[str, ...] = ("Audio", "Video", "Images", "3D", "Extras")

_EXT_TO_FOLDER: dict[str, str] = {
    # Audio
    ".mp3": "Audio",
    ".flac": "Audio",
    ".wav": "Audio",
    ".ogg": "Audio",
    ".opus": "Audio",
    ".m4a": "Audio",
    ".aac": "Audio",
    ".aiff": "Audio",
    ".aif": "Audio",
    ".wma": "Audio",
    ".alac": "Audio",
    ".mid": "Audio",
    ".midi": "Audio",
    # Video
    ".mp4": "Video",
    ".mkv": "Video",
    ".mov": "Video",
    ".webm": "Video",
    ".avi": "Video",
    ".m4v": "Video",
    ".mpg": "Video",
    ".mpeg": "Video",
    ".wmv": "Video",
    # Images
    ".png": "Images",
    ".jpg": "Images",
    ".jpeg": "Images",
    ".webp": "Images",
    ".gif": "Images",
    ".bmp": "Images",
    ".tif": "Images",
    ".tiff": "Images",
    ".svg": "Images",
    ".avif": "Images",
    ".heic": "Images",
    # 3D
    ".glb": "3D",
    ".gltf": "3D",
    ".obj": "3D",
    ".stl": "3D",
    ".ply": "3D",
    ".fbx": "3D",
    ".3mf": "3D",
    ".off": "3D",
    ".usdz": "3D",
    ".dae": "3D",
    ".blend": "3D",
    ".mtl": "3D",
    ".splat": "3D",
}

# A file with a `path` keeps its own folder tree (a game or program folder). ISO 9660 stops at 8 levels; deeper trees
# are written anyway (as mkisofs -D / xorriso do): Linux, Windows and 7-Zip read them, and use the Joliet names.
MAX_TREE_LEVELS = 32
MAX_TREE_PATH_BYTES = 255  # folder path + "/" + file name, UTF-8
JOLIET_DIR_CHARS = 64
JOLIET_FILE_CHARS = 62  # ";1" follows
MAX_DIRECTORIES = 65535  # a path table holds a 16-bit parent number
RESERVED_ROOT_DIRS = ("video_ts", "audio_ts")  # the DVD-Video set (dvd_video.py)
_JOLIET_BAD = '/\\:*?"<>|'

# DVD-R fallback geometry for a preset the loaders do not know (see _loaded_geometry)
BUILTIN_DISC_GEOMETRY: dict[str, dict[str, Any]] = {
    "dvd-5-120mm": {
        "r_inner_mm": 24.0,
        "r_outer_mm": 58.0,
        "total_sectors": 2_295_104,
        "diam_mm": 120.0,
        "media_type": "dvd",
    },
    "dvd-5-80mm": {
        "r_inner_mm": 24.0,
        "r_outer_mm": 38.0,
        "total_sectors": 714_544,
        "diam_mm": 80.0,
        "media_type": "dvd",
    },
}


def categorize_filename(filename: str) -> str:
    """Return canonical Mixtape folder for a filename based on its extension."""
    ext = Path(filename).suffix.lower()
    return _EXT_TO_FOLDER.get(ext, "Extras")


def normalize_folder(folder: Optional[str], fallback_filename: str = "") -> str:
    """Normalize a folder name into one of MIXTAPE_FOLDERS."""
    if folder:
        raw = folder.strip().strip("/").lower()
        for canon in MIXTAPE_FOLDERS:
            if canon.lower() == raw:
                return canon
    if fallback_filename:
        return categorize_filename(fallback_filename)
    return "Extras"


def clean_tree_path(path: Any, filename: str = "") -> str:
    """The folder path of a file from the disc root ("MyGame/data/maps"), "" for none. Backslashes become "/" and empty
    and "." parts are dropped. Names are never changed: what the disc cannot hold raises ValueError. With `filename`,
    the whole path of the file is held to MAX_TREE_PATH_BYTES."""
    if path is None:
        return ""
    if not isinstance(path, str):
        raise ValueError("A folder path must be text.")
    if not path.strip():
        return ""
    shown = repr(path[:80])
    text = path.replace("\\", "/")
    if any(unicodedata.category(ch) in ("Cc", "Cs") for ch in text):
        raise ValueError(f"The path {shown} has a control character.")
    if text.startswith("/"):
        raise ValueError(f"The path {shown} must be relative to the disc root, without a leading slash.")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    for part in parts:
        if part == "..":
            raise ValueError(f"The path {shown} must not contain '..'.")
        if not part.strip() or any(ch in _JOLIET_BAD or ord(ch) > 0xFFFF for ch in part):
            raise ValueError(f"The path {shown} has a folder name a disc cannot hold: {part[:80]!r}.")
        if len(part) > JOLIET_DIR_CHARS:
            raise ValueError(f"The path {shown} has a folder name longer than {JOLIET_DIR_CHARS} characters.")
    if len(parts) > MAX_TREE_LEVELS:
        raise ValueError(f"The path {shown} is more than {MAX_TREE_LEVELS} folders deep.")
    if parts and parts[0].lower() in RESERVED_ROOT_DIRS:
        raise ValueError(f"'{parts[0]}' is kept for DVD video and cannot be used as a folder.")
    clean = "/".join(parts)
    if clean and len(f"{clean}/{filename}".encode("utf-8", "replace")) > MAX_TREE_PATH_BYTES:
        raise ValueError(f"The path {shown} is longer than {MAX_TREE_PATH_BYTES} bytes with the file name.")
    return clean


def sanitize_volume_label(label: str, default: str = "HOLOBURN_MIXTAPE") -> str:
    """Sanitize a disc volume label for display & Joliet (max 16 UCS-2 chars / 32 ASCII)."""
    cleaned = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", " ", (label or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return (cleaned or default)[:32]


_LABEL_ID_RE = re.compile(r"\s*HB-[A-Z2-7]{8}$")


def volume_label_with_id(label: str, iso_id: Optional[str]) -> str:
    """The volume label with the disc ID at its end ("MY DISC HB-ABCDEFGH"). Any ID already there is replaced,
    and the name is cut so the whole label still fits the 32 characters of the ISO-9660 label, where the hyphen
    becomes an underscore, as ECMA-119 allows no hyphen. The Joliet label (the one Windows and macOS show) holds
    only the first 16 characters: the name comes first and is kept, so the ID is cut off there, in part or in full.
    Without an ID the label is only sanitized."""
    base = sanitize_volume_label(_LABEL_ID_RE.sub("", label or ""))
    if not iso_id:
        return base
    suffix = f"HB-{iso_id}"
    return f"{base[: 32 - len(suffix) - 1].rstrip()} {suffix}"


def _sanitize_iso_volume_id(label: str) -> bytes:
    """ECMA-119 d-characters uppercase volume identifier (32 bytes, space padded)."""
    s = unicodedata.normalize("NFKD", label or "HOLOBURN_MIXTAPE").encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^A-Z0-9_]+", "_", s.upper()).strip("_") or "HOLOBURN_MIXTAPE"
    return s[:32].ljust(32, " ").encode("ascii")


def _encode_joliet_str(text: str, byte_len: int) -> bytes:
    """Encode string as UTF-16BE padded with UCS-2 spaces (0x0020) to byte_len."""
    max_chars = byte_len // 2
    clipped = (text or "")[:max_chars]
    raw = clipped.encode("utf-16-be")
    pad_chars = max_chars - (len(raw) // 2)
    out = raw + (b"\x00\x20" * pad_chars)
    if len(out) < byte_len:
        out += b"\x00" * (byte_len - len(out))
    return out[:byte_len]


def _sanitize_joliet_name(
    name: str, is_dir: bool = False, used: Optional[set[str]] = None, memo: Optional[dict[str, int]] = None
) -> str:
    """Sanitize a filename for Joliet UCS-2 Level 3 (max 64 UCS-2 code units including ';1')."""
    clean = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", "_", (name or "file").strip())
    clean = clean.strip(". ") or ("DIR" if is_dir else "file")
    # Limit to BMP characters for strict UCS-2 compatibility
    clean = "".join(ch if ord(ch) <= 0xFFFF else "_" for ch in clean)
    max_len = 64 if is_dir else 62  # reserve 2 chars for ';1' on files
    if len(clean) > max_len:
        if not is_dir and "." in clean:
            stem, ext = clean.rsplit(".", 1)
            ext = "." + ext[:12]
            clean = stem[: max(1, max_len - len(ext))] + ext
        else:
            clean = clean[:max_len]
    if used is not None:
        base = clean
        key = clean.lower()
        idx = memo.get(base, 2) if memo is not None else 2  # the suffixes below it are taken
        while key in used:
            suffix = f"_{idx}"
            if not is_dir and "." in base:
                stem, ext = base.rsplit(".", 1)
                ext = "." + ext[:12]
                cand = stem[: max(1, max_len - len(ext) - len(suffix))] + suffix + ext
            else:
                cand = base[: max(1, max_len - len(suffix))] + suffix
            clean = cand
            key = clean.lower()
            idx += 1
        used.add(key)
        if memo is not None:
            memo[base] = idx
    return clean


def _tree_file_name(name: str, used: set[str], memo: dict[str, int], limit: int = JOLIET_FILE_CHARS) -> str:
    """The Joliet name of a file in a folder tree: its own name (leading dots and spaces kept), changed only where the
    disc cannot hold it, is too long, or is taken in its folder (ignoring case)."""
    clean = "".join(
        "_" if ch in _JOLIET_BAD or ord(ch) > 0xFFFF or unicodedata.category(ch) in ("Cc", "Cs") else ch for ch in name
    )
    if clean in ("", ".", ".."):
        clean = "file"

    def fit(suffix: str) -> str:
        stem, dot, ext = clean.rpartition(".")
        if not (dot and stem):
            return clean[: limit - len(suffix)] + suffix
        ext = "." + ext[:12]
        return stem[: max(1, limit - len(ext) - len(suffix))] + suffix + ext

    out = clean if len(clean) <= limit else fit("")
    base, idx = out, memo.get(clean, 2)
    while out.lower() in used:
        out = fit(f"_{idx}")
        idx += 1
    if out != base:
        memo[clean] = idx
    used.add(out.lower())
    return out


# A CD's file system is written by the disc engine (HoloStudio3D), which cuts Joliet names shorter and renames ";".
CD_DIR_CHARS = 60
CD_FILE_CHARS = 58


def cd_tree_names(files: list[dict[str, Any]], used: dict[str, set[str]]) -> tuple[list[Optional[tuple[str, str]]], list[dict[str, str]]]:
    """Where each file with a "path" goes in a CD's data folder: (folder from the root, name) per file (None for a file
    without a path), and the names that had to change. `used` gets the lower case names taken in each folder ("" is the
    root), which must include the root folders of the files without a path before their files are placed."""

    def clean(name: str) -> str:
        return unicodedata.normalize("NFC", name).replace(";", "_")

    known: dict[tuple[str, str], str] = {("", str(f["folder"]).lower()): str(f["folder"]) for f in files if not f.get("path")}
    used.setdefault("", set()).update(name for _, name in known)
    memo: dict[str, dict[str, int]] = {}
    renamed: list[dict[str, str]] = []
    reported: set[str] = set()
    folders: dict[str, str] = {}
    for f in files:
        path = str(f.get("path") or "")
        if not path or path in folders:
            continue
        at, parts = "", path.split("/")
        for depth, part in enumerate(parts, 1):
            key = (at, part.lower())
            if key not in known:
                known[key] = _tree_file_name(clean(part), used.setdefault(at, set()), memo.setdefault(at, {}), CD_DIR_CHARS)
            disc = f"{at}/{known[key]}" if at else known[key]
            given = "/".join(parts[:depth])
            if known[key] != part and given not in reported:
                reported.add(given)
                renamed.append({"from": given, "to": disc})
            at = disc
        folders[path] = at

    def place(f: dict[str, Any]) -> tuple[str, str]:
        at, name = folders[str(f["path"])], str(f.get("name") or "file")
        out = _tree_file_name(clean(name), used.setdefault(at, set()), memo.setdefault(at, {}), CD_FILE_CHARS)
        if out != name:
            renamed.append({"from": f"{f['path']}/{name}", "to": f"{at}/{out}"})
        return at, out

    return [place(f) if f.get("path") else None for f in files], renamed


def _sanitize_iso9660_name(
    name: str, is_dir: bool = False, used: Optional[set[str]] = None, memo: Optional[dict[str, int]] = None
) -> str:
    """Sanitize a filename for ISO-9660 Level 2 (uppercase d-chars A-Z0-9_, max 31 chars)."""
    ascii_name = unicodedata.normalize("NFKD", name or "FILE").encode("ascii", "ignore").decode("ascii").upper()
    if is_dir:
        base = re.sub(r"[^A-Z0-9_]+", "_", ascii_name).strip("_") or "DIR"
        cand = base[:31]
    else:
        if "." in ascii_name:
            stem_raw, ext_raw = ascii_name.rsplit(".", 1)
            stem = re.sub(r"[^A-Z0-9_]+", "_", stem_raw).strip("_") or "FILE"
            ext = re.sub(r"[^A-Z0-9_]+", "", ext_raw)[:8]
            max_stem = 28 - (len(ext) + 1 if ext else 0)  # leave room for ';1' within 31
            cand = f"{stem[:max(1, max_stem)]}.{ext}" if ext else stem[:28]
        else:
            stem = re.sub(r"[^A-Z0-9_]+", "_", ascii_name).strip("_") or "FILE"
            cand = stem[:28]
    if used is not None:
        orig = cand
        idx = memo.get(orig, 2) if memo is not None else 2
        while cand in used:
            suffix = f"_{idx}"
            if not is_dir and "." in orig:
                stem, ext = orig.rsplit(".", 1)
                max_stem = 28 - len(ext) - 1 - len(suffix)
                cand = f"{stem[:max(1, max_stem)]}{suffix}.{ext}"
            else:
                max_len = 31 if is_dir else 28
                cand = f"{orig[:max(1, max_len - len(suffix))]}{suffix}"
            idx += 1
        used.add(cand)
        if memo is not None:
            memo[orig] = idx
    return cand


def _cd_preset_geometry(pid: str, presets_dir: Optional[Path]) -> Optional[dict[str, Any]]:
    """The radial geometry of a CD preset (built-in, `file:` or a CD file), or None when `pid` is not a CD preset."""
    try:
        from media_kinds import cd_entry_geometry, cd_preset_entry
    except ImportError:
        from app.media_kinds import cd_entry_geometry, cd_preset_entry
    entry = cd_preset_entry(pid, presets_dir)
    if entry is None:
        return None
    g = cd_entry_geometry(entry)
    if not g["sectors"] or not 0 < g["r0"] < g["r1"]:
        return None
    return {"r_inner_mm": g["r0"], "r_outer_mm": g["r1"], "total_sectors": int(g["sectors"]), "diam_mm": 120.0}


def _loaded_geometry(pid: str, presets_dir: Optional[Path]) -> Optional[dict[str, Any]]:
    """The geometry the builders use for a Blu-ray or DVD preset (`file:` ids and measured exports too), or None."""
    try:
        from bluray import is_bdr_preset, load_bdr_preset_geometry
        from dvd_geometry import dvd_geometry
    except ImportError:
        from app.bluray import is_bdr_preset, load_bdr_preset_geometry
        from app.dvd_geometry import dvd_geometry
    if is_bdr_preset(pid, presets_dir):
        try:
            g = load_bdr_preset_geometry(pid, presets_dir)
        except ValueError:
            return None
        ri, ro, sectors, media = g["r_inner_mm"], g["r_outer_mm"], g["total_sectors"], "bdr"
    else:
        try:
            g = dvd_geometry(pid, presets_dir)
        except ValueError:
            return None
        ri, ro, sectors, media = g["innerRadiusMm"], g["outerRadiusMm"], g["totalSectors"], "dvd"
    return {
        "r_inner_mm": float(ri), "r_outer_mm": float(ro), "total_sectors": int(sectors),
        "diam_mm": 80.0 if ro <= 42.0 else 120.0, "media_type": media,
    }


def disc_geometry_for_preset(
    preset: str = "dvd-5-120mm",
    presets_dir: Optional[Path] = None,
    iso_total_sectors: Optional[int] = None,
) -> dict[str, Any]:
    """Return physical radial geometry (r_inner_mm, r_outer_mm, total_sectors, diam_mm) for a preset."""
    pid = (preset or "dvd-5-120mm").strip()
    cd_geo = _cd_preset_geometry(pid, presets_dir)
    if cd_geo is not None:  # a CD preset: its own radii and sector count (docs/specs/cd-support.md 2.4)
        geo = cd_geo
        if iso_total_sectors is not None and iso_total_sectors > 0:
            geo["total_sectors"] = int(iso_total_sectors)
        geo["preset"] = pid
        geo["total_bytes"] = int(geo["total_sectors"]) * SECTOR_SIZE
        return geo
    geo = dict(BUILTIN_DISC_GEOMETRY["dvd-5-80mm" if "80mm" in pid.lower() else "dvd-5-120mm"])
    loaded = _loaded_geometry(pid, presets_dir)
    if loaded is not None:
        geo = loaded
    elif presets_dir is not None:  # a file with radii only, which the DVD loader refuses
        pf = presets_dir / f"{pid}.json"
        if pf.exists():
            try:
                doc = json.loads(pf.read_text(encoding="utf-8"))
                ri = doc.get("innerRadiusMm") or doc.get("r0_mm") or doc.get("startRadiusMm")
                ro = doc.get("outerRadiusMm") or doc.get("rMax_mm") or doc.get("endRadiusMm")
                sec = doc.get("totalSectors") or doc.get("sectors")
                if ri is not None:
                    geo["r_inner_mm"] = float(ri)
                if ro is not None:
                    geo["r_outer_mm"] = float(ro)
                if sec is not None and int(sec) > 0:
                    geo["total_sectors"] = int(sec)
                geo["diam_mm"] = 80.0 if geo["r_outer_mm"] <= 42.0 else 120.0
            except Exception:
                pass
    if iso_total_sectors is not None and iso_total_sectors > 0:
        geo["total_sectors"] = int(iso_total_sectors)
    geo["preset"] = pid
    geo["total_bytes"] = int(geo["total_sectors"]) * SECTOR_SIZE
    return geo


def _bd_full_image_sectors(preset: str, presets_dir: Optional[Path]) -> int:
    """The sectors of a full Blu-ray image for this preset (one layer). A compact image holds only the picture, so its
    sectors do not lie at the radii of the disc."""
    try:
        from bluray import CLUSTERS_PER_LAYER, SECTORS_PER_CLUSTER
    except ImportError:
        from app.bluray import CLUSTERS_PER_LAYER, SECTORS_PER_CLUSTER
    return min(disc_geometry_for_preset(preset, presets_dir)["total_sectors"], CLUSTERS_PER_LAYER * SECTORS_PER_CLUSTER)


def lba_to_radius_mm(lba: float, r_inner_mm: float, r_outer_mm: float, total_sectors: int) -> float:
    """CLV area-proportional mapping from DVD-R LBA sector index to physical disc radius (mm)."""
    if total_sectors <= 0:
        return r_inner_mm
    frac = max(0.0, min(1.0, float(lba) / float(total_sectors)))
    r2 = (r_inner_mm * r_inner_mm) + frac * ((r_outer_mm * r_outer_mm) - (r_inner_mm * r_inner_mm))
    return math.sqrt(max(0.0, r2))


def radius_mm_to_lba(r_mm: float, r_inner_mm: float, r_outer_mm: float, total_sectors: int) -> int:
    """Inverse CLV mapping from physical disc radius (mm) to LBA sector index."""
    denom = (r_outer_mm * r_outer_mm) - (r_inner_mm * r_inner_mm)
    if denom <= 0 or total_sectors <= 0:
        return 0
    r_clamped = max(r_inner_mm, min(r_outer_mm, float(r_mm)))
    frac = ((r_clamped * r_clamped) - (r_inner_mm * r_inner_mm)) / denom
    return max(0, min(total_sectors, int(round(frac * total_sectors))))


@dataclass
class MixtapeInputFile:
    """A single file to be placed into the Mixtape ISO-9660 + Joliet filesystem."""

    folder: str  # One of MIXTAPE_FOLDERS
    name: str  # Original UTF-8 display filename (e.g. "01 - Track One.mp3")
    source_path: Optional[Path] = None  # Disk path (mutually exclusive with inline_bytes)
    inline_bytes: Optional[bytes] = None  # In-memory bytes (e.g. generated HOLOGRAM-GUIDE.txt)
    size_bytes: int = 0
    file_id: str = ""
    generated: bool = False  # HoloBurn's own guide / playlist: not counted against the ring limits
    fixed_lba: Optional[int] = None  # placed by the caller (VIDEO_TS, see dvd_video.py): not ring placed, folder as is
    path: str = ""  # its own folder path from the disc root (clean_tree_path); "" = in `folder`
    open_data: Optional[Callable[[], Any]] = None  # opens a stream with the bytes, instead of source_path (needs size_bytes)
    fixed_extents: Optional[list[tuple[int, int]]] = None  # like fixed_lba, in pieces: (LBA, bytes), whole sectors but the last

    def __post_init__(self) -> None:
        if self.fixed_extents:
            self.fixed_lba = self.fixed_extents[0][0]

    def resolved_size(self) -> int:
        if self.inline_bytes is not None:
            return len(self.inline_bytes)
        if self.source_path is not None and self.source_path.exists():
            return self.source_path.stat().st_size
        return max(0, int(self.size_bytes))


def _sectors_for_bytes(nbytes: int) -> int:
    return (max(0, int(nbytes)) + SECTOR_SIZE - 1) // SECTOR_SIZE if nbytes > 0 else 0


def carries_disc_id(total_sectors: int) -> bool:
    """DVD-sized images carry the disc ID. A BD-R image does not: its bytes are shuffled by the Blu-ray error
    correction, so the last sectors of the file are not the outer rim of the disc."""
    return 64 + DISC_ID_SECTORS <= total_sectors < 6_000_000


def estimate_metadata_sectors(file_count: int, folder_count: int) -> int:
    """Conservative upper bound for ISO-9660 + Joliet metadata sectors (System + VDs + Path Tables + Dirs)."""
    # 16 system + 3 VDs + 4 path tables (2 ISO + 2 Joliet) = 23 base
    # Each directory takes at least 1 sector in ISO and 1 in Joliet (~20 files/sector in Joliet)
    dirs = max(1, folder_count) + 1
    dir_sectors = dirs * 2 + max(0, file_count // 12) * 2
    return 24 + dir_sectors


# Playing time that a given number of bytes holds, for the readout in the Mixtape panel.
# Audio is MP3 (kbps), video is H.264 plus AAC (Mbps, with 128 kbps audio in it).
AUDIO_KBPS = (128, 320)
VIDEO_MBPS = (2, 4)


def playtime_estimates(nbytes: int) -> dict[str, float]:
    """Hours of MP3 at 128 / 320 kbps and of video at 2 / 4 Mbps that fit in nbytes."""
    n = max(0, int(nbytes))
    out: dict[str, float] = {}
    for kbps in AUDIO_KBPS:
        out[f"mp3_{kbps}_hours"] = round(n * 8 / (kbps * 1000) / 3600, 2)
    for mbps in VIDEO_MBPS:
        out[f"video_{mbps}mbps_hours"] = round(n * 8 / (mbps * 1_000_000) / 3600, 2)
    return out


def capacity_by_reach(
    preset: str = "dvd-5-120mm",
    reaches_mm: tuple[float, ...] = (50.0, 52.0, 54.0, 55.0, 56.0, 57.0),
    presets_dir: Optional[Path] = None,
    iso_total_sectors: Optional[int] = None,
    share: Optional[float] = None,
) -> list[dict[str, Any]]:
    """How much data fits outside a hologram that reaches out to each radius, with the playtime of it. `share`: of hidden
    files (spread_spans), which take only that part of the ring and less in its soft edge.

    The ring is area-proportional: sectors outside radius r are total * (R_out^2 - r^2) / (R_out^2 - R_in^2),
    minus the metadata, the 16 spare sectors and the Disc ID.
    """
    geo = disc_geometry_for_preset(preset, presets_dir=presets_dir, iso_total_sectors=iso_total_sectors)
    r_in = float(geo["r_inner_mm"])
    r_out = float(geo["r_outer_mm"])
    total = int(geo["total_sectors"])
    id_sectors = DISC_ID_SECTORS if carries_disc_id(total) else 0
    rows: list[dict[str, Any]] = []
    for r in reaches_mm:
        if not (r_in < r < r_out):
            continue
        near = r
        if share is not None:  # the soft edge costs about half of its width, and starts at SOFT_EDGE_FROM_MM
            near = max(r, min(r + SOFT_EDGE_MM / 2, r_out - SOFT_EDGE_FROM_MM))
        ring = int(total * (r_out**2 - near**2) / (r_out**2 - r_in**2) * (1 if share is None else share))
        sectors = max(0, ring - id_sectors - estimate_metadata_sectors(5, 2) - 16)
        nbytes = sectors * SECTOR_SIZE
        rows.append({"reach_mm": r, "data_bytes": nbytes, **playtime_estimates(nbytes)})
    return rows


# ── Which ring a file goes to (one rule for the shown layout and the written disc) ────────────────────────────

MIXTAPE_ZONES = ("outer", "inner", "both", "middle")
RING_NAMES = {"outer": "outer rim", "inner": "inner hub ring", "middle": "middle ring"}
BD_CLUSTER_SECTORS = 32  # a Blu-ray shuffles bytes inside 64 KiB clusters: a ring starts and ends on one
CD_BOTH_RINGS = "A CD holds the files in one ring only. Pick Outer Rim or Inner Hub Ring."
CD_MIDDLE_RING = "A CD cannot hold the files in a middle ring. Pick Outer Rim or Inner Hub Ring."
DVD_PLAYER_MIDDLE_RING = "A disc that also plays in a DVD player cannot use a middle ring. Pick another data ring."
BD_SMALL_MIDDLE_RING = (
    "This Blu-ray image is smaller than a full disc, so a middle ring would land at the wrong radius. "
    "Build the disc again with Disc Layout set to Full 25 GB Disc."
)


def normalize_zone(zone: Any) -> str:
    z = str(zone or "").strip().lower()
    return z if z in MIXTAPE_ZONES else "outer"


def normalize_max_mb(value: Any) -> float:
    """A ring's size limit in MB (1 MB = 1,000,000 bytes); 0 = no limit."""
    try:
        mb = float(value)
    except (TypeError, ValueError):
        return 0.0
    return mb if 0 < mb < 1e9 else 0.0


def normalize_middle_mm(value: Any) -> Optional[float]:
    """The start radius asked for a middle ring; None (nothing asked, or not a number) centres the ring."""
    try:
        mm = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(mm) else mm


def _mb(nbytes: float) -> str:
    return f"{math.ceil(max(0.0, nbytes) / 100_000) / 10:,.1f} MB"  # rounded up: never "0.0 MB over"


def place_mixtape_files(
    files: list[tuple[str, str, int]], zone: str, outer_max_mb: float = 0.0, inner_max_mb: float = 0.0
) -> tuple[list[str], Optional[str]]:
    """The ring ("outer" / "inner") of each (folder, name, bytes) file, and why the ring limits refuse them (None when
    they do not). A file is never split and never left out: a refusal still names a ring for every file. The middle ring
    has no limit.

    With "both" the outer ring fills first, in list order, up to its limit, or with no limit up to half of the bytes;
    the rest goes to the inner ring. If that breaks a limit, the files are tried largest first before refusing.
    HoloBurn's own guide and playlist are not passed in: they are a few KB on top of the limits."""
    zone = normalize_zone(zone)
    cap = {r: normalize_max_mb(mb) * 1_000_000 or math.inf for r, mb in (("outer", outer_max_mb), ("inner", inner_max_mb))}
    sizes = [max(0, int(f[2])) for f in files]
    total = sum(sizes)
    if zone != "both":
        problem = None
        if total > cap.get(zone, math.inf):
            problem = (
                f"The files are {_mb(total)} and the {RING_NAMES[zone]} limit is {cap[zone] / 1e6:g} MB: {_mb(total - cap[zone])} over. "
                "Raise the limit (0 = no limit), pick Both Rings, or remove files."
            )
        return [zone] * len(files), problem

    target = cap["outer"] if cap["outer"] < math.inf else total / 2
    rings: list[str] = []
    used = {"outer": 0, "inner": 0}
    for n in sizes:
        r = "outer" if used["outer"] + n <= target else "inner"
        used[r] += n
        rings.append(r)
    if total and not used["outer"] and cap["outer"] == math.inf:  # one file over half: it takes the narrower outer ring
        i = sizes.index(max(sizes))
        rings[i] = "outer"
        used = {"outer": sizes[i], "inner": total - sizes[i]}
    if used["inner"] <= cap["inner"]:
        return rings, None

    used = {"outer": 0, "inner": 0}
    by_size = list(rings)
    left: list[int] = []
    for i in sorted(range(len(files)), key=lambda k: (-sizes[k], files[k][0], files[k][1], k)):
        r = next((r for r in ("outer", "inner") if used[r] + sizes[i] <= cap[r]), None)
        if r is None:
            left.append(i)
            continue
        used[r] += sizes[i]
        by_size[i] = r
    if not left:
        return by_size, None
    fix = "Raise a limit (0 = no limit) or remove files."
    if total > cap["outer"] + cap["inner"]:
        return rings, (
            f"The two ring limits hold {(cap['outer'] + cap['inner']) / 1e6:g} MB together and the files are {_mb(total)}: "
            f"{_mb(total - cap['outer'] - cap['inner'])} over. {fix}"
        )
    worst = max(left, key=lambda k: sizes[k])
    return rings, (
        f"The files can't be split between the rings within both limits, and a file is never split: "
        f"'{files[worst][1]}' ({_mb(sizes[worst])}) has no room left. {_mb(sum(sizes[k] for k in left))} is over. {fix}"
    )


def _extras_ring(zone: str, rings: list[str], sizes: list[int]) -> str:
    """Where HoloBurn's own files (guide, playlist) go: with the user's files, so they do not open a second ring."""
    if zone != "both":
        return zone
    held = {r for r, n in zip(rings, sizes) if n}
    return "inner" if held == {"inner"} else "outer"


def _align_up(n: int, align: int) -> int:
    return (n + align - 1) // align * align


@dataclass(frozen=True)
class MiddleRing:
    """Where a middle ring goes. `problem` says why the asked start radius is refused; `span` is then the nearest place
    that works. `range_mm`: the start radii these files allow (None when there is no choice, or they do not fit)."""

    span: tuple[int, int]
    range_mm: Optional[tuple[float, float]]
    problem: Optional[str] = None


def middle_ring(
    total_sectors: int, first: int, usable: int, sectors: int, radii: tuple[float, float],
    middle_mm: Optional[float] = None, align: int = 1,
) -> MiddleRing:
    """A ring of `sectors` sectors that starts at `middle_mm` and grows outwards, in whole clusters, inside the free LBAs
    first..usable-1 (both on a cluster). Without a radius the ring lies centred between the hub and the rim.
    `radii`: the disc's inner and outer radius in mm."""
    r_in, r_out = radii

    def radius(lba: float) -> float:
        return lba_to_radius_mm(lba, r_in, r_out, total_sectors)

    need = _align_up(sectors, align)
    last_start = usable - need
    if last_start < first:  # too many files: the caller says so
        return MiddleRing((first, usable - 1), None)
    # Rounded inwards, so that both radii named to the user really work.
    lo_mm, hi_mm = math.ceil(radius(first) * 100) / 100, math.floor(radius(last_start) * 100) / 100
    range_mm = (lo_mm, hi_mm) if lo_mm <= hi_mm else None
    asked = middle_mm
    if asked is None:  # as much radius on the hub side as on the rim side
        centre = (radius(first) + radius(usable)) / 2
        middle_mm = centre - (r_out**2 - r_in**2) / total_sectors * need / (4 * centre)
    start = (radius_mm_to_lba(middle_mm, r_in, r_out, total_sectors) + align // 2) // align * align
    clamped = max(first, min(last_start, start))
    problem = None
    if asked is not None and start != clamped:
        where = "into the file system at the hub" if start < first else "past the usable rim of the disc"
        problem = f"A middle ring that starts at {asked:g} mm would run {where}, " + (
            f"so pick a start radius from {lo_mm:.2f} to {hi_mm:.2f} mm for these files."
            if range_mm else f"and these files leave no choice but {radius(first):.2f} mm, so leave the start radius empty."
        )
    return MiddleRing((clamped, clamped + need - 1), range_mm, problem)


def _free_beside_middle(
    span: tuple[int, int], first: int, last: int, radii: tuple[float, float], total_sectors: int
) -> tuple[list[tuple[int, int]], tuple[int, int]]:
    """The LBA ranges a middle ring leaves on its hub side and its rim side, and the one that is widest in mm."""
    free = [(a, b) for a, b in ((first, span[0] - 1), (span[1] + 1, last)) if a <= b]

    def width(band: tuple[int, int]) -> float:
        return lba_to_radius_mm(band[1] + 1, *radii, total_sectors) - lba_to_radius_mm(band[0], *radii, total_sectors)

    return free, max(free, key=width, default=(first, first))


def ring_spans(
    total_sectors: int, meta_sectors: int, sectors: dict[str, int], reserve: int = 0, align: int = 1,
    middle_mm: Optional[float] = None, radii: Optional[tuple[float, float]] = None,
) -> dict[str, tuple[int, int]]:
    """First and last LBA of each ring that holds files, whole clusters: the inner ring right after the metadata, the
    outer ring against the end of the disc (before the reserved disc ID sectors), the middle ring from `middle_mm`
    outwards (see middle_ring; it needs `radii`, and a start radius that does not work raises ValueError)."""
    first = _align_up(meta_sectors, align)
    usable = (total_sectors - reserve) // align * align
    spans: dict[str, tuple[int, int]] = {}
    if sectors.get("outer"):
        start = max(first, usable - _align_up(sectors["outer"], align))
        spans["outer"] = (start, usable - 1)
    if sectors.get("inner"):
        spans["inner"] = (first, min(usable, first + _align_up(sectors["inner"], align)) - 1)
    if sectors.get("middle"):
        if radii is None:
            raise ValueError("A middle ring needs the disc's inner and outer radius.")
        ring = middle_ring(total_sectors, first, usable, sectors["middle"], radii, middle_mm, align)
        if ring.problem:
            raise ValueError(ring.problem)
        spans["middle"] = ring.span
    return spans


def ring_room(layout: dict[str, Any], near_mm: float, far_mm: float) -> dict[str, float]:
    """The most MB each ring can hold without touching a picture that reaches from near_mm to far_mm off the centre.
    Mirrors mixtapeRingRoom in app.js. Hidden files take only their share of it."""
    r_in, r_out, total = layout["r_inner_mm"], layout["r_outer_mm"], layout["total_sectors"]
    align = layout.get("cluster_align", 1)
    first = _align_up(layout["metadata_sectors"], align)
    usable = (total - layout.get("tail_sectors", layout.get("disc_id_sectors", 0))) // align * align
    outer = usable - _align_up(radius_mm_to_lba(far_mm, r_in, r_out, total), align)
    inner = radius_mm_to_lba(near_mm, r_in, r_out, total) // align * align - first
    spare = 8  # the viewing guide and playlist
    return {
        f"{name}_mb": math.floor(max(0, n - spare) * layout.get("share", 1) * SECTOR_SIZE / 100_000) / 10
        for name, n in (("outer", outer), ("inner", inner))
    }


# ── Hidden files: the picture runs through the file area (docs/specs/hidden-mixtape.md) ────────────────────────

SHARE_DEFAULT, SHARE_MIN, SHARE_MAX = 0.25, 0.10, 0.50  # the part of the turns in the file area that hold files
PIECE_UM = 12.0  # small neighbouring files share one thin ring up to this width
WIDE_FILE_UM = 25.0  # a file wider than this may show as a thin ring
SOFT_EDGE_MM = 2.0  # over this width the share falls to 0 towards the picture
SOFT_EDGE_FROM_MM = 4.0  # a narrower file area has no soft edge
GOLDEN = 0.6180339887498949
OWN_FILES_SECTORS = 16  # room for HoloBurn's guide and playlist, on top of their lists of names

BAD_SHARE = f"The share of the files must be from {SHARE_MIN * 100:g} to {SHARE_MAX * 100:g} %."
CD_HIDDEN = "A CD cannot run the picture through the files. Turn that off, or use a DVD or Blu-ray disc."
DVD_PLAYER_HIDDEN = "A disc that also plays in a DVD player cannot run the picture through the files. Turn one of the two off."
BD_SMALL_HIDDEN = (
    "This Blu-ray image is smaller than a full disc, so the files would land at the wrong radius. "
    "Build the disc again with Disc Layout set to Full 25 GB Disc."
)
HIDDEN_OVER_MIXTAPE = (
    "This disc image already holds a Mixtape, and the picture under its files is gone. "
    "Generate the disc again, then add the files with the picture running through them."
)


def normalize_share(value: Any) -> float:
    """The share asked for, as a fraction; the default when nothing (or not a number) is asked. share_problem checks it."""
    try:
        share = float(value)
    except (TypeError, ValueError):
        return SHARE_DEFAULT
    return SHARE_DEFAULT if math.isnan(share) else share


def share_problem(share: float) -> Optional[str]:
    return None if SHARE_MIN <= share <= SHARE_MAX else BAD_SHARE


def _slot_sectors(sectors: int, share: float, align: int) -> int:
    """The width of the area that `sectors` sectors of files need at this share, without a soft edge."""
    return _align_up(math.ceil(sectors / share - 1e-6), align)


def _too_full(sectors: list[int], share: float, room: int, align: int) -> str:
    """Why files of these sector counts (one per ring) do not fit in `room` sectors at this share, and what to do."""
    for pct in range(math.floor(share * 100 + 1e-9) + 1, round(SHARE_MAX * 100) + 1):
        if sum(_slot_sectors(n, pct / 100, align) for n in sectors) <= room:
            return f"The files do not fit at a share of {share * 100:g} %, so raise the share to at least {pct} % or use fewer files."
    return (
        f"The files do not fit even at the highest share of {SHARE_MAX * 100:g} %, "
        "so use fewer files or turn off running the picture through them."
    )


@dataclass(frozen=True)
class Spread:
    """Where spread files go. `starts`: the first LBA of each file, in the given order. `area`: the first and last LBA of
    the area they are spread over. With a `problem` there are no starts and the area is the whole free range."""

    starts: list[int]
    area: tuple[int, int]
    soft_edge_mm: float = 0.0
    problem: Optional[str] = None


def _spread_profile(
    need: int, share: float, r0: float, per_mm2: float, sign: int, two_sided: bool, room: int,
    soft_from_mm: float = SOFT_EDGE_FROM_MM,
) -> tuple[list[float], list[float], float]:
    """How the files thin out over the area: (distances from its start in sectors, file sectors up to there, soft edge in
    mm). It starts at radius `r0` and grows outwards (sign 1) or inwards (-1) until it holds `need` file sectors. The
    share falls in a straight line over the soft edge: at the far end, and at the start too when `two_sided`. The edge is
    narrower when the free range has no room for all of it."""
    flat = need / (share * per_mm2)  # the area in mm² / pi without a soft edge
    flat_end = math.sqrt(max(0.0, r0 * r0 + sign * flat))
    edges = [SOFT_EDGE_MM * k / 4 for k in (4, 3, 2, 1)] if abs(flat_end - r0) >= soft_from_mm else []
    for edge in edges:
        # `need` = the flat area minus what the edges leave out, solved for the end radius r1 (a quadratic equation).
        near_loss = edge * (r0 + edge / 3) if two_sided else 0.0
        q = r0 * r0 - edge * edge / 3 + sign * (near_loss + flat)
        disc = edge * edge + 4 * q
        r1 = (sign * edge + math.sqrt(disc)) / 2 if disc > 0 else 0.0
        if r1 <= 0 or abs(r1 * r1 - r0 * r0) * per_mm2 > room:
            continue

        def from_start(r: float) -> float:
            return abs(r * r - r0 * r0) * per_mm2

        steps = 100
        xs, held = [0.0], [0.0]
        scale = 2 * share * per_mm2 * edge
        if two_sided:
            for k in range(1, steps + 1):
                u = k / steps
                xs.append(from_start(r0 + edge * u))
                held.append(scale * (r0 * u * u / 2 + edge * u**3 / 3))
        full = r1 - sign * edge  # from here on the share falls
        base = held[-1] + share * (from_start(full) - xs[-1])
        for k in range(steps + 1):
            u = k / steps
            xs.append(from_start(full + sign * edge * u))
            held.append(base + scale * (full * (u - u * u / 2) + sign * edge * (u * u / 2 - u**3 / 3)))
        return xs, held, edge
    return [0.0, need / share], [0.0, float(need)], 0.0


def spread_spans(
    sizes: list[int], share: float, start: int, end: int, grow: str, radii: tuple[float, float], total_sectors: int,
    align: int = 1, *, piece_um: float = PIECE_UM, vary: bool = True, soft_from_mm: float = SOFT_EDGE_FROM_MM,
) -> Spread:
    """Spread whole files as thin rings with picture between them, in the free LBAs start..end-1 (both on a cluster).

    `sizes`: the sectors of each file (0 for an empty one), in the order they get on the disc. A file is never split. The
    area holds files in `share` of its sectors and grows until all of them fit: from the rim inwards ("outer"), from the
    hub outwards ("inner"), or outwards from `start` with a soft edge on both sides ("middle").
    Neighbours up to PIECE_UM wide together share a piece. A piece of n sectors gets a slot of n / share sectors (more in
    the soft edge) and lies in it at an offset that the golden ratio varies, so there is no fixed step and the same files
    always get the same places. Every start is on a cluster, and the rest of a file's last cluster belongs to it.

    The keyword options are for the test disc (scripts/hidden_test_disc.py): `piece_um` 0 gives every file its own ring,
    without `vary` every piece starts its slot (a fixed step), and `soft_from_mm` lets a narrower area have a soft edge."""
    if problem := share_problem(share):
        raise ValueError(problem)
    secs = [_align_up(max(0, n), align) for n in sizes]
    need, room = sum(secs), end - start
    if not need:
        return Spread([start] * len(secs), (start, start - 1))
    if _slot_sectors(need, share, align) > room:
        return Spread([], (start, end - 1), problem=_too_full([need], share, room, align))

    r_in, r_out = radii
    per_mm2 = total_sectors / (r_out**2 - r_in**2)
    inwards = grow == "outer"
    r0 = math.sqrt(r_in**2 + (end if inwards else start) / per_mm2)
    sign = -1 if inwards else 1
    xs, held, edge = _spread_profile(need, share, r0, per_mm2, sign, grow == "middle", room, soft_from_mm)

    def distance(files_before: int) -> float:
        """How far from the start of the area the given number of file sectors reaches."""
        i = min(bisect_right(held, files_before), len(held) - 1)
        step = held[i] - held[i - 1]
        return xs[i] if step <= 0 else xs[i - 1] + min(1.0, (files_before - held[i - 1]) / step) * (xs[i] - xs[i - 1])

    # Distances are measured from where the area starts. The order on the disc stays the given one, so an area that
    # grows inwards takes the files from the last to the first.
    order = [i for i in (range(len(secs) - 1, -1, -1) if inwards else range(len(secs))) if secs[i]]
    at = [0] * len(secs)
    placed = pieces = taken = pos = 0
    slot_start = 0.0
    while pos < len(order):
        r = math.sqrt(r0 * r0 + sign * slot_start / per_mm2)
        most = piece_um / 1000 * 2 * per_mm2 * r
        first, n = pos, secs[order[pos]]
        pos += 1
        while pos < len(order) and n + secs[order[pos]] <= most:
            n += secs[order[pos]]
            pos += 1
        placed += n
        slot_end = distance(placed)
        offset = pieces * GOLDEN % 1.0 * (slot_end - slot_start - n) if vary else 0.0
        piece = max(taken, int(slot_start + offset) // align * align)
        for i in order[first:pos]:
            at[i] = piece
            piece += secs[i]
        taken, slot_start = piece, slot_end
        pieces += 1
    width = min(room, _align_up(max(taken, math.ceil(xs[-1] - 1e-6)), align))
    if inwards:
        area = (end - width, end - 1)
        starts = [end - x - n if n else area[0] for x, n in zip(at, secs)]
    else:
        area = (start, start + width - 1)
        starts = [start + x if n else start for x, n in zip(at, secs)]
    return Spread(starts, area, edge)


@dataclass
class HiddenPlaces:
    """place_hidden's answer. `starts`: per user file (None for an empty one); `own_start`: HoloBurn's own files, one after
    the other. `areas`: first and last LBA per ring; `held`: file sectors per ring."""

    starts: list[Optional[int]] = field(default_factory=list)
    own_start: Optional[int] = None
    areas: dict[str, tuple[int, int]] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    soft_edge_mm: float = 0.0
    middle: Optional[MiddleRing] = None
    over_sectors: int = 0  # file sectors that do not fit at this share
    problem: Optional[str] = None


def _own_files_room(entries: list[tuple[str, str, int]], align: int) -> int:
    """Sectors kept for the guide and the playlist. Counted from the user's files alone (both list the names), so the
    shown layout and the disc agree although the layout does not know their real size."""
    names = sum(len(name.encode("utf-8", "replace")) + 16 for _, name, _ in entries)
    return _align_up(OWN_FILES_SECTORS + _sectors_for_bytes(2 * names), align) + (align if align > 1 else 0)


def place_hidden(
    entries: list[tuple[str, str, int]], rings: list[str], zone: str, own_sectors: Optional[int], share: float,
    first: int, usable: int, total_sectors: int, radii: tuple[float, float], align: int, middle_mm: Optional[float],
) -> HiddenPlaces:
    """The places of the (folder, name, bytes) files of a disc with hidden files, one rule for the shown layout and the
    written disc. `rings` is from place_mixtape_files, `first`..`usable`-1 are the free LBAs (both on a cluster).
    `own_sectors`: the sectors of the guide and playlist, None when the disc has neither."""
    out = HiddenPlaces(starts=[None] * len(entries))
    sizes = [_sectors_for_bytes(e[2]) for e in entries]
    members: dict[str, list[int]] = {}
    for i, ring in enumerate(rings):
        if sizes[i]:
            members.setdefault(ring, []).append(i)
    own_ring = _extras_ring(zone, rings, [e[2] for e in entries])
    if members or own_sectors is not None:
        members.setdefault(own_ring, [])
        own = max(own_sectors or 0, _own_files_room(entries, align))
    for ring in ("outer", "inner", "middle"):
        if ring in members:
            out.held[ring] = sum(_align_up(sizes[i], align) for i in members[ring]) + (_align_up(own, align) if ring == own_ring else 0)
    slots = {ring: _slot_sectors(n, share, align) for ring, n in out.held.items()}
    room = max(0, usable - first)
    if sum(slots.values()) > room:
        out.problem = _too_full(list(out.held.values()), share, room, align)
        out.over_sectors = max(1, sum(out.held.values()) - int(room * share))
        return out

    middle_start = first
    if zone == "middle":
        need = slots.get("middle", 0)
        out.middle = ring_at = middle_ring(total_sectors, first, usable, need, radii, middle_mm, align)
        if middle_mm is None and need:  # the soft edges make the area wider: centre that
            for _ in range(4):
                size = spread_spans([out.held["middle"]], share, ring_at.span[0], usable, "middle", radii, total_sectors, align).area
                ring_at = middle_ring(total_sectors, first, usable, size[1] - size[0] + 1, radii, None, align)
        middle_start = ring_at.span[0]
        out.problem = out.middle.problem

    limits = {"outer": (first + slots.get("inner", 0), usable), "inner": (first, usable), "middle": (middle_start, usable)}
    for ring in out.held:
        lo, hi = limits[ring]
        files = [sizes[i] for i in members[ring]]
        # The own files go where the area starts, so their real size moves nothing else.
        own_at = None if ring != own_ring else len(files) if ring == "outer" else 0
        if own_at is not None:
            files.insert(own_at, own)
        spread = spread_spans(files, share, lo, hi, ring, radii, total_sectors, align)
        if own_at is not None:
            out.own_start = spread.starts.pop(own_at)
        for i, at in zip(members[ring], spread.starts):
            out.starts[i] = at
        out.areas[ring] = spread.area
        out.soft_edge_mm = max(out.soft_edge_mm, spread.soft_edge_mm)
        if ring == "outer":
            limits["inner"] = (first, spread.area[0])
    return out


def _hidden_report(
    places: Optional[HiddenPlaces], entries: list[tuple[str, str, int]], share: float, radii: tuple[float, float],
    total_sectors: int, align: int,
) -> dict[str, Any]:
    """What the user sees about hidden files before the disc is built. Without `places` (refused) it is empty."""
    areas = places.areas if places else {}

    def radius(lba: int) -> float:
        return lba_to_radius_mm(lba, *radii, total_sectors)

    widths = [
        ((radius(at + _align_up(_sectors_for_bytes(size), align)) - radius(at)) * 1000, name)
        for (_, name, size), at in zip(entries, places.starts if places else []) if at is not None
    ]
    wide = sorted((w for w in widths if w[0] > WIDE_FILE_UM), key=lambda w: -w[0])
    average = sum(places.held[r] for r in areas) / sum(b - a + 1 for a, b in areas.values()) if areas else 0.0
    zones = [
        {"zone": r, "start_mm": round(radius(a), 2), "end_mm": round(radius(b + 1), 2), "lba_start": a, "lba_end": b,
         "share": round(places.held[r] / (b - a + 1), 4)}
        for r, (a, b) in areas.items()
    ]
    summary = ""
    if widths:
        where = " and ".join(f"{z['start_mm']:.1f} to {z['end_mm']:.1f} mm" for z in zones)
        summary = f"Files spread over {where}. The picture is about {average * 100:.0f} % dimmer there."
        if wide:
            summary += f" {len(wide)} of {len(widths)} files may show as thin rings." if len(widths) > 1 else " The file may show as a thin ring."
    return {
        "hidden": True,
        "share": share,
        "hidden_area": zones,
        "average_share": round(average, 4),
        "soft_edge_mm": places.soft_edge_mm if places else 0.0,
        "hidden_files": len(widths),
        "wide_files": len(wide),
        "wide_file_names": [name for _, name in wide[:20]],
        "widest_um": round(max(widths)[0], 1) if widths else 0.0,
        "summary": summary,
    }


def compute_mixtape_layout(
    files: list[dict[str, Any]],
    preset: str = "dvd-5-120mm",
    zone: str = "outer",
    include_guide: bool = True,
    presets_dir: Optional[Path] = None,
    iso_total_sectors: Optional[int] = None,
    outer_max_mb: float = 0.0,
    inner_max_mb: float = 0.0,
    dvd: Optional[dict[str, int]] = None,
    middle_mm: Optional[float] = None,
    hidden: bool = False,
    share: Optional[float] = None,
) -> dict[str, Any]:
    """Compute exact capacity, sector ranges, and physical mm bands for a set of staged files. `bands` lists every data
    ring (two with zone "both"); data_band_mm / data_lba_range are the outer one, or the inner one when it is the only
    one. `limit_error` says why the ring limits refuse the files (None when they do not).

    `dvd` is the VIDEO_TS block of a disc that also plays in a DVD player (dvd_video.py): {"bytes", "meta_sectors",
    "tail_sectors"}. It lies at the rim (at the hub with zone "inner"), counts against that ring's limit, and `files`
    are only the files beside it.

    `holo_lba_range` / `holo_band_mm` are the widest band the picture gets, `free_bands` lists all of them (two beside a
    middle ring). With zone "middle", `middle_mm` is the start radius (the one asked for, or that of a centred ring) and
    `middle_range_mm` the start radii these files allow; a radius outside it is refused in `limit_error`.

    A file with a "path" keeps its own folder tree. `folders` counts only the files without one, and with a tree on the
    disc metadata_sectors is measured from the real directories instead of estimated.

    `hidden` spreads the files over a wider area with the picture between them; `share` (0.10 to 0.50, default 0.25) is
    the part of that area they take. `bands` and data_* are then the whole area, holo_* and `free_bands` what lies
    outside it, and these keys come on top (never without `hidden`): hidden, share, hidden_area (per ring: zone, start_mm,
    end_mm, lba_start, lba_end, share), average_share, soft_edge_mm, hidden_files (files that take room), wide_files (how
    many are wider than WIDE_FILE_UM), wide_file_names (the widest 20), widest_um, and `summary`, the text to show. When
    it is refused, `limit_error` says why and the area is empty."""
    geo = disc_geometry_for_preset(preset, presets_dir=presets_dir, iso_total_sectors=iso_total_sectors)
    r_in = float(geo["r_inner_mm"])
    r_out = float(geo["r_outer_mm"])
    total_sectors = int(geo["total_sectors"])
    total_bytes = total_sectors * SECTOR_SIZE
    zone_norm = normalize_zone(zone)

    data_bytes = 0
    folders_used: set[str] = set()
    folder_stats: dict[str, dict[str, Any]] = {f: {"count": 0, "bytes": 0} for f in MIXTAPE_FOLDERS}
    entries: list[tuple[str, str, int]] = []

    for item in files:
        sz = max(0, int(item.get("size_bytes", 0)))
        folder = normalize_folder(item.get("folder"), item.get("name", ""))
        if not item.get("path"):
            folders_used.add(folder)
            folder_stats[folder]["count"] += 1
            folder_stats[folder]["bytes"] += sz
        data_bytes += sz
        entries.append((folder, str(item.get("name") or ""), sz))

    tree_meta, tree_error, renamed = 0, None, []
    if hidden or any(item.get("path") for item in files):
        try:
            tree_meta, entries, renamed = _measure_tree(files, include_guide or hidden)
        except ValueError as exc:
            tree_error = str(exc)

    set_ring = "outer" if zone_norm == "both" else zone_norm
    set_bytes = int(dvd["bytes"]) if dvd else 0
    limits = {"outer": normalize_max_mb(outer_max_mb), "inner": normalize_max_mb(inner_max_mb)}
    set_error = None
    if dvd and limits.get(set_ring):
        left = limits[set_ring] - set_bytes / 1e6
        if left < 0:
            set_error = f"The DVD video is about {set_bytes / 1e6:,.1f} MB, more than the {RING_NAMES[set_ring]} limit."
        limits[set_ring] = max(left, 1e-6)
    rings, limit_error = place_mixtape_files(entries, zone_norm, limits["outer"], limits["inner"])
    limit_error = tree_error or set_error or limit_error
    if zone_norm == "both" and _cd_preset_geometry((preset or "").strip(), presets_dir) is not None:
        limit_error = CD_BOTH_RINGS
    if zone_norm == "middle":
        if _cd_preset_geometry((preset or "").strip(), presets_dir) is not None:
            limit_error = CD_MIDDLE_RING
        elif dvd:
            limit_error = DVD_PLAYER_MIDDLE_RING
    share_norm, refused = normalize_share(share), None
    if hidden:
        if _cd_preset_geometry((preset or "").strip(), presets_dir) is not None:
            refused = CD_HIDDEN
        elif dvd:
            refused = DVD_PLAYER_HIDDEN
        else:
            refused = share_problem(share_norm)

    guide_bytes = 4096 if include_guide else 0
    effective_file_count = len(files) + (1 if include_guide else 0)
    effective_data_bytes = data_bytes + guide_bytes
    ring_secs = {"outer": 0, "inner": 0, "middle": 0}
    ring_bytes = {"outer": 0, "inner": 0, "middle": 0}
    for ring, (_, _, sz) in zip(rings, entries):
        ring_secs[ring] += _sectors_for_bytes(sz)
        ring_bytes[ring] += sz
    if include_guide:
        folders_used.add("Extras")
        extras = _extras_ring(zone_norm, rings, [e[2] for e in entries])
        ring_secs[extras] += _sectors_for_bytes(guide_bytes)
        ring_bytes[extras] += guide_bytes
    if dvd:
        ring_secs[set_ring] += _sectors_for_bytes(set_bytes)
        ring_bytes[set_ring] += set_bytes
        effective_data_bytes += set_bytes
    effective_data_sectors = sum(ring_secs.values())

    meta_sectors = int(dvd["meta_sectors"]) if dvd else tree_meta or estimate_metadata_sectors(effective_file_count, len(folders_used))
    # Reserve at least 15% of sectors (or ~4mm radial band) for hologram readability guardrails
    # The last DISC_ID_SECTORS sectors (the disc ID, see disc_id.py) never hold a file.
    id_sectors = DISC_ID_SECTORS if carries_disc_id(total_sectors) else 0
    tail_sectors = int(dvd["tail_sectors"]) if dvd else id_sectors
    usable_sectors = total_sectors - tail_sectors
    is_bdr = geo.get("media_type") == "bdr" or (preset or "").lower().startswith("bdr-") or total_sectors >= 6_000_000
    align = BD_CLUSTER_SECTORS if is_bdr else 1
    if hidden and is_bdr:
        id_sectors = tail_sectors = 0  # like the splice: a Blu-ray image carries no disc ID, whatever its size
        usable_sectors = total_sectors
        if not refused and total_sectors < _bd_full_image_sectors(preset, presets_dir):
            refused = BD_SMALL_HIDDEN
    if refused:
        limit_error = refused
    usable_aligned = usable_sectors // align * align
    meta_aligned = _align_up(meta_sectors, align)
    needed = sum(_align_up(n, align) for n in ring_secs.values())
    max_data_sectors = max(0, usable_aligned - meta_aligned - 16)
    fits = needed <= max_data_sectors
    overflow_bytes = max(0, (needed - max_data_sectors) * SECTOR_SIZE)

    radii = (r_in, r_out)
    middle_info: dict[str, Any] = {}
    places: Optional[HiddenPlaces] = None
    if hidden and not refused:
        asked_mm = normalize_middle_mm(middle_mm)
        places = place_hidden(
            entries, rings, zone_norm, _sectors_for_bytes(guide_bytes) if include_guide else None, share_norm,
            meta_aligned, usable_aligned, total_sectors, radii, align, asked_mm,
        )
        limit_error = limit_error or places.problem
        fits = not places.over_sectors
        overflow_bytes = places.over_sectors * SECTOR_SIZE
        effective_data_sectors = sum(places.held.values())
        spans = places.areas
        if zone_norm == "middle":
            start_mm = lba_to_radius_mm((spans.get("middle") or (places.middle.span if places.middle else (meta_aligned,)))[0], r_in, r_out, total_sectors)
            middle_range = places.middle.range_mm if places.middle else None
            middle_info = {
                "middle_mm": round(start_mm, 6) if asked_mm is None else asked_mm,
                "middle_range_mm": list(middle_range) if middle_range else None,
            }
    elif zone_norm == "middle":
        # The 16 spare sectors stay free here too, so a radius accepted now still works with the real guide and playlist.
        asked_mm = normalize_middle_mm(middle_mm)
        ring_end = max(meta_aligned, (usable_aligned - 16) // align * align)
        middle = middle_ring(total_sectors, meta_aligned, ring_end, ring_secs["middle"], radii, asked_mm, align)
        limit_error = limit_error or middle.problem
        spans = {"middle": middle.span} if ring_secs["middle"] else {}
        start_mm = lba_to_radius_mm(middle.span[0], r_in, r_out, total_sectors)
        middle_info = {
            "middle_mm": round(start_mm, 6) if asked_mm is None else asked_mm,
            "middle_range_mm": list(middle.range_mm) if middle.range_mm else None,
        }
    else:
        spans = ring_spans(total_sectors, meta_sectors, ring_secs, tail_sectors, align)
    bands: list[dict[str, Any]] = []
    for name, (start, end) in spans.items():
        r0 = r_in if name == "inner" else lba_to_radius_mm(start, r_in, r_out, total_sectors)
        r1 = r_out if name == "outer" else lba_to_radius_mm(end + 1, r_in, r_out, total_sectors)
        bands.append({"zone": name, "r0_mm": round(r0, 2), "r1_mm": round(r1, 2), "lba_start": start, "lba_end": end, "bytes": ring_bytes[name]})

    # The hologram gets what lies between the rings (beside a middle ring: the wider side).
    holo_start_lba = spans["inner"][1] + 1 if "inner" in spans else meta_aligned
    holo_end_lba = spans["outer"][0] - 1 if "outer" in spans else usable_sectors - 1
    holo_start_lba = min(usable_sectors - 1, holo_start_lba)
    holo_end_lba = max(holo_start_lba, holo_end_lba)
    holo_r0 = lba_to_radius_mm(spans["inner"][1] + 1, r_in, r_out, total_sectors) if "inner" in spans else lba_to_radius_mm(meta_aligned, r_in, r_out, total_sectors)
    holo_r1 = lba_to_radius_mm(spans["outer"][0], r_in, r_out, total_sectors) if "outer" in spans else r_out

    free = [(holo_start_lba, holo_end_lba, holo_r0, holo_r1)]
    if "middle" in spans:
        gaps, widest = _free_beside_middle(spans["middle"], meta_aligned, usable_sectors - 1, radii, total_sectors)
        free = [
            (a, b, lba_to_radius_mm(a, r_in, r_out, total_sectors),
             lba_to_radius_mm(b + 1, r_in, r_out, total_sectors) if b < spans["middle"][0] else r_out)
            for a, b in gaps
        ]
        holo_start_lba, holo_end_lba, holo_r0, holo_r1 = free[gaps.index(widest)] if gaps else (*widest, r_in, r_in)

    if "middle" in spans:
        data_start_lba, data_end_lba = spans["middle"]
        data_r0, data_r1 = (lba_to_radius_mm(n, r_in, r_out, total_sectors) for n in (data_start_lba, data_end_lba + 1))
    elif bands:
        main = bands[0]
        data_start_lba, data_end_lba = main["lba_start"], main["lba_end"]
        data_r0, data_r1 = (lba_to_radius_mm(data_start_lba, r_in, r_out, total_sectors), r_out) if main["zone"] == "outer" else (r_in, lba_to_radius_mm(data_end_lba + 1, r_in, r_out, total_sectors))
    else:
        data_start_lba = data_end_lba = usable_sectors - 1 if zone_norm != "inner" else meta_aligned
        data_r0 = data_r1 = r_out if zone_norm != "inner" else r_in
        holo_r0, holo_r1 = r_in, r_out
        free = [(holo_start_lba, holo_end_lba, holo_r0, holo_r1)]

    data_width_mm = sum(max(0.0, b["r1_mm"] - b["r0_mm"]) for b in bands)
    holo_width_mm = max(0.0, holo_r1 - holo_r0)
    data_pct = round(min(100.0, (effective_data_sectors + meta_sectors) / max(1, total_sectors) * 100.0), 2)
    holo_pct = round(max(0.0, 100.0 - data_pct), 2)
    free_sectors = max(0, total_sectors - effective_data_sectors - meta_sectors)
    room_sectors = free_sectors
    if hidden and not refused:  # more files only fit while the area can still grow
        room_sectors = max(0, int((usable_aligned - meta_aligned) * share_norm) - effective_data_sectors)

    return {
        "preset": geo["preset"],
        "zone": zone_norm,
        "diam_mm": geo["diam_mm"],
        "r_inner_mm": round(r_in, 3),
        "r_outer_mm": round(r_out, 3),
        "total_sectors": total_sectors,
        "total_bytes": total_bytes,
        "file_count": len(files),
        "effective_file_count": effective_file_count,
        "include_guide": bool(include_guide),
        "data_bytes": data_bytes,
        "playtime": playtime_estimates(data_bytes),
        "free_playtime": playtime_estimates(room_sectors * SECTOR_SIZE),
        "capacity_by_reach": capacity_by_reach(
            preset, presets_dir=presets_dir, iso_total_sectors=iso_total_sectors, share=share_norm if hidden and not refused else None
        ),
        "effective_data_bytes": effective_data_bytes,
        "data_sectors": effective_data_sectors,
        "metadata_sectors": meta_sectors,
        "free_hologram_sectors": free_sectors,
        "free_hologram_bytes": free_sectors * SECTOR_SIZE,
        "data_lba_range": [int(data_start_lba), int(data_end_lba)],
        "holo_lba_range": [int(holo_start_lba), int(holo_end_lba)],
        "bands": bands,
        "free_bands": [
            {"start_mm": round(r0, 2), "end_mm": round(r1, 2), "lba_start": int(a), "lba_end": int(b)} for a, b, r0, r1 in free
        ],
        **middle_info,
        "cluster_align": align,
        "outer_max_mb": normalize_max_mb(outer_max_mb),
        "inner_max_mb": normalize_max_mb(inner_max_mb),
        "limit_error": limit_error,
        "disc_id_sectors": id_sectors,
        "disc_id_lba_range": [total_sectors - id_sectors, total_sectors - 1] if id_sectors else None,
        **({"tail_sectors": tail_sectors} if dvd else {}),
        **({"renamed": renamed} if renamed else {}),  # names of a folder tree that the disc cannot keep
        # Not for a DVD player disc: macOS reads its UDF file system.
        **({"large_file_warning": large} if not dvd and (large := large_file_warning(files)) else {}),
        "data_band_mm": [round(data_r0, 2), round(data_r1, 2)],
        "holo_band_mm": [round(holo_r0, 2), round(holo_r1, 2)],
        "data_width_mm": round(data_width_mm, 2),
        "holo_width_mm": round(holo_width_mm, 2),
        "data_pct": data_pct,
        "holo_pct": holo_pct,
        "fits": fits,
        "overflow_bytes": overflow_bytes,
        "low_holo_warning": holo_width_mm < 10.0 and not hidden,  # a hidden area does not cut the picture off
        **(_hidden_report(places, entries, share_norm, radii, total_sectors, align) if hidden else {}),
        "folders": folder_stats,
    }


# ───────────────────────── ECMA-119 + Joliet Binary Builder ─────────────────────────


def _both16(v: int) -> bytes:
    v &= 0xFFFF
    return struct.pack("<H", v) + struct.pack(">H", v)


def _both32(v: int) -> bytes:
    v &= 0xFFFFFFFF
    return struct.pack("<I", v) + struct.pack(">I", v)


def _vd_datetime(dt: datetime) -> bytes:
    return dt.strftime("%Y%m%d%H%M%S00").encode("ascii") + b"\x00"


def _dr_datetime(dt: datetime) -> bytes:
    return struct.pack(
        "<BBBBBBb",
        max(0, min(255, dt.year - 1900)),
        dt.month,
        dt.day,
        dt.hour,
        dt.minute,
        dt.second,
        0,
    )


def _build_dir_record(
    file_id: bytes,
    extent_lba: int,
    data_length: int,
    dt_bytes: bytes,
    flags: int,
) -> bytes:
    id_len = len(file_id)
    pad = b"\x00" if (id_len % 2 == 0) else b""
    rec_len = 33 + id_len + len(pad)
    if rec_len > 255:
        raise ValueError(f"ISO-9660 directory record exceeds 255 bytes ({rec_len})")
    return (
        struct.pack("<BB", rec_len, 0)
        + _both32(extent_lba)
        + _both32(data_length)
        + dt_bytes
        + struct.pack("<BBB", flags, 0, 0)
        + _both16(1)
        + struct.pack("<B", id_len)
        + file_id
        + pad
    )


def _pack_directory_sectors(records: list[bytes]) -> bytes:
    """Pack directory records respecting ECMA-119 §6.8.1.1 (no record crosses a 2048-byte sector boundary)."""
    out = bytearray()
    sec_pos = 0
    for rec in records:
        if sec_pos + len(rec) > SECTOR_SIZE:
            out.extend(b"\x00" * (SECTOR_SIZE - sec_pos))
            sec_pos = 0
        out.extend(rec)
        sec_pos += len(rec)
        if sec_pos == SECTOR_SIZE:
            sec_pos = 0
    if len(out) == 0:
        out.extend(b"\x00" * SECTOR_SIZE)
    elif len(out) % SECTOR_SIZE != 0:
        out.extend(b"\x00" * (SECTOR_SIZE - (len(out) % SECTOR_SIZE)))
    return bytes(out)


def _build_path_table(entries: list[tuple[bytes, int, int]], big_endian: bool) -> bytes:
    """Build Type L (little-endian) or Type M (big-endian) Path Table from (dir_id, lba, parent_num_1based)."""
    out = bytearray()
    fmt_lba = ">I" if big_endian else "<I"
    fmt_par = ">H" if big_endian else "<H"
    for dir_id, lba, parent_num in entries:
        out.extend(struct.pack("<BB", len(dir_id), 0))
        out.extend(struct.pack(fmt_lba, lba))
        out.extend(struct.pack(fmt_par, parent_num))
        out.extend(dir_id)
        if len(dir_id) % 2 == 1:
            out.append(0)
    return bytes(out)


def _pad_to_sector(data: bytes) -> bytes:
    rem = len(data) % SECTOR_SIZE
    if len(data) == 0:
        return b"\x00" * SECTOR_SIZE
    return data if rem == 0 else data + (b"\x00" * (SECTOR_SIZE - rem))


def _build_volume_descriptor(
    vd_type: int,
    volume_label: str,
    volume_space_sectors: int,
    path_table_size: int,
    l_path_lba: int,
    m_path_lba: int,
    root_record_34: bytes,
    now_dt: datetime,
    is_joliet: bool = False,
) -> bytes:
    assert len(root_record_34) == 34, f"Root directory record must be 34 bytes, got {len(root_record_34)}"
    buf = bytearray(SECTOR_SIZE)
    buf[0] = vd_type
    buf[1:6] = b"CD001"
    buf[6] = 1
    buf[7] = 0

    if is_joliet:
        buf[8:40] = _encode_joliet_str("HOLOBURN", 32)
        buf[40:72] = _encode_joliet_str(sanitize_volume_label(volume_label), 32)
        buf[88:91] = b"%/E"  # Joliet UCS-2 Level 3
        buf[190:318] = _encode_joliet_str(sanitize_volume_label(volume_label), 128)
        buf[318:446] = _encode_joliet_str("HoloBurn", 128)
        buf[446:574] = _encode_joliet_str("HoloBurn Mixtape", 128)
        buf[574:702] = _encode_joliet_str("HoloBurn M4.1 Hybrid Builder", 128)
        buf[702:739] = _encode_joliet_str("", 37)
        buf[739:776] = _encode_joliet_str("", 37)
        buf[776:813] = _encode_joliet_str("", 37)
    else:
        buf[8:40] = "HOLOBURN".ljust(32, " ").encode("ascii")
        buf[40:72] = _sanitize_iso_volume_id(volume_label)
        buf[190:318] = "HOLOBURN MIXTAPE".ljust(128, " ").encode("ascii")
        buf[318:446] = "HOLOBURN".ljust(128, " ").encode("ascii")
        buf[446:574] = "HOLOBURN MIXTAPE".ljust(128, " ").encode("ascii")
        buf[574:702] = "HOLOBURN M4.1 HYBRID BUILDER".ljust(128, " ").encode("ascii")
        buf[702:739] = b" " * 37
        buf[739:776] = b" " * 37
        buf[776:813] = b" " * 37

    buf[80:88] = _both32(volume_space_sectors)
    buf[120:124] = _both16(1)
    buf[124:128] = _both16(1)
    buf[128:132] = _both16(SECTOR_SIZE)
    buf[132:140] = _both32(path_table_size)
    buf[140:144] = struct.pack("<I", l_path_lba)
    buf[144:148] = struct.pack("<I", 0)
    buf[148:152] = struct.pack(">I", m_path_lba)
    buf[152:156] = struct.pack(">I", 0)
    buf[156:190] = root_record_34

    ts = _vd_datetime(now_dt)
    unspec = b"0" * 16 + b"\x00"
    buf[813:830] = ts
    buf[830:847] = ts
    buf[847:864] = unspec
    buf[864:881] = unspec
    buf[881] = 1
    return bytes(buf)


def _build_vd_terminator() -> bytes:
    buf = bytearray(SECTOR_SIZE)
    buf[0] = 255
    buf[1:6] = b"CD001"
    buf[6] = 1
    return bytes(buf)


@dataclass
class _PlacedFile:
    inp: MixtapeInputFile
    folder: str
    size: int
    iso_name: str  # e.g. "01_TRACK.MP3;1"
    joliet_name: str  # e.g. "01 - Track.mp3;1"
    joliet_display: str  # without ';1'
    extents: list[tuple[int, int]] = field(default_factory=list)  # list of (lba, byte_len)


def _file_extent_chunks(size: int) -> list[int]:
    """The extents of a file (multi-extent from 4 GiB)."""
    if size == 0:
        return [0]
    chunks: list[int] = []
    rem = size
    while rem > 0:
        c = min(rem, MAX_SINGLE_EXTENT_BYTES)
        chunks.append(c)
        rem -= c
    return chunks


def large_file_warning(files: list[dict[str, Any]]) -> str:
    """What to tell the owner about data disc files too large for one extent ("" without any). They are written as
    several (ISO 9660 multi-extent), and macOS 15 shows only the last one, so the file looks cut short there."""
    names = [str(f.get("name") or "") for f in files if int(f.get("size_bytes") or 0) > MAX_SINGLE_EXTENT_BYTES]
    if not names:
        return ""
    one = len(names) == 1
    shown = ", ".join(f"'{n}'" for n in names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return (f"macOS will only read part of {'a file' if one else 'files'} of 4 GiB or more "
            f"(Windows reads {'it' if one else 'them'} fully): {shown}.")


def _new_dir(name: str, path: str, iso_name: str, parent: Optional[dict[str, Any]]) -> dict[str, Any]:
    d: dict[str, Any] = {
        "name": name,  # the Joliet name
        "path": path,  # from the disc root, Joliet names
        "iso_bytes": iso_name.encode("ascii"),
        "jol_bytes": name.encode("utf-16-be"),
        "subdirs": {},  # lower case name -> directory
        "files": [],
        "iso_used": set(), "jol_used": set(), "iso_memo": {}, "jol_memo": {},
    }
    d["parent"] = parent or d
    return d


def _child_dir(parent: dict[str, Any], name: str) -> dict[str, Any]:
    """The folder `name` in `parent`, made if missing. Names that differ only in case are one folder."""
    d = parent["subdirs"].get(name.lower())
    if d is None:
        iso = _sanitize_iso9660_name(name, is_dir=True, used=parent["iso_used"], memo=parent["iso_memo"])
        d = _new_dir(name, f"{parent['path']}/{name}" if parent["path"] else name, iso, parent)
        parent["subdirs"][name.lower()] = d
        parent["jol_used"].add(name.lower())
    return d


def _build_tree(
    inputs: list[MixtapeInputFile], extra_dirs: tuple[str, ...] = ()
) -> tuple[dict[str, Any], list[_PlacedFile], list[dict[str, str]]]:
    """Name every folder and file of the disc: (root directory, files in input order, renamed). `renamed` lists the
    folders and files of a tree whose name on the disc differs from the given one, as paths from the disc root."""
    paths = [clean_tree_path(i.path, i.name) for i in inputs]
    has_tree = any(paths)

    def flat_folder(inp: MixtapeInputFile) -> str:
        return inp.folder if inp.folder in extra_dirs else normalize_folder(inp.folder, inp.name)

    root = _new_dir("", "", "", None)
    renamed: list[dict[str, str]] = []
    # The canonical folders first. Beside a tree, HoloBurn's own guide and playlist join a folder the tree already has
    # in another spelling, rather than making the tree's folder change its name.
    used = set(extra_dirs) | {flat_folder(i) for i, p in zip(inputs, paths) if not p and not (has_tree and i.generated)}
    for folder in MIXTAPE_FOLDERS + tuple(extra_dirs):
        if folder in used:
            _child_dir(root, folder)

    node_of: dict[str, dict[str, Any]] = {}
    changed: set[str] = set()
    for path in paths:
        if not path or path in node_of:
            continue
        node, parts = root, path.split("/")
        for depth, part in enumerate(parts, 1):
            node = _child_dir(node, part)
            given = "/".join(parts[:depth])
            if node["name"] != part and given not in changed:
                changed.add(given)
                renamed.append({"from": given, "to": node["path"]})
        node_of[path] = node

    placed: list[Optional[_PlacedFile]] = [None] * len(inputs)
    order = range(len(inputs))
    if has_tree:  # a clash of names: files without a path keep theirs, then the tree, then HoloBurn's own
        order = sorted(order, key=lambda k: 2 if inputs[k].generated else 1 if paths[k] else 0)
    for k in order:
        inp, path = inputs[k], paths[k]
        node = node_of[path] if path else _child_dir(root, flat_folder(inp))
        iso_base = _sanitize_iso9660_name(inp.name, is_dir=False, used=node["iso_used"], memo=node["iso_memo"])
        if path:
            jol_base = _tree_file_name(inp.name, node["jol_used"], node["jol_memo"])
            if jol_base != inp.name:
                renamed.append({"from": f"{path}/{inp.name}", "to": f"{node['path']}/{jol_base}"})
        else:
            jol_base = _sanitize_joliet_name(inp.name, is_dir=False, used=node["jol_used"], memo=node["jol_memo"])
        pf = _PlacedFile(
            inp=inp,
            folder=node["path"],
            size=inp.resolved_size(),
            iso_name=f"{iso_base};1",
            joliet_name=f"{jol_base};1",
            joliet_display=jol_base,
            extents=list(inp.fixed_extents or []),  # their number sets the size of the directory
        )
        node["files"].append(pf)
        placed[k] = pf
    return root, [pf for pf in placed if pf is not None], renamed


def _breadth_first(root: dict[str, Any], kind: str) -> list[tuple[dict[str, Any], int]]:
    """(directory, parent's number) in path table order (ECMA-119 6.9.1): by level, parent number, then name. `kind` is
    "iso" or "jol": the two file systems sort names differently."""
    out = [(root, 1)]
    i = 0
    while i < len(out):
        out.extend((d, i + 1) for d in sorted(out[i][0]["subdirs"].values(), key=lambda d: d[f"{kind}_bytes"]))
        i += 1
    if len(out) > MAX_DIRECTORIES:
        raise ValueError(f"Too many folders for one disc (more than {MAX_DIRECTORIES:,}).")
    return out


def _directory_bytes(node: dict[str, Any], kind: str, dt_bytes: bytes) -> bytes:
    """A directory's extent. Its length does not depend on any LBA or size in it, so it is measured by building it
    before those are known."""
    lba, size = f"{kind}_lba", f"{kind}_size"

    def record(file_id: bytes, d: dict[str, Any]) -> bytes:
        return _build_dir_record(file_id, d.get(lba, 0), d.get(size, SECTOR_SIZE), dt_bytes, 0x02)

    entries: list[tuple[bytes, list[bytes]]] = [(d[f"{kind}_bytes"], [record(d[f"{kind}_bytes"], d)]) for d in node["subdirs"].values()]
    for pf in node["files"]:
        fb = pf.joliet_name.encode("utf-16-be") if kind == "jol" else pf.iso_name.encode("ascii")
        extents = pf.extents or [(0, c) for c in _file_extent_chunks(pf.size)]
        entries.append((fb, [
            _build_dir_record(fb, at, clen, dt_bytes, 0x80 if i < len(extents) - 1 else 0x00)
            for i, (at, clen) in enumerate(extents)
        ]))
    entries.sort(key=lambda e: e[0])
    recs = [record(b"\x00", node), record(b"\x01", node["parent"])]
    for _, crecs in entries:
        recs.extend(crecs)
    return _pack_directory_sectors(recs)


def _place_directories(root: dict[str, Any], meta_start: int, dt_bytes: bytes) -> dict[str, Any]:
    """Give the path tables and directories their sectors: L and M path tables (ISO 9660, then Joliet), the ISO
    directories, the Joliet directories. "end" is the first sector after them."""
    dirs = {kind: _breadth_first(root, kind) for kind in ("iso", "jol")}
    out: dict[str, Any] = {"dirs": dirs}
    cursor = meta_start
    for kind in ("iso", "jol"):
        table = _build_path_table([(b"\x00", 0, 1)] + [(d[f"{kind}_bytes"], 0, n) for d, n in dirs[kind][1:]], False)
        secs = _sectors_for_bytes(len(table))
        out[f"{kind}_l_lba"], out[f"{kind}_m_lba"] = cursor, cursor + secs
        cursor += 2 * secs
    for kind in ("iso", "jol"):
        for d, _ in dirs[kind]:
            d[f"{kind}_size"] = len(_directory_bytes(d, kind, dt_bytes))
        for d, _ in dirs[kind]:
            d[f"{kind}_lba"] = cursor
            cursor += d[f"{kind}_size"] // SECTOR_SIZE
    out["end"] = cursor
    return out


def _measure_tree(files: list[dict[str, Any]], include_guide: bool) -> tuple[int, list[tuple[str, str, int]], list[dict[str, str]]]:
    """For a disc with a folder tree: its metadata sectors, from the real names (a dry build, with the guide and a
    playlist, so it is never less than the written disc needs), the (folder, name, bytes) of each file as the builder
    passes it to place_mixtape_files, and the names that change."""
    dry = [
        MixtapeInputFile(
            folder=str(f.get("folder") or ""), name=str(f.get("name") or ""), path=str(f.get("path") or ""),
            size_bytes=max(0, int(f.get("size_bytes", 0))),
        )
        for f in files
    ]
    if include_guide:
        dry.append(MixtapeInputFile(folder="Extras", name="HOLOGRAM-GUIDE.txt", size_bytes=4096, generated=True))
    if any(not d.path and normalize_folder(d.folder, d.name) == "Audio" for d in dry):
        dry.append(MixtapeInputFile(folder="Audio", name="playlist.m3u", size_bytes=4096, generated=True))
    root, placed, renamed = _build_tree(dry)
    end = _place_directories(root, 19, _dr_datetime(datetime.now(timezone.utc)))["end"]
    return end, [(pf.folder, pf.inp.name, pf.size) for pf in placed[: len(files)]], renamed


def build_iso_filesystem_plan(
    inputs: list[MixtapeInputFile],
    total_sectors: int,
    volume_label: str = "HOLOBURN_MIXTAPE",
    zone: str = "outer",
    now_dt: Optional[datetime] = None,
    cluster_align: int = 1,
    reserve_tail_sectors: int = 0,
    outer_max_mb: float = 0.0,
    inner_max_mb: float = 0.0,
    meta_start: int = 19,
    first_data_lba: int = 0,
    extra_dirs: tuple[str, ...] = (),
    middle_mm: Optional[float] = None,
    radii: Optional[tuple[float, float]] = None,
    hidden: bool = False,
    share: Optional[float] = None,
) -> dict[str, Any]:
    """Compute exact LBA layout and serialized metadata sectors for ISO-9660 + Joliet. The last
    `reserve_tail_sectors` sectors (the disc ID) are left out of both the data and the hologram band.

    `meta_start`, `first_data_lba` and `extra_dirs` are for DVD-Video (dvd_video.py): path tables and directories start
    at `meta_start`, the inner ring not before `first_data_lba`, and `extra_dirs` are root folders that exist even when
    empty. `middle_mm` and `radii` (the disc's inner and outer radius in mm) are for zone "middle", see middle_ring.

    `hidden` spreads the files with the picture between them, at the places compute_mixtape_layout shows (`share` as
    there; it needs `radii`). `bands` are then the whole areas, and the plan has "file_align": a file owns the rest of its
    last cluster of that many sectors."""
    if total_sectors < 64:
        raise ValueError(f"Target ISO is too small ({total_sectors} sectors)")
    now_dt = now_dt or datetime.now(timezone.utc)
    dt_bytes = _dr_datetime(now_dt)
    zone_norm = normalize_zone(zone)

    root, all_files, renamed = _build_tree(inputs, tuple(extra_dirs))

    # Path tables and directories from LBA 19 (after 0..15 System, 16 PVD, 17 SVD, 18 VDST)
    placed = _place_directories(root, meta_start, dt_bytes)
    meta_sectors = placed["end"]  # LBA 0 .. meta_sectors - 1

    # Align Mixtape data band to 32-sector (64 KiB) RUB cluster boundary on BD-R ISOs
    eff_align = max(1, int(cluster_align))
    if total_sectors >= 6_000_000 and eff_align < 32:
        eff_align = 32
    aligned_meta = _align_up(max(meta_sectors, first_data_lba), eff_align)

    # Which ring each file goes to (the same rule as the shown layout), then the LBAs
    mine = [pf for pf in all_files if not pf.inp.generated and pf.inp.fixed_lba is None]
    entries = [(pf.folder, pf.inp.name, pf.size) for pf in mine]
    rings, problem = place_mixtape_files(entries, zone_norm, outer_max_mb, inner_max_mb)
    if problem:
        raise ValueError(problem)
    extras = _extras_ring(zone_norm, rings, [e[2] for e in entries])
    ring_of = {id(pf): r for pf, r in zip(mine, rings)}
    members: dict[str, list[_PlacedFile]] = {"outer": [], "inner": [], "middle": []}
    for pf in all_files:
        if pf.inp.fixed_lba is None:
            members[ring_of.get(id(pf), extras)].append(pf)
    secs = {r: sum(_sectors_for_bytes(pf.size) for pf in members[r]) for r in members}
    total_data_sectors = sum(secs.values())
    aligned_data = sum(_align_up(n, eff_align) for n in secs.values())
    reserve = max(0, int(reserve_tail_sectors))
    usable_sectors = (total_sectors - reserve) // eff_align * eff_align
    asked_mm = normalize_middle_mm(middle_mm)
    places: Optional[HiddenPlaces] = None
    hidden_info: dict[str, Any] = {}
    if hidden:
        if radii is None:
            raise ValueError("Spreading the files needs the disc's inner and outer radius.")
        if any(pf.inp.fixed_lba is not None for pf in all_files):
            raise ValueError(DVD_PLAYER_HIDDEN)
        share_norm = normalize_share(share)
        if problem := share_problem(share_norm):
            raise ValueError(problem)
        # The metadata as the layout measures it: never less than the real one, and the same without a playlist.
        shown = [{"folder": pf.inp.folder, "name": pf.inp.name, "path": pf.inp.path, "size_bytes": pf.size} for pf in mine]
        aligned_meta = max(aligned_meta, _align_up(_measure_tree(shown, True)[0], eff_align))
        own = [pf for pf in all_files if pf.inp.generated]
        places = place_hidden(
            entries, rings, zone_norm, sum(_align_up(_sectors_for_bytes(pf.size), eff_align) for pf in own) if own else None,
            share_norm, aligned_meta, usable_sectors, total_sectors, radii, eff_align, asked_mm,
        )
        if places.problem:
            raise ValueError(places.problem)
        total_data_sectors = sum(_align_up(_sectors_for_bytes(pf.size), eff_align) for pf in all_files)
        report = _hidden_report(places, entries, share_norm, radii, total_sectors, eff_align)
        hidden_info = {**{k: report[k] for k in ("hidden", "share", "average_share", "soft_edge_mm", "hidden_area")}, "file_align": eff_align}
    elif aligned_meta + aligned_data > usable_sectors:
        overflow = (aligned_meta + aligned_data - usable_sectors) * SECTOR_SIZE
        raise ValueError(
            f"Mixtape files exceed disc capacity by {overflow / (1024 * 1024):.1f} MiB "
            f"(need {aligned_meta + aligned_data:,} sectors, disc has {usable_sectors:,})."
        )

    if places is not None:
        spans = places.areas
    else:
        spans = ring_spans(total_sectors, max(meta_sectors, first_data_lba), secs, reserve, eff_align, asked_mm, radii)
    bands = [
        {"zone": r, "lba_start": a, "lba_end": b, "bytes": sum(pf.size for pf in members[r])}
        for r, (a, b) in spans.items()
    ]
    if spans:
        main = next(iter(spans))  # the outer ring, or the inner one when it is the only one
        data_start_lba = spans[main][0]
        data_end_lba = data_start_lba + secs[main] - 1 if places is None else spans[main][1]
    else:
        data_start_lba = usable_sectors if zone_norm != "inner" else aligned_meta
        data_end_lba = data_start_lba
    holo_start_lba = min(usable_sectors - 1, spans["inner"][1] + 1) if "inner" in spans else aligned_meta
    holo_end_lba = max(holo_start_lba, spans["outer"][0] - 1) if "outer" in spans else usable_sectors - 1
    free = [(holo_start_lba, holo_end_lba)]
    if "middle" in spans:
        free, (holo_start_lba, holo_end_lba) = _free_beside_middle(
            spans["middle"], aligned_meta, usable_sectors - 1, radii, total_sectors
        )
        if asked_mm is None:
            asked_mm = round(lba_to_radius_mm(spans["middle"][0], *radii, total_sectors), 6)

    file_starts: dict[int, int] = {}
    if places is not None:
        file_starts = {id(pf): at for pf, at in zip(mine, places.starts) if at is not None}
        own_lba = places.own_start or 0
        for pf in all_files:
            if pf.inp.generated:
                file_starts[id(pf)] = own_lba
                own_lba += _align_up(_sectors_for_bytes(pf.size), eff_align)
    for ring, pfs in members.items():
        file_lba = spans[ring][0] if ring in spans else data_start_lba
        for pf in pfs:
            pf.extents = []
            file_lba = file_starts.get(id(pf), file_lba)
            if pf.size == 0:
                pf.extents.append((data_start_lba if data_start_lba < total_sectors else meta_sectors, 0))
            else:
                for c in _file_extent_chunks(pf.size):
                    pf.extents.append((file_lba, c))
                    file_lba += _sectors_for_bytes(c)

    for pf in all_files:
        if pf.inp.fixed_lba is not None and not pf.inp.fixed_extents:
            lba, pf.extents = pf.inp.fixed_lba, []
            for c in _file_extent_chunks(pf.size):
                pf.extents.append((lba, c))
                lba += _sectors_for_bytes(c)

    # Serialize the final metadata sectors (LBA 0 .. meta_sectors - 1)
    tables: dict[str, tuple[bytes, bytes]] = {}
    for kind in ("iso", "jol"):
        rows = [(b"\x00", root[f"{kind}_lba"], 1)] + [(d[f"{kind}_bytes"], d[f"{kind}_lba"], n) for d, n in placed["dirs"][kind][1:]]
        tables[kind] = (_build_path_table(rows, False), _build_path_table(rows, True))
    (iso_l_pt, iso_m_pt), (jol_l_pt, jol_m_pt) = tables["iso"], tables["jol"]
    iso_l_pt_lba, iso_m_pt_lba = placed["iso_l_lba"], placed["iso_m_lba"]
    jol_l_pt_lba, jol_m_pt_lba = placed["jol_l_lba"], placed["jol_m_lba"]

    iso_root_rec = _build_dir_record(b"\x00", root["iso_lba"], root["iso_size"], dt_bytes, 0x02)
    jol_root_rec = _build_dir_record(b"\x00", root["jol_lba"], root["jol_size"], dt_bytes, 0x02)

    pvd = _build_volume_descriptor(
        vd_type=1,
        volume_label=volume_label,
        volume_space_sectors=total_sectors,
        path_table_size=len(iso_l_pt),
        l_path_lba=iso_l_pt_lba,
        m_path_lba=iso_m_pt_lba,
        root_record_34=iso_root_rec,
        now_dt=now_dt,
        is_joliet=False,
    )
    svd = _build_volume_descriptor(
        vd_type=2,
        volume_label=volume_label,
        volume_space_sectors=total_sectors,
        path_table_size=len(jol_l_pt),
        l_path_lba=jol_l_pt_lba,
        m_path_lba=jol_m_pt_lba,
        root_record_34=jol_root_rec,
        now_dt=now_dt,
        is_joliet=True,
    )
    vdst = _build_vd_terminator()

    meta_blob = bytearray()
    meta_blob.extend(b"\x00" * (16 * SECTOR_SIZE))  # LBA 0..15 System Area
    meta_blob.extend(pvd)  # LBA 16
    meta_blob.extend(svd)  # LBA 17
    meta_blob.extend(vdst)  # LBA 18
    meta_blob.extend(b"\x00" * ((meta_start - 19) * SECTOR_SIZE))
    meta_blob.extend(_pad_to_sector(iso_l_pt))
    meta_blob.extend(_pad_to_sector(iso_m_pt))
    meta_blob.extend(_pad_to_sector(jol_l_pt))
    meta_blob.extend(_pad_to_sector(jol_m_pt))

    for kind in ("iso", "jol"):
        for d, _ in placed["dirs"][kind]:
            meta_blob.extend(_directory_bytes(d, kind, dt_bytes))

    assert len(meta_blob) == meta_sectors * SECTOR_SIZE, (
        f"Metadata size mismatch: {len(meta_blob)} != {meta_sectors * SECTOR_SIZE}"
    )

    return {
        "volume_label": sanitize_volume_label(volume_label),
        "zone": zone_norm,
        "total_sectors": total_sectors,
        "meta_sectors": meta_sectors,
        "meta_blob": bytes(meta_blob),
        "data_sectors": total_data_sectors,
        "data_start_lba": data_start_lba,
        "data_end_lba": data_end_lba,
        "holo_start_lba": holo_start_lba,
        "holo_end_lba": holo_end_lba,
        "bands": bands,
        "free_bands": [{"lba_start": a, "lba_end": b} for a, b in free],
        **({"middle_mm": asked_mm} if zone_norm == "middle" else {}),
        **hidden_info,
        "reserved_tail_sectors": reserve,
        "placed_files": all_files,
        "folders": [d["name"] for d, _ in placed["dirs"]["jol"][1 : 1 + len(root["subdirs"])]],
        "renamed": renamed,
    }


def verify_iso_with_xorriso(iso_path: Path) -> dict[str, Any]:
    """Run xorriso read-only inspection on a hybrid ISO to confirm ISO-9660 + Joliet integrity."""
    if not shutil.which("xorriso"):
        return {"checked": False, "ok": True, "reason": "xorriso not installed"}
    try:
        # Only the file tree is read, but a slow disk or a very large image can take a while.
        timeout = 60 + iso_path.stat().st_size / (50 * 1024 * 1024)
        proc = subprocess.run(
            ["xorriso", "-indev", str(iso_path), "-find", "/", "-exec", "lsdl"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        entries = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        ok = proc.returncode == 0
        return {
            "checked": True,
            "ok": ok,
            "returncode": proc.returncode,
            "entries": entries,
            "stderr_tail": "\n".join(proc.stderr.splitlines()[-10:]),
        }
    except subprocess.TimeoutExpired:
        # Not a sign of damage: the check just did not finish, so nothing was verified.
        return {"checked": False, "ok": True, "timed_out": True, "reason": "xorriso took too long"}
    except Exception as exc:
        return {"checked": True, "ok": False, "reason": str(exc)}


class MixtapeCancelled(Exception):
    """The job was cancelled while a copy or a splice was running."""


class NotEnoughSpace(OSError):
    """There is not enough free disk space to make a copy of the disc image."""


SWAP_MARGIN_BYTES = 16 * 1024 * 1024  # free space kept on top of a copy of the ISO


def ensure_room_for_copy(size_bytes: int, folder: Path) -> None:
    """Raise NotEnoughSpace unless `folder`'s disk can take `size_bytes` plus a small margin."""
    need = size_bytes + SWAP_MARGIN_BYTES
    free = shutil.disk_usage(folder).free
    if free < need:
        raise NotEnoughSpace(
            f"Not enough free disk space to add the Mixtape safely: it needs {need / (1024 * 1024):.0f} MiB free "
            f"for a working copy and only {free / (1024 * 1024):.0f} MiB is free. The disc image was not changed."
        )


def copy_file_cancellable(
    src: Path,
    dst: Path,
    cancel: Optional[Callable[[], bool]] = None,
    *,
    keep_times: bool = False,
    chunk: int = 64 * 1024 * 1024,
) -> None:
    """Copy `src` to `dst` in chunks, checking `cancel` between them (raises MixtapeCancelled).
    Uses os.copy_file_range where it works (fast, and a reflink on filesystems that have them) and falls
    back to plain read/write. The copy is flushed to disk; a failed, cancelled or short copy leaves no `dst`."""
    try:
        with src.open("rb", buffering=0) as s, dst.open("wb", buffering=0) as d:
            fast = hasattr(os, "copy_file_range")
            while True:
                if cancel is not None and cancel():
                    raise MixtapeCancelled()
                if fast:
                    try:
                        n = os.copy_file_range(s.fileno(), d.fileno(), chunk)
                    except OSError:
                        fast = False
                        continue
                    if n == 0:  # the end, or a filesystem that can't do it and says so this way: read() tells
                        fast = False
                else:
                    buf = s.read(4 * 1024 * 1024)
                    if not buf:
                        break
                    view = memoryview(buf)
                    while view:
                        view = view[os.write(d.fileno(), view):]
            os.fsync(d.fileno())
            want, got = os.fstat(s.fileno()).st_size, os.fstat(d.fileno()).st_size
            if got != want:
                raise OSError(f"The copy of '{src.name}' is incomplete: {got} of {want} bytes")
        with contextlib.suppress(OSError):  # some network filesystems have no modes or times to set
            (shutil.copystat if keep_times else shutil.copymode)(src, dst)
    except BaseException:
        dst.unlink(missing_ok=True)
        raise


def splice_mixtape_into_iso(
    iso_path: Path,
    inputs: list[MixtapeInputFile],
    volume_label: str = "HOLOBURN_MIXTAPE",
    zone: str = "outer",
    preset: str = "dvd-5-120mm",
    presets_dir: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    verify: bool = True,
    cancel: Optional[Callable[[], bool]] = None,
    atomic: bool = False,
    before_swap: Optional[Callable[[], None]] = None,
    json_files: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
    disc_id: Optional[str] = None,
    disc_hint: str = "",
    outer_max_mb: float = 0.0,
    inner_max_mb: float = 0.0,
    build_plan: Optional[Callable[..., dict[str, Any]]] = None,
    previous: Optional[dict[str, Any]] = None,
    middle_mm: Optional[float] = None,
    hidden: bool = False,
    share: Optional[float] = None,
) -> dict[str, Any]:
    """Surgically splice an ISO-9660 + Joliet filesystem into a hologram ISO.

    Only LBA 0..meta_sectors-1 and the allocated file extent LBAs are written; every
    hologram grating sector between them remains 100% untouched.
    `previous`: the mixtape.json of the image when it already holds a Mixtape. Its file system and file sectors are
    filled with zeros first, so no old file can be read back from the new disc.
    `middle_mm`: the start radius of the ring with zone "middle" (None centres it). The manifest keeps it.
    `hidden`: spread the files so that the picture runs through them (see compute_mixtape_layout), `share` is the part of
    the area they take. Refused for a CD, a DVD player disc, a compact Blu-ray image and an image that already holds a
    Mixtape: its files have destroyed the picture under them.

    atomic=False writes straight into `iso_path`. Use it only for an ISO nobody keeps yet (a generate job
    whose output folder is removed again if anything fails): it needs no extra disk space.
    atomic=True is for a finished ISO. The splice goes into a working copy `<name>.iso.part` next to it, which
    is flushed, checked with xorriso (a check that fails or does not finish raises) and only then renamed over the
    original. Until that rename the original is untouched, and any error or cancel removes the copy. It needs the
    ISO's size in free disk space (NotEnoughSpace otherwise). `before_swap` runs right before the rename and may
    raise to stop. `json_files` gets the manifest and returns {file name: document} for the JSON files that describe
    the new ISO: they are written as `<name>.next` before the rename and only renamed after it, and
    finish_interrupted_swap() does that at startup if the server was killed in between.
    `cancel` is checked between chunks and files and raises MixtapeCancelled.
    On a DVD image the last DISC_ID_SECTORS sectors are kept free of files. `disc_id` (an ISO ID, see disc_id.py)
    is written there when the base image's sectors are clear (or already hold an ID record). Images built by HoloBurn
    keep them clear; an older image, or one from another tool, may have picture data there: that is left alone, with a
    warning, and then there is no ID and no label for it (rebuild the disc to get one). It goes into the volume label as
    "HB-<id>", in the working copy before the check and the swap, so a splice of a finished ISO never leaves an ID
    that does not match its label.
    """
    emit = log or (lambda _msg: None)
    if not iso_path.exists():
        raise FileNotFoundError(f"ISO not found: {iso_path}")
    iso_size = iso_path.stat().st_size
    if iso_size < 64 * SECTOR_SIZE or iso_size % SECTOR_SIZE != 0:
        raise ValueError(f"ISO size ({iso_size} bytes) is not a valid multiple of 2048-byte sectors")

    total_sectors = iso_size // SECTOR_SIZE
    geo = disc_geometry_for_preset(preset, presets_dir=presets_dir, iso_total_sectors=total_sectors)
    r_in = float(geo["r_inner_mm"])
    r_out = float(geo["r_outer_mm"])

    is_bdr_geo = geo.get("media_type") == "bdr" or (preset or "").lower().startswith("bdr-") or total_sectors >= 6_000_000
    if is_bdr_geo and normalize_zone(zone) == "middle" and total_sectors < _bd_full_image_sectors(preset, presets_dir):
        raise ValueError(BD_SMALL_MIDDLE_RING)
    if hidden:
        if _cd_preset_geometry((preset or "").strip(), presets_dir) is not None:
            raise ValueError(CD_HIDDEN)
        if is_bdr_geo and total_sectors < _bd_full_image_sectors(preset, presets_dir):
            raise ValueError(BD_SMALL_HIDDEN)
        if previous or _holds_mixtape(iso_path):
            raise ValueError(HIDDEN_OVER_MIXTAPE)
    carries_id = not is_bdr_geo and carries_disc_id(total_sectors)
    if disc_id and carries_id and tail_state(iso_path) == "occupied":
        # The base image's last sectors hold picture data (an image from before the rim reserve, or from another tool):
        # they are not overwritten, so there is no ID (and no label for it).
        emit(f"[warning] No disc ID for {iso_path.name}: the picture reaches the rim, so its last {DISC_ID_SECTORS} sectors are not empty. "
             "Rebuild the disc with the current HoloBurn to give it an ID.")
        disc_id = None
    plan = (build_plan or build_iso_filesystem_plan)(
        inputs=inputs,
        total_sectors=total_sectors,
        volume_label=volume_label_with_id(volume_label, disc_id if carries_id else None),
        zone=zone,
        cluster_align=32 if is_bdr_geo else 1,
        reserve_tail_sectors=DISC_ID_SECTORS if carries_id else 0,
        outer_max_mb=outer_max_mb,
        inner_max_mb=inner_max_mb,
        middle_mm=middle_mm,
        radii=(r_in, r_out),
        **({"hidden": True, "share": share} if hidden else {}),
    )

    for band in plan["free_bands"]:
        band["start_mm"] = round(lba_to_radius_mm(band["lba_start"], r_in, r_out, total_sectors), 2)
        band["end_mm"] = round(lba_to_radius_mm(band["lba_end"] + 1, r_in, r_out, total_sectors), 2)
    for band in plan["bands"]:
        band["r0_mm"] = round(lba_to_radius_mm(band["lba_start"], r_in, r_out, total_sectors), 2)
        band["r1_mm"] = round(lba_to_radius_mm(band["lba_end"] + 1, r_in, r_out, total_sectors), 2)
    if plan["bands"]:
        main = plan["bands"][0]
        data_r0, data_r1 = main["r0_mm"], main["r1_mm"]
    else:
        data_r0 = data_r1 = lba_to_radius_mm(plan["data_start_lba"], r_in, r_out, total_sectors)
    holo_r0 = lba_to_radius_mm(plan["holo_start_lba"], r_in, r_out, total_sectors)
    holo_r1 = lba_to_radius_mm(plan["holo_end_lba"] + 1, r_in, r_out, total_sectors)

    if renamed := plan.get("renamed"):
        emit(
            f"[warning] {len(renamed)} name(s) of the folder tree had to change, so a program looking for them may fail: "
            + ", ".join(f"'{r['from']}' -> '{r['to']}'" for r in renamed[:5]) + (" ..." if len(renamed) > 5 else "")
        )
    if build_plan is None and (large := large_file_warning([{"name": pf.joliet_display, "size_bytes": pf.size} for pf in plan["placed_files"]])):
        emit(f"[warning] {large}")
    total_data_bytes = sum(pf.size for pf in plan["placed_files"])
    emit(
        f"[mixtape] Splicing {len(plan['placed_files'])} file(s) ({total_data_bytes / (1024 * 1024):.2f} MiB) "
        "into "
        + " and ".join(
            f"{b['zone']} ring ({b['r0_mm']:.2f}–{b['r1_mm']:.2f} mm, LBA {b['lba_start']:,}..{b['lba_end']:,})" for b in plan["bands"]
        )
        + "..."
    )
    emit(
        f"[mixtape] Metadata header: {plan['meta_sectors']} sectors at LBA 0..{plan['meta_sectors'] - 1} "
        f"(<0.005 mm at inner hub). Hologram band preserved: {holo_r0:.2f}–{holo_r1:.2f} mm."
    )

    if plan.get("hidden"):
        emit(
            f"[mixtape] The picture runs through the files: they take {plan['average_share'] * 100:.0f} % of the area, "
            "and nothing is written between them."
        )

    manifest_files: list[dict[str, Any]] = []
    target = iso_path
    part: Optional[Path] = None
    if atomic:
        part = iso_path.with_name(iso_path.name + ".part")
        ensure_room_for_copy(iso_size, iso_path.parent)
        emit(f"[mixtape] Copying '{iso_path.name}' to a working copy (the disc image stays unchanged until the end)...")
        copy_file_cancellable(iso_path, part, cancel)
        target = part
    try:
        _wipe_old_mixtape(target, previous, total_sectors, emit, cancel)
        _write_plan(target, plan, manifest_files, emit, cancel)
        stamped_id: Optional[str] = None
        if disc_id and carries_id:
            if stamp_iso(target, disc_id, disc_hint, warn=lambda m: emit(f"[warning] {m}")):
                stamped_id = disc_id
        elif disc_id:
            emit("[mixtape] A Blu-ray image gets no disc ID in its last sectors (its bytes are shuffled on the disc).")
        verify_res = verify_iso_with_xorriso(target) if verify else {"checked": False, "ok": True}
        if verify_res.get("checked"):
            if verify_res.get("ok"):
                emit(f"[mixtape] Verified ISO-9660 + Joliet filesystem with xorriso ({len(manifest_files)} files, 0 errors).")
            else:
                emit(f"[mixtape] Warning: xorriso verification returned code {verify_res.get('returncode')}: {verify_res.get('stderr_tail') or verify_res.get('reason')}")
                if atomic:
                    raise RuntimeError("The new disc filesystem failed the xorriso check. The disc image was not changed.")
        elif verify_res.get("timed_out"):
            if atomic:  # the original is still fine, so there is no reason to swap in an unchecked copy
                raise RuntimeError("The xorriso check of the new disc filesystem did not finish in time. The disc image was not changed.")
            emit("[mixtape] Note: the xorriso check took too long and was skipped.")
        manifest = _manifest(plan, geo, iso_size, total_sectors, total_data_bytes, manifest_files, data_r0, data_r1, holo_r0, holo_r1, verify_res)
        manifest["disc_id"] = stamped_id
        if part is None:
            return manifest
        if part.stat().st_size != iso_size:
            raise RuntimeError("The working copy has the wrong size. The disc image was not changed.")
        if cancel is not None and cancel():
            raise MixtapeCancelled()
        _write_next_json(iso_path.parent, json_files(manifest) if json_files else {})
        if before_swap is not None:
            before_swap()
        os.replace(part, iso_path)
    except BaseException:
        if part is not None:
            _drop_next_json(iso_path.parent)  # before the copy: see finish_interrupted_swap
            part.unlink(missing_ok=True)
        raise

    # The new ISO is in place. Nothing from here on may make the job look failed.
    try:
        _fsync_dir(iso_path.parent)
        _finish_next_json(iso_path.parent)
    except OSError as exc:
        emit(f"[warning] The disc image is updated, but its details could not be saved ({exc}). They will be when HoloBurn restarts.")
    return manifest


# The JSON files that go with a swapped ISO wait next to it under this suffix until the swap has happened.
NEXT = ".next"


def _next_json(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.json" + NEXT))


def _drop_next_json(folder: Path) -> None:
    for p in _next_json(folder):
        p.unlink(missing_ok=True)


def _write_next_json(folder: Path, docs: dict[str, Any]) -> None:
    _drop_next_json(folder)
    for name, doc in docs.items():
        with (folder / (name + NEXT)).open("w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
    _fsync_dir(folder)


def _finish_next_json(folder: Path) -> None:
    for p in _next_json(folder):
        os.replace(p, p.with_name(p.name[: -len(NEXT)]))
    _fsync_dir(folder)


def finish_interrupted_swap(folder: Path) -> None:
    """Clean up one output folder after the server was stopped during an atomic splice (or a generate). While a
    `*.iso.part` is there the ISO was not swapped: that file and any prepared JSON are dropped. Without one, prepared
    JSON files belong to the ISO that is already in place, so they are put in place too."""
    parts = list(folder.glob("*.iso.part"))
    if parts:
        _drop_next_json(folder)  # first, so that being stopped again here can't make them look like a finished swap
        for p in parts:
            p.unlink(missing_ok=True)
            p.with_name(p.name + ".json").unlink(missing_ok=True)  # the engine sidecar of a CD rebuilt beside its ISO
    else:
        _finish_next_json(folder)


def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _holds_mixtape(iso_path: Path) -> bool:
    """Whether the image has a file system of ours: a picture alone has no Joliet descriptor."""
    with iso_path.open("rb") as f:
        f.seek(17 * SECTOR_SIZE)
        return f.read(6) == b"\x02CD001"


def _wipe_old_mixtape(
    iso_path: Path,
    previous: Optional[dict[str, Any]],
    total_sectors: int,
    emit: Callable[[str], None],
    cancel: Optional[Callable[[], bool]],
) -> None:
    """Zero the file system and the files of the Mixtape that `previous` (its mixtape.json) describes. The end of the
    image (the disc ID) is never part of them."""
    if not previous:
        return
    spans = [(0, int(previous.get("metadata_sectors") or 0))]
    for f in previous.get("files") or []:
        spans += [(int(a), int(n)) for a, n in f.get("extents") or [(f["start_lba"], f["sectors"])]]
    emit("[mixtape] Clearing the old Mixtape from the image...")
    if previous.get("hidden"):
        emit("[warning] The picture ran through the old files. Where they were it now has thin dark rings; generate the disc again to get rid of them.")
    blank = b"\x00" * (512 * SECTOR_SIZE)
    with iso_path.open("r+b") as iso_f:
        for lba, sectors in spans:
            left = max(0, min(sectors, total_sectors - lba)) if lba >= 0 else 0
            iso_f.seek(max(0, lba) * SECTOR_SIZE)
            while left:
                if cancel is not None and cancel():
                    raise MixtapeCancelled()
                n = min(left, 512)
                iso_f.write(blank[: n * SECTOR_SIZE])
                left -= n
        iso_f.flush()
        os.fsync(iso_f.fileno())


def _write_pieces(iso_f: Any, extents: list[tuple[int, int]], done: int, data: bytes) -> None:
    """Write `data`, the bytes of a split file from byte `done` on, into the file's pieces."""
    first, view = 0, memoryview(data)
    for lba, length in extents:
        if view and done < first + length:
            n = min(len(view), first + length - done)
            iso_f.seek(lba * SECTOR_SIZE + done - first)
            iso_f.write(view[:n])
            done, view = done + n, view[n:]
        first += length


def _write_plan(
    iso_path: Path,
    plan: dict[str, Any],
    manifest_files: list[dict[str, Any]],
    emit: Callable[[str], None],
    cancel: Optional[Callable[[], bool]],
) -> None:
    def stop_if_cancelled() -> None:
        if cancel is not None and cancel():
            raise MixtapeCancelled()

    with iso_path.open("r+b") as iso_f:
        # 1. Write ISO-9660 + Joliet metadata header (LBA 0..meta_sectors-1)
        iso_f.seek(0)
        iso_f.write(plan["meta_blob"])
        for lba, blob in plan.get("extra_blocks", {}).items():  # metadata away from the start (UDF's second anchor)
            iso_f.seek(lba * SECTOR_SIZE)
            iso_f.write(blob)

        # 2. Stream each file into its allocated LBA extents
        chunk_buf_size = 4 * 1024 * 1024
        file_align = plan.get("file_align", 1)  # hidden files own their last cluster on a Blu-ray
        log_every = 100 if len(plan["placed_files"]) > 500 else 5
        for idx, pf in enumerate(plan["placed_files"], 1):
            stop_if_cancelled()
            start_lba = pf.extents[0][0]
            if pf.size > 0:
                iso_f.seek(start_lba * SECTOR_SIZE)
                written = 0
                if pf.inp.inline_bytes is not None:
                    if pf.inp.fixed_extents:
                        _write_pieces(iso_f, pf.extents, 0, pf.inp.inline_bytes)
                    else:
                        iso_f.write(pf.inp.inline_bytes)
                    written = len(pf.inp.inline_bytes)
                elif pf.inp.open_data is not None or pf.inp.source_path is not None:
                    with pf.inp.open_data() if pf.inp.open_data is not None else pf.inp.source_path.open("rb") as src:
                        while True:
                            stop_if_cancelled()
                            chunk = src.read(chunk_buf_size)
                            if not chunk:
                                break
                            if pf.inp.fixed_extents:
                                _write_pieces(iso_f, pf.extents, written, chunk)
                            else:
                                iso_f.write(chunk)
                            written += len(chunk)
                else:
                    raise ValueError(f"Mixtape file '{pf.joliet_display}' has no data source")
                if written != pf.size:
                    raise IOError(f"Short read while writing '{pf.joliet_display}': {written} != {pf.size}")
                rem = written % (SECTOR_SIZE * file_align)
                if rem:
                    iso_f.write(b"\x00" * (SECTOR_SIZE * file_align - rem))

            sec_cnt = _align_up(_sectors_for_bytes(pf.size), file_align)
            manifest_files.append(
                {
                    "id": pf.inp.file_id,
                    "folder": pf.folder,
                    "name": pf.joliet_display,
                    "iso_name": pf.iso_name.removesuffix(";1"),
                    "path": f"/{pf.folder}/{pf.joliet_display}",
                    "size_bytes": pf.size,
                    "start_lba": start_lba,
                    "sectors": sec_cnt,
                    **({"extents": [[lba, _align_up(_sectors_for_bytes(n), file_align)] for lba, n in pf.extents]} if pf.inp.fixed_extents else {}),
                }
            )
            if idx == len(plan["placed_files"]) or idx % log_every == 0:
                emit(f"[mixtape] Wrote {idx}/{len(plan['placed_files'])}: /{pf.folder}/{pf.joliet_display} ({pf.size:,} B @ LBA {start_lba:,})")

        iso_f.flush()
        os.fsync(iso_f.fileno())


def _manifest(plan, geo, iso_size, total_sectors, total_data_bytes, manifest_files, data_r0, data_r1, holo_r0, holo_r1, verify_res) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "volume_label": plan["volume_label"],
        "zone": plan["zone"],
        "preset": geo["preset"],
        "total_sectors": total_sectors,
        "total_bytes": iso_size,
        "metadata_sectors": plan["meta_sectors"],
        "data_sectors": plan["data_sectors"],
        "data_bytes": total_data_bytes,
        "file_count": len(manifest_files),
        "folders": plan["folders"],
        "data_lba_range": [plan["data_start_lba"], plan["data_end_lba"]],
        "holo_lba_range": [plan["holo_start_lba"], plan["holo_end_lba"]],
        "reserved_tail_sectors": plan.get("reserved_tail_sectors", 0),
        "data_band_mm": [round(data_r0, 2), round(data_r1, 2)],
        "holo_band_mm": [round(holo_r0, 2), round(holo_r1, 2)],
        "bands": plan["bands"],
        "free_bands": plan["free_bands"],  # everything the picture keeps; holo_* is the widest of them
        **({"middle_mm": plan["middle_mm"]} if "middle_mm" in plan else {}),  # the start radius that gives this ring again
        **{k: plan[k] for k in ("hidden", "share", "average_share", "soft_edge_mm", "hidden_area") if k in plan},
        "files": manifest_files,
        "renamed": plan.get("renamed", []),  # files and folders of a tree whose name had to change
        "verified": bool(verify_res.get("ok")) and not verify_res.get("timed_out"),
        "created_at": time.time(),
    }


def build_default_guide_text(
    volume_label: str,
    zone: str,
    key_text: str = "",
    hologram_name: str = "",
) -> bytes:
    """Create a helpful /Extras/HOLOGRAM-GUIDE.txt bundled onto hybrid Mixtape discs."""
    lines = [
        "================================================================",
        f"  HOLOBURN — HYBRID MIXTAPE + HOLOGRAM DISC",
        "================================================================",
        f"Disc Volume : {volume_label}",
    ]
    if hologram_name:
        lines.append(f"Hologram    : {hologram_name}")
    lines += [
        f"Data Layout : ISO-9660 + Joliet in the {'INNER and OUTER radial rings' if zone == 'both' else zone.upper() + ' radial ring'}",
        "",
        "This disc is a hybrid optical disc: it plays and mounts like a",
        "standard DVD-ROM on Windows, macOS, and Linux, while the",
        "remaining surface carries a laser-etched diffraction hologram.",
        "",
    ]
    if key_text and key_text.strip():
        lines += [
            "--- HOLOGRAM VIEWING INSTRUCTIONS ---",
            key_text.strip(),
            "",
        ]
    else:
        lines += [
            "HOW TO VIEW THE HOLOGRAM:",
            "1. Hold the shiny data side of the disc upright in front of you.",
            "2. Use a single small point light (phone flashlight or bare LED)",
            "   in a dim room, about 40 cm away and slightly off to one side.",
            "3. Tilt slowly until the 3D hologram or tilt artwork lights up.",
            "",
        ]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")
