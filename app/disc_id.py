"""A tiny disc ID in the last sectors of a DVD image (the outer rim of the disc).

A burned disc can then be recognised later and linked to the batch history and outcome of the burn.

The block is the last DISC_ID_SECTORS sectors of the ISO: a short arc of the outermost track (16 sectors is about
80 mm of it, roughly a quarter turn, at the track's ~0.01 mm radial width). It holds one 64-byte record, repeated
to fill every sector, so a scratched or unreadable sector does not lose it:

    offset  size  field
    0       4     magic "HBID"
    4       1     version (1)
    5       1     length of the name hint
    6       8     iso_id: random, base32, made when the ISO is built
    14      8     disc_serial: made when the ISO is burned, 8 zero bytes in the ISO file ("not burned yet")
    22      16    name hint (UTF-8, zero padded; short and only a hint)
    38      1     length of the media ID (0: none)
    39      20    media ID: the blank's media ID from the drive (e.g. "MCC 03RG20", "CMCMAG/BA5"), ASCII, zero padded
    59      1     reserved (zero)
    60      4     CRC32 of bytes 0..59 (little endian)

The IDs are covered by the CRC. The burn (Part B) streams the ISO and swaps the tail block for
build_tail_block(iso_id, disc_serial, media_id=...), so the same bytes can be produced anywhere.

The media ID is written at burn time, next to the serial (the ISO file carries none: it does not know which blank
it will get). Version stays 1: a record from before the media ID existed has zeros at 38..59, which a reader takes
as "no media ID", and an older reader ignores those bytes. A media ID tells which spindle a disc came from.

Only DVD and CD images, and Blu-ray movie discs (bluray_disc.py), are stamped. Another BD-R image is not: its bytes are
shuffled by the Blu-ray error correction before they reach the track, so the last ISO sectors do not lie at the outer rim
in file order (the same open question as `_stream_bdr_iso`).

A Blu-ray movie disc needs a UDF anchor in its very last sector. The block then has its records in the 15 sectors before
it, and the last sector keeps the anchor. The reader needs nothing special: it takes any valid record in the last
READ_SECTORS sectors.

Nothing here changes picture data: stamp_iso writes only a tail that is all zero (or already
holds a record). The generators keep that strip free (dvd_geometry.reserve_preset and the --fill-sectors of the 2D
solver, with the image padded back to full length by the server), so a build whose picture still reaches it FAILS
instead of going out without an ID (server._stamp_generated_iso).
"""

from __future__ import annotations

import base64
import binascii
import collections
import ctypes
import fcntl
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple, Optional, Union

log = logging.getLogger("holoburn.disc_id")

SECTOR_SIZE = 2048
MAGIC = b"HBID"
VERSION = 1
RECORD_SIZE = 64
RECORDS_PER_SECTOR = SECTOR_SIZE // RECORD_SIZE
ID_LEN = 8
HINT_LEN = 16
MEDIA_ID_LEN = 20  # at most 20 ASCII characters (the field is 20 bytes after its length byte)
MEDIA_ID_OFFSET = 38  # length byte; the characters follow at 39..58
DISC_ID_SECTORS = 16  # the stamped block; the Mixtape layout keeps these sectors free
READ_SECTORS = 32  # how far from the end the reader looks
NO_SERIAL = b"\x00" * ID_LEN
_ID_RE = re.compile(r"^[A-Z2-7]{%d}$" % ID_LEN)


@dataclass(frozen=True)
class DiscId:
    iso_id: str
    disc_serial: Optional[str]  # None: the ISO file was never burned (or the serial is not in this copy)
    hint: str = ""
    version: int = VERSION
    copies: int = 1  # valid copies of the record that agreed
    media_id: Optional[str] = None  # the blank's media ID written at burn time; None: the record has none


def new_id() -> str:
    """A random 8-character base32 ID (40 bits)."""
    return base64.b32encode(secrets.token_bytes(5)).decode("ascii")


