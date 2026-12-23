# Gaussian splats

A Gaussian splat is a 3D capture of a real object or place, made from photos or a video. Phone scanning apps and tools can export them. HoloBurn turns them into holograms without converting them to a mesh first.

## Make one

1. Import a `.ply` or `.splat` file with **Import Asset > Single File**. To try it without your own capture, use the sample **Ringed Planet (Gaussian Splat)**.
2. Open it in the library. Level it and crop it like any [3D model](3D-Models.md). Captures nearly always include floor and background that you want to remove.
3. Press **Load in 3D Hologram**.
4. Choose the render mode and generate the disc.

![The sample Ringed Planet in the Asset Library's model viewer](../assets/wiki-splat.webp)

## Render mode

| Mode | Use it for |
|---|---|
| **Multi-Angle Splat Frames** | The normal choice. Each view is drawn separately, so the depth is real. |
| **Center View + Splat Depth Map** | Noisy or very large captures. It draws one view and makes a relief from it. The result is smoother but flatter. The preview still shows the true 3D views and says so under it. |

Everything else works as on the [3D hologram](3D-Hologram.md) tab. The same **Views** and **Turn Step** values are a good start.

![The 3D Hologram tab with the Ringed Planet splat loaded, its render mode and the disc preview](../assets/wiki-splat-hologram.webp)

## Tips

- Crop tightly. Loose splats around the object turn into a haze that lowers the contrast.
- Capture objects against a plain, dark background.
- If a capture shows upside down, turn it by setting **Roll** to 180 in the library. Some tools save splats with the up axis pointing down, and HoloBurn does not flip them by itself.
- A `.ply` file can also be a normal mesh. HoloBurn checks which one it is when you import it.
