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
