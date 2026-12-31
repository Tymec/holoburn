# A picture that runs through the Mixtape

Status: research (2026-12-24). Nothing is built and no disc has been burned. The numbers come from small simulations and
from reading code. Related: [`dvd-player-mixtape.md`](dvd-player-mixtape.md), [`bdr-carriers.md`](bdr-carriers.md),
[`full-parallax.md`](full-parallax.md), [`cd-support.md`](cd-support.md).

**Question.** Today the files sit in a solid grey ring and the picture has to stay out of it. Can the picture (2D art,
hologram, tilt, zoetrope) run through the file area, so that the files are hard to notice and a normal PC still reads them?

## In short

**Yes: cut the grey ring into many very thin rings with picture between them ("spread rings").** The track is one long
spiral, so a file that fills a few turns is a ring only a few µm wide. Up to about 12 µm the eye should blend it with the
picture beside it, and 20 to 25 µm is borderline. The grey band becomes a wider area where the picture is evenly dimmer.

| | BD-R / BD-RE | DVD | CD |
|---|---|---|---|
| Verdict | **best: songs blend as whole files** | works, but whole songs may show as fine rings until files can be split | not in the first version |
| A 5 MB song at r = 50 mm is | 5.6 µm wide | 30 µm wide | 199 µm wide |
| Largest piece that blends (borderline) | about 10 MB (20 MB) | about 2 MB (4 MB) | about 0.3 MB |
| 230 MB of songs at 25 % share takes | a 1.0 mm area | a 5.2 mm area | does not fit |
| Light lost there | 25 % | 25 % | - |

- **Share** = the part of the turns in the area that belong to files. 25 % share: 25 % less light, 4 times the width.
- **No capacity is lost**, the area is only wider. No new file system is needed as long as files stay in one piece.
- It does not make files invisible: the area stays dimmer, with a weak grey haze over dark parts.

Marks: **spec** = in a standard, **code** = read in this repo, **sim** = measured with a script on a model (not on a
disc), **measured** = tried on real files, **reported** = others say or publish it, **guess** = our reasoning, untested.

## Where a sector lies

`lba_to_radius_mm` (`app/mixtape.py`) treats the track as equal area per sector (code). Computed from the track pitch and
channel bit length, for the measured `verbatim-dvd-r-azo-43533` preset and a 25 GB BD-R (sim):

| | DVD | BD 25 GB | CD |
|---|---|---|---|
| Track pitch | 0.74 µm | 0.32 µm | 1.6 µm |
| Smallest unit we can place | sector, 5.14 mm of track | cluster of 32 sectors, 71.7 mm | sector, about 16 mm |
| That unit at r = 24 mm | 12.3° (29 per turn) | 171° (2.1 per turn) | about 37° (9.8 per turn, r = 25) |
| That unit at r = 58 mm | 5.1° (71 per turn) | 71° (5.1 per turn) | about 16° (22.8 per turn) |
| MB per mm of radius at r = 30 / 40 / 50 / 57 | 101 / 135 / 169 / 193 | 539 / 718 / 898 / 1023 | 15 / 20 / 25 / 29 |

Width of a solid ring at r = 50 mm, in µm (sim):

| File size | 1 MB | 5 MB | 10 MB | 30 MB | 100 MB | 700 MB |
|---|---|---|---|---|---|---|
| DVD | 5.9 | 30 | 59 | 178 | 592 | 4141 |
| BD | 1.1 | 5.6 | 11 | 33 | 111 | 780 |
| CD | 40 | 199 | 398 | 1194 | 3979 | 27852 |

### Rewriting only some sectors of an error-correction block

- **DVD (16 sectors per block): no problem** (sim, Reed-Solomon product code 208 x 182). Replacing 1 of the 16 sectors
  changed 7.5 to 7.7 % of the bytes in the other 15, all of them in one row out of 13: the outer parity row. That row
  never carries picture bytes we choose. So a file may start and end at any sector.
- **BD (32 sectors per cluster): use whole clusters** (sim, `bluray._bdr_user_positions`). Every sector is spread over
  all 432 frames of its cluster, 4 to 5 bytes per frame. A file sector cannot be given a place, it only turns the whole
  cluster greyer. `cluster_align = 32` already exists in the layout.
