"""Tests for approved burns (M4.5, docs/specs/assistants.md §10.3).

Run inside the app image (needs the app's deps + pytest + httpx):
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q -p no:cacheprovider tests/test_burn_requests.py
The container has no /dev/sr0, so a burn that passes every gate stops at "not available".
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

from assistants import (  # noqa: E402
    BURN_DENY_COOLDOWN_S,
    BURN_REQUEST_MIN_INTERVAL_S,
    BURN_REQUEST_KEEP_TERMINAL,
    BURN_REQUEST_TTL_S,
    ActivityLog,
    BurnRequestError,
    BurnRequestStore,
)


# ───────────────────────── unit: store ─────────────────────────


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _key(n):
    return {"id": f"key_{n}", "name": f"Key {n}", "prefix": f"hd_{n:0>4}"[:7]}


def _snap(iso_id="out1", **kw):
    s = {"iso_id": iso_id, "iso_name": f"{iso_id}.iso", "output_name": iso_id, "size_bytes": 2048, "media_type": "dvd",
         "speed": 4, "engine": "growisofs", "eject_after": True, "note": "please", "problems": [],
         "iso_path": f"/data/outputs/{iso_id}/{iso_id}.iso", "mtime_ns": 123}
    s.update(kw)
    return s


def test_store_create_supersede_and_public_shape():
    clock = Clock()
    st = BurnRequestStore(clock=clock)
    a = st.create(key=_key(1), source="mcp", snapshot=_snap())
    assert a["status"] == "pending" and a["id"].startswith("br_") and len(a["id"]) == 13
    assert a["expires_at"] - a["created_at"] == BURN_REQUEST_TTL_S
    assert a["key_display"] == "hd_0001…" and a["note"] == "please" and a["job_id"] is None
    for internal in ("iso_path", "mtime_ns", "seq"):
        assert internal not in a
    clock.t += BURN_REQUEST_MIN_INTERVAL_S
    b = st.create(key=_key(1), source="mcp", snapshot=_snap("out2"))
    assert st.get(a["id"])["status"] == "superseded"
    assert [r["id"] for r in st.list("pending")] == [b["id"]]
    assert st.pending_count() == 1
    assert {r["id"] for r in st.list("all")} == {a["id"], b["id"]}
    assert st.list("all", key_id="key_2") == []


def test_store_global_limit_of_five():
    clock = Clock()
    st = BurnRequestStore(clock=clock)
    for n in range(5):
        st.create(key=_key(n), source="mcp", snapshot=_snap())
    with pytest.raises(BurnRequestError) as e:
        st.create(key=_key(9), source="rest", snapshot=_snap())
    assert e.value.status == 429 and "5 burn requests are already waiting" in e.value.detail
    # A key that already has one may replace it (it supersedes its own).
    clock.t += BURN_REQUEST_MIN_INTERVAL_S
    st.create(key=_key(0), source="mcp", snapshot=_snap("other"))
    assert st.pending_count() == 5


def test_store_deny_cooldown():
    clock = Clock()
    st = BurnRequestStore(clock=clock)
    a = st.create(key=_key(1), source="mcp", snapshot=_snap())
    st.deny(a["id"], "not now")
    assert st.get(a["id"])["deny_reason"] == "not now"
    clock.t += 40
    with pytest.raises(BurnRequestError) as e:
        st.create(key=_key(1), source="mcp", snapshot=_snap())
    assert e.value.status == 409 and "denied this burn 40 s ago" in e.value.detail
    st.create(key=_key(2), source="mcp", snapshot=_snap())  # another key is not affected
    st.create(key=_key(1), source="mcp", snapshot=_snap("other-iso"))  # nor another ISO
    clock.t += BURN_DENY_COOLDOWN_S
    st.create(key=_key(1), source="mcp", snapshot=_snap())
    with pytest.raises(BurnRequestError) as e:
        st.deny(a["id"])
    assert e.value.status == 409


def test_store_per_key_rate_limit():
    clock = Clock()
    st = BurnRequestStore(clock=clock)
    a = st.create(key=_key(1), source="mcp", snapshot=_snap())
    clock.t += 10
    with pytest.raises(BurnRequestError) as e:
        st.create(key=_key(1), source="mcp", snapshot=_snap("other"))
    assert e.value.status == 429 and "Wait 20 s" in e.value.detail and "ask the user" in e.value.detail
    assert st.get(a["id"])["status"] == "pending"  # a refused request supersedes nothing
    st.create(key=_key(2), source="mcp", snapshot=_snap())  # other keys are not affected
    clock.t += BURN_REQUEST_MIN_INTERVAL_S - 10
    b = st.create(key=_key(1), source="mcp", snapshot=_snap("other"))
    assert st.get(a["id"])["status"] == "superseded" and st.get(b["id"])["status"] == "pending"


def test_store_lazy_expiry_logs_system_entry(tmp_path):
    clock = Clock()
    log = ActivityLog(tmp_path / "activity.jsonl")
    seen = []

    def on_expire(r):
        seen.append(r["id"])
        log.append(source="system", tool="burn_request.expire", key_id=r["key_id"], key_name=r["key_name"],
                   args={"request_id": r["id"]}, request_id=r["id"])

    st = BurnRequestStore(on_expire=on_expire, clock=clock)
    a = st.create(key=_key(1), source="mcp", snapshot=_snap())
    clock.t += BURN_REQUEST_TTL_S - 1
    assert st.pending_count() == 1 and not seen
    clock.t += 1
    assert st.pending_count() == 0 and seen == [a["id"]]
    assert st.get(a["id"])["status"] == "expired"
    st.list("all")  # already expired: not logged twice
    assert seen == [a["id"]]
    e = log.query(source="system")["items"]
    assert len(e) == 1 and e[0]["tool"] == "burn_request.expire" and e[0]["key_id"] == "key_1" and e[0]["request_id"] == a["id"]
    with pytest.raises(BurnRequestError) as err:
        st.begin_approve(a["id"])
    assert err.value.status == 409 and "expired" in err.value.detail


def test_store_prunes_terminal_requests():
    clock = Clock()
    st = BurnRequestStore(clock=clock)
    for i in range(BURN_REQUEST_KEEP_TERMINAL + 20):
        st.create(key=_key(1), source="mcp", snapshot=_snap(f"o{i}"))  # each supersedes the previous one
        clock.t += BURN_REQUEST_MIN_INTERVAL_S
    rows = st.list("all", 100)
    assert len(st._reqs) == BURN_REQUEST_KEEP_TERMINAL + 1  # 100 terminal + the pending one
    assert rows[0]["status"] == "pending"
    clock.t += 24 * 3600 + 1
    assert [r["status"] for r in st.list("all", 100)] == ["expired"]  # the pending one expired, old ones dropped


def test_store_approve_transitions():
    clock = Clock()
    st = BurnRequestStore(clock=clock)
    a = st.create(key=_key(1), source="mcp", snapshot=_snap())
    rec = st.begin_approve(a["id"])
    assert rec["status"] == "starting" and rec["iso_path"].endswith(".iso")
    with pytest.raises(BurnRequestError):
        st.begin_approve(a["id"])
    with pytest.raises(BurnRequestError):
        st.deny(a["id"])
    r = st.finish_retry(a["id"], "No disc detected")
    assert r["status"] == "pending" and r["last_error"] == "No disc detected"
    st.begin_approve(a["id"])
    r = st.finish_approved(a["id"], "job123")
    assert r["status"] == "approved" and r["job_id"] == "job123" and r["decided_at"]
    # A retry while the key asked again meanwhile supersedes instead of leaving two pending.
    b = st.create(key=_key(2), source="mcp", snapshot=_snap())
    st.begin_approve(b["id"])
    clock.t += BURN_REQUEST_MIN_INTERVAL_S
    c = st.create(key=_key(2), source="mcp", snapshot=_snap("newer"))
    assert st.finish_retry(b["id"], "busy")["status"] == "superseded"
    assert [r["id"] for r in st.list("pending", key_id="key_2")] == [c["id"]]
    with pytest.raises(BurnRequestError) as e:
        st.begin_approve("br_nope")
    assert e.value.status == 404


# ───────────────────────── integration: FastAPI app ─────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        c.ctx = server.app.state.assistants
        yield c


@pytest.fixture(autouse=True)
def _fresh_requests(request):
    """The app-wide store allows 5 pending requests in total: start each app test empty."""
    if "client" in request.fixturenames:
        c = request.getfixturevalue("client")
        c.ctx.burns._reqs.clear()
        c.ctx.burns._denied.clear()
        c.ctx.burns._last_create.clear()
    yield


@pytest.fixture()
def iso(client):
    srv = client.server
    out = srv.OUTPUTS_DIR / f"20261213-000000_pytest-br-{time.time_ns()}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "disc.iso").write_bytes(b"\0" * 4096)
    (out / "meta.json").write_text(json.dumps({"name": "Pytest disc", "library_item_name": "Teapot", "media_type": "dvd"}))
    (out / "preview-a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    yield out
    for p in out.iterdir():
        p.unlink()
    out.rmdir()


def _new_key(client, type_="mcp", name="br-test"):
    r = client.post("/api/assistants", json={"name": name, "where": "pytest", "type": type_})
    assert r.status_code == 201, r.text
    return r.json()


def _tool(client, secret, name, args):
    h = {"Authorization": f"Bearer {secret}", "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    r = client.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def _mcp_request(client, iso_dir, note="burn the teapot"):
    k = _new_key(client)
    res = _tool(client, k["secret"], "burn_iso", {"iso_id": iso_dir.name, "dry_run": False, "note": note})
    assert res["isError"] is False, res
    return k, res["structuredContent"]


def test_mcp_burn_iso_dry_run_request_and_simulate(client, iso):
    srv = client.server
    k = _new_key(client)
    s = k["secret"]
    dry = _tool(client, s, "burn_iso", {"iso_id": iso.name})
    sc = dry["structuredContent"]
    assert dry["isError"] is False and sc["dry_run"] is True and sc["approval_required"] is True
    assert "key_may_burn" not in sc and "approves it in HoloBurn" in sc["next_step"]
    assert "optical drive not available" in sc["problems"] and sc["ready"] is False
    assert _tool(client, s, "burn_iso", {"iso_id": iso.name, "simulate": True})["structuredContent"]["approval_required"] is False

    old = _tool(client, s, "burn_iso", {"iso_id": iso.name, "dry_run": False, "confirm": True})
    assert old["isError"] and "unknown argument 'confirm'" in old["content"][0]["text"]

    jobs_before = len(srv.JOBS)
    res = _tool(client, s, "burn_iso", {"iso_id": iso.name, "dry_run": False, "note": "for the shelf"})
    sc = res["structuredContent"]
    assert res["isError"] is False and sc["status"] == "pending" and sc["request_id"].startswith("br_")
    assert 0 < sc["expires_in_s"] <= BURN_REQUEST_TTL_S and "Poll burn_request_status" in sc["next_step"]
    assert len(srv.JOBS) == jobs_before  # nothing touched the drive
    pend = client.get("/api/assistants/burn-requests").json()
    assert pend["pending_count"] == 1 and pend["server_time"] > 0
    item = pend["items"][0]
    assert item["id"] == sc["request_id"] and item["note"] == "for the shelf" and item["key_id"] == k["key"]["id"]
    assert item["output_name"] == "Pytest disc" and item["library_item_name"] == "Teapot" and item["preview"] == "preview-a.png"
    assert item["iso_name"] == "disc.iso" and item["size_bytes"] == 4096 and item["source"] == "mcp"
    assert "iso_path" not in item and "mtime_ns" not in item
    act = client.get("/api/activity", params={"tool": "burn_iso", "limit": 1}).json()["items"][0]
    assert act["destructive"] is False and act["result"] == "ok"

    # simulate (laser-off) is not gated: it reaches the endpoint, which stops at the missing drive.
    sim = _tool(client, s, "burn_iso", {"iso_id": iso.name, "dry_run": False, "simulate": True})
    assert sim["isError"] and "not available" in sim["content"][0]["text"]

    missing = _tool(client, s, "burn_iso", {"iso_id": "nope", "dry_run": False})
    assert missing["isError"] and "not found" in missing["content"][0]["text"].lower()


def test_mcp_burn_request_status_is_per_key(client, iso):
    k1, r1 = _mcp_request(client, iso)
    k2, r2 = _mcp_request(client, iso)
    st = _tool(client, k1["secret"], "burn_request_status", {"request_id": r1["request_id"]})
    sc = st["structuredContent"]
    assert st["isError"] is False and sc["status"] == "pending" and sc["expires_in_s"] > 0 and "job" not in sc
    other = _tool(client, k1["secret"], "burn_request_status", {"request_id": r2["request_id"]})
    assert other["isError"] and "not found" in other["content"][0]["text"]
    lst = _tool(client, k1["secret"], "burn_request_status", {})["structuredContent"]["items"]
    assert [r["id"] for r in lst] == [r1["request_id"]]


def test_approve_without_drive_stays_pending(client, iso):
    k, r = _mcp_request(client, iso)
    rid = r["request_id"]
    res = client.post(f"/api/assistants/burn-requests/{rid}/approve", json={})
    assert res.status_code == 409
    body = res.json()
    # Passed the key gate in POST /api/burn (approved_burn) and stopped at the missing drive.
    assert "not available" in body["detail"] and body["request"]["status"] == "pending"
    assert body["request"]["last_error"] == body["detail"]
    act = client.get("/api/activity", params={"tool": "burn_request.approve", "limit": 1}).json()["items"][0]
    assert act["result"] == "error" and act["destructive"] is False and act["key_id"] == k["key"]["id"] and act["request_id"] == rid


def test_approve_starts_burn_with_approved_actor(client, iso, monkeypatch):
    from assistants import current_actor

    srv = client.server
    k, r = _mcp_request(client, iso)
    rid = r["request_id"]
    seen = {}

    async def fake_burn_iso(item_id, speed=2, engine="growisofs", dummy=False, eject_after=True, force_override=False):
        a = current_actor.get()
        seen.update(approved=a.approved_burn, key=a.key["id"], item_id=item_id, dummy=dummy, force=force_override)
        return {"id": "fakejob001", "kind": "burn", "title": "Burn disc.iso", "status": "queued", "returncode": None,
                "created_at": time.time(), "started_at": None, "finished_at": None, "meta": {"dummy": False}}

    monkeypatch.setattr(srv, "burn_iso", fake_burn_iso)
    res = client.post(f"/api/assistants/burn-requests/{rid}/approve", json={})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["request"]["status"] == "approved" and body["request"]["job_id"] == "fakejob001"
    assert body["job"]["job_id"] == "fakejob001"
    assert seen == {"approved": {"request_id": rid, "iso_id": iso.name}, "key": k["key"]["id"], "item_id": iso.name,
                    "dummy": False, "force": False}
    assert current_actor.get() is None  # reset after the call
    acts = client.get("/api/activity", params={"tool": "burn_request.approve", "limit": 5}).json()["items"]
    assert acts[0]["result"] == "ok" and acts[0]["destructive"] is True and acts[0]["key_id"] == k["key"]["id"]
    assert acts[0]["request_id"] == rid and acts[0]["job_id"] == "fakejob001" and acts[0]["source"] == "ui"
    again = client.post(f"/api/assistants/burn-requests/{rid}/approve", json={})
    assert again.status_code == 409 and "approved" in again.json()["detail"]
    st = _tool(client, k["secret"], "burn_request_status", {"request_id": rid})["structuredContent"]
    assert st["status"] == "approved" and st["job_id"] == "fakejob001"


def test_approve_refuses_revoked_key_changed_iso_and_busy_drive(client, iso, monkeypatch):
    srv = client.server
    # Straight in the key store: the approve handler checks the key itself, for a request that slipped through.
    k, r = _mcp_request(client, iso)
    client.ctx.keys.revoke(k["key"]["id"])
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and res.json()["request"]["status"] == "denied"
    assert res.json()["request"]["deny_reason"] == "key revoked"

    k, r = _mcp_request(client, iso)
    client.ctx.keys.update(k["key"]["id"], {"scope": "read"})
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and res.json()["request"]["status"] == "denied"
    assert res.json()["request"]["deny_reason"] == "key is Read Only now"

    k, r = _mcp_request(client, iso)
    st = (iso / "disc.iso").stat()
    os.utime(iso / "disc.iso", ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and res.json()["request"]["status"] == "denied"
    assert "ISO changed" in res.json()["request"]["deny_reason"]

    k, r = _mcp_request(client, iso)
    called = []

    async def fake_burn_iso(**kw):
        called.append(kw)
        return {"id": "x"}

    monkeypatch.setattr(srv, "burn_iso", fake_burn_iso)
    busy = srv.Job(id="busyjob001", kind="burn", title="other burn", cmd=[], cwd="/", uses_drive=True, status="running")
    monkeypatch.setitem(srv.JOBS, busy.id, busy)
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and "busy" in res.json()["detail"] and res.json()["request"]["status"] == "pending"
    assert called == []


@pytest.mark.parametrize("change, reason", [("revoke", "key revoked"), ("read", "key is Read Only now")])
def test_revoking_or_read_only_denies_open_requests(client, iso, change, reason):
    k, r = _mcp_request(client, iso)
    _, other = _mcp_request(client, iso)  # another key's request stays
    kid = k["key"]["id"]
    if change == "revoke":
        assert client.post(f"/api/assistants/{kid}/revoke").status_code == 200
    else:
        assert client.patch(f"/api/assistants/{kid}", json={"scope": "read"}).status_code == 200
    pending = client.get("/api/assistants/burn-requests").json()
    assert [p["id"] for p in pending["items"]] == [other["request_id"]]
    rec = client.ctx.burns.get(r["request_id"])
    assert (rec["status"], rec["deny_reason"]) == ("denied", reason)
    assert client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve").status_code == 409
    log = client.get("/api/activity", params={"key": kid, "tool": "burn_request.deny"}).json()["items"]
    assert log[0]["request_id"] == r["request_id"] and log[0]["args"]["reason"] == reason


def test_deny_is_logged_and_cools_down(client, iso):
    k, r = _mcp_request(client, iso)
    rid = r["request_id"]
    assert client.post(f"/api/assistants/burn-requests/{rid}/deny", json={"reason": "x" * 201}).status_code == 400
    res = client.post(f"/api/assistants/burn-requests/{rid}/deny", json={"reason": "wrong disc"})
    assert res.status_code == 200 and res.json()["request"]["status"] == "denied"
    assert res.json()["request"]["deny_reason"] == "wrong disc"
    assert client.post(f"/api/assistants/burn-requests/{rid}/deny").status_code == 409
    act = client.get("/api/activity", params={"tool": "burn_request.deny", "limit": 1}).json()["items"][0]
    assert act["key_id"] == k["key"]["id"] and act["args"]["reason"] == "wrong disc" and act["destructive"] is False
    again = _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name, "dry_run": False})
    assert again["isError"] and "denied this burn" in again["content"][0]["text"]
    assert client.get("/api/assistants/burn-requests", params={"status": "all"}).json()["items"][0]["id"] == rid
    assert client.get("/api/assistants/burn-requests", params={"status": "bogus"}).status_code == 400


def test_expiry_via_app_logs_system_entry(client, iso):
    k, r = _mcp_request(client, iso)
    store = client.ctx.burns
    real = store.clock
    try:
        store.clock = lambda: real() + BURN_REQUEST_TTL_S + 1
        assert client.get("/api/assistants/burn-requests").json()["pending_count"] == 0
    finally:
        store.clock = real
    e = client.get("/api/activity", params={"source": "system", "limit": 1}).json()["items"][0]
    assert e["tool"] == "burn_request.expire" and e["key_id"] == k["key"]["id"] and e["request_id"] == r["request_id"]
    st = _tool(client, k["secret"], "burn_request_status", {"request_id": r["request_id"]})["structuredContent"]
    assert st["status"] == "expired" and st["expires_in_s"] == 0


def test_rest_burn_gate_and_burn_requests(client, iso):
    rest = _new_key(client, "rest")
    h = {"Authorization": f"Bearer {rest['secret']}"}
    r = client.post("/api/burn", data={"item_id": iso.name, "dummy": "false"}, headers=h)
    assert r.status_code == 403 and "burn-requests" in r.json()["detail"]
    r = client.post("/api/burn", data={"item_id": iso.name, "dummy": "true", "force_override": "true"}, headers=h)
    assert r.status_code == 403 and "guardrail" in r.json()["detail"]
    r = client.post("/api/burn", data={"item_id": iso.name, "dummy": "true"}, headers=h)
    assert r.status_code == 400 and "not available" in r.json()["detail"]  # simulated burns stay free
    # The web UI (no key) is unchanged: it reaches the drive check.
    r = client.post("/api/burn", data={"item_id": iso.name, "dummy": "false"})
    assert r.status_code == 400 and "not available" in r.json()["detail"]

    assert client.post("/api/burn-requests", json={"iso_id": iso.name}).status_code == 401
    assert client.post("/api/burn-requests", json={"iso_id": iso.name, "confirm": True}, headers=h).status_code == 400
    assert client.post("/api/burn-requests", json={"iso_id": iso.name, "speed": 99}, headers=h).status_code == 400
    assert client.post("/api/burn-requests", json={"iso_id": "nope"}, headers=h).status_code == 404
    r = client.post("/api/burn-requests", json={"iso_id": iso.name, "speed": 4, "engine": "xorriso", "note": "rest"}, headers=h)
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["status"] == "pending" and req["source"] == "rest" and req["speed"] == 4 and req["engine"] == "xorriso"
    g = client.get(f"/api/burn-requests/{req['id']}", headers=h)
    assert g.status_code == 200 and g.json()["request"]["id"] == req["id"]
    assert client.get(f"/api/burn-requests/{req['id']}").status_code == 200  # the UI sees any
    other = _new_key(client, "rest")
    assert client.get(f"/api/burn-requests/{req['id']}", headers={"Authorization": f"Bearer {other['secret']}"}).status_code == 404
    for path in ("/api/assistants/burn-requests", f"/api/assistants/burn-requests/{req['id']}/approve"):
        assert client.request("GET" if path.endswith("requests") else "POST", path, headers=h).status_code == 403
    act = client.get("/api/activity", params={"tool": "POST /api/burn-requests", "limit": 1}).json()["items"][0]
    assert act["source"] == "rest" and act["destructive"] is False and act["key_id"] == rest["key"]["id"]


def test_global_limit_via_mcp(client, iso):
    for _ in range(5):
        _mcp_request(client, iso)
    k = _new_key(client)
    res = _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name, "dry_run": False})
    assert res["isError"] and "5 burn requests are already waiting" in res["content"][0]["text"]


def test_mcp_body_cap(client):
    k = _new_key(client)
    h = {"Authorization": f"Bearer {k['secret']}", "Content-Type": "application/json"}
    big = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":"' + b"a" * (12 * 1024 * 1024) + b'"}}'
    assert client.post("/mcp", content=big, headers=h).status_code == 413

    def chunks():  # no Content-Length: counted while reading
        yield b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":"'
        for _ in range(13):
            yield b"a" * (1024 * 1024)
        yield b'"}}'

    assert client.post("/mcp", content=chunks(), headers=h).status_code == 413
    ok = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=h)
    assert ok.status_code == 200 and ok.json()["result"] == {}


def test_approve_waits_for_a_drive_probe(client, iso, monkeypatch):
    """A short drive probe (HoloBurn's live check) holding DRIVE_LOCK must not fail the approval."""
    srv = client.server

    class ProbeLock:  # "held" until someone waits for it once, like a probe that then finishes
        waited = 0

        def locked(self):
            return self.waited == 0

        async def __aenter__(self):
            self.waited += 1

        async def __aexit__(self, *exc):
            return False

    async def fake_burn_iso(item_id, speed=2, engine="growisofs", dummy=False, eject_after=True, force_override=False):
        return {"id": "fakejob002", "status": "queued"}

    lock = ProbeLock()
    monkeypatch.setattr(srv, "DRIVE_LOCK", lock)
    monkeypatch.setattr(srv, "burn_iso", fake_burn_iso)
    k, r = _mcp_request(client, iso)
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 200, res.text
    assert lock.waited == 1 and res.json()["request"]["status"] == "approved"


def test_iso_writers_and_burns_exclude_each_other(client, iso, monkeypatch):
    """An ISO is never burned while a job writes it, and never written while a burn of it is queued/running."""
    srv = client.server
    monkeypatch.setattr(srv.drive_backend, "mock_mode", lambda: True)  # test burns are mock-drive only
    iso_file = iso / "disc.iso"
    k, r = _mcp_request(client, iso)
    called = []

    async def fake_burn_iso(**kw):
        called.append(kw)
        return {"id": "x"}

    # (a) A queued in-place Mixtape splice (as queued by `output apply_mixtape`) blocks approval and UI burns.
    splice = srv.Job(id="splice0001", kind="mixtape-splice", title="splice", cmd=[], cwd=str(iso), status="queued",
                     meta={"output_dir": iso.name, "iso": str(iso_file), "mixtape_splice": {}})
    monkeypatch.setitem(srv.JOBS, splice.id, splice)
    monkeypatch.setattr(srv, "burn_iso", fake_burn_iso)
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and "being written" in res.json()["detail"], res.text
    assert res.json()["request"]["status"] == "pending" and called == []
    monkeypatch.undo()  # real burn_iso again; splice removed
    monkeypatch.setattr(srv.drive_backend, "mock_mode", lambda: True)  # undo() reverted the mock switch too
    monkeypatch.setitem(srv.JOBS, splice.id, splice)
    res = client.post("/api/burn", data={"item_id": iso.name, "dummy": "true"})
    assert res.status_code == 409 and "splice0001" in res.json()["detail"]
    # A dry-run / request shows it as a problem.
    k2 = _new_key(client)
    dry = _tool(client, k2["secret"], "burn_iso", {"iso_id": iso.name})["structuredContent"]
    assert any("being written" in p for p in dry["problems"])
    # A job that only matches by output folder (a generator still building this output) counts too.
    splice.meta = {"output_dir": iso.name}
    assert srv._iso_busy_job(iso_file, burns=False) is splice
    splice.status = "done"
    assert srv._iso_busy_job(iso_file, burns=False) is None

    # (b) A queued burn stores the full ISO path; in-place writers then refuse.
    started = []

    def fake_start_job(kind, title, cmd, cwd, uses_drive=False, meta=None, py_task=None):
        j = srv.Job(id=f"burnjob{len(started):03d}", kind=kind, title=title, cmd=cmd, cwd=str(cwd), uses_drive=uses_drive, meta=meta or {})
        started.append(j)
        srv.JOBS[j.id] = j
        return j

    monkeypatch.setattr(srv, "DISC_DEVICE", "/dev/null")
    monkeypatch.setattr(srv, "start_job", fake_start_job)
    try:
        res = client.post("/api/burn", data={"item_id": iso.name, "dummy": "true"})
        assert res.status_code == 200, res.text
        burn = started[0]
        assert burn.meta["iso_path"] == str(iso_file) and burn.meta["iso"] == "disc.iso"
        res = client.post(f"/api/outputs/{iso.name}/apply-mixtape", data={"in_place": "true"})
        assert res.status_code == 409 and "burn job" in res.json()["detail"], res.text
        assert len(started) == 1
        burn.status = "cancelled"
        assert srv._iso_busy_job(iso_file, burns=True) is None
    finally:
        for j in started:
            srv.JOBS.pop(j.id, None)

    # calibrate-random refuses while random.iso is being burned, and its job blocks burning random.iso.
    rnd = srv.CALIB_DIR / "random.iso"
    burn = srv.Job(id="burncal001", kind="burn", title="b", cmd=[], cwd="/", uses_drive=True, status="running",
                   meta={"iso": "random.iso", "iso_path": str(rnd)})
    monkeypatch.setitem(srv.JOBS, burn.id, burn)
    res = client.post("/api/calibrate/random")
    assert res.status_code == 409 and "burncal001" in res.json()["detail"]
    gen = srv.Job(id="calrand001", kind="calibrate-random", title="g", cmd=[], cwd="/", status="running")
    monkeypatch.setitem(srv.JOBS, gen.id, gen)
    assert srv._iso_busy_job(rnd, burns=False) is gen
    assert srv._iso_busy_job(iso_file, burns=False) is None


def test_burn_request_rate_limit_via_mcp(client, iso):
    k, r = _mcp_request(client, iso)
    again = _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name, "dry_run": False})
    assert again["isError"] and "ask the user" in again["content"][0]["text"]
    st = _tool(client, k["secret"], "burn_request_status", {"request_id": r["request_id"]})["structuredContent"]
    assert st["status"] == "pending"


