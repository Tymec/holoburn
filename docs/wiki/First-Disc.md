# Make your first disc

You will burn a small 3D knot from the built-in samples. You need a disc burner and one blank **DVD-R** (Verbatim AZO is best). Don't use a CD: CDs can't do 3D pictures.

This first disc uses a ready-made disc preset instead of a calibration. It can come out a little blurry. That is normal, and [calibration](Calibration.md) fixes it.

> [!NOTE]
> **On Windows or macOS** HoloBurn can't reach your drive, so you can't calibrate. Use the built-in preset in step 1, and in step 3 download the ISO and burn it with another program. The optional [burn helper](Burn-Helper.md) can burn from HoloBurn instead, but it is new and not tried on a real drive yet.

## 1. Set up the hologram

1. Open **3D Hologram**.
2. Under **3D Source**, press **Pick** and choose **Sample Torus Knot**.
3. Set **Project Name** to something like `first-disc`.
4. Set **Disc Preset** to match your blank:
   - For Verbatim AZO DVD-R, choose **Verbatim DVD-R AZO (43533) (measured)**.
   - For any other DVD (not a CD), choose **Standard 12 cm single-layer DVD**.
5. Set **Pitch** to `20`, so you look down on the knot a little.

Change only the four settings above (3D Source, Project Name, Disc Preset and Pitch). The defaults are good first settings: 3 views, a 6° turn step, **Dark Field** gratings, 40 cm viewing distance and **Medium** size (26 mm).

Press **LED** on the preview to see roughly how the disc will look under a small light.

![The finished setup: source, preset, pitch, and the LED preview switched on](../assets/wiki-first-disc.webp)

## 2. Build the disc image

Press **Generate Hologram ISO**. The console at the bottom shows the progress. This takes about a minute on a fast desktop and up to ten minutes on a small server.

## 3. Burn it

[Burn](Burning-and-Viewing.md#burn-a-disc) `first-disc`. The confirmation should say **DVD-R** and **2x**.

**On Windows or macOS:** [download the ISO and burn it with another program](Burning-and-Viewing.md#burn-on-another-computer) at 2x. Windows users can follow the [ImgBurn steps](Burning-and-Viewing.md#burn-with-imgburn-on-windows).

## 4. Look at it

Light is half of the result. Most "failed" first discs are only lit the wrong way.

Follow [View a hologram](Burning-and-Viewing.md#view-a-hologram). The knot turns as you move your head.

## 5. What to do next

| What you see | What to do |
|---|---|
| A knot that turns as you move | It works. On Linux, [calibrate](Calibration.md) to make it sharper. |
| A knot, but blurry, bent or doubled | On Linux, [calibrate](Calibration.md): the preset doesn't fit your discs. On Windows you can't calibrate, so try the other built-in preset or a different brand of disc. |
| The far side looks near | Move the light to your right. If that looks correct, see [The depth is inside out](Troubleshooting.md#the-depth-is-inside-out). |
| Only rainbow streaks, or nothing | Go through [I can't see anything](Troubleshooting.md#i-cant-see-anything-on-the-disc). |

Then [log the result](Burning-and-Viewing.md#log-the-result).

## Optional: register your discs

Calibration belongs to one spindle (one box of blanks), so it helps to keep track of them. Open **Batches**, [add a spindle](Batches.md#add-a-spindle) and write the short ID it gives you on the box. The list starts with a batch called BATCH-1, "My discs", which you can keep using, so you can skip this.
