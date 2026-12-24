# Disc ID

Every DVD and CD that HoloBurn makes carries a tiny ID at the very edge of the disc. It lets HoloBurn tell you later which disc is which, even after the label is gone.

## What it is

The ID is a small record in the last 16 sectors of the disc image. They lie at the very end of the outermost track: a short arc of about 80 mm, roughly a quarter turn of the disc, only about 0.01 mm wide. HoloBurn keeps that strip clear when it builds the image, so the picture stops just short of it. The strip costs about a quarter turn of the outermost track, nothing else. The disc preview draws it as a thin amber ring labelled **Disc ID** so you can see where it is (the real ID is only the short arc).

There are three IDs in it:

| ID | Set when | What it names |
|---|---|---|
| **ISO ID** | The image is built | The disc image. Every disc burned from this image has the same ISO ID. |
| **Disc serial** | The disc is burned | This one disc. Two discs burned from the same image get different serials. |
| **Media ID** | The disc is burned | The blank: the media ID (MID) the drive reads from it, for example `MCC 03RG20` or `CMCMAG/BA5`. Every disc of one spindle has the same one. |

The ISO file in your library only holds the ISO ID. HoloBurn puts the serial and the media ID in for the burn and takes them out again afterwards, so the file stays the same and you can burn it as often as you like.

The media ID is up to 20 ASCII characters. It sits in bytes 38 to 58 of the 64-byte record (a length byte, then the characters), inside the checksum. The record stays version 1: a disc burned before the media ID existed has zeros there and shows no media ID, and older versions of HoloBurn ignore those bytes. HoloBurn reads the MID of the blank right before the burn. The media ID is supported on DVD and CD (on a CD it is the ATIP code of the blank).

The record is repeated, with a checksum, so a scratch on the rim doesn't lose it.

## What it is for

- **Recognise a disc later.** Put an unlabelled disc in the drive and HoloBurn tells you what it is.
- **Link a disc to its result.** The disc leads to its entry in the [Batches](Batches.md) log, and so to the outcome you logged.
- **Name the spindle a disc came from.** A written disc is matched by its disc ID first. Its media ID only names the batch it came from, when the log doesn't know the burn. The Drive card and `drive_info` show this as `batch_match`.
- **Warn you before a double burn.** HoloBurn warns you when you are about to burn an image that was burned before, and it refuses to burn onto a disc that already holds a HoloBurn ID.

## Read a disc you don't know

1. Put the disc in the drive.
2. Press **Refresh** on the **Optical Drive** card.

For a disc that has an ID, the card says something like "This is Knot, burned 2026-12-15, outcome Good". The burn form reads the disc the same way when a used disc is in the drive.

When HoloBurn knows the disc, the card also shows what it is: a small preview of the picture, its name, its type, the burn date, the result and the batch. Press **Open ISO** to jump to the disc image in the ISOs & Burn list, **Open project** to open the project it was made from, **Open asset** to open the Library asset it started from (shown only while that asset still exists), or **Open burn entry** to land on that burn in the Disc Log of the Batches tab. If the entry's batch is not the active one, it becomes the active batch first (like choosing it in the Active Batch list); if the batch or entry has been deleted, you only get a notice. A disc with an ISO ID but no serial shows a **Same image** tag: HoloBurn knows the image, and the date is the latest burn of it.

| What it says | What it means |
|---|---|
| **This is** ... | The disc carries a serial and the log knows it. This is the exact disc. |
| **This disc holds** ... | The disc has an ISO ID but no serial, or the serial isn't in the log. HoloBurn knows the image, but can't tell which burn this is. |
| **No HoloBurn disc ID** | The disc was burned before disc IDs existed, by another program, or it is a Blu-ray disc without a [movie](Mixtape.md#play-it-in-a-blu-ray-player). |
| **no record of it** | The disc is HoloBurn's, but from another installation, or the image and its log entry were deleted. |

Assistants and scripts can do the same: the `drive_info` tool reads it too (`read_disc_id`, on by default; set it to false to skip the read), and `GET /api/drive/disc-id` gives the same answer. See [AI assistants](AI-Assistants.md) and the [REST API](REST-API.md).

Reading takes a few seconds and only happens while the drive is free. A burn blocks it.

## From the disc to the design

HoloBurn follows a chain, and you can walk it in either direction:

**outcome, disc, ISO, project, asset**

- The **Disc Log** on the [Batches](Batches.md) tab shows each burn as its ISO, the disc serial, the project and the asset.
- Each disc image on **ISOs & Burn** has a **Project** button that opens the project it was made from.
- Press a project name in the log to open it on the [Projects](Projects.md) tab.

### Projects that make themselves

After every 3D hologram, tilt, 2D art or zoetrope build, HoloBurn saves a project for you, so there is always a design to link to. It makes one per asset and type, named like **Knot (3D Hologram)**, and marks it **auto**. Building again with the same asset and type updates it.

- Rename it or save your own changes and it becomes yours. The **auto** badge goes away and HoloBurn never overwrites it again.
- Your own projects are never overwritten. If you build from a project you saved, only its link to the newest image moves.
- Test discs, and builds that use no asset, get no project.

## Good to know

- **Old discs have no ID.** Images built before this feature, and the discs burned from them, have none. The log still links old burns to their image when the file name or ID makes it certain.
- **DVD and CD only for now.** On a CD the last 16 sectors are kept free of picture data (HoloBurn builds the image that way), and the ID goes there as on a DVD. BD-R support comes later. A BD-R drive shuffles the bytes it writes, so the last sectors of the file are not at the rim.
- **The picture leaves room for it.** The hologram engine fills every sector it is given, so before the rim reserve there was no way to put an ID into a hologram at all. Now every build stops 16 sectors early and HoloBurn adds the strip back, empty, when the build is done. For the picture that is about a quarter turn of the outermost track.
- **A build can be refused.** If the picture reaches the strip anyway, the build fails with "no room for the disc ID" and the image is not kept, because a disc without an ID could not be recognised later. Make the picture a little smaller, or use a measured disc preset. A disc preset HoloBurn can't read the geometry of (for example one from another tool, or a `user:` preset) can't keep the strip free, so it can be refused too. See [Troubleshooting](Troubleshooting.md#build-refused-no-room-for-the-disc-id).
- **A [Mixtape](Mixtape.md)** keeps the same sectors free of files, and writes the ID there if the image has nothing else in them (an old image or one from another tool may have picture data there: the job log says so, and there is no ID and no label). It also puts the ISO ID in the volume label, for example `HOLOBURN_MIXTAPE HB-ABCDEFGH`. Windows and macOS show only the first 16 characters of that label (the Joliet name), so the ID shows there only when your name is 4 characters or fewer; the full label is in the ISO-9660 name.
- **No serial, no certainty.** If an image has no ID block, the disc burns as it is and the log entry says there is no serial.
- **A used disc is refused.** HoloBurn won't burn onto a disc that already carries a HoloBurn ID. Insert a blank one.
- **The burn warning doesn't block.** The confirmation shows **Burned before**, with the date and the outcome of the last burn. You may still go ahead, for example to make a second copy.

## Eject after one burn

**Eject When Finished** in [Settings](Burning-and-Viewing.md#burn-settings) is only the default. A single burn can override it: an assistant or script sets `eject_after` on `burn_iso` or `POST /api/burn-requests`, and the approval window shows the choice. Leave it out to use the setting.
