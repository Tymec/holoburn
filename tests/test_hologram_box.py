"""The box the engine gives a 3D hologram picture, and the Mixtape overlap check built on it."""

from __future__ import annotations

import itertools
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mixtape  # noqa: E402
import parallax  # noqa: E402
import server  # noqa: E402

PRESETS = ROOT / "app" / "presets"


def box(width, large=False, aspect=1.0, move_x=0.0, move_y=0.0, **kw):
    return parallax.disc_box(width, large, aspect, move_x, move_y, **kw)


def test_square_medium_is_27_mm_and_the_old_50_burns_at_29():
    x0, x1, y0, y1 = box(26)
    assert (x1 - x0, y1 - y0) == (26, 26)
    assert y0 == pytest.approx(25.6)  # the bottom edge always sits at 25.6 mm
    assert math.hypot(x1, y1) == pytest.approx(53.212, abs=0.001)
    # 30 and 50 both shrink to the same box, with its outer corner at 56.6 mm.
    w50 = box(50)
    assert box(30) == pytest.approx(w50, abs=0.001)
    assert w50[1] - w50[0] == pytest.approx(29.1, abs=0.1)
    assert math.hypot(w50[1], w50[3]) == pytest.approx(56.6, abs=0.1)


def test_wide_picture_keeps_its_shape_and_shrinks_to_fit_the_rim():
    x0, x1, y0, y1 = box(50, aspect=16 / 9)
    assert (x1 - x0) / (y1 - y0) == pytest.approx(16 / 9)
    assert x1 - x0 == pytest.approx(47.0, abs=0.1)  # 50 wide would reach 59.2 mm: two 3% steps
    assert y0 == pytest.approx(25.6)
    assert math.hypot(x1, y1) <= 57.3


def test_wide_picture_that_fits_is_not_shrunk():
    x0, x1, y0, y1 = box(40, aspect=16 / 9)
    assert (x1 - x0, y1 - y0) == pytest.approx((40, 22.5))
    assert y1 == pytest.approx(25.6 + 22.5)


def test_large_box_is_centred_at_41_and_capped_at_80_high():
    x0, x1, y0, y1 = box(65, large=True)
    assert ((x0 + x1) / 2, (y0 + y1) / 2, y1 - y0) == pytest.approx((0, 41, 65))
    x0, x1, y0, y1 = box(116, large=True)
    assert (x1 - x0, y1 - y0) == (80, 80)
    x0, x1, y0, y1 = box(116, large=True, aspect=2.0)
    assert (x1 - x0, y1 - y0) == (116, 58)


def test_offsets_move_the_box_and_are_clamped_like_the_engine():
    x0, x1, y0, y1 = box(26, move_x=5, move_y=-3)
    assert (x0, y0) == pytest.approx((-8.0, 22.6))
    assert box(26, move_x=99, move_y=99) == pytest.approx(box(26, move_x=40, move_y=30))
    assert box(26, move_x=-99, move_y=-99) == pytest.approx(box(26, move_x=-40, move_y=-30))


def test_bd_r_picture_is_centred_at_41_and_can_be_tall():
    x0, x1, y0, y1 = box(26, bdr=True)
    assert (x1 - x0, (y0 + y1) / 2) == pytest.approx((26, 41))
    assert box(100, bdr=True)[1] == 32.5  # 65 mm wide at most without Large


def test_vertical_box_is_the_viewed_width_across_the_disc():
    near, far = parallax.hologram_reach(26, False, 0, 0, vertical=True, aspect=1.0)
    assert (near, far) == pytest.approx(parallax.hologram_reach(26, False, 0, 0, aspect=1.0))
    # A wide picture, viewed 28 wide and 15.75 high: on the disc it is 15.75 across and 28 along the radius.
    x0, x1, y0, y1 = box(parallax.width_to_disc(28, 16 / 9), False, 9 / 16)
    assert (x1 - x0, y1 - y0) == pytest.approx((15.75, 28), abs=0.01)


def test_unknown_aspect_is_never_better_than_any_known_one():
    for width, large, mx, my, vertical in itertools.product((15, 26, 50, 65, 116), (False, True), (0, 7), (-8, 0, 12), (False, True)):
        worst = parallax.hologram_reach(width, large, mx, my, vertical=vertical)
        for a in (0.1, 0.5, 0.75, 1, 1.333, 16 / 9, 3, 12):
            near, far = parallax.hologram_reach(width, large, mx, my, vertical=vertical, aspect=a)
            assert far <= worst[1] + 1e-9 and near >= worst[0] - 1e-9


def band_for(mb, zone="outer", preset="dvd-5-120mm", unit=1e6):
    files = [{"folder": "Music", "name": "a.mp3", "size_bytes": int(mb * unit)}]
    return mixtape.compute_mixtape_layout(files, preset=preset, zone=zone, include_guide=True, presets_dir=PRESETS)["data_band_mm"]


