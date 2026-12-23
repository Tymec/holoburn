"""Scenario files for the mock drive (docs/specs/mock-drive.md, section 3.6): list, load, validate, apply, export.

A scenario is JSON: name, description, seed (the data-folder seed of section 4: a name from seed.py's plans), speed,
drive {profile, tray, connected}, desk [{id, type, ...overrides}], slot (a desk id), faults [{name, args, once}],
script [{after_s, do, args}] (timed actions, real seconds) and optionally `profiles` (new drive profiles, each a full
profile dict or {"based_on": "<id>", ...changes}). Shipped scenarios live in `scenarios/` next to this file; ones a
tester saves go to `<DATA_DIR>/mock/scenarios/`, which wins on a name clash.
"""

import copy
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import controls, profiles, seed
from .controls import ControlError
from .state import FAULTS, MockState, default_state, log_event, new_disc

SHIPPED_DIR = Path(__file__).resolve().parent / "scenarios"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
SCRIPT_DO = ("tray", "disc", "fault", "drive", "speed")

_timers: list[threading.Event] = []  # the stop switches of running scripts
_timers_lock = threading.Lock()


def valid_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ControlError("A scenario name is lowercase letters, digits, '-', '_' or '.' (at most 64 characters)")
    return name


def user_dir(state: MockState) -> Optional[Path]:
    return state.path.parent / "scenarios" if state.path is not None else None


def _file(state: MockState, name: str) -> Optional[Path]:
    valid_name(name)
    for base in (user_dir(state), SHIPPED_DIR):
        if base is not None and (base / f"{name}.json").is_file():
            return base / f"{name}.json"
    return None


def list_scenarios(state: MockState) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for where, base in (("shipped", SHIPPED_DIR), ("saved", user_dir(state))):
        if base is None or not base.is_dir():
            continue
        for f in sorted(base.glob("*.json")):
            try:
                data = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and NAME_RE.match(f.stem):
                found[f.stem] = {"name": f.stem, "description": str(data.get("description", "")), "source": where}
    return list(found.values())


def read_scenario(state: MockState, name: str) -> dict[str, Any]:
    f = _file(state, name)
    if f is None:
        raise ControlError(f"No scenario named {name!r}", 404)
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError) as e:
        raise ControlError(f"Scenario {name!r} is not valid JSON: {e}", 422) from None
    data.setdefault("name", name)
    return data


def validate(scn: Any) -> dict[str, Any]:
    """Check a scenario dict; returns it. Raises ControlError (422) with the first problem."""
    def bad(msg: str) -> ControlError:
        return ControlError(f"Scenario: {msg}", 422)

    if not isinstance(scn, dict):
        raise bad("must be a JSON object")
    known_profiles = set(profiles.PROFILES) | set(scn.get("profiles") or {})
    drive = scn.get("drive") or {}
    if not isinstance(drive, dict):
        raise bad('"drive" must be an object')
    if drive.get("profile", profiles.DEFAULT_PROFILE) not in known_profiles:
        raise bad(f"unknown drive profile {drive.get('profile')!r}")
    if drive.get("tray", "closed") not in ("open", "closed"):
        raise bad('drive.tray must be "open" or "closed"')
    desk = scn.get("desk") or []
    if not isinstance(desk, list):
        raise bad('"desk" must be a list')
    ids = set()
    for item in desk:
        if not isinstance(item, dict) or not item.get("id") or item.get("type") not in profiles.DISC_TYPES:
            raise bad(f"every desk entry needs an id and a known disc type: {item!r}")
        if item["id"] in ids:
            raise bad(f"desk id {item['id']!r} twice")
        ids.add(item["id"])
    if scn.get("slot") is not None and scn["slot"] not in ids:
        raise bad(f"slot {scn['slot']!r} is not on the desk")
    speed = scn.get("speed", 20)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not 1 <= speed <= 200:
        raise bad("speed must be 1 to 200")
    for f in scn.get("faults") or []:
        if not isinstance(f, dict) or f.get("name") not in FAULTS:
            raise bad(f"unknown fault in {f!r}. Known: {', '.join(FAULTS)}")
    for step in scn.get("script") or []:
        if (not isinstance(step, dict) or step.get("do") not in SCRIPT_DO
                or not isinstance(step.get("after_s"), (int, float)) or step["after_s"] < 0):
            raise bad(f'every script step needs after_s >= 0 and do one of {", ".join(SCRIPT_DO)}: {step!r}')
    for pid, p in (scn.get("profiles") or {}).items():
        if not isinstance(p, dict) or (p.get("based_on") and p["based_on"] not in profiles.PROFILES):
            raise bad(f"profile {pid!r} must be an object; based_on must name a built-in profile")
    return scn


