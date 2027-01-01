# Mock drive, test burns and bug-bash kit

Status: design, not built (backlog M10.2, M10.3, M10.6). Written 2026-12-17 from a survey of the code at `8e238a7`.

HoloBurn talks to one optical drive. Testers without a drive (bug-bash agents, CI, people on Windows and macOS) can only see half of the app today: every drive panel says "No disc drive at /dev/sr0", the burn and calibration buttons are refused, and the batch, disc ID and tray flows are never exercised. This spec adds:

1. **One seam** (`DriveBackend`) that every hardware call goes through, with a real and a mock implementation.
2. **A mock drive** with scripted drives, discs, timings and failures, driven from a `/mock` page, an API and scenario files.
3. **Seed scenarios** that reset the data folder to a known state, and **a catalogue of fake assets**.
4. **Test burns (laser off)** for owners with a real drive: what exists, what is wrong with it, what to change.
5. **A first-run Drive Setup wizard** (M10.3) and how the mock covers it.
6. **Safety rules**, **work packages** and **a guide for bug-bash agents**.

Line numbers are for `app/server.py` unless another file is named. They move; the function names are the stable reference.

---

## 1. Survey: every place that touches the drive or a burn tool

### 1.1 Drive and media probing

| Where | What it does | Hardware |
|---|---|---|
| `DISC_DEVICE` :51, `_require_drive()` :54 | `Path(DISC_DEVICE).exists()` decides "is there a drive" | device node |
| `_probe_drive_snapshot()` :1710 | runs `python3 -m discprobe info --drive DISC_DEVICE` and `dvd+rw-mediainfo DISC_DEVICE` (8 s timeout), parses model, profile, MID, write-speed descriptors, free sectors, blank/no-disc, then `bluray.analyze_drive_media()` (guardrail) | 2 subprocesses |
| `drive_info()` :1816 (`GET /api/drive/info`) | `exists()` check, probe under `DRIVE_LOCK`, `remember_model`, disc-ID read, updates the batch's `in_drive` | via the above |
| `read_drive_disc_id()` :1381, `_read_disc_id_locked()` :1330, `_read_drive_tail()` :1323 | reads the last sectors of the disc in a killable child process | `disc_id.read_tail_killable()` (`app/disc_id.py`:237) -> `read_tail()` :212 (`blockdev --flushbufs`), `read_tail_sg()` :186 (SG_IO READ CAPACITY/READ), `_device_size()` :144 (`blockdev --getsize64`) |
| `tray_caps.read_reported()` (`app/tray_caps.py`:56) | parses `/proc/sys/dev/cdrom/info` (`INFO_FILE` :15) for "can open/close/lock tray" | procfs |

### 1.2 Tray

| Where | What it does | Hardware |
|---|---|---|
| `_tray_status_sync()` :2205, `_tray_status()` :2219 | `CDROM_DRIVE_STATUS` ioctl -> open / closed / not_ready / None | ioctl |
| `_tray_command()` :2466 | `eject DEV` or `eject -t DEV`; on failure `_sg_close_tray_sync()` :2445 -> `_sg_start_stop_sync()` :2391 (SG_IO START STOP UNIT), `_sg_node_for()` :2435 (sysfs) | subprocess + SG_IO |
| `_wait_tray_shut()` :2495, `_run_tray()` :2508 | close verification loop, records results in `tray_caps.json` | via the above |
| `_tray_caps_view()` :2223, `drive_tray_caps()` :2266, `drive_tray_caps_set()` :2272, `drive_tray_test()` :2284, `drive_tray()` :2313 | the endpoints (`/api/drive/tray-caps`, `/api/drive/tray-test`, `/api/drive/{eject,close}`) | via the above |
| `_run_job()` :1582 | auto-eject after a growisofs burn (`meta.eject_with_helper`) | `_run_tray("eject")` |
| `assistants_api._approve_eject()` (`app/assistants_api.py`:299), `mcp_burn` `drive_tray` (`app/mcp_burn.py`:345), `mcp_tools.t_drive_tray` (`app/mcp_tools.py`:974) | approval paths; all end in `call_endpoint(srv.drive_tray, ...)` | via the endpoint |

### 1.3 Burning

| Where | What it does |
|---|---|
| `burn_iso()` :4935 (`POST /api/burn`) | key/approval gate, Burn PIN (`site_auth.guard_real_burn`, `app/site_auth.py`:510), guardrail probe + fresh disc-ID read (skipped for `dummy`, :4975), builds the `growisofs` (:5013, :5024) or `xorriso -as cdrecord` (:5027) command, `dummy` forces xorriso + `-dummy` (:5008, :5040), `start_job("burn", ..., uses_drive=True)` |
| `_run_job()` :1486 | `asyncio.create_subprocess_exec(*job.cmd)` :1514, streams stdout by `\n`/`\r` into `job.emit`; `_prepare_burn_serial()` :558 swaps a per-burn serial into the ISO tail first, `_release_burn_serial()` :587 takes it out after |
| `cancel_job()` :5108 | `job._proc.terminate()` |
| `_drive_rejected_media()` :1081, `REJECTED_MEDIA_MARKERS` :1078 | a failed burn whose log says "media is not recognized" does not use up a blank |
| `_record_burn_in_batch()` :1100 | counts good/void in the active batch (skips `dummy`, rejected media, other media type) |
| `_maybe_delete_iso_after_burn()` :4693 | skips `dummy` |
| `assistants_api` approve -> `burn_iso(dummy=False)` (`app/assistants_api.py`:268); `mcp_burn.t_burn_iso()` (`app/mcp_burn.py`:391): `dry_run` (check only, default) and `simulate` (laser off, `dummy=True`) | MCP and REST burn requests |
| UI: `#burn-dummy` (`app/static/index.html`:3096), `app.js`:1851, :2038, :2112-2145 (confirm dialog), :726 (cancel dialog), `parseProgressFromLine()` :709 (first `NN%` in a log line is the progress bar) | |

### 1.4 Calibration

| Where | Command | Drive |
|---|---|---|
| `calibrate_random()` :2917 | `discprobe random --output CALIB_DIR/random.iso.part` (about 4.5 GB) | no |
| `calibrate_timing()` :2926 | `discprobe timing --drive DEV [--speed]` | yes |
| `calibrate_geo()` :2936 | `discprobe geo --drive DEV [--speed]` (writes `CALIB_DIR/results/geo-*`) | yes |
| `calibrate_export()` :2946 | optional `tools/geo_polyfit.py` via blocking `subprocess.run` (:2966), then `discprobe disexport --geo latest --output PRESETS_DIR/<slug>.json` | no |
| `_run_job()` :1609 | a finished export marks the active batch calibrated | |
| `calibrate_status()` :2887 | lists `results/geo-*`, `timing-*` | no |

All of them use `discprobe_env()` :639, which puts `DISC_PROBE_DIR` first on `PYTHONPATH`.

### 1.5 What is not hardware but must still be controlled in mock mode

