"""The fake cdrdao: `cdrdao write|simulate --device D --driver R --speed N -n <toc>` on the mock drive.

It reads the TOC file for the tracks and their lengths, checks the disc, prints cdrdao's lines (1.2.5: worded after its
source, not yet compared with a real burn) and leaves the disc as the real one would: the picture's last sectors, then the
post-gap. Every failure ends with exit code 1. Like the real tool it asks for Enter when the disc is not blank, takes a
closed input for a yes, and then opens and closes the tray (here only a line in the event log).
"""

import base64
import os
import re
import select
import sys
import time
from typing import Any, Optional

from . import render
from .burner import Burn, Run, _int, iso_tail, write_x
from .common import TICK_S, Child, out
from .state import disc_view, drive_profile, log_event, take_fault

BLOCK = 2352  # cdrdao counts its MB in raw blocks, whatever the track holds
USAGE_FLAGS = ("--eject", "--reload", "--overburn", "--force", "--multi")  # HoloBurn must never pass these


def _text(raw: str) -> str:
    """A quoted TOC string: its octal bytes put back."""
    return os.fsdecode(re.sub(rb"\\(\d{3})", lambda m: bytes([int(m[1], 8)]), raw.encode("latin-1")))


def _msf(text: str) -> int:
    m, s, f = (int(x) for x in text.split(":"))
    return (m * 60 + s) * 75 + f


def read_toc(path: str) -> tuple[list[dict[str, Any]], str, int]:
    """(tracks with mode and sectors, the data file, the ZERO sectors after it). OSError or ValueError: not usable."""
    tracks: list[dict[str, Any]] = []
    picture, gap = "", 0
    with open(path, encoding="ascii") as fh:
        for line in fh:
            word, _, rest = line.strip().partition(" ")
            if word == "TRACK":
                tracks.append({"mode": rest, "sectors": 0})
            elif word in ("FILE", "DATAFILE"):
                name = _text(rest[1 : rest.rindex('"')])
                size, unit = os.path.getsize(name), BLOCK if word == "FILE" else 2048
                if size % unit:
                    raise ValueError(f"{name} is not whole sectors")
                tracks[-1]["sectors"] += size // unit
                if word == "DATAFILE":
                    picture, gap = name, 0
            elif word in ("ZERO", "SILENCE"):
                tracks[-1]["sectors"] += _msf(rest)
                gap += _msf(rest)
    if not tracks or not picture:
        raise ValueError("no tracks")
    return tracks, picture, gap


