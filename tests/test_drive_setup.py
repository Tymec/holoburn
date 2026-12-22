"""Drive setup backend (docs/specs/mock-drive.md, section 8, WP9): the drive record in tray_caps.json, capabilities,
write speeds, the test-burn record, /api/drive/setup and the `setup` field of drive_info, on every mock drive profile.
Nothing here opens a device node, runs a drive tool, moves a real tray or burns. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_drive_setup.py
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import drive_backend  # noqa: E402
import server  # noqa: E402
import tray_caps  # noqa: E402
from assistants import Actor, current_actor  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, arm_fault, default_state, new_disc  # noqa: E402

UD03, LG, SLIM, SLOT, NONE = "pioneer-bdr-ud03", "lg-gh24nsd5", "asus-sdrw-slim", "slot-loader", "none"


def run(coro_fn, *args, actor=None, **kw):
    async def go():
        tok = current_actor.set(actor)
        try:
            return await coro_fn(*args, **kw)
        finally:
            current_actor.reset(tok)

    return asyncio.run(go())


def make_state(profile=UD03, disc="dvd-r", tray="closed"):
    st = default_state(speed=200)
    st["drive"]["profile"] = profile
    st["drive"]["tray"] = tray
    if disc is None:
        st["discs"], st["drive"]["slot"] = {}, None
    else:
        st["discs"] = {"d1": new_disc(disc)}
        st["drive"]["slot"] = "d1"
    return st


@pytest.fixture()
def mock(monkeypatch, tmp_path):
    """Install a MockBackend. Returns install(state_dict) -> backend. Tray and burn calls are counted in be.calls."""
    monkeypatch.setattr(server, "DISC_DEVICE", str(tmp_path / "no-such-drive"))
    monkeypatch.setattr(server, "TRAY_CAPS_FILE", tmp_path / "tray_caps.json")
    monkeypatch.setattr(server, "TRAY_VERIFY_S", 0.1)
    monkeypatch.setattr(server, "TRAY_POLL_S", 0.01)
    # A private batch store per test (not the shared HOLOBURN_DATA_DIR). The first _load_batch() on an empty folder
    # returns the raw default and writes the normalised batch; read it once here so tests that compare the batch
    # before and after start from the normalised file whatever order they run in.
    monkeypatch.setattr(server, "BATCHES_FILE", tmp_path / "batches.json")
    monkeypatch.setattr(server, "BATCH_FILE", tmp_path / "batch.json")
    monkeypatch.setattr(server, "BACKUPS_DIR", tmp_path / "backups")
    (tmp_path / "backups").mkdir()
    server._load_batch()
    server.forget_disc_id_read()

    def install(state=None):
        be = MockBackend(MockState(initial=state or make_state()))
        be.calls = []
        real_tray, real_job = be.tray_command, be.job_command

        async def tray_command(action):
            be.calls.append(("tray", action))
            return await real_tray(action)

        def job_command(kind, cmd):
            be.calls.append(("job", kind))
            return real_job(kind, cmd)

        monkeypatch.setattr(be, "tray_command", tray_command)
        monkeypatch.setattr(be, "job_command", job_command)
        monkeypatch.setattr(drive_backend, "_backend", be)
        return be

    install()
    yield install
    server.forget_disc_id_read()


def store():
    return server._tray_store()


def get():
    return run(server.drive_setup)


def post(action, **kw):
    return run(server.drive_setup_set, {"action": action}, **kw)


def err(action, code, **kw):
    with pytest.raises(HTTPException) as e:
        post(action, **kw)
    assert e.value.status_code == code
    return e.value.detail


def tray_test(action):
    return run(server.drive_tray_test, {"action": action})


def levels(view):
    return {f: c["level"] for f, c in view["capabilities"].items()}


# ---------------------------------------------------------------- old files, storage

def test_old_tray_caps_file_still_loads(tmp_path):
    f = tmp_path / "tray_caps.json"
    f.write_text(json.dumps({
        "drives": {"PIONEER BD-RW BDR-UD03": {"eject": {"state": "works", "error": "", "ts": 5.0},
                                              "close": {"state": "failed", "error": "stuck", "ts": 6.0},
                                              "close_unsupported_manual": False}},
        "models": {"/dev/sr0": "PIONEER BD-RW BDR-UD03"}}))
    st = tray_caps.TrayCapsStore(f)
    d = st.get("PIONEER BD-RW BDR-UD03")
    assert d["eject"]["state"] == "works" and d["close"]["error"] == "stuck"
    assert d["drive_setup"] == {"identity": "", "capabilities": {}, "speeds": {}, "test_burns": [],
                                "scanned_at": None, "done_at": None, "skipped_at": None}
    assert tray_caps.drive_test_done(d) and tray_caps.setup_state(d) == "in_progress"
    assert tray_caps.setup_state(st.get("other")) == "needs_setup"
    assert st.key_for("/dev/sr0") == "PIONEER BD-RW BDR-UD03"
    # The first write of a tray result keeps the old fields and adds the record without losing anything.
    st.record("PIONEER BD-RW BDR-UD03", "close", "works")
    assert st.get("PIONEER BD-RW BDR-UD03")["close"]["state"] == "works"
    assert json.loads(f.read_text())["models"] == {"/dev/sr0": "PIONEER BD-RW BDR-UD03"}


def test_garbage_in_the_setup_record_is_read_as_empty(tmp_path):
    f = tmp_path / "tray_caps.json"
    f.write_text(json.dumps({"drives": {"X": {"drive_setup": {"capabilities": {"cd": {"level": "lots"}, "vhs": {"level": "writes"}},
                                                              "speeds": {"dvd": ["fast", -1, 8]}, "test_burns": [1, {"result": "meh"}],
                                                              "done_at": "yesterday"}}}}))
    s = tray_caps.TrayCapsStore(f).get("X")["drive_setup"]
    assert s["capabilities"] == {} and s["speeds"] == {"dvd": [8]} and s["test_burns"] == [] and s["done_at"] is None


def test_tray_results_and_override_keep_the_setup_record(tmp_path):
    st = tray_caps.TrayCapsStore(tmp_path / "t.json")
    st.record_scan("X", "ACME DRIVE rev 1", {"cd": "writes"}, "dvd", True, [4, 8])
    st.record("X", "eject", "works")
    st.set_manual("X", True)
    s = st.get("X")["drive_setup"]
    assert s["identity"] == "ACME DRIVE rev 1" and s["speeds"] == {"dvd": [4, 8]} and s["capabilities"]["cd"]["level"] == "writes"


def test_setup_moves_with_the_drive_model(tmp_path):
    st = tray_caps.TrayCapsStore(tmp_path / "t.json")
    st.record_scan("/dev/sr0", "ACME rev 1", {}, None)
    st.remember_model("/dev/sr0", "ACME rev 1")
    assert st.get("ACME rev 1")["drive_setup"]["identity"] == "ACME rev 1"
    assert st.get("/dev/sr0")["drive_setup"]["scanned_at"] is None


def test_probe_and_kernel_parsers():
    p = tray_caps.parse_probe("Drive: A B rev 9\nCurrent profile: DVD+R DL (0x002B)\n"
                              "Write speed descriptor: read 5540 / write 2770 kB/s to LBA 1\n"
                              "Write speed descriptor: read 5540 / write 5540 kB/s to LBA 1\n")
    assert p == {"identity": "A B rev 9", "family": "dvd-dl", "speeds": [2, 4]}
    assert tray_caps.parse_probe("error: cannot open /dev/sr0")["identity"] == ""
    assert [tray_caps.family_of_profile(n) for n in ("CD-R", "DVD-RAM", "DVD-R Sequential", "BD-RE", "HD DVD")] == [
        "cd", "dvd-ram", "dvd", "bd", None]
    info = "drive name:\t\tsr0\nCan write CD-R:\t\t1\nCan read DVD:\t\t1\nCan write DVD-R:\t0\nCan write DVD-RAM:\t0\n"
    assert tray_caps.kernel_capabilities(info, "/dev/sr0") == {"cd": "writes", "dvd": "reads", "dvd-ram": "no"}
    assert tray_caps.kernel_capabilities("", "/dev/sr0") == {}


# ---------------------------------------------------------------- one run per drive profile

def full_setup(mock, profile, disc, tray_close_manual=False):
    """The owner's walk: scan with the disc in, Test eject, Test close (or the override), complete."""
    be = mock(make_state(profile, disc))
    assert get()["state"] == "needs_setup" and get()["calibration_ready"] is False
    post("scan")
    assert tray_test("eject")["ok"] is True
    if tray_close_manual:
        run(server.drive_tray_caps_set, {"close_unsupported_manual": True})
    else:
        tray_test("close")
    return be, post("complete")


