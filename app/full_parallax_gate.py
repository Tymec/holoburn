"""The gate disc: recipe for the first full-parallax test disc (docs/specs/full-parallax.md, "Test disc 1").

Two fan rings and a control ring as analytic patches, four picture sectors as planned cells, all in one HBFP1
atlas for the disc layout. Run from the repository root:

    python app/full_parallax_gate.py --out gate.hbfp      # also writes gate.txt, the note for the viewer

It plans about 25,000 cells: a minute or two with numpy.
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from full_parallax import (DVD, RANDOM_PER_TURN, Atlas, Block, Medium, Patch, Scene, Setup, phase_codes,
                           plan_cells, view_masks, write_atlas)

# ───────────────────────── fan and control rings ─────────────────────────

FAN_EYE = (0.0, 70.0)  # every patch of all three rings is aimed here
FAN_ANGLES = tuple(range(-60, 61, 10))  # patch centres, degrees from the middle of the half ring
FAN_HALF_DEG = 4.0
# name -> (inner radius, outer radius, clock angle of the middle: 0 = 6 o'clock, 180 = 12, flags)
RINGS = {
    "inner": (25.0, 27.5, 180.0, 0),
    "outer": (53.0, 55.5, 0.0, 0),
    "control": (56.0, 57.0, 0.0, RANDOM_PER_TURN),
}


def fan_patches(ring: str) -> list[Patch]:
    r_in, r_out, middle, flags = RINGS[ring]
    return [Patch(r_in, r_out, middle + a, FAN_HALF_DEG, *FAN_EYE, flags) for a in FAN_ANGLES]


# ───────────────────────── picture sectors ─────────────────────────
# A sector is drawn for a viewer who has turned it to 6 o'clock ("viewer coordinates"), then rotated onto the
# disc. The lamp is on the axis, so turning cells and eyes together changes no phase: the plan is made in viewer
# coordinates and only the eyes and the cell order are turned.

LADDER_CENTRES = ((-5.0, 37.0), (5.0, 37.0), (-5.0, 47.0), (5.0, 47.0))
LADDER_HALF = 4.0
LADDER_VIEWS = (1, 9, 25, 99)  # views each square is lit in, around the middle view (head 0, 35)
EYE_PATCHES = {"left": (-16.0, -6.0), "square": (-5.0, 5.0), "right": (6.0, 16.0)}  # x ranges of sector D
EYE_PATCH_Y = (36.0, 46.0)


def ladder_masks(setup: Setup, vx, vy) -> np.ndarray:
    m = np.zeros((len(vx), setup.nv, setup.nh), bool)
    for (cx, cy), k in zip(LADDER_CENTRES, LADDER_VIEWS):
        in_square = (np.abs(vx - cx) < LADDER_HALF) & (np.abs(vy - cy) < LADDER_HALF)
        na, nb = (setup.nh, setup.nv) if k == setup.nh * setup.nv else (math.isqrt(k), math.isqrt(k))
        a0, b0 = (setup.nh - na) // 2, (setup.nv - nb) // 2
        views = np.zeros((setup.nv, setup.nh), bool)
        views[b0:b0 + nb, a0:a0 + na] = True
        m[in_square] = views
    return m


def scene_masks(setup: Setup, vx, vy) -> np.ndarray:
    return view_masks(setup, Scene(), vx, vy)


def two_eye_masks(setup: Setup, vx, vy) -> np.ndarray:
    """View 0 is the left eye's place, view 1 the right eye's."""
    m = np.zeros((len(vx), 1, 2), bool)
    inside_y = (vy > EYE_PATCH_Y[0]) & (vy < EYE_PATCH_Y[1])
    for name, views in (("left", (0,)), ("square", (0, 1)), ("right", (1,))):
        x0, x1 = EYE_PATCHES[name]
        sel = inside_y & (vx > x0) & (vx < x1)
        for v in views:
            m[sel, 0, v] = True
    return m


@dataclass(frozen=True)
class Sector:
    name: str
    clock_deg: float  # where it sits on the disc: 0 = 6 o'clock, 90 = 3 o'clock
    setup: Setup
    box: tuple[float, float, float, float]  # viewer coordinates x0, x1, y0, y1, mm
    masks: object  # (setup, vx, vy) -> (cells, nv, nh) bool
    per_cell_light: bool  # True: 0.75 / views of the cell. False: 0.75 / most views of any cell in the sector


def gate_sectors(medium: Medium = DVD) -> list[Sector]:
    full = Setup(medium=medium)
    return [
        Sector("A", 0.0, full, (-9.0, 9.0, 33.0, 51.0), ladder_masks, True),
        Sector("B", 90.0, full, (-10.0, 10.0, 31.0, 51.0), scene_masks, False),
        Sector("C", 180.0, replace(full, nv=3, view_dy=35.0), (-10.0, 10.0, 31.0, 51.0), scene_masks, False),
        # rows 35 mm apart, so no row beside the eyes' row gets stray light
        Sector("D", 270.0, replace(full, nh=2, nv=1, eye0=(-32.5, 35.0), view_dx=65.0, view_dy=35.0),
               (-16.0, 16.0, *EYE_PATCH_Y), two_eye_masks, True),
    ]


def turn(clock_deg: float, x, y):
    """Viewer coordinates to disc coordinates for a sector at clock_deg; turn(-c, ...) goes back."""
    c, s = math.cos(math.radians(clock_deg)), math.sin(math.radians(clock_deg))
    c, s = (round(c), round(s)) if clock_deg % 90 == 0 else (c, s)
    return c * x + s * y, -s * x + c * y


@dataclass
class Planned:
    block: Block
    vx: np.ndarray  # viewer position of every lit cell, in the block's table order
    vy: np.ndarray
    masks: np.ndarray  # (lit cells, nv, nh)
    power: np.ndarray  # light asked for per lit view, per cell
    view_power: np.ndarray  # |FFT2|^2 of the planned tables, (lit cells, n, n)


def plan_sector(sector: Sector, bits: int = 4, pick=None) -> Planned:
    """Plan one sector. pick(vx, vy) -> bool keeps only some cells (for checks); the rest stay dark."""
    setup = sector.setup
    x0, x1, y0, y1 = sector.box
    corners = [turn(sector.clock_deg, x, y) for x in (x0, x1) for y in (y0, y1)]
    bx0, by0 = (min(c[i] for c in corners) for i in (0, 1))
    bx1, by1 = (max(c[i] for c in corners) for i in (0, 1))
    nx, ny = (int(round(d / setup.cell_mm)) for d in (bx1 - bx0, by1 - by0))
    X, Y = np.meshgrid(bx0 + (np.arange(nx) + 0.5) * setup.cell_mm, by0 + (np.arange(ny) + 0.5) * setup.cell_mm)
    vx, vy = turn(-sector.clock_deg, X.ravel(), Y.ravel())
    masks = sector.masks(setup, vx, vy)
    k = masks.reshape(len(vx), -1).sum(1)
    power = 0.75 / np.maximum(k, 1) if sector.per_cell_light else np.full(len(vx), 0.75 / max(1, int(k.max())))
    lit = k > 0
    if pick is not None:
        lit &= pick(vx, vy)
    idx = np.nonzero(lit)[0]
    U, P, _ = plan_cells(setup, masks[idx], vx[idx], vy[idx], p_view=power[idx])
    places, steps = setup.lattice()
    eyes = tuple(tuple(float(v) for v in turn(sector.clock_deg, *p)) for p in places)
    block = Block(bx0, by0, setup.cell_mm, setup.nh, setup.nv, eyes, steps, lit.reshape(ny, nx), phase_codes(U, bits))
    return Planned(block, vx[idx], vy[idx], masks[idx], power[idx], P)


def gate_atlas(medium: Medium = DVD, bits: int = 4, pick=None) -> tuple[Atlas, dict[str, Planned]]:
    """The whole disc. pick(vx, vy) samples the sector cells; the rings are always complete."""
    sectors = gate_sectors(medium)
    setup = sectors[0].setup
    planned = {s.name: plan_sector(s, bits, pick) for s in sectors}
    atlas = Atlas(medium, bits, setup.torus, setup.lam0_um, setup.lamp_mm, setup.eye_mm,
                  [p for ring in RINGS for p in fan_patches(ring)], [p.block for p in planned.values()])
    return atlas, planned


VIEWER_NOTE = """GATE DISC - full parallax test, {medium}

