"""Tests for the optional site password and Burn PIN (docs/specs/assistants.md §10.7).

Run inside the app image (needs the app's deps + pytest + httpx):
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q -p no:cacheprovider tests/test_site_auth.py
"""

import ast
import asyncio
import io
import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import site_auth  # noqa: E402
from live_server import LiveServer, sse_events  # noqa: E402
from site_auth import (  # noqa: E402
    AttemptLimiter, AuthError, Client, SiteAuth, SiteAuthStore, apply_reset_files, check_hash, make_hash,
)

PW = "correct horse battery"
PW2 = "another good password"
PIN = "482915"
PIN2 = "719346"


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def _fast_hashes(monkeypatch):
    monkeypatch.setattr(site_auth, "SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})


# ───────────────────────── unit: hashes and store ─────────────────────────


def test_hash_is_salted_scrypt_and_verifies(monkeypatch):
    a, b = make_hash(PW), make_hash(PW)
    assert a["algo"] == "scrypt" and a["salt"] != b["salt"] and a["hash"] != b["hash"]
    assert check_hash(PW, a) and check_hash(PW, b) and not check_hash(PW + " ", a) and not check_hash("", a)
    assert PW not in json.dumps(a)
    assert check_hash("café", make_hash("café"))  # the same text typed on another keyboard
    check_hash("\ud800", a)  # a lone surrogate is a wrong password, not a crash
    monkeypatch.undo()
    real = make_hash(PIN)  # the production cost works within OpenSSL's memory limit
    assert real["n"] * real["r"] * real["p"] >= 2 ** 15 * 8 * 3 and check_hash(PIN, real)


def test_store_persists_hashes_only_with_private_mode(tmp_path):
    p = tmp_path / "site_auth.json"
    st = SiteAuthStore(p)
    assert not st.site_set and not st.pin_set and not p.exists()  # off by default, and no file until it is used
    rec = make_hash(PW)
    st.set_record("site", rec, None)
    st.set_record("pin", make_hash(PIN), None)
    token = st.new_session(expected=rec)
    text = p.read_text()
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    for secret in (PW, PIN, token):
        assert secret not in text
    again = SiteAuthStore(p)  # a restart: the session survives
    assert again.site_set and again.pin_set and again.find_session([token]) and not again.find_session(["nope", ""])


@pytest.mark.parametrize("text", ["", "{", "[]", "{}", '{"version": 99}', '{"version": 1, "site": "x", "pin": null, "device_key": ""}'])
def test_unreadable_file_fails_closed(tmp_path, text):
    p = tmp_path / "site_auth.json"
    p.write_text(text)
    st = SiteAuthStore(p)
    assert st.corrupt and st.site_set and st.pin_set and st.pin_all_burns
    with pytest.raises(AuthError):
        st.set_record("site", None, None)
    (tmp_path / "reset-site-password").write_text("")
    assert apply_reset_files(st, tmp_path) == [] and p.read_text() == text  # never overwritten
    p.write_bytes(b"\xff\xfe\x00")
    assert SiteAuthStore(p).corrupt


def test_failed_save_changes_nothing(tmp_path, monkeypatch):
    st = SiteAuthStore(tmp_path / "site_auth.json")
    old = make_hash(PW)
    st.set_record("site", old, None)

    def full(*a):
        raise OSError("no space left")

    monkeypatch.setattr(site_auth, "_atomic_write_json", full)
    with pytest.raises(AuthError):
        st.set_record("site", None, old)
    assert st.site_set and st.record("site") is old
    token = st.new_session()  # logging in and out still works on a full disk
    h = st.find_session([token])
    assert h
    st.drop_sessions([token])
    assert not st.find_session([token])


def test_password_change_ends_sessions_and_concurrent_change_is_refused(tmp_path):
    clock = Clock()
    st = SiteAuthStore(tmp_path / "site_auth.json", clock=clock)
    r1, r2 = make_hash(PW), make_hash(PW2)
    st.set_record("site", r1, None)
    t = st.new_session()
    with pytest.raises(AuthError) as e:
        st.set_record("site", r2, None)  # decided on stale state
    assert e.value.status_code == 409
    st.set_record("site", r2, r1)
    assert not st.find_session([t])
    with pytest.raises(AuthError):
        st.new_session(expected=r1)  # a login with the old password that raced with the change
    t = st.new_session(expected=r2)
    clock.t += site_auth.SESSION_TTL_S - 1
    assert st.find_session([t])
    clock.t += 1
    assert not st.find_session([t])
    for _ in range(site_auth.SESSION_MAX + 5):
        clock.t += 1
        last = st.new_session()
    assert len(st._doc["sessions"]) == site_auth.SESSION_MAX and st.find_session([last])


def test_reset_files_clear_one_secret_each(tmp_path):
    p = tmp_path / "site_auth.json"
    st = SiteAuthStore(p)
    st.set_record("site", make_hash(PW), None)
    st.set_record("pin", make_hash(PIN), None)
    token = st.new_session()
    assert apply_reset_files(st, tmp_path) == []
    (tmp_path / "reset-burn-pin").write_text("")
    assert apply_reset_files(st, tmp_path) == ["pin"]
    assert st.site_set and not st.pin_set and st.find_session([token]) and not (tmp_path / "reset-burn-pin").exists()
    (tmp_path / "reset-site-password").write_text("")
    assert apply_reset_files(st, tmp_path) == ["site"]
    assert not SiteAuthStore(p).site_set and not st.find_session([token])
    (tmp_path / "reset-site-password").write_text("")  # nothing set: only tidied up
    assert apply_reset_files(st, tmp_path) == [] and not (tmp_path / "reset-site-password").exists()


# ───────────────────────── unit: limiter, client ─────────────────────────


def _limited(lim, device, peer):
    try:
        lim.begin(device, peer)
        return 0
    except AuthError as e:
        assert e.status_code == 429
        return int(e.headers["Retry-After"])


def test_limiter_backs_off_per_client_and_never_for_good():
    clock = Clock(0.0)
    lim = AttemptLimiter(max_lock_s=900, forget_s=6 * 3600, total=100, window_s=3600, clock=clock)
    assert [_limited(lim, None, "a") for _ in range(6)] == [0, 0, 0, 0, 0, 30]
    for _ in range(50):
        assert _limited(lim, None, "a") == 30  # refused attempts do not extend the wait
    assert _limited(lim, None, "b") == 0  # someone else is not affected
    waits = []
    for _ in range(8):
        clock.t += waits[-1] if waits else 30
        assert _limited(lim, None, "a") == 0
        waits.append(_limited(lim, None, "a"))
    assert waits == [60, 120, 240, 480, 900, 900, 900, 900]
    clock.t += 900
    lim.success(lim.begin(None, "a"))  # the right secret clears the count
    assert [_limited(lim, None, "a") for _ in range(6)] == [0, 0, 0, 0, 0, 30]


def test_limiter_total_for_strangers_spares_known_browsers():
    clock = Clock(0.0)
    lim = AttemptLimiter(max_lock_s=3600, forget_s=86400, total=30, window_s=6 * 3600, clock=clock)
    assert [_limited(lim, None, f"10.0.0.{i}") for i in range(30)] == [0] * 30  # a new address for every guess
    assert _limited(lim, None, "10.0.1.1") == 6 * 3600
    assert _limited(lim, "owner", "10.0.1.1") == 0  # the owner's browser, even from the attacker's address
    clock.t += 6 * 3600
    assert _limited(lim, None, "10.0.1.1") == 0
    t = AttemptLimiter(900, 900, total=2, window_s=900, clock=clock)
    for i in range(20):  # right answers do not use up the shared allowance
        t.success(t.begin(None, f"p{i}"))


def test_limiter_counts_before_checking_and_is_bounded():
    lim = AttemptLimiter(max_lock_s=900, forget_s=900, total=10 ** 6, window_s=900, clock=Clock(0.0))
    with ThreadPoolExecutor(16) as ex:  # parallel guesses: only FREE get through
        res = list(ex.map(lambda _: _limited(lim, None, "a"), range(200)))
    assert res.count(0) == AttemptLimiter.FREE
    for i in range(AttemptLimiter.BUCKETS_MAX + 50):
        _limited(lim, None, f"x{i}")
    assert len(lim._buckets) <= AttemptLimiter.BUCKETS_MAX


def test_device_cookie_cannot_be_forged_or_reused_for_the_other_secret(tmp_path):
    st = SiteAuthStore(tmp_path / "a.json")
    st.set_record("site", make_hash(PW), None)
    st.set_record("pin", make_hash(PIN), None)
    t = st.new_device("site", st.record("site"))
    assert st.device_id("site", [t]) == t.split(".")[0]
    assert st.device_id("pin", [t]) is None
    assert st.device_id("site", [t[:-1] + ("0" if t[-1] != "0" else "1"), "x", "", "é.é"]) is None
    other = SiteAuthStore(tmp_path / "b.json")
    other.set_record("site", st.record("site"), None)
    assert other.device_id("site", [t]) is None


def test_device_cookie_ends_when_the_secret_changes(tmp_path):
    st = SiteAuthStore(tmp_path / "a.json")
    st.set_record("site", make_hash(PW), None)
    st.set_record("pin", make_hash(PIN), None)
    old_site, old_pin = st.record("site"), st.record("pin")
    site, pin = st.new_device("site", old_site), st.new_device("pin", old_pin)
    st.set_pin_all_burns(False, old_pin)
    assert st.device_id("pin", [pin]) and st.device_id("site", [site])  # the same PIN: still known
    st.set_record("site", make_hash(PW), old_site)  # even to the same text
    assert st.device_id("site", [site]) is None and st.device_id("pin", [pin])
    st.set_record("pin", make_hash(PIN2), old_pin)
    assert st.device_id("pin", [pin]) is None
    # A login that was still being checked with the old secret does not make a cookie for the new one.
    assert st.device_id("pin", [st.new_device("pin", old_pin)]) is None
    st.clear("pin")
    assert st.device_id("pin", [pin]) is None


def _cl(scheme="http", client=("10.0.0.5", 1), **headers):
    return Client.from_scope({"scheme": scheme, "client": client,
                              "headers": [(k.replace("_", "-").encode(), v.encode("latin-1")) for k, v in headers.items()]})


def test_client_peer_https_and_cookies():
    assert _cl(client=("127.0.0.9", 1)).peer == _cl(client=("::1", 1)).peer == "loopback"
    assert _cl(client=("::ffff:10.0.0.5", 1)).peer == _cl().peer == "10.0.0.5"
    assert _cl(client=("2001:db8::1", 1)).peer == _cl(client=("2001:db8::ffff", 1)).peer
    assert _cl(client=None).peer == "unknown"
    assert _cl(x_forwarded_for="1.2.3.4").peer == "10.0.0.5"  # a client-made header does not change the bucket
    assert _cl(x_forwarded_proto="https").https and _cl(scheme="https").https and not _cl().https
    c = _cl(cookie="a=1; holoburn_session=x; junk; __Host-holoburn_session=y")
    assert c.cookie_values("holoburn_session") == ["y", "x"]


def test_same_origin(monkeypatch):
    monkeypatch.delenv("HOLOBURN_PUBLIC_URL", raising=False)
    assert _cl(host="h:8765").same_origin()  # curl
    assert _cl(host="h:8765", origin="http://h:8765").same_origin()
    assert _cl(host="h", origin="https://h").same_origin() and _cl(host="h:443", origin="https://h").same_origin()
    assert _cl(host="inner:1", x_forwarded_host="h.example", origin="https://h.example").same_origin()
    for bad in ("http://evil.example", "http://h:9999", "null", "http://h:8765.evil.example", "http://["):
        assert not _cl(host="h:8765", origin=bad).same_origin(), bad
    assert _cl(host="inner", origin="https://h", sec_fetch_site="same-origin").same_origin()
    assert not _cl(host="h", origin="http://h", sec_fetch_site="same-site").same_origin()
    assert not _cl(host="h", sec_fetch_site="cross-site").same_origin()
    monkeypatch.setenv("HOLOBURN_PUBLIC_URL", "https://pub.example/")
    assert _cl(host="inner", origin="https://pub.example").same_origin()


# ───────────────────────── app fixtures ─────────────────────────


@pytest.fixture(scope="module")
def app_client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        yield c
        _reset(server)


def _reset(server):
    auth = server.app.state.site_auth
    auth.store.path.unlink(missing_ok=True)
    auth.store.corrupt = False
    auth.store._doc = auth.store._blank()
    for lim in auth.limits.values():
        lim._buckets.clear()
        lim._strangers.clear()
    burns = server.app.state.assistants.burns
    burns._reqs.clear()
    burns._denied.clear()
    burns._last_create.clear()


@pytest.fixture()
def srv(app_client):
    _reset(app_client.server)
    yield app_client.server
    _reset(app_client.server)


@pytest.fixture()
def browser(srv):
    """browser(): a new client with its own cookies and no session."""
    from fastapi.testclient import TestClient

    return lambda **kw: TestClient(srv.app, follow_redirects=False, **kw)


@pytest.fixture()
def keys(srv):
    ctx = srv.app.state.assistants
    made = []

    def new(type_="rest", scope="full"):
        rec, secret = ctx.keys.create(f"sa-{type_}", "pytest", type_, scope)
        made.append(rec["id"])
        return secret

    yield new
    for kid in made:
        ctx.keys.revoke(kid)
        ctx.keys.delete(kid)


@pytest.fixture()
def owner(browser):
    """The owner's browser, with the site password set."""
    b = browser()
    assert b.post("/api/site-auth/password", json={"new": PW}).status_code == 200
    return b


@pytest.fixture()
def iso(srv):
    out = srv.OUTPUTS_DIR / f"20261213-000000_pytest-sa-{time.time_ns()}"
    out.mkdir(parents=True)
    (out / "disc.iso").write_bytes(b"\0" * 4096)
    (out / "meta.json").write_text(json.dumps({"name": "Pytest disc", "media_type": "dvd"}))
    (out / "project.json").write_text(json.dumps({"name": "p", "kind": "art2d", "mode": "art2d", "preset": "x", "params": {}}))
    yield out
    for p in out.iterdir():
        p.unlink()
    out.rmdir()


def _bearer(secret):
    return {"Authorization": f"Bearer {secret}"}


def _mcp(client, secret, name, args):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                    headers={**_bearer(secret), "Accept": "application/json, text/event-stream"})
    assert r.status_code == 200, r.text
    return r.json()["result"]


