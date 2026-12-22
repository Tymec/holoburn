#!/usr/bin/env python3
"""The whole gate disc, word by word, on sampled places (docs/specs/full-parallax.md, "Test disc 1").

Every byte comes from `Atlas.contrast`, the reference for the C# layout, after the atlas went through its file
format. Words no layout controls are random, as on a real DVD. Light is the direct Fourier sum over one
0.2 x 0.2 mm cell at the design wavelength, toward one head position at a time. Under a minute; no drive.

    python scripts/sim_gate_disc.py [--out report.json]
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "app")]

import full_parallax_gate as gate  # noqa: E402
import sim_full_parallax as sim  # noqa: E402
from full_parallax import cell_lattice, g_req, read_atlas, write_atlas  # noqa: E402

M = sim.DVD
CELL_UM = 200.0
SIGMA_T = 0.6  # um of random turn error used where an error is wanted


def cell_words(x: float, y: float) -> sim.Words:
    """The word slots inside the square 0.2 mm cell centred at disc point (x, y)."""
    w = sim.sample_words(M, x, y, 1.45 * CELL_UM, 1.45 * CELL_UM)
    keep = (np.abs(w.x - x) < CELL_UM / 2000) & (np.abs(w.y - y) < CELL_UM / 2000)
    return sim.Words(w.x[keep], w.y[keep], w.theta[keep], w.k[keep], w.turn[keep], x, y)


def burned(atlas, words: sim.Words) -> np.ndarray:
    return sim.apply_ecc(M, words, atlas.contrast(words.x, words.y, words.theta))


def light_to(atlas, words, s, eyes, errors=None) -> np.ndarray:
    """eta toward disc-coordinate eye positions [(x, y), ...] at the design wavelength."""
    g = np.array([g_req(words.cx, words.cy, (0.0, 0.0, atlas.lamp_mm), ex, ey, atlas.eye_mm, atlas.lam_um)
                  for ex, ey in eyes])
    return sim.word_spectrum(M, words, s, g, errors)


# ───────────────────────── picture sectors ─────────────────────────


def choose_cells(sector: gate.Sector, rng) -> np.ndarray:
    """Viewer positions of the sampled cells: a few per square or patch, and a spread of view counts."""
    x0, x1, y0, y1 = sector.box
    cell = sector.setup.cell_mm
    X, Y = np.meshgrid(np.arange(x0 + cell / 2, x1, cell), np.arange(y0 + cell / 2, y1, cell))
    vx, vy = X.ravel(), Y.ravel()
    k = sector.masks(sector.setup, vx, vy).reshape(len(vx), -1).sum(1)
    picks = []
    if sector.name == "A":
        for cx, cy in gate.LADDER_CENTRES:
            inside = np.nonzero((np.abs(vx - cx) < 3.5) & (np.abs(vy - cy) < 3.5))[0]
            picks += list(rng.choice(inside, 3, replace=False))
    elif sector.name == "D":
        for x_0, x_1 in gate.EYE_PATCHES.values():
            inside = np.nonzero((vx > x_0 + 0.5) & (vx < x_1 - 0.5) & (k > 0))[0]
            picks += list(rng.choice(inside, 3, replace=False))
    else:
        lit = np.nonzero(k > 0)[0]
        order = lit[np.argsort(k[lit], kind="stable")]
        picks = list(order[np.linspace(0, len(order) - 1, 12).astype(int)])
    return np.stack([vx[picks], vy[picks]], -1)


def plan_sampled():
    rng = np.random.default_rng(1)
    chosen = {s.name: choose_cells(s, rng) for s in gate.gate_sectors(M)}
    every = {tuple(np.round(p, 3)) for points in chosen.values() for p in points}

    def pick(vx, vy):
        return np.array([tuple(p) in every for p in np.round(np.stack([vx, vy], -1), 3)])

    atlas, planned = gate.gate_atlas(M, 4, pick)
    with tempfile.TemporaryDirectory() as d:  # through the file, as the C# layout will see it
        write_atlas(Path(d) / "gate.hbfp", atlas)
        atlas = read_atlas(Path(d) / "gate.hbfp")
    return atlas, planned


def check_sector(atlas, sector, plan, rows: dict) -> dict:
    """Each sampled cell seen from every view position of its own sector, against the plan."""
    setup = sector.setup
    views = [setup.eye(a, b) for b in range(setup.nv) for a in range(setup.nh)]
    q2 = sim.controlled_share(M) ** 2
    out, share = [], []
    for i in range(len(plan.vx)):
        vx, vy = float(plan.vx[i]), float(plan.vy[i])
        x, y = gate.turn(sector.clock_deg, vx, vy)
        words = cell_words(float(x), float(y))
        share.append(sim.controlled(M, words.k)[0].mean())
        s = burned(atlas, words)
        eyes = [gate.turn(sector.clock_deg, *e) for e in views]
        eta = light_to(atlas, words, s, eyes)
        # the plan's own prediction: table power x controlled share^2 x word box x sample and hold
        g00, u, w = cell_lattice(setup, np.array([vx]), np.array([vy]))
        r = np.hypot(vx, vy)
        rhat, that = np.array([vx, vy]) / r, np.array([-vy, vx]) / r
        pred = []
        for b in range(setup.nv):
            for a in range(setup.nh):
                gs = g00[0] + a * u[0] + b * w[0]
                box = (np.sinc(gs @ that * M.word_um) * np.sinc(gs @ rhat * M.mark_um)) ** 2
                hold = (np.sinc(a / setup.torus) * np.sinc(b / setup.torus)) ** 2
                pred.append(plan.view_power[i, b, a] * q2 * box * hold)
        pred, lit = np.array(pred), plan.masks[i].ravel()
        ft = max(abs((g00[0] + a * u[0] + b * w[0]) @ that) for b, a in zip(*np.nonzero(plan.masks[i])))
        row = {"x": vx, "y": vy, "k": int(lit.sum()), "ft_max": float(ft),
               "kept": float(eta[lit].sum() / pred[lit].sum()),
               "lit_eta": float(eta[lit].mean())}
        if (~lit).any():
            row["unlit_over_lit"] = float(eta[~lit].mean() / eta[lit].mean())
            # share of the lit views that are brighter than every unlit view
            row["lit_above_all_unlit"] = float((eta[lit] > eta[~lit].max()).mean())
        if (plan.masks[i].shape[1] > 1) and setup.nh == 2:  # sector D: eta at the left and the right eye
            row["left_eta"], row["right_eta"] = float(eta[0]), float(eta[1])
        out.append(row)
    rows[sector.name] = out

    def mean(key, sel=out):
        vals = [c[key] for c in sel if key in c]
        return float(np.mean(vals)) if vals else None

    res = {"cells": len(out), "kept_mean": mean("kept"), "kept_min": min(c["kept"] for c in out),
           "unlit_over_lit": mean("unlit_over_lit"), "lit_above_all_unlit": mean("lit_above_all_unlit"),
           "controlled_share": float(np.mean(share)), "ft_max": max(c["ft_max"] for c in out)}
    if sector.name == "A":
        res["eta_per_view_by_k"] = {k: mean("lit_eta", [c for c in out if c["k"] == k]) for k in gate.LADDER_VIEWS}
    if sector.name == "D":
        for name, (x0, x1) in gate.EYE_PATCHES.items():
            cells = [c for c in out if x0 < c["x"] < x1]
            res[f"{name}_patch_eta_left_right"] = [mean("left_eta", cells), mean("right_eta", cells)]
    return res


def check_disturbance(atlas, sectors, planned, rows) -> dict:
    """Disc turned for sector S, head at S's view positions: light of the other sectors' cells and of the rings'
    zone plates, against S's own lit cells."""
    out = {}
    for s in sectors:
        own = float(np.mean([c["lit_eta"] for c in rows[s.name]]))
        setup = s.setup
        cols = sorted({0, setup.nh // 2, setup.nh - 1})
        rws = sorted({0, setup.nv // 2, setup.nv - 1})
        eyes = [gate.turn(s.clock_deg, *setup.eye(a, b)) for b in rws for a in cols]
        worst = {}
        for t in sectors:
            if t.name == s.name:
                continue
            etas = []
            for i in range(0, len(planned[t.name].vx), 3):
                x, y = gate.turn(t.clock_deg, float(planned[t.name].vx[i]), float(planned[t.name].vy[i]))
                words = cell_words(float(x), float(y))
                etas.append(light_to(atlas, words, burned(atlas, words), eyes))
            etas = np.array(etas)
            worst[t.name] = {"mean_over_own": float(etas.mean() / own), "max_over_own": float(etas.max() / own)}
        out[s.name] = worst
    return out


# ───────────────────────── fan and control rings ─────────────────────────


def ring_point(ring: str, angle: float, dr: float = 0.0) -> tuple[float, float]:
    r_in, r_out, middle, _ = gate.RINGS[ring]
    r = (r_in + r_out) / 2 + dr
    a = np.radians(middle + angle)
    return float(r * np.sin(a)), float(r * np.cos(a))


def check_fan(atlas) -> dict:
    """Each ring at 0, +-30 and +-60 degrees: light at (0, 70) and at the other photo positions."""
    heads = [(0.0, y) for y in (56.0, 63.0, 70.0, 77.0, 84.0)]
    out, share = {}, []
    for ring in gate.RINGS:
        dr = (-0.25, 0.25) if ring == "control" else (-0.5, 0.5)
        res = {}
        for angle in (-60, -30, 0, 30, 60):
            eta, err = [], []
            for d in dr:  # two cells per patch: the control ring is speckle
                words = cell_words(*ring_point(ring, angle, d))
                share.append(sim.controlled(M, words.k)[0].mean())
                s = burned(atlas, words)
                eta.append(light_to(atlas, words, s, heads))
                if ring != "control":
                    err.append(np.mean([light_to(atlas, words, s, heads[2:3], sim.turn_errors(words, SIGMA_T, 0, 0, seed))
                                        for seed in range(4)]))
            eta = np.mean(eta, 0)
            res[angle] = {"eta_by_head_y": [float(v) for v in eta], "eta_at_70": float(eta[2])}
            if err:
                res[angle]["eta_at_70_with_error"] = float(np.mean(err))
        out[ring] = res
    for ring in ("inner", "outer"):
        ref = out[ring][0]
        for angle, row in out[ring].items():
            row["rel_bottom"] = row["eta_at_70"] / ref["eta_at_70"]
            row["rel_bottom_with_error"] = row["eta_at_70_with_error"] / ref["eta_at_70_with_error"]
            row["other_heads_over_70"] = max(v for i, v in enumerate(row["eta_by_head_y"]) if i != 2) / row["eta_at_70"]
    # the control ring against the outer fan at the same angle
    out["control_over_outer"] = {a: max(out["control"][a]["eta_by_head_y"]) / out["outer"][a]["eta_at_70"]
                                 for a in out["outer"]}
    out["controlled_share"] = float(np.mean(share))
    return out


def radii(planned) -> dict:
    """Inner and outer radius actually used by every zone (cell corners counted), for the whole disc."""
    out = {k: [v[0], v[1]] for k, v in gate.RINGS.items()}
    for s in gate.gate_sectors(M):
        x0, x1, y0, y1 = s.box
        cell = s.setup.cell_mm
        X, Y = np.meshgrid(np.arange(x0 + cell / 2, x1, cell), np.arange(y0 + cell / 2, y1, cell))
        lit = s.masks(s.setup, X.ravel(), Y.ravel()).any((1, 2))
        x, y = np.abs(X.ravel()[lit]), np.abs(Y.ravel()[lit])
        near = np.hypot(np.maximum(x - cell / 2, 0), y - cell / 2).min()
        out[s.name] = [float(near), float(np.hypot(x + cell / 2, y + cell / 2).max())]
    return out


def run(verbose: bool = True) -> dict:
    t0 = time.time()
    atlas, planned = plan_sampled()
    sectors = gate.gate_sectors(M)
    rows: dict = {}
    res = {"radii_mm": radii(planned), "sectors": {s.name: check_sector(atlas, s, planned[s.name], rows) for s in sectors}}
    res["disturbance"] = check_disturbance(atlas, sectors, planned, rows)
    res["fan"] = check_fan(atlas)
    res["cells"] = rows
    res["seconds"] = round(time.time() - t0, 1)
    if verbose:
        def show(name, value):
            print(name, json.dumps(value, default=float, separators=(",", ":")))

        def rnd(v):
            if isinstance(v, dict):
                return {k: rnd(x) for k, x in v.items()}
            if isinstance(v, list):
                return [rnd(x) for x in v]
            return float(f"{v:.3g}") if isinstance(v, float) else v

        show("radii", rnd(res["radii_mm"]))
        for name, value in res["sectors"].items():
            show(f"sector {name}", rnd(value))
        show("disturbance", rnd(res["disturbance"]))
        for ring in gate.RINGS:
            show(f"ring {ring}", rnd({a: {k: v for k, v in row.items() if k != "eta_by_head_y"}
                                      for a, row in res["fan"][ring].items()}))
        show("control/outer", rnd(res["fan"]["control_over_outer"]))
        show("ring controlled share", rnd(res["fan"]["controlled_share"]))
        print(f"{res['seconds']} s")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, help="also write the full report as JSON")
    a = ap.parse_args(argv)
    res = run()
    if a.out:
        a.out.write_text(json.dumps(res, indent=1, default=float))


if __name__ == "__main__":
    main()
