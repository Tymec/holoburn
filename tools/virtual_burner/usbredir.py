"""The usbredir wire format (protocol 0.7) and the server side of it, for one device.

Written from docs/usb-redirection-protocol.md of the usbredir project. All numbers are little endian.
"""

from __future__ import annotations

import socket
import struct
from typing import Any, BinaryIO, Callable, Optional

from .bot import CLASS, DEVICE_BCD, EP_IN, EP_OUT, MAX_PACKET, PRODUCT_ID, PROTOCOL, SUBCLASS, VENDOR_ID, UsbBurner

HELLO, DEVICE_CONNECT, DEVICE_DISCONNECT, RESET, INTERFACE_INFO, EP_INFO = range(6)
SET_CONFIGURATION, GET_CONFIGURATION, CONFIGURATION_STATUS = 6, 7, 8
SET_ALT_SETTING, GET_ALT_SETTING, ALT_SETTING_STATUS = 9, 10, 11
START_ISO, STOP_ISO, ISO_STATUS = 12, 13, 14
START_INTERRUPT, STOP_INTERRUPT, INTERRUPT_STATUS = 15, 16, 17
ALLOC_STREAMS, FREE_STREAMS, STREAMS_STATUS = 18, 19, 20
CANCEL_DATA, FILTER_REJECT, FILTER_FILTER, DISCONNECT_ACK = 21, 22, 23, 24
CONTROL, BULK = 100, 101

CAP_CONNECT_VERSION, CAP_FILTER, CAP_DISCONNECT_ACK, CAP_EP_MAX_PACKET, CAP_64BIT_IDS, CAP_32BIT_BULK = 1, 2, 3, 4, 5, 6
OUR_CAPS = sum(1 << c for c in (CAP_CONNECT_VERSION, CAP_FILTER, CAP_DISCONNECT_ACK, CAP_EP_MAX_PACKET, CAP_64BIT_IDS, CAP_32BIT_BULK))
OK, CANCELLED, INVALID = 0, 1, 2
SPEED_HIGH = 2
MAX_LENGTH = 64 * 1024 * 1024


class ProtocolError(Exception):
    pass


class Link:
    """Packets over one connection, for either side."""

    def __init__(self, sock: socket.socket, version: str):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock = sock
        self.reader: BinaryIO = sock.makefile("rb", buffering=1 << 20)
        self.caps = 0  # what both sides have, known after the hello
        self.wide_ids = False
        self.send(HELLO, 0, struct.pack("<64sI", version.encode()[:63], OUR_CAPS))

    def send(self, kind: int, ident: int, body: bytes = b"") -> None:
        self.sock.sendall(struct.pack("<IIQ" if self.wide_ids else "<III", kind, len(body), ident) + body)

    def exactly(self, count: int) -> bytes:
        data = self.reader.read(count)
        if len(data) != count:
            raise EOFError
        return data

    def receive(self) -> tuple[int, int, bytes]:
        head = "<IIQ" if self.wide_ids else "<III"
        kind, length, ident = struct.unpack(head, self.exactly(struct.calcsize(head)))
        if length > MAX_LENGTH:
            raise ProtocolError(f"packet of {length} bytes")
        return kind, ident, self.exactly(length)

    def handshake(self) -> str:
        """Read the other side's hello (always with 32-bit ids) and settle the capabilities."""
        kind, _, body = self.receive()
        if kind != HELLO or len(body) < 64:
            raise ProtocolError("the first packet is not a hello")
        self.caps = OUR_CAPS & (struct.unpack_from("<I", body, 64)[0] if len(body) >= 68 else 0)
        self.wide_ids = self.has(CAP_64BIT_IDS)
        return body[:64].split(b"\0")[0].decode("ascii", "replace")

    def has(self, cap: int) -> bool:
        return bool(self.caps >> cap & 1)

    # The one packet whose layout depends on a capability in both directions.
    def pack_bulk(self, endpoint: int, status: int, length: int, stream: int = 0) -> bytes:
        body = struct.pack("<BBHI", endpoint, status, length & 0xFFFF, stream)
        return body + struct.pack("<H", length >> 16) if self.has(CAP_32BIT_BULK) else body

    def unpack_bulk(self, body: bytes) -> tuple[int, int, int, int, bytes]:
        endpoint, status, length, stream = struct.unpack_from("<BBHI", body)
        at = 8
        if self.has(CAP_32BIT_BULK):
            length |= struct.unpack_from("<H", body, 8)[0] << 16
            at = 10
        return endpoint, status, length, stream, body[at:]


def slot(endpoint: int) -> int:
    """Index in the 32-entry endpoint arrays: 0-15 out, then 16-31 in."""
    return (endpoint & 0x80) >> 3 | endpoint & 0x0F


