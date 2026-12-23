"""M4.6 package B: MCP resources and prompts (docs/specs/assistants.md section 11.3)."""

import base64
import io
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        yield c


@pytest.fixture(scope="module")
def key(client):
    r = client.post("/api/assistants", json={"name": "res", "where": "pytest", "type": "mcp"})
    assert r.status_code == 201, r.text
    return r.json()["secret"]


def rpc(client, key, method, params=None):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    r = client.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def result(client, key, method, params=None):
    j = rpc(client, key, method, params)
    assert "result" in j, j
    return j["result"]


def code(client, key, method, params=None):
    j = rpc(client, key, method, params)
    assert "error" in j, j
    return j["error"]["code"]


def read(client, key, uri):
    return result(client, key, "resources/read", {"uri": uri})["contents"][0]


def tool(client, key, name, **args):
    return result(client, key, "tools/call", {"name": name, "arguments": args})


@pytest.fixture(scope="module")
def sample_id(client):
    import asyncio

    items = asyncio.run(client.server.list_library(kind=None, q=None, tag=None))["items"]
    return items[0]["id"]


@pytest.fixture()
def output(client):
    d = Path(client.server.OUTPUTS_DIR) / "20260103-000000_pytest-res"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"name": "res", "kind": "hologram", "preset": "dvd-5-120mm", "media_type": "dvd"}))
    Image.new("RGB", (64, 64), (90, 90, 90)).save(d / "res-map.png")
    (d / "res.iso").write_bytes(b"")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_initialize_capabilities(client, key):
    caps = result(client, key, "initialize", {"protocolVersion": "2025-06-18"})["capabilities"]
    assert caps["tools"] == {"listChanged": False}
    assert caps["resources"] == {"subscribe": False, "listChanged": False}
    assert caps["prompts"] == {"listChanged": False}


def test_resources_list_paginates_and_every_uri_matches(client, key, monkeypatch):
    srv = client.server
    real = srv.list_library

    async def many(kind=None, q=None, tag=None):
        return {"items": [{"id": f"fake{i:03d}", "name": f"Fake {i}", "kind": "image", "created_at": f"2026-01-{i % 28 + 1:02d}"} for i in range(150)]}

    monkeypatch.setattr(srv, "list_library", many)
    page1 = result(client, key, "resources/list")
    assert len(page1["resources"]) == 100 and page1["nextCursor"]
    seen = list(page1["resources"])
    cur = page1.get("nextCursor")
    while cur:
        p = result(client, key, "resources/list", {"cursor": cur})
        seen += p["resources"]
        cur = p.get("nextCursor")
    assert sum(1 for r in seen if r["uri"].startswith("holoburn://library/fake")) == 300
    templates = result(client, key, "resources/templates/list")["resourceTemplates"]
    regs = [re.compile("^" + re.escape(t["uriTemplate"]).replace(r"\{id\}", r"[^/]+").replace(r"\{file\}", r"[^/]+").replace(r"\{job_id\}", r"[^/]+") + "$")
            for t in templates]
    statics = {"holoburn://status", "holoburn://settings", "holoburn://presets", "holoburn://batch"}
    for r in seen:
        assert r["uri"] in statics or any(g.match(r["uri"]) for g in regs), r["uri"]
        assert r["mimeType"] and r["name"]
    assert code(client, key, "resources/list", {"cursor": "!!!"}) == -32602
    assert code(client, key, "resources/list", {"cursor": base64.b64encode(b"x:1").decode()}) == -32602
    monkeypatch.setattr(srv, "list_library", real)


def test_read_json_and_images(client, key, sample_id):
    item = tool(client, key, "get_asset", id=sample_id)["structuredContent"]["item"]
    c = read(client, key, f"holoburn://library/{sample_id}")
    assert c["mimeType"] == "application/json" and json.loads(c["text"])["item"] == item
    b = read(client, key, f"holoburn://library/{sample_id}/thumb.png")
    assert b["mimeType"] in ("image/png", "image/jpeg")
    im = Image.open(io.BytesIO(base64.b64decode(b["blob"])))
    assert max(im.size) <= 1024
    assert json.loads(read(client, key, "holoburn://status")["text"])["version"] is not None
    assert json.loads(read(client, key, "holoburn://presets")["text"])
    assert "batch" in read(client, key, "holoburn://batch")["uri"]


def test_settings_have_no_secret_keys(client, key):
    st = json.loads(read(client, key, "holoburn://settings")["text"])
    assert st and not [k for k in st if re.search(r"token|secret|password|api_key|hf_|key", k, re.I)]


def test_output_resources(client, key, output):
    meta = json.loads(read(client, key, f"holoburn://outputs/{output.name}")["text"])
    assert meta["id"] == output.name and meta["previews"]
    pv = read(client, key, f"holoburn://outputs/{output.name}/preview/res-map.png")
    assert pv["mimeType"] == "image/png" and pv["blob"]
    holo = read(client, key, f"holoburn://outputs/{output.name}/hologram.png")
    assert Image.open(io.BytesIO(base64.b64decode(holo["blob"]))).size == (768, 768)
    listed, page = [], result(client, key, "resources/list")  # other tests' files can fill the first page
    while True:
        listed += [r["uri"] for r in page["resources"]]
        if not page.get("nextCursor"):
            break
        page = result(client, key, "resources/list", {"cursor": page["nextCursor"]})
    assert f"holoburn://outputs/{output.name}/preview/res-map.png" in listed
    assert code(client, key, "resources/read", {"uri": f"holoburn://outputs/{output.name}/preview/res.iso"}) == -32002
    assert code(client, key, "resources/read", {"uri": f"holoburn://outputs/{output.name}/preview/nope.png"}) == -32002


