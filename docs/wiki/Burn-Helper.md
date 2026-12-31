# Burn helper

Docker on Windows and macOS can't reach a disc drive. The burn helper is a small program for the computer that has the drive. While it runs, the **Burn** button in HoloBurn writes the disc on that computer.

It is optional. You don't need it to design discs, to [download ISOs and burn them with another program](Burning-and-Viewing.md#burn-on-another-computer), or when HoloBurn runs on Linux with its own drive.

> **It has not been tried on a real drive yet.** It burned correct discs in virtual machines with a simulated drive: DVD-R, DVD+R and BD-R on Windows 11, and DVD-R and DVD+R on macOS 15 (Intel). Use a cheap blank first, and please [tell us how it went](https://github.com/Tymec/holoburn/issues).

## Set it up

You need Python 3.9 or newer on the computer with the drive. If it is missing, the helper tells you how to install it.

1. Open HoloBurn at the address you normally use. If the drive is on another computer than HoloBurn, use the network address, like `http://192.168.1.20:8765`, and not `localhost`.
2. Go to **Settings > Assistants & Worker**, find **Burn Helper**, and download the file for your system.
3. Start it on the computer with the drive:
   - **Windows:** double-click `holoburn-burn-helper.cmd`. Windows may warn about a downloaded file: choose **More info** and **Run anyway**, or **Run**. Then allow it to make changes, because Windows lets only an administrator send burn commands to a drive.
   - **macOS:** open Terminal and run `sh ~/Downloads/holoburn-burn-helper.command`. macOS asks if Terminal may use your Downloads folder, and later, when HoloBurn reads a burned disc, files on a removable volume. Click **Allow** both times.
4. The card in Settings now says **Connected**. Leave the helper's window open while you burn.

The next time, only start the same file again. There is nothing to install or type in.

## Burn

Press **Burn** as usual. HoloBurn asks the same questions, asks for the [Burn PIN](Security.md) if you set one, and writes the burn in your batch log. An assistant's burn request still needs your approval.

The helper first copies the image to its own computer, so that a slow network can't ruin the disc. It needs free space for that: 4.7 GB for a DVD and 25 GB for a BD-R. The copy is deleted after the burn.

Don't close the window, and don't let the computer sleep, during a burn.

When you put in a blank disc, macOS asks what to do with it: click **Ignore**. Stay logged in on the Mac: at the login screen macOS ejects blank discs.

## What it can write

| Disc | Windows | macOS |
|---|---|---|
| DVD-R, DVD+R | Yes | Yes |
| CD-R (picture or data) | Yes | Yes |
| BD-R 25 GB | Yes | Only with growisofs, see below |
| Rewritable discs, dual layer discs | No | No |
| Music CDs, calibration discs | No | No |

A BD-R for HoloBurn must be written without spare areas, or the picture moves. Apple's own tools can't promise that, so without growisofs the helper refuses a BD-R before it writes anything. To get growisofs, install [Homebrew](https://brew.sh) and run `brew install dvd+rw-tools`. Homebrew can't be installed on Intel Macs any more: there, use [MacPorts](https://www.macports.org) and run `sudo port install dvdrw-tools`.

[Calibration](Calibration.md) needs a drive connected to the HoloBurn server itself, on Linux.

## Is it safe?

- The helper calls HoloBurn. It opens no port, so nothing on your network can connect to it.
- The file you download holds a private key for your HoloBurn. Every message is signed with it, both ways. Don't share the file.
- The key does not hide the data: with a plain `http://` address, someone on your network could see the image being copied.
- The download contains the key. With a plain `http://` address, someone who captures that download, and can also change the traffic on your network, could pretend to be your HoloBurn and start a burn without the Burn PIN. Download the file over `https://`, on the HoloBurn server itself, or on a network you trust. If it may have been captured, download a new file there: the old key stops working.
- Only one helper works at a time. Downloading a new file switches the old one off, and **Remove Helper** in Settings does too.
- If the HoloBurn server has a drive of its own, that one is used and not the helper's.

## If it does not work

- **The card says Offline.** The helper is not running, or it can't reach HoloBurn. Its window says which address it tries. If that address is wrong, open HoloBurn at the right one and download the file again.
- **No disc drive was found.** Connect the drive. The helper keeps looking.
- **This Mac has more than one disc burner.** Disconnect all but one. Apple's tools can't promise that the disc is written in the drive that was checked.
- **Another program is using the drive.** Close Explorer or Finder windows that show the disc, and other burning programs.
- **You use `https` with a certificate you made yourself.** The helper refuses it. Use the `http` address in your own network.
- **The window closed or the computer stopped during a burn.** The disc is most likely ruined. HoloBurn marks the burn as failed after about three minutes.

## How it was tested

Automatic tests run the whole way from the **Burn** button to a simulated drive, and compare every byte of the disc with the image: DVD-R, DVD+R and BD-R. The same three also passed in a Windows 11 virtual machine with a small image. That test starts the helper with administrator rights already, so the Windows permission question after a double-click is not tested. For CD-R only the commands were checked, because the simulated drive has no CDs. On macOS 15.8.5 in a virtual machine (Intel) DVD-R and DVD+R passed with Apple's tools, started in Terminal from the Downloads folder, and a BD-R was refused with the disc untouched. Burning with growisofs on a Mac and Macs with Apple silicon were not tested.
