"""Turn a video file into a Blu-ray movie folder (BDMV): copy what a player takes, re-encode the rest.

Rules and why: docs/specs/native-playback.md, part A. ffprobe reads the file, ffmpeg makes one M2TS with the wanted
tracks (copied or converted), and tsMuxeR (Apache-2.0, a separate program) writes the BDMV folder. The disc image is
not made here (udf250.py). Nothing here removes copy protection: protected files are refused.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

try:
    from mixtape_media import Cancel, MediaCancelled, MediaError, Progress, _as_float, _as_int, _parse_fps, _rotation, _run_ffmpeg
    from udf250 import UdfFile
except ImportError:  # run as a package
    from app.mixtape_media import Cancel, MediaCancelled, MediaError, Progress, _as_float, _as_int, _parse_fps, _rotation, _run_ffmpeg
    from app.udf250 import UdfFile

TSMUXER = "tsMuxeR"
# video bitrates in kbps: what a re-encode aims at, and the most a player takes. AVCHD on a DVD may have 18 Mbps with
# everything (total_max), so its sound tracks get at most audio_max and the picture what they leave. Its LPCM is left out:
# only professional cameras use it, and it takes a lot of a DVD.
KINDS = {
    "bdmv": {"option": "--blu-ray", "video_max": 40000, "vbv_max": 40000, "vbv_buf": 30000, "audio": ("ac3", "dts", "lpcm")},
    "avchd": {"option": "--avchd", "video_max": 15000, "vbv_max": 16000, "vbv_buf": 14000, "audio": ("ac3",),
              "total_max": 18000, "audio_max": 2560},
}
DEFAULT_VIDEO_KBPS = 8000
MIN_VIDEO_KBPS = 1000
KEYFRAME_MAX_S = 1.1  # "about every second": one GOP of 24 frames at 23.976 is 1.001 s
AC3_KBPS = {1: 192, 2: 256}  # more channels: 640, the most a disc may have
MAX_AUDIO_TRACKS = 32
OVERHEAD = 1.06  # the transport stream around picture and sound
FIRST_VIDEO_PID, FIRST_AUDIO_PID = 0x1011, 0x1100  # what ffmpeg's M2TS writer gives the tracks
PROBE_TIMEOUT_S = 120
MIN_TIMEOUT_S = 3600

F23, F24, F25, F29, F50, F59 = "24000/1001", "24", "25", "30000/1001", "50", "60000/1001"
RATES = {F23: 24000 / 1001, F24: 24.0, F25: 25.0, F29: 30000 / 1001, F50: 50.0, F59: 60000 / 1001}
NAMES = {F23: "23.976", F24: "24", F25: "25", F29: "29.97", F50: "50", F59: "59.94"}
# frame size -> (rates as progressive, rates in frames a second as interlaced)
FORMATS = {
    (1920, 1080): ((F23, F24), (F25, F29)),
    (1440, 1080): ((F23, F24), (F25, F29)),
    (1280, 720): ((F23, F24, F50, F59), ()),
    (720, 480): ((), (F29,)),
    (720, 576): ((), (F25,)),
}
SQUARE_PIXELS = {(1920, 1080): 1.0, (1280, 720): 1.0, (1440, 1080): 4 / 3}
PROTECTED_TAGS = {"encv", "enca", "drms", "drmi", "drmv", "drma"}


# ───────────────────────── probe ─────────────────────────


def _ref(src: Path | str) -> str:
    """A file for ffmpeg or ffprobe: never read as an option or as another protocol."""
    return f"file:{Path(src).absolute()}"


def _ffprobe(src: Path | str, args: list[str], timeout: float) -> str:
    try:
        res = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", *args, _ref(src)],
                             capture_output=True, text=True, errors="replace", timeout=timeout)
    except FileNotFoundError as exc:
        raise MediaError("ffprobe is not installed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError("Reading the file took too long.") from exc
    if res.returncode:
        raise MediaError(f"This file can't be read as a video: {(res.stderr or '').strip()[-200:] or 'unknown format'}")
    return res.stdout


def _keyframes(src: Path | str, index: int, cancel: Cancel, timeout: float) -> Optional[dict[str, Any]]:
    """The longest time between key frames, the busiest stretch and the picture's size in bytes. Stops at the first
    gap that is too long (then the picture is re-encoded and the rest does not matter)."""
    cmd = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", str(index),
           "-show_entries", "packet=pts_time,size,flags", "-of", "compact=p=0", _ref(src)]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
    except FileNotFoundError as exc:
        raise MediaError("ffprobe is not installed.") from exc
    deadline = time.monotonic() + timeout
    last_key = end = None
    gap = peak = 0.0
    total = since = 0
    try:
        assert proc.stdout is not None
        for count, line in enumerate(proc.stdout):
            if count % 500 == 0:
                if cancel is not None and cancel():
                    raise MediaCancelled("Cancelled.")
                if time.monotonic() >= deadline:
                    raise MediaError("Reading the file took too long.")
            row = dict(p.split("=", 1) for p in line.strip().split("|") if "=" in p)
            pts, size = _as_float(row.get("pts_time")), _as_int(row.get("size")) or 0
            total += size
            if pts is not None:
                end = pts if end is None else max(end, pts)
                if "K" in row.get("flags", ""):
                    if last_key is not None:
                        gap = max(gap, pts - last_key)
                        if pts - last_key > 0.2:
                            peak = max(peak, since * 8 / (pts - last_key) / 1000)
                        if gap > KEYFRAME_MAX_S:
                            return {"max_gap_s": gap, "video_bytes": None, "peak_kbps": peak}
                    last_key, since = pts, 0
            since += size
        if proc.wait() or last_key is None:
            return None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if proc.stdout:
            proc.stdout.close()
    return {"max_gap_s": max(gap, (end or last_key) - last_key), "video_bytes": total, "peak_kbps": peak}


def _video_stream(doc: dict[str, Any]) -> Optional[dict[str, Any]]:
    return next((s for s in doc.get("streams") or []
                 if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)


def probe(src: Path | str, cancel: Cancel = None) -> dict[str, Any]:
    """ffprobe's JSON for `src`, plus "keyframes" for H.264 pictures (which needs a read through the whole file)."""
    try:
        doc = json.loads(_ffprobe(src, ["-print_format", "json", "-show_format", "-show_streams"], PROBE_TIMEOUT_S) or "{}")
    except ValueError as exc:
        raise MediaError("ffprobe gave an answer that could not be read.") from exc
    video = _video_stream(doc)
    if video and video.get("codec_name") == "h264":
        duration = _as_float((doc.get("format") or {}).get("duration")) or 0
        doc["keyframes"] = _keyframes(src, int(video["index"]), cancel, max(PROBE_TIMEOUT_S, duration))
    return doc


