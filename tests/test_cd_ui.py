"""The CD parts of the web UI (docs/specs/cd-support.md section 5, package E): the HTML marks which controls a CD cannot use,
app.js has the helpers that act on those marks, and the server pieces the UI relies on (burn speed rules, preset radii)."""

import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")


@pytest.mark.parametrize("tab", ["hologram", "tilt"])
def test_3d_tabs_are_marked_not_for_cd(tab):
    m = re.search(rf'<button[^>]*data-tab="{tab}"[^>]*>', HTML)
    assert m and 'data-media="dvd bdr"' in m.group(0)
    assert "data-media-sub" in HTML  # the visible "Not for CD" text beside the tab label


def test_2d_tabs_stay_open_for_cd():
    for tab in ("art2d", "zoetrope", "mixtape"):
        m = re.search(rf'<button[^>]*data-tab="{tab}"[^>]*>', HTML)
        assert m and "data-media" not in m.group(0)


def test_notices_and_test_buttons_carry_the_kind():
    for which in ("hologram", "tilt", "tests"):
        assert f'data-media-notice="{which}"' in HTML
    assert len(re.findall(r'<button[^>]*data-media="dvd"[^>]*type="submit"|<button[^>]*type="submit"[^>]*data-media="dvd"', HTML)) >= 2
    assert "data-dvd-only" not in HTML


def test_batch_forms_offer_the_cd_kind():
    for field in ("batch-new-media", "batch-in-media"):
        assert f'id="{field}"' in HTML
    assert '<option value="cd">CD-R</option>' in HTML


def test_app_js_helpers_exist():
    for name in ("function syncMediaKind", "function syncMediaButtons", "function cdContext", "function cdBandOf"):
        assert name in JS
    assert '"__calibration_random_cd__"' in JS
    assert 'type === "CD-R" ? "cd"' in JS


def test_node_parses_app_js():
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    subprocess.run([node, "--check", str(ROOT / "app/static/app.js")], check=True)


def test_burn_params_cd_aware():
    import mcp_burn
    import server

    assert mcp_burn.burn_params(server, 40, "growisofs", None)[0] == 16
    spd, eng, _ = mcp_burn.burn_params(server, 40, "growisofs", None, cd=True)
    assert (spd, eng) == (40, "xorriso")
    assert mcp_burn.burn_params(server, 99, None, None, cd=True)[0] == 52
    assert mcp_burn._is_cd_burn(mcp_burn.CD_CALIBRATION_ID, None)
    assert not mcp_burn._is_cd_burn("__calibration_random__", "dvd")


def test_burn_params_of_the_calibration_discs(monkeypatch):
    import mcp_burn
    import server

    monkeypatch.setattr(server, "_load_settings", lambda: {"burn_speed": 8, "cal_burn_speed": 4})

    def speed(iso_id, asked=None):
        return mcp_burn.burn_params(server, asked, None, None, iso_id=iso_id)[0]

    assert speed("__calibration_random__") == 4 and speed(server.CALIBRATION_RANDOM_BD) == 2
    assert speed(server.CALIBRATION_RANDOM_CD) == 1  # the burn raises it to the drive's lowest CD speed
    assert speed("__calibration_random__", 6) == 6 and speed("a-disc") == 8


def test_cd_presets_carry_radii():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        body = c.get("/api/presets").json()
        cds = [p for p in (body if isinstance(body, list) else body["presets"]) if p.get("media_type") == "cd"]
    assert cds
    for p in cds:
        assert 0 < p["inner_radius_mm"] < p["outer_radius_mm"] < 60


# --- the browser audit of the CD screens: texts that still said DVD on a CD ---


def test_mixtape_apply_on_a_cd_image_says_rebuild():
    assert 'data-media="${escapeHtml(it.media_type' in JS  # the ISO picker knows which image is a CD
    assert "function mixtapeApplyDialog(cd, inPlace" in JS
    body = JS[JS.index("function mixtapeApplyDialog"):JS.index("function syncMixtapeApplyLabels")]
    cd_part = body[: body.index("return {\n      title: inPlace ? \"Splice")]
    assert "Rebuild with Mixtape" in cd_part and "keeps its disc ID" in cd_part and "new disc ID" in cd_part
    assert "GiB" not in cd_part and "temporary copy" not in cd_part and "Splice" not in cd_part
    assert 'cd ? "Rebuild with Mixtape" : "Add to ISO"' in JS
    assert 'id="mixtape-splice-inplace-label"' in HTML


