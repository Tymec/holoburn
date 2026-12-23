"""Reading the disc ID with SCSI commands: after a burn that did not move the tray the kernel still sees the blank
disc, the drive sees the finished one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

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


@pytest.mark.parametrize("bad", [{99}, {85}, {84, 92, 99}])
def test_a_scratch_on_the_rim_does_not_lose_the_id(tmp_path, monkeypatch, bad):
    disc = bytes(84 * 2048) + disc_id.build_tail_block("LI4KPEJB", "HSWLS7QX", "goku")
    disc = disc[-100 * 2048:]
    f = tmp_path / "fake"
    f.write_bytes(b"x")
    good = _fake_drive(disc)

    def scratched(fd, cdb, length):
        lba, count = int.from_bytes(cdb[2:6], "big"), int.from_bytes(cdb[7:9], "big")
        if cdb[0] == 0x28 and bad & set(range(lba, lba + count)):
            raise OSError("medium error")
        return good(fd, cdb, length)

    monkeypatch.setattr(disc_id, "_sg_cmd", scratched)
    data = disc_id.read_tail_sg(f)
    rec = disc_id.parse_tail(data)
    assert len(data) == disc_id.READ_SECTORS * 2048 and rec.iso_id == "LI4KPEJB" and rec.disc_serial == "HSWLS7QX"


def test_a_rim_that_cannot_be_read_at_all_is_an_error_not_a_disc_without_an_id(tmp_path, monkeypatch):
    f = tmp_path / "fake"
    f.write_bytes(b"x")

    def unreadable(fd, cdb, length):
        if cdb[0] == 0x28:
            raise OSError("medium error")
        return (99).to_bytes(4, "big") + (2048).to_bytes(4, "big")

    monkeypatch.setattr(disc_id, "_sg_cmd", unreadable)
    with pytest.raises(OSError):
        disc_id.read_tail_sg(f)


def test_read_tail_sg_ignores_a_strange_block_size(tmp_path, monkeypatch):
    f = tmp_path / "fake"
    f.write_bytes(b"x")
    monkeypatch.setattr(disc_id, "_sg_cmd", lambda fd, cdb, n: (99).to_bytes(4, "big") + (512).to_bytes(4, "big"))
    assert disc_id.read_tail_sg(f) == b""