# ───────────────────────── rules ─────────────────────────


def _sar(stream: dict[str, Any]) -> float:
    num, _, den = str(stream.get("sample_aspect_ratio") or "").partition(":")
    n, d = _as_float(num), _as_float(den)
    return n / d if n and d else 1.0


def _field_order(stream: dict[str, Any]) -> Optional[str]:
    """"tff", "bff" or None for a progressive picture."""
    order = stream.get("field_order")
    return "tff" if order in ("tt", "bt") else "bff" if order in ("bb", "tb") else None


def _rate_of(fps: float) -> Optional[str]:
    return next((name for name, value in RATES.items() if abs(fps - value) < 0.005), None)


def _nearest_rate(fps: float) -> str:
    """The Blu-ray rate a picture at `fps` is converted to."""
    for limit, rate in ((23.99, F23), (24.5, F24), (27.0, F25), (45.0, F29), (55.0, F50)):
        if fps < limit:
            return rate
    return F59


def _copy_problem(stream: dict[str, Any], keys: Optional[dict[str, Any]], max_kbps: int, rate: Optional[str], fps: float) -> Optional[str]:
    """Why this picture cannot be copied, or None."""
    size = (stream.get("width"), stream.get("height"))
    if stream.get("codec_name") != "h264":
        return f"the picture is {str(stream.get('codec_name') or 'unknown').upper()}, and only H.264 is copied"
    if stream.get("profile") not in ("High", "Main"):
        return f"the H.264 profile '{stream.get('profile')}' is not allowed (High or Main)"
    if stream.get("pix_fmt") != "yuv420p":
        return f"the colour format {stream.get('pix_fmt')} is not allowed"
    if not 0 < (_as_int(stream.get("level")) or 0) <= 41:
        return "the H.264 level is above 4.1"
    if stream.get("color_transfer") in ("smpte2084", "arib-std-b67"):
        return "the picture is HDR"
    if _rotation(stream):
        return "the picture is stored rotated"
    if size not in FORMATS:
        return f"{size[0]}x{size[1]} is not a Blu-ray frame size"
    if size in SQUARE_PIXELS and abs(_sar(stream) - SQUARE_PIXELS[size]) > 0.01:
        return "the pixel shape does not fit this frame size"
    interlaced = _field_order(stream) is not None
    if rate is None or rate not in FORMATS[size][interlaced]:
        how = "interlaced" if interlaced else "progressive"
        return f"{size[0]}x{size[1]} {how} at {fps:.3f} frames a second is not a Blu-ray format"
    if not keys:
        return "the key frames could not be checked"
    if keys["max_gap_s"] > KEYFRAME_MAX_S:
        return f"key frames are {keys['max_gap_s']:.1f} s apart, and a player wants one every second"
    if max(keys["peak_kbps"], (_as_int(stream.get("bit_rate")) or 0) / 1000) > max_kbps:
        return f"the bit rate is over {round(max_kbps / 1000, 1):g} Mbps"
    return None


