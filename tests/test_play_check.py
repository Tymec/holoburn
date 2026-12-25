"""Tests for scripts/play_check.py: the readers, the manifest, timeouts, that nothing is opened for writing, and the
checks with a stand-in ffmpeg. With a real ffmpeg that has libbluray, a tiny hand-made Blu-ray folder is played from a
UDF 2.50 image. Run from the repo root:  .venv/bin/python -m pytest tests/test_play_check.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "play_check.py"
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "scripts")]

import mixtape  # noqa: E402
import play_check as pc  # noqa: E402
from udf250 import UdfFile, build_udf250, data_area  # noqa: E402

S = 2048
SECTORS = 4096


def opts(**changes):
    base = dict(kind="auto", seconds=1.0, playlist=None, expect_seconds=None, tolerance=2.0, manifest=None,
                timeout=120.0, command_timeout=60.0)
    return argparse.Namespace(**{**base, **changes})


def by_name(result):
    return {c["name"]: c for c in result.items}


def udf_image(path, contents, last_anchor=True, sectors=SECTORS):
    """A tiny UDF 2.50 disc with these {path: bytes}."""
    files = [UdfFile(n, len(d)) for n, d in contents.items()]
    lo, _ = data_area(files, sectors)
    at, placed = lo, []
    for f in files:
        placed.append(UdfFile(f.path, f.size, at))
        at += (-(-f.size // S) + 31) // 32 * 32
    layout = build_udf250(placed, sectors, "TEST", last_anchor=last_anchor)
    with open(path, "wb") as out:
        out.truncate(sectors * S)
        for lba, blob in layout.pieces.items():
            out.seek(lba * S)
            out.write(blob)
        for f in placed:
            out.seek(f.start * S)
            out.write(contents[f.path])
    return path


@pytest.fixture()
def data_iso(tmp_path):
    iso = tmp_path / "data.iso"
    with open(iso, "wb") as f:
        f.truncate(SECTORS * S)
    song = tmp_path / "song.mp3"
    song.write_bytes(os.urandom(10_000))
    mixtape.splice_mixtape_into_iso(iso, [mixtape.MixtapeInputFile("Audio", "Ein Lied.mp3", song)], verify=False)
    return iso, hashlib.sha256(song.read_bytes()).hexdigest()


# ───────────────────────── data discs ─────────────────────────


def test_data_disc_every_file_is_hashed(data_iso):
    iso, digest = data_iso
    result = pc.check(str(iso), opts())
    assert result.ok, result.items
    assert result.info["kind"] == "data"
    (name,) = [p for p in result.info["hashes"] if p.endswith("Ein Lied.mp3")]
    assert result.info["hashes"][name] == digest


def test_manifest_match_mismatch_and_missing(data_iso, tmp_path):
    iso, digest = data_iso
    name = next(p for p in pc.check(str(iso), opts()).info["hashes"] if p.endswith("Ein Lied.mp3"))
    manifest = tmp_path / "hashes.json"

    def run(listed):
        manifest.write_text(json.dumps(listed))
        return pc.check(str(iso), opts(kind="data", manifest=str(manifest)))

    assert run({"/" + name: digest.upper()}).ok
    wrong = by_name(run({name: "0" * 64}))["manifest: contents match"]
    assert not wrong["ok"] and name in wrong["detail"]
    gone = by_name(run({"nothing.txt": "0" * 64}))["manifest: no file is missing"]
    assert not gone["ok"] and "nothing.txt" in gone["detail"]


def test_a_cut_off_image_names_the_unreadable_file(data_iso):
    iso, _ = data_iso
    with open(iso, "rb") as f:
        files = pc.iso_files(pc.Source(str(iso), pc.Checks(10)))
    start = max(e.extents[0][0] for e in files.values())
    os.truncate(iso, start)
    result = pc.check(str(iso), opts(kind="data"))
    assert not result.ok and not by_name(result)["every file is readable"]["ok"]


def record(name, lba, size, flags=0):
    raw = name if isinstance(name, bytes) else name.encode()
    body = bytes([0]) + struct.pack("<I4xI4x", lba, size) + bytes(7) + bytes([flags, 0, 0]) + bytes(4) + bytes([len(raw)]) + raw
    if (len(body) + 1) % 2:
        body += b"\0"
    return bytes([len(body) + 1]) + body


def test_a_file_in_several_extents_is_put_together(tmp_path):
    image = bytearray(24 * S)
    root = record(b"\0", 18, S, 2) + record(b"\1", 18, S, 2) + record("BIG.BIN;1", 20, S, 0x80) + record("BIG.BIN;1", 22, 100)
    pvd = bytearray(S)
    pvd[:6] = b"\x01CD001"
    pvd[156:190] = record(b"\0", 18, S, 2)
    image[16 * S:17 * S] = pvd
    image[17 * S:17 * S + 6] = b"\xffCD001"
    image[18 * S:18 * S + len(root)] = root
    image[20 * S:21 * S] = b"a" * S
    image[22 * S:22 * S + 100] = b"b" * 100
    path = tmp_path / "multi.iso"
    path.write_bytes(image)
    result = pc.check(str(path), opts())
    assert result.ok, result.items
    assert result.info["hashes"] == {"BIG.BIN": hashlib.sha256(b"a" * S + b"b" * 100).hexdigest()}


def test_garbage_fails_without_a_crash(tmp_path):
    path = tmp_path / "junk.iso"
    path.write_bytes(os.urandom(600 * S))
    assert not pc.check(str(path), opts()).ok
    path.write_bytes(b"x")
    assert not by_name(pc.check(str(path), opts()))["disc is readable"]["ok"]


def test_the_script_runs_on_its_own_and_prints_json(data_iso):
    iso, _ = data_iso
    done = subprocess.run([sys.executable, "-I", str(SCRIPT), str(iso), "--json"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout)["ok"] is True
    missing = subprocess.run([sys.executable, "-I", str(SCRIPT), str(iso) + ".no"], capture_output=True, timeout=60)
    assert missing.returncode == 2


# ───────────────────────── safety ─────────────────────────


def test_nothing_is_opened_for_writing(data_iso, monkeypatch):
    iso, _ = data_iso
    before = iso.read_bytes()
    seen = []
    real = os.open

    def spy(path, flags, *args, **kwargs):
        seen.append(flags)
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy)
    assert pc.check(str(iso), opts()).ok
    assert seen and all(f & os.O_ACCMODE == os.O_RDONLY and f & os.O_NONBLOCK and not f & (os.O_CREAT | os.O_TRUNC) for f in seen)
    assert iso.read_bytes() == before


def test_the_script_has_no_way_to_move_a_tray():
    source = SCRIPT.read_text().split('"""', 2)[2]  # without the description, which names what it never does
    for word in ("ioctl", "fcntl", "eject", "cdrdao", "growisofs", "xorriso", "O_WRONLY", "O_RDWR", "r+b"):
        assert word not in source