def test_mcp_big_bodies_take_a_slot(client, monkeypatch):
    import asyncio

    import assistants_api

    class FakeSem:
        def __init__(self, free):
            self.free, self.acquired, self.released = free, 0, 0

        async def acquire(self):
            if not self.free:
                await asyncio.sleep(3600)
            self.acquired += 1
            return True

        def release(self):
            self.released += 1

    k = _new_key(client)
    h = {"Authorization": f"Bearer {k['secret']}", "Content-Type": "application/json"}
    big = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":"' + b"a" * (2 * 1024 * 1024) + b'"}}'

    def chunked():
        for i in range(0, len(big), 256 * 1024):
            yield big[i:i + 256 * 1024]

    sem = FakeSem(True)
    monkeypatch.setattr(assistants_api, "_big_body_semaphore", lambda: sem)
    small = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=h)
    assert small.status_code == 200 and sem.acquired == 0  # small bodies never wait
    assert client.post("/mcp", content=big, headers=h).status_code == 200
    assert client.post("/mcp", content=chunked(), headers=h).status_code == 200  # no Content-Length: taken at 1 MiB
    assert sem.acquired == 2 and sem.released == 2

    full = FakeSem(False)
    monkeypatch.setattr(assistants_api, "_big_body_semaphore", lambda: full)
    monkeypatch.setattr(assistants_api, "MCP_BIG_BODY_WAIT_S", 0.2)
    r = client.post("/mcp", content=big, headers=h)
    assert r.status_code == 503 and r.headers.get("retry-after") == "5" and full.released == 0
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=h).status_code == 200


