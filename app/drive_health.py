"""The one place that knows "the drive is not answering" (docs/wiki/Troubleshooting.md, docs/specs/mock-drive.md 3.5).

A drive is marked when a command to it ran past its time limit, a helper process outlived kill(), or an open/ioctl did
not return. While it is marked, nothing sends the drive another command. The mark is cleared when the owner presses
Check Again (only once no helper is still stuck on it), or when the device goes away and comes back (a replug). Nothing
here runs on a timer, and nothing here talks to the drive. A slow drive is not a hung one: the time limits are far past
a spin-up, and a command that is killed cleanly after a shorter limit of its own (a damaged disc) does not mark it.
"""

import asyncio
import logging
import threading
from typing import Any, Callable, Optional

from fastapi import HTTPException

log = logging.getLogger("holoburn")

MESSAGE = (
    "The drive stopped answering. Unplug its USB cable, wait 10 seconds and plug it in again (for a drive inside the "
    "PC: shut the PC down, then power it on), then press Check Again."
)
REAP_S = 5.0  # a killed helper gets this long to end before it counts as stuck in the kernel


class DriveNotAnswering(HTTPException):
    """503 with MESSAGE, so REST, MCP and the burn guard all answer with the same words."""

    def __init__(self) -> None:
        super().__init__(status_code=503, detail=MESSAGE)


class DriveHealth:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.clear()

    def clear(self) -> None:
        with self._lock:
            self.reason: Optional[str] = None
            self._identity: Any = None
            self._gone = False
            self._alive: list[Callable[[], bool]] = []

    def mark(self, reason: str, identity: Any = None, alive: Optional[Callable[[], bool]] = None) -> None:
        """`identity` names the device node as it is now (None: it is gone); `alive` says whether a stuck helper still is."""
        with self._lock:
            if self.reason is None:
                log.warning("The drive stopped answering: %s. No more commands are sent to it.", reason)
                self.reason, self._identity, self._gone = reason, identity, identity is None
            if alive is not None:
                self._alive.append(alive)

    def hold(self, alive: Callable[[], bool]) -> None:
        """A helper that did not end after it was killed: kept until mark() (or a replug) sorts it out."""
        with self._lock:
            self._alive.append(alive)

    def marked(self) -> bool:
        return self.reason is not None

    def stuck(self, identity: Any) -> bool:
        """Is the drive still not answering? `identity` is the device node now (None: gone). A replug clears the mark."""
        with self._lock:
            if self.reason is None:
                return False
            if identity is None:
                self._gone = True
                return True
            if self._gone or identity != self._identity:
                log.info("The drive was reconnected: commands are sent to it again.")
                self.clear()
                return False
            return True

    def retry(self) -> bool:
        """The owner asked to try again. Refused while a stuck helper is still there: at most one outstanding per drive."""
        with self._lock:
            if any(alive() for alive in self._alive):
                return False
            self.clear()
            return True


HEALTH = DriveHealth()


async def reap(proc: asyncio.subprocess.Process, wait: Optional[float] = None) -> bool:
    """Kill a drive helper and wait for it to end. False when it does not (stuck in the kernel): it is then held."""
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.wait(), REAP_S if wait is None else wait)
    except asyncio.TimeoutError:
        HEALTH.hold(lambda: proc.returncode is None)
        return False
    return True
