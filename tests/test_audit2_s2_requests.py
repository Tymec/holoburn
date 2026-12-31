"""Requests HoloBurn makes: limits, time-outs, cut-off answers, and where a key is sent. Loopback servers only."""
import hashlib
import http.server
import json
import shutil
import ssl
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import ai_gen  # noqa: E402
import depth_ai  # noqa: E402
import mcp_media  # noqa: E402
import jsharness  # noqa: E402
import render_worker as rw  # noqa: E402

KEY = "Bearer SECRET"


@pytest.fixture
def web(monkeypatch):
    """web(handler) starts a server whose GET, POST and DELETE call handler(request); it returns the address."""
    monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
    monkeypatch.setattr(mcp_media, "_ip_allowed", lambda *a, **k: True)
    monkeypatch.setattr(ai_gen.time, "sleep", lambda s: None)
    running = []

    def start(handler, context=None):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    handler(self)
                except OSError:  # the client hung up
                    pass

            do_POST = do_DELETE = do_GET

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        srv.handle_error = lambda *a: None
        if context:
            srv.socket = context.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        running.append(srv)
        return f"http{'s' if context else ''}://localhost:{srv.server_port}"

    yield start
    for srv in running:
        srv.shutdown()
        srv.server_close()


def answer(h, body=b"", code=200, length=None, **headers):
    h.send_response(code)
    h.send_header("Content-Length", str(len(body) if length is None else length))
    for k, v in headers.items():
        h.send_header(k.replace("_", "-"), v)
    h.end_headers()
    h.wfile.write(body)


# ───────────────────────── imports from a URL ─────────────────────────


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_the_body_of_a_redirect_is_not_read(web, tmp_path, code):
    sent = []

    def handler(h):
        if h.path == "/real.obj":
            return answer(h, b"v 0 0 0\n")
        h.send_response(code)
        h.send_header("Location", "/real.obj")
        h.end_headers()
        for _ in range(400):  # 40 MB: more than the socket buffers hold
            h.wfile.write(b"x" * 100_000)
            sent.append(1)

    path, name = mcp_media.fetch_public_url(web(handler) + "/a", 1000, tmp_path)
    assert path.read_bytes() == b"v 0 0 0\n" and name == "real.obj"
    assert len(sent) < 400


def test_a_redirect_to_a_private_address_is_still_refused(web, tmp_path, monkeypatch):
    base = web(lambda h: answer(h, code=302, Location="http://10.0.0.1/x.obj"))
    monkeypatch.setattr(mcp_media, "_ip_allowed", lambda ip, *a: not str(ip).startswith("10."))
    with pytest.raises(mcp_media.MediaError):
        mcp_media.fetch_public_url(base + "/a", 1000, tmp_path)


def test_a_cut_off_import_is_refused(web, tmp_path):
    base = web(lambda h: answer(h, b"v 0 0 0\n" * 1000, length=1_000_000))
    with pytest.raises(mcp_media.MediaError, match="before the whole file"):
        mcp_media.fetch_public_url(base + "/a.obj", 2_000_000, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.fixture
def tls(tmp_path_factory, monkeypatch):
    if not shutil.which("openssl"):
        pytest.skip("needs openssl")
    d = tmp_path_factory.mktemp("tls")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost", "-keyout", d / "k", "-out", d / "c"],
                   check=True, capture_output=True)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(d / "c", d / "k")
    trusting = ssl.create_default_context(cafile=str(d / "c"))
    monkeypatch.setattr(mcp_media.ssl, "create_default_context", lambda *a, **k: trusting)
    return server


def test_https_imports_work(web, tls, tmp_path):
    path, _ = mcp_media.fetch_public_url(web(lambda h: answer(h, b"v 0 0 0\n"), tls) + "/a.obj", 1000, tmp_path)
    assert path.read_bytes() == b"v 0 0 0\n"


def test_the_time_limit_also_ends_an_https_download(web, tls, tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_media, "TOTAL_TIMEOUT", 1)

    def drip(h):
        h.wfile.write(b"HTTP/1.1 200 OK\r\n")
        for _ in range(16):  # headers that keep coming for 8 seconds
            threading.Event().wait(0.5)
            h.wfile.write(b"X-A: b\r\n")
        h.wfile.write(b"\r\n")

    start = time.monotonic()
    with pytest.raises(mcp_media.MediaError, match="longer than"):
        mcp_media.fetch_public_url(web(drip, tls) + "/a.obj", 1000, tmp_path)
    assert time.monotonic() - start < 4


