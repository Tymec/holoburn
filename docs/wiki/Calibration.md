# Calibration

A hologram only works if every piece of data lands at the right spot on the disc. The data runs in one long spiral, and the spacing of that spiral differs slightly between production batches. Calibration measures yours and saves it as a **disc preset**.

- It costs **one blank disc per spindle**.
- Plan about an hour. Most of it is the burn.
- The wizard is for DVD. For Blu-ray, see [Blu-ray](Blu-ray.md).

Calibrate before your second disc, and whenever you open a new spindle.

## Before you start

- Make the spindle the active one on the [Batches](Batches.md) tab. The finished preset is linked to it.
- Give the container your drive's `/dev/sg*` device. See [Install HoloBurn](Getting-Started.md#1-find-your-drive).
- Have two blanks from the spindle. One gets used up. The other is only read, and you can still burn it.

## Run the wizard

Open **Drive & Calibrate** and scroll to **Spindle Calibration Wizard**.

![The five calibration steps: random ISO, burn, drive timing, spiral geometry and export](../assets/wiki-calibration.webp)

1. **Generate random.iso.** Creates about 4.5 GB of random data. You only need to do this once. You can reuse the file for other spindles.
2. **Burn random.iso.** Put in a blank from the spindle. Keep the speed at **2x**.
3. **Run Timing.** Put the burned disc back in. This takes 1 to 3 minutes and checks that the drive spins steadily.
4. **Run Geometry.** Leave the same disc in. This reads 22 points across the disc and takes about 5 minutes.
5. **Export & Install Preset.**
   1. Give the preset a name you will recognise, such as `verbatim-azo-prism4`.
   2. Put in a fresh blank and press **Refresh** at the top of the tab. HoloBurn fills in **Blank Sectors**, the exact size of your discs.
   3. Press **Export & Install Preset**.

Leave the read speeds empty unless a step fails.

## Use the preset

The preset now appears in every **Disc Preset** menu, and HoloBurn picks it by itself while that spindle is the active batch. To make it the default everywhere, choose it under **Settings > Defaults > Default Disc Preset**.

Build the same hologram again with the new preset and compare the two discs. It is the quickest way to see that the calibration worked.

**Quadratic Pitch Correction** is for one problem: the middle of a large design is sharp, but the outer edge drifts. You don't need a new disc for it. Tick it and export again.

The **Disc Presets** card lists all presets. You can rename, share, back up or delete your own there, or upload a `.json` preset from someone with the same discs.

## Find your best eye pair

This step is only for holograms with **exactly two views**. Each eye gets its own pattern, and there are five pairs of patterns to choose from. Which pair separates your eyes best depends on the disc and the burner.

![The card on Drive & Calibrate where you save the best of the five tiles](../assets/wiki-eye-tiles.webp)

1. Press **Set Up Test Disc in 3D Hologram**. Pick any model. Check that **Views** is 2 and that **Add L/R Alignment Test Tile** is ticked under **Stereo & Alignment Options**.
2. Build and burn it. The disc gets five small tiles at the bottom.
3. In a dark room, put one bare light about 20° to your left. Hold the disc **upside down**, so the tiles are at the top.
4. Close one eye at a time. The best tile shows only **L** to your left eye and only **R** to your right eye.
5. Back on the card, choose the **Disc Preset** and the winning tile, then press **Save as Preset Default**.

If the tiles show **R** where you expect **L**, turn on **Swap L/R Eyes** instead of changing the pair.

## Test discs

The same tab can build two discs for experiments. You don't need them to get good holograms.

- **Optical Grating Test Disc** puts the Classic, Ladder and Ladder+Dark patterns next to each other, so you can see which one you prefer on your discs.
- **Rainbow Diffraction Test Disc** burns 12 rings with different patterns. It shows which ones are brightest on your dye, and at which angle. Use the codes on a [Tilt](Tilt.md) disc. With a BD-R preset it burns seven bands instead.

## If a step fails

See [Calibration fails](Troubleshooting.md#calibration-fails).
