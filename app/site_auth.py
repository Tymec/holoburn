"""Optional site password and optional Burn PIN (docs/specs/assistants.md §10.7).

Both are off until the owner sets them in Settings. With neither set anyone who can open HoloBurn can use
it, but `SiteAuthMiddleware` still refuses a change that a page on another website sends through the
owner's browser (`_foreign_page`), and a host name that is not one of this server's own (`_bad_host`).

- Site password: `SiteAuthMiddleware` refuses every request that has no login session and no valid
  assistant key. It is default-deny: only the routes in `PUBLIC_ROUTES` stay open.
- Burn PIN: `SiteAuth.guard_real_burn` is called by `POST /api/burn` itself, so every path to a real
  burn goes through it. Approving an assistant's request always needs the PIN; burns started in the
  UI need it while "PIN for every burn" is on (the default when a PIN is set).

Secrets are stored only as salted scrypt hashes in `/data/site_auth.json` (mode 0600), separate from
settings.json so that backups, project bundles and the settings API never see them. If that file is
unreadable, everything stays locked (fail closed).
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import functools
import hashlib
import hmac
import html
import ipaddress
import json
import math
import os
import re
import secrets
import threading
import time
import unicodedata
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, urlsplit

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

try:
    from assistants import _atomic_write_json, current_actor, parse_bearer
    from assistants_api import authenticate, bearer_header
except ImportError:  # pragma: no cover - package-style import
    from app.assistants import _atomic_write_json, current_actor, parse_bearer
    from app.assistants_api import authenticate, bearer_header

AUTH_FILE = "site_auth.json"
AUTH_VERSION = 1
RESET_FILES = {"site": "reset-site-password", "pin": "reset-burn-pin"}

PASSWORD_MIN = 8
PASSWORD_MAX = 200
PIN_RE = re.compile(r"[0-9]{4,12}")

# Reachable without a session while a site password is set. Everything else is refused.
PUBLIC_ROUTES = frozenset({
    ("GET", "/login"),
    ("POST", "/api/site-auth/login"),
    ("GET", "/healthz"),
    ("HEAD", "/healthz"),
})

# The two calls of the Sketchfab userscript, which runs on sketchfab.com and needs no key while no site password is set.
USERSCRIPT_ROUTES = frozenset({
    ("POST", "/api/library/import"),
    ("POST", "/api/library/import-url"),
})
# The userscript sends this header. A web page cannot: the browser asks HoloBurn for permission first and gets none.
USERSCRIPT_HEADER = "x-holoburn-userscript"
# Older versions of the script send no such header. Their requests come from here, or from the script manager itself.
USERSCRIPT_ORIGINS = ("https://sketchfab.com", "https://www.sketchfab.com")
EXTENSION_SCHEMES = ("chrome-extension://", "moz-extension://", "safari-web-extension://")

# GETs that do something (ask the drive, write to the activity log) or hand out a backup: not for a page on another site.
GUARDED_GETS = frozenset({"/api/drive/info", "/api/drive/disc-id", "/api/render-worker/setup", "/api/backup/download"})
BURN_HELPER_PREFIX = "/api/burn-helper/agent/"
# Our own page sends this header with the GETs that matter most. An image or a link on another page cannot, and over plain
# http (other than localhost) browsers don't say where a request comes from.
UI_HEADER = "x-holoburn-ui"

# Host names nobody can register on the internet, so no outside page can be served under one (DNS rebinding).
LOCAL_SUFFIXES = (".local", ".lan", ".home.arpa", ".internal", ".ts.net", ".localhost")

# Bodies of /api/site-auth/*: two secrets of PASSWORD_MAX characters, escaped, fit. The login is open to strangers.
AUTH_BODY_MAX = 8 * 1024

SESSION_TTL_S = 30 * 86400
SESSION_MAX = 50
DEVICE_TTL_S = 400 * 86400  # the longest Max-Age browsers accept
SESSION_COOKIE = "holoburn_session"
DEVICE_COOKIE = "holoburn_device_"  # + kind

# scrypt N=2^15, r=8, p=3: 32 MiB of RAM per check, one at a time (_EXEC).
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 3}
_EXEC = ThreadPoolExecutor(max_workers=1, thread_name_prefix="site-auth")

KIND_NAMES = {"site": "password", "pin": "PIN"}


# ───────────────────────── hashing ─────────────────────────


def _normal(secret: str) -> bytes:
    return unicodedata.normalize("NFKC", secret).encode("utf-8", "surrogatepass")


def _scrypt(secret: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(_normal(secret), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=256 * n * r + 1024 * 1024)


def make_hash(secret: str) -> dict[str, Any]:
    salt = secrets.token_bytes(16)
    return {"algo": "scrypt", **SCRYPT, "salt": salt.hex(), "hash": _scrypt(secret, salt, **SCRYPT).hex()}


def check_hash(secret: str, rec: dict[str, Any]) -> bool:
    got = _scrypt(secret, bytes.fromhex(rec["salt"]), rec["n"], rec["r"], rec["p"])
    return hmac.compare_digest(got, bytes.fromhex(rec["hash"]))


def _valid_record(rec: Any) -> bool:
    if rec is None:
        return True
    try:
        return (rec["algo"] == "scrypt" and 2 ** 10 <= rec["n"] <= 2 ** 18 and 1 <= rec["r"] <= 16 and 1 <= rec["p"] <= 8
                and len(bytes.fromhex(rec["salt"])) >= 16 and len(bytes.fromhex(rec["hash"])) == 32)
    except (KeyError, TypeError, ValueError):
        return False


async def _in_thread(fn: Any, *args: Any) -> Any:
    return await asyncio.get_running_loop().run_in_executor(_EXEC, fn, *args)


# ───────────────────────── errors ─────────────────────────


class AuthError(HTTPException):
    """`code` travels in the X-HoloBurn-Auth header, so the UI can tell a wrong PIN from other 403s."""

    def __init__(self, status: int, detail: str, code: str, headers: Optional[dict[str, str]] = None):
        super().__init__(status_code=status, detail=detail, headers={"X-HoloBurn-Auth": code, **(headers or {})})


def _wait_text(seconds: float) -> str:
    s = max(1, math.ceil(seconds))
    if s < 60:
        return f"{s} second{'s' if s != 1 else ''}"
    m = math.ceil(s / 60)
    return f"{m} minute{'s' if m != 1 else ''}"


# ───────────────────────── store ─────────────────────────


class SiteAuthStore:
    """`/data/site_auth.json`. Readers use one immutable snapshot (`self._doc`); writers swap it under a lock.

    Sessions are kept as sha256(token), so the file does not contain anything that can be replayed.
    """

    def __init__(self, path: Path, clock: Any = None):
        self.path = Path(path)
        self.clock = clock or time.time
        self._lock = threading.Lock()
        self.corrupt = False
        self._doc = self._load()

    def _blank(self) -> dict[str, Any]:
        return {"version": AUTH_VERSION, "device_key": secrets.token_hex(32), "site": None, "pin": None,
                "pin_all_burns": True, "sessions": {}}

    def _load(self) -> dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._blank()
        except (OSError, ValueError):
            self.corrupt = True
            return self._blank()
        try:
            doc = json.loads(raw)
            if not isinstance(doc, dict) or doc.get("version") != AUTH_VERSION:
                raise ValueError("unsupported version")
            if not (_valid_record(doc["site"]) and _valid_record(doc["pin"])) or len(bytes.fromhex(doc["device_key"])) < 32:
                raise ValueError("bad record")
            sessions = doc.get("sessions")
            doc["sessions"] = {str(h): float(exp) for h, exp in sessions.items()} if isinstance(sessions, dict) else {}
            doc["pin_all_burns"] = doc.get("pin_all_burns") is not False
            return doc
        except (KeyError, TypeError, ValueError, AttributeError):
            self.corrupt = True
            return self._blank()

    def _commit(self, in_memory_ok: bool = False, **changes: Any) -> None:
        """Write the new document, then make it current (lock held). Nothing changes if the write fails, except
        with `in_memory_ok` (logging in and out must still work on a full disk)."""
        if self.corrupt:
            raise AuthError(503, f"{AUTH_FILE} in the data folder is unreadable. Restore or delete it, then restart HoloBurn", "locked")
        doc = {**self._doc, **changes}
        try:
            _atomic_write_json(self.path, doc)
        except OSError:
            if in_memory_ok:
                self._doc = doc
                return
            raise AuthError(500, "Could not save: the data folder is not writable or full", "save_failed")
        self._doc = doc

    # ── state ──
    @property
    def site_set(self) -> bool:
        return self.corrupt or self._doc["site"] is not None

    @property
    def pin_set(self) -> bool:
        return self.corrupt or self._doc["pin"] is not None

    @property
    def pin_all_burns(self) -> bool:
        return self.corrupt or bool(self._doc["pin_all_burns"])

    def record(self, kind: str) -> Optional[dict[str, Any]]:
        return self._doc[kind]

    def set_record(self, kind: str, rec: Optional[dict[str, Any]], expected: Optional[dict[str, Any]], **extra: Any) -> None:
        """Replace (or with None remove) a secret. `expected` is the record the caller verified: if it
        changed meanwhile, refuse. Any change of the site password ends every session."""
        with self._lock:
            if self._doc[kind] is not expected:
                raise AuthError(409, f"The {KIND_NAMES[kind]} was changed at the same time. Reload and try again", "conflict")
            if kind == "site":
                extra["sessions"] = {}
            self._commit(**{kind: rec}, **extra)

    def set_pin_all_burns(self, on: bool, expected: Optional[dict[str, Any]]) -> None:
        self.set_record("pin", expected, expected, pin_all_burns=bool(on))

    def clear(self, kind: str) -> None:
        self.set_record(kind, None, self._doc[kind])

    # ── sessions ──
    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()

    def new_session(self, expected: Optional[dict[str, Any]] = None) -> str:
        """Create a session. `expected`: the password record that was verified (a login that raced with a
        password change must not get a session)."""
        token = secrets.token_urlsafe(32)
        with self._lock:
            if expected is not None and self._doc["site"] is not expected:
                raise AuthError(409, "The password was changed at the same time. Try again", "conflict")
            now = float(self.clock())
            live = sorted(((h, e) for h, e in self._doc["sessions"].items() if e > now), key=lambda x: x[1])
            sessions = dict(live[-(SESSION_MAX - 1):])
            sessions[self._token_hash(token)] = now + SESSION_TTL_S
            self._commit(in_memory_ok=True, sessions=sessions)
        return token

    def session_alive(self, token_hash: Optional[str]) -> bool:
        exp = self._doc["sessions"].get(token_hash or "")
        return not self.corrupt and exp is not None and exp > float(self.clock())

    def find_session(self, tokens: list[str]) -> Optional[str]:
        """The hash of the first live session among the cookie values."""
        for t in tokens:  # all of them: another page on this host name can put its own cookies in front
            h = self._token_hash(t)
            if self.session_alive(h):
                return h
        return None

    def drop_sessions(self, tokens: list[str]) -> None:
        """End every session among the cookie values: a browser can hold one for http and one for https."""
        gone = {self._token_hash(t) for t in tokens}
        with self._lock:
            if gone & set(self._doc["sessions"]):
                self._commit(in_memory_ok=True, sessions={h: e for h, e in self._doc["sessions"].items() if h not in gone})

    # ── device cookies: "this browser entered the right secret before" (gives it its own attempt limit) ──
    # The salt of the secret is part of the signature, so changing the secret ends every such cookie.
    def _device_mac(self, kind: str, device_id: str, rec: dict[str, Any]) -> str:
        return hmac.new(bytes.fromhex(self._doc["device_key"]), f"{kind}:{rec['salt']}:{device_id}".encode(), hashlib.sha256).hexdigest()

    def new_device(self, kind: str, rec: dict[str, Any]) -> str:
        """`rec` is the record the browser entered the secret for."""
        device_id = secrets.token_hex(12)
        return f"{device_id}.{self._device_mac(kind, device_id, rec)}"

    def device_id(self, kind: str, tokens: list[str]) -> Optional[str]:
        rec = self.record(kind)
        if rec is None:
            return None
        for t in tokens:
            device_id, _, mac = t.partition(".")
            if re.fullmatch(r"[0-9a-f]{24}", device_id) and re.fullmatch(r"[0-9a-f]{64}", mac) \
                    and hmac.compare_digest(mac, self._device_mac(kind, device_id, rec)):
                return device_id
        return None


def apply_reset_files(store: SiteAuthStore, data_dir: Path) -> list[str]:
    """Recovery from the host, at startup only: an empty file in /data clears one secret. Returns the kinds cleared."""
    done = []
    for kind, name in RESET_FILES.items():
        p = Path(data_dir) / name
        if not p.is_file():
            continue
        if store.corrupt:
            print(f"[site-auth] {AUTH_FILE} is unreadable, so {name} was ignored. Delete {AUTH_FILE} to clear both secrets.", flush=True)
            continue
        if store.record(kind) is not None:
            try:
                store.clear(kind)
            except AuthError as exc:  # a full disk must not keep HoloBurn from starting: the lock and the file stay
                print(f"[site-auth] {name}: the {KIND_NAMES[kind]} was NOT cleared. {exc.detail}. Fix that and restart.", flush=True)
                continue
            done.append(kind)
        try:
            p.unlink()
        except OSError:
            print(f"[site-auth] could not delete {name}: remove it yourself, or it clears the {KIND_NAMES[kind]} at every start", flush=True)
        print(f"[site-auth] {KIND_NAMES[kind]} cleared by {name}", flush=True)
    return done


# ───────────────────────── attempt limiter ─────────────────────────


@dataclass
class _Bucket:
    fails: int = 0
    until: float = 0.0
    last: float = 0.0


class AttemptLimiter:
    """Wrong-attempt limits for one secret. In memory; a restart clears it.

    - Each client address gets FREE attempts, then waits 30 s, doubling up to `max_lock_s`.
    - All addresses together get `total` wrong attempts per `window_s` (changing the address does not help).
    - A browser that entered the secret correctly before (device cookie) has its own count and is not
      touched by either limit above, so a stranger cannot lock the owner out.
    Attempts are counted before the check and given back on success, so parallel guesses cannot slip
    through. A refused attempt never extends the wait.
    """

    FREE = 5
    BASE_LOCK_S = 30.0
    BUCKETS_MAX = 2000

    def __init__(self, max_lock_s: float, forget_s: float, total: int, window_s: float, clock: Any = None):
        self.max_lock_s, self.forget_s, self.total, self.window_s = max_lock_s, forget_s, total, window_s
        self.clock = clock or time.monotonic
        self._buckets: dict[str, _Bucket] = {}
        self._strangers: deque[float] = deque()
        self._lock = threading.Lock()

    def begin(self, device: Optional[str], peer: str) -> tuple[str, Optional[float]]:
        """Count one attempt. Returns the ticket for `success`, or raises AuthError 429."""
        with self._lock:
            now = float(self.clock())
            name = f"d:{device}" if device else f"p:{peer}"
            b = self._buckets.get(name)
            if b is not None and now - b.last > self.forget_s:
                b = None
            if b is not None and b.until > now:
                raise self._refuse(b.until - now, "Too many wrong attempts")
            if device is None:
                while self._strangers and now - self._strangers[0] >= self.window_s:
                    self._strangers.popleft()
                if len(self._strangers) >= self.total:
                    raise self._refuse(self.window_s - (now - self._strangers[0]),
                                       "Too many wrong attempts from browsers HoloBurn does not know. Use a browser where you entered it before, or wait")
            if b is None:
                if len(self._buckets) >= self.BUCKETS_MAX:
                    for k in sorted(self._buckets, key=lambda k: self._buckets[k].last)[: self.BUCKETS_MAX // 10]:
                        del self._buckets[k]
                b = _Bucket()
            b.fails += 1
            b.last = now
            if b.fails >= self.FREE:
                b.until = now + min(self.max_lock_s, self.BASE_LOCK_S * 2 ** min(20, b.fails - self.FREE))
            self._buckets[name] = b
            if device is None:
                self._strangers.append(now)
            return name, (now if device is None else None)

    @staticmethod
    def _refuse(wait: float, text: str) -> AuthError:
        return AuthError(429, f"{text}. Try again in {_wait_text(wait)}", "rate_limited", {"Retry-After": str(max(1, math.ceil(wait)))})

    def success(self, ticket: tuple[str, Optional[float]]) -> None:
        name, stamp = ticket
        with self._lock:
            self._buckets.pop(name, None)
            if stamp is not None:
                try:
                    self._strangers.remove(stamp)
                except ValueError:
                    pass


# ───────────────────────── request client ─────────────────────────


def _peer_bucket(host: Optional[str]) -> str:
    """One bucket per client address: all of loopback together, IPv6 per /64."""
    try:
        ip = ipaddress.ip_address((host or "").split("%")[0])
    except ValueError:
        return host or "unknown"
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "loopback"
    return str(ip) if ip.version == 4 else str(ipaddress.ip_network(f"{ip}/64", strict=False))


@dataclass
class Client:
    """What the auth code needs from the current HTTP request. Set by SiteAuthMiddleware."""

    peer: str = "internal"
    https: bool = False
    cookies: dict[str, list[str]] = field(default_factory=dict)
    cookies_out: list[str] = field(default_factory=list)
    session: Optional[str] = None  # hash of the live session
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_scope(cls, scope: dict[str, Any]) -> "Client":
        headers: dict[str, str] = {}
        cookies: dict[str, list[str]] = {}
        for k, v in scope.get("headers") or []:
            name, val = k.decode("latin-1").lower(), v.decode("latin-1")
            if name == "cookie":
                for part in val.split(";"):
                    cname, eq, cval = part.strip().partition("=")
                    if eq:
                        cookies.setdefault(cname, []).append(cval.strip('"'))
            headers.setdefault(name, val)
        proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        return cls(peer=_peer_bucket((scope.get("client") or ("",))[0]), https=proto == "https" or scope.get("scheme") in ("https", "wss"),
                   cookies=cookies, headers=headers)

    # Over https the cookies are Secure and carry the __Host- prefix. The separate name also keeps an
    # http login on the same host name working (a browser refuses to replace a Secure cookie from http).
    def cookie_values(self, name: str) -> list[str]:
        return self.cookies.get("__Host-" + name, []) + self.cookies.get(name, [])

    def set_cookie(self, name: str, value: str, max_age: int) -> None:
        prefix, secure = ("__Host-", "; Secure") if self.https else ("", "")
        self.cookies_out.append(f"{prefix}{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}")

    def same_origin(self) -> bool:
        """False when a browser says the request comes from another site. Non-browser clients send neither header."""
        site = self.headers.get("sec-fetch-site")
        if site:
            return site in ("same-origin", "none")
        origin = self.headers.get("origin")
        if not origin:
            return True
        o = _host_port(origin)
        hosts = [self.headers.get("x-forwarded-host") or self.headers.get("host") or ""]
        default = 443 if origin.lower().startswith("https:") else 80
        allowed = {_host_port("//" + h.split(",")[0].strip(), default) for h in hosts if h}
        public = os.environ.get("HOLOBURN_PUBLIC_URL", "").strip()
        if public:
            allowed.add(_host_port(public))
        return o is not None and o in allowed


def _host_port(url: str, default: Optional[int] = None) -> Optional[tuple[str, int]]:
    try:
        u = urlsplit(url)
        if not u.hostname:
            return None
        return u.hostname, u.port or default or (443 if u.scheme == "https" else 80)
    except ValueError:
        return None


def _host_name(value: str) -> str:
    """The lower-case name in a Host header or a setting ("Name:8765", "http://name"), "" when there is none."""
    hp = _host_port(value if "://" in value else "//" + value)
    return hp[0].removesuffix(".") if hp else ""


def _own_host(value: str) -> bool:
    name = _host_name(value)
    if not name:
        return False
    try:
        ipaddress.ip_address(name.split("%")[0])
        return True
    except ValueError:
        pass
    if not re.fullmatch(r"[a-z0-9._-]+", name):
        return False
    if "." not in name or name.endswith(LOCAL_SUFFIXES):
        return True
    extra = [os.environ.get("HOLOBURN_PUBLIC_URL", ""), *os.environ.get("HOLOBURN_ALLOWED_HOSTS", "").split(",")]
    return name in {_host_name(e.strip()) for e in extra if e.strip()}


def _bad_host(cl: Client) -> Optional[str]:
    """The host name of this request that is not one of ours, else None. An outside web page can point its own name at this
    server's address; then its requests look like ours in every other way. A name in X-Forwarded-Host never makes up for
    a wrong Host: such a page can send that header itself."""
    names = [cl.headers.get("host", ""), *cl.headers.get("x-forwarded-host", "").split(",")]
    return next((n.strip() for n in names if n.strip() and not _own_host(n.strip())), None)


NOBODY = "'none'"
_ANCESTOR_RE = re.compile(r"https?://((\*\.)?[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*|\[[0-9A-Fa-f:.]+\])(:([0-9]{1,5}|\*))?")


@functools.lru_cache(maxsize=8)
def _frame_ancestors(raw: str) -> tuple[str, ...]:
    """The addresses in HOLOBURN_FRAME_ANCESTORS (separated by spaces or commas) that may show HoloBurn in a frame."""
    out = []
    for entry in re.split(r"[\s,]+", raw.strip()):
        if _ANCESTOR_RE.fullmatch(entry.rstrip("/")):
            out.append(entry.rstrip("/"))
        elif entry:
            print(f"[site-auth] HOLOBURN_FRAME_ANCESTORS: {entry!r} is ignored. Use an address like http://192.168.1.5:8123", flush=True)
    return tuple(out)


def _guard_headers(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """No other site may show HoloBurn in a frame (its clicks would be real ones), and no browser may guess a file type."""
    parents = _frame_ancestors(os.environ.get("HOLOBURN_FRAME_ANCESTORS", ""))
    add = [(b"content-security-policy", f"frame-ancestors {' '.join(parents) if parents else NOBODY}".encode("latin-1"))]
    if not parents:
        add.append((b"x-frame-options", b"DENY"))
    if not any(k.lower() == b"x-content-type-options" for k, _v in headers):
        add.append((b"x-content-type-options", b"nosniff"))
    return headers + add


current_client: contextvars.ContextVar[Optional[Client]] = contextvars.ContextVar("holoburn_client", default=None)


def _client() -> Client:
    return current_client.get() or Client()


# ───────────────────────── service ─────────────────────────


class SiteAuth:
    def __init__(self, store: SiteAuthStore, activity: Any, clock: Any = None):
        self.store = store
        self.activity = activity
        self.limits = {
            "site": AttemptLimiter(max_lock_s=900, forget_s=6 * 3600, total=100, window_s=3600, clock=clock),
            "pin": AttemptLimiter(max_lock_s=3600, forget_s=24 * 3600, total=30, window_s=6 * 3600, clock=clock),
        }

    def log(self, tool: str, error: Optional[str] = None, **args: Any) -> None:
        self.activity.append(source="ui", tool=tool, args=args, result="error" if error else "ok", error=error)

    async def verify(self, kind: str, value: Any) -> dict[str, Any]:
        """Check the site password or the PIN. Returns the matching record, or raises AuthError."""
        name = KIND_NAMES[kind]
        if self.store.corrupt:
            raise AuthError(503, f"{AUTH_FILE} in the data folder is unreadable, so HoloBurn stays locked. Restore or delete it, then restart", "locked")
        rec = self.store.record(kind)
        if rec is None:
            raise AuthError(409, f"No {name} is set. Reload the page", "not_set")
        if not isinstance(value, str) or not value:
            raise AuthError(403, "Enter the Burn PIN" if kind == "pin" else "Enter the site password", f"{kind}_required")
        cl = _client()
        device = self.store.device_id(kind, cl.cookie_values(DEVICE_COOKIE + kind))
        ticket = self.limits[kind].begin(device, cl.peer)
        if len(value) > PASSWORD_MAX or not await _in_thread(check_hash, value, rec):
            self.log("site_auth.wrong_pin" if kind == "pin" else "site_auth.wrong_password", error=f"Wrong {name}", client=cl.peer)
            raise AuthError(403, f"Wrong {name}", f"{kind}_wrong")
        self.limits[kind].success(ticket)
        if device is None:
            self.remember_device(kind, rec)
        return rec

    def remember_device(self, kind: str, rec: dict[str, Any]) -> None:
        _client().set_cookie(DEVICE_COOKIE + kind, self.store.new_device(kind, rec), DEVICE_TTL_S)

    def start_session(self, rec: dict[str, Any]) -> None:
        _client().set_cookie(SESSION_COOKIE, self.store.new_session(expected=rec), SESSION_TTL_S)

    # ── Burn PIN ──
    async def check_approval_pin(self, pin: Any) -> bool:
        """For the approve route: True when a PIN is set and `pin` is right, False when no PIN is set. Raises otherwise."""
        if not self.store.pin_set:
            return False
        await self.verify("pin", pin)
        return True

    async def guard_real_burn(self, actor: Any, pin: Any) -> None:
        """Called by POST /api/burn for every real (not simulated) burn, whoever started it."""
        if not self.store.pin_set:
            return
        if actor is not None:
            # A key gets here only through the approve path, which verified the PIN and says so.
            if not (actor.approved_burn or {}).get("pin_ok"):
                raise AuthError(403, "The Burn PIN is needed: approve this burn in HoloBurn", "pin_required")
            return
        if self.store.pin_all_burns:
            await self.verify("pin", pin)


# ───────────────────────── middleware ─────────────────────────


class SiteAuthMiddleware:
    """Outermost ASGI middleware. With no site password it records the client, adds our
    cookies and refuses changes sent by a page on another website."""

    def __init__(self, app: Any, auth: SiteAuth, keys_ctx: Any):
        self.app = app
        self.auth = auth
        self.keys_ctx = keys_ctx

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        cl = Client.from_scope(scope)
        token = current_client.set(cl)
        try:
            await self._handle(scope, receive, send, cl)
        finally:
            current_client.reset(token)

    def _gate(self, scope: dict[str, Any], cl: Client) -> tuple[Optional[Response], bool]:
        """(refusal or None, the request is authorised by a key)."""
        path = scope.get("path", "")
        method = scope.get("method", "GET")
        unsafe = scope["type"] == "websocket" or method not in ("GET", "HEAD", "OPTIONS")
        if path.startswith("/api/site-auth") and unsafe and not cl.same_origin():
            return _cross_site(), False
        store = self.auth.store
        if path.startswith(BURN_HELPER_PREFIX) and method == "POST" and scope["type"] == "http":
            # The burn helper has no login: each of its requests is signed with its own key (burn_helper.py checks that).
            return (_cross_site() if not cl.same_origin() else None), False
        if not store.site_set:
            if path != "/healthz":
                bad = _bad_host(cl)
                if bad is not None and not self._has_valid_key(scope):
                    return _unknown_host(scope, cl, bad), False
            if unsafe:
                return (_cross_site() if self._foreign_page(scope, cl, method, path) else None), False
            return (_not_our_page() if self._foreign_get(scope, cl, path) and not self._has_valid_key(scope) else None), False
        if path == "/mcp":
            _rec, err = authenticate(self.keys_ctx, cl.headers.get("authorization"), "mcp")
            return err, err is None
        # The same test KeyedRestMiddleware uses: a request passes on its key only if it is then handled as that key's.
        if (path == "/api" or path.startswith("/api/")) and self._has_valid_key(scope):
            return None, True
        cl.session = store.find_session(cl.cookie_values(SESSION_COOKIE))
        if cl.session is not None:
            if unsafe:
                return (_cross_site() if not cl.same_origin() else None), False
            return (_not_our_page() if self._foreign_get(scope, cl, path) else None), False
        if (method, path) in PUBLIC_ROUTES and scope["type"] == "http":
            return None, False
        return _login_needed(scope, cl), False

    def _has_valid_key(self, scope: dict[str, Any]) -> bool:
        bearer = bearer_header(scope)
        rec = self.keys_ctx.keys.verify(parse_bearer(bearer) or "") if bearer is not None else None
        return rec is not None and not rec.get("revoked")

    @staticmethod
    def _foreign_get(scope: dict[str, Any], cl: Client, path: str) -> bool:
        """Is this one of GUARDED_GETS, asked for by a page on another site? Check Again (`retry`) and the worker setup must
        also show that our own page asks, because browsers name the sender only over https and on localhost."""
        if path not in GUARDED_GETS:
            return False
        site = cl.headers.get("sec-fetch-site")
        if site:
            return site not in ("same-origin", "none")
        query = (scope.get("query_string") or b"").decode("latin-1")
        strict = path == "/api/render-worker/setup" or any(k == "retry" for k, _v in parse_qsl(query, keep_blank_values=True))
        return strict and UI_HEADER not in cl.headers

    def _foreign_page(self, scope: dict[str, Any], cl: Client, method: str, path: str) -> bool:
        """With no site password: did a page on another website send this change through somebody's browser?
        Scripts and other programs send neither Origin nor Sec-Fetch-Site and are not affected."""
        if cl.same_origin() or path == "/mcp":  # /mcp always needs its own key
            return False
        if (method, path) in USERSCRIPT_ROUTES and scope["type"] == "http":
            origin = cl.headers.get("origin", "")
            # Every browser sends Origin with a page's POST, so without one it is the script manager's own request.
            if USERSCRIPT_HEADER in cl.headers or not origin or origin in USERSCRIPT_ORIGINS or origin.startswith(EXTENSION_SCHEMES):
                return False
        return not self._has_valid_key(scope)

    async def _handle(self, scope: dict[str, Any], receive: Any, send: Any, cl: Client) -> None:
        refusal, keyed = self._gate(scope, cl)

        async def send_guarded(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": _guard_headers(list(message.get("headers") or []))}
            await send(message)

        if scope["type"] == "websocket":
            if refusal is None:
                await self.app(scope, receive, send)
            else:
                await receive()
                await send({"type": "websocket.close", "code": 1008})
            return
        if refusal is not None:
            await refusal(scope, receive, send_guarded)
            return
        if scope.get("path", "").startswith("/api/site-auth"):
            # Read here, before the framework parses it: the login answers strangers, and a huge body would eat the memory.
            body = await _small_body(receive)
            if body is None:
                await _err_too_large()(scope, receive, send_guarded)
                return
            receive = _replay(body, receive)
        locked = self.auth.store.site_set
        stream = {"sse": False, "ended": False}

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                stream["sse"] = any(k.lower() == b"content-type" and v.startswith(b"text/event-stream") for k, v in headers)
                if locked:
                    headers = _private_cache(headers)
                headers += [(b"set-cookie", c.encode("latin-1")) for c in cl.cookies_out]
                message = {**message, "headers": headers}
            elif stream["ended"]:
                return
            elif stream["sse"] and not keyed and self.auth.store.site_set and not self.auth.store.session_alive(cl.session):
                # The password was set or changed, or the user logged out, while this live log was open.
                stream["ended"] = True
                message = {"type": "http.response.body", "body": b"", "more_body": False}
            await send_guarded(message)

        await self.app(scope, receive, send_wrapper)


async def _small_body(receive: Any) -> Optional[list[dict[str, Any]]]:
    """The request's messages up to the end of the body, or None when it is over AUTH_BODY_MAX. Counts what arrives:
    Content-Length can be missing or wrong."""
    messages, size = [], 0
    while True:
        msg = await receive()
        messages.append(msg)
        if msg["type"] != "http.request":  # the client went away
            return messages
        size += len(msg.get("body") or b"")
        if size > AUTH_BODY_MAX:
            return None
        if not msg.get("more_body"):
            return messages


def _replay(messages: list[dict[str, Any]], receive: Any) -> Any:
    async def _receive() -> dict[str, Any]:
        return messages.pop(0) if messages else await receive()

    return _receive


def _err_too_large() -> Response:
    return JSONResponse({"detail": "The request is too large"}, status_code=413,
                        headers={"X-HoloBurn-Auth": "invalid", "Cache-Control": "no-store", "Connection": "close"})


def _private_cache(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Keep shared caches (a CDN or proxy that caches by file extension) from storing pages behind the login."""
    out, found = [], False
    for k, v in headers:
        if k.lower() == b"cache-control":
            found = True
            if b"private" not in v and b"no-store" not in v:
                v = b"private, " + v
        out.append((k, v))
    return out if found else out + [(b"cache-control", b"private")]


