"""Upgrading from 1.8.0 to 2.0.0: the storage limit, the removed Simulation switch and the wrong Blu-ray images."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

from test_disc_id import make_output  # noqa: E402
from test_test_burn import snap  # noqa: E402


@pytest.fixture()
def data(tmp_path, monkeypatch):
    """A data folder of its own; nothing has run in it yet."""
    import server

    for name, path in (("DATA_DIR", tmp_path), ("SETTINGS_FILE", tmp_path / "settings.json"),
                       ("OUTPUTS_DIR", tmp_path / "outputs"), ("LIBRARY_DIR", tmp_path / "library"),
                       ("BATCH_FILE", tmp_path / "batch.json"), ("BATCHES_FILE", tmp_path / "batches.json")):
        monkeypatch.setattr(server, name, path)
    (tmp_path / "outputs").mkdir()
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(server.drive_backend, "mock_mode", lambda: False)
    return server


def start(srv):
    from fastapi.testclient import TestClient

    return TestClient(srv.app)


def old_settings(srv, **values):
    srv.SETTINGS_FILE.write_text(json.dumps(values))


# ── Storage limit ──

@pytest.mark.parametrize("made", ["outputs", "settings", "batches"])
def test_an_upgraded_data_folder_gets_no_storage_limit(data, made):
    if made == "outputs":
        make_output(data)
    elif made == "settings":
        old_settings(data, burn_speed=4)
    else:
        data.BATCHES_FILE.write_text("{}")
    with start(data) as c:
        assert c.get("/api/settings").json()["max_iso_storage_gb"] == 0
    assert json.loads(data.SETTINGS_FILE.read_text())["max_iso_storage_gb"] == 0


def test_a_new_install_keeps_the_default_also_after_it_has_built(data):
    with start(data) as c:
        assert c.get("/api/settings").json()["max_iso_storage_gb"] == 50
    make_output(data)
    with start(data) as c:
        assert c.get("/api/settings").json()["max_iso_storage_gb"] == 50


def test_a_saved_storage_limit_is_kept(data):
    make_output(data)
    old_settings(data, max_iso_storage_gb=20)
    with start(data) as c:
        assert c.get("/api/settings").json()["max_iso_storage_gb"] == 20


# ── Simulation was removed ──

@pytest.fixture()
def burner(data, monkeypatch):
    """A drive with a blank DVD-R; jobs are recorded and nothing is started."""
    state = type("Burner", (), {})()
    state.started = []
    monkeypatch.setattr(data, "_require_drive", lambda: None)

    async def probe():
        return dict(snap())

    def fake_start(kind, label, cmd, cwd, uses_drive=False, meta=None):
        state.started.append(cmd)
        return data.Job(id="s", kind=kind, title=label, cmd=cmd, cwd=str(cwd), meta=meta)

    monkeypatch.setattr(data, "_probe_drive_snapshot", probe)
    monkeypatch.setattr(data, "start_job", fake_start)
    return state


def test_a_saved_simulation_blocks_real_burns_until_it_is_acknowledged(data, burner):
    old_settings(data, burn_dummy=True)
    d = make_output(data)
    with start(data) as c:
        assert c.get("/api/settings").json()["simulation_removed_notice"] is True
        r = c.post("/api/burn", data={"item_id": d.name})
        assert r.status_code == 409 and "writes a real disc" in r.json()["detail"]
        assert r.headers["X-HoloBurn-Burn"] == "simulation"
        # Saving settings (the page sends burn_dummy false outside the mock) does not count as the acknowledgement.
        c.post("/api/settings", data={"burn_dummy": "false", "burn_speed": "2"})
        assert c.post("/api/burn", data={"item_id": d.name}).status_code == 409
        assert burner.started == []
        assert c.post("/api/settings/simulation-ack").status_code == 200
        assert c.get("/api/settings").json()["simulation_removed_notice"] is False
        assert c.post("/api/burn", data={"item_id": d.name}).status_code == 200
        assert len(burner.started) == 1


def test_no_notice_without_a_saved_simulation(data):
    with start(data) as c:
        assert c.get("/api/settings").json()["simulation_removed_notice"] is False


def test_a_key_cannot_acknowledge(data):
    from fastapi import HTTPException

    old_settings(data, burn_dummy=True)
    token = data.current_actor.set(object())
    try:
        with pytest.raises(HTTPException) as err:
            asyncio.run(data.post_simulation_ack())
    finally:
        data.current_actor.reset(token)
    assert err.value.status_code == 403
    assert json.loads(data.SETTINGS_FILE.read_text())["burn_dummy"] is True


def test_an_assistant_burn_check_names_the_problem(data, monkeypatch):
    import mcp_burn

    old_settings(data, burn_dummy=True)
    d = make_output(data)

    async def drive_info():
        return {"device_present": True, "busy": False, "guardrail": snap()["guardrail"], "is_blank": True}

    monkeypatch.setattr(data, "drive_info", drive_info)
    pre = asyncio.run(mcp_burn.burn_preflight(data, d.name))
    assert any("writes a real disc" in p for p in pre["problems"])


# ── Blu-ray images built with 1.8.0 or earlier ──

def listed(client, d):
    return next(i for i in client.get("/api/outputs").json()["items"] if i["id"] == d.name)


@pytest.mark.parametrize("meta,warns", [
    ({"kind": "hologram", "media_type": "bdr"}, True),
    ({"kind": "hologram", "media_type": "bdr", "bdr_layout": 2}, False),
    ({"kind": "hologram", "media_type": "dvd"}, False),
])
def test_only_an_old_blu_ray_image_is_flagged(data, meta, warns):
    d = make_output(data, **meta)
    with start(data) as c:
        assert ("Rebuild it" in listed(c, d)["bdr_warning"]) is warns


def test_the_old_image_warning_is_in_the_assistant_check_and_does_not_block(data, monkeypatch):
    import mcp_burn

    d = make_output(data, kind="hologram", media_type="bdr")

    async def drive_info():
        guard = snap("BD-R", "bdr")["guardrail"]
        return {"device_present": True, "busy": False, "guardrail": guard, "is_blank": True}

    monkeypatch.setattr(data, "drive_info", drive_info)
    pre = asyncio.run(mcp_burn.burn_preflight(data, d.name))
    assert pre["problems"] == [] and any("Rebuild it" in w for w in pre["warnings"])


def test_restoring_a_1_8_backup_keeps_simulation_to_acknowledge_and_the_storage_limit(data):
    srv = data
    srv._write_json_atomic(srv.SETTINGS_FILE, {"max_iso_storage_gb": 0})
    out = srv._restored_settings({"burn_dummy": True})
    assert out["burn_dummy"] is True
    assert out["max_iso_storage_gb"] == 0
