"""Putting a Mixtape into a finished ISO works on a copy and swaps it in at the end: a failure, a cancel or a
restart never leaves a damaged disc image."""

from __future__ import annotations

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
os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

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


def test_error_midway_leaves_everything_as_it_was(client, disc, mix, monkeypatch):
    before = snapshot(disc)
    real = mix._write_plan

    def broken(target, *a, **kw):
        with target.open("r+b") as f:
            f.write(b"JUNK" * 1000)  # some writes happened, then the source file cannot be read
        raise OSError("read error")

    monkeypatch.setattr(mix, "_write_plan", broken)
    job = wait_done(client, apply(client, disc))
    assert job.status == "failed" and "read error" in job.logs[-1]
    assert snapshot(disc) == before and not list(disc.glob("*.part"))
    monkeypatch.setattr(mix, "_write_plan", real)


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
    started, real = threading.Event(), mix._write_plan

    def waiting(*a, **kw):
        started.set()
        end = time.time() + 20
        while not any(j.status == "cancelled" for j in client.srv.JOBS.values()) and time.time() < end:
            time.sleep(0.01)
        return real(*a, **kw)  # notices the cancel before writing the next file

    monkeypatch.setattr(mix, "_write_plan", waiting)
    r = apply(client, disc)
    wait_for(started)
    assert client.post(f"/api/jobs/{r.json()['id']}/cancel").json()["status"] == "cancelled"
    job = wait_done(client, r)
    assert job.status == "cancelled" and snapshot(disc) == before and not list(disc.glob("*.part"))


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
    from fastapi.testclient import TestClient

    part = disc / "disc.iso.part"
    part.write_bytes(b"half a splice")
    items = {i["id"]: i for i in client.get("/api/outputs").json()["items"]}
    assert items[disc.name]["iso_name"] == "disc.iso"  # the part file is not the ISO
    assert client.srv._resolve_iso(disc.name).name == "disc.iso"
    with TestClient(client.srv.app):
        pass  # a restart
    assert not part.exists() and (disc / "disc.iso").stat().st_size == SECTORS * 2048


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
