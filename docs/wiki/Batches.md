# Batches

A batch is one spindle of blanks. Batches keep track of how many are left, which calibration fits them, and how each disc came out.

![The Batches tab with the active spindle and its disc log](../assets/wiki-batches.webp)

## Add a spindle

1. Press **+ New Batch**.
2. Fill in the name and the number of discs. Leave **Box ID** empty and HoloBurn picks a short one, such as PRISM-4. An ID that another batch has is refused.
3. Press **Create Batch**, and write the ID on the box.

The new batch becomes the active one. Choose the spindle you are using in **Select Active Batch** before you burn or calibrate.

### Archive an old spindle

Press **Edit**, then **Archive Batch**, when a spindle is used up. The batch leaves the **Active Batch** list and another batch becomes active. Nothing is deleted: its disc log stays, a disc from it is still recognised, and its burns still show on the ISOs and assets. To get it back, pick it under **Archived batches** on the same card and press **Restore**. The last batch in the list cannot be archived. A blank of the same media ID counts as a new spindle while the old one is archived.

### New spindle detected

When you put a blank disc in the drive and no batch has its media ID (MID), HoloBurn asks once, under **New spindle detected**: "This blank is MCC 03RG20 (DVD-R), which no batch has yet. How many discs are in the pack?" The number defaults to 25 for BD-R, 50 for DVD-R and 10 for CD-R, and the name is filled in from the MID and the disc type.

- **Use this batch** is offered first, and is what Enter does, when a batch without a MID exists: pick it under **Add this disc to a batch you have**. It gets the MID and the kind of disc and becomes the active batch.
- **Create Batch** (**Create New Batch** when an existing batch is offered) makes the batch with an automatic Box ID, makes it the active one, stores the MID and the kind of disc (DVD, BD-R or CD), and counts the disc in the drive as out of the spindle.
- **Not now** closes the dialog. It doesn't come back for that disc until you change the disc.

After either button, write the Box ID that HoloBurn shows on the spindle box.

The MID belongs to the spindle, not to one disc, so counts stay burn-based. A batch also gets its MID when you create it while a blank of an unknown MID is in the drive, when you calibrate it, and from the first burn logged against it. A batch keeps an explicit disc kind (`dvd`, `bdr` or `cd`); an older batch without one is guessed as described below. A written disc is matched by its [disc ID](Disc-ID.md); its MID only names the batch it came from. BD-R discs are matched by the MID of the blank, because a burned BD-R has no readable ID.

### CD batches

Pick the kind with **Disc Kind** (DVD, BD-R or CD) when you create or edit a batch; the batch header shows it. When a blank CD-R is in the drive and a new spindle is detected, the offer is for a CD batch. A batch whose disc kind is CD is for 2D pictures. While it is the active batch, **3D Hologram** and **Tilt** are greyed out (the tabs say "Not for CD", and a notice on the tab gives the reason): the 1.6 µm track pitch of a CD is too coarse for the 3D effect. **2D Art**, **Zoetrope** and Mixtape work as usual. A CD batch has no L/R eye pair, because that pair only applies to DVD and Blu-ray discs. See [CD-R and CD-RW](Discs.md#cd-r-and-cd-rw).

A fresh installation starts with one batch, BATCH-1 "My discs". Press **Edit** to enter your own numbers, or add a new batch. **Save** writes only the fields you changed, to the batch you opened the form for.

## What happens by itself

- Every DVD disc image gets a small [disc ID](Disc-ID.md) in the outer rim of the disc, and every burn gives its disc a serial of its own. The log shows each burn as its image, the disc serial, the project it came from and the asset, for example `knot.iso · disc K3F7QZ2A → Knot (3D Hologram) → Knot`. Press the project name to open it. Put an unlabelled disc in the drive and HoloBurn tells you which log entry it is.

- A finished burn is logged as **Good**, and a failed or cancelled one as **Void**.
- A burn that was cut off because HoloBurn stopped or crashed while the disc was being written is logged as **Void** at the next start, with its serial and the note "interrupted". If the disc turns out fine, change the entry to Good. A stop before the writing began uses no disc.
- Each log entry also keeps the media ID of the blank it was burned on. A burn only counts against a batch of the same kind of disc. A BD-R or CD burn does not take a blank off a DVD-R batch: it goes into the log marked as not counted, and the job says so. HoloBurn treats a batch as BD-R when its measured preset is a BD-R one or its name says BD-R or Blu-ray, and as DVD otherwise.
- A burn the drive refuses before it writes anything (for example "media is not recognized" right after you insert the disc, an image that is too big for it, or no disc in the drive) isn't logged, because the blank is still good. Insert it again and burn again.
- [Calibration](Calibration.md) marks the batch as calibrated. Its preset is then chosen for new discs. A BD-R or CD calibration does the same with its measured preset. A preset marked for one batch only is also listed for the other batches calibrated with it.

## Rate your discs

HoloBurn knows whether a burn finished. It can't know whether the hologram looks right. Look at the disc and change its result in **Disc Log & Outcomes**:

| Result | Meaning |
|---|---|
| **Good** | The hologram works. |
| **Bad Holo** | The burn finished, but the picture is blurry, dim or doubled. |
| **Void** | The burn failed. |
| **Calibration** | Used for a calibration or a test. |

A burn or calibration is logged on the batch that was active when it started, also if you select another batch while it runs.

On a CD batch **Bad Holo** is called **Bad Picture**. Use the **+1** buttons (**+1 Good**, **+1 Void**, **+1 Calibration**, **+1 Bad Holo**) for discs you burned somewhere else; a rewritable batch has none, because a burn there uses no new blank. The filter buttons above the log show one result at a time. The stats show the blanks left, **Burned Good** and **Other Discs** (void, bad and calibration discs together). **Link Model** connects a disc to an asset, and the asset then lists it under **Burn Outcomes**; **Unlink** takes that back. The log keeps the last 50 discs, and for a rewritable batch also the last burn of each disc. If you remove the last burn of a rewritable disc from the log, the burn before it counts again. A batch can have at most 10000 discs.
