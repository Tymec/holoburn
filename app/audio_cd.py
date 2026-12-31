"""Music on a CD with a picture: audio tracks at the hub, the picture as the last track (docs/specs/native-playback.md B1).

Pure functions, no FastAPI imports, nothing here burns. ffmpeg makes the audio tracks, `cut_picture_track` takes the
outer part of a full-disc CD image, and `write_toc` writes the track list that cdrdao (a separate program) burns:

    tracks 1..n   audio, whole 2352-byte sectors, at least 4 s each
    gap           1 s of silence on the last song, then 2 s of empty data sectors
    track n+1     the picture, Mode 1 data, followed by a 2 s post-gap

Image sector i is at disc address i, as on a plain data CD, so the picture stays where the engine drew it. The post-gap
comes after the image: the blank must hold the image plus 150 sectors (`cd_build.cd_usable_sectors` leaves that room).

`check_songs` says before anything is built whether the staged files make such a disc.

`make_audio_cd` turns a finished CD output and its songs into such a disc: the output keeps its full-disc image, gets the
files above in `audio-cd/`, and `audio_cd` in its meta.json says so. `burn_files` checks them again right before a burn.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

try:
    from mixtape import categorize_filename
    from mixtape_media import AUDIO_TIMEOUT_S, Cancel, MediaCancelled, MediaError, _run_ffmpeg, probe
    from cd_build import ring_radius_mm
    from disc_id import new_id, read_id_from, stamp_iso, tail_state
except ImportError:
    from app.mixtape import categorize_filename
    from app.mixtape_media import AUDIO_TIMEOUT_S, Cancel, MediaCancelled, MediaError, _run_ffmpeg, probe
    from app.cd_build import ring_radius_mm
    from app.disc_id import new_id, read_id_from, stamp_iso, tail_state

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
MARKER = "audio_cd"  # the key in an output's meta.json
FOLDER = "audio-cd"  # inside the output: trackNN.raw, picture.bin, disc.toc
PICTURE_FILE = "picture.bin"
TOC_FILE = "disc.toc"
NOTE = "Very old CD players may play loud noise after the last song."
PRESET_PROBLEM = "A disc that plays in a CD player needs a CD preset (not DVD or Blu-ray)."
TOOLS_PROBLEM = "A disc that plays in a CD player needs ffmpeg, which this server does not have. Install it on the server that runs HoloBurn."
TREE_REFUSED = "A disc for CD players cannot hold a folder tree. Turn CD player off, or remove the folder from the Mixtape."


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
    emit: Optional[Callable[[str], None]] = None,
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
            if emit:
                emit(f"[audio-cd] Song {i + 1} of {len(sources)}: {name or Path(src).name}")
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


def tools_available() -> bool:
    return all(shutil.which(t) for t in ("ffmpeg", "ffprobe"))


_SONGS: dict[tuple[str, int, int], Optional[dict[str, Any]]] = {}  # (path, size, mtime) -> what check_songs needs
_SONGS_LOCK = threading.Lock()


def _song_info(path: Path, name: str) -> Optional[dict[str, Any]]:
    """{"seconds", "title", "artist", "album"} of a song, or None for a file that is no song. Cached."""
    if categorize_filename(name) != "Audio":
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    with _SONGS_LOCK:
        if key in _SONGS:
            return _SONGS[key]
    found = None
    try:
        info = probe(path)
        if info["has_audio"] and info.get("duration_s"):
            tags = info.get("tags") or {}
            found = {"seconds": float(info["duration_s"]), **{k: str(tags.get(k) or "") for k in ("title", "artist", "album")}}
    except MediaError:
        pass
    with _SONGS_LOCK:
        if len(_SONGS) > 2000:
            _SONGS.clear()
        _SONGS[key] = found
    return found


def _shared(values: Sequence[str]) -> str:
    """The value every song has, or ""."""
    return values[0] if values and len(set(values)) == 1 else ""


def check_songs(
    files: Sequence[tuple[str, Path]], geo: dict[str, float], *, image_sectors: int, capacity_sectors: Optional[int] = None,
) -> dict[str, Any]:
    """What these files (name, path) make as an audio CD, from the lengths in their headers: nothing is converted. "error"
    is why they can't be one (None when they can), "not_songs" names the files that have to go. The radii are None until
    the album fits. `album` and `artist` are "" when the songs' tags don't agree on one."""
    infos = [(name, path, _song_info(path, name)) for name, path in files]
    songs = [(name, path, info) for name, path, info in infos if info]
    not_songs = [name for name, _, info in infos if not info]
    tracks = [
        Track(path, track_sectors(math.ceil(info["seconds"] * 44100) * 4), info["title"] or Path(name).stem, info["artist"])
        for name, path, info in songs
    ]
    out: dict[str, Any] = {
        "tracks": [
            {"number": i, "title": t.title, "artist": t.artist, "minutes": t.minutes} for i, t in enumerate(tracks, 1)
        ],
        "track_count": len(tracks),
        "minutes": sum(t.minutes for t in tracks),
        "picture_from_mm": None, "ring_width_mm": None, "area_left": None,
        "album": _shared([info["album"] for _, _, info in songs]),
        "artist": _shared([t.artist for t in tracks]),
        "not_songs": not_songs,
        "warnings": [],
        "error": None,
    }
    try:
        if not_songs:
            shown = ", ".join(f"'{n}'" for n in not_songs[:10]) + (f" and {len(not_songs) - 10} more" if len(not_songs) > 10 else "")
            raise AlbumError(f"Only songs can go on a disc for CD players. Remove these files from the Mixtape, or turn CD player off: {shown}.")
        plan = plan_album(tracks, geo, image_sectors=image_sectors, capacity_sectors=capacity_sectors)
        out.update({k: plan[k] for k in ("picture_from_mm", "ring_width_mm", "area_left", "warnings")})
    except AlbumError as exc:
        out["error"] = str(exc)
    return out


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


_PLAIN = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...",
                        "Ł": "L", "ł": "l", "Đ": "D", "đ": "d"})  # letters NFKD does not take apart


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


# ───────────────────────── CD-3: a finished output, and its burn ─────────────────────────


def marker_of(meta: Any) -> Optional[dict[str, Any]]:
    """The `audio_cd` part of an output's meta.json, or None for any other output."""
    found = meta.get(MARKER) if isinstance(meta, dict) else None
    return found if isinstance(found, dict) else None


