# Native Windows and macOS (no Docker): research and plan (M6.3, M8.22, M8.32)

Status: research only, 2026-12-17. Nothing is built. Facts are cited with file paths or URLs. Guesses are marked **(guess)**.

Owner's question: "https://github.com/blosmo/holodisc works on Windows and MacOS. What's stopping us from getting this to work natively?"

## Short answer

1. **The drive.** HoloBurn burns by running `growisofs` or `xorriso` on `/dev/sr0` inside a Linux container (`app/server.py` `DISC_DEVICE`, burn command around the `growisofs` / `xorriso` branches). Docker Desktop on Windows and macOS cannot hand a drive to a container. That is the whole reason Windows and macOS are "design only" today (`docs/wiki/Getting-Started.md`, BACKLOG M6.2).
2. **The server is not ported.** `app/server.py` imports `fcntl` (POSIX only), calls `python3` 6 times, reads `/proc`, `/sys/block`, `/dev/sgN`, and uses the Linux `SG_IO` ioctl for tray control and disc-ID reads (`app/disc_id.py` `read_tail_sg`). On Windows it does not even import.
3. **Calibration** uses disc-probe, which has a Windows drive backend but no macOS one at our pin.
4. blosmo/holodisc has none of these problems because it never used a container. It is a native app per OS that talks to the drive through the OS API (Win32 SPTI, IOKit, SG_IO). It also has no HoloStudio3D engine, no web server, no calibration wizard.

Most of the rest (Python wheels, the .NET engine, ffmpeg) is not a blocker.

## (a) Component status

