"""Tests for MCP sessions and confirmation forms (M4.6, docs/specs/assistants.md §11.1, §11.2, §11.9 A).

Run inside the test image:
    python -m pytest -q -p no:cacheprovider tests/test_mcp_elicitation.py
Streaming tests use a real uvicorn server in a thread (tests/live_server.py); TestClient is used
for everything that does not stream.
"""

import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mcp_session  # noqa: E402
from live_server import LiveServer, sse_events  # noqa: E402
from mcp_session import SessionStore, elicitation_supported  # noqa: E402

SSE_ACCEPT = "application/json, text/event-stream"


# ───────────────────────── unit: sessions ─────────────────────────


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_elicitation_flag_by_version_and_capability():
    assert elicitation_supported("2025-06-18", {"elicitation": {}})
    assert elicitation_supported("2025-11-25", {"elicitation": {}})
    assert elicitation_supported("2025-11-25", {"elicitation": {"form": {}, "url": {}}})
    assert not elicitation_supported("2025-11-25", {"elicitation": {"url": {}}})
    assert not elicitation_supported("2025-03-26", {"elicitation": {}})
    assert not elicitation_supported("2025-06-18", {"elicitation": True})
    assert not elicitation_supported("2025-06-18", {})
    assert not elicitation_supported("2025-06-18", None)


def test_session_store_caps_lru_and_idle_expiry(monkeypatch):
    clock = Clock()
    st = SessionStore(clock=clock)
    params = {"capabilities": {"elicitation": {}}, "clientInfo": {"name": "x" * 200 + "\x00", "version": "1" * 99}}
    s = st.create("k1", "2025-06-18", params)
    assert s.elicitation and len(s.client_name) == mcp_session.CLIENT_NAME_MAX and "\x00" not in s.client_name
    assert len(s.client_version) == mcp_session.CLIENT_VERSION_MAX
    assert len(s.id) >= 43 and all(33 <= ord(c) <= 126 for c in s.id)
    assert st.get(s.id, "k1") is s and st.get(s.id, "k2") is None and st.get("nope", "k1") is None

    # Per-key cap: the key's oldest session goes.
    first = s
    for _ in range(mcp_session.MCP_SESSION_MAX_PER_KEY - 1):
        clock.t += 1
        st.create("k1", "2025-06-18", {})
    assert len(st) == mcp_session.MCP_SESSION_MAX_PER_KEY
    clock.t += 1
    st.create("k1", "2025-06-18", {})
    assert len(st) == mcp_session.MCP_SESSION_MAX_PER_KEY and st.get(first.id, "k1") is None

    # Global LRU cap; a session with an open form is never evicted.
    monkeypatch.setattr(mcp_session, "MCP_SESSION_MAX", 12)
    keep = st.create("k2", "2025-06-18", {})
    keep.seen = 0  # least recently used ...
    keep.pending["el_x"] = object()  # ... but it has an open form
    for n in range(5):
        clock.t += 1
        st.create(f"other{n}", "2025-06-18", {})
    assert len(st) <= 12 and st._sessions.get(keep.id) is keep
    keep.pending.clear()

    # Idle expiry with a monkeypatched clock (lazy sweep).
    clock.t += mcp_session.MCP_SESSION_IDLE_S + 1
    st.sweep()
    assert len(st) == 0

    # drop / drop_key
    a = st.create("k3", "2025-06-18", {})
    st.create("k3", "2025-06-18", {})
    assert not st.drop(a.id, "k4") and st.drop(a.id, "k3") and not st.drop(a.id, "k3")
    assert st.drop_key("k3") == 1 and len(st) == 0


# ───────────────────────── app fixtures ─────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        c.ctx = server.app.state.assistants
        yield c


@pytest.fixture(scope="module")
def live(client):
    with LiveServer(client.server.app) as srv:
        yield srv


@pytest.fixture(autouse=True)
def _fresh(request):
    if "client" in request.fixturenames:
        c = request.getfixturevalue("client")
        c.ctx.burns._reqs.clear()
        c.ctx.burns._denied.clear()
        c.ctx.burns._last_create.clear()
        c.ctx.sessions._sessions.clear()
        c.ctx.sessions._open.clear()
    yield
    if "client" in request.fixturenames:
        c = request.getfixturevalue("client")
        while _CREATED_KEYS:  # the data dir is shared by every test module, and keys are capped at 50
            kid = _CREATED_KEYS.pop()
            c.post(f"/api/assistants/{kid}/revoke")
            c.delete(f"/api/assistants/{kid}")


