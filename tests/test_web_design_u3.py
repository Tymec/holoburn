"""Generator screens: touch and drag on the previews, the Mixtape question, and settings a disc kind ignores."""

from pathlib import Path

from jsharness import JS, block, func, run

STATIC = Path(__file__).resolve().parents[1] / "app/static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")


def test_a_finger_moves_the_hologram_only_from_the_picture_and_only_after_a_few_pixels():
    run(r"""
const fields = { '[name="move_x"]': el(), '[name="move_y"]': el(), '[name="width"]': el(), '[name="preset"]': el() };
$("#form-hologram").querySelector = (s) => fields[s];
const canvas = el("canvas");
canvas.width = canvas.height = 600;
canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 300, height: 300 });
canvas._picBoxes = [{ m: { a: 1, b: 0, c: 0, d: 1, e: 300, f: 450 }, w: 100, h: 100 }]; // drawn low on the disc
const discGrid = { snap: false }, discGridMm = () => 1, holoMoveLimits = () => ({ x: [-60, 60], y: [-60, 60] });
const getHoloFormVals = () => ({}), isBdrPresetId = () => false, isHoloFullDisc = () => false;
const setHoloFitRing = () => {}, setCoverageCardActive = () => {}, updateHoloDrawerSummaries = () => {}, scheduleHoloPreview = () => {};
""" + block("const DRAG_SLOP_PX", ";\n") + func("dragStarted") + func("pictureAt") + func("bindDiscInteractions") + r"""
bindDiscInteractions(canvas);
const at = (x, y, more) => ({ pointerId: 1, button: 0, pointerType: "touch", clientX: x, clientY: y, preventDefault() { calls.push("prevent"); }, ...more });
const x = fields['[name="move_x"]'], w = fields['[name="width"]'];
// a swipe that starts beside the picture scrolls the page
canvas.handlers.touchstart({ touches: [at(20, 20)], preventDefault() { calls.push("prevent"); } });
canvas.handlers.pointerdown(at(20, 20));
canvas.handlers.pointermove(at(80, 20));
canvas.handlers.wheel(at(20, 20, { deltaY: -100 }));
check(x.value === "" && w.value === "" && calls.length === 0, "moved or blocked scrolling off the picture");
// on the picture: a tap moves nothing, a drag does
canvas.handlers.touchstart({ touches: [at(150, 225)], preventDefault() { calls.push("prevent"); } });
check(calls.length === 1, "a drag on the picture would also scroll the page");
canvas.handlers.pointerdown(at(150, 225));
canvas.handlers.pointermove(at(153, 227));
check(x.value === "", "a shaky tap moved the picture");
canvas.handlers.pointermove(at(190, 225));
check(Number(x.value) > 0, "a drag from the picture did not move it");
""")


def test_a_swipe_on_the_tilt_and_art_previews_scrolls_the_page():
    for name in ("bindTiltInteractions", "bindArt2dLayout"):
        assert 'e.pointerType === "touch"' in func(name) and "dragStarted(drag, e)" in func(name)
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert "cursor: move; touch-action: pan-y" in css and "cursor: move; touch-action: none" not in css


def test_a_mixtape_that_would_be_left_out_is_asked_about_before_the_build():
    run(r"""
let why = "This ISO will have no Mixtape files. Too big.", answer = false, asked = null;
window.mixtapeDroppedReason = () => why;
const confirmDialog = async (o) => { asked = o; return answer; };
""" + func("confirmWithoutMixtape") + r"""
check((await confirmWithoutMixtape("form-hologram")) === false, "built although the question was cancelled");
check(asked.title === "Build Without Mixtape?" && asked.okText === "Build Without Mixtape", "wrong question");
why = ""; asked = null;
check((await confirmWithoutMixtape("form-hologram")) === true && asked === null, "asked although nothing is dropped");
""")
    for form in ("hologram", "tilt", "zoetrope"):
        handler = block(f'$("#form-{form}")?.addEventListener("submit"', "\n});\n")
        assert f'confirmWithoutMixtape("form-{form}")' in handler and "alert(" not in handler


def test_generate_without_a_source_points_at_the_pick_button():
    run(r"""
let fields = new Map([["library_item_id", ""], ["mixtape_enabled", "false"]]);
class FormData { constructor() { return fields; } }
const addProjectCarry = () => {}, toast = (m) => calls.push(m);
""" + func("hasSource") + r"""
check(!hasSource({ id: "form-hologram" }, "#holo-sec-source") && calls[0] === "Pick a 3D source first.", "no warning");
fields.set("library_item_id", "abc");
check(hasSource({ id: "form-hologram" }, "#holo-sec-source"), "a picked source was refused");
""")


def test_gratings_and_disc_engine_are_hidden_where_the_disc_ignores_them():
    assert 'id="tilt-gratings-field"' in HTML and 'id="zoe-engine-field"' in HTML
    assert "param-insight" not in HTML.split('id="form-tilt"')[1].split("</form>")[0]
    assert 'mediaKindForForm(form) === "bdr" ? ""' in func("drawTiltToCanvas")
    sync = func("syncBdrPanels")
    assert "#tilt-gratings-field" in sync and "#zoe-engine-field" in sync
    assert 'mediaKindForForm(form) === "dvd" ?' in func("getProcessedZoeRing")
