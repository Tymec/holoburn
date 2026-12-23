# Photos and depth

A photo has no depth of its own. HoloBurn can estimate it: it makes a **depth map**, a grey picture where white is near and black is far. With that it moves the parts of the photo sideways to create the views for each eye.

![A photo, its depth map, and the left and right views made from them](../assets/wiki-depth.webp)

## Turn a photo into a hologram

1. Import the photo into the **Asset Library** and open it.
2. Under **Depth Map (3D Parallax)**, press **AI Depth**. The first time, HoloBurn downloads a model of about 25 MB. After that it works offline, and your photo stays on your machine.
3. Check the map. The subject should be clearly lighter than the background.
4. Press **Load in 3D Hologram**. Try the settings below, then generate.

![The depth panel with the engine menu, the AI Depth button and the tuning sliders](../assets/wiki-depth-panel.webp)

## Improve the depth map

Open **AI Depth Tuning**, change a value and press **AI Depth** again. **Reset Tuning** puts the values back.

| Slider | What it does |
|---|---|
| **Contrast** | Stretches the difference between near and far. |
| **Near Clip**, **Far Clip** | Flattens the nearest or farthest parts, for example a messy background. |
| **Smooth** | Softens the edges. Raise it if the outline looks torn. |

You can also use your own map with **Upload Custom Depth**. It must line up with the photo. When a photo already has a map, the buttons read **Replace with AI Depth** and **Replace with Upload**, and replacing a map you uploaded asks first. If it uses black for near, turn on **Black = Near (Invert)**. HoloBurn remembers this setting on the picture and uses it again when you build from that picture, also through MCP or the API unless the request says otherwise. The setting is applied once, when the disc is built: **AI Depth** does not invert its new map as well. An AI depth request through MCP or the API that asks for an inverted map turns the setting off, and removing the depth map turns it off too. 16-bit maps and photos are scaled to 8 bits, and a photo that its camera marked as rotated is turned upright first.

## Hologram settings for photos

| Setting | Start with | What it does |
|---|---|---|
| **3D Strength** | 3% | How far near and far parts move apart. 2.5 to 4.5 looks natural. Above 6, edges begin to stretch. |
| **Focus Depth** | 0.5 | Which part sits exactly on the disc surface. Lower values bring the whole scene forward. Higher values push it back. |
| **Views** | 3 | The same as for models. |

## Choose a good photo

- One subject, well separated from the background.
- Light from the side, with clear bright and dark areas.
- No glass, mirrors or fine hair around the outline.

The disc has no colour and few grey levels. If the photo doesn't work in black and white with high contrast, it won't work on a disc.

## Other ways to get depth

- **HuggingFace API** in the engine menu runs the estimate on their servers instead. Add a token under **Settings > Library & AI**. Your photo is sent to them.
- A real [stereo pair](3D-Hologram.md#stereo-pairs) beats an estimate if you can take one.