@pytest.fixture()
def iso(client):
    srv = client.server
    out = srv.OUTPUTS_DIR / f"20261213-000000_pytest-el-{time.time_ns()}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "disc.iso").write_bytes(b"\0" * 4096)
    (out / "meta.json").write_text(json.dumps({"name": "Pytest disc", "library_item_name": "Teapot", "media_type": "dvd"}))
    yield out
    if out.exists():
        for p in out.iterdir():
            p.unlink()
        out.rmdir()


@pytest.fixture()
def drive_ok(client, monkeypatch):
    async def fake_drive_info():
        return {"device_present": True, "busy": False, "media_type": "DVD-R", "is_blank": True, "no_disc": False,
                "guardrail": {"status": "ok", "media_type": "DVD-R"}}

    monkeypatch.setattr(client.server, "drive_info", fake_drive_info)


@pytest.fixture()
def fake_burn(client, monkeypatch):
    calls = []

    async def fake_burn_iso(item_id, speed=2, engine="growisofs", dummy=False, eject_after=True, force_override=False):
        calls.append({"item_id": item_id, "dummy": dummy})
        return {"id": f"fakejob{len(calls):03d}", "kind": "burn", "title": "Burn disc.iso", "status": "queued", "returncode": None,
                "created_at": time.time(), "started_at": None, "finished_at": None, "meta": {"dummy": dummy}}

    monkeypatch.setattr(client.server, "burn_iso", fake_burn_iso)
    return calls


_CREATED_KEYS: list = []


def _new_key(client, name="el-test"):
    r = client.post("/api/assistants", json={"name": name, "where": "pytest", "type": "mcp"})
    assert r.status_code == 201, r.text
    _CREATED_KEYS.append(r.json()["key"]["id"])
    return r.json()


def _h(secret, sid=None, accept=SSE_ACCEPT):
    h = {"Authorization": f"Bearer {secret}", "Accept": accept, "Content-Type": "application/json"}
    if sid:
        h["Mcp-Session-Id"] = sid
    return h


def _init_body(version="2025-06-18", elicitation=True, extra_caps=None):
    caps = {"elicitation": {}} if elicitation else {}
    caps.update(extra_caps or {})
    return {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": caps, "clientInfo": {"name": "pytest", "version": "1"}}}


def _call(name, args, id_=1, meta=None):
    params = {"name": name, "arguments": args}
    if meta:
        params["_meta"] = meta
    return {"jsonrpc": "2.0", "id": id_, "method": "tools/call", "params": params}


def _init(http, secret, **kw):
    """initialize over `http` (TestClient or httpx.Client); returns the session id."""
    r = http.post("/mcp", json=_init_body(**kw), headers=_h(secret))
    assert r.status_code == 200, r.text
    return r.headers.get("mcp-session-id"), r.json()["result"]


def _answer(http, secret, sid, el_id, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": el_id}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    r = http.post("/mcp", json=msg, headers=_h(secret, sid))
    assert r.status_code == 202, r.text
    return r


def _acts(client, **params):
    return client.get("/api/activity", params={"limit": 50, **params}).json()["items"]


class Form:
    """An open tools/call stream on the live server."""

    def __init__(self, live, secret, sid, body):
        self.http = httpx.Client(base_url=live.url, timeout=30)
        self.cm = self.http.stream("POST", "/mcp", json=body, headers=_h(secret, sid))
        self.resp = self.cm.__enter__()
        self.events = sse_events(self.resp) if "text/event-stream" in self.resp.headers.get("content-type", "") else None

    def next(self):
        return next(self.events)

    def final(self):
        """The JSON-RPC reply (the last event); skips notifications and keepalives."""
        seen = []
        for ev in self.events:
            seen.append(ev)
            if "result" in ev or "error" in ev:
                return ev, seen
        raise AssertionError(f"stream ended without a reply: {seen}")

    def close(self):
        try:
            self.cm.__exit__(None, None, None)
        finally:
            self.http.close()


@pytest.fixture()
def http(live):
    with httpx.Client(base_url=live.url, timeout=30) as c:
        yield c


def _open_burn_form(live, http, client, iso, **init_kw):
    k = _new_key(client)
    s = k["secret"]
    sid, _ = _init(http, s, **init_kw)
    form = Form(live, s, sid, _call("burn_iso", {"iso_id": iso.name, "dry_run": False, "note": "for the shelf\x07"}))
    assert "text/event-stream" in form.resp.headers["content-type"], form.resp.read()
    assert form.resp.headers.get("x-accel-buffering") == "no" and form.resp.headers.get("cache-control") == "no-cache"
    ev = form.next()
    assert ev["method"] == "elicitation/create" and ev["id"].startswith("el_")
    return k, s, sid, form, ev


# ───────────────────────── sessions over HTTP ─────────────────────────


def test_initialize_returns_session_and_instructions(client):
    k = _new_key(client)
    s = k["secret"]
    sid, res = _init(client, s)
    assert sid and client.ctx.sessions.get(sid, k["key"]["id"]).elicitation is True
    assert "asks the user to confirm in a form" in res["instructions"]
    assert "tools" in res["capabilities"]
    sid2, res2 = _init(client, s, version="2025-03-26")
    assert sid2 and sid2 != sid and client.ctx.sessions.get(sid2, k["key"]["id"]).elicitation is False
    assert "only REQUESTS a burn" in res2["instructions"] and "form" not in res2["instructions"]
    sid3, _ = _init(client, s, version="2025-11-25", elicitation=False, extra_caps={"elicitation": {"url": {}}})
    assert client.ctx.sessions.get(sid3, k["key"]["id"]).elicitation is False
    # A batch initialize creates no session.
    r = client.post("/mcp", json=[_init_body(version="2025-03-26")], headers=_h(s))
    assert r.status_code == 200 and "mcp-session-id" not in r.headers


def test_unknown_or_foreign_session_gets_404(client, iso, drive_ok):
    k1, k2 = _new_key(client, "one"), _new_key(client, "two")
    sid, _ = _init(client, k1["secret"])
    for secret, hdr in ((k2["secret"], sid), (k1["secret"], "not-a-session")):
        r = client.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name, "dry_run": False}), headers=_h(secret, hdr))
        assert r.status_code == 404 and r.json()["error"]["code"] == -32001
    assert client.get("/api/assistants/burn-requests").json()["pending_count"] == 0
    # The client initializes again, still sending the old id, and gets a new session.
    r = client.post("/mcp", json=_init_body(), headers=_h(k1["secret"], "not-a-session"))
    assert r.status_code == 200 and r.headers["mcp-session-id"] != sid