def is_valid_id(value: Optional[str]) -> bool:
    return bool(value) and bool(_ID_RE.match(str(value)))


def _hint_bytes(hint: str) -> bytes:
    ascii_hint = re.sub(r"[^A-Za-z0-9._ -]+", "", (hint or "")).strip()
    return ascii_hint.encode("ascii")[:HINT_LEN]


def clean_media_id(value: Optional[str]) -> str:
    """A media ID as the record keeps it: ASCII letters, digits and . _ / + - : and single spaces only (anything else
    is dropped), at most MEDIA_ID_LEN characters. "" when nothing is left."""
    text = re.sub(r"[^A-Za-z0-9._/+: -]+", "", str(value or ""))
    return re.sub(r" +", " ", text).strip()[:MEDIA_ID_LEN].rstrip()


def same_media_id(a: Optional[str], b: Optional[str]) -> bool:
    """True when two media IDs are the same blank type (case and spacing do not matter). Empty never matches."""
    ca, cb = clean_media_id(a).upper(), clean_media_id(b).upper()
    return bool(ca) and ca == cb


def make_record(iso_id: str, disc_serial: Optional[str] = None, hint: str = "", media_id: Optional[str] = None) -> bytes:
    """One 64-byte record. disc_serial None (or empty) is written as zeros, and so is a missing media_id (it is
    cleaned first: see clean_media_id)."""
    if not is_valid_id(iso_id):
        raise ValueError(f"A disc ID is {ID_LEN} base32 characters (A-Z, 2-7), not {iso_id!r}")
    if disc_serial and not is_valid_id(disc_serial):
        raise ValueError(f"A disc serial is {ID_LEN} base32 characters (A-Z, 2-7), not {disc_serial!r}")
    h = _hint_bytes(hint)
    buf = bytearray(RECORD_SIZE)
    buf[0:4] = MAGIC
    buf[4] = VERSION
    buf[5] = len(h)
    buf[6:14] = iso_id.encode("ascii")
    buf[14:22] = disc_serial.encode("ascii") if disc_serial else NO_SERIAL
    buf[22 : 22 + len(h)] = h
    mid = clean_media_id(media_id).encode("ascii")
    buf[MEDIA_ID_OFFSET] = len(mid)
    buf[MEDIA_ID_OFFSET + 1 : MEDIA_ID_OFFSET + 1 + len(mid)] = mid
    buf[60:64] = zlib.crc32(bytes(buf[:60])).to_bytes(4, "little")
    return bytes(buf)


def build_tail_block(iso_id: str, disc_serial: Optional[str] = None, hint: str = "", sectors: int = DISC_ID_SECTORS,
                     media_id: Optional[str] = None) -> bytes:
    """The exact bytes of the last `sectors` sectors: the record, repeated to fill every sector."""
    return make_record(iso_id, disc_serial, hint, media_id) * (RECORDS_PER_SECTOR * sectors)


def _anchor(tail: bytes, total_sectors: int) -> bytes:
    """The last sector of `tail` (the end of an image of `total_sectors`) if it is a valid UDF anchor for that place
    (ECMA-167 3/7.2 and 3/10.2), else b"". Tag, checksum, CRC and sector number together are never picture data."""
    sector = tail[-SECTOR_SIZE:]
    if len(sector) < SECTOR_SIZE or sector[:2] != b"\x02\x00" or sector[4] != (sum(sector[:16]) - sector[4]) % 256:
        return b""
    crc, crc_len, where = (int.from_bytes(sector[a:b], "little") for a, b in ((8, 10), (10, 12), (12, 16)))
    if crc_len != 496 or where != total_sectors - 1 or binascii.crc_hqx(sector[16 : 16 + crc_len], 0) != crc:
        return b""
    return sector


def _with_anchor(block: bytes, anchor: bytes) -> bytes:
    """The stamp block with the image's UDF anchor (or b"") kept as its last sector."""
    return block[: len(block) - len(anchor)] + anchor


