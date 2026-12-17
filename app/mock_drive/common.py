"""Shared by the fake child processes (burner, disc-probe): the state file, printing, and sleeps that stop on SIGTERM."""

import os
import signal
import sys
import time
from typing import Any, Optional

from .state import MockState

STATE_ENV = "HOLOBURN_MOCK_STATE"
TICK_S = 0.05  # sleeps are cut into ticks so a SIGTERM is seen at once


class Child:
    """One fake tool run: its state file and whether it was told to stop (SIGTERM, as Job cancel sends)."""

    def __init__(self, tool: str) -> None:
        self.tool = tool
        self.stopped = False
        path = os.environ.get(STATE_ENV, "")
        if os.environ.get("HOLOBURN_MOCK") != "1" or not path:
            print(f"[mock] {tool}: HOLOBURN_MOCK=1 and {STATE_ENV} must be set (run through MockBackend.job_command)",
                  flush=True)
            sys.exit(2)
        self.state = MockState(path)
        signal.signal(signal.SIGTERM, self._on_term)

    def _on_term(self, signum: int, frame: Any) -> None:
        self.stopped = True

    def sleep(self, seconds: float) -> bool:
        """Sleep; False when a SIGTERM came first."""
        end = time.monotonic() + max(0.0, seconds)
        while not self.stopped:
            left = end - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(TICK_S, left))
        return False

    def hang(self) -> None:
        """Never finish on our own (a stalled drive): wait for the SIGTERM."""
        while not self.stopped:
            time.sleep(TICK_S)

    def die_by_sigterm(self) -> None:
        """End the way a real tool killed by SIGTERM ends (return code -15)."""
        sys.stdout.flush()
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)
        sys.exit(143)


def out(text: str = "", end: str = "\n") -> None:
    sys.stdout.write(text + end)
    sys.stdout.flush()


def fault_float(args: Optional[dict[str, Any]], *keys: str, default: float) -> float:
    for k in keys:
        if args and args.get(k) is not None:
            try:
                return float(args[k])
            except (TypeError, ValueError):
                pass
    return default