# ───────────────────────── off by default ─────────────────────────


def test_nothing_changes_while_both_are_off(srv, browser, keys):
    b = browser()
    r = b.get("/")
    assert r.status_code == 200 and "set-cookie" not in r.headers and r.headers["cache-control"] == "no-cache"
    r = b.get("/api/settings")
    assert r.status_code == 200 and "cache-control" not in r.headers
    assert b.get("/static/app.js").headers["cache-control"] == "no-cache"
    assert b.post("/api/settings", data={"burn_speed": "2"}, headers={"Origin": "http://testserver"}).status_code == 200
    assert b.get("/mcp").status_code == 405 and b.post("/mcp", json={}).status_code == 401
    assert b.get("/api/library", headers=_bearer(keys())).status_code == 200
    assert b.get("/api/library", headers=_bearer("hd_wrong")).status_code == 401
    assert b.get("/api/site-auth").json() == {"password_set": False, "pin_set": False, "pin_all_burns": True, "locked": False}
    assert b.get("/login").headers["location"] == "/"
    assert not srv.app.state.site_auth.store.path.exists()


# ───────────────────────── the route walk ─────────────────────────

# The only routes that may answer without a session or a key while a password is set.
ALLOWLIST = {("GET", "/login"), ("POST", "/api/site-auth/login"), ("GET", "/healthz"), ("HEAD", "/healthz")}


