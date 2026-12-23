"""A finished disc is always logged as what it is: with a full disk at the end of the burn, a stop just after it, a cancel
that comes too late, or a disc of another kind than its batch. No drive: see tests/test_interrupted_burn.py."""

from __future__ import annotations

import asyncio
import errno
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_burn_batch_safety import batch, client, new_batch  # noqa: E402,F401
from test_interrupted_burn import SPEED, WRITES, burn_job, records, rig, run  # noqa: E402,F401


def full_disk(rig, monkeypatch):
    """Every write of the batch files fails until the returned dict's "on" is False."""
    real, state = rig.srv._write_json_atomic, {"on": True}

    def write(path, *a, **k):
        if state["on"] and Path(path).name in ("batches.json", "batch.json"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, *a, **k)

    monkeypatch.setattr(rig.srv, "_write_json_atomic", write)
    return state


def counts(b):
    return b["burned_good"], b["void_discs"], len(b["history"])


@pytest.mark.parametrize("then, status, want", [("", "done", (1, 0, 1)), ("raise SystemExit(1)", "failed", (0, 1, 1))])
def test_a_full_disk_at_the_end_keeps_the_result_for_the_next_start(rig, monkeypatch, then, status, want):
    disk = full_disk(rig, monkeypatch)
    job = burn_job(rig, SPEED, WRITES, then=then)
    run(rig, job)
    assert job.status == status and job._over and job.finished_at
    assert any("batch log could not be written" in line for line in job.logs)
    assert [p.name for p in records(rig)] == [f"burn-in-progress-j1.{status}.json"]
    disk["on"] = False
    rig.srv._clean_up_after_a_stop()  # the next start (the job is gone from memory)
    b = batch(rig, "AAA-1")
    assert counts(b) == want and records(rig) == []
    assert "interrupted" not in b["history"][0]["label"] and not b["history"][0].get("interrupted")
    assert b["history"][0]["disc_serial"] == job.meta["disc_serial"]
    rig.srv._clean_up_after_a_stop()
    assert counts(batch(rig, "AAA-1")) == want


def test_an_unlogged_burn_is_logged_as_soon_as_the_disk_has_room(rig, monkeypatch):
    disk = full_disk(rig, monkeypatch)
    job = burn_job(rig, SPEED, WRITES, then="")
    rig.srv.JOBS[job.id] = job
    run(rig, job)
    disk["on"] = False
    assert counts(batch(rig, "AAA-1")) == (1, 0, 1)  # reading the batches tries again
    assert not job._unlogged and records(rig) == []
    assert counts(batch(rig, "AAA-1")) == (1, 0, 1)


def test_a_good_burn_whose_file_cannot_be_renamed_is_never_called_void(rig, monkeypatch):
    full_disk(rig, monkeypatch)
    real = rig.srv.os.replace

    def replace(a, b, *x, **k):
        if ".done." in str(b):
            raise OSError(errno.EIO, "I/O error")
        return real(a, b, *x, **k)

    monkeypatch.setattr(rig.srv.os, "replace", replace)
    job = burn_job(rig, SPEED, WRITES, then="")
    run(rig, job)
    assert job.status == "done" and records(rig) == [] and any("log the disc yourself" in line for line in job.logs)


def test_a_stop_right_after_the_burn_program_ended_logs_a_good_disc(rig, monkeypatch):
    def stuck(job, running=False):
        raise asyncio.CancelledError  # the server stops while the job tidies up

    monkeypatch.setattr(rig.srv, "_release_burn_serial", stuck)
    job = burn_job(rig, SPEED, WRITES, then="")
    with pytest.raises(asyncio.CancelledError):
        run(rig, job)
    rig.srv._clean_up_after_a_stop()
    assert counts(batch(rig, "AAA-1")) == (1, 0, 1)


def test_a_cancel_that_comes_after_the_disc_was_finished_changes_nothing(rig):
    job = burn_job(rig, SPEED, WRITES, then="import signal, time\nsignal.signal(signal.SIGTERM, lambda *a: None)\nprint('armed', flush=True)\ntime.sleep(1)")
    rig.srv.JOBS[job.id] = job

    async def go():
        rig.srv.DRIVE_LOCK = asyncio.Lock()
        task = asyncio.create_task(rig.srv._run_job(job))
        while "armed" not in job.logs:
            await asyncio.sleep(0.02)
        await rig.srv.cancel_job(job.id)
        await asyncio.wait_for(task, 30)

    before = rig.srv.DRIVE_LOCK
    try:
        asyncio.run(go())
    finally:
        rig.srv.DRIVE_LOCK = before
    assert job.status == "done" and counts(batch(rig, "AAA-1")) == (1, 0, 1)


