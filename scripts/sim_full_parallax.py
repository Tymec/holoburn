#!/usr/bin/env python3
"""Offline simulator for full-parallax holograms on a burned DVD-R or BD-R (HoloBurn M5.6).

Design + simulation only: nothing here touches a drive, the engine or a server. See
docs/specs/full-parallax.md for the encoder this models and for what the numbers mean.

Two models, and the first checks the second:

* exact (word level). Walks the real spiral of a disc preset word slot by word slot (DVD: one byte = one
  16-bit EFMPlus code word, 2.13 um; BD: one 17PP byte, 0.89 um), asks a layout for the byte of every slot,
  fills the slots no layout can set (DVD: sync, ID/IED/CPR_MAI, EDC, PI and PO parity, about 15 %) with
  random contrast, moves every turn by a burner error (random per turn, plus an optional steady slip), and
  takes the far field of the cell as the direct Fourier sum over the slots. A word is a box one word long
  and one mark wide whose mean reflectance is light (0x92) or dark (0xA5): contrast +1 / -1.
* fast (view lattice), for the full-parallax encoder. A cell writes sign(cos(2 pi phi0 + arg Z(phi1, phi2)))
  where phi0, phi1, phi2 are zone-plate phases (see `cycles`). The first diffraction band of that pattern is
  (2/pi) exp(i arg Z) exactly, so the light sent toward view (a, b) is |FFT2(exp(i arg Z))[b, a]|^2. A small
  phase-retrieval loop (IFTA) per cell picks arg Z so that lit views get equal light, unlit views inside the
  viewing zone get none, and the rest goes outside the zone.

Far field / ray model: a cell with spatial frequency G (cycles/um, disc plane) sends lamp light of wavelength
lam into the eye when G = (d_out_t - d_in_t) / lam: grating equation in reflection, tangential parts of the
unit vectors lamp -> cell and cell -> eye. Lamp size, pupil and cell size blur that with a Gaussian in G.
Brightness is in "eta" units: 1 = the first order of an ideal 50 % binary grating that fills the cell.

Coordinates: disc mm, x right, y down toward the viewer (6 o'clock = +y), z up from the data side toward lamp
and eye. The lamp sits on the disc axis at (0, 0, lamp_mm).

Usage:
    python scripts/sim_full_parallax.py validate        # Track Alignment Test check (+ jitter fit)
    python scripts/sim_full_parallax.py direction       # predictions for the Direction Test v2 video
    python scripts/sim_full_parallax.py lamp            # which lamp heights fit DVD-R / BD-R
    python scripts/sim_full_parallax.py turns           # how much turn-to-turn error a picture stands
    python scripts/sim_full_parallax.py sheet --medium dvd --out DIR   # contact sheets + spot check
    python scripts/sim_full_parallax.py all --out DIR
Needs numpy; the sheets need Pillow.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

TAU = 2 * np.pi
ETA_UNIT = (2 / np.pi) ** 2  # |A|^2 of the first order of an ideal 50 % binary grating


# ───────────────────────── media ─────────────────────────


@dataclass(frozen=True)
class Medium:
    name: str
    pitch_um: float  # track pitch
    word_um: float  # length of one controllable byte on the track
    r_inner_mm: float
    mark_um: float  # mark width across the track (box across)
    ecc: str  # "dvd": real DVD row/sector structure; "iid": a fixed share of random uncontrolled slots
    iid_uncontrolled: float = 0.0
    frame_slots: tuple[int, int] = (2, 93)  # (sync slots, slots per sync frame)

    @property
    def nyquist_t(self) -> float:
        return 0.5 / self.word_um

    @property
    def nyquist_r(self) -> float:
        return 0.5 / self.pitch_um


def _dvd_word_um(sectors=2297888, r_in=23.991460627731737, r_out=57.964893657925366, pitch_um=0.74) -> float:
    """Code word length of the measured preset verbatim-dvd-r-azo-43533 (area / pitch / channel bits)."""
    bit_mm = math.pi * (r_out ** 2 - r_in ** 2) / (pitch_um * 1e-3 * sectors * 38688)
    return 16 * bit_mm * 1e3


DVD = Medium("DVD-R", 0.74, _dvd_word_um(), 23.991460627731737, 0.35, "dvd")
# BD: 12 channel bits x 74.5 nm per byte. The ECC/shuffle structure is a placeholder: 13 % uncontrolled slots at
# random places (the real LDC/BIS interleave is in app/bluray.py and unchecked on a disc).
BD = Medium("BD-R", 0.32, 12 * 0.0745, 24.0, 0.15, "iid", 0.13, (2, 161))
MEDIA = {"dvd": DVD, "bd": BD}


def _hash01(k: np.ndarray, salt: int = 0) -> np.ndarray:
    """Stable pseudo-random numbers in [0, 1) per integer (splitmix64)."""
    with np.errstate(over="ignore"):
        h = (np.asarray(k).astype(np.uint64) + np.uint64(salt * 0x632BE59BD9B4E019 & 0xFFFFFFFFFFFFFFFF)) \
            * np.uint64(0x9E3779B97F4A7C15)
        h ^= h >> np.uint64(30)
        h *= np.uint64(0xBF58476D1CE4E5B9)
        h ^= h >> np.uint64(27)
        h *= np.uint64(0x94D049BB133111EB)
        h ^= h >> np.uint64(31)
    return (h >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def controlled(medium: Medium, k: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(slot can be set by a layout, slot is a sync word) for global word slot indices k."""
    k = np.asarray(k, dtype=np.int64)
    sync_n, frame_n = medium.frame_slots
    frame, j = np.divmod(k, frame_n)
    sync = j < sync_n
    if medium.ecc == "dvd":
        byte = (frame % 2) * 91 + (j - 2)  # a 182-byte row is two sync frames of 91 bytes
        row = (frame // 2) % 13  # a recorded sector: 12 data rows + 1 PO parity row
        ok = ~sync & (row < 12) & (byte < 172)  # 172 data bytes + 10 PI parity bytes per row
        ok &= ~((row == 0) & (byte < 12)) & ~((row == 11) & (byte >= 168))  # ID/IED/CPR_MAI, EDC
        return ok, sync
    return ~sync & (_hash01(k, 7) >= medium.iid_uncontrolled), sync


def controlled_share(medium: Medium, n: int = 2366 * 16) -> float:
    return float(controlled(medium, np.arange(n))[0].mean())


# ───────────────────────── spiral, words, exact far field ─────────────────────────


@dataclass
class Words:
    x: np.ndarray  # planned position, mm
    y: np.ndarray
    theta: np.ndarray  # total spiral angle from the start of the spiral, rad (what DvdCodewordSample hands over)
    k: np.ndarray  # global word slot index
    turn: np.ndarray  # turn index
    cx: float
    cy: float

    @property
    def frame(self) -> tuple[np.ndarray, np.ndarray]:
        """Unit vectors (along the track, across the track outward) at the cell centre."""
        r = math.hypot(self.cx, self.cy)
        rhat = np.array([self.cx / r, self.cy / r])
        return np.array([-rhat[1], rhat[0]]), rhat


def sample_words(medium: Medium, cx: float, cy: float, len_t_um: float, len_r_um: float) -> Words:
    """All word slots of the spiral inside a cell (len_t along the track x len_r across) centred at (cx, cy).

    Spiral: r(theta) = r_in + pitch * theta / 2 pi, position x = r sin(theta), y = -r cos(theta), so the
    spiral starts at 12 o'clock and runs clockwise as seen from the lamp. Slots sit every word length of arc.
    """
    p, b, rin = medium.pitch_um * 1e-3, medium.word_um * 1e-3, medium.r_inner_mm
    r0 = math.hypot(cx, cy)
    psi0 = math.atan2(cx, -cy) % TAU
    n_lo = (r0 - len_r_um * 5e-4 - rin) / p - psi0 / TAU
    n_hi = (r0 + len_r_um * 5e-4 - rin) / p - psi0 / TAU
    turns = np.arange(math.ceil(n_lo), math.floor(n_hi) + 1, dtype=np.int64)
    th_c = TAU * turns + psi0
    r_c = rin + p * th_c / TAU
    dth = len_t_um * 5e-4 / r_c
    a = p / (2 * TAU)  # arc length S(theta) = rin theta + a theta^2

    def arc(th):
        return rin * th + a * th * th

    k_lo = np.ceil(arc(th_c - dth) / b).astype(np.int64)
    k_hi = np.floor(arc(th_c + dth) / b).astype(np.int64)
    width = int((k_hi - k_lo).max()) + 1
    k = k_lo[:, None] + np.arange(width, dtype=np.int64)[None, :]
    valid = k <= k_hi[:, None]
    th = (-rin + np.sqrt(rin * rin + 4 * a * (k * b))) / (2 * a)
    r = rin + p * th / TAU
    tt = np.broadcast_to(turns[:, None], k.shape)
    return Words((r * np.sin(th))[valid], (-r * np.cos(th))[valid], th[valid], k[valid], tt[valid], cx, cy)


def apply_ecc(medium: Medium, words: Words, s: np.ndarray) -> np.ndarray:
    """Planned contrast where a layout controls the slot, random contrast elsewhere, 0 on sync words."""
    ok, sync = controlled(medium, words.k)
    rnd = np.where(_hash01(words.k, 99) < 0.5, 1.0, -1.0)
    return np.where(ok, s, np.where(sync, 0.0, rnd))


def turn_errors(words: Words, sigma_t: float = 0.0, sigma_r: float = 0.0, slip: float = 0.0, seed: int = 0):
    """Burned minus planned position per word, um, as (dx, dy): random per turn along/across, plus a steady slip."""
    turns, inv = np.unique(words.turn, return_inverse=True)
    rng = np.random.default_rng(seed)
    et = rng.normal(0.0, sigma_t, len(turns)) + slip * (turns - turns.mean())
    er = rng.normal(0.0, sigma_r, len(turns))
    that, rhat = words.frame
    return et[inv] * that[0] + er[inv] * rhat[0], et[inv] * that[1] + er[inv] * rhat[1]


def word_spectrum(medium: Medium, words: Words, s: np.ndarray, g: np.ndarray, errors=None, chunk: int = 48) -> np.ndarray:
    """|A(G)|^2 in eta units at disc-plane frequencies g (M, 2), cycles/um. Direct Fourier sum over the slots."""
    x = (words.x - words.cx) * 1e3
    y = (words.y - words.cy) * 1e3
    if errors is not None:
        x, y = x + errors[0], y + errors[1]
    keep = s != 0
    x, y, sw = x[keep], y[keep], s[keep].astype(np.complex128)
    n = float(len(s))
    g = np.atleast_2d(g)
    out = np.empty(len(g))
    for i in range(0, len(g), chunk):
        gg = g[i:i + chunk]
        ph = np.outer(gg[:, 0], x) + np.outer(gg[:, 1], y)
        out[i:i + chunk] = np.abs(np.exp(-1j * TAU * ph) @ sw) ** 2 / (n * n)
    that, rhat = words.frame
    box = np.sinc(g @ that * medium.word_um) * np.sinc(g @ rhat * medium.mark_um)
    return out * box ** 2 / ETA_UNIT


def jitter_factor(ft, fr, sigma_t, sigma_r=0.0):
    """Share of a carrier's light that survives random per-turn placement errors (Gaussian, independent turns)."""
    return np.exp(-(TAU * sigma_t * ft) ** 2 - (TAU * sigma_r * fr) ** 2)


# ───────────────────────── grating equation ─────────────────────────


def g_req(px, py, lamp, ex, ey, ez, lam_um):
    """Frequency (cycles/um, disc plane) a cell at (px, py) needs to send lamp light into an eye at (ex, ey, ez)."""
    lx, ly, lz = lamp
    ix, iy, iz = px - lx, py - ly, -lz
    ni = np.sqrt(ix * ix + iy * iy + iz * iz)
    ox, oy, oz = ex - px, ey - py, ez
    no = np.sqrt(ox * ox + oy * oy + oz * oz)
    return (ox / no - ix / ni) / lam_um, (oy / no - iy / ni) / lam_um


def cycles(x, y, lamp_mm, ex, ey, eye_mm, lam_um):
    """Zone-plate phase in cycles at disc points (mm) for the axis lamp and an eye: (|P-L| + |P-E|) / lam."""
    return (np.sqrt(x * x + y * y + lamp_mm * lamp_mm)
            + np.sqrt((x - ex) ** 2 + (y - ey) ** 2 + eye_mm * eye_mm)) / (lam_um * 1e-3)


# ───────────────────────── light sources ─────────────────────────


def _gauss(x, mu, fwhm):
    return np.exp(-4 * math.log(2) * ((x - mu) / fwhm) ** 2)


def light(name: str) -> tuple[np.ndarray, np.ndarray]:
    """(wavelengths um, weights) of a lamp."""
    if name == "green-led":  # typical InGaN green LED
        lam = np.linspace(495, 555, 9)
        w = _gauss(lam, 525, 30)
    elif name == "laser-532":
        lam, w = np.array([532.0]), np.array([1.0])
    elif name == "white":  # phosphor white LED (phone torch): blue pump + broad yellow
        lam = np.arange(420, 681, 15.0)
        w = 0.5 * _gauss(lam, 450, 22) + _gauss(lam, 560, 110)
    else:
        raise ValueError(name)
    return lam * 1e-3, w / w.sum()


def wavelength_rgb(lam_um: float) -> np.ndarray:
    l = lam_um * 1e3
    if l < 440:
        c = (-(l - 440) / 60, 0, 1)
    elif l < 490:
        c = (0, (l - 440) / 50, 1)
    elif l < 510:
        c = (0, 1, -(l - 510) / 20)
    elif l < 580:
        c = ((l - 510) / 70, 1, 0)
    elif l < 645:
        c = (1, -(l - 645) / 65, 0)
    else:
        c = (1, 0, 0)
    edge = 0.3 + 0.7 * (l - 380) / 40 if l < 420 else (0.3 + 0.7 * (780 - l) / 80 if l > 700 else 1.0)
    return np.clip(np.array(c, float) * edge, 0, 1)


def luminous(lam_um) -> np.ndarray:
    return _gauss(np.asarray(lam_um) * 1e3, 555, 100)


# ───────────────────────── 1. Track Alignment Test (validation) ─────────────────────────
# Same pattern math as cli-patch/TrackAlignmentLayout.cs (rings, chops, quarter repeat per turn), rewritten here.

TA_FIRST, TA_PITCH, TA_GAP = 24.6, 2.72, 0.32
TA_CHOPS = [0, 15, 3.2, 50, 7, 2.3, 34, 10, 4.7, 23]  # rings 1-10; 0 = turns only
# "Glows off 12 o'clock" from handoff-assets/full-parallax.md (rounded design values), ring -> degrees
TA_TABLE_OFF_DEG = {1: 0, 4: 2, 7: 2, 10: 4, 2: 6, 8: 8, 5: 12, 9: 17, 3: 25, 6: 33}
# What the owner saw on AMBER-1 (2026-12-14): clear = ring 9 (and all longer chops), faint = 3 and 6.
TA_SEEN = {"clear": [9], "faint": [3, 6]}


def ta_mid(i: int) -> float:
    return TA_FIRST + i * TA_PITCH + (TA_PITCH - TA_GAP) / 2


def ta_repeats(i: int) -> int:
    chop = TA_CHOPS[i]
    return round(TAU * ta_mid(i) * 1000 / (2 * chop)) if chop else 0


def ta_contrast(i: int, words: Words, segment: str) -> np.ndarray:
    turns = words.theta / TAU
    turn = np.floor(turns)
    rep = ta_repeats(i) * (turns - turn)
    if segment == "L":
        rep = rep + 0.25 * turns
    elif segment == "R":
        rep = rep - 0.25 * turns
    else:  # comparison segment: random phase per turn
        rep = rep + _hash01(turn.astype(np.int64), 5)
    return np.where(rep - np.floor(rep) < 0.5, 1.0, -1.0)


def ta_design_g(medium: Medium, i: int, words: Words, segment: str) -> np.ndarray:
    """Planned grating vector (disc plane, cycles/um) of a ring cell."""
    r = math.hypot(words.cx, words.cy)
    sign = 1 if segment == "L" else -1
    ft = (ta_repeats(i) + sign * 0.25) / (TAU * r * 1000)
    fr = sign * 0.25 / medium.pitch_um
    that, rhat = words.frame
    return ft * that + fr * rhat


def validate_track_alignment(medium: Medium = DVD, sigmas=(0, 0.2, 0.4, 0.6, 0.8, 1.0, 1.3), seeds: int = 3,
                             rings=range(10), window: float = 0.03, step: float = 0.0015, verbose: bool = True):
    """Simulate rings 1-10 of the Track Alignment Test word by word and compare with the design and the owner's result.

    Returns a dict: per ring the simulated peak (off-12-o'clock angle, Littrow tilt at 550 nm, brightness) and the
    brightness against per-turn wander sigma; plus the sigma range consistent with what was seen.
    """
    out = {"rings": {}, "sigmas": list(sigmas)}
    for i in rings:
        r = ta_mid(i)
        ring = {}
        for seg, (cx, cy) in (("L", (0.0, -r)), ("R", (r, 0.0))):
            words = sample_words(medium, cx, cy, 300, 150)
            s = apply_ecc(medium, words, ta_contrast(i, words, seg))
            g0 = ta_design_g(medium, i, words, seg)
            off = np.arange(-window, window + step / 2, step)
            grid = np.stack(np.meshgrid(off, off), -1).reshape(-1, 2) + g0
            eta = word_spectrum(medium, words, s, grid)
            gpk = grid[int(np.argmax(eta))]
            that, rhat = words.frame
            ft, fr = float(gpk @ that), float(gpk @ rhat)
            gabs = math.hypot(ft, fr)
            entry = {
                "off_deg": math.degrees(math.atan2(abs(ft), abs(fr))),
                "design_off_deg": math.degrees(math.atan2(abs(g0 @ that), abs(g0 @ rhat))),
                "tilt550_deg": math.degrees(math.asin(0.55 * gabs / 2)),
                "eta": float(eta.max()),
                "ft": ft,
                "fr": fr,
            }
            # brightness against random per-turn wander, at the planned peak; and the scrambled segment there
            curve = []
            for sg in sigmas:
                vals = [word_spectrum(medium, words, s, gpk[None], turn_errors(words, sg, 0, 0, seed))[0]
                        for seed in range(seeds if sg else 1)]
                curve.append(float(np.mean(vals)))
            entry["eta_vs_sigma"] = curve
            entry["jitter_formula"] = [float(jitter_factor(ft, fr, sg)) * curve[0] for sg in sigmas]
            sc = apply_ecc(medium, words, ta_contrast(i, words, "S"))
            entry["scrambled_eta"] = float(word_spectrum(medium, words, sc, gpk[None])[0])
            ring[seg] = entry
        out["rings"][i + 1] = ring
        if verbose:
            L = ring["L"]
            print(f"ring {i + 1:2d} chop {TA_CHOPS[i]:5.1f} um: off 12 o'clock sim {L['off_deg']:5.1f} deg "
                  f"(layout {L['design_off_deg']:5.1f}, handoff table {TA_TABLE_OFF_DEG[i + 1]}), tilt@550 "
                  f"{L['tilt550_deg']:4.1f} deg, eta L {L['eta']:.3f} R {ring['R']['eta']:.3f}, scrambled "
                  f"{L['scrambled_eta']:.4f}", flush=True)
    # word grid loss: chop rings against the 50 um ring (spec says 47 % / 68 % / 84 % at 2.3 / 3.2 / 4.7 um)
    if 4 in out["rings"]:
        ref = out["rings"][4]["L"]["eta"]
        out["word_grid_share"] = {TA_CHOPS[i - 1]: out["rings"][i]["L"]["eta"] / ref
                                  for i in out["rings"] if TA_CHOPS[i - 1]}
    out["sigma_fit"] = fit_sigma(out)
    return out


def fit_sigma(res) -> dict:
    """Which per-turn wander (rms, um) agrees with the owner's reading of the disc.

    Judgement, written down so it can be argued with: brightness relative to the 50 um ring at the same wander;
    'clear' = at least 0.35 of it, 'faint but there' = 0.04 to 0.6, 'gone' = under 0.04.
    """
    rings = res["rings"]
    if not all(k in rings for k in (4, 9, 3, 6)):
        return {}
    ok = []
    for j, sg in enumerate(res["sigmas"]):
        ref = 0.5 * (rings[4]["L"]["eta_vs_sigma"][j] + rings[4]["R"]["eta_vs_sigma"][j])

        def rel(n):
            return 0.5 * (rings[n]["L"]["eta_vs_sigma"][j] + rings[n]["R"]["eta_vs_sigma"][j]) / ref

        good = rel(9) >= 0.35 and all(0.04 <= rel(n) <= 0.6 for n in TA_SEEN["faint"])
        ok.append({"sigma": sg, "ring9": rel(9), "ring3": rel(3), "ring6": rel(6), "consistent": good})
    cons = [o["sigma"] for o in ok if o["consistent"]]
    return {"table": ok, "consistent_sigmas": cons, "sigma_max": max(cons) if cons else None}


# ───────────────────────── 2. Direction Test predictions ─────────────────────────
# Geometry of cli-patch/DirectionTestLayout.cs: lamp 300 mm on the axis, eye 500 mm, designed for 550 nm.

DT = {
    "lamp": 300.0, "eye": 500.0, "lam": 0.55,
    "eye_x": (-28.0, 0.0, 28.0), "eye_y": (0.0, 35.0, 70.0),
    "patch_x": (-8.0, 0.0, 8.0), "patch_y": (31.0, 39.0, 47.0),
    "strip": ((40.0, 0.0), (40.0, 13.0), (40.0, 26.0)),
}


def sigma_f(lam_um, d_lamp_mm, lamp_diam_mm, d_eye_mm, pupil_mm, cell_um):
    """Gaussian blur of the frequency match (cycles/um): lamp and pupil seen as discs, plus the cell's own aperture."""
    a_l = lamp_diam_mm / 2 / d_lamp_mm
    a_p = pupil_mm / 2 / d_eye_mm
    return np.sqrt(((a_l / 2) ** 2 + (a_p / 2) ** 2) / lam_um ** 2 + (0.376 / cell_um) ** 2)


def direction_test_predictions(lamp_diam=3.0, pupil=4.0, step=1.0, verbose=True):
    """Where each Direction Test digit lights, for a fixed lamp (white, green) and a hand-held torch (white)."""
    digits = {}
    for row in range(3):
        for col in range(3):
            digits[f"grid{row * 3 + col + 1}"] = ((DT["patch_x"][col], DT["patch_y"][row]),
                                                  (DT["eye_x"][col], DT["eye_y"][row]))
    for k, (sx, sy) in enumerate(DT["strip"]):
        digits[f"strip{k + 1}"] = ((sx, sy), (0.0, DT["eye_y"][k]))
    lamp0 = (0.0, 0.0, DT["lamp"])
    hx = np.arange(-70, 70 + step / 2, step)
    hy = np.arange(-40, 120 + step / 2, step)
    HX, HY = np.meshgrid(hx, hy)
    res = {}
    for case, lname, moving in (("fixed lamp, white torch", "white", False),
                                ("fixed lamp, green LED", "green-led", False),
                                ("hand-held torch next to the eye, white", "white", True)):
        lams, w = light(lname)
        ez = 400.0 if moving else DT["eye"]
        maps = {}
        for name, ((px, py), (ex, ey)) in digits.items():
            gx0, gy0 = g_req(px, py, lamp0, ex, ey, DT["eye"], DT["lam"])
            acc = np.zeros_like(HX)
            for lam, wl in zip(lams, w):
                lamp = (HX + 10.0, HY, ez) if moving else lamp0
                gx, gy = g_req(px, py, lamp, HX, HY, ez, lam)
                dl = math.sqrt(px * px + py * py + DT["lamp"] ** 2) if not moving else ez
                sf = sigma_f(lam, dl, lamp_diam, ez, pupil, 200.0)
                acc += wl * np.exp(-((gx - gx0) ** 2 + (gy - gy0) ** 2) / (2 * sf ** 2))
            maps[name] = acc / w.max()
        lit = {n: m >= 0.3 * m.max() for n, m in maps.items()}
        summary = {}
        for n, m in lit.items():
            ys, xs = np.nonzero(m)
            summary[n] = {"lit": bool(m.any()),
                          "x_mm": [float(hx[xs].min()), float(hx[xs].max())] if m.any() else None,
                          "y_mm": [float(hy[ys].min()), float(hy[ys].max())] if m.any() else None}

        def overlap(a, b):
            inter = (lit[a] & lit[b]).sum()
            return float(inter / max(1, min(lit[a].sum(), lit[b].sum())))

        col_pairs = [(f"grid{c + 1}", f"grid{c + 4}") for c in range(3)] + [(f"grid{c + 4}", f"grid{c + 7}") for c in range(3)]
        row_pairs = [(f"grid{3 * r + 1}", f"grid{3 * r + 2}") for r in range(3)] + [(f"grid{3 * r + 2}", f"grid{3 * r + 3}") for r in range(3)]
        strip_pairs = [("strip1", "strip2"), ("strip2", "strip3")]
        grid_any = sum(lit[f"grid{d}"].astype(int) for d in range(1, 10))
        res[case] = {
            "digits": summary,
            "rows_overlap_max": max(overlap(*p) for p in col_pairs),  # same column, neighbouring rows
            "columns_overlap_max": max(overlap(*p) for p in row_pairs),
            "strip_overlap_max": max(overlap(*p) for p in strip_pairs),
            "share_of_head_positions_with_2plus_grid_digits": float((grid_any >= 2).sum() / max(1, (grid_any >= 1).sum())),
        }
        if verbose:
            r = res[case]
            print(f"{case}: rows overlap {r['rows_overlap_max']:.2f}, columns overlap {r['columns_overlap_max']:.2f}, "
                  f"strip overlap {r['strip_overlap_max']:.2f}, >=2 grid digits at once at "
                  f"{100 * r['share_of_head_positions_with_2plus_grid_digits']:.0f} % of lit head positions")
            for n in ("grid1", "grid5", "grid9", "strip1", "strip3"):
                d = summary[n]
                if d["lit"]:
                    print(f"    {n}: head x {d['x_mm'][0]:.0f}..{d['x_mm'][1]:.0f} mm, y {d['y_mm'][0]:.0f}..{d['y_mm'][1]:.0f} mm")
    return res


# ───────────────────────── 3. lamp height table ─────────────────────────


def lamp_table(heights=(110, 150, 200, 250, 300, 400), box=((-10, 10), (31, 51)), eye_mm=500.0,
               eye_box=((-28, 28), (0, 70)), lam_um=0.53, verbose=True):
    """Range of across-track |f_r| and along-track |f_t| the carriers need, against each medium's limit.

    box: the picture on the disc (x, y mm, 6 o'clock = +y); eye_box: the head positions the views cover.
    'ok' = both under 90 % of the medium's Nyquist limit and |f_r| at least 0.05 /um (clear of the lamp's glint).
    """
    rows = []
    for h in heights:
        frs, fts = [], []
        for px in np.linspace(*box[0], 9):
            for py in np.linspace(*box[1], 9):
                r = math.hypot(px, py)
                rhat = np.array([px, py]) / r
                that = np.array([-rhat[1], rhat[0]])
                for ex in np.linspace(*eye_box[0], 5):
                    for ey in np.linspace(*eye_box[1], 5):
                        g = np.array(g_req(px, py, (0, 0, h), ex, ey, eye_mm, lam_um))
                        frs.append(abs(g @ rhat))
                        fts.append(abs(g @ that))
        row = {"lamp_mm": h, "fr_min": min(frs), "fr_max": max(frs), "ft_max": max(fts)}
        for tag, m in (("dvd_ok", DVD), ("bd_ok", BD)):
            row[tag] = max(frs) < 0.9 * m.nyquist_r and max(fts) < 0.9 * m.nyquist_t and min(frs) >= 0.05
        rows.append(row)
        if verbose:
            print(f"lamp {h:4.0f} mm: |f_r| {row['fr_min']:.2f}-{row['fr_max']:.2f} /um (DVD limit {DVD.nyquist_r:.3f}, "
                  f"BD {BD.nyquist_r:.3f}), |f_t| up to {row['ft_max']:.3f} (DVD {DVD.nyquist_t:.3f}, BD {BD.nyquist_t:.3f})"
                  f" -> DVD {'ok' if row['dvd_ok'] else 'no'}, BD {'ok' if row['bd_ok'] else 'no'}")
    return rows


# ───────────────────────── 4. full-parallax encoder (planned cells) ─────────────────────────


@dataclass
class Setup:
    medium: Medium = DVD
    lamp_mm: float = 300.0  # lamp height above the hub
    lamp_diam_mm: float = 5.0  # emitter (or diffuser) diameter
    eye_mm: float = 500.0  # eye height above the disc
    pupil_mm: float = 4.0
    lam0_um: float = 0.53  # design wavelength (green LED)
    cell_mm: float = 0.2  # hogel size
    nh: int = 9  # views left/right
    nv: int = 11  # views toward/away (rows)
    view_dx: float = 7.0  # view spacing at the eye, mm
    view_dy: float = 7.0
    eye0: tuple[float, float] = (-28.0, 0.0)  # eye position of view (0, 0)
    torus: int = 32  # phase table size per cell
    guard: int = 2  # dark slots kept around the viewing zone
    ifta_iters: int = 30
    view_power: float = 0.0  # light per lit view (eta); 0 = 0.75 / most lit views of any cell
    sigma_t_um: float = 0.6  # random per-turn wander along the track (from the Track Alignment fit)
    sigma_r_um: float = 0.05  # across (guess)
    glare: float = 3.0  # lamp mirror image brightness, eta units (guess)
    floor_eta: float = 0.0  # white background per frequency sample (eta); 0 = uncontrolled words only.
    # run_sheet measures it word by word (uncontrolled words + higher harmonics + twin leftovers) and sets it.

    def eye(self, a, b):
        return self.eye0[0] + a * self.view_dx, self.eye0[1] + b * self.view_dy


@dataclass
class Scene:
    """The Direction Test's side 2 object: a cross floating in front of a square frame (cli-patch/DirectionTestLayout.cs)."""
    centre: tuple[float, float] = (0.0, 41.0)
    look_from: tuple[float, float] = (0.0, 35.0)  # cross centred in the frame from here
    cross_half: float = 3.5
    frame_half: float = 7.0
    stroke: float = 1.4
    near: float = 15.0  # mm in front of the disc
    far: float = -15.0  # mm behind it
    half: float = 10.0  # picture box half size, mm

    def hogels(self, cell):
        n = int(round(2 * self.half / cell))
        c = (np.arange(n) + 0.5) * cell - self.half
        X, Y = np.meshgrid(c + self.centre[0], c + self.centre[1])
        return X.ravel(), Y.ravel(), n

    def seen(self, px, py, ex, ey, eye_mm):
        """Whether the line from the eye through each disc point hits the cross or the frame."""
        def at(h):
            k = h / eye_mm
            qx, qy = px + (ex - px) * k, py + (ey - py) * k
            sc = (eye_mm - h) / eye_mm
            cx = self.look_from[0] + (self.centre[0] - self.look_from[0]) * sc
            cy = self.look_from[1] + (self.centre[1] - self.look_from[1]) * sc
            return qx - cx, qy - cy
        u, v = at(self.near)
        cross = ((np.abs(u) < self.stroke / 2) & (np.abs(v) < self.cross_half)) | \
                ((np.abs(v) < self.stroke / 2) & (np.abs(u) < self.cross_half))
        u, v = at(self.far)
        edge = np.maximum(np.abs(u), np.abs(v))
        frame = (edge < self.frame_half) & (edge >= self.frame_half - self.stroke)
        return cross | frame


def view_masks(setup: Setup, scene: Scene, hx, hy) -> np.ndarray:
    """(H, nv, nh) bool: which views see each cell lit."""
    m = np.zeros((len(hx), setup.nv, setup.nh), bool)
    for b in range(setup.nv):
        for a in range(setup.nh):
            ex, ey = setup.eye(a, b)
            m[:, b, a] = scene.seen(hx, hy, ex, ey, setup.eye_mm)
    return m


def conj_coords(setup: Setup, hx, hy):
    """Lattice coordinates (A, B) of 2 * g00 per cell.

    A binary pattern has the twin (conjugate) order too: table slot (a, b) also sends light to
    -(g00 + a u + b w), which is view (a', b') when (a, b) = (-A - a', -B - b').
    """
    g00, u, w = cell_lattice(setup, hx, hy)
    det = u[:, 0] * w[:, 1] - u[:, 1] * w[:, 0]
    dx, dy = 2 * g00[:, 0], 2 * g00[:, 1]
    return (dx * w[:, 1] - dy * w[:, 0]) / det, (u[:, 0] * dy - u[:, 1] * dx) / det


def plan_cells(setup: Setup, masks: np.ndarray, hx=None, hy=None, seed: int = 1, batch: int = 2048,
               twin_guard: bool = True):
    """Phase tables per cell (H, n, n) complex exp(i arg Z) and their view powers (H, n, n) = |FFT2|^2.

    Lattice slot (a, b) sits at torus index [b mod n, a mod n]. Lit views get a fixed power each, unlit views
    in the zone and a guard band around it get none, everything else is free (light thrown outside the zone),
    except (twin_guard) the free slots whose twin order lands on the zone + guard: those are kept dark too.
    """
    n, g = setup.torus, setup.guard
    H = masks.shape[0]
    k = masks.reshape(H, -1).sum(1)
    p_view = setup.view_power or 0.75 / max(1, int(k.max()))
    zone = np.zeros((n, n), bool)
    for b in range(-g, setup.nv + g):
        for a in range(-g, setup.nh + g):
            zone[b % n, a % n] = True
    con_all = np.broadcast_to(zone, (H, n, n)).copy()
    if twin_guard and hx is not None:
        A, B = conj_coords(setup, hx, hy)
        hidx = np.arange(H)
        for b in range(-g, setup.nv + g):
            for a in range(-g, setup.nh + g):
                for fa in (np.floor, np.ceil):
                    for fb in (np.floor, np.ceil):
                        ia = fa(-A - a).astype(int) % n
                        ib = fb(-B - b).astype(int) % n
                        con_all[hidx, ib, ia] = True
    rng = np.random.default_rng(seed)
    U_all = np.empty((H, n, n), np.complex64)
    P_all = np.empty((H, n, n), np.float32)
    for s in range(0, H, batch):
        T = np.zeros((min(batch, H - s), n, n))
        mm = masks[s:s + batch]
        con = con_all[s:s + batch]
        T[:, :setup.nv, :setup.nh] = np.sqrt(p_view) * mm
        C = T * np.exp(1j * TAU * rng.random(T.shape))
        C[~con] = 0.05 * np.exp(1j * TAU * rng.random(int((~con).sum())))
        for _ in range(setup.ifta_iters):
            Z = np.fft.ifft2(C)
            U = np.exp(1j * np.angle(Z))
            C = np.fft.fft2(U) / (n * n)
            C[con] = T[con] * np.exp(1j * np.angle(C[con]))
        Z = np.fft.ifft2(C)
        U = np.exp(1j * np.angle(Z))
        C = np.fft.fft2(U) / (n * n)
        U_all[s:s + batch] = U
        P_all[s:s + batch] = np.abs(C) ** 2
    return U_all, P_all, p_view


def cell_lattice(setup: Setup, hx, hy):
    """Per cell: carrier of view (0,0) and the lattice steps u (next view right) and w (next row), cycles/um."""
    L = (0.0, 0.0, setup.lamp_mm)
    e00, e10, e01 = setup.eye(0, 0), setup.eye(1, 0), setup.eye(0, 1)
    g00 = np.stack(g_req(hx, hy, L, *e00, setup.eye_mm, setup.lam0_um), -1)
    u = np.stack(g_req(hx, hy, L, *e10, setup.eye_mm, setup.lam0_um), -1) - g00
    w = np.stack(g_req(hx, hy, L, *e01, setup.eye_mm, setup.lam0_um), -1) - g00
    return g00, u, w


def carrier_limits(setup: Setup, hx, hy) -> dict:
    g00, u, w = cell_lattice(setup, hx, hy)
    r = np.hypot(hx, hy)
    rhat = np.stack([hx / r, hy / r], -1)
    that = np.stack([-rhat[:, 1], rhat[:, 0]], -1)
    fts, frs = [], []
    for a in (0, setup.nh - 1):
        for b in (0, setup.nv - 1):
            gg = g00 + a * u + b * w
            fts.append(np.abs((gg * that).sum(1)))
            frs.append(np.abs((gg * rhat).sum(1)))
    ft, fr = np.max(fts), (np.min(frs), np.max(frs))
    m = setup.medium
    return {"ft_max": float(ft), "fr_min": float(fr[0]), "fr_max": float(fr[1]),
            "nyquist_t": m.nyquist_t, "nyquist_r": m.nyquist_r,
            "ok": bool(ft < m.nyquist_t and fr[1] < m.nyquist_r)}


def fast_render(setup: Setup, hx, hy, P, eyes, light_name: str, reach: int = 1):
    """Seen brightness per cell and eye: (E, H, 3) RGB and (E, H) luminance, eta units, plus the glare share.

    For each eye and wavelength, the frequency a cell must have is written in lattice coordinates (alpha, beta);
    the slots within `reach` of it add their light through the blur Gaussian. Burner wander, word box, the
    table's sample-and-hold (sinc of slot / n) and the uncontrolled slots scale each slot. The twin order
    (slots at -(g00 + a u + b w)) is added the same way, and the uncontrolled words add a noise floor.
    """
    m, n = setup.medium, setup.torus
    lams, wts = light(light_name)
    g00, u, w = cell_lattice(setup, hx, hy)
    det = u[:, 0] * w[:, 1] - u[:, 1] * w[:, 0]
    r = np.hypot(hx, hy)
    rhat = np.stack([hx / r, hy / r], -1)
    that = np.stack([-rhat[:, 1], rhat[:, 0]], -1)
    qshare = controlled_share(m)
    qc2 = qshare ** 2
    n_words = (setup.cell_mm * 1e3) ** 2 / (m.pitch_um * m.word_um)
    L = (0.0, 0.0, setup.lamp_mm)
    d_lamp = np.sqrt(r ** 2 + setup.lamp_mm ** 2)
    H = len(hx)
    rgb = np.zeros((len(eyes), H, 3))
    lum = np.zeros((len(eyes), H))
    glare = np.zeros((len(eyes), H))
    ca = setup.nh // 2
    cb = setup.nv // 2
    offs = np.arange(-reach, reach + 1)
    for ei, (ex, ey) in enumerate(eyes):
        d_eye = np.sqrt((hx - ex) ** 2 + (hy - ey) ** 2 + setup.eye_mm ** 2)
        for lam, wl in zip(lams, wts):
            gx, gy = g_req(hx, hy, L, ex, ey, setup.eye_mm, lam)
            sf = sigma_f(lam, d_lamp, setup.lamp_diam_mm, d_eye, setup.pupil_mm, setup.cell_mm * 1e3)
            tot = np.zeros(H)
            for sign in (1, -1):  # +1: the planned order; -1: its twin
                dx, dy = sign * gx - g00[:, 0], sign * gy - g00[:, 1]
                alpha = (dx * w[:, 1] - dy * w[:, 0]) / det
                beta = (u[:, 0] * dy - u[:, 1] * dx) / det
                a0 = np.rint(alpha).astype(int)
                b0 = np.rint(beta).astype(int)
                for oa in offs:
                    for ob in offs:
                        a, b = a0 + oa, b0 + ob
                        if sign == 1:  # the planned order: only the table period that holds the zone
                            inside = (np.abs(a - ca) < n // 2) & (np.abs(b - cb) < n // 2)
                        else:
                            inside = np.ones(H, bool)
                        p = P[np.arange(H), b % n, a % n] * inside * (np.sinc(a / n) * np.sinc(b / n)) ** 2
                        gsx = sign * (g00[:, 0] + a * u[:, 0] + b * w[:, 0])
                        gsy = sign * (g00[:, 1] + a * u[:, 1] + b * w[:, 1])
                        ft = gsx * that[:, 0] + gsy * that[:, 1]
                        fr = gsx * rhat[:, 0] + gsy * rhat[:, 1]
                        fac = qc2 * jitter_factor(ft, fr, setup.sigma_t_um, setup.sigma_r_um) * \
                            (np.sinc(ft * m.word_um) * np.sinc(fr * m.mark_um)) ** 2
                        tot += p * fac * np.exp(-((gx - gsx) ** 2 + (gy - gsy) ** 2) / (2 * sf ** 2))
            # uncontrolled words: white noise, (1 - q) / N per frequency sample, summed over the blur spot
            ft = gx * that[:, 0] + gy * that[:, 1]
            fr = gx * rhat[:, 0] + gy * rhat[:, 1]
            box = (np.sinc(ft * m.word_um) * np.sinc(fr * m.mark_um)) ** 2
            floor = max(setup.floor_eta, (1 - qshare) / n_words / ETA_UNIT)
            tot += floor * box * TAU * sf ** 2 * (setup.cell_mm * 1e3) ** 2
            gl = setup.glare * np.exp(-(gx ** 2 + gy ** 2) / (2 * sf ** 2))
            col = wavelength_rgb(lam)
            rgb[ei] += wl * tot[:, None] * col[None, :] + wl * gl[:, None]
            lum[ei] += wl * tot * luminous(lam)
            glare[ei] += wl * gl
    return rgb, lum, glare


def exact_cell(setup: Setup, hx: float, hy: float, U: np.ndarray, sigma_t=0.0, sigma_r=0.0, seed=0, words=None):
    """Word-level pattern of one planned cell and its exact light toward every lattice slot in the zone + guard."""
    m, n = setup.medium, setup.torus
    cell_um = setup.cell_mm * 1e3
    if words is None:
        words = sample_words(m, hx, hy, cell_um, cell_um)
    e00, e10, e01 = setup.eye(0, 0), setup.eye(1, 0), setup.eye(0, 1)
    c00 = cycles(words.x, words.y, setup.lamp_mm, *e00, setup.eye_mm, setup.lam0_um)
    p1 = cycles(words.x, words.y, setup.lamp_mm, *e10, setup.eye_mm, setup.lam0_um) - c00
    p2 = cycles(words.x, words.y, setup.lamp_mm, *e01, setup.eye_mm, setup.lam0_um) - c00
    # The planned phase exp(2 pi i (c00 + a p1 + b p2)) of slot (a, b) has frequency -grad = +g_req (see `cycles`);
    # table index uses -p1, -p2 so that U's slot (a, b) lines up with view (a, b).
    j1 = np.floor(((-p1) % 1.0) * n).astype(int) % n
    j2 = np.floor(((-p2) % 1.0) * n).astype(int) % n
    s = np.where(np.cos(TAU * (-c00) + np.angle(U[j2, j1])) >= 0, 1.0, -1.0)
    s = apply_ecc(m, words, s)
    g00, u, w = cell_lattice(setup, np.array([hx]), np.array([hy]))
    slots = [(a, b) for b in range(-setup.guard, setup.nv + setup.guard) for a in range(-setup.guard, setup.nh + setup.guard)]
    G = np.array([g00[0] + a * u[0] + b * w[0] for a, b in slots])
    err = turn_errors(words, sigma_t, sigma_r, 0.0, seed) if (sigma_t or sigma_r) else None
    eta = word_spectrum(m, words, s, G, err)
    return slots, eta, words


def spot_check(setup: Setup, hx, hy, U, P, picks, verbose=True):
    """Exact word-level light per slot against the fast model's, for a few cells (no burner error)."""
    m = setup.medium
    qc2 = controlled_share(m) ** 2
    rows = []
    for h in picks:
        slots, eta, _ = exact_cell(setup, float(hx[h]), float(hy[h]), U[h])
        g00, u, w = cell_lattice(setup, hx[h:h + 1], hy[h:h + 1])
        r = math.hypot(hx[h], hy[h])
        rhat = np.array([hx[h], hy[h]]) / r
        that = np.array([-rhat[1], rhat[0]])
        n = setup.torus
        fast = []
        lit = []
        for a, b in slots:
            gs = g00[0] + a * u[0] + b * w[0]
            box = (np.sinc(gs @ that * m.word_um) * np.sinc(gs @ rhat * m.mark_um)) ** 2
            fast.append(P[h, b % n, a % n] * qc2 * box * (np.sinc(a / n) * np.sinc(b / n)) ** 2)
            lit.append(0 <= a < setup.nh and 0 <= b < setup.nv and P[h, b % n, a % n] > 0.5 * setup.view_power)
        fast, lit = np.array(fast), np.array(lit)
        row = {"cell": int(h), "lit_views": int(lit.sum())}
        if lit.any():
            row["lit_ratio_exact_over_fast"] = float(eta[lit].sum() / fast[lit].sum())
            row["dark_over_lit_exact"] = float(eta[~lit].sum() / eta[lit].sum())
            row["dark_over_lit_fast"] = float(fast[~lit].sum() / fast[lit].sum())
        else:
            row["dark_zone_eta_exact"] = float(eta.sum())
            row["dark_zone_eta_fast"] = float(fast.sum())
        rows.append(row)
        if verbose:
            print("  spot check", json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()}))
    return rows


