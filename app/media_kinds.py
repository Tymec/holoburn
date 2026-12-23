"""The kinds of blank disc HoloBurn knows, and what is decided from them. No FastAPI imports: the REST validators, the
MCP enums, the batch code and the tests all import the same constants, so they cannot drift apart.

A CD takes 2D pictures only (2D Art, Zoetrope). The disc type never blocks a burn: `refuse_2d_only` is about what can be
built for a kind (a hologram needs a track pitch finer than a CD's 1.6 um), not about which disc may be used.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

MEDIA_KINDS = ("dvd", "bdr", "cd")
MEDIA_LABEL = {"dvd": "DVD", "bdr": "BD-R", "cd": "CD"}
HOLOGRAPHIC_KINDS = ("dvd", "bdr")

CD_TRACK_PITCH_UM = 1.6
CD_ONE_X_KBS = 176  # same as tray_caps.ONE_X_KBS["cd"]; xorriso counts CD speed in 176.4 kB/s steps
CD_IMAGE_OUTER_MM = 57.5  # cd-generate's --outer default: the picture square maps to a disc of this radius
CD_DEFAULT_VELOCITY_MM_S = 1200.0
CD_BUILTIN_FILE = Path(__file__).resolve().parent / "presets" / "cd-builtin.json"
CD_DEFAULT_PRESET = "cd-80"
CD_SHORT_PRESET = "cd-74"
CD_SHORT_BELOW_SECTORS = 345_000  # a blank with less ATIP capacity than this is a 74 minute disc

REFUSE_2D_ONLY_TEXT = (
    "3D Hologram, Tilt and Test Discs need a DVD or BD-R: a CD's 1.6 µm track pitch is too coarse for holographic views. "
    "Use 2D Art or Zoetrope for CD."
)


class MediaKindRefused(ValueError):
    """The one error for 'this needs a holographic kind'. server.py turns it into the 400."""


def refuse_2d_only(kind: str, what: str = "") -> None:
    """Raise for a kind that cannot take a holographic build (CD). `what` names the generator for the log, not the text."""
    if kind not in HOLOGRAPHIC_KINDS:
        raise MediaKindRefused(REFUSE_2D_ONLY_TEXT)


@lru_cache(maxsize=1)
def builtin_cd_presets() -> tuple[dict[str, Any], ...]:
    """The CD presets that ship with HoloBurn (upstream's cdPresets), as raw entries."""
    try:
        doc = json.loads(CD_BUILTIN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    items = doc.get("cdPresets") if isinstance(doc, dict) else None
    return tuple(i for i in (items if isinstance(items, list) else []) if isinstance(i, dict) and i.get("id"))


def builtin_cd_ids() -> set[str]:
    return {str(p["id"]).lower() for p in builtin_cd_presets()}


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def cd_entry_sectors(entry: dict[str, Any]) -> Optional[int]:
    """The sector count of a CD preset entry: upstream's `sectors`, else `totalSectors`."""
    n = _num(entry.get("sectors") if entry.get("sectors") not in (None, "") else entry.get("totalSectors"))
    return int(n) if n and n > 0 else None


def cd_entry_geometry(entry: dict[str, Any]) -> dict[str, float]:
    """The numbers cd-generate needs from a CD preset entry (defaults: 1200 mm/s, pitch terms 0)."""
    return {
        "sectors": cd_entry_sectors(entry) or 0,
        "r0": _num(entry.get("innerRadiusMm")) or 0.0,
        "r1": _num(entry.get("outerRadiusMm")) or 0.0,
        "velocity": _num(entry.get("linearVelocityMmPerSecond")) or CD_DEFAULT_VELOCITY_MM_S,
        "pitch_linear": _num(entry.get("pitchLinear")) or 0.0,
        "pitch_quadratic": _num(entry.get("pitchQuadratic")) or 0.0,
        "pitch_cubic": _num(entry.get("pitchCubic")) or 0.0,
    }


def cd_preset_entry(preset_id: str, presets_dir: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """The raw entry of a CD preset (built-in, `file:<stem>:<id>`, a schema-4 file named by id, or a flat CD file), or None."""
    pid = (preset_id or "").strip()
    if not pid:
        return None
    found = _cd_preset_entry_in_folder(pid, presets_dir)  # never a file named like a built-in preset
    if found is not None:
        return found
    if pid.startswith("file:"):
        return None
    for item in builtin_cd_presets():
        if str(item["id"]).lower() == pid.lower():
            return item
    return None


def builtin_preset_ids() -> set[str]:
    """The ids of every built-in disc preset (DVD, BD-R and CD), in lower case. A file in the preset folder never
    stands in for one of them, whether it is the file's name or an id inside it."""
    try:
        from bluray import BUILTIN_BDR_PRESET_MAP
        from dvd_geometry import BUILTIN_DVD_GEOMETRY
    except ImportError:
        from app.bluray import BUILTIN_BDR_PRESET_MAP
        from app.dvd_geometry import BUILTIN_DVD_GEOMETRY
    return {i.lower() for i in (*BUILTIN_DVD_GEOMETRY, *BUILTIN_BDR_PRESET_MAP)} | builtin_cd_ids()


def _cd_preset_entry_in_folder(pid: str, presets_dir: Optional[Path]) -> Optional[dict[str, Any]]:
    try:
        from preset_files import entry_problem, file_entry, _flat_kind
    except ImportError:
        from app.preset_files import entry_problem, file_entry, _flat_kind
    if pid.startswith("file:"):
        return file_entry(pid, presets_dir, "cd")
    if not presets_dir or "/" in pid or "\\" in pid or pid.startswith(".") or pid.lower() in builtin_preset_ids():
        return None
    try:
        doc = json.loads((presets_dir / f"{pid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    items = doc.get("cdPresets")
    if isinstance(items, list) and not doc.get("dvdPresets") and not doc.get("bluRayPresets"):
        for item in items:
            if isinstance(item, dict) and entry_problem(item, "cd") is None:
                return item
        return None
    if items is None and _flat_kind(doc) == "cd":
        entry = dict(doc, id=doc.get("id") or pid)
        return entry if entry_problem(entry, "cd") is None else None
    return None


def preset_media(preset_id: str, presets_dir: Optional[Path] = None) -> str:
    """"dvd", "bdr" or "cd": the kind of disc a preset is for. An empty or unknown id is "dvd"."""
    if cd_preset_entry(preset_id, presets_dir) is not None:
        return "cd"
    try:
        from bluray import is_bdr_preset
    except ImportError:
        from app.bluray import is_bdr_preset
    return "bdr" if is_bdr_preset(preset_id, presets_dir) else "dvd"
