"""cd_rings: does the drive honour the CD speed, the ring plan, and the ring runner."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import cd_rings  # noqa: E402

# The BDR-UD03 timing of 2026-12-19: asked 8x (1411 kB/s), 12.11 ms in every zone
UD03 = {"set_cd_speed": {"requested_kBps": 1411}, "period": {"zones": [
    {"nominal_radius_mm": 27.776, "period_ms": 12.111}, {"nominal_radius_mm": 45.718, "period_ms": 12.110},
    {"nominal_radius_mm": 58.385, "period_ms": 12.112}]}}


def clv(x: float, v: float = 1.3) -> dict:
    import math
    return {"set_cd_speed": {"requested_kBps": 176.4 * x}, "period": {"zones": [
        {"nominal_radius_mm": r, "period_ms": 2 * math.pi * r / (x * v)} for r in (27.8, 45.7, 58.4)]}}


def test_the_ud03_ignores_the_cd_speed():
    c = cd_rings.spin_check(UD03)
    assert c["ignores_speed"] and c["requested_x"] == 8.0 and abs(c["rpm"] - 4954) <= 1


def test_a_clv_drive_keeps_the_speed_at_either_end_of_1x():
    for v in (1.2, 1.4):
        assert cd_rings.spin_check(clv(8, v))["ignores_speed"] is False


def test_spin_check_cannot_tell_without_zones_or_speed():
    assert cd_rings.spin_check({}) is None
    assert cd_rings.spin_check({"set_cd_speed": {"requested_kBps": 1411}, "period": {"zones": []}}) is None


def test_decide():
    assert cd_rings.decide("rings", None)[0] and not cd_rings.decide("whole", cd_rings.spin_check(UD03))[0]
    assert cd_rings.decide("auto", cd_rings.spin_check(UD03))[0]
    assert not cd_rings.decide("auto", cd_rings.spin_check(clv(8)))[0]
    assert cd_rings.decide("auto", None)[0]  # unknown: rings work on every drive


def test_ring_plan_covers_the_disc_and_scales():
    full = cd_rings.ring_plan(359599)
    assert full[0][0] == 2000 and full[-1][1] == 359000 and len(full) == 6
    assert all(a < r < b for a, b, r in full)
    short = cd_rings.ring_plan(333000)  # a 74-minute disc
    assert short[-1][1] < 333000 and len(short) == 6
    assert cd_rings.ring_plan(None) == full


def test_run_rings_collects_each_rings_folder_and_goes_on_after_a_failure(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    cmds = []

    def runner(cmd, emit, cancelled):
        cmds.append(cmd)
        (results / f"geo-{len(cmds)}").mkdir()
        return 1 if len(cmds) == 2 else 0

    plan = cd_rings.ring_plan(None)
    lines = []
    made = cd_rings.run_rings(["geo"], plan, results, runner, lines.append, lambda: False)
    assert made == [f"geo-{i}" for i in range(1, 7)]
    assert cmds[0] == ["geo", "--ranges", "2000-48000", "--ref-lba", "30000", "--max-targets", str(cd_rings.RING_MAX_TARGETS)]
    assert any("[ring 1/6]" in x for x in lines) and any("code 1" in x for x in lines)


def test_run_rings_stops_when_cancelled(tmp_path):
    n = []
    made = cd_rings.run_rings(["geo"], cd_rings.ring_plan(None), tmp_path, lambda c, e, x: n.append(c) or 0, print, lambda: len(n) >= 2)
    assert len(n) == 2 and made == []


def test_a_bare_small_read_speed_is_a_multiple():
    import importlib
    srv = importlib.import_module("server")
    assert srv._probe_speed_arg("4") == "4x" and srv._probe_speed_arg(" 2.4 ") == "2.4x"
    assert srv._probe_speed_arg("5540") == "5540" and srv._probe_speed_arg("4x") == "4x" and srv._probe_speed_arg("keep") == "keep"
