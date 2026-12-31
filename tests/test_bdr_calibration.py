"""BD-R calibration: the command, the quality gate on real saved runs, the converter, the retry, and the app around it.

The fixtures are the summary.json / failure.json of real runs (most on a fully written picture disc, one with the tray open). No drive is used."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bdr_calibration as bc  # noqa: E402
import bluray  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "bdr_geo"
GOOD = "geo-sr0-20261217-123919"
SHORT_A = "geo-sr0-20261216-205129"
SHORT_B = "geo-sr0-20261216-205933"
NO_FIT = "geo-sr0-20261216-210710"
TRAY_OPEN = "geo-sr0-20261220-222707"  # the burner ejected the disc after the burn


def load(name: str, what: str = "summary.json") -> dict:
    return json.loads((FIX / name / what).read_text())


def verdict(name: str) -> bc.Verdict:
    return bc.assess(load(name), load(name, "failure.json"))


# ───────────────────────── command ─────────────────────────


def test_command_has_no_sectors_and_reads_the_middle_of_the_disc():
    cmd = bc.geo_command("/dev/sr0", 4495, 12219392)
    assert cmd[:4] == ["python3", "-m", "discprobe", "geo"]
    assert cmd[cmd.index("--media") + 1] == "bd" and cmd[cmd.index("--speed") + 1] == "4495"
    assert cmd[cmd.index("--max-targets") + 1] == "24"
    assert "--sectors" not in cmd and "--bd-zones" not in cmd
    lo, hi = (int(x) for x in cmd[cmd.index("--ranges") + 1].split("-"))
    assert abs(lo / 12219392 - 0.0176) < 1e-4 and abs(hi / 12219392 - 0.9385) < 1e-4


def test_the_first_attempt_reads_the_constant_spin_outer_part_from_its_inner_end():
    cmd = bc.geo_command("/dev/sr0", bc.CAV_SPEED, 12219392, cav=True)
    lo, hi = (int(x) for x in cmd[cmd.index("--ranges") + 1].split("-"))
    ref = int(cmd[cmd.index("--ref-lba") + 1])
    assert lo < ref < hi and abs(lo / 12219392 - 0.33) < 1e-3 and abs(hi / 12219392 - 0.97) < 1e-3
    # the random calibration disc holds 11.8M sectors: the ladder ends inside what is written
    cmd = bc.geo_command("/dev/sr0", bc.CAV_SPEED, 11_800_000, cav=True)
    assert int(cmd[cmd.index("--ranges") + 1].split("-")[1]) < 11_800_000
    assert "--ref-lba" not in bc.geo_command("/dev/sr0", bc.CAV_SPEED, 5_000_000, cav=True)  # too short to reach it


def test_calibration_tries_the_outer_part_first_then_zone_timing(tmp_path):
    out, drive, _ = run_calibration(tmp_path, [NO_FIT, GOOD])
    assert out["ok"] and [c[c.index("--speed") + 1] for c in drive.cmds] == [str(bc.CAV_SPEED), "4495"]
    assert "--ref-lba" in drive.cmds[0] and "--ref-lba" not in drive.cmds[1]


def test_command_without_a_known_capacity_has_no_ranges():
    assert "--ranges" not in bc.geo_command("/dev/sr0", 4495, None)
    assert "--ranges" not in bc.geo_command("/dev/sr0", 4495, 10)


def test_capacity_is_read_from_the_device_size(tmp_path):
    f = tmp_path / "dev"
    f.write_bytes(b"\0" * 2048 * 10)
    assert bc.read_capacity_sectors(str(f)) == 10
    assert bc.read_capacity_sectors(str(tmp_path / "missing")) is None
    assert bc.other_speed(4495) == 8990 and bc.other_speed(8990) == 4495


# ───────────────────────── gate ─────────────────────────


def test_gate_accepts_the_good_run():
    v = verdict(GOOD)
    assert v.ok and v.code == "ok" and v.span_mm > 10


@pytest.mark.parametrize("name", [SHORT_A, SHORT_B])
def test_gate_rejects_runs_that_measured_a_third_of_a_millimetre(name):
    v = verdict(name)
    assert not v.ok and v.code == "short-span" and "0.33" in v.message


def test_gate_explains_a_disc_that_cannot_be_timed_in_zones():
    v = verdict(NO_FIT)
    assert not v.ok and v.code == "no-fit"
    assert "zones" in v.message and "plain data" in v.message


def test_gate_rejects_wrong_numbers_and_missing_files():
    s = load(GOOD)
    s["fit"]["dis_equivalent"]["pitch_um_estimate"] = 0.74
    assert bc.assess(s).code == "bad-pitch"
    s = load(GOOD)
    s["fit"]["dis_equivalent"]["inner_radius_mm"] = 30.0
    assert bc.assess(s).code == "bad-radius"
    s = load(GOOD)
    s["fit"]["chi2_per_dof"] = 12.0
    assert bc.assess(s).code == "poor-fit"
    s = load(GOOD)
    s["fit"]["media"] = "dvd"
    assert bc.assess(s).code == "not-bd"
    assert bc.assess(None).code == "no-summary"


# ───────────────────────── converter ─────────────────────────


def test_converter_matches_the_measured_disc():
    p = bc.to_preset(load(GOOD), mid="CMCMAG/BA5", today="20261217", run=GOOD)
    assert p["mediaType"] == "bdr" and p["totalSectors"] == 12219392 and p["totalSectors"] % 32 == 0
    assert p["innerRadiusMm"] == pytest.approx(23.9868, abs=1e-3)
    assert p["trackPitchUm"] == pytest.approx(0.31992, abs=1e-4)
    assert p["outerRadiusMm"] == pytest.approx(57.989, abs=2e-3)
    assert p["channelBitLengthNm"] == 74.5 and p["shearTrimDeg"] == 0.0
    assert p["media_id"] == "CMCMAG/BA5"
    assert "38-49 mm" in p["note"] and "exact read angles" in p["note"]
    assert p["measured"]["chi2PerDof"] == pytest.approx(3.88, abs=0.01) and p["measured"]["method"] == "angle"


def test_converter_output_is_read_by_the_blu_ray_builder(tmp_path):
    pid = bc.preset_id("", "20261217")
    assert pid == "bdr-20261217-measured" and bc.preset_id("CMC MAG/BA5") == "bdr-cmc-mag-ba5-measured"
    bc.save_preset(bc.to_preset(load(GOOD), today="20261217"), tmp_path, pid)
    assert bluray.is_bdr_preset(pid, tmp_path)
    g = bluray.load_bdr_preset_geometry(pid, tmp_path)
    assert g["r_inner_mm"] == pytest.approx(23.9868, abs=1e-3) and g["r_outer_mm"] == pytest.approx(57.989, abs=2e-3)
    assert g["track_pitch_um"] == pytest.approx(0.31992, abs=1e-4) and g["total_sectors"] == 12219392
    assert [x["id"] for x in bluray.list_flat_bdr_presets(tmp_path)] == [pid]


def test_preset_keeps_the_fitted_spiral(tmp_path):
    """Rounding the pitch to 0.00001 um twisted a burned picture: the preset must keep where each sector lands."""
    summary = load(GOOD)
    r0, pitch = (float(x) for x in bc._geometry(summary["fit"]))
    p = bc.to_preset(summary, today="20261217")
    turns = lambda a, d: (p["outerRadiusMm"] - a) / (d * 1e-3)
    assert abs(turns(p["innerRadiusMm"], p["trackPitchUm"]) - turns(r0, pitch)) < 0.01


def test_a_burn_loads_the_fitted_pitch(tmp_path):
    """A build solves the pitch from the two radii, so those must carry enough decimals."""
    summary = load(GOOD)
    _, pitch = (float(x) for x in bc._geometry(summary["fit"]))
    bc.save_preset(bc.to_preset(summary, today="20261217"), tmp_path, "p")
    g = bluray.load_bdr_preset_geometry("p", tmp_path)
    assert g["pitch_from_radii"] and g["track_pitch_um"] == pytest.approx(pitch, abs=5e-8)


# ───────────────────────── zone (constant linear speed) fits: the owner's own disc, 2026-12-17 ─────────────────────────

ZONES_2X = "geo-sr0-20261217-150053"
ZONES_1X = "geo-sr0-20261217-145931"


@pytest.mark.parametrize("run,r0,zones", [(ZONES_2X, 24.0299, 6), (ZONES_1X, 23.9945, 8)])
def test_zone_fits_are_accepted_and_make_a_preset(tmp_path, run, r0, zones):
    v = bc.assess(load(run))
    assert v.ok, v.message
    assert v.details["method"] == "zones" and v.details["zones_used"] == zones and v.span_mm >= bc.MIN_SPAN_MM
    pid = bc.preset_id("CMCMAG/BA5")
    p = bc.to_preset(load(run), mid="CMCMAG/BA5", today="20261217", run=run)
    assert p["innerRadiusMm"] == pytest.approx(r0, abs=1e-3) and p["trackPitchUm"] == 0.32
    assert p["outerRadiusMm"] == pytest.approx(58.0, abs=0.1) and p["measured"]["method"] == "zones"
    assert "pitch assumed" in p["note"] and "scale and twist not verified" in p["note"]
    bc.save_preset(p, tmp_path, pid)
    assert bluray.is_bdr_preset(pid, tmp_path)
    assert bluray.load_bdr_preset_geometry(pid, tmp_path)["r_inner_mm"] == pytest.approx(r0, abs=1e-3)


def test_a_zone_fit_with_too_few_zones_is_refused():
    s = load(ZONES_2X)
    s["fit"]["zones_used"] = 3
    assert bc.assess(s).code == "poor-fit"


# ───────────────────────── retry ─────────────────────────


class FakeDrive:
    """A runner that "reads" by copying a saved run into the results folder, one per call."""

    def __init__(self, results: Path, runs: list[str]):
        self.results, self.runs, self.cmds = results, list(runs), []

    def __call__(self, cmd, emit, cancelled):
        self.cmds.append(cmd)
        name = self.runs.pop(0)
        dest = self.results / f"geo-test-{len(self.cmds)}"
        shutil.copytree(FIX / name, dest)
        emit(f"read {name}")
        return 0


def run_calibration(tmp_path, runs, **kw):
    drive = FakeDrive(tmp_path / "results", runs)
    (tmp_path / "results").mkdir()
    logs: list[str] = []
    out = bc.calibrate(device="/dev/sr0", results_dir=tmp_path / "results", presets_dir=tmp_path / "presets",
                       runner=drive, emit=logs.append, capacity=12219392, today="20261217", **kw)
    return out, drive, logs


def test_a_good_first_run_is_the_only_run(tmp_path):
    out, drive, _ = run_calibration(tmp_path, [GOOD])
    assert out["ok"] and out["preset_id"] == "bdr-20261217-measured" and len(drive.cmds) == 1
    assert (tmp_path / "presets" / "bdr-20261217-measured.json").is_file()


def test_a_zone_failure_is_retried_at_the_other_speed(tmp_path):
    out, drive, logs = run_calibration(tmp_path, [NO_FIT, GOOD], speed=8990)
    assert out["ok"] and [c[c.index("--speed") + 1] for c in drive.cmds] == ["8990", "4495"]
    assert any("[retry]" in line for line in logs)
    assert [a["code"] for a in out["attempts"]] == ["no-fit", "ok"]


def test_two_failures_end_with_plain_words_and_no_preset(tmp_path):
    out, drive, _ = run_calibration(tmp_path, [SHORT_A, NO_FIT])
    assert not out["ok"] and len(drive.cmds) == 2 and out["preset_file"] == ""
    assert "zones" in out["message"] and "Tried at 6x, 1x" in out["message"]
    assert not (tmp_path / "presets").exists()


def test_an_open_tray_stops_at_once_in_its_own_words(tmp_path):
    assert verdict(TRAY_OPEN).code == "not-ready" and "zones" not in verdict(TRAY_OPEN).message
    out, drive, logs = run_calibration(tmp_path, [TRAY_OPEN, GOOD])
    assert not out["ok"] and len(drive.cmds) == 1 and out["code"] == "not-ready"
    assert "tray is open" in out["message"] and not any("[retry]" in line for line in logs)


def test_a_second_disc_of_the_same_stock_does_not_replace_the_first_preset(tmp_path):
    first, _, _ = run_calibration(tmp_path, [GOOD])
    saved = Path(first["preset_file"])
    before = saved.read_text()
    shutil.rmtree(tmp_path / "results")
    second, _, logs = run_calibration(tmp_path, [GOOD])
    assert second["ok"] and second["preset_id"] == first["preset_id"] + "-2" and saved.read_text() == before
    assert Path(second["preset_file"]).is_file() and any("saved as" in line for line in logs)
    shutil.rmtree(tmp_path / "results")
    os.utime(saved, (1000, 1000))
    kept, _, _ = run_calibration(tmp_path, [ZONES_2X], own_preset=second["preset_id"])  # zone timing keeps the batch's own
    assert kept["code"] == "kept" and kept["preset_id"] == second["preset_id"]
    shutil.rmtree(tmp_path / "results")
    other, _, _ = run_calibration(tmp_path, [ZONES_2X])  # a batch with no preset of its own gets no other spindle's
    assert other["code"] == "constant-linear-speed" and not other.get("preset_file")


def test_zone_timing_never_replaces_a_preset_measured_from_angles(tmp_path):
    out, _, _ = run_calibration(tmp_path, [GOOD])  # exact angles
    saved = (tmp_path / "presets" / out["preset_id"]).with_suffix(".json")
    before = saved.read_text()
    shutil.rmtree(tmp_path / "results")
    own = out["preset_id"]
    out, drive, logs = run_calibration(tmp_path, [ZONES_2X], own_preset=own)  # the drive read at a constant linear speed this time
    assert out["ok"] and out["code"] == "kept" and len(drive.cmds) == 1 and saved.read_text() == before
    assert out["preset_file"] == str(saved) and any("[kept]" in line for line in logs)
    shutil.rmtree(tmp_path / "results")
    old = json.loads(saved.read_text())
    old["measured"]["method"] = "zones"
    saved.write_text(json.dumps(old))
    before = saved.read_text()
    out, _, _ = run_calibration(tmp_path, [ZONES_2X], own_preset=own)  # zone timing never saves a preset, not even over an older zone one
    assert out["code"] == "constant-linear-speed" and saved.read_text() == before


def test_zone_timing_alone_saves_no_preset_and_says_to_measure_again(tmp_path):
    out, drive, logs = run_calibration(tmp_path, [ZONES_2X, GOOD])
    assert not out["ok"] and out["code"] == "constant-linear-speed" and out["preset_file"] == ""
    assert len(drive.cmds) == 1 and not any("[retry]" in line for line in logs)  # another attempt reads the same way
    assert "Measure again later" in out["message"] and "rings" in out["message"]
    assert not (tmp_path / "presets").exists()


def test_cancel_stops_before_the_next_attempt(tmp_path):
    drive = FakeDrive(tmp_path / "results", [NO_FIT, GOOD])
    (tmp_path / "results").mkdir()
    state = {"stop": False}

    def runner(cmd, emit, cancelled):
        rc = drive(cmd, emit, cancelled)
        state["stop"] = True
        return rc

    out = bc.calibrate(device="/dev/sr0", results_dir=tmp_path / "results", presets_dir=tmp_path / "presets", runner=runner,
                       emit=lambda s: None, cancelled=lambda: state["stop"], capacity=12219392)
    assert not out["ok"] and len(drive.cmds) == 1


# ───────────────────────── the app ─────────────────────────


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    monkeypatch.setattr(server, "CALIB_DIR", tmp_path / "calib")
    monkeypatch.setattr(server, "PRESETS_DIR", tmp_path / "presets")
    monkeypatch.setattr(server, "DISC_DEVICE", "/dev/null")
    (tmp_path / "calib").mkdir()
    with TestClient(server.app) as c:
        c.server = server
        yield c


def fake_drive(srv, monkeypatch, mid="DAXON B/BR1", media="bdr", blank=False):
    async def disc():
        return mid, media, blank

    started = []

    def fake_start_job(kind, title, cmd, cwd, **kw):
        started.append(SimpleNamespace(kind=kind, cmd=cmd, **dict({'py_task': None, 'meta': {}}, **kw)))
        return SimpleNamespace(to_dict=lambda: {"id": "j1", "kind": kind, "status": "queued"})

    monkeypatch.setattr(srv, "_disc_in_drive_media", disc)
    monkeypatch.setattr(srv, "start_job", fake_start_job)
    return started


def test_geo_defaults_to_the_kind_of_disc_in_the_drive(client, monkeypatch):
    srv = client.server
    started = fake_drive(srv, monkeypatch)
    r = client.post("/api/calibrate/geo", data={"speed": "1x"})
    assert r.status_code == 200 and started[-1].kind == "calibrate-geo"
    assert started[-1].py_task is not None and started[-1].meta["media"] == "bdr" and started[-1].meta["media_id"] == "DAXON B/BR1"
    started = fake_drive(srv, monkeypatch, media="dvd")
    assert client.post("/api/calibrate/geo").status_code == 200
    assert started[-1].py_task is None and "--media" not in started[-1].cmd and started[-1].cmd[:4] == ["python3", "-m", "discprobe", "geo"]


def test_geo_dvd_choice_leaves_the_dvd_command_alone(client, monkeypatch):
    started = fake_drive(client.server, monkeypatch)  # a BD-R in the drive, but the owner picked DVD
    assert client.post("/api/calibrate/geo", data={"media": "dvd", "speed": "4"}).status_code == 200
    assert started[-1].cmd[-2:] == ["--speed", "4x"] and started[-1].py_task is None


def test_geo_refuses_a_blank_or_wrong_disc_and_a_bad_media(client, monkeypatch):
    fake_drive(client.server, monkeypatch, blank=True)
    r = client.post("/api/calibrate/geo", data={"media": "bdr"})
    assert r.status_code == 400 and "blank" in r.json()["detail"]
    fake_drive(client.server, monkeypatch, media="dvd")
    assert "is a DVD" in client.post("/api/calibrate/geo", data={"media": "bdr"}).json()["detail"]
    assert client.post("/api/calibrate/geo", data={"media": "cd"}).status_code == 400
    assert client.post("/api/calibrate/geo", data={"media": "bdr", "speed": "fast"}).status_code in (400, 200)


def test_the_bdr_job_saves_a_preset_that_the_list_shows(client, monkeypatch, tmp_path):
    srv = client.server
    started = fake_drive(srv, monkeypatch)
    drive = None

    def runner_factory(env, cwd):
        nonlocal drive
        drive = FakeDrive(srv.CALIB_DIR / "results", [NO_FIT, GOOD])
        return drive

    monkeypatch.setattr(srv.bdr_calibration, "subprocess_runner", runner_factory)
    (srv.CALIB_DIR / "results").mkdir()
    assert client.post("/api/calibrate/geo", data={"media": "bdr"}).status_code == 200
    job = started[-1]
    logs: list[str] = []
    job.py_task(logs.append, lambda: False)
    assert len(drive.cmds) == 2 and job.meta["result"]["ok"]
    pid = job.meta["result"]["preset_id"]
    assert pid == "bdr-daxon-b-br1-measured" and job.meta["preset_file"].endswith(f"{pid}.json")

    listed = {p["id"]: p for p in client.get("/api/presets").json()["presets"]}
    assert listed[pid]["media_type"] == "bdr" and listed[pid]["track_pitch_um"] == pytest.approx(0.31992, abs=1e-4)
    status = client.get("/api/calibrate/status").json()
    assert status["bdr_last"]["ok"] and status["bdr_last"]["preset_id"] == pid


def test_a_failed_bdr_job_fails_with_the_reason(client, monkeypatch):
    srv = client.server
    started = fake_drive(srv, monkeypatch)
    monkeypatch.setattr(srv.bdr_calibration, "subprocess_runner", lambda env, cwd: FakeDrive(srv.CALIB_DIR / "results", [NO_FIT, NO_FIT]))
    (srv.CALIB_DIR / "results").mkdir()
    client.post("/api/calibrate/geo", data={"media": "bdr"})
    with pytest.raises(RuntimeError, match="zones"):
        started[-1].py_task(lambda s: None, lambda: False)
    assert client.get("/api/calibrate/status").json()["bdr_last"]["ok"] is False
    assert not (srv.PRESETS_DIR / "bdr-daxon-b-br1-measured.json").exists()


def test_a_finished_bdr_calibration_marks_the_batch(client, monkeypatch):
    srv = client.server
    saved = {}
    monkeypatch.setattr(srv, "_load_batch", lambda: {"id": "B1"})
    monkeypatch.setattr(srv, "_save_batch", lambda b: saved.update(b))
    job = srv.Job(id="geoB", kind="calibrate-geo", title="t", cmd=[], cwd="/", uses_drive=False,
                  meta={"media": "bdr", "media_id": "DAXON B/BR1", "preset_file": "/x/bdr-daxon-b-br1-measured.json"}, _py_task=lambda e, c: None)
    srv.JOBS[job.id] = job
    import asyncio
    asyncio.run(srv._run_job(job))
    assert job.status == "done"
    assert saved["calibrated"] is True and saved["calibrated_preset"] == "bdr-daxon-b-br1-measured" and saved["media"] == "bdr"


def test_mcp_geo_passes_the_media(client, monkeypatch, request):
    srv = client.server
    started = fake_drive(srv, monkeypatch)
    made = client.post("/api/assistants", json={"name": "bdcal", "where": "pytest", "type": "mcp"}).json()
    key = made["secret"]

    def drop_key():  # the key list is shared with the other tests (50 active keys at most)
        client.post(f"/api/assistants/{made['key']['id']}/revoke")
        client.delete(f"/api/assistants/{made['key']['id']}")

    request.addfinalizer(drop_key)
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}

    def call(**args):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "calibrate", "arguments": args}}
        return client.post("/mcp", json=body, headers=h).json()["result"]

    assert call(action="geo", media="bdr", speed="1x")["isError"] is False
    assert started[-1].py_task is not None
    assert call(action="geo", media="dvd")["isError"] is False
    assert started[-1].py_task is None
    assert call(action="geo", media="cd")["isError"] is True


def test_a_blank_disc_of_a_known_bd_stock_takes_its_burn_verified_preset(client, monkeypatch):
    srv = client.server
    started = fake_drive(srv, monkeypatch, mid="CMCMAG-CN2-000", blank=True)  # a blank disc is fine: nothing to time
    assert client.post("/api/calibrate/geo", data={"media": "bdr"}).status_code == 200
    job = started[-1]
    logs: list[str] = []
    job.py_task(logs.append, lambda: False)
    assert job.meta["preset_file"] == "bdre-25-cmcmag-cn2" and job.meta["known_stock"] is True
    assert any("burn-verified" in line for line in logs) and any("spare" in line for line in logs)


def test_a_written_disc_of_a_known_stock_is_measured_and_falls_back_to_its_preset(client, monkeypatch):
    srv = client.server
    started = fake_drive(srv, monkeypatch, mid="CMCMAG-CN2-000")
    monkeypatch.setattr(srv.bdr_calibration, "subprocess_runner", lambda env, cwd: FakeDrive(srv.CALIB_DIR / "results", [NO_FIT, NO_FIT]))
    (srv.CALIB_DIR / "results").mkdir()
    assert client.post("/api/calibrate/geo", data={"media": "bdr"}).status_code == 200
    job = started[-1]
    assert job.meta.get("uses_drive", True) and job.py_task is not None
    logs: list[str] = []
    job.py_task(logs.append, lambda: False)  # measuring failed: no RuntimeError, the stock's preset instead
    assert job.meta["result"]["ok"] is False and job.meta["preset_file"] == "bdre-25-cmcmag-cn2"
    assert any("[fallback]" in line for line in logs)


def test_an_open_tray_on_a_known_stock_does_not_fall_back(client, monkeypatch):
    srv = client.server
    started = fake_drive(srv, monkeypatch, mid="CMCMAG-CN2-000")
    monkeypatch.setattr(srv.bdr_calibration, "subprocess_runner", lambda env, cwd: FakeDrive(srv.CALIB_DIR / "results", [TRAY_OPEN]))
    (srv.CALIB_DIR / "results").mkdir()
    assert client.post("/api/calibrate/geo", data={"media": "bdr"}).status_code == 200
    job, logs = started[-1], []
    with pytest.raises(RuntimeError, match="tray is open"):
        job.py_task(logs.append, lambda: False)
    assert "preset_file" not in job.meta and not any("[fallback]" in line for line in logs)


def test_a_failed_re_measure_keeps_the_batch_measured_preset(client, monkeypatch):
    srv = client.server
    srv.PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    (srv.PRESETS_DIR / "bdr-cmcmag-cn2-measured.json").write_text(json.dumps({"innerRadiusMm": 23.987, "outerRadiusMm": 57.989}))
    batch = {"id": "ONYX-5", "media": "bdr", "media_id": "CMCMAG/CN2", "calibrated": True, "calibrated_preset": "bdr-cmcmag-cn2-measured"}
    monkeypatch.setattr(srv, "_load_batch", lambda: batch)
    started = fake_drive(srv, monkeypatch, mid="CMCMAG-CN2-000")
    monkeypatch.setattr(srv.bdr_calibration, "subprocess_runner", lambda env, cwd: FakeDrive(srv.CALIB_DIR / "results", [NO_FIT, NO_FIT]))
    (srv.CALIB_DIR / "results").mkdir()
    assert client.post("/api/calibrate/geo", data={"media": "bdr"}).status_code == 200
    job, logs = started[-1], []
    with pytest.raises(RuntimeError):
        job.py_task(logs.append, lambda: False)
    assert "preset_file" not in job.meta and any("[kept]" in line and "bdr-cmcmag-cn2-measured" in line for line in logs)


def test_a_known_stock_replaces_an_old_timing_only_preset(client, monkeypatch):
    srv = client.server
    srv.PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    (srv.PRESETS_DIR / "bdr-old-measured.json").write_text(json.dumps({"measured": {"method": "zones"}, "trackPitchUm": 0.32}))
    (srv.PRESETS_DIR / "bdr-trimmed.json").write_text(json.dumps({"innerRadiusMm": 23.98, "outerRadiusMm": 57.98}))
    batch = {"id": "B1", "media": "bdr", "media_id": "CMCMAG/CN2", "calibrated": True, "calibrated_preset": "bdr-old-measured"}
    monkeypatch.setattr(srv, "_load_batch", lambda: batch)
    assert srv.calibrated_preset() == "bdre-25-cmcmag-cn2" and srv.work_preset() == "bdre-25-cmcmag-cn2"
    batch["calibrated_preset"] = "bdr-trimmed"  # one the owner made on purpose stays
    assert srv.calibrated_preset() == "bdr-trimmed"
    batch.update(calibrated=False, calibrated_preset="")  # a new batch of a known stock is ready at once
    assert srv.calibrated_preset() == "bdre-25-cmcmag-cn2"
    batch["media_id"] = "DAXONB/BR1"
    assert srv.calibrated_preset() == ""


# ───────────────────────── cancel ─────────────────────────


@pytest.mark.parametrize("child, stop_after, code", [
    ("import time; time.sleep(30)", 30.0, -15),
    ("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('deaf', flush=True); time.sleep(30)", 0.3, -9),
])
def test_cancel_ends_a_disc_probe_that_prints_nothing(tmp_path, monkeypatch, child, stop_after, code):
    """The runner looked for a cancel only after a line of output, so a silent (hung) disc-probe kept the drive."""
    monkeypatch.setattr(bc, "STOP_AFTER_S", stop_after, raising=False)
    start = time.monotonic()
    rc = bc.subprocess_runner(dict(os.environ), tmp_path)([sys.executable, "-c", child], lambda s: None, lambda: time.monotonic() - start > 0.8)
    assert rc == code and time.monotonic() - start < 10


def test_a_measurement_that_is_not_cancelled_keeps_all_its_output(tmp_path):
    out = []
    rc = bc.subprocess_runner(dict(os.environ), tmp_path)([sys.executable, "-c", "print('a'); print('b'); raise SystemExit(3)"], out.append, lambda: False)
    assert rc == 3 and out == ["a", "b"]
