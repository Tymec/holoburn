"""MockBackend: the DriveBackend of the mock drive (docs/specs/mock-drive.md, sections 2 and 3.4-3.5).

It answers the seam's calls from MockState: the probe returns rendered tool text (so the app's real parsers run),
the tray commands move the mock tray the way each profile's drive does (the UD03 fails to close exactly as in M5.9),
read_tail returns the disc's tail bytes, and the faults of section 3.5 that belong to the drive (probe, tray, read_tail,
connect) fire here. Burns and calibration run as child processes: job_command() turns growisofs / xorriso into
`python -m mock_drive.burner` and disc-probe into `python -m mock_drive.discprobe` (WP3).
"""

import asyncio
import base64
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional, Union

from . import profiles, render
from .state import MockState, disc_view, drive_profile, log_event, take_fault

try:
    import tray_caps
    from disc_id import READ_SECTORS, SECTOR_SIZE, StuckRead, build_tail_block, find_tail
    from drive_backend import TRAY_CLOSE_HELP
except ImportError:  # pragma: no cover - imported as a package
    from app import tray_caps
    from app.disc_id import READ_SECTORS, SECTOR_SIZE, StuckRead, build_tail_block, find_tail
    from app.drive_backend import TRAY_CLOSE_HELP

EJECT_S = 1.5
CLOSE_S = 2.0
STATE_ENV = "HOLOBURN_MOCK_STATE"  # the state file, for the WP3 child processes
APP_DIR = Path(__file__).resolve().parents[1]  # app/: holds mock_drive and the modules the children import


def tail_bytes(disc: dict[str, Any]) -> bytes:
    """The last READ_SECTORS sectors of a written disc, as disc_id finds them: what a burn wrote (disc.tail, followed by
    disc.post_gap empty sectors on an audio CD), or what its type carries."""
    size = READ_SECTORS * SECTOR_SIZE
    if disc.get("tail"):
        data = base64.b64decode(disc["tail"])
    elif disc.get("iso_id") and profiles.disc_type(disc["type"]).get("tail") in ("holoburn", "unknown-id"):
        data = build_tail_block(disc["iso_id"], disc.get("disc_serial"), "mock", media_id=disc.get("mid"))
    else:
        data = b""  # a foreign disc: data, but no HoloBurn record
    data = data[-size:]
    data = b"\0" * (size - len(data)) + data
    total, gap = int(disc.get("written_sectors") or 0), int(disc.get("post_gap") or 0)
    if not gap:
        return data
    return find_tail(total, READ_SECTORS, lambda end: (data if end == total - gap else b"\0" * size, None))


