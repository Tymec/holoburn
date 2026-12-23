"""Tests for the tray eject approval (docs/specs/assistants.md §10.2, §10.3).

An assistant's `drive_tray eject` creates a request of kind "eject" in the burn-request store; the user
confirms it in the agent's form or the owner approves it in HoloBurn. A keyed REST eject is refused.

Run inside the app image (needs the app's deps + pytest + httpx):
    python -m pytest -q -p no:cacheprovider tests/test_tray_approval.py
The container has no /dev/sr0 and no `eject`, so these tests replace `_require_drive` and `_run_tray`.
"""

import os
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

from assistants import BURN_DENY_COOLDOWN_S, BURN_REQUEST_MIN_INTERVAL_S, EJECT_ISO_ID, BurnRequestError, BurnRequestStore  # noqa: E402
from live_server import LiveServer  # noqa: E402
from test_mcp_elicitation import Form, _answer, _call, _h, _init  # noqa: E402

PLAIN = "application/json, text/event-stream"


# ───────────────────────── unit: store ─────────────────────────


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _key(n):
    return {"id": f"key_{n}", "name": f"Key {n}", "prefix": f"hd_{n:0>4}"[:7]}


def _burn_snap(iso_id="out1"):
    return {"iso_id": iso_id, "iso_name": f"{iso_id}.iso", "size_bytes": 1, "media_type": "dvd", "speed": 2,
            "engine": "growisofs", "eject_after": True, "iso_path": "/x.iso", "mtime_ns": 1}


def test_store_eject_kind_is_separate_from_burns():
    clock = Clock()
    st = BurnRequestStore(clock=clock)
    burn = st.create(key=_key(1), source="mcp", snapshot=_burn_snap())
    assert burn["kind"] == "burn" and burn["result"] is None
    ej = st.create(key=_key(1), source="mcp", snapshot={"iso_id": EJECT_ISO_ID}, kind="eject")
    # Neither kind supersedes the other, and the 30 s limit is per kind.
    assert ej["kind"] == "eject" and ej["iso_id"] == EJECT_ISO_ID and ej["status"] == "pending"
    assert st.get(burn["id"])["status"] == "pending"
    with pytest.raises(BurnRequestError) as e:
        st.create(key=_key(1), source="mcp", snapshot={}, kind="eject")
    assert e.value.status == 429 and "eject" in e.value.detail
    clock.t += BURN_REQUEST_MIN_INTERVAL_S
    ej2 = st.create(key=_key(1), source="mcp", snapshot={}, kind="eject")
    assert st.get(ej["id"])["status"] == "superseded" and st.get(burn["id"])["status"] == "pending"
    assert {r["kind"] for r in st.list("pending")} == {"burn", "eject"}
    # The deny cooldown of an eject does not block burns, and the other way round.
    st.deny(ej2["id"], "no")
    with pytest.raises(BurnRequestError) as e:
        clock.t += BURN_REQUEST_MIN_INTERVAL_S
        st.create(key=_key(1), source="mcp", snapshot={}, kind="eject")
    assert e.value.status == 409 and "eject" in e.value.detail
    clock.t += BURN_DENY_COOLDOWN_S


def test_store_finish_approved_keeps_the_result():
    st = BurnRequestStore(clock=Clock())
    r = st.create(key=_key(1), source="mcp", snapshot={}, kind="eject")
    st.begin_approve(r["id"])
    with pytest.raises(BurnRequestError):  # one use: a second approve is refused
        st.begin_approve(r["id"])
    done = st.finish_approved(r["id"], None, via="studio", result={"ok": True, "output": ""})
    assert done["status"] == "approved" and done["job_id"] is None and done["result"] == {"ok": True, "output": ""}


# ───────────────────────── integration ─────────────────────────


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


@pytest.fixture()
def http(live):
    with httpx.Client(base_url=live.url, timeout=30) as c:
        yield c


_KEYS: list = []


