"""The DriveBackend seam (docs/specs/mock-drive.md, section 2, WP1): a fake backend drives drive_info, the tray test and
the disc-ID read, so nothing here opens a device node, runs a tool or sends an ioctl. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_drive_backend.py
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import disc_id  # noqa: E402
import drive_backend  # noqa: E402
import server  # noqa: E402
import tray_caps  # noqa: E402
from assistants import current_actor  # noqa: E402
from test_disc_id import SECTORS, sparse_iso  # noqa: E402

INFO = "drive name:\t\tsr0\nCan open tray:\t\t1\nCan close tray:\t\t1\nCan lock tray:\t\t0\n"


class FakeBackend:
    """A drive made of attributes: .here, .raw / .mediainfo (probe text), .status (CDS_*), .tail (disc tail bytes)."""

    name = "fake"
    device = "fake:/dev/sr0"

    def __init__(self) -> None:
        self.here = True
        self.raw, self.mediainfo = "", ""
        self.status = tray_caps.CDS_DISC_OK
        self.tail = b""
        self.probes, self.tray_cmds, self.tail_reads = 0, [], 0

    def present(self) -> bool:
        return self.here

    async def probe_raw(self):
        self.probes += 1
        return self.raw, self.mediainfo

    def proc_cdrom_info(self) -> str:
        return INFO

    def tray_status(self):
        return self.status

    async def tray_command(self, action):
        self.tray_cmds.append(action)
        self.status = tray_caps.CDS_TRAY_OPEN if action == "eject" else tray_caps.CDS_NO_DISC
        return {"ok": True, "output": f"fake {action}"}

    def read_tail(self, timeout: float) -> bytes:
        self.tail_reads += 1
        return self.tail

    def job_command(self, kind, cmd):
        return cmd

    def env(self):
        return {}


@pytest.fixture()
def fake(monkeypatch, tmp_path):
    fb = FakeBackend()
    monkeypatch.setattr(drive_backend, "_backend", fb)
    # Anything that slips past the backend must not reach a real drive.
    monkeypatch.setattr(server, "DISC_DEVICE", str(tmp_path / "no-such-drive"))
    monkeypatch.setattr(server, "TRAY_VERIFY_S", 0.05)
    monkeypatch.setattr(server, "TRAY_POLL_S", 0.01)
    server.forget_disc_id_read()
    yield fb
    server.forget_disc_id_read()


def run(coro_fn, *args, **kw):
    async def go():
        tok = current_actor.set(None)
        try:
            return await coro_fn(*args, **kw)
        finally:
            current_actor.reset(tok)

    return asyncio.run(go())


def written_dvd(fake: FakeBackend, tmp_path: Path, iso_id: str = "SEAMAAAA") -> None:
    iso = sparse_iso(tmp_path / "disc.iso", SECTORS)
    assert disc_id.stamp_iso(iso, iso_id, "hint")
    fake.tail = disc_id.read_tail(iso)
    fake.raw = "Drive: FAKE DVDRW 1.00\nMedia: DVD-R\nMID: FAKEMID01\n"


def test_drive_info_without_a_drive_never_probes(fake):
    fake.here = False
    res = run(server.drive_info, read_disc_id=True)
    assert res["device_present"] is False and res["busy"] is False
    assert fake.probes == 0 and fake.tail_reads == 0
    assert res["tray"]["close"] == "reported_yes"  # from the backend's cdrom info text


def test_drive_info_parses_the_backend_probe_and_reads_the_disc_id(fake, tmp_path):
    written_dvd(fake, tmp_path)
    res = run(server.drive_info, read_disc_id=True)
    assert res["device_present"] is True and fake.probes == 1
    assert res["drive_model"] == "FAKE DVDRW 1.00" and res["no_disc"] is False and res["is_blank"] is False
    assert res["disc_id"] == "SEAMAAAA" and fake.tail_reads == 1


def test_drive_info_with_no_disc(fake):
    fake.raw = "Drive: FAKE DVDRW 1.00\nThe drive finds no disc.\n"
    res = run(server.drive_info, read_disc_id=True)
    assert res["no_disc"] is True and fake.tail_reads == 0


def test_disc_id_endpoint_reads_through_the_backend(fake, tmp_path):
    written_dvd(fake, tmp_path, "SEAMBBBB")
    res = run(server.drive_disc_id)
    assert res["disc_id"] == "SEAMBBBB" and fake.tail_reads == 1


def test_disc_id_endpoint_without_a_drive(fake):
    fake.here = False
    res = run(server.drive_disc_id)
    assert res["status"] == "no_drive" and fake.tail_reads == 0 and fake.probes == 0


def test_tray_test_runs_on_the_backend(fake):
    res = run(server.drive_tray_test, {"action": "eject"})
    assert res["ok"] and res["result"] == "works" and fake.tray_cmds == ["eject"]
    assert res["caps"]["tray_state"] == "open" and res["caps"]["reported"]["close"] == "yes"
    res = run(server.drive_tray_test, {"action": "close"})
    assert res["ok"] and res["result"] == "works" and res.get("caps", {}).get("tray_state") == "closed"
    assert fake.tray_cmds == ["eject", "close"]


def test_tray_test_refused_without_a_drive(fake):
    fake.here = False
    with pytest.raises(server.HTTPException):
        run(server.drive_tray_test, {"action": "eject"})
    assert fake.tray_cmds == []


def test_real_backend_defaults(monkeypatch, tmp_path):
    dev = tmp_path / "sr0"
    rb = drive_backend.RealBackend(lambda: str(dev), env=lambda: {"A": "1"})
    assert rb.name == "real" and rb.device == str(dev) and not rb.present()
    dev.write_bytes(b"")
    assert rb.present()
    cmd = ["growisofs", "-Z", f"{dev}=x.iso"]
    assert rb.job_command("burn", cmd) is cmd and rb.env() == {"A": "1"}
    monkeypatch.setattr(tray_caps, "INFO_FILE", str(tmp_path / "missing"))
    assert rb.proc_cdrom_info() == ""
    assert rb.tray_status() is None  # a regular file has no CDROM_DRIVE_STATUS
    # The server installs a RealBackend that follows DISC_DEVICE.
    assert isinstance(server._drive(), drive_backend.RealBackend)
    monkeypatch.setattr(server, "DISC_DEVICE", str(dev))
    assert server._drive().device == str(dev) and server._drive().present()


def test_the_capacity_comes_from_the_drive_before_the_block_device(monkeypatch, tmp_path):
    """Right after a burn with the tray kept closed the block device still has the previous disc's size: a BD-RE read as
    the earlier 2,295,104-sector DVD (2026-12-20). The drive's READ CAPACITY is asked first."""
    import subprocess
    import drive_backend as db

    dev = tmp_path / "sr0"
    dev.write_bytes(b"\0" * 2048 * 4)  # a stale 4-sector "block device"
    monkeypatch.setattr(db.shutil, "which", lambda name: "/usr/bin/dvd+rw-mediainfo")
    out = " Track Size:            12219392*2KB\nREAD CAPACITY:          12219392*2048=25025314816\n"
    monkeypatch.setattr(db.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out))
    backend = db.RealBackend(lambda: str(dev))
    assert backend.capacity_sectors() == 12_219_392
    monkeypatch.setattr(db.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout=":-( no media"))
    assert backend.capacity_sectors() == 4  # no answer from the drive: the block device size, as before