def conflict(width=26, band=None, **kw):
    kw = {"copies": 1, "large": False, "move_x": 0, "move_y": 0, "aspect": 1.0, **kw}
    return server._mixtape_footprint_conflict(width=width, band=band, zone=kw.pop("zone", "outer"), **kw)


def test_the_default_size_clears_a_full_cd_but_not_900_mb():
    assert server.HOLO_DEFAULT_WIDTH == 26
    assert conflict(band=band_for(600)) is None
    assert conflict(band=band_for(700)) is None
    assert conflict(band=band_for(700, unit=1048576)) is None  # 700 MiB: the ring starts at 54.1 mm
    assert conflict(band=band_for(737)) is None  # a CD's 737 MB, with the guide file included
    assert "overlaps the Mixtape outer data ring" in conflict(band=band_for(1000))
    assert conflict(band=band_for(900)) is None  # the ring starts at 53.2 mm, the corner is at 53.21 (within 0.1 mm)


def test_27_would_fail_a_full_cd_and_the_old_default_conflicted():
    assert conflict(27, band=band_for(700, unit=1048576)) is not None
    assert conflict(27, band=band_for(737)) is not None
    assert conflict(50, band=band_for(700)) is not None  # the real box is 29 mm: its corner is at 56.6 mm
    assert conflict(50, band=band_for(150)) is None  # a small ring starts past that corner


def test_a_wide_photo_at_50_mm_is_checked_with_its_own_shape():
    assert conflict(50, band=band_for(60), aspect=16 / 9) is None  # its box reaches about 57.2 mm
    assert conflict(50, band=band_for(300), aspect=16 / 9) is not None
    assert conflict(50, band=band_for(60), aspect=1.0) is None  # the square one reaches 56.6 mm


def test_unknown_picture_shape_counts_as_the_worst_case():
    band = band_for(600)
    assert conflict(26, band=band, aspect=1.0) is None
    assert conflict(26, band=band, aspect=None) is not None  # a 26 x 30 picture would reach 57 mm


def test_inner_zone_and_moves_and_large():
    inner = band_for(10, zone="inner")
    assert conflict(26, band=inner, zone="inner") is None  # the data ends before 25.6 mm, where the box starts
    assert conflict(26, band=inner, zone="inner", move_y=-3) is not None
    assert conflict(65, band=band_for(100), large=True) is not None  # large reaches the rim
    assert conflict(26, band=band_for(700), move_y=-2) is None
    assert conflict(26, band=band_for(700, unit=1048576), move_y=2) is not None


def test_full_disc_box_is_centred_on_the_disc_and_capped_at_116():
    x0, x1, y0, y1 = box(116, True, full=True)
    assert (x0, x1, y0, y1) == pytest.approx((-58, 58, -58, 58))
    x0, x1, y0, y1 = box(116, False, aspect=0.5, full=True)  # a tall picture keeps its shape under the 116 mm cap
    assert (x1 - x0, y1 - y0) == pytest.approx((58, 116))
    assert box(10, False, full=True)[1] == pytest.approx(7.5)  # 15 mm at least, like the engine
    # Moves are clamped to 40 mm each way on both axes, around the disc centre.
    x0, x1, y0, y1 = box(20, False, move_x=99, move_y=-99, full=True)
    assert ((x0 + x1) / 2, (y0 + y1) / 2) == pytest.approx((40, -40))
    # BD-R: centred too, its moves not clamped (bluray.py), its height capped at 116 like the DVD one.
    x0, x1, y0, y1 = box(116, False, aspect=0.5, bdr=True, full=True, move_y=-3)
    assert (x1 - x0, y1 - y0, (y0 + y1) / 2) == pytest.approx((58, 116, -3))


@pytest.mark.parametrize("vertical", (False, True))
@pytest.mark.parametrize("aspect", (9 / 16, 0.75, 1.0, 4 / 3, 16 / 9, 3.0))
def test_fit_to_ring_shows_the_whole_picture_between_hub_and_rim(aspect, vertical):
    if vertical and aspect == 3.0:
        pytest.skip("under 15 mm across on the disc: the DVD engine makes it 15 mm")
    for bdr in (False,) if vertical else (False, True):
        w, mx, my = parallax.ring_placement(aspect, vertical=vertical)
        near, far = parallax.hologram_reach(w, True, mx, my, vertical=vertical, bdr=bdr, aspect=aspect)
        assert near == pytest.approx(parallax.RING_INNER_MM, abs=0.03)
        assert far == pytest.approx(parallax.RING_OUTER_MM, abs=0.03)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_client_and_server_agree_on_fit_to_ring():
    cases = [{"ring": True, "aspect": a, "vertical": v} for a in (0.5, 0.75, 1.0, 16 / 9, 3.0) for v in (False, True)]
    for c, g in zip(cases, node_reach(cases)):
        want = parallax.ring_placement(c["aspect"], vertical=c["vertical"])
        assert (g["width"], g["move_x"], g["move_y"]) == pytest.approx(want, abs=0.011), c


