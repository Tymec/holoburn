"""A real burn cut off by a stop or a crash of the server used its disc: the next start logs it, with its serial.

No drive: the "burn program" is a small Python script that prints what growisofs prints.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_burn_batch_safety import batch, client, new_batch  # noqa: E402,F401
from test_disc_id_b import stamped_iso  # noqa: E402
from disc_id import read_id_from  # noqa: E402

CHECKS = "Executing 'builtin_dd if=d.iso of=/dev/null obs=32k seek=0'"
SPEED = '/dev/null: "Current Write Speed" is 4.1x1352KBps.'
WRITES = "    1048576/8388608 (12.5%) @4.0x, remaining 1:00 RBU 100.0% UBU  99.8%"


@pytest.fixture()
def rig(client, monkeypatch):
    srv = client.srv
    monkeypatch.undo()  # the client fixture stubs _run_job: the real one runs here
    for name, path in (("DATA_DIR", client.tmp), ("OUTPUTS_DIR", client.tmp / "outputs"), ("CALIB_DIR", client.tmp / "calibration"),
                       ("BATCHES_FILE", client.tmp / "batches.json"), ("BATCH_FILE", client.tmp / "batch.json"),
                       ("BACKUPS_DIR", client.tmp / "backups"), ("MIXTAPE_DIR", client.tmp / "mixtape"),
                       ("SETTINGS_FILE", client.tmp / "settings.json"), ("PRESET_META_FILE", client.tmp / "preset_meta.json")):
        monkeypatch.setattr(srv, name, path)
    monkeypatch.setattr(srv, "DISC_DEVICE", "/dev/null")
    monkeypatch.setattr(srv, "JOBS", {})
    monkeypatch.setattr(srv, "JOB_ORDER", [])
    monkeypatch.setattr(srv, "_drive_stuck", lambda: False)
    monkeypatch.setattr(srv.drive_backend, "guarded_job_command", lambda _be, _kind, cmd: cmd)

    async def nothing(job):
        return None

    monkeypatch.setattr(srv, "_note_rw_disc_serial", nothing)
    d = client.tmp / "outputs" / "disc-a"
    d.mkdir()
    client.iso = stamped_iso(d / "d.iso")
    new_batch(client, "AAA-1")
    return client


def records(c):
    return list(c.tmp.glob("burn-in-progress-*"))


def burn_job(c, *lines, then="import time; time.sleep(60)", **meta):
    code = "\n".join([*(f"print({line!r}, flush=True)" for line in lines), then])
    return c.srv.Job(id="j1", kind="burn", title="Burn d.iso", cmd=[sys.executable, "-c", code], cwd=str(c.tmp), uses_drive=True,
                     meta={"iso": "d.iso", "iso_path": str(c.iso), "output_id": "disc-a", "media_type": "dvd", "media_id": "MID",
                           "batch_id": "AAA-1", "stamp_serial": True, **meta})


def run(c, job, until=None):
    """Run the job until `until(job)`, then the server stops (the task is cancelled, as uvicorn does it). Without
    `until` the job runs to its end."""
    async def go():
        c.srv.DRIVE_LOCK = asyncio.Lock()
        task = asyncio.create_task(c.srv._run_job(job))
        if until is None:
            await asyncio.wait_for(task, 30)
            return
        for _ in range(500):
            if until(job) or task.done():
                break
            await asyncio.sleep(0.02)
        proc = job._proc
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()

    before = c.srv.DRIVE_LOCK
    try:
        asyncio.run(go())
    finally:
        c.srv.DRIVE_LOCK = before


def writing(c):
    return lambda job: any(json.loads(p.read_text())["writing"] for p in records(c))


def test_a_burn_cut_off_by_a_stop_is_logged_as_void_with_its_serial(rig):
    job = burn_job(rig, CHECKS, SPEED, WRITES)
    run(rig, job, until=lambda j: WRITES in j.logs)
    serial = job.meta["disc_serial"]
    assert job.status == "running" and batch(rig, "AAA-1")["void_discs"] == 0
    rig.srv._clean_up_after_a_stop()
    b = batch(rig, "AAA-1")
    assert (b["void_discs"], b["burned_good"], len(b["history"])) == (1, 0, 1)
    e = b["history"][-1]
    assert e["disc_serial"] == serial and e["output_id"] == "disc-a" and e["disc_no"] == 1 and e["outcome"] == "void"
    assert "interrupted" in e["label"] and e["ts"] == int(job.started_at)
    assert rig.srv.find_by_disc_serial(serial) is not None
    assert read_id_from(rig.iso).disc_serial is None and records(rig) == []
    rig.srv._clean_up_after_a_stop()
    assert batch(rig, "AAA-1")["void_discs"] == 1
    r = rig.post(f"/api/batches/entry/{e['id']}", data={"outcome": "good"})  # the owner can correct it
    assert r.status_code == 200 and batch(rig, "AAA-1")["burned_good"] == 1 and batch(rig, "AAA-1")["void_discs"] == 0


def test_a_stop_before_writing_uses_no_disc(rig):
    run(rig, burn_job(rig, CHECKS), until=lambda j: CHECKS in j.logs)
    assert len(records(rig)) == 1
    rig.srv._clean_up_after_a_stop()
    b = batch(rig, "AAA-1")
    assert b["void_discs"] == 0 and b["history"] == [] and records(rig) == []


@pytest.mark.parametrize("then, good, void", [("", 1, 0), ("raise SystemExit(1)", 0, 1)])
def test_a_burn_that_ends_leaves_no_record(rig, then, good, void):
    run(rig, burn_job(rig, SPEED, WRITES, then=then))
    rig.srv._clean_up_after_a_stop()
    b = batch(rig, "AAA-1")
    assert (b["burned_good"], b["void_discs"], len(b["history"])) == (good, void, 1) and records(rig) == []


def test_a_test_burn_leaves_no_record(rig):
    run(rig, burn_job(rig, SPEED, WRITES, dummy=True, stamp_serial=False), until=lambda j: WRITES in j.logs)
    assert records(rig) == []


def test_an_interrupted_rewrite_replaces_the_count_of_its_slot(rig):
    srv = rig.srv
    b = srv._batch_by_id("AAA-1")
    b.update(rewritable=True, total=3, burned_good=1, slots={"2": "BBBBBBB3"},
             history=[{"id": "e1", "ts": 10, "outcome": "good", "disc_no": 2, "disc_serial": "BBBBBBB3"}])
    srv._save_batch(b)
    run(rig, burn_job(rig, SPEED, WRITES, disc_no=2, rw_serial="BBBBBBB3"), until=writing(rig))
    srv._clean_up_after_a_stop()
    b = batch(rig, "AAA-1")
    assert (b["burned_good"], b["void_discs"]) == (0, 1)
    assert b["history"][0]["rewritten"] is True and b["history"][1]["disc_no"] == 2 and b["history"][1]["disc_serial"] == "BBBBBBB3"


def test_a_batch_renamed_during_the_burn_still_gets_it(rig):
    srv = rig.srv
    job = burn_job(rig, SPEED, WRITES)
    srv.JOBS[job.id] = job
    run(rig, job, until=writing(rig))
    assert rig.post("/api/batch", data={"code": "BBB-2"}).status_code == 200
    srv.JOBS.clear()
    srv._clean_up_after_a_stop()
    assert batch(rig, "BBB-2")["void_discs"] == 1


def test_a_burn_logged_just_before_the_stop_is_not_logged_twice(rig, monkeypatch):
    monkeypatch.setattr(rig.srv, "_clear_burn_record", lambda job: None)
    run(rig, burn_job(rig, SPEED, WRITES, then=""))
    assert len(records(rig)) == 1
    rig.srv._clean_up_after_a_stop()
    b = batch(rig, "AAA-1")
    assert (b["burned_good"], b["void_discs"], len(b["history"])) == (1, 0, 1)


def test_a_damaged_record_is_kept_aside_and_never_stops_the_start(rig, capsys):
    (rig.tmp / "burn-in-progress-x.json").write_text("{ cut")
    rig.srv._clean_up_after_a_stop()
    assert [p.name for p in records(rig)] == ["burn-in-progress-x.damaged"] and "damaged" in capsys.readouterr().out
