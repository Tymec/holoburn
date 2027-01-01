"""Bugs a power-user tester found before 2.0.0."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402
from jsharness import block, func, run  # noqa: E402
from test_r2_decisions import client, srv, started  # noqa: E402,F401


def test_a_second_click_on_create_batch_does_nothing():
    run(r"""
    let made = 0, done;
    const toast = () => {}, toggleBatchPanel = () => {}, loadBatch = async () => {}, loadPresets = () => {};
    class FormData { append() {} }
    const fetch = () => { made++; return new Promise((r) => { done = () => r(reply({})); }); };
    """ + block('$("#batch-new-form")?.addEventListener("submit"', "\n});") + r"""
    const submit = () => $("#batch-new-form").handlers.submit({ preventDefault() {} });
    const first = submit(); await submit();
    check(made === 1, "one batch: " + made);
    done(); await first;
    submit();
    check(made === 2, "the form works again");
    """)


def test_a_dvd_image_on_a_cd_blank_cannot_be_started():
    run(r"""
    const outMedia = () => "dvd", cdCapacityLine = () => null;
    """ + func("burnBlocker") + r"""
    window._lastDriveInfo = { device_present: true, is_blank: true, capacity_sectors: 359849, guardrail: { is_cd: true } };
    check(burnBlocker({ size_bytes: 4.4e9 }, false).includes("larger than the disc"), "blocked");
    check(burnBlocker({ size_bytes: 5e8 }, false) === "", "a small one can be overridden by the server's rule");
    """)


def test_an_image_bigger_than_the_disc_is_refused_without_override(srv, client, started, monkeypatch):
    import bluray

    async def probe():
        gr = bluray.analyze_drive_media(no_disc=False, is_blank=True, media_type="CD-R", mid="", free_sectors=0)
        return {"no_disc": False, "is_blank": True, "drive_model": "T", "media_type": "CD-R", "mid": "",
                "free_sectors": None, "capacity_sectors": 100, "write_speeds": [], "guardrail": gr}

    monkeypatch.setattr(srv, "_probe_drive_snapshot", probe)
    monkeypatch.setattr(srv, "DISC_DEVICE", "/dev/null")
    out = srv.OUTPUTS_DIR / "a"
    out.mkdir()
    (out / "disc.iso").write_bytes(b"\0" * 2048 * 101)
    (out / "meta.json").write_text(json.dumps({"name": "a", "media_type": "dvd"}))
    for extra in ({}, {"force_override": "true"}):
        r = client.post("/api/burn", data={"item_id": "a", "engine": "growisofs", **extra})
        assert r.status_code == 409 and "x-holoburn-burn" not in r.headers, r.text
        assert "larger than the disc" in r.json()["detail"]
    assert not started


def test_a_total_below_the_logged_discs_is_refused(srv, client):
    assert client.post("/api/batch", data={"total": "10"}).status_code == 200
    for _ in range(3):
        assert client.post("/api/batch", data={"action": "add_good"}).status_code == 200
    r = client.post("/api/batch", data={"total": "2"})
    assert r.status_code == 400 and "3 discs logged" in r.json()["detail"], r.text
    assert client.post("/api/batch", data={"total": "3"}).status_code == 200


def _lib_item(name: str) -> str:
    item_id = "pu" + uuid.uuid4().hex[:8]
    files = server._library_item_dir(item_id) / "files"
    files.mkdir(parents=True)
    (files / "m.stl").write_bytes(b"solid x\nendsolid x\n")
    (files.parent / "meta.json").write_text(json.dumps({"id": item_id, "name": name, "kind": "model", "model_relpath": "m.stl"}))
    return item_id


def _saved(lib_id: str, name: str, tmp: Path, preset: str) -> dict:
    out = tmp / uuid.uuid4().hex[:8]
    out.mkdir()
    (out / "project.json").write_text(json.dumps({"kind": "hologram", "mode": "model", "preset": preset, "name": name,
                                                  "library_item_id": lib_id, "library_item_name": "Cube", "params": {}}))
    job = SimpleNamespace(kind="generate-hologram", _new_output=out, meta={}, emit=print)
    server._auto_save_project(job)
    return server.load_project(server.DATA_DIR, job.meta["project_id"])


def test_a_typed_project_name_gets_its_own_project(tmp_path):
    lib = _lib_item("Cube")
    auto = _saved(lib, "cube", tmp_path, "a")  # the name the app fills in from the asset
    assert auto["name"] == "Cube (3D Hologram)"
    typed = _saved(lib, "Birthday", tmp_path, "b")
    assert typed["name"] == "Birthday" and typed["id"] != auto["id"]
    assert server.load_project(server.DATA_DIR, auto["id"])["preset"] == "a"
    for default in ("my-holo", "cube-2", "hologram"):  # nothing typed: the automatic project is used again
        assert _saved(lib, default, tmp_path, "c")["id"] == auto["id"]
    assert _saved(lib, "birthday", tmp_path, "d")["id"] == typed["id"]
