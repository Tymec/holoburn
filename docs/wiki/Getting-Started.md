# Install HoloBurn

This takes about ten minutes. At the end you have HoloBurn open in your browser with your burner connected.

## What you need

- A Linux machine (x86-64) with Docker.
- A DVD or Blu-ray burner, internal or USB. See [Supported drives](Supported-Drives.md).
- Blank discs. Start with **Verbatim AZO DVD-R**. See [Discs](Discs.md).
- A phone flashlight or another small bare light, and a room you can make dark.
- Free disk space. Each DVD image takes 4.7 GB, so leave room for a few.

## 1. Find your drive

Linux gives the burner two names: `/dev/sr0` for the disc and `/dev/sg…` for direct commands. Calibration may need the second one, so pass both. `lsscsi -g` prints them:

```bash
$ lsscsi -g
[2:0:0:0]  cd/dvd  PIONEER  BD-RW BDR-UD03  1.14  /dev/sr0  /dev/sg1
```

Here they are `/dev/sr0` and `/dev/sg1`.

## 2. Start HoloBurn

Make an empty folder and save this in it as `docker-compose.yaml`. Change `/dev/sg1` to match your drive.

```yaml
services:
  holoburn:
    image: ghcr.io/tymec/holoburn:latest
    container_name: holoburn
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

Then run this in the same folder:

```bash
docker compose up -d
```

## 3. Check that it works

1. Open `http://localhost:8765`, or use the machine's address from another computer.
2. Look at the drive status at the top right. If it says `/dev/sr0 missing`, see [The drive isn't found](Troubleshooting.md#the-drive-isnt-found).
3. Put in a blank disc, open **Drive & Calibrate** and press **Refresh**. HoloBurn shows the drive, the type of disc and its Media ID, and says whether you can burn it.

Everything you make is stored in the `data` folder. [Backup and upgrade](Backup-and-Upgrade.md) explains what to keep.

## Keep it on your own network

**HoloBurn has no login.** Anyone who can open the page can use it and burn discs. Don't open the port to the internet. If you need it away from home, use a VPN or a proxy that asks for a password. Details are in [SECURITY.md](../../SECURITY.md).

## Build it yourself instead

```bash
git clone https://github.com/Tymec/holoburn.git
cd holoburn
docker compose up -d --build
```

The first build compiles the disc tools from source, so it takes a while. The `docker-compose.yaml` in the repository has the `/dev/sg*` line commented out. Turn it on if calibration needs it.

## Next

[Make your first disc](First-Disc.md).
