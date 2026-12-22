"""The mock drive control API, scenario loader and MOCK banner (docs/specs/mock-drive.md, section 3.6-3.7, WP4).
The router is mounted on its own app over a MockBackend; the real `server.app` (a real install) must not have it.
Nothing here opens a device node, runs a drive tool or sends an ioctl. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_mock_api.py
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import drive_backend  # noqa: E402
import server  # noqa: E402
from assistants import Actor, current_actor  # noqa: E402
from mock_drive import api, profiles, scenario  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, default_state  # noqa: E402


@pytest.fixture()
def be(tmp_path, monkeypatch):
    backend = MockBackend(MockState(tmp_path / "mock" / "state.json", default_state(speed=200)))
    monkeypatch.setattr(drive_backend, "get_backend", lambda: backend)
    return backend


@pytest.fixture()
def client(be):
    app = FastAPI()

    @app.middleware("http")
    async def fake_key(request, call_next):  # what the real auth middleware does for a request with a key
        tok = current_actor.set(Actor(source="rest", key={"id": "k1", "name": "agent"}) if request.headers.get("x-test-key") else None)
        try:
            return await call_next(request)
        finally:
            current_actor.reset(tok)

    api.install(app, be)
    yield TestClient(app)
    scenario._cancel_timers()


def state(c):
    return c.get("/api/mock/state").json()


def test_state_lists_everything(client):
    v = state(client)
    assert v["state"]["drive"]["profile"] == "pioneer-bdr-ud03"
    assert len(v["disc_types"]) == 20 and set(v["profiles"]) == set(profiles.PROFILES)
    assert {s["name"] for s in v["scenarios"]} >= {"blank-dvd-r", "ud03-tray-fails"}
    assert "usb_disconnect" in v["faults"] and v["device"] == "mock:/dev/sr0" and v["present"] is True


def test_swap_profile_and_connect(client):
    assert client.post("/api/mock/drive", json={"profile": "lg-gh24nsd5"}).status_code == 200
    assert state(client)["state"]["drive"]["profile"] == "lg-gh24nsd5"
    v = client.post("/api/mock/drive", json={"connected": False}).json()
    assert v["present"] is False
    assert client.post("/api/mock/drive", json={"profile": "nope"}).status_code == 400
    assert client.post("/api/mock/drive", json={}).status_code == 400
    assert client.post("/api/mock/drive", json={"profile": "none"}).json()["present"] is False


def test_tray_by_hand_works_on_every_profile(client):
    for pid in profiles.PROFILES:
        client.post("/api/mock/drive", json={"profile": pid})
        assert client.post("/api/mock/tray", json={"action": "open"}).json()["state"]["drive"]["tray"] == "open"
        assert client.post("/api/mock/tray", json={"action": "push_in"}).json()["state"]["drive"]["tray"] == "closed"
    assert client.post("/api/mock/tray", json={"action": "spin"}).status_code == 400


def test_insert_and_remove_every_disc_type(client):
    client.post("/api/mock/tray", json={"action": "open"})
    client.post("/api/mock/disc", json={"remove": True})  # the default blank goes to the desk
    for tid in profiles.DISC_TYPES:
        assert client.post("/api/mock/tray", json={"action": "open"}).status_code == 200
        v = client.post("/api/mock/disc", json={"insert": {"type": tid}}).json()
        slot = v["state"]["drive"]["slot"]
        assert v["state"]["discs"][slot]["type"] == tid
        assert client.post("/api/mock/disc", json={"remove": True}).json()["state"]["drive"]["slot"] is None
    assert len(profiles.DISC_TYPES) == 20


def test_disc_rules(client):
    # the default disc sits in a closed tray: nothing goes in or out until the tray is open
    assert client.post("/api/mock/disc", json={"remove": True}).status_code == 409
    assert client.post("/api/mock/disc", json={"insert": {"type": "cd-r"}}).status_code == 409
    client.post("/api/mock/tray", json={"action": "open"})
    assert client.post("/api/mock/disc", json={"insert": {"type": "cd-r"}}).status_code == 409  # occupied
    assert client.post("/api/mock/disc", json={"insert": {"type": "no-such-disc"}}).status_code == 400
    client.post("/api/mock/disc", json={"remove": True})
    assert client.post("/api/mock/disc", json={"remove": True}).status_code == 409
    # a desk disc, then into the tray; overrides apply; flip state; discard
    v = client.post("/api/mock/disc", json={"insert": {"type": "dvd-r-cmc", "desk": True, "id": "x1", "label": "mine"}}).json()
    assert v["state"]["discs"]["x1"]["label"] == "mine" and v["state"]["drive"]["slot"] is None
    assert client.post("/api/mock/disc", json={"insert": {"type": "dvd-r", "desk": True, "id": "x1"}}).status_code == 409
    v = client.post("/api/mock/disc", json={"insert_id": "x1"}).json()
    assert v["state"]["drive"]["slot"] == "x1"
    v = client.post("/api/mock/disc", json={"flip_state": "finalized"}).json()
    assert v["state"]["discs"]["x1"]["state"] == "finalized" and v["state"]["discs"]["x1"]["written_sectors"] > 0
    assert client.post("/api/mock/disc", json={"flip_state": "burnt"}).status_code == 400
    assert client.post("/api/mock/disc", json={"discard": "x1"}).status_code == 409  # in the tray
    client.post("/api/mock/disc", json={"remove": True})
    assert "x1" not in client.post("/api/mock/disc", json={"discard": "x1"}).json()["state"]["discs"]
    assert client.post("/api/mock/disc", json={"insert_id": "gone"}).status_code == 404
    assert client.post("/api/mock/disc", json={}).status_code == 400


def test_faults_arm_and_clear(client):
    v = client.post("/api/mock/fault", json={"name": "usb_disconnect", "args": {"at": 63}, "once": False}).json()
    assert v["state"]["faults"]["usb_disconnect"] == {"args": {"at": 63}, "once": False}
    client.post("/api/mock/fault", json={"name": "no_media"})
    assert state(client)["state"]["faults"]["no_media"]["once"] is True
    assert "no_media" not in client.delete("/api/mock/fault/no_media").json()["state"]["faults"]
    assert client.delete("/api/mock/fault/bogus").status_code == 404
    assert client.post("/api/mock/fault", json={"name": "bogus"}).status_code == 400
    assert client.delete("/api/mock/fault").json()["state"]["faults"] == {}


def test_speed(client):
    assert client.post("/api/mock/speed", json={"speed": 5}).json()["state"]["speed"] == 5
    for bad in (0, 201, "fast", None, True):
        assert client.post("/api/mock/speed", json={"speed": bad}).status_code == 400
    assert state(client)["state"]["speed"] == 5


def test_reset_and_events(client):
    client.post("/api/mock/drive", json={"profile": "flaky-usb"})
    client.post("/api/mock/fault", json={"name": "stall"})
    ev = client.get("/api/mock/events").json()["events"]
    assert any("flaky-usb" in e["text"] for e in ev) and all(e["source"] == "api" for e in ev)
    v = client.post("/api/mock/reset").json()
    assert v["state"]["drive"]["profile"] == "pioneer-bdr-ud03" and v["state"]["faults"] == {}


def test_load_shipped_scenarios(client):
    v = client.post("/api/mock/scenario", json={"name": "blank-dvd-r"}).json()
    s = v["state"]
    assert v["scenario"] == "blank-dvd-r" and s["drive"]["slot"] == "d1" and set(s["discs"]) == {"d1", "d2"}
    assert s["discs"]["d1"]["state"] == "blank" and s["drive"]["tray"] == "closed"
    v = client.post("/api/mock/scenario", json={"name": "ud03-tray-fails"}).json()
    assert v["state"]["drive"]["tray"] == "open" and v["state"]["drive"]["profile"] == "pioneer-bdr-ud03"
    assert client.post("/api/mock/scenario", json={"name": "no-such"}).status_code == 404
    assert client.post("/api/mock/scenario", json={"name": "../etc/passwd"}).status_code == 400


def test_scenario_body_validation(client):
    bad = [
        {"drive": {"profile": "nope"}, "x": 1},
        {"desk": [{"id": "a", "type": "nope"}]},
        {"desk": [{"id": "a", "type": "dvd-r"}], "slot": "b"},
        {"faults": [{"name": "nope"}]},
        {"script": [{"after_s": -1, "do": "tray"}]},
        {"speed": 999},
    ]
    for body in bad:
        assert client.post("/api/mock/scenario", json=body).status_code == 422, body


def test_scenario_round_trip_and_save(client, be):
    body = {"name": "mine", "description": "d", "speed": 7, "drive": {"profile": "lg-gh24nsd5", "tray": "open"},
            "desk": [{"id": "a", "type": "bd-r-htl", "label": "Mine"}, {"id": "b", "type": "written-foreign"}],
            "slot": "a", "faults": [{"name": "slow_burn", "args": {"x": 3}, "once": False}]}
    v = client.post("/api/mock/scenario", json=body).json()
    assert v["scenario"] == "mine" and v["state"]["speed"] == 7 and v["state"]["faults"]["slow_burn"]["args"] == {"x": 3}
    assert v["state"]["discs"]["a"]["label"] == "Mine" and v["state"]["discs"]["b"]["state"] == "finalized"
    saved = client.post("/api/mock/scenario/save", json={"name": "my-scn"}).json()
    assert saved["saved"] == "my-scn.json"
    path = be.state.path.parent / "scenarios" / "my-scn.json"
    assert json.loads(path.read_text())["slot"] == "a"
    client.post("/api/mock/reset")
    assert state(client)["state"]["drive"]["profile"] == "pioneer-bdr-ud03"
    v = client.post("/api/mock/scenario", json={"name": "my-scn"}).json()
    s = v["state"]
    assert (s["speed"], s["drive"]["profile"], s["drive"]["tray"], s["drive"]["slot"]) == (7, "lg-gh24nsd5", "open", "a")
    assert s["discs"]["a"]["label"] == "Mine" and s["faults"]["slow_burn"]["once"] is False
    assert {x["name"]: x["source"] for x in v["scenarios"]}["my-scn"] == "saved"
    assert client.post("/api/mock/scenario/save", json={"name": "Bad Name"}).status_code == 400
    assert client.get("/api/mock/scenario/export?name=zz").json()["name"] == "zz"


def test_scenario_adds_a_profile_and_script_runs(client):
    import threading
    body = {"name": "scripted", "profiles": {"my-drive": {"based_on": "lg-gh24nsd5", "label": "Mine"}},
            "drive": {"profile": "my-drive", "tray": "closed"},
            "script": [{"after_s": 0.05, "do": "tray", "args": {"action": "open"}},
                       {"after_s": 0.06, "do": "disc", "args": {"insert": {"type": "cd-r"}}}]}
    try:
        client.post("/api/mock/scenario", json=body)
        assert state(client)["state"]["drive"]["profile"] == "my-drive"
        # The script runs on its own thread: a loaded CI runner can take seconds, so wait on a generous deadline.
        pause, deadline = threading.Event(), time.monotonic() + 30
        while True:
            s = state(client)["state"]
            if s["drive"]["slot"] or time.monotonic() > deadline:
                break
            pause.wait(0.05)
        assert s["drive"]["slot"], "the scenario script did not insert the disc within 30 s"
        assert s["drive"]["tray"] == "open" and s["discs"][s["drive"]["slot"]]["type"] == "cd-r"
        assert any(e["source"] == "scenario" for e in s["events"])
    finally:
        profiles.PROFILES.pop("my-drive", None)


def test_script_steps_never_swap(client, monkeypatch):
    done, real = [], scenario._run_step

    def slow_first(state, step):
        time.sleep(0.1 if step["do"] == "tray" else 0)  # the first step is late: the second still waits for it
        real(state, step)
        done.append(step["do"])

    monkeypatch.setattr(scenario, "_run_step", slow_first)
    client.post("/api/mock/scenario", json={"name": "order", "drive": {"profile": "lg-gh24nsd5", "tray": "closed"}, "script": [
        {"after_s": 0.02, "do": "disc", "args": {"insert": {"type": "cd-r"}}},
        {"after_s": 0.01, "do": "tray", "args": {"action": "open"}}]})
    deadline = time.monotonic() + 30
    while len(done) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert done == ["tray", "disc"] and state(client)["state"]["drive"]["slot"]


def test_start_up_scenario_from_env(be, monkeypatch):
    monkeypatch.setenv(api.SCENARIO_ENV, "ud03-tray-fails")
    api.install(FastAPI(), be)
    assert be.state.snapshot()["drive"]["tray"] == "open"
    monkeypatch.setenv(api.SCENARIO_ENV, "nope")
    with pytest.raises(SystemExit):
        api.install(FastAPI(), be)


def test_keys_get_403_everywhere(client):
    hdr = {"x-test-key": "1"}
    for method, url, body in [("get", "/api/mock/state", None), ("post", "/api/mock/drive", {"profile": "lg-gh24nsd5"}),
                              ("post", "/api/mock/tray", {"action": "open"}), ("post", "/api/mock/disc", {"remove": True}),
                              ("post", "/api/mock/fault", {"name": "stall"}), ("delete", "/api/mock/fault/stall", None),
                              ("delete", "/api/mock/fault", None), ("post", "/api/mock/speed", {"speed": 5}),
                              ("post", "/api/mock/reset", None), ("post", "/api/mock/scenario", {"name": "blank-dvd-r"}),
                              ("post", "/api/mock/scenario/save", {"name": "x"}), ("get", "/api/mock/scenario/export", None),
                              ("get", "/api/mock/events", None), ("get", "/api/mock/scenarios", None), ("get", "/mock", None)]:
        kw = {"json": body} if body is not None else {}
        r = getattr(client, method)(url, headers=hdr, **kw)
        assert r.status_code == 403, (method, url, r.status_code)
    s = state(client)["state"]
    assert s["drive"]["profile"] == "pioneer-bdr-ud03" and s["faults"] == {} and s["speed"] == 200  # nothing changed


def test_not_mock_means_404(be, monkeypatch):
    # (1) the real app, a real install: no such routes
    assert not [r for r in server.app.routes if getattr(r, "path", "").startswith(("/api/mock", "/mock"))]
    # (2) routes mounted but the process backend is not the mock: still 404
    app = FastAPI()
    api.install(app, be)
    monkeypatch.setattr(drive_backend, "get_backend", lambda: object())
    c = TestClient(app)
    assert c.get("/api/mock/state").status_code == 404 and c.get("/mock").status_code == 404


def test_page_is_served(client):
    r = client.get("/mock")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    for needle in ("MOCK DRIVE - nothing is real", "/api/mock/state", "/api/mock/scenario", "/api/mock/fault", "/api/mock/speed"):
        assert needle in r.text


def test_mode_and_banner(be, monkeypatch):
    c = TestClient(server.app)
    assert c.get("/api/mode").json() == {"mock": False}
    assert "mock-banner" not in c.get("/").text
    # a mock process: HOLOBURN_MOCK=1 and the mock backend
    monkeypatch.setenv("HOLOBURN_MOCK", "1")
    monkeypatch.setattr(server, "_drive", lambda: be)
    scenario.apply(be.state, scenario.read_scenario(be.state, "blank-dvd-r"))
    assert c.get("/api/mode").json() == {"mock": True, "scenario": "blank-dvd-r", "speed": 20}
    page = c.get("/").text
    assert 'id="mock-banner"' in page and "MOCK DRIVE - nothing is real" in page and 'href="/mock"' in page
    assert '<body class="mock">' in page and "<title>HoloBurn (mock)</title>" in page
    assert "Scenario: blank-dvd-r, speed x20" in page and "__APP_VERSION__" not in page
    # the banner is readable in both themes: fixed light-on-dark-red colours, not theme variables
    css = (ROOT / "app" / "static" / "style.css").read_text()
    rule = css[css.index(".mock-banner {"):].split("}")[0]
    assert "color: #fff" in rule and "var(--text)" not in rule and "var(--bg)" not in rule
    assert "body.mock" in css and "/api/mode" in (ROOT / "app" / "static" / "app.js").read_text()
