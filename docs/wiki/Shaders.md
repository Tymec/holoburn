# Shaders

A shader decides how a 3D model is lit before it goes on the disc. The disc only shows bright and dark, so the shader matters more than the model's colours.

![The same torus knot drawn with all eight built-in shaders](../assets/wiki-shaders.webp)

## Which one to use

| Shader | Good for |
|---|---|
| **Standard (Smooth)** | A safe first choice for any model. |
| **Dramatic (Holo Contrast)** | Busts and statues. Deep shadows make the shape stand out. |
| **Toon (Cel + Outline)** | Characters and simple shapes. Flat tones and an outline. |
| **Unlit (Flat / No Lighting)** | Models with painted textures that already include light and shadow. |
| **X-Ray / Hologram Rim** | Glowing edges with a dark middle. |
| **Sculpt / Clay (Geometry)** | Showing the shape and ignoring the textures. |
| **Chrome / Specular** | Smooth, rounded objects with shiny highlights. |
| **Blueprint / Inked Contour** | Mechanical parts and buildings. |

Choose a shader for the model in the **Asset Library**, or for one disc under **Render Shader** on the **3D Hologram** tab. Compare them with **LED** switched on.

## Make your own

1. On the **3D Hologram** tab, press **Edit** or **New** under **Render Shader**.
2. Move the sliders. The preview changes right away. Turn on **Disc Preview** to see the result as it would look on a disc.
3. Give it a name, save it, and press **Save as Custom & Apply**. To use a preset unchanged, press **Apply to Model**.

![The Shader Library with the built-in list, live preview and sliders](../assets/wiki-shader-editor.webp)

The sliders that matter most on a disc:

- **Contrast** and **Shadow Gamma** separate bright from dark. Raise these first.
- **Rim / Edge Glow** lights the outline.
- **Cel Bands** replaces smooth shading with a few flat tones.
- **Texture Mix** at 0% ignores the model's textures.

Built-in shaders can't be changed, but you can save a copy. **Export JSON** and **Import JSON** move your shaders to another machine. A shader with a new name never replaces another one, also when the names are in a script such as Cyrillic or Japanese. A shader that comes with a `.holoburn` file never replaces a different one of yours: it is added beside it.
