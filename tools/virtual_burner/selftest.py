"""Self-test without a VM: start the burner as its own process, burn a few MB on each disc kind with the tiny client."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterator

from .check import report, run_check
from .client import Client, ScsiError
from .disc import MEDIA, SECTOR, Media

PACKAGE = __package__ or "virtual_burner"
ROOT = Path(__file__).resolve().parents[len(PACKAGE.split("."))]
BLOCKS = 32  # sectors per WRITE (64 KiB), as USB bridges want


def start_burner(folder: Path, kind: str) -> tuple[subprocess.Popen[str], int]:
    cmd = [sys.executable, "-m", PACKAGE, "serve", "--disc", kind, "--out", str(folder), "--port", "0"]
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, text=True)
    assert proc.stdout
    line = proc.stdout.readline()
    if "listening on" not in line:
        stop_burner(proc)
        raise RuntimeError(f"the burner did not start: {line!r}")
    return proc, int(line.split("listening on ")[1].split()[0].rsplit(":", 1)[1])


def stop_burner(proc: subprocess.Popen[str]) -> None:
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    if proc.stdout:
        proc.stdout.close()


def chunks(data: bytes, size: int) -> Iterator[tuple[int, bytes]]:
    for at in range(0, len(data), size):
        yield at // SECTOR, data[at : at + size]


def enumerate_device(c: Client) -> None:
    status, device = c.control(0x80, 6, 0x0100, 0, 18)
    assert status == 0 and len(device) == 18, "device descriptor"
    _, config = c.control(0x80, 6, 0x0200, 0, 255)
    assert struct.unpack_from("<H", config, 2)[0] == len(config) == 32, "configuration descriptor"
    assert c.control(0xA1, 0xFE, 0, 0, 1) == (0, b"\0"), "Get Max LUN"
    assert c.cancelled_read() == 1, "a cancelled transfer comes back as cancelled"
    inquiry = c.command(bytes([0x12, 0, 0, 0, 36, 0]), want=36)
    assert inquiry[0] == 5 and inquiry[8:16] == b"HOLOBURN", "INQUIRY"


def burn(c: Client, data: bytes, media: Media, speed_kbs: int) -> None:
    c.wait_ready()
    config = c.command(bytes([0x46, 0, 0, 0, 0, 0, 0, 4, 0, 0]), want=1024)
    assert struct.unpack_from(">H", config, 6)[0] == media.profile, "current profile"
    info = c.command(bytes([0x51, 0, 0, 0, 0, 0, 0, 0, 34, 0]), want=34)
    assert info[2] & 3 == 0, "the disc is blank"
    if media.kind == "dvd-r":  # disc-at-once
        page = bytearray(c.command(bytes([0x5A, 8, 5, 0, 0, 0, 0, 0, 60, 0]), want=60)[8:])
        page[2], page[3] = 0x42, page[3] & 0x3F
        c.command(bytes([0x55, 0x10, 0, 0, 0, 0, 0, 0, 60, 0]), out=bytes(8) + bytes(page))
        c.command(bytes([0x53, 0, 0, 0, 0]) + struct.pack(">I", len(data) // SECTOR) + b"\0")
    streaming = struct.pack(">IIIIIII", 0, 0, media.sectors - 1, speed_kbs, 1000, speed_kbs, 1000)
    c.command(bytes([0xB6, 0, 0, 0, 0, 0, 0, 0, 0, 0, 28, 0]), out=streaming)
    for lba, part in chunks(data, BLOCKS * SECTOR):
        count = len(part) // SECTOR
        if media.kind == "bd-r":
            c.command(struct.pack(">BBIIBB", 0xAA, 0, lba, count, 0x80, 0), out=part)
        else:
            c.command(struct.pack(">BBIBHB", 0x2A, 0, lba, 0, count, 0), out=part)
    c.command(bytes([0x35] + [0] * 9))
    if media.kind != "dvd-r":
        c.command(bytes([0x5B, 0, 1] + [0] * 7))
        c.command(bytes([0x5B, 0, 6] + [0] * 7))


def read_back(c: Client, data: bytes) -> None:
    c.command(bytes([0x1B, 0, 0, 0, 2, 0]))  # the emulated tray only
    try:
        c.command(bytes(6))
        raise AssertionError("an open tray must not be ready")
    except ScsiError as e:
        assert e.sense == (2, 0x3A, 2)
    c.command(bytes([0x1B, 0, 0, 0, 3, 0]))
    c.wait_ready()
    last = struct.unpack(">I", c.command(bytes([0x25] + [0] * 9), want=8)[:4])[0]
    assert (last + 1) * SECTOR >= len(data), "capacity"
    for lba, part in chunks(data, BLOCKS * SECTOR):
        count = len(part) // SECTOR
        assert c.command(struct.pack(">BBIBHB", 0x28, 0, lba, 0, count, 0), want=len(part)) == part, f"sector {lba} differs"


def selftest(megabytes: int = 4) -> int:
    failed = 0
    for kind, media in MEDIA.items():
        began = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="virtual-burner-") as tmp:
            folder, iso = Path(tmp) / "run", Path(tmp) / "test.iso"
            data = os.urandom(megabytes * 1024 * 1024 + 3 * SECTOR)  # not a whole number of ECC blocks
            iso.write_bytes(data)
            speed = media.speeds_kbs[1]
            proc, port = start_burner(folder, kind)
            try:
                with Client("127.0.0.1", port) as c:
                    enumerate_device(c)
                    burn(c, data, media, speed)
                with Client("127.0.0.1", port) as c:  # a reconnect keeps the disc
                    read_back(c, data)
            finally:
                stop_burner(proc)
            sequence = ["GET CONFIGURATION", "SET STREAMING", "WRITE", "SYNCHRONIZE CACHE"]
            results = run_check(folder, iso, round(speed / media.x1_kbs, 1), sequence)
            print(f"== {media.name}: {megabytes} MB written and read back in {time.monotonic() - began:.1f} s")
            failed += report(folder, results)
    return 1 if failed else 0