def test_an_empty_drive_is_left_alone(tmp_path, monkeypatch):
    """A block device that cannot be read (no disc, or the tray open) is never handed to ffmpeg, whose plain open would
    close the tray."""
    path = tmp_path / "sr0"
    path.write_bytes(b"")
    monkeypatch.setattr(pc.stat, "S_ISBLK", lambda mode: True)

    def no_medium(*args):
        raise OSError(123, "No medium found")

    monkeypatch.setattr(os, "pread", no_medium)
    monkeypatch.setattr(pc.subprocess, "Popen", lambda *a, **k: pytest.fail("a command was started"))
    for kind in ("auto", "bdmv", "dvd", "data"):
        result = pc.check(str(path), opts(kind=kind))
        assert not result.ok and "Nothing else was tried" in result.items[0]["detail"]


def test_a_character_device_is_refused():
    assert stat.S_ISCHR(os.stat("/dev/null").st_mode)
    result = pc.check("/dev/null", opts())
    assert not result.ok and "block device" in result.items[0]["detail"]


# ───────────────────────── commands and timeouts ─────────────────────────


def test_a_timeout_kills_the_whole_process_group(tmp_path):
    pid_file = tmp_path / "pid"
    start = time.monotonic()
    with pytest.raises(pc.TimedOut):
        pc.run(["sh", "-c", f"sleep 30 & echo $! > {pid_file}; wait"], pc.Checks(60), 1)
    assert time.monotonic() - start < 15
    child = int(pid_file.read_text())
    for _ in range(50):
        try:
            state = Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            break
        if state == "Z":
            break
        time.sleep(0.1)
    else:
        pytest.fail("the child of the command is still running")


def test_the_total_time_limit(data_iso):
    iso, _ = data_iso
    result = pc.check(str(iso), opts(timeout=0.0))
    assert not result.ok and "time limit" in result.items[-1]["detail"]


