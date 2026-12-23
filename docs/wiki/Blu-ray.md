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
3. Choose the **BD-R Output Band**. With a Mixtape on the outer ring the band is locked to the full disc.
4. Some options work on DVD only: **test tiles**, the **grating pair**, the **pattern ladder**, the **viewing distance** and the **off-angle background**. The background of a BD-R is always the dark field you choose here. A BD-R build leaves them out and says so in the job log. On the **3D Hologram** tab these controls are switched off for a BD-R preset, each with a note that says why.
5. Generate, then burn from **ISOs & Burn**. Check that the entry says **BD-R 25GB**.

![The Blu-ray options: carrier, dark field and output band](../assets/wiki-bdr-options.webp)

| Output band | Use it for |
|---|---|
| **Compact Band** | The normal choice. The image stops just past your picture. If the picture reaches the outer edge, the image is the full 25 GB anyway. |
| **Full 25 GB Disc** | Needed when [Mixtape](Mixtape.md) files go at the outer edge. HoloBurn refuses the outer ring on a smaller image, also for the test patches disc. |
| **Lab Slice** | A 64 MB test of the build and burn steps. It covers less than half a millimetre, so you can't see a picture. |

Leave **Settings > Defaults > Burner Engine** on **Automatic**: it writes BD-R with xorriso and a rewritable BD-RE with growisofs.

## Several views and tilt pictures

**This is untested on a real disc.** The 3D effect needs a different angle for each view. HoloBurn has three BD-R patterns whose angles should be clearly apart, but that is only computed: nobody has checked it on a burned disc yet. A 2D picture or a tilt disc with one picture uses only one pattern, so it does not depend on this.

- A 3D hologram or tilt disc on BD-R can have **at most 3** views or pictures. HoloBurn refuses more. Use fewer, or a DVD preset.
- The views use the patterns `0x34`, `0x48 0x92` and `0x11`. **Bright 1-7PP Carrier** changes only one of them. `0x11`, `0x44` and `0x09` send light to the same angle, so a disc uses only one of these three.
- BD-R discs with several views from older versions used patterns with the same angle, so expect them to look flat and not to change when you tip them. Build a new image before you burn one again.
- If you want to be sure of the 3D effect, use a DVD-R. If you try it on a BD-R, please [tell us how it went](https://github.com/Tymec/holoburn/issues/new?template=drive_report.yml).

The numbers and a test disc are in the [BD-R carrier spec](https://github.com/Tymec/holoburn/blob/main/docs/specs/bdr-carriers.md).

## Calibration

To measure the disc itself, choose **BD-R** under **Disc type** on the calibration card: it reads a written BD-R in the drive and saves a measured preset (see [Calibration](Calibration.md)). To learn how your BD-R discs behave, build the **Rainbow Diffraction Test Disc** on **Test Discs** with a BD-R preset. It shows seven bands with different patterns. Note which band is brightest, and choose that pattern under **Bright 1-7PP Carrier**.

## Discs with spare areas

Some programs format a BD-R before writing and reserve space for errors. That moves the data, and the picture with it. HoloBurn still burns such a disc, and the drive card says that the picture can shift. For the best result, use fresh blanks and let HoloBurn do the writing.
