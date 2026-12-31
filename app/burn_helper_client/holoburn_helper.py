"""HoloBurn burn helper: burns the discs of one HoloBurn server on this Windows or macOS PC.

HoloBurn runs in Docker, and Docker on Windows and macOS cannot reach a disc drive. This program runs next to the drive.
It asks the paired server for work (nothing listens on this computer), and it burns only what the owner confirmed there.

It needs Python 3.9 or newer and nothing else. The server hands it out as one file, already paired (app/burn_helper.py).

Windows: raw MMC commands through SPTI (SCSI_PASS_THROUGH_DIRECT). One code path writes DVD, CD and Blu-ray, a BD-R gets
no spare areas (they would shift the picture), and the same code runs against tools/virtual_burner in the tests.
macOS: there is no simple raw SCSI access, so Apple's hdiutil writes DVD and CD. growisofs (Homebrew: dvd+rw-tools) is
used for DVD and BD-R when it is installed.
"""

# No `from __future__`: the download puts a small start script in front of this file.
import ctypes
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

VERSION = 1
PAIRED = {"server": "", "key": ""}  # filled in by the server when the file is downloaded

SECTOR = 2048
CHUNK_SECTORS = 32  # 64 KiB per WRITE: what every USB bridge takes, and a whole number of DVD and BD ECC blocks
DOWNLOAD_CHUNK = 4 * 1024 * 1024

CD_R, DVD_R, DVD_PLUS_R, BD_R = 0x09, 0x11, 0x1B, 0x41
MEDIA_OF = {CD_R: "cd", DVD_R: "dvd", DVD_PLUS_R: "dvd", BD_R: "bdr"}
ONE_X = {"cd": 176.4, "dvd": 1385.0, "bdr": 4495.5}
BD_R_SECTORS = 12219392  # a 25 GB BD-R without spare areas
DVD_MAX_SECTORS = 2298496
PROFILE_NAMES = {
    0x08: "CD-ROM", 0x09: "CD-R", 0x0A: "CD-RW", 0x10: "DVD-ROM", 0x11: "DVD-R Sequential", 0x12: "DVD-RAM",
    0x13: "DVD-RW Restricted Overwrite", 0x14: "DVD-RW Sequential", 0x15: "DVD-R DL Sequential", 0x16: "DVD-R DL Jump",
    0x1A: "DVD+RW", 0x1B: "DVD+R", 0x2A: "DVD+RW DL", 0x2B: "DVD+R DL", 0x40: "BD-ROM", 0x41: "BD-R SRM", 0x42: "BD-R RRM",
    0x43: "BD-RE",
}
TRAY_NO_DISC, TRAY_OPEN, TRAY_NOT_READY, TRAY_DISC = 1, 2, 3, 4  # as Linux numbers them


class HelperError(Exception):
    """Something the owner should read."""


class Refused(HelperError):
    """Refused before anything was written: the blank is still good."""


class Cancelled(HelperError):
    pass


def say(text: str) -> None:
    try:
        print(time.strftime("%H:%M:%S ") + text, flush=True)
    except (OSError, UnicodeError, ValueError):
        pass


# ───────────────────────── MMC: the drive, whatever carries the commands ─────────────────────────


class ScsiError(HelperError):
    def __init__(self, cdb: bytes, status: int, sense: bytes):
        self.key, self.asc, self.ascq = parse_sense(sense)
        self.status = status
        super().__init__(f"the drive refused command {cdb[0]:02X}h (sense {self.key:X}/{self.asc:02X}/{self.ascq:02X}, status {status:02X}h)")


def parse_sense(sense: bytes) -> Tuple[int, int, int]:
    if len(sense) >= 4 and sense[0] & 0x7F in (0x72, 0x73):
        return sense[1] & 15, sense[2], sense[3]
    if len(sense) >= 14:
        return sense[2] & 15, sense[12], sense[13]
    return 0, 0, 0


# A transport is a function (cdb, data_out, bytes_wanted, timeout_s) -> data. It raises ScsiError when the drive refuses.
Transport = Callable[[bytes, bytes, int, float], bytes]


def _text(raw: bytes) -> str:
    return "".join(chr(b) if 32 <= b < 127 else " " for b in raw).strip()


