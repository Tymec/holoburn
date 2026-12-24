const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
// Trailing icon for buttons that navigate to another tab (DESIGN.md: Buttons)
const GO_ICON = '<svg class="ico ico-sm ico-go"><use href="#i-go"/></svg>';

let activeEventSource = null;
let currentJobId = null;
let currentJobInfo = null;
let latestCalStatus = { random_iso_exists: false, random_iso_size: 0, timing_runs: [], geo_runs: [] };
let activeBatchData = null;
let calRedoOpen = false;

// ── Theme & Color Scheme ──
function applyThemeAndScheme(theme, scheme) {
  const t = theme === "light" ? "light" : "dark";
  const sc = ["ultraviolet", "cobalt", "plasma", "lagoon"].includes(scheme) ? scheme : "ultraviolet";
  document.documentElement.dataset.theme = t;
  document.documentElement.dataset.scheme = sc;
  const icoUse = $("#theme-toggle-ico use");
  if (icoUse) icoUse.setAttribute("href", t === "dark" ? "#i-sun" : "#i-moon");
  setSegValue("#set-ui-theme", t, false);
  if ($("#set-ui-scheme")) $("#set-ui-scheme").value = sc;
  $$("#scheme-swatches .scheme-btn").forEach((b) => b.classList.toggle("active", b.dataset.scheme === sc));
  redrawPreviews();
}

// ── Site password & Burn PIN state (app/site_auth.py) ──
// Every 401 that means "the session ended" opens the Log In Again modal (initSecurity below).
let siteAuth = { password_set: false, pin_set: false, pin_all_burns: true, locked: false };
const authCode = (res) => res.headers.get("X-HoloBurn-Auth") || "";
const _rawFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const res = await _rawFetch(...args);
  if (res.status === 401 && authCode(res) === "login") document.dispatchEvent(new CustomEvent("holoburn-login-needed"));
  return res;
};
// ── Failed requests: one wording for an error, an ended session and no connection ──
const NO_ANSWER = "Could not reach HoloBurn. Check that it is running, then try again.";
const BURN_NO_ANSWER = "HoloBurn did not answer, so the burn may or may not have started. Do not eject. Look at the console before you burn again.";
// fetch that answers instead of throwing when HoloBurn cannot be reached, so a caller has one path: !res.ok.
async function send(url, opts, noAnswer = NO_ANSWER) {
  try { return await fetch(url, opts); }
  catch (_) { return new Response(JSON.stringify({ detail: noAnswer }), { status: 503, headers: { "Content-Type": "application/json" } }); }
}
// What to tell the user about a refused request. "" when the session ended: the Log In Again dialog says that.
async function errText(res, fallback) {
  if (res.status === 401 && res.headers?.get("X-HoloBurn-Auth") === "login") return "";
  let detail = null;
  try { detail = (await res.json()).detail; } catch (_) { /* not JSON */ }
  if (typeof detail === "string" && detail) return detail;
  return `${fallback} (HoloBurn answered ${res.status}). Try again; if it repeats, look at the server log.`;
}
async function showFailed(res, fallback, sticky = false) {
  const text = await errText(res, fallback);
  if (text) toast(text, "err", null, sticky);
  return text;
}
// A thrown error in words: a browser's network error ("Failed to fetch") says nothing to the owner.
const failReason = (e) => (e instanceof TypeError ? NO_ANSWER
  : /^Log in to HoloBurn first/.test(e.message) ? "Your session ended. Log in again, then repeat what you were doing." : e.message);
async function loadSiteAuth() {
  try {
    const res = await fetch("/api/site-auth");
    if (res.ok) siteAuth = await res.json();
  } catch (_) { /* offline: the server checks anyway */ }
  return siteAuth;
}

// ── Reusable Safety Confirmation Modal ──
// With `askPin` it also asks for the Burn PIN and resolves to the typed PIN instead of true.
let confirmResolver = null;
let confirmAsksPin = false;
let confirmTextDefault = null; // set while the dialog asks for a name; an empty name keeps this one
function confirmDialog({ title = "Confirm Action", alertHtml = "", details = "", okText = "Confirm", cancelText = "Cancel", danger = false, askPin = false, pinError = "", discs = null, askText = null } = {}) {
  const modal = $("#confirm-modal");
  if (!modal) return Promise.resolve(window.confirm(details || title));
  const card = $("#confirm-modal-card");
  card?.classList.toggle("confirm-danger", !!danger);
  $("#confirm-modal-title").innerHTML = `<svg class="ico"><use href="#i-alert"/></svg> ${escapeHtml(title)}`;
  $("#confirm-modal-alert").innerHTML = alertHtml || escapeHtml(title);
  $("#confirm-modal-details").textContent = details || "";
  $("#confirm-modal-details").classList.toggle("hidden", !details);
  const okBtn = $("#btn-confirm-ok");
  okBtn.textContent = okText;
  okBtn.className = danger ? "btn danger" : "btn accent";
  confirmTextDefault = askText ? askText.value : null;
  $("#confirm-text-wrap")?.classList.toggle("hidden", !askText);
  if (askText) {
    $("#confirm-text-label").textContent = askText.label;
    $("#confirm-text").value = askText.value;
    setTimeout(() => { $("#confirm-text").focus(); $("#confirm-text").select(); }, 0);
  }
  $("#btn-confirm-cancel").textContent = cancelText;
  $("#btn-confirm-cancel").classList.toggle("hidden", !cancelText); // an information box has one button
  confirmAsksPin = askPin;
  $("#confirm-pin").value = "";
  $("#confirm-pin-wrap").classList.toggle("hidden", !askPin);
  showConfirmPinError(pinError);
  fillDiscChoice(discs);
  modal.classList.remove("hidden");
  return new Promise((resolve) => {
    confirmResolver = resolve;
  });
}
// "Which disc is this?" for a burn onto a rewritable batch: one select, preselected (the disc in the drive when its ID is
// known, else a never-used slot or the one with the oldest content). `discs` is { slots, selected } or null.
function fillDiscChoice(discs) {
  const wrap = $("#confirm-disc-wrap"), sel = $("#confirm-disc");
  if (!wrap || !sel) return;
  wrap.classList.toggle("hidden", !discs);
  sel.innerHTML = discs ? discs.slots.map((s) =>
    `<option value="${s.no}" ${s.no === discs.selected ? "selected" : ""}>${escapeHtml(discOptionText(s))}</option>`).join("") : "";
}
function discOptionText(s) {
  if (!s.used) return `${s.id} · not used yet`;
  const when = s.ts ? ` · ${new Date(s.ts * 1000).toLocaleDateString([], { month: "short", day: "numeric" })}` : "";
  return `${s.id} · holding ${s.holding || "a burn"}${s.outcome && s.outcome !== "good" ? ` (${s.outcome})` : ""}${when}`;
}
// The slots of the active batch when it is rewritable (and not a dry run), with the one to preselect; else null.
async function discChoiceFor(fields) {
  if (fields.dummy === "true" || fields.disc) return null;
  try {
    const store = await (await fetch("/api/batches")).json();
    const b = (store.batches || []).find((x) => x.id === store.active_id);
    if (!b || !b.rewritable || !(b.discs || []).length) return null;
    // Read the drive now: the disc may have been swapped since the last reading on screen.
    let seen = null;
    try { seen = (await (await fetch("/api/drive/info")).json()).disc_slot; } catch (_) {}
    const hit = seen && b.discs.find((s) => s.id === seen.id);
    const pre = hit || b.discs.find((s) => s.preselected) || b.discs[0];
    return { slots: b.discs, selected: pre.no };
  } catch (_) { return null; }
}
// A disc build (POST /api/generate/...). When ISO storage is full and Settings say "Ask" before cleaning old ISOs, the
// refusal lists the oldest burned ISOs that would make room: ask, delete those ISOs (projects stay) and build again.
async function postBuild(url, fd) {
  const res = await send(url, { method: "POST", body: fd });
  if (res.status !== 409) return res;
  let data = null;
  try { data = await res.clone().json(); } catch (_) { return res; }
  const plan = data && data.iso_clean;
  if (!plan || plan.mode !== "ask" || !(plan.items || []).length) return res;
  const gb = (b) => `${(b / 1e9).toFixed(1)} GB`;
  const ok = await confirmDialog({
    title: "ISO Storage Is Full",
    alertHtml: `Delete the ISO files of the ${plan.items.length} oldest burned disc${plan.items.length === 1 ? "" : "s"} (${gb(plan.free_bytes)}) to make room for this build? Their projects, previews, disc IDs and burn history stay, and Rebuild makes each ISO again.`,
    details: plan.items.map((i) => `${i.name} (${gb(i.size_bytes)})`).join("; "),
    okText: "Delete and Build",
    danger: true,
  });
  if (!ok) return res;
  const ids = plan.items.map((i) => i.id).join(",");
  const del = await fetch(`/api/iso-cleanup?ids=${encodeURIComponent(ids)}`, { method: "DELETE" });
  if (!del.ok) return res;
  loadOutputs();
  return send(url, { method: "POST", body: fd });
}
// An error that belongs to a field: the field says it is wrong and reads the reason again on every visit.
function setFieldError(field, errorId, wrong, focus = true) {
  if (!field) return;
  if (wrong) {
    field.setAttribute("aria-invalid", "true");
    field.setAttribute("aria-describedby", errorId);
    if (focus) field.focus();
  } else {
    field.removeAttribute("aria-invalid");
    field.removeAttribute("aria-describedby");
  }
}

function showConfirmPinError(text) {
  $("#confirm-pin-error").textContent = text || "";
  $("#confirm-pin-error").classList.toggle("hidden", !text);
  setFieldError($("#confirm-pin"), "confirm-pin-error", !!text);
}
function closeConfirmDialog(result) {
  if (result && confirmAsksPin) {
    result = $("#confirm-pin").value.trim();
    if (!result) {
      showConfirmPinError("Enter the Burn PIN");
      return;
    }
  }
  if (result && typeof confirmTextDefault === "string") result = $("#confirm-text").value.trim() || confirmTextDefault;
  $("#confirm-pin").value = "";
  $("#confirm-modal")?.classList.add("hidden");
  if (confirmResolver) {
    const r = confirmResolver;
    confirmResolver = null;
    r(result || false);
  }
}
$("#btn-confirm-ok")?.addEventListener("click", () => closeConfirmDialog(true));
$("#btn-confirm-cancel")?.addEventListener("click", () => closeConfirmDialog(false));
$("#btn-confirm-close")?.addEventListener("click", () => closeConfirmDialog(false));
$("#confirm-modal")?.addEventListener("click", (e) => { if (e.target === e.currentTarget) closeConfirmDialog(false); });
$("#confirm-pin")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); closeConfirmDialog(true); }
});
$("#confirm-text")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); closeConfirmDialog(true); }
});

// Confirm a burn, ask for the Burn PIN when the server wants one, and start it. A wrong PIN asks again.
// `fields` are the POST /api/burn form fields. Returns { res, pin, fields } (with the disc the owner picked), or null when the user cancelled.
async function rwBurnNeedsNoApproval() {
  try {
    const s = await (await fetch("/api/settings")).json();
    if (s.rw_burn_approval !== "never") return false;
    const d = await (await fetch("/api/drive/info?read_disc_id=false")).json();
    return !d.no_disc && !!(d.guardrail || {}).is_rewritable;
  } catch (_) { return false; }
}
async function confirmBurn(dialog, fields) {
  const real = fields.dummy !== "true";
  if (real) await loadSiteAuth();
  let askPin = real && siteAuth.pin_set && siteAuth.pin_all_burns;
  let pinError = "";
  const discs = real ? await discChoiceFor(fields) : null;
  // The owner's setting: a rewritable disc in the drive and no PIN asked, so no confirmation (the server picks the disc).
  if (real && !askPin && await rwBurnNeedsNoApproval()) {
    const res = await postBurn(fields, "");
    const code = authCode(res);
    if (!(code.startsWith("pin_") || code === "rate_limited")) return { res, pin: "", fields };
    askPin = true;
    pinError = code === "pin_required" ? "" : (await res.json().catch(() => ({}))).detail || "Wrong PIN";
  }
  for (;;) {
    const answer = await confirmDialog({ ...dialog, askPin, pinError, discs });
    if (!answer) return null;
    const pin = askPin ? answer : "";
    // Only a disc the owner picked is sent: left alone, the server takes the one it finds in the drive.
    const picked = $("#confirm-disc")?.value || "";
    const { disc, ...rest } = fields;
    if (discs) fields = picked && picked !== String(discs.selected) ? { ...rest, disc: picked } : rest;
    const res = await postBurn(fields, pin);
    const code = authCode(res);
    if (!real || !(code.startsWith("pin_") || code === "rate_limited")) return { res, pin, fields };
    askPin = true;
    pinError = code === "pin_required" ? "" : (await res.json().catch(() => ({}))).detail || "Wrong PIN";
  }
}
// What overriding a refused burn risks. Only the format mismatch is about the disc size.
function postBurn(fields, pin) {
  const fd = new FormData();
  Object.entries(fields).forEach(([k, v]) => fd.append(k, v));
  if (pin) fd.append("burn_pin", pin);
  window._onBurnPost?.(); // the Burn button says Starting…
  return send("/api/burn", { method: "POST", body: fd }, BURN_NO_ANSWER).then((res) => {
    if (res.status === 503) refreshJobHistory(); // the burn may be running: list it when HoloBurn answers
    return res;
  });
}

// ── Segmented Controls Helper ──
function setSegValue(targetSel, value, dispatch = false) {
  const input = $(targetSel);
  if (!input) return;
  input.value = String(value);
  const group = document.querySelector(`.seg-control[data-seg-target="${targetSel}"]`);
  if (group) {
    group.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.val === String(value));
    });
  }
  if (dispatch) {
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

document.addEventListener("click", (e) => {
  const btn = e.target.closest(".seg-control[data-seg-target] .seg-btn");
  if (!btn) return;
  const group = btn.closest(".seg-control");
  const targetSel = group?.dataset.segTarget;
  if (!targetSel) return;
  setSegValue(targetSel, btn.dataset.val, true);
});

function fmtBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0, v = bytes;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i >= 2 ? 2 : 0)} ${units[i]}`;
}

// The random-data calibration images (DVD/BD random.iso and CD random-cd.iso): no rename, no Mixtape, not a picture disc.
function isCalibrationIso(it) {
  return it?.kind === "calibration" || String(it?.id || "").startsWith("__calibration_random");
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ── Floating Toast Notifications (styled via style.css #holo-toast-stack / .holo-toast) ──
// `action` ({ label, run }) makes a toast that stays, with that button and Dismiss.
function toast(message, kind = "info", action = null, sticky = false) {
  const norm = kind === "error" ? "err"
    : kind === "success" ? "ok"
    : kind === "warning" ? "warn"
    : ["info", "ok", "warn", "err"].includes(kind) ? kind : "info";
  let stack = document.getElementById("holo-toast-stack");
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "holo-toast-stack";
    stack.setAttribute("aria-live", "polite");
    document.body.appendChild(stack);
  }
  const el = document.createElement("div");
  el.className = `holo-toast is-${norm}`;
  el.setAttribute("role", norm === "err" ? "alert" : "status");
  el.textContent = String(message ?? "");
  const icon = { ok: "check", warn: "alert", err: "alert" }[norm];
  if (icon) el.insertAdjacentHTML("afterbegin", `<svg class="ico" aria-hidden="true"><use href="#i-${icon}"/></svg>`);
  stack.appendChild(el);

  let dismissed = false;
  const dismiss = () => {
    if (dismissed) return;
    dismissed = true;
    clearTimeout(timer);
    el.classList.add("is-leaving");
    setTimeout(() => el.remove(), 200);
  };
  // Long enough to read: warnings and errors stay longer, a long text longer still, and it waits under the pointer.
  const bad = norm === "err" || norm === "warn";
  const ms = Math.min(15000, Math.max(bad ? 8000 : 3200, el.textContent.length * 70));
  let timer = null;
  if (action) {
    el.insertAdjacentHTML("beforeend", `<button type="button" class="btn small">${escapeHtml(action.label)}</button><button type="button" class="btn ghost small">Dismiss</button>`);
    el.querySelector("button").addEventListener("click", action.run); // the click then reaches the toast, which closes
  } else if (sticky) { // something to act on: it stays until clicked
    el.insertAdjacentHTML("beforeend", `<button type="button" class="btn ghost small">Dismiss</button>`);
  } else {
    timer = setTimeout(dismiss, ms);
    el.addEventListener("mouseenter", () => clearTimeout(timer));
    el.addEventListener("mouseleave", () => { if (!dismissed) timer = setTimeout(dismiss, 2000); });
  }
  el.addEventListener("click", dismiss);
  return el;
}

const scrollBehavior = () => (window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

// Focus a heading that a jump landed on: announced, and the next Tab goes on from there.
function focusHeading(h) {
  if (!h) return;
  h.setAttribute("tabindex", "-1");
  h.focus({ preventScroll: true });
}

// ── Tabs ──
const LAST_TAB_KEY = "holoburn.tab"; // localStorage: the tab open last, for Default Tab "Last open tab"
let tabSwitched = false;

function openStartTab() {
  if (tabSwitched) return; // a tab was already picked while the page was loading
  let tab = appSettings.default_tab;
  if (tab === "last") { try { tab = localStorage.getItem(LAST_TAB_KEY); } catch (_) { return; } }
  if ($$(".tab").some((t) => t.dataset.tab === tab && !t.classList.contains("active"))) switchTab(tab);
}

function switchTab(tabName) {
  tabSwitched = true;
  try { localStorage.setItem(LAST_TAB_KEY, tabName); } catch (_) { /* storage blocked */ }
  // A new screen starts at its top (narrow windows scroll the page). A caller that jumps to a row does it afterwards.
  if (!$(`#tab-${tabName}`)?.classList.contains("active")) window.scrollTo?.(0, 0);
  const leaving = document.activeElement?.closest?.(".panel");
  $$(".tab").forEach((t) => {
    const isActive = t.dataset.tab === tabName;
    t.classList.toggle("active", isActive);
    if (isActive) t.setAttribute("aria-current", "page");
    else t.removeAttribute("aria-current");
  });
  $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  // A button inside the old screen is now hidden and focus would fall to the top: move it to the new heading.
  if (leaving && leaving.id !== `tab-${tabName}`) focusHeading($(`#tab-${tabName} h2`));
  if (["hologram", "tilt", "zoetrope"].includes(tabName)) window.lastPictureTab = tabName;
  if (["hologram", "tilt", "art2d", "zoetrope"].includes(tabName)) window.followFormPreset?.(tabName);
  const activeTabEl = $$(".tab").find((t) => t.dataset.tab === tabName);
  const sectionLabel = $("#shell-top-section");
  if (sectionLabel) sectionLabel.textContent = activeTabEl?.querySelector(".tab-label")?.textContent || "";
  setRailOpen(false);
  if (tabName === "projects") loadProjects();
  if (tabName === "outputs") { updateActiveBurnSummary(); loadOutputs(); loadDriveInfo(); }
  if (tabName === "calibrate") { loadDriveInfo(); loadCalStatus(); }
  if (tabName === "batches") loadBatch();
  if (tabName === "zoetrope") drawZoetropeCanvas();
  if (tabName === "mixtape") window.loadMixtapeTab?.();
  if (tabName === "hologram") scheduleHoloPreview();
  if (tabName === "tilt") drawTiltArtPreview();
  if (tabName === "art2d") drawArt2dPreview();
  if (tabName === "library") { syncLibProfileAdd(); loadLibrary(); }
  if (tabName === "help") renderHelpGuideTab();
  if (tabName === "settings") {
    window.loadAssistantKeys?.(); // a key may have been used since the page loaded
    refreshSettings();
    checkRwBuild();
  }
}

$$(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// Narrow windows: the rail is a drawer opened from the top bar's menu button.
function setRailOpen(open) {
  const btn = $("#btn-rail-menu");
  if (!btn) return;
  const wasOpen = document.body.classList.contains("rail-open");
  document.body.classList.toggle("rail-open", open);
  btn.setAttribute("aria-expanded", open ? "true" : "false");
  btn.setAttribute("aria-label", open ? "Close navigation" : "Open navigation");
  $("#rail-scrim").hidden = !open;
  // What the open drawer covers is out of reach for Tab and screen readers too.
  $$("main.container, #console-drawer, .shell-top").forEach((el) => { el.inert = open; });
  if (open) ($("#app-rail .tab.active") || $("#app-rail .tab"))?.focus();
  else if (wasOpen && $("#app-rail").contains(document.activeElement)) btn.focus();
}
$("#btn-rail-menu")?.addEventListener("click", () => setRailOpen(!document.body.classList.contains("rail-open")));
$("#rail-scrim")?.addEventListener("click", () => setRailOpen(false));
window.matchMedia("(min-width: 761px)").addEventListener("change", (e) => { if (e.matches) setRailOpen(false); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && document.body.classList.contains("rail-open")) setRailOpen(false);
});
$("#shell-top-section").textContent = $(".tab.active .tab-label")?.textContent || "";
// The icon rail hides the status texts: mirror them into tooltips.
$$(".rail-stat .drive-pill").forEach((pill) => {
  const text = pill.querySelector(".pill-text");
  const base = pill.title;
  const sync = () => {
    const full = [text.textContent, pill.dataset.model].filter(Boolean).join(" · ");
    pill.title = base ? `${full} (${base})` : full;
  };
  sync();
  new MutationObserver(sync).observe(text, { childList: true, characterData: true, subtree: true });
});

$("#drive-pill")?.addEventListener("click", () => switchTab("calibrate"));

// ── Unified 3D Hologram Source Mode Helper ──
function setHoloSourceMode(mode) {
  const eff = mode || "model";
  const inp = $("#holo-mode-input");
  if (inp) inp.value = eff;
  $$("#form-hologram .mode-section").forEach((sec) => {
    sec.classList.toggle("hidden", sec.dataset.for !== eff);
  });
  syncGratingPairUI();
  if (typeof scheduleHoloPreview === "function") scheduleHoloPreview();
}

// L/R grating pair only takes effect with exactly 2 views (CLI ignores --pair otherwise).
// Each disc preset can store its winning test-tile pair (settings.lr_pairs); "Auto" then uses it.
const GRATING_TILE_NAMES = { "B9,92": "Tile 1 · B9 / 92", "66,B9": "Tile 2 · 66 / B9", "A5,66": "Tile 3 · A5 / 66", "CE,9A": "Tile 4 · CE / 9A", "66,92": "Tile 5 · 66 / 92" };

function holoPresetLrPair() {
  const presetId = $("#form-hologram")?.querySelector('[name="preset"]')?.value || "";
  let pairs = {};
  try { pairs = (appSettings && typeof appSettings.lr_pairs === "object" && appSettings.lr_pairs) || {}; } catch (e) { /* settings not initialised yet */ }
  const pair = String(pairs[presetId] || "").toUpperCase();
  return { presetId, pair: GRATING_TILE_NAMES[pair] ? pair : "" };
}

let _lrLastPresetId = null;

// A calibrated preset (stored winning L/R tile) doesn't need the test tile by default.
function applyPresetTestTileDefault(presetId, stored) {
  if (presetId === _lrLastPresetId) return;
  const first = _lrLastPresetId === null;
  _lrLastPresetId = presetId;
  const cb = $("#holo-add-test");
  if (!cb) return;
  let want;
  try { want = stored ? false : !appSettings.default_no_test; } catch (e) { return; }
  if (first && !stored) return; // initial load: leave the settings-driven default alone
  if (cb.checked !== want) {
    cb.checked = want;
    cb.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

function syncGratingPairUI() {
  if (isBdrPresetId($('#form-hologram [name="preset"]')?.value || "")) return; // the pair is hidden and off on BD-R
  const input = $("#holo-grating-pair");
  if (!input) return;
  const form = $("#form-hologram");
  const mode = $("#holo-mode-input")?.value || "model";
  let viewCount = null;
  if (mode === "sbs" || mode === "two") viewCount = 2;
  else if (mode === "model") viewCount = Number(form?.querySelector('[name="views"]')?.value);
  else if (mode === "depth") viewCount = Number(form?.querySelector('[name="views_depth"]')?.value);
  const ok = viewCount === null || viewCount === 2 || mode === "frames";

  const { presetId, pair: stored } = holoPresetLrPair();
  applyPresetTestTileDefault(presetId, stored);
  if (input.value === "AUTO" || (input.value && !GRATING_TILE_NAMES[input.value])) input.value = "";
  const val = input.value;

  $$("#holo-lr-cards .choice-card").forEach((btn) => {
    const on = btn.dataset.lr === val;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-checked", on ? "true" : "false");
    btn.disabled = !ok;
  });
  const autoSub = $("#holo-lr-auto-sub");
  if (autoSub) autoSub.textContent = stored ? `Preset: ${GRATING_TILE_NAMES[stored].split(" · ")[0]}` : "From distance";

  const summary = $("#holo-lrpair-summary");
  if (summary) {
    let items;
    if (!ok) items = [{ text: "Needs 2 views" }];
    else if (val) items = [{ text: `Override · ${GRATING_TILE_NAMES[val].split(" · ")[0]}`, active: true }];
    else if (stored) items = [{ text: `Preset · ${GRATING_TILE_NAMES[stored].split(" · ")[0]}` }];
    else items = [{ text: "Auto" }];
    summary.innerHTML = _drawerChipHtml(items);
  }

  const txt = $("#holo-grating-pair-text");
  if (txt) {
    let msg;
    if (!ok) msg = "Set Views to 2 to force an L/R pair; 3+ views pick patterns automatically.";
    else if (mode === "frames") msg = "Applies only if the Multi-Angle set has exactly 2 frames.";
    else if (!val && stored) msg = "Using the winning test tile saved for this preset.";
    else if (val && val !== stored) msg = "Overrides the preset default for this build only.";
    else if (val) msg = "This tile is the preset default.";
    else msg = "Picked from viewing distance. Burn a test tile, then save the winner.";
    txt.textContent = msg;
  }

  const btn = $("#btn-holo-pair-default");
  if (btn) {
    let action = "";
    if (presetId && GRATING_TILE_NAMES[val] && val !== stored) action = "set";
    else if (presetId && stored && (!val || val === stored)) action = "clear";
    btn.dataset.action = action;
    btn.textContent = action === "set" ? "Save as preset default" : "Clear preset default";
    btn.classList.toggle("hidden", !action || !ok);
  }
}

$("#holo-lr-cards")?.addEventListener("click", (e) => {
  const card = e.target.closest(".choice-card[data-lr]");
  const input = $("#holo-grating-pair");
  if (!card || card.disabled || !input) return;
  input.value = card.dataset.lr;
  syncGratingPairUI();
});

$("#btn-holo-pair-default")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const input = $("#holo-grating-pair");
  const { presetId } = holoPresetLrPair();
  if (!input || !presetId) return;
  const setting = btn.dataset.action === "set";
  const fd = new FormData();
  fd.append("preset", presetId);
  fd.append("pair", setting ? input.value : "");
  btn.disabled = true;
  try {
    const res = await fetch("/api/settings/lr-pair", { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    appSettings = { ...appSettings, lr_pairs: data.lr_pairs || {} };
    try { localStorage.setItem(SETTINGS_LS_KEY, JSON.stringify(appSettings)); } catch (err) {}
    input.value = "";
    refreshLrReminder();
    _lrLastPresetId = null; // re-apply the test-tile default for the newly (un)calibrated preset
    toast(setting ? `Saved ${GRATING_TILE_NAMES[fd.get("pair")]} as this preset's default.` : "Cleared this preset's default L/R pair.", "ok");
  } catch (err) {
    toast(`Couldn't save the preset L/R pair: ${failReason(err)}`, "error");
  } finally {
    btn.disabled = false;
    syncGratingPairUI();
  }
});
$("#form-hologram")?.addEventListener("input", (e) => {
  if (e.target?.name === "views" || e.target?.name === "views_depth") syncGratingPairUI();
});

// ── Calibration tab: find & save the winning L/R test tile per preset (after Step 5) ──
const CAL_LR_TILE_SVG = `<svg viewBox="0 0 36 24" aria-hidden="true"><rect x="1" y="1" width="34" height="22" rx="4" fill="#0f1526" stroke="#475569" stroke-width="1.2"/><text x="11" y="16" font-size="10" font-weight="700" fill="#7dd3fc" text-anchor="middle">L</text><path d="M18 6v12" stroke="#475569" stroke-width="1"/><text x="25" y="16" font-size="10" font-weight="700" fill="#f0abfc" text-anchor="middle">R</text></svg>`;
const CAL_LR_NONE_SVG = `<svg viewBox="0 0 36 24" aria-hidden="true"><rect x="1" y="1" width="34" height="22" rx="4" fill="#0f1526" stroke="#475569" stroke-dasharray="3 2" stroke-width="1.2"/><path d="M10 12h16M22 8l4 4-4 4" stroke="#94a3b8" stroke-width="1.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
let calLrReopen = false; // the saved tile is one line until "Change" is pressed
let calLrPick = null; // null = mirror the saved tile; "" = none; else a pair id

function calLrState() {
  const presetId = $("#cal-lr-preset")?.value || "";
  const pairs = (appSettings && typeof appSettings.lr_pairs === "object" && appSettings.lr_pairs) || {};
  const raw = String(pairs[presetId] || "").toUpperCase();
  return { presetId, saved: GRATING_TILE_NAMES[raw] ? raw : "" };
}

function renderCalLrSection() {
  const wrap = $("#cal-lr-cards");
  if (!wrap) return;
  if (!wrap.children.length) {
    const opts = [["", "None", "Use distance"], ...Object.entries(GRATING_TILE_NAMES).map(([k, v]) => [k, ...v.split(" · ")])];
    wrap.innerHTML = opts.map(([k, title, sub]) =>
      `<button type="button" class="choice-card" role="radio" aria-checked="false" data-lr="${k}">${k ? CAL_LR_TILE_SVG : CAL_LR_NONE_SVG}` +
      `<span class="choice-title">${escapeHtml(title)}</span><span class="choice-sub">${escapeHtml(sub)}</span></button>`).join("");
  }
  const { presetId, saved } = calLrState();
  const sel = calLrPick === null ? saved : calLrPick;
  $$("#cal-lr-cards .choice-card").forEach((btn) => {
    const on = btn.dataset.lr === sel && !(calLrPick === null && !saved); // nothing saved or picked: nothing is chosen
    btn.classList.toggle("hidden", !btn.dataset.lr && !saved); // "None" clears a saved tile, so it needs one
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-checked", on ? "true" : "false");
  });
  const open = !saved || calLrReopen || calLrPick !== null;
  $("#cal-lr-body")?.classList.toggle("hidden", !open);
  $("#cal-lr-done")?.classList.toggle("hidden", open);
  if (saved && $("#cal-lr-done-text")) {
    const opt = $("#cal-lr-preset")?.selectedOptions?.[0];
    $("#cal-lr-done-text").textContent = `${GRATING_TILE_NAMES[saved]} on ${opt ? opt.textContent.trim() : "this preset"}. Every 2-view build on it uses this pair.`;
  }
  const status = $("#cal-lr-status");
  if (status) {
    status.textContent = saved ? `Saved · ${GRATING_TILE_NAMES[saved].split(" · ")[0]}` : "Not set";
    status.classList.toggle("ok", !!saved);
  }
  const save = $("#btn-cal-lr-save");
  if (save) {
    save.disabled = !presetId || sel === saved;
    save.textContent = sel || !saved ? "Save as Preset Default" : "Clear Preset Default";
    const why = $("#cal-lr-why");
    if (why) why.textContent = !presetId ? "Select a disc preset first" : (sel === saved ? (saved ? "Already saved for this preset" : "Pick a tile to save") : "");
  }
}

$("#cal-lr-cards")?.addEventListener("click", (e) => {
  const card = e.target.closest(".choice-card[data-lr]");
  if (!card) return;
  calLrPick = card.dataset.lr;
  renderCalLrSection();
});
$("#cal-lr-preset")?.addEventListener("change", () => { calLrPick = null; renderCalLrSection(); });
$("#btn-cal-lr-change")?.addEventListener("click", () => { calLrReopen = true; renderCalLrSection(); });

$("#btn-cal-lr-save")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const { presetId, saved } = calLrState();
  const pair = calLrPick === null ? saved : calLrPick;
  if (!presetId) return;
  const fd = new FormData();
  fd.append("preset", presetId);
  fd.append("pair", pair);
  btn.disabled = true;
  try {
    const res = await fetch("/api/settings/lr-pair", { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    appSettings = { ...appSettings, lr_pairs: data.lr_pairs || {} };
    try { localStorage.setItem(SETTINGS_LS_KEY, JSON.stringify(appSettings)); } catch (err) {}
    calLrPick = null;
    calLrReopen = false;
    _lrLastPresetId = null;
    syncGratingPairUI();
    refreshLrReminder();
    toast(pair ? `Saved ${GRATING_TILE_NAMES[pair].split(" · ")[0]} as the L/R default for this preset.` : "Cleared this preset's L/R default.", "ok");
  } catch (err) {
    toast(`Couldn't save the L/R tile: ${failReason(err)}`, "error");
  } finally {
    renderCalLrSection();
  }
});

$("#btn-cal-lr-test")?.addEventListener("click", () => {
  const presetId = $("#cal-lr-preset")?.value || "";
  switchTab("hologram");
  const form = $("#form-hologram");
  if (!form) return;
  const presetSel = form.querySelector('[name="preset"]');
  if (presetSel && presetId && presetSel.value !== presetId) {
    presetSel.value = presetId;
    presetSel.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const mode = $("#holo-mode-input")?.value || "model";
  const viewsName = mode === "depth" ? "views_depth" : (mode === "model" ? "views" : "");
  const views = viewsName ? form.querySelector(`[name="${viewsName}"]`) : null;
  if (views && Number(views.value) !== 2) {
    views.value = 2;
    views.dispatchEvent(new Event("input", { bubbles: true }));
    views.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const test = $("#holo-add-test");
  if (test && !test.checked) {
    test.checked = true;
    test.dispatchEvent(new Event("change", { bubbles: true }));
  }
  syncGratingPairUI();
  toast("Views set to 2 and the L/R test tile is on. Pick a source and generate.", "ok");
});
$("#form-hologram")?.addEventListener("change", (e) => {
  if (["views", "views_depth", "preset", "grating_pair"].includes(e.target?.name)) syncGratingPairUI();
});

// ── L/R tile reminder banner ──
// An L/R test disc was built on a preset that still has no saved winning tile: remind the user
// to check the tiles and save the winner, so later 2-view builds stop guessing from distance.
const LR_REMIND_NEVER_KEY = "holoburn.lrReminder.never"; // localStorage: JSON list of preset ids
const LR_REMIND_LATER_KEY = "holoburn.lrReminder.later"; // sessionStorage: JSON list of preset ids
let lrReminderOutputs = null;
let lrReminderPreset = "";

function _lrRemindList(store, key) {
  try { const v = JSON.parse(store.getItem(key) || "[]"); return Array.isArray(v) ? v : []; } catch (e) { return []; }
}
function _lrRemindAdd(store, key, id) {
  const list = _lrRemindList(store, key);
  if (!list.includes(id)) list.push(id);
  try { store.setItem(key, JSON.stringify(list)); } catch (e) { /* storage unavailable */ }
}

async function refreshLrReminder(items) {
  if (Array.isArray(items)) lrReminderOutputs = items;
  if (lrReminderOutputs === null) {
    try {
      const res = await fetch("/api/outputs");
      lrReminderOutputs = res.ok ? ((await res.json()).items || []) : [];
    } catch (e) { lrReminderOutputs = []; }
  }
  const banner = $("#lr-reminder-banner");
  if (!banner) return;
  const pairs = (appSettings && typeof appSettings.lr_pairs === "object" && appSettings.lr_pairs) || {};
  const skip = new Set([..._lrRemindList(localStorage, LR_REMIND_NEVER_KEY), ..._lrRemindList(sessionStorage, LR_REMIND_LATER_KEY)]);
  // Newest first (the API sorts by mtime); one entry per preset that still needs a tile.
  const pending = [];
  for (const it of lrReminderOutputs) {
    const pid = String(it.preset || "");
    if (!it.lr_test || !pid || skip.has(pid) || pending.some((p) => p.preset === pid)) continue;
    if (GRATING_TILE_NAMES[String(pairs[pid] || "").toUpperCase()]) continue;
    pending.push(it);
  }
  const first = pending[0];
  lrReminderPreset = first ? String(first.preset) : "";
  banner.classList.toggle("hidden", !first);
  if (!first) return;
  const p = presetsById.get(lrReminderPreset);
  const label = p ? presetDisplayName(p) : lrReminderPreset;
  const when = first.mtime ? new Date(first.mtime * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "";
  $("#lr-reminder-title").textContent = `Save the winning L/R tile for ${label}`;
  const more = pending.length > 1 ? ` ${pending.length - 1} more preset${pending.length > 2 ? "s" : ""} also need${pending.length > 2 ? "" : "s"} one.` : "";
  $("#lr-reminder-sub").textContent =
    `You built an L/R test disc on this preset${when ? ` (${when}, “${first.name}”)` : ""}. ` +
    `Once it's burned, check the five tiles and save the winner. Until then, 2-view builds pick the pair from viewing distance.${more}`;
}

$("#btn-lr-reminder-go")?.addEventListener("click", () => {
  const pid = lrReminderPreset;
  calMedia = "dvd"; // the L/R section is hidden for a CD or BD-R
  calMediaPicked = true;
  updateCalibrationWizardUI();
  switchTab("calibrate");
  const sel = $("#cal-lr-preset");
  if (sel && pid && [...sel.options].some((o) => o.value === pid)) {
    sel.value = pid;
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  }
  requestAnimationFrame(() => $("#cal-lr-section")?.scrollIntoView({ behavior: scrollBehavior(), block: "start" }));
});
$("#btn-lr-reminder-later")?.addEventListener("click", () => {
  if (lrReminderPreset) _lrRemindAdd(sessionStorage, LR_REMIND_LATER_KEY, lrReminderPreset);
  refreshLrReminder();
});
$("#btn-lr-reminder-never")?.addEventListener("click", () => {
  if (lrReminderPreset) _lrRemindAdd(localStorage, LR_REMIND_NEVER_KEY, lrReminderPreset);
  refreshLrReminder();
});

// ── Console & Job Streaming ──
const CONSOLE_COLLAPSED_KEY = "holoburn_console_collapsed";

function setConsoleCollapsed(collapsed, persist = true) {
  const drawer = $("#console-drawer");
  if (!drawer) return;
  drawer.classList.toggle("collapsed", collapsed);
  if (collapsed) drawer.classList.remove("expanded");
  $("#btn-collapse-console")?.setAttribute("aria-expanded", collapsed ? "false" : "true");
  $("#console-title-toggle")?.setAttribute("aria-expanded", collapsed ? "false" : "true");
  if ($("#btn-toggle-console")) {
    $("#btn-toggle-console").textContent = drawer.classList.contains("expanded") ? "Normal" : "Expand";
  }
  if (persist) {
    try { localStorage.setItem(CONSOLE_COLLAPSED_KEY, collapsed ? "1" : "0"); } catch (e) {}
  }
}

// On phones the panel always starts closed, whatever the saved default says.
const consolePhoneQuery = window.matchMedia("(max-width: 760px)");
if (consolePhoneQuery.matches) setConsoleCollapsed(true, false);

function applyConsoleDefault(mode) {
  const drawer = $("#console-drawer");
  if (!drawer) return;
  if (consolePhoneQuery.matches) {
    setConsoleCollapsed(true, false);
  } else if (mode === "expanded") {
    setConsoleCollapsed(false, false);
    drawer.classList.add("expanded");
    if ($("#btn-toggle-console")) $("#btn-toggle-console").textContent = "Normal";
  } else if (mode === "collapsed") {
    setConsoleCollapsed(true, false);
  } else {
    let closed = true; // closed until the user (or a job) opens it
    try { closed = localStorage.getItem(CONSOLE_COLLAPSED_KEY) !== "0"; } catch (e) {}
    setConsoleCollapsed(closed, false);
  }
}

$("#btn-collapse-console")?.addEventListener("click", () => {
  setConsoleCollapsed(!$("#console-drawer").classList.contains("collapsed"));
});
$("#console-title-toggle")?.addEventListener("click", () => {
  setConsoleCollapsed(!$("#console-drawer").classList.contains("collapsed"));
});
$("#btn-toggle-console")?.addEventListener("click", () => {
  const drawer = $("#console-drawer");
  if (drawer.classList.contains("collapsed")) setConsoleCollapsed(false);
  drawer.classList.toggle("expanded");
  $("#btn-toggle-console").textContent = drawer.classList.contains("expanded") ? "Normal" : "Expand";
});

// A failure message can end in a marker like [help:disc-id]: the console shows it as a "Learn more" link that opens
// that help topic (the marker names the topic with dashes, HELP_TOPICS keys use underscores).
const HELP_MARKER_RE = /\s*\[help:([a-z0-9-]+)\]/g;
function stripHelpMarkers(line) {
  return String(line || "").replace(HELP_MARKER_RE, "");
}
function appendConsoleLine(out, line) {
  const text = String(line || "");
  const markers = [...text.matchAll(HELP_MARKER_RE)];
  if (!markers.length) {
    out.appendChild(document.createTextNode(text + "\n"));
    return;
  }
  out.appendChild(document.createTextNode(stripHelpMarkers(text) + " "));
  for (const m of markers) {
    const topic = m[1].replace(/-/g, "_");
    if (!HELP_TOPICS[topic]) continue;
    const a = document.createElement("a");
    a.href = "#";
    a.className = "help-link";
    a.dataset.helpTopic = topic;
    a.textContent = "Learn more";
    out.appendChild(a);
  }
  out.appendChild(document.createTextNode("\n"));
}
document.addEventListener("click", (e) => {
  const link = e.target.closest?.("a.help-link[data-help-topic]");
  if (!link) return;
  e.preventDefault();
  openHelpModal(link.dataset.helpTopic);
});

// The status bar shows the newest log line, so the panel can stay closed.
function setConsoleLastLine(line) {
  const el = $("#console-last");
  if (!el) return;
  const shown = stripHelpMarkers(line);
  el.textContent = shown;
  el.title = shown;
}

function setConsoleProgress(pct, state = "running") {
  const fill = $("#console-progress-fill");
  const badge = $("#console-pct");
  if (!fill || !badge) return;
  const bar = $("#console-progress");
  fill.classList.remove("done", "err");
  if (state === "done") {
    pct = 100;
    fill.classList.add("done");
  } else if (state === "failed" || state === "cancelled") {
    fill.classList.add("err");
  }
  if (pct == null || Number.isNaN(pct)) {
    fill.style.width = "0%";
    badge.classList.add("hidden");
    bar?.removeAttribute("aria-valuenow");
  } else {
    const clamped = Math.max(0, Math.min(100, pct));
    fill.style.width = `${clamped.toFixed(1)}%`;
    badge.textContent = `${Math.round(clamped)}%`;
    bar?.setAttribute("aria-valuenow", String(Math.round(clamped)));
    badge.classList.remove("hidden");
  }
}

function parseProgressFromLine(line) {
  if (!line) return null;
  const mCdrdao = line.match(/^\s*Wrote (\d+) of (\d+) MB/); // cdrdao: the percents in its line are the buffers
  if (mCdrdao) return Number(mCdrdao[2]) > 0 ? Math.min(100, (Number(mCdrdao[1]) / Number(mCdrdao[2])) * 100) : null;
  if (/^\s*Wrote \d+ blocks\. Buffer fill/.test(line)) return 100;
  const mPct = line.match(/(\d+(?:\.\d+)?)\s*%/);
  if (mPct) {
    const v = parseFloat(mPct[1]);
    if (v >= 0 && v <= 100) return v;
  }
  const mFrac = line.match(/(\d+)\s*\/\s*(\d+)/);
  if (mFrac) {
    const num = parseFloat(mFrac[1]), den = parseFloat(mFrac[2]);
    if (den > 0 && num <= den) return (num / den) * 100;
  }
  return null;
}

$("#btn-cancel-job")?.addEventListener("click", async () => {
  const id = currentJobId; // the job the dialog names: another one can attach while it is open
  if (!id) return;
  const isLiveBurn = currentJobInfo?.kind === "burn" && !currentJobInfo?.meta?.dummy;
  const ok = await confirmDialog({
    title: isLiveBurn ? "ABORT LIVE DISC BURN?" : "Cancel Running Job?",
    alertHtml: isLiveBurn
      ? `<strong>CRITICAL DISC HAZARD:</strong> Cancelling an active optical burn immediately halts the laser mid-track and will <strong>permanently void (ruin) the physical disc</strong> currently in ${driveDeviceHtml()}.`
      : "Stop the currently running background job? Any partial output will be discarded.",
    details: isLiveBurn
      ? "The disc will also be logged as Void in your active spindle batch. Only proceed if you intentionally want to abort this disc."
      : `Job: ${currentJobInfo?.title || id}`,
    okText: isLiveBurn ? "Abort Burn & Void Disc" : "Cancel Job",
    cancelText: isLiveBurn ? "Keep Burning" : "Keep Running",
    danger: true,
  });
  if (!ok) return;
  const res = await send(`/api/jobs/${id}/cancel`, { method: "POST" });
  if (res.ok) return toast("Cancelling…", "info");
  toast(isLiveBurn
    ? "The cancel did not reach HoloBurn. The burn may still be running: do not eject."
    : "The cancel did not reach HoloBurn, so the job may still be running. Check the console before you touch the drive.", "err", null, true);
});

$("#job-history-select")?.addEventListener("change", (e) => {
  if (e.target.value) attachJob(e.target.value, null, true);
});

async function refreshJobHistory(selectId = null) {
  const res = await send("/api/jobs");
  if (!res.ok) return []; // keep the list; the console says what happens to a shown job
  const { jobs } = await res.json();
  const sel = $("#job-history-select");
  if (!sel) return jobs;
  sel.innerHTML = jobs.length
    ? jobs.map((j) => `<option value="${j.id}">[${j.status === "queued" ? queueLabel(j.queue_position).toLowerCase() : j.status}] ${escapeHtml(j.title)}</option>`).join("")
    : `<option value="">No jobs yet</option>`;
  if (selectId) sel.value = selectId;
  return jobs;
}

// "Queued, 2nd in line": where a waiting job stands (1 = next to start).
function queueLabel(position) {
  if (!position) return "Queued";
  const n = Number(position);
  const suffix = n % 100 >= 11 && n % 100 <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th");
  return n === 1 ? "Queued, next in line" : `Queued, ${n}${suffix} in line`;
}

let queuePollTimer = null;
function watchQueuePosition(jobId, status) {
  clearInterval(queuePollTimer);
  queuePollTimer = null;
  if (status !== "queued") return;
  queuePollTimer = setInterval(async () => {
    if (currentJobId !== jobId) { clearInterval(queuePollTimer); queuePollTimer = null; return; }
    try {
      const res = await fetch(`/api/jobs/${jobId}`);
      if (!res.ok) return;
      const j = await res.json();
      if (j.status !== "queued") { clearInterval(queuePollTimer); queuePollTimer = null; return; }
      setConsoleStatus("queued", null, j.queue_position);
    } catch (e) {}
  }, 3000);
}

// What a screen reader hears about the job: each new status once, not every percent or log line.
// A job that ends while the owner waits is said by its toast (announceJobEnd), so done and failed are only
// said here for a job picked from the list (`say` is "all"). `say` false: the status is not known yet.
let saidJobStatus = "";
function announceJobStatus(status, say) {
  if (say === false || (say !== "all" && (status === "done" || status === "failed"))) return;
  const key = `${currentJobId}:${status}`;
  if (key === saidJobStatus) return;
  saidJobStatus = key;
  const box = $("#job-announce");
  if (box) box.textContent = `${$("#console-job-title").textContent}: ${status === "lost" ? "stopped, HoloBurn restarted" : status}`;
}

function setConsoleStatus(status, title, queuePosition = null, say = true) {
  if (title) $("#console-job-title").textContent = title;
  const word = { running: "Running", done: "Done", failed: "Failed", cancelled: "Cancelled", lost: "Stopped: HoloBurn restarted" }[status];
  $("#console-job-status").textContent = status === "queued" ? queueLabel(queuePosition) : word || status || "";
  const dot = $("#job-dot");
  dot.className = "dot " + (status === "running" || status === "queued" ? "run" : status === "done" ? "ok" : status === "failed" ? "err" : "warn");
  $("#btn-cancel-job").classList.toggle("hidden", !(status === "running" || status === "queued"));
  if (status === "done") setConsoleProgress(100, "done");
  else if (status === "failed" || status === "cancelled") setConsoleProgress(null, status);
  announceJobStatus(status, say);
}

// The stream dropped (server restart, a phone that slept): ask for the job until the server answers, then show it again.
async function reconnectJob(jobId) {
  const stale = () => currentJobId !== jobId || activeEventSource;
  await new Promise((r) => setTimeout(r, 3000));
  if (stale()) return;
  let res = null;
  try { res = await fetch(`/api/jobs/${jobId}`); } catch (_) {}
  if (stale()) return;
  if (res?.status === 404) { // jobs live in memory: a restarted server forgot it
    setConsoleStatus("lost");
    appendConsoleLine($("#console-output"), currentJobInfo?.kind === "burn"
      ? "HoloBurn restarted during this burn. Check the Disc Log on Batches and do not reuse the disc before you have looked at it."
      : "HoloBurn restarted before this job finished. Start it again.");
    jobFinished(jobId);
    return;
  }
  if (!res?.ok) { // say it: a frozen progress bar under "Running" reads as a stuck job
    $("#console-job-status").textContent = "Connection lost, retrying…";
    $("#job-dot").className = "dot warn";
    return reconnectJob(jobId);
  }
  await attachJob(jobId); // (it calls jobFinished when the job ended meanwhile)
}

// True when the server has nothing left to do for this job. `over` comes after "done": the batch log, a renamed preset
// and the other records are written in between, and reading them at "done" would show the old ones.
function jobOver(j) {
  return ["done", "failed", "cancelled"].includes(j?.status) && j.over !== false;
}

function jobFinished(jobId) {
  refreshJobHistory(jobId);
  loadPresets();
  loadCalStatus();
  loadOutputs();
  loadBatch();
  // A job that used the drive (burn, calibration step) changed the disc in it: read the drive again, or the
  // Drive panel keeps saying "Blank - ready to burn" for a disc that was just written.
  if (currentJobInfo?.uses_drive) loadDriveInfo();
}

// A job that ended while the user was waiting for it: say so, the console may be closed.
function announceJobEnd(status, job, title) {
  if (job?.kind === "burn") showBurnResult(status, job, title);
  if (status === "failed") toast(`${title} failed. Open the console for the reason.`, "err");
  else if (status !== "done") return;
  else if (!String(job?.kind || "").startsWith("generate-")) toast(`${title} finished`, "ok");
  else toast(`ISO ready: ${title}`, "ok", { label: "Open ISOs & Burn", run: () => showOutput(job.meta?.output_dir) });
}
// The end of a burn, kept in the Drive section: on a phone the console is closed.
function showBurnResult(status, job, title) {
  const el = $("#out-burn-result");
  if (!el) return;
  const test = String(title).startsWith("[TEST BURN]");
  const name = String(title).match(/Burn (?:BD-R |CD )?\([^)]*\) (.+) @ /)?.[1] || String(title);
  const last = ($("#console-output")?.textContent || "").trim().split("\n").pop();
  const done = test ? `Test burn finished: ${name}. Nothing was written to the disc.`
    : `Burn finished: ${name}.${job.meta?.output_id ? " Look at the disc under one small light, then log the result in Batches." : ""}`;
  const failed = `${test ? "Test burn" : "Burn"} failed: ${name}. ${last} See the console; do not reuse the disc unless the log says nothing was written.`;
  el.textContent = status === "done" ? done : status === "failed" ? failed : "";
  el.classList.toggle("hidden", !el.textContent);
  el.classList.toggle("is-warn", status === "failed");
}
function showOutput(id) {
  if (id) outState.openId = id;
  switchTab("outputs");
  renderOutputs();
  if (id) $(`#outputs-list [data-out-row="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "center" });
}

let attachSeq = 0; // the newest attachJob call: an older one that is still waiting gives up
// `old`: a job picked from the list, not one that was just started, so its end is no news.
async function attachJob(jobId, title = null, old = false) {
  const seq = ++attachSeq;
  const started = !old && jobId !== currentJobId; // not a reconnect to the job already shown
  if (started) setConsoleCollapsed(false, false);
  if (activeEventSource) { activeEventSource.close(); activeEventSource = null; }
  currentJobId = jobId;
  const out = $("#console-output");
  out.textContent = "";
  setConsoleLastLine("");
  setConsoleProgress(0, "running");
  watchQueuePosition(jobId, "");
  setConsoleStatus("running", title || `Job ${jobId}`, null, false);
  await refreshJobHistory(jobId);
  if (seq !== attachSeq) return;

  let after = 0;
  let over = false;
  try {
    const res = await fetch(`/api/jobs/${jobId}`);
    if (res.ok) {
      const j = await res.json();
      if (seq !== attachSeq) return;
      currentJobInfo = j;
      setConsoleStatus(j.status, j.title || title, j.queue_position, old ? "all" : true);
      watchQueuePosition(jobId, j.status);
      over = jobOver(j);
      if (Array.isArray(j.logs) && j.logs.length) {
        out.textContent = "";
        for (const l of j.logs) appendConsoleLine(out, l);
        out.scrollTop = out.scrollHeight;
        setConsoleLastLine(j.logs[j.logs.length - 1]);
        for (let i = j.logs.length - 1; i >= 0; i--) {
          const p = parseProgressFromLine(j.logs[i]);
          if (p !== null) { setConsoleProgress(p, j.status); break; }
        }
      }
      after = j.log_lines || 0;
    }
  } catch (e) {}
  if (seq !== attachSeq) return;

  if (over) {
    if (!old) {
      jobFinished(jobId);
      announceJobEnd(currentJobInfo.status, currentJobInfo, currentJobInfo.title || title);
    }
    return;
  }

  if (currentJobInfo?.id === jobId && currentJobInfo.uses_drive) { // show "Drive busy…" now, not when it ends
    $("#out-burn-result")?.classList.add("hidden");
    loadDriveInfo();
  }

  const es = new EventSource(`/api/jobs/${jobId}/stream?after=${after}`);
  activeEventSource = es;
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "log") {
      appendConsoleLine(out, msg.line);
      out.scrollTop = out.scrollHeight;
      setConsoleLastLine(msg.line);
      const p = parseProgressFromLine(msg.line);
      if (p !== null) setConsoleProgress(p, "running");
    } else if (msg.type === "status") {
      setConsoleStatus(msg.status);
      watchQueuePosition(jobId, msg.status);
      if (jobOver(msg)) {
        es.close();
        activeEventSource = null;
        jobFinished(jobId);
        const info = currentJobInfo?.id === jobId ? currentJobInfo : null; // this job's details may not have loaded
        announceJobEnd(msg.status, info, info?.title || title || `Job ${jobId}`);
      }
    }
  };
  es.onerror = () => {
    es.close();
    if (activeEventSource !== es) return;
    activeEventSource = null;
    reconnectJob(jobId);
  };
}

// ── Drive Info ──
// The drive's device path as drive info reports it (/dev/sr0 is only the default). Never hardcode it in a message.
function driveDevice() {
  return String(window._lastDriveInfo?.device || "").trim();
}
function driveDeviceHtml() {
  const dev = driveDevice();
  return dev ? `<code>${escapeHtml(dev)}</code>` : "the drive";
}
function syncDriveDeviceLabels() {
  const dev = driveDevice();
  if (dev) document.querySelectorAll("[data-drive-device]").forEach((el) => { el.textContent = dev; });
}
// Busy, gone or silent drive: the last disc's "Blank, ready to burn" must not stay on screen.
function clearDrivePanel() {
  const box = $("#drive-media");
  if (box) { box.classList.add("hidden"); box.innerHTML = ""; }
  if ($("#drive-raw")) $("#drive-raw").textContent = "";
  syncDriveCardExtras();
}
// The tray tests in the Optical Drive card hide with no drive, and while Drive Setup below shows the same block
// (unfinished setup). The raw output button hides when there is nothing to show.
function syncDriveCardExtras() {
  const d = window._lastDriveInfo;
  const gone = !!d && (!d.device_present || !!d.not_answering);
  const inSetup = ["needs_setup", "in_progress"].includes(driveSetup?.state);
  $("#tray-caps")?.classList.toggle("hidden", gone || inSetup);
  $(".drive-raw-footer")?.classList.toggle("hidden", !$("#drive-raw")?.textContent);
}
// `retry` is the owner's Check Again (or Refresh): only that may ask a drive that stopped answering once more.
async function loadDriveInfo(retry) {
  const pill = $("#drive-pill-text");
  const dot = $("#drive-dot");
  const details = $("#drive-details");
  let failed = false;
  try {
    const res = await (retry === true ? fetch("/api/drive/info?retry=true", { headers: { "X-HoloBurn-UI": "1" } }) : fetch("/api/drive/info"));
    if (!res.ok) throw new Error();
    const d = await res.json();
    window._lastDriveInfo = d;
    syncDriveDeviceLabels();
    $("#btn-eject").disabled = $("#btn-close-tray").disabled = !d.device_present || !!d.not_answering;
    const again = $("#btn-refresh-drive")?.lastChild;
    if (again) again.textContent = d.not_answering ? " Check Again" : " Refresh";
    loadTrayCaps(); // after the probe (the response came back), so the drive lock is free; reads the tray state only
    if (d.busy) {
      dot.className = "dot run";
      pill.textContent = "Drive busy…";
      details.innerHTML = `<div class="muted">${escapeHtml(d.message)}</div>`;
      clearDrivePanel();
      return;
    }
    if (!d.device_present) {
      dot.className = "dot err";
      delete $("#drive-pill").dataset.model;
      pill.textContent = "No drive";
      details.innerHTML = `<div class="muted">${escapeHtml(d.message)}</div>`;
      clearDrivePanel();
      return;
    }
    if (d.not_answering) {
      dot.className = "dot err";
      pill.textContent = "Drive not answering";
      details.innerHTML = `<div class="muted">${escapeHtml(d.message)}</div>`;
      clearDrivePanel();
      return;
    }
    const gr = d.guardrail || {};
    dot.className = d.no_disc ? "dot warn" : (gr.status === "warn" ? "dot warn" : "dot ok");
    const mediaChip = d.no_disc ? "No disc" : (gr.is_cd ? (gr.is_rewritable ? "CD-RW" : "CD-R") : gr.is_bdr ? (gr.is_lth ? "BD-R LTH" : gr.is_rewritable ? "BD-RE" : "BD-R 25GB HTL") : (plainMediaType(d.media_type) || "Disc"));
    $("#drive-pill").dataset.model = d.drive_model; // for the tooltip, which the pill's new text rebuilds
    pill.textContent = d.no_disc ? "No disc in drive" : `${mediaChip} in drive`;
    const speedsListed = d.write_speeds_listed !== false;
    const speedRow = !d.no_disc && speedsListed ? "" // the disc panel below says the speed
      : `<span class="kv-key">Write Speeds</span><span>${speedsListed ? d.write_speeds.map((s) => s + "x").join(", ") : d.no_disc ? "Insert a disc to see them" : "Not reported by the drive"}</span>`;
    details.innerHTML = `
      <span class="kv-key">Device</span><span><code>${escapeHtml(d.device)}</code></span>
      <span class="kv-key">Model</span><span>${escapeHtml(d.drive_model)}</span>
      <span class="kv-key">Media</span><span>${d.no_disc ? "No disc inserted" : escapeHtml(plainMediaType(d.media_type) || "Disc detected")}</span>
      ${speedRow}
    `;
    renderDriveMedia(d);
    $("#drive-raw").textContent = d.raw || "";
    syncDriveCardExtras();
    // The sector count for the export: the ATIP capacity for a CD, the free sectors otherwise.
    const calSectors = gr.is_cd ? (d.capacity_sectors || d.free_sectors) : d.free_sectors;
    if (calSectors && (!$("#cal-sectors").value || $("#cal-sectors").dataset.auto !== String(calSectors) && $("#cal-sectors").dataset.auto)) {
      $("#cal-sectors").value = calSectors;
    }
    if (calSectors) $("#cal-sectors").dataset.auto = String(calSectors);
    syncMediaKind();
    syncBurnSpeeds();
    loadBatch();
    offerNewSpindle(d);
    updateCalibrationWizardUI();
  } catch (e) {
    failed = true;
    window._lastDriveInfo = null; // an old reading must not keep Burn on
    dot.className = "dot err";
    pill.textContent = "Drive check failed";
    clearDrivePanel();
  } finally {
    renderBurnDrive(failed);
  }
}

// ── New spindle: a blank disc whose media ID (MID) no batch has ──
const SPINDLE_DISMISSED_KEY = "holoburn_spindle_dismissed";
const SPINDLE_DEFAULT_COUNT = { "BD-R": 25, "DVD-R": 50, "CD-R": 10 };
let spindleOffer = null; // { mid, type, media } while the dialog is open
function spindleDiscType(d) {
  if ((d.guardrail || {}).is_bdr) return "BD-R";
  return /\bCD/i.test(d.media_type || "") ? "CD-R" : "DVD-R";
}
// Called with each drive_info answer. batch_match === null on a blank disc with a MID means no batch has that MID.
async function offerNewSpindle(d) {
  const mid = d && d.is_blank && !d.no_disc && d.mid ? String(d.mid) : "";
  if (!mid) {
    sessionStorage.removeItem(SPINDLE_DISMISSED_KEY); // no blank disc in the drive: the next one is a different disc
    return;
  }
  if (d.batch_match !== null) return; // undefined: an older server; an object: a batch has it
  if (sessionStorage.getItem(SPINDLE_DISMISSED_KEY) === mid) return; // "Not now" for this disc
  const modal = $("#spindle-modal");
  if (!modal || (spindleOffer && spindleOffer.mid === mid)) return;
  const type = spindleDiscType(d);
  spindleOffer = { mid, type, media: type === "BD-R" ? "bdr" : type === "DVD-R" ? "dvd" : type === "CD-R" ? "cd" : "" };
  // A batch that has no media ID yet can take this disc's (a pack logged before its first disc went in), the same kind
  // of disc or a batch that has none set first, then the active one.
  let unclaimed = [];
  try {
    const store = await (await fetch("/api/batches")).json();
    unclaimed = (store.batches || [])
      .filter((x) => !x.archived && !x.media_id && (!x.media || !spindleOffer.media || x.media === spindleOffer.media))
      .sort((a, b) => (b.media === spindleOffer.media) - (a.media === spindleOffer.media) || (b.id === store.active_id) - (a.id === store.active_id));
  } catch (_) {}
  if (!spindleOffer || spindleOffer.mid !== mid) return; // closed or changed while the batches loaded
  const pick = $("#spindle-existing-batch");
  if (pick) {
    pick.innerHTML = "";
    for (const x of unclaimed) {
      const opt = document.createElement("option");
      opt.value = x.id;
      opt.textContent = `${x.id}: ${x.name}${x.total ? ` (${x.total} discs)` : ""}`;
      pick.appendChild(opt);
    }
  }
  $("#spindle-existing")?.classList.toggle("hidden", !unclaimed.length);
  setSpindlePrimary(unclaimed.length > 0);
  $("#spindle-modal-text").textContent = `This blank is ${mid} (${type}), which no batch has yet. How many discs are in the pack?`;
  $("#spindle-total").value = SPINDLE_DEFAULT_COUNT[type];
  $("#spindle-name").value = `${type} ${mid}`.slice(0, 80);
  modal.classList.remove("hidden");
  if (unclaimed.length) return pick?.focus();
  $("#spindle-total").focus();
  $("#spindle-total").select();
}
// With a batch this disc could belong to, "Use this batch" is the main and Enter action, and creating a second one is not.
function setSpindlePrimary(useExisting) {
  const use = $("#btn-spindle-use"), create = $("#btn-spindle-create");
  if (!use || !create) return;
  use.classList.toggle("hidden", !useExisting);
  use.type = useExisting ? "submit" : "button";
  create.type = useExisting ? "button" : "submit";
  create.textContent = useExisting ? "Create New Batch" : "Create Batch";
  create.classList.toggle("accent", !useExisting);
  create.classList.toggle("secondary", useExisting);
}
function closeSpindleDialog(dismiss) {
  if (dismiss && spindleOffer) sessionStorage.setItem(SPINDLE_DISMISSED_KEY, spindleOffer.mid);
  spindleOffer = null;
  $("#spindle-modal")?.classList.add("hidden");
}
$("#btn-spindle-later")?.addEventListener("click", () => closeSpindleDialog(true));
async function useSpindleBatch() {
  const batchId = $("#spindle-existing-batch")?.value || "";
  if (!spindleOffer || !batchId) return;
  const offer = spindleOffer;
  try {
    const sel = new FormData();
    sel.append("batch_id", batchId);
    const rs = await fetch("/api/batches/select", { method: "POST", body: sel });
    if (!rs.ok) throw new Error(`HTTP ${rs.status}`);
    const fd = new FormData();
    fd.append("media_id", offer.mid);
    if (offer.media) fd.append("media", offer.media);
    fd.append("in_drive", "true"); // the disc that was just inserted is out of the spindle
    const r = await fetch("/api/batch", { method: "POST", body: fd }); // the batch just made active
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    closeSpindleDialog(false);
    toast(`Write ${batchId} on the spindle box.`);
    await loadBatch();
    loadPresets();
    loadDriveInfo();
  } catch (err) {
    $("#spindle-modal-text").textContent = `Could not update the batch (${failReason(err)}). Try again, or press Not now.`;
  }
}
$("#spindle-modal")?.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { e.stopPropagation(); closeSpindleDialog(true); }
});
$("#spindle-form")?.addEventListener("submit", (e) => {
  e.preventDefault();
  return $("#btn-spindle-use")?.type === "submit" ? useSpindleBatch() : createSpindleBatch();
});
$("#btn-spindle-create")?.addEventListener("click", (e) => {
  if (e.currentTarget.type === "button") createSpindleBatch();
});
async function createSpindleBatch() {
  if (!spindleOffer) return;
  const offer = spindleOffer;
  const btn = $("#btn-spindle-create");
  btn.disabled = true;
  try {
    const fd = new FormData();
    fd.append("name", $("#spindle-name").value.trim() || `${offer.type} ${offer.mid}`);
    fd.append("total", String(Math.max(1, parseInt($("#spindle-total").value, 10) || SPINDLE_DEFAULT_COUNT[offer.type])));
    fd.append("media_id", offer.mid);
    if (offer.media) fd.append("media", offer.media);
    fd.append("in_drive", "true"); // the blank that was just inserted is already out of the spindle
    const r = await fetch("/api/batches", { method: "POST", body: fd });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const made = await r.json().catch(() => ({}));
    closeSpindleDialog(false);
    if (made.active_id) toast(`Write ${made.active_id} on the spindle box.`);
    await loadBatch();
    loadPresets();
    loadDriveInfo();
  } catch (err) {
    $("#spindle-modal-text").textContent = `Could not create the batch (${failReason(err)}). Try again, or press Not now.`;
  } finally {
    btn.disabled = false;
  }
}

// Disc capacity ring + status chips + a calm info line about the disc type under the drive key/value list.
const CD_SHORT_BELOW_SECTORS = 345000; // a blank with less ATIP capacity than this is a 74 minute CD (as media_kinds.py)
const DVD5_SECTORS = 2298496; // single-layer DVD±R user data area
const BDR25_SECTORS = 12219392; // single-layer 25 GB BD-R unformatted user data area
function renderDriveMedia(d) {
  const box = $("#drive-media");
  if (!box) return;
  const gr = d.guardrail || {};
  if (d.no_disc) {
    box.classList.remove("hidden");
    box.innerHTML = `
      <div class="drive-media-ring is-empty"><svg viewBox="0 0 120 120"><circle cx="60" cy="60" r="50" class="ring-track"/></svg><span>—</span></div>
      <div class="drive-media-info">
        <div class="drive-media-title">No disc in tray</div>
        <div class="muted">Insert a disc, then press <strong>Refresh</strong>.</div>
      </div>`;
    return;
  }
  const baseCap = gr.is_cd ? (d.capacity_sectors || d.free_sectors || 359846) : gr.is_bdr ? BDR25_SECTORS : DVD5_SECTORS;
  const total = Math.max(baseCap, d.free_sectors || 0);
  const free = d.free_sectors != null ? d.free_sectors : (d.is_blank ? total : 0);
  const freePct = Math.max(0, Math.min(1, free / total));
  const gib = (sectors) => (sectors * 2048 / 1024 ** 3).toFixed(2);
  const circ = 2 * Math.PI * 50;
  const maxSpeed = d.write_speeds_listed === false ? 0 : (d.write_speeds || []).slice(-1)[0];
  const status = d.is_blank
    ? `<span class="badge ok">Blank · ready to burn</span>`
    : (gr.is_rewritable
      ? `<span class="badge">Holds data · rewritable</span>`
      : `<span class="badge warn">Written · not blank</span>`);
  const formatChip = gr.is_bdr
    ? (gr.is_lth
      ? `<span class="badge">BD-R LTH</span>`
      : gr.is_rewritable
        ? `<span class="badge">BD-RE</span>`
        : gr.is_dual_layer
          ? `<span class="badge">BD-R Multi-Layer</span>`
          : gr.has_spare_areas
            ? `<span class="badge">Spare Areas Formatted</span>`
            : `<span class="bdr-pill">BD-R 25GB HTL</span>`)
    : (gr.is_cd ? `<span class="badge">${gr.is_rewritable ? "CD-RW" : "CD-R"} · 2D pictures</span>` : gr.is_rewritable ? `<span class="badge">Rewritable DVD</span>` : gr.is_dual_layer ? `<span class="badge">DVD Dual Layer</span>` : `<span class="badge">DVD-R</span>`);
  const guardrailHtml = gr.title
    ? `<div class="drive-guardrail is-${escapeHtml(gr.status || "ok")}"><strong>${escapeHtml(gr.title)}</strong>${escapeHtml(gr.detail || "")}</div>`
    : "";
  const matchHtml = discMatchHtml(d.disc_match);
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="drive-media-ring">
      <svg viewBox="0 0 120 120">
        <circle cx="60" cy="60" r="50" class="ring-track"/>
        <circle cx="60" cy="60" r="50" class="ring-fill" stroke-dasharray="${(circ * freePct).toFixed(1)} ${circ.toFixed(1)}"/>
      </svg>
      <span>${Math.round(freePct * 100)}%<small>free</small></span>
    </div>
    <div class="drive-media-info">
      <div class="drive-media-title">${gib(free)} GiB ${gr.is_cd ? "capacity" : "free"} <span class="muted">${gr.is_cd ? "(ATIP, whole disc)" : `of ${gib(total)} GiB`}</span></div>
      <div class="drive-media-bar"><div style="width:${(freePct * 100).toFixed(1)}%"></div></div>
      <div class="drive-media-chips">
        ${status}
        ${formatChip}
        ${maxSpeed ? `<span class="badge">Up to ${maxSpeed}x write</span>` : ""}
        ${d.mid ? `<span class="badge">${escapeHtml(d.mid)}</span>` : ""}
      </div>
      ${matchHtml}
      ${guardrailHtml}
    </div>`;
}

// What HoloBurn burned this disc from: thumbnail, name, burn facts and links, from drive_info's disc_match.
const DISC_OUTCOME_WORDS = { good: "good burn", void: "void / failed", calibration: "calibration", bad: "bad holo" };
function discMatchHtml(m) {
  if (!m) return "";
  const name = m.name || m.library_item_name || m.iso_name || (m.iso_exists ? "Disc image" : "Deleted disc image");
  const when = m.burned_at
    ? new Date(m.burned_at * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" })
    : "";
  const parts = [
    m.kind ? outKind({ kind: m.kind }) : "",
    when ? `${m.exact ? "burned" : "last burned"} ${when}` : "no burn logged",
    DISC_OUTCOME_WORDS[m.outcome] || m.outcome || "",
    m.batch_name ? `batch ${m.batch_name}` : "",
  ].filter(Boolean).map(escapeHtml);
  const note = m.exact
    ? ""
    : ` <span class="badge" title="This disc has no serial of its own, so HoloBurn only knows which image it holds, not which burn of it.">Same image</span>`;
  const links = [
    m.iso_exists && m.output_id ? `<button type="button" class="btn secondary small" data-disc-iso="${escapeHtml(m.output_id)}">Open ISO ${GO_ICON}</button>` : "",
    m.project_id ? `<button type="button" class="btn secondary small" data-disc-proj="${escapeHtml(m.project_id)}">Open project ${GO_ICON}</button>` : "",
    m.asset_exists && m.library_item_id ? `<button type="button" class="btn secondary small" data-disc-asset="${escapeHtml(m.library_item_id)}">Open asset ${GO_ICON}</button>` : "",
    m.entry_id && m.batch_id ? `<button type="button" class="btn secondary small" data-disc-entry="${escapeHtml(m.entry_id)}" data-disc-batch="${escapeHtml(m.batch_id)}">Open burn entry ${GO_ICON}</button>` : "",
  ].filter(Boolean).join("");
  return `<div class="drive-disc-match">
    ${outThumb({ previews: m.preview ? [m.preview] : [] }, "tbl-thumb drive-match-thumb")}
    <div class="drive-match-text">
      <b title="${escapeHtml(name)}">${escapeHtml(name)}</b>${note}
      <span class="muted">${parts.join(" · ")}</span>
      ${links ? `<span class="drive-match-links">${links}</span>` : ""}
    </div>
  </div>`;
}
$("#drive-media")?.addEventListener("click", (e) => {
  const el = e.target.closest("[data-disc-iso], [data-disc-proj], [data-disc-asset], [data-disc-entry]");
  if (!el) return;
  if (el.dataset.discProj) { projectsState.openId = el.dataset.discProj; switchTab("projects"); return; }
  if (el.dataset.discAsset) { switchTab("library"); loadLibrary(el.dataset.discAsset); return; }
  if (el.dataset.discEntry) { openBatchEntry(el.dataset.discBatch, el.dataset.discEntry); return; }
  outState.openId = el.dataset.discIso;
  switchTab("outputs");
  renderOutputs();
  $(`#outputs-list [data-out-row="${CSS.escape(el.dataset.discIso)}"]`)?.scrollIntoView({ block: "center" });
});

$("#btn-refresh-drive")?.addEventListener("click", () => loadDriveInfo(true));
$("#btn-eject")?.addEventListener("click", () => trayMove("eject"));
$("#btn-close-tray")?.addEventListener("click", () => trayMove("close"));

// ── Tray capabilities: Eject / Close, Test eject / Test close, the manual "can't close" flag ──
// GET /api/drive/tray-caps is read from loadDriveInfo (no poll loop of its own) and after each tray action; one
// request at a time, and nothing is redrawn when the answer did not change.
let trayCaps = null;
let trayCapsKey = "";
let trayCapsLoading = null;
let trayWorking = ""; // "eject" | "close" while a tray request is in flight
let trayMsg = { text: "", kind: "" }; // progress / result of the last test

function applyTrayCaps(c) {
  const key = JSON.stringify(c) + trayWorking + JSON.stringify(trayMsg);
  trayCaps = c;
  if (key === trayCapsKey) { renderTrayButtons(); return; } // unchanged: only undo what loadDriveInfo set on the buttons
  trayCapsKey = key;
  renderTrayCaps();
}

async function loadTrayCaps() {
  if (trayCapsLoading) return trayCapsLoading;
  trayCapsLoading = (async () => {
    try {
      const res = await fetch("/api/drive/tray-caps");
      if (res.ok) applyTrayCaps(await res.json());
      await loadDriveSetup();
    } catch (_) { /* the drive card shows its own failure */ } finally {
      trayCapsLoading = null;
    }
  })();
  return trayCapsLoading;
}

function trayReportedText(v) { return v === "yes" || v === "no" ? v : "unknown"; }

// "Reported yes. Tested here: works" with the tested part as a badge; a failure shows the error below it.
function trayRowHtml(label, reported, tested, extra = "") {
  const st = tested?.state === "works" || tested?.state === "failed" ? tested.state : "";
  const badge = st === "works" ? `<span class="badge ok">Tested here: works</span>`
    : st === "failed" ? `<span class="badge err">Tested here: failed</span>`
    : `<span class="badge">Tested here: not tested</span>`;
  const err = st === "failed" && tested.error ? `<div class="muted small">${escapeHtml(tested.error)}</div>` : "";
  return `<span class="kv-key">${label}</span><span>Reported: ${escapeHtml(trayReportedText(reported))} ${badge}${extra}${err}</span>`;
}

// Eject / Close buttons of the drive card and the Eject button of the ISOs & Burn drive section: greyed with the job
// name while a burn or another drive job runs.
function renderTrayButtons() {
  const c = trayCaps;
  if (!c) return;
  for (const id of ["#btn-eject", "#btn-close-tray", "#btn-out-eject"]) {
    const b = $(id);
    if (!b) continue;
    b.disabled = !c.device_present || c.busy || c.not_answering || !!trayWorking;
    b.title = c.busy ? c.busy_reason : c.not_answering ? "The drive is not answering" : "";
  }
}

function renderTrayCaps() {
  const c = trayCaps;
  if (!c) return;
  const working = !!trayWorking;
  renderTrayButtons();
  const manualExtra = c.close_unsupported_manual ? ` <span class="muted">Marked by you as unable to close.</span>` : "";
  const rows = trayRowHtml("Eject", c.reported?.eject, c.tested?.eject) + trayRowHtml("Close", c.reported?.close, c.tested?.close, manualExtra);
  const hints = [...new Set([c.eject_hint, c.close_hint].filter(Boolean))].join(" ");
  const canEject = c.can_test_eject && !working;
  const canClose = c.can_test_close && !working;
  const ejectTitle = c.eject_hint || "";
  const closeTitle = c.close_hint || "";
  $$(".tray-caps").forEach((box) => {
    box.querySelector(".tray-rows").innerHTML = rows;
    box.querySelector(".tray-rule").textContent = c.approval_rule || "";
    const manual = box.querySelector(".tray-manual");
    manual.checked = !!c.close_unsupported_manual;
    manual.disabled = working;
    const be = box.querySelector(".tray-test-eject");
    const bc = box.querySelector(".tray-test-close");
    be.disabled = !canEject;
    be.title = ejectTitle;
    bc.disabled = !canClose;
    bc.title = closeTitle;
    const msg = box.querySelector(".tray-msg");
    msg.textContent = trayMsg.text || hints;
    msg.classList.toggle("is-ok", !!trayMsg.text && trayMsg.kind === "ok");
    msg.classList.toggle("is-err", !!trayMsg.text && trayMsg.kind === "err");
    msg.classList.toggle("is-busy", !trayMsg.text && !!c.busy && !!c.busy_reason);
  });
}

function setTrayMsg(text, kind = "") {
  trayMsg = { text, kind };
  if (trayCaps) { trayCapsKey = ""; applyTrayCaps(trayCaps); }
}

// Why the tray did not move. A failed eject command's own output (`raw`: device paths, ioctl text) goes to Raw output;
// what the server wrote itself (manual close, not answering, still open) is shown as it is.
function trayFailText(action, d) {
  if (d.raw && $("#drive-raw")) $("#drive-raw").textContent = d.output || "";
  if (!d.raw && d.output) return d.output;
  return action === "eject"
    ? "The tray did not open. Close any program using the disc, then try again, or use the button on the drive."
    : "The tray did not close. Push it in by hand.";
}

// Plain Eject / Close (the drive card and the ISOs & Burn drive section). The server refuses them while a burn or
// another drive job runs, and says which job.
async function trayMove(action) {
  if (trayWorking || (trayCaps && trayCaps.busy)) return;
  trayWorking = action;
  trayCapsKey = "";
  if (trayCaps) applyTrayCaps(trayCaps);
  try {
    const res = await fetch(`/api/drive/${action}`, { method: "POST" });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) toast(typeof d.detail === "string" ? d.detail : `Could not ${action} the tray`, "error");
    else if (d.ok === false) toast(trayFailText(action, d), "error");
  } catch (_) {
    toast(`Could not ${action} the tray`, "error");
  } finally {
    trayWorking = "";
    trayCapsKey = "";
    if (action === "close") setTimeout(loadDriveInfo, 2500); else loadDriveInfo();
    loadTrayCaps();
  }
}

// Test eject / Test close (POST /api/drive/tray-test). A disc inside comes out with the tray, so Test eject asks first.
async function trayTest(action) {
  const c = trayCaps;
  if (!c || trayWorking || c.busy || !(action === "eject" ? c.can_test_eject : c.can_test_close)) return;
  if (action === "eject" && c.disc_inside !== false) {
    const ok = await confirmDialog({
      title: "Test Eject?",
      alertHtml: `The tray will open${c.disc_inside ? " and the disc in the drive comes out with it" : ""}.`,
      details: "Take the disc out if there is one, leave the tray open, then run Test close. Do not burn while the tray is open.",
      okText: "Open the Tray",
      danger: false,
    });
    if (!ok) return;
  }
  trayWorking = action;
  setTrayMsg(action === "eject" ? "Opening the tray…" : "Closing the tray, watching that it shuts (up to 15 seconds)…");
  let text = "";
  let kind = "err";
  try {
    const res = await fetch("/api/drive/tray-test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      text = typeof d.detail === "string" ? d.detail : `Test ${action} failed.`;
    } else if (d.ok && d.result === "works") {
      kind = "ok";
      text = action === "eject" ? "Tray opened. Now click Test close." : "Tray closed: this drive can close by command.";
    } else {
      text = (!d.raw && d.output) || (action === "eject" ? "The drive did not open the tray." : "The drive did not close the tray.");
      if (action === "close" && !/push the tray|by hand|finger/i.test(text)) text += " Push the tray in by hand.";
    }
    if (d.caps) { trayCaps = d.caps; trayCapsKey = ""; }
  } catch (_) {
    text = "Could not reach HoloBurn.";
  } finally {
    trayWorking = "";
    setTrayMsg(text, kind);
    loadDriveSetup();
    if (action === "close") setTimeout(loadDriveInfo, 2500); else loadDriveInfo();
  }
}

async function setTrayManual(value) {
  try {
    const res = await fetch("/api/drive/tray-caps", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ close_unsupported_manual: value }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) toast(typeof d.detail === "string" ? d.detail : "Could not save the setting", "error");
    else { trayCapsKey = ""; applyTrayCaps(d); }
  } catch (_) {
    toast("Could not save the setting", "error");
  }
  loadTrayCaps();
}

document.addEventListener("click", (e) => {
  const t = e.target.closest?.(".tray-test-eject, .tray-test-close");
  if (t) trayTest(t.classList.contains("tray-test-eject") ? "eject" : "close");
});
document.addEventListener("change", (e) => {
  if (e.target.classList?.contains("tray-manual")) setTrayManual(e.target.checked);
});
// ── Drive Setup (first-run card on Drive & Calibrate, GET/POST /api/drive/setup) ──
// Six steps: find the drive, tray tests, what it writes, speeds, an optional laser-off test burn, done. The tray
// buttons are the .tray-caps ones above. Nothing here moves the tray or burns without a click.
let driveSetup = null;
let setupOpen = false; // a finished or skipped setup opened again
let setupScanning = false;
const SETUP_LEVELS = { writes: "Writes", reads: "Reads only", no: "Cannot write", unknown: "Not checked" };
const TEST_BURN_ID = "__test_burn__";

async function loadDriveSetup() {
  try {
    const res = await fetch("/api/drive/setup");
    if (!res.ok) return;
    driveSetup = await res.json();
  } catch (_) { return; /* the drive card shows its own failure */ }
  renderDriveSetup();
  updateCalibrationWizardUI();
  syncBurnSpeeds();
}

// The calibration wizard waits for the setup only on a drive nobody has tested yet. Owners with a tray test on
// record, and anyone who skips, calibrate as before.
function calibrationGated() {
  const s = driveSetup;
  return !!s && ["needs_setup", "in_progress"].includes(s.state) && !s.tray?.done;
}

// Write speeds the setup recorded for a disc family ("dvd", "bd"); the burn command takes at most 16x.
function recordedSpeeds(family) {
  return (driveSetup?.speeds?.[family] || []).filter((x) => x >= 1 && x <= 16).sort((a, b) => a - b);
}

function setupTestState() {
  const s = driveSetup;
  const d = window._lastDriveInfo;
  if (!mockMode()) {
    return { can: false, note: "Not offered on a real drive: a laser-off run may still write the disc. Skip this step." };
  }
  const caps = s.capabilities || {};
  if (caps.bd?.level === "writes" && caps.dvd?.level !== "writes" && caps.cd?.level !== "writes") {
    return { can: false, note: "BD-R has no laser-off test, so there is nothing to do here." };
  }
  if (!d || d.busy) return { can: false, note: "The drive is busy." };
  if (d.no_disc) return { can: false, note: "Put a blank DVD-R, DVD-RW or CD in the drive, close the tray and press Refresh on the drive card." };
  const media = String(d.media_type || d.guardrail?.media_type || "").toUpperCase();
  if (d.guardrail?.is_bdr || media.includes("+") || media.includes("RAM")) {
    return { can: false, note: "This disc has no laser-off test. Use a blank DVD-R, DVD-RW or CD, or skip this step." };
  }
  return { can: true, note: "Writes nothing: the laser stays off, so the disc is not used up. It runs at 4x (a CD at its lowest speed if higher)." };
}

function renderSetupTest() {
  const s = driveSetup;
  const t = setupTestState();
  $("#setup-test-note").textContent = t.note;
  const btn = $("#btn-setup-test");
  btn.classList.toggle("hidden", !mockMode());
  btn.disabled = !t.can || !!trayWorking || !!trayCaps?.busy;
  btn.title = trayCaps?.busy ? trayCaps.busy_reason : "";
  const last = (s.test_burns || [])[s.test_burns.length - 1];
  const box = $("#setup-test-last");
  if (!last) { box.innerHTML = ""; return; }
  const when = last.ts ? `, ${new Date(last.ts * 1000).toLocaleDateString([], { month: "short", day: "numeric" })}` : "";
  const speed = last.speed ? ` at ${Number(last.speed)}x` : "";
  box.innerHTML = `<span class="badge ${last.result === "ok" ? "ok" : "err"}">${last.result === "ok" ? "Test burn OK" : "Test burn failed"}</span> ${escapeHtml(last.media || "")}${speed}${escapeHtml(when)}` +
    (last.result === "ok" || !(last.log || []).length ? "" : `<details class="raw-box"><summary>Show the last lines</summary><pre>${escapeHtml(last.log.join("\n"))}</pre></details>`);
}

function renderDriveSetup() {
  const s = driveSetup;
  if (!s || !$("#drive-setup-card")) return;
  const noDrive = s.state === "no_drive";
  const finished = s.state === "complete" || s.state === "skipped";
  // An unfinished setup comes first; once done it goes back under the drive card and the presets.
  const card = $("#drive-setup-card");
  const top = $(".cal-top");
  if (card && top?.before) {
    if (!noDrive && !finished) { if (card.nextElementSibling !== top) top.before(card); }
    else if (card.previousElementSibling !== top) top.after(card);
  }
  syncDriveCardExtras();
  $("#setup-nodrive").classList.toggle("hidden", !noDrive);
  $("#setup-done").classList.toggle("hidden", !finished);
  $("#setup-body").classList.toggle("hidden", noDrive || (finished && !setupOpen));
  const badge = $("#setup-badge");
  badge.textContent = s.state === "complete" ? "Set up ✓" : s.state === "skipped" ? "Skipped" : noDrive ? "No drive" : "Once per drive";
  badge.classList.toggle("ok", s.state === "complete");
  if (finished) {
    const done = $("#setup-done-badge");
    done.textContent = s.state === "complete" ? "Done" : "Skipped";
    done.classList.toggle("ok", s.state === "complete");
    $("#setup-summary").textContent = s.summary;
    $("#btn-setup-again").textContent = setupOpen ? "Hide" : "Open setup";
  }
  if (noDrive) return;

  const d = window._lastDriveInfo || {};
  const rep = trayCaps?.reported;
  const name = s.identity || (d.busy ? "" : d.drive_model) || "Not looked at yet";
  $("#setup-find").innerHTML =
    `<span class="kv-key">Drive</span><span>${escapeHtml(name)}</span>` +
    `<span class="kv-key">Device</span><span>${escapeHtml(s.device || "")}</span>` +
    (rep ? `<span class="kv-key">System reports</span><span>Open tray: ${trayReportedText(rep.eject)}, close tray: ${trayReportedText(rep.close)}</span>` : "");
  $$(".setup-scan").forEach((b) => {
    b.disabled = setupScanning || !!trayWorking || !!trayCaps?.busy;
    b.title = trayCaps?.busy ? trayCaps.busy_reason : "";
  });
  const fams = Object.entries(s.capabilities || {});
  $("#setup-caps").innerHTML = fams.map(([, c]) =>
    `<tr><td>${escapeHtml(c.name)}</td><td>${escapeHtml(SETUP_LEVELS[c.level] || c.level)}</td></tr>`).join("");
  const speedRows = fams.filter(([f]) => (s.speeds?.[f] || []).length).map(([f, c]) =>
    `<span class="kv-key">${escapeHtml(c.name)}</span><span>${s.speeds[f].map((x) => `${Number(x)}x`).join(", ")}</span>`).join("");
  $("#setup-speeds").innerHTML = speedRows
    ? `<div class="kv-list">${speedRows}</div><p class="hint">The burn speed menus offer these.</p>`
    : `<p class="hint">Put a blank disc in the drive, close the tray and look again.</p>`;
  renderSetupTest();

  const missing = (s.missing || []).map((m) => (m === "tray" ? "the tray test (step 2)" : "a look at the drive (step 1)"));
  $("#setup-finish-note").textContent = s.state === "complete" ? s.summary
    : missing.length ? `Still to do: ${missing.join(" and ")}. Or skip the setup.`
    : "Ready. Finish to save.";
  const fin = $("#btn-setup-finish");
  fin.disabled = missing.length > 0 || s.state === "complete";
  $("#btn-setup-skip").classList.toggle("hidden", finished);

  const flags = { ...s.steps, done: s.state === "complete" ? "done" : "todo" };
  const active = Object.keys(flags).find((k) => flags[k] === "todo");
  $$("#setup-stepper .wiz-step").forEach((el, idx) => {
    const done = flags[el.dataset.step] === "done";
    el.classList.toggle("done", done);
    el.classList.toggle("active", el.dataset.step === active);
    el.querySelector(".wiz-num").textContent = done ? "✓" : String(idx + 1);
  });
}

async function postDriveSetup(action) {
  postDriveSetup.ok = false;
  try {
    const res = await fetch("/api/drive/setup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) return toast(typeof d.detail === "string" ? d.detail : "Could not save the drive setup", "error");
    driveSetup = d;
    if (action === "complete" || action === "skip") setupOpen = false;
    postDriveSetup.ok = true;
  } catch (_) {
    return toast("Could not reach HoloBurn", "error");
  }
  renderDriveSetup();
  updateCalibrationWizardUI();
  syncBurnSpeeds();
}

$$(".setup-scan").forEach((btn) => btn.addEventListener("click", async () => {
  if (setupScanning) return;
  setupScanning = true;
  const label = btn.textContent;
  btn.textContent = "Looking…";
  renderDriveSetup();
  await postDriveSetup("scan");
  const looked = postDriveSetup.ok;
  setupScanning = false;
  btn.textContent = label;
  renderDriveSetup();
  await loadDriveInfo();
  if (looked) {
    const d = window._lastDriveInfo;
    toast(d && !d.no_disc ? "Drive checked." : "Drive checked. Put a disc in to learn its type and speeds.", "ok");
  }
}));
$("#btn-setup-finish")?.addEventListener("click", () => postDriveSetup("complete"));
$("#btn-setup-skip")?.addEventListener("click", () => postDriveSetup("skip"));
$("#btn-cal-gate-skip")?.addEventListener("click", () => postDriveSetup("skip"));
$("#btn-cal-gate-go")?.addEventListener("click", () => $("#drive-setup-card").scrollIntoView({ behavior: scrollBehavior() }));
$("#btn-setup-again")?.addEventListener("click", () => {
  setupOpen = !setupOpen;
  renderDriveSetup();
});
$("#btn-setup-test")?.addEventListener("click", async () => {
  if (!driveSetup || !setupTestState().can || trayCaps?.busy) return;
  const fields = { item_id: TEST_BURN_ID, speed: "4", engine: "xorriso", dummy: "true", eject_after: "false" };
  const burn = await confirmBurn({
    title: "Start test burn?",
    alertHtml: `Run a <strong>test burn</strong> (laser off) on the disc in ${driveDeviceHtml()}?`,
    details: "Nothing is written. It takes a few minutes, and the tray stays closed.",
    okText: "Start test burn",
    danger: false,
  }, fields);
  if (!burn) return;
  if (!burn.res.ok) {
    const d = await burn.res.json().catch(() => ({}));
    return toast(typeof d.detail === "string" ? d.detail : "The test burn did not start", "error");
  }
  const job = await burn.res.json();
  attachJob(job.id, job.title);
});

// ── Disc kind: a CD (batch or disc in the drive) takes 2D pictures only ──
// The 3D Hologram and Tilt tabs and the test-disc builders are dimmed with a visible reason, never hidden or blocked off:
// the tabs stay clickable and land on a notice. Elements opt in with data-media="dvd bdr" (the kinds they work for).
const MEDIA_BADGE = { dvd: "DVD-R", bdr: "BD-R", cd: "CD-R" };
const CD_NO_3D_REASON = "the 1.6 µm track pitch of a CD is too coarse for 3D";
const CD_CONTRAST_TEXT = "CD pictures are etched in the data: plain grey-on-dye contrast, best under one bright light. 4 tone levels (Shades) are untested on CD.";
let mediaCtxLast = "";

function activeBatchMedia() {
  const m = activeBatchData && activeBatchData.media;
  return m === "bdr" || m === "cd" ? m : "dvd";
}
function driveDiscIsCd() {
  const d = window._lastDriveInfo;
  return !!(d && !d.no_disc && d.guardrail && d.guardrail.is_cd);
}
// "batch" when the active batch holds CD-R, "drive" when only the disc in the drive is a CD, "" otherwise.
function cdContext() {
  if (activeBatchMedia() === "cd") return "batch";
  return driveDiscIsCd() ? "drive" : "";
}
function cdWhyShort(ctx) {
  return ctx === "batch" ? "Not available for a CD batch." : "Not available while a CD is in the drive.";
}
function cdNoticeLine(ctx, what) {
  const lead = ctx === "batch" ? "This batch holds CD-R" : "A CD is in the drive";
  return `${lead}: ${CD_NO_3D_REASON}. CDs take 2D Art, Zoetrope and Mixtape.`;
}
function mediaKindForForm(form) {
  const ctx = cdContext();
  if (ctx) return "cd";
  const sel = form?.querySelector('select[name="preset"]');
  return sel && isBdrPresetId(sel.value) ? "bdr" : "dvd";
}
// Disable the submit buttons that the current kind cannot use, and show why next to them.
// The contrast note shows only while the form's preset is a CD preset; it must follow the preset menu after it is rebuilt.
function syncCdContrast() {
  $$("[data-cd-contrast]").forEach((el) => {
    const p = el.closest("form")?.querySelector('select[name="preset"]')?.value || "";
    const show = !!cdBandOf(p);
    el.textContent = show ? CD_CONTRAST_TEXT : "";
    el.classList.toggle("hidden", !show);
  });
}
function syncMediaButtons() {
  const ctx = cdContext();
  syncShadesNotes();
  syncCdContrast();
  window.syncMixtapeKindText?.();
  window.syncGeneratorMixtapeBars?.(); // the preset menus changed: the DVD player option depends on the preset
  $$("button[data-media][type=submit]").forEach((btn) => {
    const allowed = (btn.dataset.media || "").split(/\s+/);
    const kind = mediaKindForForm(btn.closest("form"));
    const off = !allowed.includes(kind);
    btn.disabled = off;
    const why = btn.parentElement?.querySelector("[data-media-why]");
    if (why) {
      why.textContent = off && kind === "cd" ? cdWhyShort(ctx) : (off && kind === "bdr" && btn.dataset.bdrWhy) || "";
      why.classList.toggle("hidden", !why.textContent);
    }
  });
  if (typeof syncTiltLimit === "function") syncTiltLimit();
}
// The Grey shades checkbox means something different per disc kind; say only what applies to the kind the form is on.
const SHADES_NOTE = {
  dvd: "(experimental: DVD shows greys only with this on)",
  bdr: "Always on for BD-R.",
  cd: "(on a CD this gives 4 tone levels, greys, instead of 2, black and white)",
};
function syncShadesNotes() {
  $$("[data-shades-note]").forEach((el) => {
    const kind = mediaKindForForm(el.closest("form"));
    el.textContent = SHADES_NOTE[kind] || SHADES_NOTE.dvd;
    const box = el.closest("label")?.querySelector('input[name="shades"]');
    if (!box) return;
    if (kind === "bdr") {
      if (!box.disabled) box.dataset.userChecked = String(box.checked); // the DVD/CD choice, for later and for Save Project
      box.checked = box.disabled = true;
    } else if (box.disabled) {
      box.disabled = false;
      box.checked = box.dataset.userChecked === "true";
      delete box.dataset.userChecked;
    }
  });
}
// The sidebar tagline and the Disc Layout caption name the disc kind the batch (or the form's preset) works on.
const APP_TAGLINE = {
  dvd: "DVD-R 3D Hologram, Diffraction & Geometry Calibration",
  bdr: "BD-R 3D Hologram, Diffraction & Geometry Calibration",
  cd: "CD-R 2D Art, Zoetrope & Geometry Calibration",
};
function syncMediaLabels() {
  const sub = $("#app-subtitle");
  const line = APP_TAGLINE[activeBatchMedia()];
  if (sub && sub.textContent !== line) sub.textContent = line;
  const holoKind = mediaKindForForm($("#form-hologram"));
  const cap = `120 mm ${MEDIA_BADGE[holoKind] || "DVD-R"}`;
  $$("[data-disc-layout-label]").forEach((el) => { if (el.textContent !== cap) el.textContent = cap; });
}
function syncMediaKind() {
  const ctx = cdContext();
  syncMediaLabels();
  document.body.classList.toggle("is-cd-media", !!ctx);
  $$(".tab[data-media]").forEach((tab) => {
    const off = !!ctx && !tab.dataset.media.split(/\s+/).includes("cd");
    tab.classList.toggle("is-unavailable", off);
    if (off) tab.setAttribute("aria-disabled", "true"); else tab.removeAttribute("aria-disabled");
    const sub = tab.querySelector("[data-media-sub]");
    if (sub) sub.hidden = !off;
    const label = tab.querySelector(".tab-label")?.textContent || "";
    tab.title = off ? `${label}: not for CD, ${CD_NO_3D_REASON}` : label;
  });
  $$("[data-media-notice]").forEach((n) => {
    n.classList.toggle("hidden", !ctx);
    const line = n.querySelector("[data-media-notice-line]");
    if (line && ctx) line.textContent = cdNoticeLine(ctx);
  });
  syncMediaButtons();
  if ($("#btn-project-new-label")) $("#btn-project-new-label").textContent = ctx ? "New 2D Art" : "New 3D Hologram";
  // The kind changed (another batch, or a CD went in): the preset menus offer different groups and defaults.
  if (ctx !== mediaCtxLast) {
    const first = mediaCtxLast === "" && !ctx;
    mediaCtxLast = ctx;
    if (!first) {
      $$(".preset-select").forEach((sel) => { delete sel.dataset.userChanged; });
      if (typeof loadPresets === "function" && presetsById.size) loadPresets();
    }
  }
}
$$("[data-goto-tab]").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.gotoTab)));
// Enter in a field must not send a 3D or test-disc build for a CD either (the submit button is already off).
document.addEventListener("submit", (e) => {
  const btn = e.target?.querySelector?.("button[data-media][type=submit]");
  if (btn && btn.disabled && cdContext()) {
    e.preventDefault();
    e.stopImmediatePropagation();
    toast(`${cdWhyShort(cdContext())} 2D Art and Zoetrope take CD.`, "warn");
  }
}, true);

// ── Presets & Samples ──
const sampleCatalog = { models: [], tiltSets: [], art2d: [], zoetrope: [] };
let batchCalibratedPreset = "";
const presetsById = new Map();

function isBdrPresetId(pid) {
  if (!pid) return false;
  const p = presetsById.get(pid);
  if (p && p.media_type) return p.media_type === "bdr";
  const low = String(pid).toLowerCase();
  return low.startsWith("bdr-") || low.includes("bluray") || low.includes("blu-ray") || low.includes("bd-r");
}

// The chips on the closed "BD-R Carriers" drawers: "Default", or the carriers picked.
function syncBdrCarrierChips() {
  $$("[data-bdr-carriers]").forEach((drawer) => {
    const chips = drawer.querySelector(".drawer-chips");
    const picks = [...drawer.querySelectorAll("select")];
    if (!chips || !picks.length) return;
    const changed = picks.some((s) => s.selectedIndex > 0);
    const text = changed ? picks.map((s) => s.options[s.selectedIndex].text.split(/ \(| —/)[0]).join(" · ") : "Default";
    chips.innerHTML = _drawerChipHtml([{ text, active: changed }]);
  });
}
document.addEventListener("change", (e) => {
  if (e.target.closest("[data-bdr-carriers]")) syncBdrCarrierChips();
});

function syncBdrPanels() {
  $$("form").forEach((form) => {
    const sel = form.querySelector('select[name="preset"]');
    if (!sel) return;
    const bdr = isBdrPresetId(sel.value);
    form.querySelectorAll("[data-bdr-panel]").forEach((el) => el.classList.toggle("hidden", !bdr));
    form.querySelectorAll("[data-dvd-panel]").forEach((el) => el.classList.toggle("hidden", bdr));
  });
  // The background of a BD-R is always the dark carrier picked in its panel.
  const holoBdr = isBdrPresetId($("#form-hologram")?.querySelector('select[name="preset"]')?.value || "");
  $("#holo-offmode-field")?.classList.toggle("hidden", holoBdr);
  // Settings that only the DVD builder takes are switched off on BD-R, each with the reason next to it.
  $$("#form-hologram [data-bdr-note]").forEach((note) => note.classList.toggle("hidden", !holoBdr));
  $$("#form-hologram [data-bdr-gone]").forEach((box) => box.classList.toggle("hidden", holoBdr));
  for (const name of ["views", "views_depth"]) {
    const views = $(`#form-hologram [name="${name}"]`);
    if (!views) continue;
    views.max = holoBdr ? "3" : "7";
    const label = views.closest?.("label")?.querySelector(".label-row");
    if (label?.firstChild) label.firstChild.textContent = holoBdr ? "Views (2–3) " : "Views (2–7) ";
    if (holoBdr && Number(views.value) > 3) {
      views.value = "3";
      views.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }
  $$("#form-hologram [data-bdr-off]").forEach((box) => box.querySelectorAll('input:not([type="hidden"]), button').forEach((el) => { el.disabled = holoBdr; }));
  syncGratingPairUI(); // after the line above: it switches the L/R tiles off again for 3 or more views
  syncBdrCarrierChips();
  for (const key of ["balanced", "classic"]) {
    $(`#holo-optics-cards [data-optics="${key}"]`)?.classList.toggle("hidden", holoBdr);
  }
  // Tilt on BD-R has fixed carriers, and only a DVD zoetrope has a choice of engine: hide what is ignored (values are kept).
  const tiltBdr = !!$("#form-tilt") && mediaKindForForm($("#form-tilt")) === "bdr";
  $("#tilt-gratings-field")?.classList.toggle("hidden", tiltBdr);
  $("#tilt-gratings-note")?.classList.toggle("hidden", !tiltBdr);
  const shadingTitle = $("#tilt-shading-title");
  if (shadingTitle) shadingTitle.textContent = tiltBdr ? "Custom Shading" : "Custom Shading & Gratings";
  $("#zoe-engine-field")?.classList.toggle("hidden", !!$("#form-zoetrope") && mediaKindForForm($("#form-zoetrope")) !== "dvd");
  updateTiltDrawerSummaries();
  updateHoloDrawerSummaries();
  syncMediaLabels();
  syncMediaButtons(); // a BD-R preset switches off the DVD-only test builders (the panel says why); a CD switches off more
  syncParallaxUI();
  if (typeof redrawAllOpticalCanvases === "function") {
    redrawAllOpticalCanvases();
  }
}

// Preset label without the redundant trailing "(preset-id)" suffix.
function presetDisplayName(p) {
  const id = String(p?.id || "");
  let n = String(p?.name || id);
  if (id) n = n.split(`(${id})`).join("");
  return n.replace(/\s*\((?:verbatim|dvd|bdr?|cd)[a-z0-9._]*-[a-z0-9._-]*\)\s*$/i, "").trim() || id;
}

async function loadPresets() {
  const res = await send("/api/presets");
  if (!res.ok) return showFailed(res, "Could not load the disc presets. Reload the page to try again.");
  const data = await res.json();
  const presets = data.presets || [];
  presetsById.clear();
  presets.forEach((p) => presetsById.set(p.id, p));
  const activeBatch = data.active_batch || "";
  const defaultPreset = appSettings.default_preset || "dvd-5-120mm";
  // The active batch's calibrated preset wins over the global default on the job tabs.
  batchCalibratedPreset = data.calibrated_preset || "";
  renderPresetBatchNote();
  const workPreset = batchCalibratedPreset || defaultPreset;

  // Upstream "(measured)" Verbatim presets are hidden unless Settings -> "Show all presets" is on,
  // or they are the default / calibrated / currently selected / known-used (43533) preset.
  const showAllPresets = !!appSettings.show_all_presets;
  const inUse = new Set([defaultPreset, workPreset, batchCalibratedPreset]);
  $$(".preset-select").forEach((sel) => { if (sel.value) inUse.add(sel.value); });
  const isHiddenPreset = (p) =>
    !showAllPresets && p.scope === "builtin" && !p.custom && /measured/i.test(p.name || "") &&
    !String(p.id).includes("43533") && !inUse.has(p.id);
  // A preset HoloBurn cannot build with yet (CD) is listed in the table below but is not offered in the menus.
  const visiblePresets = presets.filter((p) => p.usable !== false && !isHiddenPreset(p));
  const isCd = (p) => p.media_type === "cd";
  const batchPresetsAll = visiblePresets.filter((p) => p.scope === "batch" && (p.batch_ids || []).includes(activeBatch));
  const batchPresets = batchPresetsAll.filter((p) => !isCd(p));
  const batchCdPresets = batchPresetsAll.filter(isCd);
  const bdrPresets = visiblePresets.filter((p) => p.scope !== "batch" && !isCd(p) && (p.media_type === "bdr" || isBdrPresetId(p.id)));
  const dvdPresets = visiblePresets.filter((p) => p.scope !== "batch" && !isCd(p) && !(p.media_type === "bdr" || isBdrPresetId(p.id)));
  const cdPresets = visiblePresets.filter((p) => p.scope !== "batch" && isCd(p));
  // Only the 2D pictures (2D Art, Zoetrope) and Mixtape can use a CD preset: the other menus never list one.
  const takesCd = (sel) => !!sel.closest("#form-art2d, #form-zoetrope") || sel.id === "mixtape-preset-select";
  const cdCtx = cdContext();
  const cdCapacity = Number(activeBatchData?.capacity_sectors) || 0;
  const cdFallback = cdCapacity && cdCapacity < CD_SHORT_BELOW_SECTORS ? "cd-74" : "cd-80";
  const cdWork = presetsById.get(batchCalibratedPreset)?.media_type === "cd" ? batchCalibratedPreset : cdFallback;
  const presetOpt = (p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(presetDisplayName(p))}</option>`;

  $$(".preset-select").forEach((sel) => {
    const isSettingsSel = sel.id === "set-default-preset";
    const cdOk = takesCd(sel);
    // 3D Hologram, Tilt and the test discs cannot be built for a CD: their menu offers no DVD or BD-R preset (the form shows why).
    if (cdCtx && !cdOk && !isSettingsSel && sel.id !== "cal-lr-preset") {
      sel.innerHTML = `<option value="">Not for CD (2D pictures only)</option>`;
      sel.value = "";
      sel.disabled = true;
      sel.dataset.cdOff = "1";
      sel.title = `${cdWhyShort(cdCtx)} Why: ${CD_NO_3D_REASON}.`;
      return;
    }
    if (sel.dataset.cdOff) { // back from a CD batch: the menu is live again
      sel.disabled = false;
      sel.removeAttribute("title");
      delete sel.dataset.cdOff;
    }
    const cur = isSettingsSel
      ? defaultPreset
      : (sel.dataset.userChanged === "1" && sel.value ? sel.value : (cdOk && cdCtx ? cdWork : workPreset));
    const lrOnly = sel.id === "cal-lr-preset"; // only a DVD has the L/R test tile: no BD-R (or CD) preset
    const bdrChoices = lrOnly ? [] : bdrPresets;
    const own = cdOk ? [...batchPresets, ...batchCdPresets] : lrOnly ? batchPresets.filter((p) => !(p.media_type === "bdr" || isBdrPresetId(p.id))) : batchPresets;
    const cdGroup = cdOk && cdPresets.length
      ? `<optgroup label="CD-R (1.6 µm · 2D pictures only)">${cdPresets.map(presetOpt).join("")}</optgroup>`
      : "";
    let html = "";
    if (own.length) {
      html += `<optgroup label="Batch [${escapeHtml(activeBatch)}]">` +
        own.map(presetOpt).join("") +
        `</optgroup>`;
    }
    // A default from another batch (or a deleted one) must stay the one shown, not turn into the first option.
    const listed = [own, cdOk ? cdPresets : [], bdrChoices, dvdPresets].some((g) => g.some((p) => p.id === cur));
    if (isSettingsSel && !listed) {
      const p = presetsById.get(cur);
      html += `<option value="${escapeHtml(cur)}">${escapeHtml(p ? presetDisplayName(p) : cur)} (current default)</option>`;
    }
    if (cdCtx) html += cdGroup;
    const onlyCd = cdOk && cdCtx === "batch"; // a CD batch burns CD-R: no DVD or BD-R preset for its pictures
    if (bdrChoices.length && !onlyCd) {
      html += `<optgroup label="Blu-ray BD-R 25GB HTL (0.32 µm · 1-7PP TIR)">` +
        bdrChoices.map(presetOpt).join("") +
        `</optgroup>`;
    }
    if (!onlyCd) html += `<optgroup label="DVD-R (0.74 µm · EFMPlus)">` +
      dvdPresets.map(presetOpt).join("") +
      `</optgroup>`;
    if (!cdCtx) html += cdGroup;
    sel.innerHTML = html;
    if ([...sel.options].some((o) => o.value === cur)) {
      sel.value = cur;
    } else if ([...sel.options].some((o) => o.value === defaultPreset)) {
      sel.value = defaultPreset;
    } else if (lrOnly && [...sel.options].some((o) => o.value === "dvd-5-120mm")) {
      sel.value = "dvd-5-120mm";
    }
  });
  syncBdrPanels();

  const problemBox = $("#preset-problems");
  if (problemBox) {
    const problems = data.problems || [];
    problemBox.hidden = !problems.length;
    const byFile = new Map();
    problems.forEach((q) => byFile.set(q.file, [...(byFile.get(q.file) || []), q]));
    problemBox.innerHTML = problems.length
      ? `Some preset files could not be read. They are not offered in the menus.<ul>` +
        [...byFile].map(([file, rows]) => `<li><code>${escapeHtml(file)}</code> ` +
          `<details><summary>Why</summary>${rows.map((q) => `<div>${escapeHtml(q.id ? `${q.id}: ${q.reason}` : q.reason)}</div>`).join("")}</details>` +
          `<button type="button" class="btn secondary small preset-file-del-btn" data-file="${escapeHtml(file)}">Delete File</button></li>`).join("") +
        `</ul>`
      : "";
    problemBox.querySelectorAll?.(".preset-file-del-btn").forEach((btn) => {
      btn.addEventListener("click", () => deletePreset(btn.dataset.file.replace(/\.json$/i, ""), btn.dataset.file, {
        title: "Delete Preset File?",
        alertHtml: `Delete <code>${escapeHtml(btn.dataset.file)}</code>? Every preset in this file goes with it.`,
        okText: "Delete File",
      }));
    });
  }

  const list = $("#preset-list");
  if (!list) return;
  // The active batch's own first, then the ones made here, then the built-in ones.
  const rank = (p) => (p.scope === "batch" && (p.batch_ids || []).includes(activeBatch) ? 0 : p.custom ? 1 : 2);
  list.innerHTML = [...presets].sort((a, b) => rank(a) - rank(b)).map((p) => {
    const scopeLabel = p.scope === "builtin" ? "Built-in" : p.scope === "shared" ? "Yours · Shared" : `Yours · Batch ${(p.batch_ids || []).join(",")}`;
    const marks = (p.id === batchCalibratedPreset ? ` <span class="badge ok">In use</span>` : "") +
      (p.id === defaultPreset ? ` <span class="badge">Default</span>` : "");
    const mtBadge = p.media_type === "cd"
      ? `<span class="iso-media-badge is-cd">CD-R</span>`
      : (p.media_type === "bdr" || isBdrPresetId(p.id))
      ? `<span class="iso-media-badge is-bdr">BD-R</span>`
      : `<span class="iso-media-badge is-dvd">${escapeHtml(p.media_label || "DVD")}</span>`;
    const actions = p.custom
      ? `<button type="button" class="btn secondary small preset-share-btn" data-id="${escapeHtml(p.id)}" data-scope="${escapeHtml(p.scope)}" data-name="${escapeHtml(p.name)}">${p.scope === "shared" ? `Limit to ${escapeHtml(activeBatch)}` : "Use in All Batches"}</button>` +
        `<button type="button" class="btn secondary small preset-rename-btn" data-id="${escapeHtml(p.id)}" data-name="${escapeHtml(p.name)}">Rename</button>` +
        `<button type="button" class="icon-btn preset-del-btn" data-id="${escapeHtml(p.id)}" data-name="${escapeHtml(p.name)}" title="Delete preset" aria-label="Delete preset"><svg class="ico ico-sm" aria-hidden="true"><use href="#i-x"/></svg></button>`
      : "";
    return `<tr><td>${mtBadge}</td><td>${escapeHtml(p.name)}${marks}<br><code>${escapeHtml(p.id)}</code>${p.note ? `<br><span class="muted small">${escapeHtml(p.note)}</span>` : ""}</td><td class="muted">${escapeHtml(scopeLabel)}</td><td>${actions ? `<span class="btn-row">${actions}</span>` : ""}</td></tr>`;
  }).join("");

  list.querySelectorAll(".preset-share-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const fd = new FormData();
      fd.append("preset_id", btn.dataset.id);
      fd.append("action", btn.dataset.scope === "shared" ? "make_batch" : "make_shared");
      let r = null;
      try { r = await fetch("/api/presets/assign", { method: "POST", body: fd }); } catch (_) {}
      if (!r?.ok) {
        const detail = r ? (await r.json().catch(() => ({}))).detail : "";
        return toast(typeof detail === "string" && detail ? detail : "Could not change the preset", "error");
      }
      toast(btn.dataset.scope === "shared"
        ? `${btn.dataset.name} is now limited to batch ${activeBatch}.`
        : `${btn.dataset.name} is now available in all batches.`, "ok");
      loadPresets();
    });
  });
  list.querySelectorAll(".preset-rename-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const file = btn.dataset.id.startsWith("file:") ? " This renames the whole file, with every preset in it." : "";
      const next = prompt("New preset name:" + file, btn.dataset.name || btn.dataset.id);
      if (!next || !next.trim()) return;
      const fd = new FormData();
      fd.append("preset_id", btn.dataset.id);
      fd.append("new_name", next.trim());
      const r = await send("/api/presets/rename", { method: "POST", body: fd });
      if (!r.ok) return showFailed(r, "Could not rename it. The old name is kept.");
      loadPresets();
    });
  });
  list.querySelectorAll(".preset-del-btn").forEach((btn) => {
    btn.addEventListener("click", () => deletePreset(btn.dataset.id, btn.dataset.name, {
      title: "Delete Custom Preset?",
      alertHtml: `Remove calibrated preset <strong>${escapeHtml(btn.dataset.name || btn.dataset.id)}</strong> (<code>${escapeHtml(btn.dataset.id)}</code>)?`,
      okText: "Delete Preset",
    }));
  });
}

// What deleting a preset file changes: the batches calibrated with it, the default preset, saved projects.
function presetDeleteDetails(id, batches) {
  const stem = (v) => { const s = String(v || ""); return s.startsWith("file:") ? s.split(":")[1] : s; };
  const file = stem(id);
  const shadowed = presetsById.get(file)?.custom === false; // a file named like a built-in: deleting it changes nothing else
  if (shadowed) return "Backup .zip keeps a copy.";
  const lines = (batches || []).filter((b) => b.calibrated && stem(b.calibrated_preset) === file)
    .map((b) => `Batch ${b.id} is calibrated with it and will count as not calibrated.`);
  if (stem(appSettings.default_preset) === file) lines.push("It is your default preset. The default goes back to dvd-5-120mm.");
  if (String(id).startsWith("file:")) lines.push("The file may hold several presets: all of them are deleted.");
  lines.push("Saved projects that use it cannot be rebuilt until you pick another preset. Backup .zip keeps a copy.");
  return lines.join(" ");
}

async function deletePreset(id, name, dialog) {
  let batches = [];
  try {
    const res = await fetch("/api/batches");
    if (res.ok) batches = (await res.json()).batches || [];
  } catch (_) {}
  const ok = await confirmDialog({ ...dialog, details: presetDeleteDetails(id, batches), danger: true });
  if (!ok) return;
  const r = await send(`/api/presets/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!r.ok) return showFailed(r, "The preset was not deleted");
  loadPresets();
}

$$(".preset-select").forEach((sel) => {
  if (sel.id !== "set-default-preset") {
    sel.addEventListener("change", () => {
      sel.dataset.userChanged = "1";
      syncBdrPanels();
      if (sel.form?.id === "form-hologram") clampHoloMoves();
    });
  }
});

// Buttons that open a hidden file field, so the keyboard reaches them.
$$("[data-file-for]").forEach((b) => b.addEventListener("click", () => $(`#${b.dataset.fileFor}`)?.click()));

$("#preset-upload")?.addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await fetch("/api/presets/upload", { method: "POST", body: fd });
    const out = await res.json().catch(() => ({}));
    if (res.ok) {
      await loadPresets();
      const skipped = out.skipped || [];
      if (skipped.length) {
        toast(`${out.summary || "Preset file saved"}. Skipped: ` +
          skipped.map((q) => `${q.id ? q.id + ": " : ""}${q.reason}`).join("; "), "warn", null, true);
      } else {
        toast(out.summary || "Preset file saved.", "ok");
      }
    } else {
      toast(typeof out.detail === "string" ? out.detail : "The preset file could not be uploaded.", "error");
    }
  } catch (err) {
    toast(`The preset file could not be uploaded: ${failReason(err)}`, "error");
  }
  e.target.value = "";
});

// A list that could not be read says so above itself: empty would look like deleted. `on` false takes the line away.
function listFailed(anchorSel, what, on = true) {
  const anchor = $(anchorSel);
  if (!anchor) return;
  const id = `${anchorSel.slice(1)}-failed`;
  document.getElementById(id)?.remove();
  if (on) anchor.insertAdjacentHTML("beforebegin", `<p class="hint" id="${id}" role="status">Could not load ${what}. Reload the page to try again.</p>`);
}
async function loadSamples() {
  try {
    const res = await fetch("/api/samples");
    listFailed("#sample-model-select", "the samples", !res.ok);
    if (!res.ok) return;
    const data = await res.json();
    sampleCatalog.models = data.models || [];
    sampleCatalog.tiltSets = data.tilt_sets || [];
    sampleCatalog.art2d = data.art2d || [];
    sampleCatalog.zoetrope = data.zoetrope || [];
    sampleCatalog.depthSets = data.depth_sets || [];
    sampleCatalog.frameSets = data.frame_sets || [];
    sampleCatalog.sbsSamples = data.sbs_samples || [];
    sampleCatalog.lrSets = data.lr_sets || [];

    const modelSel = $("#sample-model-select");
    if (modelSel) {
      modelSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.models.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
    }

    const depthSel = $("#sample-depth-select");
    if (depthSel) {
      depthSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.depthSets.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)}</option>`).join("");
    }

    const framesSel = $("#sample-frames-select");
    if (framesSel) {
      framesSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.frameSets.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)}</option>`).join("");
    }

    const sbsSel = $("#sample-sbs-select");
    if (sbsSel) {
      sbsSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.sbsSamples.map((s) => `<option value="${escapeHtml(s.file)}">${escapeHtml(s.name)}</option>`).join("");
    }

    const twoSel = $("#sample-two-select");
    if (twoSel) {
      twoSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.lrSets.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)}</option>`).join("");
    }

    const tiltSel = $("#sample-tilt-set");
    if (tiltSel) {
      tiltSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.tiltSets.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)}</option>`).join("");
    }

    const artSel = $("#sample-art2d-select");
    if (artSel) {
      artSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.art2d.map((s) => `<option value="${escapeHtml(s.file)}">${escapeHtml(s.name)}</option>`).join("");
    }

    const zoeSel = $("#sample-zoe-select");
    if (zoeSel) {
      zoeSel.innerHTML = `<option value="">-- none (upload your own) --</option>` +
        sampleCatalog.zoetrope.map((s) => `<option value="${escapeHtml(s.file)}">${escapeHtml(s.name)}</option>`).join("");
    }
  } catch (e) {}
}

// ── Calibration Actions ──
// Which disc type the Calibration card is showing: the kind of disc in the drive, until the owner picks one.
let calMedia = "dvd";
let calMediaPicked = false;

const calDvdText = {}; // the DVD wording of the wizard texts a CD replaces
function syncCalRandomStatus() {
  const s = latestCalStatus || {};
  const el = $("#cal-random-status");
  if (!el) return;
  el.textContent = calMedia === "cd"
    ? (s.random_cd_iso_exists ? `Ready: random-cd.iso (${fmtBytes(s.random_cd_iso_size)})` : "")
    : (s.random_iso_exists ? `Ready: random.iso (${fmtBytes(s.random_iso_size)})` : "");
}

function applyCalMedia() {
  const sel = $("#cal-media");
  if (!sel) return;
  const gr = window._lastDriveInfo?.guardrail;
  // Until the owner picks a disc type: the disc in the drive decides, and with no disc in the drive the active batch does.
  if (!calMediaPicked) {
    if (window._lastDriveInfo && !window._lastDriveInfo.no_disc && gr) calMedia = gr.is_cd ? "cd" : gr.is_bdr ? "bdr" : "dvd";
    else if (activeBatchData) calMedia = activeBatchMedia();
  }
  sel.value = calMedia;
  syncCalRandomStatus();
  const bdr = calMedia === "bdr";
  $("#cal-bdr-body")?.classList.toggle("hidden", !bdr);
  const cd = calMedia === "cd";
  if ($("#cal-wizard-title")) $("#cal-wizard-title").textContent = `Spindle Calibration (${bdr ? "BD-R" : cd ? "CD-R" : "DVD-R"})`;
  $("#cal-lr-section")?.classList.toggle("hidden", calMedia !== "dvd"); // only a DVD has the L/R test tile
  const setTxt = (sel, t) => { const el = $(sel); if (el) el.textContent = t; };
  setTxt("#cal-step-card-1 .hint", cd ? "Creates a random-data ISO the size of the blank CD (its ATIP capacity less 246 sectors the disc needs to close, about 700 MB) for timing measurement. Insert a blank CD-R from the batch and press Refresh first." : "Creates a ~4.5 GB random-data ISO for timing measurement.");
  setTxt("#cal-step-card-2 .hint", cd ? "Insert a blank CD-R from the spindle and burn random-cd.iso with xorriso. HoloBurn uses the lowest speed your drive offers for CD (the list is the drive's)." : "Insert a blank DVD-R from this spindle and burn random.iso (2x recommended).");
  // The DVD wording (track pitch of a batch, 22 ladder levels, free sectors) is kept as written; a CD says only what is true for it.
  calDvdText.intro ??= $("#cal-intro-hint")?.innerHTML;
  calDvdText.geo ??= $("#cal-geo-hint")?.textContent;
  calDvdText.export ??= $("#cal-export-hint")?.innerHTML;
  calDvdText.label ??= $("#cal-sectors-label")?.textContent;
  calDvdText.ph ??= $("#cal-sectors")?.placeholder;
  if ($("#cal-intro-hint")) $("#cal-intro-hint").innerHTML = cd
    ? `Every CD-R batch has a slightly different spiral track pitch. Burn <strong>one</strong> sacrificial random-data CD from your spindle, let HoloBurn time how your drive reads it, and save it as a HoloBurn preset.`
    : calDvdText.intro;
  setTxt("#cal-geo-hint", cd ? "Measures how the track of the calibration CD is wound. Keep the disc in." : calDvdText.geo);
  if ($("#cal-export-hint")) $("#cal-export-hint").innerHTML = cd
    ? `Optionally insert a <em>blank</em> CD-R from the same spindle and press <strong>Refresh</strong> in Optical Drive at the top to read its capacity (ATIP), then save it as a HoloBurn preset.`
    : calDvdText.export;
  setTxt("#cal-sectors-label", cd ? "Blank Capacity, sectors (optional)" : calDvdText.label);
  if ($("#cal-sectors")) $("#cal-sectors").placeholder = cd ? "e.g. 359846" : calDvdText.ph;
  $("#cal-quadratic")?.closest(".check-help-group")?.classList.toggle("hidden", cd);
  setTxt("#btn-cal-random", cd ? "Generate random-cd.iso" : "Generate random.iso");
  setTxt("#btn-cal-burn", cd ? " Burn random-cd.iso" : " Burn random.iso");
  syncCalSpeeds();
  syncCalReadSpeeds(cd);
  renderBdrCalResult();
}

// The read speeds of Step 3 and 4 are saved settings with DVD values (e.g. 5540 kB/s). A CD has its own, kept apart: blank by
// default (disc-probe reads a CD at 8x = 1411 kB/s), never saved, and the DVD value comes back when the kind is not CD.
const calCdReadSpeed = {};
function syncCalReadSpeeds(cd) {
  for (const sel of ["#cal-timing-speed", "#cal-geo-speed"]) {
    const el = $(sel);
    if (!el) continue;
    if (el.dataset.ph === undefined) el.dataset.ph = el.placeholder;
    const onCd = el.dataset.cd === "1";
    if (cd && !onCd) {
      el.dataset.dvd = el.value;
      el.value = calCdReadSpeed[sel] || "";
      el.placeholder = "Optional, default 8x (CD)";
      el.dataset.cd = "1";
    } else if (!cd && onCd) {
      calCdReadSpeed[sel] = el.value;
      el.value = el.dataset.dvd ?? "";
      el.placeholder = el.dataset.ph;
      el.dataset.cd = "";
    }
  }
}

function renderBdrCalResult() {
  const box = $("#cal-bdr-result");
  if (!box) return;
  const r = latestCalStatus?.bdr_last;
  if (!r) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  const q = r.quality || {};
  if (r.ok) {
    const span = Array.isArray(q.spanMm) ? `${q.spanMm[0].toFixed(0)}-${q.spanMm[1].toFixed(0)} mm` : "";
    box.innerHTML = `<strong>Last measurement: saved</strong> as preset <code>${escapeHtml(r.preset_id)}</code>.` +
      `<br>${escapeHtml(r.note || "")}` +
      (span ? `<br>Measured over ${escapeHtml(span)}.` : "") +
      (activeBatchData?.id ? `<br>Batch ${escapeHtml(activeBatchData.id)} now builds with this preset. Nothing else to do.` : "");
  } else {
    box.innerHTML = `<strong>Last measurement: not usable.</strong> ${escapeHtml(r.message || "")}`;
  }
}

$("#cal-media")?.addEventListener("change", (e) => {
  calMedia = e.target.value === "bdr" ? "bdr" : e.target.value === "cd" ? "cd" : "dvd";
  calMediaPicked = true;
  updateCalibrationWizardUI();
});

$("#btn-cal-bdr")?.addEventListener("click", async () => {
  const fd = new FormData();
  fd.append("media", "bdr");
  fd.append("speed", $("#cal-bdr-speed").value);
  await startCalStep("b3", () => send("/api/calibrate/geo", { method: "POST", body: fd }), "Could not start the measurement.");
});

// The calibration step job this page started (or found running): its card says how it goes.
let calRun = null; // { step: "1".."5" | "b1".."b3", media, id, status, error, finished }
let calRedoBase = null; // after "Redo Calibration", only runs and log entries that are new since then count
const CAL_STEP_NAMES = ["Make Image", "Burn Disc", "Check Timing", "Measure Disc", "Save Preset"];
const CAL_BD_STEP_NAMES = ["Make the BD Image", "Burn It", "Measure This BD-R"];
const CAL_STEP_STATUS = { 1: "#cal-random-status", 2: "#cal-burn-status", 3: "#cal-timing-status", 4: "#cal-geo-status", 5: "#cal-export-status", b1: "#cal-bd-random-status", b2: "#cal-bd-burn-status", b3: "#cal-bdr-status" };
const CAL_ISO_NAMES = { dvd: "random.iso", cd: "random-cd.iso", bdr: "random-bd.iso" };

const calBusy = () => !!calRun && (calRun.status === "queued" || calRun.status === "running");

function calWhen(ts) {
  return ts ? ` ${new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : "";
}

// The runs that count for the steps: this batch, this disc type, not failed or cancelled.
function calRunsFor(runs) {
  const id = activeBatchData?.id;
  return (runs || []).filter((r) => id && r.batch_id === id && r.media === calMedia && !["failed", "cancelled"].includes(r.status)
    && !(calRedoOpen && calRedoBase?.has(r.name)));
}

function calBurnEntries() {
  return (activeBatchData?.history || []).filter((h) => !["void", "bad"].includes(h.outcome)
    && (h.iso_name === CAL_ISO_NAMES[calMedia] || (h.outcome === "calibration" && !h.iso_name && calMedia === activeBatchMedia()))
    && !(calRedoOpen && calRedoBase?.has(h.id)));
}

// One status line: what this page's job is doing on that step, else what is already done.
function setCalStatus(step, idleText, idleClass = "") {
  const el = $(CAL_STEP_STATUS[step]);
  if (!el) return;
  let text = idleText;
  let cls = idleClass;
  if (calRun && calRun.step === step && calRun.media === calMedia) {
    if (calBusy()) { text = "Running… progress is in the console below"; cls = "muted"; }
    else if (calRun.status === "failed") { text = `Failed: ${String(calRun.error || "no reason given").replace(/[.\s]+$/, "")}. Try again.`; cls = "bad"; }
    else if (calRun.status === "cancelled") { text = "Cancelled. Try again."; cls = "muted"; }
  }
  el.textContent = text;
  el.classList.toggle("muted", cls === "muted");
  el.classList.toggle("bad", cls === "bad");
}

function setCalPrimary(sel, on, cls = "primary") {
  $(sel)?.classList.toggle(cls, on);
}

function updateCalibrationWizardUI() {
  applyCalMedia();
  const s = latestCalStatus || {};
  const b = activeBatchData;
  const batchMedia = activeBatchMedia();
  const isCal = !!(b && b.calibrated) && calMedia === batchMedia;
  const banner = $("#cal-done-banner");
  const body = $("#cal-wizard-body");
  const redoBtn = $("#btn-cal-redo");
  if (banner) {
    banner.classList.toggle("hidden", !isCal);
    if (isCal) {
      if ($("#cal-done-batch")) $("#cal-done-batch").textContent = `[${b.id}] ${b.name}`;
      if ($("#cal-done-preset")) $("#cal-done-preset").textContent = b.calibrated_preset || "custom preset";
    }
  }
  const other = $("#cal-other-media");
  if (other) {
    const show = !!(b && b.calibrated) && !isCal;
    other.classList.toggle("hidden", !show);
    const label = { dvd: "DVD-R", bdr: "BD-R", cd: "CD-R" };
    if (show) other.textContent = `Batch ${b.id} is a ${label[batchMedia]} batch. To calibrate a ${label[calMedia]} spindle, create or select its batch first.`;
  }
  const gated = calibrationGated() && !(isCal && !calRedoOpen);
  $("#cal-gate")?.classList.toggle("hidden", !gated);
  if (gated) $("#cal-bdr-body")?.classList.add("hidden"); // applyCalMedia showed it for BD-R
  if (body) body.classList.toggle("hidden", gated || calMedia === "bdr" || (isCal && !calRedoOpen));
  if (redoBtn) redoBtn.classList.toggle("hidden", !isCal || calMedia === "bdr");
  if (redoBtn) redoBtn.textContent = calRedoOpen ? "Hide Wizard" : "Redo Calibration";
  if ($("#cal-wizard-badge")) {
    $("#cal-wizard-badge").textContent = isCal ? "Calibrated ✓" : "Once per spindle";
    $("#cal-wizard-badge").classList.toggle("ok", isCal);
  }

  const burns = calBurnEntries();
  const burnedAt = burns.length ? burns[burns.length - 1].ts : 0;
  if (calMedia === "bdr") return updateCalBdSteps(s, isCal, burns, burnedAt);

  const hasRandom = calMedia === "cd" ? !!s.random_cd_iso_exists : !!s.random_iso_exists;
  const timing = calRunsFor(s.timing_runs);
  const geo = calRunsFor(s.geo_runs);
  const hasBurn = !!(timing.length || geo.length || burns.length);
  const doneFlags = [hasRandom, hasBurn, !!timing.length, !!geo.length, isCal && !calRedoOpen];
  let firstPending = doneFlags.findIndex((x) => !x);
  if (firstPending === -1) firstPending = 5;

  $$("#cal-stepper .wiz-step").forEach((el, idx) => {
    el.classList.toggle("done", !!doneFlags[idx]);
    el.classList.toggle("active", idx === firstPending);
    const numEl = el.querySelector(".wiz-num");
    if (numEl) numEl.textContent = doneFlags[idx] ? "✓" : String(idx + 1);
  });
  doneFlags.forEach((done, idx) => {
    $(`#cal-step-card-${idx + 1}`)?.classList.toggle("step-done", !!done);
  });

  const next = firstPending < 5 ? ` Next: step ${firstPending + 1}, ${CAL_STEP_NAMES[firstPending]}.` : "";
  const done = (ts) => `Done${calWhen(ts)}.${next}`;
  syncCalRandomStatus();
  const ready = $("#cal-random-status")?.textContent || "";
  setCalStatus("1", calRun?.step === "1" && calRun.status === "done" && hasRandom ? done(calRun.finished) : ready);
  if (!hasRandom) setCalStatus("2", `Make ${CAL_ISO_NAMES[calMedia]} in step 1 first.`, "muted");
  else setCalStatus("2", hasBurn ? done(burnedAt) : "");
  setCalStatus("3", timing.length ? done(timing[0].mtime) : "");
  setCalStatus("4", geo.length ? done(geo[0].mtime) : "");
  setCalStatus("5", doneFlags[4] ? `Done. Batch ${b.id} builds with this preset.` : "");

  ["#btn-cal-random", "#btn-cal-burn", "#btn-cal-timing", "#btn-cal-geo"].forEach((sel, idx) => setCalPrimary(sel, idx === firstPending));
  setCalPrimary("#btn-cal-export", firstPending === 4, "accent");
  ["#btn-cal-random", "#btn-cal-timing", "#btn-cal-geo", "#btn-cal-export"].forEach((sel) => $(sel)?.toggleAttribute("disabled", calBusy()));
  $("#btn-cal-burn")?.toggleAttribute("disabled", calBusy() || !hasRandom);
}

function updateCalBdSteps(s, isCal, burns, burnedAt) {
  const geo = calRunsFor(s.geo_runs);
  const hasImage = !!s.random_bd_iso_exists;
  const measured = isCal || geo.some((r) => r.status === "done");
  const doneFlags = [hasImage, !!(burns.length || geo.length), measured];
  const firstPending = measured ? 3 : doneFlags.findIndex((x) => !x);
  doneFlags.forEach((done, idx) => $(`#cal-bd-card-${idx + 1}`)?.classList.toggle("step-done", !!done));
  const next = firstPending < 3 ? ` Next: step ${firstPending + 1}, ${CAL_BD_STEP_NAMES[firstPending]}.` : "";
  const done = (ts) => `Done${calWhen(ts)}.${next}`;
  setCalStatus("b1", hasImage ? `Ready: random-bd.iso (${fmtBytes(s.random_bd_iso_size)})` : "");
  if (!hasImage) setCalStatus("b2", "Make the image in step 1 first.", "muted");
  else setCalStatus("b2", doneFlags[1] ? done(burnedAt) : "");
  setCalStatus("b3", measured ? done(geo[0]?.mtime) : "");
  ["#btn-cal-bd-random", "#btn-cal-bd-burn", "#btn-cal-bdr"].forEach((sel, idx) => setCalPrimary(sel, idx === firstPending));
  $("#btn-cal-bd-random")?.toggleAttribute("disabled", calBusy());
  $("#btn-cal-bd-burn")?.toggleAttribute("disabled", calBusy() || !hasImage);
  $("#btn-cal-bdr")?.toggleAttribute("disabled", calBusy());
}

// The step a job belongs to ("" for any other job), and its disc type.
function calStepOfJob(j) {
  const iso = String(j?.meta?.iso || "");
  const bd = j?.meta?.media === "bdr" || iso === "random-bd.iso";
  const media = bd ? "bdr" : j?.meta?.media === "cd" || iso === "random-cd.iso" ? "cd" : "dvd";
  let step = "";
  if (j?.kind === "calibrate-random") step = bd ? "b1" : "1";
  else if (j?.kind === "burn" && Object.values(CAL_ISO_NAMES).includes(iso)) step = bd ? "b2" : "2";
  else if (j?.kind === "calibrate-timing") step = "3";
  else if (j?.kind === "calibrate-geo") step = bd ? "b3" : "4";
  else if (j?.kind === "calibrate-export") step = "5";
  return { step, media };
}

function calJobError(job) {
  const lines = (job.logs || []).filter((l) => String(l).trim());
  const line = [...lines].reverse().find((l) => /^\[(error|failed)\]/.test(l)) || lines[lines.length - 1] || "";
  return String(line).replace(/^\[(error|failed)\]\s*/, "");
}

// Follow the step's job on its own, so the card is right even when the console shows another job.
async function followCalJob(run) {
  for (;;) {
    await new Promise((res) => setTimeout(res, 2000));
    if (calRun !== run) return;
    let job = null;
    try {
      const res = await fetch(`/api/jobs/${run.id}`);
      if (res.status === 404) job = { status: "failed", over: true, logs: ["HoloBurn lost this job (it may have restarted)"] };
      else if (res.ok) job = await res.json();
    } catch (_) {} // a network blip: ask again
    if (calRun !== run) return;
    if (!job) continue;
    const over = jobOver(job);
    run.status = over ? job.status : job.status === "queued" ? "queued" : "running";
    if (over) {
      run.finished = job.finished_at;
      run.error = run.status === "failed" ? calJobError(job) : "";
      await loadBatch();
      return loadCalStatus();
    }
    updateCalibrationWizardUI();
  }
}

function trackCalJob(run, job) {
  run.id = job.id;
  run.status = job.status === "queued" ? "queued" : "running";
  updateCalibrationWizardUI();
  followCalJob(run);
}

// Start a step: its buttons are off at once, and a refusal is said on the card and in a toast.
async function startCalStep(step, post, fallback) {
  if (calBusy()) return;
  const run = { step, media: calMedia, status: "queued" };
  calRun = run;
  updateCalibrationWizardUI();
  const res = await post();
  if (!res.ok) {
    run.status = "failed";
    run.error = (await showFailed(res, fallback)) || "Your session ended. Log in again, then start this step again.";
    return updateCalibrationWizardUI();
  }
  const data = await res.json();
  trackCalJob(run, data);
  attachJob(data.id, data.title);
}

// After a reload: a step that is still waiting or running is shown on its card again.
async function restoreCalRun() {
  if (calRun) return;
  try {
    const res = await fetch("/api/jobs");
    if (!res.ok) return;
    const job = ((await res.json()).jobs || []).find((j) => ["queued", "running"].includes(j.status) && calStepOfJob(j).step);
    if (job && !calRun) {
      calRun = { ...calStepOfJob(job) };
      trackCalJob(calRun, job);
    }
  } catch (_) {}
}

$("#btn-cal-redo")?.addEventListener("click", () => {
  calRedoOpen = !calRedoOpen;
  calRedoBase = calRedoOpen ? new Set([...(latestCalStatus?.timing_runs || []), ...(latestCalStatus?.geo_runs || [])].map((r) => r.name)
    .concat((activeBatchData?.history || []).map((h) => h.id))) : null;
  updateCalibrationWizardUI();
});

async function loadCalStatus() {
  const res = await send("/api/calibrate/status");
  if (!res.ok) return showFailed(res, "Could not load the calibration steps. Reload the page to try again.");
  const s = await res.json();
  latestCalStatus = s;
  updateCalibrationWizardUI();
  renderCalLrSection();
  restoreCalRun();
}

$("#btn-cal-random")?.addEventListener("click", async () => {
  const calCd = calMedia === "cd";
  if (calCd ? latestCalStatus?.random_cd_iso_exists : latestCalStatus?.random_iso_exists) {
    const isoName = calCd ? "random-cd.iso" : "random.iso";
    const ok = await confirmDialog({
      title: `Regenerate ${isoName}?`,
      alertHtml: `An existing <code>${isoName}</code> (${fmtBytes(calCd ? latestCalStatus.random_cd_iso_size : latestCalStatus.random_iso_size)}) is already ready on disk.`,
      details: calCd
        ? "Regenerating overwrites the ~700 MB calibration image and takes a moment. You can reuse the existing random-cd.iso across CD spindles."
        : "Regenerating overwrites the ~4.5 GB calibration image and takes a minute. You can reuse the existing random.iso across spindles.",
      okText: `Regenerate ${isoName}`,
      danger: false,
    });
    if (!ok) return;
  }
  const rfd = new FormData();
  if (calCd) rfd.append("media", "cd");
  await startCalStep("1", () => send("/api/calibrate/random", { method: "POST", body: rfd }), "Could not generate the calibration image.");
});

$("#btn-cal-bd-random")?.addEventListener("click", async () => {
  if (latestCalStatus?.random_bd_iso_exists) {
    const ok = await confirmDialog({
      title: "Regenerate random-bd.iso?",
      alertHtml: `An existing <code>random-bd.iso</code> (${fmtBytes(latestCalStatus.random_bd_iso_size)}) is already ready on disk.`,
      details: "It is the same for every BD spindle, so you can burn the existing one. Regenerating rewrites about 24 GB.",
      okText: "Regenerate random-bd.iso",
      danger: false,
    });
    if (!ok) return;
  }
  const rfd = new FormData();
  rfd.append("media", "bdr");
  await startCalStep("b1", () => send("/api/calibrate/random", { method: "POST", body: rfd }), "Could not generate the BD calibration image.");
});

$("#btn-cal-bd-burn")?.addEventListener("click", async () => {
  const burn = await confirmBurn({
    title: "Burn BD Calibration Disc?",
    alertHtml: `Burn <code>random-bd.iso</code> onto the blank BD in ${driveDeviceHtml()} at <strong>2x</strong>?`,
    details: "A BD-R is used up by it; a BD-RE can be erased and reused later. Measure it right after the burn (Measure this BD-R).",
    okText: "Burn at 2x",
    danger: true,
  }, { item_id: "__calibration_random_bd__", speed: "2", engine: "auto", eject_after: "true" });
  if (!burn) return;
  await startCalStep("b2", () => burn.res, "Make random-bd.iso first.");
});

$("#btn-cal-burn")?.addEventListener("click", async () => {
  const cdBurn = calMedia === "cd";
  syncCalSpeeds();
  const pickedSpeed = $("#cal-burn-speed").value || "2";
  const lowestOnly = cdBurn && !driveCdSpeeds().length; // no CD read yet: the server uses the drive's lowest CD speed
  const speed = cdBurn ? String(effectiveCdSpeed(pickedSpeed)) : pickedSpeed;
  const speedText = lowestOnly ? "the drive's lowest CD speed" : `${speed}x`;
  const burn = await confirmBurn({
    title: "Burn Calibration Disc?",
    alertHtml: `Burn <code>${cdBurn ? "random-cd.iso" : "random.iso"}</code> onto the blank <span style="white-space:nowrap">${cdBurn ? "CD-R" : "DVD-R"}</span> in ${driveDeviceHtml()} at <strong>${escapeHtml(speedText)}</strong> via <code>${cdBurn ? "xorriso" : "growisofs"}</code>?`,
    details: `Burning a physical ${cdBurn ? "CD-R" : "DVD-R"} is permanent and irreversible. Ensure a blank disc from your active spindle is loaded.`,
    okText: lowestOnly ? "Burn at the lowest speed" : `Burn at ${speed}x`,
    danger: true,
  }, { item_id: cdBurn ? "__calibration_random_cd__" : "__calibration_random__", speed, engine: "auto", eject_after: "true" });
  if (!burn) return;
  await startCalStep("2", () => burn.res, "Make random.iso in step 1 first.");
});

$("#btn-cal-timing")?.addEventListener("click", async () => {
  const fd = new FormData();
  fd.append("speed", $("#cal-timing-speed").value || "default"); // left empty: not the saved Settings speed
  if (calMedia === "cd") fd.append("media", "cd");
  await startCalStep("3", () => send("/api/calibrate/timing", { method: "POST", body: fd }), "Could not start the measurement.");
});

$("#btn-cal-geo")?.addEventListener("click", async () => {
  const fd = new FormData();
  fd.append("speed", $("#cal-geo-speed").value || "default"); // left empty: not the saved Settings speed
  if (calMedia === "cd") fd.append("media", "cd");
  await startCalStep("4", () => send("/api/calibrate/geo", { method: "POST", body: fd }), "Could not start the measurement.");
});

$("#btn-cal-export")?.addEventListener("click", async () => {
  const fd = new FormData();
  fd.append("preset_name", $("#cal-preset-name").value || " "); // a space: empty, not the saved Settings name
  if ($("#cal-sectors").value) fd.append("sectors", $("#cal-sectors").value);
  fd.append("quadratic", $("#cal-quadratic").checked && calMedia !== "cd" ? "true" : "false");
  fd.append("media", calMedia); // left out, the server would take a CD in the drive or a CD batch over the menu
  await startCalStep("5", () => send("/api/calibrate/export", { method: "POST", body: fd }), "Could not save the preset.");
});

// ── Duplicate Project Name Prevention ──
let knownOutputSlugs = new Set();

function slugifyProjectName(text) {
  return String(text || "")
    .trim()
    .replace(/[^a-zA-Z0-9._-]+/g, "-")
    .replace(/^[-._]+|[-._]+$/g, "")
    .slice(0, 64)
    .toLowerCase();
}

function suggestUniqueProjectName(rawName) {
  const clean = String(rawName || "disc").trim() || "disc";
  const base = clean.replace(/-\d+$/, "") || clean;
  // a slug is cut to 64 characters: cut the base first, so the number is never cut off (it would loop for ever)
  const named = (n) => `${base.slice(0, 64 - `-${n}`.length)}-${n}`;
  let n = 2;
  while (knownOutputSlugs.has(slugifyProjectName(named(n)))) {
    n += 1;
  }
  return named(n);
}

function refreshDuplicateNameWarnings() {
  ["#form-hologram", "#form-tilt", "#form-art2d", "#form-difftest", "#form-tracktest", "#form-dirtest", "#form-zoetrope", "#form-test-patches"].forEach((sel) => {
    const input = $(`${sel} input[name="name"]`);
    if (!input) return;
    const slug = slugifyProjectName(input.value);
    const isDup = !!slug && knownOutputSlugs.has(slug);
    input.classList.toggle("input-dup-warn", isDup);
    const labelRow = input.parentElement?.querySelector(".label-row");
    const host = labelRow || input.parentElement;
    let hint = host?.querySelector(".dup-name-hint") || input.parentElement?.querySelector(".dup-name-hint");
    if (isDup) {
      const suggestion = suggestUniqueProjectName(input.value);
      if (!hint) {
        hint = document.createElement("button");
        hint.type = "button";
        hint.className = "dup-name-hint";
        hint.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          input.value = hint.dataset.suggestion || suggestion;
          input.dispatchEvent(new Event("input", { bubbles: true }));
          refreshDuplicateNameWarnings();
        });
        host?.appendChild(hint);
      }
      hint.dataset.suggestion = suggestion;
      hint.title = `Name "${input.value.trim()}" already exists — click to use "${suggestion}"`;
      hint.textContent = `Taken · Use ${suggestion}`;
    } else if (hint) {
      hint.remove();
    }
  });
}

async function ensureUniqueProjectName(form) {
  const input = form?.querySelector('input[name="name"]');
  if (!input) return true;
  const current = (input.value || "").trim();
  const slug = slugifyProjectName(current);
  if (!slug || !knownOutputSlugs.has(slug)) return true;

  const suggestion = suggestUniqueProjectName(current);
  const useSuggested = await confirmDialog({
    title: "Duplicate Project Name",
    alertHtml: `An ISO named <code>${escapeHtml(current)}</code> already exists in <strong>ISOs &amp; Burn</strong>.`,
    details: `To avoid duplicate project names, use "${suggestion}" instead or cancel to enter a custom name.`,
    okText: `Use "${suggestion}"`,
    danger: false,
  });
  if (!useSuggested) {
    input.focus();
    input.select();
    return false;
  }
  input.value = suggestion;
  refreshDuplicateNameWarnings();
  return true;
}

["#form-hologram", "#form-tilt", "#form-art2d", "#form-difftest", "#form-tracktest", "#form-dirtest", "#form-zoetrope", "#form-test-patches"].forEach((sel) => {
  $(`${sel} input[name="name"]`)?.addEventListener("input", refreshDuplicateNameWarnings);
});

// ── Inspector section index (generator screens): jump to a section, mark the one in view ──
(function initInspectorIndex() {
  $$(".insp").forEach((insp) => {
    const body = insp.querySelector(".insp-body");
    const nav = insp.querySelector(".insp-idx");
    const btns = [...insp.querySelectorAll(".insp-idx [data-jump]")];
    if (!body || !nav || !btns.length) return;
    const secs = btns.map((b) => document.getElementById(b.dataset.jump));
    let lockUntil = 0; // after a click, keep the clicked entry marked while the scroll settles
    const mark = (idx) => btns.forEach((b, i) => {
      b.classList.toggle("on", i === idx);
      if (i === idx) b.setAttribute("aria-current", "true");
      else b.removeAttribute("aria-current");
    });
    const sync = () => {
      if (Date.now() < lockUntil || !insp.offsetParent) return;
      // The body scrolls on its own on wide windows; when stacked, the page scrolls under the sticky index.
      const own = getComputedStyle(body).overflowY !== "visible";
      const edge = own ? body.getBoundingClientRect().top : nav.getBoundingClientRect().bottom;
      let cur = 0;
      secs.forEach((s, i) => { if (s && s.getBoundingClientRect().top - edge <= 24) cur = i; });
      if (own && body.scrollTop > 0 && body.scrollTop + body.clientHeight >= body.scrollHeight - 2) cur = secs.length - 1;
      mark(cur);
    };
    btns.forEach((b, i) => b.addEventListener("click", () => {
      const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      lockUntil = Date.now() + (reduce ? 100 : 800);
      mark(i);
      const sec = secs[i];
      if (!sec) return;
      const behavior = reduce ? "auto" : "smooth";
      if (getComputedStyle(body).overflowY !== "visible") {
        body.scrollTo({ top: body.scrollTop + sec.getBoundingClientRect().top - body.getBoundingClientRect().top, behavior });
      } else {
        sec.scrollIntoView({ block: "start", behavior });
      }
    }));
    body.addEventListener("scroll", sync, { passive: true });
    window.addEventListener("scroll", sync, { passive: true });
    mark(0);
  });
})();

// ── Generator Forms ──
// The server's Mixtape bar turns itself off when the disc has no room for it. Ask before building without the files.
async function confirmWithoutMixtape(key) {
  window.syncGeneratorMixtapeBars?.();
  const why = window.mixtapeDroppedReason?.(key);
  if (!why) return true;
  return confirmDialog({ title: "Build Without Mixtape?", alertHtml: escapeHtml(why), okText: "Build Without Mixtape" });
}
// Generate with nothing picked: say so here, at the Pick button, before anything is asked or sent.
function hasSource(form, section) {
  const fd = new FormData(form);
  addProjectCarry(form.id.replace("form-", ""), fd);
  if ([...fd.keys()].some((k) => /library|^sample/.test(k) && fd.get(k))) return true;
  toast(form.id === "form-hologram" ? "Pick a 3D source first." : "Pick an animation first.", "warn");
  $(section)?.scrollIntoView({ behavior: "smooth", block: "start" });
  $(`${section} .btn-pick-lib`)?.focus({ preventScroll: true });
  return false;
}
$("#form-hologram")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!hasSource(e.target, "#holo-sec-source") || !(await confirmWithoutMixtape("form-hologram"))) return;
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  fd.set("project_id", projectsState.activeProjectId || ""); // the saved project these settings came from, if any
  if (fd.get("mode") === "depth") {
    fd.set("views", fd.get("views_depth") || "3");
  }
  addProjectCarry("hologram", fd);
  // Always sent: an unticked box is left out of a form, and the server would then take the asset's own flag.
  fd.set("invert_depth", fd.has("invert_depth") ? "true" : "false");
  const addTest = !!$("#holo-add-test")?.checked;
  fd.set("no_test", addTest ? "false" : "true");
  const res = await postBuild("/api/generate/hologram", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});

$("#form-tilt")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!(await confirmWithoutMixtape("form-tilt"))) return;
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  fd.set("project_id", projectsState.activeProjectId || ""); // the saved project these settings came from, if any
  if (!fd.get("threshold")) fd.delete("threshold");
  addProjectCarry("tilt", fd);
  const res = await postBuild("/api/generate/tilt", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});

$("#form-art2d")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  fd.set("project_id", projectsState.activeProjectId || ""); // the saved project these settings came from, if any
  const res = await postBuild("/api/generate/art2d", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});

$("#form-difftest")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  const res = await postBuild("/api/generate/diffraction-test", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});

$("#form-tracktest")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  fd.set("pattern", "track-alignment");
  const res = await postBuild("/api/generate/diffraction-test", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});

$("#form-dirtest")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  fd.set("pattern", "direction-test");
  const res = await postBuild("/api/generate/diffraction-test", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});

$("#form-test-patches")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  fd.set("mode", "test-patches");
  fd.set("no_test", "true");
  const res = await postBuild("/api/generate/hologram", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});

const TEST_PRESET_NAMES = { "close-macro": "test-close-macro-25cm", "classic-vs-ladder": "test-classic-vs-ladder", "far-gallery": "test-gallery-60cm" };
$$("#form-test-patches [data-test-preset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const nameIn = $("#test-patches-name");
    const distIn = $("#test-patches-distance");
    // A name the user typed stays; only an empty one or another preset's name is replaced.
    const own = nameIn?.value.trim();
    if (nameIn && (!own || Object.values(TEST_PRESET_NAMES).includes(own))) nameIn.value = TEST_PRESET_NAMES[btn.dataset.testPreset];
    if (distIn) { distIn.value = btn.dataset.dist; distIn.dispatchEvent(new Event("input", { bubbles: true })); }
    syncTestPresetCards();
    refreshDuplicateNameWarnings();
  });
});
function syncTestPresetCards() {
  const d = String($("#test-patches-distance")?.value || "");
  $$("#test-quick-presets .choice-card").forEach((b) => {
    const on = b.dataset.dist === d;
    b.classList.toggle("active", on);
    b.setAttribute("aria-checked", on ? "true" : "false");
  });
}
$("#test-patches-distance")?.addEventListener("input", syncTestPresetCards);
syncTestPresetCards();

// ── Outputs & Burn ──
// items: last /api/outputs list; targetId: radio-selected burn target; openId: expanded row.
var outState = { items: [], targetId: null, openId: null };
// The laser-off test burn exists only in the mock drive (GET /api/settings says mock: true). The real app never offers it.
function mockMode() { return !!appSettings?.mock; }
function testBurnOn() {
  if (!mockMode()) return false;
  return $("#burn-dummy") ? $("#burn-dummy").checked : !!appSettings.burn_dummy;
}
function syncTestBurnUI() {
  const group = $("#burn-dummy")?.closest(".check-help-group");
  if (group) group.classList.toggle("hidden", !mockMode());
}
function pickedBurnEngine() { return $("#burn-engine")?.value || appSettings.burn_engine || "auto"; }
// The program a burn of this kind of disc will really use: the same rule as pick_burn_engine on the server.
function burnEngineFor(media, audio = false) {
  if (audio) return "cdrdao"; // music tracks before the picture: xorriso cannot write them
  if (media === "cd") return "xorriso";
  const picked = pickedBurnEngine();
  if (picked !== "auto") return picked;
  return media === "bdr" && !window._lastDriveInfo?.guardrail?.is_rewritable ? "xorriso" : "growisofs";
}
// The Active Burn Config lines. A CD is always written by xorriso at a speed the drive lists for CD, whatever the DVD engine
// and speed menus say, so the summary shows what a burn of the picked disc image (or the CD in the drive) will really use.
function renderActiveBurnDl() {
  const el = $("#active-burn-summary");
  if (!el) return;
  const target = outState.items.find((x) => x.id === outState.targetId && x.iso_name);
  const cd = (target ? outIsCd(target) : false) || driveDiscIsCd();
  const engine = burnEngineFor(cd ? "cd" : target?.media_type || window._lastDriveInfo?.guardrail?.format, !!target?.audio_cd);
  const picked = $("#burn-speed")?.value || appSettings.burn_speed || "2";
  const speed = cd ? effectiveCdSpeed(picked) : picked;
  const dummy = testBurnOn();
  const eject = $("#burn-eject") ? $("#burn-eject").checked : !!appSettings.burn_eject;

  el.innerHTML = `
    <dt>Burner engine</dt><dd><code>${escapeHtml(engine)}</code></dd>
    <dt>Write speed</dt><dd>${escapeHtml(String(speed))}x</dd>
    <dt>Mode</dt><dd><span class="out-st ${dummy ? "warn" : "ok"}">${dummy ? "Test burn (laser off)" : "Live burn"}</span></dd>
    <dt>When finished</dt><dd>${eject ? "Auto-eject" : "Keep tray closed"}</dd>
  `;
}
function updateActiveBurnSummary() {
  renderActiveBurnDl();
  renderBurnTarget();
}

$("#btn-edit-burn-settings")?.addEventListener("click", () => openSettings("settings-burn-card"));

async function loadOutputs() {
  const res = await send("/api/outputs");
  if (!res.ok) {
    const box = $("#outputs-list");
    // A list already on screen stays; an empty one must not read as "no disc images".
    if (box && !outState.items.length) box.innerHTML = `<div class="list-empty"><p class="muted">Could not load disc images. Press Refresh to try again.</p></div>`;
    else if (res.status !== 401) toast("Could not load disc images. Press Refresh to try again.", "err");
    return;
  }
  const { items } = await res.json();
  refreshLrReminder(items || []);
  knownOutputSlugs = new Set(
    (items || [])
      .filter((it) => !isCalibrationIso(it))
      .flatMap((it) => {
        const s = [slugifyProjectName(it.name)];
        if (it.id && it.id.includes("_")) s.push(it.id.split("_").slice(1).join("_").toLowerCase());
        return s;
      })
      .filter(Boolean)
  );
  refreshDuplicateNameWarnings();
  outState.items = items || [];
  renderOutputs();
  refreshIsoStorageNote();
}
const OUT_DISC_KINDS = new Set(["hologram", "tilt", "art2d", "art-2d", "zoetrope"]); // the 2D Art meta.json says "art-2d"
const OUT_KIND_LABELS = { hologram: "3D Hologram", tilt: "Tilt", art2d: "2D Art", "art-2d": "2D Art", zoetrope: "Zoetrope", calibration: "Calibration" };
const outIsBdr = (it) => it.media_type === "bdr" || isBdrPresetId(it.preset);
const outIsCd = (it) => it.media_type === "cd";
const outMedia = (it) => (outIsCd(it) ? "cd" : outIsBdr(it) ? "bdr" : "dvd");
const BURN_MEDIA_LABEL = { dvd: "DVD-R", bdr: "BD-R", cd: "CD-R" };
// A CD burns at the speeds the drive lists for CD (e.g. 4x-24x), never the DVD list; DVD and BD-R keep the short list from
// the page. The server raises anything below the drive's lowest CD speed to it (burn_iso), so the menu offers only real ones.
function driveCdSpeeds() {
  const d = window._lastDriveInfo;
  if (!driveDiscIsCd()) return [];
  return [...new Set((d.write_speeds || []).map(Number).filter((x) => x >= 1 && x <= 52))].sort((a, b) => a - b);
}
// The speed the server will really burn a CD at: the pick, raised to the drive's lowest CD speed.
function effectiveCdSpeed(picked) {
  const speeds = driveCdSpeeds();
  const n = Math.max(1, Math.min(52, Number(picked) || 1));
  return speeds.length ? Math.max(n, speeds[0]) : n;
}
let burnSpeedDefaultHtml = null;
let calSpeedDefaultHtml = null;
// Fills a speed menu for the disc family in the drive ("cd", "dvd", "bd"); no speeds: the page's own short list. Another
// family starts from the saved speed, so a CD's 8x never carries over to the next DVD. Within a family the pick stays.
function setSpeedMenu(sel, family, speeds, defaultHtml, saved) {
  const changed = sel.dataset.family !== family;
  const keep = changed ? "" : sel.value;
  sel.innerHTML = speeds.length
    ? speeds.map((x) => `<option value="${x}">${x}x${x === speeds[0] ? " (slowest / safest)" : ""}</option>`).join("")
    : defaultHtml;
  const offered = [...sel.options].map((o) => o.value);
  sel.value = [keep, String(saved ?? "")].find((v) => v && offered.includes(v)) || offered[0]; // the lists start at the slowest
  sel.dataset.family = family;
  if (changed) delete sel.dataset.picked;
}
function syncCalSpeeds() {
  const sel = $("#cal-burn-speed");
  if (!sel) return;
  if (calSpeedDefaultHtml === null) calSpeedDefaultHtml = sel.innerHTML;
  if (calMedia === "cd") {
    // no CD in the drive yet: the server raises "1x" to the drive's lowest CD speed
    setSpeedMenu(sel, "cd", driveCdSpeeds(), `<option value="1" selected>Lowest the drive offers</option>`, null);
  } else {
    setSpeedMenu(sel, "dvd", recordedSpeeds("dvd"), calSpeedDefaultHtml, appSettings.cal_burn_speed);
  }
}
function syncBurnSpeeds() {
  const sel = $("#burn-speed");
  if (sel) {
    if (burnSpeedDefaultHtml === null) burnSpeedDefaultHtml = sel.innerHTML;
    const family = driveDiscIsCd() ? "cd" : window._lastDriveInfo?.guardrail?.is_bdr ? "bd" : "dvd";
    setSpeedMenu(sel, family, family === "cd" ? driveCdSpeeds() : recordedSpeeds(family), burnSpeedDefaultHtml, appSettings.burn_speed);
    $("#burn-cd-speed-note")?.classList.toggle("hidden", family !== "cd");
  }
  syncCalSpeeds();
}
// Shows a saved speed in a menu. A speed the menu does not list is added (`add`), or the slowest one is shown.
function showSavedSpeed(sel, speed, add = false) {
  if (!sel || sel.dataset.family === "cd") return; // a CD's speeds are the drive's, not the saved ones
  delete sel.dataset.picked;
  sel.value = String(speed);
  if (sel.value) return;
  if (add) sel.add(new Option(`${Number(speed)}x`, String(speed)));
  sel.value = add ? String(speed) : sel.options[0]?.value ?? "";
}
const outKind = (it) => OUT_KIND_LABELS[it.kind] || it.kind || "Disc";
// A disc with music tracks before the picture (audio_cd.py): "Audio CD, 12 songs, 48 min", "" for any other disc.
function audioCdText(it) {
  const a = it?.audio_cd;
  if (!a) return "";
  const n = (a.tracks || []).length;
  return `Audio CD, ${n} song${n === 1 ? "" : "s"}, ${Math.max(1, Math.round(a.minutes || 0))} min`;
}
// A small cell loads the 256 px copy of a disc preview, not the full picture.
const thumbUrl = (u) => (/^\/api\/outputs\/[^?]+\.png$/i.test(u) ? `${u}?w=256` : u);
const outThumb = (it, cls) => it.previews.length
  ? `<img class="${cls}" src="${escapeHtml(thumbUrl(it.previews[0]))}" alt="" loading="lazy" decoding="async" />`
  : `<span class="${cls} tbl-thumb-empty"><svg class="ico"><use href="#i-disc"/></svg></span>`;

function renderOutputs() {
  const box = $("#outputs-list");
  if (!box) return;
  const items = outState.items;
  const groups = [
    ["Disc Images", items.filter((it) => OUT_DISC_KINDS.has(it.kind))],
    ["Calibration &amp; Test", items.filter((it) => !OUT_DISC_KINDS.has(it.kind))],
  ].filter(([, list]) => list.length);
  // Preselect once; if the chosen disc goes away, leave the pick to the user rather than moving Burn to another.
  if (!items.some((it) => it.id === outState.targetId && it.iso_name)) {
    const first = outState.seeded ? null : groups.flatMap(([, list]) => list).find((it) => it.iso_name);
    outState.targetId = first?.id || null;
    if (first) outState.seeded = true;
  }
  if (!items.some((it) => it.id === outState.openId)) outState.openId = null;
  renderBurnTarget();
  if (!items.length) {
    box.innerHTML = `
      <div class="list-empty">
        <div class="list-empty-icon" aria-hidden="true"><svg class="ico"><use href="#i-disc"/></svg></div>
        <h3>No disc images yet</h3>
        <p class="muted">No ISOs generated yet. Generate a 3D hologram or calibration ISO first.</p>
        <div class="btn-row">
          <button type="button" class="btn primary small" data-out-go="hologram">New 3D Hologram ${GO_ICON}</button>
          <button type="button" class="btn secondary small" data-out-go="calibrate">Drive &amp; Calibrate ${GO_ICON}</button>
        </div>
      </div>`;
    return;
  }
  const row = (it) => {
    const id = escapeHtml(it.id);
    const name = escapeHtml(it.name);
    const bdr = outIsBdr(it);
    const mx = it.mixtape;
    const on = it.id === outState.targetId;
    const open = it.id === outState.openId;
    const kind = escapeHtml(outKind(it));
    const size = it.iso_name ? fmtBytes(it.size_bytes) : (it.iso_removed ? `${fmtBytes(it.iso_removed_bytes)} freed` : it.unfinished ? fmtBytes(it.unfinished_bytes) : "—");
    const audio = audioCdText(it);
    const statusText = it.iso_name ? (audio ? "Ready to burn" : mx ? "Hybrid ISO" : "ISO ready") : (it.iso_removed ? "ISO deleted" : it.unfinished ? "Unfinished" : "Building…");
    const media = outIsCd(it)
      ? `<span class="iso-media-badge is-cd">CD-R</span>`
      : bdr
      ? `<span class="iso-media-badge is-bdr" title="ISO/IEC 30190 1-7PP + TIR Blu-ray 25GB HTL image">BD-R 25GB</span>`
      : `<span class="iso-media-badge is-dvd">DVD-R</span>`;
    const vertical = it.parallax_axis === "vertical"
      ? ` <span class="iso-media-badge is-dvd" title="Vertical parallax: view the disc turned a quarter turn clockwise, then tilt it toward or away from you">Vertical</span>`
      : "";
    let html = `
      <tr class="${on ? "on" : ""}" data-out-row="${id}">
        <td class="th0"><input type="radio" class="rsel" name="out-target" value="${id}"${on ? " checked" : ""}${it.iso_name ? "" : " disabled"} aria-label="Burn target: ${name}" /></td>
        <td class="th0 out-th">${outThumb(it, "tbl-thumb out-thumb")}</td>
        <td class="nm-cell"><span class="out-nm"><button type="button" class="row-name" data-out-toggle="${id}" aria-expanded="${open}" title="${name}">${name}</button> ${media}${vertical}</span><span class="row-sub">${audio ? `${audio} · ` : ""}${kind} · ${size} · ${statusText}</span></td>
        <td class="col-mid">${kind}${audio ? `<span class="muted out-audio">${audio}</span>` : ""}</td>
        <td class="col-mid out-size">${size}</td>
        <td class="opt">${it.preset ? `<span class="tag">${escapeHtml(it.preset)}</span>` : ""}</td>
        <td class="col-mid"><span class="out-st ${it.iso_name ? "ok" : (it.iso_removed || it.unfinished ? "warn" : "run")}">${statusText}</span></td>
        <td class="ac">
          ${it.iso_name && !audio ? `<a class="btn secondary small" href="/api/outputs/${encodeURIComponent(it.id)}/file/${encodeURIComponent(it.iso_name)}" download>Download</a>` : ""}
          ${!isCalibrationIso(it) ? `<button type="button" class="btn secondary small" data-out-rename="${id}" data-name="${name}">Rename</button>` : ""}
          <button type="button" class="btn danger small" data-out-delete="${id}">Delete</button>
        </td>
      </tr>`;
    if (open) {
      const assetBadge = it.library_item_id
        ? (it.library_item_exists
          ? `<button type="button" class="asset-link-pill" data-lib-open="${escapeHtml(it.library_item_id)}" title="Open source asset in Asset Library">${escapeHtml(it.library_item_name || "Library asset")} ${GO_ICON}</button>`
          : `<span class="asset-deleted-pill" title="Original asset was removed from Asset Library — this ISO is still intact and ready to burn"><span aria-hidden="true">&#128123;</span> <span class="del-name">${escapeHtml(it.library_item_name || "Library asset")}</span> · Deleted</span>`)
        : "";
      const projectBadge = it.project_id && it.project_name
        ? `<button type="button" class="asset-link-pill" data-proj-open-id="${escapeHtml(it.project_id)}" title="Open the saved project this disc was made from in Projects">Project: ${escapeHtml(it.project_name)} ${GO_ICON}</button>`
        : "";
      const mixtapeBadge = mx
        ? `<div class="out-mixtape-pill" title="Hybrid ISO-9660 + Joliet filesystem embedded in ${mx.zone === "both" ? "both rings" : `${escapeHtml(mx.zone || "outer")} ring`}"><svg class="ico ico-sm"><use href="#i-mixtape"/></svg> Mixtape · ${mx.file_count || 0} file${(mx.file_count || 0) === 1 ? "" : "s"} · ${fmtBytes(mx.data_bytes || 0)} (${(mx.zone === "both" && mx.bands?.length ? mx.bands : [{ zone: mx.zone, r0_mm: mx.data_band_mm?.[0], r1_mm: mx.data_band_mm?.[1] }]).map((b) => `${b.zone === "inner" ? "Inner" : "Outer"} ${b.r0_mm ?? "?"}–${b.r1_mm ?? "?"} mm`).join(" + ")})</div>`
        : "";
      const mixtapeFiles = mx && Array.isArray(mx.files) && mx.files.length
        ? `<details class="raw-box"><summary>Mixtape disc contents (${mx.files.length} file${mx.files.length === 1 ? "" : "s"} · Vol: ${escapeHtml(mx.volume_label || "HOLOBURN_MIXTAPE")})</summary><pre class="out-key">${mx.files.map((f) => `${escapeHtml(f.path || ("/" + f.folder + "/" + f.name))}  (${fmtBytes(f.size_bytes || 0)})`).join("\n")}</pre></details>`
        : "";
      const audioTracks = audio
        ? `<p class="hint out-kept-note">${audio}. It can only be burned here: the disc image alone has no music.</p><details class="raw-box"><summary>Tracks</summary><pre class="out-key">${(it.audio_cd.tracks || []).map((t, i) => `${i + 1}. ${escapeHtml(t.title || "")}${t.artist ? ` (${escapeHtml(t.artist)})` : ""}`).join("\n")}</pre></details>`
        : "";
      const pv = it.previews;
      const previews = pv.length
        ? `<div class="out-previews">${(pv.length > 6 ? pv.slice(0, 5) : pv).map((u) => `<button type="button" class="out-pv" data-preview-src="${escapeHtml(u)}" data-preview-name="${name}" aria-label="Open preview"><img src="${escapeHtml(thumbUrl(u))}" alt="" loading="lazy" decoding="async" /></button>`).join("")}${pv.length > 6 ? `<button type="button" class="out-preview-more" data-preview-src="${escapeHtml(pv[5])}" data-preview-name="${name}" title="Open the next preview">+${pv.length - 5}</button>` : ""}</div>`
        : `<p class="muted out-empty-preview">Data / calibration ISO (no preview image)</p>`;
      const actions = [
        it.iso_name && !audio && !isCalibrationIso(it) ? `<button type="button" class="btn secondary small" data-out-mixtape="${id}" title="Embed or update playable Mixtape data files on this ISO">Mixtape ${GO_ICON}</button>` : "",
        it.iso_removed ? `<button type="button" class="btn primary small" data-out-reopen="${id}" title="Open the project in its generator tab, then generate to make the ISO again">Rebuild ${GO_ICON}</button>` : "",
        it.has_project && !it.iso_removed ? `<button type="button" class="btn primary small" data-out-reopen="${id}" title="Restore all settings and source asset in its generator tab">Reopen project ${GO_ICON}</button>` : "",
        it.has_project ? `<a class="btn secondary small" href="/api/outputs/${encodeURIComponent(it.id)}/export-project" download title="Export portable .holoburn project bundle">.holoburn</a>` : "",
      ].join("");
      html += `
      <tr class="ex${on ? "" : " ex-off"}"><td colspan="8"><div class="exb out-exb">
        ${previews}
        <div class="out-exb-main">
          ${assetBadge || projectBadge || mixtapeBadge ? `<div class="out-badges">${assetBadge}${projectBadge}${mixtapeBadge}</div>` : ""}
          ${it.iso_removed ? `<p class="hint out-kept-note">The ISO was deleted to save space. The project, preview, disc ID and burn history are kept. Rebuild opens the project; press Generate to make the ISO again (it gets a new disc ID).</p>` : ""}
          ${it.unfinished ? `<p class="hint out-kept-note">HoloBurn stopped while it was building this image, so it is not complete and can't be burned. Delete it to free its space, then build it again.</p>` : ""}
          ${it.iso_name && !it.rebuildable && it.rebuild_reason ? `<p class="hint out-kept-note" title="Why Clean ISOs and the delete-after-burn setting never delete this one">Kept, never deleted automatically: ${escapeHtml(it.rebuild_reason)}</p>` : ""}
          ${it.key_text ? `<div class="out-eyb">Viewing Key &amp; Instructions</div><pre class="out-key">${escapeHtml(it.key_text)}</pre>` : ""}
          ${mixtapeFiles}
          ${audioTracks}
          ${actions ? `<div class="btn-row">${actions}</div>` : ""}
        </div>
      </div></td></tr>`;
    }
    return html;
  };
  const rows = groups.map(([title, list]) =>
    `<tr class="grp"><td colspan="8"><span class="out-eyb">${title} · ${list.length}</span></td></tr>${list.map(row).join("")}`
  ).join("");
  box.innerHTML = `
    <div class="tbl out-tbl" role="radiogroup" aria-label="Disc images: pick the burn target"><table>
      <thead><tr><th><span class="sr-only">Burn target</span></th><th><span class="sr-only">Preview</span></th><th>Name</th><th class="col-mid">Kind</th><th class="col-mid">Size</th><th class="opt">Preset</th><th class="col-mid">Status</th><th><span class="sr-only">Actions</span></th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;
}

function outSelectTarget(id, focusRadio = false) {
  const it = outState.items.find((x) => x.id === id);
  if (!it) return;
  if (it.iso_name) outState.targetId = id;
  outState.openId = outState.openId === id && !focusRadio ? null : id;
  renderOutputs();
  if (focusRadio) $(`#outputs-list input.rsel[value="${CSS.escape(id)}"]`)?.focus();
}

$("#outputs-list")?.addEventListener("change", (e) => {
  if (e.target.matches("input.rsel")) outSelectTarget(e.target.value, true);
});
$("#outputs-list")?.addEventListener("click", (e) => {
  const el = e.target.closest("button, a, input, summary, [data-out-row]");
  if (!el) return;
  const d = el.dataset;
  if (d.outGo) switchTab(d.outGo);
  else if (d.libOpen) { switchTab("library"); loadLibrary(d.libOpen); }
  else if (d.projOpenId) { projectsState.openId = d.projOpenId; switchTab("projects"); }
  else if (d.previewSrc) openModal(d.previewSrc, d.previewName);
  else if (d.outToggle) {
    outState.openId = outState.openId === d.outToggle ? null : d.outToggle;
    renderOutputs();
    $(`#outputs-list [data-out-toggle="${CSS.escape(d.outToggle)}"]`)?.focus();
  }
  else if (d.outMixtape) window.openMixtapeForOutput?.(d.outMixtape);
  else if (d.outReopen) reopenOutputProject(d.outReopen);
  else if (d.outRename) renameItem(d.outRename, d.name);
  else if (d.outDelete) deleteItem(d.outDelete);
  else if (d.outRow) outSelectTarget(d.outRow);
});

let burnPending = ""; // "Checking…" or "Starting…" while a click on Burn is on its way

// Why a burn of this disc image cannot work right now, "" when it can. The server checks all of it again.
function burnBlocker(it, dummy) {
  const d = window._lastDriveInfo;
  if (d === undefined) return "Checking the drive…";
  if (d === null) return "The drive check failed. Press Re-check drive.";
  if (d.busy) return "The drive is busy.";
  if (!d.device_present) return "No drive found.";
  if (d.not_answering) return "The drive is not answering.";
  if (d.no_disc) return "No disc in the drive. Insert a blank disc, then press Re-check drive.";
  const gr = d.guardrail || {};
  if (!dummy && (gr.burn_allowed === false || (d.disc_id_status === "stamped" && !gr.is_rewritable))) return "The disc is not blank. Insert a blank disc, then press Re-check drive.";
  if (cdCapacityLine(it, outMedia(it) === "cd")?.tooBig) return "This image is too large for the CD-R in the drive.";
  return "";
}
function burnWhy(text, warn = false) {
  const el = $("#out-burn-why");
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("hidden", !text);
  el.classList.toggle("is-warn", warn);
}
function burnHint() {
  const el = $("#out-burn-hint");
  if (!el) return;
  const noAsk = appSettings.rw_burn_approval === "never" && !testBurnOn() && !!window._lastDriveInfo?.guardrail?.is_rewritable && !(siteAuth.pin_set && siteAuth.pin_all_burns);
  el.textContent = noAsk ? "Rewritable disc: Burn starts at once and overwrites it (set in Settings)."
    : "Burning uses up the blank and cannot be undone. You confirm before it starts.";
}

function renderBurnTarget() {
  const box = $("#out-target");
  const btn = $("#btn-out-burn");
  if (!box || !btn) return;
  const dummy = testBurnOn();
  renderActiveBurnDl();
  const media = $("#out-target-media");
  const it = outState.items.find((x) => x.id === outState.targetId && x.iso_name);
  const label = btn.querySelector("span");
  burnHint();
  if (!it) {
    burnWhy("");
    box.innerHTML = `<p class="hint">${outState.items.some((x) => x.iso_name) ? "Pick a disc image in the list." : "No disc image is ready to burn yet."}</p>`;
    media.classList.add("hidden");
    btn.disabled = true;
    label.textContent = dummy ? "Start Test Burn" : "Burn";
    return;
  }
  const bdr = outIsBdr(it);
  media.textContent = BURN_MEDIA_LABEL[outMedia(it)];
  media.classList.remove("hidden");
  const d = window._lastDriveInfo;
  let fit = "";
  if (d && d.device_present && !d.busy && !d.no_disc && d.free_sectors) {
    fit = it.size_bytes <= d.free_sectors * 2048
      ? " · fits the loaded disc"
      : `<span class="out-fit-warn">${d.guardrail?.is_cd ? " · larger than the CD's capacity" : " · larger than the free space on the loaded disc"}</span>`;
  }
  box.innerHTML = `
    <div class="out-target">
      ${outThumb(it, "out-target-thumb")}
      <span class="out-target-text"><b title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</b><span class="muted">${audioCdText(it) ? `${audioCdText(it)} · ` : ""}${escapeHtml(outKind(it))} · ${fmtBytes(it.size_bytes)}${fit}</span></span>
    </div>`;
  const why = burnBlocker(it, dummy);
  const otherKind = !why && !dummy && !!d?.guardrail?.format && d.guardrail.format !== outMedia(it);
  burnWhy(why || (otherKind ? "The disc in the drive is another kind than this image." : ""), otherKind);
  btn.disabled = !!(why || burnPending);
  const burning = d?.busy && typeof currentJobInfo !== "undefined" && currentJobInfo?.kind === "burn";
  label.textContent = burnPending || (burning ? "Burning…" : `${dummy ? "Start Test Burn:" : "Burn"} ${it.name}`);
}

$("#btn-out-burn")?.addEventListener("click", () => {
  const it = outState.items.find((x) => x.id === outState.targetId && x.iso_name);
  if (it) startBurnClick(it);
});
async function startBurnClick(it) {
  if (burnPending) return;
  burnPending = "Checking…";
  window._onBurnPost = () => { burnPending = "Starting…"; renderBurnTarget(); };
  renderBurnTarget();
  try {
    await burnItem(it.id, it.iso_name, outMedia(it));
  } finally {
    burnPending = "";
    window._onBurnPost = null;
    renderBurnTarget();
  }
}

// Drive section of the ISOs & Burn inspector, fed by loadDriveInfo().
function renderBurnDrive(failed = false) {
  const title = $("#out-drive-title");
  if (!title) return;
  const d = failed ? null : window._lastDriveInfo;
  const st = $("#out-drive-status");
  const sub = $("#out-drive-sub");
  const note = $("#out-drive-note");
  const set = (cls, status, head, line = "") => {
    st.className = `out-st ${cls}`;
    st.textContent = status;
    title.textContent = head;
    sub.textContent = line;
  };
  let noteText = "";
  const stuck = !!d?.not_answering;
  $("#btn-out-eject").disabled = !(d && d.device_present) || stuck;
  const again = $("#btn-out-drive-refresh");
  if (again) { // the icon button says Check Again in words while the drive does not answer
    again.title = stuck ? "Check Again" : "Re-check drive";
    again.setAttribute("aria-label", again.title);
    again.querySelector("span")?.remove();
    if (stuck) again.insertAdjacentHTML("beforeend", "<span> Check Again</span>");
  }
  if (failed) set("bad", "Check failed", "Drive check failed", "Re-check to try again.");
  else if (!d) set("", "Checking…", "Checking drive…");
  else if (d.busy) set("run", "Busy", "Drive busy…", d.message || "");
  else if (!d.device_present) set("bad", "No drive", "No drive found", d.message || "");
  else if (stuck) { set("bad", "Not answering", "Drive not answering"); noteText = d.message; }
  else if (d.no_disc) set("warn", "No disc", "No disc in tray", "Insert a blank 25 GB BD-R HTL, 4.7 GB DVD-R or 700 MB CD-R.");
  else {
    const gr = d.guardrail || {};
    const kind = gr.is_bdr ? (gr.is_lth ? "BD-R LTH" : gr.is_rewritable ? "BD-RE" : "BD-R 25GB HTL") : (plainMediaType(d.media_type) || (gr.is_cd ? "CD" : "Disc"));
    const line = [d.free_sectors ? `${(d.free_sectors * 2048 / 1e9).toFixed(2)} GB ${gr.is_cd ? "capacity (ATIP)" : "free"}` : "", d.drive_model || ""].filter(Boolean).join(" · ");
    if (!d.is_blank && !gr.is_rewritable) set("warn", "Not blank", `${kind} loaded`, line);
    else if (!d.is_blank) set("ok", "Ready", `${kind} loaded (holds data)`, line);
    else set(gr.status === "warn" ? "warn" : "ok", "Ready", `Blank ${kind} loaded`, line);
    if (gr.status && gr.status !== "ok" && gr.title) noteText = `${gr.title}${gr.detail ? `: ${gr.detail}` : ""}`;
  }
  note.textContent = noteText;
  note.classList.toggle("hidden", !noteText);
  renderBurnTarget();
}
$("#btn-out-eject")?.addEventListener("click", () => trayMove("eject"));
$("#btn-out-drive-refresh")?.addEventListener("click", () => { $("#out-drive-status").textContent = "Checking…"; loadDriveInfo(true); });

// A CD image against the blank in the drive, in sectors (an ISO is whole 2048-byte sectors). Empty when either is unknown.
function cdCapacityLine(row, isCd) {
  const d = window._lastDriveInfo;
  const cap = Number(d?.capacity_sectors) || 0;
  const size = Number(row?.size_bytes) || 0;
  if (!isCd || !cap || !size || !driveDiscIsCd()) return null;
  const sectors = Math.round(size / 2048) + (row.audio_cd ? 150 : 0); // 150: the gap after an audio CD's image
  const mb = (n) => `${(n * 2048 / 1048576).toFixed(1)} MB`; // the ISO list shows the same unit
  const tooBig = sectors > cap;
  const text = tooBig
    ? `This image has ${sectors.toLocaleString("en-US")} sectors (${mb(sectors)}); the CD-R in the drive holds ${cap.toLocaleString("en-US")} (${mb(cap)}, ATIP). The burn will be refused: rebuild it for this batch.`
    : `${sectors.toLocaleString("en-US")} sectors (${mb(sectors)}) on a CD-R that holds ${cap.toLocaleString("en-US")} (${mb(cap)}, ATIP).`;
  return { text, tooBig };
}
// disc-probe's profile name carries the hex code ("CD-R (0x0009)"): the code means nothing to the owner.
function plainMediaType(t) {
  return String(t || "").replace(/\s*\(0x[0-9a-f]+\)\s*$/i, "").trim();
}

window.burnItem = async (id, isoName, mediaType = "dvd") => {
  const isBdr = mediaType === "bdr";
  const isCd = mediaType === "cd";
  syncBurnSpeeds();
  const cdTarget = isCd || driveDiscIsCd(); // growisofs cannot write CD: the engine is xorriso whatever the menu says
  const pickedSpeed = $("#burn-speed")?.value || String(appSettings.burn_speed || 2);
  const speed = cdTarget ? String(effectiveCdSpeed(pickedSpeed)) : pickedSpeed; // what the server will burn at
  const engine = cdTarget ? "xorriso" : pickedBurnEngine(); // the server picks cdrdao itself for music tracks
  const dummy = testBurnOn();
  const eject = $("#burn-eject") ? $("#burn-eject").checked : !!appSettings.burn_eject;
  const mediaLabel = isBdr ? "BD-R 25GB HTL" : isCd ? "CD-R" : "DVD-R";
  const bdrNote = isBdr
    ? " Zero-spare-area mode (defect management off / stream_recording=on) will be enforced to preserve LBA 0 -> PSN 0x00100000 alignment."
    : "";
  const gr = window._lastDriveInfo?.guardrail;
  const burnItemRow = outState.items.find((x) => x.id === id);
  const capLine = cdCapacityLine(burnItemRow, isCd);
  const audio = audioCdText(burnItemRow);
  let guardrailWarn = "";
  if (!dummy && gr) {
    if (gr.status === "info" && gr.title) {
      // The CD packet-writing note is shown once, in the capacity box below, when that box is there.
      const detail = capLine && gr.packet_note ? String(gr.detail || "").replace(gr.packet_note, "").trim() : gr.detail || "";
      guardrailWarn = `<div class="drive-guardrail is-info" style="margin-top:8px"><strong>${escapeHtml(gr.title)}</strong>${escapeHtml(detail)}</div>`;
    }
    if (gr.format && gr.format !== mediaType) {
      guardrailWarn += `<div class="drive-guardrail is-block" style="margin-top:8px"><strong>Format Mismatch</strong>ISO targets <strong>${mediaLabel}</strong>, but drive holds <strong>${escapeHtml(plainMediaType(gr.media_type) || gr.format.toUpperCase())}</strong>.</div>`;
    }
  }
  if (capLine) {
    const packet = !dummy && gr?.packet_note ? ` ${gr.packet_note}` : "";
    guardrailWarn += `<div class="drive-guardrail ${capLine.tooBig ? "is-block" : "is-info"}" style="margin-top:8px"><strong>${capLine.tooBig ? "Image too large" : "Capacity"}</strong>${escapeHtml(capLine.text + packet)}</div>`;
  }
  const presetWarn = burnItemRow?.preset_warning;
  if (presetWarn) {
    guardrailWarn += `<div class="drive-guardrail is-block" style="margin-top:8px"><strong>Wrong disc preset</strong>${escapeHtml(presetWarn)}</div>`;
  }
  const burnWarn = !dummy ? outState.items.find((x) => x.id === id)?.burn_warning : "";
  if (burnWarn) {
    guardrailWarn += `<div class="drive-guardrail is-warn" style="margin-top:8px"><strong>Burned before</strong>${escapeHtml(burnWarn)}</div>`;
  }
  if (burnItemRow) guardrailWarn += `<div class="out-target burn-dialog-target">${outThumb(burnItemRow, "out-target-thumb")}<span class="out-target-text"><b>${escapeHtml(burnItemRow.name || isoName)}</b><span class="muted">${audio ? `${audio} · ` : ""}${escapeHtml(outKind(burnItemRow))} · ${fmtBytes(burnItemRow.size_bytes)}</span></span></div>`;
  const fields = { item_id: id, speed, engine, dummy: dummy ? "true" : "false", eject_after: eject ? "true" : "false" };
  const burn = await confirmBurn({
    title: dummy ? "Start Test Burn?" : "Burn Physical Disc?",
    alertHtml: (dummy
      ? `Run a <strong>test burn</strong> (laser OFF) of <code>${escapeHtml(isoName)}</code> at <strong>${escapeHtml(speed)}x</strong> via <code>${audio ? "cdrdao simulate" : "xorriso -dummy"}</code>?`
      : `Burn <code>${escapeHtml(isoName)}</code> onto the <strong style="white-space:nowrap">${escapeHtml(plainMediaType(window._lastDriveInfo?.media_type) || mediaLabel)}</strong> in ${driveDeviceHtml()} at <strong>${escapeHtml(speed)}x</strong> via <code>${escapeHtml(audio ? "cdrdao" : engine)}</code>?`) + guardrailWarn,
    details: dummy
      ? "No pits will be written to the disc. Useful for verifying drive timing and streaming."
      : `Physical burning is irreversible. Do not eject or cancel mid-burn or the disc will be permanently voided.${bdrNote}`,
    okText: dummy ? "Start Test Burn" : `Burn (${speed}x)`,
    danger: !dummy,
  }, fields);
  if (!burn) return;
  let res = burn.res;
  // Only a disc size mismatch can be overridden, and the server marks it. Every other refusal is shown as it is.
  if (res.status === 409 && res.headers.get("X-HoloBurn-Burn") === "override") {
    const errData = await res.json().catch(() => ({}));
    const override = await confirmDialog({
      title: "Burn Refused",
      alertHtml: `<strong>${escapeHtml(errData.detail || "The disc in the drive does not match this ISO.")}</strong>`,
      details: "The ISO was built for another disc size than the one in the drive, so the picture will most likely not come out. Override only if you are certain.",
      okText: "Override & Burn Anyway",
      danger: true,
    });
    if (!override) return;
    res = await postBurn({ ...burn.fields, force_override: "true" }, burn.pin);
  }
  if (!res.ok) return showFailed(res, "The burn did not start.", true);
  const job = await res.json();
  attachJob(job.id, job.title);
};

window.renameItem = async (id, currentName) => {
  const next = prompt("New name for this ISO:", currentName || "");
  if (next === null) return;
  const trimmed = next.trim();
  if (!trimmed || trimmed === currentName) return;
  const fd = new FormData();
  fd.append("name", trimmed);
  const res = await send(`/api/outputs/${encodeURIComponent(id)}/rename`, { method: "POST", body: fd });
  if (!res.ok) return showFailed(res, "Could not rename it. The old name is kept.");
  loadOutputs();
};

window.deleteItem = async (id) => {
  const row = outState.items.find((x) => x.id === id);
  const ok = await confirmDialog({
    title: "Delete Disc Image?",
    alertHtml: `Delete <b>${escapeHtml(row?.name || id)}</b>?`,
    details: row?.iso_removed
      ? "The kept preview, viewing key and burn record of this disc image are removed. This cannot be undone."
      : "The ISO, its previews and viewing key are removed. This cannot be undone.",
    okText: "Delete",
    danger: true,
  });
  if (!ok) return;
  const res = await send(`/api/outputs/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!res.ok) return showFailed(res, "Could not delete it. Nothing was removed.");
  loadOutputs();
};

window.openModal = (src, name = "") => {
  $("#img-modal-src").src = src;
  $("#img-modal-src").alt = name || "Preview";
  $("#img-modal").classList.remove("hidden");
  $("#btn-img-close")?.focus();
};
$("#img-modal")?.addEventListener("click", () => $("#img-modal").classList.add("hidden"));
$("#btn-refresh-outputs")?.addEventListener("click", loadOutputs);

async function refreshIsoStorageNote() {
  const note = $("#out-storage-note");
  if (!note) return null;
  try {
    const res = await fetch("/api/iso-cleanup");
    if (!res.ok) throw new Error();
    const r = await res.json();
    const max = r.max_iso_storage_gb > 0 ? ` of ${r.max_iso_storage_gb} GB allowed` : " (no storage limit)";
    note.textContent = r.iso_count
      ? `ISOs take ${fmtBytes(r.total_bytes)}${max}. Clean ISOs would free ${fmtBytes(r.cleanable_bytes)}${r.cleanable_count ? ` (${r.cleanable_count} burned ISO${r.cleanable_count === 1 ? "" : "s"} that can be rebuilt)` : ""}.`
      : "";
    note.classList.toggle("hidden", !r.iso_count);
    return r;
  } catch (_) {
    note.classList.add("hidden");
    return null;
  }
}

$("#btn-clean-isos")?.addEventListener("click", async () => {
  const r = await refreshIsoStorageNote();
  if (!r) return toast("Could not check the ISOs. Try again.", "err");
  const extra = r.unburned_rebuildable_count && !r.include_unburned
    ? ` ${r.unburned_rebuildable_count} ISO${r.unburned_rebuildable_count === 1 ? "" : "s"} (${fmtBytes(r.unburned_rebuildable_bytes)}) that can be rebuilt but were never burned are kept.`
    : "";
  if (!r.cleanable_count) {
    await confirmDialog({
      title: "Nothing to Clean",
      alertHtml: `ISOs take <b>${fmtBytes(r.total_bytes)}</b>. None is both burned and rebuildable from its project.${escapeHtml(extra)}`,
      details: "Test, calibration, hand-made and older ISOs have no project and are never deleted. Open an ISO's card to see why it is kept.",
      okText: "OK",
      cancelText: "",
    });
    return;
  }
  const ok = await confirmDialog({
    title: "Delete These ISOs?",
    alertHtml: `Delete <b>${r.cleanable_count}</b> burned ISO file${r.cleanable_count === 1 ? "" : "s"} and free <b>${fmtBytes(r.cleanable_bytes)}</b> of the ${fmtBytes(r.total_bytes)} the ISOs take?${escapeHtml(extra)}`,
    details: r.items.filter((i) => i.cleanable).map((i) => `${i.name} (${fmtBytes(i.size_bytes)})`).join("; ") + ". " + "Each can be rebuilt from its project with Rebuild. Projects, previews, disc IDs and burn history stay. ISOs without a project are never deleted. This cannot be undone.",
    okText: "Delete ISOs",
    danger: true,
  });
  if (!ok) return;
  const res = await send("/api/iso-cleanup", { method: "DELETE" });
  if (!res.ok) return showFailed(res, "Could not clean up. Nothing was removed.");
  await loadOutputs();
});

// ── Batch Tracker ──
// A rewritable batch lists its discs (ONYX-5·1 ...) and what each holds now; a write-once log row shows its disc ID.
function renderBatchDiscs(b) {
  let el = $("#batch-discs");
  if (!el) {
    el = document.createElement("div");
    el.id = "batch-discs";
    el.className = "batch-discs muted";
    $("#batch-stats")?.after(el);
  }
  el.classList.toggle("hidden", !(b.rewritable && (b.discs || []).length));
  el.innerHTML = b.rewritable ? (b.discs || []).map((s) =>
    `<div class="batch-disc-row" title="${escapeHtml(s.serial ? `Disc ID ${s.serial}` : "")}"><strong>${escapeHtml(s.id)}</strong> ${escapeHtml(s.used ? `holding ${s.holding || "a burn"}` : "not used yet")}</div>`).join("") : "";
}
// A refused batch request: show the server's reason.
async function toastBatchError(r, what) {
  const detail = await r.json().then((j) => j.detail).catch(() => null);
  toast(`${what}: ${typeof detail === "string" ? detail : `HTTP ${r.status}`}`, "err");
}
let archivedBatchIds = new Set(); // as of the last load
function renderArchivedBatches(batches, active) {
  if (archivedBatchIds.has(active.id)) toast(`${active.id} is back from the archive.`); // a jump to one of its burns selected it
  const archived = batches.filter((x) => x.archived);
  archivedBatchIds = new Set(archived.map((x) => x.id));
  $("#batch-archived")?.classList.toggle("hidden", !archived.length);
  const pick = $("#batch-archived-select");
  if (pick) {
    const keep = pick.value;
    pick.innerHTML = archived.map((x) =>
      `<option value="${escapeHtml(x.id)}" ${x.id === keep ? "selected" : ""}>[${escapeHtml(x.id)}] ${escapeHtml(x.name)}</option>`).join("");
  }
  const only = batches.length - archived.length < 2;
  if ($("#btn-batch-archive")) $("#btn-batch-archive").disabled = only;
  if ($("#batch-archive-hint")) $("#batch-archive-hint").textContent = only
    ? "This is the only batch in the list, so it cannot be archived. Add or restore another batch first."
    : "Archiving takes the batch out of the list. Its disc log stays, and you can restore it.";
}
async function archiveBatch(id, archived) {
  const fd = new FormData();
  fd.append("batch_id", id);
  fd.append("archived", String(archived));
  const r = await send("/api/batch", { method: "POST", body: fd });
  if (!r.ok) { await showFailed(r, archived ? "Could not archive the batch." : "Could not restore the batch."); return false; }
  return true;
}
async function loadBatch() {
  try {
    const res = await fetch("/api/batches");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    if (!libState.items.length) {
      try {
        const lr = await fetch("/api/library");
        if (lr.ok) libState.items = (await lr.json()).items || [];
      } catch (_) {}
    }
    const store = await res.json();
    const batches = store.batches || [];
    const b = batches.find((x) => x.id === store.active_id) || batches[0];
    if (!b) return;
    if (activeBatchData?.id !== b.id) batchLogFilter = "";
    activeBatchData = b;
    setQuickLogDisabled(false);
    $("#btn-batch-good")?.closest(".batch-quick-bar")?.classList.toggle("hidden", !!b.rewritable); // a quick entry would use up a blank of a disc that is burned again
    syncMediaKind();
    updateCalibrationWizardUI();

    const sel = $("#batch-select");
    if (sel) {
      sel.innerHTML = batches.filter((x) => !x.archived).map((x) =>
        `<option value="${escapeHtml(x.id)}" ${x.id === b.id ? "selected" : ""}>[${escapeHtml(x.id)}] ${escapeHtml(x.name)} (${x.remaining}/${x.total})</option>`
      ).join("");
    }
    renderArchivedBatches(batches, b);
    if ($("#batch-code-badge")) $("#batch-code-badge").textContent = `BOX: ${b.id}`;
    if ($("#batch-media-badge")) $("#batch-media-badge").textContent = MEDIA_BADGE[b.media] || "DVD";
    $("#batch-rw-badge")?.classList.toggle("hidden", !b.rewritable);
    if ($("#btn-batch-bad-text")) $("#btn-batch-bad-text").textContent = b.media === "cd" ? "+1 Bad Picture" : "+1 Bad Holo"; // a CD holds 2D pictures, no hologram
    if ($("#batch-cal-badge")) {
      $("#batch-cal-badge").classList.toggle("hidden", !b.calibrated);
      $("#batch-cal-badge").title = b.calibrated_preset ? `Preset: ${b.calibrated_preset}` : "Calibrated";
    }
    $("#batch-pill-count").textContent = b.remaining;
    $("#batch-pill-text").textContent = `${b.remaining} of ${b.total} blanks left · ${b.id}`;
    $("#batch-dot").className = "dot " + (b.remaining > 5 ? "ok" : b.remaining > 0 ? "warn" : "err");
    $("#batch-stats").innerHTML = `
      <div class="batch-lead"><div class="val">${b.remaining} of ${b.total} blanks left</div><div class="sub muted">${b.in_spindle} in spindle, ${b.in_drive ? 1 : 0} in drive</div></div>
      <div class="batch-stat ok"><div class="val">${b.burned_good}</div><div class="lbl">Burned Good</div></div>
      <div class="batch-stat err"><div class="val">${b.void_discs}</div><div class="lbl">Other Discs</div><div class="sub muted">void, bad, calibration</div></div>
    `;
    renderBatchDiscs(b);
    fillBatchForm(b);
    $("#batch-notes").textContent = b.notes || "";

    const histEl = $("#batch-history");
    const items = (b.history || []).slice().reverse();
    const countEl = $("#batch-log-count");
    if (countEl) countEl.textContent = `${items.length} ${items.length === 1 ? "disc" : "discs"}`;
    if (!items.length) {
      histEl.innerHTML = `<div class="muted">No discs logged yet. Burns are added here by themselves${b.rewritable ? "" : "; use Quick log for discs burned elsewhere"}. Check Total in Spindle with Edit.</div>`;
    } else {
      const outcomeDot = { good: "ok", void: "err", calibration: "cal", bad: "warn" };
      const libItems = libState.items || [];
      histEl.innerHTML = items.map((h) => {
        const dObj = h.ts ? new Date(h.ts * 1000) : null;
        const dtFull = dObj ? dObj.toLocaleString() : "";
        const dtShort = dObj ? dObj.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
        const o = h.outcome || "void";
        const dotCls = outcomeDot[o] || "err";
        const label = h.label || "Disc";
        const curLid = h.library_item_id || "";
        const mName = escapeHtml(h.library_item_name || "Model");
        const unlinkBtn = `<button type="button" class="batch-chip-unlink batch-entry-unlink" data-id="${escapeHtml(h.id || "")}" title="Unlink this model from the log entry (the entry stays)" aria-label="Unlink model ${mName}">Unlink</button>`;
        const modelChip = curLid
          ? `<span class="batch-model-chip${h.library_item_exists === false ? " is-deleted" : ""}">` +
            (h.library_item_exists !== false
              ? `<button type="button" class="batch-chip-name" data-lib-open="${escapeHtml(curLid)}" title="Open ${mName} in Asset Library"><span class="batch-chip-text">${mName}</span> ${GO_ICON}</button>`
              : `<span class="batch-chip-name" title="Original asset '${mName}' was deleted from Asset Library"><span class="batch-chip-text del-name">${mName}</span></span>`) +
            unlinkBtn + `</span>`
          : `<span class="batch-model-chip is-empty">No model linked</span>`;
        const modelBtn = libItems.length
          ? `<button type="button" class="btn secondary small batch-entry-model" data-id="${escapeHtml(h.id || "")}" title="Link burn outcome to an Asset Library item">${curLid ? "Change Model" : "Link Model"}</button>`
          : "";
        const projName = h.project_id ? ((projectsState.items || []).find((x) => x.id === h.project_id)?.name || "Project") : "";
        const chain = h.iso_name && (h.disc_serial || h.project_id)
          ? `<div class="batch-log-chain muted" title="Disc ${escapeHtml(h.disc_serial || "")} was burned from this ISO, made from this project and asset">` +
            [`${escapeHtml(h.iso_name)}${h.disc_serial ? ` · disc ${escapeHtml(h.disc_serial)}` : ""}`,
              h.project_id ? `<button type="button" class="batch-chip-name" data-proj-open-id="${escapeHtml(h.project_id)}">${escapeHtml(projName)}</button>` : "",
              h.library_item_name ? escapeHtml(h.library_item_name) : ""].filter(Boolean).join(" → ") + `</div>`
          : "";
        return `<div class="batch-log-row outcome-${escapeHtml(o)}" data-entry-row="${escapeHtml(h.id || "")}">
          <div class="batch-log-head">
            <span class="dot ${dotCls}" aria-hidden="true"></span>
            ${h.disc_id ? `<span class="batch-log-disc">${escapeHtml(h.disc_id)}</span>` : ""}
            <span class="batch-log-title" title="${escapeHtml(dtFull ? `${label} (${dtFull})` : label)}">${escapeHtml(label)}</span>
            <span class="batch-log-time">${escapeHtml(dtShort)}</span>
          </div>
          ${chain}
          ${h.uncounted ? `<div class="batch-log-chain muted">Another kind of disc than this batch holds, so it is not counted.</div>` : ""}
          <div class="batch-log-actions">
            ${modelChip}
            ${modelBtn}
            <select class="batch-entry-outcome" data-id="${escapeHtml(h.id || "")}" aria-label="Outcome">
              <option value="good" ${o === "good" ? "selected" : ""}>Good</option>
              <option value="void" ${o === "void" ? "selected" : ""}>Void</option>
              <option value="calibration" ${o === "calibration" ? "selected" : ""}>Calibration</option>
              <option value="bad" ${o === "bad" ? "selected" : ""}>${b.media === "cd" ? "Bad Picture" : "Bad Holo"}</option>
            </select>
            <button type="button" class="btn ghost small batch-entry-del" data-del-entry="${escapeHtml(h.id || "")}" title="Remove this log entry and undo its disc count" aria-label="Remove log entry">Remove</button>
          </div>
        </div>`;
      }).join("");
      histEl.querySelectorAll(".batch-entry-outcome").forEach((el) => {
        el.addEventListener("change", async () => {
          const fd = new FormData();
          fd.append("outcome", el.value);
          const r = await fetch(`/api/batches/entry/${encodeURIComponent(el.dataset.id)}`, { method: "POST", body: fd });
          if (!r.ok) await toastBatchError(r, "Could not change the outcome");
          await loadBatch();
          focusEntryControl(el.dataset.id, ".batch-entry-outcome");
          loadLibrary();
        });
      });
      const linkBatchEntryModel = async (entryId, libraryItemId) => {
        const fd = new FormData();
        fd.append("library_item_id", libraryItemId);
        const r = await fetch(`/api/batches/entry/${encodeURIComponent(entryId)}`, { method: "POST", body: fd });
        if (!r.ok) await toastBatchError(r, "Could not change the linked model");
        await loadBatch();
        focusEntryControl(entryId, ".batch-entry-model");
        loadLibrary();
      };
      histEl.querySelectorAll(".batch-entry-model").forEach((el) => {
        el.addEventListener("click", () => {
          openLibraryPicker("batch_link", "all");
          libPickerState.onPick = (item) => linkBatchEntryModel(el.dataset.id, item.id);
        });
      });
      histEl.querySelectorAll(".batch-entry-unlink").forEach((el) => {
        el.addEventListener("click", () => linkBatchEntryModel(el.dataset.id, ""));
      });
      histEl.querySelectorAll(".batch-entry-del").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.delEntry;
          if (!id) return;
          const ok = await confirmDialog({
            title: "Remove Log Entry?",
            alertHtml: "Remove this disc from the log?",
            details: "Its outcome is un-counted from the active batch. The ISO and the physical disc are not affected.",
            okText: "Remove Entry",
            danger: true,
          });
          if (!ok) return;
          const r = await fetch(`/api/batches/entry/${encodeURIComponent(id)}`, { method: "DELETE" });
          if (!r.ok) await toastBatchError(r, "Could not remove the entry");
          await loadBatch();
          loadLibrary();
        });
      });
      histEl.querySelectorAll("[data-proj-open-id]").forEach((btn) => {
        btn.addEventListener("click", () => { projectsState.openId = btn.dataset.projOpenId; switchTab("projects"); });
      });
      histEl.querySelectorAll("[data-lib-open]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const lid = btn.dataset.libOpen;
          if (!lid) return;
          switchTab("library");
          await loadLibrary(lid);
        });
      });
    }
    showBatchLogFilter(b);
    focusBatchEntry();
  } catch (e) {
    showBatchLoadError();
  }
}

function setQuickLogDisabled(off) {
  ["good", "void", "cal", "bad"].forEach((k) => { const el = $(`#btn-batch-${k}`); if (el) el.disabled = off; });
}

function showBatchLoadError() {
  setQuickLogDisabled(true);
  const histEl = $("#batch-history");
  if (!histEl) return;
  histEl.innerHTML = `<div class="muted" role="alert">Could not load batches.</div><button type="button" class="btn secondary small" id="btn-batch-retry">Retry</button>`;
  $("#btn-batch-retry")?.addEventListener("click", () => loadBatch());
}

// The log is rebuilt on every change: put keyboard focus back on the control that was used.
function focusEntryControl(id, selector) {
  const el = $(`#batch-history [data-entry-row="${CSS.escape(id)}"] ${selector}`);
  if (el && !el.closest("[data-entry-row]")?.classList.contains("hidden")) el.focus();
  else $("#batch-log-filters .pillb.active")?.focus();
}

let batchLogFilter = ""; // "" = all outcomes
// Counts on the pills, only the rows of the chosen outcome shown, and a note when older burns have left the log.
function showBatchLogFilter(b) {
  const items = b.history || [];
  const bar = $("#batch-log-filters");
  if (!bar) return;
  bar.classList.toggle("hidden", !items.length);
  bar.querySelectorAll(".pillb").forEach((p) => {
    const want = p.dataset.outcome;
    const on = want === batchLogFilter;
    p.classList.toggle("active", on);
    p.setAttribute("aria-pressed", String(on));
    p.querySelector("b").textContent = items.filter((h) => !want || (h.outcome || "void") === want).length;
    const name = p.querySelector("span");
    if (name) name.textContent = b.media === "cd" ? "Bad Picture" : "Bad Holo";
  });
  let shown = 0;
  $$("#batch-history [data-entry-row]").forEach((row) => {
    const hide = !!batchLogFilter && !row.classList.contains(`outcome-${batchLogFilter}`);
    row.classList.toggle("hidden", hide);
    if (!hide) shown++;
  });
  $("#batch-log-none")?.classList.toggle("hidden", !items.length || shown > 0);
  const counted = items.filter((h) => !h.uncounted).length;
  $("#batch-log-cap")?.classList.toggle("hidden", !(items.length >= 50 && b.burned_good + b.void_discs > counted));
}
$("#batch-log-filters")?.addEventListener("click", (e) => {
  const pill = e.target.closest?.(".pillb");
  if (!pill || !activeBatchData) return;
  batchLogFilter = pill.dataset.outcome;
  showBatchLogFilter(activeBatchData);
});

// Jump to one burn entry of the Disc Log: switch to the Batches tab, make its batch the active one when it is not
// (the Active Batch dropdown does the same; entry edits and the quick log only work on the active batch), then
// scroll to the row and flash it. A batch or entry that no longer exists only gives a toast.
let batchFocusEntryId = "";
async function openBatchEntry(batchId, entryId) {
  if (!batchId || !entryId) return;
  let store = null;
  try {
    const res = await fetch("/api/batches");
    if (res.ok) store = await res.json();
  } catch (_) { /* handled below */ }
  const b = (store?.batches || []).find((x) => x.id === batchId);
  if (!b || !(b.history || []).some((h) => h.id === entryId)) {
    toast("That burn entry is no longer in the batch log.", "warn");
    return;
  }
  if (store.active_id !== batchId) {
    const fd = new FormData();
    fd.append("batch_id", batchId);
    const r = await fetch("/api/batches/select", { method: "POST", body: fd });
    if (!r.ok) { toast("Could not switch to that batch.", "err"); return; }
    loadPresets();
    toast(`Active batch is now [${batchId}] ${b.name}.`);
  }
  batchFocusEntryId = entryId;
  switchTab("batches"); // loads the batch, which then calls focusBatchEntry
}
function focusBatchEntry() {
  const id = batchFocusEntryId;
  if (!id) return;
  batchFocusEntryId = "";
  if (batchLogFilter) { // the jump must land on a row that is shown
    batchLogFilter = "";
    showBatchLogFilter(activeBatchData);
  }
  const row = $(`#batch-history [data-entry-row="${CSS.escape(id)}"]`);
  if (!row) return;
  requestAnimationFrame(() => {
    row.scrollIntoView({ behavior: scrollBehavior(), block: "center" });
    row.classList.remove("settings-flash");
    void row.offsetWidth;
    row.classList.add("settings-flash");
    setTimeout(() => row.classList.remove("settings-flash"), 1800);
  });
}

// The Edit form belongs to the batch it was filled from, and saves only what was changed in it: a burn counted or a batch
// switched elsewhere meanwhile is not overwritten.
const BATCH_FIELDS = {
  name: "#batch-in-name", total: "#batch-in-total", burned_good: "#batch-in-good", void_discs: "#batch-in-void",
  in_drive: "#batch-in-drive", notes: "#batch-in-notes", media: "#batch-in-media", rewritable: "#batch-in-rewritable",
};
let batchFormBase = null; // { id, values } as last filled

function readBatchField(k) {
  const el = $(BATCH_FIELDS[k]);
  return k === "in_drive" ? String(!!el.checked) : el.value;
}

function fillBatchForm(b) {
  if (!b) return;
  const open = !$("#batch-edit-form").classList.contains("hidden");
  if (open && batchFormBase && batchFormBase.id !== b.id) return; // open for another batch: leave it alone
  const next = {
    name: b.name, total: String(b.total), burned_good: String(b.burned_good), void_discs: String(b.void_discs),
    in_drive: String(!!b.in_drive), notes: b.notes || "", media: b.media || "dvd", rewritable: b.rewritable ? "true" : "false",
  };
  const values = {};
  for (const k of Object.keys(BATCH_FIELDS)) {
    if (open && batchFormBase && readBatchField(k) !== batchFormBase.values[k]) { // typed: keep it
      values[k] = next[k];
      continue;
    }
    if (k === "media" || k === "rewritable") setSegValue(BATCH_FIELDS[k], next[k]);
    else if (k === "in_drive") $(BATCH_FIELDS[k]).checked = next[k] === "true";
    else $(BATCH_FIELDS[k]).value = next[k];
    values[k] = readBatchField(k);
  }
  batchFormBase = { id: b.id, values };
}

const QUICK_LOG_NAMES = { add_good: "good", add_void: "void", add_calibration: "calibration", add_bad: "bad hologram" };
async function batchAction(action) {
  const fd = new FormData();
  fd.append("action", action);
  const id = activeBatchData?.id;
  if (id) fd.append("batch_id", id); // the batch whose counts are on screen
  const name = action === "add_bad" && activeBatchData?.media === "cd" ? "bad picture" : QUICK_LOG_NAMES[action];
  setQuickLogDisabled(true); // a second tap would log a second disc
  try {
    const r = await fetch("/api/batch", { method: "POST", body: fd });
    if (!r.ok) throw new Error();
    toast(`Logged one ${name} disc${id ? ` in ${id}` : ""}. Remove it in Disc Log if that was wrong.`);
  } catch (_) {
    toast("Could not log the disc.", "err");
  }
  await loadBatch();
  setQuickLogDisabled(false);
}

$("#batch-pill")?.addEventListener("click", () => {
  switchTab("batches");
  window.scrollTo({ top: 0, behavior: scrollBehavior() });
});
$("#batch-select")?.addEventListener("change", async (e) => {
  if (!$("#batch-edit-form").classList.contains("hidden")) toggleBatchPanel(null); // it showed the batch left behind
  const fd = new FormData();
  fd.append("batch_id", e.target.value);
  const r = await fetch("/api/batches/select", { method: "POST", body: fd });
  if (!r.ok) await toastBatchError(r, "Could not switch to that batch");
  await loadBatch();
  loadPresets();
});
function toggleBatchPanel(which) {
  const newF = $("#batch-new-form"), editF = $("#batch-edit-form");
  const newB = $("#btn-batch-new"), editB = $("#btn-batch-edit");
  const showNew = which === "new" && newF.classList.contains("hidden");
  const showEdit = which === "edit" && editF.classList.contains("hidden");
  newF.classList.toggle("hidden", !showNew);
  editF.classList.toggle("hidden", !showEdit);
  newB?.classList.toggle("is-active", showNew);
  editB?.classList.toggle("is-active", showEdit);
  newB?.setAttribute("aria-expanded", String(showNew));
  editB?.setAttribute("aria-expanded", String(showEdit));
  // The New button lives in the command bar, away from its form: move focus into the form it opened.
  if (showNew) $("#batch-new-name")?.focus();
  if (showEdit) { // start from what the batch says now
    batchFormBase = null;
    fillBatchForm(activeBatchData);
    loadBatch(); // and pick up anything counted elsewhere; fields already typed in are kept
  }
}
// The New Batch form starts with the DVD name and count. Picking another disc kind swaps in that kind's defaults, but only
// while the name and count are still the last defaults shown: what the owner typed is never overwritten.
const BATCH_NEW_DEFAULTS = {
  dvd: { name: "Verbatim AZO DVD-R (MCC 03RG20)", total: "50" },
  bdr: { name: "BD-R spindle", total: "25" },
  cd: { name: "CD-R spindle", total: "10" },
};
let batchNewShown = "dvd";
$("#batch-new-media")?.addEventListener("change", (e) => {
  const kind = BATCH_NEW_DEFAULTS[e.target.value] ? e.target.value : "dvd";
  const prev = BATCH_NEW_DEFAULTS[batchNewShown];
  const next = BATCH_NEW_DEFAULTS[kind];
  const name = $("#batch-new-name"), total = $("#batch-new-total");
  if (name && name.value === prev.name) name.value = next.name;
  if (total && total.value === prev.total) total.value = next.total;
  batchNewShown = kind;
});
$("#btn-batch-new")?.addEventListener("click", () => toggleBatchPanel("new"));
$("#btn-batch-new-cancel")?.addEventListener("click", () => toggleBatchPanel(null));
$("#batch-new-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData();
  fd.append("name", $("#batch-new-name").value);
  fd.append("total", $("#batch-new-total").value);
  fd.append("code", $("#batch-new-code").value);
  fd.append("notes", $("#batch-new-notes").value);
  fd.append("media", $("#batch-new-media")?.value || "dvd");
  if ($("#batch-new-rewritable")?.value === "true") fd.append("rewritable", "true");
  // A blank disc is in the drive and no batch has its media ID: this batch is its spindle, so it keeps the media ID.
  const drv = window._lastDriveInfo;
  if (drv && drv.is_blank && !drv.no_disc && drv.mid && drv.batch_match === null) fd.append("from_drive", "true");
  const r = await fetch("/api/batches", { method: "POST", body: fd });
  if (!r.ok) return toastBatchError(r, "Could not create the batch"); // the form stays open
  const made = await r.json().catch(() => ({}));
  if (made.active_id) toast(`Batch created. Write ${made.active_id} on the spindle box.`);
  toggleBatchPanel(null);
  await loadBatch();
  loadPresets();
});

$("#btn-batch-good")?.addEventListener("click", () => batchAction("add_good"));
$("#btn-batch-void")?.addEventListener("click", () => batchAction("add_void"));
$("#btn-batch-cal")?.addEventListener("click", () => batchAction("add_calibration"));
$("#btn-batch-bad")?.addEventListener("click", () => batchAction("add_bad"));
$("#btn-batch-edit")?.addEventListener("click", () => toggleBatchPanel("edit"));
$("#btn-batch-cancel")?.addEventListener("click", () => toggleBatchPanel(null));
$("#btn-batch-archive")?.addEventListener("click", async () => {
  const id = batchFormBase?.id;
  if (!id || !(await archiveBatch(id, true))) return;
  toggleBatchPanel(null);
  await loadBatch();
  loadPresets();
  toast(`${id} is archived. The active batch is now ${activeBatchData.id}.`);
});
$("#btn-batch-restore")?.addEventListener("click", async () => {
  const id = $("#batch-archived-select")?.value;
  if (!id || !(await archiveBatch(id, false))) return;
  await loadBatch();
  toast(`${id} is back in the Active Batch list.`);
});
$("#batch-edit-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!batchFormBase) return;
  const changed = Object.keys(BATCH_FIELDS).filter((k) => readBatchField(k) !== batchFormBase.values[k]);
  if (changed.length) {
    const fd = new FormData();
    fd.append("batch_id", batchFormBase.id);
    changed.forEach((k) => fd.append(k, readBatchField(k)));
    const res = await send("/api/batch", { method: "POST", body: fd });
    if (!res.ok) {
      await showFailed(res, "Could not save the batch.");
      return; // the form stays open with what was typed
    }
  }
  toggleBatchPanel(null);
  loadBatch();
});

// ── Persistent Settings ──
const SETTINGS_LS_KEY = "holoburn_settings_v1";
const FACTORY_DEFAULTS = {
  burn_engine: "auto",
  burn_speed: 2,
  burn_dummy: false,
  burn_eject: true,
  show_all_presets: false,
  cal_burn_speed: 2,
  cal_timing_speed: "",
  cal_geo_speed: "",
  cal_preset_name: "",
  cal_quadratic: false,
  default_preset: "dvd-5-120mm",
  default_patterns: "ladder",
  cd_geo_mode: "auto",
  default_off_mode: "dark",
  default_detail: 0.05,
  default_distance: 40,
  default_coverage: "medium",
  default_views: 3,
  default_turn: 6,
  default_no_test: true,
  disc_grid_mm: 5,
  max_queued_jobs: 4,
  max_iso_storage_gb: 50,
  delete_iso_after_burn: false,
  iso_auto_clean: "never",
  rw_burn_approval: "ask",
  ui_theme: "dark",
  ui_scheme: "ultraviolet",
  console_default: "remember",
  default_tab: "projects",
  preview_quality: "medium",
  model_optimize_budget: 80000,
  ai_enabled: false,
  ai_image_provider: "openai",
  ai_3d_provider: "meshy",
};
let appSettings = { ...FACTORY_DEFAULTS };

const HOLO_SIZE_PRESETS = {
  small:  { large: false, width: 20,  move_x: 0, move_y: 0 },
  medium: { large: false, width: HOLO_DEFAULT_WIDTH, move_x: 0, move_y: 0 },
  large:  { large: true,  width: 65,  move_x: 0, move_y: 0 },
  upper:  { large: true,  width: 110, move_x: 0, move_y: -8 },
  full:   { large: true,  width: 116, move_x: 0, move_y: -30 },
  // Experimental: the engine's --full-disc, centred on the disc centre and covering the whole ring.
  whole:  { large: true,  width: 116, move_x: 0, move_y: 0, full_disc: true },
};

function isHoloFullDisc() {
  return $("#holo-full-disc-input")?.value === "true";
}

// Fit to Ring: the size and position follow the picture's shape until the user changes them.
function isHoloFitRing() {
  return $("#holo-fit-ring-input")?.value === "true";
}

function setHoloFitRing(on) {
  if ($("#holo-fit-ring-input")) $("#holo-fit-ring-input").value = on ? "true" : "false";
  $("#holo-fit-ring-note")?.classList.toggle("hidden", !on);
}

// Write the fitted size into the fields; the server works out the same values when it builds.
function syncHoloFitRing() {
  const form = $("#form-hologram");
  if (!form || !isHoloFitRing()) return;
  const v = getHoloFormVals();
  const fit = ringPlacement(v.mode === "model" ? 1 : holoViewPicture(v, 0)?.aspect || 1, v.vertical);
  let changed = false;
  for (const [name, val] of Object.entries(fit)) {
    const el = form.querySelector(`[name="${name}"]`);
    if (el && el.value !== String(val)) { el.value = String(val); changed = true; }
  }
  if ($("#holo-large-input")) $("#holo-large-input").value = "true";
  if (changed) updateHoloDrawerSummaries();
}

// Whole Disc: one copy, no tiling and no test tile, as the server and the engine force them. Grey those out.
function syncHoloFullDiscUI() {
  const full = isHoloFullDisc();
  $("#holo-full-disc-note")?.classList.toggle("hidden", !full);
  const panel = $("#holo-tiling-panel");
  if (panel) {
    panel.classList.toggle("is-inactive", full);
    panel.inert = full;
  }
  window.syncHoloSymmetryUI?.(); // the Tiling chip
  window.syncHoloMoveRange?.();
  const addTest = $("#holo-add-test");
  if (addTest) {
    addTest.disabled = full;
    addTest.closest(".check-control-box")?.classList.toggle("is-inactive", full);
  }
}

function setCoverageCardActive(containerSel, presetKey) {
  $$( `${containerSel} .cov-card` ).forEach((btn) => {
    const on = btn.dataset.cov === presetKey;
    btn.classList.toggle("active", on);
    if (btn.hasAttribute("aria-checked")) btn.setAttribute("aria-checked", on ? "true" : "false");
  });
}

// Settings > Defaults: the coverage cards write a hidden input that the settings code reads.
function setDefaultCoverage(presetKey) {
  const input = $("#set-default-coverage");
  if (!input) return;
  input.value = presetKey;
  setCoverageCardActive("#set-default-coverage-cards", presetKey);
}

document.addEventListener("click", (e) => {
  const btn = e.target.closest("#set-default-coverage-cards .cov-card");
  if (!btn) return;
  setDefaultCoverage(btn.dataset.cov);
  $("#set-default-coverage").dispatchEvent(new Event("change", { bubbles: true }));
});

function _drawerChipHtml(items) {
  return items
    .map(({ text, active }) => `<span class="drawer-chip${active ? " is-active" : ""}">${escapeHtml(text)}</span>`)
    .join("");
}

function detectHoloCoveragePreset() {
  const form = $("#form-hologram");
  if (!form) return "medium";
  if (isHoloFitRing()) return "ring";
  const w = parseFloat(form.querySelector('[name="width"]')?.value || String(HOLO_DEFAULT_WIDTH));
  const x = parseFloat(form.querySelector('[name="move_x"]')?.value || "0");
  const y = parseFloat(form.querySelector('[name="move_y"]')?.value || "0");
  const full = isHoloFullDisc();
  for (const [k, base] of Object.entries(HOLO_SIZE_PRESETS)) {
    if (!!base.full_disc !== full) continue;
    const cfg = parallaxPlacement("#form-hologram", base);
    if (Math.abs(w - cfg.width) < 0.05 && Math.abs(x - cfg.move_x) < 0.05 && Math.abs(y - cfg.move_y) < 0.05) {
      return k;
    }
  }
  return "custom";
}

function updateHoloDrawerSummaries() {
  const form = $("#form-hologram");
  if (!form) return;

  // 1) Custom Optics summary chips
  const optEl = $("#holo-optics-summary");
  if (optEl) {
    const p = $("#holo-patterns-input")?.value || "ladder";
    const o = $("#holo-offmode-input")?.value || "dark";
    const d = $("#holo-detail-input")?.value || "0.05";
    const isCustomOpt = !!$("#holo-optics-cards .choice-card[data-optics='custom'].active");
    const pLbl = p === "classic" ? "Classic" : "Ladder";
    const oLbl = o === "fixed" ? "Fixed" : o === "mix" ? "Mixed" : "Darkest";
    const dNum = Number(d);
    const dLbl = dNum >= 0.18 ? "Coarse" : dNum >= 0.09 ? "Normal" : "Fine";
    optEl.innerHTML = _drawerChipHtml([
      { text: pLbl, active: isCustomOpt },
      ...(isBdrPresetId(form.querySelector('[name="preset"]')?.value || "") ? [] : [{ text: oLbl, active: isCustomOpt }]),
      { text: dLbl, active: isCustomOpt },
    ]);
  }

  // 2) Manual Coordinates summary chips
  const coordEl = $("#holo-coords-summary");
  if (coordEl) {
    const w = parseFloat(form.querySelector('[name="width"]')?.value || String(HOLO_DEFAULT_WIDTH)) || HOLO_DEFAULT_WIDTH;
    const x = parseFloat(form.querySelector('[name="move_x"]')?.value || "0") || 0;
    const y = parseFloat(form.querySelector('[name="move_y"]')?.value || "0") || 0;
    const fmt = (n) => (Number.isInteger(n) ? String(n) : String(Math.round(n * 10) / 10));
    const isCustomCov = !!$("#holo-coverage-cards .cov-card[data-cov='custom'].active");
    coordEl.innerHTML = _drawerChipHtml([
      { text: `${fmt(w)} mm`, active: isCustomCov },
      { text: `X ${fmt(x)}`, active: isCustomCov && x !== 0 },
      { text: `Y ${fmt(y)}`, active: isCustomCov && y !== 0 },
    ]);
  }

  // 3) Stereo & Alignment summary chips
  const stereoEl = $("#holo-stereo-summary");
  if (stereoEl) {
    const swap = !!form.querySelector('[name="swap"]')?.checked;
    const addTest = !!$("#holo-add-test")?.checked;
    const chips = [];
    if (swap) chips.push({ text: "Swapped L/R", active: true });
    if (addTest) chips.push({ text: "+Test tile", active: true });
    if (!chips.length) chips.push({ text: "Standard L/R", active: false });
    stereoEl.innerHTML = _drawerChipHtml(chips);
  }
}

function updateTiltDrawerSummaries() {
  const form = $("#form-tilt");
  if (!form) return;

  const shadeEl = $("#tilt-shading-summary");
  if (shadeEl) {
    const bdr = mediaKindForForm(form) === "bdr"; // no gratings to override there
    const g = (form.querySelector('[name="gratings"]')?.value || "").trim();
    const t = (form.querySelector('[name="threshold"]')?.value || "").trim();
    const isCustomShade = !!$("#tilt-shading-cards .choice-card[data-shade='custom'].active");
    shadeEl.innerHTML = _drawerChipHtml([
      ...(bdr ? [] : [{ text: g ? `Gratings ${g}` : "Auto gratings", active: Boolean(g) }]),
      { text: t === "" ? "Dither" : `Cutoff ${t}`, active: isCustomShade || (t !== "" && t !== "0.5" && t !== "0.3") },
    ]);
  }

  const coordEl = $("#tilt-coords-summary");
  if (coordEl) {
    const w = parseFloat(form.querySelector('[name="width"]')?.value || "116") || 116;
    const x = parseFloat(form.querySelector('[name="move_x"]')?.value || "0") || 0;
    const y = parseFloat(form.querySelector('[name="move_y"]')?.value || "-41") || 0;
    const rot = parseFloat(form.querySelector('[name="rotate"]')?.value || "0") || 0;
    const fmt = (n) => (Number.isInteger(n) ? String(n) : String(Math.round(n * 10) / 10));
    const isCustomCov = !!$("#tilt-coverage-cards .cov-card[data-cov='custom'].active");
    coordEl.innerHTML = _drawerChipHtml([
      { text: `${fmt(w)} mm`, active: isCustomCov },
      { text: `X ${fmt(x)}`, active: isCustomCov && x !== 0 },
      { text: `Y ${fmt(y)}`, active: isCustomCov },
      { text: `${fmt(rot)}°`, active: rot !== 0 },
    ]);
  }
}

function applyHoloSizePreset(presetKey) {
  const form = $("#form-hologram");
  if (!form) return;
  const sizeSel = $("#size-preset-select");
  const largeIn = $("#holo-large-input");
  const cfg = HOLO_SIZE_PRESETS[presetKey] && parallaxPlacement("#form-hologram", HOLO_SIZE_PRESETS[presetKey]);
  if (sizeSel) sizeSel.value = presetKey;
  setCoverageCardActive("#holo-coverage-cards", presetKey);
  setHoloFitRing(presetKey === "ring");
  if (presetKey === "ring") {
    if ($("#holo-full-disc-input")) $("#holo-full-disc-input").value = "false";
    syncHoloFullDiscUI();
    syncHoloFitRing();
  }
  if (!cfg) {
    updateHoloDrawerSummaries();
    return;
  }
  if (largeIn) largeIn.value = cfg.large ? "true" : "false";
  if ($("#holo-full-disc-input")) $("#holo-full-disc-input").value = cfg.full_disc ? "true" : "false";
  syncHoloFullDiscUI();
  const wIn = form.querySelector('[name="width"]');
  const xIn = form.querySelector('[name="move_x"]');
  const yIn = form.querySelector('[name="move_y"]');
  if (wIn) wIn.value = String(cfg.width);
  if (xIn) xIn.value = String(cfg.move_x);
  if (yIn) yIn.value = String(cfg.move_y);
  updateHoloDrawerSummaries();
}

function applySettings(raw, { applyToGenerators = false, applyConsole = false } = {}) {
  if (!raw) return;
  const prevShowAll = !!appSettings.show_all_presets;
  const s = { ...appSettings, ...raw };
  appSettings = s;
  if (typeof syncGratingPairUI === "function") setTimeout(syncGratingPairUI, 0);
  if ($("#set-show-all-presets")) $("#set-show-all-presets").checked = !!s.show_all_presets;
  if (prevShowAll !== !!s.show_all_presets && presetsById.size) setTimeout(() => loadPresets(), 0);

  // Burn controls (in #tab-settings)
  if (s.burn_engine && $("#burn-engine")) $("#burn-engine").value = s.burn_engine;
  if (s.burn_speed != null) showSavedSpeed($("#burn-speed"), s.burn_speed);
  if (typeof s.burn_dummy === "boolean" && $("#burn-dummy")) $("#burn-dummy").checked = !!s.mock && s.burn_dummy;
  syncTestBurnUI();
  if (typeof s.burn_eject === "boolean" && $("#burn-eject")) $("#burn-eject").checked = s.burn_eject;

  // Calibration controls (Tab 1 + Tab 7)
  if (s.cal_burn_speed != null) {
    showSavedSpeed($("#cal-burn-speed"), s.cal_burn_speed);
    showSavedSpeed($("#set-cal-burn-speed"), s.cal_burn_speed, true);
  }
  if (s.cal_timing_speed != null) {
    if ($("#cal-timing-speed")?.dataset.cd === "1") $("#cal-timing-speed").dataset.dvd = s.cal_timing_speed; // a CD has its own
    else if ($("#cal-timing-speed")) $("#cal-timing-speed").value = s.cal_timing_speed;
    if ($("#set-cal-timing-speed")) $("#set-cal-timing-speed").value = s.cal_timing_speed;
  }
  if (s.cal_geo_speed != null) {
    if ($("#cal-geo-speed")?.dataset.cd === "1") $("#cal-geo-speed").dataset.dvd = s.cal_geo_speed;
    else if ($("#cal-geo-speed")) $("#cal-geo-speed").value = s.cal_geo_speed;
    if ($("#set-cal-geo-speed")) $("#set-cal-geo-speed").value = s.cal_geo_speed;
  }
  if (s.cal_preset_name != null) {
    if ($("#cal-preset-name")) $("#cal-preset-name").value = s.cal_preset_name;
    if ($("#set-cal-preset-name")) $("#set-cal-preset-name").value = s.cal_preset_name;
  }
  if (typeof s.cal_quadratic === "boolean") {
    if ($("#cal-quadratic")) $("#cal-quadratic").checked = s.cal_quadratic;
    if ($("#set-cal-quadratic")) $("#set-cal-quadratic").checked = s.cal_quadratic;
  }

  // Settings tab generator default inputs
  if (s.default_preset && $("#set-default-preset") && [...$("#set-default-preset").options].some((o) => o.value === s.default_preset)) {
    $("#set-default-preset").value = s.default_preset;
  }
  if (s.default_patterns) setSegValue("#set-default-patterns", s.default_patterns);
  if (s.cd_geo_mode && $("#set-cd-geo-mode")) $("#set-cd-geo-mode").value = s.cd_geo_mode;
  if (s.default_off_mode) setSegValue("#set-default-off-mode", s.default_off_mode);
  if (s.default_detail != null) setSegValue("#set-default-detail", String(Number(s.default_detail)));
  if (s.default_distance != null && $("#set-default-distance")) $("#set-default-distance").value = String(s.default_distance);
  if (s.default_coverage) setDefaultCoverage(s.default_coverage);
  if (s.default_views != null && $("#set-default-views")) $("#set-default-views").value = String(s.default_views);
  if (s.default_turn != null && $("#set-default-turn")) $("#set-default-turn").value = String(s.default_turn);
  if (s.disc_grid_mm != null && $("#set-disc-grid")) $("#set-disc-grid").value = String(s.disc_grid_mm);
  if (s.max_queued_jobs != null && $("#set-max-queued-jobs")) $("#set-max-queued-jobs").value = String(s.max_queued_jobs);
  if (s.max_iso_storage_gb != null && $("#set-max-iso-storage")) $("#set-max-iso-storage").value = String(s.max_iso_storage_gb);
  if (typeof s.delete_iso_after_burn === "boolean" && $("#set-delete-iso-after-burn")) $("#set-delete-iso-after-burn").checked = s.delete_iso_after_burn;
  if ($("#set-iso-auto-clean")) $("#set-iso-auto-clean").value = ["always", "ask", "never"].includes(s.iso_auto_clean) ? s.iso_auto_clean : "never";
  if ($("#set-rw-burn-approval")) $("#set-rw-burn-approval").value = s.rw_burn_approval === "never" ? "never" : "ask";
  if (typeof s.default_no_test === "boolean" && $("#set-default-add-test")) $("#set-default-add-test").checked = !s.default_no_test;
  if (s.console_default && $("#set-console-default")) $("#set-console-default").value = s.console_default;
  if (s.default_tab && $("#set-default-tab")) $("#set-default-tab").value = s.default_tab;
  if (s.preview_quality && $("#set-preview-quality")) $("#set-preview-quality").value = s.preview_quality;
  if (s.model_optimize_budget && $("#set-optimize-budget")) $("#set-optimize-budget").value = String(s.model_optimize_budget);
  if (s.depth_engine && $("#set-depth-engine")) $("#set-depth-engine").value = s.depth_engine;
  if (s.depth_engine && $("#lib-depth-ai-engine")) $("#lib-depth-ai-engine").value = s.depth_engine;
  if (s.hf_api_token != null && $("#set-hf-api-token")) $("#set-hf-api-token").value = s.hf_api_token;
  if (typeof s.ai_enabled === "boolean" && $("#set-ai-enabled")) $("#set-ai-enabled").checked = s.ai_enabled;
  [
    ["ai_image_provider", "#set-ai-image-provider"], ["ai_image_model", "#set-ai-image-model"],
    ["ai_image_api_key", "#set-ai-image-key"], ["ai_image_endpoint", "#set-ai-image-endpoint"],
    ["ai_3d_provider", "#set-ai-3d-provider"], ["ai_3d_model", "#set-ai-3d-model"],
    ["ai_3d_api_key", "#set-ai-3d-key"], ["ai_3d_endpoint", "#set-ai-3d-endpoint"],
  ].forEach(([k, sel]) => { if (s[k] != null && $(sel)) $(sel).value = String(s[k]); });
  syncAiSettingsUI();
  applyThemeAndScheme(s.ui_theme || "dark", s.ui_scheme || "ultraviolet");

  if (applyConsole && s.console_default) {
    applyConsoleDefault(s.console_default);
  }

  if (applyToGenerators) {
    const hf = $("#form-hologram");
    if (hf && !projectsState?.shown?.hologram) {
      if (s.default_patterns) setSegValue("#holo-patterns-input", s.default_patterns, false);
      if (s.default_off_mode) setSegValue("#holo-offmode-input", s.default_off_mode, false);
      if (s.default_detail != null) setSegValue("#holo-detail-input", String(Number(s.default_detail)), false);
      if (s.default_distance != null && $("#holo-distance-range")) {
        $("#holo-distance-range").value = String(s.default_distance);
        if ($("#holo-distance-val")) $("#holo-distance-val").textContent = `${Math.round(Number(s.default_distance))} cm`;
      }
      if (s.default_views != null) {
        if (hf.querySelector('[name="views"]')) hf.querySelector('[name="views"]').value = String(s.default_views);
        if (hf.querySelector('[name="views_depth"]')) hf.querySelector('[name="views_depth"]').value = String(s.default_views);
      }
      if (s.default_turn != null && hf.querySelector('[name="turn"]')) hf.querySelector('[name="turn"]').value = String(s.default_turn);
      if (typeof s.default_no_test === "boolean") {
        if ($("#holo-add-test")) $("#holo-add-test").checked = !s.default_no_test;
        if ($("#holo-no-test-input")) $("#holo-no-test-input").value = s.default_no_test ? "true" : "false";
      }
      if (s.default_coverage) applyHoloSizePreset(s.default_coverage);
      window.syncHoloOpticsUI?.();
      window.syncHoloSymmetryUI?.();
      updateHoloDrawerSummaries();
    }
    if (s.default_preset) {
      // The active batch's calibrated preset beats the global default (see loadPresets).
      const want = batchCalibratedPreset || s.default_preset;
      $$(".preset-select").forEach((sel) => {
        if (sel.id !== "set-default-preset" && sel.dataset.userChanged !== "1") {
          if ([...sel.options].some((o) => o.value === want)) sel.value = want;
          else if ([...sel.options].some((o) => o.value === s.default_preset)) sel.value = s.default_preset;
        }
      });
    }
    scheduleHoloPreview();
  }
  if (typeof window.syncFieldResets === "function") window.syncFieldResets();

  updateActiveBurnSummary();
}

function collectSettingsFromUI() {
  return {
    burn_engine: pickedBurnEngine(),
    // only a speed the owner picked for a DVD or BD-R is saved, not one the menu fell back to
    burn_speed: Number(($("#burn-speed")?.dataset.picked === "1" && $("#burn-speed").value) || appSettings.burn_speed || 2),
    burn_dummy: mockMode() && !!$("#burn-dummy")?.checked,
    burn_eject: $("#burn-eject") ? $("#burn-eject").checked : true,
    show_all_presets: $("#set-show-all-presets") ? $("#set-show-all-presets").checked : !!appSettings.show_all_presets,
    cal_burn_speed: Number($("#set-cal-burn-speed")?.value || appSettings.cal_burn_speed || 2),
    cal_timing_speed: $("#set-cal-timing-speed")?.value ?? ($("#cal-timing-speed")?.dataset.cd === "1" ? $("#cal-timing-speed").dataset.dvd : $("#cal-timing-speed")?.value) ?? "",
    cal_geo_speed: $("#set-cal-geo-speed")?.value ?? ($("#cal-geo-speed")?.dataset.cd === "1" ? $("#cal-geo-speed").dataset.dvd : $("#cal-geo-speed")?.value) ?? "",
    cal_preset_name: $("#set-cal-preset-name")?.value ?? $("#cal-preset-name")?.value ?? "",
    cal_quadratic: $("#set-cal-quadratic") ? $("#set-cal-quadratic").checked : !!$("#cal-quadratic")?.checked,
    default_preset: $("#set-default-preset")?.value || appSettings.default_preset || "dvd-5-120mm",
    default_patterns: $("#set-default-patterns")?.value || "ladder",
    cd_geo_mode: $("#set-cd-geo-mode")?.value || "auto",
    default_off_mode: $("#set-default-off-mode")?.value || "dark",
    default_detail: Number($("#set-default-detail")?.value || 0.05),
    default_distance: Number($("#set-default-distance")?.value || 40),
    default_coverage: $("#set-default-coverage")?.value || "medium",
    default_views: Number($("#set-default-views")?.value || 3),
    default_turn: Number($("#set-default-turn")?.value || 6),
    disc_grid_mm: Math.max(1, Math.min(20, Number($("#set-disc-grid")?.value || 5) || 5)),
    max_queued_jobs: limitSetting("#set-max-queued-jobs", 4),
    max_iso_storage_gb: limitSetting("#set-max-iso-storage", 50),
    delete_iso_after_burn: !!$("#set-delete-iso-after-burn")?.checked,
    iso_auto_clean: $("#set-iso-auto-clean")?.value || "never",
    rw_burn_approval: $("#set-rw-burn-approval")?.value === "never" ? "never" : "ask",
    default_no_test: $("#set-default-add-test") ? !$("#set-default-add-test").checked : true,
    ui_theme: $("#set-ui-theme")?.value || document.documentElement.dataset.theme || "dark",
    ui_scheme: $("#set-ui-scheme")?.value || document.documentElement.dataset.scheme || "ultraviolet",
    console_default: $("#set-console-default")?.value || "remember",
    default_tab: $("#set-default-tab")?.value || "projects",
    preview_quality: $("#set-preview-quality")?.value || "medium",
    model_optimize_budget: Number($("#set-optimize-budget")?.value || 80000),
    depth_engine: $("#set-depth-engine")?.value || "auto",
    hf_api_token: ($("#set-hf-api-token")?.value || "").trim(),
    ...collectAiSettingsFromUI(),
  };
}

function collectAiSettingsFromUI() {
  if (!$("#set-ai-enabled")) return {};
  return {
    ai_enabled: !!$("#set-ai-enabled").checked,
    ai_image_provider: $("#set-ai-image-provider")?.value || "openai",
    ai_image_api_key: ($("#set-ai-image-key")?.value || "").trim(),
    ai_image_model: ($("#set-ai-image-model")?.value || "").trim(),
    ai_image_endpoint: ($("#set-ai-image-endpoint")?.value || "").trim(),
    ai_3d_provider: $("#set-ai-3d-provider")?.value || "meshy",
    ai_3d_api_key: ($("#set-ai-3d-key")?.value || "").trim(),
    ai_3d_model: ($("#set-ai-3d-model")?.value || "").trim(),
    ai_3d_endpoint: ($("#set-ai-3d-endpoint")?.value || "").trim(),
  };
}

// A limit box: 0 means no limit, an empty or wrong entry falls back to the default.
function limitSetting(sel, fallback) {
  const raw = $(sel)?.value;
  const n = Math.floor(Number(raw));
  return raw === "" || raw == null || !Number.isFinite(n) || n < 0 ? fallback : n;
}

function syncAiSettingsUI() {
  const on = !!$("#set-ai-enabled")?.checked;
  $("#set-ai-fields")?.classList.toggle("hidden", !on);
  $("#set-ai-image-endpoint-wrap")?.classList.toggle("hidden", $("#set-ai-image-provider")?.value !== "custom");
  $("#set-ai-3d-endpoint-wrap")?.classList.toggle("hidden", $("#set-ai-3d-provider")?.value !== "custom");
  // The folded sections still say which provider is picked.
  ["image", "3d"].forEach((k) => {
    const chip = $(`#set-ai-${k}-summary`);
    const name = $(`#set-ai-${k}-provider`)?.selectedOptions?.[0]?.textContent || "";
    if (chip) chip.textContent = name.replace(/\s*\(.*\)$/, "");
  });
}

let aiStatus = { enabled: false };
async function refreshAiStatus() {
  try {
    const res = await fetch("/api/ai/status");
    if (res.ok) aiStatus = await res.json();
  } catch (e) {}
  const badge = $("#set-ai-status-badge");
  if (badge) {
    const ready = aiStatus.enabled && (aiStatus.image_configured || aiStatus.mesh_configured);
    badge.textContent = !aiStatus.enabled ? "Disabled" : ready ? "Ready" : "Needs keys";
  }
  syncLibAiGate();
  return aiStatus;
}

async function loadSettings() {
  let cachedConsole = null;
  let cachedTab = null;
  try {
    const rawCached = localStorage.getItem(SETTINGS_LS_KEY);
    if (rawCached) {
      const parsed = JSON.parse(rawCached);
      if (parsed && parsed.console_default) cachedConsole = parsed.console_default;
      if (parsed && parsed.default_tab) cachedTab = parsed.default_tab;
      applySettings(parsed, { applyToGenerators: true, applyConsole: true });
    }
  } catch (e) {}
  try {
    const res = await fetch("/api/settings");
    if (res.ok) {
      const { damaged_copy: damagedCopy, ...s } = await res.json();
      if (damagedCopy) toast(`settings.json is damaged, so HoloBurn uses the default settings. A copy is kept in the data folder as ${damagedCopy}.`, "error", null, true);
      const merged = { ...FACTORY_DEFAULTS, ...s };
      if (cachedConsole && !s.console_default) merged.console_default = cachedConsole;
      if (cachedTab) merged.default_tab = cachedTab;
      applySettings(merged, { applyToGenerators: true, applyConsole: true });
      try { localStorage.setItem(SETTINGS_LS_KEY, JSON.stringify(merged)); } catch (e) {}
    }
  } catch (e) {}
}

// ── Render worker settings (M4.4) ──
let rwStudioRef = "";

function rwBadge(state, text) {
  const b = $("#rw-status-badge");
  if (!b) return;
  b.textContent = text;
  b.classList.toggle("holo", state === "ok");
  b.classList.toggle("warn", state === "warn");
}

// Shows or clears "Worker is out of date", from an answer of /api/render-worker/test
function rwOutdated(d) {
  const old = !!(d && d.ok && d.out_of_date);
  $("#rw-outdated").hidden = !old;
  if (old) rwBadge("warn", "Out of date");
}

// Asked when Settings is opened, so an old worker shows without pressing Test Connection
async function checkRwBuild() {
  if (!$("#rw-enabled").checked || !$("#rw-url").value.trim()) return;
  try {
    const res = await fetch("/api/render-worker/test", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    });
    rwOutdated(await res.json());
  } catch (e) {}
}

let rwTokenSaved = false; // the server holds a token: replacing it asks first

// "Enabled" only when the worker can actually be used: without an address or a token every job runs here.
function rwConfigBadge(c) {
  const missing = c.enabled && (!c.url ? "No URL" : !c.token_set ? "No token" : "");
  if (missing) rwBadge("warn", missing);
  else rwBadge(c.enabled ? "ok" : "", c.enabled ? "Enabled" : "Disabled");
}

// A result line that reads as a failure when it is one.
function setTestStatus(out, text, failed = false) {
  if (!out) return;
  out.textContent = text;
  out.classList.toggle("failed", failed);
}

async function loadRenderWorkerSettings() {
  if (!$("#rw-url")) return;
  try {
    const res = await fetch("/api/render-worker/config");
    if (!res.ok) return;
    const c = await res.json();
    rwStudioRef = c.studio_holostudio3d_ref || "";
    $("#rw-enabled").checked = !!c.enabled;
    $("#rw-url").value = c.url || "";
    $("#rw-token").type = "password";
    $("#rw-token").value = c.token_masked || "";
    $("#rw-token-hint").textContent = c.token_set
      ? "A token is saved. Only a newly generated token can be copied. Leave the field as shown to keep it, or paste or generate a new one."
      : "No token yet. Generate one here, then start the worker with the same value in HOLOBURN_WORKER_TOKEN.";
    $("#btn-rw-copy").disabled = true;
    rwTokenSaved = !!c.token_set;
    rwConfigBadge(c);
    if ($("#tab-settings").classList.contains("active")) checkRwBuild();
  } catch (e) {}
}

async function saveRenderWorkerSettings() {
  const body = {
    enabled: !!$("#rw-enabled").checked,
    url: $("#rw-url").value.trim(),
    token: $("#rw-token").value.trim(),
  };
  const res = await fetch("/api/render-worker/config", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!res.ok) {
    const d = await res.json().catch(() => ({}));
    setTestStatus($("#rw-test-status"), d.detail || "Save failed", true);
    return false;
  }
  const c = await res.json();
  rwTokenSaved = !!c.token_set;
  rwConfigBadge(c);
  rwOutdated(null); // the address or token may now name another worker
  checkRwBuild();
  return true;
}

// Setup snippets (M4.5): fetched only while the disclosure is open, so the token never loads with the page.
let rwSetup = null;
let rwSetupFmt = "docker_run";

function renderRwSetup() {
  const ta = $("#rw-setup-snippet");
  if (!ta) return;
  $("#rw-setup-error").hidden = true;
  const notes = $("#rw-setup-notes");
  notes.replaceChildren();
  if (!rwSetup) { ta.value = ""; return; }
  ta.value = rwSetup[rwSetupFmt] || "";
  const items = rwSetup.token_set ? [] : ['No token yet: press "Generate Token" above and the snippet fills in.'];
  items.push(...(rwSetup.notes || []));
  items.forEach((n) => { const li = document.createElement("li"); li.textContent = n; notes.appendChild(li); });
}

async function loadRwSetup() {
  const d = $("#rw-setup");
  if (!d || !d.open) return;
  const name = ($("#rw-setup-name").value.trim() || "desktop");
  const err = $("#rw-setup-error");
  try {
    const res = await fetch("/api/render-worker/setup?name=" + encodeURIComponent(name), { headers: { "X-HoloBurn-UI": "1" } });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      rwSetup = null;
      renderRwSetup();
      err.textContent = body.detail || "Could not load the setup snippet";
      err.hidden = false;
      return;
    }
    rwSetup = body;
    renderRwSetup();
  } catch (e) {
    err.textContent = "Could not load the setup snippet";
    err.hidden = false;
  }
}

// Find workers (M4.6): HoloBurn scans a /24 on request. "Use" saves the address and tests it.
const RW_BADGES = {
  true: ["ok", "Answers as paired"],
  false: ["warn", "Different token"],
  null: ["", "No token saved in HoloBurn"],
};

function renderRwFound(d) {
  const list = $("#rw-found");
  const status = $("#rw-find-status");
  list.replaceChildren();
  const ws = d.workers || [];
  status.hidden = false;
  if (!ws.length) {
    status.textContent = `No workers found on ${d.subnet}. Is the worker running, and is port 8766 open in the PC's firewall?`;
    return;
  }
  status.textContent = `Found ${ws.length} on ${d.subnet} in ${(d.took_ms / 1000).toFixed(1)} s${d.partial ? " (scan cut off at 10 s; results may be incomplete)" : ""}.`;
  ws.forEach((w) => {
    const li = document.createElement("li");
    const main = document.createElement("div");
    main.className = "rw-found-main";
    const nm = document.createElement("span");
    nm.className = "rw-found-name";
    nm.textContent = (w.name || "Worker (older version)") + (w.version ? ` · v${w.version}` : "") + (w.current ? " · current" : "");
    const url = document.createElement("span");
    url.className = "rw-found-url";
    url.textContent = w.url;
    main.append(nm, url);
    const [cls, label] = w.legacy ? ["warn", "Update this worker to pair"] : RW_BADGES[w.paired];
    const badge = document.createElement("span");
    badge.className = "badge" + (cls ? " " + cls : "");
    badge.textContent = label;
    const use = document.createElement("button");
    use.type = "button";
    use.className = "btn secondary small";
    use.textContent = "Use";
    use.addEventListener("click", async () => {
      if ((w.paired !== true || w.legacy) && !(await confirmDialog({
        title: "Use a Worker That Is Not Paired?",
        alertHtml: `The worker at <strong>${escapeHtml(w.url)}</strong> did not show that it has your token. Use it only if you know this is your PC's address.`,
        details: "HoloBurn sends it your saved token now, and your models and pictures with later builds.",
        okText: "Use Worker",
      }))) return;
      $("#rw-url").value = w.url;
      $("#rw-enabled").checked = true; // there is no Save button here, so Use turns the worker on
      if (await saveRenderWorkerSettings()) { loadRwSetup(); $("#btn-rw-test").click(); }
    });
    li.append(main, badge, use);
    if (w.paired === false && !w.legacy) {
      const h = document.createElement("p");
      h.className = "rw-found-hint";
      h.textContent = "Recreate it with the snippet below, or paste its token";
      li.appendChild(h);
    }
    list.appendChild(li);
  });
}

async function findRwWorkers() {
  const btn = $("#btn-rw-find");
  const err = $("#rw-find-error");
  const subnet = $("#rw-subnet").value.trim();
  err.hidden = true;
  btn.disabled = true;
  btn.textContent = "Scanning…";
  $("#rw-find-status").hidden = true;
  $("#rw-found").replaceChildren();
  try {
    try { localStorage.setItem("hd.rw.subnet", subnet); } catch (e) {}
    const res = await fetch("/api/render-worker/discover", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(subnet ? { subnet } : {}),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) { err.textContent = d.detail || "Scan failed"; err.hidden = false; return; }
    renderRwFound(d);
  } catch (e) {
    err.textContent = "Scan failed";
    err.hidden = false;
  } finally {
    btn.disabled = false;
    btn.textContent = "Find Workers on My Network";
  }
}

function bindRenderWorkerSettings() {
  if (!$("#rw-url") || $("#rw-url").dataset.bound) return;
  $("#rw-url").dataset.bound = "1";
  try { $("#rw-subnet").value = localStorage.getItem("hd.rw.subnet") || ""; } catch (e) {}
  $("#btn-rw-find").addEventListener("click", findRwWorkers);
  ["#rw-enabled", "#rw-url"].forEach((sel) =>
    $(sel).addEventListener("change", async () => { await saveRenderWorkerSettings(); loadRwSetup(); }));
  $("#rw-token").addEventListener("change", async () => {
    if (await saveRenderWorkerSettings()) { loadRenderWorkerSettings(); loadRwSetup(); }
  });
  $("#btn-rw-generate").addEventListener("click", async () => {
    if (rwTokenSaved && !(await confirmDialog({
      title: "Replace the Worker Token?",
      alertHtml: "The worker stops working until it is restarted with the new token.",
      okText: "Replace Token",
      danger: true,
    }))) return;
    const a = new Uint8Array(24);
    crypto.getRandomValues(a);
    const tok = [...a].map((x) => x.toString(16).padStart(2, "0")).join("");
    $("#rw-token").type = "text";
    $("#rw-token").value = tok;
    $("#btn-rw-copy").disabled = false;
    if (!(await saveRenderWorkerSettings())) return;
    $("#rw-token-hint").textContent = "New token saved. Copy it now: after a reload only the last 4 characters are shown.";
    loadRwSetup();
  });
  $("#btn-rw-copy").addEventListener("click", async () => {
    const v = $("#rw-token").value;
    if (!v || v.includes("•")) return;
    try { await navigator.clipboard.writeText(v); setTestStatus($("#rw-test-status"), "Token copied"); } catch (e) { $("#rw-token").select(); }
  });
  $("#btn-rw-test").addEventListener("click", async () => {
    const out = $("#rw-test-status");
    const btn = $("#btn-rw-test");
    btn.disabled = true;
    setTestStatus(out, "Testing…");
    try {
      const res = await fetch("/api/render-worker/test", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: $("#rw-url").value.trim(), token: $("#rw-token").value.trim() }),
      });
      const d = await res.json();
      if (!d.ok) { setTestStatus(out, `Failed: ${d.error || "Test failed"}`, true); rwBadge("warn", "Unreachable"); rwOutdated(d); return; }
      const cli = Object.entries(d.cli || {}).map(([k, v]) => `${k} ${v}`).join(", ");
      out.textContent = `Connected: ${d.name} · ${d.threads} threads · ${cli} · ${d.zstd ? "zstd" : "no zstd"}${d.busy ? " · busy" : ""} · ${d.latency_ms} ms`;
      if (rwStudioRef && d.holostudio3d_ref && rwStudioRef !== d.holostudio3d_ref) {
        out.textContent += ` · The worker runs a different HoloStudio3D build (${d.holostudio3d_ref.slice(0, 7)} vs ${rwStudioRef.slice(0, 7)}); outputs may differ`;
      }
      const ops = d.ops || {};
      const off = [["mesh-views", "model renders"], ["splat-views", "splat renders"], ["depth-map", "depth"]].filter(([k]) => ops[k] !== "ok");
      if (off.length) {
        const old = off.some(([k]) => ops[k] === "different");
        out.textContent += ` · Still done on this server: ${off.map(([, n]) => n).join(", ")}. To offload more, ${old ? "use the same version of the worker and HoloBurn" : "update the worker image"}`;
      }
      rwBadge("ok", $("#rw-enabled").checked ? "Enabled" : "Reachable");
      rwOutdated(d);
    } catch (err) {
      setTestStatus(out, `Failed: ${failReason(err) || "Test error"}`, true);
    } finally {
      btn.disabled = false;
    }
  });
  $("#rw-setup").addEventListener("toggle", () => { if ($("#rw-setup").open) loadRwSetup(); else { rwSetup = null; renderRwSetup(); } });
  $("#rw-setup-name").addEventListener("change", loadRwSetup);
  $("#rw-setup-seg").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    rwSetupFmt = b.dataset.fmt;
    $$("#rw-setup-seg .seg-btn").forEach((x) => {
      x.classList.toggle("active", x === b);
      x.setAttribute("aria-checked", x === b ? "true" : "false");
    });
    renderRwSetup();
  });
  $("#btn-rw-setup-copy").addEventListener("click", async () => {
    const ta = $("#rw-setup-snippet");
    const btn = $("#btn-rw-setup-copy");
    if (!ta.value) return;
    try { await navigator.clipboard.writeText(ta.value); btn.textContent = "Copied"; setTimeout(() => { btn.textContent = "Copy"; }, 1500); }
    catch (e) { ta.select(); }
  });
  loadRenderWorkerSettings();
}

// Only what the owner changed is posted: the rest of this page may be older than the server (another browser, the MCP).
const SETTING_KEY_BY_ID = {
  "set-disc-grid": "disc_grid_mm", "set-max-iso-storage": "max_iso_storage_gb", "set-default-add-test": "default_no_test",
  "set-optimize-budget": "model_optimize_budget", "set-ai-image-key": "ai_image_api_key", "set-ai-3d-key": "ai_3d_api_key",
};
const unsavedSettings = new Set(); // changed here, not yet accepted by the server
let settingsStatusTimer = 0;

// The header line. Success fades; a failed save stays, with Retry, until a later save succeeds.
function setSettingsStatus(text, failed = false) {
  const el = $("#settings-status");
  if (!el) return;
  clearTimeout(settingsStatusTimer);
  el.textContent = text;
  el.classList.toggle("out-st", failed);
  el.classList.toggle("warn", failed);
  $("#btn-settings-retry")?.classList.toggle("hidden", !failed || !unsavedSettings.size);
  if (!failed) settingsStatusTimer = setTimeout(() => { el.textContent = ""; }, 2500);
}

// A typed number outside the field's range is brought inside it before anything reads it; returns what to say.
function clampSettingField(field) {
  const raw = field.value.trim();
  const n = Number(raw);
  if (raw === "" || !Number.isFinite(n)) {
    field.value = String(appSettings[settingKey(field.id)] ?? field.defaultValue);
    return "";
  }
  const lo = Number(field.min);
  const hi = Number(field.max);
  const v = Math.min(hi, Math.max(lo, n));
  if (v === n) return "";
  field.value = String(v);
  return `Adjusted to ${v} (allowed ${lo}–${hi})`;
}

// A calibrated batch's measured preset wins over the default picked here: say so under the menu.
function renderPresetBatchNote() {
  const note = $("#set-preset-batch-note");
  if (!note) return;
  const wins = !!batchCalibratedPreset && batchCalibratedPreset !== appSettings.default_preset;
  note.classList.toggle("hidden", !wins);
  const p = presetsById.get(batchCalibratedPreset);
  note.textContent = wins ? `The active batch is calibrated, so the generators use ${p ? presetDisplayName(p) : batchCalibratedPreset} instead.` : "";
}
let settingsEdits = 0;

function settingKey(id) {
  return SETTING_KEY_BY_ID[id] || String(id || "").replace(/^set-/, "").replaceAll("-", "_");
}

function pickSettings(all, keys) {
  const out = {};
  for (const k of keys) if (k in all) out[k] = all[k];
  return out;
}

// Opening Settings shows what the server has now. Console and start tab belong to this browser.
async function refreshSettings() {
  const before = settingsEdits;
  try {
    const res = await fetch("/api/settings");
    if (!res.ok) return;
    const s = await res.json();
    if (settingsEdits !== before) return; // changed while this was on its way
    delete s.console_default;
    delete s.default_tab;
    for (const k of unsavedSettings) delete s[k];
    const oldDefault = appSettings.default_preset;
    applySettings(s);
    try { localStorage.setItem(SETTINGS_LS_KEY, JSON.stringify(appSettings)); } catch (e) {}
    if (appSettings.default_preset !== oldDefault) await loadPresets();
  } catch (e) {}
}

async function saveSettings(showFeedback = false, customPayload = null) {
  const payload = customPayload || pickSettings(collectSettingsFromUI(), unsavedSettings);
  Object.keys(payload).forEach((k) => unsavedSettings.add(k));
  settingsEdits += 1;
  appSettings = { ...appSettings, ...payload };
  try { localStorage.setItem(SETTINGS_LS_KEY, JSON.stringify(appSettings)); } catch (e) {}
  updateActiveBurnSummary();

  const fd = new FormData();
  Object.entries(payload).forEach(([k, v]) => {
    if (k !== "console_default" && k !== "default_tab") fd.append(k, String(v)); // those two stay in this browser
  });
  let res = null;
  try {
    res = await fetch("/api/settings", { method: "POST", body: fd });
  } catch (e) {} // the server is down or the network dropped
  const ok = !!res?.ok;
  if (ok) Object.keys(payload).forEach((k) => unsavedSettings.delete(k));
  if (!ok) setSettingsStatus(res ? "Save failed" : "Not saved: could not reach HoloBurn", true);
  else if (showFeedback && !unsavedSettings.size) setSettingsStatus("Saved ✓");
  return ok;
}

function bindSettingsControls() {
  $("#btn-settings-retry")?.addEventListener("click", () => saveSettings(true));

  // Runs before the auto-save below reads the menu.
  $("#burn-speed")?.addEventListener("change", (e) => {
    if (e.target.dataset.family !== "cd") e.target.dataset.picked = "1";
  });

  // Auto-save on any change in Settings tab
  $$("#tab-settings input, #tab-settings select").forEach((el) => {
    // Security and the render worker save themselves (their own buttons and handlers): nothing here is saved for them.
    if (el.closest("#settings-site-password-card, #settings-burn-pin-card, #settings-render-worker-card")) return;
    el.addEventListener("change", () => {
      // D15-7: a CD's speeds are the drive's and are not the saved default, so nothing is saved or reported
      if (el.id === "burn-speed" && el.dataset.family === "cd") { updateActiveBurnSummary(); return; }
      const note = el.type === "number" ? clampSettingField(el) : "";
      const payload = collectSettingsFromUI();
      const mine = pickSettings(payload, [settingKey(el.id)]);
      // Mirror calibration edits back to Tab 1
      applySettings(mine, { applyToGenerators: false, applyConsole: el.id === "set-console-default" });

      // When a generator default is changed explicitly, update untouched generator fields live
      const hf = $("#form-hologram");
      const opened = !!projectsState?.shown?.hologram; // that form keeps the project's values
      if (opened && /^set-default-(patterns|off-mode|detail|distance|coverage|views|turn|add-test)$/.test(el.id)) {
        // nothing to update on the form
      } else if (el.id === "set-default-preset") {
        const want = batchCalibratedPreset || payload.default_preset; // the measured preset still wins
        $$(".preset-select").forEach((sel) => {
          if (sel.id !== "set-default-preset" && sel.dataset.userChanged !== "1") {
            if ([...sel.options].some((o) => o.value === want)) sel.value = want;
          }
        });
        scheduleHoloPreview();
      } else if (el.id === "set-default-patterns") {
        setSegValue("#holo-patterns-input", payload.default_patterns, false);
        scheduleHoloPreview();
      } else if (el.id === "set-default-off-mode") {
        setSegValue("#holo-offmode-input", payload.default_off_mode, false);
        scheduleHoloPreview();
      } else if (el.id === "set-preview-quality") {
        saveSettings(true, mine).then(() => {
          if (libState.selectedId) selectLibraryItem(libState.selectedId);
        });
        return;
      } else if (el.id === "set-optimize-budget") {
        appSettings.model_optimize_budget = payload.model_optimize_budget;
        saveSettings(true, mine);
        if (libState.selectedItem) renderLibModelOptions(libState.selectedItem, libState.lastStructure);
        updateOptimizeAllButton();
        return;
      } else if (el.id === "set-default-detail") {
        setSegValue("#holo-detail-input", String(Number(payload.default_detail)), false);
        scheduleHoloPreview();
      } else if (el.id === "set-default-distance" && $("#holo-distance-range")) {
        $("#holo-distance-range").value = String(payload.default_distance);
        if ($("#holo-distance-val")) $("#holo-distance-val").textContent = `${Math.round(Number(payload.default_distance))} cm`;
      } else if (el.id === "set-default-coverage") {
        applyHoloSizePreset(payload.default_coverage);
        scheduleHoloPreview();
      } else if (el.id === "set-default-views" && hf) {
        if (hf.querySelector('[name="views"]')) hf.querySelector('[name="views"]').value = String(payload.default_views);
        if (hf.querySelector('[name="views_depth"]')) hf.querySelector('[name="views_depth"]').value = String(payload.default_views);
        scheduleHoloPreview();
      } else if (el.id === "set-default-turn" && hf?.querySelector('[name="turn"]')) {
        hf.querySelector('[name="turn"]').value = String(payload.default_turn);
        scheduleHoloPreview();
      } else if (el.id === "set-disc-grid") {
        appSettings.disc_grid_mm = payload.disc_grid_mm;
        scheduleHoloPreview();
      } else if (el.id === "set-default-add-test") {
        if ($("#holo-add-test")) $("#holo-add-test").checked = !payload.default_no_test;
        if ($("#holo-no-test-input")) $("#holo-no-test-input").value = payload.default_no_test ? "true" : "false";
        scheduleHoloPreview();
      } else if (el.id === "set-ui-theme" || el.id === "set-ui-scheme") {
        applyThemeAndScheme(payload.ui_theme, payload.ui_scheme);
      }
      if (el.id?.startsWith("set-ai-")) {
        syncAiSettingsUI();
        saveSettings(true, mine).then(refreshAiStatus);
        return;
      }
      saveSettings(true, mine).then((ok) => { if (ok && note) setSettingsStatus(note); });
      if (el.id === "set-default-preset") renderPresetBatchNote();
    });
  });

  $("#btn-settings-ai-test")?.addEventListener("click", async () => {
    const out = $("#settings-ai-test-status");
    const btn = $("#btn-settings-ai-test");
    if (btn) btn.disabled = true;
    setTestStatus(out, "Testing…");
    try {
      const res = await fetch("/api/ai/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectAiSettingsFromUI()),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Test failed");
      const parts = Object.entries(data.checks || {}).map(([k, c]) => `${k === "mesh" ? "3D" : "Image"}: ${c.ok ? "OK" : "Failed"} (${c.detail})`);
      const failed = Object.values(data.checks || {}).some((c) => !c.ok) || data.ok === false;
      const text = parts.length ? parts.join(" · ") : (data.message || "Done");
      // no checks (mock mode, AI switched off): the message stands alone
      setTestStatus(out, parts.length ? `${failed ? "Failed" : "Connected"}: ${text}` : text, failed);
    } catch (err) {
      setTestStatus(out, `Failed: ${failReason(err) || "Test error"}`, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  bindRenderWorkerSettings();

  $("#btn-theme-toggle")?.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    applyThemeAndScheme(next, appSettings.ui_scheme || "ultraviolet");
    saveSettings(false, { ui_theme: next });
  });

  $$("#scheme-swatches .scheme-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sc = btn.dataset.scheme || "ultraviolet";
      applyThemeAndScheme(appSettings.ui_theme || "dark", sc);
      saveSettings(true, { ui_scheme: sc });
    });
  });

  // Mirror Tab 1 calibration fields back to Settings & auto-save
  const calMirrorMap = [
    ["#cal-burn-speed", "#set-cal-burn-speed", "value"],
    ["#cal-timing-speed", "#set-cal-timing-speed", "value"],
    ["#cal-geo-speed", "#set-cal-geo-speed", "value"],
    ["#cal-preset-name", "#set-cal-preset-name", "value"],
    ["#cal-quadratic", "#set-cal-quadratic", "checked"],
  ];
  calMirrorMap.forEach(([srcSel, dstSel, prop]) => {
    $(srcSel)?.addEventListener("change", () => {
      const src = $(srcSel), dst = $(dstSel);
      if (src?.dataset.cd === "1" || src?.dataset.family === "cd") return; // a CD speed is not a saved DVD default
      if (srcSel === "#cal-burn-speed") showSavedSpeed(dst, src.value, true);
      else if (src && dst) dst[prop] = src[prop];
      saveSettings(false, pickSettings(collectSettingsFromUI(), [settingKey(dstSel.slice(1))]));
    });
  });

  $("#btn-backup-restore")?.addEventListener("click", () => $("#backup-restore-file")?.click());
  $("#backup-restore-file")?.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file) restoreBackup(file);
  });
  $("#btn-settings-reset")?.addEventListener("click", async () => {
    const confirmed = await confirmDialog({
      title: "Reset Settings?",
      alertHtml: "Set all settings on the Defaults, Appearance and Library &amp; AI pages back to their defaults?",
      details: "Kept: your library, presets and ISOs, API keys and tokens, AI models and endpoints, the depth engine, the render worker, assistant keys, the site password and the Burn PIN. The AI assistant is switched off and both AI providers go back to their defaults.",
      okText: "Reset to Defaults",
      cancelText: "Cancel",
      danger: true,
    });
    if (!confirmed) return;
    $$(".preset-select").forEach((sel) => {
      if (!projectsState.shown[sel.closest("form")?.id?.replace("form-", "")]) delete sel.dataset.userChanged;
    });
    applySettings(FACTORY_DEFAULTS, { applyToGenerators: true, applyConsole: true });
    const ok = await saveSettings(false, FACTORY_DEFAULTS);
    setSettingsStatus(ok ? "Reset to defaults ✓" : "Reset failed", !ok);
  });
}

// ── Restore a downloaded backup: first a dry run that says what would change, then the same file again for real ──
function restoreChanges(r) {
  const list = (ids) => ids.join(", ");
  const lines = [];
  if (r.settings.length) lines.push(`Settings: ${r.settings.length} will change.`);
  if (r.batches.added.length) lines.push(`Batches that come back: ${list(r.batches.added)}.`);
  if (r.batches.changed.length) lines.push(`Batches that change: ${list(r.batches.changed)}.`);
  if (r.batches.removed.length) lines.push(`Batches that are not in the backup and will be removed: ${list(r.batches.removed)}.`);
  if (r.presets.added.length) lines.push(`Presets that come back: ${list(r.presets.added)}.`);
  if (r.presets.replaced.length) lines.push(`Presets that are replaced: ${list(r.presets.replaced)}.`);
  return lines;
}
async function restoreBackup(file) {
  const post = (dryRun) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("dry_run", String(dryRun));
    return send("/api/backup/restore", { method: "POST", body: fd });
  };
  const btn = $("#btn-backup-restore");
  btn.disabled = true;
  try {
    const dry = await post(true);
    if (!dry.ok) return await showFailed(dry, "The backup could not be read.");
    const plan = await dry.json();
    const lines = restoreChanges(plan);
    const skipped = plan.skipped.map((s) => `${s.file} (${s.reason})`).join(", ");
    const notUsed = skipped ? [`Presets that cannot be used and are left out: ${skipped}.`] : [];
    if (!lines.length) {
      await confirmDialog({
        title: "Nothing to Restore", alertHtml: "Your settings, batches and presets are already the same as in this backup.",
        details: notUsed.join("\n"), okText: "OK", cancelText: "",
      });
      return;
    }
    const ok = await confirmDialog({
      title: "Restore This Backup?",
      alertHtml: `<b>${escapeHtml(file.name)}</b> replaces what HoloBurn has now.`,
      details: [...lines, ...notUsed, "A copy of the current state is kept in the backups folder first."].join("\n"),
      okText: "Restore Backup",
      danger: true,
    });
    if (!ok) return;
    const res = await post(false);
    if (!res.ok) return await showFailed(res, "The backup was not restored.");
    const done = await res.json();
    await confirmDialog({
      title: "Backup Restored", alertHtml: "Your settings, batches and presets are back. The page loads again now.",
      details: `The state before is kept as ${done.kept} in the backups folder.`, okText: "OK", cancelText: "",
    });
    location.reload();
  } finally {
    btn.disabled = false;
  }
}

// ── Hologram Live Preview ──
// A picture that loads late must not replace a newer pick or fill a cleared slot: each slot counts its loads.
const previewLoads = {};
function previewTicket(slot) {
  const n = (previewLoads[slot] = (previewLoads[slot] || 0) + 1);
  return () => previewLoads[slot] === n;
}
function cancelHoloLoads() {
  ["holo-image", "holo-depth", "holo-left", "holo-right"].forEach((slot) => previewTicket(slot));
}

const holoPreviewState = {
  mesh: null,
  image: null,
  wiggleTimer: null,
  rafPending: false,
  tiltRafPending: false,
};

function getHoloFormVals() {
  const f = $("#form-hologram");
  const num = (name, def) => {
    const el = f.querySelector(`[name="${name}"]`);
    const v = el ? parseFloat(el.value) : NaN;
    return Number.isFinite(v) ? v : def;
  };
  const chk = (name) => !!f.querySelector(`[name="${name}"]`)?.checked;
  const mode = $("#holo-mode-input").value || "model";
  // A stereo pair is two views and a frame set one per picture: the model's Views field does not reach those builds.
  const stills = mode === "sbs" || mode === "two" || mode === "frames";
  const rawViews = mode === "sbs" || mode === "two" ? 2
    : mode === "frames" ? (holoPreviewState.frameImages?.length || num("views", 3))
    : mode === "depth" ? num("views_depth", num("views", 3)) : num("views", 3);
  const addTestEl = $("#holo-add-test");
  // Full disc (experimental): one copy and no test tiles, as the server and the engine force them.
  const full = f.querySelector("#holo-full-disc-input")?.value === "true" && mode !== "test-patches";
  return {
    mode,
    views: Math.max(2, Math.min(7, rawViews)),
    stills,
    turn: num("turn", 6),
    yaw: num("yaw", 0),
    pitch: num("pitch", 0),
    zoom: Math.max(0.2, num("zoom", 1.0)),
    distance: num("distance", 40),
    strength: num("strength", 3),
    focus: num("focus", 0.5),
    invert_depth: chk("invert_depth"),
    width: num("width", HOLO_DEFAULT_WIDTH),
    large: (f.querySelector("#holo-large-input")?.value === "true") || (num("width", HOLO_DEFAULT_WIDTH) > 80),
    full_disc: full,
    move_x: num("move_x", 0),
    move_y: num("move_y", 0),
    copies: full ? 1 : Math.max(1, Math.min(8, Math.round(num("copies", 1)))),
    upright_bottom: !full && chk("upright_bottom"),
    mirror_copies: !full && chk("mirror_copies"),
    vertical: isVerticalParallax("#form-hologram"),
    seam_feather: full ? 0 : Math.max(0, Math.min(20, num("seam_feather", 0))),
    no_test: full || (addTestEl ? !addTestEl.checked : chk("no_test")),
    patterns: $("#holo-patterns-input")?.value || "ladder",
    off_mode: $("#holo-offmode-input")?.value || "dark",
    detail: parseFloat($("#holo-detail-input")?.value || "0.05") || 0.05,
    tilt: parseFloat($("#preview-tilt")?.value || "0") || 0,
    shader_mode: $("#holo-shader-mode")?.value || "standard",
    swap: chk("swap"),
    focus_front: mode === "model" && !isSplatDepth() && $("#holo-front-input")?.value === "true",
    engine_framing: true,
  };
}

function hslToRgb(h, s, l) {
  h = ((h % 360) + 360) % 360;
  const c = (1 - Math.abs(2 * l - 1)) * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = l - c / 2;
  let r = 0, g = 0, b = 0;
  if (h < 60) [r, g, b] = [c, x, 0];
  else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x];
  else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c];
  else [r, g, b] = [c, 0, x];
  return [Math.round((r + m) * 255), Math.round((g + m) * 255), Math.round((b + m) * 255)];
}

// ── Preview colours ──
// The disc previews paint with the theme's preview tokens (style.css: --canvas, --pv-*, --d-*, --ink*), read once
// per theme and scheme. While pvBakeDark is set (a saved thumbnail is being captured) they come from the dark set,
// so saved thumbnails stay baked dark in both themes.
let pvBakeDark = false;
let _pvTok = null;
let _pvDarkProbe = null;
function pvTok() {
  const root = document.documentElement;
  const light = root.dataset.theme === "light" && !pvBakeDark;
  const key = `${light}|${pvBakeDark}|${root.dataset.scheme}`;
  if (_pvTok?.key === key) return _pvTok;
  let el = root;
  if (!light && root.dataset.theme === "light") {
    if (!_pvDarkProbe) {
      _pvDarkProbe = document.createElement("div");
      _pvDarkProbe.className = "pv-dark";
      _pvDarkProbe.hidden = true;
      document.body.appendChild(_pvDarkProbe);
    }
    el = _pvDarkProbe;
  }
  const cs = getComputedStyle(el);
  const tok = (name) => cs.getPropertyValue(name).trim();
  _pvTok = {
    key, light,
    canvas: tok("--canvas"), tile: tok("--pv-tile"), tileLine: tok("--pv-line"),
    rim: tok("--d-rim"), hubLine: tok("--d-hubl"), inner: tok("--d-inner"), track: tok("--d-track"),
    grid: tok("--d-grid"), grid2: tok("--d-grid2"), axis: tok("--d-axis"), box: tok("--d-box"),
    test: tok("--d-test"), testLine: tok("--d-test-line"), pill: tok("--d-pill"), pillText: tok("--d-pill-text"),
    ink: tok("--ink"), ink2: tok("--ink2"), acc: tok("--acc"), accText: tok("--acc-text"),
  };
  return _pvTok;
}

// The LED preview simulates a real disc under a lamp, so the disc it is fed is the dark render in both themes.
function asLedInput(paint) {
  const was = pvBakeDark;
  if (opticalState?.enabled) pvBakeDark = true;
  try {
    return paint();
  } finally {
    pvBakeDark = was;
  }
}

// "#rrggbb" plus an alpha, for accent fills on the canvases.
function pvAlpha(hex, a) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || "");
  if (!m) return hex;
  const n = parseInt(m[1], 16);
  return `rgba(${n >> 16}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}

// Black-background artwork on the light disc, on screen only: black turns see-through (alpha = brightest channel,
// colour un-darkened) so the picture sits on the disc instead of in a black box. Only the preview draws use it;
// the encoder, uploads, saved thumbnails and the ISO always get the original.
const _screenArt = new WeakMap();
function screenArt(img) {
  if (!img || !pvTok().light) return img;
  const cached = _screenArt.get(img);
  if (cached) return cached;
  const w = img.naturalWidth || img.width, h = img.naturalHeight || img.height;
  if (!w || !h) return img;
  let out = img;
  try {
    const c = document.createElement("canvas");
    c.width = w; c.height = h;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    const data = ctx.getImageData(0, 0, w, h);
    const d = data.data;
    // Black background = most of the opaque border is near black.
    let edge = 0, dark = 0;
    const stepX = Math.max(1, Math.floor(w / 64)), stepY = Math.max(1, Math.floor(h / 64));
    const sample = (x, y) => {
      const i = (y * w + x) * 4;
      if (d[i + 3] < 200) return;
      edge++;
      if (Math.max(d[i], d[i + 1], d[i + 2]) <= 28) dark++;
    };
    for (let x = 0; x < w; x += stepX) { sample(x, 0); sample(x, h - 1); }
    for (let y = 0; y < h; y += stepY) { sample(0, y); sample(w - 1, y); }
    if (edge && dark / edge >= 0.7) {
      for (let i = 0; i < d.length; i += 4) {
        const m = Math.max(d[i], d[i + 1], d[i + 2]);
        if (m === 0) { d[i + 3] = 0; continue; }
        d[i] = Math.round((d[i] * 255) / m);
        d[i + 1] = Math.round((d[i + 1] * 255) / m);
        d[i + 2] = Math.round((d[i + 2] * 255) / m);
        d[i + 3] = Math.round((d[i + 3] * m) / 255);
      }
      ctx.putImageData(data, 0, 0);
      out = c;
    }
  } catch (_) { /* unreadable pixels: show the original */ }
  _screenArt.set(img, out);
  return out;
}

// Theme or scheme changed: every preview canvas repaints with the new tokens.
// On the next frame, so a call during start-up runs after the whole script (and its preview state) is ready.
function redrawPreviews() {
  _pvTok = null;
  requestAnimationFrame(() => {
    scheduleHoloPreview();
    drawTiltArtPreview();
    drawArt2dPreview();
    drawZoetropeCanvas();
    if (libState.previewMesh) drawLibPreviewCanvas();
    document.dispatchEvent(new CustomEvent("holoburn-theme"));
  });
}

const DISC_DYES = {
  azo: {
    dark: { rim: "#12102c", ringA: "#1b164d", ringB: "#312478", ringC: "#100d30", groove: "rgba(129, 140, 248, 0.14)" },
    light: { rim: "#eceaf9", ringA: "#e4e0fa", ringB: "#bdb2ee", ringC: "#cfc7f4", groove: "rgba(58, 46, 130, 0.12)" },
    name: "Verbatim AZO Dye",
  },
  cdr: {
    dark: { rim: "#11242b", ringA: "#143742", ringB: "#1e5664", ringC: "#0e2730", groove: "rgba(45, 212, 191, 0.14)" },
    light: { rim: "#e6f2f3", ringA: "#dcf1f1", ringB: "#a9dbdc", ringC: "#c4e7e7", groove: "rgba(15, 100, 105, 0.12)" },
    name: "CD-R Cyanine",
  },
  organic: {
    dark: { rim: "#21162c", ringA: "#311f45", ringB: "#4b2e69", ringC: "#20142e", groove: "rgba(192, 132, 252, 0.13)" },
    light: { rim: "#f0e9f6", ringA: "#ecdff7", ringB: "#d0b5ea", ringC: "#e1cdf1", groove: "rgba(100, 45, 140, 0.12)" },
    name: "DVD-R Organic Dye",
  },
  dl: {
    dark: { rim: "#1e1a24", ringA: "#362b45", ringB: "#54416b", ringC: "#231c2e", groove: "rgba(251, 191, 36, 0.12)" },
    light: { rim: "#f2eee6", ringA: "#efe6d8", ringB: "#d9c4a3", ringC: "#e6d8c2", groove: "rgba(130, 90, 20, 0.12)" },
    name: "DVD-9 Dual Layer",
  },
  dvd: {
    dark: { rim: "#151629", ringA: "#1e1b44", ringB: "#2c2563", ringC: "#151333", groove: "rgba(129, 140, 248, 0.11)" },
    light: { rim: "#eaeaf8", ringA: "#e3e2f8", ringB: "#c0bdec", ringC: "#d4d2f3", groove: "rgba(58, 60, 140, 0.11)" },
    name: "Standard DVD-5",
  },
};

// A CD: the band of the preset (about 24.5-56.8 mm), the 120 mm disc, and the square picture CD builds map to.
const CD_PICTURE_SQUARE_MM = 115;
function setDataRingLabel(r0, r1) {
  const f = (n) => Number(n).toFixed(Number.isInteger(n) ? 0 : 1);
  const t = `${f(r0)}–${f(r1)} mm`;
  $$("[data-data-ring]").forEach((el) => { if (el.textContent !== t) el.textContent = t; });
}
function cdBandOf(presetId) {
  const p = presetsById.get(presetId);
  if (!p || p.media_type !== "cd") return null;
  return { inner: Number(p.inner_radius_mm) > 0 ? Number(p.inner_radius_mm) : 24.5, outer: Number(p.outer_radius_mm) > 0 ? Number(p.outer_radius_mm) : 56.8 };
}
function getDiscPalette(presetId) {
  const id = (presetId || "").toLowerCase();
  const cdBand = cdBandOf(presetId);
  const isMini = !cdBand && (id.includes("80mm") || id.includes("mini"));
  const geom = cdBand
    ? { outerMm: 60, dataOuterMm: cdBand.outer, dataInnerMm: cdBand.inner, hubMm: 7.5, diamLabel: "120 mm CD", isCd: true }
    : isMini
    ? { outerMm: 40, dataOuterMm: 38.5, dataInnerMm: 22, hubMm: 7.5, diamLabel: "80 mm Mini" }
    : { outerMm: 60, dataOuterMm: 58, dataInnerMm: 24, hubMm: 7.5, diamLabel: "120 mm" };
  const dye = cdBand ? DISC_DYES.cdr
    : id.includes("verbatim") && id.includes("azo") ? DISC_DYES.azo
    : id.includes("cd-r") || id.includes("cdr") || id.startsWith("cd") ? DISC_DYES.cdr
    : id.includes("philips") || id.includes("ritek") || id.includes("cmc") ? DISC_DYES.organic
    : id.includes("dvd-9") || id.includes("dl") ? DISC_DYES.dl
    : DISC_DYES.dvd;
  return { ...geom, ...(pvTok().light ? dye.light : dye.dark), name: dye.name };
}

// ── Fast WebGL1 Holographic Mesh Renderer (with optimized 2D fallback) ──
const _glHolo = {
  ready: false,
  failed: false,
  canvas: null,
  gl: null,
  prog: null,
  loc: null,
  meshKey: null,
  posBuf: null,
  nrmBuf: null,
  colBuf: null,
  vertCount: 0,
  hasColors: false,
};

// A lost context (GPU reset, a phone going to the background) takes every program, buffer and texture with it:
// draw in 2D meanwhile and set it all up again once the browser gives the context back.
function _watchHoloContext(canvas) {
  canvas.addEventListener("webglcontextlost", (e) => {
    e.preventDefault(); // without this the context is never restored
    Object.assign(_glHolo, { ready: false, lost: true, meshKey: null, splatMeshKey: null, texKey: null, texReady: false });
    scheduleHoloPreview();
  });
  canvas.addEventListener("webglcontextrestored", () => {
    _glHolo.lost = false;
    scheduleHoloPreview();
  });
}

function _initHoloWebGL() {
  if (_glHolo.lost || _glHolo.gl?.isContextLost()) return false;
  if (_glHolo.ready) return true;
  if (_glHolo.failed) return false;
  try {
    let canvas = _glHolo.canvas; // a restored context lives on the canvas that lost it
    if (!canvas) {
      canvas = document.createElement("canvas");
      canvas.width = 420;
      canvas.height = 420;
      _watchHoloContext(canvas);
    }
    const gl = canvas.getContext("webgl", { alpha: true, antialias: true, depth: true, premultipliedAlpha: false });
    if (!gl) { _glHolo.failed = true; return false; }

    const vsSrc = `
      attribute vec3 aPos;
      attribute vec3 aNrm;
      attribute vec3 aCol;
      attribute vec2 aUv;
      varying vec2 vUv;
      uniform mat3 uPreRot;
      uniform float uCy, uSy, uCp, uSp, uScale;
      uniform vec2 uPan;
      uniform vec2 uAspect;
      varying vec3 vNrm;
      varying vec3 vCol;
      varying vec3 vObjPos;
      varying float vY;
      varying float vZ;
      void main() {
        vec3 p0 = uPreRot * aPos;
        vec3 n0 = uPreRot * aNrm;
        vec3 p1 = vec3(p0.x * uCy + p0.z * uSy, p0.y, -p0.x * uSy + p0.z * uCy);
        vec3 p2 = vec3(p1.x, p1.y * uCp - p1.z * uSp, p1.y * uSp + p1.z * uCp);
        vec3 n1 = vec3(n0.x * uCy + n0.z * uSy, n0.y, -n0.x * uSy + n0.z * uCy);
        vec3 n2 = vec3(n1.x, n1.y * uCp - n1.z * uSp, n1.y * uSp + n1.z * uCp);
        vNrm = normalize(n2);
        vCol = aCol;
        vObjPos = p0;
        vUv = aUv;
        vY = p2.y;
        vZ = p2.z;
        gl_Position = vec4(p2.x * uScale * uAspect.x + uPan.x, p2.y * uScale * uAspect.y + uPan.y, -p2.z * 0.45, 1.0);
      }
    `;
    const fsSrc = `
      precision mediump float;
      varying vec3 vNrm;
      varying vec3 vCol;
      varying vec3 vObjPos;
      varying float vY;
      varying float vZ;
      uniform float uHasCol, uIsClassic, uGrooveFreq, uHoloShift, uLobePow, uSheenGain, uStudioMode;
      uniform float uShAmbient, uShDiffuse, uShDiffGamma, uShFill, uShSpecStr, uShSpecPow, uShRimStr, uShRimPow;
      uniform float uShCelSteps, uShOutline, uShAlbedoMix, uShContrast, uShUnlit, uShInvert;
      uniform vec3 uAzoBase;
      uniform float uHasTex, uAlphaTest;
      uniform vec3 uTint;
      uniform sampler2D uTex;
      uniform float uCropMode;
      uniform vec3 uCropMin, uCropMax;
      varying vec2 vUv;
      vec3 toLin(vec3 c) { return c * c; }
      vec3 toSrgb(vec3 c) { return sqrt(max(c, 0.0)); }
      vec3 hsl2rgb(float hDeg, float s, float l) {
        float h = fract(hDeg / 360.0);
        float c = (1.0 - abs(2.0 * l - 1.0)) * s;
        float x = c * (1.0 - abs(mod(h * 6.0, 2.0) - 1.0));
        float m = l - c * 0.5;
        vec3 rgb;
        float h6 = h * 6.0;
        if (h6 < 1.0) rgb = vec3(c, x, 0.0);
        else if (h6 < 2.0) rgb = vec3(x, c, 0.0);
        else if (h6 < 3.0) rgb = vec3(0.0, c, x);
        else if (h6 < 4.0) rgb = vec3(0.0, x, c);
        else if (h6 < 5.0) rgb = vec3(x, 0.0, c);
        else rgb = vec3(c, 0.0, x);
        return rgb + m;
      }
      void main() {
        bool outsideCrop = false;
        if (uCropMode > 0.5) {
          outsideCrop = any(lessThan(vObjPos, uCropMin)) || any(greaterThan(vObjPos, uCropMax));
          if (outsideCrop && uCropMode < 1.5) discard;
        }
        vec3 baseCol = vCol;
        if (uHasTex > 0.5) {
          // trimesh UVs have v=0 at the bottom of the image; WebGL row 0 is the top.
          vec4 t = texture2D(uTex, vec2(vUv.x, 1.0 - vUv.y));
          if (uAlphaTest > 0.5 && t.a < 0.5) discard;
          baseCol = t.rgb * uTint;
        }
        vec3 n = normalize(vNrm);
        if (n.z < 0.0) n = -n;
        float ndotl = max(0.0, dot(n, vec3(0.4204, 0.5606, 0.7107)));
        float fill = max(0.0, dot(n, vec3(-0.48, 0.25, 0.84))) * 0.22;
        float ndoth = max(0.0, dot(n, vec3(0.2274, 0.3032, 0.9254)));
        float spec = pow(ndoth, uLobePow) * (uIsClassic > 0.5 ? 0.52 : 0.42);
        float fresnel = pow(1.0 - max(0.0, n.z), 2.3);
        float depth = clamp(0.93 + vZ * 0.36, 0.72, 1.16);
        float groove = 0.93 + 0.07 * sin(vY * uGrooveFreq + uHoloShift * 5.2 + n.x * 3.1);
        float dispHue = 204.0 + n.x * 110.0 - n.y * 68.0 + uHoloShift * 58.0 + fresnel * 48.0;
        vec3 sr = hsl2rgb(dispHue, uIsClassic > 0.5 ? 0.96 : 0.88, 0.58);
        vec3 outCol;
        vec3 clayCol = vec3(0.76, 0.80, 0.90);
        vec3 rawCol = uHasCol > 0.5 ? baseCol : clayCol;
        vec3 effCol = mix(clayCol, rawCol, uShAlbedoMix);
        if (uStudioMode > 0.5) {
          float keyL = max(0.0, dot(n, normalize(vec3(0.45, 0.55, 0.75))));
          float fillL = max(0.0, dot(n, normalize(vec3(-0.6, 0.2, 0.65))));
          float rimL = pow(max(0.0, 1.0 - max(0.0, n.z)), uShRimPow) * uShRimStr;
          float sSpec = pow(max(0.0, dot(n, normalize(vec3(0.25, 0.35, 0.9)))), uShSpecPow) * uShSpecStr;
          vec3 albedo = toLin(effCol);
          if (uShUnlit > 0.5) {
            outCol = effCol;
          } else {
            float kd = pow(keyL, uShDiffGamma);
            if (uShCelSteps >= 1.5) {
              kd = clamp(floor(kd * uShCelSteps + 0.35) / uShCelSteps, 0.0, 1.0);
            }
            float light = uShAmbient + uShDiffuse * kd + uShFill * fillL;
            if (uShOutline > 0.01) {
              float outline = smoothstep(max(0.0, uShOutline - 0.08), uShOutline + 0.08, abs(n.z));
              light *= mix(0.14, 1.0, outline);
            }
            vec3 lin = albedo * light + vec3(0.55, 0.75, 1.0) * rimL + vec3(0.92, 0.95, 1.0) * sSpec;
            if (uShCelSteps >= 1.5) {
              outCol = toSrgb(lin * 1.12);
            } else {
              outCol = toSrgb(lin / (1.0 + lin * 0.22) * 1.14);
            }
          }
          if (abs(uShContrast - 1.0) > 0.001) {
            outCol = clamp((outCol - 0.5) * uShContrast + 0.5, 0.0, 1.0);
          }
          if (uShInvert > 0.5) {
            outCol = 1.0 - outCol;
          }
        } else if (uHasCol > 0.5) {
          float shade;
          if (uShUnlit > 0.5) {
            shade = min(1.15, 0.92 * depth * groove);
          } else {
            float kd = pow(ndotl, uShDiffGamma);
            if (uShCelSteps >= 1.5) {
              kd = clamp(floor(kd * uShCelSteps + 0.35) / uShCelSteps, 0.0, 1.0);
            }
            float pRim = pow(max(0.0, 1.0 - max(0.0, n.z)), uShRimPow) * uShRimStr;
            float pSpec = pow(ndoth, uShSpecPow) * uShSpecStr;
            shade = (uShAmbient + uShDiffuse * kd + uShFill * fill + pRim * 0.65 + pSpec * 0.55) * depth * groove;
            if (uShOutline > 0.01) {
              float outline = smoothstep(max(0.0, uShOutline - 0.08), uShOutline + 0.08, abs(n.z));
              shade *= mix(0.14, 1.0, outline);
            }
            shade = clamp(shade, 0.03, 1.45);
          }
          float sheenMix = min(0.42, (0.11 + fresnel * 0.34 + spec * 0.22) * uSheenGain);
          vec3 base = effCol * shade + uAzoBase * vec3(0.22, 0.22, 0.35) + vec3(spec * (uShUnlit > 0.5 ? 0.25 : 0.75));
          outCol = mix(base, sr, sheenMix);
          if (abs(uShContrast - 1.0) > 0.001) {
            outCol = clamp((outCol - 0.5) * uShContrast + 0.5, 0.0, 1.0);
          }
          if (uShInvert > 0.5) {
            outCol = 1.0 - outCol;
          }
        } else {
          float kd = pow(ndotl, uShDiffGamma);
          if (uShCelSteps >= 1.5) {
            kd = clamp(floor(kd * uShCelSteps + 0.35) / uShCelSteps, 0.0, 1.0);
          }
          float pRim = pow(max(0.0, 1.0 - max(0.0, n.z)), uShRimPow) * uShRimStr;
          float lum = uShUnlit > 0.5
            ? 0.78
            : clamp((uShAmbient * 0.6 + uShDiffuse * 0.85 * kd + uShFill * fill) * depth * groove + pRim * 0.45 + fresnel * 0.18, 0.06, 0.94);
          if (uShOutline > 0.01) {
            float outline = smoothstep(max(0.0, uShOutline - 0.08), uShOutline + 0.08, abs(n.z));
            lum *= mix(0.14, 1.0, outline);
          }
          if (abs(uShContrast - 1.0) > 0.001) {
            lum = clamp((lum - 0.5) * uShContrast + 0.5, 0.04, 0.96);
          }
          if (uShInvert > 0.5) {
            lum = 1.0 - lum;
          }
          vec3 hr = hsl2rgb(dispHue, min(0.98, 0.76 + lum * 0.20), min(0.76, lum * 0.78));
          float azoW = max(0.08, (1.0 - lum) * 0.52);
          outCol = mix(hr, uAzoBase, azoW) + vec3(spec * (0.45 + uShSpecStr * 0.45));
        }
        if (outsideCrop) {
          float hatch = step(0.5, fract((gl_FragCoord.x + gl_FragCoord.y) * 0.12));
          vec3 ghost = mix(outCol * 0.24, vec3(0.90, 0.30, 0.26), 0.26 + hatch * 0.14);
          gl_FragColor = vec4(clamp(ghost, 0.0, 1.0), 0.62);
          return;
        }
        gl_FragColor = vec4(clamp(outCol, 0.0, 1.0), 1.0);
      }
    `;

    const compile = (type, src) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        gl.deleteShader(sh);
        return null;
      }
      return sh;
    };
    const vs = compile(gl.VERTEX_SHADER, vsSrc);
    const fs = compile(gl.FRAGMENT_SHADER, fsSrc);
    if (!vs || !fs) { _glHolo.failed = true; return false; }
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      _glHolo.failed = true;
      return false;
    }

    _glHolo.canvas = canvas;
    _glHolo.gl = gl;
    _glHolo.prog = prog;
    _glHolo.loc = {
      aPos: gl.getAttribLocation(prog, "aPos"),
      aNrm: gl.getAttribLocation(prog, "aNrm"),
      aCol: gl.getAttribLocation(prog, "aCol"),
      aUv: gl.getAttribLocation(prog, "aUv"),
      uHasTex: gl.getUniformLocation(prog, "uHasTex"),
      uAlphaTest: gl.getUniformLocation(prog, "uAlphaTest"),
      uTint: gl.getUniformLocation(prog, "uTint"),
      uTex: gl.getUniformLocation(prog, "uTex"),
      uPreRot: gl.getUniformLocation(prog, "uPreRot"),
      uCy: gl.getUniformLocation(prog, "uCy"),
      uSy: gl.getUniformLocation(prog, "uSy"),
      uCp: gl.getUniformLocation(prog, "uCp"),
      uSp: gl.getUniformLocation(prog, "uSp"),
      uScale: gl.getUniformLocation(prog, "uScale"),
      uPan: gl.getUniformLocation(prog, "uPan"),
      uAspect: gl.getUniformLocation(prog, "uAspect"),
      uHasCol: gl.getUniformLocation(prog, "uHasCol"),
      uIsClassic: gl.getUniformLocation(prog, "uIsClassic"),
      uGrooveFreq: gl.getUniformLocation(prog, "uGrooveFreq"),
      uHoloShift: gl.getUniformLocation(prog, "uHoloShift"),
      uLobePow: gl.getUniformLocation(prog, "uLobePow"),
      uSheenGain: gl.getUniformLocation(prog, "uSheenGain"),
      uStudioMode: gl.getUniformLocation(prog, "uStudioMode"),
      uShAmbient: gl.getUniformLocation(prog, "uShAmbient"),
      uShDiffuse: gl.getUniformLocation(prog, "uShDiffuse"),
      uShDiffGamma: gl.getUniformLocation(prog, "uShDiffGamma"),
      uShFill: gl.getUniformLocation(prog, "uShFill"),
      uShSpecStr: gl.getUniformLocation(prog, "uShSpecStr"),
      uShSpecPow: gl.getUniformLocation(prog, "uShSpecPow"),
      uShRimStr: gl.getUniformLocation(prog, "uShRimStr"),
      uShRimPow: gl.getUniformLocation(prog, "uShRimPow"),
      uShCelSteps: gl.getUniformLocation(prog, "uShCelSteps"),
      uShOutline: gl.getUniformLocation(prog, "uShOutline"),
      uShAlbedoMix: gl.getUniformLocation(prog, "uShAlbedoMix"),
      uShContrast: gl.getUniformLocation(prog, "uShContrast"),
      uShUnlit: gl.getUniformLocation(prog, "uShUnlit"),
      uShInvert: gl.getUniformLocation(prog, "uShInvert"),
      uAzoBase: gl.getUniformLocation(prog, "uAzoBase"),
      uCropMode: gl.getUniformLocation(prog, "uCropMode"),
      uCropMin: gl.getUniformLocation(prog, "uCropMin"),
      uCropMax: gl.getUniformLocation(prog, "uCropMax"),
    };
    _glHolo.posBuf = gl.createBuffer();
    _glHolo.nrmBuf = gl.createBuffer();
    _glHolo.colBuf = gl.createBuffer();
    _glHolo.uvBuf = gl.createBuffer();
    _glHolo.tex = gl.createTexture();
    _glHolo.texKey = null;
    _glHolo.texReady = false;

    // Secondary WebGL program for 3D Gaussian Splats (M3.2)
    const splatVsSrc = `
      attribute vec3 aPos;
      attribute vec3 aCol;
      attribute float aSize;
      attribute float aAlpha;
      uniform mat3 uPreRot;
      uniform float uCy, uSy, uCp, uSp, uScale, uPointScale, uMaxPointPx;
      uniform vec2 uPan;
      uniform vec2 uAspect;
      varying vec3 vCol;
      varying vec3 vObjPos;
      varying float vAlpha;
      varying float vZ;
      void main() {
        vec3 p0 = uPreRot * aPos;
        vec3 p1 = vec3(p0.x * uCy + p0.z * uSy, p0.y, -p0.x * uSy + p0.z * uCy);
        vec3 p2 = vec3(p1.x, p1.y * uCp - p1.z * uSp, p1.y * uSp + p1.z * uCp);
        vCol = aCol;
        vObjPos = p0;
        vAlpha = aAlpha;
        vZ = p2.z;
        gl_Position = vec4(p2.x * uScale * uAspect.x + uPan.x, p2.y * uScale * uAspect.y + uPan.y, -p2.z * 0.45, 1.0);
        gl_PointSize = clamp(aSize * uPointScale, 1.8, uMaxPointPx);
      }
    `;
    const splatFsSrc = `
      precision mediump float;
      varying vec3 vCol;
      varying vec3 vObjPos;
      varying float vAlpha;
      varying float vZ;
      uniform float uStudioMode, uIsClassic, uHoloShift;
      uniform float uShAlbedoMix, uShContrast, uShUnlit, uShInvert;
      uniform vec3 uAzoBase;
      uniform float uCropMode;
      uniform vec3 uCropMin, uCropMax;
      vec3 hsl2rgb(float hDeg, float s, float l) {
        float h = fract(hDeg / 360.0);
        float c = (1.0 - abs(2.0 * l - 1.0)) * s;
        float x = c * (1.0 - abs(mod(h * 6.0, 2.0) - 1.0));
        float m = l - c * 0.5;
        vec3 rgb;
        float h6 = h * 6.0;
        if (h6 < 1.0) rgb = vec3(c, x, 0.0);
        else if (h6 < 2.0) rgb = vec3(x, c, 0.0);
        else if (h6 < 3.0) rgb = vec3(0.0, c, x);
        else if (h6 < 4.0) rgb = vec3(0.0, x, c);
        else if (h6 < 5.0) rgb = vec3(x, 0.0, c);
        else rgb = vec3(c, 0.0, x);
        return rgb + m;
      }
      void main() {
        bool outsideCrop = false;
        if (uCropMode > 0.5) {
          outsideCrop = any(lessThan(vObjPos, uCropMin)) || any(greaterThan(vObjPos, uCropMax));
          if (outsideCrop && uCropMode < 1.5) discard;
        }
        vec2 d = gl_PointCoord * 2.0 - 1.0;
        float r2 = dot(d, d);
        if (r2 > 1.0) discard;
        float g = exp(-2.8 * r2);
        float alpha = clamp(vAlpha * g, 0.0, 0.96);
        if (alpha < 0.015) discard;
        vec3 clayCol = vec3(0.76, 0.80, 0.90);
        vec3 col = mix(clayCol, vCol, uShAlbedoMix);
        if (uStudioMode > 0.5) {
          if (uShUnlit < 0.5) {
            col *= clamp(0.86 + vZ * 0.24, 0.62, 1.18);
          }
          if (abs(uShContrast - 1.0) > 0.001) {
            col = clamp((col - 0.5) * uShContrast + 0.5, 0.0, 1.0);
          }
          if (uShInvert > 0.5) {
            col = 1.0 - col;
          }
        } else {
          float lum = dot(col, vec3(0.299, 0.587, 0.114));
          lum = clamp(lum * (0.82 + vZ * 0.30), 0.05, 1.0);
          if (abs(uShContrast - 1.0) > 0.001) {
            lum = clamp((lum - 0.5) * uShContrast + 0.5, 0.0, 1.0);
          }
          if (uShInvert > 0.5) lum = 1.0 - lum;
          float dispHue = 200.0 + vObjPos.x * 130.0 - vObjPos.y * 80.0 + uHoloShift * 58.0;
          vec3 sr = hsl2rgb(dispHue, uIsClassic > 0.5 ? 0.96 : 0.88, 0.58);
          col = mix(uAzoBase, sr * (0.35 + 0.85 * lum), clamp(lum * 1.15, 0.0, 1.0));
        }
        if (outsideCrop) {
          float gLum = dot(col, vec3(0.299, 0.587, 0.114));
          col = mix(vec3(gLum * 0.35), vec3(0.28, 0.42, 0.62), 0.42) * 0.48;
          alpha *= 0.32;
        }
        gl_FragColor = vec4(clamp(col, 0.0, 1.0), alpha);
      }
    `;
    const splatVs = gl.createShader(gl.VERTEX_SHADER);
    gl.shaderSource(splatVs, splatVsSrc);
    gl.compileShader(splatVs);
    const splatFs = gl.createShader(gl.FRAGMENT_SHADER);
    gl.shaderSource(splatFs, splatFsSrc);
    gl.compileShader(splatFs);
    const splatProg = gl.createProgram();
    gl.attachShader(splatProg, splatVs);
    gl.attachShader(splatProg, splatFs);
    gl.linkProgram(splatProg);
    if (gl.getProgramParameter(splatProg, gl.LINK_STATUS)) {
      _glHolo.splatProg = splatProg;
      _glHolo.splatLoc = {
        aPos: gl.getAttribLocation(splatProg, "aPos"),
        aCol: gl.getAttribLocation(splatProg, "aCol"),
        aSize: gl.getAttribLocation(splatProg, "aSize"),
        aAlpha: gl.getAttribLocation(splatProg, "aAlpha"),
        uPreRot: gl.getUniformLocation(splatProg, "uPreRot"),
        uCy: gl.getUniformLocation(splatProg, "uCy"),
        uSy: gl.getUniformLocation(splatProg, "uSy"),
        uCp: gl.getUniformLocation(splatProg, "uCp"),
        uSp: gl.getUniformLocation(splatProg, "uSp"),
        uScale: gl.getUniformLocation(splatProg, "uScale"),
        uPointScale: gl.getUniformLocation(splatProg, "uPointScale"),
        uMaxPointPx: gl.getUniformLocation(splatProg, "uMaxPointPx"),
        uPan: gl.getUniformLocation(splatProg, "uPan"),
        uAspect: gl.getUniformLocation(splatProg, "uAspect"),
        uStudioMode: gl.getUniformLocation(splatProg, "uStudioMode"),
        uIsClassic: gl.getUniformLocation(splatProg, "uIsClassic"),
        uHoloShift: gl.getUniformLocation(splatProg, "uHoloShift"),
        uShAlbedoMix: gl.getUniformLocation(splatProg, "uShAlbedoMix"),
        uShContrast: gl.getUniformLocation(splatProg, "uShContrast"),
        uShUnlit: gl.getUniformLocation(splatProg, "uShUnlit"),
        uShInvert: gl.getUniformLocation(splatProg, "uShInvert"),
        uAzoBase: gl.getUniformLocation(splatProg, "uAzoBase"),
        uCropMode: gl.getUniformLocation(splatProg, "uCropMode"),
        uCropMin: gl.getUniformLocation(splatProg, "uCropMin"),
        uCropMax: gl.getUniformLocation(splatProg, "uCropMax"),
      };
      _glHolo.splatPosBuf = gl.createBuffer();
      _glHolo.splatColBuf = gl.createBuffer();
      _glHolo.splatSizeBuf = gl.createBuffer();
      _glHolo.splatAlphaBuf = gl.createBuffer();
      _glHolo.splatSortKey = "";
    }
    _glHolo.ready = true;
    return true;
  } catch (_) {
    _glHolo.failed = true;
    return false;
  }
}

function _prepareMeshCache(mesh) {
  if (mesh._prep) return mesh._prep;
  const verts = mesh.vertices;
  const faces = mesh.faces;
  const n = verts.length;
  const nf = faces.length;
  const colors = Array.isArray(mesh.colors) && mesh.colors.length === n ? mesh.colors : null;
  const uvs = mesh.texture && Array.isArray(mesh.uvs) && mesh.uvs.length === n ? mesh.uvs : null;

  // Precompute object-space smooth vertex normals ONCE
  const vnx = new Float32Array(n);
  const vny = new Float32Array(n);
  const vnz = new Float32Array(n);
  for (let i = 0; i < nf; i++) {
    const f = faces[i];
    const a = f[0], b = f[1], c = f[2];
    const va = verts[a], vb = verts[b], vc = verts[c];
    const ux = vb[0] - va[0], uy = vb[1] - va[1], uz = vb[2] - va[2];
    const wx = vc[0] - va[0], wy = vc[1] - va[1], wz = vc[2] - va[2];
    const fnx = uy * wz - uz * wy;
    const fny = uz * wx - ux * wz;
    const fnz = ux * wy - uy * wx;
    vnx[a] += fnx; vny[a] += fny; vnz[a] += fnz;
    vnx[b] += fnx; vny[b] += fny; vnz[b] += fnz;
    vnx[c] += fnx; vny[c] += fny; vnz[c] += fnz;
  }
  for (let i = 0; i < n; i++) {
    const l = Math.hypot(vnx[i], vny[i], vnz[i]);
    if (l > 1e-8) { vnx[i] /= l; vny[i] /= l; vnz[i] /= l; }
    else vnz[i] = 1;
  }

  // Flat triangle arrays for WebGL upload
  const posArr = new Float32Array(nf * 9);
  const nrmArr = new Float32Array(nf * 9);
  const colArr = new Float32Array(nf * 9);
  const uvArr = new Float32Array(nf * 6);
  for (let i = 0; i < nf; i++) {
    const f = faces[i];
    for (let k = 0; k < 3; k++) {
      const vi = f[k];
      const o = i * 9 + k * 3;
      const v = verts[vi];
      posArr[o] = v[0]; posArr[o + 1] = v[1]; posArr[o + 2] = v[2];
      nrmArr[o] = vnx[vi]; nrmArr[o + 1] = vny[vi]; nrmArr[o + 2] = vnz[vi];
      if (colors) {
        const col = colors[vi];
        colArr[o] = col[0] / 255; colArr[o + 1] = col[1] / 255; colArr[o + 2] = col[2] / 255;
      } else {
        colArr[o] = 1; colArr[o + 1] = 1; colArr[o + 2] = 1;
      }
      if (uvs) {
        const uv = uvs[vi];
        uvArr[i * 6 + k * 2] = uv[0]; uvArr[i * 6 + k * 2 + 1] = uv[1];
      }
    }
  }

  mesh._prep = { vnx, vny, vnz, posArr, nrmArr, colArr, uvArr, vertCount: nf * 3, hasColors: !!(colors || uvs), hasUvs: !!uvs };
  return mesh._prep;
}

// Uploads mesh.texture (a data URL) once per mesh. Returns true when the texture
// is ready to sample; until the image decodes the vertex colours are used, and a
// "holoburn-mesh-texture-ready" event asks open previews to redraw.
function _bindMeshTexture(gl, mesh) {
  if (_glHolo.texKey === mesh) return _glHolo.texReady;
  if (!mesh._texImg) {
    const img = new Image();
    img.onload = () => {
      mesh._texImgReady = true;
      window.dispatchEvent(new Event("holoburn-mesh-texture-ready"));
    };
    img.src = mesh.texture.data_url;
    mesh._texImg = img;
  }
  if (!mesh._texImgReady) return false;
  gl.bindTexture(gl.TEXTURE_2D, _glHolo.tex);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  let uploadSrc = mesh._texImg;
  const maxTex = gl.getParameter(gl.MAX_TEXTURE_SIZE) || 2048;
  if (uploadSrc.width > maxTex || uploadSrc.height > maxTex) {
    const c = document.createElement("canvas");
    c.width = Math.min(maxTex, uploadSrc.width);
    c.height = Math.min(maxTex, uploadSrc.height);
    c.getContext("2d").drawImage(uploadSrc, 0, 0, c.width, c.height);
    uploadSrc = c;
  }
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, uploadSrc);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  const wrapMode = mesh.texture?.atlas ? gl.CLAMP_TO_EDGE : gl.REPEAT;
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrapMode);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrapMode);
  const aniso = gl.getExtension("EXT_texture_filter_anisotropic")
    || gl.getExtension("MOZ_EXT_texture_filter_anisotropic")
    || gl.getExtension("WEBKIT_EXT_texture_filter_anisotropic");
  if (aniso) {
    const maxA = gl.getParameter(aniso.MAX_TEXTURE_MAX_ANISOTROPY_EXT) || 4;
    gl.texParameterf(gl.TEXTURE_2D, aniso.TEXTURE_MAX_ANISOTROPY_EXT, Math.min(8, maxA));
  }
  _glHolo.texKey = mesh;
  _glHolo.texReady = true;
  return true;
}

// The square a disc or view preview is drawn into: `dest` canvas px, rendered at 512 px at most and stretched to
// `dest`, so a large model is neither cut off nor enlarged.
function holoGlSquare(boxPx) {
  const dest = Math.max(64, Math.ceil(boxPx * 1.15));
  return { dest, sz: Math.min(512, dest) };
}

function _renderMeshWebGL(ctx, mesh, yawDeg, pitchDeg, zoom, cx, cy, boxPx, holoShift, shaderOpts) {
  if (!_initHoloWebGL()) return false;
  const prep = _prepareMeshCache(mesh);
  const gl = _glHolo.gl;
  const loc = _glHolo.loc;
  const opts = shaderOpts || {};
  const fullCanvas = Boolean(opts.fullCanvas);
  const dstW = ctx.canvas.width || 400;
  const dstH = ctx.canvas.height || 300;
  const { dest, sz } = holoGlSquare(boxPx);
  let glW, glH;
  if (fullCanvas) {
    const scaleDown = Math.min(1, 1024 / Math.max(dstW, dstH, 1));
    glW = Math.max(64, Math.round(dstW * scaleDown));
    glH = Math.max(64, Math.round(dstH * scaleDown));
  } else {
    glW = sz;
    glH = sz;
  }
  if (_glHolo.canvas.width !== glW || _glHolo.canvas.height !== glH) {
    _glHolo.canvas.width = glW;
    _glHolo.canvas.height = glH;
  }

  if (_glHolo.meshKey !== mesh) {
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.posBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.posArr, gl.STATIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.nrmBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.nrmArr, gl.STATIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.colBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.colArr, gl.STATIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.uvBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.uvArr, gl.STATIC_DRAW);
    _glHolo.meshKey = mesh;
    _glHolo.vertCount = prep.vertCount;
    _glHolo.hasColors = prep.hasColors;
  }

  const isClassic = opts.patterns === "classic";
  const offMode = opts.off_mode || "dark";
  const detailMm = opts.detail || 0.05;
  const azoR = (offMode === "dark" ? 16 : offMode === "fixed" ? 26 : 34) / 255;
  const azoG = (offMode === "dark" ? 13 : offMode === "fixed" ? 22 : 30) / 255;
  const azoB = (offMode === "dark" ? 52 : offMode === "fixed" ? 76 : 86) / 255;

  const yaw = (yawDeg * Math.PI) / 180;
  const pitch = (pitchDeg * Math.PI) / 180;

  gl.viewport(0, 0, glW, glH);
  gl.clearColor(0, 0, 0, 0);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  gl.enable(gl.DEPTH_TEST);
  gl.depthFunc(gl.LESS);
  gl.disable(gl.CULL_FACE);

  gl.useProgram(_glHolo.prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.posBuf);
  gl.enableVertexAttribArray(loc.aPos);
  gl.vertexAttribPointer(loc.aPos, 3, gl.FLOAT, false, 0, 0);

  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.nrmBuf);
  gl.enableVertexAttribArray(loc.aNrm);
  gl.vertexAttribPointer(loc.aNrm, 3, gl.FLOAT, false, 0, 0);

  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.colBuf);
  gl.enableVertexAttribArray(loc.aCol);
  gl.vertexAttribPointer(loc.aCol, 3, gl.FLOAT, false, 0, 0);

  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.uvBuf);
  gl.enableVertexAttribArray(loc.aUv);
  gl.vertexAttribPointer(loc.aUv, 2, gl.FLOAT, false, 0, 0);

  const texOn = prep.hasUvs && _bindMeshTexture(gl, mesh);
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, _glHolo.tex);
  gl.uniform1i(loc.uTex, 0);
  gl.uniform1f(loc.uHasTex, texOn ? 1.0 : 0.0);
  gl.uniform1f(loc.uAlphaTest, texOn && mesh.texture.alpha ? 1.0 : 0.0);
  const tint = (mesh.texture && mesh.texture.tint) || [1, 1, 1];
  gl.uniform3f(loc.uTint, tint[0], tint[1], tint[2]);

  gl.uniformMatrix3fv(loc.uPreRot, false, opts.preRotMat || _MAT3_IDENTITY);
  gl.uniform1f(loc.uCy, Math.cos(yaw));
  gl.uniform1f(loc.uSy, Math.sin(yaw));
  gl.uniform1f(loc.uCp, Math.cos(pitch));
  gl.uniform1f(loc.uSp, Math.sin(pitch));
  if (fullCanvas) {
    const minDim = Math.min(dstW, dstH);
    gl.uniform1f(loc.uScale, (boxPx / minDim) * 1.7 * zoom);
    gl.uniform2f(loc.uAspect, minDim / dstW, minDim / dstH);
    gl.uniform2f(loc.uPan, ((cx - dstW / 2) / (dstW / 2)), -((cy - dstH / 2) / (dstH / 2)));
  } else {
    gl.uniform1f(loc.uScale, (boxPx / dest) * 1.7 * zoom);
    gl.uniform2f(loc.uAspect, 1.0, 1.0);
    gl.uniform2f(loc.uPan, 0.0, 0.0);
  }
  gl.uniform1f(loc.uHasCol, _glHolo.hasColors ? 1.0 : 0.0);
  gl.uniform1f(loc.uIsClassic, isClassic ? 1.0 : 0.0);
  gl.uniform1f(loc.uGrooveFreq, detailMm >= 0.18 ? 16.0 : detailMm >= 0.09 ? 28.0 : 44.0);
  gl.uniform1f(loc.uHoloShift, holoShift || 0);
  gl.uniform1f(loc.uLobePow, isClassic ? 10.0 : 22.0);
  gl.uniform1f(loc.uSheenGain, isClassic ? 1.24 : 1.0);
  const effShader = opts.shader_mode || (opts.unlitMode ? "unlit" : opts.toonMode ? "toon" : "standard");
  const sp = opts.shader_params || resolveShaderParams(effShader);
  gl.uniform1f(loc.uStudioMode, opts.studioMode ? 1.0 : 0.0);
  gl.uniform1f(loc.uShAmbient, Number(sp.ambient ?? 0.28));
  gl.uniform1f(loc.uShDiffuse, Number(sp.diffuse ?? 0.66));
  gl.uniform1f(loc.uShDiffGamma, Number(sp.diffuse_gamma ?? 1.1));
  gl.uniform1f(loc.uShFill, Number(sp.fill ?? 0.3));
  gl.uniform1f(loc.uShSpecStr, Number(sp.spec_strength ?? 0.22));
  gl.uniform1f(loc.uShSpecPow, Number(sp.spec_power ?? 24.0));
  gl.uniform1f(loc.uShRimStr, Number(sp.rim_strength ?? 0.14));
  gl.uniform1f(loc.uShRimPow, Number(sp.rim_power ?? 2.5));
  gl.uniform1f(loc.uShCelSteps, Number(sp.cel_steps ?? 0));
  gl.uniform1f(loc.uShOutline, Number(sp.outline_width ?? 0.0));
  gl.uniform1f(loc.uShAlbedoMix, Number(sp.albedo_mix ?? 1.0));
  gl.uniform1f(loc.uShContrast, Number(sp.contrast ?? 1.0));
  gl.uniform1f(loc.uShUnlit, sp.unlit ? 1.0 : 0.0);
  gl.uniform1f(loc.uShInvert, sp.invert ? 1.0 : 0.0);
  gl.uniform3f(loc.uAzoBase, azoR, azoG, azoB);
  const cropMode = Number(opts.cropMode || 0);
  const cMin = opts.cropMin || [-99, -99, -99];
  const cMax = opts.cropMax || [99, 99, 99];
  gl.uniform1f(loc.uCropMode, cropMode);
  gl.uniform3f(loc.uCropMin, cMin[0], cMin[1], cMin[2]);
  gl.uniform3f(loc.uCropMax, cMax[0], cMax[1], cMax[2]);

  const outlineStartVert =
    typeof mesh.outline_start === "number" && mesh.outline_start >= 0
      ? Math.min(_glHolo.vertCount, mesh.outline_start * 3)
      : _glHolo.vertCount;
  if (outlineStartVert > 0) {
    gl.drawArrays(gl.TRIANGLES, 0, outlineStartVert);
  }
  if (outlineStartVert < _glHolo.vertCount) {
    gl.enable(gl.CULL_FACE);
    gl.cullFace(gl.BACK);
    gl.frontFace(gl.CCW);
    gl.uniform1f(loc.uShUnlit, 1.0);
    gl.drawArrays(gl.TRIANGLES, outlineStartVert, _glHolo.vertCount - outlineStartVert);
    gl.disable(gl.CULL_FACE);
  }
  if (fullCanvas) {
    ctx.drawImage(_glHolo.canvas, 0, 0, dstW, dstH);
  } else {
    ctx.drawImage(_glHolo.canvas, cx - dest / 2, cy - dest / 2, dest, dest);
  }
  return true;
}

const _MAT3_IDENTITY = new Float32Array([1, 0, 0, 0, 1, 0, 0, 0, 1]);

function _frontRotRows(yawDeg, pitchDeg, rollDeg = 0) {
  const ry = ((Number(yawDeg) || 0) * Math.PI) / 180;
  const rp = ((Number(pitchDeg) || 0) * Math.PI) / 180;
  const rr = ((Number(rollDeg) || 0) * Math.PI) / 180;
  const cy = Math.cos(ry), sy = Math.sin(ry);
  const cp = Math.cos(rp), sp = Math.sin(rp);
  const cr = Math.cos(rr), sr = Math.sin(rr);
  // R = Rz(roll) * Rx(pitch) * Ry(yaw)
  return [
    [cr * cy - sr * sy * sp, -sr * cp, cr * sy + sr * cy * sp],
    [sr * cy + cr * sy * sp, cr * cp, sr * sy - cr * cy * sp],
    [-sy * cp, sp, cy * cp],
  ];
}

function _mat3MulRows(A, B) {
  const out = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  for (let r = 0; r < 3; r++) {
    for (let c = 0; c < 3; c++) {
      out[r][c] = A[r][0] * B[0][c] + A[r][1] * B[1][c] + A[r][2] * B[2][c];
    }
  }
  return out;
}

function _mat3TransposeRows(A) {
  return [
    [A[0][0], A[1][0], A[2][0]],
    [A[0][1], A[1][1], A[2][1]],
    [A[0][2], A[1][2], A[2][2]],
  ];
}

function _eulerFromFrontRows(R) {
  const sp = Math.max(-1, Math.min(1, R[2][1]));
  const pitch = Math.asin(sp);
  const cp = Math.cos(pitch);
  let yaw, roll;
  if (Math.abs(cp) > 1e-5) {
    yaw = Math.atan2(-R[2][0], R[2][2]);
    roll = Math.atan2(-R[0][1], R[1][1]);
  } else {
    roll = 0;
    yaw = Math.atan2(R[0][2], R[0][0]);
  }
  let yawDeg = ((yaw * 180) / Math.PI) % 360;
  if (yawDeg > 180) yawDeg -= 360;
  if (yawDeg <= -180) yawDeg += 360;
  const pitchDeg = Math.max(-90, Math.min(90, (pitch * 180) / Math.PI));
  let rollDeg = ((roll * 180) / Math.PI) % 360;
  if (rollDeg > 180) rollDeg -= 360;
  if (rollDeg <= -180) rollDeg += 360;
  return {
    yaw: Math.round(yawDeg * 10) / 10,
    pitch: Math.round(pitchDeg * 10) / 10,
    roll: Math.round(rollDeg * 10) / 10,
  };
}

function _buildFrontDeltaMat3(fromYawDeg, fromPitchDeg, toYawDeg, toPitchDeg, fromRollDeg = 0, toRollDeg = 0) {
  const fy = Number(fromYawDeg) || 0, fp = Number(fromPitchDeg) || 0, fr = Number(fromRollDeg) || 0;
  const ty = Number(toYawDeg) || 0, tp = Number(toPitchDeg) || 0, tr = Number(toRollDeg) || 0;
  if (Math.abs(ty - fy) < 1e-4 && Math.abs(tp - fp) < 1e-4 && Math.abs(tr - fr) < 1e-4) return _MAT3_IDENTITY;
  const rf = _frontRotRows(fy, fp, fr);
  const rt = _frontRotRows(ty, tp, tr);
  // M = R_to * R_from^T, stored column-major for WebGL uniformMatrix3fv
  const out = new Float32Array(9);
  for (let r = 0; r < 3; r++) {
    for (let c = 0; c < 3; c++) {
      out[c * 3 + r] = rt[r][0] * rf[c][0] + rt[r][1] * rf[c][1] + rt[r][2] * rf[c][2];
    }
  }
  return out;
}

function _computeOrientedMeshBounds(mesh, preRotMat) {
  if (!mesh || !mesh.vertices || !mesh.vertices.length) {
    return { min: [-0.5, -0.5, -0.5], max: [0.5, 0.5, 0.5] };
  }
  const m = preRotMat || _MAT3_IDENTITY;
  const key = `${m[0].toFixed(4)},${m[1].toFixed(4)},${m[2].toFixed(4)},${m[3].toFixed(4)},${m[4].toFixed(4)},${m[5].toFixed(4)},${m[6].toFixed(4)},${m[7].toFixed(4)},${m[8].toFixed(4)}`;
  if (mesh._boundsCache && mesh._boundsCache.key === key) {
    return mesh._boundsCache.bounds;
  }
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  const verts = mesh.vertices;
  const isId = m === _MAT3_IDENTITY;
  for (let i = 0; i < verts.length; i++) {
    const v = verts[i];
    let x, y, z;
    if (isId) {
      x = v[0]; y = v[1]; z = v[2];
    } else {
      // Column-major mat3 * vec3
      x = m[0] * v[0] + m[3] * v[1] + m[6] * v[2];
      y = m[1] * v[0] + m[4] * v[1] + m[7] * v[2];
      z = m[2] * v[0] + m[5] * v[1] + m[8] * v[2];
    }
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  }
  const bounds = { min: [minX, minY, minZ], max: [maxX, maxY, maxZ] };
  mesh._boundsCache = { key, bounds };
  return bounds;
}

function _prepareSplatCache(mesh) {
  if (mesh._splatPrep) return mesh._splatPrep;
  const verts = mesh.vertices || [];
  const cols = mesh.colors || [];
  const sizes = mesh.sizes || [];
  const ops = mesh.opacities || [];
  const n = verts.length;
  const srcPos = new Float32Array(n * 3);
  const srcCol = new Float32Array(n * 3);
  const srcSize = new Float32Array(n);
  const srcAlpha = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const v = verts[i];
    srcPos[i * 3] = v[0];
    srcPos[i * 3 + 1] = v[1];
    srcPos[i * 3 + 2] = v[2];
    const c = cols[i];
    srcCol[i * 3] = c ? c[0] / 255 : 0.8;
    srcCol[i * 3 + 1] = c ? c[1] / 255 : 0.84;
    srcCol[i * 3 + 2] = c ? c[2] / 255 : 0.92;
    srcSize[i] = sizes[i] != null ? sizes[i] : 0.009;
    srcAlpha[i] = ops[i] != null ? ops[i] : 0.9;
  }
  const prep = {
    count: n,
    srcPos,
    srcCol,
    srcSize,
    srcAlpha,
    posArr: new Float32Array(n * 3),
    colArr: new Float32Array(n * 3),
    sizeArr: new Float32Array(n),
    alphaArr: new Float32Array(n),
    depths: new Float32Array(n),
    buckets: new Int32Array(1024),
    lastSortKey: "",
  };
  mesh._splatPrep = prep;
  return prep;
}

function _sortSplatForView(prep, yawDeg, pitchDeg, preRotMat) {
  const m = preRotMat || _MAT3_IDENTITY;
  const key = `${Math.round(yawDeg * 2)},${Math.round(pitchDeg * 2)},${m[0].toFixed(3)},${m[1].toFixed(3)},${m[4].toFixed(3)},${m[8].toFixed(3)}`;
  if (prep.lastSortKey === key) return false;
  prep.lastSortKey = key;

  const n = prep.count;
  const srcPos = prep.srcPos;
  const depths = prep.depths;
  const yaw = (yawDeg * Math.PI) / 180;
  const pitch = (pitchDeg * Math.PI) / 180;
  const cy = Math.cos(yaw), sy = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);
  const isId = m === _MAT3_IDENTITY;

  // View-Z direction vector in object space: z2 = y*sp + (-x*sy + z*cy)*cp = -sy*cp*x + sp*y + cy*cp*z
  let zx = -sy * cp;
  let zy = sp;
  let zz = cy * cp;
  if (!isId) {
    // dot(viewZ, preRot * v) = dot(preRot^T * viewZ, v)
    const nx = m[0] * zx + m[1] * zy + m[2] * zz;
    const ny = m[3] * zx + m[4] * zy + m[5] * zz;
    const nz = m[6] * zx + m[7] * zy + m[8] * zz;
    zx = nx; zy = ny; zz = nz;
  }

  let zMin = Infinity, zMax = -Infinity;
  for (let i = 0; i < n; i++) {
    const z = srcPos[i * 3] * zx + srcPos[i * 3 + 1] * zy + srcPos[i * 3 + 2] * zz;
    depths[i] = z;
    if (z < zMin) zMin = z;
    if (z > zMax) zMax = z;
  }
  const span = Math.max(zMax - zMin, 1e-5);
  const buckets = prep.buckets;
  buckets.fill(0);
  const invSpan = 1023 / span;
  for (let i = 0; i < n; i++) {
    const b = Math.max(0, Math.min(1023, ((depths[i] - zMin) * invSpan) | 0));
    buckets[b]++;
  }
  let acc = 0;
  for (let b = 0; b < 1024; b++) {
    const c = buckets[b];
    buckets[b] = acc;
    acc += c;
  }
  const posArr = prep.posArr;
  const colArr = prep.colArr;
  const sizeArr = prep.sizeArr;
  const alphaArr = prep.alphaArr;
  const srcCol = prep.srcCol;
  const srcSize = prep.srcSize;
  const srcAlpha = prep.srcAlpha;
  for (let i = 0; i < n; i++) {
    const b = Math.max(0, Math.min(1023, ((depths[i] - zMin) * invSpan) | 0));
    const dst = buckets[b]++;
    const i3 = i * 3;
    const d3 = dst * 3;
    posArr[d3] = srcPos[i3];
    posArr[d3 + 1] = srcPos[i3 + 1];
    posArr[d3 + 2] = srcPos[i3 + 2];
    colArr[d3] = srcCol[i3];
    colArr[d3 + 1] = srcCol[i3 + 1];
    colArr[d3 + 2] = srcCol[i3 + 2];
    sizeArr[dst] = srcSize[i];
    alphaArr[dst] = srcAlpha[i];
  }
  return true;
}

function _renderSplatWebGL(ctx, mesh, yawDeg, pitchDeg, zoom, cx, cy, boxPx, holoShift, shaderOpts) {
  if (!_initHoloWebGL() || !_glHolo.splatProg) return false;
  const prep = _prepareSplatCache(mesh);
  if (!prep.count) return true;
  const gl = _glHolo.gl;
  const loc = _glHolo.splatLoc;
  const opts = shaderOpts || {};
  const fullCanvas = Boolean(opts.fullCanvas);
  const dstW = ctx.canvas.width || 400;
  const dstH = ctx.canvas.height || 300;
  const { dest, sz } = holoGlSquare(boxPx);
  let glW, glH;
  if (fullCanvas) {
    const scaleDown = Math.min(1, 1024 / Math.max(dstW, dstH, 1));
    glW = Math.max(64, Math.round(dstW * scaleDown));
    glH = Math.max(64, Math.round(dstH * scaleDown));
  } else {
    glW = sz;
    glH = sz;
  }
  if (_glHolo.canvas.width !== glW || _glHolo.canvas.height !== glH) {
    _glHolo.canvas.width = glW;
    _glHolo.canvas.height = glH;
  }

  const preRotMat = opts.preRotMat || _MAT3_IDENTITY;
  const resorted = _sortSplatForView(prep, yawDeg, pitchDeg, preRotMat);
  if (_glHolo.splatMeshKey !== mesh || resorted) {
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatPosBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.posArr, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatColBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.colArr, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatSizeBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.sizeArr, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatAlphaBuf);
    gl.bufferData(gl.ARRAY_BUFFER, prep.alphaArr, gl.DYNAMIC_DRAW);
    _glHolo.splatMeshKey = mesh;
  }

  const isClassic = opts.patterns === "classic";
  const offMode = opts.off_mode || "dark";
  const azoR = (offMode === "dark" ? 16 : offMode === "fixed" ? 26 : 34) / 255;
  const azoG = (offMode === "dark" ? 13 : offMode === "fixed" ? 22 : 30) / 255;
  const azoB = (offMode === "dark" ? 52 : offMode === "fixed" ? 76 : 86) / 255;
  const yaw = (yawDeg * Math.PI) / 180;
  const pitch = (pitchDeg * Math.PI) / 180;

  gl.viewport(0, 0, glW, glH);
  gl.clearColor(0, 0, 0, 0);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  gl.disable(gl.DEPTH_TEST);
  gl.disable(gl.CULL_FACE);
  gl.enable(gl.BLEND);
  gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

  gl.useProgram(_glHolo.splatProg);
  // Disable unused attributes from the mesh shader to keep WebGL clean
  for (const attr of [_glHolo.loc.aPos, _glHolo.loc.aNrm, _glHolo.loc.aCol, _glHolo.loc.aUv]) {
    if (attr >= 0) gl.disableVertexAttribArray(attr);
  }
  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatPosBuf);
  gl.enableVertexAttribArray(loc.aPos);
  gl.vertexAttribPointer(loc.aPos, 3, gl.FLOAT, false, 0, 0);

  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatColBuf);
  gl.enableVertexAttribArray(loc.aCol);
  gl.vertexAttribPointer(loc.aCol, 3, gl.FLOAT, false, 0, 0);

  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatSizeBuf);
  gl.enableVertexAttribArray(loc.aSize);
  gl.vertexAttribPointer(loc.aSize, 1, gl.FLOAT, false, 0, 0);

  gl.bindBuffer(gl.ARRAY_BUFFER, _glHolo.splatAlphaBuf);
  gl.enableVertexAttribArray(loc.aAlpha);
  gl.vertexAttribPointer(loc.aAlpha, 1, gl.FLOAT, false, 0, 0);

  gl.uniformMatrix3fv(loc.uPreRot, false, preRotMat);
  gl.uniform1f(loc.uCy, Math.cos(yaw));
  gl.uniform1f(loc.uSy, Math.sin(yaw));
  gl.uniform1f(loc.uCp, Math.cos(pitch));
  gl.uniform1f(loc.uSp, Math.sin(pitch));
  let uScaleVal;
  if (fullCanvas) {
    const minDim = Math.min(dstW, dstH);
    uScaleVal = (boxPx / minDim) * 1.7 * zoom;
    gl.uniform1f(loc.uScale, uScaleVal);
    gl.uniform2f(loc.uAspect, minDim / dstW, minDim / dstH);
    gl.uniform2f(loc.uPan, (cx - dstW / 2) / (dstW / 2), -((cy - dstH / 2) / (dstH / 2)));
  } else {
    uScaleVal = (boxPx / dest) * 1.7 * zoom;
    gl.uniform1f(loc.uScale, uScaleVal);
    gl.uniform2f(loc.uAspect, 1.0, 1.0);
    gl.uniform2f(loc.uPan, 0.0, 0.0);
  }
  const minGlDim = Math.min(glW, glH);
  gl.uniform1f(loc.uPointScale, minGlDim * uScaleVal * 1.45);
  gl.uniform1f(loc.uMaxPointPx, Math.max(12.0, Math.min(64.0, minGlDim * 0.07)));

  const effShader = opts.shader_mode || (opts.unlitMode ? "unlit" : opts.toonMode ? "toon" : "standard");
  const sp = opts.shader_params || resolveShaderParams(effShader);
  gl.uniform1f(loc.uStudioMode, opts.studioMode ? 1.0 : 0.0);
  gl.uniform1f(loc.uIsClassic, isClassic ? 1.0 : 0.0);
  gl.uniform1f(loc.uHoloShift, holoShift || 0);
  gl.uniform1f(loc.uShAlbedoMix, Number(sp.albedo_mix ?? 1.0));
  gl.uniform1f(loc.uShContrast, Number(sp.contrast ?? 1.0));
  gl.uniform1f(loc.uShUnlit, sp.unlit ? 1.0 : 0.0);
  gl.uniform1f(loc.uShInvert, sp.invert ? 1.0 : 0.0);
  gl.uniform3f(loc.uAzoBase, azoR, azoG, azoB);
  const cropMode = Number(opts.cropMode || 0);
  const cMin = opts.cropMin || [-10, -10, -10];
  const cMax = opts.cropMax || [10, 10, 10];
  gl.uniform1f(loc.uCropMode, cropMode);
  gl.uniform3f(loc.uCropMin, cMin[0], cMin[1], cMin[2]);
  gl.uniform3f(loc.uCropMax, cMax[0], cMax[1], cMax[2]);

  gl.drawArrays(gl.POINTS, 0, prep.count);

  // Restore clean WebGL state for triangle meshes
  gl.disable(gl.BLEND);
  gl.enable(gl.DEPTH_TEST);
  for (const attr of [loc.aPos, loc.aCol, loc.aSize, loc.aAlpha]) {
    if (attr >= 0) gl.disableVertexAttribArray(attr);
  }

  if (fullCanvas) {
    ctx.drawImage(_glHolo.canvas, 0, 0, glW, glH, 0, 0, dstW, dstH);
  } else {
    ctx.drawImage(_glHolo.canvas, 0, 0, glW, glH, cx - dest / 2, cy - dest / 2, dest, dest);
  }
  return true;
}

function _renderSplat2D(ctx, mesh, yawDeg, pitchDeg, zoom, cx, cy, boxPx, shaderOpts) {
  const prep = _prepareSplatCache(mesh);
  if (!prep.count) return;
  const opts = shaderOpts || {};
  const pm = opts.preRotMat || _MAT3_IDENTITY;
  _sortSplatForView(prep, yawDeg, pitchDeg, pm);
  const yaw = (yawDeg * Math.PI) / 180;
  const pitch = (pitchDeg * Math.PI) / 180;
  const cyaw = Math.cos(yaw), syaw = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);
  const scale = boxPx * 0.85 * zoom;
  const isId = pm === _MAT3_IDENTITY;
  const pos = prep.posArr;
  const col = prep.colArr;
  const sz = prep.sizeArr;
  const alp = prep.alphaArr;
  const step = Math.max(1, Math.floor(prep.count / 12000));
  for (let i = 0; i < prep.count; i += step) {
    let x = pos[i * 3], y = pos[i * 3 + 1], z = pos[i * 3 + 2];
    if (!isId) {
      const px = pm[0] * x + pm[3] * y + pm[6] * z;
      const py = pm[1] * x + pm[4] * y + pm[7] * z;
      const pz = pm[2] * x + pm[5] * y + pm[8] * z;
      x = px; y = py; z = pz;
    }
    const x1 = x * cyaw + z * syaw;
    const z1 = -x * syaw + z * cyaw;
    const y2 = y * cp - z1 * sp;
    const sx = cx + x1 * scale;
    const sy = cy - y2 * scale;
    const r = Math.max(1.2, Math.min(10, sz[i] * scale * 1.4));
    ctx.fillStyle = `rgba(${Math.round(col[i * 3] * 255)},${Math.round(col[i * 3 + 1] * 255)},${Math.round(col[i * 3 + 2] * 255)},${(alp[i] * 0.85).toFixed(2)})`;
    ctx.beginPath();
    ctx.arc(sx, sy, r, 0, Math.PI * 2);
    ctx.fill();
  }
}

// The burn fills the picture with the model's bounding sphere (mesh_render.model_framing): picture widths per model unit.
function holoModelFraming(mesh) {
  if (!mesh.holoFraming) {
    const radii = mesh.vertices.map((p) => Math.hypot(p[0], p[1], p[2])).sort((a, b) => a - b);
    const radius = radii[Math.floor((radii.length - 1) * (mesh.is_splat ? 0.995 : 1))] || 0.5;
    mesh.holoFraming = 1 / (2.04 * radius);
  }
  return mesh.holoFraming;
}

// Mirrors mesh_render.front_pivot: the point straight ahead at the depth of the nearest part, which stays still.
function holoStillPoint(mesh, v) {
  if (!v.focus_front) return [0, 0, 0];
  const y = (v.yaw * Math.PI) / 180, p = (v.pitch * Math.PI) / 180;
  const key = `${y},${p}`;
  if (mesh.holoStill?.key !== key) {
    const depths = mesh.vertices.map((q) => q[1] * Math.sin(p) + (-q[0] * Math.sin(y) + q[2] * Math.cos(y)) * Math.cos(p)).sort((a, b) => a - b);
    const d = depths[Math.floor((depths.length - 1) * (mesh.is_splat ? 0.99 : 1))] || 0;
    mesh.holoStill = { key, at: [-d * Math.cos(p) * Math.sin(y), d * Math.sin(p), d * Math.cos(p) * Math.cos(y)] };
  }
  return mesh.holoStill.at;
}

// Where a model point lands (model units, right and up) when seen at (yaw, pitch).
function holoProject([x, y, z], yawDeg, pitchDeg) {
  const a = (yawDeg * Math.PI) / 180, p = (pitchDeg * Math.PI) / 180;
  return [x * Math.cos(a) + z * Math.sin(a), y * Math.cos(p) - (-x * Math.sin(a) + z * Math.cos(a)) * Math.sin(p)];
}

// The furthest any part of the model moves across the picture between the first and last view, in mm.
function holoMovementMm(mesh, v) {
  const at = holoViewAt({ ...v, tilt: -1 }), end = holoViewAt({ ...v, tilt: 1 });
  const still = holoStillPoint(mesh, v);
  const axis = v.vertical ? 1 : 0;
  const s0 = holoProject(still, at.yaw, at.pitch)[axis], s1 = holoProject(still, end.yaw, end.pitch)[axis];
  let max = 0;
  for (let i = 0, step = Math.ceil(mesh.vertices.length / 4000); i < mesh.vertices.length; i += step) {
    const q = mesh.vertices[i];
    max = Math.max(max, Math.abs(holoProject(q, at.yaw, at.pitch)[axis] - s0 - (holoProject(q, end.yaw, end.pitch)[axis] - s1)));
  }
  const box = v.vertical ? verticalHoloBox(v, 1).hMm
    : ((b) => b.x1 - b.x0)(engineBox(v.width, v.large, 1, 0, 0, isBdrPresetId($("#form-hologram")?.querySelector('[name="preset"]')?.value || ""), v.full_disc));
  return max * holoModelFraming(mesh) * v.zoom * box;
}

// The largest zoom at which no part of the model leaves the picture frame in any view of the sweep.
function holoFitZoom(mesh, v) {
  const still = holoStillPoint(mesh, v);
  const reach = [];
  for (const tilt of [-1, 0, 1]) {
    const at = holoViewAt({ ...v, tilt });
    const [sx, sy] = holoProject(still, at.yaw, at.pitch);
    for (let i = 0, step = Math.ceil(mesh.vertices.length / 4000); i < mesh.vertices.length; i += step) {
      const [x, y] = holoProject(mesh.vertices[i], at.yaw, at.pitch);
      reach.push(Math.max(Math.abs(x - sx), Math.abs(y - sy)));
    }
  }
  reach.sort((a, b) => a - b);
  const far = reach[Math.floor((reach.length - 1) * (mesh.is_splat ? 0.995 : 1))] || 0;
  return far ? 0.5 / (far * holoModelFraming(mesh)) : Infinity;
}

// A splat built as "Center View + Depth Map": one render warped like a depth picture, without a pivot.
function isSplatDepth() {
  return ($("#holo-mode-input")?.value || "model") === "model"
    && !$("#holo-splat-render-row")?.classList.contains("hidden") && $("#holo-splat-render-mode")?.value === "depth";
}

// "On the Disc Surface" only applies to models drawn view by view.
function syncStillPlaneField() {
  const splatDepth = isSplatDepth();
  $("#holo-still-field")?.classList.toggle("hidden", ($("#holo-mode-input")?.value || "model") !== "model" || splatDepth);
}

function renderMeshToCtx(ctx, mesh, yawDeg, pitchDeg, zoom, cx, cy, boxPx, holoShift = 0, shaderOpts = null) {
  if (!mesh || !mesh.vertices) return;
  if (shaderOpts?.engine_framing) {
    const framing = holoModelFraming(mesh);
    const [sx, sy] = holoProject(holoStillPoint(mesh, shaderOpts), yawDeg, pitchDeg);
    cx -= sx * framing * zoom * boxPx;
    cy += sy * framing * zoom * boxPx;
    zoom *= framing / 0.85;
  }
  if (mesh.is_splat) {
    if (!_renderSplatWebGL(ctx, mesh, yawDeg, pitchDeg, zoom, cx, cy, boxPx, holoShift, shaderOpts)) {
      _renderSplat2D(ctx, mesh, yawDeg, pitchDeg, zoom, cx, cy, boxPx, shaderOpts);
    }
    return;
  }
  if (!mesh.faces) return;
  if (_renderMeshWebGL(ctx, mesh, yawDeg, pitchDeg, zoom, cx, cy, boxPx, holoShift, shaderOpts)) {
    return;
  }
  const opts = shaderOpts || {};
  const isClassic = opts.patterns === "classic";
  const offMode = opts.off_mode || "dark";
  const detailMm = opts.detail || 0.05;

  const yaw = (yawDeg * Math.PI) / 180;
  const pitch = (pitchDeg * Math.PI) / 180;
  const cyaw = Math.cos(yaw), syaw = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);

  const verts = mesh.vertices;
  const n = verts.length;
  const vx = new Float32Array(n);
  const vy = new Float32Array(n);
  const vz = new Float32Array(n);
  const rx = new Float32Array(n);
  const ry = new Float32Array(n);

  const scale = boxPx * 0.85 * zoom;
  const pm = opts.preRotMat && opts.preRotMat !== _MAT3_IDENTITY ? opts.preRotMat : null;
  for (let i = 0; i < n; i++) {
    let x = verts[i][0], y = verts[i][1], z = verts[i][2];
    if (pm) {
      const px = pm[0] * x + pm[3] * y + pm[6] * z;
      const py = pm[1] * x + pm[4] * y + pm[7] * z;
      const pz = pm[2] * x + pm[5] * y + pm[8] * z;
      x = px; y = py; z = pz;
    }
    const x1 = x * cyaw + z * syaw;
    const z1 = -x * syaw + z * cyaw;
    const y2 = y * cp - z1 * sp;
    const z2 = y * sp + z1 * cp;
    vx[i] = x1;
    vy[i] = y2;
    vz[i] = z2;
    rx[i] = cx + x1 * scale;
    ry[i] = cy - y2 * scale;
  }

  const faces = mesh.faces;
  const vnx = new Float32Array(n);
  const vny = new Float32Array(n);
  const vnz = new Float32Array(n);

  for (let i = 0; i < faces.length; i++) {
    const a = faces[i][0], b = faces[i][1], c = faces[i][2];
    const ux = vx[b] - vx[a], uy = vy[b] - vy[a], uz = vz[b] - vz[a];
    const wx = vx[c] - vx[a], wy = vy[c] - vy[a], wz = vz[c] - vz[a];
    const fnx = uy * wz - uz * wy;
    const fny = uz * wx - ux * wz;
    const fnz = ux * wy - uy * wx;
    vnx[a] += fnx; vny[a] += fny; vnz[a] += fnz;
    vnx[b] += fnx; vny[b] += fny; vnz[b] += fnz;
    vnx[c] += fnx; vny[c] += fny; vnz[c] += fnz;
  }

  for (let i = 0; i < n; i++) {
    const l = Math.hypot(vnx[i], vny[i], vnz[i]);
    if (l > 1e-8) {
      vnx[i] /= l; vny[i] /= l; vnz[i] /= l;
    } else {
      vnz[i] = 1;
    }
  }

  // AZO DVD-R optical diffraction shader constants
  const azoBaseR = offMode === "dark" ? 16 : offMode === "fixed" ? 26 : 34;
  const azoBaseG = offMode === "dark" ? 13 : offMode === "fixed" ? 22 : 30;
  const azoBaseB = offMode === "dark" ? 52 : offMode === "fixed" ? 76 : 86;
  const lobePow = isClassic ? 10 : 22;
  const sheenGain = isClassic ? 1.24 : 1.0;
  const grooveFreq = detailMm >= 0.18 ? 16 : detailMm >= 0.09 ? 28 : 44;

  const colors = Array.isArray(mesh.colors) && mesh.colors.length === n ? mesh.colors : null;
  const tris = new Array(faces.length);
  for (let i = 0; i < faces.length; i++) {
    const a = faces[i][0], b = faces[i][1], c = faces[i][2];
    let nx = vnx[a] + vnx[b] + vnx[c];
    let ny = vny[a] + vny[b] + vny[c];
    let nz = vnz[a] + vnz[b] + vnz[c];
    const nlen = Math.hypot(nx, ny, nz) || 1;
    nx /= nlen; ny /= nlen; nz /= nlen;
    if (nz < 0) { nx = -nx; ny = -ny; nz = -nz; }

    const yMid = (vy[a] + vy[b] + vy[c]) / 3;
    const zMid = (vz[a] + vz[b] + vz[c]) / 3;
    // Key + fill + AZO grazing Fresnel rim
    const ndotl = Math.max(0, nx * 0.4204 + ny * 0.5606 + nz * 0.7107);
    const fill = Math.max(0, -nx * 0.48 + ny * 0.25 + nz * 0.84) * 0.22;
    const ndoth = Math.max(0, nx * 0.2274 + ny * 0.3032 + nz * 0.9254);
    const spec = Math.pow(ndoth, lobePow) * (isClassic ? 0.52 : 0.42);
    const fresnel = Math.pow(1 - Math.max(0, nz), 2.3);
    const depth = Math.max(0.72, Math.min(1.16, 0.93 + zMid * 0.36));

    // Micro-groove horizontal diffraction interference shimmer
    const groove = 0.93 + 0.07 * Math.sin(yMid * grooveFreq + holoShift * 5.2 + nx * 3.1);
    // Wavelength-dispersed rainbow grating hue from viewing angle + normal
    const dispHue = 204 + nx * 110 - ny * 68 + holoShift * 58 + fresnel * 48;
    const [sr, sg, sb] = hslToRgb(dispHue, isClassic ? 0.96 : 0.88, 0.58);

    let r, g, bCol;
    if (colors) {
      const cr = (colors[a][0] + colors[b][0] + colors[c][0]) / 3;
      const cg = (colors[a][1] + colors[b][1] + colors[c][1]) / 3;
      const cb = (colors[a][2] + colors[b][2] + colors[c][2]) / 3;
      const shade = Math.min(1.24, (0.26 + 0.70 * ndotl + fill) * depth * groove);
      const sheenMix = Math.min(0.42, (0.11 + fresnel * 0.34 + spec * 0.22) * sheenGain);
      const specAdd = spec * 190;
      const baseR = cr * shade + azoBaseR * 0.22 + specAdd;
      const baseG = cg * shade + azoBaseG * 0.22 + specAdd;
      const baseB = cb * shade + azoBaseB * 0.35 + specAdd;
      r = Math.min(255, Math.max(0, Math.round(baseR * (1 - sheenMix) + sr * sheenMix)));
      g = Math.min(255, Math.max(0, Math.round(baseG * (1 - sheenMix) + sg * sheenMix)));
      bCol = Math.min(255, Math.max(0, Math.round(baseB * (1 - sheenMix) + sb * sheenMix)));
    } else {
      // Uncolored mesh: rich AZO indigo substrate lit by holographic rainbow diffraction
      const lum = Math.max(0.12, Math.min(0.88, (0.15 + 0.68 * ndotl + fill) * depth * groove + fresnel * 0.26));
      const [hr, hg, hb] = hslToRgb(dispHue, Math.min(0.98, 0.76 + lum * 0.20), Math.min(0.76, lum * 0.78));
      const azoWeight = Math.max(0.08, (1 - lum) * 0.52);
      const specAdd = spec * 205;
      r = Math.min(255, Math.round(azoBaseR * azoWeight + hr * (1 - azoWeight) + specAdd));
      g = Math.min(255, Math.round(azoBaseG * azoWeight + hg * (1 - azoWeight) + specAdd));
      bCol = Math.min(255, Math.round(azoBaseB * azoWeight + hb * (1 - azoWeight) + specAdd));
    }

    tris[i] = { a, b, c, z: zMid, fill: `rgb(${r},${g},${bCol})` };
  }

  tris.sort((p, q) => p.z - q.z);

  for (let i = 0; i < tris.length; i++) {
    const t = tris[i];
    ctx.fillStyle = t.fill;
    ctx.beginPath();
    ctx.moveTo(rx[t.a], ry[t.a]);
    ctx.lineTo(rx[t.b], ry[t.b]);
    ctx.lineTo(rx[t.c], ry[t.c]);
    ctx.closePath();
    ctx.fill();
  }
}

function isPreviewModalOpen() {
  const modal = $("#preview-modal");
  return !!(modal && !modal.classList.contains("hidden"));
}

// A generator's settings as the disc gets them: the picture is made to fit beside the Mixtape's files. `fit(space)`
// gives the changed settings, or null when there is too little room. Returns { used, space, failed }, without a space
// when no files go on this disc. The server does the same (parallax.py fit_hologram, fit_placed, zoetrope_band).
const mixtapeFits = new Map(); // per form, the last one: drawing asks often
function fitBesideFiles(form, asked, parts, fit) {
  const space = window.mixtapeSpace?.(form);
  if (!space) return { used: asked };
  const key = JSON.stringify([asked, parts, space]);
  const last = mixtapeFits.get(form);
  if (last?.key === key) return last.fitted;
  const got = fit(space);
  const fitted = { used: got ? { ...asked, ...got } : asked, space, failed: !got };
  mixtapeFits.set(form, { key, fitted });
  return fitted;
}

// What was changed, for the user: "" when nothing was. `middle`: the picture lies over the disc centre.
function fitNote(asked, { used, space, failed }, middle) {
  if (!space || failed) return "";
  const mm = (n) => String(Math.round(n * 10) / 10);
  const notes = [];
  const beside = typeof mixtapeState !== "undefined" && mixtapeState.audio_cd ? "songs" : "files";
  if (mm(used.width) !== mm(asked.width)) notes.push(`Picture ${mm(used.width)} mm wide instead of ${mm(asked.width)}, to fit beside the ${beside}.`);
  else if (used.move_x !== asked.move_x || used.move_y !== asked.move_y) notes.push(`Picture moved a little, to fit beside the ${beside}.`);
  if (middle && space.lo > 0) notes.push(`The ${beside} take the middle of the picture.`);
  return notes.join(" ");
}

const isBdrHologram = () => isBdrPresetId($("#form-hologram")?.querySelector('[name="preset"]')?.value || "");
// Test patches always have the engine's own 50 mm at 12 o'clock.
const PATCHES_BOX = { width: 50, large: false, full_disc: false, move_x: 0, move_y: 0, vertical: false, bdr: false };
function holoFit(v) {
  const place = ({ width, large, full_disc, move_x, move_y, vertical }) => ({ width, large, full_disc, move_x, move_y, vertical, bdr: isBdrHologram() });
  if (v.mode === "test-patches") {
    return fitBesideFiles("form-hologram", {}, "patches", (space) => (isClear(holoReach(PATCHES_BOX, 1), space) ? {} : null));
  }
  const aspect = holoPicAspect(v), asked = place(v);
  return fitBesideFiles("form-hologram", asked, aspect || 0, (space) => fitHologram(space, asked, aspect));
}

function drawDiscCanvas(discCanvas, sizeInfoEl, v) {
  const fitted = holoFit(v);
  v = { ...v, ...fitted.used };
  v.unfit = fitted.failed;
  return asLedInput(() => paintDiscCanvas(discCanvas, sizeInfoEl, v));
}

function paintDiscCanvas(discCanvas, sizeInfoEl, v) {
  if (!discCanvas) return;
  const dctx = discCanvas.getContext("2d");
  const W = discCanvas.width, H = discCanvas.height;
  const cx = W / 2, cy = H / 2;
  const pxPerMm = (W * 0.46) / 60;
  const seen = holoSwapTilt(v);
  const at = holoViewAt(seen);
  // Vertical parallax: the disc is drawn turned a quarter turn clockwise, with the picture upright at 3 o'clock.
  const quarter = v.vertical ? Math.PI / 2 : 0;
  const pic = v.mode !== "model" ? holoViewPicture(v, at.frac) : null;
  const vBox = v.vertical ? verticalHoloBox(v, pic?.aspect) : null;
  // The box the engine really gives the picture (a model is square). Without a picture yet, a square stands in.
  const isBdrDisc = isBdrPresetId($("#form-hologram")?.querySelector('[name="preset"]')?.value || "");
  const hBox = v.vertical ? null : engineBox(v.width, v.large, v.mode === "model" ? 1 : pic?.aspect || 1, v.move_x, v.move_y, isBdrDisc, v.full_disc);

  dctx.clearRect(0, 0, W, H);

  dctx.save();
  const presetId = $("#form-hologram")?.querySelector('[name="preset"]')?.value || "";
  const pal = getDiscPalette(presetId);
  const T = pvTok();
  dctx.beginPath();
  dctx.arc(cx, cy, 60 * pxPerMm, 0, Math.PI * 2);
  dctx.fillStyle = pal.rim;
  dctx.fill();
  dctx.strokeStyle = T.rim;
  dctx.lineWidth = 1.5;
  dctx.stroke();

  const grad = dctx.createConicGradient ? dctx.createConicGradient(-0.8, cx, cy) : null;
  if (grad) {
    grad.addColorStop(0, pal.ringA);
    grad.addColorStop(0.22, pal.ringB);
    grad.addColorStop(0.5, pal.ringC);
    grad.addColorStop(0.75, pal.ringB);
    grad.addColorStop(1, pal.ringA);
  }
  dctx.beginPath();
  dctx.arc(cx, cy, 58 * pxPerMm, 0, Math.PI * 2);
  dctx.arc(cx, cy, 24 * pxPerMm, 0, Math.PI * 2, true);
  dctx.fillStyle = grad || pal.ringA;
  dctx.fill("evenodd");

  // Subtle micro-groove tracks for authentic AZO DVD-R feel
  dctx.strokeStyle = T.track;
  dctx.lineWidth = 0.7;
  for (let rMm = 28; rMm <= 56; rMm += 4.5) {
    dctx.beginPath();
    dctx.arc(cx, cy, rMm * pxPerMm, 0, Math.PI * 2);
    dctx.stroke();
  }

  dctx.beginPath();
  dctx.arc(cx, cy, 24 * pxPerMm, 0, Math.PI * 2);
  dctx.strokeStyle = T.inner;
  dctx.lineWidth = 1;
  dctx.stroke();

  dctx.beginPath();
  dctx.arc(cx, cy, 7.5 * pxPerMm, 0, Math.PI * 2);
  dctx.fillStyle = T.canvas;
  dctx.fill();
  dctx.strokeStyle = T.hubLine;
  dctx.stroke();

  dctx.save();
  dctx.beginPath();
  dctx.arc(cx, cy, 58 * pxPerMm, 0, Math.PI * 2);
  dctx.arc(cx, cy, 24 * pxPerMm, 0, Math.PI * 2, true);
  dctx.clip("evenodd");

  const boxWMm = vBox ? vBox.wMm : hBox.x1 - hBox.x0;
  const boxHMm = vBox ? vBox.hMm : hBox.y1 - hBox.y0;
  const boxPx = boxWMm * pxPerMm;
  const boxHPx = boxHMm * pxPerMm;

  // Pre-render model once to sprite when copies > 1 to avoid redundant mesh draws
  let discModelSprite = null;
  // Mirrored copies (every second one of an even number) also show their views in the reverse order, as the burn
  // does, or their depth would be inside out. Vertical parallax mirrors left-right only, so its order is kept.
  const mirrors = !!v.mirror_copies && v.copies > 1 && v.copies % 2 === 0;
  const flipShift = mirrors && !v.vertical ? -1 : 1;
  let mirrorModelSprite = null;
  if (v.mode === "model" && holoPreviewState.mesh && v.copies > 1) {
    const sprSz = Math.max(48, Math.ceil(boxPx * 1.2));
    const sprite = (key, yaw, tilt) => {
      const spr = drawDiscCanvas[key] || (drawDiscCanvas[key] = document.createElement("canvas"));
      if (spr.width !== sprSz || spr.height !== sprSz) { spr.width = sprSz; spr.height = sprSz; }
      const sctx = spr.getContext("2d");
      sctx.clearRect(0, 0, sprSz, sprSz);
      renderMeshToCtx(sctx, holoPreviewState.mesh, yaw, at.pitch, v.zoom, sprSz / 2, sprSz / 2, boxPx, tilt, v);
      return spr;
    };
    discModelSprite = sprite("_sprite", at.yaw, seen.tilt);
    if (mirrors) {
      mirrorModelSprite = flipShift < 0 ? sprite("_mirrorSprite", 2 * v.yaw - at.yaw, -seen.tilt) : discModelSprite;
    }
  }
  const mirrorPic = mirrors && v.mode !== "model" ? holoViewPicture(v, flipShift * at.frac) : null;

  // With copies, each one owns its slice of the disc, as in the burn: draw each copy offscreen,
  // mask it to its slice with an alpha ramp across each seam (Seam Feather; 0 = hard cut), then
  // composite. The burn dithers the same odds per cell.
  const sliced = v.copies > 1;
  // The masked copies are added ("lighter") into an accumulator, so two half-faded copies on a
  // seam sum to full coverage instead of letting the disc show through.
  let layer = null, lctx = null, accum = null, actx = null;
  if (sliced) {
    if (!drawDiscCanvas._layer) drawDiscCanvas._layer = document.createElement("canvas");
    if (!drawDiscCanvas._accum) drawDiscCanvas._accum = document.createElement("canvas");
    layer = drawDiscCanvas._layer;
    accum = drawDiscCanvas._accum;
    for (const c of [layer, accum]) if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
    lctx = layer.getContext("2d");
    actx = accum.getContext("2d");
    actx.globalCompositeOperation = "source-over";
    actx.clearRect(0, 0, W, H);
    actx.globalCompositeOperation = "lighter";
  }
  const featherPx = Math.max(0.5, (v.seam_feather || 0) * pxPerMm);
  const slice = (2 * Math.PI) / v.copies;
  const boxes = [];

  discCanvas._picBoxes = []; // where pictureAt() finds the pictures
  for (let i = 0; i < v.copies; i++) {
    const ang = quarter + (i * 2 * Math.PI) / v.copies;
    const ctx = sliced ? lctx : dctx;
    if (sliced) {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.globalCompositeOperation = "source-over";
      ctx.clearRect(0, 0, W, H);
    }
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(ang);
    const flip = mirrors && i % 2 === 1;
    const upright = v.copies === 2 && i === 1 && v.upright_bottom;
    // A turned copy reflects about its own centre line; an upright one, or a turned disc, flips where it sits.
    if (flip && !upright && !v.vertical) ctx.scale(-1, 1);
    const picX = (vBox ? -vBox.yMm : (hBox.x0 + hBox.x1) / 2) * pxPerMm;
    const picY = (vBox ? -vBox.xMm : -(hBox.y0 + hBox.y1) / 2) * pxPerMm;
    ctx.translate(picX, picY);
    if (upright) {
      ctx.rotate(-ang);
    } else if (quarter) {
      ctx.rotate(-quarter);
    }
    if (flip && (upright || v.vertical)) ctx.scale(-1, 1);
    const shown = flip ? mirrorPic : pic;
    const sprite = flip ? mirrorModelSprite : discModelSprite;
    boxes.push(ctx.getTransform());
    discCanvas._picBoxes.push({ m: boxes[boxes.length - 1], w: boxPx, h: boxHPx });

    if (v.mode === "model" && holoPreviewState.mesh) {
      // The burn renders the model into this frame: whatever leaves it is lost.
      ctx.beginPath();
      ctx.rect(-boxPx / 2, -boxHPx / 2, boxPx, boxHPx);
      ctx.clip();
      if (sprite) {
        ctx.drawImage(sprite, -sprite.width / 2, -sprite.height / 2);
      } else {
        renderMeshToCtx(ctx, holoPreviewState.mesh, at.yaw, at.pitch, v.zoom, 0, 0, boxPx, seen.tilt, v);
      }
    } else if (shown) {
      ctx.drawImage(screenArt(shown.img), shown.sx, 0, shown.sw, shown.img.height, -boxPx / 2, -boxHPx / 2, boxPx, boxHPx);
    } else if (holoPreviewState.image) {
      ctx.drawImage(screenArt(holoPreviewState.image), -boxPx / 2, -boxHPx / 2, boxPx, boxHPx);
    } else {
      ctx.fillStyle = pvAlpha(T.acc, 0.25);
      ctx.fillRect(-boxPx / 2, -boxHPx / 2, boxPx, boxHPx);
    }
    ctx.restore();

    if (sliced) {
      // Slice i spans ang ± slice/2 (clockwise from 12 o'clock); both edges are lines through the
      // centre. Each edge fades this copy from 1 (F/2 inside) through 0.5 (on the seam) to 0.
      const dir = [Math.sin(ang), -Math.cos(ang)];
      ctx.globalCompositeOperation = "destination-in";
      const edges = v.copies === 2 ? [ang + slice / 2] : [ang - slice / 2, ang + slice / 2];
      for (const b of edges) {
        const u = [Math.sin(b), -Math.cos(b)];
        const dot = dir[0] * u[0] + dir[1] * u[1];
        let n = [dir[0] - dot * u[0], dir[1] - dot * u[1]];
        const len = Math.hypot(n[0], n[1]) || 1;
        n = [n[0] / len, n[1] / len];
        const g = ctx.createLinearGradient(cx - n[0] * featherPx / 2, cy - n[1] * featherPx / 2,
          cx + n[0] * featherPx / 2, cy + n[1] * featherPx / 2);
        g.addColorStop(0, "rgba(0,0,0,0)");
        g.addColorStop(1, "rgba(0,0,0,1)");
        ctx.fillStyle = g;
        ctx.fillRect(0, 0, W, H);
      }
      if (v.copies > 2) {
        // Both edges also pass the opposite wedge: keep only the half of the disc facing this copy.
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(ang);
        ctx.fillStyle = "#000";
        ctx.fillRect(-W, -H, 2 * W, H + featherPx / 2);
        ctx.restore();
      }
      ctx.globalCompositeOperation = "source-over";
      actx.drawImage(layer, 0, 0);
    }
  }
  if (sliced) {
    actx.globalCompositeOperation = "source-over";
    dctx.drawImage(accum, 0, 0);
  }

  const opticalOn = typeof opticalState !== "undefined" && opticalState && opticalState.enabled && typeof applyOpticalLedPreview === "function";

  if (!opticalOn) {
    dctx.strokeStyle = T.box;
    dctx.setLineDash([3, 3]);
    for (const m of boxes) {
      dctx.save();
      dctx.setTransform(m);
      dctx.strokeRect(-boxPx / 2, -boxHPx / 2, boxPx, boxHPx);
      dctx.restore();
    }
  }
  dctx.restore();

  if (!v.no_test && opticalOn) {
    // Burned calibration patches sit inside the data ring so they diffract and spin with the disc
    dctx.save();
    dctx.fillStyle = "rgba(205, 215, 235, 0.55)";
    for (let t = -2; t <= 2; t++) {
      const a = quarter + Math.PI / 2 + t * 0.22;
      const tx = cx + Math.cos(a) * 41 * pxPerMm;
      const ty = cy + Math.sin(a) * 41 * pxPerMm;
      dctx.save();
      dctx.translate(tx, ty);
      dctx.rotate(a - Math.PI / 2);
      const tileHalf = Math.max(4, Math.round(1.9 * pxPerMm));
      dctx.fillRect(-tileHalf, -tileHalf, tileHalf * 2, tileHalf * 2);
      dctx.restore();
    }
    dctx.restore();
  }

  if (opticalOn) {
    applyOpticalLedPreview(discCanvas, {
      offMode: v.off_mode || "dark",
      [v.vertical ? "tiltY" : "tiltX"]: (v.tilt || 0) * 0.32,
      viewDistCm: v.distance || 40,
    });
  }

  if (discGrid.show) drawDiscGrid(dctx, cx, cy, pxPerMm, v.vertical);
  const mixOverlap = window.drawMixtapeRingOverlay?.(dctx, cx, cy, pxPerMm, { form: "form-hologram", failed: v.unfit, label: discCanvas.id !== "preview-disc-canvas" }) || null;

  if (!v.no_test && !opticalOn) {
    dctx.fillStyle = T.test;
    dctx.strokeStyle = T.testLine;
    dctx.setLineDash([]);
    for (let t = -2; t <= 2; t++) {
      const a = quarter + Math.PI / 2 + t * 0.22;
      const tx = cx + Math.cos(a) * 41 * pxPerMm;
      const ty = cy + Math.sin(a) * 41 * pxPerMm;
      dctx.save();
      dctx.translate(tx, ty);
      dctx.rotate(a - Math.PI / 2);
      const tileHalf = Math.max(5, Math.round(2.1 * pxPerMm));
      dctx.fillRect(-tileHalf, -tileHalf, tileHalf * 2, tileHalf * 2);
      dctx.strokeRect(-tileHalf, -tileHalf, tileHalf * 2, tileHalf * 2);
      dctx.restore();
    }
  }
  dctx.restore();

  if (sizeInfoEl) {
    const fit = isHoloFitRing();
    const where = fit ? " (whole picture, between hub and rim)"
      : v.full_disc ? " (Full disc, experimental)"
      : v.large ? " (Large)" : "";
    const spot = v.move_x || v.move_y ? ` @ X ${v.move_x || 0}, Y ${v.move_y || 0} mm` : vBox ? " @ 3 o'clock" : " @ 12 o'clock";
    const fitted = fitNote(getHoloFormVals(), { used: v, space: v.unfit === undefined ? null : {}, failed: v.unfit });
    const size = vBox ? `${vBox.wMm.toFixed(0)} × ${vBox.hMm.toFixed(0)}`
      : Math.abs(boxWMm - boxHMm) < 0.5 ? boxWMm.toFixed(0) : `${boxWMm.toFixed(0)} × ${boxHMm.toFixed(0)}`;
    const reliefNote = isSplatDepth() ? " · Preview shows true 3D views; the burn is a flatter relief" : "";
    const refused = fit ? ringRefusal(v.mode === "model" ? 1 : pic?.aspect, v.vertical, isBdrDisc) : "";
    sizeInfoEl.textContent = refused || `~${size} mm${where || spot}${!fitted ? "" : window.mixtapeState?.cd_player ? " · made to fit beside the songs" : " · made to fit beside the Mixtape files"}` + reliefNote;
    const warns = [];
    if (!refused && !fit) {
      const { near, far } = holoReach({ ...v, bdr: isBdrDisc }, holoPicAspect(v));
      if (v.large || v.full_disc) warns.push("⚠ Clipped by rim and hole");
      else if (near < 24 || far > 58) warns.push("⚠ Part of the picture is outside the data area and will be cut off");
    }
    if (!refused && mixOverlap) warns.push(mixOverlap);
    for (const text of warns) {
      const warn = document.createElement("span");
      warn.className = "stage-warn";
      warn.textContent = text;
      sizeInfoEl.append(warn);
    }
  }
  if (discCanvas.id === "preview-disc-canvas") syncDiscLegend(!v.no_test);
}

// What the disc on the stage shows, as text: a label drawn into the canvas is too small to read on a phone.
function syncDiscLegend(testTiles) {
  const box = $("#holo-disc-legend");
  if (!box) return;
  const source = holoPreviewState.mesh || holoPreviewState.image || holoPreviewState.depthData;
  const items = [["pic", source ? "Picture" : "Picture area (no source yet)"]];
  const data = window.mixtapeBandText?.();
  if (data) items.push(["data", data]);
  if (testTiles) items.push(["tile", "L/R test tiles"]);
  box.innerHTML = items.map(([kind, text]) => `<span><i class="legend-${kind}" aria-hidden="true"></i>${escapeHtml(text)}</span>`).join("");
}

// Swap L/R burns the views in reverse order: what a head tilt shows is what the opposite tilt showed.
function holoSwapTilt(v) {
  return v.swap ? { ...v, tilt: -(v.tilt || 0) } : v;
}

// The disc holds `views` discrete renders spaced `turn` degrees apart (the
// burn renders yaw + (i - (views-1)/2) * turn). Head tilt -1..1 walks across
// them, so the preview snaps to the view you'd actually see.
function holoViewAt(v) {
  const count = Math.max(2, Math.min(7, Math.round(v.views || 3)));
  const halfSpan = ((count - 1) * (v.turn || 6)) / 2;
  const idx = Math.round(((Math.max(-1, Math.min(1, v.tilt || 0)) + 1) / 2) * (count - 1));
  const frac = count > 1 ? (idx / (count - 1)) * 2 - 1 : 0;
  // Vertical parallax steps the pitch instead; view 1 (tilt -1) is the one from below.
  const off = frac * halfSpan;
  return { count, idx, frac, halfSpan, yaw: v.yaw - (v.vertical ? 0 : off), pitch: v.pitch + (v.vertical ? off : 0) };
}

function getViewPanels(VW, VH, isModal, v) {
  const at = holoViewAt(v);
  const halfTurn = at.halfSpan;
  const tiltYaw = at.yaw;
  if (v.vertical) return verticalViewPanels(VW, VH, isModal, v, at);
  const deg = (angle) => (v.stills ? "" : ` (${angle.toFixed(1)}°)`); // no turn reaches a stereo pair or a frame set
  const tiltLabel = `View ${at.idx + 1}/${at.count}${deg(tiltYaw)}`;
  if (isModal) {
    const padX = 10;
    const topPw = VW - padX * 2;
    const topPh = Math.round(VH * 0.56);
    const topPy = 8;
    const topLabelY = topPy + topPh + 16;
    const botPy = topLabelY + 10;
    const botPh = VH - botPy - 24;
    const botPw = (VW - padX * 3) / 2;
    const botLabelY = VH - 7;
    return [
      { label: tiltLabel, yaw: tiltYaw, px: padX, py: topPy, pw: topPw, ph: topPh, cx: padX + topPw / 2, labelY: topLabelY, highlight: true, shift: at.frac },
      { label: `Left${deg(v.yaw + halfTurn)}`, yaw: v.yaw + halfTurn, px: padX, py: botPy, pw: botPw, ph: botPh, cx: padX + botPw / 2, labelY: botLabelY, shift: -1 },
      { label: `Right${deg(v.yaw - halfTurn)}`, yaw: v.yaw - halfTurn, px: padX * 2 + botPw, py: botPy, pw: botPw, ph: botPh, cx: padX * 2 + botPw * 1.5, labelY: botLabelY, shift: 1 },
    ];
  }
  const padX = 8, gap = 8;
  const usableW = VW - padX * 2 - gap * 2;
  const wSide = Math.round(usableW * 0.26);
  const wMid = usableW - wSide * 2;
  const py = 8, ph = VH - 32, labelY = VH - 8;
  const x1 = padX, x2 = padX + wSide + gap, x3 = x2 + wMid + gap;
  return [
    { label: `Left${deg(v.yaw + halfTurn)}`, yaw: v.yaw + halfTurn, px: x1, py, pw: wSide, ph, cx: x1 + wSide / 2, labelY, shift: -1 },
    { label: tiltLabel, yaw: tiltYaw, px: x2, py, pw: wMid, ph, cx: x2 + wMid / 2, labelY, highlight: true, shift: at.frac },
    { label: `Right${deg(v.yaw - halfTurn)}`, yaw: v.yaw - halfTurn, px: x3, py, pw: wSide, ph, cx: x3 + wSide / 2, labelY, shift: 1 },
  ];
}

// The same panels for vertical parallax: first and last view are named after how the disc is tipped.
function verticalViewPanels(VW, VH, isModal, v, at) {
  const [mid, ends] = [{ pitch: at.pitch, label: `View ${at.idx + 1}/${at.count} (${at.pitch.toFixed(1)}°)` }, {
    "-1": { pitch: v.pitch - at.halfSpan, label: "Top Edge Away" },
    1: { pitch: v.pitch + at.halfSpan, label: "Top Edge Toward" },
  }];
  return getViewPanels(VW, VH, isModal, { ...v, vertical: false })
    .map((p) => ({ ...p, yaw: v.yaw, shift: p.highlight ? at.frac : p.shift, ...(p.highlight ? mid : ends[p.shift]) }));
}

function drawViewPanel(vctx, p, v) {
  const { px, py, pw, ph, labelY, cx, label, highlight } = p;
  // The label names where the head is; with Swap L/R the picture seen there is the opposite view.
  let { yaw, pitch = v.pitch, shift = 0 } = p;
  if (v.swap) [yaw, pitch, shift] = [2 * v.yaw - yaw, 2 * v.pitch - pitch, -shift];
  const T = pvTok();
  vctx.fillStyle = T.tile;
  vctx.strokeStyle = highlight ? T.acc : T.tileLine;
  vctx.lineWidth = highlight ? 1.8 : 1;
  vctx.fillRect(px, py, pw, ph);
  vctx.strokeRect(px, py, pw, ph);

  if (v.mode === "model" && holoPreviewState.mesh) {
    vctx.save();
    const boxPx = Math.min(pw, ph) * 0.9;
    vctx.beginPath();
    vctx.rect(cx - boxPx / 2, py + (ph - boxPx) / 2, boxPx, boxPx);
    vctx.clip();
    renderMeshToCtx(vctx, holoPreviewState.mesh, yaw, pitch, v.zoom, cx, py + ph / 2, boxPx, shift, v);
    vctx.restore();
  } else if (v.mode === "depth" && holoPreviewState.image) {
    drawDepthDisplacedImage(vctx, screenArt(holoPreviewState.image), holoPreviewState.depthData, px, py, pw, ph, shift, v);
  } else if (v.mode === "sbs" && holoPreviewState.image) {
    const pic = holoViewPicture(v, shift); // the half for this view, and its width once a squeezed picture is stretched back
    const img = screenArt(pic.img);
    const wide = img.height * pic.aspect;
    const s = Math.min((pw - 12) / wide, (ph - 12) / img.height);
    vctx.drawImage(img, pic.sx, 0, pic.sw, img.height, cx - (wide * s) / 2, py + ph / 2 - (img.height * s) / 2, wide * s, img.height * s);
  } else if (v.mode === "two" && (holoPreviewState.leftImage || holoPreviewState.rightImage || holoPreviewState.image)) {
    const img = screenArt(shift > 0 ? (holoPreviewState.rightImage || holoPreviewState.image) : (holoPreviewState.leftImage || holoPreviewState.image));
    if (img) {
      const s = Math.min((pw - 12) / img.width, (ph - 12) / img.height);
      vctx.drawImage(img, cx - (img.width * s) / 2, py + ph / 2 - (img.height * s) / 2, img.width * s, img.height * s);
    }
  } else if (v.mode === "frames" && holoPreviewState.frameImages?.length) {
    const arr = holoPreviewState.frameImages;
    const idx = Math.max(0, Math.min(arr.length - 1, Math.round(((shift + 1) / 2) * (arr.length - 1))));
    const img = screenArt(arr[idx]);
    const s = Math.min((pw - 12) / img.width, (ph - 12) / img.height);
    vctx.drawImage(img, cx - (img.width * s) / 2, py + ph / 2 - (img.height * s) / 2, img.width * s, img.height * s);
  } else if (holoPreviewState.image) {
    const img = screenArt(holoPreviewState.image);
    const s = Math.min((pw - 12) / img.width, (ph - 12) / img.height);
    vctx.drawImage(img, cx - (img.width * s) / 2, py + ph / 2 - (img.height * s) / 2, img.width * s, img.height * s);
  } else {
    vctx.fillStyle = T.ink2;
    vctx.font = "12px sans-serif";
    vctx.textAlign = "center";
    vctx.fillText("No model", cx, py + ph / 2);
  }

  vctx.fillStyle = highlight ? T.accText : T.ink;
  vctx.font = "12px sans-serif";
  vctx.textAlign = "center";
  vctx.fillText(label, cx, labelY);
}

function drawViewsCanvas(viewsCanvas, v, isModal) {
  if (!viewsCanvas) return;
  const vctx = viewsCanvas.getContext("2d");
  const VW = viewsCanvas.width, VH = viewsCanvas.height;
  vctx.clearRect(0, 0, VW, VH);
  getViewPanels(VW, VH, isModal, v).forEach((p) => drawViewPanel(vctx, p, v));
}

function drawTiltPanelOnCanvas(viewsCanvas, v, isModal) {
  if (!viewsCanvas) return;
  const vctx = viewsCanvas.getContext("2d");
  const p = getViewPanels(viewsCanvas.width, viewsCanvas.height, isModal, v).find((x) => x.highlight);
  if (!p) return;
  vctx.clearRect(p.px - 2, p.py - 2, p.pw + 4, p.labelY - p.py + 8);
  drawViewPanel(vctx, p, v);
}

function drawAngleFanSvg(v) {
  const svg = $("#angle-fan-svg");
  if (!svg) return;
  const cx = 190, cy = 82, R = 60;
  const count = Math.max(2, Math.min(7, Math.round(v.views || 3)));
  const totalSpan = Math.min(120, Math.max(8, (count - 1) * (v.turn || 6) * 2.2));
  const halfSpan = totalSpan / 2;
  const tiltDeg = v.tilt * halfSpan;
  const toRad = (deg) => ((deg - 90) * Math.PI) / 180;

  let rays = "";
  for (let i = 0; i < count; i++) {
    const frac = count === 1 ? 0 : (i / (count - 1)) * 2 - 1;
    const deg = frac * halfSpan;
    const realOffset = frac * ((count - 1) * (v.turn || 6) * 0.5);
    const rad = toRad(deg);
    const x2 = cx + Math.cos(rad) * R;
    const y2 = cy + Math.sin(rad) * R;
    const isNear = Math.abs(v.tilt - frac) < (1 / Math.max(2, count));
    const col = isNear ? "var(--acc)" : "var(--ink2)";
    rays += `<line x1="${cx}" y1="${cy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" style="stroke:${col}" stroke-width="${isNear ? 2.2 : 1.2}" stroke-dasharray="${isNear ? "" : "3 2"}" opacity="${isNear ? 0.95 : 0.65}"/>`;
    rays += `<circle class="fan-dot" data-tilt-frac="${frac.toFixed(2)}" cx="${x2.toFixed(1)}" cy="${y2.toFixed(1)}" r="${isNear ? 6 : 4.5}" stroke-width="1.2" style="cursor:pointer;fill:${isNear ? "var(--acc)" : "var(--acc-text)"};stroke:var(--surface2)"><title>View ${i + 1}${v.stills ? "" : `: ${(v.vertical ? v.pitch + realOffset : v.yaw - realOffset).toFixed(1)}°`}</title></circle>`;
    if (!v.stills) rays += `<text x="${(cx + Math.cos(rad) * (R + 13)).toFixed(1)}" y="${(cy + Math.sin(rad) * (R + 13) + 3).toFixed(1)}" style="fill:${isNear ? "var(--text)" : "var(--ink)"}" font-size="9" text-anchor="middle">${(realOffset >= 0 ? "+" : "") + realOffset.toFixed(0)}°</text>`;
  }

  // Active head tilt pointer ray
  const tRad = toRad(tiltDeg);
  const tx = cx + Math.cos(tRad) * (R - 6);
  const ty = cy + Math.sin(tRad) * (R - 6);

  const distCm = Math.max(15, v.distance || 40);
  const eyeSepDeg = (2 * Math.atan(3.25 / distCm) * 180) / Math.PI;
  const totalRealSpan = (count - 1) * (v.turn || 6);

  svg.innerHTML = `
    <path d="M ${cx - 56} ${cy} A 56 56 0 0 1 ${cx + 56} ${cy}" fill="none" style="stroke:var(--d-grid2)" stroke-width="1.2" stroke-dasharray="3 3"/>
    ${rays}
    <line x1="${cx}" y1="${cy}" x2="${tx.toFixed(1)}" y2="${ty.toFixed(1)}" stroke="#f472b6" stroke-width="2.2"/>
    <rect x="${cx - 26}" y="${cy - 4}" width="52" height="8" rx="4" style="fill:var(--tint);stroke:var(--acc)" stroke-width="1.4"/>
    <text x="12" y="18" style="fill:var(--ink)" font-size="9.5">Angle Fan (${count} views${v.stills ? "" : ` · ${v.turn}° step`})</text>
    ${v.stills ? "" : `<text x="368" y="18" style="fill:var(--acc-text)" font-size="9.5" text-anchor="end">Span ±${(totalRealSpan / 2).toFixed(1)}° · ${Math.round(distCm)} cm</text>`}
  `;

  // Update live plain-English insight chips for Hologram & Depth controls
  const holoInsight = $("#holo-param-insight");
  if (holoInsight) {
    const feel =
      totalRealSpan < 8 ? "subtle micro-parallax"
      : totalRealSpan <= 20 ? "balanced, natural 3D depth"
      : totalRealSpan <= 36 ? "dramatic pop-out / wide turn"
      : "very wide jump between views (may feel snappy)";
    if (v.stills) holoInsight.innerHTML = `<span><strong>${count} views</strong>, one for each picture · Tilting the disc changes which one you see.</span>`;
    else if (v.vertical) holoInsight.innerHTML = `<span><strong>${count} views × ${v.turn}° = ${totalRealSpan.toFixed(1)}° total sweep, up and down</strong> · Both eyes see the same view; tilting the disc toward or away from you changes it.</span>`;
    else holoInsight.innerHTML = `<span><strong>${count} views × ${v.turn}° = ${totalRealSpan.toFixed(1)}° total sweep</strong> · At <strong>${Math.round(distCm)} cm</strong>, your eyes (6.5 cm apart) span <strong>~${eyeSepDeg.toFixed(1)}°</strong> → ${feel}.</span>`;
    if (v.mode === "model" && holoPreviewState.mesh) {
      const mm = holoMovementMm(holoPreviewState.mesh, v);
      const faint = mm / (count - 1) < v.detail;
      holoInsight.innerHTML += `<span>Parts of the model move up to <strong>${mm.toFixed(1)} mm</strong> between the first and last view.${faint ? " That is too little to see: raise the turn or the width." : ""}</span>`;
      const fit = Math.floor(holoFitZoom(holoPreviewState.mesh, v) * 20) / 20;
      if (v.zoom > fit + 0.001) holoInsight.innerHTML += `<span><strong>Zoom ${v.zoom}× cuts the model off</strong> at the dashed frame, on the disc too. <button type="button" class="btn secondary small" data-fit-zoom="${fit}">Use ${fit}×</button></span>`;
    }
  }
  const depthSummary = $("#depth-param-summary");
  if (depthSummary) {
    const nearCol = v.invert_depth ? "Black pops out" : "White pops out";
    const focTxt =
      v.focus <= 0.2 ? `Focus ${v.focus.toFixed(2)} (scene mostly pops out toward you)`
      : v.focus >= 0.8 ? `Focus ${v.focus.toFixed(2)} (scene mostly sinks behind disc)`
      : `Focus ${v.focus.toFixed(2)} (mid-depth sits on disc surface)`;
    const strTxt =
      v.strength <= 2 ? `${v.strength.toFixed(1)}% subtle relief`
      : v.strength <= 5 ? `${v.strength.toFixed(1)}% balanced 3D`
      : `${v.strength.toFixed(1)}% strong pop-out`;
    depthSummary.textContent = `${nearCol} · ${focTxt} · ${strTxt}`;
  }
}

$("#holo-param-insight")?.addEventListener("click", (e) => {
  const fit = e.target.closest("[data-fit-zoom]")?.dataset.fitZoom;
  const input = $("#form-hologram")?.querySelector('[name="zoom"]');
  if (!fit || !input) return;
  input.value = fit;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
});

$("#angle-fan-svg")?.addEventListener("click", (e) => {
  const dot = e.target.closest(".fan-dot[data-tilt-frac]");
  if (!dot) return;
  syncTiltSliders(dot.dataset.tiltFrac);
  scheduleTiltOnly();
});

function drawHoloPreview() {
  holoPreviewState.rafPending = false;
  const discCanvas = $("#preview-disc-canvas");
  const viewsCanvas = $("#preview-views-canvas");
  if (!discCanvas || !viewsCanvas) return;

  syncHoloFitRing(); // the picture may have changed shape
  const v = getHoloFormVals();
  drawDiscCanvas(discCanvas, $("#preview-size-info"), v);
  drawViewsCanvas(viewsCanvas, v, false);
  drawAngleFanSvg(v);

  const angleTxt = `Yaw ${v.yaw}° · Pitch ${v.pitch}° · Zoom ${v.zoom.toFixed(1)}× · Turn ${v.turn}°`;
  if ($("#preview-angle-info")) $("#preview-angle-info").textContent = angleTxt;

  if (isPreviewModalOpen()) {
    drawDiscCanvas($("#modal-disc-canvas"), $("#modal-preview-size-info"), v);
    drawViewsCanvas($("#modal-views-canvas"), v, true);
    if ($("#modal-preview-angle-info")) $("#modal-preview-angle-info").textContent = angleTxt;
  }
}

function drawTiltOnly() {
  holoPreviewState.tiltRafPending = false;
  const v = getHoloFormVals();
  drawDiscCanvas($("#preview-disc-canvas"), $("#preview-size-info"), v);
  drawTiltPanelOnCanvas($("#preview-views-canvas"), v, false);
  drawAngleFanSvg(v);
  if (isPreviewModalOpen()) {
    drawDiscCanvas($("#modal-disc-canvas"), $("#modal-preview-size-info"), v);
    drawTiltPanelOnCanvas($("#modal-views-canvas"), v, true);
  }
}

function scheduleTiltOnly() {
  if (!holoPreviewState.tiltRafPending) {
    holoPreviewState.tiltRafPending = true;
    requestAnimationFrame(drawTiltOnly);
  }
}

function scheduleHoloPreview() {
  syncStillPlaneField();
  if (!holoPreviewState.rafPending) {
    holoPreviewState.rafPending = true;
    requestAnimationFrame(drawHoloPreview);
  }
}

function syncTiltSliders(val) {
  if ($("#preview-tilt")) $("#preview-tilt").value = String(val);
  if ($("#modal-preview-tilt")) $("#modal-preview-tilt").value = String(val);
}

function resetHoloView() {
  if (holoPreviewState.wiggleTimer) toggleHoloWiggle();
  syncTiltSliders(0);
  const form = $("#form-hologram");
  if (!form) return;
  const yawIn = form.querySelector('[name="yaw"]');
  const pitchIn = form.querySelector('[name="pitch"]');
  const zoomIn = form.querySelector('[name="zoom"]');
  if (yawIn) yawIn.value = "0";
  if (pitchIn) pitchIn.value = "0";
  if (zoomIn) zoomIn.value = "1.0";
  scheduleHoloPreview();
}

function toggleHoloWiggle() {
  const btns = [$("#btn-preview-wiggle"), $("#btn-modal-wiggle")].filter(Boolean);
  if (holoPreviewState.wiggleTimer) {
    clearInterval(holoPreviewState.wiggleTimer);
    holoPreviewState.wiggleTimer = null;
    btns.forEach((b) => { b.textContent = "Auto-Wiggle"; });
    return;
  }
  btns.forEach((b) => { b.textContent = "Stop Wiggle"; });
  let t = 0;
  holoPreviewState.wiggleTimer = setInterval(() => {
    // Nothing to repaint while the preview is out of sight; it carries on when it is back.
    if (!$("#tab-hologram")?.classList.contains("active") && !isPreviewModalOpen()) return;
    const spd = parseFloat($("#wiggle-speed")?.value || "1.0") || 1.0;
    t += 0.11 * spd;
    syncTiltSliders(Math.sin(t).toFixed(2));
    scheduleTiltOnly();
  }, 40);
}

$("#wiggle-speed")?.addEventListener("input", (e) => {
  if ($("#modal-wiggle-speed")) $("#modal-wiggle-speed").value = e.target.value;
});
$("#modal-wiggle-speed")?.addEventListener("input", (e) => {
  if ($("#wiggle-speed")) $("#wiggle-speed").value = e.target.value;
});

function openHoloPreviewModal() {
  const modal = $("#preview-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
  if ($("#modal-preview-tilt") && $("#preview-tilt")) {
    $("#modal-preview-tilt").value = $("#preview-tilt").value;
  }
  if ($("#modal-preview-status") && $("#preview-status")) {
    $("#modal-preview-status").textContent = $("#preview-status").textContent;
  }
  drawHoloPreview();
}

function closeHoloPreviewModal() {
  $("#preview-modal")?.classList.add("hidden");
}

function bindHoloInteractions(canvas) {
  const form = $("#form-hologram");
  if (!canvas || !form) return;
  const yawIn = form.querySelector('[name="yaw"]');
  const pitchIn = form.querySelector('[name="pitch"]');
  const zoomIn = form.querySelector('[name="zoom"]');

  let drag = null;

  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    drag = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      startYaw: parseFloat(yawIn?.value || "0") || 0,
      startPitch: parseFloat(pitchIn?.value || "0") || 0,
    };
    canvas.classList.add("dragging");
    try { canvas.setPointerCapture(e.pointerId); } catch (err) {}
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    const dx = e.clientX - drag.startX;
    const dy = e.clientY - drag.startY;
    let nextYaw = Math.round(drag.startYaw + dx * 0.5);
    while (nextYaw > 180) nextYaw -= 360;
    while (nextYaw < -180) nextYaw += 360;
    const nextPitch = Math.max(-85, Math.min(85, Math.round(drag.startPitch + dy * 0.5)));
    if (yawIn) yawIn.value = String(nextYaw);
    if (pitchIn) pitchIn.value = String(nextPitch);
    scheduleHoloPreview();
  });

  const endDrag = (e) => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    canvas.classList.remove("dragging");
    try {
      if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
    } catch (err) {}
    drag = null;
  };
  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);

  canvas.addEventListener("wheel", (e) => {
    if (!e.deltaY) return;
    e.preventDefault();
    const cur = parseFloat(zoomIn?.value || "1.0");
    const base = Number.isFinite(cur) ? cur : 1.0;
    const step = e.deltaY < 0 ? 0.1 : -0.1;
    const next = Math.max(0.2, Math.min(3.0, Math.round((base + step) * 10) / 10));
    if (zoomIn) zoomIn.value = next.toFixed(1);
    scheduleHoloPreview();
  }, { passive: false });
}

// Grid overlay and snap for the disc layout preview. The on/off state is a UI preference kept in
// localStorage; the grid size lives in Settings (disc_grid_mm).
const DISC_GRID_LS_KEY = "holoburn.discGrid";
const discGrid = (() => {
  try { return { show: false, snap: false, ...JSON.parse(localStorage.getItem(DISC_GRID_LS_KEY) || "{}") }; }
  catch (_) { return { show: false, snap: false }; }
})();
function discGridMm() {
  return Math.max(1, Math.min(20, Number(discGrid.mm || appSettings.disc_grid_mm) || 5));
}
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-show-disc]")) openHoloPreviewModal();
});

function initDiscGridToggles() {
  const sync = () => {
    if (!discGrid.show) discGrid.snap = false;
    const mm = String(discGridMm());
    for (const id of ["#btn-disc-grid", "#btn-modal-disc-grid"]) {
      $(id)?.setAttribute("aria-pressed", String(!!discGrid.show));
    }
    for (const id of ["#btn-disc-snap", "#btn-modal-disc-snap"]) {
      const b = $(id);
      if (b) {
        b.setAttribute("aria-pressed", String(!!discGrid.snap));
      }
    }
    for (const id of ["#disc-grid-size", "#modal-disc-grid-size"]) {
      const s = $(id);
      if (s) {
        s.classList.toggle("hidden", !discGrid.show);
        if ([...s.options].some((o) => o.value === mm)) s.value = mm;
      }
    }
    try { localStorage.setItem(DISC_GRID_LS_KEY, JSON.stringify(discGrid)); } catch (_) {}
  };
  for (const id of ["#btn-disc-grid", "#btn-modal-disc-grid"]) {
    $(id)?.addEventListener("click", () => {
      discGrid.show = !discGrid.show;
      if (!discGrid.show) discGrid.snap = false;
      sync();
      scheduleHoloPreview();
    });
  }
  for (const id of ["#btn-disc-snap", "#btn-modal-disc-snap"]) {
    $(id)?.addEventListener("click", () => {
      if (!discGrid.show) discGrid.show = discGrid.snap = true;
      else discGrid.snap = !discGrid.snap;
      sync();
      scheduleHoloPreview();
    });
  }
  for (const id of ["#disc-grid-size", "#modal-disc-grid-size"]) {
    $(id)?.addEventListener("change", (e) => {
      discGrid.mm = Number(e.target.value) || 5;
      appSettings.disc_grid_mm = discGrid.mm;
      sync();
      scheduleHoloPreview();
    });
  }
  sync();
}

// Grid lines every disc_grid_mm, through the default picture centre (0, 41 mm up; 41 mm right on a vertical disc),
// clipped to the disc.
function drawDiscGrid(dctx, cx, cy, pxPerMm, vertical = false) {
  const g = discGridMm();
  const R = 60 * pxPerMm;
  const ox = cx + (vertical ? 41 * pxPerMm : 0);
  const oy = cy - (vertical ? 0 : 41 * pxPerMm);
  dctx.save();
  dctx.beginPath();
  dctx.arc(cx, cy, R, 0, Math.PI * 2);
  dctx.clip();
  dctx.setLineDash([]);
  dctx.lineWidth = 1;
  const n = Math.ceil(120 / g) + 1;
  const T = pvTok();
  for (let k = -n; k <= n; k++) {
    const major = k === 0;
    const minorEvery = g < 2.5 ? 5 : 1; // thin lines get crowded at small sizes: emphasise every 5th
    dctx.strokeStyle = major ? T.axis : (k % minorEvery === 0 && minorEvery > 1 ? T.grid2 : T.grid);
    const x = Math.round(ox + k * g * pxPerMm) + 0.5;
    const y = Math.round(oy + k * g * pxPerMm) + 0.5;
    if (Math.abs(x - cx) <= R + 1) { dctx.beginPath(); dctx.moveTo(x, cy - R); dctx.lineTo(x, cy + R); dctx.stroke(); }
    if (Math.abs(y - cy) <= R + 1) { dctx.beginPath(); dctx.moveTo(cx - R, y); dctx.lineTo(cx + R, y); dctx.stroke(); }
  }
  dctx.restore();
}

// A press becomes a drag only after a few pixels, so a click or a shaky tap moves nothing.
const DRAG_SLOP_PX = 6;
function dragStarted(drag, e) {
  if (!drag.moved) drag.moved = Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) >= DRAG_SLOP_PX;
  return drag.moved;
}

// Is this point on one of the pictures paintDiscCanvas drew (its _picBoxes)?
function pictureAt(canvas, point) {
  const rect = canvas.getBoundingClientRect();
  const px = (point.clientX - rect.left) * (canvas.width / (rect.width || 1));
  const py = (point.clientY - rect.top) * (canvas.height / (rect.height || 1));
  return (canvas._picBoxes || []).some(({ m, w, h }) => {
    const det = m.a * m.d - m.b * m.c;
    if (!det) return false;
    const x = (m.d * (px - m.e) - m.c * (py - m.f)) / det;
    const y = (m.a * (py - m.f) - m.b * (px - m.e)) / det;
    return Math.abs(x) <= w / 2 && Math.abs(y) <= h / 2;
  });
}

function bindDiscInteractions(canvas) {
  const form = $("#form-hologram");
  if (!canvas || !form) return;
  const xIn = form.querySelector('[name="move_x"]');
  const yIn = form.querySelector('[name="move_y"]');
  const wIn = form.querySelector('[name="width"]');
  const largeIn = $("#holo-large-input");

  let drag = null;
  // A finger takes the picture only when it starts on it; anywhere else it scrolls the page.
  canvas.addEventListener("touchstart", (e) => {
    if (e.touches.length === 1 && pictureAt(canvas, e.touches[0])) e.preventDefault();
  }, { passive: false });
  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    if (e.pointerType === "touch" && !pictureAt(canvas, e)) return;
    drag = {
      pointerId: e.pointerId,
      x0: e.clientX,
      y0: e.clientY,
      startX: e.clientX,
      startY: e.clientY,
      startMoveX: parseFloat(xIn?.value || "0") || 0,
      startMoveY: parseFloat(yIn?.value || "0") || 0,
    };
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.pointerId || !dragStarted(drag, e)) return;
    const rect = canvas.getBoundingClientRect();
    const pxPerMmCss = ((rect.width || 360) * 0.46) / 60;
    const dxMm = (e.clientX - drag.startX) / pxPerMmCss;
    const dyMm = -(e.clientY - drag.startY) / pxPerMmCss;
    // Snap (toggle under the disc; hold Alt to drag freely) rounds to the grid, else to 1 mm.
    const step = discGrid.snap && !e.altKey ? discGridMm() : 1;
    const snap = (val, lo, hi) => {
      const r = Math.round(val / step) * step;
      return Math.round(Math.max(lo, Math.min(hi, r)) * 100) / 100;
    };
    const lim = holoMoveLimits({ ...getHoloFormVals(), bdr: isBdrPresetId($('#form-hologram [name="preset"]')?.value || "") });
    setHoloFitRing(false);
    const nextX = snap(drag.startMoveX + dxMm, ...lim.x);
    const nextY = snap(drag.startMoveY + dyMm, ...lim.y);
    if (xIn) xIn.value = String(nextX);
    if (yIn) yIn.value = String(nextY);
    if ($("#size-preset-select")) $("#size-preset-select").value = "custom";
    setCoverageCardActive("#holo-coverage-cards", "custom");
    updateHoloDrawerSummaries();
    scheduleHoloPreview();
  });

  const endDrag = (e) => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    try {
      if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
    } catch (_) {}
    drag = null;
  };
  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);

  canvas.addEventListener("wheel", (e) => {
    if (!e.deltaY || !pictureAt(canvas, e)) return; // off the picture the page scrolls
    e.preventDefault();
    const curW = parseFloat(wIn?.value || "50") || 50;
    const step = e.deltaY < 0 ? 4 : -4;
    const nextW = Math.max(15, Math.min(116, Math.round(curW + step)));
    setHoloFitRing(false);
    if (wIn) {
      wIn.value = String(nextW);
      wIn.dispatchEvent(new Event("input", { bubbles: true }));
    }
    if (largeIn) largeIn.value = nextW > 55 || isHoloFullDisc() ? "true" : "false";
    if ($("#size-preset-select")) $("#size-preset-select").value = "custom";
    setCoverageCardActive("#holo-coverage-cards", "custom");
    updateHoloDrawerSummaries();
    scheduleHoloPreview();
  }, { passive: false });
}

function setHoloPreviewStatus(text) {
  if ($("#preview-status")) $("#preview-status").textContent = text;
  if ($("#modal-preview-status")) $("#modal-preview-status").textContent = text;
}

function setHoloLoading(state) {
  const ov = $("#holo-load-overlay");
  if (!ov) return;
  if (!state) { ov.classList.add("hidden"); return; }
  ov.classList.remove("hidden");
  if ($("#holo-load-text")) $("#holo-load-text").textContent = state.text;
  if ($("#holo-load-name")) $("#holo-load-name").textContent = state.name || "";
  const bar = $("#holo-load-bar");
  if (bar) {
    bar.hidden = state.progress == null;
    if ($("#holo-load-fill")) $("#holo-load-fill").style.width = `${Math.round((state.progress || 0) * 100)}%`;
  }
}

// fetch() can't report upload progress, so big uploads go through XHR.
function postFormWithProgress(url, fd, onUpload, signal) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.responseType = "text";
    if (onUpload) {
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) onUpload(e.loaded / e.total); };
      xhr.upload.onload = () => onUpload(1);
    }
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (_) {}
      resolve({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, data });
    };
    xhr.onerror = () => reject(new Error("The connection was lost while uploading."));
    xhr.onabort = () => reject(new DOMException("Cancelled.", "AbortError"));
    signal?.addEventListener("abort", () => xhr.abort());
    xhr.send(fd);
  });
}

async function loadMeshPreview({ file = null, sample = "", texture = null, libraryItemId = "", name = "" }) {
  const seq = (holoPreviewState.loadSeq = (holoPreviewState.loadSeq || 0) + 1);
  const current = () => seq === holoPreviewState.loadSeq;
  if (!file && !sample && !libraryItemId) {
    holoPreviewState.mesh = null;
    setHoloLoading(null);
    setHoloPreviewStatus("No model");
    scheduleHoloPreview();
    return;
  }
  const label = name || file?.name || sample || "Asset Library item";
  const sizeTag = file?.size ? ` (${(file.size / 1048576).toFixed(file.size > 10485760 ? 0 : 1)} MB)` : "";
  setHoloPreviewStatus("Loading 3D mesh…");
  setHoloLoading(file ? { text: "Uploading model… 0%", progress: 0, name: label + sizeTag } : { text: "Loading model…", name: label });
  const fd = new FormData();
  if (file) fd.append("model_file", file);
  else if (libraryItemId) fd.append("library_item_id", libraryItemId);
  else fd.append("sample_model", sample);
  if (texture) fd.append("texture_file", texture);
  try {
    const res = await postFormWithProgress("/api/preview/mesh", fd, file ? (f) => {
      if (!current()) return;
      if (f >= 1) setHoloLoading({ text: "Processing mesh…", name: label + sizeTag });
      else setHoloLoading({ text: `Uploading model… ${Math.round(f * 100)}%`, progress: f, name: label + sizeTag });
    } : null);
    if (!current()) return; // a newer model was picked while this one loaded
    if (!res.ok || !res.data) throw new Error(res.data?.detail || `Preview failed (HTTP ${res.status})`);
    holoPreviewState.mesh = res.data;
    const shEl = $("#holo-shader-mode");
    if (shEl && typeof populateShaderSelect === "function") {
      populateShaderSelect(shEl, res.data.model_shaders || [], shEl.value || "standard");
    }
    const texTag = (holoPreviewState.mesh.colors || holoPreviewState.mesh.texture) ? " · textured" : "";
    const fmtTag = holoPreviewState.mesh.archive_info?.format ? ` · ${holoPreviewState.mesh.archive_info.format.toUpperCase()}` : "";
    const parts = holoPreviewState.mesh.archive_info?.part_count;
    const partTag = parts > 1 ? ` · ${parts} parts` : "";
    setHoloPreviewStatus(`${holoPreviewState.mesh.preview_faces.toLocaleString()} tris${texTag}${fmtTag}${partTag}`);
  } catch (e) {
    if (!current()) return;
    holoPreviewState.mesh = null;
    setHoloPreviewStatus(failReason(e) || "Preview error");
  }
  setHoloLoading(null);
  scheduleHoloPreview();
}

function drawDepthDisplacedImage(ctx, img, depthData, px, py, pw, ph, shift, v) {
  const s = Math.min((pw - 12) / img.width, (ph - 12) / img.height);
  const dw = Math.max(16, Math.round(img.width * s));
  const dh = Math.max(16, Math.round(img.height * s));
  const ox = Math.round(px + (pw - dw) / 2);
  const oy = Math.round(py + (ph - dh) / 2);
  if (!depthData || Math.abs(shift) < 0.01) {
    ctx.drawImage(img, ox, oy, dw, dh);
    return;
  }
  const szW = Math.min(140, dw), szH = Math.min(140, dh);
  if (!drawDepthDisplacedImage._src) drawDepthDisplacedImage._src = document.createElement("canvas");
  if (!drawDepthDisplacedImage._dst) drawDepthDisplacedImage._dst = document.createElement("canvas");
  const sc = drawDepthDisplacedImage._src, dc = drawDepthDisplacedImage._dst;
  if (sc.width !== szW || sc.height !== szH) { sc.width = szW; sc.height = szH; }
  if (dc.width !== szW || dc.height !== szH) { dc.width = szW; dc.height = szH; }
  const sctx = sc.getContext("2d", { willReadFrequently: true });
  sctx.clearRect(0, 0, szW, szH);
  sctx.drawImage(img, 0, 0, szW, szH);
  const srcPix = sctx.getImageData(0, 0, szW, szH).data;
  const dctx = dc.getContext("2d");
  const outImg = dctx.createImageData(szW, szH);
  const dstPix = outImg.data;
  const vertical = !!v.vertical; // near parts move down as the view rises (shift > 0)
  const maxShiftPx = (v.strength / 100) * (vertical ? szH : szW) * 1.45;
  const focus = Math.max(0, Math.min(1, v.focus ?? 0.5));
  const inv = !!v.invert_depth;
  const dwMap = depthData.w, dhMap = depthData.h, dArr = depthData.lum;

  for (let y = 0; y < szH; y++) {
    const dy = Math.min(dhMap - 1, Math.floor((y * dhMap) / szH));
    for (let x = 0; x < szW; x++) {
      const dx = Math.min(dwMap - 1, Math.floor((x * dwMap) / szW));
      let depthVal = dArr[dy * dwMap + dx] / 255;
      if (inv) depthVal = 1 - depthVal;
      // Seen from the left (shift < 0) near parts sit further right.
      const disp = (depthVal - focus) * (vertical ? shift : -shift) * maxShiftPx;
      const srcX = vertical ? x : Math.max(0, Math.min(szW - 1, Math.round(x - disp)));
      const srcY = vertical ? Math.max(0, Math.min(szH - 1, Math.round(y - disp))) : y;
      const si = (srcY * szW + srcX) * 4;
      const di = (y * szW + x) * 4;
      dstPix[di] = srcPix[si];
      dstPix[di + 1] = srcPix[si + 1];
      dstPix[di + 2] = srcPix[si + 2];
      dstPix[di + 3] = srcPix[si + 3];
    }
  }
  dctx.putImageData(outImg, 0, 0);
  ctx.drawImage(dc, ox, oy, dw, dh);
}

function sampleDepthMapImage(img) {
  const w = 128, h = 128;
  const c = document.createElement("canvas");
  c.width = w; c.height = h;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(img, 0, 0, w, h);
  const d = ctx.getImageData(0, 0, w, h).data;
  const lum = new Uint8Array(w * h);
  for (let i = 0, p = 0; i < lum.length; i++, p += 4) {
    lum[i] = Math.round(0.299 * d[p] + 0.587 * d[p + 1] + 0.114 * d[p + 2]);
  }
  return { w, h, lum };
}

function loadDepthFilePreview(fileOrUrl) {
  const current = previewTicket("holo-depth");
  if (!fileOrUrl) {
    holoPreviewState.depthData = null;
    scheduleHoloPreview();
    return;
  }
  const isFile = typeof fileOrUrl !== "string";
  const url = isFile ? URL.createObjectURL(fileOrUrl) : fileOrUrl;
  const img = new Image();
  img.onload = () => {
    if (isFile) URL.revokeObjectURL(url);
    if (!current()) return;
    holoPreviewState.depthData = sampleDepthMapImage(img);
    scheduleHoloPreview();
  };
  img.src = url;
}

function loadImagePreview(fileOrUrl, label = "") {
  const current = previewTicket("holo-image");
  if (!fileOrUrl) {
    holoPreviewState.image = null;
    setHoloPreviewStatus("Waiting for image");
    scheduleHoloPreview();
    return;
  }
  const isFile = typeof fileOrUrl !== "string";
  const url = isFile ? URL.createObjectURL(fileOrUrl) : fileOrUrl;
  const img = new Image();
  img.onload = () => {
    if (isFile) URL.revokeObjectURL(url);
    if (!current()) return;
    holoPreviewState.image = img;
    setHoloPreviewStatus(label ? `${label} (${img.width}×${img.height})` : `${img.width}×${img.height} px`);
    scheduleHoloPreview();
  };
  img.src = url;
}

function initHoloPreview() {
  const form = $("#form-hologram");
  if (!form) return;

  const modelInput = form.querySelector('[name="model_file"]');
  const texInput = form.querySelector('[name="texture_file"]');
  const sampleSel = $("#sample-model-select");
  const libInput = $("#holo-library-item-id");
  const reloadMesh = () => {
    const f = modelInput?.files?.[0] || null;
    const s = f ? "" : (sampleSel?.value || "");
    const lid = (!f && !s) ? (libInput?.value || "") : "";
    const t = texInput?.files?.[0] || null;
    const name = f ? f.name
      : s ? (sampleSel?.selectedOptions?.[0]?.textContent?.trim() || s)
      : ($("#holo-library-name")?.textContent?.trim() || "");
    loadMeshPreview({ file: f, sample: s, texture: t, libraryItemId: lid, name });
  };
  modelInput?.addEventListener("change", async (e) => {
    const f = e.target.files?.[0];
    if (!f) {
      reloadMesh();
      return;
    }
    if (sampleSel) sampleSel.value = "";
    if (libInput) libInput.value = "";
    $("#holo-library-banner")?.classList.add("hidden");
    const saved = await autoImportFileToLibrary(f, {
      onStart: () => setHoloLoading({ text: "Saving to Asset Library…", name: f.name }),
    });
    if (saved) {
      bindLibraryAssetToTab("hologram", saved, { switchToTab: false, keepTexture: true });
      return;
    }
    reloadMesh();
  });
  texInput?.addEventListener("change", reloadMesh);
  $("#holo-shader-mode")?.addEventListener("change", (e) => {
    scheduleHoloPreview();
    const libId = $("#holo-library-item-id")?.value;
    const val = (e.target.value || "standard").toLowerCase();
    if (libId) {
      const idx = libState.items.findIndex((x) => x.id === libId);
      if (idx >= 0) libState.items[idx].shader_mode = val;
      if (libState.selectedItem?.id === libId) {
        libState.selectedItem.shader_mode = val;
        if ($("#lib-shader-select")) $("#lib-shader-select").value = val;
      }
      fetch(`/api/library/${encodeURIComponent(libId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ shader_mode: val }),
      }).then((r) => (r.ok ? r.json() : null)).then((d) => {
        if (d?.item) {
          const i = libState.items.findIndex((x) => x.id === libId);
          if (i >= 0) libState.items[i] = d.item;
          if (d.thumb_updated) refreshLibCardThumb(libId, d.item.thumb_v || 1);
        }
      }).catch(() => {});
    }
  });
  sampleSel?.addEventListener("change", (e) => {
    const val = e.target.value;
    if (val) {
      if (modelInput) modelInput.value = "";
      if (libInput) libInput.value = "";
      $("#holo-library-banner")?.classList.add("hidden");
    }
    reloadMesh();
  });
  ["image_file", "sbs_file"].forEach((name) => {
    form.querySelector(`[name="${name}"]`)?.addEventListener("change", (e) => {
      loadImagePreview(e.target.files?.[0]);
    });
  });
  form.querySelector('[name="depth_file"]')?.addEventListener("change", (e) => {
    loadDepthFilePreview(e.target.files?.[0]);
  });
  form.querySelector('[name="left_file"]')?.addEventListener("change", (e) => {
    const f = e.target.files?.[0];
    const current = previewTicket("holo-left");
    if (!f) { holoPreviewState.leftImage = null; scheduleHoloPreview(); return; }
    const pictureCurrent = previewTicket("holo-image");
    const url = URL.createObjectURL(f);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      if (!current()) return;
      holoPreviewState.leftImage = img;
      if (pictureCurrent()) holoPreviewState.image = img;
      scheduleHoloPreview();
    };
    img.src = url;
  });
  form.querySelector('[name="right_file"]')?.addEventListener("change", (e) => {
    const f = e.target.files?.[0];
    const current = previewTicket("holo-right");
    if (!f) { holoPreviewState.rightImage = null; scheduleHoloPreview(); return; }
    const url = URL.createObjectURL(f);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      if (!current()) return;
      holoPreviewState.rightImage = img;
      scheduleHoloPreview();
    };
    img.src = url;
  });
  form.querySelector('[name="frame_files"]')?.addEventListener("change", (e) => {
    const files = Array.from(e.target.files || []).slice(0, 7);
    const current = previewTicket("holo-image");
    if (!files.length) { holoPreviewState.frameImages = []; holoPreviewState.image = null; scheduleHoloPreview(); return; }
    const imgs = new Array(files.length);
    let done = 0;
    files.forEach((f, idx) => {
      const url = URL.createObjectURL(f);
      const img = new Image();
      img.onload = () => {
        imgs[idx] = img;
        URL.revokeObjectURL(url);
        if (++done === files.length && current()) {
          holoPreviewState.frameImages = imgs;
          holoPreviewState.image = imgs[Math.floor(imgs.length / 2)];
          setHoloPreviewStatus(`${imgs.length} frames loaded`);
          scheduleHoloPreview();
        }
      };
      img.src = url;
    });
  });

  $("#sample-depth-select")?.addEventListener("change", (e) => {
    const id = e.target.value;
    const item = (sampleCatalog.depthSets || []).find((s) => s.id === id);
    const current = previewTicket("holo-image"), depthCurrent = previewTicket("holo-depth");
    if (!item) { holoPreviewState.image = null; holoPreviewState.depthData = null; scheduleHoloPreview(); return; }
    clearLibrarySlot("depth-image", { keepPreview: true });
    clearLibrarySlot("depth-map", { keepPreview: true });
    const img = new Image();
    img.onload = () => {
      if (!current()) return;
      holoPreviewState.image = img;
      setHoloPreviewStatus(`Sample: ${item.name}`);
      if (depthCurrent()) loadDepthFilePreview(item.depth_url);
    };
    img.src = item.image_url;
  });
  $("#sample-frames-select")?.addEventListener("change", (e) => {
    const id = e.target.value;
    const item = (sampleCatalog.frameSets || []).find((s) => s.id === id);
    const current = previewTicket("holo-image");
    if (!item) { holoPreviewState.frameImages = []; holoPreviewState.image = null; scheduleHoloPreview(); return; }
    const imgs = new Array(item.urls.length);
    let done = 0;
    item.urls.forEach((u, idx) => {
      const img = new Image();
      img.onload = () => {
        imgs[idx] = img;
        if (++done === item.urls.length && current()) {
          holoPreviewState.frameImages = imgs;
          holoPreviewState.image = imgs[Math.floor(imgs.length / 2)];
          setHoloPreviewStatus(`Sample: ${item.name}`);
          scheduleHoloPreview();
        }
      };
      img.src = u;
    });
  });
  $("#sample-sbs-select")?.addEventListener("change", (e) => {
    const f = e.target.value;
    const item = (sampleCatalog.sbsSamples || []).find((s) => s.file === f);
    const current = previewTicket("holo-image");
    if (!item) { holoPreviewState.image = null; scheduleHoloPreview(); return; }
    clearLibrarySlot("sbs", { keepPreview: true });
    const img = new Image();
    img.onload = () => {
      if (!current()) return;
      holoPreviewState.image = img;
      setHoloPreviewStatus(`Sample: ${item.name}`);
      scheduleHoloPreview();
    };
    img.src = item.url;
  });
  $("#sample-two-select")?.addEventListener("change", (e) => {
    const id = e.target.value;
    const item = (sampleCatalog.lrSets || []).find((s) => s.id === id);
    cancelHoloLoads();
    const current = previewTicket("holo-image");
    if (!item) { holoPreviewState.leftImage = null; holoPreviewState.rightImage = null; holoPreviewState.image = null; scheduleHoloPreview(); return; }
    clearLibrarySlot("two-left", { keepPreview: true });
    clearLibrarySlot("two-right", { keepPreview: true });
    const li = new Image(), ri = new Image();
    let done = 0;
    const finish = () => {
      if (++done === 2 && current()) {
        holoPreviewState.leftImage = li;
        holoPreviewState.rightImage = ri;
        holoPreviewState.image = li;
        setHoloPreviewStatus(`Sample: ${item.name}`);
        scheduleHoloPreview();
      }
    };
    li.onload = finish; ri.onload = finish;
    li.src = item.left_url; ri.src = item.right_url;
  });
  // The stage's own controls (tilt, speed, light, grid) redraw what they change themselves.
  const onHoloFormEdit = (e) => { if (!e.target.closest(".gen-stage")) scheduleHoloPreview(); };
  form.addEventListener("input", onHoloFormEdit);
  form.addEventListener("change", onHoloFormEdit);
  $("#preview-tilt")?.addEventListener("input", (e) => {
    syncTiltSliders(e.target.value);
    scheduleTiltOnly();
  });
  $("#modal-preview-tilt")?.addEventListener("input", (e) => {
    syncTiltSliders(e.target.value);
    scheduleTiltOnly();
  });

  const sizeSel = $("#size-preset-select");
  const largeIn = $("#holo-large-input");

  // How many copies fit around the ring without overlapping ("Max").
  function maxNonOverlappingCopies(widthMm, isLarge) {
    if (isLarge && widthMm > 78) return 1;
    return Math.max(1, Math.min(8, Math.floor(255 / Math.max(20, widthMm))));
  }
  // The Copies slider's cap: 2 is always allowed. Each copy gets its own half of the disc, and the
  // seam between them is hard-cut or feathered (Seam Feather).
  function maxCopies(widthMm, isLarge) {
    return Math.max(2, maxNonOverlappingCopies(widthMm, isLarge));
  }
  const seamField = $("#holo-seam-feather-field");
  const seamIn = $("#holo-seam-feather-range");
  const symSel = $("#holo-symmetry-select");
  const copiesIn = form.querySelector('[name="copies"]');
  const uprightChk = form.querySelector('[name="upright_bottom"]');

  const mirrorChk = form.querySelector('[name="mirror_copies"]');
  function syncSeamFeather() {
    const c = parseInt(copiesIn?.value || "1", 10) || 1;
    const even = c % 2 === 0;
    if (mirrorChk) {
      mirrorChk.disabled = !even;
      mirrorChk.closest(".check-help-group").classList.toggle("is-inactive", !even);
    }
    const active = c > 1;
    if (seamField) {
      seamField.classList.toggle("is-inactive", !active);
      seamField.setAttribute("aria-disabled", active ? "false" : "true");
    }
    if (seamIn) seamIn.tabIndex = active ? 0 : -1;
    if ($("#holo-seam-feather-val") && seamIn) {
      $("#holo-seam-feather-val").textContent = active ? `${Number(seamIn.value)} mm` : "Off (1 copy)";
    }
  }
  copiesIn?.addEventListener("input", () => { delete copiesIn.dataset.reducedAt; });
  seamIn?.addEventListener("input", () => {
    syncSeamFeather();
    scheduleHoloPreview();
  });

  function setSymmetryCardActive(mode) {
    $$("#holo-symmetry-cards .sym-card").forEach((card) => {
      const isActive = card.dataset.val === mode;
      card.classList.toggle("active", isActive);
      card.setAttribute("aria-checked", isActive ? "true" : "false");
    });
  }

  function updateTilingWhy(c) {
    const why = $("#holo-tiling-why");
    if (!why) return;
    const at = copiesIn?.dataset.reducedAt;
    const text = isHoloFullDisc() ? "Whole Disc has one copy."
      : at ? `Reduced to ${c === 1 ? "1 copy" : `${c} copies`}: that is the most at ${Math.round(Number(at))} mm.`
      : c > 1 && c % 2 ? "Mirroring needs an even number of copies." : "";
    why.textContent = text;
    why.classList.toggle("hidden", !text);
  }

  function updateTilingLiveChip(c, mode) {
    updateTilingWhy(c);
    const chip = $("#holo-tiling-chip");
    if (!chip) return;
    if (isHoloFullDisc()) { chip.textContent = "1 copy · Whole Disc"; return; }
    const copyTxt = c === 1 ? "1 copy" : `${c} copies`;
    const modeTxt = mode === "single" ? "Single"
      : mode === "mirror_upright" ? "Upright"
      : mode === "mirror_rot" ? "180° Poles"
      : mode === "repeat_max" ? "Max Ring"
      : "Custom Ring";
    chip.textContent = `${copyTxt} · ${modeTxt}`;
  }

  function syncCopiesCap() {
    const w = parseFloat(form.querySelector('[name="width"]')?.value || String(HOLO_DEFAULT_WIDTH)) || HOLO_DEFAULT_WIDTH;
    const isL = largeIn?.value === "true" || w > 80;
    const maxC = maxCopies(w, isL);
    if (copiesIn) {
      copiesIn.max = String(maxC);
      if (parseInt(copiesIn.value, 10) > maxC) {
        copiesIn.value = String(maxC);
        copiesIn.dataset.reducedAt = String(w);
      }
      if ($("#holo-copies-val")) $("#holo-copies-val").textContent = String(copiesIn.value);
    }
    syncSeamFeather();
    return maxC;
  }
  function nonOverlapCap() {
    const w = parseFloat(form.querySelector('[name="width"]')?.value || String(HOLO_DEFAULT_WIDTH)) || HOLO_DEFAULT_WIDTH;
    return maxNonOverlappingCopies(w, largeIn?.value === "true" || w > 80);
  }

  function syncSymmetryFromFields(fromUprightToggle = false) {
    if (!symSel || !copiesIn || !uprightChk) return;
    const maxC = syncCopiesCap();
    let c = Math.max(1, parseInt(copiesIn.value || "1", 10) || 1);
    if (fromUprightToggle && uprightChk.checked && c < 2 && maxC >= 2) {
      c = 2;
      copiesIn.value = "2";
    }
    if ($("#holo-copies-val")) $("#holo-copies-val").textContent = String(copiesIn.value);
    let mode = "custom";
    if (c === 1) {
      if (fromUprightToggle && uprightChk.checked) {
        uprightChk.checked = false;
      }
      mode = "single";
    } else if (c === 2) {
      mode = uprightChk.checked ? "mirror_upright" : "mirror_rot";
    } else if (c === nonOverlapCap()) {
      mode = "repeat_max";
    }
    symSel.value = mode;
    setSymmetryCardActive(mode);
    updateTilingLiveChip(c, mode);
    syncSeamFeather();
  }
  window.syncHoloSymmetryUI = () => syncSymmetryFromFields(false);

  $$("#holo-symmetry-cards .sym-card").forEach((card) => {
    card.addEventListener("click", () => {
      if (!symSel) return;
      symSel.value = card.dataset.val || "single";
      symSel.dispatchEvent(new Event("change", { bubbles: true }));
    });
  });

  symSel?.addEventListener("change", () => {
    const maxC = syncCopiesCap();
    if (symSel.value === "single") {
      if (copiesIn) copiesIn.value = "1";
      if (uprightChk) uprightChk.checked = false;
    } else if (symSel.value === "mirror_upright") {
      if (copiesIn) copiesIn.value = String(Math.min(2, maxC));
      if (uprightChk) uprightChk.checked = maxC >= 2;
    } else if (symSel.value === "mirror_rot") {
      if (copiesIn) copiesIn.value = String(Math.min(2, maxC));
      if (uprightChk) uprightChk.checked = false;
    } else if (symSel.value === "repeat_max") {
      if (copiesIn) copiesIn.value = String(nonOverlapCap());
      if (uprightChk) uprightChk.checked = false;
    }
    const c = parseInt(copiesIn?.value || "1", 10) || 1;
    if ($("#holo-copies-val") && copiesIn) $("#holo-copies-val").textContent = String(c);
    setSymmetryCardActive(symSel.value);
    updateTilingLiveChip(c, symSel.value);
    syncSeamFeather();
    scheduleHoloPreview();
  });

  $("#holo-distance-range")?.addEventListener("input", (e) => {
    if ($("#holo-distance-val")) $("#holo-distance-val").textContent = `${Math.round(Number(e.target.value))} cm`;
  });
  form.querySelector('[name="swap"]')?.addEventListener("change", () => {
    updateHoloDrawerSummaries();
    scheduleHoloPreview();
  });
  $("#holo-add-test")?.addEventListener("change", (e) => {
    if ($("#holo-no-test-input")) $("#holo-no-test-input").value = e.target.checked ? "false" : "true";
    updateHoloDrawerSummaries();
    scheduleHoloPreview();
  });

  copiesIn?.addEventListener("input", () => { syncSymmetryFromFields(false); scheduleHoloPreview(); });
  copiesIn?.addEventListener("change", () => { syncSymmetryFromFields(false); scheduleHoloPreview(); });
  uprightChk?.addEventListener("change", () => { syncSymmetryFromFields(true); scheduleHoloPreview(); });
  form.querySelector('[name="mirror_copies"]')?.addEventListener("change", () => scheduleHoloPreview());

  form.querySelector('[name="width"]')?.addEventListener("input", () => {
    syncCopiesCap();
    syncSymmetryFromFields(false);
  });

  $$("#holo-coverage-cards .cov-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cov = btn.dataset.cov || "medium";
      const drawer = $("#holo-coords-drawer");
      if (cov === "custom") {
        setHoloFitRing(false);
        if (sizeSel) sizeSel.value = "custom";
        setCoverageCardActive("#holo-coverage-cards", "custom");
        if (drawer) drawer.open = true;
        updateHoloDrawerSummaries();
        form.querySelector('[name="width"]')?.focus();
        return;
      }
      applyHoloSizePreset(cov);
      if (drawer) drawer.open = false;
      syncCopiesCap();
      syncSymmetryFromFields(false);
      updateHoloDrawerSummaries();
      scheduleHoloPreview();
      window.syncGeneratorMixtapeBars?.(); // a Whole Disc picture covers the Mixtape ring
    });
  });

  ["width", "move_x", "move_y"].forEach((name) => {
    form.querySelector(`[name="${name}"]`)?.addEventListener("input", () => {
      setHoloFitRing(false);
      if (sizeSel) sizeSel.value = "custom";
      setCoverageCardActive("#holo-coverage-cards", "custom");
      const w = parseFloat(form.querySelector('[name="width"]')?.value || String(HOLO_DEFAULT_WIDTH));
      if (largeIn) largeIn.value = w > 55 || isHoloFullDisc() ? "true" : "false";
      updateHoloDrawerSummaries();
    });
  });
  syncSymmetryFromFields(false);
  updateHoloDrawerSummaries();

  $("#btn-preview-wiggle")?.addEventListener("click", toggleHoloWiggle);
  $("#btn-modal-wiggle")?.addEventListener("click", toggleHoloWiggle);
  $("#btn-preview-reset")?.addEventListener("click", resetHoloView);
  $("#btn-modal-reset")?.addEventListener("click", resetHoloView);
  $("#btn-preview-expand")?.addEventListener("click", openHoloPreviewModal);
  $("#btn-modal-close")?.addEventListener("click", closeHoloPreviewModal);
  $("#preview-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#preview-modal")) closeHoloPreviewModal();
  });

  bindHoloInteractions($("#preview-views-canvas"));
  bindHoloInteractions($("#modal-views-canvas"));
  bindDiscInteractions($("#preview-disc-canvas"));
  bindDiscInteractions($("#modal-disc-canvas"));
  initDiscGridToggles();

  syncCopiesCap();
  scheduleHoloPreview();
}

// ── Tilt & 2D Art Live Preview ──
const tiltPreviewState = {
  images: [null, null, null, null],
  autoTimer: null,
  autoRaf: 0,
  autoLastTs: 0,
  autoPhase: 0,
  smoothTiltX: 0,
};

// One Tilt picture, tinted for the preview. Auto-Tilt shows the same few over and over, so the canvases are kept,
// keyed by all they are made from; the oldest goes first.
const TILT_TINT_MAX = 10; // 4 pictures on the stage and in the enlarged view, and some spare
const tiltTints = [];
function tintedTiltPicture(img, sz, thresh, col, light) {
  const key = `${sz}|${thresh}|${col}|${light}`;
  const at = tiltTints.findIndex((c) => c.img === img && c.src === img.src && c.key === key);
  if (at >= 0) {
    const [hit] = tiltTints.splice(at, 1);
    tiltTints.push(hit);
    return hit.canvas;
  }
  const off = document.createElement("canvas");
  off.width = sz; off.height = sz;
  const octx = off.getContext("2d");
  const scale = Math.min(sz / img.width, sz / img.height);
  const dw = img.width * scale, dh = img.height * scale;
  octx.drawImage(img, (sz - dw) / 2, (sz - dh) / 2, dw, dh);

  const imgData = octx.getImageData(0, 0, sz, sz);
  const d = imgData.data;
  for (let i = 0; i < d.length; i += 4) {
    if (d[i + 3] < 10) continue;
    const lum = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
    const on = thresh !== null ? (lum >= thresh ? 1 : 0) : (lum / 255);
    if (light) {
      // Light disc: brightness becomes opacity, so the unlit parts show the disc instead of black
      d[i] = Math.round(col[0] * 0.8);
      d[i + 1] = Math.round(col[1] * 0.8);
      d[i + 2] = Math.round(col[2] * 0.8);
      d[i + 3] = Math.round(d[i + 3] * on);
      continue;
    }
    d[i] = Math.round(col[0] * on);
    d[i + 1] = Math.round(col[1] * on);
    d[i + 2] = Math.round(col[2] * on);
    d[i + 3] = Math.round(d[i + 3] * (0.25 + 0.75 * on));
  }
  octx.putImageData(imgData, 0, 0);
  tiltTints.push({ img, src: img.src, key, canvas: off });
  if (tiltTints.length > TILT_TINT_MAX) tiltTints.shift();
  return off;
}

function drawTiltToCanvas(canvas, infoEl, angleEl) {
  const form = $("#form-tilt");
  if (!canvas || !form) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  const cx = W / 2, cy = H / 2;
  const pxPerMm = (W * 0.46) / 60;
  const fitted = tiltFit();

  const T = pvTok();
  const pal = getDiscPalette("");
  ctx.clearRect(0, 0, W, H);
  ctx.beginPath();
  ctx.arc(cx, cy, 60 * pxPerMm, 0, Math.PI * 2);
  ctx.fillStyle = pal.rim;
  ctx.fill();
  ctx.strokeStyle = T.rim;
  ctx.stroke();

  ctx.beginPath();
  ctx.arc(cx, cy, 58 * pxPerMm, 0, Math.PI * 2);
  ctx.arc(cx, cy, 24 * pxPerMm, 0, Math.PI * 2, true);
  ctx.fillStyle = pal.ringA;
  ctx.fill("evenodd");

  const loaded = tiltPreviewState.images.map((img, i) => ({ img, idx: i })).filter((x) => !!x.img);
  const slider = $("#tilt-preview-slider");
  if (slider) {
    slider.max = String(Math.max(0, loaded.length - 1));
    if (parseInt(slider.value, 10) >= loaded.length) slider.value = "0";
  }
  const mSlider = $("#modal-tilt-slider");
  if (mSlider && slider) {
    mSlider.max = slider.max;
    mSlider.value = slider.value;
  }

  const selIdx = Math.min(loaded.length - 1, Math.max(0, parseInt(slider?.value || "0", 10) || 0));
  const active = loaded[selIdx];

  if (active && active.img) {
    const img = active.img;
    const threshRaw = form.querySelector('[name="threshold"]')?.value;
    const hasThresh = threshRaw !== "" && threshRaw != null && !Number.isNaN(parseFloat(threshRaw));
    const thresh = hasThresh ? Math.max(0, Math.min(1, parseFloat(threshRaw))) * 255 : null;
    const { width, rotate, move_x: mx, move_y: my } = fitted.used;
    const tw = Math.max(15, Math.min(TILT_MAX_WIDTH_MM, width));
    const rot = rotate * Math.PI / 180;
    const sz = Math.max(20, Math.round(tw * pxPerMm));
    const rawGrat = mediaKindForForm(form) === "bdr" ? "" : (form.querySelector('[name="gratings"]')?.value || "").trim(); // BD-R carriers are fixed
    const customCodes = rawGrat
      ? rawGrat.split(/[\s,]+/).map((s) => parseInt(s.replace(/^0x/i, ""), 16)).filter((n) => Number.isFinite(n) && n >= 0 && n <= 255)
      : [];
    const hueColors = [[56, 189, 248], [168, 85, 247], [244, 114, 182], [250, 204, 21]];
    let col = hueColors[active.idx % hueColors.length];
    if (customCodes.length > active.idx) {
      const code = customCodes[active.idx];
      col = hslToRgb(290 - (code / 255) * 280, 0.92, 0.62);
    }
    const off = tintedTiltPicture(img, sz, thresh, col, T.light);

    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, 58 * pxPerMm, 0, Math.PI * 2);
    ctx.arc(cx, cy, 24 * pxPerMm, 0, Math.PI * 2, true);
    ctx.clip("evenodd");
    const picX = cx + mx * pxPerMm;
    const picY = cy - (41 + my) * pxPerMm;
    ctx.translate(picX, picY);
    ctx.rotate(rot);
    ctx.drawImage(off, -sz / 2, -sz / 2);
    ctx.restore();

    if (angleEl) angleEl.textContent = `Image ${active.idx + 1} of ${loaded.length}`;
    if (infoEl) infoEl.textContent = loaded.length === 1 ? "One image: nothing to switch" : thresh !== null ? `Threshold ${(thresh / 255).toFixed(2)}` : "Dithered grayscale";
  } else {
    if (angleEl) angleEl.textContent = "No image";
    if (infoEl) infoEl.textContent = "Pick a Tilt Set or Image in Source";
  }

  ctx.beginPath();
  ctx.arc(cx, cy, 24 * pxPerMm, 0, Math.PI * 2);
  ctx.strokeStyle = T.inner;
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(cx, cy, 7.5 * pxPerMm, 0, Math.PI * 2);
  ctx.fillStyle = T.canvas;
  ctx.fill();
  ctx.strokeStyle = T.hubLine;
  ctx.stroke();

  if (typeof opticalState !== "undefined" && opticalState && opticalState.enabled && typeof applyOpticalLedPreview === "function") {
    const tiltIdx = parseInt($("#tilt-preview-slider")?.value || "0", 10) || 0;
    const maxIdx = Math.max(1, parseInt($("#tilt-preview-slider")?.max || "1", 10) || 1);
    const discreteTiltX = ((tiltIdx / maxIdx) * 2 - 1) * 0.72;
    const activeTiltX = tiltPreviewState.autoRaf ? tiltPreviewState.smoothTiltX : discreteTiltX;
    applyOpticalLedPreview(canvas, {
      offMode: "dark",
      [isVerticalParallax("#form-tilt") ? "tiltY" : "tiltX"]: activeTiltX,
      viewDistCm: 40,
    });
  }
  const mixOverlap = window.drawMixtapeRingOverlay?.(ctx, cx, cy, pxPerMm, { form: "form-tilt", failed: fitted.failed });
  if (infoEl) addStageWarn(infoEl, mixOverlap);
}

// A warning under the preview caption, in the same colour as on 3D Hologram.
function addStageWarn(el, text) {
  if (!text) return;
  const warn = document.createElement("span");
  warn.className = "stage-warn";
  warn.textContent = text;
  el.append(warn);
}

// The Tilt form's size and place, 0 or the default for an empty field.
function tiltLayout() {
  const num = (n, d) => {
    const x = parseFloat($("#form-tilt")?.querySelector(`[name="${n}"]`)?.value);
    return Number.isFinite(x) ? x : d;
  };
  return { width: num("width", 116), move_x: num("move_x", 0), move_y: num("move_y", -41), rotate: num("rotate", 0) };
}
function tiltAspects() { // square until pictures are loaded
  const imgs = tiltPreviewState.images.filter(Boolean);
  return imgs.length ? imgs.map((img) => img.width / (img.height || 1)) : [1];
}
function tiltFit() {
  const asked = tiltLayout(), aspects = tiltAspects();
  return fitBesideFiles("form-tilt", asked, aspects, (space) => {
    const { width, move_x, move_y, rotate } = asked;
    const got = fitPlaced(space, { width, cx: move_x, cy: 41 + move_y, rotate, aspects, maxWidth: TILT_MAX_WIDTH_MM });
    return got && { width: got.width, move_x: got.cx, move_y: roundMm(got.cy - 41) };
  });
}

// The nearest and farthest point the Tilt pictures cover, as the form gives them.
function tiltFormReach() {
  const v = tiltLayout();
  const all = tiltAspects().map((a) => tiltReach(v, a));
  return { near: Math.min(...all.map((r) => r.near)), far: Math.max(...all.map((r) => r.far)) };
}

// Tilt preview: drag to move the picture, scroll to zoom (Width), Shift+scroll to rotate.
function bindTiltInteractions(canvas, form) {
  if (!canvas || !form) return;
  const field = (n) => form.querySelector(`[name="${n}"]`);
  const num = (n, d) => { const v = parseFloat(field(n)?.value); return Number.isFinite(v) ? v : d; };
  const markCustom = () => {
    if ($("#tilt-size-preset")) $("#tilt-size-preset").value = "custom";
    setCoverageCardActive("#tilt-coverage-cards", "custom");
    updateTiltDrawerSummaries();
    window.syncFieldResets?.();
    drawTiltArtPreview();
  };
  let drag = null;
  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    if (e.pointerType === "touch" && canvas.id === "tilt-preview-canvas") return; // a swipe scrolls the page
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, x0: e.clientX, y0: e.clientY, mx: num("move_x", 0), my: num("move_y", -41) };
    canvas.classList.add("dragging");
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id || !dragStarted(drag, e)) return;
    const rect = canvas.getBoundingClientRect();
    const pxPerMmCss = ((rect.width || 360) * 0.46) / 60;
    const lim = PARALLAX_FORMS["#form-tilt"].limits[isVerticalParallax("#form-tilt") ? "vertical" : "horizontal"];
    const nx = Math.max(lim.x[0], Math.min(lim.x[1], drag.mx + (e.clientX - drag.x) / pxPerMmCss));
    const ny = Math.max(lim.y[0], Math.min(lim.y[1], drag.my - (e.clientY - drag.y) / pxPerMmCss));
    if (field("move_x")) field("move_x").value = String(Math.round(nx * 2) / 2);
    if (field("move_y")) field("move_y").value = String(Math.round(ny * 2) / 2);
    markCustom();
  });
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    canvas.classList.remove("dragging");
    try { if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    drag = null;
  };
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
  canvas.addEventListener("wheel", (e) => {
    const d = e.deltaY || e.deltaX; // Shift+wheel scrolls horizontally in some browsers
    if (!d) return;
    e.preventDefault();
    if (e.shiftKey) {
      let r = Math.round((num("rotate", 0) + (d < 0 ? -5 : 5)) / 5) * 5;
      if (r > 180) r -= 360;
      if (r <= -180) r += 360;
      if (field("rotate")) field("rotate").value = String(r);
    } else {
      const w = num("width", 116) * (d < 0 ? 1.06 : 1 / 1.06);
      if (field("width")) field("width").value = String(Math.round(Math.max(15, Math.min(240, w))));
    }
    markCustom();
  }, { passive: false });
}

// A BD-R has 3 tilt carriers: with more pictures Generate stays off, with the reason shown.
const BDR_TILT_LIMIT_TEXT = "BD-R takes at most 3 images. Pick a smaller set or a DVD preset.";
function syncTiltLimit() {
  const form = $("#form-tilt");
  const btn = form?.querySelector('button[type="submit"][data-media]');
  if (!btn) return;
  const kind = mediaKindForForm(form);
  const over = kind === "bdr" && tiltPreviewState.images.filter(Boolean).length > 3;
  btn.disabled = over || !(btn.dataset.media || "").split(/\s+/).includes(kind);
  const why = btn.parentElement?.querySelector("[data-media-why]");
  if (why && (over || why.textContent === BDR_TILT_LIMIT_TEXT)) {
    why.textContent = over ? BDR_TILT_LIMIT_TEXT : "";
    why.classList.toggle("hidden", !over);
  }
  const hint = $("#tilt-limit-hint");
  if (hint) {
    hint.textContent = over ? BDR_TILT_LIMIT_TEXT : "";
    hint.classList.toggle("hidden", !over);
  }
  const meta = document.querySelector('.lib-slot[data-lib-slot="tilt"] .lib-slot-meta');
  if (meta && !$("#tilt-library-item-id")?.value) meta.textContent = `1–${kind === "bdr" ? 3 : 4} angle Tilt Set or one image`;
}

// Nothing to switch between with fewer than two pictures.
function syncTiltControls(count) {
  if (!count && tiltPreviewState.autoRaf) $("#btn-tilt-auto")?.click();
  for (const id of ["#tilt-preview-slider", "#modal-tilt-slider"]) {
    const el = $(id);
    if (!el) continue;
    el.disabled = count < 2;
    el.dataset.empty = count ? "" : "1";
  }
  for (const id of ["#tilt-speed", "#modal-tilt-speed", "#btn-tilt-auto", "#btn-modal-tilt-auto"]) {
    const el = $(id);
    if (el) el.disabled = !count;
  }
}

function drawTiltArtPreview() {
  return asLedInput(() => paintTiltArtPreview());
}

function paintTiltArtPreview() {
  const count = tiltPreviewState.images.filter(Boolean).length;
  syncTiltControls(count);
  syncTiltLimit();
  drawTiltToCanvas($("#tilt-preview-canvas"), $("#tilt-preview-info"), $("#tilt-preview-angle"));
  const tm = $("#tilt-modal");
  if (tm && !tm.classList.contains("hidden")) {
    drawTiltToCanvas($("#modal-tilt-canvas"), $("#modal-tilt-info"), $("#modal-tilt-angle"));
  }
  window.syncGeneratorMixtapeBars?.();
}

function loadTiltSlotFromFile(slotIdx, file) {
  const current = previewTicket(`tilt-${slotIdx}`);
  if (!file) {
    tiltPreviewState.images[slotIdx] = null;
    drawTiltArtPreview();
    return;
  }
  const url = URL.createObjectURL(file);
  const img = new Image();
  img.onload = () => {
    URL.revokeObjectURL(url);
    if (!current()) return;
    tiltPreviewState.images[slotIdx] = img;
    drawTiltArtPreview();
  };
  img.src = url;
}

function loadTiltSlotFromUrl(slotIdx, url) {
  const current = previewTicket(`tilt-${slotIdx}`);
  if (!url) {
    tiltPreviewState.images[slotIdx] = null;
    drawTiltArtPreview();
    return;
  }
  const img = new Image();
  img.onload = () => {
    if (!current()) return;
    tiltPreviewState.images[slotIdx] = img;
    drawTiltArtPreview();
  };
  img.src = url;
}

function initTiltPreview() {
  const form = $("#form-tilt");
  if (!form) return;
  const tiltSampleSel = $("#sample-tilt-set");
  const img1Input = form.querySelector('[name="image1"]');

  const clearTiltHiddenSamples = () => {
    [1, 2, 3, 4].forEach((n) => {
      const h = form.querySelector(`[name="sample_image${n}"]`);
      if (h) h.value = "";
    });
  };

  [1, 2, 3, 4].forEach((n) => {
    form.querySelector(`[name="image${n}"]`)?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      if (f && tiltSampleSel && tiltSampleSel.value) {
        tiltSampleSel.value = "";
        clearTiltHiddenSamples();
        [2, 3, 4].forEach((k) => {
          const kf = form.querySelector(`[name="image${k}"]`)?.files?.[0];
          loadTiltSlotFromFile(k - 1, kf || null);
        });
      }
      if (n === 1 && f) {
        if ($("#tilt-library-item-id")) $("#tilt-library-item-id").value = "";
        $("#tilt-library-banner")?.classList.add("hidden");
        loadTiltSlotFromFile(0, f);
        const saved = await autoImportFileToLibrary(f);
        if (saved) {
          bindLibraryAssetToTab("tilt", saved, { switchToTab: false, skipPreviewReload: true });
          return;
        }
        if (img1Input) img1Input.required = true;
        return;
      }
      if (!tiltSampleSel?.value && !$("#tilt-library-item-id")?.value && img1Input) {
        img1Input.required = true;
      }
      loadTiltSlotFromFile(n - 1, f || null);
    });
  });

  tiltSampleSel?.addEventListener("change", () => {
    const id = tiltSampleSel.value;
    const setObj = sampleCatalog.tiltSets.find((s) => s.id === id);
    if (setObj) {
      [1, 2, 3, 4].forEach((n) => {
        clearLibrarySlot(`tilt-${n}`, { keepPreview: true });
        const hin = form.querySelector(`[name="sample_image${n}"]`);
        if (hin) hin.value = setObj.images?.[n - 1] || "";
        loadTiltSlotFromUrl(n - 1, setObj.urls?.[n - 1] || "");
      });
    } else {
      clearTiltHiddenSamples();
      [1, 2, 3, 4].forEach((n) => {
        const lid = $(`#tilt-slot-${n}-id`)?.value;
        if (!lid) loadTiltSlotFromFile(n - 1, null);
      });
    }
  });

  const TILT_SIZE_PRESETS = {
    small:  { width: 30,  move_x: 0, move_y: 0 },
    medium: { width: 50,  move_x: 0, move_y: 0 },
    large:  { width: 65,  move_x: 0, move_y: 0 },
    upper:  { width: 110, move_x: 0, move_y: -8 },
    full:   { width: 116, move_x: 0, move_y: -41 },
  };
  const tiltSizeSel = $("#tilt-size-preset");
  $$("#tilt-coverage-cards .cov-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cov = btn.dataset.cov || "full";
      const drawer = $("#tilt-coords-drawer");
      if (tiltSizeSel) tiltSizeSel.value = cov;
      setCoverageCardActive("#tilt-coverage-cards", cov);
      if (cov === "custom") {
        if (drawer) drawer.open = true;
        updateTiltDrawerSummaries();
        form.querySelector('[name="width"]')?.focus();
        return;
      }
      if (!TILT_SIZE_PRESETS[cov]) return;
      const cfg = parallaxPlacement("#form-tilt", TILT_SIZE_PRESETS[cov]);
      form.querySelector('[name="width"]').value = String(cfg.width);
      form.querySelector('[name="move_x"]').value = String(cfg.move_x);
      form.querySelector('[name="move_y"]').value = String(cfg.move_y);
      if (drawer) drawer.open = false;
      updateTiltDrawerSummaries();
      drawTiltArtPreview();
    });
  });
  ["width", "move_x", "move_y", "rotate"].forEach((name) => {
    form.querySelector(`[name="${name}"]`)?.addEventListener("input", () => {
      if (tiltSizeSel) tiltSizeSel.value = "custom";
      setCoverageCardActive("#tilt-coverage-cards", "custom");
      updateTiltDrawerSummaries();
      drawTiltArtPreview();
    });
  });
  bindTiltInteractions($("#tilt-preview-canvas"), form);
  bindTiltInteractions($("#modal-tilt-canvas"), form);
  form.querySelector('[name="threshold"]')?.addEventListener("input", () => { updateTiltDrawerSummaries(); drawTiltArtPreview(); });
  form.querySelector('[name="gratings"]')?.addEventListener("input", () => { updateTiltDrawerSummaries(); drawTiltArtPreview(); });
  updateTiltDrawerSummaries();
  $("#tilt-preview-slider")?.addEventListener("input", drawTiltArtPreview);

  function stopTiltAuto() {
    if (tiltPreviewState.autoRaf) {
      cancelAnimationFrame(tiltPreviewState.autoRaf);
      tiltPreviewState.autoRaf = 0;
    }
    if (tiltPreviewState.autoTimer) {
      clearInterval(tiltPreviewState.autoTimer);
      tiltPreviewState.autoTimer = null;
    }
    tiltPreviewState.autoLastTs = 0;
  }

  function startTiltTimer() {
    stopTiltAuto();
    const tick = (ts) => {
      // Nothing to repaint while the preview is out of sight; it carries on when it is back.
      if (!$("#tab-tilt")?.classList.contains("active") && ($("#tilt-modal")?.classList.contains("hidden") ?? true)) {
        tiltPreviewState.autoLastTs = ts;
        tiltPreviewState.autoRaf = requestAnimationFrame(tick);
        return;
      }
      const dt = tiltPreviewState.autoLastTs ? Math.min(0.05, (ts - tiltPreviewState.autoLastTs) / 1000) : 0.016;
      tiltPreviewState.autoLastTs = ts;
      const spd = parseFloat($("#tilt-speed")?.value || "1.0") || 1.0;
      tiltPreviewState.autoPhase = (tiltPreviewState.autoPhase + dt * 1.45 * spd) % (Math.PI * 2);
      const wave = Math.sin(tiltPreviewState.autoPhase);
      tiltPreviewState.smoothTiltX = wave * 0.82;
      const slider = $("#tilt-preview-slider");
      const max = parseInt(slider?.max || "0", 10);
      let changed = false;
      if (max > 0) {
        const norm = (wave + 1) * 0.5;
        const idx = Math.min(max, Math.floor(norm * (max + 0.999)));
        if (String(idx) !== slider.value) {
          slider.value = String(idx);
          changed = true;
        }
      }
      // Only another picture changes the drawing; the LED light also follows the angle.
      if (changed || opticalState?.enabled) drawTiltArtPreview();
      tiltPreviewState.autoRaf = requestAnimationFrame(tick);
    };
    tiltPreviewState.autoRaf = requestAnimationFrame(tick);
  }
  const syncTiltSpeed = (val) => {
    if ($("#tilt-speed")) $("#tilt-speed").value = val;
    if ($("#modal-tilt-speed")) $("#modal-tilt-speed").value = val;
  };
  $("#tilt-speed")?.addEventListener("input", (e) => syncTiltSpeed(e.target.value));
  $("#modal-tilt-speed")?.addEventListener("input", (e) => syncTiltSpeed(e.target.value));

  $("#btn-tilt-auto")?.addEventListener("click", () => {
    const btns = [$("#btn-tilt-auto"), $("#btn-modal-tilt-auto")].filter(Boolean);
    if (tiltPreviewState.autoRaf || tiltPreviewState.autoTimer) {
      stopTiltAuto();
      btns.forEach((b) => { b.textContent = "Auto-Tilt"; });
      drawTiltArtPreview();
      return;
    }
    btns.forEach((b) => { b.textContent = "Stop Tilt"; });
    startTiltTimer();
  });
  drawTiltArtPreview();
}

// ── 2D Disc Art & Zoetrope Sample Selectors + Preview ──
const ZOE_EMPTY_TEXT = "Pick an animation in Source to preview it on the disc";
const zoeState = { img: null, processedCanvas: null, procKey: "", angle: 0, spinTimer: null, zoom: 1, panX: 0, panY: 0 };

// Ring bitmap resolution for the current zoom: finer when zoomed so the dither stays crisp.
function zoeRingSize() {
  return zoeState.zoom < 1.5 ? 360 : zoeState.zoom < 3 ? 720 : 1200;
}

// Keep the zoomed view covering the whole canvas (screen = world * zoom + pan).
function clampView(view, W, H) {
  const z = view.zoom;
  view.panX = Math.max(W - W * z, Math.min(0, view.panX));
  view.panY = Math.max(H - H * z, Math.min(0, view.panY));
}

// Scroll to zoom, drag to pan, double-click or Reset Zoom to go back. view = { zoom, panX, panY }.
// artDrag: plain drag and wheel belong to the artwork, so the view takes Ctrl+wheel and middle-button drag.
function bindZoomPan(canvas, view, redraw, resetBtn, { artDrag = false } = {}) {
  if (!canvas) return;
  const toCanvas = (e) => {
    const r = canvas.getBoundingClientRect();
    return { x: (e.clientX - r.left) * (canvas.width / (r.width || 1)), y: (e.clientY - r.top) * (canvas.height / (r.height || 1)), k: canvas.width / (r.width || 1) };
  };
  const syncUi = () => {
    canvas.classList.toggle("zoomed", view.zoom > 1);
    if (resetBtn) resetBtn.disabled = view.zoom <= 1;
  };
  view.resetView = () => {
    view.zoom = 1; view.panX = 0; view.panY = 0;
    syncUi();
    redraw();
  };
  canvas.addEventListener("wheel", (e) => {
    const d = e.deltaY || e.deltaX;
    if (!d || (artDrag && !e.ctrlKey && !e.metaKey)) return;
    e.preventDefault();
    const p = toCanvas(e);
    const z0 = view.zoom;
    const z1 = Math.max(1, Math.min(8, z0 * (d < 0 ? 1.15 : 1 / 1.15)));
    if (z1 === z0) return;
    // Anchor the zoom on the point under the cursor
    const wx = (p.x - view.panX) / z0, wy = (p.y - view.panY) / z0;
    view.zoom = z1 < 1.01 ? 1 : z1;
    view.panX = p.x - wx * view.zoom;
    view.panY = p.y - wy * view.zoom;
    clampView(view, canvas.width, canvas.height);
    syncUi();
    redraw();
  }, { passive: false });
  let drag = null;
  canvas.addEventListener("pointerdown", (e) => {
    if (view.zoom <= 1) return;
    if (artDrag ? e.button !== 1 : e.button !== 0 && e.pointerType === "mouse") return;
    if (artDrag) e.preventDefault();
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, px: view.panX, py: view.panY };
    canvas.classList.add("dragging");
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const k = toCanvas(e).k;
    view.panX = drag.px + (e.clientX - drag.x) * k;
    view.panY = drag.py + (e.clientY - drag.y) * k;
    clampView(view, canvas.width, canvas.height);
    redraw();
  });
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    canvas.classList.remove("dragging");
    try { if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    drag = null;
  };
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
  canvas.addEventListener("dblclick", () => view.resetView());
  resetBtn?.addEventListener("click", () => view.resetView());
  syncUi();
}

function getProcessedZoeRing() {
  if (!zoeState.img) return null;
  const form = $("#form-zoetrope");
  const threshRaw = form?.querySelector('[name="threshold"]')?.value ?? "";
  const dither = threshRaw === "" || Number.isNaN(parseFloat(threshRaw));
  // BD-R and CD have one engine each, so one fixed tint whatever the hidden DVD choice says.
  const engine = mediaKindForForm(form) === "dvd" ? form?.querySelector('[name="engine"]')?.value || "tilt" : "etched";
  const sz = zoeRingSize();
  const light = pvTok().light;
  const key = `${zoeState.img.src}|${dither}|${engine}|${sz}|${light}`;
  if (zoeState.processedCanvas && zoeState.procKey === key) return zoeState.processedCanvas;

  const off = document.createElement("canvas");
  off.width = sz; off.height = sz;
  const octx = off.getContext("2d");
  octx.drawImage(zoeState.img, 0, 0, sz, sz);
  const imgData = octx.getImageData(0, 0, sz, sz);
  const d = imgData.data;
  // The server already inverted and cut each frame (the background stays dark): only colour its picture here.
  // Ordered 2x2 Bayer matrix for live dither preview when threshold is blank
  const bayer = [0, 128, 192, 64];
  for (let y = 0; y < sz; y++) {
    for (let x = 0; x < sz; x++) {
      const i = (y * sz + x) * 4;
      const lum = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
      let on = 0;
      if (!dither) {
        on = lum / 255;
      } else {
        const b = bayer[((y & 1) << 1) | (x & 1)];
        on = lum > b ? (lum / 255) : 0;
      }
      if (engine === "tilt") {
        // Vivid AZO cyan-violet diffraction shimmer
        const angleHue = 195 + ((Math.atan2(y - sz / 2, x - sz / 2) * 180) / Math.PI) * 0.35;
        const [rr, gg, bb] = hslToRgb(angleHue, 0.9, light ? 0.34 : 0.62);
        d[i] = Math.round(rr * on);
        d[i + 1] = Math.round(gg * on);
        d[i + 2] = Math.round(bb * on);
      } else {
        // DiscImageStudio etched silver-blue contrast (a deep blue on the light disc, where silver would vanish)
        d[i] = Math.round((light ? 40 : 186) * on);
        d[i + 1] = Math.round((light ? 70 : 218) * on);
        d[i + 2] = Math.round((light ? 150 : 255) * on);
      }
      d[i + 3] = Math.round(255 * Math.min(1, on * 1.15));
    }
  }
  octx.putImageData(imgData, 0, 0);
  zoeState.processedCanvas = off;
  zoeState.procKey = key;
  return off;
}

const ZOE_MAX_FRAMES = 120; // server.py ZOETROPE_MAX_FRAMES

// The Zoetrope frames: shape and number from the last preview, square until one is loaded.
function zoeFrames() {
  const asked = parseInt($("#form-zoetrope")?.querySelector('[name="frames"]')?.value || "16", 10) || 16;
  const n = Math.max(6, Math.min(ZOE_MAX_FRAMES, asked));
  const src = zoeState.img ? zoeState.source : null;
  return { n: src?.max ? Math.min(n, src.max) : n, aspect: src?.aspect };
}
// The ring they fill at their full size.
function zoeFormReach() {
  const { n, aspect } = zoeFrames();
  return zoetropeReach(n, aspect);
}
function zoeFit() {
  const { n, aspect } = zoeFrames();
  return fitBesideFiles("form-zoetrope", zoetropeReach(n, aspect), [n, aspect || 0], (space) => zoetropeReach(n, aspect, space));
}
const zoeSpaceKey = () => JSON.stringify(window.mixtapeSpace?.("form-zoetrope") || null);

function drawZoetropeCanvas() {
  return asLedInput(() => paintZoetropeCanvas());
}

function paintZoetropeCanvas() {
  const canvas = $("#zoe-preview-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  const cx = W / 2, cy = H / 2;
  const presetId = $("#form-zoetrope")?.querySelector('[name="preset"]')?.value || "";
  const pal = getDiscPalette(presetId);
  const T = pvTok();
  // "screen" lightens, which only reads on a dark disc: the light disc paints the frames over it instead
  const blend = T.light ? "source-over" : "screen";
  const pxPerMm = (W * 0.46) / 60;
  const outerR = pal.outerMm * pxPerMm;
  const dataOuterR = pal.dataOuterMm * pxPerMm;
  const dataInnerR = pal.dataInnerMm * pxPerMm;
  const hubR = pal.hubMm * pxPerMm;
  const useSlit = $("#zoe-slit-toggle") ? $("#zoe-slit-toggle").checked : true;

  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, W, H);
  clampView(zoeState, W, H);
  const zoom = zoeState.zoom;
  const viewT = [zoom, 0, 0, zoom, zoeState.panX, zoeState.panY];
  ctx.setTransform(...viewT);
  ctx.beginPath();
  ctx.arc(cx, cy, outerR, 0, Math.PI * 2);
  ctx.fillStyle = pal.rim;
  ctx.fill();
  ctx.strokeStyle = T.rim;
  ctx.lineWidth = 1.5;
  ctx.stroke();

  const grad = ctx.createConicGradient ? ctx.createConicGradient(-Math.PI / 2, cx, cy) : null;
  if (grad) {
    grad.addColorStop(0, pal.ringB);
    grad.addColorStop(0.2, pal.ringA);
    grad.addColorStop(0.5, pal.ringC);
    grad.addColorStop(0.8, pal.ringA);
    grad.addColorStop(1, pal.ringB);
  }
  ctx.beginPath();
  ctx.arc(cx, cy, dataOuterR, 0, Math.PI * 2);
  ctx.arc(cx, cy, dataInnerR, 0, Math.PI * 2, true);
  ctx.fillStyle = grad || pal.ringA;
  ctx.fill("evenodd");

  // Subtle concentric groove tracks reflecting active disc dye
  ctx.strokeStyle = pal.groove || "rgba(129, 140, 248, 0.11)";
  ctx.lineWidth = 0.7;
  for (let rMm = pal.dataInnerMm + 4; rMm <= pal.dataOuterMm - 2; rMm += 4.5) {
    ctx.beginPath();
    ctx.arc(cx, cy, rMm * pxPerMm, 0, Math.PI * 2);
    ctx.stroke();
  }

  const ring = getProcessedZoeRing();
  if (ring) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, dataOuterR, 0, Math.PI * 2);
    ctx.arc(cx, cy, dataInnerR, 0, Math.PI * 2, true);
    ctx.clip("evenodd");
    const d = outerR * 2;

    // Subtle full-ring ghost base
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(zoeState.angle);
    ctx.globalAlpha = useSlit ? 0.22 : 0.95;
    ctx.globalCompositeOperation = blend;
    ctx.drawImage(ring, -d / 2, -d / 2, d, d);
    ctx.restore();

    // Directional slit / diffraction visibility window around 12 o'clock
    if (useSlit) {
      const slitOff = document.createElement("canvas");
      slitOff.width = W; slitOff.height = H;
      const sctx = slitOff.getContext("2d");
      sctx.setTransform(...viewT);
      sctx.save();
      sctx.translate(cx, cy);
      sctx.rotate(zoeState.angle);
      sctx.drawImage(ring, -d / 2, -d / 2, d, d);
      sctx.restore();

      const midR = (dataInnerR + dataOuterR) * 0.5;
      sctx.globalCompositeOperation = "destination-in";
      const mGrad = sctx.createRadialGradient(cx, cy - midR, 4 * pxPerMm, cx, cy - midR, (dataOuterR - dataInnerR) * 1.0);
      mGrad.addColorStop(0, "rgba(255,255,255,1)");
      mGrad.addColorStop(0.55, "rgba(255,255,255,0.82)");
      mGrad.addColorStop(1, "rgba(255,255,255,0)");
      sctx.fillStyle = mGrad;
      sctx.fillRect(0, 0, W, H);

      ctx.globalCompositeOperation = blend;
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(slitOff, 0, 0);
      ctx.restore();
      ctx.globalCompositeOperation = "source-over";

      ctx.beginPath();
      ctx.arc(cx, cy, dataOuterR, -Math.PI / 2 - 0.34, -Math.PI / 2 + 0.34);
      ctx.strokeStyle = pvAlpha(T.acc, 0.78);
      ctx.lineWidth = 2.5;
      ctx.stroke();
    }
    ctx.restore();
  }

  ctx.beginPath();
  ctx.arc(cx, cy, dataInnerR, 0, Math.PI * 2);
  ctx.strokeStyle = T.inner;
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(cx, cy, hubR, 0, Math.PI * 2);
  ctx.fillStyle = T.canvas;
  ctx.fill();
  ctx.strokeStyle = T.hubLine;
  ctx.stroke();

  if (typeof opticalState !== "undefined" && opticalState && opticalState.enabled && typeof applyOpticalLedPreview === "function") {
    applyOpticalLedPreview(canvas, {
      offMode: "dark",
      tiltX: 0,
      viewDistCm: 40,
      view: { zoom, panX: zoeState.panX, panY: zoeState.panY },
    });
  }
  const mixOverlap = window.drawMixtapeRingOverlay?.(ctx, cx, cy, pxPerMm, { form: "form-zoetrope", failed: zoeFit().failed });
  for (const id of ["#btn-zoe-spin", "#zoe-spin-speed", "#zoe-slit-toggle"]) {
    const el = $(id);
    if (el) el.disabled = !zoeState.img;
  }
  const info = $("#zoe-preview-info");
  if (info) {
    info.dataset.base ??= info.textContent;
    if (info.textContent !== info.dataset.base + (mixOverlap || "")) {
      info.textContent = info.dataset.base;
      addStageWarn(info, mixOverlap);
    }
  }
  window.syncGeneratorMixtapeBars?.();
  // The server draws the frames: ask again when the Mixtape leaves another space for them.
  if (zoeState.live && zoeState.spaceKey !== zoeSpaceKey()) renderZoetropePreview();

  // Subtle preset & geometry indicator at bottom-left of canvas
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  if (zoom > 1) {
    ctx.fillStyle = T.ink;
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.fillText(`${zoom.toFixed(1)}×`, W - 10, H - 10);
  }
}

async function renderZoetropePreview() {
  const form = $("#form-zoetrope");
  if (!form) return;
  const badge = $("#zoe-preview-badge");
  const info = $("#zoe-preview-info");
  const current = previewTicket("zoe");
  zoeState.live = true;
  badge.textContent = "Rendering…";
  const fd = new FormData(form);
  const space = window.mixtapeSpace?.("form-zoetrope");
  zoeState.spaceKey = zoeSpaceKey();
  if (space) {
    fd.set("free_inner", String(space.lo));
    if (space.outer) fd.set("free_outer", String(space.hi));
  }
  try {
    const res = await fetch("/api/preview/zoetrope", { method: "POST", body: fd });
    if (!res.ok) throw new Error((await res.json()).detail || "Preview failed");
    const aspect = parseFloat(res.headers.get("X-Frame-Aspect")) || null;
    const count = parseInt(res.headers.get("X-Frame-Count"), 10) || 0;
    const blob = await res.blob();
    if (!current()) return;
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      if (!current()) return;
      zoeState.img = img;
      // Fewer frames than asked for means the animation has no more than that.
      const asked = Math.max(6, Math.min(ZOE_MAX_FRAMES, parseInt(fd.get("frames"), 10) || 16));
      zoeState.source = { aspect, max: count && count < asked ? count : 0 };
      badge.textContent = "Simulated";
      info.dataset.base = "Click Spin Preview to test the rotation animation";
      drawZoetropeCanvas();
    };
    img.src = url;
  } catch (e) {
    if (!current()) return;
    badge.textContent = "Error";
    info.textContent = info.dataset.base = failReason(e) || "Preview failed";
  }
}

const art2dPreviewState = { img: null, label: "", zoom: 1, panX: 0, panY: 0, etched: null, etchedKey: null };
const ART2D_LAYOUT_FIELDS = ["width", "move_x", "move_y", "rotate", "repeat", "repeat_count", "repeat_gap"];

// The size that fills the disc: 116 mm on DVD and BD-R, the data ring of the preset on a CD (113.6 mm for cd-80), never more
// than the 115 mm square a CD build maps to the disc. app/cd_build.py cd_default_width_mm is the same formula.
function art2dDefaultWidth() {
  const band = cdBandOf($("#form-art2d [name=preset]")?.value || "");
  return band ? Math.floor(Math.round(Math.min(2 * band.outer, CD_PICTURE_SQUARE_MM) * 1000) / 100) / 10 : 116;
}
// Follow the preset: a Size still at the old default moves to the new one; a typed size is left alone.
function syncArt2dDefaultWidth() {
  const form = $("#form-art2d");
  const el = form?.querySelector('[name="width"]');
  if (!el) return;
  const next = String(art2dDefaultWidth());
  const prev = form.dataset.widthDefault || el.getAttribute("value") || "116";
  if (el.value === prev || el.value === "") el.value = next;
  form.dataset.widthDefault = next;
  syncArt2dWidthLimit();
}
// Largest Size: a CD maps the square picture to a 115 mm canvas (nothing outside it reaches the disc), a DVD/BD-R takes 240 mm.
function art2dMaxWidth() {
  return cdBandOf($("#form-art2d [name=preset]")?.value || "") ? CD_PICTURE_SQUARE_MM : 240;
}
// The Size field's max, hint and validity message follow the preset (the browser then says why a too-big Size is refused).
function syncArt2dWidthLimit() {
  const form = $("#form-art2d");
  const el = form?.querySelector('[name="width"]');
  if (!el) return;
  const max = art2dMaxWidth();
  el.max = String(max);
  const over = Number(el.value) > max;
  const note = $("#art2d-width-note");
  if (note) {
    note.hidden = max >= 240;
    note.textContent = over ? `Too big: a CD takes at most ${max} mm (the picture canvas). Lower the Size to build.` : `Up to ${max} mm on a CD: the picture canvas.`;
    note.classList.toggle("is-over", over);
  }
  setFieldError(el, "art2d-width-note", over, false); // no focus: this runs while the owner types
  el.setCustomValidity(over ? `Size is at most ${max} mm on a CD: the picture canvas is ${max} mm wide.` : "");
  el.classList.toggle("is-over", over);
}
function art2dLayout() {
  const form = $("#form-art2d");
  const num = (name, dflt, lo, hi) => {
    const v = parseFloat(form?.querySelector(`[name="${name}"]`)?.value);
    return Number.isFinite(v) ? Math.max(lo, Math.min(hi, v)) : dflt;
  };
  return {
    width: num("width", art2dDefaultWidth(), 5, art2dMaxWidth()),
    moveX: num("move_x", 0, -120, 120),
    moveY: num("move_y", 0, -120, 120),
    rotate: num("rotate", 0, -360, 360),
    repeat: form?.querySelector('[name="repeat"]')?.value || "none",
    count: Math.round(num("repeat_count", 6, 2, 36)),
    gap: num("repeat_gap", 0, 0, 60),
  };
}

// The layout as the disc gets it: made smaller or moved beside the Mixtape's files.
function art2dFit() {
  const o = art2dLayout();
  const img = art2dPreviewState.img;
  const aspect = img ? (img.naturalWidth || img.width) / ((img.naturalHeight || img.height) || 1) : 1;
  const asked = { width: o.width, move_x: o.moveX, move_y: o.moveY };
  return fitBesideFiles("form-art2d", asked, [o.rotate, o.repeat, aspect], (space) => {
    const got = fitPlaced(space, { width: o.width, cx: o.moveX, cy: o.moveY, rotate: o.rotate, aspects: [aspect], cover: o.repeat === "grid" });
    return got && { width: got.width, move_x: got.cx, move_y: got.cy };
  });
}
function art2dFittedLayout() {
  const o = art2dLayout(), { used } = art2dFit();
  return { ...o, width: used.width, moveX: used.move_x, moveY: used.move_y, gap: (o.gap * used.width) / o.width };
}

// Same layout as app/art_layout.py, which draws the disc picture: change both together.
// mm from the disc centre, x right, y up, rotation clockwise.
function artPlacements(picW, picH, o) {
  if (o.repeat === "ring") {
    return Array.from({ length: o.count }, (_, k) => {
      const a = (2 * Math.PI * k) / o.count;
      return [o.moveX * Math.cos(a) + o.moveY * Math.sin(a), o.moveY * Math.cos(a) - o.moveX * Math.sin(a), o.rotate + (360 * k) / o.count];
    });
  }
  if (o.repeat === "grid") {
    const rad = (o.rotate * Math.PI) / 180, c = Math.abs(Math.cos(rad)), s = Math.abs(Math.sin(rad));
    const boxW = picW * c + picH * s, boxH = picW * s + picH * c;
    const stepX = boxW + o.gap, stepY = boxH + o.gap, out = [];
    for (let j = Math.ceil((-60 - boxH / 2 - o.moveY) / stepY); j <= Math.floor((60 + boxH / 2 - o.moveY) / stepY); j++) {
      for (let i = Math.ceil((-60 - boxW / 2 - o.moveX) / stepX); i <= Math.floor((60 + boxW / 2 - o.moveX) / stepX); i++) {
        out.push([o.moveX + i * stepX, o.moveY + j * stepY, o.rotate]);
      }
    }
    return out;
  }
  return [[o.moveX, o.moveY, o.rotate]];
}

// The laid-out picture as the laser will etch it, on a square spanning squareMm (115 on CD, else 120), cached: zooming and panning redraw often.
function getEtchedArt2d(img, sz, invert, squareMm = 120) {
  const light = pvTok().light;
  const layout = art2dFittedLayout();
  // A DVD shows greys only with Grey shades on (app/art_layout.py): otherwise the disc is lit or dark at grey 128.
  const form = $("#form-art2d");
  const solid = !isBdrPresetId(form?.querySelector('[name="preset"]')?.value || "") && !form?.querySelector('[name="shades"]')?.checked;
  const lk = JSON.stringify([layout, solid, squareMm]);
  const key = art2dPreviewState.etchedKey;
  if (key && key.img === img && key.sz === sz && key.invert === invert && key.light === light && key.lk === lk) return art2dPreviewState.etched;
  const off = document.createElement("canvas");
  off.width = sz; off.height = sz;
  const octx = off.getContext("2d");
  const ppm = sz / squareMm;
  const iw = img.naturalWidth || img.width, ih = img.naturalHeight || img.height;
  const picW = (layout.width * iw) / Math.max(iw, ih), picH = (layout.width * ih) / Math.max(iw, ih);
  for (const [x, y, rot] of artPlacements(picW, picH, layout)) {
    octx.setTransform(1, 0, 0, 1, sz / 2 + x * ppm, sz / 2 - y * ppm);
    octx.rotate((rot * Math.PI) / 180);
    octx.drawImage(img, (-picW * ppm) / 2, (-picH * ppm) / 2, picW * ppm, picH * ppm);
  }
  const idata = octx.getImageData(0, 0, sz, sz);
  const d = idata.data;
  for (let i = 0; i < d.length; i += 4) {
    if (d[i + 3] < 10) continue;
    let lum = (0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]) / 255;
    if (invert) lum = 1 - lum;
    if (solid) lum = lum * 255 >= 127.5 ? 1 : 0;
    // Laser-etched silver-lavender contrast on AZO purple
    const etched = Math.pow(lum, 0.85);
    if (light) {
      // Pictures stay positive: etched (bright) areas go to paper white, the rest to a deep ink (silver would vanish).
      d[i] = Math.round(44 + etched * 208);
      d[i + 1] = Math.round(36 + etched * 214);
      d[i + 2] = Math.round(110 + etched * 145);
      d[i + 3] = Math.round(d[i + 3] * 0.94);
      continue;
    }
    d[i] = Math.round(35 + etched * 195);
    d[i + 1] = Math.round(30 + etched * 192);
    d[i + 2] = Math.round(82 + etched * 173);
    d[i + 3] = Math.round(d[i + 3] * (0.2 + 0.8 * etched));
  }
  octx.putImageData(idata, 0, 0);
  art2dPreviewState.etched = off;
  art2dPreviewState.etchedKey = { img, sz, invert, light, lk };
  return off;
}

function drawArt2dPreview() {
  return asLedInput(() => paintArt2dPreview());
}

function paintArt2dPreview() {
  const canvas = $("#art2d-preview-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  const cx = W / 2, cy = H / 2;
  const pxPerMm = (W * 0.46) / 60;
  const invert = !!$("#art2d-preview-invert")?.checked;
  syncArt2dDefaultWidth();
  const cdPal = getDiscPalette($("#form-art2d [name=preset]")?.value || "");
  const rOutMm = cdPal.isCd ? cdPal.dataOuterMm : 58, rInMm = cdPal.isCd ? cdPal.dataInnerMm : 24;
  const squareMm = cdPal.isCd ? CD_PICTURE_SQUARE_MM : 120;
  setDataRingLabel(rInMm, rOutMm);
  const T = pvTok();
  const dye = T.light ? getDiscPalette(cdPal.isCd ? $("#form-art2d [name=preset]")?.value || "" : "")
    : { rim: "#12102c", ringA: "#1b164d", ringB: "#312478", ringC: "#141038", ringD: "#2b2069" };

  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, W, H);
  clampView(art2dPreviewState, W, H);
  const { zoom, panX, panY } = art2dPreviewState;
  ctx.setTransform(zoom, 0, 0, zoom, panX, panY);

  // Disc base & AZO dye ring
  ctx.beginPath();
  ctx.arc(cx, cy, 60 * pxPerMm, 0, Math.PI * 2);
  ctx.fillStyle = dye.rim;
  ctx.fill();
  ctx.strokeStyle = T.rim;
  ctx.lineWidth = 1.5;
  ctx.stroke();

  const grad = ctx.createConicGradient ? ctx.createConicGradient(-0.7, cx, cy) : null;
  if (grad) {
    grad.addColorStop(0, dye.ringA);
    grad.addColorStop(0.25, dye.ringB);
    grad.addColorStop(0.5, dye.ringC);
    grad.addColorStop(0.75, dye.ringD || dye.ringB);
    grad.addColorStop(1, dye.ringA);
  }
  ctx.beginPath();
  ctx.arc(cx, cy, rOutMm * pxPerMm, 0, Math.PI * 2);
  ctx.arc(cx, cy, rInMm * pxPerMm, 0, Math.PI * 2, true);
  ctx.fillStyle = grad || dye.ringA;
  ctx.fill("evenodd");

  if (art2dPreviewState.img) {
    const img = art2dPreviewState.img;
    const sz = Math.round(squareMm * pxPerMm);
    // Finer bitmap when zoomed so the etch stays crisp.
    const res = art2dPreviewState.moving || zoom < 1.5 ? 1 : zoom < 3 ? 2 : 3;
    const off = getEtchedArt2d(img, sz * res, invert, squareMm);

    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, rOutMm * pxPerMm, 0, Math.PI * 2);
    ctx.arc(cx, cy, rInMm * pxPerMm, 0, Math.PI * 2, true);
    ctx.clip("evenodd");
    ctx.drawImage(off, cx - sz / 2, cy - sz / 2, sz, sz);
    ctx.restore();
  } else {
    // Subtle concentric guide tracks when empty
    ctx.strokeStyle = "rgba(129, 140, 248, 0.16)";
    ctx.lineWidth = 0.8;
    for (let r = rInMm + 4; r <= rOutMm - 2; r += 7) {
      ctx.beginPath();
      ctx.arc(cx, cy, r * pxPerMm, 0, Math.PI * 2);
      ctx.stroke();
    }
  }

  // Inner clamping ring & spindle hole
  ctx.beginPath();
  ctx.arc(cx, cy, rInMm * pxPerMm, 0, Math.PI * 2);
  ctx.strokeStyle = T.inner;
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(cx, cy, 7.5 * pxPerMm, 0, Math.PI * 2);
  ctx.fillStyle = T.canvas;
  ctx.fill();
  ctx.strokeStyle = T.hubLine;
  ctx.stroke();

  if (typeof opticalState !== "undefined" && opticalState && opticalState.enabled && typeof applyOpticalLedPreview === "function") {
    applyOpticalLedPreview(canvas, {
      offMode: "dark",
      tiltX: 0,
      viewDistCm: 40,
      view: { zoom, panX, panY },
    });
  }
  const mixOverlap = window.drawMixtapeRingOverlay?.(ctx, cx, cy, pxPerMm, { form: "form-art2d", failed: art2dFit().failed });
  const info = $("#art2d-preview-info");
  const art = art2dPreviewState.img;
  if (info) {
    const base = art
      ? `${art2dPreviewState.label || "Image"} · ${art.naturalWidth || art.width}×${art.naturalHeight || art.height} px`
      : "Pick an image to preview it on the disc";
    info.textContent = mixOverlap ? `${base} · ${mixOverlap}` : base;
  }
  const badge = $("#art2d-preview-badge");
  if (badge) badge.textContent = art ? "Simulated" : "No image";

  if (zoom > 1) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = T.ink;
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.fillText(`${zoom.toFixed(1)}×`, W - 10, H - 10);
  }
}

// While a slider or a drag moves, the preview draws from the 1x bitmap, at most once a frame; the full one follows
// 150 ms after the last change. Only the preview: the build takes the form's numbers.
let art2dFrame = 0, art2dSettle = 0;
function drawArt2dLive() {
  art2dPreviewState.moving = true;
  clearTimeout(art2dSettle);
  art2dSettle = setTimeout(settleArt2dPreview, 150);
  if (!art2dFrame) art2dFrame = requestAnimationFrame(() => { art2dFrame = 0; drawArt2dPreview(); });
}
function settleArt2dPreview() {
  if (!art2dPreviewState.moving) return;
  clearTimeout(art2dSettle);
  art2dPreviewState.moving = false;
  drawArt2dPreview();
}

// Drag moves the art and the wheel resizes it, as on the 3D Hologram disc layout.
function bindArt2dLayout(canvas) {
  const form = $("#form-art2d");
  if (!canvas || !form) return;
  const field = (name) => form.querySelector(`[name="${name}"]`);
  const sync = (e) => {
    const repeat = field("repeat").value;
    form.querySelectorAll("[data-art-repeat]").forEach((el) => el.classList.toggle("hidden", el.dataset.artRepeat !== repeat));
    if (e?.type === "input") return drawArt2dLive();
    clearTimeout(art2dSettle);
    art2dPreviewState.moving = false;
    drawArt2dPreview();
  };
  for (const name of ART2D_LAYOUT_FIELDS) {
    field(name)?.addEventListener("input", sync);
    if (name !== "repeat") field(name)?.addEventListener("change", settleArt2dPreview);
  }
  field("repeat").addEventListener("change", sync);
  $("#btn-art2d-fit-ring")?.addEventListener("click", () => {
    const img = art2dPreviewState.img;
    const b = ringBox(img ? img.width / (img.height || 1) : 1);
    field("width").value = String(Math.floor(Math.max(b.w, b.h) * 100) / 100);
    field("move_x").value = "0";
    field("move_y").value = String(Math.round(b.cy * 100) / 100);
    field("rotate").value = "0";
    sync();
  });
  $("#btn-art2d-reset-layout")?.addEventListener("click", () => {
    for (const name of ART2D_LAYOUT_FIELDS) {
      const el = field(name);
      el.value = el.tagName === "SELECT" ? "none" : el.getAttribute("value");
    }
    field("width").value = String(art2dDefaultWidth());
    form.dataset.widthDefault = field("width").value;
    sync();
  });

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, Math.round(v * 10) / 10));
  let drag = null;
  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.pointerType === "touch" || !art2dPreviewState.img) return; // a swipe scrolls the page
    const o = art2dLayout();
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, x0: e.clientX, y0: e.clientY, moveX: o.moveX, moveY: o.moveY };
    canvas.classList.add("dragging");
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id || !dragStarted(drag, e)) return;
    const rect = canvas.getBoundingClientRect();
    const pxPerMm = (((rect.width || 360) * 0.46) / 60) * art2dPreviewState.zoom;
    // Whole mm, or free with Alt.
    const snap = (v) => (e.altKey ? v : Math.round(v));
    field("move_x").value = String(clamp(snap(drag.moveX + (e.clientX - drag.x) / pxPerMm), -120, 120));
    field("move_y").value = String(clamp(snap(drag.moveY - (e.clientY - drag.y) / pxPerMm), -120, 120));
    drawArt2dLive();
  });
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    canvas.classList.remove("dragging");
    try { if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    drag = null;
    settleArt2dPreview();
  };
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
  canvas.addEventListener("lostpointercapture", end);
  canvas.addEventListener("wheel", (e) => {
    if (e.ctrlKey || e.metaKey || !e.deltaY || !art2dPreviewState.img) return; // Ctrl+wheel zooms the view
    e.preventDefault();
    field("width").value = String(clamp(art2dLayout().width + (e.deltaY < 0 ? 4 : -4), 5, art2dMaxWidth()));
    drawArt2dLive();
  }, { passive: false });
  sync();
}

function loadArt2dPreviewSrc(src, label) {
  const current = previewTicket("art2d");
  if (!src) {
    art2dPreviewState.img = null;
    art2dPreviewState.label = "";
    drawArt2dPreview();
    return;
  }
  const img = new Image();
  img.onload = () => {
    if (!current()) return;
    art2dPreviewState.img = img;
    art2dPreviewState.label = label || "2D Art";
    drawArt2dPreview();
  };
  img.src = src;
}

function initArt2dAndZoetrope() {
  // 2D Disc Art sample selector + live preview
  const artForm = $("#form-art2d");
  const artFile = artForm?.querySelector('[name="image_file"]');
  const artSample = $("#sample-art2d-select");
  artSample?.addEventListener("change", () => {
    if (artSample.value) {
      clearLibrarySlot("art2d", { keepPreview: true });
      const meta = (sampleCatalog.art2d || []).find((s) => s.file === artSample.value);
      loadArt2dPreviewSrc(meta?.url || `/api/samples/file/${encodeURIComponent(artSample.value)}`, meta?.name || artSample.value);
    } else {
      if (!$("#art2d-library-item-id")?.value) loadArt2dPreviewSrc(null, "");
    }
  });
  artFile?.addEventListener("change", async () => {
    const f = artFile.files?.[0];
    if (f) {
      if (artSample) artSample.value = "";
      if ($("#art2d-library-item-id")) $("#art2d-library-item-id").value = "";
      $("#art2d-library-banner")?.classList.add("hidden");
      const url = URL.createObjectURL(f);
      const img = new Image();
      const current = previewTicket("art2d");
      img.onload = () => {
        URL.revokeObjectURL(url);
        if (!current()) return;
        art2dPreviewState.img = img;
        art2dPreviewState.label = f.name;
        drawArt2dPreview();
      };
      img.src = url;
      const saved = await autoImportFileToLibrary(f);
      if (saved) {
        bindLibraryAssetToTab("art2d", saved, { switchToTab: false, skipPreviewReload: true });
        return;
      }
      artFile.required = true;
    } else if (!$("#art2d-library-item-id")?.value) {
      loadArt2dPreviewSrc(null, "");
    }
  });
  $("#art2d-preview-invert")?.addEventListener("change", drawArt2dPreview);
  artForm?.querySelector('[name="preset"]')?.addEventListener("change", drawArt2dPreview);
  artForm?.querySelector('[name="shades"]')?.addEventListener("change", drawArt2dPreview);
  bindZoomPan($("#art2d-preview-canvas"), art2dPreviewState, drawArt2dPreview, $("#btn-art2d-reset-view"), { artDrag: true });
  bindArt2dLayout($("#art2d-preview-canvas"));
  drawArt2dPreview();

  // Zoetrope sample selector
  const zoeForm = $("#form-zoetrope");
  const zoeSample = $("#sample-zoe-select");
  const zoeMedia = zoeForm?.querySelector('[name="media_file"]');
  const zoeFrames = zoeForm?.querySelector('[name="frame_files"]');

  zoeSample?.addEventListener("change", () => {
    if (zoeSample.value) {
      clearLibrarySlot("zoetrope", { keepPreview: true });
      if (zoeFrames) zoeFrames.value = "";
      const meta = (sampleCatalog.zoetrope || []).find((s) => s.file === zoeSample.value);
      const framesInput = zoeForm?.querySelector('[name="frames"]');
      if (meta?.frames && framesInput) {
        framesInput.value = String(Math.max(6, Math.min(ZOE_MAX_FRAMES, meta.frames)));
      }
      renderZoetropePreview();
    } else if (!zoeFrames?.files?.length && !$("#zoetrope-library-item-id")?.value) {
      previewTicket("zoe");
      zoeState.live = false;
      zoeState.img = null;
      zoeState.processedCanvas = null;
      zoeState.procKey = "";
      if (zoeState.spinTimer) {
        clearInterval(zoeState.spinTimer);
        zoeState.spinTimer = null;
      }
      const spinBtn = $("#btn-zoe-spin");
      if (spinBtn) spinBtn.textContent = "Spin Preview";
      const badge = $("#zoe-preview-badge");
      if (badge) badge.textContent = "No animation";
      const info = $("#zoe-preview-info");
      if (info) info.textContent = info.dataset.base = ZOE_EMPTY_TEXT;
      drawZoetropeCanvas();
    }
  });
  zoeFrames?.addEventListener("change", () => {
    if (zoeFrames.files?.length) {
      if (zoeSample) zoeSample.value = "";
      clearLibrarySlot("zoetrope", { keepPreview: true });
      // A preview still on its way shows the source these files replace.
      previewTicket("zoe");
      zoeState.live = !!zoeState.img;
      const badge = $("#zoe-preview-badge");
      if (badge?.textContent === "Rendering…") badge.textContent = zoeState.img ? "Simulated" : "No animation";
    }
  });
  // Invert and Threshold are applied by the server, frame by frame, as in the build: a change needs a new picture.
  let zoeRerender = null;
  ["threshold", "invert", "frames"].forEach((nm) => {
    ["input", "change"].forEach((type) => zoeForm?.querySelector(`[name="${nm}"]`)?.addEventListener(type, () => {
      if (!zoeState.live) return;
      clearTimeout(zoeRerender);
      zoeRerender = setTimeout(() => { if (zoeState.live) renderZoetropePreview(); }, 350);
    }));
  });
  ["threshold", "engine", "invert", "preset", "frames"].forEach((nm) => {
    zoeForm?.querySelector(`[name="${nm}"]`)?.addEventListener("input", () => { zoeState.procKey = ""; drawZoetropeCanvas(); });
    zoeForm?.querySelector(`[name="${nm}"]`)?.addEventListener("change", () => { zoeState.procKey = ""; drawZoetropeCanvas(); });
  });
  $("#zoe-slit-toggle")?.addEventListener("change", drawZoetropeCanvas);
  bindZoomPan($("#zoe-preview-canvas"), zoeState, drawZoetropeCanvas, $("#btn-zoe-reset-view"));
}

$("#btn-zoe-spin")?.addEventListener("click", (e) => {
  const btn = e.currentTarget;
  if (zoeState.spinTimer) {
    clearInterval(zoeState.spinTimer);
    zoeState.spinTimer = null;
    btn.textContent = "Spin Preview";
    return;
  }
  btn.textContent = "Stop Spin";
  zoeState.spinTimer = setInterval(() => {
    if (!$("#tab-zoetrope")?.classList.contains("active")) return; // out of sight: it carries on when it is back
    const spd = parseFloat($("#zoe-spin-speed")?.value || "1.0") || 1.0;
    // Frame i sits i steps clockwise from the top, so the ring turns counterclockwise to show 0, 1, 2, ...
    zoeState.angle -= 0.075 * spd;
    drawZoetropeCanvas();
  }, 40);
});
$("#form-zoetrope")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!hasSource(e.target, "#zoe-sec-source") || !(await confirmWithoutMixtape("form-zoetrope"))) return;
  if (!(await ensureUniqueProjectName(e.target))) return;
  const fd = new FormData(e.target);
  fd.set("project_id", projectsState.activeProjectId || ""); // the saved project these settings came from, if any
  const res = await postBuild("/api/generate/zoetrope", fd);
  if (!res.ok) return showFailed(res, "Could not start the build.");
  const job = await res.json();
  attachJob(job.id, job.title);
  loadOutputs();
});
drawZoetropeCanvas();

// ── Modals & Escape Handling ──
$("#btn-tilt-expand")?.addEventListener("click", () => {
  $("#tilt-modal")?.classList.remove("hidden");
  drawTiltArtPreview();
});
$("#btn-tilt-modal-close")?.addEventListener("click", () => $("#tilt-modal")?.classList.add("hidden"));
$("#tilt-modal")?.addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.classList.add("hidden"); });
$("#modal-tilt-slider")?.addEventListener("input", (e) => {
  if ($("#tilt-preview-slider")) $("#tilt-preview-slider").value = e.target.value;
  drawTiltArtPreview();
});
$("#btn-modal-tilt-auto")?.addEventListener("click", () => $("#btn-tilt-auto")?.click());

$("#btn-lr-guide")?.addEventListener("click", (e) => {
  e.preventDefault();
  e.stopPropagation();
  $("#lr-guide-modal")?.classList.remove("hidden");
});
$("#btn-lr-guide-close")?.addEventListener("click", () => $("#lr-guide-modal")?.classList.add("hidden"));
$("#lr-guide-modal")?.addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.classList.add("hidden"); });

$("#btn-about")?.addEventListener("click", () => $("#about-modal")?.classList.remove("hidden"));
$("#btn-about-close")?.addEventListener("click", () => $("#about-modal")?.classList.add("hidden"));
$("#about-modal")?.addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.classList.add("hidden"); });

// ── Unified Context Help System ──
const HELP_VISUALS = {
  patterns: `<svg viewBox="0 0 520 150" aria-label="Ladder vs Classic diffraction comparison">
    <rect x="10" y="10" width="242" height="130" rx="8" fill="#111626" stroke="#334155"/>
    <text x="131" y="30" fill="#7dd3fc" font-size="12" font-weight="bold" text-anchor="middle">Ladder (Recommended 3D)</text>
    <rect x="45" y="108" width="172" height="12" rx="3" fill="#1e293b" stroke="#818cf8"/>
    <path d="M131 108 L98 48 M131 108 L164 48" stroke="#38bdf8" stroke-width="2.2"/>
    <circle cx="96" cy="44" r="6" fill="#38bdf8"/><circle cx="166" cy="44" r="6" fill="#f472b6"/>
    <text x="131" y="133" fill="#94a3b8" font-size="10.5" text-anchor="middle">Sharp narrow beams • minimal ghosting</text>
    <rect x="268" y="10" width="242" height="130" rx="8" fill="#111626" stroke="#334155"/>
    <text x="389" y="30" fill="#f9a8d4" font-size="12" font-weight="bold" text-anchor="middle">Classic (Single-Byte)</text>
    <rect x="303" y="108" width="172" height="12" rx="3" fill="#1e293b" stroke="#64748b"/>
    <path d="M389 108 L335 46 L375 46 Z" fill="#38bdf8" opacity="0.24"/>
    <path d="M389 108 L403 46 L443 46 Z" fill="#f472b6" opacity="0.24"/>
    <circle cx="355" cy="44" r="6" fill="#38bdf8"/><circle cx="423" cy="44" r="6" fill="#f472b6"/>
    <text x="389" y="133" fill="#94a3b8" font-size="10.5" text-anchor="middle">Brighter rainbow • wider overlap</text>
  </svg>`,

  off_mode: `<svg viewBox="0 0 520 135" aria-label="Off-pixel background scatter modes">
    <rect x="12" y="12" width="154" height="110" rx="8" fill="#111626" stroke="#818cf8"/>
    <text x="89" y="32" fill="#c7d2fe" font-size="11.5" font-weight="bold" text-anchor="middle">Darkest</text>
    <rect x="32" y="46" width="114" height="44" rx="4" fill="#07090f" stroke="#334155"/>
    <text x="89" y="72" fill="#8b95a8" font-size="10" text-anchor="middle">Zero-diffraction floor</text>
    <text x="89" y="110" fill="#86efac" font-size="10" text-anchor="middle">Highest contrast</text>

    <rect x="183" y="12" width="154" height="110" rx="8" fill="#111626" stroke="#334155"/>
    <text x="260" y="32" fill="#cbd5e1" font-size="11.5" font-weight="bold" text-anchor="middle">Fixed Away-Angle</text>
    <path d="M260 90 L318 46" stroke="#f59e0b" stroke-width="2" stroke-dasharray="4 3"/>
    <text x="260" y="110" fill="#94a3b8" font-size="10" text-anchor="middle">Steers light sideways</text>

    <rect x="354" y="12" width="154" height="110" rx="8" fill="#111626" stroke="#334155"/>
    <text x="431" y="32" fill="#cbd5e1" font-size="11.5" font-weight="bold" text-anchor="middle">Mixed</text>
    <path d="M431 90 L385 48 M431 90 L431 44 M431 90 L476 48" stroke="#94a3b8" stroke-width="1.5" stroke-dasharray="3 3"/>
    <text x="431" y="110" fill="#94a3b8" font-size="10" text-anchor="middle">Soft diffused backdrop</text>
  </svg>`,

  detail: `<svg viewBox="0 0 520 130" aria-label="Dither dot pitch comparison">
    <rect x="12" y="12" width="154" height="106" rx="8" fill="#111626" stroke="#818cf8"/>
    <text x="89" y="32" fill="#7dd3fc" font-size="11.5" font-weight="bold" text-anchor="middle">0.05 mm (Fine)</text>
    <g fill="#a5b4fc">${[0,1,2,3,4,5].map(r=>[0,1,2,3,4,5,6,7].map(c=>`<circle cx="${46+c*12}" cy="${45+r*10}" r="2"/>`).join("")).join("")}</g>
    <rect x="183" y="12" width="154" height="106" rx="8" fill="#111626" stroke="#334155"/>
    <text x="260" y="32" fill="#cbd5e1" font-size="11.5" font-weight="bold" text-anchor="middle">0.10 mm (Normal)</text>
    <g fill="#94a3b8">${[0,1,2,3].map(r=>[0,1,2,3,4].map(c=>`<circle cx="${224+c*18}" cy="${48+r*15}" r="3.4"/>`).join("")).join("")}</g>
    <rect x="354" y="12" width="154" height="106" rx="8" fill="#111626" stroke="#334155"/>
    <text x="431" y="32" fill="#cbd5e1" font-size="11.5" font-weight="bold" text-anchor="middle">0.20 mm (Coarse)</text>
    <g fill="#64748b">${[0,1,2].map(r=>[0,1,2].map(c=>`<circle cx="${403+c*28}" cy="${52+r*22}" r="5.5"/>`).join("")).join("")}</g>
  </svg>`,

  disc_band: `<svg viewBox="0 0 520 175" aria-label="120mm DVD-R writable radial band and offsets">
    <circle cx="145" cy="88" r="76" fill="#151629" stroke="#475569" stroke-width="1.5"/>
    <circle cx="145" cy="88" r="72" fill="#1e1b44" stroke="#818cf8" stroke-dasharray="3 3"/>
    <circle cx="145" cy="88" r="30" fill="#131724" stroke="#64748b"/>
    <circle cx="145" cy="88" r="10" fill="#090b12" stroke="#475569"/>
    <rect x="121" y="23" width="48" height="44" rx="3" fill="rgba(56,189,248,0.22)" stroke="#38bdf8" stroke-width="1.6"/>
    <text x="145" y="48" fill="#bae6fd" font-size="9.5" text-anchor="middle">12 o'clock</text>
    <line x1="145" y1="14" x2="145" y2="88" stroke="#94a3b8" stroke-width="1" stroke-dasharray="2 2"/>
    <line x1="215" y1="88" x2="145" y2="88" stroke="#94a3b8" stroke-width="1" stroke-dasharray="2 2"/>
    <text x="255" y="45" fill="#e2e8f0" font-size="12" font-weight="bold">DVD-5 Writable Band</text>
    <text x="255" y="66" fill="#94a3b8" font-size="11">• Outer radius: 58 mm (120 mm disc)</text>
    <text x="255" y="84" fill="#94a3b8" font-size="11">• Inner clamping hub: 24 mm</text>
    <text x="255" y="102" fill="#38bdf8" font-size="11">• Default center: 41 mm above hub (12 o'clock)</text>
    <text x="255" y="122" fill="#f472b6" font-size="11">• Move X / Move Y nudge artwork inside ring</text>
    <text x="255" y="142" fill="#cbd5e1" font-size="11">• Width &gt; 55 mm clips cleanly at rim/hole</text>
  </svg>`,

  angles_fan: `<svg viewBox="0 0 520 155" aria-label="Multi-angle views and rotation axes">
    <rect x="12" y="12" width="242" height="130" rx="8" fill="#111626" stroke="#334155"/>
    <text x="133" y="30" fill="#7dd3fc" font-size="11.5" font-weight="bold" text-anchor="middle">Eye Fan (Views &amp; Turn Step)</text>
    <circle cx="133" cy="112" r="14" fill="#312e81" stroke="#818cf8" stroke-width="1.8"/>
    <path d="M133 98 L75 50 M133 98 L133 44 M133 98 L191 50" stroke="#38bdf8" stroke-width="1.8"/>
    <circle cx="75" cy="48" r="5" fill="#38bdf8"/><circle cx="133" cy="42" r="5" fill="#a5b4fc"/><circle cx="191" cy="48" r="5" fill="#f472b6"/>
    <text x="133" y="135" fill="#94a3b8" font-size="10" text-anchor="middle">Each view differs by Turn Step (°)</text>

    <rect x="266" y="12" width="242" height="130" rx="8" fill="#111626" stroke="#334155"/>
    <text x="387" y="30" fill="#f9a8d4" font-size="11.5" font-weight="bold" text-anchor="middle">3D Pose (Yaw / Pitch / Zoom)</text>
    <ellipse cx="387" cy="84" rx="46" ry="18" fill="none" stroke="#38bdf8" stroke-width="1.5" stroke-dasharray="4 3"/>
    <ellipse cx="387" cy="84" rx="18" ry="42" fill="none" stroke="#f472b6" stroke-width="1.5" stroke-dasharray="4 3"/>
    <circle cx="387" cy="84" r="10" fill="#818cf8"/>
    <text x="444" y="88" fill="#38bdf8" font-size="10">Yaw</text>
    <text x="387" y="40" fill="#f472b6" font-size="10" text-anchor="middle">Pitch</text>
    <text x="387" y="135" fill="#94a3b8" font-size="10" text-anchor="middle">Drag preview canvas to set live</text>
  </svg>`,

  distance: `<svg viewBox="0 0 520 130" aria-label="Viewing distance ray convergence">
    <rect x="44" y="28" width="16" height="74" rx="3" fill="#1e1b44" stroke="#818cf8" stroke-width="1.8"/>
    <text x="52" y="116" fill="#94a3b8" font-size="10" text-anchor="middle">Disc</text>
    <path d="M60 40 L430 62 M60 90 L430 68" stroke="#38bdf8" stroke-width="1.8"/>
    <circle cx="445" cy="65" r="14" fill="#111626" stroke="#f472b6" stroke-width="1.8"/>
    <circle cx="445" cy="65" r="5" fill="#f472b6"/>
    <line x1="65" y1="106" x2="430" y2="106" stroke="#64748b" stroke-dasharray="4 3"/>
    <text x="248" y="100" fill="#e2e8f0" font-size="11" text-anchor="middle">Viewing Distance (15–100 cm, default 40 cm)</text>
    <text x="445" y="96" fill="#f9a8d4" font-size="10" text-anchor="middle">Eyes</text>
  </svg>`,

  symmetry: `<svg viewBox="0 0 520 130" aria-label="Disc copies and symmetry options">
    <g transform="translate(86,65)">
      <circle r="44" fill="#151629" stroke="#475569"/><circle r="16" fill="#090b12" stroke="#475569"/>
      <rect x="-10" y="-38" width="20" height="16" fill="#38bdf8" rx="2"/>
      <text y="56" fill="#94a3b8" font-size="10" text-anchor="middle">Single (1)</text>
    </g>
    <g transform="translate(260,65)">
      <circle r="44" fill="#151629" stroke="#818cf8"/><circle r="16" fill="#090b12" stroke="#475569"/>
      <rect x="-10" y="-38" width="20" height="16" fill="#38bdf8" rx="2"/>
      <rect x="-10" y="22" width="20" height="16" fill="#f472b6" rx="2"/>
      <text y="56" fill="#cbd5e1" font-size="10" text-anchor="middle">Top + Bottom (2)</text>
    </g>
    <g transform="translate(434,65)">
      <circle r="44" fill="#151629" stroke="#475569"/><circle r="16" fill="#090b12" stroke="#475569"/>
      ${[0,60,120,180,240,300].map(a=>`<rect x="-6" y="-36" width="12" height="12" fill="#a5b4fc" rx="2" transform="rotate(${a})"/>`).join("")}
      <text y="56" fill="#94a3b8" font-size="10" text-anchor="middle">Repeat Max</text>
    </g>
  </svg>`,

  depth_map: `<svg viewBox="0 0 520 130" aria-label="Depth map parallax shift">
    <defs><linearGradient id="dmgrad" x1="0" y1="0" x2="1" y2="0"><stop offset="0%" stop-color="#0f172a"/><stop offset="100%" stop-color="#f8fafc"/></linearGradient></defs>
    <rect x="20" y="24" width="180" height="58" rx="6" fill="url(#dmgrad)" stroke="#475569"/>
    <text x="34" y="57" fill="#a8b3c4" font-size="11">Far (black)</text>
    <text x="188" y="57" fill="#090b12" font-size="11" font-weight="bold" text-anchor="end">Near (white)</text>
    <path d="M214 53 L254 53" stroke="#818cf8" stroke-width="2.2"/>
    <polygon points="254,48 264,53 254,58" fill="#818cf8"/>
    <rect x="276" y="18" width="224" height="90" rx="8" fill="#111626" stroke="#334155"/>
    <text x="388" y="42" fill="#7dd3fc" font-size="11.5" font-weight="bold" text-anchor="middle">Parallax Displacement</text>
    <text x="388" y="64" fill="#cbd5e1" font-size="10.5" text-anchor="middle">Near objects shift forward/sideways</text>
    <text x="388" y="82" fill="#94a3b8" font-size="10.5" text-anchor="middle">Focus plane stays anchored cleanly</text>
  </svg>`,

  tilt_angles: `<svg viewBox="0 0 520 130" aria-label="Tilt-image 1-4 grating reflection">
    <rect x="40" y="94" width="440" height="12" rx="4" fill="#1e1b44" stroke="#818cf8"/>
    ${[1,2,3,4].map((i, idx) => {
      const x = 110 + idx * 98;
      const cols = ["#38bdf8", "#a855f7", "#f472b6", "#facc15"];
      return `<path d="M${x} 94 L${x - 32 + idx * 22} 32" stroke="${cols[idx]}" stroke-width="2.4"/>
              <circle cx="${x - 32 + idx * 22}" cy="28" r="8" fill="${cols[idx]}" opacity="0.85"/>
              <text x="${x - 32 + idx * 22}" y="31.5" fill="#090b12" font-size="9" font-weight="bold" text-anchor="middle">${i}</text>`;
    }).join("")}
    <text x="260" y="121" fill="#94a3b8" font-size="10.5" text-anchor="middle">Each image flashes brightly at its own tilt angle under one point light</text>
  </svg>`,

  zoetrope_ring: `<svg viewBox="0 0 520 140" aria-label="Zoetrope radial frame ring">
    <circle cx="120" cy="70" r="56" fill="#151629" stroke="#475569"/>
    <circle cx="120" cy="70" r="21" fill="#090b12" stroke="#475569"/>
    ${Array.from({length: 12}, (_, i) => {
      const a = (i * 30 * Math.PI) / 180;
      const x = 120 + Math.cos(a) * 39;
      const y = 70 + Math.sin(a) * 39;
      return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="#38bdf8" opacity="${(0.35 + (i / 12) * 0.65).toFixed(2)}"/>`;
    }).join("")}
    <text x="215" y="45" fill="#e2e8f0" font-size="12" font-weight="bold">Spinning Ring Animation</text>
    <text x="215" y="68" fill="#94a3b8" font-size="11">Frames 1..N are arranged evenly around the</text>
    <text x="215" y="85" fill="#94a3b8" font-size="11">24–58 mm band. Spin slowly or strobe under LED</text>
    <text x="215" y="102" fill="#7dd3fc" font-size="11">to watch frames animate smoothly in a loop.</text>
  </svg>`,

  cal_spiral: `<svg viewBox="0 0 520 130" aria-label="Spiral track pitch calibration curve">
    <rect x="20" y="16" width="480" height="96" rx="8" fill="#111626" stroke="#334155"/>
    <path d="M50 92 Q 240 80 465 36" fill="none" stroke="#38bdf8" stroke-width="2.4"/>
    <path d="M50 92 L 465 44" fill="none" stroke="#64748b" stroke-width="1.4" stroke-dasharray="4 4"/>
    <text x="260" y="34" fill="#c7d2fe" font-size="11" font-weight="bold" text-anchor="middle">Measured Spiral Radius vs. LBA Sector</text>
    <text x="150" y="102" fill="#94a3b8" font-size="10" text-anchor="middle">Dashed: linear fit</text>
    <text x="360" y="102" fill="#38bdf8" font-size="10" text-anchor="middle">Solid: quadratic pitch curve</text>
  </svg>`,

  lr_tiles: `<svg viewBox="0 0 640 240" aria-label="Animated L/R test tile guide">
    <circle cx="70" cy="115" r="16" fill="#fde047" opacity="0.9">
      <animate attributeName="opacity" values="0.7;1;0.7" dur="2.4s" repeatCount="indefinite"/>
    </circle>
    <text x="70" y="150" fill="#fde047" font-size="11" text-anchor="middle">1. Single LED</text>
    <text x="70" y="164" fill="#94a3b8" font-size="10" text-anchor="middle">(~20° to your left)</text>
    <line x1="88" y1="115" x2="255" y2="95" stroke="#fde047" stroke-width="1.5" stroke-dasharray="5 4" opacity="0.6"/>
    <circle cx="310" cy="120" r="85" fill="#1b1744" stroke="#475569" stroke-width="2"/>
    <circle cx="310" cy="120" r="26" fill="#090b12" stroke="#475569" stroke-width="1.5"/>
    <text x="310" y="224" fill="#cbd5e1" font-size="11" text-anchor="middle">2. Flip disc upside down (tiles 1–5 at top)</text>
    <rect x="266" y="48" width="14" height="14" rx="2" fill="#1e293b" stroke="#64748b"/>
    <rect x="284" y="44" width="14" height="14" rx="2" fill="#1e293b" stroke="#64748b"/>
    <rect x="303" y="42" width="14" height="14" rx="2" fill="#1e293b" stroke="#818cf8" stroke-width="1.8"/>
    <rect x="322" y="44" width="14" height="14" rx="2" fill="#1e293b" stroke="#64748b"/>
    <rect x="340" y="48" width="14" height="14" rx="2" fill="#1e293b" stroke="#64748b"/>
    <rect x="445" y="45" width="150" height="115" rx="10" fill="#111626" stroke="#334155"/>
    <text x="520" y="66" fill="#94a3b8" font-size="11" text-anchor="middle">3. Close ONE eye at a time</text>
    <text x="492" y="122" fill="#38bdf8" font-size="48" font-weight="bold" text-anchor="middle">L<animate attributeName="opacity" values="1;1;0.12;0.12;1" dur="4s" repeatCount="indefinite"/></text>
    <text x="548" y="122" fill="#f472b6" font-size="48" font-weight="bold" text-anchor="middle">R<animate attributeName="opacity" values="0.12;0.12;1;1;0.12" dur="4s" repeatCount="indefinite"/></text>
    <text x="520" y="148" fill="#38bdf8" font-size="11" text-anchor="middle">Left eye sees only L<animate attributeName="opacity" values="1;1;0;0;1" dur="4s" repeatCount="indefinite"/></text>
    <text x="520" y="148" fill="#f472b6" font-size="11" text-anchor="middle">Right eye sees only R<animate attributeName="opacity" values="0;0;1;1;0" dur="4s" repeatCount="indefinite"/></text>
    <text x="520" y="182" fill="#94a3b8" font-size="10.5" text-anchor="middle">Both open = both letters show!</text>
    <text x="520" y="198" fill="#cbd5e1" font-size="10.5" text-anchor="middle">Pick the tile with least ghosting.</text>
  </svg>`,
  // round5 (item 59): visuals for previously text-only entries
  sbs_layout: `<svg viewBox="0 0 520 130" aria-label="Side-by-side stereo layout: left half is the left eye">
    <rect x="110" y="14" width="300" height="84" rx="6" fill="#111626" stroke="#475569"/>
    <path d="M260 14v84" stroke="#475569" stroke-dasharray="4 3"/>
    <circle cx="190" cy="52" r="20" fill="#1e293b" stroke="#38bdf8" stroke-width="2"/>
    <circle cx="330" cy="52" r="20" fill="#1e293b" stroke="#f472b6" stroke-width="2"/>
    <text x="190" y="90" fill="#38bdf8" font-size="12" font-weight="bold" text-anchor="middle">L</text>
    <text x="330" y="90" fill="#f472b6" font-size="12" font-weight="bold" text-anchor="middle">R</text>
    <text x="260" y="118" fill="#94a3b8" font-size="10.5" text-anchor="middle">One image: left half = Left eye, right half = Right eye</text>
  </svg>`,
  sbs_squeezed: `<svg viewBox="0 0 520 130" aria-label="Half-width squeezed SBS is stretched back to full width">
    <rect x="30" y="14" width="150" height="84" rx="6" fill="#111626" stroke="#475569"/>
    <path d="M105 14v84" stroke="#475569" stroke-dasharray="4 3"/>
    <ellipse cx="67" cy="56" rx="11" ry="22" fill="#1e293b" stroke="#38bdf8" stroke-width="2"/>
    <ellipse cx="143" cy="56" rx="11" ry="22" fill="#1e293b" stroke="#f472b6" stroke-width="2"/>
    <text x="105" y="118" fill="#94a3b8" font-size="10.5" text-anchor="middle">Squeezed: halves look tall and thin</text>
    <path d="M200 56h60M250 48l10 8-10 8" stroke="#a5b4fc" stroke-width="2.2" fill="none" stroke-linecap="round"/>
    <text x="230" y="42" fill="#a5b4fc" font-size="10.5" text-anchor="middle">stretch x2</text>
    <rect x="280" y="14" width="220" height="84" rx="6" fill="#111626" stroke="#475569"/>
    <path d="M390 14v84" stroke="#475569" stroke-dasharray="4 3"/>
    <circle cx="335" cy="56" r="22" fill="#1e293b" stroke="#38bdf8" stroke-width="2"/>
    <circle cx="445" cy="56" r="22" fill="#1e293b" stroke="#f472b6" stroke-width="2"/>
    <text x="390" y="118" fill="#94a3b8" font-size="10.5" text-anchor="middle">Restored: each eye at full aspect</text>
  </svg>`,
  sbs_cross: `<svg viewBox="0 0 520 130" aria-label="Cross-eyed SBS has the right eye on the left half">
    <rect x="30" y="14" width="190" height="84" rx="6" fill="#111626" stroke="#475569"/>
    <path d="M125 14v84" stroke="#475569" stroke-dasharray="4 3"/>
    <text x="77" y="66" fill="#38bdf8" font-size="26" font-weight="bold" text-anchor="middle">L</text>
    <text x="173" y="66" fill="#f472b6" font-size="26" font-weight="bold" text-anchor="middle">R</text>
    <text x="125" y="118" fill="#94a3b8" font-size="10.5" text-anchor="middle">Parallel (default): L | R</text>
    <rect x="300" y="14" width="190" height="84" rx="6" fill="#111626" stroke="#a5b4fc"/>
    <path d="M395 14v84" stroke="#475569" stroke-dasharray="4 3"/>
    <text x="347" y="66" fill="#f472b6" font-size="26" font-weight="bold" text-anchor="middle">R</text>
    <text x="443" y="66" fill="#38bdf8" font-size="26" font-weight="bold" text-anchor="middle">L</text>
    <text x="395" y="118" fill="#a5b4fc" font-size="10.5" text-anchor="middle">Cross-eyed: R | L (tick this box)</text>
    <path d="M236 46h48M272 38l12 8-12 8M284 72h-48M248 64l-12 8 12 8" stroke="#94a3b8" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  lr_files: `<svg viewBox="0 0 520 130" aria-label="Two separate images, left eye and right eye">
    <rect x="95" y="14" width="130" height="84" rx="6" fill="#111626" stroke="#38bdf8" stroke-width="1.6"/>
    <circle cx="160" cy="56" r="20" fill="#1e293b" stroke="#38bdf8" stroke-width="2"/>
    <text x="160" y="118" fill="#38bdf8" font-size="11" font-weight="bold" text-anchor="middle">Left image</text>
    <rect x="295" y="14" width="130" height="84" rx="6" fill="#111626" stroke="#f472b6" stroke-width="1.6"/>
    <circle cx="352" cy="56" r="20" fill="#1e293b" stroke="#f472b6" stroke-width="2"/>
    <text x="360" y="118" fill="#f472b6" font-size="11" font-weight="bold" text-anchor="middle">Right image</text>
    <text x="260" y="62" fill="#94a3b8" font-size="18" text-anchor="middle">+</text>
  </svg>`,
  swap_eyes: `<svg viewBox="0 0 520 130" aria-label="Swap reverses which eye gets which view">
    <circle cx="90" cy="44" r="22" fill="#111626" stroke="#38bdf8" stroke-width="2"/><text x="90" y="50" fill="#38bdf8" font-size="16" font-weight="bold" text-anchor="middle">L</text>
    <circle cx="170" cy="44" r="22" fill="#111626" stroke="#f472b6" stroke-width="2"/><text x="170" y="50" fill="#f472b6" font-size="16" font-weight="bold" text-anchor="middle">R</text>
    <text x="130" y="96" fill="#94a3b8" font-size="10.5" text-anchor="middle">Normal: depth reads correctly</text>
    <path d="M205 50h110M303 42l12 8-12 8" stroke="#a5b4fc" stroke-width="2.2" fill="none" stroke-linecap="round"/>
    <text x="260" y="36" fill="#a5b4fc" font-size="10.5" text-anchor="middle">Swap L/R</text>
    <circle cx="350" cy="44" r="22" fill="#111626" stroke="#f472b6" stroke-width="2"/><text x="350" y="50" fill="#f472b6" font-size="16" font-weight="bold" text-anchor="middle">R</text>
    <circle cx="430" cy="44" r="22" fill="#111626" stroke="#38bdf8" stroke-width="2"/><text x="430" y="50" fill="#38bdf8" font-size="16" font-weight="bold" text-anchor="middle">L</text>
    <text x="390" y="96" fill="#94a3b8" font-size="10.5" text-anchor="middle">Swapped: fixes inside-out depth</text>
  </svg>`,
  dither_threshold: `<svg viewBox="0 0 520 130" aria-label="Threshold gives a hard silhouette, dither approximates smooth shading">
    <defs><radialGradient id="hvg1"><stop offset="0" stop-color="#e2e8f0"/><stop offset="1" stop-color="#1e293b"/></radialGradient></defs>
    <rect x="12" y="12" width="154" height="106" rx="8" fill="#111626" stroke="#334155"/>
    <circle cx="89" cy="55" r="34" fill="url(#hvg1)"/>
    <text x="89" y="108" fill="#cbd5e1" font-size="11" text-anchor="middle">Source (smooth shading)</text>
    <rect x="183" y="12" width="154" height="106" rx="8" fill="#111626" stroke="#818cf8"/>
    <circle cx="260" cy="55" r="24" fill="#e2e8f0"/>
    <text x="260" y="108" fill="#cbd5e1" font-size="11" text-anchor="middle">Threshold: hard on/off</text>
    <rect x="354" y="12" width="154" height="106" rx="8" fill="#111626" stroke="#818cf8"/>
    <g fill="#e2e8f0">${[...Array(11)].map((_,r)=>[...Array(11)].map((_,c)=>{const d=Math.hypot(c-5,r-5)/5.4; return (d<1 && ((r*7+c*13)%10)/10 > d*0.95) ? `<circle cx="${396+c*7+(r%2)*3}" cy="${22+r*6.4}" r="2.3"/>` : "";}).join("")).join("")}</g>
    <text x="431" y="108" fill="#cbd5e1" font-size="11" text-anchor="middle">Dither: dots fake shading</text>
  </svg>`,
  zoom_scale: `<svg viewBox="0 0 520 130" aria-label="Zoom scales the object inside its box">
    <rect x="22" y="12" width="144" height="92" rx="6" fill="#111626" stroke="#334155"/><circle cx="94" cy="58" r="14" fill="#1e293b" stroke="#38bdf8" stroke-width="2"/>
    <text x="94" y="120" fill="#94a3b8" font-size="10.5" text-anchor="middle">0.5x: small, lots of margin</text>
    <rect x="188" y="12" width="144" height="92" rx="6" fill="#111626" stroke="#818cf8"/><circle cx="260" cy="58" r="30" fill="#1e293b" stroke="#38bdf8" stroke-width="2"/>
    <text x="260" y="120" fill="#94a3b8" font-size="10.5" text-anchor="middle">1.0x: fits the box</text>
    <rect x="354" y="12" width="144" height="92" rx="6" fill="#111626" stroke="#334155"/><svg x="354" y="12" width="144" height="92" viewBox="0 0 144 92"><circle cx="72" cy="46" r="60" fill="#1e293b" stroke="#38bdf8" stroke-width="2"/></svg>
    <text x="426" y="120" fill="#94a3b8" font-size="10.5" text-anchor="middle">2.0x: cropped tight</text>
  </svg>`,
  focus_plane: `<svg viewBox="0 0 520 130" aria-label="Focus depth picks the plane that stays on the disc surface">
    <rect x="30" y="94" width="460" height="6" rx="3" fill="#1e293b" stroke="#818cf8"/>
    <text x="30" y="118" fill="#94a3b8" font-size="10.5">Disc surface (zero parallax)</text>
    <g stroke="#334155" stroke-dasharray="3 3"><path d="M100 20v74M260 20v74M420 20v74"/></g>
    <g font-size="10.5" text-anchor="middle" fill="#cbd5e1"><text x="100" y="14">0 = background</text><text x="260" y="14">0.5 = mid-plane</text><text x="420" y="14">1 = foreground</text></g>
    <circle cx="100" cy="60" r="10" fill="#38bdf8"/><circle cx="260" cy="60" r="10" fill="#a5b4fc"/><circle cx="420" cy="60" r="10" fill="#f472b6"/>
    <text x="260" y="84" fill="#94a3b8" font-size="10" text-anchor="middle">pick which plane stays still</text>
  </svg>`,
  invert_depth_map: `<svg viewBox="0 0 520 130" aria-label="Depth polarity: white = near versus black = near">
    <defs><linearGradient id="hvg2"><stop offset="0" stop-color="#0b0f1a"/><stop offset="1" stop-color="#f1f5f9"/></linearGradient><linearGradient id="hvg3"><stop offset="0" stop-color="#f1f5f9"/><stop offset="1" stop-color="#0b0f1a"/></linearGradient></defs>
    <text x="40" y="20" fill="#cbd5e1" font-size="10.5">Default: white = near</text>
    <rect x="40" y="28" width="190" height="30" rx="5" fill="url(#hvg2)" stroke="#475569"/>
    <text x="40" y="76" fill="#94a3b8" font-size="10">far</text><text x="230" y="76" fill="#94a3b8" font-size="10" text-anchor="end">near</text>
    <text x="290" y="20" fill="#a5b4fc" font-size="10.5">Inverted: black = near (tick box)</text>
    <rect x="290" y="28" width="190" height="30" rx="5" fill="url(#hvg3)" stroke="#a5b4fc"/>
    <text x="290" y="76" fill="#94a3b8" font-size="10">far</text><text x="480" y="76" fill="#94a3b8" font-size="10" text-anchor="end">near</text>
    <text x="260" y="108" fill="#94a3b8" font-size="10.5" text-anchor="middle">Tick it if depth looks inside-out</text>
  </svg>`,
  mixtape_ring: `<svg viewBox="0 0 520 150" aria-label="Outer Rim versus Inner Hub data ring placement">
    <circle cx="130" cy="64" r="58" fill="#111626" stroke="#475569"/><circle cx="130" cy="64" r="16" fill="#0b0f1a" stroke="#475569"/>
    <circle cx="130" cy="64" r="55" fill="none" stroke="#38bdf8" stroke-width="5"/>
    <text x="130" y="143" fill="#cbd5e1" font-size="10.5" text-anchor="middle">Outer Rim: thin ring, 2.4x less width per MB</text>
    <circle cx="390" cy="64" r="58" fill="#111626" stroke="#475569"/><circle cx="390" cy="64" r="16" fill="#0b0f1a" stroke="#475569"/>
    <circle cx="390" cy="64" r="28" fill="none" stroke="#f472b6" stroke-width="12"/>
    <text x="390" y="143" fill="#cbd5e1" font-size="10.5" text-anchor="middle">Inner Hub: wider ring near the center</text>
  </svg>`,
};

const HELP_TOPICS = {
  card_hologram: {
    category: "Overview",
    title: "3D Hologram",
    desc: "Encodes 2–7 distinct camera perspectives into micro-diffraction gratings etched along DVD-R spiral pits. Under a single bare point light (phone LED in a dark room), each eye intercepts a different diffracted lobe for true glasses-free 3D stereoscopic parallax.",
    rec: "Use a calibrated spindle preset, Ladder gratings, Darkest background, and 3 views at 6° turn step for the sharpest first hologram.",
    visual: "angles_fan",
  },
  card_tilt: {
    category: "Overview",
    title: "Tilt-Image Disc (Why 1–4 Angles?)",
    desc: "Each image is etched using a distinct diffraction grating pitch that reflects light at a unique tilt angle. DVD-R pit spacing provides 4 cleanly separable angular lobes across a comfortable handheld tilt range; adding more than 4 images forces adjacent diffraction lobes to overlap, causing severe ghosting and washed-out contrast.",
    rec: "2–3 bold high-contrast graphics give razor-sharp switching; 4 is the maximum for clean visual separation.",
    visual: "tilt_angles",
  },
  card_art2d: {
    category: "Overview",
    title: "2D Art",
    desc: "Uses DiscImageStudio's radial geometry solver to map monochrome artwork directly onto the physical disc sectors (DVD-R, BD-R, or CD-R). Unlike diffraction holograms, 2D art is visible across wide viewing angles like a laser-etched engraving on the disc surface.",
    rec: "Best for crisp logos, mandalas, QR-like patterns, and bold black-and-white illustrations.",
    visual: "disc_band",
  },
  card_difftest: {
    category: "Overview",
    title: "Rainbow Diffraction Test Disc",
    desc: "Burns 12 concentric rings across the writable band, from the inside out: the byte gratings A5, 9C, 66, CE, B9, 9A, 92 and 93, then three A5/92 mixes (alternating every 1, 2 and 4 bytes), then a random reference ring. Lets you inspect brightness, color dispersion, and peak viewing angle for every grating on your exact DVD-R dye. On BD-R it burns seven bands from the inside out instead, with the byte patterns 0xAA, 779DE779DE, 0x0B72, 0x11, 0x44, 0x09 and 0x9E, and 12 dark spokes. No BD-R hologram has been confirmed.",
    rec: "Burn one test disc per new media brand/MID to pick optimal custom grating codes for Tilt-Image discs.",
    visual: "patterns",
  },
  card_grating: {
    category: "Overview",
    title: "Optical Grating Test Disc",
    desc: "A single-ring disc with Classic, Ladder and Ladder+Dark grating patches side by side, made for your viewing distance. It compares the two Grating Pattern choices of 3D Hologram on your own blanks. DVD-R only.",
    rec: "Use it to choose between Ladder and Classic. Use the calibrated preset for your spindle.",
    visual: "patterns",
  },
  card_tracktest: {
    category: "Optical Test",
    title: "Track Alignment Test",
    desc: "Shows whether each turn of the spiral track keeps its place next to the turn before it. Holograms with both left/right and up/down depth would need that; today's holograms don't. Each ring repeats one pattern along the track and moves it on by a quarter of a repeat every turn. If the turns line up, the ring shows its own colour when you tilt the disc toward or away from you. The shorter the pieces (the \"chop\"), the more exactly the turns have to line up.",
    extraHtml: `<div class="test-help"><ol>
      <li>Use a dark room and one small bright light close to your head, such as a phone flashlight.</li>
      <li>Look at ring 1 first, with an L segment at 12 o'clock. Tilt the top of the disc slowly away from you, then toward you. The colour shows a few degrees from the light's mirror image. Ring 1 works even if the turns don't line up, so if it shows no colour, the disc can't tell you anything about the other rings.</li>
      <li>Check rings 2 to 10 the same way. Short chops light up beside 12 o'clock: left of it for L, right of it for R. Turn the disc a little until the ring lights.</li>
      <li>Compare each ring with the scrambled segments next to it, where the numbers are. They show what a ring looks like when the turns don't line up.</li>
      <li>Do the same with an R segment at 12 o'clock.</li>
      <li>Ring 11 should flash when you tilt left/right. Ring 12 is plain.</li>
    </ol>
    <p><strong>Clear colour, same tilt for L and R:</strong> the turns line up at that chop length.</p>
    <p><strong>Clear colour, but at a different tilt for L and R, or changing across the ring:</strong> the turns hold together, but each one slips by a steady amount. The disc preset is slightly off for this blank, so calibrate and try again.</p>
    <p><strong>No clear colour, like the scrambled segments:</strong> the turns don't line up at that chop length. The shortest chops are fainter even on a perfect disc, so compare them with the scrambled segments and not with the long chops.</p>
    <p><strong>From longest to shortest chop:</strong> rings 4, 7, 10, 2, 8, 5, 9, 3, 6 (50, 34, 23, 15, 10, 7, 4.7, 3.2 and 2.3 µm).</p>
    <p><strong>Limit:</strong> ring 6 holds as long as the turns wander by less than about half a micrometre. Full depth in both directions may need better than that, so a good result here is needed but doesn't prove it will work.</p></div>`,
    rec: "Log the disc in Batches and write the shortest chop that still shows a clear colour in the batch's Notes. Take a photo too. Batches can't store pictures, so keep the photo yourself and put its file name in the Notes. The full key comes with the ISO in ISOs & Burn.",
  },
  tracktest_preset: {
    category: "Optical Test",
    title: "Track Alignment Test Preset",
    desc: "The preset tells HoloBurn how long each turn of the track is. If it is slightly off, every turn lands a little before or after the one next to it, and the short chops fail first.",
    rec: "Use the calibrated preset for your spindle. With a generic preset, a failed ring can mean the preset is off and not that the burner can't hold the track.",
    visual: "disc_band",
  },
  card_dirtest: {
    category: "Optical Test",
    title: "Direction Test",
    desc: "Shows whether a burned disc can change with both left/right and up/down head movement. One small lamp sits straight above the hole. Below the hole are nine digits, one for each of nine head positions. Above the hole is a cross that floats in front of a square frame.",
    extraHtml: `<div class="test-help"><ol>
      <li>Dark room. Lay the disc flat on a table, label side down, with the small 1 nearest you.</li>
      <li>Fix your phone torch 30 cm straight above the hole, facing down, on a stack of books or a stand, and do not hold it: moving the lamp 1 cm looks like moving your head 1.7 cm. Keep the rest of the phone out of the way.</li>
      <li>Look with one eye from about 50 cm above the disc, and move only your head. Mark the head positions on paper first.</li>
      <li>Check the lamp first. Look from right above the hole: a thin ring near the rim glows in one colour. If it does not, the lamp is not straight above the hole, and the rest says nothing.</li>
      <li>Now the digits. They are placed like the keys 1 to 9. Left, middle and right mean your head 2.8 cm left of the hole, above it, or 2.8 cm right. The three rows mean your head right above the hole, 3.5 cm toward you, or 7 cm toward you. Move slowly: sweep left and right at each of the three distances, and write down the digits you see. The nine-digit rows need one colour: a green LED, green cellophane over the torch or a phone screen showing solid green. In white light only the left/right columns separate.</li>
      <li>At the right of the hole are three more digits, 1 to 3, for your head right above the hole, 3.5 cm and 7 cm toward you. They tell the three distances apart even in white light.</li>
      <li>Turn the disc half a turn, so the small 2 is nearest you, and keep the lamp where it is. A cross floats in front of a square frame. It sits in the middle of the frame from digit 5's head position, and moves off centre, the opposite way to your head, from the others. It is dimmer than the digits.</li>
    </ol>
    <p><strong>Different digits for left/right and for the three distances:</strong> the disc changes in both directions.</p>
    <p><strong>Only one column or only one row changes:</strong> it changes in one direction only.</p>
    <p><strong>The colour changes as you move, or a digit shows faintly again in another colour:</strong> that is normal.</p>
    <p><strong>Ring lit but no digits:</strong> the turns of the track don't line up well enough. Take a photo.</p></div>`,
    rec: "Log the disc in Batches and write which digits you saw in the batch's Notes. The full key comes with the ISO in ISOs & Burn.",
  },
  dirtest_preset: {
    category: "Optical Test",
    title: "Direction Test Preset",
    desc: "The preset tells HoloBurn how long each turn of the track is, so it can put every mark in the right place. If it is slightly off, the digits are fainter or in the wrong place.",
    rec: "Use the calibrated preset for your spindle.",
    visual: "disc_band",
  },
  test_quick_presets: {
    category: "Optical Test",
    title: "Grating Test Disc Distance Presets",
    desc: "One-click starting points for the Optical Grating Test Disc. Each preset sets the viewing distance (25, 40 or 60 cm) and fills in a project name if you have not typed one; the Classic, Ladder and Ladder+Dark patterns are always generated side by side. A shorter distance means steeper light angles for handheld close-ups, a longer one tests how the patterns hold up at arm's length.",
    rec: "Start with Classic vs Ladder (40 cm). Use Close-Up Macro if you mostly inspect discs in your hand, Gallery Distance for wall or shelf display.",
    visual: "distance",
  },
  card_zoetrope: {
    category: "Overview",
    title: "Zoetrope",
    desc: "Arranges 6–120 sequential animation frames radially around the disc band (DVD-R, BD-R or CD-R). Spin the disc under a bare LED, smartphone camera shutter (30/60 fps), or strobe light to watch the etched silhouette animate continuously.",
    rec: "Use 12–16 high-contrast silhouette frames (like the built-in Stop-Motion Runner) for crisp motion.",
    visual: "zoetrope_ring",
  },
  card_mixtape: {
    category: "Overview",
    title: "Mixtape",
    desc: "Splices a standards-compliant ISO-9660 + Joliet (Unicode) filesystem into the same DVD-R ISO as your hologram. Computers and media players mount the disc normally and read /Audio, /Video, /Images, /3D, and /Extras, while all untouched sectors remain pure laser-etched diffraction gratings.",
    rec: "Use Outer Rim placement for the narrowest data ring (2.4× narrower radial width per MB than Inner Hub).",
    visual: "disc_band",
  },
  mixtape_label: {
    category: "Mixtape",
    title: "Disc Volume Label",
    desc: "The name shown in Windows Explorer, macOS Finder, and Linux file managers when you insert the burned disc. Joliet preserves mixed case and spaces (up to 16 UCS-2 characters); ISO-9660 uses an uppercase fallback.",
    rec: "Keep it short and memorable, e.g. SUMMER_MIXTAPE or PORTFOLIO_2026.",
  },
  mixtape_zone: {
    category: "Mixtape",
    title: "Outer Rim vs. Inner Hub Data Ring",
    desc: "Mixtape data overwrites hologram sectors, so the hologram has to stay clear of the data ring: its footprint (Width, Large, Move X/Y) must not reach into the ring. Several copies are fine, because each one reaches as far as the first. The Mixtape toggle on the Hologram form switches off and explains why while this is violated. DVD-R stores data at constant linear density, so the outer circumference at 58 mm holds 2.4× more bytes per millimeter of radius than the inner hub at 24 mm. Outer Rim puts the tiny metadata header (<0.002 mm) at the hub and places all file data in a thin outer ring; Inner Hub packs everything contiguously from 24 mm outward. Both Rings splits whole files between the two (a file is never cut in two) and leaves the hologram the space between them; CDs take one ring only. A ring limit is the most MB of your files that ring may take: if they do not fit, HoloBurn says so and leaves nothing out.",
    rec: "Outer Rim (Recommended) for 3D holograms and centered art; Inner Hub if your hologram or Zoetrope relies on the very outer rim.",
    visual: "mixtape_ring",
  },
  grating_pair: {
    category: "Stereo Optics",
    title: "L/R Grating Pair",
    desc: "Forces the left-eye / right-eye grating patterns used for a 2-view hologram instead of deriving them from the viewing distance. The five choices match the five L/R test tiles burned at 6 o'clock (Tile 1 to Tile 5). It only takes effect with exactly 2 views; with 3+ views the builder picks evenly spaced patterns automatically and ignores this setting.",
    rec: "The best tile depends on the disc dye/burner and your light setup, not the image, so it's stored per disc preset. Burn a test disc, pick the cleanest tile here and click \"Save as preset default\": every later 2-view build on that preset uses it automatically. Pick another tile to override it for one build, or \"Auto (ignore preset default)\" to let the builder choose from viewing distance.",
    visual: "lr_tiles",
  },
  ai_byok_generate: {
    category: "AI Generate",
    title: "BYOK Generative AI",
    desc: "Optional Bring-Your-Own-Key generation of high-contrast Holo Art (with an automatic Depth Anything V2 depth map) or 3D GLB meshes, imported straight into the Asset Library. Supports OpenAI, Gemini, Replicate, Meshy, or a local ComfyUI / A1111 / TripoSR endpoint. Keys are stored only on your local server and requests go directly to the provider you choose.",
    rec: "Enable it in Settings, press Test AI Config, then use Asset Library → Import → AI Generate. Prompts with a single bold subject and dark background work best for holograms.",
  },
  gaussian_splat: {
    category: "3D Model",
    title: "Gaussian Splat Render Mode",
    desc: "Shown for 3D Gaussian Splat sources (.ply / .splat). Multi-Angle Splat Frames renders each view with back-to-front alpha splatting for true 3D parallax. Center View + Splat Depth Map renders one center view plus a depth map and builds a relief hologram, which is faster and smoother but flatter.",
    rec: "Use Multi-Angle Splat Frames for the best parallax; switch to the depth relief mode if the splat is noisy or very large.",
  },
  lr_test_tile: {
    category: "Calibration Tiles",
    title: "Add L/R Alignment Test Tile (How to Check)",
    desc: "Opt-in diagnostic tiles etched at 6 o'clock (5 mini squares) showing L & R letters encoded with five different grating pairs. In a dark room with one bare flashlight ~20° to your left, flip the disc upside down, close ONE eye at a time, and tilt slightly — the tile where Left eye shows only L and Right eye shows only R is the cleanest pair for your spindle.",
    extraHtml: `<div class="grating-chips" aria-label="Tile grating pairs">
      <span class="grating-chip"><strong>Tile 1</strong> <code>B9 / 92</code></span>
      <span class="grating-chip"><strong>Tile 2</strong> <code>66 / B9</code></span>
      <span class="grating-chip highlight"><strong>Tile 3</strong> <code>A5 / 66</code></span>
      <span class="grating-chip"><strong>Tile 4</strong> <code>CE / 9A</code></span>
      <span class="grating-chip"><strong>Tile 5</strong> <code>66 / 92</code></span>
    </div>`,
    rec: "Leave unchecked for clean final showcase discs; enable on calibration/test burns to verify eye separation. Next step: pick the winning tile under L/R Grating Pair and rebuild (2 views only). Note it in your spindle batch notes so future discs from the same spindle reuse it.",
    visual: "lr_tiles",
  },
  texture_file: {
    title: "Texture Image (Optional)",
    category: "3D Model",
    desc: "Attach a PNG/JPG texture to an .obj or .stl model (or override a .glb/.fbx texture). Updates the Live Preview and renders shaded multi-angle frames on ISO build.",
    rec: "Use embedded textures in .glb/.fbx or attach a diffuse PNG here.",
    visual: "depth_map",
  },
  render_textured: {
    title: "Render Textured Multi-Angle Frames",
    category: "3D Model",
    desc: "Renders 2–7 shaded, textured views in Python and passes them to HoloStudio3D as Multi-Angle Frames so eyes, hair, and surface shading appear on the disc (auto-enabled for .fbx and external textures).",
    rec: "Enable for textured anime/character .glb or .fbx models.",
    visual: "angles_fan",
  },
  project_name: {
    category: "General",
    title: "Project Name",
    desc: "Sets the output folder and ISO filename (automatically sanitized into a safe slug like my-holo.iso). Also shown in the ISOs & Burn list and job history.",
    rec: "Use short descriptive names like anime-bust-v2 or crystal-40cm.",
  },
  tilt_width: {
    category: "Disc Layout",
    title: "Width (mm)",
    desc: "Width of the picture on the disc, 15-240 mm. The writable ring spans radius 24 to 58 mm (BD-R too); anything outside it is not etched.",
    rec: "116 mm covers the whole disc.",
    visual: "disc_band",
  },
  tilt_coverage: {
    category: "Disc Layout",
    title: "Coverage Preset",
    desc: "Sets Width and Move X/Y: Small 30, Medium 50, Large 65, Upper 110, Full Disc 116 mm (centred on the disc).",
    rec: "Full Disc for most Tilt-Image art.",
    visual: "disc_band",
  },
  art2d_layout: {
    category: "Disc Layout",
    title: "2D Art Layout",
    desc: "Size is the picture's longest side. Move X and Move Y are measured from the disc centre, unlike on 3D Hologram and Tilt, where they start at 12 o'clock, 41 mm out. Only the 24-58 mm ring is etched.",
    rec: "Fit to Ring shows the whole picture between the hub and the rim.",
    visual: "disc_band",
  },
  art2d_shades: {
    category: "Disc Layout",
    title: "Grey Shades",
    desc: "Writes greys as patterns of fine dots. Off, the picture is black and white. BD-R always has grey shades.",
    rec: "Turn on for photos. On a DVD this is experimental.",
    visual: "disc_band",
  },
  disc_preset: {
    category: "Geometry",
    title: "Disc Geometry Preset",
    desc: "Maps millimetres on the disc onto sectors using the track pitch of your blank (DVD-R, BD-R or CD-R).",
    rec: "Use the preset calibrated for your spindle, or a standard one for your kind of disc.",
    visual: "cal_spiral",
  },
  model_file: {
    category: "3D Model",
    title: "Upload 3D Model or Sketchfab .zip",
    desc: "Loads a 3D mesh (.obj, .stl, .glb, .gltf, .fbx, .ply, .off) or a full Sketchfab .zip archive (auto-extracting the mesh + textures). Textured models keep their shading in both Live Preview and HoloStudio3D render.",
    rec: "Upload Sketchfab .zip archives directly, or use binary .glb / clean .obj meshes.",
  },
  lib_import_file: {
    category: "Asset Library",
    title: "Import Asset to Library",
    desc: "Imports a 3D model, Sketchfab .zip archive, 2D image, or GIF/MP4 animation into persistent storage (/data/library) with an auto-rendered thumbnail.",
    rec: "Use Sketchfab .zip downloads or .glb files so textures stay bundled with the asset.",
  },
  lib_name: {
    category: "Asset Library",
    title: "Asset Display Name",
    desc: "Friendly name shown in the Asset Library grid and used as the default Project Name when loading the asset into a generator tab.",
    rec: "Leave blank to use the uploaded filename automatically.",
  },
  lib_profiles: {
    category: "Asset Library",
    title: "Saved Generation Profiles",
    desc: "Stores a complete snapshot of your 3D Hologram parameters (yaw, pitch, zoom, views, turn step, grating style, disc preset, etc.) per model.",
    rec: "Dial in your angles in 3D Hologram, then click Save 3D Hologram Settings on the asset so you can re-burn or tweak later in one click.",
  },
  sketchfab_userscript: {
    category: "Asset Library",
    title: "Sketchfab Importer Userscript",
    desc: "A tiny browser userscript (for Tampermonkey, Violentmonkey, or Greasemonkey) that adds an 'Import to HoloBurn' button directly onto downloadable Sketchfab 3D model pages. Clicking it sends the model archive, textures, title, author credit, and source URL straight into your HoloBurn Asset Library without manual downloading or zipping. If HoloBurn has a site password, the script asks once for a Script (REST) key with Full access. Change it later with Set HoloBurn Key in the userscript menu.",
    rec: "Install Tampermonkey or Violentmonkey in your browser, then click 'Install Userscript' here or in Settings. Once installed, reload HoloBurn and it will automatically show 'Userscript Installed'.",
  },
  sample_model: {
    category: "3D Model",
    title: "Built-in Sample Model",
    desc: "Pick a pre-installed 3D test mesh from /opt/samples so you can test the live interactive preview and ISO generation without uploading your own file.",
    rec: "Selecting a sample clears any uploaded file; uploading a file clears the sample.",
  },
  views: {
    category: "3D Optics",
    title: "Views (2–7)",
    desc: "Number of horizontal camera angles encoded onto the disc. More views make head parallax smoother across a wider sweep, while fewer views (2–3) pack more photons per eye for brighter contrast. A BD-R takes at most 3 views, and several views on BD-R are untested on a real disc.",
    rec: "Recommended: 3 views for bright crisp 3D, or 5–7 for smooth wide-angle wiggle.",
    visual: "angles_fan",
  },
  turn: {
    category: "3D Optics",
    title: "Turn Step (°)",
    desc: "Angular separation (in degrees) between adjacent encoded camera views. Larger values exaggerate 3D pop/parallax; smaller values look subtle and natural.",
    rec: "Recommended: 5°–7° (default 6°). Keep lower (3°–5°) when using 5–7 views.",
    visual: "angles_fan",
  },
  yaw: {
    category: "3D Pose",
    title: "Yaw (°)",
    desc: "Rotates the 3D model horizontally around the vertical Y axis before rendering the stereo fan. You can also drag horizontally on the Live Preview canvas.",
    rec: "0° faces straight forward. Try ±25° for a 3/4 hero portrait angle.",
    visual: "angles_fan",
  },
  pitch: {
    category: "3D Pose",
    title: "Pitch (°)",
    desc: "Tilts the 3D model up or down around the X axis (-85° to +85°). Drag vertically on the Live Preview canvas to adjust interactively.",
    rec: "0° is level; -10° to +15° often shows depth planes better on flat discs.",
    visual: "angles_fan",
  },
  zoom: {
    category: "3D Pose",
    title: "Zoom (×)",
    desc: "Scales the 3D object inside its holographic box (0.2× to 3.0×). Scroll with your mouse wheel over the Live Preview view-angles canvas to adjust.",
    rec: "1.0× always fits the whole model. Above that, whatever leaves the dashed frame is cut off on the disc: use it to crop tighter on faces.",
    visual: "zoom_scale",
  },
  depth_image: {
    category: "Picture + Depth",
    title: "Color / Grayscale Picture",
    desc: "The source 2D photo or artwork that will be extruded into multi-view 3D parallax using your matching grayscale depth map.",
    rec: "Use high-contrast artwork or portraits with clean edge separation from background.",
    visual: "depth_map",
  },
  depth_map: {
    category: "Picture + Depth",
    title: "Depth Map (white = near)",
    desc: "A grayscale image matching your picture's dimensions where pixel brightness represents distance to the camera (white = closest, black = farthest).",
    rec: "Works great with AI depth estimators (Depth Anything / MiDaS). Blur sharp artifacts slightly to avoid tearing.",
    visual: "depth_map",
  },
  strength: {
    category: "Picture + Depth",
    title: "3D Strength (%)",
    desc: "Controls maximum horizontal pixel shift between the nearest and farthest depth planes (0.5% to 12% of image width).",
    rec: "Recommended: 2.5%–4.5%. Values above 6% can cause edge stretching on sharp foreground objects.",
    visual: "depth_map",
  },
  focus: {
    category: "Picture + Depth",
    title: "Focus Depth (0–1)",
    desc: "Selects which depth plane remains stationary at zero parallax (0 = background locked, 0.5 = mid-plane locked, 1 = foreground locked).",
    rec: "0.5 keeps the main subject centered on the disc surface so foreground pops forward and background recedes.",
    visual: "focus_plane",
  },
  invert_depth: {
    category: "Picture + Depth",
    title: "Depth Map Black = Near",
    desc: "Reverses depth polarity when your depth map encodes close objects as dark/black rather than bright/white.",
    rec: "Leave unchecked for standard white=near maps; enable if the 3D depth looks inside-out.",
    visual: "invert_depth_map",
  },
  holo_frames: {
    category: "Multi-Angle",
    title: "Multi-Angle Frames (2–7)",
    desc: "Upload 2 to 7 pre-rendered perspectives of a scene. Files are sorted alphabetically by filename from leftmost camera angle to rightmost.",
    rec: "Name files frame_01.png, frame_02.png, … with consistent framing and lighting.",
    visual: "angles_fan",
  },
  sbs_file: {
    category: "Stereo SBS",
    title: "Side-by-Side Stereo Image",
    desc: "A single image containing both Left and Right eye perspectives side by side (left half + right half).",
    rec: "Standard parallel SBS has the left eye on the left half.",
    visual: "sbs_layout",
  },
  squeezed: {
    category: "Stereo SBS",
    title: "Half-Width Squeezed SBS",
    desc: "Enable when each half of your Side-by-Side stereo image is horizontally compressed to 50% width (common in 3D TV/VR exports).",
    rec: "Uncheck for full-aspect SBS; check if objects look horizontally squished.",
    visual: "sbs_squeezed",
  },
  cross_eyed: {
    category: "Stereo SBS",
    title: "Cross-Eyed (Right on Left)",
    desc: "Enable if your SBS image places the Right eye view on the left half and Left eye view on the right half.",
    rec: "Leave unchecked for standard parallel stereo pairs.",
    visual: "sbs_cross",
  },
  left_right_files: {
    category: "Stereo Pair",
    title: "Left + Right Eye Images",
    desc: "Upload two separate images for a 2-view stereoscopic hologram: one for the Left eye and one for the Right eye.",
    rec: "Ensure both images share identical resolution and vertical alignment.",
    visual: "lr_files",
  },
  patterns: {
    category: "Grating Optics",
    title: "Grating Pattern (Ladder vs Classic)",
    desc: "Ladder encodes multi-byte spiral gratings that steer narrow, well-separated beams to each eye. Classic uses single-byte textures that diffract brighter light but over wider, overlapping lobes.",
    rec: "Recommended: Ladder for sharp 3D depth separation; Classic for high-brightness silhouettes.",
    visual: "patterns",
  },
  off_mode: {
    category: "Grating Optics",
    title: "Background ('Off' Areas)",
    desc: "Determines what grating fills dark/empty pixels outside your subject. Darkest minimizes diffraction scatter for maximum contrast; Fixed steers background light away at a steep angle. DVD only: a BD-R always uses the dark field you pick in its options.",
    rec: "Recommended: Darkest for cleanest contrast in a dark room with a point light.",
    visual: "off_mode",
  },
  detail: {
    category: "Grating Optics",
    title: "Dither Detail (mm)",
    desc: "Spatial pitch of the halftone grating cells etched onto the disc. Finer 0.05 mm cells preserve tiny details and smooth gradients; coarser 0.20 mm cells build faster and diffract uniformly.",
    rec: "Recommended: 0.05 mm (Fine) for 3D models & portraits.",
    visual: "detail",
  },
  distance: {
    category: "Grating Optics",
    title: "Viewing Distance (cm)",
    desc: "Expected eye-to-disc distance used to calculate angular convergence across the disc surface so left/right rays focus accurately at your eyes.",
    rec: "Recommended: 35–45 cm (arm's length handheld viewing).",
    visual: "distance",
  },
  width: {
    category: "Disc Layout",
    title: "Artwork Width (mm)",
    desc: "Physical width of the hologram box on the 120 mm DVD-R. The writable ring spans radius 24 mm to 58 mm (a 34 mm tall band centered at 41 mm).",
    rec: "For 3D holograms, 20–26 mm fits cleanly at 12 o'clock, and the default 26 mm leaves room for Mixtape data. A wide photo can go bigger with Custom, for example 50 mm wide: the size sets the picture's width. 65–116 mm spans across the center hub.",
    visual: "disc_band",
  },
  copies: {
    category: "Disc Layout",
    title: "Copies Around Disc (1–8)",
    desc: "Places multiple identical copies evenly spaced around the disc ring (e.g., 2 copies at 12 and 6 o'clock, or up to 8 small thumbnails). Automatically capped to avoid overlap.",
    rec: "1 copy for large showcase pieces, or 2 copies for balanced top/bottom viewing.",
    visual: "symmetry",
  },
  seam_feather: {
    category: "Disc Layout",
    title: "Seam Feather (mm)",
    desc: "With 2 or more copies, each copy owns its own slice of the disc, so a picture that runs past its slice is cut at the seam. Seam Feather blends neighbouring copies across a band this wide instead. On the burned disc the blend is dithered: each tiny cell shows one copy or the other, with the odds sliding across the band, rather than a true see-through mix.",
    rec: "0 mm for a hard cut. 4–8 mm hides the seam for large 2× pictures; wider bands soften more of each picture's edge.",
    visual: "symmetry",
  },
  tilt_rotate: {
    category: "Disc Layout",
    title: "Rotate (°)",
    desc: "Turns the tilt pictures clockwise about their centre before they are placed on the disc. In the preview: drag to move, scroll to zoom (Width, up to 240 mm to crop in past the disc edge), Shift+scroll to rotate in 5° steps.",
    rec: "0° unless the art needs straightening or a diagonal composition.",
    visual: "disc_band",
  },
  still_plane: {
    category: "Disc Layout",
    title: "On the Disc Surface",
    desc: "Picks the part of the model that stays put as you tilt the disc. Middle: the model sits half in front of the surface and half behind it. Front: the nearest part stays on the surface and the rest recedes behind it, which keeps a face or a logo sharp.",
  },
  vertical_parallax: {
    category: "Disc Layout",
    title: "Vertical Parallax",
    desc: "Horizontal (the default) changes the view when you tilt the disc left or right. Vertical changes it when you tilt the disc toward or away from you. A DVD can do this because its tracks are circles: at 12 o'clock they run left to right, but turn the disc a quarter turn and the same spot sits at 3 o'clock, where they run top to bottom. HoloBurn writes the picture on its side, so it is upright once the disc is turned.",
    extraHtml: `<ul class="help-list">
      <li><strong>How to look:</strong> turn the disc a quarter turn clockwise so the picture is upright, put the lamp above it, then tilt the disc slowly toward and away from you. View 1 shows with the top edge tilted away. With Swap L/R Eyes on, put the lamp below.</li>
      <li><strong>3D models and splats:</strong> the views step up and down (Turn Step works around your Pitch). Both eyes see the same view, so there is no left/right stereo.</li>
      <li><strong>Placement:</strong> Width, Move X and Move Y are as you see them on the turned disc. On the 3D Hologram tab 0, 0 is at 3 o'clock.</li>
      <li><strong>Tilt pictures:</strong> they switch best left and right of the centre hole. Near the top and bottom of the turned disc they still change with a left/right tilt.</li>
      <li><strong>Not available</strong> on BD-R, the test-patch disc, 2D Art or Zoetrope.</li>
    </ul>`,
    rec: "Use Horizontal for 3D depth. Use Vertical for pictures that should change as you tip the disc, such as a blind opening or an object seen from below and above.",
  },
  move_x: {
    category: "Disc Layout",
    title: "Move X (mm)",
    desc: "Horizontal offset in millimeters from the default 12 o'clock center (-40 mm left to +40 mm right).",
    rec: "Leave at 0 mm for centered placement.",
    visual: "disc_band",
  },
  move_y: {
    category: "Disc Layout",
    title: "Move Y (mm)",
    desc: "Vertical offset in millimeters from the 41 mm 12 o'clock position. Negative values shift inward toward the center hub (needed for Upper/Full disc sizes).",
    rec: "0 mm for Small/Medium; -30 mm to -41 mm centers Large/Full disc artwork over the spindle hole.",
    visual: "disc_band",
  },
  coverage: {
    category: "Disc Layout",
    title: "Coverage Preset",
    desc: "Quickly sets Width, Move X/Y, and Large clipping mode to place artwork either cleanly inside the 12 o'clock band or spanning the full 120 mm disc.",
    rec: "Medium (26 mm @ 12 o'clock) for 3D holograms; Full Disc (116 mm) for Tilt-Image art. Wide photos can go bigger with Custom, for example 50 mm wide. Whole Disc (experimental) centres a 3D hologram on the disc centre so it covers the whole ring, up to 116 × 116 mm: one copy, no test tile, and the views fade toward 3 and 9 o'clock, where the tracks run up and down. It fills a Mixtape ring unless you make it smaller.",
    visual: "disc_band",
  },
  symmetry: {
    category: "Disc Layout",
    title: "Symmetry / Repeat",
    desc: "Quick macro for Copies Around Disc and bottom-copy orientation. Syncs bidirectionally with Copies and 'Keep bottom copy upright'.",
    rec: "Single (1 copy) maximizes clean space and leaves 6 o'clock open for L/R test tiles.",
    visual: "symmetry",
  },
  mirror_copies: {
    category: "Disc Layout",
    title: "Mirror Every Second Copy",
    desc: "With 2, 4, 6 or 8 copies, every second one is a mirror image, so with 2 copies the disc is symmetrical from top to bottom. A mirrored copy also shows its views in the reverse order, so its depth stays the right way out.",
    rec: "Off for text and logos, which read backwards when mirrored. Needs an even number of copies.",
    visual: "symmetry",
  },
  upright_bottom: {
    category: "Disc Layout",
    title: "Keep Bottom Copy Upright (2 Copies)",
    desc: "When placing 2 copies (at 12 and 6 o'clock), keeps the bottom copy right-side up instead of rotating it 180° around the ring.",
    rec: "Check if you want to flip the disc upside down without looking at an inverted subject.",
    visual: "symmetry",
  },
  swap: {
    category: "Stereo Optics",
    title: "Swap L/R Eyes",
    desc: "Reverses the horizontal parallax order of views. Useful if depth looks inverted (background popping forward) for your light-source angle or viewing direction.",
    rec: "Leave unchecked unless your L/R test tiles or 3D scene appear pseudoscopic (inside-out). If tiles show R where L should be, swap here instead of changing the grating pair.",
    visual: "swap_eyes",
  },
  tilt_sample: {
    category: "Tilt-Image",
    title: "Built-in Tilt Sample Set",
    desc: "Loads a ready-made 4-angle geometric test sequence into Images 1–4 and updates the live Tilt Preview immediately.",
    rec: "Great for verifying disc tilt alignment and threshold contrast before burning custom photos.",
    visual: "tilt_angles",
  },
  tilt_images: {
    category: "Tilt-Image",
    title: "Tilt Images (1–4 Angles)",
    desc: "Upload 1 to 4 grayscale/color images. Each image is mapped to a distinct diffraction grating angle so tilting the disc under one point light reveals each picture in sequence. A BD-R takes at most 3 images, and more than one is untested on a real disc.",
    rec: "Bold silhouettes, logos, or high-contrast line art separate most cleanly across 3–4 angles.",
    visual: "tilt_angles",
  },
  tilt_gratings: {
    category: "Tilt-Image",
    title: "Override Gratings (Optional)",
    desc: "Comma-separated hex byte grating codes (e.g. 92,B9,66,A5) to manually assign specific diffraction angles discovered from a Rainbow Diffraction Test Disc.",
    rec: "Leave blank to use HoloStudio3D's optimal default grating spacing.",
  },
  threshold: {
    category: "Image Processing",
    title: "Shading Mode (Dither / Threshold 0–1)",
    desc: "Binarizes pixels above this brightness (0–1) into full-on grating vs. dark background. Choose Dither (no threshold) to use Floyd-Steinberg dithering to approximate smooth shading.",
    rec: "Try 0.45–0.55 for crisp black-and-white silhouettes/animations; leave empty for photos.",
    visual: "dither_threshold",
  },
  art2d_image: {
    category: "2D Disc Art",
    title: "Source Image (DiscImageStudio)",
    desc: "High-contrast 2D artwork solved directly onto the disc sectors (DVD-R, BD-R or CD-R) by DiscImageStudio. Appears as a crisp reflective etching under direct light. Drag it on the preview to move it, scroll to resize it, or use Layout to rotate and repeat it.",
    rec: "High-contrast black-and-white graphics or bold typography give the sharpest 2D etching.",
  },
  art2d_sample: {
    category: "2D Disc Art",
    title: "Built-in 2D Art Sample",
    desc: "Select a pre-generated optical mandala, spiral, or sample graphic without uploading a file.",
    rec: "Diffraction Mandala and Optical Spiral show radial sector precision clearly.",
  },
  difftest: {
    category: "Optical Test",
    title: "Test Disc Preset",
    desc: "The disc preset sets the writable band, track pitch and burn geometry the Rainbow Diffraction Test Disc is generated for. Pick the preset that matches the blank you will burn.",
    rec: "Use the calibrated preset for your spindle so the 12 rings land where your drive actually writes them.",
    visual: "disc_band",
  },
  zoe_sample: {
    category: "Zoetrope",
    title: "Built-in Sample Animation",
    desc: "Pick an animated test sequence (Spinning Starburst or Harmonic Wave Rings) and preview the radial frame ring immediately.",
    rec: "Click Spin Preview after loading to check animation speed and frame direction.",
    visual: "zoetrope_ring",
  },
  zoe_media: {
    category: "Zoetrope",
    title: "Video or Animated GIF",
    desc: "Extracts evenly spaced frames from an .mp4, .webm, .mov, or .gif file and wraps them radially around the writable ring.",
    rec: "Short 1–4 second loops with high-contrast silhouettes work best.",
    visual: "zoetrope_ring",
  },
  zoe_frames: {
    category: "Zoetrope",
    title: "Frames Around Ring (6–120) / Frame Batch",
    desc: "Controls how many frames are placed around the disc circumference. More frames give smoother motion but smaller per-frame size.",
    rec: "Recommended: 12–24 frames for readable detail; 36 frames for simple geometric loops. Above 36 is experimental: a square frame is 4.5 mm tall at 64 and 2.4 mm at 120.",
    visual: "zoetrope_ring",
  },
  zoe_engine: {
    category: "Zoetrope",
    title: "Zoetrope Disc Engine",
    desc: "Tilt-Image encodes the radial frame ring using high-contrast diffraction gratings (brightest at tilt). 2D Disc Art uses DiscImageStudio's sector solver.",
    rec: "Tilt-Image is brightest and fastest; 2D Disc Art is ideal for high-detail monochrome loops.",
  },
  zoe_invert: {
    category: "Zoetrope",
    title: "Invert B&W",
    desc: "Swaps black and white tones before thresholding and placing frames on the ring, useful when your source video has a bright white background and dark foreground.",
    rec: "Enable for black-on-white line art so only the foreground figure diffracts light.",
  },
  cal_burn_speed: {
    category: "Calibration",
    title: "Calibration Burn Speed",
    desc: "Write speed used when burning random.iso onto your sacrificial calibration disc. Slower speeds reduce jitter and improve pit geometry accuracy.",
    rec: "Recommended: 2x for sharpest pits and lowest read jitter.",
  },
  cal_timing_speed: {
    category: "Calibration",
    title: "Timing Read Speed",
    desc: "Optional read speed passed to disc-probe when verifying CAV rotation stability on your calibration disc.",
    rec: "Leave blank (drive default) or enter 4x.",
  },
  cal_geo_speed: {
    category: "Calibration",
    title: "Geometry Read Speed",
    desc: "Optional read speed for measuring the 22 spiral ladder levels across the disc (~5 min).",
    rec: "Leave blank (default 4x) for consistent drive timing.",
    visual: "cal_spiral",
  },
  cal_preset_name: {
    category: "Calibration",
    title: "Calibrated Preset Name",
    desc: "Name of the custom geometry JSON preset installed into HoloStudio3D after Step 5 completes.",
    rec: "Name the disc it was measured on: brand, disc type and batch. Left blank it is saved as calibrated-dvdr.",
  },
  cal_sectors: {
    category: "Calibration",
    title: "Blank Sectors (Optional)",
    desc: "Exact writable sector count of a blank disc from your spindle (auto-filled when you insert a blank disc and click Refresh). Ensures accurate outer-radius calculation.",
    rec: "Usually 2298496 for a standard DVD-R and 359846 for an 80 minute CD-R. Click Refresh with a blank disc inserted to auto-populate.",
  },
  cal_quadratic: {
    category: "Calibration",
    title: "Quadratic Pitch Correction",
    desc: "Fits a second-order polynomial to the spiral track pitch across inner-to-outer radii instead of assuming constant linear pitch.",
    rec: "Try enabling if outer-ring rings drift slightly out of alignment on large full-disc art.",
    visual: "cal_spiral",
  },
  burn_engine: {
    category: "Burning",
    title: "Burner Engine",
    desc: "The program that writes the disc. Automatic uses growisofs for DVD and BD-RE, and xorriso for BD-R and CD. A CD with music tracks is burned with cdrdao.",
    rec: "Leave it on Automatic. Pick the other program only when a burn keeps failing on your drive.",
  },
  burn_speed: {
    category: "Burning",
    title: "Write Speed",
    desc: "Controls optical drive laser write speed (2x–8x on DVD and BD-R; on CD the speeds your drive offers). Hologram discs depend on precise micron-level pit alignment, so slower speeds yield noticeably sharper diffraction.",
    rec: "Recommended: 2x for all hologram and tilt-art burns.",
  },
  burn_dummy: {
    category: "Burning",
    title: "Test burn (laser off)",
    desc: "Mock drive only. Runs the full burn pipeline with the laser turned off (via xorriso -dummy), so you can check drive timing and ISO size without using up a blank disc. Assistants can start test burns without approval.",
  },
  burn_eject: {
    category: "Burning",
    title: "Eject When Finished",
    desc: "Automatically opens the optical drive tray once a burn finishes successfully. The tray stays closed after a failed or cancelled burn and after a calibration burn, which reads the disc next. The Drive Setup card on the Drive & Calibrate page (Test eject, then Test close) checks once whether your drive can open and close its tray by command. Until Test close works, an assistant needs your approval to eject; the tray never moves while a burn or another drive job runs.",
    rec: "Recommended: enabled so you know immediately when a disc is safe to inspect. An assistant or script can override it for a single burn.",
  },
  disc_id: {
    category: "Burning",
    title: "Disc ID and Linking",
    desc: "Every DVD and CD image carries a tiny ID in its last 16 sectors, a short arc of the outermost track (about 80 mm long, roughly a quarter turn, not part of the picture). The ISO ID is set when the image is built and the disc serial when it is burned, so each disc has its own. Put a used disc in the drive and the Optical Drive card says which image it is, when it was burned and the outcome. The Disc Log links a burn to its ISO, project and asset, and HoloBurn saves an automatic project (marked auto) after each build so there is always one to link to. Renaming or editing an auto project makes it yours. Burning an image again shows a Burned before warning, and a disc that already has an ID is refused. A Mixtape also puts the ISO ID in the volume label (HB-xxxxxxxx), after your name. Windows and macOS show only the first 16 characters of the label, so your name stays and the ID is usually cut off there.",
    rec: "Discs burned before disc IDs and BD-R discs have none. Every DVD and CD builder keeps the last 16 sectors free, so a new image always has room for the ID.",
    extraHtml: `<h4>Why a build was refused</h4><p>A DVD build fails when the last 16 sectors of the finished image hold picture data, because without the ID the disc could not be recognised later. The job log says "The picture reaches the rim of the disc, so there is no room for the disc ID". The image is not kept.</p><ul><li>Make the picture a little smaller (a smaller width, or Large off).</li><li>Use a measured disc preset: its geometry is known, so the builders can keep the strip free. A preset HoloBurn cannot read the geometry of (for example one made by another tool in its own preset file) cannot keep it free.</li><li>BD-R images and calibration discs carry no ID and are not affected.</li></ul>`,
  },
  batch_select: {
    category: "Spindle Tracker",
    title: "Select Active Batch",
    desc: "Switches the active spindle tracked across the top header pill, disc burn logs, and batch-scoped presets.",
    rec: "Create a separate batch for each physical spindle box so geometry presets stay matched. Archive an empty one with Edit, Archive Batch.",
  },
  batch_id: {
    category: "Spindle Tracker",
    title: "Box ID",
    desc: "Short memorable identifier (e.g. PRISM-4) to write with a marker on your physical spindle cake box so you always match the right geometry preset.",
    rec: "Leave blank to auto-generate a clean uppercase code.",
  },
  batch_name: {
    category: "Spindle Tracker",
    title: "Batch Name",
    desc: "Human-friendly label describing disc brand, dye, and Media ID (e.g. Verbatim AZO DVD-R MCC 03RG20).",
    rec: "Include the disc dye and MID shown on the Optical Drive card in Drive & Calibrate.",
  },
  batch_total: {
    category: "Spindle Tracker",
    title: "Total in Spindle",
    desc: "Starting capacity of the spindle pack (e.g. 25, 50, or 100 discs) used to calculate remaining blanks.",
    rec: "Set to the pack size when opening a new spindle.",
  },
  batch_counts: {
    category: "Spindle Tracker",
    title: "Burned Good / Other Discs",
    desc: "Manual override counters for good discs and for other used discs (void, bad, calibration), if you burned discs outside the studio UI.",
    rec: "Normally updated automatically via burn completion or the Quick Log buttons.",
  },
  batch_in_drive: {
    category: "Spindle Tracker",
    title: "Blank Disc Loaded in Drive",
    desc: "Tracks whether 1 blank disc from the spindle is currently sitting inside the drive rather than on the spindle stack.",
    rec: "Toggled automatically or manually to keep the in spindle and blanks left counts accurate.",
  },
  batch_media: {
    category: "Spindle Tracker",
    title: "Disc Kind",
    desc: "The kind of blank disc in this spindle: DVD, BD-R or CD. A DVD or BD-R batch takes holograms and 2D pictures. A CD batch takes 2D pictures only (2D Art, Zoetrope, with Mixtape files): the 1.6 µm track pitch of a CD is too coarse for 3D.",
    rec: "Pick the kind that is printed on the spindle. Putting a blank from the spindle in the drive sets it for you.",
  },
  batch_rewritable: {
    category: "Spindle Tracker",
    title: "Disc Type",
    desc: "Write-once batches (DVD-R, BD-R, CD-R) number each burn: ONYX-5·1, ONYX-5·2 and so on. Rewritable batches (BD-RE, DVD+RW, DVD-RW, CD-RW) have fixed discs, ONYX-5·1 to ONYX-5·N, each with its own disc ID. A burn replaces what that disc held, so it does not use a new blank.",
    rec: "Put in the disc and the app asks \"Which disc is this?\" before the burn. A disc it has burned before is recognised by its ID. Rewritable batches are set from the disc in the drive.",
  },
  batch_notes: {
    category: "Spindle Tracker",
    title: "Batch Notes",
    desc: "Free-form notes about best grating pair, optimal viewing angle, or calibration quirks for this specific spindle.",
    rec: "Jot down your winning L/R test tile pair (e.g. 'Tile 3 A5/66 cleanest').",
  },
  batch_outcome: {
    category: "Spindle Tracker",
    title: "Disc Log Outcomes",
    desc: "Change any logged disc inline between Good, Void, Calibration, or Bad Holo (Bad Picture on a CD). Totals and remaining spindle counts recalculate immediately.",
    rec: "Mark mis-calibrated tests as 'Bad Holo' so your yield stats reflect real optical success.",
  },
  projects_bundles: {
    category: "Projects",
    title: "Projects and .holoburn Bundles",
    desc: "The Projects tab lists the projects you have saved or imported. Generated discs are not listed until you save them. Reopen restores the generator tab with all its settings and the source asset, so you can tweak and rebuild. The .holoburn button exports a portable bundle (settings, shaders and linked assets). Import .holoburn on the Projects tab loads a bundle from another HoloBurn.",
    rec: "Export a .holoburn before deleting an ISO you may want to rebuild, or to move a project to another machine.",
  },
  led_preview: {
    category: "Preview",
    title: "Physical LED Preview",
    desc: "The LED button on the disc preview simulates how the disc looks under a real point light, using CIE 1931 spectral colour for the diffraction rainbow. Move the virtual light with LED Angle and LED Height, or Shift+drag on the disc. Pin-LED, Flashlight 45° and Grazing are quick light presets. 360° Spin moves the light in a circle around the disc.",
    rec: "Use it to judge a hologram before burning. It is a simulation, so the real disc will differ with dye, burner and light.",
  },
  crop_box: {
    category: "3D Model",
    title: "3D Crop Box",
    desc: "In the Asset Library, open a model and expand 3D Crop Box to trim it on X, Y and Z, or turn on Crop Box in the viewer and drag the handles. Clip hides what is outside the box; Ghost dims it so you can still see it. Trim Base cuts the bottom 15% (a pedestal or stand). Front Relief keeps the front half of the depth for a flat relief. Clear Crop restores the full model.",
    rec: "Trim stands and backdrops before generating so they do not take up space on the disc.",
  },
  floor_straightener: {
    category: "3D Model",
    title: "Front Direction and Floor Straightener",
    desc: "Front Direction & Floor Level sets which way the model faces (yaw, pitch, roll). To level a tilted model, use Auto-Level Base to detect the floor, or Draw Floor Line and drag along a tilted floor edge. Undo Level undoes the last straighten. Reset Orientation sets all three angles back to 0°.",
    rec: "Level the floor first, then set the front direction, so the hologram sits upright on the disc.",
  },
  ai_depth: {
    category: "Picture + Depth",
    title: "AI Depth (Depth Anything V2)",
    desc: "Makes a depth map from an ordinary photo. The Local engine runs a small Depth Anything V2 model on the server CPU (about 25 MB, downloaded once, works offline). The HuggingFace engine uses their Inference API and needs a token. Auto tries Local first. Choose the default engine in Settings → AI Photo-to-Depth. Asset Library imports can generate a depth map automatically.",
    rec: "Check the result and use Depth Map Black = Near if the picture looks inside-out.",
    visual: "depth_map",
  },
  asset_library: {
    category: "Asset Library",
    title: "Asset Library and Compound Sets",
    desc: "The Asset Library keeps your 3D models, images and animations, with thumbnails, in one place. Files, Sketchfab, AI generation and URLs all end up here. Some assets are compound sets made of several frames (tilt sets, stereo pairs, multi-angle frames); opening one shows a frame strip. Set a model's orientation, crop and shader here, then send it to a generator tab.",
    rec: "Import once, then reuse the same asset across hologram, tilt and 2D tabs.",
  },
  shader_library: {
    category: "Asset Library",
    title: "Shader Library",
    desc: "Shaders control how a 3D model is lit and shaded before it is rendered into views. Open the Shader Library from the hologram form (Edit or New) to pick a built-in preset, make your own with + New Custom, or move presets between machines with Import JSON and Export JSON. The preview in the library is live.",
    rec: "Flat, high-contrast shading usually diffracts best. Compare in the LED preview.",
  },
  bdr_htl: {
    category: "Blu-ray",
    title: "Blu-ray BD-R HTL Discs",
    desc: "HoloBurn can build and burn 25 GB single-layer BD-R discs. Pick a BD-R 25GB HTL preset and the Output Band for the disc. Holograms with several views and tilt discs with several images are untested on a real BD-R: at most 3 of them, at computed angles. HTL (inorganic-dye) discs are the measured choice. LTH, BD-RE, multi-layer and spare-area formatted discs can be burned too, but are untested for holograms: the drive card says so. DVD-RW, DVD+RW and DVD-RAM get the same kind of note and may look dim.",
    rec: "Insert a blank BD-R HTL disc and press Refresh in Drive & Calibrate, then check the media chip before you burn.",
  },
  assistants_keys: {
    category: "Assistants",
    title: "Assistant and Script Keys",
    desc: "Settings → Assistants lets AI assistants (over MCP) and scripts (over REST) use HoloBurn. + New Key asks for a name, a type (Assistant (MCP) or Script (REST)) and an access level. Full access can list, view, generate, edit, delete and request burns. Read only can list and view everything but cannot change, generate, delete or burn. For an assistant, the Agent menu (Claude Code, Codex, Cursor, VS Code, Antigravity (agy) or Other) only changes which setup steps are shown. The key is shown once, so copy it before you close the panel. Revoke ends a key for good.",
    rec: "Give each assistant its own key, and use Read Only when it only needs to look.",
  },
  assistants_mcp: {
    category: "Assistants",
    title: "MCP Endpoint and Burn Approval",
    desc: "Assistants connect to the /mcp address of HoloBurn with their key. Burns are never automatic. When an assistant asks to burn, you approve it in the agent's own form if it supports MCP forms and no Burn PIN is set, otherwise with Approve in HoloBurn (the burn request button in the header). Requests expire after 30 minutes. Dry runs need no approval.",
    rec: "Check the ISO and disc shown in the approval before you accept. Deny anything you did not expect.",
  },
  assistants_activity: {
    category: "Assistants",
    title: "Activity Log",
    desc: "Activity lists what assistants, scripts and the Web UI did: when, who, which tool, its arguments and the result. Open it from Settings → Assistants (See What Assistants Did in Activity). Filter by who, source or tool. Rows that delete data or write a disc are highlighted. Keys are never shown in the arguments.",
    rec: "Turn on Destructive only to review what was deleted or burned.",
  },
  assistants_scripting: {
    category: "Assistants",
    title: "Setup Commands and Scripting",
    desc: "These are the same commands HoloBurn shows after you create a key. Replace the address and key with your own. For Claude Code, run the first command. For Codex, Cursor and VS Code, pick that agent in + New Key to get its config. For scripts, create a Script (REST) key and send it as a Bearer token to any /api route. Script keys cannot use settings, backup, keys or Activity.",
    extraHtml: `<div class="help-code-label">Claude Code (Assistant key)</div>
<pre class="help-code">claude mcp add --transport http holoburn https://studio.example.com/mcp --header "Authorization: Bearer hd_YOUR_KEY"</pre>
<div class="help-code-label">Antigravity (agy)</div>
<pre class="help-code">agy mcp add -H "Authorization: Bearer hd_YOUR_KEY" holoburn https://studio.example.com/mcp</pre>
<div class="help-code-label">curl (Script key)</div>
<pre class="help-code">curl -H "Authorization: Bearer hd_YOUR_KEY" https://studio.example.com/api/library</pre>`,
    rec: "Keep keys out of shared files. Revoke a key in Settings → Assistants if it leaks.",
  },
  security_site_password: {
    category: "Security",
    title: "Site Password",
    desc: "Optional, and off until you set it in Settings → Security. With a password set, every browser has to log in before it can open HoloBurn, its files or its API. A login lasts 30 days. Changing the password logs out every other browser. Assistants and scripts do not log in: they keep using their keys. The Sketchfab userscript asks once for a Script (REST) key with Full access. The render worker needs nothing new. Container health checks can use /healthz. After five wrong passwords HoloBurn makes that computer wait, 30 seconds at first and at most 15 minutes. A browser that logged in before has its own count, so someone else's guesses do not lock you out.",
    extraHtml: `<div class="help-code-label">Forgot it? On the computer that runs HoloBurn</div>
<pre class="help-code">docker exec holoburn touch /data/reset-site-password
docker restart holoburn</pre>
<p class="help-desc">At the next start HoloBurn removes the password and deletes the file. The Burn PIN stays. The password is stored only as a salted hash in /data/site_auth.json and is not part of backups.</p>`,
    rec: "The password does not encrypt the connection. Outside your home network, use HTTPS through a reverse proxy or a VPN.",
  },
  security_burn_pin: {
    category: "Security",
    title: "Burn PIN",
    desc: "Optional, and off until you set it in Settings → Security. With a PIN set, approving an assistant's burn request needs the PIN, and the approval happens only in HoloBurn, never in the agent's own form. PIN for Every Burn also asks for it when you start a burn yourself. It is on when you set a PIN, because a program that calls HoloBurn without a key looks the same as you: with it off and no site password, such a program can burn without the PIN. Changing or removing the PIN, or switching PIN for Every Burn off, needs the current PIN. After five wrong PINs HoloBurn makes that computer wait, at most an hour. The browser where you set or entered the PIN has its own count.",
    extraHtml: `<div class="help-code-label">Forgot it? On the computer that runs HoloBurn</div>
<pre class="help-code">docker exec holoburn touch /data/reset-burn-pin
docker restart holoburn</pre>
<p class="help-desc">At the next start HoloBurn removes the PIN and deletes the file. An assistant that may run docker commands or write to the data folder can do the same, so do not give it that access if the PIN has to stop it.</p>`,
    rec: "Use six digits or more, and never type the PIN into an assistant.",
  },
  render_worker: {
    category: "Render Worker",
    title: "Render Worker (Offload Work to a PC)",
    desc: "A render worker is a container on a faster computer that does heavy work for HoloBurn: ISO builds, the multi-angle views of models and Gaussian splats, and local AI depth (Depth Anything V2). HoloBurn sends the inputs, shows job progress in the job console and gets the result back. If the worker is offline, busy or fails, HoloBurn does the work itself. Settings → Render worker has Worker URL and Shared token, Generate Token, Copy Token and Test Connection. Turn on Use the worker when it is reachable to use it. Views and depth are only sent to a worker with the same rendering code as HoloBurn, so the pictures are the same wherever they are made. An older worker still builds ISOs. The worker downloads the depth model (about 27 MB) the first time it is needed.",
    rec: "Test the connection after saving: it lists the work that stays on this server. Update the worker image when you update HoloBurn.",
  },
  render_worker_setup: {
    category: "Render Worker",
    title: "Set Up and Find a Worker",
    desc: "Set Up the Worker gives a docker run or docker-compose.yml snippet for the PC, filled in with a worker name and your token. Run it there. Find Workers on My Network scans a subnet (leave it empty to detect yours) and lists the workers it finds. Answers as paired means the worker gave the right answer for the token saved in HoloBurn. It does not prove which device it is, so check the address too. Use saves the address, turns the worker on and tests it, and asks first when the worker is not paired. If the token differs, recreate the worker with the snippet or paste its token.",
    rec: "After Use, press Test Connection.",
  },
  settings_default_preset: {
    category: "Settings",
    title: "Default Disc Preset",
    desc: "Initial geometry preset selected across 3D Hologram, Tilt, Zoetrope, and Diffraction Test forms when HoloBurn loads.",
    rec: "Set this to your calibrated spindle preset once you finish Drive & Calibrate.",
  },
  settings_default_patterns: {
    category: "Settings",
    title: "Default Grating Pattern",
    desc: "Pre-selected grating encoder (Ladder vs Classic) for new 3D Hologram builds.",
    rec: "Ladder is recommended for 3D holograms.",
    visual: "patterns",
  },
  settings_default_off_mode: {
    category: "Settings",
    title: "Default Background Mode",
    desc: "Default handling of dark/off pixels in 3D Hologram generation (Darkest, Fixed away-angle, or Mixed). DVD only: a BD-R always uses its dark field.",
    rec: "Darkest gives best contrast in dark-room viewing.",
    visual: "off_mode",
  },
  settings_default_detail: {
    category: "Settings",
    title: "Default Dither Detail",
    desc: "Default spatial cell pitch (0.05 mm Fine, 0.10 mm Normal, 0.20 mm Coarse) pre-selected on load.",
    rec: "0.05 mm (Fine) for highest detail.",
    visual: "detail",
  },
  settings_default_distance: {
    category: "Settings",
    title: "Default Viewing Distance (cm)",
    desc: "Initial eye-to-disc distance (15–100 cm) applied to the 3D Hologram form on startup.",
    rec: "40 cm matches normal handheld viewing.",
    visual: "distance",
  },
  settings_preview_quality: {
    category: "Settings",
    title: "3D Model Preview Quality",
    desc: "Only how models look on screen. Lower it if turning a model is slow. The disc stays the same.",
  },
  settings_optimize_budget: {
    category: "Settings",
    title: "Optimized Model Size (triangles)",
    desc: "Triangle count of the copy made by Optimize in the Asset Library.",
  },
  settings_default_coverage: {
    category: "Settings",
    title: "Default Coverage Preset",
    desc: "Initial disc placement & size preset applied to the 3D Hologram generator and Live Preview on startup.",
    rec: "Medium (26 mm @ 12 o'clock) fits cleanly above the hub and leaves room for Mixtape data.",
    visual: "disc_band",
  },
  settings_default_views: {
    category: "Settings",
    title: "Default Views (2–7)",
    desc: "Initial number of encoded horizontal camera views pre-filled in 3D Model and Picture + Depth modes.",
    rec: "3 views balances brightness and smooth parallax.",
    visual: "angles_fan",
  },
  settings_default_turn: {
    category: "Settings",
    title: "Default Turn Step (°)",
    desc: "Initial angular step between adjacent views pre-filled in the 3D Hologram generator.",
    rec: "6° works well for 3-view stereo separation.",
    visual: "angles_fan",
  },
  settings_disc_grid: {
    category: "Settings",
    title: "Disc Grid Size (mm)",
    desc: "Spacing of the Grid overlay on the 3D Hologram disc preview, and the step Snap moves the picture in while dragging. Lines run through the default picture centre (12 o'clock, 41 mm out), so snapped positions land on them.",
    rec: "5 mm for general layout; 1–2 mm for fine alignment.",
    visual: "disc_band",
  },
  settings_max_queued_jobs: {
    category: "Settings",
    title: "Max Queued Jobs",
    desc: "How many disc builds may wait or run at once. They run one at a time, so a long queue only waits. A new build over the limit is refused with a message (assistants and scripts get the same message) instead of being queued. Burns and small jobs are never limited.",
    rec: "4. Set 0 for no limit.",
  },
  settings_max_iso_storage: {
    category: "Settings",
    title: "Max ISO Storage (GB)",
    desc: "A cap on disk space for disc images. HoloBurn adds up the ISOs in your library and a guess for each build in the queue (about 4.7 GB for a DVD, 25 GB for a BD-R). A new build that would go over the cap is refused. Delete ISOs you no longer need to make room, or press Clean ISOs on the ISOs & Burn tab to delete the burned ones that can be rebuilt from their project. Burns are never limited.",
    rec: "50 GB (default) leaves room for one BD-R and several DVDs. Set 0 for no limit.",
  },
  settings_iso_auto_clean: {
    category: "Settings",
    title: "Clean Old ISOs",
    desc: "What happens when a new build would go over Max ISO storage. Always: HoloBurn deletes the ISO files of the oldest discs that were already burned and can be rebuilt from their project, just enough to make room, and builds, with no question. Ask: it lists those ISOs and asks first, here in a confirmation or, for an assistant, in its approval form; decline and nothing is deleted or built. Never: the build is refused with a note that ISO storage is full, and you clean up yourself (Clean ISOs on the ISOs & Burn tab). In every mode the project, preview, disc ID and burn history stay, and Rebuild makes the ISO again. ISOs that were never burned, calibration, test and hand-made ISOs, and ISOs a job is using are never deleted, and the Max ISO storage limit is never changed.",
    rec: "Ask, if you want to see what goes. Always, if burned discs never need their old ISO.",
  },
  settings_rw_burn_approval: {
    category: "Settings",
    title: "Ask Before Burning a Rewritable Disc",
    desc: "Whether a real burn onto a rewritable disc (CD-RW, DVD-RW, DVD+RW, BD-RE) asks for your approval. Ask First: the confirmation here, or the approval form for an assistant, comes first, as for every burn. Never: a burn onto a rewritable disc starts at once, with no question, from this app and from an assistant, because the disc can be erased and written again. Write-once discs (CD-R, DVD-R, DVD+R, BD-R) are always asked, whatever this says, and a Burn PIN is always asked too. The disc is read when you press Burn, so a write-once disc in the drive still asks.",
    rec: "Ask First, until you trust your batches. Never, for quick test burns onto a rewritable disc.",
  },
  settings_delete_iso_after_burn: {
    category: "Settings",
    title: "Delete the ISO After a Successful Burn",
    desc: "After a real burn that worked, HoloBurn deletes the ISO file to save disk space. The project, preview, disc ID and burn history stay, and Rebuild on the ISOs & Burn tab makes the ISO again from the project. Only discs with a saved project, whose library asset and disc preset are still there, are deleted. Test, calibration, hand-made and older ISOs have no project and are never deleted. Dry runs and failed burns never delete.",
    rec: "Off while you burn several copies from one ISO (you would have to rebuild after the first copy). Turn it on when disk space is tight.",
  },
  settings_cal_burn_speed: {
    category: "Settings",
    title: "Default Calibration Burn Speed",
    desc: "Synced with Step 2 in Drive & Calibrate for burning random.iso.",
    rec: "2x recommended.",
  },
  settings_cal_timing_speed: {
    category: "Settings",
    title: "Default Timing Read Speed",
    desc: "Synced with Step 3 in Drive & Calibrate for timing verification.",
    rec: "Leave blank or set 4x.",
  },
  settings_cal_geo_speed: {
    category: "Settings",
    title: "Default Geometry Read Speed",
    desc: "Synced with Step 4 in Drive & Calibrate for spiral geometry measurement.",
    rec: "Leave blank (4x default).",
  },
  settings_cd_geo_mode: {
    category: "Settings",
    title: "CD Measuring Mode",
    desc: "How a CD's spiral is measured. Some drives ignore the CD read speed and spin a CD at their own fixed speed; one whole-disc run then fails after hours. Rings mode measures six short rings (about 5 min each) and the export fits them as one spiral. Auto picks rings when the timing step shows the drive spinning faster than asked.",
    rec: "Auto.",
  },
  settings_cal_preset_name: {
    category: "Settings",
    title: "Default Calibration Preset Name",
    desc: "Synced with Step 5 in Drive & Calibrate as the default exported preset filename.",
    rec: "Leave blank, or a name for the discs you usually calibrate.",
  },
  settings_cal_quadratic: {
    category: "Settings",
    title: "Default Quadratic Pitch Correction",
    desc: "Synced with Step 5 in Drive & Calibrate to enable quadratic spiral pitch fitting by default.",
    rec: "Leave off unless outer-rim rings show drift.",
    visual: "cal_spiral",
  },
  settings_default_tab: {
    category: "Workspace",
    title: "Default Tab",
    desc: "The tab HoloBurn opens on. Kept in this browser.",
    rec: "Pick the disc type you make most, or Last open tab to carry on where you left off.",
  },
  settings_console_default: {
    category: "Workspace",
    title: "Console Drawer Default",
    desc: "Controls whether the live job console drawer at the bottom starts collapsed, expanded, or remembers whichever state you last left it in.",
    rec: "Remember last state works smoothly across sessions.",
  },
};

// The Track card shows the same reading steps as its help dialog.
$$("[data-how-to]").forEach((el) => {
  const topic = HELP_TOPICS[el.dataset.howTo];
  el.innerHTML = `${topic.extraHtml}<p><strong>What to do with the result:</strong> ${topic.rec}</p>`;
});

function openHelpModal(topicKey) {
  const modal = $("#help-modal");
  if (!modal) return;
  const topic = HELP_TOPICS[topicKey] || {
    category: "Help",
    title: topicKey,
    desc: "No detailed description available for this option.",
    rec: "",
  };
  if ($("#help-modal-category")) $("#help-modal-category").textContent = topic.category ? helpGroup(topic.category) : "Help";
  if ($("#help-modal-title")) $("#help-modal-title").textContent = topic.title || topicKey;
  if ($("#help-modal-desc")) $("#help-modal-desc").textContent = topic.desc || "";

  const visBox = $("#help-modal-visual");
  if (visBox) {
    const svg = topic.visual ? HELP_VISUALS[topic.visual] : "";
    if (svg) {
      visBox.innerHTML = svg;
      visBox.classList.remove("hidden");
    } else {
      visBox.innerHTML = "";
      visBox.classList.add("hidden");
    }
  }

  const extraBox = $("#help-modal-extra");
  if (extraBox) {
    if (topic.extraHtml) {
      extraBox.innerHTML = topic.extraHtml;
      extraBox.classList.remove("hidden");
    } else {
      extraBox.innerHTML = "";
      extraBox.classList.add("hidden");
    }
  }

  const recBox = $("#help-modal-rec");
  if (recBox) {
    if (topic.rec) {
      recBox.innerHTML = `<strong>Tip:</strong> ${escapeHtml(topic.rec)}`;
      recBox.classList.remove("hidden");
    } else {
      recBox.innerHTML = "";
      recBox.classList.add("hidden");
    }
  }

  modal.classList.remove("hidden");
}

// ── Help & Guide Tab Renderer ──
let helpGuideCat = "All";
// The Guide's groups, in the order of the work. A topic's `category` falls into one of them.
const HELP_GROUPS = [
  ["Disc Types", ["Overview"]],
  ["Source and 3D Pose", ["3D Model", "3D Pose", "AI Generate", "Tilt-Image", "2D Disc Art", "Image Processing", "Zoetrope"]],
  ["Picture and Stereo", ["Picture + Depth", "Stereo Pair", "Stereo SBS", "Stereo Optics", "Multi-Angle", "3D Optics"]],
  ["Optics", ["Grating Optics", "Preview"]],
  ["Disc Layout", ["Disc Layout", "Geometry", "Mixtape"]],
  ["Calibration and Testing", ["Calibration", "Calibration Tiles", "Optical Test"]],
  ["Burning and Batches", ["Burning", "Spindle Tracker", "Blu-ray"]],
  ["Library and Projects", ["Asset Library", "Projects", "General"]],
  ["Assistants and Security", ["Assistants", "Security"]],
  ["Render Worker", ["Render Worker"]],
  ["Settings", ["Settings", "Workspace"]],
];
function helpGroup(category) {
  return HELP_GROUPS.find(([, list]) => list.includes(category))?.[0] || category;
}
function renderHelpGuideTab() {
  const catsEl = $("#help-guide-cats");
  const tocEl = $("#help-guide-toc");
  const gridEl = $("#help-guide-grid");
  if (!catsEl || !gridEl) return;

  // Left out: settings that repeat a generator's own topic, and the laser-off test burn that only the mock drive has.
  const groupOf = (t) => helpGroup(t.category || "General");
  const order = (t) => HELP_GROUPS.findIndex(([name]) => name === groupOf(t));
  const entries = Object.entries(HELP_TOPICS)
    .filter(([k]) => !/^settings_(default_(?!tab)|cal_)/.test(k) && (k !== "burn_dummy" || mockMode()))
    .sort(([, a], [, b]) => order(a) - order(b));
  const q = ($("#help-guide-search")?.value || "").trim().toLowerCase();
  const shown = q ? "All" : helpGuideCat; // a search looks everywhere
  const catCounts = new Map();
  entries.forEach(([, t]) => {
    const c = groupOf(t);
    catCounts.set(c, (catCounts.get(c) || 0) + 1);
  });
  const cats = ["All", ...Array.from(catCounts.keys())];
  catsEl.innerHTML = cats.map((c) => {
    const count = c === "All" ? entries.length : (catCounts.get(c) || 0);
    return `<button type="button" class="help-cat-btn ${c === shown ? "active" : ""}"${c === shown ? " aria-current=\"true\"" : ""} data-hcat="${escapeHtml(c)}">
      <span>${escapeHtml(c)}</span>
      <span class="help-cat-count">${count}</span>
    </button>`;
  }).join("");
  catsEl.querySelectorAll(".help-cat-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      helpGuideCat = btn.dataset.hcat || "All";
      if ($("#help-guide-search")) $("#help-guide-search").value = "";
      const scrollX = catsEl.scrollLeft;
      renderHelpGuideTab();
      helpToTop();
      // Phones show the categories as one swipeable row: keep its scroll and the focus on the picked button.
      catsEl.scrollLeft = scrollX;
      catsEl.querySelector(".help-cat-btn.active")?.focus({ preventScroll: true });
    });
  });

  const filtered = entries.filter(([, t]) => {
    if (shown !== "All" && groupOf(t) !== shown) return false;
    if (!q) return true;
    return `${t.title} ${t.category} ${groupOf(t)} ${t.desc} ${t.rec || ""} ${(t.extraHtml || "").replace(/<[^>]*>/g, " ")}`.toLowerCase().includes(q);
  });

  if (tocEl) {
    tocEl.innerHTML = filtered.length
      ? filtered.map(([k, t]) =>
          `<a class="help-toc-link" href="#help-topic-${escapeHtml(k)}" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</a>`
        ).join("")
      : `<span class="muted" style="font-size:var(--fs-sm)">No matching topics</span>`;
  }

  if (!filtered.length) {
    gridEl.innerHTML = `<div class="card muted">No help topics match "${escapeHtml(q)}".</div>`;
    return;
  }

  // Group filtered topics by category for clean structured navigation
  const grouped = new Map();
  filtered.forEach(([k, t]) => {
    const c = groupOf(t);
    if (!grouped.has(c)) grouped.set(c, []);
    grouped.get(c).push([k, t]);
  });

  gridEl.innerHTML = Array.from(grouped.entries()).map(([catName, items]) => {
    const cardsHtml = items.map(([k, t]) => {
      const vis = t.visual && HELP_VISUALS[t.visual] ? `<div class="help-visual-box help-visual-open" data-help-open="${escapeHtml(k)}" role="button" tabindex="0" aria-label="Enlarge the diagram" title="Click to enlarge">${HELP_VISUALS[t.visual]}</div>` : "";
      const extra = t.extraHtml ? `<div>${t.extraHtml}</div>` : "";
      const rec = t.rec ? `<div class="help-rec-box"><strong>Tip:</strong> ${escapeHtml(t.rec)}</div>` : "";
      return `<article class="help-guide-card" id="help-topic-${escapeHtml(k)}">
        <h4>${escapeHtml(t.title)}</h4>
        ${vis}
        <p class="help-desc">${escapeHtml(t.desc)}</p>
        ${extra}
        ${rec}
      </article>`;
    }).join("");
    return `<section class="help-guide-section">
      <div class="help-section-head">
        <h3>${escapeHtml(catName)}</h3>
        <span class="badge">${items.length} topic${items.length === 1 ? "" : "s"}</span>
      </div>
      <div class="help-guide-grid">${cardsHtml}</div>
    </section>`;
  }).join("");
}

// The list scrolls by itself on wide windows; on narrow ones the page does, under the sticky category row.
function helpToTop() {
  const list = $(".help-work");
  if (list) list.scrollTop = 0;
  const layout = $(".help-guide-layout");
  if (layout && layout.getBoundingClientRect().top < 0) layout.scrollIntoView();
}
$("#help-guide-search")?.addEventListener("input", () => { renderHelpGuideTab(); helpToTop(); });

function closeHelpModal() {
  $("#help-modal")?.classList.add("hidden");
}

document.addEventListener("click", (e) => {
  const vis = e.target.closest?.(".help-visual-open[data-help-open]");
  if (vis) { openHelpModal(vis.dataset.helpOpen); return; }
  const btn = e.target.closest(".help-btn[data-help]");
  if (!btn) return;
  e.preventDefault();
  e.stopPropagation();
  openHelpModal(btn.dataset.help);
});

document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const vis = e.target.closest?.(".help-visual-open[data-help-open]");
  if (vis) { e.preventDefault(); e.stopPropagation(); openHelpModal(vis.dataset.helpOpen); return; }
  const btn = e.target.closest?.(".help-btn[data-help]");
  if (!btn) return;
  e.preventDefault();
  e.stopPropagation();
  openHelpModal(btn.dataset.help);
});

$("#btn-help-modal-close")?.addEventListener("click", closeHelpModal);
$("#help-modal")?.addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeHelpModal();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    // A question on top takes the key: the dialog under it stays open.
    if ($("#confirm-modal")?.classList.contains("hidden") === false) {
      e.stopImmediatePropagation();
      closeConfirmDialog(false);
      return;
    }
    closeHoloPreviewModal();
    closeHelpModal();
    closeConfirmDialog(false);
    closeLibraryPicker();
    $("#tilt-modal")?.classList.add("hidden");
    $("#img-modal")?.classList.add("hidden");
    $("#about-modal")?.classList.add("hidden");
  }
});

// ── Parametric Shader Library Registry ──
const DEFAULT_SHADER_PARAMS = {
  ambient: 0.28,
  diffuse: 0.66,
  diffuse_gamma: 1.1,
  fill: 0.3,
  spec_strength: 0.22,
  spec_power: 24.0,
  rim_strength: 0.14,
  rim_power: 2.5,
  cel_steps: 0,
  outline_width: 0.0,
  albedo_mix: 1.0,
  contrast: 1.0,
  unlit: false,
  invert: false,
};

const SHADER_REGISTRY = {
  builtin: [
    { id: "standard", label: "Standard (Smooth)", builtin: true, description: "Balanced studio lighting with natural model textures.", params: { ...DEFAULT_SHADER_PARAMS } },
    { id: "dramatic", label: "Dramatic (Holo Contrast)", builtin: true, description: "Deep shadows, punchy key light, crisp rim and specular.", params: { ambient: 0.05, diffuse: 1.12, diffuse_gamma: 1.85, fill: 0.08, spec_strength: 0.65, spec_power: 28, rim_strength: 0.58, rim_power: 2.5, cel_steps: 0, outline_width: 0, albedo_mix: 1, contrast: 1.18, unlit: false, invert: false } },
    { id: "toon", label: "Toon (Cel + Outline)", builtin: true, description: "3-band cel shading with dark silhouette ink outline.", params: { ambient: 0.2, diffuse: 0.8, diffuse_gamma: 1, fill: 0, spec_strength: 0, spec_power: 24, rim_strength: 0, rim_power: 2.5, cel_steps: 3, outline_width: 0.28, albedo_mix: 1, contrast: 1.05, unlit: false, invert: false } },
    { id: "unlit", label: "Unlit (Flat / No Lighting)", builtin: true, description: "Pure texture or vertex color with no shading.", params: { ambient: 1, diffuse: 0, diffuse_gamma: 1, fill: 0, spec_strength: 0, spec_power: 24, rim_strength: 0, rim_power: 2.5, cel_steps: 0, outline_width: 0, albedo_mix: 1, contrast: 1, unlit: true, invert: false } },
    { id: "xray_holo", label: "X-Ray / Hologram Rim", builtin: true, description: "Dark interior with bright Fresnel edge glow.", params: { ambient: 0.04, diffuse: 0.24, diffuse_gamma: 1.5, fill: 0.04, spec_strength: 0.35, spec_power: 32, rim_strength: 1.45, rim_power: 1.9, cel_steps: 0, outline_width: 0, albedo_mix: 0.2, contrast: 1.15, unlit: false, invert: false } },
    { id: "sculpt_clay", label: "Sculpt / Clay (Geometry)", builtin: true, description: "Ignores busy textures so pure 3D geometry reads cleanly.", params: { ambient: 0.16, diffuse: 0.84, diffuse_gamma: 1.35, fill: 0.22, spec_strength: 0.18, spec_power: 20, rim_strength: 0.32, rim_power: 2.6, cel_steps: 0, outline_width: 0, albedo_mix: 0, contrast: 1.1, unlit: false, invert: false } },
    { id: "chrome_spec", label: "Chrome / Specular", builtin: true, description: "Tight, high-intensity metallic highlights.", params: { ambient: 0.08, diffuse: 0.58, diffuse_gamma: 1.6, fill: 0.1, spec_strength: 1.55, spec_power: 56, rim_strength: 0.72, rim_power: 2.2, cel_steps: 0, outline_width: 0, albedo_mix: 0.55, contrast: 1.22, unlit: false, invert: false } },
    { id: "blueprint", label: "Blueprint / Inked Contour", builtin: true, description: "High-contrast 2-tone cel with crisp outlines.", params: { ambient: 0.14, diffuse: 0.88, diffuse_gamma: 1.15, fill: 0, spec_strength: 0, spec_power: 24, rim_strength: 0, rim_power: 2.5, cel_steps: 2, outline_width: 0.34, albedo_mix: 0.25, contrast: 1.2, unlit: false, invert: false } },
  ],
  library: [],
};

function getShaderEntry(shaderId) {
  const sid = String(shaderId || "standard").trim().toLowerCase();
  return (
    SHADER_REGISTRY.builtin.find((s) => s.id === sid) ||
    SHADER_REGISTRY.library.find((s) => s.id === sid) ||
    SHADER_REGISTRY.builtin[0]
  );
}

function resolveShaderParams(shaderId) {
  const entry = getShaderEntry(shaderId);
  return { ...DEFAULT_SHADER_PARAMS, ...(entry?.params || {}) };
}

function refreshAllShaderSelects() {
  const libSel = $("#lib-shader-select");
  if (libSel) {
    const cur = libState.selectedItem?.shader_mode || libSel.value || "standard";
    const mSh = libState.lastStructure?.shaders || libState.previewMesh?.model_shaders || [];
    populateShaderSelect(libSel, mSh, cur);
  }
  const holoSel = $("#holo-shader-mode");
  if (holoSel) {
    const cur = holoSel.value || "standard";
    populateShaderSelect(holoSel, holoPreviewState.mesh?.model_shaders || [], cur);
  }
}

async function loadShaderLibrary() {
  try {
    const res = await fetch("/api/shaders");
    listFailed("#shader-lib-custom-list", "your shaders", !res.ok);
    if (!res.ok) return;
    const data = await res.json();
    if (Array.isArray(data.builtin) && data.builtin.length) {
      SHADER_REGISTRY.builtin = data.builtin;
    }
    if (Array.isArray(data.custom)) {
      SHADER_REGISTRY.library = data.custom;
    }
    refreshAllShaderSelects();
  } catch (_) {
    listFailed("#shader-lib-custom-list", "your shaders"); // the built-in ones still work
  }
}

function populateShaderSelect(selectEl, modelShaders = [], selectedValue = "standard") {
  if (!selectEl) return;
  const targetVal = (selectedValue || "standard").toLowerCase();
  const modelList = Array.isArray(modelShaders) ? modelShaders : [];
  const validIds = new Set(SHADER_REGISTRY.builtin.map((s) => s.id));

  let html = `<optgroup label="Built-in">${SHADER_REGISTRY.builtin
    .map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.label)}</option>`)
    .join("")}</optgroup>`;

  const effModelShaders = modelList.filter((s) => !validIds.has(s.id));
  if (effModelShaders.length) {
    effModelShaders.forEach((s) => validIds.add(s.id));
    html += `<optgroup label="From model">${effModelShaders
      .map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.label || s.id)}</option>`)
      .join("")}</optgroup>`;
  }

  if (SHADER_REGISTRY.library.length) {
    SHADER_REGISTRY.library.forEach((s) => validIds.add(s.id));
    html += `<optgroup label="Custom Library">${SHADER_REGISTRY.library
      .map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.label || s.id)}</option>`)
      .join("")}</optgroup>`;
  }

  selectEl.innerHTML = html;
  selectEl.value = validIds.has(targetVal) ? targetVal : "standard";
}

// ── Asset Library ──
const libState = {
  items: [],
  kind: "all",
  query: "",
  selectedId: null,
  selectedItem: null,
  previewMesh: null,
  lastStructure: null,
  yaw: 24,
  pitch: 14,
  zoom: 1.0,
  panX: 0,
  panY: 0,
  showCropBox: false,
  showFloorGrid: false,
  cropPreviewMode: "clip", // "clip" | "ghost"
  horizonMode: false,
  horizonDrag: null,
  hoverHandle: null,
  activeHandle: null,
  _cropScreenHandles: [],
};

function _normalizeCropBoxClient(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const out = {};
  for (const ax of ["x", "y", "z"]) {
    let lo = Number(src[`${ax}_min`]);
    let hi = Number(src[`${ax}_max`]);
    if (!Number.isFinite(lo)) lo = 0;
    if (!Number.isFinite(hi)) hi = 1;
    lo = Math.max(0, Math.min(1, lo));
    hi = Math.max(0, Math.min(1, hi));
    if (hi < lo) [lo, hi] = [hi, lo];
    if (hi - lo < 0.02) {
      const mid = 0.5 * (lo + hi);
      lo = Math.max(0, Math.min(0.98, mid - 0.01));
      hi = Math.min(1, lo + 0.02);
      lo = Math.max(0, hi - 0.02);
    }
    out[`${ax}_min`] = Math.round(lo * 10000) / 10000;
    out[`${ax}_max`] = Math.round(hi * 10000) / 10000;
  }
  return out;
}

function _isCropBoxActive(box) {
  if (!box) return false;
  return (
    box.x_min > 1e-4 ||
    box.y_min > 1e-4 ||
    box.z_min > 1e-4 ||
    box.x_max < 1 - 1e-4 ||
    box.y_max < 1 - 1e-4 ||
    box.z_max < 1 - 1e-4
  );
}

function _cropWorldBounds(meshBounds, box) {
  const bmin = meshBounds.min;
  const bmax = meshBounds.max;
  const sx = bmax[0] - bmin[0];
  const sy = bmax[1] - bmin[1];
  const sz = bmax[2] - bmin[2];
  return {
    min: [bmin[0] + box.x_min * sx, bmin[1] + box.y_min * sy, bmin[2] + box.z_min * sz],
    max: [bmin[0] + box.x_max * sx, bmin[1] + box.y_max * sy, bmin[2] + box.z_max * sz],
  };
}

function _makeLibProjector(yawDeg, pitchDeg, zoom, cx, cy, boxPx, w, h) {
  const yaw = ((Number(yawDeg) || 0) * Math.PI) / 180;
  const pitch = ((Number(pitchDeg) || 0) * Math.PI) / 180;
  const cyaw = Math.cos(yaw), syaw = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);
  const minDim = Math.min(w, h);
  const uScale = (boxPx / minDim) * 1.7 * zoom;
  const uAspectX = minDim / w;
  const uAspectY = minDim / h;
  const uPanX = (cx - w / 2) / (w / 2);
  const uPanY = -((cy - h / 2) / (h / 2));
  return (p) => {
    const x1 = p[0] * cyaw + p[2] * syaw;
    const z1 = -p[0] * syaw + p[2] * cyaw;
    const y2 = p[1] * cp - z1 * sp;
    const z2 = p[1] * sp + z1 * cp;
    const ndcX = x1 * uScale * uAspectX + uPanX;
    const ndcY = y2 * uScale * uAspectY + uPanY;
    return {
      x: (ndcX * 0.5 + 0.5) * w,
      y: (0.5 - ndcY * 0.5) * h,
      z: z2,
    };
  };
}

function _drawLibFloorGrid(ctx, meshBounds, cropWorld, proj, dpr) {
  const y = cropWorld.min[1];
  const cx = 0.5 * (meshBounds.min[0] + meshBounds.max[0]);
  const cz = 0.5 * (meshBounds.min[2] + meshBounds.max[2]);
  const halfSpan = Math.max(
    0.45,
    0.68 * Math.max(meshBounds.max[0] - meshBounds.min[0], meshBounds.max[2] - meshBounds.min[2]),
  );
  const steps = 6;
  const pv = pvTok();
  ctx.save();
  ctx.lineWidth = 1 * dpr;
  for (let i = -steps; i <= steps; i++) {
    const t = (i / steps) * halfSpan;
    const isCenter = i === 0;
    const isEdge = Math.abs(i) === steps;
    ctx.strokeStyle = isCenter ? pvAlpha(pv.acc, 0.55) : isEdge ? pv.grid2 : pv.grid;
    // Line parallel to Z
    const a1 = proj([cx + t, y, cz - halfSpan]);
    const b1 = proj([cx + t, y, cz + halfSpan]);
    ctx.beginPath();
    ctx.moveTo(a1.x, a1.y);
    ctx.lineTo(b1.x, b1.y);
    ctx.stroke();
    // Line parallel to X
    const a2 = proj([cx - halfSpan, y, cz + t]);
    const b2 = proj([cx + halfSpan, y, cz + t]);
    ctx.beginPath();
    ctx.moveTo(a2.x, a2.y);
    ctx.lineTo(b2.x, b2.y);
    ctx.stroke();
  }
  ctx.restore();
}

const _BOX_EDGES = [
  [0, 1], [2, 3], [4, 5], [6, 7],
  [0, 2], [1, 3], [4, 6], [5, 7],
  [0, 4], [1, 5], [2, 6], [3, 7],
];

function _boxCorners(lo, hi) {
  return [
    [lo[0], lo[1], lo[2]],
    [hi[0], lo[1], lo[2]],
    [lo[0], hi[1], lo[2]],
    [hi[0], hi[1], lo[2]],
    [lo[0], lo[1], hi[2]],
    [hi[0], lo[1], hi[2]],
    [lo[0], hi[1], hi[2]],
    [hi[0], hi[1], hi[2]],
  ];
}

function _drawLibCropBoxOverlay(ctx, meshBounds, cropBox, cropWorld, proj, dpr) {
  ctx.save();
  const t = pvTok();
  // Axis colours, darker on the light stage
  const axis = t.light ? { x: "#e11d48", y: "#15803d", z: "#0369a1" } : { x: "#fb7185", y: "#4ade80", z: "#38bdf8" };
  // Subtle dashed outer bounds when cropped so original extent stays legible
  if (_isCropBoxActive(cropBox)) {
    const outerPts = _boxCorners(meshBounds.min, meshBounds.max).map(proj);
    ctx.strokeStyle = t.grid2;
    ctx.lineWidth = 1 * dpr;
    ctx.setLineDash([4 * dpr, 4 * dpr]);
    for (const [i, j] of _BOX_EDGES) {
      ctx.beginPath();
      ctx.moveTo(outerPts[i].x, outerPts[i].y);
      ctx.lineTo(outerPts[j].x, outerPts[j].y);
      ctx.stroke();
    }
    ctx.setLineDash([]);
  }

  // Active crop box wireframe (depth-sorted back to front)
  const pts = _boxCorners(cropWorld.min, cropWorld.max).map(proj);
  const centerProj = proj([
    0.5 * (cropWorld.min[0] + cropWorld.max[0]),
    0.5 * (cropWorld.min[1] + cropWorld.max[1]),
    0.5 * (cropWorld.min[2] + cropWorld.max[2]),
  ]);
  const edges = _BOX_EDGES.map(([i, j]) => ({
    a: pts[i],
    b: pts[j],
    z: 0.5 * (pts[i].z + pts[j].z),
  })).sort((u, v) => u.z - v.z);

  for (const e of edges) {
    const isFront = e.z >= centerProj.z - 0.02;
    ctx.strokeStyle = axis.z;
    ctx.globalAlpha = isFront ? 0.9 : 0.34;
    ctx.lineWidth = (isFront ? 1.6 : 1.1) * dpr;
    ctx.setLineDash(isFront ? [] : [4 * dpr, 3 * dpr]);
    ctx.beginPath();
    ctx.moveTo(e.a.x, e.a.y);
    ctx.lineTo(e.b.x, e.b.y);
    ctx.stroke();
  }
  ctx.setLineDash([]);

  ctx.globalAlpha = 1;

  // 6 face-center handles
  const mx = 0.5 * (cropWorld.min[0] + cropWorld.max[0]);
  const my = 0.5 * (cropWorld.min[1] + cropWorld.max[1]);
  const mz = 0.5 * (cropWorld.min[2] + cropWorld.max[2]);
  const sx = Math.max(1e-5, meshBounds.max[0] - meshBounds.min[0]);
  const sy = Math.max(1e-5, meshBounds.max[1] - meshBounds.min[1]);
  const sz = Math.max(1e-5, meshBounds.max[2] - meshBounds.min[2]);

  const defs = [
    { key: "x_min", axis: "x", isMax: false, label: "Left", color: axis.x, pos: [cropWorld.min[0], my, mz], spanVec: [sx, 0, 0] },
    { key: "x_max", axis: "x", isMax: true, label: "Right", color: axis.x, pos: [cropWorld.max[0], my, mz], spanVec: [sx, 0, 0] },
    { key: "y_min", axis: "y", isMax: false, label: "Bottom", color: axis.y, pos: [mx, cropWorld.min[1], mz], spanVec: [0, sy, 0] },
    { key: "y_max", axis: "y", isMax: true, label: "Top", color: axis.y, pos: [mx, cropWorld.max[1], mz], spanVec: [0, sy, 0] },
    { key: "z_min", axis: "z", isMax: false, label: "Back", color: axis.z, pos: [mx, my, cropWorld.min[2]], spanVec: [0, 0, sz] },
    { key: "z_max", axis: "z", isMax: true, label: "Front", color: axis.z, pos: [mx, my, cropWorld.max[2]], spanVec: [0, 0, sz] },
  ];

  const screenHandles = defs.map((def) => {
    const p0 = proj(def.pos);
    const p1 = proj([
      def.pos[0] + def.spanVec[0],
      def.pos[1] + def.spanVec[1],
      def.pos[2] + def.spanVec[2],
    ]);
    const axisCssX = (p1.x - p0.x) / dpr;
    const axisCssY = (p1.y - p0.y) / dpr;
    const axisLen = Math.hypot(axisCssX, axisCssY);
    return {
      ...def,
      px: p0.x,
      py: p0.y,
      cssX: p0.x / dpr,
      cssY: p0.y / dpr,
      z: p0.z,
      axisCssX,
      axisCssY,
      draggable: axisLen >= 16,
    };
  });

  // Draw back-to-front, store front-to-back for hit testing
  const drawOrder = [...screenHandles].sort((a, b) => a.z - b.z);
  libState._cropScreenHandles = [...screenHandles].sort((a, b) => b.z - a.z);

  for (const h of drawOrder) {
    const isActive = libState.activeHandle === h.key;
    const isHover = libState.hoverHandle === h.key;
    const r = (isActive ? 7.5 : isHover ? 6.5 : 5.2) * dpr;
    ctx.globalAlpha = h.draggable ? 1.0 : 0.35;
    ctx.beginPath();
    ctx.arc(h.px, h.py, r + 2 * dpr, 0, Math.PI * 2);
    ctx.fillStyle = t.tile;
    ctx.fill();

    ctx.beginPath();
    ctx.arc(h.px, h.py, r, 0, Math.PI * 2);
    ctx.fillStyle = h.color;
    ctx.fill();

    if (isActive || isHover) {
      ctx.lineWidth = 2 * dpr;
      ctx.strokeStyle = t.light ? "#0f172a" : "#ffffff";
      ctx.stroke();

      const pct = Math.round(cropBox[h.key] * 100);
      const tag = `${h.label} · ${pct}%`;
      ctx.font = `600 ${Math.round(11 * dpr)}px Inter, system-ui, sans-serif`;
      const tw = ctx.measureText(tag).width;
      const padX = 7 * dpr;
      const bh = 20 * dpr;
      const bx = Math.max(8 * dpr, Math.min(ctx.canvas.width - tw - padX * 2 - 8 * dpr, h.px - tw / 2 - padX));
      const by = Math.max(8 * dpr, h.py - r - bh - 6 * dpr);
      ctx.globalAlpha = 0.96;
      ctx.fillStyle = t.pill;
      ctx.strokeStyle = h.color;
      ctx.lineWidth = 1.2 * dpr;
      ctx.beginPath();
      ctx.roundRect(bx, by, tw + padX * 2, bh, 6 * dpr);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = t.pillText;
      ctx.textBaseline = "middle";
      ctx.fillText(tag, bx + padX, by + bh / 2);
    }
  }
  ctx.restore();
}

function _computeHorizonAngleDeg(drag) {
  if (!drag) return 0;
  const dx = drag.x1 - drag.x0;
  const dy = drag.y1 - drag.y0;
  if (Math.hypot(dx, dy) < 8) return 0;
  let deg = (Math.atan2(dy, dx) * 180) / Math.PI;
  if (deg > 90) deg -= 180;
  if (deg <= -90) deg += 180;
  return deg;
}

function _drawLibHorizonLineOverlay(ctx, drag, dpr) {
  if (!drag) return;
  const x0 = drag.x0 * dpr, y0 = drag.y0 * dpr;
  const x1 = drag.x1 * dpr, y1 = drag.y1 * dpr;
  const len = Math.hypot(x1 - x0, y1 - y0);
  if (len < 4 * dpr) return;
  const deg = _computeHorizonAngleDeg(drag);

  const t = pvTok();
  const floor = t.light ? "#b45309" : "#fbbf24";
  ctx.save();
  // Horizontal reference line through start point
  ctx.strokeStyle = t.box;
  ctx.lineWidth = 1.2 * dpr;
  ctx.setLineDash([5 * dpr, 4 * dpr]);
  ctx.beginPath();
  ctx.moveTo(x0 - len * 0.4, y0);
  ctx.lineTo(x0 + (x1 >= x0 ? len : -len), y0);
  ctx.stroke();
  ctx.setLineDash([]);

  // User floor line
  ctx.strokeStyle = floor;
  ctx.lineWidth = 2.4 * dpr;
  ctx.beginPath();
  ctx.moveTo(x0, y0);
  ctx.lineTo(x1, y1);
  ctx.stroke();

  for (const [px, py] of [[x0, y0], [x1, y1]]) {
    ctx.beginPath();
    ctx.arc(px, py, 4.5 * dpr, 0, Math.PI * 2);
    ctx.fillStyle = floor;
    ctx.fill();
  }

  const label = `${deg >= 0 ? "+" : ""}${deg.toFixed(1)}° → level`;
  ctx.font = `700 ${Math.round(11 * dpr)}px ui-monospace, SFMono-Regular, monospace`;
  const tw = ctx.measureText(label).width;
  const padX = 8 * dpr;
  const bh = 22 * dpr;
  const mx = 0.5 * (x0 + x1) - tw / 2 - padX;
  const my = Math.max(10 * dpr, Math.min(y0, y1) - bh - 10 * dpr);
  ctx.fillStyle = "rgba(12, 16, 26, 0.92)";
  ctx.strokeStyle = "#f59e0b";
  ctx.lineWidth = 1.2 * dpr;
  ctx.beginPath();
  ctx.roundRect(mx, my, tw + padX * 2, bh, 6 * dpr);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = "#fde68a";
  ctx.textBaseline = "middle";
  ctx.fillText(label, mx + padX, my + bh / 2);
  ctx.restore();
}

function _syncLibPreviewToolButtons() {
  $("#btn-lib-tool-crop")?.classList.toggle("active", Boolean(libState.showCropBox));
  $("#btn-lib-tool-grid")?.classList.toggle("active", Boolean(libState.showFloorGrid));
  const horBtn = $("#btn-lib-tool-horizon");
  if (horBtn) {
    horBtn.classList.add("is-horizon");
    horBtn.classList.toggle("active", Boolean(libState.horizonMode));
  }
  $("#btn-lib-draw-horizon")?.classList.toggle("active", Boolean(libState.horizonMode));
  $("#btn-lib-crop-mode-clip")?.classList.toggle("active", libState.cropPreviewMode !== "ghost");
  $("#btn-lib-crop-mode-ghost")?.classList.toggle("active", libState.cropPreviewMode === "ghost");

  const canvas = $("#lib-preview-canvas");
  if (canvas) {
    canvas.classList.toggle("cursor-crosshair", Boolean(libState.horizonMode));
    canvas.classList.toggle("cursor-grab", !libState.horizonMode && Boolean(libState.hoverHandle) && !libState.activeHandle);
    canvas.classList.toggle("cursor-grabbing", Boolean(libState.activeHandle));
  }
  const hudHint = $("#lib-preview-hud-hint");
  if (hudHint) {
    if (libState.horizonMode) {
      hudHint.textContent = "Drag a line along a tilted floor edge to snap it horizontal (Esc to cancel)";
    } else if (libState.showCropBox) {
      hudHint.textContent = "Crop Box: drag the colored handles to crop \u2022 drag empty area to orbit \u2022 Ctrl+Scroll: zoom";
    } else if (libState.showFloorGrid) {
      hudHint.textContent = "Floor Grid: reference overlay \u2022 Drag: rotate \u2022 Shift-drag: pan \u2022 Ctrl+Scroll: zoom";
    } else {
      hudHint.textContent = "Orbit: drag to rotate \u2022 Middle/Right/Shift-drag: pan \u2022 Ctrl+Scroll: zoom";
    }
    if (!libState.horizonMode && window.matchMedia?.("(pointer: coarse)").matches) {
      hudHint.textContent = "Drag to rotate \u2022 Pinch to zoom";
    }
    hudHint.title = hudHint.textContent;
  }
}

function drawLibPreviewCanvas() {
  const canvas = $("#lib-preview-canvas");
  if (!canvas || canvas.classList.contains("hidden")) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(200, Math.round((rect.width || 420) * dpr));
  const h = Math.max(180, Math.round((rect.height || 320) * dpr));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  ctx.clearRect(0, 0, w, h);
  if (!libState.previewMesh) return;
  const sh = libState.selectedItem?.shader_mode || "standard";
  const preRotMat = _buildFrontDeltaMat3(
    libState.previewMesh._bakedFrontYaw || 0,
    libState.previewMesh._bakedFrontPitch || 0,
    libState.selectedItem?.front_yaw || 0,
    libState.selectedItem?.front_pitch || 0,
    libState.previewMesh._bakedFrontRoll || 0,
    libState.selectedItem?.front_roll || 0,
  );
  const meshBounds = _computeOrientedMeshBounds(libState.previewMesh, preRotMat);
  const cropBox = _normalizeCropBoxClient(libState.selectedItem?.crop_box);
  const cropActive = _isCropBoxActive(cropBox);
  const cropWorld = _cropWorldBounds(meshBounds, cropBox);
  const cx = w / 2 + (libState.panX || 0) * dpr;
  const cy = h / 2 + (libState.panY || 0) * dpr;
  const boxPx = Math.min(w, h) * 0.85;
  const proj = _makeLibProjector(libState.yaw, libState.pitch, libState.zoom, cx, cy, boxPx, w, h);

  if (libState.showFloorGrid || libState.horizonMode) {
    _drawLibFloorGrid(ctx, meshBounds, cropWorld, proj, dpr);
  }

  renderMeshToCtx(
    ctx,
    libState.previewMesh,
    libState.yaw,
    libState.pitch,
    libState.zoom,
    cx,
    cy,
    boxPx,
    0,
    {
      fullCanvas: true,
      studioMode: true,
      shader_mode: sh,
      toonMode: sh === "toon",
      unlitMode: sh === "unlit",
      preRotMat,
      cropMode: cropActive ? (libState.cropPreviewMode === "ghost" ? 2 : 1) : 0,
      cropMin: cropWorld.min,
      cropMax: cropWorld.max,
    },
  );

  if (libState.showCropBox) {
    _drawLibCropBoxOverlay(ctx, meshBounds, cropBox, cropWorld, proj, dpr);
  } else {
    libState._cropScreenHandles = [];
  }
  if (libState.horizonDrag) {
    _drawLibHorizonLineOverlay(ctx, libState.horizonDrag, dpr);
  }
}

function renderLibModelOptions(item, structure) {
  const wrap = $("#lib-model-options");
  if (!wrap) return;
  if (!item || item.kind !== "model") {
    wrap.classList.add("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  const curShader = item.shader_mode || "standard";
  const modelShaders = structure?.shaders || libState.previewMesh?.model_shaders || [];
  populateShaderSelect($("#lib-shader-select"), modelShaders, curShader);

  _updateLibOrientLabel(item);
  _updateLibCropUI(item);
  _syncLibPreviewToolButtons();

  const optHint = $("#lib-optimize-hint");
  const optBtn = $("#btn-lib-optimize");
  const isSplat = Boolean(item.is_splat);
  const unitWord = isSplat ? "splats" : "tris";
  const optActionLabel = isSplat ? "Prune Splats" : "Optimize for Holo";
  const fc = Number(isSplat ? (item.splat_count || item.face_count || 0) : (item.face_count || 0));
  const budget = Math.max(15000, Math.min(250000, Number(appSettings.model_optimize_budget || 80000)));
  const budgetK = `${Math.round(budget / 1000)}k`;
  const withinBudget = fc > 0 && fc <= Math.round(budget * 1.05);
  if (optHint && optBtn) {
    const optDetail = $("#lib-optimize-detail");
    const setOpt = (status, detail, action) => {
      optHint.textContent = status;
      if (optDetail) optDetail.textContent = detail;
      optBtn.classList.toggle("hidden", !action);
      optBtn.disabled = false;
      optBtn.title = action ? "Decimate mesh with UVs/textures preserved (bakes current pose & visible parts)" : "";
      if (action) optBtn.textContent = action;
    };
    if (item.builtin) {
      setOpt(`${fc.toLocaleString()} ${unitWord} · sample`, "Built-in samples cannot be optimized.", "");
    } else if (withinBudget) {
      setOpt(
        `${fc.toLocaleString()} ${unitWord} · within budget`,
        item.optimized
          ? `Optimized to the ${budgetK} ${unitWord} budget. Nothing more to do.`
          : `Already within the ${budgetK} ${unitWord} budget. Lower the budget in Settings to prune further.`,
        "",
      );
    } else if (fc > Math.round(budget * 1.5)) {
      setOpt(`${fc.toLocaleString()} ${unitWord} · over budget`, `Dense mesh. Recommended: reduce to ~${budgetK} ${unitWord}.`, `${optActionLabel} (~${budgetK})`);
    } else if (fc > 0) {
      setOpt(`${fc.toLocaleString()} ${unitWord} · slightly over`, `Target is ~${budgetK} ${unitWord}.`, `${optActionLabel} (~${budgetK})`);
    } else {
      setOpt("", "", `${optActionLabel} (~${budgetK})`);
    }
  }

  const poseWrap = $("#lib-pose-wrap");
  const poseSel = $("#lib-pose-select");
  const poseRange = $("#lib-pose-time");
  const poseVal = $("#lib-pose-time-val");
  const anims = structure?.animations || [];
  if (poseWrap && poseSel && anims.length) {
    poseWrap.classList.remove("hidden");
    poseSel.innerHTML = anims
      .map((a) => `<option value="${a.index}">${escapeHtml(a.name)}${a.duration ? ` (${a.duration}s)` : ""}</option>`)
      .join("");
    poseSel.value = String(item.pose_index || 0);
    const pct = Math.round((item.pose_time ?? 0) * 100);
    if (poseRange) poseRange.value = String(pct);
    if (poseVal) poseVal.textContent = `${pct}%`;
  } else {
    poseWrap?.classList.add("hidden");
  }

  const partsWrap = $("#lib-parts-wrap");
  const partsSingle = $("#lib-parts-single");
  const partsList = $("#lib-parts-list");
  const partsCount = $("#lib-parts-count");
  const parts = structure?.parts || [];
  const hiddenSet = new Set(item.hidden_parts || []);
  if (partsWrap && partsList && parts.length > 1) {
    partsWrap.classList.remove("hidden");
    partsSingle?.classList.add("hidden");
    const visCount = parts.filter((p) => !hiddenSet.has(p.id)).length;
    if (partsCount) partsCount.textContent = `${visCount}/${parts.length} parts`;
    const filterEl = $("#lib-parts-filter");
    if (filterEl) {
      filterEl.classList.toggle("hidden", parts.length <= 6);
      filterEl.value = "";
    }
    partsList.innerHTML = parts
      .map((p) => {
        const checked = !hiddenSet.has(p.id) ? "checked" : "";
        const safeName = escapeHtml(p.name);
        const tris = Number(p.faces || 0).toLocaleString();
        return `<label class="lib-part-item"><input type="checkbox" data-part-id="${escapeHtml(p.id)}" ${checked}/><span class="lib-part-name" title="${safeName}">${safeName}</span><span class="lib-part-tris muted">${tris} tris</span></label>`;
      })
      .join("");
  } else {
    partsWrap?.classList.add("hidden");
    if (partsSingle) partsSingle.classList.toggle("hidden", !structure || parts.length !== 1);
  }
}

function refreshLibCardThumb(itemId, thumbV = 1) {
  const cardImg = document.querySelector(`#lib-grid .lib-card[data-lib-id="${CSS.escape(itemId)}"] img`);
  if (cardImg) {
    cardImg.src = `/api/library/${encodeURIComponent(itemId)}/thumb?t=${Date.now()}&v=${thumbV || 1}`;
  }
}

let _orientSaveTimer = null;
let _orientPending = null;
let _orientSaveSeq = 0;

let _cropSaveTimer = null;
let _cropPending = null;
let _cropSaveSeq = 0;

function _refreshHoloPreviewIfBound(itemId) {
  const curHoloLibId = $("#holo-library-item-id")?.value || "";
  if (curHoloLibId && curHoloLibId === itemId) {
    const item = libState.items.find((x) => x.id === itemId) || libState.selectedItem;
    loadMeshPreview({
      libraryItemId: itemId,
      name: item?.name || "model",
    });
  }
}

function _fmtDeg(v) {
  const n = Math.round((Number(v) || 0) * 10) / 10;
  return Number.isInteger(n) ? `${n}°` : `${n.toFixed(1)}°`;
}

function _updateLibOrientLabel(item, suffix = "") {
  if (!item) return;
  const fy = Math.round((Number(item.front_yaw || 0)) * 10) / 10;
  const fp = Math.round((Number(item.front_pitch || 0)) * 10) / 10;
  const fr = Math.round((Number(item.front_roll || 0)) * 10) / 10;
  const orientVal = $("#lib-orient-val");
  if (orientVal) {
    const base = `${_fmtDeg(fy)} · ${_fmtDeg(fp)} · ${_fmtDeg(fr)}`;
    orientVal.textContent = suffix ? `${base} · ${suffix}` : base;
  }
  const yawRange = $("#lib-orient-yaw");
  const yawNum = $("#lib-orient-yaw-num");
  const pitchRange = $("#lib-orient-pitch");
  const pitchNum = $("#lib-orient-pitch-num");
  const rollRange = $("#lib-orient-roll");
  const rollNum = $("#lib-orient-roll-num");
  if (yawRange) yawRange.value = String(Math.max(-180, Math.min(180, fy)));
  if (yawNum && document.activeElement !== yawNum) yawNum.value = String(Math.max(-180, Math.min(180, fy)));
  if (pitchRange) pitchRange.value = String(Math.max(-90, Math.min(90, fp)));
  if (pitchNum && document.activeElement !== pitchNum) pitchNum.value = String(Math.max(-90, Math.min(90, fp)));
  if (rollRange) rollRange.value = String(Math.max(-180, Math.min(180, fr)));
  if (rollNum && document.activeElement !== rollNum) rollNum.value = String(Math.max(-180, Math.min(180, fr)));
}

function _updateLibCropUI(item, suffix = "") {
  if (!item) return;
  const box = _normalizeCropBoxClient(item.crop_box);
  const active = _isCropBoxActive(box);
  for (const ax of ["x", "y", "z"]) {
    const loPct = Math.round(box[`${ax}_min`] * 100);
    const hiPct = Math.round(box[`${ax}_max`] * 100);
    const loEl = $(`#lib-crop-${ax}-min`);
    const hiEl = $(`#lib-crop-${ax}-max`);
    const loVal = $(`#lib-crop-${ax}-min-val`);
    const hiVal = $(`#lib-crop-${ax}-max-val`);
    if (loEl) loEl.value = String(loPct);
    if (hiEl) hiEl.value = String(hiPct);
    if (loVal) loVal.textContent = `${loPct}%`;
    if (hiVal) hiVal.textContent = `${hiPct}%`;
    loEl?.setAttribute("aria-valuetext", `${loPct}%`);
    hiEl?.setAttribute("aria-valuetext", `${hiPct}%`);
  }
  const pill = $("#lib-crop-val");
  if (pill) {
    let base = "Full";
    if (active) {
      const volPct = Math.max(
        1,
        Math.round((box.x_max - box.x_min) * (box.y_max - box.y_min) * (box.z_max - box.z_min) * 100),
      );
      base = `Cropped ${volPct}%`;
    }
    pill.textContent = suffix ? `${base} · ${suffix}` : base;
  }
  const resetBtn = $("#btn-lib-crop-reset");
  if (resetBtn) resetBtn.disabled = !active;
}

async function flushPendingOrientSave() {
  if (_orientSaveTimer) {
    clearTimeout(_orientSaveTimer);
    _orientSaveTimer = null;
  }
  const pending = _orientPending;
  if (!pending) return;
  _orientPending = null;
  const seq = ++_orientSaveSeq;
  try {
    const res = await fetch(`/api/library/${encodeURIComponent(pending.itemId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        front_yaw: pending.front_yaw,
        front_pitch: pending.front_pitch,
        front_roll: pending.front_roll,
      }),
    });
    if (!res.ok) return libSaveFailed(res);
    const respData = await res.json();
    const updated = respData.item;
    if (updated) {
      const idx = libState.items.findIndex((x) => x.id === pending.itemId);
      if (idx >= 0) {
        if (seq === _orientSaveSeq && !_orientPending) {
          libState.items[idx] = updated;
        } else {
          libState.items[idx] = {
            ...updated,
            front_yaw: libState.items[idx].front_yaw,
            front_pitch: libState.items[idx].front_pitch,
            front_roll: libState.items[idx].front_roll,
          };
        }
      }
      if (libState.selectedItem && libState.selectedItem.id === pending.itemId) {
        if (seq === _orientSaveSeq && !_orientPending) {
          libState.selectedItem = updated;
          _updateLibOrientLabel(updated, "Saved");
          setTimeout(() => {
            if (seq === _orientSaveSeq && !_orientPending && libState.selectedItem?.id === pending.itemId) {
              _updateLibOrientLabel(libState.selectedItem);
            }
          }, 1200);
        }
      }
      refreshLibCardThumb(pending.itemId, updated.thumb_v || 1);
      _refreshHoloPreviewIfBound(pending.itemId);
    }
  } catch (_) {}
}

// A library save the server refused: say so instead of leaving the unsaved value on screen.
async function libSaveFailed(res) {
  const d = await res.json().catch(() => ({}));
  toast(typeof d.detail === "string" ? d.detail : "Could not save the change", "error");
}

// Floor-level undo: remembers the rotation from before the last Auto-Level / Floor Line straighten
let _levelUndo = null;
function _levelUndoSnapshot(item) {
  _levelUndo = {
    itemId: item.id,
    yaw: Number(item.front_yaw || 0),
    pitch: Number(item.front_pitch || 0),
    roll: Number(item.front_roll || 0),
  };
}
function scheduleOrientSave(item, nextYaw, nextPitch, nextRoll = undefined) {
  const fy = Math.round((Number(nextYaw) || 0) * 10) / 10;
  const fp = Math.max(-90, Math.min(90, Math.round((Number(nextPitch) || 0) * 10) / 10));
  let fr = nextRoll === undefined ? Number(item.front_roll || 0) : Number(nextRoll || 0);
  fr = Math.round(fr * 10) / 10;
  item.front_yaw = fy;
  item.front_pitch = fp;
  item.front_roll = fr;
  const idx = libState.items.findIndex((x) => x.id === item.id);
  if (idx >= 0) {
    libState.items[idx].front_yaw = fy;
    libState.items[idx].front_pitch = fp;
    libState.items[idx].front_roll = fr;
  }
  _updateLibOrientLabel(item, "Saving…");
  drawLibPreviewCanvas();

  if (_orientPending && _orientPending.itemId !== item.id) {
    flushPendingOrientSave();
  }
  _orientPending = { itemId: item.id, front_yaw: fy, front_pitch: fp, front_roll: fr };
  if (_orientSaveTimer) clearTimeout(_orientSaveTimer);
  _orientSaveTimer = setTimeout(() => {
    _orientSaveTimer = null;
    flushPendingOrientSave();
  }, 450);
}

async function flushPendingCropSave() {
  if (_cropSaveTimer) {
    clearTimeout(_cropSaveTimer);
    _cropSaveTimer = null;
  }
  const pending = _cropPending;
  if (!pending) return;
  _cropPending = null;
  const seq = ++_cropSaveSeq;
  try {
    const res = await fetch(`/api/library/${encodeURIComponent(pending.itemId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ crop_box: pending.crop_box }),
    });
    if (!res.ok) return libSaveFailed(res);
    const respData = await res.json();
    const updated = respData.item;
    if (updated) {
      const idx = libState.items.findIndex((x) => x.id === pending.itemId);
      if (idx >= 0) {
        if (seq === _cropSaveSeq && !_cropPending) {
          libState.items[idx] = updated;
        } else {
          libState.items[idx] = { ...updated, crop_box: libState.items[idx].crop_box };
        }
      }
      if (libState.selectedItem && libState.selectedItem.id === pending.itemId) {
        if (seq === _cropSaveSeq && !_cropPending) {
          libState.selectedItem = updated;
          _updateLibCropUI(updated, "Saved");
          setTimeout(() => {
            if (seq === _cropSaveSeq && !_cropPending && libState.selectedItem?.id === pending.itemId) {
              _updateLibCropUI(libState.selectedItem);
            }
          }, 1200);
        }
      }
      refreshLibCardThumb(pending.itemId, updated.thumb_v || 1);
      _refreshHoloPreviewIfBound(pending.itemId);
    }
  } catch (_) {}
}

function scheduleCropSave(item, nextCropBox) {
  const norm = _normalizeCropBoxClient(nextCropBox);
  const stored = _isCropBoxActive(norm) ? norm : null;
  item.crop_box = stored;
  const idx = libState.items.findIndex((x) => x.id === item.id);
  if (idx >= 0) {
    libState.items[idx].crop_box = stored;
  }
  _updateLibCropUI(item, "Saving…");
  drawLibPreviewCanvas();

  if (_cropPending && _cropPending.itemId !== item.id) {
    flushPendingCropSave();
  }
  _cropPending = { itemId: item.id, crop_box: stored };
  if (_cropSaveTimer) clearTimeout(_cropSaveTimer);
  _cropSaveTimer = setTimeout(() => {
    _cropSaveTimer = null;
    flushPendingCropSave();
  }, 450);
}

// `item` is the asset the change was made on. It may no longer be the selected one (29-5).
async function reloadLibPreviewWithPatch(patch, item = libState.selectedItem) {
  if (!item || item.kind !== "model") return;
  if (_orientPending && _orientPending.itemId === item.id) {
    await flushPendingOrientSave();
  }
  if (_cropPending && _cropPending.itemId === item.id) {
    await flushPendingCropSave();
  }
  const needMeshReload = "pose_index" in patch || "pose_time" in patch || "hidden_parts" in patch;
  const loadingEl = $("#lib-preview-loading");
  if (needMeshReload && libState.selectedId === item.id) loadingEl?.classList.remove("hidden");
  try {
    const res = await fetch(`/api/library/${encodeURIComponent(item.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    if (!res.ok) return libSaveFailed(res);
    const respData = await res.json();
    const updated = respData.item;
    if (updated) {
      applyLibraryItem(updated);
      if (
        respData.thumb_updated ||
        "hidden_parts" in patch ||
        "front_yaw" in patch ||
        "front_pitch" in patch ||
        "front_roll" in patch ||
        "crop_box" in patch ||
        "shader_mode" in patch ||
        "pose_index" in patch ||
        "pose_time" in patch
      ) {
        refreshLibCardThumb(item.id, updated.thumb_v || 1);
      }
    }
    if (needMeshReload) {
      const pRes = await fetch(`/api/library/${encodeURIComponent(item.id)}/preview`, { method: "POST" });
      if (pRes.ok && libState.selectedId === item.id) {
        const previewData = await pRes.json();
        if (libState.selectedId !== item.id) return;
        previewData._bakedFrontYaw = Number(libState.selectedItem?.front_yaw || 0);
        previewData._bakedFrontPitch = Number(libState.selectedItem?.front_pitch || 0);
        previewData._bakedFrontRoll = Number(libState.selectedItem?.front_roll || 0);
        libState.previewMesh = previewData;
        libState.lastStructure = previewData.structure || null;
        renderLibModelOptions(libState.selectedItem, libState.lastStructure);
      }
    }
    drawLibPreviewCanvas();
  } finally {
    if (needMeshReload && libState.selectedId === item.id) loadingEl?.classList.add("hidden");
  }
}

function bindLibModelOptionHandlers() {
  $("#lib-shader-select")?.addEventListener("change", (e) => {
    const val = (e.target.value || "standard").toLowerCase();
    const item = libState.selectedItem;
    if (item) {
      item.shader_mode = val;
      const idx = libState.items.findIndex((x) => x.id === item.id);
      if (idx >= 0) libState.items[idx].shader_mode = val;
    }
    drawLibPreviewCanvas();
    reloadLibPreviewWithPatch({ shader_mode: val });
  });

  const normalizeAngle = (deg) => {
    let v = (Math.round((Number(deg) || 0) * 10) / 10) % 360;
    if (v > 180) v -= 360;
    if (v < -180) v += 360;
    return v;
  };
  const clampPitch = (deg) => Math.max(-90, Math.min(90, Math.round((Number(deg) || 0) * 10) / 10));
  // Reset preview camera to dead-on front (0° / 0°) when tweaking Front Direction
  // so what you see on screen is always the exact front view without camera offset.
  const resetPreviewCameraForFront = () => {
    libState.yaw = 0;
    libState.pitch = 0;
  };
  const applyFrontDelta = (deltaDeg) => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    resetPreviewCameraForFront();
    scheduleOrientSave(
      item,
      normalizeAngle(Number(item.front_yaw || 0) + deltaDeg),
      Number(item.front_pitch || 0),
      Number(item.front_roll || 0),
    );
  };
  $("#lib-orient-yaw")?.addEventListener("input", (e) => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    resetPreviewCameraForFront();
    const deg = normalizeAngle(e.target.value);
    const yawNum = $("#lib-orient-yaw-num");
    if (yawNum) yawNum.value = String(deg);
    scheduleOrientSave(item, deg, Number(item.front_pitch || 0), Number(item.front_roll || 0));
  });
  $("#lib-orient-yaw-num")?.addEventListener("input", (e) => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const raw = e.target.value;
    if (raw === "" || raw === "-") return;
    resetPreviewCameraForFront();
    const deg = normalizeAngle(raw);
    scheduleOrientSave(item, deg, Number(item.front_pitch || 0), Number(item.front_roll || 0));
  });
  $("#lib-orient-yaw-num")?.addEventListener("blur", () => {
    if (libState.selectedItem) _updateLibOrientLabel(libState.selectedItem);
  });
  $("#lib-orient-pitch")?.addEventListener("input", (e) => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    resetPreviewCameraForFront();
    const deg = clampPitch(e.target.value);
    const pitchNum = $("#lib-orient-pitch-num");
    if (pitchNum) pitchNum.value = String(deg);
    scheduleOrientSave(item, Number(item.front_yaw || 0), deg, Number(item.front_roll || 0));
  });
  $("#lib-orient-pitch-num")?.addEventListener("input", (e) => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const raw = e.target.value;
    if (raw === "" || raw === "-") return;
    resetPreviewCameraForFront();
    const deg = clampPitch(raw);
    scheduleOrientSave(item, Number(item.front_yaw || 0), deg, Number(item.front_roll || 0));
  });
  $("#lib-orient-pitch-num")?.addEventListener("blur", () => {
    if (libState.selectedItem) _updateLibOrientLabel(libState.selectedItem);
  });
  $("#lib-orient-roll")?.addEventListener("input", (e) => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    libState.showFloorGrid = true;
    _syncLibPreviewToolButtons();
    const deg = normalizeAngle(e.target.value);
    const rollNum = $("#lib-orient-roll-num");
    if (rollNum) rollNum.value = String(deg);
    scheduleOrientSave(item, Number(item.front_yaw || 0), Number(item.front_pitch || 0), deg);
  });
  $("#lib-orient-roll-num")?.addEventListener("input", (e) => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const raw = e.target.value;
    if (raw === "" || raw === "-") return;
    libState.showFloorGrid = true;
    _syncLibPreviewToolButtons();
    const deg = normalizeAngle(raw);
    scheduleOrientSave(item, Number(item.front_yaw || 0), Number(item.front_pitch || 0), deg);
  });
  $("#lib-orient-roll-num")?.addEventListener("blur", () => {
    if (libState.selectedItem) _updateLibOrientLabel(libState.selectedItem);
  });
  $("#btn-lib-rot-left")?.addEventListener("click", () => applyFrontDelta(-90));
  $("#btn-lib-level-reset")?.addEventListener("click", () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const snap = _levelUndo && _levelUndo.itemId === item.id ? _levelUndo : null;
    _levelUndo = null;
    const st = $("#lib-straighten-status");
    libState.showFloorGrid = true;
    _syncLibPreviewToolButtons();
    if (snap) {
      scheduleOrientSave(item, snap.yaw, snap.pitch, snap.roll);
      if (st) st.textContent = "Level undone ✓";
    } else {
      // No history (e.g. after a reload): identity floor rotation, keep the front direction
      scheduleOrientSave(item, Number(item.front_yaw || 0), 0, 0);
      if (st) st.textContent = "Level reset (pitch / roll 0°) ✓";
    }
  });
  $("#btn-lib-rot-reset")?.addEventListener("click", async () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const turned = [item.front_yaw, item.front_pitch, item.front_roll].some((a) => Number(a || 0) !== 0);
    if (turned && !(await confirmDialog({
      title: "Reset Orientation?",
      alertHtml: `The front direction and floor level of <b>${escapeHtml(item.name || item.id)}</b> will go back to 0°.`,
      okText: "Reset Orientation",
      danger: true,
    }))) return;
    if (libState.selectedItem?.id !== item.id) return;
    libState.yaw = 0;
    libState.pitch = 0;
    libState.zoom = 1;
    libState.panX = 0;
    libState.panY = 0;
    const st = $("#lib-straighten-status");
    if (st) st.textContent = "";
    scheduleOrientSave(item, 0, 0, 0);
  });
  $("#btn-lib-rot-right")?.addEventListener("click", () => applyFrontDelta(90));
  $("#btn-lib-rot-180")?.addEventListener("click", () => applyFrontDelta(180));
  $("#btn-lib-set-front")?.addEventListener("click", () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    // Exact 3D rotation composition: R_new = R_cam(yaw, pitch) * R_front(fy, fp, fr)
    const rCam = _frontRotRows(libState.yaw || 0, libState.pitch || 0, 0);
    const rCur = _frontRotRows(item.front_yaw || 0, item.front_pitch || 0, item.front_roll || 0);
    const eul = _eulerFromFrontRows(_mat3MulRows(rCam, rCur));
    libState.yaw = 0;
    libState.pitch = 0;
    scheduleOrientSave(item, eul.yaw, eul.pitch, eul.roll);
    const btn = $("#btn-lib-set-front");
    if (btn) {
      btn.classList.add("is-saved");
      const sp = btn.querySelector("span");
      if (sp) sp.textContent = "Front Saved ✓";
      setTimeout(() => {
        btn.classList.remove("is-saved");
        if (sp) sp.textContent = "Save View as Front";
      }, 1500);
    }
  });

  // ── Floor Straightener: Auto-Level Base & Interactive Horizon Line ──
  const toggleHorizonMode = () => {
    if (!libState.previewMesh) return;
    libState.horizonMode = !libState.horizonMode;
    libState.horizonDrag = null;
    if (libState.horizonMode) {
      libState.showFloorGrid = true;
    }
    _syncLibPreviewToolButtons();
    drawLibPreviewCanvas();
  };
  $("#btn-lib-tool-horizon")?.addEventListener("click", toggleHorizonMode);
  $("#btn-lib-draw-horizon")?.addEventListener("click", toggleHorizonMode);

  $("#btn-lib-tool-grid")?.addEventListener("click", () => {
    libState.showFloorGrid = !libState.showFloorGrid;
    _syncLibPreviewToolButtons();
    drawLibPreviewCanvas();
  });

  $("#btn-lib-tool-crop")?.addEventListener("click", () => {
    libState.showCropBox = !libState.showCropBox;
    if (libState.showCropBox) {
      libState.horizonMode = false;
      libState.horizonDrag = null;
    }
    _syncLibPreviewToolButtons();
    drawLibPreviewCanvas();
  });

  $("#btn-lib-auto-level")?.addEventListener("click", async () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    if (_orientPending && _orientPending.itemId === item.id) {
      await flushPendingOrientSave();
    }
    _levelUndoSnapshot(item);
    const btn = $("#btn-lib-auto-level");
    const st = $("#lib-straighten-status");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Leveling…";
    }
    if (st) st.textContent = "";
    try {
      const res = await fetch(`/api/library/${encodeURIComponent(item.id)}/auto-level`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          front_yaw: Number(item.front_yaw || 0),
          front_pitch: Number(item.front_pitch || 0),
          front_roll: Number(item.front_roll || 0),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Auto-level failed");
      const selected = libState.selectedId === item.id;
      if (data.found && data.item && !selected) {
        applyLibraryItem(data.item);
        refreshLibCardThumb(item.id, data.item.thumb_v || 1);
        _refreshHoloPreviewIfBound(item.id);
      } else if (!selected) {
        // nothing to show: the inspector is on another asset
      } else if (data.found && data.item) {
        applyLibraryItem(data.item);
        libState.showFloorGrid = true;
        _updateLibOrientLabel(data.item, "Leveled");
        _syncLibPreviewToolButtons();
        drawLibPreviewCanvas();
        refreshLibCardThumb(item.id, data.item.thumb_v || 1);
        _refreshHoloPreviewIfBound(item.id);
        if (st) {
          const deg = Number(data.corrected_deg || 0);
          st.textContent = deg < 0.2 ? "Already level ✓" : `Leveled ${deg.toFixed(1)}° ✓`;
        }
      } else if (st) {
        st.textContent = "No flat base found — use Draw Floor Line";
      }
    } catch (err) {
      if (st && libState.selectedId === item.id) st.textContent = err?.message || "Auto-level failed";
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Auto-Level Base";
      }
    }
  });

  // ── 3D Crop Box controls ──
  $("#btn-lib-crop-mode-clip")?.addEventListener("click", () => {
    libState.cropPreviewMode = "clip";
    _syncLibPreviewToolButtons();
    drawLibPreviewCanvas();
  });
  $("#btn-lib-crop-mode-ghost")?.addEventListener("click", () => {
    libState.cropPreviewMode = "ghost";
    _syncLibPreviewToolButtons();
    drawLibPreviewCanvas();
  });
  $("#btn-lib-crop-reset")?.addEventListener("click", () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    scheduleCropSave(item, null);
  });
  $("#btn-lib-crop-trim-base")?.addEventListener("click", () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const box = _normalizeCropBoxClient(item.crop_box);
    box.y_min = Math.min(box.y_max - 0.02, 0.15);
    libState.showCropBox = true;
    libState.showFloorGrid = true;
    _syncLibPreviewToolButtons();
    scheduleCropSave(item, box);
  });
  $("#btn-lib-crop-front-relief")?.addEventListener("click", () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const box = _normalizeCropBoxClient(item.crop_box);
    box.z_min = Math.min(box.z_max - 0.02, 0.5);
    libState.showCropBox = true;
    _syncLibPreviewToolButtons();
    scheduleCropSave(item, box);
  });

  for (const ax of ["x", "y", "z"]) {
    $(`#lib-crop-${ax}-min`)?.addEventListener("input", (e) => {
      e.target.setAttribute("aria-valuetext", `${e.target.value}%`);
      const item = libState.selectedItem;
      if (!item || item.kind !== "model") return;
      const box = _normalizeCropBoxClient(item.crop_box);
      const val = Math.max(0, Math.min(0.98, Number(e.target.value) / 100));
      box[`${ax}_min`] = Math.min(val, box[`${ax}_max`] - 0.02);
      libState.showCropBox = true;
      if (ax === "y") libState.showFloorGrid = true;
      _syncLibPreviewToolButtons();
      scheduleCropSave(item, box);
    });
    $(`#lib-crop-${ax}-max`)?.addEventListener("input", (e) => {
      e.target.setAttribute("aria-valuetext", `${e.target.value}%`);
      const item = libState.selectedItem;
      if (!item || item.kind !== "model") return;
      const box = _normalizeCropBoxClient(item.crop_box);
      const val = Math.max(0.02, Math.min(1, Number(e.target.value) / 100));
      box[`${ax}_max`] = Math.max(val, box[`${ax}_min`] + 0.02);
      libState.showCropBox = true;
      _syncLibPreviewToolButtons();
      scheduleCropSave(item, box);
    });
  }

  $("#lib-parts-filter")?.addEventListener("input", (e) => {
    const q = (e.target.value || "").trim().toLowerCase();
    document.querySelectorAll("#lib-parts-list .lib-part-item").forEach((row) => {
      const nm = (row.querySelector(".lib-part-name")?.textContent || "").toLowerCase();
      row.style.display = !q || nm.includes(q) ? "" : "none";
    });
  });

  let _poseScrubInFlight = false;
  let _poseScrubQueued = null;
  let _poseScrubTimer = null;

  async function _runFastPoseVertices(item, poseIndex, poseTime, persistAfter) {
    if (!item || item.kind !== "model" || !libState.previewMesh) {
      if (persistAfter) reloadLibPreviewWithPatch({ pose_index: poseIndex, pose_time: poseTime }, item);
      return;
    }
    if (_poseScrubInFlight) {
      _poseScrubQueued = { item, poseIndex, poseTime, persistAfter: Boolean(persistAfter || _poseScrubQueued?.persistAfter) };
      return;
    }
    _poseScrubInFlight = true;
    try {
      const res = await fetch(`/api/library/${encodeURIComponent(item.id)}/pose_vertices`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pose_index: poseIndex, pose_time: poseTime }),
      });
      const data = await res.json();
      if (
        res.ok &&
        data.ok &&
        data.vertices_b64 &&
        libState.selectedItem?.id === item.id &&
        libState.previewMesh &&
        data.vertex_count === libState.previewMesh.vertices.length
      ) {
        const bin = atob(data.vertices_b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const f32 = new Float32Array(bytes.buffer);
        const verts = libState.previewMesh.vertices;
        for (let i = 0, o = 0; i < verts.length; i++, o += 3) {
          verts[i][0] = f32[o];
          verts[i][1] = f32[o + 1];
          verts[i][2] = f32[o + 2];
        }
        libState.previewMesh._prep = null;
        if (_glHolo.meshKey === libState.previewMesh) _glHolo.meshKey = null;
        item.pose_index = poseIndex;
        item.pose_time = poseTime;
        drawLibPreviewCanvas();
        if (persistAfter) {
          // Persist pose & refresh thumbnail in background without reloading full mesh
          fetch(`/api/library/${encodeURIComponent(item.id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ pose_index: poseIndex, pose_time: poseTime }),
          })
            .then((r) => (r.ok ? r.json() : null))
            .then((d) => {
              if (!d?.item) return;
              const idx = libState.items.findIndex((x) => x.id === item.id);
              if (idx >= 0) libState.items[idx] = d.item;
              if (libState.selectedItem?.id === item.id) libState.selectedItem = d.item;
              const img = document.querySelector(`.lib-card[data-lib-id="${CSS.escape(item.id)}"] .lib-card-thumb img`);
              if (img) img.src = `/api/library/${encodeURIComponent(item.id)}/thumb?t=${Date.now()}`;
            })
            .catch(() => {});
        }
      } else if (persistAfter) {
        reloadLibPreviewWithPatch({ pose_index: poseIndex, pose_time: poseTime }, item);
      }
    } catch (_) {
      if (persistAfter) reloadLibPreviewWithPatch({ pose_index: poseIndex, pose_time: poseTime }, item);
    } finally {
      _poseScrubInFlight = false;
      if (_poseScrubQueued) {
        const next = _poseScrubQueued;
        _poseScrubQueued = null;
        _runFastPoseVertices(next.item, next.poseIndex, next.poseTime, next.persistAfter);
      }
    }
  }

  $("#lib-pose-select")?.addEventListener("change", (e) => {
    const item = libState.selectedItem;
    const poseIndex = Number(e.target.value || 0);
    const range = $("#lib-pose-time");
    if (range) range.value = "0";
    if ($("#lib-pose-time-val")) $("#lib-pose-time-val").textContent = "0%";
    _runFastPoseVertices(item, poseIndex, 0, true);
  });

  $("#lib-pose-time")?.addEventListener("input", (e) => {
    const v = $("#lib-pose-time-val");
    if (v) v.textContent = `${e.target.value}%`;
    const item = libState.selectedItem;
    const poseIndex = Number($("#lib-pose-select")?.value || 0);
    const poseTime = Number(e.target.value || 0) / 100;
    clearTimeout(_poseScrubTimer);
    _poseScrubTimer = setTimeout(() => {
      _runFastPoseVertices(item, poseIndex, poseTime, false);
    }, 90);
  });
  $("#lib-pose-time")?.addEventListener("change", (e) => {
    clearTimeout(_poseScrubTimer);
    const item = libState.selectedItem;
    const poseIndex = Number($("#lib-pose-select")?.value || 0);
    const poseTime = Number(e.target.value || 0) / 100;
    _runFastPoseVertices(item, poseIndex, poseTime, true);
  });

  $("#lib-parts-list")?.addEventListener("change", (e) => {
    const checks = $$("#lib-parts-list input[type='checkbox'][data-part-id]");
    const hidden = checks.filter((c) => !c.checked).map((c) => c.dataset.partId);
    if (hidden.length >= checks.length && checks.length > 0) {
      e.target.checked = true;
      toast("At least one part has to stay visible.");
      return;
    }
    reloadLibPreviewWithPatch({ hidden_parts: hidden });
  });

  $("#btn-lib-parts-all")?.addEventListener("click", () => {
    $$("#lib-parts-list input[type='checkbox']").forEach((c) => { c.checked = true; });
    reloadLibPreviewWithPatch({ hidden_parts: [] });
  });

  $("#btn-lib-parts-focus")?.addEventListener("click", () => {
    const checks = $$("#lib-parts-list input[type='checkbox'][data-part-id]");
    if (!checks.length) return;
    const hidden = checks.slice(1).map((c) => c.dataset.partId);
    checks.forEach((c, i) => { c.checked = i === 0; });
    reloadLibPreviewWithPatch({ hidden_parts: hidden });
  });
}

function bindLibCanvasInteractions() {
  const canvas = $("#lib-preview-canvas");
  if (!canvas) return;
  let drag = null;

  const hitTestCropHandle = (clientX, clientY) => {
    if (!libState.showCropBox || libState.horizonMode || !libState._cropScreenHandles?.length) return null;
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    for (const h of libState._cropScreenHandles) {
      if (!h.draggable) continue;
      if (Math.hypot(x - h.cssX, y - h.cssY) <= 14) return h;
    }
    return null;
  };

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && libState.horizonMode) {
      libState.horizonMode = false;
      libState.horizonDrag = null;
      _syncLibPreviewToolButtons();
      drawLibPreviewCanvas();
    }
  });

  canvas.addEventListener("contextmenu", (e) => {
    if (libState.previewMesh) e.preventDefault();
  });
  canvas.addEventListener("mousedown", (e) => {
    if (e.button === 1 && libState.previewMesh) e.preventDefault();
  });
  canvas.addEventListener("auxclick", (e) => {
    if (e.button === 1 && libState.previewMesh) e.preventDefault();
  });
  canvas.addEventListener("pointerdown", (e) => {
    if (!libState.previewMesh) return;
    const isPan = e.button === 2 || e.button === 1 || e.shiftKey;
    if (libState.horizonMode && !isPan) {
      const rect = canvas.getBoundingClientRect();
      const sx = e.clientX - rect.left;
      const sy = e.clientY - rect.top;
      libState.horizonDrag = { x0: sx, y0: sy, x1: sx, y1: sy };
      drag = { id: e.pointerId, mode: "horizon", rect };
      try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
      drawLibPreviewCanvas();
      return;
    }

    const hit = !isPan ? hitTestCropHandle(e.clientX, e.clientY) : null;
    if (hit && libState.selectedItem) {
      const box = _normalizeCropBoxClient(libState.selectedItem.crop_box);
      libState.activeHandle = hit.key;
      libState.hoverHandle = hit.key;
      drag = {
        id: e.pointerId,
        mode: "crop-handle",
        handle: hit,
        x: e.clientX,
        y: e.clientY,
        startBox: { ...box },
      };
      _syncLibPreviewToolButtons();
      try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
      drawLibPreviewCanvas();
      return;
    }

    if (isPan) e.preventDefault();
    drag = {
      id: e.pointerId,
      mode: isPan ? "pan" : "rotate",
      x: e.clientX,
      y: e.clientY,
      yaw: libState.yaw,
      pitch: libState.pitch,
      panX: libState.panX || 0,
      panY: libState.panY || 0,
    };
    canvas.classList.add("dragging");
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag) {
      if (libState.previewMesh && libState.showCropBox && !libState.horizonMode) {
        const hit = hitTestCropHandle(e.clientX, e.clientY);
        const nextKey = hit ? hit.key : null;
        if (nextKey !== libState.hoverHandle) {
          libState.hoverHandle = nextKey;
          _syncLibPreviewToolButtons();
          drawLibPreviewCanvas();
        }
      }
      return;
    }
    if (e.pointerId !== drag.id) return;

    if (drag.mode === "horizon") {
      const rect = canvas.getBoundingClientRect();
      libState.horizonDrag = {
        ...libState.horizonDrag,
        x1: e.clientX - rect.left,
        y1: e.clientY - rect.top,
      };
      drawLibPreviewCanvas();
      return;
    }

    if (drag.mode === "crop-handle") {
      const item = libState.selectedItem;
      if (!item) return;
      const dx = e.clientX - drag.x;
      const dy = e.clientY - drag.y;
      const h = drag.handle;
      const denom = h.axisCssX * h.axisCssX + h.axisCssY * h.axisCssY;
      if (denom > 1) {
        const deltaNorm = (dx * h.axisCssX + dy * h.axisCssY) / denom;
        const nextBox = { ...drag.startBox };
        const raw = drag.startBox[h.key] + deltaNorm;
        if (h.isMax) {
          nextBox[h.key] = Math.max(nextBox[`${h.axis}_min`] + 0.02, Math.min(1, raw));
        } else {
          nextBox[h.key] = Math.max(0, Math.min(nextBox[`${h.axis}_max`] - 0.02, raw));
        }
        scheduleCropSave(item, nextBox);
      }
      return;
    }

    const dx = e.clientX - drag.x;
    const dy = e.clientY - drag.y;
    if (drag.mode === "pan") {
      const z = Math.max(1, libState.zoom || 1);
      const maxPanX = Math.round(240 * z);
      const maxPanY = Math.round(240 * z);
      libState.panX = Math.max(-maxPanX, Math.min(maxPanX, drag.panX + dx));
      libState.panY = Math.max(-maxPanY, Math.min(maxPanY, drag.panY + dy));
    } else {
      libState.yaw = drag.yaw + dx * 0.6;
      libState.pitch = Math.max(-85, Math.min(85, drag.pitch + dy * 0.6));
    }
    drawLibPreviewCanvas();
  });
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    if (drag.mode === "horizon") {
      const hDrag = libState.horizonDrag;
      libState.horizonDrag = null;
      libState.horizonMode = false;
      const item = libState.selectedItem;
      if (item && hDrag && Math.hypot(hDrag.x1 - hDrag.x0, hDrag.y1 - hDrag.y0) >= 14) {
        const deg = _computeHorizonAngleDeg(hDrag);
        if (Math.abs(deg) >= 0.1) {
          // Rotate in camera view plane by +deg around +Z, mapped back to model orientation
          const rCam = _frontRotRows(libState.yaw || 0, libState.pitch || 0, 0);
          const rRoll = _frontRotRows(0, 0, deg);
          const rDelta = _mat3MulRows(_mat3TransposeRows(rCam), _mat3MulRows(rRoll, rCam));
          const rCur = _frontRotRows(item.front_yaw || 0, item.front_pitch || 0, item.front_roll || 0);
          const eul = _eulerFromFrontRows(_mat3MulRows(rDelta, rCur));
          _levelUndoSnapshot(item);
          scheduleOrientSave(item, eul.yaw, eul.pitch, eul.roll);
          const st = $("#lib-straighten-status");
          if (st) st.textContent = `Straightened ${Math.abs(deg).toFixed(1)}° ✓`;
        }
      }
      _syncLibPreviewToolButtons();
      drawLibPreviewCanvas();
    } else if (drag.mode === "crop-handle") {
      libState.activeHandle = null;
      _syncLibPreviewToolButtons();
      drawLibPreviewCanvas();
    } else {
      canvas.classList.remove("dragging");
    }
    drag = null;
  };
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
  canvas.addEventListener("pointerleave", () => {
    if (!drag && libState.hoverHandle) {
      libState.hoverHandle = null;
      _syncLibPreviewToolButtons();
      drawLibPreviewCanvas();
    }
  });
  const zoomBy = (factor) => {
    libState.zoom = Math.max(0.25, Math.min(8.0, (libState.zoom || 1.0) * factor));
    const maxPan = Math.round(240 * Math.max(1, libState.zoom));
    libState.panX = Math.max(-maxPan, Math.min(maxPan, libState.panX || 0));
    libState.panY = Math.max(-maxPan, Math.min(maxPan, libState.panY || 0));
    drawLibPreviewCanvas();
  };
  canvas.addEventListener("wheel", (e) => {
    // Plain wheel must keep scrolling the inspector pane; zoom needs Ctrl/Cmd (or trackpad pinch).
    if (!libState.previewMesh || !(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    zoomBy(e.deltaY < 0 ? 1.12 : 1 / 1.12);
  }, { passive: false });

  // Two fingers zoom; a second finger ends the one-finger drag.
  const fingers = new Map();
  let pinchDist = 0;
  const spread = () => { const [a, b] = [...fingers.values()]; return Math.hypot(a.x - b.x, a.y - b.y); };
  canvas.addEventListener("pointerdown", (e) => {
    if (e.pointerType !== "touch") return;
    fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (fingers.size !== 2) return;
    drag = null;
    libState.activeHandle = null;
    canvas.classList.remove("dragging");
    pinchDist = spread();
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!fingers.has(e.pointerId)) return;
    fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (fingers.size !== 2 || !libState.previewMesh) return;
    const dist = spread();
    if (pinchDist > 0 && dist > 0) zoomBy(dist / pinchDist);
    pinchDist = dist;
  });
  const lift = (e) => fingers.delete(e.pointerId);
  canvas.addEventListener("pointerup", lift);
  canvas.addEventListener("pointercancel", lift);

  $("#btn-lib-view-reset")?.addEventListener("click", () => {
    libState.yaw = 0;
    libState.pitch = 0;
    libState.zoom = 1.0;
    libState.panX = 0;
    libState.panY = 0;
    drawLibPreviewCanvas();
  });
}

function isSketchfabItem(it) {
  return (
    String(it.source || "").toLowerCase() === "sketchfab" ||
    String(it.source_url || "").toLowerCase().includes("sketchfab.com") ||
    (it.tags || []).some((t) => String(t).toLowerCase() === "sketchfab")
  );
}

function getLibraryKindBadge(it) {
  if (!it) return { label: "Asset", short: "asset", icon: "i-library" };
  const k = it.kind || "";
  if (k === "model") {
    if (it.is_splat) return { label: "3D Gaussian Splat", short: "3DGS", icon: "i-sparkle" };
    return { label: "3D Model", short: String(it.format || "3D").toUpperCase(), icon: "i-cube" };
  }
  if (k === "image" && it.has_depth) return { label: "Photo + Depth", short: "DEPTH", icon: "i-layers" };
  if (k === "image") return { label: "Image", short: String(it.format || "IMG").toUpperCase(), icon: "i-image" };
  if (k === "tilt_set") {
    const n = it.frame_count || (it.frames_relpaths || []).length || 1;
    return { label: `Tilt Set (${n})`, short: `TILT ×${n}`, icon: "i-layers" };
  }
  if (k === "stereo") {
    const isLr = it.stereo_layout === "lr";
    return { label: isLr ? "Stereo L+R" : "Stereo SBS", short: isLr ? "L+R" : "SBS", icon: "i-cube" };
  }
  if (k === "frames") {
    const n = it.frame_count || (it.frames_relpaths || []).length || 2;
    return { label: `Multi-Angle (${n})`, short: `${n} VIEWS`, icon: "i-layers" };
  }
  if (k === "video") return { label: "Animation", short: String(it.format || "ANIM").toUpperCase(), icon: "i-film" };
  return { label: k || "Asset", short: String(it.format || k || "FILE").toUpperCase(), icon: "i-library" };
}

function matchesLibraryFilter(it, filterKind) {
  if (!filterKind || filterKind === "all") return true;
  if (filterKind === "sketchfab") return isSketchfabItem(it);
  if (filterKind === "sample") {
    return Boolean(it.builtin) || (it.tags || []).some((t) => String(t).toLowerCase() === "sample");
  }
  if (filterKind === "depth") return it.kind === "image" && Boolean(it.has_depth);
  if (filterKind === "hologram3d") {
    return ["model", "stereo", "frames"].includes(it.kind) || (it.kind === "image" && Boolean(it.has_depth));
  }
  if (filterKind === "tilt") return it.kind === "tilt_set" || it.kind === "image";
  return it.kind === filterKind;
}

function getLibrarySubfileUrls(item) {
  if (!item) return [];
  const t = Math.round(item.updated_at || 0);
  const id = encodeURIComponent(item.id);
  if (item.kind === "tilt_set" || item.kind === "frames") {
    return (item.frames_relpaths || []).map((rel, idx) => ({
      label: item.kind === "tilt_set" ? `Angle ${idx + 1}` : `View ${idx + 1}`,
      url: `/api/library/${id}/file/${encodeURIComponent(rel)}?t=${t}`,
    }));
  }
  if (item.kind === "stereo") {
    if (item.stereo_layout === "lr" && item.left_relpath && item.right_relpath) {
      return [
        { label: "Left Eye", url: `/api/library/${id}/file/${encodeURIComponent(item.left_relpath)}?t=${t}` },
        { label: "Right Eye", url: `/api/library/${id}/file/${encodeURIComponent(item.right_relpath)}?t=${t}` },
      ];
    }
    return [{ label: "SBS Image", url: `/api/library/${id}/asset?t=${t}` }];
  }
  return [];
}

function renderMiniFrameStrip(container, item) {
  if (!container) return;
  const frames = getLibrarySubfileUrls(item);
  if (frames.length <= 1) {
    container.innerHTML = "";
    container.classList.add("hidden");
    return;
  }
  container.classList.remove("hidden");
  container.innerHTML = frames.map((f) => `
    <div class="mini-frame-thumb" title="${escapeHtml(f.label)}">
      <img src="${escapeHtml(f.url)}" alt="${escapeHtml(f.label)}" loading="lazy" decoding="async" />
      <span>${escapeHtml(f.label)}</span>
    </div>
  `).join("");
}

const LIB_FILTER_NAMES = {
  model: "3D Models", image: "Images", depth: "Photo + Depth", tilt_set: "Tilt Sets",
  stereo: "Stereo", frames: "Multi-Angle", video: "Animations", sample: "Samples",
};

function renderLibraryGrid() {
  const grid = $("#lib-grid");
  if (!grid) return;
  const q = libState.query.trim().toLowerCase();
  const filtered = libState.items.filter((it) => {
    if (!matchesLibraryFilter(it, libState.kind)) return false;
    if (!q) return true;
    const hay = [it.name, it.author, it.format, it.kind, it.source, ...(it.tags || [])].join(" ").toLowerCase();
    return hay.includes(q);
  });
  const countEl = $("#lib-asset-count");
  if (countEl) countEl.textContent = filtered.length === libState.items.length ? String(filtered.length) : `${filtered.length} of ${libState.items.length}`;
  $$("#lib-kind-filters .pillb").forEach((pill) => {
    const n = libState.items.filter((it) => matchesLibraryFilter(it, pill.dataset.kind)).length;
    const b = pill.querySelector("b") || pill.appendChild(document.createElement("b"));
    b.textContent = String(n);
  });
  if (!filtered.length) {
    if (!libState.items.length) {
      grid.innerHTML = `<div class="lib-grid-empty muted">Library is empty. Add a file in the form above, or use the Sketchfab userscript.</div>`;
      return;
    }
    const where = libState.kind === "all" ? "" : ` in ${LIB_FILTER_NAMES[libState.kind] || libState.kind}`;
    const what = libState.query.trim() ? `No assets match "${libState.query.trim()}"${where}.` : `No assets${where}.`;
    grid.innerHTML = `<div class="lib-grid-empty muted">${escapeHtml(what)} <button type="button" class="btn secondary small" data-lib-clear>Clear Search and Filters</button></div>`;
    return;
  }
  grid.innerHTML = filtered.map((it) => {
    const active = it.id === libState.selectedId ? " active" : "";
    const thumbUrl = it.has_thumb ? `/api/library/${encodeURIComponent(it.id)}/thumb?t=${Math.round(Number(it.updated_at) || 0)}&v=${Number(it.thumb_v) || 1}` : "";
    const profCount = Array.isArray(it.profiles) ? it.profiles.length : 0;
    const kb = getLibraryKindBadge(it);
    const unit = { tilt_set: "angle", frames: "view", video: "frame" }[it.kind];
    const sub = it.is_splat
      ? `${Number(it.splat_count || it.face_count || 0).toLocaleString()} splats`
      : it.face_count
        ? `${Number(it.face_count).toLocaleString()} triangles`
        : (it.kind === "image" && it.has_depth)
          ? "Photo + Depth"
          : unit && it.frame_count ? `${it.frame_count} ${unit}${it.frame_count === 1 ? "" : "s"}` : (it.author || kb.label);
    const fromSketchfab = isSketchfabItem(it);
    const isSample = Boolean(it.builtin);
    const fromAi = it.source === "ai";
    const fromOtherUrl = !fromSketchfab && !isSample && !fromAi && it.source && it.source !== "upload";
    const sourceBadge = isSample
      ? `<span class="lib-card-source is-sample" title="Built-in sample asset (read-only)">Sample</span>`
      : fromAi
        ? `<span class="lib-card-source is-ai" title="Generated with BYOK AI">AI</span>`
        : fromSketchfab
          ? `<span class="lib-card-source" title="Imported from Sketchfab">Sketchfab</span>`
          : (fromOtherUrl ? `<span class="lib-card-source source-url" title="Imported via URL">Imported</span>` : "");
    return `
      <div class="lib-card${active}" data-lib-id="${escapeHtml(it.id)}" role="button" tabindex="0" aria-pressed="${active ? "true" : "false"}">
        <div class="lib-card-thumb">
          ${thumbUrl ? `<img src="${escapeHtml(thumbUrl)}" alt="" loading="lazy" decoding="async" />` : `<span class="muted">${escapeHtml(kb.short)}</span>`}
          <span class="lib-card-fmt">${escapeHtml(kb.short)}</span>
          ${sourceBadge}
          ${profCount ? `<span class="lib-card-prof-count">${profCount} profile${profCount > 1 ? "s" : ""}</span>` : ""}
        </div>
        <div class="lib-card-body">
          <div class="lib-card-title" title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</div>
          <div class="lib-card-sub">${escapeHtml(sub)}</div>
        </div>
      </div>
    `;
  }).join("");
}

// On narrow screens the inspector is below the whole grid, so a tap has to scroll to it.
function openLibraryCard(itemId) {
  selectLibraryItem(itemId);
  if (window.matchMedia?.("(max-width: 860px)").matches) {
    $("#lib-inspector-card")?.scrollIntoView({ behavior: scrollBehavior(), block: "start" });
  }
}

function clearLibraryFilters() {
  libState.query = "";
  if ($("#lib-search")) $("#lib-search").value = "";
  $('#lib-kind-filters .pillb[data-kind="all"]')?.click();
}

function getUnoptimizedModels() {
  const budget = Math.max(15000, Math.min(250000, Number(appSettings.model_optimize_budget || 80000)));
  const limit = Math.round(budget * 1.05);
  return (libState.items || []).filter((it) => it.kind === "model" && !it.builtin && Number(it.face_count || 0) > limit);
}

function updateOptimizeAllButton() {
  const btn = $("#btn-lib-optimize-all");
  if (!btn) return;
  const over = getUnoptimizedModels();
  if (over.length > 1) {
    const budgetK = `${Math.round(Number(appSettings.model_optimize_budget || 80000) / 1000)}k`;
    btn.classList.remove("hidden");
    const sp = btn.querySelector("span");
    if (sp && !btn.disabled) sp.textContent = `Optimize All (${over.length})`;
    btn.title = `${over.length} models are above the ${budgetK} triangle budget — click to batch-optimize them`;
  } else {
    btn.classList.add("hidden");
  }
}

async function loadLibrary(selectId = null) {
  try {
    const res = await fetch("/api/library");
    if (!res.ok) return showLibraryLoadError();
    const data = await res.json();
    libState.items = data.items || [];
    renderLibraryGrid();
    updateOptimizeAllButton();
    // Auto-expand import drawer only when library is completely empty
    if (!libState.items.length) {
      $("#form-library-import")?.classList.remove("hidden");
      syncLibImportToggle();
    }
    const targetId = selectId || libState.selectedId;
    if (targetId && libState.items.some((x) => x.id === targetId)) {
      selectLibraryItem(targetId);
    } else if (!libState.selectedId && libState.items.length) {
      selectLibraryItem(libState.items[0].id);
    }
  } catch (_) {
    showLibraryLoadError();
  }
}

// Assets already on screen stay; only an empty grid turns into the error.
function showLibraryLoadError() {
  const grid = $("#lib-grid");
  if (!grid || libState.items.length) return;
  grid.innerHTML = `<div class="lib-grid-empty muted">Could not load the library. <button type="button" class="btn secondary small" data-lib-retry>Retry</button></div>`;
}

// The open asset was renamed or retagged elsewhere (an assistant, another tab): show it, keeping typed edits.
function syncSelectedMeta(items) {
  const sel = libState.selectedItem;
  const it = sel && items.find((x) => x.id === sel.id);
  if (!it) return;
  sel.name = it.name;
  sel.tags = it.tags;
  const draft = libMetaDrafts.get(sel.id) || {};
  const nameInput = $("#lib-edit-name");
  const tagsInput = $("#lib-edit-tags");
  $("#lib-inspector-title").textContent = it.name;
  if (nameInput && draft.name === undefined) nameInput.value = it.name || "";
  if (tagsInput && draft.tags === undefined) tagsInput.value = (it.tags || []).join(", ");
  updateLibMetaDirtyState();
}

// Models can arrive from outside this tab (the Sketchfab userscript), so watch
// for them while the library is on screen. Only a changed list, name or tag is re-rendered,
// which leaves the open preview and any typed edits alone.
async function pollLibrary() {
  if (document.hidden || !$("#tab-library")?.classList.contains("active")) return;
  try {
    const res = await fetch("/api/library");
    if (!res.ok) return;
    const items = (await res.json()).items || [];
    const idKey = (list) => list.map((x) => x.id).join();
    const metaKey = (list) => JSON.stringify(list.map((x) => [x.id, x.name, x.tags]));
    const metaChanged = metaKey(items) !== metaKey(libState.items);
    if (metaChanged) syncSelectedMeta(items);
    if (idKey(items) !== idKey(libState.items)) {
      libState.items = items;
      renderLibraryGrid();
      if (!items.some((x) => x.id === libState.selectedId) && items.length) selectLibraryItem(items[0].id);
      return;
    }
    // Refresh only cards whose thumbnail version or timestamp updated (e.g. background thumb upgrade).
    const prevById = new Map(libState.items.map((x) => [x.id, x]));
    libState.items = items;
    if (metaChanged) return renderLibraryGrid();
    for (const it of items) {
      const prev = prevById.get(it.id);
      if (!prev) continue;
      if (it.has_thumb && (it.thumb_v !== prev.thumb_v || Math.round(it.updated_at || 0) !== Math.round(prev.updated_at || 0))) {
        const card = $(`#lib-grid .lib-card[data-lib-id="${CSS.escape(it.id)}"]`);
        const img = card?.querySelector(".lib-card-thumb img");
        if (img) img.src = `/api/library/${encodeURIComponent(it.id)}/thumb?t=${Math.round(Number(it.updated_at) || 0)}&v=${Number(it.thumb_v) || 1}`;
      }
    }
  } catch (_) {}
}
setInterval(pollLibrary, 3000);
document.addEventListener("visibilitychange", pollLibrary);

function formatProfileSummary(prof) {
  const p = prof.params || {};
  const parts = [];
  if (p.views) parts.push(`${p.views} views`);
  if (p.turn !== undefined) parts.push(`turn ${p.turn}°`);
  if (p.yaw !== undefined && Number(p.yaw) !== 0) parts.push(`yaw ${p.yaw}°`);
  if (p.pitch !== undefined && Number(p.pitch) !== 0) parts.push(`pitch ${p.pitch}°`);
  if (p.zoom !== undefined && Number(p.zoom) !== 1) parts.push(`${p.zoom}×`);
  if (p.patterns) parts.push(p.patterns);
  if (p.preset) parts.push(p.preset);
  return parts.join(" · ") || `${prof.target_tab} / ${prof.mode}`;
}

function renderLibraryOutcomes(item) {
  const box = $("#lib-outcomes-list");
  const countEl = $("#lib-outcomes-count");
  if (!box) return;
  const outcomes = item.burn_outcomes || [];
  if (countEl) countEl.textContent = String(outcomes.length);
  countEl?.classList.toggle("hidden", !outcomes.length);
  box.closest(".isec")?.querySelector(".hint")?.classList.toggle("hidden", !outcomes.length);
  if (!outcomes.length) {
    box.innerHTML = `<div class="muted" style="font-size:var(--fs)">No burns linked yet.</div>
      <button type="button" class="btn secondary small" data-open-batches>Open Batches <svg class="ico ico-sm ico-go"><use href="#i-go"/></svg></button>`;
    box.querySelector("[data-open-batches]")?.addEventListener("click", () => switchTab("batches"));
    return;
  }
  const dotMap = { good: "ok", void: "err", calibration: "cal", bad: "warn" };
  const labelMap = { good: "Good", void: "Void", calibration: "Calibration", bad: "Bad Holo" };
  box.innerHTML = outcomes.map((o) => {
    const dt = o.ts ? new Date(o.ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
    const out = o.outcome || "void";
    return `<div class="lib-outcome-row" data-jump-batch="${escapeHtml(o.batch_id || "")}" role="button" tabindex="0" title="View in Batches tab">
      <span class="dot ${dotMap[out] || "err"}" aria-hidden="true"></span>
      <div class="lib-outcome-main">
        <div class="lib-outcome-label">${escapeHtml(o.label || "Disc")}</div>
        <div class="lib-outcome-sub">[${escapeHtml(o.batch_id || "")}] ${escapeHtml(dt)}</div>
      </div>
      <span class="badge ${out === "good" ? "ok" : out === "bad" ? "warn" : ""}">${escapeHtml(labelMap[out] || out)}</span>
    </div>`;
  }).join("");
  box.querySelectorAll(".lib-outcome-row[data-jump-batch]").forEach((row) => {
    row.addEventListener("keydown", (e) => {
      if (e.target !== row || (e.key !== "Enter" && e.key !== " ")) return;
      e.preventDefault();
      row.click();
    });
    row.addEventListener("click", async () => {
      const bid = row.dataset.jumpBatch;
      if (bid) {
        const fd = new FormData();
        fd.append("batch_id", bid);
        await fetch("/api/batches/select", { method: "POST", body: fd });
      }
      switchTab("batches");
      await loadBatch();
    });
  });
}

const libLoadsInto3D = (item) => ["model", "stereo", "frames"].includes(item.kind) || (item.kind === "image" && Boolean(item.has_depth));

// A profile holds what the 3D Hologram tab has now, so it can only be saved for the asset that tab holds.
function syncLibProfileAdd(item = libState.selectedItem) {
  const panel = $("#lib-profiles-panel");
  if (!panel || !item) return;
  const eligible = libLoadsInto3D(item);
  panel.closest(".lib-isec-profiles")?.classList.toggle("hidden", !eligible && !(item.profiles || []).length);
  $(".lib-profile-add")?.classList.toggle("hidden", !eligible);
  const bound = $("#holo-library-item-id")?.value === item.id;
  const btn = $("#btn-lib-save-current-profile");
  if (btn) btn.disabled = !bound;
  const reason = $("#lib-profile-save-reason");
  if (reason) {
    reason.textContent = bound
      ? "Saves what is set on the 3D Hologram tab now, under this asset."
      : "To save settings, load this asset in 3D Hologram first.";
    reason.classList.toggle("hidden", !eligible);
  }
}

function renderLibraryProfiles(item) {
  syncLibProfileAdd(item);
  const box = $("#lib-profiles-list");
  if (!box) return;
  const profiles = item.profiles || [];
  const profStatus = $("#lib-profiles-status");
  if (profStatus) profStatus.textContent = profiles.length ? `${profiles.length} profile${profiles.length === 1 ? "" : "s"}` : "No profiles";
  if (!profiles.length) {
    box.innerHTML = `<div class="muted" style="font-size:var(--fs)">No saved profiles yet.</div>`;
    return;
  }
  box.innerHTML = profiles.map((prof) => `
    <div class="lib-profile-row" data-prof-id="${escapeHtml(prof.id)}">
      <div class="lib-profile-info">
        <div class="lib-profile-name">${escapeHtml(prof.name)}</div>
        <div class="lib-profile-params">${escapeHtml(formatProfileSummary(prof))}</div>
      </div>
      <div class="btn-row">
        <button type="button" class="btn secondary small" data-load-prof="${escapeHtml(prof.id)}">Load with Profile</button>
        <button type="button" class="icon-btn" data-del-prof="${escapeHtml(prof.id)}" title="Delete profile" aria-label="Delete profile"><svg class="ico ico-sm" aria-hidden="true"><use href="#i-x"/></svg></button>
      </div>
    </div>
  `).join("");
}

function updateLibMetaDirtyState() {
  const btn = $("#btn-lib-save-meta");
  if (!btn || !libState.selectedItem) return;
  const origName = (libState.selectedItem.name || "").trim();
  const origTags = (libState.selectedItem.tags || []).join(", ").trim();
  const curName = ($("#lib-edit-name")?.value || "").trim();
  const curTags = ($("#lib-edit-tags")?.value || "").trim();
  const dirty = curName !== origName || curTags !== origTags;
  const draft = {};
  if (curName !== origName) draft.name = $("#lib-edit-name")?.value || "";
  if (curTags !== origTags) draft.tags = $("#lib-edit-tags")?.value || "";
  if (dirty) libMetaDrafts.set(libState.selectedItem.id, draft);
  else libMetaDrafts.delete(libState.selectedItem.id);
  btn.classList.toggle("is-dirty", dirty);
  btn.classList.remove("is-saved");
  btn.disabled = !dirty || Boolean(libState.selectedItem.builtin);
  const sp = btn.querySelector("span");
  if (sp) sp.textContent = "Save Info";
}

function syncLibDepthButtons(item = libState.selectedItem) {
  const has = Boolean(item?.has_depth);
  const ai = $("#btn-lib-depth-generate span");
  if (ai) ai.textContent = has ? "Replace with AI Depth" : "AI Depth";
  const upload = $("#lib-depth-upload-label");
  if (upload) upload.textContent = has ? "Replace with Upload" : "Upload Custom Depth";
}

// An uploaded map cannot be made again, so replacing one is confirmed.
async function confirmDepthReplace(item) {
  if (!item.has_depth || item.depth_engine !== "custom") return true;
  return confirmDialog({
    title: "Replace Depth Map?",
    alertHtml: `The current depth map of <b>${escapeHtml(item.name || item.id)}</b> will be deleted.`,
    details: "It was uploaded, so it cannot be made again.",
    okText: "Replace",
    danger: true,
  });
}

function updateLibDepthSliderValues() {
  ["contrast", "near", "far"].forEach((k) => {
    if ($(`#lib-depth-${k}-val`) && $(`#lib-depth-${k}`)) $(`#lib-depth-${k}-val`).textContent = Number($(`#lib-depth-${k}`).value).toFixed(2);
  });
  if ($("#lib-depth-smooth-val") && $("#lib-depth-smooth")) $("#lib-depth-smooth-val").textContent = `${Number($("#lib-depth-smooth").value).toFixed(1)} px`;
}

function resetLibDepthTuning() {
  Object.entries({ contrast: "1.15", near: "0", far: "1", smooth: "1.0" }).forEach(([k, v]) => {
    const el = $(`#lib-depth-${k}`);
    if (el) el.value = v;
  });
  updateLibDepthSliderValues();
}

function renderLibImageAndCompoundPanels(item) {
  syncLibDepthButtons(item);
  const imgPanel = $("#lib-image-options");
  const compPanel = $("#lib-compound-options");
  const isBuiltin = Boolean(item?.builtin);

  if (!item || item.kind !== "image") {
    imgPanel?.classList.add("hidden");
  } else {
    imgPanel?.classList.remove("hidden");
    const hasDepth = Boolean(item.has_depth && item.depth_relpath);
    const badge = $("#lib-depth-status-badge");
    if (badge) {
      badge.textContent = hasDepth ? "3D Ready" : "2D Only";
      badge.classList.toggle("ok", hasDepth);
      badge.classList.toggle("holo", hasDepth);
    }
    const prevWrap = $("#lib-depth-preview-wrap");
    const prevImg = $("#lib-depth-preview-img");
    const engNote = $("#lib-depth-engine-note");
    const invChk = $("#lib-depth-invert-chk");
    const remBtn = $("#btn-lib-depth-remove");
    const controls = $("#lib-depth-controls");
    const roNote = $("#lib-depth-readonly-note");
    const statusTxt = $("#lib-depth-action-status");
    if (statusTxt) statusTxt.textContent = "";

    if (hasDepth) {
      prevWrap?.classList.remove("hidden");
      if (prevImg) {
        prevImg.src = `/api/library/${encodeURIComponent(item.id)}/file/${encodeURIComponent(item.depth_relpath)}?t=${Math.round(item.updated_at || Date.now())}`;
      }
      if (engNote) {
        const eng = item.depth_engine ? ` (${item.depth_engine})` : "";
        engNote.textContent = `Depth attached${eng} · Ready for 3D Hologram`;
      }
      if (invChk) {
        invChk.checked = Boolean(item.depth_invert);
        invChk.disabled = isBuiltin;
      }
      remBtn?.classList.toggle("hidden", isBuiltin);
    } else {
      prevWrap?.classList.add("hidden");
      remBtn?.classList.add("hidden");
    }
    controls?.classList.toggle("hidden", isBuiltin);
    roNote?.classList.toggle("hidden", !isBuiltin);
  }

  if (!item || !["tilt_set", "stereo", "frames"].includes(item.kind)) {
    compPanel?.classList.add("hidden");
  } else {
    compPanel?.classList.remove("hidden");
    const eyebrow = $("#lib-compound-eyebrow");
    const title = $("#lib-compound-title");
    const strip = $("#lib-compound-strip");
    const sbsOpts = $("#lib-stereo-sbs-opts");
    if (eyebrow) eyebrow.textContent = item.kind === "stereo" ? "Stereo Setup" : (item.kind === "tilt_set" ? "Tilt Angles" : "Multi-Angle Views");
    if (title) title.textContent = item.kind === "stereo" && item.stereo_layout === "sbs" ? "Side-by-side image." : "Click a frame to see it large.";

    const frames = getLibrarySubfileUrls(item);
    if (strip) {
      if (frames.length) {
        strip.innerHTML = frames.map((f, idx) => `
          <button type="button" class="lib-strip-item${idx === 0 ? " active" : ""}" data-strip-url="${escapeHtml(f.url)}">
            <img src="${escapeHtml(f.url)}" alt="${escapeHtml(f.label)}" loading="lazy" decoding="async" />
            <span>${escapeHtml(f.label)}</span>
          </button>
        `).join("");
      } else {
        strip.innerHTML = "";
      }
    }
    const isSbs = item.kind === "stereo" && item.stereo_layout !== "lr";
    sbsOpts?.classList.toggle("hidden", !isSbs);
    if (isSbs) {
      const sq = $("#lib-stereo-squeezed");
      const cr = $("#lib-stereo-cross-eyed");
      if (sq) { sq.checked = Boolean(item.squeezed); sq.disabled = isBuiltin; }
      if (cr) { cr.checked = Boolean(item.cross_eyed); cr.disabled = isBuiltin; }
      $("#lib-stereo-readonly-note")?.classList.toggle("hidden", !isBuiltin);
    }
  }
}

// Store a fresh copy of an item from the server. The inspector's selection changes only when that item is still the
// selected one: the owner may have clicked another asset while the request ran. Returns true when it is still selected.
function applyLibraryItem(updated) {
  const idx = libState.items.findIndex((x) => x.id === updated.id);
  if (idx >= 0) libState.items[idx] = updated;
  if (libState.selectedId !== updated.id) return false;
  libState.selectedItem = updated;
  return true;
}

// Unsaved name and tags per asset id: kept while the owner looks at another asset or a finished job selects one.
const libMetaDrafts = new Map();

async function selectLibraryItem(itemId, { openCropBox = false } = {}) {
  const prevId = libState.selectedId;
  if (_orientPending && _orientPending.itemId !== itemId) {
    flushPendingOrientSave();
  }
  if (_cropPending && _cropPending.itemId !== itemId) {
    flushPendingCropSave();
  }
  libState.selectedId = itemId;
  if (prevId && prevId !== itemId) {
    resetLibDepthTuning();
    const inspBody = $("#lib-inspector-card .insp-body");
    if (inspBody) inspBody.scrollTop = 0;
  }
  // Toggle the highlight in place: rebuilding the grid recreates every <img>,
  // which flashes alt text (Firefox) while the thumbnails reload.
  const cards = document.querySelectorAll("#lib-grid .lib-card");
  if (cards.length) {
    cards.forEach((c) => {
      const on = c.dataset.libId === itemId;
      c.classList.toggle("active", on);
      c.setAttribute("aria-pressed", String(on));
    });
  } else renderLibraryGrid();
  const item = libState.items.find((x) => x.id === itemId);
  if (!item) return;
  libState.selectedItem = item;
  libState.yaw = 0;
  libState.pitch = 0;
  libState.zoom = 1.0;

  const isBuiltin = Boolean(item.builtin);
  const kb = getLibraryKindBadge(item);
  $("#lib-inspector-title").textContent = item.name;
  $("#lib-inspector-body")?.classList.remove("hidden");
  $("#lib-insp-foot")?.classList.remove("hidden");
  $("#lib-preview-empty")?.classList.add("hidden");

  const nameInput = $("#lib-edit-name");
  const tagsInput = $("#lib-edit-tags");
  const saveBtn = $("#btn-lib-save-meta");
  const delBtn = $("#btn-lib-delete");
  const draft = libMetaDrafts.get(item.id) || {};
  if (nameInput) { nameInput.value = draft.name ?? (item.name || ""); nameInput.disabled = isBuiltin; }
  if (tagsInput) { tagsInput.value = draft.tags ?? (item.tags || []).join(", "); tagsInput.disabled = isBuiltin; }
  if (saveBtn) {
    saveBtn.closest(".lib-secondary-actions")?.classList.toggle("hidden", isBuiltin);
    saveBtn.title = isBuiltin ? "Built-in sample assets are read-only" : "Save asset name and tags";
  }
  if (delBtn) {
    delBtn.disabled = isBuiltin;
    delBtn.closest(".isec")?.classList.toggle("hidden", isBuiltin);
    delBtn.title = isBuiltin ? "Built-in sample assets cannot be deleted" : "Delete asset from library";
  }

  // Smart Load in Create button label
  const loadBtnSpan = $("#btn-lib-load-model span");
  if (loadBtnSpan) {
    if (libLoadsInto3D(item)) {
      loadBtnSpan.textContent = "Load in 3D Hologram";
    } else if (item.kind === "video") {
      loadBtnSpan.textContent = "Load in Zoetrope";
    } else {
      loadBtnSpan.textContent = "Load in Tilt";
    }
  }
  $("#btn-lib-load-tilt")?.classList.toggle("hidden", !(item.kind === "image" && item.has_depth));
  $("#btn-lib-load-2d")?.classList.toggle("hidden", item.kind !== "image");

  updateLibMetaDirtyState();
  renderLibModelOptions(item, null);
  renderLibImageAndCompoundPanels(item);

  const fromSketchfab = isSketchfabItem(item);
  const isImported = !isBuiltin && (Boolean(item.imported) || fromSketchfab || (item.source && item.source !== "upload"));
  const sourceLabel = fromSketchfab ? "View on Sketchfab ↗" : "View Source ↗";
  const metaParts = [
    `<span class="lib-meta-kind">${escapeHtml(kb.label)}</span>`,
    item.face_count ? `<span>${item.face_count.toLocaleString()} ${item.is_splat ? "splats" : "tris"}</span>` : "",
    item.has_colors ? `<span>Textured</span>` : "",
    isBuiltin ? `<span title="Built-in sample asset (read-only)">Sample (read-only)</span>` : "",
    isImported ? `<span>Imported${fromSketchfab ? " from Sketchfab" : ""}</span>` : (!isBuiltin && item.source ? `<span>${escapeHtml(item.source.charAt(0).toUpperCase() + item.source.slice(1))}</span>` : ""),
    item.author ? `<span>by ${escapeHtml(item.author)}</span>` : "",
    /^https?:\/\//i.test(item.source_url || "") ? `<a class="lib-source-link" href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener">${sourceLabel}</a>` : "",
  ].filter(Boolean);
  const pills = metaParts.join('<span class="lib-meta-sep" aria-hidden="true">·</span>');
  $("#lib-meta-pills").innerHTML = pills;
  renderLibraryProfiles(item);
  renderLibraryOutcomes(item);

  const canvas = $("#lib-preview-canvas");
  const img = $("#lib-preview-img");
  const loadingEl = $("#lib-preview-loading");
  const hudEl = $("#lib-preview-hud");
  const toolbarEl = $("#lib-preview-toolbar");
  const errEl = $("#lib-preview-error");
  const errTxt = $("#lib-preview-error-text");
  errEl?.classList.add("hidden");
  libState.lastStructure = null;
  libState.yaw = 0;
  libState.pitch = 0;
  libState.zoom = 1.0;
  libState.panX = 0;
  libState.panY = 0;
  libState.horizonMode = false;
  libState.horizonDrag = null;
  libState.hoverHandle = null;
  libState.activeHandle = null;
  // Neutral by default (orbit only). Crop handles show only when the Crop Box tool is chosen
  // (or the user arrives via "Edit crop"); an existing crop no longer forces the tool on.
  libState.showCropBox = Boolean(openCropBox);
  if (openCropBox) _setSetupPanelOpen("crop", true);
  libState.showFloorGrid = Boolean(openCropBox || Math.abs(Number(item.front_roll || 0)) >= 0.1);
  const st = $("#lib-straighten-status");
  if (st) st.textContent = "";
  _syncLibPreviewToolButtons();

  $("#lib-preview-stage")?.classList.remove("is-frame-set");
  if (item.kind === "model") {
    libState.previewMesh = null;
    canvas?.classList.add("hidden");
    hudEl?.classList.add("hidden");
    toolbarEl?.classList.add("hidden");
    if (img) {
      img.src = `/api/library/${encodeURIComponent(item.id)}/thumb?t=${Math.round(item.updated_at || 0)}&v=${item.thumb_v || 1}`;
      img.classList.remove("hidden");
    }
    loadingEl?.classList.remove("hidden");
    try {
      const res = await fetch(`/api/library/${encodeURIComponent(item.id)}/preview`, { method: "POST" });
      if (res.ok && libState.selectedId === item.id) {
        const previewData = await res.json();
        if (libState.selectedId !== item.id) return; // the mesh is large: another asset may be selected by now
        const bakedItem = previewData.item || libState.selectedItem || item;
        previewData._bakedFrontYaw = Number(bakedItem?.front_yaw || 0);
        previewData._bakedFrontPitch = Number(bakedItem?.front_pitch || 0);
        previewData._bakedFrontRoll = Number(bakedItem?.front_roll || 0);
        libState.previewMesh = previewData;
        libState.lastStructure = previewData.structure || null;
        if (previewData.item) {
          libState.selectedItem = previewData.item;
          const idx = libState.items.findIndex((x) => x.id === item.id);
          if (idx >= 0) libState.items[idx] = previewData.item;
        }
        renderLibModelOptions(libState.selectedItem, libState.lastStructure);
        img?.classList.add("hidden");
        loadingEl?.classList.add("hidden");
        errEl?.classList.add("hidden");
        canvas?.classList.remove("hidden");
        hudEl?.classList.remove("hidden");
        toolbarEl?.classList.remove("hidden");
        _syncLibPreviewToolButtons();
        drawLibPreviewCanvas();
        requestAnimationFrame(drawLibPreviewCanvas);
      } else if (libState.selectedId === item.id) {
        loadingEl?.classList.add("hidden");
        let detail = `HTTP ${res.status}`;
        try { detail = (await res.json()).detail || detail; } catch (_) {}
        if (libState.selectedId !== item.id) return;
        if (errTxt) errTxt.textContent = `3D preview failed (${detail})`;
        errEl?.classList.remove("hidden");
      }
    } catch (err) {
      if (libState.selectedId === item.id) {
        loadingEl?.classList.add("hidden");
        if (errTxt) errTxt.textContent = `3D preview error: ${err?.message || "request failed"}`;
        errEl?.classList.remove("hidden");
      }
    }
  } else {
    libState.previewMesh = null;
    canvas?.classList.add("hidden");
    loadingEl?.classList.add("hidden");
    hudEl?.classList.add("hidden");
    toolbarEl?.classList.add("hidden");
    if (img) {
      const fullUrl = `/api/library/${encodeURIComponent(item.id)}/asset?t=${Math.round(item.updated_at || 0)}`;
      const thumbUrl = `/api/library/${encodeURIComponent(item.id)}/thumb?t=${Math.round(item.updated_at || 0)}&v=${item.thumb_v || 1}`;
      // Compound sets: show the first full-res frame (the strip below flips through every view),
      // not the 256px 2x2 collage thumb that dropped the 5th view and looked pixelated.
      const subFrames = ["tilt_set", "frames"].includes(item.kind) || (item.kind === "stereo" && item.stereo_layout === "lr") ? getLibrarySubfileUrls(item) : [];
      $("#lib-preview-stage")?.classList.toggle("is-frame-set", subFrames.length > 0);
      img.src = subFrames.length ? subFrames[0].url : ((item.kind === "image" || item.kind === "video" || item.kind === "stereo") ? fullUrl : thumbUrl);
      img.classList.remove("hidden");
    }
  }
}

// BD-R recording options. Each form has the ones its disc uses; a saved project keeps them.
const BDR_FIELDS = ["bdr_carrier", "bdr_dark_carrier", "bdr_band_mode"];
// A select locked by lockBdrBand keeps the user's own choice aside: that is what a project or profile stores.
const bdrValues = (form) => Object.fromEntries(BDR_FIELDS.map((k) => [k, ((el) => el?.dataset?.userValue ?? el?.value)(form?.querySelector(`[name="${k}"]`))]));
// Mixtape on the outer ring makes the server build the full disc: show that, then give the choice back.
function lockBdrBand(form, lock) {
  const sel = form?.querySelector('select[name="bdr_band_mode"]');
  if (!sel) return;
  if (lock) {
    if (sel.dataset.userValue === undefined) sel.dataset.userValue = sel.value;
    sel.value = "full";
  } else if (sel.dataset.userValue !== undefined) {
    sel.value = sel.dataset.userValue;
    delete sel.dataset.userValue;
  } else return;
  sel.disabled = lock;
  const hint = sel.parentElement?.querySelector(".hint");
  if (hint) {
    hint.dataset.base ??= hint.textContent;
    hint.textContent = lock ? "Full disc: the Mixtape data sits on the outer ring." : hint.dataset.base;
  }
}
function restoreBdr(form, params) {
  for (const k of BDR_FIELDS) {
    const el = form.querySelector(`[name="${k}"]`);
    if (el && params[k] != null) {
      if (el.dataset?.userValue !== undefined) el.dataset.userValue = params[k];
      else el.value = params[k];
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
}

// Values of the open project that the form has no control for (a second picture, an AUTO grating pair). Without them
// Generate and Save would make another disc. Picking or removing the asset drops them.
const projectCarry = {};
const SLOT_KINDS = { holo3d: "hologram", tilt: "tilt" };
function carryProjectFields(kind, params, mode) {
  const out = {};
  let extra = [];
  if (kind === "hologram") {
    extra = ["depth_map", "depth_image", "sbs", "left", "right"].map((r) => `${r}_library_item_id`);
    if (params.grating_pair === "AUTO" || (params.grating_pair === "" && params.grating_pair_source === "explicit")) out.grating_pair = "AUTO";
  } else if ([2, 3, 4].some((n) => params[`library_item_id_${n}`])) {
    extra = [1, 2, 3, 4].map((n) => `library_item_id_${n}`);
  }
  for (const k of extra) if (params[k]) out[k] = params[k];
  if (!Object.keys(out).length) return;
  projectCarry[kind] = { mode, fields: out };
  if (extra.some((k) => out[k])) {
    toast("This project uses more than one library picture. Generate keeps them all until you pick another.");
  }
}
// The carried values that still apply: same source mode, and no control filled in by hand.
function projectCarryFields(kind, mode, current) {
  const c = projectCarry[kind];
  if (!c || (c.mode && c.mode !== mode)) return {};
  return Object.fromEntries(Object.entries(c.fields).filter(([k]) => !current(k)));
}
function addProjectCarry(kind, fd) {
  Object.entries(projectCarryFields(kind, fd.get("mode"), (k) => fd.get(k))).forEach(([k, v]) => fd.set(k, v));
}

function snapshotHologramParams() {
  const form = $("#form-hologram");
  if (!form) return {};
  const out = {};
  const mode = $("#holo-mode-input")?.value || "model";
  const fields = ["preset", "views", "turn", "yaw", "pitch", "zoom", "strength", "focus", "distance", "patterns", "off_mode", "width", "move_x", "move_y", "copies", "seam_feather", "detail", "parallax_axis", "focus_front", "grating_pair", "splat_render_mode", ...BDR_FIELDS];
  fields.forEach((f) => {
    const el = form.querySelector(`[name="${f}"]`);
    if (el) out[f] = el.dataset?.userValue ?? el.value;
  });
  ["render_textured", "invert_depth", "squeezed", "cross_eyed", "upright_bottom", "mirror_copies", "swap"].forEach((cb) => {
    const el = form.querySelector(`[name="${cb}"]`);
    if (el) out[cb] = Boolean(el.checked);
  });
  out.large = $("#holo-large-input")?.value === "true";
  out.full_disc = isHoloFullDisc();
  out.fit_ring = isHoloFitRing();
  out.no_test = $("#holo-add-test") ? !$("#holo-add-test").checked : true;
  out.mode = mode;
  return out;
}

// Set a form's disc preset like a pick by hand does: its "change" updates the BD-R options and the Mixtape rings.
function setFormPreset(form, preset) {
  const sel = form?.querySelector('[name="preset"]');
  if (!sel || !preset) return;
  sel.value = preset;
  if (sel.value !== preset && !sel.disabled && presetsById.size) {
    const p = presetsById.get(preset);
    if (p && p.usable !== false && (p.media_type !== "cd" || form.id === "form-art2d" || form.id === "form-zoetrope")) {
      sel.add(new Option(presetDisplayName(p), preset)); // hidden while "Show all presets" is off
      sel.value = preset;
    } else {
      sel.value = [...sel.options].some((o) => o.value === appSettings.default_preset) ? appSettings.default_preset : sel.options[0]?.value || "";
      toast(`Preset "${preset}" is not available here. The form uses "${sel.options[sel.selectedIndex]?.text || sel.value}" instead.`, "warn");
    }
  }
  sel.dispatchEvent(new Event("change", { bubbles: true }));
}

// A field that stops a form can sit in a closed drawer, where the browser cannot show its message: open the drawer.
document.addEventListener("invalid", (e) => {
  for (let d = e.target.closest?.("details"); d; d = d.parentElement?.closest("details")) d.open = true;
}, true);

function applyHologramParams(params) {
  const form = $("#form-hologram");
  if (!form || !params) return;
  if (params.mode) {
    setHoloSourceMode(params.mode);
  }
  // Saved before vertical parallax existed: horizontal. Saved without a width: 50 mm, the old default.
  // Saved before Whole Disc existed: not a full-disc picture.
  params = { parallax_axis: "horizontal", width: 50, focus_front: "false", mirror_copies: false, full_disc: false, fit_ring: false, ...params };
  Object.entries(params).forEach(([k, v]) => {
    if (k === "mode") return;
    if (k === "preset") { setFormPreset(form, v); return; }
    if (k === "patterns") { setSegValue("#holo-patterns-input", v, false); return; }
    if (k === "off_mode") { setSegValue("#holo-offmode-input", v, false); return; }
    if (k === "focus_front") { setSegValue("#holo-front-input", String(v), false); return; }
    if (k === "detail") { setSegValue("#holo-detail-input", String(Number(v)), false); return; }
    if (k === "no_test") {
      if ($("#holo-add-test")) $("#holo-add-test").checked = !Boolean(v);
      if ($("#holo-no-test-input")) $("#holo-no-test-input").value = Boolean(v) ? "true" : "false";
      return;
    }
    const el = form.querySelector(`[name="${k}"]`);
    if (!el) return;
    if (el.type === "checkbox") el.checked = Boolean(v);
    else el.value = String(v);
  });
  if ($("#holo-distance-val") && $("#holo-distance-range")) {
    $("#holo-distance-val").textContent = `${Math.round(Number($("#holo-distance-range").value))} cm`;
  }
  if ($("#holo-copies-val") && $("#holo-copies-range")) {
    $("#holo-copies-val").textContent = String($("#holo-copies-range").value);
  }
  syncParallaxUI();
  syncHoloFullDiscUI();
  for (const k of ["width", "move_x", "move_y"]) { // again: the preset's change above clamped them before the axis was set
    const el = form.querySelector(`[name="${k}"]`);
    if (el && params[k] != null) el.value = String(params[k]);
  }
  clampHoloMoves();
  setHoloFitRing(isHoloFitRing());
  const matchedCov = detectHoloCoveragePreset();
  if ($("#size-preset-select")) $("#size-preset-select").value = matchedCov;
  setCoverageCardActive("#holo-coverage-cards", matchedCov);
  window.syncHoloSymmetryUI?.();
  window.syncHoloOpticsUI?.();
  syncGratingPairUI();
  updateHoloDrawerSummaries();
  window.syncFieldResets?.();
}

const LIB_SLOT_DEFAULTS = {
  holo3d: { input: "#holo-library-item-id", emptyName: "No 3D asset selected", emptyMeta: "Model, photo with depth, stereo or frames", icon: "i-cube" },
  tilt: { input: "#tilt-library-item-id", emptyName: "No tilt set or image selected", emptyMeta: "1–4 angle Tilt Set or one image", icon: "i-layers" },
  art2d: { input: "#art2d-library-item-id", emptyName: "No image selected", emptyMeta: "Image from Asset Library", icon: "i-image" },
  zoetrope: { input: "#zoetrope-library-item-id", emptyName: "No animation selected", emptyMeta: "GIF or video from Asset Library", icon: "i-film" },
};

function setLibrarySlotVisual(slotId, { hasItem = false, name = "", meta = "", thumbUrl = "", icon = "" } = {}) {
  const el = document.querySelector(`.lib-slot[data-lib-slot="${CSS.escape(slotId)}"]`);
  if (!el) return;
  const def = LIB_SLOT_DEFAULTS[slotId] || { emptyName: "No asset selected", emptyMeta: "Pick from Asset Library", icon: "i-library" };
  el.classList.toggle("has-item", !!hasItem);
  const thumbEl = el.querySelector(".lib-slot-thumb");
  if (thumbEl) {
    if (hasItem && thumbUrl) {
      thumbEl.innerHTML = `<img src="${escapeHtml(thumbUrl)}" alt="" loading="lazy" decoding="async" />`;
    } else {
      thumbEl.innerHTML = `<svg class="ico ico-sm"><use href="#${escapeHtml(icon || def.icon)}"/></svg>`;
    }
  }
  const nameEl = el.querySelector(".lib-slot-name");
  if (nameEl) {
    const label = hasItem ? (name || "Selected asset") : def.emptyName;
    nameEl.textContent = label;
    nameEl.title = label;
  }
  const metaEl = el.querySelector(".lib-slot-meta");
  if (metaEl) metaEl.textContent = hasItem ? (meta || "Asset Library") : def.emptyMeta;
  const pickBtn = el.querySelector(".btn-pick-lib");
  pickBtn?.classList.toggle("primary", !hasItem); // the next step while the slot is empty
  pickBtn?.classList.toggle("secondary", hasItem);
  if (pickBtn) pickBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-library"/></svg> ${hasItem ? "Change" : "Pick"}`;
  const clearBtn = el.querySelector(".lib-slot-clear");
  if (clearBtn) clearBtn.classList.toggle("hidden", !hasItem);
}

function clearLibrarySlot(slotId, { keepPreview = false } = {}) {
  const def = LIB_SLOT_DEFAULTS[slotId];
  if (!def) return;
  const input = $(def.input);
  if (input) input.value = "";
  setLibrarySlotVisual(slotId, { hasItem: false });
  delete projectCarry[SLOT_KINDS[slotId]];
  if (projectsState?.shown) delete projectsState.shown[SLOT_KINDS[slotId]];

  if (slotId === "holo3d") {
    $("#holo-source-type-badge")?.classList.add("hidden");
    $("#btn-holo-edit-crop")?.classList.add("hidden");
    $("#btn-holo-export-project")?.classList.add("hidden");
    if ($("#holo-lr-strip")) { $("#holo-lr-strip").innerHTML = ""; $("#holo-lr-strip").classList.add("hidden"); }
    if ($("#holo-frames-strip")) { $("#holo-frames-strip").innerHTML = ""; $("#holo-frames-strip").classList.add("hidden"); }
    setHoloSourceMode("model");
    if (!keepPreview) {
      cancelHoloLoads();
      holoPreviewState.image = null;
      holoPreviewState.depthData = null;
      holoPreviewState.leftImage = null;
      holoPreviewState.rightImage = null;
      holoPreviewState.frameImages = [];
      loadMeshPreview({});
    }
  } else if (slotId === "tilt") {
    if ($("#tilt-source-strip")) {
      $("#tilt-source-strip").innerHTML = "";
      $("#tilt-source-strip").classList.add("hidden");
    }
    if (!keepPreview) {
      [0, 1, 2, 3].forEach((idx) => loadTiltSlotFromFile(idx, null));
    }
  } else if (slotId === "art2d") {
    if (!keepPreview) loadArt2dPreviewSrc(null, "");
  } else if (slotId === "zoetrope") {
    if (!keepPreview) {
      previewTicket("zoe");
      zoeState.live = false;
      zoeState.img = null;
      zoeState.processedCanvas = null;
      zoeState.procKey = "";
      if (zoeState.spinTimer) {
        clearInterval(zoeState.spinTimer);
        zoeState.spinTimer = null;
        if ($("#btn-zoe-spin")) $("#btn-zoe-spin").textContent = "Spin Preview";
      }
      if ($("#zoe-preview-badge")) $("#zoe-preview-badge").textContent = "No animation";
      if ($("#zoe-preview-info")) $("#zoe-preview-info").textContent = $("#zoe-preview-info").dataset.base = "Pick an animation in Source to preview it on the disc";
      drawZoetropeCanvas();
    }
  }
}

function bindLibraryAssetToSlot(slotId, item, { profile = null, switchToTab = false, skipPreviewReload = false } = {}) {
  const def = LIB_SLOT_DEFAULTS[slotId];
  if (!def || !item) return;
  const slugName = (item.name || "asset").toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^-|-$/g, "") || "asset";
  const t = Math.round(item.updated_at || 0);
  const assetUrl = `/api/library/${encodeURIComponent(item.id)}/asset?t=${t}`;
  const thumbUrl = item.has_thumb
    ? `/api/library/${encodeURIComponent(item.id)}/thumb?t=${t}&v=${item.thumb_v || 1}`
    : (item.kind === "image" ? assetUrl : "");
  const kb = getLibraryKindBadge(item);
  const metaParts = [kb.label, item.builtin ? "Built-in Sample" : "Asset Library"];
  if (item.is_splat && (item.splat_count || item.face_count)) {
    metaParts.splice(1, 0, `${Number(item.splat_count || item.face_count).toLocaleString()} splats`);
  } else if (item.face_count) {
    metaParts.splice(1, 0, `${item.face_count.toLocaleString()} tris`);
  }
  const metaLabel = metaParts.join(" · ");

  const input = $(def.input);
  if (input) input.value = item.id;
  delete projectCarry[SLOT_KINDS[slotId]];
  if (projectsState?.shown) delete projectsState.shown[SLOT_KINDS[slotId]];
  setLibrarySlotVisual(slotId, { hasItem: true, name: item.name, meta: metaLabel, thumbUrl, icon: kb.icon });

  if (slotId === "holo3d") {
    const form = $("#form-hologram");
    if (!form) return;
    const nameIn = form.querySelector('[name="name"]');
    if (nameIn && !profile?.params) nameIn.value = slugName;

    // Reset previous non-matching preview buffers
    cancelHoloLoads();
    holoPreviewState.image = null;
    holoPreviewState.depthData = null;
    holoPreviewState.leftImage = null;
    holoPreviewState.rightImage = null;
    holoPreviewState.frameImages = [];

    const typeBadge = $("#holo-source-type-badge");
    if (typeBadge) {
      typeBadge.textContent = kb.label;
      typeBadge.classList.remove("hidden");
    }
    const editBtn = $("#btn-holo-edit-crop");
    if (editBtn) {
      editBtn.classList.remove("hidden");
      editBtn.innerHTML = `${item.kind === "model" ? "Crop / Level" : (item.kind === "image" ? "Edit Depth" : "Inspect")} ${GO_ICON}`;
    }
    $("#btn-holo-export-project")?.classList.remove("hidden");

    // Auto-detect hologram mode from asset kind
    let detectedMode = "model";
    if (item.kind === "model") detectedMode = "model";
    else if (item.kind === "image" && item.has_depth) detectedMode = "depth";
    else if (item.kind === "stereo") detectedMode = item.stereo_layout === "lr" ? "two" : "sbs";
    else if (item.kind === "frames") detectedMode = "frames";
    if (profile?.mode) detectedMode = profile.mode; // a saved project's mode: a picture with depth may be one eye of two

    setHoloSourceMode(detectedMode);

    if (detectedMode === "model") {
      $("#holo-splat-render-row")?.classList.toggle("hidden", !item.is_splat);
      const shEl = $("#holo-shader-mode");
      if (shEl) {
        const mShaders = (libState.selectedItem?.id === item.id ? libState.lastStructure?.shaders : null) || [];
        populateShaderSelect(shEl, mShaders, item.shader_mode || "standard");
      }
      if (profile?.params) applyHologramParams({ ...profile.params, mode: "model" });
      if (switchToTab) switchTab("hologram");
      if (!skipPreviewReload) loadMeshPreview({ libraryItemId: item.id, name: item.name });
      return;
    }

    if (detectedMode === "depth") {
      $("#holo-splat-render-row")?.classList.add("hidden");
      const invEl = form.querySelector('[name="invert_depth"]');
      if (invEl && !profile?.params) invEl.checked = Boolean(item.depth_invert);
      if (profile?.params) applyHologramParams({ ...profile.params, mode: "depth" });
      if (switchToTab) switchTab("hologram");
      if (!skipPreviewReload) {
        loadImagePreview(assetUrl, item.name);
        if (item.depth_relpath) {
          const depUrl = `/api/library/${encodeURIComponent(item.id)}/file/${encodeURIComponent(item.depth_relpath)}?t=${t}`;
          loadDepthFilePreview(depUrl);
        }
      }
      return;
    }

    if (detectedMode === "sbs") {
      const sqEl = form.querySelector('[name="squeezed"]');
      const crEl = form.querySelector('[name="cross_eyed"]');
      if (sqEl && !profile?.params) sqEl.checked = Boolean(item.squeezed);
      if (crEl && !profile?.params) crEl.checked = Boolean(item.cross_eyed);
      if (profile?.params) applyHologramParams({ ...profile.params, mode: "sbs" });
      if (switchToTab) switchTab("hologram");
      if (!skipPreviewReload) loadImagePreview(assetUrl, item.name);
      return;
    }

    if (detectedMode === "two") {
      renderMiniFrameStrip($("#holo-lr-strip"), item);
      if (profile?.params) applyHologramParams({ ...profile.params, mode: "two" });
      if (switchToTab) switchTab("hologram");
      if (!skipPreviewReload && item.left_relpath && item.right_relpath) {
        const lUrl = `/api/library/${encodeURIComponent(item.id)}/file/${encodeURIComponent(item.left_relpath)}?t=${t}`;
        const rUrl = `/api/library/${encodeURIComponent(item.id)}/file/${encodeURIComponent(item.right_relpath)}?t=${t}`;
        const li = new Image(), ri = new Image();
        const current = previewTicket("holo-image");
        let done = 0;
        const finish = () => {
          if (++done === 2 && current()) {
            holoPreviewState.leftImage = li;
            holoPreviewState.rightImage = ri;
            holoPreviewState.image = li;
            setHoloPreviewStatus(`${item.name} (L+R)`);
            scheduleHoloPreview();
          }
        };
        li.onload = finish; ri.onload = finish;
        li.src = lUrl; ri.src = rUrl;
      }
      return;
    }

    if (detectedMode === "frames") {
      const urls = getLibrarySubfileUrls(item);
      renderMiniFrameStrip($("#holo-frames-strip"), item);
      const sumEl = $("#holo-frames-summary");
      if (sumEl) {
        sumEl.innerHTML = `<span><strong>${urls.length} multi-angle views</strong> · Scrub Head Tilt in the preview to inspect each perspective.</span>`;
      }
      if (profile?.params) applyHologramParams({ ...profile.params, mode: "frames" });
      if (switchToTab) switchTab("hologram");
      if (!skipPreviewReload && urls.length) {
        const imgs = new Array(urls.length);
        const current = previewTicket("holo-image");
        let done = 0;
        urls.forEach((u, idx) => {
          const im = new Image();
          im.onload = () => {
            imgs[idx] = im;
            if (++done === urls.length && current()) {
              holoPreviewState.frameImages = imgs;
              holoPreviewState.image = imgs[Math.floor(imgs.length / 2)];
              setHoloPreviewStatus(`${item.name} (${imgs.length} views)`);
              scheduleHoloPreview();
            }
          };
          im.src = u.url;
        });
      }
      return;
    }
    return;
  }

  if (slotId === "tilt") {
    const form = $("#form-tilt");
    const nameIn = form?.querySelector('[name="name"]');
    if (nameIn) nameIn.value = slugName;
    if (switchToTab) switchTab("tilt");
    renderMiniFrameStrip($("#tilt-source-strip"), item);
    if (!skipPreviewReload) {
      if (item.kind === "tilt_set") {
        const urls = getLibrarySubfileUrls(item);
        [0, 1, 2, 3].forEach((idx) => {
          if (urls[idx]) loadTiltSlotFromUrl(idx, urls[idx].url);
          else loadTiltSlotFromFile(idx, null);
        });
      } else {
        loadTiltSlotFromUrl(0, assetUrl);
        [1, 2, 3].forEach((idx) => loadTiltSlotFromFile(idx, null));
      }
    }
    return;
  }

  if (slotId === "art2d") {
    const form = $("#form-art2d");
    const nameIn = form?.querySelector('[name="name"]');
    if (nameIn) nameIn.value = slugName;
    if (switchToTab) switchTab("art2d");
    if (!skipPreviewReload) loadArt2dPreviewSrc(assetUrl, item.name);
    return;
  }

  if (slotId === "zoetrope") {
    const form = $("#form-zoetrope");
    const nameIn = form?.querySelector('[name="name"]');
    if (nameIn) nameIn.value = slugName;
    const framesIn = form?.querySelector('[name="frames"]');
    if (item.frame_count && framesIn) {
      framesIn.value = String(Math.max(6, Math.min(ZOE_MAX_FRAMES, Number(item.frame_count))));
    }
    if (switchToTab) switchTab("zoetrope");
    renderZoetropePreview();
    return;
  }
}

const LIB_IMPORT_BUTTON = {
  single: "Upload & Import", tilt_set: "Create Tilt Set", stereo: "Create Stereo Asset",
  frames: "Create Multi-Angle Set", video: "Create Animation", url: "Import from URL", ai: "Generate",
};

function setLibImportStatus(text, { error = false, busy = false } = {}) {
  const el = $("#lib-import-status");
  if (!el) return;
  el.classList.toggle("is-err", error);
  el.classList.toggle("muted", !error);
  el.innerHTML = `${busy ? '<span class="lib-spinner" aria-hidden="true"></span>' : ""}${escapeHtml(text)}`;
}

// A running import keeps its mode: another pill would rename the button and wipe the progress text.
function setLibImportBusy(busy, mode) {
  const btn = $("#btn-lib-import-submit");
  if (btn) {
    btn.disabled = busy;
    btn.textContent = busy ? (mode === "ai" ? "Generating" : "Importing") : LIB_IMPORT_BUTTON[mode] || LIB_IMPORT_BUTTON.single;
  }
  $$("#lib-import-modes .pill").forEach((p) => { p.disabled = busy; });
}

// AI mode without a provider shows only why, and the way to Settings.
function syncLibAiGate() {
  const ready = !!(aiStatus.enabled && (aiStatus.image_configured || aiStatus.mesh_configured));
  const mode = $("#lib-import-mode-input")?.value;
  const blocked = mode === "ai" && !ready;
  $("#lib-ai-disabled-banner")?.classList.toggle("hidden", ready);
  $("#lib-ai-active-form")?.classList.toggle("hidden", !ready);
  $("#btn-lib-import-submit")?.classList.toggle("hidden", blocked);
  $("#lib-imp-name")?.closest(".form-grid")?.classList.toggle("hidden", blocked);
  $("#lib-imp-author-field")?.classList.toggle("hidden", mode === "ai");
}

function setLibraryImportMode(mode) {
  const eff = mode || "single";
  const inp = $("#lib-import-mode-input");
  if (inp) inp.value = eff;
  $$("#lib-import-modes .pill").forEach((p) => p.classList.toggle("active", p.dataset.importMode === eff));
  $$("#form-library-import .lib-import-pane").forEach((pane) => {
    pane.classList.toggle("hidden", pane.dataset.importPane !== eff);
  });
  if ($("#btn-lib-import-submit")) $("#btn-lib-import-submit").textContent = LIB_IMPORT_BUTTON[eff] || LIB_IMPORT_BUTTON.single;
  setLibImportStatus("");
  $$("#lib-import-modes .pill").forEach((p) => p.setAttribute("aria-pressed", String(p.dataset.importMode === eff)));
  syncLibAiGate();
  if (eff === "ai") refreshAiStatus();
}

function setAiKind(kind) {
  const eff = kind === "mesh" ? "mesh" : "art";
  if ($("#lib-imp-ai-kind")) $("#lib-imp-ai-kind").value = eff;
  $$("#lib-imp-ai-kind-seg .lib-seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.aiKind === eff);
    b.setAttribute("aria-pressed", String(b.dataset.aiKind === eff));
  });
  $("#lib-imp-ai-art-opts")?.classList.toggle("hidden", eff !== "art");
  $("#lib-imp-ai-mesh-opts")?.classList.toggle("hidden", eff !== "mesh");
}

function setAiReference(item) {
  if ($("#lib-imp-ai-ref-lib-id")) $("#lib-imp-ai-ref-lib-id").value = item?.id || "";
  const chip = $("#lib-imp-ai-ref-chip");
  if (chip) {
    chip.textContent = item?.name || "";
    chip.classList.toggle("hidden", !item);
  }
  $("#btn-lib-ai-clear-ref")?.classList.toggle("hidden", !item);
}

// Poll a background job until it finishes; resolves with the final job dict.
async function waitForJob(jobId) {
  for (;;) {
    await new Promise((r) => setTimeout(r, 1500));
    try {
      const res = await fetch(`/api/jobs/${jobId}`);
      if (res.status === 404) return { status: "failed" }; // jobs live in memory: a restarted server forgot it
      if (!res.ok) continue;
      const j = await res.json();
      if (jobOver(j)) return j;
    } catch (e) {}
  }
}

function goToAssetLibrary(kind = "") {
  closeLibraryPicker();
  switchTab("library");
  const filterKind = kind === "hologram3d" ? "all" : (kind === "tilt" ? "tilt_set" : kind);
  if (filterKind) {
    const pill = document.querySelector(`#lib-kind-filters .pillb[data-kind="${CSS.escape(filterKind)}"]`);
    if (pill && !pill.classList.contains("active")) pill.click();
  }
  const importModeMap = { tilt_set: "tilt_set", stereo: "stereo", frames: "frames", video: "video" };
  setLibraryImportMode(importModeMap[kind] || "single");
  const drawer = $("#form-library-import");
  if (drawer) {
    drawer.classList.remove("hidden");
    drawer.scrollIntoView({ behavior: scrollBehavior(), block: "nearest" });
  }
}

function clearLibrarySelectionOnTab(tab) {
  if (tab === "hologram") {
    clearLibrarySlot("holo3d");
    return;
  }
  if (tab === "tilt" || tab === "art2d" || tab === "zoetrope") {
    clearLibrarySlot(tab);
  }
}

async function autoImportFileToLibrary(file, { onStart = null } = {}) {
  if (!file) return null;
  try {
    if (typeof onStart === "function") onStart();
    const fd = new FormData();
    fd.append("file", file);
    fd.append("source", "upload");
    const res = await fetch("/api/library/import", { method: "POST", body: fd });
    if (!res.ok) return null;
    const data = await res.json();
    if (!data?.item?.id) return null;
    fetch("/api/library").then((r) => (r.ok ? r.json() : null)).then((d) => {
      if (d?.items) {
        libState.items = d.items;
        renderLibraryGrid();
      }
    }).catch(() => {});
    return data.item;
  } catch (_) {
    return null;
  }
}

function bindLibraryAssetToTab(tab, item, { profile = null, switchToTab = false, skipPreviewReload = false } = {}) {
  if (!item) return;
  if (tab === "hologram") {
    bindLibraryAssetToSlot("holo3d", item, { profile, switchToTab, skipPreviewReload });
    return;
  }
  if (tab === "zoetrope") {
    bindLibraryAssetToSlot("zoetrope", item, { switchToTab, skipPreviewReload });
    return;
  }
  if (tab === "art2d") {
    bindLibraryAssetToSlot("art2d", item, { switchToTab, skipPreviewReload });
    return;
  }
  bindLibraryAssetToSlot("tilt", item, { switchToTab, skipPreviewReload });
}

function loadLibraryItemIntoStudio(item, profile = null) {
  if (!item) return;
  if (
    item.kind === "model" ||
    item.kind === "stereo" ||
    item.kind === "frames" ||
    (item.kind === "image" && item.has_depth && profile?.target_tab !== "art2d" && profile?.target_tab !== "tilt")
  ) {
    bindLibraryAssetToTab("hologram", item, { profile, switchToTab: true });
  } else if (item.kind === "video") {
    bindLibraryAssetToTab("zoetrope", item, { profile, switchToTab: true });
  } else {
    const targetTab = profile?.target_tab === "art2d" ? "art2d" : "tilt";
    bindLibraryAssetToTab(targetTab, item, { profile, switchToTab: true });
  }
}

// ── Shared Asset Library Picker Modal ──
const libPickerState = { tab: "hologram", baseKind: "hologram3d", kind: "hologram3d", slot: null, items: [], searchTimer: null, onPick: null };

function closeLibraryPicker() {
  $("#lib-picker-modal")?.classList.add("hidden");
}

// What a picker says when a search finds nothing: the list itself is not empty, so offer to clear the box.
function pickerNoMatchHtml(query) {
  return `<div class="muted" style="grid-column:1/-1;padding:18px 4px">No matches for "${escapeHtml(query)}". <button type="button" class="btn secondary small" data-clear-search>Clear Search</button></div>`;
}

function renderLibraryPickerGrid(items, query = "", currentId = "") {
  const grid = $("#lib-picker-grid");
  if (!grid) return;
  if (!items.length) {
    grid.innerHTML = query ? pickerNoMatchHtml(query)
      : `<div class="muted" style="grid-column:1/-1;padding:18px 4px">No assets here yet. Import one in the <strong>Asset Library</strong>. <button type="button" class="btn primary small" data-picker-import>Import New ${GO_ICON}</button></div>`;
    return;
  }
  grid.innerHTML = items.map((it) => {
    const thumbUrl = it.has_thumb ? `/api/library/${encodeURIComponent(it.id)}/thumb?t=${Math.round(Number(it.updated_at) || 0)}&v=${Number(it.thumb_v) || 1}` : "";
    const kb = getLibraryKindBadge(it);
    const sub = it.face_count
      ? `${Number(it.face_count).toLocaleString()} tris`
      : (it.frame_count ? `${it.frame_count} frames` : (it.author || kb.label));
    const sampleBadge = it.builtin ? `<span class="lib-card-source is-sample">Sample</span>` : "";
    return `
      <div class="lib-card${it.id === currentId ? " active" : ""}"${it.id === currentId ? ' aria-current="true"' : ""} data-picker-id="${escapeHtml(it.id)}" role="button" tabindex="0">
        <div class="lib-card-thumb">
          ${thumbUrl ? `<img src="${escapeHtml(thumbUrl)}" alt="" loading="lazy" decoding="async" />` : `<span class="muted">${escapeHtml(kb.short)}</span>`}
          <span class="lib-card-fmt">${escapeHtml(kb.short)}</span>
          ${sampleBadge}
        </div>
        <div class="lib-card-body">
          <div class="lib-card-title" title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</div>
          <div class="lib-card-sub">${escapeHtml(sub)}</div>
        </div>
      </div>
    `;
  }).join("");
}

// The asset the slot (or tab) being picked for holds now; callers with their own onPick have none.
function libPickerCurrentId() {
  if (libPickerState.onPick) return "";
  const input = libPickerState.slot ? LIB_SLOT_DEFAULTS[libPickerState.slot]?.input
    : { hologram: "#holo-library-item-id", tilt: "#tilt-library-item-id", art2d: "#art2d-library-item-id", zoetrope: "#zoetrope-library-item-id" }[libPickerState.tab];
  return (input && $(input)?.value) || "";
}

async function fetchLibraryPickerItems() {
  const grid = $("#lib-picker-grid");
  const q = ($("#lib-picker-search")?.value || "").trim();
  const params = new URLSearchParams();
  if (libPickerState.kind) params.set("kind", libPickerState.kind);
  if (q) params.set("q", q);
  if (grid) grid.innerHTML = `<div class="muted" style="grid-column:1/-1;padding:18px 4px">Loading assets…</div>`;
  try {
    const res = await fetch(`/api/library?${params.toString()}`);
    if (!res.ok) throw new Error("Failed to load library");
    const data = await res.json();
    libPickerState.items = data.items || [];
    renderLibraryPickerGrid(libPickerState.items, q, libPickerCurrentId());
  } catch (e) {
    if (grid) grid.innerHTML = `<div class="muted" style="grid-column:1/-1;padding:18px 4px">${escapeHtml(failReason(e) || "Failed to load assets")}</div>`;
  }
}

function openLibraryPicker(tab, kind, slot = null) {
  libPickerState.tab = tab || "hologram";
  libPickerState.baseKind = kind || "hologram3d";
  libPickerState.kind = libPickerState.baseKind;
  libPickerState.slot = slot || null;
  libPickerState.onPick = null;
  const badgeMap = {
    all: "All Assets",
    hologram3d: "3D Sources",
    model: "3D Models",
    depth: "Photo + Depth",
    stereo: "Stereo",
    frames: "Multi-Angle",
    tilt: "Tilt Sets & Images",
    tilt_set: "Tilt Sets",
    image: "Images",
    video: "Animations & Video",
  };
  const badge = $("#lib-picker-kind-badge");
  if (badge) badge.textContent = badgeMap[libPickerState.kind] || libPickerState.kind;
  const importBtn = $("#btn-lib-picker-import");
  if (importBtn) importBtn.dataset.gotoLibrary = libPickerState.baseKind;

  const subWrap = $("#lib-picker-subfilters");
  if (subWrap) {
    const subGroups = {
      all: [
        { kind: "all", label: "All" },
        { kind: "model", label: "3D Models" },
        { kind: "image", label: "Images" },
        { kind: "depth", label: "Photo + Depth" },
        { kind: "tilt_set", label: "Tilt Sets" },
        { kind: "stereo", label: "Stereo" },
        { kind: "frames", label: "Multi-Angle" },
        { kind: "video", label: "Animations" },
      ],
      hologram3d: [
        { kind: "hologram3d", label: "All 3D" },
        { kind: "model", label: "3D Models" },
        { kind: "depth", label: "Photo + Depth" },
        { kind: "stereo", label: "Stereo" },
        { kind: "frames", label: "Multi-Angle" },
      ],
      tilt: [
        { kind: "tilt", label: "All Tilt" },
        { kind: "tilt_set", label: "Tilt Sets" },
        { kind: "image", label: "Images" },
      ],
    };
    const chips = subGroups[libPickerState.baseKind];
    if (chips) {
      subWrap.innerHTML = chips.map((c, idx) =>
        `<button type="button" class="pillb${idx === 0 ? " active" : ""}" aria-pressed="${idx === 0}" data-picker-kind="${escapeHtml(c.kind)}">${escapeHtml(c.label)}</button>`
      ).join("");
      subWrap.classList.remove("hidden");
    } else {
      subWrap.innerHTML = "";
      subWrap.classList.add("hidden");
    }
  }

  const search = $("#lib-picker-search");
  if (search) search.value = "";
  $("#lib-picker-modal")?.classList.remove("hidden");
  fetchLibraryPickerItems();
  setTimeout(() => search?.focus(), 40);
}

async function saveProfileForCurrentLibraryItem(profileName, itemId = $("#holo-library-item-id")?.value || libState.selectedId) {
  if (!itemId) return toast("Select or load a Library item first.", "err");
  if ($("#holo-library-item-id")?.value !== itemId) return toast("Load this asset in 3D Hologram first.", "err");
  const name = (profileName || "").trim() || `Profile ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  const params = snapshotHologramParams();
  const res = await send(`/api/library/${encodeURIComponent(itemId)}/profiles`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, target_tab: "hologram", mode: params.mode || "model", params }),
  });
  if (!res.ok) return showFailed(res, "Could not save the profile.");
  const data = await res.json();
  toast(`Saved profile "${name}"`, "ok");
  await loadLibrary(libState.selectedId === itemId ? itemId : null);
  if (libState.selectedId === itemId && data.item) {
    libState.selectedItem = data.item;
    renderLibraryProfiles(data.item);
  }
  toast(`Saved profile "${name}"`, "ok");
  return true;
}

function initLibrary() {
  bindLibCanvasInteractions();

  $("#btn-refresh-library")?.addEventListener("click", () => loadLibrary());
  $("#lib-search")?.addEventListener("input", (e) => {
    libState.query = e.target.value || "";
    renderLibraryGrid();
  });
  $$("#lib-kind-filters .pillb").forEach((pill) => {
    pill.addEventListener("click", () => {
      $$("#lib-kind-filters .pillb").forEach((p) => {
        p.classList.toggle("active", p === pill);
        p.setAttribute("aria-pressed", String(p === pill));
      });
      libState.kind = pill.dataset.kind || "all";
      renderLibraryGrid();
    });
  });

  $("#lib-grid")?.addEventListener("click", (e) => {
    if (e.target.closest("[data-lib-retry]")) return loadLibrary();
    if (e.target.closest("[data-lib-clear]")) return clearLibraryFilters();
    const card = e.target.closest(".lib-card[data-lib-id]");
    if (!card) return;
    openLibraryCard(card.dataset.libId);
  });
  $("#lib-grid")?.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const card = e.target.closest(".lib-card[data-lib-id]");
    if (!card) return;
    e.preventDefault();
    openLibraryCard(card.dataset.libId);
  });
  $("#btn-lib-back")?.addEventListener("click", () => {
    const card = $("#lib-grid .lib-card.active");
    (card || $("#lib-grid"))?.scrollIntoView({ behavior: scrollBehavior(), block: "center" });
    card?.focus({ preventScroll: true });
  });

  // Import drawer mode switcher & stereo layout switcher
  $$("#lib-import-modes .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      setLibraryImportMode(pill.dataset.importMode || "single");
    });
  });
  $$("#lib-imp-stereo-layout-seg .lib-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const layout = btn.dataset.stereoLayout === "lr" ? "lr" : "sbs";
      if ($("#lib-imp-stereo-layout")) $("#lib-imp-stereo-layout").value = layout;
      $$("#lib-imp-stereo-layout-seg .lib-seg-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-pressed", String(b === btn));
      });
      $("#lib-imp-stereo-sbs-fields")?.classList.toggle("hidden", layout !== "sbs");
      $("#lib-imp-stereo-lr-fields")?.classList.toggle("hidden", layout !== "lr");
    });
  });

  $$("#lib-imp-ai-kind-seg .lib-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => setAiKind(btn.dataset.aiKind));
  });
  $$(".ai-chip-btn[data-ai-prompt]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ta = $("#lib-imp-ai-prompt");
      if (ta) { ta.value = btn.dataset.aiPrompt || ""; ta.focus(); }
    });
  });
  $("#btn-lib-ai-pick-ref")?.addEventListener("click", () => openLibraryPicker("ai_ref", "image"));
  $("#btn-lib-ai-clear-ref")?.addEventListener("click", () => setAiReference(null));
  const openAiSettings = () => openSettings("settings-ai-byok-card");
  $("#btn-lib-ai-goto-settings")?.addEventListener("click", openAiSettings);

  $("#form-library-import")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const mode = $("#lib-import-mode-input")?.value || "single";
    const nameVal = ($("#lib-imp-name")?.value || "").trim();
    const authorVal = ($("#lib-imp-author")?.value || "").trim();
    const tagsVal = ($("#lib-imp-tags")?.value || "").trim();

    if (mode === "ai") {
      const kind = $("#lib-imp-ai-kind")?.value === "mesh" ? "mesh" : "art";
      const promptVal = ($("#lib-imp-ai-prompt")?.value || "").trim();
      const refFile = kind === "mesh" ? $("#lib-imp-ai-ref-file")?.files?.[0] : null;
      const refLibId = kind === "mesh" ? ($("#lib-imp-ai-ref-lib-id")?.value || "").trim() : "";
      setLibImportBusy(true, mode);
      try {
        if (!(await refreshAiStatus()).enabled) throw new Error("Enable BYOK Generative AI in Settings first.");
        if (kind === "art" && !promptVal) throw new Error("Enter a prompt to generate Holo Art.");
        if (kind === "mesh" && !promptVal && !refFile && !refLibId) throw new Error("Enter a prompt and/or pick a reference image.");
        const fd = new FormData();
        fd.append("prompt", promptVal);
        if (nameVal) fd.append("name", nameVal);
        if (tagsVal) fd.append("tags", tagsVal);
        if (kind === "art") {
          fd.append("optimize_for_holo", $("#lib-imp-ai-holo-style")?.checked ? "true" : "false");
          fd.append("auto_depth", $("#lib-imp-ai-auto-depth")?.checked ? "true" : "false");
          setLibImportStatus("Generating Holo Art… (can take up to a minute)", { busy: true });
          const res = await fetch("/api/ai/generate-art", { method: "POST", body: fd });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || "AI generation failed");
          setLibImportStatus(`Generated "${data.item.name}"${data.depth_error ? ` (depth failed: ${data.depth_error})` : ""}`);
          toast(`Added "${data.item.name}" to Asset Library`, "ok");
          await loadLibrary(data.item.id);
        } else {
          if (refFile) fd.append("ref_image", refFile);
          else if (refLibId) fd.append("ref_library_item_id", refLibId);
          setLibImportStatus("Starting 3D generation job…", { busy: true });
          const res = await fetch("/api/ai/generate-3d", { method: "POST", body: fd });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || "AI 3D generation failed");
          attachJob(data.job_id, data.job?.title);
          setLibImportStatus("3D mesh generating, progress in the console…", { busy: true });
          const done = await waitForJob(data.job_id);
          if (done.status === "cancelled" && done.meta?.submitted) {
            throw new Error("Cancelled. The provider already had the request, so the model is added to the Asset Library if it arrives.");
          }
          if (done.status !== "done") throw new Error(`3D generation ${done.status}. See console for details.`);
          const newId = done.meta?.library_item_id;
          setLibImportStatus(`Generated "${done.meta?.library_item_name || "3D mesh"}"`);
          toast(`Added "${done.meta?.library_item_name || "3D mesh"}" to Asset Library`, "ok");
          await loadLibrary(newId || null);
        }
      } catch (err) {
        setLibImportStatus(failReason(err) || "AI generation error", { error: true });
      } finally {
        setLibImportBusy(false, mode);
      }
      return;
    }

    setLibImportBusy(true, mode);
    try {
      let res;
      // One video or moving picture needs no compiling: it goes in like any single file.
      const anim = mode === "video" ? Array.from($("#lib-imp-anim-files")?.files || []) : [];
      const oneClip = anim.length === 1 && /\.(gif|webp|apng|mp4|webm|mov|avi)$/i.test(anim[0].name);
      if (mode === "single" || oneClip) {
        const f = oneClip ? anim[0] : $("#lib-imp-single-file")?.files?.[0];
        if (!f) throw new Error("Choose a file to import.");
        setLibImportStatus("Importing & rendering thumbnail…", { busy: true });
        const fd = new FormData();
        fd.append("file", f);
        const tex = oneClip ? null : $("#lib-imp-texture-file")?.files?.[0];
        if (tex) fd.append("texture_file", tex);
        if (nameVal) fd.append("name", nameVal);
        if (authorVal) fd.append("author", authorVal);
        if (tagsVal) fd.append("tags", tagsVal);
        res = await fetch("/api/library/import", { method: "POST", body: fd });
      } else if (mode === "url") {
        const urlVal = ($("#lib-imp-url")?.value || "").trim();
        if (!urlVal) throw new Error("Enter an http(s):// download URL.");
        setLibImportStatus("Downloading & importing from URL…", { busy: true });
        res = await fetch("/api/library/import-url", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url: urlVal,
            name: nameVal,
            author: authorVal,
            source: "url",
            tags: tagsVal ? tagsVal.split(",").map((s) => s.trim()).filter(Boolean) : [],
          }),
        });
      } else {
        const fd = new FormData();
        fd.append("kind", mode);
        if (nameVal) fd.append("name", nameVal);
        if (authorVal) fd.append("author", authorVal);
        if (tagsVal) fd.append("tags", tagsVal);

        if (mode === "tilt_set") {
          const files = Array.from($("#lib-imp-tilt-files")?.files || []);
          if (files.length < 1) throw new Error("Select 1 to 4 images for the Tilt Set.");
          if (files.length > 4) throw new Error(`A Tilt Set takes 1 to 4 images. You chose ${files.length}.`);
          files.forEach((f) => fd.append("files", f));
          setLibImportStatus(`Creating Tilt Set (${files.length} angle${files.length > 1 ? "s" : ""})…`, { busy: true });
        } else if (mode === "frames") {
          const files = Array.from($("#lib-imp-frames-files")?.files || []);
          if (files.length < 2) throw new Error("Select 2 to 7 ordered view frames.");
          if (files.length > 7) throw new Error(`Multi-Angle takes 2 to 7 images. You chose ${files.length}.`);
          files.forEach((f) => fd.append("files", f));
          setLibImportStatus(`Creating Multi-Angle Set (${files.length} views)…`, { busy: true });
        } else if (mode === "video") {
          const files = Array.from($("#lib-imp-anim-files")?.files || []);
          if (files.length > 36) throw new Error(`An animation takes up to 36 frames. You chose ${files.length}.`);
          const zipped = files.some((f) => /\.zip$/i.test(f.name));
          if (files.length < 2 && !zipped) throw new Error("Add one video, GIF or WebP, a ZIP of images, or at least 2 frame images.");
          files.forEach((f) => fd.append("files", f));
          fd.append("fps", $("#lib-imp-anim-fps")?.value || "8");
          setLibImportStatus("Compiling the frames into an animated GIF…", { busy: true });
        } else if (mode === "stereo") {
          const layout = $("#lib-imp-stereo-layout")?.value === "lr" ? "lr" : "sbs";
          fd.append("stereo_layout", layout);
          if (layout === "sbs") {
            const sf = $("#lib-imp-sbs-file")?.files?.[0];
            if (!sf) throw new Error("Select a Side-by-Side stereo image.");
            fd.append("sbs_file", sf);
            fd.append("squeezed", $("#lib-imp-sbs-squeezed")?.checked ? "true" : "false");
            fd.append("cross_eyed", $("#lib-imp-sbs-cross")?.checked ? "true" : "false");
          } else {
            const lf = $("#lib-imp-left-file")?.files?.[0];
            const rf = $("#lib-imp-right-file")?.files?.[0];
            if (!lf || !rf) throw new Error("Select both Left Eye and Right Eye images.");
            fd.append("left_file", lf);
            fd.append("right_file", rf);
          }
          setLibImportStatus("Creating Stereo asset…", { busy: true });
        }
        res = await fetch("/api/library/create-compound", { method: "POST", body: fd });
      }

      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Import failed");
      e.target.reset();
      setLibraryImportMode(mode);
      setLibImportStatus(`Imported "${data.item.name}"`);
      toast(`Added "${data.item.name}" to Asset Library`, "ok");
      await loadLibrary(data.item.id);
    } catch (err) {
      setLibImportStatus(failReason(err) || "Import error", { error: true });
    } finally {
      setLibImportBusy(false, mode);
    }
  });

  $("#btn-lib-load-model")?.addEventListener("click", async () => {
    if (libState.selectedItem) {
      await flushPendingOrientSave();
      await flushPendingCropSave();
      loadLibraryItemIntoStudio(libState.selectedItem, null);
    }
  });
  [["#btn-lib-load-tilt", "tilt"], ["#btn-lib-load-2d", "art2d"]].forEach(([sel, tab]) => {
    $(sel)?.addEventListener("click", () => {
      if (libState.selectedItem) bindLibraryAssetToTab(tab, libState.selectedItem, { switchToTab: true });
    });
  });

  // Inspector Image Depth Map controls
  ["#lib-depth-contrast", "#lib-depth-near", "#lib-depth-far", "#lib-depth-smooth"].forEach((sel) => {
    $(sel)?.addEventListener("input", updateLibDepthSliderValues);
  });
  updateLibDepthSliderValues();
  $("#btn-lib-depth-tune-reset")?.addEventListener("click", resetLibDepthTuning);

  $("#btn-lib-depth-generate")?.addEventListener("click", async () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "image" || item.builtin) return;
    if (!(await confirmDepthReplace(item))) return;
    const btn = $("#btn-lib-depth-generate");
    const sp = btn?.querySelector("span");
    const statusEl = $("#lib-depth-action-status");
    if (btn) btn.disabled = true;
    if (sp) sp.textContent = "Estimating…";
    if (statusEl) statusEl.textContent = "Running Depth Anything V2…";
    try {
      const fd = new FormData();
      fd.append("engine", $("#lib-depth-ai-engine")?.value || "auto");
      fd.append("contrast", $("#lib-depth-contrast")?.value || "1.15");
      fd.append("near_clip", $("#lib-depth-near")?.value || "0");
      fd.append("far_clip", $("#lib-depth-far")?.value || "1");
      fd.append("smooth", $("#lib-depth-smooth")?.value || "1.0");
      // "Black = Near" is a flag that the build applies; it is not baked into the map as well.
      const res = await fetch(`/api/library/${encodeURIComponent(item.id)}/depth/generate`, { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "AI Depth estimation failed");
      const selected = data.item ? applyLibraryItem(data.item) : libState.selectedId === item.id;
      if (data.item) {
        renderLibraryGrid();
        if (selected) selectLibraryItem(data.item.id);
      }
      if (statusEl) statusEl.textContent = !selected ? "" : data.cached ? "Depth ready (cached)" : `Depth ready (${data.engine || "AI"}${data.worker ? `, on ${data.worker}` : ""})`;
      toast(`Generated 3D depth map for "${item.name}"`, "ok");
    } catch (err) {
      if (statusEl) statusEl.textContent = libState.selectedId === item.id ? failReason(err) : "";
      toast(failReason(err), "err");
    } finally {
      if (btn) btn.disabled = false;
      syncLibDepthButtons();
    }
  });

  $("#lib-depth-upload-input")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    const item = libState.selectedItem;
    if (!file || !item || item.kind !== "image" || item.builtin) return;
    if (!(await confirmDepthReplace(item))) { e.target.value = ""; return; }
    const statusEl = $("#lib-depth-action-status");
    if (statusEl) statusEl.textContent = "Uploading depth map…";
    try {
      const fd = new FormData();
      fd.append("depth_file", file);
      const res = await fetch(`/api/library/${encodeURIComponent(item.id)}/depth`, { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to attach depth map");
      if (data.item) {
        const selected = applyLibraryItem(data.item);
        renderLibraryGrid();
        if (selected) selectLibraryItem(data.item.id);
      }
      if (statusEl && libState.selectedId !== item.id) statusEl.textContent = "";
      toast(`Attached depth map to "${item.name}"`, "ok");
    } catch (err) {
      if (statusEl) statusEl.textContent = libState.selectedId === item.id ? failReason(err) : "";
      toast(failReason(err), "err");
    } finally {
      e.target.value = "";
    }
  });

  $("#btn-lib-depth-remove")?.addEventListener("click", async () => {
    const item = libState.selectedItem;
    if (!item || item.builtin) return;
    const ok = await confirmDialog({
      title: "Remove Depth Map?",
      alertHtml: `The depth map of <b>${escapeHtml(item.name || item.id)}</b> will be deleted.`,
      details: "You can generate a new one with AI depth or upload one again.",
      okText: "Remove",
      danger: true,
    });
    if (!ok) return;
    const res = await send(`/api/library/${encodeURIComponent(item.id)}/depth`, { method: "DELETE" });
    if (!res.ok) return showFailed(res, "Could not remove the depth map.");
    const data = await res.json().catch(() => ({}));
    if (data.item) {
      const selected = applyLibraryItem(data.item);
      renderLibraryGrid();
      if (selected) selectLibraryItem(data.item.id);
    }
  });

  $("#lib-depth-invert-chk")?.addEventListener("change", async (e) => {
    const item = libState.selectedItem;
    if (!item || item.builtin) return;
    const res = await fetch(`/api/library/${encodeURIComponent(item.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ depth_invert: Boolean(e.target.checked) }),
    });
    if (res.ok) {
      const data = await res.json();
      if (data.item) applyLibraryItem(data.item);
    } else await libSaveFailed(res);
  });

  // Inspector Compound Frame Strip & Stereo SBS toggles
  $("#lib-compound-strip")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".lib-strip-item[data-strip-url]");
    if (!btn) return;
    $$("#lib-compound-strip .lib-strip-item").forEach((b) => b.classList.toggle("active", b === btn));
    const img = $("#lib-preview-img");
    if (img) {
      img.src = btn.dataset.stripUrl;
      img.classList.remove("hidden");
    }
  });

  const _saveStereoOpts = async () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "stereo" || item.builtin) return;
    const squeezed = Boolean($("#lib-stereo-squeezed")?.checked);
    const cross_eyed = Boolean($("#lib-stereo-cross-eyed")?.checked);
    const res = await fetch(`/api/library/${encodeURIComponent(item.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ squeezed, cross_eyed }),
    });
    if (res.ok) {
      const data = await res.json();
      if (data.item) applyLibraryItem(data.item);
    } else await libSaveFailed(res);
  };
  $("#lib-stereo-squeezed")?.addEventListener("change", _saveStereoOpts);
  $("#lib-stereo-cross-eyed")?.addEventListener("change", _saveStereoOpts);

  // Picker modal in-modal filter chips
  $("#lib-picker-subfilters")?.addEventListener("click", (e) => {
    const pill = e.target.closest(".pillb[data-picker-kind]");
    if (!pill) return;
    $$("#lib-picker-subfilters .pillb").forEach((p) => {
      p.classList.toggle("active", p === pill);
      p.setAttribute("aria-pressed", String(p === pill));
    });
    libPickerState.kind = pill.dataset.pickerKind || libPickerState.baseKind;
    fetchLibraryPickerItems();
  });

  $("#btn-lib-preview-retry")?.addEventListener("click", () => {
    if (libState.selectedId) selectLibraryItem(libState.selectedId);
  });

  if (typeof ResizeObserver !== "undefined" && $("#lib-preview-stage")) {
    new ResizeObserver(() => {
      if (libState.previewMesh) drawLibPreviewCanvas();
    }).observe($("#lib-preview-stage"));
  }

  // Shared "Pick from Library", slot clear, and "Import in Asset Library" redirect buttons
  $$("[data-pick-lib]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      openLibraryPicker(btn.dataset.pickTab || "", btn.dataset.pickLib, btn.dataset.pickSlot || null);
    });
  });
  $$("[data-clear-slot]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      clearLibrarySlot(btn.dataset.clearSlot);
    });
  });
  $$("[data-goto-library]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      goToAssetLibrary(btn.dataset.gotoLibrary || "");
    });
  });
  $("#btn-lib-picker-close")?.addEventListener("click", closeLibraryPicker);
  $("#lib-picker-modal")?.addEventListener("click", (e) => {
    if (e.target === e.currentTarget) closeLibraryPicker();
  });
  $("#lib-picker-search")?.addEventListener("input", () => {
    clearTimeout(libPickerState.searchTimer);
    libPickerState.searchTimer = setTimeout(fetchLibraryPickerItems, 160);
  });
  $("#lib-picker-grid")?.addEventListener("click", (e) => {
    if (e.target.closest("[data-picker-import]")) return goToAssetLibrary(libPickerState.baseKind);
    if (e.target.closest("[data-clear-search]")) {
      const search = $("#lib-picker-search");
      search.value = "";
      search.focus();
      return fetchLibraryPickerItems();
    }
    const card = e.target.closest(".lib-card[data-picker-id]");
    if (!card) return;
    const item = libPickerState.items.find((x) => x.id === card.dataset.pickerId);
    if (!item) return;
    const onPick = libPickerState.onPick;
    closeLibraryPicker();
    if (onPick) {
      libPickerState.onPick = null;
      onPick(item);
    } else if (libPickerState.tab === "ai_ref") {
      setAiReference(item);
    } else if (libPickerState.tab === "mixtape") {
      window.addMixtapeLibraryAsset?.(item);
    } else if (libPickerState.slot) {
      bindLibraryAssetToSlot(libPickerState.slot, item, { switchToTab: false });
    } else {
      bindLibraryAssetToTab(libPickerState.tab, item, { switchToTab: false, keepTexture: libPickerState.tab === "hologram" });
    }
  });
  $("#lib-picker-grid")?.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const card = e.target.closest(".lib-card[data-picker-id]");
    if (!card) return;
    e.preventDefault();
    card.click();
  });

  bindLibModelOptionHandlers();

  $("#lib-edit-name")?.addEventListener("input", updateLibMetaDirtyState);
  $("#lib-edit-tags")?.addEventListener("input", updateLibMetaDirtyState);

  $("#btn-lib-save-meta")?.addEventListener("click", async () => {
    if (!libState.selectedItem || libState.selectedItem.builtin) return;
    const btn = $("#btn-lib-save-meta");
    const name = $("#lib-edit-name")?.value || "";
    const tags = ($("#lib-edit-tags")?.value || "").split(",").map((s) => s.trim()).filter(Boolean);
    const id = libState.selectedItem.id;
    // Only what was edited here, so a save never undoes a change made elsewhere to the other field.
    const body = {};
    if (name.trim() !== (libState.selectedItem.name || "").trim()) body.name = name;
    if (tags.join() !== (libState.selectedItem.tags || []).join()) body.tags = tags;
    const res = await fetch(`/api/library/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (res.ok) {
      const data = await res.json();
      const updated = data.item;
      libMetaDrafts.delete(id);
      if (updated) {
        const idx = libState.items.findIndex((x) => x.id === updated.id);
        if (idx >= 0) libState.items[idx] = updated;
        if (libState.selectedId === updated.id) {
          libState.selectedItem = updated;
          $("#lib-inspector-title").textContent = updated.name;
          $("#lib-edit-name").value = updated.name || "";
          $("#lib-edit-tags").value = (updated.tags || []).join(", ");
        }
        const cardTitle = document.querySelector(`#lib-grid .lib-card[data-lib-id="${CSS.escape(updated.id)}"] .lib-card-title`);
        if (cardTitle) {
          cardTitle.textContent = updated.name;
          cardTitle.title = updated.name;
        }
      }
      if (btn && libState.selectedId === id) {
        btn.classList.remove("is-dirty");
        btn.classList.add("is-saved");
        btn.disabled = true;
        const sp = btn.querySelector("span");
        if (sp) sp.textContent = "Saved ✓";
        setTimeout(() => {
          btn.classList.remove("is-saved");
          if (sp) sp.textContent = "Save Info";
        }, 1600);
      }
    } else await libSaveFailed(res);
  });

  $("#btn-lib-optimize-all")?.addEventListener("click", async () => {
    const targets = getUnoptimizedModels();
    if (targets.length <= 1) return;
    const budget = Math.max(15000, Math.min(250000, Number(appSettings.model_optimize_budget || 80000)));
    const budgetK = `${Math.round(budget / 1000)}k`;
    const names = targets.slice(0, 6).map((t) => `${t.name} (${Number(t.face_count || 0).toLocaleString()} tris)`).join(", ");
    const extra = targets.length > 6 ? ` + ${targets.length - 6} more` : "";
    const confirmed = await confirmDialog({
      title: `Optimize ${targets.length} Models for HoloBurn?`,
      alertHtml: `Batch-optimize <strong>${targets.length} unoptimized models</strong> down to <code>~${budgetK} tris</code> each?`,
      details: `Models: ${names}${extra}. Each model is decimated sequentially (keeping UVs, textures, pose & orientation) and replaces the stored file. Animated models are skipped. Hidden parts and cropped-away areas are removed for good: the original files are not kept.`,
      okText: `Optimize All (${targets.length})`,
      cancelText: "Cancel",
      danger: true,
    });
    if (!confirmed) return;
    await flushPendingOrientSave();
    const btn = $("#btn-lib-optimize-all");
    const sp = btn?.querySelector("span");
    if (btn) btn.disabled = true;
    let done = 0;
    const failures = [];
    const animated = [];
    try {
      for (let i = 0; i < targets.length; i++) {
        const it = targets[i];
        if (sp) sp.textContent = `Optimizing ${i + 1}/${targets.length}…`;
        try {
          const r = await fetch(`/api/library/${encodeURIComponent(it.id)}/optimize`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target_faces: budget }),
          });
          if (r.ok) done++;
          else if (r.status === 409 && /is animated/.test((await r.clone().json().catch(() => ({}))).detail || "")) animated.push(it.name);
          else failures.push(`${it.name}: ${(await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`}`);
        } catch (_) {
          failures.push(`${it.name}: request failed`);
        }
      }
      await loadLibrary(libState.selectedId);
    } finally {
      if (btn) btn.disabled = false;
      updateOptimizeAllButton();
      const skipped = animated.length ? ` Skipped as animated: ${animated.join(", ")}.` : "";
      if (failures.length) toast(`Optimized ${done} of ${targets.length} models.${skipped} Failed: ${failures.join("; ")}`, "err");
      else if (skipped) toast(`Optimized ${done} of ${targets.length} models.${skipped}`);
      else toast(`Optimized ${done} models`, "ok");
    }
  });

  $("#btn-lib-optimize")?.addEventListener("click", async () => {
    const item = libState.selectedItem;
    if (!item || item.kind !== "model") return;
    const isSplat = Boolean(item.is_splat);
    const unit = isSplat ? "splats" : "tris";
    const fc = Number(isSplat ? (item.splat_count || item.face_count || 0) : (item.face_count || 0));
    const budget = Math.max(15000, Math.min(250000, Number(appSettings.model_optimize_budget || 80000)));
    const budgetK = `${Math.round(budget / 1000)}k`;
    if (fc > 0 && fc <= Math.round(budget * 1.05)) return;
    const hasAnims = (libState.previewMesh?.structure?.animations || []).length > 0;
    const lost = [
      hasAnims && "the animation (Zoetrope needs it)",
      (item.hidden_parts || []).length && "the hidden parts",
      item.crop_box && "the cropped-away areas",
    ].filter(Boolean);
    const forGood = lost.length ? ` It removes ${lost.join(", ")} for good: the original file is not kept.` : " The original file is not kept.";
    const confirmed = await confirmDialog({
      title: isSplat ? "Prune Splats?" : "Optimize Model for HoloBurn?",
      alertHtml: `${isSplat ? "Prune" : "Optimize"} <strong>${escapeHtml(item.name)}</strong>${fc ? ` (<code>${fc.toLocaleString()} ${unit}</code>)` : ""} for HoloBurn?`,
      details: (isSplat
        ? `This cuts the asset to about ${budgetK} splats and replaces the stored file for faster previews and lower memory usage.`
        : hasAnims
        ? `This bakes the current pose, orientation & visible parts into a compact ~${budgetK}-triangle GLB (keeping UVs & textures) and replaces the stored file for faster previews and lower memory usage.`
        : `This decimates the mesh to ~${budgetK} triangles (keeping UVs & textures) and replaces the stored file for faster previews and lower memory usage.`) + forGood,
      okText: isSplat ? `Prune Splats (~${budgetK})` : `Optimize (~${budgetK} tris)`,
      cancelText: "Cancel",
      danger: true,
    });
    if (!confirmed) return;
    await flushPendingOrientSave();
    await flushPendingCropSave();
    const btn = $("#btn-lib-optimize");
    const hint = $("#lib-optimize-hint");
    if (btn) {
      btn.disabled = true;
      btn.textContent = isSplat ? "Pruning…" : "Optimizing…";
    }
    if (hint) hint.textContent = isSplat ? "Pruning splats…" : "Decimating & exporting GLB…";
    try {
      const res = await fetch(`/api/library/${encodeURIComponent(item.id)}/optimize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_faces: budget, drop_animation: hasAnims }), // the dialog named the animation
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Optimization failed");
      const mbBefore = (Number(data.before_bytes || 0) / (1024 * 1024)).toFixed(1);
      const mbAfter = (Number(data.after_bytes || 0) / (1024 * 1024)).toFixed(1);
      const selected = applyLibraryItem(data.item);
      if (hint && selected) {
        hint.textContent = `${Number(data.before_faces).toLocaleString()} → ${Number(data.after_faces).toLocaleString()} ${unit} (${mbBefore} → ${mbAfter} MB)`;
      }
      await loadLibrary();
      if (libState.selectedId === item.id) await selectLibraryItem(item.id);
    } catch (err) {
      renderLibModelOptions(libState.selectedItem, libState.lastStructure); // give the button back
      if (libState.selectedId !== item.id) toast(`Could not optimize "${item.name}": ${failReason(err)}`, "err");
      else if (hint) hint.textContent = `Error: ${failReason(err)}`;
    }
  });

  $("#btn-lib-delete")?.addEventListener("click", async () => {
    const item = libState.selectedItem; // the asset the dialog names: the selection can change while it is open
    if (!item || item.builtin) return;
    const confirmed = await confirmDialog({
      title: "Delete Asset?",
      alertHtml: `Permanently delete <strong>${escapeHtml(item.name)}</strong> from Asset Library?`,
      details: "This removes the stored file, thumbnail, and saved profiles for this asset. Saved projects that use it will no longer generate.",
      okText: "Delete Asset",
      cancelText: "Cancel",
      danger: true,
    });
    if (!confirmed) return;
    const res = await fetch(`/api/library/${encodeURIComponent(item.id)}`, { method: "DELETE" });
    if (!res.ok) await libSaveFailed(res);
    if (res.ok) {
      libMetaDrafts.delete(item.id);
      toast(`Deleted "${item.name}"`, "ok");
      // A Create tab still holding this asset would fail Generate with "not found".
      Object.entries(LIB_SLOT_DEFAULTS).forEach(([slot, def]) => { if ($(def.input)?.value === item.id) clearLibrarySlot(slot); });
      if (libState.selectedId !== item.id) {
        await loadLibrary();
        return;
      }
      libState.selectedId = null;
      libState.selectedItem = null;
      libState.previewMesh = null;
      $("#lib-inspector-body")?.classList.add("hidden");
      $("#lib-insp-foot")?.classList.add("hidden");
      $("#lib-preview-toolbar")?.classList.add("hidden");
      $("#lib-preview-hud")?.classList.add("hidden");
      $("#lib-preview-empty")?.classList.remove("hidden");
      $("#lib-inspector-title").textContent = "Select an Asset";
      drawLibPreviewCanvas();
      await loadLibrary();
    }
  });

  $("#btn-lib-save-current-profile")?.addEventListener("click", async () => {
    const inp = $("#lib-new-profile-name");
    await saveProfileForCurrentLibraryItem(inp?.value || "", libState.selectedId); // the inspected asset, not the Create tab's
    if (inp) inp.value = "";
  });

  $("#lib-profiles-list")?.addEventListener("click", async (e) => {
    const loadBtn = e.target.closest("[data-load-prof]");
    if (loadBtn && libState.selectedItem) {
      const prof = (libState.selectedItem.profiles || []).find((p) => p.id === loadBtn.dataset.loadProf);
      if (prof) loadLibraryItemIntoStudio(libState.selectedItem, prof);
      return;
    }
    const delBtn = e.target.closest("[data-del-prof]");
    if (delBtn && libState.selectedItem) {
      const item = libState.selectedItem;
      const delProf = (item.profiles || []).find((p) => p.id === delBtn.dataset.delProf);
      const okDel = await confirmDialog({
        title: "Delete Profile?",
        alertHtml: `Delete the saved profile <strong>${escapeHtml(delProf ? delProf.name : "this profile")}</strong>?`,
        details: "The asset itself is not affected.",
        okText: "Delete Profile",
        cancelText: "Cancel",
        danger: true,
      });
      if (!okDel) return;
      const res = await fetch(`/api/library/${encodeURIComponent(item.id)}/profiles/${encodeURIComponent(delBtn.dataset.delProf)}`, { method: "DELETE" });
      if (res.ok) {
        const data = await res.json();
        if (applyLibraryItem(data.item)) renderLibraryProfiles(data.item);
        renderLibraryGrid();
      } else await libSaveFailed(res);
    }
  });

  $("#btn-holo-edit-crop")?.addEventListener("click", async () => {
    const libId = $("#holo-library-item-id")?.value || "";
    if (!libId) return;
    switchTab("library");
    if (!libState.items.some((x) => x.id === libId)) {
      await loadLibrary();
    }
    const it = libState.items.find((x) => x.id === libId);
    const isModel = it?.kind === "model";
    await selectLibraryItem(libId, { openCropBox: isModel });
    const targetSec = isModel ? $("#lib-crop-block") : (it?.kind === "image" ? $("#lib-image-options") : $("#lib-compound-options"));
    targetSec?.scrollIntoView({ behavior: scrollBehavior(), block: "nearest" });
  });
  $("#btn-holo-clear-lib")?.addEventListener("click", () => clearLibrarySelectionOnTab("hologram"));
  $("#btn-holo-save-profile")?.addEventListener("click", async () => {
    const pname = prompt("Profile name for this model:", `View ${$("#form-hologram")?.querySelector('[name="views"]')?.value || 3} · Yaw ${$("#form-hologram")?.querySelector('[name="yaw"]')?.value || 0}°`);
    if (pname !== null) {
      await saveProfileForCurrentLibraryItem(pname);
    }
  });
  $$("[data-clear-lib]").forEach((btn) => {
    btn.addEventListener("click", () => clearLibrarySelectionOnTab(btn.dataset.clearLib));
  });
}

function syncLibImportToggle() {
  const open = !$("#form-library-import")?.classList.contains("hidden");
  const btn = $("#btn-toggle-lib-import");
  if (btn) btn.setAttribute("aria-expanded", String(open));
  btn?.classList.toggle("primary", !open);
  btn?.classList.toggle("secondary", open);
  const lbl = $("#lib-import-toggle-label");
  if (lbl) lbl.textContent = open ? "Hide Import" : "Import Asset";
}
$("#btn-toggle-lib-import")?.addEventListener("click", () => {
  const drawer = $("#form-library-import");
  if (!drawer) return;
  drawer.classList.toggle("hidden");
  syncLibImportToggle();
  if (!drawer.classList.contains("hidden")) {
    drawer.scrollIntoView({ behavior: scrollBehavior(), block: "nearest" });
  }
});
$("#btn-close-lib-import")?.addEventListener("click", () => {
  $("#form-library-import")?.classList.add("hidden");
  syncLibImportToggle();
});

initLibrary();

// ── Sketchfab Userscript Detection & Banner ──
(function initUserscriptUI() {
  const NEVER_KEY = "holoburn_userscript_never_v1";
  const DISMISS_KEY = "holoburn_userscript_dismissed_session";
  const LATEST_USERSCRIPT_VERSION = "1.4.2";
  const SKIP_VER_KEY = `holoburn_userscript_skip_${LATEST_USERSCRIPT_VERSION}`;
  const DISMISS_UPD_KEY = `holoburn_userscript_upd_dismissed_${LATEST_USERSCRIPT_VERSION}`;

  const PENDING_KEY = "holoburn_userscript_pending";

  // The userscript instance already running in this tab keeps reporting its old
  // version until the page reloads. After the user clicks Install/Update we treat
  // the target version as installed for this session so the banner goes away now.
  function getPendingVersion() {
    try { return sessionStorage.getItem(PENDING_KEY) || ""; } catch (_) { return ""; }
  }

  function getInstalledVersion() {
    const live = document.documentElement.dataset.holoburnUserscript || "";
    if (live === LATEST_USERSCRIPT_VERSION) {
      try { sessionStorage.removeItem(PENDING_KEY); } catch (_) {}
      return live;
    }
    return getPendingVersion() || live;
  }

  function refreshUserscriptUI() {
    const ver = getInstalledVersion();
    const installed = !!ver;
    const outdated = installed && ver !== LATEST_USERSCRIPT_VERSION;
    const banner = $("#userscript-banner");
    const bannerTitle = $("#userscript-banner-title");
    const bannerSub = $("#userscript-banner-sub");
    const bannerInstallBtn = $("#btn-banner-install-us");
    const bannerNeverBtn = $("#btn-banner-never-us");
    const setBadge = $("#settings-us-badge");
    const setBtn = $("#btn-settings-install-us");
    const libBtn = $("#btn-lib-install-us");

    if (setBadge) {
      if (outdated) {
        setBadge.textContent = `Update Available (v${ver} → v${LATEST_USERSCRIPT_VERSION})`;
      } else if (installed) {
        setBadge.textContent = `Userscript Installed (v${ver})`;
      } else {
        setBadge.textContent = "Not Installed";
      }
      setBadge.classList.toggle("ok", installed && !outdated);
      setBadge.classList.toggle("warn", outdated);
    }
    if (setBtn) {
      if (outdated) {
        setBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-refresh"/></svg> Update to v${LATEST_USERSCRIPT_VERSION}`;
      } else if (installed) {
        setBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-refresh"/></svg> Reinstall / Update`;
      } else {
        setBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-download"/></svg> Install Userscript`;
      }
      setBtn.classList.toggle("primary", !installed || outdated);
      setBtn.classList.toggle("secondary", installed && !outdated);
    }
    if (libBtn) {
      libBtn.classList.toggle("hidden", installed && !outdated);
      if (outdated) {
        libBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-refresh"/></svg> Update Userscript (v${LATEST_USERSCRIPT_VERSION})`;
      } else {
        libBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-download"/></svg> Install Sketchfab Userscript`;
      }
    }

    if (banner) {
      if (outdated) {
        let skipped = false;
        let dismissedUpd = false;
        try { skipped = localStorage.getItem(SKIP_VER_KEY) === "1"; } catch (_) {}
        try { dismissedUpd = sessionStorage.getItem(DISMISS_UPD_KEY) === "1"; } catch (_) {}
        banner.classList.add("is-update");
        banner.classList.remove("is-offer");
        if (bannerTitle) bannerTitle.textContent = `Sketchfab Userscript update available (v${ver} → v${LATEST_USERSCRIPT_VERSION})`;
        if (bannerSub) bannerSub.innerHTML = `Fixes "Sign in to Sketchfab first" when you are already logged in: downloads now use your Sketchfab session.`;
        if (bannerInstallBtn) bannerInstallBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-refresh"/></svg> Update to v${LATEST_USERSCRIPT_VERSION}`;
        if (bannerNeverBtn) bannerNeverBtn.textContent = `Skip v${LATEST_USERSCRIPT_VERSION}`;
        banner.classList.toggle("hidden", skipped || dismissedUpd);
      } else if (!installed) {
        let never = false;
        let dismissed = false;
        try { never = localStorage.getItem(NEVER_KEY) === "1"; } catch (_) {}
        try { dismissed = sessionStorage.getItem(DISMISS_KEY) === "1"; } catch (_) {}
        banner.classList.remove("is-update");
        banner.classList.add("is-offer"); // the install offer shows on Asset Library only (style.css)
        if (bannerTitle) bannerTitle.textContent = "Sketchfab Userscript not detected";
        if (bannerSub) bannerSub.innerHTML = `Adds a 1-click <em>Import to HoloBurn</em> button on Sketchfab 3D model pages to send models &amp; textures straight to your library. You can install it anytime in <strong>Settings</strong> or <strong>Asset Library</strong>.`;
        if (bannerInstallBtn) bannerInstallBtn.innerHTML = `<svg class="ico ico-sm"><use href="#i-download"/></svg> Install Userscript`;
        if (bannerNeverBtn) bannerNeverBtn.textContent = "Never Show Again";
        banner.classList.toggle("hidden", never || dismissed);
      } else {
        banner.classList.remove("is-update");
        banner.classList.add("hidden");
      }
    }
  }

  $("#btn-banner-dismiss-us")?.addEventListener("click", () => {
    const isUpd = $("#userscript-banner")?.classList.contains("is-update");
    try { sessionStorage.setItem(isUpd ? DISMISS_UPD_KEY : DISMISS_KEY, "1"); } catch (_) {}
    $("#userscript-banner")?.classList.add("hidden");
  });

  $("#btn-banner-never-us")?.addEventListener("click", () => {
    const isUpd = $("#userscript-banner")?.classList.contains("is-update");
    try { localStorage.setItem(isUpd ? SKIP_VER_KEY : NEVER_KEY, "1"); } catch (_) {}
    $("#userscript-banner")?.classList.add("hidden");
  });

  ["#btn-banner-install-us", "#btn-settings-install-us", "#btn-lib-install-us"].forEach((sel) => {
    $(sel)?.addEventListener("click", () => {
      try { sessionStorage.setItem(PENDING_KEY, LATEST_USERSCRIPT_VERSION); } catch (_) {}
      // Let the browser follow the link to the userscript manager first.
      setTimeout(refreshUserscriptUI, 0);
    });
  });

  window.addEventListener("holoburn-userscript-ready", refreshUserscriptUI);
  // Give Tampermonkey/Violentmonkey document-idle a brief beat before showing banner
  setTimeout(refreshUserscriptUI, 350);
  setTimeout(refreshUserscriptUI, 1200);
})();

// ── Raw disc-probe Output Modal ──
(function initDriveRawModal() {
  const modal = $("#drive-raw-modal");
  const openBtn = $("#btn-drive-raw-modal");
  const closeBtn = $("#btn-drive-raw-close");
  const copyBtn = $("#btn-drive-raw-copy");
  if (!modal || !openBtn) return;
  const close = () => modal.classList.add("hidden");
  openBtn.addEventListener("click", () => modal.classList.remove("hidden"));
  closeBtn?.addEventListener("click", close);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !modal.classList.contains("hidden")) close();
  });
  copyBtn?.addEventListener("click", async () => {
    const txt = $("#drive-raw")?.textContent || "";
    let copied = true;
    try {
      await navigator.clipboard.writeText(txt);
    } catch (_) { // no clipboard access (plain http): select the text and copy it the old way
      const r = document.createRange();
      r.selectNodeContents($("#drive-raw"));
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      copied = document.execCommand("copy");
    }
    if (copied) toast("Copied", "ok");
    else toast("Could not copy. Select the text and press Ctrl+C.", "error");
  });
})();

// ── Preview control value readouts (.pv-val next to each slider) ──
(function initPreviewValueReadouts() {
  const fmt = {
    x: (v) => `${v.toFixed(1)}×`,
    signed: (v) => (Math.abs(v) < 0.005 ? "0" : `${v > 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}`),
    angle: (v) => `Image ${Math.round(v) + 1}`,
    deg: (v) => `${Math.round(v)}°`,
  };
  const outs = $$(".pv-row .pv-val")
    .filter((out) => !out.closest(".optical-led-controls") && out.dataset.fmt && fmt[out.dataset.fmt])
    .map((out) => ({
      out,
      input: out.parentElement.querySelector('input[type="range"]'),
      f: fmt[out.dataset.fmt],
    }))
    .filter((o) => o.input);
  const sync = () => outs.forEach(({ out, input, f }) => {
    const t = input.dataset.empty ? "–" : f(parseFloat(input.value) || 0);
    if (out.textContent !== t) out.textContent = t;
  });
  outs.forEach(({ input }) => input.addEventListener("input", sync));
  // Auto-wiggle / auto-tilt move the sliders from code without firing input events.
  setInterval(() => { if (!document.hidden) sync(); }, 150);
  sync();
})();

// Redraw mesh previews once a model's texture image has decoded.
window.addEventListener("holoburn-mesh-texture-ready", () => {
  if (typeof drawLibPreviewCanvas === "function") drawLibPreviewCanvas();
  if (typeof drawHoloPreview === "function") requestAnimationFrame(drawHoloPreview);
});

// ── Reset-to-default buttons on the hologram angle fields ──
// Appear only while a field differs from its default; Views/Turn follow Settings.
(function initFieldResets() {
  const groups = [
    ["#form-hologram", {
      views: () => appSettings.default_views ?? 3,
      views_depth: () => appSettings.default_views ?? 3,
      turn: () => appSettings.default_turn ?? 6,
      yaw: () => 0,
      pitch: () => 0,
      zoom: () => 1,
    }],
    ["#form-tilt", { rotate: () => 0 }],
  ];
  const items = [];
  groups.forEach(([formSel, defaults]) => {
  const form = $(formSel);
  if (!form) return;
  Object.entries(defaults).forEach(([name, def]) => {
    const input = form.querySelector(`input[name="${name}"]`);
    const row = input?.closest("label")?.querySelector(".label-row");
    if (!row) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "field-reset";
    btn.innerHTML = '<svg class="ico ico-sm"><use href="#i-refresh"/></svg>';
    row.appendChild(btn);
    const label = row.firstChild?.textContent?.trim() || name;
    const sync = () => {
      const d = Number(def());
      const off = Math.abs((parseFloat(input.value) || 0) - d) > 1e-9 || input.value === "";
      btn.classList.toggle("is-shown", off);
      btn.tabIndex = off ? 0 : -1;
      btn.title = `Reset to ${d}`;
      btn.setAttribute("aria-label", `Reset ${label} to ${d}`);
    };
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      input.value = String(def());
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      sync();
      input.focus();
    });
    input.addEventListener("input", sync);
    input.addEventListener("change", sync);
    items.push(sync);
  });
  });
  window.syncFieldResets = () => items.forEach((f) => f());
  window.syncFieldResets();
})();

// ── Shader Library Modal & Live Parametric Editor ──
const _shaderLibState = {
  target: "library", // "library" | "hologram"
  selectedId: "standard",
  isNew: false,
  dirty: false,
  edited: false, // changed by hand and not saved: closing or switching asks first
  params: { ...DEFAULT_SHADER_PARAMS },
  yaw: 18,
  pitch: 8,
  zoom: 1.35,
  panX: 0,
  panY: 0,
  dragging: false,
  dragMode: "rotate",
  dragPointerId: null,
  lastX: 0,
  lastY: 0,
  fallbackMesh: null,
};

function _getShaderPreviewFallbackMesh() {
  if (_shaderLibState.fallbackMesh) return _shaderLibState.fallbackMesh;
  // Procedural UV sphere so the Shader Library preview works even with no model selected
  const stacks = 22, slices = 32;
  const vertices = [];
  const faces = [];
  for (let i = 0; i <= stacks; i++) {
    const v = i / stacks;
    const phi = v * Math.PI;
    for (let j = 0; j <= slices; j++) {
      const u = j / slices;
      const theta = u * Math.PI * 2;
      vertices.push([
        Math.sin(phi) * Math.cos(theta) * 0.82,
        Math.cos(phi) * 0.82,
        Math.sin(phi) * Math.sin(theta) * 0.82,
      ]);
    }
  }
  const stride = slices + 1;
  for (let i = 0; i < stacks; i++) {
    for (let j = 0; j < slices; j++) {
      const a = i * stride + j;
      const b = a + stride;
      faces.push([a, b, a + 1]);
      faces.push([b, b + 1, a + 1]);
    }
  }
  _shaderLibState.fallbackMesh = { vertices, faces };
  return _shaderLibState.fallbackMesh;
}

const SHADER_SLIDER_KEYS = [
  "ambient",
  "diffuse",
  "diffuse_gamma",
  "fill",
  "spec_strength",
  "spec_power",
  "rim_strength",
  "rim_power",
  "cel_steps",
  "outline_width",
  "albedo_mix",
  "contrast",
];

function _formatShaderParamVal(key, val) {
  if (key === "cel_steps") return Number(val) >= 2 ? `${Math.round(val)}×` : "Off";
  if (key === "albedo_mix") return `${Math.round(Number(val) * 100)}%`;
  if (key === "spec_power") return String(Math.round(Number(val)));
  return Number(val).toFixed(2);
}

function _syncShaderEditorInputs() {
  const p = _shaderLibState.params;
  SHADER_SLIDER_KEYS.forEach((k) => {
    const inp = $(`#sh-p-${k}`);
    const out = $(`#sh-v-${k}`);
    if (inp) inp.value = String(p[k] ?? DEFAULT_SHADER_PARAMS[k]);
    if (out) out.textContent = _formatShaderParamVal(k, p[k] ?? DEFAULT_SHADER_PARAMS[k]);
  });
  if ($("#sh-p-unlit")) $("#sh-p-unlit").checked = !!p.unlit;
  if ($("#sh-p-invert")) $("#sh-p-invert").checked = !!p.invert;
}

function _drawShaderLibPreview() {
  const canvas = $("#shader-lib-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const w = canvas.width, h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  const mesh =
    (_shaderLibState.target === "hologram" ? holoPreviewState.mesh : libState.previewMesh) ||
    libState.previewMesh ||
    holoPreviewState.mesh ||
    _getShaderPreviewFallbackMesh();
  const holoView = !!$("#shader-lib-holo-view")?.checked;
  renderMeshToCtx(
    ctx,
    mesh,
    _shaderLibState.yaw,
    _shaderLibState.pitch,
    _shaderLibState.zoom,
    w / 2 + (_shaderLibState.panX || 0),
    h / 2 + (_shaderLibState.panY || 0),
    Math.min(w, h) * 0.45,
    0,
    {
      fullCanvas: true,
      studioMode: !holoView,
      shader_params: _shaderLibState.params,
    }
  );
}

function _renderShaderLibLists() {
  const bEl = $("#shader-lib-builtin-list");
  const cEl = $("#shader-lib-custom-list");
  const renderItem = (s) => {
    const active = !_shaderLibState.isNew && _shaderLibState.selectedId === s.id;
    return `<button type="button" class="shader-lib-item ${active ? "active" : ""}" aria-pressed="${active}" data-sh-id="${escapeHtml(s.id)}" title="${escapeHtml(s.label)}">
      <span>${escapeHtml(s.label)}</span>
      <span class="sh-tag">${s.builtin ? "built-in" : "custom"}</span>
    </button>`;
  };
  // Rebuilding the lists drops the focus: put it back on the same preset.
  const focusedId = document.activeElement?.closest?.(".shader-lib-item[data-sh-id]")?.dataset.shId;
  if (bEl) bEl.innerHTML = SHADER_REGISTRY.builtin.map(renderItem).join("");
  if (cEl) {
    cEl.innerHTML = SHADER_REGISTRY.library.length
      ? SHADER_REGISTRY.library.map(renderItem).join("")
      : `<div class="muted" style="font-size:var(--fs-sm);padding:4px 6px">No custom shaders yet. Tweak any preset and click Save Preset.</div>`;
  }
  const modal = $("#shader-library-modal");
  modal?.querySelectorAll(".shader-lib-item[data-sh-id]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (await confirmDiscardShaderEdits()) _selectShaderInModal(btn.dataset.shId);
    });
    if (btn.dataset.shId === focusedId) btn.focus();
  });
}

async function confirmDiscardShaderEdits() {
  if (!_shaderLibState.edited) return true;
  const ok = await confirmDialog({
    title: "Discard Shader Changes?",
    alertHtml: "Your changes to this shader are not saved.",
    okText: "Discard Changes",
    danger: true,
  });
  if (ok) _shaderLibState.edited = false;
  return !!ok;
}

// The label says what the button will do: an edited preset is saved first.
function syncShaderApplyLabel() {
  const btn = $("#btn-shader-lib-apply");
  if (!btn) return;
  const entry = _shaderLibState.isNew ? null : getShaderEntry(_shaderLibState.selectedId);
  if (!_shaderLibState.isNew && !_shaderLibState.dirty) btn.textContent = "Apply to Model";
  else btn.textContent = entry && !entry.builtin ? "Update Preset & Apply" : "Save as Custom & Apply";
}

function markShaderEdited() {
  _shaderLibState.dirty = true;
  _shaderLibState.edited = true;
  syncShaderApplyLabel();
}

function _selectShaderInModal(shaderId) {
  const entry = getShaderEntry(shaderId);
  _shaderLibState.selectedId = entry.id;
  _shaderLibState.isNew = false;
  _shaderLibState.dirty = false;
  _shaderLibState.edited = false;
  _shaderLibState.params = { ...DEFAULT_SHADER_PARAMS, ...(entry.params || {}) };
  syncShaderApplyLabel();
  if ($("#sh-edit-label")) $("#sh-edit-label").value = entry.label || "";
  if ($("#sh-edit-desc")) $("#sh-edit-desc").value = entry.description || "";
  if ($("#shader-lib-desc")) $("#shader-lib-desc").textContent = entry.description || "";
  const delBtn = $("#btn-shader-lib-delete");
  if (delBtn) delBtn.classList.toggle("hidden", !!entry.builtin);
  const saveBtn = $("#btn-shader-lib-save");
  if (saveBtn) saveBtn.textContent = entry.builtin ? "Save as Custom" : "Update Preset";
  if ($("#shader-lib-status")) $("#shader-lib-status").textContent = "";
  _syncShaderEditorInputs();
  _renderShaderLibLists();
  _drawShaderLibPreview();
}

function openShaderLibraryModal(target = "library") {
  const modal = $("#shader-library-modal");
  if (!modal) return;
  _shaderLibState.target = target;
  const curId =
    target === "hologram"
      ? $("#holo-shader-mode")?.value || "standard"
      : libState.selectedItem?.shader_mode || $("#lib-shader-select")?.value || "standard";
  modal.classList.remove("hidden");
  _selectShaderInModal(curId);
}

function closeShaderLibraryModal() {
  _shaderLibState.edited = false;
  $("#shader-library-modal")?.classList.add("hidden");
}

async function requestCloseShaderLibrary() {
  if (await confirmDiscardShaderEdits()) closeShaderLibraryModal();
}

function _applyShaderIdToTarget(shaderId) {
  refreshAllShaderSelects();
  if (_shaderLibState.target === "hologram") {
    const sel = $("#holo-shader-mode");
    if (sel) {
      sel.value = shaderId;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    }
  } else {
    const sel = $("#lib-shader-select");
    if (sel) {
      sel.value = shaderId;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
}

async function _saveShaderFromModal() {
  const statusEl = $("#shader-lib-status");
  const curEntry = _shaderLibState.isNew ? null : getShaderEntry(_shaderLibState.selectedId);
  let label = ($("#sh-edit-label")?.value || "").trim();
  const desc = ($("#sh-edit-desc")?.value || "").trim();
  if (!label) {
    if (statusEl) statusEl.textContent = "Enter a preset name first.";
    $("#sh-edit-label")?.focus();
    return null;
  }
  const payload = {
    label,
    description: desc,
    params: _shaderLibState.params,
  };
  if (curEntry && !curEntry.builtin && !_shaderLibState.isNew) {
    payload.id = curEntry.id;
  } else if (curEntry && curEntry.builtin && label.toLowerCase() === curEntry.label.toLowerCase()) {
    payload.label = `${label} (Custom)`;
    if ($("#sh-edit-label")) $("#sh-edit-label").value = payload.label;
  }
  try {
    const res = await fetch("/api/shaders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Failed to save shader");
    if (Array.isArray(data.builtin)) SHADER_REGISTRY.builtin = data.builtin;
    if (Array.isArray(data.custom)) SHADER_REGISTRY.library = data.custom;
    refreshAllShaderSelects();
    _selectShaderInModal(data.shader.id);
    if (statusEl) statusEl.textContent = `Saved "${data.shader.label}".`;
    return data.shader;
  } catch (err) {
    if (statusEl) statusEl.textContent = `Error: ${failReason(err)}`;
    return null;
  }
}

(function bindShaderLibraryModal() {
  $("#btn-shader-lib-close")?.addEventListener("click", requestCloseShaderLibrary);
  $("#shader-library-modal")?.addEventListener("click", (e) => {
    if (e.target === e.currentTarget) requestCloseShaderLibrary();
  });
  ["#sh-edit-label", "#sh-edit-desc"].forEach((sel) => $(sel)?.addEventListener("input", markShaderEdited));

  // 3D Hologram Render Shader slot: Edit opens the modal on the current shader, New starts a blank one.
  $("#btn-holo-shader-edit")?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation(); // the slot card opens the picker on any click
    openShaderLibraryModal("hologram");
  });
  $("#btn-holo-shader-new")?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    openShaderLibraryModal("hologram");
    $("#btn-shader-lib-new")?.click();
  });

  $("#btn-shader-lib-new")?.addEventListener("click", async () => {
    if (!(await confirmDiscardShaderEdits())) return;
    _shaderLibState.isNew = true;
    _shaderLibState.dirty = true;
    syncShaderApplyLabel();
    if ($("#sh-edit-label")) $("#sh-edit-label").value = "";
    if ($("#sh-edit-desc")) $("#sh-edit-desc").value = "";
    if ($("#shader-lib-desc")) $("#shader-lib-desc").textContent = "Custom shader — adjust sliders and click Save Preset.";
    $("#btn-shader-lib-delete")?.classList.add("hidden");
    if ($("#btn-shader-lib-save")) $("#btn-shader-lib-save").textContent = "Save Preset";
    if ($("#shader-lib-status")) $("#shader-lib-status").textContent = "";
    _renderShaderLibLists();
    $("#sh-edit-label")?.focus();
  });

  $("#btn-shader-lib-export")?.addEventListener("click", () => {
    const statusEl = $("#shader-lib-status");
    const entry = _shaderLibState.isNew ? null : getShaderEntry(_shaderLibState.selectedId);
    const label = ($("#sh-edit-label")?.value || entry?.label || "Custom Shader").trim();
    const description = ($("#sh-edit-desc")?.value || entry?.description || "").trim();
    const payload = {
      format: "holoburn-shader-v1",
      label,
      description,
      params: { ...DEFAULT_SHADER_PARAMS, ...(_shaderLibState.params || {}) },
    };
    const slug = (label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "shader").slice(0, 40);
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `holoburn-shader-${slug}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    if (statusEl) statusEl.textContent = `Exported "${label}" as JSON.`;
  });

  $("#btn-shader-lib-import")?.addEventListener("click", async () => {
    const input = $("#shader-lib-import-file");
    if (!input || !(await confirmDiscardShaderEdits())) return;
    input.value = "";
    input.click();
  });

  $("#shader-lib-import-file")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    const statusEl = $("#shader-lib-status");
    if (!file) return;
    try {
      const text = await file.text();
      let parsed;
      try {
        parsed = JSON.parse(text);
      } catch {
        throw new Error("File is not valid JSON");
      }
      const res = await fetch("/api/shaders/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(parsed),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Import failed");
      if (Array.isArray(data.builtin)) SHADER_REGISTRY.builtin = data.builtin;
      if (Array.isArray(data.custom)) SHADER_REGISTRY.library = data.custom;
      refreshAllShaderSelects();
      const first = data.imported?.[0];
      if (first) _selectShaderInModal(first.id);
      if (statusEl) {
        statusEl.textContent =
          data.count === 1 && first
            ? `Imported "${first.label}".`
            : `Imported ${data.count} shader presets.`;
      }
    } catch (err) {
      if (statusEl) statusEl.textContent = `Import error: ${failReason(err)}`;
    } finally {
      e.target.value = "";
    }
  });

  SHADER_SLIDER_KEYS.forEach((k) => {
    $(`#sh-p-${k}`)?.addEventListener("input", (e) => {
      _shaderLibState.params[k] = k === "cel_steps" ? parseInt(e.target.value, 10) || 0 : parseFloat(e.target.value);
      markShaderEdited();
      const out = $(`#sh-v-${k}`);
      if (out) out.textContent = _formatShaderParamVal(k, _shaderLibState.params[k]);
      _drawShaderLibPreview();
    });
  });
  $("#sh-p-unlit")?.addEventListener("change", (e) => {
    _shaderLibState.params.unlit = !!e.target.checked;
    markShaderEdited();
    _drawShaderLibPreview();
  });
  $("#sh-p-invert")?.addEventListener("change", (e) => {
    _shaderLibState.params.invert = !!e.target.checked;
    markShaderEdited();
    _drawShaderLibPreview();
  });
  $("#shader-lib-holo-view")?.addEventListener("change", _drawShaderLibPreview);

  $("#btn-shader-lib-save")?.addEventListener("click", () => {
    _saveShaderFromModal();
  });

  $("#btn-shader-lib-apply")?.addEventListener("click", async () => {
    let targetId = _shaderLibState.selectedId;
    let savedLabel = "";
    if (_shaderLibState.isNew || _shaderLibState.dirty) {
      const saved = await _saveShaderFromModal();
      if (!saved) return;
      targetId = saved.id;
      savedLabel = saved.label;
    }
    _applyShaderIdToTarget(targetId);
    closeShaderLibraryModal();
    if (savedLabel) toast(`Saved "${savedLabel}" and applied it.`, "success");
  });

  $("#btn-shader-lib-delete")?.addEventListener("click", async () => {
    const entry = getShaderEntry(_shaderLibState.selectedId);
    if (!entry || entry.builtin) return;
    const ok = await confirmDialog({
      title: "Delete Shader?",
      alertHtml: `Delete custom shader <strong>${escapeHtml(entry.label)}</strong>?`,
      details: "Models using this custom shader will fall back to Standard (Smooth).",
      okText: "Delete Shader",
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await fetch(`/api/shaders/${encodeURIComponent(entry.id)}`, { method: "DELETE" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Delete failed");
      if (Array.isArray(data.custom)) SHADER_REGISTRY.library = data.custom;
      refreshAllShaderSelects();
      _selectShaderInModal("standard");
      if ($("#shader-lib-status")) $("#shader-lib-status").textContent = `Deleted "${entry.label}".`;
    } catch (err) {
      if ($("#shader-lib-status")) $("#shader-lib-status").textContent = `Error: ${failReason(err)}`;
    }
  });

  const canvas = $("#shader-lib-canvas");
  if (canvas) {
    canvas.addEventListener("contextmenu", (e) => e.preventDefault());
    canvas.addEventListener("mousedown", (e) => {
      if (e.button === 1) e.preventDefault();
    });
    canvas.addEventListener("auxclick", (e) => {
      if (e.button === 1) e.preventDefault();
    });
    canvas.addEventListener("pointerdown", (e) => {
      const isPan = e.button === 2 || e.button === 1 || e.shiftKey;
      if (isPan) e.preventDefault();
      _shaderLibState.dragging = true;
      _shaderLibState.dragMode = isPan ? "pan" : "rotate";
      _shaderLibState.dragPointerId = e.pointerId;
      _shaderLibState.lastX = e.clientX;
      _shaderLibState.lastY = e.clientY;
      try { canvas.setPointerCapture?.(e.pointerId); } catch (_) {}
    });
    canvas.addEventListener("pointermove", (e) => {
      if (!_shaderLibState.dragging || e.pointerId !== _shaderLibState.dragPointerId) return;
      const dx = e.clientX - _shaderLibState.lastX;
      const dy = e.clientY - _shaderLibState.lastY;
      _shaderLibState.lastX = e.clientX;
      _shaderLibState.lastY = e.clientY;
      if (_shaderLibState.dragMode === "pan") {
        const rect = canvas.getBoundingClientRect();
        const scaleX = rect.width ? canvas.width / rect.width : 1;
        const scaleY = rect.height ? canvas.height / rect.height : 1;
        const maxPan = Math.round(280 * Math.max(1, _shaderLibState.zoom || 1));
        _shaderLibState.panX = Math.max(-maxPan, Math.min(maxPan, (_shaderLibState.panX || 0) + dx * scaleX));
        _shaderLibState.panY = Math.max(-maxPan, Math.min(maxPan, (_shaderLibState.panY || 0) + dy * scaleY));
      } else {
        _shaderLibState.yaw += dx * 0.7;
        _shaderLibState.pitch = Math.max(-85, Math.min(85, _shaderLibState.pitch + dy * 0.6));
      }
      _drawShaderLibPreview();
    });
    const endDrag = (e) => {
      if (!_shaderLibState.dragging || e.pointerId !== _shaderLibState.dragPointerId) return;
      _shaderLibState.dragging = false;
      _shaderLibState.dragPointerId = null;
    };
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);
    canvas.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
        _shaderLibState.zoom = Math.max(0.35, Math.min(8.0, _shaderLibState.zoom * factor));
        const maxPan = Math.round(280 * Math.max(1, _shaderLibState.zoom));
        _shaderLibState.panX = Math.max(-maxPan, Math.min(maxPan, _shaderLibState.panX || 0));
        _shaderLibState.panY = Math.max(-maxPan, Math.min(maxPan, _shaderLibState.panY || 0));
        _drawShaderLibPreview();
      },
      { passive: false }
    );
    canvas.addEventListener("dblclick", () => {
      _shaderLibState.yaw = 0;
      _shaderLibState.pitch = 0;
      _shaderLibState.zoom = 1.35;
      _shaderLibState.panX = 0;
      _shaderLibState.panY = 0;
      _drawShaderLibPreview();
    });
  }
  $("#btn-shader-lib-zoom-in")?.addEventListener("click", () => {
    _shaderLibState.zoom = Math.min(8.0, _shaderLibState.zoom * 1.25);
    _drawShaderLibPreview();
  });
  $("#btn-shader-lib-zoom-out")?.addEventListener("click", () => {
    _shaderLibState.zoom = Math.max(0.35, _shaderLibState.zoom / 1.25);
    _drawShaderLibPreview();
  });
  $("#btn-shader-lib-zoom-reset")?.addEventListener("click", () => {
    _shaderLibState.yaw = 0;
    _shaderLibState.pitch = 0;
    _shaderLibState.zoom = 1.35;
    _shaderLibState.panX = 0;
    _shaderLibState.panY = 0;
    _drawShaderLibPreview();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("#shader-library-modal")?.classList.contains("hidden")) {
      requestCloseShaderLibrary();
    }
  });

  loadShaderLibrary();
})();
// =========================================================================
// Projects Tab & Portable .holoburn Bundles
// =========================================================================
var projectsState = {
  items: [],
  query: "",
  kind: "",
  sort: "newest",
  activeProjectId: null,
  openId: null, // Projects table: the expanded row
  openSeq: 0,
  shown: {}, // kind -> true while that tab's form holds an opened (or just saved) project
};

function _captureCanvasThumb(canvasId) {
  const c = $(canvasId);
  if (!c) return null;
  // Saved thumbnails stay dark in both themes: in the light theme, repaint dark for the capture, then back.
  const redraw = {
    "#preview-disc-canvas": () => drawDiscCanvas(c, $("#preview-size-info"), getHoloFormVals()),
    "#tilt-preview-canvas": drawTiltArtPreview,
    "#art2d-preview-canvas": drawArt2dPreview,
    "#zoe-preview-canvas": drawZoetropeCanvas,
  }[canvasId];
  const bake = !!redraw && pvTok().light;
  try {
    if (bake) {
      pvBakeDark = true;
      redraw();
    }
    return c.toDataURL("image/png");
  } catch (_) {
    return null;
  } finally {
    if (bake) {
      pvBakeDark = false;
      redraw();
    }
  }
}

function snapshotProjectFromTab(kind) {
  if (kind === "hologram") {
    const form = $("#form-hologram");
    const params = snapshotHologramParams();
    const lid = $("#holo-library-item-id")?.value || "";
    const libName = $("#holo-library-name")?.textContent || "";
    const name = (form?.querySelector('[name="name"]')?.value || "").trim() || "my-holo";
    const preset = form?.querySelector('[name="preset"]')?.value || "dvd-5-120mm";
    const shaderId = $("#holo-shader-mode")?.value || "standard";
    params.sample_model = $("#sample-model-select")?.value || "";
    params.sample_depth = $("#sample-depth-select")?.value || "";
    params.sample_frames = $("#sample-frames-select")?.value || "";
    params.sample_sbs = $("#sample-sbs-select")?.value || "";
    params.sample_two = $("#sample-two-select")?.value || "";
    params.views_depth = form?.querySelector('[name="views_depth"]')?.value || "3";
    params.strength = form?.querySelector('[name="strength"]')?.value || "3";
    params.focus = form?.querySelector('[name="focus"]')?.value || "0.5";
    params.invert_depth = !!form?.querySelector('[name="invert_depth"]')?.checked;
    if (params.mode === "depth") params.views = params.views_depth;
    Object.assign(params, projectCarryFields("hologram", params.mode, (k) => params[k]));
    return {
      name,
      kind: "hologram",
      mode: params.mode || "model",
      preset,
      library_item_id: lid || null,
      library_item_name: lid ? libName : null,
      shader_id: shaderId,
      params,
      thumbnail_data_url: _captureCanvasThumb("#preview-disc-canvas"),
    };
  }
  if (kind === "tilt") {
    const form = $("#form-tilt");
    const lid = $("#tilt-library-item-id")?.value || "";
    const libName = document.querySelector('.lib-slot[data-lib-slot="tilt"] .lib-slot-name')?.textContent || "";
    const name = (form?.querySelector('[name="name"]')?.value || "").trim() || "tilt-art";
    const preset = form?.querySelector('[name="preset"]')?.value || "dvd-5-120mm";
    return {
      name,
      kind: "tilt",
      mode: "tilt",
      preset,
      library_item_id: lid || null,
      library_item_name: lid ? libName : null,
      params: {
        preset,
        width: form?.querySelector('[name="width"]')?.value || "116",
        move_x: form?.querySelector('[name="move_x"]')?.value || "0",
        move_y: form?.querySelector('[name="move_y"]')?.value || "-41",
        rotate: form?.querySelector('[name="rotate"]')?.value || "0",
        parallax_axis: $("#tilt-parallax-input")?.value || "horizontal",
        gratings: form?.querySelector('[name="gratings"]')?.value || "",
        threshold: form?.querySelector('[name="threshold"]')?.value || "",
        ...bdrValues(form),
        ...projectCarryFields("tilt", undefined, () => ""),
      },
      thumbnail_data_url: _captureCanvasThumb("#tilt-preview-canvas"),
    };
  }
  if (kind === "art2d") {
    const form = $("#form-art2d");
    const lid = $("#art2d-library-item-id")?.value || "";
    const libName = document.querySelector('.lib-slot[data-lib-slot="art2d"] .lib-slot-name')?.textContent || "";
    const name = (form?.querySelector('[name="name"]')?.value || "").trim() || "disc-art";
    return {
      name,
      kind: "art2d",
      mode: "art2d",
      preset: form?.querySelector('[name="preset"]')?.value || "dvd-5-120mm",
      library_item_id: lid || null,
      library_item_name: lid ? libName : null,
      params: {
        sample_image: $("#sample-art2d-select")?.value || "",
        ...Object.fromEntries(ART2D_LAYOUT_FIELDS.map((k) => [k, form?.querySelector(`[name="${k}"]`)?.value])),
        shades: ((box) => box?.disabled ? box.dataset.userChecked === "true" : !!box?.checked)(form?.querySelector('[name="shades"]')),
        ...bdrValues(form),
      },
      thumbnail_data_url: _captureCanvasThumb("#art2d-preview-canvas"),
    };
  }
  // zoetrope
  const form = $("#form-zoetrope");
  const lid = $("#zoetrope-library-item-id")?.value || "";
  const libName = document.querySelector('.lib-slot[data-lib-slot="zoetrope"] .lib-slot-name')?.textContent || "";
  const name = (form?.querySelector('[name="name"]')?.value || "").trim() || "zoetrope";
  const preset = form?.querySelector('[name="preset"]')?.value || "dvd-5-120mm";
  return {
    name,
    kind: "zoetrope",
    mode: "zoetrope",
    preset,
    library_item_id: lid || null,
    library_item_name: lid ? libName : null,
    params: {
      preset,
      frames: form?.querySelector('[name="frames"]')?.value || "16",
      engine: form?.querySelector('[name="engine"]')?.value || "tilt",
      invert: !!form?.querySelector('[name="invert"]')?.checked,
      threshold: form?.querySelector('[name="threshold"]')?.value || "",
      sample_media: $("#sample-zoe-select")?.value || "",
      ...bdrValues(form),
    },
    thumbnail_data_url: _captureCanvasThumb("#zoe-preview-canvas"),
  };
}

async function saveCurrentTabAsProject(kind, { exportAfter = false } = {}) {
  const snap = snapshotProjectFromTab(kind);
  // The tab's Mixtape choice, so that regenerating the project repeats it.
  snap.params.mixtape_enabled = $(`#form-${kind} [data-mixtape-enabled-input]`)?.value === "true";
  if (exportAfter) return exportTabProject(snap);
  const prompted = await confirmDialog({ title: "Save Project", alertHtml: "Name this project.", okText: "Save Project", askText: { label: "Project Name", value: snap.name || "my-project" } });
  if (!prompted) return null;
  snap.name = prompted;
  try {
    const res = await fetch("/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(snap),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Failed to save project");
    }
    const data = await res.json();
    projectsState.items = data.projects || projectsState.items;
    projectsState.activeProjectId = data.project?.id || null;
    projectsState.shown[kind] = true;
    renderProjectsGrid();
    toast(`Saved project "${snap.name}"`, "ok");
    return data.project;
  } catch (e) {
    toast(failReason(e), "err");
    return null;
  }
}

// "Export .holoburn": a file of what the form shows. No saved project is changed or added.
async function exportTabProject(snap) {
  try {
    const res = await fetch("/api/projects/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(snap),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Failed to export project");
    }
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = `${snap.name}.holoburn`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (e) {
    toast(failReason(e), "err");
  }
  return null;
}

async function openProjectInStudio(proj) {
  if (!proj) return;
  const seq = ++projectsState.openSeq; // a later Open wins over a slow earlier one
  projectsState.activeProjectId = proj.id || null;
  const kind = proj.kind || "hologram";
  const params = proj.params || {};
  const filled = () => {
    projectsState.shown[kind] = true; // a changed default in Settings leaves this form alone
    if (typeof params.mixtape_enabled === "boolean") window.setGeneratorMixtapeChoice?.(`form-${kind}`, params.mixtape_enabled);
  };

  // Ensure library item is fetched if linked
  let libItem = null;
  if (proj.library_item_id) {
    try {
      const r = await fetch(`/api/library/${encodeURIComponent(proj.library_item_id)}`);
      if (r.ok) libItem = (await r.json()).item || null;
    } catch (_) {}
    if (seq !== projectsState.openSeq) return;
    if (!libItem) {
      toast("The asset this project used is not in the library. Pick it again before Generate.", "warn", null, true);
    }
  }

  if (kind === "hologram") {
    const form = $("#form-hologram");
    if (form) {
      const nameIn = form.querySelector('[name="name"]');
      if (nameIn && proj.name) nameIn.value = proj.name;
      if (libItem) {
        bindLibraryAssetToTab("hologram", libItem, {
          profile: { params: { preset: proj.preset, ...params }, mode: proj.mode || params.mode },
          switchToTab: true,
        });
      } else {
        clearLibrarySlot("holo3d", { keepPreview: true }); // never leave the previous project's asset selected
        $("#holo-library-banner")?.classList.add("hidden");
        applyHologramParams({ ...params, mode: proj.mode || params.mode || "model", preset: proj.preset || params.preset });
        if (params.sample_model && $("#sample-model-select")) {
          $("#sample-model-select").value = params.sample_model;
          $("#sample-model-select").dispatchEvent(new Event("change", { bubbles: true }));
        }
        if (params.sample_depth && $("#sample-depth-select")) {
          $("#sample-depth-select").value = params.sample_depth;
          $("#sample-depth-select").dispatchEvent(new Event("change", { bubbles: true }));
        }
        switchTab("hologram");
      }
      // Restore depth-specific fields. A project saved by a build has its depth views under "views" only.
      const depthViews = params.views_depth ?? ((proj.mode || params.mode) === "depth" ? params.views : null);
      if (depthViews != null && form.querySelector('[name="views_depth"]')) {
        form.querySelector('[name="views_depth"]').value = depthViews;
      }
      if (params.strength != null && form.querySelector('[name="strength"]')) {
        form.querySelector('[name="strength"]').value = params.strength;
      }
      if (params.focus != null && form.querySelector('[name="focus"]')) {
        form.querySelector('[name="focus"]').value = params.focus;
      }
      if (form.querySelector('[name="invert_depth"]')) {
        form.querySelector('[name="invert_depth"]').checked = !!params.invert_depth;
      }
      if (proj.shader_id && $("#holo-shader-mode")) {
        $("#holo-shader-mode").value = proj.shader_id; // no "change": that would save it on the library asset
      }
      if (nameIn && proj.name) nameIn.value = proj.name;
      carryProjectFields("hologram", params, proj.mode || params.mode);
      scheduleHoloPreview();
      filled();
    }
    return;
  }

  if (kind === "tilt") {
    const form = $("#form-tilt");
    clearLibrarySlot("tilt", { keepPreview: true });
    if (libItem) {
      bindLibraryAssetToSlot("tilt", libItem, { switchToTab: true });
    } else if (params.library_item_id_1) {
      let it = (libState.items || []).find((x) => x.id === params.library_item_id_1) || null;
      if (!it) {
        try {
          const r = await fetch(`/api/library/${encodeURIComponent(params.library_item_id_1)}`);
          if (r.ok) it = (await r.json()).item || null;
        } catch (_) {}
        if (seq !== projectsState.openSeq) return;
      }
      if (it) bindLibraryAssetToSlot("tilt", it, { switchToTab: true });
      else switchTab("tilt");
    } else {
      switchTab("tilt");
    }
    if (form) {
      if (proj.name && form.querySelector('[name="name"]')) form.querySelector('[name="name"]').value = proj.name;
      setFormPreset(form, proj.preset);
      for (const k of ["width", "move_x", "move_y", "rotate", "gratings", "threshold"]) {
        if (params[k] != null && form.querySelector(`[name="${k}"]`)) {
          form.querySelector(`[name="${k}"]`).value = params[k];
        }
      }
      $("#tilt-parallax-input").value = params.parallax_axis || "horizontal";
      restoreBdr(form, params);
      carryProjectFields("tilt", params);
      syncParallaxUI();
      window.syncShadingUI?.();
      updateTiltDrawerSummaries();
      drawTiltArtPreview();
      filled();
    }
    return;
  }

  if (kind === "art2d") {
    const form = $("#form-art2d");
    clearLibrarySlot("art2d", { keepPreview: !!libItem });
    if (libItem) {
      bindLibraryAssetToTab("art2d", libItem, { switchToTab: true });
    } else {
      switchTab("art2d");
    }
    if (form) {
      if (proj.name && form.querySelector('[name="name"]')) form.querySelector('[name="name"]').value = proj.name;
      setFormPreset(form, proj.preset);
      // Older projects have no layout: put the defaults back first.
      $("#btn-art2d-reset-layout")?.click();
      for (const k of ART2D_LAYOUT_FIELDS) {
        const el = form.querySelector(`[name="${k}"]`);
        if (el && params[k] != null) el.value = params[k];
      }
      form.querySelector('[name="repeat"]')?.dispatchEvent(new Event("change"));
      const shades = form.querySelector('[name="shades"]');
      if (shades) {
        if (shades.disabled) shades.dataset.userChecked = String(!!params.shades);
        else shades.checked = !!params.shades;
        shades.dispatchEvent(new Event("change"));
      }
      restoreBdr(form, params);
      if (params.sample_image && $("#sample-art2d-select")) {
        $("#sample-art2d-select").value = params.sample_image;
        $("#sample-art2d-select").dispatchEvent(new Event("change", { bubbles: true }));
      }
      filled();
    }
    return;
  }

  if (kind === "zoetrope") {
    const form = $("#form-zoetrope");
    clearLibrarySlot("zoetrope", { keepPreview: !!libItem });
    if (libItem) {
      bindLibraryAssetToTab("zoetrope", libItem, { switchToTab: true });
    } else {
      switchTab("zoetrope");
    }
    if (form) {
      if (proj.name && form.querySelector('[name="name"]')) form.querySelector('[name="name"]').value = proj.name;
      setFormPreset(form, proj.preset);
      for (const k of ["frames", "engine", "threshold"]) {
        if (params[k] != null && form.querySelector(`[name="${k}"]`)) {
          form.querySelector(`[name="${k}"]`).value = params[k];
        }
      }
      if (form.querySelector('[name="invert"]')) form.querySelector('[name="invert"]').checked = !!params.invert;
      restoreBdr(form, params);
      window.syncShadingUI?.();
      if (params.sample_media && $("#sample-zoe-select")) {
        $("#sample-zoe-select").value = params.sample_media;
        $("#sample-zoe-select").dispatchEvent(new Event("change", { bubbles: true }));
      }
      drawZoetropeCanvas();
      filled();
    }
  }
}

async function reopenOutputProject(outputId) {
  try {
    const res = await fetch(`/api/outputs/${encodeURIComponent(outputId)}/project`);
    if (!res.ok) throw new Error("No saved project state for this ISO");
    const proj = await res.json();
    await openProjectInStudio(proj);
  } catch (e) {
    toast(failReason(e), "err");
  }
}

function _formatProjectTime(ts) {
  if (!ts) return "";
  try {
    return new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  } catch (_) {
    return "";
  }
}

// The server lists the newest first.
function sortProjects(items, sort) {
  if (sort !== "name") return items;
  return [...items].sort((a, b) => String(a.name || "").localeCompare(String(b.name || ""), undefined, { numeric: true, sensitivity: "base" }));
}

function renderProjectsGrid() {
  const grid = $("#projects-grid");
  if (!grid) return;
  const q = projectsState.query.trim().toLowerCase();
  const kind = projectsState.kind;
  const kindLabel = { hologram: "3D Hologram", tilt: "Tilt", art2d: "2D Art", zoetrope: "Zoetrope" };
  // On the very first run there is nothing to search or filter.
  const noProjects = !(projectsState.items || []).length;
  $("#projects-search")?.classList.toggle("hidden", noProjects);
  $("#projects-filters")?.classList.toggle("hidden", noProjects);
  const searched = (projectsState.items || []).filter((p) => {
    if (!q) return true;
    const hay = `${p.name || ""} ${p.library_item_name || ""} ${p.preset || ""} ${p.mode || ""} ${p.kind || ""} ${kindLabel[p.kind] || ""}`.toLowerCase();
    return hay.includes(q);
  });
  const filtered = sortProjects(kind ? searched.filter((p) => p.kind === kind) : searched, projectsState.sort);
  $$("#projects-kind-filters [data-count]").forEach((b) => {
    const k = b.dataset.count;
    b.textContent = String(k ? searched.filter((p) => p.kind === k).length : searched.length);
  });

  if (!filtered.length) {
    const typeOnly = !noProjects && !q && kind;
    const heading = noProjects ? "Make your first disc" : typeOnly ? `No ${kindLabel[kind]} projects yet` : "No matching projects";
    const text = noProjects
      ? "1. Pick a model or picture in the Asset Library (built-in samples are there). 2. Generate a disc image. 3. Burn it in ISOs &amp; Burn. Your settings are then saved here as a project."
      : typeOnly ? "" : "No projects match your search or filter.";
    const buttons = noProjects
      ? `<button type="button" class="btn primary small" id="btn-empty-open-lib">Browse Asset Library ${GO_ICON}</button>
         <button type="button" class="btn secondary small" id="btn-empty-import">Import .holoburn</button>`
      : `${typeOnly ? `<button type="button" class="btn secondary small" id="btn-empty-new-kind">Open ${kindLabel[kind]} ${GO_ICON}</button>` : ""}
         <button type="button" class="btn secondary small" id="btn-empty-show-all">Show All Projects</button>`;
    grid.innerHTML = `
      <div class="list-empty">
        <div class="list-empty-icon" aria-hidden="true"><svg class="ico"><use href="#i-folder"/></svg></div>
        <h3>${heading}</h3>
        ${text ? `<p class="muted">${text}</p>` : ""}
        <div class="btn-row">${buttons}</div>
      </div>`;
    $("#btn-empty-open-lib")?.addEventListener("click", () => switchTab("library"));
    $("#btn-empty-import")?.addEventListener("click", () => $("#project-import-file")?.click());
    $("#btn-empty-new-kind")?.addEventListener("click", () => switchTab(kind));
    $("#btn-empty-show-all")?.addEventListener("click", () => {
      projectsState.query = "";
      if ($("#projects-search")) $("#projects-search").value = "";
      $('#projects-kind-filters .pillb[data-kind=""]')?.click();
    });
    return;
  }

  if (!filtered.some((p) => p.id === projectsState.openId)) projectsState.openId = null;
  const rows = filtered.map((p) => {
    const pms = p.params || {};
    const summaryParts = [];
    if (p.kind === "hologram") {
      if (p.mode) summaryParts.push(p.mode);
      if (pms.views) summaryParts.push(`${pms.views} views`);
      if (pms.width) summaryParts.push(`${pms.width} mm`);
      if (p.shader_id && p.shader_id !== "standard") summaryParts.push(p.shader_id);
    } else if (p.kind === "tilt") {
      if (pms.width) summaryParts.push(`${pms.width} mm`);
    } else if (p.kind === "zoetrope") {
      if (pms.frames) summaryParts.push(`${pms.frames} frames`);
    }
    const id = escapeHtml(p.id);
    const on = p.id === projectsState.openId;
    const saved = escapeHtml(_formatProjectTime(p.updated_at || p.created_at));
    const typeText = escapeHtml(kindLabel[p.kind] || p.kind);
    const assetGone = Boolean(p.library_item_id && !p.library_item_exists);
    const assetText = assetGone
      ? `<span class="asset-deleted-pill" title="This asset was removed from the Asset Library. Pick it again before Generate."><span class="del-name">${escapeHtml(p.library_item_name || "Library asset")}</span> · Deleted</span>`
      : p.library_item_name ? escapeHtml(p.library_item_name) : "";
    const thumb = (cls) => p.thumbnail_url
      ? `<img class="${cls}" src="${escapeHtml(p.thumbnail_url)}" alt="" loading="lazy" decoding="async" />`
      : `<span class="${cls} tbl-thumb-empty"><svg class="ico"><use href="#i-disc"/></svg></span>`;
    let html = `
      <tr class="${on ? "on" : ""}" data-proj-row="${id}">
        <td class="th0"><button type="button" class="tbl-thumb-btn" data-open-proj="${id}" title="Open project in HoloBurn" aria-label="Open ${escapeHtml(p.name)}">${thumb("tbl-thumb")}</button></td>
        <td class="nm-cell"><button type="button" class="row-name" data-proj-toggle="${id}" aria-expanded="${on}" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</button>${p.auto ? ` <span class="tag" title="Saved by HoloBurn after a build. Rename it to keep it as your own.">auto</span>` : ""}<span class="row-sub">${typeText}${saved ? ` · ${saved}` : ""}${assetGone ? " · asset deleted" : ""}</span></td>
        <td class="col-mid">${typeText}</td>
        <td class="col-mid tbl-clip">${assetText || `<span class="muted">—</span>`}</td>
        <td class="opt">${p.preset ? `<span class="tag">${escapeHtml(p.preset)}</span>` : ""}</td>
        <td class="muted col-saved">${saved}</td>
        <td class="ac">
          <button type="button" class="btn ${on ? "primary" : "secondary"} small" data-open-proj="${id}">Open ${GO_ICON}</button>
          <a class="btn secondary small" href="/api/projects/${encodeURIComponent(p.id)}/export" download title="${assetGone ? "Exports the settings only: the asset was deleted" : "Download as a .holoburn file with its settings and asset"}"><svg class="ico ico-sm"><use href="#i-download"/></svg> Export</a>
          <button type="button" class="btn secondary small" data-rename-proj="${id}" data-name="${escapeHtml(p.name)}">Rename</button>
          <button type="button" class="btn danger small" data-del-proj="${id}" data-name="${escapeHtml(p.name)}">Delete</button>
        </td>
      </tr>`;
    if (on) {
      const kv = [
        ["Disc type", typeText],
        ["Asset", assetText || "None linked"],
        ["Settings", escapeHtml(summaryParts.join(" · ") || "Saved studio setup")],
        ["Preset", p.preset ? `<code>${escapeHtml(p.preset)}</code>` : "—"],
        ["Saved", saved || "—"],
      ];
      if (p.auto) kv.push(["Saved by", "HoloBurn, after a build. Rename it to keep it from being overwritten."]);
      if (p.last_output_id && (outState.items || []).some((o) => o.id === p.last_output_id)) {
        kv.push(["Disc image", `<button type="button" class="btn secondary small" data-show-output="${escapeHtml(p.last_output_id)}">Show in ISOs &amp; Burn ${GO_ICON}</button>`]);
      }
      html += `
      <tr class="ex"><td colspan="7"><div class="exb">
        ${thumb("exb-thumb")}
        <dl class="kv">${kv.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>
      </div></td></tr>`;
    }
    return html;
  }).join("");
  grid.innerHTML = `
    <div class="tbl"><table>
      <thead><tr><th><span class="sr-only">Thumbnail</span></th><th>Name</th><th class="col-mid">Type</th><th class="col-mid">Asset</th><th class="opt">Preset</th><th class="col-saved">Saved</th><th><span class="sr-only">Actions</span></th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;

  const toggleRow = (id) => {
    projectsState.openId = projectsState.openId === id ? null : id;
    renderProjectsGrid();
    grid.querySelector(`[data-proj-toggle="${CSS.escape(id)}"]`)?.focus();
  };
  grid.querySelectorAll("[data-proj-toggle]").forEach((b) => b.addEventListener("click", () => toggleRow(b.dataset.projToggle)));
  grid.querySelectorAll("tr[data-proj-row]").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      if (e.target.closest("button, a, input")) return;
      toggleRow(tr.dataset.projRow);
    });
  });
  grid.querySelectorAll("[data-show-output]").forEach((btn) => {
    btn.addEventListener("click", () => {
      outState.openId = btn.dataset.showOutput;
      switchTab("outputs");
      renderOutputs();
    });
  });
  grid.querySelectorAll("[data-open-proj]").forEach((el) => {
    el.addEventListener("click", () => {
      const proj = projectsState.items.find((x) => x.id === el.dataset.openProj);
      if (proj) openProjectInStudio(proj);
    });
  });
  grid.querySelectorAll("[data-rename-proj]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const next = prompt("Rename project:", btn.dataset.name || "");
      if (!next || !next.trim()) return;
      try {
        const res = await fetch(`/api/projects/${encodeURIComponent(btn.dataset.renameProj)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: next.trim() }),
        });
        const d = await res.json().catch(() => ({}));
        if (!res.ok) return toast(d.detail || "Could not rename it. The old name is kept.", "err");
        projectsState.items = d.projects || projectsState.items;
        renderProjectsGrid();
      } catch (_) {
        toast(NO_ANSWER, "err");
      }
    });
  });
  grid.querySelectorAll("[data-del-proj]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: "Delete Project?",
        alertHtml: `Delete saved project <strong>${escapeHtml(btn.dataset.name || "")}</strong>?`,
        details: "Linked Asset Library files and generated ISOs are not affected.",
        okText: "Delete Project",
        danger: true,
      });
      if (!ok) return;
      try {
        const res = await fetch(`/api/projects/${encodeURIComponent(btn.dataset.delProj)}`, { method: "DELETE" });
        const d = await res.json().catch(() => ({}));
        if (!res.ok) return toast(d.detail || "Could not delete the project", "err");
        projectsState.items = d.projects || [];
        renderProjectsGrid();
      } catch (_) {
        toast(NO_ANSWER, "err");
      }
    });
  });
}

async function loadProjects() {
  const grid = $("#projects-grid");
  if (grid && !projectsState.items.length) grid.innerHTML = `<div class="list-empty"><p class="muted">Loading projects…</p></div>`;
  try {
    const res = await fetch("/api/projects");
    if (!res.ok) throw new Error();
    const data = await res.json();
    projectsState.items = data.projects || [];
    renderProjectsGrid();
  } catch (_) {
    if (projectsState.items.length) return toast("Projects could not be loaded", "err");
    if (!grid) return;
    grid.innerHTML = `<div class="list-empty"><h3>Projects could not be loaded</h3><div class="btn-row"><button type="button" class="btn secondary small" id="btn-projects-retry">Try Again</button></div></div>`;
    $("#btn-projects-retry")?.addEventListener("click", loadProjects);
  }
}

(function initProjectsUI() {
  $("#btn-projects-refresh")?.addEventListener("click", loadProjects);
  $("#btn-project-new")?.addEventListener("click", () => switchTab(cdContext() ? "art2d" : "hologram"));
  $("#projects-search")?.addEventListener("input", (e) => {
    projectsState.query = e.target.value || "";
    renderProjectsGrid();
  });
  $$("#projects-kind-filters .pillb").forEach((pill) => {
    pill.addEventListener("click", () => {
      $$("#projects-kind-filters .pillb").forEach((p) => {
        p.classList.toggle("active", p === pill);
        p.setAttribute("aria-pressed", p === pill ? "true" : "false");
      });
      projectsState.kind = pill.dataset.kind || "";
      renderProjectsGrid();
    });
  });
  $("#projects-sort")?.addEventListener("change", (e) => {
    projectsState.sort = e.target.value;
    renderProjectsGrid();
  });

  $("#btn-project-import")?.addEventListener("click", () => $("#project-import-file")?.click());
  $("#project-import-file")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const importBtn = $("#btn-project-import");
    const importHtml = importBtn?.innerHTML;
    if (importBtn) {
      importBtn.disabled = true;
      importBtn.textContent = "Importing…";
    }
    try {
      const res = await fetch("/api/projects/import", { method: "POST", body: fd });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "Failed to import .holoburn project");
      }
      const data = await res.json();
      projectsState.items = data.projects || [];
      renderProjectsGrid();
      if (data.project) {
        toast(`Imported "${data.project.name}". It is saved in Projects.`, "ok");
        await openProjectInStudio(data.project);
      }
    } catch (err) {
      toast(failReason(err), "err");
    } finally {
      if (importBtn) {
        importBtn.disabled = false;
        importBtn.innerHTML = importHtml;
      }
    }
  });

  $("#btn-holo-save-project")?.addEventListener("click", () => saveCurrentTabAsProject("hologram"));
  $("#btn-holo-export-project")?.addEventListener("click", () => saveCurrentTabAsProject("hologram", { exportAfter: true }));
  $("#btn-tilt-save-project")?.addEventListener("click", () => saveCurrentTabAsProject("tilt"));
  $("#btn-art2d-save-project")?.addEventListener("click", () => saveCurrentTabAsProject("art2d"));
  $("#btn-zoe-save-project")?.addEventListener("click", () => saveCurrentTabAsProject("zoetrope"));

  loadProjects();
})();


// =========================================================================
// AI Photo-to-Depth Status Badge (Settings)
// =========================================================================
(async function initDepthStatusBadge() {
  try {
    const res = await fetch("/api/depth/status");
    if (!res.ok) return;
    const st = await res.json();
    const badge = $("#set-depth-status-badge");
    const label = st.local_model_cached
      ? `Local ONNX Ready (${st.local_model_size_mb} MB)`
      : (st.onnxruntime_installed ? "Local ONNX (downloads ~25 MB on 1st run)" : (st.hf_token_configured ? "HuggingFace API Ready" : "Needs ONNX or HF Token"));
    if (badge) badge.textContent = label;
  } catch (_) {}
})();


// =========================================================================
// CIE 1931 Optical Physics Preview (Spectral Diffraction + Point-LED + Spin)
// =========================================================================
var opticalState = {
  enabled: false,
  ledAzDeg: 0,
  ledElDeg: 62,
  turntable: false,
  _raf: 0,
  _lastTs: 0,
};

var _opticalGL = {
  canvas: null,
  gl: null,
  prog: null,
  tex: null,
  buf: null,
  loc: null,
  failed: false,
};

function _ensureOpticalGL() {
  if (_opticalGL.failed) return null;
  if (_opticalGL.gl && _opticalGL.prog) return _opticalGL;
  const c = document.createElement("canvas");
  c.width = 512;
  c.height = 512;
  const gl = c.getContext("webgl", { alpha: true, premultipliedAlpha: false, antialias: true, preserveDrawingBuffer: true });
  if (!gl) {
    _opticalGL.failed = true;
    return null;
  }

  const vsSrc = `
    attribute vec2 aPos;
    varying vec2 vUv;
    void main() {
      vUv = aPos * 0.5 + 0.5;
      gl_Position = vec4(aPos, 0.0, 1.0);
    }
  `;

  // Physically-motivated DVD-R (0.74 um pitch) grating diffraction with
  // Wyman et al. (2013) analytic CIE 1931 XYZ -> linear sRGB spectral response.
  const fsSrc = `
    precision mediump float;
    varying vec2 vUv;
    uniform sampler2D uTex;
    uniform vec3 uLightDir;
    uniform vec3 uViewDir;
    uniform float uBgContrast; // 0.0 = dark field, 0.45 = fixed, 0.72 = mix
    uniform float uDistScale;
    uniform vec3 uView; // preview camera: x = zoom, yz = pan as a fraction of the canvas (screen = world * zoom + pan)
    uniform float uDiscFormat; // 0.0 = DVD-R (0.74 um), 1.0 = BD-R HTL (0.32 um TIR dark field)

    // Analytic CIE 1931 color matching functions (Wyman, Sloan, Shirley 2013)
    vec3 cie1931WavelengthToRGB(float wave) {
      float t1 = (wave - 442.0) * (wave < 442.0 ? 0.0624 : 0.0374);
      float t2 = (wave - 599.8) * (wave < 599.8 ? 0.0264 : 0.0323);
      float t3 = (wave - 501.1) * (wave < 501.1 ? 0.0490 : 0.0382);
      float x = 0.362 * exp(-0.5 * t1 * t1) + 1.056 * exp(-0.5 * t2 * t2) - 0.065 * exp(-0.5 * t3 * t3);

      float y1 = (wave - 568.8) * (wave < 568.8 ? 0.0213 : 0.0247);
      float y2 = (wave - 530.9) * (wave < 530.9 ? 0.0613 : 0.0322);
      float y = 0.821 * exp(-0.5 * y1 * y1) + 0.286 * exp(-0.5 * y2 * y2);

      float z1 = (wave - 437.0) * (wave < 437.0 ? 0.0845 : 0.0278);
      float z2 = (wave - 459.0) * (wave < 459.0 ? 0.0385 : 0.0725);
      float z = 1.217 * exp(-0.5 * z1 * z1) + 0.681 * exp(-0.5 * z2 * z2);

      // XYZ to linear sRGB (D65)
      vec3 rgb = vec3(
         3.2406 * x - 1.5372 * y - 0.4986 * z,
        -0.9689 * x + 1.8758 * y + 0.0415 * z,
         0.0557 * x - 0.2040 * y + 1.0570 * z
      );
      return max(rgb, 0.0);
    }

    vec3 spectralSum(float opdNm) {
      vec3 col = vec3(0.0);
      // 1st, 2nd, and 3rd diffraction orders
      float w1 = opdNm;
      float w2 = opdNm * 0.5;
      float w3 = opdNm / 3.0;
      if (w1 > 370.0 && w1 < 740.0) col += cie1931WavelengthToRGB(w1) * 1.15;
      if (w2 > 370.0 && w2 < 740.0) col += cie1931WavelengthToRGB(w2) * 0.55;
      if (w3 > 370.0 && w3 < 740.0) col += cie1931WavelengthToRGB(w3) * 0.22;
      return col;
    }

    void main() {
      // Disc coordinates matching drawDiscCanvas: pxPerMm = (W * 0.46) / 60 -> outer R = 0.92 in [-1..1]
      // In WebGL, vUv.y = 1.0 is already 12 o'clock (top of canvas), so p.y = +1.0 is 12 o'clock.
      // Screen -> disc space through the preview zoom/pan so a zoomed canvas keeps the disc geometry aligned.
      vec2 sUv = vec2(vUv.x, 1.0 - vUv.y);
      vec2 wUv = (sUv - uView.yz) / max(uView.x, 0.0001);
      vec2 p = vec2(wUv.x * 2.0 - 1.0, 1.0 - wUv.y * 2.0);
      float r = length(p);
      float rOuter = 0.92;
      float rDataMax = rOuter * (58.0 / 60.0);
      float rDataMin = rOuter * (24.0 / 60.0);
      float rStack = rOuter * (16.5 / 60.0);
      float rHub = rOuter * (7.5 / 60.0);
      vec3 bgStudio = vec3(0.032, 0.042, 0.072);

      // Outside disc or inside spindle hole -> dark studio backdrop
      if (r > rOuter + 0.008 || r < rHub) {
        gl_FragColor = vec4(bgStudio, 1.0);
        return;
      }

      vec2 texUv = vec2(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5) * uView.x + uView.yz;
      vec4 src = texture2D(uTex, clamp(texUv, 0.0, 1.0));
      float rawLum = dot(src.rgb, vec3(0.299, 0.587, 0.114));

      // Subtract dark schematic disc floor so dark-field artwork isolates cleanly
      float holoSignal = smoothstep(0.16, 0.88, rawLum);

      // Lighting geometry
      vec3 N = vec3(0.0, 0.0, 1.0);
      vec3 surfPos = vec3(p * 0.55, 0.0);
      vec3 L = normalize(uLightDir * uDistScale - surfPos);
      vec3 V = normalize(uViewDir * uDistScale - surfPos);
      vec3 H = normalize(L + V);

      // Clear polycarbonate clamping ring (7.5mm .. 24mm) & outer edge rim (58mm .. 60mm)
      if (r < rDataMin || r > rDataMax) {
        float spec = pow(max(dot(N, H), 0.0), 96.0);
        float rimGlow = smoothstep(rOuter - 0.018, rOuter, r) * 0.14;
        vec3 poly = vec3(0.016, 0.020, 0.036) + vec3(0.45, 0.55, 0.80) * spec * 0.45 + vec3(0.18, 0.25, 0.42) * rimGlow;
        // Subtle stacking ring ridge, inner hub bevel, and data-zone transition
        float bevel = smoothstep(0.009, 0.0, abs(r - rDataMin)) * 0.16
                    + smoothstep(0.008, 0.0, abs(r - rStack)) * 0.07
                    + smoothstep(0.010, 0.0, abs(r - rHub)) * 0.18;
        poly += vec3(0.35, 0.44, 0.65) * bevel;
        float edgeAA = smoothstep(rOuter + 0.006, rOuter - 0.004, r);
        vec3 mapped = poly / (poly + 0.65) * 1.45;
        vec3 srgb = pow(clamp(mapped, 0.0, 1.0), vec3(1.0 / 2.2));
        gl_FragColor = vec4(mix(bgStudio, srgb, edgeAA), 1.0);
        return;
      }

      // Data zone (24mm .. 58mm): DVD-R 740 nm radial track pitch + tangential hologram gratings
      vec2 G = p / max(r, 0.0001);         // radial grating vector
      vec2 T = vec2(-G.y, G.x);            // spiral track tangent

      // Optical path difference across spiral grooves (DVD-R 740 nm vs BD-R 320 nm sub-wavelength TIR)
      float sinRad = abs(dot(L.xy + V.xy, G));
      float sinTan = abs(dot(L.xy + V.xy, T));
      float isBdr = clamp(uDiscFormat, 0.0, 1.0);
      float dPitch = mix(740.0, 894.0, isBdr);

      // Sharp anisotropic radial diffraction bow-tie on DVD-R; suppressed by TIR waveguide trap on BD-R (0.32 um)
      float hLen = length(H.xy);
      vec2 hDir = H.xy / max(hLen, 0.001);
      float radialBowtie = pow(1.0 - min(abs(dot(hDir, T)), 1.0), 22.0) * smoothstep(0.015, 0.22, hLen) * mix(1.0, 0.07, isBdr);
      float softFan = pow(1.0 - min(abs(dot(hDir, T)), 1.0), 5.0) * smoothstep(0.015, 0.22, hLen) * mix(1.0, 0.12, isBdr);

      // Substrate rainbow dispersion along the bow-tie
      float opdBase = 740.0 * (0.42 + 0.72 * sinRad + 0.16 * r);
      vec3 baseSpec = spectralSum(opdBase);

      // Hologram grating diffraction (tangential 1-7PP / EFMPlus carrier shifts vividly as the LED moves around)
      float spinWave = 0.16 * sin(atan(p.y, p.x) + atan(uLightDir.x, uLightDir.y));
      float opdHolo = dPitch * (0.46 + mix(0.66, 0.28, isBdr) * sinRad + mix(0.34, 0.78, isBdr) * sinTan + 0.12 * (p.y * 0.5 + 0.5) + spinWave);
      vec3 holoSpec = spectralSum(opdHolo);

      float directSpec = pow(max(dot(N, H), 0.0), 72.0);
      float grooves = 0.96 + 0.04 * sin(r * mix(520.0, 880.0, isBdr));

      // Deep glossy Verbatim AZO indigo-black (DVD-R) vs jet-black inorganic HTL TIR substrate (BD-R)
      vec3 subTint = mix(vec3(0.012, 0.016, 0.052), vec3(0.004, 0.005, 0.012), isBdr);
      vec3 azoBase = subTint * (0.55 + 0.45 * max(dot(N, L), 0.0));

      // Background diffraction: jet-black TIR trap on BD-R, subtle indigo-rainbow on DVD-R
      float bgLevel = (0.045 + uBgContrast * 0.28) * mix(1.0, 0.14, isBdr);
      vec3 bgCol = azoBase + baseSpec * bgLevel * (0.18 + 1.35 * radialBowtie + 0.35 * softFan) * grooves;

      // Encoded hologram artwork catches crisp spectral light + silvery-white pin-LED sheen
      float ledAlign = mix(0.52, 0.62, isBdr) + 0.78 * pow(max(dot(N, H), 0.0), 1.6) + 0.65 * radialBowtie + 0.42 * isBdr * sinTan;
      vec3 holoIridescence = mix(vec3(0.76, 0.86, 1.0), holoSpec * mix(1.45, 1.72, isBdr), mix(0.78, 0.88, isBdr));
      vec3 holoCol = (holoIridescence + vec3(0.55, 0.65, 0.85) * directSpec * 0.65) * ledAlign * holoSignal * grooves;

      // Combine dark-field substrate + glowing diffracted hologram + subtle pin-LED specular glint
      vec3 finalLin = bgCol + holoCol + vec3(0.75, 0.84, 1.0) * directSpec * 0.14;

      // Soft filmic roll-off + sRGB gamma so highlights stay crisp and vivid
      vec3 mapped = finalLin / (finalLin + 0.65) * 1.48;
      float edgeAA = smoothstep(rOuter + 0.006, rOuter - 0.004, r);
      vec3 srgb = pow(clamp(mapped, 0.0, 1.0), vec3(1.0 / 2.2));
      gl_FragColor = vec4(mix(bgStudio, srgb, edgeAA), 1.0);
    }
  `;

  function compile(type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      console.warn("Optical shader compile error:", gl.getShaderInfoLog(sh));
      return null;
    }
    return sh;
  }
  const vs = compile(gl.VERTEX_SHADER, vsSrc);
  const fs = compile(gl.FRAGMENT_SHADER, fsSrc);
  if (!vs || !fs) {
    _opticalGL.failed = true;
    return null;
  }
  const prog = gl.createProgram();
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    _opticalGL.failed = true;
    return null;
  }

  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

  const tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

  _opticalGL.canvas = c;
  _opticalGL.gl = gl;
  _opticalGL.prog = prog;
  _opticalGL.tex = tex;
  _opticalGL.buf = buf;
  _opticalGL.loc = {
    aPos: gl.getAttribLocation(prog, "aPos"),
    uTex: gl.getUniformLocation(prog, "uTex"),
    uLightDir: gl.getUniformLocation(prog, "uLightDir"),
    uViewDir: gl.getUniformLocation(prog, "uViewDir"),
    uBgContrast: gl.getUniformLocation(prog, "uBgContrast"),
    uDistScale: gl.getUniformLocation(prog, "uDistScale"),
    uDiscFormat: gl.getUniformLocation(prog, "uDiscFormat"),
    uView: gl.getUniformLocation(prog, "uView"),
  };
  return _opticalGL;
}

function applyOpticalLedPreview(targetCanvas, { offMode = "dark", tiltX = 0, tiltY = 0, viewDistCm = 40, isBdr = null, view = null } = {}) {
  const ctxObj = _ensureOpticalGL();
  if (!ctxObj || !targetCanvas) return;
  const { canvas: glCanvas, gl, prog, tex, buf, loc } = ctxObj;
  const W = targetCanvas.width;
  const H = targetCanvas.height;
  if (glCanvas.width !== W || glCanvas.height !== H) {
    glCanvas.width = W;
    glCanvas.height = H;
  }

  gl.viewport(0, 0, W, H);
  gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.enableVertexAttribArray(loc.aPos);
  gl.vertexAttribPointer(loc.aPos, 2, gl.FLOAT, false, 0, 0);

  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, targetCanvas);
  gl.uniform1i(loc.uTex, 0);

  const az = (opticalState.ledAzDeg * Math.PI) / 180;
  const el = (opticalState.ledElDeg * Math.PI) / 180;
  const lx = Math.sin(az) * Math.cos(el);
  const ly = Math.cos(az) * Math.cos(el);
  const lz = Math.sin(el);
  gl.uniform3f(loc.uLightDir, lx, ly, lz);

  const vx = Math.sin(tiltX);
  const vy = -0.18 + Math.sin(tiltY); // tiltY > 0: the disc's top edge tipped toward the viewer
  const vz = Math.sqrt(Math.max(0.1, 1.0 - vx * vx - vy * vy));
  gl.uniform3f(loc.uViewDir, vx, vy, vz);
  gl.uniform1f(loc.uDistScale, Math.max(1.2, Math.min(3.5, (viewDistCm || 40) / 18.0)));
  let effBdr = isBdr;
  if (effBdr === null) {
    const activePanel = targetCanvas.closest("section.panel") || document.querySelector("section.panel.active");
    const activePreset = activePanel?.querySelector('select[name="preset"]')?.value || "";
    effBdr = isBdrPresetId(activePreset);
  }
  if (loc.uDiscFormat) gl.uniform1f(loc.uDiscFormat, effBdr ? 1.0 : 0.0);
  const bgContrast = effBdr ? 0.0 : offMode === "mix" ? 0.72 : (offMode === "fixed" ? 0.45 : 0.0); // BD-R: always the dark carrier
  gl.uniform1f(loc.uBgContrast, bgContrast);
  const vZoom = view?.zoom || 1;
  const vPanX = view?.panX || 0;
  const vPanY = view?.panY || 0;
  if (loc.uView) gl.uniform3f(loc.uView, vZoom, vPanX / W, vPanY / H);

  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

  const dctx = targetCanvas.getContext("2d");
  dctx.save();
  dctx.setTransform(1, 0, 0, 1, 0, 0);
  dctx.drawImage(glCanvas, 0, 0);

  // Crisp directional LED indicator on the outer rim so it never obscures the hub or artwork
  const cx = W / 2, cy = H / 2;
  const rRim = W * 0.478;
  const ledX = (cx + Math.sin(az) * rRim) * vZoom + vPanX;
  const ledY = (cy - Math.cos(az) * rRim) * vZoom + vPanY;
  const g = dctx.createRadialGradient(ledX, ledY, 0.5, ledX, ledY, 9);
  g.addColorStop(0, "rgba(255, 255, 255, 0.95)");
  g.addColorStop(0.4, "rgba(186, 230, 253, 0.45)");
  g.addColorStop(1, "rgba(56, 189, 248, 0)");
  dctx.fillStyle = g;
  dctx.beginPath();
  dctx.arc(ledX, ledY, 9, 0, Math.PI * 2);
  dctx.fill();
  dctx.restore();
}

function redrawAllOpticalCanvases() {
  if ($("#tab-hologram")?.classList.contains("active") || isPreviewModalOpen()) {
    const v = getHoloFormVals();
    drawDiscCanvas($("#preview-disc-canvas"), $("#preview-size-info"), v);
    if (isPreviewModalOpen()) drawDiscCanvas($("#modal-disc-canvas"), $("#modal-preview-size-info"), v);
  }
  if ($("#tab-tilt")?.classList.contains("active")) drawTiltArtPreview();
  if ($("#tab-art2d")?.classList.contains("active")) drawArt2dPreview();
  if ($("#tab-zoetrope")?.classList.contains("active")) {
    drawZoetropeCanvas();
  }
}

function syncOpticalButtons() {
  const on = opticalState.enabled;
  for (const id of ["#btn-disc-optical", "#btn-modal-disc-optical", "#btn-tilt-optical", "#btn-modal-tilt-optical", "#btn-art2d-optical", "#btn-zoe-optical"]) {
    const b = $(id);
    if (b) {
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    }
  }
  $$(".optical-led-controls").forEach((el) => el.classList.toggle("hidden", !on));
  const spinning = Boolean(opticalState.turntable);
  $$('[data-led="spin"]').forEach((b) => {
    b.classList.toggle("active", spinning);
    b.checked = spinning;
  });
  const azRound = Math.round(opticalState.ledAzDeg);
  const elRound = Math.round(opticalState.ledElDeg);
  $$('[data-led="az"]').forEach((el) => { el.value = String(azRound); });
  $$('[data-led="el"]').forEach((el) => { el.value = String(elRound); });
  $$('[data-led-out="az"]').forEach((el) => { el.textContent = `${azRound}°`; });
  $$('[data-led-out="el"]').forEach((el) => { el.textContent = `${elRound}°`; });
  $$("[data-led-preset]").forEach((btn) => {
    const p = btn.dataset.ledPreset;
    const match = (p === "overhead" && azRound === 0 && elRound === 72)
      || (p === "flashlight" && azRound === 32 && elRound === 45)
      || (p === "grazing" && azRound === -52 && elRound === 22);
    btn.classList.toggle("active", on && match);
  });
}

function _opticalSpinTick(ts) {
  if (!opticalState.turntable || !opticalState.enabled) {
    opticalState._raf = 0;
    return;
  }
  const dt = opticalState._lastTs ? Math.min(0.05, (ts - opticalState._lastTs) / 1000) : 0.016;
  opticalState._lastTs = ts;
  opticalState.ledAzDeg = ((opticalState.ledAzDeg + 180 + dt * 52) % 360) - 180;
  // With no preview in sight only the light moves on; panels and canvases catch up when one is back.
  if (isPreviewModalOpen() || ["hologram", "tilt", "art2d", "zoetrope"].some((n) => $(`#tab-${n}`)?.classList.contains("active"))) {
    syncOpticalButtons();
    redrawAllOpticalCanvases();
  }
  opticalState._raf = requestAnimationFrame(_opticalSpinTick);
}

function toggleOpticalPreview(forceState) {
  opticalState.enabled = typeof forceState === "boolean" ? forceState : !opticalState.enabled;
  if (!opticalState.enabled) {
    opticalState.turntable = false;
    if (opticalState._raf) {
      cancelAnimationFrame(opticalState._raf);
      opticalState._raf = 0;
    }
  }
  syncOpticalButtons();
  redrawAllOpticalCanvases();
}

function toggleOpticalTurntable() {
  if (!opticalState.enabled) {
    opticalState.enabled = true;
    opticalState.turntable = true;
  } else {
    opticalState.turntable = !opticalState.turntable;
  }
  if (!opticalState.turntable) {
    if (opticalState._raf) {
      cancelAnimationFrame(opticalState._raf);
      opticalState._raf = 0;
    }
  } else {
    opticalState._lastTs = 0;
    if (!opticalState._raf) opticalState._raf = requestAnimationFrame(_opticalSpinTick);
  }
  syncOpticalButtons();
  redrawAllOpticalCanvases();
}

(function initOpticalPreviewUI() {
  for (const id of ["#btn-disc-optical", "#btn-modal-disc-optical", "#btn-tilt-optical", "#btn-modal-tilt-optical", "#btn-art2d-optical", "#btn-zoe-optical"]) {
    $(id)?.addEventListener("click", () => toggleOpticalPreview());
  }
  // Every stage gets the Hologram stage's LED panel
  const ledPanel = $("#optical-led-controls");
  const ledCopy = () => {
    const copy = ledPanel.cloneNode(true);
    copy.removeAttribute("id");
    copy.querySelectorAll("[id]").forEach((el) => el.removeAttribute("id"));
    return copy;
  };
  for (const id of ["#tilt-preview-canvas", "#modal-tilt-canvas", "#art2d-preview-canvas", "#zoe-preview-canvas"]) {
    $(id).closest(".stage-main, .modal-tilt-pane").append(ledCopy());
  }
  $$('[data-led="spin"]').forEach((b) => b.addEventListener("click", () => toggleOpticalTurntable()));
  $$('[data-led="az"]').forEach((input) => {
    input.addEventListener("input", (e) => {
      opticalState.ledAzDeg = Number(e.target.value) || 0;
      syncOpticalButtons();
      redrawAllOpticalCanvases();
    });
  });
  $$('[data-led="el"]').forEach((input) => {
    input.addEventListener("input", (e) => {
      opticalState.ledElDeg = Number(e.target.value) || 62;
      syncOpticalButtons();
      redrawAllOpticalCanvases();
    });
  });
  $$("[data-led-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.ledPreset;
      if (p === "overhead") { opticalState.ledAzDeg = 0; opticalState.ledElDeg = 72; }
      else if (p === "flashlight") { opticalState.ledAzDeg = 32; opticalState.ledElDeg = 45; }
      else if (p === "grazing") { opticalState.ledAzDeg = -52; opticalState.ledElDeg = 22; }
      if (!opticalState.enabled) opticalState.enabled = true;
      syncOpticalButtons();
      redrawAllOpticalCanvases();
    });
  });

  // Shift+Drag on disc canvases to move the virtual point-LED directly
  function bindLedDrag(canvas) {
    if (!canvas) return;
    let draggingLed = false;
    const updateFromEvent = (e) => {
      const rect = canvas.getBoundingClientRect();
      const nx = ((e.clientX - rect.left) / (rect.width || 1)) * 2 - 1;
      const ny = -(((e.clientY - rect.top) / (rect.height || 1)) * 2 - 1);
      const r = Math.min(1, Math.hypot(nx, ny));
      opticalState.ledAzDeg = Math.round((Math.atan2(nx, ny) * 180) / Math.PI);
      opticalState.ledElDeg = Math.round(Math.max(15, Math.min(85, 85 - r * 70)));
      syncOpticalButtons();
      redrawAllOpticalCanvases();
    };
    canvas.addEventListener("pointerdown", (e) => {
      if (!opticalState.enabled || !e.shiftKey) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      draggingLed = true;
      try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
      updateFromEvent(e);
    }, true);
    canvas.addEventListener("pointermove", (e) => {
      if (!draggingLed) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      updateFromEvent(e);
    }, true);
    const endLed = (e) => {
      if (!draggingLed) return;
      draggingLed = false;
      try { if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    canvas.addEventListener("pointerup", endLed, true);
    canvas.addEventListener("pointercancel", endLed, true);
  }
  bindLedDrag($("#preview-disc-canvas"));
  bindLedDrag($("#modal-disc-canvas"));
  bindLedDrag($("#tilt-preview-canvas"));
  bindLedDrag($("#modal-tilt-canvas"));
  bindLedDrag($("#art2d-preview-canvas"));
  bindLedDrag($("#zoe-preview-canvas"));
})();

// =========================================================================
// Simplified Form UX: Visual Optics & Shading Cards
// =========================================================================
(function initSimplifiedFormControls() {
  // Hologram Grating Optics visual cards + inline Custom Optics drawer
  const OPTICS_PRESETS = {
    darkfield: { patterns: "ladder", off_mode: "dark", detail: "0.05" },
    balanced: { patterns: "ladder", off_mode: "fixed", detail: "0.05" },
    classic: { patterns: "classic", off_mode: "mix", detail: "0.1" },
  };
  function syncOpticsCardsFromInputs() {
    const p = $("#holo-patterns-input")?.value || "ladder";
    const o = $("#holo-offmode-input")?.value || "dark";
    const d = $("#holo-detail-input")?.value || "0.05";
    let matched = "custom";
    for (const [k, cfg] of Object.entries(OPTICS_PRESETS)) {
      if (cfg.patterns === p && cfg.off_mode === o && cfg.detail === d) { matched = k; break; }
    }
    $$("#holo-optics-cards .choice-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.optics === matched);
    });
    updateHoloDrawerSummaries();
  }
  window.syncHoloOpticsUI = syncOpticsCardsFromInputs;

  function setOpticsSegValue(inputId, val) {
    const inp = $(inputId);
    if (!inp) return;
    inp.value = val;
    const seg = document.querySelector(`.seg-control[data-seg-target="${inputId}"]`);
    seg?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.val === val));
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }
  $$("#holo-optics-cards .choice-card").forEach((card) => {
    card.addEventListener("click", () => {
      const key = card.dataset.optics;
      const drawer = $("#holo-optics-drawer");
      if (key === "custom") {
        if (drawer) drawer.open = true;
        $$("#holo-optics-cards .choice-card").forEach((c) => c.classList.toggle("active", c === card));
        updateHoloDrawerSummaries();
        return;
      }
      const cfg = OPTICS_PRESETS[key];
      if (!cfg) return;
      setOpticsSegValue("#holo-patterns-input", cfg.patterns);
      setOpticsSegValue("#holo-offmode-input", cfg.off_mode);
      setOpticsSegValue("#holo-detail-input", cfg.detail);
      if (drawer) drawer.open = false;
      syncOpticsCardsFromInputs();
      scheduleHoloPreview();
    });
  });
  for (const id of ["#holo-patterns-input", "#holo-offmode-input", "#holo-detail-input"]) {
    $(id)?.addEventListener("change", syncOpticsCardsFromInputs);
  }
  syncOpticsCardsFromInputs();

  // 3) Shading Style visual cards + inline Custom Shading drawer (Tilt, Zoetrope)
  const shadeSyncs = ["tilt", "zoe"].map((tab) => {
    const cards = $$(`#${tab}-shading-cards .choice-card`);
    const thresh = $(`#${tab}-shading-drawer input[name="threshold"]`);
    const drawer = $(`#${tab}-shading-drawer`);
    const summarize = () => {
      if (tab === "tilt") return updateTiltDrawerSummaries();
      const t = (thresh?.value ?? "").trim();
      const custom = !!$("#zoe-shading-cards .choice-card[data-shade='custom'].active");
      const chips = $("#zoe-shading-summary");
      if (chips) chips.innerHTML = _drawerChipHtml([{ text: t === "" ? "Dither" : `Cutoff ${t}`, active: custom }]);
    };
    const sync = () => {
      const raw = (thresh?.value ?? "").trim();
      let matched = "custom";
      if (raw === "") matched = "dither";
      else if (Math.abs(parseFloat(raw) - 0.5) < 0.01) matched = "crisp";
      else if (Math.abs(parseFloat(raw) - 0.3) < 0.01) matched = "shadows";
      cards.forEach((c) => c.classList.toggle("active", c.dataset.shade === matched));
      summarize();
    };
    cards.forEach((card) => {
      card.addEventListener("click", () => {
        const key = card.dataset.shade;
        if (key === "custom") {
          if (drawer) drawer.open = true;
          cards.forEach((c) => c.classList.toggle("active", c === card));
          summarize();
          thresh?.focus();
          return;
        }
        if (!thresh) return;
        thresh.value = { dither: "", crisp: "0.5", shadows: "0.3" }[key];
        if (drawer) drawer.open = false;
        // The form's own input listeners redraw the preview.
        thresh.dispatchEvent(new Event("input", { bubbles: true }));
      });
    });
    thresh?.addEventListener("input", sync);
    sync();
    return sync;
  });
  window.syncShadingUI = () => shadeSyncs.forEach((sync) => sync());
})();

// ── M4.1 Mixtape Mode (Hybrid ISO-9660 + Joliet Data + Hologram) ──
(() => {
  const mixtapeState = {
    enabled: false,
    volume_label: "HOLOBURN_MIXTAPE",
    zone: "outer",
    outer_max_mb: 0,
    inner_max_mb: 0,
    include_guide: true,
    include_playlist: true,
    files: [],
    layout: null,
    filterFolder: "ALL",
    uploading: false,
  };
  window.mixtapeState = mixtapeState;
  Object.assign(mixtapeState, { dvd_player: false, tv: "pal", aspect: "16:9", keep_originals: true, dvd_problem: null });
  Object.assign(mixtapeState, { cd_player: false, cd_problem: null, cd_note: "", audio_cd: null });

  // "12 songs, 48 min"
  const cdAlbumText = (songs, minutes) => `${songs} song${songs === 1 ? "" : "s"}, ${minutes ? Math.max(1, Math.round(minutes)) : 0} min`;

  // Why the server would refuse to generate this form's disc with the CD player option on (null when it would not).
  function cdMixtapeConflict(bar) {
    if (!mixtapeState.cd_player || !(mixtapeState.enabled || mixtapeState.files.length)) return null;
    const preset = bar.closest("form")?.querySelector('[name="preset"]')?.value || activePresetId();
    const off = "Turn off This disc plays in a CD player in Mixtape";
    if (!cdBandOf(preset)) return `A disc that plays in a CD player needs a CD preset. ${off}, or pick a CD preset.`;
    // Only the server's answer for a CD preset counts here: the Mixtape tab's own preset may be a DVD.
    if (!mixtapeIsCd()) return null;
    const problem = mixtapeState.cd_problem || mixtapeState.audio_cd?.error;
    return problem ? `${problem}` : null;
  }

  // Why a preset can't have the DVD player copy (server's answer for that preset): preset id -> text or null.
  const dvdProblems = new Map();
  function dvdProblemFor(preset) {
    if (dvdProblems.has(preset)) return dvdProblems.get(preset);
    dvdProblems.set(preset, null); // asked once; the answer redraws the bars
    fetch(`/api/mixtape/staging?preset=${encodeURIComponent(preset)}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (!data) return dvdProblems.delete(preset);
        dvdProblems.set(preset, data.dvd_problem || null);
        syncGeneratorMixtapeBars();
      })
      .catch(() => dvdProblems.delete(preset));
    return null;
  }

  // Why the server would refuse to generate this form's disc with the DVD player option on (null when it would not).
  function dvdMixtapeConflict(bar) {
    if (!mixtapeState.dvd_player || !(mixtapeState.enabled || mixtapeState.files.length)) return null;
    const preset = bar.closest("form")?.querySelector('[name="preset"]')?.value || activePresetId();
    const off = "Turn off Also play in a DVD player in Mixtape";
    const problem = dvdProblemFor(preset);
    if (problem) return `${problem} ${off}, or pick a DVD preset.`;
    const dvd = mixtapeState.layout?.dvd_video;
    if (!dvd) return null;
    if (dvd.unreadable?.length) return `${dvdUnreadableText(dvd.unreadable)} ${off}, or remove ${dvd.unreadable.length === 1 ? "it" : "them"}.`;
    if (!dvd.files) return `The DVD player needs at least one audio or video file. Add one, or ${off.toLowerCase()}.`;
    return null;
  }
  const dvdUnreadableText = (names) => `Cannot read ${names.map((n) => `'${n}'`).join(", ")} as audio or video.`;
  const aboutMb = (bytes) => `about ${Math.max(1, Math.round(bytes / 1e6)).toLocaleString("en-US")} MB`;

  // On a CD the free part of the disc is the picture (2D only), not a hologram.
  function mixtapeIsCd() { return !!cdBandOf($("#mixtape-preset-select")?.value || ""); }
  function mixtapeZoneWord() { return mixtapeIsCd() ? "picture" : "hologram"; }
  function syncMixtapeKindText() {
    const cd = mixtapeIsCd();
    const set = (sel, t) => { const el = $(sel); if (el) el.textContent = t; };
    mixtapeDvdText.title ??= $("#mixtape-kpi-holo-title")?.textContent;
    mixtapeDvdText.note ??= $("#mixtape-player-note")?.textContent;
    set("#mixtape-kpi-holo-title", cd ? "Picture Band" : mixtapeDvdText.title);
    set("#mixtape-player-note", cd ? "Not an audio CD: it is a data CD that plays on computers, not in a plain CD player." : mixtapeDvdText.note);
    // The switch of the disc kind in the preview; one that is on is never hidden.
    $("#mixtape-cd")?.classList.toggle("hidden", !cd && !mixtapeState.cd_player);
    $("#mixtape-dvd")?.classList.toggle("hidden", cd && !mixtapeState.dvd_player);
  }
  const mixtapeDvdText = {};
  window.syncMixtapeKindText = syncMixtapeKindText; // the preset menus are rebuilt outside this block (loadPresets)
  function activePresetId() {
    return (
      $("#mixtape-preset-select")?.value ||
      $("#form-hologram")?.querySelector('[name="preset"]')?.value ||
      appSettings.default_preset ||
      "dvd-5-120mm"
    );
  }

  function hasActiveMixtapeData() {
    return !!(mixtapeState.enabled && (mixtapeState.files.length > 0 || mixtapeState.include_guide));
  }

  function redrawAllDiscPreviews() {
    try { scheduleHoloPreview?.(); } catch (_) {}
    try { drawTiltArtPreview?.(); } catch (_) {}
    try { drawZoetropeCanvas?.(); } catch (_) {}
    try { drawArt2dPreview(); } catch (_) {}
    drawMixtapeDiscCanvas();
  }

  // The data rings of a layout: one, or two with zone "both".
  function mixtapeBands(lay) {
    if (!lay) return [];
    const list = lay.bands?.length ? lay.bands.map((b) => ({ zone: b.zone, r0: Number(b.r0_mm), r1: Number(b.r1_mm) }))
      : Array.isArray(lay.data_band_mm)
        ? [{ zone: lay.zone === "inner" ? "inner" : "outer", r0: Number(lay.data_band_mm[0]), r1: Number(lay.data_band_mm[1]) }]
        : [];
    return list.filter((b) => b.r1 > b.r0 + 0.02);
  }
  const mixtapeBandText = (bands) => bands.map((b) => `${b.r0}–${b.r1} mm`).join(" + ");
  const zoneName = (z) => (z === "both" ? "Both Rings" : z === "inner" ? "Inner Hub" : "Outer Rim");

  // The ring the files leave free on the disc of a generator form, null when that disc gets no files.
  window.mixtapeSpace = (form) => {
    const lay = mixtapeState.layout;
    const own = mixtapeGenSeed === mixtapeState.enabled ? mixtapeGenEnabled[form] : undefined;
    if (!(own ?? mixtapeState.enabled) || !(mixtapeState.files.length || mixtapeState.include_guide)) return null;
    if (!lay || !lay.fits || lay.limit_error) return null;
    const bands = mixtapeBands(lay);
    return bands.length ? freeSpace(bands, Number(lay.r_outer_mm) || 58, !!mixtapeState.dvd_player) : null;
  };

  // The most MB each ring can hold without touching a picture that reaches from near to far (mirrors ring_room).
  function mixtapeRingRoom(lay, near, far) {
    const rIn = Number(lay.r_inner_mm), rOut = Number(lay.r_outer_mm), total = Number(lay.total_sectors);
    const align = lay.cluster_align || 1;
    const lba = (r) => Math.round(((Math.max(rIn, Math.min(rOut, r)) ** 2 - rIn ** 2) / (rOut ** 2 - rIn ** 2)) * total);
    const up = (n) => Math.ceil(n / align) * align;
    const down = (n) => Math.floor(n / align) * align;
    const share = lay.share ?? 1; // files with the picture running through them take only a part of the turns
    const mb = (sectors) => Math.floor((Math.max(0, sectors - 8) * share * 2048) / 100000) / 10; // 8 spare: guide and playlist
    return {
      outer_mb: mb(down(total - (lay.tail_sectors ?? lay.disc_id_sectors ?? 0)) - up(lba(far))),
      inner_mb: mb(down(lba(near)) - up(lay.metadata_sectors)),
    };
  }

  // The picture of the generator tab used last: what "room beside the picture" is worked out from.
  function mixtapeRoomText(lay) {
    const tab = window.lastPictureTab || "hologram";
    let reach = null;
    try {
      if (tab === "tilt") reach = tiltFormReach();
      else if (tab === "zoetrope") reach = zoeFormReach();
      else {
        const v = getHoloFormVals();
        reach = holoReach({ ...v, bdr: isBdrPresetId(activePresetId()) }, holoPicAspect(v));
      }
    } catch (_) {}
    if (mixtapeState.cd_player || !reach || !lay?.total_sectors) return "";
    const room = mixtapeRingRoom(lay, reach.near, reach.far);
    const name = { hologram: "Hologram", tilt: "Tilt", zoetrope: "Zoetrope" }[tab];
    return `Without touching the picture on the ${name} tab: the outer ring holds up to ${room.outer_mb} MB, the inner ring up to ${room.inner_mb} MB.`;
  }

  // How a generator's picture fits beside the files: { note, conflict }, both "" when there is nothing to say.
  function pictureFit(key) {
    let asked, fitted, middle = false;
    if (key === "form-hologram") {
      if (!$("#form-hologram")) return { note: "", conflict: "" };
      asked = getHoloFormVals();
      fitted = holoFit(asked);
      if (asked.mode === "test-patches") {
        return { note: "", conflict: !fitted.failed ? "" : `The test patches have a fixed size and need the space the files take. ${mixtapeState.cd_player ? "Remove songs." : "Remove Mixtape files, or switch the data ring zone."}` };
      }
      middle = holoReach(asked, holoPicAspect(asked)).near <= 0;
    } else if (key === "form-tilt") {
      if (!tiltPreviewState.images.some(Boolean)) return { note: "", conflict: "" };
      asked = tiltLayout();
      fitted = tiltFit();
      middle = tiltFormReach().near <= 0;
    } else if (key === "form-art2d") {
      const o = art2dLayout();
      asked = { width: o.width, move_x: o.moveX, move_y: o.moveY };
      fitted = art2dFit();
      middle = o.repeat === "grid" || placedReach(o.width, o.moveX, o.moveY, o.rotate, 1).near <= 0;
    } else {
      fitted = zoeFit();
      const smaller = fitted.space && !fitted.failed && fitted.used.near - zoeFormReach().near !== 0;
      if (!fitted.failed) return { note: smaller ? "Frames made smaller, to fit beside the files." : "", conflict: "" };
    }
    if (!fitted.failed) return { note: fitNote(asked, fitted, middle), conflict: "" };
    const { lo, hi } = fitted.space;
    return {
      note: "",
      conflict: `Too little room is left for this picture: only ${Math.max(lo, RING_INNER_MM).toFixed(1)}–${hi.toFixed(1)} mm is free. ${mixtapeState.cd_player ? "Remove songs." : "Remove Mixtape files, or put them in another data ring."}`,
    };
  }

  // The same check for the generator tab used last, for the Mixtape tab's own badge.
  function mixtapePictureConflict() {
    const tab = window.lastPictureTab || "hologram";
    try {
      return pictureFit(`form-${tab}`).conflict || null;
    } catch (_) { return null; }
  }

  window.mixtapeBandText = () => {
    const bands = hasActiveMixtapeData() && mixtapeState.layout ? mixtapeBands(mixtapeState.layout) : [];
    return bands.length ? `${mixtapeState.cd_player ? "Music tracks" : "Mixtape data"} ${bands.map((b) => `${b.r0.toFixed(1)}–${b.r1.toFixed(1)} mm`).join(" + ")}` : "";
  };

  // Overlay rendered directly on Hologram / Tilt / Zoetrope disc canvases when Mixtape is active
  window.drawMixtapeRingOverlay = function drawMixtapeRingOverlay(ctx, cx, cy, pxPerMm, opts) {
    if (!window.mixtapeSpace(opts.form)) return null;
    const bands = mixtapeBands(mixtapeState.layout);

    for (const band of bands) {
      const r0 = band.r0 * pxPerMm;
      const r1 = band.r1 * pxPerMm;
      const splitR = band.zone === "inner" ? r1 : r0;

      ctx.save();
      // Translucent cyan annulus for Mixtape data band
      ctx.beginPath();
      ctx.arc(cx, cy, r1, 0, Math.PI * 2);
      ctx.arc(cx, cy, r0, 0, Math.PI * 2, true);
      ctx.fillStyle = "rgba(56, 189, 248, 0.22)";
      ctx.fill("evenodd");

      // Crisp dashed boundary circle between hologram and data zone
      ctx.beginPath();
      ctx.arc(cx, cy, splitR, 0, Math.PI * 2);
      ctx.strokeStyle = "rgba(56, 189, 248, 0.92)";
      ctx.lineWidth = Math.max(1.25, pxPerMm * 0.25);
      ctx.setLineDash([5, 4]);
      ctx.stroke();
      ctx.setLineDash([]);

      if (opts.label !== false) {
        // Compact label at 6 o'clock (bottom) so it never covers 12 o'clock holograms
        const midR = (r0 + r1) * 0.5;
        const labelY = cy + Math.max(r0 + 8, Math.min(r1 - 4, midR));
        const tag = `${mixtapeState.cd_player ? "MUSIC" : "DATA"} ${band.r0.toFixed(1)}–${band.r1.toFixed(1)} mm`;
        ctx.font = `600 ${Math.max(9, Math.round(pxPerMm * 2.1))}px system-ui, -apple-system, sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        const tw = ctx.measureText(tag).width + 10;
        const th = Math.max(13, Math.round(pxPerMm * 3.1));
        const T = pvTok();
        ctx.fillStyle = T.pill;
        ctx.beginPath();
        ctx.roundRect ? ctx.roundRect(cx - tw / 2, labelY - th / 2, tw, th, 4) : ctx.rect(cx - tw / 2, labelY - th / 2, tw, th);
        ctx.fill();
        ctx.fillStyle = T.pillText;
        ctx.fillText(tag, cx, labelY);
      }
      ctx.restore();
    }

    return !opts.failed ? null : mixtapeState.cd_player ? "⚠ Too little room beside the songs: they are left out" : "⚠ Too little room beside the Mixtape files: they are left out";
  };

  function drawMixtapeDiscCanvas() {
    const canvas = $("#mixtape-disc-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const cssSize = canvas.clientWidth || 320;
    const W = Math.round(cssSize * dpr);
    if (canvas.width !== W || canvas.height !== W) {
      canvas.width = W;
      canvas.height = W;
    }
    const H = W;
    const cx = W / 2;
    const cy = H / 2;

    const cdBand = cdBandOf($("#mixtape-preset-select")?.value || "") || (cdContext() === "batch" ? cdBandOf("cd-80") : null);
    const fbIn = cdBand ? cdBand.inner : 24, fbOut = cdBand ? cdBand.outer : 58; // a CD's data ring is narrower than a DVD's
    const lay = mixtapeState.layout || {
      diam_mm: 120,
      r_inner_mm: fbIn,
      r_outer_mm: fbOut,
      zone: mixtapeState.zone,
      data_band_mm: mixtapeState.zone === "outer" ? [fbOut, fbOut] : [fbIn, fbIn],
      holo_band_mm: [fbIn, fbOut],
      data_width_mm: 0,
      holo_width_mm: fbOut - fbIn,
      file_count: 0,
      effective_file_count: mixtapeState.include_guide ? 1 : 0,
    };

    const outerDiscMm = (lay.diam_mm || 120) / 2;
    const pxPerMm = (W * 0.44) / outerDiscMm;
    const rDisc = outerDiscMm * pxPerMm;
    const rOut = (lay.r_outer_mm || 58) * pxPerMm;
    const rIn = (lay.r_inner_mm || 24) * pxPerMm;
    const rHub = 7.5 * pxPerMm;

    const T = pvTok();
    const dye = T.light ? getDiscPalette(activePresetId()) : null;
    ctx.clearRect(0, 0, W, H);

    // Subtle disc drop shadow
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, rDisc, 0, Math.PI * 2);
    ctx.fillStyle = dye ? dye.rim : "#0b1120";
    ctx.shadowColor = T.light ? "rgba(30,41,59,0.22)" : "rgba(0,0,0,0.35)";
    ctx.shadowBlur = 18 * dpr;
    ctx.fill();
    ctx.restore();

    // Polycarbonate outer rim
    ctx.beginPath();
    ctx.arc(cx, cy, rDisc, 0, Math.PI * 2);
    ctx.fillStyle = dye ? dye.rim : "#162033";
    ctx.fill();
    ctx.strokeStyle = T.light ? T.rim : "rgba(148,163,184,0.35)";
    ctx.lineWidth = 1.5 * dpr;
    ctx.stroke();

    // Full writable AZO base (rIn..rOut)
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, rOut, 0, Math.PI * 2);
    ctx.arc(cx, cy, rIn, 0, Math.PI * 2, true);
    const azoGrad = ctx.createRadialGradient(cx, cy, rIn, cx, cy, rOut);
    azoGrad.addColorStop(0, dye ? dye.ringA : "#1e1b4b");
    azoGrad.addColorStop(0.5, dye ? dye.ringB : "#2e1065");
    azoGrad.addColorStop(1, dye ? dye.ringC : "#172554");
    ctx.fillStyle = azoGrad;
    ctx.fill("evenodd");
    ctx.restore();

    // Hologram Band (iridescent sheen)
    const h0 = Number(lay.holo_band_mm?.[0] ?? lay.r_inner_mm) * pxPerMm;
    const h1 = Number(lay.holo_band_mm?.[1] ?? lay.r_outer_mm) * pxPerMm;
    if (h1 > h0 + 0.5) {
      ctx.save();
      ctx.beginPath();
      ctx.arc(cx, cy, h1, 0, Math.PI * 2);
      ctx.arc(cx, cy, h0, 0, Math.PI * 2, true);
      const holoGrad = ctx.createLinearGradient(cx - h1, cy - h1, cx + h1, cy + h1);
      holoGrad.addColorStop(0, "rgba(192, 132, 252, 0.34)");
      holoGrad.addColorStop(0.35, "rgba(244, 114, 182, 0.28)");
      holoGrad.addColorStop(0.7, "rgba(129, 140, 248, 0.30)");
      holoGrad.addColorStop(1, "rgba(52, 211, 153, 0.24)");
      ctx.fillStyle = holoGrad;
      ctx.fill("evenodd");
      ctx.restore();
    }

    // Mixtape Data Band (crisp cyan + fine concentric track grooves)
    const bands = mixtapeState.files.length > 0 || mixtapeState.include_guide ? mixtapeBands(lay) : [];
    const hasBand = bands.length > 0;
    for (const band of bands) {
      const d0 = band.r0 * pxPerMm;
      const d1 = band.r1 * pxPerMm;
      // Ensure at least a 2.5px hairline is visible even for tiny 4 KB guide files
      const drawD0 = band.zone === "inner" ? d0 : Math.min(d0, d1 - 2.8 * dpr);
      const drawD1 = band.zone === "inner" ? Math.max(d1, d0 + 2.8 * dpr) : d1;

      ctx.save();
      ctx.beginPath();
      ctx.arc(cx, cy, drawD1, 0, Math.PI * 2);
      ctx.arc(cx, cy, drawD0, 0, Math.PI * 2, true);
      const dataGrad = ctx.createRadialGradient(cx, cy, drawD0, cx, cy, drawD1);
      dataGrad.addColorStop(0, "rgba(14, 165, 233, 0.68)");
      dataGrad.addColorStop(1, "rgba(56, 189, 248, 0.88)");
      ctx.fillStyle = dataGrad;
      ctx.fill("evenodd");

      // Concentric data tracks
      ctx.strokeStyle = "rgba(224, 242, 254, 0.35)";
      ctx.lineWidth = 0.8 * dpr;
      const step = Math.max(3 * dpr, (drawD1 - drawD0) / 8);
      for (let rr = drawD0 + step * 0.5; rr < drawD1; rr += step) {
        ctx.beginPath();
        ctx.arc(cx, cy, rr, 0, Math.PI * 2);
        ctx.stroke();
      }

      // Split boundary line
      const splitR = band.zone === "inner" ? drawD1 : drawD0;
      ctx.beginPath();
      ctx.arc(cx, cy, splitR, 0, Math.PI * 2);
      ctx.strokeStyle = T.light ? T.pillText : "#e0f2fe";
      ctx.lineWidth = 1.5 * dpr;
      ctx.setLineDash([5 * dpr, 4 * dpr]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();
    }

    // Disc ID: the last sectors of the ISO hold the disc's ID (disc_id.py). Only drawn when the layout reserves them.
    const idRange = lay.disc_id_sectors > 0 ? lay.disc_id_lba_range : null;
    let hasIdRing = false;
    if (Array.isArray(idRange) && Number(lay.total_sectors) > 0) {
      const rIn2 = Number(lay.r_inner_mm) ** 2;
      const spanMm2 = Number(lay.r_outer_mm) ** 2 - rIn2;
      const lbaToMm = (lba) => Math.sqrt(Math.max(0, rIn2 + Math.max(0, Math.min(1, lba / lay.total_sectors)) * spanMm2));
      const idR0 = lbaToMm(idRange[0]) * pxPerMm;
      const idR1 = lbaToMm(idRange[1] + 1) * pxPerMm;
      // 16 sectors are a fraction of a millimetre: keep a visible hairline at the very rim of the writable area.
      const idW = Math.max(1.6 * dpr, idR1 - idR0);
      hasIdRing = true;
      ctx.save();
      ctx.beginPath();
      ctx.arc(cx, cy, idR1, 0, Math.PI * 2);
      ctx.arc(cx, cy, idR1 - idW, 0, Math.PI * 2, true);
      ctx.fillStyle = T.light ? "#b45309" : "#fbbf24";
      ctx.fill("evenodd");
      ctx.restore();
    }

    // Inner hub clamp ring + spindle hole
    ctx.beginPath();
    ctx.arc(cx, cy, rIn, 0, Math.PI * 2);
    ctx.fillStyle = T.light ? T.tile : "rgba(15,23,42,0.82)";
    ctx.fill();
    ctx.strokeStyle = "rgba(148,163,184,0.45)";
    ctx.lineWidth = 1.1 * dpr;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, cy, rHub, 0, Math.PI * 2);
    ctx.fillStyle = T.light ? T.canvas : "#070b14";
    ctx.fill();
    ctx.strokeStyle = "rgba(148,163,184,0.6)";
    ctx.lineWidth = 1.2 * dpr;
    ctx.stroke();

    // Radial callout labels
    ctx.save();
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const fontSm = `600 ${Math.round(10.5 * dpr)}px system-ui, -apple-system, sans-serif`;
    const fontXs = `600 ${Math.round(9.5 * dpr)}px ui-monospace, SFMono-Regular, Menlo, monospace`;

    // Hologram label at 12 o'clock inside hologram zone
    if (h1 - h0 > 14 * dpr) {
      const holoMid = (h0 + h1) * 0.5;
      ctx.font = fontSm;
      ctx.fillStyle = T.light ? "#1e1b4b" : "rgba(248, 250, 252, 0.94)";
      ctx.fillText(mixtapeIsCd() ? "PICTURE ZONE" : "HOLOGRAM ZONE", cx, cy - holoMid - 5 * dpr);
      ctx.font = fontXs;
      ctx.fillStyle = T.light ? "rgba(30, 27, 75, 0.85)" : "rgba(226, 232, 240, 0.85)";
      ctx.fillText(`${Number(lay.holo_band_mm?.[0] ?? 24).toFixed(1)}–${Number(lay.holo_band_mm?.[1] ?? 58).toFixed(1)} mm`, cx, cy - holoMid + 8 * dpr);
    }

    // Data ring callout pill(s) at 6 o'clock
    ctx.font = fontXs;
    const pills = hasBand
      ? bands.map((band) => ({ ...band, text: `${mixtapeState.cd_player ? "MUSIC" : "DATA"} (${band.zone.toUpperCase()}): ${band.r0.toFixed(1)}–${band.r1.toFixed(1)} mm` }))
      : [{ zone: lay.zone === "inner" ? "inner" : "outer", r0: 0, r1: 0, text: `NO DATA FILES (${String(lay.zone).toUpperCase()} READY)` }];
    for (const pill of pills) {
      const tw = ctx.measureText(pill.text).width + 16 * dpr;
      const th = 20 * dpr;
      const pillY = cy + rOut - (pill.zone === "outer" ? Math.max(12 * dpr, (pill.r1 - pill.r0) * pxPerMm * 0.5) : rOut - rIn - 14 * dpr);
      const clampedY = Math.max(cy + rIn + 14 * dpr, Math.min(cy + rOut - 12 * dpr, pillY));
      ctx.fillStyle = T.pill;
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(cx - tw / 2, clampedY - th / 2, tw, th, 6 * dpr) : ctx.rect(cx - tw / 2, clampedY - th / 2, tw, th);
      ctx.fill();
      ctx.strokeStyle = hasBand ? "rgba(56, 189, 248, 0.85)" : "rgba(148, 163, 184, 0.45)";
      ctx.lineWidth = 1 * dpr;
      ctx.stroke();
      ctx.fillStyle = hasBand ? T.pillText : (T.light ? T.ink : "#cbd5e1");
      ctx.fillText(pill.text, cx, clampedY);
    }

    // Disc ID callout at 3 o'clock, just inside the rim
    if (hasIdRing) {
      ctx.font = fontXs;
      const idLabel = `DISC ID · LBA ${Number(idRange[0]).toLocaleString()}–${Number(idRange[1]).toLocaleString()}`;
      const iw = ctx.measureText(idLabel).width + 12 * dpr;
      const ih = 16 * dpr;
      const ix = cx + rOut - 5 * dpr - iw;
      ctx.fillStyle = T.pill;
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(ix, cy - ih / 2, iw, ih, 5 * dpr) : ctx.rect(ix, cy - ih / 2, iw, ih);
      ctx.fill();
      ctx.strokeStyle = T.light ? "#b45309" : "#fbbf24";
      ctx.lineWidth = 1 * dpr;
      ctx.stroke();
      ctx.textAlign = "left";
      ctx.fillStyle = T.light ? T.ink : "#fde68a";
      ctx.fillText(idLabel, ix + 6 * dpr, cy);
      ctx.textAlign = "center";
    }

    // Center volume label
    ctx.font = `700 ${Math.round(8.5 * dpr)}px ui-monospace, SFMono-Regular, Menlo, monospace`;
    ctx.fillStyle = T.light ? T.ink : "#94a3b8";
    let volShort = mixtapeState.volume_label || "MIXTAPE";
    const room = rHub * 3;
    while (volShort.length > 1 && ctx.measureText(volShort).width > room) volShort = `${volShort.replace(/…$/, "").slice(0, -1)}…`;
    ctx.fillText(volShort, cx, cy + rHub + 12 * dpr);
    ctx.restore();
  }

  const filesText = (n) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;

  // The folder trees among the files: [{ root, count, bytes }]. A disc sees "Game" and "game" as one folder.
  function mixtapeTrees(files) {
    const trees = new Map();
    for (const f of files) {
      if (!f.path) continue;
      const root = f.path.split("/")[0];
      const t = trees.get(root.toLowerCase()) || { root, count: 0, bytes: 0 };
      t.count++;
      t.bytes += f.size_bytes || 0;
      trees.set(root.toLowerCase(), t);
    }
    return [...trees.values()];
  }

  // What to say when a disc cannot keep every name of a folder tree.
  function renamedText(renamed) {
    if (!renamed?.length) return "";
    const some = renamed.slice(0, 3).map((r) => `${r.from} becomes ${r.to}`).join("; ");
    const more = renamed.length > 3 ? `; and ${renamed.length - 3} more` : "";
    return `This disc cannot hold ${renamed.length === 1 ? "one of the names" : `${renamed.length} of the names`} in the folder: ${some}${more}. A game or program that looks for the old name may not start.`;
  }

  function renderMixtapeFsTree() {
    const el = $("#mixtape-fs-tree");
    if (!el) return;
    const folders = ["Audio", "Video", "Images", "3D", "Extras"];
    const grouped = new Map();
    for (const f of mixtapeState.files) {
      if (f.path) continue; // part of a folder tree, listed as one line below
      const fld = folders.includes(f.folder) ? f.folder : "Extras";
      if (!grouped.has(fld)) grouped.set(fld, []);
      grouped.get(fld).push({ name: f.name, size: f.size_bytes || 0 });
    }
    if (mixtapeState.include_guide) {
      if (!grouped.has("Extras")) grouped.set("Extras", []);
      grouped.get("Extras").push({ name: "HOLOGRAM-GUIDE.txt", size: 2048, auto: true });
    }
    const trees = mixtapeTrees(mixtapeState.files);
    const activeFolders = folders.filter((fld) => (grouped.get(fld)?.length || 0) > 0);
    const lines = [`/ (${mixtapeState.volume_label || "HOLOBURN_MIXTAPE"})`];
    trees.forEach((t, i) => {
      const last = i === trees.length - 1 && !activeFolders.length;
      lines.push(`${last ? "└──" : "├──"} ${t.root}/  [${filesText(t.count)}, ${fmtBytes(t.bytes)}]`);
    });
    if (!activeFolders.length && !trees.length) {
      lines.push("└── (empty — add files or enable Viewing Guide)");
    } else {
      activeFolders.forEach((fld, fi) => {
        const isLastF = fi === activeFolders.length - 1;
        const list = grouped.get(fld);
        lines.push(`${isLastF ? "└──" : "├──"} ${fld}/ (${list.length})`);
        const prefix = isLastF ? "    " : "│   ";
        list.slice(0, 12).forEach((item, ii) => {
          const isLastI = ii === list.length - 1 && list.length <= 12;
          const sz = item.auto ? "auto guide" : fmtBytes(item.size);
          lines.push(`${prefix}${isLastI ? "└──" : "├──"} ${item.name}  [${sz}]`);
        });
        if (list.length > 12) {
          lines.push(`${prefix}└── … +${list.length - 12} more file(s)`);
        }
      });
    }
    el.textContent = lines.join("\n");
  }

  // Per-generator embed toggle (hologram / tilt / art2d / zoetrope). The global
  // "auto-embed" setting only seeds the default; each bar then keeps its own value.
  const mixtapeGenEnabled = {};
  const mixtapeDropped = {}; // per generator: why the next build leaves the staged files out
  let mixtapeGenSeed = null;
  const mixtapeBarKey = (bar) => bar.closest("form")?.id || "form";
  window.syncGeneratorMixtapeBars = syncGeneratorMixtapeBars;
  window.mixtapeDroppedReason = (key) => mixtapeDropped[key] || "";
  window.setGeneratorMixtapeChoice = (key, on) => {
    syncGeneratorMixtapeBars(); // seeds the choices from the global switch first, so this one is kept
    mixtapeGenEnabled[key] = on;
    syncGeneratorMixtapeBars();
  };
  function syncGeneratorMixtapeBars() {
    if (mixtapeGenSeed !== mixtapeState.enabled) {
      mixtapeGenSeed = mixtapeState.enabled;
      Object.keys(mixtapeGenEnabled).forEach((k) => delete mixtapeGenEnabled[k]);
    }
    const lay = mixtapeState.layout;
    const n = mixtapeState.files.length;
    const effN = n + (mixtapeState.include_guide ? 1 : 0);

    const navBadge = $("#nav-mixtape-badge");
    if (navBadge) {
      navBadge.textContent = String(n);
      navBadge.title = `${n} file${n === 1 ? "" : "s"} ${mixtapeState.enabled ? `${n === 1 ? "goes" : "go"} on new discs` : "added, not going on new discs"}`;
      navBadge.setAttribute("aria-label", navBadge.title);
      navBadge.classList.toggle("is-off", !mixtapeState.enabled);
      navBadge.classList.toggle("hidden", n === 0);
    }

    $$("[data-mixtape-bar]").forEach((bar) => {
      const key = mixtapeBarKey(bar);
      if (!(key in mixtapeGenEnabled)) mixtapeGenEnabled[key] = !!mixtapeState.enabled;
      const fit = pictureFit(key);
      // Files the ring limits refuse block every generator, like the server does.
      const cd = mixtapeState.cd_player;
      const conflict = dvdMixtapeConflict(bar) || cdMixtapeConflict(bar) || (lay && !lay.fits ? "Mixtape files are too big for this disc. Remove files or pick a larger preset." : null) || lay?.limit_error || fit.conflict;
      const on = !conflict && mixtapeGenEnabled[key]; // the user's own choice stays for when the conflict is gone
      if (typeof lockBdrBand === "function") lockBdrBand(bar.closest("form"), on && !cd && effN > 0 && ["outer", "both"].includes(mixtapeState.zone));
      bar.classList.toggle("is-blocked", !!conflict);
      const qchk = bar.querySelector("[data-mixtape-quick-toggle]");
      if (qchk) qchk.disabled = !!conflict;
      bar.classList.toggle("is-active", on && (n > 0 || (!cd && mixtapeState.include_guide)));
      const hid = bar.querySelector("[data-mixtape-enabled-input]");
      if (hid) hid.value = on ? "true" : "false";
      const chk = bar.querySelector("[data-mixtape-quick-toggle]");
      if (chk) chk.checked = on;
      bar.classList.toggle("is-warning", on && !!fit.note);
      const sum = bar.querySelector("[data-mixtape-summary]");
      if (sum) {
        const dropped = conflict && mixtapeGenEnabled[key] && effN > 0;
        mixtapeDropped[key] = !dropped ? "" : /^Not added/.test(conflict) ? conflict : `This ISO will have no ${cd ? "music tracks" : "Mixtape files"}. ${conflict}`;
        if (conflict) {
          sum.textContent = mixtapeDropped[key] || conflict;
          sum.title = sum.textContent;
        } else if (!on) {
          sum.removeAttribute("title");
          sum.textContent = n > 0
            ? `Off (${n} ${cd ? "song" : "file"}${n === 1 ? "" : "s"} staged · toggle on to embed)`
            : cd ? "Off · Add songs in Mixtape" : "Off · Add playable Audio, Video, Images or 3D files";
        } else if (cd && lay && mixtapeState.audio_cd) {
          const a = mixtapeState.audio_cd;
          sum.textContent = `Active · Audio CD, ${cdAlbumText(a.track_count, a.minutes)} · picture from ${Number(lay.holo_band_mm[0]).toFixed(1)} mm`;
        } else if (lay) {
          const where = mixtapeBands(lay).map((b) => `${b.zone === "inner" ? "Inner" : "Outer"} ${b.r0}–${b.r1} mm`).join(" + ") || zoneName(lay.zone);
          const dvd = lay.dvd_video ? ` · DVD video ${aboutMb(lay.dvd_video.estimated_bytes)}` : "";
          sum.textContent = `Active · ${effN} file${effN === 1 ? "" : "s"} (${fmtBytes(lay.data_bytes || 0)})${dvd} · ${where}`;
        } else {
          sum.textContent = `Active · ${effN} file${effN === 1 ? "" : "s"}`;
        }
        if (on && fit.note) sum.textContent += ` · ${fit.note}`;
      }
    });
  }

  function renderMixtapeDvd() {
    const lay = mixtapeState.layout;
    const on = mixtapeState.dvd_player;
    const problem = mixtapeState.dvd_problem;
    const toggle = $("#mixtape-dvd-player");
    if (toggle) {
      toggle.checked = on;
      // Not `disabled`: it stays focusable, so keyboard and screen reader users reach the reason. On, it can go off.
      if (problem && !on) toggle.setAttribute("aria-disabled", "true");
      else toggle.removeAttribute("aria-disabled");
    }
    const reason = $("#mixtape-dvd-reason");
    if (reason) {
      reason.textContent = !problem ? "" : on
        ? `${problem} Generating with this Mixtape will be refused. Turn this off, or pick a DVD preset.`
        : problem;
      reason.classList.toggle("hidden", !problem);
      reason.classList.toggle("is-error", on);
    }
    $("#mixtape-dvd-options")?.classList.toggle("hidden", !on);
    $("#mixtape-player-note")?.classList.toggle("hidden", !!on && !problem);
    for (const [sel, val] of [["#mixtape-dvd-tv", mixtapeState.tv], ["#mixtape-dvd-aspect", mixtapeState.aspect]]) {
      if ($(sel)) $(sel).value = val;
    }
    if ($("#mixtape-dvd-keep")) $("#mixtape-dvd-keep").checked = mixtapeState.keep_originals;
    const dvd = on ? lay?.dvd_video : null;
    $("#mixtape-kpi-dvd-box")?.classList.toggle("hidden", !dvd);
    if (dvd && $("#mixtape-kpi-dvd")) $("#mixtape-kpi-dvd").textContent = aboutMb(dvd.estimated_bytes);
    const files = $("#mixtape-dvd-files");
    if (files) {
      const bad = dvd?.unreadable || [];
      files.textContent = bad.length ? `${dvdUnreadableText(bad)} Remove ${bad.length === 1 ? "it" : "them"}, or the DVD player disc is refused.` : "";
      files.classList.toggle("hidden", !bad.length);
    }
  }

  function renderMixtapeCd() {
    const on = mixtapeState.cd_player;
    const problem = mixtapeState.cd_problem;
    const toggle = $("#mixtape-cd-player");
    if (toggle) {
      toggle.checked = on;
      // Not `disabled`, as for the DVD switch.
      if (problem && !on) toggle.setAttribute("aria-disabled", "true");
      else toggle.removeAttribute("aria-disabled");
    }
    const reason = $("#mixtape-cd-reason");
    if (reason) {
      reason.textContent = !problem ? "" : on
        ? `${problem} Generating with this Mixtape will be refused. Turn this off, or pick a CD preset.`
        : problem;
      reason.classList.toggle("hidden", !problem);
      reason.classList.toggle("is-error", on);
    }
    const album = on ? mixtapeState.audio_cd : null;
    $("#mixtape-cd-options")?.classList.toggle("hidden", !album);
    if ($("#mixtape-cd-note")) $("#mixtape-cd-note").textContent = mixtapeState.cd_note;
    if (album) {
      const from = album.picture_from_mm != null ? ` · picture starts at ${Number(mixtapeState.layout.holo_band_mm[0]).toFixed(1)} mm` : "";
      $("#mixtape-cd-summary").textContent = `${cdAlbumText(album.track_count, album.minutes)}${from}`;
      $("#mixtape-cd-tracks").innerHTML = album.tracks.map((t) => {
        const secs = Math.round(t.minutes * 60);
        return `<li><span class="num">${t.number}</span><span class="name">${escapeHtml(t.title)}${t.artist ? ` <span class="by">${escapeHtml(t.artist)}</span>` : ""}</span><span class="len">${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}</span></li>`;
      }).join("");
      const warns = $("#mixtape-cd-warnings");
      warns.textContent = album.warnings.join(" ");
      warns.classList.toggle("hidden", !album.warnings.length);
    }

    // What has no effect on a disc of music tracks.
    for (const sel of ["#mixtape-include-guide", "#mixtape-include-playlist", "#mixtape-volume-label", "#mixtape-upload-folder"]) {
      if ($(sel)) $(sel).disabled = on;
    }
    $("#mixtape-cd-unused")?.classList.toggle("hidden", !on);
    $("#mixtape-cd-ring")?.classList.toggle("hidden", !on);
    for (const sel of ["#mixtape-zone-cards", ".mixtape-limits", "#mixtape-ring-room", ".mixtape-tree-box", "#tree-add", "#mixtape-kpi-size-box"]) {
      $(sel)?.classList.toggle("hidden", on);
    }
    $("#mixtape-kpi-playtime-box")?.classList.toggle("hidden", on);
    for (const [sel, song, file] of [["#mixtape-kpi-data-title", "Music Ring", "Data Ring"], ["#mixtape-kpi-files-title", "Songs", "Disc Files"]]) {
      if ($(sel)) $(sel).textContent = on ? song : file;
    }
    if (on) $("#mixtape-player-note")?.classList.add("hidden");
    const uses = $("#mixtape-enabled-toggle-uses");
    if (uses) uses.textContent = on ? "Every 2D Art and Zoetrope CD build includes them." : "Every Hologram, Tilt, 2D Art and Zoetrope build includes them.";
  }

  function renderMixtapeUI() {
    const lay = mixtapeState.layout;
    const enabledToggle = $("#mixtape-enabled-toggle");
    if (enabledToggle) enabledToggle.checked = !!mixtapeState.enabled;
    $("#mixtape-master-bar")?.classList.toggle("is-active", !!mixtapeState.enabled);

    const statusBadge = $("#mixtape-status-badge");
    if (statusBadge) {
      const count = mixtapeState.audio_cd?.track_count, noun = count == null ? "file" : "song", n = count ?? mixtapeState.files.length;
      statusBadge.textContent = mixtapeState.enabled
        ? `Active · ${n} ${noun}${n === 1 ? "" : "s"}`
        : mixtapeState.files.length
          ? `Staged (${mixtapeState.files.length}) · Off`
          : "Off";
    }

    const volInp = $("#mixtape-volume-label");
    if (volInp && document.activeElement !== volInp) {
      volInp.value = mixtapeState.volume_label || "HOLOBURN_MIXTAPE";
    }
    renderMixtapeDvd();
    renderMixtapeCd();
    const guideChk = $("#mixtape-include-guide");
    if (guideChk) guideChk.checked = !!mixtapeState.include_guide;
    const playlistChk = $("#mixtape-include-playlist");
    if (playlistChk) playlistChk.checked = !!mixtapeState.include_playlist;

    $$("#mixtape-zone-cards .mixtape-zone-card").forEach((btn) => {
      const isAct = btn.dataset.zone === mixtapeState.zone;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-checked", isAct ? "true" : "false");
      if (btn.dataset.zone === "both") {
        btn.disabled = mixtapeIsCd();
        btn.title = btn.disabled ? "A CD holds the files in one ring only." : "";
      }
    });

    for (const ring of ["outer", "inner"]) {
      const inp = $(`#mixtape-${ring}-max`);
      if (!inp) continue;
      inp.closest("label").classList.toggle("hidden", mixtapeState.zone !== ring && mixtapeState.zone !== "both");
      if (document.activeElement !== inp) inp.value = mixtapeState[`${ring}_max_mb`] || "";
    }
    const roomEl = $("#mixtape-ring-room");
    if (roomEl) roomEl.textContent = mixtapeRoomText(lay);

    const zoneChip = $("#mixtape-zone-chip");
    if (zoneChip && lay) {
      const shown = mixtapeBandText(mixtapeBands(lay)) || `${lay.data_band_mm[0]}–${lay.data_band_mm[1]} mm`;
      zoneChip.textContent = `${zoneName(mixtapeState.cd_player ? "inner" : lay.zone)} · ${shown} (${lay.data_width_mm} mm)`;
    }

    // Filter counts
    const counts = { ALL: mixtapeState.files.length, Audio: 0, Video: 0, Images: 0, "3D": 0, Extras: 0 };
    for (const f of mixtapeState.files) {
      if (f.path) continue; // a folder tree is not in one of these folders
      if (counts[f.folder] != null) counts[f.folder]++;
      else counts.Extras++;
    }
    $$("#mixtape-filter-pills .pill-cnt").forEach((el) => {
      const k = el.dataset.cnt;
      if (k && counts[k] != null) el.textContent = String(counts[k]);
    });
    $$("#mixtape-filter-pills .pill-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.folder === mixtapeState.filterFolder);
    });

    const clearBtn = $("#btn-mixtape-clear");
    if (clearBtn) clearBtn.disabled = mixtapeState.files.length === 0;

    // File list
    const listEl = $("#mixtape-file-list");
    if (listEl) {
      const all = mixtapeState.filterFolder === "ALL";
      const visible = mixtapeState.files.filter((f) => !f.path && (all || f.folder === mixtapeState.filterFolder));
      const trees = all ? mixtapeTrees(mixtapeState.files) : [];
      if (!visible.length && !trees.length) {
        listEl.innerHTML = `<div class="muted small mixtape-empty">${
          mixtapeState.files.length
            ? `No files in /${escapeHtml(mixtapeState.filterFolder)}/.`
            : mixtapeState.cd_player ? "No songs yet. Add music, then generate a CD in 2D Art or Zoetrope."
              : "No files yet. Add music, video or pictures, then generate a disc. The files go on it beside the picture."
        }</div>`;
      } else {
        const folders = ["Audio", "Video", "Images", "3D", "Extras"];
        listEl.innerHTML = trees.map((t) => `
          <div class="mixtape-file-row">
            <div class="mixtape-file-name">
              <svg class="ico ico-sm" aria-hidden="true"><use href="#i-folder"/></svg>
              <span class="fn" title="${escapeHtml(t.root)}">${escapeHtml(t.root)}</span>
            </div>
            <span class="mixtape-file-size">${filesText(t.count)}</span>
            <span class="mixtape-file-size">${fmtBytes(t.bytes)}</span>
            <button type="button" class="icon-btn mixtape-file-del" data-del-tree="${escapeHtml(t.root)}" title="Remove folder from Mixtape" aria-label="Remove folder ${escapeHtml(t.root)}"><svg class="ico ico-sm" aria-hidden="true"><use href="#i-x"/></svg></button>
          </div>
        `).join("") + visible.map((f) => `
          <div class="mixtape-file-row" data-file-id="${escapeHtml(f.id)}">
            <div class="mixtape-file-name">
              <span class="fn" title="${escapeHtml(f.name)}">${escapeHtml(f.name)}</span>
              ${f.source_type === "library" ? `<span class="mixtape-src-tag">Library</span>` : ""}
            </div>
            <select class="mixtape-file-folder-sel" data-move-file="${escapeHtml(f.id)}" aria-label="Folder for ${escapeHtml(f.name)}"${mixtapeState.cd_player ? " disabled" : ""}>
              ${folders.map((fld) => `<option value="${fld}"${f.folder === fld ? " selected" : ""}>/${fld}</option>`).join("")}
            </select>
            <span class="mixtape-file-size">${fmtBytes(f.size_bytes || 0)}</span>
            <button type="button" class="icon-btn mixtape-file-del" data-del-file="${escapeHtml(f.id)}" title="Remove file from Mixtape" aria-label="Remove ${escapeHtml(f.name)}"><svg class="ico ico-sm" aria-hidden="true"><use href="#i-x"/></svg></button>
          </div>
        `).join("");
        listEl.querySelectorAll("[data-move-file]").forEach((sel) => {
          sel.addEventListener("change", async () => {
            const fd = new FormData();
            fd.append("folder", sel.value);
            fd.append("preset", activePresetId());
            const r = await fetch(`/api/mixtape/staging/file/${encodeURIComponent(sel.dataset.moveFile)}`, { method: "PATCH", body: fd });
            if (r.ok) applyMixtapePayload(await r.json());
            else await mixtapeFileFailed(r);
          });
        });
        listEl.querySelectorAll("[data-del-tree]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            btn.disabled = true;
            const r = await removeMixtapeTree(btn.dataset.delTree);
            if (!r.ok) await mixtapeFileFailed(r);
          });
        });
        listEl.querySelectorAll("[data-del-file]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const r = await fetch(`/api/mixtape/staging/file/${encodeURIComponent(btn.dataset.delFile)}?preset=${encodeURIComponent(activePresetId())}`, { method: "DELETE" });
            if (r.ok) applyMixtapePayload(await r.json());
            else await mixtapeFileFailed(r);
          });
        });
      }
    }

    const next = $("#mixtape-next-step");
    if (next) {
      next.textContent = mixtapeState.cd_player && mixtapeState.enabled ? "These songs go on the next CD you generate in 2D Art or Zoetrope."
        : mixtapeState.cd_player ? "Not on any disc yet. Turn on Add these files to new discs, then Generate a CD in 2D Art or Zoetrope."
        : mixtapeState.enabled ? "These files go on the next disc you generate."
        : "Not on any disc yet. Turn on Add these files to new discs, then Generate on a disc tab (3D Hologram, Tilt, 2D Art or Zoetrope). Or add them to a finished ISO under Add to an Existing ISO.";
      next.classList.toggle("hidden", !mixtapeState.files.length);
    }

    syncMixtapeKindText();
    // Capacity meter & KPIs
    if (lay) {
      const dataPct = Math.max(0, Math.min(100, Number(lay.data_pct || 0)));
      const holoPct = Math.max(0, 100 - dataPct);
      const dataSeg = $("#mixtape-cap-data-seg");
      const holoSeg = $("#mixtape-cap-holo-seg");
      if (dataSeg) dataSeg.style.width = `${dataPct}%`;
      if (holoSeg) holoSeg.style.width = `${holoPct}%`;
      if ($("#mixtape-cap-data-label")) {
        const bytes = lay.dvd_video ? lay.effective_data_bytes : lay.data_bytes;
        $("#mixtape-cap-data-label").textContent = mixtapeState.audio_cd
          ? `Music: ${Math.round(mixtapeState.audio_cd.minutes)} min (${dataPct.toFixed(1)}%)`
          : `Data: ${fmtBytes(bytes || 0)} (${dataPct.toFixed(1)}%)`;
      }
      if ($("#mixtape-cap-holo-label")) {
        $("#mixtape-cap-holo-label").textContent = `${mixtapeIsCd() ? "Picture" : "Hologram"}: ${fmtBytes(lay.free_hologram_bytes || 0)} (${holoPct.toFixed(1)}%)`;
      }
      if ($("#mixtape-kpi-size")) $("#mixtape-kpi-size").textContent = fmtBytes(lay.data_bytes || 0);
      if ($("#mixtape-kpi-data-mm")) {
        $("#mixtape-kpi-data-mm").textContent = (mixtapeState.files.length || mixtapeState.include_guide)
          ? mixtapeBandText(mixtapeBands(lay)) || `${lay.data_band_mm[0]}–${lay.data_band_mm[1]} mm`
          : "—";
      }
      if ($("#mixtape-kpi-holo-mm")) {
        $("#mixtape-kpi-holo-mm").textContent = `${lay.holo_band_mm[0]}–${lay.holo_band_mm[1]} mm`;
      }
      if ($("#mixtape-kpi-playtime")) {
        const pt = lay.free_playtime || {};
        const fmtH = (h) => (h >= 1 ? `${h.toFixed(1)} h` : `${Math.round(h * 60)} min`);
        $("#mixtape-kpi-playtime").textContent = pt.mp3_128_hours !== undefined ? `about ${fmtH(pt.mp3_128_hours)} of MP3 (128k)` : "—";
      }
      if ($("#mixtape-kpi-files")) {
        $("#mixtape-kpi-files").textContent = mixtapeState.audio_cd ? `${mixtapeState.audio_cd.track_count}` : `${lay.file_count}${lay.include_guide ? " +1" : ""}`;
      }

      const fitBadge = $("#mixtape-fit-badge");
      const warnEl = $("#mixtape-warn-banner");
      if (mixtapeState.audio_cd?.error) {
        if (fitBadge) fitBadge.textContent = "Does Not Fit";
        if (warnEl) {
          warnEl.textContent = mixtapeState.audio_cd.error;
          warnEl.className = "mixtape-warn-banner is-error";
        }
      } else if (!lay.fits) {
        if (fitBadge) fitBadge.textContent = "Over Capacity";
        if (warnEl) {
          warnEl.textContent = `Files exceed disc capacity by ${fmtBytes(lay.overflow_bytes)}. Remove files or select a larger disc preset.`;
          warnEl.className = "mixtape-warn-banner is-error";
        }
      } else if (lay.limit_error) {
        if (fitBadge) fitBadge.textContent = "Over Limit";
        if (warnEl) {
          warnEl.textContent = lay.limit_error;
          warnEl.className = "mixtape-warn-banner is-error";
        }
      } else if (lay.low_holo_warning) {
        if (fitBadge) fitBadge.textContent = mixtapeIsCd() ? "Tight Picture Band" : "Tight Hologram Band";
        if (warnEl) {
          warnEl.textContent = `Only ${lay.holo_width_mm.toFixed(1)} mm remains for the ${mixtapeZoneWord()} zone. Keep your ${mixtapeZoneWord()} compact or reduce data size.`;
          warnEl.className = "mixtape-warn-banner";
        }
      } else {
        const overlap = mixtapeState.files.length ? mixtapePictureConflict() : null;
        if (fitBadge) fitBadge.textContent = overlap ? "Overlaps Picture" : mixtapeState.enabled ? "Fits Cleanly" : "Ready";
        if (warnEl) {
          warnEl.textContent = overlap || "";
          warnEl.className = overlap ? "mixtape-warn-banner" : "mixtape-warn-banner hidden";
        }
      }
      if (fitBadge) fitBadge.classList.toggle("warn", !/^(Fits Cleanly|Ready)$/.test(fitBadge.textContent));
      const above = $("#mixtape-warn-banner-files");
      if (above && warnEl) {
        above.textContent = warnEl.textContent;
        above.className = warnEl.className;
      }
      const renamed = $("#mixtape-renamed");
      if (renamed) {
        renamed.textContent = renamedText(lay.renamed);
        renamed.classList.toggle("hidden", !lay.renamed?.length);
      }
    }

    renderMixtapeFsTree();
    syncGeneratorMixtapeBars();
    redrawAllDiscPreviews();
    syncMixtapeApply();
  }

  // Why the staged Mixtape can't go onto the picked ISO: the server checks it against that disc's preset and picture.
  let mixtapeApplyCheck = 0;
  let mixtapeApplyInfo = null; // the server's answer for the picked ISO: its bands and size
  // The chosen ISO is a CD image: a CD's filesystem belongs to the engine, so a Mixtape is not spliced in, the CD is rebuilt.
  function mixtapeTargetIsCd() {
    const sel = $("#mixtape-target-iso");
    return sel?.selectedOptions?.[0]?.dataset.media === "cd";
  }
  function mixtapeApplyDialog(cd, inPlace, count, zone, bandText, isoSize) {
    const rings = zone === "both" ? "both rings" : `${zone} ring`;
    if (cd) {
      return {
        title: inPlace ? "Rebuild CD With Mixtape?" : "Rebuild CD Copy With Mixtape?",
        alertHtml: `Rebuild the CD from its stored picture with <strong>${count}</strong> Mixtape file(s) in the <strong>${rings}</strong>${bandText ? ` (${bandText})` : ""}?`,
        details: inPlace
          ? "Same measured preset. The CD image is rebuilt in place and keeps its disc ID. It is replaced only when the new image is built and checked; if anything fails or you cancel, it stays as it was."
          : "Same measured preset. The rebuilt CD is a new image with a new disc ID. The original stays completely unchanged.",
        okText: inPlace ? "Rebuild with Mixtape" : "Rebuild as Copy",
      };
    }
    return {
      title: inPlace ? "Splice Mixtape Into Existing ISO?" : "Create Hybrid Copy of ISO?",
      alertHtml: inPlace
        ? `Write <strong>${count}</strong> Mixtape file(s) into the <strong>${rings}</strong>${bandText ? ` (${bandText})` : ""} of the selected ISO?`
        : `Duplicate the selected ISO${isoSize ? ` (${isoSize})` : ""} and embed <strong>${count}</strong> Mixtape file(s) into the new copy?`,
      details: inPlace
        ? "Sectors outside the Mixtape data band remain untouched. HoloBurn works on a temporary copy and replaces the ISO only when the copy is finished and checked, so it needs free disk space equal to the ISO's size while it works. If anything fails or you cancel, the ISO stays as it was."
        : "Original hologram ISO stays completely unchanged.",
      okText: inPlace ? "Update ISO" : "Create Hybrid Copy",
    };
  }
  function syncMixtapeApplyLabels() {
    const cd = mixtapeTargetIsCd();
    const btn = $("#btn-mixtape-apply-iso");
    if (btn) btn.textContent = cd ? "Rebuild with Mixtape" : "Add to ISO";
    const lbl = $("#mixtape-splice-inplace-label");
    if (lbl) {
      lbl.textContent = cd ? " Rebuild this CD in place (keeps its disc ID)" : " Update this ISO (safe copy)";
      const wrap = lbl.closest("label");
      if (wrap) {
        wrap.dataset.dvdTitle ??= wrap.title;
        wrap.title = cd
          ? "When checked, the CD is rebuilt from its stored picture with the Mixtape, keeping its disc ID. Uncheck to keep the original and create a separate rebuilt copy with a new disc ID."
          : wrap.dataset.dvdTitle;
      }
    }
  }
  async function syncMixtapeApply() {
    const seq = ++mixtapeApplyCheck;
    const btn = $("#btn-mixtape-apply-iso");
    const out = $("#mixtape-apply-reason");
    const itemId = $("#mixtape-target-iso")?.value;
    syncMixtapeApplyLabels();
    let res = mixtapeState.cd_player
      ? { reason: "Music for CD players can only be added while a disc is built. Generate the CD again, or turn This disc plays in a CD player off to add the files as data." }
      : null;
    if (itemId && !res) {
      if (btn) btn.disabled = true; // until the answer for this choice is in
      const q = new URLSearchParams({
        check: "true", zone: mixtapeState.zone, include_guide: mixtapeState.include_guide ? "true" : "false",
        outer_max_mb: mixtapeState.outer_max_mb, inner_max_mb: mixtapeState.inner_max_mb,
      });
      try {
        const r = await fetch(`/api/outputs/${encodeURIComponent(itemId)}/mixtape?${q}`);
        if (r.ok) res = (await r.json()).apply || null;
      } catch (_) {} // unchecked: the splice itself refuses what it must
      if (seq !== mixtapeApplyCheck) return;
    }
    mixtapeApplyInfo = res;
    if (btn) btn.disabled = !itemId || !!res?.reason;
    if (out) {
      const room = res?.room ? `Beside this disc's picture, the outer ring holds up to ${res.room.outer_mb} MB and the inner ring up to ${res.room.inner_mb} MB.` : "";
      const text = itemId || res ? [res?.reason || res?.note, room].filter(Boolean).join(" ") : "Pick an ISO first.";
      out.textContent = text;
      out.className = itemId ? `mixtape-warn-banner${res?.reason ? " is-error" : ""}` : "muted small";
      out.classList.toggle("hidden", !text);
    }
  }

  // Returns true when this was the first file and it turned "Add these files to new discs" on (the server does that).
  function applyMixtapePayload(data) {
    if (!data) return false;
    const turnedOn = !mixtapeState.enabled && !mixtapeState.files.length && !!data.enabled && !!data.files?.length;
    mixtapeState.enabled = !!data.enabled;
    mixtapeState.volume_label = data.volume_label || "HOLOBURN_MIXTAPE";
    mixtapeState.zone = ["inner", "both"].includes(data.zone) ? data.zone : "outer";
    mixtapeState.outer_max_mb = Number(data.outer_max_mb) || 0;
    mixtapeState.inner_max_mb = Number(data.inner_max_mb) || 0;
    mixtapeState.include_guide = data.include_guide !== false;
    mixtapeState.include_playlist = data.include_playlist !== false;
    mixtapeState.files = Array.isArray(data.files) ? data.files : [];
    mixtapeState.dvd_player = !!data.dvd_player;
    mixtapeState.tv = data.tv || "pal";
    mixtapeState.aspect = data.aspect || "16:9";
    mixtapeState.keep_originals = data.keep_originals !== false;
    mixtapeState.dvd_problem = data.dvd_problem || null;
    mixtapeState.cd_player = !!data.cd_player;
    mixtapeState.cd_problem = data.cd_problem || null;
    mixtapeState.cd_note = data.cd_note || "";
    mixtapeState.audio_cd = data.audio_cd || null;
    mixtapeState.layout = data.layout || null;
    renderMixtapeUI();
    return turnedOn;
  }
  const MIXTAPE_ON_TEXT = "New discs will include these files.";

  async function mixtapeFileFailed(r) {
    const d = await r.json().catch(() => ({}));
    toast(typeof d.detail === "string" ? d.detail : "Could not change the file", "error");
    await loadMixtapeStaging();
  }

  async function loadMixtapeStaging(presetOverride) {
    const preset = presetOverride || activePresetId();
    try {
      const r = await fetch(`/api/mixtape/staging?preset=${encodeURIComponent(preset)}`);
      listFailed("#mixtape-file-list", "the Mixtape files", !r.ok);
      if (r.ok) return applyMixtapePayload(await r.json());
    } catch (_) { listFailed("#mixtape-file-list", "the Mixtape files"); }
    return false;
  }

  async function saveMixtapeConfig(patch) {
    const fd = new FormData();
    if (patch.enabled !== undefined) fd.append("enabled", patch.enabled ? "true" : "false");
    if (patch.volume_label !== undefined) fd.append("volume_label", patch.volume_label);
    if (patch.zone !== undefined) fd.append("zone", patch.zone);
    if (patch.outer_max_mb !== undefined) fd.append("outer_max_mb", patch.outer_max_mb);
    if (patch.inner_max_mb !== undefined) fd.append("inner_max_mb", patch.inner_max_mb);
    if (patch.include_guide !== undefined) fd.append("include_guide", patch.include_guide ? "true" : "false");
    if (patch.include_playlist !== undefined) fd.append("include_playlist", patch.include_playlist ? "true" : "false");
    if (patch.dvd_player !== undefined) fd.append("dvd_player", patch.dvd_player ? "true" : "false");
    if (patch.cd_player !== undefined) fd.append("cd_player", patch.cd_player ? "true" : "false");
    if (patch.tv !== undefined) fd.append("tv", patch.tv);
    if (patch.aspect !== undefined) fd.append("aspect", patch.aspect);
    if (patch.keep_originals !== undefined) fd.append("keep_originals", patch.keep_originals ? "true" : "false");
    fd.append("preset", activePresetId());
    const r = await fetch("/api/mixtape/staging/config", { method: "POST", body: fd });
    if (r.ok) return applyMixtapePayload(await r.json());
    const err = await r.json().catch(() => ({}));
    toast(typeof err.detail === "string" ? err.detail : "Could not save the Mixtape settings.", "error");
    renderMixtapeUI(); // put the controls back to what is saved
  }

  async function refreshMixtapeDropdowns(preselectOutputId) {
    // Existing ISOs dropdown
    const isoSel = $("#mixtape-target-iso");
    if (isoSel) {
      try {
        const r = await fetch("/api/outputs");
        if (r.ok) {
          const data = await r.json();
          const items = (data.items || []).filter((it) => it.iso_name && !isCalibrationIso(it));
          const prev = preselectOutputId || isoSel.value;
          isoSel.innerHTML = `<option value="">-- pick an existing ISO (${items.length}) --</option>` +
            items.map((it) => {
              const meta = [it.preset ? presetDisplayName(presetsById.get(it.preset) || { id: it.preset, name: it.preset }) : "", fmtBytes(it.size_bytes), it.audio_cd ? "Audio CD" : it.mixtape ? "Hybrid" : ""].filter(Boolean).join(" • ");
              return `<option value="${escapeHtml(it.id)}" data-name="${escapeHtml(it.name)}" data-meta="${escapeHtml(meta)}" data-thumb="${escapeHtml(thumbUrl((it.previews || [])[0] || ""))}" data-media="${escapeHtml(it.media_type || "")}" data-preset="${escapeHtml(it.preset || "")}">${escapeHtml(it.name)} — ${escapeHtml(it.iso_name)}${it.mixtape ? " [Hybrid]" : ""}</option>`;
            }).join("");
          if (prev && items.some((x) => x.id === prev)) isoSel.value = prev;
        }
      } catch (_) {}
      syncMixtapeApply();
    }
  }

  window.addMixtapeLibraryAsset = async function addMixtapeLibraryAsset(item) {
    const lid = typeof item === "string" ? item : item?.id;
    if (!lid) return;
    const fd = new FormData();
    fd.append("library_item_id", lid);
    fd.append("folder", $("#mixtape-upload-folder")?.value || "auto");
    fd.append("preset", activePresetId());
    const r = await send("/api/mixtape/staging/from-library", { method: "POST", body: fd });
    if (!r.ok) {
      await showFailed(r, "Could not add the file to Mixtape.");
      return;
    }
    const turnedOn = applyMixtapePayload(await r.json());
    toast(turnedOn ? `Added. ${MIXTAPE_ON_TEXT}` : `Added ${item?.name || "Asset Library file"} to Mixtape.`);
  };

  window.loadMixtapeTab = async function loadMixtapeTab(preselectOutputId) {
    await Promise.all([loadMixtapeStaging(), refreshMixtapeDropdowns(preselectOutputId)]);
    drawMixtapeDiscCanvas();
  };

  window.openMixtapeForOutput = async function openMixtapeForOutput(outputId) {
    switchTab("mixtape");
    await window.loadMixtapeTab(outputId);
    const sel = $("#mixtape-target-iso");
    if (sel && outputId) {
      sel.value = outputId;
      syncMixtapeApply();
      ($("#mixtape-target-iso-picker") || sel).scrollIntoView({ behavior: scrollBehavior(), block: "center" });
    }
  };

  async function uploadMixtapeFiles(fileList) {
    const arr = Array.from(fileList || []).filter(Boolean);
    if (!arr.length || mixtapeState.uploading) return;
    mixtapeState.uploading = true;
    const dz = $("#mixtape-dropzone");
    const origHtml = dz ? dz.innerHTML : "";
    if (dz) {
      dz.innerHTML = `<svg class="ico"><use href="#i-upload"/></svg><div><strong>Uploading ${arr.length} file${arr.length === 1 ? "" : "s"}…</strong><div class="muted small">Streaming into Mixtape staging workspace</div></div>`;
    }
    try {
      const fd = new FormData();
      for (const f of arr) fd.append("files", f);
      fd.append("folder", $("#mixtape-upload-folder")?.value || "auto");
      fd.append("preset", activePresetId());
      const r = await fetch("/api/mixtape/staging/upload", { method: "POST", body: fd });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        throw new Error(err.detail || `Upload failed (${r.status})`);
      }
      const turnedOn = applyMixtapePayload(await r.json());
      toast(turnedOn ? `Added. ${MIXTAPE_ON_TEXT}` : `Added ${arr.length} file${arr.length === 1 ? "" : "s"} to Mixtape.`);
    } catch (err) {
      toast(failReason(err) || "Failed to upload Mixtape files", "error");
    } finally {
      mixtapeState.uploading = false;
      if (dz && origHtml) {
        dz.innerHTML = origHtml;
        rebindFileInput();
      }
    }
  }

  async function removeMixtapeTree(root) {
    const q = new URLSearchParams({ path: root, preset: activePresetId() });
    const r = await fetch(`/api/mixtape/staging/tree?${q}`, { method: "DELETE" });
    if (r.ok) applyMixtapePayload(await r.json());
    return r;
  }

  // Files the operating system leaves in folders; nothing on a disc needs them.
  const TREE_JUNK = /(^|\/)(\.DS_Store|Thumbs\.db|desktop\.ini)$/i;

  // The server takes at most 1000 files in one request, and 30 GB.
  function treeBatches(files, maxFiles = 500, maxBytes = 4e9) {
    const out = [];
    let bytes = 0;
    for (const f of files) {
      const last = out[out.length - 1];
      if (!last || last.length >= maxFiles || bytes + f.file.size > maxBytes) {
        out.push([f]);
        bytes = f.file.size;
      } else {
        last.push(f);
        bytes += f.file.size;
      }
    }
    return out;
  }

  const treeUpload = { stop: null };
  function showTreeStatus(text, tone = "") {
    const box = $("#tree-status");
    if (!box) return;
    box.textContent = text || "";
    box.classList.toggle("hidden", !text);
    box.classList.toggle("is-error", tone === "error");
    box.classList.toggle("is-ok", tone === "ok");
  }

  // Upload folders with everything in them, all or nothing: half a game is of no use.
  async function addMixtapeTree(picked) {
    if (mixtapeState.uploading) return;
    const files = picked.filter(({ path }) => path.includes("/") && !TREE_JUNK.test(path));
    if (!files.length) return showTreeStatus("There are no files in this folder.", "error");
    const roots = [...new Set(files.map(({ path }) => path.split("/")[0]))];
    const staged = new Set(mixtapeTrees(mixtapeState.files).map((t) => t.root.toLowerCase()));
    const twice = roots.find((r) => staged.has(r.toLowerCase()));
    if (twice) return showTreeStatus(`'${twice}' is already in the Mixtape. Remove it from the list first.`, "error");
    const total = files.reduce((n, f) => n + f.file.size, 0) || 1;
    mixtapeState.uploading = true;
    treeUpload.stop = new AbortController();
    $("#btn-tree-folder").disabled = true;
    $("#btn-tree-cancel").classList.remove("hidden");
    let sent = 0;
    let turnedOn = false;
    const progress = (bytes) => showTreeStatus(`Uploading ${filesText(files.length)}… ${Math.min(99, Math.floor((bytes / total) * 100))}%`);
    progress(0);
    try {
      for (const batch of treeBatches(files)) {
        if (treeUpload.stop.signal.aborted) throw new DOMException("Cancelled.", "AbortError");
        const size = batch.reduce((n, f) => n + f.file.size, 0);
        const fd = new FormData();
        for (const { file } of batch) fd.append("files", file);
        fd.append("paths", JSON.stringify(batch.map(({ path }) => path)));
        fd.append("preset", activePresetId());
        const r = await postFormWithProgress("/api/mixtape/staging/upload", fd, (f) => progress(sent + size * f), treeUpload.stop.signal);
        if (!r.ok || !r.data) throw new Error(typeof r.data?.detail === "string" && r.data.detail ? r.data.detail : `The server said no (${r.status}).`);
        sent += size;
        turnedOn = applyMixtapePayload(r.data) || turnedOn;
      }
      showTreeStatus(`Added '${roots.join("', '")}': ${filesText(files.length)}, ${fmtBytes(total)}.`, "ok");
      if (turnedOn) toast(`Added. ${MIXTAPE_ON_TEXT}`);
    } catch (err) {
      let left = false;
      for (const root of roots) { // 404: nothing of it had arrived
        const r = await removeMixtapeTree(root).catch(() => null);
        left = left || !(r?.ok || r?.status === 404);
      }
      const tail = left ? "Part of the folder is in the list. Remove it there." : "Nothing was added.";
      if (err.name === "AbortError") showTreeStatus(`Cancelled. ${tail}`, left ? "error" : "");
      else showTreeStatus(`${(failReason(err) || "The folder could not be added.").replace(/[.!]*$/, ".")} ${tail}`, "error");
    } finally {
      mixtapeState.uploading = false;
      treeUpload.stop = null;
      $("#btn-tree-folder").disabled = false;
      $("#btn-tree-cancel").classList.add("hidden");
    }
  }

  // Dropped things: folders stay as they are, single files are sorted as usual.
  async function dropOnMixtape(dt) {
    if (mixtapeState.uploading) return;
    try {
      const picked = await droppedFiles(dt);
      const tree = picked.filter(({ path }) => path.includes("/"));
      const single = picked.filter(({ path }) => !path.includes("/"));
      if (single.length) await uploadMixtapeFiles(single.map(({ file }) => file));
      if (tree.length || !single.length) await addMixtapeTree(tree);
    } catch (err) {
      showTreeStatus(failReason(err) || "The folder could not be read.", "error");
    }
  }

  function rebindFileInput() {
    const inp = $("#mixtape-file-input");
    if (!inp) return;
    inp.addEventListener("change", () => {
      if (inp.files?.length) uploadMixtapeFiles(inp.files);
      inp.value = "";
    });
  }

  // Bind UI events
  $("#mixtape-enabled-toggle")?.addEventListener("change", (e) => {
    saveMixtapeConfig({ enabled: e.target.checked });
  });

  let volTimer = null;
  $("#mixtape-volume-label")?.addEventListener("input", (e) => {
    mixtapeState.volume_label = e.target.value.trim() || "HOLOBURN_MIXTAPE";
    renderMixtapeFsTree();
    drawMixtapeDiscCanvas();
    clearTimeout(volTimer);
    volTimer = setTimeout(() => saveMixtapeConfig({ volume_label: mixtapeState.volume_label }), 350);
  });

  $("#mixtape-preset-select")?.addEventListener("change", (e) => {
    loadMixtapeStaging(e.target.value);
  });

  // The rings are those of the form in use: follow its preset when it changes and when its tab is opened.
  function followFormPreset(tab) {
    const preset = $(`#form-${tab}`)?.querySelector('[name="preset"]')?.value;
    if (!preset) return;
    if ($("#mixtape-preset-select")) $("#mixtape-preset-select").value = preset;
    loadMixtapeStaging(preset);
  }
  window.followFormPreset = followFormPreset;
  for (const tab of ["hologram", "tilt", "art2d", "zoetrope"]) {
    $(`#form-${tab}`)?.querySelector('[name="preset"]')?.addEventListener("change", () => followFormPreset(tab));
  }

  $$("#mixtape-zone-cards .mixtape-zone-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      saveMixtapeConfig({ zone: btn.dataset.zone });
    });
  });

  for (const ring of ["outer", "inner"]) {
    $(`#mixtape-${ring}-max`)?.addEventListener("change", (e) => {
      saveMixtapeConfig({ [`${ring}_max_mb`]: Math.max(0, Number(e.target.value) || 0) });
    });
  }

  $("#mixtape-dvd-player")?.addEventListener("click", (e) => {
    if (e.target.getAttribute("aria-disabled") === "true") e.preventDefault();
  });
  $("#mixtape-dvd-player")?.addEventListener("change", (e) => saveMixtapeConfig({ dvd_player: e.target.checked }));
  $("#mixtape-cd-player")?.addEventListener("click", (e) => {
    if (e.target.getAttribute("aria-disabled") === "true") e.preventDefault();
  });
  $("#mixtape-cd-player")?.addEventListener("change", (e) => saveMixtapeConfig({ cd_player: e.target.checked }));
  $("#mixtape-dvd-tv")?.addEventListener("change", (e) => saveMixtapeConfig({ tv: e.target.value }));
  $("#mixtape-dvd-aspect")?.addEventListener("change", (e) => saveMixtapeConfig({ aspect: e.target.value }));
  $("#mixtape-dvd-keep")?.addEventListener("change", (e) => saveMixtapeConfig({ keep_originals: e.target.checked }));

  $("#mixtape-include-guide")?.addEventListener("change", (e) => {
    saveMixtapeConfig({ include_guide: e.target.checked });
  });

  $("#mixtape-include-playlist")?.addEventListener("change", (e) => {
    saveMixtapeConfig({ include_playlist: e.target.checked });
  });

  // Add and convert: one audio or video file becomes MP3 or MP4 in a background job, then lands in the staged list.
  const AUDIO_EXT = /\.(mp3|m4a|aac|flac|wav|ogg|oga|opus|wma|aif|aiff|alac)$/i;
  const VIDEO_EXT = /\.(mp4|m4v|mkv|mov|avi|webm|wmv|flv|mpg|mpeg|ts|3gp)$/i;
  const CONVERT_QUALITY = {
    audio: [[128, "128 kbps MP3 (small)"], [192, "192 kbps MP3 (good)"], [320, "320 kbps MP3 (best)"]],
    video: [[1000, "1000 kbps (small)"], [2000, "2000 kbps (good)"], [4000, "4000 kbps (best)"]],
  };
  const convertState = { jobId: null, running: false };

  function convertKind(file) {
    if (!file) return "";
    const t = file.type || "";
    if (t.startsWith("audio/")) return "audio";
    if (t.startsWith("video/")) return "video";
    if (AUDIO_EXT.test(file.name)) return "audio";
    if (VIDEO_EXT.test(file.name)) return "video";
    return "auto";
  }

  function showConvertStatus(text, tone = "") {
    const box = $("#mixtape-convert-status");
    if (!box) return;
    box.textContent = text || "";
    box.classList.toggle("hidden", !text);
    box.classList.toggle("is-error", tone === "error");
    box.classList.toggle("is-ok", tone === "ok");
  }

  function syncConvertControls() {
    const file = $("#mixtape-convert-file")?.files?.[0];
    const kind = convertKind(file);
    const sel = $("#mixtape-convert-quality");
    if (sel && sel.dataset.kind !== kind) {
      sel.dataset.kind = kind;
      sel.innerHTML = `<option value="0" selected>Fit the room left</option>` +
        (CONVERT_QUALITY[kind] || []).map(([v, label]) => `<option value="${v}">${label}</option>`).join("");
    }
    $("#mixtape-convert-height-wrap")?.classList.toggle("hidden", kind !== "video");
    const busy = convertState.running;
    const pick = $("#mixtape-convert-file");
    if (pick) pick.disabled = busy;
    if (sel) sel.disabled = busy;
    const hsel = $("#mixtape-convert-height");
    if (hsel) hsel.disabled = busy;
    const go = $("#btn-mixtape-convert");
    if (go) {
      go.disabled = busy || !file;
      go.textContent = busy ? "Converting…" : "Convert and add";
    }
    $("#btn-mixtape-convert-cancel")?.classList.toggle("hidden", !busy);
  }

  function convertProgressText(job) {
    if (job.status === "queued") return "Waiting for its turn…";
    const pct = [...(job.logs || [])].reverse().map((l) => /^\[convert\] (\d+)%/.exec(l)).find(Boolean);
    return pct ? `Converting… ${pct[1]}%` : "Converting…";
  }

  function convertErrorText(job) {
    const line = [...(job.logs || [])].reverse().find((l) => l.startsWith("[error]"));
    return (line ? line.replace(/^\[error\]\s*/, "") : "") || "The conversion did not work. Try another file.";
  }

  // One file through the convert job. `say` shows the progress; returns the finished job, throws on a failure.
  async function convertOne(file, quality, say) {
    const kind = convertKind(file);
    const fd = new FormData();
    fd.append("file", file);
    fd.append("kind", kind);
    if (kind === "audio") fd.append("audio_kbps", String(quality));
    if (kind === "video") {
      fd.append("video_kbps", String(quality));
      fd.append("max_height", $("#mixtape-convert-height")?.value || "720");
    }
    fd.append("preset", activePresetId());
    fd.append("folder", $("#mixtape-upload-folder")?.value || "auto");
    say(`Sending '${file.name}'…`);
    const r = await fetch("/api/mixtape/staging/convert", { method: "POST", body: fd });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === "string" && data.detail ? data.detail : `The server said no (${r.status}).`);
    convertState.jobId = data.job_id;
    return followConvertJob(data.job_id, data.job, say);
  }

  // Poll a conversion until it is over. Used by Add and convert and by Add an album.
  async function followConvertJob(jobId, job, say) {
    for (;;) {
      if (jobOver(job)) return job;
      if (job) say(convertProgressText(job), job);
      await new Promise((res) => setTimeout(res, 1200));
      try {
        const jr = await fetch(`/api/jobs/${jobId}`);
        if (jr.status === 404) throw new Error("The conversion was lost. Try again.");
        if (jr.ok) job = await jr.json();
      } catch (e) {
        if (e.message === "The conversion was lost. Try again.") throw e; // a network blip: keep polling
      }
    }
  }

  async function runMixtapeConvert() {
    const files = Array.from($("#mixtape-convert-file")?.files || []);
    if (!files.length || convertState.running) return;
    const n = files.length;
    const picked = convertKind(files[0]); // the Quality list is for this kind
    const quality = parseInt($("#mixtape-convert-quality")?.value || "0", 10) || 0;
    convertState.running = true;
    convertState.cancelled = false;
    syncConvertControls();
    let added = 0;
    let file = files[0];
    let last = null;
    try {
      for (let i = 0; i < n && !convertState.cancelled; i++) {
        file = files[i];
        const say = (text, job) => {
          if (n === 1) return showConvertStatus(text);
          const pct = /(\d+)%/.exec(job ? text : "");
          showConvertStatus(`Converting ${i + 1} of ${n} · '${file.name}'${pct ? ` ${pct[1]}%` : ""}`);
        };
        const job = await convertOne(file, convertKind(file) === picked ? quality : 0, say);
        if (job.status === "cancelled") convertState.cancelled = true;
        else if (job.status === "failed") throw new Error(convertErrorText(job));
        else {
          added++;
          last = job.meta?.converted;
          if (await loadMixtapeStaging()) toast(`Added. ${MIXTAPE_ON_TEXT}`);
        }
      }
      if (convertState.cancelled) {
        showConvertStatus(added ? `Cancelled. ${added} of ${n} added.` : "Cancelled. Nothing was added.");
      } else {
        showConvertStatus(
          n > 1 ? `Added ${added} files to the Mixtape.`
            : last ? `Added '${last.name}': ${fmtBytes(last.in_bytes)} to ${fmtBytes(last.out_bytes)} (${last.kbps} kbps).` : "Added to the Mixtape.",
          "ok",
        );
        const pick = $("#mixtape-convert-file");
        if (pick) pick.value = "";
      }
    } catch (err) {
      const why = failReason(err) || "The conversion did not work.";
      showConvertStatus(n > 1 ? `'${file.name}': ${why} ${added} of ${n} added.` : why, "error");
    } finally {
      convertState.running = false;
      convertState.jobId = null;
      syncConvertControls();
    }
  }

  $("#mixtape-convert-file")?.addEventListener("change", () => {
    showConvertStatus("");
    syncConvertControls();
  });
  $("#btn-mixtape-convert")?.addEventListener("click", runMixtapeConvert);
  $("#btn-mixtape-convert-cancel")?.addEventListener("click", async () => {
    convertState.cancelled = true; // the files after this one are not started
    if (!convertState.jobId) return;
    $("#btn-mixtape-convert-cancel").disabled = true;
    try { await fetch(`/api/jobs/${convertState.jobId}/cancel`, { method: "POST" }); } catch (_) {}
    $("#btn-mixtape-convert-cancel").disabled = false;
  });
  syncConvertControls();

  // Add an album: a folder with its songs and cover is uploaded, then one job converts every song and stages them together.
  const ALBUM_AUDIO = /\.(mp3|m4a|aac|flac|wav|ogg|oga|opus|wma|aiff?|alac)$/i; // as in app/album.py
  const ALBUM_IMAGE = /\.(jpe?g|png|webp)$/i;
  const albumState = { album: null, busy: false, jobId: null, upload: null, coverId: null, coverUrl: "" };

  function showAlbumStatus(text, tone = "") {
    const box = $("#album-status");
    if (!box) return;
    box.textContent = text || "";
    box.classList.toggle("hidden", !text);
    box.classList.toggle("is-error", tone === "error");
    box.classList.toggle("is-ok", tone === "ok");
  }

  // [{ file, path }] of a file picker's list. A folder picker gives each file its path in the folder.
  function pickedFiles(list) {
    return Array.from(list || []).map((file) => ({ file, path: file.webkitRelativePath || file.name }));
  }

  // The same for a drop, with everything inside dropped folders. The entries must be read before the first await.
  async function droppedFiles(dt) {
    const entries = Array.from(dt?.items || []).map((it) => it.webkitGetAsEntry?.()).filter(Boolean);
    if (!entries.length) return pickedFiles(dt?.files);
    const out = [];
    const walk = async (entry, base) => {
      const path = base + entry.name;
      if (entry.isFile) out.push({ file: await new Promise((ok, no) => entry.file(ok, no)), path });
      else {
        const reader = entry.createReader();
        for (;;) { // gives at most 100 entries at a time
          const some = await new Promise((ok, no) => reader.readEntries(ok, no));
          if (!some.length) break;
          for (const e of some) await walk(e, `${path}/`);
        }
      }
    };
    for (const e of entries) await walk(e, "");
    return out;
  }

  // The songs and the cover in the picked files, or null if there is no song.
  function findAlbum(picked) {
    const seen = picked.filter(({ path }) => !path.split("/").some((p) => p.startsWith(".") && !p.startsWith("..")));
    const songs = seen.filter(({ path }) => ALBUM_AUDIO.test(path));
    if (!songs.length) return null;
    const names = ["cover", "folder", "front", "albumart", "album"];
    const rank = ({ path }) => {
      const i = names.indexOf(path.split("/").pop().replace(/\.[^.]*$/, "").toLowerCase());
      return i < 0 ? names.length : i;
    };
    const cover = seen.filter(({ path }) => ALBUM_IMAGE.test(path))
      .sort((a, b) => rank(a) - rank(b) || a.path.localeCompare(b.path, undefined, { numeric: true }))[0] || null;
    const dirs = songs.map(({ path }) => path.split("/").slice(0, -1));
    const common = dirs[0].filter((d, i) => dirs.every((x) => x.slice(0, i + 1).join("/") === dirs[0].slice(0, i + 1).join("/")));
    return { title: common[common.length - 1] || "Album", songs, cover, bytes: songs.reduce((n, s) => n + s.file.size, 0) };
  }

  function syncAlbumControls() {
    const { busy, album } = albumState;
    $("#album-found")?.classList.toggle("hidden", !album);
    $("#album-actions")?.classList.toggle("hidden", !album);
    $("#btn-album-cancel")?.classList.toggle("hidden", !busy);
    $("#btn-album-cover")?.classList.toggle("hidden", busy || !albumState.coverId);
    const go = $("#btn-album-add");
    if (go) {
      go.disabled = busy || !album;
      go.textContent = busy ? "Adding…" : "Add Album";
    }
    for (const id of ["#album-quality", "#btn-album-folder", "#btn-album-files"]) if ($(id)) $(id).disabled = busy;
  }

  function showAlbum(picked) {
    if (albumState.busy || !picked.length) return;
    const album = findAlbum(picked);
    if (albumState.coverUrl) URL.revokeObjectURL(albumState.coverUrl);
    Object.assign(albumState, { album, coverId: null, coverUrl: album?.cover ? URL.createObjectURL(album.cover.file) : "" });
    showAlbumStatus(album ? "" : "There is no music in this folder.", album ? "" : "error");
    const img = $("#album-cover");
    if (img) {
      img.classList.toggle("hidden", !albumState.coverUrl);
      if (albumState.coverUrl) img.src = albumState.coverUrl;
      else img.removeAttribute("src");
    }
    if (album) {
      const n = album.songs.length;
      $("#album-title").textContent = album.title;
      $("#album-meta").textContent = [`${n} ${n === 1 ? "song" : "songs"}`, fmtBytes(album.bytes), album.cover ? "" : "no cover file"].filter(Boolean).join(" · ");
    }
    syncAlbumControls();
  }

  async function addAlbum() {
    const album = albumState.album;
    if (albumState.busy || !album) return;
    const quality = $("#album-quality")?.value || "0";
    const send = album.cover ? [...album.songs, album.cover] : album.songs;
    const fd = new FormData();
    for (const { file } of send) fd.append("files", file);
    fd.append("paths", JSON.stringify(send.map(({ path }) => path)));
    fd.append("audio_kbps", quality === "keep" ? "0" : quality);
    fd.append("keep_files", quality === "keep" ? "true" : "false");
    fd.append("preset", activePresetId());
    albumState.busy = true;
    albumState.coverId = null;
    albumState.upload = new AbortController();
    syncAlbumControls();
    showAlbumStatus("Uploading… 0%");
    try {
      const r = await postFormWithProgress("/api/mixtape/staging/album", fd,
        (f) => showAlbumStatus(f < 1 ? `Uploading… ${Math.floor(f * 100)}%` : "Starting…"), albumState.upload.signal);
      if (!r.ok || !r.data) throw new Error(typeof r.data?.detail === "string" && r.data.detail ? r.data.detail : `The server said no (${r.status}).`);
      albumState.jobId = r.data.job_id;
      const job = await followConvertJob(r.data.job_id, r.data.job, (text) => showAlbumStatus(text));
      if (job.status === "cancelled") {
        showAlbumStatus("Cancelled. Nothing was added.");
      } else if (job.status !== "done") {
        throw new Error(convertErrorText(job));
      } else {
        const done = job.meta?.album_added || {};
        albumState.coverId = done.cover_item_id || null;
        const how = done.kbps ? ` at ${done.kbps} kbps` : "";
        showAlbumStatus(`Added '${job.meta?.mixtape_album?.album || album.title}': ${done.count} ${done.count === 1 ? "song" : "songs"}, ${fmtBytes(done.bytes || 0)}${how}.`, "ok");
        if (await loadMixtapeStaging()) toast(`Added. ${MIXTAPE_ON_TEXT}`);
      }
    } catch (err) {
      if (err.name === "AbortError") showAlbumStatus("Cancelled. Nothing was added.");
      else showAlbumStatus(failReason(err) || "The album could not be added.", "error");
    } finally {
      albumState.busy = false;
      albumState.jobId = null;
      albumState.upload = null;
      syncAlbumControls();
    }
  }

  for (const kind of ["folder", "files"]) {
    const input = $(`#album-${kind}-input`);
    $(`#btn-album-${kind}`)?.addEventListener("click", () => input?.click());
    input?.addEventListener("change", () => {
      showAlbum(pickedFiles(input.files));
      input.value = "";
    });
  }
  const albumDrop = $("#album-drop");
  albumDrop?.addEventListener("dragover", (e) => {
    e.preventDefault();
    if (!albumState.busy) albumDrop.classList.add("is-dragover");
  });
  albumDrop?.addEventListener("dragleave", () => albumDrop.classList.remove("is-dragover"));
  albumDrop?.addEventListener("drop", async (e) => {
    e.preventDefault();
    albumDrop.classList.remove("is-dragover");
    if (albumState.busy) return;
    try {
      showAlbum(await droppedFiles(e.dataTransfer));
    } catch (err) {
      showAlbumStatus(failReason(err) || "The folder could not be read.", "error");
    }
  });
  $("#album-cover")?.addEventListener("error", (e) => e.target.classList.add("hidden"));
  $("#btn-album-add")?.addEventListener("click", addAlbum);
  $("#btn-album-cancel")?.addEventListener("click", async () => {
    if (!albumState.jobId) return albumState.upload?.abort();
    $("#btn-album-cancel").disabled = true;
    try { await fetch(`/api/jobs/${albumState.jobId}/cancel`, { method: "POST" }); } catch (_) {}
    $("#btn-album-cancel").disabled = false;
  });
  $("#btn-album-cover")?.addEventListener("click", async () => {
    try {
      const r = await fetch("/api/library");
      const items = r.ok ? (await r.json()).items || [] : [];
      const item = items.find((it) => it.id === albumState.coverId);
      if (!item) throw new Error("The cover is not in the Asset Library any more.");
      libState.items = items;
      bindLibraryAssetToTab("art2d", item, { switchToTab: true });
    } catch (err) {
      showAlbumStatus(failReason(err) || "The cover could not be opened.", "error");
    }
  });
  // Dropzone interactions
  const dz = $("#mixtape-dropzone");
  if (dz) {
    rebindFileInput();
    dz.addEventListener("click", (e) => {
      if (e.target && e.target.id === "mixtape-file-input") return;
      $("#mixtape-file-input")?.click();
    });
    dz.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        $("#mixtape-file-input")?.click();
      }
    });
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("is-dragover");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("is-dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("is-dragover");
      if (e.dataTransfer?.items?.length || e.dataTransfer?.files?.length) dropOnMixtape(e.dataTransfer);
    });
  }

  const treeInput = $("#tree-folder-input");
  $("#btn-tree-folder")?.addEventListener("click", () => treeInput?.click());
  $("#btn-tree-cancel")?.addEventListener("click", () => treeUpload.stop?.abort());
  treeInput?.addEventListener("change", () => {
    const picked = pickedFiles(treeInput.files);
    treeInput.value = "";
    if (picked.length) addMixtapeTree(picked);
  });
  const treeDrop = $("#tree-drop");
  treeDrop?.addEventListener("dragover", (e) => {
    e.preventDefault();
    if (!mixtapeState.uploading) treeDrop.classList.add("is-dragover");
  });
  treeDrop?.addEventListener("dragleave", () => treeDrop.classList.remove("is-dragover"));
  treeDrop?.addEventListener("drop", (e) => {
    e.preventDefault();
    treeDrop.classList.remove("is-dragover");
    dropOnMixtape(e.dataTransfer);
  });

  // Add from Asset Library handled via shared [data-pick-lib="all"][data-pick-tab="mixtape"] picker modal

  // Filter pills
  $$("#mixtape-filter-pills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      mixtapeState.filterFolder = btn.dataset.folder || "ALL";
      renderMixtapeUI();
    });
  });

  // Clear all staged files
  $("#btn-mixtape-clear")?.addEventListener("click", async () => {
    const ok = await confirmDialog({
      title: "Clear All Mixtape Files?",
      alertHtml: `Remove all <strong>${mixtapeState.files.length}</strong> staged file(s) from the Mixtape tray?`,
      details: "Asset Library items remain untouched in your library; uploaded Mixtape files will be removed from staging.",
      okText: "Clear Mixtape",
      danger: true,
    });
    if (!ok) return;
    const r = await fetch(`/api/mixtape/staging?preset=${encodeURIComponent(activePresetId())}`, { method: "DELETE" });
    if (r.ok) {
      applyMixtapePayload(await r.json());
      toast("Mixtape staging cleared.");
    }
  });

  // Quick toggle bars inside Hologram / Tilt / 2D Art / Zoetrope forms
  $$("[data-mixtape-quick-toggle]").forEach((chk) => {
    chk.addEventListener("change", (e) => {
      const bar = e.target.closest("[data-mixtape-bar]");
      if (bar) mixtapeGenEnabled[mixtapeBarKey(bar)] = e.target.checked;
      syncGeneratorMixtapeBars();
      redrawAllDiscPreviews(); // the pictures get smaller or bigger again
    });
  });
  $("#form-hologram")?.addEventListener("input", (e) => {
    if (e.target.closest?.('[name="copies"],[name="width"],[name="move_x"],[name="move_y"]')) {
      syncGeneratorMixtapeBars();
      redrawAllDiscPreviews();
    }
  });
  // Every form with a Mixtape bar: the DVD player option depends on that form's disc preset.
  $$("[data-mixtape-bar]").forEach((bar) => bar.closest("form")?.addEventListener("change", syncGeneratorMixtapeBars));
  $$("[data-open-mixtape]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab("mixtape"));
  });

  // Apply Mixtape to existing ISO
  $("#mixtape-target-iso")?.addEventListener("change", () => {
    // The diagram and the room left must be the picked disc's, not the preview preset's.
    const preset = $("#mixtape-target-iso").selectedOptions?.[0]?.dataset.preset;
    const sel = $("#mixtape-preset-select");
    if (preset && sel && Array.from(sel.options).some((o) => o.value === preset)) {
      sel.value = preset;
      loadMixtapeStaging(preset); // calls syncMixtapeApply
    } else syncMixtapeApply();
  });
  $("#btn-mixtape-apply-iso")?.addEventListener("click", async () => {
    const itemId = $("#mixtape-target-iso")?.value;
    if (!itemId) {
      toast("Pick an existing ISO first.", "error");
      return;
    }
    const inPlace = !!$("#mixtape-splice-inplace")?.checked;
    const info = mixtapeApplyInfo;
    const dlg = mixtapeApplyDialog(
      mixtapeTargetIsCd(), inPlace, mixtapeState.files.length + (mixtapeState.include_guide ? 1 : 0), mixtapeState.zone,
      mixtapeBandText(mixtapeBands(info)), info?.iso_bytes ? fmtBytes(info.iso_bytes) : "",
    );
    if (mixtapeState.dvd_player) dlg.details += " Audio and video are also converted for DVD players. That takes time, and you can cancel it.";
    const ok = await confirmDialog({ ...dlg, danger: false });
    if (!ok) return;

    const fd = new FormData();
    fd.append("in_place", inPlace ? "true" : "false");
    fd.append("volume_label", mixtapeState.volume_label);
    fd.append("zone", mixtapeState.zone);
    fd.append("outer_max_mb", mixtapeState.outer_max_mb);
    fd.append("inner_max_mb", mixtapeState.inner_max_mb);
    fd.append("include_guide", mixtapeState.include_guide ? "true" : "false");
    const r = await send(`/api/outputs/${encodeURIComponent(itemId)}/apply-mixtape`, { method: "POST", body: fd });
    if (!r.ok) {
      await showFailed(r, mixtapeTargetIsCd() ? "Could not rebuild the ISO." : "Could not add the files to the ISO.");
      return;
    }
    const job = await r.json();
    attachJob(job.id, job.title);
  });

  // Redraw radial canvas on theme or scheme switch / resize
  window.addEventListener("resize", () => {
    if ($("#tab-mixtape")?.classList.contains("active")) drawMixtapeDiscCanvas();
  });
  document.addEventListener("holoburn-theme", () => {
    if ($("#tab-mixtape")?.classList.contains("active")) drawMixtapeDiscCanvas();
  });

  // Initial load
  loadMixtapeStaging();
})();

// ── Dither / Threshold segmented control (Tilt + Zoetrope) ──
// The numeric input stays the single source of truth (empty = dither, as the server expects);
// the segmented control just makes the two modes explicit. The input is read-only (not disabled)
// in Dither mode so FormData still submits an empty `threshold` exactly as before.
(() => {
  const nativeValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
  document.querySelectorAll("[data-threshold-field]").forEach((field) => {
    const inp = field.querySelector('input[name="threshold"]');
    const btns = Array.from(field.querySelectorAll("[data-thr-mode]"));
    if (!inp || !btns.length) return;
    let lastThr = 0.5;
    const sync = () => {
      const dither = String(nativeValue.get.call(inp)).trim() === "";
      inp.readOnly = dither;
      if (!dither) lastThr = Number(nativeValue.get.call(inp));
      // Dither mode keeps the stored value empty (server contract) but still shows the last numeric value.
      inp.placeholder = Number.isFinite(lastThr) ? lastThr.toFixed(2) : "0.50";
      field.classList.toggle("is-dither", dither);
      btns.forEach((b) => {
        const on = (b.dataset.thrMode === "dither") === dither;
        b.classList.toggle("active", on);
        b.setAttribute("aria-checked", on ? "true" : "false");
      });
    };
    // Presets / project loads assign `.value` directly: keep the control in sync with them.
    Object.defineProperty(inp, "value", {
      configurable: true,
      get() { return nativeValue.get.call(this); },
      set(v) { nativeValue.set.call(this, v); sync(); },
    });
    const fire = () => {
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      inp.dispatchEvent(new Event("change", { bubbles: true }));
    };
    btns.forEach((b) => b.addEventListener("click", () => {
      const wantDither = b.dataset.thrMode === "dither";
      const isDither = String(inp.value).trim() === "";
      if (wantDither === isDither) return;
      inp.value = wantDither ? "" : String(lastThr);
      fire();
    }));
    // Clearing the field while in Threshold mode would silently become Dither: restore the default.
    inp.addEventListener("change", () => {
      if (!inp.readOnly && String(inp.value).trim() === "") { inp.value = "0.5"; fire(); }
    });
    inp.form?.addEventListener("reset", () => setTimeout(sync, 0));
    sync();
  });
})();

// ── What is chosen, for assistive tech ──
// The `active` class is the one truth: aria-pressed (aria-checked on a radio) follows it, whoever set it.
const CHOSEN_GROUPS = ".seg-control[data-seg-target], #mixtape-filter-pills, #holo-optics-cards, #tilt-shading-cards, #zoe-shading-cards, #lib-imp-stereo-layout-seg, #lib-imp-ai-kind-seg, .lib-crop-mode-seg";
function syncChosen(group) {
  group.querySelectorAll(".seg-btn, .lib-seg-btn, .pill-btn, .choice-card").forEach((b) => {
    b.setAttribute(b.getAttribute("role") === "radio" ? "aria-checked" : "aria-pressed", String(b.classList.contains("active")));
  });
}
(function initChosenState() {
  document.querySelectorAll(CHOSEN_GROUPS).forEach((g) => {
    new MutationObserver(() => syncChosen(g)).observe(g, { subtree: true, attributes: true, attributeFilter: ["class"] });
    syncChosen(g);
  });
})();

// ── Radio groups: one Tab stop, arrow keys move the choice ──
function enabledRadios(group) {
  return [...group.querySelectorAll('[role="radio"]')].filter((r) => !r.disabled && !r.hidden && r.style.display !== "none" && !r.classList.contains("hidden"));
}
function rovingRadios(group) {
  const on = enabledRadios(group);
  const stop = on.find((r) => r.getAttribute("aria-checked") === "true") || on[0];
  group.querySelectorAll('[role="radio"]').forEach((r) => { r.tabIndex = r === stop ? 0 : -1; });
}
(function initRadioGroups() {
  document.querySelectorAll('[role="radiogroup"]').forEach((g) => {
    new MutationObserver(() => rovingRadios(g)).observe(g, { subtree: true, childList: true, attributes: true, attributeFilter: ["aria-checked", "disabled", "class", "hidden", "style"] });
    rovingRadios(g);
  });
  document.addEventListener("keydown", (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[e.key];
    const radio = step && e.target.closest?.('[role="radio"]');
    const group = radio?.closest('[role="radiogroup"]');
    if (!group) return;
    const on = enabledRadios(group);
    const next = on[(on.indexOf(radio) + step + on.length) % on.length];
    if (!next) return;
    e.preventDefault();
    next.click();
    next.focus(); // after the click: a "Custom" card moves focus to its field
  });
})();

// ── A "?" button inside a label must not become part of the field's name ──
function nameFromCaption(label) {
  const help = label.querySelector(".help-btn");
  const field = label.querySelector('input:not([type="hidden"]):not([type="file"]), select, textarea');
  if (!help || !field || (field.hasAttribute("aria-label") && !field.dataset.captionName)) return;
  let name = captionOf(label);
  if (help.parentElement.classList.contains("label-row")) {
    const row = help.parentElement.cloneNode(true);
    row.querySelectorAll(".help-btn").forEach((b) => b.remove());
    name = row.textContent.replace(/\s+/g, " ").trim();
  }
  if (!name) return;
  field.dataset.captionName = "1";
  field.setAttribute("aria-label", name);
}
(function initCaptionNames() {
  document.querySelectorAll("label").forEach((label) => {
    if (!label.querySelector(".help-btn")) return;
    nameFromCaption(label);
    const row = label.querySelector(".label-row"); // some captions change with the disc kind
    if (row) new MutationObserver(() => nameFromCaption(label)).observe(row, { subtree: true, childList: true, characterData: true });
  });
})();

// ── Custom Number Steppers (replaces native browser spin controls) ──
let numFieldSeq = 0;

// The text that names a field inside its <label> (before the field is dressed up).
function captionOf(label) {
  const own = (n) => [...(n?.childNodes || [])].filter((c) => c.nodeType === 3).map((c) => c.textContent).join(" ").replace(/\s+/g, " ").trim();
  return own(label) || own(label?.querySelector("span"));
}

function initCustomNumberInputs(root = document) {
  const inputs = Array.from(root.querySelectorAll('input[type="number"]'));
  inputs.forEach((inp) => {
    if (
      inp.dataset.stepperBound === "1" ||
      inp.hasAttribute("data-no-stepper") ||
      inp.closest(".num-stepper") ||
      inp.closest(".lib-deg-input-wrap")
    ) {
      return;
    }
    inp.dataset.stepperBound = "1";

    const wrap = document.createElement("div");
    wrap.className = "num-stepper";
    if (inp.disabled) wrap.classList.add("is-disabled");

    const decBtn = document.createElement("button");
    decBtn.type = "button";
    decBtn.className = "num-step-btn";
    decBtn.dataset.step = "-1";
    decBtn.tabIndex = -1;
    decBtn.setAttribute("aria-label", "Decrease value");
    decBtn.textContent = "−";

    const incBtn = document.createElement("button");
    incBtn.type = "button";
    incBtn.className = "num-step-btn";
    incBtn.dataset.step = "1";
    incBtn.tabIndex = -1;
    incBtn.setAttribute("aria-label", "Increase value");
    incBtn.textContent = "+";

    inp.parentNode.insertBefore(wrap, inp);
    wrap.appendChild(decBtn);
    wrap.appendChild(inp);
    wrap.appendChild(incBtn);

    // A <label> belongs to its first control, which is now the minus button: point it at the field.
    const label = inp.closest("label");
    if (label && !label.htmlFor && label.querySelectorAll('input:not([type="hidden"]), select, textarea').length === 1) {
      if (!inp.id) inp.id = `num-field-${++numFieldSeq}`;
      label.htmlFor = inp.id;
    }

    const getStep = () => {
      const raw = inp.getAttribute("step");
      if (!raw || raw === "any") return 1;
      const s = parseFloat(raw);
      return Number.isFinite(s) && s > 0 ? s : 1;
    };

    const getDecimals = (step) => {
      const s = String(step);
      const idx = s.indexOf(".");
      return idx === -1 ? 0 : s.length - idx - 1;
    };

    const applyStep = (dir) => {
      if (inp.disabled || inp.readOnly) return;
      const step = getStep();
      const min = inp.min !== "" && Number.isFinite(parseFloat(inp.min)) ? parseFloat(inp.min) : -Infinity;
      const max = inp.max !== "" && Number.isFinite(parseFloat(inp.max)) ? parseFloat(inp.max) : Infinity;
      const cur = parseFloat(inp.value);
      const base = Number.isFinite(cur) ? cur : (Number.isFinite(min) ? min : 0);
      let next = base + dir * step;
      if (next < min) next = min;
      if (next > max) next = max;
      const dec = Math.min(4, Math.max(getDecimals(step), getDecimals(base)));
      next = dec > 0 ? Number(next.toFixed(dec)) : Math.round(next);
      inp.value = String(next);
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      inp.dispatchEvent(new Event("change", { bubbles: true }));
    };

    const bindHold = (btn, dir) => {
      let delayTimer = null;
      let repeatTimer = null;
      const stop = () => {
        if (delayTimer) { clearTimeout(delayTimer); delayTimer = null; }
        if (repeatTimer) { clearInterval(repeatTimer); repeatTimer = null; }
      };
      btn.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        applyStep(dir);
        stop();
        delayTimer = setTimeout(() => {
          repeatTimer = setInterval(() => applyStep(dir), 75);
        }, 380);
      });
      ["pointerup", "pointerleave", "pointercancel", "blur"].forEach((ev) => {
        btn.addEventListener(ev, stop);
      });
      btn.addEventListener("click", (e) => {
        // Handled on pointerdown; support keyboard activation if ever focused
        if (e.detail === 0) applyStep(dir);
      });
    };

    bindHold(decBtn, -1);
    bindHold(incBtn, 1);
  });
}

// ── Init ──
(async function init() {
  initCustomNumberInputs();
  bindSettingsControls();
  // Presets must not wait for the drive probe, and one failed request must not stop the rest of the start-up.
  loadDriveInfo();
  await Promise.allSettled([loadSettings(), loadSamples(), loadBatch(), loadCalStatus()]);
  await loadPresets().catch(() => setTimeout(loadPresets, 3000));
  applySettings(appSettings, { applyToGenerators: true, applyConsole: true });
  refreshAiStatus();
  refreshLrReminder();
  if ($("#tab-library")?.classList.contains("active")) {
    loadLibrary();
  }
  initHoloPreview();
  initTiltPreview();
  initArt2dAndZoetrope();
  openStartTab();
  const jobs = await refreshJobHistory();
  if (jobs && jobs.length) {
    // What still runs comes first, a burn or another drive job before the rest; else the newest job.
    const live = jobs.filter((j) => !jobOver(j));
    const job = live.find((j) => j.uses_drive && j.status === "running") || live.find((j) => j.status === "running") || live[0] || jobs[0];
    attachJob(job.id, job.title, true);
  }
})();

// ── Shared file-drop control + token tag input ──
const _inputValueDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
const _inputDisabledDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "disabled");

function enhanceFileInput(input) {
  if (input.dataset.dropEnhanced || input.hidden || input.classList.contains("hidden") || input.dataset.noDrop !== undefined) return;
  input.dataset.dropEnhanced = "1";
  const multiple = input.multiple;
  const caption = captionOf(input.closest("label"));
  const prompt = multiple ? "Drop files here or browse" : "Drop a file here or browse";
  const drop = document.createElement("div");
  drop.className = "file-drop";
  drop.tabIndex = 0;
  drop.setAttribute("role", "button");
  drop.innerHTML = `<svg class="ico ico-sm"><use href="#i-upload"/></svg><span class="file-drop-text">${multiple ? "Drop files or browse" : "Drop file or browse"}</span><span class="file-drop-name"></span>`;
  input.parentNode.insertBefore(drop, input);
  drop.appendChild(input);
  input.classList.add("file-drop-input");
  input.tabIndex = -1;
  const nameEl = drop.querySelector(".file-drop-name");
  const update = () => {
    const files = input.files ? Array.from(input.files) : [];
    drop.classList.toggle("has-files", files.length > 0);
    nameEl.textContent = files.length === 0 ? "" : files.length === 1 ? files[0].name : `${files.length} files`;
    nameEl.title = files.map((f) => f.name).join("\n");
    const state = nameEl.textContent || prompt; // the name read out: which field, then what it holds
    drop.setAttribute("aria-label", caption ? `${caption}: ${state}` : state);
  };
  Object.defineProperty(input, "value", {
    configurable: true,
    get() { return _inputValueDesc.get.call(this); },
    set(v) { _inputValueDesc.set.call(this, v); update(); },
  });
  input.addEventListener("change", update);
  input.form?.addEventListener("reset", () => setTimeout(update, 0));
  drop.addEventListener("click", (e) => {
    if (e.target === input || drop.closest("label")) return; // label forwards the click itself
    input.click();
  });
  drop.addEventListener("keydown", (e) => {
    if (e.target !== drop || (e.key !== "Enter" && e.key !== " ")) return;
    e.preventDefault();
    input.click();
  });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault();
    drop.classList.add("is-dragover");
  }));
  drop.addEventListener("dragleave", () => drop.classList.remove("is-dragover"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("is-dragover");
    const dropped = e.dataTransfer?.files;
    if (!dropped || !dropped.length) return;
    const dt = new DataTransfer();
    (multiple ? Array.from(dropped) : [dropped[0]]).forEach((f) => dt.items.add(f));
    input.files = dt.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  update();
}

function enhanceFileInputs(root = document) {
  root.querySelectorAll('input[type="file"]:not([data-drop-enhanced])').forEach(enhanceFileInput);
}

function enhanceTagInput(input) {
  if (input.dataset.tagEnhanced) return;
  input.dataset.tagEnhanced = "1";
  let tags = [];
  const wrap = document.createElement("div");
  wrap.className = "tag-input";
  const field = document.createElement("input");
  field.type = "text";
  field.className = "tag-input-field";
  field.placeholder = input.placeholder || "";
  field.autocomplete = "off";
  const label = input.closest("label");
  if (label) {
    field.setAttribute("aria-label", captionOf(label) || "Tags");
    // A click on the label goes to its first control: here the first chip's remove button. Send it to the text field.
    label.addEventListener("click", (e) => {
      if (e.target.closest("button, input")) return;
      e.preventDefault();
      field.focus();
    });
  }
  input.parentNode.insertBefore(wrap, input);
  wrap.appendChild(input);
  wrap.appendChild(field);
  input.type = "hidden";
  input.tabIndex = -1;
  const parse = (str) => String(str || "").split(",").map((s) => s.trim()).filter(Boolean);
  const render = () => {
    wrap.querySelectorAll(".tag-chip").forEach((c) => c.remove());
    tags.forEach((t, i) => {
      const chip = document.createElement("span");
      chip.className = "tag-chip";
      chip.title = "Double-click to remove";
      chip.append(document.createTextNode(t));
      const x = document.createElement("button");
      x.type = "button";
      x.className = "tag-chip-x";
      x.tabIndex = -1;
      x.setAttribute("aria-label", `Remove tag ${t}`);
      x.textContent = "×";
      x.addEventListener("click", (e) => { e.stopPropagation(); removeAt(i); });
      chip.appendChild(x);
      chip.addEventListener("dblclick", () => removeAt(i));
      wrap.insertBefore(chip, field);
    });
    field.placeholder = tags.length ? "" : (input.placeholder || "");
    _inputValueDesc.set.call(input, tags.join(", "));
  };
  const emit = () => input.dispatchEvent(new Event("input", { bubbles: true }));
  const setTags = (list) => {
    const seen = new Set();
    tags = list.filter((t) => { const k = t.toLowerCase(); if (seen.has(k)) return false; seen.add(k); return true; });
    render();
  };
  const removeAt = (i) => { tags.splice(i, 1); render(); emit(); };
  const commit = () => {
    const add = parse(field.value);
    field.value = "";
    if (!add.length) return;
    setTags([...tags, ...add]);
    emit();
  };
  Object.defineProperty(input, "value", {
    configurable: true,
    get() { return _inputValueDesc.get.call(this); },
    set(v) { setTags(parse(v)); },
  });
  Object.defineProperty(input, "disabled", {
    configurable: true,
    get() { return _inputDisabledDesc.get.call(this); },
    set(v) { _inputDisabledDesc.set.call(this, v); field.disabled = !!v; wrap.classList.toggle("is-disabled", !!v); },
  });
  field.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") { e.preventDefault(); commit(); }
    else if (e.key === "Backspace" && !field.value && tags.length) { removeAt(tags.length - 1); }
  });
  field.addEventListener("input", () => { if (field.value.includes(",")) commit(); });
  field.addEventListener("paste", (e) => {
    const text = e.clipboardData?.getData("text") || "";
    if (!text.includes(",") && !text.includes("\n")) return;
    e.preventDefault();
    field.value = text.replace(/\n/g, ",");
    commit();
  });
  field.addEventListener("blur", commit);
  wrap.addEventListener("click", (e) => { if (e.target === wrap) field.focus(); });
  input.form?.addEventListener("reset", () => setTimeout(() => setTags(parse(_inputValueDesc.get.call(input))), 0));
  setTags(parse(input.value));
}

function enhanceTagInputs(root = document) {
  root.querySelectorAll("input[data-tag-input]:not([data-tag-enhanced])").forEach(enhanceTagInput);
}

function enhanceFormControls() {
  enhanceFileInputs();
  enhanceTagInputs();
}
enhanceFormControls();
new MutationObserver(() => enhanceFormControls()).observe(document.body, { childList: true, subtree: true });
// =========================================================================
// Generic option picker modal (ISOs, shaders) — same look/behaviour as the Asset Library picker.
// A hidden native <select> stays the source of truth (value + change events); a
// `button.picker-btn[data-picker][data-for]` displays the current choice and opens the modal.
// =========================================================================
const optPickerState = { cfg: null, select: null, items: [], query: "" };

function _pickerFmtDate(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });
}

const OPT_PICKERS = {
  iso: {
    title: "Pick an ISO",
    badge: "ISOs",
    icon: "i-disc",
    searchPlaceholder: "Search ISOs…",
    placeholder: "Pick an existing ISO…",
    emptyName: "No ISO selected",
    emptyMeta: "Pick a generated ISO from ISOs & Burn",
    emptyHtml: `No ISOs yet. Generate one on a Create tab first.`,
    async load() {
      const res = await fetch("/api/outputs");
      if (!res.ok) throw new Error("Failed to load ISOs");
      const data = await res.json();
      return (data.items || [])
        .filter((it) => it.iso_name && !isCalibrationIso(it))
        .map((it) => ({
          id: it.id,
          name: it.name,
          tag: it.audio_cd ? "Audio CD" : it.mixtape ? "Hybrid" : "",
          lines: [
            it.preset ? presetDisplayName(presetsById.get(it.preset) || { id: it.preset, name: it.preset }) : "No preset",
            [fmtBytes(it.size_bytes), _pickerFmtDate(it.mtime)].filter(Boolean).join(" • "),
          ],
          thumb: thumbUrl((it.previews || [])[0] || ""),
        }));
    },
  },
  shader: {
    title: "Pick a Shader",
    badge: "Shaders",
    icon: "i-palette",
    searchPlaceholder: "Search shaders…",
    placeholder: "Select shader…",
    emptyName: "No shader selected",
    emptyMeta: "",
    actionLabel: "Manage shaders",
    actionTitle: "Browse, edit and create custom shader presets",
    emptyHtml: "No shaders found.",
    load(sel) {
      return [...sel.options].map((o) => {
        const grp = (o.parentElement?.label || "").toLowerCase();
        const entry = getShaderEntry(o.value);
        const known = entry && entry.id === o.value;
        return {
          id: o.value,
          name: o.textContent,
          tag: grp.startsWith("built") ? "built-in" : grp.startsWith("from") ? "model" : "custom",
          lines: [known ? entry.description || "" : "Shader embedded in the model"],
          shaderParams: known ? { ...DEFAULT_SHADER_PARAMS, ...(entry.params || {}) } : { ...DEFAULT_SHADER_PARAMS },
        };
      });
    },
    onAction(sel) {
      openShaderLibraryModal(sel.id === "holo-shader-mode" ? "hologram" : "library");
    },
  },
};

// Slot card (.lib-slot.picker-slot[data-picker][data-for]) mirroring a hidden native <select>.
function syncPickerButton(slot) {
  const sel = $(`#${slot.dataset.for}`);
  if (!sel) return;
  const cfg = OPT_PICKERS[slot.dataset.picker] || {};
  const o = sel.selectedOptions && sel.selectedOptions[0];
  const has = Boolean(o && o.value);
  let name = "";
  let meta = "";
  let thumb = "";
  if (has) {
    name = (o.dataset.name || o.textContent || "").trim();
    if (slot.dataset.picker === "shader") {
      const entry = getShaderEntry(o.value);
      const grp = (o.parentElement?.label || "").toLowerCase();
      meta = (entry && entry.id === o.value && entry.description) ||
        (grp.startsWith("built") ? "Built-in shader" : grp.startsWith("from") ? "Shader embedded in the model" : "Custom shader");
    } else {
      meta = o.dataset.meta || "";
      thumb = o.dataset.thumb || "";
    }
  } else {
    name = cfg.emptyName || "Nothing selected";
    meta = cfg.emptyMeta || "";
  }
  slot.classList.toggle("has-item", has);
  const nameEl = slot.querySelector(".lib-slot-name");
  const metaEl = slot.querySelector(".lib-slot-meta");
  if (nameEl) { nameEl.textContent = name; nameEl.title = name; }
  if (metaEl) { metaEl.textContent = meta; metaEl.title = meta; metaEl.classList.toggle("hidden", !meta); }
  const th = slot.querySelector(".lib-slot-thumb");
  if (th) {
    const img = th.querySelector("img");
    if (thumb) {
      if (img) img.src = thumb;
      else th.innerHTML = `<img src="${escapeHtml(thumb)}" alt="" loading="lazy" decoding="async" />`;
    } else if (img) {
      th.innerHTML = `<svg class="ico ico-sm"><use href="#${cfg.icon || "i-library"}"/></svg>`;
    }
  }
  const btn = slot.querySelector(".picker-slot-btn");
  if (btn) btn.textContent = has ? "Change" : "Pick";
}

function initPickerButtons() {
  const valueDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
  $$(".picker-slot[data-picker][data-for]").forEach((slot) => {
    const sel = $(`#${slot.dataset.for}`);
    if (!sel || sel.dataset.pickerBound) return;
    sel.dataset.pickerBound = "1";
    const sync = () => syncPickerButton(slot);
    // Programmatic `.value = x` does not fire events: keep the slot in step.
    Object.defineProperty(sel, "value", {
      configurable: true,
      get() { return valueDesc.get.call(this); },
      set(v) { valueDesc.set.call(this, v); sync(); },
    });
    sel.addEventListener("change", sync);
    new MutationObserver(sync).observe(sel, { childList: true, subtree: true });
    slot.addEventListener("click", (e) => {
      // The slot may sit inside a <label>: stop it re-dispatching a second click on the button.
      if (!e.target.closest("button")) e.preventDefault();
      openOptionPicker(slot.dataset.picker, sel);
    });
    sync();
  });
}

function closeOptionPicker() {
  $("#opt-picker-modal")?.classList.add("hidden");
  optPickerState.cfg = null;
}

function _renderOptionPickerGrid() {
  const grid = $("#opt-picker-grid");
  const cfg = optPickerState.cfg;
  if (!grid || !cfg) return;
  const q = optPickerState.query.trim().toLowerCase();
  const items = optPickerState.items.filter(
    (it) => !q || `${it.name} ${it.tag} ${(it.lines || []).join(" ")}`.toLowerCase().includes(q)
  );
  if (!items.length) {
    grid.innerHTML = q ? pickerNoMatchHtml(optPickerState.query.trim())
      : `<div class="muted" style="grid-column:1/-1;padding:18px 4px">${cfg.emptyHtml}</div>`;
    return;
  }
  const cur = optPickerState.select?.value || "";
  grid.innerHTML = items.map((it) => {
    const thumb = it.shaderParams
      ? `<canvas class="picker-shader-canvas" width="168" height="168" data-shader-id="${escapeHtml(it.id)}"></canvas>`
      : it.thumb
        ? `<img src="${escapeHtml(it.thumb)}" alt="" loading="lazy" decoding="async" />`
        : `<svg class="ico picker-thumb-ico"><use href="#${cfg.icon || "i-disc"}"/></svg>`;
    return `
      <div class="lib-card${it.id === cur ? " active" : ""}"${it.id === cur ? ' aria-current="true"' : ""} data-picker-id="${escapeHtml(it.id)}" role="button" tabindex="0">
        <div class="lib-card-thumb">
          ${thumb}
          ${it.tag ? `<span class="lib-card-fmt">${escapeHtml(it.tag)}</span>` : ""}
        </div>
        <div class="lib-card-body">
          <div class="lib-card-title" title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</div>
          ${(it.lines || []).filter(Boolean).map((l) => `<div class="lib-card-sub" title="${escapeHtml(l)}">${escapeHtml(l)}</div>`).join("")}
        </div>
      </div>`;
  }).join("");
  grid.querySelectorAll("canvas[data-shader-id]").forEach((cv) => {
    const it = items.find((x) => x.id === cv.dataset.shaderId);
    const ctx = cv.getContext("2d");
    if (!it || !ctx) return;
    try {
      renderMeshToCtx(ctx, _getShaderPreviewFallbackMesh(), 24, 14, 1, cv.width / 2, cv.height / 2, cv.width * 0.45, 0,
        { fullCanvas: true, studioMode: true, shader_params: it.shaderParams });
    } catch (_) { /* preview is cosmetic */ }
  });
}

async function openOptionPicker(kind, sel) {
  const cfg = OPT_PICKERS[kind];
  const modal = $("#opt-picker-modal");
  if (!cfg || !modal || !sel) return;
  optPickerState.cfg = cfg;
  optPickerState.select = sel;
  optPickerState.items = [];
  optPickerState.query = "";
  $("#opt-picker-title-text").textContent = cfg.title;
  $("#opt-picker-badge").textContent = cfg.badge;
  const search = $("#opt-picker-search");
  search.value = "";
  search.placeholder = cfg.searchPlaceholder || "Search…";
  const act = $("#btn-opt-picker-action");
  act.classList.toggle("hidden", !cfg.actionLabel);
  if (cfg.actionLabel) {
    act.innerHTML = `${escapeHtml(cfg.actionLabel)} ${GO_ICON}`;
    act.title = cfg.actionTitle || "";
  }
  const grid = $("#opt-picker-grid");
  grid.innerHTML = `<div class="muted" style="grid-column:1/-1;padding:18px 4px">Loading…</div>`;
  modal.classList.remove("hidden");
  setTimeout(() => search.focus(), 40);
  try {
    const items = await cfg.load(sel);
    if (optPickerState.cfg !== cfg) return;
    optPickerState.items = items;
    _renderOptionPickerGrid();
  } catch (e) {
    grid.innerHTML = `<div class="muted" style="grid-column:1/-1;padding:18px 4px">${escapeHtml(failReason(e) || "Failed to load")}</div>`;
  }
}

(function bindOptionPicker() {
  $("#btn-opt-picker-close")?.addEventListener("click", closeOptionPicker);
  $("#opt-picker-modal")?.addEventListener("click", (e) => {
    if (e.target === e.currentTarget) closeOptionPicker();
  });
  $("#opt-picker-search")?.addEventListener("input", (e) => {
    optPickerState.query = e.target.value || "";
    _renderOptionPickerGrid();
  });
  $("#btn-opt-picker-action")?.addEventListener("click", () => {
    const { cfg, select } = optPickerState;
    closeOptionPicker();
    cfg?.onAction?.(select);
  });
  const pick = (card) => {
    const sel = optPickerState.select;
    const id = card.dataset.pickerId;
    closeOptionPicker();
    if (!sel) return;
    sel.value = id;
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  };
  $("#opt-picker-grid")?.addEventListener("click", (e) => {
    if (e.target.closest("[data-clear-search]")) {
      const search = $("#opt-picker-search");
      search.value = optPickerState.query = "";
      search.focus();
      return _renderOptionPickerGrid();
    }
    const card = e.target.closest(".lib-card[data-picker-id]");
    if (card) pick(card);
  });
  $("#opt-picker-grid")?.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const card = e.target.closest(".lib-card[data-picker-id]");
    if (!card) return;
    e.preventDefault();
    pick(card);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeOptionPicker();
  });
  initPickerButtons();
})();

// Sticky offset for generator preview cards: tracks the narrow-window top bar (0 when the side rail shows).
(() => {
  const hdr = document.querySelector(".site-header");
  if (!hdr) return;
  const set = () => document.documentElement.style.setProperty("--hdr-h", `${Math.ceil(hdr.getBoundingClientRect().height)}px`);
  set();
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(set).observe(hdr);
  window.addEventListener("resize", set);
})();

// ── Shared masonry helper (round 4, UI spec §5) ──
// masonry(container, { minCol, maxCols, gap, fixedCols }) (fixedCols keeps the column count even with few children) packs children shortest-column-first in DOM order.
// Children are absolutely positioned, so the DOM is never reordered or wrapped: code that
// queries or rebuilds the children (innerHTML) keeps working. Re-layouts on container resize,
// child add/remove (MutationObserver) and child resize (ResizeObserver), coalesced per frame.
function masonry(container, opts = {}) {
  if (!container) return null;
  if (container._masonry) {
    Object.assign(container._masonry.opts, opts);
    container._masonry.refresh();
    return container._masonry;
  }
  const state = { opts: Object.assign({ minCol: 320, maxCols: 99, gap: null }, opts) };
  let raf = 0;
  let sig = "";
  const watched = new Set();
  const childRO = new ResizeObserver(() => schedule());
  const layout = () => {
    raf = 0;
    if (!container.isConnected) { state.destroy(); return; }
    const W = container.clientWidth;
    if (!W) return; // hidden tab: the container ResizeObserver re-runs us once it is shown
    const cs = getComputedStyle(container);
    const gap = state.opts.gap ?? (parseFloat(cs.columnGap) || 12);
    const all = Array.from(container.children);
    const kids = all.filter((c) => getComputedStyle(c).display !== "none");
    all.forEach((c) => { if (!watched.has(c)) { watched.add(c); childRO.observe(c); } });
    watched.forEach((c) => { if (c.parentNode !== container) { childRO.unobserve(c); watched.delete(c); } });
    const n = Math.max(1, Math.min(state.opts.maxCols, state.opts.fixedCols ? Infinity : (kids.length || 1), Math.floor((W + gap) / (state.opts.minCol + gap))));
    let colW = (W - gap * (n - 1)) / n;
    if (state.opts.maxColW) colW = Math.min(colW, state.opts.maxColW); // few cards: keep a sane card width instead of stretching
    container.classList.add("masonry-ready");
    kids.forEach((c) => { c.style.width = `${colW}px`; });
    const heights = kids.map((c) => c.offsetHeight);
    const colH = new Array(n).fill(0);
    const pos = kids.map((c, i) => {
      let k = 0;
      for (let j = 1; j < n; j++) if (colH[j] < colH[k] - 0.5) k = j;
      const p = { left: k * (colW + gap), top: colH[k] };
      colH[k] += heights[i] + gap;
      return p;
    });
    const H = Math.max(0, Math.max(...colH) - gap);
    const next = `${n}|${colW.toFixed(1)}|${H.toFixed(1)}|${pos.map((p) => `${p.left.toFixed(1)},${p.top.toFixed(1)}`).join(";")}`;
    if (next === sig) return;
    sig = next;
    kids.forEach((c, i) => { c.style.left = `${pos[i].left}px`; c.style.top = `${pos[i].top}px`; });
    container.style.height = `${H}px`;
  };
  function schedule() { if (!raf) raf = requestAnimationFrame(layout); }
  const containerRO = new ResizeObserver(schedule);
  const mo = new MutationObserver(schedule);
  containerRO.observe(container);
  mo.observe(container, { childList: true });
  container.classList.add("masonry");
  state.refresh = schedule;
  state.destroy = () => {
    containerRO.disconnect(); childRO.disconnect(); mo.disconnect();
    if (raf) cancelAnimationFrame(raf);
    delete container._masonry;
  };
  container._masonry = state;
  schedule();
  return state;
}
window.masonry = masonry;

$$(".settings-masonry").forEach((m) => masonry(m, { minCol: 440, maxCols: 2 }));

// ── Settings sub-sections (tabs) ──
// Sections: defaults | appearance | library | assistants | data | security. The last open one is remembered.
const SETTINGS_SECTIONS = ["defaults", "appearance", "library", "assistants", "data", "security"];
function setSettingsSection(id, { focus = false } = {}) {
  if (!SETTINGS_SECTIONS.includes(id)) id = "defaults";
  const work = $("#settings-work");
  if (work && $(`#settings-pane-${id}`)?.hidden) work.scrollTop = 0;
  $$("#settings-subnav .settings-subtab").forEach((t) => {
    const on = t.dataset.settingsSection === id;
    t.setAttribute("aria-selected", on ? "true" : "false");
    t.tabIndex = on ? 0 : -1;
    t.classList.toggle("active", on);
    if (on && focus) t.focus();
  });
  $$("#tab-settings .settings-pane").forEach((p) => { p.hidden = p.id !== `settings-pane-${id}`; });
  try { localStorage.setItem("hd.settings.section", id); } catch (_) { /* storage blocked */ }
  $$(`#settings-pane-${id} .settings-masonry`).forEach((m) => window.masonry?.(m));
  if (id === "assistants") window.loadAssistantKeys?.();
}
// openSettings(target): switch to the Settings tab, open the subsection holding `target` (a section key
// such as "library", or the id of any element inside Settings such as "settings-ai-byok-card"), then
// scroll to and briefly highlight that element. No argument: open the tab on the remembered subsection.
function openSettings(target) {
  let section = null;
  let el = null;
  if (target && SETTINGS_SECTIONS.includes(target)) section = target;
  else if (target) {
    el = document.getElementById(target);
    section = el?.closest(".settings-pane")?.id.replace("settings-pane-", "") || null;
  }
  switchTab("settings");
  if (section) setSettingsSection(section);
  if (!el) { window.scrollTo({ top: 0, behavior: scrollBehavior() }); return; }
  requestAnimationFrame(() => requestAnimationFrame(() => {
    focusHeading(el.querySelector("h2, h3") || el);
    el.scrollIntoView({ behavior: scrollBehavior(), block: "start" });
    el.classList.remove("settings-flash");
    void el.offsetWidth;
    el.classList.add("settings-flash");
    setTimeout(() => el.classList.remove("settings-flash"), 1800);
  }));
}
window.openSettings = openSettings;
(() => {
  const nav = $("#settings-subnav");
  if (!nav) return;
  let saved = "defaults";
  try { saved = localStorage.getItem("hd.settings.section") || "defaults"; } catch (_) { /* storage blocked */ }
  setSettingsSection(saved);
  nav.addEventListener("click", (e) => {
    const t = e.target.closest(".settings-subtab");
    if (t) setSettingsSection(t.dataset.settingsSection);
  });
  nav.addEventListener("keydown", (e) => {
    const tabs = $$("#settings-subnav .settings-subtab");
    const i = tabs.findIndex((t) => t.getAttribute("aria-selected") === "true");
    let n = -1;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") n = (i + 1) % tabs.length;
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") n = (i - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") n = 0;
    else if (e.key === "End") n = tabs.length - 1;
    if (n < 0) return;
    e.preventDefault();
    setSettingsSection(tabs[n].dataset.settingsSection, { focus: true });
  });
})();
(() => {
  const root = $("#help-guide-grid");
  if (!root) return;
  const apply = () => root.querySelectorAll(".help-guide-grid").forEach((g) => masonry(g, { minCol: 340, maxCols: 3, fixedCols: true }));
  new MutationObserver(apply).observe(root, { childList: true });
  apply();
})();


// =========================================================================
// round4 worker A: collapsible setup panels (<details class="setup-panel">)
// =========================================================================
const SETUP_PANEL_LS = "holoburn.setupPanel.";
function _setSetupPanelOpen(key, open) {
  const d = document.querySelector(`details.setup-panel[data-setup-key="${key}"]`);
  if (d) d.open = Boolean(open);
}
(function initSetupPanels() {
  const panels = () => [...document.querySelectorAll("details.setup-panel[data-setup-key]")];
  panels().forEach((d) => {
    let saved = null;
    try { saved = localStorage.getItem(SETUP_PANEL_LS + d.dataset.setupKey); } catch (_) { /* private mode */ }
    d.open = saved === "1";
    d.addEventListener("toggle", () => {
      try { localStorage.setItem(SETUP_PANEL_LS + d.dataset.setupKey, d.open ? "1" : "0"); } catch (_) { /* ignore */ }
    });
  });
  document.querySelectorAll("[data-setup-all]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const open = btn.dataset.setupAll === "expand";
      const scope = btn.closest(".lib-inspector-body") || document;
      scope.querySelectorAll("details.setup-panel[data-setup-key]").forEach((d) => { d.open = open; });
    });
  });
})();

// Referenced by the shader preview/library code but never assigned: declare it so lookups do not throw.

// =========================================================================
// M4.3 Assistants: Settings -> Assistants card, New key modal, Activity modal
// (docs/specs/assistants.md section 8). Self-contained; secrets are never kept
// beyond the New key modal (input values are cleared on close).
// =========================================================================
(function initAssistants() {
  const list = $("#ak-list");
  if (!list) return;

  const relTime = (sec) => {
    const d = Date.now() / 1000 - sec;
    if (d < 45) return "just now";
    if (d < 3600) return `${Math.max(1, Math.round(d / 60))} min ago`;
    if (d < 86400) { const h = Math.round(d / 3600); return `${h} hour${h === 1 ? "" : "s"} ago`; }
    if (d < 86400 * 30) { const n = Math.round(d / 86400); return `${n} day${n === 1 ? "" : "s"} ago`; }
    return new Date(sec * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  };
  const shortDate = (sec) => new Date(sec * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  const fullTime = (sec) => new Date(sec * 1000).toLocaleString();
  const typeLabel = (t) => (t === "rest" ? "Script (REST)" : "Assistant (MCP)");

  async function akFetch(url, opts = {}) {
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch (_) { /* no body */ }
    if (!res.ok) {
      const d = data && data.detail;
      throw new Error((d && (typeof d === "string" ? d : JSON.stringify(d))) || `Request failed (${res.status})`);
    }
    return data;
  }

  // ── Keys list ──
  let keys = [];
  function rowHtml(k) {
    const used = k.last_used_at ? `Used ${relTime(k.last_used_at)}` : "Never used";
    const sub = `${used} · made ${shortDate(k.created_at)}`;
    const readOnly = k.scope === "read";
    const chip = `<span class="badge">${escapeHtml(typeLabel(k.type))}</span>`
      + (readOnly ? `<span class="badge ak-readonly">Read Only</span>` : "");
    const where = k.where ? `<span class="muted ak-where">${escapeHtml(k.where)}</span>` : "";
    const id = escapeHtml(k.id);
    if (k.revoked) {
      return `<div class="ak-row is-revoked" data-id="${id}">
        <div class="ak-main"><div class="ak-title"><strong>${escapeHtml(k.name)}</strong>${where}</div>
        <div class="muted ak-sub">${escapeHtml(sub)} · <code>${escapeHtml(k.display)}</code></div></div>
        <div class="ak-side">${chip}<span class="badge">Revoked</span>
        <button type="button" class="btn danger small" data-ak-act="delete">Delete</button></div></div>`;
    }
    return `<div class="ak-row" data-id="${id}">
      <div class="ak-main"><div class="ak-title"><strong>${escapeHtml(k.name)}</strong>${where}</div>
      <div class="muted ak-sub" title="${k.last_used_at ? escapeHtml(fullTime(k.last_used_at)) : ""}">${escapeHtml(sub)} · <code>${escapeHtml(k.display)}</code></div></div>
      <div class="ak-side">${chip}
      <select class="ak-scope" data-ak-scope aria-label="Access for ${escapeHtml(k.name)}">
        <option value="full"${readOnly ? "" : " selected"}>Full Access</option>
        <option value="read"${readOnly ? " selected" : ""}>Read Only</option></select>
      <button type="button" class="btn secondary small" data-ak-act="revoke">Revoke</button></div></div>`;
  }
  window.loadAssistantKeys = loadKeys;
  async function loadKeys() {
    try {
      const data = await akFetch("/api/assistants");
      keys = data.keys || [];
      const ordered = [...keys.filter((k) => !k.revoked), ...keys.filter((k) => k.revoked)];
      list.innerHTML = ordered.length
        ? ordered.map(rowHtml).join("")
        : `<p class="hint ak-empty">No keys yet. Create one to connect Claude Code or a script.</p>`;
    } catch (e) {
      list.innerHTML = `<p class="hint">Could not load keys: ${escapeHtml(failReason(e))}</p>`;
    }
    $$(".settings-masonry").forEach((m) => window.masonry?.(m));
  }

  list.addEventListener("change", async (e) => {
    const sel = e.target.closest("select[data-ak-scope]");
    if (!sel) return;
    const k = keys.find((x) => x.id === sel.closest(".ak-row")?.dataset.id);
    if (!k) return;
    const scope = sel.value;
    if (scope === "full") {
      const ok = await confirmDialog({
        title: "Give Full Access?",
        alertHtml: "Let this key change things in HoloBurn? Real burns still need your approval.",
        okText: "Allow Changes", cancelText: "Cancel",
      });
      if (!ok) { sel.value = k.scope || "full"; return; }
    }
    sel.disabled = true;
    try {
      await akFetch(`/api/assistants/${encodeURIComponent(k.id)}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ scope }),
      });
      toast(scope === "read" ? "Key is now read-only" : "Key has full access", "ok");
    } catch (err) { toast(failReason(err), "error"); }
    loadKeys();
  });

  list.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-ak-act]");
    if (!btn) return;
    const row = btn.closest(".ak-row");
    const k = keys.find((x) => x.id === row.dataset.id);
    if (!k) return;
    const act = btn.dataset.akAct;
    if (act === "revoke") {
      const ok = await confirmDialog({
        title: "Revoke Key?",
        alertHtml: `<strong>${escapeHtml(k.name)}</strong> will stop working immediately. This cannot be undone.`,
        okText: "Revoke", cancelText: "Cancel", danger: true,
      });
      if (!ok) return;
      try {
        await akFetch(`/api/assistants/${encodeURIComponent(k.id)}/revoke`, { method: "POST" });
        toast("Key revoked", "ok");
      } catch (err) { toast(failReason(err), "error"); }
      loadKeys();
    } else if (act === "delete") {
      const ok = await confirmDialog({
        title: "Delete Key?",
        alertHtml: `Remove <strong>${escapeHtml(k.name)}</strong> from the list. Its past activity stays in the log.`,
        okText: "Delete", cancelText: "Cancel", danger: true,
      });
      if (!ok) return;
      try {
        await akFetch(`/api/assistants/${encodeURIComponent(k.id)}`, { method: "DELETE" });
        toast("Key deleted", "ok");
      } catch (err) { toast(failReason(err), "error"); }
      loadKeys();
    }
  });

  // ── New key modal ──
  const akModal = $("#ak-modal");
  const akForm = $("#ak-form");
  const secretView = $("#ak-secret-view");
  function showFormError(msg) {
    const el = $("#ak-error");
    el.textContent = msg || "";
    el.classList.toggle("hidden", !msg);
    setFieldError($("#ak-name"), "ak-error", !!msg);
  }
  function openNewKey() {
    akForm.reset();
    setSegValue("#ak-type", "mcp", false);
    setSegValue("#ak-scope", "full", false);
    syncScopeHint();
    let savedAgent = "";
    try { savedAgent = localStorage.getItem("hd.ak.agent") || ""; } catch (_) { /* storage blocked */ }
    if ([...$("#ak-agent").options].some((o) => o.value === savedAgent)) $("#ak-agent").value = savedAgent;
    syncAgentField();
    showFormError("");
    akForm.classList.remove("hidden");
    secretView.classList.add("hidden");
    $("#ak-modal-title").textContent = "New Key";
    $("#btn-ak-create").disabled = false;
    akModal.classList.remove("hidden");
    $("#ak-name").focus();
  }
  let akSetups = [];
  function syncAgentField() {
    $("#ak-agent-field").classList.toggle("hidden", $("#ak-type").value !== "mcp");
  }
  $("#ak-type").addEventListener("change", syncAgentField);
  function syncScopeHint() {
    $("#ak-scope-hint").classList.toggle("hidden", $("#ak-scope").value !== "read");
  }
  $("#ak-scope").addEventListener("change", syncScopeHint);
  // Shell commands read better with a backslash continuation before each flag; pasted, they run unchanged.
  function akWrapCommand(text) {
    if (text.length < 60 || text.includes("\n")) return text;
    const toks = text.match(/"[^"]*"|\S+/g) || [];
    const groups = [];
    let cur = [], after = false;
    for (let i = 0; i < toks.length; i++) {
      const t = toks[i], flag = t.startsWith("-");
      if (i > 0 && (flag || after)) { groups.push(cur); cur = []; }
      after = false;
      cur.push(t);
      if (flag && toks[i + 1] && !toks[i + 1].startsWith("-")) { cur.push(toks[++i]); after = true; }
    }
    groups.push(cur);
    return groups.map((g) => g.join(" ")).join(" \\\n  ");
  }
  function showSetup(agent) {
    const b = akSetups.find((x) => x.agent === agent) || akSetups[0];
    if (!b) return;
    const path = b.path ? `<code>${escapeHtml(b.path)}</code>` : "";
    $("#ak-cmd-label").innerHTML = `<span>${b.kind === "command" ? "Run this in a terminal"
      : b.kind === "file" ? `Add this to ${path}` : "Use these settings in your agent"}</span>`;
    $("#ak-cmd").textContent = b.kind === "command" ? akWrapCommand(b.text || "") : (b.text || "");
    $("#ak-notes").innerHTML = (b.notes || []).map((n) =>
      `<li>${escapeHtml(n).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*([^*]+)\*/g, "<em>$1</em>")}</li>`).join("");
    const g = $("#ak-guide");
    g.classList.toggle("hidden", !b.docs_url);
    if (b.docs_url) g.href = b.docs_url;
  }
  $("#ak-setup-agent").addEventListener("change", (e) => showSetup(e.target.value));
  function closeNewKey() {
    // Drop the secret and setup snippets so they are not kept after the modal closes.
    $("#ak-secret").value = "";
    $("#ak-cmd").textContent = "";
    $("#ak-notes").innerHTML = "";
    $("#ak-setup-agent").innerHTML = "";
    akSetups = [];
    akForm.reset();
    akModal.classList.add("hidden");
    $("#btn-ak-close").classList.remove("hidden");
    loadKeys();
  }
  $("#btn-ak-new").addEventListener("click", openNewKey);
  $("#btn-ak-close").addEventListener("click", closeNewKey);
  $("#btn-ak-cancel").addEventListener("click", closeNewKey);
  $("#btn-ak-done").addEventListener("click", closeNewKey);
  // The key is shown only once, so a stray click or Escape must not close that view: only Done does.
  const showingNewKey = () => !secretView.classList.contains("hidden");
  akModal.addEventListener("click", (e) => { if (e.target === e.currentTarget && !showingNewKey()) closeNewKey(); });
  akForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = $("#ak-name").value.trim();
    if (!name) { showFormError("Name is required."); return; }
    const btn = $("#btn-ak-create");
    btn.disabled = true;
    showFormError("");
    try {
      const data = await akFetch("/api/assistants", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, where: $("#ak-where").value.trim(), type: $("#ak-type").value, scope: $("#ak-scope").value, agent: $("#ak-agent").value }),
      });
      $("#ak-secret").value = data.secret || "";
      akSetups = data.setups || [];
      const isMcp = data.key?.type !== "rest";
      if (isMcp) { try { localStorage.setItem("hd.ak.agent", $("#ak-agent").value); } catch (_) { /* storage blocked */ } }
      const sel = $("#ak-setup-agent");
      sel.innerHTML = akSetups.map((b) => `<option value="${escapeHtml(b.agent)}">${escapeHtml(b.label)}</option>`).join("");
      $("#ak-setup-agent-field").classList.toggle("hidden", !isMcp);
      const chosen = data.setup?.agent || akSetups[0]?.agent;
      if (chosen) sel.value = chosen;
      showSetup(chosen);
      $("#ak-secret-readonly").classList.toggle("hidden", data.key?.scope !== "read");
      $("#ak-modal-title").textContent = "Key Created";
      akForm.classList.add("hidden");
      secretView.classList.remove("hidden");
      $("#btn-ak-close").classList.add("hidden");
      $("#ak-secret")?.focus();
    } catch (err) {
      showFormError(failReason(err));
      btn.disabled = false;
    }
  });
  akModal.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-ak-copy]");
    if (!b) return;
    const src = $(b.dataset.akCopy);
    const text = src.value ?? src.textContent;
    try {
      await navigator.clipboard.writeText(text);
    } catch (_) {
      if (src.select) src.select();
      else { const r = document.createRange(); r.selectNodeContents(src); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); }
      document.execCommand("copy");
    }
    toast("Copied", "ok");
    const old = b.textContent;
    b.textContent = "Copied";
    setTimeout(() => { b.textContent = old; }, 1200);
  });

  // ── Activity modal ──
  const actModal = $("#activity-modal");
  const rowsEl = $("#act-rows");
  const emptyEl = $("#act-empty");
  const moreBtn = $("#btn-act-more");
  let nextBefore = null;

  const argsText = (a) => {
    if (!a || typeof a !== "object" || !Object.keys(a).length) return "";
    try { return JSON.stringify(a); } catch (_) { return ""; }
  };
  function actRowHtml(it) {
    const who = it.key_id ? escapeHtml(it.key_name || it.key_id) : "Web UI";
    const args = argsText(it.args);
    const ok = it.result === "ok";
    const res = ok
      ? `<span class="badge ok">ok</span>`
      : `<span class="badge err" title="${escapeHtml(it.error || "")}">error</span>${it.error ? `<span class="act-err muted">${escapeHtml(it.error)}</span>` : ""}`;
    const job = it.job_id
      ? `<button type="button" class="btn secondary small act-job" data-job="${escapeHtml(it.job_id)}">${escapeHtml(String(it.job_id).slice(0, 8))} <svg class="ico ico-sm ico-go"><use href="#i-go"/></svg></button>`
      : "";
    const danger = it.destructive ? `<svg class="ico ico-sm act-danger-ico" aria-label="Destructive"><use href="#i-alert"/></svg>` : "";
    return `<tr class="${it.destructive ? "is-destructive" : ""}">
      <td class="act-when" title="${escapeHtml(fullTime(it.ts))}">${escapeHtml(relTime(it.ts))}</td>
      <td class="act-who">${who}<span class="muted act-src">${escapeHtml(it.source || "")}${it.via === "elicitation" ? " · confirmed in the agent" : it.via === "setting" ? " · rewritable disc, no approval needed" : ""}</span></td>
      <td class="act-tool">${danger}<code>${escapeHtml(it.tool || "")}</code></td>
      <td class="act-args" title="${escapeHtml(args)}">${escapeHtml(args)}</td>
      <td class="act-res">${res}</td>
      <td>${job}</td></tr>`;
  }
  function fillSelect(sel, firstLabel, items) {
    const cur = sel.value;
    sel.innerHTML = "";
    const add = (v, t) => { const o = document.createElement("option"); o.value = v; o.textContent = t; sel.appendChild(o); };
    add("", firstLabel);
    items.forEach(([v, t]) => add(v, t));
    if (cur && ![...sel.options].some((o) => o.value === cur)) add(cur, cur);
    sel.value = cur;
  }
  async function loadActivity(more = false) {
    const p = new URLSearchParams({ limit: "50" });
    if ($("#act-key").value) p.set("key", $("#act-key").value);
    if ($("#act-source").value) p.set("source", $("#act-source").value);
    if ($("#act-tool").value) p.set("tool", $("#act-tool").value);
    if ($("#act-destructive").checked) p.set("destructive", "true");
    if (more && nextBefore != null) p.set("before", String(nextBefore));
    moreBtn.disabled = true;
    try {
      const data = await akFetch(`/api/activity?${p}`);
      if (!more) rowsEl.innerHTML = "";
      rowsEl.insertAdjacentHTML("beforeend", (data.items || []).map(actRowHtml).join(""));
      nextBefore = data.next_before ?? null;
      moreBtn.classList.toggle("hidden", nextBefore == null);
      emptyEl.classList.toggle("hidden", rowsEl.children.length > 0);
      const filtered = ["key", "source", "tool", "destructive"].some((k) => p.has(k));
      emptyEl.textContent = filtered ? "Nothing logged for these filters." : "Nothing logged yet. Actions from assistants, scripts and this page appear here.";
      fillSelect($("#act-key"), "Everyone", (data.keys || []).map((k) => [k.id, `${k.name} (${k.display})${k.revoked ? " revoked" : ""}`]));
      fillSelect($("#act-tool"), "Any", (data.tools || []).map((t) => [t, t]));
    } catch (e) {
      emptyEl.classList.remove("hidden");
      emptyEl.textContent = `Could not load activity: ${failReason(e)}`;
    }
    moreBtn.disabled = false;
  }
  function openActivity() {
    ["#act-key", "#act-source", "#act-tool"].forEach((s) => { $(s).value = ""; });
    $("#act-destructive").checked = false;
    rowsEl.innerHTML = "";
    emptyEl.textContent = "Loading…";
    emptyEl.classList.remove("hidden");
    moreBtn.classList.add("hidden");
    actModal.classList.remove("hidden");
    loadActivity(false);
  }
  const closeActivity = () => actModal.classList.add("hidden");
  $("#btn-ak-activity").addEventListener("click", openActivity);
  $("#btn-act-close").addEventListener("click", closeActivity);
  $("#btn-act-refresh").addEventListener("click", () => loadActivity(false));
  moreBtn.addEventListener("click", () => loadActivity(true));
  actModal.addEventListener("click", (e) => { if (e.target === e.currentTarget) closeActivity(); });
  ["#act-key", "#act-source", "#act-tool", "#act-destructive"].forEach((s) => $(s).addEventListener("change", () => loadActivity(false)));
  rowsEl.addEventListener("click", (e) => {
    const b = e.target.closest(".act-job");
    if (!b) return;
    closeActivity();
    attachJob(b.dataset.job, null, true);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !$("#confirm-modal")?.classList.contains("hidden")) return;
    if (!akModal.classList.contains("hidden") && !showingNewKey()) closeNewKey();
    if (!actModal.classList.contains("hidden")) closeActivity();
  });

  loadKeys();
})();

// =========================================================================
// M4.5 Burn requests: topbar pill, toast and the approval modal
// (docs/specs/assistants.md section 10.3.6). Assistants and scripts can only
// *request* a real burn; it starts when the owner clicks Approve here. The
// modal never opens by itself, so a stray click or keypress cannot approve.
// =========================================================================
(function initBurnRequests() {
  const pill = $("#br-pill");
  const modal = $("#br-modal");
  if (!pill || !modal) return;

  const POLL_VISIBLE_MS = 5000;
  const POLL_HIDDEN_MS = 30000;
  const DRIVE_CHECK_MS = 5000;
  const ARM_DELAY_MS = 1500;
  const approveBtn = $("#btn-br-approve");
  const denyBtn = $("#btn-br-deny");
  const errEl = $("#br-error");
  const whyEl = $("#br-why");
  const pinEl = $("#br-pin");

  let pending = []; // pending requests, oldest first
  let skew = 0; // server_time - local clock, seconds
  const seen = new Set();
  let pollTimer = null;
  let polling = false;
  let shown = null; // the request in the modal (last known copy)
  let openedAt = 0;
  let inFlight = false;
  let denyMode = false;
  let drive = null; // { ok, text } from the live check; null while checking
  let driveTimer = null;
  let driveKey = ""; // the drive state of the last disc ID read: the disc is read again only when it changes
  let discNote = ""; // "This is <name>, burned ..." for a used disc, from that read
  let tickTimer = null;

  const nowS = () => Date.now() / 1000 + skew;
  const isOpen = () => !modal.classList.contains("hidden");
  const typeLabel = (src) => (src === "rest" ? "Script (REST)" : "Assistant (MCP)");
  const mediaLabel = (m) => (m === "bdr" ? "BD-R 25 GB" : m === "dvd" ? "DVD-R 4.7 GB" : m === "cd" ? "CD-R 700 MB" : m || "?");
  const isEject = (r) => !!r && r.kind === "eject"; // an eject request opens the drive tray (same approval, no ISO)

  async function brFetch(url, opts = {}) {
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch (_) { /* no body */ }
    return { ok: res.ok, status: res.status, data };
  }
  const detailOf = (r) => {
    const d = r.data && r.data.detail;
    return (d && (typeof d === "string" ? d : JSON.stringify(d))) || `Request failed (${r.status})`;
  };

  // ── polling: 5 s while visible, 30 s in the background, at once on visibility change ──
  function schedule() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, document.visibilityState === "visible" ? POLL_VISIBLE_MS : POLL_HIDDEN_MS);
  }
  async function poll() {
    if (polling) return;
    polling = true;
    clearTimeout(pollTimer);
    try {
      const r = await brFetch("/api/assistants/burn-requests?status=pending&limit=100");
      if (r.ok && r.data) {
        if (typeof r.data.server_time === "number") skew = r.data.server_time - Date.now() / 1000;
        pending = (r.data.items || []).slice().reverse(); // the server lists newest first
        renderPill();
        announceNew();
        if (isOpen()) {
          const fresh = shown && pending.find((p) => p.id === shown.id);
          if (fresh) shown = fresh;
          else if (shown && shown.status === "pending") await refreshShown();
          render();
        }
      }
    } catch (_) { /* offline: try again later */ }
    polling = false;
    schedule();
  }
  document.addEventListener("visibilitychange", () => poll());

  function renderPill() {
    const n = pending.length;
    pill.classList.toggle("hidden", n === 0);
    $("#rail-menu-alert")?.classList.toggle("hidden", n === 0);
    $("#br-pill-text").textContent = `${n} ${pending.every(isEject) ? "eject" : "burn"} request${n === 1 ? "" : "s"}`;
  }
  function announceNew() {
    pending.forEach((p) => {
      if (seen.has(p.id)) return;
      seen.add(p.id);
      const t = toast(isEject(p) ? `${p.key_name || "An assistant"} wants to eject the disc tray. Review`
        : `${p.key_name || "An assistant"} wants to burn “${p.iso_name || p.iso_id}”. Review`, "warn");
      t.classList.add("br-toast");
      t.addEventListener("click", () => openModal(p.id));
    });
  }
  // The shown request left the pending list (expired, superseded, decided elsewhere): get its status.
  async function refreshShown() {
    const r = await brFetch(`/api/burn-requests/${encodeURIComponent(shown.id)}`);
    if (r.ok && r.data && r.data.request) shown = r.data.request;
    else shown = { ...shown, status: "gone" };
  }

  // ── modal ──
  function openModal(id) {
    const req = pending.find((p) => p.id === id) || pending[0];
    if (!req) { toast("That burn request is no longer waiting", "info"); return; }
    const switching = isOpen();
    shown = req;
    openedAt = Date.now();
    denyMode = false;
    $("#br-deny-reason").value = "";
    pinEl.value = "";
    errEl.classList.add("hidden");
    setFieldError(pinEl, "br-error", false);
    loadSiteAuth().then(() => { if (isOpen()) render(); });
    if (!switching) {
      modal.classList.remove("hidden");
      $("#btn-br-close").focus(); // never leave focus on Approve
    }
    drive = null;
    if (!switching) driveKey = ""; // a freshly opened form reads the disc once
    render();
    checkDrive();
    clearInterval(tickTimer);
    tickTimer = setInterval(tick, 250);
  }
  function closeModal() {
    modal.classList.add("hidden");
    pinEl.value = "";
    clearTimeout(driveTimer);
    clearInterval(tickTimer);
    shown = null;
    drive = null;
    inFlight = false;
  }

  function kvRow(parent, k, v) {
    const a = document.createElement("span");
    a.className = "kv-key";
    a.textContent = k;
    const b = document.createElement("span");
    b.textContent = v;
    parent.append(a, b);
  }
  function render() {
    if (!shown) return;
    const r = shown;
    $("#br-key-name").textContent = r.key_name || r.key_id || "Unknown key";
    $("#br-key-display").textContent = r.key_display || "";
    $("#br-key-type").textContent = typeLabel(r.source);
    const note = $("#br-note");
    note.textContent = r.note || ""; // plain text, never HTML
    note.classList.toggle("hidden", !r.note);
    const warning = $("#br-warning");
    warning.textContent = (r.warnings || []).join(" ");
    warning.classList.toggle("hidden", !warning.textContent);
    const eject = isEject(r);
    $("#br-title-text").textContent = eject ? "Eject the disc tray?" : "Approve Burn?";
    $("#br-who-text").textContent = eject ? "wants to open the drive tray" : "wants to burn this disc";
    $("#br-approve-text").textContent = eject ? "Approve & Eject" : "Approve & Burn";
    $("#br-irreversible")?.classList.toggle("hidden", eject);
    $("#br-kv").classList.toggle("hidden", eject);
    const kv = $("#br-kv");
    kv.replaceChildren();
    if (!eject) {
      kvRow(kv, "ISO", r.iso_name || r.iso_id);
      kvRow(kv, "Output", r.output_name || "");
      if (r.library_item_name) kvRow(kv, "Library item", r.library_item_name);
      kvRow(kv, "Size", fmtBytes(r.size_bytes || 0));
      kvRow(kv, "Media", mediaLabel(r.media_type));
      kvRow(kv, "Speed", r.speed ? `${r.speed}x` : "default");
      kvRow(kv, "Engine", r.engine === "auto" ? "Automatic (fits the disc in the drive)" : r.engine || "");
      kvRow(kv, "Eject after", r.eject_after ? "Yes" : "No");
    }
    const thumb = $("#br-thumb");
    const src = !eject && r.preview ? `/api/outputs/${encodeURIComponent(r.iso_id)}/file/${encodeURIComponent(r.preview)}` : "";
    if (src && thumb.getAttribute("src") !== src) thumb.setAttribute("src", src);
    thumb.classList.toggle("hidden", !src);
    if (!src) thumb.removeAttribute("src");
    // pager over the pending list
    const idx = pending.findIndex((p) => p.id === r.id);
    const n = pending.length;
    $("#br-pager").classList.toggle("hidden", n < 2 && idx >= 0);
    $("#br-pager-text").textContent = idx >= 0 ? `${idx + 1} of ${n}` : `${n} waiting`;
    $("#btn-br-prev").disabled = idx <= 0;
    $("#btn-br-next").disabled = idx < 0 ? n === 0 : idx >= n - 1;
    $("#br-deny-box").classList.toggle("hidden", !denyMode);
    denyBtn.textContent = denyMode ? "Confirm Deny" : "Deny";
    $("#br-pin-wrap").classList.toggle("hidden", !siteAuth.pin_set || denyMode || r.status !== "pending" || eject);
    renderDrive();
    tick();
  }

  // ── live drive check (on open and every 5 s while open) ──
  async function checkDrive() {
    clearTimeout(driveTimer);
    if (!isOpen()) return;
    if (!inFlight) {
      try {
        const keyOf = (d) => [d.no_disc, d.is_blank, d.media_type, d.mid, d.free_sectors, d.drive_model].join("|");
        let r = await brFetch(`/api/drive/info?read_disc_id=${driveKey ? "false" : "true"}`);
        const k = r.ok && r.data && r.data.device_present && !r.data.busy && !r.data.not_answering ? keyOf(r.data) : "";
        if (k && driveKey && k !== driveKey) r = await brFetch("/api/drive/info"); // disc or tray changed: read it again
        if (k) {
          if (!driveKey || k !== driveKey) {
            driveKey = k;
            discNote = r.data && r.data.disc_id_status === "stamped" ? r.data.disc_id_message || "" : "";
          }
          if (r.data && r.data.disc_id_status === undefined && discNote) r.data.disc_id_message = discNote, r.data.disc_id_status = "stamped";
        }
        if (isOpen() && shown) drive = verdict(r.ok ? r.data || {} : null, shown);
      } catch (_) {
        drive = { ok: false, text: "Could not check the drive" };
      }
      renderDrive();
      tick();
    }
    if (isOpen()) driveTimer = setTimeout(checkDrive, DRIVE_CHECK_MS);
  }
  function verdict(d, req) {
    if (!d) return { ok: false, text: "Could not check the drive" };
    if (!d.device_present) return { ok: false, text: d.message || "No optical drive found" };
    if (d.not_answering) return { ok: false, text: d.message };
    if (d.busy) return { ok: false, text: "The drive is busy with another job" };
    if (isEject(req)) return { ok: true, text: "Ready: the drive is idle" }; // an eject needs no disc
    const gr = d.guardrail || {};
    if (d.no_disc || gr.status === "empty") return { ok: false, text: "No disc in the drive" };
    if (d.disc_id_status === "stamped" && d.disc_id_message && !gr.is_rewritable) return { ok: false, text: `${d.disc_id_message} Insert a blank disc.` };
    if (gr.format && req.media_type && gr.format !== req.media_type) {
      return { ok: false, text: `Disc format mismatch: the ISO is ${mediaLabel(req.media_type)}, the drive holds ${d.media_type || gr.format}` };
    }
    if (gr.burn_allowed === false) return { ok: false, text: `${gr.title || "The disc is not blank"}. Insert a blank disc.` };
    const media = d.media_type || (gr.is_bdr ? "BD-R" : "disc");
    const blank = d.is_blank === false ? " (not blank)" : d.is_blank ? " (blank)" : "";
    const warn = gr.status === "warn" && gr.title ? `. ${gr.title}` : "";
    return { ok: true, warn: gr.status === "warn", text: `Ready: ${media}${blank}${warn}` };
  }
  function renderDrive() {
    const box = $("#br-drive");
    const dot = $("#br-drive-dot");
    const text = $("#br-drive-text");
    box.classList.remove("is-ok", "is-block", "is-warn");
    if (!drive) {
      dot.className = "dot run";
      text.textContent = "Checking the drive…";
    } else {
      box.classList.add(drive.ok ? (drive.warn ? "is-warn" : "is-ok") : "is-block");
      dot.className = `dot ${drive.ok ? (drive.warn ? "warn" : "ok") : "err"}`;
      text.textContent = drive.text;
    }
    if (shown && shown.last_error) text.textContent += `. Last attempt: ${shown.last_error}`;
  }

  // ── countdown + Approve gating ──
  function fmtLeft(s) {
    s = Math.max(0, Math.floor(s));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }
  function tick() {
    if (!shown) return;
    const left = shown.expires_at - nowS();
    const isPending = shown.status === "pending";
    $("#br-expiry").textContent = isPending ? (left > 0 ? `Expires in ${fmtLeft(left)}` : "Expired") : "";
    const statusText = {
      approved: "Already approved", denied: `Denied${shown.deny_reason ? `: ${shown.deny_reason}` : ""}`,
      expired: "Expired", superseded: "Replaced by a newer request", starting: "Starting…", gone: "No longer waiting",
    }[shown.status] || "";
    $("#br-status").textContent = statusText;
    let why = "";
    if (!isPending) why = "This request is no longer waiting for you.";
    else if (left <= 0) why = "This request has expired.";
    else if (inFlight) why = isEject(shown) ? "Opening the tray…" : "Starting the burn…";
    else if (!drive) why = "Checking the drive…";
    else if (!drive.ok) why = isEject(shown) ? "Approve needs an idle drive (see the check above)." : "Approve needs a ready disc in the drive (see the check above).";
    else if (siteAuth.pin_set && !pinEl.value.trim() && !isEject(shown)) why = "Enter your Burn PIN to approve.";
    else if (Date.now() - openedAt < ARM_DELAY_MS) why = "Read the details first; Approve unlocks in a moment.";
    approveBtn.disabled = !!why;
    approveBtn.title = why;
    whyEl.textContent = why;
    whyEl.classList.toggle("hidden", !why);
    denyBtn.disabled = !isPending || inFlight;
  }

  async function approve() {
    if (!shown || approveBtn.disabled || inFlight) return;
    const req = shown;
    inFlight = true;
    errEl.classList.add("hidden");
    setFieldError(pinEl, "br-error", false);
    tick();
    let r;
    try {
      r = await brFetch(`/api/assistants/burn-requests/${encodeURIComponent(req.id)}/approve`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(siteAuth.pin_set && !isEject(req) ? { pin: pinEl.value.trim() } : {}),
      });
    } catch (e) {
      r = { ok: false, status: 0, data: { detail: isEject(req) ? failReason(e) : BURN_NO_ANSWER } };
    }
    inFlight = false;
    if (r.ok && r.data) {
      closeModal();
      toast(isEject(req) ? "Tray ejected" : "Burn started", "ok");
      const job = r.data.job || {};
      if (job.job_id) attachJob(job.job_id, job.title || null);
      poll();
      return;
    }
    errEl.textContent = detailOf(r); // e.g. wrong PIN, no disc, guardrail, busy: the modal stays open
    errEl.classList.remove("hidden");
    if (r.status === 403) { // wrong PIN, or one was set meanwhile
      pinEl.value = "";
      await loadSiteAuth();
      if (!isOpen()) return;
      render();
      setFieldError(pinEl, "br-error", true);
    }
    if (r.data && r.data.request && isOpen() && shown && shown.id === req.id) shown = r.data.request;
    render();
    poll();
  }

  async function deny() {
    if (!shown || inFlight) return;
    if (!denyMode) {
      denyMode = true;
      render();
      $("#br-deny-reason").focus();
      return;
    }
    const req = shown;
    const reason = $("#br-deny-reason").value.trim();
    inFlight = true;
    tick();
    let r;
    try {
      r = await brFetch(`/api/assistants/burn-requests/${encodeURIComponent(req.id)}/deny`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(reason ? { reason } : {}),
      });
    } catch (e) {
      r = { ok: false, status: 0, data: { detail: failReason(e) } };
    }
    inFlight = false;
    if (r.ok) {
      toast(isEject(req) ? "Eject denied" : "Burn denied", "ok");
      pending = pending.filter((p) => p.id !== req.id);
      renderPill();
      if (pending.length) openModal(pending[0].id);
      else closeModal();
      poll();
      return;
    }
    errEl.textContent = detailOf(r);
    errEl.classList.remove("hidden");
    render();
  }

  function step(delta) {
    if (!shown) return;
    const idx = pending.findIndex((p) => p.id === shown.id);
    const next = pending[idx < 0 ? 0 : idx + delta];
    if (next) openModal(next.id);
  }

  pill.addEventListener("click", () => { if (pending.length) openModal(pending[0].id); });
  approveBtn.addEventListener("click", approve);
  denyBtn.addEventListener("click", deny);
  $("#btn-br-close").addEventListener("click", closeModal);
  $("#btn-br-prev").addEventListener("click", () => step(-1));
  $("#btn-br-next").addEventListener("click", () => step(1));
  $("#br-deny-reason").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); deny(); }
  });
  pinEl.addEventListener("input", tick);
  pinEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); approve(); }
  });
  // Esc and a backdrop click close without deciding.
  modal.addEventListener("click", (e) => { if (e.target === e.currentTarget) closeModal(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && isOpen()) closeModal();
  });

  poll();
})();

// =========================================================================
// Site password and Burn PIN: Settings -> Security, and the Log In Again modal
// (docs/specs/assistants.md section 10.7). Typed secrets are cleared after use
// and never stored in the browser by this code.
// =========================================================================
(function initSecurity() {
  const pwForm = $("#settings-site-password-card");
  const pinForm = $("#settings-burn-pin-card");
  if (!pwForm || !pinForm) return;

  const setError = (sel, text, field) => {
    $(sel).textContent = text || "";
    $(sel).classList.toggle("hidden", !text);
    const form = $(sel).closest("form");
    form?.querySelectorAll("[aria-invalid]").forEach((f) => setFieldError(f, sel.slice(1), false));
    if (text && field) setFieldError($(field), sel.slice(1), true);
  };
  const wrong = (field, message) => Object.assign(new Error(message), { field });
  const clear = (...sels) => sels.forEach((s) => { $(s).value = ""; });
  async function post(path, body) {
    let res;
    try {
      res = await fetch(`/api/site-auth/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    } catch (_) {
      throw wrong("", "Could not reach HoloBurn"); // no field is at fault
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`);
    return data;
  }
  async function busy(form, errSel, fn) {
    const buttons = [...form.querySelectorAll(".actions .btn")];
    buttons.forEach((b) => { b.disabled = true; });
    setError(errSel, "");
    try {
      await fn();
    } catch (e) {
      // A refusal from the server names no field: it is the current password or PIN, when the form asks for one.
      const current = [...form.querySelectorAll('[id$="-current-wrap"]:not(.hidden) input')][0];
      setError(errSel, e.message, e.field ?? (current && `#${current.id}`));
    }
    buttons.forEach((b) => { b.disabled = false; });
  }

  function render({ keepToggle = false } = {}) {
    const a = siteAuth;
    $("#sp-badge").textContent = a.password_set ? "On" : "Off";
    $("#sp-badge").classList.toggle("ok", a.password_set);
    $("#sp-current-wrap").classList.toggle("hidden", !a.password_set);
    $("#btn-sp-logout").classList.toggle("hidden", !a.password_set);
    $("#btn-sp-remove").classList.toggle("hidden", !a.password_set);
    $("#btn-sp-save").textContent = a.password_set ? "Change Password" : "Set Password";
    $("#bp-badge").textContent = a.pin_set ? "On" : "Off";
    $("#bp-badge").classList.toggle("ok", a.pin_set);
    $("#bp-current-wrap").classList.toggle("hidden", !a.pin_set);
    $("#btn-bp-remove").classList.toggle("hidden", !a.pin_set);
    $("#btn-bp-save").textContent = a.pin_set ? "Save Changes" : "Set PIN";
    $("#bp-new").placeholder = a.pin_set ? "Empty: keep the PIN" : "4 to 12 digits";
    if (!keepToggle) $("#bp-all").checked = a.pin_all_burns;
    renderToggleHint();
  }
  function renderToggleHint() {
    $("#bp-all-hint").textContent = $("#bp-all").checked
      ? "Burns you start here and burns assistants request both need the PIN."
      : siteAuth.password_set
        ? "Only approving an assistant's request needs the PIN. Anyone who is logged in can burn without it."
        : "Only approving an assistant's request needs the PIN. Without a site password, any program that can reach HoloBurn can start a burn without it.";
  }
  $("#bp-all").addEventListener("change", renderToggleHint);

  pwForm.addEventListener("submit", (e) => {
    e.preventDefault();
    busy(pwForm, "#sp-error", async () => {
      const had = siteAuth.password_set;
      const next = $("#sp-new").value;
      if (next.length < 8) throw wrong("#sp-new", "Use at least 8 characters");
      if (next !== $("#sp-repeat").value) throw wrong("#sp-repeat", "The two new passwords differ");
      siteAuth = await post("password", had ? { current: $("#sp-current").value, new: next } : { new: next });
      clear("#sp-current", "#sp-new", "#sp-repeat");
      render({ keepToggle: true });
      toast(had ? "Password changed. Other browsers have to log in again" : "Password set. Other browsers have to log in now", "ok");
    });
  });
  $("#btn-sp-remove").addEventListener("click", () => busy(pwForm, "#sp-error", async () => {
    if (!$("#sp-current").value) throw wrong("#sp-current", "Enter the current password to remove it");
    const ok = await confirmDialog({
      title: "Remove the Site Password?",
      alertHtml: "Anyone who can reach HoloBurn on your network can then open it.",
      okText: "Remove Password", danger: true,
    });
    if (!ok) return;
    siteAuth = await post("password/remove", { current: $("#sp-current").value });
    clear("#sp-current", "#sp-new", "#sp-repeat");
    render({ keepToggle: true });
    toast("Password removed", "ok");
  }));
  $("#btn-sp-logout").addEventListener("click", () => busy(pwForm, "#sp-error", async () => {
    await post("logout", {});
    try { localStorage.removeItem(SETTINGS_LS_KEY); } catch (_) { /* storage blocked */ } // the cached settings hold API keys
    location.replace("/login");
  }));

  pinForm.addEventListener("submit", (e) => {
    e.preventDefault();
    busy(pinForm, "#bp-error", async () => {
      const had = siteAuth.pin_set;
      const next = $("#bp-new").value.trim();
      const body = { all_burns: $("#bp-all").checked };
      if (next || !had) {
        if (!/^[0-9]{4,12}$/.test(next)) throw wrong("#bp-new", "The PIN must be 4 to 12 digits");
        if (next !== $("#bp-repeat").value.trim()) throw wrong("#bp-repeat", "The two new PINs differ");
        body.new = next;
      }
      if (had) {
        body.current = $("#bp-current").value.trim();
        if (!body.current) throw wrong("#bp-current", "Enter the current PIN to change anything here");
      }
      siteAuth = await post("pin", body);
      clear("#bp-current", "#bp-new", "#bp-repeat");
      render();
      toast(had ? "Burn PIN settings saved" : "Burn PIN set", "ok");
    });
  });
  $("#btn-bp-remove").addEventListener("click", () => busy(pinForm, "#bp-error", async () => {
    const current = $("#bp-current").value.trim();
    if (!current) throw wrong("#bp-current", "Enter the current PIN to remove it");
    const ok = await confirmDialog({
      title: "Remove the Burn PIN?",
      alertHtml: "Burns can then be approved and started without a PIN.",
      okText: "Remove PIN", danger: true,
    });
    if (!ok) return;
    siteAuth = await post("pin/remove", { current });
    clear("#bp-current", "#bp-new", "#bp-repeat");
    render();
    toast("Burn PIN removed", "ok");
  }));

  // ── Log In Again ──
  const loginModal = $("#login-modal");
  const loginForm = $("#login-form");
  document.addEventListener("holoburn-login-needed", () => {
    if (!loginModal.classList.contains("hidden")) return;
    setError("#login-error", "");
    loginModal.classList.remove("hidden");
  });
  loginForm.addEventListener("submit", (e) => {
    e.preventDefault();
    busy(loginForm, "#login-error", async () => {
      const password = $("#login-password").value;
      if (!password) throw new Error("Enter the site password");
      try {
        await post("login", { password });
      } catch (err) {
        $("#login-password").select();
        throw err;
      }
      clear("#login-password");
      loginModal.classList.add("hidden");
      toast("Logged in", "ok");
      await loadSiteAuth();
      render();
      loadPresets(); loadOutputs(); loadDriveInfo(); loadBatch(); loadCalStatus(); refreshJobHistory(); loadSamples(); loadShaderLibrary();
    });
  });

  loadSiteAuth().then(() => render());
})();

// ── Modal focus management: move focus in on open, keep Tab inside, restore on close ──
(function initModalFocus() {
  const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]):not([type="hidden"]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
  const stack = []; // { modal, opener }
  const visible = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const focusables = (modal) => [...modal.querySelectorAll(FOCUSABLE)].filter(visible);
  // A dialog may focus its own control before this sees it open: remember where focus was.
  const recent = [];
  document.addEventListener("focusin", (e) => {
    recent.unshift(e.target);
    recent.length = Math.min(recent.length, 20);
  });
  const onOpen = (modal) => {
    if (stack.some((s) => s.modal === modal)) return;
    let prev = document.activeElement;
    if (modal.contains(prev)) prev = recent.find((el) => !modal.contains(el)) || null;
    stack.push({ modal, opener: prev && prev !== document.body ? prev : null });
    if (modal.contains(document.activeElement)) return;
    const card = modal.querySelector(".card") || modal;
    if (!card.hasAttribute("tabindex")) card.setAttribute("tabindex", "-1");
    const target = focusables(modal).find((el) => el.matches("input:not([type='range']):not([type='checkbox']), select, textarea")) || card;
    target.focus({ preventScroll: true });
  };
  const onClose = (modal) => {
    const i = stack.findIndex((s) => s.modal === modal);
    if (i < 0) return;
    const [{ opener }] = stack.splice(i, 1);
    if (opener && document.contains(opener) && visible(opener) && !document.querySelector(".modal:not(.hidden) :focus")) {
      opener.focus({ preventScroll: true });
    }
  };
  const mo = new MutationObserver((muts) => {
    for (const m of muts) {
      const el = m.target;
      if (!el.classList.contains("modal")) continue;
      if (el.classList.contains("hidden")) onClose(el); else onOpen(el);
    }
  });
  document.querySelectorAll(".modal").forEach((m) => mo.observe(m, { attributes: true, attributeFilter: ["class"] }));
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Tab" || !stack.length) return;
    const modal = stack[stack.length - 1].modal;
    if (modal.classList.contains("hidden")) return;
    const f = focusables(modal);
    if (!f.length) { e.preventDefault(); return; }
    const first = f[0], last = f[f.length - 1], a = document.activeElement;
    if (!modal.contains(a)) { e.preventDefault(); first.focus(); }
    else if (e.shiftKey && (a === first || a.getAttribute("tabindex") === "-1")) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && a === last) { e.preventDefault(); first.focus(); }
  });
})();

// ── MOCK DRIVE banner: server.py puts it in the page; this keeps its text current (and adds it if it is missing) ──
(async function initMockBanner() {
  let info;
  try { info = await (await fetch("/api/mode")).json(); } catch { return; }
  if (!info || !info.mock) return;
  document.body.classList.add("mock");
  let bar = document.getElementById("mock-banner");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "mock-banner";
    bar.className = "mock-banner";
    bar.setAttribute("role", "alert");
    bar.innerHTML = '<strong>MOCK DRIVE - nothing is real.</strong> <span id="mock-banner-info"></span> <a href="/mock">Open mock controls</a>';
    document.body.prepend(bar);
  }
  const show = (m) => {
    const el = document.getElementById("mock-banner-info");
    if (el && m) el.textContent = `Scenario: ${m.scenario || "none"}, speed x${m.speed}.`;
  };
  show(info);
  setInterval(async () => {
    try { show(await (await fetch("/api/mode")).json()); } catch { /* the server is restarting */ }
  }, 15000);
})();
