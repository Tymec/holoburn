# Changelog

All notable changes to HoloBurn (called HoloDisc Studio up to 1.2.1) are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Before you upgrade

- While no site password is set, HoloBurn only answers at an IP address, `localhost`, a name without a dot (`nas`), a name ending in `.local`, `.lan`, `.home.arpa`, `.internal` or `.ts.net`, and the name in `HOLOBURN_PUBLIC_URL`. If you open it at another name, set `HOLOBURN_ALLOWED_HOSTS` to that name in `docker-compose.yaml` (the refusal page says so too), or set a site password. Requests with a valid key and `/healthz` are not affected.
- Other websites can no longer show HoloBurn in a frame. For a dashboard such as Home Assistant, set `HOLOBURN_FRAME_ANCESTORS` to its address.
- Scripts without a browser that call `/api/drive/info?retry=true` or `/api/render-worker/setup` now need the header `X-HoloBurn-UI: 1`.
- Render worker: when the worker ends for any reason, the render it was doing ends too. Starting a second worker on the same port no longer deletes the files of the first one's job. Update the worker to get this.
- The Sketchfab userscript only imports after a real click on its button. Update the userscript to 1.4.2.
- The Docker Compose files limit the container log to 30 MB. If you have your own copy of the file, add the `logging` part to it.

### Added

