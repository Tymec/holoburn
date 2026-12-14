# Settings

Press **Settings** at the top. Changes are saved as you make them, except on **Security**. The **?** next to each setting explains it.

## Defaults

The starting values for new discs. Set these first:

| Setting | Recommended |
|---|---|
| **Default Disc Preset** | Your own [calibrated preset](Calibration.md) |
| **Show All Presets** | Off, unless you use discs other than Verbatim AZO DVD-R |
| Pattern, background and detail | Ladder, Darkest, 0.05 mm. This is the same as **Dark Field**. |
| **Default Viewing Distance** | 40 cm |
| **Default Views** and **Default Turn Step** | 3 and 6° |

**Default Burn Settings** are explained in [Burn and view](Burning-and-Viewing.md#burn-settings). **Spindle Calibration Defaults** fill in the [calibration wizard](Calibration.md).

## Appearance

- **Theme Mode** and **Color Scheme** change the look.
- **Default Tab** is the tab HoloBurn opens on. **Last open tab** carries on where you left off. It is remembered in each browser.
- **3D Model Preview Quality** only affects the preview on your screen. Lower it if turning a model is slow. The disc stays the same.
- **Model Optimization Budget** sets the size that [Optimize for Holo](3D-Models.md#mesh-budget) reduces a model to.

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

The version next to the title, at the top of every page, opens the changelog, licences and source.

## Container settings

These are set under `environment:` in `docker-compose.yaml`. Run `docker compose up -d` after a change.

| Variable | Default | What it does |
|---|---|---|
| `DISC_DEVICE` | `/dev/sr0` | The burner to use. |
| `HOLOBURN_PUBLIC_URL` | The address in your browser | The address to show in setup steps, for use behind a proxy. |
| `HF_TOKEN` | Empty | A Hugging Face token, if you don't want to enter it in the app. |
| `HOLOBURN_DATA_DIR` | `/data` | The data folder inside the container. Normally you change the volume instead. |
