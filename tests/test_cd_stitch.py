"""cd_stitch: geo rings of one CD fitted as one spiral."""
import csv
import json
import math

import numpy as np
import pytest

from app import cd_stitch

U, V, BIT = 91046.0, 5.4190, 277.66208524226016
SECTOR_BITS = 57624


def _ring(folder, lbas, c_deg, u=U, v=V, noise=2.0, seed=0, chi2=1.0):
    rng = np.random.default_rng(seed)
    folder.mkdir(parents=True)
    n = (np.array(lbas, dtype=float) + 1) * SECTOR_BITS
    y = np.degrees(cd_stitch.theta(n, u, v)) + c_deg + rng.normal(0, noise, len(n))
    with open(folder / "targets.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["lba", "n_bits", "phase_deg", "sigma_deg", "std_deg", "used", "unwrapped_deg"])
        for lba, nn, yy in zip(lbas, n, y):
            w.writerow([lba, int(nn), yy % 360, noise, noise * 5, 32, yy])
    fit = {"u": u + 30, "v": v * (1 + 1e-4), "u_sigma": 9.0, "bit_nm_assumed": BIT, "media": "cd", "sector_bits": SECTOR_BITS,
           "read_tail_frames": 108, "chi2_per_dof": chi2, "reference_lba": lbas[0]}
    (folder / "summary.json").write_text(json.dumps({"fit": fit, "disc_identity": {}}))
    return folder


def test_three_rings_recover_the_spiral(tmp_path):
    a = _ring(tmp_path / "geo-a", list(range(15000, 140000, 6000)), 123.0, seed=1)
    b = _ring(tmp_path / "geo-b", list(range(143000, 216000, 3500)), -40000.0, seed=2)
    c = _ring(tmp_path / "geo-c", list(range(220000, 355000, 6000)), 9e5, seed=3)
    fit = cd_stitch.stitch([a, b, c], tmp_path / "stitch")
    assert abs(fit["u"] - U) < 4 * fit["u_sigma"]
    assert abs(fit["v"] - V) < 4 * fit["v_sigma"]
    assert fit["angle_sigma_deg"] < 15
    assert fit["measured_span_mm"][0] < 28 and fit["measured_span_mm"][1] > 56
    assert json.loads((tmp_path / "stitch" / "summary.json").read_text())["fit"]["completion_status"] == "stitched"
    # the true model over the whole disc matches the fit to within a few sigma
    nn = np.linspace(1e8, 2e10, 50)
    err = np.degrees(cd_stitch.theta(nn, fit["u"], fit["v"]) - cd_stitch.theta(nn, U, V))
    assert np.ptp(err) < 3 * fit["angle_sigma_deg"] + 5


def test_one_ring_is_much_less_certain_than_three(tmp_path):
    b = _ring(tmp_path / "geo-b", list(range(143000, 216000, 3500)), 0.0, seed=2)
    one = cd_stitch.stitch([b], tmp_path / "one")
    a = _ring(tmp_path / "geo-a", list(range(15000, 140000, 6000)), 5.0, seed=1)
    c = _ring(tmp_path / "geo-c", list(range(220000, 355000, 6000)), 7.0, seed=3)
    three = cd_stitch.stitch([a, b, c], tmp_path / "three")
    assert three["angle_sigma_deg"] < one["angle_sigma_deg"] / 5


def test_rings_of_another_disc_are_refused(tmp_path):
    a = _ring(tmp_path / "geo-a", list(range(15000, 140000, 6000)), 0.0, seed=1)
    b = _ring(tmp_path / "geo-b", list(range(143000, 216000, 3500)), 0.0, seed=2, u=U + 400, v=V * 1.002)
    with pytest.raises(cd_stitch.StitchError):
        cd_stitch.stitch([a, b], tmp_path / "s")


def test_dvd_and_stopped_runs_are_refused(tmp_path):
    a = _ring(tmp_path / "geo-a", list(range(15000, 140000, 6000)), 0.0)
    s = json.loads((a / "summary.json").read_text())
    s["fit"]["media"] = "dvd"
    (a / "summary.json").write_text(json.dumps(s))
    with pytest.raises(cd_stitch.StitchError, match="DVD"):
        cd_stitch.load_ring(a)
    b = _ring(tmp_path / "geo-b", list(range(15000, 140000, 6000)), 0.0, chi2=60)
    with pytest.raises(cd_stitch.StitchError, match="whole-turn"):
        cd_stitch.load_ring(b)


def test_a_stopped_run_counts_with_the_rungs_it_measured(tmp_path):
    """A run killed before its summary (container restart) keeps partial.json + targets.csv: still a ring."""
    a = _ring(tmp_path / "geo-a", list(range(48000, 105000, 3000)), 5.0, seed=1)
    (a / "summary.json").rename(a / "partial.json")
    b = _ring(tmp_path / "geo-b", list(range(143000, 216000, 3500)), 20.0, seed=2)
    assert cd_stitch.ring_file(a).name == "partial.json" and cd_stitch.ring_file(b).name == "summary.json"
    fit = cd_stitch.stitch([a, b], tmp_path / "stitch")
    assert fit["rings"] and len(fit["rings"]) == 2
