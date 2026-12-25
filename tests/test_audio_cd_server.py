"""CD-4a: "This disc plays in a CD player" in the staging, the CD builds and MCP. The engine is a script that writes an empty
image; the disc is a tiny 4,000 sector one, so the images stay small. ffmpeg makes and converts real songs."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import audio_cd as ac  # noqa: E402
import mcp_tools  # noqa: E402
import server  # noqa: E402

pytestmark = pytest.mark.skipif(not ac.tools_available(), reason="ffmpeg is not installed")

N = 4_000
GEO = {"r0": 24.5, "r1": 56.8, "sectors": N, "velocity": 1.3}
CD, DVD = "cd-80", "dvd-5-120mm"
URL = "/api/mixtape/staging/config"
STUB = """#!/bin/sh
cmd=$1; shift
out=; sectors=; data=
while [ $# -gt 0 ]; do case $1 in --output) out=$2;; --sectors) sectors=$2;; --data-dir) data=$2;; esac; shift; done
[ "$cmd" = cd-generate ] || exit 0
echo "files: $(find "$data" -type f | wc -l)"
while [ -e "{hold}" ]; do sleep 0.05; done
truncate -s $((sectors*2048)) "$out"
"""


@pytest.fixture(scope="module")
def songs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("songs")
    for name, seconds, tags in (
        ("one.mp3", 5, {"title": "First", "artist": "Band", "album": "Record"}),
        ("two.flac", 6, {"title": "Second", "artist": "Band", "album": "Record"}),
        ("plain.wav", 1, {}),
    ):
        meta = [a for k, v in tags.items() for a in ("-metadata", f"{k}={v}")]
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=duration={seconds}", *meta, str(folder / name)], check=True)
    (folder / "note.txt").write_text("hello")
    (folder / "broken.mp3").write_text("not a song")
    return folder


@pytest.fixture()
def rig(tmp_path, monkeypatch, songs):
    """`rig(names)` stages files with cd_player on and returns the test client; `rig.hold` stops the engine while it exists."""
    cli, hold = tmp_path / "disc-image-studio", tmp_path / "hold"
    cli.write_text(STUB.format(hold=hold))
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(server, "_cd_build_plan", lambda preset: {"geo": GEO, "sectors": N, "capacity_sectors": N + 246})
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    made, outputs, jobs = [], set(server.OUTPUTS_DIR.glob("*")), set(server.JOBS)
    with TestClient(server.app) as client:
        def stage(*names, tree=False, **settings):
            files = []
            for name in names:
                p = server.MIXTAPE_FILES_DIR / f"acd-{uuid.uuid4().hex[:8]}{Path(name).suffix}"
                shutil.copy2(songs / name, p)
                made.append(p)
                files.append({"id": p.stem, "name": name, "folder": "", "stored_name": p.name, **({"path": f"dir/{name}"} if tree else {})})
            server._save_mixtape_staging({**server._default_mixtape_staging(), "cd_player": True, "files": files, **settings})
            return client

        stage.hold = hold
        yield stage
        hold.unlink(missing_ok=True)
        for i, job in list(server.JOBS.items()):
            if i not in jobs:
                finished(job)
    server._save_mixtape_staging(before)
    for p in made:
        p.unlink(missing_ok=True)
    for d in set(server.OUTPUTS_DIR.glob("*")) - outputs:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(server.UPLOADS_DIR / d.name, ignore_errors=True)


def finished(job):
    end = time.time() + 30
    while job.finished_at is None and time.time() < end:
        time.sleep(0.02)
    assert job.finished_at is not None
    return job


def png(field="image_file"):
    b = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(b, "PNG")
    return (field, (f"{field}-{uuid.uuid4().hex[:6]}.png", b.getvalue(), "image/png"))


def art(client, preset=CD, **data):
    return client.post("/api/generate/art2d", data={"name": f"acd-{uuid.uuid4().hex[:8]}", "preset": preset, "mixtape_enabled": "true", **data}, files=[png()])


def zoetrope(client):
    return client.post("/api/generate/zoetrope", data={"name": f"acz-{uuid.uuid4().hex[:8]}", "preset": CD, "frames": "16", "mixtape_enabled": "true"},
                       files=[png("frame_files") for _ in range(16)])


def job_of(response):
    assert response.status_code == 200, response.text
    return server.JOBS[response.json()["id"]]


def look(client, preset=CD):
    return client.get("/api/mixtape/staging", params={"preset": preset}).json()


def test_old_staging_files_load_without_it(rig):
    rig("one.mp3")
    doc = json.loads(server.MIXTAPE_MANIFEST_FILE.read_text())
    del doc["cd_player"]
    server.MIXTAPE_MANIFEST_FILE.write_text(json.dumps(doc))
    assert server._load_mixtape_staging()["cd_player"] is False


def test_the_staging_shows_the_disc_before_it_is_built(rig):
    got = look(rig("two.flac", "one.mp3", "plain.wav"))
    assert (got["cd_player"], got["cd_problem"], got["cd_note"]) == (True, None, ac.NOTE)
    a = got["audio_cd"]
    assert [t["title"] for t in a["tracks"]] == ["Second", "First", "plain"]  # the staging's order
    assert (a["track_count"], a["error"], a["not_songs"], a["warnings"]) == (3, None, [], [])
    assert a["minutes"] == pytest.approx(15 / 60, abs=0.01)  # the 1 s song is padded to 4 s
    assert (a["album"], a["artist"]) == ("", "")  # not every song has the tags
    assert 24.5 < a["picture_from_mm"] < 56.8
    lay = got["layout"]
    assert lay["fits"] and lay["limit_error"] is None
    assert lay["data_band_mm"] == [24.5, pytest.approx(a["picture_from_mm"] + 0.1, abs=0.01)] and lay["holo_band_mm"][1] == 56.8


def test_the_option_follows_the_disc_type(rig):
    client = rig("one.mp3", cd_player=False, player_auto=False)
    assert look(client)["audio_cd"] is None and look(client)["cd_problem"] is None
    r = client.post(URL, data={"cd_player": "true", "preset": DVD})
    assert (r.status_code, r.json()["detail"]) == (400, ac.PRESET_PROBLEM)
    got = client.post(URL, data={"cd_player": "true", "preset": CD}).json()
    assert got["cd_player"] and got["audio_cd"]["album"] == "Record"
    got = look(client, DVD)  # another disc type was picked later
    assert got["cd_player"] and got["cd_problem"] == ac.PRESET_PROBLEM and got["audio_cd"] is None


def test_one_kind_of_player_at_a_time(rig, monkeypatch):
    client = rig("one.mp3", cd_player=False, dvd_player=True)
    got = client.post(URL, data={"cd_player": "true", "preset": CD}).json()
    assert (got["cd_player"], got["dvd_player"]) == (True, False)
    monkeypatch.setattr(server, "_dvd_problem", lambda *a, **k: None)
    got = client.post(URL, data={"dvd_player": "true", "preset": DVD}).json()
    assert (got["cd_player"], got["dvd_player"]) == (False, True)


def test_no_ffmpeg(rig, monkeypatch):
    client = rig("one.mp3")
    monkeypatch.setattr(ac, "tools_available", lambda: False)
    assert look(client)["cd_problem"] == ac.TOOLS_PROBLEM


def test_files_that_are_not_songs_are_named_and_refused(rig):
    client = rig("one.mp3", "note.txt", "broken.mp3")
    a = look(client)["audio_cd"]
    assert a["not_songs"] == ["note.txt", "broken.mp3"] and a["track_count"] == 1
    r = art(client)
    assert r.status_code == 400 and r.json()["detail"] == a["error"]
    assert "'note.txt', 'broken.mp3'" in a["error"]


def test_folder_trees_and_other_discs_are_refused(rig):
    client = rig("one.mp3", tree=True)
    assert look(client)["cd_problem"] == ac.TREE_REFUSED
    r = art(client)
    assert (r.status_code, r.json()["detail"]) == (400, ac.TREE_REFUSED)
    with pytest.raises(HTTPException) as exc:
        server._prepare_mixtape_splice_spec(Path("x"), Path("x.iso"), DVD, "x", form_enabled=True)
    assert exc.value.detail == ac.PRESET_PROBLEM


def test_count_and_length_limits(rig, monkeypatch):
    client = rig()
    r = art(client)
    assert (r.status_code, r.json()["detail"]) == (400, "Add at least one song.")
    client = rig("one.mp3")
    path = server._resolve_staged_file_path(server._load_mixtape_staging()["files"][0])
    many = [("a.mp3", path)] * 99
    assert "at most 98 songs" in ac.check_songs(many, GEO, image_sectors=360_000)["error"]
    assert ac.check_songs(many[:98], GEO, image_sectors=360_000)["error"] is None
    monkeypatch.setattr(ac, "_song_info", lambda p, n: {"seconds": 50.0, "title": "", "artist": "", "album": ""})
    got = look(client)
    assert "too long for the disc" in got["audio_cd"]["error"] and got["layout"]["limit_error"] == got["audio_cd"]["error"]
    assert got["audio_cd"]["picture_from_mm"] is None and not got["layout"]["fits"]
    r = art(client)
    assert (r.status_code, r.json()["detail"]) == (400, got["audio_cd"]["error"])
    monkeypatch.setattr(ac, "_song_info", lambda p, n: {"seconds": 61 * 60, "title": "", "artist": "", "album": ""})
    assert ac.check_songs(many[:1], GEO, image_sectors=360_000)["warnings"] == ["Little picture is left: the music takes 61 minutes."]


def test_the_size_of_the_files_does_not_count(rig):
    rig("one.mp3")
    assert server._mixtape_free_bytes(CD) == 10**12
    assert server._mixtape_free_bytes(DVD) < 5e9


@pytest.mark.parametrize("build", [art, zoetrope])
def test_a_cd_is_built_with_music_tracks(rig, build):
    client = rig("two.flac", "one.mp3")
    from_mm = look(client)["audio_cd"]["picture_from_mm"]
    job = finished(job_of(build(client)))
    assert job.status == "done", job.logs[-8:]
    assert "+ Music" in job.title and "files: 0" in job.logs  # no Mixtape in the image
    out = server.OUTPUTS_DIR / job.meta["output_dir"]
    meta = json.loads((out / "meta.json").read_text())
    marker = ac.marker_of(meta)
    assert [t["title"] for t in marker["tracks"]] == ["Second", "First"]
    assert (marker["album"], marker["artist"], marker["image_sectors"]) == ("Record", "Band", N)
    assert marker["picture_from_mm"] == pytest.approx(from_mm, abs=0.1)
    assert meta["disc_id"] == job.meta["disc_id"]
    assert not (out / "mixtape.json").exists() and "mixtape" not in meta
    ac.burn_files(out, marker, Path(job.meta["iso"]))  # everything a burn needs
    log = "\n".join(job.logs)
    assert "[audio-cd] Song 1 of 2: two.flac" in log and "[audio-cd] Ready: 2 songs" in log
    assert not (server.UPLOADS_DIR / out.name / "cd-songs").exists()


def test_the_picture_is_fitted_outside_the_songs(rig):
    client = rig("one.mp3", "two.flac")
    from_mm = look(client)["audio_cd"]["picture_from_mm"]
    job = finished(job_of(art(client, width="30", move_x="0", move_y="30")))
    assert job.status == "done", job.logs[-8:]
    fit = job.meta["picture_fit"]
    assert fit["free_mm"][0] == pytest.approx(from_mm + 0.1, abs=0.02)
    assert fit["used"]["move_y"] - fit["used"]["width"] / 2 >= from_mm - 0.1


def test_changing_the_staging_does_not_change_a_running_build(rig):
    client = rig("one.mp3", "two.flac")
    rig.hold.touch()
    job = job_of(art(client))
    for f in server._load_mixtape_staging()["files"]:
        server._resolve_staged_file_path(f).unlink()
    server._save_mixtape_staging({**server._load_mixtape_staging(), "files": [], "cd_player": False})
    rig.hold.unlink()
    assert finished(job).status == "done", job.logs[-8:]
    assert len(ac.marker_of(json.loads((server.OUTPUTS_DIR / job.meta["output_dir"] / "meta.json").read_text()))["tracks"]) == 2


def test_a_failed_conversion_fails_the_job(rig, monkeypatch):
    def broken(*a, **k):
        raise ac.MediaError("ffmpeg could not read it.")

    monkeypatch.setattr(ac, "convert_song", broken)
    job = finished(job_of(art(rig("one.mp3"))))
    assert job.status == "failed" and any(line.startswith("[error] ffmpeg could not read it.") for line in job.logs)
    assert not (server.OUTPUTS_DIR / job.meta["output_dir"]).exists() and not (server.UPLOADS_DIR / job.meta["output_dir"]).exists()


def test_a_cancel_during_the_conversion(rig, monkeypatch):
    real = ac.convert_song

    def slow(*a, **k):
        job = next(j for j in reversed(list(server.JOBS.values())) if j.kind == "generate-2d")
        assert client.post(f"/api/jobs/{job.id}/cancel").status_code == 200
        return real(*a, **k)

    client = rig("one.mp3", "two.flac")
    monkeypatch.setattr(ac, "convert_song", slow)
    job = finished(job_of(art(client)))
    assert job.status == "cancelled" and not (server.OUTPUTS_DIR / job.meta["output_dir"]).exists()


def test_a_finished_iso_gets_no_music(rig):
    client = rig("one.mp3", cd_player=False)
    job = finished(job_of(art(client, mixtape_enabled="false")))
    assert job.status == "done", job.logs[-8:]
    client.post(URL, data={"cd_player": "true", "preset": CD})
    r = client.post(f"/api/outputs/{job.meta['output_dir']}/apply-mixtape", data={"in_place": "true"})
    assert (r.status_code, r.json()["detail"]) == (409, server.CD_PLAYER_APPLY_REFUSED)


def test_mcp_takes_the_key():
    assert "cd_player" in mcp_tools.ACTION_ARGS["mixtape"]["config"]