class Mmc:
    def __init__(self, send: Transport, sleep: Callable[[float], None] = time.sleep):
        self.send = send
        self.sleep = sleep

    def cmd(self, cdb: bytes, out: bytes = b"", want: int = 0, timeout: float = 60.0) -> bytes:
        return self.send(bytes(cdb), out, want, timeout)

    # --- questions ---

    def ready(self, limit: float = 45.0) -> bool:
        """Wait for the disc to spin up. False: no disc, or the tray is open."""
        until = time.monotonic() + limit
        while True:
            try:
                self.cmd(bytes(6), timeout=30)
                return True
            except ScsiError as e:
                if e.key == 2 and e.asc == 0x3A:
                    return False
                if not (e.key == 6 or (e.key == 2 and e.asc == 4)) or time.monotonic() > until:
                    raise
                pause = 0.5 if e.key == 2 else 0.02
            self.sleep(pause)

    def model(self) -> str:
        d = self.cmd(bytes([0x12, 0, 0, 0, 36, 0]), want=36)
        return " ".join(x for x in (_text(d[8:16]), _text(d[16:32])) if x)

    def revision(self) -> str:
        return _text(self.cmd(bytes([0x12, 0, 0, 0, 36, 0]), want=36)[32:36])

    def profiles(self) -> Tuple[int, List[int]]:
        """(the profile of the disc inside, every profile the drive knows)"""
        d = self.cmd(bytes([0x46, 2, 0, 0, 0, 0, 0, 1, 0, 0]), want=256)
        if len(d) < 8:
            return 0, []
        known: List[int] = []
        if len(d) >= 12 and d[8:10] == b"\0\0":
            known = [struct.unpack_from(">H", d, at)[0] for at in range(12, min(12 + d[11], len(d) - 3), 4)]
        return struct.unpack_from(">H", d, 6)[0], known

    def track(self) -> Tuple[int, int]:
        """(next writable sector, free sectors) of the track that is still open"""
        for number in (0xFF, 1):  # FFh: the open track of the disc; some drives only know it as track 1
            try:
                d = self.cmd(bytes([0x52, 1]) + struct.pack(">I", number) + bytes([0, 0, 36, 0]), want=36)
            except ScsiError:
                if number == 1:
                    raise
                continue
            if len(d) >= 20:
                nwa, free = struct.unpack_from(">II", d, 12)
                return (nwa if d[7] & 1 else 0), free
        raise HelperError("the drive gave no track information")

    def structure(self, fmt: int, media_type: int = 0, size: int = 2052) -> bytes:
        d = self.cmd(bytes([0xAD, media_type, 0, 0, 0, 0, 0, fmt]) + struct.pack(">H", size) + b"\0\0", want=size)
        return d[4:]

    def media_id(self, profile: int) -> str:
        """The maker's code of a blank, written the way HoloBurn's own drive check writes it."""
        try:
            if profile in (0x11, 0x13, 0x14):
                d = self.structure(0x0E)
                return _text(d[17:23]) + _text(d[25:31])
            if profile in (0x1A, 0x1B):
                d = self.structure(0x11)
                return f"{_text(d[19:27])}/{_text(d[27:30])}/{d[30]:02d}" if len(d) > 30 else ""
            if profile in (0x41, 0x42, 0x43):
                d = self.structure(0x00, media_type=1, size=4100)
                return f"{_text(d[100:106])}/{_text(d[106:109])}/{d[111]}" if d[:2] == b"DI" else ""
        except (ScsiError, IndexError):
            pass
        return ""

    def layers(self, profile: int) -> int:
        if profile in (0x15, 0x16, 0x2A, 0x2B):
            return 2
        return 1

    def atip(self) -> Optional[Dict[str, Any]]:
        try:
            d = self.cmd(bytes([0x43, 2, 4, 0, 0, 0, 0, 0, 28, 0]), want=28)
        except ScsiError:
            return None
        if len(d) < 15 or not any(d[12:15]):
            return None
        m, s, f = d[12], d[13], d[14]
        return {"lead_in": [d[8], d[9], d[10]], "capacity": (m * 60 + s) * 75 + f - 150, "lead_out": [m, s, f]}

    def write_speeds(self, sectors: int) -> List[int]:
        """kB/s, slowest first"""
        try:
            d = self.cmd(bytes([0xAC, 0, 0, 0, 0, 0, 0, 0, 0, 16, 3, 0]), want=8 + 16 * 16)
        except ScsiError:
            return []
        end = min(len(d), 4 + struct.unpack_from(">I", d)[0]) if len(d) >= 8 else 0
        found = {struct.unpack_from(">I", d, at + 12)[0] for at in range(8, end - 15, 16)}
        return sorted(k for k in found if k)

    def capacity(self) -> int:
        d = self.cmd(bytes([0x25] + [0] * 9), want=8)
        last, size = struct.unpack(">II", d[:8])
        return last + 1 if size == SECTOR and last else 0

    def read(self, lba: int, count: int) -> bytes:
        return self.cmd(struct.pack(">BBIBHB", 0x28, 0, lba, 0, count, 0), want=count * SECTOR)

    def info(self) -> Dict[str, Any]:
        """The drive and the disc in it. Nothing is written or moved."""
        out: Dict[str, Any] = {"model": self.model(), "revision": self.revision(), "disc": False}
        if not self.ready():
            return out
        profile, _ = self.profiles()
        out["profile"] = profile
        if not profile:
            return out
        d = self.cmd(bytes([0x51, 0, 0, 0, 0, 0, 0, 0, 34, 0]), want=34)
        if len(d) < 3:
            raise HelperError("the drive gave no disc information")
        status = ("blank", "appendable", "complete", "other")[d[2] & 3]
        out.update(disc=True, name=PROFILE_NAMES.get(profile, f"profile {profile:02X}h"), status=status,
                   erasable=bool(d[2] & 0x10), layers=self.layers(profile), nwa=0, free=0)
        if status in ("blank", "appendable"):
            try:
                out["nwa"], out["free"] = self.track()
            except ScsiError:
                pass
        if profile in (0x41, 0x42) and status == "blank":
            if out["free"] > BD_R_SECTORS:
                out["layers"] = 2
            out["spare"] = out["free"] < BD_R_SECTORS  # formatted by another program
        out["media_id"] = self.media_id(profile)
        if profile in (0x09, 0x0A):
            out["atip"] = self.atip()
        out["speeds"] = self.write_speeds(out["free"])
        return out

    # --- the tray ---

    def tray_status(self) -> int:
        d = self.cmd(bytes([0x4A, 1, 0, 0, 0x10, 0, 0, 0, 8, 0]), want=8, timeout=10)
        if len(d) < 6 or d[2] & 0x80:
            return TRAY_NOT_READY
        return TRAY_OPEN if d[5] & 1 else TRAY_DISC if d[5] & 2 else TRAY_NO_DISC

    def tray(self, action: str) -> None:
        if action == "eject":
            self.cmd(bytes([0x1E] + [0] * 5))
        self.cmd(bytes([0x1B, 0, 0, 0, 2 if action == "eject" else 3, 0]), timeout=60)

    # --- burning ---

    def write_mode(self, change: Callable[[bytearray], None]) -> None:
        """Set the write parameters (mode page 05h)."""
        d = self.cmd(bytes([0x5A, 8, 5, 0, 0, 0, 0, 0, 60, 0]), want=60)
        at = 8 + struct.unpack_from(">H", d, 6)[0] if len(d) >= 8 else 0
        page = bytearray(d[at:at + 2 + d[at + 1]]) if at and len(d) > at + 1 else bytearray()
        if len(page) < 16 or page[0] & 0x3F != 5:
            raise Refused("Cannot start writing: the drive did not give its write settings.")
        page[0] = 5
        change(page)
        self.cmd(bytes([0x55, 0x10, 0, 0, 0, 0, 0]) + struct.pack(">H", 8 + len(page)) + b"\0", out=bytes(8) + bytes(page))

    def set_speed(self, media: str, kbs: int, last_lba: int) -> None:
        try:
            if media == "cd":
                self.cmd(struct.pack(">BBHH6x", 0xBB, 0, 0xFFFF, kbs))
            else:
                self.cmd(bytes([0xB6, 0, 0, 0, 0, 0, 0, 0, 0, 0, 28, 0]),
                         out=struct.pack(">IIIIIII", 0, 0, last_lba, kbs, 1000, kbs, 1000))
        except ScsiError as e:
            raise Refused(f"Cannot start writing: the drive did not take the write speed ({e}).")

    def settle(self, limit: float = 1800.0) -> None:
        """Wait until the drive has finished a sync or close."""
        until = time.monotonic() + limit
        while True:
            try:
                self.cmd(bytes(6), timeout=60)
                return
            except ScsiError as e:
                if not (e.key == 2 and e.asc == 4) and e.key != 6:
                    raise
                if time.monotonic() > until:
                    raise HelperError("the drive did not finish the disc in 30 minutes")
            self.sleep(1.0)

    def patient(self, cdb: bytes, out: bytes = b"", limit: float = 180.0) -> None:
        """A command of the burn, sent again while the drive says it is still busy with its buffer."""
        until = time.monotonic() + limit
        while True:
            try:
                self.cmd(cdb, out=out, timeout=180)
                return
            except ScsiError as e:
                if not (e.key == 2 and e.asc == 4) or time.monotonic() > until:
                    raise
            self.sleep(0.04)

    def sync(self) -> None:
        self.patient(bytes([0x35, 2] + [0] * 8))  # IMMED: a USB bridge gives up on a command that takes minutes
        self.settle()

    def close(self, function: int) -> None:
        self.patient(bytes([0x5B, 1, function] + [0] * 7))
        self.settle()

    def burn(self, image: Any, sectors: int, media: str, speed: int, emit: Callable[[str], None],
             cancelled: Callable[[], bool], go: Callable[[], None]) -> None:
        """Write `sectors` sectors of the open file `image` onto the blank disc. `go` is the last question to the server."""
        info = self.info()
        check_disc(info, media, sectors)
        profile = info["profile"]
        if info["nwa"]:
            raise Refused(f"Media is not blank: the drive would start at sector {info['nwa']}, not 0.")
        kbs = pick_speed(info["speeds"], media, speed)
        padded = sectors
        try:
            if profile in (DVD_R, CD_R):
                def disc_at_once(page: bytearray) -> None:
                    page[2] = 0x42  # disc at once, buffer underrun protection, laser on
                    page[3] = page[3] & 0x30 | (4 if profile == CD_R else 5)  # no further session
                    page[4] = page[4] & 0xF0 | 8  # 2048-byte data sectors
                    page[8] = 0
                self.write_mode(disc_at_once)
            self.set_speed(media, kbs, max(info["free"], sectors) - 1)
            go()
            if profile == DVD_R:
                padded = sectors + -sectors % 16
                self.cmd(bytes([0x53, 0, 0, 0, 0]) + struct.pack(">I", padded) + b"\0")
            elif profile == CD_R:
                cue = cd_cue_sheet(sectors)
                self.cmd(bytes([0x5D, 0, 0, 0, 0, 0]) + len(cue).to_bytes(3, "big") + b"\0", out=cue)
        except ScsiError as e:
            raise Refused(f"Cannot start writing: {e}. Nothing was written.")
        emit(f"Starting write at speed {kbs / ONE_X[media]:.1f}x ({kbs} kB/s)")
        if profile == CD_R:  # the two seconds before the picture belong to the disc-at-once write
            for lba in range(-150, 0, 30):
                self.patient(struct.pack(">BBiBHB", 0x2A, 0, lba, 0, 30, 0), out=bytes(30 * SECTOR))
        self._write_all(image, sectors, padded, profile, media, emit, cancelled)
        emit("Writing the end of the disc. This can take some minutes.")
        self.sync()
        if profile in (DVD_PLUS_R, BD_R):
            self.close(1)
            self.close(6)
        end = self.cmd(bytes([0x51, 0, 0, 0, 0, 0, 0, 0, 34, 0]), want=34)
        if len(end) < 3 or end[2] & 3 != 2:
            raise HelperError("All the data was written, but the drive does not report a finished disc.")

    def _write_all(self, image: Any, sectors: int, padded: int, profile: int, media: str,
                   emit: Callable[[str], None], cancelled: Callable[[], bool]) -> None:
        began = shown = time.monotonic()
        shown -= 10
        lba = 0
        while lba < padded:
            if cancelled():
                emit("Stopping: the disc is spoiled.")
                try:
                    self.sync()
                except HelperError:
                    pass
                raise Cancelled("cancelled")
            count = min(CHUNK_SECTORS, padded - lba)
            data = image.read(min(count, max(sectors - lba, 0)) * SECTOR)
            if len(data) != min(count, max(sectors - lba, 0)) * SECTOR:
                raise HelperError("the copy of the image on this computer ended too early")
            data += bytes(count * SECTOR - len(data))
            if profile == BD_R:  # streaming: no pauses to check what was written
                cdb = struct.pack(">BBIIBB", 0xAA, 0, lba, count, 0x80, 0)
            else:
                cdb = struct.pack(">BBIBHB", 0x2A, 0, lba, 0, count, 0)
            self.patient(cdb, out=data)
            lba += count
            now = time.monotonic()
            if now - shown >= 2 or lba >= padded:
                shown = now
                emit(progress(lba, padded, now - began, media))


