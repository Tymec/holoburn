"""Batch counts, batch files, preset files and burns: nothing is lost, overwritten or counted on the wrong batch.

No drive, no ISO build and no burn program: the jobs stay queued and the "ISO" is a few bytes.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    for name, path in (
        ("PRESETS_DIR", tmp_path / "presets"),
        ("PRESET_META_FILE", tmp_path / "preset_meta.json"),
        ("BATCHES_FILE", tmp_path / "batches.json"),
        ("BATCH_FILE", tmp_path / "batch.json"),
        ("SETTINGS_FILE", tmp_path / "settings.json"),
        ("BACKUPS_DIR", tmp_path / "backups"),
        ("OUTPUTS_DIR", tmp_path / "outputs"),
        ("CALIB_DIR", tmp_path / "calibration"),
    ):
        monkeypatch.setattr(server, name, path)
        if name.endswith("_DIR"):
            path.mkdir()
    monkeypatch.setattr(server, "DISC_DEVICE", "/dev/null")
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "JOB_ORDER", [])
    monkeypatch.setattr(server, "_require_drive", lambda: None)

    async def never_run(job):
        return None

    async def fake_engine():
        return ""

    monkeypatch.setattr(server, "_run_job", never_run)
    monkeypatch.setattr(server, "_engine_presets_text", fake_engine)

    async def blank_disc():
        import bluray

        gr = bluray.analyze_drive_media(no_disc=False, is_blank=True, media_type="DVD-R", mid="", free_sectors=0)
        return {"no_disc": False, "is_blank": True, "drive_model": "T", "media_type": "DVD-R", "mid": "",
                "free_sectors": None, "capacity_sectors": None, "write_speeds": [], "guardrail": gr}

    monkeypatch.setattr(server, "_probe_drive_snapshot", blank_disc)
    with TestClient(server.app) as c:
        c.srv = server
        c.tmp = tmp_path
        yield c


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def new_batch(client, code, **data):
    ok(client.post("/api/batches", data={"name": "Verbatim DVD-R", "code": code, **data}))
    return code


def batch(client, bid):
    return next(b for b in ok(client.get("/api/batches"))["batches"] if b["id"] == bid)


def action(client, what):
    ok(client.post("/api/batch", data={"action": what}))


def output(client, name="disc-a"):
    d = client.srv.OUTPUTS_DIR / name
    d.mkdir()
    (d / "disc.iso").write_bytes(b"\0" * 4096)
    return name


def burn(client, item_id, **data):
    return client.post("/api/burn", data={"item_id": item_id, "force_override": "true", "engine": "growisofs", **data})


def preset(client, stem, **over):
    doc = {"dvdPresets": [{"id": "a", "totalSectors": 100_000, "innerRadiusMm": 24.0, "outerRadiusMm": 58.0, **over}]}
    p = client.srv.PRESETS_DIR / f"{stem}.json"
    p.write_text(json.dumps(doc))
    return p


def job_of(client, status, **meta):
    srv = client.srv
    return srv.Job(id="j1", kind="burn", title="Burn", cmd=[], cwd=str(client.tmp), status=status,
                   meta={"iso": "disc.iso", "media_type": "dvd", **meta})


# ───────────────────────── 1: batch files ─────────────────────────


def test_a_damaged_batches_file_is_kept_and_restored_from_the_backup(client):
    srv = client.srv
    new_batch(client, "AAA-1")
    action(client, "add_good")
    srv._auto_backup_data(force=True)
    srv.BATCHES_FILE.write_text("{ cut off")
    assert batch(client, "AAA-1")["burned_good"] == 1
    kept = list(client.tmp.glob("batches.damaged-*.json"))
    assert [p.read_text() for p in kept] == ["{ cut off"]


def test_a_restore_keeps_an_active_batch_that_is_newer_than_the_backup(client, monkeypatch):
    srv = client.srv
    srv._load_batches_store()
    srv._auto_backup_data(force=True)
    for z in srv.BACKUPS_DIR.glob("*.zip"):
        os.utime(z, (1, 1))  # the backup is older than the changes below
    monkeypatch.setattr(srv, "_auto_backup_data", lambda *a, **k: None)  # throttled: no newer backup
    new_batch(client, "AAA-1")
    action(client, "add_good")
    srv.BATCHES_FILE.write_text("")
    assert batch(client, "AAA-1")["burned_good"] == 1
    store = srv._load_batches_store()
    assert store["active_id"] == "AAA-1" and len(store["batches"]) == 2


def test_a_burn_whose_program_never_started_is_not_counted(client):
    srv = client.srv
    new_batch(client, "AAA-1")
    job = srv.Job(id="x1", kind="burn", title="x", cmd=["growisofs"], cwd=".", uses_drive=True, meta={"batch_id": "AAA-1"})
    job.status = "failed"
    srv._record_burn_in_batch(job)
    assert batch(client, "AAA-1")["void_discs"] == 0
    job._spawned = True
    srv._record_burn_in_batch(job)
    assert batch(client, "AAA-1")["void_discs"] == 1


def test_a_damaged_batches_file_without_a_backup_is_rebuilt_from_batch_json(client):
    srv = client.srv
    new_batch(client, "AAA-1")
    action(client, "add_good")
    for z in srv.BACKUPS_DIR.glob("*.zip"):
        z.unlink()
    srv.BATCHES_FILE.write_text("")
    assert batch(client, "AAA-1")["burned_good"] == 1
    assert list(client.tmp.glob("batches.damaged-*.json"))


def test_a_batches_file_that_cannot_be_read_raises_and_nothing_is_rebuilt(client):
    srv = client.srv
    new_batch(client, "AAA-1")
    before = srv.BATCH_FILE.read_text()
    srv.BATCHES_FILE.unlink()
    srv.BATCHES_FILE.mkdir()  # reading it is an OSError that is not "no such file"
    with pytest.raises(OSError):
        srv._load_batches_store()
    assert srv.BATCH_FILE.read_text() == before


def test_a_failed_write_leaves_the_old_batches_file(client, monkeypatch):
    srv = client.srv
    new_batch(client, "AAA-1")
    before = srv.BATCHES_FILE.read_text()

    def full(*args):
        raise OSError("No space left on device")

    monkeypatch.setattr(srv.os, "replace", full)
    with pytest.raises(OSError):
        srv._save_batch({**srv._load_batch(), "burned_good": 7})
    monkeypatch.undo()
    assert client.tmp.joinpath("batches.json").read_text() == before
    assert not list(client.tmp.glob("*.tmp"))


def test_rewriting_the_settings_keeps_a_private_mode(client):
    srv = client.srv
    srv._save_settings({})
    os.chmod(srv.SETTINGS_FILE, 0o600)
    srv._save_settings({"burn_speed": 4})
    assert stat.S_IMODE(srv.SETTINGS_FILE.stat().st_mode) == 0o600


def test_burns_recorded_from_many_threads_are_all_counted(client, monkeypatch):
    srv = client.srv
    new_batch(client, "AAA-1")
    save = srv._save_batches_store

    def slow(store):
        time.sleep(0.01)  # widens the gap between read and write
        return save(store)

    monkeypatch.setattr(srv, "_save_batches_store", slow)
    threads = [threading.Thread(target=srv._record_burn_in_batch, args=(job_of(client, "done", batch_id="AAA-1"),))
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert batch(client, "AAA-1")["burned_good"] == 8


# ───────────────────────── 2: reset ─────────────────────────


def test_reset_clears_the_counts_of_the_active_batch_only(client):
    new_batch(client, "AAA-1")
    action(client, "add_good")
    new_batch(client, "BBB-2", total="25", media="cd")
    srv = client.srv
    srv._save_batch({**srv._load_batch(), "calibrated": True, "calibrated_preset": "cd-x", "media_id": "97m15s17f"})
    action(client, "add_good")
    action(client, "add_void")
    before = batch(client, "BBB-2")
    ok(client.post("/api/batch", data={"action": "reset"}))
    after = batch(client, "BBB-2")
    assert (after["burned_good"], after["void_discs"], after["history"]) == (0, 0, [])
    for key in ("id", "name", "media", "total", "calibrated", "calibrated_preset"):
        assert after[key] == before[key], key
    assert batch(client, "AAA-1")["burned_good"] == 1
    assert ok(client.get("/api/batch"))["id"] == "BBB-2"


# ───────────────────────── 3: preset files are not overwritten ─────────────────────────


def test_uploading_a_preset_file_that_exists_is_refused(client):
    p = preset(client, "mine")
    before = p.read_bytes()
    other = json.dumps({"dvdPresets": [{"id": "z", "totalSectors": 1000, "innerRadiusMm": 25.0, "outerRadiusMm": 50.0}]})
    r = client.post("/api/presets/upload", files={"file": ("mine.json", other, "application/json")})
    assert r.status_code == 409 and "mine.json already exists" in r.json()["detail"]
    assert p.read_bytes() == before


@pytest.mark.parametrize("stem", ["mine", "n" * 70])
def test_duplicating_a_preset_never_overwrites(client, stem):
    new_batch(client, "AAA-1")
    src = preset(client, stem)
    d = client.srv.PRESETS_DIR
    data = {"preset_id": stem, "action": "duplicate", "target_batch_id": "AAA-1"}
    ok(client.post("/api/presets/assign", data=data))
    first = next(p for p in d.glob("*.json") if p != src)
    first.write_text(first.read_text().replace("24.0", "24.5"))  # the user's own change to the copy
    edited = first.read_bytes()
    ok(client.post("/api/presets/assign", data=data))
    files = list(d.glob("*.json"))
    assert len(files) == 3 and first.read_bytes() == edited
    assert all(len(p.stem) <= 60 for p in files if p != src)


# ───────────────────────── 4: the batch a job started on ─────────────────────────


def test_a_burn_is_counted_on_the_batch_it_started_on(client):
    new_batch(client, "AAA-1")
    job_id = ok(burn(client, output(client)))["id"]
    new_batch(client, "BBB-2")
    job = client.srv.JOBS[job_id]
    job.status = "done"
    client.srv._record_burn_in_batch(job)
    assert batch(client, "AAA-1")["burned_good"] == 1
    assert batch(client, "BBB-2")["burned_good"] == 0
    assert ok(client.get("/api/batches"))["active_id"] == "BBB-2"


def test_a_burn_of_a_deleted_batch_charges_no_other_batch(client):
    new_batch(client, "AAA-1")
    job_id = ok(burn(client, output(client)))["id"]
    new_batch(client, "BBB-2")
    store = client.srv._load_batches_store()  # (deleted meanwhile, as a restored or hand-edited store can be)
    client.srv._save_batches_store({**store, "batches": [b for b in store["batches"] if b["id"] != "AAA-1"]})
    job = client.srv.JOBS[job_id]
    job.status = "done"
    client.srv._record_burn_in_batch(job)
    assert all(b["burned_good"] == 0 for b in ok(client.get("/api/batches"))["batches"])
    assert any("no longer exists" in line for line in job.logs)


def test_a_renamed_batch_still_gets_its_burn(client):
    new_batch(client, "AAA-1")
    job_id = ok(burn(client, output(client)))["id"]
    ok(client.post("/api/batch", data={"code": "CCC-3"}))
    job = client.srv.JOBS[job_id]
    job.status = "done"
    client.srv._record_burn_in_batch(job)
    assert batch(client, "CCC-3")["burned_good"] == 1


def test_a_calibration_marks_the_batch_it_started_on(client):
    new_batch(client, "AAA-1")
    new_batch(client, "BBB-2")
    job = client.srv.Job(id="c1", kind="calibrate-geo", title="Cal", cmd=[], cwd=str(client.tmp), status="done",
                         meta={"batch_id": "AAA-1", "preset_file": str(preset(client, "measured"))})
    client.srv._mark_batch_calibrated(job)
    assert batch(client, "AAA-1")["calibrated_preset"] == "measured"
    assert batch(client, "BBB-2")["calibrated"] is False
    assert ok(client.get("/api/batches"))["active_id"] == "BBB-2"


# ───────────────────────── 5: no second burn ─────────────────────────


def test_force_override_does_not_queue_a_second_burn(client):
    item = output(client)
    first = ok(burn(client, item))
    r = burn(client, item)
    assert r.status_code == 409 and first["id"] in r.json()["detail"]
    job = client.srv.JOBS[first["id"]]
    job.status, job.started_at = "cancelled", time.time()  # still stopping
    assert burn(client, item).status_code == 409
    job.finished_at = time.time()
    ok(burn(client, item))


# ───────────────────────── 6: history entries that were never or no longer counted ─────────────────────────


@pytest.mark.parametrize("mark", [{"rewritten": True}, {"rewrite_of": "other_batch"}])
def test_editing_or_deleting_an_uncounted_entry_leaves_the_counts(client, mark):
    srv = client.srv
    new_batch(client, "AAA-1")
    hist = [{"id": "h1", "outcome": "good", **mark}, {"id": "h2", "outcome": "void", **mark}]
    srv._save_batch({**srv._load_batch(), "burned_good": 3, "void_discs": 2, "history": hist})
    ok(client.post("/api/batches/entry/h1", data={"outcome": "void"}))
    ok(client.delete("/api/batches/entry/h1"))
    ok(client.delete("/api/batches/entry/h2"))
    b = batch(client, "AAA-1")
    assert (b["burned_good"], b["void_discs"], b["history"]) == (3, 2, [])


# ───────────────────────── 7: cancelled before the burn program started ─────────────────────────


@pytest.mark.parametrize("spawned, voids", [(False, 0), (True, 1)])
def test_a_cancelled_burn_counts_only_after_the_program_started(client, spawned, voids):
    new_batch(client, "AAA-1")
    job = job_of(client, "cancelled", batch_id="AAA-1")
    job._spawned = spawned
    client.srv._record_burn_in_batch(job)
    assert batch(client, "AAA-1")["void_discs"] == voids


def test_running_a_job_flags_the_spawn(client, monkeypatch):
    srv = client.srv
    monkeypatch.undo()  # the real _run_job
    monkeypatch.setattr(srv, "GEN_LOCK", asyncio.Lock())
    job = srv.Job(id="s1", kind="other", title="t", cmd=[sys.executable, "-c", "pass"], cwd=str(client.tmp), uses_drive=False)
    asyncio.run(asyncio.wait_for(srv._run_job(job), 30))
    assert job._spawned and job.status == "done"


# ───────────────────────── 8: the ISO of a waiting burn stays ─────────────────────────


def test_an_output_with_a_queued_burn_cannot_be_renamed_or_deleted(client):
    item = output(client)
    ok(burn(client, item))
    assert client.post(f"/api/outputs/{item}/rename", data={"name": "other"}).status_code == 409
    assert client.delete(f"/api/outputs/{item}").status_code == 409
    assert (client.srv.OUTPUTS_DIR / item / "disc.iso").exists()


def test_the_dvd_calibration_image_with_a_queued_burn_cannot_be_deleted(client):
    iso = client.srv.CALIB_DIR / "random.iso"
    iso.write_bytes(b"\0" * 4096)
    ok(burn(client, "__calibration_random__"))
    assert client.delete("/api/outputs/__calibration_random__").status_code == 409
    assert iso.exists()


# ───────────────────────── 9: preset rename and delete ─────────────────────────


def test_renaming_and_deleting_a_preset_updates_everything_that_names_it(client):
    srv = client.srv
    preset(client, "old")
    new_batch(client, "AAA-1")
    srv._save_batch({**srv._load_batch(), "calibrated": True, "calibrated_preset": "old"})
    srv._write_json_atomic(srv.SETTINGS_FILE, {"default_preset": "old", "lr_pairs": {"old": "A"}})

    ok(client.post("/api/presets/rename", data={"preset_id": "old", "new_name": "new"}))
    assert batch(client, "AAA-1")["calibrated_preset"] == "new"
    assert srv._load_settings()["default_preset"] == "new"
    assert srv._load_settings()["lr_pairs"] == {"new": "A"}

    ok(client.delete("/api/presets/new"))
    b = batch(client, "AAA-1")
    assert b["calibrated"] is False and not b["calibrated_preset"]
    assert srv._load_settings()["default_preset"] == srv.DEFAULT_SETTINGS["default_preset"]
    assert srv._load_settings()["lr_pairs"] == {}


# ───────────────────────── 10: cancel kills a program that will not stop ─────────────────────────


def test_cancel_kills_a_program_that_ignores_terminate(client, monkeypatch):
    srv = client.srv
    monkeypatch.setattr(srv, "CANCEL_KILL_AFTER_S", 0.3)
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(60)"

    async def run():
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", code, stdout=asyncio.subprocess.PIPE)
        await proc.stdout.readline()
        srv._stop_process(proc)
        assert proc.returncode is None  # cancel does not wait for it
        return await asyncio.wait_for(proc.wait(), 20)

    assert asyncio.run(run()) == -9
