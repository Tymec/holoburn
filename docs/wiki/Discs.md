# Discs

The disc decides how bright a hologram can be. Buy the right blanks first. It helps more than any setting.

## What to buy

**Verbatim AZO DVD-R**, 4.7 GB, 16x, 12 cm. The dye on these discs gives by far the best contrast of the discs tried so far. [Tested discs](Tested-Discs.md) lists what else has been tried.

- The box must say **AZO**. Verbatim also sells other lines with another dye.
- Buy a spindle of 25 or 50, not single discs. One [calibration](Calibration.md) then covers the whole spindle.

### Check the Media ID

Brands change their suppliers, so the box doesn't tell you everything. Put in a blank, open **Drive & Calibrate** and press **Refresh**. HoloBurn shows the drive, the type of disc and its Media ID, and says whether you can burn it. The code `MCC 03RG20` is the disc that HoloBurn was developed with. Another code can still work, but expect a different brightness.

## What HoloBurn accepts

HoloBurn burns any disc you put in the drive: DVD-R, DVD+R, DVD-RW, DVD+RW, DVD-RAM, BD-R HTL, BD-R LTH, BD-RE, dual layer and CD. The drive card only gives information about the disc. It never blocks you and never asks you to confirm the disc type.

| Disc | What the drive card says |
|---|---|
| DVD-R or DVD+R, single layer | Ready. Best results so far. |
| BD-R 25 GB HTL | Ready. See [Blu-ray](Blu-ray.md). |
| DVD-RW, DVD+RW, DVD-RAM, BD-RE | Info: rewritable discs give a dimmer, lower-contrast image than write-once discs. If the disc already holds data it may need blanking first. HoloBurn does not erase or format discs. |
| BD-R LTH | Info: untested for holograms, results may vary. |
| DVD or BD dual layer | Info: untested for holograms, results may vary. |
| BD-R formatted with spare areas | Info: the defect management can shift the picture, results may vary. |
| CD-R, CD-RW | Info: experimental, results may vary. HoloBurn burns CDs with xorriso. |

There are only two cases where HoloBurn does not start a burn: there is no disc in the drive, or the disc is a write-once disc that already holds data. HoloBurn also refuses to burn over a finished write-once disc that carries a HoloBurn disc ID. A rewritable disc that holds data is not refused: if the drive cannot write it, the burn log says why.

HoloBurn picks the burner for the disc: growisofs for DVD, xorriso for BD and CD.

## Presets for other discs

A preset tells HoloBurn how the data spiral runs on a disc. HoloBurn includes measured presets for some discs other than Verbatim AZO DVD-R: Verbatim AZO DVD+R, Philips DVD+R, and Ritek DVD-R and DVD+R. To see them in the menus, turn on **Settings > Defaults > Show All Presets**.

Presets can describe any kind of disc. A preset file can hold DVD presets (`dvdPresets`), Blu-ray presets (`bluRayPresets`, or a flat file with `"mediaType": "bdr"`) and CD presets (`cdPresets`). HoloBurn lists all of them in **Disc Presets**. CD presets are listed for information only, because HoloBurn cannot build CD discs yet. When you upload a preset file, HoloBurn checks it: a file with nothing usable is refused with the reason, and a file with some usable presets is saved and tells you which ones it skipped. A preset that cannot be used is never hidden: the **Disc Presets** card lists it under "These presets could not be used", with the reason.

A built-in preset is a starting point. Your own calibration is better, because spacing changes from one production batch to the next.

## Handle them well

- Touch only the edge and the hub. A fingerprint on the data side scatters light across the hologram.
- Store blanks in the dark. Sunlight damages the dye.
- Write on the label side with a soft marker.
- Label finished discs with the box ID from [Batches](Batches.md), so you know which calibration they used.
