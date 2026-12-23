"""Tests for assistant keys, the activity log and the MCP endpoint (M4.3; may_burn removed in M4.5).

Run inside the app image (needs the app's deps + pytest + httpx):
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q tests/test_assistants.py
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

from assistants import ActivityLog, KeyStore, KeyStoreError, summarize_args  # noqa: E402


# ───────────────────────── unit: key store ─────────────────────────


def test_key_create_verify_revoke_hash_only(tmp_path):
    ks = KeyStore(tmp_path / "assistants.json")
    rec, secret = ks.create("Claude Code", "Claude Code on PC", "mcp")
    assert secret.startswith("hd_") and len(secret) == 46
    assert rec["prefix"] == secret[:7] and rec["display"] == secret[:7] + "…"
    assert "hash" not in rec and "secret" not in rec
    raw = (tmp_path / "assistants.json").read_text()
    assert secret not in raw and secret[7:] not in raw  # only the hash + display prefix are stored
    assert oct((tmp_path / "assistants.json").stat().st_mode & 0o777) == "0o600"
    assert ks.verify(secret)["id"] == rec["id"]
    assert ks.verify(secret[:-1] + ("A" if secret[-1] != "A" else "B")) is None
    assert ks.verify("hd_short") is None and ks.verify("") is None
    # reload from disk still verifies
    assert KeyStore(tmp_path / "assistants.json").verify(secret)["id"] == rec["id"]
    ks.revoke(rec["id"])
    assert ks.verify(secret)["revoked"] is True
    with pytest.raises(KeyStoreError):
        ks.update(rec["id"], {"may_burn": True})
    ks.delete(rec["id"])
    assert ks.verify(secret) is None


def test_key_validation(tmp_path):
    ks = KeyStore(tmp_path / "a.json")
    for bad in [("", "", "mcp"), ("x", "", "admin"), ("x" * 61, "", "mcp")]:
        with pytest.raises(KeyStoreError):
            ks.create(*bad)
    rec, _ = ks.create("ok", "", "rest")
    with pytest.raises(KeyStoreError):
        ks.update(rec["id"], {"hash": "x"})
    with pytest.raises(KeyStoreError):
        ks.delete(rec["id"])  # must revoke first


def test_a_key_change_that_cannot_be_saved_is_taken_back(tmp_path, monkeypatch):
    import assistants

    path = tmp_path / "a.json"
    ks = KeyStore(path)
    rec, secret = ks.create("one", "PC", "mcp")
    gone, _ = ks.create("two", "", "mcp")
    ks.revoke(gone["id"])
    before = ks.list()

    def full(*a, **kw):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(assistants, "_atomic_write_json", full)
        for change in (lambda: ks.revoke(rec["id"]), lambda: ks.delete(gone["id"]), lambda: ks.create("three"),
                       lambda: ks.update(rec["id"], {"name": "x", "scope": "read"})):
            with pytest.raises(KeyStoreError) as e:
                change()
            assert e.value.status == 500 and "Nothing was changed" in e.value.detail
            assert ks.list() == before
    # The next save must not carry any of it to the file either.
    ks.touch(rec["id"])
    ks.flush()
    again = KeyStore(path)
    assert [(k["name"], k["revoked"], k["scope"]) for k in again.list()] == [(k["name"], k["revoked"], k["scope"]) for k in before]
    ks.revoke(rec["id"])
    assert KeyStore(path).verify(secret)["revoked"] is True


def test_a_refused_key_edit_changes_nothing(tmp_path):
    ks = KeyStore(tmp_path / "a.json")
    rec, _ = ks.create("one", "PC", "mcp")
    with pytest.raises(KeyStoreError):
        ks.update(rec["id"], {"name": "new", "where": "x" * 500})
    assert ks.list()[0]["name"] == "one"


# ───────────────────────── unit: activity log ─────────────────────────

@pytest.mark.parametrize("url", ["http://user:s3cret@host:99999/a?token=s3cret", "https://host:abc/?token=s3cret",
                                 "http://[bad/?token=s3cret"])
def test_an_unreadable_url_is_logged_without_its_secrets(tmp_path, url):
    log = ActivityLog(tmp_path / "activity.jsonl")
    log.append(source="rest", tool="import", args={"url": url})
    item = log.query()["items"][0]
    assert item["args"] == {"url": "[unreadable URL]"}


def test_details_that_cannot_be_summarised_do_not_fail_the_call(tmp_path):
    class Odd(dict):
        def items(self):
            raise RuntimeError("no")

    log = ActivityLog(tmp_path / "activity.jsonl")
    log.append(source="mcp", tool="view", args={"a": Odd(b=1)})
    assert "_error" in log.query()["items"][0]["args"]



def test_activity_append_query_and_rotation(tmp_path):
    log = ActivityLog(tmp_path / "activity.jsonl", max_bytes=4096, keep=3)
    for i in range(200):
        log.append(source="mcp", key_id="key_a" if i % 2 else "key_b", key_name="A", tool="list_isos" if i % 3 else "burn_iso", args={"i": i})
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["activity-keys.jsonl", "activity-keys.jsonl.1", "activity-keys.jsonl.2"]  # what keys did without destroying
    assert all(p.stat().st_size <= 4096 for p in tmp_path.iterdir())
    page1 = log.query(limit=10)
    assert len(page1["items"]) == 10 and page1["next_before"] is not None
    ts = [e["ts"] for e in page1["items"]]
    assert ts == sorted(ts, reverse=True)
    assert page1["items"][0]["args"] == {"i": 199}
    page2 = log.query(limit=10, before=page1["next_before"])
    assert page2["items"][0]["ts"] < page1["items"][-1]["ts"]
    only = log.query(key="key_b", tool="burn_iso", limit=500)["items"]
    assert only and all(e["key_id"] == "key_b" and e["tool"] == "burn_iso" for e in only)


def test_args_summary_redacts_and_truncates():
    secret = "hd_" + "a" * 43
    s = summarize_args({
        "url": "https://user:pw@cdn.example.com/f.glb?X-Amz-Signature=abc#frag",
        "api_key": "sk-123", "hf_token": "x", "note": "n" * 500, "k": secret,
        "tags": list("abcdefgh"),
    })
    assert s["url"] == "https://cdn.example.com/f.glb"
    assert s["api_key"] == "[redacted]" and s["hf_token"] == "[redacted]" and s["k"] == "[redacted]"
    assert len(s["note"]) == 120
    assert s["tags"][-1] == "…+3" and len(s["tags"]) == 6
    assert "_truncated" in summarize_args({f"f{i}": "x" * 119 for i in range(20)})


# ───────────────────────── integration: FastAPI app ─────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        yield c


def _rpc(client, key, method, params=None, id_=1, headers=None):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    h.update(headers or {})
    body = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=h)


def _new_key(client, type_="mcp", name="test"):
    r = client.post("/api/assistants", json={"name": name, "where": "pytest", "type": type_})
    assert r.status_code == 201, r.text
    return r.json()


def test_key_api_shapes(client):
    d = _new_key(client)
    assert d["secret"].startswith("hd_")
    assert d["setup_command"] == f'claude mcp add --transport http holoburn {d["mcp_url"]} --header "Authorization: Bearer {d["secret"]}"'
    lst = client.get("/api/assistants").json()
    assert any(k["id"] == d["key"]["id"] for k in lst["keys"])
    assert d["secret"] not in json.dumps(lst)
    assert "may_burn" not in d["key"]
    assert all("may_burn" not in k for k in lst["keys"])
    r = client.patch(f"/api/assistants/{d['key']['id']}", json={"name": "renamed"})
    assert r.json()["key"]["name"] == "renamed" and "may_burn" not in r.json()["key"]
    r = client.post(f"/api/assistants/{d['key']['id']}/revoke")
    assert r.json()["key"]["revoked"] is True and "may_burn" not in r.json()["key"]
    # Activity says which key it was, without the secret.
    items = client.get("/api/activity", params={"source": "ui"}).json()["items"][:3]
    assert [i["tool"] for i in items] == ["assistants.revoke", "assistants.update", "assistants.create"]
    assert all(i["args"]["prefix"] == d["key"]["display"] for i in items)
    assert [i["args"]["name"] for i in items] == ["renamed", "renamed", "test"]


def test_auth_rejections(client):
    mcp = _new_key(client)["secret"]
    rest = _new_key(client, "rest")["secret"]
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
    assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]
    assert _rpc(client, "hd_" + "x" * 43, "initialize", init).status_code == 401
    assert _rpc(client, rest, "initialize", init).status_code == 403
    assert _rpc(client, mcp, "initialize", init, headers={"Origin": "http://evil.example"}).status_code == 403
    assert _rpc(client, mcp, "ping", headers={"MCP-Protocol-Version": "1999-01-01"}).status_code == 400
    assert client.get("/mcp").status_code == 405
    # REST: anonymous UI requests still work; keyed requests must be valid
    assert client.get("/api/jobs").status_code == 200
    # Proxy Basic auth must not be treated as a key request.
    assert client.get("/api/jobs", headers={"Authorization": "Basic dTpw"}).status_code == 200
    assert client.get("/api/jobs", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/jobs", headers={"Authorization": f"Bearer {mcp}"}).status_code == 403
    assert client.get("/api/jobs", headers={"Authorization": f"Bearer {rest}"}).status_code == 200
    for p in ("/api/assistants", "/api/activity", "/api/settings", "/api/backup/download"):
        assert client.get(p, headers={"Authorization": f"Bearer {rest}"}).status_code == 403, p
    # revoked key stops working
    d = _new_key(client, "rest")
    client.post(f"/api/assistants/{d['key']['id']}/revoke")
    assert client.get("/api/jobs", headers={"Authorization": f"Bearer {d['secret']}"}).status_code == 401
    # keyed REST call is in the activity log; last_used_at is set
    acts = client.get("/api/activity", params={"source": "rest", "limit": 5}).json()["items"]
    assert any(a["tool"] == "GET /api/jobs" and a["result"] == "ok" for a in acts)
    keys = {k["prefix"]: k for k in client.get("/api/assistants").json()["keys"]}
    assert keys[rest[:7]]["last_used_at"] is not None


def test_mcp_roundtrip(client):
    key = _new_key(client)["secret"]
    r = _rpc(client, key, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    assert r.status_code == 200
    res = r.json()["result"]
    assert res["protocolVersion"] == "2025-06-18" and "tools" in res["capabilities"]
    assert _rpc(client, key, "initialize", {"protocolVersion": "2099-01-01"}).json()["result"]["protocolVersion"] == "2025-11-25"
    n = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers={"Authorization": f"Bearer {key}"})
    assert n.status_code == 202
    tools = _rpc(client, key, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"list_library", "get_asset", "import_asset", "estimate_depth", "list_presets", "generate_hologram",
            "generate_tilt", "generate_art2d", "generate_zoetrope", "job_status", "list_isos", "drive_info",
            "burn_iso", "burn_request_status", "log_batch_outcome"} <= names
    assert all(t["inputSchema"]["type"] == "object" for t in tools)
    r = _rpc(client, key, "tools/call", {"name": "log_batch_outcome", "arguments": {"outcome": "good", "label": "pytest disc"}}).json()["result"]
    assert r["isError"] is False and r["structuredContent"]["ok"] is True
    entry_id = r["structuredContent"]["entry_id"]
    hist = client.get("/api/batch").json()["history"]
    assert hist[-1]["id"] == entry_id and hist[-1]["label"] == "pytest disc"
    # an unknown library item is refused before the disc is counted
    before = client.get("/api/batch").json()
    r = _rpc(client, key, "tools/call", {"name": "log_batch_outcome", "arguments": {"outcome": "good", "library_item_id": "no-such-item"}}).json()["result"]
    assert r["isError"] is True and "Library item not found" in r["content"][0]["text"]
    after = client.get("/api/batch").json()
    assert (after["burned_good"], len(after["history"])) == (before["burned_good"], len(before["history"]))
    # validation and unknown tool
    bad = _rpc(client, key, "tools/call", {"name": "log_batch_outcome", "arguments": {"outcome": "great"}}).json()["result"]
    assert bad["isError"] is True
    assert _rpc(client, key, "tools/call", {"name": "nope", "arguments": {}}).json()["error"]["code"] == -32602
    assert _rpc(client, key, "frobnicate").json()["error"]["code"] == -32601
    # SSRF guard on import_asset
    ssrf = _rpc(client, key, "tools/call", {"name": "import_asset", "arguments": {"url": "http://127.0.0.1:8765/api/settings"}}).json()["result"]
    assert ssrf["isError"] is True and "public" in ssrf["content"][0]["text"]
    # identical read-only polling is logged once
    before = len(client.get("/api/activity", params={"tool": "list_isos", "limit": 500}).json()["items"])
    for _ in range(3):
        assert _rpc(client, key, "tools/call", {"name": "list_isos", "arguments": {"limit": 2}}).json()["result"]["isError"] is False
    after = len(client.get("/api/activity", params={"tool": "list_isos", "limit": 500}).json()["items"])
    assert after == before + 1
    acts = client.get("/api/activity", params={"tool": "log_batch_outcome"}).json()["items"]
    assert acts[0]["source"] == "mcp" and acts[0]["args"]["outcome"] in ("good", "great")


def test_may_burn_removed(client, tmp_path):
    # PATCH and POST with may_burn: true are refused with an explanation; false/absent on create is ignored.
    d = _new_key(client)
    r = client.patch(f"/api/assistants/{d['key']['id']}", json={"may_burn": True})
    assert r.status_code == 400 and "approval" in r.json()["detail"]
    assert client.patch(f"/api/assistants/{d['key']['id']}", json={"may_burn": False}).status_code == 400
    r = client.post("/api/assistants", json={"name": "x", "type": "mcp", "may_burn": True})
    assert r.status_code == 400 and "removed" in r.json()["detail"]
    r = client.post("/api/assistants", json={"name": "x", "type": "mcp", "may_burn": False})
    assert r.status_code == 201
    # An M4.3 (version 1) file with may_burn loads; it is gone from public() and from the next save (version 2).
    path = tmp_path / "assistants.json"
    secret = "hd_" + "Q" * 43
    from assistants import hash_key
    path.write_text(json.dumps({"version": 1, "keys": [{
        "id": "key_old", "name": "Old", "where": "", "type": "mcp", "hash": hash_key(secret), "prefix": secret[:7],
        "created_at": 1, "last_used_at": None, "may_burn": True, "revoked": False, "revoked_at": None}]}))
    ks = KeyStore(path)
    assert ks.verify(secret)["id"] == "key_old"
    assert "may_burn" not in ks.list()[0] and "may_burn" not in ks.get("key_old")
    ks.update("key_old", {"name": "Old 2"})
    doc = json.loads(path.read_text())
    assert doc["version"] == 2 and "may_burn" not in doc["keys"][0] and doc["keys"][0]["name"] == "Old 2"
    # An unknown newer version fails closed (no key authenticates, no overwrite).
    path.write_text(json.dumps({"version": 99, "keys": doc["keys"]}))
    ks = KeyStore(path)
    assert ks.verify(secret) is None
    with pytest.raises(KeyStoreError):
        ks.create("n")


def test_ui_delete_is_logged(client):
    r = client.delete("/api/outputs/does-not-exist")
    assert r.status_code == 404
    e = client.get("/api/activity", params={"source": "ui", "limit": 1}).json()["items"][0]
    assert e["tool"] == "DELETE /api/outputs/does-not-exist" and e["destructive"] is True and e["result"] == "error"


def test_revoking_counts_as_destructive(tmp_path):
    log = ActivityLog(tmp_path / "activity.jsonl")
    log.append(source="ui", tool="assistants.create")
    log.append(source="ui", tool="assistants.revoke")  # logged without the flag, as older versions did
    log.append(source="ui", tool="site_auth.remove_pin", result="error")
    assert [e["tool"] for e in log.query(destructive=True)["items"]] == ["assistants.revoke"]
    assert [e["tool"] for e in log.query(destructive=False)["items"]] == ["site_auth.remove_pin", "assistants.create"]
