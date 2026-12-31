"""The virtual USB burner in tools/virtual_burner. Needs no drive, disc, network or QEMU."""

import json
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.virtual_burner.check import command_order, run_check  # noqa: E402
from tools.virtual_burner.client import Client, ScsiError  # noqa: E402
from tools.virtual_burner.disc import MEDIA, SECTOR, Disc  # noqa: E402
from tools.virtual_burner.journal import Journal, read_journal  # noqa: E402
from tools.virtual_burner.mmc import Drive  # noqa: E402
from tools.virtual_burner.selftest import start_burner, stop_burner  # noqa: E402
from tools.virtual_burner.selftest import selftest as run_selftest  # noqa: E402

SYNC = bytes([0x35] + [0] * 9)


class Rig:
    """A drive without USB, with its journal."""

    def __init__(self, folder: Path, kind: str):
        self.folder = folder
        self.disc = Disc(MEDIA[kind], folder / "disc.img")
        self.drive = Drive(self.disc, lambda e: self.journal.add(e))
        self.journal = Journal(folder, self.drive.as_dict)
        self.sense = None
        for _ in range(3):  # power-on and new-disc attentions
            self.run(bytes(6))

    def run(self, cdb: bytes, out: bytes = b"") -> tuple[bool, bytes]:
        status, data, entry = self.drive.execute(cdb, out)
        self.journal.add(entry)
        self.sense = entry.get("sense")
        return status == 0, data

    def write(self, lba: int, data: bytes) -> bool:
        return self.run(struct.pack(">BBIBHB", 0x2A, 0, lba, 0, len(data) // SECTOR, 0), data)[0]

    def close(self, function: int) -> bool:
        return self.run(bytes([0x5B, 0, function] + [0] * 7))[0]

    def write_mode(self, value: int) -> None:
        page = bytearray(self.run(bytes([0x5A, 8, 5, 0, 0, 0, 0, 0, 60, 0]))[1][8:])
        page[2], page[3] = value, page[3] & 0x3F
        assert self.run(bytes([0x55, 0x10, 0, 0, 0, 0, 0, 0, 60, 0]), bytes(8) + bytes(page))[0]

    def reserve(self, blocks: int) -> bool:
        return self.run(bytes([0x53, 0, 0, 0, 0]) + struct.pack(">I", blocks) + b"\0")[0]

    def track_info(self) -> tuple[int, int]:
        """(next writable address, free blocks)"""
        info = self.run(bytes([0x52, 1, 0, 0, 0, 1, 0, 0, 48, 0]))[1]
        return struct.unpack_from(">II", info, 12)

    def failures(self, **kwargs) -> list[str]:
        self.journal.flush()
        self.journal.save_state()
        return [text for ok, text in run_check(self.folder, **kwargs) if not ok]

    def end(self) -> None:
        self.journal.close()
        self.disc.close_file()


@pytest.fixture
def rig(tmp_path):
    made = []

    def make(kind: str) -> Rig:
        made.append(Rig(tmp_path, kind))
        return made[-1]

    yield make
    for r in made:
        r.end()


def pattern(sectors: int) -> bytes:
    return b"".join(struct.pack(">I", n) * (SECTOR // 4) for n in range(1, sectors + 1))


def test_every_disc_kind_burns_and_reads_back_over_usb(capsys):
    assert run_selftest(1) == 0, capsys.readouterr().out


def test_the_usb_side_recovers_from_a_bad_command_block(tmp_path):
    proc, port = start_burner(tmp_path / "run", "dvd-r")
    try:
        with Client("127.0.0.1", port) as c:
            c.wait_ready()
            assert c.bulk_out(b"not a command block") != 0
            assert c.bulk_out(b"USBC" + bytes(27)) != 0, "only a reset recovers"
            assert c.control(0x21, 0xFF, 0, 0, 0)[0] == 0
            c.control(0x02, 1, 0, 0x81, 0)
            c.control(0x02, 1, 0, 0x02, 0)
            c.wait_ready()
            code, data, residue = c.raw_command(bytes([0x12, 0, 0, 0, 36, 0]), want=200)
            assert (code, len(data), residue) == (0, 36, 164)
            with pytest.raises(ScsiError) as error:
                c.command(bytes([0xFF] + [0] * 9))
            assert error.value.sense[:2] == (5, 0x20)
    finally:
        stop_burner(proc)
    assert json.loads((tmp_path / "run" / "state.json").read_text())["unsupported"]


@pytest.mark.parametrize("kind, profile", [("dvd-r", 0x11), ("dvd+r", 0x1B), ("bd-r", 0x41)])
def test_a_new_disc_is_blank(rig, kind, profile):
    r = rig(kind)
    config = r.run(bytes([0x46, 0, 0, 0, 0, 0, 0, 4, 0, 0]))[1]
    assert struct.unpack_from(">H", config, 6)[0] == profile
    assert r.run(bytes([0x51, 0, 0, 0, 0, 0, 0, 0, 34, 0]))[1][2] & 3 == 0
    assert r.track_info() == (0, MEDIA[kind].sectors)


@pytest.mark.parametrize("kind", ["dvd-r", "dvd+r", "bd-r"])
def test_writes_must_follow_each_other(rig, kind):
    r = rig(kind)
    assert not r.write(64, pattern(32))
    assert r.write(0, pattern(32))
    assert not r.write(0, pattern(32))
    assert r.write(32, pattern(32))
    assert r.track_info()[0] == 64
    assert any("refused writes" in f for f in r.failures())


def test_a_finalized_disc_takes_no_more_data(rig):
    r = rig("bd-r")
    assert r.write(0, pattern(32)) and r.close(1) and r.close(6)
    assert r.failures(status="finalized") == []
    assert not r.write(32, pattern(32))


def test_a_closed_session_counts_as_closed_but_not_as_finalized(rig):
    r = rig("bd-r")  # what growisofs does on BD-R
    assert r.write(0, pattern(32))
    assert any("the disc is closed" in f for f in r.failures())
    assert r.close(1) and r.close(2)
    assert r.failures() == []
    assert r.failures(status="finalized") == ["the disc is finalized (it is appendable)"]


def test_spare_areas_on_bd_r_are_recorded_and_fail_the_check(rig):
    r = rig("bd-r")
    blocks = 12_088_320
    descriptor = struct.pack(">BBHII", 0, 0, 8, blocks, 0x32 << 26)
    assert r.run(bytes([0x04, 0x11, 0, 0, 0, 0]), descriptor)[0]
    assert r.write(0, pattern(32)) and r.close(1) and r.close(6)
    failures = r.failures()
    assert any("no spare areas (131072 spare sectors)" in f for f in failures)
    assert any("FORMAT UNIT was sent" in f for f in failures)


def test_disc_at_once_on_dvd_r_ends_with_the_cache_flush(rig):
    r = rig("dvd-r")
    r.write_mode(0x42)
    assert r.reserve(40)
    assert r.write(0, pattern(32)) and r.run(SYNC)[0]
    assert r.disc.status == "appendable", "a flush halfway does not end the disc"
    assert r.write(32, pattern(8)) and r.run(SYNC)[0]
    assert r.failures(status="finalized") == []


def test_a_laser_off_test_leaves_the_disc_blank_for_the_real_burn(rig):
    r = rig("dvd-r")
    r.write_mode(0x52)
    assert r.reserve(32) and r.write(0, pattern(32)) and r.run(SYNC)[0]
    assert r.disc.status == "blank"
    assert r.track_info() == (0, MEDIA["dvd-r"].sectors), "the reservation is gone too"
    assert any("laser-off" in f for f in r.failures())
    r.write_mode(0x42)
    assert r.reserve(32) and r.write(0, pattern(32)) and r.run(SYNC)[0]
    assert r.failures() == []


def test_the_check_finds_a_wrong_disc_speed_and_order(rig, tmp_path):
    r = rig("dvd+r")
    data = pattern(32)
    iso = tmp_path / "test.iso"
    iso.write_bytes(data)
    assert r.write(0, data) and r.close(1) and r.close(6)
    assert r.failures(iso=iso, sequence=["WRITE", "CLOSE TRACK"]) == []
    assert any("write speed 1x" in f for f in r.failures(speed=1))
    assert any("missing: WRITE" in f for f in r.failures(sequence=["CLOSE TRACK", "WRITE"]))
    iso.write_bytes(data[:5000] + b"\xff" + data[5001:])
    assert r.failures(iso=iso) == ["the disc differs from the ISO at byte 5000"]
    iso.write_bytes(data + bytes(SECTOR))
    assert any("whole ISO was sent" in f for f in r.failures(iso=iso))


def test_the_journal_joins_writes_that_follow_each_other(rig, tmp_path):
    r = rig("bd-r")
    for n in range(4):
        assert r.write(n * 32, pattern(32))
    r.close(1)
    r.journal.flush()
    lines = [e for e in read_journal(tmp_path) if e.get("op") == "WRITE(10)"]
    assert sum(e["blocks"] for e in lines) == 128
    assert sum(e.get("n", 1) for e in lines) == 4 and len(lines) < 4
    assert command_order(read_journal(tmp_path))[-2:] == ["WRITE(10)", "CLOSE TRACK/SESSION"]


def test_nothing_is_overwritten_unasked(tmp_path):
    (tmp_path / "disc.img").write_bytes(b"keep")
    with pytest.raises(RuntimeError):
        start_burner(tmp_path, "bd-r")
    assert (tmp_path / "disc.img").read_bytes() == b"keep"
