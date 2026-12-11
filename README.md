<p align="center">
  <img src="docs/assets/banner.svg" alt="HoloDisc Studio" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/Tymec/holodisc-studio/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Tymec/holodisc-studio/ci.yml?branch=main&style=flat-square&label=CI&color=38bdf8&labelColor=111622" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-818cf8?style=flat-square&labelColor=111622" alt="License: MIT" /></a>
</p>

A self-hosted studio for burning holograms onto DVD-Rs.

Burn a 3D model, stereo pair, tilt images or a short animation onto a regular AZO DVD-R. Hold it under a single point light and the image shows up in the diffraction. HoloDisc wraps [HoloStudio3D](https://github.com/drewmedina55-ux/HoloStudio3D) and [disc-probe](https://github.com/Ashley-QwQ/disc-probe) in one Docker container with a web UI.

<p align="center">
  <img src="docs/assets/mockup-hologram.svg" alt="3D Hologram tab" width="100%" />
</p>

## What it does

- **Calibrate** your drive and spindle once with disc-probe, so gratings land on the right sectors.
- **Generate** ISOs from 3D models (`.obj`, `.stl`, `.glb`, `.fbx`, Sketchfab `.zip`), depth maps, stereo pairs, 1–4 tilt images, 2D disc art or zoetrope animations.
- **Burn** straight from the browser, and keep track of which disc from which spindle came out well.

## Quick start

You need a Linux host with a DVD burner and Docker.

```yaml
# docker-compose.yaml
services:
  holodisc:
    image: ghcr.io/tymec/holodisc-studio:latest
    restart: unless-stopped
    ports:
      - "8765:8765"
    volumes:
      - ./data:/data
    devices:
      - /dev/sr0:/dev/sr0
      - /dev/sg1:/dev/sg1 # your burner's SCSI node, see `lsscsi -g`
```

```bash
docker compose up -d
```

Open `http://localhost:8765`. Everything you create is stored in `./data`.

To build it yourself: `git clone` this repo and run `docker compose up -d --build`.

## Hardware

- **Media:** Verbatim AZO DVD-R (`MCC 03RG20`). Other dyes show far less contrast.
- **Drives:** see [docs/DRIVES.md](docs/DRIVES.md). Only one drive is verified so far. If you test yours, please [file a drive report](https://github.com/Tymec/holodisc-studio/issues/new?template=drive_report.yml).
- **Speed:** burn at 2x.
- **Viewing:** use a dark room and one bare LED about 1–2 m away. Hold the disc 35–45 cm from your eyes and tilt it until the image appears.

## Sketchfab import

An optional userscript adds an *Import to HoloDisc* button to downloadable Sketchfab models. You can install it from the Model Library or Settings tab.

## Credits

- [HoloStudio3D & DiscImageStudio](https://github.com/drewmedina55-ux/HoloStudio3D): grating encoder and 2D sector solver
- [disc-probe](https://github.com/Ashley-QwQ/disc-probe): drive timing and spiral geometry calibration

## License

[MIT](LICENSE). Security reports go to [SECURITY.md](SECURITY.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).
