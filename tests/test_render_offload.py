"""Frame renders and depth maps on the PC render worker: negotiation, fallback, validation, equal results.

Most tests start the real worker (worker/holoburn_worker.py) as a process. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_render_offload.py
"""

import asyncio
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import render_offload as ro  # noqa: E402
import render_ops  # noqa: E402
import render_worker as rw  # noqa: E402

TOKEN = "t" * 32
VIEW = {"views": 2, "turn": 12.5, "yaw": 10.0, "pitch": -5.0, "zoom": 1.1, "size": 128}


# ───────────────────────── helpers ─────────────────────────


class FakeJob:
    def __init__(self, on_emit=None):
        self.status, self.logs, self.cmd, self.on_emit = "running", [], [], on_emit

    def emit(self, line):
        self.logs.append(line)
        if self.on_emit:
            self.on_emit(self, line)

    @property
    def text(self):
        return "\n".join(self.logs)


class Worker:
    def __init__(self, tmp, env=None):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url, self.jobs = f"http://127.0.0.1:{self.port}", tmp / "jobs"
        self.proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "worker" / "holoburn_worker.py"), "--host", "127.0.0.1", "--port", str(self.port),
             "--name", "testpc", "--work-dir", str(self.jobs), "--max-file-mb", "8", "--max-total-mb", "12"],
            env={**os.environ, "HOLOBURN_WORKER_TOKEN": TOKEN, "HOLOBURN_DATA_DIR": "/nonexistent", **(env or {})},
            preexec_fn=lambda: ctypes.CDLL(None).prctl(1, 9))  # PR_SET_PDEATHSIG: a killed test run leaves no worker behind
        for _ in range(600):
            try:
                self.info = rw.fetch_info(self.url, TOKEN)
                return
            except Exception:
                assert self.proc.poll() is None, "worker exited"
                time.sleep(0.1)
        self.proc.kill()
        raise RuntimeError("worker did not start")

    @property
    def settings(self):
        return {"render_worker_enabled": True, "render_worker_url": self.url, "render_worker_token": TOKEN}

    def left_over(self):
        return [p.name for p in self.jobs.iterdir()]

    def call(self, method, path, data=b"", **headers):
        """(status, body) without raising on HTTP errors."""
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        try:
            with rw._req(self.url + path, TOKEN, method, data=data, headers=headers) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=10)


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    w = Worker(tmp_path_factory.mktemp("worker"))
    yield w
    w.stop()


@pytest.fixture()
def job_id(worker):
    jid = json.loads(worker.call("POST", "/api/jobs", {})[1])["job_id"]
    yield jid
    worker.call("DELETE", f"/api/jobs/{jid}")


def make_mesh(tmp, name="model.glb"):
    import trimesh

    m = trimesh.creation.icosphere(subdivisions=3)
    m.visual.vertex_colors = np.column_stack([
        ((m.vertices + 1) * 127).astype(np.uint8), np.full(len(m.vertices), 255, np.uint8)])
    p = tmp / name
    m.export(p)
    return p


def make_splat(tmp, n=3000):
    rng = np.random.default_rng(1)
    rec = np.zeros(n, dtype=[("pos", "<f4", 3), ("scale", "<f4", 3), ("rgba", "u1", 4), ("rot", "u1", 4)])
    rec["pos"], rec["scale"] = rng.normal(size=(n, 3)), 0.02
    rec["rgba"], rec["rot"] = rng.integers(60, 255, (n, 4)), 128
    p = tmp / "cloud.splat"
    p.write_bytes(rec.tobytes())
    return p


def frame_request(op, model, out, params=None, **files):
    return ro.FrameRender(op, {"model": model, **files}, {**VIEW, **(params or {})}, out / "views", out)


def run(req, settings, job=None):
    job = job or FakeJob()
    return asyncio.run(ro.run_frames(job, req, settings, threading.Lock())), job


def pictures(req):
    return [p.read_bytes() for p in req.paths]


