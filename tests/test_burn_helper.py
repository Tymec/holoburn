"""Pairing and remote burns through the burn helper (app/burn_helper.py): the real helper program and the real server,
with the virtual burner as the drive. Needs no drive, network or Windows."""

import json
import os
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "app" / "burn_helper_client"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import holoburn_helper as hh  # noqa: E402
from test_burn_helper_client import Burner, image  # noqa: E402

AGENT = "/api/burn-helper/agent/"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import burn_helper
    import drive_backend
    import server

    for name, path in (("BATCHES_FILE", tmp_path / "batches.json"), ("BATCH_FILE", tmp_path / "batch.json"),
                       ("SETTINGS_FILE", tmp_path / "settings.json"), ("BACKUPS_DIR", tmp_path / "backups"),
                       ("OUTPUTS_DIR", tmp_path / "outputs"), ("DATA_DIR", tmp_path)):
        monkeypatch.setattr(server, name, path)
        if name.endswith("_DIR"):
            path.mkdir(exist_ok=True)
    monkeypatch.setattr(server, "DISC_DEVICE", str(tmp_path / "no-drive"))
    monkeypatch.setattr(drive_backend, "_backend", drive_backend.RealBackend(lambda: server.DISC_DEVICE))
    monkeypatch.setattr(burn_helper, "POLL_S", 0.3)
    burn_helper.LINK.__init__()
    with TestClient(server.app) as c:
        c.srv, c.bh, c.tmp = server, burn_helper, tmp_path
        server.app.state.site_auth.store._doc = server.app.state.site_auth.store._blank()
        yield c
        server.app.state.site_auth.store._doc = server.app.state.site_auth.store._blank()
    burn_helper.LINK.__init__()


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def pair(client, system="windows"):
    r = client.post("/api/burn-helper/pair", json={"os": system, "server_url": "http://holo.lan:8765"})
    assert r.status_code == 200, r.text
    line = next(x for x in r.content.decode().splitlines() if x.startswith("PAIRED = "))
    return json.loads(line[9:]), r.content


def server_for(client, key):
    def post(url, body, headers, timeout):
        r = client.post(url.replace("http://holo.lan:8765", ""), content=body, headers=headers)
        return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content

    return hh.Server("http://holo.lan:8765", key, post)


class Pc:
    """The helper program with the virtual burner, running in a thread."""

    def __init__(self, client, kind="dvd-r"):
        folder = client.tmp / "pc"
        folder.mkdir()
        self.burner = Burner(folder, kind)
        self.stop = False
        drive = hh.MmcDrive("E:", lambda exclusive: (self.burner.send, lambda: None))
        self.helper = hh.Helper(server_for(client, pair(client)[0]["key"]), lambda: drive, str(folder / "tmp"))
        self.helper.server.hello(self.helper.status())
        self.helper.server.call("poll", self.helper.status())
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop:
            try:
                self.helper.step()
            except hh.HelperError:
                return

    def end(self):
        self.stop = True
        self.thread.join(20)
        assert not self.thread.is_alive()
        self.burner.journal.close()
        self.burner.disc.close_file()


@pytest.fixture()
def pc(client):
    made = []

    def make(kind="dvd-r"):
        made.append(Pc(client, kind))
        return made[-1]

    yield make
    for p in made:
        p.end()


def output(client, sectors=2000, media="dvd"):
    d = client.srv.OUTPUTS_DIR / "disc-a"
    d.mkdir()
    (d / "disc.iso").write_bytes(image(sectors))
    (d / "meta.json").write_text(json.dumps({"media_type": media, "disc_media": media}))
    return "disc-a", d / "disc.iso"


def burn(client, item, **data):
    return client.post("/api/burn", data={"item_id": item, "speed": "4", "eject_after": "false", **data})


def finished(client, job, limit=60):
    until = time.monotonic() + limit
    while time.monotonic() < until:
        j = ok(client.get(f"/api/jobs/{job}"))
        if j["over"]:
            return j
        time.sleep(0.05)
    raise AssertionError(j)


def good(client):
    b = ok(client.get("/api/batches"))
    return next(x for x in b["batches"] if x["id"] == b["active"])["burned_good"] if "active" in b else b["batches"][0]["burned_good"]


def voids(client):
    return sum(b.get("void_discs") or 0 for b in ok(client.get("/api/batches"))["batches"])


# ───────────────────────── a whole burn ─────────────────────────


