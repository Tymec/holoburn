"""The mock drive's control actions (docs/specs/mock-drive.md, section 3.6) as plain functions on a state dict.

Each takes the dict that `MockState.edit()` yields, changes it and logs an event. They raise ControlError (with the
HTTP status the API answers) for a request that makes no sense, so a tester gets a clear sentence. The API, the
scenario loader and the scenario `script` timers all use these, so a timed action is exactly a button click.
"""

import time
from typing import Any, Optional

from . import profiles
from .state import FAULTS, arm_fault, clamp_speed, clear_fault, drive_profile, drive_profiles, log_event, new_disc

DISC_STATES = ("blank", "appendable", "finalized", "partial", "damaged")


class ControlError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _as_dict(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ControlError(f"{what} must be a JSON object")
    return value


def set_drive(d: dict[str, Any], args: dict[str, Any], source: str = "api") -> None:
    args = _as_dict(args, "drive")
    if "profile" not in args and "connected" not in args:
        raise ControlError('Say {"profile": ...} and/or {"connected": true|false}')
    if "profile" in args:
        pid = args["profile"]
        known = drive_profiles(d)
        if pid not in known:
            raise ControlError(f"Unknown drive profile {pid!r}. Known: {', '.join(known)}")
        d["drive"]["profile"] = pid
        log_event(d, source, f"drive profile: {pid}")
    if "connected" in args:
        was = bool(d["drive"].get("connected", True))
        d["drive"]["connected"] = bool(args["connected"])
        if d["drive"]["connected"] and not was:  # a replug: a new device node, and a drive that answers again
            d["drive"]["plugs"] = int(d["drive"].get("plugs", 0)) + 1
            d["faults"].pop("drive_hang", None)
        log_event(d, source, "drive " + ("reconnected" if d["drive"]["connected"] else "unplugged"))


def tray(d: dict[str, Any], args: dict[str, Any], source: str = "api") -> None:
    """The tray moved by hand: it always works, on every profile (the faults belong to the drive's own commands)."""
    action = _as_dict(args, "tray").get("action")
    drv = d["drive"]
    if action == "open":
        drv["tray"] = "open"
        if drive_profile(d).get("close") == "slot":
            drv["slot"] = None  # a slot loader spits the disc out
        log_event(d, source, "tray opened by hand")
    elif action in ("close", "push_in"):
        if drv["tray"] != "closed":
            drv["closed_at"] = time.time()
        drv["tray"] = "closed"
        log_event(d, source, "tray pushed in by hand")
    else:
        raise ControlError('action must be "open", "close" or "push_in"')


def _new_key(d: dict[str, Any]) -> str:
    n = len(d["discs"]) + 1
    while f"disc-{n}" in d["discs"]:
        n += 1
    return f"disc-{n}"


def disc(d: dict[str, Any], args: dict[str, Any], source: str = "api") -> Optional[str]:
    """One of: {"insert": {"type", ...overrides, "id"?, "desk"?}}, {"insert_id"}, {"remove": true}, {"discard": id},
    {"flip_state": state, "id"?}. Returns the key of the disc it created or moved, if any."""
    args = _as_dict(args, "disc")
    drv = d["drive"]
    if "insert" in args:
        spec = dict(_as_dict(args["insert"], "insert"))
        type_id = spec.pop("type", None)
        if type_id not in profiles.DISC_TYPES:
            raise ControlError(f"Unknown disc type {type_id!r}. Known: {', '.join(profiles.DISC_TYPES)}")
        key = str(spec.pop("id", "") or _new_key(d))
        to_desk = bool(spec.pop("desk", False))
        if key in d["discs"]:
            raise ControlError(f"There is already a disc with id {key!r}", 409)
        if not to_desk:
            _check_tray_free(d)
        d["discs"][key] = new_disc(type_id, **spec)
        if to_desk:
            log_event(d, source, f"disc {key} ({type_id}) put on the desk")
        else:
            drv["slot"] = key
            log_event(d, source, f"disc {key} ({type_id}) put in the tray")
        return key
    if "insert_id" in args:
        key = args["insert_id"]
        if key not in d["discs"]:
            raise ControlError(f"No disc {key!r} on the desk", 404)
        _check_tray_free(d)
        drv["slot"] = key
        log_event(d, source, f"disc {key} put in the tray")
        return key
    if args.get("remove"):
        if drv["tray"] != "open":
            raise ControlError("Open the tray first: a disc only comes out of an open tray", 409)
        if drv.get("slot") is None:
            raise ControlError("There is no disc in the tray", 409)
        log_event(d, source, f"disc {drv['slot']} taken out of the tray (back on the desk)")
        drv["slot"] = None
        return None
    if "discard" in args:
        key = args["discard"]
        if key not in d["discs"]:
            raise ControlError(f"No disc {key!r}", 404)
        if drv.get("slot") == key:
            raise ControlError("That disc is in the tray: take it out first", 409)
        del d["discs"][key]
        log_event(d, source, f"disc {key} thrown away")
        return None
    if "flip_state" in args:
        state = args["flip_state"]
        if state not in DISC_STATES:
            raise ControlError(f"state must be one of {', '.join(DISC_STATES)}")
        key = args.get("id") or drv.get("slot")
        if key not in d["discs"]:
            raise ControlError("There is no disc to change (put one in the tray, or give its id)", 409)
        item = d["discs"][key]
        item["state"] = state
        if state == "blank":
            item["written_sectors"] = 0
        elif not int(item.get("written_sectors") or 0):
            item["written_sectors"] = profiles.disc_type(item["type"]).get("sectors", 0)
        log_event(d, source, f"disc {key} state set to {state}")
        return key
    raise ControlError('Say one of "insert", "insert_id", "remove", "discard" or "flip_state"')


def _check_tray_free(d: dict[str, Any]) -> None:
    drv = d["drive"]
    if drv["tray"] != "open":
        raise ControlError("Open the tray first: a disc only goes into an open tray", 409)
    if drv.get("slot") is not None:
        raise ControlError(f"There is already a disc in the tray ({drv['slot']}): take it out first", 409)


def fault(d: dict[str, Any], args: dict[str, Any], source: str = "api") -> None:
    args = _as_dict(args, "fault")
    name = args.get("name")
    if name not in FAULTS:
        raise ControlError(f"Unknown fault {name!r}. Known: {', '.join(FAULTS)}")
    fargs = args.get("args") or {}
    if not isinstance(fargs, dict):
        raise ControlError("args must be a JSON object")
    arm_fault(d, name, fargs, once=bool(args.get("once", True)), source=source)


def unfault(d: dict[str, Any], name: Optional[str], source: str = "api") -> None:
    """Clear one armed fault, or all of them (name None)."""
    if name is None:
        for n in list(d["faults"]):
            clear_fault(d, n, source)
        return
    if name not in FAULTS:
        raise ControlError(f"Unknown fault {name!r}. Known: {', '.join(FAULTS)}", 404)
    clear_fault(d, name, source)


def speed(d: dict[str, Any], args: dict[str, Any], source: str = "api") -> None:
    raw = _as_dict(args, "speed").get("speed")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 1 <= raw <= 200:
        raise ControlError("speed must be a number from 1 (real time) to 200")
    d["speed"] = clamp_speed(raw)
    log_event(d, source, f"speed x{d['speed']}")


ACTIONS = {"drive": set_drive, "tray": tray, "disc": disc, "fault": fault, "speed": speed}
