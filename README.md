<p align="center">
  <img src="docs/assets/banner.svg" alt="HoloDisc Studio" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/Tymec/holodisc-studio/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Tymec/holodisc-studio/ci.yml?branch=main&style=flat-square&label=CI&color=38bdf8&labelColor=111622" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-818cf8?style=flat-square&labelColor=111622" alt="License: MIT" /></a>
</p>

A self-hosted studio for burning holograms onto DVD-Rs and Blu-ray BD-Rs.

Burn a 3D model, stereo pair, tilt images or a short animation onto a regular AZO DVD-R (or a BD-R 25GB HTL). Hold it under a single point light and the image shows up in the diffraction. HoloDisc wraps [HoloStudio3D](https://github.com/drewmedina55-ux/HoloStudio3D) and [disc-probe](https://github.com/Ashley-QwQ/disc-probe) in one Docker container with a web UI.

<p align="center">
  <img src="docs/assets/mockup-hologram.svg" alt="3D Hologram tab" width="100%" />
</p>

## What it does

- **Calibrate** your drive and spindle once with disc-probe, so gratings land on the right sectors.
- **Generate** ISOs from 3D models (`.obj`, `.stl`, `.glb`/`.gltf`, `.fbx`, `.ply`, Sketchfab `.zip`), Gaussian splats (`.ply`, `.splat`), photo + depth maps (with built-in AI depth), stereo pairs, 1-4 tilt images, 2D disc art or zoetrope animations.
- **Prepare** models in the Asset Library: crop box, floor straightener, shaders (with your own Shader Library) and compound sets that bundle a model with its photos and depth.
- **Preview** the result as it will look on the disc, including a physical LED view (CIE 1931) of the diffraction.
- **Mix** a playable data disc with a hologram on it (Mixtape).
- **Burn** straight from the browser, and keep track of which disc from which spindle came out well.
- **Save** your work as projects, and move them between machines as `.holodisc` files.
- **Bring your own AI key** (OpenAI, Gemini, Replicate, Meshy or a custom endpoint) to generate images and 3D models inside the Studio.

## Quick start

You need a Linux host with a DVD or BD burner and Docker.

```yaml
# docker-compose.yaml
services:
  holodisc:
    image: ghcr.io/tymec/holodisc-studio:latest
    restart: unless-stopped
    mem_limit: 1536m # ISO builds are heavy; raise it for big models
    ports:
      - "8765:8765"
    volumes:
      - ./data:/data
    devices:
      - /dev/sr0:/dev/sr0
      - /dev/sg1:/dev/sg1 # your burner's SCSI node, see `lsscsi -g`
    cap_add:
      - SYS_NICE
    environment:
      DISC_DEVICE: /dev/sr0
```

```bash
docker compose up -d
```

Open `http://localhost:8765`. Everything you create is stored in `./data`. The Studio has no login, so keep it on your LAN or behind your own VPN or proxy (see [SECURITY.md](SECURITY.md)).

To build it yourself: `git clone` this repo and run `docker compose up -d --build`. The Dockerfile builds HoloStudio3D and disc-probe from pinned commits and applies the small patches in `cli-patch/`.

## Hardware

- **Media:** Verbatim AZO DVD-R (`MCC 03RG20`). Other dyes show far less contrast. For Blu-ray, use a BD-R 25GB HTL disc (not LTH, BD-RE or dual layer); the Studio checks the inserted disc before it burns.
- **Drives:** see [docs/DRIVES.md](docs/DRIVES.md). Only one drive is verified so far. If you test yours, please [file a drive report](https://github.com/Tymec/holodisc-studio/issues/new?template=drive_report.yml).
- **Speed:** burn DVD-R at 2x.
- **Viewing:** use a dark room and one bare LED about 1-2 m away. Hold the disc 35-45 cm from your eyes and tilt it until the image appears.

## Use it from an AI agent

The Studio speaks MCP at `/mcp`, so Claude Code, Codex, Cursor, VS Code, Antigravity and similar agents can import assets, generate holograms and check previews for you. In Settings > Assistants, "+ New key" gives you a ready-to-paste command or config for your agent. A key can be read-only, and every call shows up in Activity.

An agent can only ask to burn. You confirm in a form in your agent, or press Approve in the Studio, and only then does the disc burn. Details are in [docs/specs/assistants.md](docs/specs/assistants.md).

## Render worker

ISO builds are slow on a small server. Run the worker image on a faster PC and the Studio sends builds there, falling back to local if it is offline:

```bash
docker run -d --name holodisc-worker -p 8766:8766 -e HOLODISC_WORKER_TOKEN=<token> ghcr.io/tymec/holodisc-studio-worker:latest
```

Settings > Render worker shows a ready command with your token. More in [worker/README.md](worker/README.md).

## Sketchfab import

An optional userscript adds an *Import to HoloDisc* button to downloadable Sketchfab models. You can install it from the Asset Library or Settings tab.

## Credits

- [HoloStudio3D & DiscImageStudio](https://github.com/drewmedina55-ux/HoloStudio3D): grating encoder and 2D sector solver
- [disc-probe](https://github.com/Ashley-QwQ/disc-probe): drive timing and spiral geometry calibration

## License

[MIT](LICENSE). Security reports go to [SECURITY.md](SECURITY.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).
