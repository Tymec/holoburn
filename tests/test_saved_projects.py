"""Audit 2026-12-23, package G: a saved project that is opened or regenerated makes the same disc."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mcp_tools  # noqa: E402
import server  # noqa: E402
from jsharness import block, func, run  # noqa: E402


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), tuple(uuid.uuid4().bytes[:3])).save(buf, "PNG")
    return buf.getvalue()


def _item(kind="image", files=None, **meta) -> str:
    item_id = "saved" + uuid.uuid4().hex[:8]
    files_dir = server._library_item_dir(item_id) / "files"
    files_dir.mkdir(parents=True)
    files = files or {"picture.png": _png()}
    for name, data in files.items():
        (files_dir / name).write_bytes(data)
    meta = {"id": item_id, "name": item_id, "kind": kind, ("model_relpath" if kind == "model" else "asset_relpath"): next(iter(files)), **meta}
    (files_dir.parent / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return item_id


@pytest.fixture()
def build(monkeypatch):
    """Run a generator without its job and return the project it recorded."""
    from fastapi.testclient import TestClient

    monkeypatch.setattr(server, "start_job", lambda *a, **k: SimpleNamespace(id="j", title="t", to_dict=lambda: {"id": "j"}))

    def _build(kind="hologram", **data):
        data.setdefault("name", f"saved-{uuid.uuid4().hex[:8]}")
        r = TestClient(server.app).post(f"/api/generate/{kind}", data=data)
        assert r.status_code == 200, r.text
        found = [json.loads(p.read_text(encoding="utf-8")) for p in Path(server.OUTPUTS_DIR).rglob("project.json")]
        return next(p for p in found if p.get("name") == data["name"])

    return _build


def _again(build, proj):
    """Build a saved project a second time, as the MCP project tool's regenerate does."""
    import inspect

    kind = proj["kind"]
    fn = getattr(server, f"generate_{kind}")
    kw = mcp_tools._form_kwargs(fn, mcp_tools._regenerate_values(proj, kind))
    data = {k: str(v).lower() if isinstance(v, bool) else v for k, v in kw.items() if v is not None and k in inspect.signature(fn).parameters}
    data["name"] = f"again-{uuid.uuid4().hex[:8]}"
    return build(kind, **data)


def _same(first, second):
    a, b = first["params"], second["params"]
    assert (first["mode"], first["shader_id"]) == (second["mode"], second["shader_id"])
    assert {k: v for k, v in a.items() if k in b} == {k: v for k, v in b.items() if k in a}


def test_two_pictures_are_kept_and_regenerate(build):
    left = _item(depth_relpath="depth.png")  # a picture with depth must not turn the build into depth mode
    (server._library_item_dir(left) / "files" / "depth.png").write_bytes(_png())
    right = _item()
    proj = build(mode="two", library_item_id=left, left_library_item_id=left, right_library_item_id=right, no_test="true")
    assert proj["mode"] == "two"
    assert proj["params"]["right_library_item_id"] == right and proj["params"]["left_library_item_id"] == left
    second = _again(build, proj)
    assert second["mode"] == "two" and second["params"]["right_library_item_id"] == right


def test_separate_depth_map_and_view_count_are_kept(build):
    picture, depth = _item(), _item()
    proj = build(mode="depth", library_item_id=picture, depth_map_library_item_id=depth, views="5", no_test="true")
    assert proj["params"]["depth_map_library_item_id"] == depth and proj["params"]["views_depth"] == 5
    # The web UI saves views_depth; its hidden "views" field belongs to another mode.
    proj["params"]["views"] = 7
    second = _again(build, proj)
    assert second["params"]["depth_map_library_item_id"] == depth and second["params"]["views"] == 5


def test_every_tilt_picture_is_kept(build):
    ids = [_item(), _item(), _item()]
    proj = build("tilt", library_item_id=ids[0], library_item_id_2=ids[1], library_item_id_3=ids[2])
    assert [proj["params"][f"library_item_id_{n}"] for n in (1, 2, 3)] == ids
    second = _again(build, proj)
    assert [second["params"][f"library_item_id_{n}"] for n in (1, 2, 3)] == ids


