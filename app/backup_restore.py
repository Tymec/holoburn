"""Reads an uploaded backup zip (Settings > Data & Backup > Download Backup). Nothing is unpacked to the disk: each known
file is read into memory, up to a limit, and any other file is ignored. The server checks the content and writes it."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Optional

try:
    import preset_files
    from dvd_geometry import is_reserve_preset
except ImportError:  # imported as app.backup_restore
    from app import preset_files
    from app.dvd_geometry import is_reserve_preset

MAX_ENTRIES = 5000
MAX_FILE = 20_000_000  # bytes of one file, unpacked
MAX_TOTAL = 100_000_000
PRESET_STEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")


class BadBackup(ValueError):
    """Why this file cannot be restored, in plain words."""


@dataclass
class Backup:
    settings: Optional[dict[str, Any]] = None
    batches: Optional[bytes] = None
    preset_meta: dict[str, Any] = field(default_factory=dict)
    presets: dict[str, bytes] = field(default_factory=dict)  # name without .json -> the file
    skipped: list[dict[str, str]] = field(default_factory=list)  # {file, reason}


def _json_object(raw: bytes, name: str) -> dict[str, Any]:
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict):
        raise BadBackup(f"{name} in this backup is damaged.")
    return doc


def _preset_problem(stem: str, raw: bytes, builtin_ids: Any) -> str:
    if not PRESET_STEM.fullmatch(stem) or ".." in stem:
        return "the file name is not a preset name"
    if stem.lower() in builtin_ids:
        return "a built-in preset has this name"
    try:
        scan = preset_files.scan_text(raw.decode("utf-8-sig"), stem, f"{stem}.json")
    except (UnicodeDecodeError, RecursionError):
        return "it is not a text file"
    if not any(scan["usable"].values()):
        return "; ".join(p["reason"] for p in scan["problems"]) or "it holds no preset"
    return ""


def read(file: BinaryIO, builtin_ids: Any = ()) -> Backup:
    out = Backup()
    try:
        with zipfile.ZipFile(file) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ENTRIES:
                raise BadBackup("This .zip holds too many files to be a HoloBurn backup.")
            total = 0

            def content(info: zipfile.ZipInfo) -> bytes:
                nonlocal total
                room = min(MAX_FILE, MAX_TOTAL - total)
                with zf.open(info) as f:
                    raw = f.read(room + 1)  # the size a zip states can be a lie
                if len(raw) > room:
                    raise BadBackup(f"{info.filename} in this backup is too big.")
                total += len(raw)
                return raw

            for info in infos:
                name = info.filename
                if name == "settings.json":
                    out.settings = _json_object(content(info), name)
                elif name == "preset_meta.json":
                    out.preset_meta = _json_object(content(info), name)
                elif name == "batches.json":
                    out.batches = content(info)
                elif name.startswith("presets/") and name.endswith(".json"):
                    stem = name[len("presets/"):-len(".json")]
                    if is_reserve_preset(stem):
                        continue  # made again when needed
                    raw = content(info)
                    problem = _preset_problem(stem, raw, builtin_ids)
                    if problem:
                        out.skipped.append({"file": name[len("presets/"):], "reason": problem})
                    else:
                        out.presets[stem] = raw
    except BadBackup:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, OSError, ValueError) as exc:
        raise BadBackup("This is not a readable .zip file. Pick a file made with Download Backup.") from exc
    if out.settings is None and out.batches is None and not out.presets and not out.skipped:
        raise BadBackup("This .zip is not a HoloBurn backup: it holds no settings, batches or presets.")
    return out