- `mixtape.verify_iso_with_xorriso()` (`app/mixtape.py`:999): reads an ISO file only. Stays real.
- ISO generators (`holostudio3d`, art2d solver, render worker): CPU only. Stay real (that is where many bugs are), see §6.4 for disk use.
- Paid or external network calls: `ai_gen` (image and 3D providers, spends the owner's credits), Hugging Face depth API, Sketchfab/URL import, render worker. See §6.3.

### 1.6 Already covered by the endpoint layer

MCP tools reach the drive only through server endpoints (`call_endpoint(srv.drive_info / drive_tray / burn_iso / calibrate_*)`), so a backend swap under the endpoints covers MCP, REST keys and the web UI at once. Tests today fake the drive by monkeypatching `DISC_DEVICE`, `_sg_close_tray_sync`, `_sg_node_for`, `_run_tray`, `fcntl`, `tray_caps.INFO_FILE` (see `tests/conftest.py`, `tests/test_tray_close.py`). After the seam they patch one object instead.

---

## 2. The seam: `DriveBackend`

New module `app/drive_backend.py`. Every function in §1.1-1.4 that touches hardware calls the backend; nothing else in the app opens the device, runs `eject`, `growisofs`, `xorriso -as cdrecord`, `dvd+rw-mediainfo` or `discprobe` with `--drive`.

```python
class DriveBackend(Protocol):
    name: str                                  # "real" | "mock"
    device: str                                # what the UI shows ("/dev/sr0" or "mock:/dev/sr0")

    def present(self) -> bool                  # replaces Path(DISC_DEVICE).exists()
    async def probe_raw(self) -> tuple[str, str]   # (discprobe info text, dvd+rw-mediainfo text)
    def proc_cdrom_info(self) -> str           # text of /proc/sys/dev/cdrom/info
    def tray_status(self) -> Optional[int]     # CDS_* or None (sync; called via to_thread)
    async def tray_command(self, action) -> dict   # {"ok", "output"} incl. the SG_IO fallback
    def read_tail(self, timeout: float) -> bytes   # last READ_SECTORS of the disc, bounded
    def job_command(self, kind: str, cmd: list[str]) -> list[str]   # see below
    def env(self) -> dict[str, str]            # replaces discprobe_env() for drive jobs
```

- **Text, not dicts.** `probe_raw()` returns the raw tool output, so the mock exercises the parser in `_probe_drive_snapshot()` and `bluray.analyze_drive_media()`. The parsing stays in server.py.
- **Commands are wrapped, not replaced.** `burn_iso()` and the calibration endpoints still build the real command line (so its bugs stay visible). `_run_job()` calls `backend.job_command(job.kind, job.cmd)` right before `create_subprocess_exec`. `RealBackend` returns it unchanged. `MockBackend` returns `[sys.executable, "-m", "mock_drive.burner", "--", *cmd]` (or `mock_drive.discprobe` for `discprobe` commands). The fake is a real child process, so log streaming, `\r` progress lines, cancel via `terminate()`, return codes, `_release_burn_serial(burner_running=...)` and `_drive_rejected_media()` all run their real code.
- **Selection:** `backend = MockBackend(...) if os.environ.get("HOLOBURN_MOCK") == "1" else RealBackend(DISC_DEVICE)`, once, at import, right after `DATA_DIR` is set (before the `mkdir` loop at :279). Any other value ("true", "yes") is refused with an error at start, so nobody believes the mock is on when it is not, or the reverse.

### 2.1 Functions that move behind the seam

| Today | Becomes |
|---|---|
| `Path(DISC_DEVICE).exists()` in `_require_drive` :55, `_read_disc_id_locked` :1335, `read_drive_disc_id` :1385, `drive_info` :1821/:1825, `_tray_caps_view` :2225 | `backend.present()` |
| the two `create_subprocess_exec` calls in `_probe_drive_snapshot` :1712-1739 | `backend.probe_raw()`; parsing from :1741 stays |
| `disc_id.read_tail_killable(DISC_DEVICE, ...)` in `_read_drive_tail` :1326 | `backend.read_tail(DISC_ID_READ_TIMEOUT_S)` (RealBackend calls `read_tail_killable`) |
| `tray_caps.read_reported(DISC_DEVICE)` in `_tray_summary` :2187, `_tray_caps_view` :2248 | `tray_caps.parse_info(backend.proc_cdrom_info(), backend.device)` |
| `_tray_status_sync` :2205 | `RealBackend.tray_status()`; `_tray_status()` calls the backend |
| `_tray_command` :2466 with `_sg_close_tray_sync` :2445, `_sg_start_stop_sync` :2391, `_sg_node_for` :2435, `SgIoHdr` :2343 | move into `RealBackend.tray_command()`; `_run_tray` (verification and `tray_caps` records) stays in server.py and is shared by both backends |
| `create_subprocess_exec(*job.cmd, env=discprobe_env())` in `_run_job` :1514 | `*backend.job_command(job.kind, job.cmd)`, `env=backend.env()` |
| `subprocess.run(geo_polyfit.py)` in `calibrate_export` :2966 | runs through `backend.job_command("calibrate-polyfit", ...)` too (mock writes a correction file) |

Not moved: `forget_disc_id_read`, `DRIVE_LOCK`, `drive_busy_reason`, `tray_caps.TrayCapsStore`, batch accounting, burn command construction. They are app logic and must run unchanged in mock mode.

WP1 does this extraction with **no behaviour change**: the existing tests pass, and the tray tests change only their patch target.

**WP1 done (2026-12-17):** `app/drive_backend.py` (`DriveBackend`, `RealBackend`, `get_backend()`/`set_backend()`); `device`, `env` and `cwd` are read at each call, so a patched `DISC_DEVICE` still works. The SG_IO close code and `_tray_status_sync` moved there; tests patch `drive_backend._sg_close_tray_sync` / `_sg_node_for` / `drive_backend.fcntl`. Not yet behind the seam: `bdr_calibration.read_capacity_sectors()` and `bdr_calibration.subprocess_runner()` (BD-R calibration, added after this spec), for WP2.

---

## 3. The mock drive

Package `app/mock_drive/` (only imported when `HOLOBURN_MOCK=1`, except by tests):

| File | Content |
|---|---|
| `state.py` | `MockState`: JSON in `DATA_DIR/mock/state.json`, guarded by `fcntl.flock` on `state.lock` (the server and the fake child processes both change it) |
| `profiles.py` | drive profiles and disc types (data, below) |
| `render.py` | turns state into `discprobe info` text, `dvd+rw-mediainfo` text and `/proc/sys/dev/cdrom/info` text |
| `backend.py` | `MockBackend` |
| `burner.py` | fake `growisofs` / `xorriso -as cdrecord` (child process) |
| `cdrdao.py` | fake `cdrdao write` / `simulate`, started by `burner.py` (audio CD with a picture, `native-playback.md`) |
| `discprobe/__main__.py` | fake `discprobe random|timing|geo|disexport|info` (child process) |
| `api.py` | `APIRouter` for `/api/mock/*` and the `/mock` page |
| `scenarios/*.json` | scenario files (§3.6) |
| `fixtures/*.txt` | captured real tool output (WP0) that `render.py` fills in |

### 3.1 State

```json
{
  "version": 1,
  "speed": 20,
  "drive": {"profile": "pioneer-bdr-ud03", "connected": true, "tray": "closed", "slot": "disc-3", "busy_until": 0},
  "discs": {
    "disc-3": {"type": "dvd-r", "mid": "MCC 03RG20", "state": "blank", "label": "Verbatim AZO #12",
               "written_sectors": 0, "tail": null, "unreadable": false}
  },
  "faults": {"burn": null, "tray_close": null, "probe": null, "read_tail": null, "calibration": null},
  "events": []
}
```

- `drive.tray`: `open | closed`. `drive.slot`: the disc in the tray (may be set while the tray is open: the disc sits in the open tray).
- `discs[*].state`: `blank | appendable | finalized | partial` (a burn that died midway) `| damaged`.
- `discs[*].tail`: base64 of the last `READ_SECTORS` the burner wrote (see 3.4). `read_tail()` returns it.
- `events`: the last 200 mock actions with time and source (UI, API, scenario, burner), shown on `/mock` and returned by the API, so a tester can say exactly what happened.

### 3.2 Drive profiles

| id | model / fw / bus | Media it writes | Tray | Write speeds | Why it exists |
|---|---|---|---|---|---|
| `pioneer-bdr-ud03` | `PIONEER BD-RW BDR-UD03` 1.14 USB | CD, DVD±R(W), DVD±R DL, BD-R/RE (SL, DL) | eject works; `/proc` says "can close tray: 1"; `eject -t` fails with `eject: unable to load tray: No such file or directory` (wording to be checked in WP0); SG_IO close answers `sense key 0x5 (illegal request), ASC/ASCQ 24/00`; the tray never moves | DVD-R 2,4,6,8; BD-R 2,4,6 | the owner's drive and its known quirks (M5.9) |
| `lg-gh24nsd5` | `HL-DT-ST DVDRAM GH24NSD5` LG00 SATA | CD, DVD±R(W), DL, DVD-RAM; no BD | eject and close work | DVD-R 4,8,16,24 | the drive that "just works": every success path |
| `asus-sdrw-slim` | `ASUS SDRW-08D2S-U` B901 USB | CD, DVD±R(W); no DL write | eject works, no motor: close fails, `/proc` says "can close tray: 0" | DVD-R 4,8 | the kernel admits it cannot close |
| `slot-loader` | `MATSHITA DVD-RAM UJ8C2` 1.00 | DVD | no tray: eject spits the disc out (`tray` goes to `open` with `slot: null`), close is not supported, `CDROM_DRIVE_STATUS` returns `None` | DVD-R 8 | "tray state cannot be read" path (`_tray_caps_view`, `drive_tray_test` :2301) |
| `flaky-usb` | `PIONEER BDR-XD07B` 1.03 USB | like UD03 | works | BD-R 2,4,6 | default for fault scenarios: disconnects, slow probes |
| `none` | no drive | | | | `present()` is false: the "no drive" UI |

Profiles are data (`profiles.py`), so a tester can add one in a scenario file. A profile from a scenario is kept in the state file (`profiles`), so the burner process and a restarted server know it too, and exporting the scenario includes it. Each profile also carries the strings the mock prints for its errors, so UD03 errors look like UD03 errors.

### 3.3 Disc types

| id | Profile text (`Current profile:`) | MID | Notes |
|---|---|---|---|
| `dvd-r` | DVD-R Sequential | `MCC 03RG20` (Verbatim AZO) | the main case; 2,298,496 sectors |
| `dvd-r-cmc` | DVD-R Sequential | `CMC MAG. AM3` | another spindle: a second MID for M8.35 new-spindle detection |
| `dvd+r` | DVD+R | `MCC-004-00` | no laser-off test (§5) |
| `dvd-rw`, `dvd+rw` | DVD-RW Restricted Overwrite / DVD+RW | `MCC 01RW11n9`, `MKM-A02-00` | rewritable path (`tests/test_rewritable_dvd.py`) |
| `dvd-ram` | DVD-RAM | `MXL RG04` | guardrail info |
| `dvd+r-dl` | DVD+R Double Layer | `MKM-003-00` | dual layer |
| `bd-r-htl` | BD-R Sequential (SRM) | `CMCMAG/BA5/0` | BD-R burns; MID readable when written (backlog M8.35 note) |
| `bd-r-lth` | BD-R Sequential (SRM), LTH in mediainfo | `RITEK/BR3/0` | guardrail LTH case |
| `bd-re` | BD-RE | `VERBAT/IMf/0` | |
| `bd-r-dl` | BD-R Sequential (SRM), 2 layers | `VERBAT/IMk/0` | 50 GB |
| `cd-r`, `cd-rw` | CD-R / CD-RW | ATIP text | "this is not a DVD" paths |
| `written-holoburn` | DVD-R, finalized | `MCC 03RG20` | `tail` = a disc-ID record of a seeded output (stamped, matches history) |
| `written-unknown-id` | DVD-R, finalized | | stamped with an ID that no output or history knows |
| `written-foreign` | DVD-R, finalized | | a movie disc: not stamped |
| `written-bd` | BD-R, finalized | `CMCMAG/BA5/0` | not stamped: a BD-R without a movie has no disc ID |
| `unreadable` | DVD-R | | `read_tail` times out (`unreadable` status) |
| `scratched` | DVD-R, finalized | | geo calibration reports medium errors 3/11/05 |

Free sectors, capacity and the guardrail fields come from the type; a scenario can override any field.

### 3.4 Behaviour

- **Probe:** `probe_raw()` sleeps `probe_s / speed` (base 2.5 s, profile override), then renders text. With the tray open the drive reports no disc (`TRAY_CLOSE_HELP` says so). After a tray close the first probe within 3 s (scaled) reports "not ready", like a real drive spinning up.
- **Tray:** eject takes 1.5 s, close 2 s (scaled). `CDROM_DRIVE_STATUS` follows `drive.tray` and `slot`. The UD03 profile reproduces M5.9 exactly: `eject -t` text error, SG fallback error, and `_run_tray` then records close as failed. A `tray_close` fault `still_open` makes the command succeed but the tray stays open, which exercises `TRAY_STILL_OPEN` and the 15 s verify loop (`TRAY_VERIFY_S`, scaled through the backend's sleep).
- **Burn (`burner.py`):** parses the real command line it wraps (growisofs `-Z dev=iso`, `-speed=N`, `-use-the-force-luke=...`, or xorriso `dev=`, `speed=`, `-dummy`, `-eject`, ISO path). It checks the disc in the slot (blank, right type, room for the ISO; a used rewritable disc is refused by growisofs without `-use-the-force-luke=tty`, and a used CD-RW without `blank=`) and prints the real tool's lines from the WP0 transcripts: header, then progress lines with `\r` at the profile's speed (1x DVD = 1385 kB/s, 1x BD = 4495 kB/s; a 4.7 GB DVD at 2x is 28 min real, 85 s at speed 20), then the closing lines (`builtin_dd: ... flushing cache`, `closing track/disc`, `reloading tray` is not printed because of `notray`). At the end it copies the ISO's last `READ_SECTORS` sectors into `disc.tail`, sets `state: finalized` and `written_sectors`. It reads only the tail of the ISO, never the 4.7 GB. With `-dummy` it prints the simulation lines and changes nothing on the disc. With `-eject` it opens the tray at the end.
- **Disc ID end to end:** because `_prepare_burn_serial()` puts the serial into the ISO before the child starts and the burner copies the tail, the disc in the mock drive carries the real disc ID and serial, and `GET /api/drive/disc-id` then finds the burn in the batch history. This tests M5.8 without a drive.
- **Calibration (`mock_drive/discprobe`):** `random` writes a sparse file of the real size (`truncate`) with a 1 MB random head, prints progress, honours `--output`. `timing` and `geo` need the calibration disc (written with `random.iso`) in the drive, run 2 and 5 minutes (scaled), print the 22 geo points from a fixture, and write `results/timing-*` / `results/geo-*/summary.json` in the format disexport reads. `disexport` writes a preset JSON derived from the built-in AZO preset with the track pitch moved by a small, seeded amount (plausible, never identical), so the preset list, `calibrated_preset`, `preset_mismatch()` and "measured" labels all behave. `--media bd --bd-zones 25` (M10.5) is accepted. `info` prints the profile's drive text (used by `probe_raw`, also usable from a shell).
- **Speed multiplier:** `state.speed`, default 20, range 1 (real time) to 200, set on `/mock`, by API, by scenario, or env `HOLOBURN_MOCK_SPEED`. Every mock delay is `base / speed`. Speed 1 exists so a tester can check the "this takes 28 minutes" texts and the queue during a long burn.

### 3.5 Failure injection

Each fault is set on `/mock` or by API, applies once (`"once": true`, default) or until cleared, and is logged in `events`.

| Fault | Where | What the app sees | Expected app behaviour to check |
|---|---|---|---|
| `no_media` | probe | "finds no disc" | burn refused "No disc detected"; batch `in_drive` false |
| `media_not_recognized` | burner, at start | `:-( media is not recognized as recordable DVD: 9` (growisofs wording from WP0) and rc 1 | job failed; blank NOT used up (`_drive_rejected_media`) |
| `usb_disconnect@P` | burner at P %, then backend | write error line (`:-[ WRITE@LBA=...h failed with SK=4h/ASC=08h/ACQ=03h]` style), rc 255; `connected: false` so `present()` is false until "Reconnect" | job failed, batch counts a void, disc `partial`, drive panel shows no drive, tray buttons say why |
| `slow_burn xF` | burner | progress F times slower than the profile | ETA texts, queue position, other jobs wait |
| `stall@P` | burner | stops printing at P % and never exits | the Cancel path, `terminate()`, cancel dialog, void count |
| `buffer_underrun@P` | burner | real-looking underrun error, rc 1 | void |
| `verify_fail` | read_tail after a burn | tail unreadable or a different tail | disc-ID read says unreadable or "unknown ID" (HoloBurn has no separate post-burn verify step today; see open questions) |
| `tray_close: refuse` | tray | command error (profile text) | close recorded failed, `eject_needs_approval` stays true |
| `tray_close: still_open` | tray | command ok, tray stays open | `TRAY_STILL_OPEN` message after the verify loop |
| `eject_fail` | tray | `eject: unable to eject` | eject recorded failed; MCP `drive_tray` error |
| `tray_status_none` | tray | ioctl returns None | "cannot read the tray state" message |
| `probe_hang S` | probe | probe takes S s | drive panel busy, `DRIVE_LOCK` held, other drive actions wait or say busy |
| `read_tail_timeout` | read_tail | timeout | `unreadable` status and its cache (`DISC_ID_FAIL_CACHE_S`) |
| `geo_medium_error` | discprobe geo | `medium error 3/11/05` lines, rc 1 | calibration failure text (M10.5) |
| `disk_full` | discprobe random | `No space left on device` | random.iso part file removed, clear error |
| `busy_drive` | backend | the device is opened by "another program" | app error text for EBUSY |
| `drive_hang` | probe, tray, read_tail | no command comes back; a read cannot be killed (`StuckRead`). Unplugging and reconnecting the drive clears it and changes `identity()` | "Drive not answering" (`app/drive_health.py`), no further commands, burn refused in bounded time, Check Again and replug recovery |

The scenarios `drive-hang` (stays hung until reconnected) and `drive-hang-replug` (unplugged after 60 s, reconnected after 70 s) start in this state. `probe_hang` with a short time is the opposite case: slow, but no alarm.

### 3.6 Control API, `/mock` page and scenario files

All routes exist only when `HOLOBURN_MOCK=1` (the router is not included otherwise, so they are 404 on a real install). They are web-UI only: a request with an assistant key gets 403, like the tray tests (:2286), so an agent under test cannot cheat through MCP. `mcp_tools` endpoint map lists them as "excluded: mock only" so `tests/test_mcp_parity.py` stays green.

| Route | Does |
|---|---|
| `GET /api/mock/state` | the whole state, profiles and disc types |
| `POST /api/mock/drive` | `{"profile"}`, `{"connected": bool}` |
| `POST /api/mock/tray` | `{"action": "open"|"close"|"push_in"}` (push_in = by hand; works on every profile) |
| `POST /api/mock/disc` | `{"insert": {"type": ..., overrides}}` or `{"insert_id"}` (from the desk), `{"remove": true}` (only with the tray open), `{"flip_state": ...}` |
| `POST /api/mock/fault` | `{"name", "args", "once"}`; `DELETE /api/mock/fault/{name}` |
| `POST /api/mock/speed` | `{"speed": 1..200}` |
| `POST /api/mock/scenario` | `{"name"}` or a scenario JSON body: resets mock state and, if `"seed"` is in it, the data folder (§4) |
| `GET /api/mock/events` | the event log |
| `GET /mock` | one page: drive (profile, connected, tray with a drawing of open/closed), disc in tray, a "desk" of discs to insert, faults with one-click buttons, speed slider, scenario picker, event log. Plain HTML + a small script, the app's CSS tokens. Linked from the banner. |

**Scenario file** (`app/mock_drive/scenarios/<name>.json`, or posted):

```json
{
  "name": "ud03-first-burn",
  "description": "Owner's drive, blank AZO DVD-R in the tray, nothing tested yet",
  "seed": "fresh-install",
  "speed": 20,
  "drive": {"profile": "pioneer-bdr-ud03", "tray": "closed"},
  "desk": [{"id": "d1", "type": "dvd-r"}, {"id": "d2", "type": "bd-r-htl"}],
  "slot": "d1",
  "faults": [{"name": "usb_disconnect", "args": {"at": 63}, "once": true}],
  "script": [{"after_s": 30, "do": "tray", "args": {"action": "open"}}]
}
```

`script` (optional) runs timed actions, for "the user pulls the disc while the probe runs" cases. The same file loads with env `HOLOBURN_MOCK_SCENARIO=<name>` at start.

### 3.7 MOCK banner

- `GET /api/mode` returns `{"mock": true, "scenario": "...", "speed": 20}` (also on a real install, with `mock: false`).
- `index()` :1702 already rewrites `index.html`: in mock mode it also inserts a fixed top banner "MOCK DRIVE: nothing is burned. Scenario: <name>, speed x20. Open mock controls", so the banner shows even if app.js fails. Striped, high contrast, in both themes, not dismissable, and it adds `body.mock` so the layout gets room for it (a layout bug the bug bash should look for too).
- Drive panels show the device as `mock:/dev/sr0`. Every burn job title gets the prefix `[MOCK]`, and the first log line says `[mock] no laser, no disc: this is the mock drive`.
- The page `<title>` gets "(mock)".

---

## 4. Seed scenarios

A seed **replaces** the data folder content (settings, batches, presets, library, outputs, projects, Mixtape staging, tray_caps, mock state) with a named scenario. It runs:

- `POST /api/mock/seed {"scenario": "..."}` (mock mode only, refused while any job is queued or running), or
- `python -m mock_drive.seed <scenario> --data-dir DIR` (refuses a folder that is not empty and has no mock marker, §6).

It builds library items through the same import code the API uses (`/api/library/import` handler, called in process), so seeded items look like real ones. Outputs are written directly: a folder `YYYYMMDD-HHMMSS_<slug>` with `meta.json`, `project.json`, preview PNGs from the asset, and a **sparse** ISO of the right size (`truncate` to 2,298,496 x 2048 bytes for DVD) stamped with `disc_id.stamp_iso()`. Sparse files use almost no disk but count fully toward "Max ISO storage", which is wanted (one scenario fills it). Batch history entries are written through `_save_batches_store()` with timestamps spread over the past weeks and `output_id` / `disc_id` / `disc_serial` links that match the outputs.

| Scenario | Content |
|---|---|
| `fresh-install` | Default settings, one default batch "My discs" (50, nothing burned, uncalibrated), empty library except the built-in samples, no outputs, `tray_caps` untested. Drive `pioneer-bdr-ud03`, tray closed, no disc; a blank `dvd-r` on the desk. First-run and empty-state bugs. |
| `mid-project` | One calibrated AZO DVD-R batch (50: 6 good, 2 void, 1 calibration, history with labels), measured preset installed, 8 library assets (cube, torus, figure, photo + depth, SBS pair, line art, zoetrope frames, a Mixtape audio set), 4 outputs (1 burned twice: re-burn warning), 3 projects (one owner-saved, two `auto`), Mixtape staging half full. A blank in the drive. |
| `power-user` | Three spindles: Verbatim AZO DVD-R (calibrated, 50, 31 used, long history incl. good/bad/void/calibration and notes), CMC DVD-R (calibrated with its own preset, 25, 3 used), Verbatim BD-R HTL (`calibrated_preset` a BD-R preset, 10, 4 used). 25 assets, 20 outputs (DVD and BD-R, some deleted ISOs with history only), 12 projects, a full Mixtape, Burn PIN set (PIN `2468`, written in the scenario description), `tray_caps` tested (close failed, UD03), two assistant keys with Activity entries. |
| `empty-spindle` | Active batch with 50 total, 49 good + 1 void (remaining 0), plus an "almost empty" batch (2 left), plus an uncalibrated new batch; a stamped written disc in the drive. "Out of discs" and "this disc is already burned" paths. |
| `bd-r-user` | Only a BD-R batch and BD-R outputs; drive with a `bd-r-htl` blank; DVD presets hidden. |
| `cd-spindle` | A CD batch of 10 (not calibrated), a blank 80 minute `cd-r` (ATIP 359,846, packet free 295,232) in the BDR-UD03, a 74 minute `cd-r-74` and a DVD-R on the desk. CD 2D-only paths (docs/specs/cd-support.md). |
| `everything-broken` | Settings with odd but valid values (queue limit 1, ISO storage limit 5 GB already exceeded by sparse ISOs), an output with a missing ISO, an output still marked BUILDING, a `.part` file, a project pointing at a deleted asset, a batch history entry pointing at a deleted output, a preset file the app cannot parse, `tray_caps` with close failed and the manual override on, drive `flaky-usb` with the `usb_disconnect@40` fault armed, an `unreadable` disc in the tray. Every recovery path and error text. |

Every scenario writes `DATA_DIR/.holoburn-mock` (§6) and `DATA_DIR/mock/seeded.json` (name, time, seed version). Seeds are deterministic (fixed random seed), so two agents on the same scenario see the same IDs and can compare reports.

---

## 5. Fake asset catalogue

Script `scripts/mock_assets/make_assets.py` generates everything into `scripts/mock_assets/out/` plus `catalogue.json` (file, kind, size, how it was made, suggested scenario). Synthetic only (numpy, Pillow, trimesh, ffmpeg `lavfi`), no downloads, CC0 by construction, deterministic, under 6 MB in total. It runs in the app image (it has Python, trimesh and ffmpeg; sox is not installed, ffmpeg's `aevalsrc`/`sine` are enough). Seeds and testers use the same files.

| File | Kind | How | Suggested scenario |
|---|---|---|---|
| `cube.obj` | model | trimesh box, 12 faces | "smallest possible hologram; 3 copies on one disc" |
| `torus.stl` | model | trimesh torus, ~4k faces | "torus at 26 mm, then move it to the rim until the disc-ID warning shows" |
| `figure.glb` | model | spheres and capsules merged (head, body, arms, legs), vertex colours | "a figure covering the whole disc (Whole Disc card)" |
| `santa.glb` | model | the figure in red/white with a cone hat | "santa hologram plus the Christmas jingle as a Mixtape for a music player" |
| `thin-plate.obj` | model | 40 x 30 x 0.2 mm box | "near-flat model: auto-level and depth range edge cases" |
| `big-mesh.ply` | model | subdivided icosphere, 300k faces | "optimize / decimation prompt, preview quality setting" |
| `broken.obj` | model | truncated file | "import error text" |
| `photo-orb.png` + `photo-orb-depth.png` | image + depth | rendered gradient sphere and its true depth | "photo with depth map, 3 views" |
| `photo-street.jpg` | image | procedural perspective grid, no depth | "estimate depth (local) on a photo" |
| `sbs-cubes.png` | SBS pair | two renders of the cube with 6 degrees between them | "SBS import, swap eyes" |
| `lineart-star.png`, `lineart-text.png` | line art | Pillow, 1-bit, 2048 px | "2D Art at full disc; 2D Art with tiny text" |
| `lineart-wide.png` | line art | 8:1 aspect | "extreme aspect ratio layout" |
| `zoe-16/frame-01..16.png` | frame set | a ball bouncing, 16 frames | "zoetrope with 16 frames" |
| `zoe-60.gif` | animation | 60 frames | "zoetrope with too many frames" |
| `tilt-4/*.png` | tilt set | four arrows | "tilt with 4 angles" |
| `jingle.wav`, `jingle.mp3` | audio | ffmpeg `aevalsrc`: an original eight-bar bell melody, no existing tune (sines with decay, sleigh-bell noise bursts), 20 s | "Christmas-like music for a music player, next to the santa hologram" |
| `tone-440.flac` | audio | 440 Hz, 5 s | "Mixtape with a FLAC that must be converted" |
| `long-mix.flac` | audio | 18 h of 8 kHz mono near-silence with a click each minute: FLAC stores it in about 2 MB, but at the lowest Mixtape bitrate (96 kbps) it needs about 780 MB, more than the ring holds (WP6 checks this against `mixtape_media`'s fit; if the fit does not go by playtime, use many copies of `jingle.mp3` instead) | "Mixtape that is too big" |
| `clip.mp4` | video | ffmpeg `testsrc2` 6 s 320x240 | "Mixtape with video; zoetrope from video" |
| `data.zip`, `notes.txt`, `unicode-名前.txt` | data | small files | "Mixtape data files; Joliet names" |
| `zero.bin` | data | 0 bytes | "empty file upload" |

Each catalogue line has `scenario` text in plain words; the bug-bash guide (§9) tells agents to start from these and then change one thing.

---

## 6. Safety

The mock must never burn, never move a real tray and never change real data. Recommended rules, all in WP5:

1. **Explicit switch only.** `HOLOBURN_MOCK=1` exactly; other values refuse to start (§2). It is not a setting and cannot be changed at runtime, by the UI, by MCP or by the seed.
2. **Refuse to start with a real device.** In mock mode, at import, the app refuses to start if any of `/dev/sr*`, `/dev/sg*`, `/dev/cdrom*`, or the path in `DISC_DEVICE`, exists in the container. Message: "HOLOBURN_MOCK=1 but a disc drive is mapped into this container. Remove the device or unset HOLOBURN_MOCK." Recommended: hard refusal, no override. A tester never needs both.
3. **Separate data, marked.** Mock mode and the seeds refuse a data folder that holds anything (apart from `mock/`) but no `.holoburn-mock` marker: that may be somebody's real data, HoloBurn's or not. An empty folder gets the marker on first start. A real (non-mock) start refuses a folder **with** the marker, so fake history never leaks into a real install.
4. **One choke point for burn tools.** In mock mode `_run_job()` refuses (job fails with `[mock] refused: real burn tool`) any command whose `argv[0]` basename is `growisofs`, `xorriso` with `-as cdrecord` or `-outdev`/`-dev`, `cdrecord`, `wodim`, `eject`, `dvd+rw-format`, `dvd+rw-mediainfo`, or `discprobe` with `--drive`, unless `backend.job_command()` wrapped it. A unit test feeds every command line the app can build (from `burn_iso` and `calibrate_*`) and checks it is wrapped.
5. **No real tray or ioctl code reachable.** `MockBackend` has no `fcntl`, `ctypes` or subprocess import except `sys.executable -m mock_drive.*`. A test greps the module.
6. **Compose file.** New `docker-compose.mock.yaml`: image `holoburn-mock` (`holodisc-test` plus the test tools, `scripts/bugbash/Dockerfile`), container `holoburn-mock`, port `8766`, volume `./data-mock:/data`, `HOLOBURN_MOCK=1`, no `devices:`, no `cap_add`, a memory limit like the normal file. `data-mock/` goes into `.gitignore`. It is never used on the server (the deploy uses its own compose).
7. **Paid and outside calls.** In mock mode `ai_enabled` is forced off unless `HOLOBURN_MOCK_AI=stub`, which swaps the providers for a stub that returns a catalogue image or `figure.glb` after a short delay. Keys in settings are ignored in mock mode. The render worker and Hugging Face depth are allowed only if set in the mock data folder (the seeds leave them empty). URL import stays real but the guide tells agents to use catalogue files.
8. **Real dry runs stay separate.** The test burn in §7 is a real-drive feature, not part of the mock. Both exist; the mock imitates it.

### 6.4 Disk use

Generators still write full 4.7 GB (25 GB BD-R) ISOs in mock mode. GEN_LOCK already runs one at a time. The mock compose sets "Max ISO storage" to 40 GB in every seed except `everything-broken`, and the guide tells agents to use "Clean ISOs" and DVD presets. Open question: a "fast generator" switch (sparse ISO + real preview) for bulk UI testing.

---

## 7. Test burns with a real drive (laser off)

### 7.1 What exists

- UI: a "Dry-run" checkbox (`#burn-dummy`), default from setting `burn_dummy` (:776). The confirm dialog says "DRY-RUN simulation (laser OFF)". The cancel dialog knows a dummy burn is harmless (app.js :726).
- `burn_iso(dummy=True)`: no Burn PIN, no key approval, no guardrail probe (:4975), engine forced to xorriso with `-dummy` (:5008, :5040), title prefix `[DRY RUN]`, `meta.dummy`, `stamp_serial` false (:5069), no re-burn warning.
- After it: not counted in the batch (:1101), ISO never auto-deleted (:4697), not "destructive" in the Activity log (`assistants_api.py`:465).
- MCP `burn_iso`: `dry_run` (default true) = **check only, touches nothing**; `simulate: true` with `dry_run: false` = laser-off burn, no approval. `update_settings` cannot change `burn_dummy`.

### 7.2 What the tools support

| Tool | Flag | What it does | Media |
|---|---|---|---|
| `growisofs` | `-dry-run` | prints the command it would run and exits. Never talks to the drive for a prebuilt image. Useless as a test burn (the app already switches to xorriso). | none |
| `xorriso -as cdrecord` / `xorriso` | `-dummy` / `-dummy on` | libburn sends the write commands with the Test Write bit: the drive goes through the motions, the laser stays at read power. The xorriso manual says it "refuses with FAILURE event if no simulation is possible". | CD-R, CD-RW, DVD-R, DVD-RW (sequential). **Not** DVD+R, DVD+RW, DVD+R DL, DVD-RAM, BD-R, BD-RE: the MMC standard has no test write for them. To be confirmed on the UD03 in WP0 (DVD-R works on most drives; some drives ignore Test Write and burn for real; libburn warns about that only for known bad drives). |
| `cdrecord` / `wodim` | `-dummy` | same Test Write bit | CD, and DVD-R only in cdrecord-ProDVD forks. Not used by HoloBurn; no change. |

So a laser-off test can prove the USB link, the buffer, the speed and the whole job chain on DVD-R/RW and CD, and **cannot** run on BD-R or DVD+R.

### 7.3 Problems found in the current dry run (to fix in WP8)

1. **No media check at all** (:4975 skips the probe for `dummy`). On BD-R or DVD+R the user waits for the job and gets a libburn FAILURE line. Fix: for a test burn, probe the drive too and refuse early with "A laser-off test is not possible on BD-R / DVD+R: the disc format has no test mode. Use Check drive instead." Do not block on a stamped disc (a test writes nothing), but say so.
2. **Name clash.** UI "Dry-run" = laser off; MCP `dry_run` = check only; MCP `simulate` = laser off. Rename the UI to **"Test burn (laser off)"** and the setting text to match; keep `burn_dummy` as the stored key and the MCP names (they are an API), and add one sentence to the MCP schema: "simulate is the UI's Test burn".
3. **Progress may read the wrong %.** xorriso's cdrecord-style progress line contains `fifo NNN%` and `buf NN%`, and `parseProgressFromLine()` (app.js :709) takes the first `%` in the line. Check against a real transcript (WP0); if it is wrong, parse `NNN of MMM MB written` first.
4. **Test burns are invisible afterwards.** Nothing records that the chain worked. Add a `test_burns` list to the drive record (`tray_caps.json` becomes the drive-setup record, §8): time, media type, speed, result, last 20 log lines. Never in a batch, never `disc_id`, never `in_drive`, never a history entry. The drive card shows "Last test burn: OK, DVD-R at 4x, 2 days ago".
5. **Eject after a test burn** passes `-eject` (:5041). Keep it, but for a drive whose close failed, the confirm dialog says "the tray will open and you will push it in".
6. **A test burn still takes as long as a real one** (the drive simulates at the chosen speed). The confirm dialog says the time; the UI offers the drive's top supported speed for tests.

Must hold, with tests (`tests/test_test_burn.py`): a `dummy` job never changes `batches.json`, never sets `in_drive`, never calls `_prepare_burn_serial`, never writes `disc_id` to an output's meta, never deletes the ISO, never needs the PIN, and is never reported as a real burn by MCP `burn_request_status`.

---

## 8. Drive Setup wizard (M10.3)

A first-run card on Drive & Calibrate, before the Spindle Calibration Wizard, that replaces the "Test your drive (once)" card (`docs/wiki/Calibration.md`, "Test your drive"). Steps:

1. **Find the drive.** `drive_info`: model, firmware, bus (from `discprobe info`), what `/proc/sys/dev/cdrom/info` reports. No drive: explain the Windows/macOS limit and stop.
2. **Tray.** The existing Test eject / Test close (`/api/drive/tray-test`) and the "can't close" override. Result saved as today.
3. **What it can write.** From the profile list in `dvd+rw-mediainfo` / `discprobe info` with no disc (or the inserted disc): CD, DVD-R, DVD+R, DL, BD-R, BD-RE, as a table of "writes / reads / no".
4. **Speeds.** With a blank inserted: the write speed descriptors (already parsed, :1759), per media type. Stored per drive and media; Settings' burn speed menu then offers only those.
5. **Test burn (optional).** If a DVD-R/RW or CD blank is in the drive: a laser-off test burn of a small built-in ISO (§7), at 4x. Proves the whole chain without using a disc. Skipped with a sentence for BD-only drives.
6. **Done.** One-line summary on the card ("Drive set up: eject works, close by hand, writes DVD and BD-R, 2-8x, test burn OK"). The Spindle Calibration Wizard shows "Set up your drive first" until this is done or skipped.

Storage: `tray_caps.json` grows into the drive record (`drive_setup` fields per drive key: capabilities, speeds, test_burns, done_at, skipped). `tray_caps.TrayCapsStore` keeps reading old files.

Mock coverage: each drive profile (§3.2) gives the wizard a different result: UD03 (close fails, BD + DVD, test burn on DVD-R only), LG (everything works, no BD), ASUS slim (kernel says no close), slot loader (tray state unreadable), `none` (no drive). Faults `eject_fail`, `tray_close: still_open`, `usb_disconnect` during the test burn and `media_not_recognized` cover the error paths. Scenario `wizard-*` files set each one up.

Order: WP1 (seam) -> WP9 (backend: drive record, capabilities, speeds, test-burn record) -> WP10 (wizard UI) -> WP11 (mock profiles for it, can run with WP10) -> wiki update.

---

## 9. Work packages

Each is one worker-sized chunk. "Parallel" means no shared files with the others in the same wave.

| # | Wave | Package | Files | Acceptance | Tests |
|---|---|---|---|---|---|
| WP0 | 0 (owner) | **Capture real transcripts.** At the drive: `discprobe info`, `dvd+rw-mediainfo` and `/proc/sys/dev/cdrom/info` with no disc, blank DVD-R, blank BD-R, a burned DVD-R; `eject -t` output; a complete growisofs burn log and an `xorriso -as cdrecord -dummy` log on DVD-R; the `-dummy` refusal on BD-R. | `app/mock_drive/fixtures/*.txt` | files committed, device serials removed | none |
| WP1 | 1 | **Seam, no behaviour change.** `DriveBackend`, `RealBackend`, every call in §2.1 routed through it. | `app/drive_backend.py` (new), `app/server.py`, `app/disc_id.py` (no change, just called from RealBackend), `tests/test_tray_close.py`, `tests/conftest.py` | all existing tests pass; grep shows no `create_subprocess_exec`, `fcntl.ioctl` or `DISC_DEVICE).exists` left in server.py outside the backend | new `tests/test_drive_backend.py`: a fake backend drives `drive_info`, tray test, disc-ID read |
| WP6 | 1 | **Fake asset generator.** | `scripts/mock_assets/make_assets.py`, `scripts/mock_assets/catalogue.json`, `scripts/mock_assets/out/` | runs in `holodisc-test:latest` in under 60 s; deterministic (same hashes twice); every file imports into the library | `tests/test_mock_assets.py` (catalogue complete, sizes, formats) |
| WP2 | 2 | **Mock state, profiles, MockBackend** (probe text, tray, read_tail, connect). | `app/mock_drive/{__init__,state,profiles,render,backend}.py` | with `HOLOBURN_MOCK=1` the Drive page shows the UD03 with a blank DVD-R; UD03 close fails exactly as M5.9; all disc types give the right guardrail | `tests/test_mock_backend.py` (parser + guardrail per disc type, tray matrix per profile, state lock) |
| WP5 | 2 | **Safety.** Startup checks, marker, refusal list in `_run_job`, compose file, `.gitignore`, AI stub switch. | `app/drive_backend.py` (select + checks), `app/server.py` (`_run_job` guard only), `docker-compose.mock.yaml`, `.gitignore`, `app/ai_gen.py` (stub hook) | §6 rules 1-7 hold | `tests/test_mock_safety.py`: each refusal; every command from `burn_iso`/`calibrate_*` is wrapped |
| WP8 | 2 | **Test burn fixes** (§7.3). | `app/server.py` (`burn_iso` only), `app/static/app.js` (burn card, confirm, progress parse), `app/static/index.html` (label), `app/mcp_burn.py` (schema text), `app/tray_caps.py` (`test_burns`), `docs/wiki/Burning-and-Viewing.md` | BD-R/DVD+R test refused up front with the text; labels say "Test burn (laser off)"; test burns listed on the drive card | `tests/test_test_burn.py` (§7.3 "must hold" list) |
| WP3 | 3 | **Fake burner and fake discprobe** child processes. | `app/mock_drive/burner.py`, `app/mock_drive/discprobe/`, `app/drive_backend.py` (`job_command`) | a DVD-R burn at speed 20 finishes in under 2 min with real-looking log lines and progress; disc ID readable after; cancel voids; calibration wizard runs end to end and installs a preset | `tests/test_mock_burner.py` (each fault in §3.5 that the burner owns; disc-ID round trip; `-dummy` writes nothing) |
| WP4 | 3 | **Control API, `/mock` page, banner, scenario loader.** | `app/mock_drive/api.py`, `app/mock_drive/static/mock.html`, `app/mock_drive/scenarios/*.json`, `app/server.py` (`include_router` + banner in `index()` + `/api/mode`), `app/mcp_tools.py` (endpoint map) | every action of §3.6 works from the page; 403 with a key; 404 when not mock; banner in both themes | `tests/test_mock_api.py` |
| WP7 | 4 | **Seed scenarios.** | `app/mock_drive/seed.py`, `app/mock_drive/scenarios/*.json` (seed parts) | each scenario in §4 loads in under 20 s; the app shows exactly the described state; deterministic | `tests/test_mock_seed.py` (counts, links between history, outputs, projects; marker written) |
| WP9 | 4 | **Drive setup backend** (§8 storage, capabilities, speeds, test-burn record, `/api/drive/setup`). | `app/tray_caps.py`, `app/server.py` (new endpoints near the tray ones), `app/mcp_tools.py` (drive_info fields) | old `tray_caps.json` still loads; `drive_info` includes `setup` | `tests/test_drive_setup.py` (with the WP2 mock profiles) |
| WP10 | 5 | **Drive setup wizard UI.** | `app/static/app.js`, `app/static/index.html`, `app/static/style.css`, `docs/wiki/Calibration.md` | the six steps on every mock profile; calibration wizard gated; light/dark; 375 px wide | browser check against `wizard-*` scenarios |
| WP11 | 5 | **Wizard scenarios** (`wizard-ud03`, `wizard-lg`, `wizard-slim`, `wizard-slot`, `wizard-nodrive`, `wizard-faults`). | `app/mock_drive/scenarios/wizard-*.json` | each loads and reaches the documented end state | added to `tests/test_mock_seed.py` |
| WP12 | 6 | **Bug-bash kit.** | `docs/bug-bash.md` (from §10), `scripts/bugbash/report_template.md`, `scripts/bugbash/run.sh` (start mock container, seed, print URL) | a fresh agent can start testing from the doc alone | dry run with one agent |
| WP12b | 6 | **Bug-bash skill (owner request 2026-12-17).** The whole bug-bash suite becomes a local project skill `bug-bash` that fans out subagent testers (one per persona/scenario), each using the app like a user on the mock layer with the fake assets, plus the owner's own assets or samples if they point to some, then collects the reports into one ranked list. Lives in `.claude/skills/bug-bash/` with the same skill in `.agents/skills/` (all agents share skills; run `agents-sync`). | `.claude/skills/bug-bash/SKILL.md` (+ references: personas, report template, scenarios list), `.agents/skills/bug-bash` (link) | `/bug-bash` starts mock container, runs N tester subagents, returns the merged report | one real run |

Waves: 1 = WP1 + WP6 (+ WP0 by the owner whenever possible; WP3 uses placeholder text until it lands). 2 = WP2 + WP5 + WP8 (WP5 and WP8 both touch `server.py`, but in different functions: `_run_job` vs `burn_iso`; merge WP5 first). 3 = WP3 + WP4. 4 = WP7 + WP9. 5 = WP10 + WP11. 6 = WP12.

---

## 10. Bug-bash guide for agents (outline)

What each tester agent gets:

- **Where:** the mock app URL (`http://localhost:8766`), the `/mock` page, and its own data folder and port when several run at once (one container per agent: `scripts/bugbash/run.sh <n> <scenario>` gives port `8766+n`, volume `data-mock-<n>`).
- **Its brief:** one scenario name (§4, §8 `wizard-*`), one area (e.g. "Mixtape", "burn flow", "Drive & Calibrate on a phone"), and the asset catalogue (`scripts/mock_assets/catalogue.json`) with the suggested scenarios to start from.
- **Rules:** use only the web UI (and `/mock` for the drive); never the MCP tools, never the real app or a real drive; reset with the scenario button, not by deleting files; one finding per report; stop after about 50 actions and report.
- **Viewports:** 1440x900, 1024x768, 768x1024 (tablet), 390x844 (phone). Each area is checked at least at the widest and the narrowest.
- **Themes:** dark and light, and each colour scheme in Settings once (`ultraviolet` and one other).
- **Screenshots:** only of the problem, cropped to the part that matters, at most 1000 px wide, PNG, named `<area>-<short-name>-<viewport>-<theme>.png`; one before and one after for state bugs.
- **What to look for:** wrong behaviour; text that wraps, overflows, is cut or overlaps; buttons that do nothing or give no feedback; confusing or contradictory wording; flows that dead-end; errors that do not say what to do; anything that suggests a real burn or a real disc where none happened.
- **Report template:**

```
Title: <one line>
Severity: S1 data loss / wrong burn or count | S2 broken flow, no workaround | S3 wrong or confusing, has a workaround | S4 cosmetic (wrap, spacing, style)
Confidence: certain | likely | unsure
Scenario / speed / faults: <name>, x20, <faults armed>
Viewport / theme: 390x844, dark/ultraviolet
Steps: 1. ... 2. ... 3. ...
Expected: ...
Actual: ...
Mock events: <copy of the relevant /mock event lines>
Screenshot(s): <file names>
Notes: <suspected cause, related findings>
```

---

## 11. Open questions for the owner

1. **Transcripts (WP0):** can you capture the real tool outputs listed in WP0 at the drive (including a `-dummy` DVD-R run and its refusal on BD-R)? Until then the mock prints best-guess text, and the test-burn progress bug (§7.3.3) cannot be confirmed.
2. **Mock refuses to start with a drive mapped** (§6.2): agree with a hard refusal and no override?
3. **Fast generator:** add a mock-only switch that skips the engine and writes a sparse ISO with a real preview, so bulk UI testing does not write 4.7 GB per disc? Default off.
4. **AI in the bug bash:** stub providers (`HOLOBURN_MOCK_AI=stub`) or AI fully off?
5. **Post-burn verify:** HoloBurn has no verify step after a burn (only the disc-ID read). Should the mock's "verify fail" only drive the disc-ID read, or do you want a real read-back verify step added (it would cost a few minutes per disc)?
6. **Asset files:** commit the generated `scripts/mock_assets/out/` (under 6 MB, testers need no tools) or generate them on demand and ignore them in git?
7. **Drive Setup step 5:** offer a laser-off test burn in the first-run wizard (needs a DVD-R/CD blank in the drive, not used up), or leave it optional on the drive card only?
8. **M10.1 overlap:** M10.1 turns disc-type blocks into info. The mock's guardrail expectations (§3.3) follow whatever M10.1 ships; WP2 should start after it merges.
