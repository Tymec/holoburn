# Discs

The disc decides how bright a hologram can be. Buy the right blanks first. It helps more than any setting.

## What to buy

**Verbatim AZO DVD-R**, 4.7 GB, 16x, 12 cm. The dye on these discs gives by far the best contrast of the discs tried so far. [Tested discs](Tested-Discs.md) lists what else has been tried.

- The box must say **AZO**. Verbatim also sells other lines with another dye.
- Buy a spindle of 25 or 50, not single discs. One [calibration](Calibration.md) then covers the whole spindle.

### Check the Media ID

Brands change their suppliers, so the box doesn't tell you everything. Put in a blank, open **Drive & Calibrate** and press **Refresh**. HoloBurn shows the drive, the type of disc and its Media ID, and says whether you can burn it. The code `MCC 03RG20` is the disc that HoloBurn was developed with. Another code can still work, but expect a different brightness.

## What HoloBurn accepts

HoloBurn checks the disc before every burn.

| Disc | Result |
|---|---|
| DVD-R or DVD+R, single layer, blank | OK |
| BD-R 25 GB HTL, blank | OK. See [Blu-ray](Blu-ray.md) |
| A disc that already has data | Warning |
| DVD-RW, DVD+RW, DVD-RAM | Warning, untested. They burn without the Override dialog, but the rewritable layer reflects less light, so the picture may look dim. |
| DVD dual layer | Blocked. The second layer runs the other way and dims the picture. |
| CD-R, CD-RW | Blocked |
| BD-R LTH, BD-RE, BD-R with several layers | Blocked |

**Override & Burn Anyway** skips the check for a blocked disc. You will most likely lose the disc.

## Presets for other discs

A preset tells HoloBurn how the data spiral runs on a disc. HoloBurn includes measured presets for some discs other than Verbatim AZO DVD-R: Verbatim AZO DVD+R, Philips DVD+R, and Ritek DVD-R and DVD+R. To see them in the menus, turn on **Settings > Defaults > Show All Presets**.

A built-in preset is a starting point. Your own calibration is better, because spacing changes from one production batch to the next.

## Handle them well

- Touch only the edge and the hub. A fingerprint on the data side scatters light across the hologram.
- Store blanks in the dark. Sunlight damages the dye.
- Write on the label side with a soft marker.
- Label finished discs with the box ID from [Batches](Batches.md), so you know which calibration they used.
