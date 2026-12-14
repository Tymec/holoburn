# Supported drives

A drive has to do two things: burn DVD-R at low speed, and give precise timing when it reads, which [calibration](Calibration.md) depends on. Calibration is the harder part: it needs clean timing.

## Verified

Calibration, burn and a visible hologram, all confirmed.

<!-- drives:verified -->

## Reported working

Someone got it working, but the report is missing a step.

<!-- drives:reported -->

## Not working

<!-- drives:broken -->

## My drive isn't listed

That only means nobody has reported it yet. Test it in this order, so you find a problem before you use up more discs:

1. Connect it and open **Drive & Calibrate**. The drive name and the Media ID of a blank should appear.
2. Run the [calibration wizard](Calibration.md#run-the-wizard). If **Run Timing** and **Run Geometry** finish without errors, the drive is good.
3. Burn [your first disc](First-Disc.md) with the new preset.

Calibration fails but burning works? You can still use a built-in preset, with a less sharp result. Or calibrate with a second drive, since the preset belongs to the discs.

Then please send a report, even if it failed. The **Raw Disc-Probe Output** button on **Drive & Calibrate** shows the details the form asks for.

[Send a drive report](https://github.com/Tymec/holoburn/issues/new?template=drive_report.yml)

## Blu-ray burners

HoloBurn can burn [BD-R](Blu-ray.md) with a Blu-ray burner, but nobody has confirmed a BD-R hologram on a listed drive yet.
