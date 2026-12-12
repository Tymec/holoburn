# Changelog

All notable changes to HoloDisc Studio are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.2] - 2026-12-12

### Changed
- The Model Library shows newly imported models without a page reload.
- Userscript 1.3.4: the Import to HoloDisc button now looks like Sketchfab's own
  Download and Share actions and sits next to Download.

### Fixed
- Large models no longer show holes in the 3D preview. Vertices split at
  texture seams are joined before the preview is simplified.
- Rigged glTF models show their posed shape (the first animation frame when
  there is one) instead of the bind pose, and parts no longer float away.
- A sky box around a scene no longer hides the model inside it.
- Glowing (emissive) parts are drawn bright instead of dark.
- Toon models whose outline shells covered them in wrong colours now show
  their real textures.
- Untextured models coloured by materials or vertex colours are no longer grey.
- Userscript 1.3.5: imports get the right model name and author.
- Userscript 1.3.4: Sketchfab import works again. The model is downloaded in the
  browser with your login and uploaded to HoloDisc, instead of the server trying
  to fetch a link it has no access to. A failed import names the link it used.

## [1.0.1] - 2026-12-11

### Added
- **2× copies for large pictures.** The Copies cap is now always at least 2, and
  a Seam Feather slider (default 4 mm) dithers the seam between copies. The CLI
  gets a `--seam-feather` option through `cli-patch/seam-feather.patch`.
- **Disc layout grid and snap.** Grid and Snap toggles under the disc preview;
  Alt drags freely. The grid size is set in Settings (1–20 mm, default 5).
- **Tilt preview controls.** Drag to move, scroll to zoom and Shift+scroll to
  rotate, plus a Rotate field. The rotation is baked into the burned picture.
- **Zoetrope preview zoom.** Scroll zooms around the cursor (up to 8×), drag
  pans while zoomed, and Reset Zoom or a double-click shows the whole disc.
- Multi-part model archives (for example ZBrush SubTool exports) are merged
  into one model, keeping each part's colours.
- Model Library: colour thumbnails, a Burn Outcomes list in the inspector, and
  linking a batch entry to a library model.
- Settings: preview quality (low to ultra).
- Userscript auto-update banner, `SECURITY.md`, `docs/DRIVES.md` and a drive
  report issue form.

### Fixed
- Multi-part textured models (such as many FBX files) no longer turn into
  rainbow noise in the previews and textured renders. Toon outline shells are
  dropped.
- Sketchfab import: the userscript uses the page's own login session, and when
  Sketchfab answers without a download link it shows what came back instead of
  a false "not signed in" error (userscript 1.3.2).
- 3D previews keep their shape: quadric decimation replaces vertex clustering.
- Mesh previews no longer block the server while a model loads.
- Path traversal in custom preset rename, delete and assign.
- Sample depth, frames, SBS and L/R-pair jobs failed with a `NameError`.
- Layout, spacing and preview sizing polish across the studio tabs.

### Changed
- Python dependencies updated (FastAPI 0.165, Uvicorn 0.56, NumPy 2.5,
  Pillow 13, SciPy 1.18, OpenCV 5.1, trimesh 5.2).

## [1.0.0] - 2026-12-11

First public release.

[1.0.2]: https://github.com/Tymec/holodisc-studio/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/Tymec/holodisc-studio/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/Tymec/holodisc-studio/releases/tag/v1.0.0
