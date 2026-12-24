"""The Mixtape data ring against the Tilt picture and the Zoetrope frame ring: the geometry, the client's copy of it,
and the generate endpoints that block an overlap."""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import parallax  # noqa: E402
import server  # noqa: E402


@pytest.mark.parametrize("width,move_x,move_y,rotate,aspect", [
    (30, 0, 0, 0, 1.0),
    (50, 10, -20, 30, 16 / 9),
    (116, 0, -41, 0, None),
    (65, -35, 12, -135, 0.4),
])
def test_tilt_reach_matches_the_placed_picture(tmp_path, width, move_x, move_y, rotate, aspect):
    """The computed radii against the pixels _place_tilt_image really writes."""
    a = aspect or 1.0
    src = tmp_path / "src.png"
    Image.new("RGB", (int(400 * min(1, a)), int(400 * min(1, 1 / a))), "white").save(src)
    out = server._place_tilt_image(src, width, move_x, move_y, dest_dir=tmp_path, out_stem="o", rotate_deg=rotate)
    near, far = server._tilt_reach(width, move_x, move_y, rotate, aspect)
    if out == src:  # full disc: the picture goes through as it is
        assert near == pytest.approx(0) and far == pytest.approx(58 * math.sqrt(2))
        return
    im = Image.open(out).convert("L")
    lit = [math.hypot((x + 0.5) / 10 - 60, (y + 0.5) / 10 - 60)
           for y in range(im.height) for x in range(im.width) if im.getpixel((x, y)) > 127]
    # The canvas is 120 mm: a corner past it is cut off.
    assert min(lit) == pytest.approx(near, abs=0.3)
    assert max(lit) <= far + 0.3
    if far < 60:
        assert max(lit) == pytest.approx(far, abs=0.3)


@pytest.mark.parametrize("n,aspect", [(6, 1.0), (16, 1.0), (36, 1.0), (16, 16 / 9), (8, 0.5), (64, 1.0), (120, 1.0)])
def test_zoetrope_band_matches_the_composed_disc(n, aspect):
    size = 1200
    frames = [Image.new("L", (int(400 * min(1, aspect)), int(400 * min(1, 1 / aspect))), 255) for _ in range(n)]
    disc = server._compose_zoetrope_disc(frames, size=size)
    r_in, r_out = parallax.zoetrope_band(n, aspect)
    lit = [math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2) / 10
           for y in range(size) for x in range(size) if disc.getpixel((x, y)) > 127]
    assert min(lit) == pytest.approx(r_in, abs=0.4)
    # The frames are flat: their outer corners reach a little past the ring's outer edge.
    half_w = (r_out - r_in) * aspect / 2
    assert r_out - 0.4 <= max(lit) <= math.hypot(half_w, r_out) + 0.4


def test_client_reach_matches_server():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    tilt = [{"v": {"width": w, "move_x": x, "move_y": y, "rotate": r}, "aspect": a}
            for w in (15, 50, 116, 300) for x, y in ((0, 0), (0, -41), (23, -8)) for r in (0, 37, -90)
            for a in (None, 0.4, 2.5)]
    zoe = [{"n": n, "aspect": a} for n in (6, 16, 36, 120) for a in (None, 0.1, 0.5, 1.0, 1.78, 9.0)]
    script = (
        "const fs=require('fs'),vm=require('vm');const c={document:{addEventListener(){}},Math};vm.createContext(c);"
        f"vm.runInContext(fs.readFileSync({json.dumps(str(ROOT / 'app' / 'static' / 'parallax.js'))},'utf8'),c);"
        "const i=JSON.parse(fs.readFileSync(0,'utf8'));const t=vm.runInContext('tiltReach',c),z=vm.runInContext('zoetropeReach',c);"
        "process.stdout.write(JSON.stringify([i[0].map(k=>t(k.v,k.aspect)),i[1].map(k=>z(k.n,k.aspect))]))"
    )
    out = subprocess.run([node, "-e", script], input=json.dumps([tilt, zoe]), capture_output=True, text=True, check=True)
    js_tilt, js_zoe = json.loads(out.stdout)
    for c, got in zip(tilt, js_tilt):
        v = c["v"]
        near, far = server._tilt_reach(v["width"], v["move_x"], v["move_y"], v["rotate"], c["aspect"])
        assert (got["near"], got["far"]) == pytest.approx((near, far)), c
    for c, got in zip(zoe, js_zoe):
        near, far = server._zoetrope_reach(c["n"], c["aspect"] or 1.0)
        assert (got["near"], got["far"]) == pytest.approx((near, far)), c


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    cli = tmp_path / "holostudio3d"
    cli.write_text('#!/bin/sh\nwhile [ $# -gt 0 ]; do case $1 in --out|--iso-output) out=$2;; esac; shift; done\nprintf ISO > "$out"\n')
    cli.chmod(0o755)
    (tmp_path / "disc-image-studio").symlink_to(cli)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    before = set(server.JOBS)
    with TestClient(server.app) as c:
        yield c
        # The generate requests of some tests are not waited for: let their jobs end while the app's event loop is still
        # up (after it closes they would stay "running" in server.JOBS and make later tests on this worker see a busy server).
        end = time.time() + 60
        while time.time() < end and any(j.status in ("queued", "running") for i, j in list(server.JOBS.items()) if i not in before):
            time.sleep(0.02)


