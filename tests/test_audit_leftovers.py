"""Audit 2026-12-23, the leftover small items."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mcp_tools  # noqa: E402
import server  # noqa: E402
from test_saved_projects import _again, _item, _png, build  # noqa: E402,F401

APP_JS = (Path(__file__).resolve().parents[1] / "app" / "static" / "app.js").read_text(encoding="utf-8")


def _client():
    from fastapi.testclient import TestClient

    return TestClient(server.app)


@pytest.mark.parametrize("kind, data", [("hologram", {"mode": "two"}), ("tilt", {}), ("art2d", {})])
def test_project_keeps_the_mixtape_choice(build, monkeypatch, kind, data):
    asked = []
    monkeypatch.setattr(server, "_prepare_mixtape_splice_spec", lambda *a, **k: asked.append(k.get("form_enabled")) or None)
    ids = {"library_item_id": _item()}
    if kind == "hologram":
        ids.update(left_library_item_id=ids["library_item_id"], right_library_item_id=_item(), no_test="true")
    if kind == "tilt":
        ids["library_item_id_2"] = _item()
    proj = build(kind, mixtape_enabled="true", **data, **ids)
    assert proj["params"]["mixtape_enabled"] is True
    asked.clear()
    assert _again(build, proj)["params"]["mixtape_enabled"] is True
    assert asked == [True]


def test_web_saved_project_records_the_mixtape_choice():
    assert "snap.params.mixtape_enabled = $(`#form-${kind} [data-mixtape-enabled-input]`)" in APP_JS


def _depth_item(**meta):
    item_id = _item(depth_relpath="depth.png", has_depth=True, **meta)
    (server._library_item_dir(item_id) / "files" / "depth.png").write_bytes(_png())
    return item_id


@pytest.mark.parametrize("data, flag", [({}, True), ({"invert": "true"}, False)])
def test_black_is_near_is_applied_once(monkeypatch, data, flag):
    monkeypatch.setattr(server, "estimate_depth_map", lambda *a, **k: (_png(), "local", False))
    item_id = _depth_item(depth_invert=True)
    r = _client().post(f"/api/library/{item_id}/depth/generate", data=data)
    assert r.status_code == 200, r.text
    assert r.json()["item"]["depth_invert"] is flag


def test_removing_depth_clears_black_is_near():
    item_id = _depth_item(depth_invert=True)
    assert _client().delete(f"/api/library/{item_id}/depth").json()["item"]["depth_invert"] is False


def test_inspector_ai_depth_does_not_bake_the_flag():
    assert 'fd.append("invert", $("#lib-depth-invert-chk")' not in APP_JS
