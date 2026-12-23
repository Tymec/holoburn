"""A drive that stops answering (app/drive_health.py), on the mock drive only: detection, back-off, bounded burn
checks, recovery by Check Again and by replug, and no false alarm during a job or a slow spin-up. The limits are cut to
fractions of a second, so nothing here waits long. Nothing opens a device node or runs a drive tool.

    python -m pytest -q -p no:cacheprovider tests/test_drive_hang.py
"""

import asyncio
import threading
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import drive_backend  # noqa: E402
import drive_health  # noqa: E402
import mcp_burn  # noqa: E402
import server  # noqa: E402
from assistants import current_actor  # noqa: E402
from disc_id import StuckRead  # noqa: E402
from mock_drive import controls, scenario  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, arm_fault, default_state, new_disc  # noqa: E402

LIMIT = 0.3  # seconds: every time limit of this module


def run(coro_fn, *args, **kw):
    async def go():
        tok = current_actor.set(None)
        try:
            return await coro_fn(*args, **kw)
        finally:
            current_actor.reset(tok)

    return asyncio.run(go())


@pytest.fixture()
def mock(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DISC_DEVICE", str(tmp_path / "no-such-drive"))
    monkeypatch.setattr(server, "TRAY_CAPS_FILE", tmp_path / "tray_caps.json")
    for name in ("DRIVE_PROBE_LIMIT_S", "TRAY_STATUS_LIMIT_S", "TRAY_COMMAND_LIMIT_S"):
        monkeypatch.setattr(server, name, LIMIT)
    server.forget_disc_id_read()
    drive_health.HEALTH.clear()
    st = default_state(speed=200)
    st["drive"]["profile"], st["drive"]["tray"] = "pioneer-bdr-ud03", "closed"
    st["discs"], st["drive"]["slot"] = {"d1": new_disc("dvd-r")}, "d1"
    be = MockBackend(MockState(initial=st))
    monkeypatch.setattr(drive_backend, "_backend", be)
    yield be
    with be.state.edit() as d:
        d["faults"].clear()  # lets a thread that is still waiting on the hung mock drive end
    drive_health.HEALTH.clear()
    server.forget_disc_id_read()


def hang(be, on=True):
    with be.state.edit() as d:
        if on:
            arm_fault(d, "drive_hang", once=False)
        else:
            d["faults"].pop("drive_hang", None)


def replug(be, connected):
    with be.state.edit() as d:
        controls.set_drive(d, {"connected": connected})


def commands(be):
    """Drive commands the mock was asked for, from its event log."""
    return [e for e in be.state.snapshot()["events"] if "probe" in str(e) or "read_tail" in str(e)]


def info(**kw):
    return run(server.drive_info, **kw)


def test_hung_probe_is_detected_within_the_limit(mock):
    hang(mock)
    start = time.monotonic()
    out = info()
    assert time.monotonic() - start < 3
    assert out["not_answering"] and out["device_present"]
    assert out["message"] == drive_health.MESSAGE


def test_no_further_commands_once_marked(mock):
    hang(mock)
    info()
    before = len(commands(mock))
    for _ in range(3):
        assert info()["not_answering"]
    assert run(server.read_drive_disc_id)["status"] == "no_answer"
    assert run(server._tray_status) is None
    assert run(server.drive_tray_caps)["not_answering"]  # Eject and Close stay greyed out
    assert run(server._run_tray, "eject") == {"ok": False, "output": drive_health.MESSAGE}
    assert len(commands(mock)) == before
    assert mock.state.snapshot()["drive"]["tray"] == "closed"


def test_check_again_asks_once_more(mock):
    hang(mock)
    info()
    assert info(retry=True)["not_answering"]  # still hung: marked again
    hang(mock, False)
    assert info()["not_answering"]  # only the owner or a replug asks again
    assert not info(retry=True).get("not_answering")


def test_replug_is_noticed(mock):
    hang(mock)
    info()
    replug(mock, False)
    assert info()["device_present"] is False
    replug(mock, True)
    out = info()
    assert out["device_present"] and not out.get("not_answering")


def test_hung_tray_read_marks_and_is_not_repeated(mock):
    hang(mock)
    assert run(server._tray_status) is None
    assert server._drive_stuck()
    assert drive_health.HEALTH.retry() is False  # the thread is still stuck: nothing new is started
    hang(mock, False)
    server._tray_call[1].join(2)
    assert drive_health.HEALTH.retry() is True


def test_the_tray_of_a_replugged_drive_is_read_again(mock, monkeypatch):
    stuck = threading.Event()  # a read that stays in the kernel after the unplug
    monkeypatch.setattr(mock, "tray_status", stuck.wait)

    async def go():
        tok = current_actor.set(None)
        try:
            assert await server._tray_status() is None
            assert server._drive_stuck()
            monkeypatch.setattr(mock, "tray_status", lambda: 4)
            replug(mock, False)
            assert server._drive_stuck()
            replug(mock, True)
            return await server._tray_status()
        finally:
            current_actor.reset(tok)

    try:
        assert asyncio.run(go()) == 4  # one event loop, as in the server
        assert not server._drive_stuck()
    finally:
        stuck.set()


def test_hung_tray_command_is_bounded_and_not_recorded(mock):
    hang(mock)
    assert run(server._run_tray, "eject") == {"ok": False, "output": drive_health.MESSAGE}
    assert server._drive_stuck()
    assert not server._tray_store().get(server._tray_key()).get("close_unsupported_manual")


def test_read_that_cannot_be_killed_marks(mock):
    hang(mock)
    with pytest.raises(StuckRead):
        server._read_drive_tail()
    assert server._drive_stuck()
    with pytest.raises(drive_health.DriveNotAnswering):
        server._read_drive_tail()


def test_a_read_timeout_that_can_be_killed_is_not_a_hang(mock):
    with mock.state.edit() as d:
        arm_fault(d, "read_tail_timeout")
        d["discs"]["d1"].update(state="finalized", written_sectors=1000)
    with pytest.raises(subprocess.TimeoutExpired):
        server._read_drive_tail()
    assert not server._drive_stuck()


@pytest.mark.parametrize("state", ["blank", "empty", "open", "slow"])
def test_normal_slow_or_empty_is_not_a_hang(mock, state):
    with mock.state.edit() as d:
        if state == "empty":
            d["discs"], d["drive"]["slot"] = {}, None
        elif state == "open":
            d["drive"]["tray"] = "open"
        elif state == "slow":
            arm_fault(d, "probe_hang", {"s": LIMIT / 3})  # spin-up: slow, but it answers
    assert not info().get("not_answering")
    assert not server._drive_stuck()


def test_burn_preflight_and_burn_refuse_in_bounded_time(mock, monkeypatch, tmp_path):
    iso = tmp_path / "out" / "disc.iso"
    iso.parent.mkdir()
    iso.write_bytes(b"\0" * 2048 * 32)
    monkeypatch.setattr(server, "_resolve_iso", lambda item_id: iso)
    hang(mock)
    start = time.monotonic()
    pre = run(mcp_burn.burn_preflight, server, "x")
    assert drive_health.MESSAGE in pre["problems"]
    with pytest.raises(drive_health.DriveNotAnswering) as err:
        run(server.burn_iso, "x", speed=2, engine="growisofs", dummy=True, eject_after=False,
            force_override=False, burn_pin="", disc="")
    assert err.value.status_code == 503
    assert time.monotonic() - start < 5


def test_a_running_job_is_never_judged_hung(mock, monkeypatch):
    class Job:
        uses_drive, status, _spawned, _py_task = True, "running", True, None

    monkeypatch.setitem(server.JOBS, "burning", Job())
    server._drive_hung("test")
    assert not server._drive_stuck()


@pytest.mark.parametrize("name", ["drive-hang", "drive-hang-replug"])
def test_scenarios_are_listed_and_load(name):
    state = MockState(initial=default_state(speed=200))
    assert name in {s["name"] for s in scenario.list_scenarios(state)}
    scn = scenario.read_scenario(state, name)
    scn.pop("script", None)  # no timer threads in a test
    scenario.apply(state, scn)
    assert "drive_hang" in state.snapshot()["faults"]


# ------------------------------------------------------------ the real backend's wake read, with stand-in programs


@pytest.fixture()
def real(monkeypatch, tmp_path):
    """A RealBackend whose `python3 -m discprobe` and dvd+rw-mediainfo are stand-ins that log their calls."""
    log = tmp_path / "calls"
    log.write_text("")
    text = tmp_path / "probe.txt"
    text.write_text("Drive: TEST\n")
    for name, body in (("python3", f"cat {text}"), ("dvd+rw-mediainfo", "echo media")):
        tool = tmp_path / "bin" / name
        tool.parent.mkdir(exist_ok=True)
        tool.write_text(f"#!/bin/sh\necho {name} >> {log}\n{body}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setattr(drive_backend, "WAKE_TIMEOUT_S", 5.0)
    drive_health.HEALTH.clear()

    def wake(code):
        monkeypatch.setattr(drive_backend, "_WAKE_CODE", f"open({str(log)!r}, 'a').write('wake\\n')\n{code}")

    wake("")
    be = drive_backend.RealBackend(str(tmp_path / "sr0"))
    be.wake, be.text, be.calls = wake, text, lambda: log.read_text().split()
    yield be
    drive_health.HEALTH.clear()


@pytest.mark.parametrize("code", ["", "raise OSError('blank disc')"])
def test_the_disc_is_woken_before_the_probe(real, code):
    real.wake(code)
    assert run(real.probe_raw) == ("Drive: TEST\n", "media\n")
    assert real.calls() == ["wake", "python3", "dvd+rw-mediainfo"]


def test_no_probe_when_the_wake_read_does_not_come_back(real, monkeypatch):
    monkeypatch.setattr(drive_backend, "WAKE_TIMEOUT_S", LIMIT)
    real.wake("import time; time.sleep(30)")
    with pytest.raises(drive_health.DriveNotAnswering):
        run(real.probe_raw)
    assert "python3" not in real.calls()


@pytest.mark.parametrize("line", ["READ(10) timed out after 4s. Close other", "READ TOC skipped after info timeout. Close"])
def test_a_probe_that_gave_up_is_checked_with_one_read(real, monkeypatch, line):
    real.text.write_text(f"Drive: TEST\n{line}\n")
    raw, mediainfo = run(real.probe_raw)  # the drive answers: a damaged disc, not a hang
    assert line in raw and mediainfo == ""
    assert real.calls() == ["wake", "python3", "wake"]
    # The second read hangs: the drive is not answering.
    count = real.text.with_name("calls")
    count.write_text("")
    monkeypatch.setattr(drive_backend, "WAKE_TIMEOUT_S", 2.0)
    real.wake(f"import time; time.sleep(30 if open({str(count)!r}).read().count('wake') > 1 else 0)")
    with pytest.raises(drive_health.DriveNotAnswering):
        run(real.probe_raw)
    assert "dvd+rw-mediainfo" not in real.calls()


def test_the_wake_code_reads_only_a_loaded_disc(tmp_path):
    """The real code, with the status ioctl answered by hand: no disc means no read."""
    img = tmp_path / "img"
    img.write_bytes(b"\0" * 8192)
    for status, reads in ((1, 0), (2, 0), (3, 0), (4, 1)):
        fake = (
            "import fcntl, os\nn = []\n"
            f"fcntl.ioctl = lambda *a: {status}\n"
            "os.O_DIRECT = 0\n"
            "os.preadv = lambda *a: n.append(a)\n"
        )
        out = subprocess.run(
            [sys.executable, "-I", "-c", fake + drive_backend._WAKE_CODE + "print(len(n))", str(img), "0"],
            capture_output=True, text=True, timeout=20,
        )
        assert out.stdout.strip() == str(reads), out.stderr
