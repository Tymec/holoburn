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
| DVD-RW, DVD+RW, DVD-RAM, BD-RE | Info: rewritable discs give a dimmer, lower-contrast image than write-once discs. If the disc already holds data, burning overwrites it, or fails if the burn engine cannot write over it. HoloBurn does not erase or format discs. |
| BD-R LTH | Info: untested for holograms, results may vary. |
| DVD or BD dual layer | Info: untested for holograms, results may vary. |
| BD-R formatted with spare areas | Info: the defect management can shift the picture, results may vary. |
| CD-R, CD-RW | Info: 2D pictures only (2D Art, Zoetrope and Mixtape files). Expect lower contrast than DVD-R and BD-R. See [CD-R and CD-RW](#cd-r-and-cd-rw). |

There are only two cases where HoloBurn does not start a burn: there is no disc in the drive, or the disc is a write-once disc that already holds data. HoloBurn also refuses to burn over a finished write-once disc that carries a HoloBurn disc ID. A rewritable disc that holds data is not refused: if the drive cannot write it, the burn log says why.

HoloBurn also stops when the ISO was built for another disc size than the one in the drive. This is the only refusal you can override, with **Override & Burn Anyway**. Nothing lets you burn over a write-once disc that already holds data.

The **Burner Engine** in Settings is **Automatic** by default: DVD and BD-RE burn with growisofs, BD-R and CD with xorriso. You can pick one program for DVD and BD yourself. CD always uses xorriso.

## CD-R and CD-RW

CDs are supported for 2D pictures: [2D art](2D-Art.md), [Zoetrope](Zoetrope.md) and [Mixtape](Mixtape.md) files in the CD's data ring.

**3D Hologram and Tilt are not available on CD.** The tracks of a CD are 1.6 µm apart, about twice as far as on a DVD, and that is too coarse for the 3D effect. With a CD batch active, both tabs are greyed out, marked "Not for CD", and a notice on each says why; the Test Discs tab says the same. Use a DVD-R or BD-R for those.

The steps are the same as for any other disc:

1. Set up the drive once. The [drive setup](Calibration.md#set-up-your-drive) covers CD and lists the CD speeds your drive offers.
2. Create a [batch](Batches.md) for the spindle. Its disc kind is CD.
3. [Calibrate the disc](Calibration.md#calibrate-a-cd). This measures the geometry of your CDs and saves a CD preset.
4. Build a 2D Art or Zoetrope disc with that preset.
5. Burn it. HoloBurn uses xorriso (disc-at-once, using the capacity read from the blank's ATIP) and one of the CD speeds your drive offers, up to 52x.

What to expect:

- A CD shows a flat picture: logos, line art and large shapes. There is no depth.
- The contrast is lower than on DVD-R or BD-R. CD-RW is dimmer again, like every rewritable disc. This is information only: HoloBurn never blocks a CD.
- A CD holds about 700 MB, so the image is small, and the build and the burn are short.
- The L/R eye pair on the calibration page belongs to 3D Hologram and Tilt. A CD batch has none.

HoloBurn draws CD pictures with DiscImageStudio's CD engine.

## Presets for other discs

A preset tells HoloBurn how the data spiral runs on a disc. HoloBurn includes measured presets for some discs other than Verbatim AZO DVD-R: Verbatim AZO DVD+R, Philips DVD+R, and Ritek DVD-R and DVD+R. To see them in the menus, turn on **Settings > Defaults > Show All Presets**.

Presets can describe any kind of disc. A preset file can hold DVD presets (`dvdPresets`), Blu-ray presets (`bluRayPresets`, or a flat file with `"mediaType": "bdr"`) and CD presets (`cdPresets`). HoloBurn lists all of them in **Disc Presets**. CD presets are offered for 2D Art and Zoetrope only. When you upload a preset file, HoloBurn checks it: a file with nothing usable is refused with the reason, and a file with some usable presets is saved and tells you which ones it skipped. A preset that cannot be used is never hidden: the **Disc Presets** card lists it under "These presets could not be used", with the reason.

A built-in preset is a starting point. Your own calibration is better, because spacing changes from one production batch to the next.

## Handle them well

- Touch only the edge and the hub. A fingerprint on the data side scatters light across the hologram.
- Store blanks in the dark. Sunlight damages the dye.
- Write on the label side with a soft marker.
- Label finished discs with the box ID from [Batches](Batches.md), so you know which calibration they used.