def same_both_ways(worker, tmp, op, model, params=None, **files):
    """Render on this side and on the worker; return both results after checking where they ran."""
    (tmp / "here").mkdir()
    (tmp / "there").mkdir()
    here, there = (frame_request(op, model, tmp / d, params, **files) for d in ("here", "there"))
    assert run(here, {})[0] == 0
    rc, job = run(there, worker.settings)
    assert rc == 0 and "Rendering on testpc" in job.text and "on this server" not in job.text, job.text
    assert "Rendered view 2 of 2" in job.text
    assert worker.left_over() == []
    assert sorted(p.name for p in (tmp / "there").iterdir()) == ["views"]  # no temp folder left
    return pictures(here), pictures(there)


# ───────────────────────── equal results ─────────────────────────


def test_mesh_views_are_identical(worker, tmp_path):
    a, b = same_both_ways(worker, tmp_path, "mesh-views", make_mesh(tmp_path),
                          {"front_yaw": 30.0, "crop_box": {"x_min": 0.0, "x_max": 1.0, "y_min": 0.1, "y_max": 1.0, "z_min": 0.0, "z_max": 1.0}})
    assert a == b and a[0] != a[1]


def test_splat_views_are_identical(worker, tmp_path):
    a, b = same_both_ways(worker, tmp_path, "splat-views", make_splat(tmp_path), {"front_pitch": 15.0})
    assert a == b


def test_splat_crop_box(worker, tmp_path):
    from splat_render import load_gaussian_splat

    model = make_splat(tmp_path)
    box = {"x_min": 0.0, "x_max": 0.5, "y_min": 0.25, "y_max": 1.0, "z_min": 0.0, "z_max": 1.0}
    whole, cropped = load_gaussian_splat(model).positions, load_gaussian_splat(model, crop_box=box).positions
    lo, span = whole.min(axis=0), np.ptp(whole, axis=0)
    kept = whole[(whole[:, 0] <= lo[0] + span[0] * 0.5) & (whole[:, 1] >= lo[1] + span[1] * 0.25)]
    assert len(cropped) == len(kept) < len(whole)
    kept = (kept - (kept.min(axis=0) + kept.max(axis=0)) / 2) / np.ptp(kept, axis=0).max()
    assert np.allclose(cropped, kept, atol=1e-4)
    a, b = same_both_ways(worker, tmp_path, "splat-views", model, {"crop_box": box})
    assert a == b


def test_files_next_to_the_model_travel_with_it(worker, tmp_path):
    """OBJ + MTL + texture in a sub-folder, with names that need care."""
    d = tmp_path / "asset"
    (d / "my maps").mkdir(parents=True)
    rng = np.random.default_rng(0)
    Image.fromarray(rng.integers(0, 255, (32, 32, 3), dtype=np.uint8)).save(d / "my maps" / "kolor ż.png")
    (d / "m.mtl").write_text("newmtl a\nKd 1 1 1\nmap_Kd my maps/kolor ż.png\n", encoding="utf-8")
    (d / "m.obj").write_text(
        "mtllib m.mtl\nusemtl a\nv -1 -1 0\nv 1 -1 0\nv 1 1 0\nv -1 1 0\nvt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\n"
        "f 1/1 2/2 3/3\nf 1/1 3/3 4/4\n", encoding="utf-8")
    a, b = same_both_ways(worker, tmp_path, "mesh-views", d / "m.obj")
    assert a == b
    sent = {e["path"]: e["main"] for _, e in ro.bundle({"model": d / "m.obj"})}
    assert sent == {"m.obj": True, "m.mtl": False, "my maps/kolor ż.png": False}
    assert all(re.fullmatch(r"f\d{3}", e["upload"]) for _, e in ro.bundle({"model": d / "m.obj"}))


def test_texture_roles(worker, tmp_path):
    tex = tmp_path / "t.png"
    Image.linear_gradient("L").convert("RGB").save(tex)
    a, b = same_both_ways(worker, tmp_path, "mesh-views", make_mesh(tmp_path), texture=tex, auto_texture=None)
    plain = frame_request("mesh-views", tmp_path / "model.glb", tmp_path / "plain")
    assert run(plain, {})[0] == 0
    assert a == b and a != pictures(plain)


