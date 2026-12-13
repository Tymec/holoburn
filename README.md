<p align="center">
  <img src="docs/assets/banner.svg" alt="HoloBurn: burn 3D holograms, tilt images and animations onto ordinary recordable discs" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/Tymec/holodisc-studio/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Tymec/holodisc-studio/ci.yml?branch=main&style=flat-square&label=CI&labelColor=111622" alt="CI status" /></a>
  <a href="https://github.com/Tymec/holodisc-studio/releases/latest"><img src="https://img.shields.io/github/v/release/Tymec/holodisc-studio?style=flat-square&color=38bdf8&labelColor=111622" alt="Latest release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-818cf8?style=flat-square&labelColor=111622" alt="MIT license" /></a>
</p>

HoloBurn turns a blank DVD-R into a hologram. Give it a 3D model, a photo or a short animation, burn the disc, and hold it under a single small light: the picture appears in the reflection, in 3D, without glasses.

It runs in Docker on a Linux machine with a disc burner, and you use it from a browser. It was previously called HoloDisc Studio.

![The 3D Hologram tab, with a torus knot loaded and the LED preview showing how the disc will look](docs/assets/studio-hologram.webp)

## What you can make

- **3D holograms** from models, Gaussian splats, stereo pairs, or a photo (it can estimate the depth for you)
- **Tilt discs** that switch between up to four images as you tilt them
- **2D art** drawn straight onto the disc surface
- **Zoetropes** that animate when the disc spins
- **Mixtapes**: a hologram on a disc that still holds normal files

## Quick start

You need a Linux machine with Docker, a DVD or Blu-ray burner, and a blank disc. Verbatim AZO DVD-R works best.

```yaml
# docker-compose.yaml
services:
  holodisc:
    image: ghcr.io/tymec/holodisc-studio:latest
    container_name: holodisc
    restart: unless-stopped
    mem_limit: 1536m
    ports:
      - "8765:8765"
    volumes:
      - ./data:/data
    devices:
      - /dev/sr0:/dev/sr0
      - /dev/sg1:/dev/sg1 # find yours with `lsscsi -g`
    cap_add:
      - SYS_NICE
    environment:
      DISC_DEVICE: /dev/sr0
```

```bash
docker compose up -d
```

Open `http://localhost:8765`. There is no login, so keep it on your own network ([security notes](SECURITY.md)).

## Documentation

The [wiki](https://github.com/Tymec/holodisc-studio/wiki) has the full guide:

- [Getting started](https://github.com/Tymec/holodisc-studio/wiki/Getting-Started)
- [Supported drives](https://github.com/Tymec/holodisc-studio/wiki/Supported-Drives) and [discs](https://github.com/Tymec/holodisc-studio/wiki/Discs)
- [Calibration](https://github.com/Tymec/holodisc-studio/wiki/Calibration)
- [Making a disc](https://github.com/Tymec/holodisc-studio/wiki/Making-a-Disc)
- [Burning and viewing](https://github.com/Tymec/holodisc-studio/wiki/Burning-and-Viewing)
- [Troubleshooting](https://github.com/Tymec/holodisc-studio/wiki/Troubleshooting)
- [AI assistants over MCP](https://github.com/Tymec/holodisc-studio/wiki/AI-Assistants) and the [render worker](https://github.com/Tymec/holodisc-studio/wiki/Render-Worker)

## Help wanted: test your drive

Only one drive is confirmed so far. If you try another, please [send a drive report](https://github.com/Tymec/holodisc-studio/issues/new?template=drive_report.yml), whether it worked or not.

Code and docs contributions are welcome too. Start with [CONTRIBUTING.md](.github/CONTRIBUTING.md).

## Credits

HoloBurn is built on two projects that do the hard part:

- [HoloStudio3D and DiscImageStudio](https://github.com/drewmedina55-ux/HoloStudio3D) turn pictures into disc data.
- [disc-probe](https://github.com/Ashley-QwQ/disc-probe) measures the disc and drive.

## License

[MIT](LICENSE)
