// Runs the two discs and the "How it works" drawing. Nothing is drawn while it is off screen, in a hidden tab, or
// when nothing has moved. With animation off (data-motion="static") the page shows still pictures and none of this
// is set up until it is turned on.
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s), root = document.documentElement;
  const still = () => root.dataset.motion === "static";
  const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
  const toward = (a, b, dt, speed) => a + (b - a) * (1 - Math.exp(-dt * speed));

  // The install line for the visitor's own system. Phones say "like Mac OS X" or "Linux" and stay on Linux.
  const agent = navigator.userAgent;
  const system = /Windows/.test(agent) ? "win" : /Macintosh/.test(agent) ? "mac" : "linux";
  $(`#os-${system}`).checked = true;

  // Calls frame(dt, now) while `el` is visible and frame() keeps returning true. wake() starts it again.
  const loop = (el, frame) => {
    let visible = false, id = 0, last = 0;
    const tick = (now) => {
      id = 0;
      const dt = Math.min(0.05, (now - last) / 1000 || 0.016); last = now;
      if (frame(dt, now / 1000, now)) wake();
    };
    const wake = () => { if (!id && visible && !document.hidden) id = requestAnimationFrame(tick); };
    const sleep = () => { cancelAnimationFrame(id); id = 0; };
    new IntersectionObserver(([e]) => { visible = e.isIntersecting; if (visible) { last = performance.now(); wake(); } else sleep(); }, { rootMargin: "60px" }).observe(el);
    document.addEventListener("visibilitychange", () => { if (document.hidden) sleep(); else wake(); });
    addEventListener("resize", wake);
    return wake;
  };

  // Draws fewer pixels when frames take too long, and calls giveUp() when even that does not help.
  const watch = (disc, giveUp) => {
    let slow = 0, count = 0, time = 0, prev = 0, strikes = 0;
    return (now) => {
      const ms = now - prev; prev = now;
      if (ms > 1000) return;                                   // the loop was resting
      count++; time += ms; if (ms > 24) slow++;
      if (count < 40 && (time < 900 || count < 4)) return;
      if (slow > count * 0.6) { if (disc.quality > 0.5) disc.quality = Math.max(0.5, disc.quality * (time / count > 60 ? 0.6 : 0.8)); else if (++strikes > 2) giveUp?.(); }
      count = slow = time = 0;
    };
  };
  // The last picture before a rest is always drawn at full size.
  const rest = (disc) => { const q = disc.quality; if (q === 1) return; disc.quality = 1; disc.render(); disc.quality = q; };
  const onTheme = (disc, wake) => {
    const set = () => { disc.light = root.dataset.theme === "light"; wake(); };
    set(); addEventListener("themechange", set);
  };
  const phone = () => innerWidth <= 820;

  // A pointer or a tilted phone holds a disc for a while. When it lets go, the disc goes back to what it was doing.
  const holder = (wake, onDrop) => {
    let timer = 0;
    const h = {
      at: null,
      set(at) { clearTimeout(timer); h.at = at; wake(); },
      drop(ms = 0) {
        clearTimeout(timer);
        if (ms) timer = setTimeout(() => h.drop(), ms);
        else if (h.at) { h.at = null; onDrop?.(); wake(); }
      },
    };
    return h;
  };
  // Lets go when the mouse leaves `el`, or a while after a finger is lifted.
  const letGo = (el, h) => {
    el.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") h.drop(); });
    for (const type of ["pointerup", "pointercancel"]) el.addEventListener(type, (e) => { if (e.pointerType === "touch" && h.at) h.drop(3000); });
  };

  /* ── Hero ── */
  const hero = () => {
    const section = $("#hero"), canvas = $("#hero-disc"), slider = $("#hero-lamp"), pause = $("#hero-pause");
    const at = (w, h) => ({ cx: w / 2, cy: h / 2, r: w * 0.48 / 1.24 });    // the canvas is 124% of .disc-slot
    const disc = new window.HoloDisc(canvas, { layout: at, pose: [0.13, 0], maxScale: 2 });
    // aim: where the light goes by itself, or where the slider put it
    const aim = { lamp: [-0.38, 0.86], tilt: [0, 0] }, measure = watch(disc, () => { if (auto && !asked) setAuto(false); });
    let asked = false;                                         // pressed Play: keep going, also on a slow machine
    let auto = true, clock = 0, first = true, ease = 7;
    const over = holder(() => wake(), () => { ease = 2; });    // glides back

    const wake = loop(canvas, (dt, t, now) => {
      if (auto && !over.at) {
        clock += dt;
        aim.lamp = [-0.1 + 0.6 * Math.sin(clock * 0.42 - 0.3), 0.66 + 0.24 * Math.cos(clock * 0.31)];
        aim.tilt = [0.15 * Math.sin(clock * 0.5), 0.05 * Math.sin(clock * 0.37)];
        slider.value = Math.round(Math.atan2(aim.lamp[0], aim.lamp[1]) * 180 / Math.PI);
      }
      let moving = 0;
      const goal = over.at || aim;
      ease = over.at ? 7 : Math.min(7, ease + dt * 3);
      for (const k of ["lamp", "tilt"]) for (const i of [0, 1]) {
        const v = first ? goal[k][i] : toward(disc[k][i], goal[k][i], dt, ease);
        moving = Math.max(moving, Math.abs(v - goal[k][i])); disc[k][i] = v;
      }
      disc.render(); measure(now);
      if (first) { first = false; section.classList.add("live"); }
      const more = (auto && !over.at) || moving > 0.0005;
      if (!more) rest(disc);
      return more;
    });
    onTheme(disc, wake); disc.onready = wake;

    const setAuto = (on) => { auto = on; pause.textContent = on ? "Pause" : "Play"; wake(); };
    setAuto(auto);
    let zero = null;                                           // how the phone is held
    const take = () => { over.drop(); ease = 7; zero = null; };   // the buttons come before a pointer or a phone
    pause.addEventListener("click", () => { take(); asked = !auto; setAuto(!auto); });

    section.addEventListener("pointermove", (e) => {
      if (still() || (e.pointerType === "touch" && e.target !== canvas)) return;
      const b = canvas.getBoundingClientRect();
      const [x, y] = disc.toDisc(e.clientX - b.left, e.clientY - b.top);
      if (Math.hypot(x, y) > 1.1) return over.drop();              // only the disc itself takes the light
      over.set({ lamp: [x, y], tilt: [clamp(x * 0.2, -0.21, 0.21), clamp(y * 0.07, -0.07, 0.07)] });
    }, { passive: true });
    letGo(section, over);
    slider.addEventListener("input", () => {
      take();
      const a = slider.value * Math.PI / 180;
      aim.lamp = [Math.sin(a) * 0.94, Math.cos(a) * 0.94]; aim.tilt = [Math.sin(a) * 0.17, 0];
      if (auto) setAuto(false);
      wake();
    });

    // Phones: tilting the phone moves the light. iOS only allows it after a tap.
    const motion = window.DeviceOrientationEvent, ask = $("#hero-tilt");
    if (motion && matchMedia("(pointer: coarse)").matches) {
      const tilt = (e) => {
        if (e.gamma === null || still()) return;
        zero ??= [e.gamma, e.beta];
        zero = [zero[0] + (e.gamma - zero[0]) * 0.004, zero[1] + (e.beta - zero[1]) * 0.004];
        const x = clamp((e.gamma - zero[0]) / 28, -1, 1), y = clamp((e.beta - zero[1]) / 28, -1, 1);
        const far = Math.abs(x) + Math.abs(y) > 0.2;              // a real tilt, not a shaking hand
        if (!far && !over.at) return;
        $(".hint", section).textContent = "Tilt your phone to move the light.";
        const at = { lamp: [x * 1.1, 0.78 - y * 0.8], tilt: [x * 0.2, -y * 0.07] };
        if (far) { over.set(at); over.drop(3000); } else { over.at = at; wake(); }
      };
      const listen = () => addEventListener("deviceorientation", tilt, { passive: true });
      if (motion.requestPermission) {
        ask.hidden = false;
        ask.addEventListener("click", async () => { try { if (await motion.requestPermission() === "granted") listen(); } finally { ask.hidden = true; } });
      } else listen();
      $(".hint", section).textContent = "Drag on the disc to move the light.";
    }
  };

  /* ── How it works ── */
  const how = () => {
    const canvas = $("#how-canvas"), steps = [...document.querySelectorAll(".how-steps article")], draw = window.HoloHow(canvas);
    const target = () => {
      const line = innerHeight * (phone() ? 0.9 : 0.75);     // a step starts to play when it is this far up the window
      return steps.reduce((sum, el) => { const r = el.getBoundingClientRect(); return sum + clamp((line - r.top) / r.height); }, 0);
    };
    let at = null, last = -1, spare = true, shown = 0;
    const wake = loop(canvas, (dt, t) => {
      const goal = target();
      at = at === null ? goal : toward(at, goal, dt, 9);
      if (Math.abs(at - goal) < 0.0008) at = goal;
      if (at < 4.7) shown = t;
      const alive = at >= 4.7 && t - shown < 7.85;   // the finished object turns once each way, then rests
      if (at !== last || alive) { draw.draw(at, Math.max(0, t - shown)); last = at; }
      else if (spare) spare = draw.prepare();
      return at !== goal || alive || spare;
    });
    addEventListener("scroll", wake, { passive: true });
    addEventListener("resize", () => { draw.resize(); last = -1; wake(); });
    draw.resize(); document.fonts?.ready.then(() => { last = -1; wake(); });
  };

  /* ── Five kinds of disc ── */
  const make = () => {
    const grid = $(".make-grid"), canvas = $("#make-disc"), slider = $("#make-turn"), strobe = $("#make-strobe"), spin = $("#make-spin"), label = $("#make-label");
    const disc = new window.HoloDisc(canvas, { layout: (w, h) => ({ cx: w / 2, cy: h / 2, r: w * 0.44 }), pose: [0.1, 0], maxScale: 2 });
    const measure = watch(disc), items = [...document.querySelectorAll(".kinds li")];
    const aim = { lamp: [-0.45, 0.75], turn: 0 };
    let mode = "hologram", next = null, fade = 0, entry = 1, flash = true, angle = 0, clock = 0, touched = false, spinning = false;

    const over = holder(() => wake());
    const wake = loop(canvas, (dt, t, now) => {
      let busy = false;
      if (next) { fade = Math.max(0, fade - dt * 6); busy = true; if (fade === 0) { disc.mode = mode = next; next = null; entry = 0; angle = 0; } }
      else if (fade < 1) { fade = Math.min(1, fade + dt * 2.2); busy = true; }
      if (entry < 1) { entry = Math.min(1, entry + dt * 0.9); busy = true; }
      disc.gain = fade;
      if (!touched && clock < 5) {                                // shows itself off for five seconds, then rests
        clock += dt; aim.turn = 0.85 * Math.sin(clock * 1.15); aim.lamp[0] = -0.1 + 0.4 * Math.sin(clock * 0.9);
        slider.value = Math.round(aim.turn * 100); busy = true;
      }
      const held = over.at || aim, goal = [held.turn * 0.2, 0];
      disc.tilt = disc.tilt.map((v, i) => toward(v, goal[i], dt, 8));
      disc.lamp = disc.lamp.map((v, i) => toward(v, held.lamp[i], dt, 8));
      busy ||= Math.abs(disc.tilt[0] - goal[0]) > 4e-4 || Math.abs(disc.lamp[0] - held.lamp[0]) + Math.abs(disc.lamp[1] - held.lamp[1]) > 1e-3;
      const settle = Math.pow(1 - entry, 3) * -2.4;              // a new disc spins to a stop
      disc.spin = settle; disc.shift = 0; disc.blur = 0;
      if (mode === "zoetrope" && spinning) {
        angle += dt * 12; busy = true;                           // twelve frames a second
        const step = Math.PI / 8;
        if (flash) { disc.shift = Math.floor(angle) % 16; disc.spin = 0; }
        else { disc.spin = angle * step; disc.blur = step * 0.16; }
      }
      disc.render(); measure(now);
      if (!busy) rest(disc);
      return busy;
    });
    onTheme(disc, wake); disc.onready = () => disc.load(mode).then(wake);

    const sync = () => {
      const zoe = (next || mode) === "zoetrope";
      strobe.hidden = !zoe || !spinning; spin.hidden = !zoe;
      spin.textContent = spinning ? "Stop" : "Spin";
      strobe.textContent = flash ? "Turn strobe off" : "Turn strobe on";
      label.textContent = (next || mode) === "tilt" ? "Tilt" : "Turn";
    };
    const pick = async (li) => {
      for (const el of items) { const on = el === li; el.classList.toggle("on", on); $("button", el).setAttribute("aria-expanded", String(on)); }
      const want = li.dataset.mode;
      await disc.load(want);
      if (!li.classList.contains("on") || (want === mode && !next)) return;
      next = want; flash = true; clock = 0; spinning = true; sync(); wake();
    };
    const heads = items.map((li, i) => {
      const h = $("h3", li), b = document.createElement("button"), body = document.createElement("div"), inner = document.createElement("div");
      b.type = "button"; b.textContent = h.textContent; h.replaceChildren(b);
      body.className = "body"; body.id = `kind-${i}`; b.setAttribute("aria-controls", body.id);
      inner.append(...[...li.children].filter((el) => el !== h)); body.append(inner); li.append(body);
      b.addEventListener("click", () => pick(li));
      return [h, b];
    });
    // Without animation the list is all open, with its pictures and no buttons, as it is without JavaScript.
    const show = () => {
      grid.classList.toggle("live-bench", !still());
      for (const [h, b] of heads) h.replaceChildren(still() ? b.textContent : b);
    };
    show(); addEventListener("motionchange", show);
    spin.addEventListener("click", () => { spinning = !spinning; sync(); wake(); });
    strobe.addEventListener("click", () => { flash = !flash; sync(); wake(); });
    // the slider turns the disc under a light that rests in one place, wherever the show-off had swung it to
    slider.addEventListener("input", () => { touched = true; over.drop(); aim.turn = slider.value / 100; aim.lamp = [-0.1, 0.75]; wake(); });
    canvas.addEventListener("pointermove", (e) => {
      const b = canvas.getBoundingClientRect(), x = (e.clientX - b.left) / b.width, y = (e.clientY - b.top) / b.height;
      touched = true; over.set({ turn: clamp(x * 2.4 - 1.2, -1, 1), lamp: [(x - 0.5) * 2, (0.5 - y) * 2] });
    }, { passive: true });
    letGo(canvas, over);
    pick(items[0]); sync();
  };

  const safely = (fn) => { try { fn(); return true; } catch (e) { console.warn(`HoloBurn: ${e.message}`); return false; } };
  // Sets up the discs and drawings, once, the first time animation is on. `asked` is the switch being used.
  let started = false;
  const start = (asked) => {
    if (started || still()) return;
    started = true;
    if (!safely(hero)) { root.classList.add("no-gl"); for (const el of document.querySelectorAll(".hero .bench-bar [data-js]")) el.hidden = true; $("#hero-tilt").hidden = true; }
    safely(how);
    if (root.classList.contains("no-gl")) return;
    const second = () => { if (!safely(make)) root.classList.add("no-gl"); };
    // at once when switched on, so that the list folds before the page is put back where it was; else when you get near
    if (asked) second();
    else new IntersectionObserver(([e], o) => { if (e.isIntersecting) { o.disconnect(); second(); } }, { rootMargin: "700px" }).observe($("#make"));
  };
  start(); addEventListener("motionchange", start);

  // the footer's groups are folded on a phone only; wider, the headings are not buttons
  const folding = matchMedia("(max-width: 600px)");
  const fold = () => document.querySelectorAll(".foot details").forEach((d) => {
    d.open = !folding.matches; d.firstElementChild.tabIndex = folding.matches ? 0 : -1;
  });
  folding.addEventListener("change", fold); fold();
})();