def test_a_cancelled_burn_is_still_void(rig):
    job = burn_job(rig, SPEED, WRITES)
    rig.srv.JOBS[job.id] = job

    async def go():
        rig.srv.DRIVE_LOCK = asyncio.Lock()
        task = asyncio.create_task(rig.srv._run_job(job))
        while WRITES not in job.logs:
            await asyncio.sleep(0.02)
        d = await rig.srv.cancel_job(job.id)
        assert d["status"] == "cancelled" and d["over"] is False  # the program has not stopped yet
        await asyncio.wait_for(task, 30)

    before = rig.srv.DRIVE_LOCK
    try:
        asyncio.run(go())
    finally:
        rig.srv.DRIVE_LOCK = before
    assert job.status == "cancelled" and job._over and counts(batch(rig, "AAA-1")) == (0, 1, 1)


def test_the_last_status_comes_after_the_batch_log(rig):
    job = burn_job(rig, SPEED, WRITES, then="")
    rig.srv.JOBS[job.id] = job
    seen = []

    async def go():
        rig.srv.DRIVE_LOCK = asyncio.Lock()
        res = await rig.srv.stream_job(job.id)

        async def read():
            async for part in res.body_iterator:
                if part.startswith("data:"):
                    msg = json.loads(part[5:])
                    if msg["type"] == "status":
                        seen.append((msg["status"], msg["over"], counts(rig.srv._load_batch())[0]))

        reader = asyncio.create_task(read())
        await asyncio.sleep(0)
        await rig.srv._run_job(job)
        await asyncio.wait_for(reader, 10)

    before = rig.srv.DRIVE_LOCK
    try:
        asyncio.run(go())
    finally:
        rig.srv.DRIVE_LOCK = before
    assert seen[-1] == ("done", True, 1) and [s[1] for s in seen].count(True) == 1


def test_an_error_after_the_run_does_not_leave_the_job_open(rig, monkeypatch):
    def broken(job):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(rig.srv, "_record_test_burn", broken)
    job = burn_job(rig, SPEED, WRITES, then="")
    run(rig, job)
    assert job.status == "done" and job._over and counts(batch(rig, "AAA-1")) == (1, 0, 1)


def test_a_disc_of_another_kind_is_in_the_log_but_not_counted(rig):
    srv = rig.srv
    job = burn_job(rig, SPEED, WRITES, then="")
    job.meta["media_type"] = "cd"
    run(rig, job)
    b = batch(rig, "AAA-1")
    assert counts(b) == (0, 0, 1) and b["history"][0]["uncounted"] is True and "disc_no" not in b["history"][0]
    assert not b.get("media_id")
    assert any("not counted" in line for line in job.logs)
    e = b["history"][0]
    r = rig.post(f"/api/batches/entry/{e['id']}", data={"outcome": "void"})  # a new outcome moves no count
    assert r.status_code == 200 and counts(batch(rig, "AAA-1")) == (0, 0, 1)
    second = burn_job(rig, SPEED, WRITES, then="")
    second.id = "j2"
    run(rig, second)
    b = batch(rig, "AAA-1")
    assert counts(b) == (1, 0, 2) and b["history"][-1]["disc_no"] == 1
    assert srv.other_kind_note(b, "dvd") == "" and "CD burn" in srv.other_kind_note(b, "cd")


def test_a_rewritten_disc_without_a_serial_counts_once_in_a_write_once_batch(rig):
    for i in range(2):
        job = burn_job(rig, SPEED, WRITES, then="")
        job.id = f"rw{i}"
        job.meta.update(stamp_serial=False, rw_disc=True, **({"rw_reused": True} if i else {}))
        run(rig, job)
    b = batch(rig, "AAA-1")
    assert counts(b) == (1, 0, 2) and b["history"][0]["rewritten"] and b["history"][1]["rewrite_of"] == b["history"][0]["id"]


@pytest.mark.parametrize("snap, want", [
    ({"no_disc": True}, {}),
    ({"is_blank": True, "guardrail": {"is_rewritable": True}}, {"rw_disc": True}),
    ({"guardrail": {"is_rewritable": True, "is_bdr": True}}, {"rw_disc": True, "rw_reused": True}),
    ({"guardrail": {"is_rewritable": False}}, {}),
])
def test_every_real_burn_notes_a_rewritable_disc(client, monkeypatch, snap, want):  # noqa: F811
    srv = client.srv

    class Drive:
        def present(self):
            return True

    async def probe():
        return snap

    monkeypatch.setattr(srv, "_drive", lambda: Drive())
    monkeypatch.setattr(srv, "_probe_drive_snapshot", probe)
    monkeypatch.setattr(srv, "_read_drive_tail", lambda: (0, None))
    job = srv.Job(id="r1", kind="burn", title="t", cmd=[], cwd=".", uses_drive=True, meta={})
    asyncio.run(srv._note_rw_disc_serial(job))
    assert {k: v for k, v in job.meta.items() if k.startswith("rw_")} == want
