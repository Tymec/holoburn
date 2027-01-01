# Install HoloBurn

This takes about ten minutes. Pick your path:

- [Linux](#linux-burn-from-holoburn): HoloBurn burns the disc for you.
- [Windows](#windows-design-in-holoburn-burn-with-another-program): you burn the disc image with another program, or with the optional [burn helper](Burn-Helper.md), which is new and not tried on a real drive yet. macOS works the same way.

## What you need

- A disc burner, internal or USB. See [Supported drives](Supported-Drives.md#my-drive-isnt-listed) for how to check that yours can write discs.
- Blank DVD-R discs, or BD-R with a Blu-ray burner. CDs can't do 3D pictures. See [what to buy](Discs.md#what-to-buy).
- A phone flashlight or another small bare light, and a room you can make dark.
- Free disk space. Each DVD image takes 4.7 GB, so leave room for a few.
- On Linux: Docker, on x86-64 or ARM64 (such as a 64-bit Raspberry Pi). On Windows or macOS: [Docker Desktop](https://www.docker.com/products/docker-desktop/).

## Install with one command

Docker is a program that runs HoloBurn in its own box on your computer. Install it first and start it. Then paste one line. On Linux (Terminal) and macOS:

```sh
curl -fsSL https://holoburn.com/install.sh | sh
```

On Windows, in PowerShell (press Start, type `PowerShell`, press Enter):

```powershell
irm https://holoburn.com/install.ps1 | iex
```

The script asks:

- the folder for HoloBurn and your work (`holoburn` in your home folder),
- the port (8765),
- whether other devices on your network may open it (no),
- on Linux, whether to use the disc drive it found (yes).

Press Enter to take the answer in brackets. The script never installs Docker and does not need admin rights unless Docker does. It writes the compose files into the folder, starts HoloBurn and prints the address. Run it again to update: your settings and your work stay. To change an answer, add it, as in `curl -fsSL https://holoburn.com/install.sh | sh -s -- --lan` (`--help` lists them). On Windows use this form instead, with the options at the end:

```powershell
& ([scriptblock]::Create((irm https://holoburn.com/install.ps1))) -Lan
```

To remove HoloBurn, run `docker compose down` in the folder, then delete the folder. Deleting it deletes your work.

## Try it first, without a burner

This one line starts HoloBurn on any machine with Docker. You can do everything except burn and calibrate.

```bash
docker run --rm -p 127.0.0.1:8765:8765 -v holoburn-try:/data ghcr.io/tymec/holoburn
```

Open `http://localhost:8765`. Press Ctrl+C in the terminal to stop it before you install. If you don't, port 8765 stays taken and the install fails.

## Windows: design in HoloBurn, burn with another program

The container can't reach a disc drive on Windows or macOS. You burn the disc image with another program, or with the optional [burn helper](Burn-Helper.md), which is new and not tried on a real drive yet. Calibration needs Linux, so you use a built-in preset, and discs may be less sharp.

1. Check that virtualization is on: press Ctrl+Shift+Esc to open Task Manager, go to **Performance > CPU** and look for **Virtualization: Enabled**. If it says Disabled, turn it on in your PC's BIOS.
2. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/). It needs WSL2, and its installer sets that up. Restart if it asks.
3. Start Docker Desktop and wait until it says it is running. Do this every time you restart your PC.
4. If the trial container is still running, press Ctrl+C in its window.
5. Open PowerShell (press Start, type `PowerShell`, press Enter), paste this line and press Enter:
   ```powershell
   irm https://holoburn.com/install.ps1 | iex
   ```
6. Open `http://localhost:8765`. The bottom of the left menu says **No drive**. That is expected.
7. [Make your first disc](First-Disc.md). It tells you which built-in preset to choose and to skip **Calibrate**.
8. [Download the ISO and burn it](Burning-and-Viewing.md#burn-on-another-computer) with ImgBurn at 2x onto a blank DVD-R.

Something not working? See [Windows problems](Troubleshooting.md#windows-problems).

On macOS, skip step 1, open Terminal in step 5 and paste the [Linux and macOS line](#install-with-one-command), and burn with the command under [Burn on another computer](Burning-and-Viewing.md#burn-on-another-computer).

## Linux: burn from HoloBurn

1. Connect the burner and [find its name](#1-find-your-drive) (`/dev/sr0`).
2. Stop the trial container if it is still running (Ctrl+C), so port 8765 is free.
3. [Start HoloBurn](#2-start-holoburn).
4. [Check that it works](#3-check-that-it-works): the left menu shows your drive.
5. [Lock it](#4-lock-it) with a password.
6. [Make your first disc](First-Disc.md) and burn it from the **ISOs & Burn** tab. [Calibrate](Calibration.md) later to make discs sharper.

The details for each step follow.

## 1. Find your drive

Connect the burner and check its name:

```bash
$ lsscsi -g
[2:0:0:0]  cd/dvd  PIONEER  BD-RW BDR-UD03  1.14  /dev/sr0  /dev/sg1
```

Linux gives it two names. `/dev/sr0` is the one HoloBurn needs. Remember the second one, `/dev/sg1` here, in case calibration asks for it later.

## 2. Start HoloBurn

```sh
curl -fsSL https://holoburn.com/install.sh | sh
```

Answer yes when it asks about your drive. If it found more than one, pick the one from step 1.

## 3. Check that it works

1. Open `http://localhost:8765`. If you answered yes to network access, the machine's address also works from another computer.
2. Look at the drive status at the bottom of the left menu. If it says `No drive`, see [The drive isn't found](Troubleshooting.md#the-drive-isnt-found).
3. Put in a blank disc and [check it](Discs.md#check-the-media-id).

Everything you make is stored in the `data` folder. [Backup and upgrade](Backup-and-Upgrade.md) explains what to keep.

## 4. Lock it

**HoloBurn has no login until you set one.** Anyone on your network who can open the page can use it and burn discs. Set a password in **Settings > Security**. The [Security](Security.md) page explains it, and how to reach HoloBurn safely from outside. Never open the port to the internet.

## Other ways to install

Docker Compose by hand. Run one line at a time. On Linux and macOS:

```bash
mkdir holoburn
cd holoburn
curl -o docker-compose.yaml https://raw.githubusercontent.com/Tymec/holoburn/main/docker-compose.nodrive.yaml
docker compose up -d
```

On Windows, in PowerShell:

```powershell
mkdir holoburn
cd holoburn
curl.exe -o docker-compose.yaml https://raw.githubusercontent.com/Tymec/holoburn/main/docker-compose.nodrive.yaml
docker compose up -d
```

For a burner on Linux, also get the drive file before the last line:

```bash
curl -o docker-compose.override.yaml https://raw.githubusercontent.com/Tymec/holoburn/main/docker-compose.drive.yaml
```

The [drive file](../../docker-compose.drive.yaml) expects the burner at `/dev/sr0`, and the container won't start if it isn't there. If yours has another name, change it in that file.

An older setup with the single [docker-compose.yaml](../../docker-compose.yaml), which already includes the drive, keeps working as it is.

## Build it yourself

```bash
git clone https://github.com/Tymec/holoburn.git
cd holoburn
docker compose up -d --build
```

The first build compiles the disc tools from source, so it takes a while.

## Next

[Make your first disc](First-Disc.md).
