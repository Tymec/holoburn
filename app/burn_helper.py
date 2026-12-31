"""Server side of the burn helper: a disc drive on a Windows or macOS PC, for HoloBurn in Docker (docs/wiki/Burn-Helper.md).

The helper (burn_helper_client/holoburn_helper.py) runs next to the drive and asks this server for work: HoloBurn never
connects to that PC and nothing listens there. To the rest of the server the helper is one more drive backend
(RemoteBackend), so a burn passes the same checks, Burn PIN, approvals and batch log as on a drive of the server's own.

Security. The owner downloads the helper with a random key inside. The key is never sent again: each request carries an
HMAC over its path, session, number and body, and each answer is signed the same way, so neither side takes anything from
a stranger. A session is random and a number is used once, so a recorded request is worth nothing.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, HTTPException, Request, Response

import tray_caps
from disc_id import READ_SECTORS, find_tail

log = logging.getLogger("holoburn")
router = APIRouter()

CLIENT_FILE = Path(__file__).resolve().parent / "burn_helper_client" / "holoburn_helper.py"
AGENT_PREFIX = "/api/burn-helper/agent/"
HEADER, SIGN_HEADER = "x-holoburn-helper", "X-HoloBurn-Sign"

POLL_S = 5.0  # how long a request for work is held open. HoloBurn waits for it when it stops, and docker stop allows 10 s
ONLINE_S = 45.0  # a helper that asked for work this recently is there
PICKUP_S = 60.0  # a burn the helper does not fetch in this time is given up, nothing written
SILENT_S = 180.0  # a burn without a sign of life for this long has failed
SILENT_CANCELLED_S = 60.0
BODY_MAX = 1024 * 1024
FILE_MAX = 4 * 1024 * 1024
SECTOR = 2048

NO_DISC_TEXT = "The drive finds no disc."
OFFLINE = ("The burn helper is not running. Start it on the PC with the disc drive (Settings, Burn Helper). "
           "You can still build discs and download the ISO.")
NO_DRIVE = "The burn helper runs, but finds no disc drive that can burn on {computer}. Connect the drive."
LOCAL_ONLY = ("Calibration needs a drive on the HoloBurn server itself. The burn helper can only burn discs, "
              "check them and move the tray.")


def _srv() -> Any:
    try:
        import server as srv  # type: ignore
    except ImportError:  # pragma: no cover
        from app import server as srv  # type: ignore
    return srv


def client_version() -> int:
    m = re.search(r"^VERSION = (\d+)", CLIENT_FILE.read_text(encoding="utf-8"), re.MULTILINE)
    return int(m.group(1)) if m else 0


def sign(key: str, what: str, path: str, session: str, number: str, body: bytes) -> str:
    text = "\n".join((what, path, session, number, hashlib.sha256(body).hexdigest()))
    return hmac.new(key.encode("ascii"), text.encode("ascii", "replace"), hashlib.sha256).hexdigest()


class HelperProblem(Exception):
    """The helper could not do what it was asked; the text is for the owner."""


class Command:
    def __init__(self, kind: str, args: dict[str, Any]):
        self.id = secrets.token_hex(8)
        self.kind, self.args = kind, args
        self.answer: asyncio.Future[Any] = asyncio.get_running_loop().create_future()


class RemoteBurn:
    """A burn on the helper's PC, with the parts of asyncio's Process that the job runner uses."""

    def __init__(self, link: "Link", iso: Path, media: str, speed: int):
        self.link = link
        self.iso = iso
        self.size = iso.stat().st_size
        self.command = Command("burn", {"name": iso.name, "size": self.size, "media": media, "speed": speed})
        self.stdout = asyncio.StreamReader()
        self.returncode: Optional[int] = None
        self.cancelled = False
        self.go = False  # the helper was told to start the laser
        self.packets = 0  # log packets received
        self.seen = time.monotonic()
        self.silent_s = SILENT_S
        self._ended = asyncio.Event()
        self._watch = asyncio.get_running_loop().create_task(self._watchdog())

    @property
    def live(self) -> bool:
        return self.returncode is None

    def line(self, text: str) -> None:
        if self.live:
            self.stdout.feed_data(" ".join(text.split("\n")).replace("\r", " ").encode("utf-8", "replace") + b"\n")

    def end(self, code: int, text: str = "") -> None:
        if not self.live:
            return
        if text:
            self.line(text)
        self.returncode = code
        self.stdout.feed_eof()
        self._ended.set()
        self._watch.cancel()
        self.link.drop(self)

    async def _watchdog(self) -> None:
        while self.live:
            await asyncio.sleep(1)
            quiet = time.monotonic() - self.seen
            if not self.packets and quiet > PICKUP_S:
                self.end(1, "[error] Cannot start writing: the burn helper did not answer. Nothing was written.")
            elif quiet > self.silent_s:
                self.end(1, "[error] The burn helper stopped answering during the burn. Look at its window on the PC: the disc may still be finished there."
                         if self.go else "[error] Cannot start writing: the burn helper stopped answering. Nothing was written.")

    async def wait(self) -> int:
        await self._ended.wait()
        assert self.returncode is not None
        return self.returncode

    def terminate(self) -> None:
        self.cancelled = True
        if not self.go:  # without the go the helper never starts the laser, so there is nothing to wait for
            self.end(-15, "Cannot start writing: cancelled. Nothing was written.")

    def kill(self) -> None:
        self.silent_s = min(self.silent_s, SILENT_CANCELLED_S)  # only the helper can stop the drive


class Session:
    def __init__(self, hello: dict[str, Any]):
        self.id = secrets.token_hex(16)
        self.version = int(hello.get("version") or 0)
        self.os = _short(hello.get("os"), 20)
        self.computer = _short(hello.get("computer"), 40) or "the PC"
        self.numbers: set[int] = set()
        self.top = 0
        self.loop = asyncio.get_running_loop()

    def fresh(self, number: int) -> bool:
        """Each number is good once. Two threads of the helper may overtake each other a little."""
        if number <= self.top - 64 or number in self.numbers:
            return False
        self.numbers.add(number)
        self.top = max(self.top, number)
        self.numbers = {n for n in self.numbers if n > self.top - 64}
        return True


def _short(value: Any, limit: int) -> str:
    return "".join(c for c in str(value or "") if c.isprintable())[:limit].strip()


class Link:
    """The one paired helper."""

    def __init__(self) -> None:
        self._read_from: Optional[Path] = None
        self._pairing: dict[str, Any] = {}
        self._file_lock = threading.Lock()
        self._forget()

    def _forget(self) -> None:
        self.session: Optional[Session] = None
        self.waiting: dict[str, Session] = {}  # said hello, but have not yet proved with a signed request that they have the key
        self.seen = 0.0
        self.device = ""
        self.model = ""
        self.commands: list[Command] = []
        self.wake: Optional[asyncio.Event] = None
        self.polls = 0
        self.burn: Optional[RemoteBurn] = None

    # --- the pairing (its own file: the key is not in the settings, their backups or the API) ---

    def _file(self) -> Path:
        return _srv().DATA_DIR / "burn_helper.json"

    def pairing(self) -> dict[str, Any]:
        path = self._file()
        with self._file_lock:
            if self._read_from != path:
                self._forget()
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                self._pairing = data if isinstance(data, dict) and isinstance(data.get("key"), str) and data["key"] else {}
                self._read_from = path
            return self._pairing

    def paired(self) -> bool:
        return bool(self.pairing())

    def pair(self, system: str) -> str:
        self.unpair()
        data = {"key": secrets.token_urlsafe(32), "os": system, "paired_at": time.time()}
        path = self._file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
        self._pairing = data
        return data["key"]

    def unpair(self) -> None:
        self.pairing()
        if self.burn is not None and self.burn.live:
            raise HTTPException(status_code=409, detail="The burn helper is burning a disc. Wait until it is done, or cancel the burn.")
        self._file().unlink(missing_ok=True)
        self._pairing = {}
        for c in self.commands:
            if not c.answer.done():
                c.answer.set_exception(HelperProblem("The burn helper was unpaired."))
        self._forget()

    # --- state ---

    def online(self) -> bool:
        if not self.paired() or self.session is None:
            return False
        return time.monotonic() - self.seen < ONLINE_S or bool(self.commands) or (self.burn is not None and self.burn.live)

    def drop(self, burn: RemoteBurn) -> None:
        if self.burn is burn:
            self.burn = None
        self.commands = [c for c in self.commands if c is not burn.command]

    def push(self, command: Command) -> None:
        self.commands.append(command)
        if self.wake is not None:
            self.wake.set()

    async def ask(self, kind: str, args: Optional[dict[str, Any]] = None, timeout: float = 80.0) -> dict[str, Any]:
        if not self.online():
            raise HelperProblem(OFFLINE)
        if self.burn is not None:
            raise HelperProblem("The burn helper is burning a disc.")
        command = Command(kind, args or {})
        self.push(command)
        try:
            return await asyncio.wait_for(command.answer, timeout)
        except asyncio.TimeoutError:
            raise HelperProblem("The burn helper did not answer in time. Look at its window on the PC with the drive.") from None
        finally:
            self.commands = [c for c in self.commands if c is not command]

    def ask_from_thread(self, kind: str, args: Optional[dict[str, Any]] = None, timeout: float = 80.0) -> dict[str, Any]:
        session = self.session
        if session is None:
            raise HelperProblem(OFFLINE)
        return asyncio.run_coroutine_threadsafe(self.ask(kind, args, timeout), session.loop).result(timeout + 2)

    def start_burn(self, meta: dict[str, Any]) -> RemoteBurn:
        if not self.online() or self.burn is not None or BACKEND.device != meta.get("helper_drive"):
            raise RuntimeError("Cannot start writing: the burn helper or its drive changed since the disc was checked. Nothing was written")
        self.burn = RemoteBurn(self, Path(meta["iso_path"]), str(meta["media_type"]), int(meta["speed"]))
        self.burn.command.args["device"] = self.device  # the helper burns on this drive or not at all
        self.push(self.burn.command)
        return self.burn


LINK = Link()


# ───────────────────────── the drive, as the server sees it ─────────────────────────


def info_texts(info: dict[str, Any]) -> tuple[str, str]:
    """The helper's answer as the text of `disc-probe info` and dvd+rw-mediainfo, which the server's parsers read."""
    model = _short(info.get("model"), 60) or "Optical Drive"
    lines = [f"Drive: {model} rev {_short(info.get('revision'), 10) or '-'}"]
    if not info.get("disc"):
        return "\n".join([*lines, NO_DISC_TEXT]) + "\n", ""
    profile, name = int(info.get("profile") or 0), _short(info.get("name"), 40)
    status, nwa, free = str(info.get("status")), int(info.get("nwa") or 0), int(info.get("free") or 0)
    mid = _short(info.get("media_id"), 40)
    lines.append(f"Current profile: {name} (0x{profile:04X})")
    shown = {"blank": "empty", "appendable": "incomplete"}.get(status, "complete")
    lines.append(f"Disc status: {shown}, sessions 1, erasable {bool(info.get('erasable'))}")
    if shown != "complete" and free:
        lines.append(f"Next writable address: LBA {nwa} ({free} sectors free)")
    atip = info.get("atip")
    if isinstance(atip, dict):
        (a, b, c), (m, s, f) = (int(x) for x in atip["lead_in"]), (int(x) for x in atip["lead_out"])
        lines.append(f"ATIP: {name}, lead-in start {a:02d}m{b:02d}s{c:02d}f (manufacturer code), "
                     f"last lead-out start {m:02d}:{s:02d}:{f:02d} = LBA {int(atip['capacity'])}")
    if mid:
        lines.append(f"DVD-R MID: '{mid}'" if profile in (0x11, 0x13, 0x14) else f"Media ID: {mid}")
    for kbs in info.get("speeds") or []:
        lines.append(f"Write speed descriptor: read {int(kbs)} / write {int(kbs)} kB/s to LBA {max(free, 1) - 1}")
    if profile < 0x10:
        return "\n".join(lines) + "\n", ""
    media = [f" Mounted Media:         {profile:X}h, {name}{'+POW' if info.get('spare') else ''}"]
    if mid:
        media.append(f" Media ID:              {'/'.join(mid.split('/')[:2])}")
    media += [f" Number of Layers:      {int(info.get('layers') or 1)}",
              f" Disc status:           {status if status in ('blank', 'appendable') else 'complete'}",
              f" Free Blocks:           {free}*2KB"]
    return "\n".join(lines) + "\n", "\n".join(media) + "\n"


class RemoteBackend:
    """The helper's drive behind the DriveBackend seam (drive_backend.py)."""

    name = "helper"

    @property
    def device(self) -> str:
        session = LINK.session
        if session is None or not LINK.device:
            return "burn helper"
        return f"{LINK.device} on {session.computer}"

    def present(self) -> bool:
        return LINK.online() and bool(LINK.device)

    def missing(self) -> str:
        """Why there is no drive."""
        if not LINK.online() or LINK.session is None:
            return OFFLINE
        return NO_DRIVE.format(computer=LINK.session.computer)

    def identity(self) -> Any:
        return ("helper", LINK.session.id, LINK.device) if self.present() and LINK.session else None

    def env(self) -> dict[str, str]:
        return os.environ.copy()

    async def probe_raw(self) -> tuple[str, str]:
        try:
            return info_texts(await LINK.ask("info"))
        except HelperProblem as exc:
            raise HTTPException(status_code=503, detail=f"Could not check the disc: {exc}") from None

    def proc_cdrom_info(self) -> str:
        return ""

    def tray_status(self) -> Optional[int]:
        try:
            value = LINK.ask_from_thread("tray_status", timeout=10).get("status")
        except Exception:  # offline or busy: not known
            return None
        return value if value in (tray_caps.CDS_NO_DISC, tray_caps.CDS_TRAY_OPEN, tray_caps.CDS_DRIVE_NOT_READY, tray_caps.CDS_DISC_OK) else None

    async def tray_command(self, action: str) -> dict[str, Any]:
        try:
            await LINK.ask("tray", {"action": action})
        except HelperProblem as exc:
            return {"ok": False, "output": str(exc)}
        return {"ok": True, "output": ""}

    def read_tail(self, timeout: float) -> bytes:
        until = time.monotonic() + timeout

        def ask(kind: str, **args: Any) -> dict[str, Any]:
            return LINK.ask_from_thread(kind, args, max(1.0, until - time.monotonic()))

        try:
            total = int(ask("capacity").get("sectors") or 0)
            if total <= 0:
                return b""
            n = min(READ_SECTORS, total)

            def window(end: int) -> tuple[bytes, Optional[OSError]]:
                try:
                    return bytes.fromhex(ask("read", lba=end - n, count=n)["hex"]), None
                except HelperProblem as exc:  # a scratch: any good sector may hold the ID
                    out, damage = b"", OSError(str(exc))
                for lba in range(end - n, end):
                    try:
                        out += bytes.fromhex(ask("read", lba=lba, count=1)["hex"])
                    except HelperProblem:
                        out += bytes(SECTOR)
                return out, damage

            return find_tail(total, n, window)
        except HelperProblem as exc:
            raise OSError(str(exc)) from None

    def job_command(self, kind: str, cmd: list[str]) -> list[str]:
        raise RuntimeError("The drive changed since this job was started: the server has no drive of its own now. Nothing was written")

    def capacity_sectors(self) -> Optional[int]:
        return None


