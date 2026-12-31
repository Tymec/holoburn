"""The USB device: descriptors, control requests and the Mass Storage Bulk-Only Transport around the drive.

Works on whole bulk transfers, as usbredir carries them. The virtual cable is high speed (USB 2.0, 512 byte packets).
"""

from __future__ import annotations

import struct
from typing import Any, Callable, Optional

from .mmc import PRODUCT, SERIAL, VENDOR, Drive

VENDOR_ID, PRODUCT_ID, DEVICE_BCD = 0x1209, 0x0001, 0x0100  # pid.codes: the ID for private tests
CLASS, SUBCLASS, PROTOCOL = 0x08, 0x06, 0x50  # mass storage, SCSI transparent, bulk-only
EP_IN, EP_OUT, MAX_PACKET = 0x81, 0x02, 512

OK, STALL = 0, 4  # usbredir status codes
CBW, CSW = b"USBC", b"USBS"

DEVICE = struct.pack("<BBHBBBBHHHBBBB", 18, 1, 0x0200, 0, 0, 0, 64, VENDOR_ID, PRODUCT_ID, DEVICE_BCD, 1, 2, 3, 1)
QUALIFIER = struct.pack("<BBHBBBBBB", 10, 6, 0x0200, 0, 0, 0, 64, 1, 0)


def configuration(max_packet: int = MAX_PACKET, kind: int = 2) -> bytes:
    body = struct.pack("<BBBBBBBBB", 9, 4, 0, 0, 2, CLASS, SUBCLASS, PROTOCOL, 0)
    for ep in (EP_IN, EP_OUT):
        body += struct.pack("<BBBBHB", 7, 5, ep, 2, max_packet, 0)
    return struct.pack("<BBHBBBBB", 9, kind, 9 + len(body), 1, 1, 0, 0xC0, 0) + body


STRINGS = {1: VENDOR, 2: PRODUCT, 3: SERIAL}


class UsbBurner:
    def __init__(self, drive: Drive, log: Callable[[dict[str, Any]], None]):
        self.drive, self.log = drive, log
        self.configuration = 1
        self.halted: set[int] = set()
        self.idle()

    def idle(self) -> None:
        self.cbw: Optional[tuple[bytes, int, bool, bytes]] = None  # tag, length, to host, CDB
        self.out = bytearray()
        self.data = b""  # still to send to the host
        self.short = False  # the data phase has to end early
        self.csw: Optional[bytes] = None
        self.broken = False  # after a bad CBW only a reset recovers

    def bus_reset(self) -> None:
        self.halted.clear()
        self.idle()
        self.drive.reset()

    # --- control endpoint -------------------------------------------------------------------------------------

    def control(self, request_type: int, request: int, value: int, index: int, length: int) -> tuple[int, bytes]:
        reply = self._control(request_type, request, value, index)
        return (STALL, b"") if reply is None else (OK, reply[:length])

    def _control(self, request_type: int, request: int, value: int, index: int) -> Optional[bytes]:
        key = (request_type, request)
        if key == (0x80, 6):
            return self.descriptor(value >> 8, value & 0xFF)
        if key == (0x80, 8):
            return bytes([self.configuration])
        if key == (0x00, 9):
            self.configuration = value & 0xFF
            self.halted.clear()
            self.idle()
            return b""
        if key == (0x81, 10):
            return b"\0"
        if key == (0x01, 11):
            return b"" if value == 0 else None
        if key == (0x80, 0):
            return b"\x01\x00"  # self powered
        if key == (0x81, 0):
            return b"\0\0"
        if key == (0x82, 0):
            return bytes([index & 0xFF in self.halted, 0])
        if key == (0x02, 1) and value == 0:
            if not self.broken:
                self.halted.discard(index & 0xFF)
            return b""
        if key == (0x02, 3) and value == 0:
            self.halted.add(index & 0xFF)
            return b""
        if key in ((0x00, 1), (0x00, 3)):
            return b""
        if key == (0xA1, 0xFE):  # Get Max LUN
            return b"\0"
        if key == (0x21, 0xFF):  # Bulk-Only Mass Storage Reset: the host clears the halts itself
            self.idle()
            return b""
        return None

    @staticmethod
    def descriptor(kind: int, index: int) -> Optional[bytes]:
        if kind == 1:
            return DEVICE
        if kind == 2 and index == 0:
            return configuration()
        if kind == 3 and index == 0:
            return bytes([4, 3, 0x09, 0x04])
        if kind == 3 and index in STRINGS:
            text = STRINGS[index].encode("utf-16-le")
            return bytes([len(text) + 2, 3]) + text
        if kind == 6:
            return QUALIFIER
        if kind == 7:
            return configuration(64, 7)
        return None

    # --- bulk endpoints ---------------------------------------------------------------------------------------

    def bulk_out(self, data: bytes) -> int:
        if EP_OUT in self.halted:
            return STALL
        if self.cbw is None:
            return self.start(data)
        tag, length, to_host, cdb = self.cbw
        if to_host or self.csw:
            return self.fail("data sent while the drive did not expect any")
        self.out += data
        if len(self.out) >= length:
            self.run(bytes(self.out[:length]))
        return OK

    def start(self, data: bytes) -> int:
        if len(data) != 31 or data[:4] != CBW or data[13] & 0x0F or not 1 <= data[14] & 0x1F <= 16:
            return self.fail(f"bad command block wrapper: {data[:31].hex(' ')}")
        length = struct.unpack_from("<I", data, 8)[0]
        size = data[14] & 0x1F
        self.cbw = (data[4:8], length, bool(data[12] & 0x80), data[15 : 15 + size].ljust(16, b"\0"))
        if length == 0 or self.cbw[2]:
            self.run(b"")
        return OK

    def fail(self, why: str) -> int:
        self.log({"event": "usb_error", "why": why})
        self.idle()
        self.broken = True
        self.halted |= {EP_IN, EP_OUT}
        return STALL

    def run(self, data_out: bytes) -> None:
        assert self.cbw
        tag, length, to_host, cdb = self.cbw
        status, data_in, entry = self.drive.execute(cdb, data_out)
        code = 1 if status else 0
        if data_in and (not to_host or not length):
            code, data_in = 2, b""  # phase error: the drive has data the host did not ask for
            entry["phase_error"] = True
        data_in = data_in[:length]
        if data_in:
            entry["in"] = len(data_in)
        if data_out:
            entry["out"] = len(data_out)
        # What the host asked to move minus what the drive used. A refused write used nothing.
        residue = length - len(data_in) if to_host else length if status else 0
        self.data, self.out = data_in, bytearray()
        self.short = to_host and len(data_in) < length
        self.csw = CSW + tag + struct.pack("<IB", residue, code)
        self.log(entry)

    def bulk_in(self, size: int) -> Optional[tuple[int, bytes]]:
        """The reply to one IN transfer, or None while there is nothing to send (the transfer stays pending)."""
        if EP_IN in self.halted:
            return STALL, b""
        if self.csw is None:
            return None
        if self.data:
            chunk, self.data = self.data[:size], self.data[size:]
            if len(chunk) < size:
                self.short = False  # a short packet already told the host that the data ended
            return OK, chunk
        if self.short:
            self.short = False
            self.halted.add(EP_IN)
            return STALL, b""
        csw = self.csw
        self.idle()
        return OK, csw[:size]