def test_ud03_close_fails_and_writes_dvd_then_bd(mock):
    be, v = full_setup(mock, UD03, "dvd-r")
    assert v["state"] == "complete" and v["calibration_ready"] and v["gate_message"] == ""
    assert v["tray"] == {"eject": "works", "close": "failed", "close_unsupported_manual": False, "done": True}
    assert v["identity"].startswith("PIONEER") and "BDR-UD03" in v["identity"]
    assert levels(v) == {"cd": "writes", "dvd": "writes", "dvd-dl": "unknown", "dvd-ram": "no", "bd": "unknown"}
    assert v["capabilities"]["dvd"]["source"] == "probe" and v["capabilities"]["cd"]["source"] == "kernel"
    assert v["speeds"] == {"dvd": [2, 4, 6, 8]}
    assert v["summary"] == "Drive set up: eject works, close by hand, writes CD and DVD, 2-8x."
    # A later scan with a BD-R blank in the tray adds BD without losing DVD.
    with be.state.edit() as d:
        d["discs"]["bd"] = new_disc("bd-r-htl")
        d["drive"]["slot"], d["drive"]["tray"] = "bd", "closed"
    v = post("scan")
    assert levels(v)["bd"] == "writes" and levels(v)["dvd"] == "writes"
    assert v["speeds"] == {"dvd": [2, 4, 6, 8], "bd": [2, 4, 6]}
    assert "CD, DVD and BD-R" in v["summary"]
    assert v["state"] == "complete"