| Component | Windows | macOS | Why |
|---|---|---|---|
| Web server (`app/server.py`, FastAPI/uvicorn) | Needs a port | Needs a port (smaller) | `import fcntl` fails on Windows. `python3` literals (use `sys.executable`). `/data`, `/opt/disc-probe`, `/opt/samples`, `/dev/sr0` defaults. `libc.so.6` `malloc_trim` (`app/mesh_render.py`, guarded by try/except **(guess: harmless)**), `/proc/self/status`. `os.killpg`/`start_new_session` in `worker/holoburn_worker.py`. Linux and macOS share POSIX, so macOS needs far less. |
| Python deps (`app/requirements.txt`: numpy, scipy, pillow, opencv-python-headless, trimesh, onnxruntime, zstandard, fast-simplification) | Works as is **(guess: wheels exist for win-x64 and macOS arm64/x64 for all of them; verify in CI)** | Same | No compiled code of our own in `app/`. |
| Engine `holostudio3d` and `disc-image-studio` (C#, HoloStudio3D pinned in `Dockerfile`) | Needs a build target, low risk | Needs a build target, low risk | Our `cli-patch/Disc3DLab.LinuxCli.csproj` and `src/DiscImageStudio.Cli` are plain `net10.0` (no `-windows`, no WPF/WinForms; the window is removed by `LabWindowStub.cs`). The Dockerfile already publishes self-contained single-file for linux-x64/arm64 and the ARM move produced byte-identical ISOs (BACKLOG M6.1). Upstream was Windows-first (`README.md`: Windows 10/11 x64). Adding `-r win-x64`, `osx-arm64`, `osx-x64` is likely a CI matrix change **(guess; untested)**. The `Disc3DLab` `LabEngine.cs` expects `python.exe` / `bin/python3` for its own discprobe bridge, which our CLI does not use. |
| disc-probe (GPL-3.0, pinned `475ff9b`, run as a separate process) | Works: `discprobe/spti.py` (needs Administrator) and `discprobe/imapi.py` (`IDiscRecorder2Ex`, no admin; `--transport imapi`, default `auto` falls back). It ships portable Windows zips with embedded Python 3.13 (README.en.md). | Needs replacing for our pin: `discprobe/device.py` raises `ImportError` on anything but win32/linux and `burner.py` says "Burning on macOS ... not yet implemented". A separate port exists, `NaiveTomcat/discprobe-macos` (GPL-3.0, signed notarized helper per README.en.md), not in our pin. | Only the CDB transport differs per OS (`device.py` docstring). |
| xorriso, `growisofs` (dvd+rw-tools), `eject` | Needs replacing | Works if installed | No maintained Windows build of growisofs; xorriso only via Cygwin **(guess)**. Homebrew has `dvd+rw-tools` 7.1 and `xorriso` 1.5.8.pl02 with arm64 bottles (formulae.brew.sh). They would be Homebrew prerequisites, not bundled (GPL source duties, see licensing). macOS tools: `drutil`, `hdiutil burn`, `diskutil eject`. |
| ffmpeg (video import) | Needs bundling | Needs bundling or `brew` | Static builds exist for both (LGPL/GPL build choice matters for `THIRD-PARTY-NOTICES.md`). Found via `shutil.which`, so a bundled `bin/` on PATH works. |
| assimp (`assimp export`, FBX to GLB in `app/mesh_render.py`) | Needs bundling | `brew install assimp` or bundle | Only for FBX input. Could ship without it and say "FBX needs ..." **(guess)**. |
| Depth estimation (`app/depth_ai.py`, ONNX Depth Anything V2 Small, downloaded on first use) | Works as is | Works as is | `onnxruntime` CPU. The model downloads at runtime from Hugging Face. |
| AI features (`app/ai_gen.py`, OpenAI/Gemini/Replicate/Meshy over HTTPS) | Works as is | Works as is | `urllib` only. |
| MCP and assistants (`/mcp`, `app/mcp_*.py`) | Works as is | Works as is | Over HTTP. |
| Render worker (`worker/holoburn_worker.py`) | Needs a port | Mostly works | `os.killpg(..., SIGKILL)`, `start_new_session`, SIGTERM handler. Today it runs from a Docker image. |
| Drive access: presence check, `drive_info`, disc ID read | Needs a new layer | Needs a new layer | `Path(DISC_DEVICE).exists()` in 6+ places, `/dev/sr0` as drive key, `read_tail_sg` (SG_IO), `blockdev --flushbufs`, `dvd+rw-mediainfo` (optional, skipped if missing). Windows can reuse disc-probe's `spti.py`/`imapi.py` ideas. |
| Burning (`burn` job: growisofs `-Z`, xorriso `-as cdrecord`, `-use-the-force-luke=spare:none` for BD-R) | Needs replacing (IMAPI2 or SPTI) | Needs replacing (`drutil`/`hdiutil`, or IOKit) or brew growisofs | See (b). |
| Tray control (`eject`, `eject -t`, SG_IO START STOP UNIT, `CDROM_DRIVE_STATUS` ioctl, `/proc/sys/dev/cdrom/info` in `app/tray_caps.py`) | Needs replacing | Needs replacing | Same CDB (`1B 00 00 00 03 00`) can go through SPTI/IOKit; or IMAPI2 `EjectMedia`; macOS `drutil tray eject|close`. Status: no `ioctl`, ask IMAPI2 or `drutil status`. |
| Calibration (`/api/calibrate/*`: `discprobe random|timing|geo|disexport`) | Works with the Windows backend **(guess: needs a real test through our server)** | Needs replacing (see disc-probe) | `random.iso` generation needs no drive. `timing` and `geo` need precise read timing; disc-probe's own notes say Windows timer granularity (15.6 ms) matters (`docs/KNOWLEDGE.md`). |

## (b) How native burning could work

**Windows.** Two routes, both already proven in code we ship or can study:
- **IMAPI2** (`IMAPI2.MsftDiscFormat2Data`, `MsftDiscRecorder2`) from PowerShell or COM. disc-probe ships `tools/burn_imapi.ps1` (one closed session, chosen speed, no Administrator, read-back check off). HoloStudio3D has C# `WindowsImapiBurner.cs`. This is the plain data-write route, enough for DVD-R/DVD+R (our images are plain data that the drive's own scrambler turns into the pattern). **Unknown:** whether IMAPI2 writes a blank BD-R without spare areas. HoloBurn requires zero spare areas (`docs/wiki/Blu-ray.md`, growisofs `spare:none`); IMAPI2 has no such switch that I found **(guess: BD-R on IMAPI2 may be unsafe; test first)**. disc-probe's `WindowsDVD` adapter refuses non-DVD.
- **SPTI** (`CreateFile \\.\E:` + `IOCTL_SCSI_PASS_THROUGH_DIRECT`). blosmo's `apps/desktop/src-tauri/src/transport/win32_spti.rs` and disc-probe `spti.py` do it. Needs Administrator and no Explorer burn wizard holding the drive (blosmo `docs/WINDOWS.md`). USB bridges need transfers capped to 64 KiB. This is the route for BD-R (SET STREAMING + `WRITE(12)` on unformatted BD-R, no FORMAT UNIT; blosmo refuses formatted discs, `burner.rs` `bdr_has_zero_spare_areas`).

**macOS.** `drutil burn -speed N file.iso` and `hdiutil burn` write DVD data discs and `drutil` does tray, status and `info` **(guess: neither writes BD-R without spare areas; Apple has never offered BD burning, verify)**. Raw route: IOKit `SCSITaskUserClient` with exclusive access, as blosmo's `apps/macos/Sources/CSCSIBurner/holodisc_scsi.c` does (the disc must be unmounted first, DiskArbitration **(guess)**). Easiest first step: `brew install dvd+rw-tools`, call `growisofs` unchanged **(guess: works for DVD on Apple Silicon; unverified on this project)**.

**Calibration needs** (`app/server.py` calibration routes): (1) burn `random.iso` (700 MB-4.5 GB) the normal way; (2) READ timing and geometry commands with FUA through raw SCSI (SPTI or IMAPI `SendCommand*` on Windows, IOKit on macOS); (3) high-priority scheduling and precise timers; (4) one drive lock shared with burns (`DRIVE_LOCK`). So a native build needs at least the same raw transport that blosmo has, whichever way burning goes. For macOS that means either adopting `discprobe-macos` (GPL helper, separate process) or writing an IOKit helper.

## blosmo/holodisc: what it is

Read-only study of `git clone --depth 1` (commit `81e788c`, 2026-12-17; 1 commit in the shallow clone). No code was run or copied.

- **Layout** (`README.md`, `docs/ARCHITECTURE.md`): `core/optical` (TypeScript encoder: spiral geometry, BD-R 1-7PP, DVD-R EFMPlus, ISO writer), `cli/` (Node), `apps/macos` (Swift 6, SwiftUI, Metal, IOKit, `holodisc-mcp`), `apps/desktop` (Tauri v2 + Rust, WebView2, Win32 SPTI and Linux SG_IO, MSI/NSIS/deb/rpm/AppImage), `apps/ios` planned.
- **Burning**: a Rust MMC-5 layer (`mmc.rs`, `burner.rs`) and one `MmcTransport` trait with `win32_spti.rs`, `linux_sgio.rs` and a `VirtualBurnerTransport` for tests. Same CDB sequence on all three: TEST UNIT READY, GET CONFIGURATION, READ DISC INFORMATION, READ TRACK INFORMATION, SET STREAMING, SEND OPC, WRITE(12)/(10), SYNCHRONIZE CACHE, CLOSE TRACK/SESSION. It encodes the physical bit pattern itself (data scrambler + channel modulation) and writes sectors directly. HoloBurn's `app/bluray.py` already ports this encoder idea and its docstring says it is "derived from ... the Apache-2.0 reference implementation in blosmo/holodisc".
- **Drive access rules**: a `DriveAccess` permit so a burn blocks other commands and cancel never waits on the drive (`drive_access.rs`); fail closed on formatted BD-R; retry write on busy; Windows needs Administrator; no Windows or Linux ARM builds (BACKLOG M6.3).
- **Calibration directory** (`core/optical/bdStock.ts`, README): the BD-R "stock" is the inner and outer data radius, kept per media batch. Six entries in code: `standard` 24/58, `cmcmagBA5`, `verbatimHTL`, `verbatIMeBX6A031`, `verbatimMKM`, `ritekHTL`. The website holodisc.app has a public calibration directory and a drives page (`docs/DRIVE_REPORTS.json` is the data). The key is the media ID (`CMCMAG BA5`, `VERBAT IMF`, `MKM 003`, `RITEK BR3`) plus, for ambiguous IDs, the **full hub code** (inner-ring code, e.g. `MK-BX6A031 S-0824`). "VERBAT IMe" alone has no preset (`batchHint`). This is the same idea as HoloBurn's per-batch presets (and the owner's rule: presets are per batch, not per disc). It is a lookup, not a measurement tool.
- **Disc recommendations** (README): single-layer 25 GB BD-R HTL for sharp 3D; DVD-R/DVD+R softer; CD-R and CD-RW only flat line art; avoid LTH, BD-RE, dual layer. Seen working: LG BP71N with CMCMAG BA5; reports of no image for Pioneer BDR-UD03 and a Buffalo with VERBAT IMe. A completed write does not prove a visible image. Diagnostics ideas: `diagnose` (compare ISO and read-back at 160 sampled clusters), a five-ring contrast test ISO, a drive test, a print queue with Auto next-disc.
- **Licence**: `LICENSE` is Apache-2.0 for "Copyright 2026 Cosmo Scharf", README, `Cargo.toml` and `THIRD_PARTY_NOTICES.md` all say Apache-2.0. GitHub shows NOASSERTION because the file is **not the verbatim Apache-2.0 text**: a line diff against apache.org shows 38 changed lines (e.g. clause 4(d) wording "addendum to the Derivative Works" instead of "NOTICE text", clause 9 and the appendix reworded). Intent is clear, the text is not the standard one **(not legal advice)**. `THIRD_PARTY_NOTICES.md` lists RayInk ported C code (MIT) in the macOS target, Depth Anything Core ML weights (Apache-2.0, downloaded), and xorriso as an optional external macOS burning backend (GPLv3+, not linked).
- **Reusable as ideas only** (no copying): the transport trait plus virtual burner, drive-permit locking, fail-closed spare-area check, USB 64 KiB cap, per-stock radii table keyed by media ID and hub code, sampled read-back diff, update/queue UX.

