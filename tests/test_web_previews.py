"""On-screen previews in app.js: late loads, what the zoetrope preview may change, and the CD picture square."""

import sys
from pathlib import Path

from jsharness import block, func, run

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))


def block_of(source: str, start: str, end: str) -> str:
    i = source.index(start)
    return source[i : source.index(end, i) + len(end)]

# Images that load only when the test says so, in any order.
IMAGES = r"""
const made = [];
class Image { constructor() { this.width = 4; this.height = 4; made.push(this); } set src(v) { this.url = v; } get src() { return this.url; } }
const URL = { createObjectURL: (f) => "blob:" + f.name, revokeObjectURL() {} };
"""
TICKETS = block("const previewLoads", ";\n") + func("previewTicket") + func("cancelHoloLoads")


def test_a_late_hologram_picture_does_not_replace_the_newer_one_or_fill_a_cleared_slot():
    run(IMAGES + TICKETS + r"""
const holoPreviewState = { image: null, depthData: null };
const setHoloPreviewStatus = () => {}, scheduleHoloPreview = () => {};
const sampleDepthMapImage = (i) => i.url;
""" + func("loadImagePreview") + func("loadDepthFilePreview") + r"""
loadImagePreview("big"); loadImagePreview("small");
made[1].onload(); made[0].onload();
check(holoPreviewState.image.url === "small", "older picture won");
loadDepthFilePreview("old-depth"); loadDepthFilePreview(null); made[2].onload();
check(holoPreviewState.depthData === null, "cleared depth map came back");
loadImagePreview("x"); cancelHoloLoads(); holoPreviewState.image = null; made[3].onload();
check(holoPreviewState.image === null, "cleared picture came back");
""")


def test_late_tilt_and_art2d_loads_are_dropped():
    run(IMAGES + TICKETS + r"""
const tiltPreviewState = { images: [null, null] }, art2dPreviewState = { img: null, label: "" };
const drawTiltArtPreview = () => {}, drawArt2dPreview = () => {};
""" + func("loadTiltSlotFromUrl") + func("loadTiltSlotFromFile") + func("loadArt2dPreviewSrc") + r"""
loadTiltSlotFromUrl(0, "old"); loadTiltSlotFromFile(0, null); made[0].onload();
check(tiltPreviewState.images[0] === null, "cleared tilt slot filled again");
loadTiltSlotFromFile(1, { name: "big" }); loadTiltSlotFromUrl(1, "new"); made[2].onload(); made[1].onload();
check(tiltPreviewState.images[1].url === "new", "older tilt picture won");
loadArt2dPreviewSrc("old", "old"); loadArt2dPreviewSrc(null); made[3].onload();
check(art2dPreviewState.img === null, "cleared 2D art came back");
""")


def test_a_late_zoetrope_answer_is_dropped():
    run(IMAGES + TICKETS + r"""
const zoeState = {}, ZOE_MAX_FRAMES = 120, zoeSpaceKey = () => "", drawZoetropeCanvas = () => {};
class FormData { get() { return "16"; } }
const waiting = [];
const fetch = () => { const d = deferred(); waiting.push(d); return d.promise; };
const answer = (name) => ({ ok: true, headers: { get: () => null }, blob: async () => ({ name }) });
""" + func("renderZoetropePreview") + r"""
const first = renderZoetropePreview(), second = renderZoetropePreview();
waiting[1].resolve(answer("new")); await second;
made[0].onload();
waiting[0].resolve(answer("old")); await first;
check(made.length === 1 && zoeState.img.url === "blob:new", "older answer replaced the newer one");
const third = renderZoetropePreview();
previewTicket("zoe"); zoeState.img = null;
waiting[2].resolve({ ok: false, json: async () => ({ detail: "late error" }) }); await third;
check($("#zoe-preview-info").textContent !== "late error" && zoeState.img === null, "answer for a cleared source was shown");
""")


