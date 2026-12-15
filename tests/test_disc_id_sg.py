"""Reading the disc ID with SCSI commands: after a burn that did not move the tray the kernel still sees the blank
disc, the drive sees the finished one."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import disc_id  # noqa: E402


def _fake_drive(disc: bytes):
    def fake(fd, cdb, length):
        if cdb[0] == 0x25:
            return (len(disc) // 2048 - 1).to_bytes(4, "big") + (2048).to_bytes(4, "big")
        assert cdb[0] == 0x28
        lba = int.from_bytes(cdb[2:6], "big")
        count = int.from_bytes(cdb[7:9], "big")
        assert count <= 16
        return disc[lba * 2048:(lba + count) * 2048]
    return fake


def test_read_tail_sg_reads_the_last_sectors(tmp_path, monkeypatch):
    disc = bytes(range(256)) * 8 * 100  # 100 sectors
    f = tmp_path / "fake"
    f.write_bytes(b"x")
    monkeypatch.setattr(disc_id, "_sg_cmd", _fake_drive(disc))
    assert disc_id.read_tail_sg(f, 32) == disc[-32 * 2048:]


def test_read_tail_sg_finds_the_id(tmp_path, monkeypatch):
    block = disc_id.build_tail_block("LI4KPEJB", "HSWLS7QX", "goku")
    disc = bytes(90 * 2048) + block
    f = tmp_path / "fake"
    f.write_bytes(b"x")
    monkeypatch.setattr(disc_id, "_sg_cmd", _fake_drive(disc))
    rec = disc_id.parse_tail(disc_id.read_tail_sg(f))
    assert rec is not None and rec.iso_id == "LI4KPEJB" and rec.disc_serial == "HSWLS7QX"


def test_read_tail_sg_ignores_a_strange_block_size(tmp_path, monkeypatch):
    f = tmp_path / "fake"
    f.write_bytes(b"x")
    monkeypatch.setattr(disc_id, "_sg_cmd", lambda fd, cdb, n: (99).to_bytes(4, "big") + (512).to_bytes(4, "big"))
    assert disc_id.read_tail_sg(f) == b""
