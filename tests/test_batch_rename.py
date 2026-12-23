"""Renaming the active batch (update with a code): the id changes, presets that pointed at it follow."""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402


@pytest.fixture()
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "BATCHES_FILE", tmp_path / "batches.json")
    monkeypatch.setattr(server, "BATCH_FILE", tmp_path / "batch.json")
    monkeypatch.setattr(server, "PRESET_META_FILE", tmp_path / "preset_meta.json")
    monkeypatch.setattr(server, "_auto_backup_data", lambda *a, **k: None)


def run(coro):
    return asyncio.run(coro)


def rename(code):
    none = dict.fromkeys(("action", "name", "total", "burned_good", "void_discs", "in_drive", "notes", "label", "media_id", "media"))
    return run(server.update_batch(code=code, **none))


def make(code, media=""):
    return run(server.create_batch(name=code, total=10, code=code, notes="", media_id="", media=media,
                                   in_drive=False, from_drive=False))


def test_random_code_picks_a_word_code_and_presets_follow(files):
    make("BDR-1", "bdr")
    server._save_preset_meta({"p1": {"scope": "batch", "batch_ids": ["BDR-1", "OTHER-1"]}})
    out = rename("random")
    new_id = out["id"]
    assert new_id != "BDR-1" and new_id.split("-")[0] in server.BATCH_WORDS
    store = server._load_batches_store()
    assert store["active_id"] == new_id and not any(b["id"] == "BDR-1" for b in store["batches"])
    assert server._load_preset_meta()["p1"]["batch_ids"] == [new_id, "OTHER-1"]


def test_given_code_is_used_and_a_taken_one_is_refused(files):
    make("ONE-1")
    make("TWO-1")
    with pytest.raises(HTTPException) as e:
        rename("one-1")
    assert e.value.status_code == 409
    assert rename("cobalt-3")["id"] == "COBALT-3"


def test_renaming_another_batch_leaves_the_active_one(files):
    make("AAA-1")
    make("BBB-1")
    run(server.select_batch("BBB-1"))
    none = dict.fromkeys(("action", "name", "total", "burned_good", "void_discs", "in_drive", "notes", "label", "media_id", "media"))
    out = run(server.update_batch(code="AAA-2", batch_id="AAA-1", **none))
    store = server._load_batches_store()
    assert out["id"] == "AAA-2"
    assert store["active_id"] == "BBB-1"
    assert {b["id"] for b in store["batches"]} >= {"AAA-2", "BBB-1"}
