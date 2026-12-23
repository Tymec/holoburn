"""Design findings D11, D12 and D13: Drive & Calibrate and Test Discs."""

from __future__ import annotations

import re
from pathlib import Path

from tests.jsharness import block, func, run

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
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
