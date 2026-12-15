# Make your first disc

You will burn a small 3D knot from the built-in samples. It uses one blank disc and shows you every step you need later.

This first disc uses a ready-made disc preset instead of a calibration. It can come out a little blurry. That is normal, and [calibration](Calibration.md) fixes it.

> [!NOTE]
> **On Windows or macOS** HoloBurn can't reach your drive, so you can't calibrate or press **Burn** in HoloBurn. Use the built-in preset in step 2, skip **Calibrate** in step 6, and in step 4 download the ISO instead. Both are explained there.

## 1. Register your spindle

Open **Batches** and press **+ New Batch**. Type the disc name and how many blanks are in the box, then press **Create Batch**. HoloBurn gives the box a short ID. Write it on the box.

You can skip this, but it pays off later: calibration belongs to one spindle. The list starts with a batch called BATCH-1, "My discs". You can use it as it is.

## 2. Set up the hologram

1. Open **3D Hologram**.
2. Under **3D Source**, press **Pick** and choose **Sample Torus Knot**.
3. Set **Project Name** to something like `first-disc`.
4. Set **Disc Preset** to match your blank:
   - For Verbatim AZO DVD-R, choose **Verbatim DVD-R AZO (43533) (measured)**.
   - For anything else, choose **Standard 12 cm single-layer DVD**.
5. Set **Pitch** to `20`, so you look down on the knot a little.

Leave everything else alone. The defaults are good first settings: 3 views, a 6° turn step, **Dark Field** gratings, 40 cm viewing distance and **Medium** size (26 mm).

Press **LED** on the preview to see roughly how the disc will look under a small light.

![The finished setup: source, preset, pitch, and the LED preview switched on](../assets/wiki-first-disc.webp)

## 3. Build the disc image

Press **Generate Hologram ISO**. The console at the bottom shows the progress. This takes about a minute on a fast desktop and up to ten minutes on a small server.

## 4. Burn it

[Burn](Burning-and-Viewing.md#burn-a-disc) `first-disc`. The confirmation should say **DVD-R** and **2x**.

**On Windows or macOS:** open the **ISOs & Burn** tab, press **Download** (the ISO is about 4.7 GB) and [burn it with another program](Burning-and-Viewing.md#burn-on-another-computer) at 2x. Windows users can follow the [ImgBurn steps](Burning-and-Viewing.md#burn-with-imgburn-on-windows).

## 5. Look at it

Light is half of the result. Most "failed" first discs are only lit the wrong way.

Follow [View a hologram](Burning-and-Viewing.md#view-a-hologram). The knot turns as you move your head.

## 6. What to do next

| What you see | What to do |
|---|---|
| A knot that turns as you move | It works. On Linux, [calibrate](Calibration.md) to make it sharper. |
| A knot, but blurry, bent or doubled | On Linux, [calibrate](Calibration.md): the preset doesn't fit your discs. On Windows you can't calibrate, so try the other built-in preset or a different brand of disc. |
| The far side looks near | Move the light to your right. If that looks correct, see [The depth is inside out](Troubleshooting.md#the-depth-is-inside-out). |
| Only rainbow streaks, or nothing | Go through [I can't see anything](Troubleshooting.md#i-cant-see-anything-on-the-disc). |

Then [log the result](Burning-and-Viewing.md#log-the-result).