def test_delete_mcp_session(client):
    k = _new_key(client)
    s = k["secret"]
    sid, _ = _init(client, s)
    assert client.delete("/mcp", headers={"Authorization": f"Bearer {s}"}).status_code == 405
    assert client.get("/mcp", headers=_h(s, sid)).status_code == 405
    other = _new_key(client, "other")
    assert client.delete("/mcp", headers=_h(other["secret"], sid)).status_code == 404
    assert client.delete("/mcp", headers={"Mcp-Session-Id": sid}).status_code == 401
    assert client.delete("/mcp", headers=_h(s, sid)).status_code == 204
    assert client.ctx.sessions.get(sid, k["key"]["id"]) is None
    assert client.delete("/mcp", headers=_h(s, sid)).status_code == 404


def test_revoke_drops_sessions(client):
    k = _new_key(client)
    sid, _ = _init(client, k["secret"])
    client.post(f"/api/assistants/{k['key']['id']}/revoke")
    assert sid not in client.ctx.sessions._sessions


def test_downgrade_to_read_drops_sessions(client):
    k = _new_key(client)
    sid, _ = _init(client, k["secret"])
    client.patch(f"/api/assistants/{k['key']['id']}", json={"name": "renamed"})
    assert sid in client.ctx.sessions._sessions
    r = client.patch(f"/api/assistants/{k['key']['id']}", json={"scope": "read"})
    assert r.status_code == 200 and sid not in client.ctx.sessions._sessions
    client.post(f"/api/assistants/{k['key']['id']}/revoke")


def test_no_upgrade_cases_stay_json(client, iso, drive_ok, fake_burn):
    k = _new_key(client)
    s = k["secret"]
    sid, _ = _init(client, s)
    dry = client.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name}), headers=_h(s, sid))
    assert dry.headers["content-type"].startswith("application/json") and dry.json()["result"]["structuredContent"]["dry_run"]
    sim = client.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name, "dry_run": False, "simulate": True}), headers=_h(s, sid))
    assert sim.headers["content-type"].startswith("application/json") and sim.json()["result"]["structuredContent"]["job_id"]
    assert fake_burn[-1]["dummy"] is True
    # No text/event-stream in Accept: no form, today's HoloBurn-approval result.
    noacc = client.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name, "dry_run": False}), headers=_h(s, sid, "application/json"))
    sc = noacc.json()["result"]["structuredContent"]
    assert noacc.headers["content-type"].startswith("application/json") and sc["status"] == "pending" and "confirmation" not in sc
    req = client.ctx.burns.get(sc["request_id"])
    assert req["awaiting_agent"] is False
    # A session without elicitation.
    k2 = _new_key(client)
    sid2, _ = _init(client, k2["secret"], elicitation=False)
    r = client.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name, "dry_run": False}), headers=_h(k2["secret"], sid2))
    assert r.headers["content-type"].startswith("application/json") and r.json()["result"]["structuredContent"]["status"] == "pending"


# ───────────────────────── live server: burn form ─────────────────────────


