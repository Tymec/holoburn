# BD-R carriers for several views

Which byte patterns a BD-R hologram or tilt disc uses for its views, why there are at most three, and the test disc
that has to confirm it. **Everything here is computed. No multi-view BD-R has been burned and looked at yet.** The
one-view default, bright `0x11` on dark `0xAA`, is the pair already used for burned discs, so it must stay as it is.

## What was wrong

Views 1 to 3 used `0x11`, `0x44` and `0x09`. They look different as bytes, but the marks repeat at the same distance
(0.91 µm), so by this calculation they send light to the same angle, and both eyes get all three views. Views 4 to 7 all used `0x0B 0x72`,
which has no clear grating at all.

## How the patterns were computed

`scripts/bdr_carriers.py` sends a pattern through the channel path of `app/bluray.py` (three BIS bytes in every 152,
DC control bits, 1-7PP, NRZI, 74.5 nm channel bits) and reads the spectrum of the marks. The BIS bytes are random,
because the drive makes them. The script stops if a mark leaves the 2T to 8T range that 1-7PP allows; none of the
patterns below does.

- **Period:** the strongest line of the spectrum, all power within ±6 % counted.
- **Share:** how much of the total mark power is in that line. The rest is haze or other orders.
- **Angle:** first order of 550 nm green, for light straight onto the disc.

| Pattern | Period | Share | Angle | Use |
|---|---|---|---|---|
| `0x11` | 0.912 µm | 52 % | 37° | default bright carrier; longest period of a set |
| `0x44` | 0.913 µm | 52 % | 37° | same angle as `0x11`, can take its place |
| `0x09` | 0.908 µm | 50 % | 37° | same angle as `0x11`, can take its place |
| `0x48 0x92` | 0.722 µm | 50 % | 50° | middle view |
| `0x34` | 0.593 µm | 62 % | 68° | steepest view |
| `0x0B 0x72` | 0.324 µm | 16 % | none | no usable grating; kept for one-view discs and old projects |
| `0x9E` | 0.358 µm | 65 % | none | test disc band |
| `0xAA` | 0.446 µm | 80 % | none | default dark field |
| `77 9D E7 79 DE` | 0.320 µm | 46 % | none | other dark field |

"None" means that the light cannot leave the disc, which is what a dark field needs.

**DC balance.** Over 64 frames the running sum of marks and spaces stays within 10 channel bits for `0x34` and 19 for
`0x11`. `0xAA`, the default dark field, reaches 291. The drive makes its own choice for the DC control bits. With other
choices the crosstalk below rose to about 0.2 at worst.

## How well three views separate

Brightness that an eye sees from each carrier, at the path (sine of the light angle plus sine of the eye angle) where
one of them is brightest. 1.00 is that view itself.

| At the best path of | `0x34` | `0x48 0x92` | `0x11` |
|---|---|---|---|
| `0x34` (0.94) | 1.00 | 0.13 | 0.06 |
| `0x48 0x92` (0.78) | 0.10 | 1.00 | 0.15 |
| `0x11` (0.61) | 0.01 | 0.05 | 1.00 |

The old set gave about 1.0 everywhere.

**Why not more than three.** All single bytes and byte pairs were searched, and longer patterns by a random search.
Repeating bytes with a period of 0.97 µm or more reach at most about 30 % share. Between 0.59 and 0.91 µm a fourth
carrier gives up to 0.47 crosstalk and a fifth up to 0.83.

## Rules

- One view uses exactly the chosen carrier, byte for byte as before.
- Several views get neighbouring periods, always in the same order: the first engine view has the shortest period, the
  last one the longest. Tilt image 1 has the longest. This is the order of the DVD carriers (`app/parallax.py`).
- Two views use `0x48 0x92` and `0x11`. If the chosen carrier is `0x34`, they use `0x34` and `0x48 0x92`.
- `0x44` or `0x09` as the chosen carrier takes the place of `0x11`. A chosen carrier without a usable angle is replaced
  by `0x11`, and the job log says so.
- More than three views or tilt images are refused with a message, before anything is rendered.
- The background is always the chosen dark carrier. `off_mode` is accepted and ignored on BD-R, with a note in the job
  log.
- Old carrier names in saved projects still work.
- The page, the carrier list, job answers and the wiki say that several views on BD-R are untested. Remove that text
  (`BDR_UNTESTED` in `app/bluray.py` and the places that repeat it) only after the test disc below has passed.

## Test disc: do three views separate?

This needs no new app feature. It is a normal tilt disc with three made-up pictures.

**Build**

1. `python scripts/bdr_carriers.py --pictures DIR` writes `bdr-view-test-1.png` to `-3.png`.
2. Import them as a **Tilt Set (1-4)**, in that order.
3. In **Tilt**, choose your BD-R preset, dark field `0xAA`, **Compact Band**, **Crisp Cut**, and generate.
4. Burn it on a BD-RE first, then on a BD-R HTL disc. A full-size rewritable disc must be formatted without spare
   areas.

**What is on it**, with 12 o'clock at the top:

| Where | What |
|---|---|
| Upper half | the digits 1, 2 and 3 on the same spot, one per picture |
| Lower half, 28 to 35 mm from the hub | a band of picture 1 (`0x11`) |
| Lower half, 37 to 44 mm | a band of picture 2 (`0x48 0x92`) |
| Lower half, 46 to 53 mm | a band of picture 3 (`0x34`) |
| Everywhere else | the dark field |

**Look**

1. Dark room, one small white light right beside your head, the disc at about 40 cm and facing you, bands at the
   bottom.
2. Turn the disc slowly to the left or right, like a door. Every band runs through the colours from blue to red. Write
   down the order in which the bands turn **green**.
3. The computed turn for green:

| Turn | Band 1 | Band 2 | Band 3 |
|---|---|---|---|
| 18° | **green** | faint deep blue | dark |
| 23° | almost gone, deep red | **green** | faint blue |
| 28° | dark | faint deep red | **green** |

4. Turn the disc upside down (180°), so that the digits are at the bottom, and do the same. Which digit do you see at
   each turn, and does another one shine through?
5. Keep the disc still at about 20° and close one eye at a time.
6. Take a photo at each of the three turns, with the exposure locked.

**Judge**

| Result | Meaning |
|---|---|
| Bands turn green in the order 1, 2, 3 at clearly different turns, and each turn shows one main digit | **Pass.** Three views work |
| Order is right, but two digits are about equally bright at every turn | **Partial.** The angles are right, the overlap is too large. Try two views |
| All bands turn green together | **Fail.** The carriers do not have the computed periods on the disc |
| Another order | **Fail.** The order of the views must be changed |
| Band 1 is bright, band 2 or 3 never lights up | **Fail for that carrier.** The drive or disc cannot make it well |
| Step 5: each eye sees another digit | Stereo works too. If not, tilt can still pass |

A dim BD-RE means nothing: its layer probably reflects less light. A wrong order, or bands that light up together, does count on
BD-RE. Only a BD-R can show how bright and how clean the views are.
