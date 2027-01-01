"""Design findings for Batches and Settings (D14, D15, D16)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from jsharness import JS, block, func, run

STATIC = ROOT / "app/static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")


def test_security_and_worker_fields_do_not_report_settings_as_saved():
    head = block('$$("#tab-settings input, #tab-settings select")', 'el.addEventListener("change", () => {\n')
    run(r"""
const own = el(), other = el();
own.closest = (s) => (s.includes("#settings-burn-pin-card") ? {} : null);
other.closest = () => null;
const fields = [own, other];
{
const $$ = () => fields;
""" + head + r"""    });
  });
}
check(!own.handlers.change, "a Burn PIN field auto-saves");
check(!!other.handlers.change, "a settings field no longer auto-saves");
""")
    assert "Saved at once" not in HTML


def test_new_worker_token_asks_before_replacing_a_saved_one():
    handler = block('$("#btn-rw-generate").addEventListener', '$("#btn-rw-copy").addEventListener')
    assert handler.index("confirmDialog(") < handler.index("crypto.getRandomValues")
    assert 'title: "Replace the Worker Token?"' in handler and "rwTokenSaved &&" in handler


def test_worker_badge_says_what_is_missing():
    run(func("rwConfigBadge") + """
const seen = [];
globalThis.rwBadge = (state, text) => seen.push(state + "|" + text);
rwConfigBadge({ enabled: true, url: "", token_set: true });
rwConfigBadge({ enabled: true, url: "http://x", token_set: false });
rwConfigBadge({ enabled: true, url: "http://x", token_set: true });
rwConfigBadge({ enabled: false, url: "", token_set: false });
check(seen.join(",") === "warn|No URL,warn|No token,ok|Enabled,|Disabled", seen.join(","));
""")


def test_failed_tests_are_marked_as_failed():
    assert ".action-status.failed" in CSS
    assert '"FAIL"' not in JS
    assert "Only a newly generated token can be copied" in JS


def test_the_backup_can_be_restored_the_way_the_card_says(tmp_path, monkeypatch):
    """The zip keeps presets in presets/, which is not where the server reads them: the card must say to move them."""
    import io
    import zipfile

    import server

    where = server.PRESETS_DIR.relative_to(server.DATA_DIR)
    assert where.as_posix() == "Documents/HoloStudio3D/Presets" and where.as_posix() in HTML
    old, new = tmp_path / "old", tmp_path / "new"
    (old / where).mkdir(parents=True)
    (old / where / "mine.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "PRESETS_DIR", old / where)
    for name in ("SETTINGS_FILE", "BATCHES_FILE", "BATCH_FILE", "PRESET_META_FILE"):
        file = old / getattr(server, name).relative_to(server.DATA_DIR)
        file.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(server, name, file)
    data = io.BytesIO()
    server._write_backup_zip(data)
    zipfile.ZipFile(data).extractall(new)  # unzip into the data folder
    (new / where).mkdir(parents=True)
    for f in (new / "presets").iterdir():
        f.rename(new / where / f.name)  # move the files in presets
    assert (new / where / "mine.json").is_file()
    assert (new / "settings.json").is_file() and (new / "batches.json").is_file()


def test_reset_names_what_it_keeps():
    handler = block('$("#btn-settings-reset")?.addEventListener', "applySettings(FACTORY_DEFAULTS")
    for kept in ("API keys and tokens", "render worker", "assistant keys", "site password", "Burn PIN"):
        assert kept in handler


def test_activity_rows_wrap_on_a_phone_and_keys_reload_with_settings():
    assert 'class="act-table act-log"' in HTML
    assert ".act-log thead { display: none; }" in CSS
    assert "window.loadAssistantKeys?.()" in func("switchTab")
    assert "window.loadAssistantKeys = loadKeys" in JS
    assert "Nothing logged yet." in JS and '"Key Created"' in JS


def test_sketchfab_card_has_no_card_inside():
    assert "userscript-settings" not in HTML and "userscript-settings" not in CSS
    assert 'id="settings-us-badge"' in HTML


# ── D15 ──


def test_an_out_of_range_number_is_clamped_and_said():
    run(func("settingKey") + func("clampSettingField") + """
const SETTING_KEY_BY_ID = {};
const appSettings = { default_views: 3 };
const f = (value) => ({ id: "set-default-views", value, min: "2", max: "7", defaultValue: "3" });
let x = f("9"); check(clampSettingField(x) === "Adjusted to 7 (allowed 2\\u20137)" && x.value === "7", x.value);
x = f("4"); check(clampSettingField(x) === "" && x.value === "4", "in range");
x = f(""); check(clampSettingField(x) === "" && x.value === "3", "empty restores: " + x.value);
""")


def test_a_failed_save_stays_and_offers_retry():
    assert "btn-save-settings" not in HTML and 'id="btn-settings-retry"' in HTML
    assert 'id="settings-status" role="status"' in HTML
    run(block("// Only what the owner changed is posted", "let settingsEdits = 0;") + func("settingKey") + func("pickSettings") + func("saveSettings") + """