# ───────────────────────── default batch ─────────────────────────


def test_default_batch_is_neutral():
    import server

    b = server._normalize_batch(server._default_batch())
    assert b["id"] == "BATCH-1" == server.DEFAULT_BATCH_ID
    assert b["void_discs"] == 0 and b["burned_good"] == 0 and b["total"] == 50
    assert b["notes"] == "" and b["history"] == [] and b["in_drive"] is False


def test_stored_amber_batch_loads_unchanged():
    import server

    old = {"id": "AMBER-1", "name": "Mine", "total": 50, "void_discs": 2, "in_drive": True, "notes": "x"}
    b = server._normalize_batch(old)
    assert b["id"] == "AMBER-1" and b["void_discs"] == 2 and b["in_drive"] is True


# ───────────────────────── eject after a growisofs burn ─────────────────────────


@pytest.mark.parametrize(
    "cmd, flag, cancel, ejects",
    [
        (["true"], True, False, True),
        (["false"], True, False, False),
        (["true"], False, False, False),
        (["true"], True, True, False),
    ],
)
def test_eject_helper_only_after_successful_burn(monkeypatch, tmp_path, cmd, flag, cancel, ejects):
    import asyncio

    import server

    calls = []

    async def fake_tray(action):
        calls.append(action)
        return {"ok": True, "output": ""}

    monkeypatch.setattr(server, "_run_tray", fake_tray)
    monkeypatch.setattr(server, "_record_burn_in_batch", lambda job: None)

    async def go():
        job = server.start_job("burn", "t", cmd, tmp_path, uses_drive=True, meta={"eject_with_helper": flag})
        if cancel:
            job.status = "cancelled"
        for _ in range(100):
            if job.finished_at:
                break
            await asyncio.sleep(0.05)
        return job

    job = asyncio.run(go())
    assert calls == (["eject"] if ejects else [])