def test_burn_accepted_in_form(client, live, http, iso, drive_ok, fake_burn):
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        p = ev["params"]
        assert "mode" not in p  # 2025-06-18
        assert 'Burn "disc.iso" to the disc in the drive now?' in p["message"]
        assert "Output: Pytest disc · Asset: Teapot" in p["message"] and "Drive: DVD-R, blank" in p["message"]
        assert p["message"].rstrip().endswith('Assistant\'s note (unverified): "for the shelf"')  # control char stripped
        assert f'Requested by key "{k["key"]["name"]}"' in p["message"]
        schema = p["requestedSchema"]
        confirm = schema["properties"]["confirm"]
        # One option, no default: T3 Code can show it, and an automatic accept cannot pick it.
        assert list(schema["properties"]) == ["confirm"] and confirm["type"] == "string"
        assert confirm["enum"] == ["approve"] and "default" not in confirm
        assert p["message"].count(f'Request br_') == 1
        assert schema["required"] == ["confirm"] and schema["properties"]["confirm"]["title"] == "Yes, burn this disc now"
        # While the form is open, HoloBurn stays quiet.
        pend = client.get("/api/assistants/burn-requests").json()
        assert pend["pending_count"] == 0 and pend["items"] == []
        allr = client.get("/api/assistants/burn-requests", params={"status": "all"}).json()["items"]
        assert allr[0]["awaiting_agent"] is True and allr[0]["status"] == "pending"
        _answer(http, s, sid, ev["id"], {"action": "accept", "content": {"confirm": "approve"}})
        reply, _ = form.final()
    finally:
        form.close()
    sc = reply["result"]["structuredContent"]
    assert reply["id"] == 1 and reply["result"]["isError"] is False
    assert sc["status"] == "approved" and sc["decided_via"] == "elicitation" and sc["job"]["job_id"] == "fakejob001"
    assert len(fake_burn) == 1 and fake_burn[0]["dummy"] is False
    req = client.ctx.burns.get(sc["request_id"])
    assert req["status"] == "approved" and req["decided_via"] == "elicitation" and req["awaiting_agent"] is False
    acts = [a for a in _acts(client, key=k["key"]["id"])]
    destructive = [a for a in acts if a["destructive"]]
    assert len(destructive) == 1
    d = destructive[0]
    assert d["tool"] == "burn_request.approve" and d["via"] == "elicitation" and d["source"] == "mcp"
    assert d["args"]["via"] == "elicitation" and d["job_id"] == "fakejob001"
    b = next(a for a in acts if a["tool"] == "burn_iso")
    assert b["destructive"] is False and b["request_id"] == sc["request_id"] and b["job_id"] == "fakejob001"
    # A late answer is dropped: 202, nothing changes.
    _answer(http, s, sid, ev["id"], {"action": "decline"})
    assert client.ctx.burns.get(sc["request_id"])["status"] == "approved"


@pytest.mark.parametrize("answer,reason,text", [
    ({"action": "decline"}, "Declined in the agent", "the user declined"),
    ({"action": "accept", "content": {"confirm": True}}, "Declined in the agent", "the user declined"),
    ({"action": "accept", "content": {}}, "Declined in the agent", "the user declined"),
])
def test_burn_declined(client, live, http, iso, drive_ok, fake_burn, answer, reason, text):
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        _answer(http, s, sid, ev["id"], answer)
        reply, _ = form.final()
    finally:
        form.close()
    res = reply["result"]
    assert res["isError"] is True and text in res["content"][0]["text"] and "Not burned" in res["content"][0]["text"]
    assert not fake_burn
    reqs = client.ctx.burns.list("all", key_id=k["key"]["id"])
    assert reqs[0]["status"] == "denied" and reqs[0]["deny_reason"] == reason and reqs[0]["decided_via"] == "elicitation"
    deny = _acts(client, tool="burn_request.deny", key=k["key"]["id"])[0]
    assert deny["source"] == "mcp" and deny["via"] == "elicitation" and deny["request_id"] == reqs[0]["id"]
    burn = _acts(client, tool="burn_iso", key=k["key"]["id"])[0]
    assert burn["result"] == "error" and burn["request_id"] == reqs[0]["id"]
    # The 60 s deny cooldown applies.
    client.ctx.burns._last_create.clear()
    again = client.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name, "dry_run": False}), headers=_h(s, sid, "application/json"))
    assert again.json()["result"]["isError"] and "denied this burn" in again.json()["result"]["content"][0]["text"]