def test_model_project_records_the_assets_shader_and_auto_grating(build):
    shader = next(s["id"] for s in server.list_shaders(server.DATA_DIR)["builtin"] if s["id"] != "standard")
    model = _item("model", files={"model.glb": b"original"}, shader_mode=shader)
    proj = build(mode="model", library_item_id=model, grating_pair="AUTO")
    assert proj["shader_id"] == shader and proj["params"]["shader_mode"] == shader
    assert proj["params"]["grating_pair"] == "AUTO"
    _same(proj, _again(build, proj))


def test_regenerate_values_of_older_projects():
    old = {"kind": "hologram", "mode": "model", "library_item_id": "a", "shader_id": "toon",
           "params": {"grating_pair": "", "grating_pair_source": "explicit"}}
    got = mcp_tools._regenerate_values(old, "hologram")
    assert got["shader_mode"] == "toon" and got["grating_pair"] == "AUTO" and got["width"] == 50.0
    zoe = {"kind": "zoetrope", "params": {"sample_media": "clip.gif"}}
    assert mcp_tools._regenerate_values(zoe, "zoetrope")["sample_video"] == "clip.gif"
    assert mcp_tools._regenerate_values({"kind": "art2d"}, "art2d") == {}


def _studio() -> str:
    """openProjectInStudio with its helpers from app.js; the slot functions only record what they were asked."""
    helpers = block("const BDR_FIELDS = ", "function addProjectCarry(kind, fd) {") + block(
        "  Object.entries(projectCarryFields(kind, fd.get(", "\n}\n")
    return """
const projectsState = { openSeq: 0, shown: {} }, libState = { items: [] }, ART2D_LAYOUT_FIELDS = ["width"];
const bound = [], cleared = [], toasts = [];
const bindLibraryAssetToTab = (tab, item, o) => bound.push({ tab, item, o });
const bindLibraryAssetToSlot = (tab, item, o) => bound.push({ tab, item, o });
const clearLibrarySlot = (slot) => cleared.push(slot);
const toast = (t) => toasts.push(t);
const switchTab = () => {}, applyHologramParams = () => {}, setFormPreset = () => {}, scheduleHoloPreview = () => {};
const syncParallaxUI = () => {}, updateTiltDrawerSummaries = () => {}, drawTiltArtPreview = () => {}, drawZoetropeCanvas = () => {};
class Event {}
for (const s of ["#form-hologram", "#form-tilt", "#form-art2d", "#form-zoetrope"]) {
  const q = $(s).querySelector;
  $(s).querySelector = (n) => Object.assign(q(n), { dispatchEvent() {} });
}
$("#btn-art2d-reset-layout").click = () => {};
let item = { id: "a", kind: "image" };
const fetch = async () => (item ? reply({ item }) : reply({}, 404));
""" + helpers + func("openProjectInStudio")


def test_opening_a_project_binds_the_asset_and_keeps_what_the_form_cannot_show():
    run(_studio() + """
await openProjectInStudio({ kind: "hologram", mode: "two", library_item_id: "a",
  params: { mode: "two", left_library_item_id: "a", right_library_item_id: "b", grating_pair: "AUTO" } });
check(bound[0].item.id === "a", "the asset itself is bound, not the reply around it");
check(bound[0].o.profile.mode === "two", "the saved mode decides, not the asset's kind");
const fd = new Map([["mode", "two"], ["grating_pair", ""]]);
addProjectCarry("hologram", fd);
check(fd.get("right_library_item_id") === "b" && fd.get("grating_pair") === "AUTO", "carried to Generate");
const other = new Map([["mode", "depth"]]);
addProjectCarry("hologram", other);
check(!other.has("right_library_item_id"), "not after a switch of source mode");
await openProjectInStudio({ kind: "tilt", library_item_id: "a", params: { library_item_id_1: "a", library_item_id_2: "b", bdr_band_mode: "lab" } });
const tilt = new Map();
addProjectCarry("tilt", tilt);
check(tilt.get("library_item_id_2") === "b", "second tilt picture");
check($("#form-tilt [name=\\"bdr_band_mode\\"]").value === "lab", "BD-R option restored");
""")


