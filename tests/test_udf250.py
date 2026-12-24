"""Tests for the UDF 2.50 writer (app/udf250.py), with a small reader of its own written from ECMA-167 and UDF 2.50.

The images are sparse: only the file system's pieces exist, a 50 GB disc costs no more than a small one. Run from the
repo root:  .venv/bin/python -m pytest tests/test_udf250.py
"""

from __future__ import annotations

import binascii
import random
import re
import shutil
import struct
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import udf250  # noqa: E402
from udf250 import Udf250Error, UdfFile, build_udf250, data_area  # noqa: E402

S = 2048
BD25 = 12_219_392  # sectors of a BD-R
BD50 = 24_438_784
NOW = datetime(2026, 12, 24, 13, 14, 15, tzinfo=timezone.utc)
MOVIE = [
    UdfFile("BDMV/index.bdmv", 300),
    UdfFile("BDMV/MovieObject.bdmv", 5000),
    UdfFile("BDMV/PLAYLIST/00000.mpls", 700),
    UdfFile("BDMV/CLIPINF/00000.clpi", 2048),
    UdfFile("BDMV/STREAM/00000.m2ts", 3 * 65536 + 1),
    UdfFile("BDMV/BACKUP/index.bdmv", 300),
    UdfFile("BDMV/BACKUP/CLIPINF/00000.clpi", 2048),
]
EXTRA = ["CERTIFICATE", "CERTIFICATE/BACKUP", "BDMV/AUXDATA", "BDMV/BACKUP/BDJO"]


# ───────────────────────── the reader ─────────────────────────


class Image:
    """A sparse image; reading a sector nobody wrote fails."""

    def __init__(self, pieces, total):
        self.pieces, self.total = pieces, total

    def read(self, lba, count=1):
        for start, blob in self.pieces.items():
            at = (lba - start) * S
            if 0 <= at and at + count * S <= len(blob):
                return blob[at:at + count * S]
        raise AssertionError(f"sectors {lba}+{count} are not in the image")


def tag(data, ident, location):
    """Check a descriptor tag (ECMA 3/7.2) and return the descriptor."""
    kind, version, checksum, zero, _serial, crc, crc_len, where = struct.unpack_from("<HHBBHHHI", data)
    assert (kind, version, zero, where) == (ident, 3, 0, location)
    assert checksum == (sum(data[:16]) - data[4]) % 256
    assert crc_len > 0 and 16 + crc_len <= len(data)
    assert crc == binascii.crc_hqx(data[16:16 + crc_len], 0)
    return data


def cs0(raw):
    return {8: "latin-1", 16: "utf-16-be"}[raw[0]] and raw[1:].decode("latin-1" if raw[0] == 8 else "utf-16-be")


def dstring(raw):
    return cs0(raw[:raw[-1]])


def regid(raw):
    return raw[1:24].rstrip(b"\x00").decode()