def _write_atomic(path: Path, text: str) -> None:
    part = path.with_name(path.name + ".part")
    try:
        part.write_text(text, encoding="utf-8")
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def make_audio_cd(
    out_dir: Path, iso: Path, songs: Sequence[Path], geo: dict[str, float], *, names: Optional[Sequence[str]] = None,
    album: str = "", artist: str = "", capacity_sectors: Optional[int] = None, cancel: Cancel = None,
    emit: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Turn a finished CD output into an audio CD with a picture, and return the marker written to its meta.json (what
    plan_album says, plus album and artist). The image must be complete (its strip for the disc ID added back) and hold no
    Mixtape. It only changes in its disc ID, which is added if it has none, so that the cut picture has it too. `geo`,
    `names` and `capacity_sectors` are as in plan_album and convert_songs; `emit` gets a line per step. A failure or a cancel leaves the output a plain CD."""
    _check_count(len(songs))
    meta_file = out_dir / "meta.json"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    if not isinstance(meta, dict) or meta.get("media_type") != "cd":
        raise AlbumError("Only a disc image made for a CD can get music tracks.")
    if (out_dir / "mixtape.json").exists():
        raise AlbumError("This disc holds a Mixtape. Its files are where the music would go, so use an image without one.")
    size = iso.stat().st_size
    if size % DATA_SECTOR:
        raise MediaError("The CD image is not a whole number of 2048-byte sectors.")
    sectors = size // DATA_SECTOR
    # Before any song is converted: a lot more music than a disc holds would only fill the storage. (Twice, because the
    # length in a song's header can be wrong; plan_album checks the real one.)
    seconds = sum(probe(Path(s)).get("duration_s") or 0 for s in songs)
    if seconds * SECTORS_PER_SECOND > 2 * sectors:
        raise AlbumError(f"This album is too long for the disc ({seconds / 60:.0f} min). Remove songs.")
    if shutil.disk_usage(out_dir).free < size * AUDIO_SECTOR // DATA_SECTOR:
        raise MediaError(f"There is not enough free storage for the music tracks (about {size * 1.15 / 1e6:,.0f} MB).")
    found = read_id_from(iso)
    if found is None:
        if tail_state(iso) == "occupied" or not stamp_iso(iso, new_id(), iso.stem):
            raise AlbumError("The picture reaches the rim of the disc, so there is no room for the disc ID. Make it a little smaller.")
        found = read_id_from(iso)
    work, final = out_dir / (FOLDER + ".part"), out_dir / FOLDER
    shutil.rmtree(work, ignore_errors=True)
    try:
        tracks = convert_songs(songs, work, names=names, cancel=cancel, emit=emit)
        plan = plan_album(tracks, geo, image_sectors=sectors, capacity_sectors=capacity_sectors)
        if emit:
            emit(f"[audio-cd] Cutting the picture track, from {plan['picture_from_mm']:.1f} mm")
        cut_picture_track(iso, work / PICTURE_FILE, plan["picture_start"], cancel=cancel)
        if cancel is not None and cancel():
            raise MediaCancelled("Cancelled.")
        shutil.rmtree(final, ignore_errors=True)
        os.replace(work, final)
        marker = {**plan, "album": album, "artist": artist}
        burn_files(out_dir, marker, iso)  # writes the TOC, and checks what was made
        _write_atomic(meta_file, json.dumps({**meta, "disc_id": found.iso_id if found else None, MARKER: marker}, indent=2))
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        if marker_of(meta) is None:
            shutil.rmtree(final, ignore_errors=True)
        raise
    return marker


def burn_files(out_dir: Path, marker: dict[str, Any], iso: Path) -> tuple[Path, Path]:
    """The TOC file and the picture track to burn for an output with this marker. Every file is checked against it, and
    the TOC is written again (its paths are full ones, and the storage may have moved). Raises AlbumError."""
    folder = out_dir / FOLDER
    broken = "The music tracks of this disc are missing or damaged. Build the disc again."
    try:
        songs = [Track(folder / f"track{int(t['number']):02d}.raw", int(t["sectors"]), str(t["title"]), str(t["artist"]))
                 for t in marker["tracks"]]
        start, image_sectors = int(marker["picture_start"]), int(marker["image_sectors"])
        sizes = [(t.path, t.sectors * AUDIO_SECTOR) for t in songs]
        sizes += [(folder / PICTURE_FILE, (image_sectors - start) * DATA_SECTOR), (iso, image_sectors * DATA_SECTOR)]
        good = start == picture_start_sector(songs) and all(path.stat().st_size == size for path, size in sizes)
    except (OSError, KeyError, TypeError, ValueError):
        good = False
    if not good:
        raise AlbumError(broken)
    picture, image = read_id_from(folder / PICTURE_FILE), read_id_from(iso)
    if picture is None or image is None or picture.iso_id != image.iso_id:
        raise AlbumError("The picture track does not belong to this disc image. Build the disc again.")
    toc = folder / TOC_FILE
    part = toc.with_name(TOC_FILE + ".part")
    try:
        write_toc(part, songs, folder / PICTURE_FILE, album=str(marker.get("album") or ""), artist=str(marker.get("artist") or ""))
        os.replace(part, toc)
    except OSError as exc:
        raise AlbumError(f"The track list could not be written: {exc.strerror or exc}.") from exc
    return toc, folder / PICTURE_FILE


def cdrdao_command(device: str, toc: Path, speed: int, *, simulate: bool = False) -> list[str]:
    """The cdrdao call for a burn. 0x10 lets the driver write CD-TEXT, -n skips a 10 s wait. Nothing here may move the tray
    (--eject, --reload) or write past the end of the disc (--overburn)."""
    return ["cdrdao", "simulate" if simulate else "write", "--device", device, "--driver", "generic-mmc:0x10",
            "--speed", str(int(speed)), "-n", str(toc)]
