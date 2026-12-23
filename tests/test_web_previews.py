"""On-screen previews in app.js: late loads, what the zoetrope preview may change, and the CD picture square."""

from jsharness import block, func, run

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
const zoeState = {}, ZOE_MAX_FRAMES = 120, drawZoetropeCanvas = () => {};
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
const art2dLayout = () => ({ width: 100, moveX: 23, moveY: 0, rotate: 0, repeat: "none" });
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