def parse_record(buf: bytes) -> Optional[DiscId]:
    """The record in 64 bytes, or None when the magic, version, IDs or CRC are wrong."""
    if len(buf) != RECORD_SIZE or buf[:4] != MAGIC or buf[4] != VERSION:
        return None
    if zlib.crc32(buf[:60]).to_bytes(4, "little") != buf[60:64]:
        return None
    try:
        iso_id = buf[6:14].decode("ascii")
        serial_raw = bytes(buf[14:22])
        serial = None if serial_raw == NO_SERIAL else serial_raw.decode("ascii")
        hint_len = min(buf[5], HINT_LEN)
        hint = buf[22 : 22 + hint_len].decode("ascii")
    except UnicodeDecodeError:
        return None
    if not is_valid_id(iso_id) or (serial is not None and not is_valid_id(serial)):
        return None
    return DiscId(iso_id=iso_id, disc_serial=serial, hint=hint, version=buf[4], media_id=_parse_media_id(buf))


def _parse_media_id(buf: bytes) -> Optional[str]:
    """The media ID of a record, or None for zeros (a record from before the field existed) or a field that is not a
    clean one (a length over the limit, or bytes that are not ASCII): the rest of the record still counts."""
    n = buf[MEDIA_ID_OFFSET]
    if not n or n > MEDIA_ID_LEN:
        return None
    try:
        text = buf[MEDIA_ID_OFFSET + 1 : MEDIA_ID_OFFSET + 1 + n].decode("ascii")
    except UnicodeDecodeError:
        return None
    return clean_media_id(text) or None


def parse_tail(data: bytes) -> Optional[DiscId]:
    """The ID in a block of tail bytes: every valid record counts, the one most copies agree on wins."""
    found: collections.Counter[tuple[str, Optional[str], str, Optional[str]]] = collections.Counter()
    for off in range(0, len(data) - RECORD_SIZE + 1, RECORD_SIZE):
        rec = parse_record(data[off : off + RECORD_SIZE])
        if rec is not None:
            found[(rec.iso_id, rec.disc_serial, rec.hint, rec.media_id)] += 1
    if not found:
        return None
    (iso_id, serial, hint, media_id), copies = found.most_common(1)[0]
    return DiscId(iso_id=iso_id, disc_serial=serial, hint=hint, copies=copies, media_id=media_id)


# ───────────────────────── reading and writing ─────────────────────────


