"""The server and MCP side of the Mixtape's middle ring and of files the picture runs through (docs/specs/hidden-mixtape.md).
The disc images are 16 MB files in which every sector holds its own number; no engine and no drive is used."""

from __future__ import annotations

import io
import itertools
import json
import math
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

import dvd_video  # noqa: E402
import mcp_tools  # noqa: E402
import mixtape  # noqa: E402
import parallax  # noqa: E402
import server  # noqa: E402
from test_mcp_parity import key, ok  # noqa: E402,F401
from test_mixtape_middle import SECTORS, bd_preset, changed_sectors, claimed, patterned, read_files  # noqa: E402
from test_picture_fit import node_reach  # noqa: E402

DVD, BD, CD = "dvd-5-120mm", "bdr-25-htl", "cd-80"
URL = "/api/mixtape/staging/config"
NEW = {"hidden": False, "share": 0.25, "middle_mm": None}


@pytest.fixture(scope="module")
def client():
    with TestClient(server.app) as c:
        yield c


@pytest.fixture()
def stage():
    """`stage(sizes, **settings)` stages (sparse) files of these sizes in bytes; the staging is put back afterwards."""
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    made = []

    def put(*sizes, **settings):
        files = []
        for i, size in enumerate(sizes):
            p = server.MIXTAPE_FILES_DIR / f"hid-{uuid.uuid4().hex[:8]}.bin"
            with p.open("wb") as f:
                f.write(bytes([i + 1]) * min(size, 1000))
                f.truncate(size)
            made.append(p)
            files.append({"id": p.stem, "name": f"file {i}.bin", "folder": "Extras", "stored_name": p.name})
        server._save_mixtape_staging({**server._default_mixtape_staging(), "files": files, **settings})

    yield put
    server._save_mixtape_staging(before)
    for p in made:
        p.unlink(missing_ok=True)


@pytest.fixture()
def disc():
    """`disc(**meta)` makes a finished output with a 16 MB patterned image; `reach` is where its picture lies."""
    made = []

    def make(reach=(28.0, 52.0), sectors=SECTORS, **meta):
        out = server.OUTPUTS_DIR / f"hid-{uuid.uuid4().hex[:8]}"
        out.mkdir(parents=True)
        made.append(out)
        patterned(out / "disc.iso", sectors)
        doc = {"name": "disc", "preset": DVD, "picture": {"reach_mm": list(reach), "copies": 1}, **meta}
        (out / "meta.json").write_text(json.dumps(doc))
        return out

    yield make
    for d in made:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture()
def jobs(monkeypatch):
    """The jobs that would have started: SimpleNamespace(meta, py_task)."""
    started = []

    def start(kind, title, cmd, cwd, **options):
        job = SimpleNamespace(id=uuid.uuid4().hex, kind=kind, title=title, meta=options.get("meta") or {}, py_task=options.get("py_task"))
        job.to_dict = lambda: {"id": job.id, "meta": job.meta}
        started.append(job)
        return job

    monkeypatch.setattr(server, "start_job", start)
    before = set(server.OUTPUTS_DIR.glob("*"))
    yield started
    for d in set(server.OUTPUTS_DIR.glob("*")) - before:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(server.UPLOADS_DIR / d.name, ignore_errors=True)


def look(client, preset=DVD):
    return client.get("/api/mixtape/staging", params={"preset": preset}).json()


def refused(client, preset=DVD, **data):
    r = client.post(URL, data={"preset": preset, **data})
    assert r.status_code == 400, r.text
    return r.json()["detail"]


def build(client, kind="tilt", **data):
    b = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(b, "PNG")
    field = {"tilt": "image1", "art2d": "image_file"}[kind]
    return client.post(f"/api/generate/{kind}", data={"name": f"hid-{uuid.uuid4().hex[:8]}", "mixtape_enabled": "true", **data},
                       files=[(field, (f"{uuid.uuid4().hex[:6]}.png", b.getvalue(), "image/png"))])


# ── Settings ──


def test_old_staging_files_load_with_everything_off(stage):
    stage(1000)
    doc = json.loads(server.MIXTAPE_MANIFEST_FILE.read_text())
    for key in NEW:
        del doc[key]
    server.MIXTAPE_MANIFEST_FILE.write_text(json.dumps(doc))
    got = server._load_mixtape_staging()
    assert {k: got[k] for k in NEW} == NEW


