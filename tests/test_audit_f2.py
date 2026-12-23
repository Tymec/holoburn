"""Audit 2026-12-23, package F2: calibration and disc presets. No drive, disc or GPU."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bdr_calibration  # noqa: E402
import bluray  # noqa: E402
import cd_rings  # noqa: E402
import iso_cleanup  # noqa: E402
import mixtape  # noqa: E402
import server  # noqa: E402
from dvd_geometry import BUILTIN_DVD_GEOMETRY, dvd_geometry  # noqa: E402

BUILTIN_ID = "verbatim-dvd-r-azo-43523"
OTHER = {"totalSectors": 2000000, "innerRadiusMm": 30.0, "outerRadiusMm": 50.0}


def write(folder, name, doc):
    (folder / f"{name}.json").write_text(json.dumps(doc))


def test_an_uploaded_files_inner_id_never_replaces_a_builtin(tmp_path):
    write(tmp_path, "mine", {"dvdPresets": [{"id": BUILTIN_ID, **OTHER}, {"id": "own-id", **OTHER}]})
    assert dvd_geometry(BUILTIN_ID, tmp_path) == BUILTIN_DVD_GEOMETRY[BUILTIN_ID]
    assert dvd_geometry(f"file:mine:{BUILTIN_ID}", tmp_path)["innerRadiusMm"] == 30.0
    assert dvd_geometry("own-id", tmp_path)["innerRadiusMm"] == 30.0


def test_a_files_name_beats_another_files_inner_id(tmp_path):
    write(tmp_path, "a-first", {"dvdPresets": [{"id": "z-named", **OTHER}]})
    write(tmp_path, "z-named", {"dvdPresets": [{"id": "x", **OTHER, "innerRadiusMm": 25.0}]})
    assert dvd_geometry("z-named", tmp_path)["innerRadiusMm"] == 25.0


def test_a_file_named_like_a_builtin_still_overrides_it(tmp_path):  # owner decision: unchanged
    write(tmp_path, BUILTIN_ID, {"preset": {"id": "x", **OTHER}})
    assert dvd_geometry(BUILTIN_ID, tmp_path)["innerRadiusMm"] == 30.0


def test_a_deleted_file_preset_does_not_fall_back_to_another(tmp_path):
    write(tmp_path, "mine", {"dvdPresets": [{"id": BUILTIN_ID, **OTHER}, {"id": "own-id", **OTHER}]})
    for pid in (f"file:gone:{BUILTIN_ID}", "file:gone:own-id"):
        with pytest.raises(ValueError):
            dvd_geometry(pid, tmp_path)
        assert not iso_cleanup._preset_available(pid, tmp_path)
    assert iso_cleanup._preset_available("file:mine:own-id", tmp_path)
    with pytest.raises(ValueError):
        bluray.load_bdr_preset_geometry("file:gone:bd-r-mine", tmp_path)
    assert mixtape._loaded_geometry("file:gone:bd-r-mine", tmp_path) is None


# ── Calibration (05-1 to 05-4, 05-8) ────────────────────────────────────────


def test_rings_that_fail_are_not_counted_and_a_not_ready_drive_stops_the_job(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    cmds: list = []

    def runner(cmd, emit, cancelled):
        cmds.append(cmd)
        folder = results / f"geo-{len(cmds)}"
        folder.mkdir()
        if len(cmds) == 1:
            write(folder, "partial", {"fit": {}})
        if len(cmds) == 3:
            write(folder, "failure", {"reason": "No disc in the drive"})
        return 1

    stopped: list = []
    made = cd_rings.run_rings(["geo"], cd_rings.ring_plan(None), results, runner, lambda x: None, lambda: False, stopped)
    assert made == ["geo-1"] and len(cmds) == 3 and stopped == ["No disc in the drive."]


@pytest.fixture
def calib(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "CALIB_DIR", tmp_path)
    monkeypatch.setattr(server, "PRESETS_DIR", tmp_path / "presets")
    monkeypatch.setattr(server, "_load_batch", lambda: {"id": "B", "media": "dvd"})
    (tmp_path / "presets").mkdir()
    (tmp_path / "results").mkdir()
    return tmp_path


def geo_run(calib, name, batch=None, status="done", media="cd", age=0):
    run = calib / "results" / name
    run.mkdir()
    write(run, "summary", {"fit": {"media": media, "completion_status": "target_reached"}})
    (run / "targets.csv").write_text("")
    if batch:
        write(run, "holoburn", {"batch_id": batch, "status": status, "media": media})
    stamp = time.time() - age
    os.utime(run, (stamp, stamp))
    return run


def refused(call) -> str:
    with pytest.raises(server.HTTPException) as err:
        call()
    assert err.value.status_code == 400
    return str(err.value.detail)


def test_after_a_failed_ring_job_older_rings_are_not_used(calib):
    geo_run(calib, "geo-old", age=1000)
    write(calib, "cd-rings-last", {"runs": [], "finished_at": time.time() - 10, "batch_id": "B"})
    assert "no usable ring" in refused(lambda: server._cd_geo_rings(None))
    geo_run(calib, "geo-new")  # a single run after the job
    assert "geo-new" in [p.name for p in server._cd_geo_rings(None)]


def test_cd_rings_of_another_batch_are_never_used(calib):
    geo_run(calib, "geo-a", batch="A")
    assert "No usable CD measurement" in refused(lambda: server._cd_geo_rings(None))
    assert "batch A" in refused(lambda: server._cd_geo_rings("geo-a"))
    geo_run(calib, "geo-b-old", batch="B", age=30 * 86400)  # reusing this batch's older run is allowed
    assert [p.name for p in server._cd_geo_rings(None)] == ["geo-b-old"]


@pytest.mark.parametrize("batch,status,why", [("A", "done", "batch A"), ("B", "failed", "failed")])
def test_the_dvd_export_refuses_another_batchs_or_a_failed_run(calib, monkeypatch, batch, status, why):
    run = geo_run(calib, "geo-x", batch=batch, status=status, media="dvd")
    monkeypatch.setattr(server, "_latest_dvd_geo", lambda: run / "summary.json")
    monkeypatch.setattr(server, "_apply_along_track", lambda *a: [])
    assert why in refused(lambda: server._dvd_geo_for_export(None))
    monkeypatch.setattr(server, "_latest_dvd_geo", lambda: None)
    assert why in refused(lambda: server._dvd_geo_for_export(None))


def test_the_dvd_export_names_the_run_it_uses(calib, monkeypatch):
    run = geo_run(calib, "geo-x", batch="B", media="dvd")
    monkeypatch.setattr(server, "_latest_dvd_geo", lambda: run / "summary.json")
    monkeypatch.setattr(server, "_apply_along_track", lambda *a: [])
    assert "geo-x" in server._dvd_geo_for_export(None)[1][-1]


def test_a_geo_job_records_its_batch_and_a_rename_moves_it(calib):
    run = calib / "results" / "geo-new"
    run.mkdir()
    server._record_geo_runs(server.Job(id="j", kind="calibrate-geo", title="t", cmd=[], cwd=str(calib), status="failed",
                                       meta={"batch_id": "A", "media": "dvd"}), set())
    server._rename_geo_run_batch("A", "A2")
    assert server._geo_run_record(run) == {"batch_id": "A2", "status": "failed", "media": "dvd"}


def export(monkeypatch, media="dvd", quadratic=False, disc="dvd"):
    async def in_drive():
        return "", disc, False

    started: list = []
    monkeypatch.setattr(server, "_disc_in_drive_media", in_drive)
    monkeypatch.setattr(server, "start_job", lambda *a, **k: started.append(a))
    monkeypatch.setattr(server, "_job_with_notes", lambda job, notes: {})
    asyncio.run(server.calibrate_export(preset_name="q", sectors=None, quadratic=quadratic, media=media, geo_runs=None))
    return started[0][2]


def test_an_old_quadratic_correction_is_not_applied_and_a_failed_fit_fails_the_export(calib, monkeypatch):
    run = geo_run(calib, "geo-x", media="dvd")
    geo_run(calib, "geo-newer-but-not-used", media="bd")
    (calib / "q-correction.json").write_text("{}")
    tool = calib / "probe" / "tools" / "geo_polyfit.py"
    tool.parent.mkdir(parents=True)
    tool.write_text("")
    monkeypatch.setattr(server, "DISC_PROBE_DIR", calib / "probe")
    monkeypatch.setattr(server, "_dvd_geo_for_export", lambda names: (str(run / "summary.json"), [], False))
    seen: list = []

    def fail(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(server.subprocess, "run", fail)
    with pytest.raises(server.HTTPException) as err:
        export(monkeypatch, quadratic=True)
    assert err.value.status_code == 500 and str(run) in seen[0] and not (calib / "q-correction.json").exists()
    monkeypatch.setattr(server, "DISC_PROBE_DIR", calib / "none")
    (calib / "q-correction.json").write_text("{}")
    assert "--correction" not in export(monkeypatch, quadratic=True)


@pytest.mark.parametrize("media", ["bdr", None])
def test_the_export_refuses_a_bdr(calib, monkeypatch, media):
    with pytest.raises(server.HTTPException) as err:
        export(monkeypatch, media=media, disc="bdr")
    assert err.value.status_code == 400 and "BD-R" in err.value.detail


@pytest.mark.parametrize("batch_media,preset,marked", [("dvd", "bdr-x-measured", False), ("bdr", "my-dvd", False),
                                                       (None, "bdr-x-measured", True), ("dvd", "my-dvd", True)])
def test_a_calibration_only_marks_a_batch_of_its_own_kind(calib, monkeypatch, batch_media, preset, marked):
    saved: list = []
    monkeypatch.setattr(server, "_job_batch", lambda job: {"id": "B", "media": batch_media})
    monkeypatch.setattr(server, "_save_batch", saved.append)
    job = server.Job(id="j", kind="calibrate-geo", title="t", cmd=[], cwd=str(calib), meta={"preset_file": preset})
    server._mark_batch_calibrated(job)
    assert bool(saved) is marked
    assert marked or any("[warning]" in line for line in job.logs)


def test_a_bdr_fit_with_unsure_turns_is_refused():
    verdict = bdr_calibration.assess({"fit": {"media": "bd", "completion_status": "unwrap_ambiguous"}})
    assert not verdict.ok and "whole turns" in verdict.message
