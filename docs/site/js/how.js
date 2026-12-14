// The "How it works" drawing. `draw(progress)` paints any point of the story, from 0 to 5, so scrolling can run it
// in both directions. The beams in steps 2 to 4 are calculated from the marks on screen, not animated by hand.
(() => {
  "use strict";
  const TAU = Math.PI * 2, RAD = Math.PI / 180;
  const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
  const span = (x, a, b) => clamp((x - a) / (b - a));
  const ease = (x) => x * x * (3 - 2 * x);
  const mix = (a, b, t) => a + (b - a) * t;
  const rand = (n) => { const x = Math.sin(n * 127.1 + 11.7) * 43758.5453; return x - Math.floor(x); };

  const lobe = (w, c, lo, hi) => Math.exp(-0.5 * ((w - c) * (w < c ? lo : hi)) ** 2);
  const spectral = (w) => {
    const x = 0.362 * lobe(w, 442, 0.0624, 0.0374) + 1.056 * lobe(w, 599.8, 0.0264, 0.0323) - 0.065 * lobe(w, 501.1, 0.049, 0.0382);
    const y = 0.821 * lobe(w, 568.8, 0.0213, 0.0247) + 0.286 * lobe(w, 530.9, 0.0613, 0.0322);
    const z = 1.217 * lobe(w, 437, 0.0845, 0.0278) + 0.681 * lobe(w, 459, 0.0385, 0.0725);
    return [3.2406 * x - 1.5372 * y - 0.4986 * z, -0.9689 * x + 1.8758 * y + 0.0415 * z, 0.0557 * x - 0.204 * y + 1.057 * z]
      .map((c) => Math.round(255 * Math.pow(clamp(c), 1 / 2.2)));
  };
  const SPECTRUM = Array.from({ length: 34 }, (_, i) => { const w = 420 + i * 8; return { w, c: spectral(w).join(",") }; });

  const PASTEL = SPECTRUM.map(({ w }) => spectral(w).map((v) => Math.round(v * 0.68 + 80)).join(","));
  const INK = "232,236,248", LEFT = "103,232,249", RIGHT = "249,168,212", GREEN = "134,255,150";
  const TRACK = 0.74, LAMP = 20, GAP_R = 2.1, GAP_L = 1.3, WAVE = 0.55;

  // marks on one stretch of track: random lengths that settle into an even spacing
  const COUNT = 21;
  const randomMarks = (() => {
    const m = []; let x = 0;
    for (let i = 0; i < COUNT; i++) { const on = 0.4 + rand(i) * 1.4, off = 0.4 + rand(i + 50) * 1.6; m.push([x, x + on]); x += on + off; }
    return m.map(([a, b]) => [a - x / 2, b - x / 2]);
  })();
  const marks = (order, gap) => randomMarks.map(([a, b], i) => {
    const c = (i - (COUNT - 1) / 2) * gap;
    return [mix(a, c - gap / 4, order), mix(b, c + gap / 4, order)];
  });
  // Fraunhofer sum over the marks: how much green light leaves at each angle
  const ANGLES = Array.from({ length: 181 }, (_, i) => (i - 90) * 0.75);
  const pattern = (list) => {
    const s0 = Math.sin(LAMP * RAD), k = TAU / WAVE, out = [];
    for (const deg of ANGLES) {
      const q = k * (Math.sin(deg * RAD) - s0); let re = 0, im = 0;
      for (const [a, b] of list) {
        if (Math.abs(q) < 1e-6) { re += b - a; continue; }
        re += (Math.sin(q * b) - Math.sin(q * a)) / q; im += (Math.cos(q * a) - Math.cos(q * b)) / q;
      }
      out.push((re * re + im * im) / 110);
    }
    return out;
  };

  // The sample torus knot as a grid of brightness values, the way a disc stores it: one dot per cell.
  const CELLS = 84, views = new Map();
  const halftone = (step) => {                                                  // step: turn in units of 0.04 rad
    if (views.has(step)) return views.get(step);
    const yaw = step * 0.04, c = Math.cos(yaw), s = Math.sin(yaw), ct = Math.cos(0.35), st = Math.sin(0.35);
    const depth = new Float32Array(CELLS * CELLS).fill(-9), lum = new Float32Array(CELLS * CELLS), hue = new Float32Array(CELLS * CELLS);
    const SEGS = 680, SIDES = 72;
    for (let i = 0; i < SEGS; i++) {
      // centre line, its direction T, and two directions U and V across the tube
      const t = (i / SEGS) * TAU, k = 2 + Math.cos(3 * t), c2 = Math.cos(2 * t), s2 = Math.sin(2 * t), dk = -3 * Math.sin(3 * t);
      let tx = dk * c2 - 2 * k * s2, ty = dk * s2 + 2 * k * c2, tz = 3.45 * Math.cos(3 * t); const tl = Math.hypot(tx, ty, tz); tx /= tl; ty /= tl; tz /= tl;
      const dot = tx * c2 + ty * s2; let ux = c2 - tx * dot, uy = s2 - ty * dot, uz = -tz * dot; const ul = Math.hypot(ux, uy, uz); ux /= ul; uy /= ul; uz /= ul;
      const vx = ty * uz - tz * uy, vy = tz * ux - tx * uz, vz = tx * uy - ty * ux;
      for (let j = 0; j < SIDES; j++) {
        const ca = Math.cos((j / SIDES) * TAU), sa = Math.sin((j / SIDES) * TAU);
        const nx = ux * ca + vx * sa, ny = uy * ca + vy * sa, nz = uz * ca + vz * sa, n1 = nz * ct - ny * st;
        const Nz = n1 * c - nx * s; if (Nz < 0) continue;
        const px = k * c2 + nx * 0.56, py = k * s2 + ny * 0.56, pz = 1.15 * Math.sin(3 * t) + nz * 0.56, p1 = pz * ct - py * st;
        const Px = px * c + p1 * s, Py = py * ct + pz * st, Pz = p1 * c - px * s;
        const gx = Math.floor((Px / 7.4 + 0.5) * CELLS), gy = Math.floor((0.5 - Py / 7.4) * CELLS), at = gy * CELLS + gx;
        if (gx < 0 || gy < 0 || gx >= CELLS || gy >= CELLS || Pz <= depth[at]) continue;
        depth[at] = Pz; lum[at] = clamp(0.22 + 0.9 * Math.max(0, (nx * c + n1 * s) * -0.4 + (ny * ct + nz * st) * 0.62 + Nz * 0.6) ** 2);
        hue[at] = clamp(0.5 + Py / 8 + Pz * 0.1);
      }
    }
    const out = { lum, hue }; views.set(step, out); return out;
  };

  // Printing 7,000 dots is slow, so every view is printed once and reused.
  const prints = new Map();
  const print = (step, rgb, part) => {
    const key = `${step}/${rgb}/${part}`;
    if (prints.has(key)) return prints.get(key);
    const { lum, hue } = halftone(step), cell = 9, c = document.createElement("canvas"), x2 = c.getContext("2d");
    c.width = c.height = CELLS * cell;
    for (let i = 0; i < lum.length; i++) {
      if (!lum[i]) continue;
      const x = i % CELLS, y = (i - x) / CELLS;
      if (part !== null && ((x + y) & 1) !== part) continue;
      const r = cell * mix(0.34, 0.98, lum[i]);
      x2.fillStyle = `rgba(${rgb ?? PASTEL[Math.round(hue[i] * 33)]},${0.35 + 0.65 * lum[i]})`;
      x2.fillRect((x + 0.5) * cell - r / 2, (y + 0.5) * cell - r / 2, r, r);
    }
    prints.set(key, c); return c;
  };
  const VIEW_L = -5, VIEW_R = 5, SWING = 9;

  window.HoloHow = (canvas) => {
    const g = canvas.getContext("2d");
    let W = 0, H = 0, X = 0, narrow = false, font = 13;

    const line = (x0, y0, x1, y1, rgb, a, w = 1) => {
      if (a <= 0.004) return;
      g.strokeStyle = `rgba(${rgb},${a})`; g.lineWidth = w; g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke();
    };
    const ray = (x, y, deg, len, rgb, a, w = 1) => {
      if (a <= 0.004) return;
      const x1 = x + Math.sin(deg * RAD) * len, y1 = y - Math.cos(deg * RAD) * len;
      const grad = g.createLinearGradient(x, y, x1, y1);
      grad.addColorStop(0, `rgba(${rgb},${a})`); grad.addColorStop(0.75, `rgba(${rgb},${a * 0.75})`); grad.addColorStop(1, `rgba(${rgb},0)`);
      g.strokeStyle = grad; g.lineWidth = w; g.beginPath(); g.moveTo(x, y); g.lineTo(x1, y1); g.stroke();
    };
    const label = (text, x, y, a = 1, align = "center", rgb = INK, weight = 500) => {
      if (a <= 0.01) return;
      g.font = `${weight} ${font}px "Instrument Sans", system-ui, sans-serif`; g.textAlign = align; g.textBaseline = "middle";
      g.fillStyle = `rgba(${rgb},${a})`; g.fillText(text, x, y);
    };
    const lampGlyph = (x, y, a) => {
      if (a <= 0.01) return;
      const r = narrow ? 34 : 60, grad = g.createRadialGradient(x, y, 0, x, y, r);
      grad.addColorStop(0, `rgba(255,253,246,${a})`); grad.addColorStop(0.09, `rgba(255,250,235,${a})`);
      grad.addColorStop(0.16, `rgba(190,210,255,${a * 0.35})`); grad.addColorStop(1, "rgba(160,180,255,0)");
      g.fillStyle = grad; g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill();
    };
    const eye = (x, y, rgb, a, name) => {
      if (a <= 0.01) return;
      const s = narrow ? 16 : 24;
      g.strokeStyle = `rgba(${INK},${a})`; g.lineWidth = 1.5; g.beginPath();
      g.moveTo(x - s, y); g.quadraticCurveTo(x, y - s * 0.95, x + s, y); g.quadraticCurveTo(x, y + s * 0.95, x - s, y); g.stroke();
      g.fillStyle = `rgba(${rgb},${a})`; g.beginPath(); g.arc(x, y, s * 0.3, 0, TAU); g.fill();
      label(name, x, y - s - 8, a);
    };

    // Step 1: from the whole disc down to the groove
    const zoom = (t, flat, alpha) => {
      if (alpha <= 0.01) return;
      const field = 134000 * Math.pow(5.4 / 134000, ease(clamp(t * 1.12)));      // µm across the view
      const view = Math.min(H, narrow ? W : W - X * 0.9), s = view / field;
      const cx = narrow ? W / 2 : X + (W - X) / 2, cy = mix(H * (narrow ? 0.5 : 0.5), H * 0.74, flat);
      const dive = ease(span(t, 0, 0.45)), roll = ease(span(t, 0.62, 1)) * Math.PI / 2;
      const at = 41000 * dive;                                                    // radius under the camera, µm
      g.save(); g.translate(cx, cy); g.scale(1, mix(1, 0.004, flat)); g.rotate(roll); g.globalAlpha = alpha;
      const circle = (r, rgb, a, w = 1) => {
        const R = r * s, y = at * s;
        if (R > 60000) { const d = y - R; if (Math.abs(d) < W * 1.5) line(-W * 1.5, d, W * 1.5, d, rgb, a, w); return; }
        g.strokeStyle = `rgba(${rgb},${a})`; g.lineWidth = w; g.beginPath(); g.arc(0, y, R, 0, TAU); g.stroke();
      };
      const body = span(s, 0.0005, 0.02);
      if (body < 1) {
        const grad = g.createConicGradient(-0.6, 0, at * s);
        const tones = ["22,18,52", "34,52,110", "40,120,120", "120,110,60", "110,40,80", "30,22,70", "22,18,52", "28,24,64", "50,60,130", "40,30,84", "22,18,52"];
        tones.forEach((c, i) => grad.addColorStop(i / (tones.length - 1), `rgba(${c},${1 - body * 0.8})`));
        g.fillStyle = grad; g.beginPath(); g.arc(0, at * s, 58000 * s, 0, TAU); g.arc(0, at * s, 24000 * s, 0, TAU, true); g.fill();
      }
      circle(60000, INK, 0.7, 1.5); circle(58000, INK, 0.25); circle(24000, INK, 0.5); circle(7500, INK, 0.6, 1.5);
      // every 4th, 16th, 64th... turn of the groove, until single turns are far enough apart to see
      for (let level = 9; level >= 0; level--) {
        const gap = TRACK * Math.pow(4, level), px = gap * s;
        if (px < 5 || px > W) continue;
        const a = span(px, 5, 24) * (level ? 1 - span(px, 120, 400) * 0.5 : 1) * 0.62;
        const mid = Math.round(at / gap), n = Math.min(90, Math.ceil(W / px) + 1);
        for (let i = -n; i <= n; i++) { const r = (mid + i) * gap; if (r > 24000 && r < 58000) circle(r, "165,180,252", a, 1); }
      }
      const one = span(TRACK * s, 18, 60);
      if (one > 0) {
        const px = TRACK * s, n = Math.ceil(W / px) + 1;
        for (let i = -n; i <= n; i++) {
          g.fillStyle = `rgba(129,140,248,${0.13 * one})`; g.fillRect(-W, i * px - px * 0.24, W * 2, px * 0.48);
        }
        const gapPx = px, dim = ease(span(t, 0.9, 1)) * (1 - span(flat, 0, 0.4));
        line(-px * 0.0, -gapPx / 2 + px / 2, 0, gapPx / 2 + px / 2, INK, dim, 2);
      }
      g.restore();
      const turn = TRACK * s, mark = alpha * ease(span(t, 0.9, 1)) * (1 - span(flat, 0, 0.4));
      if (mark > 0.01) label("0.74 µm", cx - (turn / 2) * Math.sin(roll), cy + (turn / 2) * Math.cos(roll) - 18, mark, "center", INK, 600);
      const read = alpha * (1 - span(flat, 0, 0.3));
      const size = field >= 1000 ? `${(field / 1000).toFixed(field > 20000 ? 0 : 1)} mm` : `${field.toFixed(field > 20 ? 0 : 1)} µm`;
      const y = narrow ? H - 22 : H - 54, w = view * 0.42;
      line(cx - w / 2, y, cx + w / 2, y, INK, read * 0.8, 1.5); line(cx - w / 2, y - 5, cx - w / 2, y + 5, INK, read * 0.8, 1.5); line(cx + w / 2, y - 5, cx + w / 2, y + 5, INK, read * 0.8, 1.5);
      const bar = field * 0.42;
      const text = bar >= 1000 ? `${(bar / 1000).toFixed(bar > 10000 ? 0 : 1)} mm` : `${bar.toFixed(bar > 20 ? 0 : 1)} µm`;
      g.save(); g.globalAlpha = 1; const tw = text.length * font * 0.6 + 16;
      g.fillStyle = `rgba(11,13,20,${read})`; g.fillRect(cx - tw / 2, y - font, tw, font * 2); label(text, cx, y, read, "center", INK, 600); g.restore();
      return size;
    };

    // Step 2: the tracks from the side, splitting white light
    const rainbow = (t, alpha) => {
      if (alpha <= 0.01) return;
      const cx = narrow ? W / 2 : X + (W - X) * 0.5, y = H * 0.74, L = H * (narrow ? 0.62 : 0.66), px = narrow ? 24 : 46;
      const n = Math.ceil((narrow ? W : W - X) / 2 / px);
      g.strokeStyle = `rgba(165,180,252,${0.85 * alpha})`; g.lineWidth = 1.5; g.beginPath();
      for (let i = -n; i <= n; i++) {
        const x = cx + i * px; if (x < (narrow ? -px : X * 0.96)) continue;
        g.lineTo(x - px * 0.5, y); g.lineTo(x - px * 0.24, y); g.lineTo(x - px * 0.18, y + px * 0.22); g.lineTo(x + px * 0.18, y + px * 0.22); g.lineTo(x + px * 0.24, y);
      }
      g.stroke();
      const inc = 34, come = ease(span(t, 0.05, 0.35)), go = ease(span(t, 0.32, 0.75));
      const lx = cx + Math.sin(inc * RAD) * L, ly = y - Math.cos(inc * RAD) * L;
      lampGlyph(lx, ly, alpha);
      label("White light", lx - (narrow ? 22 : 34), ly, alpha, "right");
      const ex = mix(lx, cx, come), ey = mix(ly, y, come);
      g.save(); g.globalCompositeOperation = "lighter";
      line(lx, ly, ex, ey, INK, 0.8 * alpha, narrow ? 3 : 5);
      for (const { w, c } of SPECTRUM) {
        const out = Math.asin(Math.sin(inc * RAD) - w / 1000 / TRACK) / RAD;        // the grating equation, first order
        ray(cx, y, out, L * 1.05 * go, c, 0.62 * alpha * go, narrow ? 3.4 : 6);
      }
      g.restore();
      const a = alpha * span(t, 0.6, 0.85), by = y + px * 0.22 + 16;
      line(cx - px, by, cx, by, INK, a, 1.5); line(cx - px, by - 4, cx - px, by + 4, INK, a, 1.5); line(cx, by - 4, cx, by + 4, INK, a, 1.5);
      label("0.74 µm", cx - px / 2, by + 16, a);
    };

    // Step 3: marks along one track, and the light they send out
    const drawMarks = (list, cx, y, px, rgb, alpha, h) => {
      for (const [a, b] of list) { g.fillStyle = `rgba(${rgb},${alpha})`; g.beginPath(); g.roundRect(cx + a * px, y - h / 2, Math.max(1, (b - a) * px), h, h / 2); g.fill(); }
    };
    const writing = (t, alpha, pull) => {
      if (alpha <= 0.01) return;
      const order = ease(span(t, 0.12, 0.55)), gap = mix(GAP_R, GAP_L, ease(span(t, 0.66, 0.95)));
      const wide = narrow ? W * 0.92 : (W - X) * 0.9, cx = narrow ? W / 2 : X + (W - X) / 2, y = H * 0.78;
      const list = marks(order, gap), px = wide / 27, L = H * 0.6, h = narrow ? 8 : 13;
      g.fillStyle = `rgba(129,140,248,${0.12 * alpha})`; g.beginPath(); g.roundRect(cx - wide / 2, y - h, wide, h * 2, h); g.fill();
      g.save(); g.clip(); drawMarks(list, cx, y, px, INK, 0.9 * alpha, h); g.restore();
      const lx = cx - Math.sin(LAMP * RAD) * L, ly = y - Math.cos(LAMP * RAD) * L;
      lampGlyph(lx, ly, alpha); line(lx, ly, cx, y - h, INK, 0.35 * alpha, 1.5);
      g.save(); g.globalCompositeOperation = "lighter";
      pattern(list).forEach((v, i) => { const a = clamp(Math.sqrt(v) * 1.1 - 0.02) * 0.8; if (a > 0.015) ray(cx, y - h, ANGLES[i], L * (0.55 + 0.45 * Math.min(1, v * 2)), GREEN, a * alpha, narrow ? 2 : 3.2); });
      g.restore();
      const seen = alpha * span(order, 0.75, 1);
      label(`Marks repeat every ${gap.toFixed(2)} µm`, cx, y + h + 22, seen, "center", INK, 600);
      label("Ordinary data: light goes everywhere", cx, y + h + 22, alpha * (1 - span(order, 0.1, 0.35)), "center", INK, 600);
      const out = Math.asin(Math.sin(LAMP * RAD) - WAVE / gap) / RAD;
      label("beam", cx + Math.sin(out * RAD) * L * 1.08, y - Math.cos(out * RAD) * L * 1.08, seen, "center", GREEN);
      label("mirror reflection", cx + Math.sin(LAMP * RAD) * L * 1.08 + (narrow ? 0 : 40), y - Math.cos(LAMP * RAD) * L * 1.06, seen * 0.75);
    };

    // Step 4: two spacings, two eyes. Angles are stretched so that it fits.
    const eyes = () => { const cx = narrow ? W / 2 : X + (W - X) / 2, d = narrow ? W * 0.17 : (W - X) * 0.15; return { cx, y: H * (narrow ? 0.17 : 0.2), l: cx - d, r: cx + d }; };
    const twoEyes = (t, alpha, keepEyes) => {
      const e = eyes(), y = H * 0.8, w = narrow ? W * 0.42 : (W - X) * 0.36;
      eye(e.l, e.y, LEFT, keepEyes * span(t, 0, 0.15), "Left eye"); eye(e.r, e.y, RIGHT, keepEyes * span(t, 0, 0.15), "Right eye");
      if (alpha <= 0.01) return;
      const h = narrow ? 7 : 11;
      g.fillStyle = `rgba(129,140,248,${0.14 * alpha})`; g.beginPath(); g.roundRect(e.cx - w, y - h, w * 2, h * 2, h); g.fill();
      const lx = narrow ? W * 0.08 : X + (W - X) * 0.06, ly = H * 0.34;
      lampGlyph(lx, ly, alpha);
      const px = w / 19;
      [[GAP_L, LEFT, -1, e.l, 0.12], [GAP_R, RIGHT, 1, e.r, 0.42]].forEach(([gap, rgb, side, ex, t0]) => {
        const a = alpha * ease(span(t, t0, t0 + 0.18)), go = ease(span(t, t0 + 0.1, t0 + 0.36)), bx = e.cx + side * w * 0.5;
        const list = Array.from({ length: Math.floor(15 / gap) }, (_, i, n = Math.floor(15 / gap)) => { const c = (i - (n - 1) / 2) * gap; return [c - gap / 4, c + gap / 4]; });
        drawMarks(list, bx, y, px, rgb, a, h);
        line(lx, ly, bx, y - h, INK, 0.28 * a, 1.5);
        label(`${gap.toFixed(2)} µm`, bx, y + h + 20, a, "center", rgb, 600);
        g.save(); g.globalCompositeOperation = "lighter";
        for (let i = -5; i <= 5; i++) {
          const tx = ex + i * 2.4, sx = bx + i * w * 0.07, grad = g.createLinearGradient(sx, y, tx, e.y + 22);
          grad.addColorStop(0, `rgba(${rgb},${0.3 * a})`); grad.addColorStop(clamp(go, 0.01, 0.99), `rgba(${rgb},${0.24 * a * go})`); grad.addColorStop(1, `rgba(${rgb},${go >= 1 ? 0.2 * a : 0})`);
          g.strokeStyle = grad; g.lineWidth = narrow ? 2 : 3.5; g.beginPath(); g.moveTo(sx, y - h); g.lineTo(tx, e.y + (narrow ? 18 : 26)); g.stroke();
        }
        g.restore();
      });
    };

    // Step 5: the two pictures, mixed in dots
    const knot = (cx, cy, size, step, rgb, alpha, part) => {
      const pic = print(step, rgb, part), d = size * 2.05;
      g.save(); g.globalAlpha = alpha; g.drawImage(pic, cx - d / 2, cy - d / 2, d, d); g.restore();
    };
    const fuse = (t, alpha, time) => {
      if (alpha <= 0.01) return;
      const e = eyes(), open = ease(span(t, 0, 0.22)), cy = mix(H * 0.8, H * 0.6, open), R = Math.min(narrow ? W * 0.36 : (W - X) * 0.31, H * 0.31);
      const apart = ease(span(t, 0.28, 0.45)) * (1 - ease(span(t, 0.62, 0.8))), one = ease(span(t, 0.74, 0.9));
      g.strokeStyle = `rgba(165,180,252,${0.55 * alpha * (1 - apart * 0.6)})`; g.lineWidth = 1.5;
      g.beginPath(); g.ellipse(e.cx, cy, R, Math.max(2, R * open), 0, 0, TAU); g.stroke();
      if (open < 0.6) return;
      const show = alpha * span(open, 0.6, 1), off = apart * (narrow ? W * 0.25 : R * 0.86), size = R * mix(0.8, narrow ? 0.5 : 0.66, apart);
      if (one < 1) {
        knot(e.cx - off, cy, size, VIEW_L, LEFT, show * (1 - one), apart > 0.5 ? null : 0);
        knot(e.cx + off, cy, size, VIEW_R, RIGHT, show * (1 - one), apart > 0.5 ? null : 1);
        label("What the left eye gets", e.cx - off, cy + R * 0.86, show * span(apart, 0.7, 1), "center", LEFT);
        label("What the right eye gets", e.cx + off, cy + R * 0.86, show * span(apart, 0.7, 1), "center", RIGHT);
      }
      if (one > 0) knot(e.cx, cy, size * 1.04, Math.round(SWING * Math.sin(time * 0.8)), null, show * one, null);
    };

    return {
      /** Prints one more picture for the last step; returns false when they are all there. */
      prepare() {
        const todo = [[VIEW_L, LEFT, 0], [VIEW_R, RIGHT, 1], [VIEW_L, LEFT, null], [VIEW_R, RIGHT, null]];
        for (let i = 0; i <= SWING * 2; i++) todo.push([i - SWING, null, null]);
        const next = todo.find((k) => !prints.has(k.join("/").replace("//", "/null/").replace(/\/$/, "/null")));
        if (next) print(...next);
        return Boolean(next);
      },
      resize() {
        const dpr = Math.min(window.devicePixelRatio || 1, 2); W = canvas.clientWidth; H = canvas.clientHeight;
        canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr); g.setTransform(dpr, 0, 0, dpr, 0, 0);
        narrow = W <= 820; X = narrow ? 0 : W * 0.4; font = narrow ? 12.5 : 14;
      },
      draw(p, time = 0) {
        if (!W) this.resize();
        g.clearRect(0, 0, W, H);
        const flat = ease(span(p, 1, 1.18));
        zoom(clamp(p), flat, 1 - span(p, 1.12, 1.22));
        rainbow(p - 1.1, span(p, 1.1, 1.22) * (1 - span(p, 1.98, 2.1)));
        writing(p - 2, span(p, 2, 2.12) * (1 - span(p, 2.98, 3.1)));
        twoEyes(p - 3.05, span(p, 3.05, 3.15) * (1 - span(p, 3.98, 4.08)), span(p, 3.05, 3.15) * (1 - 0.45 * span(p, 4.8, 4.95)));
        fuse(p - 4, span(p, 3.98, 4.06), time);
      },
    };
  };
})();
