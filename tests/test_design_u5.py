"""Design findings D11, D12 and D13: Drive & Calibrate and Test Discs."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from tests.jsharness import block, func, run

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
sys.path.insert(0, str(STATIC.parent))
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")


def _form(form_id: str) -> str:
    start = HTML.index(f'<form id="{form_id}"')
    return HTML[start:HTML.index("</form>", start)]


def test_the_grating_test_disc_is_dvd_only_and_says_where_to_go():
    card = _form("form-test-patches")
    assert 'data-media="dvd" data-bdr-why="DVD-R only. For BD-R, use Rainbow Diffraction Test Disc."' in card
    assert 'data-help="card_grating"' in card and 'data-help="card_difftest"' not in card
    run(
        """
        let kind = "bdr";
        const cdContext = () => null, cdWhyShort = () => "cd", mediaKindForForm = () => kind;
        const syncShadesNotes = () => {}, syncCdContrast = () => {};
        const why = { textContent: "", classList: { toggle() {} } };
        const btn = { dataset: { media: "dvd", bdrWhy: "Use Rainbow." }, closest: () => null, parentElement: { querySelector: () => why } };
        const $$ = () => [btn];
        """
        + func("syncMediaButtons")
        + """
        syncMediaButtons();
        check(btn.disabled && why.textContent === "Use Rainbow.", "bd-r " + why.textContent);
        kind = "dvd";
        syncMediaButtons();
        check(!btn.disabled && why.textContent === "", "dvd " + why.textContent);
        """
    )


def test_every_test_disc_card_says_when_to_use_it_and_how_to_read_it():
    for form_id in ("form-test-patches", "form-difftest", "form-tracktest", "form-dirtest"):
        card = _form(form_id)
        assert "How to Read the Disc" in card and card.index("How to Read the Disc") > card.index('type="submit"'), form_id
    assert "Use it once for each new kind of blank." in _form("form-difftest")
    assert "Experimental." in _form("form-tracktest") and "Experimental." in _form("form-dirtest")


def test_ring_legends_are_not_cut_off():
    rule = re.search(r"\.spec-desc \{([^}]*)\}", CSS).group(1)
    assert "ellipsis" not in rule
    assert "nowrap" not in re.search(r"\n\.spec-item \{([^}]*)\}", CSS).group(1)


def test_a_distance_preset_keeps_a_typed_name():
    run(
        """
        const handlers = {};
        const btns = ["close-macro", "far-gallery"].map((p, i) => ({ dataset: { testPreset: p, dist: ["25", "60"][i] }, addEventListener: (_, fn) => { handlers[p] = fn; } }));
        const $$ = () => btns;
        const name = $("#test-patches-name"), dist = $("#test-patches-distance");
        dist.dispatchEvent = () => {};
        const syncTestPresetCards = () => {}, refreshDuplicateNameWarnings = () => {};
        """
        + block("const TEST_PRESET_NAMES", "function syncTestPresetCards").removesuffix("function syncTestPresetCards")
        + """
        name.value = "my disc"; handlers["close-macro"]();
        check(name.value === "my disc" && dist.value === "25", "typed " + name.value);
        name.value = "test-classic-vs-ladder"; handlers["far-gallery"]();
        check(name.value === "test-gallery-60cm", "built-in " + name.value);
        """
    )


def test_a_timing_run_is_recorded_with_its_batch_and_disc_type(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import server

    monkeypatch.setattr(server, "CALIB_DIR", tmp_path)
    results = tmp_path / "results"
    (results / "timing-old").mkdir(parents=True)
    job = SimpleNamespace(kind="calibrate-timing", status="done", meta={"batch_id": "B1", "media": "dvd"})
    before = server._geo_run_names(server._run_prefix(job))
    (results / "timing-new").mkdir()
    server._record_geo_runs(job, before)
    runs = {r["name"]: r for r in asyncio.run(server.calibrate_status())["timing_runs"]}
    assert (runs["timing-new"]["batch_id"], runs["timing-new"]["media"], runs["timing-new"]["status"]) == ("B1", "dvd", "done")
    assert runs["timing-old"]["batch_id"] is None
    server._rename_geo_run_batch("B1", "B2")
    assert server._geo_run_record(results / "timing-new")["batch_id"] == "B2"


def test_the_wizard_counts_only_this_batch_and_disc_type():
    run(
        """
        const activeBatchData = { id: "B1", history: [{ id: 1, iso_name: "random.iso", outcome: "calibration" }, { id: 2, iso_name: "random.iso", outcome: "void" },
          { id: 3, iso_name: "random-cd.iso", outcome: "calibration" }] };
        let calMedia = "dvd", calRedoOpen = false, calRedoBase = null;
        const activeBatchMedia = () => "dvd";
        const CAL_ISO_NAMES = { dvd: "random.iso", cd: "random-cd.iso", bdr: "random-bd.iso" };
        """
        + func("calRunsFor") + "\n" + func("calBurnEntries")
        + """
        const r = (name, batch_id, media, status) => ({ name, batch_id, media, status });
        const ids = calRunsFor([r("a", "B1", "dvd", "done"), r("b", "B2", "dvd", "done"), r("c", "B1", "cd", "done"),
          r("d", "B1", "dvd", "failed"), r("e")]).map((x) => x.name).join();
        check(ids === "a", ids);
        check(calBurnEntries().map((x) => x.id).join() === "1", "burns");
        calRedoOpen = true; calRedoBase = new Set(["a", 1]);
        check(!calRunsFor([r("a", "B1", "dvd", "done")]).length && !calBurnEntries().length, "redo starts over");
        """
    )


def test_a_failed_step_says_so_on_its_card():
    run(
        """
        let calMedia = "dvd";
        let calRun = { step: "4", media: "dvd", status: "failed", error: "drive gave up." };
        const CAL_STEP_STATUS = { 4: "#cal-geo-status" };
        const calBusy = () => calRun.status === "running";
        """
        + func("setCalStatus")
        + """
        setCalStatus("4", "");
        const el = $("#cal-geo-status");
        check(el.textContent === "Failed: drive gave up. Try again." && el.classList.contains("bad"), el.textContent);
        calRun.status = "running"; setCalStatus("4", "");
        check(el.textContent.startsWith("Running") && !el.classList.contains("bad"), el.textContent);
        """
    )


def test_deleting_a_preset_names_what_it_affects():
    run(
        """
        const presetsById = new Map();
        const appSettings = { default_preset: "mine" };
        """
        + func("presetDeleteDetails")
        + """
        const text = presetDeleteDetails("mine", [{ id: "B1", calibrated: true, calibrated_preset: "mine" }, { id: "B2", calibrated: true, calibrated_preset: "other" }]);
        check(text.includes("Batch B1") && !text.includes("B2") && text.includes("default goes back to dvd-5-120mm"), text);
        """
    )


def test_presets_table_keeps_its_columns_on_a_phone():
    assert not re.search(r"\.preset-table (th|td)\b(:nth-child\(\w+\))?\s*\{\s*display:\s*none", CSS)


def test_drive_setup_does_not_show_the_tray_tests_twice():
    run(
        """
        window._lastDriveInfo = { device_present: true };
        let driveSetup = { state: "needs_setup" };
        """
        + func("syncDriveCardExtras")
        + """
        syncDriveCardExtras();
        check($("#tray-caps").classList.contains("hidden"), "duplicate");
        driveSetup = { state: "done" }; syncDriveCardExtras();
        check(!$("#tray-caps").classList.contains("hidden"), "shown");
        """
    )
