"""Design findings D07, D08 and X3: controls say why they are off, and names are asked in the app."""

from __future__ import annotations

from tests.jsharness import block, func, run
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")


def test_bd_r_tilt_with_four_pictures_keeps_generate_off():
    run(
        """
        const tiltPreviewState = { images: [{}, {}, {}, {}], autoRaf: 0 };
        let kind = "bdr";
        const mediaKindForForm = () => kind;
        const why = { textContent: "", classList: { toggle() {} } };
        const btn = { dataset: { media: "dvd bdr" }, parentElement: { querySelector: () => why } };
        els.set("#form-tilt", { querySelector: () => btn });
        """
        + block("const BDR_TILT_LIMIT_TEXT", "// Nothing to switch between")
        + """
        syncTiltLimit();
        const bdr = [btn.disabled, why.textContent];
        kind = "dvd";
        syncTiltLimit();
        check(bdr[0] === true && bdr[1] === "BD-R takes at most 3 images. Pick a smaller set or a DVD preset.", "bd-r " + bdr);
        check(!btn.disabled && why.textContent === "", "dvd " + why.textContent);
        """
    )


def test_grey_shades_are_locked_on_bd_r_and_the_choice_comes_back():
    run(
        """
        let kind = "bdr";
        const mediaKindForForm = () => kind;
        const box = { checked: false, disabled: false, dataset: {} };
        const note = { closest: (s) => s === "form" ? {} : { querySelector: () => box }, textContent: "" };
        const $$ = () => [note];
        """
        + block("const SHADES_NOTE", "// The sidebar tagline")
        + """
        syncShadesNotes(); syncShadesNotes();
        const locked = [box.checked, box.disabled, note.textContent];
        kind = "dvd";
        syncShadesNotes();
        check(locked.join("|") === "true|true|Always on for BD-R.", "locked " + locked);
        check(!box.checked && !box.disabled, "restored");
        """
    )


def test_outer_ring_mixtape_shows_the_full_band_and_keeps_the_choice():
    run(
        """
        const hint = { textContent: "Full size if the artwork reaches the rim.", dataset: {} };
        const sel = { value: "compact", disabled: false, dataset: {}, parentElement: { querySelector: () => hint } };
        const form = { querySelector: (s) => s.includes("bdr_band_mode") ? sel : null };
        """
        + block("const BDR_FIELDS", "\n}\n")
        + """
        lockBdrBand(form, true); lockBdrBand(form, true);
        const locked = [sel.value, sel.disabled, bdrValues(form).bdr_band_mode, hint.textContent];
        lockBdrBand(form, false);
        check(locked.join("|") === "full|true|compact|Full disc: the Mixtape data sits on the outer ring.", "locked " + locked);
        check(sel.value === "compact" && !sel.disabled && hint.textContent === "Full size if the artwork reaches the rim.", "restored");
        """
    )


def test_the_name_dialog_returns_the_typed_name():
    run(
        """
        let confirmResolver = null, confirmAsksPin = false, confirmTextDefault = "my-project";
        $("#confirm-text").value = "  bust  ";
        const got = [];
        """
        + func("closeConfirmDialog")
        + """
        confirmResolver = (v) => got.push(v); closeConfirmDialog(true);
        $("#confirm-text").value = " "; confirmResolver = (v) => got.push(v); closeConfirmDialog(true);
        confirmResolver = (v) => got.push(v); closeConfirmDialog(false);
        check(got.join("|") === "bust|my-project|false", "got " + got);
        """
    )


def test_tilt_modal_has_led_and_the_zoetrope_needs_no_render_button():
    assert 'id="btn-modal-tilt-optical"' in HTML
    assert 'id="btn-zoe-preview"' not in HTML
    assert 'data-help="tilt_width"' in HTML and 'data-help="tilt_coverage"' in HTML
