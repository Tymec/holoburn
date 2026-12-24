"""A UDF 2.50 file system for Blu-ray movie discs (BDMV): nested folders, a metadata partition and its mirror. Why and
the sector map: docs/specs/native-playback.md, part A.

It only makes the file system. The caller writes the returned pieces and the file data into a picture image; every
sector that is in neither stays as it is. Everything is claimed in whole clusters of 32 sectors (64 KiB), because a
Blu-ray shuffles bytes inside a cluster: a piece is always whole clusters, zeros included.

Sectors the picture loses (N is the last sector, T = N + 1 a multiple of 32, as on every Blu-ray):
  0-31           empty system area, volume recognition at 16-18
  32-63          main volume descriptors
  64-95          integrity descriptor
  256-287        anchor at 256
  288-319        partition start: file entry of the metadata file
  320 on         metadata file: folders and one sector per file, in steps of 32 sectors
  after it       the list of unique IDs, 32 sectors for up to 4093 files and folders
  ...            the files, each from the start of a cluster to the end of its last cluster
  before N-287   file entry of the metadata mirror (32 sectors) and the mirror (as long as the metadata file)
  N-287 to N-256 anchor at N-256
  N-255 to N-224 reserve volume descriptors
  N-31 to N      anchor at N (left out on a DVD, where these sectors stay as they are: see build_udf250)
Sectors 96-255 and N-223 to N-32 stay picture, but lie outside the partition and cannot hold files. If T is not a
multiple of 32 the same clusters are used, rounded so that nothing leaves its cluster.

Sources, cited as "UDF" and "ECMA": OSTA UDF 2.50, its Blu-ray rules in UDF 2.60 section 6.16, and ECMA-167 3rd
edition (part/clause). The choices they leave open follow the layout of tsMuxeR's images.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Optional, Sequence, Union

try:
    from dvd_video import _APP, _CHARSPEC, _chars, _dstring, _extent, _regid, _sector, _tag as _any_tag, _timestamp
except ImportError:  # run as a package
    from app.dvd_video import _APP, _CHARSPEC, _chars, _dstring, _extent, _regid, _sector, _tag as _any_tag, _timestamp


class Udf250Error(ValueError):
    """The files cannot be put in a UDF 2.50 file system on this disc."""


SECTOR = 2048
CLUSTER = 32
VDS_START = 32
LVID_START = 64
ANCHOR = 256
PARTITION = 288  # on a cluster (UDF 2.2.14.3)
META_START = PARTITION + CLUSTER
MAX_EXTENT = 0x3FFF0000  # one allocation descriptor: under 1 GiB (UDF 2, "Extent Length") and whole clusters
REVISION = 0x0250
NO_BLOCK = 0xFFFFFFFF
PHYSICAL, METADATA = 0, 1  # the partition maps in the logical volume descriptor

# ICB file types (ECMA 4/14.6.6, UDF 2.3.5.2 and 3.3.5.1)
FOLDER, FILE, STREAM_FOLDER, META_FILE, META_MIRROR = 4, 5, 13, 250, 251
SHORT_ADS, LONG_ADS, ARCHIVE, STREAM = 0, 1, 0x20, 0x2000  # ICB flags (ECMA 4/14.6.8)
IS_FOLDER, IS_PARENT, IS_METADATA = 0x02, 0x08, 0x10  # file characteristics (ECMA 4/14.4.3)
READ, READ_AND_LIST = 0x1084, 0x14A5  # permissions for everybody (UDF 3.3.3.3)
MAPPING_NAME = "*UDF Unique ID Mapping Data"
FIRST_ID = 16  # 0 is the root folder, 1 to 15 are reserved (UDF 3.2.1.1)

_UDF_SUFFIX = struct.pack("<H", REVISION)
_DOMAIN = _regid("*OSTA UDF Compliant", struct.pack("<HB", REVISION, 3))  # write-protected (UDF 2.1.5.3)

Path = tuple[str, ...]


@dataclass(frozen=True)
class UdfFile:
    path: Union[str, Sequence[str]]  # ("BDMV", "STREAM", "00000.m2ts") or "BDMV/STREAM/00000.m2ts"
    size: int  # bytes
    start: Optional[int] = None  # first sector on the disc; None: the writer finds a place


@dataclass(frozen=True)
class UdfLayout:
    pieces: dict[int, bytes]  # the file system: start sector -> whole clusters
    files: dict[Path, tuple[int, int]]  # path -> (start sector, bytes); an empty file has no place: (0, 0)
    claimed: list[tuple[int, int]]  # (start sector, sectors) of everything the picture loses, files included
    data_start: int  # files can lie in data_start <= sector < data_end
    data_end: int


def _up(value: int, step: int) -> int:
    return -(-value // step) * step


def _tag(ident: int, location: int, body: bytes) -> bytes:
    return _any_tag(ident, location, body, version=3)  # 3 goes with NSR03 (ECMA 3/7.2.2)


# ───────────────────────── names and folders ─────────────────────────


def _cs0(text: str, what: str, limit: int) -> bytes:
    """OSTA CS0 (UDF 2.1.1): 8 bits a character if all fit, else 16."""
    try:
        raw = _chars(text)
    except UnicodeEncodeError:
        raise Udf250Error(f"{what} {text!r} has a broken character.") from None
    if any(c in "\ufffe\uffff\ufeff" or ord(c) < 32 for c in text):
        raise Udf250Error(f"{what} {text!r} has a character that is not allowed.")
    if len(raw) > limit:
        most = limit - 1 if raw[0] == 8 else (limit - 1) // 2
        raise Udf250Error(f"{what} '{text}' is too long: at most {most} characters with these letters.")
    return raw


def _parts(path: Union[str, Sequence[str]]) -> Path:
    parts = tuple(path.split("/") if isinstance(path, str) else path)
    for name in parts:
        if name in ("", ".", "..") or "/" in name:
            raise Udf250Error(f"'{'/'.join(parts)}' is not a valid path.")
        _cs0(name, "The name", 255)  # its length is stored in one byte (ECMA 4/14.4.4)
    if not parts:
        raise Udf250Error("A file has no name.")
    return parts


def _tree(files: Sequence[UdfFile], folders: Iterable[Union[str, Sequence[str]]]) -> tuple[dict[Path, list[str]], list[Path]]:
    """Every folder, the root () first and parents before children, with its sorted names; and the files' paths."""
    paths = [_parts(f.path) for f in files]
    seen: set[Path] = set()
    for path in paths:
        if path in seen:
            raise Udf250Error(f"'{'/'.join(path)}' is there twice.")
        seen.add(path)
    names: dict[Path, set[str]] = {(): set()}
    for path, is_folder in [(p, False) for p in paths] + [(_parts(p), True) for p in folders]:
        for i in range(len(path)):
            names.setdefault(path[:i], set()).add(path[i])
        if is_folder:
            names.setdefault(path, set())
    for path in paths:
        if path in names:
            raise Udf250Error(f"'{'/'.join(path)}' is both a file and a folder.")
    return {path: sorted(names[path]) for path in sorted(names)}, paths