def test_old_layouts_are_unchanged_without_full_disc():
    for args in ((26, False), (65, True), (116, True, 0.5), (50, False, 16 / 9, 5, -3)):
        assert box(*args) == box(*args, full=False)
        assert box(*args, bdr=True) == box(*args, bdr=True, full=False)


def test_full_disc_overlap_says_the_size_that_fits():
    outer = band_for(700)
    msg = conflict(116, band=outer, large=True, full=True)
    assert "overlaps the Mixtape outer data ring" in msg
    w = parallax.widest_clear(True, 0, 0, lambda n, f: f <= outer[0] + server.MIXTAPE_OVERLAP_TOLERANCE_MM, aspect=1.0, full=True)
    assert w is not None and 50 <= w < 116
    assert f"fits up to {w:.0f} mm wide" in msg and "switch the data ring to the inner zone" in msg
    assert conflict(w, band=outer, large=True, full=True) is None
    assert conflict(w + 1, band=outer, large=True, full=True) is not None
    # A centred picture always covers the inner ring: no size fits.
    msg = conflict(116, band=band_for(10, zone="inner"), zone="inner", large=True, full=True)
    assert "no size of it fits" in msg and "outer zone" in msg


def test_copies_and_no_band():
    assert "Copies to 1" in conflict(band=None, copies=2)
    assert conflict(band=None) is None


def node_reach(cases):
    out = subprocess.run(
        ["node", str(ROOT / "tests" / "hologram_reach_parity.js")],
        input=json.dumps(cases), capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_client_and_server_agree_on_a_grid():
    cases = []
    for width, large, mx, my, vertical, bdr, aspect, full in itertools.product(
        (15, 20, 26, 40, 50, 65, 100, 116), (False, True), (-45, 0, 6), (-35, 0, 8), (False, True), (False, True),
        (None, 0.5, 1.0, 16 / 9), (False, True),
    ):
        if vertical and bdr:
            continue
        v = {"width": width, "large": large, "move_x": mx, "move_y": my, "vertical": vertical, "bdr": bdr, "full_disc": full}
        cases.append({"v": v, "aspect": aspect})
    got = node_reach(cases)
    for c, g in zip(cases, got):
        v = c["v"]
        near, far = parallax.hologram_reach(
            v["width"], v["large"], v["move_x"], v["move_y"], vertical=v["vertical"], bdr=v["bdr"], aspect=c["aspect"], full=v["full_disc"],
        )
        assert (g["near"], g["far"]) == pytest.approx((near, far), abs=1e-6), c


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_client_and_server_agree_on_the_widest_full_disc_picture_that_fits():
    cases = []
    for zone, mb, mx, my, vertical, bdr, aspect in itertools.product(
        ("outer", "inner"), (60, 700), (0, 10), (-20, 0, 25), (False, True), (False, True), (None, 1.0, 16 / 9),
    ):
        if vertical and bdr:
            continue
        r0, r1 = band_for(mb, zone=zone)
        v = {"width": 116, "large": True, "move_x": mx, "move_y": my, "vertical": vertical, "bdr": bdr, "full_disc": True}
        cases.append({"v": v, "aspect": aspect, "fit": {"zone": zone, "r0": r0, "r1": r1}})
    got = node_reach(cases)
    tol = server.MIXTAPE_OVERLAP_TOLERANCE_MM
    for c, g in zip(cases, got):
        v, f = c["v"], c["fit"]
        clear = (lambda n, x: n >= f["r1"] - tol) if f["zone"] == "inner" else (lambda n, x: x <= f["r0"] + tol)
        want = parallax.widest_clear(True, v["move_x"], v["move_y"], clear, vertical=v["vertical"], bdr=v["bdr"], aspect=c["aspect"], full=True)
        assert g == (None if want is None else int(want)), c


def test_cd_ring_radii_match_between_cd_build_and_mixtape():
    import cd_build

    r0, r1, n = 24.5, 56.8, 359849
    for lba in (0, 26, int(0.8204 * n), n - 16, n):
        assert mixtape.lba_to_radius_mm(lba, r0, r1, n) == pytest.approx(cd_build.ring_radius_mm(lba, r0, r1, n), abs=1e-6)
    assert cd_build.ring_radius_mm(0.8204 * n, r0, r1, n) == pytest.approx(52.48, abs=0.01)