def test_zoetrope_preview_only_colours_the_picture_the_server_drew():
    # The server has inverted and cut the frames already: a second pass would light the whole dark background.
    run(r"""
const zoeState = { img: { src: "a" } };
const zoeRingSize = () => 2, pvTok = () => ({ light: false }), hslToRgb = () => [255, 255, 255];
let out = null;
const source = [0, 0, 0, 255,  255, 255, 255, 255,  0, 0, 0, 255,  255, 255, 255, 255];
document.createElement = () => ({ getContext: () => ({ drawImage() {},
  getImageData: () => ({ data: Uint8ClampedArray.from(source) }), putImageData: (d) => { out = d.data; } }) });
$("#form-zoetrope [name=x]");
const form = $("#form-zoetrope");
const fields = { threshold: { value: "0.5" }, engine: { value: "tilt" }, invert: { checked: true } };
form.querySelector = (s) => fields[s.match(/name="(\w+)"/)[1]];
const mediaKindForForm = () => "dvd";
""" + func("getProcessedZoeRing") + r"""
for (const threshold of ["0.5", ""]) {
  fields.threshold.value = threshold; zoeState.processedCanvas = null;
  getProcessedZoeRing();
  check(out[3] === 0 && out[11] === 0, "dark background lit, threshold " + threshold);
  check(out[7] === 255 && out[15] === 255, "frame not shown, threshold " + threshold);
}
""")


def test_changing_invert_or_threshold_draws_the_zoetrope_preview_again():
    run(r"""
let renders = 0;
const renderZoetropePreview = () => { renders++; };
const zoeState = { live: false };
const inputs = { threshold: el("threshold"), invert: el("invert") };
const zoeForm = { querySelector: (s) => inputs[s.match(/name="(\w+)"/)[1]] };
let queued = null;
globalThis.setTimeout = (fn) => { queued = fn; return 1; };
globalThis.clearTimeout = () => { queued = null; };
""" + block("  let zoeRerender = null;", "}));\n  });\n") + r"""
inputs.invert.handlers.change();
check(queued === null, "rendered without a source");
zoeState.live = true;
inputs.invert.handlers.change(); queued();
inputs.threshold.handlers.input(); queued();
check(renders === 2, "renders: " + renders);
""")


def test_cd_art_is_laid_out_on_the_115_mm_square():
    run(r"""
const pvTok = () => ({ light: false }), art2dPreviewState = {};
const art2dFittedLayout = () => ({ width: 100, moveX: 23, moveY: 0, rotate: 0, repeat: "none" });
const isBdrPresetId = () => false;
const seen = {};
document.createElement = () => ({ getContext: () => ({ rotate() {},
  setTransform: (...a) => { seen.x = a[4]; }, drawImage: (i, x, y, w) => { seen.w = w; },
  getImageData: () => ({ data: [] }), putImageData() {} }) });
""" + func("artPlacements") + func("getEtchedArt2d") + r"""
getEtchedArt2d({ width: 10, height: 10 }, 230, false, 115);
check(Math.abs(seen.w - 200) < 1e-9 && Math.abs(seen.x - 161) < 1e-9, "CD: " + seen.w + " " + seen.x);
getEtchedArt2d({ width: 10, height: 10 }, 240, false, 120);
check(Math.abs(seen.w - 200) < 1e-9 && Math.abs(seen.x - 166) < 1e-9, "DVD: " + seen.w + " " + seen.x);
""")


def test_swap_lr_shows_the_opposite_view_under_the_same_label():
    run(r"""
const holoPreviewState = { mesh: {} };
const pvTok = () => ({}), drawn = [];
const renderMeshToCtx = (ctx, mesh, yaw, pitch, zoom, cx, cy, box, shift) => drawn.push([yaw, shift]);
const nothing = new Proxy({}, { get: () => () => {}, set: () => true });
const fields = { swap: { checked: true } };
const form = $("#form-hologram");
form.querySelector = (s) => fields[(s.match(/name="(\w+)"/) || [])[1]] || null;
const isVerticalParallax = () => false, isSplatDepth = () => false, HOLO_DEFAULT_WIDTH = 26;
$("#holo-mode-input").value = "model";
""" + func("getHoloFormVals") + func("holoSwapTilt") + func("holoViewAt") + func("drawViewPanel") + r"""
const v = { ...getHoloFormVals(), yaw: 10, pitch: 0, turn: 6, views: 3, tilt: 1 };
check(v.swap === true, "swap not read");
check(holoViewAt(holoSwapTilt(v)).yaw === holoViewAt({ ...v, tilt: -1 }).yaw, "disc view not reversed");
drawViewPanel(nothing, { px: 0, py: 0, pw: 10, ph: 10, cx: 5, yaw: 16, shift: -1, label: "Left" }, v);
check(drawn[0][0] === 4 && drawn[0][1] === 1, "side panel: " + drawn[0]);
""")


