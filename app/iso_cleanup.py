"""ISO cleanup: which disc images can be thrown away because the project can build them again.

An ISO is "rebuildable" when everything the build used is still there: the project (project.json in the output
folder), the library asset(s) or bundled sample(s) it was made from, the disc preset, and the shader. Test,
calibration, hand-made and old ISOs have no project, so they are never rebuildable and never cleaned automatically.
A rebuild repeats the build with the current library asset and preset, so it only matches the first build when
neither was edited since. The disc ID of the new ISO is a new one (it is made when the image is built).

This module only reads. Deleting is done by server.py (it holds the locks and knows which jobs use an ISO).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

try:
    import shaders
    from bluray import BUILTIN_BDR_PRESET_MAP
    from dvd_geometry import BUILTIN_DVD_GEOMETRY, dvd_geometry
    from preset_files import file_entry
except ImportError:  # imported as app.iso_cleanup
    from app import shaders
    from app.bluray import BUILTIN_BDR_PRESET_MAP
    from app.dvd_geometry import BUILTIN_DVD_GEOMETRY, dvd_geometry
    from app.preset_files import file_entry

# Project kinds and the hologram modes whose whole input is recorded in the project. "two" (left and right images),
# "depth" (an image plus a separate depth map asset) and "frames" keep only part of their input in the project, and
# "test-patches" is a test disc.
REBUILD_KINDS = ("hologram", "tilt", "art2d", "zoetrope")
REBUILD_HOLOGRAM_MODES = ("model", "sbs")

NO_PROJECT = (
    "No project is saved for this disc image (it is a test, calibration, hand-made or older ISO), "
    "so it cannot be rebuilt. It is never deleted automatically."
)


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _preset_available(preset: str, presets_dir: Path) -> bool:
    pid = preset.strip()
    if not pid:
        return False
    if pid.startswith("file:"):  # that file and entry only
        if file_entry(pid, presets_dir, "bdr") or file_entry(pid, presets_dir, "cd"):
            return True
        try:
            dvd_geometry(pid, presets_dir)
            return True
        except ValueError:
            return False
    plain = pid.split(":")[-1]
    if (presets_dir / f"{pid}.json").is_file() or (presets_dir / f"{plain}.json").is_file():
        return True
    return any(p in BUILTIN_DVD_GEOMETRY or p in BUILTIN_BDR_PRESET_MAP for p in (pid, plain))


def rebuild_check(
    out_dir: Path,
    *,
    library_dir: Path,
    presets_dir: Path,
    data_dir: Path,
    sample_dirs: Iterable[Path],
) -> tuple[bool, str]:
    """(True, "") when the ISO in `out_dir` can be built again from its project, else (False, why in plain words).
    The reason is shown to the owner, so it says what is missing."""
    proj = _read_json(out_dir / "project.json")
    if proj is None:
        if (out_dir / "project.json").exists():
            return False, "The saved project could not be read, so this disc image cannot be rebuilt."
        return False, NO_PROJECT
    kind = str(proj.get("kind") or "")
    params = proj.get("params") if isinstance(proj.get("params"), dict) else {}
    mode = str(params.get("mode") or proj.get("mode") or "")
    if mode == "test-patches":
        return False, "This is a test pattern disc: it is not made from a library asset, so it cannot be rebuilt."
    if kind not in REBUILD_KINDS:
        return False, NO_PROJECT
    if kind == "hologram" and mode not in REBUILD_HOLOGRAM_MODES:
        return False, (
            f"The project does not keep every input of a '{mode or 'unknown'}' hologram "
            "(for example the second picture or a separate depth map), so it cannot be rebuilt exactly."
        )
    if (out_dir / "mixtape.json").exists():
        return False, "Mixtape files are written into this image and the project does not keep them, so it cannot be rebuilt."

    meta = _read_json(out_dir / "meta.json") or {}
    if meta.get("audio_cd"):
        return False, "This disc has music tracks and the project does not keep the songs, so it cannot be rebuilt."
    lib_ids: list[str] = []
    for v in [proj.get("library_item_id"), meta.get("library_item_id"), *(meta.get("library_item_ids") or [])]:
        s = str(v or "").strip()
        if s and s not in lib_ids:
            lib_ids.append(s)
    for lid in lib_ids:
        if not (library_dir / Path(lid).name / "meta.json").is_file():
            return False, "The library asset it was made from was deleted, so it cannot be rebuilt. Keep this image."
    samples = [str(v).strip() for k, v in params.items() if k.startswith("sample_") and isinstance(v, str) and v.strip()]
    for name in samples:
        if not any((Path(d) / Path(name).name).is_file() for d in sample_dirs):
            return False, f"The sample '{name}' it was made from is no longer there, so it cannot be rebuilt."
    if not lib_ids and not samples:
        return False, "The project does not record which picture or model this was made from, so it cannot be rebuilt."

    preset = str(proj.get("preset") or params.get("preset") or "")
    if not _preset_available(preset, presets_dir):
        return False, f"The disc preset '{preset or '(none)'}' is no longer saved, so it cannot be rebuilt. Keep this image."
    sid = str(proj.get("shader_id") or params.get("shader_mode") or "").strip().lower()
    if sid and shaders.get_shader(sid, data_dir).get("id") != sid:
        return False, f"The shader '{sid}' was deleted, so it cannot be rebuilt. Keep this image."
    return True, ""


def burned_output_ids(batches: Iterable[dict[str, Any]]) -> set[str]:
    """Output folders with at least one logged burn of outcome 'good' (a real burn that worked, not a dry run).
    A burn marked 'bad' or 'void' does not count: that disc has to be burned again."""
    out: set[str] = set()
    for b in batches:
        for h in b.get("history") or []:
            if h.get("outcome") == "good" and h.get("output_id"):
                out.add(str(h["output_id"]))
    return out


def scan(
    outputs_dir: Path,
    *,
    library_dir: Path,
    presets_dir: Path,
    data_dir: Path,
    sample_dirs: Iterable[Path],
    batches: Iterable[dict[str, Any]],
    is_busy: Callable[[Path], bool] = lambda iso: False,
    include_unburned: bool = False,
    building: str = ".building",
) -> dict[str, Any]:
    """Every finished ISO in the library with the answer to "may it be cleaned?", and the totals.

    A row is `cleanable` when it is rebuildable, burned (or `include_unburned`) and not in use by a job. The
    calibration random.iso lives elsewhere and is not listed. A row never cleanable says why in `reason`."""
    sample_dirs = list(sample_dirs)
    burned = burned_output_ids(batches)
    rows: list[dict[str, Any]] = []
    try:
        folders = sorted(d for d in outputs_dir.iterdir() if d.is_dir() and not (d / building).exists())
    except OSError:
        folders = []
    for d in folders:
        isos = sorted(d.glob("*.iso"))
        if not isos:
            continue
        iso = isos[0]
        try:
            size = sum(p.stat().st_size for p in isos)
        except OSError:
            continue
        meta = _read_json(d / "meta.json") or {}
        ok, why = rebuild_check(d, library_dir=library_dir, presets_dir=presets_dir, data_dir=data_dir, sample_dirs=sample_dirs)
        was_burned = d.name in burned
        busy = bool(is_busy(iso))
        reason = why
        if ok and busy:
            reason = "A job is using this image right now, or a burn request for it is waiting."
        elif ok and not was_burned and not include_unburned:
            reason = "Not burned yet: it is kept until a burn of it has worked."
        cleanable = ok and not busy and (was_burned or include_unburned)
        rows.append({
            "id": d.name,
            "name": meta.get("name", d.name),
            "kind": meta.get("kind", "disc"),
            "size_bytes": size,
            "rebuildable": ok,
            "burned": was_burned,
            "cleanable": cleanable,
            "reason": "" if cleanable else reason,
        })
    total = sum(r["size_bytes"] for r in rows)
    clean = [r for r in rows if r["cleanable"]]
    unburned = [r for r in rows if r["rebuildable"] and not r["burned"]]
    return {
        "include_unburned": include_unburned,
        "iso_count": len(rows),
        "total_bytes": total,
        "cleanable_count": len(clean),
        "cleanable_bytes": sum(r["size_bytes"] for r in clean),
        # Not part of the default clean-up, but it could be freed too (rebuildable, never burned).
        "unburned_rebuildable_count": len(unburned),
        "unburned_rebuildable_bytes": sum(r["size_bytes"] for r in unburned),
        "kept_count": len(rows) - len(clean),
        "kept_bytes": total - sum(r["size_bytes"] for r in clean),
        "items": rows,
    }
