"""Vertical parallax: turned inputs, placement, view order, API validation, project round trip."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import parallax  # noqa: E402

CW = Image.Transpose.ROTATE_270  # what turning the disc clockwise does to a picture on it


def corner_png(w=40, h=20, level=255, corner=(0, 0)) -> Image.Image:
    """Black picture with one bright 4 px corner, so its orientation can be read back."""
    im = Image.new("RGB", (w, h))
    x, y = corner
    im.paste((level,) * 3, (x * (w - 4), y * (h - 4), x * (w - 4) + 4, y * (h - 4) + 4))
    return im


def png(im: Image.Image, name="p.png"):
    b = io.BytesIO()
    im.save(b, "PNG")
    return (name, b.getvalue(), "image/png")


@pytest.fixture()
def api(monkeypatch):
    """TestClient whose generator jobs are captured instead of run."""
    from fastapi.testclient import TestClient
    import server

    jobs = []

    class FakeJob:
        def __init__(self, cmd, meta, frame_render=None):
            self.cmd, self.meta, self.frame_render = cmd, meta, frame_render
            self.status, self.emit = "running", lambda line: None

        def to_dict(self):
            return {"id": "x", "meta": self.meta}

    def start_job(kind, title, cmd, cwd, **kw):
        jobs.append(FakeJob(list(cmd), kw.get("meta") or {}, kw.get("frame_render")))
        return jobs[-1]

    monkeypatch.setattr(server, "start_job", start_job)
    with TestClient(server.app) as c:
        c.jobs, c.srv = jobs, server
        yield c


def build(api, kind, files=None, **data):
    data.setdefault("name", f"p-{uuid.uuid4().hex[:8]}")
    r = api.post(f"/api/generate/{kind}", data=data, files=files or [])
    assert r.status_code == 200, r.text
    return api.jobs[-1].cmd


def cube_file():
    """A model upload: the sample cube comes with the engine, so a plain checkout does not have it."""
    import trimesh

    return [("model_file", ("cube.stl", trimesh.creation.box().export(file_type="stl"), "model/stl"))]


def arg(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def params(api):
    out = Path(api.srv.OUTPUTS_DIR) / api.jobs[-1].meta["output_dir"]
    return json.loads((out / "project.json").read_text())["params"], out


# ── geometry ──


def test_turn_puts_the_viewed_top_left_at_the_disc_bottom_left(tmp_path):
    corner_png().save(tmp_path / "a.png")
    disc = Image.open(parallax.turn_to_disc(tmp_path / "a.png", tmp_path / "out" / "b.png"))
    assert disc.size == (20, 40)
    assert disc.getpixel((1, 38)) == (255, 255, 255) and disc.getpixel((1, 1)) == (0, 0, 0)
    # A clockwise turn of the disc shows it upright again.
    assert np.array_equal(np.asarray(disc.transpose(CW)), np.asarray(corner_png()))


def test_move_vector_turns_with_the_disc():
    # Viewed right is toward the rim, which is the engine's "up" at 12 o'clock; viewed up is the disc's left.
    assert parallax.move_to_disc(5, 0) == (0.0, 5.0)
    assert parallax.move_to_disc(0, 5) == (-5.0, 0.0)
    assert str(parallax.move_to_disc(0, 0)) == "(0.0, 0.0)"
    # Turning the engine's position clockwise, (x, y) -> (y, -x), gives the viewed position back.
    dx, dy = parallax.move_to_disc(3, 7)
    assert (dy, -dx) == (3, 7)


def test_exif_orientation_is_applied(tmp_path):
    ex = Image.Exif()
    ex[0x0112] = 6
    corner_png(corner=(0, 1)).save(tmp_path / "e.png", exif=ex)  # shown turned clockwise: corner goes top left
    assert parallax.viewed_aspect(tmp_path / "e.png") == 0.5
    disc = Image.open(parallax.turn_to_disc(tmp_path / "e.png", tmp_path / "o.png"))
    assert disc.transpose(CW).getpixel((1, 1)) == (255, 255, 255)


def test_16_bit_depth_map_keeps_its_levels(tmp_path):
    Image.fromarray(np.arange(8, dtype=np.uint16).reshape(2, 4) * 5000).save(tmp_path / "d.png")
    got = np.asarray(Image.open(parallax.turn_to_disc(tmp_path / "d.png", tmp_path / "o.png")))
    assert np.array_equal(got, np.rot90(np.arange(8).reshape(2, 4) * 5000))


def test_one_switch_reverses_every_order(monkeypatch):
    assert parallax.hologram_order([1, 2, 3]) == [3, 2, 1]
    assert parallax.tilt_order([1, 2, 3]) == [1, 2, 3]
    assert parallax.depth_swap(False) is False
    monkeypatch.setattr(parallax, "VIEW_1_TOP_EDGE_AWAY", False)
    assert parallax.hologram_order([1, 2, 3]) == [1, 2, 3]
    assert parallax.tilt_order([1, 2, 3]) == [3, 2, 1]
    assert parallax.depth_swap(False) is True


def test_fitted_box_matches_the_engine():
    assert parallax.fitted_box(30, False, 1) == pytest.approx((29.1, 29.1))  # "Picture: 29.1 x 29.1 mm" in a real key
    assert parallax.fitted_box(116, True, 1) == (80, 80)
    assert parallax.fitted_box(15, False, 0.25) == (7.5, 30)


# ── API ──


@pytest.mark.parametrize("kind,data", [
    ("hologram", {"parallax_axis": "diagonal", "sample_frames": "frames-cube", "mode": "frames"}),
    ("hologram", {"parallax_axis": "vertical", "mode": "test-patches"}),
    ("hologram", {"parallax_axis": "vertical", "mode": "frames", "sample_frames": "frames-cube", "preset": "bdr-25-htl"}),
    ("tilt", {"parallax_axis": "diagonal", "sample_image1": "tilt-geo-1.png"}),
    ("tilt", {"parallax_axis": "vertical", "sample_image1": "tilt-geo-1.png", "preset": "bdr-25-htl"}),
])
def test_rejected(api, kind, data):
    before = set(os.listdir(api.srv.OUTPUTS_DIR))
    r = api.post(f"/api/generate/{kind}", data=data)
    assert r.status_code == 400 and not api.jobs
    assert set(os.listdir(api.srv.OUTPUTS_DIR)) == before


def test_horizontal_command_is_unchanged(api):
    common = dict(mode="frames", width="42", move_x="3", move_y="-7", swap="true")
    cmd = build(api, "hologram", [("frame_files", png(corner_png(), f"f{i}.png")) for i in range(3)], **common)
    assert [Path(p).name for p in arg(cmd, "--frames").split(",")] == ["f0.png", "f1.png", "f2.png"]
    assert "turned" not in arg(cmd, "--frames")
    assert (arg(cmd, "--width"), arg(cmd, "--move-x"), arg(cmd, "--move-y")) == ("42.0", "3.0", "-7.0")
    assert "--swap" in cmd and "vertical_parallax" not in api.jobs[-1].meta
    assert params(api)[0]["parallax_axis"] == "horizontal"
    assert "--model" in build(api, "hologram", cube_file(), mode="model")


def test_vertical_frames(api):
    files = [("frame_files", png(corner_png(level=60 + 60 * i), f"f{i}.png")) for i in range(1, 4)]
    cmd = build(api, "hologram", files, mode="frames", parallax_axis="vertical", width="30", move_x="4", move_y="9")
    paths = arg(cmd, "--frames").split(",")
    assert all("," not in p and Path(p).is_file() for p in paths)
    # Engine order is last view first; each one is turned counter-clockwise.
    assert [Image.open(p).getpixel((1, 38))[0] for p in paths] == [240, 180, 120]
    # 30 mm wide as viewed is the picture's height on the disc: the engine's width is the other side.
    assert (arg(cmd, "--width"), arg(cmd, "--move-x"), arg(cmd, "--move-y")) == ("15.0", "-9.0", "4.0")
    assert api.jobs[-1].meta["vertical_parallax"] == {"kind": "hologram", "views": 3}
    p, out = params(api)
    assert (p["parallax_axis"], p["width"], p["move_x"], p["move_y"]) == ("vertical", 30.0, 4.0, 9.0)  # as the user gave it
    item = next(i for i in api.get("/api/outputs").json()["items"] if i["id"] == out.name)
    assert item["parallax_axis"] == "vertical"


@pytest.mark.parametrize("cross", ["false", "true"])
def test_vertical_sbs_becomes_a_turned_pair(api, cross):
    sbs = Image.new("RGB", (80, 20))
    sbs.paste(corner_png(level=100), (0, 0))
    sbs.paste(corner_png(level=200), (40, 0))
    cmd = build(api, "hologram", [("sbs_file", png(sbs))], mode="sbs", parallax_axis="vertical", squeezed="true",
                cross_eyed=cross, grating_pair="B9,92")
    assert "--sbs" not in cmd and "--squeezed" not in cmd and "--cross-eyed" not in cmd
    left, right = Image.open(arg(cmd, "--left")), Image.open(arg(cmd, "--right"))
    assert left.size == (20, 80)  # un-squeezed to 80 x 20, then turned
    views = [im.getpixel((1, 78))[0] for im in (right, left)]  # view 1 goes to the engine's right
    assert views == ([100, 200] if cross == "false" else [200, 100])
    assert arg(cmd, "--pair") == "B9,92"


def test_vertical_two_and_depth(api):
    two = [("left_file", png(corner_png(level=100))), ("right_file", png(corner_png(level=200)))]
    cmd = build(api, "hologram", two, mode="two", parallax_axis="vertical")
    assert [Image.open(arg(cmd, f)).getpixel((1, 38))[0] for f in ("--left", "--right")] == [200, 100]
    pair = [("image_file", png(corner_png())), ("depth_file", png(corner_png(level=90)))]
    cmd = build(api, "hologram", pair, mode="depth", parallax_axis="vertical", swap="true")
    assert Image.open(arg(cmd, "--image")).getpixel((1, 38))[0] == 255
    assert Image.open(arg(cmd, "--depthmap")).getpixel((1, 38))[0] == 90
    assert "--swap" in cmd and "--upright-bottom" not in cmd


def test_unreadable_picture_is_a_400_and_leaves_no_output(api):
    before = set(os.listdir(api.srv.OUTPUTS_DIR))
    bad = [("frame_files", (f"{i}.png", b"nope", "image/png")) for i in range(2)]
    r = api.post("/api/generate/hologram", data={"mode": "frames", "name": "p-bad", "parallax_axis": "vertical"}, files=bad)
    assert r.status_code == 400 and "vertical parallax" in r.json()["detail"]
    assert set(os.listdir(api.srv.OUTPUTS_DIR)) == before


def test_vertical_model_steps_pitch_with_the_python_renderer(api):
    cmd = build(api, "hologram", cube_file(), mode="model", parallax_axis="vertical", views="3", turn="20")
    assert "--model" not in cmd
    # The job renders and turns the views; the request only names the files.
    paths = [Path(p) for p in arg(cmd, "--frames").split(",")]
    assert len(paths) == 3 and not any(p.exists() for p in paths)
    assert (arg(cmd, "--width"), api.jobs[-1].meta["vertical_parallax"]) == ("26.0", {"kind": "hologram", "views": 3})
    import render_offload

    job = api.jobs[-1]
    assert asyncio.run(render_offload.run_frames(job, job.frame_render, {}, threading.Lock())) == 0
    assert all(Image.open(p).size == (720, 720) for p in paths)  # square, as the request assumed for the width
    views = [np.asarray(Image.open(p).convert("L").transpose(CW), dtype=float) for p in reversed(arg(cmd, "--frames").split(","))]
    # A cube seen straight on, from below (view 1) and from above (view 3): mirror images top to bottom in outline.
    masks = [v > 8 for v in views]
    assert not np.array_equal(masks[0], masks[1])
    assert (masks[0] != masks[2][::-1]).mean() < 0.02
    assert (masks[0] != masks[0][:, ::-1]).mean() < 0.02  # no left/right turn


def test_pitch_views_go_from_below_to_above(tmp_path):
    import trimesh
    from mesh_render import render_textured_views

    ball = trimesh.creation.icosphere(subdivisions=1, radius=0.1)
    near = ball.copy()
    near.apply_translation([0, 0, 1])
    far = trimesh.creation.box((0.01, 0.01, 0.01), transform=trimesh.transformations.translation_matrix([0, 0, -1]))
    mesh = trimesh.util.concatenate([near, far])

    def centre(axis):
        got = []
        for p in render_textured_views(mesh, 3, 20, 0, 0, 1, tmp_path / axis, size=200, axis=axis):
            ys, xs = np.nonzero(np.asarray(Image.open(p).convert("L")) > 8)
            got.append((xs.mean(), ys.mean()))
        return got

    pitch, yaw = centre("pitch"), centre("yaw")
    # Seen from above, near things sit lower in the picture (image y runs down).
    assert pitch[0][1] < pitch[1][1] - 5 and pitch[2][1] > pitch[1][1] + 5
    assert abs(pitch[0][0] - pitch[2][0]) < 1
    # View 1 is the left eye's side, as in the engine: what is near sits further right, so it pops out.
    assert abs(yaw[0][1] - yaw[2][1]) < 1 and yaw[0][0] > yaw[2][0] + 10


def test_depth_views_put_near_parts_right_for_the_left_eye(tmp_path):
    from bluray import synthesize_depth_views

    img, dep = np.zeros((64, 64), np.uint8), np.zeros((64, 64), np.uint8)
    img[:, 30:34] = 255
    dep[:, 28:36] = 255  # near
    Image.fromarray(img).save(tmp_path / "i.png")
    Image.fromarray(dep).save(tmp_path / "d.png")
    first, *_, last = synthesize_depth_views(tmp_path / "i.png", tmp_path / "d.png", strength=5, focus=0.0, target_size=64)
    column = lambda view: float((view.sum(axis=0) * np.arange(64)).sum() / view.sum())
    assert column(first) > column(last)


def test_render_framing_and_front_focus(tmp_path):
    """The bounding sphere fills the picture, as in the engine's renderer; focus_front keeps the front still."""
    trimesh = pytest.importorskip("trimesh")
    from mesh_render import render_textured_views

    near = trimesh.creation.box((0.1, 0.1, 0.02), transform=trimesh.transformations.translation_matrix([0, 0, 0.5]))
    far = trimesh.creation.box((0.1, 0.1, 0.02), transform=trimesh.transformations.translation_matrix([0, 0.4, -0.5]))
    mesh = trimesh.util.concatenate([near, far])

    def views(focus_front):
        out = []
        for p in render_textured_views(mesh, 2, 20, 0, 0, 1, tmp_path / str(focus_front), size=400,
                                       focus_front=focus_front):
            lit = np.asarray(Image.open(p).convert("L")) > 8
            rows = np.nonzero(lit.any(axis=1))[0]
            mid = (rows.min() + rows.max()) // 2
            out.append((np.nonzero(lit[mid:])[1].mean(), np.nonzero(lit[:mid])[1].mean(), np.ptp(rows) / 400))
        return out  # per view: x of the near box, x of the far box, height in picture widths

    plain, front = views(False), views(True)
    radius = np.sqrt((0.05**2) + 0.25**2 + 0.51**2)  # the far box's top outer corner, from the bounding-box centre
    assert abs(plain[0][2] - 0.5 / (2.04 * radius)) < 0.02
    assert abs(plain[0][0] - plain[1][0]) > 20 and abs(plain[0][1] - plain[1][1]) > 20
    assert abs(front[0][0] - front[1][0]) < 3  # the near box is on the disc surface
    assert abs(front[0][1] - front[1][1]) > 40


