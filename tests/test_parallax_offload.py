"""Vertical parallax for models and splats, whose views are rendered and turned inside the job: what reaches the
engine, when the views are rendered here and when they are rendered on a worker."""

from __future__ import annotations

import base64
import io
import json
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from test_render_offload import TOKEN, Worker, make_mesh, make_splat

import render_offload
import render_worker

# Stands in for the engine: the "ISO" is its command line and the pictures it was given.
ENGINE = """#!{python}
import base64, json, sys
a = sys.argv[1:]
if not a or a[0] != "hologram":
    sys.exit(0)
frames = [base64.b64encode(open(p, "rb").read()).decode() for p in a[a.index("--frames") + 1].split(",")]
json.dump({{"argv": a, "frames": frames}}, open(a[a.index("--out") + 1], "w"))
"""
VIEWS, TURN, YAW, PITCH = 3, 14.0, 20.0, 5.0


@pytest.fixture(scope="module")
def engine(tmp_path_factory):
    cli = tmp_path_factory.mktemp("bin") / "holostudio3d"
    cli.write_text(ENGINE.format(python=sys.executable))
    cli.chmod(0o755)
    return cli


@pytest.fixture(scope="module")
def worker(tmp_path_factory, engine):
    w = Worker(tmp_path_factory.mktemp("worker"), {"HOLOSTUDIO3D_BIN": str(engine)})
    yield w
    w.stop()