# ───────────────────────── AI answers ─────────────────────────


def test_a_result_must_be_a_web_address(web, tmp_path):
    secret = tmp_path / "x.png"
    secret.write_bytes(b"local file")
    base = web(lambda h: answer(h, json.dumps({"glb_url": secret.as_uri()}).encode(), Content_Type="application/json"))
    with pytest.raises(RuntimeError, match="http"):
        ai_gen._download_bytes(secret.as_uri())
    with pytest.raises(RuntimeError, match="http"):
        ai_gen._extract_image_from_json({"image_url": secret.as_uri()})
    with pytest.raises(RuntimeError, match="not an http"):
        ai_gen.generate_3d_mesh_glb("cube", {"ai_enabled": True, "ai_3d_provider": "custom", "ai_3d_endpoint": base})


def test_an_ai_answer_has_a_size_limit(web, monkeypatch):
    hits = []
    base = web(lambda h: (hits.append(1), answer(h, b"x" * 5000)))
    monkeypatch.setattr(ai_gen, "MAX_RESULT_BYTES", 1000, raising=False)
    monkeypatch.setattr(ai_gen, "MAX_ANSWER_BYTES", 1000, raising=False)
    with pytest.raises(RuntimeError, match="limit"):
        ai_gen._download_bytes(base)
    with pytest.raises(RuntimeError, match="limit"):
        ai_gen._http_json(base)
    assert len(hits) == 2  # not tried again


def test_an_answer_has_a_total_time_limit():
    class Slow:
        def read1(self, n):
            threading.Event().wait(0.02)
            return b"x"

    with pytest.raises(RuntimeError, match="longer"):
        depth_ai.read_limited(Slow(), 1000, seconds=0.1)


def test_a_cut_off_ai_result_is_fetched_again(web):
    hits = []

    def handler(h):
        hits.append(1)
        answer(h, b"glTF" if len(hits) == 1 else b"glTF-all", length=8)

    assert ai_gen._download_bytes(web(handler)) == b"glTF-all" and len(hits) == 2


def test_an_ai_error_still_says_why(web):
    base = web(lambda h: answer(h, b"quota used up", code=402))
    with pytest.raises(RuntimeError, match="HTTP 402 .*quota used up"):
        ai_gen._http_json(base, payload={}, method="POST")


# ───────────────────────── keys and redirects ─────────────────────────


def test_a_key_does_not_follow_a_redirect(web, monkeypatch):
    from PIL import Image

    first, other = [], []
    there = web(lambda h: (other.append(h.headers.get("Authorization")), answer(h, b"{}")))
    here = web(lambda h: (first.append(h.headers.get("Authorization")), answer(h, code=302, Location=there + "/x")))
    ai_gen._http_json(here, headers={"Authorization": KEY})
    ai_gen._http_json(here, method="POST", payload={"a": 1}, headers={"Authorization": KEY})
    rw._req(here, "SECRET").read()
    monkeypatch.setattr(depth_ai, "HF_API_ENDPOINT_TMPL", here + "/{model}")
    with pytest.raises(RuntimeError):
        depth_ai._infer_hf_api(Image.new("RGB", (4, 4)), "SECRET")
    assert first == [KEY] * 4 and other == [None] * 4


def test_the_replicate_token_only_goes_to_replicate(monkeypatch):
    asked = []
    monkeypatch.setattr(ai_gen, "_http_json", lambda url, **k: asked.append(url) or (200, {"status": "succeeded"}, b"", ""))
    monkeypatch.setattr(ai_gen.time, "sleep", lambda s: None)
    for url in ("https://other.example/v1/predictions/1", "http://api.replicate.com/v1/x", "https://api.replicate.com.example/x"):
        with pytest.raises(RuntimeError, match="another server"):
            ai_gen._poll_replicate_prediction({"status": "starting", "urls": {"get": url}}, "k")
    assert not asked
    good = "https://api.replicate.com/v1/predictions/1"
    assert ai_gen._poll_replicate_prediction({"status": "starting", "urls": {"get": good}}, "k")["status"] == "succeeded"
    assert asked == [good]


# ───────────────────────── the depth model ─────────────────────────