def test_read_errors(client, key, sample_id):
    assert code(client, key, "resources/read", {"uri": f"holoburn://library/{sample_id}/file/../meta.json"}) == -32602
    assert code(client, key, "resources/read", {"uri": f"holoburn://library/{sample_id}/file/%2e%2e/x"}) == -32602
    assert code(client, key, "resources/read", {"uri": "holoburn://library/a%20b"}) == -32602
    assert code(client, key, "resources/read", {"uri": "holoburn://library/x?y=1"}) == -32602
    assert code(client, key, "resources/read", {"uri": "holoburn://library/nope"}) == -32002
    assert code(client, key, "resources/read", {"uri": "holoburn://jobs/nope"}) == -32002
    assert code(client, key, "resources/read", {"uri": "holoburn://isos/x"}) == -32002
    assert code(client, key, "resources/read", {"uri": "https://example.com/x"}) == -32002
    assert code(client, key, "resources/read", {"uri": 5}) == -32602
    assert code(client, key, "resources/subscribe", {"uri": "holoburn://status"}) == -32601
    # a library subfile that is not an image (the item's metadata file is not served at all)
    assert code(client, key, "resources/read", {"uri": f"holoburn://library/{sample_id}/file/meta.json"}) == -32002


def test_read_is_logged_and_repeat_is_collapsed(client, key):
    def reads():
        res = client.get("/api/activity?tool=resources/read&limit=200").json()
        return res.get("entries") or res.get("items") or []

    before = reads()
    for _ in range(3):
        read(client, key, "holoburn://batch")
    read(client, key, "holoburn://status")
    after = reads()
    assert len(after) - len(before) == 2
    assert after[0]["source"] == "mcp" and after[0]["args"]["uri"] == "holoburn://status" and after[0]["destructive"] is False


def test_prompts(client, key):
    ps = result(client, key, "prompts/list")["prompts"]
    assert [p["name"] for p in ps] == ["make_hologram_disc", "burn_batch", "calibrate_new_spindle", "review_recent_outputs"]
    assert next(p for p in ps if p["name"] == "make_hologram_disc")["arguments"][0] == {"name": "asset", "description": "Library item id or name", "required": True}
    assert code(client, key, "prompts/get", {"name": "make_hologram_disc"}) == -32602
    assert code(client, key, "prompts/get", {"name": "make_hologram_disc", "arguments": {"asset": "x" * 201}}) == -32602
    assert code(client, key, "prompts/get", {"name": "make_hologram_disc", "arguments": {"asset": "a\x01b"}}) == -32602
    assert code(client, key, "prompts/get", {"name": "make_hologram_disc", "arguments": {"asset": "a", "disc_type": "vinyl"}}) == -32602
    assert code(client, key, "prompts/get", {"name": "nope"}) == -32602
    assert code(client, key, "prompts/get", {"name": "burn_batch", "arguments": {"iso_id": "x", "copies": "51"}}) == -32602
    assert code(client, key, "prompts/get", {"name": "review_recent_outputs", "arguments": {"count": "0"}}) == -32602
    got = result(client, key, "prompts/get", {"name": "make_hologram_disc", "arguments": {"asset": 'my "orb"'}})
    text = got["messages"][0]["content"]["text"]
    assert got["messages"][0]["role"] == "user" and '"my \\"orb\\""' in text and "generate_" in text and len(text) <= 1500
    big = "y" * 200
    for name, args in (("make_hologram_disc", {"asset": big, "preset": big, "disc_type": "zoetrope"}), ("burn_batch", {"iso_id": big, "copies": "50"}),
                       ("calibrate_new_spindle", {"speed": big}), ("review_recent_outputs", {"count": "10"})):
        t = result(client, key, "prompts/get", {"name": name, "arguments": args})["messages"][0]["content"]["text"]
        assert 0 < len(t) <= 1500
        assert re.search(r"[a-z_]+", t)


def test_tools_still_32_and_small(client, key):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=h)
    assert len(r.json()["result"]["tools"]) == 32 and len(r.content) <= 48 * 1024


def test_the_assistant_grades_the_entry_the_burn_made():
    """A burn logs and counts its disc: without entry_id, log_batch_outcome would count it twice."""
    import mcp_prompts
    import mcp_server

    assert "with that entry_id" in mcp_prompts._burn_batch({"iso_id": "x"})
    for elicitation in (True, False):
        assert "log_batch_outcome with that entry_id" in mcp_server.instructions_for(elicitation)


def test_base64_that_is_not_base64_is_refused():
    import base64

    import mcp_media

    def decode(text):
        import asyncio

        async def go():
            up = await mcp_media.upload_from_args({"data_base64": text, "filename": "a.txt"}, 1000, (".txt",))
            data = await up.read()
            await mcp_media.close_uploads(up)
            return data

        return asyncio.run(go())

    good = base64.b64encode(b"hello world").decode()
    assert decode(f"data:text/plain;base64,{good}") == decode(f"{good[:4]}\n{good[4:]}") == b"hello world"
    for bad in ("aGV sbG8_d29-", "data:text/plain,hello"):
        with pytest.raises(mcp_media.MediaError):
            decode(bad)
