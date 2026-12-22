"""Checks the C# full parallax layout against Python (docs/specs/full-parallax.md, "Which byte a code word gets").

    python full_parallax_points.py OUT_DIR                      # only write the test files
    python full_parallax_points.py OUT_DIR --engine holostudio3d  # and run the engine on them

It writes small made-up HBFP1 atlases (ok-*.hbfp) with, for each, a points file holding the byte that
`Atlas.contrast` gives, and some broken atlases (bad-*.hbfp) that the engine must refuse. CI runs this inside the
built image; no test file goes into the image.

Points file: "HBFPP", u32 count, then per point f64 x, f64 y, f64 spiral angle and u8 byte, all little-endian.

Points where a rounding difference between the two programs could change the byte are left out, and the number is
printed: phases next to a light/dark switch, table positions next to the next entry, and patch edges (off the
axes). Cell and block edges are kept, both programs compute them the same way.
"""

from __future__ import annotations

import argparse
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import full_parallax as fp  # noqa: E402

POINT = np.dtype([("x", "<f8"), ("y", "<f8"), ("theta", "<f8"), ("byte", "u1")])
PHASE_MARGIN = 1e-6  # cycles, or table entries
EDGE_MARGIN = 1e-9  # mm and degrees

PATCHES = [
    fp.Patch(26.0, 30.0, 0.0, 25.0, -30.0, 10.0),
    fp.Patch(28.0, 32.0, 10.0, 40.0, 20.0, -5.0),  # overlaps the first, which wins
    fp.Patch(33.0, 36.0, 180.0, 30.0, 0.0, 25.0),  # across the +-180 degree wrap
    fp.Patch(40.0, 44.0, -90.0, 45.0, 15.0, 15.0, fp.RANDOM_PER_TURN),
]
# x0, y0, cell, nx, ny of each block
PLACES = [
    (-6.0, 38.0, 1.0, 12, 9),
    (-1.0, 40.0, 0.5, 14, 12),  # overlaps the first, which wins where its cell is lit
    (-2.0, 24.4, 0.4, 10, 8),  # across the inner edge of the first patch, which wins
    (45.0, -12.4, 0.2, 17, 23),
    (-33.3, -30.1, 1.7, 4, 5),
    (-0.7, -0.9, 0.3, 6, 7),  # over the disc centre
]
# name, medium, phase bits, table size
ATLASES = [("ok-dvd4", fp.DVD, 4, 32), ("ok-dvd8", fp.DVD, 8, 10), ("ok-bd4", fp.BD, 4, 6)]


def make_atlas(medium, bits, n, rng) -> fp.Atlas:
    atlas = fp.Atlas(medium, bits, n, patches=list(PATCHES))
    for k, (x0, y0, cell, nx, ny) in enumerate(PLACES):
        lit = rng.random((ny, nx)) < 0.7
        lit[0, 0] = lit[-1, -1] = True
        codes = rng.integers(0, 1 << bits, (int(lit.sum()), n, n), dtype=np.uint8)
        eyes, steps = fp.Setup(eye0=(-28.0 + 3.0 * k, 1.5 * k)).lattice()  # a different lattice per block
        atlas.blocks.append(fp.Block(x0, y0, cell, 9, 11, eyes, steps, lit, codes))
    return atlas


def _polar(r, deg):
    return np.stack([r * np.sin(np.radians(deg)), r * np.cos(np.radians(deg))], -1)