def test_splat_views_step_pitch(tmp_path, monkeypatch):
    import splat_render

    seen = []
    monkeypatch.setattr(splat_render, "rasterize_splat_view",
                        lambda cloud, yaw_deg, pitch_deg, **kw: seen.append((yaw_deg, pitch_deg)) or Image.new("RGB", (4, 4)))
    cloud = SimpleNamespace(positions=np.array([[0.5, 0, 0], [0, 0, 0.5]], dtype=np.float32))
    splat_render.render_splat_views(cloud, 3, 10, 5, 20, 1, tmp_path, axis="pitch")
    splat_render.render_splat_views(cloud, 3, 10, 5, 20, 1, tmp_path)
    # Horizontal views come left-most first, which is the model turned the other way.
    assert seen == [(5, 10), (5, 20), (5, 30), (15, 20), (5, 20), (-5, 20)]


def test_vertical_tilt_turns_the_placed_canvas(api):
    files = [("image1", png(corner_png(40, 40, 100))), ("image2", png(corner_png(40, 40, 200)))]
    cmd = build(api, "tilt", files, parallax_axis="vertical", width="30", move_x="41", move_y="-41", gratings="92,B9")
    for flag, level in (("--image1", 100), ("--image2", 200)):  # image 1 stays first
        disc = np.asarray(Image.open(arg(cmd, flag)).convert("L")).astype(int)
        ys, xs = np.nonzero(disc > 50)
        # Viewed at 3 o'clock with the mark at its top left: on the disc that is 12 o'clock, bottom left.
        assert disc.max() >= level - 5 and 450 <= xs.min() and xs.max() < 490 and 305 < ys.min() and ys.max() < 345
    assert api.jobs[-1].meta["vertical_parallax"] == {"kind": "tilt"}
    assert params(api)[0]["parallax_axis"] == "vertical" and params(api)[0]["move_x"] == 41.0