@pytest.fixture(autouse=True)
def _fresh(request):
    if "client" in request.fixturenames:
        c = request.getfixturevalue("client")
        for store_attr in ("_reqs", "_denied", "_last_create"):
            getattr(c.ctx.burns, store_attr).clear()
        c.ctx.sessions._sessions.clear()
        c.ctx.sessions._open.clear()
    yield
    if "client" in request.fixturenames:
        c = request.getfixturevalue("client")
        while _KEYS:
            kid = _KEYS.pop()
            c.post(f"/api/assistants/{kid}/revoke")
            c.delete(f"/api/assistants/{kid}")


@pytest.fixture()
def tray(client, monkeypatch):
    """A fake drive: `_require_drive` passes, `_run_tray` records the call instead of running `eject`."""
    srv = client.server
    calls: list = []
    seen: list = []

    async def fake_run_tray(action):
        from assistants import current_actor

        calls.append(action)
        a = current_actor.get()
        seen.append(a.approved_eject if a is not None else None)
        return {"ok": True, "output": ""}

    monkeypatch.setattr(srv, "_require_drive", lambda: None)
    monkeypatch.setattr(srv, "_run_tray", fake_run_tray)
    return type("Tray", (), {"calls": calls, "seen": seen})


def _new_key(client, type_="mcp", name="tray-test"):
    r = client.post("/api/assistants", json={"name": name, "where": "pytest", "type": type_})
    assert r.status_code == 201, r.text
    _KEYS.append(r.json()["key"]["id"])
    return r.json()


def _tool(client, secret, name, args, sid=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    r = client.post("/mcp", json=body, headers=_h(secret, sid, accept=PLAIN))
    assert r.status_code == 200, r.text
    return r.json()["result"]


def _eject_request(client):
    k = _new_key(client)
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})
    assert res["isError"] is False, res
    return k, res["structuredContent"]


def _acts(client, **params):
    return client.get("/api/activity", params={"limit": 50, **params}).json()["items"]


def test_eject_over_mcp_without_form_makes_a_request_and_close_stays_direct(client, tray):
    k, r = _eject_request(client)
    assert r["status"] == "pending" and r["request_id"].startswith("br_") and "approve the eject" in r["next_step"]
    assert tray.calls == []  # nothing ejected yet
    pend = client.get("/api/assistants/burn-requests").json()
    assert [(p["id"], p["kind"]) for p in pend["items"]] == [(r["request_id"], "eject")] and pend["pending_count"] == 1
    st = _tool(client, k["secret"], "burn_request_status", {"request_id": r["request_id"]})["structuredContent"]
    assert st["status"] == "pending" and st["kind"] == "eject"
    res = _tool(client, k["secret"], "drive_tray", {"action": "close"})
    assert res["isError"] is False and tray.calls == ["close"]
    assert client.get("/api/assistants/burn-requests").json()["pending_count"] == 1  # close made no request


def test_eject_is_refused_while_a_drive_job_runs_and_without_a_drive(client, tray, monkeypatch):
    srv = client.server
    k = _new_key(client)
    busy = srv.Job(id="traybusy001", kind="burn", title="Burn the teapot", cmd=[], cwd="/", uses_drive=True, status="running")
    monkeypatch.setitem(srv.JOBS, busy.id, busy)
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})
    text = res["content"][0]["text"]
    assert res["isError"] and "Not ejected" in text and "A burn is running (job traybusy001)" in text and "tray stays shut" in text
    assert client.get("/api/assistants/burn-requests").json()["items"] == [] and tray.calls == []
    srv.JOBS.pop(busy.id)

    def no_drive():
        raise srv.HTTPException(status_code=400, detail="Optical drive /dev/sr0 not available.")

    monkeypatch.setattr(srv, "_require_drive", no_drive)
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})
    assert res["isError"] and "not available" in res["content"][0]["text"] and tray.calls == []