@pytest.mark.parametrize("answer", [{"action": "cancel"}, {"action": "bogus"}])
def test_burn_dismissed_form_waits_in_studio(client, live, http, iso, drive_ok, fake_burn, answer):
    """MCP "cancel" is no decision; a client may send it at once without ever showing the form."""
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        _answer(http, s, sid, ev["id"], answer)
        reply, _ = form.final()
    finally:
        form.close()
    sc = reply["result"]["structuredContent"]
    assert reply["result"]["isError"] is False and sc["status"] == "pending" and sc["confirmation"] == "dismissed"
    assert not fake_burn
    pend = client.get("/api/assistants/burn-requests").json()
    assert pend["pending_count"] == 1 and pend["items"][0]["id"] == sc["request_id"]
    assert not _acts(client, tool="burn_request.deny", key=k["key"]["id"])


def test_burn_timeout_releases_to_studio(client, live, http, iso, drive_ok, fake_burn, monkeypatch):
    monkeypatch.setattr(mcp_session, "ELICIT_TIMEOUT_S", 1)
    monkeypatch.setattr(mcp_session, "SSE_KEEPALIVE_S", 0.3)
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso, version="2025-11-25")
    try:
        assert ev["params"]["mode"] == "form"
        reply, seen = form.final()
    finally:
        form.close()
    cancelled = [e for e in seen if e.get("method") == "notifications/cancelled"]
    assert cancelled and cancelled[0]["params"]["requestId"] == ev["id"] and "No answer" in cancelled[0]["params"]["reason"]
    assert any(e.get("_comment") == "keepalive" for e in seen)
    sc = reply["result"]["structuredContent"]
    assert sc["status"] == "pending" and sc["confirmation"] == "no_answer" and "No answer in the agent" in sc["next_step"]
    req = client.ctx.burns.get(sc["request_id"])
    assert req["status"] == "pending" and req["awaiting_agent"] is False
    pend = client.get("/api/assistants/burn-requests", params={"status": "pending"}).json()
    assert [r["id"] for r in pend["items"]] == [sc["request_id"]] and pend["pending_count"] == 1
    assert not fake_burn
    b = _acts(client, tool="burn_iso", key=k["key"]["id"])[0]
    assert b["request_id"] == sc["request_id"] and b["destructive"] is False
    assert not _acts(client, tool="burn_request.deny", key=k["key"]["id"])


def test_studio_approve_during_form_wins(client, live, http, iso, drive_ok, fake_burn):
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        rid = client.ctx.burns.list("all", key_id=k["key"]["id"])[0]["id"]
        r = client.post(f"/api/assistants/burn-requests/{rid}/approve", json={})
        assert r.status_code == 200, r.text
        assert client.ctx.burns.get(rid)["decided_via"] == "studio"
        _answer(http, s, sid, ev["id"], {"action": "accept", "content": {"confirm": "approve"}})
        reply, _ = form.final()
    finally:
        form.close()
    sc = reply["result"]["structuredContent"]
    assert sc["status"] == "approved" and sc["job"]["job_id"] == "fakejob001" and sc["decided_via"] == "studio"
    assert len(fake_burn) == 1
    approves = _acts(client, tool="burn_request.approve", key=k["key"]["id"])
    assert len(approves) == 1 and approves[0]["source"] == "ui" and "via" not in approves[0]


def test_client_disconnect_releases_to_studio(client, live, http, iso, drive_ok, fake_burn, monkeypatch, caplog):
    monkeypatch.setattr(mcp_session, "SSE_KEEPALIVE_S", 0.2)
    caplog.set_level(logging.WARNING)
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    rid = client.ctx.burns.list("all", key_id=k["key"]["id"])[0]["id"]
    t0 = time.monotonic()
    form.close()
    released = None
    while time.monotonic() - t0 < 3:
        if client.ctx.burns.get(rid)["awaiting_agent"] is False:
            released = time.monotonic() - t0
            break
        time.sleep(0.02)
    assert released is not None, "the disconnect was not noticed"
    assert released <= 2 * 0.2 + 0.3, released  # within two keepalives (plus scheduling slack)
    assert client.ctx.burns.get(rid)["status"] == "pending"
    # The task finishes its bookkeeping (the burn_iso Activity entry) and no form stays open.
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not _acts(client, tool="burn_iso", key=k["key"]["id"]):
        time.sleep(0.02)
    assert _acts(client, tool="burn_iso", key=k["key"]["id"])[0]["request_id"] == rid
    assert client.ctx.sessions.open_count() == 0
    sess = client.ctx.sessions._sessions[sid]
    assert not sess.calls and not sess.pending
    assert "never retrieved" not in caplog.text
    assert not fake_burn


