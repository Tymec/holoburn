"""Music on a CD with a picture: audio tracks at the hub, the picture as the last track (docs/specs/native-playback.md B1).

Pure functions, no FastAPI imports, nothing here burns. ffmpeg makes the audio tracks, `cut_picture_track` takes the
outer part of a full-disc CD image, and `write_toc` writes the track list that cdrdao (a separate program) burns:

    tracks 1..n   audio, whole 2352-byte sectors, at least 4 s each
    gap           1 s of silence on the last song, then 2 s of empty data sectors
    track n+1     the picture, Mode 1 data, followed by a 2 s post-gap

Image sector i is at disc address i, as on a plain data CD, so the picture stays where the engine drew it. The post-gap
comes after the image: the blank must hold the image plus 150 sectors (`cd_build.cd_usable_sectors` leaves that room).
"""

from __future__ import annotations

import math
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

try:
    from mixtape_media import AUDIO_TIMEOUT_S, Cancel, MediaCancelled, MediaError, _run_ffmpeg, probe
    from cd_build import ring_radius_mm
except ImportError:
    from app.mixtape_media import AUDIO_TIMEOUT_S, Cancel, MediaCancelled, MediaError, _run_ffmpeg, probe
    from app.cd_build import ring_radius_mm

AUDIO_SECTOR = 2352
DATA_SECTOR = 2048
SECTORS_PER_SECOND = 75
MIN_TRACK_SECTORS = 4 * SECTORS_PER_SECOND
MAX_SONGS = 98  # a CD has 99 tracks, one is the picture
SILENCE_SECTORS = SECTORS_PER_SECOND  # on the end of the last song
DATA_GAP_SECTORS = 2 * SECTORS_PER_SECOND  # before the picture
POST_GAP_SECTORS = 2 * SECTORS_PER_SECOND  # after the picture
GAP_SECTORS = SILENCE_SECTORS + DATA_GAP_SECTORS
WARN_ABOVE_SECTORS = 60 * 60 * SECTORS_PER_SECOND  # little picture is left above 60 minutes
CD_TEXT_BYTES = 3000  # one CD-TEXT language block holds about 3 kB of titles and names
PICTURE_TITLE = "Picture"


class AlbumError(MediaError):
    """The album can't go on this disc. The message is for the person using the app."""


@dataclass(frozen=True)
class Track:
    path: Path  # raw PCM, big-endian, whole sectors (what cdrdao reads from a file that is not .wav)
    sectors: int
    title: str
    artist: str = ""

    @property
    def minutes(self) -> float:
        return self.sectors / SECTORS_PER_SECOND / 60


# ───────────────────────── CD-1: songs, lengths, radii ─────────────────────────


