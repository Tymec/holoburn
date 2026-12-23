# 3D hologram

This is the main kind of disc. Each of your eyes gets its own picture, so you see an object with real depth, and it turns when you move your head sideways.

![The 3D Hologram tab: disc preview and view angles in the middle, source and settings on the right](../assets/wiki-hologram.webp)

A 3D hologram needs a DVD or Blu-ray disc. With a [CD batch](Discs.md#cd-r-and-cd-rw) active the tab is greyed out, because the 1.6 µm track pitch of a CD is too coarse for the 3D effect.

## Make one

1. Under **3D Source**, press **Pick** and choose an asset. The form changes to fit what you picked.
2. Choose the **Disc Preset** for your disc.
3. Turn the object until it looks right. Drag it in the **View Angles** preview, or type **Yaw** and **Pitch**.
4. Press **Auto-Wiggle** to see the movement, then **LED** to see how it reads on a disc.
5. Press **Generate Hologram ISO**, and [burn it](Burning-and-Viewing.md).

## Good starting values

| Setting | Start with | What it does |
|---|---|---|
| **Views** | 3 | How many angles go on the disc. Fewer is brighter, more is smoother. A BD-R takes at most 3, and several views on BD-R are [untested](Blu-ray.md#several-views-and-tilt-pictures). |
| **Turn Step** | 6° | The angle between two views. More gives stronger depth. Use 3° to 5° with five or more views. |
| **Pitch** | 0° to 20° | Looks down on the object a little, which shows its shape better. |
| **Grating Optics** | Dark Field | How the dots are drawn. See below. |
| **Viewing Distance** | 40 cm | Your distance from the disc. It sets how far apart the views for your two eyes are. |
| **Disc Placement & Coverage** | Medium | Size and position. |

The line under the view settings tells you how much depth you get at your viewing distance.

## Sources

| Source | Settings you get | Read more |
|---|---|---|
| 3D model | Views, turn step, yaw, pitch, zoom, shader | [3D models](3D-Models.md) and [shaders](Shaders.md) |
| Gaussian splat | The same, plus a render mode | [Gaussian splats](Gaussian-Splats.md) |
| Photo with a depth map | Views, 3D strength, focus depth | [Photos and depth](Photos-and-Depth.md) |
| Stereo pair | Side-by-side options | [Stereo pairs](#stereo-pairs) |
| Multi-angle frames | None. Your frames are used as they are | [Multi-angle frames](#multi-angle-frames) |

**Parallax** is **Horizontal** for real 3D depth. **Vertical** changes the view when you tip the disc towards you or away from you, without depth. See [Vertical parallax](Vertical-Parallax.md).

**Render Textured Multi-Angle Frames** makes HoloBurn draw the views with the model's colours and your shader. It turns on by itself for `.fbx` models, models with a separate texture, and models you have cropped or turned. Turn it on yourself if a textured model looks flat. The frames leave the see-through parts of cut-out textures (leaf and hair cards) empty.

### Stereo pairs

Import a 3D photo with **Import Asset > Stereo (SBS / L+R)**, as one side-by-side image or as two files.

- **Half-Width Squeezed SBS:** for side-by-side images where both halves look too narrow. 3D films often use this.
- **Cross-Eyed (Right on Left):** for images with the right eye's picture on the left side.

A stereo pair has exactly two views, so it is worth [finding your best eye pair](Calibration.md#find-your-best-eye-pair) first.

### Multi-angle frames

Render or photograph the subject 2 to 7 times while the camera moves sideways in equal steps. Name the files in order from left to right, such as `frame_01.png`, `frame_02.png`, and import them with **Import Asset > Multi-Angle (2–7)**.

## Grating optics

| Card | Use it for |
|---|---|
| **Dark Field** | Almost everything. It has the darkest background and the best contrast. |
| **Balanced** | The same fine pattern with a more even sheen in the background. |
| **Classic** | Brighter, with a soft rainbow look, but the views for your two eyes overlap more. Good for plain silhouettes. |
| **Custom** | Setting the pattern, background and dot size yourself. |

On a BD-R the background is always the dark field from the [Blu-ray options](Blu-ray.md), so **Balanced**, **Classic** and the background choice are hidden.

**L/R Grating Pair Override** only affects two-view holograms. Leave it on **Auto** until you have [tested your discs](Calibration.md#find-your-best-eye-pair).

## Size, position and copies

**Small** (20 mm) is always complete. **Medium** (26 mm) is the best first choice for a centred subject, and it leaves room for [Mixtape](Mixtape.md) files in the outer ring. **Upper** and **Full Disc** fill the disc with one large picture, and the hub cuts a hole in it.

**Fit to Ring** shows the whole picture, as large as it goes between the hub and the rim, so nothing is cut off. The size follows the shape of the picture: a square one is about 31 mm wide. To fill the disc, raise **Copies**: five fit side by side around the hub. A disc has no data inside about 24 mm, so a single picture that covers the disc always loses its middle. Dragging, scrolling or typing a value turns the fit off. A picture too tall and narrow to fit (less than about half as wide as it is high on DVD) is refused: crop it, or turn Fit to Ring off. The preview shows the same message.

The size sets the width of the picture. A wide photo can go bigger than Medium: choose **Custom** and type a width, for example 50 mm. A DVD picture is 15 to 80 mm wide, and up to 116 mm with **Large** or **Whole Disc** (a BD-R: 8 to 65 mm). **Move X** goes to 40 mm and **Move Y** to 30 mm each way on a DVD (with [vertical parallax](Vertical-Parallax.md), as seen on the turned disc, the other way round). A number outside these limits is refused with a message that says the limit.

**Whole Disc** (experimental) centres the picture on the disc centre, so it covers the whole ring, up to 116 × 116 mm. The other sizes stay above the hub, so even **Full Disc** leaves the bottom of the disc empty.

- It is one picture: Copies, the tiling options and the L/R test tile are off.
- The hub and the rim cut it, like the other large sizes.
- The 3D effect is strongest at 12 and 6 o'clock. Toward 3 and 9 o'clock the tracks run up and down, so the views fade and that part looks flat. Keep the important part of the model in the upper or lower half.
- It also works for BD-R and with vertical parallax.
- It covers the [Mixtape](Mixtape.md) data ring. When Mixtape is on, the Mixtape switch on this tab is greyed out and says the widest Whole Disc picture that fits. For the inner zone no size fits, so switch the data ring to the outer zone or pick a 12 o'clock size.
- You can still move it with **Custom** or by dragging, up to 40 mm each way.

Under **Disc Tiling & Symmetry** you can repeat the picture:

- **2× Upright** puts a second copy at the bottom, the same way up.
- **2× 180°** turns the second copy, so the disc looks the same from both sides of a table.
- **Max Ring** fills the ring with copies.
- **Mirror every second copy** works with 2, 4, 6 or 8 copies. With 2 copies the disc is symmetrical from top to bottom. A mirrored copy shows its views in the reverse order, so its depth stays the right way out. Text reads backwards in it.
- **Seam Feather** blends neighbouring copies. Use 4 to 8 mm if large pictures meet at a hard edge.

## Stereo and alignment options

- **Swap L/R Eyes** fixes a picture whose depth is inside out.
- **On the Disc Surface** (3D models) picks what stays still as you tilt the disc. **Middle** puts the model half in front of the disc and half behind it. **Front** keeps the nearest part sharp on the surface, with the rest behind it.
- **Add L/R Alignment Test Tile** adds five small test tiles at 6 o'clock. You need them for [one calibration step](Calibration.md#find-your-best-eye-pair) and can leave them off afterwards.

## Common mistakes

- **Too many views.** Each view gets only a share of the dots, so seven views are much dimmer than three.
- **Too much depth.** A very large turn step makes the object jump between views. Lower it.
- **A subject that fills the whole frame.** Lower **Zoom** a little so the outline stays visible.
- **Looking for up and down movement.** The 3D effect works sideways only, unless you build a [vertical](Vertical-Parallax.md) disc.
