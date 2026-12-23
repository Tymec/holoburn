# Tilt

A tilt disc holds one to four pictures in the same place. Each one lights up when you tip the disc to its own angle. Use it for a before and after, a word that changes, or a short sequence.

![The Tilt tab with a four-picture set and its preview](../assets/wiki-tilt.webp)

Tilt needs a DVD or Blu-ray disc. With a [CD batch](Discs.md#cd-r-and-cd-rw) active the tab is greyed out, because the 1.6 µm track pitch of a CD is too coarse for the effect. A BD-R takes at most three pictures (with four, **Generate Tilt ISO** stays off), and more than one is [untested on a real disc](Blu-ray.md#several-views-and-tilt-pictures).

## Make one

1. In the **Asset Library**, press **Import Asset**, choose **Tilt Set (1–4)** and select your images. They are ordered by filename. To try it first, use the sample **Geometric Shapes (4 Angles)**.
2. Open **Tilt**, press **Pick** and choose the set. A single image works too.
3. Choose the **Disc Preset**.
4. Move the **Tilt** slider or press **Auto-Tilt** to check each picture.
5. Press **Generate Tilt ISO**.

## Settings

| Setting | Start with | What it does |
|---|---|---|
| **Shading Style** | Dithered | Keeps grey tones as fine dots. **Crisp Cut** makes everything pure black or white at half brightness. **Deep Etch** does the same but lights up more of the darker greys. |
| **Disc Placement & Coverage** | Full Disc | The pictures fill the disc. Use a smaller size if the hub cuts through something important. |
| **Width** | 116 mm | Go up to 240 mm to zoom in past the edge of the disc. |
| **Rotate** | 0° | Turns the pictures. Shift and scroll on the preview does the same. |
| **Parallax** | Horizontal | **Vertical** switches the pictures when you tip the disc towards you or away from you. See [Vertical parallax](Vertical-Parallax.md). |
| **Override Gratings** | Empty | Sets the pattern for each picture yourself, such as `92,B9,66,A5`. Only useful after a [Rainbow test disc](Calibration.md#test-discs). |

## Choose good pictures

- Two or three pictures work better than four. Each one gets only a share of the dots, so fewer pictures are brighter.
- Use bold shapes, logos and large text.
- Give all pictures the same size and the same centre.
- Make them clearly different. Similar pictures blend together while you tip the disc.

## Look at it

Use one small light in a dark room. Hold the disc so the light reflects straight into your eyes, then tip it slowly to the left or right. Picture 1 appears first, then the others as you tip further. They look best at the top and bottom of the disc.

## Common mistakes

- **Two pictures at once.** The room has more than one light, or the light is too large. Use a bare LED.
- **A large photo with soft shading.** It turns into grey noise. Increase the contrast first.
