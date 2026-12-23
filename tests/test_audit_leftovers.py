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


@pytest.mark.parametrize("builtin", ["verbatim-dvd-r-azo-43523", "bdr-25-htl", "cd-80"])
def test_a_preset_file_never_replaces_a_builtin(tmp_path, builtin):
    import bluray
    import dvd_geometry
    import media_kinds

    fake = {"totalSectors": 2000000, "innerRadiusMm": 30.0, "outerRadiusMm": 50.0}
    before = (dvd_geometry.dvd_geometry("verbatim-dvd-r-azo-43523"), bluray.load_bdr_preset_geometry("bdr-25-htl"),
              media_kinds.cd_preset_entry("cd-80"))
    (tmp_path / "mine.json").write_text(json.dumps({"dvdPresets": [dict(fake, id=builtin)]}), encoding="utf-8")
    (tmp_path / f"{builtin}.json").write_text(json.dumps(dict(fake, mediaType="bdr", trackPitchUm=0.35)), encoding="utf-8")
    assert dvd_geometry.dvd_geometry("verbatim-dvd-r-azo-43523", tmp_path) == before[0]
    assert bluray.load_bdr_preset_geometry("bdr-25-htl", tmp_path) == before[1]
    assert media_kinds.cd_preset_entry("cd-80", tmp_path) == before[2]
    assert media_kinds.preset_media("verbatim-dvd-r-azo-43523", tmp_path) == "dvd"


def test_builtin_preset_names_are_refused_on_upload_and_rename():
    doc = json.dumps({"dvdPresets": [{"id": "x", "totalSectors": 2000000, "innerRadiusMm": 30.0, "outerRadiusMm": 50.0}]})
    r = _client().post("/api/presets/upload", files={"file": ("dvd-5-120mm.json", doc)})
    assert r.status_code == 400 and "built-in" in r.json()["detail"]
    server.PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    mine = server.PRESETS_DIR / "rename-me.json"
    mine.write_text(doc, encoding="utf-8")
    try:
        r = _client().post("/api/presets/rename", data={"preset_id": "rename-me", "new_name": "BDR-25-HTL"})
        assert r.status_code == 400 and mine.is_file()
    finally:
        mine.unlink(missing_ok=True)


def test_optimize_keeps_an_animation_unless_told_and_leaves_samples_alone(monkeypatch):
    from types import SimpleNamespace

    fake = SimpleNamespace(faces=[0] * 10, vertices=[0] * 10)
    monkeypatch.setattr(server, "load_mesh_and_structure", lambda *a, **k: (fake, {"animations": [{"name": "walk"}]}))
    monkeypatch.setattr(server, "optimize_mesh_to_glb", lambda m, out, **k: (Path(out).write_bytes(b"smaller"), (fake, 100, 10))[1])
    monkeypatch.setattr(server, "render_mesh_thumbnail", lambda *a, **k: None)
    monkeypatch.setattr(server, "extract_vertex_colors", lambda m: None)
    item_id = _item("model", files={"model.glb": b"original"})
    files = server._library_item_dir(item_id) / "files"
    r = _client().post(f"/api/library/{item_id}/optimize", json={"target_faces": 20000})
    assert r.status_code == 409 and "animated" in r.json()["detail"]
    assert (files / "model.glb").read_bytes() == b"original" and not (files / "optimized.tmp.glb").exists()
    r = _client().post(f"/api/library/{item_id}/optimize", json={"drop_animation": True})
    assert r.status_code == 200 and "the animation" in r.json()["warning"]
    sample = _item("model", files={"model.glb": b"original"}, builtin=True)
    assert _client().post(f"/api/library/{sample}/optimize", json={}).status_code == 403


def test_optimize_all_leaves_samples_out():
    from jsharness import func, run

    run("const appSettings = {}, libState = { items: [{kind:'model', face_count: 1e6, builtin: true, id: 'a'},"
              " {kind:'model', face_count: 1e6, id: 'b'}] };\n" + func("getUnoptimizedModels")
              + "\nif (getUnoptimizedModels().map((i) => i.id).join() !== 'b') throw new Error('sample listed');")


def test_new_key_view_closes_only_with_done():
    assert "e.target === e.currentTarget && !showingNewKey()) closeNewKey()" in APP_JS
    assert '!akModal.classList.contains("hidden") && !showingNewKey()) closeNewKey()' in APP_JS
    assert '$("#btn-ak-close").classList.add("hidden")' in APP_JS


def test_bdr_switches_off_the_dvd_only_controls():
    html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert html.count(" data-bdr-off") == html.count(" data-bdr-note") == 4
    assert "el.disabled = holoBdr" in APP_JS


@pytest.mark.parametrize("status, gone", [("failed", True), ("cancelled", True), ("done", False)])
def test_upload_folder_goes_with_a_failed_build(status, gone):
    name = f"20260101-000000_up-{status}"
    out, up = server.OUTPUTS_DIR / name, server.UPLOADS_DIR / name
    out.mkdir(parents=True)
    up.mkdir(parents=True)
    job = server.Job(id=name, kind="mixtape-splice", title="t", cmd=[], cwd=str(out), _new_output=out)
    job.status = status
    server._settle_output(job)
    assert up.exists() is not gone


