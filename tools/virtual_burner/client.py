"""A tiny usbredir client that plays the guest: enumerate the burner and send it SCSI commands."""

from __future__ import annotations

import socket
import struct
from typing import Any

from .bot import EP_IN, EP_OUT
from .usbredir import BULK, CANCEL_DATA, CONTROL, DEVICE_CONNECT, EP_INFO, INTERFACE_INFO, Link


class ScsiError(Exception):
    def __init__(self, cdb: bytes, sense: tuple[int, int, int]):
        super().__init__(f"command {cdb[0]:02X}h failed with sense %X/%02X/%02X" % sense)
        self.sense = sense


class Client:
    def __init__(self, host: str, port: int, timeout: float = 20):
        self.link = Link(socket.create_connection((host, port), timeout=timeout), "virtual burner test client")
        self.next_id = 0
        self.info: dict[int, bytes] = {}
        self.link.handshake()
        while DEVICE_CONNECT not in self.info:
            kind, _, body = self.link.receive()
            self.info[kind] = body
        if list(self.info) != [EP_INFO, INTERFACE_INFO, DEVICE_CONNECT]:
            raise AssertionError(f"wrong packet order: {list(self.info)}")

    def close(self) -> None:
        self.link.reader.close()
        self.link.sock.close()

    def send(self, kind: int, body: bytes) -> int:
        self.next_id += 1
        self.link.send(kind, self.next_id, body)
        return self.next_id

    def expect(self, kind: int, ident: int) -> bytes:
        got, got_id, body = self.link.receive()
        if (got, got_id) != (kind, ident):
            raise AssertionError(f"expected packet {kind} id {ident}, got {got} id {got_id}")
        return body

    def control(self, request_type: int, request: int, value: int, index: int, length: int) -> tuple[int, bytes]:
        ident = self.send(CONTROL, struct.pack("<BBBBHHH", request_type & 0x80, request, request_type, 0, value, index, length))
        body = self.expect(CONTROL, ident)
        return body[3], body[10:]

    def bulk_out(self, data: bytes) -> int:
        ident = self.send(BULK, self.link.pack_bulk(EP_OUT, 0, len(data)) + data)
        return self.link.unpack_bulk(self.expect(BULK, ident))[1]

    def bulk_in(self, size: int) -> tuple[int, bytes]:
        ident = self.send(BULK, self.link.pack_bulk(EP_IN, 0, size))
        _, status, _, _, data = self.link.unpack_bulk(self.expect(BULK, ident))
        return status, data

    def cancelled_read(self) -> int:
        """Start an IN transfer the device cannot answer yet, cancel it, return its status."""
        ident = self.send(BULK, self.link.pack_bulk(EP_IN, 0, 512))
        self.link.send(CANCEL_DATA, ident)
        return self.link.unpack_bulk(self.expect(BULK, ident))[1]

    def raw_command(self, cdb: bytes, out: bytes = b"", want: int = 0) -> tuple[int, bytes, int]:
        """One Bulk-Only command, with the halt recovery a real host does. Returns (CSW status, data, residue)."""
        self.next_id += 1
        tag = struct.pack("<I", self.next_id)
        length = want or len(out)
        cbw = b"USBC" + tag + struct.pack("<IBBB", length, 0x80 if want else 0, 0, len(cdb)) + cdb.ljust(16, b"\0")
        assert self.bulk_out(cbw) == 0, "the device refused the command block"
        data = b""
        for at in range(0, len(out), 1 << 16):
            assert self.bulk_out(out[at : at + (1 << 16)]) == 0, "the device refused data"
        while len(data) < want:
            size = min(want - len(data), 1 << 16)
            status, chunk = self.bulk_in(size)
            data += chunk
            if status:
                assert self.control(0x02, 1, 0, EP_IN, 0)[0] == 0
            if status or len(chunk) < size:
                break
        status, csw = self.bulk_in(13)
        assert status == 0 and len(csw) == 13 and csw[:8] == b"USBS" + tag, f"bad status wrapper: {status} {csw!r}"
        residue, code = struct.unpack("<IB", csw[8:])
        return code, data, residue

    def command(self, cdb: bytes, out: bytes = b"", want: int = 0) -> bytes:
        code, data, _ = self.raw_command(cdb, out, want)
        if code:
            sense = self.raw_command(bytes([3, 0, 0, 0, 18, 0]), want=18)[1]
            raise ScsiError(cdb, (sense[2] & 15, sense[12], sense[13]))
        return data

    def wait_ready(self, tries: int = 5) -> None:
        for attempt in range(tries):
            try:
                self.command(bytes(6))
                return
            except ScsiError as e:
                if e.sense[0] != 6 or attempt == tries - 1:
                    raise

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