def _encode_video(stream: dict[str, Any], fps: float, video_kbps: int) -> dict[str, Any]:
    """Size, rate and interlacing of a re-encoded picture."""
    width, height = _as_int(stream.get("width")) or 0, _as_int(stream.get("height")) or 0
    sar, order = _sar(stream), _field_order(stream)
    if _rotation(stream) in (90, 270):
        width, height, sar = height, width, 1 / sar
    shown = width * sar  # width with square pixels
    rate = _nearest_rate(fps)
    plan: dict[str, Any] = {"action": "encode", "kbps": video_kbps, "deinterlace": False, "interlace": None, "rate": rate}

    # A 1080 interlaced picture that already has the right shape stays interlaced.
    if order and (width, height) in ((1920, 1080), (1440, 1080)) and rate in (F25, F29) and _rate_of(fps) == rate:
        plan.update(width=width, height=height, fit=(width, height), sar="4/3" if width == 1440 else "1", interlace=order)
        return plan
    plan["deinterlace"] = order is not None
    if order:  # one frame for each field, then handled like any progressive picture
        rate = _nearest_rate(fps * 2)

    frame = (1280, 720) if shown <= 1280.5 and height <= 720 else (1920, 1080)
    if frame == (1280, 720):
        rate = {F25: F50, F29: F59}.get(rate, rate)  # 720p has no 25 or 30: every frame twice
    elif rate in (F25, F29):
        plan["interlace"] = "fake"  # progressive frames in an interlaced stream, the Blu-ray way to store them
    elif rate in (F50, F59):
        plan["interlace"] = "weave"  # two frames become the two fields of one, motion stays smooth
    scale = min(frame[0] / shown, frame[1] / height)
    fit = (min(frame[0], int(shown * scale / 2 + 0.5) * 2), min(frame[1], int(height * scale / 2 + 0.5) * 2))
    plan.update(width=frame[0], height=frame[1], fit=fit, sar="1", rate=rate)
    return plan


def _language(stream: dict[str, Any]) -> Optional[str]:
    lang = str((stream.get("tags") or {}).get("language") or "").lower()
    return lang if re.fullmatch(r"[a-z]{3}", lang) and lang != "und" else None