- **CD:** the CIRC interleave smears a sector over roughly two sector lengths (spec, ECMA-130, from memory).

### How grey is grey

BD, through the real 1-7PP coding, light carrier `0x11`, dark `0xaa` (sim). `k` of 32 sectors hold file data, brightness
of a pure light cluster = 1:

| k | 0 | 1 | 4 | 8 | 16 | 24 | 32 |
|---|---|---|---|---|---|---|---|
| Light part (sectors in a row) | 1.00 | 0.95 | 0.87 | 0.75 | 0.52 | 0.29 | 0.08 |
| Dark part (haze) | 0.005 | 0.007 | 0.015 | 0.025 | 0.044 | 0.059 | 0.08 |

So for a share `f`: light falls to about `1 - f`, and haze over dark parts is about `f x 8 %`. At `f = 25 %` the
contrast falls from about 200:1 to 30:1. The DVD haze is not computed (the repo has no EFM+ table for it); we assume the
same order (guess). The test disc must measure it.

## The options

| Option | Result | Verdict |
|---|---|---|
| (a)+(c) Pick single sectors that are dark in the picture | DVD only. No light lost in line art, but 60 to 1600 pieces per song | Later extra for DVD holograms, or never |
| (b) Turns of file, then turns of picture | Works for DVD and BD and every picture type, even dimming, files mostly in one piece | **Build this** |
| (b2) k of the 32 sectors in each BD cluster | Same dimming as (b), but thousands of 16 KB pieces | Reject |
| (d) Picture bytes as padding inside MP3 or ZIP | Changes the user's file and its size and hash | Reject |
| (e) Reversible coding so data looks like picture | A PC would show coded files, not the originals | Reject |
| ISO 9660 interleave (file unit + gap) | Linux refuses it: "Interleaved files not (yet) supported" ([source][isofs]) | Reject |

### Option (a)+(c) in numbers (DVD, sim, all 2.3 M sectors)

- **Hologram line drawing** in a 92 mm window at 12 o'clock, file area 46 to 57 mm: 91 % of the sectors (1746 MB) hold no
  light at all, so nothing is lost. Cost: about 118 pieces per 5 MB song. Using only the angles outside the window:
  62 % (1186 MB) and 63 pieces per song. The haze then fills just that part, so the window's edge would show (guess).
- **Photo over the whole disc**, 200 MB, darkest sectors first: from 50 mm outwards 4.2 % of the light is lost, but 1194
  pieces per 5 MB song. In runs of 8 sectors: 10.7 % lost, 305 pieces.
- Not possible on BD (interleave, above).

It saves light, but no safe file system layout takes that many pieces (see "What computers accept").

### Option (b), spread rings, in numbers

Eye model: 1 arcminute blur at 350 mm = 102 µm. Ripple left after the blur, as a share of the mean light, for rings at a
fixed step (sim):

| Width of one file ring | f = 10 % | 20 % | 30 % | 50 % |
|---|---|---|---|---|
| 12 µm | 2 % | 0 | 0 | 0 |
| 20 µm | 9 % | 1 % | 0 | 0 |
| 30 µm | 15 % | 9 % | 2 % | 0 |
| 45 µm | 18 % | 23 % | 14 % | 1 % |
| 90 µm | 21 % | 39 % | 49 % | 41 % |

A higher share hides the rings better (smaller gaps) but dims more. Varied positions (needed, see below) leave more ripple
than a fixed step. Whole albums, random file sizes, varied positions,
area measured in from r = 57 mm (sim, RMS ripple; under about 5 % should look smooth, guess):