def test_custom_shader_is_sent(worker, tmp_path, monkeypatch):
    from shaders import save_custom_shader

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOLOBURN_DATA_DIR", str(data))
    sid = save_custom_shader({"label": "Mine", "params": {"ambient": 0.9, "invert": True}}, data)["id"]
    a, b = same_both_ways(worker, tmp_path, "mesh-views", make_mesh(tmp_path), {"shader_mode": sid})
    std = frame_request("mesh-views", tmp_path / "model.glb", tmp_path / "std")
    assert run(std, {})[0] == 0
    assert a == b and a != pictures(std)


def test_local_matches_a_direct_call(tmp_path):
    from mesh_render import load_mesh_with_texture, render_textured_views

    model = make_mesh(tmp_path)
    req = frame_request("mesh-views", model, tmp_path / "a")
    assert run(req, {})[0] == 0
    direct = render_textured_views(load_mesh_with_texture(model), 2, 12.5, 10.0, -5.0, 1.1, tmp_path / "b", size=128)
    assert pictures(req) == [p.read_bytes() for p in direct]


# ───────────────────────── negotiation ─────────────────────────


def test_worker_reports_its_operations(worker):
    assert worker.info["ops"].items() >= {"mesh-views": render_ops.fingerprint("mesh-views"),
                                          "splat-views": render_ops.fingerprint("splat-views")}.items()
    # what servers before 1.4 read is still there
    assert {"name", "version", "threads", "zstd", "busy", "cli", "max_file_bytes", "max_total_bytes"} <= set(worker.info)


@pytest.mark.parametrize("ops, state", [
    (None, "missing"), ([], "missing"), ({}, "missing"), ({"mesh-views": ""}, "missing"),
    ({"mesh-views": "0" * 16}, "different"), ({"mesh-views": render_ops.fingerprint("mesh-views")}, "ok")])
def test_op_state(ops, state):
    assert ro.op_state({} if ops is None else {"ops": ops}, "mesh-views") == state


class FakeWorker:
    """A worker that answers as told, for old versions and for failures part way."""

    def __init__(self, info, op_lines=(), files=None, op_status=200):
        self.calls, outer = [], self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, body, code=200):
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body)

            def handle_any(self):
                outer.calls.append(f"{self.command} {self.path}")
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/api/info":
                    return self.reply(json.dumps({"name": "fake", "threads": 1, **info}).encode())
                if self.path == "/api/jobs":
                    return self.reply(json.dumps({"job_id": "a" * 32}).encode())
                if self.path.endswith(("/op", "/run")):
                    return self.reply(b"".join(json.dumps(x).encode() + b"\n" for x in op_lines), op_status)
                if "/files/out/" in self.path:
                    return self.reply((files or {}).get(self.path.rsplit("/", 1)[1], b""))
                self.reply(bytes(2048) if self.path.endswith("/output") else b"{}")

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.settings = {"render_worker_enabled": True, "render_worker_token": TOKEN,
                         "render_worker_url": f"http://127.0.0.1:{self.srv.server_address[1]}"}


CURRENT = {"ops": {op: render_ops.fingerprint(op) for op in render_ops.OPS}}


@pytest.mark.parametrize("info, why", [
    ({}, "update the worker image"),
    ({"ops": {"mesh-views": "0" * 16}}, "different rendering code"),
    ({**CURRENT, "busy": True}, "is busy"),
])
def test_unsuitable_worker_gets_no_job(tmp_path, info, why):
    fake = FakeWorker(info)
    req = frame_request("mesh-views", make_mesh(tmp_path), tmp_path / "o")
    rc, job = run(req, fake.settings)
    assert rc == 0 and why in job.text and "on this server" in job.text
    assert fake.calls == ["GET /api/info"] and all(p.is_file() for p in req.paths)


def test_old_server_flow_still_works(tmp_path):
    """The /run protocol as servers before 1.4 use it, with a stand-in for the CLI."""
    cli = tmp_path / "holostudio3d"
    cli.write_text('#!/bin/sh\n[ "$1" = hologram ] || { echo v; exit 0; }\necho "10%"\nhead -c 4096 /dev/zero > "$3"\n')
    cli.chmod(0o755)
    w = Worker(tmp_path, {"HOLOSTUDIO3D_BIN": str(cli)})
    try:
        job = FakeJob()
        out = tmp_path / "x.iso"
        job.cmd = ["holostudio3d", "hologram", "--out", str(out)]
        assert asyncio.run(rw.try_offload(job, w.settings, tmp_path)) == 0
        assert out.read_bytes() == bytes(4096) and "10%" in job.text and w.left_over() == []
    finally:
        w.stop()


