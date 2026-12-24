"""Vertical parallax: the quarter-turn layout (spec: docs/specs/vertical-parallax.md).

The engine only makes left/right parallax, and only where the tracks run left to right: at 12 (and 6)
o'clock of the disc. A vertical disc uses that same spot, but is looked at after turning the disc
CLOCKWISE a quarter turn, which brings 12 o'clock to 3 o'clock, where the tracks run top to bottom.

Two frames, both with x to the right and y up:
  disc    as the engine writes it
  viewed  as the user sees it on the turned disc

  Turning the disc clockwise by 90 degrees moves a point (x, y) to (y, -x): 12 o'clock (0, 1) goes to
  (1, 0), 3 o'clock. So viewed = (y, -x), and the way back is disc = (-viewed_y, viewed_x): a
  COUNTER-clockwise quarter turn. Whatever the user sees upright is therefore written turned
  counter-clockwise, and engine previews are turned clockwise to show what the user will see.

View order: the engine's first hologram view has the largest delta = (u_eye + u_lamp) . tangent, so it is
the one seen from the disc's left, with the lamp on the left. The clockwise turn makes the disc's left the
viewed top: the first engine view is seen from above, with the lamp above, which is the same as tipping the
top edge toward you. Our rule is that view 1 shows with the top edge tilted AWAY, so the list is reversed.
Tilt discs are the other way round: the engine gives image 1 the smallest delta (the smallest tilt away from
the lamp's mirror reflection), so image 1 already comes with the top edge farthest away.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from PIL import Image, ImageOps

AXES = ("horizontal", "vertical")

# The one place that fixes the view order. If a burned disc shows the views in the opposite order, set this
# to False: every vertical disc then has its views reversed. Never change the rotation for that.
VIEW_1_TOP_EDGE_AWAY = True


def parse_axis(value: Any) -> str:
    axis = str(value or "horizontal").strip().lower()
    if axis not in AXES:
        raise ValueError(f"parallax_axis must be horizontal or vertical, not '{str(value)[:40]}'")
    return axis


def hologram_order(views: Sequence[Any]) -> list[Any]:
    """Hologram views, view 1 first, in the order the engine wants them."""
    return list(reversed(views)) if VIEW_1_TOP_EDGE_AWAY else list(views)


def tilt_order(images: Sequence[Any]) -> list[Any]:
    """Tilt images, image 1 first, in the order the engine wants them."""
    return list(images) if VIEW_1_TOP_EDGE_AWAY else list(reversed(images))


def depth_swap(swap: bool) -> bool:
    """The engine makes the views of a picture + depth map itself, so their order can only change with --swap."""
    return bool(swap) if VIEW_1_TOP_EDGE_AWAY else not swap


def move_to_disc(move_x: float, move_y: float) -> tuple[float, float]:
    """A viewed move (right, up) as the engine's move (right, up). + 0.0 turns -0.0 into 0.0."""
    return -float(move_y) + 0.0, float(move_x) + 0.0


def width_to_disc(width_mm: float, viewed_aspect: float) -> float:
    """The engine's --width for a picture `width_mm` wide as viewed: its viewed height."""
    return float(width_mm) / max(1e-6, float(viewed_aspect))


# A full-disc picture (the engine's --full-disc) is centred on the disc centre and may be this big each way.
FULL_DISC_MM = 116.0
# How far a full-disc picture may be moved each way, mm (the engine clamps it).
FULL_DISC_MOVE_MM = 40.0


def fitted_box(width_mm: float, large: bool, aspect: float, *, full: bool = False) -> tuple[float, float]:
    """Size in mm (width, height on the disc) the engine gives a picture. Mirrors StereoPair.cs."""
    large = large or full
    width = min(max(float(width_mm), 15.0), 116.0 if large else 80.0)
    height = width / aspect
    limit = FULL_DISC_MM if full else 80.0 if large else 30.0
    if height > limit:
        width, height = limit * aspect, limit
    while not large and width >= 10 and (width * width / 4 + (25.6 + height) ** 2) ** 0.5 > 57.3:
        width, height = width * 0.97, height * 0.97
    return width, height


