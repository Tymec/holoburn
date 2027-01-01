<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-title-light.webp" />
    <img src="docs/assets/readme-title-dark.webp" width="285" alt="HoloBurn" />
  </picture>
</p>

<p align="center"><b>Turn a blank disc into a hologram, with an ordinary burner.</b></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light) and (prefers-reduced-motion: reduce)" srcset="docs/assets/readme-hero-light-still.webp" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-hero-light.webp" />
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/readme-hero-dark-still.webp" />
    <img src="docs/assets/readme-hero-dark.webp" width="520" alt="A simulated disc under one small moving light. A colourful 3D knot stands at the top of the disc and turns as the disc tilts, and rainbows sweep across the surface." />
  </picture>
  <br />
  <sub>A simulation, not a photo of a burned disc. Real discs vary with the dye, the burner and the light.</sub>
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> ·
  <a href="https://github.com/Tymec/holoburn/wiki">Guide</a> ·
  <a href="https://github.com/Tymec/holoburn/wiki/Supported-Drives">Supported drives</a> ·
  <a href="https://holoburn.com">holoburn.com</a>
</p>

<p align="center">
  <a href="https://github.com/Tymec/holoburn/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Tymec/holoburn/ci.yml?branch=main&label=CI&labelColor=30363d" alt="CI status" /></a>
  <a href="https://github.com/Tymec/holoburn/releases/latest"><img src="https://img.shields.io/github/v/release/Tymec/holoburn?color=6e7bf2&labelColor=30363d" alt="Latest release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6e7bf2?labelColor=30363d" alt="MIT license" /></a>
</p>

Give HoloBurn a 3D model, a photo or a short animation and burn the disc it makes. Hold the disc under one small light and the picture appears on its surface. 3D holograms change as you move your head, with no glasses.

