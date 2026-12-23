# 3D models

Most downloaded models need a minute of preparation. Open the model in the **Asset Library** and use the panels under **Model Setup**. Changes are saved automatically and apply to every disc you make with the model.

![The same chess queen as imported, after Auto-Level Base, and with the stand cropped off by Trim Base](../assets/wiki-level-crop.webp)

## The usual order

1. **Level it.** Press **Auto-Level Base**. HoloBurn finds the bottom of the model and sets it flat.
2. **Remove the stand.** Press **Trim Base** to cut off the lowest 15%, then adjust.
3. **Choose the front.** Turn the model in the preview and press **Save View as Front**.
4. **Pick a shader.** Start with **Standard**. See [Shaders](Shaders.md).
5. Press **Load in 3D Hologram**.

![The Model Setup panels](../assets/wiki-model-setup.webp)

## Front direction and floor level

If **Auto-Level Base** gets it wrong, press **Draw Floor Line** and drag along an edge that should be level. **Yaw**, **Pitch** and **Roll** turn the model by hand, and the buttons turn it by 90 or 180 degrees. Many models arrive lying on their back, and a pitch of 90 or -90 fixes that. **Undo Level** goes back to how it was. **Reset Orientation** sets all three back to 0.

## Crop box

Turn on **Crop Box** above the preview and drag the handles, or use the sliders for each side.

- **Clip** hides what you cut away. **Ghost** shows it faintly, so you can see what you lose.
- **Front Relief** keeps only the front half. Try it for busts and wall pieces.

The original file isn't changed. **Reset** brings everything back.

## Scene objects

Some files contain several parts, such as a figure with a floor and lamps. Hide the parts you don't need. **Focus Main** keeps the main part only.

## Pose

Animated models show a **Pose / Animation** slider. Choose the moment you want on the disc.

## Mesh budget

Very detailed models are slow and need a lot of memory, and a disc can't show that much detail. **Optimize for Holo** reduces the model to 80,000 triangles. You can change that number under **Settings > Appearance > Model Optimization Budget**.

Optimizing replaces the stored file, and the original is not kept. The animation, hidden parts and cropped-away areas are removed for good, so keep your own copy of a model you want to animate. **Optimize All** skips animated models and names them, and an AI assistant cannot optimize an animated model. Built-in samples cannot be optimized. If you turn, crop or pose the model while it is being optimized, nothing is replaced and you can try again.

This replaces the stored file, so keep your original somewhere else.

## Choose a good model

- Simple, solid shapes with a clear outline work best: busts, animals, vehicles, skulls, logos.
- Thin wires, hair and lattices fall apart into dots.
- Rooms and landscapes have no clear subject. Crop to one part.