@pytest.fixture()
def ring(client):
    """A Mixtape with one file (200 MB unless said), in the zone asked for; the staging is put back afterwards."""
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    big = server.MIXTAPE_FILES_DIR / f"ring-{uuid.uuid4().hex[:8]}.mp3"
    def set_zone(zone, mb=200):
        with big.open("wb") as f:
            f.truncate(mb * 1000 * 1000)  # sparse
        item = {"id": big.stem, "name": big.name, "folder": "Audio", "stored_name": big.name}
        server._save_mixtape_staging({**server._load_mixtape_staging(), "zone": zone, "include_guide": True, "files": [item]})

    yield set_zone
    server._save_mixtape_staging(before)
    big.unlink(missing_ok=True)


def upload(field, size=(64, 64)):
    b = io.BytesIO()
    Image.new("RGB", size, "white").save(b, "PNG")
    return (field, (f"{field}-{uuid.uuid4().hex[:6]}.png", b.getvalue(), "image/png"))


def tilt(client, **data):
    return client.post("/api/generate/tilt", data={"name": f"r-{uuid.uuid4().hex[:8]}", "mixtape_enabled": "true", **data},
                       files=[upload("image1")])


def zoetrope(client, **data):
    return client.post("/api/generate/zoetrope", data={"name": f"r-{uuid.uuid4().hex[:8]}", "mixtape_enabled": "true", **data},
                       files=[upload("frame_files") for _ in range(16)])


@pytest.mark.parametrize("zone,data,fitted", [
    ("outer", {}, True),  # Full Disc, the default
    ("inner", {}, False),  # over the disc centre: only its middle is lost
    ("outer", {"width": "20", "move_y": "0"}, False),
    ("inner", {"width": "20", "move_y": "0"}, False),
    ("outer", {"width": "50", "move_y": "0"}, True),  # Medium reaches 70 mm
    ("inner", {"width": "50", "move_y": "0"}, True),  # and down to 16 mm, inside the ring from 24 mm
    ("outer", {"width": "20", "move_y": "0", "parallax_axis": "vertical"}, False),
])
def test_a_tilt_picture_is_made_to_fit(client, ring, zone, data, fitted):
    ring(zone)
    r = tilt(client, **data)
    assert r.status_code == 200, r.text
    fit = r.json()["meta"].get("picture_fit")
    assert bool(fit) is fitted
    if fitted:
        lo, hi = fit["free_mm"]
        assert fit["used"]["width"] < fit["asked"]["width"] and hi - lo >= 10


@pytest.mark.parametrize("zone,fitted", [("outer", True), ("inner", False)])
def test_zoetrope_frames_are_made_to_fit(client, ring, zone, fitted):
    ring(zone, mb=600)  # an outer ring of this size starts inside 56.5 mm
    r = zoetrope(client)
    assert r.status_code == 200, r.text
    fit = r.json()["meta"].get("picture_fit")
    assert bool(fit) is fitted
    if fitted:
        assert fit["used"]["ring_mm"][1] < fit["free_mm"][1] < fit["asked"]["ring_mm"][1] + 1


def test_a_picture_with_too_little_room_is_refused(client, ring):
    ring("outer", mb=3900)
    for r in (tilt(client), hologram(client, mixtape_enabled="true")):
        assert r.status_code == 400 and "too little room for this picture" in r.json()["detail"], r.text


def test_zoetrope_without_mixtape_and_art2d_are_not_blocked(client, ring):
    ring("outer", mb=600)
    assert zoetrope(client, mixtape_enabled="false").status_code == 200
    r = client.post("/api/generate/art2d", data={"name": f"r-{uuid.uuid4().hex[:8]}", "mixtape_enabled": "true"},
                    files=[upload("image_file")])
    assert r.status_code == 200, r.text


def test_preview_tells_the_frames_shape_and_number(client):
    r = client.post("/api/preview/zoetrope", files=[upload("frame_files", (80, 40)) for _ in range(8)])
    assert r.status_code == 200, r.text
    assert float(r.headers["x-frame-aspect"]) == pytest.approx(2.0)
    assert r.headers["x-frame-count"] == "8"


# ── applying a Mixtape to a finished ISO ──────────────────────────────────────