class MockBackend:
    """A DriveBackend over MockState. `device` is "mock:<DISC_DEVICE>" so every panel shows it is not a real drive."""

    name = "mock"

    def __init__(self, state: Optional[MockState] = None, device: str = "/dev/sr0") -> None:
        self.state = state if state is not None else MockState()
        self._device = device

    @classmethod
    def from_env(cls, data_dir: Union[str, Path]) -> "MockBackend":
        """The server's mock: state in DATA_DIR/mock/state.json, shared with the WP3 child processes."""
        dev = os.environ.get("DISC_DEVICE", "/dev/sr0")
        return cls(MockState(Path(data_dir) / "mock" / "state.json"), dev)

    @property
    def device(self) -> str:
        return f"mock:{self._device}"

    # ------------------------------------------------------------ presence and probe

    def present(self) -> bool:
        d = self.state.snapshot()
        return not drive_profile(d).get("absent") and bool(d["drive"].get("connected", True))

    def identity(self) -> Any:
        """Changes when the drive is plugged in again, like the device node's; None while it is unplugged."""
        return ("mock", self.state.snapshot()["drive"].get("plugs", 0)) if self.present() else None

    def _hung(self) -> bool:
        """The drive_hang fault: no command is answered until a replug (which clears the fault)."""
        return "drive_hang" in self.state.snapshot()["faults"]

    async def _wait_while_hung(self) -> None:
        while self._hung():
            await asyncio.sleep(0.05)

    async def probe_raw(self) -> tuple[str, str]:
        with self.state.edit() as d:
            hang = take_fault(d, "probe_hang")
            busy = take_fault(d, "busy_drive")
            no_media = take_fault(d, "no_media")
            base = float(drive_profile(d).get("probe_s", 2.5))
            log_event(d, "backend", "probe")
        await asyncio.sleep(self.state.scaled(base))
        await self._wait_while_hung()
        if hang is not None:
            await asyncio.sleep(float(hang.get("s", 30)))  # a hang is real seconds: the test is how the app waits
        if busy is not None:
            return f"error: cannot open {self._device}: Device or resource busy\n", ""
        d = self.state.snapshot()
        if no_media is not None and render.condition(d) == "disc":
            d["drive"]["slot"] = None  # rendered as "finds no disc"; the disc stays in the state
        return render.discprobe_info(d, self._device), render.mediainfo(d, self._device)

    def proc_cdrom_info(self) -> str:
        return render.proc_cdrom_info(self.state.snapshot(), self._device)

    # ------------------------------------------------------------ tray

    def tray_status(self) -> Optional[int]:
        while self._hung():
            time.sleep(0.05)
        with self.state.edit() as d:
            if take_fault(d, "tray_status_none") is not None:
                return None
        prof = drive_profile(d)
        if prof.get("absent") or not d["drive"].get("connected", True) or not prof.get("tray_status", True):
            return None
        cond = render.condition(d)
        if cond == "tray_open":
            return tray_caps.CDS_TRAY_OPEN
        if cond == "no_disc":
            return tray_caps.CDS_NO_DISC
        if cond == "loading":
            return tray_caps.CDS_DRIVE_NOT_READY
        return tray_caps.CDS_DISC_OK

    async def tray_command(self, action: str) -> dict[str, Any]:
        """eject / close as the profile's drive does them. The caller holds DRIVE_LOCK; _run_tray in server.py does the
        verification and the tray_caps records, exactly as for the real drive."""
        if action not in ("eject", "close"):
            raise ValueError(f"unknown tray action {action!r}")
        with self.state.edit() as d:
            prof = drive_profile(d)
            if prof.get("absent") or not d["drive"].get("connected", True):
                return {"ok": False, "output": f"eject: unable to find or open device for: `{self._device}'"}
            if take_fault(d, "busy_drive") is not None:
                return {"ok": False, "output": profiles.EJECT_BUSY.replace("/dev/sr0", self._device)}
            fault = take_fault(d, "eject_fail") if action == "eject" else take_fault(d, "tray_close")
        await asyncio.sleep(self.state.scaled(EJECT_S if action == "eject" else CLOSE_S))
        await self._wait_while_hung()
        if action == "eject":
            return self._eject(fault)
        return self._close(fault)

    def _eject(self, fault: Optional[dict[str, Any]]) -> dict[str, Any]:
        with self.state.edit() as d:
            if fault is not None:
                log_event(d, "backend", "eject failed (fault)")
                return {"ok": False, "output": profiles.EJECT_FAILED}
            drv = d["drive"]
            drv["tray"] = "open"
            if drive_profile(d).get("close") == "slot":
                log_event(d, "backend", f"eject: the slot loader spat out {drv.get('slot')}")
                drv["slot"] = None  # the disc is back on the desk (it stays in `discs`)
            else:
                log_event(d, "backend", "eject: tray open")
        return {"ok": True, "output": ""}

    def _close(self, fault: Optional[dict[str, Any]]) -> dict[str, Any]:
        with self.state.edit() as d:
            prof = drive_profile(d)
            drv = d["drive"]
            mode = (fault or {}).get("mode", "refuse") if fault is not None else None
            how = prof.get("close", "works")
            if mode == "still_open":
                log_event(d, "backend", "close: command ok, the tray stays open (fault)")
                return {"ok": True, "output": ""}
            if mode == "refuse" or how in ("ud03", "no_motor", "slot"):
                errs = prof.get("close_errors", {})
                eject_out = errs.get("eject", profiles.EJECT_CLOSE_EIO)
                sg = errs.get("sg", profiles.SG_ILLEGAL_24)
                log_event(d, "backend", f"close failed ({'fault' if mode else how}): the tray does not move")
                # The same text RealBackend.tray_command builds when `eject -t` and the SG_IO close both fail.
                tried = f"{eject_out}\nSCSI close failed: {sg}".strip()
                return {"ok": False, "output": f"{TRAY_CLOSE_HELP}\n\n{tried}"}
            if drv.get("tray") == "open":
                drv["tray"] = "closed"
                drv["closed_at"] = time.time()
            log_event(d, "backend", "close: tray closed")
            return {"ok": True, "output": ""}

    # ------------------------------------------------------------ disc ID read

    def read_tail(self, timeout: float) -> bytes:
        """The tail of the disc in the drive. Raises like disc_id.read_tail_killable: subprocess.TimeoutExpired when
        the read would hang (the wait is scaled by the speed), OSError when it fails."""
        with self.state.edit() as d:
            cond = render.condition(d)
            disc = disc_view(d, d["drive"].get("slot"))
            timeout_fault = take_fault(d, "read_tail_timeout")
            verify = take_fault(d, "verify_fail")
            log_event(d, "backend", f"read_tail ({cond})")
        if cond != "absent" and self._hung():  # like a reader stuck in the kernel: the kill does not end it
            time.sleep(min(float(timeout), float(timeout) / self.state.speed()))
            raise StuckRead(["mock-read-tail", self._device], timeout, self._hung)
        if cond == "absent":
            raise OSError(f"cannot open {self._device}: No such file or directory")
        if cond != "disc" or disc is None:
            raise OSError(f"cannot open {self._device}: No medium found")
        if timeout_fault is not None or disc.get("unreadable"):
            time.sleep(min(float(timeout), float(timeout) / self.state.speed()))
            raise subprocess.TimeoutExpired(["mock-read-tail", self._device], timeout)
        if disc["state"] == "blank" or not int(disc.get("written_sectors") or 0):
            raise OSError(f"read of {self._device} failed: Input/output error")
        if verify is not None:
            if verify.get("mode") == "different":
                return b"\0" * (READ_SECTORS * SECTOR_SIZE)
            raise OSError(f"read of {self._device} failed: Input/output error")
        return tail_bytes(disc)

    def capacity_sectors(self) -> Optional[int]:
        """Readable sectors of the disc in the drive (the block device size / 2048), None when there is nothing to read."""
        d = self.state.snapshot()
        disc = disc_view(d, d["drive"].get("slot"))
        if render.condition(d) != "disc" or disc is None:
            return None
        written = int(disc.get("written_sectors") or 0)
        return written or None

    # ------------------------------------------------------------ jobs (WP3)

    def job_command(self, kind: str, cmd: list[str]) -> list[str]:
        """The command a drive job really runs: burn tools become the fake burner and disc-probe the fake disc-probe,
        both child processes that get the real command line after "--" (drive_backend.is_wrapped accepts the shape).
        The two disc-probe helpers of the DVD export are faked as well: they read a run's raw data, and a fake run is
        only as complete as the fake disexport needs. Anything else is returned as it is; guarded_job_command still
        refuses it when it would touch a drive."""
        if kind in EXPORT_HELPERS:
            return [sys.executable, "-m", "mock_drive.discprobe", "--", EXPORT_HELPERS[kind], *cmd[2:]]
        tool = job_tool(cmd)
        if tool is None:
            return list(cmd)
        return [sys.executable, "-m", f"mock_drive.{tool}", "--", *cmd]

    def env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOLOBURN_MOCK"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        # The children run `python -m mock_drive.<tool>` from the job's folder: app/ must be on their path.
        app_dir = str(APP_DIR)
        parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and p != app_dir]
        env["PYTHONPATH"] = os.pathsep.join([app_dir, *parts])
        if self.state.path is not None:
            env[STATE_ENV] = str(self.state.path)
        return env


EXPORT_HELPERS = {"calibrate-resolve": "resolve", "calibrate-polyfit": "polyfit"}  # job kind -> fake disc-probe command
BURN_TOOLS = frozenset("growisofs xorriso cdrecord wodim cdrskin cdrdao".split())


def job_tool(cmd: list[str]) -> Optional[str]:
    """"burner", "discprobe" or None: which fake child process stands in for this command line."""
    if not cmd:
        return None
    name = os.path.basename(cmd[0])
    if name in BURN_TOOLS:
        return "burner"
    if name == "discprobe" or (name.startswith("python") and "discprobe" in cmd[1:4]):
        return "discprobe"
    return None
