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
os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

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


def test_cd_presets_carry_radii():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        body = c.get("/api/presets").json()
        cds = [p for p in (body if isinstance(body, list) else body["presets"]) if p.get("media_type") == "cd"]
    assert cds
    for p in cds:
        assert 0 < p["inner_radius_mm"] < p["outer_radius_mm"] < 60
