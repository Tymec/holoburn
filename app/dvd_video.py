"""A Mixtape that also plays in a stand-alone DVD player: VIDEO_TS plus a UDF 1.02 bridge. Design, sector map and
sources: docs/specs/dvd-player-mixtape.md.

ffmpeg encodes, dvdauthor (a separate GPL program) makes the VIDEO_TS files, and this module writes the UDF
structures. ISO 9660 + Joliet come from mixtape.py; both file systems point at the same data sectors.

Claimed sectors: the metadata at the start (ISO 9660, Joliet, UDF), the file data in its rings, the second UDF anchor
257 sectors before the end, and the disc ID. Every other sector keeps the hologram's bytes.
"""

from __future__ import annotations

import binascii
import os
import shutil
import struct
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from xml.sax.saxutils import quoteattr

try:
    import mixtape
    from mixtape import SECTOR_SIZE, MixtapeCancelled, MixtapeInputFile
except ImportError:  # run as a package
    from app import mixtape
    from app.mixtape import SECTOR_SIZE, MixtapeCancelled, MixtapeInputFile


class DvdVideoError(ValueError):
    """The DVD-Video part cannot be built from these files."""


TREE_REFUSED = "A disc for DVD players cannot hold a folder tree. Turn DVD player off, or remove the folder from the Mixtape."


Cancel = Optional[Callable[[], bool]]

# frame size, frame rate, the same as (num, den), frames in a GOP, ffmpeg -target
TV = {
    "pal": {"w": 720, "h": 576, "rate": "25", "fps": (25, 1), "gop": 15, "target": "pal-dvd"},
    "ntsc": {"w": 720, "h": 480, "rate": "30000/1001", "fps": (30000, 1001), "gop": 18, "target": "ntsc-dvd"},
}
ASPECTS = {"16:9": 16 / 9, "4:3": 4 / 3}
AC3_KBPS = (192, 256, 384, 448)
SAMPLE_RATE = 48000
MAX_CHAPTERS = 99  # programs in one DVD title
MAX_TITLES = 99
MAX_SECTORS = 2_400_000  # DVD-5 is about 2,298,000; dual layer, CD and BD were not tried
NOT_CONVERTED = (".mid", ".midi")  # ffmpeg cannot play them: they stay ordinary files
# Sizes before converting (docs/specs/dvd-player-mixtape.md): measured for songs over stills at AC-3 256 kbit/s.
MUSIC_BYTES_PER_SECOND = 71_000
VIDEO_OVERHEAD = 1.03  # on top of the picture and sound bitrates, for the DVD multiplex
SET_OVERHEAD_BYTES = 256 * 1024  # IFO and BUP files and the gaps between them
SONG_PAD_SECONDS = 0.61  # silence up to a whole GOP
VIDEO_TS_FILES = 12  # an upper bound on the files of a set, for the metadata estimate
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")  # in the Docker image with ffmpeg; draws far more scripts than Pillow's own

UDF_START = 257  # partition start: right after the anchor at sector 256
ISO_META_START = 66  # ISO 9660 / Joliet path tables and folders, between the UDF descriptors and sector 256
TAIL_RESERVE = 257  # the second anchor (total - 257), 240 untouched sectors and the 16 of the disc ID
ECC_SECTORS = 16
UDF_MAX_EXTENT = 0x3FFFF800  # one allocation descriptor: under 1 GiB, a whole number of sectors


def tools_available() -> bool:
    return all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "dvdauthor"))


# ───────────────────────── size before converting ─────────────────────────


def converts(path: Path) -> bool:
    """Whether this file goes into the DVD part (by its extension)."""
    return mixtape.categorize_filename(path.name) in ("Audio", "Video") and path.suffix.lower() not in NOT_CONVERTED


_SECONDS: dict[tuple[str, int, int], Optional[tuple[bool, float]]] = {}


