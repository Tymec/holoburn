"""Second audit, package G2: saved and exported projects, and the batch log."""

from __future__ import annotations

import io
import json
import shutil
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import block, func, run  # noqa: E402
from test_burn_batch_safety import batch, burn, client, new_batch, ok, output  # noqa: E402,F401
from test_saved_projects import _item, _studio  # noqa: E402

import server  # noqa: E402


# ───────────────────────── projects ─────────────────────────


def _projects(client):
    return ok(client.get("/api/projects"))["projects"]


def test_export_of_a_form_saves_nothing(client):
    saved = ok(client.post("/api/projects", json={"name": "kept", "kind": "hologram", "params": {"views": 3}}))["project"]
    before = _projects(client)
    r = client.post("/api/projects/export", json={"name": "kept", "kind": "hologram", "params": {"views": 9}})
    assert r.status_code == 200, r.text
    assert json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("project.json"))["params"] == {"views": 9}
    assert _projects(client) == before and saved["params"] == {"views": 3}


def test_a_holoburn_file_holds_every_picture(client):
    a, b = _item(), _item()
    p = ok(client.post("/api/projects", json={"name": "two", "kind": "tilt", "library_item_id": a,
                                              "params": {"library_item_id_1": a, "library_item_id_2": b}}))["project"]
    bundle = client.get(f"/api/projects/{p['id']}/export").content
    for item in (a, b):
        shutil.rmtree(server._library_item_dir(item))
    got = ok(client.post("/api/projects/import", files={"file": ("p.holoburn", bundle)}))["project"]
    for item in (got["library_item_id"], got["params"]["library_item_id_1"], got["params"]["library_item_id_2"]):
        assert (server._library_item_dir(item) / "files" / "picture.png").is_file()


def test_projects_show_the_assets_current_name(client):
    a = _item()
    p = ok(client.post("/api/projects", json={"name": f"{a} (Tilt)", "kind": "tilt", "library_item_id": a, "auto": True}))["project"]
    meta = server._library_item_dir(a) / "meta.json"
    meta.write_text(json.dumps({**json.loads(meta.read_text()), "name": "New name"}))
    got = next(x for x in _projects(client) if x["id"] == p["id"])
    assert got["library_item_name"] == "New name" and got["name"] == "New name (Tilt)"


def test_opening_a_project_restores_the_mixtape_switch_and_leaves_the_asset_alone():
    run(_studio() + """
const chosen = [], events = [];
window.setGeneratorMixtapeChoice = (form, on) => chosen.push([form, on]);
$("#holo-shader-mode").dispatchEvent = (e) => events.push(e);
await openProjectInStudio({ kind: "hologram", mode: "model", shader_id: "toon", params: { mixtape_enabled: false } });
check(JSON.stringify(chosen) === '[["form-hologram",false]]', "Mixtape switch as saved");
check($("#holo-shader-mode").value === "toon" && !events.length, "the shader is set without saving it on the asset");
check(projectsState.shown.hologram, "the form is marked as showing a project");
""")


def test_a_slow_open_does_not_land_on_a_later_one():
    run(_studio().replace("const fetch = async () =>", "const slow = deferred();\nconst fetch = async (url) => url.endsWith('/slow') ? slow.promise :") + """
const first = openProjectInStudio({ kind: "tilt", library_item_id: "slow", params: { bdr_band_mode: "old" } });
await openProjectInStudio({ kind: "tilt", params: { bdr_band_mode: "new" } });
slow.resolve(reply({ item }));
await first;
check($("#form-tilt [name=\\"bdr_band_mode\\"]").value === "new", "the later project stays");
check(!bound.length, "the slow one binds nothing");
""")


def test_a_preset_that_is_not_here_is_named():
    run("""
const toasts = [];
const toast = (t) => toasts.push(t);
const presetsById = new Map([["x", { media_type: "dvd" }]]), appSettings = { default_preset: "std" };
const presetDisplayName = (p) => "name";
class Event {}
class Option { constructor(text, value) { this.text = text; this.value = value; } }
const options = [new Option("Standard", "std")];
let value = "std";
const sel = { options, disabled: false, add: (o) => options.push(o), dispatchEvent() {},
  get value() { return value; }, set value(v) { value = options.some((o) => o.value === v) ? v : ""; },
  get selectedIndex() { return options.findIndex((o) => o.value === value); } };
const form = { id: "form-tilt", querySelector: () => sel };
""" + func("setFormPreset") + """
setFormPreset(form, "gone");
check(sel.value === "std" && toasts[0].includes("gone"), "the default is shown and the missing preset is named");
setFormPreset(form, "x");
check(sel.value === "x" && toasts.length === 1, "a hidden preset is added");
""")


