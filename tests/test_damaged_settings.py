"""A damaged or unreadable settings.json (or preset_meta.json) is never replaced without a copy, and never in silence."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

DAMAGED = '{"hf_api_token": "hf_abc", "lr_pairs": {"x": "A'


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    for name, path in (("PRESETS_DIR", "presets"), ("PRESET_META_FILE", "preset_meta.json"), ("BATCHES_FILE", "batches.json"),
                       ("BATCH_FILE", "batch.json"), ("SETTINGS_FILE", "settings.json"), ("BACKUPS_DIR", "backups")):
        monkeypatch.setattr(server, name, tmp_path / path)
    monkeypatch.setattr(server, "DISC_DEVICE", "/dev/null")

    async def fake_engine():
        return ""

    monkeypatch.setattr(server, "_engine_presets_text", fake_engine)
    with TestClient(server.app) as c:
        c.srv = server
        c.tmp = tmp_path
        yield c


def copies(client, stem="settings"):
    return [p.read_text() for p in client.tmp.glob(f"{stem}.damaged-*.json")]


SAVES = {
    "settings": lambda c: c.post("/api/settings", data={"ui_theme": "light"}),
    "lr-pair": lambda c: c.post("/api/settings/lr-pair", data={"preset": "dvd-5-120mm", "pair": "B9,92"}),
    "render-worker": lambda c: c.post("/api/render-worker/config", json={"enabled": False}),
}


@pytest.mark.parametrize("save", SAVES)
@pytest.mark.parametrize("text", [DAMAGED, "", "[1]", "\udcff"])
def test_a_damaged_settings_file_is_kept_before_a_save(client, caplog, save, text):
    raw = text.encode("utf-8", "surrogateescape")
    client.srv.SETTINGS_FILE.write_bytes(raw)
    with caplog.at_level(logging.ERROR, logger="holoburn"):
        r = SAVES[save](client)
    assert r.status_code == 200, r.text
    kept = list(client.tmp.glob("settings.damaged-*.json"))
    assert [p.read_bytes() for p in kept] == [raw]
    assert any("settings.json is damaged" in m and kept[0].name in m for m in caplog.messages)
    assert isinstance(json.loads(client.srv.SETTINGS_FILE.read_text()), dict)


def test_the_page_is_told_and_only_one_copy_is_made(client):
    client.srv.SETTINGS_FILE.write_text(DAMAGED)
    first = client.get("/api/settings").json()
    assert client.get("/api/settings").json() == first
    assert (client.tmp / first["damaged_copy"]).read_text() == DAMAGED
    assert client.srv.SETTINGS_FILE.read_text() == DAMAGED, "reading changes nothing"
    client.srv.SETTINGS_FILE.write_text(DAMAGED + "!")  # damaged in another way: another copy
    client.get("/api/settings")
    assert sorted(copies(client)) == [DAMAGED, DAMAGED + "!"]
    assert client.post("/api/settings", data={"ui_theme": "light"}).status_code == 200
    assert "damaged_copy" not in client.get("/api/settings").json()
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    assert "damaged_copy: damagedCopy" in js


def test_no_file_and_a_good_file_make_no_copy(client):
    assert "damaged_copy" not in client.get("/api/settings").json()
    client.srv.SETTINGS_FILE.write_bytes(b"\xef\xbb\xbf" + b'{"ui_theme": "light", "burn_speed": null}')  # saved by Notepad
    s = client.get("/api/settings").json()
    assert s["ui_theme"] == "light" and s["burn_speed"] == client.srv.DEFAULT_SETTINGS["burn_speed"]
    assert copies(client) == []


@pytest.mark.parametrize("save", SAVES)
def test_a_settings_file_that_cannot_be_read_is_not_replaced(client, save):
    client.srv.SETTINGS_FILE.mkdir()  # any OSError but "not found"; a chmod would not stop root in CI
    r = SAVES[save](client)
    assert r.status_code == 500 and "Nothing was saved" in r.json()["detail"]
    assert client.srv.SETTINGS_FILE.is_dir()
    assert client.get("/api/settings").status_code == 200


def test_a_damaged_file_that_cannot_be_copied_is_not_replaced(client, monkeypatch):
    client.srv.SETTINGS_FILE.write_text(DAMAGED)

    def full(src, dst):
        Path(dst).write_text("half")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(client.srv.shutil, "copyfile", full)
    r = client.post("/api/settings", data={"ui_theme": "light"})
    assert r.status_code == 500 and "No space left" in r.json()["detail"]
    assert client.srv.SETTINGS_FILE.read_text() == DAMAGED
    assert client.get("/api/settings").status_code == 200
    assert copies(client) == []


def test_preset_scoping_is_kept_the_same_way(client):
    client.srv.PRESET_META_FILE.write_text(DAMAGED)
    doc = json.dumps({"mediaType": "bdr", "trackPitchUm": 0.33})
    r = client.post("/api/presets/upload", files={"file": ("mine.json", doc, "application/json")})
    assert r.status_code == 200, r.text
    assert copies(client, "preset_meta") == [DAMAGED]

    client.srv.PRESET_META_FILE.unlink()
    client.srv.PRESET_META_FILE.mkdir()
    r = client.post("/api/presets/upload", files={"file": ("other.json", doc, "application/json")})
    assert r.status_code == 500 and not (client.srv.PRESETS_DIR / "other.json").exists()
