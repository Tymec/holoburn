"""Putting a Mixtape into a finished ISO works on a copy and swaps it in at the end: a failure, a cancel or a
restart never leaves a damaged disc image."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

SECTORS = 70000


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


@pytest.fixture()
def mix():
    import mixtape

    return mixtape


@pytest.fixture()
def disc(client):
    """A finished output: a real-sized ISO (sparse, with some data in the middle) and its JSON files."""
    d = client.srv.OUTPUTS_DIR / f"20240101-000000_swap{uuid.uuid4().hex[:6]}"
    d.mkdir(parents=True)
    iso = d / "disc.iso"
    with iso.open("wb") as f:
        f.truncate(SECTORS * 2048)
        f.seek(30000 * 2048)
        f.write(os.urandom(4096))
    (d / "meta.json").write_text(json.dumps({"preset": "dvd-5-120mm", "name": "disc"}))
    (d / "project.json").write_text(json.dumps({"params": {}}))
    return d


def snapshot(d: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.iterdir())}


def apply(client, d, **data):
    return client.post(f"/api/outputs/{d.name}/apply-mixtape", data={"include_guide": "true", **data})


def wait_done(client, r):
    assert r.status_code == 200, r.text
    job = client.srv.JOBS[r.json()["id"]]
    end = time.time() + 30
    while job.finished_at is None and time.time() < end:
        time.sleep(0.02)
    assert job.finished_at is not None
    return job


def wait_for(event: threading.Event):
    assert event.wait(20)


def test_success_swaps_the_iso_and_writes_the_json_files(client, disc):
    before = snapshot(disc)
    job = wait_done(client, apply(client, disc))
    assert job.status == "done", job.logs
    after = snapshot(disc)
    assert after["disc.iso"] != before["disc.iso"] and (disc / "disc.iso").stat().st_size == SECTORS * 2048
    assert sorted(after) == ["disc.iso", "meta.json", "mixtape.json", "project.json"]  # no .part left
    assert json.loads((disc / "mixtape.json").read_text())["verified"] is True
    assert json.loads((disc / "meta.json").read_text())["mixtape"]["file_count"] == 1
    assert (disc / "disc.iso").read_bytes()[30000 * 2048:][:4096] != b"\0" * 4096  # the hologram data is still there


def after_planning(mix, monkeypatch, do):
    """Run `do(plan)` in the job's thread when the plan is made and nothing is written yet. (This and the other hooks
    used for the failure tests also exist in 1.4.0, where the same tests show a damaged disc image.)"""
    real = mix.build_iso_filesystem_plan

    def plan(*a, **kw):
        res = real(*a, **kw)
        do(res)
        return res

    monkeypatch.setattr(mix, "build_iso_filesystem_plan", plan)


def test_error_midway_leaves_everything_as_it_was(client, disc, mix, monkeypatch):
    before = snapshot(disc)

    def short_source(plan):
        plan["placed_files"][0].inp.inline_bytes = b"short"  # the header is written, then the file is not what was planned

    after_planning(mix, monkeypatch, short_source)
    job = wait_done(client, apply(client, disc))
    assert job.status == "failed" and "Short read" in job.logs[-1]
    assert snapshot(disc) == before


def test_failed_verification_keeps_the_original(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    monkeypatch.setattr(mix, "verify_iso_with_xorriso", lambda p: {"checked": True, "ok": False, "returncode": 1, "stderr_tail": "bad"})
    job = wait_done(client, apply(client, disc))
    assert job.status == "failed" and "was not changed" in job.logs[-1]
    assert snapshot(disc) == before and not list(disc.glob("*.part"))


def test_a_verification_that_timed_out_is_not_corruption(mix, monkeypatch):
    import subprocess

    def slow(*a, **kw):
        raise subprocess.TimeoutExpired("xorriso", 1)

    monkeypatch.setattr(mix.shutil, "which", lambda n: "/usr/bin/xorriso")
    monkeypatch.setattr(mix.subprocess, "run", slow)
    iso = Path(tempfile.mkdtemp()) / "a.iso"
    iso.write_bytes(b"x")
    res = mix.verify_iso_with_xorriso(iso)
    assert res["checked"] is False and res["ok"] is True and res["timed_out"]


def test_an_unfinished_verification_does_not_swap(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    monkeypatch.setattr(mix, "verify_iso_with_xorriso", lambda p: {"checked": False, "ok": True, "timed_out": True})
    job = wait_done(client, apply(client, disc))
    assert job.status == "failed" and "did not finish in time" in job.logs[-1] and snapshot(disc) == before


def test_cancel_during_the_copy(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    started, real = threading.Event(), os.copy_file_range
    calls = []

    def slow_copy(*a, **kw):
        if not calls:
            calls.append(1)
            started.set()
            end = time.time() + 20
            while not any(j.status == "cancelled" for j in client.srv.JOBS.values()) and time.time() < end:
                time.sleep(0.01)
        return real(*a, **kw)

    monkeypatch.setattr(os, "copy_file_range", slow_copy)
    r = apply(client, disc)
    wait_for(started)
    client.post(f"/api/jobs/{r.json()['id']}/cancel")
    job = wait_done(client, r)
    assert job.status == "cancelled" and snapshot(disc) == before and not list(disc.glob("*.part"))


def test_cancel_during_the_splice(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    started, go_on = threading.Event(), threading.Event()
    after_planning(mix, monkeypatch, lambda plan: (started.set(), go_on.wait(20)))
    r = apply(client, disc)
    wait_for(started)
    assert client.post(f"/api/jobs/{r.json()['id']}/cancel").json()["status"] == "cancelled"
    go_on.set()
    job = wait_done(client, r)
    assert job.status == "cancelled" and snapshot(disc) == before


def test_a_cancelled_splice_keeps_its_files_until_it_has_stopped(client, disc, mix, monkeypatch):
    started, go_on = threading.Event(), threading.Event()
    after_planning(mix, monkeypatch, lambda plan: (started.set(), go_on.wait(20)))
    r = apply(client, disc)
    wait_for(started)
    client.post(f"/api/jobs/{r.json()['id']}/cancel")
    assert client.delete(f"/api/outputs/{disc.name}").status_code == 409
    assert client.post(f"/api/outputs/{disc.name}/rename", data={"name": "other"}).status_code == 409
    go_on.set()
    wait_done(client, r)
    assert client.delete(f"/api/outputs/{disc.name}").status_code == 200


def test_a_cancel_just_before_the_swap_wins(client, disc, mix, monkeypatch):
    before, real = snapshot(disc), mix._write_next_json

    def cancel_meanwhile(folder, docs):
        real(folder, docs)
        for j in client.srv.JOBS.values():
            if j.meta.get("output_dir") == disc.name:
                client.post(f"/api/jobs/{j.id}/cancel")

    monkeypatch.setattr(mix, "_write_next_json", cancel_meanwhile)
    job = wait_done(client, apply(client, disc))
    assert job.status == "cancelled" and snapshot(disc) == before


def test_cancel_after_the_swap_started_is_refused(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    at_swap, go, real = threading.Event(), threading.Event(), os.replace

    def swap(a, b):
        at_swap.set()
        assert go.wait(20)
        return real(a, b)

    monkeypatch.setattr(mix.os, "replace", swap)
    r = apply(client, disc)
    wait_for(at_swap)
    assert client.post(f"/api/jobs/{r.json()['id']}/cancel").json()["status"] == "running"
    go.set()
    job = wait_done(client, r)
    assert job.status == "done" and snapshot(disc)["disc.iso"] != before["disc.iso"] and (disc / "mixtape.json").exists()


def test_not_enough_space_changes_nothing(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    monkeypatch.setattr(mix.shutil, "disk_usage", lambda p: type("U", (), {"free": 1024 * 1024})())
    r = apply(client, disc)
    assert r.status_code == 507 and "disc image was not changed" in r.json()["detail"]
    assert snapshot(disc) == before and not [j for j in client.srv.JOBS.values() if j.meta.get("output_dir") == disc.name]
    # the job checks too (the disk may fill up between the request and the start)
    spec = {"out_dir": str(disc), "out_iso": str(disc / "disc.iso"), "include_guide": True, "volume_label": "V", "zone": "outer",
            "atomic": True, "files": []}
    with pytest.raises(mix.NotEnoughSpace):
        client.srv._execute_mixtape_splice_sync(spec, lambda m: None)
    assert snapshot(disc) == before


def test_leftover_part_file_is_removed_at_startup_and_never_listed(client, disc):
    part = disc / "disc.iso.part"
    part.write_bytes(b"half a splice")
    items = {i["id"]: i for i in client.get("/api/outputs").json()["items"]}
    assert items[disc.name]["iso_name"] == "disc.iso"  # the part file is not the ISO
    assert client.srv._resolve_iso(disc.name).name == "disc.iso"
    restart(client)
    assert not part.exists() and (disc / "disc.iso").stat().st_size == SECTORS * 2048


def restart(client):
    from fastapi.testclient import TestClient

    with TestClient(client.srv.app):
        pass


def test_killed_between_the_swap_and_the_json_files(client, disc, mix, monkeypatch):
    (disc / "mixtape.json").write_text('{"file_count": 99}')
    before = snapshot(disc)
    with monkeypatch.context() as m:
        m.setattr(mix, "_finish_next_json", lambda folder: None)  # the server is gone right after the rename
        wait_done(client, apply(client, disc))
    now = snapshot(disc)
    assert now["disc.iso"] != before["disc.iso"] and now["mixtape.json"] == before["mixtape.json"]
    restart(client)
    assert sorted(snapshot(disc)) == ["disc.iso", "meta.json", "mixtape.json", "project.json"]
    assert json.loads((disc / "mixtape.json").read_text())["file_count"] == 1
    for name in ("meta.json", "project.json"):
        assert json.loads((disc / name).read_text())["mixtape"]["file_count"] == 1
    assert json.loads((disc / "meta.json").read_text())["name"] == "disc"


def test_killed_just_before_the_swap(client, disc):
    before = snapshot(disc)
    (disc / "disc.iso.part").write_bytes(b"a finished copy")
    (disc / "mixtape.json.next").write_text("{}")
    (disc / "meta.json.next").write_text("{}")
    restart(client)
    assert snapshot(disc) == before


def test_json_files_that_cannot_be_saved_after_the_swap(client, disc, mix, monkeypatch):
    def broken(folder):
        raise OSError("read-only")

    with monkeypatch.context() as m:
        m.setattr(mix, "_finish_next_json", broken)
        job = wait_done(client, apply(client, disc))
    assert job.status == "done" and any("details could not be saved" in line for line in job.logs)
    restart(client)
    assert json.loads((disc / "mixtape.json").read_text())["file_count"] == 1


def test_json_files_that_cannot_be_written_stop_the_swap(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    real = mix.json.dump

    def full(doc, f, **kw):
        if "project.json" in f.name:
            raise OSError("No space left on device")
        return real(doc, f, **kw)

    monkeypatch.setattr(mix.json, "dump", full)
    job = wait_done(client, apply(client, disc))
    assert job.status == "failed" and "No space left" in job.logs[-1] and snapshot(disc) == before


def test_a_folder_that_cannot_be_cleaned_does_not_stop_the_start(client, disc):
    (disc / "x.iso.part").mkdir()  # unlink() fails on it
    restart(client)
    (disc / "x.iso.part").rmdir()


@pytest.fixture()
def locks(client, monkeypatch):
    """Fresh job locks: one that has had to wait stays bound to that test's event loop."""
    for name in ("GEN_LOCK", "DRIVE_LOCK"):
        monkeypatch.setattr(client.srv, name, asyncio.Lock())


