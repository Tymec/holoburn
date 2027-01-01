# Troubleshooting

Start with the question that matches what you see.

- No picture at all: [I can't see anything on the disc](#i-cant-see-anything-on-the-disc)
- A bad picture: [dim](#the-picture-is-dim), [blurry or bent](#the-picture-is-blurry-or-bent), [doubled](#the-picture-is-doubled), [inside out](#the-depth-is-inside-out) or [flat](#the-picture-looks-flat)
- Machine trouble: [Windows](#windows-problems), [drive](#the-drive-isnt-found), [calibration](#calibration-fails), [burning](#the-burn-is-refused-or-fails) or [building](#the-build-stops-or-runs-out-of-memory)

## I can't see anything on the disc

Check the light before anything else.

1. Is the room dark, with **one** small bare light? A ceiling lamp or a window hides the picture.
2. Is the light about 20° to your **left** and at eye height? A light straight above or behind you doesn't work.
3. Is the data side towards you, with the picture at the top? Turn the disc slowly through a full circle.
4. Tilt the disc a little in every direction. The picture only shows in a narrow range.
5. Open **Viewing Key & Instructions** under the ISO on **ISOs & Burn**. It lists the light position for that disc.

You see rainbow streaks but never a shape? Then look at the next topics, starting with [blurry or bent](#the-picture-is-blurry-or-bent).

## The picture is dim

- Use a stronger or closer bare light.
- Use fewer views. Three is much brighter than seven.
- Choose **Dark Field** and a [shader](Shaders.md) with strong contrast.
- Check the Media ID. Discs other than Verbatim AZO DVD-R can be much dimmer. See [Discs](Discs.md#check-the-media-id).
- Burn at 2x.

## The picture is blurry or bent

The disc preset doesn't match your discs, so the picture drifts as it goes outwards.

- [Calibrate](Calibration.md) with a disc from the same spindle.
- Check that the design really used the new preset. Press **Reopen** next to the ISO and look at **Disc Preset**.
- Only the outer part is off? Export the calibration again with **Quadratic Pitch Correction**.

## The picture is doubled

Each eye sees both pictures.

- Use one light only. Two lights make two pictures.
- Keep your head at the viewing distance you built the disc for, normally 40 cm.
- With two views, [find your best eye pair](Calibration.md#find-your-best-eye-pair).
- Lower **Turn Step**, or **3D Strength** for a photo. Too much depth is hard to merge.

## The depth is inside out

Near parts look far away.

- Is the light on your left? On the right, the eyes swap. Moving it is the quickest test.
- From a photo: turn **Depth Map Black = Near** on or off.
- Everything else: turn on **Swap L/R Eyes** and build again.

## The picture looks flat

- Close one eye, then the other. If both see the same picture, change the angle of the light or tilt the disc a little.
- Raise **Turn Step**, or **3D Strength** for a photo.
- Choose a **Pitch** of 10° to 20°, so you can see the top of the object.

## The drive isn't found

The bottom of the left menu shows `No drive` when the container can't see the drive.

- Run `lsscsi -g` on the host. If the drive isn't listed, the problem is the cable, the USB port or the host.
- Compare the output with `devices:` in `docker-compose.yaml`, or in `docker-compose.override.yaml` if the install script made the setup. Every device listed there must exist, or the container won't start. The `/dev/sg*` number can change after a reboot or when you plug in another device.
- After connecting a USB drive, recreate the container: `docker compose up -d --force-recreate`.
- Use a direct USB port or a powered hub. Some drives need more power than one port gives.

## Windows problems

- **`Cannot connect to the Docker daemon` or `error during connect`:** Docker Desktop is not running. Open it, wait until it says it is running, and try again.
- **Docker Desktop won't start:** in Task Manager, **Performance > CPU**, check for **Virtualization: Enabled**. If it is off, turn it on in the BIOS.
- **`curl -o` fails in PowerShell:** type `curl.exe`.
- **`port is already allocated`:** stop the trial container (Ctrl+C in its window), then run the install line again.
- **No drive in the left menu:** that is expected. Docker on Windows can't reach the drive, so [burn the ISO with another program](Burning-and-Viewing.md#burn-on-another-computer).

## The drive stops answering

HoloBurn shows `Drive not answering` when a command to the drive does not come back. It then sends no more commands, so nothing piles up behind the stuck one, and it refuses to start a burn or a measurement. The cause is not known. It has been seen on a USB burner that sat idle after a long read, and more probing made it harder to recover.

1. USB drive: unplug its USB cable, wait 10 seconds and plug it in again. Drive inside the PC (SATA): shut the PC down, then power it on.
2. Press **Check Again** on the Optical Drive card. HoloBurn also notices by itself that the drive was plugged in again, at its next look at the drive.
3. Still `No drive`? The drive may have a new device name. Recreate the container: `docker compose up -d --force-recreate`.

A drive that is only slow is left alone: spinning up a disc, an empty or open tray and a running burn do not count. A burn that is running is never stopped for this. Before it asks for details, HoloBurn reads one sector and gives the disc 25 seconds to spin up. The limits are 90 seconds for reading the drive and disc, 15 seconds for the tray state and 90 seconds for opening or closing the tray.

## Calibration fails

- Some drives need their second device too. Find it with `lsscsi -g`, then turn on the `/dev/sg1` line under `devices:` in `docker-compose.yaml` (or `docker-compose.override.yaml`), correct the number and run `docker compose up -d`.
- Check that the container has `cap_add: SYS_NICE`.
- Put the burned random disc back in and wait until the drive is quiet before you start a step.
- Enter `4x` as the **Read Speed** for the step that failed.
- Stop other heavy work on the machine. The measurement depends on exact timing.
- It still fails? The drive may not give timing that is clean enough. See [My drive isn't listed](Supported-Drives.md#my-drive-isnt-listed).

## The burn is refused or fails

- **Refused before it starts:** the disc is not blank, or the ISO is for another size of disc (only this one can be overridden). [What HoloBurn accepts](Discs.md#what-holoburn-accepts) explains why.
- **Fails at the start:** try another blank, then the other **Burner Engine** in [Settings](Burning-and-Viewing.md#burn-settings).
- **"Insert a blank disc" with a disc that is not blank:** the disc carries a HoloBurn [disc ID](Disc-ID.md), so it has been burned. The message says which disc it is.
- **`random.iso` burns, but every picture stops with a write error:** some drives cannot write picture data, even though they calibrate and burn files well. Check [Supported drives](Supported-Drives.md) and use another burner. The preset belongs to the discs, so you can keep it.
- **Fails halfway:** check the USB cable and power. The disc is lost. Check the cable and the power supply before you use the next disc.

## The disc has no ID, or HoloBurn doesn't know it

- **The job log says "No disc ID" for a Mixtape:** the base image is an old one (or from another tool) whose last sectors hold picture data, so the Mixtape can't write the ID. Rebuild the disc with the current HoloBurn.
- **A build failed with "no room for the disc ID":** see [Build refused](#build-refused-no-room-for-the-disc-id) below.
- **"No HoloBurn disc ID":** the disc was burned before disc IDs existed, by another program, or it is a Blu-ray disc without a movie. [Disc ID](Disc-ID.md) explains.
- **"This disc holds ... no serial":** HoloBurn knows the image but can't tell which burn this disc is, because the serial is missing or isn't in the log.

## Build refused: no room for the disc ID

A DVD build ends with "The picture reaches the rim of the disc, so there is no room for the disc ID" and no image is kept. HoloBurn keeps the last 16 sectors of every DVD image free (about a quarter turn of the outermost track) for the [disc ID](Disc-ID.md). The build fails when the picture still reaches them, because a disc without an ID could not be recognised later.

- Make the picture a little smaller (a smaller width, or Large off), then build again.
- Use a built-in or measured disc preset. HoloBurn knows their geometry, so the builders can keep the strip free. A preset it can't read the geometry of (one from another tool, or a `user:` preset) can't, and the log says "does not know the geometry of this disc preset".
- BD-R images and calibration discs carry no ID and are not affected.

The job log has a **Learn more** link that opens the Disc ID help.

## The build stops or runs out of memory

Large models can need more than the 1.5 GB in the example.

- Reduce the model with [Optimize for Holo](3D-Models.md#mesh-budget).
- Raise `mem_limit` in `docker-compose.yaml`.
- Use a [render worker](Render-Worker.md).
- Check the free disk space. Each DVD image needs 4.7 GB.

## Builds are slow

A small server can take around 10 minutes for one disc. A [render worker](Render-Worker.md) on a desktop PC does it in about a minute.

## It says the name already exists

Each ISO needs its own name. Choose another one, or delete the old entry on **ISOs & Burn**. A build that failed can leave an entry behind that blocks its name. Delete it in the same way.

## I forgot the password or PIN

You can clear both from the server. See [If you forgot it](Security.md#if-you-forgot-it).

## The Mixtape switched itself off

The picture touches a ring that the files need. See [Add files to a new disc](Mixtape.md#add-files-to-a-new-disc).

## Something else

[Open a bug report](https://github.com/Tymec/holoburn/issues/new?template=bug_report.yml). Add the output of `docker logs holoburn`, and say which disc, drive and settings you used.
