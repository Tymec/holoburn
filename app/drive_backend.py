"""The seam between HoloBurn and the optical drive (docs/specs/mock-drive.md, section 2).

Everything that touches the drive hardware goes through the backend returned by get_backend(): the device node check,
the drive probe (disc-probe info, dvd+rw-mediainfo), the kernel's cdrom info file, the tray ioctl and tray commands
(eject, SCSI START STOP UNIT through SG_IO), the disc-ID tail read, and the command line of drive jobs (burns and
calibration). RealBackend is today's behaviour. A mock backend is dropped in with set_backend().
"""

import asyncio
import ctypes
import fcntl
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Union

import tray_caps

try:
    from disc_id import read_tail_killable
except ImportError:  # pragma: no cover - imported as a package
    from app.disc_id import read_tail_killable


class DriveBackend(Protocol):
    name: str  # "real" | "mock"

    @property
    def device(self) -> str: ...  # what the UI shows ("/dev/sr0" or "mock:/dev/sr0")

    def present(self) -> bool: ...  # is there a drive

    async def probe_raw(self) -> tuple[str, str]: ...  # (disc-probe info text, dvd+rw-mediainfo text)

    def proc_cdrom_info(self) -> str: ...  # text of /proc/sys/dev/cdrom/info, "" when it cannot be read

    def tray_status(self) -> Optional[int]: ...  # CDS_* or None (sync; called through asyncio.to_thread)

    async def tray_command(self, action: str) -> dict[str, Any]: ...  # {"ok", "output"}; raises FileNotFoundError
    # when `eject` is missing for an eject

    def read_tail(self, timeout: float) -> bytes: ...  # the last sectors of the disc, bounded by timeout

    def job_command(self, kind: str, cmd: list[str]) -> list[str]: ...  # the command a job really runs

    def env(self) -> dict[str, str]: ...  # environment of drive jobs and the probe


SG_IO = 0x2285  # linux/sg.h
SG_DXFER_NONE = -1
START_STOP_CLOSE_CDB = bytes([0x1B, 0x00, 0x00, 0x00, 0x03, 0x00])  # START STOP UNIT, LoEj=1, Start=1: load the tray
SG_TIMEOUT_MS = 15000


class SgIoHdr(ctypes.Structure):
    """struct sg_io_hdr from linux/sg.h (the layout follows the C struct on this platform)."""

    _fields_ = [
        ("interface_id", ctypes.c_int),
        ("dxfer_direction", ctypes.c_int),
        ("cmd_len", ctypes.c_ubyte),
        ("mx_sb_len", ctypes.c_ubyte),
        ("iovec_count", ctypes.c_ushort),
        ("dxfer_len", ctypes.c_uint),
        ("dxferp", ctypes.c_void_p),
        ("cmdp", ctypes.c_void_p),
        ("sbp", ctypes.c_void_p),
        ("timeout", ctypes.c_uint),
        ("flags", ctypes.c_uint),
        ("pack_id", ctypes.c_int),
        ("usr_ptr", ctypes.c_void_p),
        ("status", ctypes.c_ubyte),
        ("masked_status", ctypes.c_ubyte),
        ("msg_status", ctypes.c_ubyte),
        ("sb_len_wr", ctypes.c_ubyte),
        ("host_status", ctypes.c_ushort),
        ("driver_status", ctypes.c_ushort),
        ("resid", ctypes.c_int),
        ("duration", ctypes.c_uint),
        ("info", ctypes.c_uint),
    ]


_SENSE_KEYS = {
    0x0: "no sense", 0x1: "recovered error", 0x2: "not ready", 0x3: "medium error", 0x4: "hardware error",
    0x5: "illegal request", 0x6: "unit attention", 0x7: "data protect", 0xB: "aborted command",
}


def _describe_sense(sense: bytes) -> str:
    """Sense key, ASC and ASCQ of a fixed (0x70/0x71) or descriptor (0x72/0x73) sense buffer, in words."""
    if len(sense) < 8 or not sense[0]:
        return ""
    if sense[0] & 0x7F in (0x72, 0x73):
        key, asc, ascq = sense[1] & 0x0F, sense[2], sense[3]
    elif len(sense) >= 14:
        key, asc, ascq = sense[2] & 0x0F, sense[12], sense[13]
    else:
        return ""
    return f"sense key {key:#x} ({_SENSE_KEYS.get(key, 'unknown')}), ASC/ASCQ {asc:02X}/{ascq:02X}"


