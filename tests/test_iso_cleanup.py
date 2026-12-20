"""ISO cleanup: delete ISOs the project can build again (Clean ISOs, and "Delete the ISO after a successful burn")."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import iso_cleanup  # noqa: E402

GB = 1_000_000_000


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    for name in ("outputs", "library", "presets", "samples"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(server, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(server, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(server, "PRESETS_DIR", tmp_path / "presets")
    monkeypatch.setattr(server, "BUILTIN_SAMPLES_DIR", tmp_path / "samples")
    monkeypatch.setattr(server, "SAMPLES_DIR", tmp_path / "no-samples")
    monkeypatch.setattr(server, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "JOB_ORDER", [])
    store = {"active_id": "B", "batches": [{"id": "B", "name": "batch", "history": []}]}
    monkeypatch.setattr(server, "_load_batches_store", lambda: store)
    monkeypatch.setattr(server, "_save_batches_store", lambda s: s)
    with TestClient(server.app) as c:
        c.srv = server
        c.root = tmp_path
        c.store = store
        yield c


def library_item(client, lid="asset1"):
    d = client.root / "library" / lid
    d.mkdir(exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"name": lid}))
    return lid


def make_output(client, name, *, kind="tilt", mode="tilt", lid="asset1", preset="dvd-5-120mm", project=True,
                params=None, mixtape=False, size=4096, shader=None, library=True):
    """An output folder with an ISO (a sparse file) and, unless project=False, the project.json a build writes."""
    d = client.root / "outputs" / name
    d.mkdir()
    with open(d / f"{name}.iso", "wb") as f:
        f.truncate(size)
    (d / "meta.json").write_text(json.dumps({"name": name, "kind": kind, "library_item_id": lid}))
    if project:
        proj = {"kind": kind, "mode": mode, "preset": preset, "library_item_id": lid, "params": {"preset": preset, **(params or {})}}
        if shader:
            proj["shader_id"] = shader
        (d / "project.json").write_text(json.dumps(proj))
    if mixtape:
        (d / "mixtape.json").write_text("{}")
    (d / "preview.png").write_bytes(b"png")
    if library and lid:
        library_item(client, lid)
    return d


def burn(client, name, outcome="good"):
    client.store["batches"][0]["history"].append({"outcome": outcome, "output_id": name, "ts": 1})


def settings(client, **data):
    assert client.post("/api/settings", data=data).status_code == 200


def report(client, **q):
    r = client.get("/api/iso-cleanup", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def rows(rep):
    return {r["id"]: r for r in rep["items"]}


# ───────────────────────── the audit ─────────────────────────


def test_burned_rebuildable_iso_is_cleanable(client):
    make_output(client, "ok1", size=1000)
    burn(client, "ok1")
    rep = report(client)
    row = rows(rep)["ok1"]
    assert row["rebuildable"] and row["burned"] and row["cleanable"] and row["reason"] == ""
    assert rep["total_bytes"] == 1000 and rep["cleanable_bytes"] == 1000 and rep["cleanable_count"] == 1
    assert rep["max_iso_storage_gb"] == 50.0 and rep["library_bytes"] == 1000


def test_unburned_is_kept_unless_asked(client):
    make_output(client, "fresh", size=500)
    rep = report(client)
    assert not rows(rep)["fresh"]["cleanable"] and "Not burned" in rows(rep)["fresh"]["reason"]
    assert rep["cleanable_bytes"] == 0 and rep["unburned_rebuildable_bytes"] == 500
    rep = report(client, include_unburned="true")
    assert rows(rep)["fresh"]["cleanable"] and rep["cleanable_bytes"] == 500


def test_bad_or_void_burn_does_not_count_as_burned(client):
    make_output(client, "badburn")
    burn(client, "badburn", outcome="bad")
    assert not rows(report(client))["badburn"]["burned"]


@pytest.mark.parametrize("case,expect", [
    ("no_project", "No project"),
    ("test_patches", "test pattern"),
    ("two", "every input"),
    ("depth", "every input"),
    ("mixtape", "Mixtape"),
    ("no_asset", "library asset"),
    ("no_preset", "preset"),
    ("no_shader", "shader"),
    ("no_source", "does not record"),
])
def test_never_cleaned_and_says_why(client, case, expect):
    kw = {
        "no_project": dict(project=False),
        "test_patches": dict(kind="hologram", mode="test-patches"),
        "two": dict(kind="hologram", mode="two"),
        "depth": dict(kind="hologram", mode="depth"),
        "mixtape": dict(mixtape=True),
        "no_asset": dict(library=False),
        "no_preset": dict(preset="my-deleted-preset"),
        "no_shader": dict(kind="hologram", mode="model", shader="custom_gone"),
        "no_source": dict(lid="", library=False),
    }[case]
    make_output(client, "x", **kw)
    burn(client, "x")
    row = rows(report(client, include_unburned="true"))["x"]
    assert not row["rebuildable"] and not row["cleanable"]
    assert expect.lower() in row["reason"].lower()
    r = client.delete("/api/iso-cleanup", params={"include_unburned": "true"})
    assert r.json()["freed_bytes"] == 0
    assert list((client.root / "outputs" / "x").glob("*.iso"))  # still there


def test_corrupt_project_is_not_rebuildable(client):
    d = make_output(client, "bad")
    (d / "project.json").write_text("{nope")
    assert "could not be read" in rows(report(client))["bad"]["reason"]


def test_samples_and_custom_preset_count_as_present(client):
    (client.root / "samples" / "cat.png").write_bytes(b"x")
    (client.root / "presets" / "mine.json").write_text("{}")
    make_output(client, "s1", lid="", library=False, params={"sample_image1": "cat.png"}, preset="mine")
    make_output(client, "s2", lid="", library=False, params={"sample_image1": "gone.png"})
    rep = report(client, include_unburned="true")
    assert rows(rep)["s1"]["rebuildable"]
    assert not rows(rep)["s2"]["rebuildable"] and "sample" in rows(rep)["s2"]["reason"]


def test_every_tilt_slot_must_still_exist(client):
    d = make_output(client, "multi")
    (d / "meta.json").write_text(json.dumps({"name": "multi", "kind": "tilt", "library_item_ids": ["asset1", "asset2"]}))
    assert not rows(report(client))["multi"]["rebuildable"]
    library_item(client, "asset2")
    assert rows(report(client))["multi"]["rebuildable"]


def test_busy_iso_is_kept(client):
    make_output(client, "busy")
    burn(client, "busy")
    iso = next((client.root / "outputs" / "busy").glob("*.iso"))
    job = client.srv.Job(id="j1", kind="burn", title="b", cmd=[], cwd="/", uses_drive=True, status="running", meta={"iso_path": str(iso)})
    client.srv.JOBS["j1"] = job
    row = rows(report(client))["busy"]
    assert not row["cleanable"] and "job" in row["reason"]
    assert client.delete("/api/iso-cleanup").json()["freed_bytes"] == 0


def test_unfinished_build_and_calibration_are_not_listed(client):
    d = make_output(client, "half")
    (d / client.srv.BUILDING).touch()
    assert report(client)["iso_count"] == 0


# ───────────────────────── cleaning ─────────────────────────


def test_clean_deletes_only_iso_and_keeps_the_rest(client, monkeypatch):
    d = make_output(client, "keepme", size=2000)
    burn(client, "keepme")
    make_output(client, "other", project=False, size=300)
    burn(client, "other")
    monkeypatch.setattr(client.srv, "read_id_from", lambda p: SimpleNamespace(iso_id="ABCD1234"))
    res = client.delete("/api/iso-cleanup").json()
    assert res["freed_bytes"] == 2000 and [r["id"] for r in res["removed"]] == ["keepme"]
    assert not list(d.glob("*.iso"))
    assert (d / "project.json").is_file() and (d / "preview.png").is_file() and (d / "meta.json").is_file()
    meta = json.loads((d / "meta.json").read_text())
    assert meta["disc_id"] == "ABCD1234" and meta["iso_deleted_at"] and meta["iso_deleted_bytes"] == 2000
    assert meta["iso_deleted_reason"] == "cleanup"
    assert list((client.root / "outputs" / "other").glob("*.iso"))  # no project: untouched


def test_deleted_iso_card_and_lookup_by_disc_id(client, monkeypatch):
    import disc_id

    did = disc_id.new_id()
    make_output(client, "gone")
    burn(client, "gone")
    monkeypatch.setattr(client.srv, "read_id_from", lambda p: SimpleNamespace(iso_id=did))
    client.delete("/api/iso-cleanup")
    item = next(i for i in client.get("/api/outputs").json()["items"] if i["id"] == "gone")
    assert item["iso_removed"] and item["iso_name"] is None and item["has_project"] and item["disc_id"] == did
    assert item["iso_removed_bytes"] == 4096 and item["previews"]
    found = client.srv.find_by_disc_id(did)
    assert found["item"]["id"] == "gone" and found["item"]["iso_name"] is None
    assert report(client)["iso_count"] == 0  # nothing left to clean
    r = client.post("/api/burn", data={"item_id": "gone", "dummy": "true"})
    assert r.status_code in (400, 404, 409)


def test_outputs_list_says_why_an_iso_is_kept(client):
    make_output(client, "ok", size=10)
    make_output(client, "plain", project=False, size=10)
    items = {i["id"]: i for i in client.get("/api/outputs").json()["items"]}
    assert items["ok"]["rebuildable"] and items["ok"]["rebuild_reason"] == "" and not items["ok"]["iso_removed"]
    assert not items["plain"]["rebuildable"] and "No project" in items["plain"]["rebuild_reason"]


def test_ids_limit_the_clean_and_unknown_ids_are_reported(client):
    make_output(client, "a")
    make_output(client, "b")
    burn(client, "a")
    burn(client, "b")
    res = client.delete("/api/iso-cleanup", params={"ids": "a,nope"}).json()
    assert [r["id"] for r in res["removed"]] == ["a"]
    assert res["skipped"] and res["skipped"][0]["id"] == "nope"
    assert list((client.root / "outputs" / "b").glob("*.iso"))


def test_clean_respects_unburned_flag(client):
    make_output(client, "fresh")
    assert client.delete("/api/iso-cleanup").json()["freed_bytes"] == 0
    assert client.delete("/api/iso-cleanup", params={"include_unburned": "true"}).json()["freed_bytes"] == 4096


# ───────────────────────── Delete the ISO after a successful burn ─────────────────────────


def fake_burn(client, name, status="done", dummy=False):
    lines = []
    job = SimpleNamespace(kind="burn", status=status, meta={"output_id": name, "dummy": dummy}, emit=lines.append)
    client.srv._maybe_delete_iso_after_burn(job)
    return lines


def test_setting_defaults_off_and_saves(client):
    assert client.get("/api/settings").json()["delete_iso_after_burn"] is False
    settings(client, delete_iso_after_burn="true")
    assert client.get("/api/settings").json()["delete_iso_after_burn"] is True


def test_after_burn_delete_off_by_default(client):
    d = make_output(client, "o")
    assert fake_burn(client, "o") == []
    assert list(d.glob("*.iso"))


def test_after_burn_deletes_rebuildable_iso(client):
    settings(client, delete_iso_after_burn="true")
    d = make_output(client, "o")
    lines = fake_burn(client, "o")
    assert not list(d.glob("*.iso")) and (d / "project.json").is_file()
    assert any("deleted" in line for line in lines)
    assert json.loads((d / "meta.json").read_text())["iso_deleted_reason"] == "after-burn"


@pytest.mark.parametrize("status,dummy", [("failed", False), ("cancelled", False), ("done", True)])
def test_after_burn_never_deletes_after_failure_or_dry_run(client, status, dummy):
    settings(client, delete_iso_after_burn="true")
    d = make_output(client, "o")
    fake_burn(client, "o", status=status, dummy=dummy)
    assert list(d.glob("*.iso"))


def test_after_burn_keeps_iso_without_a_project(client):
    settings(client, delete_iso_after_burn="true")
    d = make_output(client, "o", project=False)
    lines = fake_burn(client, "o")
    assert list(d.glob("*.iso")) and any("kept" in line and "No project" in line for line in lines)


def test_after_burn_keeps_iso_another_burn_waits_for(client):
    settings(client, delete_iso_after_burn="true")
    d = make_output(client, "o")
    iso = next(d.glob("*.iso"))
    client.srv.JOBS["j2"] = client.srv.Job(id="j2", kind="burn", title="b", cmd=[], cwd="/", uses_drive=True,
                                           status="queued", meta={"iso_path": str(iso)})
    lines = fake_burn(client, "o")
    assert list(d.glob("*.iso")) and any("kept" in line for line in lines)


def test_after_burn_ignores_calibration_burn(client):
    settings(client, delete_iso_after_burn="true")
    job = SimpleNamespace(kind="burn", status="done", meta={"dummy": False}, emit=lambda s: None)
    client.srv._maybe_delete_iso_after_burn(job)  # no output_id: nothing to do, no error


# ───────────────────────── Max ISO storage, assistants ─────────────────────────


def test_storage_refusal_names_what_cleaning_would_free(client):
    make_output(client, "big", size=3 * GB)
    burn(client, "big")
    settings(client, max_iso_storage_gb="1", max_queued_jobs="0", auto_clean_isos="false")
    with pytest.raises(client.srv.HTTPException) as e:
        client.srv.check_generation_limits.real("dvd")
    assert "Clean ISOs" in e.value.detail and "3.0 GB" in e.value.detail


def test_a_build_over_the_limit_cleans_the_oldest_burned_isos_first(client):
    old = make_output(client, "old", size=3 * GB)
    mid = make_output(client, "mid", size=3 * GB)
    new = make_output(client, "new", size=3 * GB)
    keep = make_output(client, "unburned", size=3 * GB)
    for i, d in enumerate((old, mid, new, keep)):
        os.utime(next(d.glob("*.iso")), (1000 + i, 1000 + i))
    for name in ("old", "mid", "new"):
        burn(client, name)
    settings(client, max_iso_storage_gb="12", max_queued_jobs="0")  # 12 GB held, a DVD needs ~4.7 more
    client.srv.check_generation_limits.real("dvd")  # fits after the clean-up: no refusal
    assert not list(old.glob("*.iso")) and not list(mid.glob("*.iso"))  # the two oldest burned ones went
    assert list(new.glob("*.iso")) and list(keep.glob("*.iso"))  # the newest burned and the unburned stay
    assert (old / "project.json").exists() and (old / "preview.png").exists()
    assert json.loads((old / "meta.json").read_text())["iso_deleted_reason"] == "auto-clean"


def test_automatic_clean_up_never_touches_unburned_isos_and_still_refuses(client):
    d = make_output(client, "unburned", size=3 * GB)
    settings(client, max_iso_storage_gb="1", max_queued_jobs="0")
    with pytest.raises(client.srv.HTTPException):
        client.srv.check_generation_limits.real("dvd")
    assert list(d.glob("*.iso"))


def test_automatic_clean_up_is_on_by_default_and_can_be_turned_off(client):
    assert client.get("/api/settings").json()["auto_clean_isos"] is True
    settings(client, auto_clean_isos="false")
    assert client.get("/api/settings").json()["auto_clean_isos"] is False


def test_assistants_can_read_the_setting_but_not_change_it():
    import mcp_tools

    assert "delete_iso_after_burn" in mcp_tools.SETTINGS_FIELDS
    assert "delete_iso_after_burn" not in mcp_tools.SETTINGS_WRITE_FIELDS
    assert mcp_tools.DELETE_MAP["isos"][0] == "iso_cleanup_run"


def test_scan_module_directly(tmp_path):
    (tmp_path / "o").mkdir()
    rep = iso_cleanup.scan(tmp_path / "o", library_dir=tmp_path, presets_dir=tmp_path, data_dir=tmp_path, sample_dirs=[], batches=[])
    assert rep["iso_count"] == 0 and rep["cleanable_bytes"] == 0 and time.time() > 0