# The data ring a "fit to ring" picture stays inside, mm from the disc centre: clear of the hub and the rim on
# every disc type (a CD's data ends at about 56.8 mm).
RING_INNER_MM = 24.5
RING_OUTER_MM = 56.5


def ring_box(aspect: float) -> tuple[float, float, float]:
    """(width, height, centre above the disc centre) in mm of the largest upright picture that fits whole between the
    hub and the rim at 12 o'clock. `aspect` is width / height on the disc. Mirrors ringBox in static/parallax.js.
    Its bottom edge touches the inner radius and its top corners touch the outer one."""
    k = max(0.01, float(aspect)) ** 2 / 4 + 1
    ri, ro = RING_INNER_MM, RING_OUTER_MM
    h = (-ri + math.sqrt(ri * ri + k * (ro * ro - ri * ri))) / k
    return h * max(0.01, float(aspect)), h, ri + h / 2


def ring_placement(aspect: float, *, vertical: bool = False) -> tuple[float, float, float]:
    """(width, move_x, move_y) of a Large hologram that fits the data ring, as the user gives them (as seen on the
    turned disc when `vertical`, where the picture sits at 3 o'clock). `aspect` is width / height as viewed."""
    if vertical:
        _, radial, centre = ring_box(1 / max(0.01, float(aspect)))
        return math.floor(radial * 100) / 100, round(centre - 41.0, 2), 0.0
    w, _, centre = ring_box(aspect)
    return math.floor(w * 100) / 100, 0.0, round(centre - 41.0, 2)


def ring_fits(aspect: float, *, vertical: bool = False, bdr: bool = False) -> bool:
    """False when the picture that fits the ring would be narrower than the smallest the disc image can draw
    (15 mm for the DVD engine, 8 mm on BD-R), which then comes out too big for the ring."""
    a = max(0.01, float(aspect))
    return ring_box(1 / a if vertical else a)[0] >= (8.0 if bdr else 15.0)


def _clamp(n: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, n))


def disc_box(
    width_mm: float, large: bool, aspect: float, move_x: float, move_y: float, *, bdr: bool = False, full: bool = False,
) -> tuple[float, float, float, float]:
    """Where the picture lies on the disc, in the engine's frame: (x0, x1, y0, y1) in mm from the centre, right/up.
    `aspect` is width / height on the disc; `width_mm`, `move_x` and `move_y` are the engine's own values.
    Mirrors StereoPair.cs: without Large the box sits on the 25.6 mm edge above the hole, with Large its middle is
    at 41 mm; the moves are clamped like the engine does. With `full` (full disc) its middle is the disc centre and it
    may be up to 116 mm high. A BD-R picture is built by bluray.py instead: its middle is at 41 mm (the disc centre
    when `full`), the moves are not clamped and only a full-disc picture's height is capped."""
    if bdr:
        w = max(8.0, min(116.0 if large or full else 65.0, float(width_mm)))
        h = w / aspect
        if full and h > FULL_DISC_MM:
            w, h = FULL_DISC_MM * aspect, FULL_DISC_MM
        cy = (0.0 if full else 41.0) + float(move_y)
        cx = float(move_x)
    elif full:
        w, h = fitted_box(width_mm, True, aspect, full=True)
        cx = _clamp(float(move_x), -FULL_DISC_MOVE_MM, FULL_DISC_MOVE_MM)
        cy = _clamp(float(move_y), -FULL_DISC_MOVE_MM, FULL_DISC_MOVE_MM)
    else:
        w, h = fitted_box(width_mm, large, aspect)
        cx = _clamp(float(move_x), -40.0, 40.0)
        cy = (41.0 if large else 25.6 + h / 2) + _clamp(float(move_y), -30.0, 30.0)
    return cx - w / 2, cx + w / 2, cy - h / 2, cy + h / 2


