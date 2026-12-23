"""cd_rings: does the drive honour the CD speed, the ring plan, and the ring runner."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import cd_rings  # noqa: E402
import numpy as np  # noqa: E402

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
    assert made == [f"geo-{i}" for i in (1, 3, 4, 5, 6)]  # ring 2 failed with no fit: its folder is no ring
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


def _write_dvd_ring(folder, lbas, u, v, c, media_key=False):
    import csv
    import json

    import cd_stitch

    folder.mkdir(parents=True)
    fit = {"u": u, "v": v, "u_sigma": 50.0, "bit_nm_assumed": 133.3, "chi2_per_dof": 1.5, "completion_status": "coverage_incomplete"}
    if media_key:
        fit["media"] = "cd"
    (folder / "summary.json").write_text(json.dumps({"fit": fit, "args": {"media": "dvd" if not media_key else "cd"},
                                                     "setup": {"last_lba": 2295103}}))
    with open(folder / "targets.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["lba", "n_bits", "unwrapped_deg", "sigma_deg", "used"])
        for lba in lbas:
            n = (lba + 16) * 38688.0
            w.writerow([lba, n, float(np.degrees(cd_stitch.theta(n, u, v))) + c, 1.0, 24])


def test_dvd_rings_stitch_as_one_spiral(tmp_path):
    import json

    import cd_stitch

    u, v = 179800.0, 5.55
    folders = []
    for i, (lo, c) in enumerate(((40000, 12.0), (500000, -70.0), (1700000, 33.0))):
        d = tmp_path / f"geo-{i}"
        _write_dvd_ring(d, range(lo, lo + 140000, 10000), u, v, c)
        folders.append(d)
    fit = cd_stitch.stitch(folders, tmp_path / "out", media="dvd")
    assert fit["media"] == "dvd" and abs(fit["u"] - u) < 1 and abs(fit["v"] - v) < 1e-4
    assert json.loads((tmp_path / "out" / "summary.json").read_text())["setup"]["last_lba"] == 2295103  # disexport's capacity
    cd = tmp_path / "geo-cd"
    _write_dvd_ring(cd, range(0, 100000, 10000), u, v, 0, media_key=True)
    import pytest

    with pytest.raises(cd_stitch.StitchError):
        cd_stitch.stitch(folders + [cd], tmp_path / "out2", media="dvd")


def test_the_drive_along_track_constant_is_applied_by_drive_model(tmp_path, monkeypatch):
    """The measured along-track L belongs to the drive model: the BDR-UD03 gets it on every CD and DVD export (CD as
    disexport --along-track-frames, DVD as a manual L in the run folder); another drive gets none, with a note. Both
    media lag about 3 sectors; disc-probe's sign is negative for a sector further along than its timing."""
    import importlib
    import subprocess

    import pytest

    srv = importlib.import_module("server")
    ud03 = srv.ALONG_TRACK_MM["BDR-UD03"]
    assert ud03["cd"] < 0 and ud03["dvd"] < 0
    assert 2.5 < -ud03["cd"] / (98 * srv.CD_FRAME_MM) < 3.5  # CD sectors of track
    assert 2.5 < -ud03["dvd"] / (38688 * 133.3e-6) < 3.5  # DVD sectors of track
    model = ["PIONEER BD-RW   BDR-UD03 rev 1.14"]
    monkeypatch.setattr(srv, "_tray_store", lambda: type("S", (), {"key_for": lambda self, dev: model[0]})())
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0 if len(seen) == 1 else 1, "", "Error: different_run")

    monkeypatch.setattr(srv.subprocess, "run", fake_run)
    notes = srv._apply_along_track(tmp_path, "dvd")
    assert seen[0][-6:] == ["--run", str(tmp_path), "--media", "dvd", "--manual-l", "-14"]
    assert "-14 mm" in notes[0]
    with pytest.raises(srv.HTTPException) as e:
        srv._apply_along_track(tmp_path, "cd")
    assert e.value.status_code == 500 and "different_run" in e.value.detail
    args, notes = srv._cd_along_track_args()
    assert args == ["--along-track-frames", "-306.3"] and "-50 mm" in notes[0]
    model[0] = "ASUS DRW-24D5MT"
    seen.clear()
    assert srv._cd_along_track_args()[0] == []
    notes = srv._apply_along_track(tmp_path, "dvd")
    assert seen == [] and "No along-track constant is known" in notes[0]


def test_the_mock_discprobe_saves_a_manual_l(tmp_path):
    import json

    from mock_drive.discprobe.__main__ import Probe, parse

    (tmp_path / "summary.json").write_text("{}")
    sub, opts, flags = parse(["python3", "-m", "discprobe", "photo", "--run", str(tmp_path), "--media", "cd", "--manual-l", "-50"])
    assert Probe(None, sub, opts, flags).photo() == 0
    assert json.loads((tmp_path / "photo-manual.json").read_text())["L_mm"] == -50.0


def test_a_whole_disc_dvd_export_gets_the_along_track_constant_too(tmp_path, monkeypatch):
    """No rings given (the UI's DVD export): `latest` is resolved with disc-probe's own rule, that run folder gets the
    drive's L and disexport is given that exact summary.json, so the L lands on the run it fits."""
    import importlib
    import subprocess

    srv = importlib.import_module("server")
    run = tmp_path / "results" / "geo-sr0-20261220-120000"
    run.mkdir(parents=True)
    (run / "summary.json").write_text("{}")
    monkeypatch.setattr(srv, "CALIB_DIR", tmp_path)
    monkeypatch.setattr(srv, "_tray_store", lambda: type("S", (), {"key_for": lambda self, dev: "PIONEER BD-RW   BDR-UD03"})())
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        out = "results/geo-sr0-20261220-120000/summary.json\n" if "-c" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(srv.subprocess, "run", fake_run)
    geo, notes, force = srv._dvd_geo_for_export(None)
    assert geo == str(run / "summary.json") and not force
    assert seen[1][-6:] == ["--run", str(run), "--media", "dvd", "--manual-l", "-14"] and "-14 mm" in notes[0]
    seen.clear()
    monkeypatch.setattr(srv.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "no geo"))
    assert srv._dvd_geo_for_export(None) == ("latest", [], False)  # disexport then says what is missing