@pytest.mark.parametrize("kind", ["dvd-r", "dvd+r", "bd-r"])
def test_a_burn_from_the_page_ends_on_the_helpers_disc(client, pc, kind):
    p = pc(kind)
    info = ok(client.get("/api/drive/info"))
    assert info["device_present"] and info["is_blank"] and info["device"].startswith("E: on ")
    before = good(client)
    item, iso = output(client, media="bdr" if kind == "bd-r" else "dvd")
    want = iso.read_bytes()
    job = ok(burn(client, item))
    assert job["meta"]["engine"] == "helper"
    done = finished(client, job["id"])
    assert done["status"] == "done", done["logs"]
    assert any("(100.0%)" in line for line in done["logs"])
    copy = client.tmp / "copy.iso"
    copy.write_bytes(want)
    assert p.burner.check(iso=copy, speed=4) == []
    batch = next(b for b in ok(client.get("/api/batches"))["batches"] if any(e.get("job_id") == job["id"] for e in b.get("history") or []))
    entry = next(e for e in batch["history"] if e.get("job_id") == job["id"])
    assert entry["outcome"] == "good"
    # The batch is for DVDs: a BD-R is in its log but uses up none of its blanks, as with a local burn
    assert bool(entry.get("uncounted")) == (kind == "bd-r")
    assert good(client) == before + (kind != "bd-r")
    assert not list((client.tmp / "pc" / "tmp").iterdir())  # the copy on the PC is removed
    again = burn(client, item)
    assert again.status_code == 409 and "not blank" in again.text


def test_the_burn_pin_is_asked_as_for_a_local_burn(client, pc):
    p = pc()
    item, _ = output(client)
    ok(client.post("/api/site-auth/pin", json={"new": "482915"}))
    assert burn(client, item).status_code == 403
    assert not {0x2A, 0x53} & set(p.burner.ops())
    assert finished(client, ok(burn(client, item, burn_pin="482915"))["id"])["status"] == "done"


def test_what_the_helper_cannot_do_is_refused_before_a_job_starts(client, pc):
    pc()
    item, _ = output(client, media="cd")
    assert burn(client, item).status_code == 409
    r = client.post("/api/calibrate/timing")
    assert r.status_code == 409 and "server itself" in r.text


def test_a_cancel_before_the_go_leaves_the_blank_alone(client, pc, monkeypatch):
    p = pc()
    before = good(client)
    voided = voids(client)
    held = threading.Event()
    real = hh.fetch_image

    def slow(*args):
        held.wait(20)
        return real(*args)

    monkeypatch.setattr(hh, "fetch_image", slow)
    item, _ = output(client)
    job = ok(burn(client, item))["id"]
    while client.bh.LINK.burn is None or not client.bh.LINK.burn.packets:
        time.sleep(0.02)
    ok(client.post(f"/api/jobs/{job}/cancel"))
    done = finished(client, job)
    held.set()
    assert done["status"] == "cancelled"
    p.stop = True
    p.thread.join(20)
    assert not {0x2A, 0x53, 0xAA} & set(p.burner.ops())
    assert good(client) == before
    assert voids(client) == voided
    assert not [e for b in ok(client.get("/api/batches"))["batches"] for e in b.get("history") or [] if e.get("job_id") == job]


def test_a_burn_that_fails_after_the_go_is_logged_as_void(client, pc, monkeypatch):
    pc()
    voided = voids(client)

    def broken(*args):
        raise hh.HelperError("the drive stopped")

    monkeypatch.setattr(hh.Mmc, "_write_all", broken)
    item, _ = output(client)
    done = finished(client, ok(burn(client, item))["id"])
    assert done["status"] == "failed" and voids(client) == voided + 1


@pytest.mark.parametrize("change", ["letter", "own drive"])
def test_a_drive_that_changes_during_the_disc_check_refuses_the_burn(client, pc, monkeypatch, change):
    p = pc()
    item, _ = output(client)
    real = client.srv._probe_drive_snapshot

    async def probe():
        snap = await real()
        p.stop = True  # or the helper's next poll puts its own letter back
        p.thread.join(20)
        if change == "letter":
            client.bh.LINK.device = "F:"
        else:
            (client.tmp / "no-drive").write_text("")  # the server's own drive is plugged in, never probed
        return snap

    monkeypatch.setattr(client.srv, "_probe_drive_snapshot", probe)
    r = burn(client, item)
    assert r.status_code == 409 and "drive changed" in r.text, r.text
    assert not {0x2A, 0x53, 0xAA} & set(p.burner.ops())


def test_a_helper_whose_drive_changed_after_the_check_writes_nothing(client, pc):
    p = pc()
    voided = voids(client)
    item, _ = output(client)
    real = p.helper.burn

    def moved(command, args):
        assert args["device"] == "E:"
        p.helper.find().device = "F:"
        return real(command, args)

    p.helper.burn = moved
    done = finished(client, ok(burn(client, item))["id"])
    assert done["status"] == "failed" and any("is now F:" in x for x in done["logs"]), done["logs"]
    assert not {0x2A, 0x53, 0xAA} & set(p.burner.ops())
    assert voids(client) == voided


def test_a_helper_that_goes_away_fails_the_burn(client, pc, monkeypatch):
    p = pc()
    item, _ = output(client)
    monkeypatch.setattr(client.bh, "PICKUP_S", 1.0)
    monkeypatch.setattr(p.helper, "burn", lambda command, args: 1)
    p.stop = False
    job = ok(burn(client, item))["id"]
    done = finished(client, job)
    assert done["status"] == "failed" and any("Nothing was written" in x for x in done["logs"])


