"""Settings, the batch Edit form and the rewritable disc choice send only what the owner changed (audit 26-x, 01-1)."""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402
from jsharness import JS, block, func, run  # noqa: E402

# ── Web page ──

SAVE_STUBS = r"""
let appSettings = { rw_burn_approval: "never", ui_theme: "dark", default_preset: "batch-a" };
const SETTINGS_LS_KEY = "k";
const localStorage = { setItem() {} };
const updateActiveBurnSummary = () => {};
let presetLoads = 0;
const loadPresets = async () => { presetLoads++; };
let applied = [];
const applySettings = (s) => { applied.push(s); appSettings = { ...appSettings, ...s }; };
const form = { rw_burn_approval: "never", ui_theme: "dark", iso_auto_clean: "never", hf_api_token: "old" };
const collectSettingsFromUI = () => ({ ...form });
class FormData { constructor() { this.d = {}; } append(k, v) { this.d[k] = v; } }
let fail = false;
let server_ = {};
const fetch = async (url, o) => {
  if (o && o.method === "POST") { calls.push(o.body.d); return reply({}, fail ? 500 : 200); }
  return reply(server_);
};
"""


def save_js() -> str:
    head = block("// Only what the owner changed is posted", "let settingsEdits = 0;")
    return "\n".join([SAVE_STUBS, head, func("settingKey"), func("pickSettings"), func("refreshSettings"), func("saveSettings")])


def test_only_changed_settings_are_posted():
    run(save_js() + r"""
    await saveSettings(false, { ui_theme: "light" });
    check(JSON.stringify(calls[0]) === '{"ui_theme":"light"}', "theme click posts the theme only: " + JSON.stringify(calls[0]));
    // Save All with nothing changed posts no old value
    await saveSettings(true);
    check(Object.keys(calls[1]).length === 0, "nothing unsaved, nothing posted");
    // a refused save is retried by Save All
    fail = true; await saveSettings(true, { iso_auto_clean: "ask" }); fail = false;
    form.iso_auto_clean = "ask";
    await saveSettings(true);
    check(JSON.stringify(calls[3]) === '{"iso_auto_clean":"ask"}', "retry: " + JSON.stringify(calls[3]));
    check(settingKey("set-default-add-test") === "default_no_test" && settingKey("set-ai-image-key") === "ai_image_api_key"
      && settingKey("burn-speed") === "burn_speed" && settingKey("set-disc-grid") === "disc_grid_mm", "element to setting");
    """)
    body = block("// Auto-save on any change in Settings tab", "$(\"#btn-settings-ai-test\")")
    assert "saveSettings(true, payload)" not in body
    assert "...collectSettingsFromUI(), ui_" not in JS


def test_opening_settings_reads_them_again():
    run(save_js() + r"""
    server_ = { rw_burn_approval: "ask", console_default: "pro", default_tab: "library", default_preset: "batch-b" };
    await refreshSettings();
    check(appSettings.rw_burn_approval === "ask", "newer value from the server");
    check(!("console_default" in applied[0]) && !("default_tab" in applied[0]), "browser settings stay");
    check(presetLoads === 1, "menus rebuilt for a new default preset");
    // a change made while the answer is on its way is not overwritten
    const p = refreshSettings();
    saveSettings(false, { rw_burn_approval: "never" });
    await p;
    check(appSettings.rw_burn_approval === "never" && applied.length === 1, "late answer dropped");
    """)
    assert "refreshSettings();" in func("switchTab")


def test_settings_menu_lists_the_current_default_preset():
    menu = func("loadPresets")
    assert "if (isSettingsSel && !listed)" in menu and "(current default)" in menu


BATCH_STUBS = r"""
const setSegValue = (s, v) => { $(s).value = v; };
let activeBatchData = null;
"""


def batch_js() -> str:
    head = block("const BATCH_FIELDS = {", "let batchFormBase = null;")
    submit = block('$("#batch-edit-form")?.addEventListener("submit"', "\n});\n")
    return "\n".join([
        BATCH_STUBS, head, func("readBatchField"), func("fillBatchForm"),
        "const toast = () => {}; const loadBatch = () => {}; const toggleBatchPanel = () => {};",
        "class FormData { constructor() { this.d = {}; } append(k, v) { this.d[k] = v; } }",
        "const fetch = async (u, o) => { calls.push(o.body.d); return reply({}); };",
        block("const NO_ANSWER =", "\n"), func("send"),
        submit,
    ])


