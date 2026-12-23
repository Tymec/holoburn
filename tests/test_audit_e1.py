"""Audit 2026-12-23, package E1: what gets written on the disc."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import art_layout  # noqa: E402
import bluray  # noqa: E402
import sample_gen  # noqa: E402


def _picture(tmp_path, size=(100, 100), name="in.png", mode="L", color=255) -> Path:
    p = tmp_path / name
    Image.new(mode, size, color).save(p)
    return p


def _sideways_jpg(tmp_path) -> Path:
    exif = Image.Exif()
    exif[0x0112] = 6  # turn a quarter clockwise to view
    p = tmp_path / "phone.jpg"
    Image.new("L", (100, 100), 200).save(p, exif=exif)
    return p


# ── tilt placement (06-1, 06-3) ──

@pytest.fixture()
def server_mod():
    import server

    return server


def test_tilt_keeps_a_plain_square_picture_only_at_the_full_size(tmp_path, server_mod):
    src = _picture(tmp_path)
    assert server_mod._place_tilt_image(src, 116.0, 0.0, -41.0) == src
    for width in (114.0, 118.0, 200.0, 240.0):
        assert server_mod._place_tilt_image(src, width, 0.0, -41.0, dest_dir=tmp_path / str(width)) != src


def test_tilt_zoom_at_the_default_position_is_baked_in(tmp_path, server_mod):
    im = Image.new("L", (100, 100), 0)
    im.paste(255, (0, 0, 10, 100))  # a bar on the left edge, outside the disc when zoomed to 240 mm
    im.save(tmp_path / "bar.png")
    out = server_mod._place_tilt_image(tmp_path / "bar.png", 240.0, 0.0, -41.0)
    with Image.open(out) as placed:
        assert placed.getbbox() is None


def test_tilt_full_size_draws_a_wide_picture_unstretched(tmp_path, server_mod):
    out = server_mod._place_tilt_image(_picture(tmp_path, (160, 90)), 116.0, 0.0, -41.0)
    with Image.open(out) as placed:
        left, top, right, bottom = placed.getbbox()
    assert (right - left, bottom - top) == pytest.approx((1160, 652), abs=2)


def test_tilt_full_size_applies_the_exif_rotation_and_drops_transparency(tmp_path, server_mod):
    for src in (_sideways_jpg(tmp_path), _picture(tmp_path, mode="RGBA", color=(255, 255, 255, 0), name="clear.png")):
        assert server_mod._place_tilt_image(src, 116.0, 0.0, -41.0) != src


# ── 2D art pass-through (07-8) ──

def test_only_opaque_art_is_passed_to_the_encoder_as_it_is(tmp_path):
    default = (116.0, 0.0, 0.0, 0.0, "none")
    assert art_layout.is_untouched(_picture(tmp_path, mode="RGBA", color=(9, 9, 9, 255)), *default)
    assert not art_layout.is_untouched(_picture(tmp_path, mode="RGBA", color=(255, 255, 255, 0)), *default)
    Image.new("P", (10, 10), 0).save(tmp_path / "p.png", transparency=0)
    assert not art_layout.is_untouched(tmp_path / "p.png", *default)


# ── BD-R side-by-side (06-2) ──

def test_squeezed_side_by_side_views_are_stretched_back(tmp_path):
    sbs = Image.new("L", (80, 30), 0)
    sbs.paste(255, (0, 0, 20, 30))  # left view: left half lit
    sbs.save(tmp_path / "sbs.png")
    left, right = bluray.split_sbs_views(tmp_path / "sbs.png", squeezed=True)
    assert left.shape == right.shape == (30, 80)
    assert left[15, 10] == 1.0 and left[15, 70] == 0.0 and right.max() == 0.0
    left, right = bluray.split_sbs_views(tmp_path / "sbs.png", cross_eyed=True)
    assert left.shape == (30, 40) and left.max() == 0.0 and right.max() == 1.0


@pytest.mark.parametrize("squeezed", [False, True])
def test_bd_r_build_gets_the_stretched_views(tmp_path, monkeypatch, server_mod, squeezed):
    from fastapi.testclient import TestClient

    tasks, built = [], []

    class FakeJob:
        def to_dict(self):
            return {"id": "x"}

    def start_job(*a, **kw):
        tasks.append(kw["py_task"])
        return FakeJob()

    monkeypatch.setattr(server_mod, "start_job", start_job)
    monkeypatch.setattr(server_mod, "build_bdr_hologram_iso", lambda out, arrs, **kw: built.append(arrs))
    data = _picture(tmp_path, (80, 30)).read_bytes()
    name = f"sq-{uuid.uuid4().hex[:8]}"
    with TestClient(server_mod.app) as c:
        r = c.post(
            "/api/generate/hologram",
            data={"name": name, "preset": "bdr-25-htl", "mode": "sbs", "squeezed": str(squeezed).lower()},
            files=[("sbs_file", ("s.png", data, "image/png"))],
        )
        assert r.status_code == 200, r.text
    tasks[0](lambda line: None, lambda: False)
    assert [a.shape for a in built[0]] == [(30, 80 if squeezed else 40)] * 2
    meta = json.loads(next(server_mod.OUTPUTS_DIR.glob(f"*_{name}/meta.json")).read_text())
    used = json.loads(next(server_mod.OUTPUTS_DIR.glob(f"*_{name}/project.json")).read_text())["params"]
    plain = server_mod.parallax.hologram_reach(
        used["width"], used["large"], used["move_x"], used["move_y"], bdr=True, aspect=80 / 30 if squeezed else 40 / 30
    )
    assert meta["picture"]["reach_mm"] == pytest.approx(list(plain), abs=0.1)


# ── stereo samples (24-3) ──

def test_stereo_samples_give_the_left_eye_the_larger_yaw():
    d = ROOT / "app" / "samples"

    def is_yaw(name, yaw):
        with Image.open(d / name) as im:
            return np.array_equal(np.asarray(im), np.asarray(sample_gen._render_wire_cube(sample_gen.SAMPLE_PX, yaw)))

    assert is_yaw("lr-cube-left.png", 28) and is_yaw("lr-cube-right.png", 16)
    assert [is_yaw(f"frames-cube-{i}.png", y) for i, y in enumerate((38, 30, 22, 14, 6), 1)] == [True] * 5
    for i, ang in enumerate((16, 8, 0, -8, -16), 1):
        with Image.open(d / f"frames-saturn-{i}.png") as im:
            assert np.array_equal(np.asarray(im), np.asarray(sample_gen._render_saturn_view(sample_gen.SAMPLE_PX, ang * 1.4)))


def test_new_sample_folder_gets_the_same_order(tmp_path):
    sample_gen._make_multiview_and_stereo_samples(tmp_path)
    for name in ["lr-cube-left", "lr-cube-right"] + [f"frames-{n}-{i}" for n in ("cube", "saturn") for i in range(1, 6)]:
        with Image.open(tmp_path / f"{name}.png") as new, Image.open(ROOT / "app" / "samples" / f"{name}.png") as shipped:
            assert np.array_equal(np.asarray(new), np.asarray(shipped)), name


def test_seeded_library_copies_of_the_swapped_samples_are_replaced(monkeypatch, tmp_path, server_mod):
    monkeypatch.setattr(server_mod, "LIBRARY_DIR", tmp_path)
    old = tmp_path / "sample_lr_cube"
    (old / "files").mkdir(parents=True)
    (old / "files" / "left.png").write_bytes(b"old")
    (old / "thumb.png").write_bytes(b"old")
    (old / "meta.json").write_text(json.dumps({"seed_version": 2, "builtin": True}))
    monkeypatch.setattr(server_mod, "_BUILTIN_SEEDED", False)
    monkeypatch.setattr(server_mod, "_seed_builtin_splat_sample", lambda: None)
    monkeypatch.setattr(server_mod, "BUILTIN_SAMPLES_DIR", ROOT / "app" / "samples")
    real = server_mod._seed_single_builtin
    monkeypatch.setattr(server_mod, "_seed_single_builtin", lambda item_id, *a, **kw: None if "model" in item_id else real(item_id, *a, **kw))
    server_mod._seed_builtin_library_samples()
    assert (old / "files" / "left.png").read_bytes() == (ROOT / "app" / "samples" / "lr-cube-left.png").read_bytes()
    assert json.loads((old / "meta.json").read_text())["seed_version"] == 3


# ── zoetrope, CD shades, fit to ring, BD-R options ──


@pytest.fixture()
def jobs(monkeypatch, server_mod):
    """A client whose builds are captured instead of run: (client, [(cmd, start_job keywords)])."""
    from fastapi.testclient import TestClient

    started = []

    class FakeJob:
        def to_dict(self):
            return {"id": "x"}

    def start_job(kind, title, cmd, out_dir, **kw):
        started.append((list(cmd), kw))
        return FakeJob()

    monkeypatch.setattr(server_mod, "start_job", start_job)
    with TestClient(server_mod.app) as c:
        yield c, started


def _frames(tmp_path, n=8):
    p = tmp_path / "frame.png"
    Image.new("L", (40, 40), 100).save(p)
    return [("frame_files", (f"f{i}.png", p.read_bytes(), "image/png")) for i in range(n)]


@pytest.mark.parametrize("threshold, flag", [("", None), (None, "0.5"), ("0.3", "0.3")])
def test_zoetrope_blank_threshold_dithers(tmp_path, jobs, server_mod, monkeypatch, threshold, flag):
    client, started = jobs
    used = []
    compose = server_mod._compose_zoetrope_disc
    monkeypatch.setattr(
        server_mod, "_compose_zoetrope_disc", lambda *a, **kw: used.append(kw["threshold"]) or compose(*a, **kw)
    )
    data = {"name": f"z-{uuid.uuid4().hex[:8]}", "preset": "dvd-5-120mm"}
    if threshold is not None:
        data["threshold"] = threshold
    r = client.post("/api/generate/zoetrope", data=data, files=_frames(tmp_path))
    assert r.status_code == 200, r.text
    cmd = started[0][0]
    assert (cmd[cmd.index("--threshold") + 1] if "--threshold" in cmd else None) == flag
    r = client.post("/api/preview/zoetrope", data={"threshold": threshold} if threshold is not None else {},
                    files=_frames(tmp_path))
    assert r.status_code == 200, r.text
    want = None if flag is None else float(flag)
    assert used == [want, want]


@pytest.mark.parametrize("engine", ["art2d", "tilt"])
def test_dvd_zoetrope_for_the_2d_solver_is_drawn_on_the_recorded_diameter(tmp_path, jobs, server_mod, monkeypatch, engine):
    client, _ = jobs
    used = []
    compose = server_mod._compose_zoetrope_disc
    monkeypatch.setattr(
        server_mod, "_compose_zoetrope_disc", lambda *a, **kw: used.append(kw["canvas_mm"]) or compose(*a, **kw)
    )
    data = {"name": f"z-{uuid.uuid4().hex[:8]}", "preset": "dvd-5-120mm", "engine": engine}
    r = client.post("/api/generate/zoetrope", data=data, files=_frames(tmp_path))
    assert r.status_code == 200, r.text
    solver = 2 * server_mod.dvd_geometry("dvd-5-120mm", server_mod.PRESETS_DIR)["outerRadiusMm"]
    assert solver < 119
    assert used == [pytest.approx(solver if engine == "art2d" else 120.0)]


def test_cd_grey_shades_keep_the_greys(tmp_path, jobs, server_mod, monkeypatch):
    client, _ = jobs
    seen = []
    compose = server_mod.art_layout.compose
    monkeypatch.setattr(server_mod.art_layout, "compose",
                        lambda *a, **kw: seen.append(kw["shades"]) or compose(*a, **kw))
    data = _picture(tmp_path, color=100).read_bytes()
    r = client.post("/api/generate/art2d", data={"name": f"s-{uuid.uuid4().hex[:8]}", "preset": "cd-80", "shades": "true"},
                    files=[("image_file", ("g.png", data, "image/png"))])
    assert r.status_code == 200, r.text
    assert seen == [False]


def _hologram(client, tmp_path, size, **data):
    pic = _picture(tmp_path, size).read_bytes()
    form = {"name": f"h-{uuid.uuid4().hex[:8]}", "mode": "two", "fit_ring": "true", "preset": "dvd-5-120mm", **data}
    return client.post("/api/generate/hologram", data=form,
                       files=[("left_file", ("l.png", pic, "image/png")), ("right_file", ("r.png", pic, "image/png"))])


def test_fit_to_ring_refuses_a_picture_that_cannot_fit(tmp_path, jobs):
    client, started = jobs
    r = _hologram(client, tmp_path, (20, 100))
    assert r.status_code == 400 and "too tall and narrow" in r.json()["detail"], r.text
    assert not started
    assert _hologram(client, tmp_path, (60, 100)).status_code == 200


def test_bd_r_job_log_names_the_dvd_only_options(tmp_path, jobs, server_mod, monkeypatch):
    client, started = jobs
    monkeypatch.setattr(server_mod, "build_bdr_hologram_iso", lambda *a, **kw: None)
    r = _hologram(client, tmp_path, (40, 40), preset="bdr-25-htl", patterns="classic", grating_pair="AUTO",
                  no_test="false")
    assert r.status_code == 200, r.text
    lines = []
    started[0][1]["py_task"](lines.append, lambda: False)
    assert lines == ["[bdr] Not used on BD-R (DVD only): test tiles"]