## (c) Packaging options

| Piece | Option | Notes |
|---|---|---|
| Python server | **Embedded Python in a zip** (what disc-probe does: Python 3.13 and deps in a portable zip, `README.en.md`, `tools/build_winpack.py`) | Simplest, fully inspectable, easy to patch. Start-script or tray launcher. **(guess: 300-500 MB with numpy/scipy/opencv/onnxruntime plus two .NET binaries plus ffmpeg)** |
| | PyInstaller | One folder or exe. Known pain with scipy/opencv/onnxruntime hidden imports and antivirus false positives **(guess)**. Needs per-arch builds. |
| Engine | `dotnet publish -r win-x64 / osx-arm64 / osx-x64 --self-contained -p:PublishSingleFile=true` (same flags as `Dockerfile`) | One matrix job each. Two executables (`holostudio3d`, `disc-image-studio`). Intel Mac is optional. |
| Shell | **None at first**: a launcher that starts the server and opens the browser, optionally a tray icon | The UI is the web app (`app/static`, `index.html` about 3.9k lines). |
| | Tauri v2 (blosmo's shell) | Gives MSI/NSIS, updater, WebView2 window. Adds Rust toolchain, a sidecar for Python and .NET, an update server, more signing. Not needed for a first release. |
| Signing | Windows | Unsigned works with a SmartScreen "More info, Run anyway" step (upstream HoloStudio3D README does this). Azure Artifact Signing (renamed Trusted Signing) Basic is listed at $9.99/month for 5,000 signatures, but check eligibility and current price ([pricing](https://azure.microsoft.com/en-us/pricing/details/artifact-signing/)). An OV cert is a few hundred dollars a year **(guess)**. |
| | macOS | Apple Developer Program, $99 per year **(from memory; check)**. Every nested binary (Python, dotnet single-file, ffmpeg, dylibs) must be signed with hardened runtime and notarized; .NET single-file likely needs JIT entitlements **(guess)**. Unsigned apps are blocked by Gatekeeper; users must allow them in Privacy and Security **(guess)**. Effort: M on its own, mostly CI plumbing. |
| Licensing | GPL pieces | Shipping HoloStudio3D, disc-probe, ffmpeg (GPL build), growisofs/xorriso binaries means GPL source offers, as `THIRD-PARTY-NOTICES.md` already does for the images; extend `scripts/collect-sources.py` to the zips. disc-probe/growisofs stay separate programs. |

## (d) Options

**A. Keep Docker, improve docs, try USB passthrough (S).** Windows: usbipd-win into WSL2 (BACKLOG M8.22). The stock WSL2 kernel has USB support and USB mass storage off (`microsoft/WSL#11335` and usbipd-win wiki report this), so a custom kernel (`.wslconfig kernel=`) is needed, plus SCSI CD-ROM (`CONFIG_BLK_DEV_SR`) **(guess)**, and Docker Desktop's backend shares that kernel **(guess)**. That is not something to ask a normal user to do. macOS: no known USB/IP server for mass storage (M8.22). Good as a documented, advanced workaround and a quick test on a real PC. Does not solve calibration UX.

**B. Native app, existing Python server (M for design-only, L overall).** Run the same `app/` and engine natively, replace the drive layer per OS. Reuses everything: presets, MCP, batches, Mixtape, `bluray.py`. Staged below. Recommended.

**C. Rewrite on blosmo's stack (XL, not recommended).** Why not: it would drop the HoloStudio3D engine, the web server (LAN use, MCP, assistant keys, Burn PIN), the calibration wizard (disc-probe) and the layouts we added (`cli-patch/`: direction test, track alignment, full disc; full-parallax plan). The Swift app is macOS only, Tauri covers Windows and Linux without ARM, and the macOS and desktop apps hold the same encoder twice (Swift, TypeScript, plus a Rust port) **(per `docs/ARCHITECTURE.md`)**. Licensing of its LICENSE text is also unclear (above). We already use its physics ideas. Better: stay compatible in ideas, borrow its media-ID plus hub-code lookup and drive reports.

### Recommendation and slices

Do A's doc improvements now (S) and B in this order. Each slice ships on its own.

1. **Native, no drive (M).** Make the server start on Windows and macOS: guard `fcntl`, `sys.executable` instead of `python3`, data dir under `%LOCALAPPDATA%`/`~/Library`, drive code behind one interface with a "No drive" implementation, engine published per OS, embedded-Python zip, unsigned. Removes the biggest install pain (Docker, WSL2, BIOS virtualization) for design-only users. **Fully testable without hardware.**
2. **Windows burn, DVD-R only (M).** A drive layer for Windows: enumerate drives (IMAPI2), `drive_info`, tray, and burn through a `burn_imapi.ps1`-style script, with the same confirmations and Burn PIN as today. BD-R stays refused until proven. Needs a Windows PC with a burner and a blank DVD-R.
3. **Windows calibration and BD-R (L).** disc-probe through SPTI/IMAPI via our server; BD-R through SPTI (zero-spare check). Needs a real drive and discs.
4. **macOS burn and calibration (L).** `drutil`/brew `growisofs` for DVD first, then a helper (`discprobe-macos` or an IOKit helper). Needs a Mac with a burner.

A separate fallback for slices 2-4 is the BACKLOG M6.3 idea: keep Docker for everything else and run only a small native "burn helper" on the PC, paired like the render worker (`worker/`). It needs no change to the Docker image's app code beyond a remote drive backend, but two things to install instead of one. Decide between it and a full native app at slice 2.

**What can be tested without a Windows or Mac:** GitHub-hosted runners (`windows-latest`, `macos-latest`; current CI is Ubuntu only, `.github/workflows/ci.yml`) can run the Python tests, publish and run the engine, and compare the generated ISOs byte for byte with the Linux build (done for ARM in M6.1). Drive code can be tested against a fake transport (blosmo's `VirtualBurnerTransport` idea; disc-probe has `--sim`) and by checking the exact command lines. Runners have no optical drive, so IMAPI2 enumeration returns none **(guess)**. Anything that really writes needs hardware: the owner has no way to attach the drive to their PC (BACKLOG M8.32); options there are a Windows VM with USB passthrough on the Proxmox node (not touched without asking) or a volunteer tester.

## (e) What the owner must decide

1. Is design-only native (slice 1) worth doing before any native burning? (Recommended: yes.)
2. Full native app (B) or a small burn helper beside Docker (M6.3)? Decide before slice 2.
3. Windows first, or macOS first? (Windows has disc-probe's backend and IMAPI today; macOS needs a new helper.)
4. Who has a Windows PC and Mac with a burner and blanks to test on, and is Proxmox USB passthrough (M8.32) allowed?
5. Signing: unsigned with a how-to, or pay for Azure Artifact Signing (about $10/month) and Apple Developer ($99/year)?
6. BD-R on Windows/macOS: allow only through raw SCSI (more work), or leave BD-R on Linux?
7. Attribution: `app/bluray.py` says it derives from blosmo/holodisc (Apache-2.0), but `THIRD-PARTY-NOTICES.md` does not mention it. Add a notice (and ask blosmo about the LICENSE text)? This is a housekeeping fix independent of this plan.
8. Ship growisofs/xorriso/ffmpeg inside the zips (more GPL source duties) or require Homebrew/winget installs?

## Sources

- Local: `Dockerfile`, `app/server.py`, `app/disc_id.py`, `app/tray_caps.py`, `app/bluray.py`, `cli-patch/Disc3DLab.LinuxCli.csproj`, `docs/wiki/Getting-Started.md`, `THIRD-PARTY-NOTICES.md`, BACKLOG.md M6.1-M6.4, M8.22, M8.32 (main checkout, not tracked), HoloStudio3D clone `src/DiscImageStudio.Burning/WindowsImapiBurner.cs`.
- disc-probe in image `holoburn-qa`: `/opt/disc-probe/README.en.md`, `discprobe/device.py`, `spti.py`, `imapi.py`, `burner.py`, `tools/burn_imapi.ps1`, `docs/KNOWLEDGE.md`.
- blosmo/holodisc (<https://github.com/blosmo/holodisc>): `README.md`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `docs/ARCHITECTURE.md`, `docs/WINDOWS.md`, `docs/DVD_VS_BLURAY.md`, `core/optical/bdStock.ts`, `apps/desktop/src-tauri/src/{burner,mmc,drive_access}.rs`, `transport/win32_spti.rs`, `apps/macos/Sources/CSCSIBurner/holodisc_scsi.c`.
- <https://formulae.brew.sh/formula/dvd+rw-tools>, <https://formulae.brew.sh/formula/xorriso>, <https://azure.microsoft.com/en-us/pricing/details/artifact-signing/>, <https://github.com/dorssel/usbipd-win/wiki/WSL-support>, <https://github.com/microsoft/WSL/issues/11335>.
