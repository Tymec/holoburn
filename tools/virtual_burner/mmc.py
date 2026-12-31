"""The MMC recorder behind the USB bridge: one SCSI command in, status, data and sense out.

Written from the public MMC-6, SPC and SFF-8090 command descriptions. A command that is not emulated answers
ILLEGAL REQUEST and is marked "unsupported" in the log, so a guest that needs one is easy to spot.
"""

from __future__ import annotations

import struct
from typing import Any, Callable, Optional

from .disc import BD_SPARE_DEFAULT_BLOCKS, SECTOR, Disc

VENDOR, PRODUCT, REVISION = "HOLOBURN", "VIRTUAL BURNER", "1.00"
SERIAL = "484F4C4F4255524E"  # USB mass storage wants 12 or more characters of 0-9 A-F
FIRMWARE_DATE = b"20260101000000\0\0"
BUFFER_BYTES = 4 * 1024 * 1024
READ_KBS = 11080

Sense = tuple[int, int, int]
NO_SENSE: Sense = (0, 0, 0)
NOT_READY_CLOSED: Sense = (2, 0x3A, 0x01)
NOT_READY_OPEN: Sense = (2, 0x3A, 0x02)
BAD_COMMAND: Sense = (5, 0x20, 0x00)
BAD_LBA: Sense = (5, 0x21, 0x00)
BAD_WRITE_LBA: Sense = (5, 0x21, 0x02)
BAD_CDB_FIELD: Sense = (5, 0x24, 0x00)
BAD_PARAMETER: Sense = (5, 0x26, 0x00)
BAD_MEDIUM_FORMAT: Sense = (5, 0x30, 0x05)  # cannot write medium: incompatible format
NO_SAVED_PAGES: Sense = (5, 0x39, 0x00)
REMOVAL_PREVENTED: Sense = (5, 0x53, 0x02)
SESSION_CLOSED: Sense = (5, 0x72, 0x03)  # session fixation error: incomplete track in session / disc is closed
UA_NEW_MEDIUM: Sense = (6, 0x28, 0x00)
UA_RESET: Sense = (6, 0x29, 0x00)


class CheckCondition(Exception):
    def __init__(self, sense: Sense):
        super().__init__(sense)
        self.sense = sense


def be16(b: bytes, at: int) -> int:
    return int.from_bytes(b[at : at + 2], "big")


def be32(b: bytes, at: int) -> int:
    return int.from_bytes(b[at : at + 4], "big")


def mode_pages() -> dict[int, bytearray]:
    """Default mode pages, without the capabilities page (0x2A is built on request)."""
    write = bytearray(52)  # 05h write parameters
    write[0:2] = bytes([0x05, 50])
    write[2] = 0x40  # BUFE, write type 0 = packet/incremental
    write[3] = 0xC5  # multi-session 11b, track mode 5
    write[4] = 8  # data block type: mode 1, 2048 bytes
    write[5] = 16
    write[10:14] = struct.pack(">I", 16)  # packet size
    write[14:16] = struct.pack(">H", 150)
    return {
        0x01: bytearray([0x01, 10, 0x80, 32, 0, 0, 0, 0, 1, 0, 0, 0]),
        0x05: write,
        0x08: bytearray([0x08, 10, 0x04] + [0] * 9),  # write cache on
        0x0D: bytearray([0x0D, 6, 0, 0, 0, 60, 0, 75]),
        0x1A: bytearray([0x1A, 10] + [0] * 10),
        0x1D: bytearray([0x1D, 10, 0, 0, 0, 0, 0, 60, 14, 16, 0, 0]),
    }