class Session:
    """One connected QEMU (or test client)."""

    def __init__(self, sock: socket.socket, usb: UsbBurner, log: Callable[[dict[str, Any]], None]):
        self.usb, self.log = usb, log
        self.link = Link(sock, "holoburn virtual burner")
        self.waiting: list[tuple[int, int, int]] = []  # bulk IN transfers without data yet: id, size, stream

    def run(self) -> None:
        peer = self.link.handshake()
        self.log({"event": "connected", "peer": peer})
        self.usb.halted.clear()
        self.usb.idle()
        self.describe()
        body = struct.pack("<BBBBHH", SPEED_HIGH, 0, 0, 0, VENDOR_ID, PRODUCT_ID)
        if self.link.has(CAP_CONNECT_VERSION):
            body += struct.pack("<H", DEVICE_BCD)
        self.link.send(DEVICE_CONNECT, 0, body)
        while True:
            try:
                kind, ident, body = self.link.receive()
            except EOFError:
                return
            try:
                self.handle(kind, ident, body)
            except struct.error as e:
                raise ProtocolError(f"packet type {kind} is too short") from e

    def describe(self) -> None:
        types, max_packet = bytearray(b"\xff" * 32), [0] * 32
        for endpoint, kind, size in ((0x00, 0, 64), (0x80, 0, 64), (EP_IN, 2, MAX_PACKET), (EP_OUT, 2, MAX_PACKET)):
            types[slot(endpoint)], max_packet[slot(endpoint)] = kind, size
        body = bytes(types) + bytes(64)
        if self.link.has(CAP_EP_MAX_PACKET):
            body += struct.pack("<32H", *max_packet)
        self.link.send(EP_INFO, 0, body)
        self.link.send(INTERFACE_INFO, 0, struct.pack("<I32s32s32s32s", 1, b"\0", bytes([CLASS]), bytes([SUBCLASS]), bytes([PROTOCOL])))

    def handle(self, kind: int, ident: int, body: bytes) -> None:
        link, usb = self.link, self.usb
        if kind == CONTROL:
            endpoint, request, request_type, _, value, index, length = struct.unpack_from("<BBBBHHH", body)
            status, data = usb.control(request_type, request, value, index, length)
            done = len(data) if request_type & 0x80 else (0 if status else length)
            link.send(CONTROL, ident, struct.pack("<BBBBHHH", endpoint, request, request_type, status, value, index, done) + data)
            self.flush()
        elif kind == BULK:
            endpoint, _, length, stream, data = link.unpack_bulk(body)
            if endpoint == EP_OUT and len(data) == length:
                status = usb.bulk_out(data)
                link.send(BULK, ident, link.pack_bulk(endpoint, status, 0 if status else length, stream))
            elif endpoint == EP_IN:
                self.waiting.append((ident, length, stream))
            else:
                link.send(BULK, ident, link.pack_bulk(endpoint, INVALID, 0, stream))
            self.flush()
        elif kind == CANCEL_DATA:
            for item in [w for w in self.waiting if w[0] == ident]:
                self.waiting.remove(item)
                link.send(BULK, ident, link.pack_bulk(EP_IN, CANCELLED, 0, item[2]))
        elif kind == RESET:
            self.log({"event": "usb_reset"})
            self.drop_waiting()
            usb.bus_reset()
        elif kind == SET_CONFIGURATION:
            self.drop_waiting()
            usb.control(0x00, 9, body[0], 0, 0)
            self.describe()
            link.send(CONFIGURATION_STATUS, ident, bytes([OK, usb.configuration]))
        elif kind == GET_CONFIGURATION:
            link.send(CONFIGURATION_STATUS, ident, bytes([OK, usb.configuration]))
        elif kind == SET_ALT_SETTING:
            self.drop_waiting()
            self.describe()
            link.send(ALT_SETTING_STATUS, ident, bytes([OK if body[:2] == b"\0\0" else INVALID, body[0], 0]))
        elif kind == GET_ALT_SETTING:
            link.send(ALT_SETTING_STATUS, ident, bytes([OK, body[0], 0]))
        elif kind in (START_ISO, STOP_ISO, START_INTERRUPT, STOP_INTERRUPT):
            link.send(ISO_STATUS if kind <= STOP_ISO else INTERRUPT_STATUS, ident, bytes([INVALID, body[0]]))
        elif kind in (ALLOC_STREAMS, FREE_STREAMS):
            link.send(STREAMS_STATUS, ident, struct.pack("<IIB", struct.unpack_from("<I", body)[0], 0, INVALID))
        elif kind == FILTER_REJECT:
            self.log({"event": "rejected", "why": "the usb-redir filter of the VM refuses this device"})
        elif kind not in (FILTER_FILTER, DISCONNECT_ACK):
            self.log({"event": "usb_error", "why": f"unknown usbredir packet type {kind}"})

    def flush(self) -> None:
        """Answer the waiting IN transfers, oldest first, as far as there is something to say."""
        while self.waiting:
            ident, size, stream = self.waiting[0]
            reply: Optional[tuple[int, bytes]] = self.usb.bulk_in(size)
            if reply is None:
                return
            del self.waiting[0]
            self.link.send(BULK, ident, self.link.pack_bulk(EP_IN, reply[0], len(reply[1]), stream) + reply[1])

    def drop_waiting(self) -> None:
        for ident, _, stream in self.waiting:
            self.link.send(BULK, ident, self.link.pack_bulk(EP_IN, CANCELLED, 0, stream))
        self.waiting.clear()