def test_default_tilt_placement_is_turned_too(api):
    cmd = build(api, "tilt", [("image1", png(corner_png(40, 40)))], parallax_axis="vertical")
    assert Image.open(arg(cmd, "--image1")).getpixel((1, 38))[0] == 255
    cmd = build(api, "tilt", [("image1", png(corner_png(40, 40)))])
    assert Image.open(arg(cmd, "--image1")).getpixel((1, 1))[0] == 255


def test_mixtape_check_uses_the_turned_placement(api, monkeypatch):
    seen = {}
    monkeypatch.setattr(api.srv, "_prepare_mixtape_splice_spec",
                        lambda *a, **k: {"bands": [{"zone": "outer", "r0_mm": 57.0, "r1_mm": 58.0}], "rim_mm": 58.0, "volume_label": "X"})
    monkeypatch.setattr(api.srv.parallax, "fit_hologram", lambda space, w, large, x, y, **k: seen.update(
        width=w, large=large, move_x=x, move_y=y, **k) or (w, x, y))
    files = [("frame_files", png(corner_png(), f"f{i}.png")) for i in range(2)]
    build(api, "hologram", files, mode="frames", parallax_axis="vertical", width="30", move_x="4", move_y="9", mixtape_enabled="true")
    # The check gets the placement as the user sees it, plus the axis and the pictures' shape (40 x 20).
    assert (seen["move_x"], seen["move_y"], seen["large"], seen["vertical"]) == (4.0, 9.0, False, True)
    assert seen["width"] == 30.0 and seen["aspect"] == pytest.approx(2.0)


