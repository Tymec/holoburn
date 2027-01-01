"""Failed requests (one helper), ISOs & Burn and Mixtape (design audit D09, D10, X5)."""

from jsharness import JS, block, func, run

# `fetch` rejects when `online` is false; a Response is what the real one gives.
NET = r"""
let online = true, answer = () => reply({});
const fetch = async (url, opts) => { calls.push(url); if (!online) throw new TypeError("Failed to fetch"); return answer(url, opts); };
const toasts = [];
const toast = (m, kind, action, sticky) => toasts.push({ m, kind, sticky });
""" + "\n".join([block("const NO_ANSWER =", "\n"), block("const BURN_NO_ANSWER =", "\n"), func("send"), func("errText"), func("showFailed")])


def test_one_wording_for_errors_ended_sessions_and_no_connection():
    run(NET + r"""
online = false;
const off = await send("/x");
check(!off.ok && (await errText(off, "f")) === NO_ANSWER, "offline");
const plain = { ok: false, status: 500, json: async () => { throw new SyntaxError("x"); } };
check((await errText(plain, "Could not rename it.")).includes("answered 500"), "plain text body");
check((await errText(reply({ detail: [{ msg: "x" }] }, 422), "Nope.")).startsWith("Nope. (HoloBurn answered 422)"), "array detail");
const gone = { ...reply({ detail: "Log in first" }, 401), headers: { get: () => "login" } };
await showFailed(gone, "f");
check(toasts.length === 0, "the dialog says it, no toast");
""")


def test_a_burn_with_no_answer_says_so():
    run(NET + r"""
let listed = 0;
const refreshJobHistory = async () => { listed++; };
""" + func("postBurn") + r"""
online = false;
const res = await postBurn({ item_id: "a" }, "");
const d = (await res.json()).detail;
check(!res.ok && d.includes("may or may not have started") && d.includes("Do not eject"), d);
check(listed === 1, "the job list is read again");
""")


def test_a_cancel_that_did_not_arrive_is_said():
    run(NET + r"""
let currentJobId = "burn1", currentJobInfo = { kind: "burn", meta: {} };
const confirmDialog = async () => true;
const driveDeviceHtml = () => "d";
""" + block('$("#btn-cancel-job")?.addEventListener', "\n});") + r"""
online = false;
await $("#btn-cancel-job").handlers.click();
check(toasts[0].kind === "err" && toasts[0].sticky && toasts[0].m.includes("do not eject"), toasts[0].m);
online = true; answer = () => reply({}, 404);
await $("#btn-cancel-job").handlers.click();
check(toasts[1].kind === "err", "a 404 did not cancel either");
answer = () => reply({});
await $("#btn-cancel-job").handlers.click();
check(toasts[2].m === "Cancelling…", toasts[2].m);
""")


def test_deleting_a_disc_image_asks_in_a_dialog():
    run(NET + r"""
const outState = { items: [{ id: "a", name: "Cat", iso_name: "a.iso" }] };
let asked = null, say = false, loads = 0;
const confirmDialog = async (o) => { asked = o; return say; };
const loadOutputs = () => { loads++; };
""" + block("window.deleteItem = async", "\n};") + r"""
await window.deleteItem("a"); await window.deleteItem("a"); // a double click: two refused dialogs, nothing deleted
check(calls.length === 0 && asked.title === "Delete Disc Image?" && asked.danger, "asked, not deleted: " + calls);
say = true; await window.deleteItem("a");
check(calls[0] === "/api/outputs/a" && loads === 1, "deleted " + calls);
""")
    assert "Confirm delete?" not in JS


def test_a_list_that_cannot_be_read_does_not_look_empty():
    run(NET + r"""
const outState = { items: [] };
""" + func("loadOutputs") + r"""
answer = () => reply({ detail: "boom" }, 500);
await loadOutputs();
check($("#outputs-list").innerHTML.includes("Could not load disc images"), $("#outputs-list").innerHTML);
""")


def test_a_failed_eject_hides_command_output_and_keeps_server_sentences():
    run(func("trayFailText") + r"""
const t = trayFailText("eject", { raw: true, output: "eject: /dev/sr0: ioctl failed" });
check(t.startsWith("The tray did not open.") && !t.includes("sr0"), t);
check($("#drive-raw").textContent.includes("sr0"), "kept under Raw output");
check(trayFailText("close", { output: "Push the tray in by hand, please." }) === "Push the tray in by hand, please.", "server sentence");
""")


def test_a_lost_connection_and_a_restart_are_said():
    assert "Connection lost, retrying" in func("reconnectJob")
    assert "HoloBurn restarted during this burn" in func("reconnectJob")
    assert "Then repeat what you were doing." in (__import__("pathlib").Path(__file__).parents[1] / "app/static/index.html").read_text()