def _device_size(path: Path) -> int:
    """Size in bytes of a regular file or a block device."""
    try:
        with open(path, "rb") as f:
            return f.seek(0, os.SEEK_END)
    except OSError:
        pass
    out = subprocess.run(["blockdev", "--getsize64", str(path)], capture_output=True, text=True, timeout=10)
    return int(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip().isdigit() else 0


SG_IO = 0x2285
SG_DXFER_FROM_DEV = -3


class _SgIoHdr(ctypes.Structure):
    _fields_ = [
        ("interface_id", ctypes.c_int), ("dxfer_direction", ctypes.c_int),
        ("cmd_len", ctypes.c_ubyte), ("mx_sb_len", ctypes.c_ubyte), ("iovec_count", ctypes.c_ushort),
        ("dxfer_len", ctypes.c_uint), ("dxferp", ctypes.c_void_p), ("cmdp", ctypes.c_void_p),
        ("sbp", ctypes.c_void_p), ("timeout", ctypes.c_uint), ("flags", ctypes.c_uint),
        ("pack_id", ctypes.c_int), ("usr_ptr", ctypes.c_void_p),
        ("status", ctypes.c_ubyte), ("masked_status", ctypes.c_ubyte), ("msg_status", ctypes.c_ubyte),
        ("sb_len_wr", ctypes.c_ubyte), ("host_status", ctypes.c_ushort), ("driver_status", ctypes.c_ushort),
        ("resid", ctypes.c_int), ("duration", ctypes.c_uint), ("info", ctypes.c_uint),
    ]


def _sg_cmd(fd: int, cdb: bytes, length: int) -> bytes:
    """One SCSI read command sent straight to the drive (SG_IO). Raises OSError when the drive says no."""
    buf = ctypes.create_string_buffer(length)
    cmd = ctypes.create_string_buffer(cdb, len(cdb))
    sense = ctypes.create_string_buffer(32)
    hdr = _SgIoHdr(interface_id=ord("S"), dxfer_direction=SG_DXFER_FROM_DEV, cmd_len=len(cdb), mx_sb_len=32,
                   dxfer_len=length, dxferp=ctypes.addressof(buf), cmdp=ctypes.addressof(cmd),
                   sbp=ctypes.addressof(sense), timeout=20000)
    fcntl.ioctl(fd, SG_IO, hdr)
    if hdr.status != 0 or hdr.host_status != 0 or hdr.driver_status not in (0, 8):
        raise OSError(f"the drive refused the read (status {hdr.status})")
    return buf.raw[: length - max(0, hdr.resid)]


CD_MAX_SECTORS = 99 * 60 * 75  # no CD is longer
POST_GAP_SECTORS = 150  # empty sectors after the picture track of an audio CD (audio_cd.py)


def find_tail(total: int, n: int, read_window: Callable[[int], tuple[bytes, Optional[OSError]]]) -> bytes:
    """The last n sectors of a disc of `total` sectors. On an audio CD with a picture the image ends 150 sectors before the
    disc does, so on a CD whose last sectors hold no ID the ones before that gap are read too, and returned if they hold one.
    `read_window(end)` reads the n sectors before `end`: the bytes (zeros where the disc is damaged) and the read error."""
    out, damage = read_window(total)
    if parse_tail(out) is not None:
        return out
    if POST_GAP_SECTORS + n < total <= CD_MAX_SECTORS:
        before, gap_damage = read_window(total - POST_GAP_SECTORS)
        if parse_tail(before) is not None:
            return before
        if not any(out):  # this may well be the gap, so the damage is where the ID belongs
            damage = damage or gap_damage
    if damage is not None:
        raise damage  # "no ID" would be a guess: the disc could not be read
    return out


def read_tail_sg(path: Union[str, Path], sectors: int = READ_SECTORS) -> bytes:
    """The last `sectors` sectors of the disc in a drive, read with SCSI commands instead of through the kernel's
    block device. After a burn that did not move the tray the kernel still knows the blank disc (a size of a few
    KiB), but the drive knows the finished one, so this is the read that sees the new data."""
    fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK)
    try:
        cap = _sg_cmd(fd, bytes([0x25, 0, 0, 0, 0, 0, 0, 0, 0, 0]), 8)
        if len(cap) < 8:
            return b""
        last = int.from_bytes(cap[0:4], "big")
        block = int.from_bytes(cap[4:8], "big")
        if block != SECTOR_SIZE or last <= 0:
            return b""
        n = min(sectors, last + 1)

        def read(lba: int, count: int) -> bytes:
            cdb = bytes([0x28, 0]) + lba.to_bytes(4, "big") + bytes([0]) + count.to_bytes(2, "big") + bytes([0])
            return _sg_cmd(fd, cdb, count * SECTOR_SIZE)

        def window(end: int) -> tuple[bytes, Optional[OSError]]:
            out = b""
            lba = end - n
            damage: Optional[OSError] = None
            while len(out) < n * SECTOR_SIZE:
                count = min(16, end - lba)
                try:
                    out += read(lba, count)
                except OSError as exc:  # a scratch: the ID has copies in every one of the last sectors, so any good one is enough
                    damage = exc
                    if lba + count < end:  # picture data before the ID
                        out += bytes(count * SECTOR_SIZE)
                    else:
                        for one in range(lba, lba + count):
                            try:
                                out += read(one, 1)
                            except OSError:
                                out += bytes(SECTOR_SIZE)
                lba += count
            return out, damage

        return find_tail(last + 1, n, window)
    finally:
        os.close(fd)


