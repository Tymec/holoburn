"""M4.5 package B: MCP parity (every UI route has a tool or an exclusion) and image results.

Run inside the app image (needs the app's deps + pytest + httpx):
    HOLODISC_DATA_DIR=/tmp/hd-test python -m pytest -q tests/test_mcp_parity.py
"""

import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.setdefault("HOLODISC_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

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


def call(client, key, name, **args):
    r = rpc(client, key, "tools/call", {"name": name, "arguments": args})
    assert r.status_code == 200, r.text
    j = r.json()
    assert "result" in j, j
    return j["result"]


def ok(client, key, name, **args):
    res = call(client, key, name, **args)
    assert res["isError"] is False, res["content"][0]["text"]
    return res


def err(client, key, name, **args):
    res = call(client, key, name, **args)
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


def test_encode_image_refuses_over_40mp():
    big = _png(7000, 6000, "L", 0)
    with pytest.raises(mcp_media.MediaError, match="megapixels"):
        asyncio.run(mcp_media.encode_image(big, 256))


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
    def do_GET(self):  # noqa: N802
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
        else:  # /redir: bounce to a different (non-allowed) host name
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/file")
            self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture()
def local_http():
    srv = HTTPServer(("127.0.0.1", 0), _Redirect)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_port
    srv.shutdown()


def test_fetch_refuses_private_and_redirects(local_http, monkeypatch, tmp_path):
    port = local_http
    with pytest.raises(mcp_media.MediaError, match="public"):
        mcp_media.fetch_public_url(f"http://127.0.0.1:{port}/file", 1000, tmp_path)
    # Allow only the literal first host; the redirect to "localhost" must then be refused.
    monkeypatch.setattr(mcp_media, "_host_is_public", lambda h: h == "127.0.0.1")
    p, name = mcp_media.fetch_public_url(f"http://127.0.0.1:{port}/file", 1000, tmp_path)
    assert name == "dl.bin" and p.stat().st_size == 100
    p.unlink()
    with pytest.raises(mcp_media.MediaError, match="redirect refused"):
        mcp_media.fetch_public_url(f"http://127.0.0.1:{port}/redir", 1000, tmp_path)
    with pytest.raises(mcp_media.MediaError, match="limit"):
        mcp_media.fetch_public_url(f"http://127.0.0.1:{port}/big", 1000, tmp_path)
    assert list(tmp_path.iterdir()) == []  # failed downloads leave nothing behind


def test_upload_from_url_unlinks_temp(local_http, monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_media, "_host_is_public", lambda h: True)
    mcp_media.configure(tmp_path)

    async def go():
        up = await mcp_media.upload_from_args({"url": f"http://127.0.0.1:{local_http}/file"}, 1000)
        assert list(tmp_path.iterdir()) == []  # unlinked while still readable
        assert up.filename == "dl.bin" and len(await up.read()) == 100
        await up.close()

    asyncio.run(go())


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
