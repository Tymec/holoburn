# Calibration

A hologram only works if each piece of data lands at the right spot on the disc. The track spacing differs slightly between batches of discs, so HoloBurn measures yours. It costs one blank disc per spindle.

You can burn a first disc with a built-in preset. Calibrate if the result is blurry or bent, or before a large full-disc design.

## Steps

Open **Drive & Calibrate** and follow the wizard:

1. **Random ISO.** Creates about 4.5 GB of random data.
2. **Burn disc.** Burns it to a blank from your spindle. Use 2x.
3. **Drive timing.** Put the burned disc back in. This takes 1 to 3 minutes and checks that the drive spins steadily.
4. **Spiral geometry.** Reads 22 points across the disc, which takes about 5 minutes.
5. **Export preset.** Put in a fresh blank and press **Refresh** so HoloBurn can read its exact size, then export. The new preset shows up in every disc preset menu.

Leave the read speeds empty unless a step fails.

**Quadratic Pitch Correction** in step 5 is worth trying if the outer edge of a full-disc design drifts out of line.

## Find your best eye pair

This applies to holograms with exactly two views. Five grating pairs are possible, and which one separates your eyes best depends on the disc and the burner.

1. Build any 2-view hologram with **Add L/R Alignment Test Tile** ticked, and burn it.
2. In a dark room, put one bare light about 20° to your left. Turn the disc so the five small tiles are at the top.
3. Close one eye at a time. The best tile shows only **L** to your left eye and only **R** to your right.
4. Save that tile as the preset default on the **Drive & Calibrate** tab.

## Test discs

The same tab can generate two test discs:

- **Optical Grating Test Disc** puts the Classic, Ladder and Ladder+Dark patterns next to each other.
- **Rainbow Diffraction Test Disc** burns 12 rings with different gratings, so you can see which ones are brightest on your discs. There is a seven-band version for BD-R.