def mixtape_band(api, monkeypatch, r0):
    """A staged Mixtape whose outer ring starts at r0 mm, without building any layout."""
    import mixtape

    real = mixtape.compute_mixtape_layout
    monkeypatch.setattr(api.srv, "compute_mixtape_layout", lambda *a, **kw: {
        **real(*a, **kw), "data_band_mm": [r0, 58.0], "bands": [{"zone": "outer", "r0_mm": r0, "r1_mm": 58.0}]})


@pytest.mark.parametrize("data,files", [
    ({"mode": "frames"}, [("frame_files", png(Image.new("RGB", (40, 30)), f"f{i}.png")) for i in range(2)]),
    ({"mode": "two"}, [(k, png(Image.new("RGB", (40, 30)))) for k in ("left_file", "right_file")]),
    ({"mode": "sbs"}, [("sbs_file", png(Image.new("RGB", (80, 30))))]),
    ({"mode": "depth"}, [(k, png(Image.new("RGB", (40, 30)))) for k in ("image_file", "depth_file")]),
])
def test_bd_r_photos_are_checked_with_their_own_shape(api, monkeypatch, data, files):
    mixtape_band(api, monkeypatch, 57.0)  # 26 x 19.5 mm centred at 41 mm reaches 52.4 mm
    r = api.post("/api/generate/hologram", data={"name": f"b-{uuid.uuid4().hex[:8]}", "preset": "bdr-25-htl",
                                                 "mixtape_enabled": "true", **data}, files=files)
    assert r.status_code == 200, r.text
    assert "picture_fit" not in api.jobs[-1].meta
    mixtape_band(api, monkeypatch, 48.0)
    r = api.post("/api/generate/hologram", data={"name": f"b-{uuid.uuid4().hex[:8]}", "preset": "bdr-25-htl",
                                                 "mixtape_enabled": "true", **data}, files=files)
    assert r.status_code == 200, r.text
    fit = api.jobs[-1].meta["picture_fit"]
    assert fit["asked"]["width"] == 26 and fit["used"] != fit["asked"]  # nearer to the hub, or smaller