def media_info(path: Path) -> Optional[tuple[bool, float]]:
    """(is a video, seconds) of an audio or video file, or None when ffprobe cannot read it. Cached."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _SECONDS:
        try:
            video, audio = _probe(path)
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                                 capture_output=True, text=True, check=False, timeout=60)
            _SECONDS[key] = (video, float(out.stdout.strip())) if video or audio else None
        except (DvdVideoError, OSError, ValueError, subprocess.SubprocessError):
            _SECONDS[key] = None
    return _SECONDS[key]


def estimate_bytes(media: list[tuple[bool, float]], video_kbps: int = 5000, ac3_kbps: int = 256) -> int:
    """About the size of VIDEO_TS for (is a video, seconds) entries. Exact only after converting."""
    if not media:
        return 0
    video_rate = (video_kbps + ac3_kbps) * 1000 / 8 * VIDEO_OVERHEAD
    total = sum(s * video_rate if video else (s + SONG_PAD_SECONDS) * MUSIC_BYTES_PER_SECOND for video, s in media)
    return int(total) + SET_OVERHEAD_BYTES


def estimate_meta_sectors(file_count: int) -> int:
    """An upper bound on the sectors in front of the first file: ISO 9660 and Joliet below the anchor at 256, then
    one sector per UDF file entry and two per folder. `file_count` is the files beside VIDEO_TS."""
    return UDF_START + 2 + 2 * 8 + file_count + VIDEO_TS_FILES + max(0, file_count // 20)


# ───────────────────────── encoding and authoring ─────────────────────────


def _stop_if(cancel: Cancel) -> None:
    if cancel is not None and cancel():
        raise MixtapeCancelled()


def _run(cmd: list[str], cancel: Cancel = None, env: Optional[dict[str, str]] = None, feed: Optional[Iterable[bytes]] = None,
         cwd: Optional[Path] = None) -> None:
    """Run a tool, optionally writing `feed` to its stdin. Cancel kills it."""
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if feed is not None else subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=err, env=env, cwd=cwd)
        try:
            if feed is not None:
                assert proc.stdin is not None
                try:
                    for chunk in feed:
                        _stop_if(cancel)
                        proc.stdin.write(chunk)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass  # the tool stopped: its exit code and message say why
            while True:
                try:
                    proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    _stop_if(cancel)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode:
            err.seek(max(0, err.seek(0, 2) - 2000))
            tail = err.read().decode("utf-8", "replace").strip().splitlines()[-4:]
            raise DvdVideoError(f"{Path(cmd[0]).name} failed: " + (" | ".join(tail) or f"exit code {proc.returncode}"))


def _probe(path: Path) -> tuple[bool, bool]:
    """(has a moving picture, has sound)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:stream_disposition=attached_pic", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=False,
    )
    if out.returncode:
        raise DvdVideoError(f"'{path.name}' cannot be read as audio or video.")
    rows = [line.split(",") for line in out.stdout.split()]
    video = any(r[0] == "video" and (len(r) < 2 or r[1] != "1") for r in rows)  # cover art is not a video
    return video, any(r[0] == "audio" for r in rows)


def _pcm(path: Path) -> Iterable[bytes]:
    """A file's sound as 48 kHz stereo 16-bit PCM."""
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-ac", "2", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    try:
        while chunk := proc.stdout.read(1 << 20):
            yield chunk
        if proc.wait():
            raise DvdVideoError(f"'{path.name}' cannot be decoded.")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()