BACKEND = RemoteBackend()


def choose(local: Any) -> Any:
    """The drive to use: the server's own when it has one (or in mock mode), else the paired helper's."""
    if getattr(local, "name", "") != "real" or not LINK.paired() or local.present():
        return local
    return BACKEND


def is_remote(backend: Any) -> bool:
    return backend is BACKEND


# ───────────────────────── the helper's requests ─────────────────────────


async def _body(request: Request) -> bytes:
    out = b""
    async for part in request.stream():
        out += part
        if len(out) > BODY_MAX:
            raise HTTPException(status_code=413, detail="Too large")
    return out


def _refuse() -> HTTPException:
    return HTTPException(status_code=401, detail="Not the paired burn helper", headers={"WWW-Authenticate": "HoloBurn-Helper"})


async def _verified(request: Request, hello: bool = False) -> tuple[dict[str, Any], tuple[str, str]]:
    """The request's message, if the paired helper sent it, and (session, number) for the signed answer."""
    body = await _body(request)
    key = LINK.pairing().get("key") or ""
    session_id, _, rest = request.headers.get(HEADER, "").partition(":")
    number, _, mac = rest.partition(":")
    if not key or not hmac.compare_digest(mac.encode("utf-8", "replace"), sign(key, "ask", request.url.path, session_id, number, body).encode()):
        raise _refuse()
    try:
        message = json.loads(body)
        if not isinstance(message, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad message") from None
    if hello:
        if session_id:
            raise _refuse()
        return message, (session_id, number)
    session = LINK.session
    if session is None or session.id != session_id:
        new = LINK.waiting.get(session_id)
        if new is None:
            # A copy that was replaced must stop; one from before a restart of the server says hello again.
            raise HTTPException(status_code=410 if session is not None else 409, detail="Unknown session")
        if LINK.burn is not None:
            raise HTTPException(status_code=503, detail="Another copy of the burn helper is burning")
        LINK.waiting.clear()
        LINK.session = session = new
        log.info("Burn helper connected: %s on %s", session.computer, session.os)
    if not number.isdigit() or len(number) > 15 or not session.fresh(int(number)):
        raise _refuse()
    LINK.seen = time.monotonic()
    return message, (session_id, number)


def _signed(request: Request, who: tuple[str, str], body: bytes, kind: str = "application/json") -> Response:
    key = LINK.pairing().get("key") or ""
    return Response(body, media_type=kind, headers={SIGN_HEADER: sign(key, "answer", request.url.path, *who, body), "Cache-Control": "no-store"})


def _answer(request: Request, who: tuple[str, str], message: dict[str, Any]) -> Response:
    return _signed(request, who, json.dumps(message).encode("utf-8"))


def _burn_of(message: dict[str, Any]) -> Optional[RemoteBurn]:
    burn = LINK.burn
    return burn if burn is not None and burn.live and burn.command.id == message.get("id") else None


@router.post("/api/burn-helper/agent/hello")
async def agent_hello(request: Request) -> Response:
    message, who = await _verified(request, hello=True)
    new = Session(message)
    while len(LINK.waiting) >= 4:
        LINK.waiting.pop(next(iter(LINK.waiting)))
    LINK.waiting[new.id] = new
    return _answer(request, who, {"session": new.id})


@router.post("/api/burn-helper/agent/poll")
async def agent_poll(request: Request) -> Response:
    message, who = await _verified(request)
    session = LINK.session
    LINK.device, LINK.model = _short(message.get("device"), 40), _short(message.get("model"), 60)
    LINK.polls += 1
    mine = LINK.polls
    if LINK.burn is not None and LINK.burn.packets:  # it asks for new work, so it is not burning any more
        LINK.burn.end(1, "[error] The burn helper stopped this burn without a report." if LINK.burn.go else
                      "[error] Cannot start writing: the burn helper gave this burn up. Nothing was written.")
    if LINK.wake is not None:
        LINK.wake.set()  # an older request of this helper that is still held open: its connection is gone
    LINK.wake = wake = asyncio.Event()
    until = time.monotonic() + POLL_S
    # A command stays in the list until it is answered, so one that was lost on the way is handed out again.
    while not LINK.commands and (left := until - time.monotonic()) > 0:
        try:
            await asyncio.wait_for(wake.wait(), left)
        except asyncio.TimeoutError:
            break
        if mine != LINK.polls or LINK.session is not session:
            return _answer(request, who, {"command": None})
        wake.clear()
    if LINK.session is session:
        LINK.seen = time.monotonic()
    command = LINK.commands[0] if LINK.commands and mine == LINK.polls and LINK.session is session else None
    return _answer(request, who, {"command": {"id": command.id, "kind": command.kind, "args": command.args} if command else None})


@router.post("/api/burn-helper/agent/result")
async def agent_result(request: Request) -> Response:
    message, who = await _verified(request)
    command = next((c for c in LINK.commands if c.id == message.get("id") and c.kind != "burn"), None)
    if command is not None:
        LINK.commands.remove(command)
        if not command.answer.done():
            data = message.get("data")
            if message.get("ok") and isinstance(data, dict):
                command.answer.set_result(data)
            else:
                command.answer.set_exception(HelperProblem(_short(message.get("error"), 500) or "The burn helper failed."))
    return _answer(request, who, {})


@router.post("/api/burn-helper/agent/log")
async def agent_log(request: Request) -> Response:
    message, who = await _verified(request)
    burn = _burn_of(message)
    if burn is None:  # over for HoloBurn: never a go, and no reason to stop a disc that is being written
        return _answer(request, who, {"go": False, "cancel": False})
    burn.seen = time.monotonic()
    if burn.command in LINK.commands:
        LINK.commands.remove(burn.command)
    number = int(message.get("n") or 0)
    if number > burn.packets:  # else it was sent again because the answer got lost
        burn.packets = number
        for text in (message.get("lines") or [])[:2000]:
            burn.line(str(text)[:1000])
    if message.get("go") and not burn.cancelled:
        burn.go = True
    answer = {"go": burn.go and not burn.cancelled, "cancel": burn.cancelled}
    if message.get("done"):
        code = message.get("code")
        burn.end(code if isinstance(code, int) and (code != 0 or burn.go) else 1)
    return _answer(request, who, answer)


@router.post("/api/burn-helper/agent/file")
async def agent_file(request: Request) -> Response:
    """A piece of the image that is being burned. No other file can be asked for."""
    message, who = await _verified(request)
    burn = _burn_of(message)
    if burn is None:
        raise HTTPException(status_code=404, detail="This burn is over")
    burn.seen = time.monotonic()
    at, size = message.get("at"), message.get("size")
    if not isinstance(at, int) or not isinstance(size, int) or at < 0 or not 0 < size <= FILE_MAX or at + size > burn.size:
        raise HTTPException(status_code=400, detail="Bad range")

    def read() -> bytes:
        with burn.iso.open("rb") as f:
            f.seek(at)
            return f.read(size)

    return _signed(request, who, await asyncio.to_thread(read), "application/octet-stream")


# ───────────────────────── the owner's page ─────────────────────────


def status() -> dict[str, Any]:
    pairing = LINK.pairing()
    session = LINK.session if LINK.online() else None
    srv = _srv()
    local = srv.drive_backend.get_backend()
    return {
        "paired": bool(pairing),
        "os": pairing.get("os") or "",
        "paired_at": pairing.get("paired_at"),
        "online": session is not None,
        "computer": session.computer if session else "",
        "device": LINK.device if session else "",
        "model": LINK.model if session else "",
        "outdated": bool(session and session.version < client_version()),
        "burning": LINK.burn is not None,
        "local_drive": local.present(),  # the server's own drive is used before the helper's
    }


@router.get("/api/burn-helper")
async def get_status() -> dict[str, Any]:
    return status()


WINDOWS_START = r"""@echo off
rem = r'''
setlocal
title HoloBurn burn helper
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% -x "%~f0" %*
if errorlevel 1 pause
exit /b
:nopython
echo.
echo The burn helper needs Python 3.9 or newer, and this PC does not have it.
echo.
echo   1. Install it with this command:  winget install Python.Python.3.13
echo      or download it from https://www.python.org/downloads/
echo   2. Start this file again.
echo.
pause
exit /b 1
'''
"""

MAC_START = r"""#!/bin/sh
''':'
PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
for p in python3 /usr/bin/python3; do
  # Without Apple's developer tools /usr/bin/python3 only opens an installer window: skip it then.
  f=$(command -v "$p") || continue
  if [ "$f" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
  if "$f" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then exec "$f" "$0" "$@"; fi
done
echo "The burn helper needs Python 3.9 or newer, and this Mac does not have it."
echo "Install it from https://www.python.org/downloads/ and start this file again."
exit 1
'''
"""

FILES = {"windows": "holoburn-burn-helper.cmd", "macos": "holoburn-burn-helper.command"}


def build_download(system: str, server: str, key: str) -> bytes:
    """One file: a start script that finds Python, and the helper with the address and key filled in."""
    source = CLIENT_FILE.read_text(encoding="utf-8")
    source, n = re.subn(r"^PAIRED = \{.*$", lambda _m: "PAIRED = " + json.dumps({"server": server, "key": key}), source, count=1, flags=re.MULTILINE)
    if n != 1:
        raise RuntimeError("the burn helper's program has no place for the pairing")
    text = (WINDOWS_START if system == "windows" else MAC_START) + source
    if system == "windows":
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def clean_server_url(value: Any) -> str:
    """The address the browser uses for HoloBurn: scheme, host and port only."""
    text = str(value or "").strip()
    try:
        u = urlsplit(text)
        ok = u.scheme in ("http", "https") and bool(u.hostname) and u.path in ("", "/") and not (u.query or u.fragment or u.username or u.password)
        _ = u.port
    except ValueError:
        ok = False
    if not ok or len(text) > 300 or not text.isascii() or not text.isprintable():
        raise HTTPException(status_code=400, detail="Enter the address of HoloBurn as you open it in the browser, like http://192.168.1.20:8765")
    return f"{u.scheme}://{u.netloc}"


@router.post("/api/burn-helper/pair")
async def pair(payload: dict[str, Any] = Body(...)) -> Response:
    """A new pairing, answered with the helper as one ready file. The helper paired before stops working."""
    system = payload.get("os")
    if system not in FILES:
        raise HTTPException(status_code=400, detail="os must be windows or macos")
    server = clean_server_url(payload.get("server_url"))
    data = build_download(system, server, LINK.pair(system))
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{FILES[system]}"', "Cache-Control": "no-store"})


@router.post("/api/burn-helper/unpair")
async def unpair() -> dict[str, Any]:
    LINK.unpair()
    return status()
