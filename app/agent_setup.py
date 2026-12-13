"""Per-agent MCP setup snippets for the "+ New key" dialog (spec: assistants.md §10.4).

Presentation only: the agent is never stored on the key. Templates are plain strings with
{{URL}}, {{SECRET}} and {{SERVER}} tokens filled by str.replace (str.format would clash with
JSON braces).
"""

from __future__ import annotations

import json
import re
from typing import Any

SERVER_NAME = "holodisc"
AGENT_IDS = ("claude_code", "codex", "gemini_cli", "cursor", "vscode", "antigravity", "other")
DEFAULT_AGENT = "claude_code"

# The URL comes from Host / X-Forwarded-* headers, so it must not be able to carry shell syntax.
_URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/mcp$")
_UNSAFE_NOTE = "Set HOLODISC_PUBLIC_URL to this Studio's https URL to get a ready-made command"


def _json(obj: Any) -> str:
    return json.dumps(obj, indent=2)


_BEARER = {"Authorization": "Bearer {{SECRET}}"}

_TEMPLATES: dict[str, dict[str, Any]] = {
    "claude_code": {
        "label": "Claude Code", "kind": "command", "language": "shell", "path": None,
        "text": 'claude mcp add --transport http {{SERVER}} {{URL}} --header "Authorization: Bearer {{SECRET}}"',
        "notes": [], "docs_url": None,
    },
    "codex": {
        "label": "Codex", "kind": "file", "language": "toml", "path": "~/.codex/config.toml",
        "text": '[mcp_servers.{{SERVER}}]\nurl = "{{URL}}"\nhttp_headers = { "Authorization" = "Bearer {{SECRET}}" }',
        "notes": [
            "`codex mcp add` has no header flag, so edit the file.",
            'To keep the key out of the file, use `bearer_token_env_var = "HOLODISC_KEY"` and `export HOLODISC_KEY=…` instead.',
        ],
        "docs_url": "https://developers.openai.com/codex/mcp",
    },
    "gemini_cli": {
        "label": "Gemini CLI", "kind": "command", "language": "shell", "path": None,
        "text": 'gemini mcp add -s user -t http -H "Authorization: Bearer {{SECRET}}" {{SERVER}} {{URL}}',
        "notes": ["Drop `-s user` to add it to this project only (`.gemini/settings.json`)."],
        "docs_url": "https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md",
    },
    "cursor": {
        "label": "Cursor", "kind": "file", "language": "json", "path": "~/.cursor/mcp.json",
        "text": _json({"mcpServers": {"{{SERVER}}": {"url": "{{URL}}", "headers": _BEARER}}}),
        "notes": ["Use `.cursor/mcp.json` for one project. Merge into `mcpServers` if the file exists."],
        "docs_url": "https://cursor.com/docs/context/mcp",
    },
    "vscode": {
        "label": "VS Code", "kind": "file", "language": "json", "path": ".vscode/mcp.json",
        "text": _json({"servers": {"{{SERVER}}": {"type": "http", "url": "{{URL}}", "headers": _BEARER}}}),
        "notes": ["Or run *MCP: Open User Configuration* to add it for all workspaces. Merge into `servers` if the file exists."],
        "docs_url": "https://code.visualstudio.com/docs/copilot/customization/mcp-servers",
    },
    "antigravity": {
        "label": "Antigravity", "kind": "file", "language": "json", "path": "~/.gemini/config/mcp_config.json",
        "text": _json({"mcpServers": {"{{SERVER}}": {"serverUrl": "{{URL}}", "headers": _BEARER}}}),
        "notes": ["Antigravity uses `serverUrl`, not `url`.", "Per workspace: `<workspace>/.agents/mcp_config.json`."],
        "docs_url": "https://antigravity.google/docs/mcp",
    },
    "other": {
        "label": "Other", "kind": "info", "language": "text", "path": None,
        "text": "MCP URL: {{URL}}\nTransport: Streamable HTTP (POST only, JSON responses, no SSE, no session)\nHeader: Authorization: Bearer {{SECRET}}",
        "notes": ["Follow your agent's guide for adding a remote HTTP MCP server with a custom header."],
        "docs_url": None,
    },
}


def _fill(text: str, url: str, secret: str) -> str:
    return text.replace("{{URL}}", url).replace("{{SECRET}}", secret).replace("{{SERVER}}", SERVER_NAME)


def is_safe_mcp_url(url: str) -> bool:
    return bool(_URL_RE.match(url))


def build_block(agent: str, url: str, secret: str) -> dict[str, Any]:
    t = _TEMPLATES[agent]
    block: dict[str, Any] = {
        "agent": agent, "label": t["label"], "kind": t["kind"], "language": t["language"],
        "path": t["path"], "text": _fill(t["text"], url, secret), "notes": list(t["notes"]), "docs_url": t["docs_url"],
    }
    if not is_safe_mcp_url(url):
        # Never emit a runnable command or config around an unvalidated URL; show the values only.
        block.update(
            kind="info", language="text", path=None,
            text=f"MCP URL: {url}\nHeader: Authorization: Bearer {secret}",
            notes=[_UNSAFE_NOTE],
        )
        if not re.match(r"^https?://[^\s\"'`$;&|<>\\]+$", url):
            # Header-derived junk: do not echo it at all.
            block["text"] = f"MCP URL: (unavailable)\nHeader: Authorization: Bearer {secret}"
    return block


def build_setups(url: str, secret: str) -> list[dict[str, Any]]:
    return [build_block(a, url, secret) for a in AGENT_IDS]


def build_rest_block(origin: str, secret: str) -> dict[str, Any]:
    safe = bool(re.match(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$", origin))
    shown = origin if safe else "(unavailable)"
    cmd = f'curl -H "Authorization: Bearer {secret}" {shown}/api/library'
    block: dict[str, Any] = {
        "agent": "curl", "label": "curl", "kind": "command", "language": "shell", "path": None,
        "text": cmd, "notes": [], "docs_url": None,
    }
    if not safe:
        block.update(kind="info", language="text", notes=[_UNSAFE_NOTE])
    return block