def finished(response):
    """The output folder of a generate request, once its job is over, with its ISO made as big as a real one."""
    assert response.status_code == 200, response.text
    job = server.JOBS[response.json()["id"]]
    end = time.time() + 30
    while job.finished_at is None and time.time() < end:
        time.sleep(0.02)
    assert job.status == "done", job.logs[-8:]
    out_dir = server.OUTPUTS_DIR / job.meta["output_dir"]
    with next(out_dir.glob("*.iso")).open("r+b") as f:
        f.truncate(2_295_104 * 2048)  # sparse
    return out_dir


def hologram(client, **data):
    return client.post("/api/generate/hologram",
                       data={"name": f"a-{uuid.uuid4().hex[:8]}", "mode": "two", **data},
                       files=[upload("left_file"), upload("right_file")])


def check(client, out_dir, zone="outer"):
    r = client.get(f"/api/outputs/{out_dir.name}/mixtape", params={"check": "true", "zone": zone})
    assert r.status_code == 200, r.text
    return r.json()["apply"]


def forget_picture(out_dir):
    """An output as 1.6.0 wrote it: meta.json without the picture's place."""
    meta = json.loads((out_dir / "meta.json").read_text())
    del meta["picture"]
    (out_dir / "meta.json").write_text(json.dumps(meta))


@pytest.mark.parametrize("old", [False, True])
def test_apply_refuses_a_picture_under_the_ring(client, ring, old):
    plain = {"mixtape_enabled": "false"}
    full = finished(tilt(client, **plain))
    small = finished(tilt(client, width="20", move_y="0", **plain))
    ring("outer")
    if old:
        forget_picture(full)
        forget_picture(small)
    assert check(client, small)["reason"] is None
    assert "This disc's picture overlaps the Mixtape outer data ring" in check(client, full)["reason"]
    assert ("did not record" in check(client, full)["reason"]) is old

    before = sorted(server.OUTPUTS_DIR.iterdir())
    for in_place in ("true", "false"):
        r = client.post(f"/api/outputs/{full.name}/apply-mixtape", data={"in_place": in_place})
        assert r.status_code == 400, r.text
        assert "overlaps" in r.json()["detail"]
    assert sorted(server.OUTPUTS_DIR.iterdir()) == before
    assert not (full / "mixtape.json").exists()


def test_apply_checks_zoetrope_and_hologram_outputs(client, ring):
    frames = finished(zoetrope(client, mixtape_enabled="false"))
    holo = finished(hologram(client, width="26"))
    copies = finished(hologram(client, width="26", copies="3"))
    ring("outer", mb=600)
    assert check(client, holo)["reason"] is None
    assert check(client, copies)["reason"] is None  # turned around the hub: each copy reaches as far as the first
    ring("inner")
    assert check(client, frames, "inner")["reason"] is None
    ring("outer", mb=600)
    for old in (False, True):
        if old:
            for d in (frames, holo, copies):
                forget_picture(d)
        assert "picture overlaps" in check(client, frames)["reason"]
    assert "did not record" in check(client, copies)["reason"]
    # Its pictures' shape was not saved: a tall one would reach 57.3 mm, so that is assumed.
    assert "did not record" in check(client, holo)["reason"]
    ring("inner")
    assert "overlaps the Mixtape inner data ring" in check(client, holo, "inner")["reason"]


@pytest.mark.parametrize("width,ok", [("26", True), ("50", False)])
def test_generate_with_copies_fits_the_real_size(client, ring, width, ok):
    ring("outer", mb=600)
    r = hologram(client, width=width, copies="3", mixtape_enabled="true")
    assert r.status_code == 200, r.text  # accepted; the fake engine's ISO is too small to splice, so the job itself can't finish
    meta = r.json()["meta"]
    assert meta["mixtape_splice"]["zone"] == "outer"
    assert ("picture_fit" in meta) is not ok
    if not ok:
        assert meta["picture_fit"]["asked"]["width"] == 50 > meta["picture_fit"]["used"]["width"]


def test_apply_notes_what_it_cannot_check(client, ring):
    art = finished(client.post("/api/generate/art2d", data={"name": f"a-{uuid.uuid4().hex[:8]}"},
                               files=[upload("image_file")]))
    unknown = finished(tilt(client, mixtape_enabled="false"))
    (unknown / "project.json").unlink()
    forget_picture(unknown)
    ring("outer")
    res = check(client, art)
    assert (res["reason"], res["note"]) == (None, "2D Art fills the disc: the data ring replaces the edge of the artwork.")
    assert res["bands"][0]["zone"] == "outer" and res["iso_bytes"] > 0  # what the confirm dialog shows
    assert check(client, unknown)["reason"] is None
    assert "can't tell where" in check(client, unknown)["note"]
