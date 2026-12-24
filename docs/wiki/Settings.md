# Settings

Press **Settings** near the bottom of the left menu (on a phone, open the menu first). Changes are saved as you make them, except on **Security**. If a save fails, the message stays at the top with a **Retry** button. Only what you change is saved, so an older tab does not undo changes made elsewhere. Empty a key or text field to remove it. The **?** next to each setting explains it.

## Defaults

The starting values for new discs. Set these first:

| Setting | Recommended |
|---|---|
| **Default Disc Preset** | Your own [calibrated preset](Calibration.md) |
| **Show All Presets** | Off, unless you use discs other than Verbatim AZO DVD-R |
| Pattern, background and detail | Ladder, Darkest, 0.05 mm. This is the same as **Dark Field**. A BD-R ignores the pattern and the background. |
| **Default Viewing Distance** | 40 cm |
| **Default Views** and **Default Turn Step** | 3 and 6° |

Scripts, the command line and assistants use the same values for anything they leave out: the pattern, background, detail, distance, views, turn step, **Disc Coverage** (including **Fit to Ring**) and test tile of a hologram, and the calibration values below. A value they send always wins. A saved project that is built again keeps its own values.

The disc preset applies to every generator. The other values above apply to 3D Hologram only. A calibrated active batch keeps its measured preset. A number outside its range is changed to the nearest allowed one.

**Default Burn Settings** are explained in [Burn and view](Burning-and-Viewing.md#burn-settings). **Spindle Calibration Defaults** fill in the [calibration wizard](Calibration.md).

One burn setting decides about confirmations:

| Setting | Default | What it does |
|---|---|---|
| **Ask before burning a rewritable disc** | Ask First | **Ask First**: every burn needs your approval. **Never**: a burn onto a rewritable disc (CD-RW, DVD-RW, DVD+RW, BD-RE) starts at once, from the app and from an assistant, with no confirmation, because the disc can be erased and written again. The disc in the drive is read when you press **Burn**. Write-once discs (CD-R, DVD-R, DVD+R, BD-R) are always asked, and so is a Burn PIN. Assistants can read it but not change it. |

## Build Limits

Disc builds wait in line and run one at a time. A DVD image is about 4.7 GB and a BD-R about 25 GB, so a long line can fill your disk. Two limits stop that. A new build over a limit is refused with a message, and the same goes for scripts and assistants. For the storage limit, **Clean Old ISOs When Storage Is Full** can make room first.

| Setting | Default | What it does |
|---|---|---|
| **Max Queued Jobs** | 4 | How many disc builds may wait or run at once. |
| **Max ISO Storage** | 50 GB | The ISOs in your library, plus a guess for each build in the line, may not go over this. A BD-R counts as 25 GB, so a few builds fit, but raise it if you keep many. |
| **Clean Old ISOs When Storage Is Full** | Never | **Never**: the build is refused. **Ask First**: HoloBurn, or your assistant, asks before it deletes. **Delete Without Asking**: it deletes and accepts the build. Only ISOs that were burned, can be rebuilt from their project and are not in use are deleted, oldest first and just enough to make room. If that is not enough, nothing is deleted. |

Set either to **0** for no limit. Burns and small jobs are never limited. A job that waits shows where it stands, for example **Queued, 2nd in line**. Assistants cannot change these limits.

Out of room? Press **Clean ISOs** on the **ISOs & Burn** tab ([how it works](Burning-and-Viewing.md#clean-isos)).

| Setting | Default | What it does |
|---|---|---|
| **Delete the ISO after a successful burn** | Off | After a real burn that worked, the ISO file is deleted if the design can be rebuilt from its project. The project, preview, disc ID and history stay, and **Rebuild** makes the ISO again. A failed burn never deletes. An ISO with no project (test, calibration, hand-made, older) is never deleted. Leave it off if you burn several copies from one ISO, because after the first copy you would have to rebuild. Assistants can read it but not change it. |

## Appearance

- **Theme Mode** and **Color Scheme** change the look.
- **Default Tab** is the tab HoloBurn opens on. **Last open tab** carries on where you left off. It is remembered in each browser.
- **3D Model Preview Quality** only affects the preview on your screen. Lower it if turning a model is slow. The disc stays the same.
- **Optimized Model Size (triangles)** sets the size that [Optimize for Holo](3D-Models.md#mesh-budget) reduces a model to.

## Library & AI

- **AI Photo-to-Depth:** how [depth maps](Photos-and-Depth.md) are made, and an optional Hugging Face token.
- **AI Providers (BYOK):** your own accounts for [generating images and models](Asset-Library.md#generate-with-ai).
- **Sketchfab Importer:** the [browser script](Asset-Library.md#import-from-sketchfab).

## Assistants & Worker

- Keys for [AI assistants](AI-Assistants.md) and [scripts](REST-API.md), and the log of what they did.
- The [render worker](Render-Worker.md).

## Security

A [site password and a Burn PIN](Security.md). These are saved with their own buttons.

## Data & Backup

- **Download Backup (.zip)** saves the settings, batches and presets. It does not contain your models, projects or ISOs. See [Backup and upgrade](Backup-and-Upgrade.md).
- **Reset to Factory Defaults** resets the settings only.
- The result of the [drive test and setup](Calibration.md#the-drive-record) (what the tray can do, what the drive writes, its speeds) is not a setting. It is stored with the drive, in `tray_caps.json` in the data folder, so Reset to Factory Defaults leaves it alone.

The version next to the name in the left menu opens the changelog, licences and source.

## Container settings

These are set under `environment:` in `docker-compose.yaml`. Run `docker compose up -d` after a change.

| Variable | Default | What it does |
|---|---|---|
| `DISC_DEVICE` | `/dev/sr0` | The burner to use. |
| `HOLOBURN_PUBLIC_URL` | The address in your browser | The address you open HoloBurn at, for use behind a proxy. Setup steps show it, and changes from a page at this address are accepted. |
| `HOLOBURN_ALLOWED_HOSTS` | Empty | More names HoloBurn may be opened at while no site password is set, separated by commas. See [Security](Security.md#the-address-you-open-holoburn-at). |
| `HOLOBURN_FRAME_ANCESTORS` | Empty | Addresses of pages that may show HoloBurn in a frame, such as a dashboard, separated by commas. Empty: none. |
| `HOLOBURN_MEDIA_DIR` | Empty | The folder inside the container that holds your music, for [Add an album](Mixtape.md#add-an-album-from-your-network). Empty: off. |
| `HF_TOKEN` | Empty | A Hugging Face token, if you don't want to enter it in the app. |
| `HOLOBURN_DATA_DIR` | `/data` | The data folder inside the container. Normally you change the volume instead. |
