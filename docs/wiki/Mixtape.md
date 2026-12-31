# Mixtape

Mixtape puts normal files on a hologram disc. A computer opens it like any data disc, and the hologram is still there. Use it for an album with its cover, or a model with its own hologram.

![The Mixtape tab with five staged files and the space they take on the disc](../assets/wiki-mixtape.webp)

## How it fits

Files need real space on the disc, and the hologram can't use that space. HoloBurn puts the files in a thin ring at the outer edge and the hologram has to stay out of it. 200 MB takes a ring of about 1 mm. The default hologram size (**Medium**) leaves room for about 700 MB in the outer ring on a DVD.

## Outer ring, inner ring or both

**Data Ring Placement** picks where the files go:

- **Outer Rim**: one ring at the outer edge.
- **Inner Hub Ring**: one ring starting at the hub, for a picture that has to reach the edge.
- **Both Rings**: files in both, with the hologram between them. Whole files go to one ring or the other; a file is never cut in two. With no limits, the outer ring takes files up to half of the total and the inner ring takes the rest. The picture goes between the rings. A CD holds the files in one ring only.

A ring is only as wide as its files need. The rest of the disc is for the picture, and HoloBurn makes the picture fit by itself:

- A picture beside the hub stays whole. It moves a little, or gets smaller when moving is not enough.
- A picture over the middle of the disc gets smaller around the disc centre. An inner ring takes its middle.
- Zoetrope frames get smaller and move between the rings.

The previews show the picture as it will be on the disc, and the Mixtape switch on each design tab says what changed. Your own size stays in the form, so it comes back when you take files off. If there is too little room for any picture, the switch says so and the files are left out.

**Outer ring limit** and **Inner ring limit** are the most MB of your files a ring may take. Leave them empty for no limit. If the files don't fit, HoloBurn says how much is over and stops; it never leaves a file out. The viewing guide and playlist (a few KB) don't count.

Under the limits the tab shows how much each ring holds without touching the picture, worked out for the picture on the design tab you used last. When you pick a finished ISO to splice, it shows the same for that disc's picture.

## Middle ring

**Middle Ring** puts the files partway out, so the picture is on both sides of them. Leave **Ring starts at** empty to keep the ring centred, or type a radius in mm (20 to 60). The hint under the field says which radii your files allow. The ring still shows as a grey band. CDs and discs that also play in a DVD player cannot use it.

## Run the picture through the files (Experimental)

This switch is off by default. When it is on, the files are spread over a wider area and the picture runs between them, so it is not shrunk to make room.

- **Share of the file area used by files** (10 to 50 %, default 25 %): lower keeps the picture brighter, but the file area gets wider.
- The line under it says what your choice costs.
- If a file may show as a thin ring, HoloBurn names it.
- **With Files** above each disc preview switches between the picture with and without the files, so you can see the difference. It is an estimate, and it does not show thin rings.

It is not perfect. The picture gets fainter where the files are, and it was not tried on a real disc yet. CDs and discs that also play in a DVD player cannot use it.

## Add files to a new disc

1. Open **Mixtape** and drop in your files, or press **Pick from Asset Library**. HoloBurn sorts them into the folders Audio, Video, Images, 3D and Extras.
2. Set the **Disc Volume Label**, up to 16 characters. This is the name a computer shows. On a DVD the disc ID is added behind it, and a computer shows only the first 16 characters of the two together (see [Disc ID](Disc-ID.md)).
3. Check that **Add these files to new discs** is on. The first file you add turns it on. If you turn it off, adding more files leaves it off.
4. Go to your design. The disc preview now shows the data ring.
5. The picture makes room for the ring by itself, and the switch on the tab says what changed.
6. Generate and burn as usual.

**Add these files to new discs stays on until you turn it off.** Turn it off when you are done. **Clear All** turns it off too.

## Add music and video

Under **Add and convert**, pick one or more audio or video files and press **Convert and add**. HoloBurn makes them smaller and easier to play, then adds them to the list, one after another. A long conversion runs in the background, and you can press **Cancel**. When it is done the page says what happened, for example "Added 'Song.mp3': 9.40 MB to 3.10 MB (192 kbps)".