def _walk(routes, prefix=""):
    """Every (method, path template), including mounts and included routers. An unknown route type fails the test."""
    for r in routes:
        kind = type(r).__name__
        if kind == "_IncludedRouter":
            yield from _walk(r.original_router.routes, prefix + r.include_context.prefix)
        elif kind == "Mount":
            yield "GET", prefix + r.path + "/app.js"
        elif getattr(r, "methods", None):
            for m in sorted(r.methods):
                yield m, prefix + r.path
        else:
            raise AssertionError(f"unknown route type {kind}: teach this test (and the password gate) about it")


def test_every_route_is_refused_without_a_session(srv, owner, browser, monkeypatch):
    stranger = browser()
    jobs = len(srv.JOBS)
    routes = sorted(set(_walk(srv.app.routes)))
    assert len(routes) > 95 and ("GET", "/api/jobs/{job_id}/stream") in routes and ("POST", "/mcp") in routes
    assert ("POST", "/api/render-worker/config") in routes and ("GET", "/docs") in routes and ("GET", "/static/app.js") in routes
    assert {r for r in routes if r in ALLOWLIST} == ALLOWLIST == set(site_auth.PUBLIC_ROUTES)
    for method, template in routes:
        if (method, template) in ALLOWLIST:
            continue
        path = re.sub(r"\{[^}]+\}", "x", template)
        for headers in ({}, {"Cookie": "holoburn_session=forged; __Host-holoburn_session=forged"}, {"Authorization": "Basic eDp5"},
                        _bearer("hd_" + "A" * 43), {"Authorization": "Bearer\t" + "hd_" + "A" * 43}):
            r = stranger.request(method, path, headers=headers)
            assert r.status_code == 401, (method, path, headers, r.status_code)
            assert "www-authenticate" in r.headers and "set-cookie" not in r.headers
        # A browser navigation gets the login page instead of JSON, and still nothing else.
        r = stranger.request(method, path, headers={"Accept": "text/html"})
        if method == "GET" and path != "/mcp":
            assert r.status_code == 303 and r.headers["location"].startswith("/login") and not r.content
        else:
            assert r.status_code == 401
    assert len(srv.JOBS) == jobs
    # Unknown paths, odd spellings and methods do not slip through either.
    for method, path in (("GET", "/nope"), ("GET", "//api/library"), ("GET", "/login/"), ("GET", "/login/../api/library"), ("OPTIONS", "/api/library"),
                         ("POST", "/login"), ("GET", "/api/site-auth/login"), ("GET", "/%61pi/library"), ("GET", "/healthz/x"), ("PUT", "/api/burn")):
        assert stranger.request(method, path).status_code == 401, (method, path)