def _cancel_timers() -> None:
    with _timers_lock:
        for stop in _timers:
            stop.set()
        _timers.clear()


def _run_step(state: MockState, step: dict[str, Any]) -> None:
    try:
        with state.edit() as d:
            controls.ACTIONS[step["do"]](d, step.get("args") or {}, "scenario")
    except (ControlError, KeyError) as e:
        with state.edit() as d:
            log_event(d, "scenario", f"script step {step.get('do')} failed: {e}")


def _run_script(state: MockState, script: list[dict[str, Any]], stop: threading.Event) -> None:
    """All steps on one thread, by time: with a timer each, two close steps could swap (a disc before the tray opens)."""
    start = time.monotonic()
    for step in sorted(script, key=lambda s: s["after_s"]):
        if stop.wait(max(0.0, start + step["after_s"] - time.monotonic())):
            return
        _run_step(state, step)


def apply(state: MockState, scn: dict[str, Any], source: str = "api") -> dict[str, Any]:
    """Reset the mock state to the scenario. A scenario that names a data seed (section 4) replaces the data folder first
    (seed.py; at start-up the seed runs once the server is up, and not again when the folder already has it). Returns the
    new state."""
    validate(scn)
    note = None
    if scn.get("seed"):  # the data folder first: it can be refused (a job is running, not a mock folder)
        try:
            data = state.path.parent.parent if state.path is not None else None
            note = seed.apply_for_scenario(data, scn, source)
        except seed.SeedError as e:
            raise ControlError(str(e), e.status) from None
    custom = {}
    for pid, p in (scn.get("profiles") or {}).items():
        base = copy.deepcopy(profiles.PROFILES[p["based_on"]]) if p.get("based_on") else {}
        base.update({k: v for k, v in p.items() if k != "based_on"})
        custom[pid] = base
    new = default_state(speed=int(scn.get("speed", 20)))
    if custom:
        new["profiles"] = custom
    drv = new["drive"]
    sd = scn.get("drive") or {}
    drv["profile"] = sd.get("profile", profiles.DEFAULT_PROFILE)
    drv["tray"] = sd.get("tray", "closed")
    drv["connected"] = bool(sd.get("connected", True))
    drv["closed_at"] = 0.0
    new["discs"] = {}
    for item in scn.get("desk") or []:
        over = {k: v for k, v in item.items() if k not in ("id", "type")}
        new["discs"][item["id"]] = new_disc(item["type"], **over)
    drv["slot"] = scn.get("slot")
    new["scenario"] = str(scn.get("name") or "custom")
    new["scenario_description"] = str(scn.get("description", ""))
    new["seed"] = scn.get("seed")
    log_event(new, source, f"scenario loaded: {new['scenario']}")
    if note:
        log_event(new, source, note)
    for f in scn.get("faults") or []:
        controls.fault(new, f, source)
    _cancel_timers()
    state.reset(new)
    if scn.get("script"):
        stop = threading.Event()
        with _timers_lock:
            _timers.append(stop)
        threading.Thread(target=_run_script, args=(state, scn["script"], stop), daemon=True).start()
    return state.snapshot()


def export(state: MockState, name: str, description: str = "") -> dict[str, Any]:
    """The current state as a scenario file (the desk is every disc; armed faults are kept)."""
    d = state.snapshot()
    desk = []
    for key, disc in d["discs"].items():
        base = profiles.disc_type(disc["type"])
        over = {}
        for k, v in disc.items():
            if k == "type" or k == "tail" and v is None:
                continue
            if k in base and base[k] == v or k == "label" and v == base.get("label"):
                continue
            over[k] = v
        desk.append({"id": key, "type": disc["type"], **over})
    drv = d["drive"]
    out: dict[str, Any] = {
        "name": name,
        "description": description or f"Saved from the mock state (was: {d.get('scenario', 'default')})",
        "speed": d["speed"],
        "drive": {"profile": drv["profile"], "tray": drv["tray"], "connected": drv.get("connected", True)},
        "desk": desk,
        "slot": drv.get("slot"),
        "faults": [{"name": n, "args": f.get("args") or {}, "once": f.get("once", True)} for n, f in d["faults"].items()],
    }
    if d.get("profiles"):
        out["profiles"] = d["profiles"]
    if d.get("seed"):
        out["seed"] = d["seed"]
    return out


def save(state: MockState, name: str, description: str = "") -> Path:
    valid_name(name)
    base = user_dir(state)
    if base is None:
        raise ControlError("This mock drive keeps its state in memory only: there is no folder to save a scenario in", 409)
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{name}.json"
    path.write_text(json.dumps(export(state, name, description), indent=2) + "\n")
    with state.edit() as d:
        log_event(d, "api", f"scenario saved: {name}")
    return path
