"""One film as AVCHD on a picture DVD, in the server: the staging, a DVD build, Add to ISO, the burn guard, the check and MCP.
The DVD is a tiny one of 4,096 sectors and the stubs are those of test_bd_mixtape.py: nothing is converted and no drive is used.
The disc itself is tested in test_avchd_dvd.py.
Run from the repo root:  .venv/bin/python -m pytest tests/test_avchd_server.py
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]

from test_bd_mixtape import BD, CD, DVD, N, S, URL, apply, art, bm, finished, job_of, look, rig, server  # noqa: E402, F401

import bluray_disc  # noqa: E402
import disc_id  # noqa: E402
from test_burn_requests import _new_key, _tool  # noqa: E402

PICTURE = f"import sys; open(sys.argv[1], 'wb').write(b'\\x11' * {S * (N - 16)})"  # the generators stop 16 sectors early


@pytest.fixture()
def dvd(rig, monkeypatch):
    """`rig` with a DVD of N sectors, and a 2D art build that writes a pattern."""
    real = server.full_image_sectors
    tiny = lambda preset, presets_dir=None: N if preset == DVD else real(preset, presets_dir)  # noqa: E731
    monkeypatch.setattr(server, "full_image_sectors", tiny)
    monkeypatch.setattr(bm, "full_image_sectors", tiny)
    make = bm.make_bdmv  # rig's stub, which only knows a BD-R
    monkeypatch.setattr(bm, "make_bdmv", lambda src, work, progress=None, cancel=None, kind="bdmv": make(src, work, progress, cancel))
    monkeypatch.setattr(server, "_art2d_solve_cmd", lambda image, out_iso, preset: [sys.executable, "-c", PICTURE, str(out_iso)])
    monkeypatch.setattr(server, "_engine_preset", lambda preset: (preset, N))
    return rig


def built(client, **data):
    job = finished(job_of(art(client, DVD, **data)))
    assert job.status == "done", job.logs[-8:]
    return job


def checked(client, job):
    return client.get(f"/api/outputs/{job.meta['output_dir']}/mixtape", params={"verify": "true"}).json()


# ───────────────────────── the staging ─────────────────────────


def test_a_dvd_preset_takes_a_film(dvd):
    client = dvd("film.mkv", bd_player=False)
    got = client.post(URL, data={"bd_player": "true", "preset": DVD}).json()
    assert (got["bd_player"], got["bd_problem"], got["bd_kind"], got["bd_note"]) == (True, None, "avchd", bm.NOTES["avchd"])
    assert got["bd_movie"]["error"] is None and got["bd_movie"]["total_sectors"] == N and got["layout"]["fits"]
    got = look(client, BD)
    assert (got["bd_kind"], got["bd_note"]) == ("bdmv", bm.NOTES["bdmv"])
    got = look(client, CD)
    assert (got["bd_kind"], got["bd_problem"], got["bd_movie"]) == (None, bm.PRESET_PROBLEM, None)


def test_a_dual_layer_dvd_is_refused(dvd, monkeypatch):
    monkeypatch.setattr(server, "full_image_sectors", lambda preset, presets_dir=None: server.dvd_video.MAX_SECTORS + 16)
    client = dvd("film.mkv", bd_player=False)
    r = client.post(URL, data={"bd_player": "true", "preset": DVD})
    assert (r.status_code, r.json()["detail"]) == (400, bm.PRESET_PROBLEM)
    assert look(client, DVD)["bd_kind"] is None


def test_the_two_players_turn_each_other_off_on_a_dvd(dvd, monkeypatch):
    monkeypatch.setattr(server, "_dvd_problem", lambda *a, **k: None)
    client = dvd("film.mkv", bd_player=False, dvd_player=True)
    got = client.post(URL, data={"bd_player": "true", "preset": DVD}).json()
    assert (got["bd_player"], got["dvd_player"]) == (True, False)
    got = client.post(URL, data={"dvd_player": "true", "preset": DVD}).json()
    assert (got["bd_player"], got["dvd_player"]) == (False, True)


@pytest.mark.parametrize("settings, words", [
    ({"hidden": True}, server.BD_PLAYER_HIDDEN),
    ({"zone": "middle"}, bm.ZONE_PROBLEM),
    ({"zone": "both"}, bm.ZONE_PROBLEM),
])
def test_what_a_dvd_film_cannot_have(dvd, settings, words):
    r = art(dvd("film.mkv", **settings), DVD)
    assert r.status_code == 400 and words in r.json()["detail"]


# ───────────────────────── builds ─────────────────────────


@pytest.mark.parametrize("zone", ["outer", "inner"])
def test_a_dvd_is_built_with_the_film(dvd, zone):
    client = dvd("film.mkv", zone=zone)
    job = built(client)
    iso = Path(job.meta["iso"])
    assert bluray_disc.image_contents(iso) == "movie" and iso.stat().st_size == N * S  # the full disc, also for the inner ring
    meta, mixtape = (json.loads((iso.parent / n).read_text()) for n in ("meta.json", "mixtape.json"))
    assert mixtape["kind"] == "avchd_movie" and mixtape["note"] == bm.NOTES["avchd"] and meta["mixtape"]["avchd_movie"] is True
    stamped = disc_id.read_id_from(iso)
    assert stamped.iso_id == meta["disc_id"] == mixtape["disc_id"] == job.meta["disc_id"]
    assert checked(client, job)["verification"] == {"checked": True, "ok": True, "kind": "avchd_movie", "anchors": 2}
    disc_id.set_serial(iso, "KEEP2345")  # what a burn does
    assert disc_id.read_id_from(iso).disc_serial == "KEEP2345" and bm.verify_movie(iso, "avchd")["ok"]


def tilt(client):
    png = ("image1", ("a.png", server_png(), "image/png")), ("image2", ("b.png", server_png(), "image/png"))
    return client.post("/api/generate/tilt", data={"name": f"av-{time.time_ns()}", "preset": DVD, "mixtape_enabled": "true"}, files=list(png))


def zoetrope(client):
    files = [("frame_files", (f"{i}.png", server_png(), "image/png")) for i in range(16)]
    return client.post("/api/generate/zoetrope", data={"name": f"av-{time.time_ns()}", "preset": DVD, "frames": "16", "mixtape_enabled": "true"}, files=files)


def server_png():
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("L", (64, 64), 128).save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize("make", [tilt, zoetrope])
def test_the_other_dvd_builds_hand_the_film_on(dvd, monkeypatch, make):
    client = dvd("film.mkv")
    seen = {}

    def start(kind, title, cmd, cwd, **more):
        seen.update(meta=more["meta"], title=title)
        return server.Job(id="av", kind=kind, title=title, cmd=[], cwd=str(cwd))

    monkeypatch.setattr(server, "start_job", start)
    r = make(client)
    assert r.status_code == 200, r.text
    assert seen["meta"]["mixtape_splice"]["bd_player"] is True and seen["meta"]["iso_sectors"] == N and " + Movie" in seen["title"]


# ───────────────────────── Add to ISO ─────────────────────────


@pytest.fixture()
def plain(dvd):
    """A finished DVD picture without a Mixtape."""
    return built(dvd("film.mkv", bd_player=False), mixtape_enabled="false")


@pytest.mark.parametrize("in_place", [True, False])
def test_a_film_goes_into_a_finished_dvd(dvd, plain, in_place):
    client = dvd("film.mkv")
    before = disc_id.read_id_from(Path(plain.meta["iso"])).iso_id
    check = client.get(f"/api/outputs/{plain.meta['output_dir']}/mixtape", params={"check": "true"}).json()["apply"]
    assert check["reason"] is None and (check["bd_kind"], check["bd_note"]) == ("avchd", bm.NOTES["avchd"])
    job = finished(job_of(apply(client, plain, in_place=str(in_place).lower())))
    assert job.status == "done", job.logs[-8:]
    assert "Add AVCHD movie (outer ring)" in job.title
    iso = Path(job.meta["iso"])
    assert bluray_disc.image_contents(iso) == "movie" and bm.verify_movie(iso, "avchd")["ok"]
    stamped = disc_id.read_id_from(iso).iso_id
    assert (stamped == before) is in_place and stamped == job.meta["disc_id"]  # a copy is its own disc
    assert json.loads((iso.parent / "meta.json").read_text())["disc_id"] == stamped


def test_nothing_more_goes_into_an_avchd_disc(dvd):
    job = built(dvd("film.mkv"))
    r = apply(dvd("film.mkv", bd_player=False), job, in_place="true")
    assert r.status_code == 409 and "holds an AVCHD movie" in r.json()["detail"]


# ───────────────────────── the burn guard ─────────────────────────


def half_written(iso):
    with open(iso, "r+b") as f:
        f.seek(16 * S)
        f.write(bluray_disc.UNFINISHED)


@pytest.fixture()
def drive(monkeypatch):
    """A blank DVD in a drive that does not exist: burns are only recorded."""
    started = []

    def start(kind, title, cmd, cwd, uses_drive=False, meta=None, **more):
        started.append(server.Job(id="s", kind=kind, title=title, cmd=[], cwd=str(cwd), meta=meta))
        return started[-1]

    async def snapshot():
        return {"no_disc": False, "is_blank": True, "drive_model": "TEST", "media_type": "DVD-R", "mid": "X", "free_sectors": 2_297_888,
                "guardrail": {"status": "ok", "title": "", "detail": "", "format": "dvd", "is_bdr": False}}

    def on(iso):
        monkeypatch.setattr(server, "start_job", start)
        monkeypatch.setattr(server, "_probe_drive_snapshot", snapshot)
        monkeypatch.setattr(server, "DISC_DEVICE", str(iso))  # any path that exists: never a drive
        return started

    return on


def burn(client, output_dir):
    return client.post("/api/burn", data={"item_id": output_dir, "dummy": "false"})


def test_the_burn_window_refuses_a_half_written_dvd(dvd, drive):
    client = dvd("film.mkv")
    job = built(client)
    started = drive(job.meta["iso"])
    r = burn(client, job.meta["output_dir"])
    assert r.status_code == 200, r.text
    assert started[0].meta["stamp_serial"] is True and started[0].meta["disc_id"] == job.meta["disc_id"]
    assert any("AVCHD movie disc: " + bm.NOTES["avchd"] in line for line in started[0].logs)
    half_written(job.meta["iso"])
    r = burn(client, job.meta["output_dir"])
    assert r.status_code == 409 and "stopped halfway" in r.json()["detail"] and len(started) == 1


def test_an_iso_without_details_is_refused_too(dvd, drive):
    """An image somebody put into an output folder by hand: no meta.json says what it is."""
    client = dvd("film.mkv")
    out = server.OUTPUTS_DIR / f"20261224-000000_pytest-av-{time.time_ns()}"
    out.mkdir(parents=True)
    try:
        (out / "disc.iso").write_bytes(bytes(S * 64))
        half_written(out / "disc.iso")
        started = drive(out / "disc.iso")
        r = burn(client, out.name)
        assert r.status_code == 409 and "stopped halfway" in r.json()["detail"] and not started
    finally:
        shutil.rmtree(out)


def test_mcp_burn_iso_refuses_a_half_written_dvd(dvd, drive):
    client = dvd("film.mkv")
    client.ctx = server.app.state.assistants
    client.ctx.burns._reqs.clear()
    client.ctx.burns._last_create.clear()
    job = built(client)
    started = drive(job.meta["iso"])
    half_written(job.meta["iso"])
    key = _new_key(client, name="avchd-test")
    asked = _tool(client, key["secret"], "burn_iso", {"iso_id": job.meta["output_dir"], "dry_run": False})
    assert asked["isError"] is False, asked
    rid = asked["structuredContent"]["request_id"]
    r = client.post(f"/api/assistants/burn-requests/{rid}/approve", json={})
    assert "stopped halfway" in r.text and not started
    client.ctx.burns._reqs.clear()
