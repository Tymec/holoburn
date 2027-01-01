#!/usr/bin/env python3
"""Read the Blu-ray gate disc back as a drive would write it, on sampled places (docs/specs/full-parallax.md).

The image bytes of every cluster that crosses a 0.2 x 0.2 mm cell go through a small model of the drive:
scrambler, the LDC interleave, EDC, parity and BIS bytes no image can choose (random light here), run-in and sync. Then the
light toward each eye place is a direct Fourier sum, as in sim_gate_disc.py. No full image is built.

    python scripts/sim_gate_disc_bd.py --preset my-stock.json                  # bytes straight from the encoder
    python scripts/sim_gate_disc_bd.py --preset my-stock.json --iso gate.iso   # bytes from a finished image

It proves that the picture is in the image. It cannot prove that 9E and 22 look different on a real disc.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "app")]

import bluray as bd  # noqa: E402
import full_parallax_bd as fbd  # noqa: E402
import full_parallax_gate as gate  # noqa: E402
import sim_full_parallax as sim  # noqa: E402
import sim_gate_disc as dvd  # noqa: E402
from full_parallax import BD, TAU, cell_lattice, g_req  # noqa: E402

CELL_MM = 0.2
SLOTS = 155  # bytes of a recording frame: 152 LDC bytes and 3 BIS bytes
SLOT_BITS = np.array([30 + 1.5 * (8 * j + 4 + (0 if 8 * j + 4 < 25 else 1 + (8 * j + 4 - 25) // 45)) for j in range(SLOTS)])


def recorded(payload: np.ndarray, cluster: int, rng) -> tuple[np.ndarray, np.ndarray]:
    """(bytes, chosen) of one cluster on the disc, (496 frames, 155 slots), from its 32 x 2048 image bytes.

    Written from the standard's own steps, not from the encoder's table: 32 scrambled data frames fill 304 columns of
    216 bytes (the 4 EDC bytes of a frame are left empty: no image can choose them); each row is split into its even and odd columns (two frames) and turned left by 3 bytes per row.
    """
    psn = bd.FIRST_LAYER0_PSN + cluster * 32
    stream = b"".join(bd.apply_scrambler(s.tobytes() + bytes(4), psn + i) for i, s in enumerate(payload))
    block = np.frombuffer(stream, np.uint8).reshape(304, 216).T
    user = (np.arange(len(stream)) % 2052 < 2048).reshape(304, 216).T
    out = rng.integers(0, 256, (496, SLOTS), dtype=np.uint8)
    chosen = np.zeros((496, SLOTS), bool)
    ldc = np.array([j for j in range(SLOTS) if j not in (38, 77, 116)])
    for row in range(216):
        turned = np.roll(ldc, 3 * row)  # where the row's columns 0, 1, 2 ... go after the turn to the left
        for odd in (0, 1):
            out[2 * row + odd, turned] = block[row, odd::2]
            chosen[2 * row + odd, turned] = user[row, odd::2]
    return out, chosen


def crossing(geom, cx: float, cy: float, half_mm: float) -> tuple[np.ndarray, np.ndarray]:
    """Arc length (mm) where each turn passes closest to (cx, cy), and the turn numbers."""
    r0, psi = np.hypot(cx, cy), np.arctan2(cx, -cy) % TAU
    table = np.linspace(geom.arc_length_at_radius(r0 - half_mm), geom.arc_length_at_radius(r0 + half_mm), 2001)
    _, theta = fbd.locate(geom, table)
    turns = np.arange(np.ceil((theta[0] - psi) / TAU), np.floor((theta[-1] - psi) / TAU) + 1)
    return np.interp(turns * TAU + psi, theta, table), turns


def read_cell(geom, source, cx: float, cy: float, cell_mm: float = CELL_MM, seed: int = 1):
    """(words, contrast, share of bytes the image chose) in the square cell centred at (cx, cy)."""
    rng = np.random.default_rng(seed)
    arcs, turns = crossing(geom, cx, cy, 0.75 * cell_mm)
    reach = 0.75 * cell_mm
    bit_mm = geom.cluster_length_mm / 962_136
    slot_arc = (2760 + np.arange(496)[:, None] * 1932 + SLOT_BITS) * bit_mm
    first = np.floor((arcs - reach) / geom.cluster_length_mm).astype(np.int64)
    last = np.floor((arcs + reach) / geom.cluster_length_mm).astype(np.int64)
    clusters = np.unique(np.concatenate([first, last]))
    parts = []
    for i in range(0, len(clusters), 32):
        some = clusters[i:i + 32]
        for c, payload in zip(some, source(some)):
            data, chosen = recorded(payload, int(c), rng)
            arc = c * geom.cluster_length_mm + slot_arc
            for k in np.nonzero((first <= c) & (c <= last))[0]:  # the turns that pass the cell in this cluster
                near, turn = np.abs(arc - arcs[k]) < reach, turns[k]
                if near.any():
                    r, theta = fbd.locate(geom, arc[near])
                    parts.append((r * np.sin(theta), -r * np.cos(theta), theta, np.full(len(r), turn), data[near], chosen[near]))
    x, y, theta, turn, data, chosen = (np.concatenate(v) for v in zip(*parts))
    keep = (np.abs(x - cx) < cell_mm / 2) & (np.abs(y - cy) < cell_mm / 2)
    x, y, theta, turn, data, chosen = (v[keep] for v in (x, y, theta, turn, data, chosen))
    s = np.where(chosen, np.where(data == BD.light, 1.0, -1.0), rng.choice([-1.0, 1.0], len(x)))
    assert np.isin(data[chosen], (BD.light, BD.dark)).all(), "a byte the image chose is neither light nor dark"
    return sim.Words(x, y, theta, np.arange(len(x)), turn.astype(np.int64), cx, cy), s, float(chosen.mean())


def light_to(atlas, words, s, eyes, errors=None) -> np.ndarray:
    g = np.array([g_req(words.cx, words.cy, (0.0, 0.0, atlas.lamp_mm), ex, ey, atlas.eye_mm, atlas.lam_um) for ex, ey in eyes])
    return sim.word_spectrum(BD, words, s, g, errors)


# ───────────────────────── the checks ─────────────────────────

_ctx: dict = {}


def iso_source(path):
    def source(clusters):
        with open(path, "rb") as f:
            out = []
            for c in clusters:
                f.seek(int(c) * 65536)
                out.append(np.frombuffer(f.read(65536), np.uint8).reshape(32, 2048))
        return np.stack(out)
    return source


def _setup(atlas, planned, pgeom, iso):
    geom = bd.track_geometry(pgeom)
    _ctx.update(atlas=atlas, planned=planned, geom=geom,
                source=iso_source(iso) if iso else fbd.Encoder(atlas, geom).payload)


def fan_job(ring: str, angle: float) -> dict:
    x, y = dvd.ring_point(ring, angle)
    words, s, share = read_cell(_ctx["geom"], _ctx["source"], x, y)
    eta = light_to(_ctx["atlas"], words, s, [(0.0, 56.0), (0.0, 70.0), (0.0, 84.0)])
    wrong = light_to(_ctx["atlas"], words, s, [(0.0, 70.0)], sim.turn_errors(words, 0.6, 0, 0, 1))
    return {"what": f"{ring} {angle:+.0f}", "ring": ring, "angle": angle, "share": share, "eta": float(eta[1]),
            "beside": float(max(eta[0], eta[2])), "eta_error": float(wrong[0])}


def cell_job(name: str, i: int) -> dict:
    """One planned cell from all views of its sector, against the plan."""
    sector = next(s for s in gate.gate_sectors(BD) if s.name == name)
    plan, setup = _ctx["planned"][name], sector.setup
    vx, vy = float(plan.vx[i]), float(plan.vy[i])
    x, y = gate.turn(sector.clock_deg, vx, vy)
    words, s, share = read_cell(_ctx["geom"], _ctx["source"], float(x), float(y))
    views = [(a, b) for b in range(setup.nv) for a in range(setup.nh)]
    eta = light_to(_ctx["atlas"], words, s, [gate.turn(sector.clock_deg, *setup.eye(a, b)) for a, b in views])
    g00, u, w = cell_lattice(setup, np.array([vx]), np.array([vy]))
    r = np.hypot(vx, vy)
    rhat, that = np.array([vx, vy]) / r, np.array([-vy, vx]) / r
    gs = np.array([g00[0] + a * u[0] + b * w[0] for a, b in views])
    box = (np.sinc(gs @ that * BD.word_um) * np.sinc(gs @ rhat * BD.mark_um)) ** 2
    hold = np.array([(np.sinc(a / setup.torus) * np.sinc(b / setup.torus)) ** 2 for a, b in views])
    power = np.array([plan.view_power[i, b, a] for a, b in views])
    lit = plan.masks[i].ravel()
    row = {"what": f"{name} ({vx:.1f}, {vy:.1f})", "sector": name, "views": int(lit.sum()), "share": share,
           "eta": float(eta[lit].mean()), "kept": float(eta[lit].sum() / (power * box * hold)[lit].sum() / share ** 2)}
    if (~lit).any():
        row["unlit_over_lit"] = float(eta[~lit].mean() / eta[lit].mean())
    return row


def sample(k: int = 2):
    """A plan with k cells per sector (planning all 25,000 takes minutes) and the checks to run on it."""
    rng = np.random.default_rng(1)
    chosen = np.concatenate([(c := dvd.choose_cells(s, rng))[np.linspace(0, len(c) - 1, k + 1).astype(int)[1:]]
                             for s in gate.gate_sectors(BD)])
    atlas, planned = gate.gate_atlas(BD, 4, lambda vx, vy: (np.abs(np.stack([vx, vy], -1)[:, None] - chosen).max(-1) < 0.01).any(1))
    return atlas, planned


def run(pgeom, iso=None, workers=None):
    atlas, planned = sample()
    jobs = [(fan_job, ring, a) for ring in ("inner", "outer") for a in (-60, -30, 0, 30, 60)] + [(fan_job, "control", 0)]
    jobs += [(cell_job, name, i) for name, p in planned.items() for i in np.linspace(0, len(p.vx) - 1, 2).astype(int)]
    with ProcessPoolExecutor(workers or min(4, os.cpu_count() or 1), initializer=_setup, initargs=(atlas, planned, pgeom, iso)) as pool:
        for f in [pool.submit(*j) for j in jobs]:
            yield f.result()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--preset", required=True)
    ap.add_argument("--iso", help="read the clusters from this finished image")
    ap.add_argument("--workers", type=int)
    a = ap.parse_args(argv)
    t0 = time.time()
    for row in run(fbd.load_preset(a.preset), a.iso, a.workers):
        print(", ".join(f"{k} {v:.4g}" if isinstance(v, float) else f"{k} {v}" for k, v in row.items() if k not in ("ring", "angle", "sector")), flush=True)
    print(f"{time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