def make_points(atlas, rng):
    """(x, y, theta): anywhere on the disc, inside every block and patch, and on and next to their edges."""
    xy = [rng.uniform(-60.0, 60.0, (4000, 2)), np.zeros((1, 2))]
    for b in atlas.blocks:
        size = np.array([b.nx, b.ny]) * b.cell_mm
        xy.append(np.array([b.x0, b.y0]) + rng.random((1500, 2)) * size)
        xs = b.x0 + b.cell_mm * np.arange(b.nx + 1)
        ys = b.y0 + b.cell_mm * np.arange(b.ny + 1)
        corners = np.stack(np.meshgrid(xs, ys), -1).reshape(-1, 2)
        for nudge in (-1e-9, 0.0, 1e-9):
            xy.append(corners + nudge)
            xy.append(np.stack([xs + nudge, b.y0 + rng.random(len(xs)) * size[1]], -1))
            xy.append(np.stack([b.x0 + rng.random(len(ys)) * size[0], ys + nudge], -1))
    for p in atlas.patches:
        lo, hi = p.clock_deg - p.half_deg, p.clock_deg + p.half_deg
        xy.append(_polar(rng.uniform(p.r_in, p.r_out, 1500), rng.uniform(lo, hi, 1500)))
        for nudge in (-1e-7, 0.0, 1e-7):
            for r in (p.r_in, p.r_out):
                xy.append(_polar(np.full(60, r + nudge), rng.uniform(lo, hi, 60)))
                # on the axes the radius is exact in both programs
                xy.append(np.array([(0.0, r + nudge), (r + nudge, 0.0), (0.0, -r - nudge), (-r - nudge, 0.0)]))
            for deg in (lo, hi):
                xy.append(_polar(rng.uniform(p.r_in, p.r_out, 60), np.full(60, deg + nudge)))
    xy = np.concatenate(xy)

    turns = rng.integers(-3, 80000, len(xy)).astype(float)
    theta = (turns + rng.random(len(xy))) * fp.TAU
    theta[::11] = turns[::11] * fp.TAU  # exactly where one turn ends
    theta[5::11] = turns[5::11] * fp.TAU - 1e-9
    return xy[:, 0], xy[:, 1], theta


def near_switch(atlas, x, y, theta) -> np.ndarray:
    """Where a rounding difference between numpy and the engine could give another byte."""
    bad = np.zeros(x.shape, bool)

    def near_phase(phase):
        return np.abs(phase % 0.5 - 0.25) < PHASE_MARGIN

    r = np.hypot(x, y)
    off_axis = (x != 0) & (y != 0)
    for p in atlas.patches:
        off = (np.degrees(np.arctan2(x, y)) - p.clock_deg + 180.0) % 360.0 - 180.0
        in_radius = (r >= p.r_in - EDGE_MARGIN) & (r < p.r_out + EDGE_MARGIN)
        in_angle = np.abs(off) < p.half_deg + EDGE_MARGIN
        bad |= off_axis & in_angle & (np.minimum(np.abs(r - p.r_in), np.abs(r - p.r_out)) < EDGE_MARGIN)
        bad |= in_radius & (np.abs(np.abs(off) - p.half_deg) < EDGE_MARGIN)
        q = fp.hash01(np.floor(theta / fp.TAU).astype(np.int64) + 1) if p.flags & fp.RANDOM_PER_TURN else 0.0
        bad |= p.covers(x, y) & near_phase(q - fp.cycles(x, y, atlas.lamp_mm, p.ex, p.ey, atlas.eye_mm, atlas.lam_um))
    for b in atlas.blocks:
        i = np.floor((x - b.x0) / b.cell_mm).astype(np.int64)
        j = np.floor((y - b.y0) / b.cell_mm).astype(np.int64)
        sel = np.nonzero((i >= 0) & (i < b.nx) & (j >= 0) & (j < b.ny))[0]
        sel = sel[b.lit[j[sel], i[sel]]]
        rank = (np.cumsum(b.lit.ravel()) - 1)[j[sel] * b.nx + i[sel]]
        c00, p1, p2 = fp.lattice_phases(x[sel], y[sel], atlas.lamp_mm, b.eyes, b.steps, atlas.eye_mm, atlas.lam_um)
        places = [((-p) % 1.0) * atlas.n for p in (p1, p2)]
        for place in places:
            bad[sel] |= np.abs(place - np.rint(place)) < PHASE_MARGIN
        j1, j2 = (np.floor(place).astype(np.int64) % atlas.n for place in places)
        bad[sel] |= near_phase(b.codes[rank, j2, j1] / (1 << atlas.bits) - c00)
    return bad


