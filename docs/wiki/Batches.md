# Batches

A batch is one spindle of blanks. Batches keep track of how many are left, which calibration fits them, and how each disc came out.

![The Batches tab with the active spindle and its disc log](../assets/wiki-batches.webp)

## Add a spindle

1. Press **+ New Batch**.
2. Fill in the name and the number of discs. Leave **Box ID** empty and HoloBurn picks a short one, such as PRISM-4.
3. Press **Create Batch**, and write the ID on the box.

The new batch becomes the active one. Choose the spindle you are using in **Select Active Batch** before you burn or calibrate.

### New spindle detected

When you put a blank disc in the drive and no batch has its media ID (MID), HoloBurn asks once: "New spindle detected: MCC 03RG20, DVD-R. How many discs are in the pack?" The number defaults to 25 for BD-R, 50 for DVD-R and 10 for CD-R, and the name is filled in from the MID and the disc type.

- **Create** makes the batch with an automatic Box ID, makes it the active one, stores the MID and the kind of disc (DVD or BD-R), and counts the disc in the drive as out of the spindle.
- **Use current batch** gives the MID and the kind of disc to the active batch instead. It shows only when the active batch has no MID yet.
- **Not now** closes the dialog. It doesn't come back for that disc until you change the disc.

The MID belongs to the spindle, not to one disc, so counts stay burn-based. A batch also gets its MID when you create it while a blank of an unknown MID is in the drive, when you calibrate it, and from the first burn logged against it. A batch keeps an explicit disc kind (`dvd` or `bdr`); an older batch without one is guessed as described below. A written disc is matched by its [disc ID](Disc-ID.md); its MID only names the batch it came from. BD-R discs are matched by the MID of the blank, because a burned BD-R has no readable ID.

A fresh installation starts with one batch, BATCH-1 "My discs". Press **Edit** to enter your own numbers, or add a new batch.

## What happens by itself

- Every DVD disc image gets a small [disc ID](Disc-ID.md) in the outer rim of the disc, and every burn gives its disc a serial of its own. The log shows each burn as its image, the disc serial, the project it came from and the asset, for example `knot.iso · disc K3F7QZ2A → Knot (3D Hologram) → Knot`. Press the project name to open it. Put an unlabelled disc in the drive and HoloBurn tells you which log entry it is.

- A finished burn is logged as **Good**, and a failed or cancelled one as **Void**. Dry runs aren't logged.
- Each log entry also keeps the media ID of the blank it was burned on. A burn only counts against a batch of the same kind of disc. A BD-R burn does not take a blank off a DVD-R batch. HoloBurn treats a batch as BD-R when its measured preset is a BD-R one or its name says BD-R or Blu-ray, and as DVD otherwise.
- A burn the drive refuses before it writes anything (for example "media is not recognized" right after you insert the disc) isn't logged, because the blank is still good. Insert it again and burn again.
- [Calibration](Calibration.md) marks the batch as calibrated. Its preset is then chosen for new discs. A BD-R calibration does the same with its measured BD-R preset.

## Rate your discs

HoloBurn knows whether a burn finished. It can't know whether the hologram looks right. Look at the disc and change its result in **Disc Log & Outcomes**:

| Result | Meaning |
|---|---|
| **Good** | The hologram works. |
| **Bad Holo** | The burn finished, but the picture is blurry, dim or doubled. |
| **Void** | The burn failed. |
| **Calibration** | Used for a calibration or a test. |

Use the **+1** buttons for discs you burned somewhere else. **Link Model** connects a disc to an asset, and the asset then lists it under **Burn Outcomes**. The log keeps the last 50 discs.
