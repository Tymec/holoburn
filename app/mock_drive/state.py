"""MockState: the mock drive, its discs, the armed faults and the event log (docs/specs/mock-drive.md, section 3.1).

Every change goes through `MockState.edit()`, a read-modify-write under one lock:
- a threading.RLock, so the server's threads (asyncio.to_thread calls) and its event loop see whole changes;
- with a `path`, also fcntl.flock on `<dir>/state.lock`, and the JSON is re-read inside the lock and written back
  atomically, so the fake burner / disc-probe child processes of WP3 can change the same state.
Never `await` inside edit(): the lock is a thread lock, held only for the few lines that change the data.
"""

import copy
import fcntl
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, Union

from . import profiles

VERSION = 1
EVENTS_MAX = 200
SPEED_MIN, SPEED_MAX, SPEED_DEFAULT = 1, 200, 20

# The faults of section 3.5. The ones the backend applies (probe, tray, read_tail, connect) are used in backend.py;
# the burner / disc-probe ones are stored here and read by the WP3 child processes.
FAULTS = (
    "no_media", "media_not_recognized", "usb_disconnect", "slow_burn", "stall", "buffer_underrun", "verify_fail",
    "tray_close", "eject_fail", "tray_status_none", "probe_hang", "read_tail_timeout", "geo_medium_error",
    "disk_full", "busy_drive", "drive_hang",
)


def clamp_speed(value: Any) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return SPEED_DEFAULT
    return max(SPEED_MIN, min(SPEED_MAX, v))


def new_disc(type_id: str, **overrides: Any) -> dict[str, Any]:
    """A disc instance: the type id, its default state and MID, and any override (a scenario may set any field)."""
    t = profiles.disc_type(type_id)
    disc = {
        "type": type_id,
        "mid": t.get("mid"),
        "state": t.get("state", "blank"),
        "label": t.get("label", type_id),
        "written_sectors": 0 if t.get("state", "blank") == "blank" else t.get("sectors", 0),
        "tail": None,  # base64 of the last READ_SECTORS sectors a (fake) burn wrote; None: derived from the type
        "unreadable": bool(t.get("unreadable", False)),
    }
    disc.update(overrides)
    return disc


def default_state(speed: Optional[int] = None) -> dict[str, Any]:
    """The acceptance state of WP2: the owner's UD03, tray closed, a blank Verbatim AZO DVD-R in it."""
    if speed is None:
        speed = clamp_speed(os.environ.get("HOLOBURN_MOCK_SPEED", SPEED_DEFAULT))
    return {
        "version": VERSION,
        "speed": clamp_speed(speed),
        "drive": {"profile": profiles.DEFAULT_PROFILE, "connected": True, "tray": "closed", "slot": "disc-1",
                  "closed_at": 0.0, "busy_until": 0.0},
        "discs": {"disc-1": new_disc("dvd-r", label="Verbatim AZO #1")},
        "faults": {},
        "events": [],
    }


def disc_view(data: dict[str, Any], disc_key: Optional[str]) -> Optional[dict[str, Any]]:
    """The disc's type fields with the instance's fields on top, or None."""
    if not disc_key:
        return None
    disc = data["discs"].get(disc_key)
    if disc is None:
        return None
    return {**profiles.disc_type(disc["type"]), **disc, "key": disc_key}


def drive_profiles(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The built-in drive profiles and the ones the loaded scenario brought (kept in the state: child processes read them too)."""
    return {**profiles.PROFILES, **(data.get("profiles") or {})}


def drive_profile(data: dict[str, Any]) -> dict[str, Any]:
    pid = data["drive"]["profile"]
    custom = (data.get("profiles") or {}).get(pid)
    return {"id": pid, **(custom if custom is not None else profiles.profile(pid))}


def log_event(data: dict[str, Any], source: str, text: str) -> None:
    data["events"].append({"t": round(time.time(), 3), "source": source, "text": text})
    del data["events"][:-EVENTS_MAX]


def arm_fault(data: dict[str, Any], name: str, args: Optional[dict[str, Any]] = None, once: bool = True,
              source: str = "api") -> None:
    if name not in FAULTS:
        raise KeyError(f"Unknown mock fault {name!r}. Known: {', '.join(FAULTS)}")
    data["faults"][name] = {"args": dict(args or {}), "once": bool(once)}
    log_event(data, source, f"fault armed: {name} {args or {}}{' (once)' if once else ''}")


def clear_fault(data: dict[str, Any], name: str, source: str = "api") -> None:
    if data["faults"].pop(name, None) is not None:
        log_event(data, source, f"fault cleared: {name}")


def take_fault(data: dict[str, Any], name: str, source: str = "backend") -> Optional[dict[str, Any]]:
    """The args of an armed fault (an empty dict counts), or None. A once-fault is used up here."""
    f = data["faults"].get(name)
    if f is None:
        return None
    if f.get("once", True):
        del data["faults"][name]
    log_event(data, source, f"fault fired: {name} {f.get('args') or {}}")
    return dict(f.get("args") or {})


class MockState:
    """The mock drive state, in memory (path None: tests, one process) or in a JSON file shared with child processes."""

    def __init__(self, path: Union[None, str, Path] = None, initial: Optional[dict[str, Any]] = None) -> None:
        self.path = Path(path) if path is not None else None
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(initial) if initial is not None else default_state()
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._file_lock():
                if not self.path.exists() or initial is not None:
                    self._write(self._data)

    @property
    def lock_path(self) -> Optional[Path]:
        return self.path.with_name("state.lock") if self.path is not None else None

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        assert self.lock_path is not None
        with open(self.lock_path, "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _read(self) -> dict[str, Any]:
        assert self.path is not None
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = default_state()
        if not isinstance(data, dict) or data.get("version") != VERSION:
            data = default_state()
        return data

    def _write(self, data: dict[str, Any]) -> None:
        assert self.path is not None
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        os.replace(tmp, self.path)

    @contextmanager
    def edit(self) -> Iterator[dict[str, Any]]:
        """Read-modify-write under the lock. The changes are kept when the block ends without an exception."""
        with self._lock:
            if self.path is None:
                work = copy.deepcopy(self._data)
                yield work
                self._data = work
                return
            with self._file_lock():
                work = self._read()
                yield work
                self._write(work)
                self._data = work

    def snapshot(self) -> dict[str, Any]:
        """A copy of the whole state (fresh from the file when there is one)."""
        with self._lock:
            if self.path is None:
                return copy.deepcopy(self._data)
            with self._file_lock():
                return self._read()

    def reset(self, data: Optional[dict[str, Any]] = None) -> None:
        with self.edit() as d:
            d.clear()
            d.update(copy.deepcopy(data) if data is not None else default_state())

    def speed(self) -> int:
        return clamp_speed(self.snapshot().get("speed"))

    def scaled(self, base_s: float) -> float:
        """A mock delay: base seconds / the speed multiplier."""
        return max(0.0, float(base_s)) / self.speed()
