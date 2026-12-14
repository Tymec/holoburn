"""MCP sessions and server->client elicitation (M4.6, docs/specs/assistants.md §11.1). Stdlib only.

- A single `initialize` creates a session (`Mcp-Session-Id`). The session remembers whether the client
  declared form elicitation; it belongs to the key that created it. Unknown, expired or foreign ids are
  served statelessly (no session, no forms), which fails safe: a burn then needs approval in HoloBurn.
- A `tools/call` POST in a session with elicitation runs with a `CallContext` in `current_call`. When the
  tool calls `elicit()`, the request goes into the call's outbox, the route upgrades the POST response to
  `text/event-stream` and streams it; the client's answer arrives on a separate POST and is handed to the
  waiting future by `SessionStore.resolve`.
- No background tasks: every wait lives inside an open request, and the session sweep is lazy.
  Everything runs in the single uvicorn worker's event loop.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Optional

MCP_SESSION_IDLE_S = 1800
MCP_SESSION_MAX = 100
MCP_SESSION_MAX_PER_KEY = 10
ELICIT_TIMEOUT_S = 600
SSE_KEEPALIVE_S = 15
ELICIT_MAX_OPEN = 4
ELICIT_CONTENT_MAX = 4096
OUTBOX_MAX = 8
ELICIT_VERSIONS = ("2025-06-18", "2025-11-25")
CLIENT_NAME_MAX = 80
CLIENT_VERSION_MAX = 40
# The one choice of our confirmation form. T3 Code shows a form only when every required field has a
# choice like this; a required checkbox it cancels without showing anything.
CONFIRM_VALUE = "approve"


class ElicitUnavailable(Exception):
    """No form can be shown: no upgradeable call, no elicitation support, or too many forms open."""


class ElicitBusy(ElicitUnavailable):
    """This key already has a form open (in any session)."""


class ElicitTimeout(Exception):
    """The user did not answer within ELICIT_TIMEOUT_S."""


class ElicitClientGone(Exception):
    """The client disconnected, dropped the session, or cancelled the tool call."""


class ElicitError(Exception):
    """The client answered the elicitation request with a JSON-RPC error."""

    def __init__(self, code: Any, message: Any):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = str(message)[:300]


@dataclass
class ElicitResult:
    action: str  # accept | decline | cancel
    content: Optional[dict[str, Any]] = None

    @property
    def confirmed(self) -> bool:
        """Exactly accept with content.confirm == CONFIRM_VALUE (spec §11.1.4)."""
        return self.action == "accept" and isinstance(self.content, dict) and self.content.get("confirm") == CONFIRM_VALUE


_GONE = object()  # set as a pending future's result when its session is dropped


@dataclass
class Session:
    id: str
    key_id: str
    protocol_version: str
    elicitation: bool
    client_name: str
    client_version: str
    created: float
    seen: float
    calls: dict[Any, "CallContext"] = field(default_factory=dict)  # rpc id -> call
    pending: dict[str, asyncio.Future] = field(default_factory=dict)  # elicitation id -> future


@dataclass
class CallContext:
    store: "SessionStore"
    session: Session
    rpc_id: Any
    progress_token: Any = None
    outbox: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=OUTBOX_MAX))
    gone: asyncio.Event = field(default_factory=asyncio.Event)
    waiting: bool = False  # an elicitation of this call is waiting for the user's answer
    via: Optional[str] = None  # "elicitation" once the user confirmed in a form (Activity `via`)


@dataclass
class Transport:
    """Per-POST transport state for handle_message (set by the /mcp route)."""

    store: "SessionStore"
    key_id: str
    session: Optional[Session]
    can_create: bool  # a single (non-batch) message: initialize may create a session
    created: Optional[Session] = None


current_call: contextvars.ContextVar[Optional[CallContext]] = contextvars.ContextVar("mcp_call", default=None)
current_transport: contextvars.ContextVar[Optional[Transport]] = contextvars.ContextVar("mcp_transport", default=None)


def elicitation_supported(protocol_version: str, capabilities: Any) -> bool:
    """Form elicitation: a 2025-06-18/2025-11-25 session whose `capabilities.elicitation` is {} or has `form`."""
    if protocol_version not in ELICIT_VERSIONS or not isinstance(capabilities, dict):
        return False
    el = capabilities.get("elicitation")
    return isinstance(el, dict) and (not el or "form" in el)


def _clean(value: Any, limit: int) -> str:
    s = value if isinstance(value, str) else ""
    return "".join(ch for ch in s if ch.isprintable())[:limit]


class SessionStore:
    def __init__(self, clock: Any = None):
        self.clock = clock or time.monotonic
        self._sessions: dict[str, Session] = {}
        self._open: dict[str, tuple[str, str]] = {}  # elicitation id -> (key_id, kind), server-wide

    def __len__(self) -> int:
        return len(self._sessions)

    # ── sessions ──
    def create(self, key_id: str, protocol_version: str, params: Any) -> Session:
        params = params if isinstance(params, dict) else {}
        info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
        now = float(self.clock())
        sid = secrets.token_urlsafe(32)
        while sid in self._sessions:
            sid = secrets.token_urlsafe(32)
        s = Session(id=sid, key_id=key_id, protocol_version=protocol_version,
                    elicitation=elicitation_supported(protocol_version, params.get("capabilities")),
                    client_name=_clean(info.get("name"), CLIENT_NAME_MAX), client_version=_clean(info.get("version"), CLIENT_VERSION_MAX),
                    created=now, seen=now)
        self.sweep()
        mine = sorted((x for x in self._sessions.values() if x.key_id == key_id and not x.pending), key=lambda x: x.seen)
        while mine and sum(1 for x in self._sessions.values() if x.key_id == key_id) >= MCP_SESSION_MAX_PER_KEY:
            self._drop(mine.pop(0))
        if len(self._sessions) >= MCP_SESSION_MAX:
            lru = sorted((x for x in self._sessions.values() if not x.pending), key=lambda x: x.seen)
            while lru and len(self._sessions) >= MCP_SESSION_MAX:
                self._drop(lru.pop(0))
        self._sessions[sid] = s
        return s

    def get(self, sid: Optional[str], key_id: str) -> Optional[Session]:
        """The key's live session with this id (refreshes `seen`), else None: served statelessly."""
        if not sid:
            return None
        s = self._sessions.get(sid)
        if s is None or s.key_id != key_id:
            return None
        if float(self.clock()) - s.seen > MCP_SESSION_IDLE_S and not s.pending:
            self._drop(s)
            return None
        s.seen = float(self.clock())
        return s

    def sweep(self) -> None:
        """Lazy: drop sessions idle for MCP_SESSION_IDLE_S (never one with an open form)."""
        now = float(self.clock())
        for s in [x for x in self._sessions.values() if now - x.seen > MCP_SESSION_IDLE_S and not x.pending]:
            self._drop(s)

    def drop(self, sid: Optional[str], key_id: str) -> bool:
        s = self._sessions.get(sid or "")
        if s is None or s.key_id != key_id:
            return False
        self._drop(s)
        return True

    def drop_key(self, key_id: str) -> int:
        mine = [s for s in self._sessions.values() if s.key_id == key_id]
        for s in mine:
            self._drop(s)
        return len(mine)

    def _drop(self, s: Session) -> None:
        """Remove the session; its open forms resolve as "client gone"."""
        self._sessions.pop(s.id, None)
        for call in list(s.calls.values()):
            call.gone.set()
        for fut in list(s.pending.values()):
            if not fut.done():
                fut.set_result(_GONE)

    # ── open elicitations ──
    def open_count(self) -> int:
        return len(self._open)

    def key_open_kind(self, key_id: str) -> Optional[str]:
        """The kind ("burn", "delete", ...) of this key's open form, or None."""
        for kid, kind in self._open.values():
            if kid == key_id:
                return kind
        return None

    # ── the client's answers ──
    def resolve(self, session: Optional[Session], msg: dict[str, Any]) -> bool:
        """Hand a client response to the waiting elicit(). Unknown, foreign or late answers are dropped."""
        if session is None or self._sessions.get(session.id) is not session:
            return False
        rid = msg.get("id")
        fut = session.pending.get(rid) if isinstance(rid, str) else None
        if fut is None or fut.done():
            return False
        fut.set_result(msg)
        return True

    def cancel_call(self, session: Optional[Session], request_id: Any) -> bool:
        """notifications/cancelled from the client: the user abandoned this tool call."""
        if session is None or not _hashable_id(request_id):
            return False
        call = session.calls.get(request_id)
        if call is None:
            return False
        call.gone.set()
        return True