- **Music** becomes an MP3. **Video** becomes an MP4 (H.264 picture, AAC sound).
- **Quality** starts on **Fit the room left**. HoloBurn picks the best quality that still fits in the space the disc has left. With **Also play in a DVD player** on, the room the DVD video takes counts too. Or pick a fixed quality (128, 192 or 320 kbps for music, 1000, 2000 or 4000 kbps for video). For video you can also pick the **Picture size** (480p, 720p or 1080p). A video is never made bigger than it already is.
- If a video or a piece of music is too long to fit the space that is left, even at the lowest quality, HoloBurn says so and adds nothing. Remove some files or shorten it.
- A file that is removed from the list while a disc is waiting to be written stops that job with its name. Nothing is left out without telling you.
- **Include Playlist** (`playlist.m3u`) is on by default. When the Audio folder has two or more MP3s, the disc gets a playlist of them in name order, and the viewing guide lists the tracks. Both use the file names as the disc has them: a character a disc can't hold is replaced, and a second file with the same name gets a number. Turn it off if you don't want one.

This makes a data disc with MP3 and MP4 files. It is **not** a DVD-Video disc (see [Play it in a DVD player](#play-it-in-a-dvd-player) for that). A computer and most phones and media players play it. A stand-alone DVD player only plays it if it can read MP3 or MP4 files from a data disc, and many can't.

## Add an album

**Add an album** takes a folder with a whole album. The songs go on the disc and the cover goes into the Asset Library, so the picture on the disc can be the album cover.

1. Drop the album's folder on the card, or press **Choose Folder**. A folder on a network drive works too, because your computer opens it. On a phone that can't pick a folder, press **Choose Files** and pick the songs and the cover.
2. Pick a **Quality**. **Fit the room left** gives every song the same bitrate, the best one that fits. **Original files** puts them on the disc as they are.
3. Press **Add Album**. All songs are added together when the last one is ready. If you cancel, or a file can't be read, nothing is added.
4. Press **Use Cover in 2D Art** to make the picture. To use another picture, or a hologram, make it in its own tab as usual: the album goes on the disc with it.

The songs are numbered in album order: by the track numbers in the files, else by file name. Folders such as `CD1` and `CD2` follow each other. The cover is the picture named `cover`, `folder` or `front`, else the first picture in the folder, else the one inside the first song. If the Mixtape was empty and still has its standard volume label, it gets the album's name.

## Add a folder as it is

**Add a folder as it is** puts a whole folder on the disc without changing it: a PC game, a program or a backup. Every file keeps its name and its place, so a game that runs from any folder can usually run from the disc too.

1. Drop the folder on the card, or press **Choose Folder**. Dropping it on the box for files at the top works too.
2. The list shows it as one line with the number of files and the size. The cross removes the whole folder.

Good to know:

- If you cancel or the upload fails, nothing is added.
- An empty folder is left out, and so are `.DS_Store`, `Thumbs.db` and `desktop.ini`.
- If the disc can't hold a name (it is too long, or two names differ only in capitals), HoloBurn changes it and shows a warning with the old and the new name. A game that looks for the old name may not start.
- A game that saves into its own folder can't do that on a disc. Copy the folder to the computer first.
- A disc with **Also play in a DVD player** can't hold a folder like this.

## Which player the disc is for

**Choose the player automatically** is on by default. HoloBurn looks at your files and at the disc type, and the tab shows what it picked and why:

| Disc | Your files | What you get |
|---|---|---|
| CD | only songs | a disc for CD players |
| Single layer DVD | some music or video | a disc that also plays in a DVD player |
| 25 GB Blu-ray | exactly one film | a disc for Blu-ray players |
| Any | anything else, or it does not fit | a data disc for computers |

- To choose yourself, use the switch for that player. That turns the automatic choice off. Turn **Choose the player automatically** on again to go back.
- Each new disc gets its own choice, so the same songs can become an audio CD today and a DVD tomorrow.
- It makes a data disc when the picture runs through the files, when you add a folder as it is, with a middle ring on a DVD or Blu-ray disc, and when a DVD copy would leave less than 15 mm for the picture.
- It never picks AVCHD (HD film on a DVD), because few players read it. Turn that on yourself.
- A film that has to be converted for a Blu-ray player can take hours. The tab says so before you build.
- Files you added before this option existed keep the settings they had.
- **Clear All** turns the automatic choice on again.

An assistant can set it with the `mixtape` tool (`action=config`, `player_auto=true`), and the API with `POST /api/mixtape/staging/config`.

## Play it in a DVD player

**Not tested on a real DVD player yet.** The disc image is checked by software only. Burn a test disc and try it in your player before you rely on it, or give it to someone.

The option **Also play in a DVD player** turns the Mixtape's audio and video files into DVD-Video. Turn it on in the **Mixtape** tab. An assistant can set it with the `mixtape` tool (`action=config`, `dvd_player=true`), and the API with `POST /api/mixtape/staging/config`.

| On screen | In the API | Values | What it does |
|---|---|---|---|
| **Also play in a DVD player** | `dvd_player` | chosen automatically (default), on, off | Adds the DVD-Video part (the `VIDEO_TS` folder). |
| **TV system** | `tv` | `pal` (default), `ntsc` | Use `pal` in Europe and `ntsc` in North America and Japan. |
| **Picture shape** | `aspect` | `16:9` (default), `4:3` | The shape of the TV screen. |
| **Keep the original files too** | `keep_originals` | on (default), off | Keeps your files on the disc for computers too. Off saves their space. |

- The disc starts by itself. Songs play one after the other, each as a chapter, with its name and number on the screen. Each video is its own title.
- Names on the TV screen in Chinese, Japanese, Korean and some other scripts may show as boxes.
- It works with DVD presets only, not with CD, Blu-ray or dual layer discs. With such a preset the option cannot be turned on, and the tab says why. If it is already on, you can turn it off there; until then the Mixtape is switched off for that disc (the design tabs say why) and splicing is refused.
- The tab shows the estimated size (**DVD Video**, "about 410 MB") and names any file it cannot read. Remove that file.
- The DVD video needs much more room than MP3 files: about 4 MB per minute of music and 40 MB per minute of video. Before converting, HoloBurn uses this estimate to check the room and the picture. If the real size then does not fit, the job fails and the disc image is not changed.
- Converting takes a while, mostly for video. It needs free disk space of about twice the DVD video. You can cancel it.
- A disc image with a DVD player Mixtape cannot be spliced again. Rebuild the disc to change its files. The same goes for adding this option to an image that already has a Mixtape.

## Play it in a CD player

**Not tried on a real CD player yet.** Burn a test disc and try it in your player before you rely on it, or give it to someone.

The option **This disc plays in a CD player** turns the Mixtape's songs into the tracks of a CD. A 2D picture goes on the disc outside the songs. Turn it on in the **Mixtape** tab with a CD preset. An assistant can set it with the `mixtape` tool (`action=config`, `cd_player=true`), and the API with `POST /api/mixtape/staging/config`.

1. Pick a CD preset above the disc preview, then add your songs. They play in the order you added them.
2. Turn on **This disc plays in a CD player**. The tab shows the number of songs, the minutes, where the picture starts and the track list, with titles and artists from the files.
3. Make the disc on the **2D Art** or **Zoetrope** tab, then burn it on **ISOs & Burn**.

- Only songs can be on the disc: no other files, no folders, no viewing guide and no playlist. Ring choice and size limits have no effect.
- Longer music leaves less room for the picture. If the songs do not fit, the tab says why.
- It turns off **Also play in a DVD player**: a disc is for one kind of player.
- It needs a blank CD-R and is burned with cdrdao. The disc image can't be downloaded or burned elsewhere, and you can't add it to a finished disc image.
- Very old CD players may play loud noise after the last song.

## Play it in a Blu-ray player

**Not tried on a real Blu-ray player yet, and the disc may not play in every player.** Burn a test disc and try it in your player before you rely on it, or give it to someone. Use a BD-R: many players do not play a BD-RE.

**This disc plays in a Blu-ray player** puts one film on a 25 GB Blu-ray disc as a Blu-ray movie, and the picture on the rest of the disc. An assistant can set it with the `mixtape` tool (`action=config`, `bd_player=true`), and the API with `POST /api/mixtape/staging/config`.

1. On the **Mixtape** tab, pick a 25 GB Blu-ray preset and add one film. Choose the outer or the inner ring.
2. Turn on **This disc plays in a Blu-ray player**. The screen shows the film's length and estimated size, whether it has to be converted, and where the ring goes. After you add a big film, this can take a few minutes, because HoloBurn reads the whole file first.
3. Make the disc with any generator, then burn it on **ISOs & Burn**.

- Only one film can be on the disc: no second film, no other files, no folders, no viewing guide and no playlist. The film goes in the outer or the inner ring, not in both and not in the middle. The picture cannot run through a film either. The size limits have no effect.
- The whole 25 GB image is always built, never a compact one.
- If the film is too large, the answer says how much fits.
- Converting can take hours for a long film. It needs free disk space of about twice the film, and a new disc image needs 25 GB more. You can cancel it.
- It turns off the DVD player and CD player options: a disc is for one kind of player.
- **Add to ISO** works for a full 25 GB image without files. An image that holds a movie can't get a Mixtape afterwards: build the picture again.
- The server needs ffmpeg and tsMuxeR. If one is missing, the answer says so.

With a single layer DVD preset, the same switch makes an **AVCHD** disc instead: HD video on a normal DVD, for Blu-ray players that support AVCHD. It does **not** play in a DVD player, and it has not been tried on a real player either. A DVD holds only a short film, and the answer says so if yours does not fit. The steps and limits above are the same, with the whole DVD image in place of the 25 GB one. Dual layer presets are not supported.

## Add files to a finished disc image

You don't have to rebuild a hologram to add files. Under **Add to an Existing ISO**, pick the ISO and press **Add to ISO**. The **Mixtape** button on **ISOs & Burn** brings you to the same place.

**Update this ISO (safe copy)** changes the ISO itself. It needs free disk space equal to the ISO while it works. Turn it off to keep the original and write a second ISO.

Splicing an image that already has a Mixtape clears the old files from it first, so they cannot be read from the new disc. The space they used stays empty and does not turn back into hologram: rebuild the disc for that.

A **CD** cannot be spliced, because the engine writes a CD's filesystem together with the picture. Splicing into a CD image builds the disc again instead: the same picture, the same disc preset and the same disc ID, with the Mixtape files in the data ring. It takes a few seconds and the same free disk space. If the picture is no longer stored with the image, HoloBurn says so, and the disc has to be rebuilt from its project.

If the disc's picture would end up under the data ring, the button is turned off and a message says why. Switch **Data Ring Placement**, remove some files, or rebuild the disc with a smaller picture. Discs built with HoloBurn 1.6.0 or older didn't record the picture's size, so HoloBurn assumes the largest it could be. Rebuild one from its saved project for an exact check. 2D Art fills the whole disc, so it isn't blocked: the ring replaces the edge of the artwork.

## Disc ID

On a DVD, HoloBurn keeps the last few sectors of the disc (a short arc of the outermost track) free of files and writes a small disc ID there, as long as the disc image has nothing else in them (if it does, there is no ID and HoloBurn says so). The same ID is at the end of the volume label, for example `HOLOBURN_MIXTAPE HB-ABCDEFGH`. Windows and macOS show only the first 16 characters of that label, so the ID shows there only when your name is 4 characters or fewer. Adding a Mixtape to a finished disc image keeps the ID the image already has. A Blu-ray movie disc has an ID too, other Blu-ray discs don't. More in [Disc ID](Disc-ID.md).

## Settings

| Setting | Use this | Why |
|---|---|---|
| **Data Ring Placement** | Outer Rim | One millimetre at the rim holds 2.4 times as much as one at the hub. Use **Inner Hub Ring** if your picture has to reach the edge, or **Both Rings** to split the files. |
| **Outer / Inner ring limit (MB)** | Empty | Caps how wide a ring can get. |
| **Include Viewing Guide** | On | Adds a text file that tells people how to light the disc. |
| **Target Folder** | Auto-Sort by File Type | Choose a folder yourself if the sorting isn't what you want. |

## How much music or video fits

The data ring is a band at the rim, and a band at the rim is big: the disc holds data by area, so the outermost millimetres hold the most. How much is left depends on how far out your hologram reaches. The default 26 mm wide picture reaches about 54 mm and leaves about 700 MB. The panel's **Room Left** line shows about how many hours of MP3 still fit. Estimates for a 120 mm DVD-R (4.7 GB):

| Hologram reaches out to | Room for data | MP3, 128 kbps | MP3, 320 kbps | Video, 2 Mbps |
|---|---|---|---|---|
| 50 mm | about 1.4 GB | about 25 h | about 10 h | about 1.6 h |
| 52 mm | about 1.1 GB | about 20 h | about 8 h | about 1.2 h |
| 54 mm | about 750 MB | about 13 h | about 5 h | about 0.8 h |
| 56 mm | about 380 MB | about 7 h | about 2.6 h | about 0.4 h |
| 57 mm | about 190 MB | about 3.4 h | about 1.3 h | about 0.2 h |

Take the music from the MP3 column, since MP3 is the format that every player and computer opens. Video needs a big disc: for a whole film, a smaller hologram or a Blu-ray disc is the way. The numbers are calculated from the disc's geometry. A test disc with data up to the very rim (4 MP3 files at 57.4 mm and 120 MB of padding behind them) read back without a single error, so the table's 57 mm row holds. An earlier disc had unreadable spots at the rim (probably that one disc's edge), so keep a copy of anything important.

On a CD the same ring holds much less, because the whole disc is about 700 MB. It is enough for a few songs next to a [2D picture](Discs.md#cd-r-and-cd-rw), not for video.

## Limits

- On a data disc, macOS only reads part of a file of 4 GiB or more (Windows reads it fully). HoloBurn warns you before you build or burn such a disc.
- With several copies (**Copies Around Disc**), all copies are made to fit the same way, because they all reach equally far out.
- When no player is chosen, it is a data disc. A computer plays the files, but an old CD or DVD player won't treat it as an audio CD or a DVD film.
