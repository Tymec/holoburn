"""A picture made to fit beside the Mixtape's data rings (app/parallax.py, mirrored in app/static/parallax.js)."""

import itertools
import math
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import gen_limits  # noqa: E402
import parallax  # noqa: E402
from test_hologram_box import node_reach  # noqa: E402

OUTER = [{"zone": "outer", "r0_mm": 50.0, "r1_mm": 58.0}]
INNER = [{"zone": "inner", "r0_mm": 24.0, "r1_mm": 30.0}]
BOTH = INNER + OUTER
FULL = [{"zone": "outer", "r0_mm": 31.0, "r1_mm": 58.0}]
RINGS = {"outer": OUTER, "inner": INNER, "both": BOTH, "full": FULL, "none": []}


def space(bands, estimated=False):
    return parallax.free_space(bands, 58.0, estimated=estimated)


def limits(bdr=False, vertical=False, full=False):
    return gen_limits.hologram_moves(bdr=bdr, vertical=vertical, full=full)


def holo(bands, width, mx=0.0, my=0.0, *, large=False, vertical=False, bdr=False, aspect=1.0, full=False):
    return parallax.fit_hologram(space(bands), width, large, mx, my, limits=limits(bdr, vertical, full),
                                 vertical=vertical, bdr=bdr, aspect=aspect, full=full)


def test_free_space():
    assert (space(BOTH).lo, space(BOTH).hi, space(BOTH).outer) == (30.0, 50.0, True)
    assert (space(INNER).hi, space(INNER).outer) == (58.0, False)
    assert space([{"zone": "outer", "r0_mm": 58.0, "r1_mm": 58.0}]) == space([])
    guess = space(BOTH, estimated=True)  # a DVD video's real size may differ a little
    assert guess.lo > 30.0 and guess.hi < 50.0


def test_a_picture_that_is_clear_stays_as_it_is():
    assert holo(OUTER, 15, 0, -5) == (15, 0, -5)
    assert holo([], 116, large=True, full=True) == (116, 0, 0)
    assert parallax.fit_placed(space(OUTER), 60, 0, 0, 0, [1.0]) == (60, 0, 0)


@pytest.mark.parametrize("bands", (OUTER, INNER, BOTH))
@pytest.mark.parametrize("vertical", (False, True))
@pytest.mark.parametrize("aspect", (None, 0.75, 1.0, 16 / 9))
def test_a_picture_beside_the_hub_is_whole_clear_and_as_big_as_possible(bands, vertical, aspect):
    kw = {"large": True, "vertical": vertical, "aspect": aspect}
    got = holo(bands, 32, **kw)
    s, args = space(bands), {"vertical": vertical, "aspect": aspect}
    (xl, xh), (yl, yh) = limits(vertical=vertical)

    def fits_somewhere(width):  # a little stricter than the fit, so both agree at the edges
        for m in (i * 0.5 for i in range(-80, 81)):
            x, y = (m, 0.0) if vertical else (0.0, m)
            near, far = parallax.hologram_reach(width, True, x, y, **args)
            if xl <= x <= xh and yl <= y <= yh and near >= max(s.lo, parallax.RING_INNER_MM) + 0.1 and far <= s.hi - 0.1:
                return True
        return False

    if got is None:
        assert not fits_somewhere(15)
        return
    assert parallax.is_clear(parallax.hologram_reach(got[0], True, *got[1:], **args), s)
    assert 15 <= got[0] <= 32 and xl <= got[1] <= xh and yl <= got[2] <= yh
    assert got[0] == 32 or not fits_somewhere(got[0] + 1)


def test_a_full_disc_picture_gets_smaller_around_the_centre():
    w, x, y = holo(OUTER, 116, large=True, full=True)
    assert (w, x, y) == (100.0, 0, 0)  # it ended at 58 mm, now at 50 mm
    assert holo(INNER, 116, large=True, full=True) == (116, 0, 0)  # only its middle is lost
    assert holo(BOTH, 116, large=True, full=True)[0] == 100.0
    assert holo(FULL, 116, large=True, full=True) is None  # 6.5 mm is no picture


def test_tilt_and_art():
    s = space(OUTER)
    assert parallax.fit_placed(s, 116, 0, 0, 0, [1.0], max_width=240)[0] == pytest.approx(100.0)
    assert parallax.fit_placed(s, 40, 0, 0, 0, [1.0], cover=True)[0] == pytest.approx(40 * 50 / 58, abs=0.01)
    got = parallax.fit_placed(s, 40, 0, 41, 0, [1.0, 1.5])
    assert got[0] < 40 and got[1] == 0
    for a in (1.0, 1.5):
        assert parallax.is_clear(parallax.placed_reach(got[0], got[1], got[2], 0, a), s)


@pytest.mark.parametrize("n,aspect", [(6, 1.0), (16, 1.0), (36, 16 / 9), (8, 0.5)])
def test_zoetrope_frames_move_between_the_rings(n, aspect):
    whole = parallax.zoetrope_band(n, aspect)
    assert parallax.zoetrope_band(n, aspect, space([])) == whole
    got = parallax.zoetrope_band(n, aspect, space(OUTER))
    assert got[1] <= 50.0 and got[0] >= 25.0 and got[1] - got[0] < whole[1] - whole[0] + 1e-9


def test_zoetrope_frames_need_some_room():
    assert parallax.zoetrope_band(16, 1.0, parallax.Space(0.0, 27.0, 58.0)) is None


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_client_and_server_fit_the_same_picture():
    cases, want = [], []

    def frame_reach(band, aspect):  # the page counts the frames' outer corners too
        return band and (band[0], math.hypot(band[1], (band[1] - band[0]) * aspect / 2))

    def add(bands, estimated, case, result):
        cases.append({**case, "space": [[{"zone": b["zone"], "r0": b["r0_mm"], "r1": b["r1_mm"]} for b in bands], 58, estimated]})
        want.append(result)

    for bands, est in itertools.product(RINGS.values(), (False, True)):
        s = space(bands, est)
        for width, large, mx, my, vertical, bdr, aspect, full in itertools.product(
            (20, 50, 116), (False, True), (0, 6), (-20, 0), (False, True), (False, True), (0.75, 16 / 9), (False, True),
        ):
            if vertical and bdr:
                continue
            v = {"width": width, "large": large, "move_x": mx, "move_y": my, "vertical": vertical, "bdr": bdr, "full_disc": full}
            add(bands, est, {"fit": v, "aspect": aspect}, parallax.fit_hologram(
                s, width, large, mx, my, limits=limits(bdr, vertical, full), vertical=vertical, bdr=bdr, aspect=aspect, full=full))
        for width, cx, cy, rot, cover in itertools.product((30, 80, 116), (0, 12), (0, 41), (0, 30), (False, True)):
            p = {"width": width, "cx": cx, "cy": cy, "rotate": rot, "aspects": [1.0, 1.5], "cover": cover, "maxWidth": 240}
            add(bands, est, {"placed": p}, parallax.fit_placed(s, width, cx, cy, rot, [1.0, 1.5], cover=cover, max_width=240))
        for n, a in itertools.product((6, 16, 60), (0.6, 1.0, 1.8)):
            add(bands, est, {"frames": n, "aspect": a}, frame_reach(parallax.zoetrope_band(n, a, s), a))
    for c, g, w in zip(cases, node_reach(cases), want):
        assert (g is None) == (w is None), (c, g, w)
        if g is not None:
            assert list(g.values()) == pytest.approx(list(w), abs=0.011), (c, w)