def progress(done: int, total: int, seconds: float, media: str) -> str:
    rate = done * SECTOR / 1000 / max(seconds, 0.001)
    left = int((total - done) * SECTOR / 1000 / max(rate, 0.001))
    return (f"{done * SECTOR}/{total * SECTOR} ({100 * done / total:5.1f}%) @{rate / ONE_X[media]:.1f}x, "
            f"remaining {left // 60}:{left % 60:02d}")


def cd_cue_sheet(sectors: int) -> bytes:
    """Disc at once, one Mode 1 data track that starts at 00:02:00."""
    frames = sectors + 150
    rows = [
        (0x41, 0x00, 0x00, 0x14, 0, 0, 0, 0),  # lead-in, written by the drive
        (0x41, 0x01, 0x00, 0x10, 0, 0, 0, 0),
        (0x41, 0x01, 0x01, 0x10, 0, 0, 2, 0),
        (0x41, 0xAA, 0x01, 0x14, 0, frames // 4500, frames // 75 % 60, frames % 75),
    ]
    return b"".join(bytes(r) for r in rows)


def pick_speed(offered: List[int], media: str, speed: int) -> int:
    """kB/s: the fastest the drive offers that is not above what was asked for, else its slowest."""
    want = round(speed * ONE_X[media])
    fits = [k for k in offered if k <= want * 1.03]
    return max(fits) if fits else min(offered) if offered else want


def check_disc(info: Dict[str, Any], media: str, sectors: int) -> None:
    """Refuse every disc this program must not write. The server checked the disc too, when the owner confirmed."""
    if not info.get("disc"):
        raise Refused("No media detected in the drive. Nothing was written.")
    name = info.get("name") or "disc"
    if info.get("erasable") or info.get("profile") not in MEDIA_OF:
        raise Refused(f"The drive holds a {name}. The burn helper writes DVD-R, DVD+R, CD-R and BD-R only: "
                      "unsuitable media detected. Nothing was written.")
    if info["status"] != "blank":
        raise Refused(f"Media is not blank ({name}). Nothing was written.")
    if MEDIA_OF[info["profile"]] != media:
        raise Refused(f"The image is for another kind of disc: the drive holds a {name}, unsuitable media detected. Nothing was written.")
    if info.get("layers", 1) != 1:
        raise Refused(f"The {name} has more than one layer: unsuitable media detected. Nothing was written.")
    if info.get("spare"):
        raise Refused("This BD-R was formatted with spare areas, which would shift the picture: unsuitable media detected. "
                      "Use a new blank. Nothing was written.")
    room = (info.get("atip") or {}).get("capacity") or info.get("free") or 0
    if sectors > room:
        raise Refused(f"The image does not fit: {sectors} sectors, and the disc has room for {room}. Nothing was written.")


class MmcDrive:
    """A drive that takes raw MMC commands. `connect(exclusive)` gives (transport, close)."""

    def __init__(self, device: str, connect: Callable[[bool], Tuple[Transport, Callable[[], None]]]):
        self.device = device
        self.connect = connect

    def check_tools(self, info: Dict[str, Any], media: str) -> None:
        """Nothing to look for: this program writes the disc itself."""

    def _with(self, work: Callable[[Mmc], Any], exclusive: bool = False) -> Any:
        send, close = self.connect(exclusive)
        try:
            return work(Mmc(send))
        finally:
            close()

    def info(self) -> Dict[str, Any]:
        return self._with(lambda m: m.info())

    def tray_status(self) -> int:
        return self._with(lambda m: m.tray_status())

    def tray(self, action: str) -> None:
        self._with(lambda m: m.tray(action))

    def capacity(self) -> int:
        def work(m: Mmc) -> int:
            return m.capacity() if m.ready() else 0
        return self._with(work)

    def read(self, lba: int, count: int) -> bytes:
        return self._with(lambda m: m.read(lba, count))

    def burn(self, path: str, media: str, speed: int, emit: Callable[[str], None], cancelled: Callable[[], bool],
             go: Callable[[], None]) -> None:
        sectors = os.path.getsize(path) // SECTOR
        with open(path, "rb") as image:
            self._with(lambda m: m.burn(image, sectors, media, speed, emit, cancelled, go), exclusive=True)


# ───────────────────────── Windows: SPTI ─────────────────────────


class SptiCommand(ctypes.Structure):
    """SCSI_PASS_THROUGH_DIRECT of ntddscsi.h, with room for the sense data behind it."""

    _fields_ = [
        ("Length", ctypes.c_ushort), ("ScsiStatus", ctypes.c_ubyte), ("PathId", ctypes.c_ubyte),
        ("TargetId", ctypes.c_ubyte), ("Lun", ctypes.c_ubyte), ("CdbLength", ctypes.c_ubyte),
        ("SenseInfoLength", ctypes.c_ubyte), ("DataIn", ctypes.c_ubyte), ("DataTransferLength", ctypes.c_uint32),
        ("TimeOutValue", ctypes.c_uint32), ("DataBuffer", ctypes.c_void_p), ("SenseInfoOffset", ctypes.c_uint32),
        ("Cdb", ctypes.c_ubyte * 16),
        ("Filler", ctypes.c_uint32),  # Windows refuses (error 87) sense data that starts inside the 56-byte header
        ("Sense", ctypes.c_ubyte * 32),
    ]


SPTI_HEADER = ctypes.sizeof(ctypes.c_void_p) * 2 + 40  # sizeof(SCSI_PASS_THROUGH_DIRECT): 56 on 64 bit
IOCTL_SCSI_PASS_THROUGH_DIRECT = 0x4D014
IOCTL_CDROM_EXCLUSIVE_ACCESS = 0x2C05C
FSCTL_LOCK_VOLUME, FSCTL_DISMOUNT_VOLUME = 0x90018, 0x90020


def spti_command(cdb: bytes, address: int, length: int, reading: bool, timeout: float) -> SptiCommand:
    c = SptiCommand()
    c.Length = SPTI_HEADER
    c.CdbLength = len(cdb)
    c.SenseInfoLength = 32
    c.DataIn = 2 if not length else 1 if reading else 0
    c.DataTransferLength = length
    c.TimeOutValue = max(1, int(timeout))
    c.DataBuffer = address if length else None
    c.SenseInfoOffset = SptiCommand.Sense.offset
    c.Cdb[:len(cdb)] = list(cdb)
    return c


class WindowsHandle:
    """One open drive letter."""

    BUFFER = 256 * 1024

    def __init__(self, letter: str, exclusive: bool = False):
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self.k.CreateFileW.restype = ctypes.c_void_p
        self.k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                       ctypes.c_uint32, ctypes.c_void_p]
        self.k.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                           ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        self.k.CloseHandle.argtypes = [ctypes.c_void_p]
        self.k.VirtualAlloc.restype = ctypes.c_void_p
        self.k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32]
        self.k.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]
        self.handle = self.k.CreateFileW("\\\\.\\" + letter, 0xC0000000, 3, None, 3, 0, None)
        if self.handle in (None, ctypes.c_void_p(-1).value):
            self.handle = None
            raise HelperError(f"Cannot open drive {letter} (Windows error {ctypes.get_last_error()}).")  # type: ignore[attr-defined]
        self.buffer = self.k.VirtualAlloc(None, self.BUFFER, 0x3000, 4)  # page-aligned, as every adapter wants
        self.exclusive = False
        try:
            if not self.buffer:
                raise HelperError("Windows gave no memory for the drive buffer.")
            if exclusive:
                self._take(letter)
        except BaseException:
            self.close()
            raise

    def _ioctl(self, code: int, data: Any = None, both: bool = False) -> bool:
        got = ctypes.c_uint32()
        size = ctypes.sizeof(data) if data is not None else 0
        ref = ctypes.byref(data) if data is not None else None
        return bool(self.k.DeviceIoControl(self.handle, code, ref, size, ref if both else None, size if both else 0,
                                           ctypes.byref(got), None))

    def _take(self, letter: str) -> None:
        """Keep Explorer and other programs off the drive while the disc is written."""
        locked = False
        for _ in range(20):
            locked = self._ioctl(FSCTL_LOCK_VOLUME)
            if locked:
                self._ioctl(FSCTL_DISMOUNT_VOLUME)
                break
            time.sleep(0.5)
        # CDROM_EXCLUSIVE_LOCK: lock the device, whatever is mounted, and send no "new disc" messages
        ask = ctypes.create_string_buffer(struct.pack("<II64s", 1, 3, b"HoloBurnHelper"), 72)
        self.exclusive = self._ioctl(IOCTL_CDROM_EXCLUSIVE_ACCESS, ask)
        if not (locked or self.exclusive):
            raise Refused(f"Cannot reserve drive {letter}: another program is using it. Close it and burn again. Nothing was written.")

    def send(self, cdb: bytes, out: bytes, want: int, timeout: float) -> bytes:
        length = len(out) or want
        if length > self.BUFFER:
            raise HelperError("transfer too long")
        if out:
            ctypes.memmove(self.buffer, out, len(out))
        c = spti_command(cdb, self.buffer, length, reading=not out, timeout=timeout)
        if not self._ioctl(IOCTL_SCSI_PASS_THROUGH_DIRECT, c, both=True):
            raise HelperError(f"Windows could not send command {cdb[0]:02X}h to the drive (error {ctypes.get_last_error()}).")  # type: ignore[attr-defined]
        if c.ScsiStatus:
            raise ScsiError(cdb, c.ScsiStatus, bytes(c.Sense))
        return ctypes.string_at(self.buffer, min(c.DataTransferLength, length)) if want and not out else b""

    def close(self) -> None:
        if self.handle is not None:
            if self.exclusive:
                self._ioctl(IOCTL_CDROM_EXCLUSIVE_ACCESS, ctypes.create_string_buffer(struct.pack("<II64s", 2, 0, b"HoloBurnHelper"), 72))
            self.k.CloseHandle(self.handle)
            self.handle = None
        if getattr(self, "buffer", None):
            self.k.VirtualFree(self.buffer, 0, 0x8000)
            self.buffer = None