def test_connection_test_reports_operations(worker):
    r = asyncio.run(rw.test_connection({"url": worker.url, "token": TOKEN}))
    assert r["ok"] and r["ops"]["mesh-views"] == "ok"


def test_worker_without_rendering_code(tmp_path):
    """holoburn_worker.py copied on its own still builds ISOs, and says it cannot render."""
    lone = tmp_path / "opt"
    lone.mkdir()
    (lone / "holoburn_worker.py").write_bytes((ROOT / "worker" / "holoburn_worker.py").read_bytes())
    code = "import sys, holoburn_worker as w; w.load_ops(); print(w.OPS)"
    r = subprocess.run([sys.executable, "-B", "-c", code], cwd=lone, capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert r.stdout.strip() == "{}", r.stderr


def test_worker_image_has_every_source_file():
    text = (ROOT / "Dockerfile.worker").read_text()
    copied = set(re.findall(r"app/(\w+\.py)", re.search(r"^COPY (app/.*) /opt/holoburn_app/$", text, re.M).group(1)))
    assert copied == set(render_ops.source_files())


def test_fingerprint_covers_local_imports():
    """A rendering module that starts to import another one must list it, or a mismatch goes unnoticed."""
    local = {p.stem for p in (ROOT / "app").glob("*.py")}
    for name, op in render_ops.OPS.items():
        for src in op.sources:
            found = set(re.findall(r"^\s*(?:from|import) (\w+)", (ROOT / "app" / src).read_text(), re.M)) & local
            missing = found - {Path(s).stem for s in op.sources}
            # depth_ai only takes release_memory() from mesh_render, which cannot change the result
            assert missing <= ({"mesh_render"} if name == "depth-map" else set()), (name, src)


# ───────────────────────── fallback ─────────────────────────


def _done(**kw):
    import hashlib

    data = kw.pop("data", b"")
    return {"t": "done", "rc": 0, "files": [
        {"name": n, "size": kw.get("size", len(data)), "sha256": kw.get("sha", hashlib.sha256(data).hexdigest())}
        for n in ("frame_00.png", "frame_01.png")]}


@pytest.mark.parametrize("lines, files, why", [
    ([{"t": "log", "line": "Rendered view 1 of 2"}], {}, "dropped before"),
    ([{"t": "log", "line": "error: out of paint"}, {"t": "done", "rc": 2}], {}, "out of paint"),
    ([{"t": "done", "rc": -9}], {}, "code -9"),
    ([{"t": "done", "rc": 0, "files": []}], {}, "did not return frame_00.png"),
    ([_done(data=b"junk")], {"frame_00.png": b"junk"}, "cannot identify"),
    ([_done(data=b"junk", sha="0")], {"frame_00.png": b"junk"}, "damaged"),
    ([_done(data=b"junk")], {"frame_00.png": b"junkjunk"}, "damaged"),
    ([_done(size=10**12)], {}, "unexpected size"),
])
def test_failure_part_way_falls_back(tmp_path, lines, files, why):
    fake = FakeWorker(CURRENT, lines, files)
    req = frame_request("mesh-views", make_mesh(tmp_path), tmp_path / "o")
    rc, job = run(req, fake.settings)
    assert rc == 0 and why in job.text and "falling back" in job.text, job.text
    assert all(Image.open(p).size == (128, 128) for p in req.paths)
    assert [p.name for p in (tmp_path / "o").iterdir()] == ["views"]
    assert fake.calls[-1] == "DELETE /api/jobs/" + "a" * 32


def test_offline_worker_falls_back(tmp_path):
    req = frame_request("mesh-views", make_mesh(tmp_path), tmp_path / "o")
    rc, job = run(req, {"render_worker_enabled": True, "render_worker_token": TOKEN, "render_worker_url": "http://127.0.0.1:9"})
    assert rc == 0 and "offline" in job.text


def test_worker_killed_while_rendering_falls_back(tmp_path):
    w = Worker(tmp_path)
    job = FakeJob(lambda j, line: w.proc.kill() if "view 1 of" in line and w.proc.poll() is None else None)
    try:
        req = frame_request("mesh-views", make_mesh(tmp_path), tmp_path / "o", {"views": 7, "size": 2048})
        rc, _ = run(req, w.settings, job)
    finally:
        w.proc.kill()
        w.proc.wait(timeout=10)
    assert rc == 0 and "falling back" in job.text and len([p for p in req.paths if p.is_file()]) == 7


def test_unsupported_values_still_render_here(worker, tmp_path):
    """Anything the worker would refuse must not change what the server accepts."""
    req = frame_request("mesh-views", make_mesh(tmp_path), tmp_path / "o", {"yaw": 99999.0})
    rc, job = run(req, worker.settings)
    assert rc == 0 and "yaw must be a number" in job.text and worker.left_over() == []


def test_broken_model_fails_the_job(worker, tmp_path):
    bad = tmp_path / "bad.glb"
    bad.write_bytes(b"nope")
    with pytest.raises(RuntimeError, match="Rendering the views failed"):
        run(frame_request("mesh-views", bad, tmp_path / "o"), worker.settings)
    assert worker.left_over() == [] and not (tmp_path / "o" / "views").exists()


# ───────────────────────── cancel ─────────────────────────


@pytest.mark.parametrize("remote", [False, True])
def test_cancel(worker, tmp_path, remote):
    def stop(job, line):
        if "view 1 of" in line:
            job.status = "cancelled"

    job = FakeJob(stop)
    req = frame_request("mesh-views", make_mesh(tmp_path), tmp_path / "o", {"views": 40, "size": 2048})
    t0 = time.time()
    rc, _ = run(req, worker.settings if remote else {}, job)
    assert rc == -1 and time.time() - t0 < 20
    assert "view 40" not in job.text and "falling back" not in job.text
    assert [p for p in (tmp_path / "o").glob("**/*")] == [] and worker.left_over() == []
    assert rw.fetch_info(worker.url, TOKEN)["busy"] is False


# ───────────────────────── validation ─────────────────────────

GOOD = {"op": "mesh-views", "params": {k: VIEW[k] for k in ("views", "turn", "yaw", "pitch", "zoom")},
        "files": [{"upload": "f000", "role": "model", "path": "m.glb", "main": True}]}


def _with(**kw):
    return {**GOOD, **kw}


def _file(**kw):
    return _with(files=[{**GOOD["files"][0], **kw}])


BAD = [
    [], "x", {}, _with(op="sh"), _with(op=["mesh-views"]), _with(op="__import__"),
    _with(params=None), _with(params={}), _with(params={**GOOD["params"], "cmd": "id"}),
    _with(params={**GOOD["params"], "views": 65}), _with(params={**GOOD["params"], "views": 0}),
    _with(params={**GOOD["params"], "views": 2.5}), _with(params={**GOOD["params"], "views": True}),
    _with(params={**GOOD["params"], "size": 100000}), _with(params={**GOOD["params"], "zoom": float("nan")}),
    _with(params={**GOOD["params"], "yaw": float("inf")}), _with(params={**GOOD["params"], "yaw": "1"}),
    _with(params={**GOOD["params"], "shader_mode": "../x"}), _with(params={**GOOD["params"], "axis": "roll"}), _with(params={**GOOD["params"], "hidden_parts": "a"}),
    _with(params={**GOOD["params"], "crop_box": {"x_min": 0}}), _with(shader=[1]),
    _with(files=[]), _with(files=None), _with(files=[1]), _with(files=GOOD["files"] * 2),
    _file(path="../m.glb"), _file(path="/etc/m.glb"), _file(path="a/../../m.glb"), _file(path="a\\m.glb"),
    _file(path="a//m.glb"), _file(path="./m.glb"), _file(path="m\0.glb"), _file(path=""), _file(path="x" * 300 + ".glb"),
    _file(path="m.zip"), _file(path="m.py"), _file(upload="../f"), _file(upload="/etc/passwd"), _file(upload="a/b"),
    _file(role="out"), _file(role="../x"), _file(main=False),
    _with(files=[{**GOOD["files"][0], "upload": f"f{i}", "path": f"{i}.glb", "main": i == 0} for i in range(401)]),
]


@pytest.mark.parametrize("body", BAD, ids=range(len(BAD)))
def test_bad_requests_are_refused(body):
    with pytest.raises(ValueError):
        render_ops.check_request(body)


def test_good_request_is_normalised():
    r = render_ops.check_request({**GOOD, "extra": "ignored", "shader": {"ambient": 99, "x": "y"}})
    assert set(r) == {"op", "params", "files", "shader"}
    assert r["params"]["size"] == 720 and r["params"]["shader_mode"] == "standard" and r["params"]["hidden_parts"] == []
    assert r["shader"]["ambient"] == 1.0 and "x" not in r["shader"]


def test_worker_refuses_bad_requests(worker, job_id):
    for body in (_with(op="sh"), _file(path="../../x.glb"), GOOD):  # GOOD: the file was never uploaded
        assert worker.call("POST", f"/api/jobs/{job_id}/op", body)[0] == 400
    assert worker.call("POST", f"/api/jobs/{'0' * 32}/op", GOOD)[0] == 404
    assert worker.call("POST", "/api/jobs/../op", GOOD)[0] == 404


def test_worker_needs_the_token(worker, job_id):
    for method, path in (("POST", f"/api/jobs/{job_id}/op"), ("GET", f"/api/jobs/{job_id}/files/out/frame_00.png")):
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(worker.url + path, method=method))
        assert e.value.code == 401


