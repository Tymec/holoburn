# Zoetrope

A zoetrope is an animation that plays when the disc spins. HoloBurn places the frames of a video or GIF around the ring, like the slots of the old toy.

![The Zoetrope tab with a 16-frame runner placed around the disc](../assets/wiki-zoetrope.webp)

## Make one

1. In the **Asset Library**, choose **Import Asset > Animation** and add a `.gif`, animated `.webp`, `.mp4`, `.webm`, `.mov` or `.avi`. It also takes a ZIP of images or separate images (2 to 36 frames, ordered by file name). A picture held for longer (the same picture several times in a row) takes as many places on the ring. Transparent areas stay dark. The sample **Stop-Motion Runner (16f)** is a good first try.
2. Open **Zoetrope**, press **Pick** and choose it.
3. Set **Ring Frames**.
4. The preview draws the ring on the disc by itself. Press **Spin Preview** to watch it.
5. Choose the **Disc Preset** and press **Generate Zoetrope ISO**.

## Settings

| Setting | Start with | What it does |
|---|---|---|
| **Ring Frames** | 16 | 12 to 24 keeps each frame large enough to read. Use 36 only for very simple shapes. Up to 120 is experimental: smoother motion, but a square frame is only 4.5 mm tall at 64 and 2.4 mm at 120. More than 36 needs a video or an animated image. |
| **Disc Engine** | Tilt-Image (brightest) | **2D Disc Art** keeps more detail but is dimmer. |
| **Shading Style** | Crisp Cut | Pure black and white at half brightness. **Dithered** keeps grey tones as fine dots, **Deep Etch** lights up more of the darker greys, and **Custom** lets you set the threshold yourself. Try another one if parts of the figure disappear. |
| **Invert B&W** | Off | Turn it on when your figure is dark on a light background, so that the figure shines. |

## On a CD

A zoetrope also works on CD-R and CD-RW, with a CD preset under **Disc Preset**. On a CD the frames are drawn as flat 2D pictures, because the Tilt-Image engine needs the finer tracks of a DVD or Blu-ray disc. Expect lower contrast than on DVD-R. See [CD-R and CD-RW](Discs.md#cd-r-and-cd-rw).

## Play it

Your eye can't freeze a spinning disc by itself. You need a camera or a flashing light that catches each frame in the same spot.

- **With a phone:** spin the disc under a bare LED in a dark room and film it. The animation stands still and moves when one frame passes for each picture the camera takes.
- **With a strobe light:** set the flash to the same rhythm.

**Turn the disc counterclockwise**, as you look at the side that shows the picture (the data side). The frames are placed clockwise from the top, so this plays them in order. Turned the other way, the animation runs backwards. **Spin Preview** turns the same way.

The right speed is the camera's frame rate divided by the number of frames. With 16 frames and a 30 fps video that is just under 2 turns per second, about 112 turns per minute. A small motor, a fan hub or a flick of the finger will do. Vary the speed until the picture locks.

## Common mistakes

- **Clips that don't loop.** The last frame sits next to the first one, so a jump shows on every turn.
- **Detailed video.** Each frame is only a small wedge. Use a single figure with a strong outline.
- **A camera on automatic exposure.** Long exposure times blur the frames. Add more light or use a faster shutter.