def broken_atlases(good: bytes) -> dict[str, bytes]:
    """Files that read_atlas refuses, made from a good one. The engine must refuse them too."""
    def with_byte(at, value):
        return good[:at] + bytes([value]) + good[at + 1:]

    first_block = fp.HEADER.size + fp.PATCH.size * len(PATCHES)
    lit_count = first_block + fp.BLOCK.size - 8
    return {
        "bad-short": good[:-1],
        "bad-header": good[:20],
        "bad-long": good + b"\0",
        "bad-magic": with_byte(0, ord("X")),
        "bad-version": with_byte(5, 2),
        "bad-medium": with_byte(6, 2),  # BD's number with DVD's bytes
        "bad-bits": with_byte(7, 6),
        "bad-table": with_byte(10, 31),  # an odd table size
        "bad-lit": with_byte(lit_count, (good[lit_count] + 1) & 255),
    }


def write(out: Path) -> dict[str, int]:
    """Writes all test files; returns the number of points per good atlas."""
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(6)
    counts = {}
    for name, medium, bits, n in ATLASES:
        path = out / f"{name}.hbfp"
        fp.write_atlas(path, make_atlas(medium, bits, n, rng))
        atlas = fp.read_atlas(path)
        x, y, theta = make_points(atlas, rng)
        keep = ~near_switch(atlas, x, y, theta)
        points = np.empty(int(keep.sum()), POINT)
        points["x"], points["y"], points["theta"] = x[keep], y[keep], theta[keep]
        points["byte"] = atlas.byte_at(x[keep], y[keep], theta[keep])
        (out / f"{name}.points").write_bytes(b"HBFPP" + struct.pack("<I", len(points)) + points.tobytes())
        counts[name] = len(points)
        light = np.mean(points["byte"] == medium.light)
        print(f"{name}: {len(points)} points ({light:.0%} light), {int((~keep).sum())} left out near a switch")
    for name, data in broken_atlases((out / "ok-dvd4.hbfp").read_bytes()).items():
        (out / f"{name}.hbfp").write_bytes(data)
    return counts


def run_engine(engine: str, out: Path, counts: dict[str, int]) -> None:
    """Runs every check with the compiled engine; raises SystemExit on the first failure."""
    def run(*args):
        done = subprocess.run([engine, "full-parallax", *map(str, args)], capture_output=True, text=True)
        text = done.stdout + done.stderr
        print(text.rstrip())
        return done.returncode, text

    def fail(what):
        raise SystemExit(f"full parallax check failed: {what}")

    for name, count in counts.items():
        code, text = run("--atlas", out / f"{name}.hbfp", "--check", out / f"{name}.points")
        if code != 0 or f"{count} points checked, 0 mismatches." not in text:
            fail(f"{name} differs from Python")
    points = out / "ok-dvd4.points"
    for path in sorted(out.glob("bad-*.hbfp")):
        code, text = run("--atlas", path, "--check", points)
        if code == 0 or "Error:" not in text:
            fail(f"{path.name} was not refused")

    # The image path: key, map, sample verify and the first sectors. A BD atlas has no DVD image.
    image = out / "image.iso"
    code, _ = run("--atlas", out / "ok-dvd4.hbfp", "--out", image, "--sectors", 64, "--threads", 2)
    if code != 0 or not image.is_file() or image.stat().st_size != 64 * 2048:
        fail("the image was not written")
    code, text = run("--atlas", out / "ok-bd4.hbfp", "--out", out / "bd.iso", "--sectors", 16)
    if code == 0 or "Error:" not in text:
        fail("a BD atlas was written with a DVD preset")
    print("full parallax check passed")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="folder for the test files")
    parser.add_argument("--engine", help="the holostudio3d program to check")
    args = parser.parse_args(argv)
    counts = write(args.out)
    if args.engine:
        run_engine(args.engine, args.out, counts)


if __name__ == "__main__":
    main()
