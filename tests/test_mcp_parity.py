"""M4.5 package B: MCP parity (every UI route has a tool or an exclusion) and image results.

Run inside the app image (needs the app's deps + pytest + httpx):
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q tests/test_mcp_parity.py
"""

import asyncio
import base64
import io
import json
import os
import sys
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mcp_media  # noqa: E402
import mcp_server  # noqa: E402


def _png(w=64, h=48, mode="RGB", color=(200, 30, 30)):
    from PIL import Image

    buf = io.BytesIO()
    Image.new(mode, (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def _b64(b):
    return base64.b64encode(b).decode()


# ───────────────────────── fixtures / helpers ─────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        yield c


@pytest.fixture(scope="module")
def key(client):
    r = client.post("/api/assistants", json={"name": "parity", "where": "pytest", "type": "mcp"})
    assert r.status_code == 201, r.text
    return r.json()["secret"]


def rpc(client, key, method, params=None, id_=1):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=h)


def call(client, key, tool_name, /, **args):
    r = rpc(client, key, "tools/call", {"name": tool_name, "arguments": args})
    assert r.status_code == 200, r.text
    j = r.json()
    assert "result" in j, j
    return j["result"]


def ok(client, key, tool_name, /, **args):
    res = call(client, key, tool_name, **args)
    assert res["isError"] is False, res["content"][0]["text"]
    return res


def err(client, key, tool_name, /, **args):
    res = call(client, key, tool_name, **args)
    assert res["isError"] is True, res
    return res["content"][0]["text"]


# ───────────────────────── phase 1: infrastructure ─────────────────────────


def test_call_endpoint_sync_and_async():
    async def go():
        def sync_fn(a: int, b: int = 2):
            return a + b

        async def async_fn(a: int):
            return a * 2

        assert await mcp_server.call_endpoint(sync_fn, a=1) == 3
        assert await mcp_server.call_endpoint(async_fn, a=4) == 8
        with pytest.raises(TypeError):
            await mcp_server.call_endpoint(sync_fn)

    asyncio.run(go())


def test_call_endpoint_real_sync_endpoint(client):
    import server

    item_id = _first_sample_id(server)

    async def go():
        resp = await mcp_server.call_endpoint(server.get_library_thumb, item_id=item_id)
        return mcp_media.response_bytes(resp)

    src, mime = asyncio.run(go())
    assert mime == "image/png" and Path(src).is_file()


def _first_sample_id(server):
    res = asyncio.run(server.list_library(kind=None, q=None, tag=None))
    return res["items"][0]["id"]


def test_encode_image_scaling_and_formats():
    async def go():
        mime, data, w, h = await mcp_media.encode_image(_png(64, 48), 32)
        return mime, data, w, h

    mime, data, w, h = asyncio.run(go())
    assert mime == "image/png" and (w, h) == (32, 24)
    mime, data, w, h = asyncio.run(mcp_media.encode_image(_png(400, 200), 128))
    assert (w, h) == (128, 64)
    from PIL import Image

    assert Image.open(io.BytesIO(data)).size == (128, 64)


def test_encode_image_16bit_depth_map():
    from PIL import Image
    import numpy as np

    arr = np.tile(np.linspace(0, 65535, 100, dtype=np.uint16), (20, 1))
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, "PNG")
    mime, data, w, h = asyncio.run(mcp_media.encode_image(buf.getvalue(), 1024))
    im = Image.open(io.BytesIO(data))
    assert im.mode == "L" and im.size == (100, 20)
    assert im.getpixel((0, 0)) == 0 and im.getpixel((99, 0)) >= 254  # linear 16 -> 8 bit


def test_encode_image_large_png_falls_back_to_jpeg():
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(1)
    noise = rng.integers(0, 255, (1000, 1000, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(noise).save(buf, "PNG")
    mime, data, w, h = asyncio.run(mcp_media.encode_image(buf.getvalue(), 1000))
    assert mime == "image/jpeg" and len(data) <= mcp_media.MAX_IMAGE_BYTES


def test_encode_image_refuses_over_25mp():
    big = _png(5000, 5001, "L", 0)
    with pytest.raises(mcp_media.MediaError, match="megapixels; the limit is 25"):
        asyncio.run(mcp_media.encode_image(big, 256))


def test_encode_image_drafts_jpeg_before_decode(monkeypatch):
    from PIL import Image, JpegImagePlugin

    buf = io.BytesIO()
    Image.new("RGB", (4000, 3000), (10, 120, 200)).save(buf, "JPEG", quality=70)
    seen = []
    real = JpegImagePlugin.JpegImageFile.draft

    def spy(self, mode, size):
        r = real(self, mode, size)
        seen.append(self.size)
        return r

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "draft", spy)
    mime, data, w, h = asyncio.run(mcp_media.encode_image(buf.getvalue(), 256))
    assert seen and seen[0][0] <= 1000  # decoded at 1/4 scale or smaller, not 4000 px wide
    assert (w, h) == (256, 192)


def test_upload_base64_cap_and_roundtrip():
    async def go():
        up = await mcp_media.upload_from_args({"data_base64": _b64(b"hello"), "filename": "../x/a.json"}, 1024, (".json",))
        assert up.filename == "a.json" and await up.read() == b"hello"
        await up.close()
        with pytest.raises(mcp_media.MediaError, match="over"):
            await mcp_media.upload_from_args({"data_base64": "A" * 5000, "filename": "a.json"}, 1024, (".json",))
        with pytest.raises(mcp_media.MediaError, match="not allowed"):
            await mcp_media.upload_from_args({"data_base64": _b64(b"x"), "filename": "a.exe"}, 1024, (".json",))
        with pytest.raises(mcp_media.MediaError, match="either"):
            await mcp_media.upload_from_args({"data_base64": "QQ==", "filename": "a", "url": "http://x/"}, 10)
        assert await mcp_media.upload_from_args({}, 10, required=False) is None

    asyncio.run(go())


class _Redirect(BaseHTTPRequestHandler):
    hosts: list = []

    def do_GET(self):  # noqa: N802
        _Redirect.hosts.append(self.headers.get("Host"))
        if self.path == "/file":
            body = b"x" * 100
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", 'attachment; filename="dl.bin"')
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/big":
            self.send_response(200)
            self.send_header("Content-Length", "100000")
            self.end_headers()
        elif self.path in ("/drip", "/driphead"):  # a slow-drip server: one byte at a time, forever-ish
            try:
                if self.path == "/drip":
                    self.send_response(200)
                    self.send_header("Content-Length", "100000")
                    self.end_headers()
                else:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                for _ in range(40):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
        else:  # /redir: bounce to a host that resolves to a refused address
            self.send_response(302)
            self.send_header("Location", f"http://priv.test:{self.server.server_port}/file")
            self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture()
def local_http():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Redirect)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _Redirect.hosts = []
    yield srv.server_port
    srv.shutdown()