def test_batch_edit_sends_only_typed_fields_to_its_own_batch():
    run(batch_js() + r"""
    const a = { id: "A-1", name: "A", total: 50, burned_good: 1, void_discs: 0, in_drive: true, notes: "", media: "dvd", rewritable: false };
    $("#batch-edit-form").classList.add("hidden");
    fillBatchForm(a);
    $("#batch-edit-form").classList.remove("hidden");
    $("#batch-in-notes").value = "scratched";
    fillBatchForm({ ...a, burned_good: 2, in_drive: false }); // a burn finished meanwhile
    check($("#batch-in-notes").value === "scratched", "typed text survives a reload");
    check($("#batch-in-good").value === "2", "untouched field follows the batch");
    fillBatchForm({ id: "B-2", name: "B", total: 10, burned_good: 0, void_discs: 0, media: "cd" }); // switched elsewhere
    check($("#batch-in-name").value === "A", "not refilled with another batch");
    await $("#batch-edit-form").handlers.submit({ preventDefault() {} });
    check(JSON.stringify(calls[0]) === '{"batch_id":"A-1","notes":"scratched"}', "sent: " + JSON.stringify(calls[0]));
    """)
    log = func("batchAction")
    assert "const id = activeBatchData?.id;" in log and 'fd.append("batch_id", id)' in log


def test_rewritable_disc_is_sent_only_when_picked():
    stubs = r"""
    const window_ = window; window._lastDriveInfo = { disc_slot: { id: "O-1·1" } };
    let siteAuth = {}; const loadSiteAuth = async () => {};
    const authCode = () => "";
    const rwBurnNeedsNoApproval = async () => false;
    const ensureSimulationAck = async () => true;
    const slots = [{ id: "O-1·1", no: 1, preselected: true }, { id: "O-1·2", no: 2 }];
    const fetch = async (u) => u === "/api/batches"
      ? reply({ active_id: "O-1", batches: [{ id: "O-1", rewritable: true, discs: slots }] })
      : reply({ disc_slot: { id: "O-1·2" } });
    let pick = null, shown = null;
    const confirmDialog = async (o) => { shown = o.discs.selected; $("#confirm-disc").value = pick ?? String(shown); return true; };
    const postBurn = async (f) => { calls.push(f); return reply({}); };
    """
    run(stubs + func("discChoiceFor") + "\n" + func("confirmBurn") + r"""
    await confirmBurn({}, { iso: "x" });
    check(shown === 2, "preselects the disc that is in the drive now, not the old reading");
    check(!("disc" in calls[0]), "left alone: the server decides");
    pick = "1";
    await confirmBurn({}, { iso: "x" });
    check(calls[1].disc === "1", "a picked disc is sent");
    """)


# ── Server ──


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    for name in ("SETTINGS_FILE", "BATCHES_FILE", "BATCH_FILE", "PRESET_META_FILE"):
        monkeypatch.setattr(server, name, tmp_path / f"{name.lower()}.json")
    monkeypatch.setattr(server, "_auto_backup_data", lambda *a, **k: None)
    return TestClient(server.app)


def test_a_text_setting_or_key_can_be_cleared(client):
    keys = server.CLEARABLE_SETTINGS
    r = client.post("/api/settings", data={k: "abc" for k in keys})
    assert r.status_code == 200, r.text
    # not sent: kept
    assert client.post("/api/settings", data={"ui_theme": "light"}).json()["hf_api_token"] == "abc"
    out = client.post("/api/settings", data={"hf_api_token": "", "ai_image_api_key": ""}).json()
    assert (out["hf_api_token"], out["ai_image_api_key"], out["ai_3d_api_key"]) == ("", "", "abc")
    out = client.post("/api/settings", data={k: "" for k in keys}).json()
    assert [out[k] for k in keys] == [""] * len(keys)
    # a direct call (the MCP) still works
    none = {k: None for k in ("ui_theme", "hf_api_token")}
    asyncio.run(server.post_settings(**{**_defaults(server.post_settings), **none}))


def _defaults(fn):
    import inspect

    return {name: None for name in inspect.signature(fn).parameters}


def test_batch_update_goes_to_the_named_batch(client):
    client.post("/api/batches", data={"name": "A", "total": "50", "code": "AAA-1"})
    client.post("/api/batches", data={"name": "B", "total": "10", "code": "BBB-2"})  # now the active one
    assert client.post("/api/batch", data={"batch_id": "AAA-1", "notes": "n"}).status_code == 200
    client.post("/api/batch", data={"batch_id": "AAA-1", "action": "add_good"})
    store = client.get("/api/batches").json()
    by_id = {b["id"]: b for b in store["batches"]}
    assert store["active_id"] == "BBB-2"
    assert (by_id["AAA-1"]["notes"], by_id["AAA-1"]["burned_good"]) == ("n", 1)
    assert (by_id["BBB-2"]["notes"], by_id["BBB-2"]["burned_good"]) == ("", 0)
    client.post("/api/batch", data={"batch_id": "AAA-1", "notes": ""})
    assert {b["id"]: b for b in client.get("/api/batches").json()["batches"]}["AAA-1"]["notes"] == ""
    assert client.post("/api/batch", data={"batch_id": "GONE-9", "name": "x"}).status_code == 404