def test_websocket_is_refused(srv, owner, browser):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as e:
        with browser().websocket_connect("/api/anything"):
            pass
    assert e.value.code == 1008


def test_public_routes_give_nothing_away(srv, owner, browser):
    b = browser()
    assert b.get("/healthz").json() == {"ok": True} and b.head("/healthz").status_code == 200
    page = b.get("/login")
    assert page.status_code == 200 and "Log In" in page.text and "__" not in page.text
    assert not re.search(r'(src|href)="(?!data:)', page.text)  # self-contained: needs no file behind the login
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store"
    assert b.get("/api/outputs?x=1&y=/z", headers={"Accept": "text/html"}).headers["location"] == "/login?next=%2Fapi%2Foutputs%3Fx%3D1%26y%3D%2Fz"


# ───────────────────────── login and sessions ─────────────────────────


def test_login_cookie_and_logout(srv, owner, browser):
    b = browser()
    r = b.post("/api/site-auth/login", json={"password": "wrong password"})
    assert r.status_code == 403 and r.headers["x-holoburn-auth"] == "site_wrong" and "set-cookie" not in r.headers
    for bad in (None, [], {}, {"password": None}, {"password": 5}, {"password": ""}, {"password": "x" * 100_000}):
        assert b.post("/api/site-auth/login", json=bad).status_code in (400, 403, 413)
    srv.app.state.site_auth.limits["site"]._buckets.clear()
    r = b.post("/api/site-auth/login", json={"password": PW})
    assert r.status_code == 200 and PW not in r.text
    c = next(v for v in r.headers.get_list("set-cookie") if v.startswith("holoburn_session="))
    assert "HttpOnly" in c and "SameSite=Lax" in c and "Path=/" in c and "Secure" not in c and "Domain" not in c
    r = b.get("/api/settings")
    assert r.status_code == 200 and r.headers["cache-control"] == "private"
    assert b.get("/static/app.js").headers["cache-control"] == "private, no-cache"
    assert b.get("/login").headers["location"] == "/"
    token = b.cookies["holoburn_session"]
    assert b.post("/api/site-auth/logout").status_code == 200
    assert "holoburn_session" not in b.cookies
    assert browser(cookies={"holoburn_session": token}).get("/api/settings").status_code == 401  # ended on the server too
    assert owner.get("/api/settings").status_code == 200


def test_https_cookie_is_secure_and_host_bound(srv, owner, browser):
    b = browser(base_url="https://testserver")
    r = b.post("/api/site-auth/login", json={"password": PW})
    c = [v for v in r.headers.get_list("set-cookie")]
    assert len(c) == 2 and all(v.startswith("__Host-holoburn_") and v.endswith("; Secure") for v in c)
    assert b.get("/api/settings").status_code == 200
    # TLS ended at a proxy
    r = browser().post("/api/site-auth/login", json={"password": PW}, headers={"X-Forwarded-Proto": "https"})
    assert all("; Secure" in v for v in r.headers.get_list("set-cookie"))


def test_change_and_remove_password(srv, owner, browser):
    other = browser()
    assert other.post("/api/site-auth/login", json={"password": PW}).status_code == 200
    url = "/api/site-auth/password"
    assert owner.post(url, json={"new": PW2}).headers["x-holoburn-auth"] == "site_required"
    assert owner.post(url, json={"current": "nope nope", "new": PW2}).status_code == 403
    for bad in ("short", " " * 12, "x" * 201, None, 12345678):
        assert owner.post(url, json={"current": PW, "new": bad}).status_code == 400
    assert other.get("/api/settings").status_code == 200
    assert owner.post(url, json={"current": PW, "new": PW2}).status_code == 200
    assert owner.get("/api/settings").status_code == 200 and other.get("/api/settings").status_code == 401
    assert other.post("/api/site-auth/login", json={"password": PW}).status_code == 403
    assert owner.post(url + "/remove", json={}).status_code == 403
    assert owner.post(url + "/remove", json={"current": PW}).status_code == 403
    assert owner.post(url + "/remove", json={"current": PW2}).json()["password_set"] is False
    assert browser().get("/api/settings").status_code == 200  # open again


def test_session_survives_restart_and_expires(srv, owner):
    auth = srv.app.state.site_auth
    original = auth.store
    # Not monkeypatch: the autouse fixtures asking for it make it tear down after `srv`, so the `_reset` of `srv` would
    # clean the swapped-in store and the original (with the password and the session in it) would come back to later tests.
    try:
        auth.store = SiteAuthStore(original.path)
        assert owner.get("/api/settings").status_code == 200
        auth.store = SiteAuthStore(original.path, clock=lambda: time.time() + site_auth.SESSION_TTL_S + 5)
        assert owner.get("/api/settings").status_code == 401
    finally:
        auth.store = original


