"""Judge a finished run: did the guest burn this ISO the way HoloBurn needs it?"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from .disc import MEDIA, SECTOR
from .journal import read_journal

POLLING = {"TEST UNIT READY", "GET EVENT STATUS NOTIFICATION", "REQUEST SENSE", "READ BUFFER CAPACITY"}
WRITES = ("WRITE(10)", "WRITE(12)", "WRITE AND VERIFY(10)")
CHUNK = 4 * 1024 * 1024


def first_difference(iso: Path, image: Path) -> Optional[int]:
    """The first byte where the disc differs from the ISO, or None when the whole ISO is on it."""
    at = 0
    with open(iso, "rb") as a, open(image, "rb") as b:
        while chunk := a.read(CHUNK):
            other = b.read(len(chunk))
            if chunk != other:
                return at + next((i for i, (x, y) in enumerate(zip(chunk, other)) if x != y), len(other))
            at += len(chunk)
    return None


def command_order(journal: list[dict[str, Any]]) -> list[str]:
    """The commands in order, without polling and repeats. Refused commands end with '!'."""
    out: list[str] = []
    for e in journal:
        if "op" in e and e["op"] not in POLLING:
            name = e["op"] + ("!" if e["status"] != "ok" else "")
            if not out or out[-1] != name:
                out.append(name)
    return out


def run_check(
    folder: Path,
    iso: Optional[Path] = None,
    speed: Optional[float] = None,
    sequence: Optional[list[str]] = None,
    status: str = "closed",
    allow_format: bool = False,
) -> list[tuple[bool, str]]:
    """[(passed, text)]: every line is one check."""
    state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    journal = read_journal(folder)
    disc = state["disc"]
    media = MEDIA[disc["kind"]]
    first = state["first_write"]
    results = [(first is not None, f"the guest wrote to the {media.name} disc")]
    if first is None:
        return results
    results.append((not state["simulated"], "it was a real burn, not a laser-off test"))
    results.append((first["lba"] == 0, f"the first write went to sector 0 (it went to {first['lba']})"))
    # "closed": the burn is complete and readable. growisofs leaves a BD-R appendable (CLOSE SESSION, not finalize).
    closed = disc["sessions_closed"] > 0 and all(t["closed"] for t in disc["tracks"])
    results.append((closed if status == "closed" else disc["status"] == status, f"the disc is {status} (it is {disc['status']})"))
    refused = [e for e in journal if e.get("op") in WRITES and e["status"] != "ok"]
    results.append((not refused, "no write was refused" if not refused else f"{len(refused)} refused writes, the first: {refused[0]}"))
    if media.kind == "bd-r":
        requests = disc["format_requests"]
        results.append((disc["spare_sectors"] == 0, f"no spare areas ({disc['spare_sectors']} spare sectors)"))
        if not allow_format:
            results.append((not requests, "no FORMAT UNIT was sent" if not requests else f"FORMAT UNIT was sent: {requests}"))
    if speed is not None:
        ok = abs(first["write_x"] - speed) < 0.15
        by = first["speed_set_by"] or "nobody, this is the default"
        results.append((ok, f"write speed {speed:g}x (it was {first['write_x']:g}x, set by {by})"))
    if sequence:
        ops = iter(e["op"] for e in journal if "op" in e and e["status"] == "ok")
        missing = next((want for want in sequence if not any(op.startswith(want) for op in ops)), None)
        results.append((missing is None, f"command order {' > '.join(sequence)}" + (f" (missing: {missing})" if missing else "")))
    if iso is not None:
        size = iso.stat().st_size
        extra = disc["host_sectors"] - -(-size // SECTOR)
        results.append((extra >= 0, f"the whole ISO was sent ({disc['host_sectors']} sectors, {extra} more than the ISO)"))
        at = first_difference(iso, folder / disc["image"])
        results.append((at is None, "the disc is identical to the ISO" if at is None else f"the disc differs from the ISO at byte {at}"))
    return results


def report(folder: Path, results: list[tuple[bool, str]]) -> int:
    for ok, text in results:
        print("PASS" if ok else "FAIL", text)
    state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    if state["unsupported"]:
        print("note: commands the virtual drive does not know:", state["unsupported"])
    order = command_order(read_journal(folder))
    print(f"commands ({len(order)}):", " > ".join(order[:60]) + (" ..." if len(order) > 60 else ""))
    failed = sum(not ok for ok, _ in results)
    print(f"{'FAILED' if failed else 'OK'}: {len(results) - failed} of {len(results)} checks passed")
    return 1 if failed else 0
