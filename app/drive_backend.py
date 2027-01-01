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
import glob
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Union

import drive_health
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

    def identity(self) -> Any: ...  # changes when the drive is unplugged and back; None while it is gone

    async def probe_raw(self) -> tuple[str, str]: ...  # (disc-probe info text, dvd+rw-mediainfo text)

    def proc_cdrom_info(self) -> str: ...  # text of /proc/sys/dev/cdrom/info, "" when it cannot be read

    def tray_status(self) -> Optional[int]: ...  # CDS_* or None (sync; called through asyncio.to_thread)

    async def tray_command(self, action: str) -> dict[str, Any]: ...  # {"ok", "output"}; raises FileNotFoundError
    # when `eject` is missing for an eject

    def read_tail(self, timeout: float) -> bytes: ...  # the last sectors of the disc, bounded by timeout

    def job_command(self, kind: str, cmd: list[str]) -> list[str]: ...  # the command a job really runs

    def capacity_sectors(self) -> Optional[int]: ...  # readable sectors of the disc (BD-R calibration), None if unknown

    def env(self) -> dict[str, str]: ...  # environment of drive jobs and the probe


MEDIAINFO_TIMEOUT_S = 8.0
_NO_DISC_TEXT = ("finds no disc", "no disc in the drive", "tray is open", "no medium")


def says_no_disc(discprobe_text: str) -> bool:
    """disc-probe found no disc (or an open tray)."""
    low = discprobe_text.lower()
    return any(t in low for t in _NO_DISC_TEXT)


# One small read before disc-probe, with a limit past any spin-up. disc-probe gives each command 3 s and then aborts it,
# which a drive that let its disc spin down can miss (a USB burner hung on such a read on 2026-12-22; whether the abort
# is what hung it is not proven). O_DIRECT: a cached sector would not reach the drive. The disc is only read when the
# drive says one is loaded (4 = CDS_DISC_OK), and O_NONBLOCK keeps the kernel from closing an open tray.
WAKE_TIMEOUT_S = 25.0
_WAKE_CODE = """
import fcntl, mmap, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NONBLOCK | os.O_DIRECT)
if fcntl.ioctl(fd, int(sys.argv[2]), 0) == 4:
    os.preadv(fd, [mmap.mmap(-1, 4096)], 0)
"""


def probe_timed_out(discprobe_text: str) -> bool:
    """disc-probe gave up on a command (it ends normally and says so in its text)."""
    return "timed out after" in discprobe_text or "skipped after info timeout" in discprobe_text


SG_IO = 0x2285  # linux/sg.h
SG_DXFER_NONE = -1
START_STOP_CLOSE_CDB = bytes([0x1B, 0x00, 0x00, 0x00, 0x03, 0x00])  # START STOP UNIT, LoEj=1, Start=1: load the tray
SG_TIMEOUT_MS = 15000


_READ_CAPACITY_RE = re.compile(r"READ CAPACITY:\s*(\d+)\*2048")


