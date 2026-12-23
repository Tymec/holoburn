# Calibration

A hologram only works if every piece of data lands at the right spot on the disc. The data runs in one long spiral, and the spacing of that spiral differs slightly between production batches. Calibration measures yours and saves it as a **disc preset**.

- It costs **one blank disc per spindle**.
- Plan about an hour. Most of it is the burn.
- The wizard is for DVD. For Blu-ray, see [Blu-ray](Blu-ray.md). For CD, see [Calibrate a CD](#calibrate-a-cd).

Calibrate before your second disc, and whenever you open a new spindle.

> [!NOTE]
> **Calibration needs a drive that HoloBurn can reach, so it works on Linux only.** On Windows and macOS the container can't see your disc drive. Skip this page there. Use the built-in preset (for Verbatim AZO DVD-R, **Verbatim DVD-R AZO (43533) (measured)**) and [burn the ISO with another program](Burning-and-Viewing.md#burn-on-another-computer). You can also load a preset made by someone with the same discs, such as one from [Tested discs](Tested-Discs.md).

## Before you start

- Make the spindle the active one on the [Batches](Batches.md) tab. The finished preset is linked to it.
- Have two blanks from the spindle. One gets used up. The other is only read, and you can still burn it.

## Set up your drive

Do this once per drive, before the wizard. On the Drive & Calibrate page the **Drive Setup** card walks through six steps. Nothing moves or burns unless you press a button.

1. **Find the drive.** **Look at the drive** reads its name and what it says it can do. Put a disc in first and it also learns that disc's type and write speeds. With no drive the card only says why: on Windows and macOS the Docker container cannot reach a drive.
2. **Tray.** **Test eject** opens the tray. A disc inside comes out with it, so HoloBurn asks first. **Test close** then shuts the tray and watches that it really closed. Some drives only close by hand: tick **This drive can't close its tray**. Until Test close works, assistants need your approval to eject.
3. **What it can write.** CD, DVD, DVD DL, DVD-RAM and BD-R: writes, reads only, cannot write, or not checked. Look again with a disc of that kind to fill in the gaps.
4. **Write speeds.** The speeds the drive lists for your discs. The burn speed menus offer these.
5. **Test burn (optional).** A burn with the laser off. It is offered on the mock drive only: on a real drive such a run may really write the disc.
6. **Done.** **Finish setup** needs the tray test and one look at the drive. **Skip setup** is always possible.

Afterwards the card shrinks to one line, and **Open setup** brings the steps back, for example after you changed the drive. Spindle Calibration says "Set up your drive first" until you finish or skip. A drive whose tray you already tested is not asked again before calibrating. Until the setup is finished or skipped, its card sits at the top of the tab. After that the Optical Drive card shows the same tray results and buttons; they are greyed while a burn or calibration runs, with the name of the job.

### The drive record

HoloBurn keeps one record per drive, not per disc. Besides the two tray results it holds what the drive is (its name and firmware), which discs it writes (CD, DVD, DVD DL, DVD-RAM, BD-R: writes, reads, no, or unknown until a disc of that kind has been in it), the write speeds it listed for each, and a note of every laser-off test burn. A **scan** fills in the first three. It only reads the drive: it never moves the tray and never burns. The kernel tells about CD, DVD and DVD-RAM at once; BD-R and DVD DL show up once such a disc has been in the drive. The setup counts as complete after the tray test and one scan. Skipping it is allowed. `drive_info` (and `GET /api/drive/setup`) says which it is.

## Run the wizard

Open **Drive & Calibrate** and scroll to **Spindle Calibration**. The five steps are **Make Image**, **Burn Disc**, **Check Timing**, **Measure Disc** and **Save Preset**. A card says when its step is running, failed or done, and what comes next. Only measurements of the active batch and the chosen disc type count.

![The five calibration steps: random ISO, burn, drive timing, spiral geometry and export](../assets/wiki-calibration.webp)

1. **Generate random.iso.** Creates about 4.5 GB of random data. You only need to do this once. You can reuse the file for other spindles.
2. **Burn random.iso.** Put in a blank from the spindle. Keep the speed at **2x**.
3. **Run Timing.** Put the burned disc back in. This takes 1 to 3 minutes and checks that the drive spins steadily.
4. **Run Geometry.** Leave the same disc in. This reads 22 points across the disc and takes about 5 minutes.
5. **Export & Install Preset.**
   1. Give the preset a name you will recognise, such as `verbatim-azo-prism4`.
   2. Put in a fresh blank and press **Refresh** at the top of the tab. HoloBurn fills in **Blank Sectors**, the exact size of your discs.
   3. Press **Export & Install Preset**.

The export uses the newest geometry run of the active batch and names it in the job log. It refuses a run that failed or that was made for another batch: run Geometry again for this disc. A measured preset belongs to one spindle, so its name in the preset lists says which batch was measured, for example `verbatim-azo-prism4 (ONYX-5)`. It never replaces a preset: measuring the same spindle again, or another one under the same name, saves a new file with `-2`, `-3` and so on. A batch renamed later keeps the old code in the preset name; you can rename the preset.

Leave the read speeds empty unless a step fails. A script or assistant that sends no read speed for a DVD uses the one in [Settings](Settings.md#defaults). The same goes for the preset name and the quadratic correction of the export.

## Calibrate a BD-R

Set **Disc type** (top right of the card) to **BD-R**. It is chosen for you from the disc in the drive. The BD-R page has three steps: **Make the BD Image**, **Burn It** and **Measure This BD-R**. The last one reads the disc that is in the drive and saves a measured BD-R preset, so a disc that already holds data needs only that step.

- The disc must hold data. A written picture disc works, and so does the burned calibration disc. A blank disc has nothing to read. A blank of a stock with a burn-verified preset (CMC MAG BA5 and CN2, Verbatim IMf and MKM 003, Ritek BR3) gets that preset, unless the batch already has a measured preset of its own: it keeps that one. Any other blank: burn the calibration disc first.
- How it measures: a Blu-ray drive reads the inner part of the disc at constant linear speed, which hides the angle. From about 37.5 mm outward it spins at a constant 2500 rpm. HoloBurn first reads that outer part at full speed, where disc-probe's angle ladder reads exact angles, as on a DVD. It fits the spiral and extends it over the whole layer. If that read gives no usable result, it tries again at 1x. When the drive reads the whole disc at constant linear speed, only the spiral's rough shape can be timed, which is not enough for a picture, so no preset is saved and the card says to measure again later. The drive picks this itself: the same disc and drive can read either way at different times, whatever is on the disc.
- Pioneer drives (BDR-UD03, BDR-UD04 and others) ship in QuietMode, which caps the spin. HoloBurn switches the drive to Performance mode before measuring (`cdvdcontrol --pio-quiet perf`). The drive keeps the setting.
- It takes about 10 minutes. Leave the disc in the drive.
- A result is accepted when the disc is a Blu-ray, the inner radius is 23 to 25 mm, the track pitch is 0.31 to 0.33 um, at least 8 mm of the disc was measured and the fit is good. If not, the card says why in plain words. When the measurement fails on a stock with a burn-verified preset, that preset is used instead, and the log says so. A batch that already has a measured preset keeps it: a failed re-measure never replaces it, and neither does a zone-timing result when the preset was measured from exact angles (a drive sometimes reads a disc only at 2x constant linear speed, and then zone timing is all it can do). Zone timing alone never saves a preset, and it never gives a batch the preset measured on another spindle: a batch without one of its own gets the stock's burn-verified preset when there is one. When the drive reports no disc or an open tray (some burners eject the disc after a burn), the calibration stops at once with that message: put the disc in, close the tray and run it again.
- The preset is saved as `bdr-<media ID>-measured` (the date when the drive does not give the media ID), shows in the preset list and is set on the active batch. There is one preset per spindle: its name says which batch was measured, for example `Measured BD-R CMCMAG/BA5 (ONYX-5)`. Another spindle of the same stock, or a second measurement of this one, does not replace it: that preset is saved as `bdr-<media ID>-measured-2`. A BD-R preset is only saved by measuring, so there is no export step.
- The preset says what was measured, for example "spiral measured from exact read angles over 39-57 mm". The radius scale assumes the standard 74.5 nm channel bit. The angles, which place the picture, do not depend on it.

Assistants use `calibrate` with `action: geo` and `media: bdr` (it is the default when a BD-R is in the drive). The same is `POST /api/calibrate/geo` with the form field `media` (`dvd`, `bdr` or `cd`).

## Calibrate a CD

Set **Disc type** to **CD-R**. It is chosen for you from the disc in the drive, and the active batch should be a CD batch. The wizard has the same five steps as for DVD, with a CD measuring image of the size of your blank:

1. **Generate random-cd.iso.** Put a blank CD-R from the spindle in the drive and press **Refresh** first: the image is the disc's capacity (read from its ATIP) less 246 sectors the disc needs to close, about 700 MB: 359,600 sectors on an 80 minute blank with an ATIP capacity of 359,846. The batch's saved capacity is replaced by what the disc in the drive reads, and HoloBurn tells you when they differ. Without a known capacity HoloBurn asks you to insert the blank and refresh.
2. **Burn Disc.** HoloBurn burns `random-cd.iso` with xorriso (growisofs cannot write CD), at the lowest speed your drive offers.
3. **Timing** and 4. **Geometry.** Both measure the burned disc in the drive. Geometry needs a disc that holds data, so it refuses a blank one. The read speed fields here are for the CD only (blank means the default, 8x); a DVD speed such as 5540 kB/s is ignored on a CD.
5. **Export.** HoloBurn saves a measured CD preset (default name `calibrated-cdr`, with the batch code after it in the preset lists, one preset per spindle) and sets it on the active batch, which is then marked calibrated. The quadratic fit is not offered for CD. When you have run Geometry for several rings, the export joins the usable runs of this batch. A run that found nothing usable is not counted.

- The preset shows in the preset list and is offered for [2D art](2D-Art.md), [Zoetrope](Zoetrope.md) and [Mixtape](Mixtape.md), the kinds of disc a CD can hold.
- There is no eye pair to find afterwards, so the left/right section is hidden for a CD batch. [Find your best eye pair](#find-your-best-eye-pair) only applies to DVD and Blu-ray discs.

See [CD-R and CD-RW](Discs.md#cd-r-and-cd-rw) for what a CD can show.

## Use the preset

The preset now appears in every **Disc Preset** menu, and HoloBurn picks it by itself while that spindle is the active batch. To make it the default everywhere, choose it under **Settings > Defaults > Default Disc Preset**.

Build the same hologram again with the new preset and compare the two discs. It is the quickest way to see that the calibration worked.

**Quadratic Pitch Correction** is for one problem: the middle of a large design is sharp, but the outer edge drifts. You don't need a new disc for it. Tick it and export again. If the fit fails, the export fails and no preset is made.

The batch is only marked calibrated when the preset is for the same kind of disc as the batch. A preset file never replaces a built-in preset, neither by its file name nor by an ID inside it, so those names are refused for uploads, renames and exports. A file already in the preset folder under such a name is ignored and listed as a problem. Also, a preset whose file is gone is not swapped for another one.

The **Disc Presets** card lists all presets. You can rename, **Use in All Batches** (or limit to the active batch), back up or delete your own there, or upload a `.json` preset from someone with the same discs, such as one from [Tested discs](Tested-Discs.md). An upload never replaces a file you already have: rename the new file, or delete the old preset first. Deleting a preset also takes it off the batches calibrated with it, the default preset and its L/R pair; the question before it says which of these apply. Saved projects that use it cannot be rebuilt until you pick another preset. Renaming one also updates the ISOs and projects made with it. A file with several presets in it is renamed or deleted as a whole.

## Find your best eye pair

This step is only for holograms with **exactly two views**, on DVD discs. A BD-R uses its own [patterns](Blu-ray.md#several-views-and-tilt-pictures) and a CD batch has no eye pair. Each eye gets its own pattern, and there are five pairs of patterns to choose from. Which pair separates your eyes best depends on the disc and the burner.

![The card on Drive & Calibrate where you save the best of the five tiles](../assets/wiki-eye-tiles.webp)

1. Press **Set Up Test Disc in 3D Hologram**. Pick any model. Check that **Views** is 2 and that **Add L/R Alignment Test Tile** is ticked under **Stereo & Alignment Options**.
2. Build and burn it. The disc gets five small tiles at the bottom.
3. In a dark room, put one bare light about 20° to your left. Hold the disc **upside down**, so the tiles are at the top.
4. Close one eye at a time. The best tile shows only **L** to your left eye and only **R** to your right eye.
5. Back on the card, choose the **Disc Preset** and the winning tile, then press **Save as Preset Default**.

If the tiles show **R** where you expect **L**, turn on **Swap L/R Eyes** instead of changing the pair.

## Test discs

The **Test Discs** tab builds four discs for experiments. You don't need them to get good holograms. Each card builds an ISO, which you burn in **ISOs & Burn**; **How to Read the Disc** on the card says what to look for.

- **Optical Grating Test Disc** puts the Classic, Ladder and Ladder+Dark patterns next to each other, so you can see which one you prefer on your discs. It is for **DVD-R only**. Its **Distance Presets** set the viewing distance.
- **Rainbow Diffraction Test Disc** burns 12 rings with different patterns, from the inside out: the codes A5, 9C, 66, CE, B9, 9A, 92 and 93, then three A5/92 mixes (alternating every 1, 2 and 4 bytes), then a random ring. It shows which ones are brightest on your dye, and at which angle. Use the codes on a [Tilt](Tilt.md) disc. With a BD-R preset it burns seven bands instead, from the inside out; note which is brightest and choose that pattern under **Bright 1-7PP Carrier**. No BD-R hologram has been confirmed.
- **Track Alignment Test** is for **DVD-R only**. It shows whether each turn of the spiral lands where it should next to the turn before. Holograms that change with both left/right and up/down tilt would need that.
- **Direction Test** is for **DVD-R only**. It shows whether a disc can change with both left/right and up/down head movement.

### Track Alignment Test

1. Use a [calibrated preset](#run-the-wizard) for your spindle. With a generic preset, a ring that fails may only mean the preset is off.
2. Build and burn it. In a dark room, hold one small light close to your head, such as a phone flashlight.
3. Look at **ring 1 first**. Tilt the disc slowly away from you, then toward you. It works even if the turns don't line up. If it shows no colour, the disc can't tell you anything about the other rings, so check your light and your angle.
4. Check rings 2 to 10 the same way. Each ring has a different piece length, from 50 down to 2.3 µm. Compare each one with the scrambled segments next to it.
5. A clear colour means the turns line up at that length. No clear colour, like the scrambled segments, means they don't. The shortest pieces are faint even on a good disc.

Write the shortest piece that still shows a clear colour in the batch's notes, in [Batches](Batches.md). A good result is needed for up/down depth, but it doesn't prove that it will work.

The same disc is available from scripts. Send `pattern=track-alignment` to `POST /api/generate/diffraction-test` (see the [REST API](REST-API.md)), or use the `pattern` option of the `calibrate` tool in [AI Assistants](AI-Assistants.md). The default is `rainbow`.

### Direction Test

1. In a dark room, lay the disc flat, label side down, with the small 1 nearest you.
2. Fix a phone torch 30 cm straight above the hole, facing down, on a stack of books or a stand. Don't hold it: moving the lamp 1 cm looks like moving your head 1.7 cm. Keep the rest of the phone out of the way.
3. Look with one eye from about 50 cm above the disc. From right above the hole, a thin ring at the rim glows. No ring means the lamp is in the wrong place.
4. Below the hole are the digits 1 to 9, like a keypad. Each shows from one head position: 2.8 cm left, middle or 2.8 cm right, and right above the hole, 3.5 cm toward you or 7 cm toward you.
5. At the right of the hole are three more digits, 1 to 3, for your head right above the hole, 3.5 cm and 7 cm toward you. They tell the three distances apart in white light. The rows of the nine digits only separate in one colour: use a green LED, green cellophane over the torch or a phone screen showing solid green.
6. Turn the disc half a turn. A cross floats in front of a square frame.

Different digits for left/right and for the three distances mean the disc changes in both directions. Write what you saw in the batch's notes. Scripts use `pattern=direction-test`.

## If a step fails

See [Calibration fails](Troubleshooting.md#calibration-fails).
