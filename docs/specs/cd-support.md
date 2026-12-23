# CD-R / CD-RW support (2D pictures only)

Status: design, not built (BACKLOG M6.4 step 4). Written 2026-12-18 from the code at `2ca42b1`, the upstream engine source
(`holoburn-engine-src/HoloStudio3D`, `src/DiscImageStudio.Cd`), disc-probe in `ghcr.io/tymec/holoburn:latest` and a
`cd-generate` run in the worker container. Function names are the stable reference; line numbers drift.

## 0. Decision and scope

- HoloBurn supports **CD-R and CD-RW for 2D pictures**: **2D Art** and **Zoetrope**, with **Mixtape** files in the CD data ring.
  It is the same as upstream "2D Reflective Etching": a visible picture made by drawing the data, not a hologram.
- **3D Hologram and Tilt are not available for CD.** The UI greys them out for a CD batch and says why. API, MCP and CLI refuse
  them with a 400. The DVD-only test generators (Rainbow Diffraction Test, test patches, track alignment, direction test) are
  refused the same way.
- Same process as DVD/BD-R: drive setup, a batch with disc kind `cd`, calibration (CD geometry), build, burn (xorriso).
- A CD has no L/R grating pair: that is DVD/BD only, and only for holograms.
- Any disc may always be used. The disc type adds info, never a block. The refusals are the same as for other discs:
  no disc, an image built for another disc kind, a written write-once disc, plus (new) an image larger than the blank.
- Never build or burn with a generic preset when the batch has a measured one (`_build_preset`/`work_preset` already do
  this; §1.3 makes them media-aware).

## 1. Data model

### 1.1 One media constant
New module `app/media_kinds.py` (no FastAPI imports):
- `MEDIA_KINDS = ("dvd", "bdr", "cd")`, `MEDIA_LABEL = {"dvd": "DVD", "bdr": "BD-R", "cd": "CD"}`.
- `CD_TRACK_PITCH_UM = 1.6`, `CD_ONE_X_KBS = 176` (same value as `tray_caps.ONE_X_KBS["cd"]`; xorriso counts CD speed in
  176.4 kB/s steps), `CD_IMAGE_OUTER_MM = 57.5` (cd-generate's `--outer` default).
- `preset_media(preset_id, presets_dir) -> "dvd" | "bdr" | "cd"`. It replaces `is_bdr_preset()` truthiness where the kind is
  decided; `is_bdr_preset` stays as a thin wrapper.
- `HOLOGRAPHIC_KINDS = ("dvd", "bdr")` and `refuse_2d_only(kind, what)`. It raises the one shared 400 (wording in §6).

Every REST validator and MCP enum imports `MEDIA_KINDS`, so they cannot drift apart. The parity test checks this (§6).

### 1.2 Batch
- `media` accepts `"cd"` in `create_batch`, `update_batch` (both say `'media is "dvd" or "bdr"'` today), the batch
  normaliser (`media_kind` in `_normalize_batch`, "dvd or bdr" comment) and `_batch_media`. The old-batch guess learns
  `\bCD-?R(W)?\b` in the name.
- `_snap_media_kind(snap)` returns `"cd"` when `guardrail.is_cd` (today CD counts as `"dvd"`). `_disc_in_drive_media` returns
  the same, so `from_drive` and the spindle offer create CD batches.
- A CD batch keeps `capacity_sectors` (the blank's ATIP capacity, §4.3) and `media_id` (CD-R has no MID: use disc-probe's
  disc identity `ATIP mm:ss:ff`, the lead-in start that names the dye maker, e.g. `ATIP 97:24:01`). `clean_media_id` must
  keep the colons. A CD's media ID names a maker, not a product line, so the spindle match is weaker. It is info only.
- The L/R grating pair (`_preset_lr_pair` / its setter) refuses a CD preset with 400 "CD presets have no L/R grating pair".

### 1.3 Presets
- `preset_files.py`: a CD entry becomes `usable: true` and loses `CD_NOTE`. It is listed with `media_type: "cd"`,
  `track_pitch_um: 1.6`, `total_sectors`. The CD entry check accepts **`sectors`** (upstream's key, see
  `built-in-disc-presets.json`) or `totalSectors`, and it reads `linearVelocityMmPerSecond` (default 1200) and
  `pitchLinear/Quadratic/Cubic` (default 0). Today a real upstream CD preset fails with "missing totalSectors": that is a bug.
- Built-in CD presets ship as `app/presets/cd-builtin.json`, copied from upstream `built-in-disc-presets.json` `cdPresets`:
  `cd-80` (359,849 s, 24.5-56.8 mm), `cd-74` (333,000 s), `ritek-medical-aqua` (359,845 s, 24.911275-57.931155 mm),
  `verbatim-azo-43438` (359,848 s, 24.837775-58.020875 mm), all 1200 mm/s. `holostudio3d presets` does not list them, so
  `_presets_response` adds them like the flat BD-R list. They are generic presets except for a batch whose dye matches.
- A **measured CD preset** (from calibration, §3) is a **flat CD preset file**: the upstream entry keys at the top level, `id` = the
  file's stem (so the batch's `calibrated_preset` names it everywhere), `mediaType: "cd"`, `displayName` (the name the user
  typed), plus the HoloBurn fields `capacitySectors` (ATIP of the measured blank), `mediaId` and `measuredAt`. `sectors` = the
  measured image's sector count (`--sectors` = the ATIP capacity less the 246-sector closing margin, §4.3: 359,600 on an 80 minute blank;
  `capacitySectors` keeps the ATIP value). disc-probe's `disexport --output` writes
  `{"preset": {...}, "fit": ..., "source": ...}`; `_finish_cd_preset` (app/server.py) converts that to the flat file and keeps
  `fit` and `source`. The reader still accepts the upstream `{"cdPresets": [entry]}` shape. The export writes `<name>.json.part`
  and the job renames it when it is done, so a failed export leaves no broken file in the preset list.