def _hashable_id(v: Any) -> bool:
    return isinstance(v, (str, int)) and not isinstance(v, bool)


def can_elicit() -> bool:
    """True when a form can be shown now: an upgradeable call in a session with elicitation, no other form
    open for this key, and fewer than ELICIT_MAX_OPEN open server-wide."""
    call = current_call.get()
    if call is None or not call.session.elicitation or call.gone.is_set():
        return False
    return call.store.key_open_kind(call.session.key_id) is None and call.store.open_count() < ELICIT_MAX_OPEN


def _put(call: CallContext, msg: Any) -> bool:
    try:
        call.outbox.put_nowait(msg)
        return True
    except asyncio.QueueFull:
        return False


def _result(msg: Any) -> ElicitResult:
    if "error" in msg:
        err = msg.get("error") if isinstance(msg.get("error"), dict) else {}
        raise ElicitError(err.get("code"), err.get("message", ""))
    res = msg.get("result")
    if not isinstance(res, dict):
        return ElicitResult("cancel")
    action = res.get("action")
    if action not in ("accept", "decline", "cancel"):
        return ElicitResult("cancel")
    if action != "accept":
        return ElicitResult(action)
    content = res.get("content")
    if not isinstance(content, dict):
        return ElicitResult("cancel")
    try:
        if len(json.dumps(content, ensure_ascii=False, default=str).encode("utf-8")) > ELICIT_CONTENT_MAX:
            return ElicitResult("cancel")
    except (TypeError, ValueError):
        return ElicitResult("cancel")
    return ElicitResult("accept", content)


