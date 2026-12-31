"""The record of a run: commands.jsonl (every command) and state.json (where the disc and drive ended up)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Optional

VOLATILE = {"t", "cdb", "lba", "blocks", "in", "out", "n", "t_last", "max_blocks"}
FLUSH_S = 2.0


class Journal:
    """Runs of the same command (polling, or reads and writes that follow each other) become one line with a count `n`,
    because a 25 GB burn is close to 400,000 WRITEs. A run never spans another command and is written at least every 2 s."""

    def __init__(self, folder: Path, state: Callable[[], dict[str, Any]], every: bool = False):
        self.folder, self.state, self.every = folder, state, every
        self.file = open(folder / "commands.jsonl", "a", encoding="utf-8")  # noqa: SIM115
        self.pending: Optional[dict[str, Any]] = None
        self.started = time.time()

    def add(self, entry: dict[str, Any]) -> None:
        now = round(time.time() - self.started, 3)
        entry = {"t": now, **entry}
        if "op" not in entry:
            self.flush()
            self.write(entry)
            self.save_state()
            return
        if self.every or not self.merge(entry, now):
            self.flush()
            self.pending = entry
        if self.every or now - (self.pending or entry)["t"] > FLUSH_S:
            self.flush()

    def merge(self, entry: dict[str, Any], now: float) -> bool:
        p = self.pending
        if p is None or {k: v for k, v in p.items() if k not in VOLATILE} != {k: v for k, v in entry.items() if k not in VOLATILE}:
            return False
        if "lba" in entry and entry["status"] == "ok":
            if entry["lba"] != p["lba"] + p["blocks"]:
                return False
            p["max_blocks"] = max(p.get("max_blocks", p["blocks"]), entry["blocks"])
            for key in ("blocks", "in", "out"):
                if key in p:
                    p[key] += entry.get(key, 0)
        elif entry["cdb"] != p["cdb"]:
            return False
        p["n"], p["t_last"] = p.get("n", 1) + 1, now
        return True

    def write(self, entry: dict[str, Any]) -> None:
        self.file.write(json.dumps(entry) + "\n")
        self.file.flush()

    def flush(self) -> None:
        if self.pending:
            self.write(self.pending)
            self.pending = None
            self.save_state()

    def save_state(self) -> None:
        part = self.folder / "state.json.part"
        part.write_text(json.dumps(self.state(), indent=2) + "\n", encoding="utf-8")
        os.replace(part, self.folder / "state.json")

    def close(self) -> None:
        self.flush()
        self.save_state()
        self.file.close()


def read_journal(folder: Path) -> list[dict[str, Any]]:
    with open(folder / "commands.jsonl", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
