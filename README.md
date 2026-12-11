<p align="center">
  <img src="docs/assets/banner.svg" alt="HoloDisc Studio — Self-hosted DVD-R optical diffraction and 3D hologram studio" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/Tymec/holodisc-studio/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Tymec/holodisc-studio/ci.yml?branch=main&style=flat-square&label=CI&color=38bdf8&labelColor=111622" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-818cf8?style=flat-square&labelColor=111622" alt="License: MIT" /></a>
  <a href="https://ko-fi.com/tymec"><img src="https://img.shields.io/badge/Ko--fi-tymec-ff5e5b?style=flat-square&logo=ko-fi&logoColor=white&labelColor=111622" alt="Ko-fi" /></a>
  <a href="https://buymeacoffee.com/tymec"><img src="https://img.shields.io/badge/Buy%20Me%20a%20Coffee-tymec-ffdd00?style=flat-square&logo=buymeacoffee&logoColor=111622&labelColor=111622" alt="Buy Me a Coffee" /></a>
</p>

**HoloDisc Studio** is a self-hosted web interface for calibrating physical DVD-R spiral geometry and burning glasses-free 3D holograms, multi-angle tilt images, 2D sector artwork, and spinning zoetrope animations onto standard Verbatim AZO DVD-Rs.

It wraps [`disc-probe`](https://github.com/Ashley-QwQ/disc-probe), [`HoloStudio3D`](https://github.com/drewmedina55-ux/HoloStudio3D), [`DiscImageStudio`](https://github.com/drewmedina55-ux/HoloStudio3D), `growisofs`, and `xorriso` into a single Docker container with a browser-based workspace, WebGL AZO diffraction preview, persistent model library, and spindle batch tracking.

---

## Workspace Overview

| Tab | What it does |
| :--- | :--- |
| **Drive & Calibrate** | Queries `/dev/sr0` for drive model, media ID (`MCC 03RG20`), free sectors, and write speeds. Runs a 5-step Spindle Calibration Wizard via `disc-probe` (random ISO → 2x burn → CAV timing → 22-level spiral geometry → JSON preset export) and manages presets. |
| **3D Hologram** | Encodes 3D meshes (`.obj`, `.stl`, `.glb`, `.gltf`, `.fbx`, `.ply`, and Sketchfab `.zip` archives with diffuse textures), Picture + Depth maps, Multi-Angle Frames, Side-by-Side (SBS) stereo, Left + Right pairs, or alignment Test Patches. Includes a WebGL1 AZO diffraction shader, drag-to-move / scroll-to-resize 120 mm disc layout, interactive 3D view angles, and a stereo Angle Fan visualizer. |
| **Tilt & 2D Art** | Generates 1–4 angle Tilt-Image discs (each image appears at a distinct tilt angle under a single point light), 2D Disc Art solved directly onto radial sectors via `DiscImageStudio`, and a 12-ring Rainbow Diffraction Test Disc (`0x00`–`0xFF`) for checking dye response. |
| **Zoetrope** | Extracts 6–36 frames from MP4, WebM, or GIF videos or ordered image sequences (plus built-in presets such as a stop-motion runner and Bad Apple!!) with a live radial spin preview. |
| **Model Library** | Stores reusable 3D assets under `/data/library` with auto-rendered thumbnails, tag/text filtering, interactive 3D inspector, Sketchfab source links, and saved per-model generation profiles. |
| **ISOs & Burn** | Lists generated `.iso` files alongside their preview sheets, viewing keys, and source library links. Burns directly to `/dev/sr0` via `growisofs` (DAO) or runs a laser-off dry-run via `xorriso -dummy` with live SSE log streaming. |
| **Batches** | Tracks physical DVD-R cake boxes by Box ID, calibration state, remaining/good/void counts, per-disc outcome notes, and links back to the source model. |
| **Settings & Guide** | Persists default drive/preset/generator settings, Dark/Light themes, 4 accent schemes (`Cyber`, `AZO`, `Emerald`, `Amber`), `.zip` workspace backups, and a searchable optical reference guide. |

---

## Interface & Pipeline

<p align="center">
  <img src="docs/assets/mockup-hologram.svg" alt="3D Hologram generator and live AZO diffraction preview" width="100%" />
</p>

<p align="center">
  <img src="docs/assets/mockup-calibration.svg" alt="Spindle Calibration Wizard and 12-Ring Rainbow Diffraction Test Disc" width="100%" />
</p>

<p align="center">
  <img src="docs/assets/mockup-workflow.svg" alt="End-to-end optical pipeline from asset ingestion to burning" width="100%" />
</p>

1. **Asset ingestion & rendering** — `app/mesh_render.py` unpacks Sketchfab `.zip` archives, converts meshes via `assimp` and `trimesh`, preserves diffuse textures, and renders multi-angle frames for the encoder and decimated preview meshes for the browser.
2. **Spiral grating synthesis** — Self-contained Linux `.NET 10` builds of `holostudio3d` and `disc-image-studio` map views onto exact DVD-R LBA sectors using the active spindle's calibrated spiral pitch curve.
3. **Optical burning** — `app/server.py` streams `growisofs` / `xorriso` output over Server-Sent Events (SSE), parses burn progress, and records completed burns in the active spindle batch log.

---

## Quick Start (Docker)

### Requirements

- A Linux host with an optical DVD-R burner at `/dev/sr0` (and its matching generic SCSI device `/dev/sg*` for `disc-probe` calibration).
- Docker and Docker Compose.

### Run with prebuilt image

Create a `docker-compose.yaml` (or use the one in this repository):

```yaml
services:
  holodisc:
    image: ghcr.io/tymec/holodisc-studio:latest
    container_name: holodisc
    restart: unless-stopped
    ports:
      - "8765:8765"
    volumes:
      - ./data:/data
    devices:
      - /dev/sr0:/dev/sr0
      - /dev/sg1:/dev/sg1 # adjust to match your burner's generic SCSI device (see: lsscsi -g)
    cap_add:
      - SYS_NICE
    environment:
      TZ: UTC
      DISC_DEVICE: /dev/sr0
```

Start the container:

```bash
docker compose up -d
```

Open **`http://localhost:8765`**. All calibrated presets, generated ISOs, batch logs, settings, and library models are stored in `./data` (`/data` inside the container).

### Build from source

```bash
git clone https://github.com/Tymec/holodisc-studio.git
cd holodisc-studio
docker compose up -d --build
```

> **Note:** Check your host's generic SCSI node with `lsscsi -g` or `ls -l /dev/sg*` before starting; `/dev/sg1` varies per machine.

---

## Hardware & Viewing Notes

- **Media:** **Verbatim AZO DVD-R** (Media ID `MCC 03RG20`). Deep purple AZO organic dye produces noticeably higher diffraction contrast than standard phthalocyanine or cyanine media.
- **Drives:** Pioneer (`BDR-XD08`, `BDR-S13`, `DVR-*`) and ASUS CAV-capable DVD/BD burners work reliably with `disc-probe` spiral timing calibration.
- **Burn speed:** Burn both calibration discs and final holograms at **2x** for clean pit edges and minimal radial jitter.
- **Viewing a burned disc:**
  1. Stand in a dim or dark room with **one bare point light source** (a phone flashlight LED ~1–2 m away or ~20° off-axis works well).
  2. Hold the purple data side of the disc ~35–45 cm from your eyes and tilt until the diffraction flash aligns.
  3. Shift your head or gently rock the disc left and right for glasses-free 3D parallax.

---

## Sketchfab Userscript

HoloDisc Studio includes a Tampermonkey userscript ([`app/static/holodisc-sketchfab.user.js`](app/static/holodisc-sketchfab.user.js), also installable directly from the **Model Library** or **Settings** tab). It adds an **Import to HoloDisc** workflow on Sketchfab pages that preserves the model title, author, source URL, and tags when sending downloaded `.zip` archives into your local instance.

---

## Repository Layout

```text
holodisc-studio/
├── Dockerfile                    # Multi-stage .NET 10 CLI + Python 3.12 + disc-probe + ffmpeg
├── docker-compose.yaml           # Standalone Docker Compose setup (port 8765, /dev/sr0)
├── STYLE_GUIDE.md                # UI tokens, theme variables, and safety dialog conventions
├── cli-patch/                    # Headless Linux CLI shims for HoloStudio3D
├── docs/assets/                  # Technical banner, UI mockups, and pipeline SVG diagrams
└── app/
    ├── server.py                 # FastAPI backend, SSE job runner, presets, batches, library API
    ├── mesh_render.py            # Sketchfab .zip extraction, Assimp/Trimesh textured rendering
    ├── sample_gen.py             # Built-in hologram, depth, stereo, tilt, 2D art & zoetrope samples
    ├── samples/                  # Pre-generated built-in sample assets
    └── static/
        ├── index.html            # 9-tab studio UI and inline SVG icon sprite
        ├── style.css             # Dark/light design system and 4 accent schemes
        ├── app.js                # WebGL1 AZO diffraction shader, interactive canvases, SSE console
        └── holodisc-sketchfab.user.js
```

---

## Credits

HoloDisc Studio builds directly on two upstream optical-disc projects:

- **[HoloStudio3D & DiscImageStudio](https://github.com/drewmedina55-ux/HoloStudio3D)** — 3D diffraction grating encoder and 2D radial sector solver
- **[disc-probe](https://github.com/Ashley-QwQ/disc-probe)** — optical drive CAV timing and spiral track geometry calibration

---

## Support & Contributing

If you find HoloDisc Studio useful and want to support ongoing development:

- [Ko-fi](https://ko-fi.com/tymec)
- [Buy Me a Coffee](https://buymeacoffee.com/tymec)

Bug reports, hardware compatibility notes, and pull requests are welcome — see [CONTRIBUTING.md](.github/CONTRIBUTING.md). Licensed under the [MIT License](LICENSE).
