"""A generate that fails, at the request or in the job, must not leave an empty output that blocks its name."""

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
os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

ENGINE = """#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = --out ] && out=$2; shift; done
case "$ENGINE_DOES" in
  fail) echo "engine: no"; exit 3;;
  empty) : > "$out"; exit 3;;
  late) printf ISO > "$out"; exit 3;;
  hang) touch "$out.started"; exec sleep 60;;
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


@pytest.mark.parametrize("engine", ["fail", "empty"])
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


def test_an_iso_is_never_removed(client, monkeypatch):
    """The folder also goes to jobs that change a finished ISO, such as a Mixtape splice."""
    name = new_name()
    monkeypatch.setenv("ENGINE_DOES", "late")
    job = wait(client, tilt(client, name))
    assert job.status == "failed" and Path(job.meta["iso"]).read_bytes() == b"ISO"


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