class Reader:
    """From the anchor to the files, checking everything on the way."""

    def __init__(self, image, last_anchor=True):
        self.image = image
        n = image.total - 1
        assert [image.read(16 + i)[:7] for i in range(4)] == [b"\x00BEA01\x01", b"\x00NSR03\x01", b"\x00TEA01\x01", bytes(7)]
        anchors = [tag(image.read(lba), 2, lba)[16:32] for lba in (256, n - 256, *([n] if last_anchor else []))]
        assert len(set(anchors)) == 1
        main_len, main, reserve_len, reserve = struct.unpack("<4I", anchors[0])
        assert main_len == reserve_len == 16 * S
        assert main % 32 == reserve % 32 == 0 and main != reserve  # each in a cluster of its own
        self.vds = self.sequence(main)
        for ident, data in self.sequence(reserve).items():  # the same but for the tag's checksum and location
            assert data[16:] == self.vds[ident][16:]
        self.volume()
        self.metadata()
        self.fileset()

    def sequence(self, first):
        found = {}
        for i, ident in enumerate((1, 4, 5, 6, 7, 8)):
            found[ident] = tag(self.image.read(first + i), ident, first + i)
            assert ident == 8 or struct.unpack_from("<I", found[ident], 16)[0] == i
        return found

    def volume(self):
        pd, lvd = self.vds[5], self.vds[6]
        assert struct.unpack_from("<HH", pd, 20) == (1, 0)
        assert pd[25:31] == b"+NSR03" and pd[56:184] == bytes(128)
        access, self.part, self.part_len = struct.unpack_from("<3I", pd, 184)
        assert access == 1 and self.part % 32 == 0
        assert self.part + self.part_len <= self.image.total - 257
        assert dstring(self.vds[1][24:56])
        self.label = dstring(lvd[84:212])
        assert struct.unpack_from("<I", lvd, 212)[0] == S
        assert regid(lvd[216:248]) == "*OSTA UDF Compliant" and lvd[240:243] == b"\x50\x02\x03"
        self.fsd_ad = lvd[248:264]
        map_len, maps = struct.unpack_from("<II", lvd, 264)
        assert (map_len, maps) == (70, 2)
        assert lvd[440:446] == struct.pack("<BBHH", 1, 6, 1, 0)
        meta = lvd[446:510]
        assert meta[:4] == bytes([2, 64, 0, 0])
        assert regid(meta[4:36]) == "*UDF Metadata Partition" and meta[28:30] == b"\x50\x02"
        assert struct.unpack_from("<HH", meta, 36) == (1, 0)
        self.meta_fe, self.mirror_fe, bitmap, alloc, align, flags = struct.unpack_from("<IIIIHB", meta, 40)
        assert (bitmap, alloc, align, flags) == (0xFFFFFFFF, 32, 32, 1)
        length, where = struct.unpack_from("<II", lvd, 432)
        assert length >= 2 * S
        self.lvid = tag(self.image.read(where), 9, where)
        tag(self.image.read(where + 1), 8, where + 1)

    def entry(self, data, location, kind):
        tag(data, 266, location)
        assert struct.unpack_from("<IHHHBB", data, 16) == (0, 4, 0, 1, 0, kind)
        flags = struct.unpack_from("<H", data, 34)[0]
        info, obj, blocks = struct.unpack_from("<QQQ", data, 56)
        uid, l_ea, l_ad = struct.unpack_from("<QII", data, 200)
        assert info == obj and blocks == -(-info // S) and l_ea == 0
        step = {0: 8, 1: 16}[flags & 7]
        ads = [struct.unpack_from("<IIH" if step == 16 else "<II", data, 216 + i) for i in range(0, l_ad, step)]
        assert sum(a[0] for a in ads) == info
        for a in ads:
            assert 0 < a[0] < 2**30
        for a in ads[:-1]:
            assert a[0] % S == 0  # only the last extent may end inside a block (ECMA 4/12)
        return {"size": info, "uid": uid, "ads": ads, "links": struct.unpack_from("<H", data, 48)[0], "flags": flags}

    def metadata(self):
        copies = []
        for fe, kind in ((self.meta_fe, 250), (self.mirror_fe, 251)):
            entry = self.entry(self.image.read(self.part + fe), fe, kind)
            assert entry["uid"] == entry["links"] == 0
            ((size, block),) = entry["ads"]
            assert size % (32 * S) == 0 and block % 32 == 0 and block + size // S <= self.part_len
            copies.append(self.image.read(self.part + block, size // S))
            assert (self.part + fe) // 32 != (self.part + block) // 32
        assert copies[0] == copies[1]
        self.meta = copies[0]

    def block(self, n):
        assert 0 <= n < len(self.meta) // S
        return self.meta[n * S:(n + 1) * S]

    def fileset(self):
        length, block, partition = struct.unpack_from("<IIH", self.fsd_ad)
        assert partition == 1
        fsd = tag(self.block(block), 256, block)
        tag(self.block(block + 1), 8, block + 1)
        assert length == 2 * S
        assert dstring(fsd[112:240]) == self.label
        self.ids, self.files, self.folders = {}, {}, {}
        _, root, partition = struct.unpack_from("<IIH", fsd, 400)
        assert partition == 1
        self.folder((), root, root, 0, 0)
        _, streams, partition = struct.unpack_from("<IIH", fsd, 464)
        assert partition == 1
        self.streams(streams)
        next_uid, = struct.unpack_from("<Q", self.lvid, 40)
        assert sorted(self.ids) == list(range(16, next_uid))
        assert struct.unpack_from("<II", self.lvid, 28)[0] == 1  # closed
        assert struct.unpack_from("<6I", self.lvid, 72) == (2, 46, 0, 0, self.part_len, len(self.meta) // S)
        assert struct.unpack_from("<IIHHH", self.lvid, 128) == (len(self.files), len(self.folders), 0x250, 0x250, 0x250)

    def fids(self, icb, kind):
        """The entries of a folder: (characteristics, name, block, unique ID)."""
        entry = self.entry(self.block(icb), icb, kind)
        blocks = [b for size, first in entry["ads"] for b in range(first, first - (-size // S))]
        data = b"".join(self.block(b) for b in blocks)
        assert data[entry["size"]:] == bytes(len(data) - entry["size"])
        out, at = [], 0
        while at < entry["size"]:
            assert at % S <= S - 16  # write-once rule: a tag stays within one block (UDF 2.3.4.4)
            fid = data[at:entry["size"]]
            version, kind_bits, l_fi, length, block, partition, _, uid, l_iu = struct.unpack_from("<HBBIIHHIH", fid, 16)
            size = (38 + l_iu + l_fi + 3) // 4 * 4
            tag(fid[:size], 257, blocks[at // S])
            assert (version, length, partition) == (1, S, 1)
            assert l_iu in (0, 32)
            out.append((kind_bits, cs0(fid[38 + l_iu:38 + l_iu + l_fi]) if l_fi else "", block, uid))
            at += size
        assert at == entry["size"]
        return entry, out

    def folder(self, path, icb, parent, uid, parent_uid):
        entry, fids = self.fids(icb, 4)
        assert entry["uid"] == uid
        assert fids[0] == (0x0A, "", parent, parent_uid)
        assert entry["links"] == 1 + sum(f[0] == 2 for f in fids[1:])
        self.folders[path] = icb
        for kind, name, block, child in fids[1:]:
            assert child not in self.ids and name
            self.ids[child] = (icb, block)
            if kind == 2:
                self.folder(path + (name,), block, icb, child, uid)
            else:
                assert kind == 0
                found = self.entry(self.block(block), block, 5)
                assert found["uid"] == child and found["links"] == 1 and found["flags"] & 0x2007 == 1
                self.files[path + (name,)] = found

    def streams(self, icb):
        entry, fids = self.fids(icb, 13)
        assert entry["uid"] == 0 and fids[0] == (0x0A, "", icb, 0)
        ((kind, name, block, uid),) = fids[1:]
        assert (kind, name, uid) == (0x10, "*UDF Unique ID Mapping Data", 0)
        stream = self.entry(self.block(block), block, 5)
        assert stream["flags"] & 0x2000
        data = self.content(stream)
        assert struct.unpack_from("<I", data, 36)[0] == len(self.ids) and len(data) == 48 + 16 * len(self.ids)
        rows = [struct.unpack_from("<IIIHH", data, 48 + 16 * i) for i in range(len(self.ids))]
        assert rows == [(uid, *self.ids[uid], 1, 1) for uid in sorted(self.ids)]

    def extents(self, entry):
        """(sector, bytes) of a file's runs."""
        for size, block, partition in entry["ads"]:
            assert partition == 0 and block + -(-size // S) <= self.part_len
            yield self.part + block, size

    def content(self, entry):
        return b"".join(self.image.read(lba, -(-size // S))[:size] for lba, size in self.extents(entry))


def check(files, total=BD25, label="Movie", **options):
    """Build, read back, and check the places against the layout."""
    out = build_udf250(files, total, label, now=NOW, **options)
    disc = Reader(Image(out.pieces, total))
    assert disc.label == label
    wanted = {tuple(f.path.split("/")) if isinstance(f.path, str) else tuple(f.path): f for f in files}
    assert set(disc.files) == set(wanted) == set(out.files)
    end = 0
    for start, count in out.claimed:  # whole clusters, nothing twice
        assert start % 32 == 0 and start >= end
        end = start + count
        assert end % 32 == 0 or end == total
    claimed = {c for start, count in out.claimed for c in (start, start + count)}
    for path, f in wanted.items():
        start, size = out.files[path]
        assert size == f.size == disc.files[path]["size"]
        at = start
        for lba, length in disc.files[path]["ads"] and disc.extents(disc.files[path]):
            assert lba == at  # one run after the other
            at += length // S
        if size:
            assert start in claimed and out.data_start <= start and start + size / S <= out.data_end
            assert f.start in (None, start)
    for start, blob in out.pieces.items():
        assert len(blob) % S == 0 and (start, len(blob) // S) in out.claimed
    return out, disc


# ───────────────────────── tests ─────────────────────────


def test_movie_folders_read_back_with_their_contents():
    out, disc = check(MOVIE, folders=EXTRA)
    assert {"/".join(p) for p in disc.folders} == {
        "", "BDMV", "BDMV/PLAYLIST", "BDMV/CLIPINF", "BDMV/STREAM", "BDMV/BACKUP", "BDMV/BACKUP/CLIPINF", *EXTRA}
    image = dict(out.pieces)
    data = {path: random.Random(str(path)).randbytes(size) for path, (_, size) in out.files.items()}
    for path, (start, size) in out.files.items():
        assert start not in image
        image[start] = data[path].ljust(-(-size // 65536) * 65536, b"\x00")
    again = Reader(Image(image, BD25))
    assert {path: again.content(entry) for path, entry in again.files.items()} == data


def test_sectors_near_the_start_and_the_end_are_the_documented_ones():
    out, _ = check(MOVIE)
    n = BD25 - 1
    pieces = [(start, start + len(blob) // S) for start, blob in out.pieces.items()]
    assert pieces == [(0, 96), (256, 384), (n - 351, n - 223), (n - 31, n + 1)]
    assert (out.data_start, out.data_end) == (384, n - 351) == data_area(MOVIE, BD25)
    assert out.files[("BDMV", "index.bdmv")] == (384, 300)
    # What is not used stays empty: the first 32 KiB, and the sector after the recognition sequence
    assert out.pieces[0][:16 * S] == bytes(16 * S) and out.pieces[0][19 * S:32 * S] == bytes(13 * S)


@pytest.mark.parametrize("total", [BD25 + 1, BD25 + 17, BD25 + 31, 2_295_104, 4096])
def test_other_disc_sizes(total):
    out, _ = check(MOVIE, total)
    assert all(start + len(blob) // S <= total for start, blob in out.pieces.items())


def test_a_50_gb_file_has_many_runs():
    first, end = data_area(MOVIE, BD50)
    size = (end - first - 32 * 6) * S - 5
    assert size > 50e9
    files = [UdfFile("BDMV/STREAM/00000.m2ts", size) if f.size == 3 * 65536 + 1 else f for f in MOVIE]
    _, disc = check(files, BD50)
    runs = list(disc.extents(disc.files[("BDMV", "STREAM", "00000.m2ts")]))
    assert len(runs) == 47 and all(lba % 32 == 0 for lba, _ in runs)
    with pytest.raises(Udf250Error, match="No room for 'BDMV/BACKUP/CLIPINF/00000.clpi'"):
        build_udf250(files[:4] + [UdfFile("BDMV/STREAM/00000.m2ts", size + 6)] + files[5:], BD50, "Movie")


def test_a_run_of_exactly_the_limit():
    for size, count in ((udf250.MAX_EXTENT, 1), (udf250.MAX_EXTENT + 1, 2), (2 * udf250.MAX_EXTENT, 2)):
        _, disc = check([UdfFile("a", size)])
        assert len(disc.files[("a",)]["ads"]) == count


def test_places_at_any_radius():
    files = [UdfFile("rim", 10**9, 11_000_000), UdfFile("a", 65536), UdfFile("b", 65537), UdfFile("c", 1), UdfFile("mid", 65536, 6_000_032)]
    out, _ = check(files, area=(6_000_000, 6_000_170))
    # a before the fixed file, b does not fit there, c takes the rest
    assert {p[0]: start for p, (start, _) in out.files.items()} == {
        "rim": 11_000_000, "a": 6_000_000, "mid": 6_000_032, "b": 6_000_064, "c": 6_000_128}
    with pytest.raises(Udf250Error, match="No room for 'c'"):
        build_udf250(files, BD25, "x", area=(6_000_000, 6_000_150))
    out, _ = check([UdfFile("a", 1)], area=(0, BD25))  # cut down to where files may lie
    assert out.files[("a",)][0] == out.data_start


def test_the_whole_area_can_be_filled():
    first, end = data_area([UdfFile("a", 1)], 4096)
    check([UdfFile("a", (end - first) * S)], 4096)
    check([UdfFile("a", (end - first) * S, first)], 4096)
    with pytest.raises(Udf250Error, match="No room"):
        build_udf250([UdfFile("a", (end - first) * S + 1)], 4096, "x")


def test_empty_files_and_an_empty_disc():
    out, disc = check([UdfFile("empty", 0), UdfFile("d/also", 0, 5)])
    assert disc.files[("empty",)]["ads"] == [] and out.files[("d", "also")] == (0, 0)
    check([])


def test_names_in_8_and_16_bits():
    names = ["zażółć.txt", "映画.m2ts", "é.txt", "a b.txt", "😀", "x" * 254, "ż" * 127, "00000.m2ts"]
    _, disc = check([UdfFile(("Folder ł", name), 10) for name in names], label="Święta 2026")
    assert {p[1] for p in disc.files} == set(names)
    check([UdfFile("a", 1)], label="x" * 126)
    check([UdfFile("a", 1)], label="ł" * 63)


def test_big_folders_keep_every_tag_within_a_block():
    # Every name length shifts the entries, so all ways of meeting a block's end come up
    for length in range(1, 40):
        files = [UdfFile(f"d/{i:03}{'n' * length}", 1) for i in range(120)]
        check(files)
    out, disc = check([UdfFile(f"{i % 7}/{i:05}.bin", 100) for i in range(5000)])
    assert len(disc.files) == 5000 and out.data_start > 5000


def test_folder_entries_are_lengthened_at_a_block_end():
    lengthened = 0
    for length in range(1, 80):
        sizes = udf250._fid_sizes(["n" * length + str(i) for i in range(100)])
        lengthened += sum(use == 32 for _, use in sizes)
        assert sizes[-1][1] == 0
    assert lengthened


@pytest.mark.parametrize("files, message", [
    ([UdfFile("a" * 255, 1)], "too long: at most 254"),
    ([UdfFile("ł" * 128, 1)], "too long: at most 127"),
    ([UdfFile("a/b", 1), UdfFile(("a", "b"), 2)], "'a/b' is there twice"),
    ([UdfFile("a/b", 1), UdfFile("a", 2)], "'a' is both a file and a folder"),
    ([UdfFile("CERTIFICATE", 1)], "both a file and a folder"),
    ([UdfFile("a//b", 1)], "not a valid path"),
    ([UdfFile("../b", 1)], "not a valid path"),
    ([UdfFile(("a/b",), 1)], "not a valid path"),
    ([UdfFile("", 1)], "not a valid path"),
    ([UdfFile((), 1)], "no name"),
    ([UdfFile("a\x00", 1)], "not allowed"),
    ([UdfFile("a\ufeff", 1)], "not allowed"),
    ([UdfFile("\ud800", 1)], "broken character"),
    ([UdfFile("a", -1)], "no valid size"),
    ([UdfFile("a", 1, 1001)], "does not start on a multiple of 32"),
    ([UdfFile("a", 1, 320)], "overlaps the file system"),
    ([UdfFile("a", 1, BD25 - 320)], "overlaps the file system"),
    ([UdfFile("a", 65537, 6400), UdfFile("b", 1, 6432)], "'a' and 'b' overlap"),
    ([UdfFile("a", BD25 * S)], "No room for 'a'"),
])
def test_clear_errors(files, message):
    with pytest.raises(Udf250Error, match=re.escape(message)):
        build_udf250(files, BD25, "Movie", folders=["CERTIFICATE"])


def test_errors_for_the_disc():
    for label, message in (("", "needs a name"), ("x" * 127, "too long: at most 126"), ("ł" * 64, "too long: at most 63")):
        with pytest.raises(Udf250Error, match=message):
            build_udf250(MOVIE, BD25, label)
    for total in (400, 700):
        with pytest.raises(Udf250Error, match="too small"):
            build_udf250([], total, "x")
    for total in (0, -1, 2**32):
        with pytest.raises(Udf250Error, match="not valid"):
            build_udf250([], total, "x")


def test_the_smallest_image():
    total = next(t for t in range(400, 2000) if _fits(t))
    out, _ = check([], total)
    assert out.data_start == out.data_end


def _fits(total):
    try:
        build_udf250([], total, "x")
    except Udf250Error:
        return False
    return True


def test_same_input_same_bytes():
    assert build_udf250(MOVIE, BD25, "x", now=NOW) == build_udf250(MOVIE, BD25, "x", now=NOW)


# ───────────────────────── other people's readers, if they are installed ─────────────────────────


@pytest.fixture(scope="module")
def small_iso(tmp_path_factory):
    total = 4096
    out = build_udf250(MOVIE, total, "Movie", now=NOW, folders=EXTRA)
    path = tmp_path_factory.mktemp("udf250") / "small.iso"
    with open(path, "wb") as f:
        f.truncate(total * S)
        for start, blob in out.pieces.items():
            f.seek(start * S)
            f.write(blob)
    return path


def _run(*command):
    if not shutil.which(command[0]):
        pytest.skip(f"{command[0]} is not installed")
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_udfinfo_agrees(small_iso):
    text = _run("udfinfo", small_iso)
    assert "label=Movie" in text and "udfrev=2.50" in text


def test_7z_agrees(small_iso):
    text = _run("7z", "l", "-tudf", small_iso)
    for f in MOVIE:
        assert re.search(rf"\b{f.size}\b.*{re.escape(f.path)}", text)
