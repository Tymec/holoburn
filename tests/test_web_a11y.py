"""Dialogs, fields and buttons of the web page: labels, keyboard and focus (audit 31-1 to 31-7)."""

import re
from pathlib import Path

from jsharness import JS, block, func, run

STATIC = Path(__file__).resolve().parents[1] / "app/static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")


def test_a_click_on_a_tag_label_does_not_press_the_first_chip_button():
    start = block('  const label = input.closest("label");\n  if (label) {', "\n  }\n")
    run("const captionOf = () => 'Tags'; let focused = 0;\n"
        "const field = el(); field.focus = () => focused++; const lab = el(); const input = { closest: () => lab };\n"
        + start + r"""
    let prevented = 0;
    lab.handlers.click({ target: { closest: () => null }, preventDefault: () => prevented++ });
    check(prevented === 1 && focused === 1, "caption click goes to the text field");
    lab.handlers.click({ target: { closest: () => ({}) }, preventDefault: () => prevented++ });
    check(prevented === 1, "the x button and the field keep their own click");
    """)


def test_number_label_points_at_the_field():
    assert "label.htmlFor = inp.id;" in func("initCustomNumberInputs")


def test_confirm_dialog_is_above_other_dialogs_and_below_sign_in():
    z = {sel: int(re.search(re.escape(sel) + r" \{[^}]*?z-index: (\d+)", CSS).group(1))
         for sel in (".modal", "#confirm-modal", "#login-modal")}
    assert z[".modal"] < z["#confirm-modal"] < z["#login-modal"]


def test_upload_buttons_are_real_buttons():
    for fid in ("preset-upload", "lib-depth-upload-input"):
        assert f'data-file-for="{fid}"' in HTML
    assert '<label class="btn secondary small file-btn"' not in HTML
    handler = block('$$("[data-file-for]")', "\n")
    run("let clicked = []; const b = el(); b.dataset.fileFor = 'preset-upload';\n"
        "$('#preset-upload').click = () => clicked.push(1); const q = () => [b];\n"
        + handler.replace("$$(", "q(") + "b.handlers.click(); check(clicked.length === 1, 'opens the file field');")


def test_sliders_and_drop_zones_have_a_name():
    for fid in ("holo-distance-range", "holo-copies-range", "holo-seam-feather-range"):
        assert re.search(rf'id="{fid}" aria-label="[^"]+"', HTML), fid
    assert "`${caption}: ${state}`" in func("enhanceFileInput")
    run(func("captionOf") + r"""
    const text = (t) => ({ nodeType: 3, textContent: t });
    const span = { nodeType: 1, childNodes: [text(" Left Eye Image ")] };
    check(captionOf({ childNodes: [text("\n "), span], querySelector: () => span }) === "Left Eye Image", "span caption");
    check(captionOf({ childNodes: [text(" Tags ")], querySelector: () => null }) === "Tags", "text caption");
    check(captionOf(null) === "", "no label");
    """)


def test_focus_goes_back_after_a_dialog_that_focused_itself():
    body = block("(function initModalFocus() {", "\n})();")
    run(r"""
    let focusin, observe;
    const opener = el(); const inside = el(); let back = 0;
    for (const e of [opener, inside]) { e.offsetWidth = 1; }
    opener.focus = () => back++;
    const modal = el(); modal.classList.add("modal"); modal.contains = (x) => x === inside;
    document.addEventListener = (t, fn) => { if (t === "focusin") focusin = fn; };
    document.querySelectorAll = () => [modal]; document.contains = () => true; document.body = el();
    global.MutationObserver = class { constructor(fn) { observe = fn; } observe() {} };
    """ + body + r"""
    focusin({ target: opener }); focusin({ target: inside });
    document.activeElement = inside; // the dialog focused its own button before it was seen open
    observe([{ target: modal }]);
    modal.classList.add("hidden");
    observe([{ target: modal }]);
    check(back === 1, "focus back on the button that opened it");
    """)


def test_new_disc_button_says_2d_art_for_a_cd():
    assert 'id="btn-project-new-label"' in HTML
    assert '"New 2D Art" : "New 3D Hologram"' in func("syncMediaKind")
    assert 'switchTab(cdContext() ? "art2d" : "hologram")' in JS