def test_burn_and_splice_exclude_each_other(client, disc, mock_drive, mix, monkeypatch, tmp_path, locks):
    """Both ways, also when the one that came first is only queued."""
    srv = client.srv
    drive = tmp_path / "sr0"
    drive.touch()
    monkeypatch.setattr(srv, "DISC_DEVICE", str(drive))
    started, release = threading.Event(), threading.Event()

    def wait(plan):
        started.set()
        assert release.wait(20)

    def burn():
        return client.post("/api/burn", data={"item_id": disc.name, "dummy": "true"})

    client.portal.call(srv.GEN_LOCK.acquire)  # the splice stays queued
    r = apply(client, disc)
    assert r.json()["status"] == "queued" and burn().status_code == 409
    with monkeypatch.context() as m:
        after_planning(mix, m, wait)
        client.portal.call(lambda: srv.GEN_LOCK.release())
        wait_for(started)
        assert burn().status_code == 409  # running
        client.post(f"/api/jobs/{r.json()['id']}/cancel")
        assert burn().status_code == 409  # cancelled, but not stopped yet
        release.set()
        wait_done(client, r)

    client.portal.call(srv.DRIVE_LOCK.acquire)  # the burn stays queued
    try:
        b = burn()
        assert b.status_code == 200 and b.json()["status"] == "queued"
        assert apply(client, disc).status_code == 409
        client.post(f"/api/jobs/{b.json()['id']}/cancel")
    finally:
        client.portal.call(lambda: srv.DRIVE_LOCK.release())
    assert wait_done(client, apply(client, disc)).status == "done"