def _cross_site() -> Response:
    return JSONResponse({"detail": "Refused: the request came from another site. Behind a proxy, pass the Host header through unchanged or set HOLOBURN_PUBLIC_URL to the address you open"},
                        status_code=403, headers={"X-HoloBurn-Auth": "cross_site", "Cache-Control": "no-store"})


def _not_our_page() -> Response:
    return JSONResponse({"detail": "Refused: open this from the HoloBurn page. A program can send the header X-HoloBurn-UI: 1"},
                        status_code=403, headers={"X-HoloBurn-Auth": "cross_site", "Cache-Control": "no-store"})


def _unknown_host(scope: dict[str, Any], cl: Client, host: str) -> Response:
    name = (_host_name(host) or host)[:100]
    text = (f"HoloBurn does not know the address {name}. If it is yours, set HOLOBURN_ALLOWED_HOSTS={name} in the container's "
            "environment and restart HoloBurn. Or open HoloBurn by its IP address, or set a site password there")
    headers = {"X-HoloBurn-Auth": "unknown_host", "Cache-Control": "no-store"}
    if scope["type"] == "http" and scope.get("method") == "GET" and "text/html" in cl.headers.get("accept", ""):
        return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>HoloBurn</title><p>{html.escape(text)}.</p>", status_code=403, headers=headers)
    return JSONResponse({"detail": text}, status_code=403, headers=headers)


