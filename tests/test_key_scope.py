"""Tests for read-only keys (M4.6 package C, docs/specs/assistants.md §11.4).

Run inside the app image:
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q -p no:cacheprovider tests/test_key_scope.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

from assistants import KeyStore, KeyStoreError  # noqa: E402

READ_TOOLS = {"list_library", "get_asset", "list_presets", "list_isos", "job_status", "drive_info",
              "burn_request_status", "lookup", "view"}


# ───────────────────────── unit: key store ─────────────────────────


def test_scope_create_update_public(tmp_path):
    ks = KeyStore(tmp_path / "a.json")
    full, _ = ks.create("a")
    assert full["scope"] == "full"
    rec, _ = ks.create("b", "", "mcp", "read")
    assert rec["scope"] == "read"
    with pytest.raises(KeyStoreError) as e:
        ks.create("c", "", "mcp", "admin")
    assert e.value.status == 400
    with pytest.raises(KeyStoreError):
        ks.update(rec["id"], {"scope": "root"})
    assert ks.update(rec["id"], {"scope": "full"})["scope"] == "full"


def test_file_versions(tmp_path):
    path = tmp_path / "a.json"
    ks = KeyStore(path)
    ks.create("a")
    assert json.loads(path.read_text())["version"] == 2
    rec, secret = ks.create("b", "", "mcp", "read")
    assert json.loads(path.read_text())["version"] == 3
    again = KeyStore(path)
    assert again.verify(secret).get("scope") == "read"
    again.update(rec["id"], {"scope": "full"})
    assert json.loads(path.read_text())["version"] == 2


def test_v2_loads_as_full_and_v4_fails_closed(tmp_path):
    ks = KeyStore(tmp_path / "a.json")
    _, secret = ks.create("a")
    doc = json.loads((tmp_path / "a.json").read_text())
    assert doc["version"] == 2 and "scope" in doc["keys"][0]
    for k in doc["keys"]:
        k.pop("scope")
    (tmp_path / "a.json").write_text(json.dumps(doc))
    from assistants import Actor
    assert Actor("mcp", KeyStore(tmp_path / "a.json").verify(secret)).scope == "full"
    doc["version"] = 4
    (tmp_path / "a.json").write_text(json.dumps(doc))
    assert KeyStore(tmp_path / "a.json").verify(secret) is None


# ───────────────────────── integration ─────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        yield c


def _new_key(client, type_, scope="read"):
    r = client.post("/api/assistants", json={"name": f"scope-{type_}", "type": type_, "scope": scope})
    assert r.status_code == 201, r.text
    return r.json()


def _rpc(client, key, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})


def test_api_scope_validation_and_patch(client):
    assert client.post("/api/assistants", json={"name": "x", "scope": "admin"}).status_code == 400
    d = _new_key(client, "mcp")
    assert d["key"]["scope"] == "read"
    assert client.post("/api/assistants", json={"name": "y"}).json()["key"]["scope"] == "full"
    assert any(k["id"] == d["key"]["id"] and k["scope"] == "read" for k in client.get("/api/assistants").json()["keys"])
    r = client.patch(f"/api/assistants/{d['key']['id']}", json={"scope": "full"})
    assert r.status_code == 200 and r.json()["key"]["scope"] == "full"
    assert client.patch(f"/api/assistants/{d['key']['id']}", json={"scope": "bogus"}).status_code == 400
    acts = client.get("/api/activity", params={"source": "ui", "limit": 10}).json()["items"]
    assert any(a["tool"] == "assistants.update" and a["args"].get("scope") == "full" for a in acts)


def test_mcp_read_key(client):
    key = _new_key(client, "mcp")["secret"]
    init = _rpc(client, key, "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert "read-only" in init["instructions"]
    tools = _rpc(client, key, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == READ_TOOLS
    r = _rpc(client, key, "tools/call", {"name": "generate_hologram", "arguments": {}}).json()["result"]
    assert r["isError"] is True and "read-only" in r["content"][0]["text"] and "generate_hologram" in r["content"][0]["text"]
    acts = client.get("/api/activity", params={"tool": "generate_hologram", "limit": 5}).json()["items"]
    assert acts and acts[0]["result"] == "error"
    ok = _rpc(client, key, "tools/call", {"name": "list_isos", "arguments": {}}).json()["result"]
    assert ok["isError"] is False
    # a full key still sees everything and has no read-only instructions
    full = _new_key(client, "mcp", "full")["secret"]
    assert len(_rpc(client, full, "tools/list").json()["result"]["tools"]) > len(READ_TOOLS)
    assert "read-only" not in _rpc(client, full, "initialize", {}).json()["result"]["instructions"]


def test_mcp_read_key_resources_and_prompts(client):
    """§11.4: a read key may use every resource and only the prompts that need no write access."""
    import base64
    import io

    from PIL import Image

    key = _new_key(client, "mcp")["secret"]

    def ok(method, params=None):
        j = _rpc(client, key, method, params).json()
        assert "result" in j, j
        return j["result"]

    def err(method, params=None):
        j = _rpc(client, key, method, params).json()
        assert "error" in j, j
        return j["error"]

    # resources/list and resources/read work (JSON and an image blob)
    uris = [r["uri"] for r in ok("resources/list")["resources"]]
    assert "holoburn://status" in uris
    status = ok("resources/read", {"uri": "holoburn://status"})["contents"][0]
    assert status["mimeType"] == "application/json" and json.loads(status["text"])["version"] is not None
    thumb = next((u for u in uris if u.startswith("holoburn://library/") and u.endswith("/thumb.png")), None)
    assert thumb, "the sample library should list at least one item"
    blob = ok("resources/read", {"uri": thumb})["contents"][0]
    assert Image.open(io.BytesIO(base64.b64decode(blob["blob"]))).size[0] > 0
    acts = client.get("/api/activity", params={"tool": "resources/read", "limit": 5}).json()["items"]
    assert acts and acts[0]["result"] == "ok"
    # view works too
    lib_id = thumb[len("holoburn://library/"):-len("/thumb.png")]
    v = ok("tools/call", {"name": "view", "arguments": {"target": "asset_thumb", "id": lib_id}})
    assert v["isError"] is False and any(c["type"] == "image" for c in v["content"])

    # prompts: only the read-only one is listed, and a write prompt cannot be fetched by name
    assert [p["name"] for p in ok("prompts/list")["prompts"]] == ["review_recent_outputs"]
    assert ok("prompts/get", {"name": "review_recent_outputs"})["messages"][0]["role"] == "user"
    for name, args in (("make_hologram_disc", {"asset": "x"}), ("burn_batch", {"iso_id": "x"}), ("calibrate_new_spindle", {})):
        e = err("prompts/get", {"name": name, "arguments": args})
        assert e["code"] == -32602 and "Unknown prompt" in e["message"], (name, e)
    # a full key still sees all four
    full = _new_key(client, "mcp", "full")["secret"]
    assert len(_rpc(client, full, "prompts/list").json()["result"]["prompts"]) == 4


def test_rest_read_key(client):
    key = _new_key(client, "rest")["secret"]
    h = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/library", headers=h).status_code == 200
    assert client.get("/api/library", headers={**h, "X-Probe": "1"}).status_code == 200
    r = client.post("/api/preview/zoetrope", headers=h, json={})
    assert "read-only" not in r.text
    for method, path in [("POST", "/api/batch"), ("DELETE", "/api/outputs/x"), ("POST", "/api/burn-requests"),
                         ("POST", "/api/generate/hologram"), ("POST", "/api/burn")]:
        r = client.request(method, path, headers=h, json={})
        assert r.status_code == 403 and "read-only" in r.json()["detail"], (method, path, r.text)
    acts = client.get("/api/activity", params={"source": "rest", "limit": 10}).json()["items"]
    assert any(a["result"] == "error" and a["tool"] == "POST /api/batch" for a in acts)
    # a full Script key is not affected by the scope check
    full = _new_key(client, "rest", "full")["secret"]
    assert "read-only" not in client.post("/api/batch", headers={"Authorization": f"Bearer {full}"}, json={}).text


def test_consistency(client):
    from key_scope import read_post_routes
    from mcp_tools import PARITY

    ro = {n for n, t in client.server.app.state.assistants.mcp.tools.items() if t.read_only}
    assert ro == READ_TOOLS
    allow = read_post_routes(client.server.app.routes, client.server.app.state.assistants.mcp.tools)
    assert [m for m, _ in allow] == ["POST"] and allow[0][1].match("/api/preview/zoetrope")
    for route, tool in PARITY.items():
        method, path = route.split(" ", 1)
        if tool in ro and method != "GET":
            assert route == "POST /api/preview/zoetrope", route
