# 2D art

This draws one black and white picture across the whole data side of the disc. It has no depth, but it shows from most angles and needs no careful setup. It suits logos, line art, collages and large type.

![The 2D Art tab with an emblem mapped over the disc](../assets/wiki-2d-art.webp)

## Make one

1. Import your image in the **Asset Library** with **Import Asset > Single File**.
2. Open **2D Art**, press **Pick** and choose it.
3. Check the preview: it shows the picture where it will be burned. The hub hides the middle.
4. To change the layout, see [Move, resize and repeat](#move-resize-and-repeat).
5. Choose the **Disc Preset** and press **Generate 2D Art ISO**.

## Move, resize and repeat

- **Drag** the picture to move it. It moves in whole millimetres; hold Alt for finer steps.
- **Scroll** on the preview to resize it.
- **Ctrl+scroll** zooms the view, the middle button drags it and double-click goes back.
- Under **Layout** you can type the size, rotation and position. **Size** is the longer side of the picture: 116 mm reaches both edges of a DVD. On a CD the picture area is the 115 mm data ring, so the starting size is 113.6 mm (it follows the preset).
- **Repeat** tiles the picture over the whole disc (**Grid**) or places copies around the hub (**Ring**). Where copies overlap, the later one covers the earlier one.
- **Fit to Ring** makes the picture as large as it goes between the hub and the rim, so nothing is cut off. It sets the size and position from the shape of the picture. To fill the disc with it, set **Repeat** to **Ring** with 5 copies.
- **Reset Layout** goes back to one centred picture at the starting size (116 mm on a DVD, 113.6 mm on a CD).

## Full-disc collage

For a disc covered in characters or stickers, make one square picture with the whole collage and keep the size at the starting size (116 mm on a DVD, 113.6 mm on a CD). Bold white outlines on black read best. For a repeating pattern, use one small picture with **Grid**.

## Prepare the image

- The picture keeps its shape: it is never stretched or cropped to a square. Keep the important parts between the hub and the edge.
- Transparent areas stay dark.
- Use pure black and white if you can. White areas shine, black areas stay dark.
- On DVD, a grey is cut to one of the two: from half grey up it shines. Turn on **Grey shades** to draw greys as dots too fine to see (experimental). BD-R always draws shades, so there the box is ticked and locked.
- Photos rarely work. If you try one, turn on **Grey shades** and increase the contrast a lot first.

**Invert Preview Only (not the disc) only changes the preview.** To get an inverted disc, invert the image in an image editor before you import it.

## On a CD

2D art also works on CD-R and CD-RW. Make the CD batch the active one and choose its CD preset under **Disc Preset**. The picture is flat, as on a DVD, but expect lower contrast. The form notes this under the source image: plain grey-on-dye contrast, best under one bright light, and 4 tone levels (Shades) are untested on CD. Bold black and white shapes and line art suit a CD best. The "measured" preview of a CD is approximate: it lays out the disc a little differently (16 sectors more) than the finished image. See [CD-R and CD-RW](Discs.md#cd-r-and-cd-rw).

## Calibration matters here

The picture covers the whole radius, so small errors add up towards the edge. If straight lines bend into curves, [calibrate](Calibration.md), and try **Quadratic Pitch Correction** if only the outer part is off.
