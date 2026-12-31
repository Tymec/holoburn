"""The disc in the virtual drive: capacity, tracks and a sparse image file. Numbers match app/mock_drive/profiles.py."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

SECTOR = 2048
BD_SPARE_DEFAULT_BLOCKS = 11_826_176  # a BD-R formatted with the usual 256 + 512 MiB spare areas


@dataclass(frozen=True)
class Media:
    kind: str
    name: str
    profile: int
    sectors: int
    ecc: int  # sectors per ECC block: a closed track is padded to this
    x1_kbs: float  # 1x in kB/s (1000 bytes)
    speeds_kbs: tuple[int, ...]  # write speeds the drive offers, fastest first
    mid: tuple[str, str]


MEDIA = {
    "dvd-r": Media("dvd-r", "DVD-R Sequential", 0x11, 2_298_496, 16, 1385.0, (11080, 8310, 5540, 2770), ("MCC 03", "RG20")),
    "dvd+r": Media("dvd+r", "DVD+R", 0x1B, 2_295_104, 16, 1385.0, (11080, 8310, 5540, 3324), ("MCC", "004")),
    "bd-r": Media("bd-r", "BD-R SRM", 0x41, 12_219_392, 32, 4495.5, (26973, 17982, 8991), ("CMCMAG", "BA5")),
}


@dataclass
class Track:
    start: int
    session: int
    written: int = 0  # sectors, with the padding added on close
    closed: bool = False
    reserved: int = 0

    @property
    def nwa(self) -> int:
        return self.start + self.written


@dataclass
class Disc:
    media: Media
    image: Path
    capacity: int = 0
    tracks: list[Track] = field(default_factory=list)
    sessions_closed: int = 0
    finalized: bool = False
    format_requests: list[dict[str, Any]] = field(default_factory=list)
    spare_sectors: int = 0
    host_sectors: int = 0  # what the host wrote, without padding
    sha256: Any = field(default_factory=hashlib.sha256)  # of the host's sectors, in write order (= LBA order)

    def __post_init__(self) -> None:
        self.capacity = self.media.sectors
        self.tracks = [Track(0, 1)]
        self.file = open(self.image, "w+b")  # noqa: SIM115 (open as long as the disc exists)

    def close_file(self) -> None:
        self.file.close()

    @property
    def track(self) -> Track:
        """The open (last) track."""
        return self.tracks[-1]

    @property
    def blank(self) -> bool:
        return self.host_sectors == 0

    @property
    def status(self) -> str:
        return "blank" if self.blank else "finalized" if self.finalized else "appendable"

    @property
    def readable_end(self) -> int:
        """READ CAPACITY: the end of the last closed track (0 = nothing yet)."""
        return max((t.nwa for t in self.tracks if t.closed), default=0)

    @property
    def free(self) -> int:
        return 0 if self.finalized else self.capacity - self.track.nwa

    def format(self, blocks: int, kind: int) -> None:
        self.capacity = blocks
        self.spare_sectors = self.media.sectors - blocks
        self.format_requests.append({"type": kind, "blocks": blocks, "spare_sectors": self.spare_sectors})

    def write(self, lba: int, data: bytes) -> None:
        self.file.seek(lba * SECTOR)
        self.file.write(data)
        self.sha256.update(data)
        self.track.written += len(data) // SECTOR
        self.host_sectors += len(data) // SECTOR

    def read(self, lba: int, count: int) -> bytes:
        self.file.seek(lba * SECTOR)
        return self.file.read(count * SECTOR).ljust(count * SECTOR, b"\0")

    def close_track(self) -> None:
        t = self.track
        if t.closed or not t.written:
            return
        t.written += -t.written % self.media.ecc
        t.written = max(t.written, t.reserved)
        t.written = min(t.written, self.capacity - t.start)
        t.closed = True
        self.file.truncate(max(t.nwa, self.readable_end) * SECTOR)
        self.file.flush()
        self.tracks.append(Track(t.nwa, t.session))  # the "invisible" track that takes the next write

    def close_session(self, finalize: bool) -> None:
        self.close_track()
        if self.blank:
            return
        if any(t.written and t.session == self.sessions_closed + 1 for t in self.tracks):
            self.sessions_closed += 1
            self.track.session = self.sessions_closed + 1
        if finalize:
            self.finalized = True
            self.tracks.pop()  # no invisible track any more

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.media.kind,
            "status": self.status,
            "raw_capacity_sectors": self.media.sectors,
            "capacity_sectors": self.capacity,
            "format_requests": self.format_requests,
            "spare_sectors": self.spare_sectors,
            "host_sectors": self.host_sectors,
            "host_sha256": self.sha256.hexdigest(),
            "readable_sectors": self.readable_end,
            "sessions_closed": self.sessions_closed,
            "tracks": [{"start": t.start, "sectors": t.written, "closed": t.closed, "session": t.session} for t in self.tracks if t.written],
            "image": self.image.name,
        }