def test_cross_site_requests_are_refused(srv, owner, browser):
    evil = {"Origin": "http://evil.example"}
    assert owner.post("/api/settings", data={"burn_speed": "4"}, headers=evil).status_code == 403
    assert owner.delete("/api/projects/x", headers={"Sec-Fetch-Site": "same-site", "Origin": "http://other.testserver"}).status_code == 403
    assert owner.post("/api/settings", data={"burn_speed": "2"}, headers={"Origin": "http://testserver"}).status_code == 200
    assert owner.get("/api/settings", headers=evil).status_code == 200  # a read: the browser keeps the answer from the other site
    b = browser()
    assert b.post("/api/site-auth/login", json={"password": PW}, headers=evil).status_code == 403
    _reset(srv)  # setting the first password or PIN from another site is refused too
    assert b.post("/api/site-auth/password", json={"new": PW}, headers=evil).status_code == 403
    assert b.post("/api/site-auth/pin", json={"new": PIN}, headers=evil).status_code == 403
    # A form post from another page cannot carry JSON.
    assert b.post("/api/site-auth/pin", content=json.dumps({"new": PIN}), headers={"Content-Type": "text/plain"}).status_code in (400, 422)
    assert not srv.app.state.site_auth.store.pin_set


def test_cross_site_changes_are_refused_without_a_password(srv, browser, keys):
    b = browser()
    evil = [{"Origin": "https://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"},
            {"Origin": "http://testserver", "Sec-Fetch-Site": "same-site"}, {"Origin": "https://sketchfab.com"}]
    for h in evil:
        for method, path in (("POST", "/api/settings/lr-pair"), ("DELETE", "/api/library/nope"), ("PUT", "/api/projects/nope"),
                             ("POST", "/api/library/import/"), ("POST", "/api/projects/import")):
            r = b.request(method, path, headers=h)
            assert r.status_code == 403 and r.headers["x-holoburn-auth"] == "cross_site", (h, path)
        assert b.get("/api/library", headers=h).status_code == 200  # reading is the browser's own same-origin rule
    # HoloBurn's own page, and programs that send neither header.
    for h in ({}, {"Origin": "http://testserver"}, {"Sec-Fetch-Site": "same-origin", "Origin": "https://behind.a.proxy"}):
        assert b.delete("/api/library/nope", headers=h).status_code == 404, h
    # A key works from anywhere; one that is not valid does not help.
    rest = keys("rest")
    assert b.delete("/api/library/nope", headers={**_bearer(rest), "Origin": "https://evil.example"}).status_code == 404
    assert b.delete("/api/library/nope", headers={**_bearer("hb_nope"), "Origin": "https://evil.example"}).status_code == 403
    assert b.post("/mcp", json={}, headers={"Origin": "https://evil.example"}).status_code in (401, 403)


def test_userscript_imports_without_a_password(srv, browser):
    b = browser()

    def status(h):
        r = b.post("/api/library/import-url", json={"url": "ftp://x"}, headers=h)
        r2 = b.post("/api/library/import", headers=h)
        assert (r.status_code == 403) == (r2.status_code == 403)
        return r.status_code

    cross = {"Sec-Fetch-Site": "cross-site"}
    for h in ({"Origin": "https://sketchfab.com"}, {"Origin": "chrome-extension://abc", **cross}, {"Origin": "moz-extension://abc"},
              cross, {"Origin": "null", "X-HoloBurn-Userscript": "1.4.1", **cross}):
        assert status(h) == 400, h
    for h in ({"Origin": "https://evil.example", **cross}, {"Origin": "null"}, {"Origin": "https://sketchfab.com.evil.example"},
              {"Origin": "http://sketchfab.com"}):
        assert status(h) == 403, h
    # The header opens only the two routes, and a page cannot get leave to send it.
    h = {"Origin": "https://evil.example", "X-HoloBurn-Userscript": "1.4.1"}
    assert b.delete("/api/library/nope", headers=h).status_code == 403
    r = b.options("/api/library/import-url", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
                                                      "Access-Control-Request-Headers": "x-holoburn-userscript"})
    assert not any(k.startswith("access-control-") for k in r.headers)
    js = (ROOT / "app" / "static" / "holoburn-sketchfab.user.js").read_text(encoding="utf-8")
    assert '"X-HoloBurn-Userscript": SCRIPT_VERSION' in js


def test_unreadable_file_locks_the_site(srv, browser, keys, monkeypatch):
    monkeypatch.setattr(srv.app.state.site_auth.store, "corrupt", True)
    b = browser()
    assert b.get("/api/settings").status_code == 401 and 'data-locked="1"' in b.get("/login").text
    r = b.post("/api/site-auth/login", json={"password": PW})
    assert r.status_code == 503 and "site_auth.json" in r.json()["detail"]
    assert b.get("/api/library", headers=_bearer(keys())).status_code == 200  # keys have their own file


def test_rate_limit_spares_the_owner(srv, owner, browser):
    stranger = browser()
    codes = [stranger.post("/api/site-auth/login", json={"password": f"guess {i}"}).status_code for i in range(7)]
    assert codes == [403] * 5 + [429] * 2
    r = stranger.post("/api/site-auth/login", json={"password": PW})
    assert r.status_code == 429 and int(r.headers["retry-after"]) <= 30 and "Try again in" in r.json()["detail"]
    # Same address, but a browser that logged in before.
    owner.post("/api/site-auth/logout")
    assert owner.post("/api/site-auth/login", json={"password": PW}).status_code == 200


