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
- The views are rendered as the job's first step, here or on the render worker, and
  `run_frames` (`app/render_offload.py`) turns them right after. The request only names the
  turned files. It takes their aspect as 1, because rendered views are square.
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

### Design note

Built as `cli-patch/TrackAlignmentLayout.cs` (the layout) and `cli-patch/track-alignment.patch` (the
hooks: `IDiffractionLayout.ByteAt(sample)`, which hands a layout the spiral angle, and the
`track-alignment-test` command). It is a command of its own, not a flag on `diffraction-test`,
because the CLI ignores unknown flags: an older render worker would otherwise return the rainbow
disc without an error. An older worker refuses the new command and HoloBurn builds locally.

**Pattern.** With `t` = spiral angle / 2π (so `floor(t)` is the turn index), a test ring writes the
light byte (0x92) when `frac(M · t + φ · t) < 0.5` and the dark byte (0xA5) otherwise. `M` is a whole
number per ring, so two neighbouring turns at the same place on the disc differ by exactly `φ`
repeats, with no seam where a turn ends. This is a slanted grating: one period along the track
(twice the chop length) and one across it (track pitch / φ).

**Which radial periods are possible.** Turns sample the radius every 0.74 µm, so `φ` only counts up to
half a repeat per turn: radial periods from 1.48 µm (0.676 µm⁻¹) upward. A finer one folds back to a
coarser one. `φ = ±1/4` (2.96 µm, 4 tracks) was chosen because:
- it is clear of the normal track-pitch rainbow: green shows at about 5° of disc tilt, and the next
  copy of the carrier, at 3/4 of the track frequency, only starts at about 13°;
- a steady slip of the turns moves `φ`, and 1/4 is the middle of the range, so the slip can be read in
  both directions up to half a chop length per turn. At 1/2 the two directions look the same.

**Why chops.** A pattern that only changes from turn to turn needs no alignment along the track. The
chop adds that need: turns that are off by `e` µm are off by `e / (2 · chop)` repeats. Chop length
means one stretch of one byte, half a repeat. One byte is one 16-bit code word, 2.13 µm, so that is
the floor. At exactly that length the pattern beats with the word grid and the phase is lost over a
narrow band of radius, so the shortest ring uses 2.3 µm. The rest are spaced evenly on a log scale:
3.2, 4.7, 7, 10, 15, 23, 34 and 50 µm.

**Rings and controls.** Same ring positions as the rainbow disc. L segments (`φ = +1/4`) at 12 and 6
o'clock, R segments (`φ = −1/4`) at 3 and 9 o'clock.

| Ring | Content | Why |
|---|---|---|
| 1 | Turns only, no chop | Must show a colour whatever the alignment. If not, the disc proves nothing. |
| 2–10 | Chops of 15, 3.2, 50, 7, 2.3, 34, 10, 4.7, 23 µm | The sweep. Mixed order, so an error that grows with radius doesn't look like a chop limit. |
| 11 | 0x92 along the track | Shows that marks and light are fine: flashes left/right, not toward/away. |
| 12 | Plain random mix | Shows what the bare track does. Carries the L and R letters. |
| Between L and R | The same chops, with a random phase per turn | What a ring looks like when the turns don't line up. |

**Reading it.**
- L and R at the same tilt: no slip. Different tilts: each turn slips by a steady
  `chop / 2 · (R − L) / (R + L)`. That is an error in the disc preset, not in the burner.
- No band, like the scrambled segment: random wander. In the model the band falls to half its
  brightness when the wander reaches about 0.27 of the chop length (rms).

**Limits.**
- **It can fail option 4 but not pass it.** The 2.3 µm ring still shows a band with about 0.6 µm rms of
  wander. Option 4 with slanted ~1 µm gratings needs 0.04 µm. With the lamp above the hub the
  limit is much looser, about 1 µm: see [full-parallax.md](full-parallax.md). Going finer means
  placing single marks, which depends on the mark/land polarity, and the drive picks that itself in
  every sync frame. That needs a different disc.
- **The contrast is unknown.** Because of that polarity, the band comes only from 0xA5 and 0x92
  reflecting a different amount on average. They do look different on discs, but how bright the
  radial band is can't be computed here. That is what ring 1 is for.
- **The preset matters.** A picture that twists by 1 mm along the track over 10 mm of radius means a slip
  of 0.074 µm per turn. With an uncalibrated preset, the short chops can shift colour or show fringes
  although the burner is fine.
- The shortest chops are only one to two code words long, so the steps of the word grid blur them: the band
  should have about 47% of the long chops' brightness at 2.3 µm, 68% at 3.2 µm and 84% at 4.7 µm.
- Headers, parity and sync words (about 15% of the track) can't be set. They only dim the band.
- One disc is one burner, one blank and one speed.

## Direction Test disc

The Track Alignment Test passed, so there is a second disc: **Direction Test** (`cli-patch/DirectionTestLayout.cs`,
command `direction-test`, DVD-R only). With one lamp on the disc's axis, nine digits light from 3 x 3 head
positions and a cross floats in front of a frame. It asks whether one DVD-R can change with both left/right and
up/down head movement; the key that comes with the ISO says how to read it.

## Tests

- Unit: rotation of placed tilt canvases, frames and depth pairs (pixel at a known corner
  ends up at the expected corner); move vector rotation; `parallax_axis` validation;
  pitch-stepped renders differ from yaw-stepped ones; project.json round-trip.
- E2E (local only, never on the production server): build one vertical Tilt ISO and one vertical model ISO
  as dry runs; check the preview turns.

## Order of work

1. Option 1 (server + UI + Help + preview), tests.
2. Option 2 (renderers + UI hint), tests.
3. Option 3 (C# layout, test-disc mode, Help topic). Built; owner burns and reports.
4. CHANGELOG, bump to 1.4.0. The owner tags.