def test_calibration_wizard_texts_are_cd_aware():
    for ident in ("cal-intro-hint", "cal-geo-hint", "cal-export-hint", "cal-sectors-label"):
        assert f'id="{ident}"' in HTML
    body = JS[JS.index("function applyCalMedia"):JS.index("function renderBdrCalResult")]
    assert "CD-R batch has a slightly different" in body and "e.g. 359846" in body and "capacity (ATIP)" in body
    assert "Measures how the track of the calibration CD is wound" in body  # no DVD ladder numbers carried over to CD
    regen = JS[JS.index('$("#btn-cal-random")?.addEventListener'):JS.index('$("#btn-cal-burn")?.addEventListener')]
    assert "random_cd_iso_size" in regen and "random-cd.iso" in regen and "~700 MB" in regen


def test_burn_step_counts_a_burned_calibration_disc():
    assert 'cd: "random-cd.iso"' in JS and 'dvd: "random.iso"' in JS and "h.iso_name === CAL_ISO_NAMES[calMedia]" in JS


def test_active_burn_config_shows_xorriso_for_a_cd():
    body = JS[JS.index("function renderActiveBurnDl"):JS.index("function updateActiveBurnSummary")]
    assert 'burnEngineFor(cd ? "cd"' in body and "effectiveCdSpeed(picked)" in body
    assert "renderActiveBurnDl();" in JS[JS.index("function renderBurnTarget"):JS.index("function renderBurnDrive")]  # a pick in the list updates it


def test_new_batch_form_swaps_defaults_without_overwriting_edits():
    m = re.search(r"const BATCH_NEW_DEFAULTS = \{(.*?)\n\};", JS, re.S)
    assert m and "CD-R spindle" in m.group(1) and 'total: "10"' in m.group(1) and 'total: "25"' in m.group(1)
    assert "name.value === prev.name" in JS and "total.value === prev.total" in JS


def test_grey_shades_note_follows_the_disc_kind():
    assert "data-shades-note" in HTML
    assert "(DVD, experimental; BD-R always has them; on CD it makes 4 tone levels, greys, instead of 2, black and white)" not in HTML
    assert "function syncShadesNotes" in JS and "syncShadesNotes();" in JS[JS.index("function syncMediaButtons"):JS.index("function syncMediaKind")]
    assert "4 tone levels" in JS[JS.index("const SHADES_NOTE"):JS.index("function syncShadesNotes")]


def test_mixtape_says_picture_not_hologram_on_a_cd():
    assert "function mixtapeIsCd" in JS
    assert 'mixtapeIsCd() ? "PICTURE ZONE" : "HOLOGRAM ZONE"' in JS
    assert '"Tight Picture Band"' in JS and "Picture Band" in JS
    for ident in ("mixtape-kpi-holo-title", "mixtape-player-note"):
        assert f'id="{ident}"' in HTML
    assert "Not an audio CD" in JS


def test_cd_batch_has_no_bad_hologram_button():
    assert '"+1 Bad Picture"' in JS


def test_cd_contrast_note_and_mixtape_words_follow_rebuilt_preset_menus():
    # the menus are rebuilt after syncMediaKind ran: the notes must be re-derived from the final selection (syncMediaButtons)
    body = JS[JS.index("function syncMediaButtons"):JS.index("function syncMediaKind")]
    assert "syncCdContrast();" in body and "syncMixtapeKindText" in body
    assert "[data-cd-contrast]" not in JS[JS.index("function syncMediaKind"):JS.index('$$("[data-goto-tab]")')]


def test_calibration_wizard_follows_the_batch_when_the_drive_is_empty():
    body = JS[JS.index("function applyCalMedia"):JS.index("const setTxt")]
    assert "else if (activeBatchData) calMedia = activeBatchMedia();" in body
