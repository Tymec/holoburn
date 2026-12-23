# AI assistants

You can let an AI assistant such as Claude Code or Cursor work in HoloBurn for you: import a model, set it up, build the disc and show you the preview. It connects over MCP, a standard way to give assistants tools. It can't burn a disc without your approval, with one exception: if you set **Ask before burning a rewritable disc** to **Never** and have no Burn PIN, it can burn a rewritable disc at once ([Settings](Settings.md#build-limits)).

## Connect one

1. Go to **Settings > Assistants & Worker** and press **+ New Key**.
2. Type a name, choose **Assistant (MCP)** and pick your **Agent**. Then press **Create Key**.
3. Copy the key now. HoloBurn only shows it once.
4. Paste the command or config that HoloBurn shows into your agent.

![The New Key dialog with name, type, access and agent](../assets/wiki-new-key.webp)

For Claude Code it looks like this:

```bash
claude mcp add --transport http holoburn http://localhost:8765/mcp --header "Authorization: Bearer hd_YOUR_KEY"
```

HoloBurn also has the steps for Codex, Cursor, VS Code and Antigravity. Any other client that supports MCP over HTTP works with the address ending in `/mcp` and the same header.

Then ask for something, for example:

> Make a hologram from the chess queen in my library. Level it, cut off the stand, use three views and show me the preview.

## Keys and access

| Access | What it can do |
|---|---|
| **Full Access** | Everything below, and ask for a burn. |
| **Read Only** | Look at the library, presets, ISOs, previews, jobs and the drive. It can't change anything. |

Give each assistant its own key, so you can **Revoke** one without breaking the others. When you revoke a key or set it to **Read Only**, the burns it still asks for are denied.

With full access, an assistant can import and edit assets, estimate depth, build every kind of disc, including the [test discs](Calibration.md#test-discs) (the `calibrate` tool takes `pattern: track-alignment` or `direction-test`), add Mixtape files, manage projects, batches and shaders, and change settings.

With a calibrated batch, discs are built with its measured preset. An assistant that wants another preset for the same kind of disc has to say so (`off_calibration: true`), and the approval window warns you about such an ISO. Scripts using the [REST API](REST-API.md) with a key follow the same rule: leave `preset` out to get the measured one.

## You approve every burn

1. The assistant asks to burn a disc.
2. If your agent supports forms and you have no [Burn PIN](Security.md#burn-pin), the question appears there. Otherwise a **burn request** button appears at the top of HoloBurn.
3. Check the ISO, the disc and the speed. Press **Approve & Burn** or **Deny**.

Set a Burn PIN if you want to be sure that only you can approve. Approvals then happen only in HoloBurn.

The approval window warns you if the image was burned before. An assistant can also ask for the tray to stay shut or open after this one burn (`eject_after`); **Eject When Finished** in Settings is only the default.

A request ends after 30 minutes without an answer. If the disc in the drive is not the one that was there when the assistant asked, HoloBurn refuses the burn and says so: put the first disc back, or let the assistant ask again. Checking a burn (the default `dry_run`: it only looks at the ISO and the drive and writes nothing) needs no approval. Assistants also have to ask before they delete something or cancel a running burn. If your agent has no forms, it cannot cancel a running burn: do that in HoloBurn. Ejecting the tray works like a burn: the assistant asks, you confirm in its form or in HoloBurn. This holds until **Test close** has worked on your drive: run Test eject and Test close once on the Drive & Calibrate page (see [Calibration](Calibration.md#set-up-your-drive)). After that an assistant can eject without asking, because the tray can be shut again by command. If a later Test close fails, or you tick **This drive can't close its tray**, the approval comes back. Scripts with a REST key follow the same rule for the tray. A script with a key cannot cancel a burn that is writing a disc at all: cancel it in HoloBurn. The tray never moves while a burn or another drive job is running: the answer names the job. `drive_info` has a `tray` field that says what was tested and whether an eject needs approval, and a `setup` field with the state of the drive setup (`no_drive`, `needs_setup`, `in_progress`, `complete` or `skipped`), `calibration_ready` (true once the setup is complete or skipped, or the tray was tested), what the drive writes (`capabilities`), its write `speeds` and the last test burn. The owner runs the setup in HoloBurn; an assistant only reads it. Closing the tray needs no approval. If the drive won't close on command, HoloBurn tells you to push the tray in by hand; while the tray is open `drive_info` shows no disc.

**Wrong arguments.** When a tool has several actions and an assistant sends an argument the chosen action does not use (for example good-disc counts while creating a batch), HoloBurn refuses the call and names the argument.

**Clean ISOs for you.** An assistant can ask what cleaning would free (`lookup` with `iso_cleanup`) and can clean (`delete` with type `isos`). Cleaning asks you in a form that names the discs, how many there are and how much room they take, and only deletes burned ISOs whose project can build them again (never test, calibration, hand-made or older ones). The setting **Delete the ISO after a successful burn** can be read by an assistant but only you can change it.

## Recognise a disc

`drive_info` reads the [disc ID](Disc-ID.md) of a used DVD in the drive (`read_disc_id`, on by default) and says which image and burn it is. It also returns `mid` (the media ID the drive reads), `media_id` (the one in a written disc's record) and `batch_match` (the batch that has this MID, or `null`; for a blank disc `null` means a new spindle). The `batch` tool takes `media_id`, `media` (`dvd` or `bdr`), and on create `in_drive` and `from_drive`, so an assistant can set up a batch for a new spindle. Assistants can then call `log_batch_outcome` for the right disc. A burn is logged and counted by itself, so they give the `entry_id` of that log entry (`lookup` with `what=batch`): without it, the disc would be counted twice. A disc that already carries an ID is refused for a new burn.

## See what they did

**See What Assistants Did in Activity** lists every call, who made it and the result. Turn on **Destructive Only** to see just deletions, burns, revoked or deleted keys and a removed password or PIN.

## Good to know

- A key limits what an assistant does through its tools. It doesn't protect HoloBurn from other people on your network. A [site password](Security.md) does.
- If HoloBurn runs behind a proxy and shows the wrong address, set `HOLOBURN_PUBLIC_URL`. See [Settings](Settings.md#container-settings).
- For your own scripts, use the [REST API](REST-API.md).
