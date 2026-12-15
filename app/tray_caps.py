"""Tray capabilities: what the kernel says the drive can do, what was tested here, and the owner's override.

Pure helpers (no drive access): the kernel info file parser and the small per-drive JSON store. The tray
commands and the CDROM_DRIVE_STATUS ioctl live in server.py.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

INFO_FILE = "/proc/sys/dev/cdrom/info"  # tests point this at a fake file

CDROM_DRIVE_STATUS = 0x5326  # linux/cdrom.h
CDS_NO_DISC = 1
CDS_TRAY_OPEN = 2
CDS_DRIVE_NOT_READY = 3
CDS_DISC_OK = 4

MANUAL_CLOSE_MESSAGE = "This drive is marked as unable to close its tray. Push the tray in by hand."
ERROR_MAX = 800

_REPORT_ROWS = {"eject": "can open tray", "close": "can close tray", "lock": "can lock tray"}


def parse_info(text: str, device: str = "") -> dict[str, str]:
    """What the kernel reports for one drive: {"eject", "close", "lock"} each "yes", "no" or "unknown".

    The file has one column per drive ("drive name:\\tsr0\\tsr1"). The column of `device` is used; with no
    "drive name" row the first column is."""
    rows: dict[str, list[str]] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, _, rest = line.partition(":")
        rows[name.strip().lower()] = rest.split()
    col = 0
    names = rows.get("drive name")
    if names:
        base = os.path.basename(device)
        if base in names:
            col = names.index(base)
        elif len(names) > 1:
            return {k: "unknown" for k in _REPORT_ROWS}
    out: dict[str, str] = {}
    for key, label in _REPORT_ROWS.items():
        vals = rows.get(label) or []
        v = vals[col] if col < len(vals) else ""
        out[key] = "yes" if v == "1" else "no" if v == "0" else "unknown"
    return out


def read_reported(device: str, path: Optional[str] = None) -> dict[str, str]:
    """parse_info of the kernel file; a missing or unreadable file gives "unknown" for everything."""
    try:
        return parse_info(Path(path or INFO_FILE).read_text(errors="replace"), device)
    except OSError:
        return {k: "unknown" for k in _REPORT_ROWS}


def _entry(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    state = raw.get("state")
    return {
        "state": state if state in ("works", "failed") else "untested",
        "error": str(raw.get("error") or "")[:ERROR_MAX],
        "ts": raw.get("ts") if isinstance(raw.get("ts"), (int, float)) else None,
    }


def _drive(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {"eject": _entry(raw.get("eject")), "close": _entry(raw.get("close")),
            "close_unsupported_manual": bool(raw.get("close_unsupported_manual"))}


def close_verified(drive: dict[str, Any]) -> bool:
    """Close was tested here and works (the tray was seen to shut), and the owner has not marked it unable.

    A kernel "Can close tray: 1" is not enough."""
    return drive["close"]["state"] == "works" and not drive["close_unsupported_manual"]


def drive_test_done(drive: dict[str, Any]) -> bool:
    """The one-time drive test is finished: eject works, and close was tested (works or failed) or marked unable."""
    close_known = drive["close"]["state"] in ("works", "failed") or drive["close_unsupported_manual"]
    return drive["eject"]["state"] == "works" and close_known


class TrayCapsStore:
    """tray_caps.json: {"drives": {<drive model or device path>: {...}}, "models": {<device path>: <drive model>}}.

    Written whole through a temporary file and renamed, so a crash never leaves half a file. Every call reads the
    file again: the file is tiny and a few calls happen per tray command."""

    def __init__(self, path: Path | str):
        self.path = Path(path)

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data["drives"] = data["drives"] if isinstance(data.get("drives"), dict) else {}
        data["models"] = data["models"] if isinstance(data.get("models"), dict) else {}
        return data

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, self.path)

    def key_for(self, device: str) -> str:
        """The drive model last seen on this device (drive_info learns it), else the device path."""
        return str(self._load()["models"].get(device) or device)

    def remember_model(self, device: str, model: Optional[str]) -> None:
        """Learn the drive model of `device`. Results stored under the device path move to the model."""
        model = (model or "").strip()
        if not model or model == "Optical Drive":  # the probe's stand-in when it found no name
            return
        data = self._load()
        if data["models"].get(device) == model:
            return
        data["models"][device] = model
        if device in data["drives"] and model not in data["drives"]:
            data["drives"][model] = data["drives"].pop(device)
        self._save(data)

    def get(self, key: str) -> dict[str, Any]:
        return _drive(self._load()["drives"].get(key))

    def record(self, key: str, action: str, state: str, error: str = "") -> None:
        """Remember how an eject or close went. Never touches the manual override."""
        if action not in ("eject", "close") or state not in ("works", "failed"):
            raise ValueError("bad tray result")
        data = self._load()
        d = _drive(data["drives"].get(key))
        d[action] = {"state": state, "error": "" if state == "works" else error[:ERROR_MAX], "ts": time.time()}
        data["drives"][key] = d
        self._save(data)

    def set_manual(self, key: str, value: bool) -> None:
        data = self._load()
        d = _drive(data["drives"].get(key))
        d["close_unsupported_manual"] = bool(value)
        data["drives"][key] = d
        self._save(data)
