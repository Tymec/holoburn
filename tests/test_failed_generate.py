"""A generate that fails or is cancelled must not leave an output that blocks its name or an ISO that looks burnable."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

ENGINE = """#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = --out ] && out=$2; shift; done
case "$ENGINE_DOES" in
  fail) echo "engine: no"; exit 3;;
  empty) : > "$out"; exit 3;;
  late) printf ISO > "$out"; exit 3;;
  hang) printf PART > "$out"; touch "$out.started"; exec sleep 60;;
  *) printf ISO > "$out";;
esac
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    cli = tmp_path / "holostudio3d"
    cli.write_text(ENGINE)
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    with TestClient(server.app) as c:
        c.srv = server
        yield c


def picture():
    b = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(b, "PNG")
    return ("p.png", b.getvalue(), "image/png")


def tilt(client, name, **data):
    return client.post("/api/generate/tilt", data={"name": name, **data}, files=[("image1", picture())])


def wait(client, r, until=lambda j: j.finished_at is not None):
    assert r.status_code == 200, r.text
    job = client.srv.JOBS[r.json()["id"]]
    end = time.time() + 20
    while not until(job) and time.time() < end:
        time.sleep(0.02)
    assert until(job), job.logs
    return job


def outputs(client, name):
    return [p for p in Path(client.srv.OUTPUTS_DIR).iterdir() if p.name.endswith("_" + name)]


def new_name():
    return f"fg-{uuid.uuid4().hex[:8]}"


@pytest.mark.parametrize("kind,data,files", [
    ("hologram", {"mode": "model"}, []),  # nothing uploaded
    ("hologram", {"mode": "nonsense"}, []),
    ("hologram", {"mode": "frames"}, [("frame_files", picture())]),  # one view is too few
    ("hologram", {"mode": "test-patches", "grating_pair": "ZZ"}, []),
    ("hologram", {"mode": "model"}, [("model_file", ("m.zip", b"nope"))]),
    ("zoetrope", {}, [("frame_files", picture())]),
])
def test_refused_request_leaves_no_output(client, kind, data, files):
    name = new_name()
    assert client.post(f"/api/generate/{kind}", data={"name": name, **data}, files=files).status_code == 400
    assert outputs(client, name) == []