def test_answer_routing_is_bound_to_session_and_key(client, live, http, iso, drive_ok, fake_burn):
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        other = _new_key(client, "intruder")
        osid, _ = _init(http, other["secret"])
        accept = {"action": "accept", "content": {"confirm": "approve"}}
        # Another key presenting this session id gets 404: its answer goes nowhere.
        r = http.post("/mcp", json={"jsonrpc": "2.0", "id": ev["id"], "result": accept}, headers=_h(other["secret"], sid))
        assert r.status_code == 404
        _answer(http, other["secret"], osid, ev["id"], accept)
        _answer(http, s, sid, "el_unknown", accept)
        _answer(http, s, None, ev["id"], accept)  # no session header
        time.sleep(0.2)
        rid = client.ctx.burns.list("all", key_id=k["key"]["id"])[0]["id"]
        assert client.ctx.burns.get(rid)["status"] == "pending" and not fake_burn
        assert client.ctx.sessions.open_count() == 1
        # Second burn_iso from this key while its form is open: refused, no new request.
        r = http.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name, "dry_run": False}, id_=7), headers=_h(s, sid))
        res = r.json()["result"]
        assert res["isError"] and "already open in your client" in res["content"][0]["text"]
        assert len(client.ctx.burns.list("all", key_id=k["key"]["id"])) == 1
        # A JSON-RPC error from the client counts as no answer.
        _answer(http, s, sid, ev["id"], error={"code": -32600, "message": "not supported"})
        reply, _ = form.final()
    finally:
        form.close()
    sc = reply["result"]["structuredContent"]
    assert sc["status"] == "pending" and sc["confirmation"] == "no_answer"


def test_problems_at_request_time_mean_no_form(client, live, http, iso):
    k = _new_key(client)
    s = k["secret"]
    sid, _ = _init(http, s)
    r = http.post("/mcp", json=_call("burn_iso", {"iso_id": iso.name, "dry_run": False}), headers=_h(s, sid))
    assert r.headers["content-type"].startswith("application/json")
    sc = r.json()["result"]["structuredContent"]
    assert sc["status"] == "pending" and "optical drive not available" in sc["problems"]
    assert sc["next_step"].startswith("Fix: optical drive not available. Then call burn_iso again")
    assert client.ctx.burns.get(sc["request_id"])["awaiting_agent"] is False
    assert client.get("/api/assistants/burn-requests").json()["pending_count"] == 1


def test_progress_token_keepalives(client, live, http, iso, drive_ok, fake_burn, monkeypatch):
    monkeypatch.setattr(mcp_session, "SSE_KEEPALIVE_S", 0.15)
    k = _new_key(client)
    s = k["secret"]
    sid, _ = _init(http, s)
    form = Form(live, s, sid, _call("burn_iso", {"iso_id": iso.name, "dry_run": False}, meta={"progressToken": "tok-1"}))
    try:
        ev = form.next()
        assert ev["method"] == "elicitation/create"
        prog = [form.next() for _ in range(3)]
        assert all(p["method"] == "notifications/progress" and p["params"]["progressToken"] == "tok-1" for p in prog)
        vals = [p["params"]["progress"] for p in prog]
        assert vals == sorted(vals) and len(set(vals)) == 3 and prog[0]["params"]["message"] == "Waiting for the user's answer"
        _answer(http, s, sid, ev["id"], {"action": "decline"})
        reply, _ = form.final()
    finally:
        form.close()
    assert reply["result"]["isError"] is True


def test_notifications_cancelled_from_client(client, live, http, iso, drive_ok, fake_burn):
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        r = http.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
                      headers=_h(s, sid))
        assert r.status_code == 202
        reply, _ = form.final()
    finally:
        form.close()
    assert reply["result"]["structuredContent"]["confirmation"] == "no_answer"


def test_delete_session_mid_form_counts_as_gone(client, live, http, iso, drive_ok, fake_burn):
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        assert http.delete("/mcp", headers=_h(s, sid)).status_code == 204
        reply, _ = form.final()
    finally:
        form.close()
    assert reply["result"]["structuredContent"]["confirmation"] == "no_answer"


# ───────────────────────── delete and cancel_job ─────────────────────────


@pytest.fixture()
def output_dir(client):
    out = client.server.OUTPUTS_DIR / f"20261213-000001_pytest-del-{time.time_ns()}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "meta.json").write_text(json.dumps({"name": "Doomed disc"}))
    yield out
    if out.exists():
        for p in out.iterdir():
            p.unlink()
        out.rmdir()


