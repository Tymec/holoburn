# Changes to HoloStudio3D

The files in this directory are changes to
[HoloStudio3D / DiscImageStudio](https://github.com/drewmedina55-ux/HoloStudio3D),
which is free software under the GNU General Public License, version 3 or (at your
option) any later version (GPL-3.0-or-later). The Dockerfiles apply them to the
upstream commit named in `ARG HOLOSTUDIO3D_REF` (tag v1.10) before building the
`holostudio3d` and `disc-image-studio` programs.

**These files are therefore licensed GPL-3.0-or-later, not MIT.** The rest of
HoloBurn is MIT (see `LICENSE`). The GPL text is in `/usr/share/doc/holoburn/GPL-3.0.txt`
in the Docker images and in `LICENSE` of the upstream source.

This is the notice GPL-3.0 section 5(a) asks for: the programs built from these files
are modified versions of HoloStudio3D, changed by the HoloBurn project (Tymec), on the
dates below.

| File | What it does | Modified |
| --- | --- | --- |
| `Disc3DLab.LinuxCli.csproj` | New project file: builds the `holostudio3d` command line program without the Windows window | 2026-12-11 |
| `LabWindowStub.cs` | New file: stands in for the Windows-only `LabWindow.cs` | 2026-12-11 |
| `seam-feather.patch` | Patch to `LabBackend.cs`, `Program.cs`, `StereoPair.cs`: the `--seam-feather` option, a dithered blend across the seams of copies, and `--mirror-copies` | 2026-12-16 |
| `TrackAlignmentLayout.cs` | New file: the track alignment test disc layout | 2026-12-13 |
| `track-alignment.patch` | Patch to `Diffraction.cs`, `DiscWriter.cs`, `Program.cs`: hooks for the track alignment test disc | 2026-12-13 |
| `DirectionTestLayout.cs` | New file: the direction test disc layout | 2026-12-14 |
| `direction-test.patch` | Patch to `Program.cs`: the `direction-test` command | 2026-12-14 |
| `full-disc.patch` | Patch to `LabBackend.cs`, `Program.cs`, `StereoPair.cs`: the `--full-disc` option, a hologram picture centred on the disc centre that covers the whole ring | 2026-12-16 |
| `cd-reserve-tail.patch` | Patch to `CdDataImageGenerator.cs`, `CdDiscModule.cs`: the `--reserve-tail-sectors` option of `cd-generate`, which leaves the last sectors of a CD image empty for the disc ID | 2026-12-18 |
| `FullParallaxLayout.cs` | New file: the disc layout of a full parallax picture, read from a phase atlas file (experimental) | 2026-12-23 |
| `full-parallax.patch` | Patch to `Program.cs`: the `full-parallax` command | 2026-12-23 |

Full history: `git log -- cli-patch` in the HoloBurn repository. The corresponding
source of every released image, with these files and the upstream commit, is attached to
the matching [GitHub release](https://github.com/Tymec/holoburn/releases) as
`holoburn-<version>-gpl-source.tar.gz`.