@pytest.mark.parametrize("bad", [{"share": 0.9, "middle_mm": 5}, {"share": "x", "middle_mm": "x"}, {"share": None, "middle_mm": 1e9}])
def test_a_hand_edited_staging_file_is_put_right(stage, bad):
    stage(1000)
    server.MIXTAPE_MANIFEST_FILE.write_text(json.dumps({**json.loads(server.MIXTAPE_MANIFEST_FILE.read_text()), **bad}))
    got = server._load_mixtape_staging()
    assert (got["share"], got["middle_mm"]) == (0.25, None)


def test_the_settings_round_trip(client, stage):
    stage(5_000_000)
    got = look(client)
    assert {k: got[k] for k in NEW} == NEW and got["hidden_problem"] is None and "hidden" not in got["layout"]

    r = client.post(URL, data={"hidden": "true", "share": "0.4", "zone": "middle", "middle_mm": "41.5"})
    assert r.status_code == 200, r.text
    got = look(client)
    assert (got["hidden"], got["share"], got["zone"], got["middle_mm"]) == (True, 0.4, "middle", 41.5)
    lay = got["layout"]
    assert (lay["hidden"], lay["share"], lay["middle_mm"], lay["limit_error"]) == (True, 0.4, 41.5, None) and lay["summary"]

    client.post(URL, data={"include_guide": "false"})  # other settings leave them alone
    assert look(client)["middle_mm"] == 41.5
    got = client.post(URL, data={"middle_mm": "0", "hidden": "false"}).json()
    assert (got["middle_mm"], got["hidden"], got["share"]) == (None, False, 0.4)
    assert "hidden" not in got["layout"] and got["layout"]["middle_range_mm"]


@pytest.mark.parametrize("data,text", [
    ({"share": "0.09"}, mixtape.BAD_SHARE), ({"share": "0.51"}, mixtape.BAD_SHARE), ({"share": "nan"}, mixtape.BAD_SHARE),
    ({"middle_mm": "19"}, server.BAD_MIDDLE_MM), ({"middle_mm": "-1"}, server.BAD_MIDDLE_MM),
    ({"middle_mm": "61"}, server.BAD_MIDDLE_MM), ({"middle_mm": "nan"}, server.BAD_MIDDLE_MM), ({"middle_mm": "inf"}, server.BAD_MIDDLE_MM),
])
def test_bad_values_change_nothing(client, stage, data, text):
    stage(1000)
    assert refused(client, zone="middle", **data) == text
    got = look(client)
    assert got["zone"] == "outer" and {k: got[k] for k in NEW} == NEW


def test_where_hidden_cannot_be_used(client, stage, monkeypatch):
    monkeypatch.setattr(dvd_video, "tools_available", lambda: True)
    stage(1000)
    assert look(client, CD)["hidden_problem"] == mixtape.CD_HIDDEN == refused(client, CD, hidden="true")
    stage(1000, dvd_player=True)
    assert look(client)["hidden_problem"] == mixtape.DVD_PLAYER_HIDDEN == refused(client, hidden="true")
    assert client.post(URL, data={"hidden": "true", "dvd_player": "false"}).status_code == 200
    assert refused(client, dvd_player="true") == mixtape.DVD_PLAYER_HIDDEN  # and the other way round
    stage(1000, cd_player=True)
    assert look(client)["hidden_problem"] == server.CD_PLAYER_HIDDEN == refused(client, hidden="true")

    stage(1000, hidden=True)  # then another disc is picked: shown, and it can still be turned off
    got = look(client, CD)
    assert got["hidden_problem"] == got["layout"]["limit_error"] == mixtape.CD_HIDDEN
    assert client.post(URL, data={"preset": CD, "volume_label": "OTHER"}).status_code == 200
    assert client.post(URL, data={"preset": CD, "hidden": "false"}).json()["layout"]["limit_error"] is None


