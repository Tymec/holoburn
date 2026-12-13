# Vertical parallax (1.4.0)

Status: options 1 and 2 are implemented (`app/parallax.py`, `app/static/parallax.js`); the view
direction still needs the owner's check on a real disc. 2026-12-13. Covers options 1–3 of the parallax study. Full parallax
(option 4) and the Disc Composer (M2) are out of scope.

## Background

Today every hologram has horizontal parallax only. The engine picks a view at each point
from the along-track grating period (`Diffraction.cs:258-261`), and the views it renders
step in yaw only (`StereoPair.cs:736`). Tilting the disc up or down changes only the
colour. A monochrome LED does not change that.

The tracks run in circles. Where a picture sits at 12 o'clock the tracks there run left
to right, so tilting left/right changes the view. Turn the disc a quarter turn and the
same picture sits at 3 or 9 o'clock, where the tracks run top to bottom: now tilting the
disc toward or away from you changes the view. Options 1 and 2 use that, with no engine
change.

**Open check (owner):** turn an existing horizontal-parallax disc a quarter turn, lamp
above, and tilt it toward/away. If the views change as they did left/right, option 1 is
confirmed. The result also decides the view order (see "View order").

## Option 1: Vertical layout (quarter turn)

The generator turns its inputs 90° so the disc is meant to be viewed turned a quarter
turn. The picture is upright when the disc is held that way, and the images change when
you tilt the disc toward or away from you.

Applies to:
- **Tilt** (`/api/generate/tilt`): rotate each placed 120 mm canvas 90° (after
  `_place_tilt_image`, so width/move/rotate keep their meaning on screen).
- **Frames** and **SBS / L+R** (`/api/generate/hologram`, modes `frames`, `sbs`, `two`):
  rotate every frame 90° before `--frames` / the stereo pair.
- **Picture + Depth** (mode `depth`): rotate the picture and the depth map together. The
  CLI's depth-to-views step then shifts the relief along what will be the vertical axis.

Placement (`move_x`, `move_y`, `width`, `upright_bottom`, `copies`) is given as the user
sees it on the turned disc; the server rotates the vector with the image. On a vertical
hologram, Move 0, 0 is 3 o'clock. Move X (toward the rim) is limited to ±30 mm and Move Y to
±40 mm: the engine's own limits, turned. With Upright Bottom, the two copies sit at 3 and
9 o'clock, both upright. A small Tilt picture works best left or right of the hole; above or
below it, the tracks still run left to right.

After the build the server turns `*-map.png` and `*-views.png` to the viewed side up and
rewrites the viewing steps in `*-key.txt`.

## Option 2: Vertical-only parallax from 3D (VPO)

For 3D models and Gaussian splats, render views that step in **pitch** instead of yaw,
then turn them 90° like option 1 and pass them as `--frames`.

- `render_textured_views` (`app/mesh_render.py`) and `render_splat_views`
  (`app/splat_render.py`) get `axis: "yaw" | "pitch"`. With `pitch` the `turn` range
  steps the camera pitch around the chosen `pitch`; yaw stays fixed.
- Model mode without the Python renderer (the CLI's own `--model` path) cannot step pitch.
  With vertical parallax the server always uses the Python renderer for models.
- The disc then has vertical parallax only: no horizontal stereo. The UI says so.

## API

One new form field on `/api/generate/hologram` and `/api/generate/tilt`:

- `parallax_axis`: `horizontal` (default, today's behaviour) or `vertical`.
- Rejected with 400 for modes that have no views (`test-patches`) and for BD-R paths until
  checked on BD-R. 2D Art and Zoetrope do not take it.
- Stored in `project.json`, so Reopen in Studio and `.holoburn` bundles keep it.
- MCP: `generate_hologram` and `generate_tilt` take `parallax_axis`; the tool
  descriptions say how to view the disc.

## UI

- 3D Hologram and Tilt get a seg **Parallax: Horizontal | Vertical**, with a `?` to a new
  Help topic "Vertical parallax".
- With Vertical: the disc layout preview and the live preview draw the disc turned a
  quarter turn, so the picture is upright on screen; the preview's tilt control moves the
  view vertically. The Physical LED preview puts the lamp above or below.
- A visible hint under the seg: "View the disc turned a quarter turn, lamp above. Tilt it
  toward or away from you to change the view." For 3D: "Vertical only: no left/right
  stereo."
- ISOs & Burn cards show a "Vertical" tag on vertical discs.

## View order

With the quarter turn, views that ran left to right run top to bottom or bottom to top,
depending on which way the disc is turned. Fixed rule: the picture is upright with the
disc turned **clockwise** a quarter turn, and view 1 shows with the top edge tilted
**away** from the viewer. The owner's quarter-turn check confirms the direction; if it is
the opposite, reverse the frame list, not the rotation.

The order lives in one place: set `VIEW_1_TOP_EDGE_AWAY` in `app/parallax.py` to `False` to
reverse it for every mode. The derivation is in that file's docstring. Holograms are passed
to the engine last view first; Tilt images keep their order, because the engine gives image 1
the smallest tilt. Pictures with a depth map get their views from the engine, so there the
switch uses `--swap`. The lamp goes above the disc, or below it when Swap is on.

## Option 3: Track-alignment test disc

Measures how well consecutive turns of the spiral line up across the radius. True full
parallax needs that alignment, so this gates option 4.

- New C# `IDiffractionLayout` in `cli-patch/` (built into `holostudio3d` like
  `seam-feather.patch`). It writes rings whose marks repeat once per turn (track
  modulated), plus a sweep of tangential chop lengths from 2 to 50 µm. It picks bytes from
  the spiral model's turn index.
- Exposed as a test-disc mode next to the 12-Ring Rainbow Test Disc: **Track Alignment
  Test** (DVD-R only for now), with a printed key that says which ring is which chop length.
- Reading the result: rings with a sharp, stable radial colour band mean turn-to-turn
  phase is held at that chop length; smeared rings mean it is not. The owner logs it in
  Batches with a photo.
- Needs 1–2 DVD-R burns. Physics notes: slanted ~1 µm gratings need ≤0.04 µm/turn phase
  accuracy; low-frequency radial carriers relax that to ~0.1–0.2 µm; DVD radial frequency
  is capped at 0.676 µm⁻¹.

## Tests

- Unit: rotation of placed tilt canvases, frames and depth pairs (pixel at a known corner
  ends up at the expected corner); move vector rotation; `parallax_axis` validation;
  pitch-stepped renders differ from yaw-stepped ones; project.json round-trip.
- E2E (local only, never on the production server): build one vertical Tilt ISO and one vertical model ISO
  as dry runs; check the preview turns.

## Order of work

1. Option 1 (server + UI + Help + preview), tests.
2. Option 2 (renderers + UI hint), tests.
3. Option 3 (C# layout, test-disc mode, Help topic). Owner burns and reports.
4. CHANGELOG, bump to 1.4.0. The owner tags.