def _sg_start_stop_sync(path: str) -> tuple[bool, str, bool]:
    """Send START STOP UNIT (LoEj=1, Start=1) to one device node. Returns (ok, detail, io_failed).

    io_failed is true when the node could not be opened or the ioctl itself failed (so another node may work),
    false when the drive answered with an error of its own."""
    try:
        try:
            fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        except PermissionError:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        return False, f"cannot open {path}: {exc.strerror or exc}", True
    try:
        cdb = ctypes.create_string_buffer(START_STOP_CLOSE_CDB, len(START_STOP_CLOSE_CDB))
        sense = ctypes.create_string_buffer(32)
        hdr = SgIoHdr()
        hdr.interface_id = ord("S")
        hdr.dxfer_direction = SG_DXFER_NONE
        hdr.cmd_len = len(START_STOP_CLOSE_CDB)
        hdr.mx_sb_len = len(sense)
        hdr.cmdp = ctypes.addressof(cdb)
        hdr.sbp = ctypes.addressof(sense)
        hdr.timeout = SG_TIMEOUT_MS
        try:
            fcntl.ioctl(fd, SG_IO, hdr)
        except OSError as exc:
            return False, f"SG_IO on {path} failed: {exc.strerror or exc}", True
        if hdr.status == 0 and hdr.host_status == 0 and (hdr.driver_status & 0x0F) == 0:
            return True, "", False
        parts = []
        if hdr.status:
            parts.append(f"SCSI status {hdr.status:#04x}")
        if hdr.host_status:
            parts.append(f"host status {hdr.host_status:#x}")
        if hdr.driver_status & 0x0F and not hdr.status:
            parts.append(f"driver status {hdr.driver_status:#x}")
        text = _describe_sense(bytes(sense.raw[: hdr.sb_len_wr]))
        if text:
            parts.append(text)
        return False, ", ".join(parts) or "the drive refused the command", False
    finally:
        os.close(fd)


def _sg_node_for(device: str, sysfs: str = "/sys/block") -> str:
    """The /dev/sgN node of the same drive as the block device (found through sysfs), or "" if there is none."""
    name = os.path.basename(os.path.realpath(device))
    try:
        found = sorted(os.listdir(os.path.join(sysfs, name, "device", "scsi_generic")))
    except OSError:
        return ""
    return f"/dev/{found[0]}" if found else ""


def _sg_close_tray_sync(device: str) -> tuple[bool, str]:
    """Close the tray with SCSI START STOP UNIT (LoEj=1, Start=1) through SG_IO. Needs no sg3-utils. Returns (ok, detail).

    Tries the sr node first (SG_IO works on it). If that node cannot be used, it tries the matching sg node."""
    ok, detail, io_failed = _sg_start_stop_sync(device)
    if ok or not io_failed:
        return ok, detail
    sg = _sg_node_for(device)
    if not sg or sg == device:
        return False, detail
    sg_ok, sg_detail, _ = _sg_start_stop_sync(sg)
    return (True, "") if sg_ok else (False, f"{detail}; {sg_detail}")


TRAY_CLOSE_HELP = (
    "The drive did not close the tray on command (some drives only close by hand). Push the tray in with your finger. "
    "While the tray is open, drive_info shows no disc."
)


def _tray_status_sync(device: str) -> Optional[int]:
    """CDROM_DRIVE_STATUS of the drive (CDS_*), or None when it cannot be read. Only ever called with the drive idle."""
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        return int(fcntl.ioctl(fd, tray_caps.CDROM_DRIVE_STATUS, 0))
    except OSError:
        return None
    finally:
        os.close(fd)


def _value(v: Union[str, Callable[[], Any]]) -> Any:
    return v() if callable(v) else v