def test_delete_asks_in_form(client, live, http, output_dir):
    k = _new_key(client)
    s = k["secret"]
    sid, _ = _init(http, s)
    args = {"type": "output", "id": output_dir.name, "confirm": True}
    # decline -> not deleted
    form = Form(live, s, sid, _call("delete", args))
    try:
        ev = form.next()
        assert ev["params"]["message"].startswith(
            f'Permanently delete output "Doomed disc" ({output_dir.name})? This cannot be undone.\nRef ')
        assert ev["params"]["requestedSchema"]["properties"]["confirm"]["title"] == "Yes, delete it"
        _answer(http, s, sid, ev["id"], {"action": "decline"})
        reply, _ = form.final()
    finally:
        form.close()
    assert reply["result"]["isError"] and "Not deleted: the user declined" in reply["result"]["content"][0]["text"]
    assert output_dir.exists()
    e = _acts(client, tool="delete", key=k["key"]["id"])[0]
    assert e["result"] == "error" and e["destructive"] is False and "via" not in e
    # accept -> deleted, entry has via
    form = Form(live, s, sid, _call("delete", args, id_=2))
    try:
        ev = form.next()
        _answer(http, s, sid, ev["id"], {"action": "accept", "content": {"confirm": "approve"}})
        reply, _ = form.final()
    finally:
        form.close()
    assert reply["result"]["isError"] is False, reply
    assert not output_dir.exists()
    e = _acts(client, tool="delete", key=k["key"]["id"])[0]
    assert e["result"] == "ok" and e["destructive"] is True and e["via"] == "elicitation"


def test_batch_reset_names_the_batch_and_only_resets_that_one(client, live, http):
    srv = client.server
    codes = []
    for name in ("First pack", "Second pack"):
        res = client.post("/api/batches", data={"name": name, "total": "10"}).json()
        codes.append(res["active_id"])
        assert client.post("/api/batch", data={"action": "add_good"}).status_code == 200
    first, second = codes
    client.post("/api/batches/select", data={"batch_id": first})
    assert srv._load_batch()["id"] == first
    s = _new_key(client)["secret"]
    sid, _ = _init(http, s)

    def reset(id_, while_open=lambda: None):
        form = Form(live, s, sid, _call("delete", {"type": "batch_reset", "confirm": True}, id_=id_))
        try:
            ev = form.next()
            assert f'"First pack" ({first})' in ev["params"]["message"] and "1 good, 0 void" in ev["params"]["message"]
            while_open()
            _answer(http, s, sid, ev["id"], {"action": "accept", "content": {"confirm": "approve"}})
            return form.final()[0]["result"]
        finally:
            form.close()

    good = lambda: [srv._batch_by_id(c)["burned_good"] for c in codes]  # noqa: E731
    r = reset(1, lambda: client.post("/api/batches/select", data={"batch_id": second}))
    assert r["isError"] and "no longer the active batch" in r["content"][0]["text"] and good() == [1, 1]
    client.post("/api/batches/select", data={"batch_id": first})
    assert reset(2)["isError"] is False and good() == [0, 1]


def test_delete_without_elicitation_keeps_confirm_flag(client, output_dir):
    k = _new_key(client)
    s = k["secret"]
    no = client.post("/mcp", json=_call("delete", {"type": "output", "id": output_dir.name, "confirm": False}), headers=_h(s))
    assert no.json()["result"]["isError"] and output_dir.exists()
    yes = client.post("/mcp", json=_call("delete", {"type": "output", "id": output_dir.name, "confirm": True}), headers=_h(s))
    assert yes.headers["content-type"].startswith("application/json")
    assert yes.json()["result"]["isError"] is False and not output_dir.exists()
    assert "via" not in _acts(client, tool="delete", key=k["key"]["id"])[0]


def test_cancel_job_asks_only_for_running_drive_job(client, live, http):
    srv = client.server
    drive_job = srv.Job(id="pytestdrive1", kind="burn", title="Burn disc.iso", cmd=[], cwd="/", uses_drive=True, status="running")
    gen_job = srv.Job(id="pytestgen001", kind="generate", title="Generate", cmd=[], cwd="/", uses_drive=False, status="queued")
    srv.JOBS[drive_job.id] = drive_job
    srv.JOBS[gen_job.id] = gen_job
    try:
        k = _new_key(client)
        s = k["secret"]
        sid, _ = _init(http, s)
        form = Form(live, s, sid, _call("cancel_job", {"job_id": drive_job.id}))
        try:
            ev = form.next()
            assert ev["params"]["message"].startswith('Cancel the running burn job "Burn disc.iso"?')
            _answer(http, s, sid, ev["id"], {"action": "cancel"})
            reply, _ = form.final()
        finally:
            form.close()
        assert reply["result"]["isError"] and "Not cancelled: the user cancelled" in reply["result"]["content"][0]["text"]
        assert drive_job.status == "running"
        form = Form(live, s, sid, _call("cancel_job", {"job_id": drive_job.id}, id_=2))
        try:
            ev = form.next()
            _answer(http, s, sid, ev["id"], {"action": "accept", "content": {"confirm": "approve"}})
            reply, _ = form.final()
        finally:
            form.close()
        assert reply["result"]["isError"] is False and drive_job.status == "cancelled"
        assert _acts(client, tool="cancel_job", key=k["key"]["id"])[0]["via"] == "elicitation"
        r = http.post("/mcp", json=_call("cancel_job", {"job_id": gen_job.id}, id_=3), headers=_h(s, sid))
        assert r.headers["content-type"].startswith("application/json")
        assert r.json()["result"]["isError"] is False and gen_job.status == "cancelled"
    finally:
        srv.JOBS.pop(drive_job.id, None)
        srv.JOBS.pop(gen_job.id, None)