# ───────────────────────── keys ─────────────────────────


def test_keys_work_as_before_behind_the_password(srv, owner, browser, keys):
    b = browser()
    rest, ro, mcp = keys("rest"), keys("rest", "read"), keys("mcp")
    assert b.get("/api/library", headers=_bearer(rest)).status_code == 200
    assert b.get("/api/library", headers=_bearer(ro)).status_code == 200
    assert b.post("/api/settings/lr-pair", headers=_bearer(ro)).status_code == 403
    assert b.get("/api/library", headers=_bearer(mcp)).status_code == 403
    assert _mcp(b, mcp, "list_isos", {})["isError"] is False
    assert b.get("/mcp", headers=_bearer(mcp)).status_code == 405
    assert b.post("/mcp", json={}, headers=_bearer(rest)).status_code == 403
    assert owner.post("/mcp", json={}).status_code == 401  # a session is not a key
    # The userscript's two calls, from sketchfab.com with a Script key.
    h = {**_bearer(rest), "Origin": "https://sketchfab.com"}
    assert b.post("/api/library/import-url", json={"url": "ftp://x"}, headers=h).status_code == 400
    assert b.post("/api/library/import", headers=h).status_code in (400, 422)
    assert b.post("/api/library/import-url", json={"url": "ftp://x"}, headers={"Origin": "https://sketchfab.com"}).status_code == 401
    # A revoked key stops at the gate.
    ctx = srv.app.state.assistants
    ctx.keys.revoke(next(k["id"] for k in ctx.keys.list() if k["prefix"] == rest[:7]))
    assert b.get("/api/library", headers=_bearer(rest)).status_code == 401


def test_a_key_is_never_taken_for_the_web_ui(srv, owner, browser, keys):
    """A header the gate accepts must be handled as a key request, whatever its spelling."""
    b = browser()
    rest = keys("rest")
    for spelling in (f"Bearer {rest}", f"bearer {rest}", f"BEARER   {rest}", f"Bearer\t{rest}", f"Bearer \t{rest}", f"Basic {rest}", rest):
        for path in ("/api/settings", "/api/assistants", "/api/activity", "/api/backup/download", "/api/render-worker/config", "/api/site-auth"):
            assert b.get(path, headers={"Authorization": spelling}).status_code in (401, 403), (spelling, path)
    r = b.request("GET", "/api/settings", headers=[("Authorization", "Basic eDp5"), ("Authorization", f"Bearer {rest}")])
    assert r.status_code == 401


def test_keys_cannot_touch_the_password_or_pin(srv, browser, keys):
    b = browser()
    for secret in (keys("rest"), keys("mcp")):
        for method, path in _walk(srv.app.routes):
            if path.startswith("/api/site-auth"):
                r = b.request(method, path, json={"new": PIN, "password": PW}, headers=_bearer(secret))
                assert r.status_code == 403, (method, path)
    st = srv.app.state.site_auth.store
    assert not st.site_set and not st.pin_set
    tools = srv.app.state.assistants.mcp.tools
    assert not [t for t in tools if re.search(r"pin|passw|auth", t)]


# ───────────────────────── live streams ─────────────────────────


def test_open_log_stream_ends_with_the_session(srv, owner, browser):
    job = srv.Job(id="sa-stream", kind="t", title="t", cmd=[], cwd="/")
    job.status = "running"
    srv.JOBS[job.id] = job
    token = owner.cookies["holoburn_session"]
    other = browser()
    other.post("/api/site-auth/login", json={"password": PW})
    try:
        with LiveServer(srv.app) as live:
            assert httpx.get(f"{live.url}/api/jobs/{job.id}/stream").status_code == 401
            with httpx.stream("GET", f"{live.url}/api/jobs/{job.id}/stream", cookies={"holoburn_session": token}, timeout=10) as r:
                assert r.status_code == 200
                ev = sse_events(r)
                assert next(ev)["status"] == "running"
                def live_loop_emit(line):
                    # The queue learns its event loop when the stream first waits on it, which can be a moment after
                    # the client got the status event: emitting before that would reach nobody.
                    end = time.time() + 10
                    while time.time() < end:
                        q = next(iter(job._subscribers), None)
                        if q is not None and q._loop is not None:
                            q._loop.call_soon_threadsafe(job.emit, line)
                            return
                        time.sleep(0.01)
                    raise AssertionError("the stream never started waiting for lines")

                live_loop_emit("one")
                assert next(ev)["line"] == "one"
                assert other.post("/api/site-auth/password", json={"current": PW, "new": PW2}).status_code == 200
                live_loop_emit("secret after the change")
                assert list(ev) == []  # closed, and the line never left the server
    finally:
        srv.JOBS.pop(job.id, None)


# ───────────────────────── Burn PIN ─────────────────────────


def _burn(b, iso, **data):
    return b.post("/api/burn", data={"item_id": iso.name, **data})


def _past_the_pin(r):
    """No drive in the test container: a burn that passes every gate stops here."""
    return r.status_code == 400 and "not available" in r.json()["detail"]


