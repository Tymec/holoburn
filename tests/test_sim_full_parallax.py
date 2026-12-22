"""Checks of scripts/sim_full_parallax.py against what the Track Alignment Test disc showed (fast subset)."""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "sim_full_parallax.py"
_spec = importlib.util.spec_from_file_location("sim_full_parallax", _PATH)
sim = importlib.util.module_from_spec(_spec)
sys.modules["sim_full_parallax"] = sim  # dataclasses look the module up
_spec.loader.exec_module(sim)


@pytest.fixture(scope="module")
def rings():
    # rings 1, 3, 4 (50 um reference), 6 and 9; no wander scan, small search window around the layout's carrier
    return sim.validate_track_alignment(sigmas=(0.0,), seeds=1, rings=(0, 2, 3, 5, 8), window=0.006,
                                        verbose=False)["rings"]


def test_ring_angles_match_the_disc(rings):
    # where each ring glows, degrees off 12 o'clock (handoff-assets/full-parallax.md; ring 9 seen at ~17 deg)
    for ring in (1, 3, 6, 9):
        for seg in ("L", "R"):
            assert rings[ring][seg]["off_deg"] == pytest.approx(sim.TA_TABLE_OFF_DEG[ring], abs=1.0)


def test_word_grid_dims_short_chops(rings):
    ref = rings[4]["L"]["eta"]
    # spec numbers: 47 % at 2.3 um, 68 % at 3.2 um, 84 % at 4.7 um (sim 48 / 67 / 88)
    assert rings[6]["L"]["eta"] / ref == pytest.approx(0.47, abs=0.06)
    assert rings[3]["L"]["eta"] / ref == pytest.approx(0.68, abs=0.06)
    assert rings[9]["L"]["eta"] / ref == pytest.approx(0.84, abs=0.06)
    for ring in (1, 9):
        assert rings[ring]["L"]["scrambled_eta"] < 0.05 * rings[ring]["L"]["eta"]


def test_dvd_ecc_share():
    assert sim.controlled_share(sim.DVD) == pytest.approx(0.85, abs=0.01)


def test_spiral_slots_follow_the_track():
    w = sim.sample_words(sim.DVD, 0.0, 40.0, 100, 100)
    r = np.hypot(w.x, w.y)
    assert np.all(np.abs(r - 40.0) < 0.06)
    gaps = np.diff(np.sort(w.k[w.turn == w.turn[0]]))
    assert np.all(gaps == 1)


def test_direction_test_rows_need_green():
    res = sim.direction_test_predictions(verbose=False)
    green = res["fixed lamp, green LED"]["digits"]["grid5"]
    white = res["fixed lamp, white torch"]["digits"]["grid5"]
    assert green["y_mm"][1] - green["y_mm"][0] < 12  # a short patch in green
    assert white["y_mm"][1] - white["y_mm"][0] > 18  # a long rainbow toward / away in white


def test_lamp_heights():
    rows = {r["lamp_mm"]: r for r in sim.lamp_table(heights=(110, 250), verbose=False)}
    assert rows[250]["dvd_ok"] and not rows[110]["dvd_ok"]
    assert rows[110]["bd_ok"]


def test_independent_turn_errors_follow_the_formula():
    for ft, sigma in ((0.106, 0.6), (0.18, 0.6), (0.106, 1.27)):
        got = sim.row_shares(0.74, ft, sigma=sigma)
        assert got["kept"] == pytest.approx(float(sim.jitter_factor(ft, 0.0, sigma, 0.0)), abs=0.03)
        assert got["next"] < 0.03  # lost light goes everywhere, not into the next row


def test_across_track_only_grating_ignores_turn_errors():
    assert sim.row_shares(0.74, 0.0, sigma=5.0, walk=1.0, slip=0.5)["kept"] == pytest.approx(1.0)


def test_errors_that_add_up_smear_into_the_next_row():
    assert sim.row_shares(0.74, 0.106, walk=0.53)["next"] > 0.1
    dvd, bd = (sim.error_limit(p, 0.106, "walk") for p in (0.74, 0.32))
    assert bd < 0.75 * dvd  # more turns per mm, so less error per turn is allowed


def test_steady_slip_moves_the_row():
    # half a row step of slip: f_r moves by slip * f_t / pitch
    half = sim.ROW_DF / 2 * 0.74 / 0.106
    assert sim.error_limit(0.74, 0.106, "slip") == pytest.approx(half, rel=0.05)


def test_two_eyes_strain_dvd_not_bd():
    assert sim.head_box_ft(sim.DVD, 300, 42)["of_nyquist"] > 0.9
    assert sim.head_box_ft(sim.BD, 300, 42)["of_nyquist"] < 0.5


def test_fan_ring_reaches_the_two_eye_frequency():
    for r, clock in ((54.0, (0, 30, 60)), (26.5, (180, 150, 120))):
        ft, fr = (np.abs(v) for v in sim.fan_ring(r, clock))
        assert ft[0] < 1e-9 and np.all(np.diff(ft) > 0.05)
        assert ft[1] == pytest.approx(0.13, abs=0.01)
        assert np.all(fr < 0.9 * sim.DVD.nyquist_r) and np.all(fr > 0.05)
