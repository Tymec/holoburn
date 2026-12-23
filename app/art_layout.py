"""Where a 2D Art picture sits on the disc: size, position, rotation and repeats.

`artPlacements()` in static/app.js is the same layout for the live preview: change both together.
Units are mm from the disc centre, x right, y up. Rotation is in degrees, clockwise.
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageOps

try:
    from depth_ai import to_8bit, upright
except ImportError:
    from app.depth_ai import to_8bit, upright

DEFAULT_WIDTH_MM = 116.0
REPEATS = ("none", "grid", "ring")
CANVAS_PX = 2400
_DISC_R_MM = 60.0


def placements(
    pic_w: float, pic_h: float, move_x: float, move_y: float, rotate: float,
    repeat: str, count: int, gap: float,
) -> list[tuple[float, float, float]]:
    """(x, y, rotation) of every copy of a picture that is pic_w x pic_h mm."""
    if repeat == "ring":
        out = []
        for k in range(count):
            a = math.radians(360.0 * k / count)
            out.append((
                move_x * math.cos(a) + move_y * math.sin(a),
                move_y * math.cos(a) - move_x * math.sin(a),
                rotate + 360.0 * k / count,
            ))
        return out
    if repeat == "grid":
        c, s = abs(math.cos(math.radians(rotate))), abs(math.sin(math.radians(rotate)))
        box_w, box_h = pic_w * c + pic_h * s, pic_w * s + pic_h * c
        step_x, step_y = box_w + gap, box_h + gap
        # Every tile that can touch the disc.
        xs = range(math.ceil((-_DISC_R_MM - box_w / 2 - move_x) / step_x), math.floor((_DISC_R_MM + box_w / 2 - move_x) / step_x) + 1)
        ys = range(math.ceil((-_DISC_R_MM - box_h / 2 - move_y) / step_y), math.floor((_DISC_R_MM + box_h / 2 - move_y) / step_y) + 1)
        return [(move_x + i * step_x, move_y + j * step_y, rotate) for j in ys for i in xs]
    return [(move_x, move_y, rotate)]


def is_plain_square(src: Path) -> bool:
    """True for a square, upright, opaque picture: an encoder shows the file as the preview does without redrawing it."""
    with Image.open(src) as im:
        if im.width != im.height or im.getexif().get(0x0112, 1) != 1:
            return False
        if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
            return im.convert("RGBA").getchannel("A").getextrema()[0] == 255  # an encoder may ignore transparency
        return True


def is_untouched(src: Path, width: float, move_x: float, move_y: float, rotate: float, repeat: str) -> bool:
    """True when the file can go to the DVD encoder as it is: default layout and a plain square picture.

    Passing it through keeps dithered pictures pixel for pixel.
    """
    if (width, move_x, move_y, rotate, repeat) != (DEFAULT_WIDTH_MM, 0.0, 0.0, 0.0, "none"):
        return False
    return is_plain_square(src)


def compose(
    src: Path, out: Path, *, canvas_mm: float, width: float, move_x: float, move_y: float,
    rotate: float, repeat: str, count: int, gap: float, shades: bool = False,
) -> Path:
    """Draw the layout on a black square that spans canvas_mm, the square the encoder maps onto the disc.

    The DVD encoder only knows lit and dark (grey 128 and up is lit). With shades, greys become a fine
    Floyd-Steinberg dot pattern (dots under 0.05 mm) instead of being cut to one of the two.
    """
    with Image.open(src) as im:
        pic = to_8bit(upright(im)).convert("RGBA")
    ppm = CANVAS_PX / canvas_mm
    longer = max(pic.width, pic.height)
    pic_w, pic_h = width * pic.width / longer, width * pic.height / longer
    pic = pic.resize((max(1, round(pic_w * ppm)), max(1, round(pic_h * ppm))), Image.Resampling.LANCZOS)

    canvas = Image.new("L", (CANVAS_PX, CANVAS_PX), 0)
    turned: dict[float, tuple[Image.Image, Image.Image]] = {}
    for x, y, rot in placements(pic_w, pic_h, move_x, move_y, rotate, repeat, count, gap):
        key = round(rot % 360.0, 3)
        if key not in turned:
            t = pic.rotate(-key, resample=Image.Resampling.BICUBIC, expand=True) if key else pic
            turned[key] = (t.convert("L"), t.getchannel("A"))
        grey, alpha = turned[key]
        left = round(CANVAS_PX / 2 + x * ppm - grey.width / 2)
        top = round(CANVAS_PX / 2 - y * ppm - grey.height / 2)
        canvas.paste(grey, (left, top), alpha)
    if shades:
        canvas = canvas.convert("1").convert("L")
    canvas.save(out, "PNG")
    return out