def test_pin_set_change_remove(srv, browser):
    b = browser()
    url = "/api/site-auth/pin"
    for bad in ("123", "1234567890123", "12a4", "", " 4829", "4829\n", "٤٨٢٩", "1111", "1234", "987654", 4829, ["4829"]):
        assert b.post(url, json={"new": bad}).status_code == 400, bad
    assert b.post(url, json={"all_burns": False}).status_code == 400
    r = b.post(url, json={"new": PIN})
    assert r.json() == {"password_set": False, "pin_set": True, "pin_all_burns": True, "locked": False}
    assert b.post(url, json={"new": PIN2}).headers["x-holoburn-auth"] == "pin_required"
    assert b.post(url, json={"all_burns": False}).status_code == 403  # switching it off needs the PIN as well
    assert b.post(url, json={"all_burns": False, "current": PIN2}).status_code == 403
    assert b.post(url, json={"all_burns": "no", "current": PIN}).status_code == 400
    assert b.post(url, json={"all_burns": False, "current": PIN}).json()["pin_all_burns"] is False
    assert b.post(url, json={"new": PIN2, "current": PIN}).json() == {"password_set": False, "pin_set": True, "pin_all_burns": False, "locked": False}
    assert b.post(url + "/remove", json={}).status_code == 403
    assert b.post(url + "/remove", json={"current": PIN}).status_code == 403
    assert b.post(url + "/remove", json={"current": PIN2}).json()["pin_set"] is False
    assert b.post(url + "/remove", json={"current": PIN2}).status_code == 409


def test_burn_endpoint_enforces_the_pin(srv, browser, iso, keys):
    b = browser()
    assert _past_the_pin(_burn(b, iso))  # off: as before
    b.post("/api/site-auth/pin", json={"new": PIN})
    agent = browser()  # an agent with a shell, calling REST without its key
    r = _burn(agent, iso)
    assert r.status_code == 403 and r.headers["x-holoburn-auth"] == "pin_required"
    assert _burn(agent, iso, burn_pin="000001").headers["x-holoburn-auth"] == "pin_wrong"
    assert _burn(agent, iso, force_override="true").status_code == 403
    assert _burn(agent, iso, dummy="false", burn_pin="").status_code == 403
    assert agent.post("/api/burn", data={"item_id": "__calibration_random__"}).status_code == 403
    assert agent.post(f"/api/burn?burn_pin={PIN}", data={"item_id": iso.name}).status_code == 403  # never from the URL
    assert _past_the_pin(_burn(agent, iso, dummy="true"))  # laser off: free
    assert _past_the_pin(_burn(b, iso, burn_pin=PIN)) and _past_the_pin(_burn(b, iso, burn_pin=PIN, force_override="true"))
    # A key stays behind the approval even if it knows the PIN.
    assert _burn(agent.__class__(srv.app), iso).status_code == 403
    r = b.post("/api/burn", data={"item_id": iso.name, "burn_pin": PIN}, headers=_bearer(keys("rest")))
    assert r.status_code == 403 and "approval" in r.json()["detail"]
    b.post("/api/site-auth/pin", json={"all_burns": False, "current": PIN})
    assert _past_the_pin(_burn(agent, iso))


def test_approval_needs_the_pin(srv, browser, iso, keys, monkeypatch):
    b, agent = browser(), browser()
    b.post("/api/site-auth/pin", json={"new": PIN})
    b.post("/api/site-auth/pin", json={"all_burns": False, "current": PIN})  # approval needs it regardless
    k = keys("mcp")
    res = _mcp(agent, k, "burn_iso", {"iso_id": iso.name, "dry_run": False})["structuredContent"]
    assert res["status"] == "pending" and "Burn PIN" in res["next_step"]
    url = f"/api/assistants/burn-requests/{res['request_id']}/approve"
    burned = []

    async def fake_burn(item_id, speed=2, engine="growisofs", dummy=False, eject_after=True, force_override=False, burn_pin=""):
        from assistants import current_actor

        await srv.app.state.site_auth.guard_real_burn(current_actor.get(), burn_pin)
        burned.append(item_id)
        return {"id": "fakejob", "kind": "burn", "title": "t", "status": "queued", "returncode": None, "created_at": time.time(),
                "started_at": None, "finished_at": None, "meta": {}}

    monkeypatch.setattr(srv, "burn_iso", fake_burn)
    for body in (None, {}, {"pin": None}, {"pin": ""}, {"pin": 482915}, [PIN], {"burn_pin": PIN}):
        r = agent.post(url, json=body)
        assert r.status_code == 403 and r.headers["x-holoburn-auth"] == "pin_required", body
    assert agent.post(url, json={"pin": "999111"}).headers["x-holoburn-auth"] == "pin_wrong"
    assert agent.post(url, json={"pin": PIN}, headers=_bearer(keys("rest"))).status_code == 403
    st = srv.app.state.assistants.burns.get(res["request_id"])
    assert st["status"] == "pending" and not burned  # a wrong PIN does not cancel the request
    r = b.post(url, json={"pin": PIN})
    assert r.status_code == 200 and burned == [iso.name]
    assert agent.post(url, json={"pin": "999111"}).status_code == 409  # already decided: no attempt is spent


def test_pin_attempts_are_limited_across_endpoints(srv, browser, iso):
    b, agent = browser(), browser()
    b.post("/api/site-auth/pin", json={"new": PIN})
    for i in range(5):
        calls = (lambda p: _burn(agent, iso, burn_pin=p), lambda p: agent.post("/api/site-auth/pin/remove", json={"current": p}),
                 lambda p: agent.post("/api/site-auth/pin", json={"current": p, "new": PIN2}))
        assert calls[i % 3](f"90{i}241").status_code == 403
    assert _burn(agent, iso, burn_pin=PIN).status_code == 429  # even the right one now has to wait
    assert _past_the_pin(_burn(b, iso, burn_pin=PIN))  # the owner's browser is not affected


