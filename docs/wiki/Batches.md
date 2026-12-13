# Batches

A batch is one spindle of blanks. Batches keep track of how many are left, which calibration fits them, and how each disc came out.

![The Batches tab with the active spindle and its disc log](../assets/wiki-batches.webp)

## Add a spindle

1. Press **+ New Batch**.
2. Fill in the name and the number of discs. Leave **Box ID** empty and HoloBurn picks a short one, such as PRISM-4.
3. Press **Create Batch**, and write the ID on the box.

The new batch becomes the active one. Choose the spindle you are using in **Select Active Batch** before you burn or calibrate.

A fresh installation already contains an example batch called AMBER-1. Ignore it, or press **Edit** and enter your own numbers.

## What happens by itself

- A finished burn is logged as **Good**, and a failed or cancelled one as **Void**. Dry runs aren't logged.
- [Calibration](Calibration.md) marks the batch as calibrated. Its preset is then chosen for new discs.

## Rate your discs

HoloBurn knows whether a burn finished. It can't know whether the hologram looks right. Look at the disc and change its result in **Disc Log & Outcomes**:

| Result | Meaning |
|---|---|
| **Good** | The hologram works. |
| **Bad Holo** | The burn finished, but the picture is blurry, dim or doubled. |
| **Void** | The burn failed. |
| **Calibration** | Used for a calibration or a test. |

Use the **+1** buttons for discs you burned somewhere else. **Link Model** connects a disc to an asset, and the asset then lists it under **Burn Outcomes**. The log keeps the last 50 discs.