class RealBackend:
    """The real drive. `device`, `env` and `cwd` may be callables, read at each call (the server passes lambdas, so a
    changed DISC_DEVICE or CALIB_DIR is seen at once)."""

    name = "real"

    def __init__(
        self,
        device: Union[str, Callable[[], str]],
        env: Optional[Callable[[], dict[str, str]]] = None,
        cwd: Union[None, str, Callable[[], Optional[str]]] = None,
    ) -> None:
        self._device = device
        self._env = env
        self._cwd = cwd

    @property
    def device(self) -> str:
        return str(_value(self._device))

    def present(self) -> bool:
        return Path(self.device).exists()

    def env(self) -> dict[str, str]:
        return self._env() if self._env is not None else os.environ.copy()

    async def probe_raw(self) -> tuple[str, str]:
        """Query disc-probe info + dvd+rw-mediainfo (for BD-R HTL/LTH/spare-area detection)."""
        dev = self.device
        proc = await asyncio.create_subprocess_exec(
            "python3",
            "-m",
            "discprobe",
            "info",
            "--drive",
            dev,
            cwd=_value(self._cwd),
            env=self.env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout, _ = await proc.communicate()
        raw = stdout.decode("utf-8", errors="replace")

        raw_mediainfo = ""
        if shutil.which("dvd+rw-mediainfo"):
            try:
                mi_proc = await asyncio.create_subprocess_exec(
                    "dvd+rw-mediainfo",
                    dev,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                mi_out, _ = await asyncio.wait_for(mi_proc.communicate(), timeout=8.0)
                raw_mediainfo = mi_out.decode("utf-8", errors="replace")
            except Exception:
                raw_mediainfo = ""
        return raw, raw_mediainfo

    def proc_cdrom_info(self) -> str:
        try:
            with open(tray_caps.INFO_FILE, "r", errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    def tray_status(self) -> Optional[int]:
        return _tray_status_sync(self.device)

    async def tray_command(self, action: str) -> dict[str, Any]:
        """Run the tray command. The caller holds DRIVE_LOCK.

        Close tries `eject -t` first. When that fails (or `eject` is missing) it sends SCSI START STOP UNIT through SG_IO.
        If both fail the result says so in plain words. Why `eject -t` answered "No such file or directory" on the Pioneer
        BDR-UD03 (its kernel reports "can close tray") is unknown: the fallback exists to find out. Its error text is kept
        in the result.
        """
        dev = self.device
        cmd = ["eject", dev] if action == "eject" else ["eject", "-t", dev]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
            )
            out, _ = await proc.communicate()
            ok, output = proc.returncode == 0, out.decode("utf-8", errors="replace").strip()
        except FileNotFoundError:
            if action == "eject":
                raise
            ok, output = False, "eject: command not found"
        if ok or action == "eject":
            return {"ok": ok, "output": output}
        sg_ok, sg_detail = await asyncio.to_thread(_sg_close_tray_sync, dev)
        if sg_ok:
            return {"ok": True, "output": (output + "\n" if output else "") + "Tray closed with a SCSI START STOP UNIT command."}
        tried = f"{output}\nSCSI close failed: {sg_detail or 'the drive refused the command'}".strip()
        return {"ok": False, "output": f"{TRAY_CLOSE_HELP}\n\n{tried}"}

    def read_tail(self, timeout: float) -> bytes:
        """Read the end of the disc in a child process that is killed after `timeout` seconds."""
        return read_tail_killable(self.device, timeout=timeout)

    def job_command(self, kind: str, cmd: list[str]) -> list[str]:
        return cmd


_backend: DriveBackend = RealBackend(lambda: os.environ.get("DISC_DEVICE", "/dev/sr0"))


def get_backend() -> DriveBackend:
    return _backend


def set_backend(backend: DriveBackend) -> None:
    global _backend
    _backend = backend


MOCK_ENV = "HOLOBURN_MOCK"


def mock_requested() -> bool:
    return os.environ.get(MOCK_ENV) == "1"


def select_backend(real: DriveBackend, data_dir: Union[str, Path]) -> DriveBackend:
    """The backend the server runs on: the mock drive (state in DATA_DIR/mock) with HOLOBURN_MOCK=1, else `real`."""
    if not mock_requested():
        # TODO(WP5, docs/specs/mock-drive.md section 6): refuse to start when HOLOBURN_MOCK is set to anything but "1"
        # (or "0"/empty), and the other start-up safety rules. Not implemented here on purpose.
        return real
    # TODO(WP5, docs/specs/mock-drive.md section 6): safety checks before the mock may start (data folder marker,
    # no real device passed through, ...). Hook point: they run here, before the MockBackend is built.
    try:
        from mock_drive.backend import MockBackend
    except ImportError:  # pragma: no cover - imported as a package
        from app.mock_drive.backend import MockBackend
    return MockBackend.from_env(data_dir)