def test_a_job_that_is_not_over_is_never_forgotten(client, disc, mix, monkeypatch, locks):
    """The job list is capped at 50, but the guards above look jobs up in it."""
    srv = client.srv
    started, release = threading.Event(), threading.Event()
    after_planning(mix, monkeypatch, lambda plan: (started.set(), release.wait(20)))
    r = apply(client, disc)
    wait_for(started)
    for i in range(60):
        b = client.portal.call(lambda: srv.start_job("noop", str(i), [], disc, uses_drive=True))
    wait_for_end = time.time() + 20
    while b.finished_at is None and time.time() < wait_for_end:
        time.sleep(0.01)
    assert r.json()["id"] in srv.JOBS and apply(client, disc).status_code == 409
    release.set()
    assert wait_done(client, r).status == "done"


def test_a_second_apply_or_a_delete_is_refused_while_one_is_running(client, disc, mix, monkeypatch):
    started, release, real = threading.Event(), threading.Event(), mix._write_plan

    def waiting(*a, **kw):
        started.set()
        assert release.wait(20)
        return real(*a, **kw)

    monkeypatch.setattr(mix, "_write_plan", waiting)
    r = apply(client, disc)
    wait_for(started)
    assert apply(client, disc).status_code == 409
    assert client.delete(f"/api/outputs/{disc.name}").status_code == 409
    assert client.post(f"/api/outputs/{disc.name}/rename", data={"name": "other"}).status_code == 409
    release.set()
    assert wait_done(client, r).status == "done"


