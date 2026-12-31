# Virtual USB burner

A USB disc burner that exists only in software, to test burning from Windows, macOS and Linux virtual machines without
a drive or discs. It is a development tool and not part of the HoloBurn app.

QEMU connects to it over TCP with the usbredir protocol, and the guest sees a USB burner called
`HOLOBURN VIRTUAL BURNER` with a blank disc in it. It needs only Python 3 (tested with 3.13). It never opens a real
drive: "eject" and "load" only change a flag in the program.

## Use it with a Proxmox VM

1. Copy the folder to the Proxmox node: `scp -r tools/virtual_burner root@NODE:/root/`
2. On the node, start the burner from the folder above it and leave it running:

   ```
   cd /root && python3 -m virtual_burner serve --disc bd-r --out /mnt/BIG/run1
   ```

   Discs: `dvd-r`, `dvd+r`, `bd-r` (25 GB, unformatted) or `none`. The disc file grows to the size of what is burned.
3. Note the VM's current `args`, because the next command replaces them: `qm config VMID | grep ^args`
4. With the VM off, attach the burner, then start the VM:

   ```
   qm set VMID --args '-device qemu-xhci,id=burnusb -chardev socket,id=burnchr,host=127.0.0.1,port=4555,reconnect-ms=1000 -device usb-redir,chardev=burnchr,id=burner,bus=burnusb.0'
   ```

   For macOS use `usb-ehci` in place of `qemu-xhci`: with `qemu-xhci`, macOS 15 found the burner but listed no drive. Do the same
   if a guest does not find the USB controller. macOS also ejects a blank disc while nobody is logged in on its screen. QEMU older than 9.2 needs
   `reconnect=1` in place of `reconnect-ms=1000`.
5. Burn in the guest. Then judge the run on the node:

   ```
   python3 -m virtual_burner check --out /mnt/BIG/run1 --iso /path/to/the.iso --speed 4
   ```

   It prints one PASS or FAIL per line and the order of the commands, and ends with exit code 1 if anything failed.
6. Remove the burner with `qm set VMID --delete args`, or set the old `args` again.

**New blank disc:** stop `serve` with Ctrl+C and start it with another `--out`. QEMU connects again within a second. The
guest sees the burner being unplugged and plugged in, so the VM keeps running.

Anyone who can reach the port can use the burner, so keep it on `127.0.0.1` (the default).

## What the check looks at

- The first write goes to sector 0, no write was refused, and it was not a laser-off test.
- The disc is closed. growisofs leaves a BD-R "appendable" (session closed, disc not finalized). Use
  `--status finalized` to demand a finalized disc.
- BD-R: no FORMAT UNIT and no spare areas, because HoloBurn needs the whole disc. `--allow-format` accepts a format
  without spare areas.
- `--speed 4`: the speed that was set before the first write.
- `--iso`: every byte of the ISO is on the disc.
- `--sequence 'SET STREAMING,WRITE,SYNCHRONIZE CACHE,CLOSE TRACK'`: these commands succeeded in this order.

## Files of a run

- `disc.img`: the written sectors (a sparse file).
- `commands.jsonl`: every SCSI command with its CDB, result and decoded values. Commands that repeat or continue each
  other share one line with a count `n`. `serve --log-every` writes one line for each.
- `state.json`: the disc and drive at the end: status, format requests, spare sectors, speed, SHA-256 of what was sent,
  and `unsupported`, the commands the burner does not know. Look there first if a guest refuses to burn.

## Test the tool itself

```
python3 -m tools.virtual_burner selftest              # from the repository root: burns on all three disc kinds, about 1 s
python -m pytest -q tests/test_virtual_burner.py
```

## Tested with

QEMU 11.1.3 and a Linux 7.0 guest: growisofs 7.1 and xorriso 1.5.6 burned a 40 MB ISO on DVD-R, DVD+R and BD-R, and the
guest read the same bytes back. `usb-ehci` was used for one DVD+R run, `qemu-xhci` for the rest. A Windows 11 guest
(`qemu-xhci`) burned a 40 MB ISO on all three with HoloBurn's burn helper (`tools/burn_helper_vm_test.py`). macOS 15.8.5
(`usb-ehci`) burned a 20 MB ISO on DVD-R and DVD+R the same way, through Apple's `hdiutil`. Other Windows and macOS programs
have not been tried yet.

## Limits

- It accepts data as fast as the guest sends it. Speeds are recorded, not simulated, and no write errors happen.
- More than one session on a disc is only roughly right. There are no CDs, rewritable or dual layer discs.
- It says what a drive should do according to the standards. A pass here does not replace a burn on a real drive.