def _reach(box: tuple[float, float, float, float]) -> tuple[float, float]:
    """(nearest, farthest) distance in mm from the disc centre to a box."""
    x0, x1, y0, y1 = box
    far = max(math.hypot(x, y) for x in (x0, x1) for y in (y0, y1))
    near = math.hypot(_clamp(0.0, x0, x1), _clamp(0.0, y0, y1))
    return near, far


def _worst_aspects(width_mm: float) -> list[float]:
    """Picture aspects to try when it isn't known: a dense spread plus the ones where a cap or limit starts to bite."""
    out = [math.exp(math.log(20) * (2 * i / 240 - 1)) for i in range(241)] + [1.0]
    for k in (10.0, 15.0, 30.0, 80.0, 116.0):
        out += [width_mm / k, k / max(width_mm, 1e-6)]
    return [a for a in out if 0.01 < a < 100]


def hologram_reach(
    width: float, large: bool, move_x: float, move_y: float,
    *, vertical: bool = False, bdr: bool = False, aspect: Optional[float] = None, full: bool = False,
) -> tuple[float, float]:
    """(nearest, farthest) distance in mm from the disc centre that a hologram picture covers (`full`: full disc).
    `width` and the moves are as the user gave them (as seen on the turned disc when `vertical`); `aspect` is the
    picture's width / height as viewed. When it is None the worst case over all aspects is returned: the nearest
    of all nearest and the farthest of all farthest, so a check on it never underestimates."""
    width = float(width)
    near, far = math.inf, 0.0
    for a in ([aspect] if aspect else _worst_aspects(width)):
        a = max(0.01, float(a))
        if vertical:
            dx, dy = move_to_disc(move_x, move_y)
            box = disc_box(width_to_disc(width, a), large, 1 / a, dx, dy, full=full)
        else:
            box = disc_box(width, large, a, move_x, move_y, bdr=bdr, full=full)
        n, f = _reach(box)
        near, far = min(near, n), max(far, f)
    return near, far


def placed_reach(
    width: float, cx: float, cy: float, rotate: float, aspect: Optional[float], *, max_width: float = math.inf,
) -> tuple[float, float]:
    """(nearest, farthest) distance in mm from the disc centre of a picture fitted in a `width` mm square whose middle is
    at (cx, cy), right and up, turned clockwise. `aspect` is width / height; None counts as square, which reaches the
    farthest either way. Mirrors placedReach in static/parallax.js."""
    box = max(15.0, min(max_width, width))
    a = aspect or 1.0
    half_w, half_h = box * min(1.0, a) / 2, box * min(1.0, 1 / a) / 2
    t = math.radians(rotate)
    x, y = -cx, -cy  # the disc centre as seen from the picture
    x, y = x * math.cos(t) - y * math.sin(t), x * math.sin(t) + y * math.cos(t)
    near = math.hypot(max(0.0, abs(x) - half_w), max(0.0, abs(y) - half_h))
    return near, math.hypot(abs(x) + half_w, abs(y) + half_h)


# ── Fitting a picture beside the Mixtape's data rings. Mirrored in static/parallax.js: change both together. ──

# A picture over the disc centre needs at least this much free ring, mm, and no fitted picture is smaller than MIN_FIT_MM.
MIN_FREE_MM = 10.0
MIN_FIT_MM = 15
OVERLAP_TOLERANCE_MM = 0.1  # the rings' radii are not known better than this


@dataclass(frozen=True)
class Space:
    """The ring the data leaves free: from `lo` (0 without an inner data ring) to `hi` mm (`rim` without an outer one)."""

    lo: float
    hi: float
    rim: float

    @property
    def outer(self) -> bool:
        return self.hi < self.rim