def test_generate_splices_straight_into_its_new_iso_without_a_copy(client, disc, mix, monkeypatch):
    """A generate job's output folder is new and removed on failure, so no working copy (no extra disk) is made."""
    srv = client.srv
    copies = []
    monkeypatch.setattr(mix, "copy_file_cancellable", lambda *a, **kw: copies.append(a))
    spec = {"out_dir": str(disc), "out_iso": str(disc / "disc.iso"), "include_guide": True, "volume_label": "V", "zone": "outer",
            "preset": "dvd-5-120mm", "hologram_name": "h", "files": []}
    job = client.portal.call(lambda: srv.start_job("generate-test", "t", [], disc, meta={"output_dir": disc.name, "mixtape_splice": spec},
                                                   py_task=lambda emit, cancel: None))
    end = time.time() + 30
    while job.finished_at is None and time.time() < end:
        time.sleep(0.02)
    assert job.status == "done", job.logs
    assert not copies and not list(disc.glob("*.part")) and (disc / "mixtape.json").exists()


def test_copy_is_cancellable_and_falls_back_without_copy_file_range(mix, tmp_path, monkeypatch):
    src, dst = tmp_path / "s", tmp_path / "d"
    src.write_bytes(os.urandom(300000))
    monkeypatch.setattr(os, "copy_file_range", lambda *a: (_ for _ in ()).throw(OSError("unsupported")))
    mix.copy_file_cancellable(src, dst)
    assert dst.read_bytes() == src.read_bytes()
    with pytest.raises(mix.MixtapeCancelled):
        mix.copy_file_cancellable(src, dst, lambda: True)
    assert not dst.exists()


def test_copy_does_not_trust_a_copy_file_range_that_stops_early(mix, tmp_path, monkeypatch):
    src, dst = tmp_path / "s", tmp_path / "d"
    src.write_bytes(os.urandom(300000))
    monkeypatch.setattr(os, "copy_file_range", lambda *a: 0)  # some filesystems report "nothing copied" instead of an error
    mix.copy_file_cancellable(src, dst)
    assert dst.read_bytes() == src.read_bytes()


def test_a_second_splice_leaves_nothing_of_the_first(client, disc):
    wait_done(client, apply(client, disc))
    old = json.loads((disc / "mixtape.json").read_text())
    data = (disc / "disc.iso").read_bytes()
    spans = [(f["start_lba"], f["sectors"]) for f in old["files"]]
    assert spans and all(data[a * 2048:(a + n) * 2048].strip(b"\0") for a, n in spans)
    zone = client.get("/api/mixtape/staging").json()["zone"]
    try:
        assert client.post("/api/mixtape/staging/config", data={"zone": "inner"}).status_code == 200
        wait_done(client, apply(client, disc))
    finally:
        client.post("/api/mixtape/staging/config", data={"zone": zone})
    new = json.loads((disc / "mixtape.json").read_text())
    taken = {s for f in new["files"] for s in range(f["start_lba"], f["start_lba"] + f["sectors"])}
    data = (disc / "disc.iso").read_bytes()
    left = [s for a, n in spans for s in range(a, a + n) if s not in taken and s >= new["metadata_sectors"]]
    assert left and not any(data[s * 2048:(s + 1) * 2048].strip(b"\0") for s in left)