def test_a_client_without_forms_cannot_cancel_a_running_burn(client):
    srv = client.server
    job = srv.Job(id="pytestdrive2", kind="burn", title="Burn disc.iso", cmd=[], cwd="/", uses_drive=True, status="running")
    srv.JOBS[job.id] = job
    try:
        k = _new_key(client)
        s = k["secret"]
        plain, _ = _init(client, s, elicitation=False)
        forms, _ = _init(client, s)
        for headers, why in ((_h(s), "ask the owner to cancel it in HoloBurn"), (_h(s, plain), "ask the owner to cancel it in HoloBurn"),
                             (_h(s, forms, "application/json"), "accepts text/event-stream")):
            res = client.post("/mcp", json=_call("cancel_job", {"job_id": job.id}), headers=headers).json()["result"]
            assert res["isError"] and why in res["content"][0]["text"] and job.status == "running"
            assert _acts(client, tool="cancel_job", key=k["key"]["id"])[0]["destructive"] is False
    finally:
        srv.JOBS.pop(job.id, None)


def test_delete_is_refused_when_a_client_with_forms_sends_it_without_one(client, output_dir):
    s = _new_key(client)["secret"]
    sid, _ = _init(client, s)
    call = _call("delete", {"type": "output", "id": output_dir.name, "confirm": True})
    res = client.post("/mcp", json=call, headers=_h(s, sid, "application/json")).json()["result"]
    assert res["isError"] and "Not deleted" in res["content"][0]["text"] and output_dir.exists()


def test_delete_is_refused_when_too_many_forms_are_open(client, live, http, output_dir, monkeypatch):
    s = _new_key(client)["secret"]
    sid, _ = _init(http, s)

    async def busy(*a, **kw):
        raise mcp_session.ElicitUnavailable("too many forms are open")

    monkeypatch.setattr(mcp_session, "elicit", busy)
    res = http.post("/mcp", json=_call("delete", {"type": "output", "id": output_dir.name, "confirm": True}), headers=_h(s, sid))
    assert "too many confirmations are open" in res.text and output_dir.exists()


def test_iso_cleanup_form_names_the_discs_and_deletes_only_those(client, live, http, monkeypatch):
    srv = client.server
    rows = [{"id": f"out{i}", "name": f"Disc {i}", "size_bytes": 10**9, "cleanable": i != 3} for i in range(9)]
    monkeypatch.setattr(srv, "_iso_cleanup_scan", lambda *a, **kw: {"items": list(rows), "cleanable_count": 8, "cleanable_bytes": 8 * 10**9})
    got = {}

    async def clean(include_unburned=False, ids=""):
        got["ids"] = ids
        return {"deleted": []}

    monkeypatch.setattr(srv, "iso_cleanup_run", clean)
    s = _new_key(client)["secret"]
    sid, _ = _init(http, s)
    form = Form(live, s, sid, _call("delete", {"type": "isos", "confirm": True}))
    try:
        ev = form.next()
        text = ev["params"]["message"]
        assert "delete 8 ISO file(s)" in text and '"Disc 0"' in text and "and 2 more" in text and "Disc 3" not in text
        rows.append({"id": "late", "name": "Late", "size_bytes": 1, "cleanable": True})
        _answer(http, s, sid, ev["id"], {"action": "accept", "content": {"confirm": "approve"}})
        form.final()
    finally:
        form.close()
    assert got["ids"].split(",") == [f"out{i}" for i in range(9) if i != 3]
    rows.clear()
    res = http.post("/mcp", json=_call("delete", {"type": "isos", "confirm": True}, id_=2), headers=_h(s, sid))
    assert "Nothing to delete" in res.text


def test_delete_while_burn_form_open_is_refused(client, live, http, iso, drive_ok, fake_burn, output_dir):
    k, s, sid, form, ev = _open_burn_form(live, http, client, iso)
    try:
        holder = {}

        def run():
            with httpx.Client(base_url=live.url, timeout=30) as c:
                holder["r"] = c.post("/mcp", json=_call("delete", {"type": "output", "id": output_dir.name, "confirm": True}, id_=9),
                                     headers=_h(s, sid))

        t = threading.Thread(target=run)
        t.start()
        t.join(10)
        res = holder["r"].json()["result"]
        assert res["isError"] and "Another confirmation is open" in res["content"][0]["text"] and output_dir.exists()
        _answer(http, s, sid, ev["id"], {"action": "decline"})
        form.final()
    finally:
        form.close()
