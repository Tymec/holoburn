"""An album uploaded as a folder becomes staged songs in order, plus a cover in the Asset Library."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
from pathlib import Path, PurePosixPath as P

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import block, func, run  # noqa: E402
from test_mixtape_media import client, wait_job  # noqa: E402,F401

import album as al  # noqa: E402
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
    return root


def add(c, folder: Path, **data):
    """Send the folder as a browser does: every file, with its path from the folder's own name on."""
    found = sorted((p for p in folder.rglob("*") if p.is_file()), key=lambda p: p.name, reverse=True)
    return c.post(
        "/api/mixtape/staging/album",
        files=[("files", (p.name, p.read_bytes())) for p in found],
        data={"paths": json.dumps([p.relative_to(folder.parent).as_posix() for p in found]), **data},
    )


def staged(c):
    return c.get("/api/mixtape/staging").json()


# ───────────────────────── which files are the album ─────────────────────────


def picked(*names):
    rels = [al.clean_path(n) for n in names]
    songs, pictures = al.pick(rels)
    return [str(rels[i]) for i in songs], [str(rels[i]) for i in pictures]


def test_songs_in_order_and_the_best_cover_first():
    songs, pictures = picked(
        "A/CD2/1.flac", "A/CD10/1.flac", "A/10 last.wav", "A/2 middle.WAV", "A/back.png", "A/Folder.JPG", "A/notes.txt",
        "A/._2 middle.wav", "A/.cache/x.mp3", "A/...And Justice.mp3",
    )
    assert songs == ["A/2 middle.WAV", "A/10 last.wav", "A/...And Justice.mp3", "A/CD2/1.flac", "A/CD10/1.flac"]
    assert pictures == ["A/Folder.JPG", "A/back.png"]
    for bad in (["A/cover.jpg"], [f"{n}.mp3" for n in range(al.MAX_TRACKS + 1)]):
        with pytest.raises(al.AlbumError):
            picked(*bad)


def test_paths_are_only_names():
    assert al.clean_path("../../etc/./x\\a\0b.mp3") == P("etc/x/ab.mp3")
    assert al.clean_path("/") == P("file")
    assert al.folder_name([P("M/A/CD1/1.mp3"), P("M/A/CD2/1.mp3")]) == "A"
    assert al.folder_name([P("1.mp3"), P("A/1.mp3")]) == ""


def test_mixed_songs_are_named_after_the_folder():
    def track(rel, **tags):
        return al.Track(P(rel), Path("x"), {"tags": tags})

    same = [track("Mix/1.mp3", album="X", artist="Y"), track("Mix/2.mp3", album="X", artist="Y")]
    assert al.title_and_artist(same) == ("X", "Y")
    assert al.title_and_artist([*same, track("Mix/3.mp3", album="Z", artist="Y")]) == ("Mix", "Y")


def test_a_cancel_after_the_songs_are_in_is_refused(client, music, monkeypatch):
    in_cover, go = threading.Event(), threading.Event()

    def cover(*a):
        in_cover.set()
        go.wait(10)

    monkeypatch.setattr(client.srv, "_import_album_cover", cover)
    job_id = add(client, music / "Embedded").json()["job_id"]
    assert in_cover.wait(20)
    client.post(f"/api/jobs/{job_id}/cancel")
    go.set()
    assert wait_job(client, job_id).status == "done" and len(staged(client)["files"]) == 1


def test_track_100_comes_after_track_11_in_the_playlist():
    names = [f"{n:02d} - x.mp3" for n in range(1, 121)]
    assert sorted(reversed(names), key=al.natural_key) == names


def test_an_album_can_use_both_limited_rings(client):  # noqa: F811
    client.post("/api/mixtape/staging/config", data={"zone": "both", "outer_max_mb": "300", "inner_max_mb": "300"})
    try:
        free = client.srv._mixtape_free_bytes
        one, many = free("dvd-5-120mm"), free("dvd-5-120mm", [(False, 200.0)] * 20, 0.05)
        assert one == 300_000_000 and 500_000_000 < many <= 600_000_000
    finally:
        client.post("/api/mixtape/staging/config", data={"zone": "outer", "outer_max_mb": "0", "inner_max_mb": "0"})


def test_a_broken_cover_file_falls_back_to_the_first_song(music, tmp_path):
    bad = tmp_path / "cover.jpg"
    bad.write_bytes(b"\xff\xd8 not a picture")
    song = music / "Embedded" / "one.mp3"
    with_cover = al.Track(P("one.mp3"), song, mm.probe(song))
    with Image.open(io.BytesIO(al.cover_jpeg(bad, with_cover, 600))) as im:
        assert im.format == "JPEG" and im.size == (600, 600)
    assert al.cover_jpeg(bad, with_cover._replace(info={}), 600) is None


# ───────────────────────── adding an album ─────────────────────────


def test_album_is_converted_numbered_and_staged_together(client, music):
    client.post("/api/mixtape/staging/config", data={"volume_label": "HOLOBURN_MIXTAPE"})
    r = add(client, music / "The Sines" / "Pure Tones")
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json()["job_id"])
    assert job.status == "done", job.logs
    d = staged(client)
    assert [f["name"] for f in d["files"]] == ["01 - First.mp3", "02 - Second.mp3", "03 - Third.mp3"]
    assert {f["folder"] for f in d["files"]} == {"Audio"} and d["volume_label"] == "Pure Tones" and d["enabled"] is True
    done = job.meta["album_added"]
    assert done["count"] == 3 and done["kbps"] == 320
    assert "[convert] 100%" in job.logs
    item = next(i for i in client.get("/api/library").json()["items"] if i["id"] == done["cover_item_id"])
    assert item["name"] == "Pure Tones cover" and item["kind"] == "image"
    assert not Path(job.meta["work_dir"]).exists()
    client.delete("/api/mixtape/staging")
    assert wait_job(client, add(client, music / "Embedded").json()["job_id"]).status == "done"
    assert staged(client)["volume_label"] == "Embedded"  # the last album's name goes, one the owner typed would stay