def test_room_for_one_more_file(stage):
    stage(100_000_000)
    plain = server._mixtape_free_bytes(DVD)
    stage(100_000_000, hidden=True)
    hidden = server._mixtape_free_bytes(DVD)
    assert hidden < 0.26 * plain
    stage(100_000_000, hidden + 1000, hidden=True)  # what it says fits does fit
    lay = server._mixtape_staging_payload(DVD)["layout"]
    assert lay["fits"] and lay["limit_error"] is None
    stage(9_000_000_000, hidden=True)
    assert server._mixtape_free_bytes(DVD) == 0
    stage(100_000_000, zone="middle", middle_mm=50.0)
    assert server._mixtape_free_bytes(DVD) < 0.4 * plain
    stage(100_000_000, server._mixtape_free_bytes(DVD), zone="middle", middle_mm=50.0)
    assert server._mixtape_staging_payload(DVD)["layout"]["limit_error"] is None


# ── Builds ──


@pytest.mark.parametrize("zone", ["outer", "inner", "middle"])
def test_hidden_files_do_not_shrink_the_picture(client, stage, jobs, zone):
    stage(300_000_000, zone=zone, middle_mm=50.0)
    assert build(client).status_code == 200
    stage(300_000_000, zone=zone, middle_mm=50.0, hidden=True, share=0.3)
    r = build(client)
    assert r.status_code == 200, r.text
    plain, hidden = jobs
    assert ("picture_fit" in plain.meta) is (zone != "inner")  # a full disc picture only loses its middle at the hub
    assert "picture_fit" not in hidden.meta
    spec = hidden.meta["mixtape_splice"]
    assert (spec["hidden"], spec["share"], spec["zone"]) == (True, 0.3, zone)
    assert server._mixtape_space(spec) is None and server._mixtape_space(plain.meta["mixtape_splice"]) is not None


def test_a_build_that_cannot_work_is_refused_before_it_starts(client, stage, jobs):
    stage(2_500_000_000, hidden=True)
    want = look(client)["layout"]["limit_error"]
    r = build(client)
    assert (r.status_code, r.json()["detail"]) == (400, want) and "share" in want
    stage(300_000_000, zone="middle", middle_mm=57.5)
    want = look(client)["layout"]["limit_error"]
    r = build(client)
    assert (r.status_code, r.json()["detail"]) == (400, want) and want
    assert not jobs


@pytest.mark.parametrize("settings,full", [
    ({"zone": "outer"}, True), ({"zone": "inner"}, False), ({"zone": "middle"}, True), ({"zone": "inner", "hidden": True}, True),
])
def test_a_blu_ray_build_writes_the_whole_disc(client, stage, jobs, monkeypatch, settings, full):
    seen = {}
    monkeypatch.setattr(server, "build_bdr_art2d_iso", lambda *a, **k: seen.update(k))
    stage(50_000_000, **settings)
    r = build(client, "art2d", preset=BD)
    assert r.status_code == 200, r.text
    jobs[0].py_task(print, lambda: False)
    assert seen["force_full"] is full
    if full:
        assert look(client, BD)["layout"]["total_sectors"] == server._bd_full_sectors(BD)


# ── Into a finished image ──


def picked(client, out, **params):
    r = client.get(f"/api/outputs/{out.name}/mixtape", params={"check": "true", **params})
    assert r.status_code == 200, r.text
    return r.json()["apply"]


def apply(client, out, **data):
    return client.post(f"/api/outputs/{out.name}/apply-mixtape", data=data)