def windows_drive(letter: str) -> MmcDrive:
    def connect(exclusive: bool) -> Tuple[Transport, Callable[[], None]]:
        h = WindowsHandle(letter, exclusive)
        return h.send, h.close
    return MmcDrive(letter, connect)


def windows_letters() -> List[str]:
    k = ctypes.windll.kernel32  # type: ignore[attr-defined]
    mask = k.GetLogicalDrives()
    letters = [f"{chr(65 + n)}:" for n in range(26) if mask >> n & 1]
    return [x for x in letters if k.GetDriveTypeW(ctypes.c_wchar_p(x + "\\")) == 5]


PASSED_OVER: List[str] = []  # why the last search took none of the drives


def find_windows_drive(wanted: str = "") -> Optional[MmcDrive]:
    """The first drive that can burn (a mounted ISO file is a drive letter too, and cannot)."""
    if wanted:
        return windows_drive(wanted.strip("\\ ").upper().rstrip(":") + ":")
    PASSED_OVER.clear()
    for letter in windows_letters():
        d = windows_drive(letter)
        try:
            _, known = d._with(lambda m: m.profiles())
        except HelperError as e:
            PASSED_OVER.append(f"{letter} {e}")
            continue
        if any(p in MEDIA_OF for p in known):
            return d
        PASSED_OVER.append(f"{letter} This drive cannot burn.")
    return None