def _login_needed(scope: dict[str, Any], cl: Client) -> Response:
    if scope["type"] == "http" and scope.get("method") == "GET" and "text/html" in cl.headers.get("accept", ""):
        target = quote(scope.get("path", "/"), safe="/")
        qs = (scope.get("query_string") or b"").decode("latin-1")
        target += f"?{qs}" if qs else ""
        url = "/login" if target == "/" else f"/login?next={quote(target, safe='')}"
        return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    return JSONResponse({"detail": "Log in to HoloBurn first, or use an assistant key"}, status_code=401,
                        headers={"WWW-Authenticate": 'Bearer realm="holoburn"', "X-HoloBurn-Auth": "login", "Cache-Control": "no-store"})


# ───────────────────────── routes ─────────────────────────


def _check_new_password(value: Any) -> str:
    if not isinstance(value, str) or len(value) < PASSWORD_MIN or not value.strip():
        raise AuthError(400, f"Use at least {PASSWORD_MIN} characters", "invalid")
    if len(value) > PASSWORD_MAX:
        raise AuthError(400, f"Use at most {PASSWORD_MAX} characters", "invalid")
    return value


def _check_new_pin(value: Any) -> str:
    if not isinstance(value, str) or not PIN_RE.fullmatch(value):
        raise AuthError(400, "The PIN must be 4 to 12 digits", "invalid")
    steps = {int(b) - int(a) for a, b in zip(value, value[1:])}
    if steps in ({0}, {1}, {-1}):
        raise AuthError(400, "That PIN is too easy to guess. Do not repeat one digit or count up or down", "invalid")
    return value


