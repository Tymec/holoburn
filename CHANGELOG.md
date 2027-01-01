# Changelog

All notable changes to HoloBurn (called HoloDisc Studio up to 1.2.1) are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2.0.0] - 2027-01-01

### Before you upgrade

- **Back up first.** Stop HoloBurn and copy its data folder. The [backup guide](https://github.com/Tymec/holoburn/blob/main/docs/wiki/Backup-and-Upgrade.md) also says how to go back to 1.8.0.
- **Simulation is gone.** **Burn** always writes a real disc. If you had Simulation on, HoloBurn says so at your first burn and you confirm it once. Until then, assistants and scripts can't burn either.
- **Rebuild BD-R ISOs made with 1.8.0 or earlier.** Parts of the picture are in the wrong places. HoloBurn warns before you burn one.
- **A build without a preset now uses your batch's measured preset.** An assistant or script key that asks for another preset for the same kind of disc is refused unless it sets `off_calibration`.
- **Builds have limits.** At most 4 builds can wait or run at once, and your ISOs can take 50 GB. If you upgrade, the storage limit is off until you set one in Settings, Build Limits.
- **A saved burner engine of growisofs becomes Automatic.** Pick growisofs again to keep it.
- **Host names.** Without a site password, HoloBurn answers only at an IP address, `localhost`, a name without a dot, a name ending in `.local`, `.lan`, `.home.arpa`, `.internal` or `.ts.net`, and the name in `HOLOBURN_PUBLIC_URL`. For another name, set `HOLOBURN_ALLOWED_HOSTS` or a site password.
- Other websites can no longer show HoloBurn in a frame. For a dashboard such as Home Assistant, set `HOLOBURN_FRAME_ANCESTORS`.
- Scripts that call `/api/drive/info?retry=true` or `/api/render-worker/setup` now need the header `X-HoloBurn-UI: 1`.
- **Update the render worker** and the Sketchfab userscript (1.4.2).
- The Docker Compose files limit the container log to 30 MB. If you have your own copy, add the `logging` part.

### Added

- **Install with one command.** `curl -fsSL https://holoburn.com/install.sh | sh` on Linux and macOS, `irm https://holoburn.com/install.ps1 | iex` on Windows. It needs Docker. Run it again to update.
- `docker-compose.drive.yaml` adds a burner to `docker-compose.nodrive.yaml`.
- **Burn on a Windows PC or a Mac (Experimental).** Download the burn helper in Settings, Assistants & Worker, and start it on the PC with the drive. It needs Python 3.9 or newer and writes DVD-R, DVD+R, CD-R and BD-R (on a Mac, BD-R needs growisofs). Tested with a simulated drive only, not a real one.
- **CD-R and CD-RW work for 2D pictures** (2D Art, Zoetrope, Mixtape), with CD presets, CD calibration and drive setup. 3D Hologram, Tilt and the test discs don't work on a CD.
- **A disc can play in a player and still show a picture (Experimental).** A CD with your songs in a CD player (`cd_player`), a Blu-ray with your film in a Blu-ray player (`bd_player`), a DVD with a short HD film in a Blu-ray player that reads AVCHD, or files for a DVD player (`dvd_player`). None were tried on a real player. By default HoloBurn picks the player from your files.
- **Mixtape: more ways to add files.** Add a whole album, or any folder as it is (such as a PC game). Convert audio and video to fit the room left. Albums and audio folders get a playlist, and the tab shows how many hours fit.
- **Mixtape: more places for files.** Both rings with a size limit for each, or a middle ring. **Run the picture through the files** (Experimental) spreads them over a wider area. The picture now moves or shrinks to make room by itself.
- **Disc ID.** DVD, CD and Blu-ray movie discs get an ID, so HoloBurn can tell which disc is in the drive, how its burn went and which project made it. It warns before a second burn. Images from 1.8.0 or earlier and other Blu-ray discs have none.
- **Batches.** Write-once and rewritable batches, numbered discs, media ID detection for a new spindle, renaming and archiving.
- **BD-R and BD-RE calibration in the app.** HoloBurn measures the disc and saves a preset for your spindle. If the drive can only give zone timing, it saves nothing and says so. BD-R hologram and tilt discs use a new pattern angle per view, at most 3 views, **untested on a real disc**.
- **Drive Setup.** Finds the drive, tests the tray, and lists which discs it writes and at what speeds. An assistant can eject without asking once Test close works; otherwise it needs your approval.
- **Clean ISOs** deletes burned ISOs that can be rebuilt from their project, and **Delete the ISO after a successful burn** does it by itself (off by default).
- **3D holograms:** **Whole Disc** (experimental), **Fit to Ring**, and mirrored copies.
- **2D Art:** move, resize, rotate and repeat the picture, and grey shades on DVD (experimental).
- **Zoetrope:** up to 120 frames (experimental).
- **Restore Backup** in Settings, Data & Backup.
- A **Direction Test** disc, and a list of tested discs that includes CD-R.
- Settings: skip the approval for rewritable discs, eject after one chosen burn, and sort projects by name.
- A warning for files of 4 GiB or more on a Mixtape data disc: macOS reads only part of them.
- A render worker updater for the worker PC, and an `edge` worker image. Settings says when a worker is out of date.

### Changed

- **Any disc type may be burned.** The drive card gives a hint (for example that rewritable discs look dim) and no longer blocks or asks for an Override. HoloBurn still refuses a burn with no disc, onto a written write-once disc or a used HoloBurn disc, or an image for another disc size.
- **Burner Engine is now Automatic:** xorriso for CD and write-once BD-R, growisofs for DVD and BD-RE.
- The laser-off test burn is only in the mock drive. An assistant's `burn_iso` with `dry_run` only checks the ISO and the drive.
- "Override & Burn Anyway" is only offered when the ISO was built for another disc size.
- A script or command line with a key can't cancel a burn that is writing a disc. Cancel it in HoloBurn.
- Builds over the API, command line or an assistant now follow your Settings for anything they leave out. With factory settings this means no test tile.
- Calibration without a read speed or name uses your saved calibration settings (DVD only).
- Cancelling an AI 3D job keeps the paid model: it is still added to your library.
- A measured preset now names the batch that was measured.
- The web app was redesigned in many places: clearer screens for ISOs & Burn, Batches, Calibration, Test Discs, Projects, the libraries and Settings, better phone and keyboard use, screen reader support, and faster loading. Settings save themselves.
- The guides are shorter and easier to follow, with Windows commands.

### Fixed

- A double click on **Create Batch** makes one batch.
- A disc image that is bigger than a blank disc in the drive can't be burned, and there is no override for it.
- A batch total can't be set below the number of discs already logged.
- Importing a file that is already in the Asset Library says so, instead of "Added".
- A Project Name you type makes its own project. It no longer changes the asset's automatic project.
- The Mixtape warning says there is no room left instead of showing a reversed range, and the ISO picker shows disc preset names.
- **Easier for first-time users.** Mixtape shows the next step (and a Make a music CD button), a finished burn leaves a success card, progress is in plain words, a Go to burn button appears after a build, plain photos load into 2D Art, and the new-disc popup and Sketchfab banner are calmer.
- An ISO that no job is building any more now says **Incomplete** on ISOs & Burn, not "Building…" for ever.
- Renaming an ISO, project or preset, and naming a model profile, uses a HoloBurn dialog instead of the browser's prompt.
- Phones: larger touch targets and no more overlapping lines in the disc log. Screen readers and keyboards: several fixes.
- **BD-R pictures were written to the wrong places.** A BD-R drive reorders bytes as it writes, so parts of the picture landed 2 to 3 cm away.
- A measured Blu-ray preset keeps full precision. Measure again if your picture came out twisted.
- **Burning is safer.** No second burn is queued behind a running one. An approved burn is refused if HoloBurn can see that the disc changed. A deleted or too large image is not burned. A drive that can't be checked refuses the burn.
- **The batch count is right.** A burn that wrote nothing no longer uses up a blank. A burn cut off by a server stop is logged. Calibration, rewritable and wrong-type discs are counted correctly.
- **A drive that stops answering** no longer leaves HoloBurn waiting, and Cancel stops a stuck burn or measurement.
- A DVD burn no longer opens the tray by itself. Closing the tray has a fallback (not tried on a real drive).
- A drive with "BD-RE" in its name no longer makes every disc look like BD-RE.
- **Damaged or unsaved files.** Damaged settings and batch files are kept or restored from a backup, and a full disk no longer wipes projects, libraries or keys.
- **Presets.** Saved BD-R, CD and calibrated presets show in the list. Presets are never overwritten, broken ones say why, and renaming or deleting one updates what used it.
- **Previews match the disc**, including 2D Art cropping and size, Zoetrope invert, frame order and dithering, Tilt pictures, swapped eyes and large models.
- **Models and pictures.** Fixed sample cubes with swapped eyes, repeating and tinted textures, see-through hair and leaves, 16-bit and camera-rotated pictures, depth "Black = Near" (run AI Depth again for maps made with it ticked), and partial or cut-off imports.
- **Projects** open and rebuild with the same pictures, shader, settings and Mixtape, and `.holoburn` files carry all of them.
- **Mixtape:** files no longer overwrite each other or vanish, rings follow the preset's disc size, and old files are cleared from a changed ISO.
- **Web app:** edits stay on the item you started them on, messages stay long enough to read, and lost connections and failed saves are shown.
- **Render worker:** 2D Art renders on it again, and a broken worker can no longer block the queue.
- Assistants report used discs and ignored arguments, and no longer count a graded disc twice.
- The depth model is one fixed version and its checksum is checked.
- AI generation retries a lost download, uses current default models and allows 30 minutes for a 3D model.

### Security

- **Other websites can't change anything in HoloBurn.** Behind a reverse proxy that answers "refused", pass on the `Host` header or set `HOLOBURN_PUBLIC_URL`.
- Prepared `.holoburn` and `.zip` files can't reach files outside the library or fill the disk. Imports, uploads, pictures and AI answers have size limits.
- Saved keys and tokens are no longer sent on after a redirect, shown in logs or returned by saving settings. A worker that isn't paired gets your token only after you agree.
- Revoking a key or setting it to Read Only also denies its burn requests. Keys can't use the AI provider test.
- Assistants can't cancel a burn or delete without a confirmation form, and an ISO clean-up names the discs.
- Logging out ends every login of that browser, and a new password or PIN resets known browsers.
- Settings and backups can only be read by the file owner, and imported files are never run as pages.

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

[Unreleased]: https://github.com/Tymec/holoburn/compare/v2.0.0...main
[2.0.0]: https://github.com/Tymec/holoburn/compare/v1.8.0...v2.0.0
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
