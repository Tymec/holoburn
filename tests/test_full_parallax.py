"""The full-parallax planner, its phase atlas file and the gate disc recipe (docs/specs/full-parallax.md)."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "scripts")]

import full_parallax as fp  # noqa: E402
import full_parallax_gate as gate  # noqa: E402
import sim_gate_disc as check  # noqa: E402

# two cells per sector (viewer mm), among them far-off ones that a lattice taken from view (0, 0) loses
PICKS = {"A": [(-4.1, 34.1), (5.1, 47.1)], "B": [(-1.3, 48.1), (6.9, 33.1)],
         "C": [(-1.3, 48.1), (6.9, 33.1)], "D": [(-11.1, 40.1), (0.1, 44.1)]}


def pick(vx, vy):
    every = np.array([p for cells in PICKS.values() for p in cells])
    return (np.abs(np.stack([vx, vy], -1)[:, None, :] - every[None]).max(-1) < 0.01).any(1)


@pytest.fixture(scope="module", params=[4, 8])
def planned_disc(request):
    return gate.gate_atlas(fp.DVD, request.param, pick)


def test_atlas_round_trip(planned_disc, tmp_path):
    atlas, _ = planned_disc
    path = tmp_path / "gate.hbfp"
    fp.write_atlas(path, atlas)
    back = fp.read_atlas(path)
    cells = [int(b.lit.sum()) for b in atlas.blocks]
    size = 40 + 56 * len(atlas.patches) + sum(160 + b.lit.size + c * 32 * 32 * atlas.bits // 8
                                              for b, c in zip(atlas.blocks, cells))
    assert path.stat().st_size == size and min(cells) >= 1
    assert (back.medium, back.bits, back.n, back.patches) == (atlas.medium, atlas.bits, atlas.n, atlas.patches)
    for a, b in zip(atlas.blocks, back.blocks):
        assert (a.eyes, a.steps, a.nh, a.nv, a.x0, a.y0) == (b.eyes, b.steps, b.nh, b.nv, b.x0, b.y0)
        assert np.array_equal(a.lit, b.lit) and np.array_equal(a.codes, b.codes)
    x, y = np.random.default_rng(0).uniform(-58, 58, (2, 20000))
    theta = np.hypot(x, y) / 0.74e-3 * fp.TAU
    assert np.array_equal(atlas.byte_at(x, y, theta), back.byte_at(x, y, theta))

    path.write_bytes(path.read_bytes() + b"\0")
    with pytest.raises(ValueError, match="left over"):
        fp.read_atlas(path)
    path.write_bytes(path.read_bytes()[:-100])
    with pytest.raises(ValueError, match="cut short"):
        fp.read_atlas(path)


def test_dark_cells_and_empty_disc_are_the_dark_byte():
    atlas, _ = gate.gate_atlas(fp.DVD, 4, pick)
    x, y = np.array([0.0, 0.0, 40.0]), np.array([0.0, 41.0, 40.0])  # hub, an unpicked cell, between sectors
    assert list(atlas.byte_at(x, y, np.zeros(3))) == [0xA5] * 3


def test_planned_cells_keep_their_light_word_by_word(planned_disc):
    atlas, planned = planned_disc
    rows: dict = {}
    for sector in gate.gate_sectors(fp.DVD):
        res = check.check_sector(atlas, sector, planned[sector.name], rows)
        assert res["cells"] >= len(PICKS[sector.name])  # the pick also hits lit cells of other sectors
        assert res["kept_mean"] >= 0.9, (sector.name, res)
        assert res["kept_min"] >= 0.85, (sector.name, res)


def test_zones_inside_their_radii_and_apart():
    radii = check.radii()
    for name in ("A", "B", "C", "D"):
        assert 31.0 <= radii[name][0] and radii[name][1] <= 52.0, (name, radii[name])
    bands = [radii["inner"], [31.0, 52.0], radii["outer"], radii["control"]]
    assert all(a[1] <= b[0] for a, b in itertools.pairwise(bands))
    assert radii["inner"][0] >= fp.DVD.r_inner_mm + 1 and radii["control"][1] <= 58.0
    # sectors: no two blocks share disc area
    atlas, _ = gate.gate_atlas(fp.DVD, 4, lambda vx, vy: np.zeros(len(vx), bool))
    boxes = [(b.x0, b.y0, b.x0 + b.nx * b.cell_mm, b.y0 + b.ny * b.cell_mm) for b in atlas.blocks]
    for a, b in itertools.combinations(boxes, 2):
        assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b)
    # patches of one ring keep a 2 degree gap
    for ring in gate.RINGS:
        patches = gate.fan_patches(ring)
        assert all(q.clock_deg - q.half_deg - (p.clock_deg + p.half_deg) >= 1.99
                   for p, q in itertools.pairwise(patches))


@pytest.mark.parametrize("ring,f_r", [("outer", [0.274, 0.278, 0.290, 0.309, 0.405]),
                                      ("inner", [0.521, None, None, None, 0.392])])
def test_fan_patch_frequencies_match_the_spec_table(ring, f_r):
    patches = {round(p.clock_deg - gate.RINGS[ring][2]): p for p in gate.fan_patches(ring)}
    for angle, ft, fr in zip((0, 10, 20, 30, 60), (0.0, 0.046, 0.090, 0.132, 0.227), f_r):
        for side in (-1, 1):
            p = patches[side * angle]
            t = np.radians(p.clock_deg)
            r = (p.r_in + p.r_out) / 2
            gx, gy = fp.g_req(r * np.sin(t), r * np.cos(t), (0.0, 0.0, 300.0), p.ex, p.ey, 500.0, 0.53)
            assert abs(gx * np.cos(t) - gy * np.sin(t)) == pytest.approx(ft, abs=0.003)
            if fr is not None:
                assert abs(gx * np.sin(t) + gy * np.cos(t)) == pytest.approx(fr, abs=0.005)