def _fake_dns(monkeypatch, table):
    """Resolve the names in `table` (name -> list of IPs, or a callable returning one); log every lookup."""
    real = socket.getaddrinfo
    calls = []

    def fake(host, port, *a, **kw):
        calls.append(host)
        if host in table:
            ips = table[host]() if callable(table[host]) else table[host]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0)) for ip in ips]
        return real(host, port, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return calls


def _allow_loopback_only(monkeypatch):
    monkeypatch.setattr(mcp_media, "_ip_allowed", lambda ip: str(ip) == "127.0.0.1")


def test_fetch_refuses_private_and_redirects(local_http, monkeypatch, tmp_path):
    port = local_http
    with pytest.raises(mcp_media.MediaError, match="public"):
        mcp_media.fetch_public_url(f"http://127.0.0.1:{port}/file", 1000, tmp_path)
    # Treat 127.0.0.1 as "public"; pub.test resolves to it, priv.test to a refused address.
    _allow_loopback_only(monkeypatch)
    _fake_dns(monkeypatch, {"pub.test": ["127.0.0.1"], "priv.test": ["127.0.0.2"]})
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")  # env proxies are ignored
    p, name = mcp_media.fetch_public_url(f"http://pub.test:{port}/file", 1000, tmp_path)
    assert name == "dl.bin" and p.stat().st_size == 100
    assert _Redirect.hosts[-1] == f"pub.test:{port}"  # connected to the IP, Host header keeps the name
    p.unlink()
    with pytest.raises(mcp_media.MediaError, match="redirect refused"):
        mcp_media.fetch_public_url(f"http://pub.test:{port}/redir", 1000, tmp_path)
    with pytest.raises(mcp_media.MediaError, match="limit"):
        mcp_media.fetch_public_url(f"http://pub.test:{port}/big", 1000, tmp_path)
    assert list(tmp_path.iterdir()) == []  # failed downloads leave nothing behind


def test_fetch_resists_dns_rebinding(local_http, monkeypatch, tmp_path):
    """The first lookup says public, every later one says loopback: the connection must refuse."""
    port = local_http
    answers = iter([["93.184.215.14"]])
    calls = _fake_dns(monkeypatch, {"rebind.test": lambda: next(answers, ["127.0.0.1"])})
    with pytest.raises(mcp_media.MediaError, match="public"):
        mcp_media.fetch_public_url(f"http://rebind.test:{port}/file", 1000, tmp_path)
    assert calls.count("rebind.test") >= 2 and _Redirect.hosts == []  # re-checked at connect; never reached
    # Mixed answers (one public, one private) are refused as a whole.
    _fake_dns(monkeypatch, {"mixed.test": ["93.184.215.14", "10.0.0.5"]})
    with pytest.raises(mcp_media.MediaError, match="public"):
        mcp_media.fetch_public_url(f"http://mixed.test:{port}/file", 1000, tmp_path)
    for ip in ("::ffff:127.0.0.1", "64:ff9b::a00:1", "2002:a00:1::1", "169.254.169.254", "fd00::1"):
        assert mcp_media._ip_allowed(mcp_media.ipaddress.ip_address(ip)) is False, ip
    assert mcp_media._ip_allowed(mcp_media.ipaddress.ip_address("93.184.215.14")) is True


@pytest.mark.parametrize("path", ["/drip", "/driphead"])
def test_fetch_total_deadline_beats_slow_drip(local_http, monkeypatch, tmp_path, path):
    _allow_loopback_only(monkeypatch)
    _fake_dns(monkeypatch, {"pub.test": ["127.0.0.1"]})
    monkeypatch.setattr(mcp_media, "TOTAL_TIMEOUT", 1)
    t0 = time.monotonic()
    with pytest.raises(mcp_media.MediaError, match="took longer"):
        mcp_media.fetch_public_url(f"http://pub.test:{local_http}{path}", 10**6, tmp_path)
    assert time.monotonic() - t0 < 3
    assert list(tmp_path.iterdir()) == []


def test_upload_from_url_unlinks_temp(local_http, monkeypatch, tmp_path):
    _allow_loopback_only(monkeypatch)
    mcp_media.configure(tmp_path)

    async def go():
        up = await mcp_media.upload_from_args({"url": f"http://127.0.0.1:{local_http}/file"}, 1000)
        assert list(tmp_path.iterdir()) == []  # unlinked while still readable
        assert up.filename == "dl.bin" and len(await up.read()) == 100
        await up.close()

    asyncio.run(go())


def test_rest_import_url_uses_the_hardened_fetch(client):
    r = client.post("/api/library/import-url", json={"url": "http://127.0.0.1:9/model.zip"})
    assert r.status_code == 400 and "public internet host" in r.json()["detail"]


def test_tool_result_blocks_and_logging(client, key):
    """ToolResult -> image blocks + structuredContent; destructive tools are logged as such."""
    srv = client.server
    ctx = srv.app.state.assistants
    mcp = ctx.mcp
    png = _png(8, 8)

    async def fn_img(args):
        return mcp_server.ToolResult({"ok": True}, [("image/png", png, {"name": "a.png", "width": 8, "height": 8, "url": "/x/a.png"})])

    async def fn_boom(args):
        return {"ok": True}

    mcp.tools["_t_img"] = mcp_server.Tool("_t_img", "t", "d", mcp_server._obj({}), fn_img, read_only=True)
    mcp.tools["_t_del"] = mcp_server.Tool("_t_del", "t", "d", mcp_server._obj({}), fn_boom, destructive=True)
    try:
        res = ok(client, key, "_t_img")
        assert [c["type"] for c in res["content"]] == ["text", "image"]
        assert base64.b64decode(res["content"][1]["data"]) == png and res["content"][1]["mimeType"] == "image/png"
        info = res["structuredContent"]["images"][0]
        assert info["name"] == "a.png" and info["width"] == 8 and info["bytes"] == len(png) and info["url"] == "/x/a.png"
        assert "data" not in json.dumps(res["structuredContent"])  # no image bytes in the text part
        ok(client, key, "_t_del")
        acts = client.get("/api/activity", params={"tool": "_t_del"}).json()["items"]
        assert acts and acts[0]["destructive"] is True
    finally:
        mcp.tools.pop("_t_img", None)
        mcp.tools.pop("_t_del", None)


def test_import_asset_and_unknown_old_name(client, key):
    assert "import_asset_url" not in {t["name"] for t in rpc(client, key, "tools/list").json()["result"]["tools"]}
    t = err(client, key, "import_asset", url="http://127.0.0.1:8765/api/settings")
    assert "public" in t
    t = err(client, key, "import_asset", data_base64="A" * 11184813, filename="a.png")
    assert "too long" in t
    t = err(client, key, "import_asset")
    assert "provide url" in t


# ───────────────────────── phase 2: tools ─────────────────────────

import inspect  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import time  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import mcp_tools  # noqa: E402

EXPECTED_TOOLS = {
    "list_library", "get_asset", "import_asset", "estimate_depth", "list_presets", "generate_hologram", "generate_tilt",
    "generate_art2d", "generate_zoetrope", "job_status", "list_isos", "drive_info", "burn_iso", "log_batch_outcome",
    "lookup", "view", "edit_asset", "create_compound_asset", "set_depth_map", "ai_generate", "project", "shader",
    "preset", "output", "mixtape", "batch", "calibrate", "update_settings", "drive_tray", "cancel_job", "delete",
}  # plus burn_request_status once package A is merged
READ_ONLY = {"list_library", "get_asset", "list_presets", "list_isos", "job_status", "drive_info", "lookup", "view", "burn_request_status"}
DESTRUCTIVE = {"burn_iso", "cancel_job", "delete"}
OPEN_WORLD = {"import_asset", "set_depth_map", "project", "ai_generate", "preset", "mixtape"}


def _norm(path):
    return re.sub(r"\{[^}]+\}", "{}", path)


def _all_routes(app):
    for r in app.routes:
        if type(r).__name__ == "_IncludedRouter":
            for sub in r.original_router.routes:
                yield from _one(sub, r.include_context.prefix)
        else:
            yield from _one(r, "")


def _one(r, prefix):
    path = getattr(r, "path", None)
    methods = getattr(r, "methods", None)
    if path and methods:
        for m in sorted(methods):
            if m != "HEAD":
                yield m, prefix + path


def test_parity_every_route_is_mapped(client):
    parity = {_norm_key(k): v for k, v in mcp_tools.PARITY.items()}
    tool_names = EXPECTED_TOOLS | {"burn_request_status"}
    missing = []
    for method, path in _all_routes(client.server.app):
        key = f"{method} {_norm(path)}"
        if key not in parity:
            missing.append(key)
    assert not missing, f"routes without a PARITY entry: {missing}"
    for key, val in mcp_tools.PARITY.items():
        assert val in tool_names or val.startswith(("excluded:", "n/a:")), f"{key} -> {val}"


def _norm_key(k):
    m, p = k.split(" ", 1)
    return f"{m} {_norm(p)}"


def test_tools_list_names_annotations_and_size(client, key):
    r = rpc(client, key, "tools/list")
    tools = r.json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert len(tools) >= 31
    assert names - {"burn_request_status"} == EXPECTED_TOOLS
    assert len(r.content) <= 48 * 1024, len(r.content)
    for t in tools:
        a = t["annotations"]
        assert a["readOnlyHint"] is (t["name"] in READ_ONLY), t["name"]
        assert a["destructiveHint"] is (t["name"] in DESTRUCTIVE), t["name"]
        assert a["openWorldHint"] is (t["name"] in OPEN_WORLD), t["name"]
        assert t["inputSchema"]["type"] == "object" and t["inputSchema"]["additionalProperties"] is False


def test_delete_types_map_to_real_endpoints(client):
    srv = client.server
    schema_types = set(mcp_tools.DELETE_MAP)
    tool = client.server.app.state.assistants.mcp.tools["delete"]
    assert set(tool.schema["properties"]["type"]["enum"]) == schema_types
    for typ, (fn_name, mapping) in mcp_tools.DELETE_MAP.items():
        fn = getattr(srv, fn_name)
        params = inspect.signature(fn).parameters
        for param, src in mapping:
            assert param in params, (typ, param)
            assert src in tool.schema["properties"], (typ, src)


def _import_png(client, key, w=64, h=48, name="t"):
    res = ok(client, key, "import_asset", data_base64=_b64(_png(w, h)), filename=f"{name}.png", name=name)
    return res["structuredContent"]["item"]["id"]


def test_image_view_roundtrip_and_limits(client, key):
    from PIL import Image

    iid = _import_png(client, key, name="viewme")
    res = ok(client, key, "view", target="asset_image", id=iid, max_px=32)
    blocks = [c for c in res["content"] if c["type"] == "image"]
    assert len(blocks) == 1
    im = Image.open(io.BytesIO(base64.b64decode(blocks[0]["data"])))
    assert im.format == "PNG" and max(im.size) <= 32
    info = res["structuredContent"]["images"][0]
    assert info["width"] <= 32 and info["mime"] == "image/png" and info["bytes"] > 0 and info["url"].endswith("/asset")
    # thumbnails work too (sync endpoint path)
    assert any(c["type"] == "image" for c in ok(client, key, "view", target="asset_thumb", id=iid)["content"])
    # a 16-bit depth map is converted to 8 bit; a huge source is refused
    import numpy as np

    files = Path(client.server.LIBRARY_DIR) / iid / "files"
    buf = io.BytesIO()
    Image.fromarray(np.tile(np.linspace(0, 65535, 50, dtype=np.uint16), (10, 1))).save(buf, "PNG")
    (files / "d16.png").write_bytes(buf.getvalue())
    res = ok(client, key, "view", target="asset_file", id=iid, file="d16.png")
    out = Image.open(io.BytesIO(base64.b64decode([c for c in res["content"] if c["type"] == "image"][0]["data"])))
    assert out.mode == "L"
    (files / "big.png").write_bytes(_png(7000, 6000, "L", 0))
    assert "megapixels" in err(client, key, "view", target="asset_file", id=iid, file="big.png")
    assert "needs: file" in err(client, key, "view", target="asset_file", id=iid)
    assert "not found" in err(client, key, "view", target="asset_image", id="nope").lower()


def test_upload_limits_via_tool(client, key):
    t = err(client, key, "import_asset", data_base64="A" * 11184812, filename="a.png")
    assert "over" in t and "8 MiB" in t
    assert "public" in err(client, key, "import_asset", url="http://127.0.0.1:8765/api/settings")
    assert "either" in err(client, key, "import_asset", url="https://example.com/a.png", data_base64="QQ==", filename="a.png")
    assert "not allowed" in err(client, key, "set_depth_map", id="x", data_base64="QQ==", filename="a.exe")


def test_edit_asset_roundtrip_and_errors(client, key):
    iid = _import_png(client, key, name="editme")
    cb = {"x_min": 0.1, "x_max": 0.9, "y_min": 0.0, "y_max": 1.0, "z_min": 0.0, "z_max": 1.0}
    res = ok(client, key, "edit_asset", id=iid, crop_box=cb, front_pitch=12.5, name="edited", tags=["a", "b"])
    assert res["structuredContent"]["ok"] is True
    got = ok(client, key, "get_asset", id=iid)["structuredContent"]["item"]
    assert got["front_pitch"] == 12.5 and got["crop_box"]["x_min"] == pytest.approx(0.1) and got["name"] == "edited"
    assert "unknown keys" in err(client, key, "edit_asset", id=iid, crop_box={"bogus": 1})
    assert "0 to 1" in err(client, key, "edit_asset", id=iid, crop_box={"x_min": 2})
    assert "3D models" in err(client, key, "edit_asset", id=iid, level_floor=True)
    assert "needs a name" in err(client, key, "edit_asset", id=iid, save_profile={"target_tab": "tilt"})
    res = ok(client, key, "edit_asset", id=iid, save_profile={"name": "p1", "target_tab": "tilt", "params": {"width": 100}})
    prof = res["structuredContent"]["profile"]
    assert prof["name"] == "p1"
    ok(client, key, "delete", type="asset_profile", id=iid, profile_id=prof["id"], confirm=True)
    assert not ok(client, key, "get_asset", id=iid)["structuredContent"]["item"]["profiles"]
    # preview returns a thumbnail image block
    res = ok(client, key, "edit_asset", id=iid, preview=True, front_roll=1)
    assert any(c["type"] == "image" for c in res["content"])


def test_depth_map_and_compound_assets(client, key):
    a = _import_png(client, key, name="ca")
    b = _import_png(client, key, name="cb")
    res = ok(client, key, "set_depth_map", id=a, source_library_item_id=b)
    assert res["structuredContent"]["item"]["has_depth"] is True
    res = ok(client, key, "set_depth_map", id=b, data_base64=_b64(_png(16, 16, "L", 100)), filename="d.png")
    assert res["structuredContent"]["item"]["has_depth"] is True
    assert any(c["type"] == "image" for c in ok(client, key, "view", target="depth_map", id=a)["content"])
    res = ok(client, key, "create_compound_asset", kind="stereo", stereo_layout="lr", source_item_ids=[a, b], name="pair")
    assert res["structuredContent"]["item"]["kind"] == "stereo"
    ok(client, key, "delete", type="asset_depth", id=a, confirm=True)
    assert ok(client, key, "get_asset", id=a)["structuredContent"]["item"]["has_depth"] is False


def test_delete_requires_confirm_and_is_logged_destructive(client, key):
    iid = _import_png(client, key, name="deleteme")
    assert "confirm" in err(client, key, "delete", type="asset", id=iid, confirm=False)
    assert "missing required argument 'confirm'" in err(client, key, "delete", type="asset", id=iid)
    assert "needs: id" in err(client, key, "delete", type="asset", confirm=True)
    ok(client, key, "get_asset", id=iid)  # still there
    acts = client.get("/api/activity", params={"tool": "delete", "limit": 50}).json()["items"]
    assert acts and all(a["destructive"] is False for a in acts if a["result"] == "error")
    ok(client, key, "delete", type="asset", id=iid, confirm=True)
    acts = client.get("/api/activity", params={"tool": "delete", "limit": 50}).json()["items"]
    assert acts[0]["result"] == "ok" and acts[0]["destructive"] is True
    assert "not found" in err(client, key, "get_asset", id=iid).lower()


def test_settings_allow_list(client, key):
    r = client.post("/api/settings", data={"hf_api_token": "hf_SUPERSECRET", "ai_image_api_key": "sk-SECRETKEY", "ai_enabled": "true"})
    assert r.status_code == 200
    res = ok(client, key, "lookup", what="settings")
    text = json.dumps(res["structuredContent"])
    assert "SUPERSECRET" not in text and "SECRETKEY" not in text
    from assistants import _SECRET_NAME_RE

    for k in res["structuredContent"]:
        assert not _SECRET_NAME_RE.search(k) and not k.startswith(("ai_", "render_worker")), k
    assert "unknown argument 'hf_api_token'" in err(client, key, "update_settings", hf_api_token="x")
    assert "unknown argument 'ai_enabled'" in err(client, key, "update_settings", ai_enabled=True)
    assert "at least one" in err(client, key, "update_settings")
    # burn_dummy (the owner's simulate-by-default switch) is readable but not writable.
    assert "burn_dummy" in res["structuredContent"]
    assert "unknown argument 'burn_dummy'" in err(client, key, "update_settings", burn_dummy=False)
    old = res["structuredContent"]["burn_speed"]
    res = ok(client, key, "update_settings", burn_speed=old % 16 + 1, ui_theme="dark")
    assert res["structuredContent"]["settings"]["burn_speed"] == old % 16 + 1
    assert ok(client, key, "lookup", what="settings")["structuredContent"]["ui_theme"] == "dark"
    ok(client, key, "update_settings", burn_speed=old)
    st = ok(client, key, "lookup", what="status")["structuredContent"]
    assert set(st) == {"version", "depth", "ai", "render_worker", "jobs"}
    assert "SECRET" not in json.dumps(st) and set(st["render_worker"]) == {"enabled", "host"}


def _fake_job(i="job-x", kind="generate-art2d", status="queued"):
    return {"id": i, "kind": kind, "title": "t", "status": status, "returncode": None, "meta": {"output_dir": "o"}}


def _spy(monkeypatch, srv, name, result=None):
    orig = getattr(srv, name)
    seen = {}

    async def wrapper(**kw):
        seen.update(kw)
        return result if result is not None else _fake_job()

    wrapper.__signature__ = inspect.signature(orig)
    monkeypatch.setattr(srv, name, wrapper)
    return seen


def test_regenerate_keeps_the_size_of_an_old_hologram_project(client, key, monkeypatch):
    """Saved without a width: 50 mm, the default back then (the UI does the same). Unknown old keys don't matter."""
    seen = _spy(monkeypatch, client.server, "generate_hologram")
    for params, width in (({"lock_aspect": True}, 50.0), ({"width": "26"}, 26.0)):
        res = ok(client, key, "project", action="save", name="Old Holo", kind="hologram", mode="test-patches", preset="dvd-5-120mm", params=params)
        ok(client, key, "project", action="regenerate", id=res["structuredContent"]["project"]["id"])
        assert seen["width"] == width and "lock_aspect" not in seen


def test_project_save_lookup_regenerate(client, key, monkeypatch):
    srv = client.server
    iid = _import_png(client, key, name="projimg")
    res = ok(client, key, "project", action="save", name="Test Proj", kind="art2d", library_item_id=iid, preset="dvd-5-120mm",
             params={"bdr_band_mode": "lab", "mixtape_enabled": "true", "bogus_key": 1, "image_file": "x"})
    pid = res["structuredContent"]["project"]["id"]
    got = ok(client, key, "lookup", what="project", id=pid)["structuredContent"]
    assert got["name"] == "Test Proj" and got["library_item_id"] == iid
    assert pid in json.dumps(ok(client, key, "lookup", what="projects")["structuredContent"])
    ok(client, key, "project", action="update", id=pid, name="Renamed")
    seen = _spy(monkeypatch, srv, "generate_art2d")
    res = ok(client, key, "project", action="regenerate", id=pid, overrides={"name": "again", "bdr_carrier": "22"})
    assert res["structuredContent"]["job_id"] == "job-x"
    assert seen["name"] == "again" and seen["bdr_carrier"] == "22" and seen["library_item_id"] == iid
    assert seen["bdr_band_mode"] == "lab" and seen["mixtape_enabled"] is True  # coerced to the Form annotation
    forms = {n for n, p in inspect.signature(srv.generate_art2d).parameters.items() if type(p.default).__name__ == "Form"}
    assert {k for k, v in seen.items() if v is not None} <= forms and "bogus_key" not in seen and seen["image_file"] is None
    # the queue guard applies
    busy = {f"j{i}": SimpleNamespace(kind="generate-2d", status="running", meta={}) for i in range(4)}
    monkeypatch.setattr(srv, "JOBS", busy)
    monkeypatch.setattr(srv, "check_generation_limits", srv.check_generation_limits.real)  # the tests run with it off
    assert "queue is full" in err(client, key, "project", action="regenerate", id=pid)
    assert "queue is full" in err(client, key, "calibrate", action="diffraction_test")
    monkeypatch.undo()
    # export and save_from_output
    res = ok(client, key, "project", action="export", id=pid)["structuredContent"]
    assert res["download_url"].endswith(f"/api/projects/{pid}/export") and res["filename"] == "Renamed.holoburn"
    assert "needs: id or output_id" in err(client, key, "project", action="export")
    ok(client, key, "delete", type="project", id=pid, confirm=True)
    assert pid not in json.dumps(ok(client, key, "lookup", what="projects")["structuredContent"])


def test_project_from_output_and_bundle_roundtrip(client, key):
    srv = client.server
    out = Path(srv.OUTPUTS_DIR) / "20260101-000000_pytest-out"
    out.mkdir(parents=True)
    try:
        (out / "meta.json").write_text(json.dumps({"name": "pytest-out", "kind": "art2d", "preset": "dvd-5-120mm"}))
        (out / "preview.png").write_bytes(_png(30, 20))
        (out / "other.png").write_bytes(_png(30, 20))
        (out / "x.iso").write_bytes(b"")
        (out / "project.json").write_text(json.dumps({"name": "pytest-out", "kind": "art2d", "mode": "art2d", "preset": "dvd-5-120mm",
                                                       "library_item_id": None, "params": {"bdr_band_mode": "compact"}}))
        isos = ok(client, key, "list_isos", all=True, limit=200)["structuredContent"]["items"]
        row = next(i for i in isos if i["id"] == out.name)
        assert row["previews"] == ["other.png", "preview.png"] and row["preset"] == "dvd-5-120mm"
        assert any(i["id"] == out.name for i in ok(client, key, "list_isos", limit=200)["structuredContent"]["items"])
        # output previews
        res = ok(client, key, "view", target="output_preview", id=out.name, max_images=4)
        assert len([c for c in res["content"] if c["type"] == "image"]) == 2
        assert res["structuredContent"]["available"] == ["other.png", "preview.png"]
        assert len([c for c in ok(client, key, "view", target="output_preview", id=out.name)["content"] if c["type"] == "image"]) == 1
        assert "PNG" in err(client, key, "view", target="output_preview", id=out.name, file="meta.json")
        assert ok(client, key, "lookup", what="output", id=out.name)["structuredContent"]["has_project"] is True
        assert ok(client, key, "lookup", what="output_project", id=out.name)["structuredContent"]["kind"] == "art2d"
        assert ok(client, key, "lookup", what="output_mixtape", id=out.name)["structuredContent"] == {"has_mixtape": False}
        # rename, save as project, export, bundle import
        ok(client, key, "output", action="rename", id=out.name, name="Renamed out")
        p = ok(client, key, "project", action="save_from_output", output_id=out.name, name="From output")["structuredContent"]["project"]
        assert p["name"] == "From output" and p["kind"] == "art2d"
        exp = ok(client, key, "project", action="export", output_id=out.name)["structuredContent"]
        assert exp["download_url"].endswith(f"/api/outputs/{out.name}/export-project")
        bundle = client.get(f"/api/projects/{p['id']}/export")
        assert bundle.status_code == 200
        imp = ok(client, key, "project", action="import", data_base64=_b64(bundle.content), filename="x.holoburn")
        assert imp["structuredContent"]["project"]["name"]
        for pid in {p["id"], imp["structuredContent"]["project"]["id"]}:
            ok(client, key, "delete", type="project", id=pid, confirm=True)
        ok(client, key, "delete", type="output", id=out.name, confirm=True)
        assert not out.exists()
    finally:
        shutil.rmtree(out, ignore_errors=True)


def test_shader_batch_mixtape_preset_misc(client, key):
    res = ok(client, key, "shader", action="save", label="Pytest shader", description="d", params={})
    sid = res["structuredContent"]["shader"]["id"]
    assert ok(client, key, "lookup", what="shader", id=sid)["structuredContent"]["label"] == "Pytest shader"
    assert any(s["id"] == sid for s in ok(client, key, "lookup", what="shaders")["structuredContent"]["shaders"])
    assert "needs: label" in err(client, key, "shader", action="save")
    assert "not valid JSON" in err(client, key, "shader", action="import", import_json="{")
    ok(client, key, "delete", type="shader", id=sid, confirm=True)
    assert "not found" in err(client, key, "lookup", what="shader", id=sid).lower()
    # batch
    ok(client, key, "batch", action="create", name="Pytest batch", total=10, code="PYT-1")
    b = ok(client, key, "batch", action="count", counter="add_good", label="one")["structuredContent"]["batch"]
    assert b["id"] == "PYT-1" and b["burned_good"] == 1 and b["history"][-1]["label"] == "one"
    assert ok(client, key, "batch", action="update", notes="n")["structuredContent"]["batch"]["notes"] == "n"
    assert "needs: counter" in err(client, key, "batch", action="count")
    ok(client, key, "batch", action="create", name="Second", total=10, code="PYT-2")
    second = ok(client, key, "batch", action="update", archived=True)["structuredContent"]["batch"]
    assert second["id"] == "PYT-2" and second["archived"] is True  # not the one that is active now
    assert ok(client, key, "batch", action="select", batch_id="PYT-1")["structuredContent"]["batch"]["id"] == "PYT-1"
    assert any(x["id"] == "PYT-1" for x in ok(client, key, "lookup", what="batches")["structuredContent"]["batches"])
    entry = b["history"][-1]["id"]
    ok(client, key, "delete", type="batch_entry", id=entry, confirm=True)
    ok(client, key, "delete", type="batch_reset", confirm=True)
    assert ok(client, key, "lookup", what="batch")["structuredContent"]["burned_good"] == 0
    # mixtape
    res = ok(client, key, "mixtape", action="config", enabled=True, volume_label="PYTEST")["structuredContent"]
    assert ok(client, key, "lookup", what="mixtape")["structuredContent"]["enabled"] is True and res
    ok(client, key, "mixtape", action="add_file", data_base64=_b64(b"hello"), filename="a.txt", folder="Docs")
    st = ok(client, key, "lookup", what="mixtape")["structuredContent"]
    fid = st["files"][0]["id"]
    ok(client, key, "mixtape", action="update_file", file_id=fid, name="b.txt")
    ok(client, key, "delete", type="mixtape_file", id=fid, confirm=True)
    ok(client, key, "delete", type="mixtape_staging", confirm=True)
    assert ok(client, key, "lookup", what="mixtape")["structuredContent"]["enabled"] is False
    # presets / lookups / jobs
    ok(client, key, "preset", action="set_lr_pair", preset_id="dvd-5-120mm", pair="B9,92")
    assert client.server._load_settings()["lr_pairs"]["dvd-5-120mm"] == "B9,92"
    ok(client, key, "preset", action="set_lr_pair", preset_id="dvd-5-120mm", pair="")
    assert "needs: preset_id" in err(client, key, "preset", action="set_lr_pair")
    assert ok(client, key, "lookup", what="bluray_carriers")["isError"] is False
    assert "jobs" in ok(client, key, "job_status")["structuredContent"]
    assert ok(client, key, "lookup", what="calibration")["structuredContent"]["random_iso_exists"] in (True, False)
    assert "needs: id" in err(client, key, "lookup", what="project")


def test_calibrate_and_generate_passthrough(client, key, monkeypatch):
    srv = client.server
    started = []

    def fake_start_job(kind, title, cmd, cwd, **kw):
        started.append((kind, cmd))
        return SimpleNamespace(to_dict=lambda: _fake_job("cal-1", kind, "queued"))

    monkeypatch.setattr(srv, "start_job", fake_start_job)
    assert ok(client, key, "calibrate", action="make_random_iso")["structuredContent"]["job_id"] == "cal-1"
    assert "need a disc drive" in err(client, key, "calibrate", action="timing")
    monkeypatch.setattr(srv, "DISC_DEVICE", "/dev/null")
    assert ok(client, key, "calibrate", action="timing", speed="4")["structuredContent"]["job_id"] == "cal-1"
    assert started[-1][1][-2:] == ["--speed", "4x"]
    ok(client, key, "calibrate", action="export_preset", preset_name="pytest-cal")
    before = set(p.name for p in Path(srv.OUTPUTS_DIR).iterdir())
    ok(client, key, "calibrate", action="diffraction_test", name="pytest-diff")
    assert started[-1][1][1] == "diffraction-test"
    ok(client, key, "calibrate", action="diffraction_test", name="pytest-track", pattern="track-alignment")
    assert started[-1][1][1] == "track-alignment-test"
    assert "DVD-R only" in err(client, key, "calibrate", action="diffraction_test", pattern="track-alignment", preset="bdr-25-htl")
    ok(client, key, "calibrate", action="diffraction_test", name="pytest-direction", pattern="direction-test")
    assert started[-1][1][1] == "direction-test"
    # A calibrated batch: no preset means the measured one, and a key may not quietly use another.
    monkeypatch.setattr(srv, "calibrated_preset", lambda: "verbatim-dvd-r-azo-43533")
    ok(client, key, "calibrate", action="diffraction_test", name="pytest-measured", pattern="direction-test")
    assert started[-1][1][-1].startswith("file:hb-idtail-")  # the measured preset, with the disc ID strip left free
    n = len(started)
    assert "off_calibration" in err(client, key, "calibrate", action="diffraction_test", pattern="direction-test",
                                    preset="dvd-5-120mm")
    assert len(started) == n
    ok(client, key, "calibrate", action="diffraction_test", name="pytest-offcal", pattern="direction-test",
       preset="dvd-5-120mm", off_calibration=True)
    assert started[-1][1][-1].startswith("file:hb-idtail-")  # the named preset, with the strip left free
    for p in set(p.name for p in Path(srv.OUTPUTS_DIR).iterdir()) - before:
        shutil.rmtree(Path(srv.OUTPUTS_DIR) / p, ignore_errors=True)
    monkeypatch.undo()
    # generate_hologram: library_item_id rules and mode inference
    assert "library_item_id is required" in err(client, key, "generate_hologram")
    seen = _spy(monkeypatch, srv, "generate_hologram")
    ok(client, key, "generate_hologram", left_library_item_id="l", right_library_item_id="r", swap=True, patterns="classic", bdr_band_mode="lab")
    assert seen["mode"] == "two" and seen["swap"] is True and seen["patterns"] == "classic" and seen["bdr_band_mode"] == "lab"
    seen.clear()
    ok(client, key, "generate_hologram", library_item_id="img", depth_map_library_item_id="dep")
    assert seen["mode"] == "depth" and seen["depth_map_library_item_id"] == "dep"
    seen.clear()
    ok(client, key, "generate_hologram", mode="test-patches")
    assert seen["mode"] == "test-patches"
    seen.clear()
    ok(client, key, "generate_hologram", library_item_id="m")
    assert "mode" not in seen or seen["mode"] == "model"
    seen.clear()
    ok(client, key, "generate_hologram", library_item_id="m", parallax_axis="vertical")
    assert seen["parallax_axis"] == "vertical"
    err(client, key, "generate_hologram", library_item_id="m", parallax_axis="diagonal")
    seen_t = _spy(monkeypatch, srv, "generate_tilt")
    ok(client, key, "generate_tilt", library_item_ids=["a", "b"], gratings="x", bdr_dark_carrier="bb", parallax_axis="vertical")
    assert seen_t["parallax_axis"] == "vertical"
    assert seen_t["library_item_id_2"] == "b" and seen_t["gratings"] == "x" and seen_t["bdr_dark_carrier"] == "bb"
    seen_z = _spy(monkeypatch, srv, "generate_zoetrope")
    ok(client, key, "generate_zoetrope", library_item_id="v", bdr_carrier="22")
    assert seen_z["bdr_carrier"] == "22"


def test_view_zoetrope_preview_and_project_thumb_errors(client, key):
    assert "not found" in err(client, key, "view", target="project_thumb", id="nope").lower()
    assert "not found" in err(client, key, "view", target="output_preview", id="nope").lower()


def test_cancel_job_and_tray(client, key):
    assert "not found" in err(client, key, "cancel_job", job_id="nope").lower()
    acts = client.get("/api/activity", params={"tool": "cancel_job"}).json()["items"]
    assert acts[0]["destructive"] is True
    assert "needs: name" in err(client, key, "output", action="rename", id="x")


# ── Audit 2026-12-23, package G ──


def test_regenerate_and_update_take_what_the_caller_changes(client, key, monkeypatch):
    seen = _spy(monkeypatch, client.server, "generate_hologram")
    res = ok(client, key, "project", action="save", name="Deep", kind="hologram", mode="depth", preset="dvd-5-120mm",
             params={"views": "3", "views_depth": "3", "zoom": "1.2"})
    pid = res["structuredContent"]["project"]["id"]
    ok(client, key, "project", action="update", id=pid, params={"views": 5, "shader_mode": "standard"})
    got = ok(client, key, "lookup", what="project", id=pid)["structuredContent"]
    assert got["params"]["zoom"] == "1.2" and got["params"]["views_depth"] == 5 and got["shader_id"] == "standard"
    ok(client, key, "project", action="regenerate", id=pid, name="Deeper", preset="bd-25-120mm", params={"zoom": 1.5})
    assert seen["name"] == "Deeper" and seen["preset"] == "bd-25-120mm" and seen["zoom"] == 1.5 and seen["views"] == 5
    for bad in ({"overrides": {"vews": 7}}, {"kind": "tilt"}, {"shader_params": {}}):
        assert err(client, key, "project", action="regenerate", id=pid, **bad)


def test_answers_say_what_was_not_taken(client, key):
    assert err(client, key, "preset", action="assign", preset_id="x")
    assert err(client, key, "preset", action="assign", preset_id="x", assign_action="duplicate")
    iid = _import_png(client, key, name="ignored-fields")
    res = ok(client, key, "edit_asset", id=iid, name="renamed", shader_mode="no_such_shader", cross_eyed=True)
    assert sorted(res["structuredContent"]["ignored"]) == ["cross_eyed", "shader_mode"]
    assert res["structuredContent"]["item"]["name"] == "renamed"
    assert "default_coverage" in str(err(client, key, "update_settings", default_coverage="huge", default_views=4))
    assert ok(client, key, "update_settings", default_views=3, default_turn=12)["structuredContent"]["settings"]["default_turn"] == 12


def test_an_assistant_can_turn_the_playlist_off(client, key):
    before = client.get("/api/mixtape/staging").json()["include_playlist"]
    try:
        ok(client, key, "mixtape", action="config", include_playlist=False)
        assert client.get("/api/mixtape/staging").json()["include_playlist"] is False
    finally:
        client.post("/api/mixtape/staging/config", data={"include_playlist": str(before).lower()})