def test_uploads_are_limited(worker, job_id):
    put = lambda name, data: worker.call("PUT", f"/api/jobs/{job_id}/files/in/{name}", data)[0]  # noqa: E731
    assert put("a", b"x" * (8 << 20)) == 200
    over = urllib.request.Request(f"{worker.url}/api/jobs/{job_id}/files/in/b", data=b"", method="PUT",
                                  headers={"Authorization": f"Bearer {TOKEN}", "Content-Length": str(5 << 20)})
    with pytest.raises(urllib.error.HTTPError) as e:  # 13 MB in all, 12 allowed; refused before any data is read
        urllib.request.urlopen(over, timeout=10)
    assert e.value.code == 413
    for name in ("..%2fx", "..", ".hidden", "%2e%2e"):
        assert put(name, b"x") in (400, 404)
    big = urllib.request.Request(f"{worker.url}/api/jobs/{job_id}/files/in/c", data=b"", method="PUT",
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Length": str(9 << 20)})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(big, timeout=10)
    assert e.value.code == 413


def test_results_cannot_reach_other_files(worker, job_id):
    for name in ("..%2frequest.json", "..", "request.json", "%2e%2e%2frequest.json"):
        assert worker.call("GET", f"/api/jobs/{job_id}/files/out/{name}", None)[0] == 404


def test_model_cannot_read_outside_its_folder(worker, tmp_path):
    """A .gltf that points at a file outside the upload must not get its contents."""
    secret = tmp_path / "secret.bin"
    secret.write_bytes(np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], np.float32).tobytes())
    for uri in (str(secret), "../" * 12 + str(secret).lstrip("/")):
        d = tmp_path / f"g{len(uri)}"
        d.mkdir()
        (d / "m.gltf").write_text(json.dumps({
            "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"}],
            "bufferViews": [{"buffer": 0, "byteLength": 36}], "buffers": [{"uri": uri, "byteLength": 36}]}))
        job = FakeJob()
        with pytest.raises(RuntimeError):
            run(frame_request("mesh-views", d / "m.gltf", d / "o"), worker.settings, job)
        assert "Rendering on testpc" in job.text and "[render worker] failed" in job.text


