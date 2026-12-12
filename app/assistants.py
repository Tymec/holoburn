"""Assistant keys, request actor context, and the activity (audit) log.

Pure stdlib so it can be unit-tested without FastAPI. See docs/specs/assistants.md.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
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
    """`/data/assistants.json`: {"version": 1, "keys": [record, ...]}.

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
                    if isinstance(doc, dict) and isinstance(doc.get("keys"), list):
                        keys = [k for k in doc["keys"] if isinstance(k, dict) and k.get("id") and k.get("hash")]
                except Exception:
                    # Corrupt file: fail closed (no key authenticates) and refuse to overwrite it.
                    keys = []
                    self._corrupt = True
            self._keys = keys
        return self._keys

    def _save(self) -> None:
        if self._corrupt:
            raise KeyStoreError(500, f"{self.path.name} is unreadable; fix or remove it before changing keys")
        _atomic_write_json(self.path, {"version": 1, "keys": self._keys or []})
        self._last_persist = time.time()
        self._dirty_last_used = False

    @staticmethod
    def public(rec: dict[str, Any]) -> dict[str, Any]:
        prefix = rec.get("prefix", "")
        return {
            "id": rec["id"],
            "name": rec.get("name", ""),
            "where": rec.get("where", ""),
            "type": rec.get("type", "mcp"),
            "prefix": prefix,
            "display": f"{prefix}…",
            "created_at": rec.get("created_at"),
            "last_used_at": rec.get("last_used_at"),
            "may_burn": bool(rec.get("may_burn")),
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

    def create(self, name: Any, where: Any = "", type_: Any = "mcp", may_burn: Any = False) -> tuple[dict[str, Any], str]:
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
        if not isinstance(may_burn, bool):
            raise KeyStoreError(400, "may_burn must be a boolean")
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
                "hash": hash_key(secret),
                "prefix": secret[: len(KEY_PREFIX) + DISPLAY_CHARS],
                "created_at": int(time.time()),
                "last_used_at": None,
                "may_burn": may_burn,
                "revoked": False,
                "revoked_at": None,
            }
            keys.append(rec)
            self._save()
            return self.public(rec), secret

    def update(self, key_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        allowed = {"name", "where", "may_burn"}
        unknown = set(changes) - allowed
        if unknown:
            raise KeyStoreError(400, f"Cannot change: {', '.join(sorted(unknown))}")
        with self._lock:
            rec = self.get(key_id)
            if rec.get("revoked"):
                raise KeyStoreError(409, "Key is revoked")
            if "name" in changes:
                n = str(changes["name"] or "").strip()
                if not n or len(n) > NAME_MAX:
                    raise KeyStoreError(400, f"Name must be 1-{NAME_MAX} characters")
                rec["name"] = n
            if "where" in changes:
                w = str(changes["where"] or "").strip()
                if len(w) > WHERE_MAX:
                    raise KeyStoreError(400, f"'Where it's used' must be at most {WHERE_MAX} characters")
                rec["where"] = w
            if "may_burn" in changes:
                if not isinstance(changes["may_burn"], bool):
                    raise KeyStoreError(400, "may_burn must be a boolean")
                rec["may_burn"] = changes["may_burn"]
            self._save()
            return self.public(rec)

    def revoke(self, key_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self.get(key_id)
            if not rec.get("revoked"):
                rec["revoked"] = True
                rec["revoked_at"] = int(time.time())
                rec["may_burn"] = False
                self._save()
            return self.public(rec)

    def delete(self, key_id: str) -> None:
        with self._lock:
            rec = self.get(key_id)
            if not rec.get("revoked"):
                raise KeyStoreError(409, "Revoke the key before deleting it")
            self._keys = [k for k in self._load() if k["id"] != key_id]
            self._save()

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

    @property
    def key_id(self) -> str:
        return self.key["id"]

    @property
    def key_name(self) -> str:
        return self.key.get("name", "")

    @property
    def may_burn(self) -> bool:
        return bool(self.key.get("may_burn")) and not self.key.get("revoked")


current_actor: contextvars.ContextVar[Optional[Actor]] = contextvars.ContextVar("holodisc_actor", default=None)


def parse_bearer(header: Optional[str]) -> Optional[str]:
    if not header:
        return None
    parts = header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


# ───────────────────────── args summary / redaction ─────────────────────────

_SECRET_NAME_RE = re.compile(r"(key|token|secret|passw|auth|cookie|credential|session)", re.I)
STR_MAX = 120
LIST_MAX = 5
SUMMARY_MAX = 1000


def _scrub_url(s: str) -> str:
    try:
        u = urlsplit(s)
    except ValueError:
        return s
    if u.scheme not in ("http", "https") or not u.netloc:
        return s
    host = u.hostname or ""
    if u.port:
        host = f"{host}:{u.port}"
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
    out = _summ(args, 0)
    text = json.dumps(out, ensure_ascii=False, default=str)
    if len(text) > SUMMARY_MAX:
        return {"_truncated": text[: SUMMARY_MAX - 1] + "…"}
    return out


# ───────────────────────── activity log ─────────────────────────


class ActivityLog:
    """Append-only JSONL with size-based rotation: activity.jsonl, .1 (newer) … .{keep-1} (oldest)."""

    def __init__(self, path: Path, max_bytes: int = 1024 * 1024, keep: int = 5):
        self.path = Path(path)
        self.max_bytes = max(4096, int(max_bytes))
        self.keep = max(1, int(keep))
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def _files_newest_first(self) -> list[Path]:
        files = [self.path] + [self.path.with_name(f"{self.path.name}.{i}") for i in range(1, self.keep)]
        return [f for f in files if f.exists()]

    def _rotate(self) -> None:
        oldest = self.path.with_name(f"{self.path.name}.{self.keep - 1}")
        if self.keep == 1:
            self.path.unlink(missing_ok=True)
            return
        oldest.unlink(missing_ok=True)
        for i in range(self.keep - 2, 0, -1):
            src = self.path.with_name(f"{self.path.name}.{i}")
            if src.exists():
                os.replace(src, self.path.with_name(f"{self.path.name}.{i + 1}"))
        if self.path.exists():
            os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))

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
            line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.exists() and self.path.stat().st_size + len(line.encode("utf-8")) > self.max_bytes:
                    self._rotate()
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass  # never fail the user's action because the audit log could not be written
            return entry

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
            files = self._files_newest_first()
        for f in files:
            try:
                lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for raw in reversed(lines):
                try:
                    e = json.loads(raw)
                except Exception:
                    continue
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
            if more:
                break
        return {"items": items, "next_before": items[-1]["ts"] if more and items else None}