def test_opening_a_depth_project_restores_its_views_and_a_missing_asset_clears_the_slot():
    run(_studio() + """
await openProjectInStudio({ kind: "hologram", mode: "depth", params: { views: 5 } });
check($("#form-hologram [name=\\"views_depth\\"]").value === 5, "views of a project saved by a build");
item = null;
for (const kind of ["hologram", "art2d", "zoetrope"]) await openProjectInStudio({ kind, library_item_id: "gone", params: {} });
check(cleared.join() === "holo3d,holo3d,art2d,zoetrope", "cleared " + cleared);
check(toasts.length === 3, "said so: " + toasts);
""")


def test_project_snapshots_keep_bdr_grating_and_splat_fields():
    run("""
const _captureCanvasThumb = () => "", ART2D_LAYOUT_FIELDS = [], isHoloFullDisc = () => false, isHoloFitRing = () => false;
const projectCarry = {};
const projectCarryFields = () => ({});
""" + block("const BDR_FIELDS = ", "\n") + block("const bdrValues = ", "\n") + func("snapshotHologramParams") + func("snapshotProjectFromTab") + """
for (const k of ["grating_pair", "splat_render_mode", "bdr_carrier"]) {
  $(`#form-hologram [name="${k}"]`).value = "v";
  check(snapshotProjectFromTab("hologram").params[k] === "v", "hologram " + k);
}
for (const kind of ["tilt", "art2d", "zoetrope"]) {
  $(`#form-${kind} [name="bdr_band_mode"]`).value = "lab";
  check(snapshotProjectFromTab(kind).params.bdr_band_mode === "lab", kind);
}
""")


def test_shaders_with_names_without_latin_letters_do_not_replace_each_other(tmp_path):
    import shaders

    ids = [shaders.save_custom_shader({"label": n, "params": {"ambient": 0.2}}, tmp_path)["id"] for n in ("Свет", "光", "Свет")]
    assert ids[0] != ids[1] and ids[2] == ids[0]  # the same name still updates its own preset
    got = shaders.import_custom_shaders([{"label": n, "ambient": 0.3} for n in ("Тень", "影")], tmp_path)
    assert got[0]["id"] != got[1]["id"] and len(shaders.load_custom_shaders(tmp_path)) == 4


def test_importing_a_holoburn_file_restores_its_custom_shader(monkeypatch):
    from fastapi.testclient import TestClient

    import shaders

    client = TestClient(server.app)
    sid = shaders.save_custom_shader({"label": f"Mine {uuid.uuid4().hex[:6]}", "params": {"ambient": 0.2}}, server.DATA_DIR)["id"]
    mine = shaders.get_shader(sid, server.DATA_DIR)
    r = client.post("/api/projects", json={"name": "bundled", "kind": "hologram", "mode": "model", "shader_id": sid,
                                           "params": {"shader_mode": sid}})
    assert r.status_code == 200, r.text
    bundle = client.get(f"/api/projects/{r.json()['project']['id']}/export").content

    def bring():
        r = client.post("/api/projects/import", files={"file": ("p.holoburn", bundle)})
        assert r.status_code == 200, r.text
        return r.json()["project"]

    shaders.delete_custom_shader(sid, server.DATA_DIR)
    assert bring()["shader_id"] == sid and shaders.get_shader(sid, server.DATA_DIR)["params"] == mine["params"]
    shaders.save_custom_shader({**mine, "params": {"ambient": 0.9}}, server.DATA_DIR)  # changed here since
    got = bring()
    assert got["shader_id"] != sid and got["params"]["shader_mode"] == got["shader_id"]
    assert shaders.get_shader(sid, server.DATA_DIR)["params"]["ambient"] == 0.9
    assert shaders.get_shader(got["shader_id"], server.DATA_DIR)["params"] == mine["params"]
    assert bring()["shader_id"] == got["shader_id"]  # no new copy each time
