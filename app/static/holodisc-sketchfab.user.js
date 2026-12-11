// ==UserScript==
// @name         HoloDisc Studio — Sketchfab Importer
// @namespace    __HOLODISC_ORIGIN__/
// @version      1.2.0
// @description  Adds an "Import to HoloDisc" button on downloadable Sketchfab 3D model pages.
// @author       HoloDisc Studio
// @match        https://sketchfab.com/3d-models/*
// @match        https://sketchfab.com/models/*
// @match        __HOLODISC_ORIGIN__/*
// @match        http://localhost:8765/*
// @match        http://127.0.0.1:8765/*
// @grant        GM_xmlhttpRequest
// @connect      __HOLODISC_HOST__
// @connect      localhost
// @connect      127.0.0.1
// @connect      *
// @run-at       document-idle
// ==/UserScript==

(function () {
  "use strict";

  const SCRIPT_VERSION = "1.2.0";
  const HOLODISC_BASE = "__HOLODISC_ORIGIN__";
  const BTN_ID = "holodisc-import-btn";
  const STYLE_ID = "holodisc-import-btn-style";

  // Announce presence to HoloDisc Studio UI so it knows the userscript is installed
  if (!location.hostname.endsWith("sketchfab.com")) {
    document.documentElement.dataset.holodiscUserscript = SCRIPT_VERSION;
    window.dispatchEvent(new CustomEvent("holodisc-userscript-ready", { detail: { version: SCRIPT_VERSION } }));
    return;
  }

  function ensureStyles() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      #${BTN_ID} {
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        gap: 7px !important;
        margin: 0 0 0 10px !important;
        padding: 7px 14px !important;
        height: 34px !important;
        border-radius: 6px !important;
        border: 1px solid #312e81 !important;
        background: linear-gradient(135deg, #2563eb 0%, #6d28d9 100%) !important;
        color: #ffffff !important;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif !important;
        font-size: 13px !important;
        font-weight: 600 !important;
        line-height: 1 !important;
        letter-spacing: 0.01em !important;
        text-decoration: none !important;
        text-transform: none !important;
        box-shadow: 0 2px 8px rgba(37, 99, 235, 0.28) !important;
        cursor: pointer !important;
        vertical-align: middle !important;
        transition: filter 0.15s ease, transform 0.1s ease, background 0.15s ease !important;
      }
      #${BTN_ID}:hover:not(:disabled) {
        filter: brightness(1.1) !important;
        box-shadow: 0 3px 12px rgba(109, 40, 217, 0.38) !important;
      }
      #${BTN_ID}:active:not(:disabled) {
        transform: translateY(1px) !important;
      }
      #${BTN_ID}:disabled {
        opacity: 0.78 !important;
        cursor: wait !important;
      }
      #${BTN_ID}.is-success {
        background: linear-gradient(135deg, #059669 0%, #0d9488 100%) !important;
        border-color: #047857 !important;
      }
      #${BTN_ID} svg {
        width: 15px !important;
        height: 15px !important;
        flex-shrink: 0 !important;
        stroke: currentColor !important;
        fill: none !important;
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function getModelUid() {
    const m = location.pathname.match(/([a-f0-9]{32})(?:\/|$)/i);
    return m ? m[1] : null;
  }

  function getModelMeta() {
    const titleEl =
      document.querySelector("h1.model-name__label, [data-selenium='model-name'], h1") ||
      document.querySelector('meta[property="og:title"]');
    const title = (titleEl?.textContent || titleEl?.getAttribute("content") || document.title || "sketchfab-model")
      .replace(/\s*-\s*3D model by.*$/i, "")
      .trim();
    const authorEl = document.querySelector(".user-name__link, [data-selenium='model-author'] a, .author-name");
    const author = (authorEl?.textContent || "").trim();
    return { title, author };
  }

  function gmPostJson(url, payload) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: "POST",
        url,
        headers: { "Content-Type": "application/json" },
        data: JSON.stringify(payload),
        onload: (res) => {
          try {
            const data = JSON.parse(res.responseText || "{}");
            if (res.status >= 200 && res.status < 300) resolve(data);
            else reject(new Error(data.detail || `HTTP ${res.status}`));
          } catch (e) {
            reject(new Error(`Invalid server response (${res.status})`));
          }
        },
        onerror: () => reject(new Error(`Network error reaching HoloDisc Studio (${HOLODISC_BASE})`)),
      });
    });
  }

  const DISC_ICON =
    '<svg viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/></svg>';

  function setBtnLabel(btn, text) {
    btn.innerHTML = `${DISC_ICON}<span>${text.replace(/[<>&]/g, "")}</span>`;
  }

  async function importCurrentModel(btn) {
    const uid = getModelUid();
    if (!uid) return alert("Could not detect Sketchfab model UID.");

    btn.disabled = true;
    btn.classList.remove("is-success");
    setBtnLabel(btn, "Querying Sketchfab…");

    try {
      const dlRes = await fetch(`https://sketchfab.com/i/models/${uid}/download`, {
        credentials: "include",
        headers: { Accept: "application/json" },
      });
      if (dlRes.status === 401 || dlRes.status === 403) {
        throw new Error("Sign in to Sketchfab first to download this model.");
      }
      if (!dlRes.ok) {
        throw new Error(`Model is not downloadable (HTTP ${dlRes.status}).`);
      }
      const dlJson = await dlRes.json();
      const pick = dlJson.glb || dlJson.gltf || dlJson.source || Object.values(dlJson)[0];
      const downloadUrl = pick?.url;
      if (!downloadUrl) {
        throw new Error("No downloadable archive URL found for this model.");
      }

      const { title, author } = getModelMeta();
      setBtnLabel(btn, "Sending to HoloDisc…");

      const result = await gmPostJson(`${HOLODISC_BASE}/api/library/import-url`, {
        url: downloadUrl,
        name: title,
        author,
        source: "sketchfab",
        source_url: location.href,
        tags: ["sketchfab"],
      });

      btn.classList.add("is-success");
      setBtnLabel(btn, `Imported: ${result.item?.name || title}`);
      setTimeout(() => {
        btn.disabled = false;
        btn.classList.remove("is-success");
        setBtnLabel(btn, "Import to HoloDisc");
      }, 4500);
    } catch (err) {
      alert(`HoloDisc Import failed: ${err.message || err}`);
      btn.disabled = false;
      btn.classList.remove("is-success");
      setBtnLabel(btn, "Import to HoloDisc");
    }
  }

  function injectButton() {
    if (!getModelUid()) return;
    if (document.getElementById(BTN_ID)) return;

    const actionsBar =
      document.querySelector(".model-actions, .c-model-actions") ||
      document.querySelector("[data-selenium='download-button']")?.parentElement ||
      document.querySelector("button[data-selenium='download-button']")?.parentElement;

    if (!actionsBar) return;

    ensureStyles();
    const btn = document.createElement("button");
    btn.id = BTN_ID;
    btn.type = "button";
    btn.title = `Send this 3D model directly to HoloDisc Studio (${HOLODISC_BASE})`;
    setBtnLabel(btn, "Import to HoloDisc");
    btn.addEventListener("click", () => importCurrentModel(btn));
    actionsBar.appendChild(btn);
  }

  const obs = new MutationObserver(() => injectButton());
  obs.observe(document.body, { childList: true, subtree: true });
  setInterval(injectButton, 1500);
  injectButton();
})();