def test_lg_everything_works_and_has_no_bd(mock):
    be, v = full_setup(mock, LG, "dvd-r")
    assert v["tray"]["eject"] == "works" and v["tray"]["close"] == "works"
    assert levels(v) == {"cd": "writes", "dvd": "writes", "dvd-dl": "unknown", "dvd-ram": "writes", "bd": "unknown"}
    assert v["speeds"] == {"dvd": [4, 8, 16, 24]}
    assert v["summary"].startswith("Drive set up: eject works, close works, writes CD, DVD and DVD-RAM, 4-24x")
    # A BD-R blank in a drive that cannot read BD: the scan works, BD stays unknown.
    with be.state.edit() as d:
        d["discs"]["bd"] = new_disc("bd-r-htl")
        d["drive"]["slot"], d["drive"]["tray"] = "bd", "closed"
    assert levels(post("scan"))["bd"] == "unknown"


def test_slim_kernel_says_it_cannot_close(mock):
    be, v = full_setup(mock, SLIM, "dvd-r")
    assert v["tray"]["close"] == "failed" and v["state"] == "complete"
    assert levels(v) == {"cd": "writes", "dvd": "writes", "dvd-dl": "unknown", "dvd-ram": "no", "bd": "unknown"}
    assert v["speeds"] == {"dvd": [4, 8]}


def test_slot_loader_tray_state_unreadable_needs_the_override(mock):
    be = mock(make_state(SLOT, "dvd-r"))
    v = post("scan")
    assert v["speeds"] == {"dvd": [8]} and levels(v)["dvd"] == "writes"
    assert tray_test("eject")["ok"] is True
    with pytest.raises(HTTPException) as e:  # close cannot be checked: HoloBurn cannot read the tray state
        tray_test("close")
    assert e.value.status_code == 409
    assert "tray" in err("complete", 409)  # tray test not finished
    run(server.drive_tray_caps_set, {"close_unsupported_manual": True})
    v = post("complete")
    assert v["state"] == "complete" and "close by hand" in v["summary"] and v["tray"]["close_unsupported_manual"] is True


def test_no_drive(mock):
    mock(make_state(NONE, None))
    v = get()
    assert v["state"] == "no_drive" and v["calibration_ready"] is False and v["device_present"] is False
    assert v["gate_message"] == "No disc drive found."
    for action in ("scan", "complete", "skip", "reset"):
        err(action, 400)
    assert run(server.drive_info, read_disc_id=False)["setup"]["state"] == "no_drive"


# ---------------------------------------------------------------- faults and error paths

def test_eject_fault_keeps_setup_open(mock):
    be = mock(make_state("flaky-usb", "dvd-r"))
    post("scan")
    arm_fault_on(be, "eject_fail")
    assert tray_test("eject")["ok"] is False
    assert get()["tray"]["eject"] == "failed"
    assert "tray test" in err("complete", 409)
    assert get()["state"] == "in_progress"
    assert tray_test("eject")["ok"] is True  # the fault fired once
    tray_test("close")
    assert post("complete")["state"] == "complete"


