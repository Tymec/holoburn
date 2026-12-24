# Third-party notices

HoloBurn's own code is MIT (`LICENSE`). The two Docker images,
`ghcr.io/tymec/holoburn` and `ghcr.io/tymec/holoburn-worker`, also contain software made by
others, under its own licences. Both are published for linux/amd64 and linux/arm64, and what is
said here holds for both unless it names one. This file says what, under which licence, which version, what we
changed and where the source is. Inside an image it is at
`/usr/share/doc/holoburn/THIRD-PARTY-NOTICES.md`, next to the licence texts.

## Where the source is

For every release, the GitHub release page of the same version
(<https://github.com/Tymec/holoburn/releases>) has the source of everything in that release's two
images, on both architectures, that a licence asks us to provide:

| File | Contents |
| --- | --- |
| `holoburn-<version>-gpl-source.tar.gz` | HoloStudio3D at the commit below, our changes (`cli-patch/`), both Dockerfiles, build instructions (`BUILD.md`), and disc-probe at the commit below |
| `holoburn-<version>-debian-source-<n>.tar` | The Debian source package (original source, Debian changes and build files) of every Debian package in the two images, at the installed version |
| `holoburn-<version>-wheel-source.tar` | Source of the GPL/LGPL libraries bundled inside Python wheels (see below) |
| `holoburn-<version>-manifest.json`, `holoburn-<version>-SHA256SUMS` | What is in the images of each architecture, where each source came from, and checksums |

They are made from the built images by `scripts/collect-sources.py`, so they match what the image
contains, not what the upstream project looks like today. The release is only published when they all
exist. If one of them is missing or broken, please open an issue at <https://github.com/Tymec/holoburn/issues>.

The worker image tagged `:edge` is built from the `main` branch between releases (linux/amd64 only) and
has no source archive of its own. Its label `org.opencontainers.image.revision` names the commit of this
repository it was built from, which holds our code, `cli-patch/`, the Dockerfile and the pins of the
upstream sources. If you need something else of its source, open an issue.

## What each licence asks, in short

This is a summary, not legal advice. Read the licence texts.

- **GPL-3.0 / GPL-2.0** (HoloStudio3D, disc-probe, many Debian programs): you may use, copy, change and
  pass on the program. When you pass on binaries, you must give the licence text and the complete corresponding
  source (or a written offer for it), and changes must be marked and carry the same licence. We meet this with
  the licence texts under `/usr/share/doc/`, the source archives above and the notice in `cli-patch/NOTICE.md`.
- **LGPL-2.1 / LGPL-3.0** (FFmpeg, FriBiDi, GCC runtime libraries, several Debian libraries): the same for the
  library itself, and you must be allowed to replace the library by a changed one. The libraries are shared
  files in the image (or Debian packages), so they can be replaced.
- **MIT, BSD, Apache-2.0, Zlib and similar** (most Python packages, the .NET runtime): keep the copyright
  notice and licence text, which stay in the package files (`/usr/local/lib/python3.12/site-packages/*.dist-info/`,
  `/usr/share/doc/holoburn/holostudio3d/THIRD-PARTY-NOTICES.txt`). No source needs to be provided.

## Components

### HoloBurn (this repository)

MIT. `LICENSE`. Source: <https://github.com/Tymec/holoburn>, tag `v<version>`.

### HoloStudio3D and DiscImageStudio (both images)

- Licence: GPL-3.0-or-later. Texts: `/usr/share/doc/holoburn/GPL-3.0.txt`, and its own `LICENSE`,
  `LICENSE-NOTICE.md` and `THIRD-PARTY-NOTICES.txt` in `/usr/share/doc/holoburn/holostudio3d/`.
- Commit: `ed0cd3fab554fa95e0c6f54e80a89b2b09291ef7` (tag v1.10), from <https://github.com/drewmedina55-ux/HoloStudio3D>.
- We build two command line programs from it, `holostudio3d` and `disc-image-studio` (self-contained
  .NET 10, single file), in `/usr/local/bin`.
- **Our changes**: the files in `cli-patch/`, which are GPL-3.0-or-later and marked as modified (see
  `cli-patch/NOTICE.md`): a project file and a stub that build the command line program without the Windows
  window, the `--seam-feather` option, and the track alignment test disc.
- What the programs contain besides upstream's own code, as upstream's notice lists: code ported from CDImage
  (GPL-3.0-or-later), StbImageSharp 2.30.16 and StbImageWriteSharp 1.16.7 (Unlicense OR MIT / public
  domain) and the .NET 10 runtime (MIT, with Microsoft's third-party notices, reproduced in upstream's
  `THIRD-PARTY-NOTICES.txt`). Upstream's Windows window, its icons and the HarmonyOS Sans font are not built
  into these programs.
- `/opt/samples` in the main image is upstream's `samples/` folder, taken from the same commit
  (the files by Sliicy in it have no separate licence in the upstream repository).

### disc-probe (main image only)

- Licence: GPL-3.0-or-later. Text: `/usr/share/doc/holoburn/disc-probe/LICENSE`.
- Commit: `475ff9b7f4fe80e1bcad518705925a10cfa17517`, from <https://github.com/Ashley-QwQ/disc-probe>.
- Not changed. Installed in `/opt/disc-probe` and run by HoloBurn as a separate program. The commit is
  also in `/usr/share/doc/holoburn/disc-probe/COMMIT` and the image label `io.holoburn.disc-probe.ref`.
  The git history is not in the image (it is not used there); the archive above has the files at that commit.

### tsMuxeR 2.7.0 (main image only)

- Licence: Apache-2.0. Text: `/usr/share/doc/holoburn/tsmuxer/LICENSE`.
- Commit: `f06ac394c55ccee1cb76ae54f4636532a2d10253`, from <https://github.com/justdan96/tsMuxer>.
- Not changed. Compiled in the image build to `/usr/local/bin/tsMuxeR` and run by HoloBurn as a separate program,
  to write the folders of a Blu-ray movie disc. It uses Debian's FreeType and zlib libraries.

### blosmo/holodisc (reference for the Blu-ray module)

`app/bluray.py` (the Blu-ray ISO builders and disc classification) was written with the optical physics and the
ISO-9660 layout constants of the reference implementation in [blosmo/holodisc](https://github.com/blosmo/holodisc)
(`core/optical/`) as its reference. That project says it is under the Apache-2.0 licence; its LICENSE file differs
from the standard text, so check it before reusing anything from it. HoloBurn does not ship its code in the images.

### Debian packages (both images)

Base image `python:3.12-slim` (Debian 13 "trixie"), plus these packages from our `apt-get install` lines:
`git`, `xorriso`, `dvd+rw-tools`, `dvdauthor`, `cdrdao`, `eject`, `ffmpeg`, `assimp-utils`, `libicu76`, `libgomp1` (main image) and
`libicu76`, `libgomp1`, `assimp-utils` (worker image), and everything they pull in. Each package's licence
is in `/usr/share/doc/<package>/copyright`. Among them, GPL-2.0-only or GPL-2.0-or-later: `git`, `dvd+rw-tools`,
`dvdauthor`, `cdrdao`, `eject`, `xorriso` (GPL-2+ and GPL-3); GPL-3.0-or-later: `bash`, `coreutils` and many more; LGPL-2.1+: FFmpeg's
libraries and many others. The source of all of them, at the installed versions, is in the Debian source archive.
Their original home is <https://deb.debian.org/debian> and <https://snapshot.debian.org>.
`cdrdao` (GPL-2.0-or-later, <https://github.com/cdrdao/cdrdao>) writes audio CDs with a picture: HoloBurn starts it as a
separate program and contains none of its code.

### Python packages (both images; the worker image has fewer)

Installed from PyPI as `app/requirements.txt` asks. Their licences are in each package's `.dist-info` folder.
Almost all are MIT, BSD or Apache-2.0. These wheels bundle libraries under copyleft licences, so we keep their source:

| Wheel | Bundled library | Licence | Source (in the wheel source archive) |
| --- | --- | --- | --- |
| opencv-python-headless | FFmpeg (`libavcodec`, `libavformat`, `libavutil`, `libswscale`, `libswresample`), built without GPL parts | LGPL-2.1-or-later | `ffmpeg-<version>.tar.gz` from ffmpeg.org, the version named in the wheel's build recipe, which is also in the archive |
| opencv-python-headless, scipy, fast-simplification | GCC runtime libraries `libgfortran`, `libgomp`, and `libquadmath` (amd64 only) | GPL-3.0-or-later with the GCC Runtime Library Exception, LGPL-2.1-or-later for `libquadmath` | the AlmaLinux `gcc` source package named in each wheel's SBOM; for the second copies that come with scipy's OpenBLAS, the CentOS 7 `gcc-libraries` 8.3.1 and `gcc` 4.8.5 source packages |
| pillow | libimagequant (built into the wheel) | GPL-3.0-or-later | `libimagequant-<version>.tar.gz` |
| pillow | FriBiDi (listed in the wheel's SBOM) | LGPL-2.1-or-later | `fribidi-<version>.tar.xz` |

The script stops if a wheel bundles a library it has no decision for, so this list cannot go stale unnoticed.
Everything else in the wheels' `*.libs` folders (libpng, libjpeg-turbo, libtiff, libwebp, FreeType, HarfBuzz,
Little CMS, OpenJPEG, libaom, libdav1d, libvpx, libavif, OpenBLAS, zlib, zstd, xz and others) is under BSD, MIT, FTL,
IJG, Zlib or similar licences, with notices inside the wheels.

CPython itself (the `python:3.12-slim` base) is under the PSF licence.

### Fonts and web assets

The app (`app/static`) loads no third-party fonts or scripts. The project web site and wiki (`docs/`) are not part of the images.

## Commits pinned in the Dockerfiles

`tests/test_dockerfiles.py` checks that these match `Dockerfile` and `Dockerfile.worker`.

- HoloStudio3D: `ed0cd3fab554fa95e0c6f54e80a89b2b09291ef7`
- disc-probe: `475ff9b7f4fe80e1bcad518705925a10cfa17517`
- tsMuxeR: `f06ac394c55ccee1cb76ae54f4636532a2d10253`