def test_original_files_go_on_after_what_is_staged(client, music):
    assert client.post("/api/mixtape/staging/config", data={"volume_label": "MINE"}).status_code == 200
    assert wait_job(client, add(client, music / "Embedded", audio_kbps="128").json()["job_id"]).status == "done"
    job = wait_job(client, add(client, music / "The Sines" / "Demos", keep_files="true").json()["job_id"])
    assert job.status == "done", job.logs
    d = staged(client)
    assert [f["name"] for f in d["files"]] == ["01 - one.mp3", "02 - 1 start.wav", "03 - 2 middle.wav", "04 - 10 last.wav"]
    assert d["files"][1]["size_bytes"] == (music / "The Sines" / "Demos" / "1 start.wav").stat().st_size
    assert d["volume_label"] == "MINE" and job.meta["album_added"]["cover_item_id"] is None


def test_an_album_that_fails_or_is_cancelled_adds_nothing(client, music, monkeypatch):
    job = wait_job(client, add(client, music / "Broken").json()["job_id"])
    assert job.status == "failed" and any("bad.flac" in line for line in job.logs)
    monkeypatch.setattr(client.srv, "_mixtape_free_bytes", lambda *a: 50_000)
    job = wait_job(client, add(client, music / "The Sines" / "Pure Tones").json()["job_id"])
    assert job.status == "failed" and any("does not fit" in line for line in job.logs)
    monkeypatch.undo()
    assert staged(client)["files"] == []


def test_cancel_in_the_middle_adds_nothing(client, music, monkeypatch):
    real, seen = mm.convert_audio, []

    def convert(src, out, **kw):
        res = real(src, out, **kw)
        if not seen:
            seen.append(src)
            assert posted.wait(10)
            assert client.post(f"/api/jobs/{job_id[0]}/cancel").status_code == 200
        return res

    job_id: list[str] = []
    posted = threading.Event()  # the job starts before its id is known here
    monkeypatch.setattr(mm, "convert_audio", convert)
    r = add(client, music / "The Sines" / "Pure Tones")
    job_id.append(r.json()["job_id"])
    posted.set()
    job = wait_job(client, job_id[0])
    assert job.status == "cancelled", job.logs
    assert len(seen) == 1 and staged(client)["files"] == [] and not Path(job.meta["work_dir"]).exists()


def test_bad_requests_store_nothing(client, music, tmp_path):
    before = set(client.srv.MIXTAPE_CONVERT_DIR.glob("*"))
    assert add(client, music / "Embedded", audio_kbps="5000").status_code == 400
    for paths in ("[]", "{}", "[1]", "nope"):
        assert add(client, music / "Embedded", paths=paths).status_code == 400
    (tmp_path / "cover.jpg").write_bytes(b"x")
    r = add(client, tmp_path)
    assert r.status_code == 400 and "no music" in r.json()["detail"]
    assert set(client.srv.MIXTAPE_CONVERT_DIR.glob("*")) == before


def test_an_artist_folder_adds_all_its_albums(client, music):
    client.post("/api/mixtape/staging/config", data={"volume_label": "HOLOBURN_MIXTAPE"})
    job = wait_job(client, add(client, music / "The Sines").json()["job_id"])
    assert job.status == "done" and job.meta["album_added"]["count"] == 6
    assert staged(client)["volume_label"] == "The Sines"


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


def test_the_page_finds_the_same_album():
    run(func("pickedFiles") + func("findAlbum") + block("  const ALBUM_AUDIO", ";") + block("  const ALBUM_IMAGE", ";") + r"""
const f = (path, size = 10) => ({ name: path.split("/").pop(), webkitRelativePath: path, size });
const a = findAlbum(pickedFiles([f("M/A/CD1/1.flac"), f("M/A/CD2/1.flac"), f("M/A/back.png"), f("M/A/Folder.JPG"), f("M/A/._x.mp3"), f("M/A/n.txt")]));
check(a.title === "A" && a.songs.length === 2 && a.bytes === 20, "songs");
check(a.cover.path === "M/A/Folder.JPG", "cover");
check(findAlbum(pickedFiles([f("M/cover.jpg")])) === null, "no music");
check(findAlbum(pickedFiles([{ name: "1.mp3", webkitRelativePath: "", size: 1 }])).title === "Album", "single files");
""")


def test_a_dropped_folder_is_read_to_the_end():
    run(func("pickedFiles") + func("droppedFiles") + r"""
const file = (name) => ({ name, isFile: true, file: (ok) => ok({ name }) });
const dir = (name, kids) => ({ name, isFile: false, createReader() { const left = [...kids]; return { readEntries: (ok) => ok(left.splice(0, 2)) }; } });
const top = dir("A", [file("1.mp3"), file("2.mp3"), file("3.mp3"), dir("CD2", [file("4.mp3")])]);
const got = await droppedFiles({ items: [{ webkitGetAsEntry: () => top }, { webkitGetAsEntry: () => null }] });
check(got.map((x) => x.path).join() === "A/1.mp3,A/2.mp3,A/3.mp3,A/CD2/4.mp3", got.map((x) => x.path).join());
check((await droppedFiles({ files: [{ name: "x.mp3" }] }))[0].path === "x.mp3", "no entries");
""")
