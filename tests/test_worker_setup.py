"""Tests for GET /api/render-worker/setup (M4.5 package D).

Run inside the app image:
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q -p no:cacheprovider tests/test_worker_setup.py
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

TOKEN = "ab" * 24


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    import server

    monkeypatch.delenv("HOLOBURN_WORKER_IMAGE", raising=False)
    monkeypatch.delenv("HOLOBURN_WORKER_TAG", raising=False)
    with TestClient(server.app) as c:
        c.headers["X-HoloBurn-UI"] = "1"  # as the page does
        c.post("/api/render-worker/config", json={"url": "", "token": "", "clear_token": True})
        yield c
        c.post("/api/render-worker/config", json={"url": "", "token": "", "clear_token": True})


def _mm():
    import server

    return ".".join(server.app.version.split(".")[:2])


def test_no_token_placeholder(client):
    d = client.get("/api/render-worker/setup").json()
    assert d["token_set"] is False and d["name"] == "desktop" and d["port"] == 8766
    from render_worker import TOKEN_PLACEHOLDER

    # Not runnable as is: the worker refuses tokens under 16 characters; no shell redirect characters.
    assert len(TOKEN_PLACEHOLDER) < 16
    assert f"HOLOBURN_WORKER_TOKEN={TOKEN_PLACEHOLDER} " in d["docker_run"]
    assert f'HOLOBURN_WORKER_TOKEN: "{TOKEN_PLACEHOLDER}"' in d["compose"]
    assert not any(c in d["docker_run"] for c in "<>")
    assert d["image"] == f"ghcr.io/tymec/holoburn-worker:{_mm()}"


def test_with_token_url_port_and_single_line(client):
    client.post("/api/render-worker/config", json={"token": TOKEN, "url": "192.168.1.50:9000"})
    d = client.get("/api/render-worker/setup?name=pc-1").json()
    assert d["token_set"] is True and d["port"] == 9000 and d["name"] == "pc-1"
    assert "\n" not in d["docker_run"]
    assert f"-p 9000:8766 -e HOLOBURN_WORKER_TOKEN={TOKEN} -e HOLOBURN_WORKER_NAME=pc-1 {d['image']}" in d["docker_run"]
    assert TOKEN in d["compose"] and d["image"] in d["compose"] and '"9000:8766"' in d["compose"]
    try:
        import yaml
    except ImportError:
        assert d["compose"].startswith("services:\n  holoburn-worker:\n")
    else:
        svc = yaml.safe_load(d["compose"])["services"]["holoburn-worker"]
        assert svc["image"] == d["image"] and svc["ports"] == ["9000:8766"]
        assert svc["environment"] == {"HOLOBURN_WORKER_TOKEN": TOKEN, "HOLOBURN_WORKER_NAME": "pc-1"}
    assert any("9000" in n for n in d["notes"])


def test_env_overrides(client, monkeypatch):
    monkeypatch.setenv("HOLOBURN_WORKER_IMAGE", "example.org/me/worker")
    monkeypatch.setenv("HOLOBURN_WORKER_TAG", "edge")
    assert client.get("/api/render-worker/setup").json()["image"] == "example.org/me/worker:edge"


@pytest.mark.parametrize("name", ["a b", "x" * 41, "a;b", "$(x)", "a/b"])
def test_bad_name(client, name):
    assert client.get("/api/render-worker/setup", params={"name": name}).status_code == 400


def test_keyed_request_denied(client):
    import server

    _, secret = server.app.state.assistants.keys.create("t-script", "", "rest")
    h = {"Authorization": f"Bearer {secret}"}
    for path in ("/api/render-worker/setup", "/api/render-worker/config"):
        assert client.get(path, headers=h).status_code == 403
    assert client.post("/api/render-worker/config", json={"url": "x"}, headers=h).status_code == 403


def test_activity_entry(client):
    client.get("/api/render-worker/setup")
    items = client.get("/api/activity", params={"tool": "render_worker.setup_viewed"}).json()["items"]
    assert items and items[0]["source"] == "ui"


def test_token_is_quoted_for_shell_and_compose(client):
    import shlex

    from render_worker import build_setup

    nasty = "ab'c\"d $(id) `x` ;e\\f $HOME"
    d = build_setup("example.org/w:1", nasty, 8766, "pc-1")
    argv = shlex.split(d["docker_run"])
    assert f"HOLOBURN_WORKER_TOKEN={nasty}" in argv and argv[-1] == "example.org/w:1"
    assert argv[argv.index(f"HOLOBURN_WORKER_TOKEN={nasty}") - 1] == "-e"
    try:
        import yaml
    except ImportError:
        return
    env = yaml.safe_load(d["compose"])["services"]["holoburn-worker"]["environment"]
    # Compose turns "$$" back into "$" (no interpolation).
    assert env["HOLOBURN_WORKER_TOKEN"].replace("$$", "$") == nasty and env["HOLOBURN_WORKER_NAME"] == "pc-1"
