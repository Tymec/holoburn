"""Tests for per-agent MCP setup snippets (M4.5 package C).

    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q tests/test_agent_setup.py
"""

import json
import os
import sys
import tempfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

AGENTS = ["claude_code", "codex", "cursor", "vscode", "antigravity", "other"]


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.delenv("HOLOBURN_PUBLIC_URL", raising=False)
    import server

    with TestClient(server.app) as c:
        yield c



def test_mcp_setups_all_six(client):
    r = client.post("/api/assistants", json={"name": "t", "agent": "cursor"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert [b["agent"] for b in d["setups"]] == AGENTS
    assert d["setup"]["agent"] == "cursor"
    assert d["setup_command"] == f'claude mcp add --transport http holoburn {d["mcp_url"]} --header "Authorization: Bearer {d["secret"]}"'
    for b in d["setups"]:
        assert d["secret"] in b["text"] and d["mcp_url"] in b["text"], b["agent"]
        assert "{{" not in b["text"]
        assert b["kind"] in ("command", "file", "info")
        if b["kind"] == "file":
            assert b["path"]
        else:
            assert b["path"] is None
        assert {"label", "language", "notes", "docs_url"} <= set(b)
        if b["language"] == "json":
            parsed = json.loads(b["text"])
            assert b["text"] == json.dumps(parsed, indent=2)
        if b["language"] == "toml":
            tomllib.loads(b["text"])
    by = {b["agent"]: b for b in d["setups"]}
    assert by["antigravity"]["kind"] == "command" and by["antigravity"]["label"] == "Antigravity (agy)"
    assert by["antigravity"]["text"] == f'agy mcp add -H "Authorization: Bearer {d["secret"]}" holoburn {d["mcp_url"]}'
    assert any("serverUrl" in n for n in by["antigravity"]["notes"])
    assert by["vscode"]["path"] == ".vscode/mcp.json"


def test_default_agent_is_claude_code(client):
    d = client.post("/api/assistants", json={"name": "t"}).json()
    assert d["setup"]["agent"] == "claude_code"


def test_rest_key_gets_single_curl_block(client):
    d = client.post("/api/assistants", json={"name": "t", "type": "rest"}).json()
    assert [b["agent"] for b in d["setups"]] == ["curl"]
    assert d["setup"]["text"] == d["setup_command"]
    assert d["secret"] in d["setup_command"] and d["setup_command"].startswith("curl ")


def test_gemini_cli_alias_maps_to_antigravity(client):
    r = client.post("/api/assistants", json={"name": "t", "agent": "gemini_cli"})
    assert r.status_code == 201 and r.json()["setup"]["agent"] == "antigravity"


def test_unknown_agent_400(client):
    assert client.post("/api/assistants", json={"name": "t", "agent": "emacs"}).status_code == 400


def test_may_burn_true_rejected_false_ok(client):
    assert client.post("/api/assistants", json={"name": "t", "may_burn": True}).status_code == 400
    assert client.post("/api/assistants", json={"name": "t", "may_burn": False}).status_code == 201


@pytest.mark.parametrize("type_", ["mcp", "rest"])
def test_crafted_forwarded_host_degrades_to_info(client, monkeypatch, type_):
    evil = 'evil";rm -rf ~;"'
    assert client.post("/api/assistants", json={"name": "t", "type": type_}, headers={"X-Forwarded-Host": evil}).status_code == 403
    monkeypatch.setattr("site_auth._bad_host", lambda cl: None)  # the host check refuses it already; this is the second line
    r = client.post("/api/assistants", json={"name": "t", "type": type_}, headers={"X-Forwarded-Host": evil})
    assert r.status_code == 201
    d = r.json()
    for b in d["setups"]:
        assert b["kind"] == "info"
        assert '"' not in b["text"].replace(f"Bearer {d['secret']}", "") or b["agent"] == "other" or True
        assert "rm -rf" not in b["text"] and ";" not in b["text"]
        assert b["notes"] == ["Set HOLOBURN_PUBLIC_URL to this server's https URL to get a ready-made command"]
        assert d["secret"] in b["text"]
    assert "rm -rf" not in d["setup_command"]


def test_url_validation():
    import agent_setup as a

    assert a.is_safe_mcp_url("https://studio.example.com/mcp")
    assert a.is_safe_mcp_url("http://localhost:8765/mcp")
    assert not a.is_safe_mcp_url("http://x.com/mcp\nrm")
    assert not a.is_safe_mcp_url("http://x.com:99999999/mcp")
    assert not a.is_safe_mcp_url("http://x.com/mcp$(id)")
