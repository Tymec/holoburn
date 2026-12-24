"""The web controls of the Mixtape middle ring and of "Run the picture through the files"."""

import json
import re
from pathlib import Path

from tests.jsharness import block, func, run

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")

HIDDEN = {"zone": "outer", "hidden": True, "share": 0.25, "hidden_problem": None, "layout": {
    "hidden": True, "summary": "Your files take 500 of 1000 turns.", "wide_files": 22,
    "wide_file_names": ["a.mp3", "<b>.jpg"], "widest_um": 40}}


def render(name: str, state: dict, script: str) -> None:
    run(f"const mixtapeState = {json.dumps(state)};\n" + func(name)
        + '$("#mixtape-hidden").setAttribute = (k, v) => { $("#mixtape-hidden").dataset[k] = v; };\n'
        + '$("#mixtape-hidden").removeAttribute = (k) => { delete $("#mixtape-hidden").dataset[k]; };\n'
        + f"{name}();\n" + script)


def test_switch_is_off_says_experimental_and_tells_the_truth():
    m = re.search(r'<input[^>]*id="mixtape-hidden"[^>]*>', HTML)
    assert m and 'role="switch"' in m.group(0) and "checked" not in m.group(0)
    assert 'aria-describedby="mixtape-hidden-help mixtape-hidden-reason"' in m.group(0)
    assert "<span>Run the picture through the files (Experimental)</span>" in HTML
    help_text = re.search(r'id="mixtape-hidden-help">(.*?)</p>', HTML).group(1)
    for part in ("not perfect", "fainter where the files are", "not tried on a real disc yet"):
        assert part in help_text
    share = re.search(r'<input[^>]*id="mixtape-share"[^>]*>', HTML).group(0)
    assert 'value="25"' in share and 'min="10"' in share and 'max="50"' in share


def test_middle_ring_card_and_start():
    assert 'data-zone="middle"' in HTML and "<strong>Middle Ring</strong>" in HTML
    field = re.search(r'<input[^>]*id="mixtape-middle-mm"[^>]*>', HTML).group(0)
    assert 'min="20"' in field and 'max="60"' in field and 'placeholder="Centred"' in field


def test_saves_reads_back_and_sends_the_fields():
    for field in ("middle_mm", "hidden", "share"):
        assert f'fd.append("{field}"' in JS
    for field in ("middle_mm", "hidden", "share", "hidden_problem"):
        assert f"data.{field}" in JS
    check_query = block("const q = new URLSearchParams({", "});")
    assert "hidden:" in check_query and "share:" in check_query and "middle_mm:" in check_query


def test_hidden_shows_cost_and_names_the_wide_files():
    render("renderMixtapeHidden", HIDDEN, """
check($("#mixtape-hidden").checked && !$("#mixtape-hidden-options").classList.contains("hidden"), "on");
check($("#mixtape-share").value === "25" && $("#mixtape-share-val").textContent === "25 %", "share");
check($("#mixtape-hidden-summary").textContent === "Your files take 500 of 1000 turns.", "cost");
const wide = $("#mixtape-hidden-wide");
check(!wide.classList.contains("hidden"), "warning");
check(wide.textContent === "These files may show as thin rings: a.mp3, <b>.jpg, and 20 more.", wide.textContent);
mixtapeState.layout.wide_files = 0;
renderMixtapeHidden();
check(wide.classList.contains("hidden"), "no warning");
""")


def test_problem_blocks_turning_on_but_not_off():
    state = {**HIDDEN, "hidden": False, "hidden_problem": "A CD cannot.", "layout": {}}
    render("renderMixtapeHidden", state, """
const t = $("#mixtape-hidden"), r = $("#mixtape-hidden-reason");
check(t.dataset["aria-disabled"] === "true" && r.textContent === "A CD cannot." && !r.classList.contains("is-error"), "off");
check($("#mixtape-hidden-options").classList.contains("hidden"), "no options");
mixtapeState.hidden = true;
renderMixtapeHidden();
check(!("aria-disabled" in t.dataset) && r.classList.contains("is-error"), "can turn off");
""")