def _still(path: Path, size: tuple[int, int], aspect: float, number: int, count: int, name: str) -> None:
    """The picture shown while a song plays: its number and name on a dark background."""
    from PIL import Image, ImageDraw, ImageFont

    w, h = round(size[1] * aspect), size[1]  # drawn with square pixels, then squeezed to the DVD frame
    img = Image.new("RGB", (w, h), (18, 22, 34))
    draw = ImageDraw.Draw(img)
    def font(px: int) -> Any:
        return ImageFont.truetype(str(FONT), px) if FONT.is_file() else ImageFont.load_default(size=px)

    big, small = font(h // 6), font(h // 16)
    draw.text((w / 2, h * 0.40), f"{number} / {count}", font=big, fill=(235, 235, 235), anchor="mm")
    text = name
    while len(text) > 1 and draw.textlength(text, font=small) > w * 0.8:  # inside the TV's safe area
        text = text[:-2] + "…"
    draw.text((w / 2, h * 0.62), text, font=small, fill=(170, 180, 200), anchor="mm")
    img.resize(size, Image.LANCZOS).save(path)


def _clock(seconds: float) -> str:
    return f"{int(seconds // 3600)}:{int(seconds // 60) % 60:02d}:{seconds % 60:06.3f}"


def _encode_music(songs: list[Path], names: list[str], work: Path, tv: str, aspect: str, ac3_kbps: int, cancel: Cancel,
                  emit: Callable[[str], None]) -> tuple[Path, list[float]]:
    """All songs as one stream over still pictures (no gap between them). Returns it and each song's start time."""
    t = TV[tv]
    # Each song is padded with silence to whole GOPs (under 0.61 s). A chapter needs a navigation pack, and ffmpeg
    # writes one only at a regular GOP start: a forced I frame closer than 0.4 s to the last one gets none.
    num, den = t["fps"]
    ends = [0]  # in frames
    for i, (song, name) in enumerate(zip(songs, names), 1):
        _stop_if(cancel)
        emit(f"[dvd] Reading song {i}/{len(songs)}: {name}")
        n = 0
        for chunk in _pcm(song):
            _stop_if(cancel)
            n += len(chunk)
        n //= 4
        if not n:
            raise DvdVideoError(f"'{name}' has no sound.")
        gop = t["gop"] * SAMPLE_RATE * den  # samples per GOP, times num
        ends.append(ends[-1] + (n * num + gop - 1) // gop * t["gop"])
    starts = [f * den / num for f in ends[:-1]]
    lengths = [b * SAMPLE_RATE * den // num - a * SAMPLE_RATE * den // num for a, b in zip(ends, ends[1:])]  # samples

    lines = ["ffconcat version 1.0"]
    for i, (song, n) in enumerate(zip(songs, lengths), 1):
        still = work / f"still{i:02d}.png"
        _still(still, (t["w"], t["h"]), ASPECTS[aspect], i, len(songs), Path(names[i - 1]).stem)
        lines += [f"file {still.name}", f"duration {n / SAMPLE_RATE:.6f}"]
    lines.append(f"file still{len(songs):02d}.png")
    (work / "stills.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def feed() -> Iterable[bytes]:
        for song, n in zip(songs, lengths):
            left = n * 4
            for chunk in _pcm(song):
                chunk = chunk[:left]
                left -= len(chunk)
                yield chunk
            while left > 0:
                yield bytes(min(left, 1 << 20))
                left -= min(left, 1 << 20)

    emit("[dvd] Encoding the music...")
    out = work / "music.mpg"
    total = ends[-1] * den / num
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "stills.txt"),
           "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "2", "-i", "pipe:0",
           "-map", "0:v:0", "-map", "1:a:0", "-vf", f"fps={t['rate']},setdar={aspect.replace(':', '/')},format=yuv420p",
           "-target", t["target"], "-aspect", aspect, "-q:v", "5", "-c:a", "ac3", "-b:a", f"{ac3_kbps}k",
           "-sc_threshold", "1000000000", "-t", f"{total:.6f}", "-threads", "2"]  # no extra I frames: regular GOPs
    _run(cmd + [str(out)], cancel, feed=feed())
    return out, starts


def _encode_video(src: Path, out: Path, tv: str, aspect: str, video_kbps: int, ac3_kbps: int, has_audio: bool, cancel: Cancel) -> None:
    t = TV[tv]
    dw, dh = round(t["h"] * ASPECTS[aspect] / 2) * 2, t["h"]
    vf = (f"scale=trunc(iw*sar/2)*2:ih,setsar=1,scale={dw}:{dh}:force_original_aspect_ratio=decrease,"
          f"pad={dw}:{dh}:(ow-iw)/2:(oh-ih)/2,scale={t['w']}:{t['h']},setdar={aspect.replace(':', '/')},format=yuv420p")
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src)]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo", "-shortest"]
    cmd += ["-map", "0:V:0", "-map", "0:a:0" if has_audio else "1:a:0", "-vf", vf,
            "-target", t["target"], "-aspect", aspect, "-b:v", f"{video_kbps}k", "-maxrate", "8000k",
            "-c:a", "ac3", "-b:a", f"{ac3_kbps}k", "-ac", "2", "-threads", "2", str(out)]
    _run(cmd, cancel)