def free_space(bands: Sequence[dict[str, Any]], rim: float, *, estimated: bool = False) -> Space:
    """What the layout's data rings leave; beside a middle ring, the wider side. `estimated`: a DVD video's size is only
    known once it is made, so leave a bit more room."""
    lo, hi = 0.0, float(rim)
    for b in bands:
        r0, r1 = float(b["r0_mm"]), float(b["r1_mm"])
        if r1 <= r0 + 0.02:
            continue
        slack = 0.3 + 0.03 * (r1 - r0) if estimated else 0.0
        rim_side = b["zone"] == "middle" and hi - r1 > r0 - max(lo, RING_INNER_MM)
        if b["zone"] == "inner" or rim_side:
            lo = max(lo, r1 + slack)
        else:
            hi = min(hi, r0 - slack)
    return Space(lo, hi, float(rim))


def is_clear(reach: tuple[float, float], space: Space) -> bool:
    near, far = reach
    return near >= space.lo - OVERLAP_TOLERANCE_MM and (far <= space.hi + OVERLAP_TOLERANCE_MM or not space.outer)


def cover_scale(far: float, space: Space) -> Optional[float]:
    """How much smaller a picture over the disc centre gets so that it ends at the outer data ring as it ended at the
    rim (its corners may lie under the ring). An inner data ring only makes its hole bigger. None: too little is left."""
    if space.hi - max(space.lo, RING_INNER_MM) < MIN_FREE_MM:
        return None
    return min(1.0, space.hi / min(far, space.rim)) if space.outer else 1.0


