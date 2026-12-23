"""Visual system and keyboard / assistive technology (design audit X1, X2)."""

import re
from pathlib import Path

from jsharness import JS, block, func, run

STATIC = Path(__file__).resolve().parents[1] / "app/static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")


def test_static_text_is_not_painted_like_a_control_and_dim_states_match():
    for selector in (".range-val", ".step-num", ".preset-table code", ".batch-stat.accent .val"):
        body = re.search(rf"^{re.escape(selector)} \{{([^}}]*)\}}", CSS, re.M).group(1)
        assert "accent" not in body.split("color:", 1)[1].split(";")[0], selector
    assert "is-bdr {" not in CSS and "#15803d" not in CSS and "0.85em" not in CSS
    assert ':root[data-theme="light"] .wiz-step.done .wiz-num { color: #fff; }' in CSS
    for dim in re.findall(r"(?:select[^{}\n]*:disabled|num-step[^{}]*(?:disabled|readonly)\)?)[^{}\n]*\{[^}]*?opacity: ([\d.]+)", CSS):
        assert dim == "0.45"


def test_the_sidebar_is_navigation_with_a_skip_link():
    rail = HTML[HTML.index('<nav class="rail"') : HTML.index("</nav>", HTML.index('<nav class="rail"'))]
    assert 'role="tab' not in rail and "aria-selected" not in rail and 'aria-current="page"' in rail
    assert HTML.index('href="#main"') < HTML.index('<nav class="rail"') and 'id="main" tabindex="-1"' in HTML
    assert 'setAttribute("aria-current", "page")' in func("switchTab")


def test_the_chosen_option_is_said_not_only_coloured():
    run(func("syncChosen") + r"""
const b = (on, role) => { const e = el(); const a = {}; e.a = a; e.getAttribute = () => role; e.setAttribute = (k, v) => { a[k] = v; }; if (on) e.classList.add("active"); return e; };
const items = [b(true, null), b(false, null), b(true, "radio")];
syncChosen({ querySelectorAll: () => items });
check(items[0].a["aria-pressed"] === "true" && items[1].a["aria-pressed"] === "false", "toggle buttons");
check(items[2].a["aria-checked"] === "true" && !("aria-pressed" in items[2].a), "radio cards");
""")
    for group in ("holo-optics-cards", "tilt-shading-cards", "zoe-shading-cards", "mixtape-zone-cards"):
        start = HTML.index(f'id="{group}"')
        first = HTML[HTML.index("<button", start) : HTML.index(">", HTML.index("<button", start))]
        assert 'role="radio"' in first and "aria-checked" in first, group


def test_arrow_keys_move_the_choice_in_a_radio_group():
    run("\n".join([func("enabledRadios"), func("rovingRadios")]) + r"""
let keydown; document.addEventListener = (t, fn) => { keydown = fn; };
const MutationObserver = class { observe() {} };
const radio = (checked, disabled) => {
  const r = el(); r.disabled = disabled; r.getAttribute = () => String(checked);
  r.click = () => { r.clicked = true; }; r.focus = () => { r.focused = true; };
  r.closest = (s) => (s === '[role="radio"]' ? r : group);
  return r;
};
const items = [radio(true, false), radio(false, true), radio(false, false)];
const group = { querySelectorAll: () => items };
document.querySelectorAll = () => [group];
""" + block("(function initRadioGroups() {", "\n})();") + r"""
check(items.map((r) => r.tabIndex).join() === "0,-1,-1", "one Tab stop");
keydown({ key: "ArrowRight", target: items[0], preventDefault() {} });
check(items[2].clicked && items[2].focused && !items[1].clicked, "skips the disabled one");
keydown({ key: "ArrowLeft", target: items[0], preventDefault() {} });
check(items[2].clicked, "wraps");
""")


def test_a_job_status_is_said_once_and_not_on_top_of_its_toast():
    run("let currentJobId = 'j1';\n" + block('let saidJobStatus = "";', "\n") + func("announceJobStatus") + r"""
const said = []; let text = "";
Object.defineProperty($("#job-announce"), "textContent", { get: () => text, set: (v) => { text = v; said.push(v); } });
$("#console-job-title").textContent = "Build Cat";
announceJobStatus("running", false);
for (const s of ["queued", "queued", "running", "running", "done", "failed"]) announceJobStatus(s, true);
check(said.join("|") === "Build Cat: queued|Build Cat: running", said.join("|"));
announceJobStatus("done", "all");
check(said.at(-1) === "Build Cat: done", "a job picked from the list has no toast");
""")
    assert 'role="progressbar"' in HTML and 'removeAttribute("aria-valuenow")' in func("setConsoleProgress")


def test_an_error_is_tied_to_its_field():
    run(func("setFieldError") + r"""
const f = el(); const a = {}; let focused = 0;
f.setAttribute = (k, v) => { a[k] = v; }; f.removeAttribute = (k) => { delete a[k]; }; f.focus = () => focused++;
setFieldError(f, "x-error", true);
check(a["aria-invalid"] === "true" && a["aria-describedby"] === "x-error" && focused === 1, "marked");
setFieldError(f, "x-error", false);
check(!("aria-invalid" in a) && !("aria-describedby" in a), "cleared");
""")
    for name in ("showConfirmPinError", "showFormError", "syncArt2dWidthLimit"):
        assert "setFieldError(" in func(name), name


def test_a_help_button_stays_out_of_the_field_name():
    run(func("captionOf") + func("nameFromCaption") + r"""
const field = el(); const a = {}; field.hasAttribute = (k) => k in a; field.setAttribute = (k, v) => { a[k] = v; };
let help = true;
const row = { classList: { contains: () => true }, cloneNode: () => ({ textContent: " Project Name ", querySelectorAll: () => [{ remove() {} }] }) };
const label = { childNodes: [], querySelector: (s) => (s === ".help-btn" ? { parentElement: row } : s === "span" ? null : field) };
nameFromCaption(label);
check(a["aria-label"] === "Project Name", a["aria-label"]);
delete field.dataset.captionName; a["aria-label"] = "Written by hand";
nameFromCaption(label);
check(a["aria-label"] === "Written by hand", "an author's name stays");
""")


def test_crop_sliders_say_which_side_they_cut():
    for axis, lo, hi in (("x", "Left", "Right"), ("y", "Bottom", "Top"), ("z", "Back", "Front")):
        for end, word in (("min", lo), ("max", hi)):
            assert re.search(rf'id="lib-crop-{axis}-{end}" aria-label="{word}[^"]*\({axis.upper()} {end}\)" aria-valuetext', HTML)


def test_focus_follows_a_jump_and_canvases_have_names():
    assert "focusHeading(" in func("switchTab") and "focusHeading(" in func("openSettings")
    for tag in re.findall(r"<canvas [^>]*>", HTML):
        assert 'role="img"' in tag and "aria-label=" in tag, tag
    assert "@media (max-height: 600px)" in CSS