class CdrdaoRun(Run):
    def main(self) -> int:
        try:
            self.tracks, self.picture, self.post_gap = read_toc(self.b.iso)
        except (OSError, ValueError, IndexError):
            out(f'ERROR: Toc file "{self.b.iso}" is inconsistent.')
            return 1
        self.sectors = sum(t["sectors"] for t in self.tracks)
        out("Cdrdao version 1.2.5 - (C) Andreas Mueller <andreas@daneb.de>")
        plan = self.check()
        if isinstance(plan, int):
            return plan
        self.header(plan[0])
        return 1 if (rc := self.write(*plan)) not in (0, 143) else rc

    def check(self) -> Any:
        with self.child.state.edit() as d:
            cond = render.condition(d)
            log_event(d, "burner", f"cdrdao {'simulate' if self.b.dummy else 'write'} {os.path.basename(self.b.iso)} ({cond})")
            if cond == "absent":
                out(f"ERROR: Cannot open SCSI device '{self.dev}': No such file or directory\nERROR: Cannot setup device {self.dev}.")
                return 1
            if cond in ("tray_open", "no_disc", "loading"):
                out("WARNING: Unit not ready, still trying...\nERROR: Unit not ready, giving up.")
                return 1
            prof = drive_profile(d)
            disc = disc_view(d, d["drive"].get("slot"))
            assert disc is not None
            self.disc_key = disc["key"]
            self.family = render.base_family(disc["family"])
            if (take_fault(d, "media_not_recognized", "burner") is not None or cond == "not_recognised" or self.family != "cd"
                    or disc["family"] not in prof.get("writes", [])):
                out("ERROR: Cannot determine status of inserted medium.")
                return 1
            faults = {f: a for f in ("usb_disconnect", "buffer_underrun", "stall", "slow_burn") if not self.b.dummy
                      and disc["state"] == "blank" and (a := take_fault(d, f, "burner")) is not None}
            x, speed, free, blank = write_x(prof, "cd", self.b.speed), max(1, int(d.get("speed") or 1)), render.atip_sectors(disc), disc["state"] == "blank"
        if not blank:
            return self.reload()
        if self.sectors > free:
            out(f"ERROR: Length of toc ({self.sectors} blocks) exceeds capacity of CD-R ({free} blocks).\n"
                "Please use option '--overburn' to start write process anyway.")
            return 1
        return x, faults, speed

    def reload(self) -> int:
        out("Disk seems to be written - hit return to reload disk.")
        while True:
            answered = select.select([sys.stdin], [], [], TICK_S)[0]
            if self.child.stopped:
                return self.cancelled()
            if answered:
                break
        out("Reloading disk...")
        with self.child.state.edit() as d:
            log_event(d, "burner", "cdrdao reloads the disc: tray opened and closed")
        out("ERROR: Inserted disk is not empty and not appendable.")
        return 1

    def header(self, x: int) -> None:
        out(f"Starting write {'simulation ' if self.b.dummy else ''}at speed {x}...")
        out("Using generic SCSI-3/MMC - Version 2.0 (options 0x0010)")
        self.track_ends = []
        end = 0
        for t in self.tracks:
            end += t["sectors"]
            self.track_ends.append(end)
        self.shown = 0
        self.show_tracks()

    def show_tracks(self) -> None:
        """The line of every track the write has reached."""
        done = self.sectors * self.pct / 100
        while self.shown < len(self.tracks) and (self.shown == 0 or done >= self.track_ends[self.shown - 1]):
            mode = self.tracks[self.shown]["mode"]
            self.shown += 1
            out(f"Writing track {self.shown:02d} (mode {mode}/{mode} )...")

    def progress_line(self, x: float, remaining_s: float) -> str:
        self.show_tracks()
        total = self.sectors * BLOCK >> 20
        return f"Wrote {int(self.sectors * self.pct / 100) * BLOCK >> 20} of {total} MB (Buffers 100%  98%)."

    def err(self, kind: str, **kw: Any) -> None:
        out("ERROR: Write data failed." + ("\nERROR: Writing failed - buffer under run?" if kind == "buffer_underrun" else "\nERROR: Writing failed."))

    def finish(self, x: int, took: float) -> None:
        out("")
        out(f"Wrote {self.sectors} blocks. Buffer fill min 98%/max 100%.")
        with self.child.state.edit() as d:
            disc = d["discs"].get(self.disc_key)
            if self.b.dummy:
                log_event(d, "burner", "laser-off run done: nothing written")
            elif disc is not None:
                disc.update(state="finalized", written_sectors=self.sectors, post_gap=self.post_gap,
                            tail=base64.b64encode(iso_tail(self.picture)).decode("ascii"),
                            burned_iso=os.path.basename(self.b.iso), burned_at=round(time.time(), 3))
                log_event(d, "burner", f"burn done: {self.disc_key} finalized, {self.sectors} sectors, {len(self.tracks)} tracks")
        out("Simulation finished successfully." if self.b.dummy else "Writing finished successfully.")


def run(child: Child, args: list[str]) -> int:
    """args: the command line after `cdrdao`."""
    device, speed, toc = "", 1, ""
    rest = iter(args[1:])
    for a in rest:
        if a == "--device":
            device = next(rest, "")
        elif a == "--speed":
            speed = _int(next(rest, ""), 1)
        elif a == "--driver":
            next(rest, "")
        elif a in USAGE_FLAGS:
            out(f"[mock] cdrdao: HoloBurn must not pass {a}")
            return 2
        elif not a.startswith("-"):
            toc = a
    if args[:1] not in (["write"], ["simulate"]) or not toc:
        out("[mock] cdrdao: only write and simulate with a TOC file are known")
        return 2
    return CdrdaoRun(child, Burn("cdrdao", device, toc, speed, args[0] == "simulate", False)).main()