def test_test_patches_are_checked_at_the_engines_own_size(api, monkeypatch):
    """No --width is passed for them, so the engine's 50 mm applies: the box is 29 mm and reaches 56.6 mm."""
    for r0, code in ((55.0, 400), (57.0, 200)):
        mixtape_band(api, monkeypatch, r0)
        r = api.post("/api/generate/hologram", data={"name": f"t-{uuid.uuid4().hex[:8]}", "mode": "test-patches", "mixtape_enabled": "true"})
        assert r.status_code == code, r.text
    assert "--width" not in api.jobs[-1].cmd


def test_only_vertical_pictures_are_measured_with_their_exif_rotation(tmp_path):
    im, exif = Image.new("RGB", (40, 20)), Image.Exif()
    exif[0x0112] = 6
    im.save(tmp_path / "a.jpg", exif=exif)
    cmd = ["holostudio3d", "hologram", "--image", str(tmp_path / "a.jpg")]
    assert parallax.cmd_aspect(cmd) == 2.0  # the engine ignores the tag
    assert parallax.cmd_aspect(cmd, vertical=True) == 0.5  # HoloBurn applies it when it turns the picture


def test_worker_can_offload_the_turned_command(api):
    import render_worker

    files = [("frame_files", png(corner_png(), f"f{i}.png")) for i in range(5)]
    cmd = build(api, "hologram", files, mode="frames", parallax_axis="vertical", move_y="9")
    argv, uploads, _ = render_worker._plan(cmd, 0)
    assert argv[argv.index("--move-x") + 1] == "-9.0"
    assert [n for _, n in uploads] == [f"{i:02d}_view{5 - i}.png" for i in range(5)]