def build_video_ts(
    sources: list[Path], work_dir: Path, *, tv: str = "pal", aspect: str = "16:9", ac3_kbps: int = 256,
    video_kbps: int = 5000, cancel: Cancel = None, log: Optional[Callable[[str], None]] = None,
    names: Optional[list[str]] = None,
) -> list[Path]:
    """Encode audio and video files and author VIDEO_TS in `work_dir` (empty; the caller removes it).

    All audio files become title 1, one chapter per song, in list order. Each video file becomes its own title after
    it. The disc starts playing by itself and plays the titles one after the other. Returns the VIDEO_TS files.
    `names` are the names to show for the sources (their own file names when None)."""
    emit = log or (lambda _m: None)
    if not tools_available():
        raise DvdVideoError("A DVD player disc needs ffmpeg and dvdauthor, and one of them is not installed.")
    if tv not in TV or aspect not in ASPECTS or ac3_kbps not in AC3_KBPS or not 500 <= video_kbps <= 8000:
        raise DvdVideoError("Unknown TV system, picture shape or bitrate.")
    work_dir.mkdir(parents=True, exist_ok=True)
    songs: list[Path] = []
    song_names: list[str] = []
    videos: list[tuple[Path, bool, str]] = []
    for src, name in zip(map(Path, sources), names or [Path(s).name for s in sources]):
        _stop_if(cancel)
        video, audio = _probe(src.resolve())
        if video:
            videos.append((src.resolve(), audio, name))
        elif audio:
            songs.append(src.resolve())
            song_names.append(name)
        else:
            raise DvdVideoError(f"'{name}' is neither audio nor video.")
    if not songs and not videos:
        raise DvdVideoError("Add at least one audio or video file.")
    if len(songs) > MAX_CHAPTERS or len(videos) + bool(songs) > MAX_TITLES:
        raise DvdVideoError(f"A DVD holds at most {MAX_CHAPTERS} songs in a title and {MAX_TITLES} titles.")

    titles: list[tuple[Path, str]] = []  # (MPEG file, chapter list)
    if songs:
        out, starts = _encode_music(songs, song_names, work_dir, tv, aspect, ac3_kbps, cancel, emit)
        titles.append((out, ",".join(_clock(s) for s in starts)))
    for i, (src, audio, name) in enumerate(videos, 1):
        emit(f"[dvd] Encoding video {i}/{len(videos)}: {name}")
        out = work_dir / f"video{i:02d}.mpg"
        _encode_video(src, out, tv, aspect, video_kbps, ac3_kbps, audio, cancel)
        titles.append((out, "0"))

    pgcs = []
    for n, (mpg, chapters) in enumerate(titles, 1):
        post = f"jump title {n + 1};" if n < len(titles) else "exit;"
        pgcs.append(f'<pgc><vob file={quoteattr(mpg.name)} chapters={quoteattr(chapters)}/><post>{post}</post></pgc>')
    wide = ' widescreen="nopanscan"' if aspect == "16:9" else ""
    (work_dir / "dvd.xml").write_text(
        f'<dvdauthor dest="dvd"><vmgm/><titleset><titles><video format="{tv}" aspect="{aspect}"{wide}/>'
        f'{"".join(pgcs)}</titles></titleset></dvdauthor>\n', encoding="utf-8")
    emit("[dvd] Authoring VIDEO_TS...")
    _run(["dvdauthor", "-x", "dvd.xml"], cancel, env={**os.environ, "VIDEO_FORMAT": tv.upper()}, cwd=work_dir)
    files = sorted((work_dir / "dvd" / "VIDEO_TS").glob("*"))
    if not files:
        raise DvdVideoError("dvdauthor made no VIDEO_TS files.")
    for mpg, _ in titles:
        mpg.unlink()  # the VOBs hold it now
    _stop_if(cancel)
    return files


# ───────────────────────── where the VIDEO_TS files go ─────────────────────────


def video_ts_offsets(files: list[Path]) -> tuple[list[tuple[Path, int]], int]:
    """Each VIDEO_TS file with its sector offset from VIDEO_TS.IFO, and the sectors the set takes.

    The IFOs hold sector pointers (menu VOB, title VOB, BUP, start of each title set), so the files must lie exactly
    there. dvdauthor leaves small gaps in them that keep an IFO and its BUP in different ECC blocks."""
    by_name = {f.name.upper(): f for f in files}

    def secs(name: str) -> int:
        return (by_name[name].stat().st_size + SECTOR_SIZE - 1) // SECTOR_SIZE

    def field(data: bytes, off: int) -> int:
        return int.from_bytes(data[off:off + 4], "big")

    out: list[tuple[Path, int]] = []
    end = 0

    def put(name: str, off: int) -> None:
        nonlocal end
        if off < end:
            raise DvdVideoError(f"The VIDEO_TS files overlap at {name}: the IFOs do not match the files.")
        out.append((by_name[name], off))
        end = off + secs(name)

    def title_set(prefix: str, base: int, ifo_name: str, data: bytes, title_vobs_at: Optional[int]) -> None:
        put(f"{ifo_name}.IFO", base)
        menu = f"{prefix}.VOB" if prefix == "VIDEO_TS" else f"{prefix}_0.VOB"
        if menu in by_name:
            put(menu, base + field(data, 0xC0))
        if title_vobs_at is not None:
            at = base + field(data, title_vobs_at)
            for i in range(1, 10):
                if f"{prefix}_{i}.VOB" not in by_name:
                    break
                put(f"{prefix}_{i}.VOB", at)
                at = end
        put(f"{ifo_name}.BUP", base + field(data, 0x0C) - secs(f"{ifo_name}.BUP") + 1)

    try:
        vmg = by_name["VIDEO_TS.IFO"].read_bytes()
        title_set("VIDEO_TS", 0, "VIDEO_TS", vmg, None)
        table = field(vmg, 0xC4) * SECTOR_SIZE  # TT_SRPT: every title with its title set's start sector
        starts: dict[int, int] = {}
        for i in range(int.from_bytes(vmg[table:table + 2], "big")):
            entry = vmg[table + 8 + 12 * i:table + 20 + 12 * i]
            starts[entry[6]] = field(entry, 8)
        for n, base in sorted(starts.items()):
            data = by_name[f"VTS_{n:02d}_0.IFO"].read_bytes()
            title_set(f"VTS_{n:02d}", base, f"VTS_{n:02d}_0", data, 0xC4)
    except KeyError as exc:
        raise DvdVideoError(f"VIDEO_TS is missing {exc.args[0]}.") from None
    if len(out) != len(by_name):
        raise DvdVideoError("VIDEO_TS holds files the IFOs do not name.")
    return out, end