@pytest.fixture()
def client(engine, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    monkeypatch.setenv("PATH", f"{engine.parent}:{__import__('os').environ['PATH']}")
    settings = server._load_settings()
    monkeypatch.setattr(server, "_load_settings", lambda: dict(settings))
    with TestClient(server.app) as c:
        c.srv, c.settings = server, settings
        yield c


def start(client, model, **data):
    body = {"mode": "model", "name": f"vo-{uuid.uuid4().hex[:8]}", "views": VIEWS, "turn": TURN, "yaw": YAW, "pitch": PITCH,
            "render_textured": "true", **data}
    r = client.post("/api/generate/hologram", data=body, files={"model_file": (model.name, model.read_bytes())})
    assert r.status_code == 200, r.text
    return client.srv.JOBS[r.json()["id"]]


def finish(job):
    end = time.time() + 90
    while job.finished_at is None and time.time() < end:
        time.sleep(0.05)
    assert job.finished_at is not None, job.logs
    return job


def folders(job):
    up = job._frame_render.work_dir
    return [up / "turned", job._frame_render.out_dir]


def expected(model, axis, tmp):
    """The views straight from the renderer, view 1 first."""
    if model.suffix == ".splat":
        from splat_render import load_gaussian_splat as load, render_splat_views as render
    else:
        from mesh_render import load_mesh_with_texture as load, render_textured_views as render
    return [np.asarray(Image.open(p)) for p in render(load(model), VIEWS, TURN, YAW, PITCH, 1.0, tmp / axis, axis=axis)]


@pytest.mark.parametrize("make", [make_mesh, make_splat])
@pytest.mark.parametrize("where", ["server", "worker"])
def test_engine_gets_turned_pitch_views(client, worker, tmp_path, where, make):
    if where == "worker":
        client.settings.update(worker.settings)
    model = make(tmp_path)
    job = finish(start(client, model, parallax_axis="vertical", width="30", move_x="4", move_y="9"))
    log = "\n".join(job.logs)
    assert job.status == "done", log
    assert ("Rendering 3 views on this server" in log) == (where == "server")
    assert log.count("Rendering on testpc") == (2 if where == "worker" else 0)  # the views, then the ISO

    got = json.loads(Path(job.meta["iso"]).read_text())
    frames = [np.asarray(Image.open(io.BytesIO(base64.b64decode(f)))) for f in got["frames"]]
    pitch, yaw = expected(model, "pitch", tmp_path), expected(model, "yaw", tmp_path)
    assert not np.array_equal(pitch[0], yaw[0])
    # Last view first, each turned counter-clockwise.
    assert len(frames) == VIEWS and all(np.array_equal(f, np.rot90(v)) for f, v in zip(frames, reversed(pitch)))
    a = got["argv"]
    assert [a[a.index(f) + 1] for f in ("--width", "--move-x", "--move-y")] == ["30.0", "-9.0", "4.0"]
    if where == "worker":
        assert worker.left_over() == []


@pytest.mark.parametrize("where", ["server", "worker"])
def test_horizontal_views_are_not_turned(client, worker, tmp_path, where):
    if where == "worker":
        client.settings.update(worker.settings)
    model = make_mesh(tmp_path)
    job = finish(start(client, model))
    assert job.status == "done", job.logs
    frames = [np.asarray(Image.open(io.BytesIO(base64.b64decode(f)))) for f in json.loads(Path(job.meta["iso"]).read_text())["frames"]]
    assert all(np.array_equal(f, v) for f, v in zip(frames, expected(model, "yaw", tmp_path)))
    assert not (job._frame_render.work_dir / "turned").exists()


def test_worker_that_fails_part_way_still_gives_pitch_views(client, tmp_path, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("cable pulled")

    monkeypatch.setattr(render_worker, "fetch_info", lambda url, token: {
        "name": "fake", "ops": {"mesh-views": render_offload.render_ops.fingerprint("mesh-views")}})
    monkeypatch.setattr(render_offload, "run_remote", broken)
    monkeypatch.setattr(render_worker, "_run_remote", broken)
    client.settings.update(render_worker_enabled=True, render_worker_url="http://127.0.0.1:9", render_worker_token=TOKEN)
    model = make_mesh(tmp_path)
    job = finish(start(client, model, parallax_axis="vertical"))
    assert job.status == "done" and "cable pulled" in "\n".join(job.logs)
    first = np.asarray(Image.open(io.BytesIO(base64.b64decode(json.loads(Path(job.meta["iso"]).read_text())["frames"][0]))))
    assert np.array_equal(first, np.rot90(expected(model, "pitch", tmp_path)[-1]))


@pytest.mark.parametrize("stage", ["rendering", "turning"])
def test_cancel_leaves_no_views(client, tmp_path, monkeypatch, stage):
    import parallax

    box = []
    if stage == "rendering":
        hook, target, name = client.srv.Job.emit, client.srv.Job, "emit"

        def stop(self, line):
            hook(self, line)
            if line == f"Rendered view 1 of {VIEWS}":
                self.status = "cancelled"
    else:
        hook, target, name = parallax.turn_all, parallax, "turn_all"

        def stop(*a):
            out = hook(*a)
            box[0].status = "cancelled"
            return out
    monkeypatch.setattr(target, name, stop)
    monkeypatch.setattr(client.srv, "JOB_START_HOOKS", [box.append])
    job = finish(start(client, make_mesh(tmp_path), parallax_axis="vertical"))
    assert job.status == "cancelled" and job.returncode == -1
    assert not any(d.exists() for d in folders(job)) and not Path(job.meta["iso"]).exists()


def test_broken_model_fails_the_job_with_the_reason(client, tmp_path):
    bad = tmp_path / "bad.glb"
    bad.write_bytes(b"nope")
    job = finish(start(client, bad, parallax_axis="vertical"))
    assert job.status == "failed" and job.logs[-1].startswith("[error] Rendering the views failed: ")
    assert not any(d.exists() for d in folders(job))


def test_failure_while_turning_is_named(client, tmp_path, monkeypatch):
    import parallax

    def full(*a):
        raise OSError("disk full")

    monkeypatch.setattr(parallax, "turn_all", full)
    job = finish(start(client, make_mesh(tmp_path), parallax_axis="vertical"))
    assert job.status == "failed" and job.logs[-1] == "[error] Could not turn the views for vertical parallax: disk full"
    assert not any(d.exists() for d in folders(job))
