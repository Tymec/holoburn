# Full parallax (experimental, M5.6)

Status, 2026-12-23: research and offline simulation, plus the engine layout. The planner, the phase atlas file
(`app/full_parallax.py`), the gate disc recipe (`app/full_parallax_gate.py`) and the layout with its own command
(`cli-patch/FullParallaxLayout.cs`, `holostudio3d full-parallax`) exist. CI compiles the layout and checks that it
gives the same bytes as Python. Nothing is burned or wired into the app. The simulator is
`scripts/sim_full_parallax.py`, the whole-disc check is `scripts/sim_gate_disc.py`, the tests are
`tests/test_full_parallax.py`, `tests/test_full_parallax_layout.py` and `tests/test_sim_full_parallax.py`.

Added 2027-01-01: the gate disc as a Blu-ray image (`app/full_parallax_bd.py`, checked by
`scripts/sim_gate_disc_bd.py` and `tests/test_full_parallax_bd.py`). See "The gate disc on BD-RE". Not burned yet.

## For the owner: the short version

**What it is.** Today a hologram changes when your head moves left and right. Full parallax also changes
when your head moves up and down (toward the disc or away from it). You look at a real little scene from
any side, under one fixed lamp above the hub.

**Does it look possible?** Yes, but nobody has shown good numbers.
- Two other makers say they have burned such discs, one on BD-R and one on DVD-R. These are their claims.
  We have not seen the discs, and neither published measurements.
- Our simulation agrees with it: on paper a DVD-R can do it for **one eye**, in **green light**, and dim.
- For **both eyes at once** a DVD-R is close to its limit. A BD-R has plenty of room.

**What can kill it.**
1. **Turns that do not line up.** Up/down needs no line-up at all. Left/right does. If each turn is off by
   about 1.3 µm at random, half the light is gone. No published measurement of this error was found.
2. **Brightness.** A spot that must be visible from 99 places gives each place only 1/99 of its light.

**What I would do next: test first.** Do not build the full feature yet, and do not drop it.
1. Look at the Direction Test v2 disc again, with a fixed lamp. No new disc needed.
2. Build only the small part that makes one test disc, and burn it on **one DVD-R**. It measures both
   risks at once and ends in a clear go or no-go.
3. Burn the same test on the BD-RE. It can be erased, so it costs nothing.
4. Only then use one BD-R.

**Cost in discs:** 1 DVD-R for the decision. If it is a go, about 2 more DVD-R and 1 BD-R.

**If it fails:** there is a version that never needs lined-up turns (see "Cheaper middle ways"). One place
on the disc then does left/right or up/down, but not both.

## How sure each number is

Every number below has one of these labels.
- **Computed**: from our own formula or simulator. Right only if the model is right.
- **Measured**: from a real disc or drive.
- **Claimed**: someone else says so. We did not check it.

## Geometry

