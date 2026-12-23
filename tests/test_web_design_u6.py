"""Design findings for Batches and Settings (D14, D15, D16)."""

from pathlib import Path

from jsharness import JS, block, func, run

STATIC = Path(__file__).resolve().parents[1] / "app/static"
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