def test_close_still_open_counts_as_a_failed_close(mock):
    be = mock(make_state(LG, "dvd-r"))
    post("scan")
    tray_test("eject")
    arm_fault_on(be, "tray_close", {"mode": "still_open"})
    assert tray_test("close")["result"] == "failed"
    v = post("complete")  # a failed close is a known result: setup can finish, with close by hand
    assert v["state"] == "complete" and "close by hand" in v["summary"]


def test_usb_disconnect_and_a_drive_that_does_not_answer(mock):
    be = mock(make_state(UD03, "dvd-r"))
    arm_fault_on(be, "busy_drive")
    assert "did not answer" in err("scan", 409)
    assert get()["state"] == "needs_setup" and get()["identity"] == ""
    with be.state.edit() as d:
        d["drive"]["connected"] = False  # usb_disconnect
    assert get()["state"] == "no_drive"
    err("scan", 400)


def test_scan_without_a_disc_or_with_the_tray_open_still_finds_the_kernel_facts(mock):
    mock(make_state(UD03, None))
    v = post("scan")
    assert levels(v)["dvd"] == "writes" and v["speeds"] == {} and v["steps"]["speeds"] == "todo"
    assert v["steps"]["capabilities"] == "done" and v["capabilities"]["dvd"]["source"] == "kernel"


def test_scan_is_refused_while_a_job_holds_the_drive(mock, monkeypatch):
    mock()
    monkeypatch.setattr(server, "drive_busy_reason", lambda: "A burn is running (job x); the tray stays shut until it finishes.")
    assert "burn is running" in err("scan", 409)
    assert get()["state"] == "needs_setup"


def arm_fault_on(be, name, args=None):
    with be.state.edit() as d:
        arm_fault(d, name, args)


# ---------------------------------------------------------------- gating, idempotence, owner only

def test_complete_needs_tray_and_scan_but_skip_never_does(mock):
    mock()
    detail = err("complete", 409)
    assert "tray test" in detail and "drive scan" in detail
    assert get()["missing"] == ["tray", "scan"] and get()["gate_message"] == "Set up your drive first."
    v = post("skip")
    assert v["state"] == "skipped" and v["calibration_ready"] and v["summary"] == "Drive setup skipped."
    tray_test("eject")
    post("scan")
    assert post("reset")["state"] == "in_progress"  # reset keeps what was learned
    assert get()["calibration_ready"] is False and get()["steps"]["capabilities"] == "done"
    tray_test("close")
    assert post("complete")["state"] == "complete"
    assert get()["skipped_at"] is None


def test_every_action_is_idempotent(mock):
    mock()
    tray_test("eject")
    tray_test("close")
    a = post("scan")
    b = post("scan")
    for k in ("identity", "capabilities", "speeds", "state", "steps"):
        assert a[k] == b[k]
    first = post("complete")["done_at"]
    assert post("complete")["done_at"] == first
    assert post("skip")["state"] == "complete"  # a skip does not undo a complete
    assert post("reset")["state"] in ("in_progress",)
    assert post("reset")["state"] == "in_progress"
    s1 = post("skip")
    assert post("skip")["skipped_at"] == s1["skipped_at"]


def test_a_key_cannot_run_setup_but_may_read_it(mock):
    mock()
    actor = Actor(source="rest", key={"id": "k1", "name": "agent"})
    for action in ("scan", "complete", "skip", "reset"):
        err(action, 403, actor=actor)
    assert get()["state"] == "needs_setup"
    assert run(server.drive_setup, actor=actor)["state"] == "needs_setup"
    with pytest.raises(HTTPException) as e:
        run(server.drive_setup_set, {"action": "dance"})
    assert e.value.status_code == 400


def test_nothing_in_setup_moves_the_tray_or_burns(mock, monkeypatch):
    be = mock(make_state(UD03, "dvd-r"))

    async def no_subprocess(*a, **k):
        raise AssertionError("setup started a process")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_subprocess)
    jobs = dict(server.JOBS)
    batch = json.dumps(server._load_batch(), sort_keys=True)
    for action in ("scan", "scan", "skip", "reset", "skip"):
        post(action)
    err("complete", 409)
    get()
    assert json.dumps(server._load_batch(), sort_keys=True) == batch  # (drive_info itself syncs in_drive: not checked)
    run(server.drive_info, read_disc_id=False)
    assert be.calls == []  # no tray command, no burn or calibration job command
    assert be.state.snapshot()["drive"]["tray"] == "closed" and be.state.snapshot()["drive"]["slot"] == "d1"
    assert not any("eject" in e["text"] or "close" in e["text"] for e in be.state.snapshot()["events"])
    assert server.JOBS == jobs


