// Vertical parallax (docs/specs/vertical-parallax.md): the Parallax switch on the 3D Hologram and Tilt tabs, and
// the geometry their previews share. A vertical disc is looked at turned a quarter turn clockwise, so a picture
// the engine puts at 12 o'clock is seen at 3 o'clock. Move X/Y always describe the disc as the user sees it.
// Loaded before app.js; everything that needs app.js runs later, from its calls or from events.

const PARALLAX_FORMS = {
  "#form-hologram": {
    input: "#holo-parallax-input",
    // Where Move 0,0 sits, in mm from the disc centre (right, up).
    origin: { horizontal: [0, 41], vertical: [41, 0] },
    limits: { horizontal: { x: [-40, 40], y: [-30, 30] }, vertical: { x: [-30, 30], y: [-40, 40] } },
  },
  "#form-tilt": {
    input: "#tilt-parallax-input",
    origin: { horizontal: [0, 41], vertical: [0, 41] }, // the pictures' own 120 mm canvas turns as a whole
    limits: { horizontal: { x: [-40, 40], y: [-50, 30] }, vertical: { x: [-71, 71], y: [-81, -1] } },
  },
};

// A full-disc hologram (experimental; the engine's --full-disc) is centred on the disc centre, up to this many mm
// each way, and may be moved up to FULL_DISC_MOVE_MM each way on both axes. Mirrors parallax.py.
const FULL_DISC_MM = 116;
const FULL_DISC_MOVE_MM = 40;

// The Move X/Y limits ({ x: [lo, hi], y: [lo, hi] }) of a hologram picture as the form gives it: the DVD engine stops
// there and the server refuses more. A BD-R picture is not clamped, so it may sit lower.
function holoMoveLimits(v) {
  if (v.full_disc) return { x: [-FULL_DISC_MOVE_MM, FULL_DISC_MOVE_MM], y: [-FULL_DISC_MOVE_MM, FULL_DISC_MOVE_MM] };
  if (v.bdr && !v.vertical) return { x: [-40, 40], y: [-45, 30] };
  return PARALLAX_FORMS["#form-hologram"].limits[v.vertical ? "vertical" : "horizontal"];
}

function isVerticalParallax(formSel) {
  return $(PARALLAX_FORMS[formSel].input)?.value === "vertical";
}

// Move X/Y that keep a picture on the same spot of the disc when the axis changes: the turn takes (x, y) to (y, -x).
function turnParallaxMove(formSel, toAxis, moveX, moveY) {
  const { origin } = PARALLAX_FORMS[formSel];
  const from = origin[toAxis === "vertical" ? "horizontal" : "vertical"];
  const to = origin[toAxis];
  const x = from[0] + moveX, y = from[1] + moveY;
  const [nx, ny] = toAxis === "vertical" ? [y, -x] : [-y, x];
  return { move_x: nx - to[0] || 0, move_y: ny - to[1] || 0 }; // "|| 0" also turns -0 into 0
}

// A coverage preset (written for horizontal discs) as Move X/Y for the form's current axis.
function parallaxPlacement(formSel, cfg) {
  return isVerticalParallax(formSel) ? { ...cfg, ...turnParallaxMove(formSel, "vertical", cfg.move_x, cfg.move_y) } : cfg;
}

// Size and centre (mm, as seen on the turned disc) of a vertical hologram picture. Mirrors StereoPair.cs and
// parallax.py fitted_box: on the disc the picture lies on its side, so its width is what has to fit the band.
// A full-disc picture (v.full_disc) is centred on the disc centre instead.
function verticalHoloBox(v, aspect) {
  const full = !!v.full_disc, large = !!v.large || full;
  const a = 1 / Math.max(0.01, aspect || 1); // width / height on the disc
  let across = Math.min(Math.max(v.width * a, 15), large ? 116 : 80);
  let radial = across / a;
  const limit = full ? FULL_DISC_MM : large ? 80 : 30;
  if (radial > limit) { radial = limit; across = limit * a; }
  while (!large && across >= 10 && Math.hypot(across / 2, 25.6 + radial) > 57.3) { across *= 0.97; radial *= 0.97; }
  const { x, y } = holoMoveLimits({ ...v, vertical: true });
  const clamp = (n, [lo, hi]) => Math.max(lo, Math.min(hi, n));
  return {
    wMm: radial, hMm: across,
    xMm: (full ? 0 : large ? 41 : 25.6 + radial / 2) + clamp(v.move_x, x),
    yMm: clamp(v.move_y, y),
  };
}

