"""Tests for closing the tray: `eject -t`, then the SCSI START STOP UNIT fallback through SG_IO (M5.9).

No real drive: the eject subprocess and fcntl.ioctl are faked. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_tray_close.py
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402


class FakeProc:
    def __init__(self, code, out=b""):
        self.returncode, self._out = code, out

    async def communicate(self):
        return self._out, None


@pytest.fixture()
def tray(monkeypatch, tmp_path):
    """Fake `eject` (set .eject to (code, output) or an exception) and a fake SG_IO (.sg: callable(fd, request, hdr))."""
    st = type("St", (), {})()
    st.eject = (0, b"")
    st.cmds = []
    st.ioctls = []
    st.sg = lambda hdr: None  # success: status stays 0
    dev = tmp_path / "sr0"
    dev.write_bytes(b"")
    monkeypatch.setattr(server, "DISC_DEVICE", str(dev))
    monkeypatch.setattr(server, "forget_disc_id_read", lambda: None)

    async def fake_exec(*cmd, **kw):
        st.cmds.append(list(cmd))
        if isinstance(st.eject, Exception):
            raise st.eject
        return FakeProc(*st.eject)

    st.status = 4  # CDS_DISC_OK: the tray is shut (CDROM_DRIVE_STATUS); a callable or a list of answers also works

    def fake_ioctl(fd, request, hdr, *a):
        if request == 0x5326:
            v = st.status
            if isinstance(v, list):
                return v.pop(0) if len(v) > 1 else v[0]
            return v() if callable(v) else v
        st.ioctls.append((request, bytes(server.drive_backend.ctypes.string_at(hdr.cmdp, hdr.cmd_len)), hdr.dxfer_direction, hdr.timeout))
        st.sg(hdr)
        return 0

    monkeypatch.setattr(server.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(server.drive_backend.fcntl, "ioctl", fake_ioctl)
    return st


def run(action):
    return asyncio.run(server._run_tray(action))


def test_fallback_not_used_when_eject_close_works(tray):
    res = run("close")
    assert res["ok"] and tray.cmds == [["eject", "-t", server.DISC_DEVICE]] and tray.ioctls == []


def test_eject_open_never_uses_the_fallback(tray):
    tray.eject = (1, b"eject: unable to eject")
    res = run("eject")
    assert not res["ok"] and "unable to eject" in res["output"] and tray.ioctls == []


def test_fallback_used_when_eject_close_fails(tray):
    tray.eject = (1, b"eject: CD-ROM tray close command failed: No such file or directory")
    res = run("close")
    assert res["ok"] and "START STOP UNIT" in res["output"]
    assert len(tray.ioctls) == 1
    request, cdb, direction, timeout = tray.ioctls[0]
    assert request == 0x2285 and cdb == bytes([0x1B, 0, 0, 0, 0x03, 0]) and direction == -1 and timeout == 15000


def test_fallback_used_when_eject_is_missing(tray):
    tray.eject = FileNotFoundError("eject")
    res = run("close")
    assert res["ok"] and len(tray.ioctls) == 1


def test_sense_data_error_text(tray):
    tray.eject = (1, b"eject: failed")

    def check_condition(hdr):
        hdr.status = 2
        sense = bytes([0x70, 0, 0x05, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x24, 0x00, 0, 0, 0, 0])
        server.drive_backend.ctypes.memmove(hdr.sbp, sense, len(sense))
        hdr.sb_len_wr = len(sense)

    tray.sg = check_condition
    res = run("close")
    assert not res["ok"]
    assert "SCSI status 0x02" in res["output"] and "illegal request" in res["output"] and "24/00" in res["output"]
    assert "eject: failed" in res["output"]


def test_plain_message_when_both_fail(tray):
    tray.eject = (1, b"eject: CD-ROM tray close command failed: No such file or directory")

    def broken(hdr):
        raise OSError(25, "Inappropriate ioctl for device")

    tray.sg = broken
    res = run("close")
    assert not res["ok"]
    out = res["output"]
    assert "Push the tray in with your finger" in out
    assert "drive_info shows no disc" in out
    assert "No such file or directory" in out and "Inappropriate ioctl" in out


def test_sg_node_is_tried_when_the_sr_node_fails(tray, monkeypatch, tmp_path):
    sg = tmp_path / "sg1"
    sg.write_bytes(b"")
    monkeypatch.setattr(server.drive_backend, "_sg_node_for", lambda dev: str(sg))
    tray.eject = (1, b"x")
    calls = []

    def first_fails(hdr):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(25, "Inappropriate ioctl for device")

    tray.sg = first_fails
    assert run("close")["ok"] and len(calls) == 2


def test_sg_node_is_not_tried_after_a_drive_error(tray, monkeypatch):
    monkeypatch.setattr(server.drive_backend, "_sg_node_for", lambda dev: "/dev/sg1")
    tray.eject = (1, b"x")
    tray.sg = lambda hdr: setattr(hdr, "status", 2)
    res = run("close")
    assert not res["ok"] and len(tray.ioctls) == 1


def test_sg_node_lookup_through_sysfs(tmp_path):
    sysfs = tmp_path / "block"
    (sysfs / "sr0/device/scsi_generic/sg1").mkdir(parents=True)
    assert server.drive_backend._sg_node_for("/dev/sr0", str(sysfs)) == "/dev/sg1"
    assert server.drive_backend._sg_node_for("/dev/sr9", str(sysfs)) == ""
