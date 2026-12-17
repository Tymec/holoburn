"""Tray capabilities and the drive-setup record: what the kernel says the drive can do, what was tested here, the
owner's override, and what the setup (docs/specs/mock-drive.md, section 8) learned: capabilities, write speeds,
test-burn records, done or skipped.

Pure helpers (no drive access): the kernel info file parser, the probe-text parser and the small per-drive JSON store.
The tray commands, the CDROM_DRIVE_STATUS ioctl and the setup endpoints live in server.py. Nothing here moves the
tray or burns.
"""

from __future__ import annotations

import json
import os
import re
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
            "close_unsupported_manual": bool(raw.get("close_unsupported_manual")),
            "drive_setup": _setup(raw.get("drive_setup"))}


# ---------------------------------------------------------------- the drive-setup record

# Media families, as the mock profiles and the wizard name them. dvd = DVD-R/-RW/+R/+RW, dvd-dl = either dual layer.
FAMILIES = ("cd", "dvd", "dvd-dl", "dvd-ram", "bd")
FAMILY_NAMES = {"cd": "CD", "dvd": "DVD", "dvd-dl": "DVD DL", "dvd-ram": "DVD-RAM", "bd": "BD-R"}
LEVELS = ("writes", "reads", "no", "unknown")  # "no": the kernel says the drive cannot write it (reading unknown)
_LEVEL_RANK = {"unknown": 0, "no": 1, "reads": 2, "writes": 3}
ONE_X_KBS = {"cd": 176, "dvd": 1385, "dvd-dl": 1385, "dvd-ram": 1385, "bd": 4495}
TEST_BURNS_MAX = 20  # records kept
TEST_BURN_LOG_LINES = 20  # log lines kept per record
LOG_LINE_MAX = 300
IDENTITY_MAX = 200


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _setup(raw: Any) -> dict[str, Any]:
    """The normalised drive-setup record. Anything missing (an old file has none of it) gets its empty value."""
    raw = raw if isinstance(raw, dict) else {}
    caps: dict[str, dict[str, Any]] = {}
    for fam, c in (raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}).items():
        if fam in FAMILIES and isinstance(c, dict) and c.get("level") in LEVELS:
            caps[fam] = {"level": c["level"], "source": "probe" if c.get("source") == "probe" else "kernel"}
    speeds: dict[str, list[int]] = {}
    for fam, v in (raw.get("speeds") if isinstance(raw.get("speeds"), dict) else {}).items():
        if fam in FAMILIES and isinstance(v, list):
            xs = sorted({int(x) for x in v if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 < x <= 1000})
            if xs:
                speeds[fam] = xs
    burns: list[dict[str, Any]] = []
    for b in (raw.get("test_burns") if isinstance(raw.get("test_burns"), list) else []):
        if isinstance(b, dict) and b.get("result") in ("ok", "failed"):
            burns.append({
                "ts": _num(b.get("ts")),
                "media": str(b.get("media") or "")[:60],
                "speed": int(b["speed"]) if isinstance(b.get("speed"), (int, float)) and not isinstance(b.get("speed"), bool) else None,
                "result": b["result"],
                "log": [str(x)[:LOG_LINE_MAX] for x in (b.get("log") if isinstance(b.get("log"), list) else [])][-TEST_BURN_LOG_LINES:],
            })
    return {
        "identity": str(raw.get("identity") or "")[:IDENTITY_MAX],
        "capabilities": caps,
        "speeds": speeds,
        "test_burns": burns[-TEST_BURNS_MAX:],
        "scanned_at": _num(raw.get("scanned_at")),
        "done_at": _num(raw.get("done_at")),
        "skipped_at": _num(raw.get("skipped_at")),
    }


def family_of_profile(name: str) -> Optional[str]:
    """The media family of an MMC profile name ("DVD-R Sequential", "DVD+R DL", "BD-R SRM", "CD-R", "DVD-RAM")."""
    n = (name or "").upper()
    if n.startswith("CD"):
        return "cd"
    if n.startswith("DVD-RAM"):
        return "dvd-ram"
    if n.startswith("DVD"):
        return "dvd-dl" if re.search(r"\bDL\b|DUAL", n) else "dvd"
    if n.startswith("BD"):
        return "bd"
    return None