def test_crash_in_the_request_leaves_no_output(client, monkeypatch):
    def crash(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(client.srv, "_place_tilt_image", crash)
    name = new_name()
    with pytest.raises(OSError):
        tilt(client, name)
    assert outputs(client, name) == []


@pytest.mark.parametrize("engine", ["fail", "empty", "late"])
def test_failed_job_frees_its_name(client, monkeypatch, engine):
    name = new_name()
    monkeypatch.setenv("ENGINE_DOES", engine)
    job = wait(client, tilt(client, name))
    assert job.status == "failed" and job.returncode == 3 and outputs(client, name) == []
    monkeypatch.setenv("ENGINE_DOES", "ok")
    job = wait(client, tilt(client, name))
    assert job.status == "done" and Path(job.meta["iso"]).read_bytes() == b"ISO"
    assert tilt(client, name).status_code == 409  # a finished disc keeps its name


def test_model_that_cannot_be_rendered_frees_its_name(client):
    name = new_name()
    r = client.post("/api/generate/hologram", data={"name": name, "mode": "model", "render_textured": "true"},
                    files={"model_file": ("bad.glb", b"nope")})
    job = wait(client, r)
    assert job.status == "failed" and "Rendering the views failed" in job.logs[-1] and outputs(client, name) == []


def listed(client, job):
    """The ISO name the library shows for a job's output, or None."""
    return {i["id"]: i["iso_name"] for i in client.get("/api/outputs").json()["items"]}.get(job.meta["output_dir"])


def finished_disc(client):
    job = wait(client, tilt(client, new_name()))
    assert job.status == "done" and listed(client, job) and not (Path(job.cwd) / client.srv.BUILDING).exists()
    return job


@pytest.mark.parametrize("in_place", [True, False])
def test_failed_splice_keeps_the_finished_disc(client, monkeypatch, in_place):
    disc = finished_disc(client)
    before = {p.name: p.read_bytes() for p in Path(disc.cwd).iterdir()}
    folders = set(os.listdir(client.srv.OUTPUTS_DIR))
    monkeypatch.setattr(client.srv, "_prepare_mixtape_splice_spec", lambda out_dir, out_iso, *a, copy_from_iso=None, **kw: {
        "zone": "outer", "out_dir": str(out_dir), "out_iso": str(out_iso), "copy_from_iso": copy_from_iso})

    def splice(spec, emit, *args):
        if spec["copy_from_iso"]:
            Path(spec["out_iso"]).write_bytes(b"half")
        raise RuntimeError("no room")

    monkeypatch.setattr(client.srv, "_execute_mixtape_splice_sync", splice)
    job = wait(client, client.post(f"/api/outputs/{disc.meta['output_dir']}/apply-mixtape", data={"in_place": str(in_place).lower()}))
    assert job.status == "failed" and "no room" in job.logs[-1]
    assert job.meta.get("source_dir") == (None if in_place else disc.meta["output_dir"])  # a copy keeps its original
    assert {p.name: p.read_bytes() for p in Path(disc.cwd).iterdir()} == before
    assert set(os.listdir(client.srv.OUTPUTS_DIR)) == folders  # the copy is gone


def test_cancelling_a_finished_job_keeps_its_disc(client):
    disc = finished_disc(client)
    assert client.post(f"/api/jobs/{disc.id}/cancel").json()["status"] == "done"
    assert Path(disc.meta["iso"]).read_bytes() == b"ISO" and listed(client, disc)


def test_cancelling_a_queued_job_keeps_the_running_jobs_part_file(client, tmp_path):
    srv = client.srv
    target = tmp_path / "random.iso"
    part = srv._part_path(target)
    part.write_bytes(b"RUNNING")  # both jobs write to the same part file
    queued = srv.Job(id="queued", kind="calibrate-random", title="t", cmd=[], cwd=str(tmp_path), _publish=target)
    queued.status = "cancelled"
    srv._settle_output(queued)
    assert part.read_bytes() == b"RUNNING"
    queued.started_at = 1.0
    srv._settle_output(queued)
    assert not part.exists()


def test_cancelled_bdr_build_leaves_nothing(client, monkeypatch):
    def build(out_iso, *a, cancel_check=None, **kw):
        out_iso.write_bytes(b"PART")
        while not cancel_check():
            time.sleep(0.01)
        build.busy = client.srv._iso_busy_job(out_iso, burns=False)  # still being written: must not be burned
        raise RuntimeError("BD-R ISO generation cancelled")

    monkeypatch.setattr(client.srv, "build_bdr_tilt_iso", build)
    name = new_name()
    job = wait(client, tilt(client, name, preset="bdr-25-htl"), lambda j: Path(j.meta["iso"]).exists())
    assert listed(client, job) is None  # in the list, but without an ISO
    client.post(f"/api/jobs/{job.id}/cancel")
    wait(client, client.get(f"/api/jobs/{job.id}"))
    assert build.busy is job and outputs(client, name) == []


def test_cancelled_test_disc_leaves_nothing(client, monkeypatch):
    name = new_name()
    monkeypatch.setenv("ENGINE_DOES", "hang")
    r = client.post("/api/generate/diffraction-test", data={"name": name, "pattern": "track-alignment"})
    job = wait(client, r, lambda j: Path(j.meta["iso"] + ".started").exists())
    client.post(f"/api/jobs/{job.id}/cancel")
    wait(client, r)
    assert outputs(client, name) == []


def test_iso_of_a_build_the_server_did_not_survive_cannot_be_burned(client):
    disc = finished_disc(client)
    (Path(disc.cwd) / client.srv.BUILDING).touch()  # as left behind by a restart during the build
    assert disc.meta["output_dir"] in {i["id"] for i in client.get("/api/outputs").json()["items"]}  # can be deleted
    assert listed(client, disc) is None
    r = client.post("/api/burn", data={"item_id": disc.meta["output_dir"], "dummy": "true"})
    assert r.status_code == 404 and "never finished" in r.json()["detail"]


@pytest.mark.parametrize("ok", [True, False])
def test_calibration_iso_is_replaced_only_when_the_new_one_is_complete(client, tmp_path, monkeypatch, ok):
    rnd = client.srv.CALIB_DIR / "random.iso"
    rnd.write_bytes(b"old")
    py = tmp_path / "python3"
    py.write_text(f'#!/bin/sh\nwhile [ $# -gt 1 ]; do shift; done\nprintf new > "$1"\nexit {0 if ok else 3}\n')
    py.chmod(0o755)
    try:
        job = wait(client, client.post("/api/calibrate/random"))
        assert job.status == ("done" if ok else "failed") and rnd.read_bytes() == (b"new" if ok else b"old")
        assert [p.name for p in client.srv.CALIB_DIR.glob("random*")] == ["random.iso"]
    finally:
        rnd.unlink()


def test_cancelled_jobs_free_their_names(client, monkeypatch):
    running, queued = new_name(), new_name()
    monkeypatch.setenv("ENGINE_DOES", "hang")
    first = wait(client, tilt(client, running), lambda j: Path(j.meta["iso"] + ".started").exists())
    second = client.srv.JOBS[tilt(client, queued).json()["id"]]
    assert second.status == "queued" and len(outputs(client, queued)) == 1
    for job in (second, first):
        assert client.post(f"/api/jobs/{job.id}/cancel").status_code == 200
    wait(client, client.get(f"/api/jobs/{first.id}"))
    end = time.time() + 10
    while outputs(client, queued) and time.time() < end:
        time.sleep(0.02)
    assert outputs(client, running) == outputs(client, queued) == []


def test_cli_and_mcp_report_a_bad_model(client, tmp_path, monkeypatch, capsys):
    import asyncio
    import importlib.util

    import mcp_server

    spec = importlib.util.spec_from_file_location("holoburn_cli", ROOT / "cli" / "holoburn.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    class InProcess(cli.Client):
        def request(self, method, path, *, body=None, headers=None, **kw):
            r = client.request(method, path, content=b"".join(body) if body is not None else None, headers=headers)
            assert r.status_code < 400, r.text
            return r.json()

    monkeypatch.setattr(cli, "Client", InProcess)
    bad = tmp_path / "bad.glb"
    bad.write_bytes(b"nope")
    code = cli.main(["--url", "http://x", "--key", "k", "generate", "hologram", "--model", str(bad), "--name", new_name(),
                     "--set", "render_textured=true", "--wait", "--interval", "0.05"])
    err = capsys.readouterr().err
    assert code == cli.EXIT_JOB and "[error] Rendering the views failed: " in err and "] failed" in err

    job_id = client.get("/api/jobs").json()["jobs"][0]["id"]
    tool = mcp_server.build_tools(client.srv)["job_status"]
    got = asyncio.run(tool.fn({"job_id": job_id}))
    assert got["status"] == "failed" and "Rendering the views failed" in got["logs"][-1]