def read_tail(path: Union[str, Path], sectors: int = READ_SECTORS) -> bytes:
    """The last `sectors` whole sectors of an ISO file or a block device ('' when there is none)."""
    p = Path(path)
    if p.is_block_device():
        try:
            data = read_tail_sg(p, sectors)
            if data:
                return data
        except (OSError, ValueError):
            pass  # no SG_IO on this device: read it as a block device below
        # growisofs no longer reloads the tray after a burn, so the kernel may still hold the disc as it was before
        # the burn: drop its cached blocks so the read comes from the disc.
        try:
            subprocess.run(["blockdev", "--flushbufs", str(p)], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    size = _device_size(p) // SECTOR_SIZE * SECTOR_SIZE
    n = min(sectors, size // SECTOR_SIZE)
    if n <= 0:
        return b""
    with open(p, "rb") as f:

        def window(end: int) -> tuple[bytes, Optional[OSError]]:
            f.seek((end - n) * SECTOR_SIZE)
            return f.read(n * SECTOR_SIZE), None

        return find_tail(size // SECTOR_SIZE, n, window) if p.is_block_device() else window(size // SECTOR_SIZE)[0]


class StuckRead(subprocess.TimeoutExpired):
    """The read did not end even after it was killed: the drive is not answering. `alive()` says whether it still hangs."""

    def __init__(self, cmd: Any, timeout: float, alive: Callable[[], bool]) -> None:
        super().__init__(cmd, timeout)
        self.alive = alive


def read_tail_killable(path: Union[str, Path], sectors: int = READ_SECTORS, timeout: float = 25.0) -> bytes:
    """read_tail in a child process that is killed when it takes longer than `timeout` seconds, so a stuck drive
    read really ends (a thread blocked in a read of a device cannot be stopped). Raises subprocess.TimeoutExpired
    when it was killed and OSError when the read failed."""
    code = ("import sys; sys.path.insert(0, sys.argv[2]); import disc_id; "
            "sys.stdout.buffer.write(disc_id.read_tail(sys.argv[1], int(sys.argv[3])))")
    proc = subprocess.Popen([sys.executable, "-I", "-c", code, str(path), str(Path(__file__).resolve().parent), str(sectors)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            log.warning("The read of %s did not end after it was killed (stuck in the kernel).", path)
            raise StuckRead(proc.args, timeout, lambda: proc.poll() is None) from None
        raise
    if proc.returncode != 0:
        tail = (err or b"").decode("utf-8", "replace").strip().splitlines()
        raise OSError(tail[-1] if tail else f"the read of {path} failed")
    return out


def read_id_from(path: Union[str, Path]) -> Optional[DiscId]:
    """The disc ID stamped in the last ~32 sectors of an ISO file or a drive, or None. Never raises on an
    unreadable or unstamped file."""
    try:
        return parse_tail(read_tail(path))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def tail_state(path: Union[str, Path]) -> str:
    """'clear' (the stamp block is all zero bytes), 'stamped' (it holds a valid ID record) or 'occupied'. A UDF anchor in
    the last sector does not count: a stamp keeps it."""
    data = read_tail(path, DISC_ID_SECTORS)
    if len(data) < DISC_ID_SECTORS * SECTOR_SIZE:
        return "occupied"  # too small an image to carry one
    data = data[: len(data) - len(_anchor(data, _device_size(Path(path)) // SECTOR_SIZE))]
    if not any(data):
        return "clear"
    return "stamped" if parse_tail(data) is not None else "occupied"


def stamp_iso(
    path: Union[str, Path],
    iso_id: str,
    hint: str = "",
    disc_serial: Optional[str] = None,
    *,
    reserved: bool = False,
    warn: Optional[Callable[[str], None]] = None,
) -> bool:
    """Write the disc ID block into the last sectors of the ISO file. Returns True when it was written.

    Only a tail that is all zero, or that already holds an ID record (it is replaced), is written. A UDF anchor in the last
    sector (a Blu-ray movie disc) stays: the ID then fills the sectors before it. Anything else
    is picture or file data: it is left alone, a warning is logged and False is returned (the server turns that
    into a failed build for a freshly generated image: the generators keep the strip free, so it can only happen
    when a picture reaches the rim anyway). `reserved=True` writes whatever is there (nothing in the app uses it).
    """
    p = Path(path)
    say = warn or (lambda msg: log.warning("%s", msg))
    try:
        size = p.stat().st_size
        if size < 64 * SECTOR_SIZE or size % SECTOR_SIZE:
            log.info("Disc ID not written to %s: not a disc image (too small, or not whole 2048-byte sectors).", p.name)
            return False
        if not reserved:
            state = tail_state(p)
            if state == "occupied":
                say(f"Disc ID not written to {p.name}: its last {DISC_ID_SECTORS} sectors are not empty (picture data).")
                return False
        block = _with_anchor(build_tail_block(iso_id, disc_serial, hint), _anchor(read_tail(p, 1), size // SECTOR_SIZE))
        with open(p, "r+b") as f:
            f.seek(size - len(block))
            f.write(block)
            f.flush()
            os.fsync(f.fileno())
    except (OSError, ValueError) as exc:
        say(f"Disc ID not written to {p.name}: {exc}")
        return False
    return True


class SerialSwap(NamedTuple):
    found: Optional[DiscId]  # the ID now in the file (with the serial asked for), or None when it is not there
    written: bool  # True when the file may differ from before (a write was attempted and not undone)


def _write_tail(p: Path, size: int, block: bytes) -> None:
    with open(p, "r+b") as f:
        f.seek(size - len(block))
        f.write(block)
        f.flush()
        os.fsync(f.fileno())


def swap_serial(path: Union[str, Path], disc_serial: Optional[str], media_id: Optional[str] = None) -> SerialSwap:
    """Put a per-burn serial (and the blank's media ID) into the stamp block of an ISO file that already carries this
    tool's block, or take them out again (serial None: the media ID goes with it). Used around a burn: the block is the same length, so nothing else in the file moves and the
    ISO is never copied.

    The block is rewritten only when it is byte for byte what build_tail_block makes for the ID it holds (any other
    content is picture data or damaged: it is left alone; a UDF anchor in the last sector is kept), and the result is read back and checked; if it does not
    match, the old block is put back at once. `written` says whether the file may have been changed, whatever else
    went wrong (a failed timestamp reset does not undo or hide a write)."""
    p = Path(path)
    if disc_serial is not None and not is_valid_id(disc_serial):
        raise ValueError(f"A disc serial is {ID_LEN} base32 characters (A-Z, 2-7), not {disc_serial!r}")
    try:
        st = p.stat()
        size = st.st_size
        if size < 64 * SECTOR_SIZE or size % SECTOR_SIZE:
            return SerialSwap(None, False)
        current = read_tail(p, DISC_ID_SECTORS)
        found = parse_tail(current)
        anchor = _anchor(current, size // SECTOR_SIZE)
        if found is None or current != _with_anchor(build_tail_block(found.iso_id, found.disc_serial, found.hint, media_id=found.media_id), anchor):
            return SerialSwap(None, False)
        block = _with_anchor(build_tail_block(found.iso_id, disc_serial, found.hint, media_id=media_id if disc_serial else None), anchor)
        if block == current:
            return SerialSwap(found, False)
        assert len(block) == len(current)  # same length: nothing else in the file moves
    except OSError as exc:
        log.warning("Disc serial not written to %s: %s", p.name, exc)
        return SerialSwap(None, False)
    written = True  # from here on the file may have changed
    ok = False
    try:
        _write_tail(p, size, block)
        ok = p.stat().st_size == size and read_tail(p, DISC_ID_SECTORS) == block
    except OSError as exc:
        log.warning("Disc serial not written to %s: %s", p.name, exc)
    if not ok:  # put the old block back at once: the disc is burned without a serial
        try:
            _write_tail(p, size, current)
            written = read_tail(p, DISC_ID_SECTORS) != current
        except OSError as exc:
            log.warning("Could not restore the disc ID block of %s: %s", p.name, exc)
    try:
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # a burn request remembers the file's time: leave it as it was
    except OSError as exc:
        log.warning("Could not reset the modification time of %s: %s", p.name, exc)
    return SerialSwap(parse_tail(block) if ok else None, written)


def set_serial(path: Union[str, Path], disc_serial: Optional[str], media_id: Optional[str] = None) -> Optional[DiscId]:
    """swap_serial, answering only the ID written (None when it was not)."""
    return swap_serial(path, disc_serial, media_id).found


def has_serial(path: Union[str, Path]) -> bool:
    found = read_id_from(path)
    return found is not None and found.disc_serial is not None


# ───────────────────────── lookup ─────────────────────────


def _iter_history(batches: Iterable[dict[str, Any]]) -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
    for b in batches:
        for entry in b.get("history") or []:
            yield b, entry


def find_in_outputs(outputs_dir: Path, iso_id: str) -> Optional[dict[str, Any]]:
    """The output folder whose meta.json carries this ISO ID: {id, name, kind, iso_name, disc_id, ...} or None."""
    if not is_valid_id(iso_id) or not outputs_dir.is_dir():
        return None
    for d in outputs_dir.iterdir():
        meta_file = d / "meta.json"
        if not meta_file.is_file():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict) and meta.get("disc_id") == iso_id:
            isos = sorted(d.glob("*.iso"))
            return {
                "id": d.name,
                "name": meta.get("name", d.name),
                "kind": meta.get("kind", "disc"),
                "iso_name": isos[0].name if isos else None,
                "disc_id": iso_id,
                "library_item_id": meta.get("library_item_id"),
                "library_item_name": meta.get("library_item_name"),
            }
    return None


def history_for(batches: Iterable[dict[str, Any]], iso_id: str, output_id: Optional[str] = None) -> list[dict[str, Any]]:
    """Batch history entries of burns of this ISO: by ISO ID, else (an entry without one) by the output folder it is
    linked to. An ISO file name is not enough: a deleted ISO's name is free for another picture."""
    out = []
    for b, entry in _iter_history(batches):
        eid = entry.get("disc_id")
        if eid == iso_id or (not eid and output_id and entry.get("output_id") == output_id):
            out.append({**entry, "batch_id": b.get("id"), "batch_name": b.get("name")})
    return out


def find_by_disc_id(outputs_dir: Path, batches: Iterable[dict[str, Any]], iso_id: str) -> Optional[dict[str, Any]]:
    """{"item": the library output (the ISO), "history": [burn entries of it]} for an ISO ID, or None."""
    batches = list(batches)
    item = find_in_outputs(outputs_dir, iso_id)
    hist = history_for(batches, iso_id, item["id"] if item else None)
    if item is None and not hist:
        return None
    return {"item": item, "history": hist}


def find_by_disc_serial(outputs_dir: Path, batches: Iterable[dict[str, Any]], disc_serial: str) -> Optional[dict[str, Any]]:
    """The same for a per-burn serial: the burn entry, its batch and the ISO that was burned. A rewritable disc keeps
    its serial when it is burned again, so the newest burn with the serial is the one on the disc now."""
    batches = list(batches)
    if not is_valid_id(disc_serial):
        return None
    found = None
    for b, entry in _iter_history(batches):
        if entry.get("disc_serial") == disc_serial and (found is None or int(entry.get("ts") or 0) >= int(found[1].get("ts") or 0)):
            found = (b, entry)
    if found is None:
        return None
    b, entry = found
    iso_id = entry.get("disc_id")
    item = find_in_outputs(outputs_dir, iso_id) if iso_id else None
    return {"item": item, "history": [{**entry, "batch_id": b.get("id"), "batch_name": b.get("name")}]}
