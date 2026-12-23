# HoloBurn render worker

Offloads ISO generation from the HoloBurn server to a faster machine (for example
a 16-thread desktop: about 41 s instead of 7.5 to 10 min on a 2-core server). HoloBurn
sends the inputs and CLI arguments, the worker runs `holostudio3d` / `disc-image-studio`
with every CPU thread, and the ISO comes back zstd-compressed when `zstandard` is installed.
Progress lines appear live in the HoloBurn job console ("Rendering on <name>").

The worker also takes three render operations off the server:

| Operation | What it does |
|---|---|
| `mesh-views` | Multi-angle frames of a 3D model |
| `splat-views` | Multi-angle frames of a Gaussian splat |
| `depth-map` | Depth Anything V2 on a photo (the "local" engine) |

They run the server's own code (`app/render_ops.py` and the modules it lists), which the image
copies in. The worker reports a fingerprint of that code for each operation, and HoloBurn only
uses an operation when the fingerprint matches its own. So update the worker together with
HoloBurn; until you do, ISO builds still go to the worker and the rest is done on the server.
Both images also carry a build id made from everything that goes into the worker image
(`app/worker_build.py`, `build` in `/api/info`). When the two differ, Settings and the job
console say "Worker is out of date". [Keep it up to date](#keep-it-up-to-date) does this for you.

CD images are always built on the server, not on the worker.

If the worker is disabled, offline, busy or fails mid-job, HoloBurn logs the reason and
does the work locally as before.

## Run with Docker (recommended)

Use the published image (linux/amd64; on ARM it runs slowly under emulation). In HoloBurn,
Settings, "Render worker", "Set up the worker" generates these snippets with your token filled in.

    docker run -d --name holoburn-worker --restart unless-stopped -p 8766:8766 -e HOLOBURN_WORKER_TOKEN=<token> -e HOLOBURN_WORKER_NAME=desktop ghcr.io/tymec/holoburn-worker:latest

Or as `docker-compose.yml`:

```yaml
services:
  holoburn-worker:
    image: ghcr.io/tymec/holoburn-worker:latest
    container_name: holoburn-worker
    restart: unless-stopped
    ports:
      - "8766:8766"
    environment:
      HOLOBURN_WORKER_TOKEN: "<token>"
      HOLOBURN_WORKER_NAME: "desktop"
      # Optional upload caps (MB):
      # HOLOBURN_WORKER_MAX_FILE_MB: "2048"
      # HOLOBURN_WORKER_MAX_TOTAL_MB: "4096"
```

Update with `docker pull ghcr.io/tymec/holoburn-worker:latest` and recreate the container
(`docker compose pull && docker compose up -d`), or let the updater below do it. Run it on a
trusted LAN or VPN only (plain HTTP).

## Keep it up to date

On a Linux PC with systemd, a small updater (`holoburn_worker_update.py`) can do this every 15
minutes. It pulls the image your container was started from and, only when that image changed,
makes the container again with the same settings, token, ports, volumes and networks. It waits
while the worker has a job. If the new worker does not answer, the old one is put back and that
image is not tried again. It runs on the PC with the `docker` command: the worker gets no Docker
socket, and HoloBurn sends it no code.

Pick the tag that matches your HoloBurn:

| Tag | Follows | Use it when HoloBurn is |
|---|---|---|
| `:1.8` (major.minor) | patch releases of 1.8 | a 1.8 release |
| `:latest` | every release | the `latest` image |
| `:edge` | every push to `main` that changes the worker (x86-64 only) | built from a checkout of `main` |

`:edge` runs whatever is on `main`, without a release in between. From the repo root:

    install -Dm755 worker/holoburn_worker_update.py ~/.local/bin/holoburn-worker-update
    install -Dm644 -t ~/.config/systemd/user worker/holoburn-worker-update.service worker/holoburn-worker-update.timer
    systemctl --user daemon-reload
    systemctl --user enable --now holoburn-worker-update.timer

Your user must be able to run `docker` without `sudo` (log in again after joining the `docker`
group). To also update while you are logged out, run `loginctl enable-linger`.

To move an existing container to another tag, run this once; the timer then follows that tag:

    ~/.local/bin/holoburn-worker-update --image ghcr.io/tymec/holoburn-worker:edge

If you use Compose, change `image:` in your file too, or the next `docker compose up` goes back.
For a container with another name, add `--name` to `ExecStart` with
`systemctl --user edit holoburn-worker-update`. See what it did with
`journalctl --user -u holoburn-worker-update`.

To have HoloBurn's setup snippets name `:edge`, set `HOLOBURN_WORKER_TAG=edge` for the HoloBurn
server (with Compose, in `.env` next to `docker-compose.yaml`).

## Find it from HoloBurn

In Settings, "Render worker", press "Find workers on my network". HoloBurn scans one /24 (port
8766 and the saved URL's port) for `GET /api/hello`, which needs no token and returns only the
worker's name and version. If a token is saved in HoloBurn, it also sends each worker a random
challenge at `POST /api/pair` and checks the HMAC answer, so the search never sends the token. The result
shows "Answers as paired" or "Different token". "Use" saves the address, turns the worker on and tests
the connection, which sends the token; it asks first when the worker is not paired. The worker image also reports the HoloStudio3D build it was
made from (`holostudio3d_ref` in `/api/info`), and HoloBurn warns if it differs from its own.

## Build it yourself

From the repo root (builds the same CLIs as the HoloBurn image):

    docker build -f Dockerfile.worker -t holoburn-worker .
    docker run -d --name holoburn-worker --restart unless-stopped -p 8766:8766 \
      -e HOLOBURN_WORKER_TOKEN=<token> -e HOLOBURN_WORKER_NAME=desktop holoburn-worker

`--build-arg WITH_DEPTH=0` leaves out onnxruntime (about 120 MB on disk); depth then stays on the
server. The depth model is not in the image. It is downloaded from Hugging Face the first time it is
needed (about 27 MB) and kept in `/home/worker/.cache/holoburn-worker`; mount a volume there,
writable by uid 1000, to keep it when the container is recreated. A volume made by an older image
belongs to root: fix it once with `docker run --rm -u root -v <volume>:/c <image> chown -R 1000:1000 /c`.

## Run natively on Linux

Requirements: Python 3.9+, the two CLIs on `PATH` (or `HOLOSTUDIO3D_BIN` /
`DISC_IMAGE_STUDIO_BIN`), `libicu` and `libgomp1`. Optional: `pip install zstandard`.

Easiest way to get the CLIs: copy them out of an existing HoloBurn image:

    id=$(docker create <studio image>) 
    docker cp $id:/usr/local/bin/holostudio3d ~/.local/bin/
    docker cp $id:/usr/local/bin/disc-image-studio ~/.local/bin/
    docker rm $id

Then:

    HOLOBURN_WORKER_TOKEN=<token> python3 holoburn_worker.py --port 8766 --name desktop

That builds ISOs. For the render operations, run the script from a checkout of the repo (it looks for
`../app`, or set `HOLOBURN_WORKER_APP_DIR`) in a virtual environment with the numpy, pillow, scipy,
opencv-python-headless, trimesh, fast-simplification and onnxruntime lines of `app/requirements.txt`,
plus `assimp` on `PATH` for FBX models. The start-up line lists the operations that work.

## Connect HoloBurn

Settings, "Render worker": enable it, enter `http://<desktop-ip>:8766`, use "Generate token"
and paste the same token into `HOLOBURN_WORKER_TOKEN`, then press "Test connection" (shows
the worker name, CPU threads and CLI versions).

## Options (flag or env var)

| Flag | Env | Default |
|---|---|---|
| `--host` | `HOLOBURN_WORKER_HOST` | `0.0.0.0` |
| `--port` | `HOLOBURN_WORKER_PORT` | `8766` |
| `--token` / `--token-file` | `HOLOBURN_WORKER_TOKEN` / `_TOKEN_FILE` | required, 16+ chars |
| `--name` | `HOLOBURN_WORKER_NAME` | hostname |
| `--work-dir` | `HOLOBURN_WORKER_DIR` | `$TMP/holoburn-worker-<user id>`, readable by you only (in the Docker image `/tmp/holoburn-worker`) |
| `--model-cache` | `HOLOBURN_WORKER_MODEL_CACHE` | `~/.cache/holoburn-worker` |
| `--max-file-mb` | `HOLOBURN_WORKER_MAX_FILE_MB` | 2048 |
| `--max-total-mb` | `HOLOBURN_WORKER_MAX_TOTAL_MB` | 4096 |

## Security

- Plain HTTP with a shared bearer token (constant-time compare). Use it on a trusted LAN or
  VPN only; put it behind a TLS reverse proxy if it must cross the internet.
- Only `holostudio3d` (hologram, tilt-image, diffraction-test, track-alignment-test, direction-test) and `disc-image-studio`
  (solve) can run, as argv lists, never via a shell. Arguments that look like paths or are
  not plain words/numbers are rejected.
- The render operations are a fixed list with checked parameters (names, types and ranges). A request
  cannot name a program or a path outside its job folder, and a model cannot load files from outside
  the uploaded ones. Each runs in a child process that is stopped after 30 minutes.
- Files are confined to a per-job temp dir with strict file-name validation; upload sizes are
  capped; the job dir is deleted after each job (and by a 2 h reaper). One render at a time.

## Protocol (for reference)

`GET /api/info`, `POST /api/jobs`, `PUT /api/jobs/<id>/files/{in|preset}/<name>`,
`POST /api/jobs/<id>/run` (NDJSON log stream), `POST /api/jobs/<id>/op` (same stream, for a render
operation listed in `ops` of `/api/info`), `GET /api/jobs/<id>/files/out/<name>`, `GET /api/jobs/<id>/output`
(`X-Accept-Zstd: 1`), `POST /api/jobs/<id>/cancel`, `DELETE /api/jobs/<id>`.
The last line of `/run` lists the key and preview files written next to the ISO in `files` (name, size, sha256).
HoloBurn fetches them with `files/out/<name>`. An older worker lists none, and the disc then has no key or previews.
