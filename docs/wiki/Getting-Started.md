# Install HoloBurn

This takes about ten minutes. At the end you have HoloBurn open in your browser with your burner connected.

## What you need

- A Linux machine with Docker, x86-64 or ARM64 (such as a 64-bit Raspberry Pi). No Linux machine or no drive? See [Design without a drive](#design-without-a-drive).
- A DVD or Blu-ray burner, internal or USB. See [Supported drives](Supported-Drives.md).
- Blank discs. Start with **Verbatim AZO DVD-R**. See [Discs](Discs.md).
- A phone flashlight or another small bare light, and a room you can make dark.
- Free disk space. Each DVD image takes 4.7 GB, so leave room for a few.

## Try it first, without a burner

This one line starts HoloBurn on any machine with Docker. You can do everything except burn and calibrate.

```bash
docker run --rm -p 127.0.0.1:8765:8765 -v holoburn-try:/data ghcr.io/tymec/holoburn
```

Open `http://localhost:8765`. Stop it with Ctrl+C before you go on.

## Design without a drive

On Windows and macOS the container can't reach a disc drive. You can still make discs there and burn them with another program. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/), then run:

```bash
mkdir holoburn && cd holoburn
curl -O https://raw.githubusercontent.com/Tymec/holoburn/main/docker-compose.nodrive.yaml
docker compose -f docker-compose.nodrive.yaml up -d
```

Open `http://localhost:8765`. The bottom of the left menu says **No drive**. Make your disc, press **Download** and [burn the image](Burning-and-Viewing.md#burn-on-another-computer). Calibration needs a drive, so start with a built-in preset. The same file works on a Linux machine without a drive.

The rest of this page is for burning from HoloBurn on Linux.

## 1. Find your drive

Connect the burner and check its name:

```bash
$ lsscsi -g
[2:0:0:0]  cd/dvd  PIONEER  BD-RW BDR-UD03  1.14  /dev/sr0  /dev/sg1
```

Linux gives it two names. `/dev/sr0` is the one HoloBurn needs. Remember the second one, `/dev/sg1` here, in case calibration asks for it later.

## 2. Start HoloBurn

```bash
mkdir holoburn && cd holoburn
curl -O https://raw.githubusercontent.com/Tymec/holoburn/main/docker-compose.yaml
docker compose up -d
```

The [compose file](../../docker-compose.yaml) expects the burner at `/dev/sr0`, and the container won't start if it isn't there. If yours has another name, change every `/dev/sr0` in the file.

## 3. Check that it works

1. Open `http://localhost:8765`, or use the machine's address from another computer.
2. Look at the drive status at the bottom of the left menu. If it says `No drive`, see [The drive isn't found](Troubleshooting.md#the-drive-isnt-found).
3. Put in a blank disc, open **Drive & Calibrate** and press **Refresh**. HoloBurn shows the drive, the type of disc and its Media ID, and says whether you can burn it.

Everything you make is stored in the `data` folder. [Backup and upgrade](Backup-and-Upgrade.md) explains what to keep.

## 4. Lock it

**HoloBurn has no login until you set one.** Anyone on your network who can open the page can use it and burn discs. Set a password in **Settings > Security**. The [Security](Security.md) page explains it, and how to reach HoloBurn safely from outside. Never open the port to the internet.

## Build it yourself instead

```bash
git clone https://github.com/Tymec/holoburn.git
cd holoburn
docker compose up -d --build
```

The first build compiles the disc tools from source, so it takes a while.

## Next

[Make your first disc](First-Disc.md).