def parse_probe(text: str) -> dict[str, Any]:
    """What a disc-probe info text tells about the drive: {"identity": "VENDOR PRODUCT rev X" or "", "family": the
    media family of the disc in it or None, "speeds": the write speeds in x (empty when the drive lists none for it)}.
    Text from dvd+rw-mediainfo after the disc-probe part is ignored: only disc-probe's own lines count."""
    identity, family, kbps = "", None, []
    for line in text.splitlines():
        if line.startswith("Drive:"):
            identity = line.split(":", 1)[1].strip()
        elif line.startswith("Current profile:"):
            family = family_of_profile(line.split(":", 1)[1].strip())
        elif "Write speed descriptor:" in line:
            m = re.search(r"write\s+(\d+)\s+kB/s", line)
            if m:
                kbps.append(int(m.group(1)))
    xs: list[int] = []
    if family:
        one_x = ONE_X_KBS[family]
        xs = sorted({max(1, round(k / one_x)) for k in kbps})
    return {"identity": identity[:IDENTITY_MAX], "family": family, "speeds": xs}


def kernel_capabilities(info_text: str, device: str = "") -> dict[str, str]:
    """What the kernel's drive-info file says about the media families: {family: "writes" | "reads" | "no"}. Only the
    rows it has: BD and DVD DL are not in that file, so they are left out (a probe with such a disc tells)."""
    rows: dict[str, list[str]] = {}
    for line in info_text.splitlines():
        if ":" in line:
            name, _, rest = line.partition(":")
            rows[name.strip().lower()] = rest.split()
    col = 0
    names = rows.get("drive name")
    if names:
        base = os.path.basename(device)
        if base in names:
            col = names.index(base)
        elif len(names) > 1:
            return {}

    def flag(label: str) -> Optional[bool]:
        vals = rows.get(label) or []
        v = vals[col] if col < len(vals) else ""
        return True if v == "1" else False if v == "0" else None

    out: dict[str, str] = {}
    cd_w = flag("can write cd-r")
    if cd_w is not None:
        out["cd"] = "writes" if cd_w else "no"
    dvd_w, dvd_r = flag("can write dvd-r"), flag("can read dvd")
    if dvd_w is not None:
        out["dvd"] = "writes" if dvd_w else "reads" if dvd_r else "no"
    ram_w = flag("can write dvd-ram")
    if ram_w is not None:
        out["dvd-ram"] = "writes" if ram_w else "no"
    return out


def _better(old: Optional[dict[str, Any]], level: str, source: str) -> dict[str, Any]:
    """Keep the stronger of an old and a new finding. A probe finding replaces a kernel one of the same strength."""
    if old is None or _LEVEL_RANK[level] > _LEVEL_RANK[old["level"]] or (
            _LEVEL_RANK[level] == _LEVEL_RANK[old["level"]] and source == "probe"):
        return {"level": level, "source": source}
    return old


def media_summary(setup: dict[str, Any]) -> str:
    """"writes DVD and BD-R" style text of what the drive is known to write ("" when nothing is known)."""
    names = [FAMILY_NAMES[f] for f in FAMILIES if setup["capabilities"].get(f, {}).get("level") == "writes"]
    if not names:
        return ""
    return "writes " + (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0])


def speed_range(setup: dict[str, Any]) -> str:
    """"2-8x" (the lowest and highest write speed over all media) or ""."""
    xs = [x for v in setup["speeds"].values() for x in v]
    if not xs:
        return ""
    lo, hi = min(xs), max(xs)
    return f"{lo}x" if lo == hi else f"{lo}-{hi}x"


def setup_state(drive: dict[str, Any], present: bool = True) -> str:
    """no_drive | complete | skipped | in_progress | needs_setup. The Spindle Calibration Wizard shows "Set up your drive
    first" for needs_setup and in_progress; complete and skipped let it run."""
    s = drive["drive_setup"]
    if not present:
        return "no_drive"
    if s["done_at"] is not None:
        return "complete"
    if s["skipped_at"] is not None:
        return "skipped"
    started = drive_test_done(drive) or s["scanned_at"] is not None or s["test_burns"]
    return "in_progress" if started else "needs_setup"


def setup_missing(drive: dict[str, Any]) -> list[str]:
    """What must be done before "complete": the tray test (eject works, close tested or marked) and one scan."""
    out = []
    if not drive_test_done(drive):
        out.append("tray")
    if drive["drive_setup"]["scanned_at"] is None:
        out.append("scan")
    return out