# ───────────────────────── macOS ─────────────────────────


def run_tool(cmd: List[str], timeout: float = 90.0) -> Tuple[int, str]:
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        raise HelperError(f"{cmd[0]} did not answer in {timeout:g} seconds.")
    return r.returncode, r.stdout.decode("utf-8", "replace")


def parse_drutil(text: str) -> Dict[str, Any]:
    """`drutil status`, as the disc description Mmc.info() gives."""
    out: Dict[str, Any] = {"model": "", "revision": "", "disc": False}
    lines = text.splitlines()
    for at, line in enumerate(lines):
        if re.match(r"\s*Vendor\s+Product", line) and at + 1 < len(lines):
            parts = lines[at + 1].split()
            out["revision"] = parts[-1] if len(parts) > 2 else ""
            out["model"] = " ".join(parts[:-1] if len(parts) > 2 else parts)
    kind = re.search(r"Type:\s*(.+?)(?:\s{2,}|$)", text, re.MULTILINE)
    name = kind.group(1).strip() if kind else ""
    if not name or "no media" in name.lower():
        return out
    base = name.upper().replace(" ", "")
    profile = {"CD-R": CD_R, "DVD-R": DVD_R, "DVD+R": DVD_PLUS_R, "BD-R": BD_R, "CD-RW": 0x0A, "DVD-RW": 0x14, "DVD+RW": 0x1A,
               "DVD-RAM": 0x12, "BD-RE": 0x43, "DVD+RDL": 0x2B, "DVD-RDL": 0x15, "CD-ROM": 0x08, "DVD-ROM": 0x10, "BD-ROM": 0x40}.get(base, 0xFFFF)
    writable = re.search(r"Writability:[ \t]*(.*)", text)
    states = writable.group(1).lower() if writable else ""
    free = re.search(r"Space Free:.*?blocks:\s*(\d+)", text)
    node = re.search(r"Name:\s*(/dev/\S+)", text)
    speeds = re.search(r"Write Speeds?:\s*(.+)", text)
    family = "cd" if profile in (0x08, 0x09, 0x0A) else "bdr" if profile >= 0x40 else "dvd"
    out.update(
        disc=True, profile=profile, name=PROFILE_NAMES.get(profile, name), nwa=0, free=int(free.group(1)) if free else 0,
        status="blank" if "blank" in states else "appendable" if "appendable" in states else "complete",
        erasable=profile in (0x0A, 0x12, 0x13, 0x14, 0x1A, 0x43), layers=2 if "DL" in base else 1, media_id="",
        speeds=sorted(round(float(x) * ONE_X[family]) for x in re.findall(r"([\d.]+)x", speeds.group(1))) if speeds else [],
        node=node.group(1) if node else "",
    )
    if profile == BD_R and out["status"] == "blank":
        out["layers"] = 2 if out["free"] > BD_R_SECTORS else 1
        out["spare"] = out["free"] < BD_R_SECTORS
    return out


def count_burners(text: str) -> int:
    """The drives in `drutil list`: one numbered line each, under the column titles."""
    return len(re.findall(r"^\s*\d+\s+\S", text, re.MULTILINE))


def growisofs_path() -> str:
    for p in (shutil.which("growisofs"), "/opt/homebrew/bin/growisofs", "/usr/local/bin/growisofs", "/opt/local/bin/growisofs"):
        if p and os.path.exists(p):
            return p
    return ""


def mac_burn_command(info: Dict[str, Any], path: str, media: str, speed: int, growisofs: str) -> List[str]:
    if media == "bdr" and growisofs and info.get("node"):
        return [growisofs, "-use-the-force-luke=spare:none", "-use-the-force-luke=notray", "-use-the-force-luke=tty", "-dvd-compat", f"-speed={speed}",
                "-Z", f"{info['node']}={path}"]
    if media == "bdr":
        raise Refused("Cannot start writing: a BD-R needs growisofs on a Mac, because Apple's tools may add spare areas that shift "
                      "the picture. Get it with Homebrew (brew install dvd+rw-tools), or on an Intel Mac with MacPorts "
                      "(sudo port install dvdrw-tools), then burn again. Nothing was written.")
    return ["hdiutil", "burn", "-noaddpmap", "-nooptimizeimage", "-noverifyburn", "-noeject", "-puppetstrings", "-speed", str(speed), path]


