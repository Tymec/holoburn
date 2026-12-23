"""Reads the preset files in the presets folder and says what is in them, for any kind of disc.

`holostudio3d presets` lists only the DVD presets (`dvdPresets`) and prints a "Skipped ..." line for a DVD preset it
cannot use. It ignores `bluRayPresets` and `cdPresets`, flat BD-R files and measured DVD exports. This module covers those, and turns the
engine's own complaints into a list of problems so a bad preset never disappears without a word.

A preset file is one of:
  - schema 4: {"dvdPresets": [...], "bluRayPresets": [...], "cdPresets": [...]}
  - flat: one preset as the whole file, with "mediaType" ("bdr" or "cd")
  - measured DVD export (discprobe disexport): {"preset": {...}, "fit": ..., "source": ...}; its id is the file name
The disc type never blocks anything. CD entries are usable (2D pictures only: the build side refuses holograms).
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Optional

try:
    from bluray import SECTORS_PER_LAYER, TRACK_PITCH_UM
    from dvd_geometry import is_reserve_preset
except ImportError:  # imported as app.preset_files
    from app.bluray import SECTORS_PER_LAYER, TRACK_PITCH_UM
    from app.dvd_geometry import is_reserve_preset

BD_TYPES = ("bdr", "bd-r", "bluray", "blu-ray", "bd-re", "bdre")
CD_TYPES = ("cd", "cd-r", "cdr", "cd-rw")
_KIND_KEYS = {"dvd": "dvdPresets", "bdr": "bluRayPresets", "cd": "cdPresets"}


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None  # JSON files can hold 1e999 or NaN; the preset list cannot be sent with one


def entry_problem(entry: Any, kind: str) -> Optional[str]:
    """Why a preset entry cannot be used, in plain words, or None when it is fine. DVD and CD entries need the
    geometry; a BD-R entry may leave a field out (the BD-R defaults fill it) but not give a wrong one."""
    if not isinstance(entry, dict):
        return "the preset is not an object"
    if not str(entry.get("id") or "").strip():
        return "missing id"
    strict = kind != "bdr"
    keys = ("innerRadiusMm", "outerRadiusMm", "trackPitchUm") if kind == "cd" else ("innerRadiusMm", "outerRadiusMm", "totalSectors", "trackPitchUm")
    for key in keys:
        if key not in entry or entry[key] in (None, ""):
            if strict and key != "trackPitchUm":
                return f"missing {key}"
            continue
        n = _num(entry[key])
        if n is None or n <= 0:
            return f"{key} must be a positive number"
    if kind == "cd":
        # upstream's key is `sectors`; `totalSectors` is accepted too
        key = "sectors" if entry.get("sectors") not in (None, "") else "totalSectors"
        if entry.get(key) in (None, ""):
            return "missing sectors"
        n = _num(entry[key])
        if n is None or n <= 0:
            return f"{key} must be a positive number"
        v = entry.get("linearVelocityMmPerSecond")
        if v not in (None, "") and ((_num(v) or 0) <= 0):
            return "linearVelocityMmPerSecond must be a positive number"
        for k in ("pitchLinear", "pitchQuadratic", "pitchCubic"):
            if entry.get(k) not in (None, "") and _num(entry[k]) is None:
                return f"{k} must be a number"
    inner, outer = _num(entry.get("innerRadiusMm")), _num(entry.get("outerRadiusMm"))
    if inner is not None and outer is not None and inner >= outer:
        return "innerRadiusMm must be smaller than outerRadiusMm"
    return None


def _flat_kind(doc: dict[str, Any]) -> str:
    mt = str(doc.get("mediaType") or doc.get("media_type") or doc.get("format") or "").lower()
    if mt in BD_TYPES:
        return "bdr"
    if mt in CD_TYPES:
        return "cd"
    return ""


def _listing(kind: str, stem: str, entry: dict[str, Any], flat: bool) -> dict[str, Any]:
    pid = str(entry.get("id") or stem)
    out: dict[str, Any] = {
        "id": stem if flat else f"file:{stem}:{pid}",
        "name": str(entry.get("displayName") or entry.get("name") or pid),
        "media_type": kind,
        "track_pitch_um": _num(entry.get("trackPitchUm") or entry.get("track_pitch_um")) or {"bdr": TRACK_PITCH_UM, "dvd": 0.74}.get(kind, 1.6),
    }
    if kind == "bdr":
        out["total_sectors"] = int(_num(entry.get("totalSectors") or entry.get("total_sectors")) or SECTORS_PER_LAYER)
    else:
        sectors = _num(entry.get("sectors")) or _num(entry.get("totalSectors")) or _num(entry.get("total_sectors"))
        out["total_sectors"] = int(sectors) if sectors else 0
    if kind == "cd":
        r0, r1 = _num(entry.get("innerRadiusMm")), _num(entry.get("outerRadiusMm"))
        if r0 is not None and r1 is not None and 0 < r0 < r1:
            out["inner_radius_mm"], out["outer_radius_mm"] = r0, r1  # the client draws the CD band with them
    out["usable"] = True
    return out


def scan_document(doc: Any, stem: str, filename: str) -> dict[str, Any]:
    """What one parsed preset file holds: `usable` (counts per kind, the entries each kind can use), `listed`
    (what the engine does not list: BD-R and CD entries and a measured DVD export), `dvd_ids` (the ids the engine
    prints for this file's DVD entries), and `problems` (file, id, reason)."""
    usable = {"dvd": 0, "bdr": 0, "cd": 0}
    listed: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []
    dvd_ids: list[str] = []

    def bad(pid: Optional[str], reason: str, kind: str = "") -> None:
        problems.append({"file": filename, "id": pid, "kind": kind, "reason": reason})

    if not isinstance(doc, dict):
        bad(None, "the file is not a JSON object")
        return {"usable": usable, "listed": listed, "dvd_ids": dvd_ids, "problems": problems}
    found_any = False
    if not any(k in doc for k in _KIND_KEYS.values()) and isinstance(doc.get("preset"), dict) and doc["preset"].get("totalSectors"):
        # a measured DVD export ({preset, fit, source}): dvd_geometry reads it by its file name
        found_any = True
        entry = dict(doc["preset"], id=stem)
        reason = entry_problem(entry, "dvd")
        if reason:
            bad(stem, reason, "dvd")
        else:
            usable["dvd"] += 1
            # discprobe gives every export the same name, so the file name tells them apart (a rename adds "name")
            entry.pop("displayName", None)
            entry["name"] = doc.get("name") or stem
            listed.append(_listing("dvd", stem, entry, True))
    for kind, key in _KIND_KEYS.items():
        items = doc.get(key)
        if items is None:
            continue
        found_any = True
        if not isinstance(items, list):
            bad(None, f"{key} must be a list", kind)
            continue
        for item in items:
            reason = entry_problem(item, kind)
            if reason:
                bad(str(item.get("id")) if isinstance(item, dict) and item.get("id") else None, reason, kind)
                continue
            usable[kind] += 1
            if kind == "dvd":
                dvd_ids.append(f"file:{stem}:{item['id']}")
            else:
                listed.append(_listing(kind, stem, item, False))
    if not found_any:
        kind = _flat_kind(doc)
        if kind:
            found_any = True
            entry = dict(doc, id=doc.get("id") or stem)
            reason = entry_problem(entry, kind)
            if kind == "bdr" and not reason:
                try:  # same test list_flat_bdr_presets uses
                    pitch = float(doc.get("trackPitchUm") or doc.get("track_pitch_um") or TRACK_PITCH_UM)
                    int(doc.get("totalSectors") or doc.get("total_sectors") or SECTORS_PER_LAYER)
                    if not math.isfinite(pitch):
                        raise ValueError
                except (TypeError, ValueError, OverflowError):
                    reason = "trackPitchUm or totalSectors is not a number"
            if reason:
                bad(stem, reason, kind)
            else:
                usable[kind] += 1
                if kind == "cd":  # a flat BD-R file is listed by list_flat_bdr_presets
                    listed.append(_listing(kind, stem, entry, True))
    if not found_any:
        bad(None, "no presets found: expected dvdPresets, bluRayPresets or cdPresets, or a flat BD-R or CD preset with mediaType")
    return {"usable": usable, "listed": listed, "dvd_ids": dvd_ids, "problems": problems}


def scan_text(text: str, stem: str, filename: str) -> dict[str, Any]:
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError) as exc:  # RecursionError: nested too deep
        return {"usable": {"dvd": 0, "bdr": 0, "cd": 0}, "listed": [], "dvd_ids": [], "problems": [{"file": filename, "id": None, "kind": "", "reason": f"the file is not valid JSON ({exc})"}]}
    return scan_document(doc, stem, filename)


