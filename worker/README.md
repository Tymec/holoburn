# HoloDisc render worker

Offloads ISO generation from the HoloDisc Studio server to a faster machine (for example
a 16-thread desktop: about 41 s instead of 7.5 to 10 min on a 2-core server). The Studio
sends the inputs and CLI arguments, the worker runs `holostudio3d` / `disc-image-studio`
with every CPU thread, and the ISO comes back zstd-compressed when `zstandard` is installed.
Progress lines appear live in the Studio job console ("Rendering on <name>").

If the worker is disabled, offline, busy or fails mid-job, the Studio logs the reason and
generates locally as before.

## Run with Docker (recommended)

Use the published image (linux/amd64; on ARM it runs slowly under emulation). In the Studio,
Settings, "Render worker", "Set up the worker" generates these snippets with your token filled in.

    docker run -d --name holodisc-worker --restart unless-stopped -p 8766:8766 -e HOLODISC_WORKER_TOKEN=<token> -e HOLODISC_WORKER_NAME=desktop ghcr.io/tymec/holodisc-studio-worker:latest

Or as `docker-compose.yml`:

```yaml
services:
  holodisc-worker:
    image: ghcr.io/tymec/holodisc-studio-worker:latest
    container_name: holodisc-worker
    restart: unless-stopped
    ports:
      - "8766:8766"
    environment:
      HOLODISC_WORKER_TOKEN: "<token>"
      HOLODISC_WORKER_NAME: "desktop"
      # Optional upload caps (MB):
      # HOLODISC_WORKER_MAX_FILE_MB: "2048"
      # HOLODISC_WORKER_MAX_TOTAL_MB: "4096"
```

Update with `docker pull ghcr.io/tymec/holodisc-studio-worker:latest` and recreate the container
(`docker compose pull && docker compose up -d`). Run it on a trusted LAN or VPN only (plain HTTP).

## Find it from the Studio

In Settings, "Render worker", press "Find workers on my network". The Studio scans one /24 (port
8766 and the saved URL's port) for `GET /api/hello`, which needs no token and returns only the
worker's name and version. If a token is saved in the Studio, it also sends each worker a random
challenge at `POST /api/pair` and checks the HMAC answer, so the token is never sent. The result
shows "Token matches" or "Different token"; "Use" only fills the URL field, and you still save
and test the connection yourself. The worker image also reports the HoloStudio3D build it was
made from (`holostudio3d_ref` in `/api/info`), and the Studio warns if it differs from its own.

## Build it yourself

From the repo root (builds the same CLIs as the Studio image):

    docker build -f Dockerfile.worker -t holodisc-worker .
    docker run -d --name holodisc-worker --restart unless-stopped -p 8766:8766 \
      -e HOLODISC_WORKER_TOKEN=<token> -e HOLODISC_WORKER_NAME=desktop holodisc-worker

## Run natively on Linux

Requirements: Python 3.9+, the two CLIs on `PATH` (or `HOLOSTUDIO3D_BIN` /
`DISC_IMAGE_STUDIO_BIN`), `libicu` and `libgomp1`. Optional: `pip install zstandard`.

Easiest way to get the CLIs: copy them out of an existing Studio image:

    id=$(docker create <studio image>) 
    docker cp $id:/usr/local/bin/holostudio3d ~/.local/bin/
    docker cp $id:/usr/local/bin/disc-image-studio ~/.local/bin/
    docker rm $id

Then:

    HOLODISC_WORKER_TOKEN=<token> python3 holodisc_worker.py --port 8766 --name desktop

## Connect the Studio

Settings, "Render worker": enable it, enter `http://<desktop-ip>:8766`, use "Generate token"
and paste the same token into `HOLODISC_WORKER_TOKEN`, then press "Test connection" (shows
the worker name, CPU threads and CLI versions).

## Options (flag or env var)

| Flag | Env | Default |
|---|---|---|
| `--host` | `HOLODISC_WORKER_HOST` | `0.0.0.0` |
| `--port` | `HOLODISC_WORKER_PORT` | `8766` |
| `--token` / `--token-file` | `HOLODISC_WORKER_TOKEN` / `_TOKEN_FILE` | required, 16+ chars |
| `--name` | `HOLODISC_WORKER_NAME` | hostname |
| `--work-dir` | `HOLODISC_WORKER_DIR` | `$TMP/holodisc-worker` |
| `--max-file-mb` | `HOLODISC_WORKER_MAX_FILE_MB` | 2048 |
| `--max-total-mb` | `HOLODISC_WORKER_MAX_TOTAL_MB` | 4096 |

## Security

- Plain HTTP with a shared bearer token (constant-time compare). Use it on a trusted LAN or
  VPN only; put it behind a TLS reverse proxy if it must cross the internet.
- Only `holostudio3d` (hologram, tilt-image, diffraction-test) and `disc-image-studio`
  (solve) can run, as argv lists, never via a shell. Arguments that look like paths or are
  not plain words/numbers are rejected.
- Files are confined to a per-job temp dir with strict file-name validation; upload sizes are
  capped; the job dir is deleted after each job (and by a 2 h reaper). One render at a time.

## Protocol (for reference)

`GET /api/info`, `POST /api/jobs`, `PUT /api/jobs/<id>/files/{in|preset}/<name>`,
`POST /api/jobs/<id>/run` (NDJSON log stream), `GET /api/jobs/<id>/output`
(`X-Accept-Zstd: 1`), `POST /api/jobs/<id>/cancel`, `DELETE /api/jobs/<id>`.
