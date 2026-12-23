# Asset Library

The library holds your models, images and animations. You import something once and use it on as many discs as you like. The samples are read-only.

![The Asset Library with the sample assets and the model settings on the right](../assets/wiki-library.webp)

## Import something

Press **Import Asset** and choose the type.

![The import panel with its seven import types](../assets/wiki-import.webp)

| Type | Use it for |
|---|---|
| **Single File** | One model, image, GIF or video. Models can have a texture image next to them. |
| **Tilt Set (1–4)** | Images for a [tilt disc](Tilt.md). |
| **Stereo (SBS / L+R)** | A 3D photo, as one file or two. |
| **Multi-Angle (2–7)** | Pictures of the same thing from different angles. |
| **Animation** | A video, GIF or animated WebP, or a ZIP or set of images joined into a GIF, for a [zoetrope](Zoetrope.md). |
| **From URL** | A direct download link to a file, up to 250 MB. The address must be public, not on your own network. HoloBurn can't tell that a device on your network is yours when it has a public IPv6 address, so such an address is not refused. |
| **AI Generate** | New images or models from a text prompt. See [below](#generate-with-ai). |

A set that gets more images than it takes is refused. Sets with several images are ordered by filename, with numbers read as numbers (`2` comes before `10`). Photos that the camera marked as rotated are turned upright. A damaged picture or video is refused. One upload may be up to 2 GB, and a `.holoburn` project file up to 1 GB.

### File types

- **Models:** `.glb`, `.gltf`, `.obj`, `.stl`, `.fbx`, `.ply`, `.off`, or a `.zip` that contains a model and its textures. A `.zip` may hold up to 1 GB unpacked and 5000 files. Several part files (such as one `.stl` per part) are joined into one model: at most 64 parts, and HoloBurn refuses the `.zip` if it cannot read one of them. A `.glb` or `.gltf` that would need far too much memory is refused.
- **Gaussian splats:** `.ply` and `.splat`.
- **Images:** `.png`, `.jpg`, `.webp`, up to 100 megapixels each (for example 10000 x 10000 pixels).
- **Animations:** `.gif`, `.mp4`, `.webm`, `.mov`, `.avi`.

`.glb` is the safest choice for models, because the textures are inside the file.

## Use an asset

Click a card to open it. The main button loads it into the right tab, for example **Load in 3D Hologram**. Pictures have **Load in Tilt** and **Load in 2D Art** buttons as well.

A new name or tag set elsewhere (another tab, an assistant) shows up here by itself. You can also change the name and tags, and prepare the asset:

- Models: [crop, level, turn and reduce](3D-Models.md).
- Photos: [add a depth map](Photos-and-Depth.md).

**Burn Outcomes** lists the discs you burned from this asset and how they turned out.

## Saved generation profiles

Once a model has good settings, set them on the **3D Hologram** tab, then come back, keep the same model loaded there, and press **Save 3D Hologram Settings** under **Saved Generation Profiles**. Next time, one click loads the model with those settings.

## Import from Sketchfab

A small browser script adds an **Import to HoloBurn** button to Sketchfab model pages.

1. Install Tampermonkey or Violentmonkey in your browser.
2. In HoloBurn, open **Settings > Library & AI** and press **Install Userscript**.
3. Sign in to Sketchfab and open a model that allows downloads.
4. Press **Import to HoloBurn**. The model arrives with its textures, author and link.

If you use a [site password](Security.md#site-password), the script asks once for a **Script (REST)** key.

Without the script, download the model from Sketchfab and import the `.zip`. Check the licence before you share or sell a disc.

## Generate with AI

This is off by default, and it uses your own account with a provider, which may charge you.

1. Open **Settings > Library & AI** and find **AI Providers (BYOK)**.
2. Turn it on, choose a provider and enter your key. OpenAI, Gemini and Replicate make images. Meshy and Replicate make models. **Custom** connects to a server of your own, such as ComfyUI.
3. Press **Test AI Config**.
4. In the library, choose **Import Asset > AI Generate** and type a prompt. One bold subject on a dark background works best.

Images get a depth map automatically, so you can use them as a hologram straight away.

A 3D model is made by a background job. Other builds do not wait for it. At most 3 are made at the same time. Meshy and Replicate take a prompt or a reference picture; on Replicate the default model uses the picture when you give both. If you cancel it after the request went to the provider, other builds start at once, but HoloBurn keeps waiting (30 minutes at most) and still adds the model to the library, with a note that it was cancelled. The provider may charge for it. If it fails, or HoloBurn restarts first, the server log holds the task ID and link, so you can fetch the model from the provider.

While a queued or running job uses an asset, it cannot be deleted or optimized, and its depth map cannot be removed.
