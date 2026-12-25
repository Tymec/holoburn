"""BD-5: "This disc plays in a Blu-ray player" in the staging, the BD-R builds, Add to ISO, the burn and MCP. The disc is a
tiny one of 4,096 sectors, looking at a film and converting it are stubs, and the picture build writes a pattern."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bd_mixtape as bm  # noqa: E402
import disc_id  # noqa: E402
import mcp_tools  # noqa: E402
import server  # noqa: E402
from bluray_disc import FOLDERS, image_contents  # noqa: E402
from bluray_video import Bdmv, MediaCancelled, MediaError  # noqa: E402
from test_audio_cd_server import art, finished, job_of, look  # noqa: E402
from test_bluray_disc import SIZES, picture  # noqa: E402
from udf250 import UdfFile  # noqa: E402

S = 2048
N = 4096
BD, CD, DVD = "bdr-25-htl", "cd-80", "dvd-5-120mm"
URL = "/api/mixtape/staging/config"
ESTIMATE = sum(SIZES.values())


def plan(size=ESTIMATE):
    return {
        "duration_s": 90.04, "estimated_bytes": size, "reasons": [], "notes": [],
        "video": {"action": "copy", "width": 1920, "height": 1080, "rate": "24", "kbps": 8000, "extra": 1},
        "audio": [{"action": "encode", "codec": "ac3", "channels": 6, "kbps": 640, "lang": "eng"}],
    }


class Rig(SimpleNamespace):
    def __call__(self, *names, **settings):
        return self.stage(*names, **settings)


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """`rig(names)` stages files with bd_player on and returns the test client. `rig.plan` is what a look at the film gives
    (or raises), `rig.sizes` the files of the converted movie, `rig.convert` runs in the middle of the conversion."""
    state = Rig(plan=plan(), sizes=dict(SIZES), convert=lambda: None, looks=[], builds=[], works=[])

    def probe(path, cancel=None):
        state.looks.append(Path(path).name)
        if isinstance(state.plan, Exception):
            raise state.plan
        return state.plan

    def make(src, work, progress=None, cancel=None):
        state.works.append(Path(work))
        (Path(work) / "half.tmp").write_bytes(b"x")
        progress(0.5)
        state.convert()
        if cancel():
            raise MediaCancelled("Cancelled.")
        sources = {}
        for name, size in state.sizes.items():
            sources[name] = Path(work) / "disc" / name
            sources[name].parent.mkdir(parents=True, exist_ok=True)
            sources[name].write_bytes(b"\x05" * size)
        progress(1.0)
        return Bdmv([UdfFile(n, s) for n, s in state.sizes.items()], sources, list(FOLDERS))

    def build(iso, *args, force_full=False, **kwargs):
        state.builds.append(force_full)
        picture(Path(iso), N)

    monkeypatch.setattr(bm, "DISC_SECTORS", N)
    monkeypatch.setattr(bm, "probe", probe)
    monkeypatch.setattr(bm, "plan_video", lambda info, kind: info)
    monkeypatch.setattr(bm, "make_bdmv", make)
    monkeypatch.setattr(bm, "tools_available", lambda: True)
    monkeypatch.setattr(server, "build_bdr_art2d_iso", build)
    bm._probes.clear()
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    made, outputs, jobs = [], set(server.OUTPUTS_DIR.glob("*")), set(server.JOBS)
    with TestClient(server.app) as client:
        def stage(*names, tree=False, **settings):
            files = []
            for name in names:
                p = server.MIXTAPE_FILES_DIR / f"bdm-{uuid.uuid4().hex[:8]}{Path(name).suffix}"
                p.write_bytes(b"film " * 100)
                made.append(p)
                files.append({"id": p.stem, "name": name, "folder": "", "stored_name": p.name, **({"path": f"dir/{name}"} if tree else {})})
            server._save_mixtape_staging({**server._default_mixtape_staging(), "bd_player": True, "files": files, **settings})
            return client

        state.stage = stage
        yield state
        for i, job in list(server.JOBS.items()):
            if i not in jobs:
                finished(job)
    server._save_mixtape_staging(before)
    for p in made:
        p.unlink(missing_ok=True)
    for d in set(server.OUTPUTS_DIR.glob("*")) - outputs:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(server.UPLOADS_DIR / d.name, ignore_errors=True)


def folder(job):
    return server.OUTPUTS_DIR / job.meta["output_dir"]


def built(client, **data):
    job = finished(job_of(art(client, BD, **data)))
    assert job.status == "done", job.logs[-8:]
    return job


def apply(client, job, **data):
    return client.post(f"/api/outputs/{job.meta['output_dir']}/apply-mixtape", data=data)


def nothing_left(rig):
    assert rig.works and not any(w.exists() for w in rig.works)


# ───────────────────────── the staging ─────────────────────────


def test_old_staging_files_load_without_it(rig):
    rig("film.mkv")
    doc = json.loads(server.MIXTAPE_MANIFEST_FILE.read_text())
    del doc["bd_player"]
    server.MIXTAPE_MANIFEST_FILE.write_text(json.dumps(doc))
    assert server._load_mixtape_staging()["bd_player"] is False


def test_the_staging_shows_the_disc_before_it_is_built(rig):
    client = rig("film.mkv")
    got = look(client, BD)
    assert (got["bd_player"], got["bd_problem"], got["bd_note"]) == (True, None, bm.NOTE)
    assert "may not play in every player" in bm.NOTE and "BD-R" in bm.NOTE
    film, lay = got["bd_movie"], got["layout"]
    assert (film["name"], film["duration_s"], film["estimated_bytes"], film["error"], film["converts"]) == ("film.mkv", 90.0, ESTIMATE, None, True)
    assert set(film["video"]) == {"action", "width", "height", "rate", "kbps"} and film["audio"][0]["lang"] == "eng"
    assert lay["fits"] and lay["limit_error"] is None and lay["overflow_bytes"] == 0
    assert lay["data_band_mm"] == [film["movie"]["r0_mm"], film["movie"]["r1_mm"]]
    assert lay["holo_band_mm"][1] == lay["data_band_mm"][0] and lay["bands"] == [film["movie"]]
    inner = look(rig("film.mkv", zone="inner"), BD)["layout"]
    assert inner["data_band_mm"][1] == inner["holo_band_mm"][0]


def test_an_unchanged_film_is_looked_at_once(rig):
    client = rig("film.mkv")
    for _ in range(3):
        look(client, BD)
    assert len(rig.looks) == 1
    p = server.MIXTAPE_FILES_DIR / rig.looks[0]
    p.write_bytes(b"another film")
    look(client, BD)
    assert len(rig.looks) == 2


def test_a_film_that_cannot_be_read_is_tried_again_later(rig, monkeypatch):
    rig.plan = MediaError("It has no picture.")
    client = rig("film.mkv")
    assert look(client, BD)["bd_movie"]["error"] == look(client, BD)["layout"]["limit_error"] == "'film.mkv' can't go on a Blu-ray movie disc: It has no picture."
    assert len(rig.looks) == 1
    rig.plan = plan()
    monkeypatch.setattr(bm, "FAILED_PROBE_S", -1)
    assert look(client, BD)["bd_movie"]["error"] is None


@pytest.mark.parametrize("names, settings, words", [
    ((), {}, bm.NO_FILM),
    (("a.txt",), {}, "Add the film that should play in the Blu-ray player. 'a.txt' can't play there: remove it."),
    (("a.mkv", "b.mp4"), {}, "holds one film, and there are 2: 'a.mkv', 'b.mp4'"),
    (("a.mkv", "b.mp3", "c.txt"), {}, "holds only the film. Remove 'b.mp3', 'c.txt'"),
    (("a.mkv",), {"zone": "both"}, bm.ZONE_PROBLEM),
    (("a.mkv",), {"zone": "middle"}, bm.ZONE_PROBLEM),
])
def test_what_cannot_be_built(rig, names, settings, words):
    client = rig(*names, **settings)
    got = look(client, BD)
    assert words in got["bd_movie"]["error"] and got["layout"]["fits"] is False and got["layout"]["limit_error"] == got["bd_movie"]["error"]
    r = art(client, BD)
    assert r.status_code == 400 and words in r.json()["detail"] and not rig.builds


def test_a_film_that_is_too_large(rig):
    rig.plan = plan(N * S * 2)
    client = rig("film.mkv")
    got = look(client, BD)
    assert "has room for" in got["bd_movie"]["error"] and "Use a shorter film or a smaller file." in got["bd_movie"]["error"]
    assert got["layout"]["overflow_bytes"] == N * S * 2 - got["bd_movie"]["room_bytes"] > 0
    assert art(client, BD).status_code == 400


def test_a_folder_as_it_is(rig):
    got = look(rig("film.mkv", tree=True), BD)
    assert got["bd_problem"] == bm.TREE_REFUSED and got["bd_movie"] is None


@pytest.mark.parametrize("preset", [CD])
def test_the_option_follows_the_disc_type(rig, preset):
    client = rig("film.mkv", bd_player=False, player_auto=False)
    assert look(client, BD)["bd_movie"] is None and look(client, BD)["bd_problem"] is None
    r = client.post(URL, data={"bd_player": "true", "preset": preset})
    assert (r.status_code, r.json()["detail"]) == (400, bm.PRESET_PROBLEM)
    assert client.post(URL, data={"bd_player": "true", "preset": BD}).json()["bd_player"] is True
    got = look(client, preset)  # another disc type was picked later
    assert got["bd_player"] and got["bd_problem"] == bm.PRESET_PROBLEM and got["bd_movie"] is None
    r = art(client, preset)
    assert (r.status_code, r.json()["detail"]) == (400, bm.PRESET_PROBLEM)


def test_one_kind_of_player_at_a_time(rig, monkeypatch):
    monkeypatch.setattr(server, "_dvd_problem", lambda *a, **k: None)
    client = rig("film.mkv", bd_player=False, dvd_player=True)
    got = client.post(URL, data={"bd_player": "true", "preset": BD}).json()
    assert (got["bd_player"], got["dvd_player"], got["cd_player"]) == (True, False, False)
    got = client.post(URL, data={"dvd_player": "true", "preset": DVD}).json()
    assert (got["bd_player"], got["dvd_player"]) == (False, True)
    got = client.post(URL, data={"bd_player": "true", "dvd_player": "true", "cd_player": "true", "preset": BD})
    assert got.status_code == 400 or [got.json()[k] for k in ("bd_player", "dvd_player", "cd_player")].count(True) == 1


def test_a_film_cannot_have_the_picture_through_it(rig):
    client = rig("film.mkv", hidden=True)
    assert look(client, BD)["hidden_problem"] == server.BD_PLAYER_HIDDEN
    r = art(client, BD)
    assert (r.status_code, r.json()["detail"]) == (400, server.BD_PLAYER_HIDDEN) and not rig.builds
    client = rig("film.mkv", bd_player=False, hidden=True)
    r = client.post(URL, data={"bd_player": "true", "preset": BD})
    assert (r.status_code, r.json()["detail"]) == (400, server.BD_PLAYER_HIDDEN)
    assert client.post(URL, data={"bd_player": "true", "hidden": "false", "preset": BD}).json()["bd_player"] is True


def test_no_tools(rig, monkeypatch):
    monkeypatch.setattr(bm, "tools_available", lambda: False)
    client = rig("film.mkv")
    assert look(client, BD)["bd_problem"] == bm.TOOLS_PROBLEM and not rig.looks
    assert art(client, BD).json()["detail"] == bm.TOOLS_PROBLEM
    assert client.post(URL, data={"bd_player": "true", "preset": BD}).status_code == 400


# ───────────────────────── a build ─────────────────────────


@pytest.mark.parametrize("zone", ["outer", "inner"])
def test_a_movie_disc_is_built(rig, zone):
    client = rig("film.mkv", zone=zone)
    planned = look(client, BD)["layout"]
    job = built(client)
    assert rig.builds == [True]  # always the full disc, also for the inner ring
    iso = Path(job.meta["iso"])
    assert image_contents(iso) == "movie" and iso.stat().st_size == N * S
    meta, mixtape = (json.loads((folder(job) / n).read_text()) for n in ("meta.json", "mixtape.json"))
    stamped = disc_id.read_id_from(iso)
    assert stamped.iso_id == meta["disc_id"] == mixtape["disc_id"] == job.meta["disc_id"] and stamped.disc_serial is None
    assert mixtape["kind"] == bm.KIND and mixtape["note"] == bm.NOTE and mixtape["verified"] is True and mixtape["film"]["name"] == "film.mkv"
    assert meta["mixtape"]["bluray_movie"] is True and meta["mixtape"]["zone"] == zone
    # the estimate leaves room for more file system, so the finished film never reaches further into the picture
    (near, far), (first, last) = planned["data_band_mm"], mixtape["data_band_mm"]
    assert near <= first < last <= far and (last == far if zone == "outer" else first == near)
    assert " + Movie ISO" in job.title
    log = "\n".join(job.logs)
    assert "[movie] Converting: 50%" in log and "[movie] Writing: " in log and "Movie disc ready" in log and bm.NOTE in log
    got = client.get(f"/api/outputs/{job.meta['output_dir']}/mixtape", params={"verify": "true"}).json()
    assert got["has_mixtape"] and got["mixtape"]["kind"] == bm.KIND
    assert got["verification"] == {"checked": True, "ok": True, "kind": bm.KIND, "anchors": 3}
    nothing_left(rig)


def test_the_picture_is_fitted_beside_the_film(rig):
    client = rig("film.mkv")
    edge = look(client, BD)["layout"]["data_band_mm"][0]
    fit = built(client, width="30", move_x="0", move_y="45").meta["picture_fit"]
    assert fit["free_mm"][1] <= edge
    assert fit["used"]["move_y"] + fit["used"]["width"] / 2 <= edge + 0.1


def test_a_failed_conversion_leaves_no_output(rig):
    def broken():
        raise MediaError("ffmpeg could not read it.")

    rig.convert = broken
    job = finished(job_of(art(rig("film.mkv"), BD)))
    assert job.status == "failed" and any("ffmpeg could not read it." in line for line in job.logs)
    assert not folder(job).exists()
    nothing_left(rig)


def test_a_film_that_came_out_too_large(rig):
    rig.sizes = {**SIZES, "BDMV/STREAM/00000.m2ts": N * S}
    job = finished(job_of(art(rig("film.mkv"), BD)))
    assert job.status == "failed" and any("has room for" in line for line in job.logs) and not folder(job).exists()
    nothing_left(rig)


@pytest.mark.parametrize("phase", ["picture", "convert", "write"])
def test_a_cancel_in_every_phase(rig, monkeypatch, phase):
    client = rig("film.mkv")

    def cancel():
        job = next(j for j in reversed(list(server.JOBS.values())) if j.kind == "generate-2d")
        assert client.post(f"/api/jobs/{job.id}/cancel").status_code == 200

    if phase == "picture":
        build = server.build_bdr_art2d_iso
        monkeypatch.setattr(server, "build_bdr_art2d_iso", lambda *a, **k: (build(*a, **k), cancel()))
    elif phase == "convert":
        rig.convert = cancel
    else:
        real = bm.splice_movie_into_iso
        monkeypatch.setattr(bm, "splice_movie_into_iso", lambda *a, **k: (cancel(), real(*a, **k))[1])
    job = finished(job_of(art(client, BD)))
    assert job.status == "cancelled", job.logs[-8:]
    assert not folder(job).exists() and not any(w.exists() for w in rig.works)


def test_not_enough_disk_space(rig, monkeypatch):
    client = rig("film.mkv")
    monkeypatch.setattr(bm.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(100, 99, 1))
    r = art(client, BD)
    assert r.status_code == 507 and "Not enough free disk space to make the Blu-ray movie" in r.json()["detail"]


def test_space_counts_the_work_files_and_the_images(tmp_path, monkeypatch):
    monkeypatch.setattr(bm.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(0, 0, 30 * 10**9))
    ok = lambda film, **more: bm.space_problem(film, tmp_path / "a" / "b", tmp_path, **more) is None  # noqa: E731
    assert ok(14 * 10**9) and not ok(15 * 10**9)
    assert ok(2 * 10**9, image=25 * 10**9) and not ok(3 * 10**9, image=25 * 10**9)
    assert ok(4 * 10**9, copy=25 * 10**9) and not ok(5 * 10**9, copy=25 * 10**9)


# ───────────────────────── Add to ISO ─────────────────────────


@pytest.fixture()
def plain(rig):
    """A finished picture image without a Mixtape."""
    client = rig("film.mkv", bd_player=False)
    return built(client, mixtape_enabled="false")


@pytest.mark.parametrize("in_place", [True, False])
def test_a_film_goes_into_a_finished_image(rig, plain, in_place):
    client = rig("film.mkv")
    before = Path(plain.meta["iso"]).read_bytes()
    check = client.get(f"/api/outputs/{plain.meta['output_dir']}/mixtape", params={"check": "true"}).json()["apply"]
    assert check["reason"] is None and check["bands"] and check["bd_movie"]["name"] == "film.mkv" and check["bd_note"] == bm.NOTE
    job = finished(job_of(apply(client, plain, in_place=str(in_place).lower())))
    assert job.status == "done", job.logs[-8:]
    assert "Add Blu-ray movie (outer ring)" in job.title
    iso = Path(job.meta["iso"])
    assert image_contents(iso) == "movie" and (iso == Path(plain.meta["iso"])) is in_place
    assert in_place or Path(plain.meta["iso"]).read_bytes() == before
    meta = json.loads((iso.parent / "meta.json").read_text())
    assert meta["disc_id"] == disc_id.read_id_from(iso).iso_id and meta["mixtape"]["bluray_movie"] is True
    assert not list(iso.parent.glob("*.part")) and not list(iso.parent.glob("*.next"))
    nothing_left(rig)


def test_the_call_can_name_the_player(rig, plain):
    client = rig("film.mkv", bd_player=False)
    job = finished(job_of(apply(client, plain, in_place="true", bd_player="true")))
    assert job.status == "done" and image_contents(Path(job.meta["iso"])) == "movie"


@pytest.mark.parametrize("cancelled", [True, False])
def test_a_stopped_change_leaves_the_image_as_it_was(rig, plain, cancelled):
    client = rig("film.mkv")
    iso = Path(plain.meta["iso"])
    before = {p.name: p.read_bytes() for p in iso.parent.iterdir() if p.is_file()}

    def stop():
        if not cancelled:
            raise MediaError("No.")
        job = next(j for j in reversed(list(server.JOBS.values())) if j.kind == "mixtape-splice")
        assert client.post(f"/api/jobs/{job.id}/cancel").status_code == 200

    rig.convert = stop
    job = finished(job_of(apply(client, plain, in_place="true")))
    assert job.status == ("cancelled" if cancelled else "failed")
    assert {p.name: p.read_bytes() for p in iso.parent.iterdir() if p.is_file() and p.name in before} == before
    assert not list(iso.parent.glob("*.part"))
    nothing_left(rig)


def test_nothing_more_goes_into_a_movie_disc(rig):
    job = built(rig("film.mkv"))
    before = Path(job.meta["iso"]).read_bytes()
    for settings, words in (({}, "already"), ({"bd_player": False}, "holds a Blu-ray movie")):
        client = rig("film.mkv", **settings)
        r = apply(client, job, in_place="true")
        assert r.status_code == 409 and words in r.json()["detail"], r.text
        check = client.get(f"/api/outputs/{job.meta['output_dir']}/mixtape", params={"check": "true"}).json()["apply"]
        assert words in check["reason"]
    assert Path(job.meta["iso"]).read_bytes() == before


@pytest.mark.parametrize("bd_player", [True, False])
def test_an_unfinished_image_is_refused(rig, plain, monkeypatch, bd_player):
    client = rig("film.mkv", bd_player=bd_player)
    monkeypatch.setattr(bm, "image_contents", lambda iso: "unfinished")
    r = apply(client, plain, in_place="true")
    assert (r.status_code, r.json()["detail"]) == (409, bm._REFUSALS["unfinished"])


def test_a_film_does_not_go_beside_a_mixtape(rig, plain, monkeypatch):
    monkeypatch.setattr(bm, "image_contents", lambda iso: "mixtape")
    r = apply(rig("film.mkv"), plain, in_place="true")
    assert (r.status_code, r.json()["detail"]) == (409, bm._REFUSALS["mixtape"])
    assert bm.image_problem(Path("x"), movie=False) is None  # files after files is fine


# ───────────────────────── the burn ─────────────────────────


def test_a_burned_movie_disc_gets_its_serial_and_keeps_its_anchors(rig):
    iso = Path(built(rig("film.mkv")).meta["iso"])
    first = disc_id.read_id_from(iso)
    disc_id.set_serial(iso, "KEEP2345")
    got = disc_id.read_id_from(iso)
    assert (got.iso_id, got.disc_serial) == (first.iso_id, "KEEP2345")
    assert bm.verify_movie(iso)["ok"] is True
    with open(iso, "r+b") as f:  # the anchor at the real end of the disc is gone
        f.seek(-S, os.SEEK_END)
        f.write(bytes(S))
    assert bm.verify_movie(iso)["ok"] is False


def test_the_burn_carries_the_disc_id_and_the_warning(rig, monkeypatch):
    client = rig("film.mkv")
    job = built(client)
    started = []

    def start(kind, title, cmd, cwd, uses_drive=False, meta=None, **more):
        started.append(server.Job(id="s", kind=kind, title=title, cmd=[], cwd=str(cwd), meta=meta))
        return started[-1]

    async def snapshot():
        return {"no_disc": False, "is_blank": True, "drive_model": "TEST", "media_type": "BD-R", "mid": "X", "free_sectors": 12_219_392,
                "guardrail": {"status": "ok", "title": "", "detail": "", "format": "bdr", "is_bdr": True}}

    monkeypatch.setattr(server, "start_job", start)
    monkeypatch.setattr(server, "_probe_drive_snapshot", snapshot)
    monkeypatch.setattr(server, "DISC_DEVICE", job.meta["iso"])  # any path that exists: never a drive
    r = client.post("/api/burn", data={"item_id": job.meta["output_dir"], "dummy": "false"})
    assert r.status_code == 200, r.text
    assert started[0].meta["disc_id"] == job.meta["disc_id"] and started[0].meta["stamp_serial"] is True
    assert any(bm.NOTE in line for line in started[0].logs)
    monkeypatch.setattr(bm, "image_contents", lambda iso: "unfinished")
    r = client.post("/api/burn", data={"item_id": job.meta["output_dir"], "dummy": "false"})
    assert r.status_code == 409 and "stopped halfway" in r.json()["detail"]


# ───────────────────────── MCP ─────────────────────────


def test_mcp_takes_the_key():
    assert "bd_player" in mcp_tools.ACTION_ARGS["mixtape"]["config"]
