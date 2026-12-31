// Shared by every page: the light and animation switches, copy buttons, and the lamp position used by the foil.
(() => {
  "use strict";
  const root = document.documentElement, calm = matchMedia("(prefers-reduced-motion: reduce)"), still = () => root.dataset.motion === "static";
  const prefersLight = matchMedia("(prefers-color-scheme: light)");

  const button = document.querySelector(".lights");
  const show = (theme) => {
    root.dataset.theme = theme;
    button?.setAttribute("aria-pressed", String(theme === "light"));
    dispatchEvent(new CustomEvent("themechange", { detail: theme }));
  };
  const saved = () => { try { return localStorage.getItem("theme"); } catch { return null; } };
  button?.addEventListener("click", () => {
    const next = root.dataset.theme === "light" ? "dark" : "light";
    try { localStorage.setItem("theme", next); } catch { /* private window */ }
    show(next);
  });
  prefersLight.addEventListener("change", (e) => { if (!saved()) show(e.matches ? "light" : "dark"); });
  button?.setAttribute("aria-pressed", String(root.dataset.theme === "light"));

  // Animation on or off. It follows the system until the visitor picks. The page changes height, so keep the part
  // being read where it is.
  const motion = document.querySelector(".motion");
  const animate = (on) => {
    const under = document.querySelector(".top").getBoundingClientRect().bottom;
    const read = [...document.querySelectorAll("#hero, #make-title, .kinds li, .how-steps h2, .how-steps article, .app, .kit, .start")]
      .find((el) => el.getBoundingClientRect().bottom > under + 40);
    const was = read?.getBoundingClientRect().top;
    root.dataset.motion = on ? "full" : "static";
    motion?.setAttribute("aria-pressed", String(on));
    if (!on) root.style.removeProperty("--lamp");
    dispatchEvent(new CustomEvent("motionchange"));
    if (read) scrollBy({ top: read.getBoundingClientRect().top - Math.max(was, under), behavior: "instant" });
    if (on) dispatchEvent(new Event("resize"));          // drawings that were hidden take their size again
  };
  const picked = () => { try { return localStorage.getItem("motion"); } catch { return null; } };
  motion?.addEventListener("click", () => {
    const on = still();
    try { localStorage.setItem("motion", on ? "full" : "static"); } catch { /* private window */ }
    animate(on);
  });
  calm.addEventListener("change", (e) => { if (!picked()) animate(!e.matches); });
  motion?.setAttribute("aria-pressed", String(!still()));

  // The menu on small screens. It covers the page, so the page behind it is inert while it is open.
  const menu = document.querySelector(".menu"), toggle = document.querySelector(".menu-button"), behind = () => document.querySelectorAll("body > :not(header, script, dialog)");
  const open = (on) => {
    if (on === menu.classList.contains("open")) return;
    menu.classList.toggle("open", on); toggle.setAttribute("aria-expanded", String(on));
    root.classList.toggle("menu-open", on);
    for (const el of behind()) el.inert = on;
    if (on) { menu.scrollTop = 0; }
  };
  toggle.addEventListener("click", () => open(!menu.classList.contains("open")));
  addEventListener("keydown", (e) => { if (e.key === "Escape" && menu.classList.contains("open")) { open(false); toggle.focus(); } });
  menu.addEventListener("click", (e) => { if (e.target.closest("a")) open(false); });
  document.querySelector(".find").addEventListener("click", () => open(false));
  matchMedia("(max-width: 1020px)").addEventListener("change", (e) => { if (!e.matches) open(false); });
  addEventListener("pageshow", () => open(false));       // coming back with the Back button

  let queued = false;
  const lamp = (v) => {
    if (queued || still()) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; if (!still()) root.style.setProperty("--lamp", v.toFixed(1)); });
  };
  addEventListener("pointermove", (e) => lamp((e.clientX / innerWidth) * 70 + (e.clientY / innerHeight) * 30), { passive: true });
  addEventListener("scroll", () => { if (matchMedia("(hover: none)").matches) lamp((scrollY / 12) % 100); }, { passive: true });

  // A pointer or a finger on a link to another page fetches that page's pictures, so that they are there on arrival.
  const fetched = new Set();
  const ahead = async (e) => {
    const a = e.target.closest?.("a[href]");
    if (!a || a.origin !== location.origin || a.pathname === location.pathname || !a.pathname.endsWith("/")) return;
    if (fetched.has(a.pathname) || navigator.connection?.saveData) return;
    fetched.add(a.pathname);
    try {
      const page = new DOMParser().parseFromString(await (await fetch(a.pathname)).text(), "text/html");
      for (const img of page.querySelectorAll(".body img")) new Image().src = img.getAttribute("src");
    } catch { fetched.delete(a.pathname); }              // offline: the link still works or fails on its own
  };
  addEventListener("pointerover", ahead, { passive: true });
  addEventListener("touchstart", ahead, { passive: true });

  for (const pre of document.querySelectorAll("pre")) {
    let box = pre.closest(".code");
    if (!box) { box = document.createElement("div"); box.className = "code"; pre.replaceWith(box); box.append(pre); }
    // a page may bring its own button, so that nothing moves when this runs
    const b = box.querySelector(".copy") || document.createElement("button");
    b.type = "button"; b.className = "copy"; b.textContent = "Copy";
    b.addEventListener("click", async () => {
      // where commands are marked with "$ ", the other lines are what they print
      let text = pre.textContent.replace(/\n$/, "");
      if (/^\$ /m.test(text)) text = text.split("\n").filter((l) => l.startsWith("$ ")).map((l) => l.slice(2)).join("\n");
      try { await navigator.clipboard.writeText(text); b.textContent = "Copied"; }
      catch { getSelection().selectAllChildren(pre); b.textContent = "Press Ctrl+C"; }
      setTimeout(() => { b.textContent = "Copy"; }, 1800);
    });
    box.append(b);
    // long lines scroll sideways, which has to work from the keyboard too
    new ResizeObserver(() => { if (pre.scrollWidth > pre.clientWidth) pre.tabIndex = 0; else pre.removeAttribute("tabindex"); }).observe(pre);
  }

  // The same for a table that is wider than its column: it takes the name of the heading above it.
  for (const box of document.querySelectorAll(".body .table")) {
    let head = box.previousElementSibling;
    while (head && !/^H[1-6]$/.test(head.tagName)) head = head.previousElementSibling;
    const name = (head || document.querySelector("h1")).textContent.replace(/#$/, "").trim();
    new ResizeObserver(() => {
      if (box.scrollWidth > box.clientWidth) for (const [k, v] of [["tabindex", "0"], ["role", "region"], ["aria-label", `${name}, table`]]) box.setAttribute(k, v);
      else for (const k of ["tabindex", "role", "aria-label"]) box.removeAttribute(k);
    }).observe(box);
  }
})();