def test_a_cut_off_depth_model_is_not_installed(web, tmp_path, monkeypatch):
    whole = b"m" * 1_500_000
    base = web(lambda h: answer(h, whole[:1_200_000] if h.path == "/cut" else whole, length=len(whole)))
    digest = hashlib.sha256(whole).hexdigest()
    monkeypatch.setattr(depth_ai, "LOCAL_MODELS", [(base + "/cut", digest)])
    with pytest.raises(RuntimeError, match="whole file"):
        depth_ai._ensure_local_model(tmp_path)
    assert not depth_ai.local_model_path(tmp_path).exists()
    monkeypatch.setattr(depth_ai, "LOCAL_MODELS", [(base + "/cut", digest), (base + "/ok", digest)])
    assert depth_ai._ensure_local_model(tmp_path).read_bytes() == whole


def test_a_far_too_big_depth_model_is_refused(web, tmp_path, monkeypatch):
    base = web(lambda h: answer(h, b"m" * 1_500_000))
    monkeypatch.setattr(depth_ai, "LOCAL_MODELS", [(base, "0" * 64)])
    monkeypatch.setattr(depth_ai, "MAX_MODEL_BYTES", 1_200_000, raising=False)
    with pytest.raises(RuntimeError, match="bigger"):
        depth_ai._ensure_local_model(tmp_path)


@pytest.mark.parametrize("error,kept", [("InvalidProtobuf", False), ("RuntimeException", True)])
def test_only_a_damaged_depth_model_is_deleted(tmp_path, monkeypatch, error, kept):
    from PIL import Image

    mp = depth_ai.local_model_path(tmp_path)
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_bytes(b"m" * 1_100_000)

    def load(*a, **k):
        raise type(error, (Exception,), {})("no")

    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(
        SessionOptions=types.SimpleNamespace, InferenceSession=load,
        GraphOptimizationLevel=types.SimpleNamespace(ORT_ENABLE_BASIC=1)))
    with pytest.raises(Exception) as err:
        depth_ai._infer_local_onnx(Image.new("RGB", (4, 4)), tmp_path)
    assert mp.exists() is kept and ("damaged" in str(err.value)) is not kept


# ───────────────────────── the render worker ─────────────────────────


@pytest.mark.parametrize("size,sent,message", [(102_400, 5_000_000, "more than"), (None, 5_000_000, "no whole disc image"),
                                               (102_400, 102_400, None)])
def test_the_iso_from_the_worker_is_no_bigger_than_announced(web, tmp_path, monkeypatch, size, sent, message):
    done = {"t": "done", "rc": 0, **({"size": size} if size else {})}

    def handler(h):
        if h.path.endswith("/run"):
            return answer(h, json.dumps(done).encode() + b"\n")
        answer(h, b"i" * sent if h.path.endswith("/output") else b'{"job_id": "j1"}')

    monkeypatch.setattr(rw, "_plan", lambda *a: (["x"], [], "o.iso"))
    out = tmp_path / "o.iso"
    job = types.SimpleNamespace(cmd=["holostudio3d", "--out", str(out)])
    base = web(handler)

    def run():
        return rw._run_remote(job, base, "SECRET", {}, tmp_path, lambda s: None, lambda: False, [])

    if message:
        with pytest.raises(RuntimeError, match=message):
            run()
        assert not list(tmp_path.iterdir())
    else:
        assert run() == 0 and out.stat().st_size == size


def test_use_asks_first_for_a_worker_that_is_not_paired():
    jsharness.run(jsharness.block("const RW_BADGES", "};") + jsharness.func("renderRwFound") + r"""
const made = [];
document.createElement = () => { const e = el("new"); e.append = e.appendChild = () => {}; made.push(e); return e; };
$("#rw-found").replaceChildren = $("#rw-found").appendChild = () => {};
$("#btn-rw-test").click = () => calls.push("test");
let yes = false;
const confirmDialog = async () => { calls.push("ask"); return yes; };
const saveRenderWorkerSettings = async () => { calls.push("save"); return true; };
const loadRwSetup = () => {};
async function use(w) {
  made.length = calls.length = 0;
  renderRwFound({ subnet: "s", took_ms: 1, workers: [{ url: "http://w", name: "pc", ...w }] });
  await made.find((e) => e.textContent === "Use").handlers.click();
  return calls.join(" ");
}
check(await use({ paired: true }) === "save test", "paired: no question");
for (const w of [{ paired: false }, { paired: null }, { paired: null, legacy: true }]) {
  yes = false;
  $("#rw-url").value = "";
  check(await use(w) === "ask" && $("#rw-url").value === "", "refused: nothing saved");
  yes = true;
  check(await use(w) === "ask save test", "agreed");
}
""")
