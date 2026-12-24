"""The fake burner (docs/specs/mock-drive.md, section 3.4): stands in for growisofs, `xorriso -as cdrecord` and cdrdao
(mock_drive/cdrdao.py).

MockBackend.job_command() runs it as `python -m mock_drive.burner -- <the real command line>`. It parses that command
line, checks the disc in the mock drive (there, blank or rewritable, the right kind, room for the ISO), prints the
real tool's lines with progress at the profile's speed (scaled by the mock speed), and at the end writes the ISO's last
READ_SECTORS sectors into the disc's `tail`, so the disc-ID read after the burn finds exactly what was stamped. It
reads only the tail of the ISO.

`-dummy` (xorriso) prints the simulation and changes nothing; it is refused for media the real tools cannot simulate
on (DVD+R, DVD+RW, DVD-RAM, BD). A SIGTERM (Cancel) after writing began leaves the disc `partial` (a void).

Burner faults (section 3.5, armed in the state, `take_fault`): media_not_recognized, usb_disconnect {"at": P},
buffer_underrun {"at": P}, stall {"at": P}, slow_burn {"factor": F}. The tray opened, the disc pulled or the drive
disconnected (from /mock) while the burn runs is a write error too.

The tool texts follow growisofs 7.1 and xorriso 1.5 as far as known; WP0 (transcripts from the owner's drive) may
still correct the wording, which lives in the TEXT_* constants.
"""

import base64
import math
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Optional

from . import profiles, render
from .common import Child, fault_float, out
from .state import disc_view, drive_profile, log_event, take_fault

try:
    from disc_id import READ_SECTORS, SECTOR_SIZE
except ImportError:  # pragma: no cover - imported as a package
    from app.disc_id import READ_SECTORS, SECTOR_SIZE

# growisofs prints "Current Write Speed" in its own 1x units (KiB/s).
GROWISOFS_1X = {"cd": 172, "dvd": 1352, "bd": 4390}
XORRISO_SUFFIX = {"cd": "C", "dvd": "D", "bd": "B"}
NO_DUMMY_PROFILES = frozenset({0x1A, 0x1B, 0x2B, 0x12, 0x41, 0x42, 0x43})  # DVD+RW, DVD+R, DVD+R DL, DVD-RAM, BD
MIN_STEPS, MAX_STEPS = 20, 1000  # progress lines: at most about one per wall second, at least 20

TEXT_NOT_RECOGNIZED = ":-( media is not recognized as recordable DVD: {code:X}"  # growisofs (the app's marker)
TEXT_XORRISO_NOT_RECOGNIZED = ("libburn : SORRY : Unsuitable media detected: profile 0x{code:04X} \"{name}\", "
                               "media is not recognized as recordable")


@dataclass
class Burn:
    engine: str  # "growisofs" | "xorriso"
    device: str
    iso: str
    speed: int
    dummy: bool
    eject: bool
    overwrite: bool = False  # may write over a used rewritable disc: growisofs ...=tty, cdrecord blank=


def parse(argv: list[str]) -> Burn:
    """The real command line (growisofs / xorriso -as cdrecord / cdrecord) -> what to do."""
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        raise ValueError("no command line")
    name = os.path.basename(argv[0])
    args = argv[1:]
    if name == "growisofs":
        device = iso = ""
        speed = 1
        for i, a in enumerate(args):
            if a == "-Z" and i + 1 < len(args) and "=" in args[i + 1]:
                device, iso = args[i + 1].split("=", 1)
            elif a.startswith("-speed="):
                speed = _int(a.split("=", 1)[1], 1)
        return Burn("growisofs", device, iso, speed, "-dry-run" in args, False,
                    "-use-the-force-luke=tty" in args)
    device, speed, iso, blank = "", 1, "", False
    for a in args:
        if a.startswith("dev="):
            device = a[4:]
        elif a.startswith("blank="):
            blank = True
        elif a.startswith("speed="):
            speed = _int(a[6:].rstrip("bBdDcC"), 1)
        elif not a.startswith("-") and "=" not in a and a not in ("cdrecord", "cdrskin"):
            iso = a  # the last plain argument is the track
    return Burn("xorriso" if name == "xorriso" else name, device, iso, speed, "-dummy" in args, "-eject" in args, blank)