| Disc | Files | Share | Largest piece | Pieces | Area | Ripple |
|---|---|---|---|---|---|---|
| DVD | 30 songs, 231 MB | 25 % | whole files (3 to 12 MB) | 30 | 5.2 mm | 20 % |
| DVD | same | 25 % | 4 MB | 70 | 5.2 mm | 7.5 % |
| DVD | same | 25 % | 2 MB | 128 | 5.2 mm | 1.9 % |
| DVD | 12 FLAC, 349 MB | 25 % | whole files | 12 | 7.8 mm | 43 % |
| DVD | one 700 MB film | 40 % | 7.8 MB | 90 | 9.8 mm | 19 % |
| BD | 30 songs, 231 MB | 25 % | whole files | 30 | 1.0 mm | **2.1 %** |
| BD | 12 FLAC, 349 MB | 25 % | whole files | 12 | 1.5 mm | 14 % |
| BD | same | 25 % | 10 MB | 42 | 1.5 mm | 1.5 % |
| BD | one 700 MB film | 25 % | 10 MB | 70 | 2.9 mm | 2.0 % |
| BD | one 700 MB film | 25 % | 20 MB | 35 | 2.9 mm | 9 % |
| BD | one 4 GB film | 25 % | 44 MB | 90 | 16.8 mm | 19 % |

A CD with 8 songs (65 MB) at 40 % would need 113 pieces of 0.6 MB and 6.1 mm.

**Where the area starts** if it ends at 57 mm (sim). "No" means it does not fit:

| Files | f = 10 % | 25 % | 50 % |
|---|---|---|---|
| DVD 200 MB | 45.4 mm | 52.7 mm | 54.9 mm |
| DVD 600 MB | no | 42.8 mm | 50.4 mm |
| BD 600 MB | 50.8 mm | 54.6 mm | 55.8 mm |
| BD 3 GB | no | 43.7 mm | 50.8 mm |
| CD 50 MB | 35.5 mm | 49.5 mm | 53.4 mm |

**Positions must vary.** Several views share the disc in 0.05 mm cells (code). File rings at a fixed step near a multiple
of that can take 0 to 100 % of one view's light in a patch (sim, 1-D model). With positions varied by the golden ratio,
the worst patch of one view lost 26 to 47 % at `f = 25 %` with 3 or 5 views (sim). So some unevenness between views stays.

### Art, hologram, tilt, zoetrope

File rings are full circles, so they take the same share at every angle.

| Picture | Effect | Mark |
|---|---|---|
| 2D art | Even dimming to `1 - f`, dark parts a bit grey. Fine detail along the radius under about 0.1 mm may break up | sim, guess |
| Hologram | Every light line is crossed by thin gaps, so it is dimmer but whole and depth stays. Dark background gets haze, which is easier to see here than in a photo | guess |
| Tilt, several views | As above, plus slightly uneven light between views | sim |
| Zoetrope | Every frame loses the same light, so no flicker is expected | guess |

## What computers accept

| Fact | Mark |
|---|---|
| A file in one piece, wherever it lies, is plain ISO 9660 + Joliet. This is what HoloBurn writes today | spec, code |
| ISO 9660 allows a file in several extents. All but the last must fill whole sectors | spec (ECMA-119, from memory) |
| Linux stops at more than 100 extents of one file ([source][isofs]) | reported (read in source) |
| Windows' CDFS sample driver handles multi-extent files, no small limit seen ([source][cdfs]) | reported (source, partly read) |
| Old macOS ignores the multi-extent flag (xnu-1228 [source][xnu]; [libisofs notes][cookbook] name 10.4.8) | reported |
| macOS 15 shows only the last extent of a multi-extent file, so the file is cut short; Windows reads it in full | measured |
| FreeBSD showed a 5 GB two-extent file as 1 GB in 2018 ([report][bsd]) | reported |
| 7-Zip 26.06 read a file in 40 ISO extents, hash correct | measured |
| 7-Zip read a file in 230 UDF 1.02 extents, hash correct (it also printed "Headers Error", cause not found) | measured |
| 625 UDF extents need a chained list; 7-Zip failed on it, Linux follows it ([source][udf]) | measured, reported |
| One 2048-byte UDF file entry holds at most 234 short extents | code, spec |
| Linux looks for UDF before ISO 9660 on a disc with both ([libblkid][blkid]); Windows also prefers UDF ([IsoBuster][isob]) | reported |

No image was mounted in a real operating system for this study.

**Rule for the build.** First version: never split a file. Then names, sizes and content are as safe as today on every
system. Splitting (at most 90 extents per file, multi-extent in both the ISO and Joliet trees) comes only after the test
disc shows that Windows, macOS and Linux read it right. If macOS fails, use a UDF bridge on DVD (`udf_blocks` exists) or
leave splitting off. A wrong reader would show a cut file, which is worse than a visible ring.