def test_project_and_bundle_keep_the_axis(api, tmp_path):
    import projects

    build(api, "tilt", sample_image1="tilt-geo-1.png", parallax_axis="vertical")
    _, out = params(api)
    proj = api.get(f"/api/outputs/{out.name}/project").json()
    assert proj["params"]["parallax_axis"] == "vertical"
    saved = projects.save_project(tmp_path, tmp_path / "library", {k: proj[k] for k in ("name", "kind", "mode", "preset", "params")})
    back = projects.import_holoburn_bundle(tmp_path, tmp_path / "library", projects.build_holoburn_bundle(tmp_path, tmp_path / "library", saved))
    assert back["id"] != saved["id"] and back["params"]["parallax_axis"] == "vertical"


# ── finished output ──

HOLO_KEY = """HOLOGRAM DISC - KEY
View 1 (left-most)    view3.png
Picture: 29.1 x 29.1 mm at 12 o'clock, 3 views interleaved in 0.05 mm cells.

HOW TO LOOK
1. Picture at 12 o'clock (top), disc upright in front of you, about 40 cm away.

LAMP: on your LEFT, at eye height, about 40 cm from the disc and 14 cm to the {side} of the line
from the disc to your nose

TEST TILES (6 o'clock, printed upside down: turn the disc so they're at the top)
Tile  Left eye
"""


def test_finish_output(tmp_path):
    corner_png(40, 40).save(tmp_path / "d-map.png")
    strip = Image.new("L", (120, 40))
    for i, level in enumerate((240, 180, 120)):  # engine order: last view first
        strip.paste(corner_png(40, 40, level).convert("L").transpose(Image.Transpose.ROTATE_90), (i * 40, 0))
    strip.save(tmp_path / "d-views.png")
    (tmp_path / "d-key.txt").write_text(HOLO_KEY.format(side="left"))
    parallax.finish_output(tmp_path, kind="hologram", views=3)
    assert Image.open(tmp_path / "d-map.png").getpixel((38, 1)) == (255, 255, 255)  # clockwise
    views = Image.open(tmp_path / "d-views.png")
    assert views.size == (120, 40) and [views.getpixel((i * 40 + 1, 1)) for i in range(3)] == [120, 180, 240]
    key = (tmp_path / "d-key.txt").read_text()
    assert "14 cm above your line of sight" in key and "View 1 shows with the top edge tilted away" in key
    assert "Picture at 12 o'clock (top)" not in key and "LAMP:" not in key
    assert "TEST TILES" in key and "Picture: 29.1 x 29.1 mm" in key
    assert "14 cm below" in parallax._key_text(HOLO_KEY.format(side="right"), "hologram")


