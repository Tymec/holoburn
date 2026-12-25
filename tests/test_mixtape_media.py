"""Converting audio and video for the Mixtape: probe, bitrate fitting, MP3 and MP4 output, names, the playlist,
the convert endpoint and the playlist that goes on the disc. The media files are tiny and made with ffmpeg."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mixtape_media as mm  # noqa: E402


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, capture_output=True)


def streams(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)


def stream(path: Path, ctype: str) -> dict:
    return next(s for s in streams(path)["streams"] if s["codec_type"] == ctype)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    cover = d / "cover.jpg"
    ff("-f", "lavfi", "-i", "testsrc=size=800x800:rate=1", "-frames:v", "1", str(cover))
    tags = ["-metadata", "title=Tone: A/B", "-metadata", "artist=The Sines", "-metadata", "album=Pure", "-metadata", "track=3/9"]
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:duration=2"]
    # 320 kbps MP3 with tags and a cover, a 128 kbps one, and a FLAC with tags only
    ff(*tone, "-i", str(cover), "-map", "0", "-map", "1", "-c:a", "libmp3lame", "-b:a", "320k", "-c:v", "mjpeg",
       "-id3v2_version", "3", "-disposition:v", "attached_pic", *tags, str(d / "tone320.mp3"))
    ff(*tone, "-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3", *tags, str(d / "tone128.mp3"))
    ff(*tone, *tags, str(d / "tone.flac"))
    ff(*tone, "-metadata", "title=", str(d / "untagged.wav"))
    # Noise keeps the encoder busy, so the size follows the bitrate we ask for and not how easy the picture is.
    noisy = "testsrc2=size={size}:rate={rate}:duration=2,noise=alls=40:allf=t"
    for name, size, rate in (("v720", "1280x720", 25), ("v360", "640x360", 25), ("v60", "640x360", 60), ("small", "320x180", 25)):
        ff("-f", "lavfi", "-i", noisy.format(size=size, rate=rate), "-f", "lavfi", "-i", "sine=frequency=330:duration=2",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / f"{name}.mp4"))
    (d / "notes.txt").write_text("not media")
    return d


# ───────────────────────── probe ─────────────────────────


def test_probe_audio_tags_and_cover(media):
    info = mm.probe(media / "tone320.mp3")
    assert info["kind"] == "audio" and info["has_audio"] and not info["has_video"]
    assert info["has_cover"] and info["cover_index"] is not None  # a cover is not video
    assert info["duration_s"] == pytest.approx(2.0, abs=0.2)
    assert info["tags"] == {"title": "Tone: A/B", "artist": "The Sines", "album": "Pure", "track": 3}
    assert info["audio_codec"] == "mp3" and info["audio_kbps"] == pytest.approx(320, abs=2)
    assert mm.probe(media / "tone.flac")["has_cover"] is False


def test_probe_video(media):
    info = mm.probe(media / "v720.mp4")
    assert info["kind"] == "video" and info["has_video"] and info["has_audio"]
    assert (info["width"], info["height"]) == (1280, 720)
    assert info["fps"] == pytest.approx(25)
    assert info["duration_s"] == pytest.approx(2.0, abs=0.2)
    assert info["has_cover"] is False


def test_probe_rejects_what_is_not_media(media):
    with pytest.raises(mm.MediaError):
        mm.probe(media / "notes.txt")


# ───────────────────────── fitting ─────────────────────────


@pytest.mark.parametrize("budget,seconds,want", [
    (100_000_000, 100, 320),  # lots of room: the cap
    (4_000_000, 100, 320),    # exactly 320
    (3_999_000, 100, 256),    # just under: the step below
    (2_000_000, 100, 160),
    (1_999_999, 100, 128),
    (1_500_000, 100, 96),     # 120 kbps raw -> 96 (rounded down to a step)
    (1_000, 100, 96),         # no room: the floor
    (None, 100, 192),         # no budget: the default
])
def test_fit_audio_kbps_steps(budget, seconds, want):
    assert mm.fit_audio_kbps(seconds, budget) == want


def test_fit_audio_budget_shares_one_bitrate():
    # 3 tracks of 200 s share 12 MB: 600 s -> 160 kbps raw -> 160
    assert mm.fit_audio_budget([200, 200, 200], 12_000_000) == 160
    assert mm.fit_audio_budget([200, 200, 200], 11_900_000) == 128
    assert mm.fit_audio_budget([], 1_000_000) == 192


def test_fit_video_kbps_and_too_long():
    # 100 s in 10 MB: 800 kbps total -> 800*0.97 - 128 = 648
    assert mm.fit_video_kbps(100, 10_000_000) == 648
    assert mm.fit_video_kbps(10, 1_000_000_000) == 8000  # lots of room: the cap
    with pytest.raises(mm.TooLongError, match="too long for the space left"):
        mm.fit_video_kbps(3600, 100_000_000)


def test_target_size_never_upscales_keeps_shape_and_is_even():
    assert mm.target_size(1920, 1080, 720) == (1280, 720)
    assert mm.target_size(320, 180, 720) == (320, 180)
    assert mm.target_size(1001, 563, 2000) == (1000, 562)
    assert mm.target_size(720, 1280, 720) == (406, 720)
    assert mm.target_size(1280, 720, 361) == (640, 360)  # an odd cap becomes even


# ───────────────────────── names and playlist ─────────────────────────


def test_names():
    info = {"tags": {"title": "Tone: A/B", "track": 3}}
    assert mm.audio_name(info, "x.flac") == "03 - Tone A B.mp3"
    assert mm.audio_name({"tags": {"title": "", "track": None}}, "My Song.flac", next_track=7) == "07 - My Song.mp3"
    assert mm.audio_name({"tags": {}}, "..\\..\\a?b*.wav") == "01 - a b.mp3"
    long = mm.audio_name({"tags": {"title": "x" * 200}}, "a.wav")
    assert len(long) <= 60 and long.endswith(".mp3") and long.startswith("01 - ")
    assert mm.video_name({"tags": {"title": "Holiday/2024"}}, "clip.mkv") == "Holiday 2024.mp4"
    assert mm.video_name({"tags": {}}, "Clip One.mkv") == "Clip One.mp4"
    assert mm.video_name({"tags": {"title": "///"}}, "x.mkv") == "Untitled.mp4"
    assert len(mm.video_name({"tags": {"title": "y" * 200}}, "a.mkv")) <= 60
    assert mm.next_track_number(["01 - A.mp3", "05 - B.mp3", "cover.jpg"]) == 6
    assert mm.next_track_number([]) == 1


def test_playlist_text():
    text = mm.build_playlist(["01 - A.mp3", "02 - Ü.mp3"])
    assert text == "#EXTM3U\n01 - A.mp3\n02 - Ü.mp3\n"
    assert text.encode("utf-8")  # plain UTF-8
    assert "playlist.m3u" in mm.build_track_listing(["01 - A.mp3", "02 - B.mp3"])
    assert "playlist.m3u" not in mm.build_track_listing(["01 - A.mp3"], playlist=False)


# ───────────────────────── audio convert ─────────────────────────


def test_audio_convert_to_cbr_mp3_keeps_tags_and_cover(media, tmp_path):
    res = mm.convert_audio(media / "tone320.mp3", tmp_path, source_name="a.mp3", audio_kbps=128)
    out = res["path"]
    assert res["name"] == "03 - Tone A B.mp3" and out.parent == tmp_path and res["kbps"] == 128 and res["copied"] is False
    assert res["in_bytes"] > res["out_bytes"] > 0 and res["kind"] == "audio"
    a = stream(out, "audio")
    assert (a["codec_name"], a["sample_rate"], a["channels"]) == ("mp3", "44100", 2)
    assert int(a["bit_rate"]) == pytest.approx(128_000, rel=0.03)
    info = mm.probe(out)
    assert info["tags"]["title"] == "Tone: A/B" and info["tags"]["artist"] == "The Sines" and info["tags"]["track"] == 3
    assert info["has_cover"]
    assert out.read_bytes()[:4] == b"ID3\x03"  # ID3v2.3
    assert not list(tmp_path.glob("*.part"))


def test_audio_convert_other_format_and_numbering(media, tmp_path):
    res = mm.convert_audio(media / "untagged.wav", tmp_path, source_name="Field Recording.wav", audio_kbps=96, next_track=4)
    assert res["name"] == "04 - Field Recording.mp3"
    assert stream(res["path"], "audio")["channels"] == 2


def test_audio_fit_to_budget_picks_a_step(media, tmp_path):
    # 2 s into 60 kB is 240 kbps raw -> 224
    res = mm.convert_audio(media / "tone.flac", tmp_path, budget_bytes=60_000)
    assert res["kbps"] == 224
    assert int(stream(res["path"], "audio")["bit_rate"]) == pytest.approx(224_000, rel=0.03)
    with pytest.raises(mm.TooLongError, match="too long for the space left"):  # 96 kbps is 24 kB
        mm.convert_audio(media / "tone.flac", tmp_path / "b", budget_bytes=10_000)
    assert not (tmp_path / "b").exists()


def test_source_mp3_at_or_below_the_target_is_copied(media, tmp_path):
    res = mm.convert_audio(media / "tone128.mp3", tmp_path, audio_kbps=192)
    assert res["copied"] is True and res["kbps"] == 128
    assert res["path"].read_bytes() == (media / "tone128.mp3").read_bytes()
    res = mm.convert_audio(media / "tone128.mp3", tmp_path / "same", audio_kbps=128)
    assert res["copied"] is True
    res = mm.convert_audio(media / "tone320.mp3", tmp_path / "down", audio_kbps=256)  # above the target: re-encoded
    assert res["copied"] is False
    assert mm.plan_audio(mm.probe(media / "tone128.mp3"), 0, 100_000_000) == {"kbps": 320, "copy": True}


def test_audio_of_a_video_file_and_no_audio(media, tmp_path):
    res = mm.convert_audio(media / "v360.mp4", tmp_path, audio_kbps=96)
    assert res["name"] == "01 - v360.mp3" and not mm.probe(res["path"])["has_video"]
    with pytest.raises(mm.MediaError, match="no video"):
        mm.convert_video(media / "tone.flac", tmp_path / "x")


# ───────────────────────── video convert ─────────────────────────


def test_video_convert_format(media, tmp_path):
    res = mm.convert_video(media / "v720.mp4", tmp_path, video_kbps=1500, max_height=360, source_name="Clip.mov")
    out = res["path"]
    assert res["name"] == "Clip.mp4" and res["kind"] == "video" and res["kbps"] == 1500
    v, a = stream(out, "video"), stream(out, "audio")
    assert (v["codec_name"], v["profile"], v["pix_fmt"], v["level"]) == ("h264", "High", "yuv420p", 40)
    assert (v["width"], v["height"]) == (640, 360) and v["sample_aspect_ratio"] in ("1:1", None)
    assert (a["codec_name"], a["profile"], a["sample_rate"], a["channels"]) == ("aac", "LC", "48000", 2)
    assert int(a["bit_rate"]) == pytest.approx(128_000, rel=0.15)
    assert not [s for s in streams(out)["streams"] if s["codec_type"] == "subtitle"]
    raw = out.read_bytes()
    assert 0 < raw.find(b"moov") < raw.find(b"mdat")  # faststart
    assert not list(tmp_path.glob("*.part"))


def test_video_is_never_upscaled_and_fps_is_capped(media, tmp_path):
    small = mm.convert_video(media / "small.mp4", tmp_path / "s", video_kbps=500, max_height=720)
    assert (stream(small["path"], "video")["width"], stream(small["path"], "video")["height"]) == (320, 180)
    fast = mm.convert_video(media / "v60.mp4", tmp_path / "f", video_kbps=800)
    fr = stream(fast["path"], "video")["avg_frame_rate"].split("/")
    assert int(fr[0]) / int(fr[1]) == pytest.approx(30, abs=0.5)


@pytest.mark.parametrize("budget", [350_000, 600_000])
def test_video_lands_within_15_percent_of_the_budget(media, tmp_path, budget):
    res = mm.convert_video(media / "v360.mp4", tmp_path, budget_bytes=budget)
    assert abs(res["out_bytes"] - budget) / budget <= 0.15, (res["out_bytes"], budget, res["kbps"])
    assert res["out_bytes"] == res["path"].stat().st_size


def test_video_too_long_for_the_space(media, tmp_path):
    with pytest.raises(mm.TooLongError, match="too long for the space left"):
        mm.convert_video(media / "v360.mp4", tmp_path, budget_bytes=20_000)
    assert not list(tmp_path.glob("*"))


def test_cancel_and_timeout_leave_nothing_behind(media, tmp_path):
    with pytest.raises(mm.MediaCancelled):
        mm.convert_video(media / "v360.mp4", tmp_path, video_kbps=500, cancel=lambda: True)
    with pytest.raises(mm.MediaError, match="took longer"):
        mm.convert_audio(media / "tone.flac", tmp_path, audio_kbps=128, timeout=0)
    with pytest.raises(mm.MediaError, match="ffmpeg failed"):
        mm.convert_audio(media / "tone.flac", tmp_path, audio_kbps=128, info={**mm.probe(media / "tone.flac"), "audio_index": 9})
    assert not list(tmp_path.glob("*"))


# ───────────────────────── server ─────────────────────────


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        c.delete("/api/mixtape/staging")
        yield c
        c.delete("/api/mixtape/staging")


def wait_job(client, job_id, timeout=60):
    job = client.srv.JOBS[job_id]
    end = time.time() + timeout
    while job.finished_at is None and time.time() < end:
        time.sleep(0.05)
    assert job.finished_at is not None, job.logs
    return job


def convert(client, path: Path, name: str, **data):
    with path.open("rb") as f:
        return client.post("/api/mixtape/staging/convert", data=data, files={"file": (name, f.read())})


def test_config_has_include_playlist_on_by_default_and_old_configs_work(client):
    assert client.get("/api/mixtape/staging").json()["include_playlist"] is True
    srv = client.srv
    old = json.loads(srv.MIXTAPE_MANIFEST_FILE.read_text())
    old.pop("include_playlist", None)  # a manifest from before the setting
    srv.MIXTAPE_MANIFEST_FILE.write_text(json.dumps(old))
    assert client.get("/api/mixtape/staging").json()["include_playlist"] is True
    assert client.post("/api/mixtape/staging/config", data={"include_playlist": "false"}).json()["include_playlist"] is False
    assert client.get("/api/mixtape/staging").json()["include_playlist"] is False
    assert client.post("/api/mixtape/staging/config", data={"include_guide": "false"}).json()["include_playlist"] is False  # untouched
    assert client.post("/api/mixtape/staging/config", data={"include_playlist": "true", "include_guide": "true"}).json()["include_playlist"] is True


def test_convert_endpoint_stages_the_file_like_an_upload(client, media):
    r = convert(client, media / "tone.flac", "tone.flac", audio_kbps="128")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["kind"] == "audio"
    job = wait_job(client, body["job_id"])
    assert job.status == "done", job.logs
    conv = job.meta["converted"]
    assert conv["name"] == "03 - Tone A B.mp3" and conv["kind"] == "audio" and conv["kbps"] == 128
    assert conv["in_bytes"] > 0 and conv["out_bytes"] > 0 and conv["seconds"] >= 0
    staged = client.get("/api/mixtape/staging").json()
    assert len(staged["files"]) == 1
    f = staged["files"][0]
    assert f["name"] == conv["name"] and f["folder"] == "Audio" and f["source_type"] == "staged"
    assert f["size_bytes"] == conv["out_bytes"] and job.meta["added"]["id"] == f["id"]
    stored = client.srv._resolve_staged_file_path(f)
    assert stored is not None and stored.suffix == ".mp3" and stored.parent == client.srv.MIXTAPE_FILES_DIR
    assert not list(client.srv.MIXTAPE_CONVERT_DIR.glob("*"))  # the work folder is gone
    # the next track gets the next number when it has no track tag
    r = convert(client, media / "untagged.wav", "Next.wav", audio_kbps="96")
    assert wait_job(client, r.json()["job_id"]).meta["converted"]["name"] == "04 - Next.mp3"


def test_convert_endpoint_video_uses_the_room_left_on_the_disc(client, media):
    r = convert(client, media / "v360.mp4", "Clip.mp4", kind="video", max_height="240")
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json()["job_id"])
    assert job.status == "done", job.logs
    f = client.get("/api/mixtape/staging").json()["files"][0]
    assert f["name"] == "Clip.mp4" and f["folder"] == "Video"
    assert stream(client.srv._resolve_staged_file_path(f), "video")["height"] == 240
    assert job.meta["converted"]["kbps"] == 8000  # a whole disc of room for 2 s: the cap


def test_convert_endpoint_refuses_bad_requests(client, media):
    assert convert(client, media / "notes.txt", "notes.txt").status_code == 400
    assert convert(client, media / "tone.flac", "t.flac", kind="video").status_code == 400
    assert convert(client, media / "tone.flac", "t.flac", kind="movie").status_code == 400
    assert convert(client, media / "tone.flac", "t.flac", audio_kbps="5000").status_code == 400
    r = convert(client, media / "v360.mp4", "c.mp4", budget_bytes="20000")
    assert r.status_code == 400 and "too long for the space left" in r.json()["detail"]
    assert convert(client, media / "tone.flac", "t.flac", budget_bytes="0").status_code == 400
    assert client.get("/api/mixtape/staging").json()["files"] == []
    assert not list(client.srv.MIXTAPE_CONVERT_DIR.glob("*"))


def test_cancelled_convert_stages_nothing(client, media, monkeypatch):
    def slow(*a, **kw):
        end = time.time() + 20
        while not kw["cancel"]() and time.time() < end:
            time.sleep(0.02)
        raise mm.MediaCancelled("Cancelled.")

    monkeypatch.setattr(mm, "convert_audio", slow)
    r = convert(client, media / "tone.flac", "t.flac", audio_kbps="128")
    job_id = r.json()["job_id"]
    time.sleep(0.3)
    assert client.post(f"/api/jobs/{job_id}/cancel").json()["status"] == "cancelled"
    job = wait_job(client, job_id)
    assert job.status == "cancelled"
    assert client.get("/api/mixtape/staging").json()["files"] == []
    assert not list(client.srv.MIXTAPE_CONVERT_DIR.glob("*"))


@pytest.fixture()
def splice(client, monkeypatch, tmp_path):
    """Run the build step with the real ISO writer replaced by one that records what it was given."""
    seen = {}

    def fake(**kw):
        seen["inputs"] = kw["inputs"]
        return {"volume_label": "V", "zone": "outer", "file_count": len(kw["inputs"]), "data_bytes": 0,
                "data_band_mm": [0, 0], "holo_band_mm": [0, 0], "verified": True}

    monkeypatch.setattr(client.srv, "splice_mixtape_into_iso", fake)

    def run():
        out = tmp_path / "out"
        out.mkdir(exist_ok=True)
        spec = client.srv._prepare_mixtape_splice_spec(out, out / "d.iso", "dvd-5-120mm", "H", force_enabled=True)
        client.srv._execute_mixtape_splice_sync(spec, lambda m: None)
        return {(i.folder, i.name): i for i in seen["inputs"]}

    return run


def stage(client, media, name, src="tone128.mp3"):
    with (media / src).open("rb") as f:
        r = client.post("/api/mixtape/staging/upload", files={"files": (name, f.read())})
    assert r.status_code == 200, r.text


def test_playlist_and_track_list_are_made_at_build_time(client, media, splice):
    client.post("/api/mixtape/staging/config", data={"player_auto": "false"})  # a data disc, also where dvdauthor is installed
    stage(client, media, "02 - B.mp3")
    assert ("Audio", "playlist.m3u") not in splice()  # one track: no playlist
    stage(client, media, "01 - A.mp3")
    stage(client, media, "cover.jpg", src="notes.txt")  # not an MP3: not listed
    files = splice()
    pl = files[("Audio", "playlist.m3u")]
    assert pl.inline_bytes == b"#EXTM3U\n01 - A.mp3\n02 - B.mp3\n"
    guide = files[("Extras", "HOLOGRAM-GUIDE.txt")].inline_bytes.decode("utf-8")
    assert "TRACKS" in guide and "1. 01 - A" in guide and "2. 02 - B" in guide
    # off: no playlist, the guide still lists the tracks
    client.post("/api/mixtape/staging/config", data={"include_playlist": "false"})
    files = splice()
    assert ("Audio", "playlist.m3u") not in files
    assert "playlist.m3u" not in files[("Extras", "HOLOGRAM-GUIDE.txt")].inline_bytes.decode("utf-8")
    assert "2. 02 - B" in files[("Extras", "HOLOGRAM-GUIDE.txt")].inline_bytes.decode("utf-8")


def test_convert_panel_is_wired():
    """The Mixtape tab has the converter block and the playlist checkbox, and the script talks to the same endpoint and field."""
    html = (ROOT / "app/static/index.html").read_text()
    js = (ROOT / "app/static/app.js").read_text()
    for el in ("mixtape-convert-file", "mixtape-convert-quality", "btn-mixtape-convert", "btn-mixtape-convert-cancel", "mixtape-include-playlist"):
        assert f'id="{el}"' in html and f"#{el}" in js, el
    assert "/api/mixtape/staging/convert" in js and "include_playlist" in js


def test_plan_video_fit_never_exceeds_source_bitrate():
    info = {"has_video": True, "duration_s": 20.0, "width": 1280, "height": 720, "fps": 30.0, "size_bytes": 400_000}
    plan = mm.plan_video(info, 0, 720, 4_000_000_000)
    assert plan["kbps"] == mm.VIDEO_MIN_KBPS  # the source is ~160 kbps: no point going above the floor
    big = dict(info, size_bytes=200_000_000)
    assert mm.plan_video(big, 0, 720, 4_000_000_000)["kbps"] == mm.VIDEO_MAX_KBPS


def test_auto_audio_that_cannot_fit_is_refused(client, media):
    """96 kbps is the floor: a long file in a little room is refused before the job, not staged over the limit."""
    with (media / "tone.flac").open("rb") as f:
        r = client.post("/api/mixtape/staging/convert", files={"file": ("tone.flac", f)}, data={"budget_bytes": "1000"})
    assert r.status_code == 400 and "too long" in r.json()["detail"], r.text


def test_convert_keeps_the_chosen_folder(client, media):
    with (media / "tone.flac").open("rb") as f:
        r = client.post("/api/mixtape/staging/convert", files={"file": ("tone.flac", f)}, data={"folder": "Extras"})
    wait_job(client, r.json()["job_id"])
    assert [i["folder"] for i in client.srv._load_mixtape_staging()["files"]] == ["Extras"]