// The picture a hologram preview shows for the current view: { img, sx, sw } is the part of `img` to draw.
function holoViewPicture(v, shift) {
  const s = holoPreviewState;
  const whole = (img) => (img ? { img, sx: 0, sw: img.width, aspect: img.width / (img.height || 1) } : null);
  if (v.mode === "sbs" && s.image) {
    const form = $("#form-hologram");
    const half = s.image.width / 2;
    const right = (shift > 0) !== !!form.querySelector('[name="cross_eyed"]')?.checked;
    const squeeze = form.querySelector('[name="squeezed"]')?.checked ? 2 : 1;
    return { img: s.image, sx: right ? half : 0, sw: half, aspect: (half * squeeze) / (s.image.height || 1) };
  }
  if (v.mode === "two") return whole((shift > 0 ? s.rightImage : s.leftImage) || s.image);
  if (v.mode === "frames" && s.frameImages?.length) {
    return whole(s.frameImages[Math.round(((shift + 1) / 2) * (s.frameImages.length - 1))]);
  }
  return whole(s.image);
}

// A new 3D hologram is this wide (mm): the largest whole-mm square that leaves a CD's worth (700 MB) of Mixtape data
// in the outer ring of a DVD clear. Saved projects keep their own width.
const HOLO_DEFAULT_WIDTH = 26;
// How far a hologram's box may reach into the Mixtape ring (mm) before it counts as overlapping.
const MIXTAPE_OVERLAP_TOLERANCE_MM = 0.1;

// The largest upright picture that fits whole between the hub and the rim at 12 o'clock: { w, h, cy } in mm.
// aspect is width / height on the disc. Mirrors parallax.py ring_box.
const RING_INNER_MM = 24.5;
const RING_OUTER_MM = 56.5;
function ringBox(aspect) {
  const a = Math.max(0.01, aspect || 1), k = (a * a) / 4 + 1;
  const h = (-RING_INNER_MM + Math.sqrt(RING_INNER_MM ** 2 + k * (RING_OUTER_MM ** 2 - RING_INNER_MM ** 2))) / k;
  return { w: h * a, h, cy: RING_INNER_MM + h / 2 };
}
// Why Generate refuses Fit to Ring for this picture, or "": fitted, it would be narrower than the smallest the disc
// image can draw. Mirrors parallax.py ring_fits and the server's message.
function ringRefusal(aspect, vertical, bdr) {
  const a = Math.max(0.01, aspect || 1);
  if (ringBox(vertical ? 1 / a : a).w >= (bdr ? 8 : 15)) return "";
  return `This picture is too ${vertical ? "wide and low" : "tall and narrow"} to fit the ring. Turn Fit to ring off, or crop the picture.`;
}
// The same as a Large hologram's form values (vertical: as seen on the turned disc). Mirrors parallax.py ring_placement.
function ringPlacement(aspect, vertical) {
  const r2 = (n) => Math.round(n * 100) / 100, down = (n) => Math.floor(n * 100) / 100;
  if (vertical) {
    const b = ringBox(1 / Math.max(0.01, aspect || 1));
    return { width: down(b.h), move_x: r2(b.cy - 41), move_y: 0 };
  }
  const b = ringBox(aspect);
  return { width: down(b.w), move_x: 0, move_y: r2(b.cy - 41) };
}

// Where a picture lies on the disc, in the engine's frame (mm from the centre, right/up). Mirrors parallax.py
// disc_box: `aspect` is width / height on the disc; width and the moves are the engine's own values. `full` is a
// full-disc picture (experimental): centred on the disc centre, up to 116 mm each way, moves up to 40 mm.
function engineBox(width, large, aspect, moveX, moveY, bdr, full) {
  const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, n));
  let w, h, cx, cy;
  if (bdr) { // a BD-R picture is built by bluray.py: middle at 41 mm (the centre when full), moves not clamped
    w = Math.max(8, Math.min(large || full ? 116 : 65, width));
    h = w / aspect;
    if (full && h > FULL_DISC_MM) { h = FULL_DISC_MM; w = FULL_DISC_MM * aspect; }
    cx = moveX;
    cy = (full ? 0 : 41) + moveY;
  } else if (full) {
    w = clamp(width, 15, 116);
    h = w / aspect;
    if (h > FULL_DISC_MM) { h = FULL_DISC_MM; w = FULL_DISC_MM * aspect; }
    cx = clamp(moveX, -FULL_DISC_MOVE_MM, FULL_DISC_MOVE_MM);
    cy = clamp(moveY, -FULL_DISC_MOVE_MM, FULL_DISC_MOVE_MM);
  } else {
    w = clamp(width, 15, large ? 116 : 80);
    h = w / aspect;
    const limit = large ? 80 : 30;
    if (h > limit) { h = limit; w = limit * aspect; }
    while (!large && w >= 10 && Math.hypot(w / 2, 25.6 + h) > 57.3) { w *= 0.97; h *= 0.97; }
    cx = clamp(moveX, -40, 40);
    cy = (large ? 41 : 25.6 + h / 2) + clamp(moveY, -30, 30);
  }
  return { x0: cx - w / 2, x1: cx + w / 2, y0: cy - h / 2, y1: cy + h / 2 };
}

