# Full parallax (experimental, M5.6)

Status: design and offline simulation only, 2026-12-17. Nothing is built, burned or wired into the app.
The research behind it is in `handoff-assets/full-parallax.md` (main checkout, not tracked). The simulator is
`scripts/sim_full_parallax.py`, with its checks in `tests/test_sim_full_parallax.py`.

Goal: a burned disc whose picture changes when the head moves left/right **and** toward/away (up/down
in the owner's words), under one fixed lamp above the hub.

## Summary

- **Encoder:** a new `IDiffractionLayout`, `full-parallax`. Each ~0.2 mm cell (hogel) writes a binary
  zone-plate pattern that sends light to every view (eye position) that should see the cell lit, and none
  to the others. The cell's carrier is mostly across the track (f_r 0.04–0.54 /µm on DVD-R), so the
  *radial* angle carries the toward/away views. The eye's left/right offset adds the along-track part
  (|f_t| ≤ 0.18 /µm).
- **Simulator:** it reproduces the Track Alignment Test disc. All ten ring angles agree within 0.5° of the
  layout values (ring 9 at 17.5°, ring 1 at 0.3°). The 2.3/3.2/4.7 µm rings keep 48/67/88 % of the light
  (spec: 47/68/84 %). The owner's reading of the disc (ring 9 clear, rings 3 and 6 faint) fits a random
  burner wander of 0.4–1.0 µm rms per turn.
- **Prediction (DVD-R, lamp 300 mm, green LED, 9×11 views over 56×70 mm at 500 mm):** every view is
  told apart (left/right and toward/away). Contrast is ~3.6:1. A lit cell gives **0.004 η**, which is
  about 1/130 of a Direction Test digit. In white light 34 % of the views mix with the next row.
- **Biggest risk: brightness, not direction.** A cell that is lit in k views gives each view 1/k of its
  light. Stage 1 below measures the visible k first.
- **BD-R (lamp 110 mm):** contrast 13:1 in green. White light is hopeless for the rows there (91 % of
  views mixed). It waits on BD-R calibration and the shuffle check.

## Geometry

Disc coordinates are in mm: x to the right, y toward the viewer (6 o'clock = +y), z up from the data side.
The lamp L sits on the disc axis at height H_L. The eye E is at height H_E = 500 mm, at a head position
(e_x, e_y).

A cell at P sends the lamp's light of wavelength λ into the eye when its spatial frequency (disc plane,
cycles/µm) is

    G_req(P, E, λ) = (t(E − P) − t(P − L)) / λ,   t(·) = tangential part of the unit vector

This is the grating equation on both axes, in reflection. Split at P into across-track
f_r = G·r̂ and along-track f_t = G·t̂:

- Because the lamp is on the axis, P − L is purely radial. **f_t therefore comes only from the eye's
  sideways offset** from the radius through P: f_t ≈ (e_x-offset / 500 mm) / λ. A ±28 mm head swing gives
  ±0.11 /µm, and up to 0.18 /µm for cells ±10 mm off the centre line.
- f_r sets the toward/away angle. With the lamp at 300 mm, a cell at r = 40 mm needs f_r ≈ 0.38 /µm.
  Moving the head 7 mm toward the viewer changes f_r by ≈ 0.026 /µm.

Medium limits (word = the smallest unit a layout can set):

| | track pitch | word along track | Nyquist f_r | Nyquist f_t |
|---|---|---|---|---|
| DVD-R (AZO preset) | 0.74 µm | 2.133 µm (16 channel bits) | 0.676 /µm | 0.235 /µm |
| BD-R | 0.32 µm | 0.894 µm (12 channel bits) | 1.563 /µm | 0.559 /µm |

Lamp height. These are the carriers needed for a picture at x ±10 mm, y 31–51 mm and head positions
x ±28 mm, y 0–70 mm, at 530 nm ("ok" means under 90 % of Nyquist, and |f_r| ≥ 0.05 so the cells stay clear
of the lamp's mirror glint):

| lamp | \|f_r\| /µm | \|f_t\| max | DVD-R | BD-R |
|---|---|---|---|---|
| 110 mm | 0.36–1.02 | 0.18 | no | ok |
| 200 mm | 0.13–0.69 | 0.18 | no | ok |
| 250 mm | 0.08–0.60 | 0.18 | ok | ok |
| 300 mm | 0.04–0.54 | 0.18 | glint close | (f_r too low) |

**DVD-R: lamp 250–300 mm.** The owner's rig is at 300 mm. At 300 mm the far head row (y = 70) sees the
lamp's glint at r ≈ 0.375·e_y = 26 mm, just inside the picture's inner edge. So either centre the
picture at r ≈ 45 mm, or stop the head box at y ≈ 60 mm.
**BD-R: lamp 110–200 mm.** The short distance is what the mitaki BD-R result used.

## Input: views

The encoder takes a grid of N_h × N_v views. View (a, b) is what an eye at
E_ab = E_00 + (a·Δx, b·Δy) at height H_E sees of the disc plane: a camera at E_ab looking at the
disc, with the picture plane = the disc. This is the classic holographic stereogram. A cell P is lit in
view (a, b) with brightness I_ab(P) = view_ab(project(P → E_ab)). The simulator uses binary masks, but
grey works the same way (the targets become √I).

- **View spacing** must be at or below the blur spot of one view, otherwise the picture blinks off
  between views. The spot is the lamp size, the pupil and the cell aperture combined: ~6 mm at 500 mm
  for a 5 mm lamp at 300 mm. Default Δx = Δy = 7 mm.
- **View count** = head box / spacing. The default is 9 × 11 over 56 × 70 mm, the same box as the Direction Test.
  The research's "about 11 × 7 views that really differ" is the same order.
- **Sources:**
  - **3D model:** `app/mesh_render.py` `render_textured_views` and `app/splat_render.py`
    `render_splat_views` today sweep one axis (`axis="yaw"|"pitch"`). Full parallax needs a
    yaw × pitch grid. Add `axis="grid"` with `pitch_views`, or call yaw sweeps once per pitch row, with
    yaw_ab = atan(e_x / H_E) and pitch_ab = atan((e_y − y_c) / H_E). Render small views (256 px is plenty
    for 0.2 mm cells over a 20–40 mm picture).
  - **Picture + depth:** warp the picture by depth for each (a, b). This is the same step as
    `app/parallax.py` uses for one axis, applied on both axes.
  - **Simple shapes** (test discs): masks straight from geometry, as `Scene.seen` in the simulator does.

## Encoder (per cell)

For each cell, plan a complex view table, then binarise it on the disc's real spiral.

1. **Lattice.** Write the zone-plate phases of three eye positions:
   `c00(x) = (|x − L| + |x − E_00|)/λ0`, and the steps `p1 = c(E_10) − c00` and `p2 = c(E_01) − c00`
   (`cycles()` in the simulator; the same formula as `DirectionTestLayout.Cycles`). Slot (a, b) of a
   periodic n × n table (n = 32) then means "send light toward view (a, b)" (frequency
   g00 + a·u + b·w, see `cell_lattice`).
2. **Plan (Python, numpy).** Target amplitude √p_view on the lit views and 0 on unlit views inside the head
   box plus a 2-view guard band. It is also 0 on the table slots whose **twin order** (a binary pattern has
   both ±1 orders) would land on the box. All other slots are free: their light goes outside the box. A
   30-iteration IFTA (phase retrieval) finds U = exp(i·arg Z) on the table. p_view = 0.75 / (most lit
   views of any cell).
3. **Write (C#, per code word).** At the word's centre x:
   `byte = Light if cos(2π·(−c00) + arg U[−p2 mod 1, −p1 mod 1]) ≥ 0 else Dark` (Light 0x92 / Dark 0xA5,
   as in the other layouts). The first diffraction band of sign(cos(φ0 + ψ)) is exactly (2/π)·e^{iψ}.
   So the planned light per view is |FFT2(U)|² × (2/π)². Cells that no view sees are all Dark.

This is the Direction Test layout generalised: there a block is shared by the views that see it, and each
view gets its own zone-plate. Here the IFTA does the sharing, so the views do not interfere.

### Engine side

- `cli-patch/FullParallaxLayout.cs` (new, GPL like the other patches). It reads a **phase atlas** written
  by the app:
  - header: magic `HBFP1`, λ0, H_L, H_E, cell size, grid origin and size, n, E_00, Δx, Δy, N_h, N_v;
  - then one n × n uint8 phase table per cell, with a zero-length flag for dark cells.

  At 40 × 40 mm and 0.2 mm cells that is 40 k cells × 1 KB = 40 MB. 4-bit phases halve it. Per word, the
  layout computes three square roots and one lookup, which is the same cost as the Direction Test.
- **Own command**, not a flag: `Disc3DLab full-parallax --atlas F --preset P --out ISO` (pattern of
  `RunDirectionTest`). The CLI ignores unknown flags, so an older worker would quietly build a
  different disc from `--layout full-parallax`. Add `full-parallax` to `ALLOWED["holostudio3d"]` in
  `app/render_worker.py` and to the matching list in `worker/holoburn_worker.py`; tests already check that
  the two lists match.
- The IFTA stays in Python (`app/full_parallax.py`, lifted from the simulator). It takes well under a minute
  for 10 k cells with numpy, and it is where the tests and the preview live.

## App: UI, REST, MCP, worker, preview

- **UI:** 3D Hologram → Parallax: add **"Full parallax (experimental)"** next to Horizontal / Vertical.
  Extra fields when chosen: lamp height (default 300 mm DVD-R, 150 mm BD-R) and head box (default
  56 × 70 mm, 7 mm steps).
- **REST:** `parallax_axis=full` on `/api/generate/hologram` (form field, as with `vertical`). It is stored in
  `project.json` and rejected for CD-R. BD-R is rejected until BD-R calibration and the shuffle check pass
  (see Stage 3). Modes: 3D model and Picture + Depth. Frames/SBS have no second axis.
- **MCP:** `generate_hologram` takes `parallax_axis: "full"` and `lamp_mm`.
- **Worker offload:** the N_h × N_v view renders go through `app/render_offload.run_frames` as one
  `FrameRender` with a yaw/pitch list (99 renders at 256 px). The IFTA and atlas run on the server. The
  ISO build runs on the worker as usual (`full-parallax` command).
- **Preview:** the simulator's fast model (`fast_render`) draws "what one eye sees" for a grid of head
  positions under a green LED and under white light (see the contact sheets below). It shows the
  expected contrast, and it shows where white light mixes the rows. This replaces the usual single
  preview for this mode.

## Simulator

`scripts/sim_full_parallax.py` (numpy, Pillow for the sheets) has two models:

- **exact (word level):** it walks the real spiral of the measured DVD-R preset word by word, asks a
  layout for each word, fills the ~15 % of words no layout controls (sync, ID/IED/CPR_MAI, EDC, PI/PO)
  with random contrast, adds burner wander per turn, and takes the far field as a direct Fourier sum. A
  word is a box one word long and one mark wide.
- **fast (view lattice):** light per view = |FFT2(U)|² × word box × table sample-and-hold × wander loss ×
  (controlled share)², blurred by lamp, pupil and cell. It also counts the twin order, plus a measured
  background.

How it was checked:

| check | result |
|---|---|
| Track Alignment ring angles, rings 1–10 (exact model, L at 12 o'clock and R at 3 o'clock) | sim 0.3 / 5.6 / 24.8 / 1.7 / 11.9 / 32.8 / 2.5 / 8.4 / 17.5 / 3.7°; table 0 / 6 / 25 / 2 / 12 / 33 / 2 / 8 / 17 / 4° |
| Littrow tilt at 550 nm | 5.3–6.3° on all rings (the ring lights in the lamp's mirror region, as photographed) |
| word-grid loss on 2.3 / 3.2 / 4.7 µm chops vs the 50 µm ring | 48 / 67 / 88 % (spec 47 / 68 / 84 %) |
| scrambled-phase segments | < 2 % of the ordered segments' peak (the control works) |
| wander that fits "ring 9 clear, 3 and 6 faint" | 0.4–1.0 µm rms per turn (σ = 0.6 used below) |
| wander loss formula exp(−(2πσf_t)²) vs exact | DVD 0.923 vs 0.936; BD 0.877 vs 0.885 |
| fast vs exact light into lit views, 8 cells | DVD 0.94–1.04; BD 0.93–0.95 |
| background between views | exact 7.7e-5 η per frequency sample on DVD. That is 5× the uncontrolled-word floor; the rest is 3rd/5th harmonics. The fast model takes the measured value. |

**What the validation proves and what it does not.**
- It proves that the spiral sampler, the Fourier sum and the ring geometry agree with the layout code. It
  also proves that the angles the owner saw (ring 9 at ~17°) follow from the along/across carrier split,
  and the same split is what full parallax uses.
- It does not prove brightness. "Clear" and "faint" are a judgement written into `fit_sigma`, so the
  wander estimate is a range, not a measurement.
- Mark/land polarity, the real EFMPlus pit shapes and BD-R's interleave are not modelled.

### Direction Test v2 predictions (disc burned 2026-12-15)

These come from `python scripts/sim_full_parallax.py direction`. Head positions are where each digit
lights, at 500 mm, lamp at 300 mm, with a 3 mm lamp and a 4 mm pupil.

| digit | green LED | white torch (fixed) |
|---|---|---|
| 1 (top-left patch) | x −30…−26, y 0…7 | x −30…−26, y −12…16 |
| 5 (centre) | x −2…2, y 35…41 | x −2…2, y 25…48 |
| 9 | x 26…30, y 70…75 | x 26…30, y 62…80 |
| strip 1 / 3 | x 1…9, y 0 / 70 | x −16…21 (rainbow along x), y 0 / 70 |

- Expected result: in green the three rows are separate patches about 6 mm tall. In white each row
  stretches into a ~28 mm rainbow toward/away, so the rows nearly touch and blur together as the head
  moves.
- A **hand-held torch** next to the eye (v1) moves the lamp with the head. Every digit then lights at a
  much smaller head offset (the sim gives ~0.4× the head spacing; the owner's estimate was lamp 1 cm =
  head 1.7 cm). That is why v1 showed all digits and settled nothing.
- If the v2 video shows this, the vertical-axis physics is confirmed on DVD-R.

### Contact sheets

Run `python scripts/sim_full_parallax.py sheet --medium dvd --out DIR`; it takes ~100 s. The output is
`dvd-intended.png`, `dvd-green-led.png`, `dvd-white.png` and `dvd-result.json`. Use `--medium bd` for BD-R. The
scene is the Direction Test side-2 object: a cross 15 mm in front of the disc and a square frame 15 mm
behind it, 9 × 11 views, picture 20 × 20 mm at y = 41 mm.

| | DVD-R green LED | DVD-R white | BD-R green LED (lamp 110) | BD-R white |
|---|---|---|---|---|
| views matched to the right view | 100 % | 66 % (all within one) | 100 % | 18 % (91 % within one) |
| row mix-ups | 0 | 0.34 rows | 0 | 0.91 rows |
| contrast lit : unlit cells | 3.6 : 1 | 3.1 : 1 | 13.3 : 1 | 9.2 : 1 |
| light from a lit cell | 0.0038 η | 0.0024 η | 0.0045 η | 0.0028 η |

η = 1 is an ideal 50 % binary grating filling the cell. Track Alignment rings are ~0.6 η, and a Direction
Test digit (k = 1) is ~0.5 η.

## Brightness budget (the main risk)

Brightness per view is about 0.75 · q² / k_max · wander loss, where q = 0.85 is the controlled share on
DVD. A test scene of thin strokes is lit in up to 91 of 99 views, which gives 0.004 η. The
estimates by k:

| views per cell k | η per view (DVD, green) |
|---|---|
| 1 (Direction Test digit) | ~0.5 |
| 9 | ~0.055 |
| 25 | ~0.02 |
| 99 | ~0.005 |

Nobody has measured where on this scale a picture stops being visible under the owner's lamp. That
is why Stage 1 below burns a ladder of k before any scene. Ways to win light back:
- a smaller head box: fewer views, at the cost of less parallax;
- per-cell normalisation (p_view = 0.75 / k_i instead of / k_max), which brightens sparse cells;
- a brighter, smaller lamp: a narrow green LED or a 532 nm laser pointer through a diffuser;
- BD-R: its background is 8× lower and its contrast 13:1.

## Risks

1. **Brightness** (above). Severity high, confidence high that it is the limit.
2. **Burner wander.** Proven: ring 9 (f_t ≈ 0.04 /µm, f_r 0.34) survives. Guessed: σ 0.4–1.0 µm.
   Full parallax needs f_t up to 0.18 /µm, which loses 37 % of the light at σ = 0.6 and 72 % at σ = 1.0
   on the outermost columns. That gives uneven brightness across left/right views. A steady slip per
   turn (not modelled in the sheets; `turn_errors(slip=…)` exists) would shear the picture.
3. **Background:** the 3rd/5th harmonics and the uncontrolled words limit DVD contrast to ~3.6 : 1.
   Improving it means 3-level or multi-word patterns, which need engine work.
4. **White light:** the rows mix (34 % on DVD), so the mode needs a green lamp. The UI and the docs must
   say so.
5. **Lamp glint** near the inner picture edge at 300 mm: place the picture outward.
6. **Model gaps:** pit polarity, EFMPlus state and real mark shapes are not modelled (they scale
   brightness, not direction). The DVD ECC layout is modelled from the standard. BD-R's interleave is a
   13 % random placeholder.
7. **BD-R calibration** is unsolved (the geometry fit only covers 42.3–42.6 mm), and the shuffle fix
   8dd4624 is unchecked. No BD-R burn until both pass.

Proven by a disc: the across-track carrier with the lamp above the hub lights on DVD-R (Track Alignment
= GO), and the ring angles match the model. Pending: the toward/away separation on DVD-R (Direction Test v2
video). Guessed: wander σ, visibility threshold, BD-R behaviour.

## Staged plan

The DVD-R AMBER-1 spindle has 31 blanks left; BD-R blanks are scarce. Every stage uses the measured preset
(never a generic one).

**Stage 0: no burn.** Review the Direction Test v2 video against the table above.
- GO: in green, digits 1/4/7 (one column) light at separate head heights about 35 mm apart, each about
  ≤ 12 mm tall, and the left/right columns separate too. In white the rows smear or touch.
- NO-GO: rows do not separate even in green, or digits light at clearly different places from the
  table (> 15 mm off). Then fix the model first (lamp height, polarity), re-predict, and do not build
  the encoder.
- INCONCLUSIVE (filmed with a hand-held light, or no green lamp): ask for a reshoot. It costs no disc.

**Stage 1: one DVD-R, the brightness ladder plus one scene.** Build `full-parallax` behind a CLI command
only (no UI), with simple-shape views from Python. One side holds:
- (a) four 10 × 10 mm patches of a plain square, lit in k = 1, 9, 25 and 99 views (3×3 and 5×5
  boxes centred on the head position 0, 35);
- (b) the cross-and-frame scene of this spec at 9 × 11 views;
- (c) one Direction Test digit as the reference.

Burn one disc and film it with the lamp at 300 mm, the green LED, and the head swept on the 7 mm grid.
- GO to Stage 2: the k = 25 patch is visible in green from all its views, and in (b) the cross visibly
  moves against the frame both left/right and toward/away (the sheets predict about one stroke width).
- PARTIAL: only k ≤ 9 is visible. Shrink the head box to 3 × 3 … 5 × 5 views and use per-cell
  normalisation, then build one more disc with a k = 9-class scene before any app work.
- NO-GO: k = 9 is invisible, or the views do not separate in green. Stop the DVD path and write up why.

**Stage 2: app integration, still DVD-R.** Add the UI option, REST/MCP, worker allow-lists and the preview,
for a 3D-model source. Burn one disc of a real model picked for few lit views per cell (an outline or a
sparse object).
- GO = the owner sees the parallax both ways without being told where to look.

**Stage 3: BD-R.** Only after the BD-R calibration fits the whole radius and a plain BD-R hologram reads
back clean through the shuffle fix (an existing task, not part of this one). Burn one BD-R with the
Stage 1 ladder at lamp 150 mm.
- GO = contrast is visibly better than DVD-R (the model predicts 13:1 against 3.6:1) and k = 25 is
  visible.

Worst case is 3 DVD-R and 1 BD-R.

## Tests (when built)

- `tests/test_sim_full_parallax.py` today checks the ring angles, the word-grid loss, the DVD ECC share,
  the spiral sampler, the Direction Test green/white rows and the lamp table. It runs in under 1 s.
- When `app/full_parallax.py` exists:
  - the atlas round-trips;
  - the planned cells keep ≥ 90 % of lit-view light when checked word by word (the `spot_check`
    ratio);
  - the allow-lists contain `full-parallax`;
  - `parallax_axis=full` is rejected for CD-R and BD-R.