def test_led_render_tilts_vertically():
    import holo_preview

    im = Image.new("L", (256, 256), 160)

    def shot(**kw):
        return np.asarray(holo_preview.render_led(im, size=128, disc_frac=1.0, show_led=False, **kw)).astype(int)

    assert np.array_equal(shot(tilt_deg=0), shot(tilt_deg=0, tilt_axis="vertical"))
    up = shot(tilt_deg=15, tilt_axis="vertical")
    assert np.abs(up - shot(tilt_deg=15)).max() > 10
    assert np.abs(up - up[:, ::-1]).mean() < 2  # lamp above, tipped toward: the same left and right


@pytest.mark.parametrize("copies, axis, want", [
    ("2", "horizontal", "x"), ("4", "horizontal", "x"), ("2", "vertical", "y"),
    ("1", "horizontal", None), ("3", "horizontal", None),
])
def test_mirrored_copies_reach_the_engine(api, copies, axis, want):
    data = {"mode": "frames", "copies": copies, "parallax_axis": axis, "mirror_copies": "true"}
    cmd = build(api, "hologram", [("frame_files", png(corner_png(), f"{i}.png")) for i in range(2)], **data)
    assert (arg(cmd, "--mirror-copies") if "--mirror-copies" in cmd else None) == want
    assert params(api)[0]["mirror_copies"] is True


def test_full_disc_reaches_the_engine_with_one_copy_and_no_test_tiles(api):
    frames = [("frame_files", png(corner_png(), f"{i}.png")) for i in range(2)]
    cmd = build(api, "hologram", frames, mode="frames", copies="4", mirror_copies="true", upright_bottom="true",
                seam_feather="5", width="116", large="true", full_disc="true")
    assert "--full-disc" in cmd and "--no-test" in cmd and arg(cmd, "--copies") == "1"
    assert not {"--mirror-copies", "--upright-bottom", "--seam-feather"} & set(cmd)
    p, _ = params(api)
    assert p["full_disc"] is True and p["copies"] in (1, "1")


@pytest.mark.parametrize("axis", ("horizontal", "vertical"))
def test_fit_ring_sizes_the_picture_from_its_own_shape(api, axis):
    frames = [("frame_files", png(corner_png(), f"{i}.png")) for i in range(2)]  # 2:1
    cmd = build(api, "hologram", frames, mode="frames", copies="3", width="99", move_x="7", fit_ring="true", parallax_axis=axis)
    w, mx, my = parallax.ring_placement(2.0, vertical=axis == "vertical")
    p, _ = params(api)
    assert (p["width"], p["move_x"], p["move_y"], p["large"], p["fit_ring"]) == (w, mx, my, True, True)
    assert "--large" in cmd and arg(cmd, "--copies") == "3"
    ew, ex, ey = (w, mx, my) if axis == "horizontal" else (parallax.width_to_disc(w, 2.0), *parallax.move_to_disc(mx, my))
    assert [float(arg(cmd, k)) for k in ("--width", "--move-x", "--move-y")] == pytest.approx([ew, ex, ey], abs=0.001)


def test_fit_ring_on_2d_art_places_the_picture_above_the_hub(api):
    build(api, "art2d", [("image_file", png(corner_png(), "a.png"))], fit_ring="true", width="116", rotate="20", move_x="4")
    p, _ = params(api)
    w, _h, cy = parallax.ring_box(2.0)
    assert (p["width"], p["move_x"], p["move_y"], p["rotate"]) == pytest.approx((w, 0, cy, 0), abs=0.011)


def test_without_full_disc_the_command_is_unchanged(api):
    frames = [("frame_files", png(corner_png(), f"{i}.png")) for i in range(2)]
    data = dict(mode="frames", copies="2", width="116", large="true")
    old = build(api, "hologram", frames, **data, name="same-a")
    new = build(api, "hologram", frames, **data, name="same-b", full_disc="false")
    assert "--full-disc" not in old
    strip = lambda c: [x for x in c if "same-" not in x]  # noqa: E731 - the output paths differ
    assert strip(old) == strip(new)
    assert params(api)[0]["full_disc"] is False


def test_copies_are_not_mirrored_unless_asked(api):
    frames = [("frame_files", png(corner_png(), f"{i}.png")) for i in range(2)]
    assert "--mirror-copies" not in build(api, "hologram", frames, mode="frames", copies="2")
