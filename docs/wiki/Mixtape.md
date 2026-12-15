# Mixtape

Mixtape puts normal files on a hologram disc. A computer opens it like any data disc, and the hologram is still there. Use it for an album with its cover, or a model with its own hologram.

![The Mixtape tab with five staged files and the space they take on the disc](../assets/wiki-mixtape.webp)

## How it fits

Files need real space on the disc, and the hologram can't use that space. HoloBurn puts the files in a thin ring at the outer edge and the hologram has to stay out of it. 200 MB takes a ring of about 1 mm. The default hologram size (**Medium**) leaves room for about 700 MB in the outer ring on a DVD.

## Add files to a new disc

1. Open **Mixtape** and drop in your files, or press **Pick from Asset Library**. HoloBurn sorts them into the folders Audio, Video, Images, 3D and Extras.
2. Set the **Disc Volume Label**, up to 16 characters. This is the name a computer shows.
3. Turn on **Auto-embed Mixtape**. Adding files does not turn it on.
4. Go to your design. The disc preview now shows the data ring.
5. Make sure the picture doesn't touch the ring. If it does, HoloBurn switches the Mixtape off for that disc and tells you why. Move the picture towards the centre with a negative **Move Y**, such as `-2`, or make it smaller.
6. Generate and burn as usual.

**Auto-embed stays on for every new disc until you turn it off.** Turn it off when you are done.

## Add files to a finished disc image

You don't have to rebuild a hologram to add files. Under **Apply Mixtape to an Existing Hologram ISO**, pick the ISO and press **Splice into ISO**. The **Mixtape** button on **ISOs & Burn** brings you to the same place.

**Update this ISO (safe copy)** changes the ISO itself. It needs free disk space equal to the ISO while it works. Turn it off to keep the original and write a second ISO.

If the disc's picture would end up under the data ring, or the disc has more than one copy of a hologram, the button is turned off and a message says why. Switch **Data Ring Placement**, remove some files, or rebuild the disc with a smaller picture. Discs built with HoloBurn 1.6.0 or older didn't record the picture's size, so HoloBurn assumes the largest it could be. Rebuild one from its saved project for an exact check. 2D Art fills the whole disc, so it isn't blocked: the ring replaces the edge of the artwork.

## Disc ID

On a DVD, HoloBurn keeps the last few sectors of the disc (a short arc of the outermost track) free of files and writes a small disc ID there, as long as the disc image has nothing else in them (if it does, there is no ID and HoloBurn says so). The same ID is at the end of the volume label, for example `HOLOBURN_MIXTAPE HB-ABCDEFGH`, so a computer shows it too. Adding a Mixtape to a finished disc image keeps the ID the image already has. Blu-ray discs don't have one yet. More in [Disc ID](Disc-ID.md).

## Settings

| Setting | Use this | Why |
|---|---|---|
| **Data Ring Placement** | Outer Rim | One millimetre at the rim holds 2.4 times as much as one at the hub. Use **Inner Hub Ring** if your picture has to reach the edge. |
| **Include Hologram Viewing Guide** | On | Adds a text file that tells people how to light the disc. |
| **Target Folder** | Auto-Sort by File Type | Choose a folder yourself if the sorting isn't what you want. |

## Limits

- It only works with a single copy of the hologram. **Copies Around Disc** must be 1.
- It is a data disc. A computer plays the files, but an old CD or DVD player won't treat it as an audio CD or a DVD film.