class MacDrive:
    """The Mac's first burner, through Apple's drutil and hdiutil (and growisofs for a BD-R)."""

    device = "disc drive"

    def check_tools(self, info: Dict[str, Any], media: str) -> None:
        mac_burn_command(info, "", media, 1, growisofs_path())
        self.one_burner()

    def one_burner(self) -> None:
        """`drutil status` and `hdiutil burn` each pick a drive by themselves, and they name drives in different ways
        (drutil: number, bus or vendor; hdiutil -device: an OpenFirmware path): with two, the checked one may not be burned."""
        code, text = run_tool(["drutil", "list"])
        if code:
            raise Refused(f"Cannot start writing: drutil could not list the disc drives: {text.strip()[:300]} Nothing was written.")
        if count_burners(text) > 1:
            raise Refused("Cannot start writing: this Mac has more than one disc burner, and the helper cannot make sure the disc "
                          "is written in the one it checked. Disconnect the others, then burn again. Nothing was written.")

    def info(self) -> Dict[str, Any]:
        code, text = run_tool(["drutil", "status"])
        if code:
            raise HelperError(f"drutil could not read the drive: {text.strip()[:300]}")
        return parse_drutil(text)

    def tray_status(self) -> int:
        return TRAY_DISC if self.info()["disc"] else TRAY_NO_DISC

    def tray(self, action: str) -> None:
        code, text = run_tool(["drutil", "tray", "eject" if action == "eject" else "close"])
        if code:
            raise HelperError(text.strip()[:300] or "drutil failed")

    def _open(self) -> Tuple[int, int]:
        import fcntl

        node = self.info().get("node")
        if not node:
            raise HelperError("macOS gave no device name for this disc.")
        fd = os.open(node.replace("/dev/disk", "/dev/rdisk"), os.O_RDONLY)
        try:
            count = struct.unpack("Q", fcntl.ioctl(fd, 0x40086419, bytes(8)))[0]  # DKIOCGETBLOCKCOUNT
            size = struct.unpack("I", fcntl.ioctl(fd, 0x40046418, bytes(4)))[0]  # DKIOCGETBLOCKSIZE
        except BaseException:
            os.close(fd)
            raise
        return fd, count * size // SECTOR

    def capacity(self) -> int:
        fd, sectors = self._open()
        os.close(fd)
        return sectors

    def read(self, lba: int, count: int) -> bytes:
        fd, _ = self._open()
        try:
            return os.pread(fd, count * SECTOR, lba * SECTOR)
        finally:
            os.close(fd)

    def burn(self, path: str, media: str, speed: int, emit: Callable[[str], None], cancelled: Callable[[], bool],
             go: Callable[[], None]) -> None:
        info = self.info()
        sectors = os.path.getsize(path) // SECTOR
        check_disc(info, media, sectors)
        cmd = mac_burn_command(info, path, media, speed, growisofs_path())
        self.one_burner()  # again: a second one may have been connected during the copy
        go()
        emit(f"Starting write at speed {speed}x with {os.path.basename(cmd[0])}")
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        done, last = threading.Event(), 0.0

        def watch() -> None:
            while not done.wait(0.5):
                if cancelled():
                    proc.terminate()
                    return

        threading.Thread(target=watch, daemon=True).start()
        try:
            assert proc.stdout
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                m = re.match(r"PERCENT:([\d.]+)", line)
                if m:
                    share = min(float(m.group(1)), 100.0)
                    if share > last:
                        last = share
                        emit(f"{max(1, int(sectors * share / 100)) * SECTOR}/{sectors * SECTOR} ({share:5.1f}%)")
                elif line and not line.startswith("PERCENT:"):
                    emit(line[8:] if line.startswith("MESSAGE:") else line)
            code = proc.wait()
        finally:
            done.set()
        if cancelled() and code:
            raise Cancelled("cancelled")
        if code:
            raise HelperError(f"{os.path.basename(cmd[0])} ended with error {code}.")


def find_drive(wanted: str = "") -> Any:
    if sys.platform == "win32":
        return find_windows_drive(wanted)
    if sys.platform == "darwin":
        code, text = run_tool(["drutil", "status"])
        return MacDrive() if code == 0 and parse_drutil(text)["model"] else None
    raise HelperError("The burn helper is for Windows and macOS. On Linux, HoloBurn in Docker reaches the drive by itself.")


# ───────────────────────── the paired server ─────────────────────────


class NotPaired(HelperError):
    pass


class Replaced(HelperError):
    pass


class NewSession(HelperError):
    pass


class Offline(HelperError):
    pass


def sign(key: str, what: str, path: str, session: str, number: str, body: bytes) -> str:
    text = "\n".join((what, path, session, number, hashlib.sha256(body).hexdigest()))
    return hmac.new(key.encode("ascii"), text.encode("ascii"), hashlib.sha256).hexdigest()


def trusted_roots(apple: str = "/etc/ssl/cert.pem") -> ssl.SSLContext:
    """Python from python.org knows no certificate authorities on a Mac until an extra script ran: use macOS's own list then."""
    known = ssl.get_default_verify_paths()
    missing = sys.platform == "darwin" and not known.cafile and not known.capath and os.path.exists(apple)
    return ssl.create_default_context(cafile=apple if missing else None)


