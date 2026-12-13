# Making a disc

Import your files into the **Asset Library** first, then send them to one of the tabs below. Each tab has built-in samples, so you can try everything without files of your own.

![The Asset Library with the sample assets](../assets/studio-library.webp)

| Disc | You give it | You see |
|---|---|---|
| [3D hologram](#3d-hologram) | 3D model, splat, photo with depth, stereo pair or 2 to 7 frames | A 3D object you can look around |
| [Tilt](#tilt) | 1 to 4 images | A different picture as you tilt the disc |
| [2D art](#2d-art) | One image | A flat picture, visible from most angles |
| [Zoetrope](#zoetrope) | Video, GIF or 6 to 36 frames | An animation when the disc spins |
| [Mixtape](#mixtape) | Files plus one hologram | A hologram disc that also works as a data disc |

## 3D hologram

Good first settings: your calibrated preset, **Dark Field** gratings, 3 views, 6° turn step, 50 mm wide, 40 cm viewing distance.

**Sources**

- Models: `.obj`, `.stl`, `.glb`, `.gltf`, `.fbx`, `.ply`, `.off`, `.3mf`, or a Sketchfab `.zip`.
- Gaussian splats: `.ply` or `.splat`.
- A photo with a depth map. If you have no depth map, HoloBurn can make one with Depth Anything V2, which runs locally.
- A stereo pair, side by side or as two files.
- 2 to 7 frames taken from different angles.

**Settings that matter most**

- **Views.** Fewer views are brighter. More views give smoother movement. Use 3 to begin with, and 5 to 7 for a wide sweep.
- **Turn step.** The angle between views. 5° to 7° works well, or 3° to 5° with more views.
- **Shader.** Flat shading with strong contrast usually diffracts best.

In the Asset Library you can crop off a pedestal, level a tilted model and set which way it faces.

The 3D effect is horizontal only: it changes as you move left and right, not up and down.

## Tilt

Each image gets its own grating, so it lights up at its own angle. Four is the limit, because beyond that the angles overlap and the pictures ghost. Two or three bold, high-contrast images look best.

## 2D art

Draws one black-and-white image across the disc. Logos, line art and large type work well. Photos don't.

## Zoetrope

Frames are placed around the ring. Spin the disc under a bare LED and film it with a phone, or use a strobe light. Short loops with strong silhouettes work best, at 12 to 24 frames.

## Mixtape

Adds normal files to a hologram disc, so a computer can mount it and read them. The files take up a thin ring, at the outer rim by default, and the hologram has to stay clear of that ring. It works with a single copy of a hologram.

## Preview before you burn

Press **LED** on the disc preview to see roughly how the disc will look under a small light. It is a simulation, and the real disc will vary with the dye, the burner and the light.

## Projects

The **Projects** tab can reopen any disc with all its settings. You can also export a project as a single `.holoburn` file and import it on another machine.