def read_capacity_from_drive(device: str, timeout: float = 30.0) -> Optional[int]:
    """The disc's READ CAPACITY in 2048-byte sectors, asked of the drive with dvd+rw-mediainfo; None when it cannot be read."""
    tool = shutil.which("dvd+rw-mediainfo")
    if not tool:
        return None
    try:
        out = subprocess.run([tool, device], capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = _READ_CAPACITY_RE.search(out or "")
    n = int(m.group(1)) if m else 0
    return n if n >= 1 else None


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

    def identity(self) -> Any:
        """The device node and, for a block device, where sysfs puts it (the USB path and SCSI host number change on a
        replug, also inside a container whose /dev node stays)."""
        try:
            st = os.stat(self.device)
        except OSError:
            return None
        where = ""
        if stat.S_ISBLK(st.st_mode) and os.path.isdir("/sys/class/block"):
            link = os.path.join("/sys/class/block", os.path.basename(os.path.realpath(self.device)))
            if not os.path.exists(link):
                return None
            where = os.path.realpath(link)
        return (st.st_ino, st.st_rdev, where)

    def env(self) -> dict[str, str]:
        return self._env() if self._env is not None else os.environ.copy()

    async def _wake(self) -> None:
        """Let a disc that spun down come up to speed. An error is an answer too (a blank or damaged disc); raises
        DriveNotAnswering when nothing comes back in WAKE_TIMEOUT_S."""
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", _WAKE_CODE, self.device, str(tray_caps.CDROM_DRIVE_STATUS),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.wait(), WAKE_TIMEOUT_S)
        except asyncio.CancelledError:
            await drive_health.reap(proc)
            raise
        except asyncio.TimeoutError:
            await drive_health.reap(proc)
            raise drive_health.DriveNotAnswering() from None

    async def probe_raw(self) -> tuple[str, str]:
        """Query disc-probe info + dvd+rw-mediainfo (for BD-R HTL/LTH/spare-area detection)."""
        dev = self.device
        await self._wake()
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
        try:
            stdout, _ = await proc.communicate()
        except asyncio.CancelledError:  # the server's time limit ran out: do not leave it behind
            await drive_health.reap(proc)
            raise
        raw = stdout.decode("utf-8", errors="replace")
        if probe_timed_out(raw):  # a damaged disc, or a drive that is hanging: one patient read tells them apart
            await self._wake()
            return raw, ""

        raw_mediainfo = ""
        # An empty drive or an open tray: disc-probe said all there is to say, so the drive is not asked a second time.
        if shutil.which("dvd+rw-mediainfo") and not says_no_disc(raw):
            mi_proc = None
            try:
                mi_proc = await asyncio.create_subprocess_exec(
                    "dvd+rw-mediainfo",
                    dev,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                mi_out, _ = await asyncio.wait_for(mi_proc.communicate(), timeout=MEDIAINFO_TIMEOUT_S)
                raw_mediainfo = mi_out.decode("utf-8", errors="replace")
            except asyncio.CancelledError:
                if mi_proc is not None:
                    await drive_health.reap(mi_proc)
                raise
            except asyncio.TimeoutError:
                # Slow (it ends when killed) costs only this answer; one that cannot be killed is a hung drive.
                if mi_proc is not None and not await drive_health.reap(mi_proc):
                    raise drive_health.DriveNotAnswering() from None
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
            try:
                out, _ = await proc.communicate()
            except asyncio.CancelledError:
                await drive_health.reap(proc)
                raise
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

    def capacity_sectors(self) -> Optional[int]:
        """Readable 2048-byte sectors on the disc: the drive's READ CAPACITY, else the size of the block device; None when
        neither can be read. The drive comes first: the block device keeps the size of the disc it last saw until the tray
        opens, so right after a burn (the calibration flow keeps the tray closed) it can still give the previous disc's
        size (2026-12-20: a BD-RE read as the earlier 2,295,104-sector DVD, and the BD measurement covered 24-33 mm only)."""
        drive = read_capacity_from_drive(self.device)
        if drive:
            return drive
        try:
            with open(self.device, "rb") as fh:
                size = fh.seek(0, 2)
        except OSError:
            return None
        return size // 2048 if size and size >= 2048 else None

    def job_command(self, kind: str, cmd: list[str]) -> list[str]:
        return cmd


_backend: DriveBackend = RealBackend(lambda: os.environ.get("DISC_DEVICE", "/dev/sr0"))


def get_backend() -> DriveBackend:
    return _backend


def set_backend(backend: DriveBackend) -> None:
    """Install the backend. In mock mode a real backend is never installed: the mock replaces it (or the app exits)."""
    global _backend
    if mock_mode() and getattr(backend, "name", "real") != "mock":
        backend = select_backend(backend)
    _backend = backend


# --- Safety of the mock drive (docs/specs/mock-drive.md section 6) ---------------------------------------------------

MOCK_MARKER = ".holoburn-mock"  # in a mock data folder; a real instance refuses a folder that has it
REAL_DEVICE_GLOBS = ("sr*", "sg*", "cdrom*")  # under /dev
REAL_TOOLS = frozenset("growisofs cdrecord wodim cdrskin cdrdao readcd eject setcd hdparm sdparm udisksctl".split())
CDRECORD_MODES = frozenset("cdrecord cdrskin".split())  # xorriso -as <mode>
REAL_TOOL_PREFIXES = ("dvd+rw-", "sg_", "mkudffs")  # dvd+rw-format, dvd+rw-mediainfo, sg_raw, sg_inq, ...
XORRISO_DRIVE_ARGS = ("-dev", "-outdev", "-indev")  # xorriso touches a drive with these; so does `-as cdrecord`
_DEVICE_GLOBS_IN_ARGS = ("/dev/sr", "/dev/sg", "/dev/cdrom", "/dev/scd", "/dev/dvd")


def mock_mode() -> bool:
    """True when HOLOBURN_MOCK=1. Unset or empty is the real app; any other value is refused (check_mock_env)."""
    return os.environ.get("HOLOBURN_MOCK", "") == "1"


def check_mock_env(env: Optional[dict[str, str]] = None) -> bool:
    """Is the mock switched on? Exits when HOLOBURN_MOCK has any value but 1 (nobody may think the mock is on when it is not)."""
    value = (env if env is not None else os.environ).get("HOLOBURN_MOCK", "")
    if value == "":
        return False
    if value != "1":
        raise SystemExit(f"HOLOBURN_MOCK={value!r} is not valid. Set HOLOBURN_MOCK=1 to use the mock drive, or unset it.")
    return True


def real_devices(dev_dir: str = "/dev", disc_device: Optional[str] = None) -> list[str]:
    """Drive device nodes that exist: /dev/sr*, /dev/sg*, /dev/cdrom* and the DISC_DEVICE path."""
    found = []
    for pattern in REAL_DEVICE_GLOBS:
        found += glob.glob(os.path.join(dev_dir, pattern))
    dev = disc_device if disc_device is not None else os.environ.get("DISC_DEVICE", "")
    if dev and os.path.exists(dev) and dev not in found:
        found.append(dev)
    return sorted(found)


# The empty folders the Dockerfile makes in /data, which a new named volume starts with.
IMAGE_DIRS = frozenset({
    "calibration", "uploads", "outputs", "Documents", "Documents/HoloStudio3D", "Documents/HoloStudio3D/Presets",
    ".local", ".local/share", ".local/share/DiscImageStudio",
})


def data_entries(data: Path) -> list[str]:
    """Names in the data folder that may be real data: everything but mock/ and the image's own folders while they
    hold nothing else."""
    if not data.exists():
        return []

    def from_image(p: Path) -> bool:
        return not p.is_symlink() and p.is_dir() and p.relative_to(data).as_posix() in IMAGE_DIRS

    return sorted(
        p.name for p in data.iterdir()
        if p.name != "mock" and not (from_image(p) and all(from_image(c) for c in p.rglob("*")))
    )


def startup_checks(
    data_dir: Union[str, Path],
    env: Optional[dict[str, str]] = None,
    dev_dir: str = "/dev",
) -> bool:
    """Run the start-up safety checks. Returns True in mock mode. Exits (SystemExit with a clear message) when unsafe.

    Mock mode: no drive device may exist in the container, and the data folder must be empty (apart from mock/), or carry
    MOCK_MARKER (an empty folder gets it). Real mode: the data folder must not carry the marker. There is no override.
    """
    env = env if env is not None else dict(os.environ)
    mock = check_mock_env(env)
    data = Path(data_dir)
    marker = data / MOCK_MARKER
    if not mock:
        if marker.exists():
            raise SystemExit(
                f"{data} is a HoloBurn MOCK data folder (it has {MOCK_MARKER}) but HOLOBURN_MOCK=1 is not set. "
                "Use a different data folder for the real app, or set HOLOBURN_MOCK=1."
            )
        return False
    devices = real_devices(dev_dir, env.get("DISC_DEVICE", ""))
    if devices:
        raise SystemExit(
            "HOLOBURN_MOCK=1 but a disc drive is mapped into this container "
            f"({', '.join(devices)}). Remove the device or unset HOLOBURN_MOCK."
        )
    if not marker.exists():
        # The marker lets a seed wipe the folder, so it only goes into one that holds nothing (but the mock's own state).
        found = data_entries(data)
        if found:
            raise SystemExit(
                f"HOLOBURN_MOCK=1 but {data} is not empty ({', '.join(found[:5])}{', ...' if len(found) > 5 else ''}) and has no "
                f"{MOCK_MARKER} marker: it may be real data. Use an empty folder for the mock."
            )
        data.mkdir(parents=True, exist_ok=True)
        marker.write_text("HoloBurn mock data folder. A real (non-mock) instance refuses to open it.\n", encoding="utf-8")
    return True


def select_backend(real: DriveBackend, data_dir: Union[str, Path, None] = None) -> DriveBackend:
    """The backend for this process: `real`, or the mock drive (state in data_dir/mock) when HOLOBURN_MOCK=1.

    Any other HOLOBURN_MOCK value than empty/1 exits (check_mock_env). The mock is imported lazily.
    """
    if not check_mock_env():
        return real
    if data_dir is None:
        data_dir = os.environ.get("HOLOBURN_DATA_DIR", "/data")
    try:
        from mock_drive.backend import MockBackend
    except ImportError:
        try:
            from app.mock_drive.backend import MockBackend
        except ImportError:
            raise SystemExit("HOLOBURN_MOCK=1 but the mock drive (app/mock_drive) is not installed in this build.") from None
    return MockBackend.from_env(data_dir)


def _argv0(argv: list[str]) -> str:
    return os.path.basename(argv[0]) if argv else ""


def is_wrapped(argv: list[str]) -> bool:
    """Did a mock backend's job_command() build this command (python -m mock_drive.<tool> ...)?"""
    return (
        len(argv) >= 3
        and _argv0(argv).startswith("python")
        and argv[1] == "-m"
        and argv[2].split(".")[0] == "mock_drive"
    )


def real_tool_reason(argv: list[str]) -> str:
    """Why this command line would touch a real drive (the tool name), or "" when it is harmless."""
    name = _argv0(argv)
    if name in REAL_TOOLS or name.startswith(REAL_TOOL_PREFIXES):
        return name
    if name == "xorriso":
        as_drive = any(a == "-as" and b in CDRECORD_MODES for a, b in zip(argv[1:], argv[2:]))
        if as_drive or any(a in XORRISO_DRIVE_ARGS or a.startswith("dev=") for a in argv[1:]):
            return "xorriso"
    discprobe = name == "discprobe" or (name.startswith("python") and "-m" in argv[1:3] and "discprobe" in argv[1:4])
    if discprobe and any(a == "--drive" or a.startswith("--drive=") for a in argv):
        return "discprobe --drive"
    for arg in argv[1:]:
        if arg.startswith(_DEVICE_GLOBS_IN_ARGS) or ("=" in arg and arg.split("=", 1)[1].startswith(_DEVICE_GLOBS_IN_ARGS)):
            return f"{name} on {arg}"
    return ""


def guarded_job_command(backend: DriveBackend, kind: str, cmd: list[str]) -> list[str]:
    """backend.job_command(), and in mock mode a refusal (RuntimeError) of any command that would touch a real drive."""
    argv = backend.job_command(kind, cmd)
    if mock_mode() or getattr(backend, "name", "real") == "mock":
        reason = "" if is_wrapped(argv) else real_tool_reason(argv)
        if reason:
            raise RuntimeError(f"[mock] refused: real burn tool ({reason})")
    return argv


# Refuse to start unsafely, before anything else uses the data folder or the drive (no override flag).
startup_checks(os.environ.get("HOLOBURN_DATA_DIR", "/data"))