def _int(text: str, default: int) -> int:
    try:
        return max(1, int(float(text)))
    except ValueError:
        return default


def write_x(prof: dict[str, Any], family: str, requested: int) -> int:
    """The speed the drive really writes at: the fastest of its speeds that is not above the request."""
    speeds = sorted(prof.get("write_speeds", {}).get(family, []))
    if not speeds:
        return max(1, requested)
    fit = [s for s in speeds if s <= requested]
    return fit[-1] if fit else speeds[0]


def iso_tail(path: str) -> bytes:
    """The last READ_SECTORS sectors of the ISO (never more is read)."""
    size = os.path.getsize(path)
    want = min(size, READ_SECTORS * SECTOR_SIZE)
    with open(path, "rb") as fh:
        fh.seek(size - want)
        return fh.read(want)


class Run:
    def __init__(self, child: Child, burn: Burn) -> None:
        self.child = child
        self.b = burn
        self.dev = burn.device or "/dev/sr0"
        self.disc_key: Optional[str] = None
        self.started = False  # writing began: a stop from here on leaves a partial disc
        self.pct = 0.0
        self.sectors = 0

    # ---------------------------------------------------------------- texts
    def err(self, kind: str, **kw: Any) -> None:
        g = self.b.engine == "growisofs"
        lba = int(self.sectors * self.pct / 100)
        if kind == "no_iso":
            out(f':-( unable to open64("{self.b.iso}",O_RDONLY): No such file or directory' if g
                else f"xorriso : FAILURE : Cannot determine attributes of source file '{self.b.iso}' : No such file or directory")
        elif kind == "absent":
            out(f':-( unable to open64("{self.dev}",O_RDONLY): No such file or directory' if g
                else f"libburn : SORRY : No accessible drive found: '{self.dev}'\nxorriso : FAILURE : Cannot acquire drive '{self.dev}'")
        elif kind == "no_media":
            out(f":-( {self.dev}: no media mounted, exiting..." if g
                else "libburn : SORRY : No media detected in drive\nxorriso : FAILURE : -as cdrecord: Job could not be performed properly.")
        elif kind == "not_recognized":
            out(TEXT_NOT_RECOGNIZED.format(**kw) if g else TEXT_XORRISO_NOT_RECOGNIZED.format(**kw))
        elif kind == "not_blank":
            out(f":-( {self.dev}: media is not blank: -Z needs a blank or rewritable disc" if g
                else "libburn : SORRY : Media is not blank\nxorriso : FAILURE : -as cdrecord: Job could not be performed properly.")
        elif kind == "needs_overwrite":  # a used rewritable disc and no word that it may go
            out(f"FATAL: {self.dev} already carries isofs!" if g
                else "libburn : FAILURE : Drive holds closed media with data detected. Need blank media\n"
                     "xorriso : FAILURE : -as cdrecord: Job could not be performed properly.")
        elif kind == "no_room":
            out(f":-( {self.dev}: {kw['free']} blocks are free, {kw['need']} to be written!" if g
                else f"xorriso : FAILURE : Image size {kw['need']}s exceeds free space on media {kw['free']}s")
        elif kind == "no_room_cd":
            # xorriso -as cdrecord on a CD that is too small for the image. The app's REJECTED_MEDIA_MARKERS has "exceeds free space",
            # so the refused blank stays in the batch.
            out(f"xorriso : FAILURE : Image size {kw['need']}s exceeds free space on media {kw['free']}s")
        elif kind == "no_dummy":
            out(f"libburn : SORRY : Simulated writing is not possible with media type {kw['name']}\n"
                "xorriso : FAILURE : -as cdrecord: Job could not be performed properly.")
        elif kind == "usb_disconnect":
            out(f":-[ WRITE@LBA={lba:x}h failed with SK=4h/ASC=08h/ACQ=03h]: Input/output error\n:-( write failed: Input/output error" if g
                else f"libburn : FAILURE : SCSI error on write({lba},16): [4 08 03] Logical unit communication CRC error\n"
                     "libburn : FAILURE : Failed to write to drive\nxorriso : FAILURE : -as cdrecord: Job could not be performed properly.")
        elif kind == "buffer_underrun":
            out(f":-[ WRITE@LBA={lba:x}h failed with SK=3h/ASC=0Ch/ACQ=09h]: Input/output error\n:-( write failed: Input/output error" if g
                else f"libburn : FAILURE : SCSI error on write({lba},16): [3 0C 09] Write error - loss of streaming (buffer underrun)\n"
                     "xorriso : FAILURE : -as cdrecord: Job could not be performed properly.")
        elif kind == "no_medium_now":
            out(f":-[ WRITE@LBA={lba:x}h failed with SK=2h/ASC=3Ah/ACQ=00h]: No medium found\n:-( write failed: No medium found" if g
                else f"libburn : FAILURE : SCSI error on write({lba},16): [2 3A 00] Medium not present\n"
                     "xorriso : FAILURE : -as cdrecord: Job could not be performed properly.")

    def progress_line(self, x: float, remaining_s: float) -> str:
        done = int(self.sectors * SECTOR_SIZE * self.pct / 100)
        total = self.sectors * SECTOR_SIZE
        if self.b.engine == "growisofs":
            m, s = divmod(int(remaining_s), 60)
            return f"{done:>11}/{total} ({self.pct:4.1f}%) @{x:.1f}x, remaining {m}:{s:02d} RBU 100.0% UBU  99.8%"
        fam = self.family
        return (f"xorriso : UPDATE : Writing: {int(self.sectors * self.pct / 100):>9}s {self.pct:6.1f}%   fifo 100%  "
                f"buf  99%  {x:4.1f}x{XORRISO_SUFFIX.get(fam, 'D')}")

    # ---------------------------------------------------------------- the run
    def main(self) -> int:
        if not self.b.iso or not os.path.isfile(self.b.iso):
            self.err("no_iso")
            return 1 if self.b.engine == "growisofs" else 5
        size = os.path.getsize(self.b.iso)
        self.sectors = max(1, math.ceil(size / SECTOR_SIZE))
        plan = self.check()
        if isinstance(plan, int):
            return plan
        x, faults, speed = plan
        self.header(x)
        return self.write(x, faults, speed)

    def check(self) -> Any:
        """Everything the real tool checks before it writes. An int is the exit code of a refusal; else the plan."""
        with self.child.state.edit() as d:
            cond = render.condition(d)
            log_event(d, "burner", f"{self.b.engine}{' -dummy' if self.b.dummy else ''} {os.path.basename(self.b.iso)} ({cond})")
            if cond == "absent":
                self.err("absent")
                return 255 if self.b.engine == "growisofs" else 5
            if cond in ("tray_open", "no_disc", "loading"):
                self.err("no_media")
                return 1 if self.b.engine == "growisofs" else 5
            prof = drive_profile(d)
            disc = disc_view(d, d["drive"].get("slot"))
            assert disc is not None
            self.disc_key = disc["key"]
            code, name = disc["profile"]
            self.family = render.base_family(disc["family"])
            cannot = cond == "not_recognised" or disc["family"] not in prof.get("writes", [])
            if self.b.engine == "growisofs" and self.family == "cd":
                cannot = True  # growisofs writes DVD and BD only: "media is not recognized as recordable DVD: 9"
            if take_fault(d, "media_not_recognized", "burner") is not None or cannot:
                self.err("not_recognized", code=code, name=name)
                return 1 if self.b.engine == "growisofs" else 5
            if self.b.dummy and code in NO_DUMMY_PROFILES:
                self.err("no_dummy", name=name)
                return 5
            erasable = bool(disc.get("erasable"))
            if not erasable and disc["state"] != "blank":
                self.err("not_blank")
                return 1 if self.b.engine == "growisofs" else 5
            # A used CD-RW is closed until it is blanked; growisofs without a terminal overwrites only with its tty flag.
            if disc["state"] != "blank" and not self.b.overwrite and (self.b.engine == "growisofs" or self.family == "cd"):
                self.err("needs_overwrite")
                return 1 if self.b.engine == "growisofs" else 5
            free = int(disc["sectors"]) if erasable else int(disc["sectors"]) - int(disc.get("written_sectors") or 0)
            if self.family == "cd" and self.b.engine != "growisofs":
                # disc-at-once (-dao) uses the whole ATIP capacity, not the packet count the drive reports as free
                free = render.atip_sectors(disc) - (0 if erasable else int(disc.get("written_sectors") or 0))
            if self.sectors > free:
                self.err("no_room_cd" if self.family == "cd" else "no_room", free=free, need=self.sectors)
                return 1 if self.b.engine == "growisofs" else 5
            faults = {}
            if not self.b.dummy:  # a laser-off run cannot lose the drive halfway in the mock: the faults wait for a real burn
                for f in ("usb_disconnect", "buffer_underrun", "stall", "slow_burn"):
                    args = take_fault(d, f, "burner")
                    if args is not None:
                        faults[f] = args
            x = write_x(prof, self.family, self.b.speed)
            speed = max(1, int(d.get("speed") or 1))
            self.disc_name = name
            self.disc_state = disc["state"]
            self.free = free
        return x, faults, speed

    def header(self, x: int) -> None:
        dev = self.dev
        if self.b.engine == "growisofs":
            out(f"Executing 'builtin_dd if={self.b.iso} of={dev} obs=32k seek=0'")
            out(f'{dev}: "Current Write Speed" is {x:.1f}x{GROWISOFS_1X.get(self.family, 1352)}KBps.')
            return
        out("xorriso 1.5.6 : RockRidge filesystem manipulator, libburnia project.")
        out("")
        out(f"Drive current: -outdev '{dev}'")
        out(f"Media current: {self.disc_name}")
        out(f"Media status : is {'blank' if self.disc_state == 'blank' else 'written , is closed'}")
        out(f"Media summary: 0 sessions, 0 data blocks, 0 data, {self.free * SECTOR_SIZE // (1024 * 1024)}m free")
        if self.b.dummy:
            out("xorriso : NOTE : -dummy mode: the drive is asked to simulate the write, nothing is burned")
        out(f"Starting to write CD/DVD/BD at speed {x}x in real SAO mode for single session.")
        out("Beginning to write data track.")

    def write(self, x: int, faults: dict[str, dict[str, Any]], speed: int) -> int:
        one_x = profiles.ONE_X_KBS.get(self.family, 1385) * 1000
        slow = fault_float(faults.get("slow_burn"), "factor", "x", default=1.0) if "slow_burn" in faults else 1.0
        real_s = self.sectors * SECTOR_SIZE / (one_x * x) * max(1.0, slow)  # the real tool's time
        wall_s = real_s / speed
        steps = int(min(MAX_STEPS, max(MIN_STEPS, wall_s)))
        stop_at = {f: max(0.0, min(100.0, fault_float(a, "at", "p", "percent", default=50.0)))
                   for f, a in faults.items() if f != "slow_burn"}
        self.started = True
        start = time.monotonic()
        last_check = 0.0
        for i in range(1, steps + 1):
            target = 100.0 * i / steps
            hit = [(p, f) for f, p in stop_at.items() if self.pct < p <= target or (p == 0 and i == 1)]
            if hit:
                p, f = min(hit)
                self.pct = p
                out(self.progress_line(x, real_s * (1 - p / 100)), end="\r")
                return self.fail(f)
            if not self.child.sleep(wall_s / steps):
                return self.cancelled()
            self.pct = target
            now = time.monotonic()
            if now - last_check >= 0.2 or i == steps:  # the state file: the tray, the disc and the cable, from /mock
                last_check = now
                gone = self.drive_gone()
                if gone:
                    return self.fail(gone)
            out(self.progress_line(x, real_s * (1 - target / 100)), end="\r")
        if self.child.stopped:
            return self.cancelled()
        self.finish(x, time.monotonic() - start)
        return 0

    def drive_gone(self) -> str:
        d = self.child.state.snapshot()
        drv = d["drive"]
        if not drv.get("connected", True):
            return "usb_disconnect"
        if drv.get("tray") == "open" or drv.get("slot") != self.disc_key:
            return "no_medium_now"
        return ""

    def finish(self, x: int, took: float) -> None:
        dev = self.dev
        g = self.b.engine == "growisofs"
        if g:
            out(f"builtin_dd: {self.sectors}*2KB out @ average {x:.1f}x{GROWISOFS_1X.get(self.family, 1352)}KBps")
            out(f"{dev}: flushing cache")
            out(f"{dev}: closing track")
            out(f"{dev}: closing {'session' if self.family == 'bd' else 'disc'}")
        else:
            out(f"xorriso : UPDATE : Closing track/session. Working since {int(took)} seconds")
        if not self.b.dummy:
            tail = iso_tail(self.b.iso)
            with self.child.state.edit() as d:
                disc = d["discs"].get(self.disc_key)
                if disc is not None:
                    disc.update(state="finalized", written_sectors=self.sectors, post_gap=0,
                                tail=base64.b64encode(tail).decode("ascii"),
                                burned_iso=os.path.basename(self.b.iso), burned_at=round(time.time(), 3))
                log_event(d, "burner", f"burn done: {self.disc_key} finalized, {self.sectors} sectors")
        else:
            with self.child.state.edit() as d:
                log_event(d, "burner", "laser-off run done: nothing written")
            out("xorriso : NOTE : -dummy mode prevented actual writing")
        if not g:
            out(f"Writing to '{dev}' completed successfully.")
        if self.b.eject:
            with self.child.state.edit() as d:
                d["drive"]["tray"] = "open"
                if drive_profile(d).get("close") == "slot":
                    d["drive"]["slot"] = None
                log_event(d, "burner", "-eject: tray open")

    def void(self, why: str) -> None:
        """The disc is spoiled where the write stopped (a dummy run never touches it)."""
        with self.child.state.edit() as d:
            disc = d["discs"].get(self.disc_key) if self.disc_key else None
            if disc is not None and self.started and not self.b.dummy:
                disc.update(state="partial", written_sectors=int(self.sectors * self.pct / 100), tail=None, post_gap=0,
                            burned_iso=os.path.basename(self.b.iso), burned_at=round(time.time(), 3))
                for k in ("iso_id", "disc_serial"):
                    disc.pop(k, None)
            if why == "usb_disconnect":
                d["drive"]["connected"] = False
            log_event(d, "burner", f"burn stopped at {self.pct:.1f}%: {why}" + (" (disc partial)" if self.started and not self.b.dummy else ""))

    def fail(self, why: str) -> int:
        out("")
        if why == "stall":
            with self.child.state.edit() as d:
                log_event(d, "burner", f"stalled at {self.pct:.1f}% (fault): waiting for a cancel")
            self.child.hang()
            return self.cancelled()
        self.void(why)
        self.err(why)
        return 255 if why == "usb_disconnect" else 1 if self.b.engine == "growisofs" else 5

    def cancelled(self) -> int:
        self.void("cancelled (SIGTERM)")
        self.child.die_by_sigterm()
        return 143


def main(argv: Optional[list[str]] = None) -> int:
    child = Child("burner")
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--"]:
        args = args[1:]
    if args and os.path.basename(args[0]) == "cdrdao":
        from .cdrdao import run  # (it builds on this module)

        return run(child, args[1:])
    try:
        burn = parse(args)
    except ValueError as exc:
        out(f"[mock] burner: {exc}")
        return 2
    return Run(child, burn).main()


if __name__ == "__main__":
    sys.exit(main())