Disc coordinates are in mm: x to the right, y toward the viewer (6 o'clock = +y), z up from the data side.
The lamp L is on the disc axis at height H_L. The eye E is at H_E = 500 mm, at head position (e_x, e_y).

A cell at P sends light of wavelength λ into the eye when its spatial frequency (cycles/µm) is

    G_req(P, E, λ) = (t(E − P) − t(P − L)) / λ,   t(·) = tangential part of the unit vector

Split it at P into across the track, f_r, and along the track, f_t:

- The lamp is on the axis, so P − L is purely radial. **f_t comes only from the eye's sideways offset**
  from the radius through P: f_t ≈ (offset / 500 mm) / λ. A head swing of ±28 mm gives ±0.11 /µm, and up to
  0.18 /µm for cells 10 mm off the centre line.
- f_r sets the up/down view. With the lamp at 300 mm, a cell at r = 40 mm needs f_r ≈ 0.38 /µm. Moving the
  head 7 mm changes it by about 0.026 /µm.

So **up/down is carried across the track and left/right along it.** This decides everything below.

What the track allows (computed; word = the smallest unit a layout can set):

| | track pitch | word along the track | limit for f_r | limit for f_t |
|---|---|---|---|---|
| DVD-R | 0.74 µm | 2.133 µm (16 channel bits) | 0.676 /µm | 0.235 /µm |
| BD-R, BD-RE | 0.32 µm | 0.894 µm (12 channel bits) | 1.563 /µm | 0.559 /µm |

Lamp height (computed; picture x ±10 mm, y 31 to 51 mm, head x ±28 mm, y 0 to 70 mm, 530 nm):

| lamp | \|f_r\| /µm | \|f_t\| max | DVD-R | BD |
|---|---|---|---|---|
| 110 mm | 0.36–1.02 | 0.18 | no | ok |
| 200 mm | 0.13–0.69 | 0.18 | no | ok |
| 250 mm | 0.08–0.60 | 0.18 | ok | ok |
| 300 mm | 0.04–0.54 | 0.18 | ok, glint close | ok, glint close |

- **Use 300 mm for both media.** On a BD a low lamp only keeps the picture clear of the glint. White light
  smears in proportion to f_r, so a *high* lamp smears less. The same lamp also makes DVD and BD directly
  comparable. (The old version of this spec said BD needs 110 to 200 mm. That is not a hard limit.)
- **Glint:** at 300 mm the far head row (y = 70) sees the lamp's mirror image at r ≈ 26 mm. Keep the picture
  outside that.

### The working design

| | value | label |
|---|---|---|
| Cell (hogel) | 0.2 mm: 270 turns on DVD, 625 on BD | chosen |
| Views | 9 left/right × 11 up/down, 7 mm apart at 500 mm (0.8° steps) | chosen |
| Viewing zone | 56 × 70 mm at 500 mm: 6.4° × 8° | computed |
| Size of one view | ~6 mm in green (5 mm lamp, pupil and cell together) | computed |
| Height of one view in white | ~28 mm up/down, as a rainbow | computed |
| Light of a lit spot per view | 0.004 η on DVD (η = 1 is an ideal grating filling the cell) | computed |

View spacing must not exceed the size of one view, or the picture blinks between views.

### Two eyes

**This is new, and the old design missed it.** The viewing zone is 56 mm wide, but two eyes are about 65 mm
apart. It is a one-eye design: move the head and it changes, but you do not see depth with both eyes at once.

A wider zone needs a finer pattern along the track (computed). "Kept" is what the word grid alone leaves at
the edge, before any turn error.

| half width of the zone | picture half width | f_t max | DVD: share of limit, kept | BD: share of limit, kept |
|---|---|---|---|---|
| 28 mm (one eye) | 10 mm | 0.181 | 77 %, 0.60 | 32 %, 0.92 |
| 34 mm (both eyes, head still) | 10 mm | 0.202 | 86 %, 0.52 | 36 %, 0.90 |
| 34 mm | 5 mm | 0.168 | 71 %, 0.65 | 30 %, 0.93 |
| 42 mm (both eyes, some movement) | 10 mm | 0.230 | 98 %, 0.42 | 41 %, 0.87 |
| 60 mm (comfortable) | 10 mm | 0.293 | impossible | 52 %, 0.79 |

So a DVD-R can prove the effect, and a small picture may work for two eyes. A comfortable two-eye picture is a
**BD-R job**.

## The key risk: do neighbouring turns line up?

A pattern across the track is made of many turns. Along the track, each turn may start a little early or late.
Run `python scripts/sim_full_parallax.py turns` (11 s) for everything in this section. All of it is computed.

Three kinds of error do different things:

| kind | example | what you see |
|---|---|---|
| **Independent** (σ): each turn is off by itself | start jitter | dims, stays sharp |
| **Adding up** (walk): each turn adds to the last error | clock drift | dims, and the view smears into the next rows |
| **Steady slip**: every turn is off by the same step | wrong disc preset | the view moves up or down by slip · f_t / pitch |

Error that leaves half of the light in the right view, for one 0.2 mm cell:

| | f_t /µm | independent σ | adding up, per turn | steady slip, per turn |
|---|---|---|---|---|
| DVD | 0.03 (head 8 mm to the side) | 4.5 µm | 1.9 µm | 0.33 µm |
| DVD | 0.106 (28 mm) | **1.27 µm** | **0.53 µm** | **0.094 µm** |
| DVD | 0.18 (28 mm, corner of the picture) | 0.75 µm | 0.31 µm | 0.055 µm |
| BD | 0.03 | 4.4 µm | 1.2 µm | 0.144 µm |
| BD | 0.106 | **1.26 µm** | **0.35 µm** | **0.041 µm** |
| BD | 0.18 | 0.74 µm | 0.21 µm | 0.024 µm |

What this says:
- **f_t = 0 keeps 100 % whatever the error.** Straight-ahead up/down never needs aligned turns.
- **Independent error is as tolerable on BD as on DVD.** Error that adds up is worse on BD, because a cell has
  more turns.
- **With no line-up at all** (σ = 5 µm) f_t 0.106 keeps 2 %, the same as every other row. The rows are gone.
- At half loss, adding-up error puts about 15 % of the light into each neighbouring row. Independent error puts
  1 to 2 % there.
- If the error adds up but stays bounded, the limit is far looser: remembered over 100 turns, DVD stands 3.9 µm
  and BD 2.7 µm at f_t 0.106.
- Turn spacing matters much less: 0.05 µm rms keeps 97 % on DVD (f_r 0.54) and 93 % on BD (f_r 0.85).
- **The old "0.04 µm" in the vertical-parallax spec does not apply here.** It is for 1 µm slanted gratings. With
  the lamp above the hub the pattern along the track is 5.5 µm or longer.

The fast formula was checked against the word-by-word model over 24 seeds. They agree within 0.01 (for example
0.859 and 0.855 for σ 0.6 at f_t 0.106, 0.796 and 0.797 for a walk of 0.3).

### What real data exists

- **No turn-to-turn measurement was found**, for DVD-R, BD-R or BD-RE.
- **ECMA-359 (DVD-R standard):** the write clock is locked to the groove wobble, one wobble is about 24.8 µm,
  and jitter is under 8 % of a clock (about 11 nm). That is short-range jitter, not turn against turn. It does
  suggest the error follows the pressed groove and stays bounded, instead of running away. That is our reading.
- **Track Alignment Test (measured, but judged by eye):** ring 9 clear, rings 3 and 6 faint fits σ 0.4 to
  1.0 µm. At σ 0.6 the design keeps 85 % at f_t 0.106 and 63 % at 0.18. At σ 1.0 it is 64 % and 28 %.
- **Drive presets** (`app/mock_drive/fixtures/`; they name real drives and look recorded, but the repo does not
  say where they come from). A smooth twist of the picture may be 0.128 mm along the track per mm of radius
  before a view moves by half, the same on both media: 0.18° per mm at r 41, or 3.6° over a 20 mm picture.

  | preset | angle error over the disc | verdict |
  |---|---|---|
  | DVD (`dvd_geo_summary.json`): rms 0.42°, r 24.1 to 49.9 mm | 0.31° | about 20 times inside |
  | BD (`bd_geo_summary.json`): rms 4.15°, r 38.4 to 49.0 mm only | 55° | far outside, not usable |

  So a DVD preset is good enough. **A BD needs a fresh calibration that covers the picture's radii.** The fits say
  nothing about independent turn-to-turn error. The 0.42° scatter would only hurt if it swings within less than
  about 15 mm of radius, and the fit cannot tell.

## What others have shown

All of these are claims by the makers. Checked 2026-12-23.

| who | what they say | what is missing |
|---|---|---|
| [mitaki](https://x.com/_mitaki_/status/2130711666719625670), BD-R, video 2026-12-09 | clear parallax on film | the up/down part is not measured separately |
| [cartelet0423/BD_Full_Parallax](https://github.com/cartelet0423/BD_Full_Parallax), BD-R (matches mitaki's disc) | "Physical BD-R discs in this project have demonstrated full parallax to the naked eye". Lamp 110 mm, eye 530 mm, ±8° | brightness, evenness, colour and range "not established", error values "illustrative", no software, no licence |
| [edi155188son/disc-hologram-tools](https://github.com/edi155188son/disc-hologram-tools), DVD-R, 2026-11-24 | 15 mm line portrait, ±3.5° both ways, narrow-band light, "parallax in both directions, vertical stronger" | judged by eye, no photos |
| same, test patches | 7.6 µm pattern along the track clear, 4.7 µm blurred, limit 5 to 7 µm, line-up "about 1 µm or better" | judged by eye |
| same, BD-R | bytes 9E/22 best, AA/44 weak, choosing the parity gave a "large visible gain" | no numbers |
| [blosmo/holodisc](https://github.com/blosmo/holodisc) 2.2.7, 2026-12-17, BD-R | experimental command with 7 × 7 views, ±3° | its docs say the visible motion "still need[s] physical tests" |
| chiu_hans, DVD | left/right only | nothing new on full parallax |

- **The DVD-R claim matters most for us.** "Vertical stronger" is just what our model says: side views lose light
  first. Their 5 to 7 µm limit is f_t 0.14 to 0.20. Our design needs up to 0.18, so it is right at that edge.
- Their clear 7.6 µm patch hints that adding-up error is under about 0.18 µm per turn. This is our inference from
  their claim and assumes blur under 1 mm.
- **The mitaki result cannot be copied.** The code is not released and the notes have no licence. Ideas only.
- Practical tip from the DVD work: a carrier of 4 tracks aliases with its own 3rd harmonic. Use 3 or 5.

## Brightness

Light per view is about 0.75 · q² / k · (turn loss). k is the number of views a cell is lit in, q = 0.85 is the
share of the DVD data we control. Computed:

| k | η per view, DVD, green | example |
|---|---|---|
| 1 | ~0.5 | a Direction Test digit |
| 9 | ~0.055 | |
| 25 | ~0.02 | |
| 99 | ~0.005 | the full design |

**These are relative numbers only.** The drive picks mark or land for each run, so the pattern shows only through
the different average reflection of the two bytes. A hand estimate gives a difference of about 6 % on DVD and 5 % on BD,
so real light is far below η of an ideal grating. Direction is not affected. That is why the test disc needs a
brightness ladder with a k = 1 square as the reference.

Ways to win light back: fewer views, light per cell instead of per scene (0.75 / k of that cell), a brighter and
smaller lamp, sparse line scenes.

## Cheaper middle ways

| | needs aligned turns? | lamp | both ways in one picture? | light | cost |
|---|---|---|---|---|---|
| **Full**, 9 × 11 views | yes, for left/right | green | yes, smooth | 1 | full build |
| **A. Three zones**, 9 × 3 views, rows 35 mm apart | yes, for left/right | white | yes, up/down in three steps | about 3 times more | the same encoder |
| **B. Rows only**, one column | no | green | no, up/down only, one eye in a ~6 mm wide column | up to 9 times more | the same encoder |
| **C. Per place on the disc** | no | white | no | as today | none or small |

- **A is the best fallback for brightness.** Simulated on DVD: in white light all 27 views land in the right place,
  contrast is 6.5 : 1 (the full design has 3.1 : 1 in white and mixes 34 % of the views with the next row). A lit spot
  gives 0.0045 η in white and 0.011 in green (full design: 0.0024 and 0.0038). In green the rows are only ~6 mm tall
  with dark gaps between them. In white each row is ~28 mm tall, so they nearly join. **No green lamp is needed.**
- **C is the only one that is safe if turns do not line up.** It is today's grating (option 1 in
  [vertical-parallax.md](vertical-parallax.md)): pictures at 6 and 12 o'clock move left/right, pictures at 3 and 9
  o'clock move up/down. One picture never does both. It is not full parallax, and the UI must not call it that.
- A **rainbow** hologram (up/down only changes the colour) is not full parallax either.
- **The honest comparison:** nothing gives both directions in one picture without aligned turns. A and the full design
  fail together on turn error. A only solves brightness and the lamp.

## The two existing test discs

**Track Alignment Test: a rough no-go filter, not a go.** Ring 9 has f_t 0.106 and ring 6 has 0.217. (The old version
of this spec said 0.04 for ring 9. That was wrong.)

| outcome | meaning |
|---|---|
| ring 9 is dark too | σ is over about 2 µm (ring 9 keeps under 20 %). Stop. |
| ring 9 clear, 3 and 6 faint (what was seen) | σ is probably 0.4 to 1.0 µm. Good enough for one eye, not proof. |
| all rings equally bright | very good line-up, both eyes look possible on DVD-R |

It cannot tell independent error from adding-up error, and it is judged by eye.

**Direction Test: the right test for direction, but it gives no numbers.** Lamp at 300 mm on a stand, not in the hand.

| outcome | meaning |
|---|---|
| green: digits 1/4/7 light at separate head heights ~35 mm apart, each about 6 mm tall, left/right also separate | both directions work. Go on to the gate disc. |
| white: each row stretches to ~28 mm and nearly touches the next | as predicted |
| rows never separate in green, or digits are over 15 mm away from the table below | the model is wrong. Fix it first, burn nothing. |
| filmed with a hand-held torch | no result: the lamp moved with the head. Film again. |

Predicted head positions (mm at 500 mm; `python scripts/sim_full_parallax.py direction`):

| digit | green LED | white torch, fixed |
|---|---|---|
| 1 (top-left patch) | x −30…−26, y 0…7 | x −30…−26, y −12…16 |
| 5 (centre) | x −2…2, y 35…41 | x −2…2, y 25…48 |
| 9 | x 26…30, y 70…75 | x 26…30, y 62…80 |
| strip 1 / 3 | x 1…9, y 0 / 70 | x −16…21 (rainbow along x), y 0 / 70 |

**Status (burn log, 2026-12-15).** Version 1 lit, but every digit showed at once under a hand-held white lamp, so it gave
no answer on direction. Version 2 was then burned without errors. What it shows is not recorded: the owner has to look.

Neither disc measures how much light k views leave, how large the turn error is, or whether two eyes work. One
better disc can do all three.

## Test disc 1: the gate disc

One DVD-R, bytes 92 / A5, measured preset of that disc type. Lamp 300 mm above the hub, eye or camera at 500 mm,
designed for 530 nm. Lamps: a green LED, and a white torch for sector C. Both on a stand.

| zone | radius | what is there |
|---|---|---|
| Inner fan ring | 25 to 27.5 mm, 12 o'clock half | patches as below |
| Picture band | 31 to 52 mm | four sectors A to D at 6, 3, 12 and 9 o'clock. Turn the disc to bring each to 6 o'clock. |
| Outer fan ring | 53 to 55.5 mm, 6 o'clock half | patches as below |
| Control ring | 56 to 57 mm, 6 o'clock half | the outer fan with a random phase per turn. It must stay dark. |

### Fan rings: measure the turn error in one photo

Every patch is aimed at **one** eye position, (0, 70). Patches are 8° wide with 2° gaps, one every 10° from −60°
to +60°. The bottom patch needs no line-up. The further to the side, the finer the pattern along the track:

| angle from the bottom | 0° | 10° | 20° | 30° | 45° | 60° |
|---|---|---|---|---|---|---|
| f_t /µm | 0 | 0.046 | 0.090 | 0.132 | 0.186 | 0.227 |
| period along the track | none | 22 µm | 11 µm | 7.6 µm | 5.4 µm | 4.4 µm |
| f_r /µm | 0.274 | 0.278 | 0.290 | 0.309 | 0.351 | 0.405 |

(45° falls between two patches. It is here for the scale.) On the inner ring the angle counts from
12 o'clock. It has the same f_t with f_r 0.52 to 0.39.
If both rings fade alike, the cause is error along the track. If only the inner one is dim, it is the turn spacing.

**30° is the mark that counts:** it equals an eye 35 mm to the side, which is both eyes of a still head.

Predicted brightness against the bottom patch (computed, word grid included):

| turn error | 30° | 45° | 60° |
|---|---|---|---|
| none | 0.77 | 0.58 | 0.43 |
| σ 0.3 µm | 0.72 | 0.51 | 0.36 |
| σ 0.6 µm | 0.60 | 0.36 | 0.21 |
| σ 1.0 µm | 0.39 | 0.15 | 0.06 |
| adding up, 0.3 µm per turn | 0.54 | 0.29 | 0.17 |

**Photos:** green LED, exposure, focus and white balance locked, head at y 56, 63, 70, 77 and 84, x 0.
- Side patches also light at 63 and 77: the error adds up.
- Left side lights nearer and right side further, or the other way round: a steady slip. 3.5 mm of shift is
  0.094 µm per turn. That is the preset, not the burner.

### Picture sectors

| | what | how to look | what it settles |
|---|---|---|---|
| **A. Ladder** | four 8 × 8 mm squares (x ±5, y 37 and 47), lit in k = 1, 9, 25 and 99 views around head (0, 35) | green, head still, then move | how many views are still bright enough |
| **B. Full scene** | cross 15 mm in front, square frame 15 mm behind, 20 × 20 mm, 9 × 11 views, 7 mm steps | green, one eye, move both ways | does it look like depth |
| **C. Three-zone scene** | the same scene, 9 columns × 3 rows at head y 0, 35, 70 | white torch, then green | does the cheap version do |
| **D. Two eyes** | 10 mm wide patches: L aimed at (−32.5, 35), R at (+32.5, 35), and a plain square aimed at both | green, both eyes, close one at a time | does each eye get its own picture |

### Go or no-go

| result | when |
|---|---|
| **GO** | patches at +30° **and** −30° are at least 1/3 as bright as the bottom one, **and** k = 25 is visible in green, **and** in B the cross moves against the frame both ways |
| **PARTIAL** | the ±30° patches pass, but only k ≤ 9 or only scene C works. Build the three-zone version (A). |
| **PARTIAL, narrow** | ±20° passes but ±30° does not. Only a zone about 48 mm wide works, so one eye. Move on to BD-RE before any more DVD work. |
| **NO-GO** | patches at ±20° are dark or smeared over all five photos, or k = 9 is invisible. Stop, and offer way C. |
| **REPEAT** | the control ring lights like the fan, or the bottom patch is dark. The disc or the lamp is wrong. |

D does not change go or no-go. It decides whether DVD-R is worth more work or everything moves to BD-R.

### The recipe

`python app/full_parallax_gate.py --out gate.hbfp` writes the atlas and `gate.txt`, the note for the viewer. It
plans about 25,000 cells (a minute or two with numpy). `--bits 8` stores 8-bit phases; 4 is the default.

- **Fan and control rings are not atlas cells.** They are a short list of **patches** in the same file: an annular
  sector plus one eye position. The layout computes one zone plate per code word (two square roots, no table), and
  the file stays small. The pattern is exactly what the table above describes, with no 0.2 mm cell edges.
- **The four picture sectors are atlas blocks**, one block per sector, each with its own view lattice.
- A sector is planned as if it sat at 6 o'clock, then turned onto the disc together with its eye positions. The
  lamp is on the axis, so turning both changes no phase.
- Sector A: four 8 x 8 mm squares centred at (−5, 37), (5, 37), (−5, 47), (5, 47), lit in 1, 9, 25 and 99 views
  around view (4, 5). Light per lit view is 0.75 / k of that cell.
- Sectors B and C: the `Scene` of the simulator, 20 x 20 mm at y = 41. C has 3 rows 35 mm apart. Light per lit
  view is 0.75 / (most views of any cell).
- Sector D: two eye places at (−32.5, 35) and (32.5, 35). Patches x −16..−6 (left), −5..5 (both), 6..16 (right),
  y 36..46. Light per lit view is 0.75 / k of that cell.

Positions above are viewer coordinates: x to the right, y toward the viewer, mm from the hub.

### Simulation of the whole disc (computed)

`python scripts/sim_gate_disc.py` writes the atlas, reads it back, takes a sample of cells in every zone, fills each
code word as the layout would, adds the DVD words no layout controls, and sums the light word by word. It takes
about 25 s. No turn error except where named, design wavelength, ideal marks.

| zone | used radius, mm | result |
|---|---|---|
| Inner fan ring | 25.0 to 27.5 | η 0.64 at the bottom patch. Against it: ±30° 0.79 / 0.77, ±60° 0.46 / 0.46. With σ 0.6 µm: ±30° 0.61, ±60° 0.23. |
| Sector A | 33.0 to 51.8 | cells keep 97 % of the planned light (worst 90 %). Every lit view is brighter than every unlit one. η per view: k = 1 0.44, k = 9 0.041, k = 25 0.014, k = 99 0.0036. |
| Sector B | 33.2 to 49.4 | 97 % (worst 89 %). Unlit views get 1.9 % of a lit view. |
| Sector C | 33.2 to 49.4 | 96 % (worst 87 %). Unlit 0.6 %. |
| Sector D | 36.0 to 48.7 | 96 % (worst 91 %). Left patch: left eye 0.44, right eye 0.00003. Right patch the reverse. Square: 0.16 to each eye. |
| Outer fan ring | 53.0 to 55.5 | η 0.69 at the bottom. ±30° 0.75 / 0.77, ±60° 0.42 / 0.42. With σ 0.6 µm: ±30° 0.59 / 0.60, ±60° 0.21. |
| Control ring | 56.0 to 57.0 | 0.2 to 0.5 % of the outer fan at ±30° and ±60°, 1.9 % at 0°. Dark. |

- Every zone is inside its radius band and no two zones share disc area.
- The share of code words the layout controls is 0.84 to 0.85 at all these radii.
- Every fan patch lights at the 70 mm head position. At 56, 63, 77 and 84 mm it gets under 0.3 % of that.
- The fan predictions in the table above (30° 0.77, 60° 0.43, and 0.60 / 0.21 with σ 0.6 µm) hold.

**Other sectors seen at the same time.** The four viewing zones overlap near the axis, because each reaches 28 mm to
each side and 0 to 70 mm toward its side. From part of one zone you also see another sector lit, **in its own place on
the disc**. Nothing mixes inside a sector. It is strongest when B is at 6 o'clock: from the head positions on its
left near the axis, cells of A (now at 9 o'clock) can look up to 10 times as bright as a B cell, and cells of C up to 5 times. Cover
them or ignore them. Seen from A or C this stays under 0.43 of the sector's own cells, from D under 0.001.

**What the simulation changed: the view lattice.** The first run showed cells keeping as little as 42 % of their
light. Cause: a phase table sends light to a straight lattice of places, but the eye places seen from a cell are not
exactly straight. The first design took the lattice from view (0, 0) and its two neighbours, so it missed the far
views by up to 1.4 mm, more than a 0.2 mm cell can resolve (1.3 mm). The lattice is now pinned at the middle of the
viewing zone, with its steps measured across the whole zone. The worst miss is 0.3 mm. The planner, the phases, the
word-level check and the atlas all use it. The gate disc's layout and zones are unchanged.

**Practical points.**
- The fan photos are taken with sector A at 6 o'clock.
- The lamp's mirror image on the flat disc sits at 0.375 x head y toward the viewer: 26 mm from the hub with the
  head at 70 mm, 31.5 mm at 84 mm. At 84 mm it just reaches the inner edge of the picture band.

### The same disc on BD-RE

One BD-RE (25 GB) can be erased and used again. Same radii and lamp, bytes 9E / 22, its own fresh calibration. How the
image is made is in "The gate disc on BD-RE" below.

| BD-RE can settle | BD-RE cannot settle |
|---|---|
| that the BD byte placement and directions are right | how bright a BD-R will be: other layer, and it probably reflects less light (not checked) |
| turn error of this drive on that groove | turn error on a BD-R: the groove comes from another stamper |
| the *relative* ladder, two eyes, wide zones | contrast and best bytes on BD-R |
| all mistakes in the software, at no cost in discs | whether a dim result is bad news |

So a **clear BD-RE is a strong go** for one BD-R. A **dim BD-RE means nothing** as long as the fan ring still shows its
shape. A dark ±20° patch next to a visible bottom patch is a real warning.

A full-size rewritable disc must be formatted without spare areas, or the picture does not fit.

### The gate disc on BD-RE

    python app/full_parallax_bd.py --preset my-stock.json --out gate-bd.iso

writes the whole image (25,025,314,816 bytes, 12,219,392 sectors) and `gate-bd.txt`, the note for the viewer. It is
a command only: no app page, REST or MCP. `--preset` takes a measured flat preset file or a built-in BD preset id. A
preset that is missing, wrong or not for the whole layer stops the command. The app's own loader would quietly use
the standard disc instead.

- **Place of every byte.** File byte, then frame and column through the real LDC interleave, then the place inside
  the frame (sync, BIS bytes and DC control bits counted), then the preset's spiral. `Atlas.contrast` says light or
  dark for that place, and the drive's scrambler is undone in advance.
- **What no image can choose:** the 64 parity frames at the end of each cluster (9.2 mm of every 71.7 mm of track),
  BIS bytes, sync and EDC. The image chooses 85 % of the bytes, about as many as on DVD.
- **Where the gaps line up.** At 34.2, 45.6 and 57.0 mm one turn is a whole number of clusters, so the gaps of
  neighbouring turns meet. They leave marks about 0.05 mm wide, 0.14 % of the area in all. A 0.2 mm cell there loses
  at most 37 % of its bytes, not all.
- **Speed.** About 1,100 processor seconds for the whole image (measured on samples), shared by the workers, plus
  one to two minutes of planning and the time the disk needs for 25 GB. Memory: about 400 MB per worker at most.

Brightness against the bottom patch on BD (computed, word grid included). The bytes are 0.894 µm long, not 2.1 µm, so
the sides fade less than on DVD:

| turn error | 20° | 30° | 45° | 60° |
|---|---|---|---|---|
| none | 0.98 | 0.95 | 0.91 | 0.87 |
| σ 0.3 µm | 0.95 | 0.90 | 0.81 | 0.73 |
| σ 0.6 µm | 0.87 | 0.75 | 0.56 | 0.42 |
| σ 1.0 µm | 0.71 | 0.48 | 0.23 | 0.11 |
| adding up, 0.3 µm per turn | 0.67 | 0.44 | 0.24 | 0.16 |

3.5 mm of head shift in the photos is 0.041 µm of slip per turn (0.094 on DVD), because there are 2.3 times as many
turns in a millimetre. Lamp, eye and the go or no-go rule stay as they are.

`python scripts/sim_gate_disc_bd.py --preset my-stock.json` sends the image bytes of every cluster that crosses a
sampled 0.2 mm cell through a model of the drive and sums the light. With `--iso gate-bd.iso` it reads them from a
finished image.

| zone | result (preset `bdr-cmcmag-cn2-corrected`, no turn error unless named) |
|---|---|
| Inner fan ring | η 0.66 at the bottom patch. Against it: ±30° 1.00 / 1.03, ±60° 0.91 / 0.93. With σ 0.6 µm: 0.79 / 0.82 and 0.46 / 0.47. |
| Outer fan ring | η 0.73 at the bottom. ±30° 0.92 / 0.90, ±60° 0.85 / 0.89. With σ 0.6 µm: 0.72 / 0.71 and 0.42 / 0.45. One cell per patch, so a few percent up or down is chance. |
| Control ring | 0.7 % of the bottom patch. Dark. |
| Sectors | 21 sampled cells in A to D keep 97 % of the planned light (worst 90 %). Unlit views get at most 0.8 % of a lit view. |

| shown by calculation | not shown until a disc is burned |
|---|---|
| each chosen byte ends up at its planned place, if the preset and the standard's interleave are right | that the drive's first byte and the preset match this disc |
| fan, control ring and sectors send light where the plan says | that bytes 9E and 22 look different enough. Only their run lengths differ (2T/3T against 6T). |
| parity, BIS and EDC cost about as much light as the DVD's | that parity bytes behave like random light, as assumed here |
| | the turn error of the drive, and how bright it is |

**"Choosing the parity" is not done.** Another maker reports a visible gain from it, without numbers, and it is not
clear whether ECC parity or mark/space polarity is meant. ECC parity follows from the data and the drive picks the
polarity, so neither is free for an image file.

## Staged plan

| stage | what | discs | go on if |
|---|---|---|---|
| 0 | owner looks at Direction Test v2 with the lamp on a stand | none | rows separate in green |
| 1 | packages 1 to 3, then the gate disc | 1 DVD-R | GO or PARTIAL above |
| 2 | package 7 (test part), gate disc on BD-RE | BD-RE, erasable | the fan ring reads as expected |
| 3 | packages 4 to 6, one real 3D model | 1 or 2 DVD-R | the owner sees both directions without being told where to look |
| 4 | gate disc or model on BD-R | 1 BD-R | clearly better than DVD-R |

Stage 2 can swap places with stage 3. If D fails on DVD-R, do stage 2 first.

### Work packages

| # | package | files | size | risk |
|---|---|---|---|---|
| 1 | Planner and phase atlas (from the simulator) | `app/full_parallax.py` (new), its test | M | low |
| 2 | Engine layout and its own command (done) | `cli-patch/FullParallaxLayout.cs`, a patch, `Dockerfile`, `Dockerfile.worker`, `tests/test_dockerfiles.py` | M | medium: runs per code word, must stay fast |
| 3 | Gate disc recipe: fan rings, control, sectors, readme for the viewer | a script or a test-disc type like `direction-test` | S | low |
| 4 | Views of a model on a yaw × pitch grid | `app/mesh_render.py`, `app/splat_render.py`, offload | M | 99 small renders per disc |
| 5 | Option in the app: UI, REST, MCP, worker lists | `app/server.py`, `app/mcp_tools.py`, `app/static/`, `app/render_worker.py`, `worker/holoburn_worker.py`, `tests/test_mcp_parity.py` | M | low |
| 6 | Preview: what one eye sees, by head position | `app/holo_preview.py`, the simulator's fast model | M | must not promise more light than the disc gives |
| 7 | BD: bytes 9E/22, real interleave, choosing the parity. Test part done: the gate disc image | `app/full_parallax_bd.py`; later the engine layout, `app/bluray.py` | L | highest: BD calibration must cover the picture |

- **Before a GO, build only 1, 2 and 3.** The fan rings alone need no planner. They are a small change to the Direction
  Test layout, if the owner wants the cheapest possible first disc. But that disc says nothing about brightness.
- **Recommendation: test first.** Direction and line-up look good enough on paper. Brightness and two eyes are open,
  and one disc settles both.

## Risks

1. **Brightness.** High. Nobody has measured where a picture stops being visible. Sector A does.
2. **Turn error.** Medium. Eye-judged data says σ 0.4 to 1.0 µm, one maker reports success. The fan rings measure it.
3. **Two eyes on DVD-R.** High. It is at the edge of what a word allows. BD solves it.
4. **Background light.** 3rd and 5th harmonics and the 15 % of data we do not control limit DVD contrast to about 3.6 : 1
   (computed).
5. **White light** mixes the up/down rows of the full design (34 % on DVD). It needs a green lamp, or way A.
6. **BD calibration.** The recorded BD fit covers only 38 to 49 mm and cannot be used.
7. **Model gaps.** Mark/land polarity and real mark shapes are not modelled. They change brightness, not direction. The
   simulator `sim_full_parallax.py` still treats the BD interleave as a random 13 % of lost data;
   `sim_gate_disc_bd.py` uses the real one.

# Build notes

## Input: views

The encoder takes a grid of N_h × N_v views. View (a, b) is what an eye at E_ab = E_00 + (a·Δx, b·Δy) sees of the disc:
a camera at E_ab with the disc as its picture plane. A cell P is lit in view (a, b) with brightness
I_ab(P) = view_ab(project(P → E_ab)). The simulator uses binary masks. Grey works the same way (targets become √I).

- **3D model:** `render_textured_views` (`app/mesh_render.py`) and `render_splat_views` (`app/splat_render.py`) sweep one
  axis today. Add a yaw × pitch grid with yaw = atan(e_x / H_E) and pitch = atan((e_y − y_c) / H_E). 256 px per view is
  plenty for 0.2 mm cells.
- **Picture + depth:** the step `app/parallax.py` does for one axis, applied on both.
- **Test shapes:** masks straight from geometry, as `Scene.seen` in the simulator.

## Encoder (per cell)

For each cell, plan a complex view table, then binarise it on the disc's real spiral.

1. **Lattice.** Write `c(E, x) = (|x − L| + |x − E|)/λ0` for the zone-plate phase of an eye position E
   (`cycles()`, the same formula as `DirectionTestLayout.Cycles`). Take the middle view E_M, the views at the left
   and right end of its row (E_L, E_R) and at the near and far end of its column (E_N, E_F). Then
   `p1 = (c(E_R) − c(E_L)) / s_u`, `p2 = (c(E_F) − c(E_N)) / s_v` and `c00 = c(E_M) − a_c·p1 − b_c·p2`, where
   (a_c, b_c) is the index of the middle view and s_u, s_v are the view steps between the ends
   (`Setup.lattice()` and `lattice_phases()`). Slot (a, b) of a periodic n × n table (n = 32) then means "send
   light toward view (a, b)" (frequency g00 + a·u + b·w, see `cell_lattice`).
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

### The phase atlas file (HBFP1)

Written and read by `write_atlas` / `read_atlas` in `app/full_parallax.py`. `Atlas.contrast` there is the reference
for the C# layout. All numbers are **little-endian**. There is no padding beyond what is listed. The file is: header,
then all patches, then all blocks, and nothing after the last block. A reader rejects a short file, spare bytes, an
unknown magic or version, or a lit count that does not match the flags.

All positions are disc coordinates in mm from the hub: **x to the right, y toward 6 o'clock**, as in
`DirectionTestLayout`.

**Header, 40 bytes**

| offset | type | field |
|---|---|---|
| 0 | 5 bytes | magic `HBFP1` (ASCII) |
| 5 | u8 | version = 1 |
| 6 | u8 | medium: 1 = DVD, 2 = BD |
| 7 | u8 | phase bits: 4 or 8 |
| 8 | u8 | light byte (DVD 0x92, BD 0x9E) |
| 9 | u8 | dark byte (DVD 0xA5, BD 0x22) |
| 10 | u16 | n, the phase table size (32), even |
| 12 | u16 | number of blocks |
| 14 | u16 | number of patches |
| 16 | f64 | design wavelength λ0, µm (0.53) |
| 24 | f64 | lamp height H_L above the hub, mm (300) |
| 32 | f64 | eye height H_E above the disc, mm (500) |

**Patch, 56 bytes each**

| offset | type | field |
|---|---|---|
| 0 | f64 | inner radius r_in, mm |
| 8 | f64 | outer radius r_out, mm |
| 16 | f64 | clock angle of the middle, degrees: atan2(x, y), 0 = 6 o'clock, 90 = 3 o'clock, 180 = 12 o'clock |
| 24 | f64 | half width, degrees |
| 32 | f64 | eye x, mm |
| 40 | f64 | eye y, mm |
| 48 | u32 | flags: bit 0 = random phase per turn |
| 52 | u32 | 0 |

**Block**: a 160-byte head, then the lit flags, then the phase tables.

| offset | type | field |
|---|---|---|
| 0 | f64 | x0, the smallest x of cell (0, 0), mm |
| 8 | f64 | y0, the smallest y of cell (0, 0), mm |
| 16 | f64 | cell size, mm (0.2) |
| 24 | u32 | nx, cells in x |
| 28 | u32 | ny, cells in y |
| 32 | u32 | N_h, views of the plan (information only) |
| 36 | u32 | N_v (information only) |
| 40 | 10 × f64 | eye places (x, y) in this order: middle, left, right, near, far |
| 120 | 4 × f64 | a_c, b_c, s_u, s_v |
| 152 | u32 | number of lit cells, L |
| 156 | u32 | 0 |

- Then **nx·ny bytes**: 1 = lit, 0 = dark. Row by row: cell (i, j) is byte j·nx + i and covers
  x0 + i·cell ≤ x < x0 + (i+1)·cell, and the same in y.
- Then **L tables**, one per lit cell, in the order of the lit flags. A dark cell has no table. A table is n rows
  (index j2) of n values (index j1).
  - 8 bit: one byte per value, n·n bytes per table.
  - 4 bit: n·n/2 bytes per table. Value number t = j2·n + j1 is in byte t/2: **even t in the low four bits**, odd t
    in the high four bits.
- A value q means a phase of q / 2^bits turns.

### Which byte a code word gets

For a code word with centre (x, y) mm and spiral angle θ (`DvdCodewordSample.Xmm`, `Ymm`, `TrackAngleRadians`):

    cycles(E) = ( sqrt(x² + y² + H_L²) + sqrt((x − E.x)² + (y − E.y)² + H_E²) ) / (λ0 · 0.001)
    light if cos(2π · phase) ≥ 0, else dark

1. **Patches, in file order.** A patch covers the word if r_in ≤ sqrt(x² + y²) < r_out and
   −half ≤ d < half, where d = atan2(x, y) in degrees minus the patch's middle, wrapped to [−180, 180). The first
   patch that covers it decides: `phase = q − cycles(patch eye)`. q = 0, or with the flag
   q = `Scramble(turn)`, turn = floor(θ / 2π), with `Scramble` exactly as in `TrackAlignmentLayout.cs`.
2. **Blocks, in file order.** i = floor((x − x0) / cell), j = floor((y − y0) / cell). The first block with
   0 ≤ i < nx, 0 ≤ j < ny and a lit cell (i, j) decides:

       p1  = (cycles(right) − cycles(left)) / s_u
       p2  = (cycles(far) − cycles(near)) / s_v
       c00 = cycles(middle) − a_c·p1 − b_c·p2
       j1  = floor(frac(−p1) · n),  j2 = floor(frac(−p2) · n)        frac(v) = v − floor(v), in [0, 1)
       phase = table[cell][j2][j1] / 2^bits − c00

3. Anything else is the **dark** byte.

### Engine side

- `cli-patch/FullParallaxLayout.cs` (GPL like the other patches) reads the atlas once and implements the three
  rules above in `ByteAt`. All phases are `double`: cycles are near 10⁶, and `float` loses them. It refuses what
  `read_atlas` refuses.
- **Fast per word:** the radius is checked first. A patch costs two square roots. A block word costs six (the
  lamp's and five eyes), one table read and one cosine. Each block's lit flags become a table index once, at load,
  and its extent a radius range, so words outside it are skipped.
- **Gratings:** as in `DirectionTestLayout`: `Grating.Constant(Light, 16)` and `Grating.Constant(Dark, 16)` for
  the two bytes, so `GratingAt` returns the index of the byte chosen. `GratingAt` has no spiral angle, so the map
  shows a patch with a random phase per turn as it is in turn 0.
- **Own command**, not a flag: `holostudio3d full-parallax --atlas F [--preset P] [--out ISO] [--threads N]`
  (`cli-patch/full-parallax.patch`). The CLI ignores unknown flags, so an older worker would quietly build a
  different disc from `--layout full-parallax`. Every preset of the engine is a DVD layout, so an atlas with
  `Medium` BD is refused.
- **Check mode:** `full-parallax --atlas F --check POINTS` makes no image. It compares the bytes with a points file
  (x, y, θ, expected byte), prints the number of mismatches and exits with an error on any. It takes DVD and BD.
  `tests/full_parallax_points.py` writes the atlases and points, leaves out points where rounding could change the
  byte, and says how many. CI runs it inside the built image (job "Docker Build Check").
- **With the app option:** add `full-parallax` to `ALLOWED["holostudio3d"]` in `app/render_worker.py` and to the
  matching list in `worker/holoburn_worker.py`; tests already check that the two lists match.
- The IFTA stays in Python (`app/full_parallax.py`). It takes well under a minute for 10 k cells with numpy, and it
  is where the tests and the preview live. A 40 × 40 mm picture at 0.2 mm cells is 40 k cells: 20 MB with 4-bit
  phases.

## App

- **UI:** 3D Hologram → Parallax: "Full parallax (experimental)", with lamp height (300 mm) and head box.
- **REST:** `parallax_axis=full` on `/api/generate/hologram`, stored in `project.json`, rejected for CD-R, and for BD until
  stage 2 passes. Sources: 3D model and Picture + Depth. Frames/SBS have no second axis.
- **MCP:** `generate_hologram` takes `parallax_axis: "full"` and `lamp_mm`.
- **Worker:** the view renders go through `app/render_offload.run_frames` as one `FrameRender`. Planning runs on the
  server, the ISO build on the worker as usual.
- **Preview:** the simulator's fast model draws what one eye sees for a grid of head positions, in green and in white.

## Simulator

`scripts/sim_full_parallax.py` (numpy, Pillow for the sheets) has two models.

- **Exact:** walks the real spiral word by word, fills the ~15 % of DVD words no layout controls with random contrast,
  adds turn error, and takes the far field as a direct Fourier sum.
- **Fast:** light per view from the planned table, times word grid, turn loss and controlled share, blurred by lamp,
  pupil and cell.
- **`turns`** (new): turn error of all three kinds, the preset check, the two-eye table and the fan rings.

How it was checked:

| check | result |
|---|---|
| Track Alignment ring angles, rings 1–10 (exact model, L at 12 o'clock and R at 3 o'clock) | sim 0.3 / 5.6 / 24.8 / 1.7 / 11.9 / 32.8 / 2.5 / 8.4 / 17.5 / 3.7°; table 0 / 6 / 25 / 2 / 12 / 33 / 2 / 8 / 17 / 4° |
| Littrow tilt at 550 nm | 5.3–6.3° on all rings (the ring lights in the lamp's mirror region, as photographed) |
| word-grid loss on 2.3 / 3.2 / 4.7 µm chops vs the 50 µm ring | 48 / 67 / 88 % (spec 47 / 68 / 84 %) |
| scrambled-phase segments | < 2 % of the ordered segments' peak (the control works) |
| wander that fits "ring 9 clear, 3 and 6 faint" | 0.4–1.0 µm rms per turn (σ = 0.6 used below) |
| wander loss formula exp(−(2πσf_t)²) vs exact | DVD 0.923 vs 0.936; BD 0.877 vs 0.885 |
| fast vs exact light into lit views, 8 cells | DVD 0.93–1.10, exact measured at the eye places |
| background between views | exact 7.7e-5 η per frequency sample on DVD. That is 5× the uncontrolled-word floor; the rest is 3rd/5th harmonics. The fast model takes the measured value. |

These checks prove that the spiral, the Fourier sum and the ring geometry agree with the layout code. They do not prove
brightness, and "clear" and "faint" are a judgement by eye.

### Scene results

The cross and frame, picture 20 × 20 mm at y = 41 mm, σ 0.6 µm (computed, rerun 2026-12-23 with the centred
lattice; some older figures here did not match the code and are replaced). DVD and BD at 110 mm:
`python scripts/sim_full_parallax.py sheet --medium dvd --out DIR`. The other two columns use `Setup(nv=3, view_dy=35)` and
`Setup(medium=BD)` from Python. Allow two to three minutes each.

| | DVD, 9 × 11 | DVD, 9 × 3 (way A) | BD, lamp 300 | BD, lamp 110 |
|---|---|---|---|---|
| green: views in the right place | 100 % | 100 % | 100 % | 100 % |
| green: contrast | 3.6 : 1 | 13 : 1 | 24 : 1 | 12 : 1 |
| green: η of a lit cell | 0.0038 | 0.011 | 0.0031 | 0.0097 |
| white: views in the right place | 74 % | 100 % | 74 % | 18 % |
| white: contrast | 3.1 : 1 | 7.2 : 1 | 17 : 1 | 8.5 : 1 |
| white: η of a lit cell | 0.0025 | 0.0045 | 0.0019 | 0.0063 |

The 300 mm lamp is clearly better for BD in white light. "Contrast" is for a perfect mark contrast on both media.

## Tests

`tests/test_sim_full_parallax.py` covers the ring angles, word grid, DVD error correction share, spiral, Direction Test
rows, lamp table, turn error of each kind, two eyes and the fan rings. `tests/test_full_parallax.py` covers the atlas
round trip (4 and 8 bit), planned cells checked word by word (mean at least 90 % of the planned light, none under
85 %), zone radii and overlap, and the fan patch frequencies. Both together take about 8 s.
`tests/test_full_parallax_layout.py` covers the test files of the C# check and reads the C# source for the constants
it shares with Python. The bytes themselves are compared only where the engine is compiled (CI, or a local build):
`python tests/full_parallax_points.py OUT --engine holostudio3d`. Still to add with the app
option: the allow-lists contain `full-parallax`, and `parallax_axis=full` is rejected where it must be.
