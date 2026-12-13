// Vertical parallax (docs/specs/vertical-parallax.md): the Parallax switch on the 3D Hologram and Tilt tabs, and
// the geometry their previews share. A vertical disc is looked at turned a quarter turn clockwise, so a picture
// the engine puts at 12 o'clock is seen at 3 o'clock. Move X/Y always describe the disc as the user sees it.
// Loaded before app.js; everything that needs app.js runs later, from its calls or from events.

const PARALLAX_FORMS = {
  "#form-hologram": {
    input: "#holo-parallax-input",
    // Where Move 0,0 sits, in mm from the disc centre (right, up).
    origin: { horizontal: [0, 41], vertical: [41, 0] },
    limits: { horizontal: { x: [-40, 40], y: [-45, 30] }, vertical: { x: [-30, 30], y: [-40, 40] } },
  },
  "#form-tilt": {
    input: "#tilt-parallax-input",
    origin: { horizontal: [0, 41], vertical: [0, 41] }, // the pictures' own 120 mm canvas turns as a whole
    limits: { horizontal: { x: [-40, 40], y: [-50, 30] }, vertical: { x: [-71, 71], y: [-81, -1] } },
  },
};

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
function verticalHoloBox(v, aspect) {
  const a = 1 / Math.max(0.01, aspect || 1); // width / height on the disc
  let across = Math.min(Math.max(v.width * a, 15), v.large ? 116 : 80);
  let radial = across / a;
  const limit = v.large ? 80 : 30;
  if (radial > limit) { radial = limit; across = limit * a; }
  while (!v.large && across >= 10 && Math.hypot(across / 2, 25.6 + radial) > 57.3) { across *= 0.97; radial *= 0.97; }
  const { x, y } = PARALLAX_FORMS["#form-hologram"].limits.vertical;
  const clamp = (n, [lo, hi]) => Math.max(lo, Math.min(hi, n));
  return {
    wMm: radial, hMm: across,
    xMm: (v.large ? 41 : 25.6 + radial / 2) + clamp(v.move_x, x),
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

// The same footprint in the terms the Mixtape overlap check uses: a square, placed on the disc before the turn.
function verticalMixtapeBox(v) {
  const aspect = v.mode === "model" ? 1 : holoViewPicture(v, -1)?.aspect || 1;
  const box = verticalHoloBox(v, aspect);
  return { boxMm: Math.max(box.wMm, box.hMm), v: { move_x: -v.move_y, move_y: v.move_x } };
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
    for (const [name, range] of [["move_x", cfg.limits[axis].x], ["move_y", cfg.limits[axis].y]]) {
      const el = form.querySelector(`[name="${name}"]`);
      if (el) { el.min = String(range[0]); el.max = String(range[1]); }
    }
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
    const lim = PARALLAX_FORMS[formSel].limits[input.value];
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