def test_burn_button_is_off_with_a_reason_when_the_burn_cannot_work():
    run("""
let appSettings = {}, siteAuth = {}, burnPending = "";
const window = globalThis;
const testBurnOn = () => dummy;
const outMedia = () => "dvd";
const cdCapacityLine = () => null;
let dummy = false;
""" + func("burnBlocker") + """
const why = (d) => { window._lastDriveInfo = d; return burnBlocker({}, dummy); };
const ok = { device_present: true, guardrail: { burn_allowed: true } };
check(why(ok) === "", why(ok));
check(why(undefined) === "Checking the drive…", why(undefined));
check(why(null).startsWith("The drive check failed"), why(null));
check(why({ device_present: false }) === "No drive found.", why({ device_present: false }));
check(why({ device_present: true, no_disc: true }).startsWith("No disc"), "no disc");
const used = { device_present: true, guardrail: { burn_allowed: false } };
check(why(used).startsWith("The disc is not blank"), why(used));
dummy = true;
check(why(used) === "", "a test burn writes nothing: " + why(used));
""")


def test_a_finished_burn_stays_in_the_drive_section():
    run("""
const line = { textContent: "", classList: { toggle: () => {} } }, head = {};
const $ = (s) => s === "#out-burn-result-text" ? line : s === "#out-burn-result" ? line : s === "#out-burn-result-title" ? head : { textContent: "a\\n[error] laser fault", addEventListener: () => {} };
""" + func("showBurnResult") + """
showBurnResult("failed", { meta: {} }, "Burn (growisofs) holo.iso @ 4x");
check(line.textContent.startsWith("Burn failed: holo.iso. [error] laser fault See the console"), line.textContent);
showBurnResult("done", { meta: { output_id: "x" } }, "Burn CD (xorriso) a.iso @ 16x");
check(head.textContent === "Your disc is ready" && line.textContent.startsWith("a.iso is burned."), line.textContent);
showBurnResult("done", { meta: {} }, "[TEST BURN] Burn (growisofs) a.iso @ 4x");
check(line.textContent === "Test burn finished: a.iso. Nothing was written to the disc.", line.textContent);
""")


def test_approve_burn_is_not_ready_for_a_written_disc():
    run("""
const isEject = () => false, mediaLabel = (x) => x;
""" + func("verdict") + """
const d = { device_present: true, is_blank: false, guardrail: { burn_allowed: false, status: "warn", title: "Disc already written" } };
const v = verdict(d, {});
check(v.ok === false && v.text === "Disc already written. Insert a blank disc.", JSON.stringify(v));
""")


def test_add_to_iso_is_off_until_an_iso_is_picked():
    run("""
const btn = { disabled: false }, out = { textContent: "", classList: { toggle: () => {} } };
const $ = (s) => ({ "#btn-mixtape-apply-iso": btn, "#mixtape-apply-reason": out, "#mixtape-target-iso": { value: "" } })[s];
let mixtapeApplyCheck = 0, mixtapeApplyInfo = null;
const mixtapeState = { cd_player: false };
const syncMixtapeApplyLabels = () => {};
""" + func("syncMixtapeApply") + """
await syncMixtapeApply();
check(btn.disabled && out.textContent === "Pick an ISO first.", btn.disabled + " " + out.textContent);
mixtapeState.cd_player = true;
await syncMixtapeApply();
check(btn.disabled && out.textContent.startsWith("Music for CD players") && out.className === "muted small", out.className + " " + out.textContent);
""")


def test_many_picked_files_are_converted_one_after_another():
    run("""
const sent = [], said = [];
const picker = { files: [{ name: "a.wav" }, { name: "b.wav" }], value: "x" };
const $ = (s) => s === "#mixtape-convert-file" ? picker : s === "#mixtape-convert-quality" ? { value: "192" } : null;
class FormData { constructor() { this.f = {}; } append(k, v) { this.f[k] = v; } }
const fetch = async (url, o) => { sent.push(o.body.f.file.name); return reply({ job_id: "j", job: { status: "done" } }); };
const convertState = { running: false };
const convertKind = () => "audio", activePresetId = () => "p", jobOver = () => true, syncConvertControls = () => {};
const loadMixtapeStaging = async () => {}, showConvertStatus = (t) => said.push(t), failReason = (e) => e.message;
""" + func("convertOne") + func("followConvertJob") + func("runMixtapeConvert") + """
await runMixtapeConvert();
check(sent.join() === "a.wav,b.wav", sent.join());
check(said.at(-1) === "Added 2 files to the Mixtape.", said.at(-1));
""")

