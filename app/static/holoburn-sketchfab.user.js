// ==UserScript==
// @name         HoloBurn — Sketchfab Importer
// @namespace    __HOLOBURN_ORIGIN__/
// @version      1.4.2
// @description  Adds an "Import to HoloBurn" button on downloadable Sketchfab 3D model pages.
// @author       HoloBurn
// @updateURL    __HOLOBURN_ORIGIN__/holoburn-sketchfab.user.js
// @downloadURL  __HOLOBURN_ORIGIN__/holoburn-sketchfab.user.js
// @match        https://sketchfab.com/3d-models/*
// @match        https://sketchfab.com/models/*
// @match        __HOLOBURN_ORIGIN__/*
// @match        http://localhost:8765/*
// @match        http://127.0.0.1:8765/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @grant        unsafeWindow
// @connect      sketchfab.com
// @connect      api.sketchfab.com
// @connect      __HOLOBURN_HOST__
// @connect      localhost
// @connect      127.0.0.1
// @connect      *
// @run-at       document-idle
// ==/UserScript==

(function () {
  "use strict";

  const SCRIPT_VERSION = "1.4.2";
  const HOLOBURN_BASE = "__HOLOBURN_ORIGIN__";
  const BTN_ID = "holoburn-import-btn";
  const STYLE_ID = "holoburn-import-btn-style";

  // Announce presence to the HoloBurn UI so it knows the userscript is installed
  if (!location.hostname.endsWith("sketchfab.com")) {
    document.documentElement.dataset.holoburnUserscript = SCRIPT_VERSION;
    window.dispatchEvent(new CustomEvent("holoburn-userscript-ready", { detail: { version: SCRIPT_VERSION } }));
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
        gap: 6px !important;
        width: auto !important;
        min-width: 0 !important;
        height: auto !important;
        margin: 0 30px 0 0 !important;
        padding: 0 !important;
        border: 0 !important;
        background: none !important;
        box-shadow: none !important;
        color: #666666 !important;
        font-family: "Open Sans", sans-serif !important;
        font-size: 14px !important;
        font-weight: 400 !important;
        line-height: 20px !important;
        letter-spacing: normal !important;
        text-transform: none !important;
        vertical-align: middle !important;
        white-space: nowrap !important;
        cursor: pointer !important;
      }
      #${BTN_ID} span {
        margin: 0 !important;
        padding: 0 !important;
      }
      #${BTN_ID} svg {
        width: 16px !important;
        height: 16px !important;
        margin: 0 !important;
        flex-shrink: 0 !important;
        stroke: #bbbbbb !important;
        fill: none !important;
      }
      #${BTN_ID}:hover:not(:disabled),
      #${BTN_ID}:hover:not(:disabled) svg {
        color: #1caad9 !important;
        stroke: #1caad9 !important;
      }
      #${BTN_ID}:disabled {
        cursor: wait !important;
      }
      #${BTN_ID}.is-success,
      #${BTN_ID}.is-success svg {
        color: #047857 !important;
        stroke: #10b981 !important;
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function getModelUid() {
    const m = location.pathname.match(/([a-f0-9]{32})(?:\/|$)/i);
    if (m) return m[1];
    const og = document.querySelector('meta[property="og:url"]')?.getAttribute("content") || "";
    const m2 = og.match(/([a-f0-9]{32})(?:\/|$)/i);
    return m2 ? m2[1] : null;
  }

  // Absolute, protocol-relative ("//host/…") or site-relative ("/i/…") links.
  function asUrl(str) {
    const v = String(str).trim();
    if (/^https?:\/\//i.test(v)) return v;
    if (/^\/\/[^/]/.test(v)) return "https:" + v;
    if (/^\/(i|download|archives)\//.test(v)) return "https://sketchfab.com" + v;
    return null;
  }

  // Shape of a response for error reports, with links and long strings redacted.
  function describeShape(val, depth = 0) {
    if (val === null || val === undefined) return String(val);
    if (Array.isArray(val)) return depth > 2 ? "[…]" : `[${val.slice(0, 2).map((v) => describeShape(v, depth + 1)).join(", ")}${val.length > 2 ? ", …" : ""}]`;
    if (typeof val === "object") {
      if (depth > 2) return "{…}";
      const keys = Object.keys(val).slice(0, 8);
      return `{${keys.map((k) => `${k}: ${describeShape(val[k], depth + 1)}`).join(", ")}${Object.keys(val).length > 8 ? ", …" : ""}}`;
    }
    if (typeof val === "string") {
      if (/^(https?:)?\/\//i.test(val)) {
        try { return `<link ${new URL(val, "https://sketchfab.com").host}>`; } catch (_) { return "<link>"; }
      }
      return val.length > 24 ? `"${val.slice(0, 20)}…"` : JSON.stringify(val);
    }
    return typeof val;
  }

  function looksLikeFile(link) {
    try {
      const u = new URL(link);
      return /\.(zip|glb|gltf|fbx|obj|usdz|stl|ply)$/i.test(u.pathname) || /amazonaws\.com$|cloudfront\.net$/i.test(u.host);
    } catch (_) {
      return false;
    }
  }

  function extractDownloadUrl(data) {
    if (!data || typeof data !== "object") return null;
    const containers = [data, data.latest, data.archives, data.formats, data.downloads].filter(
      (c) => c && typeof c === "object"
    );
    const preferredKeys = ["glb", "gltf", "source", "original", "fbx", "obj", "usdz"];

    function urlFromEntry(entry) {
      if (!entry) return null;
      if (typeof entry === "string") return asUrl(entry);
      if (Array.isArray(entry)) {
        for (const item of entry) {
          const u = urlFromEntry(item);
          if (u) return u;
        }
        return null;
      }
      if (typeof entry === "object") {
        for (const k of ["url", "downloadUrl", "download_url", "href", "link", "signedUrl", "signed_url"]) {
          const u = typeof entry[k] === "string" ? asUrl(entry[k]) : null;
          if (u) return u;
        }
      }
      return null;
    }

    for (const container of containers) {
      for (const key of preferredKeys) {
        const u = urlFromEntry(container[key]);
        if (u) return u;
      }
    }
    // Deep fallback: find any http(s) archive URL anywhere in the response
    const seen = new Set();
    const queue = [data];
    while (queue.length) {
      const cur = queue.shift();
      if (!cur || typeof cur !== "object" || seen.has(cur)) continue;
      seen.add(cur);
      const direct = urlFromEntry(cur);
      if (direct && looksLikeFile(direct)) return direct;
      for (const val of Object.values(cur)) {
        if (val && typeof val === "object") queue.push(val);
      }
    }
    return null;
  }

  function getCookie(name) {
    const m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  // Sketchfab's download endpoint needs the logged-in session cookie. A plain
  // fetch() from the userscript sandbox often goes out without it (Firefox
  // content scripts, Tampermonkey MV3 isolated worlds), so try the page's own
  // fetch first, then the sandbox fetch, then GM_xmlhttpRequest with cookies.
  function pageFetchJson(url, headers) {
    const win = typeof unsafeWindow !== "undefined" ? unsafeWindow : null;
    if (!win || typeof win.fetch !== "function" || win === window) return null;
    let init = { credentials: "include", headers };
    try {
      if (typeof cloneInto === "function") init = cloneInto(init, win);
    } catch (_) {}
    return win.fetch(url, init).then(async (res) => ({ status: res.status, text: await res.text() }));
  }

  function sandboxFetchJson(url, headers) {
    return fetch(url, { credentials: "include", headers }).then(async (res) => ({
      status: res.status,
      text: await res.text(),
    }));
  }

  function gmGetJson(url, headers) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: "GET",
        url,
        headers: { ...headers, Referer: location.href },
        anonymous: false,
        withCredentials: true,
        onload: (res) => resolve({ status: res.status, text: res.responseText || "" }),
        onerror: () => reject(new Error("network error")),
      });
    });
  }

  async function fetchSketchfabDownloadUrl(uid) {
    const csrf = getCookie("sb_csrftoken") || getCookie("csrftoken");
    const headers = {
      Accept: "application/json",
      "X-Requested-With": "XMLHttpRequest",
    };
    if (csrf) headers["X-CSRFToken"] = csrf;

    const endpoints = [
      `https://sketchfab.com/i/models/${uid}/download`,
      `https://api.sketchfab.com/v3/models/${uid}/download`,
    ];
    const transports = [
      ["page", pageFetchJson],
      ["sandbox", sandboxFetchJson],
      ["gm", gmGetJson],
    ];

    const attempts = [];
    let okShape = "";
    let sawAuthError = false;
    let otherDetail = "";
    for (const url of endpoints) {
      for (const [name, fn] of transports) {
        let res;
        try {
          const p = fn(url, headers);
          if (!p) continue;
          res = await p;
        } catch (e) {
          attempts.push(`${name}: ${e.message || "failed"}`);
          continue;
        }
        let json = null;
        try {
          json = JSON.parse(res.text);
        } catch (_) {}
        const detail = (json && typeof json === "object" && (json.detail || json.error)) || "";
        attempts.push(`${name} ${new URL(url).host}: HTTP ${res.status}${detail ? ` (${detail})` : ""}`);
        if (res.status === 401 || res.status === 403) {
          if (res.status === 401 || /auth|credential|log ?in|sign ?in/i.test(String(detail))) sawAuthError = true;
          else otherDetail = otherDetail || String(detail);
          continue;
        }
        if (res.status < 200 || res.status >= 300) continue;
        if (!json) {
          const head = res.text.trim().slice(0, 60).replace(/\s+/g, " ");
          okShape = okShape || (/^<(!doctype|html)/i.test(head) ? "an HTML page, not JSON" : `non-JSON text: ${head || "(empty)"}`);
          continue;
        }
        const found = extractDownloadUrl(json);
        if (found) return { url: found, shape: describeShape(json) };
        okShape = okShape || describeShape(json);
      }
    }

    console.warn("[HoloBurn] Sketchfab download lookup failed:", attempts, okShape);
    if (okShape) {
      // A logged-in answer beats the 401s of the other endpoint: report what it held.
      throw new Error(
        `Sketchfab answered but the response had no download link we recognise.\n\nResponse: ${okShape}\n\nTried: ${attempts.join("; ")}`,
      );
    }
    if (otherDetail) {
      throw new Error(`Sketchfab refused the download: ${otherDetail}`);
    }
    if (sawAuthError) {
      throw new Error(
        "Sketchfab did not see your login session. Make sure you are signed in on this tab, " +
          "then allow the script's request to sketchfab.com if Tampermonkey asks.\n\nTried: " +
          attempts.join("; "),
      );
    }
    throw new Error(`No downloadable archive URL found for this model.\n\nTried: ${attempts.join("; ")}`);
  }

  function cleanModelTitle(raw) {
    const t = String(raw || "").trim();
    const cleaned = t
      .replace(/(?:^|\s)[\(\[\{]\s*(?:free\s+)?download(?:\s+available|\s+free)?\s*[\)\]\}]/gi, " ")
      .replace(/^\s*(?:free\s+)?download\s*[-:|/]+\s*|\s*[-:|/]+\s*(?:free\s+)?download\s*$/gi, " ")
      .replace(/\s{2,}/g, " ")
      .replace(/^[\s\-:|/]+|[\s\-:|/]+$/g, "");
    return cleaned || t;
  }

  // The public model API is exact; the page markup mixes in subtitles and the
  // logged-in user's own name.
  async function getModelMeta(uid) {
    try {
      const res = await gmGetJson(`https://api.sketchfab.com/v3/models/${uid}`, { Accept: "application/json" });
      const data = JSON.parse(res.text);
      if (data.name) {
        return { title: cleanModelTitle(data.name), author: data.user?.displayName || data.user?.username || "" };
      }
    } catch (_) {}
    return scrapeModelMeta();
  }

  function scrapeModelMeta() {
    const titleEl =
      document.querySelector("h1.model-name__label, [data-selenium='model-name'], h1") ||
      document.querySelector('meta[property="og:title"]');
    const title = cleanModelTitle(
      (titleEl?.textContent || titleEl?.getAttribute("content") || document.title || "sketchfab-model")
        .replace(/\s*-\s*3D model by.*$/i, "")
        .trim(),
    );
    const authorEl = document.querySelector("[data-selenium='model-author'] a, .author-name");
    const author = (authorEl?.textContent || "").trim();
    return { title, author };
  }

  // With a site password set, HoloBurn answers 401 unless the request carries a Script (REST) key.
  // The key is kept in the userscript manager's own storage, not on the page, and is only ever
  // sent to HoloBurn.
  const KEY_STORE = "holoburn_key";
  function holoburnRequest(path, options) {
    const key = GM_getValue(KEY_STORE, "");
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: "POST",
        url: `${HOLOBURN_BASE}${path}`,
        data: options.data,
        // Tells HoloBurn that this is the script and not some web page: a page cannot send this header.
        headers: { "X-HoloBurn-Userscript": SCRIPT_VERSION, ...(options.headers || {}), ...(key ? { Authorization: `Bearer ${key}` } : {}) },
        onload: (res) => {
          let data = null;
          try {
            data = JSON.parse(res.responseText || "{}");
          } catch (_) {}
          if (data && res.status >= 200 && res.status < 300) return resolve(data);
          const err = new Error(data ? (typeof data.detail === "string" && data.detail) || `HTTP ${res.status}` : `Invalid server response (${res.status})`);
          // "cross_site": the browser added the HoloBurn login cookie, which does not count on sketchfab.com.
          err.needsKey = res.status === 401 || /^x-holoburn-auth:\s*cross_site/im.test(res.responseHeaders || "");
          reject(err);
        },
        onerror: () => reject(new Error(`Network error reaching HoloBurn (${HOLOBURN_BASE})`)),
      });
    });
  }

  function askForKey(message) {
    const typed = prompt(
      `${message}\n\nIn HoloBurn, open Settings > Assistants & Worker, press "+ New Key", pick Script (REST) with Full access, and paste the key here. ` +
        "Leave it empty to remove the saved key.",
      "",
    );
    if (typed === null) return false;
    const key = typed.trim();
    if (key && !/^hd_[A-Za-z0-9_-]{43}$/.test(key)) {
      alert("That is not a HoloBurn key. It starts with hd_.");
      return false;
    }
    GM_setValue(KEY_STORE, key);
    return Boolean(key);
  }

  // Ask for a key once when HoloBurn wants one, then try again.
  async function holoburnPost(path, options) {
    try {
      return await holoburnRequest(path, options);
    } catch (e) {
      if (!e.needsKey || !askForKey(`HoloBurn needs a key: ${e.message}.`)) throw e;
      return holoburnRequest(path, options);
    }
  }

  // Links on sketchfab.com only work with the login cookie, so HoloBurn's server
  // cannot fetch them: download here and upload the bytes instead.
  function gmGetFile(url, onPercent) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: "GET",
        url,
        headers: { Referer: location.href },
        responseType: "arraybuffer",
        anonymous: false,
        withCredentials: true,
        onprogress: (e) => {
          if (e.lengthComputable && e.total) onPercent(Math.round((e.loaded / e.total) * 100));
        },
        onload: (res) => {
          if (res.status >= 200 && res.status < 300 && res.response) resolve(new Uint8Array(res.response));
          else reject(new Error(`Sketchfab download failed: HTTP ${res.status}`));
        },
        onerror: () => reject(new Error("Network error downloading from Sketchfab")),
      });
    });
  }

  // Returns {bytes, ext} for a file, or {url} when Sketchfab answers with a link to it.
  async function downloadFromSketchfab(url, onPercent) {
    const bytes = await gmGetFile(url, onPercent);
    const head = new TextDecoder().decode(bytes.subarray(0, 4));
    if (head === "glTF") return { bytes, ext: "glb" };
    if (head.startsWith("PK")) return { bytes, ext: "zip" };
    if (head.startsWith("{")) {
      const json = JSON.parse(new TextDecoder().decode(bytes));
      const next = extractDownloadUrl(json);
      if (next) return { url: next };
      throw new Error(`Sketchfab returned no file.\n\nResponse: ${describeShape(json)}`);
    }
    throw new Error(`Sketchfab returned something that is not a model archive (${bytes.length} bytes).`);
  }

  function gmUploadFile(bytes, filename, fields) {
    const form = new FormData();
    form.append("file", new Blob([bytes]), filename);
    for (const [k, v] of Object.entries(fields)) form.append(k, v);
    return holoburnPost("/api/library/import", { data: form });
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
      let { url: downloadUrl, shape } = await fetchSketchfabDownloadUrl(uid);

      const { title, author } = await getModelMeta(uid);
      const meta = { name: title, author, source: "sketchfab", source_url: location.href };
      let file = null;
      if (/^https:\/\/(www\.)?sketchfab\.com\//i.test(downloadUrl)) {
        setBtnLabel(btn, "Downloading…");
        const got = await downloadFromSketchfab(downloadUrl, (pct) => setBtnLabel(btn, `Downloading ${pct}%…`));
        if (got.url) downloadUrl = got.url;
        else file = got;
      }

      setBtnLabel(btn, "Sending to HoloBurn…");
      let result;
      try {
        if (file) {
          const safe = title.replace(/[^\w .-]+/g, "_").slice(0, 80) || "sketchfab-model";
          result = await gmUploadFile(file.bytes, `${safe}.${file.ext}`, { ...meta, tags: "sketchfab" });
        } else {
          result = await holoburnPost("/api/library/import-url", {
            headers: { "Content-Type": "application/json" },
            data: JSON.stringify({ url: downloadUrl, ...meta, tags: ["sketchfab"] }),
          });
        }
      } catch (e) {
        // Name the link (without its signature) so a bad pick can be diagnosed.
        const u = new URL(downloadUrl);
        throw new Error(`${e.message}\n\nLink used: ${u.host}${u.pathname}\n\nResponse: ${shape}`);
      }

      btn.classList.add("is-success");
      setBtnLabel(btn, `Imported: ${result.item?.name || title}`);
      setTimeout(() => {
        btn.disabled = false;
        btn.classList.remove("is-success");
        setBtnLabel(btn, "Import to HoloBurn");
      }, 4500);
    } catch (err) {
      alert(`HoloBurn Import failed: ${err.message || err}`);
      btn.disabled = false;
      btn.classList.remove("is-success");
      setBtnLabel(btn, "Import to HoloBurn");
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
    btn.title = `Send this 3D model directly to HoloBurn (${HOLOBURN_BASE})`;
    setBtnLabel(btn, "Import to HoloBurn");
    // Only a real click: a script on the page must not start an import with the saved key
    btn.addEventListener("click", (event) => { if (event.isTrusted) importCurrentModel(btn); });
    // Sit next to the Download action; fall back to the end of the bar.
    const download = [...actionsBar.children].find((el) => /download/i.test(el.textContent));
    if (download) download.after(btn);
    else actionsBar.appendChild(btn);
  }

  GM_registerMenuCommand("Set HoloBurn Key", () => askForKey("Only needed when HoloBurn has a site password."));

  const obs = new MutationObserver(() => injectButton());
  obs.observe(document.body, { childList: true, subtree: true });
  setInterval(injectButton, 1500);
  injectButton();
})();
