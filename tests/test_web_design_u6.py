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
