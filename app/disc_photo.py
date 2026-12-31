"""Check a burned flat picture with a photo: how far is it twisted, and which preset numbers would put it right.

A Blu-ray preset (inner radius, track pitch, sector count) says where on the disc each sector lands. When it is
slightly wrong every sector still lands on the right radius (the error is nanometres) but at the wrong angle, and that
angle depends on the radius: hub and rim turn against the middle. For a small error of the start radius `dr0` and of
the pitch `dp` the twist is

    twist(r) = 2*pi/p * ( -(r - r0)/r * dr0  -  dp/p * (r - r0)**2 / (2*r) )      = a + b/r + c*r

so two numbers (`b`, `c`) describe it, next to the rotation of the disc in the photo (`a`), which means nothing.

The steps, each its own function:
  find_disc       rim and hub ellipses in the photo -> homographies (disc mm -> photo px), best first
  coarse_match    rotation, mirroring and rough twist, from the photo unrolled around the hub, row by row
  refine          patches of the map are looked up in the straightened photo; one least-squares fit of the perspective
                  and the twist. Twist moves points along the ring only and the same for every angle, a wrong
                  perspective does not, so the two separate even when half of the disc is dark.
  check_photos    the patches of all photos in one fit: a twist value per radius, and the (b, c) curve
  correct_preset  (b, c) -> inner radius, pitch, outer radius, through the encoder's own track geometry

Angles are clockwise as the map preview (<name>-map.png) shows the disc, which is how the burned side looks. Nothing in
here saves a preset.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

import cv2
import numpy as np
from scipy.interpolate import CubicSpline
from scipy.optimize import least_squares

try:
    import bluray
except ImportError:
    from app import bluray

DISC_RADIUS_MM = 60.0
R_MIN_MM = 23.5
R_MAX_MM = 58.5
REFERENCE_MM = 40.0

# The unrolled disc (coarse search)
ROW_MM = 0.5
N_ROWS = int(round((R_MAX_MM - R_MIN_MM) / ROW_MM))
N_PHI = 720
MAX_TWIST_DEG = 60  # hub and rim against the middle, each way

# The straightened disc (patches)
PX_PER_MM = 8.0
PATCH_MM = 5.0
RING_MM = 2.5
MIN_NCC = 0.45
INLIER_MM = 0.35

MIN_PATCHES = 16
MIN_RINGS = 5
MIN_SPAN_MM = 15.0
MAX_CURVE_SIGMA_DEG = 0.7  # of the fitted twist at hub or rim against the middle
MAX_MODEL_RMS_DEG = 0.6


class PhotoError(ValueError):
    """The photo cannot be used; the message is for the user."""


# ───────────────────────── Finding the disc ─────────────────────────


@dataclass
class DiscView:
    """Where the disc is in a photo: `h` maps disc millimetres (x right, y down, hub at 0) to photo pixels."""

    h: np.ndarray
    score: float = 0.0


def homography_from_ellipse(ellipse: Sequence[Any], centre: Optional[Sequence[float]] = None) -> np.ndarray:
    """Disc mm -> photo px from the rim's ellipse (cv2's ((cx, cy), (width, height), angle)) and where the middle of the
    hub is seen. In perspective that is not the middle of the ellipse; of all the maps that take the disc to this
    ellipse, the hub picks one (up to the rotation, which nothing here can know)."""
    (cx, cy), (w, h), ang = ellipse
    t = math.radians(ang)
    rot = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    # rot * S * rot^T: no turn of its own, so "up" on the disc stays about up in the photo
    a2 = rot @ np.diag([w / 2.0, h / 2.0]) @ rot.T
    a = np.eye(3)
    a[:2, :2] = a2
    a[:2, 2] = (cx, cy)
    boost = np.eye(3)
    if centre is not None:
        v = np.linalg.solve(a2, np.asarray(centre, dtype=float) - (cx, cy))
        n2 = float(v @ v)
        if n2 >= 0.5:
            raise PhotoError("The hub is too far from the middle of the rim: check the points.")
        if n2 > 1e-12:
            g = 1.0 / math.sqrt(1.0 - n2)
            boost[:2, :2] = np.eye(2) + (g - 1.0) * np.outer(v, v) / n2
            boost[:2, 2] = g * v
            boost[2, :2] = g * v
            boost[2, 2] = g
    out = a @ boost @ np.diag([1 / DISC_RADIUS_MM, 1 / DISC_RADIUS_MM, 1.0])
    return out / out[2, 2]


def views_from_points(photo: np.ndarray, rim: Sequence[Sequence[float]],
                      hub: Optional[Sequence[float]] = None) -> list[DiscView]:
    """The manual hint: five or more points on the disc's outer edge, and if known the middle of the hole. Points are
    clicked by hand, so the outline is also pulled onto the edge next to it. Without the middle, a few places for it
    around the middle of the ellipse: the picture decides."""
    pts = np.asarray(rim, dtype=np.float32).reshape(-1, 2)
    if len(pts) < 5:
        raise PhotoError("Give at least 5 points on the rim of the disc.")
    ell = cv2.fitEllipseDirect(pts)
    if not all(math.isfinite(v) for v in (*ell[0], *ell[1])) or min(ell[1]) < 20:
        raise PhotoError("The rim points do not lie on an ellipse.")
    small, scale = _shrink(photo)
    shrunk = tuple(tuple(v * scale for v in pair) for pair in ell[:2]) + (ell[2],)
    near, _, whole = _Edges(_grey(small).astype(np.uint8)).polish(shrunk, (14.0, 8.0, 5.0, 3.0, 2.0))
    ells = [ell]
    if whole >= 0.15:
        ells.insert(0, tuple(tuple(v / scale for v in pair) for pair in near[:2]) + (near[2],))
    views = []
    for e in ells:
        (cx, cy), (w, h), _ = e
        off = 0.04 * math.sqrt(w * h)
        mids = [hub] if hub is not None else [(cx, cy)] + [
            (cx + off * math.cos(a), cy + off * math.sin(a)) for a in np.arange(6) * math.pi / 3]
        views += [DiscView(homography_from_ellipse(e, m), 1.0) for m in mids]
    return views


def _shrink(photo: np.ndarray) -> tuple[np.ndarray, float]:
    scale = min(1.0, 1000.0 / max(photo.shape[:2]))
    return (cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else photo), scale


def _ellipse_points(ell: Sequence[Any], n: int = 360) -> tuple[np.ndarray, np.ndarray]:
    (cx, cy), (w, h), ang = ell
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    x, y = w / 2 * np.cos(t), h / 2 * np.sin(t)
    nx, ny = np.cos(t) / (w / 2), np.sin(t) / (h / 2)
    pts = np.stack([cx + c * x - s * y, cy + s * x + c * y], 1)
    nrm = np.stack([c * nx - s * ny, s * nx + c * ny], 1)
    return pts, nrm / np.linalg.norm(nrm, axis=1, keepdims=True)


class _Edges:
    """Edge pixels of a (small) photo with their directions, and the ellipses they support."""

    def __init__(self, grey: np.ndarray) -> None:
        g = cv2.GaussianBlur(grey, (0, 0), 1.2)
        gx, gy = cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)
        mag = np.hypot(gx, gy)
        hi = float(np.clip(np.percentile(mag, 92), 20, 160))
        self.map = cv2.Canny(gx.astype(np.int16), gy.astype(np.int16), hi * 0.4, hi, L2gradient=True)
        self.h, self.w = grey.shape
        self.nx, self.ny = gx / (mag + 1e-6), gy / (mag + 1e-6)
        self.yx = np.argwhere(self.map > 0)
        _, self.lab = cv2.distanceTransformWithLabels(255 - self.map, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
        self.at = np.zeros((int(self.lab.max()) + 1, 2), np.int32)
        self.at[self.lab[self.map > 0]] = self.yx

    def near(self, ell: Sequence[Any], tol: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """For points around the ellipse: in the frame, backed by an edge along it, and that edge's place."""
        pts, nrm = _ellipse_points(ell)
        xi, yi = np.rint(pts[:, 0]).astype(int), np.rint(pts[:, 1]).astype(int)
        inside = (xi >= 2) & (yi >= 2) & (xi < self.w - 2) & (yi < self.h - 2)
        x, y = np.clip(xi, 0, self.w - 1), np.clip(yi, 0, self.h - 1)
        e = self.at[self.lab[y, x]]
        dist = np.hypot(e[:, 1] - pts[:, 0], e[:, 0] - pts[:, 1])
        along = np.abs(self.nx[e[:, 0], e[:, 1]] * nrm[:, 0] + self.ny[e[:, 0], e[:, 1]] * nrm[:, 1])
        return inside, inside & (dist <= tol) & (along > 0.93), e[:, ::-1].astype(np.float32)

    def polish(self, ell: Any, tols: Sequence[float] = (6.0, 4.0, 2.5, 2.0)) -> tuple[Any, float, float]:
        """Fit again to the edges along the ellipse. Returns it with the share of the visible and of the whole
        outline that has an edge."""
        for tol in tols:
            _, ok, e = self.near(ell, tol)
            if ok.sum() < 40:
                return ell, 0.0, 0.0
            new = cv2.fitEllipseDirect(e[ok])
            if not _sane(new, self.w, self.h):
                return ell, 0.0, 0.0
            ell = new
        inside, ok, _ = self.near(ell, 1.8)
        return ell, float(ok.sum()) / max(1, int(inside.sum())), float(ok.mean())


