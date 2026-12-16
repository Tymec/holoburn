# 2D art

This draws one black and white picture across the whole data side of the disc. It has no depth, but it shows from most angles and needs no careful setup. It suits logos, line art, collages and large type.

![The 2D Art tab with an emblem mapped over the disc](../assets/wiki-2d-art.webp)

## Make one

1. Import your image in the **Asset Library** with **Import Asset > Single File**.
2. Open **2D Art**, press **Pick** and choose it.
3. Check the preview: it shows the picture where it will be burned. The hub hides the middle.
4. To change the layout, see [Move, resize and repeat](#move-resize-and-repeat).
5. Choose the **Disc Preset** and press **Generate 2D DVD ISO**.

## Move, resize and repeat

- **Drag** the picture to move it. It moves in whole millimetres; hold Alt for finer steps.
- **Scroll** on the preview to resize it.
- **Ctrl+scroll** zooms the view, the middle button drags it and double-click goes back.
- Under **Layout** you can type the size, rotation and position. **Size** is the longer side of the picture: 116 mm reaches both edges of the disc.
- **Repeat** tiles the picture over the whole disc (**Grid**) or places copies around the hub (**Ring**). Where copies overlap, the later one covers the earlier one.
- **Reset layout** goes back to one centred picture, 116 mm wide.

## Full-disc collage

For a disc covered in characters or stickers, make one square picture with the whole collage and keep the size at 116 mm. Bold white outlines on black read best. For a repeating pattern, use one small picture with **Grid**.

## Prepare the image

- The picture keeps its shape: it is never stretched or cropped to a square. Keep the important parts between the hub and the edge.
- Transparent areas stay dark.
- Use pure black and white if you can. White areas shine, black areas stay dark.
- On DVD, a grey is cut to one of the two: from half grey up it shines. Turn on **Grey shades** to draw greys as dots too fine to see (experimental). BD-R always draws shades.
- Photos rarely work. If you try one, turn on **Grey shades** and increase the contrast a lot first.

**Invert Preview Only (not the disc) only changes the preview.** To get an inverted disc, invert the image in an image editor before you import it.

## Calibration matters here

The picture covers the whole radius, so small errors add up towards the edge. If straight lines bend into curves, [calibrate](Calibration.md), and try **Quadratic Pitch Correction** if only the outer part is off.
