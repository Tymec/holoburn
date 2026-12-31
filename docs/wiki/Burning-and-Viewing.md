# Burn and view

## Burn a disc

Everything you build ends up on the **ISOs & Burn** tab. An ISO is a complete copy of the disc, ready to burn.

![An entry on ISOs & Burn with the disc map, the views and the viewing instructions](../assets/wiki-iso-card.webp)

1. Put in a blank of the type shown next to the name: DVD-R, BD-R or CD-R.
2. Check the **Active Burn Config** bar at the top. For DVD-R it should say `growisofs`, `2x` and **Live burn**.
3. Press **Burn**. The confirmation names the disc in the drive and the speed. Confirm, for example with **Burn (2x)**. The button is greyed, with the reason next to it, while a burn cannot work (for example no drive, or a job is using it). When the burn ends, the result stays in the drive section at the top of the tab.

HoloBurn [checks the disc](Discs.md#what-holoburn-accepts) first. The type of disc never stops a burn: the drive card only shows a note about it. HoloBurn stops if there is no disc, if a write-once disc already holds data or carries a HoloBurn [disc ID](Disc-ID.md) (insert a blank one), or if the ISO was built for another kind of disc.

If you burned this image before, the confirmation shows **Burned before** with the date and the result. It is a warning, not a stop.

A CD is burned with xorriso at one of the CD speeds your drive offers. A CD that [plays in a CD player](Mixtape.md#play-it-in-a-cd-player) is burned with cdrdao and needs a blank CD-R. At 2x a DVD takes about half an hour. Wait until the console says the job is done. Don't eject, cancel or unplug the drive: a stopped burn always ruins the disc. Only one burn can be started at a time: the next one is accepted when the drive is free again.

### Burn settings

They are under **Settings > Defaults > Default Burn Settings**.

| Setting | Use this | Why |
|---|---|---|
| **Burner Engine** | Automatic | Uses growisofs for DVD and BD-RE, and xorriso for BD-R and CD. Pick the other program only if burns keep failing on your drive. |
| **Write Speed** | 2x | Slow burns make sharper marks. |
| **Eject When Finished** | On | Opens the tray after a burn that finished well, with either engine. It stays closed after a failed or cancelled burn, and after the calibration burn, because that disc is read next. This is only the default: an assistant or script can set `eject_after` for a single burn. |

The tray never moves while a burn or calibration is running: Eject and Close Tray are greyed with the name of the job. Whether your drive can open and close its tray by command is tested once, on the [Calibration](Calibration.md#set-up-your-drive) page.

### The other buttons

| Button | What it does |
|---|---|
| **Reopen** | Opens the design again with all its settings, so you can change something and rebuild. After the ISO was deleted this button is called **Rebuild**. |
| **Mixtape** | Adds normal files to this disc image. See [Mixtape](Mixtape.md). |
| **.holoburn** | Saves the design as one small file. See [Projects](Projects.md). |
| **Download** | Saves the ISO to your computer. |
| **Viewing Key & Instructions** | Opens the exact light position and viewing steps for this disc. |

Delete the images you have burned to save [disk space](Getting-Started.md#what-you-need). You can rebuild most designs from their project (Clean ISOs below only deletes those).

You can't delete an image while it is still being built, or while a copy of it with a [Mixtape](Mixtape.md) is being made. Deleting an image also deletes the copies of the pictures and models you uploaded to build it. Your Asset Library is not touched. An entry marked **Unfinished** was cut off when HoloBurn stopped. It can't be burned but takes up space, so delete it and build it again.

### Clean ISOs

**Clean ISOs** at the top of the tab does that for you. It shows how much room the ISOs take (and the **Max ISO Storage** limit from [Settings](Settings.md#build-limits)) and how much cleaning would free. After you confirm, it deletes the ISO files that were **burned** (a good burn is in the batch history) and that HoloBurn can **rebuild exactly**: the project is saved, and the library asset, the disc preset and any custom shader it used are still there. ISOs that were never burned are kept.

These are never deleted, and the open card says why:

- Test, calibration, hand-made and older ISOs, because they have no project.
- Discs with Mixtape files, and holograms from two pictures, from a separate depth map or from multi-angle frames, because the project does not keep every input.
- Discs whose asset, preset or shader you deleted.

A disc image that a job is using, or that a waiting burn request needs, is kept until that is over.

A cleaned entry stays in the list as **ISO deleted**, with its preview, disc ID and burn history. **Rebuild** opens the project; press Generate to make the ISO again. The new ISO is a new entry with a new disc ID, and the old entry stays next to it. A rebuild uses today's asset and preset, so it only matches the first build if you did not change them since.

To do this after every burn, turn on **Delete the ISO after a successful burn** in [Settings](Settings.md#build-limits).

## View a hologram

You need **one small bare light** and a dark room. Ceiling lamps, windows and lamps with a shade have no sharp edge, so they blur the picture away.

![Seen from above, the light stands about 20 degrees to the left of the line between the disc and your nose. The picture is at the top of the disc](../assets/wiki-viewing.svg)

1. Turn off every other light.
2. Put the light at eye height, about **20° to your left**. Next to your head is fine. Farther away in the same direction works too.
3. Hold the disc upright about **40 cm** away, data side towards you, picture at the top. If you don't know where the top is, turn the disc slowly until the picture appears. If you built it for another **Viewing Distance**, use that.
4. Close one eye, then the other. Tilt the disc slowly until each eye sees its own picture.
5. Open both eyes and move your head from side to side.

The 3D effect works sideways. Moving up and down changes the colours, not the angle you see the object from.

**Viewing Key & Instructions** under each ISO gives the angle worked out for that disc.

### Other kinds of disc

- **Tilt:** hold the disc so the light reflects straight back, then tip it left or right. Each picture flashes at its own angle.
- **Vertical parallax:** turn the disc a quarter turn and put the light above it. See [Vertical parallax](Vertical-Parallax.md#look-at-it).
- **2D art:** any direct light works, from most angles.
- **Zoetrope:** see [how to play it](Zoetrope.md#play-it).

### Take a photo or video

- Put the camera where your eye was, not higher or lower. The picture only goes in that direction.
- Fix the disc in place and move the light until the picture is bright on the screen.
- Lower the exposure. Cameras try to brighten a dark scene and wash out the picture.
- A video that slides slowly sideways shows the depth. A photo can't.

## Log the result

When a burn ends, HoloBurn adds the disc to the [Batches](Batches.md) log as **Good**. That only means the burn finished. If the server disk is full at that moment, the job says so, and the disc is logged as soon as there is room or at the next start. If the hologram is poor, [change it to **Bad Holo**](Batches.md#rate-your-discs). After a few discs you can see which settings work.

Each burn also gets a serial of its own, written at the rim of the disc. See [Disc ID](Disc-ID.md).

## Burn on another computer

You can build on a server without a drive and burn somewhere else. Press **Download**, then use a program that can burn an image at a speed you choose. A slow speed (2x for a DVD-R) works best.

- **Windows and macOS, from HoloBurn itself:** the optional [burn helper](Burn-Helper.md) makes the **Burn** button work with the drive of that computer. It is new and not tried on a real drive yet.
- **Windows:** the built-in **Burn disc image** (right-click the ISO) has no speed setting, so the drive picks the speed. To choose it, use [ImgBurn](https://www.imgburn.com/) (steps below).
- **macOS:** in the Terminal, `hdiutil burn disc.iso -speed 2` (use your own file name).
- **Linux:** `growisofs -dvd-compat -speed=2 -Z /dev/sr0=disc.iso` (use your own drive and file name).

Don't copy the ISO onto a disc as a file. The disc has to contain the image itself.

### Burn with ImgBurn on Windows

The ImgBurn installer offers extra programs (adware). Read each screen and decline them. Choose the custom install if you get the choice.

1. Download the ISO from the **ISOs & Burn** tab (**Download**). It is about 4.7 GB.
2. Put a blank Verbatim DVD-R in the drive.
3. Open ImgBurn and choose **Write image file to disc**.
4. Under **Source**, pick the ISO.
5. Under **Destination**, pick your drive. Set **Write Speed** to **2x**.
6. Tick **Verify** at the bottom.
7. Press the big **Write** button. Wait for the burn and the verify to finish.

Then [look at the disc](#view-a-hologram).