# ───────────────────────── UDF 1.02 (ECMA-167, OSTA UDF 1.02) ─────────────────────────


def _tag(ident: int, location: int, body: bytes, version: int = 2) -> bytes:
    """A descriptor: the 16-byte tag (checksum, CRC, its own block number) in front of `body`."""
    head = bytearray(struct.pack("<HHBBHHHI", ident, version, 0, 0, 1, binascii.crc_hqx(body, 0), len(body), location))
    head[4] = sum(head) & 0xFF
    return bytes(head) + body


def _sector(data: bytes) -> bytes:
    return data.ljust(SECTOR_SIZE, b"\x00")


def _chars(text: str) -> bytes:
    """OSTA compressed unicode."""
    try:
        return b"\x08" + text.encode("latin-1")
    except UnicodeEncodeError:
        return b"\x10" + text.encode("utf-16-be")


def _dstring(text: str, size: int) -> bytes:
    raw = _chars(text) if text else b""
    if len(raw) > size - 1:
        raw = raw[: size - 1 - ((size - 2) % 2 if raw[0] == 16 else 0)]
    return raw.ljust(size - 1, b"\x00") + bytes([len(raw)])


_CHARSPEC = (b"\x00" + b"OSTA Compressed Unicode").ljust(64, b"\x00")


def _regid(ident: str, suffix: bytes = b"") -> bytes:
    return b"\x00" + ident.encode("ascii").ljust(23, b"\x00") + suffix.ljust(8, b"\x00")


_APP = _regid("*HoloBurn")
_DOMAIN = _regid("*OSTA UDF Compliant", struct.pack("<H", 0x0102))
_LV_INFO = _regid("*UDF LV Info", struct.pack("<H", 0x0102))


def _timestamp(dt: datetime) -> bytes:
    return struct.pack("<HhBBBBBBBB", 0x1000, dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, 0, 0, 0)


def _extent(length: int, location: int) -> bytes:
    return struct.pack("<II", length, location)


def _long_ad(length: int, block: int, unique_id: int = 0) -> bytes:
    return struct.pack("<IIH", length, block, 0) + struct.pack("<HI", 0, unique_id)


