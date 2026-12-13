// Shared by every page: the light switch, copy buttons, and the lamp position used by the foil.
(() => {
  "use strict";
  const root = document.documentElement, still = matchMedia("(prefers-reduced-motion: reduce)");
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
    if (queued || still.matches) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; root.style.setProperty("--lamp", v.toFixed(1)); });
  };
  addEventListener("pointermove", (e) => lamp((e.clientX / innerWidth) * 70 + (e.clientY / innerHeight) * 30), { passive: true });
  addEventListener("scroll", () => { if (matchMedia("(hover: none)").matches) lamp((scrollY / 12) % 100); }, { passive: true });

  for (const pre of document.querySelectorAll("pre")) {
    let box = pre.closest(".code");
    if (!box) { box = document.createElement("div"); box.className = "code"; pre.replaceWith(box); box.append(pre); }
    const b = document.createElement("button");
    b.type = "button"; b.className = "copy"; b.textContent = "Copy";
    b.addEventListener("click", async () => {
      const text = pre.textContent.replace(/\n$/, "").replace(/^\$ /gm, "");
      try { await navigator.clipboard.writeText(text); b.textContent = "Copied"; }
      catch { getSelection().selectAllChildren(pre); b.textContent = "Press Ctrl+C"; }
      setTimeout(() => { b.textContent = "Copy"; }, 1800);
    });
    box.append(b);
    // long lines scroll sideways, which has to work from the keyboard too
    new ResizeObserver(() => { if (pre.scrollWidth > pre.clientWidth) pre.tabIndex = 0; else pre.removeAttribute("tabindex"); }).observe(pre);
  }
})();
