"""The media folder: browsing never leaves it, and an album becomes staged songs plus a cover in the Asset Library."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import func, run  # noqa: E402
from test_mixtape_media import client, wait_job  # noqa: E402,F401

import media_folder as mf  # noqa: E402
import mixtape_media as mm  # noqa: E402


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, capture_output=True)


def tone(path: Path, title: str = "", track: int = 0, *codec: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tags = ["-metadata", f"title={title}", "-metadata", "artist=The Sines", "-metadata", "album=Pure Tones"] if title else []
    ff("-f", "lavfi", "-i", "sine=frequency=440:duration=2", *tags, *(["-metadata", f"track={track}"] if track else []), *codec, str(path))


@pytest.fixture(scope="module")
def music(tmp_path_factory):
    top = tmp_path_factory.mktemp("media")
    root = top / "music"
    a = root / "The Sines" / "Pure Tones"
    tone(a / "CD1" / "b.flac", "First", 1)  # the tags, not the file names, give the order
    tone(a / "CD1" / "a.flac", "Second", 2)
    tone(a / "CD2" / "x.flac", "Third", 1)
    Image.new("RGB", (900, 900), (200, 30, 30)).save(a / "Folder.JPG", "JPEG")
    plain = root / "The Sines" / "Demos"
    for name in ("10 last.wav", "2 middle.wav", "1 start.wav"):
        tone(plain / name)
    emb = root / "Embedded"
    emb.mkdir()
    ff("-f", "lavfi", "-i", "sine=duration=2", "-i", str(a / "Folder.JPG"), "-map", "0", "-map", "1", "-c:a", "libmp3lame",
       "-b:a", "128k", "-c:v", "mjpeg", "-id3v2_version", "3", "-disposition:v", "attached_pic", str(emb / "one.mp3"))
    (root / "Broken").mkdir()
    (root / "Broken" / "bad.flac").write_bytes(b"not music")
    (root / ".hidden").mkdir()
    (root / "...And Dots").mkdir()
    tone(root / "...And Dots" / "...one.wav")
    (top / "secret").mkdir()
    tone(top / "secret" / "s.wav")
    (root / "way out").symlink_to(top / "secret")
    (root / "Demos link").symlink_to(plain)
    (plain / "leak.wav").symlink_to(top / "secret" / "s.wav")
    return root


@pytest.fixture()
def media(client, music, monkeypatch):  # noqa: F811
    monkeypatch.setattr(client.srv, "MEDIA_DIR", music)
    return client


def add(c, path, **data):
    return c.post("/api/media/album", data={"path": path, **data})


def staged(c):
    return c.get("/api/mixtape/staging").json()


# ───────────────────────── browsing ─────────────────────────


def test_not_set_up(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(client.srv, "MEDIA_DIR", None)
    r = client.get("/api/media/browse")
    assert r.status_code == 200 and r.json()["configured"] is False
    assert add(client, "x").status_code == 409 and client.get("/api/media/cover").status_code == 409


def test_browse_lists_folders_and_the_album(media):
    top = media.get("/api/media/browse").json()
    assert top["folders"] == ["...And Dots", "Broken", "Demos link", "Embedded", "The Sines"]  # no hidden one, no link that leads out
    assert top["album"] is None and top["parent"] is None
    d = media.get("/api/media/browse", params={"path": "The Sines/Pure Tones"}).json()
    assert d["parent"] == "The Sines" and d["folders"] == ["CD1", "CD2"]
    assert (d["album"]["title"], d["album"]["artist"], d["album"]["track_count"], d["album"]["has_cover"]) == ("Pure Tones", "The Sines", 3, True)
    plain = media.get("/api/media/browse", params={"path": "The Sines/Demos"}).json()["album"]
    assert plain["title"] == "Demos" and plain["tracks"] == ["1 start.wav", "2 middle.wav", "10 last.wav"]  # and not leak.wav


def test_names_that_start_with_dots_or_are_not_utf8(media, tmp_path, monkeypatch):
    dots = media.get("/api/media/browse", params={"path": "...And Dots"}).json()
    assert dots["album"]["tracks"] == ["...one.wav"]
    try:
        os.mkdir(os.fsencode(tmp_path) + b"/Bj\xf6rk")
    except OSError:
        pytest.skip("this file system takes UTF-8 names only")
    tone(tmp_path / "ok.wav")
    monkeypatch.setattr(media.srv, "MEDIA_DIR", tmp_path)
    r = media.get("/api/media/browse")
    assert r.status_code == 200 and r.json()["folders"] == [] and r.json()["album"]["track_count"] == 1
    assert wait_job(media, add(media, "").json()["job_id"]).status == "done"  # an album in the media folder itself
    os.rename(tmp_path / "ok.wav", os.fsencode(tmp_path) + b"/\xf6.wav")
    assert media.get("/api/media/browse").status_code == 200
    r = add(media, "")
    assert r.status_code == 400 and "Rename" in r.json()["detail"]


def test_a_cancel_after_the_songs_are_in_is_refused(media, monkeypatch):
    in_cover, go = threading.Event(), threading.Event()

    def cover(*a):
        in_cover.set()
        go.wait(10)

    monkeypatch.setattr(media.srv, "_import_album_cover", cover)
    job_id = add(media, "Embedded").json()["job_id"]
    assert in_cover.wait(20)
    media.post(f"/api/jobs/{job_id}/cancel")
    go.set()
    assert wait_job(media, job_id).status == "done" and len(staged(media)["files"]) == 1


def test_track_100_comes_after_track_11_in_the_playlist():
    names = [f"{n:02d} - x.mp3" for n in range(1, 121)]
    assert sorted(reversed(names), key=mf.natural_key) == names


def test_an_album_can_use_both_limited_rings(client):  # noqa: F811
    client.post("/api/mixtape/staging/config", data={"zone": "both", "outer_max_mb": "300", "inner_max_mb": "300"})
    try:
        free = client.srv._mixtape_free_bytes
        one, many = free("dvd-5-120mm"), free("dvd-5-120mm", [(False, 200.0)] * 20, 0.05)
        assert one == 300_000_000 and 500_000_000 < many <= 600_000_000
    finally:
        client.post("/api/mixtape/staging/config", data={"zone": "outer", "outer_max_mb": "0", "inner_max_mb": "0"})


@pytest.mark.parametrize("path", ["..", "../secret", "The Sines/../../secret", "way out", ".hidden", "nope", "Embedded/one.mp3", "a\0b", "/etc"])
def test_nothing_outside_the_folder_can_be_reached(media, path):
    assert media.get("/api/media/browse", params={"path": path}).status_code == 404
    assert media.get("/api/media/cover", params={"path": path}).status_code == 404
    assert add(media, path).status_code == 404


def test_a_share_that_is_not_mounted_says_so(media, monkeypatch, tmp_path):
    monkeypatch.setattr(media.srv, "MEDIA_DIR", tmp_path / "gone")
    r = media.get("/api/media/browse")
    assert r.status_code == 400 and "mounted" in r.json()["detail"]


def test_cover_from_a_file_and_from_the_first_track(media):
    for path in ("The Sines/Pure Tones", "Embedded"):
        r = media.get("/api/media/cover", params={"path": path})
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        with Image.open(io.BytesIO(r.content)) as im:
            assert im.format == "JPEG" and im.size == (600, 600)
    assert media.get("/api/media/cover", params={"path": "The Sines/Demos"}).status_code == 404


def test_a_broken_cover_file_falls_back_or_is_none(tmp_path):
    tone(tmp_path / "al" / "1.wav")
    (tmp_path / "al" / "cover.jpg").write_bytes(b"\xff\xd8 not a picture")
    assert mf.cover_jpeg(tmp_path, "al", 600) is None


# ───────────────────────── adding an album ─────────────────────────


def test_album_is_converted_numbered_and_staged_together(media, music):
    media.post("/api/mixtape/staging/config", data={"volume_label": "HOLOBURN_MIXTAPE"})
    before = {p: p.stat().st_mtime_ns for p in music.rglob("*") if p.is_file()}
    r = add(media, "The Sines/Pure Tones")
    assert r.status_code == 200, r.text
    job = wait_job(media, r.json()["job_id"])
    assert job.status == "done", job.logs
    d = staged(media)
    assert [f["name"] for f in d["files"]] == ["01 - First.mp3", "02 - Second.mp3", "03 - Third.mp3"]
    assert {f["folder"] for f in d["files"]} == {"Audio"} and d["volume_label"] == "Pure Tones" and d["enabled"] is True
    done = job.meta["album_added"]
    assert done["count"] == 3 and done["kbps"] == 320
    assert "[convert] 100%" in job.logs
    item = next(i for i in media.get("/api/library").json()["items"] if i["id"] == done["cover_item_id"])
    assert item["name"] == "Pure Tones cover" and item["kind"] == "image"
    assert not Path(job.meta["work_dir"]).exists()
    media.delete("/api/mixtape/staging")
    assert wait_job(media, add(media, "Embedded").json()["job_id"]).status == "done"
    assert staged(media)["volume_label"] == "Embedded"  # the last album's name goes, one the owner typed would stay
    assert before == {p: p.stat().st_mtime_ns for p in music.rglob("*") if p.is_file()}  # the music is only read


def test_original_files_go_on_after_what_is_staged(media, music):
    assert media.post("/api/mixtape/staging/config", data={"volume_label": "MINE"}).status_code == 200
    assert wait_job(media, add(media, "Embedded", audio_kbps="128").json()["job_id"]).status == "done"
    job = wait_job(media, add(media, "The Sines/Demos", keep_files="true").json()["job_id"])
    assert job.status == "done", job.logs
    d = staged(media)
    assert [f["name"] for f in d["files"]] == ["01 - one.mp3", "02 - 1 start.wav", "03 - 2 middle.wav", "04 - 10 last.wav"]
    assert d["files"][1]["size_bytes"] == (music / "The Sines" / "Demos" / "1 start.wav").stat().st_size
    assert d["volume_label"] == "MINE" and job.meta["album_added"]["cover_item_id"] is None


def test_an_album_that_fails_or_is_cancelled_adds_nothing(media, monkeypatch):
    job = wait_job(media, add(media, "Broken").json()["job_id"])
    assert job.status == "failed" and any("bad.flac" in line for line in job.logs)
    monkeypatch.setattr(media.srv, "_mixtape_free_bytes", lambda *a: 50_000)
    job = wait_job(media, add(media, "The Sines/Pure Tones").json()["job_id"])
    assert job.status == "failed" and any("does not fit" in line for line in job.logs)
    monkeypatch.undo()
    assert staged(media)["files"] == []


def test_cancel_in_the_middle_adds_nothing(media, monkeypatch):
    real, seen = mm.convert_audio, []

    def convert(src, out, **kw):
        res = real(src, out, **kw)
        if not seen:
            seen.append(src)
            assert posted.wait(10)
            assert media.post(f"/api/jobs/{job_id[0]}/cancel").status_code == 200
        return res

    job_id: list[str] = []
    posted = threading.Event()  # the job starts before its id is known here
    monkeypatch.setattr(mm, "convert_audio", convert)
    r = add(media, "The Sines/Pure Tones")
    job_id.append(r.json()["job_id"])
    posted.set()
    job = wait_job(media, job_id[0])
    assert job.status == "cancelled", job.logs
    assert len(seen) == 1 and staged(media)["files"] == [] and not Path(job.meta["work_dir"]).exists()


def test_bad_requests(media):
    assert add(media, "Embedded", audio_kbps="5000").status_code == 400
    r = add(media, "The Sines")
    assert r.status_code == 400 and "no music" in r.json()["detail"]


def test_one_bitrate_is_shared_by_all_tracks(client):  # noqa: F811
    song = {"duration_s": 240.0, "size_bytes": 30_000_000, "has_cover": False, "audio_codec": "flac", "has_video": False, "audio_kbps": None}
    plan = client.srv._plan_album
    assert plan([song] * 24, 0, False, 4_000_000_000)[0] == 320
    kbps, need = plan([song] * 24, 0, False, 150_000_000)
    assert kbps == 192 and need <= 150_000_000
    with pytest.raises(mm.MediaError, match="720 MB"):
        plan([song] * 24, 0, True, 150_000_000)
    art = {**song, "duration_s": 200.0, "audio_codec": "mp3", "audio_kbps": 320.0, "size_bytes": 16_000_000, "has_cover": True}
    assert plan([art] * 12, 0, False, 100_000_000)[0] == 256  # big embedded covers: smaller to convert than to copy
    small = {**song, "audio_codec": "mp3", "audio_kbps": 128.0, "size_bytes": 3_840_000}  # copied as it is
    assert plan([small] * 10, 320, False, 50_000_000)[1] < 39_000_000


# ───────────────────────── the page ─────────────────────────


def test_folder_list_and_breadcrumbs():
    run(func("mediaCrumbsHtml") + func("mediaFoldersHtml") + r"""
const s = { path: "A", folders: ["One", "Two"], total: 2, album: null, busy: false };
check(mediaFoldersHtml(s, "").includes('data-path="A/One"'), "path of a folder");
check(!mediaFoldersHtml(s, "tw").includes("One"), "filter");
check(mediaFoldersHtml(s, "zzz").includes("No folder matches"), "no match");
check(mediaFoldersHtml({ ...s, folders: [], total: 0 }, "").includes("no music"), "empty folder");
check(mediaFoldersHtml({ ...s, total: 9 }, "").includes("first 2 of 9"), "cut list");
const c = mediaCrumbsHtml("A/B");
check(c.includes('data-path=""') && c.includes('data-path="A"') && c.includes('data-path="A/B" aria-current="location"'), "crumbs");
""")
