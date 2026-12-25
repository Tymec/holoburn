#!/usr/bin/env python3
"""Check a disc image or a drive the way player software opens it. Strictly read-only.

    python3 -I play_check.py /path/disc.iso            # kind is found by looking at the disc
    python3 -I play_check.py /dev/sr0 --kind dvd --json

Kinds: bdmv and avchd (ffmpeg's bluray: protocol, so libbluray), dvd (ffmpeg's dvdvideo demuxer, so libdvdnav and
libdvdread) and data (our own ISO 9660 / Joliet reader, every file hashed). Exit code: 0 all passed, 1 something
failed, 2 wrong use.

Read-only: every open here is O_RDONLY, ffmpeg only reads the input and writes to "-f null -", and nothing ejects,
loads or sends an ioctl. Linux closes an open tray when a drive is opened the normal way, so a drive is first read with
O_NONBLOCK (which never moves the tray) and nothing else opens it when that fails. Libraries behind ffmpeg
(libdvdcss, libaacs, when installed) may send their own read commands to a drive.

Standard library only and no app imports, so the file can be copied into a running container.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import stat
import struct
import subprocess
import sys
import time

SECTOR = 2048
CHUNK = 1024 * 1024
MAX_DIR = 64 * 1024 * 1024  # a folder larger than this is taken as damage
MAX_ENTRIES = 100_000
KINDS = ("bdmv", "avchd", "dvd", "data")
FFMPEG_MIN_TITLE_S = 180  # libavformat/bluray.c: MIN_PLAYLIST_LENGTH
# run in its own process, so that a crash in the library is only a failed check
OPEN_PLAYLIST = """
import ctypes, ctypes.util, sys
lib = ctypes.CDLL(ctypes.util.find_library("bluray") or "libbluray.so.2")
lib.bd_open.restype = ctypes.c_void_p
lib.bd_open.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
lib.bd_get_titles.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint32]
lib.bd_select_playlist.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
lib.bd_read.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
bd = lib.bd_open(sys.argv[1].encode(), None)
if not bd:
    sys.exit("libbluray cannot open the disc")
if lib.bd_get_titles(bd, 0, 0) < 1:
    sys.exit("libbluray finds no title")
if not lib.bd_select_playlist(bd, int(sys.argv[2])):
    sys.exit("libbluray cannot select the playlist")
if lib.bd_read(bd, ctypes.create_string_buffer(6144), 6144) <= 0:
    sys.exit("libbluray cannot read the title")
"""


class CheckError(Exception):
    """A check could not be done. The message says why."""


class TimedOut(CheckError):
    pass


class Checks:
    def __init__(self, total_timeout):
        self.deadline = time.monotonic() + total_timeout
        self.items = []
        self.info = {}

    def add(self, name, ok, detail=""):
        self.items.append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    def left(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimedOut("the total time limit was reached")
        return left

    @property
    def ok(self):
        return bool(self.items) and all(c["ok"] for c in self.items)


# ───────────────────────── reading ─────────────────────────


class Source:
    """The image or drive, opened for reading only. O_NONBLOCK keeps a drive's tray where it is."""

    def __init__(self, path, checks):
        mode = os.stat(path).st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISBLK(mode)):
            raise CheckError("not a disc image or a block device")
        self.block = stat.S_ISBLK(mode)
        self.path, self.checks = path, checks
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)

    def close(self):
        os.close(self.fd)

    def read(self, offset, size):
        out = bytearray()
        while len(out) < size:
            self.checks.left()
            part = os.pread(self.fd, size - len(out), offset + len(out))
            if not part:
                raise CheckError(f"the disc ends at byte {offset + len(out):,}, {size - len(out):,} bytes too early")
            out += part
        return bytes(out)

    def sector(self, lba, count=1):
        return self.read(lba * SECTOR, count * SECTOR)