You run it in Docker on your own machine and use it from a browser. HoloBurn burns discs itself on Linux. On Windows and macOS you burn the disc image with another program, or with the optional [burn helper](https://github.com/Tymec/holoburn/wiki/Burn-Helper), which is new and not tried on a real drive yet.

For sharp discs you calibrate once per spindle (each new stack or box of blanks). Setup costs one blank disc per spindle, not one per burn. On Windows and macOS you skip this and use a built-in preset.

## Install

**You need Docker first** (a program that runs HoloBurn in its own box on your computer), installed and running: [Docker Desktop](https://www.docker.com/products/docker-desktop/) on Windows and macOS, [Docker Engine with Compose](https://docs.docker.com/engine/install/) on Linux.

Linux and macOS:

```sh
curl -fsSL https://holoburn.com/install.sh | sh
```

Windows (PowerShell: press Start, type `PowerShell`, press Enter):

```powershell
irm https://holoburn.com/install.ps1 | iex
```

The script asks where to put HoloBurn, which port to use, whether other devices on your network may open it and, on Linux, whether to use your disc drive. Then it starts HoloBurn and prints the address. Run it again to update. You can read it first: [install.sh](install.sh), [install.ps1](install.ps1). From cmd, use `powershell -c "irm https://holoburn.com/install.ps1 | iex"`.

### Other ways to install

**Just look around** (nothing to set up, no burner needed):

```bash
docker run --rm -p 127.0.0.1:8765:8765 -v holoburn-try:/data ghcr.io/tymec/holoburn
```

Open <http://localhost:8765>, pick **Sample Torus Knot** in the **Asset Library** and press **Load in 3D Hologram**. Then press **LED** on the preview to see the disc under a light. You can build the disc image too, just not burn it. Press Ctrl+C to stop it before you install, or port 8765 stays taken.

**Docker Compose by hand.** The same commands work on every system (in Windows PowerShell type `curl.exe`, and run them one line at a time):

```bash
mkdir holoburn
cd holoburn
curl -o docker-compose.yaml https://raw.githubusercontent.com/Tymec/holoburn/main/docker-compose.nodrive.yaml
docker compose up -d
```

For a burner on Linux, also get the drive file before the last line:

```bash
curl -o docker-compose.override.yaml https://raw.githubusercontent.com/Tymec/holoburn/main/docker-compose.drive.yaml
```

It expects the burner at `/dev/sr0`. The container won't start if it isn't there, so change the name in that file if yours differs. Your work is saved in `./data`. An older setup with the single [docker-compose.yaml](docker-compose.yaml), which already includes the drive, keeps working as it is.

To build the image yourself, see the [install guide](https://github.com/Tymec/holoburn/wiki/Getting-Started#build-it-yourself).

## What you can make

<table>
  <tr>
    <td align="center">
      <picture>
        <source media="(prefers-color-scheme: light) and (prefers-reduced-motion: reduce)" srcset="docs/assets/readme-views-light-still.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-views-light.webp" />
        <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/readme-views-dark-still.webp" />
        <img src="docs/assets/readme-views-dark.webp" width="720" alt="One simulated disc seen from the left, the middle and the right. The knot on it shows a different side from each position." />
      </picture>
      <br /><b>3D holograms</b><br />Move your head and see the object from another side. Made from a 3D model, a Gaussian splat, a stereo pair or a single photo (HoloBurn can estimate the depth).
    </td>
  </tr>
</table>
<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <picture>
        <source media="(prefers-color-scheme: light) and (prefers-reduced-motion: reduce)" srcset="docs/assets/readme-tilt-light-still.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-tilt-light.webp" />
        <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/readme-tilt-dark-still.webp" />
        <img src="docs/assets/readme-tilt-dark.webp" width="240" alt="Simulated disc with a small picture at the top that switches between a triangle, a diamond, a star and rings as the disc tilts" />
      </picture>
      <br /><b>Tilt discs</b><br />Up to four pictures. Tilt the disc to switch between them.
    </td>
    <td width="50%" valign="top" align="center">
      <picture>
        <source media="(prefers-color-scheme: light) and (prefers-reduced-motion: reduce)" srcset="docs/assets/readme-zoetrope-light-still.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-zoetrope-light.webp" />
        <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/readme-zoetrope-dark-still.webp" />
        <img src="docs/assets/readme-zoetrope-dark.webp" width="240" alt="Simulated disc with a ring of 16 small running figures that run on the spot" />
      </picture>
      <br /><b>Zoetropes</b><br />Spin the disc and film it, and the frames play as an animation.
    </td>
  </tr>
</table>
<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <picture>
        <source media="(prefers-color-scheme: light) and (prefers-reduced-motion: reduce)" srcset="docs/assets/readme-art-light-still.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-art-light.webp" />
        <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/readme-art-dark-still.webp" />
        <img src="docs/assets/readme-art-dark.webp" width="240" alt="Simulated disc covered by a round line pattern, with rainbow colours moving across it" />
      </picture>
      <br /><b>2D art</b><br />A logo or drawing across the whole disc, visible from most angles.
    </td>
    <td width="50%" valign="top" align="center">
      <picture>
        <source media="(prefers-color-scheme: light) and (prefers-reduced-motion: reduce)" srcset="docs/assets/readme-mixtape-light-still.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-mixtape-light.webp" />
        <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/readme-mixtape-dark-still.webp" />
        <img src="docs/assets/readme-mixtape-dark.webp" width="240" alt="Simulated disc with a small knot hologram and a grey speckled band at the outer edge" />
      </picture>
      <br /><b>Mixtapes</b><br />A hologram on a disc that still holds files. The band at the rim is where they go.
    </td>
  </tr>
</table>

<sub>Simulations too. The pictures on them are samples that come with the app.</sub>

## How it works

A burner writes tiny marks along a spiral track. HoloBurn works out what data to write so that those marks form diffraction gratings, which bend light in chosen directions. Each viewing angle gets its own grating, so your two eyes see two different pictures, and that looks 3D.

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-app-light.webp" />
  <img src="docs/assets/readme-app-dark.webp" width="100%" alt="The 3D Hologram tab: a live preview of the disc under an LED in the middle, settings for a knot model on the right" />
</picture>

## What you need

- **Docker**, on x86-64 or ARM64. HoloBurn burns discs itself on Linux. On [Windows and macOS](#design-on-windows-or-macos) you burn with another program, or with the optional burn helper. Each DVD image takes 4.7 GB of disk space (a CD image about 0.7 GB).
- **A disc burner.** The Pioneer BDR-UD03 is fully confirmed, two LG drives are reported working, and the Samsung SE-208DB does not work. [See the list](https://github.com/Tymec/holoburn/wiki/Supported-Drives); others may well work.
- **Blank discs.** Start with [Verbatim AZO DVD-R](https://github.com/Tymec/holoburn/wiki/Discs). BD-R is supported too. CD-R and CD-RW are supported for 2D pictures (2D art, zoetropes and Mixtape). 3D holograms and tilt discs need a DVD or Blu-ray, because the 1.6 µm track of a CD is too coarse for them.
- **One small bare light**, such as a phone flashlight, and a dark room.

## Your first disc

Open <http://localhost:8765>. The [first disc](https://github.com/Tymec/holoburn/wiki/First-Disc) walks you through one disc from start to burn. After that:

1. [Calibrate](https://github.com/Tymec/holoburn/wiki/Calibration) for your discs. It uses up one blank per spindle, not one per burn. You can also start with a built-in preset.
2. [Make a disc](https://github.com/Tymec/holoburn/wiki/Making-a-Disc).
3. [Burn it and look at it](https://github.com/Tymec/holoburn/wiki/Burning-and-Viewing). Slow burns (2x) look sharpest.

Stuck? See [Troubleshooting](https://github.com/Tymec/holoburn/wiki/Troubleshooting).

> [!WARNING]
> **HoloBurn has no login until you set one.** Until then, anyone who can open the page can burn discs and delete your work. Set a site password, and a Burn PIN if you like, in **Settings > Security**. The install script keeps HoloBurn to the machine it runs on unless you say otherwise. The compose files open port 8765 to your whole network; to keep it to one machine, change the port line to `"127.0.0.1:8765:8765"`. Never put it on the public internet. For access from outside, use a VPN or a proxy that asks for a password. More in [SECURITY.md](SECURITY.md) and the [Security](https://github.com/Tymec/holoburn/wiki/Security) page.

### Design on Windows or macOS

The container can't reach a disc drive on Windows or macOS, so you burn the disc image with another program, or with the optional [burn helper](https://github.com/Tymec/holoburn/wiki/Burn-Helper), which is new and not tried on a real drive yet. Calibration needs Linux. On Windows, pick the built-in preset **Verbatim DVD-R AZO (43533) (measured)** for Verbatim AZO DVD-R (or **Standard 12 cm single-layer DVD** for other discs), skip **Calibrate**, open the **ISOs & Burn** tab, press **Download**, and [burn the image](https://github.com/Tymec/holoburn/wiki/Burning-and-Viewing#burn-on-another-computer) yourself. The ISO is about 4.7 GB for a DVD (about 0.7 GB for a CD). Docker Desktop on Windows needs WSL2 and virtualization: in Task Manager, **Performance > CPU** should say **Virtualization: Enabled** (if not, turn it on in the BIOS). It must be running before you start HoloBurn, also after a restart of your PC.

## Know which disc is which

Every DVD HoloBurn makes carries a tiny ID at the outer rim, about 0.16 mm wide and away from the picture. One part names the image, and a second part, written when you burn, names that one disc. Put an unlabelled disc in the drive and HoloBurn tells you what it is, when you burned it and how it turned out. It also warns you before you burn the same image twice, and links each disc back to the project and asset it came from. HoloBurn saves those projects for you. [More about the disc ID](https://github.com/Tymec/holoburn/wiki/Disc-ID). Older discs and BD-R have none.

## Optional extras

- [AI assistants](https://github.com/Tymec/holoburn/wiki/AI-Assistants): let Claude Code, Codex, Cursor and others design discs over MCP. You approve every real burn.
- [Command line](https://github.com/Tymec/holoburn/wiki/Command-Line): the `holoburn` command for scripts and terminals.
- [Render worker](https://github.com/Tymec/holoburn/wiki/Render-Worker): build disc images, model views and depth maps on a faster PC.
- [Burn helper](https://github.com/Tymec/holoburn/wiki/Burn-Helper): make the **Burn** button use the drive of a Windows PC or a Mac. New, and not tried on a real drive yet.

## Help wanted: test your drive and discs

If you try a drive, please [send a drive report](https://github.com/Tymec/holoburn/issues/new?template=drive_report.yml), **even if it failed**. It takes a few minutes and tells the next person what to buy. Photos of real discs are very welcome.

Tried another blank disc? [Send a disc report](https://github.com/Tymec/holoburn/issues/new?template=disc_report.yml). The [tested discs](https://holoburn.com/tested-discs/) list collects what works.

Code and docs help is welcome too. Start with [CONTRIBUTING.md](.github/CONTRIBUTING.md).

## Credits

Two projects do the hard part:

- [HoloStudio3D and DiscImageStudio](https://github.com/drewmedina55-ux/HoloStudio3D) turn pictures into disc data.
- [disc-probe](https://github.com/Ashley-QwQ/disc-probe) measures the disc and drive.

## License

HoloBurn's own code is [MIT](LICENSE). The Docker images also contain other people's software under its own licences: HoloStudio3D (with [our changes](cli-patch/NOTICE.md)) and disc-probe, both GPL-3.0-or-later, plus Debian packages and Python libraries, some of them GPL or LGPL. [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) lists them with versions and licences. The licence texts are in each image under `/usr/share/doc/holoburn/`.

The source code of everything in an image that a licence asks us to provide (HoloStudio3D, disc-probe, the Debian source packages and the GPL/LGPL libraries inside the Python wheels) is attached to the [GitHub release](https://github.com/Tymec/holoburn/releases) of the same version.

HoloBurn was called HoloDisc Studio up to version 1.2.1.