# ---------------------------------------------------------------- test-burn record, drive_info

def test_test_burn_record_is_stored_and_capped(mock):
    mock()
    batch = json.dumps(server._load_batch(), sort_keys=True)
    key = server._tray_key()
    for i in range(25):
        store().record_test_burn(key, "DVD-R", 4, "ok" if i % 2 == 0 else "failed", [f"line {n}" for n in range(30)], ts=1000.0 + i)
    burns = get()["test_burns"]
    assert len(burns) == 20 and burns[0]["ts"] == 1005.0 and burns[-1]["ts"] == 1024.0
    assert len(burns[-1]["log"]) == 20 and burns[-1]["log"][-1] == "line 29"
    assert get()["last_test_burn"] == {"ts": 1024.0, "media": "DVD-R", "speed": 4, "result": "ok"}
    assert json.dumps(server._load_batch(), sort_keys=True) == batch  # never a batch entry
    with pytest.raises(ValueError):
        store().record_test_burn(key, "DVD-R", 4, "great")
    tray_test("eject")
    tray_test("close")
    post("scan")
    assert post("complete")["summary"].endswith("test burn OK.")


def test_drive_info_carries_the_setup_field(mock):
    mock()
    info = run(server.drive_info, read_disc_id=False)
    assert info["setup"]["state"] == "needs_setup" and info["setup"]["calibration_ready"] is False
    assert info["setup"]["capabilities"] == {f: "unknown" for f in tray_caps.FAMILIES}
    post("skip")
    info = run(server.drive_info, read_disc_id=False)
    assert info["setup"]["state"] == "skipped" and info["setup"]["calibration_ready"] is True
    assert info["tray"]["eject_needs_approval"] is True  # skipping the setup does not relax the eject approval
    assert set(info["setup"]) >= {"state", "calibration_ready", "steps", "missing", "summary", "capabilities", "speeds",
                                  "last_test_burn", "done_at", "skipped_at"}


# ---------------------------------------------------------------- the wizard's laser-off test burn

def test_burn(dummy, item=None):
    async def go():
        job = await server.burn_iso(item_id=item or server.TEST_BURN_ID, speed=4, engine="xorriso", dummy=dummy,
                                    eject_after=False, force_override=False, burn_pin="", disc="")
        live = server.JOBS[job["id"]]
        for _ in range(750):
            if live.status in ("done", "failed", "cancelled"):
                return live
            await asyncio.sleep(0.02)
        raise AssertionError(f"the test burn did not finish: {live.status} {live.logs[-8:]}")

    return asyncio.run(go())


test_burn.__test__ = False  # a helper, not a test


@pytest.mark.parametrize("disc,media", [("dvd-r", "DVD"), ("cd-r", "CD")])
def test_the_test_image_burns_laser_off_and_is_recorded(mock, monkeypatch, tmp_path, disc, media):
    monkeypatch.setattr(server, "CALIB_DIR", tmp_path / "calib")
    (tmp_path / "calib").mkdir()
    monkeypatch.setenv("HOLOBURN_MOCK", "1")
    mock()
    # the fake burner is its own process, so it needs a mock state on disk
    monkeypatch.setattr(drive_backend, "_backend", MockBackend(MockState(tmp_path / "mock" / "state.json", make_state(UD03, disc))))
    batch = json.dumps(server._load_batch()["batches"], sort_keys=True) if "batches" in server._load_batch() else None
    used = server._load_batch().get("used")
    job = test_burn(True)
    assert job.status == "done", job.logs[-5:]
    last = get()["last_test_burn"]
    assert last["media"] == media and last["result"] == "ok" and get()["steps"]["test_burn"] == "done"
    assert server._load_batch().get("used") == used  # never a batch entry
    assert batch is None or json.dumps(server._load_batch()["batches"], sort_keys=True) == batch


def test_the_test_image_is_never_burned_for_real(mock, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "CALIB_DIR", tmp_path / "calib")
    (tmp_path / "calib").mkdir()
    be = mock()
    with pytest.raises(HTTPException) as e:
        test_burn(False)
    assert e.value.status_code == 400 and be.calls == []