class Drive:
    """One drive with at most one disc. `execute` returns (status, data_in, log fields)."""

    # Commands that do not report a pending unit attention.
    UA_EXEMPT = {0x03, 0x12, 0x46, 0x4A, 0xA0}

    def __init__(self, disc: Optional[Disc], on_event: Callable[[dict[str, Any]], None] = lambda e: None):
        self.disc = disc
        self.on_event = on_event
        self.tray_open = False
        self.prevent = False
        self.pages = mode_pages()
        self.sense: Sense = NO_SENSE
        self.unit_attention: Optional[Sense] = UA_NEW_MEDIUM if disc else UA_RESET
        self.media_event = 2 if disc else 0  # GET EVENT STATUS: 1 eject request, 2 new media, 3 media removal
        self.write_kbs = disc.media.speeds_kbs[0] if disc else 0
        self.read_kbs = READ_KBS
        self.speed_set_by: Optional[str] = None
        self.sim_nwa: Optional[int] = None  # next address of a laser-off (test write) burn
        self.first_write: Optional[dict[str, Any]] = None
        self.unsupported: dict[str, int] = {}
        self.note: dict[str, Any] = {}
        self.ops: dict[int, tuple[str, Callable[[bytes, bytes], bytes]]] = {
            0x00: ("TEST UNIT READY", self.test_unit_ready),
            0x03: ("REQUEST SENSE", self.request_sense),
            0x04: ("FORMAT UNIT", self.format_unit),
            0x12: ("INQUIRY", self.inquiry),
            0x15: ("MODE SELECT(6)", self.mode_select),
            0x1A: ("MODE SENSE(6)", self.mode_sense),
            0x1B: ("START STOP UNIT", self.start_stop),
            0x1E: ("PREVENT ALLOW MEDIUM REMOVAL", self.prevent_allow),
            0x23: ("READ FORMAT CAPACITIES", self.read_format_capacities),
            0x25: ("READ CAPACITY", self.read_capacity),
            0x28: ("READ(10)", self.read),
            0x2A: ("WRITE(10)", self.write),
            0x2B: ("SEEK(10)", self.need_disc_only),
            0x2E: ("WRITE AND VERIFY(10)", self.write),
            0x2F: ("VERIFY(10)", self.verify),
            0x35: ("SYNCHRONIZE CACHE", self.synchronize_cache),
            0x43: ("READ TOC/PMA/ATIP", self.read_toc),
            0x46: ("GET CONFIGURATION", self.get_configuration),
            0x4A: ("GET EVENT STATUS NOTIFICATION", self.get_event_status),
            0x51: ("READ DISC INFORMATION", self.read_disc_information),
            0x52: ("READ TRACK INFORMATION", self.read_track_information),
            0x53: ("RESERVE TRACK", self.reserve_track),
            0x54: ("SEND OPC INFORMATION", self.need_disc_only),
            0x55: ("MODE SELECT(10)", self.mode_select),
            0x5A: ("MODE SENSE(10)", self.mode_sense),
            0x5B: ("CLOSE TRACK/SESSION", self.close_track_session),
            0x5C: ("READ BUFFER CAPACITY", self.read_buffer_capacity),
            0xA0: ("REPORT LUNS", self.report_luns),
            0xA4: ("REPORT KEY", self.report_key),
            0xA8: ("READ(12)", self.read),
            0xAA: ("WRITE(12)", self.write),
            0xAC: ("GET PERFORMANCE", self.get_performance),
            0xAD: ("READ DISC STRUCTURE", self.read_disc_structure),
            0xB6: ("SET STREAMING", self.set_streaming),
            0xBB: ("SET CD SPEED", self.set_cd_speed),
            0xBD: ("MECHANISM STATUS", self.mechanism_status),
            0xBF: ("SEND DISC STRUCTURE", self.need_disc_only),
        }

    # --- frame ------------------------------------------------------------------------------------------------

    def execute(self, cdb: bytes, data_out: bytes = b"") -> tuple[int, bytes, dict[str, Any]]:
        op = cdb[0]
        name, handler = self.ops.get(op, (f"OPCODE {op:02X}h", None))
        self.note = {}
        data, status = b"", 0
        try:
            if self.unit_attention and op not in self.UA_EXEMPT:
                sense, self.unit_attention = self.unit_attention, None
                raise CheckCondition(sense)
            if handler is None:
                self.unsupported[name] = self.unsupported.get(name, 0) + 1
                self.note["unsupported"] = True
                raise CheckCondition(BAD_COMMAND)
            data = handler(cdb, data_out)
            if op != 0x03:
                self.sense = NO_SENSE
        except CheckCondition as e:
            self.sense, status, data = e.sense, 2, b""
        entry: dict[str, Any] = {"op": name, "cdb": cdb.hex(" "), "status": "ok" if status == 0 else "check"}
        if status:
            entry["sense"] = "%X/%02X/%02X" % self.sense
        entry.update(self.note)
        if data_out and op not in (0x2A, 0x2E, 0xAA):
            entry["data_out"] = data_out[:256].hex(" ")
        return status, data, entry

    def reset(self) -> None:
        """A USB reset: the disc keeps its state, settings go back to the defaults."""
        self.pages = mode_pages()
        self.prevent = False
        self.sense = NO_SENSE
        self.unit_attention = self.unit_attention or UA_RESET

    def need_disc(self) -> Disc:
        if self.tray_open:
            raise CheckCondition(NOT_READY_OPEN)
        if self.disc is None:
            raise CheckCondition(NOT_READY_CLOSED)
        return self.disc

    @property
    def ready_disc(self) -> Optional[Disc]:
        return None if self.tray_open else self.disc

    def need_disc_only(self, cdb: bytes, out: bytes) -> bytes:
        self.need_disc()
        return b""

    # --- identity and state -----------------------------------------------------------------------------------

    def test_unit_ready(self, cdb: bytes, out: bytes) -> bytes:
        self.need_disc()
        return b""

    def request_sense(self, cdb: bytes, out: bytes) -> bytes:
        sense = self.sense
        if sense == NO_SENSE and self.unit_attention:
            sense, self.unit_attention = self.unit_attention, None
        self.sense = NO_SENSE
        return bytes([0x70, 0, sense[0], 0, 0, 0, 0, 10, 0, 0, 0, 0, sense[1], sense[2], 0, 0, 0, 0])[: cdb[4]]

    def inquiry(self, cdb: bytes, out: bytes) -> bytes:
        alloc = be16(cdb, 3)
        if cdb[1] & 1:
            pages = {
                0x00: bytes([0x00, 0x80, 0x83]),
                0x80: SERIAL.encode(),
                0x83: bytes([2, 1, 0, 24]) + f"{VENDOR:<8}{SERIAL}".encode(),
            }
            if cdb[2] not in pages:
                raise CheckCondition(BAD_CDB_FIELD)
            body = pages[cdb[2]]
            return (bytes([0x05, cdb[2], 0, len(body)]) + body)[:alloc]
        if cdb[2]:
            raise CheckCondition(BAD_CDB_FIELD)
        text = f"{VENDOR:<8.8}{PRODUCT:<16.16}{REVISION:<4.4}".encode()
        data = bytearray(96)
        data[0:8] = bytes([0x05, 0x80, 0x05, 0x02, 91, 0, 0, 0])
        data[8:36] = text
        return bytes(data[:alloc])

    def report_luns(self, cdb: bytes, out: bytes) -> bytes:
        return (struct.pack(">I", 8) + bytes(12))[: be32(cdb, 6)]

    def features(self) -> list[tuple[int, int, bool, bool, bytes]]:
        """(code, version, persistent, current, data) in ascending order."""
        disc = self.ready_disc
        kind = disc.media.kind if disc else None
        profile = disc.media.profile if disc else 0
        writable = bool(disc and not disc.finalized)
        profiles = b"".join(
            struct.pack(">HBB", p, 1 if p == profile else 0, 0) for p in (0x41, 0x40, 0x1B, 0x11, 0x10, 0x0A, 0x09, 0x08)
        )
        bd, dvd = kind == "bd-r", kind in ("dvd-r", "dvd+r")
        bd_classes = struct.pack(">HHHH", 0, 0x0006, 0x0006, 0x0002)  # class 0..3 version bits
        return [
            (0x0000, 0, True, True, profiles),
            (0x0001, 2, True, True, struct.pack(">IBxxx", 8, 0x03)),  # USB, INQ2 + DBE
            (0x0002, 1, True, True, bytes([0x02, 0, 0, 0])),  # operational change events
            (0x0003, 1, True, True, bytes([0x39, 0, 0, 0])),  # tray, load, eject, lock
            (0x0010, 0, False, disc is not None, struct.pack(">IHBx", SECTOR, disc.media.ecc if disc else 16, 1)),
            (0x001D, 0, True, True, b""),
            (0x001E, 2, False, False, bytes([0x02, 0, 0, 0])),
            (0x001F, 1, False, dvd, bytes([0x01, 0, 0x01, 0])),
            (0x0021, 3, False, writable and kind == "dvd-r", bytes([0, 1, 1, 1, 16, 0, 0, 0])),
            (0x002B, 0, False, kind == "dvd+r", bytes([0x01, 0, 0, 0])),
            (0x002D, 2, False, False, bytes([0x46, 0, 0x01, 0])),
            (0x002E, 0, False, False, bytes([0x66, 0, 0x0C, 0x00])),
            (0x002F, 1, False, writable and kind == "dvd-r", bytes([0x44, 0, 0, 0])),  # BUF, test write
            (0x0040, 0, False, bd, bytes(4) + bd_classes * 2 + bytes(8)),
            (0x0041, 0, False, writable and bd, bytes(4) + bytes(8) + bd_classes),
            (0x0100, 0, True, True, b""),
            (0x0105, 1, True, True, bytes([1, 0, 0, 60])),
            (0x0107, 4, True, True, bytes([0x1F, 0, 0, 0])),
            (0x0108, 0, True, True, SERIAL.encode()),
            (0x010C, 0, True, True, FIRMWARE_DATE),
        ]

    def get_configuration(self, cdb: bytes, out: bytes) -> bytes:
        rt, start, alloc = cdb[1] & 3, be16(cdb, 2), be16(cdb, 7)
        if rt == 3:
            raise CheckCondition(BAD_CDB_FIELD)
        body = b""
        for code, version, persistent, current, data in self.features():
            if (code == start) if rt == 2 else (code >= start and (rt == 0 or current)):
                body += struct.pack(">HBB", code, version << 2 | persistent << 1 | current, len(data)) + data
        disc = self.ready_disc
        return (struct.pack(">IHH", 4 + len(body), 0, disc.media.profile if disc else 0) + body)[:alloc]

    def get_event_status(self, cdb: bytes, out: bytes) -> bytes:
        if not cdb[1] & 1:
            raise CheckCondition(BAD_CDB_FIELD)  # asynchronous mode is not supported
        supported, wanted, alloc = 0x56, cdb[4], be16(cdb, 7)
        classes = [c for c in range(1, 7) if wanted & supported & 1 << c]
        if not classes:
            return bytes([0, 2, 0x80, supported])[:alloc]
        cls = 4 if 4 in classes and self.media_event else classes[0]
        if cls == 4:
            present = self.disc is not None and not self.tray_open
            event = bytes([self.media_event, self.tray_open | present << 1, 0, 0])
            if alloc > 4:
                self.media_event = 0
        elif cls == 2:
            event = bytes([0, 1, 0, 0])  # active
        else:
            event = bytes(4)
        return (bytes([0, 6, cls, supported]) + event)[:alloc]

    def mechanism_status(self, cdb: bytes, out: bytes) -> bytes:
        return bytes([0, self.tray_open << 4, 0, 0, 0, 0, 0, 0])[: be16(cdb, 8)]

    def report_key(self, cdb: bytes, out: bytes) -> bytes:
        if cdb[7] == 0 and cdb[10] & 0x3F == 0x08:  # region state: none set
            return bytes([0, 6, 0, 0, 0x25, 0xFF, 1, 0])[: be16(cdb, 8)]
        if cdb[7] == 0 and cdb[10] & 0x3F == 0x3F:
            return b""
        raise CheckCondition(BAD_CDB_FIELD)

    # --- tray -------------------------------------------------------------------------------------------------

    def start_stop(self, cdb: bytes, out: bytes) -> bytes:
        action = cdb[4] & 3
        self.note["action"] = ("stop", "start", "eject", "load")[action]
        if action == 2:
            if self.prevent:
                raise CheckCondition(REMOVAL_PREVENTED)
            if not self.tray_open:
                self.tray_open = True
                self.media_event = 3 if self.disc else 0
                self.on_event({"event": "tray", "tray": "open"})
        elif action == 3 and self.tray_open:
            self.tray_open = False
            if self.disc:
                self.media_event, self.unit_attention = 2, UA_NEW_MEDIUM
            self.on_event({"event": "tray", "tray": "closed"})
        return b""

    def prevent_allow(self, cdb: bytes, out: bytes) -> bytes:
        self.prevent = bool(cdb[4] & 1)
        self.note["prevent"] = self.prevent
        return b""

    # --- mode pages, speed ------------------------------------------------------------------------------------

    def capabilities_page(self) -> bytes:
        disc = self.ready_disc
        speeds = disc.media.speeds_kbs if disc else (11080,)
        page = bytearray(32 + 4 * len(speeds))
        page[0:2] = bytes([0x2A, len(page) - 2])
        page[2], page[3] = 0x1B, 0x17  # reads CD-R/RW, DVD-ROM/-R; writes CD-R/RW, DVD-R, test write
        page[4], page[5] = 0x71, 0x03
        page[6] = 0x29 | self.prevent << 1  # tray, eject, lock
        page[8:10] = page[14:16] = struct.pack(">H", READ_KBS)
        page[12:14] = struct.pack(">H", BUFFER_BYTES // 1024)
        page[18:20] = struct.pack(">H", speeds[0])
        page[20:22] = page[28:30] = struct.pack(">H", self.write_kbs or speeds[0])
        page[22:24] = struct.pack(">H", 1)
        page[30:32] = struct.pack(">H", len(speeds))
        for i, s in enumerate(speeds):
            page[32 + 4 * i : 36 + 4 * i] = struct.pack(">HH", 0, s)
        return bytes(page)

    def mode_sense(self, cdb: bytes, out: bytes) -> bytes:
        ten = cdb[0] == 0x5A
        control, code = cdb[2] >> 6, cdb[2] & 0x3F
        self.note["page"] = f"{code:02X}h"
        if control == 3:
            raise CheckCondition(NO_SAVED_PAGES)
        pages = {k: bytes(v) for k, v in (mode_pages() if control == 2 else self.pages).items()}
        pages[0x2A] = self.capabilities_page()
        if code != 0x3F and code not in pages:
            raise CheckCondition(BAD_CDB_FIELD)
        body = b""
        for k in sorted(pages) if code == 0x3F else [code]:
            page = pages[k]
            if control == 1:  # changeable bits: everything we store
                page = page[:2] + (bytes(len(page) - 2) if k == 0x2A else b"\xff" * (len(page) - 2))
            body += page
        if ten:
            return (struct.pack(">H6x", 6 + len(body)) + body)[: be16(cdb, 7)]
        return (bytes([min(3 + len(body), 255), 0, 0, 0]) + body)[: cdb[4]]

    def mode_select(self, cdb: bytes, out: bytes) -> bytes:
        ten = cdb[0] == 0x55
        if not out:
            return b""
        head = 8 if ten else 4
        if len(out) < head:
            raise CheckCondition((5, 0x1A, 0x00))
        at = head + (be16(out, 6) if ten else out[3])
        while at + 2 <= len(out):
            code, size = out[at] & 0x3F, out[at + 1] + 2
            if at + size > len(out):
                raise CheckCondition((5, 0x1A, 0x00))
            if code in self.pages:
                old = self.pages[code]
                new = bytes([code, len(old) - 2]) + out[at + 2 : at + size]
                self.pages[code] = bytearray(new[: len(old)].ljust(len(old), b"\0"))
            elif code != 0x2A:
                raise CheckCondition(BAD_PARAMETER)
            if code == 0x05:
                self.sim_nwa = None
                self.note["write_parameters"] = self.write_parameters()
            at += size
        return b""

    def write_parameters(self) -> dict[str, Any]:
        p = self.pages[0x05]
        types = {0: "incremental", 1: "track-at-once", 2: "disc-at-once", 3: "raw", 4: "layer-jump"}
        return {
            "write_type": types.get(p[2] & 0x0F, p[2] & 0x0F),
            "test_write": bool(p[2] & 0x10),
            "bufe": bool(p[2] & 0x40),
            "multi_session": p[3] >> 6,
        }

    def set_write_speed(self, kbs: int, by: str) -> None:
        disc = self.ready_disc
        if disc:
            speeds = disc.media.speeds_kbs
            # A real drive uses the fastest speed it has that is not above the request (2% slack: hosts round "1x").
            self.write_kbs = next((s for s in speeds if s <= kbs * 1.02), speeds[-1])
            self.note["write_x"] = round(self.write_kbs / disc.media.x1_kbs, 1)
        self.note.update(requested_write_kbs=kbs, write_kbs=self.write_kbs)
        self.speed_set_by = by

    def set_cd_speed(self, cdb: bytes, out: bytes) -> bytes:
        self.read_kbs = min(be16(cdb, 2), READ_KBS)
        self.set_write_speed(be16(cdb, 4), "SET CD SPEED")
        return b""

    def set_streaming(self, cdb: bytes, out: bytes) -> bytes:
        if cdb[8] != 0:  # type 5 sets DBI cache zones, not a speed
            raise CheckCondition(BAD_CDB_FIELD)
        if len(out) < 28:
            raise CheckCondition((5, 0x1A, 0x00))
        disc = self.need_disc()
        if out[0] & 0x04:  # restore the drive's defaults
            self.write_kbs, self.speed_set_by = disc.media.speeds_kbs[0], None
            self.note["restore_defaults"] = True
            return b""
        size, ms = be32(out, 20), be32(out, 24)
        if not ms:
            raise CheckCondition(BAD_PARAMETER)
        self.set_write_speed(size * 1000 // ms, "SET STREAMING")
        return b""

    def get_performance(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        count, kind = be16(cdb, 8), cdb[10]
        end = max((disc.capacity if disc.blank else disc.readable_end) - 1, 0)
        if kind == 0x03:
            rows = [struct.pack(">B3xIII", 0, end, READ_KBS, s) for s in disc.media.speeds_kbs]
            head = 0
        elif kind == 0x00:
            write = cdb[1] >> 2 & 1
            speed = self.write_kbs if write else self.read_kbs
            rows = [] if cdb[1] & 3 else [struct.pack(">IIII", 0, speed, end, speed)]
            head = write << 1 | (1 if cdb[1] & 3 else 0)
        else:
            raise CheckCondition(BAD_CDB_FIELD)
        return struct.pack(">IB3x", 4 + 16 * len(rows), head) + b"".join(rows[:count])

    def read_buffer_capacity(self, cdb: bytes, out: bytes) -> bytes:
        if cdb[1] & 1:
            return struct.pack(">HBxII", 10, 1, 0, BUFFER_BYTES // SECTOR)[: be16(cdb, 7)]
        return struct.pack(">HxxII", 10, BUFFER_BYTES, BUFFER_BYTES)[: be16(cdb, 7)]

    # --- disc information -------------------------------------------------------------------------------------

    def read_capacity(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        return struct.pack(">II", max(disc.readable_end - 1, 0), SECTOR)

    def read_format_capacities(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.ready_disc
        if disc is None:
            head, rows = (0x7FFFFFFF, 3, SECTOR), []
        else:
            unformatted = disc.blank and not disc.format_requests
            head = (disc.capacity if disc.blank else disc.readable_end, 1 if unformatted else 2, SECTOR)
            rows = []
            if disc.media.kind == "bd-r" and unformatted:
                rows = [(BD_SPARE_DEFAULT_BLOCKS, 0x00, 0x3000), (BD_SPARE_DEFAULT_BLOCKS, 0x32, 0), (12_088_320, 0x32, 0x5400)]
        body = struct.pack(">II", head[0], head[1] << 24 | head[2])
        body += b"".join(struct.pack(">II", blocks, kind << 26 | param) for blocks, kind, param in rows)
        return (bytes([0, 0, 0, len(body)]) + body)[: be16(cdb, 7)]

    def format_unit(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        if disc.media.kind != "bd-r" or not disc.blank or disc.format_requests:
            raise CheckCondition(BAD_MEDIUM_FORMAT)
        if len(out) < 12:
            raise CheckCondition((5, 0x1A, 0x00))
        blocks, kind = be32(out, 4), out[8] >> 2
        if kind not in (0x00, 0x32) or not 0 < blocks <= disc.media.sectors:
            raise CheckCondition(BAD_PARAMETER)
        disc.format(blocks, kind)
        self.note.update(format_type=f"{kind:02X}h", blocks=blocks, spare_sectors=disc.spare_sectors)
        return b""

    def read_disc_information(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        if cdb[1] & 7:
            raise CheckCondition(BAD_CDB_FIELD)
        data = bytearray(34)
        data[0:2] = struct.pack(">H", 32)
        open_session_used = any(t.written for t in disc.tracks if t.session > disc.sessions_closed)
        if disc.finalized:
            data[2] = 3 << 2 | 2
        elif not disc.blank:
            data[2] = (1 if open_session_used else 0) << 2 | 1
        sessions = max(disc.track.session, 1)
        first_in_last = next(i for i, t in enumerate(disc.tracks, 1) if t.session == sessions)
        data[3], data[4], data[5], data[6] = 1, sessions, first_in_last, len(disc.tracks)
        data[7] = 0x20  # unrestricted use
        data[16:24] = b"\xff" * 8 if disc.finalized else bytes(4) + struct.pack(">I", disc.capacity)
        return bytes(data[: be16(cdb, 7)])

    def read_track_information(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        mode, addr = cdb[1] & 3, be32(cdb, 2)
        tracks = disc.tracks
        if mode == 1:
            number = len(tracks) if addr == 0xFF and not disc.finalized else addr
        elif mode == 0:
            number = next((i for i in range(len(tracks), 0, -1) if addr >= tracks[i - 1].start), 0)
            if addr >= disc.capacity:
                raise CheckCondition(BAD_LBA)
        elif mode == 2:
            number = next((i for i, t in enumerate(tracks, 1) if t.session == addr), 0)
        else:
            raise CheckCondition(BAD_CDB_FIELD)
        if not 1 <= number <= len(tracks):
            raise CheckCondition(BAD_CDB_FIELD)
        t = tracks[number - 1]
        kind, ecc = disc.media.kind, disc.media.ecc
        packet = 0x20 if kind == "dvd-r" and self.pages[0x05][2] & 0x0F == 0 else 0
        free = 0 if t.closed else (t.reserved or disc.capacity - t.start) - t.written
        data = bytearray(36)
        data[0:6] = struct.pack(">HBBBB", 34, number, t.session, 0, 4)
        data[6] = (0x80 if t.reserved else 0) | (0 if t.written else 0x40) | packet | 1
        data[7] = (0 if t.closed else 1) | (2 if t.written else 0)
        data[8:28] = struct.pack(
            ">IIIII", t.start, 0 if t.closed else t.nwa, free, ecc, t.written if t.closed else t.reserved or disc.capacity - t.start
        )
        data[28:32] = struct.pack(">I", max(t.nwa - 1, 0) if t.written else 0)
        return bytes(data[: be16(cdb, 7)])

    def read_toc(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        fmt = cdb[2] & 0x0F or cdb[9] >> 6
        if fmt not in (0, 1) or not disc.readable_end:
            raise CheckCondition(BAD_CDB_FIELD)

        def address(lba: int) -> bytes:
            if cdb[1] & 2:
                m, s, f = (lba + 150) // 4500, (lba + 150) // 75 % 60, (lba + 150) % 75
                return bytes([0, min(m, 255), s, f])
            return struct.pack(">I", lba)

        closed = [t for t in disc.tracks if t.closed]
        if fmt == 1:
            last = closed[-1].session
            number, t = next((i, t) for i, t in enumerate(closed, 1) if t.session == last)
            body = bytes([1, last, 0, 0x14, number, 0]) + address(t.start)
        else:
            rows = [(i, t.start) for i, t in enumerate(closed, 1) if i >= cdb[6]] + [(0xAA, disc.readable_end)]
            body = bytes([1, len(closed)]) + b"".join(bytes([0, 0x14, n, 0]) + address(lba) for n, lba in rows)
        return (struct.pack(">H", len(body)) + body)[: be16(cdb, 7)]

    def read_disc_structure(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        media_type, fmt, alloc = cdb[1] & 0x0F, cdb[7], be16(cdb, 8)
        self.note["format"] = f"{fmt:02X}h"
        structures = self.disc_structures(disc)
        if fmt == 0xFF:
            body = b"".join(struct.pack(">BBH", f, 0x40, len(d) + 4) for f, d in sorted(structures.items()))
        elif fmt in structures and (media_type == 1) == (disc.media.kind == "bd-r"):
            body = structures[fmt]
        else:
            raise CheckCondition(BAD_CDB_FIELD)
        return (struct.pack(">Hxx", len(body) + 2) + body)[:alloc]

    @staticmethod
    def disc_structures(disc: Disc) -> dict[int, bytes]:
        maker, kind = (s.encode() for s in disc.media.mid)
        if disc.media.kind == "bd-r":
            info = bytearray(4096)
            info[0:12] = b"DI\x01\x01\x00\x00\x00\x62BDR\x01"
            info[12:17] = bytes([0x01, 0x12, 0x12, 0x01, 0x15])  # one 120 mm layer, 25 GB
            info[24:32] = struct.pack(">II", 0x00020000, 0x00020000 + (disc.media.sectors // 32 << 1) - 2)
            info[100:106], info[106:109] = maker.ljust(6, b"\0"), kind.ljust(3, b"\0")
            out = {0x00: bytes(info)}
            if disc.format_requests:
                blocks = disc.spare_sectors // 32
                out[0x0A] = struct.pack(">4xII", blocks, blocks)
            return out
        plus = disc.media.kind == "dvd+r"
        start = 0x30000
        info = bytearray(2048)
        info[0:4] = bytes([0xA1 if plus else 0x25, 0x0F, 0x02, 0x00])
        last = disc.media.sectors if disc.blank else max(disc.readable_end, disc.track.nwa)
        info[4:12] = struct.pack(">II", start, start + last - 1)
        out = {0x01: bytes(4), 0x04: bytes(2048)}
        if plus:
            info[19:27], info[27:30] = maker.ljust(8, b"\0"), kind.ljust(3, b"\0")
            out[0x11] = bytes(info[:256])
        else:
            lead = bytearray(44)
            for n in range(5):
                lead[8 * n] = n + 1
            lead[17:23], lead[25:31] = maker.ljust(6), kind.ljust(6)
            out[0x0E] = bytes(lead)
        out[0x00] = bytes(info)
        return out

    # --- data -------------------------------------------------------------------------------------------------

    @staticmethod
    def extent(cdb: bytes) -> tuple[int, int]:
        return be32(cdb, 2), be32(cdb, 6) if cdb[0] >= 0xA0 else be16(cdb, 7)

    def read(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        lba, count = self.extent(cdb)
        self.note.update(lba=lba, blocks=count)
        if lba + count > max(disc.readable_end, disc.track.nwa):
            raise CheckCondition(BAD_LBA)
        return disc.read(lba, count)

    def verify(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        lba, count = self.extent(cdb)
        self.note.update(lba=lba, blocks=count)
        if lba + count > max(disc.readable_end, disc.track.nwa):
            raise CheckCondition(BAD_LBA)
        return b""

    def write(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        lba, count = self.extent(cdb)
        self.note.update(lba=lba, blocks=count)
        if cdb[0] == 0xAA and cdb[10] & 0x80:
            self.note["streaming"] = True
        if disc.finalized:
            raise CheckCondition(SESSION_CLOSED)
        if len(out) != count * SECTOR:
            raise CheckCondition(BAD_CDB_FIELD)
        simulate = disc.media.kind == "dvd-r" and bool(self.pages[0x05][2] & 0x10)
        nwa = disc.track.nwa
        if simulate:
            nwa = nwa if self.sim_nwa is None else self.sim_nwa
            self.note["test_write"] = True
        if lba != nwa:
            self.note["expected_lba"] = nwa
            raise CheckCondition(BAD_WRITE_LBA)
        if lba + count > disc.capacity:
            raise CheckCondition(BAD_LBA)
        if not count:
            return b""
        # A real burn after a laser-off test counts as the first write.
        if self.first_write is None or (self.first_write["simulated"] and not simulate):
            self.first_write = {
                "event": "first_write",
                "command": self.ops[cdb[0]][0],
                "lba": lba,
                "blocks": count,
                "streaming": bool(self.note.get("streaming")),
                "write_kbs": self.write_kbs,
                "write_x": round(self.write_kbs / disc.media.x1_kbs, 1),
                "speed_set_by": self.speed_set_by,
                "simulated": simulate,
                "write_parameters": self.write_parameters(),
                "format_requests": len(disc.format_requests),
                "spare_sectors": disc.spare_sectors,
            }
            self.on_event(self.first_write)
        if simulate:
            self.sim_nwa = lba + count
        else:
            disc.write(lba, out)
        return b""

    def synchronize_cache(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        disc.file.flush()
        # Disc-at-once on DVD-R ends here: the drive writes the lead-out itself, with no CLOSE command.
        dao = disc.media.kind == "dvd-r" and self.pages[0x05][2] & 0x0F == 2
        if dao and self.sim_nwa is not None and self.sim_nwa + disc.media.ecc > disc.track.reserved:
            self.end_test_write(disc)
        if dao and disc.track.written and disc.track.written + disc.media.ecc > disc.track.reserved and not disc.finalized:
            disc.close_session(finalize=True)
            self.disc_changed(disc)
        return b""

    def end_test_write(self, disc: Disc) -> None:
        """The laser was off: the disc is blank again, without the reservation."""
        self.sim_nwa = None
        disc.track.reserved = 0

    def reserve_track(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        blocks = be32(cdb, 5)
        self.note["blocks"] = blocks
        if cdb[1] & 0x07 or cdb[2] & 0x01:
            raise CheckCondition(BAD_CDB_FIELD)
        if disc.finalized or disc.track.written:
            raise CheckCondition((5, 0x2C, 0x00))
        if blocks > disc.free:
            raise CheckCondition(BAD_CDB_FIELD)
        disc.track.reserved = blocks + -blocks % disc.media.ecc
        return b""

    def close_track_session(self, cdb: bytes, out: bytes) -> bytes:
        disc = self.need_disc()
        function = cdb[2] & 7
        self.note["function"] = {1: "track", 2: "session", 5: "finalize", 6: "finalize"}.get(function, function)
        if self.sim_nwa is not None:
            self.end_test_write(disc)
        if function == 0:
            return b""
        if function not in (1, 2, 5, 6) or (disc.media.kind == "dvd-r" and function > 2):
            raise CheckCondition(BAD_CDB_FIELD)
        if disc.finalized or disc.blank:
            self.note["no_effect"] = f"the disc is {disc.status}"
            return b""
        if function == 1:
            disc.close_track()
        else:
            # DVD-R: the write parameters say whether another session may follow (00b = no).
            disc.close_session(finalize=function >= 5 or (disc.media.kind == "dvd-r" and self.pages[0x05][3] >> 6 == 0))
        self.disc_changed(disc)
        return b""

    def disc_changed(self, disc: Disc) -> None:
        self.on_event({"event": "disc", "disc_status": disc.status, "sectors": disc.host_sectors})

    def as_dict(self) -> dict[str, Any]:
        return {
            "tray": "open" if self.tray_open else "closed",
            "write_kbs": self.write_kbs,
            "speed_set_by": self.speed_set_by,
            "first_write": self.first_write,
            "simulated": bool(self.first_write and self.first_write["simulated"]),
            "unsupported": self.unsupported,
            "disc": self.disc.as_dict() if self.disc else None,
        }