**Speed.** Files in one piece read at normal speed, with one seek between files. A split file on DVD at 8x: a 2 MB
piece takes about 0.2 s and each jump about 0.1 s, so about 65 % of normal speed (guess). Music and video should still play.

## Recommended design

An opt-in Mixtape toggle **"Run the picture through the files (Experimental)"**, off by default, for BD-R/BD-RE and DVD.

1. **Share** `f`: 25 % by default, allowed 10 to 50 %. The area grows from the rim (or hub, or a chosen radius) until all
   files fit.
2. **Pieces.** One file = one piece in the first version. Small neighbouring files may share one piece up to
   12 µm, so tiny files do not make needless gaps.
3. **Placing.** Each piece of `n` sectors gets a slot of `n / f` sectors. Piece `i` starts at
   `frac(i x 0.618) x (slot - n)` inside its slot. No random numbers, so the plan and the preview always agree. On BD every
   start is rounded to a cluster.
4. **Soft edge.** The share falls from `f` to 0 over the last 2 mm towards the picture, so there is no hard border (guess,
   not simulated). Skip it when the area is under 4 mm.
5. **Gaps are never written.** The picture is built over the full disc first, as now, and the files go on top.
6. **Limits.** Hidden mode is refused for CD, for the DVD player option (VIDEO_TS must be one block) and when the area
   would not fit. Files wider than 25 µm are allowed, but named in a warning: "These files may show as thin rings".
7. **No editing in place.** Writing files destroys the picture under them, and `_wipe_old_mixtape` fills with zeros. So a
   disc that already holds a Mixtape cannot get another one in hidden mode; it must be generated again.

**What the user sees before building** (all from the layout, no image needed): a switch "With files / Without files" on
the disc preview, where "with" multiplies the area by `1 - f` and adds the haze; and one line such as "Files spread over
51.8 to 57.0 mm. The picture is about 25 % dimmer there. 9 of 30 files may show as thin rings." The app must not draw the
rings themselves: at screen size they would show a false pattern.

### Honest expectations

- **Should look good:** songs on BD; files up to 2 MB on DVD; busy photos and bright art.
- **In between:** songs of 3 to 12 MB on DVD in one piece (up to 67 µm wide, 20 % ripple). Expect a fine grooved look.
- **Will not look good:** black backgrounds (grey haze); FLAC or video on DVD in one piece; anything above 50 % share.
  A strong point light may show rings that the eye model misses.
- **Someone who looks for it will find it.** "Hard to notice" is a fair promise, "invisible" is not.

## Middle ring

A solid data ring at any radius with picture on both sides needs the same change: the layout must stop assuming that data
touches the hub or the rim. On its own it is still a visible grey band.

Smallest change: a third zone `middle` with a start radius `middle_mm`. `ring_spans` turns it into a sector with
`radius_mm_to_lba`, rounds it to a cluster, and refuses an overlap with the file system or the disc ID. Besides that:

- `holo_lba_range` / `holo_band_mm` hold one free range. Keep them as the widest one and add a list, `free_bands`.
- `parallax.free_space` and `freeSpace` in `parallax.js` must know which side the picture uses. First version: the
  picture runs over the ring and is simply cut there, so nothing is fitted and the user gets a note.
- `_mixtape_ring_conflict` and `mixtapePictureConflict` become a note for `middle`, not an error.

Spread rings then work for all zones: hub, middle and rim only set where the area starts and which way it grows.

## Build order

Each slice is one PR. No test needs a drive, a real picture build or a GPU. "Fake ISO" = a file of a few MB filled with
a known pattern.

1. **Middle ring.** Test: `ring_spans` for DVD and BD starts within one sector / cluster of the asked radius and refuses
   overlaps; on a fake ISO every byte outside the files and metadata is unchanged; files read back through `xorriso`.
2. **Spread placing, core only.** New pure function `spread_spans(sizes, share, start, end, align)` in `app/mixtape.py`,
   used by both the shown layout and the ISO plan. Test: no overlaps, whole clusters on BD, share within 1 % of `f` over
   the area, same result twice; on a fake ISO all gaps are byte-identical and all file hashes match.
