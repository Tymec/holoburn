# Supported drives

A drive has to do two things: burn picture data to DVD-R at low speed, and give precise timing when it reads, which [calibration](Calibration.md) depends on. Calibration is the harder part: it needs clean timing.

## Verified

Calibration, burn and a visible hologram, all confirmed.

<!-- drives:verified -->

## Reported working

Someone got it working, but the report is missing a step.

<!-- drives:reported -->

## Not working

<!-- drives:broken -->

## My drive isn't listed

First check that it writes discs. On Windows, right-click Start, open **Device Manager** and look under **DVD/CD-ROM drives**. A name with DVD±RW, DVDRAM or BD-RE means the drive can write DVDs (DVD±RW means both DVD-R and DVD+R types). A name with only DVD-ROM or CD-RW means it can't.

Not being listed only means nobody has reported it. On Windows and macOS, burn one disc with a built-in preset as in [your first disc](First-Disc.md). On Linux, test it in this order, so you find a problem before you use up more discs:

1. Connect it and open **Drive & Calibrate**. The drive name and the Media ID of a blank should appear.
2. Run the [calibration wizard](Calibration.md#run-the-wizard). If **Run Timing** and **Run Geometry** finish without errors, the drive can calibrate. It does not yet show that the drive can burn a picture: a few drives burn ordinary data well but fail on pictures.
3. Burn [your first disc](First-Disc.md) with the new preset.

Calibration fails but burning works? You can still use a built-in preset, with a less sharp result. Or calibrate with a second drive, since the preset belongs to the discs.

Then please send a report, even if it failed. The **Raw Disc-Probe Output** button on **Drive & Calibrate** shows the details the form asks for.

[Send a drive report](https://github.com/Tymec/holoburn/issues/new?template=drive_report.yml)

## CD

Almost every DVD or Blu-ray burner also writes CD-R and CD-RW. The [drive setup](Calibration.md#set-up-your-drive) shows whether yours does and at which speeds. See [CD-R and CD-RW](Discs.md#cd-r-and-cd-rw).

## Blu-ray burners

HoloBurn can burn [BD-R](Blu-ray.md) with a Blu-ray burner.
