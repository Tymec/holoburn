# REST API

Everything the web page does goes through a REST API, so you can use it from scripts too. The full list of addresses and fields is in your own HoloBurn at `http://localhost:8765/docs`.

For everyday tasks the [`holoburn` command](Command-Line.md) is easier. The API can change between versions. Check your scripts after an update.

## Get a key

1. Go to **Settings > Assistants & Worker** and press **+ New Key**.
2. Choose **Script (REST)** and the access level, then copy the key.

Send it with every request. Your script's calls then show up in **Activity** under its own name.

```bash
export HOLOBURN=http://localhost:8765
export KEY=hd_YOUR_KEY
curl -H "Authorization: Bearer $KEY" $HOLOBURN/api/library
```

## Example: from model to disc

Import a model. The answer contains the `id` of the new asset.

```bash
curl -H "Authorization: Bearer $KEY" \
  -F file=@queen.glb -F name="Chess queen" \
  $HOLOBURN/api/library/import
```

Build a hologram from it. The answer contains a job `id`, and the `output_dir` of the new ISO under `meta`.

```bash
curl -H "Authorization: Bearer $KEY" \
  -F name=queen-01 -F library_item_id=ASSET_ID \
  -F preset=verbatim-dvd-r-azo-43533 \
  -F views=3 -F turn=6 -F pitch=10 \
  $HOLOBURN/api/generate/hologram
```

Ask for the job until its `status` is `done`.

```bash
curl -H "Authorization: Bearer $KEY" $HOLOBURN/api/jobs/JOB_ID
```

Ask for a burn. Use the `output_dir` as `iso_id`.

```bash
curl -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"iso_id": "OUTPUT_DIR", "speed": 2}' \
  $HOLOBURN/api/burn-requests
```

Nothing burns yet. Someone has to press **Approve & Burn** in HoloBurn within 30 minutes, and enter the [Burn PIN](Security.md#burn-pin) if there is one.

## Useful addresses

| Request | What it does |
|---|---|
| `GET /api/library` | Lists the assets. |
| `GET /api/presets` | Lists the disc presets and their IDs. |
| `POST /api/generate/hologram` | Builds a 3D hologram. `tilt`, `art2d` and `zoetrope` work the same way. Hologram fields you leave out follow [Settings](Settings.md#defaults). A number outside its range, or a choice the disc does not know, gets a `400` that names the field and what it takes: nothing is changed quietly. |
| `POST /api/generate/diffraction-test` | Builds a test disc. Add `pattern=track-alignment` for the [Track Alignment Test](Calibration.md#track-alignment-test) (DVD-R only), or `pattern=direction-test` for the [Direction Test](Calibration.md#direction-test) (DVD-R only). The default is `rainbow`. |
| `GET /api/jobs/JOB_ID` | Shows the progress, result and log of a job. A job that is waiting has a `queue_position` (1 = next). |
| `POST /api/jobs/JOB_ID/cancel` | Stops a job. A key gets 403 for a burn that is writing a disc: cancel that in HoloBurn. Waiting jobs, test burns and other jobs can be cancelled. |
| `GET /api/outputs` | Lists the finished ISOs, each with its `disc_id`, its `project_id` and a `burn_warning` if it was burned before. |
| `GET /api/iso-cleanup` | How much room the ISOs take, which ones can be deleted because their project can build them again (burned ones; add `?include_unburned=true` for never-burned ones too), and how much that frees. Deletes nothing. Each ISO says why it is kept. |
| `DELETE /api/iso-cleanup` | Deletes those ISO files and keeps each disc's project, preview, disc ID and history. Add `?ids=a,b` to clean only some. Every ISO is checked again, and skipped with a reason if it has no project or a job uses it. |
| `GET /api/drive/info` | Shows the drive and the disc in it. Add `?read_disc_id=false` to skip reading the [disc ID](Disc-ID.md). `mid` is the media ID the drive reads, `media_id` the one in a written disc's record. `batch_match` is `{id, name, active, media_id, media}` for the batch that has this disc's MID, or `null`: for a blank disc with a MID, `null` means a new spindle. |
| `POST /api/batches` | Makes a batch and selects it. Form fields: `name`, `total`, `code`, `notes`, `media_id`, `media` (`dvd` or `bdr`), `in_drive`, and `from_drive` (read the media ID and kind from the disc in the drive). |
| `POST /api/batch` | Changes the active batch. Besides the counters it takes `media_id`, `media` and `code` (renames the batch; `RANDOM` gives a word code like `AMBER-1`), `archived` (`true` takes it out of the list, `false` brings it back) and `batch_id` (another batch than the active one). |
| `GET /api/drive/disc-id` | Reads the disc ID of the disc in the drive and says which image and burn it is. The answer includes `media_id` (the blank's media ID stored in the record, or `null`) and `batch_match`. |
| `GET /api/drive/tray-caps` | What the drive reports about opening and closing its tray, what was tested on it here, the tray state now, whether an eject needs approval, and the reason when the drive is busy. `drive_info` carries a short `tray` summary of it. |
| `GET /api/drive/setup` | The drive setup record: `state` (`no_drive`, `needs_setup`, `in_progress`, `complete`, `skipped`), `calibration_ready`, the `steps`, what the drive writes (`capabilities`: `writes`, `reads`, `no` or `unknown` per disc kind), its write `speeds`, stored `test_burns` and a one-line `summary`. It only reads the record. `drive_info` carries a short `setup` summary of it. |
| `POST /api/drive/setup` | Runs a setup action: `{"action": "scan"}` reads what the drive writes and its speeds (it never moves the tray or burns), `complete` (needs the tray test and a scan), `skip`, or `reset`. A key gets `403`: owner only. `409` while a burn or another drive job runs, `400` without a drive. |
| `POST /api/drive/tray-test` | Test eject or Test close (`{"action": "eject"}` or `"close"`). A key gets `403`: the owner runs these in HoloBurn, on the Drive & Calibrate page. |
| `POST /api/drive/tray-caps` | Marks the drive as unable to close its tray (`{"close_unsupported_manual": true}`). A key gets `403`: owner only. |

A build is refused before it starts when the line is full (status `429`) or the ISOs would use too much disk (status `409`). The `detail` says which limit and what to change. The owner sets both under [Settings > Build Limits](Settings.md#build-limits). With **Clean Old ISOs When Storage Is Full** set to **Always**, HoloBurn deletes old rebuildable ISOs and accepts the build instead of answering `409`.

## What a key can't do

- Open settings, backups, the activity log or the list of keys.
- Burn without approval.
- Eject the tray until Test close has worked on your drive (`POST /api/drive/eject` answers `403`). The owner runs Test eject and Test close once, on the Drive & Calibrate page. After a Test close that works, a key can eject without approval. A failed Test close, or the owner ticking "This drive can't close its tray", brings the approval back.
- Move the tray while a burn, a calibration or another drive job is running. `POST /api/drive/eject` and `/close` answer `409` and name the job ("A burn is running (job ...); the tray stays shut until it finishes."), for every key and for the web page.
- Run the tray tests or change the "can't close" flag.
- Change anything, if it is a **Read Only** key.

Closing the tray needs no approval. If the drive ignores the normal close command HoloBurn sends it a SCSI load command, and if that fails too the answer asks you to push the tray in by hand.

**A key is not a lock.** Without a [site password](Security.md), HoloBurn answers requests without a key too. With one, every request needs a key, except `GET /healthz`.
