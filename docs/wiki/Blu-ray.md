# Blu-ray

HoloBurn can build and burn holograms on 25 GB BD-R discs. The tracks on a Blu-ray disc are less than half as far apart as on a DVD, which changes how light leaves the disc.

**Blu-ray support is experimental.** If you try it, please [tell us how it went](https://github.com/Tymec/holoburn/issues/new?template=drive_report.yml).

## What you need

- A Blu-ray **burner**. A drive that only plays Blu-ray can't write.
- Single-layer **BD-R 25 GB HTL** discs. HTL discs have an inorganic recording layer. **LTH** discs use an organic dye and are untested for holograms. HoloBurn burns them too, and the drive card says that results may vary.
- More disk space. A full image is 25 GB.

## Make one

1. Open any **Create** tab and choose a **BD-R 25GB** preset. Pick the one for your disc's maker, or **BD-R 25GB HTL** if you don't know it.
2. The Blu-ray options appear. Leave the carrier and the dark field on their defaults.
3. Choose the **BD-R Output Band**.
4. Some options work on DVD only: **test tiles**, the **grating pair**, the **pattern ladder** and the **viewing distance**. A BD-R build leaves them out and says so in the job log.
5. Generate, then burn from **ISOs & Burn**. Check that the entry says **BD-R 25GB**.

![The Blu-ray options: carrier, dark field and output band](../assets/wiki-bdr-options.webp)

| Output band | Use it for |
|---|---|
| **Compact Band** | The normal choice. The image stops just past your picture. If the picture reaches the outer edge, the image is the full 25 GB anyway. |
| **Full 25 GB Disc** | Needed when [Mixtape](Mixtape.md) files go at the outer edge. HoloBurn refuses the outer ring on a smaller image, also for the test patches disc. |
| **Lab Slice** | A 64 MB test of the build and burn steps. It covers less than half a millimetre, so you can't see a picture. |

Under **Settings > Defaults**, set **Burner Engine** to **xorriso** for BD-R.

## Calibration

To measure the disc itself, choose **BD-R** under **Disc type** on the calibration card: it reads a written BD-R in the drive and saves a measured preset (see [Calibration](Calibration.md)). To learn how your BD-R discs behave, build the **Rainbow Diffraction Test Disc** on **Test Discs** with a BD-R preset. It shows seven bands with different patterns. Note which band is brightest, and choose that pattern under **Bright 1-7PP Carrier**.

## Discs with spare areas

Some programs format a BD-R before writing and reserve space for errors. That moves the data, and the picture with it. HoloBurn still burns such a disc, and the drive card says that the picture can shift. For the best result, use fresh blanks and let HoloBurn do the writing.
