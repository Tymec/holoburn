"""The fake disc-probe (docs/specs/mock-drive.md section 3.4, WP3): `python -m mock_drive.discprobe` stands in for
`python3 -m discprobe random|timing|geo|disexport|info`, and the app's calibration flow runs on it end to end.
Nothing here touches a drive. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_mock_discprobe.py
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bdr_calibration  # noqa: E402
import drive_backend  # noqa: E402
import server  # noqa: E402
from assistants import current_actor  # noqa: E402
from mock_drive import render  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, arm_fault, default_state, new_disc  # noqa: E402

DEV = "/dev/sr0"
DVD_SECTORS = 2_298_496
BD_SECTORS = 12_219_392


def written(kind="dvd", **over):
    if kind == "bd":
        return new_disc("written-bd", **over)
    return new_disc("dvd-r", state="finalized", written_sectors=DVD_SECTORS, **over)


def make_state(disc=None, profile="pioneer-bdr-ud03"):
    st = default_state(speed=200)
    st["drive"].update(profile=profile, tray="closed")
    if disc is None:
        st["discs"], st["drive"]["slot"] = {}, None
    else:
        st["discs"] = {"d1": disc}
        st["drive"]["slot"] = "d1"
    return st


class Rig:
    def __init__(self, tmp_path, state):
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.tmp = tmp_path
        self.backend = MockBackend(MockState(tmp_path / "mock" / "state.json", initial=state))
        self.state = self.backend.state

    def run(self, *args, timeout=60):
        """`python3 -m discprobe <args>` through the fake. Returns (rc, output)."""
        cmd = self.backend.job_command("calibrate-geo", ["python3", "-m", "discprobe", *map(str, args)])
        p = subprocess.run(cmd, env=self.backend.env(), cwd=str(self.tmp), capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr

    def arm(self, name, **args):
        with self.state.edit() as d:
            arm_fault(d, name, args)

    def results(self, kind):
        return sorted((self.tmp / "results").glob(f"{kind}-*"))

    def summary(self, kind="geo"):
        return json.loads((self.results(kind)[-1] / "summary.json").read_text())


@pytest.fixture()
def dvd(tmp_path):
    return Rig(tmp_path, make_state(written()))


@pytest.fixture()
def bd(tmp_path):
    return Rig(tmp_path, make_state(written("bd")))


# ---------------------------------------------------------------- wrapping


def test_job_command_wraps_discprobe_and_leaves_local_scripts(dvd):
    cmd = ["python3", "-m", "discprobe", "geo", "--drive", DEV]
    assert dvd.backend.job_command("calibrate-geo", cmd) == [sys.executable, "-m", "mock_drive.discprobe", "--", *cmd]
    # The two helper steps of the DVD export need the disc-probe package, so the mock stands in for them too.
    assert dvd.backend.job_command("calibrate-polyfit", ["python3", "/x/geo_polyfit.py", "a"]) == [
        sys.executable, "-m", "mock_drive.discprobe", "--", "polyfit", "a"]
    assert dvd.backend.job_command("generate", ["python3", "/x/make.py"]) == ["python3", "/x/make.py"]


def test_it_refuses_to_run_outside_the_mock():
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOLOBURN_MOCK")}
    env["PYTHONPATH"] = str(ROOT / "app")
    p = subprocess.run([sys.executable, "-m", "mock_drive.discprobe", "--", "python3", "-m", "discprobe", "info"],
                       env=env, capture_output=True, text=True)
    assert p.returncode == 2 and "HOLOBURN_MOCK=1" in p.stdout


def test_unknown_subcommand_is_an_error(dvd):
    rc, out = dvd.run("frobnicate")
    assert rc == 2 and "frobnicate" in out


# ---------------------------------------------------------------- info


def test_info_prints_what_the_app_parses(dvd):
    rc, out = dvd.run("info", "--drive", DEV)
    assert rc == 0
    expected = render.discprobe_info(dvd.state.snapshot(), DEV).strip()
    assert out.strip().split("dump:")[0] == expected.split("dump:")[0]  # only the dump folder (the cwd) differs
    assert "BDR-UD03" in out


# ---------------------------------------------------------------- random


def test_random_writes_a_sparse_iso_of_the_real_size(tmp_path):
    r = Rig(tmp_path, make_state())
    target = tmp_path / "random.iso.part"
    rc, out = r.run("random", "--output", target)
    assert rc == 0, out
    assert target.stat().st_size == DVD_SECTORS * 2048
    assert "ISO ready" in out and "100%" in out
    assert target.stat().st_blocks * 512 < 8 * 1024 * 1024  # a hole, not 4.7 GB on disk
    assert target.read_bytes()[:4096] != b"\0" * 4096  # a real random head


def test_random_sectors_option_and_seed(tmp_path):
    r = Rig(tmp_path, make_state())
    a, b = tmp_path / "a.iso", tmp_path / "b.iso"
    assert r.run("random", "--output", a, "--sectors", "4096", "--seed", "7")[0] == 0
    assert r.run("random", "--output", b, "--sectors", "4096", "--seed", "7")[0] == 0
    assert a.stat().st_size == 4096 * 2048 and a.read_bytes() == b.read_bytes()


def test_random_bd_is_checked_against_the_single_layer_size(tmp_path):
    r = Rig(tmp_path, make_state())
    rc, out = r.run("random", "--output", tmp_path / "x.iso", "--media", "bd", "--sectors", BD_SECTORS + 1)
    assert rc == 1 and "do not fit on a single-layer Blu-ray" in out
    rc, out = r.run("random", "--output", tmp_path / "y.iso", "--media", "bd")
    assert rc == 0 and (tmp_path / "y.iso").stat().st_size == BD_SECTORS * 2048


def test_random_needs_output(tmp_path):
    rc, out = Rig(tmp_path, make_state()).run("random")
    assert rc == 2 and "--output" in out


def test_random_disk_full_fault(tmp_path):
    r = Rig(tmp_path, make_state())
    r.arm("disk_full")
    rc, out = r.run("random", "--output", tmp_path / "r.iso.part")
    assert rc == 1 and "No space left on device" in out
    assert "disk_full" not in r.state.snapshot()["faults"]  # once
    assert r.run("random", "--output", tmp_path / "r2.iso.part")[0] == 0  # the next run is fine


# ---------------------------------------------------------------- timing


def test_timing_needs_a_written_disc(tmp_path):
    blank = Rig(tmp_path / "blank", make_state(new_disc("dvd-r")))
    assert "is blank" in blank.run("timing", "--drive", DEV)[1]
    for name, state in (("empty", make_state()), ("open", None)):
        st = state if state is not None else make_state(written())
        if name == "open":
            st["drive"]["tray"] = "open"
        rc, out = Rig(tmp_path / name, st).run("timing", "--drive", DEV)
        assert rc == 1 and "no disc in the drive" in out


def test_timing_writes_a_summary(dvd):
    rc, out = dvd.run("timing", "--drive", DEV, "--speed", "2")
    assert rc == 0, out
    s = dvd.summary("timing")
    assert 20.5 < s["period"]["rotation"]["period_ms"] < 21.0 and s["identity"]["drive"].startswith("PIONEER")
    assert (dvd.results("timing")[-1] / "events.csv").exists()


def test_a_missing_drive_is_refused(tmp_path):
    st = make_state(written())
    st["drive"]["connected"] = False
    rc, out = Rig(tmp_path, st).run("geo", "--drive", DEV)
    assert rc == 1 and "No such file or directory" in out


# ---------------------------------------------------------------- geo (DVD and BD fixtures)


def test_geo_dvd_writes_the_run_the_app_reads(dvd):
    rc, out = dvd.run("geo", "--drive", DEV)
    assert rc == 0, out
    run = dvd.results("geo")[-1]
    assert run.name.startswith("geo-sr0-")
    s = dvd.summary()
    assert s["fit"]["u"] and s["fit"]["v"] and s["identity"]["disc"] == "MCC 03RG20" and s["mock"] is True
    assert (run / "targets.csv").read_text().count("\n") > 20
    assert "Fit: u=" in out
    status = asyncio.run(_calibrate_status(dvd))
    assert [g["name"] for g in status["geo_runs"]] == [run.name] and status["geo_runs"][0]["has_summary"]


async def _calibrate_status(rig):
    old = server.CALIB_DIR
    server.CALIB_DIR = rig.tmp
    try:
        return await server.calibrate_status()
    finally:
        server.CALIB_DIR = old


def test_geo_runs_differ_a_little_but_never_by_much(dvd):
    dvd.run("geo", "--drive", DEV)
    first = dvd.summary()["fit"]["v"]
    dvd.run("geo", "--drive", DEV)
    second = dvd.summary()["fit"]["v"]
    assert first != second and abs(first - second) / first < 1e-3
    assert len(dvd.results("geo")) == 2  # a second apart at least: never the same folder


def test_geo_bd_fixture_and_the_apps_gate(bd, tmp_path):
    rc, out = bd.run("geo", "--drive", DEV, "--media", "bd", "--speed", "4495", "--ranges", "1-2")
    assert rc == 0, out
    s = bd.summary()
    assert s["fit"]["media"] == "bd" and s["args"]["media"] == "bd" and s["args"]["speed"] == 4495
    verdict = bdr_calibration.assess(s, None)
    assert verdict.ok, verdict.message


def test_geo_refuses_the_wrong_kind_of_disc(tmp_path):
    dvd = Rig(tmp_path / "dvd", make_state(written()))
    bd = Rig(tmp_path / "bd", make_state(written("bd")))
    rc, out = dvd.run("geo", "--drive", DEV, "--media", "bd")
    assert rc == 1 and "not a Blu-ray disc" in out
    rc, out = bd.run("geo", "--drive", DEV)
    assert rc == 1 and "not a DVD disc" in out


def test_geo_medium_error_fault_dvd(dvd):
    dvd.arm("geo_medium_error", at=30)
    rc, out = dvd.run("geo", "--drive", DEV)
    assert rc == 1 and "MEDIUM ERROR 3/11/05" in out and "Don't burn from them" in out
    run = dvd.results("geo")[-1]
    failure = json.loads((run / "failure.json").read_text())
    assert "MEDIUM ERROR" in failure["reason"] and json.loads((run / "summary.json").read_text())["stopped"]
    assert "geo_medium_error" not in dvd.state.snapshot()["faults"]
    # the half run is not a result: export refuses it
    rc, out = dvd.run("disexport", "--geo", "latest", "--sectors", DVD_SECTORS, "--output", "p.json")
    assert rc == 1 and "No complete geo measurement" in out


def test_geo_medium_error_fault_bd_fails_the_apps_gate(bd):
    bd.arm("geo_medium_error")
    rc, out = bd.run("geo", "--drive", DEV, "--media", "bd")
    assert rc == 1 and "MEDIUM ERROR" in out
    run = bd.results("geo")[-1]
    verdict = bdr_calibration.assess(json.loads((run / "summary.json").read_text()), json.loads((run / "failure.json").read_text()))
    assert not verdict.ok


def test_a_scratched_disc_fails_geo_by_itself(tmp_path):
    r = Rig(tmp_path, make_state(new_disc("scratched")))
    rc, out = r.run("geo", "--drive", DEV)
    assert rc == 1 and "MEDIUM ERROR 3/11/05" in out


# ---------------------------------------------------------------- disexport


def test_disexport_dvd_writes_the_real_shape(dvd):
    assert dvd.run("geo", "--drive", DEV)[0] == 0
    rc, out = dvd.run("disexport", "--geo", "latest", "--output", "p.json", "--sectors", DVD_SECTORS)
    assert rc == 0, out
    doc = json.loads((dvd.tmp / "p.json").read_text())
    assert set(doc) == {"preset", "fit", "source"}
    p = doc["preset"]
    assert p["totalSectors"] == DVD_SECTORS and 23.5 < p["innerRadiusMm"] < 24.5 and 57 < p["outerRadiusMm"] < 59
    assert all(k in p for k in ("pitchLinear", "pitchQuadratic", "pitchCubic", "channelBitLengthNm", "id", "displayName"))
    assert "preset object in" in out


def test_disexport_is_never_identical_to_the_built_in_but_stable_for_one_run(dvd):
    dvd.run("geo", "--drive", DEV)
    dvd.run("disexport", "--geo", "latest", "--output", "a.json", "--sectors", DVD_SECTORS)
    dvd.run("disexport", "--geo", "latest", "--output", "b.json", "--sectors", DVD_SECTORS)
    a, b = (json.loads((dvd.tmp / n).read_text())["preset"] for n in ("a.json", "b.json"))
    assert a == b  # seeded by the run
    assert a["pitchQuadratic"] != 6.964795915429256e-05


def test_disexport_bd(bd):
    assert bd.run("geo", "--drive", DEV, "--media", "bd")[0] == 0
    rc, out = bd.run("disexport", "--geo", "latest", "--media", "bd", "--output", "bd.json", "--sectors", BD_SECTORS)
    assert rc == 0, out
    p = json.loads((bd.tmp / "bd.json").read_text())["preset"]
    assert p["totalSectors"] == BD_SECTORS and p["channelBitLengthNm"] == 74.5 and 57 < p["outerRadiusMm"] < 59


def test_disexport_errors(dvd):
    assert "needs --geo" in dvd.run("disexport")[1]
    assert "No complete geo measurement" in dvd.run("disexport", "--geo", "latest", "--sectors", 1)[1]
    dvd.run("geo", "--drive", DEV)
    assert "needs --sectors" in dvd.run("disexport", "--geo", "latest", "--output", "x.json")[1]
    rc, out = dvd.run("disexport", "--geo", "latest", "--media", "bd", "--sectors", 1, "--output", "x.json")
    assert rc == 1 and "does not match" in out


def test_disexport_install_adds_to_the_studio_presets_document(dvd):
    dvd.run("geo", "--drive", DEV)
    target = dvd.tmp / "presets.json"
    rc, out = dvd.run("disexport", "--geo", "latest", "--sectors", DVD_SECTORS, "--install", "--dis-presets", target,
                      "--id", "mine", "--name", "Mine")
    assert rc == 0, out
    doc = json.loads(target.read_text())
    assert doc["schemaVersion"] == 4 and [p["id"] for p in doc["dvdPresets"]] == ["mine"]
    dvd.run("disexport", "--geo", "latest", "--sectors", DVD_SECTORS, "--install", "--dis-presets", target, "--id", "mine")
    assert len(json.loads(target.read_text())["dvdPresets"]) == 1  # replaced, not doubled


# ---------------------------------------------------------------- the app's calibration flow on the fake


@pytest.fixture()
def app_rig(tmp_path, monkeypatch):
    calib, presets = tmp_path / "calibration", tmp_path / "presets"
    calib.mkdir()
    presets.mkdir()
    monkeypatch.setattr(server, "CALIB_DIR", calib)
    monkeypatch.setattr(server, "PRESETS_DIR", presets)
    monkeypatch.setattr(server, "DISC_DEVICE", DEV)
    monkeypatch.setattr(server, "BATCHES_FILE", tmp_path / "batches.json", raising=False)
    server.forget_disc_id_read()

    def install(disc):
        r = Rig(tmp_path, make_state(disc))
        monkeypatch.setattr(drive_backend, "_backend", r.backend)
        return r

    yield install
    server.forget_disc_id_read()


def run_flow(coro_fn, *args, **kw):
    async def go():
        tok = current_actor.set(None)
        try:
            return await coro_fn(*args, **kw)
        finally:
            current_actor.reset(tok)

    return asyncio.run(go())


async def finish(job_dict, tries=1200):
    job = server.JOBS[job_dict["id"]]
    for _ in range(tries):
        if job.status in ("done", "failed", "cancelled"):
            return job
        await asyncio.sleep(0.1)
    raise AssertionError(f"job did not finish: {job.logs[-5:]}")


def test_calibration_wizard_dvd_end_to_end(app_rig):
    r = app_rig(new_disc("dvd-r"))  # a blank first: the random ISO needs no drive

    async def flow():
        job = await finish(await server.calibrate_random())
        assert job.status == "done", job.logs[-5:]
        assert (server.CALIB_DIR / "random.iso").stat().st_size == DVD_SECTORS * 2048
        with r.state.edit() as d:  # the burned calibration disc
            d["discs"]["d1"] = written()
        job = await finish(await server.calibrate_timing(speed="2"))
        assert job.status == "done", job.logs[-5:]
        job = await finish(await server.calibrate_geo(speed=None, media="dvd"))
        assert job.status == "done", job.logs[-5:]
        job = await finish(await server.calibrate_export(preset_name="My DVD-R", sectors=DVD_SECTORS, quadratic=False))
        assert job.status == "done", job.logs[-5:]
        return await server.calibrate_status()

    status = run_flow(flow)
    assert len(status["geo_runs"]) == 1 and len(status["timing_runs"]) == 1 and status["random_iso_exists"]
    exported = json.loads((server.PRESETS_DIR / "My-DVD-R.json").read_text())
    assert exported["preset"]["totalSectors"] == DVD_SECTORS
    assert server._load_batch().get("calibrated") is True


def test_calibration_dvd_export_with_the_polyfit_step(app_rig, tmp_path, monkeypatch):
    app_rig(written())
    probe = tmp_path / "disc-probe"  # the main image has the real script: the mock drive must not run it
    (probe / "tools").mkdir(parents=True)
    (probe / "tools" / "geo_polyfit.py").write_text("raise SystemExit('the real script ran')")
    monkeypatch.setattr(server, "DISC_PROBE_DIR", probe)

    async def flow():
        job = await finish(await server.calibrate_geo(speed=None, media="dvd"))
        assert job.status == "done", job.logs[-5:]
        job = await finish(await server.calibrate_export(preset_name="Quad", sectors=DVD_SECTORS, quadratic=True))
        return job

    assert run_flow(flow).status == "done"
    assert list(server.CALIB_DIR.glob("Quad-correction.json"))
    assert (server.PRESETS_DIR / "Quad.json").exists()


def test_calibration_bdr_end_to_end_saves_a_measured_preset(app_rig):
    app_rig(written("bd"))

    async def flow():
        job = await finish(await server.calibrate_geo(speed="4495", media="bdr"))
        return job

    job = run_flow(flow)
    assert job.status == "done", job.logs[-8:]
    result = job.meta["result"]
    assert result["ok"], result
    saved = json.loads(Path(result["preset_file"]).read_text())
    assert saved["totalSectors"] == BD_SECTORS or saved.get("mediaType") in ("bdr", "BD-R", "bd-r")


def test_calibration_bdr_default_reads_the_constant_spin_part_first(app_rig):
    app_rig(written("bd"))

    async def flow():
        return await finish(await server.calibrate_geo(speed=None, media="bdr"))

    job = run_flow(flow)
    assert job.status == "done", job.logs[-8:]
    assert job.meta["result"]["ok"] and len(job.meta["result"]["attempts"]) == 1
    assert any(line.startswith("$ ") and "--ref-lba" in line and "--speed 26970" in line for line in job.logs)


def test_calibration_geo_fault_reaches_the_job_log(app_rig):
    r = app_rig(written())
    r.arm("geo_medium_error", at=20)

    async def flow():
        return await finish(await server.calibrate_geo(speed=None, media="dvd"))

    job = run_flow(flow)
    assert job.status == "failed" and any("MEDIUM ERROR" in line for line in job.logs)


def test_calibration_random_disk_full_removes_the_part_file(app_rig):
    r = app_rig(None)
    r.arm("disk_full")

    async def flow():
        return await finish(await server.calibrate_random())

    job = run_flow(flow)
    assert job.status == "failed" and any("No space left" in line for line in job.logs)
    assert not list(server.CALIB_DIR.glob("random.iso*"))
