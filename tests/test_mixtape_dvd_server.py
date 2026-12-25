"""The app's side of "Also play in a DVD player": settings, refusals, the splice job and the estimate. The encoder is
faked (dvd_video.py's own tests cover it and the file system)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

import dvd_video  # noqa: E402
import server  # noqa: E402
from test_dvd_video import TOTAL, fake_video_ts, read_udf  # noqa: E402

S = 2048


@pytest.fixture()
def staged(monkeypatch):
    """Two staged files (a song and a note), with tools and ffprobe faked; the staging is put back afterwards."""
    monkeypatch.setattr(dvd_video, "tools_available", lambda: True)
    monkeypatch.setattr(dvd_video, "media_info", lambda path: (False, 10.0))
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for name, size in (("Song One.mp3", 40_000), ("note.txt", 100)):
        stored = f"dvdtest-{name}"
        (server.MIXTAPE_FILES_DIR / stored).write_bytes(b"x" * size)
        files.append({"id": stored, "name": name, "folder": "Audio" if name.endswith("mp3") else "Extras", "stored_name": stored})
    doc = {**server._default_mixtape_staging(), "files": files, "include_guide": False}
    server._save_mixtape_staging(doc)
    yield doc
    server._save_mixtape_staging(before)
    for f in files:
        (server.MIXTAPE_FILES_DIR / f["stored_name"]).unlink(missing_ok=True)


def fake_encoder(monkeypatch, vob_bytes: int = 700 * S, seen: list | None = None):
    def build(sources, work_dir, **options):
        if seen is not None:
            seen.append((list(sources), Path(work_dir), options))
        return fake_video_ts(Path(work_dir) / "dvd" / "VIDEO_TS", vob_bytes)

    monkeypatch.setattr(dvd_video, "build_video_ts", build)


def spec_for(tmp_path: Path, **options) -> dict:
    iso = tmp_path / "disc.iso"
    if not iso.exists():
        with iso.open("wb") as f:
            f.truncate(TOTAL * S)
    return server._prepare_mixtape_splice_spec(
        tmp_path, iso, "dvd-5-120mm", "disc", force_enabled=True, dvd_options={"dvd_player": True, **options},
    )


def leftovers() -> list[Path]:
    work = server.MIXTAPE_DIR / server.DVD_WORK_DIR
    return list(work.iterdir()) if work.is_dir() else []


def test_settings_are_validated_and_stored(staged, monkeypatch):
    server._save_mixtape_staging({**staged, "player_auto": False})
    client = TestClient(server.app)
    got = client.get("/api/mixtape/staging").json()
    assert (got["dvd_player"], got["tv"], got["aspect"], got["keep_originals"]) == (False, "pal", "16:9", True)
    assert "dvd_video" not in got["layout"]
    url = "/api/mixtape/staging/config"
    got = client.post(url, data={"dvd_player": "true", "tv": "ntsc", "aspect": "4:3", "keep_originals": "false"}).json()
    assert (got["dvd_player"], got["tv"], got["aspect"], got["keep_originals"]) == (True, "ntsc", "4:3", False)
    assert got["layout"]["dvd_video"]["files"] == 1 and got["layout"]["metadata_sectors"] > 257
    assert client.post(url, data={"tv": "secam"}).status_code == 400
    assert client.post(url, data={"aspect": "2:1"}).status_code == 400
    cd = client.post(url, data={"dvd_player": "true", "preset": "cd-80"})
    assert cd.status_code == 400 and "DVD preset" in cd.json()["detail"]
    monkeypatch.setattr(dvd_video, "tools_available", lambda: False)
    missing = client.post(url, data={"dvd_player": "true"})
    assert missing.status_code == 400 and "dvdauthor" in missing.json()["detail"]
    assert client.get("/api/mixtape/staging").json()["dvd_problem"]


@pytest.mark.parametrize("preset", ["cd-80", "bdr-25-120mm"])
def test_not_for_cd_or_blu_ray(staged, tmp_path, preset):
    with pytest.raises(HTTPException) as err:
        server._prepare_mixtape_splice_spec(
            tmp_path, tmp_path / "x.iso", preset, "x", force_enabled=True, dvd_options={"dvd_player": True},
        )
    assert err.value.status_code == 400 and "DVD preset" in err.value.detail


def test_off_keeps_the_ordinary_spec(staged, tmp_path):
    server._save_mixtape_staging({**staged, "player_auto": False})
    spec = server._prepare_mixtape_splice_spec(tmp_path, tmp_path / "x.iso", "dvd-5-120mm", "x", force_enabled=True)
    assert not {"dvd_player", "tv", "aspect", "keep_originals", "reach_mm", "estimated_dvd_bytes"} & set(spec)


def test_needs_audio_or_video(staged, tmp_path):
    server._save_mixtape_staging({**staged, "files": staged["files"][1:]})
    with pytest.raises(HTTPException) as err:
        spec_for(tmp_path)
    assert "audio or video" in err.value.detail


def test_estimate_counts_before_converting(staged, tmp_path, monkeypatch):
    monkeypatch.setattr(dvd_video, "media_info", lambda path: (True, 3600.0))  # an hour of video: about 2.4 GB
    with pytest.raises(HTTPException) as err:
        spec_for(tmp_path)
    assert err.value.status_code == 400
    assert dvd_video.estimate_bytes([(False, 60.0)]) == pytest.approx(60 * 71_000, rel=0.1)


@pytest.mark.parametrize("keep,atomic", [(True, False), (False, True)])
def test_splice_converts_and_cleans_up(staged, tmp_path, monkeypatch, keep, atomic):
    seen: list = []
    fake_encoder(monkeypatch, seen=seen)
    spec = {**spec_for(tmp_path, keep_originals=keep, tv="ntsc"), "atomic": atomic}
    lines: list[str] = []
    manifest = server._execute_mixtape_splice_sync(spec, lines.append)
    sources, work, options = seen[0]
    assert [p.name for p in sources] == ["dvdtest-Song One.mp3"] and options["names"] == ["Song One.mp3"] and options["tv"] == "ntsc"
    assert server.DATA_DIR in work.parents and not work.exists() and not leftovers()
    assert manifest["dvd_video"] is True
    assert json.loads((tmp_path / "mixtape.json").read_text())["dvd_video"] is True
    files, _ = read_udf((tmp_path / "disc.iso").read_bytes())
    assert "VIDEO_TS/VIDEO_TS.IFO" in files and "Extras/note.txt" in files
    assert ("Audio/Song One.mp3" in files) is keep
    assert any(line.startswith("[dvd]") for line in lines)


@pytest.mark.parametrize("error", [server.MixtapeCancelled(), dvd_video.DvdVideoError("ffmpeg failed")])
def test_failed_or_cancelled_conversion_leaves_nothing(staged, tmp_path, monkeypatch, error):
    def build(sources, work_dir, **options):
        (Path(work_dir) / "half.mpg").write_bytes(b"1")
        raise error

    monkeypatch.setattr(dvd_video, "build_video_ts", build)
    spec = spec_for(tmp_path)
    with pytest.raises(type(error)):
        server._execute_mixtape_splice_sync(spec, lambda _m: None)
    assert (tmp_path / "disc.iso").read_bytes() == bytes(TOTAL * S) and not leftovers()


@pytest.mark.parametrize("vob_bytes,reach,message", [
    (7000 * S, None, "does not fit"),
    (700 * S, [20.0, 59.0], "overlaps the picture"),
])
def test_exact_size_is_checked_before_the_image_changes(staged, tmp_path, monkeypatch, vob_bytes, reach, message):
    fake_encoder(monkeypatch, vob_bytes)
    spec = {**spec_for(tmp_path), "reach_mm": reach}
    with pytest.raises(dvd_video.DvdVideoError) as err:
        server._execute_mixtape_splice_sync(spec, lambda _m: None)
    assert message in str(err.value) and "not changed" in str(err.value)
    assert (tmp_path / "disc.iso").read_bytes() == bytes(TOTAL * S) and not leftovers()


def test_not_enough_disk_space(staged, tmp_path, monkeypatch):
    fake_encoder(monkeypatch)
    spec = spec_for(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(10, 9, 1))
    with pytest.raises(server.NotEnoughSpace):
        server._execute_mixtape_splice_sync(spec, lambda _m: None)
    assert not leftovers()


@pytest.mark.parametrize("old,dvd", [({"dvd_video": True}, False), ({"dvd_video": True}, True), ({"zone": "outer"}, True)])
def test_no_second_splice_around_dvd_video(staged, tmp_path, old, dvd):
    iso = tmp_path / "disc.iso"
    with iso.open("wb") as f:
        f.truncate(TOTAL * S)
    (tmp_path / "mixtape.json").write_text(json.dumps(old))
    with pytest.raises(HTTPException) as err:
        server._apply_mixtape_spec(iso, tmp_path, iso, dvd_options={"dvd_player": dvd})
    assert err.value.status_code == 409 and "Rebuild" in err.value.detail
