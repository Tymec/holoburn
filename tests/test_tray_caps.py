"""Tests for the tray capabilities: the kernel info file, the per-drive store, Test eject / Test close, the manual
override and the one busy rule (M5.9). Fakes only: a fake info file, a fake `eject`, a fake CDROM_DRIVE_STATUS ioctl.
Nothing here opens a real drive. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_tray_caps.py
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402
import tray_caps  # noqa: E402
from assistants import Actor, current_actor  # noqa: E402

OPEN, NO_DISC, NOT_READY, DISC_OK = 2, 1, 3, 4
INFO = """CD-ROM information, Id: cdrom.c 3.20 2003/12/17

drive name:\t\tsr0\tsr1
drive speed:\t\t32\t24
drive # of slots:\t1\t1
Can close tray:\t\t1\t0
Can open tray:\t\t1\t1
Can lock tray:\t\t0\t1
Can change speed:\t1\t1
"""


# ───────────────────────── the kernel info file ─────────────────────────


def test_parse_info_picks_the_column_of_the_device():
    assert tray_caps.parse_info(INFO, "/dev/sr0") == {"eject": "yes", "close": "yes", "lock": "no"}
    assert tray_caps.parse_info(INFO, "/dev/sr1") == {"eject": "yes", "close": "no", "lock": "yes"}
    assert set(tray_caps.parse_info(INFO, "/dev/sr7").values()) == {"unknown"}  # two drives, ours is not listed


def test_parse_info_single_drive_and_odd_values():
    one = "drive name:\tsr0\nCan close tray:\t0\nCan open tray:\t1\n"
    assert tray_caps.parse_info(one, "/dev/sr0") == {"eject": "yes", "close": "no", "lock": "unknown"}
    assert tray_caps.parse_info("Can open tray:\tmaybe\n", "/dev/sr0")["eject"] == "unknown"  # no "drive name" row: first column
    assert tray_caps.parse_info("", "/dev/sr0") == {"eject": "unknown", "close": "unknown", "lock": "unknown"}


def test_read_reported_missing_file_is_unknown(tmp_path):
    assert set(tray_caps.read_reported("/dev/sr0", str(tmp_path / "nope")).values()) == {"unknown"}
    f = tmp_path / "info"
    f.write_text(INFO)
    assert tray_caps.read_reported("/dev/sr0", str(f))["close"] == "yes"


# ───────────────────────── the store ─────────────────────────


def test_store_round_trip_and_atomic_file(tmp_path):
    st = tray_caps.TrayCapsStore(tmp_path / "tray_caps.json")
    assert st.get("X")["eject"]["state"] == "untested" and st.get("X")["close_unsupported_manual"] is False
    st.record("X", "eject", "works")
    st.record("X", "close", "failed", "no luck")
    again = tray_caps.TrayCapsStore(tmp_path / "tray_caps.json").get("X")  # a new object reads the file
    assert again["eject"]["state"] == "works" and again["eject"]["ts"] > 0
    assert again["close"] == {"state": "failed", "error": "no luck", "ts": again["close"]["ts"]}
    assert [p.name for p in tmp_path.iterdir()] == ["tray_caps.json"]  # no temporary file left behind
    (tmp_path / "tray_caps.json").write_text("{not json")
    assert st.get("X")["eject"]["state"] == "untested"  # a damaged file is read as empty


def test_success_never_clears_the_manual_override(tmp_path):
    st = tray_caps.TrayCapsStore(tmp_path / "t.json")
    st.set_manual("X", True)
    st.record("X", "close", "works")
    st.record("X", "eject", "works")
    d = st.get("X")
    assert d["close_unsupported_manual"] is True and d["close"]["state"] == "works"
    assert not tray_caps.close_verified(d)  # works, but marked unable: not verified
    st.set_manual("X", False)
    assert tray_caps.close_verified(st.get("X"))


def test_model_key_and_move_from_the_device_path(tmp_path):
    st = tray_caps.TrayCapsStore(tmp_path / "t.json")
    assert st.key_for("/dev/sr0") == "/dev/sr0"
    st.record("/dev/sr0", "eject", "works")
    st.remember_model("/dev/sr0", "Optical Drive")  # the probe's stand-in is not a model
    assert st.key_for("/dev/sr0") == "/dev/sr0"
    st.remember_model("/dev/sr0", "PIONEER BD-RW BDR-UD03")
    assert st.key_for("/dev/sr0") == "PIONEER BD-RW BDR-UD03"
    assert st.get("PIONEER BD-RW BDR-UD03")["eject"]["state"] == "works" and st.get("/dev/sr0")["eject"]["state"] == "untested"


def test_drive_test_done_logic(tmp_path):
    st = tray_caps.TrayCapsStore(tmp_path / "t.json")
    done = lambda: tray_caps.drive_test_done(st.get("X"))  # noqa: E731
    assert not done()
    st.record("X", "eject", "works")
    assert not done()  # close still untested
    st.record("X", "close", "failed", "x")
    assert done()
    st.record("X", "close", "works")
    assert done()
    st.record("Y", "close", "works")
    assert not tray_caps.drive_test_done(st.get("Y"))  # eject never worked
    st.set_manual("Y", True)
    st.record("Y", "eject", "works")
    st.record("Y", "close", "works")
    assert tray_caps.drive_test_done(st.get("Y"))


# ───────────────────────── Test eject / Test close ─────────────────────────


class FakeProc:
    def __init__(self, code, out=b""):
        self.returncode, self._out = code, out

    async def communicate(self):
        return self._out, None


@pytest.fixture()
def drive(monkeypatch, tmp_path):
    """A fake drive. .status: what CDROM_DRIVE_STATUS answers (an int, a callable, or a list consumed one per read).
    .eject: (exit code, output) of `eject`; an eject that works also changes .status to OPEN, `eject -t` to DISC_OK
    unless .stuck is set."""
    st = type("St", (), {})()
    st.status, st.eject, st.cmds, st.stuck, st.reads = DISC_OK, (0, b""), [], False, 0
    dev = tmp_path / "sr0"
    dev.write_bytes(b"")
    monkeypatch.setattr(server, "DISC_DEVICE", str(dev))
    monkeypatch.setattr(server, "forget_disc_id_read", lambda: None)
    monkeypatch.setattr(server.drive_backend, "_sg_close_tray_sync", lambda dev: (False, "SG refused"))  # never a real SG_IO
    monkeypatch.setattr(server, "TRAY_VERIFY_S", 0.05)
    monkeypatch.setattr(server, "TRAY_POLL_S", 0.01)
    info = tmp_path / "cdrom-info"
    info.write_text(INFO.replace("sr0", dev.name))
    monkeypatch.setattr(tray_caps, "INFO_FILE", str(info))

    async def fake_exec(*cmd, **kw):
        st.cmds.append(list(cmd))
        code, out = st.eject
        if code == 0 and not st.stuck:
            st.status = DISC_OK if "-t" in cmd else OPEN
        return FakeProc(code, out)

    def fake_ioctl(fd, request, arg=0, *a):
        assert request == 0x5326, "only CDROM_DRIVE_STATUS is expected"
        st.reads += 1
        v = st.status
        if isinstance(v, list):
            return v.pop(0) if len(v) > 1 else v[0]
        return v() if callable(v) else v

    monkeypatch.setattr(server.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(server.drive_backend.fcntl, "ioctl", fake_ioctl)
    return st


def call(fn, *args, actor=None, **kw):
    async def go():
        tok = current_actor.set(actor)
        try:
            return await fn(*args, **kw)
        finally:
            current_actor.reset(tok)

    return asyncio.run(go())


def run_test(payload):
    return call(server.drive_tray_test, payload)


KEY = Actor(source="mcp", key={"id": "key_1", "name": "Claude"})


def stored(action):
    return server._tray_store().get(server._tray_key())[action]


def test_test_eject_records_works_and_failed(drive):
    res = run_test({"action": "eject"})
    assert res["ok"] and res["result"] == "works" and stored("eject")["state"] == "works"
    assert drive.cmds == [["eject", server.DISC_DEVICE]]
    drive.status, drive.eject = DISC_OK, (1, b"eject: unable to eject")
    res = run_test({"action": "eject"})
    assert not res["ok"] and res["result"] == "failed" and "unable to eject" in stored("eject")["error"]


def test_test_close_verifies_the_tray_state(drive):
    drive.status = OPEN
    res = run_test({"action": "close"})
    assert res["ok"] and res["result"] == "works" and stored("close")["state"] == "works"
    assert drive.cmds == [["eject", "-t", server.DISC_DEVICE]] and res["caps"]["tray_state"] == "closed"


def test_test_close_waits_for_a_slow_tray(drive):
    drive.status = [OPEN, OPEN, OPEN, OPEN, NOT_READY]  # open before, open at the first polls, then shut
    drive.stuck = True
    res = run_test({"action": "close"})
    assert res["ok"] and res["result"] == "works"


def test_test_close_fails_when_the_command_succeeds_but_the_tray_stays_open(drive):
    drive.status, drive.stuck = OPEN, True
    res = run_test({"action": "close"})
    assert not res["ok"] and res["result"] == "failed"
    assert "still open after" in res["output"] and "Push the tray in" in res["output"]
    assert "still open" in stored("close")["error"] and server._tray_summary()["close"] == "failed"
    assert drive.reads > 3  # it polled


def test_test_close_fails_when_both_methods_fail(drive, monkeypatch):
    drive.status, drive.eject = OPEN, (1, b"eject: tray close failed")
    monkeypatch.setattr(server.drive_backend, "_sg_close_tray_sync", lambda dev: (False, "SG_IO refused"))
    res = run_test({"action": "close"})
    assert not res["ok"] and res["result"] == "failed" and "SG_IO refused" in stored("close")["error"]
    assert "Push the tray in with your finger" in res["output"]


def test_test_close_needs_an_open_tray(drive):
    for status in (DISC_OK, NO_DISC, NOT_READY):
        drive.status = status
        with pytest.raises(HTTPException) as e:
            run_test({"action": "close"})
        assert e.value.status_code == 409 and "Open the tray first" in e.value.detail
    assert drive.cmds == []
    drive.status = lambda: (_ for _ in ()).throw(OSError(25, "no"))  # the state cannot be read
    with pytest.raises(HTTPException) as e:
        run_test({"action": "close"})
    assert e.value.status_code == 409 and "cannot read the tray state" in e.value.detail and drive.cmds == []
    drive.status = OPEN  # Test eject on an open tray is refused too: the answer would mean nothing
    with pytest.raises(HTTPException) as e:
        run_test({"action": "eject"})
    assert e.value.status_code == 409 and "already open" in e.value.detail


def test_test_endpoints_validate_the_action(drive):
    with pytest.raises(HTTPException) as e:
        run_test({"action": "lock"})
    assert e.value.status_code == 400


def test_a_normal_close_records_only_what_it_saw(drive):
    drive.status = OPEN
    assert call(server.drive_tray, "close")["tray"]["close"] == "works"  # was open, now shut: verified
    drive.cmds.clear()
    drive.status = DISC_OK  # a close on a shut tray proves nothing
    server._tray_store().record(server._tray_key(), "close", "failed", "old")
    res = call(server.drive_tray, "close")
    assert res["ok"] and "verified" not in res and stored("close")["state"] == "failed"
    drive.status, drive.eject = DISC_OK, (1, b"x")
    res = call(server.drive_tray, "close")  # both methods fail but the tray was shut anyway: nothing is learned
    assert not res["ok"] and stored("close")["error"] == "old"
    drive.status = OPEN
    res = call(server.drive_tray, "close")  # open and both methods fail: failed, with the error text
    assert not res["ok"] and "Push the tray in" in stored("close")["error"]


def test_a_normal_eject_records_the_result(drive):
    assert call(server.drive_tray, "eject")["ok"] and stored("eject")["state"] == "works"
    drive.eject = (1, b"nope")
    assert not call(server.drive_tray, "eject")["ok"] and stored("eject")["state"] == "failed"


# ───────────────────────── the manual override ─────────────────────────


def test_manual_override_short_circuits_close(drive):
    call(server.drive_tray_caps_set, {"close_unsupported_manual": True})
    drive.status, drive.reads = OPEN, 0
    res = call(server.drive_tray, "close")
    assert res["ok"] is False and res["output"] == "This drive is marked as unable to close its tray. Push the tray in by hand."
    assert drive.cmds == [] and drive.reads == 0  # nothing ran, not even a state read
    with pytest.raises(HTTPException) as e:
        run_test({"action": "close"})
    assert e.value.status_code == 409 and "marked as unable" in e.value.detail
    caps = call(server.drive_tray_caps)
    assert caps["close_unsupported_manual"] and not caps["can_test_close"] and "marked" in caps["close_hint"]
    assert server._tray_summary()["close"] == "marked_unable"
    assert call(server.drive_tray, "eject")["ok"]  # eject is unaffected
    assert stored("close")["state"] == "untested"


def test_manual_override_survives_a_success_and_validates(drive):
    call(server.drive_tray_caps_set, {"close_unsupported_manual": True})
    server._tray_store().record(server._tray_key(), "close", "works")
    assert server._tray_store().get(server._tray_key())["close_unsupported_manual"] is True
    with pytest.raises(HTTPException) as e:
        call(server.drive_tray_caps_set, {"close_unsupported_manual": "yes"})
    assert e.value.status_code == 400


# ───────────────────────── the view and the drive test state ─────────────────────────


def test_caps_view_reports_tray_state_and_hints(drive):
    caps = call(server.drive_tray_caps)
    assert caps["reported"] == {"eject": "yes", "close": "yes", "lock": "no"}
    assert caps["tray_state"] == "closed" and caps["disc_inside"] is True
    assert caps["can_test_eject"] and not caps["can_test_close"] and caps["close_hint"] == "Open the tray first."
    drive.status = OPEN
    caps = call(server.drive_tray_caps)
    assert caps["tray_state"] == "open" and caps["can_test_close"] and not caps["can_test_eject"] and caps["disc_inside"] is False
    drive.status = NO_DISC
    assert call(server.drive_tray_caps)["disc_inside"] is False


def test_caps_view_without_the_kernel_file_or_a_drive(drive, monkeypatch, tmp_path):
    monkeypatch.setattr(tray_caps, "INFO_FILE", str(tmp_path / "missing"))
    assert set(call(server.drive_tray_caps)["reported"].values()) == {"unknown"}
    assert server._tray_summary()["eject"] == "unknown"
    monkeypatch.setattr(server, "DISC_DEVICE", str(tmp_path / "nodrive"))
    drive.reads = 0
    caps = call(server.drive_tray_caps)
    assert caps["device_present"] is False and not caps["can_test_eject"] and not caps["can_test_close"] and drive.reads == 0


def test_drive_test_done_in_the_view(drive):
    assert call(server.drive_tray_caps)["drive_test_done"] is False
    run_test({"action": "eject"})
    assert call(server.drive_tray_caps)["drive_test_done"] is False  # close not tested
    drive.status = OPEN
    drive.stuck = False
    run_test({"action": "close"})
    caps = call(server.drive_tray_caps)
    assert caps["drive_test_done"] is True and caps["tested"]["close"]["state"] == "works"
    assert server._tray_summary()["close"] == "works"


def test_summary_levels(drive):
    assert server._tray_summary() == {"eject": "reported_yes", "close": "reported_yes", "close_unsupported_manual": False,
                                      "eject_needs_approval": True}


# ───────────────────────── who may use the tests ─────────────────────────


def test_assistant_keys_get_403_on_the_test_and_setting_endpoints(drive):
    for fn, arg in ((server.drive_tray_test, {"action": "eject"}), (server.drive_tray_test, {"action": "close"}),
                    (server.drive_tray_caps_set, {"close_unsupported_manual": True})):
        with pytest.raises(HTTPException) as e:
            call(fn, arg, actor=KEY)
        assert e.value.status_code == 403
    assert drive.cmds == [] and not server._tray_store().get(server._tray_key())["close_unsupported_manual"]
    assert call(server.drive_tray_caps, actor=KEY)["drive"]  # reading is fine


# ───────────────────────── the eject approval rule ─────────────────────────


def test_keyed_eject_needs_approval_until_close_is_verified(drive):
    assert server.eject_needs_approval() is True
    with pytest.raises(HTTPException) as e:
        call(server.drive_tray, "eject", actor=KEY)
    assert e.value.status_code == 403 and drive.cmds == []
    assert call(server.drive_tray, "close", actor=KEY)["ok"]  # close never needed approval
    # a passing Test close lifts it
    drive.status = OPEN
    run_test({"action": "close"})
    assert server.eject_needs_approval() is False
    drive.status = DISC_OK
    res = call(server.drive_tray, "eject", actor=KEY)
    assert res["ok"] and res["tray"]["eject_needs_approval"] is False
    assert call(server.drive_tray_caps)["approval_rule"].startswith("Assistants can eject without approval")


def test_approval_returns_after_a_failed_test_close_or_the_manual_override(drive):
    drive.status = OPEN
    run_test({"action": "close"})
    assert server.eject_needs_approval() is False
    drive.status, drive.stuck = OPEN, True  # a later Test close fails
    run_test({"action": "close"})
    assert server.eject_needs_approval() is True
    with pytest.raises(HTTPException) as e:
        call(server.drive_tray, "eject", actor=KEY)
    assert e.value.status_code == 403
    drive.status, drive.stuck = OPEN, False
    run_test({"action": "close"})
    assert server.eject_needs_approval() is False
    call(server.drive_tray_caps_set, {"close_unsupported_manual": True})
    assert server.eject_needs_approval() is True
    assert call(server.drive_tray_caps)["approval_rule"].startswith("Assistants need your approval")


def test_kernel_report_alone_never_lifts_the_approval(drive):
    assert call(server.drive_tray_caps)["reported"]["close"] == "yes"
    assert server.eject_needs_approval() is True


# ───────────────────────── one busy rule everywhere ─────────────────────────


@pytest.fixture()
def burning(monkeypatch):
    job = server.Job(id="burn00000001", kind="burn", title="Burn the teapot", cmd=[], cwd="/", uses_drive=True, status="running")
    monkeypatch.setitem(server.JOBS, job.id, job)
    return job


BURN_MSG = "A burn is running (job burn00000001); the tray stays shut until it finishes."


def test_busy_reason_names_the_job_and_the_lock(drive, burning, monkeypatch):
    assert server.drive_busy_reason() == BURN_MSG
    burning.status = "queued"
    assert server.drive_busy_reason() == BURN_MSG.replace("running", "queued")
    burning.status, burning.kind = "running", "calibrate-timing"
    assert server.drive_busy_reason() == BURN_MSG.replace("burn is", "calibration is")
    burning.status = "done"
    assert server.drive_busy_reason() is None
    burning.status = "running"
    burning.uses_drive = False  # a job that does not use the drive does not stop the tray
    assert server.drive_busy_reason() is None


def test_lock_without_a_job_is_busy_too(drive):
    async def go():
        async with server.DRIVE_LOCK:
            return server.drive_busy_reason()

    assert "tray stays shut" in asyncio.run(go())


@pytest.mark.parametrize("action", ["eject", "close"])
def test_every_ui_path_is_refused_while_a_burn_runs(drive, burning, action):
    drive.status = OPEN
    for fn, args in ((server.drive_tray, (action,)), (server.drive_tray_test, ({"action": action},))):
        with pytest.raises(HTTPException) as e:
            call(fn, *args)
        assert e.value.status_code == 409 and e.value.detail == BURN_MSG
    assert drive.cmds == [] and drive.reads == 0  # the drive was not even asked
    caps = call(server.drive_tray_caps)
    assert caps["busy"] and not caps["can_test_eject"] and not caps["can_test_close"]
    assert caps["tray_state"] == "busy" and caps["eject_hint"] == BURN_MSG and caps["busy_reason"] == BURN_MSG


def test_keyed_eject_is_refused_while_a_burn_runs_even_when_close_works(drive, burning):
    server._tray_store().record(server._tray_key(), "close", "works")
    assert server.eject_needs_approval() is False
    for action in ("eject", "close"):
        with pytest.raises(HTTPException) as e:
            call(server.drive_tray, action, actor=KEY)
        assert e.value.status_code == 409 and e.value.detail == BURN_MSG
    assert drive.cmds == []


def test_a_held_drive_lock_refuses_the_endpoints(drive):
    async def go():
        async with server.DRIVE_LOCK:
            out = []
            for fn, args in ((server.drive_tray, ("eject",)), (server.drive_tray, ("close",)),
                             (server.drive_tray_test, ({"action": "eject"},)), (server.drive_tray_test, ({"action": "close"},))):
                with pytest.raises(HTTPException) as e:
                    await fn(*args)
                out.append(e.value.status_code)
            return out

    assert asyncio.run(go()) == [409] * 4 and drive.cmds == []


def test_the_burns_own_auto_eject_is_the_exception(drive, burning):
    """_run_tray (what the burn job calls after a good burn) does not check the busy rule."""
    assert asyncio.run(server._run_tray("eject"))["ok"] and drive.cmds == [["eject", server.DISC_DEVICE]]