def track_sectors(pcm_bytes: int) -> int:
    """The sectors a song of this many PCM bytes takes: rounded up to whole sectors, at least 4 seconds."""
    return max(MIN_TRACK_SECTORS, -(-int(pcm_bytes) // AUDIO_SECTOR))


def _check_count(n: int) -> None:
    if n < 1:
        raise AlbumError("Add at least one song.")
    if n > MAX_SONGS:
        raise AlbumError(f"A CD holds at most {MAX_SONGS} songs next to a picture ({n} were given).")


def convert_song(
    src: Path, dest: Path, *, info: Optional[dict[str, Any]] = None, source_name: Optional[str] = None,
    timeout: float = AUDIO_TIMEOUT_S, cancel: Cancel = None,
) -> Track:
    """One song as CD audio in `dest`: 44.1 kHz, 16-bit, stereo, padded with silence to the track's length."""
    info = info or probe(src)
    name = source_name or src.name
    if not info["has_audio"]:
        raise MediaError(f"{name} has no audio.")
    args = ["-i", str(src), "-map", f"0:{info['audio_index']}", "-vn", "-c:a", "pcm_s16be", "-ar", "44100", "-ac", "2"]
    _run_ffmpeg(args, dest, "s16be", timeout, cancel, info.get("duration_s") or 0, None)
    sectors = track_sectors(dest.stat().st_size)
    os.truncate(dest, sectors * AUDIO_SECTOR)  # growing a file fills it with zeros, which is silence
    tags = info.get("tags") or {}
    return Track(dest, sectors, tags.get("title") or Path(name).stem, tags.get("artist") or "")


def convert_songs(
    sources: Sequence[Path], out_dir: Path, *, names: Optional[Sequence[str]] = None, cancel: Cancel = None,
) -> list[Track]:
    """The songs as `trackNN.raw` in out_dir, in the given order. `names` are the original file names, if the sources
    were renamed. A failure or a cancel removes what was made."""
    _check_count(len(sources))
    out_dir.mkdir(parents=True, exist_ok=True)
    tracks: list[Track] = []
    try:
        for i, src in enumerate(sources):
            if cancel is not None and cancel():
                raise MediaCancelled("Cancelled.")
            name = names[i] if names else None
            tracks.append(convert_song(Path(src), out_dir / f"track{i + 1:02d}.raw", source_name=name, cancel=cancel))
    except BaseException:
        for t in tracks:
            t.path.unlink(missing_ok=True)
        raise
    return tracks


def picture_start_sector(tracks: Sequence[Track]) -> int:
    """The disc address where the picture track's data starts: the songs, 1 s of silence and the 2 s data gap."""
    return sum(t.sectors for t in tracks) + GAP_SECTORS


def plan_album(
    tracks: Sequence[Track], geo: dict[str, float], *,
    image_sectors: Optional[int] = None, capacity_sectors: Optional[int] = None,
) -> dict[str, Any]:
    """Where everything lands. `geo` is `media_kinds.cd_entry_geometry` of the preset, `image_sectors` the size of the
    full-disc image (left out: the preset's), `capacity_sectors` the blank's ATIP capacity if known. Raises AlbumError
    when the album doesn't leave room for a picture track."""
    _check_count(len(tracks))
    n = int(image_sectors or geo["sectors"])
    audio = sum(t.sectors for t in tracks)
    start = picture_start_sector(tracks)
    minutes = audio / SECTORS_PER_SECOND / 60
    if n - start < MIN_TRACK_SECTORS:
        most = max(0, n - GAP_SECTORS - MIN_TRACK_SECTORS) / SECTORS_PER_SECOND / 60
        raise AlbumError(
            f"This album is too long for the disc ({minutes:.1f} min, at most {math.floor(most * 10) / 10:.1f} min "
            "with a picture). Remove songs or use a longer CD."
        )
    if capacity_sectors and n + POST_GAP_SECTORS > capacity_sectors:
        raise AlbumError(
            f"The blank holds {capacity_sectors:,} sectors, the picture image and its gap need {n + POST_GAP_SECTORS:,}."
        )
    r0, r1 = float(geo["r0"]), float(geo["r1"])
    radius = ring_radius_mm(start, r0, r1, n)
    warnings = []
    if audio > WARN_ABOVE_SECTORS:
        warnings.append(f"Little picture is left: the music takes {minutes:.0f} minutes.")
    return {
        "tracks": [
            {"number": i, "title": t.title, "artist": t.artist, "sectors": t.sectors, "minutes": t.minutes}
            for i, t in enumerate(tracks, 1)
        ],
        "audio_sectors": audio,
        "minutes": minutes,
        "picture_start": start,
        "picture_sectors": n - start,
        "image_sectors": n,
        "disc_sectors": n + POST_GAP_SECTORS,
        "picture_from_mm": radius,
        "ring_width_mm": r1 - radius,
        "area_left": 1 - start / n,  # of the data ring: a CD's area grows evenly with the sector number
        "warnings": warnings,
    }


# ───────────────────────── CD-2: picture track and TOC ─────────────────────────


def cut_picture_track(image: Path, out: Path, start_sector: int, *, cancel: Cancel = None, chunk_sectors: int = 512) -> int:
    """Copy the full-disc image (2048-byte sectors) from start_sector to its end into `out`, a piece at a time.
    Returns the sectors written. The post-gap is not in the file: write_toc asks cdrdao for it."""
    size = image.stat().st_size
    if size % DATA_SECTOR:
        raise MediaError("The CD image is not a whole number of 2048-byte sectors.")
    count = size // DATA_SECTOR - int(start_sector)
    if start_sector < 0 or count < MIN_TRACK_SECTORS:
        raise AlbumError("The CD image has no room for a picture track after the music.")
    part = out.with_name(out.name + ".part")
    try:
        with open(image, "rb") as src, open(part, "wb") as dst:
            src.seek(int(start_sector) * DATA_SECTOR)
            left = count * DATA_SECTOR
            while left:
                if cancel is not None and cancel():
                    raise MediaCancelled("Cancelled.")
                data = src.read(min(left, chunk_sectors * DATA_SECTOR))
                if not data:
                    raise MediaError("The CD image ended too early.")
                dst.write(data)
                left -= len(data)
        os.replace(part, out)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return count


_PLAIN = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "..."})


