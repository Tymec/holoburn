"""The job console, the drive card and project names in the web UI (audit 25-1 to 25-7)."""

from jsharness import JS, block, func, run

JOBS = """
let currentJobId = null, activeEventSource = null, currentJobInfo = null;
const streams = [];
class EventSource { constructor(url) { this.url = url; this.closed = false; streams.push(this); } close() { this.closed = true; } }
const appendConsoleLine = (out, line) => { out.textContent += line + "\\n"; };
const setConsoleLastLine = () => {}, setConsoleProgress = () => {}, watchQueuePosition = () => {}, parseProgressFromLine = () => null;
const statuses = [];
const setConsoleStatus = (s) => statuses.push(s);
const finished = [];
const jobFinished = (id) => finished.push(id);
const setConsoleCollapsed = () => {}, announceJobEnd = () => {};
const setTimeout = (fn) => setImmediate(fn);
"""


def test_a_taken_name_of_64_characters_ends():
    run("""
let knownOutputSlugs = null;
""" + func("slugifyProjectName") + "\n" + func("suggestUniqueProjectName") + """
let tries = 0;
const taken = new Set(["a".repeat(64)]);
knownOutputSlugs = { has: (s) => { if (++tries > 100) process.exit(1); return taken.has(s); } };
const got = suggestUniqueProjectName("a".repeat(64));
check(slugifyProjectName(got) === "a".repeat(62) + "-2", got);
""")


def test_calibration_export_names_the_disc_type():
    run("""
const calMedia = "dvd";
class FormData { constructor() { this.f = {}; } append(k, v) { this.f[k] = v; } }
const attachJob = () => {};
const startCalStep = async (step, send) => send();
const fetch = async (url, o) => { calls.push(o.body.f.media); return reply({}); };
""" + block("const NO_ANSWER =", "\n") + func("send") + block('$("#btn-cal-export")?.addEventListener', "\n});") + """
await $("#btn-cal-export").handlers.click();
check(calls[0] === "dvd", "media sent: " + calls[0]);
""")


def test_cancel_stops_the_job_the_dialog_named():
    run("""
let currentJobId = "burn1", currentJobInfo = { kind: "burn", meta: {} };
const answer = deferred();
let asked = null;
const confirmDialog = (o) => { asked = o; return answer.promise; };
const driveDeviceHtml = () => "<code>the-drive</code>";
const fetch = async (url) => { calls.push(url); return reply({}); };
const toast = () => {};
""" + block("const NO_ANSWER =", "\n") + func("send") + "\n" + block('$("#btn-cancel-job")?.addEventListener', "\n});") + """
const done = $("#btn-cancel-job").handlers.click();
currentJobId = "build2";
answer.resolve(true);
await done;
check(calls[0] === "/api/jobs/burn1/cancel", "cancelled " + calls);
check(asked.alertHtml.includes("<code>the-drive</code>"), asked.alertHtml);
""")


def test_two_quick_attaches_leave_one_stream():
    run(JOBS + """
const refreshJobHistory = async () => {};
const fetch = async (url) => reply({ status: "running", logs: [url], log_lines: 1 });
""" + block("let attachSeq = 0;", "attachSeq = 0;") + "\n" + func("jobOver") + "\n" + func("attachJob") + """
await Promise.all([attachJob("a"), attachJob("b")]);
check(streams.length === 1 && streams[0].url.startsWith("/api/jobs/b/"), "streams " + streams.map((s) => s.url));
check($("#console-output").textContent === "/api/jobs/b\\n", $("#console-output").textContent);
""")


def test_a_dropped_stream_is_picked_up_again():
    run(JOBS + """
const refreshJobHistory = async () => {};
let status = "running";
const fetch = async () => reply({ status, logs: [], log_lines: 0 });
""" + block("let attachSeq = 0;", "attachSeq = 0;") + "\n" + func("jobOver") + "\n" + func("attachJob") + "\n" + func("reconnectJob") + """
await attachJob("a");
status = "done"; // it ended while the connection was down
streams[0].onerror();
for (let i = 0; i < 10; i++) await tick();
check(statuses.at(-1) === "done" && finished.join() === "a", statuses + " / " + finished);
""")


def test_the_stream_stays_open_until_the_records_are_written():
    run(JOBS + """
const refreshJobHistory = async () => {};
let answer = { status: "cancelled", over: false, logs: [], log_lines: 0 };
const fetch = async () => reply(answer);
""" + block("let attachSeq = 0;", "attachSeq = 0;") + "\n" + func("jobOver") + "\n" + func("attachJob") + """
await attachJob("a");
check(streams.length === 1, "a cancelled burn that still stops keeps its stream");
streams[0].onmessage({ data: JSON.stringify({ type: "status", status: "done", over: false }) });
check(!streams[0].closed && !finished.length, "closed too early");
streams[0].onmessage({ data: JSON.stringify({ type: "status", status: "done", over: true }) });
check(streams[0].closed && finished.join() === "a", "not finished: " + finished);
answer = { status: "done", over: true, logs: [], log_lines: 0 };
await attachJob("quick"); // it ended before the page attached
check(finished.join() === "a,quick", "finished " + finished);
await attachJob("old", null, true);
check(finished.join() === "a,quick" && streams.length === 1, "an old job is no news: " + finished);
""")


def test_a_page_load_shows_the_job_that_still_runs():
    start = block("  const jobs = await refreshJobHistory();", "job.title, true);\n  }\n")
    run("""
let jobs0;
const refreshJobHistory = async () => jobs0;
const attachJob = (id) => calls.push(id);
""" + func("jobOver") + "\nasync function start() {\n" + start + "}\n" + """
const done = { id: "d", status: "done", over: true }, build = { id: "g", status: "running", over: false };
const burn = { id: "b", status: "running", over: false, uses_drive: true }, queued = { id: "q", status: "queued", over: false };
for (jobs0 of [[done, build, burn], [done, queued, build], [done, queued], [done, { id: "x", status: "done", over: true }], []]) await start();
check(calls.join() === "b,g,q,d", "attached " + calls);
""")


def test_a_job_the_server_forgot_is_shown_as_lost():
    run(JOBS + """
currentJobId = "a";
const fetch = async () => reply({}, 404);
""" + func("reconnectJob") + """
await reconnectJob("a");
check(statuses.join() === "lost", "status " + statuses);
""")


def test_an_unusable_drive_clears_the_disc_panel():
    run("""
let answer;
const fetch = async () => reply(answer);
const syncDriveDeviceLabels = () => {}, loadTrayCaps = () => {}, renderBurnDrive = () => {};
const driveSetup = null;
""" + func("syncDriveCardExtras") + "\n" + func("clearDrivePanel") + "\n" + func("loadDriveInfo") + """
for (const d of [{ busy: true, device_present: true }, { device_present: false }, { device_present: true, not_answering: true }]) {
  answer = d;
  $("#drive-media").innerHTML = "Blank, ready to burn";
  await loadDriveInfo();
  check($("#drive-media").innerHTML === "" && $("#drive-media").classList.contains("hidden"), "stale panel");
}
""")


def test_live_burn_warning_is_a_template():
    assert 'currently in ${driveDeviceHtml()}."' not in JS