def _sane(ell: Sequence[Any], w: int, h: int) -> bool:
    (cx, cy), (a, b), _ = ell
    if not all(math.isfinite(v) for v in (cx, cy, a, b)):
        return False
    size = max(w, h)
    return min(a, b) > 0.02 * size and max(a, b) < 3 * size and min(a, b) > 0.35 * max(a, b) \
        and -0.5 * w < cx < 1.5 * w and -0.5 * h < cy < 1.5 * h


def _ellipse_candidates(edges: _Edges) -> list[tuple[Any, float, float]]:
    contours, _ = cv2.findContours(edges.map, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    pieces: list[np.ndarray] = []
    for c in sorted(contours, key=len, reverse=True)[:150]:
        pts = c[:, 0, :].astype(np.float32)
        if len(pts) < 40:
            break
        pieces.append(pts)
        for size in (len(pts) // 2, len(pts) // 4):
            if size >= 60:
                pieces += [pts[i:i + size] for i in range(0, len(pts) - size + 1, size // 2)]
    found: list[tuple[Any, float, float]] = []
    for pts in pieces:
        ell = cv2.fitEllipseDirect(pts[:: max(1, len(pts) // 200)].copy())
        if not _sane(ell, edges.w, edges.h) or edges.near(ell, 3.0)[1].sum() < 40:
            continue
        ell, seen, whole = edges.polish(ell)
        if whole < 0.15 or seen < 0.3:
            continue
        for i, (o, oseen, owhole) in enumerate(found):
            if abs(o[0][0] - ell[0][0]) + abs(o[0][1] - ell[0][1]) < 6 and abs(max(o[1]) - max(ell[1])) < 6 \
                    and abs(min(o[1]) - min(ell[1])) < 6:
                if whole > owhole:
                    found[i] = (ell, seen, whole)
                break
        else:
            found.append((ell, seen, whole))
    return found


def _around_hub(edges: _Edges, hub: Any) -> list[Any]:
    """Large ellipses around a small one, when the rim itself is broken up (cut off by the frame, a hand, glare). The rim
    is seen from the same side as the hub, so in coordinates where the hub's ellipse is a circle the rim nearly is one
    too, with its middle a little off: vote for middle and radius."""
    (cx, cy), (w, h), ang = hub
    t = math.radians(ang)
    rot = np.array([[math.cos(t), math.sin(t)], [-math.sin(t), math.cos(t)]])
    to = np.diag([2.0 / w, 2.0 / h]) @ rot
    e = edges.yx[:, ::-1]
    p = (e - (cx, cy)) @ to.T
    # normals go with the inverse transpose
    nrm = np.stack([edges.nx[e[:, 1], e[:, 0]], edges.ny[e[:, 1], e[:, 0]]], 1) @ np.linalg.inv(to)
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-9
    rad = np.hypot(p[:, 0], p[:, 1])
    keep = (rad > 2.0) & (rad < 9.5) & (np.abs((p * nrm).sum(1)) > 0.93 * rad)
    p, nrm = p[keep], nrm[keep]
    if len(p) < 40:
        return []
    votes = []
    step = 0.04
    for sx in np.arange(-0.8, 0.81, 0.08):
        for sy in np.arange(-0.8, 0.81, 0.08):
            d = p - (sx, sy)
            q = np.hypot(d[:, 0], d[:, 1])
            ok = (np.abs((d * nrm).sum(1)) > 0.985 * q) & (q < 9.4)
            count = np.bincount((q[ok] / step).astype(int), minlength=240)[:240]
            count = count[:-1] + count[1:]
            for k in np.argsort(count)[-4:]:
                votes.append((int(count[k]), sx, sy, (k + 1) * step))
    votes.sort(reverse=True)
    out: list[Any] = []
    taken: list[tuple[float, float, float]] = []
    for _, sx, sy, q in votes:
        if any(abs(q - o[2]) < 0.2 and math.hypot(sx - o[0], sy - o[1]) < 0.3 for o in taken):
            continue
        taken.append((sx, sy, q))
        mid = np.linalg.solve(to, np.array([sx, sy])) + (cx, cy)
        out.append(((float(mid[0]), float(mid[1])), (w * q, h * q), ang))
        if len(out) == 8:
            break
    return out


def find_disc(photo: np.ndarray, limit: int = 6) -> list[DiscView]:
    """Possible places of the disc, best first. The rim is the largest well-drawn ellipse that has others around the
    same middle (hole, hub, edge of the recorded area); which one is right is for the picture to decide."""
    small, scale = _shrink(photo)
    views: list[DiscView] = []
    grey = _grey(small).astype(np.uint8)
    cands: list[tuple[Any, float, float]] = []
    for edges in (_Edges(grey), _Edges(cv2.createCLAHE(3.0, (8, 8)).apply(grey))):
        found = _ellipse_candidates(edges)
        cands += found
        hubs = [c for c in found if c[1] * c[2] > 0.5 and max(c[0][1]) < 0.4 * max(small.shape[:2])]
        for hub, _, _ in sorted(hubs, key=lambda c: -c[1] * c[2])[:3]:
            for ell in _around_hub(edges, hub):
                ell, seen, whole = edges.polish(ell)
                if whole >= 0.15 and seen >= 0.25:
                    cands.append((ell, seen, whole))
    back = np.diag([1 / scale, 1 / scale, 1.0])
    for ell, seen, whole in cands:
        size = math.sqrt(ell[1][0] * ell[1][1])
        if size < 0.25 * max(small.shape[:2]):
            continue
        hubs = []
        for o, oseen, owhole in cands:
            ratio = math.sqrt(o[1][0] * o[1][1]) / size
            off = math.hypot(o[0][0] - ell[0][0], o[0][1] - ell[0][1])
            if 0.1 < ratio < 0.45 and off < 0.1 * size:
                hubs.append((owhole * oseen, ratio, o))
        base = whole * seen * math.sqrt(size / max(small.shape[:2]))
        if hubs:
            _, ratio, hub = max(hubs, key=lambda x: x[0])
            # the ellipse of a small circle is centred a little off its own middle: by ratio^2 of the rim's offset
            c, e = np.array(hub[0]), np.array(ell[0])
            centre = c + (c - e) * ratio * ratio
            views.append(DiscView(back @ homography_from_ellipse(ell, centre), base * (1 + min(3, len(hubs)) * 0.5)))
        else:
            views.append(DiscView(back @ homography_from_ellipse(ell), base * 0.5))
    views.sort(key=lambda v: -v.score)
    out: list[DiscView] = []
    probe = np.array([0.0, 60, 0, -60, 0]), np.array([0.0, 0, 60, 0, -60])
    for v in views:
        at = np.stack(_project(v.h, *probe))
        if all(np.abs(at - np.stack(_project(o.h, *probe))).max() > 0.008 * max(photo.shape[:2]) for o in out):
            out.append(v)
    return out[:limit]


# ───────────────────────── Pictures to compare ─────────────────────────


def _project(h: np.ndarray, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    w = h[2, 0] * x + h[2, 1] * y + h[2, 2]
    return (h[0, 0] * x + h[0, 1] * y + h[0, 2]) / w, (h[1, 0] * x + h[1, 1] * y + h[1, 2]) / w


def _grey(img: np.ndarray) -> np.ndarray:
    """The brightest channel: the lines are one pure colour each, a different one across the disc."""
    return (cv2.max(cv2.max(img[..., 0], img[..., 1]), img[..., 2]) if img.ndim == 3 else img).astype(np.float32)


def _local_contrast(img: np.ndarray, seen: np.ndarray, sigma: float, floor: float) -> np.ndarray:
    """Lines against their surroundings at equal strength everywhere, 0 where the photo does not reach."""
    m = seen.astype(np.float32)
    n = cv2.GaussianBlur(m, (0, 0), sigma) + 1e-3
    d = (img - cv2.GaussianBlur(img * m, (0, 0), sigma) / n) * m
    dev = np.sqrt(cv2.GaussianBlur(d * d, (0, 0), sigma) / n)
    return np.clip(d / (dev + floor), -3, 3) * m


@dataclass
class Photo:
    """A photo scaled so that about PX_PER_MM pixels cover a millimetre of the disc (`h` follows)."""

    img: np.ndarray
    h: np.ndarray

    @classmethod
    def of(cls, photo: np.ndarray, h: np.ndarray) -> "Photo":
        cx, cy = _project(h, np.array([0.0, 40, 0, -40, 0]), np.array([0.0, 0, 40, 0, -40]))
        per_mm = float(np.max(np.hypot(cx[1:] - cx[0], cy[1:] - cy[0]))) / 40
        img = _grey(photo)
        if per_mm > PX_PER_MM * 1.3:
            f = PX_PER_MM / per_mm
            out = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
            fx, fy = out.shape[1] / img.shape[1], out.shape[0] / img.shape[0]
            # pixel centres: x' + 0.5 = f * (x + 0.5)
            h = np.array([[fx, 0, fx / 2 - 0.5], [0, fy, fy / 2 - 0.5], [0, 0, 1]]) @ h
            img = out
        return cls(img, h)

    def sample(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        u, v = _project(self.h, x, y)
        seen = (u > 1) & (v > 1) & (u < self.img.shape[1] - 2) & (v < self.img.shape[0] - 2)
        out = cv2.remap(self.img, u.astype(np.float32), v.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        return out, seen


def map_photo(map_img: np.ndarray) -> Photo:
    """The intended map as if it were a perfect photo: the preview shows the whole 120 mm disc, edge to edge."""
    hpx, wpx = map_img.shape[:2]
    if abs(hpx - wpx) > 2 or wpx < 200:
        raise PhotoError("The map must be the square layout picture of the disc (<name>-map.png).")
    f = wpx / (2 * DISC_RADIUS_MM)
    return Photo(_grey(map_img), np.array([[f, 0, wpx / 2 - 0.5], [0, f, wpx / 2 - 0.5], [0, 0, 1.0]]))


def _unrolled(p: Photo) -> tuple[np.ndarray, np.ndarray]:
    """Rows of equal radius, columns of equal angle."""
    r = R_MIN_MM + (np.arange(N_ROWS * 2) + 0.5) * ROW_MM / 2
    t = np.arange(N_PHI * 2) * (np.pi / N_PHI)
    rr, tt = np.meshgrid(r, t, indexing="ij")
    img, seen = p.sample(rr * np.sin(tt), -rr * np.cos(tt))
    pad = 60  # the angle wraps around
    wide = _local_contrast(np.pad(img, ((0, 0), (pad, pad)), "wrap"), np.pad(seen, ((0, 0), (pad, pad)), "wrap"), 8.0, 6.0)
    f = cv2.GaussianBlur(wide, (0, 0), 1.2)
    f = f - cv2.GaussianBlur(f, (0, 0), sigmaX=20, sigmaY=0.01)  # rings (hidden data) say nothing about the angle
    f = f[:, pad:-pad]
    f = cv2.resize(f, (N_PHI, N_ROWS), interpolation=cv2.INTER_AREA)
    s = cv2.resize(seen.astype(np.float32), (N_PHI, N_ROWS), interpolation=cv2.INTER_AREA)
    return f * (s > 0.99), (s > 0.99).astype(np.float32)


def row_radii() -> np.ndarray:
    return R_MIN_MM + (np.arange(N_ROWS) + 0.5) * ROW_MM


# ───────────────────────── Coarse: rotation, mirror, rough twist ─────────────────────────


@dataclass
class Coarse:
    curve: np.ndarray  # a, b, c of the twist in radians: a + b/r + c*r
    z: float  # how far the best match stands out
    mirrored: bool


def _curve(abc: np.ndarray, r: Any) -> Any:
    return abc[0] + abc[1] / r + abc[2] * r


def _curve_through(hub_deg: float, rim_deg: float, at_mid_deg: float) -> np.ndarray:
    """The twist curve with these values at the inner edge and the rim, against REFERENCE_MM."""
    r = np.array([REFERENCE_MM, R_MIN_MM, R_MAX_MM])
    m = np.stack([np.ones(3), 1 / r, r], 1)
    return np.linalg.solve(m, np.radians([at_mid_deg, at_mid_deg + hub_deg, at_mid_deg + rim_deg]))


def _row_correlation(m: np.ndarray, p: np.ndarray, seen: np.ndarray) -> np.ndarray:
    """Per row: how well the map turned clockwise by each angle fits the photo."""
    fm, fp = np.fft.rfft(m, axis=1), np.fft.rfft(p, axis=1)
    fs, fm2 = np.fft.rfft(seen, axis=1), np.fft.rfft(m * m, axis=1)
    cc = np.fft.irfft(fp * np.conj(fm), N_PHI, axis=1)
    em = np.maximum(np.fft.irfft(fs * np.conj(fm2), N_PHI, axis=1), 0)
    ep = (p * p).sum(axis=1, keepdims=True)
    out = cc / (np.sqrt(em * ep) + 0.02 * N_PHI)
    # a row counts by how much of it is in the photo
    return (out * np.sqrt(seen.mean(axis=1, keepdims=True))).astype(np.float32)


def _search(cc: np.ndarray, hubs: np.ndarray, rims: np.ndarray) -> tuple[float, np.ndarray, float]:
    """The best (hub, rim, middle) twist in degrees: for every pair of hub and rim, each row is shifted by its own angle and
    the rows are added. Done on the Fourier side, where a shift is a factor and the sums are matrix products."""
    r = row_radii()
    # the curve is linear in its values at hub and rim
    per_hub, per_rim = (_curve(_curve_through(*e, 0.0), r) for e in ((1.0, 0.0), (0.0, 1.0)))
    f = np.fft.rfft(cc, axis=1)[:, :N_PHI // 4].T.astype(np.complex64)  # finer than that is only noise after the blur
    w = np.arange(f.shape[0])[:, None, None]
    left = np.exp(1j * w * hubs[None, :, None] * per_hub).astype(np.complex64)
    right = np.exp(1j * w * per_rim[None, :, None] * rims).astype(np.complex64)
    sums = np.fft.irfft((left * f[:, None, :]) @ right, N_PHI, axis=0)
    j, h, k = np.unravel_index(int(sums.argmax()), sums.shape)
    return float(sums[j, h, k]), np.array([hubs[h], rims[k], j * 360.0 / N_PHI]), float(np.median(sums.std(axis=0)))


def coarse_match(m: np.ndarray, p: np.ndarray, seen: np.ndarray) -> Coarse:
    """The best rotation and twist of the unrolled map over the unrolled photo, as it is and mirrored."""
    found = []
    for mirrored in (False, True):
        q, s = (np.roll(p[:, ::-1], 1, axis=1), np.roll(seen[:, ::-1], 1, axis=1)) if mirrored else (p, seen)
        cc = cv2.blur(np.pad(_row_correlation(m, q, s), ((0, 0), (4, 4)), "wrap"), (3, 1))[:, 4:-4]
        grid = np.arange(-MAX_TWIST_DEG, MAX_TWIST_DEG + 1, 3.0)
        top, at, dev = _search(cc, grid, grid)
        fine = np.arange(-3, 3.1, 0.5)
        top, at, _ = _search(cc, at[0] + fine, at[1] + fine)
        found.append(Coarse(_curve_through(*at), top / max(dev, 1e-6), mirrored))
    return max(found, key=lambda c: c.z)


# ───────────────────────── Fine: patches ─────────────────────────


@dataclass
class Patches:
    """Where pieces of the map were found on the disc (unit mm, straightened with `h`)."""

    want: np.ndarray  # n x 2: on the map
    got: np.ndarray  # n x 2: on the disc in the photo
    ncc: np.ndarray
    tried: int


@dataclass
class Fit:
    """One least-squares fit over the patches of one or more photos."""

    curve: np.ndarray  # b, c (rad*mm, rad/mm)
    cov: np.ndarray  # of b, c
    nodes: np.ndarray  # radii of the free twist values
    twist: np.ndarray  # rad at the nodes, against REFERENCE_MM
    sigma: np.ndarray
    support: np.ndarray  # inlier patches near each node
    warps: list[np.ndarray]  # per photo: 3x3 correction, disc mm -> disc mm
    inliers: list[np.ndarray]
    rms_mm: float


NODES = np.arange(R_MIN_MM + 0.5, R_MAX_MM, RING_MM)


def _look_up(m_lin: np.ndarray, photo: Photo, abc: np.ndarray, reach_mm: float) -> Patches:
    """Straighten the photo with the current perspective and twist, and find the map's patches in it."""
    n = int(2 * DISC_RADIUS_MM * PX_PER_MM)
    ax = (np.arange(n) + 0.5) / PX_PER_MM - DISC_RADIUS_MM
    x, y = np.meshgrid(ax, ax)
    r, t = np.hypot(x, y), np.arctan2(x, -y)
    tt = t + _curve(abc, np.maximum(r, 10.0))
    img, seen = photo.sample(r * np.sin(tt), -r * np.cos(tt))
    ring = (r > R_MIN_MM - 1) & (r < R_MAX_MM + 0.4)
    p_lin = cv2.GaussianBlur(_local_contrast(img, seen & ring, 1.5 * PX_PER_MM, 4.0), (0, 0), 1.0)
    half, reach = int(PATCH_MM * PX_PER_MM / 2), int(round(reach_mm * PX_PER_MM))
    want, got, score = [], [], []
    tried = 0
    ok = seen & ring
    for rad in np.arange(R_MIN_MM + 1.5, R_MAX_MM - 0.9, RING_MM):
        count = max(8, int(2 * math.pi * rad / (PATCH_MM * 0.8)))
        for k in range(count):
            a = 2 * math.pi * (k + 0.5) / count
            cx = int(round((rad * math.sin(a) + DISC_RADIUS_MM) * PX_PER_MM - 0.5))
            cy = int(round((-rad * math.cos(a) + DISC_RADIUS_MM) * PX_PER_MM - 0.5))
            big = half + reach
            if min(cx, cy) < big or max(cx, cy) >= n - big:
                continue
            if ok[cy - half:cy + half + 1, cx - half:cx + half + 1].mean() < 0.7:
                continue
            tpl = m_lin[cy - half:cy + half + 1, cx - half:cx + half + 1]
            if tpl.std() < 0.25:
                continue
            tried += 1
            res = cv2.matchTemplate(p_lin[cy - big:cy + big + 1, cx - big:cx + big + 1], tpl, cv2.TM_CCOEFF_NORMED)
            j, i = np.unravel_index(int(res.argmax()), res.shape)
            top = float(res[j, i])
            if top < MIN_NCC or i in (0, res.shape[1] - 1) or j in (0, res.shape[0] - 1):
                continue
            # another peak as good elsewhere: a repeating pattern, no answer
            rest = res.copy()
            g = int(0.8 * PX_PER_MM)
            rest[max(0, j - g):j + g + 1, max(0, i - g):i + g + 1] = -1
            if rest.max() > 0.85 * top:
                continue
            dx = _peak(res[j, i - 1], top, res[j, i + 1])
            dy = _peak(res[j - 1, i], top, res[j + 1, i])
            wx, wy = ax[cx], ax[cy]
            gx, gy = wx + (i - reach + dx) / PX_PER_MM, wy + (j - reach + dy) / PX_PER_MM
            gr, gt = math.hypot(gx, gy), math.atan2(gx, -gy)
            gt += float(_curve(abc, gr))
            want.append((wx, wy))
            got.append((gr * math.sin(gt), -gr * math.cos(gt)))
            score.append(top)
    return Patches(np.array(want).reshape(-1, 2), np.array(got).reshape(-1, 2), np.array(score), tried)


def _peak(a: float, b: float, c: float) -> float:
    d = a - 2 * b + c
    return 0.0 if d >= 0 else float(np.clip(0.5 * (a - c) / d, -0.5, 0.5))


def _node_basis(r: np.ndarray) -> np.ndarray:
    return CubicSpline(NODES, np.eye(len(NODES)), bc_type="natural")(np.clip(r, NODES[0] - 1, NODES[-1] + 1))


def _solve(sets: list[Patches], abcs: list[np.ndarray], free_nodes: bool) -> tuple[Any, ...]:
    """Per photo an 8-number change of the perspective (its turn is the disc's rotation), and the shared twist: b/r + c*r,
    with `free_nodes` also a free value per radius on top (held loosely to 0, so that radii without data stay on the curve)."""
    n = len(sets)
    r = [np.hypot(*s.want.T) for s in sets]
    t = [np.arctan2(s.want[:, 0], -s.want[:, 1]) for s in sets]
    basis = [_node_basis(x) for x in r]
    k = len(NODES) if free_nodes else 0
    prior = math.radians(3.0)
    noise = 0.12  # mm, one patch
    scale = np.array([1 / REFERENCE_MM, REFERENCE_MM])
    turn = [float(_curve(a, REFERENCE_MM)) for a in abcs]

    def model(p: np.ndarray, i: int) -> np.ndarray:
        d = p[8 * i:8 * i + 8]
        b, c = p[8 * n:8 * n + 2] / scale
        tw = turn[i] + b * (1 / r[i] - 1 / REFERENCE_MM) + c * (r[i] - REFERENCE_MM)
        if k:
            tw = tw + basis[i] @ p[8 * n + 2:]
        x, y = r[i] * np.sin(t[i] + tw), -r[i] * np.cos(t[i] + tw)
        gx, gy = sets[i].got.T / DISC_RADIUS_MM
        w = 1 + d[6] * gx + d[7] * gy
        ex = ((1 + d[0]) * gx + d[1] * gy + d[2]) / w * DISC_RADIUS_MM - x
        ey = (d[3] * gx + (1 + d[4]) * gy + d[5]) / w * DISC_RADIUS_MM - y
        return np.stack([ex, ey], 1)

    def resid(p: np.ndarray) -> np.ndarray:
        out = [np.concatenate([model(p, i).ravel() / noise for i in range(n)])]
        if k:
            out.append(p[8 * n + 2:] / prior)
        return np.concatenate(out)

    p0 = np.zeros(8 * n + 2 + k)
    p0[8 * n:8 * n + 2] = abcs[0][1:] * scale
    sol = least_squares(resid, p0, loss="cauchy", f_scale=1.5, x_scale="jac", max_nfev=60)
    inl = [np.hypot(*model(sol.x, i).T) < INLIER_MM for i in range(n)]
    # covariance from the inliers alone, at their own scatter
    j = least_squares(resid, sol.x, max_nfev=1).jac
    keep = np.concatenate([np.repeat(np.concatenate(inl), 2), np.ones(k, bool)])
    e = np.concatenate([model(sol.x, i)[inl[i]].ravel() for i in range(n)])
    rms = float(np.sqrt(np.mean(e * e))) if len(e) else 1.0
    s2 = max(rms / noise, 0.3) ** 2 * len(e) / max(1, len(e) - 8 * n - 2)
    cov = np.linalg.pinv(j[keep].T @ j[keep]) * s2
    warps = []
    norm = np.diag([1 / DISC_RADIUS_MM, 1 / DISC_RADIUS_MM, 1.0])
    for i in range(n):
        d = sol.x[8 * i:8 * i + 8]
        warps.append(np.linalg.inv(norm) @ np.array([[1 + d[0], d[1], d[2]], [d[3], 1 + d[4], d[5]], [d[6], d[7], 1]]) @ norm)
    return sol.x[8 * n:], cov[8 * n:, 8 * n:], warps, inl, rms, scale


def fit_patches(sets: list[Patches], abcs: list[np.ndarray], per_radius: bool = True) -> Fit:
    """The twist from the patches of all photos: the two-number curve, and (`per_radius`) freely per radius."""
    x, cov, warps, inl, rms, scale = _solve(sets, abcs, False)
    if not per_radius:
        none = np.zeros(0)
        return Fit(x[:2] / scale, cov[:2, :2] / np.outer(scale, scale), none, none, none, none, warps, inl, rms)
    fx, fcov, *_ = _solve(sets, abcs, True)
    basis = _node_basis(NODES) - _node_basis(np.array([REFERENCE_MM]))
    lin = np.stack([(1 / NODES - 1 / REFERENCE_MM) / scale[0], (NODES - REFERENCE_MM) / scale[1]], 1)
    m = np.concatenate([lin, basis], 1)
    radii = np.concatenate([np.hypot(*s.want.T)[i] for s, i in zip(sets, inl)])
    support = np.array([(np.abs(radii - q) <= RING_MM / 2 + 1e-6).sum() for q in NODES])
    return Fit(x[:2] / scale, cov[:2, :2] / np.outer(scale, scale), NODES, m @ fx,
               np.sqrt(np.maximum(np.einsum("ij,jk,ik->i", m, fcov, m), 0)), support, warps, inl, rms)


@dataclass
class PhotoMatch:
    """One photo laid over the map."""

    name: str
    photo: Photo
    abc: np.ndarray
    mirrored: bool
    z: float
    patches: Patches
    fit: Optional[Fit] = None
    note: str = ""

    @property
    def matched(self) -> int:
        return int(self.fit.inliers[0].sum()) if self.fit else 0

    @property
    def good(self) -> bool:
        # another picture also gives a few patches by chance, but they do not agree with each other
        return self.fit is not None and self.matched >= MIN_PATCHES and self.matched >= 0.6 * len(self.patches.ncc)


def _map_features(m: Photo) -> np.ndarray:
    n = int(2 * DISC_RADIUS_MM * PX_PER_MM)
    ax = (np.arange(n) + 0.5) / PX_PER_MM - DISC_RADIUS_MM
    x, y = np.meshgrid(ax, ax)
    r = np.hypot(x, y)
    img, seen = m.sample(x, y)
    ring = (r > R_MIN_MM - 1) & (r < R_MAX_MM + 0.4)
    return cv2.GaussianBlur(_local_contrast(img, seen & ring, 1.5 * PX_PER_MM, 4.0), (0, 0), 1.0)


def refine(m_lin: np.ndarray, photo: Photo, coarse: Coarse, name: str = "") -> PhotoMatch:
    """Look up patches and fit, again and again with a smaller reach."""
    if coarse.mirrored:
        photo = Photo(photo.img, photo.h @ np.diag([-1.0, 1.0, 1.0]))
    out = PhotoMatch(name, photo, coarse.curve, coarse.mirrored, coarse.z, Patches(np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0), 0))
    for reach in (3.0, 2.0, 1.5, 1.2, 1.2):
        got = _look_up(m_lin, out.photo, out.abc, reach)
        out.patches = got
        out.fit = None
        if len(got.ncc) < MIN_PATCHES // 2 + 4:
            return out
        fit = fit_patches([got], [out.abc], per_radius=False)
        out.fit = fit
        last = out.photo, out.abc
        warp = fit.warps[0]
        out.photo = Photo(out.photo.img, out.photo.h @ np.linalg.inv(warp))
        b, c = fit.curve
        turn = float(_curve(out.abc, REFERENCE_MM))
        out.abc = np.array([turn - b / REFERENCE_MM - c * REFERENCE_MM, b, c])
    out.photo, out.abc = last  # the patches belong to the perspective they were found with
    return out


@dataclass
class MapPicture:
    """The intended map, prepared once for all photos."""

    rows: np.ndarray
    lines: np.ndarray

    @classmethod
    def of(cls, map_img: np.ndarray) -> "MapPicture":
        m = map_photo(map_img)
        lines = _map_features(m)
        if lines.std() < 0.05:
            raise PhotoError("There is no picture on this map.")
        return cls(_unrolled(m)[0], lines)


def match_photo(photo: np.ndarray, target: MapPicture, name: str = "", rim: Optional[Sequence[Sequence[float]]] = None,
                hub: Optional[Sequence[float]] = None) -> PhotoMatch:
    """Find the disc in one photo (or take the points on its rim) and lay it over the map."""
    grey = _grey(photo)
    nothing = PhotoMatch(name, Photo(grey, np.eye(3)), np.zeros(3), False, 0.0,
                         Patches(np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0), 0))
    views = views_from_points(photo, rim, hub) if rim is not None else find_disc(photo)
    starts = []
    for v in views:
        p = Photo.of(grey, v.h)
        rows, seen = _unrolled(p)
        if seen.mean() >= 0.1:
            starts.append((coarse_match(target.rows, rows, seen), p))
    if not starts:
        nothing.note = "no disc found: give points on its rim"
        return nothing
    starts.sort(key=lambda s: -s[0].z)
    tries = []
    for c, p in starts[:3]:
        tries.append(refine(target.lines, p, c, name))
        if tries[-1].good and tries[-1].matched >= 0.95 * len(tries[-1].patches.ncc):
            break  # a fit stuck on a wrong perspective leaves far more patches over
    best = max(tries, key=lambda t: (t.good, t.matched))
    if not best.good:
        best.note = "the picture on the map was not found on the disc in this photo"
    return best


# ───────────────────────── The preset ─────────────────────────


def _spiral_angle(geom: Any, arcs: np.ndarray) -> np.ndarray:
    if isinstance(geom, bluray.BluRayCubicPitchGeometry):
        return geom._locate(arcs)[1]
    return np.array([(geom.radius_at_arc(float(a))[0] - geom.r0) / geom.b for a in arcs])


def preset_twist(burned: Any, real: Any, r: np.ndarray) -> np.ndarray:
    """The twist (rad, against REFERENCE_MM) at radii `r` of a picture burned with the track geometry `burned` onto a disc
    whose track is `real`: the same sector, two angles."""
    arcs = np.array([burned.arc_length_at_radius(float(x)) for x in np.append(r, REFERENCE_MM)])
    d = _spiral_angle(real, arcs) - _spiral_angle(burned, arcs)
    return d[:-1] - d[-1]


def correct_preset(pgeom: dict[str, Any], b: float, c: float) -> dict[str, Any]:
    """The preset (the keys `bluray.load_bdr_preset_geometry` reads) that takes the twist b/r + c*r out of a burn made with
    the loaded preset `pgeom`. All digits are kept: the track makes about 100,000 turns, and rounding is what twists a
    picture in the first place."""
    burned = bluray.track_geometry(pgeom)
    sectors = int(pgeom.get("total_sectors") or bluray.SECTORS_PER_LAYER)
    bit_nm = float(pgeom.get("channel_bit_length_nm", bluray.CHANNEL_BIT_LENGTH_NM))
    track_mm = sectors * burned.sector_length_mm
    cubic = isinstance(burned, bluray.BluRayCubicPitchGeometry)

    def build(p: np.ndarray) -> Any:
        if cubic:
            return bluray.BluRayCubicPitchGeometry(p[0], p[1], sectors, *burned.coeffs, channel_bit_length_nm=bit_nm)
        return bluray.BluRayTrackGeometry(p[0], p[1], bit_nm)

    r = np.linspace(R_MIN_MM + 1, R_MAX_MM - 1, 9)
    goal = b * (1 / r - 1 / REFERENCE_MM) + c * (r - REFERENCE_MM)
    p = np.array([burned.r0, burned.r1 if cubic else burned.pitch_mm * 1000.0])
    step = np.array([1e-5, 1e-5 if cubic else 1e-7])
    # the twist is all but linear in both numbers, so one set of slopes serves every step
    jac = np.stack([preset_twist(burned, build(p + step * e), r) / step[i] for i, e in enumerate(np.eye(2))], 1)
    size = np.abs(jac).max(0)
    off = goal
    for _ in range(5):
        move = np.linalg.lstsq(jac / size, off, rcond=None)[0] / size
        p = p + move
        real = build(p)
        off = goal - preset_twist(burned, real, r)
        if (np.abs(move) * size).max() < 1e-5:
            break
    out = {
        "mediaType": "bdr",
        "innerRadiusMm": float(p[0]),
        "outerRadiusMm": float(p[1]) if cubic else float(real.radius_at_arc(track_mm)[0]),
        "totalSectors": sectors,
        "trackPitchUm": real.pitch_mm * 1000.0,
        "channelBitLengthNm": bit_nm,
        "shearTrimDeg": 0.0,  # the old trim is in the radii now
    }
    if cubic:
        out.update(pitchLinear=burned.coeffs[0], pitchQuadratic=burned.coeffs[1], pitchCubic=burned.coeffs[2],
                   pitchFromRadii=True)
    return out


# ───────────────────────── The whole check ─────────────────────────


@dataclass
class Check:
    status: str  # "twisted", "straight" or "unknown"
    message: str
    photos: list[PhotoMatch]
    fit: Optional[Fit] = None
    preset: Optional[dict[str, Any]] = None
    mirrored: Optional[bool] = None
    model_rms_deg: Optional[float] = None
    twist_deg: tuple[float, float] = (0.0, 0.0)  # the curve at the inner edge and the rim against REFERENCE_MM
    sigma_deg: tuple[float, float] = (0.0, 0.0)
    reasons: list[str] = field(default_factory=list)

    def rings(self) -> list[dict[str, Any]]:
        """The twist per radius, only where patches matched. `confidence` (0 to 1) grows with their number and falls with
        the uncertainty."""
        if self.fit is None:
            return []
        out = []
        for r, t, s, n in zip(self.fit.nodes, self.fit.twist, self.fit.sigma, self.fit.support):
            if n >= 3:
                sd = math.degrees(s)
                out.append({"radius_mm": float(r), "twist_deg": math.degrees(t), "sigma_deg": sd, "patches": int(n),
                            "confidence": round(min(1.0, n / 8) / (1 + (sd / 0.5) ** 2), 2)})
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "message": self.message, "reasons": self.reasons, "mirrored": self.mirrored,
            "reference_mm": REFERENCE_MM, "rings": self.rings(),
            "curve_deg": {"inner": self.twist_deg[0], "outer": self.twist_deg[1], "inner_mm": R_MIN_MM, "outer_mm": R_MAX_MM,
                          "inner_sigma": self.sigma_deg[0], "outer_sigma": self.sigma_deg[1]} if self.fit else None,
            "curve_rms_deg": self.model_rms_deg, "preset": self.preset,
            "photos": [{"name": p.name, "used": p.good, "matched": p.matched, "looked_up": p.patches.tried,
                        "mirrored": p.mirrored if p.good else None, "note": p.note} for p in self.photos],
        }


_ENDS = np.array([R_MIN_MM, R_MAX_MM])
_ENDS_M = np.stack([1 / _ENDS - 1 / REFERENCE_MM, _ENDS - REFERENCE_MM], 1)


def check_photos(matches: list[PhotoMatch], pgeom: dict[str, Any], camera_mirrored: bool = False) -> Check:
    """Combine the photos of one disc and decide. Too little or contradicting data gives "unknown" and no preset."""
    good = [m for m in matches if m.good]
    if not good:
        return Check("unknown", "Cannot tell: the picture could not be matched in any photo.", matches,
                     reasons=[f"{m.name}: {m.note}" for m in matches])
    fit = fit_patches([m.patches for m in good], [m.abc for m in good])
    out = Check("unknown", "", matches, fit, mirrored=good[0].mirrored)
    out.twist_deg = tuple(float(x) for x in np.degrees(_ENDS_M @ fit.curve))
    sigma = np.degrees(np.sqrt(np.diag(_ENDS_M @ fit.cov @ _ENDS_M.T)))
    each = np.array([np.degrees(_ENDS_M @ m.fit.curve) for m in good if m.fit])
    if len(good) > 1:  # lens errors differ from photo to photo and do not show in the patches' scatter
        sigma = np.maximum(sigma, each.std(axis=0, ddof=1) / math.sqrt(len(good)))
    out.sigma_deg = tuple(float(x) for x in sigma)
    rings = out.rings()
    used = np.array([q["radius_mm"] for q in rings])
    if rings:
        curve = np.degrees(fit.curve[0] * (1 / used - 1 / REFERENCE_MM) + fit.curve[1] * (used - REFERENCE_MM))
        weight = np.array([q["confidence"] + 1e-3 for q in rings])
        d = np.array([q["twist_deg"] for q in rings]) - curve
        d -= np.average(d, weights=weight)
        out.model_rms_deg = float(np.sqrt(np.average(d * d, weights=weight)))
    if len(rings) < MIN_RINGS or used.max() - used.min() < MIN_SPAN_MM:
        out.reasons.append("the picture was matched on too few radii")
    if sigma.max() > MAX_CURVE_SIGMA_DEG:
        out.reasons.append(f"the twist at the hub or rim is only known to {sigma.max():.1f} degrees")
    if out.model_rms_deg is not None and out.model_rms_deg > MAX_MODEL_RMS_DEG:
        out.reasons.append("the twist does not follow the curve a wrong preset gives, so something else is going on")
    if len({m.mirrored for m in good}) > 1:
        out.reasons.append("the picture is mirrored in some photos and not in others")
    elif out.mirrored and not camera_mirrored:
        # a mirrored burn turns the other way than a mirrored photo of a good one: the sign of the correction is unknown
        out.reasons.append("the picture is mirrored: if the camera did that (a selfie camera), say so, "
                           "otherwise the disc was burned mirrored or the photo shows the other side")
    elif camera_mirrored and not out.mirrored:
        out.reasons.append("you said the camera mirrors, but the picture in the photo is not mirrored")
    if out.reasons:
        out.message = "Cannot suggest a correction: " + "; ".join(out.reasons) + "."
        return out
    worst = max(abs(v) for v in (*out.twist_deg, float(np.degrees(np.ptp(_curve(np.array([0, *fit.curve]), used))))))
    if worst < max(0.3, 2 * float(sigma.max())):
        out.status = "straight"
        out.message = "The picture is straight: any twist is too small to measure, keep the preset."
        return out
    out.status = "twisted"
    out.preset = correct_preset(pgeom, *fit.curve)
    out.message = (f"The picture is twisted: {out.twist_deg[0]:+.1f} degrees at the hub and {out.twist_deg[1]:+.1f} at the rim "
                   f"against {REFERENCE_MM:g} mm (+ is clockwise).")
    return out


# ───────────────────────── The overlay picture ─────────────────────────


def _disc_panel(m: PhotoMatch, photo: np.ndarray, map_img: np.ndarray, curve: Optional[np.ndarray], px: int) -> np.ndarray:
    """The straightened photo with the map's lines on top: twisted by `curve` (b, c), or where they were meant to be."""
    ax = (np.arange(px) + 0.5) / px * 2 * DISC_RADIUS_MM - DISC_RADIUS_MM
    x, y = np.meshgrid(ax, ax)
    r, t = np.hypot(x, y), np.arctan2(x, -y) + float(_curve(m.abc, REFERENCE_MM))
    bgr = photo if photo.ndim == 3 else cv2.cvtColor(photo, cv2.COLOR_GRAY2BGR)
    u, v = _project(m.photo.h, r * np.sin(t), -r * np.cos(t))
    f = np.array([bgr.shape[1] / m.photo.img.shape[1], bgr.shape[0] / m.photo.img.shape[0]])
    full = cv2.remap(bgr, ((u + 0.5) * f[0] - 0.5).astype(np.float32), ((v + 0.5) * f[1] - 0.5).astype(np.float32),
                     cv2.INTER_AREA if f[0] > 2 else cv2.INTER_LINEAR, borderValue=(40, 40, 40))
    back = np.arctan2(x, -y)
    if curve is not None:
        q = np.clip(r, R_MIN_MM - 2, DISC_RADIUS_MM)
        back = back - (curve[0] * (1 / q - 1 / REFERENCE_MM) + curve[1] * (q - REFERENCE_MM))
    lines, _ = map_photo(map_img).sample(r * np.sin(back), -r * np.cos(back))
    lines = np.where((r > R_MIN_MM - 1) & (r < R_MAX_MM + 0.4), np.clip((lines - 60) / 120, 0, 1), 0)[..., None]
    colour = np.array([255, 0, 255] if curve is None else [0, 255, 0], np.float32)
    return (np.clip(full.astype(np.float32) * 1.3, 0, 255) * (1 - 0.5 * lines) + 0.5 * lines * colour).astype(np.uint8)


def overlay(check: Check, photos: Sequence[np.ndarray], map_img: np.ndarray, px: int = 900) -> np.ndarray:
    """The best photo straightened, with the picture as intended (magenta) and as the measured twist puts it (green), and
    the twist against the radius below."""
    white, font = (235, 235, 235), cv2.FONT_HERSHEY_SIMPLEX
    i = max(range(len(photos)), key=lambda k: (check.photos[k].good, check.photos[k].matched))
    if check.fit is None:
        h = 2 * px / photos[i].shape[1]
        img = cv2.resize(photos[i], None, fx=h, fy=h, interpolation=cv2.INTER_AREA)
        img = img if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        cv2.putText(img, "No match", (20, 50), font, 1.2, (0, 0, 255), 2, cv2.LINE_AA)
        return img
    top = np.hstack([_disc_panel(check.photos[i], photos[i], map_img, c, px) for c in (None, check.fit.curve)])
    title = np.full((40, 2 * px, 3), 24, np.uint8)
    cv2.putText(title, "Magenta: as intended", (12, 28), font, 0.7, white, 2, cv2.LINE_AA)
    cv2.putText(title, "Green: with the measured twist", (px + 12, 28), font, 0.7, white, 2, cv2.LINE_AA)
    w, h = 2 * px, 380
    plot = np.full((h, w, 3), 24, np.uint8)
    rings = check.rings()
    r = np.linspace(R_MIN_MM, R_MAX_MM, 200)
    y = np.degrees(check.fit.curve[0] * (1 / r - 1 / REFERENCE_MM) + check.fit.curve[1] * (r - REFERENCE_MM))
    lo = min([float(y.min()), 0.0, *(q["twist_deg"] for q in rings)]) - 1
    hi = max([float(y.max()), 0.0, *(q["twist_deg"] for q in rings)]) + 1

    def at(rad: float, deg: float) -> tuple[int, int]:
        return int(80 + (rad - 22) / 38 * (w - 110)), int(40 + (hi - deg) / (hi - lo) * (h - 90))

    tick = next(s for s in (0.5, 1, 2, 5, 10, 20, 50) if (hi - lo) / s <= 7)
    for k in range(math.ceil(lo / tick), math.floor(hi / tick) + 1):
        cv2.line(plot, at(22, k * tick), at(60, k * tick), (90, 90, 90) if k == 0 else (50, 50, 50), 1)
        cv2.putText(plot, f"{k * tick:g}", (12, at(22, k * tick)[1] + 5), font, 0.5, white, 1, cv2.LINE_AA)
    for rad in range(25, 60, 5):
        cv2.putText(plot, f"{rad} mm", (at(rad, lo)[0] - 22, h - 14), font, 0.5, white, 1, cv2.LINE_AA)
    cv2.polylines(plot, [np.array([at(a, b) for a, b in zip(r, y)], np.int32)], False, (0, 200, 0), 2, cv2.LINE_AA)
    for q in rings:
        cv2.line(plot, at(q["radius_mm"], q["twist_deg"] - q["sigma_deg"]), at(q["radius_mm"], q["twist_deg"] + q["sigma_deg"]), white, 1)
        cv2.circle(plot, at(q["radius_mm"], q["twist_deg"]), 4, white, -1, cv2.LINE_AA)
    cv2.putText(plot, f"Twist in degrees against {REFERENCE_MM:g} mm (+ clockwise). Points: measured. Line: a wrong preset",
                (80, 24), font, 0.55, white, 1, cv2.LINE_AA)
    return np.vstack([title, top, plot])