let appSettings = {}, fail = true;
const collectSettingsFromUI = () => ({ burn_eject: true });
const SETTINGS_LS_KEY = "k";
const localStorage = { setItem() {} };
const updateActiveBurnSummary = () => {};
globalThis.FormData = class { append() {} };
globalThis.fetch = async () => { if (fail) throw new Error("down"); return { ok: true }; };
const said = [];
setSettingsStatus = (text, failed) => said.push(text + "|" + !!failed);
check((await saveSettings(true, { burn_eject: true })) === false, "a thrown fetch is a failure");
fail = false;
await saveSettings(true, { burn_dummy: false });
check(said.length === 1, "a later save of another field must not hide the failure: " + said);
await saveSettings(true);
check((await said).join() === "Not saved: could not reach HoloBurn|true,Saved \\u2713|false", said.join());
""")


def test_a_cd_speed_is_not_reported_as_saved():
    body = block("// Auto-save on any change in Settings tab", '$("#btn-settings-ai-test")')
    assert body.index('el.dataset.family === "cd"') < body.index("collectSettingsFromUI()")
    assert 'id="burn-cd-speed-note"' in HTML
    assert '$("#burn-cd-speed-note")?.classList.toggle("hidden", family !== "cd")' in func("syncBurnSpeeds")


def test_a_calibrated_batch_is_named_under_the_default_preset():
    run(func("renderPresetBatchNote") + """
const note = el();
const $$note = note;
globalThis.$ = () => $$note;
let batchCalibratedPreset = "p2";
const appSettings = { default_preset: "p1" };
const presetsById = new Map([["p2", { id: "p2" }]]);
const presetDisplayName = () => "My batch";
renderPresetBatchNote();
check(note.textContent.includes("My batch"), note.textContent);
batchCalibratedPreset = "p1";
renderPresetBatchNote();
check(note.textContent === "", "no note when they agree");
""")


def test_settings_offer_fit_to_ring_and_names_match():
    cards = HTML[HTML.index('id="set-default-coverage-cards"'):]
    cards = cards[: cards.index("</div>")]
    assert cards.index('data-cov="medium"') < cards.index('data-cov="ring"') < cards.index('data-cov="large"')
    assert "Disc Preset &amp; 3D Hologram Settings" in HTML
    assert "by default</label>" not in HTML
    assert "Model Optimization Budget" not in HTML
    for key in ("settings_preview_quality", "settings_optimize_budget"):
        assert key in JS and f'data-help="{key}"' in HTML
    burn = HTML[HTML.index('id="settings-burn-card"'): HTML.index('id="settings-limits-card"')]
    assert 'id="set-rw-burn-approval"' in burn


def test_fit_to_ring_can_be_the_default_coverage(tmp_path, monkeypatch):
    import server

    monkeypatch.setattr(server, "SETTINGS_FILE", tmp_path / "settings.json")
    assert server._save_settings({"default_coverage": "ring"})["default_coverage"] == "ring"


def test_a_build_with_no_size_follows_a_fit_to_ring_default():
    src = (STATIC.parent / "server.py").read_text(encoding="utf-8")
    assert "fit_ring: Optional[bool] = Form(None),  # the largest size that fits whole between hub and rim; sets width, large" in src
    assert 'fit_ring = not (sized or patches or full_disc is True) and _load_settings()["default_coverage"] == "ring"' in src


def test_the_quick_log_says_what_it_did_and_ignores_a_second_tap():
    run("""
const toasts = [], toast = (t, k) => toasts.push([t, k || ""]);
let activeBatchData = { id: "A-1", media: "dvd" }, loads = 0, offAtFetch = null, status = 200;
const loadBatch = async () => { loads++; };
class FormData { append() {} }
const fetch = async () => { offAtFetch = $("#btn-batch-void").disabled; return reply({}, status); };
""" + func("setQuickLogDisabled") + block("const QUICK_LOG_NAMES", ";") + func("batchAction") + """
await batchAction("add_void");
check(offAtFetch === true && !$("#btn-batch-void").disabled && loads === 1, "buttons off while it runs");
check(toasts[0][0] === "Logged one void disc in A-1. Remove it in Disc Log if that was wrong.", toasts[0][0]);
status = 500;
await batchAction("add_void");
check(toasts[1][0] === "Could not log the disc." && toasts[1][1] === "err", "failure said");
""")


def test_the_spindle_dialog_makes_an_existing_batch_the_main_action():
    run(func("setSpindlePrimary") + """
const use = $("#btn-spindle-use"), create = $("#btn-spindle-create");
setSpindlePrimary(true);
check(use.type === "submit" && create.type === "button" && create.textContent === "Track as a new pack", "existing first");
setSpindlePrimary(false);
check(create.type === "submit" && use.type === "button" && create.textContent === "Track this pack", "create alone");
""")
    html = (STATIC / "index.html").read_text()
    assert html.index('id="spindle-existing"') < html.index('id="spindle-total"')
    assert html.index('id="btn-spindle-create"') < html.index('id="btn-spindle-use"')


def test_batch_tab_names_and_layout():
    html = (STATIC / "index.html").read_text()
    assert html.index('id="batch-new-form"') < html.index('class="batches-grid"')
    assert "btn danger small" not in html[html.index('class="batch-quick-bar"'):html.index('id="batch-log-card"')]
    for text in ("Void / Discarded", "Void / Failed", "+1 Cal<", "Left Total"):
        assert text not in html and text not in JS
    assert 'classList.toggle("hidden", !!b.rewritable)' in func("loadBatch")
    assert '"Editing"' not in func("toggleBatchPanel")
    assert "max-height: none; overflow: visible" in (STATIC / "style.css").read_text()


def test_a_failed_batch_load_says_so_and_stops_the_quick_log():
    run("""
let tried = 0; const libState = { items: [1] };
const fetch = async () => reply({}, 500);
""" + func("setQuickLogDisabled") + func("showBatchLoadError") + func("loadBatch") + """
await loadBatch();
check($("#batch-history").innerHTML.includes("Could not load batches."), "said");
check($("#btn-batch-good").disabled, "quick log off");
""")