FAKE = """#!/bin/sh
echo "$0 $*" >> "$FAKE_LOG"
case "$0" in
*ffprobe) echo '{"format": {"duration": "60.0"}, "streams": [{"codec_type": "video", "codec_name": "mpeg2video",
"width": 720, "height": 576, "avg_frame_rate": "25/1"}, {"codec_type": "audio", "codec_name": "ac3", "channels": 2}]}' ;;
*) printf 'frame=25\\nout_time_us=1000000\\n'
   if [ -n "$FAKE_ERROR" ]; then case "$*" in *"-ss $FAKE_ERROR"*) echo "corrupt frame" >&2 ;; esac; fi ;;
esac
"""


@pytest.fixture()
def fake_ffmpeg(tmp_path, monkeypatch):
    for name in ("ffmpeg", "ffprobe"):
        (tmp_path / "bin").mkdir(exist_ok=True)
        (tmp_path / "bin" / name).write_text(FAKE)
        (tmp_path / "bin" / name).chmod(0o755)
    log = tmp_path / "log"
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    return log


def vmg(titles):
    data = bytearray(2 * S)
    data[:12] = b"DVDVIDEO-VMG"
    data[0xC4:0xC8] = struct.pack(">I", 1)
    data[S:S + 2] = struct.pack(">H", titles)
    return bytes(data)


def test_every_dvd_title_is_decoded_in_three_places(tmp_path, fake_ffmpeg):
    iso = udf_image(tmp_path / "dvd.iso", {"VIDEO_TS/VIDEO_TS.IFO": vmg(2)})
    result = pc.check(str(iso), opts(expect_seconds=60.0))
    assert result.ok, result.items
    assert result.info["kind"] == "dvd"
    assert [t["title"] for t in result.info["titles"]] == ["title 1", "title 2"]
    calls = [line for line in fake_ffmpeg.read_text().splitlines() if "/ffmpeg " in line]
    assert len(calls) == 6
    for line in calls:
        assert "-f dvdvideo -title" in line and line.endswith("-f null -") and " -y " not in line
    assert [line.split("-ss ")[1].split()[0] for line in calls if "-ss " in line] == ["29.500", "58.000"] * 2


def test_a_decode_error_and_a_wrong_length_fail(tmp_path, fake_ffmpeg, monkeypatch):
    iso = udf_image(tmp_path / "dvd.iso", {"VIDEO_TS/VIDEO_TS.IFO": vmg(1)})
    monkeypatch.setenv("FAKE_ERROR", "29.500")
    result = by_name(pc.check(str(iso), opts(expect_seconds=90.0)))
    assert not result["title 1: decode middle"]["ok"] and "corrupt frame" in result["title 1: decode middle"]["detail"]
    assert result["title 1: decode start"]["ok"] and result["title 1: decode end"]["ok"]
    assert not result["longest title: duration"]["ok"]


@pytest.mark.parametrize("version, kind", [(b"INDX0200", "bdmv"), (b"INDX0100", "avchd")])
def test_the_kind_of_a_movie_disc(tmp_path, fake_ffmpeg, version, kind):
    iso = udf_image(tmp_path / "movie.iso", {"BDMV/index.bdmv": version + bytes(100), "BDMV/STREAM/00000.m2ts": bytes(192)},
                    last_anchor=kind == "bdmv")
    result = pc.check(str(iso), opts())
    assert result.ok, result.items
    assert result.info["kind"] == kind and result.info["file_system"] == "UDF"
    assert f"-i bluray:{iso}" in fake_ffmpeg.read_text()


def test_the_udf_reader_finds_the_bytes(tmp_path):
    contents = {"BDMV/index.bdmv": b"INDX0200" * 3, "BDMV/STREAM/00000.m2ts": os.urandom(70_000), "empty": b""}
    source = pc.Source(str(udf_image(tmp_path / "a.iso", contents)), pc.Checks(10))
    try:
        files = pc.udf_files(source)
        assert {p: e.data(source) for p, e in files.items() if p != "empty"} == {p: d for p, d in contents.items() if d}
    finally:
        source.close()


# ───────────────────────── a real ffmpeg and libbluray ─────────────────────────


def has(kind, name):
    if not shutil.which("ffmpeg"):
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", f"-{kind}"], capture_output=True, text=True, timeout=30).stdout
    return name in out.split()


