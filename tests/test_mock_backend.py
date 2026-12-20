"""The mock drive (docs/specs/mock-drive.md, section 3, WP2): rendered tool text read by the app's real parsers for
every disc type, the tray matrix per drive profile (through server._run_tray), the state lock, and backend selection.
Nothing here opens a device node, runs a drive tool or sends an ioctl. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_mock_backend.py
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import drive_backend  # noqa: E402
import server  # noqa: E402
import tray_caps  # noqa: E402
from assistants import current_actor  # noqa: E402
from bluray import analyze_drive_media  # noqa: E402
from mock_drive import profiles, render  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, arm_fault, default_state, new_disc  # noqa: E402


def run(coro_fn, *args, **kw):
    async def go():
        tok = current_actor.set(None)
        try:
            return await coro_fn(*args, **kw)
        finally:
            current_actor.reset(tok)

    return asyncio.run(go())


def make_state(profile="pioneer-bdr-ud03", disc="dvd-r", tray="closed", **disc_over):
    st = default_state(speed=200)
    st["drive"]["profile"] = profile
    st["drive"]["tray"] = tray
    if disc is None:
        st["discs"], st["drive"]["slot"] = {}, None
    else:
        st["discs"] = {"d1": new_disc(disc, **disc_over)}
        st["drive"]["slot"] = "d1"
    return st


@pytest.fixture()
def mock(monkeypatch, tmp_path):
    """Install a MockBackend (UD03, blank DVD-R, speed 200). Returns a setter: mock(state_dict) -> backend."""
    monkeypatch.setattr(server, "DISC_DEVICE", str(tmp_path / "no-such-drive"))
    monkeypatch.setattr(server, "TRAY_CAPS_FILE", tmp_path / "tray_caps.json")
    monkeypatch.setattr(server, "TRAY_VERIFY_S", 0.1)
    monkeypatch.setattr(server, "TRAY_POLL_S", 0.01)
    server.forget_disc_id_read()

    def install(state=None):
        be = MockBackend(MockState(initial=state or make_state()))
        monkeypatch.setattr(drive_backend, "_backend", be)
        return be

    install()
    yield install
    server.forget_disc_id_read()


# ---------------------------------------------------------------- parser round trip, every disc type

# type -> (guardrail status, media_class, format, is_blank). Disc type never blocks: only a written write-once disc
# is "warn" with burn_allowed false.
EXPECTED = {
    "dvd-r": ("ok", "dvd-r", "dvd", True),
    "dvd-r-cmc": ("ok", "dvd-r", "dvd", True),
    "dvd+r": ("ok", "dvd-r", "dvd", True),
    "dvd-rw": ("info", "dvd-rw", "dvd", True),
    "dvd+rw": ("info", "dvd-rw", "dvd", True),
    "dvd-ram": ("info", "dvd-rw", "dvd", True),
    "dvd+r-dl": ("info", "dvd-r-dl", "dvd", True),
    "bd-r-htl": ("ok", "bd-r-htl", "bdr", True),
    "bd-r-lth": ("info", "bd-r-lth", "bdr", True),
    "bd-re": ("info", "bd-re", "bdr", True),
    "bd-r-dl": ("info", "bd-r-dl", "bdr", True),
    "cd-r": ("info", "cd", "cd", True),
    "cd-rw": ("info", "cd", "cd", True),
    "cd-r-74": ("info", "cd", "cd", True),
    "written-holoburn": ("warn", "dvd-r", "dvd", False),
    "written-unknown-id": ("warn", "dvd-r", "dvd", False),
    "written-foreign": ("warn", "dvd-r", "dvd", False),
    "written-bd": ("warn", "bd-r-htl", "bdr", False),
    "unreadable": ("warn", "dvd-r", "dvd", False),
    "scratched": ("warn", "dvd-r", "dvd", False),
}


def test_every_disc_type_has_an_expectation():
    assert set(EXPECTED) == set(profiles.DISC_TYPES) and len(EXPECTED) == 20


@pytest.mark.parametrize("tid", sorted(EXPECTED))
def test_probe_text_parses_to_the_right_guardrail(mock, tid):
    be = mock(make_state(disc=tid))
    snap = run(server._probe_drive_snapshot)
    status, mclass, fmt, blank = EXPECTED[tid]
    gr = snap["guardrail"]
    assert (gr["status"], gr["media_class"], gr["format"], snap["is_blank"]) == (status, mclass, fmt, blank), gr
    assert snap["no_disc"] is False
    assert snap["drive_model"] == "PIONEER BD-RW   BDR-UD03 rev 1.14"
    assert gr["burn_allowed"] is (status != "warn")
    t = profiles.DISC_TYPES[tid]
    assert snap["media_type"].startswith(t["profile"][1])
    if t.get("mid") and t["family"] != "cd":
        assert snap["mid"] and snap["mid"].split("/")[0] in t["mid"]
    if blank:
        if t.get("write_type") == "packet":  # the drive counts 32 blocks per 39 of the ATIP capacity (BDR-UD03)
            assert snap["free_sectors"] == t["atip_sectors"]  # the app uses the ATIP capacity for a disc-at-once burn
            assert gr["track_free_blocks"] == (t["atip_sectors"] // 39) * 32
        else:
            assert snap["free_sectors"] == t["sectors"]
    assert gr["is_rewritable"] is (mclass in ("dvd-rw", "bd-re") or tid == "cd-rw")
    assert gr["is_dual_layer"] is (mclass in ("dvd-r-dl", "bd-r-dl"))
    assert gr["is_lth"] is (mclass == "bd-r-lth")
    assert be.state.snapshot()["events"], "the probe is logged"


@pytest.mark.parametrize("tid", ["dvd-r", "bd-r-htl"])
def test_write_speeds_come_from_the_profile(mock, tid):
    mock(make_state(disc=tid))
    snap = run(server._probe_drive_snapshot)
    assert snap["write_speeds"] == ([2, 4, 6, 8] if tid == "dvd-r" else [2, 4, 6])
    mock(make_state(profile="lg-gh24nsd5", disc="dvd-r"))
    assert run(server._probe_drive_snapshot)["write_speeds"] == [4, 8, 16, 24]


def test_mediainfo_alone_gives_the_same_class():
    """bluray.analyze_drive_media on the dvd+rw-mediainfo text only (as when disc-probe prints nothing useful)."""
    for tid in ("dvd-r", "bd-r-htl", "bd-r-lth", "bd-re", "bd-r-dl", "dvd+r-dl"):
        mi = render.mediainfo(make_state(disc=tid))
        gr = analyze_drive_media(no_disc=False, is_blank=True, media_type=None, mid=None, free_sectors=None,
                                 raw_mediainfo=mi)
        assert gr["media_class"] == EXPECTED[tid][1], (tid, gr)


def test_bd_r_in_a_dvd_only_drive_is_not_recognised(mock):
    mock(make_state(profile="lg-gh24nsd5", disc="bd-r-htl"))
    snap = run(server._probe_drive_snapshot)
    assert snap["no_disc"] is True and snap["guardrail"]["status"] == "empty"


def test_no_disc_with_the_tray_closed(mock):
    mock(make_state(disc=None))
    snap = run(server._probe_drive_snapshot)
    assert snap["no_disc"] is True and snap["guardrail"]["status"] == "empty"


def test_open_tray_reads_as_no_disc(mock):
    mock(make_state(tray="open"))
    snap = run(server._probe_drive_snapshot)
    assert snap["no_disc"] is True and snap["guardrail"]["status"] == "empty"


def test_real_format_lth_mid_is_detected(mock):
    mock(make_state(disc="bd-r-htl", mid="VERBAT/IML/0"))
    snap = run(server._probe_drive_snapshot)
    assert snap["guardrail"]["is_lth"] is True


def test_no_media_fault_once(mock):
    be = mock()
    with be.state.edit() as d:
        arm_fault(d, "no_media")
    assert run(server._probe_drive_snapshot)["no_disc"] is True
    assert run(server._probe_drive_snapshot)["no_disc"] is False  # used up
    assert "d1" in be.state.snapshot()["discs"]


def test_busy_drive_fault(mock):
    be = mock()
    with be.state.edit() as d:
        arm_fault(d, "busy_drive")
    snap = run(server._probe_drive_snapshot)
    assert "Device or resource busy" in snap["raw"]


def test_spinup_after_close_reports_not_ready():
    st = make_state()
    st["drive"]["closed_at"] = 1000.0
    assert render.condition(st, now=1000.0) == "loading"
    assert render.condition(st, now=1000.0 + render.SPINUP_S / 200 + 0.001) == "disc"
    assert profiles.DP_LOADING in render.discprobe_info(st, now=1000.0)


# ---------------------------------------------------------------- acceptance: drive_info with HOLOBURN_MOCK=1


def test_select_backend_follows_holoburn_mock(monkeypatch, tmp_path):
    real = drive_backend.RealBackend("/dev/null")
    monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
    assert drive_backend.select_backend(real, tmp_path) is real
    monkeypatch.setenv("HOLOBURN_MOCK", "true")  # only "1" turns it on; any other value exits
    with pytest.raises(SystemExit):
        drive_backend.select_backend(real, tmp_path)
    monkeypatch.setenv("HOLOBURN_MOCK", "1")
    be = drive_backend.select_backend(real, tmp_path)
    assert isinstance(be, MockBackend) and be.name == "mock" and be.device == "mock:" + os.environ.get("DISC_DEVICE", "/dev/sr0")
    assert (tmp_path / "mock" / "state.json").exists()
    assert be.env()["HOLOBURN_MOCK_STATE"] == str(tmp_path / "mock" / "state.json")
    argv = be.job_command("burn", ["growisofs", "-Z", "/dev/sr0=x.iso"])
    assert drive_backend.is_wrapped(argv) and argv[2] == "mock_drive.burner" and argv[-2:] == ["-Z", "/dev/sr0=x.iso"]


def test_server_under_holoburn_mock_shows_the_ud03_with_a_blank_dvd_r(tmp_path):
    """A fresh server process with HOLOBURN_MOCK=1: get_backend() is the mock, drive_info shows the acceptance state."""
    code = (
        # The start-up check refuses a container with a real drive node. A CI runner can have /dev/sg0, so hide /dev here
        # (the check itself is covered by test_mock_safety).
        "import glob; _g = glob.glob; glob.glob = lambda p, *a, **k: [] if str(p).startswith('/dev/') else _g(p, *a, **k)\n"
        "import asyncio, json, sys; sys.path.insert(0, 'app'); import server, drive_backend\n"
        "from assistants import current_actor\n"
        "async def go():\n"
        "    current_actor.set(None)\n"
        "    return await server.drive_info(read_disc_id=True)\n"
        "res = asyncio.run(go())\n"
        "print(json.dumps({'backend': drive_backend.get_backend().name, 'model': res['drive_model'],\n"
        "  'media': res['media_type'], 'mid': res['mid'], 'blank': res['is_blank'], 'gr': res['guardrail']['status'],\n"
        "  'close': res['tray']}))\n"
    )
    env = {**os.environ, "HOLOBURN_MOCK": "1", "HOLOBURN_DATA_DIR": str(tmp_path), "HOLOBURN_MOCK_SPEED": "200"}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["backend"] == "mock" and "BDR-UD03" in res["model"]
    assert res["media"].startswith("DVD-R Sequential") and res["mid"] == "MCC 03RG20"
    assert res["blank"] is True and res["gr"] == "ok"


def test_drive_info_reads_the_disc_id_of_a_written_holoburn_disc(mock):
    mock(make_state(disc="written-holoburn"))
    res = run(server.drive_info, read_disc_id=True)
    assert res["disc_id"] == profiles.SEED_HOLOBURN_ID and res["disc_id_status"] != "unreadable"
    assert res["guardrail"]["status"] == "warn"


def test_foreign_disc_has_no_disc_id(mock):
    mock(make_state(disc="written-foreign"))
    res = run(server.drive_info, read_disc_id=True)
    assert res.get("disc_id") is None and res["disc_id_status"] != "stamped"


def test_unreadable_disc_times_out(mock):
    mock(make_state(disc="unreadable"))
    res = run(server.drive_info, read_disc_id=True)
    assert res["disc_id_status"] == "unreadable"


def test_disconnected_drive(mock):
    be = mock()
    with be.state.edit() as d:
        d["drive"]["connected"] = False
    res = run(server.drive_info, read_disc_id=True)
    assert res["device_present"] is False
    with pytest.raises(OSError):
        be.read_tail(1.0)


# ---------------------------------------------------------------- tray matrix per profile

# profile -> (/proc "can close tray", eject ok, close ok, tray_status readable, disc left in the slot after eject)
TRAY = {
    "pioneer-bdr-ud03": ("yes", True, False, True, True),
    "lg-gh24nsd5": ("yes", True, True, True, True),
    "asus-sdrw-slim": ("no", True, False, True, True),
    "slot-loader": ("no", True, False, False, False),
    "flaky-usb": ("yes", True, True, True, True),
}


@pytest.mark.parametrize("pid", sorted(TRAY))
def test_tray_matrix(mock, pid):
    reported, eject_ok, close_ok, status_ok, keeps_disc = TRAY[pid]
    be = mock(make_state(profile=pid))
    assert tray_caps.parse_info(be.proc_cdrom_info(), be.device)["close"] == reported
    assert (be.tray_status() == tray_caps.CDS_DISC_OK) if status_ok else (be.tray_status() is None)

    res = run(server._run_tray, "eject")
    assert res["ok"] is eject_ok
    st = be.state.snapshot()
    assert st["drive"]["tray"] == "open" and (st["drive"]["slot"] == "d1") is keeps_disc
    if status_ok:
        assert be.tray_status() == tray_caps.CDS_TRAY_OPEN

    res = run(server._run_tray, "close")
    assert res["ok"] is close_ok, res
    assert be.state.snapshot()["drive"]["tray"] == ("closed" if close_ok else "open")
    rec = server._tray_store().get(server._tray_key())
    assert rec["eject"]["state"] == "works"
    if status_ok:  # without a readable tray state a failed close is not recorded (closed_before is unknown)
        assert rec["close"]["state"] == ("works" if close_ok else "failed")


def test_ud03_close_fails_exactly_as_m59(mock):
    be = mock(make_state(tray="open"))
    res = run(server._run_tray, "close")
    out = res["output"]
    assert res["ok"] is False and "verified" not in res
    assert out.startswith(drive_backend.TRAY_CLOSE_HELP)
    assert "eject: CD-ROM tray close command failed: No such file or directory" in out
    assert "SCSI close failed: SCSI status 0x02, sense key 0x5 (illegal request), ASC/ASCQ 24/00" in out
    assert be.state.snapshot()["drive"]["tray"] == "open" and be.tray_status() == tray_caps.CDS_TRAY_OPEN
    rec = server._tray_store().get(server._tray_key())
    assert rec["close"]["state"] == "failed"


def test_tray_test_endpoint_on_the_ud03(mock):
    mock()
    assert run(server.drive_tray_test, {"action": "eject"})["result"] == "works"
    res = run(server.drive_tray_test, {"action": "close"})
    assert res["ok"] is False and res["result"] == "failed"
    assert res["caps"]["reported"]["close"] == "yes"


def test_close_fault_still_open(mock):
    be = mock(make_state(profile="lg-gh24nsd5", tray="open"))
    with be.state.edit() as d:
        arm_fault(d, "tray_close", {"mode": "still_open"})
    res = run(server._run_tray, "close")
    assert res["ok"] is False and res["output"] == server.TRAY_STILL_OPEN.format(s=int(server.TRAY_VERIFY_S))
    assert run(server._run_tray, "close")["ok"] is True  # the fault was once


def test_close_fault_refuse_and_eject_fail(mock):
    be = mock(make_state(profile="lg-gh24nsd5"))
    with be.state.edit() as d:
        arm_fault(d, "eject_fail")
        arm_fault(d, "tray_close", {"mode": "refuse"}, once=False)
    res = run(server._run_tray, "eject")
    assert res["ok"] is False and profiles.EJECT_FAILED in res["output"]
    assert be.state.snapshot()["drive"]["tray"] == "closed"
    assert run(server._run_tray, "eject")["ok"] is True
    for _ in range(2):
        assert run(server._run_tray, "close")["ok"] is False


def test_tray_status_none_fault(mock):
    be = mock()
    with be.state.edit() as d:
        arm_fault(d, "tray_status_none")
    assert be.tray_status() is None and be.tray_status() == tray_caps.CDS_DISC_OK


def test_no_drive_profile():
    be = MockBackend(MockState(initial=make_state(profile="none")))
    assert be.present() is False and be.tray_status() is None and be.proc_cdrom_info() == ""
    assert run(be.tray_command, "eject")["ok"] is False


def test_read_tail_fault_and_blank(mock):
    be = mock(make_state(disc="written-holoburn"))
    with be.state.edit() as d:
        arm_fault(d, "read_tail_timeout")
    with pytest.raises(subprocess.TimeoutExpired):
        be.read_tail(1.0)
    assert len(be.read_tail(1.0)) == 32 * 2048
    mock()
    with pytest.raises(OSError):
        drive_backend.get_backend().read_tail(1.0)  # a blank disc has nothing to read


# ---------------------------------------------------------------- state lock


def _bump(state: MockState, n: int) -> None:
    for _ in range(n):
        with state.edit() as d:
            d["speed"] = d["speed"]  # touch
            d.setdefault("counter", 0)
            d["counter"] += 1


def test_state_lock_in_memory_threads():
    st = MockState(initial=default_state(speed=200))
    threads = [threading.Thread(target=_bump, args=(st, 200)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert st.snapshot()["counter"] == 1600


def test_state_lock_file_shared_between_instances_and_processes(tmp_path):
    path = tmp_path / "mock" / "state.json"
    a = MockState(path, initial=default_state(speed=200))
    b = MockState(path)  # a second instance: its own thread lock, so only the file lock keeps them apart
    threads = [threading.Thread(target=_bump, args=(s, 100)) for s in (a, b, a, b)]
    code = ("import sys; sys.path.insert(0, 'app'); from mock_drive.state import MockState\n"
            f"s = MockState({str(path)!r})\n"
            "for _ in range(100):\n"
            "    with s.edit() as d:\n"
            "        d['counter'] = d.get('counter', 0) + 1\n")
    procs = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(p.wait(timeout=60) == 0 for p in procs)
    assert a.snapshot()["counter"] == 600 and b.snapshot()["counter"] == 600


def test_failed_edit_changes_nothing():
    st = MockState(initial=default_state(speed=200))
    with pytest.raises(RuntimeError):
        with st.edit() as d:
            d["speed"] = 1
            raise RuntimeError("boom")
    assert st.speed() == 200


def test_events_are_capped():
    st = MockState(initial=default_state(speed=200))
    with st.edit() as d:
        for i in range(250):
            arm_fault(d, "verify_fail", {"i": i})
    assert len(st.snapshot()["events"]) == 200
