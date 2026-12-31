#!/usr/bin/env python3
"""Build a tiny disc of every Mixtape kind and read each one with other people's software.

Runs in CI as root in a privileged container made from scripts/mixtape_players.Dockerfile (the app image plus the
readers), see .github/workflows/mixtape-players.yml. It loop mounts images, so it is not for a developer's machine.

The discs are built with the app's own code (the server's Mixtape functions, dvd_video, bd_mixtape, audio_cd and
the CD engine). They are read with the Linux kernel, 7-Zip, bsdtar, lsdvd, ffmpeg, VLC, libbluray, cdrdao and
libcdio. A picture is left out of DVD and Blu-ray images (they are sparse zeros): this checks the files and the
playing, not the hologram.

Usage: python mixtape_players.py [--app DIR] [--work DIR] [--only NAME ...]
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

RATE = 44100
BD_SECTORS = 12_219_392
SONGS = (("Zażółć gęś", 440, 5), ("Second Song", 660, 6), ("Third Song", 880, 7))  # title, Hz, seconds
CLIP_SECONDS, CLIP_HZ = 6, 520
# libbluray players hide titles under a minute from their title list, so the movie discs get a longer film.
FILM_SECONDS = 65
FAILED: list[str] = []
CURRENT = ""  # the disc being checked


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""), flush=True)
    if not ok:
        FAILED.append(f"{CURRENT}: {name}: {detail}")
    return ok



def run(cmd: list, timeout: int = 600, ok_codes: tuple = (0,), **kwargs) -> subprocess.CompletedProcess:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, timeout=timeout, **kwargs)
    if r.returncode not in ok_codes:
        text = (r.stderr or r.stdout).decode("utf-8", "replace")[-1500:]
        raise RuntimeError(f"{cmd[0]} exited {r.returncode}: {text}")
    return r


def text(cmd: list, **kwargs) -> str:
    r = run(cmd, **kwargs)
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree(folder: Path) -> dict[str, str]:
    """{path from the folder: sha256} of every file."""
    return {p.relative_to(folder).as_posix(): sha(p) for p in sorted(folder.rglob("*")) if p.is_file()}


def differences(want: dict[str, str], got: dict[str, str]) -> str:
    out = [f"missing {n}" for n in sorted(set(want) - set(got))]
    out += [f"extra {n}" for n in sorted(set(got) - set(want))]
    out += [f"changed {n}" for n in sorted(set(want) & set(got)) if want[n] != got[n]]
    return ", ".join(out[:12])


def same_files(name: str, want: dict[str, str], got: dict[str, str]) -> None:
    check(name, want == got, differences(want, got) or f"{len(want)} files")


@contextlib.contextmanager
def mounted(image: Path, fstype: str, work: Path):
    """The image mounted by the Linux kernel, read-only."""
    at = work / f"mnt-{fstype}"
    at.mkdir(exist_ok=True)
    run(["mount", "-t", fstype, "-o", "ro,loop", image, at])
    try:
        yield at
    finally:
        run(["umount", at])


def extracted(tool: str, image: Path, work: Path) -> dict[str, str]:
    out = work / f"x-{tool}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    if tool == "7z":
        # 7-Zip reports "Headers Error" (exit 2) for our UDF 2.50 discs, see native-playback.md. The files still count.
        run(["7z", "x", "-bd", "-y", f"-o{out}", image], ok_codes=(0, 2))
        shutil.rmtree(out / "[SYS]", ignore_errors=True)
    else:
        run(["bsdtar", "-xf", image, "-C", out])
    found = tree(out)
    shutil.rmtree(out, ignore_errors=True)
    return found


# ───────────────────────── media ─────────────────────────


def ff(*args) -> None:
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args])


def make_media(d: Path) -> dict:
    """WAV songs, a video clip and small extras, and what the app's converter makes of the songs and the clip."""
    import mixtape_media as mm

    d.mkdir(parents=True, exist_ok=True)
    wavs, mp3s = [], []
    for i, (title, hz, seconds) in enumerate(SONGS, 1):
        wav = d / f"song{i}.wav"
        ff("-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate={RATE}:duration={seconds}", "-ac", "2",
           "-c:a", "pcm_s16le", "-metadata", f"title={title}", wav)
        wavs.append(wav)
        mp3s.append(Path(mm.convert_audio(wav, d / "mp3", next_track=i, audio_kbps=192)["path"]))
    clip = d / "clip.mkv"
    ff("-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=24000/1001:duration={CLIP_SECONDS}",
       "-f", "lavfi", "-i", f"sine=frequency={CLIP_HZ}:sample_rate=48000:duration={CLIP_SECONDS}", "-ac", "2",
       "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "ac3", "-shortest", clip)
    film = d / "film.mkv"
    ff("-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=24000/1001:duration={FILM_SECONDS}",
       "-f", "lavfi", "-i", f"sine=frequency={CLIP_HZ}:sample_rate=48000:duration={FILM_SECONDS}", "-ac", "2",
       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "ac3", "-shortest", film)
    mp4 = Path(mm.convert_video(clip, d / "mp4", source_name="Holiday Clip.mkv")["path"])
    photo, notes = d / "photo.jpg", d / "Zażółć notes.txt"
    ff("-f", "lavfi", "-i", "testsrc=size=640x480:rate=1", "-frames:v", "1", photo)
    notes.write_text("A note with Polish letters: zażółć gęślą jaźń.\n" * 200, encoding="utf-8")
    deep = d / "A rather long name for a level file number 07.dat"
    deep.write_bytes(os.urandom(300_000))
    return {"wavs": wavs, "mp3s": mp3s, "mp4": mp4, "clip": clip, "film": film, "photo": photo, "notes": notes, "deep": deep}


def staged(media: dict) -> list[dict]:
    """The staged files of a data disc: three songs, a video, a photo, a note and a folder tree."""
    rows = [("Audio", p, "") for p in media["mp3s"]]
    rows += [("Video", media["mp4"], ""), ("Images", media["photo"], ""), ("Extras", media["notes"], ""),
             ("Extras", media["deep"], "My Game/Data/Level maps")]
    return [{"id": f"f{i}", "folder": folder, "name": p.name, "path": path, "source_path": str(p), "size_bytes": p.stat().st_size}
            for i, (folder, p, path) in enumerate(rows)]


def expected_data(files: list[dict]) -> dict[str, str]:
    """What must be on the disc for these files, without the two files the app writes itself."""
    return {f"{f['path'] or f['folder']}/{f['name']}": sha(Path(f["source_path"])) for f in files}


GENERATED = ("Audio/playlist.m3u", "Extras/HOLOGRAM-GUIDE.txt")


def decode(path, *input_args) -> tuple[int, bytes]:
    """(video frames, 16-bit stereo PCM) of everything ffmpeg decodes. Any error message fails."""
    r = run(["ffmpeg", "-v", "error", "-nostdin", *input_args, "-i", path, "-map", "0:a:0", "-f", "s16le", "-ac", "2",
             "-ar", str(RATE), "-"])
    if r.stderr.strip():
        raise RuntimeError(f"ffmpeg complains about {path}: {r.stderr.decode('utf-8', 'replace')[-600:]}")
    v = run(["ffprobe", "-v", "error", *input_args, "-select_streams", "v:0", "-count_frames", "-show_entries",
             "stream=nb_read_frames,codec_type:stream_disposition=attached_pic", "-of", "json", path])
    streams = [s for s in json.loads(v.stdout).get("streams", []) if not s.get("disposition", {}).get("attached_pic")]
    return int(streams[0].get("nb_read_frames", 0)) if streams else 0, r.stdout


def seconds_of(pcm: bytes) -> float:
    return len(pcm) / (RATE * 4)


def tone(pcm: bytes, at: float) -> float:
    """The strongest frequency in one second of PCM from `at` seconds."""
    import numpy as np

    part = np.frombuffer(pcm, dtype="<i2")[int(at * RATE) * 2:int((at + 1) * RATE) * 2:2].astype(float)
    if len(part) < RATE // 2 or not np.abs(part).max():
        return 0.0
    return float(np.argmax(np.abs(np.fft.rfft(part * np.hanning(len(part))))) * RATE / len(part))


def check_songs_in_order(name: str, pcm: bytes, tolerance: float = 1.0) -> None:
    """One long recording holds the three songs, in order and whole."""
    total = sum(s for _, _, s in SONGS)
    got = seconds_of(pcm)
    check(f"{name}: length", abs(got - total) <= tolerance, f"{got:.2f} s, expected {total} s")
    at, heard = 0.0, []
    for _, hz, seconds in SONGS:
        heard.append(tone(pcm, at + seconds / 2 - 0.5))
        at += seconds
    check(f"{name}: songs in order", all(abs(h - s[1]) < 5 for h, s in zip(heard, SONGS)), f"tones {[round(h) for h in heard]} Hz")


def vlc(source: str, work: Path) -> bytes:
    """Everything VLC plays from `source`, as PCM. VLC refuses to run as root.

    VLC writes to one file through its stream output: its sound card outputs start the file again at every
    new playlist item or title, which would leave only the last one."""
    out = work / "vlc"
    out.mkdir(exist_ok=True)
    out.chmod(0o777)
    wav = out / "heard.wav"
    wav.unlink(missing_ok=True)
    sout = f"#transcode{{acodec=s16l,channels=2,samplerate={RATE}}}:gather:std{{access=file,mux=wav,dst={wav}}}"
    r = run(["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", "env", f"HOME={out}", "cvlc", "--play-and-exit",
             "--no-bluray-menu", "--no-sout-video", "--no-sout-spu", "--sout-keep", f"--sout={sout}", source, "vlc://quit"],
            timeout=90)
    print("DIAG vlc", source.split("/")[-1], wav.stat().st_size if wav.is_file() else None, flush=True)
    if "DIAG" in os.environ or "bluray" in source or source.endswith("#2") or source.endswith(".mpg"):
        v = run(["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", "env", f"HOME={out}", "timeout", "40", "cvlc", "-vv",
                 "--play-and-exit", "--no-bluray-menu", "--vout=dummy", "--aout=dummy", source, "vlc://quit"], timeout=60, ok_codes=(0, 124))
        lines = [l for l in v.stderr.decode("utf-8", "replace").splitlines() if any(k in l.lower() for k in ("error", "warn", "bluray", "dvd", "title", "chapter", "eof", "end of", "length"))]
        print("DIAG log", "\n".join(lines[-60:])[-5000:], flush=True)
    if not wav.is_file():
        raise RuntimeError("VLC played nothing: " + r.stderr.decode("utf-8", "replace")[-800:])
    return run(["ffmpeg", "-v", "error", "-i", wav, "-f", "s16le", "-ac", "2", "-ar", str(RATE), "-"]).stdout


# ───────────────────────── data discs ─────────────────────────


def read_data_disc(image: Path, files: list[dict], work: Path) -> None:
    """The kernel, 7-Zip and bsdtar see the same files with the same bytes, and players play what is in them."""
    want = expected_data(files)
    with mounted(image, "iso9660", work) as at:
        on_disc = tree(at)
        same_files("Linux kernel: every file, name and byte", want, {n: h for n, h in on_disc.items() if n not in GENERATED})
        check("Linux kernel: playlist and guide are there", all(n in on_disc for n in GENERATED), ", ".join(sorted(on_disc)))
        playlist = at / GENERATED[0]
        listed = [line for line in playlist.read_text("utf-8-sig").splitlines() if line and not line.startswith("#")] if playlist.is_file() else []
        mp3s = [f["name"] for f in files if f["name"].endswith(".mp3")]
        check("playlist lists every song in order", listed == mp3s, str(listed))
        if playlist.is_file():
            check_songs_in_order("VLC plays the playlist", vlc(str(playlist), work))
        for f in files:
            if not f["name"].endswith(".mp4"):
                continue
            path = at / "Video" / f["name"]
            frames, pcm = decode(path)
            src_frames, src_pcm = decode(f["source_path"])
            check(f"ffmpeg: {f['name']} decodes whole", frames == src_frames and frames > 0 and pcm == src_pcm,
                  f"{frames} of {src_frames} frames, {seconds_of(pcm):.2f} of {seconds_of(src_pcm):.2f} s")
            heard = seconds_of(vlc(str(path), work))
            check(f"VLC plays {f['name']} to the end", abs(heard - CLIP_SECONDS) < 1.0, f"{heard:.2f} s")
    for tool in ("7z", "bsdtar"):
        got = extracted(tool, image, work)
        same_files(f"{tool}: every file, name and byte", want, {n: h for n, h in got.items() if n not in GENERATED})


def sparse(path: Path, sectors: int) -> Path:
    with open(path, "wb") as f:
        f.truncate(sectors * 2048)
    return path


def data_disc(preset: str, sectors: int, media: dict, work: Path, **options) -> None:
    """A DVD or Blu-ray data Mixtape, made by the server's own splice."""
    import server

    out = work / "out"
    out.mkdir()
    image = sparse(out / "disc.iso", sectors)
    files = staged(media)
    spec = {"out_dir": str(out), "out_iso": str(image), "files": files, "volume_label": "PLAYERS", "preset": preset,
            "zone": "outer", "include_playlist": True, "include_guide": True, **options}
    server._splice_mixtape(spec, lambda _m: None, None, None, None)
    read_data_disc(image, files, work)


def cd_data_disc(zone: str, media: dict, work: Path) -> None:
    """A data CD, made as the server makes it: its data folder, then the engine's cd-generate."""
    files = staged(media)
    image, _geo = build_cd(work, {"files": files, "zone": zone, "include_playlist": True, "include_guide": True,
                                  "out_dir": str(work)}, zone)
    read_data_disc(image, files, work)


def build_cd(work: Path, spec, position: str) -> tuple[Path, dict]:
    import cd_build
    import media_kinds
    import server

    geo = media_kinds.cd_entry_geometry(media_kinds.cd_preset_entry("cd-80"))
    data, picture, image = work / "cd-data", work / "picture.png", work / "picture.iso"
    server._stage_cd_data_dir(data, spec, "PLAYERS")
    ff("-f", "lavfi", "-i", "testsrc=size=1000x1000:rate=1", "-frames:v", "1", picture)
    run(cd_build.cd_generate_argv(picture, image, geo, data_dir=data, file_position=position, volume_label="PLAYERS"), timeout=600)
    return image, geo


# ───────────────────────── DVD-Video ─────────────────────────


def dvd_player_disc(zone: str, media: dict, work: Path) -> None:
    import dvd_geometry
    import dvd_video
    import server

    out = work / "out"
    out.mkdir()
    image = sparse(out / "disc.iso", dvd_geometry.full_image_sectors("dvd-5-120mm", None))
    files = staged(media)[:4]  # the songs and the video; a DVD player disc takes no folder tree
    spec = {"out_dir": str(out), "out_iso": str(image), "files": files, "volume_label": "PLAYERS", "preset": "dvd-5-120mm",
            "zone": zone, "include_playlist": True, "include_guide": True, "keep_originals": True, "tv": "pal", "aspect": "16:9"}
    video_ts = dvd_video.build_video_ts(
        [Path(f["source_path"]) for f in files], work / "dvd", tv="pal", aspect="16:9", names=[f["name"] for f in files])
    vobs = {f"VIDEO_TS/{p.name}": sha(p) for p in video_ts}
    server._splice_mixtape(spec, lambda _m: None, None, None, video_ts)

    want = {**vobs, **expected_data(files)}
    for fstype in ("udf", "iso9660"):
        with mounted(image, fstype, work) as at:
            got = {n: h for n, h in tree(at).items() if n not in GENERATED}
            same_files(f"Linux kernel ({fstype}): every file, name and byte", want, got)
            check(f"Linux kernel ({fstype}): AUDIO_TS folder", (at / "AUDIO_TS").is_dir())

    listing = text(["lsdvd", "-c", image])
    titles = re.findall(r"^Title: (\d+), Length: (\d+):(\d+):(\d+\.\d+) Chapters: (\d+)", listing, re.M)
    lengths = [int(h) * 3600 + int(m) * 60 + float(s) for _, h, m, s, _ in titles]
    music = sum(s for _, _, s in SONGS)
    check("libdvdread (lsdvd): two titles", len(titles) == 2, listing[-600:])
    if len(titles) == 2:
        check("lsdvd: a chapter per song", int(titles[0][4]) == len(SONGS), f"{titles[0][4]} chapters")
        check("lsdvd: title lengths", abs(lengths[0] - music) < 1 and abs(lengths[1] - CLIP_SECONDS) < 1, str(lengths))

    _, pcm = decode(image, "-f", "dvdvideo", "-title", "1")
    check_songs_in_order("ffmpeg (libdvdnav) title 1", pcm)
    frames, pcm = decode(image, "-f", "dvdvideo", "-title", "2")
    check("ffmpeg (libdvdnav) title 2: the whole video", abs(frames - CLIP_SECONDS * 25) <= 3 and abs(tone(pcm, 2) - CLIP_HZ) < 5,
          f"{frames} frames at 25 fps, {seconds_of(pcm):.2f} s, {tone(pcm, 2):.0f} Hz")
    # VLC goes on to the next title by itself, as a player does, so title 1 may be followed by the video.
    pcm = vlc(f"dvdsimple://{image}#1", work)
    music_bytes = music * RATE * 4
    check_songs_in_order("VLC plays DVD title 1", pcm[:music_bytes] if seconds_of(pcm) > music + 1 else pcm)
    if seconds_of(pcm) > music + 1:
        check("VLC goes on to title 2 and plays it whole", abs(seconds_of(pcm) - music - CLIP_SECONDS) < 1.5
              and abs(tone(pcm, music + 2) - CLIP_HZ) < 5, f"{seconds_of(pcm) - music:.2f} s after the songs")
    import shutil as sh
    with mounted(image, "udf", work) as at:
        sh.copyfile(at / "VIDEO_TS/VTS_02_1.VOB", work / "t2.mpg")
    (work / "t2.mpg").chmod(0o644)
    for what, src in (("vob", str(work / "t2.mpg")), ("dvd#2", f"dvd://{image}#2"), ("clip", str(work.parent / "media/mp4/Holiday Clip.mp4"))):
        try:
            print("DIAG heard", what, seconds_of(vlc(src, work)), flush=True)
        except Exception as exc:
            print("DIAG heard", what, str(exc)[-300:], flush=True)
    print("DIAG", text(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time,duration", "-of", "compact", work / "t2.mpg"]), flush=True)
    heard = seconds_of(vlc(f"dvdsimple://{image}#2", work))
    check("VLC plays DVD title 2 to the end", abs(heard - CLIP_SECONDS) < 1, f"{heard:.2f} s")


# ───────────────────────── Blu-ray and AVCHD ─────────────────────────


def movie_disc(preset: str, sectors: int, media: dict, work: Path) -> None:
    import bd_mixtape

    out, job = work / "out", work / "job"
    out.mkdir()
    job.mkdir()
    image = sparse(out / "disc.iso", sectors)
    clip = media["film"]
    spec = {"out_dir": str(out), "out_iso": str(image), "zone": "outer", "preset": preset, "volume_label": "PLAYERS",
            "files": [{"name": clip.name, "source_path": str(clip)}], "estimated_bytes": bd_mixtape.film_plan(
                clip, bd_mixtape.disc_kind(preset))["estimated_bytes"]}
    made: dict[str, str] = {}
    real = bd_mixtape.make_bdmv

    def keep_hashes(*args, **kwargs):
        bdmv = real(*args, **kwargs)
        made.update({name: sha(path) for name, path in bdmv.sources.items()})
        return bdmv

    bd_mixtape.make_bdmv = keep_hashes
    try:
        bd_mixtape.run(spec, job, lambda _m: None)
    finally:
        bd_mixtape.make_bdmv = real

    check("tsMuxeR made a stream", any(n.startswith("BDMV/STREAM/") for n in made), ", ".join(made))
    with mounted(image, "udf", work) as at:
        same_files("Linux kernel (UDF): every file, name and byte", made, tree(at))
        streams = sorted(p for p in (at / "BDMV/STREAM").iterdir())
        check("one film stream", len(streams) == 1, str([p.name for p in streams]))
        frames, pcm = decode(streams[0])
        want_frames = round(FILM_SECONDS * 24000 / 1001)
        check("ffmpeg: the stream decodes whole", abs(frames - want_frames) <= 1 and abs(seconds_of(pcm) - FILM_SECONDS) < 0.5
              and abs(tone(pcm, 2) - CLIP_HZ) < 5,
              f"{frames} of {want_frames} frames, {seconds_of(pcm):.2f} s, {tone(pcm, 2):.0f} Hz")
    same_files("7z: every file, name and byte", made, extracted("7z", image, work))

    info = text(["bd_info", image])
    check("libbluray (bd_info) sees a disc with an index", re.search(r"BluRay detected\s*:\s*yes", info) is not None, info[-600:])
    titles = text(["bd_list_titles", image])
    found = re.findall(r"duration:\s*(\d+):(\d+):(\d+)", titles)
    lengths = [int(h) * 3600 + int(m) * 60 + int(s) for h, m, s in found]
    check("libbluray (bd_list_titles): one title of the film's length",
          len(lengths) == 1 and abs(lengths[0] - FILM_SECONDS) <= 1, titles[-600:])
    pcm = vlc(f"bluray://{image}", work)
    check("VLC (libbluray) plays the disc to the end", abs(seconds_of(pcm) - FILM_SECONDS) < 1 and abs(tone(pcm, 2) - CLIP_HZ) < 5,
          f"{seconds_of(pcm):.2f} s, {tone(pcm, 2):.0f} Hz")


# ───────────────────────── audio CD ─────────────────────────


def audio_cd_disc(media: dict, work: Path) -> None:
    import audio_cd

    image, geo = build_cd(work, None, "inner")
    (work / "meta.json").write_text(json.dumps({"preset": "cd-80", "name": "picture", "media_type": "cd"}))
    marker = audio_cd.make_audio_cd(work, image, media["wavs"], geo, names=[p.name for p in media["wavs"]], album="Players")
    toc, picture = audio_cd.burn_files(work, marker, image)

    print("DIAG", text(["cd-info", "--help"], ok_codes=(0, 1, 100))[-300:], text(["cd-read", "--help"], ok_codes=(0, 1, 100)), flush=True)
    print("DIAG", text(["cd-info", "--no-cddb", "--no-device-info", "-t", toc], ok_codes=(0, 1, 100))[-3000:], flush=True)
    shown = text(["cdrdao", "show-toc", toc])
    modes = re.findall(r"^TRACK\s+\d+\s+Mode\s+(\S+?):", shown, re.M)
    check("cdrdao reads the TOC: three audio tracks, then data", modes == ["AUDIO"] * 3 + ["MODE1"], str(modes) + shown[-900:])
    check("cdrdao: CD-TEXT titles", all(f'"{title}"' in shown for title, _, _ in SONGS[1:]), shown[:900])

    print("DIAG cdinfo", text(["cd-info", "--no-cddb", "--no-device-info", "--toc-file", toc])[-2500:], flush=True)
    info = text(["cd-info", "--no-cddb", "--no-device-info", "--toc-file", toc])
    rows = re.findall(r"^\s*(\d+):\s+\d\d:\d\d:\d\d\s+(\d+)\s+(\S+)", info, re.M)
    tracks = [(int(lsn), kind) for number, lsn, kind in rows]
    check("libcdio (cd-info) sees 4 tracks and the lead-out", len(tracks) == 5, info[-900:])
    if len(tracks) != 5:
        return
    starts = [lsn for lsn, _ in tracks]
    check("cd-info: audio, audio, audio, data", [k for _, k in tracks[:3]] == ["audio"] * 3 and tracks[3][1] != "audio", str(tracks))
    want = [seconds * 75 for _, _, seconds in SONGS]
    want[-1] += audio_cd.SILENCE_SECTORS  # the silence before the data gap belongs to the last song
    got = [starts[i + 1] - starts[i] for i in range(2)]
    check("cd-info: track lengths", got == want[:2] and starts[3] - starts[2] >= want[2], f"{got}, data at {starts[3]}; {want}")

    for i, wav in enumerate(media["wavs"]):
        out = work / f"rip{i + 1}.raw"
        run(["cd-read", "--toc-file", toc, "--mode", "audio", "--start", starts[i], "--number", want[i], "--output-file", out])
        ripped = out.read_bytes()
        # cdrdao's raw audio files are big-endian, and libcdio hands their bytes over as they are
        source = run(["ffmpeg", "-v", "error", "-i", wav, "-f", "s16be", "-ac", "2", "-ar", str(RATE), "-"]).stdout
        check(f"libcdio reads song {i + 1} with every sample", ripped[:len(source)] == source and not ripped[len(source):].strip(b"\0")
              and len(ripped) == want[i] * 2352, f"{len(ripped):,} bytes read, the song has {len(source):,}")
    check("the data track is the picture from where the TOC puts it",
          picture.read_bytes() == image.read_bytes()[marker["picture_start"] * 2048:], f"{picture.stat().st_size:,} bytes")


# ───────────────────────── main ─────────────────────────


def cases(media: dict) -> dict:
    import dvd_geometry

    dvd = dvd_geometry.full_image_sectors("dvd-5-120mm", None)
    out = {}
    for zone in ("outer", "inner", "both", "middle"):
        out[f"dvd-data-{zone}"] = lambda w, z=zone: data_disc("dvd-5-120mm", dvd, media, w, zone=z)
    out["dvd-data-hidden"] = lambda w: data_disc("dvd-5-120mm", dvd, media, w, zone="outer", hidden=True)
    out["bdr-data-both"] = lambda w: data_disc("bdr-25-htl", BD_SECTORS, media, w, zone="both")
    for zone in ("inner", "outer"):
        out[f"cd-data-{zone}"] = lambda w, z=zone: cd_data_disc(z, media, w)
    for zone in ("outer", "inner"):
        out[f"dvd-video-{zone}"] = lambda w, z=zone: dvd_player_disc(z, media, w)
    out["bluray-movie"] = lambda w: movie_disc("bdr-25-htl", BD_SECTORS, media, w)
    out["avchd-movie"] = lambda w: movie_disc("dvd-5-120mm", dvd, media, w)
    out["audio-cd"] = lambda w: audio_cd_disc(media, w)
    return out


def main() -> int:
    global CURRENT
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--app", type=Path, default=Path(__file__).resolve().parents[1] / "app")
    ap.add_argument("--work", type=Path, default=Path("/tmp/mixtape-players"))
    ap.add_argument("--only", nargs="*", help="names of the discs to check")
    opts = ap.parse_args()
    if os.geteuid() != 0:
        ap.error("this mounts images: run it as root in the CI container")
    opts.work.mkdir(parents=True, exist_ok=True)
    opts.work.chmod(0o755)
    os.environ["HOLOBURN_DATA_DIR"] = str(opts.work / "data")
    sys.path.insert(0, str(opts.app))

    media = make_media(opts.work / "media")
    results = {}
    for name, case in cases(media).items():
        if opts.only and name not in opts.only:
            continue
        CURRENT = name
        print(f"== {name}", flush=True)
        work = opts.work / name
        work.mkdir()
        before = len(FAILED)
        try:
            case(work)
        except Exception as exc:  # one broken disc must not hide the others
            traceback.print_exc()
            check("the check ran to the end", False, f"{type(exc).__name__}: {exc}"[:1500])
        results[name] = len(FAILED) - before
        shutil.rmtree(work, ignore_errors=True)

    print("\nSummary")
    for name, bad in results.items():
        print(f"  {name}: {'passed' if not bad else f'{bad} FAILED'}")
    for line in FAILED:
        print(f"FAIL {line}"[:600])
    return 1 if FAILED or not results else 0


if __name__ == "__main__":
    sys.exit(main())