def urllib_post(url: str, body: bytes, headers: Dict[str, str], timeout: float) -> Tuple[int, Dict[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    handlers: List[Any] = [urllib.request.ProxyHandler({})]
    if url.startswith("https:"):
        handlers.append(urllib.request.HTTPSHandler(context=trusted_roots()))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(request, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
    except (OSError, ValueError) as e:  # URLError, timeouts, a broken answer
        raise Offline(str(getattr(e, "reason", e)))


class Server:
    """Calls to the paired server. Both sides prove that they know the key, and the key itself is never sent."""

    BASE = "/api/burn-helper/agent/"

    def __init__(self, url: str, key: str, post: Any = urllib_post):
        self.url = url.rstrip("/")
        self.key = key
        self.post = post
        self.session = ""
        self.number = 0
        self.lock = threading.Lock()

    def raw(self, name: str, message: Dict[str, Any], timeout: float = 30.0) -> bytes:
        body = json.dumps(message).encode("utf-8")
        path = self.BASE + name
        with self.lock:
            self.number += 1
            session, number = ("", secrets.token_hex(16)) if name == "hello" else (self.session, str(self.number))
        headers = {"Content-Type": "application/json", "User-Agent": "holoburn-helper",
                   "X-HoloBurn-Helper": f"{session}:{number}:{sign(self.key, 'ask', path, session, number, body)}"}
        code, got, answer = self.post(self.url + path, body, headers, timeout)
        if code == 200:
            if not hmac.compare_digest(got.get("x-holoburn-sign", ""), sign(self.key, "answer", path, session, number, answer)):
                raise Offline("the answer did not come from the paired HoloBurn")
            return answer
        if code == 401:
            raise NotPaired("HoloBurn does not know this helper any more. Download it again in HoloBurn, Settings, Burn Helper.")
        if code == 404:
            raise Refused("Cannot start writing: the burn was cancelled. Nothing was written.")
        if code == 409:
            raise NewSession("HoloBurn was restarted")
        if code == 410:
            raise Replaced("Another copy of the burn helper took over.")
        raise Offline(f"HoloBurn answered with error {code}")

    def call(self, name: str, message: Dict[str, Any], timeout: float = 30.0) -> Dict[str, Any]:
        return json.loads(self.raw(name, message, timeout).decode("utf-8"))

    def hello(self, status: Dict[str, Any]) -> None:
        got = self.call("hello", {"version": VERSION, "os": platform.system(), "computer": platform.node(), **status})
        with self.lock:
            self.session, self.number = str(got["session"]), 0


class Reporter:
    """Sends the log of a burn to the server while the burn runs, and hears about a cancel."""

    def __init__(self, server: Server, command: str, every: float = 1.0):
        self.server, self.command, self.every = server, command, every
        self.lines: List[str] = []
        self.sent = 0  # number of the last package the server has
        self.cancel = False
        self.lost = False  # the server gave this burn up (it was restarted): a disc that is being written is still finished
        self.packet: Optional[List[str]] = None  # lines on their way: sent again unchanged until the server has them
        self.guard = threading.Lock()  # for `lines`, held for a moment only: the burn must never wait for the network
        self.sending = threading.Lock()
        self.ended = threading.Event()
        self.last = 0.0
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def emit(self, line: str) -> None:
        say(line)
        with self.guard:
            self.lines.append(line)

    def flush(self, **extra: Any) -> Dict[str, Any]:
        with self.sending:
            while True:
                again = self.packet is not None
                if self.packet is None:
                    with self.guard:
                        self.packet, self.lines = self.lines, []
                answer = self.server.call("log", {"id": self.command, "n": self.sent + 1, "lines": self.packet, **({} if again else extra)})
                self.packet = None
                self.sent += 1
                self.last = time.monotonic()
                if not again:
                    break
        if answer.get("cancel"):
            self.cancel = True
        return answer

    def _loop(self) -> None:
        while not self.ended.wait(self.every):
            with self.guard:
                quiet = not self.lines and time.monotonic() - self.last < 5
            if quiet:
                continue
            try:
                self.flush()
            except (NewSession, NotPaired, Replaced):
                self.lost = True
                return
            except (Offline, ValueError):
                pass

    def go(self) -> None:
        """The last question before the laser: is this burn still wanted?"""
        for _ in range(5):
            try:
                if not self.flush(go=True).get("go"):
                    self.cancel = True
                    raise Refused("Cannot start writing: the burn was cancelled. Nothing was written.")
                return
            except Offline:
                time.sleep(1)
            except (NewSession, NotPaired, Replaced):
                break
        raise Refused("Cannot start writing: HoloBurn did not confirm the burn. Nothing was written.")

    def finish(self, code: int, limit: float = 170.0) -> None:
        self.ended.set()
        self.thread.join(35)
        until = time.monotonic() + limit
        while not self.lost and time.monotonic() < until:
            try:
                self.flush(done=True, code=code)
                return
            except (NewSession, NotPaired, Replaced):
                break
            except (Offline, ValueError):
                time.sleep(2)
        say("HoloBurn could not be told how this burn ended. Mark the disc in its batch by hand.")


def fetch_image(server: Server, command: str, size: int, folder: str, reporter: Reporter) -> str:
    """Copy the whole image to this computer first: a slow network must not spoil a disc."""
    os.makedirs(folder, exist_ok=True)
    if shutil.disk_usage(folder).free < size + 200 * 1024 * 1024:
        raise Refused(f"Cannot start writing: this computer needs {size / 1e9:.1f} GB of free space in {folder} for the image. Nothing was written.")
    fd, path = tempfile.mkstemp(prefix="holoburn-", suffix=".iso", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            at, shown, fails = 0, time.monotonic(), 0
            reporter.emit(f"Copying the image to this computer ({size / 1e9:.2f} GB)")
            while at < size:
                if reporter.cancel or reporter.lost:
                    raise Refused("Cannot start writing: the burn was cancelled. Nothing was written.")
                try:
                    part = server.raw("file", {"id": command, "at": at, "size": min(DOWNLOAD_CHUNK, size - at)}, timeout=60)
                    if not part:
                        raise Offline("empty answer")
                except Offline as e:
                    fails += 1
                    if fails > 30:
                        raise Refused(f"Cannot start writing: the image could not be copied to this computer ({e}). Nothing was written.")
                    time.sleep(min(fails, 5))
                    continue
                except (NewSession, NotPaired, Replaced):
                    raise Refused("Cannot start writing: the connection to HoloBurn was replaced. Nothing was written.")
                fails = 0
                f.write(part)
                at += len(part)
                if time.monotonic() - shown > 5:
                    shown = time.monotonic()
                    reporter.emit(f"Copying the image to this computer: {100 * at // size}%")
        if os.path.getsize(path) != size:
            raise Refused("Cannot start writing: the copy of the image is not complete. Nothing was written.")
        return path
    except BaseException:
        remove(path)
        raise


def remove(path: str) -> None:
    for _ in range(5):
        try:
            os.unlink(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.5)


def stay_awake(on: bool) -> None:
    try:
        if sys.platform == "win32":
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)  # type: ignore[attr-defined]
        elif sys.platform == "darwin" and on:
            subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL)
    except (OSError, AttributeError):
        pass


class Helper:
    def __init__(self, server: Server, find: Callable[[], Any], folder: str = ""):
        self.server = server
        self.find = find
        self.folder = folder or os.path.join(tempfile.gettempdir(), "HoloBurn")
        self.drive: Any = None
        self.model = ""
        self.looked = 0.0

    def status(self) -> Dict[str, Any]:
        """Is there a drive? Looked up again at most every 15 seconds."""
        if self.drive is None or time.monotonic() - self.looked > 15:
            self.look()
        return {"device": self.drive.device if self.drive else "", "model": self.model}

    def look(self) -> None:
        self.looked = time.monotonic()
        before = self.drive.device if self.drive else ""
        try:
            self.drive = self.find()
        except HelperError as e:
            say(str(e))
            self.drive = None
        if self.drive is None:
            self.model = ""
        elif self.drive.device != before:
            self.model = ""
            say(f"Drive: {self.drive.device}")
        if before and self.drive is None:
            say("The drive is gone.")

    def answer(self, kind: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if self.drive is None:
            self.look()
        if self.drive is None:
            raise HelperError("No disc drive that can burn was found on this computer.")
        if kind == "info":
            info = self.drive.info()
            self.model = info.get("model") or ""
            return info
        if kind == "tray_status":
            return {"status": self.drive.tray_status()}
        if kind == "tray":
            if args.get("action") not in ("eject", "close"):
                raise HelperError("unknown tray action")
            self.drive.tray(args["action"])
            return {}
        if kind == "capacity":
            return {"sectors": self.drive.capacity()}
        if kind == "read":
            lba, count = int(args["lba"]), int(args["count"])
            if lba < 0 or not 0 < count <= CHUNK_SECTORS:
                raise HelperError("bad read")
            return {"hex": self.drive.read(lba, count).hex()}
        raise HelperError(f"this burn helper does not know '{kind}': download it again")

    def checked_drive(self, args: Dict[str, Any]) -> Any:
        """The drive of this computer, if it is the one HoloBurn checked the disc in."""
        self.look()
        if self.drive is None:
            raise Refused("Cannot open drive: no disc drive was found on this computer. Nothing was written.")
        if self.drive.device != args.get("device"):
            raise Refused(f"Cannot start writing: the disc was checked in drive {args.get('device')}, but the drive here is now "
                          f"{self.drive.device}. Press Burn again. Nothing was written.")
        return self.drive

    def burn(self, command: str, args: Dict[str, Any]) -> int:
        reporter = Reporter(self.server, command)
        reporter.thread.start()
        path, code = "", 1
        stay_awake(True)
        try:
            media, speed, size = str(args["media"]), int(args["speed"]), int(args["size"])
            if media not in ONE_X or not 1 <= speed <= 52 or size <= 0 or size % SECTOR:
                raise Refused("Cannot start writing: the image is not a whole number of sectors, or its kind is unknown.")
            drive = self.checked_drive(args)
            info = drive.info()  # all checks run before the long copy; burn() asks once more
            check_disc(info, media, size // SECTOR)
            drive.check_tools(info, media)
            path = fetch_image(self.server, command, size, self.folder, reporter)
            drive = self.checked_drive(args)  # the copy takes minutes: the drive may have changed
            drive.burn(path, media, speed, reporter.emit, lambda: reporter.cancel, reporter.go)
            reporter.emit("The disc is finished.")
            code = 0
        except Cancelled:
            code = 130
        except HelperError as e:
            reporter.emit(f"[error] {e}")
        except Exception as e:  # the server must hear about it whatever it was
            reporter.emit(f"[error] The burn helper failed: {type(e).__name__}: {e}")
        finally:
            stay_awake(False)
            if path:
                remove(path)
        reporter.finish(code)
        return code

    def step(self) -> None:
        """Ask for work once, and do it."""
        got = self.server.call("poll", self.status(), timeout=45).get("command")
        if not got:
            return
        kind, args = str(got["kind"]), got.get("args") or {}
        if kind == "burn":
            say(f"Burn: {args.get('name', '')}")
            self.burn(str(got["id"]), args)
            say("Waiting for the next burn.")
            return
        try:
            answer: Dict[str, Any] = {"ok": True, "data": self.answer(kind, args)}
        except HelperError as e:
            answer = {"ok": False, "error": str(e)}
        except Exception as e:
            answer = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        self.server.call("result", {"id": got["id"], **answer})

    def run(self) -> int:
        connected, complained = False, False
        while True:
            try:
                if not connected:
                    self.server.hello(self.status())
                    connected, complained = True, False
                    say(f"Connected to HoloBurn at {self.server.url}. Leave this window open and burn in HoloBurn.")
                self.step()
            except NewSession:
                connected = False
                time.sleep(1)
            except Refused:  # the server dropped this work in the meantime
                pass
            except (NotPaired, Replaced) as e:
                say(str(e))
                return 1
            except (Offline, ValueError, KeyError) as e:
                if connected or not complained:
                    say(f"No connection to HoloBurn at {self.server.url} ({e}). Trying again until it answers.")
                complained, connected = True, False
                time.sleep(5)


# ───────────────────────── start ─────────────────────────


def ensure_admin() -> bool:
    """Windows lets only an administrator send burn commands. False: a new window with those rights was opened."""
    shell = ctypes.windll.shell32  # type: ignore[attr-defined]
    if shell.IsUserAnAdmin():
        return True
    say("Windows asks for permission now: burning a disc needs administrator rights.")
    args = subprocess.list2cmdline(["-x", os.path.abspath(__file__), *sys.argv[1:], "--pause"])
    if shell.ShellExecuteW(None, "runas", sys.executable, args, None, 1) <= 32:
        raise HelperError("Without administrator rights the helper cannot burn. Start it again and choose Yes.")
    return False


def main(argv: List[str]) -> int:
    wanted = argv[argv.index("--drive") + 1] if "--drive" in argv[:-1] else ""
    if not PAIRED["server"] or not PAIRED["key"]:
        raise HelperError("This file is not paired. Download the burn helper in HoloBurn: Settings, Burn Helper.")
    if sys.platform == "win32" and not ensure_admin():
        return 0
    say(f"HoloBurn burn helper {VERSION}. Close this window to stop it, but never during a burn.")
    if find_drive(wanted) is None:
        say("No disc drive that can burn was found yet. Connect it: the helper keeps looking.")
        for line in PASSED_OVER:
            say("  " + line)
    return Helper(Server(PAIRED["server"], PAIRED["key"]), lambda: find_drive(wanted)).run()


if __name__ == "__main__":
    exit_code = 1
    try:
        exit_code = main(sys.argv[1:])
    except HelperError as error:
        say(str(error))
    except KeyboardInterrupt:
        exit_code = 0
    if "--pause" in sys.argv:
        try:
            input("Press Enter to close this window.")
        except EOFError:
            pass
    sys.exit(exit_code)