def test_approve_in_holoburn_ejects_once_with_an_approved_actor(client, tray):
    from assistants import current_actor

    k, r = _eject_request(client)
    rid = r["request_id"]
    res = client.post(f"/api/assistants/burn-requests/{rid}/approve", json={})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["request"]["status"] == "approved" and body["request"]["kind"] == "eject" and body["result"]["ok"] is True
    assert tray.calls == ["eject"] and tray.seen == [{"request_id": rid}]
    assert current_actor.get() is None
    assert client.post(f"/api/assistants/burn-requests/{rid}/approve", json={}).status_code == 409  # one use
    assert tray.calls == ["eject"]
    st = _tool(client, k["secret"], "burn_request_status", {"request_id": rid})["structuredContent"]
    assert st["status"] == "approved" and st["result"]["ok"] is True
    e = _acts(client, tool="burn_request.approve")[0]
    assert e["result"] == "ok" and e["request_id"] == rid and e["source"] == "ui" and e["args"]["kind"] == "eject"


def test_approve_pin_is_not_needed_for_an_eject(client, tray, monkeypatch):
    k, r = _eject_request(client)
    monkeypatch.setattr(client.server.app.state.site_auth.store.__class__, "pin_set", property(lambda self: True))
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve", json={})
    assert res.status_code == 200, res.text
    assert tray.calls == ["eject"]


def test_approve_refuses_a_busy_drive_a_failed_eject_and_a_revoked_key(client, tray, monkeypatch):
    srv = client.server
    k, r = _eject_request(client)
    busy = srv.Job(id="traybusy002", kind="calibrate", title="Measure drive", cmd=[], cwd="/", uses_drive=True, status="running")
    monkeypatch.setitem(srv.JOBS, busy.id, busy)
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and "tray stays shut" in res.json()["detail"] and res.json()["request"]["status"] == "pending"
    assert tray.calls == []
    srv.JOBS.pop(busy.id)

    async def failing(action):
        tray.calls.append(action)
        return {"ok": False, "output": "eject: unable to eject"}

    monkeypatch.setattr(srv, "_run_tray", failing)
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and "unable to eject" in res.json()["detail"] and res.json()["request"]["status"] == "pending"

    # Straight in the key store: the approve handler checks the key itself, for a request that slipped through.
    client.server.app.state.assistants.keys.update(k["key"]["id"], {"scope": "read"})
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and res.json()["request"]["status"] == "denied"
    assert res.json()["request"]["deny_reason"] == "key is Read Only now"
    k, r = _eject_request(client)
    client.server.app.state.assistants.keys.revoke(k["key"]["id"])
    res = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve")
    assert res.status_code == 409 and res.json()["request"]["status"] == "denied"
    assert res.json()["request"]["deny_reason"] == "key revoked"
    assert tray.calls == ["eject"]  # only the failed attempt ever reached the tray


def test_deny_and_expiry_do_not_eject(client, tray):
    k, r = _eject_request(client)
    d = client.post(f"/api/assistants/burn-requests/{r['request_id']}/deny", json={"reason": "not now"})
    assert d.status_code == 200 and d.json()["request"]["status"] == "denied"
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})
    assert res["isError"] and "denied" in res["content"][0]["text"]
    k2, r2 = _eject_request(client)
    client.ctx.burns._reqs[r2["request_id"]]["expires_at"] = time.time() - 1
    assert client.post(f"/api/assistants/burn-requests/{r2['request_id']}/approve").status_code == 409
    assert tray.calls == []


def test_keyed_rest_eject_is_refused_and_the_ui_is_unchanged(client, tray):
    rest = _new_key(client, "rest")
    h = {"Authorization": f"Bearer {rest['secret']}"}
    r = client.post("/api/drive/eject", headers=h)
    assert r.status_code == 403 and "drive_tray" in r.json()["detail"] and "approval" in r.json()["detail"]
    mcp = _new_key(client)
    assert client.post("/api/drive/eject", headers={"Authorization": f"Bearer {mcp['secret']}"}).status_code == 403
    assert tray.calls == []
    assert client.post("/api/drive/close", headers=h).status_code == 200 and tray.calls == ["close"]  # close needs no approval
    assert client.post("/api/drive/eject").status_code == 200 and tray.calls == ["close", "eject"]  # the web UI
    assert tray.seen[-1] is None