@pytest.mark.parametrize("preset", [DVD, "small-bd"])
@pytest.mark.parametrize("options", [
    {"zone": "outer", "hidden": "true", "share": "0.3"},
    {"zone": "inner", "hidden": "true"},
    {"zone": "middle", "hidden": "true", "middle_mm": "40"},
    {"zone": "middle", "middle_mm": "53"},
])
def test_the_disc_gets_what_the_layout_shows(client, stage, disc, jobs, monkeypatch, tmp_path, preset, options):
    monkeypatch.setattr(server, "PRESETS_DIR", bd_preset(tmp_path))
    stage(900_000, 30_000, 500_000, include_guide=False)
    out = disc(preset=preset)
    before = (out / "disc.iso").read_bytes()
    shown = picked(client, out, **options)
    assert shown["reason"] is None and ("room" in shown) is ("hidden" not in options)
    r = apply(client, out, **options)
    assert r.status_code == 200, r.text
    spec = jobs[0].meta["mixtape_splice"]
    if spec["hidden"]:
        assert shown["note"] == spec["summary"] != ""

    server._execute_mixtape_splice_sync(json.loads(json.dumps(spec)), lambda line: None)
    after, manifest = (out / "disc.iso").read_bytes(), json.loads((out / "mixtape.json").read_text())
    layout = mixtape.compute_mixtape_layout(
        spec["files"], preset=preset, include_guide=False, presets_dir=tmp_path, iso_total_sectors=SECTORS,
        **{k: spec[k] for k in ("zone", "hidden", "share", "middle_mm")})
    same = ("lba_start", "lba_end")
    assert [[b[k] for k in same] for b in manifest["bands"]] == [[b[k] for k in same] for b in shown["bands"]] == [[b[k] for k in same] for b in layout["bands"]]
    if spec["hidden"]:
        assert manifest["hidden_area"] == layout["hidden_area"] and manifest["share"] == float(options.get("share", 0.25))
    else:
        assert "hidden" not in manifest
    assert changed_sectors(before, after) <= claimed(manifest)  # the picture between the files is as it was
    assert sorted(len(d) for d in read_files(after).values()) == [30_000, 500_000, 900_000]
    meta = json.loads((out / "meta.json").read_text())["mixtape"]
    assert meta.get("hidden", False) is spec["hidden"] and meta.get("middle_mm") == manifest.get("middle_mm")


def test_the_staged_settings_count_unless_others_are_asked(client, stage, disc, jobs):
    stage(200_000, zone="middle", middle_mm=40.0, hidden=True, share=0.5)
    assert apply(client, disc()).status_code == 200
    assert apply(client, disc(reach=(28, 40)), hidden="false", middle_mm="53").status_code == 200
    first, second = (j.meta["mixtape_splice"] for j in jobs)
    assert (first["hidden"], first["share"], first["middle_mm"]) == (True, 0.5, 40.0)
    assert (second["hidden"], second["middle_mm"]) == (False, 53.0)
    for bad, text in (({"share": "2"}, mixtape.BAD_SHARE), ({"middle_mm": "10"}, server.BAD_MIDDLE_MM)):
        r = apply(client, disc(), **bad)
        assert (r.status_code, r.json()["detail"]) == (400, text)


@pytest.mark.parametrize("in_place", ["true", "false"])
def test_hidden_files_do_not_go_over_a_mixtape(client, stage, disc, jobs, in_place):
    stage(200_000)
    out = disc()
    assert apply(client, out, zone="outer").status_code == 200
    server._execute_mixtape_splice_sync(jobs[0].meta["mixtape_splice"], lambda line: None)
    folders = set(server.OUTPUTS_DIR.iterdir())
    for lost in (False, True):  # also when only the image itself tells
        if lost:
            (out / "mixtape.json").unlink()
        assert picked(client, out, hidden="true")["reason"] == mixtape.HIDDEN_OVER_MIXTAPE
        r = apply(client, out, hidden="true", in_place=in_place)
        assert (r.status_code, r.json()["detail"]) == (409, mixtape.HIDDEN_OVER_MIXTAPE)
    assert len(jobs) == 1 and set(server.OUTPUTS_DIR.iterdir()) == folders


def test_a_compact_blu_ray_image_is_refused(client, stage, disc, jobs):
    stage(200_000)
    out = disc(preset=BD)
    for options, text in (
        ({"zone": "outer"}, server.BD_SMALL_IMAGE_PROBLEM), ({"zone": "middle"}, mixtape.BD_SMALL_MIDDLE_RING),
        ({"zone": "inner", "hidden": "true"}, mixtape.BD_SMALL_HIDDEN), ({"zone": "middle", "hidden": "true"}, mixtape.BD_SMALL_HIDDEN),
    ):
        r = apply(client, out, **options)
        assert (r.status_code, r.json()["detail"]) == (400, text)
        assert picked(client, out, **options)["reason"] == text
    assert not jobs


# ── The picture beside a middle ring ──


