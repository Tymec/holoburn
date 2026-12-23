"""Assistant keys, request actor context, and the activity (audit) log.

Pure stdlib so it can be unit-tested without FastAPI. See docs/specs/assistants.md.
"""

from __future__ import annotations

import contextvars
import hashlib
import heapq
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlsplit, urlunsplit

KEY_PREFIX = "hd_"
KEY_RANDOM_BYTES = 32  # token_urlsafe(32) -> 43 chars, 256 bits of entropy
KEY_RE = re.compile(r"^hd_[A-Za-z0-9_-]{43}$")
DISPLAY_CHARS = 4  # "hd_" + 4 random chars are stored/shown, e.g. "hd_jNV5"
KEY_TYPES = ("mcp", "rest")
MAX_KEYS = 50
NAME_MAX = 60
WHERE_MAX = 120
LAST_USED_PERSIST_EVERY_S = 60.0
KEY_SCOPES = ("full", "read")
KEYSTORE_VERSION_SCOPE = 3  # written only while a read-scope key exists, so a rollback fails closed instead of widening it
KEYSTORE_VERSION = 2  # v2 (M4.5): `may_burn` removed; v1 files load and are rewritten as v2 on the next save
MAY_BURN_REMOVED = "May burn was removed in M4.5: real burns now need your approval in HoloBurn"