def eye_grid(setup: Setup, nx=9, ny=8):
    xs = np.linspace(setup.eye0[0], setup.eye0[0] + (setup.nh - 1) * setup.view_dx, nx)
    ys = np.linspace(setup.eye0[1], setup.eye0[1] + (setup.nv - 1) * setup.view_dy, ny)
    return [(x, y) for y in ys for x in xs], nx, ny


def separation_score(setup: Setup, masks, lum_at_views):
    """For each design view seen from its own eye position, the best-matching intended view; mean miss in views."""
    M = masks.reshape(masks.shape[0], -1).astype(float)  # (H, V)
    M = (M - M.mean(0)) / (M.std(0) + 1e-9)
    Y = lum_at_views  # (V, H)
    Y = (Y - Y.mean(1, keepdims=True)) / (Y.std(1, keepdims=True) + 1e-12)
    corr = Y @ M / M.shape[0]  # (V seen, V intended)
    best = corr.argmax(1)
    v = np.arange(len(best))
    da = np.abs(best % setup.nh - v % setup.nh)
    db = np.abs(best // setup.nh - v // setup.nh)
    return {"mean_miss_columns": float(da.mean()), "mean_miss_rows": float(db.mean()),
            "exact_share": float((best == v).mean()), "within_one_share": float(((da <= 1) & (db <= 1)).mean()),
            "self_corr": float(np.mean(corr[v, v]))}


def contact_sheet(path: Path, tiles, nx, ny, n, labels, title):
    from PIL import Image, ImageDraw
    pad, top = 4, 22
    sheet = Image.new("RGB", (nx * (n + pad) + pad, ny * (n + pad + 12) + pad + top), (18, 18, 18))
    d = ImageDraw.Draw(sheet)
    d.text((pad, 4), title, fill=(230, 230, 230))
    for i, tile in enumerate(tiles):
        cx, cy = i % nx, i // nx
        x0, y0 = pad + cx * (n + pad), top + pad + cy * (n + pad + 12)
        sheet.paste(Image.fromarray(tile), (x0, y0 + 12))
        d.text((x0, y0), labels[i], fill=(170, 170, 170))
    sheet.save(path, optimize=True)


def run_sheet(setup: Setup, out: Path, lights=("green-led", "white"), tag="dvd", picks=8, verbose=True):
    """Plan the cross/frame scene, spot-check it word by word, render contact sheets and score them."""
    t0 = time.time()
    scene = Scene()
    hx, hy, n = scene.hogels(setup.cell_mm)
    masks = view_masks(setup, scene, hx, hy)
    lim = carrier_limits(setup, hx, hy)
    if verbose:
        print(f"[{tag}] {len(hx)} cells, {setup.nh}x{setup.nv} views, carriers |f_t|<={lim['ft_max']:.3f} "
              f"(limit {lim['nyquist_t']:.3f}), |f_r| {lim['fr_min']:.3f}-{lim['fr_max']:.3f} (limit {lim['nyquist_r']:.3f})")
    U, P, p_view = plan_cells(setup, masks, hx, hy)
    setup = replace(setup, view_power=p_view)
    k = masks.reshape(len(hx), -1).sum(1)
    zone = np.zeros((setup.torus, setup.torus), bool)
    zone[:setup.nv, :setup.nh] = True
    lit_power = (P[:, :setup.nv, :setup.nh] * masks).sum((1, 2))
    dark_power = (P[:, :setup.nv, :setup.nh] * ~masks).sum((1, 2))
    res = {"tag": tag, "cells": int(len(hx)), "views": [setup.nh, setup.nv], "limits": lim, "view_power": p_view,
           "lit_view_power_mean": float((lit_power[k > 0] / k[k > 0]).mean()),
           "dark_zone_over_lit_mean": float((dark_power[k > 0] / lit_power[k > 0]).mean()),
           "max_lit_views": int(k.max())}
    rng = np.random.default_rng(3)
    cand = np.concatenate([rng.choice(np.nonzero(k == kk)[0], 1) for kk in np.unique(k)[np.linspace(0, len(np.unique(k)) - 1, picks).astype(int)]])
    res["spot_check"] = spot_check(setup, hx, hy, U, P, cand, verbose)
    # background the fast model misses (harmonics, twin leftovers, uncontrolled words), per frequency sample
    nslots = (setup.nh + 2 * setup.guard) * (setup.nv + 2 * setup.guard)
    fl = []
    for row in res["spot_check"]:
        if "dark_zone_eta_exact" in row:
            fl.append(row["dark_zone_eta_exact"] / nslots)
        else:
            lit_n = row["lit_views"]
            lit_eta = row["lit_ratio_exact_over_fast"] * lit_n * p_view * controlled_share(setup.medium) ** 2
            fl.append(max(0.0, row["dark_over_lit_exact"] - row["dark_over_lit_fast"]) * lit_eta / (nslots - lit_n))
    setup = replace(setup, floor_eta=float(np.median(fl)))
    res["floor_eta_per_sample"] = setup.floor_eta
    if verbose:
        print(f"  background per frequency sample {setup.floor_eta:.2e} eta (uncontrolled words alone "
              f"{(1 - controlled_share(setup.medium)) * setup.medium.pitch_um * setup.medium.word_um / (setup.cell_mm * 1e3) ** 2 / ETA_UNIT:.2e})")
    # burner wander, checked word by word on one cell
    h = int(cand[-1])
    base = exact_cell(setup, float(hx[h]), float(hy[h]), U[h])
    lit = np.array([0 <= a < setup.nh and 0 <= b < setup.nv and masks[h, b, a] for a, b in base[0]])
    jit = [exact_cell(setup, float(hx[h]), float(hy[h]), U[h], setup.sigma_t_um, setup.sigma_r_um, sd, base[2])[1][lit].sum()
           for sd in range(3)]
    g00, u, w = cell_lattice(setup, hx[h:h + 1], hy[h:h + 1])
    rr = math.hypot(hx[h], hy[h])
    rhat = np.array([hx[h], hy[h]]) / rr
    that = np.array([-rhat[1], rhat[0]])
    pred = np.mean([jitter_factor((g00[0] + a * u[0] + b * w[0]) @ that, (g00[0] + a * u[0] + b * w[0]) @ rhat,
                                  setup.sigma_t_um, setup.sigma_r_um) for (a, b), l in zip(base[0], lit) if l])
    res["jitter_check"] = {"sigma_t": setup.sigma_t_um, "exact_share": float(np.mean(jit) / base[1][lit].sum()),
                           "formula_share": float(pred)}
    if verbose:
        print("  jitter check", res["jitter_check"])
    eyes, nx, ny = eye_grid(setup)
    view_eyes = [setup.eye(a, b) for b in range(setup.nv) for a in range(setup.nh)]
    out.mkdir(parents=True, exist_ok=True)
    intended = [scene.seen(hx, hy, ex, ey, setup.eye_mm).reshape(n, n) for ex, ey in eyes]
    labels = [f"{ex:+.0f},{ey:.0f}" for ex, ey in eyes]
    contact_sheet(out / f"{tag}-intended.png", [(np.stack([t] * 3, -1) * 255).astype(np.uint8) for t in intended],
                  nx, ny, n, labels, f"{setup.medium.name}: intended picture per head position (x, y mm at {setup.eye_mm:.0f} mm)")
    for lname in lights:
        rgb, lum, glare = fast_render(setup, hx, hy, P, eyes, lname)
        _, lum_v, _ = fast_render(setup, hx, hy, P, view_eyes, lname)
        sc = separation_score(setup, masks, lum_v)
        expo = np.percentile(rgb[..., :].max(-1)[lum > 0], 99.5) if (lum > 0).any() else 1
        tiles = [(np.clip(rgb[i].reshape(n, n, 3) / expo, 0, 1) ** (1 / 2.2) * 255).astype(np.uint8) for i in range(len(eyes))]
        contact_sheet(out / f"{tag}-{lname}.png", tiles, nx, ny, n, labels,
                      f"{setup.medium.name}, lamp {setup.lamp_mm:.0f} mm, {lname}: what one eye sees (sim)")
        on = lum_v.mean(1)
        lit_m = np.stack([masks[:, v // setup.nh, v % setup.nh] for v in range(len(view_eyes))])
        contrast = float(np.median([lum_v[v][lit_m[v]].mean() / max(1e-12, lum_v[v][~lit_m[v]].mean())
                                    for v in range(len(view_eyes)) if lit_m[v].any() and (~lit_m[v]).any()]))
        res[lname] = {"separation": sc, "mean_brightness_eta": float(on.mean()), "contrast_lit_over_dark": contrast,
                      "lit_cell_brightness_eta": float(np.mean([lum_v[v][masks[:, v // setup.nh, v % setup.nh]].mean()
                                                                 for v in range(len(view_eyes))]))}
        if verbose:
            print(f"  {lname}: miss rows {sc['mean_miss_rows']:.2f}, miss columns {sc['mean_miss_columns']:.2f} views; "
                  f"exact view {100 * sc['exact_share']:.0f} %, within one {100 * sc['within_one_share']:.0f} %; "
                  f"lit cell brightness {res[lname]['lit_cell_brightness_eta']:.4f} eta, contrast {contrast:.1f}:1")
    res["seconds"] = round(time.time() - t0, 1)
    (out / f"{tag}-result.json").write_text(json.dumps(res, indent=1))
    return res


# ───────────────────────── 5. Turn-to-turn error: how much is too much ─────────────────────────
# One cell sends its light to one row of eye positions. Turn n of the cell sits e[n] um off along the track.
# That gives turn n the phase 2 pi f_t e[n], so only the along-track part f_t of the grating feels it.

ROW_DF = 7.0 / 500.0 / 0.53  # f_r step between two rows of views: 7 mm of head movement at 500 mm, 530 nm


def drift(n_turns: int, cells: int, rng, sigma: float = 0.0, corr_turns: float = 0.0, walk: float = 0.0,
          slip: float = 0.0) -> np.ndarray:
    """Along-track error of every turn in um, shape (cells, n_turns).

    sigma: rms of a bounded error; corr_turns = 0 makes every turn independent, more makes neighbours alike.
    walk: rms step from one turn to the next that adds up without limit. slip: the same step on every turn.
    """
    white = rng.normal(size=(cells, n_turns))
    if corr_turns > 0:
        rho = math.exp(-1.0 / corr_turns)
        e = np.empty_like(white)
        e[:, 0] = white[:, 0]
        for n in range(1, n_turns):
            e[:, n] = rho * e[:, n - 1] + math.sqrt(1 - rho * rho) * white[:, n]
    else:
        e = white
    e = sigma * e
    if walk:
        e = e + np.cumsum(rng.normal(0.0, walk, (cells, n_turns)), axis=1)
    return e + slip * (np.arange(n_turns) - (n_turns - 1) / 2)


def row_shares(pitch_um: float, ft: float, cell_um: float = 200.0, cells: int = 200, seed: int = 0, **err) -> dict:
    """Where a cell's light goes across the rows once its turns are off by drift(**err).

    kept: light that still reaches its own row, against a cell without error. next: light that lands in one of the
    two neighbouring rows, against the same reference. Averaged over `cells` random cells.
    """
    n = max(2, round(cell_um / pitch_um))
    e = drift(n, cells, np.random.default_rng(seed), **err)
    m = 8 * n
    spec = (np.abs(np.fft.fft(np.exp(1j * TAU * ft * e), m, axis=1)) ** 2).mean(0) / (n * m)  # sums to 1
    ref = np.abs(np.fft.fft(np.ones(n), m)) ** 2 / (n * m)
    f = np.abs(np.fft.fftfreq(m, pitch_um))
    own, near = f <= ROW_DF / 2, (f > ROW_DF / 2) & (f <= 1.5 * ROW_DF)
    base = ref[own].sum()
    return {"kept": float(spec[own].sum() / base), "next": float(spec[near].sum() / 2 / base)}


def error_limit(pitch_um: float, ft: float, kind: str, kept: float = 0.5, **fixed) -> float:
    """Largest error (um) of one kind ("sigma", "walk" or "slip") that leaves this share of the light in its row."""
    lo, hi = 0.0, 20.0
    for _ in range(22):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if row_shares(pitch_um, ft, **{kind: mid}, **fixed)["kept"] >= kept else (lo, mid)
    return lo


def head_box_ft(medium: Medium, lamp_mm: float, half_x_mm: float, pic_half_mm: float = 10.0, lam_um: float = 0.53,
                y_mm=(31.0, 51.0), head_y=(0.0, 70.0)) -> dict:
    """Largest along-track frequency a head box needs, and the share of light one word per sample leaves there."""
    px, py = np.meshgrid(np.linspace(-pic_half_mm, pic_half_mm, 9), np.linspace(*y_mm, 9))
    r = np.hypot(px, py)
    ft = 0.0
    for ex in np.linspace(-half_x_mm, half_x_mm, 9):
        for ey in np.linspace(*head_y, 5):
            gx, gy = g_req(px, py, (0.0, 0.0, lamp_mm), ex, ey, 500.0, lam_um)
            ft = max(ft, float(np.abs((gx * -py + gy * px) / r).max()))
    return {"ft_max": ft, "of_nyquist": ft / medium.nyquist_t, "word_share": float(np.sinc(ft * medium.word_um) ** 2)}


def fan_ring(r_mm: float, clock_deg, eye_y_mm: float = 70.0, lamp_mm: float = 300.0, eye_mm: float = 500.0,
             lam_um: float = 0.53) -> tuple[np.ndarray, np.ndarray]:
    """(f_t, f_r) along a ring aimed at one eye position; clock_deg counts from 6 o'clock, where the eye leans over.

    Every part of the ring lights for the same eye, but f_t grows with the angle. So the brightness along the ring
    in one photo is the loss against f_t.
    """
    a = np.radians(np.asarray(clock_deg, float))
    px, py = r_mm * np.sin(a), r_mm * np.cos(a)
    gx, gy = g_req(px, py, (0.0, 0.0, lamp_mm), 0.0, eye_y_mm, eye_mm, lam_um)
    return gx * np.cos(a) - gy * np.sin(a), gx * np.sin(a) + gy * np.cos(a)


def turn_error_report(verbose: bool = True) -> dict:
    """Tables for docs/specs/full-parallax.md: error limits per medium, head box needs and the fan ring."""
    out = {"limits": [], "correlated": [], "head_box": [], "fan": []}
    for med in (DVD, BD):
        for ft in (0.03, 0.106, 0.18):
            row = {"medium": med.name, "ft": ft}
            for kind in ("sigma", "walk", "slip"):
                row[kind] = error_limit(med.pitch_um, ft, kind)
            out["limits"].append(row)
        for corr in (0, 10, 100, 1000):
            out["correlated"].append({"medium": med.name, "corr_turns": corr, "sigma": error_limit(
                med.pitch_um, 0.106, "sigma", corr_turns=corr)})
    for med, lamp in ((DVD, 300.0), (BD, 150.0)):
        for half in (28.0, 42.0, 60.0):
            out["head_box"].append({"medium": med.name, "half_x_mm": half, **head_box_ft(med, lamp, half)})
    for deg in (0, 10, 20, 30, 45, 60):
        ft, fr = (float(abs(v)) for v in fan_ring(54.0, deg))
        fti, fri = (float(abs(v)) for v in fan_ring(26.5, 180 - deg))
        word = float(np.sinc(ft * DVD.word_um) ** 2)
        out["fan"].append({"deg": deg, "ft": ft, "fr": fr, "inner_ft": fti, "inner_fr": fri, "word": word,
                           **{f"sigma_{sg}": word * float(jitter_factor(ft, fr, sg)) for sg in (0.3, 0.6, 1.0)},
                           "walk_0.3": word * row_shares(DVD.pitch_um, ft, walk=0.3)["kept"]})
    if verbose:
        for name, rows in out.items():
            print(f"-- {name}")
            for row in rows:
                print("  " + ", ".join(f"{k} {v:.3f}" if isinstance(v, float) else f"{k} {v}" for k, v in row.items()))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("what", choices=["validate", "direction", "lamp", "turns", "sheet", "all"])
    ap.add_argument("--medium", choices=list(MEDIA), default="dvd")
    ap.add_argument("--out", type=Path, default=Path("sim-out"))
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    report = {}
    if a.what in ("validate", "all"):
        print("== Track Alignment Test, word by word (DVD-R, measured AZO preset)")
        v = validate_track_alignment()
        print("word grid share vs 50 um ring:", {k: round(x, 2) for k, x in v.get("word_grid_share", {}).items()})
        f = v["sigma_fit"]
        for row in f["table"]:
            print(f"  sigma {row['sigma']:.1f} um: ring 9 {row['ring9']:.2f}, ring 3 {row['ring3']:.2f}, "
                  f"ring 6 {row['ring6']:.2f} -> {'consistent' if row['consistent'] else 'no'}")
        report["track_alignment"] = v
    if a.what in ("direction", "all"):
        print("== Direction Test predictions")
        report["direction_test"] = direction_test_predictions()
    if a.what in ("lamp", "all"):
        print("== Lamp height")
        report["lamp"] = lamp_table()
    if a.what in ("turns", "all"):
        print("== Turn-to-turn error")
        report["turns"] = turn_error_report()
    if a.what in ("sheet", "all"):
        media = ["dvd", "bd"] if a.what == "all" else [a.medium]
        for med in media:
            st = Setup() if med == "dvd" else Setup(medium=BD, lamp_mm=110.0, lamp_diam_mm=3.0)
            print(f"== Contact sheets, {st.medium.name}")
            report[f"sheet_{med}"] = run_sheet(st, a.out, tag=med)
    (a.out / f"report-{a.what}.json").write_text(json.dumps(report, indent=1, default=float))
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
