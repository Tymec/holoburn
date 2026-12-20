"""M5.7: the Settings limits on queued disc builds and on ISO storage, for the UI, REST and assistants."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

ENGINE = """#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = --out ] && out=$2; shift; done
printf ISO > "$out"
"""

GB = 1_000_000_000


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    cli = tmp_path / "holostudio3d"
    cli.write_text(ENGINE)
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    (tmp_path / "outputs").mkdir()
    monkeypatch.setattr(server, "OUTPUTS_DIR", tmp_path / "outputs")  # an ISO library of its own
    monkeypatch.setattr(server, "SETTINGS_FILE", tmp_path / "settings.json")  # settings of its own
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "JOB_ORDER", [])
    with TestClient(server.app) as c:
        c.srv = server
        yield c


def limits(client, jobs=None, gb=None):
    data = {}
    if jobs is not None:
        data["max_queued_jobs"] = jobs
    if gb is not None:
        data["max_iso_storage_gb"] = gb
    assert client.post("/api/settings", data=data).status_code == 200


def add_job(client, kind="generate-tilt", status="running", media="dvd", uses_drive=False):
    jid = uuid.uuid4().hex[:10]
    job = client.srv.Job(id=jid, kind=kind, title=kind, cmd=[], cwd="/", uses_drive=uses_drive, status=status,
                         meta={"media_type": media})
    client.srv.JOBS[jid] = job
    client.srv.JOB_ORDER.insert(0, jid)  # newest first, as start_job() does
    return job


def add_iso(client, size, name="old", building=False):
    d = Path(client.srv.OUTPUTS_DIR) / name
    d.mkdir()
    with open(d / f"{name}.iso", "wb") as f:
        f.truncate(size)  # a sparse file: takes no real disk
    if building:
        (d / client.srv.BUILDING).touch()


def picture():
    b = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(b, "PNG")
    return ("p.png", b.getvalue(), "image/png")


def tilt(client, name=None):
    return client.post("/api/generate/tilt", data={"name": name or f"ql-{uuid.uuid4().hex[:8]}"}, files=[("image1", picture())])


def test_defaults_and_saving(client):
    s = client.get("/api/settings").json()
    assert s["max_queued_jobs"] == 4 and s["max_iso_storage_gb"] == 50
    limits(client, jobs=7, gb=50)
    s = client.get("/api/settings").json()
    assert s["max_queued_jobs"] == 7 and s["max_iso_storage_gb"] == 50
    limits(client, jobs=0, gb=0)  # 0 = no limit, and it sticks
    s = client.get("/api/settings").json()
    assert s["max_queued_jobs"] == 0 and s["max_iso_storage_gb"] == 0
    limits(client, jobs=-3, gb=-1)  # never below 0
    s = client.get("/api/settings").json()
    assert s["max_queued_jobs"] == 0 and s["max_iso_storage_gb"] == 0


def test_full_queue_is_refused_with_429_before_a_job_exists(client):
    limits(client, jobs=2, gb=0)
    add_job(client, status="running")
    add_job(client, status="queued")
    before = len(client.srv.JOBS)
    name = f"ql-{uuid.uuid4().hex[:8]}"
    r = tilt(client, name)
    assert r.status_code == 429
    detail = r.json()["detail"]
    assert "queue is full" in detail and "2" in detail and "Max queued jobs" in detail and "Settings" in detail
    assert len(client.srv.JOBS) == before  # no job made
    assert not list(Path(client.srv.OUTPUTS_DIR).iterdir())  # no output folder either


def test_a_free_slot_lets_the_build_start(client):
    limits(client, jobs=2, gb=0)
    add_job(client, status="running")
    r = tilt(client)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("kind,uses_drive,status", [
    ("burn", True, "running"),  # a burn is not a build
    ("calibrate-timing", True, "running"),
    ("ai-3d", False, "running"),
    ("mixtape-splice", False, "queued"),
    ("generate-tilt", False, "done"),  # finished builds do not wait
    ("generate-tilt", False, "failed"),
    ("generate-tilt", False, "cancelled"),
])
def test_only_waiting_or_running_builds_count(client, kind, uses_drive, status):
    limits(client, jobs=1, gb=0)
    add_job(client, kind=kind, status=status, uses_drive=uses_drive)
    client.srv.check_generation_limits()  # does not raise


def test_every_build_kind_counts(client):
    limits(client, jobs=1, gb=0)
    for kind in ("generate-hologram", "generate-tilt", "generate-test", "generate-2d", "generate-zoetrope"):
        client.srv.JOBS.clear()
        add_job(client, kind=kind, status="queued")
        with pytest.raises(client.srv.HTTPException) as e:
            client.srv.check_generation_limits()
        assert e.value.status_code == 429


def test_zero_queue_limit_means_no_limit(client):
    limits(client, jobs=0, gb=0)
    for _ in range(20):
        add_job(client, status="queued")
    client.srv.check_generation_limits()
    client.srv.check_generation_limits("bdr")


def test_storage_limit_is_refused_with_409(client):
    limits(client, jobs=0, gb=20)
    add_iso(client, 18 * GB)  # 18 + 4.7 DVD is over 20
    name = f"ql-{uuid.uuid4().hex[:8]}"
    r = tilt(client, name)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "Max ISO storage" in detail and "Clean up ISO storage" in detail and "20 GB" in detail and "18.0 GB" in detail
    assert not [p for p in Path(client.srv.OUTPUTS_DIR).iterdir() if p.name.endswith(name)]
    assert client.srv.JOBS == {}


def test_storage_fits_under_the_limit(client):
    limits(client, jobs=0, gb=20)
    add_iso(client, 10 * GB)
    assert tilt(client).status_code == 200


def test_queued_builds_count_by_disc_type(client):
    limits(client, jobs=0, gb=20)
    add_job(client, status="queued", media="dvd")  # +4.7
    add_job(client, status="running", media="dvd")  # +4.7
    add_job(client, status="queued", media="dvd")  # +4.7
    client.srv.check_generation_limits()  # 14.1 + 4.7 = 18.8 fits
    add_job(client, status="queued", media="dvd")  # 18.8 + 4.7 = 23.5 does not
    with pytest.raises(client.srv.HTTPException) as e:
        client.srv.check_generation_limits()
    assert e.value.status_code == 409 and "about 18.8 GB" in e.value.detail


def test_a_bdr_build_is_estimated_at_25_gb(client):
    limits(client, jobs=0, gb=30)
    client.srv.check_generation_limits("bdr")  # 25 fits in 30
    add_iso(client, 6 * GB)
    with pytest.raises(client.srv.HTTPException) as e:
        client.srv.check_generation_limits("bdr")
    assert e.value.status_code == 409 and "BD-R" in e.value.detail
    client.srv.check_generation_limits("dvd")  # 6 + 4.7 still fits
    client.srv.JOBS.clear()
    add_job(client, status="queued", media="bdr")  # a queued BD-R takes 25 GB of the 30
    with pytest.raises(client.srv.HTTPException):
        client.srv.check_generation_limits("dvd")


def test_a_folder_still_being_built_is_not_counted_twice(client):
    limits(client, jobs=0, gb=20)
    add_iso(client, 18 * GB, building=True)  # its job is counted by its estimate instead
    client.srv.check_generation_limits()


def test_zero_storage_limit_means_no_limit(client):
    limits(client, jobs=0, gb=0)
    add_iso(client, 500 * GB)
    client.srv.check_generation_limits("bdr")


def test_cancelling_and_finishing_still_work_with_a_full_queue(client):
    limits(client, jobs=1, gb=0)
    job = add_job(client, status="queued")
    assert tilt(client).status_code == 429
    assert client.post(f"/api/jobs/{job.id}/cancel").status_code == 200
    assert job.status == "cancelled"
    assert tilt(client).status_code == 200  # the slot is free again


def test_queue_position_is_one_based_per_lock(client):
    add_job(client, status="running")
    a = add_job(client, status="queued")
    d = add_job(client, kind="burn", status="queued", uses_drive=True)  # waits on the drive lock, not the build one
    b = add_job(client, status="queued")
    c = add_job(client, status="queued")
    assert [x.to_dict()["queue_position"] for x in (a, b, c)] == [1, 2, 3]
    assert d.to_dict()["queue_position"] == 1
    b.status = "cancelled"
    assert b.to_dict()["queue_position"] is None
    assert c.to_dict()["queue_position"] == 2
    a.status = "running"
    assert a.to_dict()["queue_position"] is None
    assert c.to_dict()["queue_position"] == 1
    done = add_job(client, status="done")
    assert done.to_dict()["queue_position"] is None


def test_jobs_api_carries_the_position(client):
    a = add_job(client, status="queued")
    b = add_job(client, status="queued")
    got = {j["id"]: j["queue_position"] for j in client.get("/api/jobs").json()["jobs"]}
    assert got[a.id] == 1 and got[b.id] == 2
    assert client.get(f"/api/jobs/{b.id}").json()["queue_position"] == 2


# ── assistants ──


@pytest.fixture()
def key(client):
    r = client.post("/api/assistants", json={"name": "ql", "where": "pytest", "type": "mcp"})
    assert r.status_code == 201, r.text
    yield r.json()["secret"]
    kid = r.json()["key"]["id"]  # the data folder is shared and keys are capped at 50: remove this one
    client.post(f"/api/assistants/{kid}/revoke")
    client.delete(f"/api/assistants/{kid}")


def mcp_call(client, key, tool, **args):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    r = client.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_assistants_get_a_readable_refusal(client, key):
    limits(client, jobs=1, gb=0)
    add_job(client, status="queued")
    res = mcp_call(client, key, "generate_tilt", library_item_ids=["a", "b"])
    assert res["isError"] is True
    text = res["content"][0]["text"]
    assert "queue is full" in text and "Max queued jobs" in text
    limits(client, jobs=0, gb=1)
    res = mcp_call(client, key, "generate_tilt", library_item_ids=["a", "b"])
    assert res["isError"] is True and "Max ISO storage" in res["content"][0]["text"]


def test_assistants_cannot_change_the_limits(client, key):
    res = mcp_call(client, key, "update_settings", max_queued_jobs=0)
    assert res["isError"] is True  # not in the allow-list
    assert client.get("/api/settings").json()["max_queued_jobs"] == 4
