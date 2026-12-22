"""DVD-Video Mixtape (app/dvd_video.py): the UDF 1.02 bridge, the sector layout and, with ffmpeg and dvdauthor
installed, the authoring. The UDF side is read back by the small reader below, which shares no code with the writer."""

from __future__ import annotations

import binascii
import random
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import disc_id  # noqa: E402
import dvd_video  # noqa: E402
import mixtape  # noqa: E402
from mixtape import MixtapeInputFile  # noqa: E402

S = 2048
TOTAL = 6000


def be(*values: int) -> bytes:
    return b"".join(struct.pack(">I", v) for v in values)


def fake_video_ts(folder: Path, vob_bytes: int = 700 * S) -> list[Path]:
    """VIDEO_TS with the pointers a real one has: a 32-sector manager set, then one title set."""
    folder.mkdir(parents=True)
    vmg = bytearray(3 * S)
    vmg[0x0C:0x10] = be(31)
    vmg[0x1C:0x20] = be(2)
    vmg[0xC4:0xC8] = be(1)  # TT_SRPT at sector 1
    vmg[S:S + 2] = struct.pack(">H", 1)
    vmg[S + 8 + 6] = 1  # title set 1
    vmg[S + 8 + 8:S + 8 + 12] = be(32)
    vob_secs = -(-vob_bytes // S)
    vts = bytearray(6 * S)
    vts[0x0C:0x10] = be(6 + vob_secs + 6 - 1)
    vts[0x1C:0x20] = be(5)
    vts[0xC4:0xC8] = be(6)
    out = {"VIDEO_TS.IFO": vmg, "VIDEO_TS.BUP": vmg, "VTS_01_0.IFO": vts, "VTS_01_0.BUP": vts,
           "VTS_01_1.VOB": random.Random(7).randbytes(vob_bytes)}
    for name, data in out.items():
        (folder / name).write_bytes(bytes(data))
    return sorted(folder.iterdir())


def read_udf(image: bytes) -> tuple[dict[str, tuple[int, int]], set[int]]:
    """{path: (first LBA, bytes)} and the LBAs of the structures read, checking every descriptor on the way."""
    seen: set[int] = set()

    def descriptor(lba: int, ident: int, location: int, offset: int = 0) -> bytes:
        data = image[lba * S + offset:lba * S + offset + 2 * S]  # a slice: the image is large
        tag_id, version, check, _, _, crc, length, where = struct.unpack("<HHBBHHHI", data[:16])
        assert (tag_id, version, where) == (ident, 2, location), (lba, tag_id, where)
        assert check == (sum(data[:4]) + sum(data[5:16])) & 0xFF
        assert crc == binascii.crc_hqx(data[16:16 + length], 0)
        seen.add(lba)
        return data[:16 + length]

    assert [image[i * S + 1:i * S + 6] for i in range(16, 22)] == [b"CD001", b"CD001", b"CD001", b"BEA01", b"NSR02", b"TEA01"]
    anchor = descriptor(256, 2, 256)
    second = len(image) // S - 257
    assert descriptor(second, 2, second)[16:] == anchor[16:]
    for offset in (16, 24):  # main and reserve sequence
        length, start = struct.unpack("<II", anchor[offset:offset + 8])
        found = {}
        for lba in range(start, start + length // S):
            ident = struct.unpack("<H", image[lba * S:lba * S + 2])[0]
            if ident:
                found[ident] = descriptor(lba, ident, lba)
            if ident == 8:
                break
        assert set(found) == {1, 4, 5, 6, 7, 8}
    part_start, part_len = struct.unpack("<II", found[5][188:196])
    assert part_start + part_len == second
    fsd_block = struct.unpack("<I", found[6][252:256])[0]
    descriptor(64, 9, 64)
    fsd = descriptor(part_start + fsd_block, 256, fsd_block)
    files: dict[str, tuple[int, int]] = {}

    def entry(block: int) -> tuple[int, int, int]:
        fe = descriptor(part_start + block, 261, block)
        size = struct.unpack("<Q", fe[56:64])[0]
        ea, ads = struct.unpack("<II", fe[168:176])
        extents = [struct.unpack("<II", fe[176 + ea + i:184 + ea + i]) for i in range(0, ads, 8)]
        assert sum(n for n, _ in extents) == size
        for (n, pos), (_, after) in zip(extents, extents[1:]):
            assert after == pos + n // S
        return fe[16 + 11], extents[0][1] if extents else 0, size

    def walk(block: int, prefix: str) -> None:
        kind, data_block, size = entry(block)
        assert kind == 4
        at = 0
        while at < size:
            lba = part_start + data_block + at // S
            fid = descriptor(lba, 257, data_block + at // S, at % S)
            flags, l_fi = fid[18], fid[19]
            child = struct.unpack("<I", fid[24:28])[0]
            raw = fid[38:38 + l_fi]
            at += (38 + l_fi + 3) // 4 * 4
            if flags & 0x08:
                continue
            name = prefix + raw[1:].decode("latin-1" if raw[0] == 8 else "utf-16-be")
            if flags & 0x02:
                walk(child, name + "/")
            else:
                kind, pos, length = entry(child)
                assert kind == 5
                files[name] = (part_start + pos, length)

    walk(struct.unpack("<I", fsd[404:408])[0], "")
    return files, seen


def picture(path: Path, total: int = TOTAL) -> bytes:
    data = random.Random(1).randbytes((total - 16) * S) + bytes(16 * S)
    path.write_bytes(data)
    return data


def splice(tmp_path: Path, zone: str, songs: int = 2, total: int = TOTAL, **options):
    video_ts = fake_video_ts(tmp_path / "VIDEO_TS")
    originals = [MixtapeInputFile("Audio", f"Zażółć {i} 日本 {'x' * 40}.mp3", inline_bytes=bytes([i % 251]) * (100 + i)) for i in range(songs)]
    iso = tmp_path / "disc.iso"
    before = picture(iso, total)
    manifest = dvd_video.splice_dvd_mixtape_into_iso(
        iso, video_ts, originals, zone=zone, atomic=False, verify=False, disc_id=disc_id.new_id(), **options)
    return iso, before, manifest, video_ts, originals


@pytest.mark.parametrize("zone", ["outer", "inner", "both"])
def test_udf_and_iso_list_the_same_files(tmp_path, zone):
    iso, before, manifest, video_ts, originals = splice(tmp_path, zone)
    image = iso.read_bytes()
    files, structures = read_udf(image)

    expected = {f"VIDEO_TS/{p.name}": p.read_bytes() for p in video_ts}
    expected.update({f"Audio/{f.name}": f.inline_bytes for f in originals})
    assert set(files) == set(expected)
    for path, data in expected.items():
        lba, size = files[path]
        assert image[lba * S:lba * S + size] == data, path

    # The layout the IFOs ask for, the set on a 32 KB boundary
    vmg = files["VIDEO_TS/VIDEO_TS.IFO"][0]
    assert vmg % 16 == 0
    assert [files[f"VIDEO_TS/{n}"][0] - vmg for n in ("VIDEO_TS.BUP", "VTS_01_0.IFO", "VTS_01_1.VOB", "VTS_01_0.BUP")] == [29, 32, 38, 738]
    assert (vmg < 1000) == (zone == "inner")

    # Every sector outside the claimed ones is still the picture's
    claimed = set(range(manifest["metadata_sectors"])) | {TOTAL - 257} | set(range(TOTAL - 16, TOTAL))
    claimed |= set(range(vmg, vmg + 744))
    for lba, size in files.values():
        claimed |= set(range(lba, lba + (size + S - 1) // S))
    assert structures <= claimed
    changed = {i for i in range(TOTAL) if image[i * S:(i + 1) * S] != before[i * S:(i + 1) * S]}
    assert changed <= claimed
    assert disc_id.read_id_from(iso).iso_id == manifest["disc_id"]
    assert image[(vmg + 3) * S:(vmg + 29) * S] == bytes(26 * S)  # the gap inside VIDEO_TS
    assert manifest["holo_lba_range"][0] < manifest["holo_lba_range"][1]


@pytest.mark.skipif(not shutil.which("7z"), reason="7z not installed")
def test_iso9660_side_matches(tmp_path):
    iso, _, _, video_ts, _ = splice(tmp_path, "outer")
    subprocess.run(["7z", "x", "-tIso", f"-o{tmp_path / 'x'}", str(iso)], check=True, capture_output=True)
    for p in video_ts:
        assert (tmp_path / "x/VIDEO_TS" / p.name).read_bytes() == p.read_bytes()


def test_many_files_put_the_iso_folders_after_udf(tmp_path):
    iso, _, manifest, _, originals = splice(tmp_path, "outer", songs=2500, total=20000)
    files, _ = read_udf(iso.read_bytes())
    assert len(files) == 2505
    assert manifest["metadata_sectors"] > 700
    root = iso.read_bytes()[16 * S + 156:16 * S + 190]
    assert struct.unpack("<I", root[2:6])[0] > 256  # the ISO root moved behind the UDF structures


def test_limits(tmp_path):
    video_ts = fake_video_ts(tmp_path / "VIDEO_TS")
    with pytest.raises(dvd_video.DvdVideoError, match="DVD sizes"):
        dvd_video.build_dvd_plan(video_ts, [], 12_000_000)
    with pytest.raises(dvd_video.DvdVideoError, match="does not fit"):
        dvd_video.build_dvd_plan(video_ts, [], 1100)
    with pytest.raises(dvd_video.DvdVideoError, match="limit"):
        dvd_video.build_dvd_plan(video_ts, [], TOTAL, outer_max_mb=1.0)


def test_ifo_pointers_that_do_not_match_are_refused(tmp_path):
    video_ts = fake_video_ts(tmp_path / "VIDEO_TS")
    (tmp_path / "VIDEO_TS/VTS_01_1.VOB").write_bytes(bytes(800 * S))
    with pytest.raises(dvd_video.DvdVideoError, match="overlap"):
        dvd_video.video_ts_offsets(video_ts)


def test_ordinary_mixtape_has_no_udf():
    plan = mixtape.build_iso_filesystem_plan([MixtapeInputFile("Audio", "a.mp3", inline_bytes=b"x")], TOTAL)
    assert plan["meta_sectors"] < 64 and b"NSR02" not in plan["meta_blob"] and "extra_blocks" not in plan


@pytest.mark.skipif(not dvd_video.tools_available(), reason="ffmpeg or dvdauthor not installed")
def test_authoring(tmp_path):
    def ffmpeg(*args):
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *args], check=True)

    ffmpeg("-f", "lavfi", "-i", "sine=duration=3.3", str(tmp_path / "one.wav"))
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=600:duration=2.5", str(tmp_path / "two.wav"))
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=2", "-pix_fmt", "yuv420p", str(tmp_path / "v.mp4"))
    files = dvd_video.build_video_ts([tmp_path / n for n in ("one.wav", "v.mp4", "two.wav")], tmp_path / "work")
    names = [f.name for f in files]
    assert "VIDEO_TS.IFO" in names and "VTS_01_1.VOB" in names
    placed, size = dvd_video.video_ts_offsets(files)
    assert len(placed) == len(files) and size > 32
    vts = (tmp_path / "work/dvd/VIDEO_TS/VTS_01_0.IFO").read_bytes()
    ptt = int.from_bytes(vts[0xC8:0xCC], "big") * S  # VTS_PTT_SRPT: the chapters of each title
    assert int.from_bytes(vts[ptt:ptt + 2], "big") == 2  # the songs, then the video
    first, second = (int.from_bytes(vts[ptt + 8 + 4 * i:ptt + 12 + 4 * i], "big") for i in range(2))
    assert (second - first) // 4 == 2  # one chapter per song