def _audio(stream: dict[str, Any], kind: str) -> dict[str, Any]:
    codec = str(stream.get("codec_name") or "unknown")
    channels = _as_int(stream.get("channels")) or 2
    hz = _as_int(stream.get("sample_rate")) or 0
    kbps = (_as_int(stream.get("bit_rate")) or 0) // 1000
    track: dict[str, Any] = {"index": stream["index"], "action": "copy", "codec": codec, "channels": channels,
                             "kbps": kbps, "lang": _language(stream), "reason": None}
    if codec == "ac3" and hz == 48000 and channels <= 6 and kbps <= 640:
        track["kbps"] = kbps or 640
        return track
    hd = str(stream.get("profile") or "").startswith("DTS-HD")
    if codec == "dts" and "dts" in KINDS[kind]["audio"] and hz in (48000, 96000) and channels <= (8 if hd else 6):
        track["kbps"] = kbps or (4500 if hd else 1536)
        return track
    if codec.startswith("pcm_") and "lpcm" in KINDS[kind]["audio"] and hz in (48000, 96000) and channels in (1, 2, 6):
        bits = 16 if (_as_int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample")) or 16) <= 16 else 24
        track.update(action="encode", codec="lpcm", bits=bits, hz=hz, kbps=hz * channels * bits // 1000,
                     reason="the sound is stored the Blu-ray way (LPCM), without loss")
        return track
    out = min(channels, 6)
    disc = "AVCHD" if kind == "avchd" else "Blu-ray"
    why = f"{codec.upper()} is not a {disc} sound format" if codec not in ("ac3", "dts") else \
        f"this {codec.upper()} track is not allowed on {disc} as it is"
    mixed = f", mixed down to 6 channels from {channels}" if channels > 6 else ""
    track.update(action="encode", codec="ac3", channels=out, kbps=AC3_KBPS.get(out, 640), reason=f"{why}: converted to Dolby Digital{mixed}")
    return track


def plan_video(probe: dict[str, Any], kind: str = "bdmv", video_kbps: Optional[int] = None) -> dict[str, Any]:
    """What to do with a file, from its probe(): copy or re-encode the picture and each sound track, why, and about how
    big the result gets. `kind` is "bdmv" (BD-R) or "avchd" (DVD)."""
    if kind not in KINDS:
        raise MediaError(f"Unknown disc kind '{kind}'.")
    streams = probe.get("streams") or []
    if any(str(s.get("codec_tag_string") or "").lower() in PROTECTED_TAGS for s in streams):
        raise MediaError("This file is copy-protected. HoloBurn does not remove copy protection.")
    fmt = probe.get("format") or {}
    if set(str(fmt.get("format_name") or "").split(",")) & {"concat", "hls", "dash"}:
        raise MediaError("This is a playlist, not a video. Choose the video file itself.")
    video = _video_stream(probe)
    if video is None:
        raise MediaError("This file has no video.")
    duration = _as_float(fmt.get("duration")) or _as_float(video.get("duration")) or 0
    fps = _parse_fps(video.get("avg_frame_rate")) or _parse_fps(video.get("r_frame_rate")) or 0
    if (_as_int(video.get("width")) or 0) < 16 or (_as_int(video.get("height")) or 0) < 16:
        raise MediaError("The size of the picture cannot be read.")
    if duration < 1 or not 1 <= fps <= 300:
        raise MediaError("This is not a moving picture: it has no usable length or frame rate.")

    sound = [s for s in streams if s.get("codec_type") == "audio"]
    audio = [_audio(s, kind) for s in sound[:MAX_AUDIO_TRACKS]]
    vbv_max = KINDS[kind]["vbv_max"]
    if total_max := KINDS[kind].get("total_max"):
        while sum(a["kbps"] for a in audio) > KINDS[kind]["audio_max"]:
            audio.pop()
        vbv_max = min(vbv_max, int(total_max / OVERHEAD) - sum(a["kbps"] for a in audio))

    limit = min(KINDS[kind]["video_max"], vbv_max)
    target = max(MIN_VIDEO_KBPS, min(limit, int(video_kbps or DEFAULT_VIDEO_KBPS)))
    keys = probe.get("keyframes")
    why = _copy_problem(video, keys, vbv_max, _rate_of(fps), fps)
    if why is None:
        assert keys is not None
        picture: dict[str, Any] = {"action": "copy", "width": video["width"], "height": video["height"], "rate": _rate_of(fps),
                                   "interlace": _field_order(video), "kbps": int((keys["video_bytes"] or 0) * 8 / duration / 1000)}
    else:
        picture = _encode_video(video, fps, target)
        matrix = video.get("color_space")
        picture["matrix"] = {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601", "bt2020nc": "bt2020"}.get(
            matrix, "bt709" if (_as_int(video.get("height")) or 0) >= 720 else "bt601")
        picture["hdr"] = video.get("color_transfer") in ("smpte2084", "arib-std-b67")
        picture["vbv_max"] = vbv_max
    picture["index"] = video["index"]
    picture["reason"] = why and f"The picture is converted: {why}."

    notes = []
    if not audio:
        notes.append("The file has no sound.")
    if len(sound) > len(audio):
        notes.append(f"Only the first {len(audio)} sound tracks are kept.")
    if picture.get("hdr"):
        notes.append("The picture is HDR: its colours are converted to normal (SDR) ones.")
    if any(s.get("codec_type") == "subtitle" for s in streams):
        notes.append("Subtitles are not put on the disc.")
    reasons = [r for r in [picture["reason"], *(f"Sound track {i}: {a['reason']}." for i, a in enumerate(audio, 1) if a["reason"])] if r]
    rate = picture["kbps"] + sum(a["kbps"] for a in audio)
    return {
        "kind": kind,
        "duration_s": duration,
        "video": picture,
        "audio": audio,
        "reasons": reasons,
        "notes": notes,
        "chapter_minutes": 5 if duration <= 3600 else 10,
        "estimated_bytes": int(rate * 125 * duration * OVERHEAD) + 256 * 1024,
    }


# ───────────────────────── commands ─────────────────────────


def _filters(video: dict[str, Any]) -> str:
    """The ffmpeg filters of a re-encoded picture."""
    out = []
    if video["deinterlace"]:
        out.append("bwdif=mode=send_field")
    matrix = video["matrix"]
    if video["hdr"]:  # down to SDR, or it looks grey and flat
        out += ["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709", "tonemap=hable:desat=0",
                "zscale=t=bt709:m=bt709:r=tv", "format=yuv420p"]
        matrix = "bt709"
    keep = video["interlace"] in ("tff", "bff")
    if not keep:
        rate = video["rate"]
        out.append(f"fps={rate}")
    fit_w, fit_h = video["fit"]
    out.append(f"scale={fit_w}:{fit_h}:flags=lanczos:interl={int(keep)}:in_color_matrix={matrix}:out_color_matrix=bt709:out_range=tv")
    if (fit_w, fit_h) != (video["width"], video["height"]):
        out.append(f"pad={video['width']}:{video['height']}:(ow-iw)/2:(oh-ih)/2:black")
    if video["interlace"] == "weave":
        out.append("tinterlace=mode=interleave_top")
    out += [f"setsar={video['sar']}", "format=yuv420p"]
    return ",".join(out)


def _x264_params(video: dict[str, Any], kind: str) -> str:
    """Blu-ray safe H.264: VBV limits, slices, and a closed group of pictures at most a second long."""
    spec = KINDS[kind]
    frames = RATES[video["rate"]] / (2 if video["interlace"] == "weave" else 1)
    params = ["bluray-compat=1", f"vbv-maxrate={video['vbv_max']}", f"vbv-bufsize={spec['vbv_buf']}", "nal-hrd=vbr",
              f"keyint={int(round(frames))}", "min-keyint=1", "open-gop=0", "slices=4",
              "colorprim=bt709", "transfer=bt709", "colormatrix=bt709"]
    if video["interlace"] == "fake":
        params.append("fake-interlaced=1")
    elif video["interlace"]:
        params.append("bff=1" if video["interlace"] == "bff" else "tff=1")
    return ":".join(params)


def encode_args(plan: dict[str, Any], src: Path | str, preset: str = "medium") -> list[str]:
    """ffmpeg's arguments from the input up to, not including, the output."""
    video = plan["video"]
    args = ["-protocol_whitelist", "file"]
    if video["action"] == "copy":
        args += ["-fflags", "+genpts"]
    args += ["-i", _ref(src), "-map", f"0:{video['index']}"]
    for track in plan["audio"]:
        args += ["-map", f"0:{track['index']}"]
    args += ["-sn", "-dn", "-map_chapters", "-1", "-map_metadata", "-1"]
    if video["action"] == "copy":
        args += ["-c:v", "copy"]
    else:
        args += ["-vf", _filters(video), "-c:v", "libx264", "-preset", preset, "-profile:v", "high", "-level:v", "4.1",
                 "-b:v", f"{video['kbps']}k", "-x264-params", _x264_params(video, plan["kind"])]
    for i, track in enumerate(plan["audio"]):
        if track["action"] == "copy":
            args += [f"-c:a:{i}", "copy"]
        elif track["codec"] == "lpcm":
            args += [f"-c:a:{i}", "pcm_bluray", f"-sample_fmt:a:{i}", "s16" if track["bits"] == 16 else "s32"]
        else:
            args += [f"-c:a:{i}", "ac3", f"-b:a:{i}", f"{track['kbps']}k", f"-ar:a:{i}", "48000", f"-ac:a:{i}", str(track["channels"])]
    return args + ["-mpegts_m2ts_mode", "1"]


def encode_command(plan: dict[str, Any], src: Path | str, out: Path | str, preset: str = "medium") -> list[str]:
    """The whole ffmpeg command that makes the M2TS tsMuxeR reads."""
    return ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", *encode_args(plan, src, preset), "-f", "mpegts", str(out)]


def _wav_args(track: dict[str, Any], number: int, m2ts: Path) -> list[str]:
    """ffmpeg's arguments that put one LPCM track of the M2TS in a file of its own: tsMuxeR 2.7.0 cannot read ffmpeg's
    24 bit LPCM inside an M2TS (Wave64, because a film's sound passes WAV's 4 GB)."""
    return ["-protocol_whitelist", "file", "-i", _ref(m2ts), "-map", f"0:a:{number}", "-c:a", f"pcm_s{track['bits']}le"]


def write_meta(plan: dict[str, Any], path: Path, source: str = "source.m2ts", delays: Optional[list[int]] = None) -> str:
    """Write tsMuxeR's .meta file for the M2TS of encode_command and return its text. `source` is a name we chose,
    beside the .meta file (LPCM tracks are read from
    audio<n>.w64 beside it): a user's file name never goes in, the format has no way to escape one. `delays` is how many
    milliseconds each sound track starts after the picture."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", source):
        raise MediaError("The name of the work file is not safe for tsMuxeR.")
    lines = [f"MUXOPT --no-pcr-on-video-pid --new-audio-pes --vbr --vbv-len=500 {KINDS[plan['kind']]['option']} "
             f"--auto-chapters={int(plan['chapter_minutes'])}",
             f'V_MPEG4/ISO/AVC, "{source}", insertSEI, contSPS, track={FIRST_VIDEO_PID}']
    for i, track in enumerate(plan["audio"]):
        code = {"ac3": "A_AC3", "dts": "A_DTS", "lpcm": "A_LPCM"}[track["codec"]]
        line = f'{code}, "audio{i}.w64"' if code == "A_LPCM" else f'{code}, "{source}", track={FIRST_AUDIO_PID + i}'
        if track["lang"] and re.fullmatch(r"[a-z]{3}", track["lang"]):
            line += f", lang={track['lang']}"
        if delays and delays[i]:
            line += f", timeshift={int(delays[i])}ms"
        lines.append(line)
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return text


# ───────────────────────── making the folder ─────────────────────────


@dataclass(frozen=True)
class Bdmv:
    files: list[UdfFile]  # paths on the disc ("BDMV/STREAM/00000.m2ts") and sizes, for udf250
    sources: dict[str, Path]  # disc path -> the file to copy there
    folders: list[str] = field(default_factory=list)  # empty folders the disc must have too
    plan: dict[str, Any] = field(default_factory=dict)


def tools_available() -> bool:
    return all(shutil.which(t) for t in ("ffmpeg", "ffprobe", TSMUXER))


def _delays(m2ts: Path) -> list[int]:
    """How much later than the picture each sound track of the M2TS starts, in ms."""
    doc = json.loads(_ffprobe(m2ts, ["-print_format", "json", "-show_entries", "stream=codec_type,start_time"], PROBE_TIMEOUT_S))
    streams = doc.get("streams") or []
    zero = next((_as_float(s.get("start_time")) for s in streams if s.get("codec_type") == "video"), None) or 0
    return [int(round(((_as_float(s.get("start_time")) or zero) - zero) * 1000)) for s in streams if s.get("codec_type") == "audio"]


def _run_tsmuxer(workdir: Path, timeout: float, cancel: Cancel, progress: Progress) -> None:
    """tsMuxeR writes its errors and its progress to stdout."""
    try:
        proc = subprocess.Popen([TSMUXER, "movie.meta", "disc"], cwd=workdir, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    except FileNotFoundError as exc:
        raise MediaError("tsMuxeR is not installed, so Blu-ray movie discs cannot be made here.") from exc
    tail: list[str] = []

    def read() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:  # text mode: \r ends a line too
            m = re.match(r"\s*([\d.]+)% complete", line)
            if m:
                if progress:
                    try:
                        progress(min(1.0, float(m.group(1)) / 100))
                    except Exception:
                        pass
            elif line.strip():
                tail[:] = [*tail[-3:], line.strip()[:200]]

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            if cancel is not None and cancel():
                raise MediaCancelled("Cancelled.")
            if time.monotonic() >= deadline:
                raise MediaError("Making the Blu-ray folder took too long and was stopped.")
            time.sleep(0.2)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        reader.join(timeout=2)
    if proc.returncode:
        raise MediaError("tsMuxeR failed: " + (" | ".join(tail) or f"exit code {proc.returncode}"))


def make_bdmv(
    src: Path | str,
    workdir: Path | str,
    progress: Progress = None,
    cancel: Cancel = None,
    kind: str = "bdmv",
    video_kbps: Optional[int] = None,
    preset: str = "medium",
) -> Bdmv:
    """Make the movie folder for `src` in `workdir`/disc. The work files need about twice the result's size and are
    removed; a failure or a cancel removes the folder too."""
    src, workdir = Path(src), Path(workdir).absolute()
    for tool in ("ffmpeg", "ffprobe", TSMUXER):
        if not shutil.which(tool):
            raise MediaError(f"{tool} is not installed, so Blu-ray movie discs cannot be made here.")
    if not src.is_file():
        raise MediaError("The video file was not found.")

    def stop() -> None:
        if cancel is not None and cancel():
            raise MediaCancelled("Cancelled.")

    def part(start: float, share: float) -> Progress:
        return (lambda f: progress(start + share * f)) if progress else None

    stop()
    plan = plan_video(probe(src, cancel), kind, video_kbps)
    duration = plan["duration_s"]
    workdir.mkdir(parents=True, exist_ok=True)
    lpcm = [(i, t) for i, t in enumerate(plan["audio"]) if t["codec"] == "lpcm"]
    need = plan["estimated_bytes"] * 2.1 + sum(t["kbps"] * 125 * duration for _, t in lpcm)
    free = shutil.disk_usage(workdir).free
    if free < need:
        raise MediaError(f"Not enough free space to work in: about {need / 1e9:.1f} GB is needed, {free / 1e9:.1f} GB is free.")

    m2ts, meta, disc = workdir / "source.m2ts", workdir / "movie.meta", workdir / "disc"
    shutil.rmtree(disc, ignore_errors=True)
    wavs = [workdir / f"audio{i}.w64" for i, _ in lpcm]
    done = False
    try:
        _run_ffmpeg(encode_args(plan, src, preset), m2ts, "mpegts", max(MIN_TIMEOUT_S, duration * 10), cancel, duration, part(0.0, 0.85))
        for (i, track), wav in zip(lpcm, wavs):
            stop()
            _run_ffmpeg(_wav_args(track, i, m2ts), wav, "w64", max(MIN_TIMEOUT_S, duration), cancel, duration, None)
        stop()
        write_meta(plan, meta, m2ts.name, _delays(m2ts))
        _run_tsmuxer(workdir, max(MIN_TIMEOUT_S, duration), cancel, part(0.85, 0.15))
        stop()
        files: list[UdfFile] = []
        sources: dict[str, Path] = {}
        folders: list[str] = []
        for path in sorted(disc.rglob("*")):
            name = path.relative_to(disc).as_posix()
            if path.is_file():
                files.append(UdfFile(name, path.stat().st_size))
                sources[name] = path
            elif path.is_dir() and not any(path.iterdir()):
                folders.append(name)
        if not any(n.startswith("BDMV/STREAM/") for n in sources) or "BDMV/index.bdmv" not in sources:
            raise MediaError("tsMuxeR made no movie.")
        done = True
    finally:
        for work in (m2ts, meta, *wavs):
            work.unlink(missing_ok=True)
        if not done:
            shutil.rmtree(disc, ignore_errors=True)
    if progress:
        progress(1.0)
    return Bdmv(files, sources, folders, plan)
