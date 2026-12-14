// Guide pages: heading links and the "you are here" mark in the table of contents.
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);

  for (const h of document.querySelectorAll("article h2[id], article h3[id]")) {
    const a = document.createElement("a");
    a.className = "anchor"; a.href = `#${h.id}`; a.textContent = "#"; a.setAttribute("aria-label", `Link to ${h.textContent}`);
    h.setAttribute("aria-label", h.textContent);   // or the link's name is read as part of the heading
    h.append(a);
  }

  // The table of contents folds where it sits above the text. Without JavaScript it stays open.
  const toc = $(".toc details"), above = matchMedia("(max-width: 1239px)");
  if (toc) { toc.classList.add("ready"); const fold = () => { toc.open = !above.matches; }; fold(); above.addEventListener("change", fold); }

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
})();
