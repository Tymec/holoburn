"""Turn audio and video into files that fit a Mixtape disc and play almost anywhere.

Audio becomes MP3 (CBR, 44.1 kHz stereo, ID3v2.3 tags and cover kept). Video becomes MP4 (H.264 High@4.0,
AAC-LC stereo 48 kHz, faststart). Pure functions: no FastAPI, no server state. ffmpeg and ffprobe do the work.

Both converters write `<name>.part` and rename it when ffmpeg is done. A failure, a timeout or a cancel
deletes the partial file.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

AUDIO_STEPS = (96, 128, 160, 192, 224, 256, 320)  # the bitrates the fit picks from (kbps)
AUDIO_MIN_KBPS = 96
AUDIO_MAX_KBPS = 320
AUDIO_DEFAULT_KBPS = 192  # used when nothing says how much room there is

VIDEO_AUDIO_KBPS = 128
VIDEO_MIN_KBPS = 300
VIDEO_MAX_KBPS = 8000
VIDEO_OVERHEAD = 0.03  # the MP4 container's share of the file
VIDEO_MAX_FPS = 30
VIDEO_DEFAULT_HEIGHT = 720
VIDEO_DEFAULT_KBPS = 2500  # used when nothing says how much room there is
VIDEO_PRESET = "fast"

AUDIO_TIMEOUT_S = 600
VIDEO_TIMEOUT_S = 4 * 3600
PROBE_TIMEOUT_S = 60

# Joliet allows 62 characters in a file name; stay under it so the name on the disc is the name we made.
NAME_MAX = 60

Cancel = Optional[Callable[[], bool]]
Progress = Optional[Callable[[float], None]]


class MediaError(Exception):
    """The file could not be converted. The message is for the person using the app."""


class MediaCancelled(MediaError):
    pass


class TooLongError(MediaError):
    """The video is too long for the space it was given."""


# ───────────────────────── probe ─────────────────────────


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _parse_fps(text: Any) -> Optional[float]:
    try:
        num, _, den = str(text).partition("/")
        n, d = float(num), float(den or 1)
        return n / d if d else None
    except (TypeError, ValueError):
        return None


def _track_number(text: Any) -> Optional[int]:
    m = re.match(r"\s*(\d+)", str(text or ""))
    return int(m.group(1)) if m else None


def _rotation(stream: dict[str, Any]) -> int:
    for side in stream.get("side_data_list") or []:
        r = _as_float(side.get("rotation"))
        if r is not None:
            return int(round(r)) % 360
    r = _as_float((stream.get("tags") or {}).get("rotate"))
    return int(round(r)) % 360 if r is not None else 0


def probe(path: Path | str, timeout: float = PROBE_TIMEOUT_S) -> dict[str, Any]:
    """What a file holds. `kind` is "audio", "video" or "other". A picture attached as a cover is not video."""
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise MediaError("ffprobe is not installed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError("Reading the file took too long.") from exc
    if res.returncode != 0:
        raise MediaError(f"This file can't be read as media: {(res.stderr or '').strip()[-200:] or 'unknown format'}")
    try:
        doc = json.loads(res.stdout or "{}")
    except ValueError as exc:
        raise MediaError("ffprobe gave an answer that could not be read.") from exc

    fmt = doc.get("format") or {}
    streams = doc.get("streams") or []
    video = cover = audio = None
    for s in streams:
        ctype = s.get("codec_type")
        if ctype == "video":
            if (s.get("disposition") or {}).get("attached_pic"):
                cover = cover or s
            else:
                video = video or s
        elif ctype == "audio":
            audio = audio or s

    tags: dict[str, Any] = {}
    for src in (fmt.get("tags") or {}, (audio or {}).get("tags") or {}):
        for k, v in src.items():
            tags.setdefault(k.lower(), v)

    duration = _as_float(fmt.get("duration"))
    if duration is None:
        duration = next((d for d in (_as_float(s.get("duration")) for s in (video, audio) if s) if d), None)

    width = height = None
    fps = None
    if video:
        width, height = _as_int(video.get("width")), _as_int(video.get("height"))
        if _rotation(video) in (90, 270) and width and height:
            width, height = height, width
        fps = _parse_fps(video.get("avg_frame_rate")) or _parse_fps(video.get("r_frame_rate"))

    kind = "video" if video else "audio" if audio else "other"
    return {
        "kind": kind,
        "duration_s": duration or 0.0,
        "has_video": video is not None,
        "has_audio": audio is not None,
        "width": width,
        "height": height,
        "fps": fps,
        "audio_codec": (audio or {}).get("codec_name"),
        "audio_kbps": ((_as_int((audio or {}).get("bit_rate")) or 0) / 1000.0) or None,
        "video_index": video.get("index") if video else None,
        "audio_index": audio.get("index") if audio else None,
        "cover_index": cover.get("index") if cover else None,
        "tags": {
            "title": str(tags.get("title") or "").strip(),
            "artist": str(tags.get("artist") or tags.get("album_artist") or "").strip(),
            "album": str(tags.get("album") or "").strip(),
            "track": _track_number(tags.get("track")),
        },
        "has_cover": cover is not None,
        "size_bytes": _as_int(fmt.get("size")) or 0,
    }


# ───────────────────────── bitrate fitting ─────────────────────────


def fit_audio_kbps(total_seconds: float, budget_bytes: Optional[int]) -> int:
    """The MP3 bitrate that fits total_seconds of audio into budget_bytes: clamped to 96..320, rounded down to
    a standard step (96, 128, 160, 192, 224, 256, 320)."""
    if budget_bytes is None or total_seconds <= 0:
        return AUDIO_DEFAULT_KBPS
    raw = budget_bytes * 8 / total_seconds / 1000
    raw = max(AUDIO_MIN_KBPS, min(AUDIO_MAX_KBPS, raw))
    return max(s for s in AUDIO_STEPS if s <= raw)


def fit_audio_budget(durations: Sequence[float], budget_bytes: Optional[int]) -> int:
    """One bitrate for a set of tracks that must share budget_bytes."""
    return fit_audio_kbps(sum(max(0.0, float(d)) for d in durations), budget_bytes)


def fit_video_kbps(duration_s: float, budget_bytes: Optional[int], audio_kbps: int = VIDEO_AUDIO_KBPS) -> int:
    """The video bitrate that fits duration_s of video (plus its audio and the container) into budget_bytes,
    clamped at 300..8000 kbps. Under 300 the picture would be mush: TooLongError says so."""
    if budget_bytes is None or duration_s <= 0:
        return VIDEO_DEFAULT_KBPS
    total = budget_bytes * 8 / duration_s / 1000
    kbps = int(total * (1 - VIDEO_OVERHEAD) - audio_kbps)
    if kbps < VIDEO_MIN_KBPS:
        raise TooLongError(
            f"This video is too long for the space left ({duration_s / 60:.0f} min). "
            f"It would get under {VIDEO_MIN_KBPS} kbps, and the picture would fall apart. "
            "Cut the video shorter or free space on the disc."
        )
    return min(VIDEO_MAX_KBPS, kbps)


def target_size(width: int, height: int, max_height: int = VIDEO_DEFAULT_HEIGHT) -> tuple[int, int]:
    """Output size: never bigger than the source, height at most max_height, same shape, both sides even."""
    max_h = max(2, int(max_height) // 2 * 2)
    w, h = int(width), int(height)
    if h > max_h:  # scaled down: the nearest even width
        return max(2, int(w * max_h / h / 2 + 0.5) * 2), max_h
    return max(2, w // 2 * 2), max(2, h // 2 * 2)  # as it is: an odd side loses one pixel, it never grows


# ───────────────────────── names and playlist ─────────────────────────

_BAD_NAME_CHARS = re.compile(r"[\x00-\x1f\x7f/\\:*?\"<>|]+")


def safe_name_part(text: str, max_len: int, fallback: str = "Untitled") -> str:
    """A piece of a file name with no path characters, only characters Joliet can hold, no more than max_len."""
    s = _BAD_NAME_CHARS.sub(" ", str(text or ""))
    s = "".join(ch if ord(ch) <= 0xFFFF else "_" for ch in s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:max_len].strip(" .") or fallback


def _title(info: dict[str, Any], source_name: str) -> str:
    return (info.get("tags") or {}).get("title") or Path(source_name).stem


def audio_name(info: dict[str, Any], source_name: str, next_track: int = 1) -> str:
    """`NN - Title.mp3`: NN is the track number tag, else next_track. Title is the tag, else the file name."""
    n = (info.get("tags") or {}).get("track") or next_track
    n = max(1, min(int(n), 999))
    head = f"{n:02d} - "
    return head + safe_name_part(_title(info, source_name), NAME_MAX - len(head) - len(".mp3")) + ".mp3"


def video_name(info: dict[str, Any], source_name: str) -> str:
    """`Title.mp4`."""
    return safe_name_part(_title(info, source_name), NAME_MAX - len(".mp4")) + ".mp4"


def next_track_number(existing_names: Sequence[str]) -> int:
    """The next free track number after the `NN - ` prefixes in a folder."""
    used = [int(m.group(1)) for n in existing_names if (m := re.match(r"\s*(\d{1,3})\s*[-.]", n))]
    return max(used, default=0) + 1


def is_mp3(name: str) -> bool:
    return str(name).lower().endswith(".mp3")


def build_playlist(track_names: Sequence[str]) -> str:
    """The text of an M3U for the Audio folder: UTF-8, `#EXTM3U`, one relative path per line."""
    # A line that starts with # is a comment to a player, so such a name is written as a path.
    return "#EXTM3U\n" + "".join(f"./{n}\n" if n.startswith("#") else f"{n}\n" for n in track_names)


def build_track_listing(track_names: Sequence[str], playlist: bool = True) -> str:
    """The track list the guide file carries (CRLF, like the rest of the guide)."""
    head = "--- TRACKS (Audio/playlist.m3u plays them in order) ---" if playlist else "--- TRACKS ---"
    lines = [head] + [f"{i}. {Path(n).stem}" for i, n in enumerate(track_names, 1)]
    return "\r\n".join(lines) + "\r\n"


# ───────────────────────── running ffmpeg ─────────────────────────


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _run_ffmpeg(
    args: list[str],
    final: Path,
    fmt: str,
    timeout: float,
    cancel: Cancel,
    duration_s: float,
    on_progress: Progress,
) -> None:
    """Run ffmpeg into `<final>.part` and rename it to `final` when it succeeds. Anything else deletes the part."""
    part = final.with_name(final.name + ".part")
    part.unlink(missing_ok=True)
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *args, "-f", fmt, str(part)]
    errf = tempfile.TemporaryFile()
    try:
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf, text=True)
        except FileNotFoundError as exc:
            raise MediaError("ffmpeg is not installed.") from exc

        def read_progress() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.startswith("out_time_us=") and on_progress and duration_s > 0:
                    us = _as_float(line.split("=", 1)[1])
                    if us is not None and us >= 0:
                        try:
                            on_progress(min(1.0, us / 1e6 / duration_s))
                        except Exception:
                            pass

        reader = threading.Thread(target=read_progress, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancel is not None and cancel():
                    raise MediaCancelled("Cancelled.")
                if time.monotonic() >= deadline:
                    raise MediaError(f"Converting took longer than {max(1, int(timeout // 60))} minutes and was stopped.")
                try:
                    rc = proc.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    pass
        except BaseException:
            _kill(proc)
            raise
        finally:
            reader.join(timeout=2)
        if rc != 0:
            errf.seek(0)
            tail = errf.read().decode("utf-8", errors="replace").strip()[-300:]
            raise MediaError(f"ffmpeg failed: {tail or 'exit code ' + str(rc)}")
        if not part.is_file() or part.stat().st_size == 0:
            raise MediaError("ffmpeg made no output.")
        os.replace(part, final)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    finally:
        errf.close()


def _result(kind: str, src: Path, dest: Path, kbps: int, started: float, **extra: Any) -> dict[str, Any]:
    return {
        "path": dest,
        "name": dest.name,
        "kind": kind,
        "in_bytes": src.stat().st_size,
        "out_bytes": dest.stat().st_size,
        "seconds": round(time.monotonic() - started, 2),
        "kbps": kbps,
        **extra,
    }


# ───────────────────────── audio ─────────────────────────


def plan_audio(info: dict[str, Any], audio_kbps: int = 0, budget_bytes: Optional[int] = None) -> dict[str, Any]:
    """What convert_audio will do: the target bitrate, and whether a source MP3 is already small enough to copy."""
    kbps = int(audio_kbps) if audio_kbps and audio_kbps > 0 else fit_audio_kbps(info.get("duration_s") or 0, budget_bytes)
    kbps = max(32, min(AUDIO_MAX_KBPS, kbps))
    src_kbps = info.get("audio_kbps")
    copy = info.get("audio_codec") == "mp3" and not info.get("has_video") and src_kbps is not None and src_kbps <= kbps + 1
    seconds = info.get("duration_s") or 0
    need = seconds * (src_kbps if copy else kbps) * 125  # kbps to bytes a second
    if not audio_kbps and budget_bytes is not None and need > budget_bytes:  # fit_audio_kbps never goes under 96
        raise TooLongError(
            f"This audio is too long for the space left ({seconds / 60:.0f} min). Free space on the disc or pick a bitrate."
        )
    return {"kbps": kbps, "copy": bool(copy)}


def convert_audio(
    src: Path,
    out_dir: Path,
    *,
    info: Optional[dict[str, Any]] = None,
    source_name: Optional[str] = None,
    audio_kbps: int = 0,
    budget_bytes: Optional[int] = None,
    next_track: int = 1,
    timeout: float = AUDIO_TIMEOUT_S,
    cancel: Cancel = None,
    on_progress: Progress = None,
) -> dict[str, Any]:
    """Make `NN - Title.mp3` in out_dir. audio_kbps 0 fits budget_bytes. A source MP3 at or under the target
    bitrate is copied as it is."""
    started = time.monotonic()
    info = info or probe(src)
    if not info["has_audio"]:
        raise MediaError("This file has no audio.")
    plan = plan_audio(info, audio_kbps, budget_bytes)
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / audio_name(info, source_name or src.name, next_track)
    if plan["copy"]:
        part = dest.with_name(dest.name + ".part")
        try:
            shutil.copyfile(src, part)
            os.replace(part, dest)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        return _result("audio", src, dest, int(round(info["audio_kbps"])), started, copied=True)

    args = ["-i", str(src), "-map", f"0:{info['audio_index']}"]
    if info.get("has_cover"):
        args += ["-map", f"0:{info['cover_index']}", "-c:v", "mjpeg", "-pix_fmt", "yuvj420p",
                 "-vf", "scale='min(600,iw)':-2", "-q:v", "3", "-disposition:v", "attached_pic",
                 "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
    args += ["-map_metadata", "0", "-c:a", "libmp3lame", "-b:a", f"{plan['kbps']}k", "-ar", "44100", "-ac", "2",
             "-id3v2_version", "3", "-write_id3v1", "1"]
    _run_ffmpeg(args, dest, "mp3", timeout, cancel, info.get("duration_s") or 0, on_progress)
    return _result("audio", src, dest, plan["kbps"], started, copied=False)


# ───────────────────────── video ─────────────────────────


def plan_video(
    info: dict[str, Any],
    video_kbps: int = 0,
    max_height: int = VIDEO_DEFAULT_HEIGHT,
    budget_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """What convert_video will do: video bitrate, output size, and a frame rate cap if the source is over 30 fps."""
    if not info["has_video"]:
        raise MediaError("This file has no video.")
    if video_kbps and video_kbps > 0:
        kbps = int(video_kbps)
    else:
        kbps = fit_video_kbps(info.get("duration_s") or 0, budget_bytes)
        # "Fit the room" never makes a file bigger than its source: more bits than the source has add nothing.
        dur = float(info.get("duration_s") or 0)
        if dur > 0 and info.get("size_bytes"):
            src_total = info["size_bytes"] * 8 / dur / 1000
            kbps = min(kbps, max(VIDEO_MIN_KBPS, int(src_total)))
    kbps = max(100, min(VIDEO_MAX_KBPS, kbps))
    w, h = target_size(info.get("width") or 2, info.get("height") or 2, max_height or VIDEO_DEFAULT_HEIGHT)
    fps = info.get("fps")
    return {"kbps": kbps, "width": w, "height": h, "cap_fps": bool(fps and fps > VIDEO_MAX_FPS + 0.01)}


def convert_video(
    src: Path,
    out_dir: Path,
    *,
    info: Optional[dict[str, Any]] = None,
    source_name: Optional[str] = None,
    video_kbps: int = 0,
    max_height: int = VIDEO_DEFAULT_HEIGHT,
    budget_bytes: Optional[int] = None,
    timeout: float = VIDEO_TIMEOUT_S,
    cancel: Cancel = None,
    on_progress: Progress = None,
    preset: str = VIDEO_PRESET,
) -> dict[str, Any]:
    """Make `Title.mp4` in out_dir: H.264 High@4.0 yuv420p, AAC-LC stereo 48 kHz 128 kbps, faststart, at most
    30 fps, at most max_height tall, never upscaled. video_kbps 0 fits budget_bytes (TooLongError if it can't).
    One pass at an average bitrate with a ceiling, so the file lands close to the budget. No subtitles."""
    started = time.monotonic()
    info = info or probe(src)
    plan = plan_video(info, video_kbps, max_height, budget_bytes)
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / video_name(info, source_name or src.name)

    k = plan["kbps"]
    vf = []
    if plan["cap_fps"]:
        vf.append(f"fps={VIDEO_MAX_FPS}")
    vf += [f"scale={plan['width']}:{plan['height']}:flags=lanczos", "setsar=1", "format=yuv420p"]
    args = ["-i", str(src), "-map", f"0:{info['video_index']}"]
    if info["has_audio"]:
        args += ["-map", f"0:{info['audio_index']}"]
    args += [
        "-sn", "-dn", "-map_chapters", "-1", "-map_metadata", "0",
        "-vf", ",".join(vf),
        "-c:v", "libx264", "-profile:v", "high", "-level:v", "4.0", "-preset", preset,
        "-b:v", f"{k}k", "-maxrate", f"{int(k * 1.2)}k", "-bufsize", f"{k}k",
    ]
    if info["has_audio"]:
        args += ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", f"{VIDEO_AUDIO_KBPS}k", "-ar", "48000", "-ac", "2"]
    args += ["-movflags", "+faststart"]
    _run_ffmpeg(args, dest, "mp4", timeout, cancel, info.get("duration_s") or 0, on_progress)
    return _result("video", src, dest, k, started, width=plan["width"], height=plan["height"])