// Picture aspects to try when it isn't known: a dense spread plus the ones where a cap or limit starts to bite.
function worstAspects(width) {
  const out = [1];
  for (let i = 0; i <= 240; i++) out.push(Math.exp(Math.log(20) * (2 * i / 240 - 1)));
  for (const k of [10, 15, 30, 80, 116]) out.push(width / k, k / Math.max(width, 1e-6));
  return out.filter((a) => a > 0.01 && a < 100);
}

// { near, far }: the distance (mm) from the disc centre to the nearest and the farthest point of a hologram's
// picture. v = { width, large, full_disc, move_x, move_y, vertical, bdr }, as the form gives them (as seen on the turned disc
// when vertical); aspect is the picture's width / height as viewed, or null when it isn't known: then the worst
// case over all aspects counts, so a check on it never underestimates. Mirrors parallax.py hologram_reach.
function holoReach(v, aspect) {
  const width = Number(v.width), large = !!v.large, full = !!v.full_disc;
  const mx = Number(v.move_x) || 0, my = Number(v.move_y) || 0;
  let near = Infinity, far = 0;
  for (const raw of aspect ? [aspect] : worstAspects(width)) {
    const a = Math.max(0.01, raw);
    const box = v.vertical
      ? engineBox(width / a, large, 1 / a, -my + 0, mx + 0, false, full)
      : engineBox(width, large, a, mx, my, !!v.bdr, full);
    const f = Math.max(...[box.x0, box.x1].flatMap((x) => [box.y0, box.y1].map((y) => Math.hypot(x, y))));
    const n = Math.hypot(Math.max(box.x0, Math.min(0, box.x1)), Math.max(box.y0, Math.min(0, box.y1)));
    near = Math.min(near, n);
    far = Math.max(far, f);
  }
  return { near, far };
}

// The widest full-disc picture (whole mm, as the form gives it) whose holoReach passes `fits`, the rest of the
// layout unchanged; null when not even the smallest does. Mirrors parallax.py widest_clear with full=True (the
// server's _full_disc_mixtape_fix). A BD-R picture can be smaller than 15 mm, but a size that small is no fix.
function holoFullDiscFit(v, aspect, fits) {
  for (let w = 116; w >= 15; w--) {
    if (fits(holoReach({ ...v, width: w, large: true, full_disc: true }, aspect))) return w;
  }
  return null;
}

// { near, far } of a Tilt picture: fitted in a `width` mm square, its middle at (move_x, 41 + move_y), turned
// clockwise. aspect is width / height, null counts as square. Mirrors _tilt_reach in server.py.
function tiltReach(v, aspect) {
  const box = Math.max(15, Math.min(240, v.width));
  const a = aspect || 1;
  const halfW = (box * Math.min(1, a)) / 2, halfH = (box * Math.min(1, 1 / a)) / 2;
  const t = (v.rotate * Math.PI) / 180;
  const dx = -v.move_x, dy = -(41 + v.move_y);
  const x = dx * Math.cos(t) - dy * Math.sin(t), y = dx * Math.sin(t) + dy * Math.cos(t);
  return {
    near: Math.hypot(Math.max(0, Math.abs(x) - halfW), Math.max(0, Math.abs(y) - halfH)),
    far: Math.hypot(Math.abs(x) + halfW, Math.abs(y) + halfH),
  };
}

// { near, far } of the ring `n` zoetrope frames fill. Mirrors _zoetrope_band in server.py.
function zoetropeReach(n, aspect) {
  const a = Math.max(0.2, Math.min(5, aspect || 1));
  const c = 2 * Math.tan(Math.PI / n) * 0.88;
  const h = Math.min(56.5 - 25, (c * 56.5) / (a + c));
  return { near: 56.5 - h, far: Math.hypot(56.5, (h * a) / 2) }; // far: the frames' outer corners
}

// The picture's width / height as viewed for the current form: 1 for a model, null when there is no picture yet or
// its views differ in shape.
function holoPicAspect(v) {
  if (v.mode === "model") return 1;
  const a = holoViewPicture(v, -1)?.aspect, b = holoViewPicture(v, 1)?.aspect;
  return a && b && Math.abs(a - b) < 0.005 * a ? a : null;
}

// The hologram's Move and Width limits: they depend on the preset's disc, the axis and Full Disc.
function syncHoloMoveRange() {
  const form = $("#form-hologram");
  if (!form) return;
  const bdr = isBdrPresetId(form.querySelector('[name="preset"]')?.value || "");
  const lim = holoMoveLimits({ bdr, vertical: isVerticalParallax("#form-hologram"), full_disc: isHoloFullDisc() });
  for (const [name, [lo, hi]] of [["move_x", lim.x], ["move_y", lim.y]]) {
    const el = form.querySelector(`[name="${name}"]`);
    if (el) { el.min = String(lo); el.max = String(hi); }
  }
  const width = form.querySelector('[name="width"]');
  if (width) width.min = bdr ? "8" : "15";
}

