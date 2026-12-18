# Review criteria

HoloBurn is a single-file-ish FastAPI app (`app/server.py`) that drives a real optical drive. A blank disc cannot be
un-burned and a lost batch record is lost stock, so review for harm first and style last. CI has no linter: `scripts/check.sh` runs
the same compile, `node --check` and pytest steps.

- **Real burns need every gate.** A new or changed path to `growisofs`, `xorriso` or the disc probe must still go through
  `POST /api/burn` and `site_auth.guard_real_burn` (Burn PIN, key approval). A key must never get a burn, an eject or a tray
  move on its own (`may_burn` is gone; see `docs/specs/assistants.md` §10). Check the MCP tool, REST route and CLI all agree
  (`tests/test_mcp_parity.py`: every UI route has a tool or a stated exclusion).
- **Drive and process handling.** No tray move (eject/close) while a drive job runs; growisofs must not eject on its own. All
  hardware access goes through the `DriveBackend` seam in `app/drive_backend.py`, not direct `/dev/sr*` or `/dev/sg*` calls, and
  tool names stay out of its literals. Subprocesses need a timeout and a cancel path (`terminate()` then kill), and must not
  leave a job stuck in "running" or the drive busy after an exception.
- **Mock mode must never reach hardware.** `HOLOBURN_MOCK=1` refuses to start with a real device present or an unmarked data
  folder, and `_run_job()` refuses real burn tools. Do not add a code path that skips the mock checks, writes real data, or
  makes the mock switch a setting.
- **Batch and stock accounting.** `burned_good`, `void_discs` and `remaining` change only for a burn that used a blank and
  matches the batch's disc kind (DVD vs BD-R). Refused-before-write burns, test burns and calibration cost must not be counted
  wrongly. Disc-kind guesses (`"BD-RE"` inside a drive's own name) have caused wrong results: match on the disc, not the drive text.
- **Data loss.** ISO cleanup may delete only ISOs the project can rebuild, never one still needed for a pending burn. Deletes
  stay inside `OUTPUTS_DIR` or `LIBRARY_DIR` (resolve then check the parent; one `startswith` check on a prefix is not enough).
  JSON state files (`batches.json`, `tray_caps.json`, `assistants.json`, `site_auth.json`) are written atomically (tmp + rename),
  never read-modify-written without the lock, and keep their `0600` mode where they had it.
- **Secrets.** Settings hold third-party API tokens, the worker token and assistant key hashes. Never log, return from a new
  route, put in the Activity log (`assistants.py` redaction), commit, or bake into an image. Key and PIN checks use hashes and
  constant-time compare; the render worker's bearer check must stay constant-time.
- **Untrusted files.** Model, archive, preset and mixtape uploads (zip, glb, obj, fbx, JSON) need the extraction path checks,
  size limits and a clear 400 with the reason. Preset files must be validated before they are saved.
- **Disc geometry and bytes.** Changes to DVD/BD layout, the disc ID strip, L/R view order or ring/zoetrope math need a test
  with real numbers: left and right views have been swapped, BD-R bytes misplaced, and disc IDs misread before. Client JS and
  server must agree (`tests/test_hologram_box.py`). Render-worker results must fall back to a local build when the worker is
  old, down or killed mid-render.
- **Docker and CI.** `Dockerfile` and `Dockerfile.worker` pin base images and actions by sha (`tests/test_dockerfiles.py`);
  `cli-patch/` patches must still apply. New Python deps go in `app/requirements.txt` and both images.
- **Tests and docs.** New behaviour needs a pytest that does not need a drive, a disc or the network; tests must not depend on
  run order. User-visible changes get a `CHANGELOG.md` entry (Unreleased, plain wording) and the matching `docs/wiki` page.