def cd_text_bytes(text: str) -> bytes:
    """CD-TEXT as players read it, ISO 8859-1. Other letters lose their accents, the rest becomes '?'."""
    out = []
    for ch in unicodedata.normalize("NFC", str(text or "")).translate(_PLAIN):
        if unicodedata.category(ch).startswith("C") or ch.isspace():
            ch = " "
        if ord(ch) > 0xFF:
            ch = "".join(c for c in unicodedata.normalize("NFKD", ch) if ord(c) < 0x80) or "?"
        out.append(ch)
    return " ".join("".join(out).split()).encode("latin-1")


def toc_string(data: bytes) -> str:
    """A quoted TOC string. Quotes, backslashes and anything past ASCII are written as octal bytes."""
    return '"' + "".join(chr(b) if 32 <= b < 127 and b not in (34, 92) else f"\\{b:03o}" for b in data) + '"'


def _msf(sectors: int) -> str:
    m, rest = divmod(int(sectors), 60 * SECTORS_PER_SECOND)
    return "{:02d}:{:02d}:{:02d}".format(m, *divmod(rest, SECTORS_PER_SECOND))


def _text_blocks(tracks: Sequence[Track], album: str, album_artist: str) -> list[list[str]]:
    """The CD_TEXT lines of the disc, each song and the picture, in that order. cdrdao wants a field on every track or
    on none, and the strings are cut to the same length when they would not fit."""
    artists = [t.artist for t in tracks]
    album_artist = album_artist or (artists[0] if len(set(artists)) == 1 else "Various Artists" if any(artists) else "")
    rows = [(album or "Album", album_artist)]
    rows += [(t.title, t.artist or album_artist) for t in tracks]
    rows.append((PICTURE_TITLE, album_artist))
    fields = [("TITLE", [cd_text_bytes(r[0]) for r in rows])]
    if any(cd_text_bytes(r[1]) for r in rows):
        fields.append(("PERFORMER", [cd_text_bytes(r[1]) or b"Unknown" for r in rows]))
    longest = 160
    while longest > 1 and sum(len(v[:longest]) + 1 for _, values in fields for v in values) > CD_TEXT_BYTES:
        longest -= 1
    blocks = []
    for i in range(len(rows)):
        lines = ["CD_TEXT {"]
        if i == 0:
            lines.append("  LANGUAGE_MAP { 0 : EN }")
        lines.append("  LANGUAGE 0 {")
        lines += [f"    {key} {toc_string(values[i][:longest])}" for key, values in fields]
        lines += ["  }", "}"]
        blocks.append(lines)
    return blocks


def write_toc(toc: Path, tracks: Sequence[Track], picture: Path, *, album: str = "", artist: str = "") -> str:
    """Write the cdrdao TOC file for the songs and the cut picture track, and return its text. Files are named by
    their full path."""
    _check_count(len(tracks))

    def file_name(path: Path) -> str:
        return toc_string(os.fsencode(os.path.abspath(path)))

    blocks = _text_blocks(tracks, album, artist)
    lines = ["CD_ROM", "", *blocks[0]]
    for i, t in enumerate(tracks):
        lines += ["", "TRACK AUDIO", *blocks[i + 1], f"FILE {file_name(t.path)} 0"]
    lines.append(f"SILENCE {_msf(SILENCE_SECTORS)}")  # belongs to the last song
    lines += [
        "", "TRACK MODE1", *blocks[-1],
        f"ZERO {_msf(DATA_GAP_SECTORS)}",
        "START",  # everything above is the pre-gap
        f"DATAFILE {file_name(picture)}",
        f"ZERO {_msf(POST_GAP_SECTORS)}",
    ]
    text = "\n".join(lines) + "\n"
    toc.write_text(text, encoding="ascii")
    return text
