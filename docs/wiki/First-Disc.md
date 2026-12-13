# Make your first disc

You will burn a small 3D knot from the built-in samples. It uses one blank disc and shows you every step you need later.

This first disc uses a ready-made disc preset instead of a calibration. It can come out a little blurry. That is normal, and [calibration](Calibration.md) fixes it.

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

1. Put a blank in the drive.
2. Open **ISOs & Burn**, find `first-disc` and press **Burn**.
3. Read the confirmation. It should say **DVD-R** and **2x**. Press **Burn DVD-R (2x)**.

At 2x a DVD takes about half an hour. Don't eject it or cancel, because that ruins the disc. Wait until the console says the job is done.

## 5. Look at it

Light is half of the result. Most "failed" first discs are only lit the wrong way.

![Seen from above, the light stands about 20 degrees to the left of the line between the disc and your nose. The picture is at the top of the disc](../assets/wiki-viewing.svg)

1. Make the room dark. Use **one small bare light**, such as a phone flashlight.
2. Put the light to your **left**, at eye height, about 20° to the side.
3. Hold the disc upright about **40 cm** away, with the data side towards you and the picture at the top. If you don't know where the top is, turn the disc slowly until the knot appears.
4. Close one eye, then the other. Tilt the disc a little until each eye sees the knot light up.
5. Open both eyes and move your head slowly from side to side. The knot turns.

## 6. What to do next

| What you see | What to do |
|---|---|
| A knot that turns as you move | It works. [Calibrate](Calibration.md) to make it sharper. |
| A knot, but blurry, bent or doubled | [Calibrate](Calibration.md). The preset doesn't fit your discs. |
| The far side looks near | Move the light to your right. If that looks correct, see [The depth is inside out](Troubleshooting.md#the-depth-is-inside-out). |
| Only rainbow streaks, or nothing | Go through [I can't see anything](Troubleshooting.md#i-cant-see-anything-on-the-disc). |

On the **Batches** tab, HoloBurn has already logged the burn as **Good**. That only means the burn finished. If the hologram is poor, change it to **Bad Holo**.
