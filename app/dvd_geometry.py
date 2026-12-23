"""DVD disc geometry for `disc-image-studio solve` (image mapping needs it explicitly).

`disc-image-studio solve --image` requires --total-sectors and takes the radii and the cubic
track-pitch coefficients as flags; without them the selected preset is ignored. The values come
from the same sources HoloStudio3D reads (tools/Disc3DLab/Diffraction.cs, DvdGeometry):
  1. built-in presets: src/DiscImageStudio.Core/Presets/built-in-disc-presets.json (dvdPresets),
     embedded below (the shipped binaries do not expose them as files);
  2. preset files in PRESETS_DIR (Documents/HoloStudio3D/Presets/*.json), schema `dvdPresets: [...]`,
     whose ids `holostudio3d presets` lists as `file:<stem>:<id>`.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Optional

try:
    from disc_id import DISC_ID_SECTORS
except ImportError:
    from app.disc_id import DISC_ID_SECTORS

RESERVE_PRESET_PREFIX = "hb-idtail-"  # presets made by reserve_preset()
_KEYS = ("totalSectors", "innerRadiusMm", "outerRadiusMm", "pitchLinear", "pitchQuadratic", "pitchCubic")

# Upstream built-in DVD presets (HoloStudio3D, built-in-disc-presets.json, schema 4).
BUILTIN_DVD_GEOMETRY: dict[str, dict[str, float]] = {
    "dvd-5-120mm": {"totalSectors": 2295104, "innerRadiusMm": 24.0, "outerRadiusMm": 58.0},
    "verbatim-dvd-r-azo-43533": {"totalSectors": 2297888, "innerRadiusMm": 23.991460627731737, "outerRadiusMm": 57.964893657925366, "pitchLinear": -3.9256854319227684e-05, "pitchQuadratic": 6.964795915429256e-05, "pitchCubic": -4.670918950137523e-05},
    "verbatim-dvd-r-azo-43523": {"totalSectors": 2297888, "innerRadiusMm": 23.991460627731737, "outerRadiusMm": 57.964893657925366, "pitchLinear": -3.9256854319227684e-05, "pitchQuadratic": 6.964795915429256e-05, "pitchCubic": -4.670918950137523e-05},
    "verbatim-dvd-plus-r-azo-43498": {"totalSectors": 2295104, "innerRadiusMm": 23.954070288547207, "outerRadiusMm": 57.981456053451275, "pitchLinear": -1.1055153059816393e-05, "pitchQuadratic": -1.7233535436312236e-06, "pitchCubic": 5.55123860136712e-06},
    "philips-dvd-plus-r": {"totalSectors": 2295104, "innerRadiusMm": 24.157723798864616, "outerRadiusMm": 57.8810391592571, "pitchLinear": -0.00015487792452410765, "pitchQuadratic": 0.0001962455822194293, "pitchCubic": -8.668360288829188e-05},
    "ritek-dvd-plus-r-e-series": {"totalSectors": 2295104, "innerRadiusMm": 24.048201325754512, "outerRadiusMm": 58.02648816120639, "pitchLinear": 4.448895078187968e-05, "pitchQuadratic": -0.00010130233076827166, "pitchCubic": 6.625808735161595e-05},
    "ritek-dvd-r-e-series": {"totalSectors": 2298496, "innerRadiusMm": 24.063109184084034, "outerRadiusMm": 58.23373375457525, "pitchLinear": -3.2229430281730407e-06, "pitchQuadratic": 1.0507210681810583e-05, "pitchCubic": -8.562064227346657e-06},
    "dvd-5-80mm": {"totalSectors": 714544, "innerRadiusMm": 24.0, "outerRadiusMm": 38.0},
}


def _from_preset_dict(p: dict[str, Any]) -> Optional[dict[str, float]]:
    try:
        geo: dict[str, float] = {k: float(p.get(k) or 0.0) for k in _KEYS}
        if p.get("usableSectors"):
            geo["usableSectors"] = float(p["usableSectors"])
        if geo["totalSectors"] < 64 or not (0 < geo["innerRadiusMm"] < geo["outerRadiusMm"]):
            return None
        return geo
    except (TypeError, ValueError):
        return None


def _file_presets(presets_dir: Optional[Path]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    if not presets_dir or not presets_dir.exists():
        return out
    aliases: list[tuple[str, dict[str, float]]] = []
    for pf in sorted(presets_dir.glob("*.json")):
        try:
            doc = json.loads(pf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = doc.get("dvdPresets") if isinstance(doc, dict) else None
        if items is None and isinstance(doc, dict) and isinstance(doc.get("preset"), dict):
            # a measured export: {"preset": {...}, "fit": ..., "source": ...}; its inner id is generic, the file name is the preset
            doc = dict(doc["preset"], id=pf.stem)
        if items is None and isinstance(doc, dict) and doc.get("totalSectors"):
            items = [dict(doc, id=doc.get("id") or pf.stem)]  # flat single-preset file
        for p in items or []:
            if not isinstance(p, dict) or not p.get("id"):
                continue
            geo = _from_preset_dict(p)
            if geo:
                out[f"file:{pf.stem}:{p['id']}"] = geo
                if pf.stem.lower() not in BUILTIN_DVD_GEOMETRY:  # nor does a file named like one
                    out.setdefault(f"{pf.stem}", geo)
                aliases.append((str(p["id"]), geo))
    for inner_id, geo in aliases:
        if inner_id not in BUILTIN_DVD_GEOMETRY:  # an id inside a file never replaces a built-in's geometry
            out.setdefault(inner_id, geo)
    return out


def dvd_geometry(preset: str, presets_dir: Optional[Path] = None) -> dict[str, float]:
    """Geometry for a DVD preset id (as listed by `holostudio3d presets`); raises ValueError if unknown."""
    pid = (preset or "dvd-5-120mm").strip()
    files = _file_presets(presets_dir)
    if pid in files:
        return files[pid]
    if pid.startswith("file:"):  # that file and entry only: another preset with the same inner id is another disc
        raise ValueError(f"Unknown DVD preset '{pid}': its file or entry is gone.")
    plain = pid.split(":")[-1]
    if pid in BUILTIN_DVD_GEOMETRY:
        return dict(BUILTIN_DVD_GEOMETRY[pid])
    if plain in files:
        return files[plain]
    if plain in BUILTIN_DVD_GEOMETRY:
        return dict(BUILTIN_DVD_GEOMETRY[plain])
    raise ValueError(f"Unknown DVD preset '{pid}': cannot derive disc geometry for disc-image-studio.")


def output_sectors(geo: dict[str, float]) -> int:
    """How many sectors the finished image has: the preset's usableSectors, else the total rounded down to whole
    16-sector ECC blocks (what HoloStudio3D calls OutputSectors)."""
    return int(geo.get("usableSectors") or (int(geo["totalSectors"]) // 16 * 16))


def full_image_sectors(preset: str, presets_dir: Optional[Path] = None) -> Optional[int]:
    """The length in sectors a finished image for this preset has once the disc ID block is added, or None when the
    preset is not known (the image then cannot be told to keep the strip free)."""
    try:
        return output_sectors(dvd_geometry(preset, presets_dir))
    except ValueError:
        return None


def reserved_fill_sectors(geo: dict[str, float]) -> int:
    """How many sectors a generator may fill: the image minus the strip at the rim kept for the disc ID
    (DISC_ID_SECTORS, a whole number of 16-sector blocks, so the result stays aligned)."""
    return output_sectors(geo) - DISC_ID_SECTORS


def reserve_preset(preset: str, presets_dir: Path) -> tuple[str, int]:
    """For `holostudio3d`, which has no flag for it: a copy of the preset with the same geometry but `usableSectors`
    DISC_ID_SECTORS lower, so the engine stops writing before the strip at the rim. The copy is a preset file named by
    its content (written once, then reused), in the folder HoloStudio3D reads. Returns (preset id for --preset, the
    full image length in sectors the caller pads the finished image to). Raises ValueError for an unknown preset."""
    g = {"pitchLinear": 0.0, "pitchQuadratic": 0.0, "pitchCubic": 0.0, **dvd_geometry(preset, presets_dir)}
    full = output_sectors(g)
    entry: dict[str, Any] = {
        "totalSectors": int(g["totalSectors"]),
        "usableSectors": reserved_fill_sectors(g),
        "innerRadiusMm": g["innerRadiusMm"],
        "outerRadiusMm": g["outerRadiusMm"],
        "channelBitLengthNm": 133.3,
        "pitchLinear": g["pitchLinear"],
        "pitchQuadratic": g["pitchQuadratic"],
        "pitchCubic": g["pitchCubic"],
    }
    base = (preset or "dvd-5-120mm").strip().split(":")[-1]
    stem = RESERVE_PRESET_PREFIX + hashlib.sha1(json.dumps([entry, base], sort_keys=True).encode()).hexdigest()[:10]
    path = presets_dir / f"{stem}.json"
    if not path.is_file():
        doc = {
            "schemaVersion": 4,
            "cdPresets": [],
            "dvdPresets": [{"id": stem, "displayName": f"{base} (disc ID strip kept free)", **entry}],
            "bluRayPresets": [],
        }
        presets_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{stem}.{os.getpid()}.tmp")  # not *.json: HoloStudio3D must not read it half written
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        tmp.replace(path)
    return f"file:{stem}:{stem}", full


def is_reserve_preset(name: str) -> bool:
    """True for the id or file stem of a preset made by reserve_preset (hidden from the preset list)."""
    return RESERVE_PRESET_PREFIX in (name or "")


def solve_geometry_args(preset: str, presets_dir: Optional[Path] = None) -> list[str]:
    """`disc-image-studio solve` flags that map an image onto the given DVD preset (mirrors the
    Disc Image Studio app's own DVD export: ExportViewModel.GenerateDvdAsync). The picture stops DISC_ID_SECTORS
    before the end of the image (--fill-sectors), so the strip at the rim stays free for the disc ID; the total
    still sets the geometry, so every sector keeps its radius."""
    g = {"pitchLinear": 0.0, "pitchQuadratic": 0.0, "pitchCubic": 0.0, **dvd_geometry(preset, presets_dir)}
    total = int(g["totalSectors"])
    fill = reserved_fill_sectors(g)
    return [
        "--total-sectors", str(total),
        "--fill-sectors", str(fill),
        "--inner-radius-mm", repr(g["innerRadiusMm"]),
        "--outer-radius-mm", repr(g["outerRadiusMm"]),
        "--pitch-linear", repr(g["pitchLinear"]),
        "--pitch-quadratic", repr(g["pitchQuadratic"]),
        "--pitch-cubic", repr(g["pitchCubic"]),
        "--spiral-direction", "cw",
        "--algorithm", "dispersion",
        "--iterations-per-block", "1",
        "--fast-output", "true",
    ]
