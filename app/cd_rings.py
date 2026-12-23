"""CD geo in rings: for drives that ignore the CD read speed.

Some drives (the Pioneer BDR-UD03 is one) spin a CD at their own fixed speed whatever speed is asked for, and lose
disc-probe's period reference at their speed-zone edges, so one whole-disc geo run fails after hours. Such a disc is
measured as six short rings that each keep clear of a zone edge; the export fits them as one spiral (cd_stitch).

spin_check() reads a CD timing result and says whether the drive honoured the requested speed; ring_plan() scales the
rings to the disc; run_rings() runs them one after another in one job.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Callable, Optional

try:
    from bdr_calibration import NOT_READY_STARTS
except ImportError:  # imported as app.cd_rings
    from app.bdr_calibration import NOT_READY_STARTS

# The rings measured on a 80-minute CD-R (last LBA 359599) with a BDR-UD03, which kept clear of its zone edges
# (about 48k, 105k, 143k, 216k and 292k): (first LBA, end LBA, reference LBA). Other capacities scale by fraction.
REFERENCE_LAST_LBA = 359599
RINGS = (
    (2000, 48000, 30000),
    (48000, 105000, 75000),
    (105000, 143000, 124000),
    (143000, 216000, 178000),
    (218000, 292000, 250000),
    (292000, 359000, 322000),
)
RING_MAX_TARGETS = 16  # about 5 minutes a ring; 20 took 6-7, and an uncapped ring ran past 60 rungs (28 min)
CLV_FASTEST_MPS = 1.4  # a CD's nominal 1x linear velocity is 1.2-1.4 m/s
IGNORES_RATIO = 0.6  # a period under 0.6x the shortest CLV period at the asked speed: the drive spins faster than asked
MODES = ("auto", "whole", "rings")


def ring_plan(last_lba: Optional[int]) -> list[tuple[int, int, int]]:
    """The rings for a disc whose readable area ends at last_lba (None: an 80-minute disc)."""
    scale = (last_lba / REFERENCE_LAST_LBA) if last_lba and last_lba > 10000 else 1.0
    end = int(last_lba) if last_lba and last_lba > 10000 else REFERENCE_LAST_LBA + 1
    out = []
    for lo, hi, ref in RINGS:
        a, b, r = int(lo * scale), min(int(hi * scale), end - 1), int(ref * scale)
        if a < r < b:
            out.append((a, b, r))
    return out


def spin_check(summary: dict[str, Any]) -> Optional[dict[str, Any]]:
    """From a CD timing summary: {"ignores_speed", "requested_x", "rpm", "ratio"}, or None when it cannot tell.
    ratio is the measured period over the shortest constant-linear-velocity period at the asked speed (worst zone)."""
    try:
        kbps = float((summary.get("set_cd_speed") or {}).get("requested_kBps") or 0)
        zones = (summary.get("period") or {}).get("zones") or []
    except AttributeError:
        return None
    if kbps <= 0 or not zones:
        return None
    x = kbps / 176.4
    ratios, rpms = [], []
    for z in zones:
        try:
            r_mm, period = float(z["nominal_radius_mm"]), float(z["period_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if r_mm <= 0 or period <= 0:
            continue
        expected_ms = 2 * math.pi * r_mm / (x * CLV_FASTEST_MPS)  # mm / (mm/ms)
        ratios.append(period / expected_ms)
        rpms.append(60000.0 / period)
    if not ratios:
        return None
    worst = min(ratios)
    return {"ignores_speed": worst < IGNORES_RATIO, "requested_x": round(x, 1), "rpm": round(max(rpms)), "ratio": round(worst, 2)}


def decide(mode: str, check: Optional[dict[str, Any]]) -> tuple[bool, str]:
    """(measure in rings?, why) for the cd_geo_mode setting and the last spin_check."""
    if mode == "rings":
        return True, "CD measuring mode is set to rings in Settings."
    if mode == "whole":
        return False, "CD measuring mode is set to whole disc in Settings."
    if check is None:
        return True, "No CD timing result tells how this drive spins a CD, so the disc is measured in rings (works on every drive)."
    if check["ignores_speed"]:
        return True, (f"The drive ignores the CD read speed (asked {check['requested_x']:g}x, it spins at about {check['rpm']} rpm), "
                      "so the disc is measured in rings that keep clear of its speed-zone edges.")
    return False, f"The drive keeps the asked CD speed ({check['requested_x']:g}x), so the disc is measured in one run."


def _read(folder: Path, *names: str) -> dict[str, Any]:
    """The first of these JSON files of a result folder that reads, or {}."""
    for name in names:
        try:
            doc = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            return doc
    return {}


def run_rings(
    base_cmd: list[str],
    plan: list[tuple[int, int, int]],
    results_dir: Path,
    runner: Callable[[list[str], Callable[[str], None], Callable[[], bool]], int],
    emit: Callable[[str], None],
    cancelled: Callable[[], bool],
    stopped: Optional[list[str]] = None,
) -> list[str]:
    """Run one disc-probe geo per ring (base_cmd + --ranges/--ref-lba/--max-targets). Returns the result folders that
    hold a measurement, in order. A ring that fails is reported and skipped: the export fits whatever rings came out.
    A drive that is not ready (no disc, tray open) ends the job; its reason is added to `stopped`."""
    made: list[str] = []
    for i, (lo, hi, ref) in enumerate(plan, 1):
        if cancelled():
            break
        emit(f"[ring {i}/{len(plan)}] LBA {lo}-{hi}, reference {ref}")
        before = {p.name for p in results_dir.glob("geo-*")} if results_dir.is_dir() else set()
        cmd = base_cmd + ["--ranges", f"{lo}-{hi}", "--ref-lba", str(ref), "--max-targets", str(RING_MAX_TARGETS)]
        rc = runner(cmd, emit, cancelled)
        new = sorted(p.name for p in results_dir.glob("geo-*") if p.name not in before) if results_dir.is_dir() else []
        # disc-probe makes a folder even for a run that fails: without a fit it is no ring
        made += [name for name in new if rc == 0 or isinstance(_read(results_dir / name, "summary", "partial").get("fit"), dict)]
        if rc != 0 and not cancelled():
            why = next((w for name in new for doc in (_read(results_dir / name, "summary"), _read(results_dir / name, "failure"))
                        if (w := str(doc.get("stopped") or doc.get("reason") or "").strip()).startswith(NOT_READY_STARTS)), "")
            if why:
                emit(f"[ring {i}/{len(plan)}] {why}")
                if stopped is not None:
                    stopped.append(why.rstrip(".") + ".")
                break
            emit(f"[ring {i}/{len(plan)}] disc-probe ended with code {rc}; the export uses the rings that were measured")
    return made