3. **Server and MCP.** `hidden` and `share` in the staging file, layout, splice job and manifest; refusals from point 6
   and 7 above. Test: picture fitting is skipped when hidden, conflicts become notes, CD and DVD player are refused with
   a clear message, `test_mcp_parity.py` passes, old staging files still load.
4. **Screen.** Toggle, share slider, with/without preview, cost line. Test: the JS layout helper gives the same numbers
   as Python for a shared table of cases (as the parallax pair does); a static test for the labels.
5. **Test disc.** A generator for the disc below. Test: band radii, file hashes and manifest on a small fake disc size.
   Done: `scripts/hidden_test_disc.py` writes the bands into a copy of a finished full-size picture ISO. See the plan first:
   `python scripts/hidden_test_disc.py --preset bdre-25-cmcmag-cn2 --dry-run`, then add
   `--iso picture.iso --presets-dir <Presets> --out test.iso`. In the container, mount this checkout (the image has no
   `scripts/`), for example at `/src`, and run `python3 /src/scripts/hidden_test_disc.py`; the presets are in
   `/data/Documents/HoloStudio3D/Presets`. It leaves `test.hashes.json` and `test.plan.json` beside the ISO, and
   `INFO/HASHES.TXT` on the disc. A BD-RE gets about 6 GB (the solid and the 50 % band end earlier), a DVD about 1.24 GB.
   Two differences from the table below: the fixed-step band has 25 µm rings, because 25 % of a 100 µm step is 25 µm, and
   all files are noise, no MP3s.
6. **Burn and look** (owner). Then set the default share, the 25 µm limit and the haze number from the result.
7. **Splitting large files**, only if the test disc's split file reads right everywhere. Pieces of
   `max(2 MB on DVD or 10 MB on BD, size / 90)`. Test: a small ISO reader in the test follows all extents and compares
   the hash; 91 pieces are refused; every piece but the last is whole sectors.
8. **Maybe later:** CD (the layout belongs to the external engine), sector picking for DVD holograms.

### Functions to change

| File | Functions |
|---|---|
| `app/mixtape.py` | `MIXTAPE_ZONES`, `normalize_zone`, `ring_spans`, `ring_room`, `compute_mixtape_layout`, `build_iso_filesystem_plan` (the loop that sets `file_lba`), `splice_mixtape_into_iso`, `_manifest`; for slice 7 also `_file_extent_chunks` and `_write_plan` (it seeks once, to `extents[0][0]`) |
| `app/mixtape.py`, keep safe | `_wipe_old_mixtape` (zeros leave dark rings, and it assumes one run per file), `capacity_by_reach` |
| `app/server.py` | `_default_mixtape_staging`, `_load_mixtape_staging`, `_save_mixtape_staging`, `_mixtape_layout`, `_mixtape_staging_payload`, `api_mixtape_update_config`, `_mixtape_space` (return None when hidden, so nothing is shrunk), `_picture_beside_data`, `_mixtape_ring_conflict`, `_apply_mixtape_spec`, `_apply_mixtape_check`, `_prepare_mixtape_splice_spec`, `_splice_mixtape`, `api_apply_mixtape_to_output`, `_start_cd_mixtape_rebuild` (refuse) |
| `app/mcp_tools.py` | the `mixtape` tool's keys |
| `app/parallax.py` + `app/static/parallax.js` | `free_space` / `freeSpace`, only for a middle ring; change both together |
| `app/static/app.js` | `mixtapeBands`, `mixtapeRingRoom`, `mixtapeRoomText`, `mixtapePictureConflict`, `drawMixtapeRingOverlay`, `drawMixtapeDiscCanvas`, `renderMixtapeUI`, `mixtapeApplyDialog`, `saveMixtapeConfig` |
| `app/dvd_video.py` | only if splitting needs UDF: `_file_entry` (a list of extents, at most 234), `udf_blocks` |
| Not changed | the encoders (`app/bluray.py`, `app/parallax.py` patterns, full parallax): files are written over a finished picture |

The BD image must be full size, as an outer ring needs today (`force_full_bdr`).

