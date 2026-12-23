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