def fit_place(
    asked: float, place: float, limits: tuple[float, float], reach: Callable[[float, float], tuple[float, float]], space: Space,
) -> Optional[tuple[float, float]]:
    """(width, place) of the largest picture, at most `asked` wide, that lies clear of the data when it may move nearer to
    or farther from the hub; of two equal ones the least moved. `reach(width, place)` is where a picture then lies.
    None when not even the smallest fits."""
    near, far = reach(asked, place)
    if is_clear((near, far), space):
        return asked, place
    # Where no data is, the picture may reach as far as it did, or up to the hub or the rim.
    room = Space(space.lo or min(near, RING_INNER_MM), space.hi if space.outer else max(far, space.rim), math.inf)

    def ok(w: float, p: float) -> bool:
        return is_clear(reach(w, p), room)

    best: Optional[tuple[float, float]] = None
    top = math.floor(asked)
    for k in range(321):
        p = round(place + (k + 1) // 2 * (0.5 if k % 2 else -0.5), 2)
        if not limits[0] <= p <= limits[1]:
            continue
        if ok(asked, p):
            return asked, p
        low = int(best[0]) + 1 if best else MIN_FIT_MM
        if low > top or not ok(low, p):
            continue
        high = top
        while low < high:
            mid = (low + high + 1) // 2
            low, high = (mid, high) if ok(mid, p) else (low, mid - 1)
        best = float(low), p
    return best


def _down(n: float) -> float:
    return math.floor(n * 100 + 1e-6) / 100


def fit_hologram(
    space: Space, width: float, large: bool, move_x: float, move_y: float, *,
    limits: tuple[tuple[float, float], tuple[float, float]], vertical: bool = False, bdr: bool = False,
    aspect: Optional[float] = None, full: bool = False,
) -> Optional[tuple[float, float, float]]:
    """(width, move_x, move_y) of the hologram that fits the space the data leaves, None when none does. `limits` are the
    ranges of the two moves. A picture beside the hub stays whole; one over the disc centre keeps its place on a disc
    that got smaller."""
    def reach(w: float, x: float, y: float) -> tuple[float, float]:
        return hologram_reach(w, large, x, y, vertical=vertical, bdr=bdr, aspect=aspect, full=full)

    near, far = reach(width, move_x, move_y)
    if near <= 0:
        s = cover_scale(far, space)
        if s is None or s == 1:
            return None if s is None else (width, move_x, move_y)
        a = aspect or 1.0
        # The size it really has: a tall picture is capped by its height.
        x0, x1, y0, y1 = (disc_box(width_to_disc(width, a), large, 1 / a, 0, 0, full=full) if vertical
                          else disc_box(width, large, a, 0, 0, bdr=bdr, full=full))
        seen = y1 - y0 if vertical else x1 - x0
        mid = 0.0 if full else 41.0
        cx, cy = move_x + (mid if vertical else 0.0), move_y + (0.0 if vertical else mid)
        x, y = cx * s - (mid if vertical else 0.0), cy * s - (0.0 if vertical else mid)
        (xl, xh), (yl, yh) = limits
        return _down(seen * s), round(_clamp(x, xl, xh), 2), round(_clamp(y, yl, yh), 2)
    if vertical:
        got = fit_place(width, move_x, limits[0], lambda w, p: reach(w, p, move_y), space)
        return got and (got[0], got[1], move_y)
    got = fit_place(width, move_y, limits[1], lambda w, p: reach(w, move_x, p), space)
    return got and (got[0], move_x, got[1])


def fit_placed(
    space: Space, width: float, cx: float, cy: float, rotate: float, aspects: Sequence[Optional[float]], *,
    cover: bool = False, max_width: float = math.inf,
) -> Optional[tuple[float, float, float]]:
    """fit_hologram for Tilt and 2D Art: (width, cx, cy) of pictures whose shared middle is at (cx, cy) mm from the disc
    centre. `cover`: the picture is repeated over the whole disc."""
    def reach(w: float, d: float) -> tuple[float, float]:
        found = [placed_reach(w, ux * d, uy * d, rotate, a, max_width=max_width) for a in aspects]
        return min(n for n, _ in found), max(f for _, f in found)

    dist = math.hypot(cx, cy)
    ux, uy = (cx / dist, cy / dist) if dist else (0.0, 1.0)
    near, far = reach(width, dist)
    if cover or near <= 0:
        s = cover_scale(space.rim if cover else far, space)
        if s is None or s == 1:
            return None if s is None else (width, cx, cy)
        return _down(min(width, max_width) * s), round(cx * s, 2), round(cy * s, 2)
    got = fit_place(width, dist, (0.0, 60.0 + dist), reach, space)
    if got is None or got[1] == dist:
        return got and (got[0], cx, cy)
    return got[0], round(ux * got[1], 2), round(uy * got[1], 2)


def zoetrope_band(n: int, aspect: float, space: Optional[Space] = None) -> Optional[tuple[float, float]]:
    """(inner, outer) radius in mm of the ring `n` frames of this width / height fill: the biggest frame that
    fits its wedge. The frame is pushed outward so its inner edge (the narrowest part of the wedge) sets the
    width, keeping it inside the 120 mm data band (24-58 mm) with a small margin and gap. With `space`, clear of the
    Mixtape's data rings; None when the frames would get smaller than about a third."""
    aspect = max(0.2, min(5.0, aspect))
    c = 2.0 * math.tan(math.pi / n) * 0.88
    r_in = 25.0

    def height(r_out: float) -> float:
        return min(r_out - r_in, c * r_out / (aspect + c))

    whole = height(56.5)
    if space is None or is_clear((56.5 - whole, math.hypot(56.5, whole * aspect / 2)), space):
        return 56.5 - whole, 56.5
    r_in = max(r_in, space.lo)
    low, high = r_in, 56.5
    if space.outer:
        for _ in range(40):
            mid = (low + high) / 2
            low, high = (mid, high) if math.hypot(mid, height(mid) * aspect / 2) <= space.hi else (low, mid)
    else:
        low = 56.5
    h = height(low)
    return (low - h, low) if h >= 0.35 * whole else None


def shared_aspect(paths: Sequence[Path], *, use_exif: bool = False) -> Optional[float]:
    """Width / height of these pictures; None when they differ or can't be read. The engine and bluray.py ignore the
    EXIF rotation; only vertical parallax applies it, because HoloBurn turns those pictures itself."""
    found = []
    try:
        for p in paths:
            if use_exif:
                found.append(viewed_aspect(p))
            else:
                with Image.open(p) as im:
                    found.append(im.width / max(1, im.height))
    except (OSError, ValueError):
        return None
    return found[0] if found and all(abs(a - found[0]) < 0.005 * found[0] for a in found) else None


def cmd_aspect(cmd: Sequence[str], *, vertical: bool = False) -> Optional[float]:
    """Width / height as viewed of the pictures an engine `hologram` command was given; None when they differ or
    can't be read."""
    def aspect(*paths: str) -> Optional[float]:
        return shared_aspect([Path(p) for p in paths], use_exif=vertical)

    def value(flag: str) -> str:
        return cmd[cmd.index(flag) + 1]

    if "--image" in cmd:
        return aspect(value("--image"))
    if "--sbs" in cmd:
        a = aspect(value("--sbs"))
        return a if a is None or "--squeezed" in cmd else a / 2
    if "--frames" in cmd:
        return aspect(*value("--frames").split(","))
    if "--left" in cmd:
        return aspect(value("--left"), value("--right"))
    return None


def _open(path: Path) -> Image.Image:
    im = Image.open(path)
    im = ImageOps.exif_transpose(im) or im
    if im.mode == "P":
        return im.convert("RGBA" if "transparency" in im.info else "RGB")
    if im.mode not in ("1", "L", "LA", "RGB", "RGBA", "I", "I;16"):
        return im.convert("RGB")
    return im


def turn_to_disc(src: Path, dest: Path) -> Path:
    """Write `src` (upright as viewed) turned the way it goes on the disc."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    _open(src).transpose(Image.Transpose.ROTATE_90).save(dest, "PNG")  # PIL: counter-clockwise
    return dest


def turned_paths(count: int, dest_dir: Path, stem: str) -> list[Path]:
    """Where turn_all() puts its files, view 1 first."""
    return [dest_dir / f"{stem}{i}.png" for i in range(1, count + 1)]


def turn_all(paths: Sequence[Path], dest_dir: Path, stem: str) -> list[Path]:
    return [turn_to_disc(Path(p), dest) for p, dest in zip(paths, turned_paths(len(paths), dest_dir, stem))]


def viewed_aspect(path: Path) -> float:
    """Width / height of a picture as viewed."""
    with Image.open(path) as im:
        w, h = im.size
        if im.getexif().get(0x0112, 1) in (5, 6, 7, 8):
            w, h = h, w
    return w / max(1, h)


def split_sbs(path: Path, dest_dir: Path, *, squeezed: bool, cross_eyed: bool) -> list[Path]:
    """A side-by-side picture as its [left, right] views, at full width."""
    im = _open(path)
    if im.width < 4:
        raise ValueError("The side-by-side picture is too small.")
    half = im.width // 2
    views = [im.crop((0, 0, half, im.height)), im.crop((half, 0, 2 * half, im.height))]
    if cross_eyed:
        views.reverse()
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for name, v in zip(("left", "right"), views):
        if squeezed:
            v = v.resize((half * 2, im.height), Image.Resampling.LANCZOS)
        out.append(dest_dir / f"sbs-{name}.png")
        v.save(out[-1], "PNG")
    return out


def turn_hologram_cmd(cmd: Sequence[str], dest_dir: Path) -> tuple[list[str], float, int]:
    """Point an engine `hologram` command at turned copies of its pictures, views in the engine's order.
    Returns (command, aspect of the picture as viewed, number of views). The pictures must exist: views that the
    job renders later are turned by render_offload.run_frames()."""
    cmd = list(cmd)

    def value(flag: str) -> str:
        return cmd[cmd.index(flag) + 1]

    def drop(flag: str, n: int) -> None:
        if flag in cmd:
            i = cmd.index(flag)
            del cmd[i:i + n]

    if "--image" in cmd:  # picture + depth map: the engine makes the views
        aspect, views = viewed_aspect(Path(value("--image"))), int(value("--views"))
        for flag, name in (("--image", "picture"), ("--depthmap", "depth")):
            cmd[cmd.index(flag) + 1] = str(turn_to_disc(Path(value(flag)), dest_dir / f"{name}.png"))
        return cmd, aspect, views
    if "--frames" in cmd:
        paths = [Path(p) for p in value("--frames").split(",")]
    elif "--sbs" in cmd:
        paths = split_sbs(Path(value("--sbs")), dest_dir, squeezed="--squeezed" in cmd, cross_eyed="--cross-eyed" in cmd)
        drop("--sbs", 2), drop("--squeezed", 1), drop("--cross-eyed", 1)
    elif "--left" in cmd:
        paths = [Path(value("--left")), Path(value("--right"))]
    else:
        raise ValueError("this source has no views to turn")
    aspect = viewed_aspect(paths[0])
    turned = [str(p) for p in hologram_order(turn_all(paths, dest_dir, "view"))]
    if "--frames" in cmd:
        cmd[cmd.index("--frames") + 1] = ",".join(turned)
    else:
        drop("--left", 2), drop("--right", 2)
        cmd += ["--left", turned[0], "--right", turned[1]]
    return cmd, aspect, len(turned)


# ───────────────────────── finished output: previews and key text ─────────────────────────

VERTICAL_KEY = """\
VERTICAL PARALLAX
Made to be viewed turned CLOCKWISE a quarter turn{where}.

HOW TO LOOK
1. Turn the disc a quarter turn clockwise, until the picture is upright.
2. One small bright light {lamp} the disc, not in front of it{where_lamp}. A dark room helps.
3. Tilt the disc slowly toward and away from you. {first} 1 shows with the top edge tilted away from you.
{note}
"""


def _key_text(text: str, kind: str) -> str:
    """The engine's key describes the disc before the quarter turn, so its own viewing steps are dropped."""
    lines = text.splitlines()
    out: list[str] = []
    skip = False
    for ln in lines:
        if ln.strip() == "HOW TO LOOK":
            skip = True
        elif ln.startswith("TEST TILES"):
            skip = False
        elif ln.startswith("Look with one small bright light."):
            break  # the tilt key's viewing text is its last paragraph
        if not skip:
            out.append(ln)
    if kind == "tilt":
        note = "The change is clearest left and right of the centre hole (3 and 9 o'clock as you view it)."
    else:
        note = "There is no left/right depth: both eyes see the same view. The list below is in the engine's order (last view first)."
    # The engine puts the lamp to the disc's left or right; the turn makes those the viewed top and bottom.
    m = re.search(r"about (\d+) cm from the disc and (\d+) cm to the (left|right)", text)
    lamp = "below" if m and m[3] == "right" else "above"
    where_lamp = f": about {m[1]} cm from it and {m[2]} cm {lamp} your line of sight" if m else ""
    head = VERTICAL_KEY.format(
        where="" if kind == "tilt" else ": the 12 o'clock below is then at 3 o'clock",
        lamp=lamp, where_lamp=where_lamp, first="Image" if kind == "tilt" else "View", note=note)
    return head + "\n" + "\n".join(out).rstrip() + "\n"


def _turn_views_strip(path: Path, views: int) -> None:
    """The engine's strip of all views, side by side: turn each one upright and put view 1 first."""
    with Image.open(path) as im:
        im.load()
        w = im.width // max(1, views)
        tiles = [im.crop((i * w, 0, (i + 1) * w, im.height)).transpose(Image.Transpose.ROTATE_270) for i in range(views)]
        mode = im.mode
    tiles = hologram_order(tiles)  # its own inverse
    strip = Image.new(mode, (sum(t.width for t in tiles), tiles[0].height))
    x = 0
    for t in tiles:
        strip.paste(t, (x, 0))
        x += t.width
    strip.save(path, "PNG")


def finish_output(out_dir: Path, *, kind: str, views: Optional[int] = None) -> None:
    """After the engine is done: turn its previews to the viewed side up and rewrite the key's viewing steps."""
    for p in out_dir.glob("*-map.png"):
        with Image.open(p) as im:
            turned = im.transpose(Image.Transpose.ROTATE_270)
        turned.save(p, "PNG")
    if views:
        for p in out_dir.glob("*-views.png"):
            _turn_views_strip(p, views)
    for p in out_dir.glob("*-key.txt"):
        p.write_text(_key_text(p.read_text(encoding="utf-8", errors="replace"), kind), encoding="utf-8")
