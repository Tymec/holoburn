"""Fit several disc-probe `geo` rings of one CD as one spiral (no FastAPI imports).

Some drives (the Pioneer BDR-UD03) read a CD in speed zones. Inside a zone the spindle turns at one speed and a `geo`
ladder works; across a zone edge the reference period is lost, so one run measures only one ring (41.7-47.9 mm on the
owner's disc). Upstream's answer (disc-probe docs/KNOWLEDGE.md §6c): give each zone its own reference and ladder, then
fit all rungs together with one u and v and a free phase constant per run. Within a ring the turn-to-turn angle pins
the radius there very well; rings far apart pin u and v, which one ring alone cannot (136 deg across the disc).

Model (disc-probe geo.py): Theta(n) = 2n / (S + u), S = sqrt(u^2 + v n / pi), n the channel bit where a read completes,
u = r0 / b and v = pitch / b. Each run's unwrapped phases are Theta(n) + C_run.

The result is written as a geo result folder (summary.json "fit" + targets.csv), so `disexport --geo <folder>` turns it
into a CD preset like any single run.
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

MIN_SIGMA_DEG = 0.2  # disc-probe's floor on a rung's phase uncertainty
TURN_ABORT_DEG = 90.0  # a residual this big means a whole-turn count of a ring is wrong
CHI2_ABORT = 25.0  # disc-probe's own stop
SPAN_MM = {"cd": (25.0, 58.0), "dvd": (24.0, 58.0)}  # the angle span disc-probe reports a fit over


class StitchError(ValueError):
    pass


def theta(n, u, v):
    s = np.sqrt(u * u + v * np.asarray(n, dtype=float) / math.pi)
    return 2 * np.asarray(n, dtype=float) / (s + u)


def _dtheta(n, u, v):
    """d Theta / du, d Theta / dv."""
    n = np.asarray(n, dtype=float)
    s = np.sqrt(u * u + v * n / math.pi)
    d = (s + u) ** 2
    return -2 * n * (u / s + 1) / d, -2 * n * (n / (2 * math.pi * s)) / d


def ring_file(folder: Path) -> Path:
    """summary.json of a finished run; partial.json of one that was stopped (its rungs and fit so far are still good)."""
    folder = Path(folder)
    return folder / "summary.json" if (folder / "summary.json").is_file() else folder / "partial.json"


def ring_media(summary: dict[str, Any]) -> str:
    """"cd" or "dvd": a CD fit says media cd; a DVD fit has no media key (its args do)."""
    fit = summary.get("fit") or {}
    return str(fit.get("media") or (summary.get("args") or {}).get("media") or "dvd")


def load_ring(folder: Path, media: str = "cd") -> dict[str, Any]:
    """One geo run: its fit and its measured rungs. StitchError when it is not a usable run of this media."""
    folder = Path(folder)
    try:
        summary = json.loads(ring_file(folder).read_text(encoding="utf-8"))
        fit = summary["fit"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise StitchError(f"{folder.name}: no geo summary ({exc})") from exc
    if ring_media(summary) != media:
        raise StitchError(f"{folder.name} measured a {ring_media(summary).upper()}, not a {media.upper()}")
    if fit.get("track") == "audio":
        raise StitchError(f"{folder.name} measured an audio track; only data-disc rings are fitted together")
    rows = []
    try:
        with open(folder / "targets.csv", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if int(float(r.get("used") or 0)) <= 0:
                    continue
                rows.append((int(r["lba"]), float(r["n_bits"]), float(r["unwrapped_deg"]), float(r["sigma_deg"])))
    except (OSError, KeyError, ValueError) as exc:
        raise StitchError(f"{folder.name}: no usable targets.csv ({exc})") from exc
    if len(rows) < 4:
        raise StitchError(f"{folder.name} has only {len(rows)} measured rungs")
    if float(fit.get("chi2_per_dof") or 0) > CHI2_ABORT:
        raise StitchError(f"{folder.name} stopped with chi2/dof {fit['chi2_per_dof']:.1f} (a whole-turn error)")
    return {"name": folder.name, "fit": fit, "summary": summary, "rows": rows}


def fit_rings(rings: list[dict[str, Any]], iters: int = 30) -> dict[str, Any]:
    """Joint least squares: shared u, v; one constant per ring. Returns the fit with its covariance and residuals."""
    if not rings:
        raise StitchError("no geo rings to fit")
    bits = {round(float(r["fit"]["bit_nm_assumed"]), 6) for r in rings}
    if len(bits) != 1:
        raise StitchError("the rings assumed different bit lengths; measure them with the same disc-probe")
    k = len(rings)
    n = np.concatenate([[row[1] for row in r["rows"]] for r in rings])
    y = np.radians(np.concatenate([[row[2] for row in r["rows"]] for r in rings]))
    sig = np.radians(np.maximum(np.concatenate([[row[3] for row in r["rows"]] for r in rings]), MIN_SIGMA_DEG))
    idx = np.concatenate([[i] * len(r["rows"]) for i, r in enumerate(rings)])
    w = 1 / sig
    # Start from the ring whose own fit is the most certain about u (its rungs span the most turns).
    best = min(rings, key=lambda r: float(r["fit"].get("u_sigma") or math.inf))
    u, v = float(best["fit"]["u"]), float(best["fit"]["v"])
    c = np.array([float(np.average(y[idx == i] - theta(n[idx == i], u, v), weights=w[idx == i] ** 2)) for i in range(k)])
    J = None
    for _ in range(iters):
        model = theta(n, u, v) + c[idx]
        du, dv = _dtheta(n, u, v)
        onehot = np.zeros((len(n), k))
        onehot[np.arange(len(n)), idx] = 1.0
        J = np.column_stack([du, dv, onehot]) * w[:, None]
        r = (y - model) * w
        sc = np.sqrt((J ** 2).sum(axis=0))
        step, *_ = np.linalg.lstsq(J / sc, r, rcond=None)
        step /= sc
        u, v = u + step[0], v + step[1]
        c = c + step[2:]
        if np.all(np.abs(step * sc) < 1e-10):
            break
    model = theta(n, u, v) + c[idx]
    res_deg = np.degrees(y - model)
    chi2 = float(np.sum(((y - model) * w) ** 2))
    dof = max(1, len(n) - 2 - k)
    sc = np.sqrt((J ** 2).sum(axis=0))
    cov = np.linalg.inv((J / sc).T @ (J / sc)) / np.outer(sc, sc) * max(1.0, chi2 / dof)
    return {"u": float(u), "v": float(v), "c": c, "cov": cov, "chi2_dof": chi2 / dof, "res_deg": res_deg, "idx": idx, "n": n}


def _angle_sigma(u: float, v: float, cov_uv: np.ndarray, b_mm: float, r_lo: float, r_hi: float) -> float:
    lo = max(0.0, math.pi * ((r_lo / b_mm) ** 2 - u * u) / v)
    hi = math.pi * ((r_hi / b_mm) ** 2 - u * u) / v
    du0, dv0 = _dtheta(lo, u, v)
    du1, dv1 = _dtheta(hi, u, v)
    g = np.array([du1 - du0, dv1 - dv0], dtype=float)
    return math.degrees(math.sqrt(max(float(g @ cov_uv @ g), 0.0)))


def stitch(folders: list[Path], out_dir: Path, media: str = "cd") -> dict[str, Any]:
    """Fit the geo runs in `folders` together and write a geo result folder at out_dir. Returns its summary["fit"].
    StitchError when the rings do not fit together (a whole-turn error, or rings of different discs)."""
    rings = [load_ring(Path(f), media) for f in folders]
    res = fit_rings(rings)
    u, v, cov = res["u"], res["v"], res["cov"]
    worst = float(np.max(np.abs(res["res_deg"])))
    if res["chi2_dof"] > CHI2_ABORT or worst > TURN_ABORT_DEG:
        raise StitchError(
            f"the rings do not fit one spiral (chi2/dof {res['chi2_dof']:.1f}, worst residual {worst:.0f} deg): "
            "a whole-turn count is wrong in one run, or the runs are of different discs. Leave the doubtful run out."
        )
    base = rings[0]["fit"]
    b_mm = float(base["bit_nm_assumed"]) * 1e-6
    r_of = lambda nn: b_mm * math.sqrt(u * u + v * nn / math.pi)  # noqa: E731
    per_ring = []
    for i, ring in enumerate(rings):
        nn = res["n"][res["idx"] == i]
        rr = res["res_deg"][res["idx"] == i]
        per_ring.append({
            "run": ring["name"], "rungs": int(len(nn)), "span_mm": [round(r_of(nn.min()), 3), round(r_of(nn.max()), 3)],
            "residual_rms_deg": float(np.sqrt(np.mean(rr ** 2))), "reference_lba": ring["fit"].get("reference_lba"),
        })
    lo_mm = min(p["span_mm"][0] for p in per_ring)
    hi_mm = max(p["span_mm"][1] for p in per_ring)
    cov_uv = cov[:2, :2]
    fit = {
        "u": u, "v": v, "bit_nm_assumed": float(base["bit_nm_assumed"]), "media": media,
        "sector_bits": base.get("sector_bits"), "read_tail_frames": base.get("read_tail_frames"),
        "read_completion_model_measured": False,
        "r0_mm_at_bit": u * b_mm, "pitch_um_at_bit": v * b_mm * 1e3,
        "measured_span_mm": [lo_mm, hi_mm],
        "angle_span_mm": list(SPAN_MM[media]),
        "angle_sigma_deg": _angle_sigma(u, v, cov_uv, b_mm, *SPAN_MM[media]),
        "angle_sigma_measured_span_deg": _angle_sigma(u, v, cov_uv, b_mm, lo_mm, hi_mm),
        "u_sigma": math.sqrt(cov[0, 0]), "v_sigma": math.sqrt(cov[1, 1]), "covariance_uv": cov_uv.tolist(),
        "chi2_per_dof": res["chi2_dof"], "residual_rms_deg": float(np.sqrt(np.mean(res["res_deg"] ** 2))),
        "worst_residual_deg": worst,
        "completion_status": "stitched", "rings": per_ring,
        "note": "several geo rings fitted with one u, v and a phase constant per run (HoloBurn cd_stitch)",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"fit": fit, "stitched_from": [r["name"] for r in rings],
               "disc_identity": rings[0]["summary"].get("disc_identity"), "args": {"media": media, "stitched": True}}
    for key in ("setup", "identity"):  # disexport takes the disc's capacity (setup.last_lba) from here when --sectors is left out
        if rings[0]["summary"].get(key) is not None:
            summary[key] = rings[0]["summary"][key]
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    with open(out_dir / "targets.csv", "w", encoding="utf-8", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["run", "lba", "n_bits", "unwrapped_deg", "sigma_deg", "used", "residual_deg"])
        j = 0
        for ring in rings:
            for lba, nb, unw, sg in ring["rows"]:
                wr.writerow([ring["name"], lba, int(nb), unw, sg, 1, round(float(res["res_deg"][j]), 4)])
                j += 1
    return fit