# ───────────────────────── depth ─────────────────────────


def test_depth_uses_the_worker_result_or_the_local_model(tmp_path, monkeypatch):
    import depth_ai

    monkeypatch.setattr(depth_ai, "_infer_local_onnx", lambda img, d: np.zeros((img.height, img.width), np.float32))
    src = tmp_path / "i.png"
    for n, (hook, want) in enumerate([(None, 0), (lambda im: None, 0), (lambda im: np.ones((im.height, im.width), np.float32), 255)]):
        Image.new("RGB", (40, 30), (n, 0, 0)).save(src)
        png, engine, cached = depth_ai.estimate_depth_map(src.read_bytes(), tmp_path / "d", engine="local", smooth=0, offload=hook)
        assert engine == "local" and not cached
        assert np.asarray(Image.open(__import__("io").BytesIO(png)))[5, 5] == want


def test_depth_offload_reads_the_map(tmp_path):
    import hashlib
    import io

    values = np.arange(1200, dtype=np.uint8).reshape(30, 40)
    buf = io.BytesIO()
    Image.fromarray(values, mode="L").save(buf, "PNG")
    png = buf.getvalue()
    done = {"t": "done", "rc": 0, "files": [{"name": "depth.png", "size": len(png), "sha256": hashlib.sha256(png).hexdigest()}]}
    off = ro.DepthOffload(FakeWorker(CURRENT, [done], {"depth.png": png}).settings)
    raw = off(Image.new("RGB", (40, 30)))
    assert off.worker == "fake" and np.array_equal(np.round(raw * 255), values)
    assert off(Image.new("RGB", (41, 30))) is None  # wrong size: estimated here instead