needs_bluray = pytest.mark.skipif(not (has("protocols", "bluray") and has("protocols", "subfile") and shutil.which("ffprobe")),
                                  reason="ffmpeg without the bluray protocol")


def stream_file(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=size=128x96:rate=24:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=duration={seconds}", "-c:v", "mpeg2video", "-g", "12", "-b:v", "100k",
                    "-c:a", "ac3", "-b:a", "64k",
                    "-f", "mpegts", "-mpegts_m2ts_mode", "1", str(path)], check=True, timeout=60)
    return path.read_bytes()


def block(body, size=4):
    return struct.pack(">I" if size == 4 else ">H", len(body)) + body


def key_frames(m2ts):
    """(PTS in 90 kHz, source packet number) of every key frame of the video in an M2TS file."""
    for spn in range(len(m2ts) // 192):
        ts = m2ts[spn * 192 + 4:spn * 192 + 192]
        if (ts[1] & 0x1F, ts[2]) != (0x10, 0x11) or not ts[1] & 0x40 or not ts[3] & 0x20 or not ts[4] or not ts[5] & 0x40:
            continue
        p = ts[5 + ts[4] + 9:][:5]
        yield (p[0] >> 1 & 7) << 30 | p[1] << 22 | (p[2] >> 1) << 15 | p[3] << 7 | p[4] >> 1, spn


def seek_map(points):
    """The CPI of a clip: an EP map of the video stream (BD-ROM part 3, as libbluray's clpi_parse.c reads it)."""
    coarse, fine = [], b""
    for i, (pts, spn) in enumerate(points):
        key = (pts >> 19, spn >> 17)
        if not coarse or coarse[-1][0] != key:
            coarse.append((key, struct.pack(">II", i << 14 | (pts >> 19 & 0x3FFF), spn)))
        fine += struct.pack(">I", 1 << 28 | (pts >> 9 & 0x7FF) << 17 | (spn & 0x1FFFF))
    table = struct.pack(">I", 4 + 8 * len(coarse)) + b"".join(c for _, c in coarse) + fine
    counts = (1 << 34 | len(coarse) << 18 | len(points)).to_bytes(8, "big")[2:]  # stream type 1, coarse and fine points
    return block(struct.pack(">H", 1) + bytes([0, 1]) + struct.pack(">H", 0x1011) + counts + struct.pack(">I", 14) + table)


def bluray_folder(m2ts, seconds):
    """The fewest files libbluray opens a title from: an index, a movie object, one playlist and one clip."""
    points = list(key_frames(m2ts))
    points[0] = points[0][0], 0  # the first point covers the packets in front of it, which hold the tables
    start = points[0][0] // 2  # in 45 kHz ticks, as is the end
    index = b"INDX0200" + struct.pack(">II", 78, 0) + bytes(24) + block(bytes(34)) + block(
        (struct.pack(">IHHI", 1 << 30, 0, 0, 0) * 2) + struct.pack(">H", 0))
    video = bytes([9, 1]) + struct.pack(">H", 0x1011) + bytes(6) + bytes([5, 0x02, 0x62]) + bytes(3)
    audio = bytes([9, 1]) + struct.pack(">H", 0x1100) + bytes(6) + bytes([5, 0x81, 0x31]) + b"eng"
    stn = block(bytes(2) + bytes([1, 1, 0, 0, 0, 0, 0]) + bytes(5) + video + audio, 2)
    item = block(b"00000M2TS" + struct.pack(">HBII", 1, 0, start, start + seconds * 45000) + bytes(8) + bytes(4) + stn, 2)
    playlist = block(struct.pack(">HHH", 0, 1, 0) + item)
    app_info = block(bytes([0, 1]) + bytes(12))
    at = 40 + len(app_info)
    mpls = b"MPLS0200" + struct.pack(">III", at, at + len(playlist), 0) + bytes(20) + app_info + playlist + block(bytes(2))
    info = block(bytes(2) + bytes([1, 1]) + struct.pack(">III", 0, 6_000_000, len(m2ts) // 192) + bytes(128) + bytes(2))
    sequence = block(bytes([0, 1]) + struct.pack(">IBB", 0, 1, 0) + struct.pack(">HIII", 0x1001, 0, start, start + seconds * 45000))
    coding = bytes([0x02, 0x62, 0x30]) + bytes(18)
    sound = bytes([0x81, 0x31]) + b"eng" + bytes(16)
    program = block(bytes([0, 1]) + struct.pack(">IHBB", 0, 0x100, 2, 0)
                    + struct.pack(">HB", 0x1011, len(coding)) + coding + struct.pack(">HB", 0x1100, len(sound)) + sound)
    cpi = seek_map(points)
    a = 40 + len(info)
    b = a + len(sequence)
    c = b + len(program)
    clpi = b"HDMV0200" + struct.pack(">IIIII", a, b, c, 0, 0) + bytes(12) + info + sequence + program + cpi
    objects = b"MOBJ0200" + struct.pack(">I", 0) + bytes(28) + block(bytes(4) + struct.pack(">H", 0))
    return {"BDMV/index.bdmv": index, "BDMV/MovieObject.bdmv": objects, "BDMV/PLAYLIST/00000.mpls": mpls, "BDMV/CLIPINF/00000.clpi": clpi,
            "BDMV/STREAM/00000.m2ts": m2ts}


@needs_bluray
def test_a_blu_ray_image_plays(tmp_path):
    iso = udf_image(tmp_path / "bd.iso", bluray_folder(stream_file(tmp_path / "f.m2ts", 190), 190), sectors=8192)
    result = pc.check(str(iso), opts(expect_seconds=190.0))
    assert result.ok, result.items
    assert [c["name"] for c in result.items][1] == "main title: opens"
    assert result.info["playlist"] == 0
    found = result.info["titles"][0]
    assert found["video"][0]["codec"] == "mpeg2video" and found["video"][0]["width"] == 128
    assert found["audio"][0]["codec"] == "ac3"


@needs_bluray
def test_a_title_under_3_minutes_is_opened_by_libbluray_itself(tmp_path):
    iso = udf_image(tmp_path / "bd.iso", bluray_folder(stream_file(tmp_path / "f.m2ts", 4), 4))
    result = pc.check(str(iso), opts(expect_seconds=4.0))
    assert result.ok, result.items
    assert by_name(result)["main title: libbluray opens it"]["ok"]
    assert result.info["titles"][0]["title"] == "BDMV/STREAM/00000.m2ts"


@needs_bluray
def test_avchd_that_libbluray_refuses_is_reported_and_its_streams_checked(tmp_path):
    """A broken index stands in for a refusal: the disc fails, and the stream file is still listed and played."""
    iso = udf_image(tmp_path / "avchd.iso", {"BDMV/index.bdmv": b"INDX0100",
                                             "BDMV/STREAM/00000.m2ts": stream_file(tmp_path / "f.m2ts", 4)}, last_anchor=False)
    result = pc.check(str(iso), opts())
    checks = by_name(result)
    assert not result.ok and result.info["kind"] == "avchd"
    assert not checks["main title: opens"]["ok"]
    assert "00000.m2ts" in checks["stream files listed"]["detail"]
    assert all(c["ok"] for n, c in checks.items() if n.startswith("BDMV/STREAM/00000.m2ts")), result.items


@pytest.mark.skipif(not has("demuxers", "dvdvideo"), reason="ffmpeg without the dvdvideo demuxer")
def test_a_dvd_that_libdvdread_cannot_open_fails(tmp_path):
    iso = udf_image(tmp_path / "dvd.iso", {"VIDEO_TS/VIDEO_TS.IFO": vmg(1)})
    result = pc.check(str(iso), opts())
    assert not result.ok and not by_name(result)["title 1: opens"]["ok"]


def test_only_the_known_harmless_bluray_line_is_left_out():
    known = "bluray.c:299: 00000.m2ts: no timestamp for SPN 0 (got 0). clip 27000000-35100000."
    assert pc.problems(known + "\n" + known + "\n") == ""
    bad = "bluray.c:299: 00000.m2ts: no timestamp for SPN 6092 (got 0). clip 27000000-35100000."
    assert pc.problems(f"{known}\n{bad}\n[h264] error while decoding MB 3 4") == f"{bad}\n[h264] error while decoding MB 3 4"


def test_the_avchd_block_in_the_index_is_not_a_fault():
    known = "index_parse.c:245: _parse_indx_extension(): unknown extension 4096.256"
    bad = "index_parse.c:245: _parse_indx_extension(): unknown extension 1.2"
    assert pc.problems(known) == ""
    assert pc.problems(f"{known}\n{bad}") == bad