def test_deleting_an_output_deletes_its_upload_folder():
    name = "20260101-000000_up-delete"
    out, up, other = server.OUTPUTS_DIR / name, server.UPLOADS_DIR / name, server.UPLOADS_DIR / (name + "-2")
    for d in (out, up, other):
        d.mkdir(parents=True, exist_ok=True)
    assert _client().delete(f"/api/outputs/{name}").status_code == 200
    assert not out.exists() and not up.exists() and other.exists()


def test_refused_hologram_leaves_no_upload_folder():
    before = set(server.UPLOADS_DIR.iterdir())
    r = _client().post("/api/generate/hologram", data={"mode": "model", "name": "up-refused"},
                       files=[("texture_file", ("t.png", _png(), "image/png"))])
    assert r.status_code == 400, r.text
    assert set(server.UPLOADS_DIR.iterdir()) == before


@pytest.mark.parametrize("flag", ["--full-disc", "--mirror-copies"])
@pytest.mark.parametrize("build_id, used", [("", False), ("same", True), ("other", False)])
def test_worker_with_unknown_version_gets_no_new_flags(monkeypatch, flag, build_id, used):
    import asyncio

    import render_worker
    import worker_build

    reasons = []

    async def session(job, target, work, unusable):
        reasons.append(unusable({"build": build_id}))

    monkeypatch.setattr(worker_build, "build_id", lambda: "same")
    monkeypatch.setattr(render_worker, "run_session", session)
    monkeypatch.setattr(render_worker, "_plan", lambda *a: None)
    monkeypatch.setattr(render_worker, "worker_target", lambda s: ("http://w", "t"))
    job = server.Job(id="w", kind="generate-hologram", title="t", cmd=["holostudio3d", "hologram", flag], cwd=".")
    asyncio.run(render_worker.try_offload(job, {}, server.PRESETS_DIR))
    assert (reasons == [""]) is used


@pytest.mark.parametrize("active, asset, sent", [("p1", "a", "p1"), ("p1", "b", None), ("gone", "a", None)])
def test_export_reuses_the_open_project(active, asset, sent):
    from jsharness import func, run

    run(f"const projectsState = {{ activeProjectId: '{active}', items: [{{id: 'p1', kind: 'tilt', name: 'mine', library_item_id: 'a'}}] }};\n"
        f"const snapshotProjectFromTab = () => ({{ kind: 'tilt', name: 'form', library_item_id: '{asset}', params: {{}} }});\n"
        "let posted; const fetch = async (u, o) => { posted = JSON.parse(o.body); return reply({ projects: [], project: null }); };\n"
        "const renderProjectsGrid = () => {}, toast = () => {}, alert = () => {};\n"
        + func("saveCurrentTabAsProject")
        + "\nawait saveCurrentTabAsProject('tilt', { exportAfter: true });\n"
        + f"if ((posted.id || null) !== {json.dumps(sent)}) throw new Error('id ' + posted.id);")


@pytest.mark.parametrize("tool, args, extra", [
    ("batch", {"action": "create", "name": "x", "burned_good": 7, "void_discs": 2}, "burned_good, void_discs"),
    ("project", {"action": "save", "id": "p1", "name": "x"}, "id"),
    ("calibrate", {"action": "timing", "media": "cd"}, "media"),
])
def test_an_argument_the_action_does_not_use_is_refused(tool, args, extra):
    with pytest.raises(mcp_tools.ToolError, match=f"does not take: {extra}$"):
        mcp_tools._only(tool, args)


def test_every_action_has_its_argument_list():
    tools = {t.name: t for t in mcp_tools.build_extra_tools(server)}
    for name, actions in mcp_tools.ACTION_ARGS.items():
        props = tools[name].schema["properties"]
        assert set(actions) == set(props["action"]["enum"])
        used = {k for keys in actions.values() for k in keys}
        assert used == set(props) - {"action"}, name


def test_burn_refuses_an_unknown_engine():
    r = _client().post("/api/burn", data={"item_id": "none", "engine": "cdrecord"})
    assert r.status_code == 400 and "Unknown burn engine" in r.json()["detail"]


def test_outside_rename_shows_and_save_keeps_it():
    from jsharness import block, func, run

    handler = block('  $("#btn-lib-save-meta")?.addEventListener', "\n  });\n")
    run("const libState = { selectedId: 'a', items: [{id:'a', name:'old', tags:['x']}] }; libState.selectedItem = libState.items[0];\n"
        "const libMetaDrafts = new Map(), CSS = { escape: (s) => s }, renderLibraryGrid = () => {};\n"
        "const updateLibMetaDirtyState = () => {}, libSaveFailed = () => {}; let sent;\n"
        "document.hidden = false; $('#tab-library').classList.add('active'); $('#lib-edit-name').value = 'old';\n"
        "const fetch = async (u, o) => { if (!o) return reply({ items: [{id:'a', name:'new', tags:['x']}] });\n"
        "  sent = JSON.parse(o.body); return reply({}); };\n"
        + func("syncSelectedMeta") + "\n" + func("pollLibrary") + "\n" + handler + "\n"
        "await pollLibrary(); check($('#lib-edit-name').value === 'new', 'input follows the rename');\n"
        "$('#lib-edit-tags').value = 'x, y'; await $('#btn-lib-save-meta').handlers.click();\n"
        "check(JSON.stringify(sent) === JSON.stringify({ tags: ['x', 'y'] }), 'sent ' + JSON.stringify(sent));")