@pytest.mark.parametrize("settings", [{}, FakeWorker({}).settings, FakeWorker({**CURRENT, "busy": True}).settings,
                                      {"render_worker_enabled": True, "render_worker_token": TOKEN, "render_worker_url": "http://127.0.0.1:9"}])
def test_depth_offload_steps_aside(settings):
    off = ro.DepthOffload(settings)
    assert off(Image.new("RGB", (8, 8))) is None and off.worker == ""


# ───────────────────────── the generate endpoint ─────────────────────────


@pytest.mark.parametrize("preset", ["dvd-5-120mm"])
def test_generate_renders_inside_the_job(tmp_path, monkeypatch, preset):
    from fastapi.testclient import TestClient
    import server

    async def no_run(job):
        pass

    monkeypatch.setattr(server, "_run_job", no_run)
    with TestClient(server.app) as c, make_mesh(tmp_path).open("rb") as fh:
        r = c.post("/api/generate/hologram", data={"mode": "model", "name": "offl", "views": "3", "yaw": "7", "preset": preset,
                                                   "render_textured": "true"}, files={"model_file": ("m.glb", fh)})
        assert r.status_code == 200, r.text
        job = server.JOBS.pop(r.json()["id"])  # _run_job is off: the job would stay queued in the module global for later tests
    req = job._frame_render
    assert req.op == "mesh-views" and req.params["yaw"] == 7 and req.params["views"] == 3
    assert job.cmd[job.cmd.index("--frames") + 1].split(",") == [str(p) for p in req.paths] and len(req.paths) == 3
    assert not any(p.exists() for p in req.paths)
    render_ops.check_params(req.op, req.params)  # everything the server sends is known to the worker


@pytest.mark.parametrize("build, sent", [("other", False), ("mine", True)])
def test_mirrored_copies_skip_an_out_of_date_worker(tmp_path, monkeypatch, build, sent):
    """An older CLI would ignore --mirror-copies and write the copies unmirrored."""
    monkeypatch.setattr(rw.worker_build, "build_id", lambda: "mine")
    fake = FakeWorker({"build": build}, [{"t": "done", "rc": 0, "size": 2048}])
    job = FakeJob()
    job.cmd = ["holostudio3d", "hologram", "--mirror-copies", "x", "--out", str(tmp_path / "d.iso")]
    rc = asyncio.run(rw.try_offload(job, fake.settings, tmp_path))
    assert (rc == 0) is sent, job.text
    assert ("cannot mirror copies" in job.text) is not sent


@pytest.mark.parametrize("build, sent", [("other", False), ("mine", True)])
def test_full_disc_skips_an_out_of_date_worker(tmp_path, monkeypatch, build, sent):
    """An older CLI would refuse --full-disc as an unknown option."""
    monkeypatch.setattr(rw.worker_build, "build_id", lambda: "mine")
    fake = FakeWorker({"build": build}, [{"t": "done", "rc": 0, "size": 2048}])
    job = FakeJob()
    job.cmd = ["holostudio3d", "hologram", "--full-disc", "--out", str(tmp_path / "d.iso")]
    rc = asyncio.run(rw.try_offload(job, fake.settings, tmp_path))
    assert (rc == 0) is sent, job.text
    assert ("cannot make a full-disc picture" in job.text) is not sent