def test_splat_depth_mode_has_no_front_pivot():
    run(r"""
const isVerticalParallax = () => false, HOLO_DEFAULT_WIDTH = 26;
$("#holo-mode-input").value = "model"; $("#holo-front-input").value = "true"; $("#holo-splat-render-mode").value = "depth";
""" + func("isSplatDepth") + func("getHoloFormVals") + r"""
check(getHoloFormVals().focus_front === false, "pivot kept for the depth build");
$("#holo-splat-render-row").classList.add("hidden");
check(getHoloFormVals().focus_front === true, "pivot lost for a mesh");
""")


GL = r"""
const uniforms = {}, blits = [];
const gl = new Proxy({ uniform1f: (name, value) => { uniforms[name] = value; } },
  { get: (t, k) => t[k] || (/^[A-Z_0-9]+$/.test(k) ? 1 : () => {}) });
const names = new Proxy({}, { get: (t, k) => k });
const _glHolo = { gl, canvas: {}, loc: names, splatLoc: names, splatProg: {}, vertCount: 0 };
const _initHoloWebGL = () => true, resolveShaderParams = () => ({}), _sortSplatForView = () => false, _bindMeshTexture = () => false;
const _prepareMeshCache = () => ({}), _prepareSplatCache = () => ({ count: 1 }), _MAT3_IDENTITY = [];
const ctx = { canvas: { width: 640, height: 640 }, drawImage: (...a) => blits.push(a) };
"""


def test_a_large_model_on_the_disc_preview_is_neither_cut_nor_enlarged():
    run(GL + func("holoGlSquare") + func("_renderMeshWebGL") + func("_renderSplatWebGL") + r"""
for (const boxPx of [200, 570]) {
  const dest = Math.ceil(boxPx * 1.15);
  _renderMeshWebGL(ctx, {}, 0, 0, 1, 320, 320, boxPx, 0, {});
  const [, x, , w] = blits.at(-1);
  check(w === dest && x === 320 - dest / 2, "mesh drawn " + w);
  // A model point lands uScale/2 of the drawn square from its middle: the same mm size at any GL resolution.
  check(Math.abs(uniforms.uScale * w - boxPx * 1.7) < 1e-9, "mesh scale " + uniforms.uScale);
  _renderSplatWebGL(ctx, {}, 0, 0, 1, 320, 320, boxPx, 0, {});
  const splatW = blits.at(-1)[7];
  check(splatW === dest && Math.abs(uniforms.uScale * splatW - boxPx * 1.7) < 1e-9, "splat drawn " + splatW);
}
check(_glHolo.canvas.width === 512, "GL square " + _glHolo.canvas.width);
""")


def test_a_lost_webgl_context_falls_back_and_is_rebuilt():
    run(r"""
let redraws = 0;
const scheduleHoloPreview = () => { redraws++; };
const _glHolo = { ready: true, meshKey: 1, splatMeshKey: 2, texKey: 3, gl: { isContextLost: () => false } };
const canvas = el("canvas");
""" + func("_watchHoloContext") + func("_initHoloWebGL") + r"""
_watchHoloContext(canvas);
check(_initHoloWebGL() === true, "ready context");
let prevented = false;
canvas.handlers.webglcontextlost({ preventDefault: () => { prevented = true; } });
check(prevented && _initHoloWebGL() === false, "still drawing with a lost context");
check(_glHolo.meshKey === null && _glHolo.splatMeshKey === null && _glHolo.texKey === null, "stale uploads kept");
canvas.handlers.webglcontextrestored();
check(!_glHolo.lost && !_glHolo.ready && redraws === 2, "not set up again");
""")


