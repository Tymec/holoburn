"""The Asset Library in the web UI: a request that ends late must never act on another asset than the one it was made
for (audit 29-1, 29-2, 29-3, 29-5, 29-6, 29-7, 29-8)."""

from jsharness import block, func, run

A_B = """
const A = { id: "a", name: "Asset A", tags: ["x"], kind: "model" };
const B = { id: "b", name: "Asset B", tags: [], kind: "model" };
const libState = { items: [A, B], selectedId: "a", selectedItem: A, previewMesh: null };
const select = (it) => { libState.selectedId = it.id; libState.selectedItem = it; };
const libMetaDrafts = new Map();
const loadLibrary = async () => {};
const drawLibPreviewCanvas = () => {};
const renderLibraryGrid = () => {};
const renderLibraryProfiles = () => {};
const toast = () => {};
"""


def test_delete_removes_the_asset_the_dialog_named():
    run(A_B + """
const answer = deferred();
const confirmDialog = () => answer.promise;
const fetch = async (url) => { calls.push(url); return reply({}); };
const LIB_SLOT_DEFAULTS = {}; // no Create tab holds the asset
""" + block('  $("#btn-lib-delete")?.addEventListener', "\n  });") + """
const done = $("#btn-lib-delete").handlers.click();
select(B); // a job finished and selected the new asset while the dialog was open
answer.resolve(true);
await done;
check(calls.length === 1 && calls[0] === "/api/library/a", "deleted " + calls);
check(libState.selectedId === "b" && libState.selectedItem === B, "the other selection stays");
""")


def test_late_answer_does_not_replace_the_selection():
    run(A_B + func("applyLibraryItem") + """
const answer = deferred();
const fetch = () => answer.promise;
let _orientPending = null;
const _levelUndoSnapshot = () => {};
const refreshLibCardThumb = () => {};
const _refreshHoloPreviewIfBound = () => {};
const _updateLibOrientLabel = () => { throw new Error("wrote on the other asset"); };
const _syncLibPreviewToolButtons = () => {};
""" + block('  $("#btn-lib-auto-level")?.addEventListener', "\n  });") + """
const done = $("#btn-lib-auto-level").handlers.click();
select(B);
answer.resolve(reply({ found: true, item: { ...A, front_roll: 3 } }));
await done;
check(libState.selectedItem === B, "B stays selected");
check(libState.items[0].front_roll === 3, "A's stored copy is still updated");
""")


def test_pose_finishing_after_a_switch_is_saved_on_its_own_asset():
    run(A_B + func("applyLibraryItem") + """
const fetch = async (url, o) => {
  calls.push([url, o && o.method]);
  if (url.endsWith("/pose_vertices")) { select(B); return reply({ ok: true, vertices_b64: "AA==", vertex_count: 1 }); }
  return reply({ item: { ...A, pose_index: 2 } });
};
let _orientPending = null, _cropPending = null;
const flushPendingOrientSave = async () => {}, flushPendingCropSave = async () => {};
const refreshLibCardThumb = () => {};
const renderLibModelOptions = () => {};
let _poseScrubInFlight = false, _poseScrubQueued = null;
libState.previewMesh = { vertices: [] };
""" + func("reloadLibPreviewWithPatch") + "\n" + func("_runFastPoseVertices") + """
await _runFastPoseVertices(A, 2, 0.5, true);
for (let i = 0; i < 5; i++) await tick();
const patches = calls.filter(([, m]) => m === "PATCH").map(([u]) => u);
check(patches.length === 1 && patches[0] === "/api/library/a", "patched " + patches);
check(libState.selectedItem === B, "B stays selected");
""")


def test_profile_from_the_inspector_is_saved_on_the_inspected_asset():
    handler = block('  $("#btn-lib-save-current-profile")?.addEventListener', "\n  });")
    run(A_B + """
$("#holo-library-item-id").value = "a"; // the 3D Hologram tab holds the inspected asset
const fetch = async (url) => { calls.push(url); return reply({ item: A }); };
const snapshotHologramParams = () => ({});
""" + block("const NO_ANSWER =", "\n") + func("send") + func("saveProfileForCurrentLibraryItem") + "\n" + handler + """
await $("#btn-lib-save-current-profile").handlers.click();
check(calls[0] === "/api/library/a/profiles", "saved to " + calls);
calls.length = 0;
$("#holo-library-item-id").value = "b"; // the tab holds another asset: its values do not belong to A
await $("#btn-lib-save-current-profile").handlers.click();
check(calls.length === 0, "saved " + calls);
""")


def test_unsaved_name_survives_a_reload_and_another_card():
    run(A_B + func("updateLibMetaDirtyState") + """
$("#lib-edit-name").value = "typed";
$("#lib-edit-tags").value = "x";
updateLibMetaDirtyState();
check(libMetaDrafts.get("a").name === "typed" && !("tags" in libMetaDrafts.get("a")), "only the changed field is kept");
""")
    fill = block("  const draft = libMetaDrafts.get(item.id)", "tagsInput.disabled = isBuiltin; }")
    run("""
const libMetaDrafts = new Map([["a", { name: "typed" }]]);
const item = { id: "a", name: "Asset A", tags: ["x"] };
const isBuiltin = false, nameInput = el(), tagsInput = el();
""" + fill + """
check(nameInput.value === "typed" && tagsInput.value === "x", "draft restored: " + nameInput.value);
""")


def test_job_wait_ends_when_the_job_is_gone():
    run("""
const setTimeout = (fn) => setImmediate(fn);
const fetch = async () => { calls.push(1); if (calls.length > 3) throw process.exit(1); return reply({}, 404); };
""" + func("waitForJob") + """
check((await waitForJob("j")).status === "failed", "a 404 ends the wait");
""")


def test_optimize_all_reports_its_failures():
    run("""
const libState = { selectedId: null };
const targets = [{ id: "a", name: "A", face_count: 1 }, { id: "b", name: "B", face_count: 1 }];
const getUnoptimizedModels = () => targets;
const appSettings = {};
const confirmDialog = async () => true;
const flushPendingOrientSave = async () => {};
const loadLibrary = async () => {};
const updateOptimizeAllButton = () => $("#btn-lib-optimize-all").classList.add("hidden"); // one model left: it hides
const toasts = [];
const toast = (m, kind) => toasts.push([m, kind]);
const fetch = async (url) => url.includes("/b/") ? reply({ detail: "too big" }, 400) : reply({});
""" + block('  $("#btn-lib-optimize-all")?.addEventListener', "\n  });") + """
await $("#btn-lib-optimize-all").handlers.click();
check(toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0].includes("B: too big"), JSON.stringify(toasts));
""")
