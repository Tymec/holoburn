"""CD support on the REST, MCP and CLI surfaces (docs/specs/cd-support.md section 6, package D): the `media` enums come
from MEDIA_KINDS, a bad kind is a 400, a CD batch refuses 3D Hologram and Tilt with one shared text, and the CLI prints
the ATIP capacity. No drive is touched."""

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cli"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import holoburn  # noqa: E402
import media_kinds  # noqa: E402
from live_server import LiveServer  # noqa: E402


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        yield c


@pytest.fixture(scope="module")
def key(client):
    r = client.post("/api/assistants", json={"name": "cd-support", "where": "pytest", "type": "mcp"})
    assert r.status_code == 201, r.text
    return r.json()["secret"]


@pytest.fixture()
def restore_batches(client):
    """A test that makes a batch leaves the store as it found it (other tests share the data folder)."""
    srv = client.server
    before = json.loads(json.dumps(srv._load_batches_store()))
    yield
    srv._save_batches_store(before)


def tool_call(client, key, tool, /, **args):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    r = client.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def tool_schemas(client, key):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=h)
    return {t["name"]: t for t in r.json()["result"]["tools"]}


def test_mcp_media_enums_are_media_kinds(client, key):
    tools = tool_schemas(client, key)
    kinds = list(media_kinds.MEDIA_KINDS)
    assert "cd" in kinds
    assert tools["batch"]["inputSchema"]["properties"]["media"]["enum"] == kinds
    assert tools["calibrate"]["inputSchema"]["properties"]["media"]["enum"] == kinds


def test_generator_descriptions_say_dvd_bdr_only(client, key):
    tools = tool_schemas(client, key)
    for name in ("generate_hologram", "generate_tilt"):
        assert "DVD/BD-R only" in tools[name]["description"] and "generate_art2d" in tools[name]["description"]
    assert "CD" in tools["list_presets"]["description"]


def test_rest_validators_take_exactly_the_media_kinds(client, restore_batches):
    for kind in media_kinds.MEDIA_KINDS:
        r = client.post("/api/batches", data={"name": f"kind {kind}", "total": 5, "media": kind})
        assert r.status_code == 200, (kind, r.text)
        assert r.json()["batch"]["media"] == kind if "batch" in r.json() else True
    assert client.post("/api/batches", data={"name": "bad", "total": 5, "media": "hd"}).status_code == 400
    for path in ("/api/calibrate/random", "/api/calibrate/timing", "/api/calibrate/geo"):
        assert client.post(path, data={"media": "hd"}).status_code == 400, path


def test_mcp_batch_accepts_cd_and_rejects_hd(client, key, restore_batches):
    res = tool_call(client, key, "batch", action="create", name="CD spindle", total=10, media="cd")
    assert res["isError"] is False, res
    assert res["structuredContent"]["batch"]["media"] == "cd"
    assert tool_call(client, key, "batch", action="create", name="x", media="hd")["isError"] is True


def _cd_batch(client):
    r = client.post("/api/batches", data={"name": "CD refusals", "total": 10, "media": "cd", "capacity_sectors": 359846})
    assert r.status_code == 200, r.text


def test_hologram_and_tilt_are_refused_for_cd_everywhere(client, key, restore_batches):
    _cd_batch(client)
    text = media_kinds.REFUSE_2D_ONLY_TEXT
    for path, extra in (("/api/generate/hologram", {"mode": "test-patches"}), ("/api/generate/tilt", {})):
        r = client.post(path, data=extra)
        assert r.status_code == 400 and r.json()["detail"] == text, (path, r.status_code, r.text)
    res = tool_call(client, key, "generate_hologram", mode="test-patches")
    assert res["isError"] is True and text in res["content"][0]["text"]
    res = tool_call(client, key, "generate_tilt", library_item_ids=["nope"])
    assert res["isError"] is True and text in res["content"][0]["text"]


def test_cli_prints_the_same_refusal(client, restore_batches, capsys, monkeypatch, tmp_path):
    import httpx
    import server

    monkeypatch.setenv("HOLOBURN_CONFIG", str(tmp_path / "cfg" / "config.json"))
    _cd_batch(client)
    with LiveServer(server.app) as live:
        k = httpx.post(live.url + "/api/assistants", json={"name": "cd-cli", "where": "pytest", "type": "rest", "scope": "full"}).json()
        try:
            code = holoburn.main(["--url", live.url, "--key", k["secret"], "generate", "hologram", "--mode", "test-patches"])
        finally:
            httpx.post(f"{live.url}/api/assistants/{k['key']['id']}/revoke")
    assert code == holoburn.EXIT_ERROR
    assert media_kinds.REFUSE_2D_ONLY_TEXT in capsys.readouterr().err


def test_cli_drive_info_prints_the_atip_capacity(monkeypatch, capsys):
    info = {"device_present": True, "busy": False, "device": "/dev/sr0", "capacity_sectors": 359846, "capacity_source": "atip",
            "track_free_blocks": 295232, "guardrail": {"title": "CD-R (2D pictures)", "status": "info"}}

    class Fake:
        def request(self, method, path, **kw):
            return info

    args = holoburn.build_parser().parse_args(["drive", "info"])
    args.json = False
    assert holoburn.cmd_drive_info(Fake(), args) == holoburn.EXIT_OK
    out = capsys.readouterr().out
    assert "capacity (ATIP): 359,846 sectors" in out and "295,232" in out