def test_middle_start_shows_where_the_ring_is():
    state = {"zone": "middle", "middle_mm": None, "layout": {"middle_mm": 38.52, "middle_range_mm": [27, 52.25]}}
    run(f"""const mixtapeState = {json.dumps(state)};
{func("renderMixtapeMiddle")}
renderMixtapeMiddle();
check($("#mixtape-middle-mm").value === "" && !$("#mixtape-middle").classList.contains("hidden"), "centred");
check($("#mixtape-middle-hint").textContent.includes("Now at 38.5 mm. These files allow 27.0 to 52.3 mm"), $("#mixtape-middle-hint").textContent);
check($("#mixtape-middle-mm").min === 27 && $("#mixtape-middle-mm").max === 52, "the buttons stay in the allowed range");
mixtapeState.zone = "outer";
renderMixtapeMiddle();
check($("#mixtape-middle").classList.contains("hidden"), "only for a middle ring");
""")


def test_hidden_files_do_not_shrink_the_picture_and_are_still_drawn():
    lay = {"fits": True, "hidden": True, "bands": [{}]}
    run(f"""const mixtapeState = {{ enabled: true, files: [{{}}], layout: {json.dumps(lay)} }};
const mixtapeGenSeed = null, mixtapeGenEnabled = {{}};
const mixtapeBands = () => [{{ zone: "outer", r0: 40, r1: 58 }}], freeSpace = () => "shrunk";
{func("filesLayout")}
{block("window.mixtapeSpace = (form) => {", "  };")}
check(filesLayout("form-hologram") === mixtapeState.layout, "drawn");
check(window.mixtapeSpace("form-hologram") === null, "not fitted");
mixtapeState.layout.hidden = false;
check(window.mixtapeSpace("form-hologram") === "shrunk", "fitted");
""")


def test_files_veil_gives_the_light_of_the_spec():
    """White keeps 1 - f of its light plus the haze, black gets the haze (docs/specs/hidden-mixtape.md)."""
    run("const FILE_HAZE = 0.08;" + func("filesVeil") + """
const light = (v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
for (const f of [0.1, 0.25, 0.5]) {
  const { alpha, grey } = filesVeil(f);
  const black = light(alpha * grey / 255), white = light(1 - alpha + alpha * grey / 255);
  check(Math.abs(black - 0.08 * f) < 0.001, `haze ${f}: ${black}`);
  check(Math.abs(white - (1 - f + 0.08 * f)) < 0.005, `light ${f}: ${white}`);
}
check(filesVeil(0).alpha < 1e-9, "no files, no veil");
""")
    assert "const FILE_HAZE = 0.08;" in JS


def test_files_veil_fades_on_the_side_of_the_picture():
    run("const FILE_HAZE = 0.08;" + func("filesVeil") + func("drawFilesVeil") + """
const stops = (zone, soft) => {
  const out = [];
  const ctx = { createRadialGradient: () => ({ addColorStop: (at, c) => out.push([at, Number(c.split(",")[3].slice(0, -1))]) }),
    beginPath() {}, arc() {}, fill() {} };
  drawFilesVeil(ctx, 0, 0, 1, { zone, r0: 40, r1: 50 }, 0.25, soft);
  check(out.every((s, i) => !i || s[0] >= out[i - 1][0]), `${zone}: stops in order`);
  return [out[0][1] > 0, out.at(-1)[1] > 0];
};
check(String(stops("outer", 4)) === "false,true", "outer");
check(String(stops("inner", 4)) === "true,false", "inner");
check(String(stops("middle", 40)) === "false,false", "middle");
check(String(stops("outer", 0)) === "true,true", "no soft edge");
""")


def test_with_files_button_on_every_disc_preview():
    buttons = re.findall(r"<button[^>]*files-look-btn[^>]*>With Files</button>", HTML)
    assert len(buttons) == 6
    for form in ("hologram", "tilt", "art2d", "zoetrope"):
        assert any(f'data-form="form-{form}"' in b for b in buttons)
    assert all('aria-pressed="true"' in b and "btn hidden" in b for b in buttons)


def test_zone_names():
    run(block("const zoneName = ", ";\n") + 'check(zoneName("middle") === "Middle Ring" && zoneName("inner") === "Inner Hub", "names");')