def test_agent_form_is_not_offered_and_cannot_approve_with_a_pin(srv, browser, iso, keys, monkeypatch):
    """burn_iso's confirmation form (elicitation) goes through the agent, so it never replaces the PIN."""
    import mcp_session

    async def drive():
        return {"device_present": True, "busy": False, "media_type": "DVD-R", "is_blank": True, "guardrail": {"status": "ok"}}

    monkeypatch.setattr(srv, "drive_info", drive)
    monkeypatch.setattr(mcp_session, "can_elicit", lambda: True)
    asked = []

    async def elicit(*a, **kw):
        asked.append(1)
        srv.app.state.site_auth.store.set_record("pin", make_hash(PIN), None)  # set while the form is open
        return mcp_session.ElicitResult("accept", {"confirm": "approve"})

    monkeypatch.setattr(mcp_session, "elicit", elicit)
    jobs = len(srv.JOBS)
    b, k = browser(), keys("mcp")
    res = _mcp(b, k, "burn_iso", {"iso_id": iso.name, "dry_run": False})["structuredContent"]
    assert asked == [1] and res["status"] == "pending" and "Burn PIN" in res["last_error"]
    ctx = srv.app.state.assistants
    assert ctx.burns.get(res["request_id"])["awaiting_agent"] is False  # now waiting in HoloBurn
    ctx.burns._last_create.clear()
    res = _mcp(b, k, "burn_iso", {"iso_id": iso.name, "dry_run": False})["structuredContent"]
    assert asked == [1] and res["status"] == "pending" and "confirmation" not in res  # no form this time
    assert len(srv.JOBS) == jobs


def test_guard_refuses_an_approved_actor_without_the_pin(srv, browser, iso):
    """Defence in depth: even an actor marked as approved does not burn unless its approver checked the PIN."""
    from assistants import Actor, current_actor
    from fastapi import HTTPException
    from mcp_server import call_endpoint

    browser().post("/api/site-auth/pin", json={"new": PIN})

    async def go(approved):
        token = current_actor.set(Actor(source="mcp", key={"id": "k"}, approved_burn=approved))
        try:
            await call_endpoint(srv.burn_iso, item_id=iso.name)
        except HTTPException as e:
            return e.status_code
        finally:
            current_actor.reset(token)

    assert asyncio.run(go({"iso_id": iso.name})) == 403
    assert asyncio.run(go({"iso_id": iso.name, "pin_ok": True})) == 400  # no drive


def test_every_drive_job_is_accounted_for():
    """A new route that starts a job on the drive must decide about the Burn PIN. These exist: the guarded burn and
    read-only measurements (the geometry one starts a DVD, a BD-R or a CD-in-rings job)."""
    tree = ast.parse((ROOT / "app" / "server.py").read_text(encoding="utf-8"))
    kinds = [n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "start_job"
             and not any(k.arg == "uses_drive" and getattr(k.value, "value", None) is False for k in n.keywords)]
    assert sorted(kinds) == ["burn", "calibrate-geo", "calibrate-geo", "calibrate-geo", "calibrate-timing"]
    burners = [p.name for p in (ROOT / "app").glob("*.py") if re.search(r'"growisofs",\s*\n?\s*"-|"cdrecord"', p.read_text(encoding="utf-8"))]
    assert burners == ["server.py"]


# ───────────────────────── leaks ─────────────────────────


def test_secrets_and_hashes_never_leave(srv, owner, iso, keys, capsys):
    owner.post("/api/site-auth/pin", json={"new": PIN})
    _burn(owner, iso, burn_pin="551177")
    _burn(owner, iso, burn_pin=PIN)
    rest, mcp = keys("rest"), keys("mcp")
    owner.get(f"/api/library?pin={PIN}&burn_pin={PIN}&password=xyzzy-in-a-url", headers=_bearer(rest))
    store = srv.app.state.site_auth.store
    needles = [PW, "xyzzy-in-a-url", PIN, "551177", owner.cookies["holoburn_session"], store._doc["device_key"]]
    needles += [store.record(k)[f] for k in ("site", "pin") for f in ("salt", "hash")] + list(store._doc["sessions"])
    proj = owner.post("/api/projects", json={"name": "leak", "kind": "art2d", "params": {}}).json()
    pid = (proj.get("project") or proj)["id"]
    texts = {}
    for path in ("/api/site-auth", "/api/settings", "/api/activity?limit=500", "/api/assistants", "/api/render-worker/config", "/api/jobs",
                 f"/api/projects/{pid}", "/login", "/"):
        texts[path] = owner.get(path).text
    for path in ("/api/backup/download", f"/api/projects/{pid}/export", f"/api/outputs/{iso.name}/export-project"):
        r = owner.get(path)
        assert r.status_code == 200, (path, r.text)
        names = []
        if r.content[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                names = z.namelist()
                texts[path] = "\n".join(z.read(n).decode("latin-1") for n in names)
        else:
            texts[path] = r.text
        assert not [n for n in names if "site_auth" in n]
    for what in ("settings", "status"):
        texts[f"mcp {what}"] = json.dumps(_mcp(owner, mcp, "lookup", {"what": what}))
    texts["activity.jsonl"] = "".join((srv.DATA_DIR / n).read_text() for n in ("activity.jsonl", "activity-keys.jsonl"))
    texts["settings.json"] = srv.SETTINGS_FILE.read_text() if srv.SETTINGS_FILE.exists() else ""
    out = capsys.readouterr()
    texts["stdout"] = out.out + out.err
    for where, text in texts.items():
        for n in needles:
            assert n not in text, (where, n)
    owner.delete(f"/api/projects/{pid}")
    tools = [a["tool"] for a in owner.get("/api/activity?limit=100").json()["items"]]
    assert {"site_auth.set_password", "site_auth.set_pin", "site_auth.wrong_pin"} <= set(tools)


def test_userscript_sends_the_key_only_to_holoburn(srv):
    js = (ROOT / "app" / "static" / "holoburn-sketchfab.user.js").read_text(encoding="utf-8")
    assert js.count("Authorization") == 1 and "function holoburnRequest" in js
    body = js[js.index("function holoburnRequest"):]
    body = body[: body.index("\n  }\n")]
    assert "${HOLOBURN_BASE}${path}" in body
    assert re.search(r'@version\s+(\S+)', js).group(1) in (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8").split("LATEST_USERSCRIPT_VERSION = ")[1][:10]
