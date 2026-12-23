"""App shell and Help (design audit D01, D17, X6-5): job ends are announced, the console starts closed, help search."""

from jsharness import JS, block, func, run


def test_a_job_end_says_so_and_a_build_leads_to_the_disc():
    run("""
const shown = [];
const toast = (m, kind, action) => shown.push({ m, kind, action });
const showOutput = (id) => calls.push(id);
const showBurnResult = () => {};
""" + func("announceJobEnd") + """
announceJobEnd("failed", { kind: "burn" }, "Burn x");
announceJobEnd("cancelled", { kind: "burn" }, "Burn y");
announceJobEnd("done", { kind: "burn" }, "Burn z");
announceJobEnd("done", { kind: "generate-tilt", meta: { output_dir: "d1" } }, "Tilt");
check(shown.length === 3, "toasts " + shown.length);
check(shown[0].kind === "err" && shown[0].m === "Burn x failed. Open the console for the reason.", shown[0].m);
check(shown[1].m === "Burn z finished" && !shown[1].action, shown[1].m);
check(shown[2].m === "ISO ready: Tilt" && shown[2].action.label === "Open ISOs & Burn", shown[2].m);
shown[2].action.run();
check(calls[0] === "d1", "opened " + calls);
""")


def test_the_console_starts_closed_until_opened():
    run("""
const CONSOLE_COLLAPSED_KEY = "k";
let stored = null;
const localStorage = { getItem: () => stored };
const consolePhoneQuery = { matches: false };
const setConsoleCollapsed = (c) => calls.push(c);
""" + func("applyConsoleDefault") + """
applyConsoleDefault("remember");
stored = "0"; applyConsoleDefault("remember");
stored = "1"; applyConsoleDefault("remember");
check(calls.join() === "true,false,true", calls.join());
""")


def test_help_search_looks_in_every_group_and_finds_settings():
    run("""
const HELP_VISUALS = {};
const HELP_TOPICS = {
  burn_dummy: { category: "Burning", title: "Test burn", desc: "laser off" },
  settings_default_views: { category: "Settings", title: "Views", desc: "repeats" },
  settings_rw_burn_approval: { category: "Settings", title: "Rewritable approval", desc: "ask" },
  card_tilt: { category: "Overview", title: "Tilt", desc: "images" },
};
let mock = false;
const mockMode = () => mock;
const helpToTop = () => {};
""" + block("const HELP_GROUPS = [", "\n];") + "\n" + func("helpGroup") + "\nlet helpGuideCat = 'Disc Types';\n"
        + func("renderHelpGuideTab") + """
const grid = () => $("#help-guide-grid").innerHTML;
renderHelpGuideTab();
check(grid().includes("card_tilt") && !grid().includes("rw_burn"), "one group");
$("#help-guide-search").value = "rewritable"; renderHelpGuideTab();
check(grid().includes("settings_rw_burn_approval"), "search looks everywhere");
$("#help-guide-search").value = ""; helpGuideCat = "All"; renderHelpGuideTab();
check(!grid().includes("burn_dummy") && !grid().includes("settings_default_views"), "left out");
mock = true; renderHelpGuideTab();
check(grid().includes("burn_dummy"), "mock drive keeps the test burn");
""")


def test_every_help_category_has_a_group():
    import re
    groups = block("const HELP_GROUPS = [", "\n];")
    topics = block("const HELP_TOPICS = {", "\n};")
    for category in set(re.findall(r'^    category: "([^"]+)"', topics, re.M)):
        assert f'"{category}"' in groups, category


def test_an_information_box_has_one_button():
    assert 'classList.toggle("hidden", !cancelText)' in func("confirmDialog")
    assert 'cancelText: "",' in block('$("#btn-clean-isos")?.addEventListener', "\n});")
    assert "no_test: {" not in JS
