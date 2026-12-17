# FAQ

### Do I need a special burner?

No. You need an ordinary DVD burner, but not every model gives timing that is clean enough for calibration. See [Supported drives](Supported-Drives.md).

### Does it run on Windows or macOS?

Yes, for designing. The container can't reach a disc drive there, so you [build the disc image](Getting-Started.md#windows-design-in-holoburn-burn-with-another-program) and [burn it with another program](Burning-and-Viewing.md#burn-on-another-computer). To burn and calibrate from HoloBurn, run it on Linux. You can use the web page from any computer.

### Can it damage my drive or my player?

HoloBurn writes normal data with the normal burning programs. It doesn't change the drive's firmware. A hologram disc without a [Mixtape](Mixtape.md) has no files on it, so a computer may say it is empty or unreadable. That is expected.

### Can I try it without a burner?

Yes. One command [starts a trial](Getting-Started.md#try-it-first-without-a-burner). You can import models, see the LED preview and build disc images. Only the burn and the calibration need a drive.

### Why does my photo show no hologram?

A camera sees the picture from one point only, and only in the right direction. Put it exactly where your eye was. A video that slides sideways shows the depth. See [Take a photo or video](Burning-and-Viewing.md#take-a-photo-or-video).

### Can I get colour?

Not in the way a photo has colour. The rainbow comes from the angle of the light.

### Can I erase and reuse a disc?

Not in HoloBurn. DVD-R and BD-R can be written once. Rewritable discs (DVD-RW, DVD+RW, DVD-RAM, BD-RE) can be burned too, but give a dimmer, lower-contrast image. See [Discs](Discs.md).

### Can I use CD-R?

No. HoloBurn makes DVD and BD-R images only.

### Why is every DVD image the same size?

The picture covers the disc, so the image has to fill the disc, even for a small design.

### Can HoloBurn recognise a disc I burned?

Yes, if it was burned from this version on. A tiny ID at the rim of the disc names the image and the burn. Put the disc in the drive and HoloBurn finds the log entry and the result. See [Disc ID](Disc-ID.md). Older discs and BD-R have none.

### Is my data sent anywhere?

Not by default. Depth maps are made on your machine after one model download. Data only leaves it if you import from a URL or Sketchfab, use Hugging Face for depth maps, or set up an AI provider.

### Can I sell the discs?

Check the licence of the model or image you used. HoloBurn's own licence is in the [LICENSE](../../LICENSE) file.

### What licence is HoloBurn under, and where is the source of the Docker image?

HoloBurn's own code is MIT. The Docker images also contain HoloStudio3D and disc-probe (GPL-3.0-or-later), Debian packages and Python libraries, each under its own licence. The licence texts and a list of what is inside are in the image under `/usr/share/doc/holoburn/` and in [THIRD-PARTY-NOTICES.md](../../THIRD-PARTY-NOTICES.md). The source code that goes with each release's images is attached to that version's [GitHub release](https://github.com/Tymec/holoburn/releases): the HoloStudio3D and disc-probe source with our changes, the Debian source packages, and the source of the libraries bundled in Python wheels.