def _file_entry(block: int, directory: bool, size: int, data_block: int, unique_id: int, links: int, dt: datetime) -> bytes:
    ads = b""
    left, at = size, data_block
    while left > 0:
        n = min(left, UDF_MAX_EXTENT)
        ads += struct.pack("<II", n, at)
        left -= n
        at += n // SECTOR_SIZE
    if len(ads) > SECTOR_SIZE - 176:
        raise DvdVideoError("A file is too large for UDF here.")
    stamp = _timestamp(dt)
    icb = struct.pack("<IHHHBB6sH", 0, 4, 0, 1, 0, 4 if directory else 5, bytes(6), 0)  # flags 0: short_ad
    body = (
        icb + struct.pack("<IIIHBBIQQ", 0xFFFFFFFF, 0xFFFFFFFF, 0x14A5, links, 0, 0, 0, size, (size + SECTOR_SIZE - 1) // SECTOR_SIZE)
        + stamp * 3 + struct.pack("<I", 1) + bytes(16) + _APP + struct.pack("<QII", unique_id, 0, len(ads)) + ads
    )
    return _sector(_tag(261, block, body))


def _fid_length(name: str) -> int:
    return (38 + (len(_chars(name)) if name else 0) + 3) // 4 * 4


def _fid(at_block: int, icb_block: int, unique_id: int, name: str, directory: bool, parent: bool = False) -> bytes:
    raw = _chars(name) if name else b""
    if len(raw) > 255:
        raise DvdVideoError(f"The name '{name}' is too long.")
    flags = (0x02 if directory else 0) | (0x08 if parent else 0)
    body = struct.pack("<HBB", 1, flags, len(raw)) + _long_ad(SECTOR_SIZE, icb_block, unique_id) + struct.pack("<H", 0) + raw
    body = body.ljust(_fid_length(name) - 16, b"\x00")
    return _tag(257, at_block, body)


def udf_blocks(
    folders: dict[str, list[tuple[str, int, int]]], total_sectors: int, label: str, now: datetime
) -> tuple[dict[int, bytes], int]:
    """Every UDF sector (absolute LBA → 2048 bytes) for root folders of (name, bytes, first data LBA), and the first
    LBA after the UDF structures at the start of the disc."""
    dt = now.astimezone(timezone.utc)
    names = sorted(folders)

    def dir_bytes(entries: list[str]) -> int:
        return _fid_length("") + sum(_fid_length(n) for n in entries)

    # Block numbers, relative to the partition: FSD, terminator, the folders' entries and data, then the files'.
    cursor = 2
    dirs: dict[str, tuple[int, int, int]] = {}  # name ("" is the root) → (entry block, data block, data bytes)
    for name, entries in [("", names)] + [(n, [f[0] for f in folders[n]]) for n in names]:
        size = dir_bytes(entries)
        dirs[name] = (cursor, cursor + 1, size)
        cursor += 1 + (size + SECTOR_SIZE - 1) // SECTOR_SIZE
    files: dict[tuple[str, str], int] = {}
    for d in names:
        for f in folders[d]:
            files[(d, f[0])] = cursor
            cursor += 1
    udf_end = UDF_START + cursor
    part_len = total_sectors - 2 * UDF_START  # up to the second anchor
    ids = {key: 16 + i for i, key in enumerate([n for n in names] + list(files))}  # the root is 0

    out: dict[int, bytes] = {}

    def part(block: int, data: bytes) -> None:
        for i in range(0, len(data), SECTOR_SIZE):
            out[UDF_START + block + i // SECTOR_SIZE] = _sector(data[i:i + SECTOR_SIZE])

    stamp = _timestamp(dt)
    fsd = (stamp + struct.pack("<HHIIII", 3, 3, 1, 1, 0, 0) + _CHARSPEC + _dstring(label, 128) + _CHARSPEC
           + _dstring(label, 32) + bytes(64) + _long_ad(SECTOR_SIZE, dirs[""][0]) + _DOMAIN + bytes(64))
    part(0, _tag(256, 0, fsd))
    part(1, _tag(8, 1, bytes(496)))

    def directory(name: str, parent: str, entries: list[tuple[str, int, int, bool]]) -> None:
        fe_block, data_block, size = dirs[name]
        unique = ids.get(name, 0)
        blob = bytearray()
        blob += _fid(data_block, dirs[parent][0], ids.get(parent, 0), "", True, parent=True)
        for child, block, uid, is_dir in entries:
            blob += _fid(data_block + len(blob) // SECTOR_SIZE, block, uid, child, is_dir)
        assert len(blob) == size
        links = 1 + sum(1 for e in entries if e[3])
        part(fe_block, _file_entry(fe_block, True, size, data_block, unique, links, dt))
        part(data_block, bytes(blob))

    directory("", "", [(n, dirs[n][0], ids[n], True) for n in names])
    for d in names:
        directory(d, "", [(f[0], files[(d, f[0])], ids[(d, f[0])], False) for f in folders[d]])
        for name, size, lba in folders[d]:
            data_block = lba - UDF_START if size else 0
            if size and not 0 <= data_block < data_block + (size + SECTOR_SIZE - 1) // SECTOR_SIZE <= part_len:
                raise DvdVideoError(f"'{name}' lies outside the UDF partition ({lba}, {size}, {part_len}).")
            block = files[(d, name)]
            part(block, _file_entry(block, False, size, data_block, ids[(d, name)], 1, dt))

    # Volume recognition: after the ISO 9660 descriptors at 16..18.
    for lba, ident in ((19, b"BEA01"), (20, b"NSR02"), (21, b"TEA01")):
        out[lba] = _sector(b"\x00" + ident + b"\x01")

    set_id = f"{int(dt.timestamp()) & 0xFFFFFFFF:08X}00000000 {label}"
    for seq_start in (32, 48):  # the main volume descriptor sequence and its reserve copy
        pvd = (struct.pack("<II", 0, 0) + _dstring(label, 32) + struct.pack("<HHHHII", 1, 1, 2, 2, 1, 1) + _dstring(set_id, 128)
               + _CHARSPEC + _CHARSPEC + bytes(16) + _APP + stamp + _APP + bytes(64) + struct.pack("<IH", 0, 0) + bytes(22))
        iuvd = (struct.pack("<I", 1) + _LV_INFO + _CHARSPEC + _dstring(label, 128) + bytes(108) + _APP + bytes(128))
        pd = (struct.pack("<IHH", 2, 1, 0) + _regid("+NSR02") + bytes(128) + struct.pack("<III", 1, UDF_START, part_len)
              + _APP + bytes(128) + bytes(156))
        lvd = (struct.pack("<I", 3) + _CHARSPEC + _dstring(label, 128) + struct.pack("<I", SECTOR_SIZE) + _DOMAIN
               + _long_ad(2 * SECTOR_SIZE, 0) + struct.pack("<II", 6, 1) + _APP + bytes(128) + _extent(2 * SECTOR_SIZE, 64)
               + struct.pack("<BBHH", 1, 6, 1, 0))
        usd = struct.pack("<II", 4, 0)
        for i, (ident, body) in enumerate(((1, pvd), (4, iuvd), (5, pd), (6, lvd), (7, usd), (8, bytes(496)))):
            out[seq_start + i] = _sector(_tag(ident, seq_start + i, body))
        for i in range(6, 16):
            out[seq_start + i] = bytes(SECTOR_SIZE)

    impl = _APP + struct.pack("<IIHHH", len(files), len(dirs), 0x0102, 0x0102, 0x0102)
    lvid = (stamp + struct.pack("<I", 1) + bytes(8) + struct.pack("<Q", 16 + len(ids)) + bytes(24)
            + struct.pack("<II", 1, len(impl)) + struct.pack("<II", 0, part_len) + impl)
    out[64] = _sector(_tag(9, 64, lvid))
    out[65] = _sector(_tag(8, 65, bytes(496)))

    anchor = _extent(16 * SECTOR_SIZE, 32) + _extent(16 * SECTOR_SIZE, 48) + bytes(480)
    for lba in (256, total_sectors - 257):  # sector 256 and last sector - 256 (the last one holds the disc ID)
        out[lba] = _sector(_tag(2, lba, anchor))
    return out, udf_end


# ───────────────────────── plan and splice ─────────────────────────


def build_dvd_plan(
    video_ts: list[Path],
    inputs: list[MixtapeInputFile],
    total_sectors: int,
    volume_label: str = "HOLOBURN_MIXTAPE",
    zone: str = "outer",
    now_dt: Optional[datetime] = None,
    cluster_align: int = 1,
    reserve_tail_sectors: int = 0,
    outer_max_mb: float = 0.0,
    inner_max_mb: float = 0.0,
    middle_mm: Optional[float] = None,
    radii: Optional[tuple[float, float]] = None,
    hidden: bool = False,
    share: Optional[float] = None,
) -> dict[str, Any]:
    """mixtape.build_iso_filesystem_plan for a disc with VIDEO_TS. The set is one block on a 16-sector boundary: at
    the rim (zone outer or both) or at the hub (inner). `inputs` are other files (the originals, a guide), which may
    be empty and follow the ordinary ring rules. A middle ring and `hidden` files are refused, so `middle_mm`, `radii` (which
    every plan builder gets) and `share` are not used."""
    if cluster_align != 1 or total_sectors >= 6_000_000:
        raise DvdVideoError("A DVD player disc is for DVD sizes only.")
    if total_sectors < 4 * TAIL_RESERVE:
        raise DvdVideoError("The disc image is too small.")
    if any(i.path for i in inputs):  # the UDF file system built here holds root folders only
        raise DvdVideoError(TREE_REFUSED)
    now_dt = now_dt or datetime.now(timezone.utc)
    zone = mixtape.normalize_zone(zone)
    if zone == "middle":
        raise DvdVideoError(mixtape.DVD_PLAYER_MIDDLE_RING)
    if hidden:
        raise DvdVideoError(mixtape.DVD_PLAYER_HIDDEN)
    placed, size = video_ts_offsets(video_ts)
    ring = "inner" if zone == "inner" else "outer"

    limits = {"outer": mixtape.normalize_max_mb(outer_max_mb), "inner": mixtape.normalize_max_mb(inner_max_mb)}
    set_bytes = sum(p.stat().st_size for p, _ in placed)
    if limits[ring]:  # the set counts against its ring's limit
        left = limits[ring] - set_bytes / 1e6
        if left < 0:
            raise DvdVideoError(f"The DVD video is {set_bytes / 1e6:,.1f} MB, more than the {mixtape.RING_NAMES[ring]} limit.")
        limits[ring] = max(left, 1e-6)

    def make(start: int, meta_start: int, first_data: int, reserve: int, total: int = total_sectors) -> dict[str, Any]:
        video = [MixtapeInputFile("VIDEO_TS", p.name, source_path=p, fixed_lba=start + off) for p, off in placed]
        return mixtape.build_iso_filesystem_plan(
            list(inputs) + video, total, volume_label, zone, now_dt, 1, reserve, limits["outer"], limits["inner"],
            meta_start=meta_start, first_data_lba=first_data, extra_dirs=("AUDIO_TS", "VIDEO_TS"),
        )

    def folders_of(plan: dict[str, Any]) -> dict[str, list[tuple[str, int, int]]]:
        folders: dict[str, list[tuple[str, int, int]]] = {name: [] for name in plan["folders"]}
        for pf in plan["placed_files"]:
            folders[pf.folder].append((pf.joliet_display, pf.size, pf.extents[0][0]))
        for entries in folders.values():
            entries.sort()
        return folders

    too_big = DvdVideoError(f"The DVD video ({size * SECTOR_SIZE / 1e6:,.1f} MB) does not fit on the disc.")
    usable = total_sectors - TAIL_RESERVE
    if size > usable - UDF_START:
        raise too_big

    # Metadata sizes don't depend on where the files are or how big the disc is: one trial plan on a disc with room
    # to spare says where the metadata ends.
    trial_start = UDF_START * 2
    trial = make(trial_start, ISO_META_START, trial_start, TAIL_RESERVE, 4 * total_sectors)
    _, udf_end = udf_blocks(folders_of(trial), 4 * total_sectors, trial["volume_label"], now_dt)
    meta_start = ISO_META_START
    if trial["meta_sectors"] > 256:  # too many files for the room below the anchor: ISO metadata goes after UDF
        meta_start = udf_end
    iso_end = trial["meta_sectors"] - ISO_META_START + meta_start
    meta_end = max(udf_end, iso_end)

    if ring == "inner":
        start = (meta_end + ECC_SECTORS - 1) // ECC_SECTORS * ECC_SECTORS
        first_data, reserve = start + size, TAIL_RESERVE
    else:
        start = (usable - size) // ECC_SECTORS * ECC_SECTORS
        first_data, reserve = meta_end, total_sectors - start
    if start < meta_end or start + size > usable:
        raise too_big
    plan = make(start, meta_start, first_data, max(reserve, reserve_tail_sectors))

    blocks, _ = udf_blocks(folders_of(plan), total_sectors, plan["volume_label"], now_dt)
    second_anchor = total_sectors - 257
    head = bytearray(plan["meta_blob"].ljust(meta_end * SECTOR_SIZE, b"\x00"))
    for lba, blob in blocks.items():
        if lba != second_anchor:
            if lba * SECTOR_SIZE >= len(head):
                raise AssertionError("UDF sector outside the metadata area")
            head[lba * SECTOR_SIZE:(lba + 1) * SECTOR_SIZE] = blob

    extra = {second_anchor: blocks[second_anchor]}
    covered = {start + off + i for p, off in placed for i in range((p.stat().st_size + SECTOR_SIZE - 1) // SECTOR_SIZE)}
    for lba in range(start, start + size):  # the gaps inside VIDEO_TS are zeros, as in any authored disc
        if lba not in covered:
            extra[lba] = bytes(SECTOR_SIZE)

    bands = {b["zone"]: b for b in plan["bands"]}
    band = bands.get(ring)
    if band is None:
        band = bands[ring] = {"zone": ring, "lba_start": start, "lba_end": start + size - 1, "bytes": 0}
    band["lba_start"] = min(band["lba_start"], start)
    band["lba_end"] = max(band["lba_end"], start + size - 1)
    band["bytes"] += set_bytes
    ordered = [bands[r] for r in ("outer", "inner") if r in bands]
    holo = (bands["inner"]["lba_end"] + 1 if "inner" in bands else meta_end, bands["outer"]["lba_start"] - 1 if "outer" in bands else usable - 1)
    plan.update(
        meta_blob=bytes(head), meta_sectors=meta_end, extra_blocks=extra, bands=ordered,
        data_start_lba=ordered[0]["lba_start"], data_end_lba=ordered[0]["lba_end"], data_sectors=plan["data_sectors"] + size,
        holo_start_lba=holo[0], holo_end_lba=holo[1], free_bands=[{"lba_start": holo[0], "lba_end": holo[1]}],
    )
    return plan


def splice_dvd_mixtape_into_iso(
    iso_path: Path, video_ts: list[Path], inputs: list[MixtapeInputFile],
    check: Optional[Callable[[dict[str, Any], int], None]] = None, **options: Any
) -> dict[str, Any]:
    """mixtape.splice_mixtape_into_iso with VIDEO_TS and UDF. Same options (atomic, disc_id, zone, limits, ...).
    `check(plan, total_sectors)` gets the plan before anything is written and may raise."""
    started = time.monotonic()

    def build(**kwargs: Any) -> dict[str, Any]:
        plan = build_dvd_plan(video_ts, **kwargs)
        if check is not None:
            check(plan, kwargs["total_sectors"])
        return plan

    json_files = options.get("json_files")
    if json_files is not None:  # an atomic splice writes the JSON files before it returns
        options["json_files"] = lambda m: json_files({**m, "dvd_video": True})
    manifest = mixtape.splice_mixtape_into_iso(Path(iso_path), inputs, build_plan=build, **options)
    manifest["dvd_video"] = True
    log = options.get("log")
    if log:
        log(f"[dvd] DVD-Video disc image written in {time.monotonic() - started:.1f} s.")
    return manifest