async def elicit(message: str, schema: dict[str, Any], *, timeout_s: Optional[float] = None, kind: str = "other") -> ElicitResult:
    """Ask the user in a form (elicitation/create) and wait for the answer.

    Raises ElicitUnavailable (ElicitBusy when this key has a form open), ElicitTimeout,
    ElicitClientGone or ElicitError. `timeout_s` defaults to ELICIT_TIMEOUT_S at call time.
    """
    call = current_call.get()
    if call is None:
        raise ElicitUnavailable("no upgradeable call")
    s, store = call.session, call.store
    if not s.elicitation:
        raise ElicitUnavailable("the client does not support forms")
    if store.key_open_kind(s.key_id) is not None:
        raise ElicitBusy("another form is open for this key")
    if store.open_count() >= ELICIT_MAX_OPEN:
        raise ElicitUnavailable("too many forms are open")
    if call.gone.is_set():
        raise ElicitClientGone()
    eid = "el_" + secrets.token_hex(8)
    params: dict[str, Any] = {"message": message, "requestedSchema": schema}
    if s.protocol_version == "2025-11-25":
        params["mode"] = "form"
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    s.pending[eid] = fut
    store._open[eid] = (s.key_id, kind)
    call.waiting = True
    gone_waiter: Optional[asyncio.Future] = None
    try:
        if not _put(call, {"jsonrpc": "2.0", "id": eid, "method": "elicitation/create", "params": params}):
            raise ElicitUnavailable("outbox full")
        gone_waiter = asyncio.ensure_future(call.gone.wait())
        timeout = ELICIT_TIMEOUT_S if timeout_s is None else timeout_s
        await asyncio.wait({fut, gone_waiter}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if fut.done():  # an answer wins over a disconnect that arrived in the same loop turn
            msg = fut.result()
            if msg is _GONE:
                raise ElicitClientGone()
            return _result(msg)
        if call.gone.is_set():
            raise ElicitClientGone()
        _put(call, {"jsonrpc": "2.0", "method": "notifications/cancelled",
                    "params": {"requestId": eid, "reason": f"No answer within {_minutes(timeout)}"}})
        raise ElicitTimeout()
    finally:
        call.waiting = False
        if gone_waiter is not None and not gone_waiter.done():
            gone_waiter.cancel()
        s.pending.pop(eid, None)
        store._open.pop(eid, None)
        if not fut.done():
            fut.cancel()


def _minutes(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        m = int(seconds // 60)
        return f"{m} minute{'s' if m != 1 else ''}"
    return f"{seconds:g} seconds"


def confirm_schema(title: str, description: str) -> dict[str, Any]:
    """Our form is always one required choice with one option and no default (spec §11.1.4)."""
    return {"type": "object",
            "properties": {"confirm": {"type": "string", "title": title, "description": description,
                                       "enum": [CONFIRM_VALUE], "enumNames": [title]}},
            "required": ["confirm"]}


def clean_text(text: str, limit: int = 1000) -> str:
    """Form message text: strip control characters except newlines, cap the length."""
    out = "".join(ch for ch in str(text) if ch == "\n" or ch.isprintable())
    return out if len(out) <= limit else out[: limit - 1] + "…"


__all__ = [
    "CallContext", "ElicitBusy", "ElicitClientGone", "ElicitError", "ElicitResult", "ElicitTimeout", "ElicitUnavailable",
    "Session", "SessionStore", "Transport", "can_elicit", "clean_text", "confirm_schema", "current_call",
    "current_transport", "elicit", "elicitation_supported",
]