def hash_key(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(KEY_RANDOM_BYTES)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class KeyStoreError(Exception):
    """Validation error raised by KeyStore (mapped to HTTP 4xx by the API layer)."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class KeyStore:
    """`/data/assistants.json`: {"version": 2, "keys": [record, ...]}.

    A record never holds the secret, only its sha256 `hash` and a short display `prefix`.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._keys: Optional[list[dict[str, Any]]] = None
        self._last_persist = 0.0
        self._dirty_last_used = False
        self._corrupt = False

    # ── persistence ──
    def _load(self) -> list[dict[str, Any]]:
        if self._keys is None:
            keys: list[dict[str, Any]] = []
            if self.path.exists():
                try:
                    doc = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(doc, dict) and doc.get("version", 1) not in (1, KEYSTORE_VERSION, KEYSTORE_VERSION_SCOPE):
                        # A newer (unknown) format: fail closed rather than misread or overwrite it.
                        raise ValueError(f"unsupported version {doc.get('version')!r}")
                    if isinstance(doc, dict) and isinstance(doc.get("keys"), list):
                        keys = [k for k in doc["keys"] if isinstance(k, dict) and k.get("id") and k.get("hash")]
                        for k in keys:
                            k.pop("may_burn", None)  # v1 -> v2: the permission no longer exists
                except Exception:
                    # Corrupt file: fail closed (no key authenticates) and refuse to overwrite it.
                    keys = []
                    self._corrupt = True
            self._keys = keys
        return self._keys

    def _save(self) -> None:
        if self._corrupt:
            raise KeyStoreError(500, f"{self.path.name} is unreadable; fix or remove it before changing keys")
        keys = self._keys or []
        version = KEYSTORE_VERSION_SCOPE if any(k.get("scope") == "read" for k in keys) else KEYSTORE_VERSION
        _atomic_write_json(self.path, {"version": version, "keys": keys})
        self._last_persist = time.time()
        self._dirty_last_used = False

    def _save_or_undo(self, undo: Callable[[], Any]) -> None:
        """Save a change to the keys. If that fails, take it back in memory too: a key that looks revoked
        but is still active in the file would work again after a restart."""
        try:
            self._save()
        except Exception as exc:
            undo()
            if isinstance(exc, KeyStoreError):
                raise
            raise KeyStoreError(500, "Could not save the keys: the data folder is full or not writable. Nothing was changed") from exc

    @staticmethod
    def public(rec: dict[str, Any]) -> dict[str, Any]:
        prefix = rec.get("prefix", "")
        return {
            "id": rec["id"],
            "name": rec.get("name", ""),
            "where": rec.get("where", ""),
            "type": rec.get("type", "mcp"),
            "scope": rec.get("scope", "full"),
            "prefix": prefix,
            "display": f"{prefix}…",
            "created_at": rec.get("created_at"),
            "last_used_at": rec.get("last_used_at"),
            "revoked": bool(rec.get("revoked")),
            "revoked_at": rec.get("revoked_at"),
        }

    # ── CRUD ──
    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.public(k) for k in sorted(self._load(), key=lambda r: r.get("created_at") or 0, reverse=True)]

    def get(self, key_id: str) -> dict[str, Any]:
        with self._lock:
            for k in self._load():
                if k["id"] == key_id:
                    return k
        raise KeyStoreError(404, "Key not found")

    def create(self, name: Any, where: Any = "", type_: Any = "mcp", scope: Any = "full") -> tuple[dict[str, Any], str]:
        name = str(name or "").strip()
        where = str(where or "").strip()
        if not name:
            raise KeyStoreError(400, "Name is required")
        if len(name) > NAME_MAX:
            raise KeyStoreError(400, f"Name must be at most {NAME_MAX} characters")
        if len(where) > WHERE_MAX:
            raise KeyStoreError(400, f"'Where it's used' must be at most {WHERE_MAX} characters")
        if type_ not in KEY_TYPES:
            raise KeyStoreError(400, "type must be 'mcp' or 'rest'")
        if scope not in KEY_SCOPES:
            raise KeyStoreError(400, "scope must be 'full' or 'read'")
        with self._lock:
            keys = self._load()
            if sum(1 for k in keys if not k.get("revoked")) >= MAX_KEYS:
                raise KeyStoreError(409, f"At most {MAX_KEYS} active keys")
            secret = generate_key()
            rec = {
                "id": "key_" + secrets.token_hex(6),
                "name": name,
                "where": where,
                "type": type_,
                "scope": scope,
                "hash": hash_key(secret),
                "prefix": secret[: len(KEY_PREFIX) + DISPLAY_CHARS],
                "created_at": int(time.time()),
                "last_used_at": None,
                "revoked": False,
                "revoked_at": None,
            }
            keys.append(rec)
            self._save_or_undo(lambda: keys.remove(rec))
            return self.public(rec), secret

    def _change(self, rec: dict[str, Any], new: dict[str, Any]) -> None:
        """Set fields of a live record and save them, or leave it as it was (lock held)."""
        old = dict(rec)

        def undo() -> None:
            rec.clear()
            rec.update(old)

        rec.update(new)
        self._save_or_undo(undo)

    def update(self, key_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        if "may_burn" in changes:
            raise KeyStoreError(400, MAY_BURN_REMOVED)
        allowed = {"name", "where", "scope"}
        unknown = set(changes) - allowed
        if unknown:
            raise KeyStoreError(400, f"Cannot change: {', '.join(sorted(unknown))}")
        with self._lock:
            rec = self.get(key_id)
            if rec.get("revoked"):
                raise KeyStoreError(409, "Key is revoked")
            if "scope" in changes and changes["scope"] not in KEY_SCOPES:
                raise KeyStoreError(400, "scope must be 'full' or 'read'")
            new: dict[str, Any] = {}
            if "name" in changes:
                n = str(changes["name"] or "").strip()
                if not n or len(n) > NAME_MAX:
                    raise KeyStoreError(400, f"Name must be 1-{NAME_MAX} characters")
                new["name"] = n
            if "where" in changes:
                w = str(changes["where"] or "").strip()
                if len(w) > WHERE_MAX:
                    raise KeyStoreError(400, f"'Where it's used' must be at most {WHERE_MAX} characters")
                new["where"] = w
            if "scope" in changes:
                new["scope"] = changes["scope"]
            self._change(rec, new)
            return self.public(rec)

    def revoke(self, key_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self.get(key_id)
            if not rec.get("revoked"):
                self._change(rec, {"revoked": True, "revoked_at": int(time.time())})
            return self.public(rec)

    def delete(self, key_id: str) -> None:
        with self._lock:
            rec = self.get(key_id)
            if not rec.get("revoked"):
                raise KeyStoreError(409, "Revoke the key before deleting it")
            before = self._load()
            self._keys = [k for k in before if k["id"] != key_id]
            self._save_or_undo(lambda: setattr(self, "_keys", before))

    # ── auth ──
    def verify(self, secret: str) -> Optional[dict[str, Any]]:
        """Return the matching record (revoked ones included; caller checks) or None.

        Compares the sha256 against every stored hash with hmac.compare_digest and never
        breaks early, so timing does not reveal which record matched or how close a guess was.
        """
        if not isinstance(secret, str) or not KEY_RE.match(secret):
            return None
        presented = hash_key(secret)
        found: Optional[dict[str, Any]] = None
        with self._lock:
            for rec in self._load():
                if hmac.compare_digest(presented, str(rec.get("hash", ""))):
                    found = rec
        return found

    def touch(self, key_id: str) -> None:
        """Record use. Persisted at most once per LAST_USED_PERSIST_EVERY_S to spare the disk."""
        now = int(time.time())
        with self._lock:
            for rec in self._load():
                if rec["id"] == key_id:
                    first = rec.get("last_used_at") is None
                    rec["last_used_at"] = now
                    self._dirty_last_used = True
                    if first or time.time() - self._last_persist >= LAST_USED_PERSIST_EVERY_S:
                        try:
                            self._save()
                        except Exception:
                            pass
                    return

    def flush(self) -> None:
        with self._lock:
            if self._dirty_last_used:
                self._save()


# ───────────────────────── request actor ─────────────────────────


@dataclass
class Actor:
    """Who is making the current request. None in `current_actor` means the web UI (no key)."""

    source: str  # "mcp" | "rest"
    key: dict[str, Any]
    job_ids: list[str] = field(default_factory=list)
    destructive: bool = False
    # {"request_id", "iso_id", "named_disc", "pin_ok"}: set ONLY by the burn-request approve handler (never from client input).
    # It is what lets a keyed call through the real-burn gate in `POST /api/burn`.
    approved_burn: Optional[dict[str, Any]] = None
    # {"request_id"}: set ONLY by the eject approval path. It is what lets a keyed call through to `POST /api/drive/eject`.
    approved_eject: Optional[dict[str, Any]] = None
    # The id of the running job whose cancel the owner confirmed in a form: set ONLY by the MCP cancel_job tool.
    confirmed_cancel: Optional[str] = None

    @property
    def key_id(self) -> str:
        return self.key["id"]

    @property
    def key_name(self) -> str:
        return self.key.get("name", "")

    @property
    def scope(self) -> str:
        return self.key.get("scope", "full")


current_actor: contextvars.ContextVar[Optional[Actor]] = contextvars.ContextVar("holoburn_actor", default=None)


def parse_bearer(header: Optional[str]) -> Optional[str]:
    if not header:
        return None
    parts = header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


# ───────────────────────── args summary / redaction ─────────────────────────

_SECRET_NAME_RE = re.compile(r"(key|token|secret|passw|auth|cookie|credential|session|(^|_)pin($|_))", re.I)
STR_MAX = 120
LIST_MAX = 5
SUMMARY_MAX = 1000


def _scrub_url(s: str) -> str:
    try:
        u = urlsplit(s)
        if u.scheme not in ("http", "https") or not u.netloc:
            return s
        host = u.hostname or ""
        if u.port:  # raises for a port that is not a number from 0 to 65535
            host = f"{host}:{u.port}"
    except ValueError:
        # Not a readable address, but it can still hold a token: keep nothing of it.
        return "[unreadable URL]" if s.lstrip().lower().startswith(("http:", "https:")) else s
    # Drop userinfo, query and fragment: signed download URLs carry tokens there.
    return urlunsplit((u.scheme, host, u.path, "", ""))


def _summ(value: Any, depth: int) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        if value.startswith(KEY_PREFIX) and KEY_RE.match(value):
            return "[redacted]"
        v = _scrub_url(value)
        return v if len(v) <= STR_MAX else v[: STR_MAX - 1] + "…"
    if isinstance(value, (list, tuple)):
        items = [_summ(v, depth + 1) for v in list(value)[:LIST_MAX]]
        if len(value) > LIST_MAX:
            items.append(f"…+{len(value) - LIST_MAX}")
        return items
    if isinstance(value, dict):
        if depth >= 2:
            return "{…}"
        return {str(k)[:40]: ("[redacted]" if _SECRET_NAME_RE.search(str(k)) else _summ(v, depth + 1)) for k, v in list(value.items())[:20]}
    return f"<{type(value).__name__}>"


def summarize_args(args: Any) -> Any:
    """Small, secret-free summary of call arguments for the activity log."""
    if not args:
        return {}
    try:
        out = _summ(args, 0)
        text = json.dumps(out, ensure_ascii=False, default=str)
    except Exception as exc:  # the log entry matters more than its details: never fail the action itself
        return {"_error": f"details could not be read ({type(exc).__name__})"}
    if len(text) > SUMMARY_MAX:
        return {"_truncated": text[: SUMMARY_MAX - 1] + "…"}
    return out


# ───────────────────────── activity log ─────────────────────────


# Logged actions that take access away or remove protection, and can't be undone.
DESTRUCTIVE_TOOLS = frozenset({
    "assistants.revoke", "assistants.delete",
    "site_auth.remove_password", "site_auth.remove_pin", "site_auth.reset",
})


class ActivityLog:
    """Append-only JSONL with size-based rotation: activity.jsonl, .1 (newer) … .{keep-1} (oldest).

    What a key does without destroying anything (reads, refused and failed calls, ordinary changes) goes to
    activity-keys.jsonl, which rotates on its own: a busy or hostile key cannot push the record of deletes, burns,
    key changes and logins out. `query` reads both as one log."""

    def __init__(self, path: Path, max_bytes: int = 1024 * 1024, keep: int = 5):
        self.path = Path(path)
        self.keys_path = self.path.with_name(f"{self.path.stem}-keys{self.path.suffix}")
        self.max_bytes = max(4096, int(max_bytes))
        self.keep = max(1, int(keep))
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def _files_newest_first(self, path: Path) -> list[Path]:
        files = [path] + [path.with_name(f"{path.name}.{i}") for i in range(1, self.keep)]
        return [f for f in files if f.exists()]

    def _rotate(self, path: Path) -> None:
        oldest = path.with_name(f"{path.name}.{self.keep - 1}")
        if self.keep == 1:
            path.unlink(missing_ok=True)
            return
        oldest.unlink(missing_ok=True)
        for i in range(self.keep - 2, 0, -1):
            src = path.with_name(f"{path.name}.{i}")
            if src.exists():
                os.replace(src, path.with_name(f"{path.name}.{i + 1}"))
        if path.exists():
            os.replace(path, path.with_name(f"{path.name}.1"))

    def append(
        self,
        *,
        source: str,
        tool: str,
        result: str = "ok",
        key_id: Optional[str] = None,
        key_name: Optional[str] = None,
        args: Any = None,
        job_id: Optional[str] = None,
        error: Optional[str] = None,
        destructive: bool = False,
        duration_ms: Optional[int] = None,
        request_id: Optional[str] = None,
        via: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._lock:
            ts = time.time()
            if ts <= self._last_ts:  # strictly increasing so `before` paging never skips/duplicates
                ts = self._last_ts + 1e-6
            self._last_ts = ts
            entry: dict[str, Any] = {
                "ts": round(ts, 6),
                "source": source,
                "key_id": key_id,
                "key_name": key_name,
                "tool": str(tool)[:120],
                "args": summarize_args(args),
                "result": "ok" if result == "ok" else "error",
                "job_id": job_id,
                "destructive": bool(destructive),
            }
            if error:
                entry["error"] = str(error)[:300]
            if duration_ms is not None:
                entry["duration_ms"] = int(duration_ms)
            if request_id:
                entry["request_id"] = str(request_id)[:40]
            if via:  # "elicitation": the user confirmed in the agent's form (M4.6 §11.2)
                entry["via"] = str(via)[:20]
            line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
            path = self.keys_path if source in ("rest", "mcp") and not (destructive and result == "ok") else self.path
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists() and path.stat().st_size + len(line.encode("utf-8")) > self.max_bytes:
                    self._rotate(path)
                with path.open("a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass  # never fail the user's action because the audit log could not be written
            return entry

    @staticmethod
    def _rows_newest_first(files: list[Path]) -> Iterator[dict[str, Any]]:
        for f in files:
            try:
                lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for raw in reversed(lines):
                try:
                    e = json.loads(raw)
                    float(e.get("ts", 0))
                except Exception:
                    continue
                yield e

    def query(
        self,
        key: Optional[str] = None,
        tool: Optional[str] = None,
        source: Optional[str] = None,
        limit: int = 50,
        before: Optional[float] = None,
        destructive: Optional[bool] = None,
    ) -> dict[str, Any]:
        limit = max(1, min(500, int(limit)))
        items: list[dict[str, Any]] = []
        more = False
        with self._lock:
            logs = [self._files_newest_first(p) for p in (self.path, self.keys_path)]
        for e in heapq.merge(*(self._rows_newest_first(files) for files in logs), key=lambda e: -float(e.get("ts", 0))):
            # Judged on read, so entries logged before a tool joined the list count too.
            if e.get("tool") in DESTRUCTIVE_TOOLS and e.get("result") == "ok":
                e["destructive"] = True
            if before is not None and float(e.get("ts", 0)) >= before:
                continue
            if key and e.get("key_id") != key:
                continue
            if tool and e.get("tool") != tool:
                continue
            if source and e.get("source") != source:
                continue
            if destructive is not None and bool(e.get("destructive")) != destructive:
                continue
            if len(items) >= limit:
                more = True
                break
            items.append(e)
        return {"items": items, "next_before": items[-1]["ts"] if more and items else None}


# ───────────────────────── burn requests (M4.5, spec §10.3) ─────────────────────────

BURN_REQUEST_TTL_S = 1800
BURN_REQUEST_MAX_PENDING = 5
BURN_REQUEST_KEEP_TERMINAL = 100
BURN_REQUEST_TERMINAL_MAX_AGE_S = 24 * 3600
BURN_DENY_COOLDOWN_S = 60
BURN_REQUEST_MIN_INTERVAL_S = 30  # one new request per key per 30 s (anti-spam for the owner's approval prompt)
BURN_NOTE_MAX = 200
BURN_REASON_MAX = 200
BURN_TERMINAL = ("approved", "denied", "expired", "superseded")
_BURN_ACTIVE = ("pending", "starting")
# Public shape. `iso_path` and `mtime_ns` (the approval snapshot) and `seq` stay internal.
_BURN_PUBLIC_FIELDS = (
    "id", "status", "created_at", "expires_at", "decided_at", "key_id", "key_name", "key_display", "source",
    "iso_id", "iso_name", "output_name", "library_item_name", "size_bytes", "media_type", "speed", "engine",
    "eject_after", "note", "problems", "warnings", "preview", "last_error", "deny_reason", "job_id",
    "awaiting_agent", "decided_via", "kind", "result", "disc", "disc_note",
)
EJECT_ISO_ID = "__eject__"  # the "ISO" of an eject request: it keys the deny cooldown


class BurnRequestError(KeyStoreError):
    """Burn-request state error (status + detail), mapped to HTTP 4xx / an MCP ToolError."""


class BurnRequestStore:
    """In-memory burn requests waiting for the owner's approval in HoloBurn.

    pending -> starting (transient, while the approve handler calls the burn endpoint) -> approved,
    back to pending (with last_error), or denied. pending -> denied | expired | superseded.
    A request has a `kind`: "burn" (the default) or "eject" (open the drive tray; no ISO, the same approval and
    form). Each key has at most one pending request and one request per 30 s of each kind.
    A request created with `awaiting_agent` (M4.6: the user is answering a confirmation form in
    the agent) is pending but hidden from HoloBurn's pending list and count until
    `release_to_studio`; it still counts toward the global limit.
    Expiry is lazy: every access first expires overdue requests and reports each one to
    `on_expire` (called outside the lock). No timer task. A restart drops everything.
    """

    def __init__(self, on_expire: Optional[Any] = None, clock: Optional[Any] = None):
        self._lock = threading.Lock()
        self._reqs: dict[str, dict[str, Any]] = {}
        self._denied: dict[tuple[str, str], float] = {}  # (key_id, iso_id) -> time of the owner's deny
        self._last_create: dict[str, float] = {}  # key_id -> time of the key's last new request
        self._seq = 0
        self.on_expire = on_expire
        self.clock = clock or time.time

    # ── helpers (lock held) ──
    def _now(self) -> float:
        return float(self.clock())

    def _sweep(self) -> list[dict[str, Any]]:
        now = self._now()
        expired = []
        for r in self._reqs.values():
            if r["status"] == "pending" and now >= r["expires_at"]:
                r["status"] = "expired"
                r["decided_at"] = r["expires_at"]
                expired.append(self.public(r))
        # Prune: terminal requests older than 24 h, and all but the newest 100 terminal ones.
        terminal = [r for r in self._reqs.values() if r["status"] in BURN_TERMINAL]
        drop = {r["id"] for r in terminal if now - (r.get("decided_at") or r["created_at"]) > BURN_REQUEST_TERMINAL_MAX_AGE_S}
        keep = sorted((r for r in terminal if r["id"] not in drop), key=lambda r: r["seq"], reverse=True)
        drop.update(r["id"] for r in keep[BURN_REQUEST_KEEP_TERMINAL:])
        for rid in drop:
            del self._reqs[rid]
        self._denied = {k: t for k, t in self._denied.items() if now - t < BURN_DENY_COOLDOWN_S}
        self._last_create = {k: t for k, t in self._last_create.items() if now - t < BURN_REQUEST_MIN_INTERVAL_S}
        return expired

    def _call(self, fn: Any) -> Any:
        exc: Optional[BaseException] = None
        result = None
        with self._lock:
            expired = self._sweep()
            try:
                result = fn()
            except BaseException as e:  # re-raised below, after the expiry callbacks
                exc = e
        for r in expired:
            if self.on_expire is not None:
                try:
                    self.on_expire(r)
                except Exception:
                    pass
        if exc is not None:
            raise exc
        return result

    def _get(self, request_id: str) -> dict[str, Any]:
        r = self._reqs.get(str(request_id or ""))
        if r is None:
            raise BurnRequestError(404, "Burn request not found (HoloBurn restarted or it expired); request again")
        return r

    @staticmethod
    def public(r: dict[str, Any]) -> dict[str, Any]:
        out = {k: r.get(k) for k in _BURN_PUBLIC_FIELDS}
        for k in ("created_at", "expires_at", "decided_at"):
            if out[k] is not None:
                out[k] = int(out[k])
        out["problems"] = list(r.get("problems") or [])
        out["warnings"] = list(r.get("warnings") or [])
        return out

    # ── API ──
    def create(self, *, key: dict[str, Any], source: str, snapshot: dict[str, Any], awaiting_agent: bool = False,
               kind: str = "burn") -> dict[str, Any]:
        """New pending request for `key`. Supersedes the key's older pending one. At most one per key per 30 s."""

        def do() -> dict[str, Any]:
            now = self._now()
            kid = key["id"]
            iso_id = str(snapshot["iso_id"]) if kind == "burn" else EJECT_ISO_ID
            rate_key = kid if kind == "burn" else f"{kid}:{kind}"
            t = self._denied.get((kid, iso_id))
            if t is not None and now - t < BURN_DENY_COOLDOWN_S:
                what = "burn" if kind == "burn" else "eject"
                raise BurnRequestError(409, f"The owner denied this {what} {max(0, int(now - t))} s ago; ask the user before requesting again")
            last = self._last_create.get(rate_key)
            if last is not None and now - last < BURN_REQUEST_MIN_INTERVAL_S:
                wait = max(1, int(BURN_REQUEST_MIN_INTERVAL_S - (now - last) + 0.999))
                raise BurnRequestError(
                    429,
                    f"This key requested {'a burn' if kind == 'burn' else 'an eject'} {max(0, int(now - last))} s ago (one request per {BURN_REQUEST_MIN_INTERVAL_S} s). "
                    f"Wait {wait} s and ask the user before requesting again; meanwhile check the status of the request you already made",
                )
            mine = [r for r in self._reqs.values() if r["key_id"] == kid and r["status"] == "pending" and r.get("kind", "burn") == kind]
            active = sum(1 for r in self._reqs.values() if r["status"] in _BURN_ACTIVE)
            if active - len(mine) >= BURN_REQUEST_MAX_PENDING:
                raise BurnRequestError(429, f"{BURN_REQUEST_MAX_PENDING} burn requests are already waiting for the owner")
            for r in mine:
                r["status"] = "superseded"
                r["decided_at"] = now
            rid = "br_" + secrets.token_hex(5)
            while rid in self._reqs:
                rid = "br_" + secrets.token_hex(5)
            self._seq += 1
            prefix = key.get("prefix", "")
            rec: dict[str, Any] = {
                "id": rid, "seq": self._seq, "status": "pending", "kind": kind, "result": None,
                "created_at": now, "expires_at": now + BURN_REQUEST_TTL_S, "decided_at": None,
                "key_id": kid, "key_name": key.get("name", ""), "key_display": f"{prefix}…", "source": source,
                "iso_id": iso_id,
                "iso_name": snapshot.get("iso_name"),
                "output_name": snapshot.get("output_name"),
                "library_item_name": snapshot.get("library_item_name"),
                "size_bytes": snapshot.get("size_bytes"),
                "media_type": snapshot.get("media_type"),
                "speed": snapshot.get("speed"),
                "engine": snapshot.get("engine"),
                "eject_after": snapshot.get("eject_after"),
                "disc": snapshot.get("disc"),
                "disc_note": snapshot.get("disc_note"),
                "note": (str(snapshot.get("note") or "")[:BURN_NOTE_MAX]) or None,
                "problems": [str(p)[:300] for p in (snapshot.get("problems") or [])][:10],
                "warnings": [str(w)[:300] for w in (snapshot.get("warnings") or [])][:10],
                "preview": snapshot.get("preview"),  # first output preview PNG filename, for the approval modal
                "last_error": None, "deny_reason": None, "job_id": None,
                "awaiting_agent": bool(awaiting_agent), "decided_via": None,
                # internal approval snapshot: approve re-checks the ISO is exactly this file
                "iso_path": str(snapshot.get("iso_path") or ""),
                "mtime_ns": snapshot.get("mtime_ns"),
                "named_disc": snapshot.get("named_disc"),  # ... and burn_iso that the drive still holds this disc
            }
            self._reqs[rid] = rec
            self._last_create[rate_key] = now
            return self.public(rec)

        return self._call(do)

    def get(self, request_id: str) -> Optional[dict[str, Any]]:
        """Internal record copy (includes the snapshot fields) or None."""

        def do() -> Optional[dict[str, Any]]:
            r = self._reqs.get(str(request_id or ""))
            return dict(r) if r is not None else None

        return self._call(do)

    def list(self, status: str = "pending", limit: int = 50, key_id: Optional[str] = None) -> list[dict[str, Any]]:
        """Public requests, newest first. status: "pending" or "all"."""
        limit = max(1, min(100, int(limit)))

        def do() -> list[dict[str, Any]]:
            rs = sorted(self._reqs.values(), key=lambda r: r["seq"], reverse=True)
            if status == "pending":
                rs = [r for r in rs if r["status"] == "pending" and not r.get("awaiting_agent")]
            if key_id is not None:
                rs = [r for r in rs if r["key_id"] == key_id]
            return [self.public(r) for r in rs[:limit]]

        return self._call(do)

    def waiting_iso_paths(self) -> set[str]:
        """The ISO files that a burn request still needs: it waits for the owner, or is being approved right now."""
        return self._call(lambda: {r["iso_path"] for r in self._reqs.values() if r["status"] in _BURN_ACTIVE and r["iso_path"]})

    def pending_count(self) -> int:
        return self._call(lambda: sum(1 for r in self._reqs.values() if r["status"] == "pending" and not r.get("awaiting_agent")))

    def release_to_studio(self, request_id: str) -> Optional[dict[str, Any]]:
        """Hand a request the agent's form left unanswered to HoloBurn (awaiting_agent -> false). Idempotent."""

        def do() -> Optional[dict[str, Any]]:
            r = self._reqs.get(str(request_id or ""))
            if r is None:
                return None
            if r["status"] in _BURN_ACTIVE:
                r["awaiting_agent"] = False
            return self.public(r)

        return self._call(do)

    def begin_approve(self, request_id: str) -> dict[str, Any]:
        """pending -> starting. Returns the internal record copy for the approve handler."""

        def do() -> dict[str, Any]:
            r = self._get(request_id)
            if r["status"] != "pending":
                raise BurnRequestError(409, f"Request is {r['status']}")
            r["status"] = "starting"
            return dict(r)

        return self._call(do)

    def finish_approved(self, request_id: str, job_id: Optional[str], via: str = "studio",
                        result: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            r = self._get(request_id)
            r.update(status="approved", job_id=job_id, decided_at=self._now(), last_error=None, decided_via=via,
                     awaiting_agent=False, result=result)
            return self.public(r)

        return self._call(do)

    def finish_retry(self, request_id: str, error: str) -> dict[str, Any]:
        """starting -> pending with last_error (the endpoint refused; the owner can fix it and retry)."""

        def do() -> dict[str, Any]:
            r = self._get(request_id)
            r["last_error"] = str(error)[:300]
            r["awaiting_agent"] = False  # the endpoint refused: the owner fixes it and approves in HoloBurn
            newer = any(o["key_id"] == r["key_id"] and o["status"] == "pending" and o["seq"] > r["seq"]
                        and o.get("kind", "burn") == r.get("kind", "burn") for o in self._reqs.values())
            if newer:  # keep "one pending request per key": the key asked again meanwhile
                r.update(status="superseded", decided_at=self._now())
            else:
                r["status"] = "pending"
            return self.public(r)

        return self._call(do)

    def finish_denied(self, request_id: str, reason: str, via: str = "studio") -> dict[str, Any]:
        """starting -> denied by the approve handler (key revoked, ISO changed). No cooldown."""

        def do() -> dict[str, Any]:
            r = self._get(request_id)
            r.update(status="denied", deny_reason=str(reason)[:BURN_REASON_MAX], decided_at=self._now(), decided_via=via,
                     awaiting_agent=False)
            return self.public(r)

        return self._call(do)

    def deny_for_key(self, key_id: str, reason: str) -> list[dict[str, Any]]:
        """The key was revoked or set to Read Only: deny what it still asks for. No cooldown. One that is
        being approved right now ("starting") is left to the approve handler, which checks the key itself."""

        def do() -> list[dict[str, Any]]:
            now = self._now()
            mine = [r for r in self._reqs.values() if r["key_id"] == key_id and r["status"] == "pending"]
            for r in mine:
                r.update(status="denied", deny_reason=str(reason)[:BURN_REASON_MAX], decided_at=now, decided_via="studio",
                         awaiting_agent=False)
            return [self.public(r) for r in mine]

        return self._call(do)

    def deny(self, request_id: str, reason: Optional[str] = None, via: str = "studio") -> dict[str, Any]:
        """The owner clicked Deny (or the user declined in the agent's form): pending -> denied, and the
        key/ISO pair cools down for 60 s."""

        def do() -> dict[str, Any]:
            r = self._get(request_id)
            if r["status"] != "pending":
                raise BurnRequestError(409, f"Request is {r['status']}")
            now = self._now()
            r.update(status="denied", deny_reason=(str(reason or "")[:BURN_REASON_MAX] or None), decided_at=now, decided_via=via,
                     awaiting_agent=False)
            self._denied[(r["key_id"], r["iso_id"])] = now
            return self.public(r)

        return self._call(do)
