// Guide pages: search, heading links and the "you are here" mark in the table of contents.
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);

  for (const h of document.querySelectorAll("article h2[id], article h3[id]")) {
    const a = document.createElement("a");
    a.className = "anchor"; a.href = `#${h.id}`; a.textContent = "#"; a.setAttribute("aria-label", `Link to ${h.textContent}`);
    h.append(a);
  }

  // Small screens start with the menus closed; without JavaScript they stay open.
  const fold = (sel, query) => { const d = $(sel), m = matchMedia(query); if (!d) return; const set = () => { d.open = !m.matches; }; set(); m.addEventListener("change", set); };
  fold(".side details", "(max-width: 800px)"); fold(".toc details", "(max-width: 1120px)");
  const links = new Map([...document.querySelectorAll(".toc a")].map((a) => [decodeURIComponent(a.hash.slice(1)), a]));
  const heads = [...links.keys()].map((id) => document.getElementById(id)).filter(Boolean);
  if (heads.length) {
    const mark = () => {
      const now = heads.filter((h) => h.getBoundingClientRect().top < innerHeight * 0.3).pop();
      for (const [id, a] of links) a.classList.toggle("here", id === now?.id);
    };
    let queued = false;
    addEventListener("scroll", () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; mark(); }); } }, { passive: true });
    mark();
  }

  const dialog = $("dialog.search"), input = $("input", dialog), list = $("ul", dialog), status = $(".status", dialog);
  let index = null;
  const open = async () => {
    if (dialog.open) return;
    dialog.showModal(); input.select();
    if (index) return;
    try { index = await (await fetch("/search.json")).json(); } catch { status.textContent = "Search could not be loaded."; return; }
    run();
  };
  const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const highlight = (el, text, words) => {
    const re = new RegExp(`(${words.map(escape).join("|")})`, "gi");
    text.split(re).forEach((part, i) => { if (i % 2) { const m = document.createElement("mark"); m.textContent = part; el.append(m); } else el.append(part); });
  };
  const run = () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    list.replaceChildren();
    if (!index) return;
    if (!words.length) { status.hidden = false; status.textContent = "Type to search the guide."; return; }
    const hits = index.map((s) => {
      const title = s.t.toLowerCase(), head = s.h.toLowerCase(), text = s.x.toLowerCase();
      let score = 0;
      for (const w of words) { const n = (head.includes(w) ? 8 : 0) + (title.includes(w) ? 4 : 0) + (text.includes(w) ? 2 : 0); if (!n) return null; score += n; }
      return { s, score, text };
    }).filter(Boolean).sort((a, b) => b.score - a.score).slice(0, 12);
    status.hidden = hits.length > 0;
    status.textContent = `Nothing found for "${input.value}".`;
    for (const { s, text } of hits) {
      const li = document.createElement("li"), a = document.createElement("a"), b = document.createElement("b"), span = document.createElement("span");
      a.href = s.u; b.textContent = s.h && s.h !== s.t ? `${s.t}: ${s.h}` : s.t;
      const first = Math.max(0, Math.min(...words.map((w) => { const i = text.indexOf(w); return i < 0 ? 1e6 : i; })));
      const from = first > 1e5 ? 0 : Math.max(0, first - 50);
      highlight(span, (from ? "…" : "") + s.x.slice(from, from + 130) + (s.x.length > from + 130 ? "…" : ""), words);
      a.append(b, span); li.append(a); list.append(li);
      a.addEventListener("click", () => dialog.close());
    }
  };
  input.addEventListener("input", run);
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  dialog.addEventListener("keydown", (e) => {
    const all = [input, ...list.querySelectorAll("a")], i = all.indexOf(document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); all[(i + (e.key === "ArrowDown" ? 1 : -1) + all.length) % all.length].focus(); }
    if (e.key === "Enter" && document.activeElement === input) { e.preventDefault(); list.querySelector("a")?.click(); }
  });
  $(".find")?.addEventListener("click", open);
  addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "");
    if ((e.key === "/" && !typing && !e.ctrlKey && !e.metaKey) || (e.key === "k" && (e.ctrlKey || e.metaKey))) { e.preventDefault(); open(); }
  });
})();