def test_a_middle_ring_conflict_is_called_that(client, stage, disc):
    stage(200_000)
    for reach, clash in (((28, 52), True), ((28, 39.9), False), ((55, 57), False)):
        reason = picked(client, disc(reach=reach), zone="middle", middle_mm="40")["reason"]
        assert ("overlaps the Mixtape middle data ring (40.0-" in (reason or "")) is clash, (reach, reason)


def test_the_wider_side_of_a_middle_ring_is_free():
    def free(r0, r1, *more, estimated=False):
        s = parallax.free_space([{"zone": "middle", "r0_mm": r0, "r1_mm": r1}, *more], 58.0, estimated=estimated)
        return s.lo, s.hi

    assert free(50, 53) == (0, 50) and free(30, 33) == (33, 58)
    assert free(40, 44) == (0, 40)  # 15.5 mm from the clamping area against 14
    assert free(50, 50.01) == (0, 58)
    assert free(30, 33, estimated=True) == (pytest.approx(33.39), 58)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_client_and_server_agree_beside_a_middle_ring():
    cases, want = [], []
    limits = server.gen_limits.hologram_moves(bdr=False, vertical=False, full=False)
    for (r0, r1), estimated in itertools.product([(30, 33), (40, 43), (40, 43.6), (41.25, 41.25), (50, 53)], (False, True)):
        space = parallax.free_space([{"zone": "middle", "r0_mm": r0, "r1_mm": r1}], 58.0, estimated=estimated)
        given = {"space": [[{"zone": "middle", "r0": r0, "r1": r1}], 58, estimated]}
        for width, large, my in itertools.product((20, 50, 116), (False, True), (-20, 0)):
            v = {"width": width, "large": large, "move_x": 0, "move_y": my, "vertical": False, "bdr": False, "full_disc": False}
            cases.append({**given, "fit": v, "aspect": 1.0})
            want.append(parallax.fit_hologram(space, width, large, 0, my, limits=limits, vertical=False, bdr=False, aspect=1.0, full=False))
        for width, cover in itertools.product((30, 116), (False, True)):
            cases.append({**given, "placed": {"width": width, "cx": 0, "cy": 41, "rotate": 0, "aspects": [1.0], "cover": cover, "maxWidth": 240}})
            want.append(parallax.fit_placed(space, width, 0, 41, 0, [1.0], cover=cover, max_width=240))
    assert any(want)
    for case, got, ours in zip(cases, node_reach(cases), want):
        assert (got is None) == (ours is None), case
        if got is not None:
            assert list(got.values()) == pytest.approx(list(ours), abs=0.011), case


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_client_and_server_agree_on_the_room_of_hidden_files():
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    start = js.index("  function mixtapeRingRoom(")
    func = js[start:js.index("\n  }\n", start) + 4]
    reaches = [[30, 45], [26.5, 57], [40.2, 41]]
    lays = [mixtape.compute_mixtape_layout([], preset=p, hidden=h, share=s) for p, (h, s) in itertools.product((DVD, BD), ((False, None), (True, 0.1), (True, 0.37)))]
    script = f"{func}\nconst r={json.dumps(reaches)};process.stdout.write(JSON.stringify({json.dumps(lays)}.map(l=>r.map(([a,b])=>mixtapeRingRoom(l,a,b)))))"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == [[mixtape.ring_room(lay, a, b) for a, b in reaches] for lay in lays]


# ── MCP ──


def test_mcp_passes_the_settings_on(client, key, stage, disc, jobs):
    for tool, action in (("mixtape", "config"), ("output", "apply_mixtape")):
        assert set(NEW) <= set(mcp_tools.ACTION_ARGS[tool][action])
    stage(200_000)
    ok(client, key, "mixtape", action="config", zone="middle", middle_mm=40, hidden=True, share=0.3)
    got = look(client)
    assert (got["zone"], got["middle_mm"], got["hidden"], got["share"]) == ("middle", 40.0, True, 0.3)
    ok(client, key, "output", action="apply_mixtape", id=disc().name, zone="middle", middle_mm=53, hidden=False)
    spec = jobs[0].meta["mixtape_splice"]
    assert (spec["zone"], spec["middle_mm"], spec["hidden"], spec["share"]) == ("middle", 53.0, False, 0.3)