def _body(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AuthError(400, "Body must be a JSON object", "invalid")
    return payload


def install_site_auth(app: FastAPI, srv: ModuleType, keys_ctx: Any) -> SiteAuth:
    """Call after install_assistants: the middleware added last runs first."""
    store = SiteAuthStore(srv.DATA_DIR / AUTH_FILE)
    auth = SiteAuth(store, keys_ctx.activity)
    for kind in apply_reset_files(store, srv.DATA_DIR):
        keys_ctx.activity.append(source="system", tool="site_auth.reset", args={"cleared": "site login" if kind == "site" else "burn approval code"})
    if store.corrupt:
        print(f"[site-auth] {AUTH_FILE} is unreadable: HoloBurn stays locked until it is restored or deleted", flush=True)
    _frame_ancestors(os.environ.get("HOLOBURN_FRAME_ANCESTORS", ""))  # names a bad entry in the log now
    app.state.site_auth = auth
    app.add_middleware(SiteAuthMiddleware, auth=auth, keys_ctx=keys_ctx)

    def _ui_only() -> None:
        if current_actor.get() is not None:  # KeyedRestMiddleware refuses these routes already
            raise HTTPException(status_code=403, detail="Keys cannot access this route; use the HoloBurn web UI")

    def _status() -> dict[str, Any]:
        return {"password_set": store.site_set, "pin_set": store.pin_set, "pin_all_burns": store.pin_all_burns, "locked": store.corrupt}

    @app.api_route("/healthz", methods=["GET", "HEAD"])
    async def healthz() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/login", response_class=HTMLResponse)
    async def login_page() -> Response:
        if not store.site_set or store.session_alive(_client().session):
            return RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store"})
        settings = srv._load_settings()
        page = (srv.APP_DIR / "static" / "login.html").read_text(encoding="utf-8")
        icon = base64.b64encode((srv.APP_DIR / "static" / "favicon.svg").read_bytes()).decode()
        theme = "light" if settings.get("ui_theme") == "light" else "dark"
        scheme = settings.get("ui_scheme") if settings.get("ui_scheme") in ("ultraviolet", "cobalt", "plasma", "lagoon") else "ultraviolet"
        for k, v in {"__THEME__": theme, "__SCHEME__": scheme, "__ICON__": icon, "__LOCKED__": "1" if store.corrupt else ""}.items():
            page = page.replace(k, html.escape(str(v)))
        return HTMLResponse(page, headers={
            "Cache-Control": "no-store", "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                       "connect-src 'self'; form-action 'self'; base-uri 'none'"})

    @app.post("/api/site-auth/login")
    async def api_site_login(payload: Any = Body(None)) -> dict[str, Any]:
        _ui_only()
        rec = await auth.verify("site", _body(payload).get("password"))
        auth.start_session(rec)
        auth.log("site_auth.login", client=_client().peer)
        return {"ok": True}

    @app.post("/api/site-auth/logout")
    async def api_site_logout() -> dict[str, Any]:
        _ui_only()
        cl = _client()
        store.drop_sessions(cl.cookie_values(SESSION_COOKIE))
        for name in (f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax",
                     f"__Host-{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax; Secure"):
            cl.cookies_out.append(name)
        return {"ok": True}

    @app.get("/api/site-auth")
    async def api_site_auth_status() -> dict[str, Any]:
        _ui_only()
        return _status()

    @app.post("/api/site-auth/password")
    async def api_set_site_password(payload: Any = Body(None)) -> dict[str, Any]:
        """Set or change. A change needs the current password; every other session ends."""
        _ui_only()
        p = _body(payload)
        new = _check_new_password(p.get("new"))
        old = await auth.verify("site", p.get("current")) if store.site_set else None
        rec = await _in_thread(make_hash, new)
        store.set_record("site", rec, old)
        auth.start_session(rec)
        auth.remember_device("site", rec)
        auth.log("site_auth.change_password" if old else "site_auth.set_password")
        return _status()

    @app.post("/api/site-auth/password/remove")
    async def api_remove_site_password(payload: Any = Body(None)) -> dict[str, Any]:
        _ui_only()
        old = await auth.verify("site", _body(payload).get("current"))
        store.set_record("site", None, old)
        auth.log("site_auth.remove_password")
        return _status()

    @app.post("/api/site-auth/pin")
    async def api_set_burn_pin(payload: Any = Body(None)) -> dict[str, Any]:
        """Set or change the PIN (`new`) and the "PIN for every burn" switch (`all_burns`). Once a PIN is set,
        any change needs the current one."""
        _ui_only()
        p = _body(payload)
        new = _check_new_pin(p["new"]) if p.get("new") is not None else None
        all_burns = p.get("all_burns")
        if all_burns is not None and not isinstance(all_burns, bool):
            raise AuthError(400, "all_burns must be a boolean", "invalid")
        if new is None and (all_burns is None or not store.pin_set):
            raise AuthError(400, "Enter a new PIN", "invalid")
        old = await auth.verify("pin", p.get("current")) if store.pin_set else None
        on = all_burns if all_burns is not None else (store.pin_all_burns if old else True)
        if new is None:
            store.set_pin_all_burns(on, old)
        else:
            rec = await _in_thread(make_hash, new)
            store.set_record("pin", rec, old, pin_all_burns=on)
            auth.remember_device("pin", rec)
        auth.log("site_auth.set_pin" if old is None else "site_auth.change_pin", all_burns=on)
        return _status()

    @app.post("/api/site-auth/pin/remove")
    async def api_remove_burn_pin(payload: Any = Body(None)) -> dict[str, Any]:
        _ui_only()
        old = await auth.verify("pin", _body(payload).get("current"))
        store.set_record("pin", None, old, pin_all_burns=True)
        auth.log("site_auth.remove_pin")
        return _status()

    return auth


__all__ = ["AttemptLimiter", "AuthError", "SiteAuth", "SiteAuthStore", "apply_reset_files", "current_client", "install_site_auth"]