- `work_preset()` becomes media-aware. It uses the calibrated preset, else the default preset for the active batch's kind:
  `default_preset` for DVD, the existing BD default for BD-R, `cd-80` for CD (`cd-74` when `capacity_sectors < 345,000`).
  `preset_mismatch()` compares kinds with `preset_media`.
- `ESTIMATED_ISO_BYTES["cd"] = 737_000_000`. `check_generation_limits("cd")`.
- `detect_iso_media_format()` returns `"cd"` when meta `media_type == "cd"` or the sidecar `<iso>.json` has
  `"format": "cd-rom-mode1-v1"`. Never guess by size alone.

## 2. Build path

### 2.1 Which generators take CD
| Endpoint | CD | How |
|---|---|---|
| `generate_art2d` | yes | `cd-generate` (§2.2) |
| `generate_zoetrope`, `preview_zoetrope` | yes | composed disc PNG -> `cd-generate`. `engine` is ignored on CD; meta `engine: "cd-generate"` |
| `generate_hologram`, `generate_tilt`, `generate_diffraction_test` (+ test patches, direction, track alignment) | no | `refuse_2d_only` right after `_build_preset`, before any upload is saved |
| `apply-mixtape` (`/api/outputs/{id}/apply-mixtape`) | yes, as a rebuild | a CD image cannot be spliced (the engine owns its ISO9660 layout): the same picture is built again with the Mixtape as `--data-dir` (`_start_cd_mixtape_rebuild`). Same preset (`meta.preset`) and N rules as a first build, 16-sector reserve, volume label from the staging, `data_band_mm` refreshed from the sidecar. The picture comes from `<output>/cd-source/picture.png` (a Zoetrope's `<slug>-zoetrope.png`, else `uploads/<output>/art-disc.png`); none left is a 409. In place the new image is `<iso>.part`, stamped with the old disc ID and swapped in once finished (a failed or cancelled run leaves the old ISO and JSON files); a copy is a new output with a new ID. `tests/test_cd_mixtape_apply.py` |

The kind is `preset_media(resolved preset)`, so a key that leaves `preset` out on a CD batch gets the CD preset, and 3D is refused.

### 2.2 `cd-generate` call
New module `app/cd_build.py` (pure, testable):
- `cd_generate_argv(image, out_iso, geo, *, data_dir, file_position, volume_label, tone_levels, reserve_tail)`:
  `disc-image-studio cd-generate --input IMG --output ISO --r0 R0 --r1 R1 --sectors N --velocity V --outer 57.5
  --pitch-linear .. --pitch-quadratic .. --pitch-cubic .. --tone-levels 2|4 --volume-label L
  [--data-dir D --file-position inner|outer] --reserve-tail-sectors 16`. Options are plain `--name value`, and the CLI has
  no `--help` (checked).
- **Sectors to build.** `N = preset sectors`, capped at the blank's usable room: the batch's `capacity_sectors` (ATIP) less a
  246-sector margin the disc needs to close (`cd_build.cd_usable_sectors`, never below 90 % of the ATIP; upstream disc-probe's
  own CD image is 359,600 for "IMAPI needs room to close the disc"). Example: the owner's blank has ATIP capacity 359,846 and cd-80
  has 359,849, so N = 359,600. The preset may be larger than the blank by 3 sectors or fewer (it is cut to the usable room; 3 sectors
  move r1 by about 0.0005 mm, the whole cut by about 0.04 mm). A bigger gap means the preset is for another disc: 409 "This preset is for a disc of N sectors; the
  batch's CD-R holds M. Calibrate, or pick cd-74." It never builds an image that will not fit (§4.3).
- `shades` (2D Art) maps to `--tone-levels 4` on CD. Otherwise 2 levels. The BD carrier fields are ignored.
- **Picture canvas.** The engine maps the square picture to a disc of radius `--outer` (57.5 mm), not r1. `art_layout.compose`
  gets `canvas_mm = 2 * 57.5 = 115` for CD (DVD uses `2 * outerRadiusMm`). Zoetrope: `_zoetrope_band` (25-56.5 mm) already fits
  inside a CD band. `_compose_zoetrope_disc` draws on a 120 mm canvas, so it is re-scaled to 115 mm for CD, or it takes
  `canvas_mm`.
- **Runs locally.** It takes seconds here (a 359,846-sector image, before the closing margin was added with files in the inner or outer ring came out with rc=0;
  progress lines `CD data progress NN.N %`, so the job progress parser must accept
  `93.5 %` with a space). The render worker is not used for CD in v1:
  `--data-dir` is a folder and the worker protocol uploads files only. Adding `cd-generate` to both `ALLOWED` tables is a later
  job.
- Output: `<slug>.iso` and the sidecar `<slug>.iso.json` (`parameters`, `drawingStartLba`, `drawingEndLbaExclusive`,
  `filesAtOuterRing`, `format`). Keep the sidecar: the ring overlay and `detect_iso_media_format` read it. Meta: `media_type: "cd"`,
  `iso_sectors: N`.

### 2.3 Disc ID strip on CD
CD Mode 1 sectors reach the track in file order (CIRC interleaves over about one sector), so the ISO's last 16 sectors lie on the
outer rim: 16 sectors x 16 mm = about 256 mm of track, 0.7 of a turn at 57 mm. `disc_id.stamp_iso` and the burn-time serial
(`_prepare_burn_serial`) work unchanged. The tail must be free first, and **today it is not**: in a test build with inner files,
the drawing ran to the last sector. With outer files, the last sector held the file data, so stamping there would destroy a file.
- **Plan:** new `cli-patch/cd-reserve-tail.patch` adds `--reserve-tail-sectors K` to `cd-generate`. The ISO volume size is N-16 (the patch
  reserves the tail inside the volume); the file is still N sectors, with the last 16 zeros. The
  drawing (inner layout), or the drawing plus the outer-ring files (outer layout), end K sectors earlier. The tail is zeros.
  Both Dockerfiles apply it like the other patches, and `tests/test_dockerfiles.py` lists it.
- `_stamp_generated_iso` already skips only `bdr`. With the patch, CD goes through the DVD path. A full tail still fails the
  job (`DISC_ID_REFUSED`), which is the safety net if the patch is missing.
- Fallback if the patch cannot be done: zero the last 16 sectors for an inner-files image (the picture loses 0.7 turn of one
  1.6 µm track, which cannot be seen), and for an outer-files image force inner on CD. Do not ship an outer layout without a tail.

### 2.4 Mixtape on CD
- The staging folder is materialised as `--data-dir` (folders Audio/Video/..., the guide and the playlist, as HoloBurn writes
  them for DVD). Subfolders work (checked: `Audio/01 - A long track name with spaces.mp3` was accepted). Name/Joliet limits are
  still to be read back on a real disc.
- Room: `compute_mixtape_layout` / `disc_geometry_for_preset` get a CD branch. Capacity is N - 16 - filesystem overhead; a
  700 MB disc leaves about 690 MB. `mixtape_media` budgets use it. The zone maps to `--file-position` (inner default).
- Ring geometry (client and server, one formula): `r(s) = sqrt(r0² + (r1² - r0²) * s / N)` for sector s. The data band is
  `[r(0), r(drawingStartLba)]` (inner) or `[r(drawingEndLbaExclusive), r(N - 16)]` (outer), from the sidecar after a build,
  and from the same plan before a build.

### 2.5 Previews
- Client (`drawArt2dPreview`, `drawZoetropeCanvas`, ring overlay): CD band r0-r1 of the preset, hole about 24.5 mm, picture
  square 115 mm. Same stage as DVD (DESIGN.md "Preview"). The LED shader gets `uDiscFormat` 2.0 = CD (pitch 1600 nm): a
  matte picture with weak rainbow, labelled "simulation". It must not show a hologram look.
- Server output preview: after a CD build, run `disc-image-studio cd-preview-track --track ISO --output preview.png --size 1000`
  with the same geometry. It is what MCP `view target=output_preview` returns. When the batch's measured preset is not the build
  preset, also `cd-preview-warp ... --actual-r0/--actual-r1/--actual-pitch-*` -> `preview-measured.png` (approximate: `cd-preview-warp` has no reserve-tail option, so it lays out 16 sectors more than the real image), the "what you will
  really see" picture (the cd-prep Ritek example: rings survive, spokes smear).

## 3. Calibration for CD

disc-probe has CD support: `random/timing/geo/info --media cd`, `disexport --media cd` ("a CD fit gives a CD preset"), geo's
CD default speed 8x = 1411 kB/s, and an angle ladder over `--ranges` (default 3-85 % of the recorded area). `--cd-clv` is
experimental: do not use it. HoloBurn passes no `--media cd` today.

What the owner does (Calibrate tab, `#cal-media` gets "CD-R"):
1. **Read the blank.** Insert a blank CD-R from the batch and press Refresh. HoloBurn stores the batch's `capacity_sectors`
   (ATIP) and `media_id`.
2. **Make the measuring image.** `POST /api/calibrate/random` with `media=cd` runs
   `discprobe random --media cd --sectors <usable> --output CALIB_DIR/random-cd.iso.part` (about 700 MB; `<usable>` = the ATIP capacity less the 246-sector closing margin, 359,600 on an 80 minute blank, §4.3). It is a separate
   file, so the 4.5 GB DVD `random.iso` survives. It gets its own reserved item id, `__calibration_random_cd__`.
3. **Burn it**: the normal burn path, xorriso, lowest speed. Random data does not care about the sector layout, so Mode 1 is
   fine (disc-probe's `--cd-sector` exists only for rings/image/tiles). It counts as calibration cost, like the DVD one.
4. **Measure**: `timing --media cd`, then `geo --media cd [--speed]` (`calibrate_timing/geo` accept `media=cd`; geo's MCP enum
   gains `cd`).
5. **Save the preset**: `calibrate_export` with `media=cd` runs `disexport --geo latest --media cd --sectors <usable>
   --output PRESETS_DIR/<slug>.json`. HoloBurn then adds `capacitySectors`/`mediaId`. The finished export marks the batch
   calibrated (existing `_run_job` hook).

One measuring blank, then pictures. disc-probe's three-blank route (measure, grid, picture) adds `--along-track-frames` from a
grid disc. It is optional and stays out of v1.

## 4. Burn path

### 4.1 Command
`burn_iso` already switches to xorriso when `guardrail.is_cd`. For a CD image:
`xorriso -as cdrecord -v dev=DEV speed=N -dao -nopad [-eject] ISO`. That writes Mode 1, DAO, a closed session: what the
engine's `cd-rom-mode1-v1` image is cooked for. No `stream_recording`, no `-multi`, no `-overburn` (xorriso's cdrecord mode has
none, and the format only allows about 3 sectors over). The speed clamp `1..16` becomes `1..52` for CD. The default is the
lowest speed the drive lists for the blank.

### 4.2 Speeds (bug)
`_probe_drive_snapshot` turns write-speed descriptors into x with `DVD_ONE_X_KBS` for every non-BD disc. For a CD, 4x/8x/16x/24x
(706/1411/2822/4234 kB/s) come out as 1/1/2/3. That is very likely the "drive offers 1-3x" seen on the BDR-UD03.
`tray_caps.parse_probe` already uses 176 for CD. Fix: `one_x = CD_ONE_X_KBS` when `guardrail.is_cd`. The default list for CD is
`[4, 8, 16]`. `speed=N` then asks for a real CD multiple.

### 4.3 Capacity (the 295,232 question)
How it is derived today: `_probe_drive_snapshot` matches `\((\d+)\s+sectors\s+free\)` in disc-probe `info`'s line
`Next writable address: LBA x (N sectors free)`. That N is `free_blocks` from READ TRACK INFORMATION on track 1, and disc-probe's
`capacity_words` calls it "writable capacity of this blank". The ATIP line (`last lead-out start 79:59:71 = LBA 359846`) is
printed but never parsed. The UI uses `free_sectors` for "Free Sectors", the `#cal-sectors` prefill and "fits the loaded disc".

Why 295,232: it is exactly 9,226 x 32, and 9,226 x 39 = 359,814 <= 359,846. Fixed-packet writing has 32 user blocks plus 7 link
blocks per packet. The drive reports free blocks for the write type in its Write Parameters page (05h), which is
fixed-packet now. A DAO burn sets SAO itself, and the space is the ATIP lead-out start: (79*60+59)*75+71 - 150 = 359,846.
**Hypothesis, to be confirmed on the drive (§8).**

Proposal:
- Parse `ATIP: ..., lead-in start A, last lead-out start M = LBA K`. For a blank CD: `capacity_sectors = K` (`disc_subtype 0`,
  as disc-probe's own `recordable_capacity` does). Keep the raw value as `track_free_blocks`. Report `free_sectors =
  capacity_sectors` for a blank CD. `capacity_source: "atip"`.
- When `track_free_blocks / K` is about 32/39, add the info note: "The drive counts 295,232 sectors for packet writing; a
  disc-at-once burn uses the whole 359,846 (ATIP)."
- **Closing margin.** An image never fills the whole ATIP capacity: the disc needs room to close (IMAPI's rule; disc-probe's own
  image is 359,600 on an 80 minute blank). `usable = max(ATIP - 246, 90 % of ATIP)`. The measuring image, the measured preset's
  `sectors`, the picture build (`cd_build_sectors`) and the burn check all use `usable`; the UI keeps showing the ATIP as the disc's
  capacity. The batch's capacity is the ATIP of the disc in the drive when a CD is in it (a stale batch value is corrected and the
  calibration says so).
- At burn: refuse with 409 when the image has more sectors than `capacity_sectors`. "This image has 359,849 sectors; the CD-R
  in the drive holds 359,846. Rebuild it for this batch." Between `usable` and the ATIP it is refused too ("... needs 246 sectors
  of room to close, so at most 359,600 fit"). It would fail at the close and waste the blank. It is a size check,
  not a disc-type block. When the capacity is unknown, add an info note only.
- Build side: §2.2 caps N at the usable room (the ATIP less the margin), so images built for the batch always fit.
- If the drive really writes only 295,232 in DAO (§8 says no), fall back to building N = 295,232 with the same preset spiral.
  The picture then ends at r ≈ sqrt(24.5² + (56.8² - 24.5²) * 0.8204) ≈ 52.5 mm (preset sectors drive geometry; the ISO length is
  the capacity). That needs a separate `--image-sectors` in the reserve-tail patch.

### 4.4 Guardrail
`analyze_drive_media` for CD: `format: "cd"` (today `None`, so a DVD image on a CD-R, or the other way round, is not caught).
`is_rewritable` for CD-RW. The title is `"CD-R (2D pictures)"` / `"CD-RW (2D pictures)"`, and "experimental" goes. The note:
"CD takes 2D pictures (2D Art, Zoetrope), not holograms. The picture is etched in the data, and its contrast depends on the dye:
Ritek Medical Aqua and Verbatim AZO are measured. CD-RW gives a fainter picture." `recommended_speed` = lowest CD speed.

### 4.5 After the burn
- The disc ID read-back works as for DVD (`read_tail` via READ CAPACITY: a DAO track reads to its last sector). The existing
  "written disc" check before a burn then works for CD too.
- Batch accounting: `_record_burn_in_batch` counts a burn only when `detect_iso_media_format == _batch_media(b)`, so `"cd"` on both
  sides counts and a CD burn never counts against a DVD batch: it is logged there with `uncounted` and no disc number. The rules for test burns, rejected media and calibration cost do
  not change. `REJECTED_MEDIA_MARKERS` gains xorriso's "is not suitable"/"not blank" wording only after it is seen on the drive.
- Auto-delete of the ISO after the burn: unchanged (a CD ISO can be rebuilt from its project).

## 5. UI (app.js / index.html; DESIGN.md: disabled = 45 % opacity plus a visible muted reason; never `title` only)

### 5.1 Where 3D Hologram and Tilt get disabled
State: `activeBatchMedia()` reads `activeBatchData.media`. Everything below recomputes on batch change and on `loadBatch`.
1. **Rail tabs** `[data-tab=hologram]`, `[data-tab=tilt]` (index.html ~78-79): class `is-unavailable` (45 % opacity),
   `aria-disabled="true"`. They stay focusable and clickable: navigation is never a dead end. Under the label, a muted sub-line
   reads "Not for CD". With the rail collapsed, the sub-line is hidden and the in-tab notice carries the reason.
2. **In the tab** (`#form-hologram`, `#form-tilt`): a notice at the top (DESIGN "notice": `--raised` strip, icon, bold title,
   one line, small buttons). The title is "3D Hologram is not available for CD" / "Tilt is not available for CD". The line:
   "This batch holds CD-R. Its 1.6 µm track pitch is too coarse for holographic views. CDs take 2D Art and Zoetrope."
   Buttons: "2D Art" and "Switch batch", each with the `#i-go` icon.
3. **Generate buttons** ("Generate Hologram ISO", "Generate Tilt ISO"): `disabled`, with muted text next to them: "Not
   available for a CD batch."
4. **DVD-only test buttons** (`data-dvd-only`, index.html ~636/694; app.js ~1354 disables them for BD-R today): generalise to
   `data-media="dvd"`, disabled with the same muted reason for CD and BD-R.
5. **Entry points that jump to Hologram/Tilt** (library actions ~11529-11620, projects ~13586/13625, empty-state
   `#btn-empty-new-holo` ~13752): they still switch tabs and land on the notice. `#btn-project-new` (~13882) opens 2D Art for a
   CD batch.
6. Hologram/Tilt preset menus never list CD presets. 2D Art/Zoetrope menus list the CD group for a CD batch.

### 5.2 Other CD UI
- Preset list (`loadPresets` ~1393, badge ~1440): a third group "CD" with badge `CD-R`, usable. There is no L/R pair control
  for CD rows.
- Drive card (~894, ~1020, ~1041): badge `CD-R`/`CD-RW`. "Capacity (ATIP)" instead of "Free Sectors" for CD, and the
  packet-count note in the raw box. `#cal-sectors` prefill uses `capacity_sectors`.
- Spindle offer (`spindleDiscType`, ~933): `"CD-R"` -> `media: "cd"` (`SPINDLE_DEFAULT_COUNT["CD-R"] = 10` already exists).
  The batch create/edit forms get the kind as a segmented control: DVD | BD-R | CD.
- Calibration wizard (`#cal-media`, `applyCalMedia`, `updateCalibrationWizardUI` ~1596-1640): a CD-R option, the steps of §3.
- Burn modal (~2287-2293): media label "CD-R", engine xorriso, speed list from the CD speeds, the capacity line.
- 2D Art button label: "Generate 2D DVD ISO" becomes "Generate 2D ISO" (the kind is in the preset).
- Contrast info under the 2D Art/Zoetrope preset select for a CD preset (muted, one line): "CD pictures are etched in the data:
  plain grey-on-dye contrast, best under one bright light. 4 tone levels (Shades) are untested on CD."

## 6. REST / MCP / CLI parity

| Surface | Change |
|---|---|
| REST | `media` accepts `cd` (batches, calibrate random/geo/export). Hologram/tilt/test generators: 400 (wording below) for a CD preset. Burn: 409 for size or format. `GET /api/drive/info` adds `capacity_sectors`, `capacity_source`, `track_free_blocks`. |
| MCP (`mcp_tools.py`) | `batch` (~901) and `calibrate` (~934) enums come from `MEDIA_KINDS`. `generate_hologram`/`generate_tilt` descriptions say "DVD/BD-R only; CD batches use generate_art2d / generate_zoetrope". `list_presets` shows CD presets usable. `drive_info` passes the new fields through. The server instructions string ("CD/DVD/BD-R") stays true. |
| CLI (`cli/holoburn.py`) | `generate` passes `--preset` through (CD works through the server). `drive info` prints "capacity (ATIP)". A 400 is printed as is. |

Refusal wording, one string in `media_kinds.py`: "3D Hologram, Tilt and Test Discs need a DVD or BD-R: a CD's 1.6 µm track pitch is too
coarse for holographic views. Use 2D Art or Zoetrope for CD."

Tests (`tests/test_mcp_parity.py` and new `tests/test_cd_support.py`):
- MCP `batch`/`calibrate` enums == `MEDIA_KINDS` == what the REST validators accept (POST each kind; `"cd"` -> 200, `"hd"` -> 400).
- `generate_hologram`/`generate_tilt` through MCP with no preset on a CD batch -> a tool error with the 400 text, and the
  same through REST and the CLI client (shared message).
- Parity's route list: no new UI route is left without a tool or a stated exclusion.

## 7. Mock layer (docs/specs/mock-drive.md) and tests

Mock changes (`app/mock_drive/`):
- `render.py`: the ATIP line computes MSF from the disc's ATIP capacity (today it hard-codes `79:59:74` next to any LBA).
  New disc field `atip_sectors` (default 359,846) and `write_type: "packet"`. With packet, "Next writable address ...
  (295232 sectors free)" uses `floor(K / 39) * 32`, as the BDR-UD03 does.
- `profiles.py`: a `pioneer-bdr-ud03` drive with CD descriptors 4/8/16/24x (706/1411/2822/4234 kB/s) and DVD/BD speeds.
  Disc `cd-r` gets `atip_sectors 359846`, `cd-r-74` gets 333,000. CD-RW stays.
- `burner.py`: xorriso on CD refuses an image larger than `atip_sectors` before writing. The wording is from the real
  xorriso, captured in §8, until then a placeholder marked TODO. `-dummy` works on CD-R. growisofs on CD fails (it already does,
  ~200).
- `discprobe/__main__.py`: `random/timing/geo/disexport --media cd` produce CD-shaped outputs and a `cdPresets` file with
  `sectors`.
- Scenario `cd-spindle.json`: a CD batch of 10, a blank CD-R in the BDR-UD03, an uncalibrated batch. Add it to the
  bug-bash list in mock-drive.md §9.

Tests (none needs a drive; all are order-independent):
- `test_cd_capacity.py`: the snapshot parse of real disc-probe text (fixture taken from the owner's drive later; now synthetic)
  gives `capacity_sectors 359846`, `track_free_blocks 295232` and the note. The CD speed conversion gives `[4, 8, 16, 24]`.
  Burn of a 359,849-sector image on a 359,846 blank -> 409, of 359,846 -> 409 (no room to close), of 359,600 -> runs `xorriso ... -dao`.
- `test_cd_build.py`: `cd_generate_argv` for cd-80 on a 359,846 batch (N = 359,600), for Ritek, with Mixtape inner/outer.
  The canvas is 115 mm. A 4,000-sector gap -> 409. Generator refusals (hologram, tilt, diffraction test) -> 400 with the
  message.
- `test_hologram_box.py`: CD ring radii from the formula with real numbers (r(0) = 24.5, r(N) = 56.8,
  r(0.8204 N) ≈ 52.48) on the client and the server.
- `test_presets_any_kind.py`: update. CD entries are usable, `sectors` is accepted, upstream's built-in file parses with zero
  problems.
- Batch accounting: a CD burn counts on a CD batch, not on a DVD batch. The old-batch name guess works.
- Mock: `test_mock_discprobe.py`/`test_mock_burner.py` cases above. A full mock flow (CD batch -> calibrate -> build 2D ->
  burn -> disc ID read) behind the existing mock fixtures, with `cd-generate` replaced by a stub that writes an N-sector file
  and a sidecar.

## 8. Risks and unknowns (need the real drive or a real burn)

1. **Capacity.** Is 295,232 the packet count (hypothesis) or a real DAO limit? Measure on the BDR-UD03 with a blank CD-R:
   `xorriso -as cdrecord dev=/dev/sr0 -atip`, `xorriso -outdev /dev/sr0 -tell_media_space`, disc-probe `info` raw
   (MODE SENSE 05h write type), then a **laser-off** `xorriso -as cdrecord -dummy -dao` of a 359,600-sector image (the ATIP less the closing margin) (CD-R
   supports test writes; this costs no blank). It decides §4.3. Run it from the CLI. The test burn is not a user feature.
2. **Speeds.** Check that the drive's raw descriptors are CD kB/s (706...) and that §4.2 explains "1-3x". Find out which
   speed the drive really uses for `speed=4`.
3. **Mode 1 cooking.** The engine image is Mode 1 and xorriso writes Mode 1 (disc-probe warns that the wrong layout turns
   textures into noise). Check one burned sector's mode byte with READ CD (disc-probe), and that the picture shows (cd-prep
   PLAN.md go/no-go).
4. **Disc ID on CD.** That the last 16 ISO sectors read back after a DAO burn (READ CAPACITY = N-1), and the reserve-tail
   patch's effect on the picture.
5. **Calibration quality.** Time and quality of `geo --media cd` on this drive. Whether a CD fit is good enough without the grid
   disc. The CD media ID (ATIP lead-in) is too coarse to tell spindles apart.
6. **Contrast.** 2 vs 4 tone levels and CD-RW: unknown until photographed. The info text says so and never blocks.
7. **Mixtape names.** ISO9660/Joliet name and depth limits in the engine's writer. Read a burned disc back on Windows/macOS.

## 9. Work packages

The `server.py` regions each package owns are named by function. Merge order: **A -> (B, C, D in parallel) -> E**. Each rebases
on A. B and C touch different regions of `server.py`. E needs the API fields of A-C.

**A. Media kind core.** Owns: new `app/media_kinds.py`, `app/preset_files.py`, `app/presets/cd-builtin.json`,
`app/bluray.py` (`analyze_drive_media` CD bits, `detect_iso_media_format`). In `server.py`: `_normalize_batch` media, `_batch_media`,
`_snap_media_kind`, `_disc_in_drive_media`, `create_batch`, `update_batch`, `_probe_drive_snapshot` (ATIP capacity, CD speeds),
`work_preset`/`preset_mismatch`/`_build_preset`, `ESTIMATED_ISO_BYTES`, `check_generation_limits`, `_presets_response` (CD
listing), the L/R pair setter. Accept: §1 and §4.2-4.4 hold, and `GET /api/drive/info` shows the capacity fields. Tests:
`test_cd_capacity.py` (parse, speeds, guardrail), `test_presets_any_kind.py` update, batch media tests.

**B. CD build.** Owns: new `app/cd_build.py`, `cli-patch/cd-reserve-tail.patch`, `Dockerfile`/`Dockerfile.worker` patch lines,
`tests/test_dockerfiles.py`, `app/art_layout.py` (canvas), `app/mixtape.py` (CD geometry/layout). In `server.py`:
`generate_art2d`, `generate_zoetrope`, `preview_zoetrope`, `_compose_zoetrope_disc`, `_zoetrope_band` callers, `apply-mixtape`
route CD branch, `_stamp_generated_iso` (CD path), the CD output preview step, and the one-line `refuse_2d_only` calls at the
top of `generate_hologram`, `generate_tilt` and `generate_diffraction_test`. Accept: a CD 2D Art and Zoetrope build (stubbed
engine in tests; a real `cd-generate` run in the worker container by hand) give an N-sector ISO with sidecar, disc ID and
preview. 3D is refused. Tests: `test_cd_build.py`, `test_hologram_box.py` CD radii.

**C. Calibrate and burn.** In `server.py`: `calibrate_random`, `calibrate_timing`, `calibrate_geo`, `calibrate_export`,
`_resolve_iso` (`__calibration_random_cd__`), `burn_iso` (CD command, speed clamp, capacity 409, format "cd"),
`_record_burn_in_batch`, `_run_job` calibration-export hook (CD preset fields). Accept: §3 commands carry `--media cd`, and
§4.1/4.3/4.5 hold. Tests: burn argv for CD, capacity refusal, accounting by kind, calibration argv (mock discprobe).

**D. Mock, MCP, CLI parity.** Owns: `app/mock_drive/*` (render, profiles, burner, discprobe, scenarios),
`docs/specs/mock-drive.md`, `app/mcp_tools.py`, `cli/holoburn.py`, `tests/test_mcp_parity.py`, `tests/test_mock_*.py`.
Accept: §6 and §7. The `cd-spindle` scenario runs the whole CD flow in mock mode. Tests: as listed in §6/§7.

**E. UI and docs.** Owns: `app/static/app.js`, `app/static/index.html`, the CSS for `.tab.is-unavailable`,
`docs/wiki/Discs.md`, `docs/wiki/FAQ.md` ("Can I use CD-R?": yes, for 2D pictures), `CHANGELOG.md` (Unreleased), the BACKLOG
M6.4 note (git-excluded). Accept: §5 in both themes. A walkthrough on the mock `cd-spindle` scenario: rail tabs dimmed with
the sub-line, notice, disabled Generate with reason, CD presets in 2D menus only, burn modal speeds 4/8/16/24. Keyboard focus
is visible on the dimmed tabs. Tests: `node --check`. A pytest that the HTML has the `data-media` attributes. A screenshot pass
on the mock (local, never on draco).

Real-drive steps (§8 items 1-3) go to the owner after A-D are merged and before the first CD picture burn. They need one blank
for the measuring disc and one for the picture; item 1 needs no blank.