def test_a_default_from_settings_does_not_touch_an_opened_project():
    part = block('  if (applyToGenerators) {\n    const hf = $("#form-hologram");', "\n    }\n") + "  }\n"
    run("""
const set = [], setSegValue = (...a) => set.push(a);
const projectsState = { shown: { hologram: true } }, applyToGenerators = true, s = { default_patterns: "9" };
""" + part + 'check(!set.length, "left alone");')


def test_export_does_not_save_the_form_as_a_project():
    run("""
const urls = [], fetch = async (u) => { urls.push(u); return { ok: true, blob: async () => ({}) }; };
const URL = { createObjectURL: () => "blob:", revokeObjectURL() {} };
document.createElement = () => ({ click() {}, remove() {} });
document.body = { appendChild() {} };
""" + func("exportTabProject") + """
await exportTabProject({ name: "n" });
check(JSON.stringify(urls) === '["/api/projects/export"]', "one call, which saves nothing");
""")


# ───────────────────────── batches ─────────────────────────


def _log(client, code, history, **counts):
    client.srv._save_batch({**client.srv._batch_by_id(code), "history": history, **counts})


def test_unlink_from_the_page_unlinks(client):
    new_batch(client, "AAA-1")
    _log(client, "AAA-1", [{"id": "h1", "outcome": "good", "library_item_id": _item()}])
    ok(client.post("/api/batches/entry/h1", data={"library_item_id": ""}))
    assert not batch(client, "AAA-1")["history"][0].get("library_item_id")


def test_reading_the_batches_takes_no_backup(client, monkeypatch):
    new_batch(client, "AAA-1")
    ok(client.get("/api/batches"))
    taken = []
    monkeypatch.setattr(client.srv, "_auto_backup_data", lambda *a: taken.append(1))
    for _ in range(3):
        ok(client.get("/api/batches"))
        ok(client.get("/api/batch"))
    assert not taken
    new_batch(client, "BBB-2")
    assert taken


def test_a_disc_counted_elsewhere_takes_no_count_when_burned_again(client):
    new_batch(client, "AAA-1")
    job_id = ok(burn(client, output(client)))["id"]
    _log(client, "AAA-1", [{"id": "k1", "outcome": "good", "disc_serial": "K", "rewrite_of": "other_batch"}],
         burned_good=1, void_discs=0)
    job = client.srv.JOBS[job_id]
    job.status, job._spawned = "failed", True
    job.meta["rw_serial"] = job.meta["disc_serial"] = "K"
    client.srv._record_burn_in_batch(job)
    b = batch(client, "AAA-1")
    assert (b["burned_good"], b["void_discs"]) == (1, 0)
    newest = b["history"][-1]
    assert newest["rewrite_of"] == "other_batch" and b["history"][0]["rewritten"]
    ok(client.delete(f"/api/batches/entry/{newest['id']}"))
    b = batch(client, "AAA-1")
    assert (b["burned_good"], b["void_discs"]) == (1, 0) and not b["history"][0].get("rewritten")


def test_a_box_id_in_use_is_refused(client):
    new_batch(client, "AAA-1")
    n = len(ok(client.get("/api/batches"))["batches"])
    r = client.post("/api/batches", data={"name": "n", "code": "aaa-1"})
    assert r.status_code == 409 and "AAA-1" in r.json()["detail"]
    assert len(ok(client.get("/api/batches"))["batches"]) == n


def test_an_entry_is_found_after_another_batch_was_selected(client):
    new_batch(client, "AAA-1")
    _log(client, "AAA-1", [{"id": "h1", "outcome": "good"}], burned_good=1)
    new_batch(client, "BBB-2")
    ok(client.post("/api/batches/entry/h1", data={"outcome": "void"}))
    assert batch(client, "AAA-1")["history"][0]["outcome"] == "void"
    ok(client.delete("/api/batches/entry/h1"))
    assert batch(client, "AAA-1")["history"] == []
    assert ok(client.get("/api/batches"))["active_id"] == "BBB-2"


def test_a_refused_new_batch_says_why_and_keeps_the_form():
    handler = block('$("#batch-new-form")?.addEventListener("submit"', "\n});")
    run("""
const toasts = [], toast = (t) => toasts.push(t);
let closed = 0;
const toggleBatchPanel = () => closed++, loadBatch = async () => {}, loadPresets = () => {};
class FormData { append() {} }
const fetch = async () => reply({ detail: "Batch code A-1 is already used by another batch." }, 409);
""" + func("toastBatchError") + handler + """
await $("#batch-new-form").handlers.submit({ preventDefault() {} });
check(!closed && toasts[0].includes("already used"), "form open, reason shown");
""")