## Test disc

One BD-RE (can be reused) and one DVD-R or DVD+R of a measured preset. Same plan for both. The picture is half bright art
and half black with thin hologram lines, so every band shows light, dark and lines. Files are generated noise plus a few
real MP3s, with a hash list on the disc.

| Band (mm) | Content | Question |
|---|---|---|
| 26 to 29 | picture only | reference |
| 29 to 32 | solid file ring | how grey is today's ring |
| 32 to 35, 35 to 38, 38 to 41 | `f` = 10 %, 25 %, 50 %, file rings 12 µm wide | dimming, haze |
| 41 to 44, 44 to 47, 47 to 50 | `f` = 25 %, file rings 20, 30, 60 µm wide | from which width rings show |
| 50 to 52 | `f` = 25 %, 20 µm, fixed step of 100 µm | is the varied position needed |
| 52 to 55 | `f` = 25 % with the soft edge | does the border vanish |
| 55 to 57 | one 40 MB file split in 40 extents, plus normal files | does splitting read right |

The fixed file system stays at the hub. If the bands need more data than planned, narrow them, do not raise the share.

1. **Look** in room light, under one small lamp, and with a phone photo at a fixed place. Note for each band: rings
   visible at 35 cm (yes / no), border visible (yes / no), brightness and haze against the reference band.
2. **Read** on Windows 11, a current macOS and Linux: list names and sizes, copy everything, compare hashes. Note which
   file system each one mounted. Check the split file on its own.
3. **Time** one whole file and the split file.

Go ahead if at 35 cm the 12 and 20 µm bands show no rings at 25 % share, and all unsplit files match on all three systems.

### First results (BD-RE, 2026-12-25)

Made with `scripts/hidden_test_disc.py`, burned at 2x, read back in the drive that burned it (Linux). The look is not judged yet.

- **Reading: all 412 files (5,994 MB) match their hashes**, in every band, the file in 40 pieces included.
- **Time**, read straight from the drive with no cache:

| Read | Speed |
|---|---|
| whole 40 MB file, solid ring | 8.9 MB/s |
| 39 MB in one run, at the place of the split file | 9.5 MB/s |
| the 39 MB file in 40 pieces, spread over 154 MB | 5.6 MB/s (twice) |
| three normal files, 50 % share | 8.1 MB/s |
| three normal files, next to the split file | 8.5 MB/s |

So a split file reads at about 60 % of the normal speed, and hiding files at 25 or 50 % share costs about 5 to 15 %.
Windows and macOS still have to read the split file before large files are split in the app.

## Not checked, open doubts

- The haze on DVD and the real look of both disc types. This is the biggest doubt, above all for black backgrounds.
- The eye model is plain blur. Diffraction from thin rings under a point light is not modelled.
- Drives reading across many borders between picture and file bytes. The error correction is valid, so no trouble is
  expected (guess), but the tracking signal of long repeated patterns is known to be the hard part of picture discs.
- Moiré was simulated in one dimension, not on the real cell grid.
- Which side of an ISO/UDF disc macOS mounts, and whether today's macOS reads multi-extent files.
- The standards (ECMA-119, ECMA-130, ECMA-167, ECMA-267, ISO/IEC 30190) were not opened again for this study.
- The scripts are not in the repo. Slice 2's test covers the layout part of them.

[isofs]: https://github.com/torvalds/linux/blob/master/fs/isofs/inode.c
[udf]: https://github.com/torvalds/linux/blob/master/fs/udf/inode.c
[cdfs]: https://github.com/microsoft/Windows-driver-samples/tree/main/filesys/cdfs
[xnu]: https://github.com/apple-oss-distributions/xnu/blob/xnu-1228/bsd/isofs/cd9660/cd9660_lookup.c
[cookbook]: https://dev.lovelyhq.com/libburnia/libisofs/raw/branch/master/doc/devel/cookbook/Multi-Extent.txt
[bsd]: https://lists.freebsd.org/pipermail/freebsd-fs/2018-August/026544.html
[blkid]: https://github.com/util-linux/util-linux/blob/master/libblkid/src/superblocks/superblocks.c
[isob]: https://isobuster.com/it/help/file_system