def setup_steps(drive: dict[str, Any]) -> dict[str, str]:
    """The six steps of the wizard: done | todo (test_burn: done | optional). Find the drive, tray, capabilities,
    speeds, test burn; the sixth is the "done" step, which is the state itself."""
    s = drive["drive_setup"]
    last = s["test_burns"][-1] if s["test_burns"] else None
    return {
        "find": "done" if s["identity"] else "todo",
        "tray": "done" if drive_test_done(drive) else "todo",
        "capabilities": "done" if s["scanned_at"] is not None else "todo",
        "speeds": "done" if s["speeds"] else "todo",
        "test_burn": "done" if last and last["result"] == "ok" else "optional",
    }


def setup_summary(drive: dict[str, Any]) -> str:
    """One line for the card, "Drive set up: eject works, close by hand, writes DVD and BD-R, 2-8x, test burn OK".
    Empty until the setup is complete or skipped."""
    s = drive["drive_setup"]
    if s["done_at"] is None:
        return "Drive setup skipped." if s["skipped_at"] is not None else ""
    parts = ["eject works" if drive["eject"]["state"] == "works" else "eject failed"]
    if drive["close_unsupported_manual"]:
        parts.append("close by hand")
    else:
        parts.append({"works": "close works", "failed": "close by hand"}.get(drive["close"]["state"], "close not tested"))
    for extra in (media_summary(s), speed_range(s)):
        if extra:
            parts.append(extra)
    last = s["test_burns"][-1] if s["test_burns"] else None
    if last:
        parts.append("test burn OK" if last["result"] == "ok" else "test burn failed")
    return "Drive set up: " + ", ".join(parts) + "."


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

    # ------------------------------------------------------------ drive setup (docs/specs/mock-drive.md, section 8)

    def _edit_setup(self, key: str, fn: Any) -> dict[str, Any]:
        data = self._load()
        d = _drive(data["drives"].get(key))
        fn(d["drive_setup"])
        data["drives"][key] = d
        self._save(data)
        return d

    def record_scan(self, key: str, identity: str, kernel: dict[str, str], family: Optional[str] = None,
                    probe_writes: bool = False, speeds: Optional[list[int]] = None) -> dict[str, Any]:
        """Remember what a read-only scan of the drive found. `kernel` is kernel_capabilities(); `family` is the family
        of the disc in the drive (None without one) and probe_writes says the drive listed write speeds for it.
        Findings only grow: a later scan with another disc or none never makes a known "writes" weaker, so scanning
        twice with the same drive and disc leaves the same record (apart from scanned_at)."""
        def apply(s: dict[str, Any]) -> None:
            s["identity"] = identity[:IDENTITY_MAX] or s["identity"]
            for fam, level in kernel.items():
                if level in LEVELS:
                    s["capabilities"][fam] = _better(s["capabilities"].get(fam), level, "kernel")
            if family in FAMILIES:
                s["capabilities"][family] = _better(s["capabilities"].get(family), "writes" if probe_writes else "reads", "probe")
                if probe_writes and speeds:
                    s["speeds"][family] = sorted({int(x) for x in speeds if x > 0})
            s["scanned_at"] = time.time()
        return self._edit_setup(key, apply)

    def record_test_burn(self, key: str, media: str, speed: Optional[int], result: str, log: Optional[list[str]] = None,
                         ts: Optional[float] = None) -> dict[str, Any]:
        """Store one laser-off test burn: time, media type, speed, result ("ok" or "failed") and the last 20 log lines.
        Store only: it is never a batch entry, a disc ID or an in_drive change. The last 20 records are kept."""
        if result not in ("ok", "failed"):
            raise ValueError("bad test burn result")

        def apply(s: dict[str, Any]) -> None:
            s["test_burns"].append({"ts": time.time() if ts is None else float(ts), "media": media, "speed": speed,
                                    "result": result, "log": list(log or [])})
            s["test_burns"][:] = _setup({"test_burns": s["test_burns"]})["test_burns"]
        return self._edit_setup(key, apply)

    def mark_setup(self, key: str, action: str) -> dict[str, Any]:
        """complete | skip | reset. Doing the same again changes nothing (the first time stays); a skip does not undo a
        complete; reset clears both marks and keeps everything learned."""
        if action not in ("complete", "skip", "reset"):
            raise ValueError("bad setup action")

        def apply(s: dict[str, Any]) -> None:
            if action == "reset":
                s["done_at"] = s["skipped_at"] = None
            elif action == "complete":
                s["done_at"] = s["done_at"] or time.time()
                s["skipped_at"] = None
            elif s["done_at"] is None:
                s["skipped_at"] = s["skipped_at"] or time.time()
        return self._edit_setup(key, apply)