# ───────────────────────── mixtape staging ─────────────────────────


def test_the_first_mixtape_file_turns_the_mixtape_on_and_later_ones_leave_it():
    from fastapi.testclient import TestClient

    import server

    with TestClient(server.app) as c:
        r = c.post("/api/mixtape/staging/upload", files={"files": ("a.txt", b"hello")}, data={"folder": "auto"})
        assert r.status_code == 200, r.text
        assert r.json()["enabled"] is True
        assert c.post("/api/mixtape/staging/config", data={"enabled": "false"}).json()["enabled"] is False
        r = c.post("/api/mixtape/staging/upload", files={"files": ("b.txt", b"hello")}, data={"folder": "auto"})
        assert r.json()["enabled"] is False  # switched off by hand: it stays off
        assert c.delete("/api/mixtape/staging").json()["enabled"] is False


def test_cancelled_py_task_ends_cancelled(tmp_path):
    import asyncio

    import server

    # A running task that raises after the user cancelled must not end up "failed".
    async def run():
        def task(emit, cancel):
            while not cancel():
                time.sleep(0.01)
            raise RuntimeError("BD-R ISO generation cancelled")

        job = server.start_job("generate-test", "t", [], tmp_path, py_task=task)
        for _ in range(100):
            if job.status == "running":
                break
            await asyncio.sleep(0.02)
        job.status = "cancelled"
        for _ in range(100):
            if job.finished_at:
                break
            await asyncio.sleep(0.05)
        return job

    job = asyncio.run(run())
    assert job.status == "cancelled"


