# Getting started

## What you need

- A Linux machine with Docker.
- A DVD or Blu-ray burner, internal or USB. See [Supported drives](Supported-Drives.md).
- Blank discs. Verbatim AZO DVD-R is the one to start with. See [Discs](Discs.md).
- A single small light source, such as a phone flashlight, and a dark room.

## Find your drive

HoloBurn talks to the optical drive (`/dev/sr0`). Calibration may also need the drive's generic SCSI node (`/dev/sg*`), so it is easiest to pass both. `lsscsi -g` prints them:

```bash
$ lsscsi -g
[2:0:0:0]  cd/dvd  PIONEER  BD-RW BDR-UD03  1.14  /dev/sr0  /dev/sg1
```

## Install

Save this as `docker-compose.yaml` and change `/dev/sg1` to match your drive:

```yaml
services:
  holodisc:
    image: ghcr.io/tymec/holodisc-studio:latest
    container_name: holodisc
    restart: unless-stopped
    mem_limit: 1536m
    ports:
      - "8765:8765"
    volumes:
      - ./data:/data
    devices:
      - /dev/sr0:/dev/sr0
      - /dev/sg1:/dev/sg1
    cap_add:
      - SYS_NICE
    environment:
      DISC_DEVICE: /dev/sr0
```

```bash
docker compose up -d
```

Open `http://localhost:8765`. Everything you make is stored in `./data`, so back up that folder.

**HoloBurn has no login.** Anyone who can open the page can use it and burn discs. Keep it on your own network, or put it behind a VPN or a proxy that asks for a password. Details are in [SECURITY.md](../../SECURITY.md).

## Update

```bash
docker compose pull && docker compose up -d
```

[CHANGELOG.md](../../CHANGELOG.md) lists what changed.

## Build it yourself

```bash
git clone https://github.com/Tymec/holodisc-studio.git
cd holodisc-studio
docker compose up -d --build
```

The first build compiles HoloStudio3D and disc-probe from source, so it takes a while.

## Next

Check the blank discs you have against [Discs](Discs.md), then run the [calibration](Calibration.md).