def _fid_sizes(names: list[str]) -> list[tuple[int, int]]:
    """(bytes, implementation use bytes) of a folder's entries, the one for the parent first. On write-once discs an
    entry grows by 32 bytes if the next one's tag would cross a sector (UDF 2.3.4.4)."""
    out, at = [], 0
    for i, name in enumerate(["", *names]):
        raw = len(_chars(name)) if name else 0
        use, size = 0, _up(38 + raw, 4)
        if i < len(names) and -(at + size) % SECTOR in range(1, 16):
            use, size = 32, size + 32
        out.append((size, use))
        at += size
    return out


def _folder(names: list[str], block: int, entries: list[tuple[int, int, int]]) -> bytes:
    """A folder's data (ECMA 4/14.4): per entry (characteristics, block of its file entry, unique ID), parent first."""
    out = bytearray()
    for name, (size, use), (kind, icb, uid) in zip(["", *names], _fid_sizes(names), entries):
        raw = _chars(name) if name else b""
        body = struct.pack("<HBB", 1, kind, len(raw)) + _long_ad(SECTOR, icb, METADATA, uid) + struct.pack("<H", use) + _APP[:use] + raw
        out += _tag(257, block + len(out) // SECTOR, body.ljust(size - 16, b"\x00"))
    return bytes(out)


# ───────────────────────── descriptors ─────────────────────────


def _long_ad(length: int, block: int, partition: int, uid: int = 0) -> bytes:
    return struct.pack("<IIHHI", length, block, partition, 0, uid)  # ECMA 4/14.14.2, UDF 2.3.4.3


def _ads(size: int, block: int, long: bool) -> bytes:
    """Allocation descriptors for one contiguous run. Long ones point from the metadata into the physical partition."""
    out = b""
    while size > 0:
        n = min(size, MAX_EXTENT)
        out += _long_ad(n, block, PHYSICAL) if long else struct.pack("<II", n, block)
        size -= n
        block += n // SECTOR
    if len(out) > SECTOR - 216:
        raise Udf250Error("A file is too large for UDF here.")
    return out


def _entry(block: int, kind: int, size: int, data_block: int, stamp: bytes, uid: int = 0, links: int = 0, mode: int = 0, flags: int = 0) -> bytes:
    """An extended file entry (ECMA 4/14.17)."""
    is_file = kind == FILE
    ads = _ads(size, data_block, is_file)
    icb = struct.pack("<IHHHBB6xH", 0, 4, 0, 1, 0, kind, (LONG_ADS if is_file else SHORT_ADS) | ARCHIVE | flags)
    body = (
        icb + struct.pack("<IIIHBBIQQQ", 0xFFFFFFFF, 0xFFFFFFFF, mode, links, 0, 0, 0, size, size, -(-size // SECTOR))
        + stamp * 4 + struct.pack("<II", 1, 0) + bytes(32) + _APP + struct.pack("<QII", uid, 0, len(ads)) + ads
    )
    return _sector(_tag(266, block, body))


def _volume_descriptors(first: int, label: str, dt: datetime, part_len: int, mirror_entry: int) -> bytes:
    """A volume descriptor sequence of 16 sectors (ECMA 3/8.4.2), starting at sector `first`."""
    stamp = _timestamp(dt)
    short = label
    while len(_chars(short)) > 31:
        short = short[:-1]
    set_id = f"{int(dt.timestamp()) & 0xFFFFFFFF:08X}00000000 {label}"  # starts with 16 unique characters (UDF 2.2.2.5)
    while len(_chars(set_id)) > 127:
        set_id = set_id[:-1]
    primary = (struct.pack("<II", 0, 0) + _dstring(short, 32) + struct.pack("<HHHHII", 1, 1, 2, 3, 1, 1) + _dstring(set_id, 128)
               + _CHARSPEC + _CHARSPEC + bytes(16) + _APP + stamp + _APP + bytes(64) + struct.pack("<IH", 0, 0) + bytes(22))
    info = (struct.pack("<I", 1) + _regid("*UDF LV Info", _UDF_SUFFIX) + _CHARSPEC + _dstring(label, 128) + bytes(108) + _APP + bytes(128))
    # Access type 1, read-only, and no space bitmap (UDF 2.60, 6.16.1 and 6.16.3)
    partition = (struct.pack("<IHH", 2, 1, 0) + _regid("+NSR03") + bytes(128) + struct.pack("<III", 1, PARTITION, part_len)
                 + _APP + bytes(128) + bytes(156))
    # Metadata partition map (UDF 2.2.10): no bitmap file, flag 1 because the mirror is a second copy
    maps = struct.pack("<BBHH", 1, 6, 1, 0) + struct.pack("<BBH", 2, 64, 0) + _regid("*UDF Metadata Partition", _UDF_SUFFIX) + struct.pack(
        "<HHIIIIHB5x", 1, 0, 0, mirror_entry, NO_BLOCK, CLUSTER, CLUSTER, 1)
    logical = (struct.pack("<I", 3) + _CHARSPEC + _dstring(label, 128) + struct.pack("<I", SECTOR) + _DOMAIN
               + _long_ad(2 * SECTOR, 0, METADATA) + struct.pack("<II", len(maps), 2) + _APP + bytes(128)
               + _extent(CLUSTER * SECTOR, LVID_START) + maps)
    unallocated = struct.pack("<II", 4, 0)
    return b"".join(_sector(_tag(ident, first + i, body)) for i, (ident, body) in enumerate(
        ((1, primary), (4, info), (5, partition), (6, logical), (7, unallocated), (8, bytes(496)))))


# ───────────────────────── layout ─────────────────────────


@dataclass(frozen=True)
class _Geometry:
    meta: int  # sectors of the metadata file, and of its mirror
    ids: int  # sectors of the unique ID list
    data_start: int
    data_end: int
    mirror: int  # first sector of the mirror; its file entry is the sector before
    partition_end: int  # also the start of the cluster with the anchor at N-256


def _geometry(folders: dict[Path, list[str]], file_count: int, total_sectors: int) -> _Geometry:
    if not 0 < total_sectors < 2**32:
        raise Udf250Error("The disc size is not valid.")
    # File set, terminator, folders, system stream folder and its stream, files
    blocks = 2 + sum(1 + _folder_sectors(names) for names in folders.values()) + 1 + _folder_sectors([MAPPING_NAME]) + 1 + file_count
    meta = _up(blocks, CLUSTER)
    ids = _up(-(-(48 + 16 * (len(folders) - 1 + file_count)) // SECTOR), CLUSTER)
    end = (total_sectors - 257) // CLUSTER * CLUSTER
    geo = _Geometry(meta, ids, META_START + meta + ids, end - meta - CLUSTER, end - meta, end)
    if geo.data_end < geo.data_start:
        raise Udf250Error("The disc image is too small for the file system.")
    return geo


def _folder_sectors(names: list[str]) -> int:
    return -(-sum(size for size, _ in _fid_sizes(names)) // SECTOR)


def data_area(files: Sequence[UdfFile], total_sectors: int, folders: Iterable[Union[str, Sequence[str]]] = ()) -> tuple[int, int]:
    """(first sector, end sector) where these files may lie, both on a cluster. Sizes and places don't matter for it,
    so a caller can ask first and then choose the start of each file."""
    tree, paths = _tree(files, folders)
    geo = _geometry(tree, len(paths), total_sectors)
    return geo.data_start, geo.data_end


def _place(files: Sequence[UdfFile], paths: list[Path], geo: _Geometry, area: Optional[tuple[int, int]]) -> dict[Path, tuple[int, int]]:
    """Path -> (start sector, bytes). Files without a start take the first gap that fits, in the given order."""
    placed: dict[Path, tuple[int, int]] = {}
    taken: list[tuple[int, int, Path]] = []
    for f, path in zip(files, paths):
        name = "/".join(path)
        if f.size < 0:
            raise Udf250Error(f"'{name}' has no valid size.")
        if f.size == 0:
            placed[path] = (0, 0)
        elif f.start is not None:
            end = _up(f.start + -(-f.size // SECTOR), CLUSTER)
            if f.start % CLUSTER:
                raise Udf250Error(f"'{name}' does not start on a multiple of {CLUSTER} sectors ({f.start}).")
            if f.start < geo.data_start or end > geo.data_end:
                raise Udf250Error(f"'{name}' (sectors {f.start} to {end - 1}) overlaps the file system: files can use "
                                  f"{geo.data_start} to {geo.data_end - 1}.")
            taken.append((f.start, end, path))
            placed[path] = (f.start, f.size)
    taken.sort()
    for (_, end, a), (start, _, b) in zip(taken, taken[1:]):
        if start < end:
            raise Udf250Error(f"'{'/'.join(a)}' and '{'/'.join(b)}' overlap.")

    lo, hi = area or (geo.data_start, geo.data_end)
    lo, hi = max(geo.data_start, _up(lo, CLUSTER)), min(geo.data_end, hi // CLUSTER * CLUSTER)
    gaps: list[list[int]] = []
    for start, end, _ in taken:
        if min(start, hi) > lo:
            gaps.append([lo, min(start, hi)])
        lo = max(lo, end)
    if hi > lo:
        gaps.append([lo, hi])
    for f, path in zip(files, paths):
        if path in placed:
            continue
        need = _up(-(-f.size // SECTOR), CLUSTER)
        gap = next((g for g in gaps if g[1] - g[0] >= need), None)
        if gap is None:
            room = max((g[1] - g[0] for g in gaps), default=0) * SECTOR
            raise Udf250Error(f"No room for '{'/'.join(path)}' ({f.size / 1e6:,.1f} MB): the largest free space there is {room / 1e6:,.1f} MB.")
        placed[path] = (gap[0], f.size)
        gap[0] += need
    return placed


def build_udf250(
    files: Sequence[UdfFile],
    total_sectors: int,
    label: str,
    now: Optional[datetime] = None,
    area: Optional[tuple[int, int]] = None,
    folders: Iterable[Union[str, Sequence[str]]] = (),
    last_anchor: bool = True,
) -> UdfLayout:
    """The file system for `files` on an image of `total_sectors`. `area` is (first sector, end sector) for the files
    without a start; it is cut down to where files may lie. `folders` are extra folders that may be empty, such as
    CERTIFICATE. The caller writes each file at its start and fills the rest of its last cluster with zeros.
    `last_anchor=False` leaves the last cluster alone, for a disc ID there. A reader needs two of the three anchors (UDF 2.2.3)."""
    if not label:
        raise Udf250Error("The disc needs a name.")
    _cs0(label, "The disc name", 127)
    tree, paths = _tree(files, folders)
    geo = _geometry(tree, len(paths), total_sectors)
    placed = _place(files, paths, geo, area)
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = _timestamp(dt)

    # Blocks in the metadata partition, and unique IDs in index order (UDF 3.2.1.1)
    icb: dict[Path, int] = {}
    cursor = 2
    for path, names in tree.items():
        icb[path] = cursor
        cursor += 1 + _folder_sectors(names)
    streams = cursor
    mapping = streams + 1 + _folder_sectors([MAPPING_NAME])
    icb.update({path: mapping + 1 + i for i, path in enumerate(paths)})
    uid = {path: FIRST_ID + i for i, path in enumerate([p for p in tree if p] + paths)}
    uid[()] = 0

    meta = bytearray(geo.meta * SECTOR)

    def put(block: int, data: bytes) -> None:
        assert (block * SECTOR + len(data)) <= len(meta)
        meta[block * SECTOR:block * SECTOR + len(data)] = data

    # File set (UDF 2.3.2) with the root folder and the system stream folder
    put(0, _tag(256, 0, stamp + struct.pack("<HHIIII", 3, 3, 1, 1, 0, 0) + _CHARSPEC + _dstring(label, 128) + _CHARSPEC
                + _dstring("HOLOBURN", 32) + bytes(64) + _long_ad(SECTOR, icb[()], METADATA) + _DOMAIN + bytes(16)
                + _long_ad(SECTOR, streams, METADATA) + bytes(32)))
    put(1, _tag(8, 1, bytes(496)))
    for path, names in tree.items():
        block = icb[path]
        children = [path + (name,) for name in names]
        entries = [(IS_FOLDER | IS_PARENT, icb[path[:-1]], uid[path[:-1]])]
        entries += [(IS_FOLDER if c in tree else 0, icb[c], uid[c]) for c in children]
        data = _folder(names, block + 1, entries)
        links = 1 + sum(c in tree for c in children)  # its own name and each child's entry for the parent
        put(block, _entry(block, FOLDER, len(data), block + 1, stamp, uid[path], links, READ_AND_LIST))
        put(block + 1, data)
    for path in paths:
        start, size = placed[path]
        put(icb[path], _entry(icb[path], FILE, size, start - PARTITION, stamp, uid[path], 1, READ))

    # Unique ID mapping, required on discs written in one go (UDF 3.3.7.1). Its data is in the physical partition.
    ids = _APP + struct.pack("<II8x", 0, len(uid) - 1) + b"".join(
        struct.pack("<IIIHH", uid[p], icb[p[:-1]], icb[p], METADATA, METADATA) for p in uid if p)
    ids_start = META_START + geo.meta
    data = _folder([MAPPING_NAME], streams + 1, [(IS_FOLDER | IS_PARENT, streams, 0), (IS_METADATA, mapping, 0)])
    put(streams, _entry(streams, STREAM_FOLDER, len(data), streams + 1, stamp, 0, 1, READ_AND_LIST))
    put(streams + 1, data)
    put(mapping, _entry(mapping, FILE, len(ids), ids_start - PARTITION, stamp, 0, 1, READ, STREAM))

    out: dict[int, bytes] = {16 + i: b"\x00" + ident + b"\x01" for i, ident in enumerate((b"BEA01", b"NSR03", b"TEA01"))}  # UDF 2.1.7
    part_len = geo.partition_end - PARTITION
    mirror_entry = geo.mirror - 1 - PARTITION
    reserve = _up(total_sectors - 256, CLUSTER)
    for first in (VDS_START, reserve):
        out[first] = _volume_descriptors(first, label, dt, part_len, mirror_entry)
    impl = _APP + struct.pack("<IIHHH", len(paths), len(tree), REVISION, REVISION, REVISION)
    integrity = (stamp + struct.pack("<I", 1) + bytes(8) + struct.pack("<Q", FIRST_ID + len(uid) - 1) + bytes(24)
                 + struct.pack("<IIIIII", 2, len(impl), 0, 0, part_len, geo.meta) + impl)  # UDF 2.2.6
    out[LVID_START] = _sector(_tag(9, LVID_START, integrity)) + _tag(8, LVID_START + 1, bytes(496))
    for lba in (ANCHOR, total_sectors - 257, *([total_sectors - 1] if last_anchor else [])):  # UDF 2.2.3
        out[lba] = _tag(2, lba, _extent(16 * SECTOR, VDS_START) + _extent(16 * SECTOR, reserve) + bytes(480))
    # The metadata file and its mirror (UDF 2.2.13.1)
    out[PARTITION] = _entry(0, META_FILE, len(meta), META_START - PARTITION, stamp)
    out[META_START] = bytes(meta)
    out[ids_start] = ids
    out[geo.mirror - 1] = _entry(mirror_entry, META_MIRROR, len(meta), geo.mirror - PARTITION, stamp)
    out[geo.mirror] = bytes(meta)

    clusters: dict[int, bytearray] = {}
    for lba, blob in out.items():
        for at in range(0, len(blob), SECTOR):
            number, offset = divmod(lba + at // SECTOR, CLUSTER)
            cluster = clusters.setdefault(number, bytearray(CLUSTER * SECTOR))
            part = blob[at:at + SECTOR]
            cluster[offset * SECTOR:offset * SECTOR + len(part)] = part
    pieces: dict[int, bytearray] = {}
    first = last = -2
    for number in sorted(clusters):
        if number != last + 1:
            first = number * CLUSTER
            pieces[first] = bytearray()
        pieces[first] += clusters[number][:(total_sectors - number * CLUSTER) * SECTOR]  # the last one may be cut short
        last = number
    claimed = [(start, len(blob) // SECTOR) for start, blob in pieces.items()]
    claimed += [(start, _up(-(-size // SECTOR), CLUSTER)) for start, size in placed.values() if size]
    return UdfLayout({s: bytes(b) for s, b in pieces.items()}, placed, sorted(claimed), geo.data_start, geo.data_end)
