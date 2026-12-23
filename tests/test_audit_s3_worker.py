"""Second audit, package S3: a render worker takes its engine down with it, keeps callers and folders in bounds, and a broken
worker cannot hold a build or hand over something that is not a disc image. A shell script stands in for the engine."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_render_offload import ROOT, TOKEN, FakeJob, FakeWorker, Worker  # noqa: E402

import render_worker as rw  # noqa: E402

WORKER = ROOT / "worker" / "holoburn_worker.py"


def alive(pid):
    try:
        return "Z" not in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False


@pytest.fixture()
def slow(tmp_path):
    cli = tmp_path / "holostudio3d"
    cli.write_text(f'#!/bin/sh\n[ "$1" = hologram ] || {{ echo v; exit 0; }}\necho $$ > {tmp_path}/pid\nexec sleep 60\n')
    cli.chmod(0o755)
    w = Worker(tmp_path, {"HOLOSTUDIO3D_BIN": str(cli)})
    yield w, tmp_path / "pid"
    w.proc.kill()
    w.proc.wait(timeout=10)


# ── P8-1 ──


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGKILL])
def test_the_engine_ends_with_its_worker(slow, sig):
    w, pidfile = slow
    jid = json.loads(w.call("POST", "/api/jobs", {})[1])["job_id"]
    assert stat.S_IMODE((w.jobs / jid).stat().st_mode) == 0o700

    def start():
        try:
            w.call("POST", f"/api/jobs/{jid}/run", {"argv": ["holostudio3d", "hologram", "--out", "@out/x.iso"]})
        except Exception:
            pass  # the worker goes away under it

    threading.Thread(target=start, daemon=True).start()
    end = time.time() + 10
    while time.time() < end and not (pidfile.is_file() and pidfile.read_text().strip()):
        time.sleep(0.05)
    pid = int(pidfile.read_text())
    try:
        assert alive(pid)
        w.proc.send_signal(sig)
        w.proc.wait(timeout=10)
        end = time.time() + 5
        while time.time() < end and alive(pid):
            time.sleep(0.05)
        assert not alive(pid)
    finally:
        if alive(pid):
            os.kill(pid, signal.SIGKILL)


# ── P8-3, P8-4 ──


def test_a_negative_length_is_refused(slow):
    w, _ = slow
    jid = json.loads(w.call("POST", "/api/jobs", {})[1])["job_id"]
    with socket.create_connection(("127.0.0.1", w.port), timeout=5) as s:
        s.sendall(f"POST /api/jobs/{jid}/run HTTP/1.0\r\nAuthorization: Bearer {TOKEN}\r\nContent-Length: -1\r\n\r\n{{}}".encode())
        assert b" 400 " in s.recv(200)


def test_a_half_sent_request_does_not_keep_its_thread(monkeypatch):
    sys.path.insert(0, str(WORKER.parent))
    import holoburn_worker as hw

    assert hw.Handler.timeout and hw.PING_S < hw.Handler.timeout <= 120
    monkeypatch.setattr(hw.Handler, "timeout", 0.3)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), hw.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with socket.create_connection(srv.server_address, timeout=5) as s:
            s.sendall(b"GET /api/he")
            assert s.recv(10) == b""
    finally:
        srv.shutdown()
        srv.server_close()


# ── P8-7 ──


def test_the_default_work_folder_is_private(tmp_path, monkeypatch):
    sys.path.insert(0, str(WORKER.parent))
    import holoburn_worker as hw

    assert hw.Config.work_root.name == f"holoburn-worker-{os.getuid()}"
    d = tmp_path / "w"
    d.mkdir(mode=0o755)
    hw.private_dir(d)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    (tmp_path / "link").symlink_to(d)
    with pytest.raises(SystemExit):
        hw.private_dir(tmp_path / "link")
    monkeypatch.setattr(os, "getuid", lambda: 999999)
    with pytest.raises(SystemExit):
        hw.private_dir(d)


def test_a_second_worker_on_the_same_port_leaves_the_jobs_alone(slow):
    w, _ = slow
    jid = json.loads(w.call("POST", "/api/jobs", {})[1])["job_id"]
    r = subprocess.run([sys.executable, "-B", str(WORKER), "--host", "127.0.0.1", "--port", str(w.port), "--work-dir", str(w.jobs)],
                       env={**os.environ, "HOLOBURN_WORKER_TOKEN": TOKEN}, capture_output=True, timeout=60)
    assert r.returncode != 0 and (w.jobs / jid / "in").is_dir()


# ── P8-5, P8-6: the server's side ──


def offload(tmp_path, settings, job=None, extra=()):
    job = job or FakeJob()
    job.cmd = ["holostudio3d", "hologram", *extra, "--out", str(tmp_path / "x.iso")]
    return asyncio.run(rw.try_offload(job, settings, tmp_path)), job


@pytest.mark.parametrize("size", [0, 4, 2049])
def test_only_a_whole_disc_image_is_taken(tmp_path, size):
    rc, job = offload(tmp_path, FakeWorker({}, [{"t": "done", "rc": 0, "size": size}]).settings)
    assert rc is None and "no whole disc image" in job.text and not list(tmp_path.glob("x.iso*"))


class Resp:
    def __init__(self, *chunks):
        self.chunks = list(chunks)

    def read1(self, n):
        return self.chunks.pop(0) if self.chunks else b""


def test_lines_are_read_whole_and_long_ones_left_out():
    big = [b"x" * 60000] * 5
    assert list(rw.stream_lines(Resp(b'{"a"', b":1}\n{", b"}\n", *big, b"end\nlast\n", b"tail"), lambda: False)) == [b'{"a":1}', b"{}", b"last", b"tail"]


def test_bytes_without_a_line_end_in_an_error(monkeypatch):
    monkeypatch.setattr(rw, "IDLE_S", -1)
    with pytest.raises(RuntimeError, match="nothing readable"):
        list(rw.stream_lines(Resp(b"a", b"b"), lambda: False))


def test_cancel_ends_a_build_on_a_worker_that_only_drips(tmp_path):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.end_headers()
            if self.path.endswith("/run"):
                job.status = "cancelled"
                try:
                    for _ in range(80):
                        self.wfile.write(b".")
                        time.sleep(0.1)
                except OSError:
                    pass
            else:
                self.wfile.write(json.dumps({"job_id": "a" * 32, "name": "drip"}).encode())

        do_GET = do_DELETE = do_POST

    job = FakeJob()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    t0 = time.time()
    rc, _ = offload(tmp_path, {"render_worker_enabled": True, "render_worker_token": TOKEN,
                               "render_worker_url": f"http://127.0.0.1:{srv.server_address[1]}"}, job)
    srv.shutdown()
    assert rc == -1 and time.time() - t0 < 4


def test_cancel_during_the_upload_starts_nothing(tmp_path):
    pic = tmp_path / "a.png"
    pic.write_bytes(b"x" * 10)
    fake = FakeWorker({}, [{"t": "done", "rc": 0, "size": 2048}])
    job = FakeJob(lambda j, line: setattr(j, "status", "cancelled") if "Uploading" in line else None)
    real = rw._Upload.read

    def read(self, n=-1):  # the emit above reaches the job through the event loop
        while job.status != "cancelled":
            time.sleep(0.01)
        return real(self, n)

    rw._Upload.read = read
    try:
        rc, _ = offload(tmp_path, fake.settings, job, ("--image", str(pic)))
    finally:
        rw._Upload.read = real
    assert rc == -1 and not any(c.endswith("/run") for c in fake.calls), fake.calls


def test_a_job_cancelled_before_the_upload_sends_nothing(tmp_path):
    pic = tmp_path / "a.png"
    pic.write_bytes(b"x")
    fake, job = FakeWorker({}), FakeJob()
    job.status = "cancelled"
    rc, _ = offload(tmp_path, fake.settings, job, ("--image", str(pic)))
    assert rc == -1 and [c.split()[0] for c in fake.calls if "cancel" not in c] == ["GET", "POST", "DELETE"], fake.calls