- **A warning for very large files.** On a Mixtape data disc, macOS only reads part of a file of 4 GiB or more, while Windows reads it fully. HoloBurn now says so on the Mixtape tab, in the build log, before a burn, and in the API and assistant answers. The disc itself is unchanged.
- **Install with one command.** `curl -fsSL https://holoburn.com/install.sh | sh` on Linux and macOS, `irm https://holoburn.com/install.ps1 | iex` on Windows. It needs Docker, asks for the folder, the port, network access and the disc drive, and starts HoloBurn. Run it again to update.
- `docker-compose.drive.yaml` adds a burner to `docker-compose.nodrive.yaml`, so the same commands start HoloBurn on every system. `docker-compose.yaml` is unchanged.
- **Burn on a Windows PC or a Mac from HoloBurn (Experimental).** Docker on Windows and macOS cannot reach a disc drive. The new, optional burn helper is one file you download in Settings, Assistants & Worker, and start on the PC with the drive. **Burn** then writes the disc there, with the same questions, Burn PIN and batch log as before. It needs Python 3.9 or newer on that PC. It writes DVD-R, DVD+R, CD-R and BD-R (on a Mac, BD-R needs growisofs). It was tested with a simulated drive only (in virtual machines with Windows 11 and macOS 15, where a BD-R on the Mac was only refused, not burned), not with a real one yet.
- **HoloBurn picks the player for your files.** The new switch **Choose the player automatically** on the Mixtape tab is on by default. Songs on a CD make an audio CD, music or video on a DVD also plays in a DVD player, and one film on a Blu-ray disc plays in a Blu-ray player. Anything else becomes a data disc, and the tab says why. The switch for each player still works and overrides the choice. Files you added before this update keep their settings. The API and the assistant's `mixtape` tool call it `player_auto`.
- **The Mixtape files can sit in a middle ring.** Pick **Middle Ring** on the Mixtape tab and the files go partway out, with picture on both sides. The ring is centred, or starts at a radius you type. It still shows as a grey band. CDs and discs that also play in a DVD player cannot use it.
- **The picture can run through the files (Experimental).** Turn on **Run the picture through the files** to spread the files over a wider area with the picture between them, and set what share of that area they take. It is not perfect: the picture gets fainter where the files are, and HoloBurn warns about files that may show as thin rings. **With Files** above the disc previews shows an estimate of the difference. It was not tried on a real disc yet. Not for CDs or DVD player discs.
- **A Blu-ray disc can play your film in a Blu-ray player and still show a picture.** The new switch **This disc plays in a Blu-ray player** on the Mixtape tab takes one film, turns it into a Blu-ray movie on a full 25 GB disc, and leaves the rest of the disc to the picture. The film is copied as it is where the format allows it, otherwise it is converted. You see its size and the room left for the picture before you build, and it can also be added to a finished full-size BD-R image that has no files yet. The API and the assistant's `mixtape` tool call it `bd_player`. It needs ffmpeg and tsMuxeR. The disc may not play in every player, and a BD-R works in more players than a BD-RE. It has not been tried on a real player yet.
- **A DVD can play your HD film in a Blu-ray player and still show a picture.** With a single layer DVD preset, the same switch makes an AVCHD disc: HD video on a normal DVD for Blu-ray players that support AVCHD. It does not play in a DVD player. A DVD holds only a short film, and you are told before you build if yours is too long. It can also be added to a finished full-size DVD image that has no files yet. It has not been tried on a real player yet.
- **Blu-ray movie discs have a disc ID.** They get an ID and a serial like a DVD, and HoloBurn now looks for one on every written Blu-ray disc, so it can tell you which disc is in the drive. Other Blu-ray discs still have none.
- **A CD can play your songs in a CD player and still show a picture.** Turn on **This disc plays in a CD player** on the Mixtape tab with a CD preset. The songs become CD tracks in the order you added them, and the tab shows the minutes, the track list and where the picture starts. Make the disc with 2D Art or Zoetrope; it needs a blank CD-R and is burned with cdrdao. The same option is `cd_player` in the API and the assistant's `mixtape` tool. It has not been tried on a real CD player yet.
- **The picture makes room for your files by itself.** A Mixtape ring is only as wide as its files need, and the picture on the 3D Hologram, Tilt, 2D Art and Zoetrope tabs now gets the rest of the disc: it moves or gets smaller until it fits beside the files. Before, a picture that was too big turned the files off or stopped the build. The previews show the result, and your own size stays in the form.
- **A PC game or any other folder can go on the disc as it is.** Drop a folder on the Mixtape tab, or press Choose Folder under Add a folder as it is. Every file keeps its name and its place, so a game that runs from a folder can start from the disc. If the disc can't hold a name, the page shows the old and the new one before you build.
- **A whole album can go on the disc in one step.** Drop its folder on **Add an album** on the Mixtape tab. HoloBurn converts all songs to one bitrate that fits the disc, or keeps the original files, numbers them in album order, and puts the cover in the Asset Library for 2D Art. Over the REST API: `POST /api/mixtape/staging/album`.
- **A backup can be restored in the app.** **Restore Backup** (Settings, Data & Backup) takes a .zip made with Download Backup, shows what would change, and restores your settings, batches and presets after you confirm. It first saves the current state in the `backups` folder. Over the REST API: `POST /api/backup/restore`, which only reports unless you send `dry_run=false`.
- **Old batches can be archived.** **Archive Batch** in the batch editor takes a used-up spindle out of the batch lists. Its disc log stays, and **Restore** on the batch card brings it back. A new blank disc is never matched to an archived batch.
- **Burner Engine has a new default, Automatic.** It uses xorriso for CD and write-once BD-R, and growisofs for DVD and rewritable BD-RE. Before, BD-R used growisofs unless you changed it, which can add spare areas that shift the picture. If growisofs was your setting, it becomes Automatic once; pick it again to keep it.
- **Projects can be sorted by name.** The **Sort** menu on the Projects tab has Newest (the default) and Name.
- **A Mixtape can also play in a DVD player.** **Also play in a DVD player** on the Mixtape tab (off by default) shows the TV system, the picture shape and **Keep the original files too**, the estimated size of the DVD video and any file it cannot read; where the disc would be refused, it says why. The same options are in the API and the assistant's `mixtape` tool. `dvd_player` converts the Mixtape's audio and video files to DVD-Video (`tv` `pal` or `ntsc`, `aspect` `16:9` or `4:3`) and writes it in the data ring with a file system players read; `keep_originals` (on) keeps the files for computers too. DVD presets only. Needs `dvdauthor` (now in the image). **Not tested on a real DVD player yet.**
- **Mixtape can use both rings, with a size limit for each.** **Data Ring Placement** has a third choice, **Both Rings**: whole files are split between the outer rim and the hub and the picture sits between them (not for CDs). **Outer ring limit** and **Inner ring limit** (`outer_max_mb`, `inner_max_mb`, also in the assistant's `mixtape` and `output` tools) cap a ring; files that do not fit are refused, never left out. The tab shows how much each ring holds beside the picture.
- **Drive Setup for a new drive.** A six-step card on Drive & Calibrate replaces "Test your drive": find the drive, test the tray, see which discs it writes and at what speeds, and finish or skip. The burn speed menus offer the speeds it found, and calibration asks for it first (you can skip). A laser-off test burn is offered on the mock drive only. Mock scenarios `wizard-*` start it in each case.
- **Fit to Ring.** A new size on the 3D Hologram tab, and a button under Layout on 2D Art, makes the picture as large as it goes between the hub and the rim, so the hub no longer cuts out the middle. It follows the shape of the picture, works on every disc type and with vertical parallax, and with five copies it fills the disc. Assistants use `fit_ring` on `generate_hologram` and `generate_art2d`.
- **A setting to skip the approval for rewritable discs.** **Ask Before Burning a Rewritable Disc** (Settings, `rw_burn_approval`: Always ask, the default, or Never). With Never, a burn onto a rewritable disc (CD-RW, DVD-RW, DVD+RW, BD-RE) starts at once, in the app and from an assistant's `burn_iso` (its dry run says `approval_required: false`), with no confirmation. Write-once discs are always asked, and a Burn PIN is always asked. Assistants can read the setting but not change it.
- **BD-R and BD-RE calibration measures the disc's spiral from exact angles.** A Blu-ray drive reads the inner part of a disc at constant linear speed and the outer part (from about 37.5 mm) at a constant 2500 rpm. The first read now covers the outer part at full speed with disc-probe's angle ladder (`--ref-lba` at its inner end), which gives the spiral itself rather than only its shape. A drive that reads the whole disc at constant linear speed (the drive picks this itself, whatever is on the disc) gives only zone timing, which saves no preset: a preset from it drew rings instead of the picture. The calibration stops and says to measure again later. A Pioneer drive is switched out of QuietMode first (`cdvdcontrol --pio-quiet perf`; qpxtool is now in the image). A written disc of a stock with a burn-verified preset is measured too, and that preset is used only when the measurement fails or the disc is blank, and never replaces a batch's own measured preset. An open tray or a missing disc stops the calibration at once, in plain words, with no retry. A zone-timing result never replaces a preset measured from exact angles.
- **Batches are write-once or rewritable, and every disc has an ID.** A batch is set from the disc in the drive (BD-RE, DVD+RW, DVD-RW, CD-RW and DVD-RAM are rewritable) and can be changed in the batch editor; the card says "Rewritable". A write-once batch numbers its burns (`ONYX-5·1`, `ONYX-5·2`). A rewritable batch has fixed discs `ONYX-5·1` to `ONYX-5·N`, each with its own disc ID, listed with what it holds now. A burn onto a rewritable batch asks "Which disc is this?" (a disc HoloBurn recognises by its ID is selected for you; otherwise a never-used disc), and burning a disc again replaces its content and uses no new blank. The assistant's `burn_iso` takes `disc`, and `lookup` lists a batch's discs. Existing batches are migrated.
- **A Mixtape can be added to a CD image that is already built.** `apply-mixtape` (and the assistant's `output` `apply_mixtape`) used to answer 409 "Build the disc again" for a CD. It now builds the same picture again with the files in the data folder (same preset, 16-sector disc ID reserve, capacity and data-ring checks; an in-place rebuild keeps the disc ID and replaces the ISO only when the new image is finished). A CD output keeps its disc picture in `cd-source/` for this; an older one falls back to the picture left in the upload folder, else the 409 says it cannot.
- **CD-R and CD-RW work for 2D pictures.** A batch's disc kind can now be DVD, BD-R or CD (a **Disc Kind** switch on the batch forms, and a new spindle with a blank CD-R is offered as a CD batch). The built-in CD presets (`cd-80`, `cd-74`, Ritek Medical Aqua, Verbatim AZO) are usable and are listed for 2D Art, Zoetrope and Mixtape. The blank's capacity comes from its ATIP, and the burn is disc-at-once with xorriso (the assistant's `burn_iso` takes CD speeds up to 52x, like the app). The drive setup covers CD, and the calibration wizard measures a CD's geometry with `random-cd.iso` and saves a measured CD preset. 3D Hologram, Tilt and the test discs are refused for a CD (greyed out, "Not for CD", with a notice giving the reason: the 1.6 µm track pitch is too coarse for the 3D effect; the server answers 400).
- **Tested discs can list a CD and a disc that is not burned yet.** `docs/discs.toml` takes the types CD-R and CD-RW and `hologram = "untested"` (then `vs_azo` is left out). The page gets a "Not burned yet" group, and a CD's result is worded as a 2D picture. First entry: Verbatim Extra Protection CD-R.
- **A batch can be renamed.** `POST /api/batch` (and the assistant's `batch` update) takes `code`: a new batch code for the active batch, or a random word code like `AMBER-1` when it is `RANDOM`. A code already in use is refused (409). Presets that point at the batch follow the rename.

### Fixed

- **The depth model is checked before it is used.** HoloBurn now downloads one fixed version of the model and refuses a file whose checksum does not match. A model you already have is kept.
- Adding the first file to an empty Mixtape now turns the Mixtape on, so the files really go on the next disc. If you switch it off, it stays off.
- 3D holograms and tilt discs on BD-R now use a different pattern angle for each view. Before, the first three views shared one angle, so the two eyes could not get different views. The angles are computed and **untested on a real disc**; the app says so where you choose them. BD-R discs with one view and 2D pictures are unchanged.
- A BD-R hologram or tilt disc can have at most 3 views or pictures. More are refused with a message, also for old projects and scripts. Use fewer, or a DVD preset.
- A BD-R hologram always uses the dark field chosen in its Blu-ray options as background, whatever the off-angle background setting says. That choice is now hidden for BD-R presets; scripts that send it get a note in the job log.
- The BD-R carrier names and periods in the app were partly wrong ("Pure 8T", "distinct carriers").
- "Override & Burn Anyway" is now offered only when the ISO was built for another disc size than the one in the drive. A write-once disc that already holds data or was already burned is refused, also with an override. Rewritable discs work as before. An override now checks the disc too, so it needs a drive that answers and is not busy.
- A script or the command line with a REST key can no longer cancel a burn that is writing a disc. Cancel it in HoloBurn.
- Holograms built over the REST API, the command line or by an assistant now follow your Settings (pattern, background, detail, distance, views, turn step, disc coverage and test tile) for anything they leave out. With the factory settings this means no test tile.
- The same callers get a seam feather of 4 mm by default, like the web page.
- Calibration started without a read speed, preset name or quadratic choice by those callers now uses the saved calibration settings (DVD only; a CD keeps its own defaults).
- Building a saved project again keeps the values it was saved with.
- Cancelling an AI 3D job no longer throws the paid model away. If the request had already gone to the provider, HoloBurn keeps waiting in the background (other builds start at once) and adds the model to the library, with a note that the job was cancelled. The server log holds the task ID and link in case it fails or HoloBurn restarts.
- A measured DVD, CD or BD-R preset now says in its name which batch (spindle) was measured, for example "Measured BD-R CMCMAG/BA5 (ONYX-5)". Presets you already have are not changed.
- Zoetrope **Spin Preview** now plays the frames in order. Turn a real disc counterclockwise, seen from the data side.
- The Mixtape help says that Windows and macOS show only the first 16 characters of the volume label: your name stays, and the disc ID is usually cut off there.
- The backup guide now keeps your projects and records (only the .iso files are left out), and has Windows and macOS commands.
- Several wrong statements in the guides are fixed (discs, settings, batches, 2D art, security, assistants, render worker).
- The render worker keeps its cache in a folder it owns, and says that CD images are built on the server.
- The command line reports a redirecting address as an error, and shows a clear message when a download cannot be written.
- Version tags with a hyphen are published as pre-releases.
- Saving settings no longer returns the render worker token in full.
- A key can no longer make HoloBurn try a drive that stopped answering again, and its refused calls show in Activity.
- A blank disc of the wrong type no longer counts the active batch as being in the drive.
- An ISO cannot be downloaded while it is being burned.
- A disc ID lookup no longer counts old burns of a different image that had the same file name.
- Preset files with two dots in the name can be renamed and deleted.
- Refused builds no longer leave upload files behind, and a cancelled queued Mixtape conversion cleans up after itself.
- Smaller fixes: long project name suggestions, deleting a profile that is gone, very large seam feather values, imported tags, job status on slow connections.
- Assistants: ISO clean-ups you confirm show in Activity, and the calibration prompt names the right test image for CD and BD-R.
- Web app: library messages now appear, failed saves and failed Mixtape file changes are shown, a deleted asset is cleared from the Create tabs, the calibration "Ready" line follows the disc type, loading a profile updates the reset buttons, and "New token saved" only shows when it was saved.
- Web app: the Mixtape ring room allows for the DVD player space, "Convert and add" is no longer a second highlighted button, folder counts are easier to read.
- An uploaded preset file can no longer change the shape of a built-in preset through the IDs inside it.
- A preset whose file was deleted is reported as missing instead of being swapped for another one.
- Exporting a calibrated preset refuses a geometry run that failed or belongs to another batch, and names the run it uses in the job log. A failed CD ring, or an unclear BD-R result, is no longer used.
- A batch is only marked calibrated with a preset for its own kind of disc. A failed quadratic correction now fails the export. Export is refused for BD-R, whose preset is saved by measuring.
- A new measurement never replaces a saved preset: it gets a new name ending in -2, -3 and so on.
- Uploaded presets with several entries, and CD and BD-R entries, can be shared, renamed and deleted again.
- Renaming a preset also updates the ISOs and projects made with it, and a failed rename changes nothing.
- Download Backup shows an error when the backup cannot be made, instead of sending an older or broken zip.
- **The zoetrope preview shows Invert and Threshold as the disc gets them.** Inverting no longer lights the whole ring. Changing either one draws the preview again.
- **A slow preview no longer replaces a newer pick or comes back after you cleared it** (3D Hologram, Tilt, 2D Art, Zoetrope).
- **The 2D Art preview on CD presets shows the picture at its real size.** It was drawn 4% too small.
- **Swap L/R Eyes now shows in the 3D hologram preview.**
- **A Gaussian splat in "Center View + Depth Map" mode**: the preview says that it shows true 3D views while the burn is a flatter relief, and no longer shifts the picture for "On the Disc Surface".
- **Large models and splats are no longer cut off or drawn too big in the disc preview.**
- **The 3D previews come back after the graphics card resets** instead of staying blank until a reload.
- **Fit to Ring: the preview says so when a picture is too tall and narrow to fit**, with the same message as Generate.
- **Escape on a question (such as "Delete Shader?") closes only the question.**
- **Auto-Wiggle stops repainting while the preview is out of sight.**
- Opening or regenerating a saved project makes the same disc again: every picture (both eyes, depth map, all tilt pictures), the depth view count, the shader, the AUTO grating pair, the BD-R and splat options and the zoetrope sample are kept.
- Opening a project now loads its library asset properly, and a missing asset is said so instead of leaving the last one selected.
- An imported project is never treated as an automatic one that a later build may overwrite.
- Importing a .holoburn file brings back its custom shader, without replacing a different one of yours.
- Custom shaders with names in Cyrillic, Japanese and other scripts no longer replace each other.
- Assistants: regenerating a saved project applies the changes they ask for, or says which it cannot. Updating a project's settings keeps the other settings.
- Assistants: settings and asset fields that were not taken are now reported, view, copy, seam and frame limits are the real ones, and a damaged or data: URL upload is handled properly.
- AI generation tries again after a failed status check or download instead of losing a paid job, and the log names the task and result link.
- Cancelling an AI 3D job stops waiting for the provider, so other builds start at once.
- At most 3 AI 3D models are made at the same time. A cancelled one counts until its provider answers.
- Older hologram projects with a size or place outside today's limits open and build again: the value goes to the limit, which gives the same disc as before.
- When a field in a closed section stops Generate, that section now opens and shows the message.
- A script that sends only a hologram's width or "large" no longer gets the place of the default size from Settings.
- **Other websites can't change anything in HoloBurn.** A web page you visit could make your browser send commands to a HoloBurn without a site password. HoloBurn now refuses these. Scripts and curl work as before. If your own page answers "refused" behind a reverse proxy, let the proxy pass on the `Host` header or set `HOLOBURN_PUBLIC_URL`.
- **Sketchfab script 1.4.1.** It tells HoloBurn that the import comes from the script. Older versions keep working in most browsers, but updating is best.
- **Library files stay in the library.** A prepared `.holoburn` file could make HoloBurn read, export or delete files outside its library item. Such files are now refused, and so are paths like this in existing items.
- **Limits for `.zip` models and `.holoburn` files.** They may hold up to 1 GB unpacked and 5000 files, so a prepared file can't fill your disk. A damaged file gets a clear message, and nothing is left behind.
- **A damaged settings file is kept.** If `settings.json` can't be read, HoloBurn keeps a copy named `settings.damaged-<time>.json` and tells you, instead of silently replacing it with the default settings. If it can't make the copy, it saves nothing. The list that links presets to batches is kept the same way.
- **Key changes that can't be saved are taken back.** If the disk was full, a revoked key could work again after a restart. Now you get an error and nothing changes.
- **Revoking a key also denies its burn requests.** The same happens when you set the key to Read Only.
- **The Activity log names the key you changed.** A broken web address no longer puts a password or token in the log.
- **A new password or PIN also resets the known browsers.** Browsers that knew the old one no longer get their own count of wrong attempts.
- **Presets with an infinite number are refused.** One such file could break the whole preset list.
- **The mock drive only uses its own data folder.** It starts only with an empty folder or one it marked itself, so it can't wipe real data.
- Adding a Mixtape to a CD can no longer write over one of your own files, for example when two files have the same name or one is called HOLOGRAM-GUIDE.txt. The second one now gets a number.
- A Mixtape file that is removed while its disc is waiting to be written now stops the job with the file's name, instead of being left out.
- Changes made to the Mixtape while files upload are kept, a failed upload leaves no files behind, and a failed save no longer empties the list.
- "Target Folder" now also works for converted files.
- "Fit the room left" now counts the room the DVD video takes when "Also play in a DVD player" is on. Music that can't fit, even at the lowest quality, is refused.
- The playlist and track list use the file names as they are on the disc.
- A Blu-ray image smaller than a full disc now refuses a Mixtape in the outer ring, where the files would have landed in the picture.
- Mixtape rings on Blu-ray presets, `file:` presets and measured DVD presets now use that preset's own disc size.
- A Mixtape turned off for one form because of a conflict comes back on when the conflict is gone.
- The Mixtape rings follow the disc preset of the form you are on, also after opening a project.
- The "Add Mixtape" confirmation shows the rings and size of the image you picked.
- **A delete or an edit in the Asset Library stays on the asset you started it on.** Switching to another asset while a dialog is open or something is still loading no longer moves the change, the preview or the selection to the wrong one, and a name or tags you typed are kept while you look elsewhere.
- **Optimize All says which models it could not optimize.**
- **The job console recovers from a lost connection.** It connects again, and says so when the job is gone, instead of looping. Cancel stops the job the question was about, even if another one has started meanwhile.
- **The drive card no longer keeps old details** when the drive is busy, empty or not answering.
- **Long project names no longer stall a build.** Project name fields take at most 64 characters.
- **Settings saves only what you change.** An older tab or a theme click no longer puts old values back over newer ones, and Settings reads the current values when you open it.
- **API keys and text settings can be emptied** to remove them.
- **Batch Edit saves only the fields you changed, on the batch you opened it for.** The +1 buttons count on the batch on screen. `POST /api/batch` takes `batch_id`.
- **The rewritable burn dialog reads the drive again before it picks a disc,** and a disc you do not change is left for HoloBurn to recognise in the drive.
- **A default preset from another batch stays listed in Settings** instead of turning into the first preset.
- **Clicking a Tags label no longer removes the first tag,** and clicking a number field's name selects the field.
- **The Delete Shader question shows above the Shader Library.**
- **Upload .json and Upload Custom Depth work from the keyboard,** sliders and file fields have names for screen readers, and closing a dialog puts the focus back where it was.
- **The new disc button in Projects says "New 2D Art" for a CD.**
- Changes to a library item (name, tags, orientation) are no longer lost when its thumbnail, depth map or Optimize is still running, and a deleted item no longer comes back.
- A full disk or a crash while saving can no longer leave a library item with a broken settings file.
- Optimize for Holo no longer deletes the model before the new one is saved. If you turn, crop or pose the model while it is being optimized, nothing is replaced.
- 16-bit PNG pictures and depth maps are no longer drawn mostly white.
- Photos marked as rotated by the camera are turned upright in depth holograms, AI depth maps, sets, animations, zoetrope frames and thumbnails.
- Frames are ordered by the numbers in their names: 2 comes before 10.
- Zoetrope frames keep transparent areas dark.
- Uploaded frames with similar names no longer overwrite each other.
- Damaged pictures and videos are refused on import.
- Importing a model, creating a set or animation, building a zoetrope and exporting a DVD calibration no longer freeze the rest of the app.
- Changing the depth engine now runs that engine instead of returning the other engine's saved result.
- A picture's "Black = Near" setting is now used when building from it through MCP or the API.
- Optimize for Holo now says what it removes (animation, hidden parts, crop), in the app and in the MCP and API replies.
- **Tilt pictures burn as the preview shows them.** A changed size is no longer ignored when the picture was not moved or turned. A picture that is not square, is stored turned (a phone photo) or has transparent areas is now placed like any other, not stretched.
- **Transparent areas of 2D art stay dark** also when the picture is left at its default size and place.
- **Squeezed side-by-side pictures have the right shape on BD-R.**
- **The cube and Saturn frame samples and the cube left/right sample had their two eyes swapped.** The samples and their library copies are replaced.
- **Models with repeating textures** (floors, walls, fabric) keep the repeats instead of turning flat or smeared.
- **Your own texture now lands on the model's surface** instead of one dot of it per part.
- **Tinted textures are no longer much too dark.**
- **See-through parts of leaf and hair cards stay empty in the burned views.**
- **A model `.zip` that could only be imported in part is refused** with the reason (more than 64 part files, or a part that cannot be read), instead of arriving with holes.
- **Zoetrope "Dithered" now dithers.** It used to burn and preview as Crisp Cut.
- **Grey shades on CD keep the greys.**
- **A DVD zoetrope made with the 2D Disc Art engine puts its frames where the preview shows them.**
- **Fit to Ring refuses a picture too tall and narrow to fit** instead of placing it off the disc.
- **A BD-R hologram says in the job log which DVD-only options it left out** (test tiles, grating pair, pattern ladder, viewing distance).
- **A burn cut off by a server stop is no longer lost.** When HoloBurn stops or crashes while it writes a disc, the next start logs that disc as void with its serial and an "interrupted" note. Change the entry to Good if the disc is fine.
- **A refused burn no longer uses up a blank.** When growisofs says that the image is too big, that no disc is in the drive or that it cannot open the drive, nothing was written, so the disc stays in the batch.
- **"Override & Burn Anyway" keeps the disc you picked and says the real risk.** With a rewritable batch, the override forgot the picked disc and used another slot. It also blamed the disc size for every refusal.
- **An override can no longer burn a CD image that is too big for the disc.** HoloBurn now asks the drive for the CD's capacity also when you override. Before, it only knew the capacity when the batch had one.
- **A disc image deleted during the drive check is not burned.** The burn is refused with a message, before anything is written.
- **A scratch on the rim no longer hides the disc ID.** When part of the rim can't be read, HoloBurn reads the last sectors one by one and uses any good copy.
- **The burn check of assistants and the command line reports a used disc.** It said "ready" for a write-once disc that was already written, and the command line also for a drive that does not answer. Assistants now also hear when a CD image is too big for the disc.
- **An approved burn goes only onto the disc you approved it for.** If another disc is in the drive by the time you say yes, HoloBurn refuses the burn with a message and writes nothing. Before, a rewritable disc swapped in meanwhile was overwritten.
- **Cancel now stops a disc measurement that prints nothing.** A measurement that hung kept the drive busy until HoloBurn was restarted.
- **Clean ISOs and "Delete the ISO after a successful burn" keep an image that a burn request waits for.** Before, you could approve a burn whose image was already gone.
- **A disc image can't be deleted or renamed while a Mixtape copy of it is being made, or deleted while it is still being built.** HoloBurn says so instead of letting the job fail.
- **A build cut off by a server stop is shown as "Unfinished" with its size.** It said "Building…" forever. Delete it like any other image to free the space.
- **Removing the last burn of a rewritable disc from the batch log counts the burn before it again.** Before, the disc looked unused and the batch showed one blank too many.
- **A rewritable batch always remembers what each disc holds.** After 50 burns, a disc that was not burned for a while looked blank and was suggested first.
- **A batch can have at most 10000 discs.** A typing mistake in the size could make HoloBurn very slow.
- **The tray state is right again after you unplug a drive that hung and plug it back in.** It stayed unknown until HoloBurn was restarted.
- **An assistant that grades a burned disc no longer counts it twice.** Assistants are now told to grade the log entry that the burn made, and a grade with an unknown library item is refused before anything is counted.
- **When an assistant asks to reset a batch, the form names the batch and what is lost.** If you select another batch while the form is open, nothing is reset.
- **Calibration discs burned by an assistant use the calibration speed.** They used the normal burn speed from Settings.
- **Error messages stay long enough to read.** A pop-up error or warning now stays for at least 8 seconds instead of 3, a long one up to 15, and it does not disappear while the pointer is on it.
- **A drive that stops answering no longer leaves HoloBurn waiting.** When a command to the drive does not come back, HoloBurn says "Drive not answering" with what to do (unplug the USB cable, or power a built-in drive off and on), sends no more commands until you press **Check Again** or plug the drive in again, and refuses a burn or a dry run at once. A disc that has spun down now gets time to spin up before the drive is asked for details. A running burn is never judged or stopped. An empty drive or open tray is no longer asked for disc details it cannot give, and the burn check for rewritable discs no longer reads the end of the disc.
- **A damaged batch file no longer wipes your batches.** If `batches.json` cannot be parsed, HoloBurn keeps a copy of it (`batches.damaged-<time>.json`), restores the batches from the newest backup that has them (with the active batch from `batch.json` when that is newer) and writes this to its log. A file that cannot be read at all now gives an error and is left alone. The batch files, `settings.json` and `preset_meta.json` are written so that a crash or a full disk keeps the old file, and two changes at the same moment can no longer overwrite each other.
- **Resetting a batch resets that batch.** `action=reset` on `POST /api/batch` replaced the active batch with a new `BATCH-1`. It now clears the counts and the log of the active batch and keeps its ID, name, disc kind, size and calibration.
- **A preset file is never overwritten.** Uploading a file with the name of one you already have is refused (HTTP 409) with a message to rename or delete it. Duplicating a preset to a batch again makes a second copy under a new ID, and a long preset ID no longer gives a server error.
- **A burn or calibration is logged on the batch it started on,** not on the one that is active when it ends, and the active batch does not change. If that batch is gone by then, no other batch is charged and the job log says so.
- **A second burn is no longer queued behind a running one,** also with `force_override`. It would have written whatever disc was in the drive by then. `POST /api/burn` answers 409 while a burn or another drive job is queued or running.
- **Editing or deleting an old log entry of a rewritten disc leaves the counts alone,** and so does an entry whose disc is counted in another batch.
- **A burn cancelled before it started, or whose burn program could not start, no longer counts as a void disc.**
- **The ISO of a waiting or running burn cannot be renamed or deleted,** including the DVD calibration image.
- **Renaming or deleting a preset updates everything that named it.** A rename also moves the default preset and the L/R pair. A delete marks the batches calibrated with it as not calibrated, sets the default preset back to the built-in one and drops the L/R pair.
- **Cancel stops a burn program that ignores the first request.** It is killed after 20 seconds.
- **A calibrated DVD preset appears in the preset list.** A preset made by the DVD calibration, and any preset file with a long name, was saved but never shown (issue 21). Both are now listed and can be picked, renamed, shared and deleted. Renaming a preset keeps the batches calibrated with it linked to it.
- **CD burn path checks before the first real CD burn.** A xorriso refusal before anything is written (disc not blank, image too big, no medium, cannot open the drive) no longer voids the blank or empties the drive in the batch. A burned disc without a disc ID (a calibration disc) is refused as not blank. A CD image leaves 246 sectors of the ATIP capacity free so the disc can close (359,600 on an 80 minute blank; the measuring image, the measured preset and the picture build use it). The disc's own ATIP replaces a stale batch capacity, with a note. A DVD read speed is ignored for a CD measurement, and the Calibrate tab keeps a CD read speed apart. A real burn is refused with "could not check the disc" when the drive is busy or the probe fails, instead of going ahead unchecked. The "burn with cdrdao" advice of disc-probe is hidden for CD.
- **2D Art on a CD starts at the data ring, not 116 mm.** The Size field (and Reset layout, and a generate call with no `width`) now give 113.6 mm for an 80 minute CD preset, never more than the 115 mm picture canvas. A DVD keeps 116 mm. You can still type a larger size to crop.
- **A calibration burn is logged as a calibration, not a good disc.** Burning `random.iso` or `random-cd.iso` now adds a "calibration" entry to the batch history (it uses up a blank like the manual "Add calibration" action) and no longer raises the good-disc count.
- **A CD batch no longer says DVD-R in the sidebar tagline or on the Disc Layout caption** of the Hologram tab and its preview. Both follow the batch kind.
- **The mock banner fits a 390 px phone screen** in two lines instead of running past the edge.
- **The burn window for a CD shows the image against the disc**: sectors and size of the image next to what the CD holds, and "Image too large" when it does not fit. The drive's media name no longer shows the profile code ("CD-R (0x0009)").
- **2D Art discs are listed under Disc Images** on the ISOs & Burn tab, not under Calibration & Test, and the burn request card names a CD ("CD-R 700 MB").
- A few help texts and the README no longer assume a DVD (2D art, zoetrope, blank sectors, ISO size).
- **A drive with "BD-RE" in its name no longer makes every disc look like a BD-RE.** The disc check looked for "BD-RE" in all of the drive's output, including the drive's own name, so a DVD-R in a drive such as the HL-DT-ST BD-RE BP60NB10 was shown and handled as a rewritable BD-RE. It now looks at the media type only.
- **A preset that cannot be used no longer disappears silently.** `GET /api/presets` (and the assistant's `list_presets`) now returns a `problems` list next to `presets`: one entry per skipped preset or unreadable file, with the file, the preset id and the reason (for example "missing innerRadiusMm"). The Disc Presets card shows it as "These presets could not be used".
- **Presets for BD-R and CD discs are listed, not only DVD ones.** The burn engine lists only `dvdPresets`. HoloBurn now also reads `bluRayPresets` and `cdPresets` in preset files and flat CD files. A BD-R entry is listed (as `file:<file>:<id>`) and can be chosen like a measured BD-R preset. A CD entry is listed too, and is offered for 2D Art and Zoetrope only (see "CD-R and CD-RW work for 2D pictures" above).
- **Uploading a preset file checks it first.** The file must be valid JSON and hold at least one usable preset of any kind, otherwise the upload is refused (HTTP 400) with the reason and the file is not saved. A file with some usable presets is saved, and the answer and a message in the app say how many of each kind were found and which were skipped and why. A failed upload now shows its reason instead of "Failed to upload preset".
- **Preset labels cover more discs.** A preset whose name says DVD-RW, DVD+RW, BD-RE or BD-R LTH is labeled that way in the list. The label is only information; it never limits which disc a preset is used on. A BD-RE disc in the drive already counts as a Blu-ray disc and uses the BD-R presets (now covered by a test).

- **A saved BD-R preset shows in the preset list.** `holostudio3d presets` does not print flat BD-R preset files, so a measured BD-R preset never appeared and the batch's measured preset was reset to nothing. The list now also reads those files from the presets folder.
- **A burn that did not use a blank no longer takes one off the batch.** When the drive refused a disc before writing
  anything (growisofs "media is not recognized", for example right after the disc was inserted), HoloBurn logged the
  burn as Void and counted a blank that was still good. That burn is no longer logged. A BD-R burn was also logged
  against a DVD-R batch and took a DVD blank off it. A burn now counts only against a batch of the same kind of disc.
  A batch counts as BD-R when its measured preset is a BD-R one or its name says BD-R or Blu-ray, and as DVD
  otherwise.
- An imported asset can always be renamed and deleted, and one damaged asset no longer breaks the Asset Library list.
- An import from a URL that is cut off is refused instead of saved with parts missing.
- A cut-off download of the depth model is no longer kept. A damaged model file from before is deleted, and the next try downloads it again.
- An AI result that is cut off is downloaded again.
- When the disk was full at the end of a burn, a good disc could later be logged as void. HoloBurn now remembers how the burn ended and adds the log entry as soon as it can.
- Pressing Cancel just as a disc is finished no longer logs the finished disc as cancelled.
- A burn on another kind of disc than the selected batch holds now gets a log entry too. It is not counted, and the job log, the batch log and an assistant's burn check say so.
- A job is now shown as finished only after its records are written, and its live log always ends. A job that is over within a moment is shown as finished as well.
- After a page reload the console shows the job that uses the drive first, then a running job, then a waiting one.
- A preset exported while you rename, upload or duplicate another one can no longer replace it. The later one gets a free name or is refused.
- Building from a .glb, .gltf, .ply or .off model in the library could write over an .obj file of the same name in that library item.
- A frame with a comma in its file name no longer breaks a build.
- Saving a project on a full disk no longer destroys the project that was there.
- Cancel now also stops an upload to the render worker, and nothing is started there afterwards.
- A render worker that breaks down during a build can no longer block the build queue, and only a whole disc image is accepted from it.
- Release builds use a fixed version of the tools that publish them, and each step has only the rights it needs.
- Saved projects now remember whether Mixtape was on. Regenerating a project adds the Mixtape again, with the files that are staged at that time.
- "Black = Near (Invert)" on a photo was applied twice after AI Depth, so it had no effect on the disc. It is now applied once. Removing the depth map turns it off. (A map made with the box on before this update is still inverted in the file: make it again.)
- A preset file can no longer replace a built-in preset, neither by its file name nor by an ID inside it. Uploading, renaming or exporting a preset under a built-in's name is refused. An existing file with such a name is ignored and reported in the preset list.
- Optimize All skips animated models and names them, so an animation is only removed when you optimize that model on its own. An AI assistant cannot optimize an animated model.
- Built-in samples can no longer be optimized.
- The "Key created" view now closes only with Done, so a stray click or Escape cannot lose a new assistant key.
- With a BD-R preset, the settings that only DVD uses (test tile, grating pair, grating pattern, viewing distance) are switched off, with the reason next to them.
- Deleting a disc image also deletes the copies of the pictures and models uploaded for it. A failed or cancelled build no longer leaves them behind.
- A render worker that does not report its version is no longer used for full-disc pictures or mirrored copies.
- AI assistants now get an error when they send an argument the chosen action does not use, instead of it being dropped.
- The burn API now refuses an unknown burn engine instead of passing it on.
- The Asset Library now shows a new name or new tags set elsewhere (another tab, an assistant), and Save Info only sends what you changed.
- A BD-R calibration that could only time the disc by zones no longer gives a batch the preset measured on another spindle.
- Running a BD-R calibration with a blank disc keeps the batch's own measured preset.
- Renaming a measured CD preset changes the name shown in the list.
- A known BD-R stock's preset is shown as the calibrated preset, the same one builds use.
- A preset marked for one batch also shows for other batches calibrated with it.
- Preset names with two or more dots in a row are saved with one dot, so they can be used afterwards.
- The disc builders now refuse numbers and choices outside what they can do, with a message that says the limit, instead of changing them quietly. The same limits apply to the REST API and to AI assistants.
- A BD-R hologram with more than 3 default views in Settings is built with 3, and the job log says so.
- BD-R tilt discs say in the job log that the grating list is not used.
- Stereo pair and frame set holograms are previewed with their own number of views, without made-up angles.
- The view panels show a squeezed side-by-side picture at its full width.
- Putting a Mixtape into an ISO that already has one now clears the old Mixtape files from the image, so they cannot be read back from the new disc. ISOs changed twice before this update still hold the old files.
- Assistants can turn the Mixtape playlist on or off.
- Opening a saved project restores its Mixtape switch.
- A .holoburn file now holds every picture of a project, not only the first.
- "Export .holoburn" exports what the form shows and no longer changes or adds a saved project.
- Opening a project no longer changes the shader saved on its asset.
- Opening a project whose preset is not available says which preset the form uses instead.
- Changing a default in Settings leaves the form of an opened project alone.
- Projects show an asset's new name after you rename it.
- Projects on a tablet: the row buttons are no longer cut off at the right edge, and a phone shows the date once.
- Tilt and Zoetrope show the Mixtape overlap warning in the warning colour, like 3D Hologram.
- Opening one project right after another always shows the last one.
- "Unlink" in the Disc Log works.
- Opening the batch pages no longer replaces older backups with copies of the current data.
- A rewritable disc counted in another batch no longer changes this batch's counts when you burn it again.
- A new batch with a Box ID that is already used is refused with a message, instead of getting another ID.
- Changing or removing a log entry works after another batch was selected elsewhere, and a failed change shows a message.
- Pictures whose AI depth was made with "Black = Near" ticked before this update: run AI Depth again.
- Making or removing a depth map no longer overwrites or deletes a picture of the item that is itself called `depth.png`. (A picture that was already overwritten cannot be restored: import it again.)
- A 2D Art upload called `disc.png` is no longer overwritten by the composed disc layout.
- AI Depth now switches "Black = Near (Invert)" off, so a tick from an earlier map no longer turns the new map around.
- The default AI models are updated, because providers retired the old ones: GPT Image 2.5 Flare (OpenAI), Nano Banana 3 (Gemini), Meshy latest, and Hunyuan 3D 3.6 (Replicate). Replicate now sends each model the inputs it takes.
- An AI 3D model can now take up to 30 minutes. If it takes longer, the message names the provider's task ID, so you can check it before you pay for another one.
- A waiting AI 3D job no longer holds up other builds.
- An item that a queued or running job uses can no longer be deleted or optimized, and its depth map cannot be removed.
- Held frames in an animated GIF, WebP or PNG now keep their length in a zoetrope.
- `.jfif` pictures can be imported, and the import dialog only offers picture types it can take.
- A tag of more than one word on a compound asset is no longer split at the spaces.
- An AI assistant that uses AI generate now gets the job ID and is told whether a depth map was attached.
- Settings: the Security and Render Worker fields no longer say **Saved** when nothing was saved.
- Settings: replacing the render worker token asks first, and a failed connection test is shown as failed.
- Batches: creating a batch shows its Box ID, a list that fails to load says so and offers **Retry**, and changing a log entry keeps keyboard focus.
- Phones and tablets: the Disc Log scrolls with the page instead of in its own small box.
- **A measured Blu-ray preset keeps its full precision.** The calibration rounded the two radii so much that the picture on a burned disc could come out twisted. Presets measured before are not changed: measure the disc again, or edit the two numbers.

### Changed

- **The laser-off test burn is no longer in the app; it is only available in the mock drive for testing.** The Simulation (Dry Run) setting, the Dry-run button and its confirm text are gone from the normal app. An assistant's `burn_iso` still has `dry_run`, which only checks the ISO and the drive.
- **The first-run wiki pages repeat themselves less.** The Windows burn steps, the "add a spindle" steps, the calibration cost and the "rate your discs" steps now live on one page each (`Burning-and-Viewing`, `Batches`, `Calibration`), and `Getting-Started`, `First-Disc` and `Burning-and-Viewing` link to them.
- **The disc ID is read with SCSI commands.** Since growisofs no longer moves the tray, the kernel still saw the blank disc after a burn (a size of 2 KiB) and the ID read found nothing. It now asks the drive for the end of the disc directly, so the ID shows up right after the burn, without ejecting.
- **The Burn button no longer cuts the bottom of letters** like g, j and y in the ISO name.
- **The "tray stays shut" notice on the drive card is a status pill.** While a burn or another drive job runs, the line under the Eject and Close tests now shows as a soft amber pill with a dot, like the other status notes, instead of plain grey text.
- **The type of disc no longer blocks a burn or asks for an Override.** Use any disc you like: DVD-R, DVD+R, DVD-RW, DVD+RW, DVD-RAM, BD-R HTL or LTH, BD-RE, dual layer, CD-R or CD-RW. The drive card shows a calm info line instead (for example "Rewritable discs give a dimmer, lower-contrast image than write-once discs", or "untested for holograms, results may vary"). `drive_info`'s `guardrail.status` is now `ok`, `info` (new), `warn` or `empty`, and `burn_allowed` is true for every disc type. The only refusals left are no disc, a write-once disc that already holds data, a disc that carries a HoloBurn disc ID (write-once only: a rewritable disc can be burned again), and an ISO built for another disc size than the one in the drive. A rewritable disc that holds data is no longer called "already written", and HoloBurn still does not erase or format it. With a CD in the drive, the burn uses xorriso because growisofs cannot write CD. The burn confirmation names the disc in the drive and no longer says "DVD-R" or "BD-R" in its title.
- **The Windows guide is easier to follow.** The README and `Getting-Started` now have a Windows command block (PowerShell 7 or cmd, `curl.exe`, no `&&`), say what Docker Desktop needs and what "cannot connect to the Docker daemon" means, and say to stop the trial container before the real install. They name the **ISOs & Burn** tab and the 4.7 GB size, and `Burning-and-Viewing` has an ImgBurn recipe. They also say that calibration and **Burn** in HoloBurn don't work on Windows, where you use a built-in preset. Getting-Started is split into a Linux path and a Windows path.
- The console starts closed for new users and opens by itself when a job starts. A job that ends shows a message: failed jobs say where to look, and a finished build offers "Open ISOs & Burn".
- The sidebar footer says which disc is in the drive and how many blanks are left, and the drive line opens Drive & Calibrate. The narrow side rail shows icons and the number of blanks left.
- Screen titles are the same as the sidebar labels. The Sketchfab userscript offer shows only on Asset Library.
- Phones: a new screen opens at its top, the open menu blocks the page behind it, and the buttons on ISOs & Burn are easier to hit, with Delete set apart.
- Messages carry an icon for success, warning and error.
- Help: corrected the Blu-ray, burner engine, write speed, disc ID and ISO storage facts, removed topics for controls that do not exist, grouped the topics in the order of the work, searches all of them (including settings), and links to the Full Guide and Troubleshooting (also in About). Diagrams can be read on a phone.
- Website: the Copy button no longer covers commands, and guide tables fit on phones.
- Projects: clearer empty and filter states, a mark when a project's asset was deleted, the download button says "Export", and renaming a project keeps its date.
- Asset inspector: "Save 3D Hologram Settings" only works for the asset that tab holds, so another asset can no longer get its settings. Replacing an uploaded depth map asks first. Load buttons, confirmations and labels are clearer.
- Asset Library: on a narrow screen, picking a card scrolls to its details. Imports show errors and limits, keep the author, and there are clearer empty, failed-load and filter states.
- Shader Library: closing or switching presets asks before dropping unsaved changes, and the main button says what it will do (Apply to Model, Save as Custom & Apply, or Update Preset & Apply).
- Pickers: a search with no hit offers "Clear Search" instead of saying to import. The current asset is marked, and the filters look like the other filters.
- Phones: picker and Shader Library headers no longer overlap, the shader preview can be rotated with a finger, and Close stays in view in tall dialogs.
- Tilt Expand has the LED button and LED controls. The image preview has a Close button.
- On a phone, swiping over a preview scrolls the page. The 3D Hologram picture moves only when you drag the picture itself.
- Generate asks before it builds a disc without your Mixtape files, and points at the Pick button when there is no source.
- 3D Hologram, Tilt, 2D Art and Zoetrope hide or lock settings the chosen disc ignores, and say why (BD-R views, carriers, grey shades, Output Band with a Mixtape on the outer ring).
- Tilt on BD-R with more than three pictures keeps Generate off and says so. Tilt controls are off until there is something to switch.
- The Tilt Preview window has the LED button and controls.
- The Zoetrope preview draws itself; the Render Frame Ring button is gone. Playback controls are off until an animation is picked.
- Save Project asks for the name in the app, and its errors and success show as short messages.
- Clearer labels and help: Disc Placement & Coverage on Tilt, Move X and Move Y on 2D Art, Delete Without Asking and Ask First in Settings, Generate 2D Art ISO, and new help for Tilt width and coverage, 2D Art layout and grey shades, and the first test disc.
- Deleting a disc image now asks in a dialog, so a double-click can no longer delete it.
- Failed requests, an ended session, a restarted server and a lost connection are now said in plain words. A burn or cancel that got no answer says so.
- Error messages no longer show internal details of the server.
- ISOs & Burn: the Burn button says why it is off, shows what it is doing, and the result of a burn stays on the tab. The drive section is first.
- Mixtape: the file list comes first and says how files get onto a disc. "Add to an Existing ISO" needs a picked ISO, "Room Left" shows what still fits, and a ring that overlaps the picture is flagged.
- Mixtape: several music or video files can be converted in one go.
- The Optical Grating Test Disc is offered for DVD-R only. On BD-R the card says to use the Rainbow Diffraction Test Disc, and the API and MCP tools refuse the combination too.
- Test Discs: the ring legends are no longer cut off, every card says when to use the disc and how to read it, the Rainbow card shows BD-R text on BD-R, and picking a viewing distance keeps a name you typed.
- Spindle Calibration: the steps count only runs of the selected batch and disc type, say whether a step is running, failed or done (also after a page reload), and use one set of step names. BD-R calibration is shown as three steps.
- Spindle Calibration: the L/R preset menu lists only DVD-R presets and hides for BD-R and CD-R.
- Drive & Calibrate: the presets table works on a phone, deleting a preset says what it affects, a problem preset file can be deleted, and your own presets are listed first with a badge.
- Drive & Calibrate: the drive card no longer shows the tray tests twice during Drive Setup, and buttons such as Close Tray, Use in All Batches and Check Again give clearer feedback.
- Batches: the four quick log buttons say what they logged, and a second tap while one runs logs nothing. They are hidden for a rewritable batch, where a manual entry would have used up a blank.
- Batches: when a blank of an unknown disc is in the drive and a batch could take it, **Use this batch** is the main button. Both buttons tell you the Box ID to write on the spindle.
- Batches: the **New Batch** form has its own card, the Disc Log can be filtered by result, and the stats show the blanks left, **Burned Good** and **Other Discs**. Results are named Good, Void, Calibration and Bad Holo (Bad Picture on a CD) everywhere.
- Settings: **Save All** is gone, as changes save by themselves. A save that fails stays on screen with **Retry**, and numbers outside their range are set to the nearest allowed value.
- Settings: **Fit to Ring** can be the default coverage. A hologram built with no size or position then uses Fit to ring too.
- Settings: clearer labels, help and messages for burning, backup and restore, reset, assistants and the render worker.
- Screen readers now hear when a job is queued, running, finished or cancelled, which option is chosen in buttons and cards, and which field an error belongs to.
- Keyboard: a Skip to Content link, arrow keys in card choices, and focus that follows you to the screen a button opens. The sidebar is read as navigation, not as tabs.
- Crop sliders say which side they cut, and "?" buttons are no longer part of a field's name.
- Light theme: finished step numbers, the Level Line guides and the batch counts are readable again.
- Purple is now only used for things you can press or have chosen; text fields show focus more clearly; small text, labels and dimmed controls look the same everywhere.
- On short windows the section bar of the generator screens scrolls with the page.
- The page loads faster: it is sent compressed, about a quarter of the size.
- ISOs & Burn and the Mixtape pickers load small thumbnails instead of the full disc pictures.
- Auto-Tilt, Spin Preview and the LED turntable rest while their screen is not shown, and Auto-Tilt uses far less processor time.
- 2D Art sliders and dragging stay quick when the preview is zoomed in.
- Coverage cards no longer move under the pointer.

### Added

- **A drive setup record (backend).** The first-time setup of a drive now has a place to live: `tray_caps.json` keeps, per drive, what it is, which discs it writes (CD, DVD, DVD DL, DVD-RAM, BD-R), its write speeds and notes of laser-off test burns, next to the tray test results. An old `tray_caps.json` loads as before. `GET /api/drive/setup` shows it and says whether the setup is complete, skipped or still to do (`calibration_ready` is what the calibration wizard will wait for); `POST /api/drive/setup` (owner only) scans the drive, completes, skips or resets the setup. A scan only reads the drive: nothing here moves the tray or burns. The MCP `drive_info` tool has a new `setup` field. The setup screen follows.
- **BD-R calibration from the app.** The Calibration card has a **Disc type** switch (chosen from the disc in the drive), and `POST /api/calibrate/geo` and the `calibrate` tool take `media` (`dvd` or `bdr`). For a BD-R, HoloBurn runs disc-probe with the Blu-ray settings (1x, 24 targets, the middle 1.8 to 93.9 percent of the disc), retries once at the other speed when a result is not usable, checks the result (Blu-ray, inner radius 23 to 25 mm, pitch 0.31 to 0.33 um, at least 8 mm measured, chi2/dof under 10), explains a failure in plain words, and saves a flat measured preset `bdr-<media ID or date>-measured` with an honest quality note. The preset is set on the active batch. It works on any written single-layer BD-R, such as a finished picture disc; a blank one is refused with a hint to burn first. DVD calibration is unchanged. It reads both kinds of result disc-probe gives: the angle fit and the zone fit (a Blu-ray timed in zones, where the inner radius is measured and the track pitch is the 0.32 µm standard).
- **The media ID of the blank is in the disc ID.** A DVD burn writes the drive's media ID (MID, for example `MCC 03RG20`) into bytes 38 to 58 of the disc ID record, next to the serial. The record is still version 1: older discs have zeros there and show no media ID. `read_disc_id`, `/api/drive/disc-id`, `drive_info` and the burn log entries carry `media_id`. DVD only.
- **Batches know their media ID and kind.** Batches have `media_id` and an explicit `media` (`dvd` or `bdr`; older batches are guessed as before). Creating a batch or calibrating from the disc in the drive stores the MID, and so does the first burn logged against a batch without one. The `batch` tool and `POST /api/batches` take `media_id`, `media` and `from_drive`.
- **New spindle detection.** `drive_info` has `batch_match`: the batch that has the MID of the disc in the drive, or `null`. When a blank disc with an unknown MID is inserted, the UI asks once how many discs are in the pack and offers **Create**, **Use current batch** or **Not now**.

- **Clean ISOs: delete burned ISOs the project can build again.** A new **Clean ISOs** button on **ISOs & Burn** shows how much room the ISOs take (next to the **Max ISO Storage** limit) and how much cleaning would free, and deletes after a confirmation. By default it takes only ISOs that were burned (a good burn is logged) and can be rebuilt exactly: the project is saved, the library asset (or bundled sample), the disc preset and any custom shader are still there, and no Mixtape is written in. Test, calibration, hand-made and older ISOs have no project and are never deleted, nor are `two`, `depth` and `frames` holograms (the project does not keep all their inputs); the card says why. A deleted ISO keeps its project, preview, disc ID and burn history, shows **ISO deleted** and has a **Rebuild** button that opens the project. The rebuilt ISO is a new output with a new disc ID, and the old **ISO deleted** card stays next to it. The same list is `GET /api/iso-cleanup`, the delete is `DELETE /api/iso-cleanup`, and assistants have `lookup(iso_cleanup)` and `delete(isos)` (which asks you in a form). The storage refusal from **Max ISO Storage** now says how much Clean ISOs would free.
- **Setting: Delete the ISO after a successful burn** (Settings > Build Limits, off by default). After a real burn that worked, the ISO is deleted if it can be rebuilt, as above. A dry run, a failed burn, an ISO with no project, or one another burn waits for is never deleted, and the burn log says why. Leave it off if you burn several copies from one ISO. Assistants can read this setting but not change it.
- **Whole Disc 3D holograms (experimental).** A new **Whole Disc** size centres the picture on the disc centre, so a
  3D hologram covers the whole ring, up to 116 × 116 mm, as 2D Art can. Before, the largest picture stayed above the
  hub. It is one copy without the L/R test tile, and the views fade toward 3 and 9 o'clock, where the tracks run up
  and down. It works on DVD and BD-R and with vertical parallax. When Mixtape is on, the Mixtape switch is greyed out
  and names the widest Whole Disc picture that fits. `POST /api/generate/hologram` and the `generate_hologram` tool
  have a new `full_disc` field. Existing sizes and saved projects give the same disc as before. The engine has a new
  `--full-disc` option (`cli-patch/full-disc.patch`), and a render worker from an older build is skipped for these
  discs.
- **Grey shades in 2D Art on DVD (experimental).** A DVD picture was cut to black or white at half grey. With
  **Grey shades** on, greys are drawn as fine dots. `POST /api/generate/art2d` and the `generate_art2d` tool have a
  new `shades` field.
- **Up to 120 Zoetrope frames (experimental)**, from 36. The preview line shows how tall each frame is. Very wide
  frames no longer spill into their neighbours.
- **Mirrored hologram copies.** With an even number of copies, **Mirror every second copy** (under **Disc Tiling &
  Symmetry**) makes every second one a mirror image. A mirrored copy also sends its views out in the reverse order, so
  its depth stays the right way out. A render worker from an older build is skipped for these discs, because it would
  leave the copies unmirrored.
- **2D Art can be moved, resized, rotated and repeated.** Drag the picture on the preview, scroll to resize it, or type the values under the new **Layout** section. **Repeat** tiles it over the whole disc (**Grid**) or places copies around the hub (**Ring**). `POST /api/generate/art2d` and the `generate_art2d` tool have new `width`, `move_x`, `move_y`, `rotate`, `repeat`, `repeat_count` and `repeat_gap` fields.

- **The Mixtape tab has an "Add and convert" block.** Pick an audio or video file, choose **Fit the room left** or a fixed quality (for video also a picture size), and press **Convert and add**. It shows the progress, has a **Cancel** button, and ends with a plain line such as "Added 'Song.mp3': 9.40 MB to 3.10 MB (192 kbps)". A new **Playlist (playlist.m3u)** checkbox next to the guide checkbox sets `include_playlist`. The wiki page `Mixtape` has a section "Add music and video".
- **The Mixtape can convert audio and video.** `POST /api/mixtape/staging/convert` takes a file and makes it small and easy to play, then stages it like an upload. Audio becomes MP3 (CBR, 44.1 kHz stereo, ID3v2.3 tags and cover kept). `audio_kbps` 0 picks the best step (96 to 320 kbps) that fits the room left, and a source MP3 that is already small enough is copied as it is. Video becomes MP4 (H.264 High 4.0, AAC 128 kbps, `faststart`, at most 30 fps, `max_height` 720 by default, never enlarged, no subtitles). `video_kbps` 0 fits the room left, and a video that would need under 300 kbps is refused with "too long for the space left". Fields: `file`, `kind` (`auto`, `audio`, `video`), `audio_kbps`, `video_kbps`, `max_height`, `budget_bytes` (default: the room the layout of `preset` has left) and `preset`.
- **Converting runs as a background job.** The call answers at once with `job_id`. Poll `GET /api/jobs/{id}` (or cancel it with `POST /api/jobs/{id}/cancel`): when it is `done`, `meta.converted` has `{name, in_bytes, out_bytes, seconds, kbps, kind}` and `meta.added` is the staged file. Names are `NN - Title.mp3` and `Title.mp4`. A conversion stops after 10 minutes (audio) or 4 hours (video), and a cancelled or failed one leaves no partial file.
- **Mixtape builds `Audio/playlist.m3u`.** When the Audio folder has two or more MP3s, the disc gets a playlist of them in name order, and the viewing guide lists the tracks. New setting `include_playlist` (on by default) in `GET /api/mixtape/staging` and `POST /api/mixtape/staging/config`; older saved settings work and get it on.

- **The Mixtape panel shows how long your files play.** A new **Plays For** line gives the hours of MP3 (128 kbps) and of video (2 Mbps) that the files you added hold, and the Mixtape wiki page has a table of how much music or video fits outside a hologram of each size. The layout in `GET /api/mixtape/staging` has new `playtime` and `capacity_by_reach` fields.
- **The Optical Drive card shows what is on the disc.** When the disc in the drive is one HoloBurn burned, the card shows a small preview of the picture, the name, the type, when it was burned, how the burn went and its batch, with **Open ISO**, **Open project**, **Open asset** (only while the asset is still in the Library) and **Open burn entry** buttons. **Open burn entry** switches to the Batches tab, makes the entry's batch the active one if it is not, and scrolls to that row in the Disc Log and flashes it; if the batch or entry is gone you get a notice instead. A disc that only matches an image (no serial of its own) carries a **Same image** tag. `disc_match` in `GET /api/drive/info` and `/api/drive/disc-id` has a new `preview` field with the URL of the image's first preview picture and an `asset_exists` flag that says whether the library asset is still there.

- **Test eject and Test close.** The Drive & Calibrate page has a **Test your drive (once)** card (and the same buttons on the Optical Drive card) that opens the tray and then shuts it, and checks that the tray really closed by reading the drive's tray state. The Optical Drive card shows what the drive reports (from the kernel) next to what was tested here, and a **This drive can't close its tray** box for drives that only close by hand. A disc inside comes out with the tray, so Test eject asks first. Results are kept per drive in `tray_caps.json`. New endpoints: `GET /api/drive/tray-caps`, `POST /api/drive/tray-test`, `POST /api/drive/tray-caps` (the last two are for the owner only); `drive_info` has a `tray` field.

- **An assistant can eject without asking once Test close works on your drive.** Until then it needs your approval, as before. A failed Test close, or the "can't close" box, brings the approval back. Eject and Close are greyed, with the job name, and refused with `409` for everyone while a burn, a calibration or another drive job runs.

- **Closing the tray has a fallback.** If `eject -t` fails (it answered "No such file or directory" on a Pioneer BDR-UD03), HoloBurn sends the drive a SCSI "load tray" command (START STOP UNIT) itself, with no extra packages. If the drive still does not close, the result says so and asks you to push the tray in by hand. Not yet tested on a real drive.

- **Ejecting the tray needs your approval from an assistant.** The `drive_tray` tool's `eject` makes a request, like a burn: you confirm "Eject the disc tray?" in the assistant's form, or approve it in the HoloBurn window, and the assistant polls `burn_request_status`. Nothing is ejected if you decline, and it is refused while a burn or other drive job is running. Scripts with a REST key get `403` on `POST /api/drive/eject`. Closing the tray, the web page and the eject after a burn work as before.

- **Disc ID** in the outer rim of every DVD disc image. HoloBurn writes a tiny repeated record (with a checksum) into
  the last 16 sectors, a short arc of the outermost track (about 80 mm of it, roughly a quarter turn), so a burned disc can be recognised later. It holds two IDs: an
  **ISO ID**, made when the image is built, and a **disc serial**, made for each burn. The serial is put into the
  image for the burn and taken out again afterwards, so the file stays the same. It never overwrites picture data:
  every DVD generator stops 16 sectors (about a quarter turn of the outermost track) before the end of the image
  and the strip is added back empty. The hologram engine fills every sector, so before this the ID was impossible
  in a hologram. A build whose picture still reaches the strip fails with "no room for the disc ID" (a **Learn
  more** link opens the help) instead of going out without an ID. Images from before this have none. Blu-ray images get none yet. See the Disc ID page in the docs.
  - **Read a disc.** Put a used DVD in the drive and the Optical Drive card, the burn form and the `drive_info` tool
    say which image and burn it is, and what the outcome was. `drive_info` takes `read_disc_id` (default on), and
    `GET /api/drive/disc-id` gives only that answer.
  - **Warnings before a double burn.** Burning an image that was burned before shows **Burned before** (a warning,
    also in dry runs and the job log). A disc that already carries a HoloBurn ID is refused with a 409: insert a blank one.
  - **Links from the disc to its design.** Batch history entries keep `output_id`, `project_id`, `disc_id` and
    `disc_serial` (`serial_on_disc: false` if an image had no ID to put a serial in). Old entries are linked when the
    image is certain. The Disc Log shows image, disc serial, project and asset, and ISOs & Burn has a **Project** button.
  - **Automatic projects.** After a 3D hologram, tilt, 2D art or zoetrope build, HoloBurn saves one project per asset
    and type, marked **auto**. Renaming or editing one makes it yours, and your own projects are never overwritten.
  - A Mixtape keeps those sectors free of files and puts the ISO ID in the volume label (for example
    `HOLOBURN_MIXTAPE HB-ABCDEFGH`); adding a Mixtape to a finished image keeps the ID it already has.
  - Library items show `disc_id`, `project_id`, `burn_warning` and `burned_before` in `list_isos` and `GET /api/outputs`.
- **Eject for one burn.** `burn_iso` and `POST /api/burn-requests` take `eject_after` to override
  **Eject When Finished** for that burn. The setting is only the default.

- **Direction Test** disc on the Test Discs tab (DVD-R only): nine digits and a cross in a frame show whether a disc
  can change with both left/right and up/down head movement. In the API it is `pattern=direction-test`; assistants
  use `calibrate`.
  Three more digits at the right tell the three distances apart in white light; the nine-digit rows need one
  colour. The lamp has to be fixed, not held.
- **Build Limits** in Settings stop queued disc builds from filling the disk. **Max Queued Jobs** (default 4) is how
  many builds may wait or run at once. **Max ISO Storage** (default 50 GB) caps the ISOs in your library plus a guess for
  the builds in the queue (about 4.7 GB for a DVD, 25 GB for a BD-R, so raise it before building a BD-R). A new build
  over a limit is refused with a message that says which limit it hit and the numbers; 0 turns a limit off. This
  applies to the web page, scripts and assistants alike. Burns and small jobs are never limited, and assistants cannot
  change the limits.
- A waiting job says where it stands, for example **Queued, 2nd in line**, in the job console and the job list.
  Assistants see it as `queue_position`.
- The render worker can keep itself up to date: a small updater for the worker PC (Linux, Docker, systemd) makes the
  container again when there is a new image, and waits while the worker is busy. See the Render Worker page in the docs.
- A `ghcr.io/tymec/holoburn-worker:edge` image is published from `main` between releases. Set
  `HOLOBURN_WORKER_TAG=edge` to have the setup snippets use it.
- Settings and the job console say **Worker is out of date** when the worker was built from other sources than
  HoloBurn. Workers from 1.8.0 or earlier always count as out of date.

### Fixed

- **A burn that did not use a blank no longer takes one off the batch.** When the drive refused a disc before writing
  anything (growisofs "media is not recognized", for example right after the disc was inserted), HoloBurn logged the
  burn as Void and counted a blank that was still good. That burn is no longer logged. A BD-R burn was also logged
  against a DVD-R batch and took a DVD blank off it. A burn now counts only against a batch of the same kind of disc.
  A batch counts as BD-R when its measured preset is a BD-R one or its name says BD-R or Blu-ray, and as DVD
  otherwise.

### Changed

- **The first-run wiki pages repeat themselves less.** The Windows burn steps, the "add a spindle" steps, the calibration cost and the "rate your discs" steps now live on one page each (`Burning-and-Viewing`, `Batches`, `Calibration`), and `Getting-Started`, `First-Disc` and `Burning-and-Viewing` link to them.
- **The disc ID is read with SCSI commands.** Since growisofs no longer moves the tray, the kernel still saw the blank disc after a burn (a size of 2 KiB) and the ID read found nothing. It now asks the drive for the end of the disc directly, so the ID shows up right after the burn, without ejecting.
- **The Burn button no longer cuts the bottom of letters** like g, j and y in the ISO name.
- **The "tray stays shut" notice on the drive card is a status pill.** While a burn or another drive job runs, the line under the Eject and Close tests now shows as a soft amber pill with a dot, like the other status notes, instead of plain grey text.
- **DVD-RW, DVD+RW and DVD-RAM are a warning, not a block.** Nobody has measured them for holograms, so the drive card says "untested, may look dim" and lets you burn without the Override dialog. Dual-layer DVD, CD, BD-RE and BD-R LTH stay blocked.
- **The Windows guide is easier to follow.** The README and `Getting-Started` now have a Windows command block (PowerShell 7 or cmd, `curl.exe`, no `&&`), say what Docker Desktop needs and what "cannot connect to the Docker daemon" means, and say to stop the trial container before the real install. They name the **ISOs & Burn** tab and the 4.7 GB size, and `Burning-and-Viewing` has an ImgBurn recipe. They also say that calibration and **Burn** in HoloBurn don't work on Windows, where you use a built-in preset. Getting-Started is split into a Linux path and a Windows path.

### Fixed

- **2D Art on DVD renders on the render worker again.** The worker refused the measured preset's very small numbers, so these builds always ran on the server.
- **The 2D Art preview now matches the disc.** A picture that was not square was shown whole, but cropped on DVD and stretched on BD-R. It now keeps its shape everywhere, and transparent areas stay dark. To zoom the preview view on this tab, use Ctrl+scroll.
- **The 3D model preview cuts off what the disc cuts off.** With a high Zoom, the preview showed parts of the model outside the picture frame, or cut them at an edge that was not on the disc. It now stops at the dashed frame, and warns you with a button that sets the largest zoom that fits.
- **360° Spin moves the light, not the disc.** The artwork in the preview stays still while the lamp circles around it.
- Opening a saved 2D Art project with no Library picture now opens the 2D Art tab, not the Tilt tab.

- The tray no longer opens by itself at the end of a DVD burn. growisofs ejected and reloaded the tray on its own, even with "eject after" off, and a drive that cannot close its tray (like the Pioneer BDR-UD03) left the disc out. HoloBurn now tells growisofs not to (`-use-the-force-luke=notray`) and clears the kernel's cached copy of the disc before it reads the disc ID.

- Assistants and scripts built with the generic DVD preset when they named none, even with a calibrated batch, and a
  disc built that way can come out scrambled or blank. A build without a preset now uses the batch's measured one, as
  the web app already did. A key that asks for another preset for the same kind of disc is refused unless it sets
  `off_calibration`, and a burn of an ISO built with another preset shows a warning first.
- Settings: **Use** next to a found render worker only filled in the address, so the worker stayed off. It now saves
  the address, turns the worker on and tests the connection.
- Settings: a long result of **Test Connection** (render worker) or **Test AI Config** pushed the buttons around.
  It now shows on its own line below them.
- BD-R: pictures were written to the wrong places. A BD-R drive reorders the bytes inside each 64 KiB block as it
  writes, and HoloBurn did not allow for that, so parts of a picture landed about 2-3 cm along the track from where
  they belonged, and the longer byte patterns of the calibration disc were broken up. Rebuild BD-R ISOs made with
  1.8.0 or earlier.
- Accessibility: a few small buttons are now at least 24 px, light-theme label and axis-tag colours are easier to read, the
  dirty Save button keeps readable text in the Plasma and Lagoon colours, and the help diagrams and outcome rows can be opened
  with the keyboard.

### Security

- The login page refuses oversized requests before reading them.
- Settings, their damaged copies and the automatic backups can only be read by the owner of the files. Existing files are fixed at the next start.
- Files from imported models and archives are only shown as pictures or videos; everything else is a download.
- An AI assistant whose client cannot show a confirmation form can no longer cancel a burn that is writing a disc. If a client has forms but one cannot be shown, deleting and cancelling are refused instead of going ahead.
- Assistant and script keys can no longer use the AI provider test, and a saved AI key is only tested with the provider it was saved for.
- A busy assistant or script can no longer push deletes, burns and logins out of the activity log. Repeated identical reads are logged once per 10 minutes.
- Clearing a forgotten password or PIN on a full disk no longer stops HoloBurn from starting. The lock stays and the log says why.
- When an assistant asks to clean up ISO files, the form names the discs, and only those are deleted.
- Download Backup makes a fresh file for the download and no longer replaces one of the kept automatic backups.
- Logging out ends every login of that browser, and a stray cookie no longer logs you out.
- Error messages and logs of a custom AI address no longer show a login or token that is part of the address.
- Imported project files (`.holoburn`) are checked field by field, and everything they contain is shown as plain text.
- Models, pictures and animations that would need more memory than the server has are refused with a message, instead of stopping HoloBurn and a running burn. A picture can have up to 100 megapixels.
- Uploads have a size limit for each kind of file (2 GB for the Asset Library, 1 GB for a project file) and are refused when the disk is too full. Big files are no longer read into memory. Files for a Mixtape disc are still limited only by the disc.
- Imports from a URL keep their size and time limits on redirects and on HTTPS.
- Answers from AI services have a size and time limit, and only web addresses are accepted as results.
- API keys and the render worker token are no longer sent on when a server redirects to another address.
- The ISO from a render worker can't be bigger than the worker announced.
- **Use** in the worker search asks first when the worker is not paired, because it sends your token to that address. **Token matches** is now called **Answers as paired**.
- The gratings and preset of a build are checked, and only files from HoloBurn's own folders are sent to a render worker.
- A render worker run without Docker keeps its work files in a folder that only you can read. Requests that stall or give no valid length are ended.

### Removed

- `.3mf` is no longer offered as a model format: HoloBurn could not open these files.

## [1.8.0] - 2026-12-14

### Added

- **On the Disc Surface** (3D Hologram, 3D models): keep the front of the model on the disc surface instead of
  its middle.
- The 3D Hologram form says how many millimetres parts of a model move between the first and last view, and
  warns when that is too little to see.

### Fixed

- AI assistants stayed without confirmation forms after HoloBurn restarted, until they reconnected by hand. An
  old session is now answered with 404, so the assistant starts a new one.
- Textured, posed, cropped, BD-R and splat builds had the left and right views swapped, so depth came out inside
  out, and drew the model at two thirds of its size. **Rebuild such discs.** If you ticked **Swap L/R Eyes** to
  make up for it, untick it, also in saved projects.
- Depth-map mode on BD-R, and its preview for every disc, moved near parts the wrong way.
- Confirmation forms for AI assistants (burn, delete, cancel a burn) never appeared in T3 Code, which cancelled
  them at once. A form you dismiss now leaves the burn waiting in HoloBurn instead of denying it.

## [1.7.0] - 2026-12-14

### Added
- A **Tested discs** page lists which blank discs show a hologram, how they compare with Verbatim AZO. Send
  yours with the new **Disc report** form on GitHub.
- The website has an animation switch in the header. Off, the front page shows still pictures and nothing
  moves. It follows the system's reduced-motion setting until you pick, then remembers your choice.
- **Settings > Appearance > Default Tab** picks the tab HoloBurn opens on, or **Last open tab**.
- The version next to the title opens the changelog, licences and source.

### Changed
- **The app has a new design.** Navigation is a side rail (a drawer on phones), every screen starts with one
  bar holding its name and actions, and the console is a status bar at the bottom. Generator screens show the
  preview beside a settings panel with **Generate** pinned under it, and **Projects** and **ISOs & Burn** are
  tables.
- Four new colour schemes, **Ultraviolet** (default), **Cobalt**, **Plasma** and **Lagoon**, replace the old
  ones. A saved choice of an old scheme becomes Ultraviolet.
- In the light theme the disc preview and console are light too.
- On phones the console starts closed.
- **Default Export Preset Name** starts empty instead of `verbatim-azo-dvdr`. A preset exported without a
  name is saved as `calibrated-dvdr`.
- **2D Art**'s Generate button uses the same gradient as the other generators.
- Keyboard focus shows an outline on every button, link, checkbox and slider.
- With reduced motion set on your system, the app skips its animations, fades and smooth scrolling.
- **Licences & Source** moved from **Settings > Data & Backup** to the version next to the title.
- **2D Art** has the same preview panel as the other disc types: beside the settings, with scroll to zoom,
  drag to pan and an LED button.
- Every preview is titled after its tab and has its **LED** button at the top. With the LED on, every preview
  has the **LED Angle**, **LED Height** and **360° Spin** controls, not only **3D Hologram**.
- **Zoetrope** shading is picked with the same **Shading Style** cards as **Tilt**, with the threshold in a
  collapsible section.
- **Settings > Defaults** uses the same buttons as the generator tabs for grating pattern, background, dither
  detail and coverage, not dropdowns.
- The **Mixtape** strip's warning is shorter and sits on its own line under the toggle.
- **Settings > AI Providers**: the Holo Art and 3D Mesh settings are collapsible sections.
- **Activity > Destructive Only** also shows revoked and deleted keys and a removed site password or PIN.
- The three test discs have their own **Test Discs** tab, moved out of **Drive & Calibrate**.
- On phones, the website's GitHub link is in the menu.
- The website's front page is shorter. It says that burning needs Linux, with Windows and macOS planned, and
  that BD-R is supported. The start commands come in the right order, with a short download address.
- The website's app screenshots are retaken.
- The website's **Supported drives** page lists each drive on its own row instead of in a wide table, counts
  what was tested and leaves out empty groups.
- On a phone the website's diagrams and app screenshot are drawn to fit, so their labels can be read, and the
  footer's link groups fold.
- A screenshot in the website's guide opens at full size when clicked, **Copy** takes only the commands
  and not their output, and the picture shown when the site is shared has the new look.
- The website's disc follows the pointer only while it is on the disc, then goes back to playing or to where
  the slider put it.
- Pictures in the website's guide are there sooner: a page's pictures are fetched when you point at a link to it,
  and the browser keeps them instead of checking again every few hours.
- The app and website icon is a disc without a dark tile behind it.
- The guide's Gaussian splats page has pictures, and the parallax and overview pictures are sharper.

### Fixed
- Pictures on the website are sharp on high-resolution screens, and simulated discs are labelled with
  animation off too.
- The website no longer mixes a new page with an old stylesheet or script for some hours after an update.
- The simulated disc's rim no longer looks jagged.
- **3D Hologram**, **Tilt**, **Zoetrope** and **Settings** no longer scroll sideways on a phone.
- In the light theme, **2D Art** photos no longer look like negatives, and the Help diagrams and the crop box
  in **Asset Library** are drawn for a light background.
- **Apply Mixtape to an Existing Hologram ISO** checks the disc's picture against the data ring, like a new
  disc does. The button is turned off with the reason when the files would overwrite the picture. Discs built
  with 1.6.0 or older didn't record the picture's size, so the largest it could be is assumed.

## [1.6.0] - 2026-12-14

### Added
- Animation import also takes a ZIP of images, or one video, GIF or animated WebP.
- `docker-compose.nodrive.yaml` runs HoloBurn without a disc drive, including in Docker Desktop on
  Windows and macOS. Make discs there, download the ISO and burn it with another program.

### Changed
- Disc Presets are listed in a table.
- When AI Generate is not set up, its button says so on hover and opens the AI settings.
- The website shows GitHub as an icon.
- Without a drive, the top of the page says **No drive**. Eject and Close are turned off, and starting
  a calibration measurement says that a drive is needed instead of starting a job that fails.

### Fixed
- Tilt and Zoetrope discs no longer let the Mixtape data ring overwrite the picture: the strip is
  blocked and the build is refused, as on 3D Hologram. 2D Art warns that the ring replaces part of the
  picture.
- **Import / Build Animation** on the Zoetrope tab opens the animation import, not Single File.
- An animated WebP is imported as an animation. Frame images are ordered by number (2 before 10).
- A slow or stuck drive check no longer leaves the Disc Preset lists empty and the Coverage and
  Tiling cards unresponsive. The page now starts without waiting for the drive.

## [1.5.0] - 2026-12-14

### Added
- **ARM64 support.** The HoloBurn and render worker images are now published for `linux/amd64` and
  `linux/arm64`, so they run natively on ARM servers, 64-bit Raspberry Pi systems and Docker on
  Apple silicon. Both make byte-identical disc images from the same input. Estimated depth maps differ
  slightly between the two, so a disc made from a photo's estimated depth is not identical.

### Changed
- The source code attached to each release covers both kinds of processor, and two more GCC library
  versions that are copied inside the Python packages.

## [1.4.1] - 2026-12-13

### Changed
- **The default 3D Hologram size (Medium) is now 26 mm, and Small is 20 mm.** A new hologram leaves
  room for a full CD (about 700 MB) of Mixtape files in the outer ring of a DVD. For 3D models the
  burned picture gets only a little smaller, because 50 mm was already cut to 29 mm. Wide photos
  shrink more: pick Custom, for example 50 mm, to make them bigger. Saved projects keep their size.
- Adding a Mixtape to a finished disc image now needs free disk space for a second copy of it while
  it works.
- The Docker images include the licence texts and a list of the software in them, under
  `/usr/share/doc/holoburn/`. The source code of their GPL and LGPL parts is attached to each GitHub
  release. The main image is about 190 MB smaller.

### Fixed
- **Adding a Mixtape to a finished disc image can no longer damage it.** HoloBurn works on a copy,
  checks it, and only then replaces the original. An error, a cancel, a full disk or a restart leaves
  the original as it was. Cancelling now also stops the job.
- The disc preview and the Mixtape overlap warning use the size and place the picture really gets on
  the disc. Before, both were slightly off.
- A disc image can't be burned, renamed or deleted while a Mixtape is being added to it.
- A running job can no longer drop off the job list when many jobs are started.

### Removed
- The "Lock Aspect Ratio" box in 3D Hologram. It never changed the disc: pictures always keep their
  shape.

## [1.4.0] - 2026-12-13

### Added
- **Vertical parallax** for 3D Hologram and Tilt on DVD. Turn the finished disc a quarter turn
  clockwise and tilt it toward or away from you, instead of turning it left and right. Previews are
  shown turned, the key file has its own viewing steps, and ISOs & Burn shows a "Vertical" tag.
  In the API and for assistants it is `parallax_axis`.
- **Track Alignment Test**, a DVD-R test disc that shows whether neighbouring turns of the spiral
  line up. In the API it is `pattern=track-alignment`; assistants use `calibrate`.
- **Site password and Burn PIN**, both optional, in Settings → Security. Containers get
  `/healthz` for health checks.
- The render worker can also render model and splat views and run local AI depth. If it can't be
  reached, or its version differs from the server's, the server does the work.
- **`holoburn` command-line client** for scripts and the terminal.
- A new website at [holoburn.com](https://holoburn.com), and a rewritten user guide with a page per
  feature. The guide now starts at [holoburn.com/guide](https://holoburn.com/guide/).

### Changed
- **Update the render worker together with HoloBurn.** An older worker still builds ISOs, but not
  the new work above. Its image is larger, about 310 MB compressed.
- Model views are rendered inside the hologram job, so they show progress and can be cancelled. A
  model that can't be rendered is now a failed job instead of an immediate error.
- New installs start with an empty batch called "My discs".
- Adding a file to a Mixtape no longer turns on auto-embed for new discs.
- 2D Art: the inverted contrast box is labelled as preview only. It never changed the disc.
- Sketchfab userscript 1.4.0 can send a Script key, which it needs when a site password is set.
- The README, security policy and contributing guide are rewritten.

### Fixed
- Eject When Finished now works with growisofs, the default burn engine.
- A failed or cancelled build no longer leaves a file behind that blocks its name or looks ready
  to burn.
- Gaussian splats with a crop box no longer fail.
- A cancelled BD-R build ends as cancelled, not failed.
- Cancelling while HoloBurn contacts the render worker no longer starts a build on the server.
- The legend of the rainbow test disc lists the rings in the order they are burned.
- Data & Backup says what the backup holds: settings, batches and presets, not the library. It also
  warns that the file contains your API tokens.

## [1.3.0] - 2026-12-13

### Added
- A user guide, published as the GitHub wiki and as a website.

### Changed
- HoloDisc Studio is now **HoloBurn**, at [holoburn.com](https://holoburn.com).
  **Breaking:** the old names have no fallback, so when you update:
  - Change the image to `ghcr.io/tymec/holoburn`, and the render worker's to
    `ghcr.io/tymec/holoburn-worker`. Update both together: they no longer pair with older versions.
  - Rename any `HOLODISC_*` environment variables to `HOLOBURN_*`.
  - Reinstall the Sketchfab userscript from Settings and remove the old one.
  - In AI assistants, MCP resource addresses now start with `holoburn://`.
- Project bundles are now `.holoburn` files. `.holodisc` files can't be picked for import any
  more. Projects already saved in the app are not affected.

## [1.2.1] - 2026-12-13

### Changed
- Settings is split into five sections with tabs: Defaults, Appearance, Library & AI,
  Assistants & Worker, and Data & Backup. It reopens on the last section you used, and
  links into Settings open the right section.
- Batches → Disc Log & Outcomes rows are compact: the title and time on one line, and the model,
  outcome and Remove on the next. Rows no longer overflow the list, and its scrollbar is visible.
- Help topics use the same column count and width in every section.
- The Import Asset button reads Hide Import while the import drawer is open.
- AI Generate in the import drawer is greyed out until an AI provider is set up, with a
  link to Settings.
- The burn setting is now called "Simulation (Dry Run)"; its Help topic explains
  `xorriso -dummy`.
- Default Disc & Generator Settings: the preset list spans the full row and the fields
  line up in an even grid.
- The "userscript installed" chip is gone.
- The Help tab covers everything in 1.2: Assistants (keys, the MCP endpoint, burn
  approval, Activity, `claude mcp add` and `curl` examples), the render worker, projects
  and `.holodisc` bundles, the Physical LED preview, the crop box and floor straightener,
  AI depth, the Asset and Shader Libraries, and Blu-ray BD-R HTL. Search also finds text
  in the code examples.
- The README covers Blu-ray, Gaussian splats, AI assistants over MCP and the render worker.
- CI compiles every Python file in `app/` and `worker/`.
- One capitalisation rule across the UI: Title Case for buttons, tabs, titles, segmented
  options and short labels; sentence case for hints, messages and body text. The rule is
  in `docs/specs/ui-style.md` §5.
- Disc Presets show their real media (DVD-R, DVD+R, DVD or BD-R) instead of tagging
  everything DVD-R.

### Fixed
- 3D Hologram: the bottom of the preview card (the Angle Fan panel) can always be reached; the
  card scrolls inside instead of being cut off at the bottom of the screen.
- Dropdowns no longer cut off the bottom of letters such as g and y.
- Modals move focus inside when they open, keep Tab inside, and give focus back when
  they close. The "Key created" view focuses the key.
- Removing a Batches log entry, a depth map or a saved generation profile now asks first. Deleting a custom
  shader shows its own dialog instead of a generic "Confirm".
- The 3D Hologram live preview header no longer overlaps the disc layout label.
- Light theme: the console job selector, step labels and batch stats are readable.
- Narrow screens: the header status pills wrap instead of being cut off, and the Shader
  Library preview fits an 800 px screen.
- Icon-only buttons (Refresh projects, Shader Library zoom) have labels for screen readers.
- Stale "Tab 1" references now say Drive & Calibrate.
- Inline code in headings, such as `/dev/sr0`, no longer shows gaps inside the parentheses.
- The Activity row of a `burn_iso` call that you declined or cancelled in the agent's
  form now carries its burn request id, like the matching deny row.
- `view target=output_hologram`: each key may start at most 20 new (uncached) LED renders
  a minute, so one key cannot keep the CPU busy. Repeating earlier parameters still works.

## [1.2.0] - 2026-12-13

### Added
- **Confirm burns in your agent ([M4.6]):** when the agent supports MCP forms
  (elicitation), `burn_iso` asks you to confirm right in the agent and the burn starts
  on your yes. Agents without forms, or a form left unanswered for 10 minutes, still go
  through Approve in Studio. `delete` and cancelling a running burn ask in a form too.
- **MCP resources and prompts:** library items, outputs and previews are readable as
  `holodisc://` resources (images only, never ISOs), plus four guided prompts
  (make a hologram disc, burn a batch, calibrate a new spindle, review recent outputs).
- **Disc render for agents:** `view target=output_hologram` renders the output as it
  looks on the disc under an LED (the "Physical LED" preview, rendered server-side).
- **Read-only keys:** "+ New key" has an Access choice. A read-only key can list and
  view everything but can't change, generate, delete or burn.
- **Find render workers:** Settings → Render worker → "Find workers on my network"
  scans your subnet and lists workers; pairing is checked without sending the token.

### Changed
- "+ New key" no longer offers Gemini CLI; Antigravity uses `agy mcp add`. The
  "Key created" panel is more compact, with copy buttons inside the boxes.
- Docker images build HoloStudio3D and disc-probe from pinned commits
  (`HOLOSTUDIO3D_REF`), and the release notes print the pinned ref.

## [1.1.0] - 2026-12-13

### Added
- **AI assistants over MCP ([M4.3], [M4.5]):** Settings → Assistants creates keys for
  AI agents and scripts, and Activity logs every call. The `/mcp` endpoint now has 32
  tools that cover everything the UI does (library, shaders, projects, crop and
  straighten, batches, Mixtape, calibration, a safe subset of settings, uploads by URL
  or base64), and tools can return images so the agent can see previews and depth maps.
- **"+ New key" setup for your agent:** pick Claude Code, Codex, Cursor,
  VS Code, Antigravity (agy) or Other to get a ready-to-paste command or config file.
- **PC render worker ([M4.4]):** offload heavy builds to a desktop. Settings → Render
  worker → "Set up the worker" shows a `docker run` command and a
  `docker-compose.yml` with the token filled in. Releases now publish
  `ghcr.io/tymec/holodisc-studio-worker`.
- **Blu-ray BD-R 25GB HTL (`1-7PP` + TIR Dark Field) Engine ([M4.2]):**
  - Full ISO/IEC 30190 optical encoding pipeline (`app/bluray.py`) with CRC-32 EDC, GF(2) NumPy-vectorized 16-bit LFSR data-frame scrambler inversion (~290 MiB/s, <80 MiB RAM), rate-2:3 `1-7PP` modulator/demodulator, verified Q byte carriers (`0x11` pure 6T LDC-invariant, `0x44`, `0x09`, `0x0B 0x72`, `0xAA` 3T TIR dark field, `77 9D E7 79 DE` 2T/3T near-Nyquist TIR dark field), and exact Archimedean spiral Halley inversion.
  - Built-in BD-R 25GB HTL presets (`bdr-25-htl`, `bdr-25-verbatim-htl`, `bdr-25-ritek-htl`, `bdr-25-cmcmag-ba5`) across 3D Hologram (Model / Depth / Frames / SBS / L+R), Tilt 1–4, 2D Art, Zoetrope, 7-Band TIR Calibration Test Disc, and 32-sector RUB cluster-aligned Mixtape hybrid splicing.
  - Drive & pre-burn media compatibility guardrails (`GET /api/drive/info` + `POST /api/burn` + `dvd+rw-mediainfo`) distinguishing BD-R HTL (recommended) from BD-R LTH (organic), BD-RE, BD-R DL/BDXL, formatted spare-area BD-R, DVD-RW, and ISO↔disc format mismatches, plus zero-spare-area BD-R burn commands (`growisofs -use-the-force-luke=spare:none` and `xorriso stream_recording=on`).
  - Live BD-R `0.32 µm` TIR dark-field optical mode in the CIE 1931 Physical LED WebGL preview shader and `GET /api/bluray/carriers`.
- **Mixtape Mode ([M4.1]):** Hybrid playable `ISO-9660 + Joliet` data + hologram discs with Outer Rim / Inner Hub radial zone allocation and live disc overlay.

### Changed
- **Burns requested by an assistant need your approval.** An assistant can only ask
  to burn; a pill and toast appear in Studio, and the burn starts only when you click
  Approve. The "May burn" key setting is gone. Simulated (laser-off) burns stay free.
- URL imports refuse private, loopback and LAN addresses, and follow redirects only
  to public hosts.

### Fixed
- Toon models too big for the 3D preview's face budget keep their ink outline.
  The model and its outline shells are now simplified separately.

## [1.0.2] - 2026-12-12

### Changed
- The Model Library shows newly imported models without a page reload.
- Userscript 1.3.4: the Import to HoloDisc button now looks like Sketchfab's own
  Download and Share actions and sits next to Download.

### Fixed
- Large models no longer show holes in the 3D preview. Vertices split at
  texture seams are joined before the preview is simplified.
- Rigged glTF models show their posed shape (the first animation frame when
  there is one) instead of the bind pose, and parts no longer float away.
- A sky box around a scene no longer hides the model inside it.
- Glowing (emissive) parts are drawn bright instead of dark.
- Toon models whose outline shells covered them in wrong colours now show
  their real textures.
- Untextured models coloured by materials or vertex colours are no longer grey.
- Userscript 1.3.5: imports get the right model name and author.
- Userscript 1.3.4: Sketchfab import works again. The model is downloaded in the
  browser with your login and uploaded to HoloDisc, instead of the server trying
  to fetch a link it has no access to. A failed import names the link it used.

## [1.0.1] - 2026-12-11

### Added
- **2× copies for large pictures.** The Copies cap is now always at least 2, and
  a Seam Feather slider (default 4 mm) dithers the seam between copies. The CLI
  gets a `--seam-feather` option through `cli-patch/seam-feather.patch`.
- **Disc layout grid and snap.** Grid and Snap toggles under the disc preview;
  Alt drags freely. The grid size is set in Settings (1–20 mm, default 5).
- **Tilt preview controls.** Drag to move, scroll to zoom and Shift+scroll to
  rotate, plus a Rotate field. The rotation is baked into the burned picture.
- **Zoetrope preview zoom.** Scroll zooms around the cursor (up to 8×), drag
  pans while zoomed, and Reset Zoom or a double-click shows the whole disc.
- Multi-part model archives (for example ZBrush SubTool exports) are merged
  into one model, keeping each part's colours.
- Model Library: colour thumbnails, a Burn Outcomes list in the inspector, and
  linking a batch entry to a library model.
- Settings: preview quality (low to ultra).
- Userscript auto-update banner, `SECURITY.md`, `docs/DRIVES.md` and a drive
  report issue form.

### Fixed
- Multi-part textured models (such as many FBX files) no longer turn into
  rainbow noise in the previews and textured renders. Toon outline shells are
  dropped.
- Sketchfab import: the userscript uses the page's own login session, and when
  Sketchfab answers without a download link it shows what came back instead of
  a false "not signed in" error (userscript 1.3.2).
- 3D previews keep their shape: quadric decimation replaces vertex clustering.
- Mesh previews no longer block the server while a model loads.
- Path traversal in custom preset rename, delete and assign.
- Sample depth, frames, SBS and L/R-pair jobs failed with a `NameError`.
- Layout, spacing and preview sizing polish across the studio tabs.

### Changed
- Python dependencies updated (FastAPI 0.165, Uvicorn 0.56, NumPy 2.5,
  Pillow 13, SciPy 1.18, OpenCV 5.1, trimesh 5.2).

## [1.0.0] - 2026-12-11

First public release.

[1.8.0]: https://github.com/Tymec/holoburn/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/Tymec/holoburn/compare/v1.6.0...v1.7.0
[1.6.0]: https://github.com/Tymec/holoburn/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/Tymec/holoburn/compare/v1.4.1...v1.5.0
[1.4.1]: https://github.com/Tymec/holoburn/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/Tymec/holoburn/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/Tymec/holoburn/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/Tymec/holoburn/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/Tymec/holoburn/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/Tymec/holoburn/compare/v1.0.2...v1.1.0
[1.0.2]: https://github.com/Tymec/holoburn/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/Tymec/holoburn/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/Tymec/holoburn/releases/tag/v1.0.0