# ───────────────────────── the agent's form ─────────────────────────


def _open_form(live, http, client, **init_kw):
    k = _new_key(client)
    s = k["secret"]
    sid, _ = _init(http, s, **init_kw)
    form = Form(live, s, sid, _call("drive_tray", {"action": "eject"}))
    assert "text/event-stream" in form.resp.headers["content-type"], form.resp.read()
    ev = form.next()
    assert ev["method"] == "elicitation/create"
    return k, s, sid, form, ev


def test_form_accept_ejects_and_logs_via(client, live, http, tray):
    k, s, sid, form, ev = _open_form(live, http, client)
    try:
        assert ev["params"]["message"].startswith("Eject the disc tray?\n")
        assert ev["params"]["requestedSchema"]["properties"]["confirm"]["title"] == "Yes, eject the tray"
        assert client.get("/api/assistants/burn-requests").json()["items"] == []  # hidden while the form is open
        _answer(http, s, sid, ev["id"], {"action": "accept", "content": {"confirm": "approve"}})
        reply, _ = form.final()
    finally:
        form.close()
    out = reply["result"]
    assert out["isError"] is False and out["structuredContent"]["status"] == "approved"
    assert out["structuredContent"]["decided_via"] == "elicitation" and tray.calls == ["eject"]
    e = _acts(client, tool="burn_request.approve")[0]
    assert e["via"] == "elicitation" and e["source"] == "mcp" and e["args"]["kind"] == "eject"


def test_form_decline_denies_and_dismiss_goes_to_holoburn(client, live, http, tray):
    k, s, sid, form, ev = _open_form(live, http, client)
    try:
        _answer(http, s, sid, ev["id"], {"action": "decline"})
        reply, _ = form.final()
    finally:
        form.close()
    assert reply["result"]["isError"] and "Not ejected: the user declined" in reply["result"]["content"][0]["text"]
    assert tray.calls == []
    assert [r["status"] for r in client.get("/api/assistants/burn-requests", params={"status": "all"}).json()["items"]] == ["denied"]

    # A dismissed form is no decision: the request waits in HoloBurn, where the owner can approve it.
    client.ctx.burns._reqs.clear()
    client.ctx.burns._denied.clear()
    client.ctx.burns._last_create.clear()
    k, s, sid, form, ev = _open_form(live, http, client)
    try:
        _answer(http, s, sid, ev["id"], {"action": "cancel"})
        reply, _ = form.final()
    finally:
        form.close()
    out = reply["result"]["structuredContent"]
    assert out["status"] == "pending" and out["confirmation"] == "dismissed" and tray.calls == []
    pend = client.get("/api/assistants/burn-requests").json()["items"]
    assert [p["id"] for p in pend] == [out["request_id"]]
    assert client.post(f"/api/assistants/burn-requests/{out['request_id']}/approve", json={}).status_code == 200
    assert tray.calls == ["eject"]


def test_client_without_forms_waits_for_holoburn(client, live, http, tray):
    k = _new_key(client)
    sid, _ = _init(http, k["secret"], elicitation=False)
    r = http.post("/mcp", json=_call("drive_tray", {"action": "eject"}), headers=_h(k["secret"], sid, accept=PLAIN))
    out = r.json()["result"]["structuredContent"]
    assert out["status"] == "pending" and tray.calls == []


# ───────────────────────── the approval rule follows the close test (M5.9) ─────────────────────────


def _close_works(client, state="works"):
    srv = client.server
    srv._tray_store().record(srv._tray_key(), "close", state, "" if state == "works" else "the tray stayed open")


def test_keyed_eject_runs_directly_once_close_is_verified(client, tray):
    k = _new_key(client)
    _close_works(client)
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})
    assert res["isError"] is False and tray.calls == ["eject"]
    assert "request_id" not in (res.get("structuredContent") or {}) and (res["structuredContent"].get("tray") or {}).get("eject_needs_approval") is False
    assert client.get("/api/assistants/burn-requests").json()["items"] == []  # no request was made
    rest = _new_key(client, "rest", "rest-key")
    assert client.post("/api/drive/eject", headers={"Authorization": f"Bearer {rest['secret']}"}).status_code == 200
    assert tray.calls == ["eject", "eject"]


