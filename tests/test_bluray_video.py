"""Making a Blu-ray movie folder from a video (app/bluray_video.py): the copy or re-encode rules, the ffmpeg command and
tsMuxeR's .meta file, cancel and missing tools. The last test makes a real disc image and is skipped without tsMuxeR and
libbluray's bd_list_titles. Run from the repo root:  .venv/bin/python -m pytest tests/test_bluray_video.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import bluray_video as bv  # noqa: E402
import udf250  # noqa: E402
from mixtape_media import MediaCancelled, MediaError  # noqa: E402


def vstream(**kw):
    s = {"index": 0, "codec_type": "video", "codec_name": "h264", "profile": "High", "level": 41, "pix_fmt": "yuv420p",
         "width": 1920, "height": 1080, "sample_aspect_ratio": "1:1", "field_order": "progressive",
         "avg_frame_rate": "24000/1001", "color_space": "bt709"}
    return {**s, **kw}


def astream(index=1, codec="ac3", channels=2, hz=48000, **kw):
    return {"index": index, "codec_type": "audio", "codec_name": codec, "channels": channels, "sample_rate": str(hz), **kw}


def probed(video=None, *audio, duration=5400, keys=True, **fmt):
    doc = {"format": {"duration": str(duration), "format_name": "matroska,webm", **fmt}, "streams": [video or vstream(), *audio]}
    if keys:
        doc["keyframes"] = {"max_gap_s": 1.001, "video_bytes": 8_000_000 // 8 * duration, "peak_kbps": 20000}
    return doc


def test_a_file_in_blu_ray_shape_is_copied():
    plan = bv.plan_video(probed(None, astream(bit_rate="448000", tags={"language": "eng"}), astream(2, "dts", 6)))
    assert plan["video"]["action"] == "copy" and plan["video"]["kbps"] == 8000 and plan["reasons"] == []
    assert [(a["action"], a["codec"], a["lang"]) for a in plan["audio"]] == [("copy", "ac3", "eng"), ("copy", "dts", None)]
    assert plan["chapter_minutes"] == 10
    assert plan["estimated_bytes"] == pytest.approx((8000 + 448 + 1536) * 125 * 5400 * 1.06, rel=0.001)


@pytest.mark.parametrize("change, words", [
    ({"codec_name": "hevc"}, "only H.264"),
    ({"profile": "High 10"}, "profile"),
    ({"pix_fmt": "yuv444p"}, "colour format"),
    ({"level": 51}, "level"),
    ({"height": 800}, "not a Blu-ray frame size"),
    ({"avg_frame_rate": "30/1"}, "not a Blu-ray format"),
    ({"avg_frame_rate": "25/1"}, "not a Blu-ray format"),  # 1080 at 25 is only allowed as 50i
    ({"sample_aspect_ratio": "4:3"}, "pixel shape"),
    ({"side_data_list": [{"rotation": -90}]}, "rotated"),
    ({"color_transfer": "smpte2084"}, "HDR"),
    ({"bit_rate": "55000000"}, "over 40 Mbps"),
])
def test_why_the_picture_is_converted(change, words):
    plan = bv.plan_video(probed(vstream(**change)))
    assert plan["video"]["action"] == "encode"
    assert len(plan["reasons"]) == 1 and words in plan["reasons"][0]


def test_key_frames_decide_copy():
    doc = probed()
    doc["keyframes"]["max_gap_s"] = 8.0
    assert "8.0 s apart" in bv.plan_video(doc)["reasons"][0]
    assert "could not be checked" in bv.plan_video(probed(keys=False))["reasons"][0]


@pytest.mark.parametrize("video, expect", [
    # size, fps, field order -> frame, rate, interlacing
    ((1920, 800, "25/1", "progressive"), (1920, 1080, "25", "fake")),
    ((3840, 2160, "30/1", "progressive"), (1920, 1080, "30000/1001", "fake")),
    ((1920, 1080, "60/1", "progressive"), (1920, 1080, "60000/1001", "weave")),
    ((1280, 720, "25/1", "progressive"), (1280, 720, "50", None)),
    ((640, 480, "30000/1001", "progressive"), (1280, 720, "60000/1001", None)),
    ((720, 576, "25/1", "tt"), (1280, 720, "50", None)),
    ((1920, 1080, "25/1", "tt"), (1920, 1080, "25", "tff")),
    ((1440, 1080, "30000/1001", "bb"), (1440, 1080, "30000/1001", "bff")),
    ((1920, 1080, "15/1", "progressive"), (1920, 1080, "24000/1001", None)),
    ((1920, 1080, "24/1", "progressive"), (1920, 1080, "24", None)),
])
def test_format_of_a_converted_picture(video, expect):
    width, height, rate, order = video
    par = "4:3" if width == 1440 else "1:1"
    plan = bv.plan_video(probed(vstream(codec_name="mpeg2video", width=width, height=height, avg_frame_rate=rate,
                                        field_order=order, sample_aspect_ratio=par)))["video"]
    assert (plan["width"], plan["height"], plan["rate"], plan["interlace"]) == expect
    assert plan["fit"][0] <= plan["width"] and plan["fit"][1] <= plan["height"]


def test_black_bars_and_turned_pictures():
    assert bv.plan_video(probed(vstream(height=800, codec_name="vp9")))["video"]["fit"] == (1920, 800)
    turned = vstream(width=1280, height=720, side_data_list=[{"rotation": 90}])
    assert bv.plan_video(probed(turned))["video"]["fit"] == (608, 1080)


@pytest.mark.parametrize("stream, action, codec, kbps", [
    (astream(codec="aac", channels=2), "encode", "ac3", 256),
    (astream(codec="aac", channels=1), "encode", "ac3", 192),
    (astream(codec="opus", channels=8), "encode", "ac3", 640),
    (astream(codec="eac3", channels=6), "encode", "ac3", 640),
    (astream(codec="truehd", channels=8), "encode", "ac3", 640),
    (astream(codec="ac3", hz=44100), "encode", "ac3", 256),
    (astream(codec="dts", channels=6, hz=44100), "encode", "ac3", 640),
    (astream(codec="pcm_s16le", channels=2), "encode", "lpcm", 1536),
    (astream(codec="pcm_s24le", channels=6, bits_per_sample=24), "encode", "lpcm", 6912),
    (astream(codec="pcm_s16le", channels=4), "encode", "ac3", 640),
])
def test_sound_tracks(stream, action, codec, kbps):
    plan = bv.plan_video(probed(None, stream))
    track = plan["audio"][0]
    assert (track["action"], track["codec"], track["kbps"]) == (action, codec, kbps)
    assert track["channels"] <= 6 and track["reason"] and len(plan["reasons"]) == 1


def test_avchd_keeps_within_a_dvds_limits():
    plan = bv.plan_video(probed(vstream(codec_name="hevc"), astream(codec="dts", channels=6)), kind="avchd", video_kbps=30000)
    assert plan["video"]["kbps"] == 15000 and plan["audio"][0]["codec"] == "ac3"
    assert "AVCHD" in plan["audio"][0]["reason"]


@pytest.mark.parametrize("doc, words", [
    ({"format": {"duration": "10"}, "streams": [astream(0)]}, "no video"),
    ({"format": {"duration": "10"}, "streams": [vstream(disposition={"attached_pic": 1}), astream()]}, "no video"),
    (probed(vstream(codec_tag_string="encv")), "copy-protected"),
    (probed(format_name="hls"), "playlist"),
    (probed(duration=0), "not a moving picture"),
    (probed(vstream(width=0)), "size"),
])
def test_unusable_input(doc, words):
    with pytest.raises(MediaError, match=words):
        bv.plan_video(doc)


def test_encode_command_for_a_converted_file(tmp_path):
    plan = bv.plan_video(probed(vstream(height=800, avg_frame_rate="25/1"), astream(codec="aac", channels=6), astream(2, "pcm_s24le")))
    cmd = bv.encode_command(plan, "-i evil.mkv", tmp_path / "out.m2ts")
    assert cmd[cmd.index("-i") + 1] == f"file:{Path('-i evil.mkv').absolute()}"
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
    params = cmd[cmd.index("-x264-params") + 1].split(":")
    for want in ("bluray-compat=1", "slices=4", "keyint=25", "open-gop=0", "vbv-maxrate=40000", "vbv-bufsize=30000", "fake-interlaced=1"):
        assert want in params
    assert cmd[cmd.index("-level:v") + 1] == "4.1"
    assert "pad=1920:1080" in cmd[cmd.index("-vf") + 1]
    assert cmd[cmd.index("-c:a:0") + 1] == "ac3" and cmd[cmd.index("-b:a:0") + 1] == "640k"
    assert cmd[cmd.index("-c:a:1") + 1] == "pcm_bluray" and cmd[-1].endswith("out.m2ts")


def test_encode_command_copies():
    cmd = bv.encode_command(bv.plan_video(probed(None, astream())), "a.mkv", "out.m2ts")
    assert cmd[cmd.index("-c:v") + 1] == "copy" and cmd[cmd.index("-c:a:0") + 1] == "copy"
    assert "-vf" not in cmd and "libx264" not in cmd


def test_meta_file(tmp_path):
    plan = bv.plan_video(probed(None, astream(tags={"language": "eng"}), astream(2, "pcm_s16le", tags={"language": 'x", y'}), duration=600))
    text = bv.write_meta(plan, tmp_path / "movie.meta", delays=[-5, 0])
    assert (tmp_path / "movie.meta").read_text() == text
    lines = text.splitlines()
    assert lines[0].startswith("MUXOPT ") and "--blu-ray" in lines[0] and "--auto-chapters=5" in lines[0]
    assert lines[1] == 'V_MPEG4/ISO/AVC, "source.m2ts", insertSEI, contSPS, track=4113'
    assert lines[2] == 'A_AC3, "source.m2ts", track=4352, lang=eng, timeshift=-5ms'
    assert lines[3] == 'A_LPCM, "audio1.w64"'  # a language that is not three letters is dropped
    assert "--avchd" in bv.write_meta(bv.plan_video(probed(), kind="avchd"), tmp_path / "a.meta")


@pytest.mark.parametrize("name", ['a".m2ts', "a\nA_AC3, x", "a, b.m2ts", "../x.m2ts", ""])
def test_meta_file_takes_no_unsafe_name(tmp_path, name):
    with pytest.raises(MediaError):
        bv.write_meta(bv.plan_video(probed()), tmp_path / "movie.meta", source=name)


def test_missing_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(bv.shutil, "which", lambda t: None if t == bv.TSMUXER else t)
    assert not bv.tools_available()
    with pytest.raises(MediaError, match="tsMuxeR is not installed"):
        bv.make_bdmv(tmp_path / "a.mkv", tmp_path / "work")


def test_cancel_before_anything_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(bv.shutil, "which", lambda t: t)
    (tmp_path / "a.mkv").write_bytes(b"x")
    with pytest.raises(MediaCancelled):
        bv.make_bdmv(tmp_path / "a.mkv", tmp_path / "work", cancel=lambda: True)
    assert not (tmp_path / "work").exists()


def fake_tool(tmp_path, monkeypatch, script):
    tool = tmp_path / "tool"
    tool.write_text(f"#!/bin/sh\n{script}\n")
    tool.chmod(0o755)
    monkeypatch.setattr(bv, "TSMUXER", str(tool))


def test_tsmuxer_cancel_progress_and_errors(tmp_path, monkeypatch):
    fake_tool(tmp_path, monkeypatch, "echo '40.0% complete'; exec sleep 30")
    seen: list[float] = []
    with pytest.raises(MediaCancelled):
        bv._run_tsmuxer(tmp_path, 30, lambda: bool(seen), seen.append)
    assert seen == [0.4]
    with pytest.raises(MediaError, match="too long"):
        bv._run_tsmuxer(tmp_path, 0.3, None, None)
    fake_tool(tmp_path, monkeypatch, "echo \"Can't detect stream type\"; exit 3")
    with pytest.raises(MediaError, match="Can't detect stream type"):
        bv._run_tsmuxer(tmp_path, 30, None, None)


needs_tools = pytest.mark.skipif(not (bv.tools_available() and shutil.which("bd_list_titles")),
                                 reason="needs ffmpeg, ffprobe, tsMuxeR and bd_list_titles")


@needs_tools
def test_a_real_disc(tmp_path):
    src = tmp_path / 'my "film", track=1.mkv'
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24000/1001:d=6",
                    "-f", "lavfi", "-i", "sine=r=48000:d=6", "-map", "0", "-map", "1", "-map", "1",
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-x264-params", "keyint=24:min-keyint=1",
                    "-c:a:0", "aac", "-c:a:1", "pcm_s24le", str(src)], check=True)
    seen: list[float] = []
    disc = bv.make_bdmv(src, tmp_path / "work", progress=seen.append)
    assert disc.plan["video"]["action"] == "copy" and [a["codec"] for a in disc.plan["audio"]] == ["ac3", "lpcm"]
    assert seen == sorted(seen) and seen[-1] == 1.0
    assert [p.name for p in (tmp_path / "work").iterdir()] == ["disc"]
    assert "BDMV/index.bdmv" in disc.sources and "CERTIFICATE/BACKUP" in disc.folders

    sectors = 32 * 1024  # 64 MiB, sparse
    layout = udf250.build_udf250(disc.files, sectors, "TEST", folders=disc.folders)
    image = tmp_path / "disc.iso"
    with open(image, "wb") as f:
        f.truncate(sectors * udf250.SECTOR)
        for start, data in layout.pieces.items():
            f.seek(start * udf250.SECTOR)
            f.write(data)
        for path, (start, size) in layout.files.items():
            if size:
                f.seek(start * udf250.SECTOR)
                f.write(disc.sources["/".join(path)].read_bytes())
    out = subprocess.run(["bd_list_titles", str(image)], capture_output=True, text=True, check=True).stdout
    assert "duration: 00:00:06" in out and "V:1 A:2" in out
