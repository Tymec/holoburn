"""Tests for worker /api/hello + /api/pair and POST /api/render-worker/discover (M4.6 package D).

Run inside the app image:
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q -p no:cacheprovider tests/test_worker_discovery.py
"""

import hashlib
import hmac
import json
import os
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "worker"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

TOKEN = "ab" * 24


def _serve(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture()
def worker():
    import holoburn_worker as w

    w.CFG.token = TOKEN.encode()
    w.CFG.name = "testbox"
    srv = _serve(w.Handler)
    yield srv.server_address[1]
    srv.shutdown()


def _get(port, path, headers=None):
    import urllib.request
    import urllib.error

    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _post(port, path, body):
    import urllib.request
    import urllib.error

    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_hello_is_open_and_minimal(worker):
    code, d = _get(worker, "/api/hello")
    assert code == 200
    assert d == {"service": "holoburn-worker", "name": "testbox", "version": d["version"], "protocol": 1,
                 "pairing": "hmac-sha256-v1"}
    assert "cli" not in d


def test_pair_proof_and_bad_nonce(worker):
    nonce = "0f" * 16
    code, d = _post(worker, "/api/pair", {"nonce": nonce})
    exp = hmac.new(TOKEN.encode(), f"holoburn-worker-pair:v1:{nonce}".encode(), hashlib.sha256).hexdigest()
    assert code == 200 and d == {"proof": exp}
    for bad in ({"nonce": "xyz"}, {"nonce": "AB" * 16}, {"nonce": "ab"}, {}, {"nonce": 5}):
        assert _post(worker, "/api/pair", bad)[0] == 400


def test_other_routes_still_need_auth(worker):
    assert _get(worker, "/api/info")[0] == 401
    code, d = _get(worker, "/api/info", {"Authorization": f"Bearer {TOKEN}"})
    assert code == 200 and "holostudio3d_ref" in d


class Recorder(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):  # legacy worker
        n = int(self.headers.get("Content-Length") or 0)
        self.seen.append((self.path, dict(self.headers), self.rfile.read(n)))
        body = b'{"error": "unauthorized"}'
        self.send_response(401)
        self.send_header("Server", "HoloBurnWorker/1.0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    import render_worker
    import server

    # Allow loopback in the private-range check, for the test only.
    monkeypatch.setattr(render_worker, "_is_private", lambda ip: ip.is_loopback or any(ip in n for n in render_worker._DISCOVER_NETS))
    # A free port, not 8766: a real worker running on this machine would answer the scan.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        monkeypatch.setattr(render_worker, "DISCOVER_PORT", s.getsockname()[1])
    with TestClient(server.app) as c:
        yield c
        c.post("/api/render-worker/config", json={"url": "", "token": "", "clear_token": True})


def _scan(client, port, token):
    client.post("/api/render-worker/config", json={"url": f"http://127.0.0.1:{port}", "token": token, "clear_token": not token})
    return client.post("/api/render-worker/discover", json={"subnet": "127.0.0.1/32"})


def test_discover_paired_true_and_false(client, worker):
    r = _scan(client, worker, TOKEN)
    assert r.status_code == 200, r.text
    d = r.json()
    import render_worker

    assert d["ports"] == [render_worker.DISCOVER_PORT, worker] and not d["partial"]
    w = d["workers"][0]
    assert w["name"] == "testbox" and w["paired"] is True and w["legacy"] is False and w["current"] is True
    r = _scan(client, worker, "cd" * 24)
    assert r.json()["workers"][0]["paired"] is False
    client.post("/api/render-worker/config", json={"token": "", "clear_token": True})
    assert client.post("/api/render-worker/discover", json={"subnet": "127.0.0.1/32"}).json()["workers"][0]["paired"] is None


def test_discover_legacy_and_token_never_sent(client):
    Recorder.seen = []
    srv = _serve(Recorder)
    try:
        d = _scan(client, srv.server_address[1], TOKEN).json()
    finally:
        srv.shutdown()
    w = d["workers"][0]
    assert w["legacy"] is True and w["paired"] is None
    assert Recorder.seen and all(TOKEN.encode() not in json.dumps(h).encode() + b for _, h, b in Recorder.seen)


def test_token_not_in_worker_requests(client, worker):
    import holoburn_worker as w

    seen = []
    orig = w.Handler.do_POST

    def spy(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        seen.append((dict(self.headers), raw))
        self.rfile = __import__("io").BytesIO(raw)
        return orig(self)

    w.Handler.do_POST = spy
    try:
        _scan(client, worker, TOKEN)
    finally:
        w.Handler.do_POST = orig
    assert seen and all(TOKEN.encode() not in json.dumps(h).encode() + b for h, b in seen)


def test_subnet_validation(client):
    for bad in ("8.8.8.0/24", "192.168.0.0/16", "nonsense", "fe80::/64", "10.0.0.0/8"):
        assert client.post("/api/render-worker/discover", json={"subnet": bad}).status_code == 400
    client.post("/api/render-worker/config", json={"url": "http://worker.local:8766"})
    r = client.post("/api/render-worker/discover", json={})
    assert r.status_code == 400 and "subnet" in r.json()["detail"]


def test_infers_subnet_from_forwarded_for(client, monkeypatch):
    import render_worker

    async def fake(host, port, token, sem):
        return None

    monkeypatch.setattr(render_worker, "_probe", fake)
    r = client.post("/api/render-worker/discover", json={}, headers={"X-Forwarded-For": "192.168.7.20, 10.0.0.1"})
    assert r.status_code == 200 and r.json()["subnet"] == "192.168.7.0/24" and r.json()["scanned"] == 254


def test_concurrent_scan_409(client, monkeypatch):
    import asyncio
    import render_worker

    started = threading.Event()

    async def slow(host, port, token, sem):
        started.set()
        await asyncio.sleep(1.0)
        return None

    monkeypatch.setattr(render_worker, "_probe", slow)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=client.post("/api/render-worker/discover", json={"subnet": "192.168.1.0/32"})))
    t.start()
    assert started.wait(5)
    r2 = client.post("/api/render-worker/discover", json={"subnet": "192.168.1.0/32"})
    t.join()
    assert r2.status_code == 409 and out["r"].status_code == 200


def test_keyed_request_forbidden(client):
    import server

    _, secret = server.app.state.assistants.keys.create("t-script", "", "rest")
    r = client.post("/api/render-worker/discover", json={"subnet": "127.0.0.1/32"}, headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 403


def test_activity_entry(client):
    client.post("/api/render-worker/discover", json={"subnet": "127.0.0.1/32"})
    items = client.get("/api/activity", params={"tool": "render_worker.discover"}).json()["items"]
    assert items and items[0]["source"] == "ui"


def test_worker_accepts_numbers_in_exponent_form():
    """A measured preset's pitch terms print as -3.9e-05; rejecting them sent every 2D Art build to the server."""
    import holoburn_worker as w

    argv = ["disc-image-studio", "solve", "--pitch-linear", "-3.9256854319227684e-05", "--pitch-quadratic", "6.96e-05"]
    assert w.validate_argv(argv) == argv
    with pytest.raises(ValueError):
        w.validate_argv(["disc-image-studio", "solve", "--x", "-3.9e-05;rm"])
