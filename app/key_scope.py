"""Read-only key scope (spec §11.4): which REST requests a `scope: "read"` key may make.

A read key may use GET/HEAD, plus any non-GET route whose PARITY entry names a read-only MCP tool
(today only `POST /api/preview/zoetrope`, which is `view(zoetrope_preview)`).
"""

from __future__ import annotations

import re
from typing import Any

try:
    from mcp_tools import PARITY
except ImportError:  # pragma: no cover - package-style import
    from app.mcp_tools import PARITY

READ_METHODS = ("GET", "HEAD")


def read_post_routes(routes: Any, tools: dict[str, Any]) -> list[tuple[str, "re.Pattern[str]"]]:
    """(method, path_regex) of non-GET routes that map to a read-only tool."""
    out: list[tuple[str, re.Pattern[str]]] = []
    for route in routes:
        regex = getattr(route, "path_regex", None)
        methods = getattr(route, "methods", None)
        if regex is None or not methods:
            continue
        for method in methods:
            if method in READ_METHODS:
                continue
            tool = tools.get(PARITY.get(f"{method} {route.path}", ""))
            if tool is not None and tool.read_only:
                out.append((method, regex))
    return out


def rest_allowed(ctx: Any, asgi_scope: dict[str, Any], key: dict[str, Any]) -> bool:
    """True when `key` may make this request. Full keys always may (other checks apply elsewhere)."""
    if key.get("scope", "full") != "read":
        return True
    method = asgi_scope.get("method", "GET")
    if method in READ_METHODS:
        return True
    allow = getattr(ctx, "read_post_allow", None)
    if allow is None:
        app = asgi_scope.get("app")
        allow = read_post_routes(getattr(app, "routes", []), ctx.mcp.tools)
        ctx.read_post_allow = allow
    path = asgi_scope.get("path", "")
    return any(m == method and rx.match(path) for m, rx in allow)