class Entry:
    def __init__(self, extents, size, inline=None):
        self.extents, self.size, self.inline = extents, size, inline  # [(byte offset or None for a hole, bytes)]

    def chunks(self, source):
        if self.inline is not None:
            yield self.inline
            return
        left = self.size
        for offset, length in self.extents:
            length, done = min(length, left), 0
            while done < length:
                n = min(CHUNK, length - done)
                yield bytes(n) if offset is None else source.read(offset + done, n)
                done += n
            left -= length
        if left:
            raise CheckError(f"the extents are {left:,} bytes shorter than the file")

    def data(self, source, limit=MAX_DIR):
        if self.size > limit:
            raise CheckError(f"{self.size:,} bytes is too large to read here")
        return b"".join(self.chunks(source))


# ───────────────────────── ISO 9660 / Joliet ─────────────────────────


def iso_files(source):
    """{path: Entry} of the Joliet tree, or the plain ISO 9660 one. None when the disc has no ISO 9660."""
    primary = joliet = None
    for lba in range(16, 48):
        d = source.sector(lba)
        if d[1:6] != b"CD001" or d[0] == 255:
            break
        if d[0] == 1 and primary is None:
            primary = d
        elif d[0] == 2 and d[88:91] in (b"%/@", b"%/C", b"%/E"):
            joliet = d
    volume = joliet or primary
    if volume is None:
        return None
    files, seen = {}, set()
    root = volume[156:190]
    todo = [("", struct.unpack_from("<I", root, 2)[0], struct.unpack_from("<I", root, 10)[0])]
    while todo:
        folder, lba, size = todo.pop()
        if lba in seen:
            continue
        seen.add(lba)
        if size > MAX_DIR:
            raise CheckError(f"the folder '{folder or '/'}' claims {size:,} bytes")
        data = source.read(lba * SECTOR, size)
        at, more = 0, None  # more: the name of a file whose next extent follows
        while at < len(data):
            length = data[at]
            if not length:
                at = (at // SECTOR + 1) * SECTOR
                continue
            record = data[at:at + length]
            at += length
            if length < 34 or len(record) < length or 33 + record[32] > length:
                raise CheckError(f"a broken entry in the folder '{folder or '/'}'")
            raw = record[33:33 + record[32]]
            if raw in (b"\x00", b"\x01"):
                continue
            name = raw.decode("utf-16-be" if joliet else "latin-1", "replace").split(";")[0]
            if not joliet:
                name = name.rstrip(".")
            path = folder + name
            start = (struct.unpack_from("<I", record, 2)[0] + record[1]) * SECTOR  # byte 1: extended attribute blocks
            bytes_ = struct.unpack_from("<I", record, 10)[0]
            flags = record[25]
            if flags & 2:
                todo.append((path + "/", start // SECTOR, bytes_))
                continue
            if more == path:
                files[path].extents.append((start, bytes_))
                files[path].size += bytes_
            elif path in files:
                raise CheckError(f"'{path}' is there twice")
            else:
                files[path] = Entry([(start, bytes_)], bytes_)
            more = path if flags & 0x80 else None
            if len(files) > MAX_ENTRIES:
                raise CheckError("too many files")
        if more:
            raise CheckError(f"'{more}' says another extent follows, but none does")
    return files


# ───────────────────────── UDF (to find files; player libraries do the real check) ─────────────────────────


def udf_files(source):
    """{path: Entry} of a UDF volume, or None when there is none. Enough for UDF 1.02 to 2.60 as discs are written."""
    try:
        anchor = source.sector(256)
    except CheckError:
        return None
    if struct.unpack_from("<H", anchor)[0] != 2:
        return None
    length, first = struct.unpack_from("<II", anchor, 16)
    partitions, logical = {}, None
    for lba in range(first, first + min(length // SECTOR, 64)):
        d = source.sector(lba)
        ident = struct.unpack_from("<H", d)[0]
        if ident == 5:  # partition: number -> first sector
            partitions[struct.unpack_from("<H", d, 22)[0]] = struct.unpack_from("<I", d, 188)[0]
        elif ident == 6:
            logical = d
        elif ident == 8:
            break
    if logical is None or not partitions:
        raise CheckError("the UDF volume descriptors are incomplete")
    maps, at = [], 440  # per partition reference: ("real", start) or ("meta", [(start sector, sectors)])
    for _ in range(struct.unpack_from("<I", logical, 268)[0]):
        kind, size = logical[at], logical[at + 1]
        if kind == 1:
            maps.append(("real", partitions[struct.unpack_from("<H", logical, at + 4)[0]]))
        elif kind == 2 and b"*UDF Metadata Partition" in logical[at + 4:at + 36]:
            number = struct.unpack_from("<H", logical, at + 38)[0]
            maps.append(("meta", partitions[number], struct.unpack_from("<II", logical, at + 40)))
        else:
            raise CheckError("a kind of UDF partition this script does not read")
        at += size

    meta_runs = []

    def sector_of(block, ref):
        entry = maps[ref]
        if entry[0] == "real":
            return entry[1] + block
        for start, count in meta_runs:
            if block < count:
                return start + block
            block -= count
        raise CheckError("a UDF block outside the metadata")

    def file_entry(lba, ref):
        d = source.sector(lba)
        ident = struct.unpack_from("<H", d)[0]
        if ident not in (261, 266):
            raise CheckError(f"sector {lba} is not a UDF file entry")
        kind, flags = d[27], struct.unpack_from("<H", d, 34)[0]
        size = struct.unpack_from("<Q", d, 56)[0]
        head = 216 if ident == 266 else 176
        ea, ads = struct.unpack_from("<II", d, head - 8)
        body = d[head + ea:head + ea + ads]
        form = flags & 7
        if form == 3:
            return kind, Entry([], size, body[:size])
        if form not in (0, 1):
            raise CheckError("a kind of UDF allocation this script does not read")
        step, extents = (8, 16)[form], []
        for i in range(0, len(body) - step + 1, step):
            word, block = struct.unpack_from("<II", body, i)
            n, state = word & 0x3FFFFFFF, word >> 30
            if not n:
                break
            if state == 3:
                raise CheckError("a continued UDF allocation list, which this script does not read")
            where = struct.unpack_from("<H", body, i + 8)[0] if form == 1 else ref
            extents.append((None if state else sector_of(block, where) * SECTOR, n))
        return kind, Entry(extents, size)

    for ref, entry in enumerate(maps):
        if entry[0] != "meta":
            continue
        start, locations = entry[1], entry[2]
        for block in locations:  # the metadata file, then its mirror
            try:
                d = source.sector(start + block)
                if struct.unpack_from("<H", d)[0] != 266:
                    continue
                ea, ads = struct.unpack_from("<II", d, 208)
                for i in range(216 + ea, 216 + ea + ads, 8):
                    n, first_block = struct.unpack_from("<II", d, i)
                    meta_runs.append((start + first_block, (n & 0x3FFFFFFF) // SECTOR))
                break
            except CheckError:
                continue
        if not meta_runs:
            raise CheckError("the UDF metadata cannot be read")

    fsd_block, fsd_ref = struct.unpack_from("<IH", logical, 252)
    fsd = source.sector(sector_of(fsd_block, fsd_ref))
    if struct.unpack_from("<H", fsd)[0] != 256:
        raise CheckError("the UDF file set is missing")
    root_block, root_ref = struct.unpack_from("<IH", fsd, 404)
    files, seen = {}, set()
    todo = [("", root_block, root_ref)]
    while todo:
        folder, block, ref = todo.pop()
        lba = sector_of(block, ref)
        if lba in seen:
            continue
        seen.add(lba)
        data = file_entry(lba, ref)[1].data(source)
        at = 0
        while at + 38 <= len(data):
            if struct.unpack_from("<H", data, at)[0] != 257:
                break
            char, name_len = data[at + 18], data[at + 19]
            child, child_ref = struct.unpack_from("<IH", data, at + 24)
            use = struct.unpack_from("<H", data, at + 36)[0]
            raw = data[at + 38 + use:at + 38 + use + name_len]
            at += (38 + use + name_len + 3) // 4 * 4
            if char & 0x0C:  # deleted, or the parent
                continue
            name = raw[1:].decode("utf-16-be" if raw[:1] == b"\x10" else "latin-1", "replace")
            if char & 2:
                todo.append((folder + name + "/", child, child_ref))
            else:
                files[folder + name] = file_entry(sector_of(child, child_ref), child_ref)[1]
            if len(files) > MAX_ENTRIES:
                raise CheckError("too many files")
    return files


def disc_files(source):
    """(files, which file system): UDF first, as players do, else ISO 9660."""
    problem = None
    try:
        files = udf_files(source)
        if files is not None:
            return files, "UDF"
    except (CheckError, struct.error, IndexError, KeyError) as exc:
        if isinstance(exc, TimedOut):
            raise
        problem = exc
    files = iso_files(source)
    if files is None:
        raise CheckError(f"no UDF or ISO 9660 file system was read{f' ({problem})' if problem else ''}")
    return files, "ISO 9660"


def find(files, path):
    want = path.upper()
    return next((e for p, e in files.items() if p.upper() == want), None)


def detect(files, source):
    upper = {p.upper(): e for p, e in files.items()}
    index = upper.get("BDMV/INDEX.BDMV") or upper.get("BDMV/INDEX.BDM")
    if index is not None:
        head = next(index.chunks(source), b"")[:8]
        return "avchd" if head == b"INDX0100" or "BDMV/INDEX.BDM" in upper else "bdmv"
    return "dvd" if "VIDEO_TS/VIDEO_TS.IFO" in upper else "data"


# ───────────────────────── commands ─────────────────────────


def run(cmd, checks, timeout):
    """(return code, stdout, stderr). The whole process group is killed on a timeout."""
    limit = min(timeout, checks.left())
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as exc:
        raise CheckError(f"{cmd[0]} could not be started: {exc.strerror}") from None
    try:
        out, err = proc.communicate(timeout=limit)
    except BaseException as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:  # stuck in a drive read: nothing can stop that
            pass
        if isinstance(exc, subprocess.TimeoutExpired):
            raise TimedOut(f"{cmd[0]} took longer than {limit:.0f} seconds and was stopped") from None
        raise
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


# libbluray says this for every tsMuxeR disc: the first picture starts a few packets into the stream (after the stream
# tables), so there is no picture at packet 0 itself. The index is right and players start at that first picture.
# The second line is said for every AVCHD index: 0x1000/0x0100 is the block that marks a disc as AVCHD, and libbluray
# does not know it.
HARMLESS = re.compile(r"^(bluray\.c:\d+: \S+: no timestamp for SPN 0 \(got 0\)\. clip \d+-\d+\."
                      r"|index_parse\.c:\d+: _parse_indx_extension\(\): unknown extension 4096\.256)$")


def problems(err):
    """The error output without the lines known to be harmless."""
    return "\n".join(line for line in err.splitlines() if line.strip() and not HARMLESS.match(line.strip()))


def tail(text, lines=4):
    return " | ".join(text.strip().splitlines()[-lines:])[:600]


def probe(input_args, checks, opts):
    """{duration, video, audio} of what ffprobe opens."""
    code, out, err = run(["ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams", *input_args], checks,
                         opts.command_timeout)
    try:
        data = json.loads(out)
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    if code or not streams:
        raise CheckError(tail(err) or f"ffprobe found no streams (exit code {code})")
    video, audio = [], []
    for s in streams:
        if s.get("codec_type") == "video":
            video.append({"codec": s.get("codec_name"), "width": s.get("width"), "height": s.get("height"),
                          "frame_rate": s.get("avg_frame_rate") if s.get("avg_frame_rate") != "0/0" else s.get("r_frame_rate")})
        elif s.get("codec_type") == "audio":
            audio.append({"codec": s.get("codec_name"), "channels": s.get("channels"), "sample_rate": s.get("sample_rate")})
    try:
        duration = float(data.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        duration = 0.0
    return {"duration": duration, "video": video, "audio": audio}


def describe(found):
    video = ", ".join(f"{v['codec']} {v['width']}x{v['height']} {v['frame_rate']} fps" for v in found["video"]) or "no video"
    audio = ", ".join(f"{a['codec']} {a['channels']} ch" for a in found["audio"]) or "no audio"
    return f"{found['duration']:.1f} s, {video}; {audio}"


def decode(name, input_args, at, checks, opts):
    """Decode some seconds from `at`. Any error message is a failure, and so is decoding nothing."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-nostats", "-progress", "pipe:1"]
    if at > 0:
        cmd += ["-ss", f"{at:.3f}"]
    cmd += [*input_args, "-t", str(opts.seconds), "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"]
    try:
        code, out, err = run(cmd, checks, opts.command_timeout)
    except CheckError as exc:
        return checks.add(name, False, str(exc))
    values = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    frames = values.get("frame", "0").strip()
    micro = values.get("out_time_us", "0").strip()
    got = (frames.isdigit() and int(frames) > 0) or (micro.isdigit() and int(micro) > 0)
    err = problems(err)
    if code or err:
        return checks.add(name, False, tail(err) or f"exit code {code}")
    return checks.add(name, got, f"from {at:.1f} s" if got else f"nothing was decoded from {at:.1f} s")


def play(label, input_args, checks, opts, expect=None):
    """Open one title, then decode at the start, the middle and near the end."""
    try:
        found = probe(input_args, checks, opts)
    except CheckError as exc:
        checks.add(f"{label}: opens", False, str(exc))
        return False
    checks.info.setdefault("titles", []).append({"title": label, **found})
    checks.add(f"{label}: opens", bool(found["video"]) and found["duration"] > 0, describe(found))
    duration = found["duration"]
    if expect is not None:
        checks.add(f"{label}: duration", abs(duration - expect) <= opts.tolerance,
                   f"{duration:.1f} s, expected {expect:.1f} s")
    for where, at in (("start", 0.0), ("middle", max(0.0, (duration - opts.seconds) / 2)),
                      ("end", max(0.0, duration - opts.seconds - 1))):
        decode(f"{label}: decode {where}", input_args, at, checks, opts)
    return True


def main_playlist(source, files):
    """(number, seconds, clip names) of the longest playlist, or None."""
    best = None
    for path, entry in sorted(files.items()):
        name = path.upper()
        if not (name.startswith("BDMV/PLAYLIST/") and name.endswith((".MPLS", ".MPL")) and name[14:].split(".")[0].isdigit()):
            continue
        try:
            data = entry.data(source, 4 * 1024 * 1024)
            at = struct.unpack_from(">I", data, 8)[0]
            count = struct.unpack_from(">H", data, at + 6)[0]
            at, ticks, clips = at + 10, 0, []
            for _ in range(count):
                clips.append(data[at + 2:at + 7].decode("latin-1"))
                start, end = struct.unpack_from(">II", data, at + 14)  # 45 kHz
                ticks += max(0, end - start)
                at += 2 + struct.unpack_from(">H", data, at)[0]
        except TimedOut:
            raise
        except (CheckError, OSError, struct.error):
            continue  # libbluray will say what it thinks of the disc
        if best is None or ticks / 45000 > best[1]:
            best = int(name[14:].split(".")[0]), ticks / 45000, clips
    return best


def play_stream(path, files, source, checks, opts):
    """Decode one stream file on its own, as a byte range of the image."""
    entry = files[path]
    if len(entry.extents) != 1 or entry.extents[0][0] is None:
        checks.add(f"{path}: opens", False, "the file is in several pieces, so it cannot be read on its own here")
        return
    start = entry.extents[0][0]
    play(path, ["-i", f"subfile,,start,{start},end,{start + entry.size},,:{source.path}"], checks, opts)


def check_short(source, files, playlist, checks, opts):
    """A title under 3 minutes: ffmpeg's bluray: will not open it, players do. So libbluray opens it by itself."""
    number, seconds, clips = playlist
    name = "main title: libbluray opens it"
    try:
        code, _, err = run([sys.executable, "-I", "-c", OPEN_PLAYLIST, source.path, str(number)], checks, opts.command_timeout)
    except TimedOut:
        raise
    except CheckError as exc:
        code, err = 1, str(exc)
    checks.add(name, code == 0, f"playlist {number}, {seconds:.1f} s; under 3 minutes, so ffmpeg's bluray: skips it and "
               "the stream files are decoded directly" if code == 0 else tail(err) or f"exit code {code}")
    if opts.expect_seconds is not None:
        checks.add("main title: duration", abs(seconds - opts.expect_seconds) <= opts.tolerance,
                   f"{seconds:.1f} s, expected {opts.expect_seconds:.1f} s")
    upper = {p.upper(): p for p in files}
    for clip in dict.fromkeys(clips):
        path = upper.get(f"BDMV/STREAM/{clip}.M2TS") or upper.get(f"BDMV/STREAM/{clip}.MTS")
        if path is None:
            checks.add(f"stream {clip}", False, "named by the playlist but not on the disc")
        else:
            play_stream(path, files, source, checks, opts)


def check_bluray(source, files, kind, checks, opts):
    found = main_playlist(source, files)
    number = opts.playlist if opts.playlist is not None else found[0] if found else None
    checks.info["playlist"] = number
    if opts.playlist is None and found and found[1] < FFMPEG_MIN_TITLE_S:
        check_short(source, files, found, checks, opts)
        return
    args = (["-playlist", str(number)] if number is not None else []) + ["-i", f"bluray:{source.path}"]
    streams = sorted(p for p in files if p.upper().startswith("BDMV/STREAM/"))
    if play("main title", args, checks, opts, opts.expect_seconds):
        return
    if kind != "avchd":
        return
    # libbluray may refuse an AVCHD disc: say so and check the stream files by themselves
    if not checks.add("stream files listed", bool(streams),
                      "libbluray did not open this AVCHD disc; its streams: "
                      + ", ".join(f"{p} ({files[p].size:,} bytes)" for p in streams) if streams else "BDMV/STREAM is empty"):
        return
    for path in streams:
        play_stream(path, files, source, checks, opts)


def dvd_titles(source, files):
    ifo = find(files, "VIDEO_TS/VIDEO_TS.IFO")
    if ifo is None:
        raise CheckError("VIDEO_TS/VIDEO_TS.IFO is not on the disc")
    data = ifo.data(source)
    if data[:12] != b"DVDVIDEO-VMG":
        raise CheckError("VIDEO_TS.IFO is not a DVD-Video manager file")
    at = struct.unpack_from(">I", data, 0xC4)[0] * SECTOR
    count = struct.unpack_from(">H", data, at)[0]
    if not 1 <= count <= 99:
        raise CheckError(f"VIDEO_TS.IFO lists {count} titles")
    return count


def check_dvd(source, files, checks, opts):
    try:
        count = dvd_titles(source, files)
    except (CheckError, struct.error) as exc:
        if isinstance(exc, TimedOut):
            raise
        checks.add("title list", False, str(exc))
        return
    checks.add("title list", True, f"{count} title(s)")
    for n in range(1, count + 1):
        play(f"title {n}", ["-f", "dvdvideo", "-title", str(n), "-i", source.path], checks, opts)
    if opts.expect_seconds is not None:
        longest = max((t["duration"] for t in checks.info.get("titles", [])), default=0.0)
        checks.add("longest title: duration", abs(longest - opts.expect_seconds) <= opts.tolerance,
                   f"{longest:.1f} s, expected {opts.expect_seconds:.1f} s")


def check_data(source, checks, opts):
    files = iso_files(source)
    if files is None:
        checks.add("ISO 9660 file system", False, "none found")
        return
    checks.add("ISO 9660 file system", bool(files), f"{len(files)} file(s)")
    manifest = None
    if opts.manifest:
        with open(opts.manifest, "r", encoding="utf-8") as f:
            manifest = {p.lstrip("/"): str(h).lower() for p, h in json.load(f).items()}
    hashes, broken, total = {}, [], 0
    for path, entry in sorted(files.items()):
        digest = hashlib.sha256()
        try:
            for chunk in entry.chunks(source):
                digest.update(chunk)
        except TimedOut:
            raise
        except (CheckError, OSError) as exc:
            broken.append(f"{path}: {exc}")
            continue
        hashes[path] = digest.hexdigest()
        total += entry.size
    checks.info["hashes"] = hashes
    checks.add("every file is readable", not broken, "; ".join(broken[:10]) or f"{total:,} bytes")
    if manifest is None:
        return
    missing = sorted(set(manifest) - set(files))
    differ = sorted(p for p, h in manifest.items() if p in hashes and hashes[p] != h)
    checks.add("manifest: no file is missing", not missing, ", ".join(missing[:10]))
    checks.add("manifest: contents match", not differ, ", ".join(differ[:10]) or f"{len(manifest)} listed")
    checks.info["not_in_manifest"] = sorted(set(files) - set(manifest))


# ───────────────────────── main ─────────────────────────


def check(path, opts):
    """The Checks of one image or drive."""
    checks = Checks(opts.timeout)
    checks.info.update(path=path, kind=opts.kind)
    source = None
    try:
        source = Source(os.path.abspath(path), checks)
        try:
            source.sector(16)
        except (CheckError, OSError) as exc:
            if isinstance(exc, TimedOut):
                raise
            checks.add("disc is readable", False, f"{exc}. Nothing else was tried.")
            return checks
        checks.add("disc is readable", True)
        files = None
        if opts.kind != "data":
            try:
                files, system = disc_files(source)
                checks.info["file_system"] = system
                if opts.kind == "auto":
                    checks.info["kind"] = detect(files, source)
            except TimedOut:
                raise
            except (CheckError, OSError, struct.error, IndexError, KeyError) as exc:
                if opts.kind == "auto":
                    checks.add("file system", False, str(exc))
                    return checks
                checks.info["file_system_problem"] = str(exc)  # the player library still gets its try
        kind = checks.info["kind"]
        if opts.manifest and kind != "data":
            checks.add("manifest", False, f"only a data disc is compared with a manifest, and this is {kind}")
        if kind in ("bdmv", "avchd"):
            check_bluray(source, files or {}, kind, checks, opts)
        elif kind == "dvd":
            check_dvd(source, files or {}, checks, opts)
        else:
            check_data(source, checks, opts)
    except (CheckError, OSError, ValueError, AttributeError, struct.error, IndexError, KeyError) as exc:
        checks.add("check finished", False, str(exc) or type(exc).__name__)
    finally:
        if source is not None:
            source.close()
    return checks


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", help="a disc image or a drive such as /dev/sr0")
    ap.add_argument("--kind", choices=("auto", *KINDS), default="auto")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--seconds", type=float, default=5, help="how much to decode at each place (default 5)")
    ap.add_argument("--playlist", type=int, help="Blu-ray playlist number (default: the longest one on the disc)")
    ap.add_argument("--expect-seconds", type=float, help="the length the main (or longest) title should have")
    ap.add_argument("--tolerance", type=float, default=2, help="seconds the length may be off (default 2)")
    ap.add_argument("--manifest", help='data discs: JSON file {"path on the disc": "sha256"}')
    ap.add_argument("--timeout", type=float, default=3600, help="seconds for the whole check (default 3600)")
    ap.add_argument("--command-timeout", type=float, default=1800, help="seconds for one ffmpeg or ffprobe (default 1800)")
    opts = ap.parse_args(argv)
    if not os.path.exists(opts.path):
        ap.error(f"{opts.path} does not exist")
    if opts.manifest and not os.path.isfile(opts.manifest):
        ap.error(f"{opts.manifest} does not exist")
    result = check(opts.path, opts)
    if opts.json:
        print(json.dumps({"ok": result.ok, **result.info, "checks": result.items}, indent=2))
    else:
        print(f"{opts.path} ({result.info['kind']})")
        for c in result.items:
            print(f"  {'PASS' if c['ok'] else 'FAIL'}  {c['name']}" + (f"  ({c['detail']})" if c["detail"] else ""))
        print("ALL PASSED" if result.ok else "FAILED")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