def test_keyed_eject_still_asks_when_close_is_untested_failed_or_marked_unable(client, tray):
    srv = client.server
    k = _new_key(client)
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})  # untested
    assert res["isError"] is False and res["structuredContent"]["status"] == "pending" and tray.calls == []
    client.ctx.burns._reqs.clear()
    client.ctx.burns._last_create.clear()
    _close_works(client, "failed")
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})
    assert res["structuredContent"]["status"] == "pending" and tray.calls == []
    client.ctx.burns._reqs.clear()
    client.ctx.burns._last_create.clear()
    _close_works(client)  # works, but the owner marked the drive as unable to close
    srv._tray_store().set_manual(srv._tray_key(), True)
    res = _tool(client, k["secret"], "drive_tray", {"action": "eject"})
    assert res["structuredContent"]["status"] == "pending" and tray.calls == []
    rest = _new_key(client, "rest", "rest-key")
    assert client.post("/api/drive/eject", headers={"Authorization": f"Bearer {rest['secret']}"}).status_code == 403


@pytest.mark.parametrize("verified", [False, True])
def test_mcp_close_and_eject_name_the_job_while_a_burn_runs(client, tray, monkeypatch, verified):
    srv = client.server
    k = _new_key(client)
    if verified:
        _close_works(client)
    busy = srv.Job(id="traybusy003", kind="burn", title="Burn the teapot", cmd=[], cwd="/", uses_drive=True, status="running")
    monkeypatch.setitem(srv.JOBS, busy.id, busy)
    for action, word in (("close", "closed"), ("eject", "ejected")):
        res = _tool(client, k["secret"], "drive_tray", {"action": action})
        text = res["content"][0]["text"]
        assert res["isError"] and f"Not {word}" in text and "A burn is running (job traybusy003)" in text and "tray stays shut" in text
    assert client.get("/api/assistants/burn-requests").json()["items"] == [] and tray.calls == []
    # the keyed REST path says the same, with a 409
    rest = _new_key(client, "rest", "rest-key")
    for action in ("close", "eject"):
        r = client.post(f"/api/drive/{action}", headers={"Authorization": f"Bearer {rest['secret']}"})
        assert r.status_code in (403, 409) and (r.status_code == 409) == (action == "close" or verified)
    assert tray.calls == []


def test_drive_info_has_the_tray_summary(client, tray):
    k = _new_key(client)
    info = _tool(client, k["secret"], "drive_info", {"read_disc_id": False})["structuredContent"]
    assert info["tray"]["close"] in ("unknown", "reported_yes", "reported_no") and info["tray"]["eject_needs_approval"] is True
    _close_works(client)
    info = _tool(client, k["secret"], "drive_info", {"read_disc_id": False})["structuredContent"]
    assert info["tray"] == {"eject": "unknown", "close": "works", "close_unsupported_manual": False, "eject_needs_approval": False}
    client.server._tray_store().set_manual(client.server._tray_key(), True)
    tray_now = _tool(client, k["secret"], "drive_info", {"read_disc_id": False})["structuredContent"]["tray"]
    assert tray_now["close"] == "marked_unable" and tray_now["eject_needs_approval"] is True


def test_approve_result_and_the_tray_endpoint_carry_the_tray_summary(client, tray):
    k, r = _eject_request(client)
    body = client.post(f"/api/assistants/burn-requests/{r['request_id']}/approve", json={}).json()
    assert body["result"]["tray"]["eject_needs_approval"] is True and body["result"]["tray"]["close"] != "works"
    st = _tool(client, k["secret"], "burn_request_status", {"request_id": r["request_id"]})["structuredContent"]
    assert st["status"] == "approved"
    out = client.post("/api/drive/close").json()  # the web UI: the real endpoint adds the summary
    assert out["tray"]["eject_needs_approval"] is True and set(out["tray"]) >= {"eject", "close", "close_unsupported_manual"}