def test_without_a_running_helper_the_page_says_so(client):
    pair(client)
    info = ok(client.get("/api/drive/info"))
    assert not info["device_present"] and "burn helper is not running" in info["message"]
    item, _ = output(client)
    r = burn(client, item)
    assert r.status_code == 400 and "burn helper is not running" in r.text


def test_the_servers_own_drive_is_used_first(client):
    pair(client)
    (client.tmp / "no-drive").write_text("")
    assert client.srv._drive().name == "real"


# ───────────────────────── who may talk ─────────────────────────


def test_only_the_paired_key_is_answered(client):
    good_key = pair(client)[0]["key"]
    for name in ("hello", "poll", "result", "log", "file"):
        assert client.post(AGENT + name, json={}).status_code == 401
        with pytest.raises(hh.NotPaired):
            server_for(client, "wrong").call(name, {})
    s = server_for(client, good_key)
    s.hello({})
    s.call("poll", {"device": "E:"})
    pair(client)  # a new download replaces the old one
    with pytest.raises(hh.NotPaired):
        s.call("poll", {"device": "E:"})


def test_a_recorded_request_is_worth_nothing(client):
    s = server_for(client, pair(client)[0]["key"])
    sent = []
    real = s.post
    s.post = lambda *a: sent.append(a) or real(*a)
    s.hello({})
    s.call("poll", {"device": "E:"})
    assert real(*sent[1])[0] == 401  # the same number twice
    assert real(*sent[0])[0] == 200  # a second hello alone changes nothing
    s.call("poll", {"device": "E:"})  # the real helper is still the one


def test_the_helper_refuses_an_answer_that_is_not_signed(client):
    s = server_for(client, pair(client)[0]["key"])
    s.post = lambda *a: (200, {"x-holoburn-sign": "0" * 64}, b'{"session": "x"}')
    with pytest.raises(hh.Offline, match="paired HoloBurn"):
        s.hello({})


def test_a_second_copy_takes_over_and_the_first_stops(client):
    key = pair(client)[0]["key"]
    a, b = server_for(client, key), server_for(client, key)
    a.hello({})
    a.call("poll", {"device": "E:"})
    b.hello({})
    b.call("poll", {"device": "E:"})
    with pytest.raises(hh.Replaced):
        a.call("poll", {"device": "E:"})


def test_the_helper_reaches_only_its_own_routes_with_a_site_password(client):
    s = server_for(client, pair(client)[0]["key"])
    r = client.post("/api/site-auth/password", json={"new": "a long password 1"})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    assert client.get("/api/burn-helper").status_code == 401
    assert client.post("/api/burn-helper/pair", json={"os": "windows", "server_url": "http://x"}).status_code == 401
    s.hello({})
    assert s.call("poll", {"device": "E:"}) == {"command": None}


def test_no_file_is_handed_out_without_a_burn(client):
    s = server_for(client, pair(client)[0]["key"])
    s.hello({})
    with pytest.raises(hh.Refused):
        s.raw("file", {"id": "x", "at": 0, "size": 2048})


# ───────────────────────── the download ─────────────────────────


def test_the_key_is_kept_private(client):
    key = pair(client)[0]["key"]
    path = client.tmp / "burn_helper.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert key not in client.get("/api/burn-helper").text + client.get("/api/settings").text
    ok(client.post("/api/burn-helper/unpair"))
    assert not path.exists() and not ok(client.get("/api/burn-helper"))["paired"]


@pytest.mark.parametrize("url", ["", "javascript:1", "http://a/b", "http://u:p@a", "file:///x", "http://a\n", "http://a:99999", "http://a?x=1"])
def test_a_wrong_address_is_refused(client, url):
    r = client.post("/api/burn-helper/pair", json={"os": "windows", "server_url": url})
    if url == "http://a\n":  # trimmed
        assert r.status_code == 200
        return
    assert r.status_code == 400 and not client.bh.LINK.paired()


def test_the_windows_file_is_a_batch_file_and_a_python_program(client):
    pairing, data = pair(client, "windows")
    assert pairing["server"] == "http://holo.lan:8765"
    assert b"\n" not in data.replace(b"\r\n", b"") and data.startswith(b"@echo off\r\n")
    program = data.split(b"\r\n", 1)[1]  # python -x leaves out the first line
    compile(program, "helper", "exec")
    batch = data.split(b"'''")[1].decode()
    assert batch.rstrip().endswith("exit /b 1") and "winget install" in batch


def test_the_mac_file_starts_from_sh(client, tmp_path):
    import subprocess

    _, data = pair(client, "macos")
    f = tmp_path / "h.command"
    f.write_bytes(data)
    compile(data, "helper", "exec")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python3").symlink_to(sys.executable)  # not /usr/bin/python3, which a Mac may only pretend to have
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    # On Linux the program itself says that it is not for Linux: the start script found Python and ran the whole file.
    r = subprocess.run(["sh", str(f)], capture_output=True, text=True, timeout=60, env=env)
    assert "is for Windows and macOS" in r.stdout and r.returncode == 1, r.stdout + r.stderr
