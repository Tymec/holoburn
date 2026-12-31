"""BD-R calibration: measure a single-layer BD-R in the drive and turn the result into a flat measured preset.

disc-probe does the reading (`geo --media bd`). This module builds its command, decides whether a result is good
enough to use, retries once at the other read speed when it is not, and writes the preset file the Blu-ray builder
reads (`bluray.load_bdr_preset_geometry`). It does not touch a drive itself: the reader is passed in, so tests run
without one.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

try:
    import bluray
except ImportError:  # imported as app.bdr_calibration
    from app import bluray

SPEED_1X = 4495  # kB/s: BD 1x
SPEED_2X = 8990
DEFAULT_SPEED = SPEED_1X
MAX_TARGETS = 24
# The part of the recorded area that is read (about 1.76 to 93.85 percent): clear of the lead-in and the edge.
RANGE_START = 0.0176
RANGE_END = 0.9385
# Which way the drive reads is its own choice, and what decides it is not known. On 2026-12-20 a BDR-UD03 read a
# calibration disc at 2x CLV, then at 2500 rpm; on 2026-12-21 it read a fresh burn of the same image at 2x CLV whatever
# the QuietMode, read speed, stop/start or standby. What is on the disc does not decide it.
# The first attempt reads at full speed. A BD drive reads the inner part of the disc at constant linear velocity, where
# timing only gives the spiral's shape. Past about 37.5 mm it spins at a constant 2500 rpm (partial CAV; Pioneer
# BDR-UD03/UD04 in Performance mode). There disc-probe's angle ladder reads exact angles and measures the spiral
# itself, as it does on a DVD. The ladder covers about 38.5 to 57 mm (fractions of the layer's sectors) and starts
# from its inner end.
CAV_SPEED = 26970  # 6x: the drive picks its own spin
CAV_START = 0.33
CAV_REF = 0.345
CAV_END = 0.97

# What a usable result looks like.
INNER_RADIUS_MM = (23.0, 25.0)
PITCH_UM = (0.31, 0.33)
MIN_SPAN_MM = 8.0
# disc-probe's "the drive is not ready" stops (mmc.NOT_READY): no disc, tray open, still loading. Nothing was measured,
# so there is nothing to retry at another speed and nothing to fall back from: the person puts the disc in.
NOT_READY_STARTS = ("No disc in the drive", "The drive says its tray is", "The drive is not ready yet", "The drive says the disc was changed")
CLV_ONLY = ("The drive read this disc at a constant linear speed all the way out, so only its rough shape could be timed, not the "
            "exact read angles a picture needs (a preset from that draws rings instead of the picture). The drive picks "
            "this itself: the same disc and drive can read at a constant rate at another time. Measure again later. The disc is "
            "fine, there is no need to burn it again.")
MAX_CHI2 = 10.0
MIN_ZONES = 5  # zone method: zones that kept a steady period
MIN_R2 = 0.999

QUALITY_NOTE = ("spiral measured from exact read angles over {lo}-{hi} mm and extended over the whole layer; "
                "the radius scale assumes the 74.5 nm channel bit (the angles, which place the picture, do not depend on it)")

Emit = Callable[[str], None]
Runner = Callable[[list[str], Emit, Callable[[], bool]], int]


@dataclass
class Verdict:
    ok: bool
    code: str  # "ok", "no-summary", "no-fit", "not-bd", "bad-radius", "bad-pitch", "short-span", "poor-fit"
    message: str  # plain words for the owner
    span_mm: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)


def read_capacity_sectors(device: str) -> Optional[int]:
    """Readable 2048-byte sectors on the disc, from the size of the block device; None when it cannot be read."""
    try:
        with open(device, "rb") as fh:
            size = fh.seek(0, 2)
    except OSError:
        return None
    return size // 2048 if size and size >= 2048 else None


def ranges_arg(capacity: Optional[int]) -> Optional[str]:
    """`--ranges` for a disc of `capacity` sectors, None when the capacity is not known."""
    if not capacity or capacity < 100_000:
        return None
    return f"{int(capacity * RANGE_START)}-{int(capacity * RANGE_END)}"


def cav_ranges_arg(capacity: Optional[int]) -> Optional[tuple[str, int]]:
    """(`--ranges`, `--ref-lba`) for the constant-speed outer part, None when the disc is too short to reach it."""
    layer = bluray.SECTORS_PER_LAYER
    lo, ref = int(layer * CAV_START), int(layer * CAV_REF)
    hi = int(min(capacity or layer, layer) * CAV_END)
    if hi - ref < layer * 0.3:  # under about 12 mm of radius past the reference
        return None
    return f"{lo}-{hi}", ref


def geo_command(device: str, speed: int = DEFAULT_SPEED, capacity: Optional[int] = None, python: str = "python3", cav: bool = False) -> list[str]:
    """The disc-probe command for one measurement. No --sectors (disc-probe picks 32 for the angle method itself).
    cav: read only the outer part, which the drive spins at a constant rate (see CAV_SPEED)."""
    cmd = [python, "-m", "discprobe", "geo", "--drive", device, "--media", "bd", "--speed", str(int(speed)),
           "--max-targets", str(MAX_TARGETS)]
    outer = cav_ranges_arg(capacity) if cav else None
    if outer:
        cmd += ["--ranges", outer[0], "--ref-lba", str(outer[1])]
        return cmd
    rng = ranges_arg(capacity)
    if rng:
        cmd += ["--ranges", rng]
    return cmd


def other_speed(speed: int) -> int:
    return SPEED_2X if int(speed) <= SPEED_1X else SPEED_1X


def _span(summary: dict[str, Any]) -> float:
    fit = summary.get("fit") or {}
    if _is_zone_fit(fit):
        lo, hi = _zone_span(fit)
        return max(0.0, hi - lo)
    span = fit.get("measured_span_mm") or [0.0, 0.0]
    try:
        return max(0.0, float(span[1]) - float(span[0]))
    except (TypeError, ValueError, IndexError):
        return 0.0


def _is_zone_fit(fit: dict[str, Any]) -> bool:
    """disc-probe timed the disc in zones (constant linear speed): `{"model": "clv", "r0_mm", "pitch_um" (anchored), ...}`."""
    return str(fit.get("model") or "") == "clv" and fit.get("r0_mm") is not None


def _zone_span(fit: dict[str, Any]) -> tuple[float, float]:
    """Radii the zones covered: from the innermost zone to the outermost zone read (the last zone sits at 95 percent)."""
    try:
        lo = float(fit["r_first_mm"])
        hi = outer_radius_mm(float(fit["r0_mm"]), float(fit["pitch_um"]), int(bluray.SECTORS_PER_LAYER * 0.95))
        return (lo, max(lo, hi))
    except (KeyError, TypeError, ValueError):
        return (0.0, 0.0)


def _geometry(fit: dict[str, Any]) -> tuple[Optional[float], Optional[float]]:
    """(inner radius mm, pitch um) from either kind of fit."""
    if _is_zone_fit(fit):
        return fit.get("r0_mm"), fit.get("pitch_um")
    eq = fit.get("dis_equivalent") or {}
    return eq.get("inner_radius_mm", fit.get("r0_mm_at_bit")), eq.get("pitch_um_estimate", fit.get("pitch_um_at_bit"))


def assess(summary: Optional[dict[str, Any]], failure: Optional[dict[str, Any]] = None) -> Verdict:
    """Is this disc-probe result good enough to make a preset from? The message says why not, in plain words."""
    if not summary:
        why = str((failure or {}).get("reason") or "").strip()
        return Verdict(False, "no-summary", "The drive gave no measurement. Check that a BD-R is in the drive and nothing else is using it, then try again." + (f" ({why})" if why else ""))
    fit = summary.get("fit")
    if not fit:
        reason = str(summary.get("stopped") or (failure or {}).get("reason") or "").strip()
        if reason.startswith(NOT_READY_STARTS):
            return Verdict(False, "not-ready", reason.rstrip(".") + ".")
        stopped = str(summary.get("stopped") or (failure or {}).get("reason") or "").strip()
        return Verdict(False, "no-fit", "This disc could not be timed in zones. That happens when the disc holds a picture or other data that is not plain, "
                       "or when the drive changes speed while reading. Use a disc with plain data (burn the random calibration ISO) or try again." + (f" ({stopped})" if stopped else ""))
    if fit.get("completion_status") == "unwrap_ambiguous":
        return Verdict(False, "no-fit", "The measurement could not tell how many whole turns lie between its points, so it cannot make a preset. Measure the disc again.")
    if str(fit.get("media") or "bd") != "bd":
        return Verdict(False, "not-bd", "This measurement is not from a Blu-ray disc, so it cannot make a BD-R preset.")
    r0, pitch = _geometry(fit)
    span = _span(summary)
    zones = _is_zone_fit(fit)
    chi2 = fit.get("chi2_per_dof")
    det = {"inner_radius_mm": r0, "pitch_um": pitch, "span_mm": round(span, 3), "chi2_per_dof": chi2}
    if zones:
        det.update({"method": "zones", "r2": fit.get("r2"), "zones_used": fit.get("zones_used")})
    if r0 is None or not (INNER_RADIUS_MM[0] <= float(r0) <= INNER_RADIUS_MM[1]):
        return Verdict(False, "bad-radius", f"The measured inner radius ({r0} mm) is not where a BD-R starts (about 24 mm), so the measurement is not trusted.", span, det)
    if pitch is None or not (PITCH_UM[0] <= float(pitch) <= PITCH_UM[1]):
        return Verdict(False, "bad-pitch", f"The measured track pitch ({pitch} um) is not near the BD-R 0.32 um, so the measurement is not trusted.", span, det)
    if span < MIN_SPAN_MM:
        return Verdict(False, "short-span", f"Only {span:.2f} mm of the disc could be measured (at least {MIN_SPAN_MM:g} mm is needed). "
                       "Most of the disc could not be read steadily at this speed.", span, det)
    if zones:
        if int(fit.get("zones_used") or 0) < MIN_ZONES or float(fit.get("r2") or 0) < MIN_R2:
            return Verdict(False, "poor-fit", f"Only {fit.get('zones_used')} zones fitted a steady spiral (R2 {fit.get('r2')}); at least {MIN_ZONES} zones and R2 {MIN_R2:g} are needed. Try again.", span, det)
        return Verdict(True, "ok", "The measurement is usable.", span, det)
    if chi2 is None or float(chi2) >= MAX_CHI2:
        return Verdict(False, "poor-fit", f"The measurement does not fit a smooth spiral well enough (chi2/dof {chi2}, must be under {MAX_CHI2:g}). Try again.", span, det)
    return Verdict(True, "ok", "The measurement is usable.", span, det)


def total_sectors(summary: dict[str, Any]) -> int:
    """Whole 32-sector units on the disc: a 25 GB BD-R, whatever was written on it."""
    return bluray.SECTORS_PER_LAYER // 32 * 32


def outer_radius_mm(r0_mm: float, pitch_um: float, sectors: int) -> float:
    """The radius the last of `sectors` sectors ends at on a spiral of pitch `pitch_um` starting at r0."""
    track_mm = bluray.SECTOR_TRACK_LENGTH_MM * sectors
    return math.sqrt(r0_mm * r0_mm + pitch_um * 1e-3 * track_mm / math.pi)


def quality_note(summary: dict[str, Any]) -> str:
    fit = summary.get("fit") or {}
    if _is_zone_fit(fit):
        lo, hi = _zone_span(fit)
        return (f"inner radius measured from {fit.get('zones_used')} zones over {round(lo)}-{round(hi)} mm; track pitch assumed at the BD-R standard "
                "(0.32 um, not measured); scale and twist not verified: use a calibration disc for those")
    span = ((summary.get("fit") or {}).get("measured_span_mm")) or [0, 0]
    return QUALITY_NOTE.format(lo=round(float(span[0])), hi=round(float(span[1])))


def slug_part(mid: str, today: Optional[str] = None) -> str:
    """The middle of the preset id: the media ID when known, else the date (yyyymmdd)."""
    mid_part = re.sub(r"[^a-z0-9]+", "-", (mid or "").lower()).strip("-")
    return mid_part or (today or time.strftime("%Y%m%d"))


def preset_id(mid: str = "", today: Optional[str] = None) -> str:
    return f"bdr-{slug_part(mid, today)}-measured"


def _stock_preset_files(presets_dir: Path, pid: str) -> list[Path]:
    """The measured presets of one stock (`pid`, `pid-2`, ...)."""
    found = [p for p in presets_dir.glob(f"{pid}*.json") if re.fullmatch(rf"{re.escape(pid)}(-\d+)?", p.stem)]
    return found


def _free_preset_id(presets_dir: Path, pid: str) -> str:
    """Another disc of the same stock never replaces a measured preset, which a batch may still be using."""
    free, n = pid, 1
    while (presets_dir / f"{free}.json").exists():
        n += 1
        free = f"{pid}-{n}"
    return free


def to_preset(summary: dict[str, Any], mid: str = "", today: Optional[str] = None, run: str = "",
              batch: str = "") -> dict[str, Any]:
    """The flat BD-R preset (the keys `bluray.load_bdr_preset_geometry` reads) from a usable summary.json."""
    fit = summary["fit"]
    r0, pitch = (float(x) for x in _geometry(fit))
    sectors = total_sectors(summary)
    when = today or time.strftime("%Y%m%d")
    span = list(_zone_span(fit)) if _is_zone_fit(fit) else (fit.get("measured_span_mm") or [0, 0])
    return {
        "name": f"Measured BD-R {mid or when}" + (f" ({batch})" if batch else ""),
        "mediaType": "bdr",
        "innerRadiusMm": round(r0, 7),
        "outerRadiusMm": round(outer_radius_mm(r0, pitch, sectors), 7),
        "totalSectors": sectors,
        # The track makes about 100,000 turns: fewer decimals twist the picture by whole turns
        "trackPitchUm": round(pitch, 8),
        "channelBitLengthNm": bluray.CHANNEL_BIT_LENGTH_NM,
        "shearTrimDeg": 0.0,
        "note": quality_note(summary),
        "media_id": mid or "",
        "measured": {
            "date": when,
            "run": run,
            "chi2PerDof": fit.get("chi2_per_dof"),
            "residualRmsDeg": fit.get("residual_rms_deg"),
            "spanMm": [round(float(span[0]), 3), round(float(span[1]), 3)],
            "rungs": fit.get("rungs"),
            "readSpeedKBps": (summary.get("read_speed") or {}).get("requested_kBps"),
            "method": "zones" if _is_zone_fit(fit) else "angle",
        },
    }


def save_preset(preset: dict[str, Any], presets_dir: Path, pid: str) -> Path:
    """Write a new preset file. FileExistsError when the name is taken: another preset is never overwritten."""
    presets_dir.mkdir(parents=True, exist_ok=True)
    out = presets_dir / f"{pid}.json"
    data = (json.dumps(preset, indent=2) + "\n").encode("utf-8")
    with out.open("xb") as f:
        try:
            f.write(data)
            f.flush()
        except OSError:
            out.unlink(missing_ok=True)
            raise
    return out


def _load_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _geo_dirs(results_dir: Path) -> set[str]:
    return {p.name for p in results_dir.iterdir() if p.is_dir() and p.name.startswith("geo-")} if results_dir.is_dir() else set()


def _newest_new_run(results_dir: Path, before: set[str]) -> Optional[Path]:
    new = [results_dir / n for n in _geo_dirs(results_dir) - before]
    return max(new, key=lambda p: p.stat().st_mtime) if new else None


def _angle_preset(path: Path) -> Optional[dict[str, Any]]:
    """The saved preset at `path` when it was measured from exact read angles (not zone timing), else None."""
    data = _load_json(path) if path.is_file() else None
    measured = (data or {}).get("measured") or {}
    return data if measured and measured.get("method") != "zones" else None


STOP_AFTER_S = 30.0  # how long a cancelled disc-probe gets to finish its read before it is killed


def _stop_when_cancelled(proc: "subprocess.Popen[str]", cancelled: Callable[[], bool]) -> None:
    """Ends disc-probe when the job is cancelled, also while it prints nothing (a long read or a hang). It only reads."""
    while proc.poll() is None:
        if cancelled():
            proc.terminate()
            try:
                proc.wait(timeout=STOP_AFTER_S)
            except subprocess.TimeoutExpired:
                proc.kill()
            return
        time.sleep(0.2)


def subprocess_runner(env: dict[str, str], cwd: Path) -> Runner:
    """Runs disc-probe, passing its output on line by line, and stops it when the job is cancelled."""

    def run(cmd: list[str], emit: Emit, cancelled: Callable[[], bool]) -> int:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1)
        assert proc.stdout is not None
        threading.Thread(target=_stop_when_cancelled, args=(proc, cancelled), daemon=True).start()
        try:
            for raw in proc.stdout:
                line = raw.rstrip("\r\n")
                if line.strip():
                    emit(line)
        finally:
            try:
                proc.wait(timeout=STOP_AFTER_S + 5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        return proc.returncode

    return run


def calibrate(
    *,
    device: str,
    results_dir: Path,
    presets_dir: Path,
    runner: Runner,
    emit: Emit,
    cancelled: Callable[[], bool] = lambda: False,
    speed: Optional[int] = None,
    capacity: Optional[int] = None,
    mid: str = "",
    today: Optional[str] = None,
    python: str = "python3",
    batch: str = "",
    own_preset: str = "",
) -> dict[str, Any]:
    """Measure the disc, retrying once at the other read speed, and save the preset when a result passes the gate.

    Returns {"ok", "message", "preset_id", "preset_file", "note", "quality", "attempts", "code"}. Never raises for a
    bad measurement: that is `ok: False` with the reason in plain words.
    """
    first = int(speed) if speed else CAV_SPEED
    speeds = [first, other_speed(first)]
    attempts: list[dict[str, Any]] = []
    verdict = Verdict(False, "no-summary", "No measurement was made.")
    for n, spd in enumerate(speeds, 1):
        if cancelled():
            break
        cav = n == 1 and cav_ranges_arg(capacity) is not None
        cmd = geo_command(device, spd, capacity, python, cav=cav)
        where = " the outer part, where the drive spins at a constant rate" if cav else ""
        emit(f"[attempt {n} of {len(speeds)}] reading{where} at {spd / SPEED_1X:g}x" + ("" if ranges_arg(capacity) else " (disc size not known, reading the default part of the disc)"))
        emit("$ " + " ".join(cmd))
        before = _geo_dirs(results_dir)
        rc = runner(cmd, emit, cancelled)
        if cancelled():
            break
        run_dir = _newest_new_run(results_dir, before)
        summary = _load_json(run_dir / "summary.json") if run_dir else None
        failure = _load_json(run_dir / "failure.json") if run_dir else None
        verdict = assess(summary, failure)
        attempts.append({"speed": spd, "run": run_dir.name if run_dir else "", "rc": rc, "code": verdict.code})
        if verdict.ok and summary is not None and run_dir is not None:
            pid = preset_id(mid, today)
            kept_path, kept = None, None
            if _is_zone_fit(summary.get("fit") or {}):
                # Only the preset this batch already has: the calibration is per spindle, so another spindle's never moves over.
                kept_path, kept = next(((p, a) for p in _stock_preset_files(presets_dir, pid)
                                        if p.stem == own_preset and (a := _angle_preset(p))), (None, None))
            if kept_path is not None and kept is not None:
                pid = kept_path.stem
                # The drive read at a constant linear speed this time, so only zone timing was possible. Zone
                # timing gives the spiral's shape, not where it starts; the earlier measurement from exact angles
                # places the picture, so it stays.
                emit(f"[kept] {pid} was measured from exact read angles; this run could only time zones (the drive did not spin "
                     "at a constant rate), so the earlier measurement is kept.")
                return {"ok": True, "code": "kept", "message": "The earlier measurement from exact read angles is kept.", "preset_id": pid,
                        "preset_file": str(presets_dir / f"{pid}.json"), "name": kept.get("name", ""), "note": kept.get("note", ""),
                        "quality": kept.get("measured") or {}, "attempts": attempts}
            if _is_zone_fit(summary.get("fit") or {}):
                # Zone timing alone gives the spiral's rough shape, not the exact read angles: a preset from it draws
                # rings instead of the picture (ONYX-5, 2026-12-20). Another attempt reads the same way, so stop here.
                attempts[-1]["code"] = "constant-linear-speed"
                verdict = Verdict(False, "constant-linear-speed", CLV_ONLY, verdict.span_mm, verdict.details)
                emit(f"[attempt {n}] not usable: {CLV_ONLY}")
                break
            preset = to_preset(summary, mid, today, run_dir.name, batch)  # one preset per spindle: the name says which
            plain = preset["name"]
            while True:
                free = _free_preset_id(presets_dir, pid)
                if free != pid:
                    number = free[len(pid) + 1:]
                    preset["name"] = f"{plain[:-1]}, {number})" if batch else f"{plain} ({number})"
                try:
                    out = save_preset(preset, presets_dir, free)
                    break
                except FileExistsError:
                    continue  # another preset took the name just now: the next free one
            if free != pid:
                emit(f"[note] A preset named {pid} already exists, so this one is saved as {free}.")
                pid = free
            note = preset["note"]
            emit(f"[done] measured preset saved: {pid} (inner radius {preset['innerRadiusMm']} mm, pitch {preset['trackPitchUm']} um, outer radius {preset['outerRadiusMm']} mm)")
            emit(f"[note] {note}")
            return {"ok": True, "code": "ok", "message": verdict.message, "preset_id": pid, "preset_file": str(out), "name": preset["name"],
                    "note": note, "quality": preset["measured"], "attempts": attempts}
        emit(f"[attempt {n}] not usable: {verdict.message}")
        if verdict.code == "not-ready":
            break
        if n < len(speeds):
            emit(f"[retry] trying again at {speeds[n] / SPEED_1X:g}x")
    msg = verdict.message
    if attempts:
        tried = ", ".join(f"{a['speed'] / SPEED_1X:g}x" for a in attempts)
        msg += f" Tried at {tried}."
    return {"ok": False, "code": verdict.code, "message": msg, "preset_id": "", "preset_file": "", "note": "", "quality": verdict.details, "attempts": attempts}