def scan_dir(presets_dir: Optional[Path]) -> dict[str, Any]:
    """Scan every preset file: {"listed": [...what the engine does not list...], "dvd_ids": [...], "problems": [...]}."""
    listed: list[dict[str, Any]] = []
    dvd_ids: list[str] = []
    problems: list[dict[str, Any]] = []
    if not presets_dir or not presets_dir.is_dir():
        return {"listed": listed, "dvd_ids": dvd_ids, "problems": problems}
    for path in sorted(presets_dir.glob("*.json")):
        if is_reserve_preset(path.stem):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append({"file": path.name, "id": None, "kind": "", "reason": f"the file cannot be read ({exc.strerror or exc})"})
            continue
        res = scan_text(text, path.stem, path.name)
        listed.extend(res["listed"])
        dvd_ids.extend(res["dvd_ids"])
        problems.extend(res["problems"])
    return {"listed": listed, "dvd_ids": dvd_ids, "problems": problems}


def split_engine_line(line: str, dvd_ids: list[str]) -> Optional[tuple[str, str]]:
    """(id, name) of one line of `holostudio3d presets`, or None for a line that is not a preset. The engine pads the
    id to 33 characters, so a longer id has only one space before the name; those ids all start with `file:`."""
    for pid in sorted(dvd_ids, key=len, reverse=True):
        if line.startswith(pid + " ") and line[len(pid):].strip():
            return pid, line[len(pid):].strip()
    parts = line.split(None, 1) if line.startswith("file:") else re.split(r"\s{2,}", line, maxsplit=1)
    return (parts[0], parts[1].strip()) if len(parts) == 2 else None