SET UP
1. Dark room. Disc flat on a table, label side down. Lamp 30 cm straight above the hole, facing down, on a stand.
   It must not move. Green LED for everything, plus a white torch for sector C.
2. Eye or camera 50 cm above the disc. "Head 7 cm toward you" is measured from right above the hole.
3. The four picture sectors are at 6, 3, 12 and 9 o'clock. Turn the disc to bring one to 6 o'clock:
   A at the start, B after a quarter turn clockwise, C after a half turn, D after a quarter turn the other way.

FAN RINGS (do these first, with sector A at 6 o'clock)
Lock exposure, focus and white balance. Green LED. Take five photos, head in the middle, 5.6 / 6.3 / 7.0 / 7.7 /
8.4 cm toward you. The inner ring is at the far side, the outer ring at your side. Each has 13 patches.
The bottom (middle) patch should always light at 7 cm. Note how far to each side patches still light.
The thin ring at the rim must stay dark. If it glows like the fan, the disc or the lamp is wrong.

A. LADDER: four squares. Top left is lit in 1 direction, top right in 9, bottom left in 25, bottom right in 99.
   Head still, 3.5 cm toward you, then move around. Which squares can you see?
B. FULL SCENE: a cross in front of a square frame. One eye. Move left/right AND toward/away: the cross should
   move against the frame both ways.
C. THREE STEPS: the same scene, up/down in three steps (head 0, 3.5 and 7 cm toward you). White torch, then green.
D. TWO EYES: three patches. Both eyes 3.5 cm toward you, about 6.5 cm apart. Close one eye at a time: the left
   eye should see the left patch and the square, the right eye the right patch and the square.
"""


BD_NOTE = """
BLU-RAY: WHAT IS DIFFERENT
Lamp, eye and head positions are the same as for the DVD. The bytes are shorter, so the sides fade less.
- Before burning: a rewritable disc must be formatted WITHOUT spare areas (12,219,392 sectors, 25.03 GB).
  With spare areas the whole picture sits in the wrong place.
- Fan patches against the bottom one, in a photo:
      turns line up        30 degrees to the side 0.95   60 degrees 0.87
      0.6 um random error  30 degrees 0.75               60 degrees 0.42
      1.0 um random error  30 degrees 0.48               60 degrees 0.11
- If one side lights with the head nearer and the other side with it further away, the preset is a little off:
  3.5 mm of head shift is 0.041 um per turn.
- Hair-thin dark marks (about 0.05 mm) at 34.2 and 45.6 mm from the middle are not a fault. The disc's own error
  correction lines up from turn to turn there.

WHAT MEANS GO (green LED)
GO:       both 30 degree patches (left AND right) are at least 1/3 as bright as the bottom one,
          AND the bottom left square of sector A (25 directions) is visible,
          AND in sector B the cross moves against the frame left/right and toward/away.
NO-GO:    the 20 degree patches are dark while the bottom one is clear, or they smear over all five photos.
REPEAT:   the control ring at the rim lights like the fan, or nothing lights at all. Then check the format and
          the preset first.
A rewritable Blu-ray may be dim all over. That alone says nothing about a write-once BD-R: judge the patches
against each other, not against a DVD. If the disc is clear, a BD-R is worth burning.
"""


def viewer_note(medium: Medium = DVD) -> str:
    return VIEWER_NOTE.format(medium=medium.name) + (BD_NOTE if medium.atlas_id == 2 else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write the gate disc's phase atlas (DVD-R) and the viewer's note.")
    ap.add_argument("--out", type=Path, required=True, help="atlas file, for example gate.hbfp")
    ap.add_argument("--bits", type=int, choices=(4, 8), default=4, help="bits per phase (default 4)")
    a = ap.parse_args(argv)
    atlas, planned = gate_atlas(bits=a.bits)
    write_atlas(a.out, atlas)
    a.out.with_suffix(".txt").write_text(viewer_note(), encoding="utf-8")
    cells = ", ".join(f"{k} {len(p.vx)}" for k, p in planned.items())
    print(f"wrote {a.out} ({a.out.stat().st_size / 1e6:.1f} MB; lit cells: {cells}) and {a.out.with_suffix('.txt')}")


if __name__ == "__main__":
    main()