def test_fit_to_ring_preview_refuses_what_generate_refuses():
    import json

    import parallax

    cases = [(a, vert, bdr) for a in (0.1, 0.25, 0.4, 0.48, 0.55, 1, 2, 2.2, 4, 9) for vert in (False, True) for bdr in (False, True)]
    expected = [not parallax.ring_fits(a, vertical=vert, bdr=bdr) for a, vert, bdr in cases]
    assert any(expected) and not all(expected)
    js = (ROOT / "app/static/parallax.js").read_text(encoding="utf-8")
    server = (ROOT / "app/server.py").read_text(encoding="utf-8")
    assert "This picture is too {shape} to fit the ring. Turn Fit to ring off, or crop the picture." in server
    run(block_of(js, "const RING_INNER_MM", ";\n") + block_of(js, "const RING_OUTER_MM", ";\n")
        + block_of(js, "function ringBox(", "\n}\n") + block_of(js, "function ringRefusal(", "\n}\n") + rf"""
const got = {json.dumps(cases)}.map(([a, v, b]) => ringRefusal(a, v, b));
check(JSON.stringify(got.map(Boolean)) === JSON.stringify({json.dumps(expected)}), "differs from parallax.py");
check(ringRefusal(0.1, false, false) === "This picture is too tall and narrow to fit the ring. Turn Fit to ring off, or crop the picture.", "text");
""")


def test_wiggle_stops_painting_a_hidden_preview():
    run(r"""
let paints = 0, tick_ = null, modalOpen = false;
const holoPreviewState = {}, syncTiltSliders = () => {}, scheduleTiltOnly = () => paints++, isPreviewModalOpen = () => modalOpen;
globalThis.setInterval = (fn) => { tick_ = fn; return 1; };
""" + func("toggleHoloWiggle") + r"""
toggleHoloWiggle();
tick_(); check(paints === 0, "painted a hidden tab");
modalOpen = true; tick_(); check(paints === 1, "expanded preview not painted");
modalOpen = false; $("#tab-hologram").classList.add("active"); tick_(); check(paints === 2, "tab not painted");
""")


def test_escape_on_a_question_leaves_the_dialog_under_it_open():
    run(r"""
let keydown = null;
const closed = [];
document.addEventListener = (type, fn) => { keydown = fn; };
const closeHoloPreviewModal = () => closed.push("preview"), closeHelpModal = () => closed.push("help");
const closeLibraryPicker = () => closed.push("picker"), closeConfirmDialog = () => closed.push("confirm");
""" + block('document.addEventListener("keydown", (e) => {\n  if (e.key === "Escape") {\n    // A question', "\n  }\n});\n") + r"""
let stopped = false;
const press = () => keydown({ key: "Escape", stopImmediatePropagation: () => { stopped = true; } });
press();
check(stopped && closed.join() === "confirm", "question open: " + closed);
$("#confirm-modal").classList.add("hidden"); closed.length = 0; stopped = false;
press();
check(!stopped && closed.includes("help"), "no question: " + closed);
""")


def test_spin_preview_plays_the_frames_in_order():
    # A positive canvas angle is clockwise, and frame i sits i steps clockwise from the top (the test below).
    run(r"""
let click, tick;
const $ = (sel) => (sel === "#btn-zoe-spin" ? { addEventListener: (_, f) => (click = f) } : { value: "1.0", classList: { contains: () => true } });
const zoeState = { spinTimer: null, angle: 0 }, drawZoetropeCanvas = () => {};
globalThis.setInterval = (f) => ((tick = f), 1);
""" + block('$("#btn-zoe-spin")?.addEventListener', "\n});\n") + r"""
click({ currentTarget: {} });
const atTop = () => { const step = 2 * Math.PI / 16; return ((Math.round(-zoeState.angle / step) % 16) + 16) % 16; };
const seen = [atTop()];
for (let k = 0; k < 40; k++) { tick(); if (atTop() !== seen[seen.length - 1]) seen.push(atTop()); }
check(seen.length > 4 && seen.every((f, i) => f === i), "frames at the window: " + seen);
""")


def test_zoetrope_frames_are_laid_out_clockwise_from_the_top():
    from PIL import Image

    import server

    frames = [Image.new("L", (10, 10), v) for v in (255, 100, 0, 0)]  # frame 0 bright, frame 1 grey
    disc = server._compose_zoetrope_disc(frames, threshold=None, size=400)
    x0, y0, x1, y1 = disc.point(lambda p: 255 if 60 < p < 140 else 0).getbbox()
    assert x0 > 200 and y0 < 200 < y1  # a quarter turn clockwise from the top is the right-hand side