_SKIPPED = re.compile(r"Skipped \d+ of the presets in (?P<file>\S+?) that HoloStudio3D can't use \((?P<items>.*?)\)\.")
_UNREADABLE = re.compile(r"Couldn't read the preset file (?P<file>\S+) \((?P<why>.*?)\)(?=\.?\s*(?:Skipped |Couldn't |$))")


def engine_problems(text: str) -> list[dict[str, Any]]:
    """The problems `holostudio3d presets` printed, as {file, id, kind, reason}."""
    out: list[dict[str, Any]] = []
    for m in _SKIPPED.finditer(text or ""):
        for item in m.group("items").split(";"):
            item = item.strip()
            if not item:
                continue
            pid, sep, reason = item.partition(": ")
            if not sep:
                pid, reason = "", item
            out.append({"file": m.group("file"), "id": pid.strip() or None, "kind": "dvd", "reason": reason.strip()})
    for m in _UNREADABLE.finditer(text or ""):
        out.append({"file": m.group("file"), "id": None, "kind": "", "reason": f"the file cannot be read ({m.group('why').strip()})"})
    return out


def merge_problems(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One list, the first report of a (file, id) kept. A file-level report for a file hides nothing else."""
    seen: set[tuple[str, Optional[str]]] = set()
    out: list[dict[str, Any]] = []
    for group in groups:
        for p in group:
            key = (p["file"], p.get("id"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"file": p["file"], "id": p.get("id"), "reason": p["reason"], "kind": p.get("kind", "")})
    return out


def file_entry(preset_id: str, presets_dir: Optional[Path], kind: str = "bdr") -> Optional[dict[str, Any]]:
    """The raw entry for an id like `file:<stem>:<id>` from a schema-4 file's bluRayPresets/cdPresets, or None."""
    pid = preset_id or ""
    if not pid.startswith("file:") or not presets_dir:
        return None
    _, _, rest = pid.partition(":")
    stem, _, eid = rest.partition(":")
    if not stem or not eid or "/" in stem or "\\" in stem or stem.startswith("."):
        return None
    path = presets_dir / f"{stem}.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = doc.get(_KIND_KEYS[kind]) if isinstance(doc, dict) else None
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and str(item.get("id")) == eid and entry_problem(item, kind) is None:
            return item
    return None