# ───────────────────────── rw_burn_approval: the owner's "no approval for a rewritable disc" setting ─────────────────────────


@pytest.fixture()
def rw_setting(client):
    """Set rw_burn_approval for one test and put the owner's value back."""
    old = client.get("/api/settings").json().get("rw_burn_approval")

    def put(value):
        assert client.post("/api/settings", data={"rw_burn_approval": value}).status_code == 200

    yield put
    put(old or "ask")


def _drive_with(client, monkeypatch, media, rewritable):
    async def fake_drive_info():
        return {"device_present": True, "busy": False, "media_type": media, "is_blank": not rewritable, "no_disc": False,
                "guardrail": {"status": "ok", "media_type": media, "is_rewritable": rewritable}}

    monkeypatch.setattr(client.server, "drive_info", fake_drive_info)


def _fake_burn(client, monkeypatch):
    calls = []

    async def fake_burn_iso(item_id, speed=2, engine="growisofs", dummy=False, eject_after=True, force_override=False):
        calls.append(item_id)
        return {"id": "rwjob001", "kind": "burn", "title": "Burn disc.iso", "status": "queued", "returncode": None,
                "created_at": time.time(), "started_at": None, "finished_at": None, "meta": {"dummy": dummy}}

    monkeypatch.setattr(client.server, "burn_iso", fake_burn_iso)
    return calls