// Brings Move and Width inside the limits after a change of disc or for an older project: the disc builder stopped at
// them too, and the server refuses more.
function clampHoloMoves() {
  syncHoloMoveRange();
  for (const name of ["width", "move_x", "move_y"]) {
    const el = $("#form-hologram")?.querySelector(`[name="${name}"]`);
    const v = parseFloat(el?.value);
    if (Number.isFinite(v)) el.value = String(Math.min(Number(el.max), Math.max(Number(el.min), v)));
  }
}

// Puts the switch, its hints, the Move limits and the preview wording in step with the form's current axis.
function syncParallaxUI() {
  for (const [formSel, cfg] of Object.entries(PARALLAX_FORMS)) {
    const form = $(formSel);
    const input = $(cfg.input);
    if (!form || !input) continue;
    const isBdr = isBdrPresetId(form.querySelector('[name="preset"]')?.value || "");
    if (isBdr && input.value === "vertical") {
      setSegValue(cfg.input, "horizontal", true); // runs this again, through the change event
      return;
    }
    const axis = input.value === "vertical" ? "vertical" : "horizontal";
    const vertical = axis === "vertical";
    setSegValue(cfg.input, axis, false);
    input.dataset.axis = axis;
    const seg = form.querySelector(".parallax-field");
    const vBtn = seg?.querySelector('.seg-btn[data-val="vertical"]');
    if (vBtn) vBtn.disabled = isBdr;
    seg?.querySelector(".parallax-why")?.classList.toggle("hidden", !isBdr);
    seg?.querySelector(".parallax-hint")?.classList.toggle("hidden", !vertical);
    form.classList.toggle("is-vertical-parallax", vertical);
    for (const [name, range] of formSel === "#form-hologram" ? [] : [["move_x", cfg.limits[axis].x], ["move_y", cfg.limits[axis].y]]) {
      const el = form.querySelector(`[name="${name}"]`);
      if (el) { el.min = String(range[0]); el.max = String(range[1]); }
    }
    if (formSel === "#form-hologram") syncHoloMoveRange();
    // Wording that names a direction: data-vertical holds the text for vertical discs.
    const tab = form.closest("section.panel") || form;
    const scopes = formSel === "#form-hologram" ? [tab, $("#preview-modal")] : [tab, $("#tilt-modal")];
    for (const el of scopes.flatMap((s) => (s ? [...s.querySelectorAll("[data-vertical]")] : []))) {
      if (el.closest("form") && el.closest("form") !== form) continue;
      if (el.dataset.horizontal == null) el.dataset.horizontal = el.textContent;
      el.textContent = vertical ? el.dataset.vertical : el.dataset.horizontal;
    }
  }
}

document.addEventListener("change", (e) => {
  const formSel = Object.keys(PARALLAX_FORMS).find((k) => e.target.matches?.(PARALLAX_FORMS[k].input));
  if (!formSel) return;
  const form = $(formSel);
  const input = e.target;
  const before = input.dataset.axis || "horizontal";
  if (before !== input.value) {
    // Keep the picture on the same spot of the disc.
    const xIn = form.querySelector('[name="move_x"]'), yIn = form.querySelector('[name="move_y"]');
    const x = parseFloat(xIn?.value), y = parseFloat(yIn?.value);
    const moved = turnParallaxMove(formSel, input.value, Number.isFinite(x) ? x : 0, Number.isFinite(y) ? y : 0);
    const lim = formSel === "#form-hologram"
      ? holoMoveLimits({ vertical: input.value === "vertical", full_disc: isHoloFullDisc(),
          bdr: isBdrPresetId(form.querySelector('[name="preset"]')?.value || "") })
      : PARALLAX_FORMS[formSel].limits[input.value];
    const put = (el, n, [lo, hi]) => { if (el) el.value = String(Math.round(Math.max(lo, Math.min(hi, n)) * 100) / 100); };
    put(xIn, moved.move_x, lim.x);
    put(yIn, moved.move_y, lim.y);
    // The lamp belongs above (or below) a vertical disc.
    if (input.value === "vertical") {
      opticalState.ledAzDeg = Math.abs(opticalState.ledAzDeg) > 90 ? 180 : 0;
      syncOpticalButtons();
    }
  }
  syncParallaxUI();
  if (formSel === "#form-hologram") { updateHoloDrawerSummaries(); scheduleHoloPreview(); }
  else { updateTiltDrawerSummaries(); drawTiltArtPreview(); }
  window.syncFieldResets?.();
});
document.addEventListener("DOMContentLoaded", syncParallaxUI);
