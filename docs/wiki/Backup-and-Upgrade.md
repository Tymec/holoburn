# Backup and upgrade

## What to back up

Everything is in the `data` folder next to your `docker-compose.yaml`.

| In `data` | What it is | Back it up? |
|---|---|---|
| `library` | Your models, images and depth maps | Yes |
| `projects` | Saved designs | Yes |
| `Documents` | Disc presets, including your calibrations | Yes |
| `settings.json`, `batches.json`, `assistants.json` | Settings, spindles and keys | Yes |
| `site_auth.json` | The site password and Burn PIN, as hashes | If you like |
| `backups` | Automatic copies of the settings and batches | If you like |
| `outputs` | For each disc: the ISO (4.7 GB and more), its project, name, disc ID and preview | Yes, without the `.iso` files |
| `calibration` | The random test image and measurements | No |

### Copy the whole folder

Stop HoloBurn first, so that no file changes while you copy. Some files belong to root, so use `sudo`.

```bash
docker compose stop
sudo tar --exclude='data/outputs/*/*.iso' --exclude=data/calibration -czf holoburn-backup.tar.gz data
docker compose start
```

To restore, stop HoloBurn, unpack the archive in the same place with `sudo tar -xzf holoburn-backup.tar.gz`, and start it again.

On Windows and macOS, run these in the `holoburn` folder instead (PowerShell, cmd or a macOS terminal):

```
docker compose -f docker-compose.nodrive.yaml stop
tar --exclude="data/outputs/*/*.iso" --exclude=data/calibration -czf holoburn-backup.tar.gz data
docker compose -f docker-compose.nodrive.yaml start
```

Restore with `tar -xzf holoburn-backup.tar.gz`.

The backup keeps no disc images. After a restore, a disc on the **ISOs & Burn** tab shows **Building…** although nothing is running. Open it, press **Reopen project** and then **Generate** to make the ISO again. Test pattern discs, Mixtape discs and discs made from a second picture, a separate depth map or your own frames can't be rebuilt. If you need those images, download them and keep them.

### The backup button

**Settings > Data & Backup > Download Backup (.zip)** is a quick copy of your settings, batches and custom presets. It does **not** contain the library, projects, custom shaders, ISOs, assistant keys, the site password or the Burn PIN. It does contain your API tokens, so don't share it. If the backup cannot be made, for example on a full disk, you get an error instead of an older copy.

To restore it, press **Restore Backup** next to it and pick the .zip. HoloBurn first shows what would change, and changes nothing until you confirm:

- Your settings and batches become those of the backup. Batches made after the backup are removed, with their disc log; the list names them.
- A preset with the same name is replaced. Your other presets stay.
- A preset in the backup that can't be used is left out, and the list says why.

Before it writes anything, HoloBurn saves the current state as `holoburn-before-restore-<time>.zip` in the `backups` folder (the last 5 are kept). To undo a restore, restore that file. Restoring waits until no build, burn or calibration is running. It also takes the zips HoloBurn makes by itself in `backups`.

If HoloBurn does not start, restore by hand: stop it, unzip the archive into its data folder, move the files in `presets` into `Documents/HoloStudio3D/Presets` there, and start it again.

### If a settings file is damaged

If `settings.json` can't be read as settings, for example after a disk fault or an edit by hand, HoloBurn uses the default settings and tells you when you open the page. It keeps a copy next to it, named `settings.damaged-<time>.json`. To get your settings back, stop HoloBurn, repair the copy or take `settings.json` from a zip in `backups`, save it as `settings.json` and start HoloBurn again. The copy contains your API tokens, so don't share it.

The list that says which batch a preset belongs to (`preset_meta.json`) is kept the same way.

## Upgrade

Wait until no build or burn is running. Then stop HoloBurn and [back up](#copy-the-whole-folder) the data folder. Do this before a new major version such as 2.0, and keep that backup: you need it to go back.

If the install script made your setup, you can run it again. Or, in the folder with `docker-compose.yaml`:

```bash
docker compose pull
docker compose up -d
```

If you use `docker-compose.nodrive.yaml` (Windows, macOS or no burner), name the file in both lines:

```bash
docker compose -f docker-compose.nodrive.yaml pull
docker compose -f docker-compose.nodrive.yaml up -d
```

Your data stays. Update the [render worker](Render-Worker.md#keep-both-up-to-date) at the same time if you use one. The [changelog](../../CHANGELOG.md) lists what is new and what you need to change.

To stay on one version, replace `latest` in the image name with a version number, such as `ghcr.io/tymec/holoburn:2.0`.

### Go back to 1.8.0

You need the backup you made before the upgrade. Discs, batches and settings changed after it are not in it.

1. Stop HoloBurn: `docker compose stop`.
2. Keep the new data aside: `sudo mv data data-2.0`.
3. Unpack your backup: `sudo tar -xzf holoburn-backup.tar.gz`. Your ISOs are in `data-2.0/outputs`; move back the ones you need.
4. In `docker-compose.yaml`, change the image to `ghcr.io/tymec/holoburn:1.8.0`, and the worker's to `ghcr.io/tymec/holoburn-worker:1.8.0` if you use one.
5. Start it: `docker compose up -d`.

On Windows and macOS, use `docker compose -f docker-compose.nodrive.yaml`, change the image in that file, and leave out `sudo`. Don't run the install script while you stay on 1.8.0, because it changes the image back to `latest`.

### From HoloDisc Studio to HoloBurn 1.3

HoloBurn was called HoloDisc Studio up to version 1.2.1. After that:

1. Change the image to `ghcr.io/tymec/holoburn`, and the worker's to `ghcr.io/tymec/holoburn-worker`.
2. Rename `HOLODISC_…` environment variables to `HOLOBURN_…`.
3. Remove the old Sketchfab script from your browser and install the new one from **Settings > Library & AI**.
4. `.holodisc` files can't be imported any more. Projects inside the app still work, and you can export them again.