def test_rw_burn_approval_defaults_to_ask_and_rejects_other_values(client, rw_setting):
    assert client.server.DEFAULT_SETTINGS["rw_burn_approval"] == "ask"
    assert client.get("/api/settings").json()["rw_burn_approval"] in ("ask", "never")
    rw_setting("never")
    assert client.get("/api/settings").json()["rw_burn_approval"] == "never"
    rw_setting("sometimes")  # not a mode: ignored
    assert client.get("/api/settings").json()["rw_burn_approval"] == "never"


def test_rw_burn_approval_never_auto_approves_a_rewritable_disc(client, iso, rw_setting, monkeypatch):
    rw_setting("never")
    _drive_with(client, monkeypatch, "DVD+RW", True)
    calls = _fake_burn(client, monkeypatch)
    k = _new_key(client)
    dry = _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name})["structuredContent"]
    assert dry["approval_required"] is False
    res = _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name, "dry_run": False})
    assert res["isError"] is False, res
    out = res["structuredContent"]
    assert out["status"] == "approved" and out["decided_via"] == "setting" and out["job"]["job_id"] == "rwjob001"
    assert calls == [iso.name]
    assert client.ctx.burns.get(out["request_id"])["status"] == "approved"


def test_rw_burn_approval_never_still_asks_for_a_write_once_disc(client, iso, rw_setting, monkeypatch):
    rw_setting("never")
    _drive_with(client, monkeypatch, "DVD-R", False)
    calls = _fake_burn(client, monkeypatch)
    k = _new_key(client)
    assert _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name})["structuredContent"]["approval_required"] is True
    out = _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name, "dry_run": False})["structuredContent"]
    assert out["status"] == "pending" and calls == []


def test_rw_burn_approval_ask_keeps_asking_for_a_rewritable_disc(client, iso, rw_setting, monkeypatch):
    rw_setting("ask")
    _drive_with(client, monkeypatch, "DVD+RW", True)
    calls = _fake_burn(client, monkeypatch)
    k = _new_key(client)
    out = _tool(client, k["secret"], "burn_iso", {"iso_id": iso.name, "dry_run": False})["structuredContent"]
    assert out["status"] == "pending" and calls == []


def test_agents_can_read_but_not_write_rw_burn_approval(client, rw_setting):
    rw_setting("ask")
    k = _new_key(client)
    st = _tool(client, k["secret"], "lookup", {"what": "settings"})["structuredContent"]
    assert st["rw_burn_approval"] == "ask"
    res = _tool(client, k["secret"], "update_settings", {"rw_burn_approval": "never"})
    assert res["isError"] is True and "unknown argument 'rw_burn_approval'" in json.dumps(res)
    assert client.get("/api/settings").json()["rw_burn_approval"] == "ask"
