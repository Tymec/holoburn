"""Design review, package U2: Projects, Asset Library, asset inspector and the pickers."""

import io
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import jsharness  # noqa: E402


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


def test_a_rename_keeps_the_project_date(client):
    made = client.post("/api/projects", json={"name": "before", "kind": "hologram"}).json()["project"]
    try:
        client.srv.time.sleep(0.02)
        renamed = client.patch(f"/api/projects/{made['id']}", json={"name": "after"}).json()["project"]
        assert renamed["name"] == "after" and renamed["updated_at"] == made["updated_at"]
    finally:
        client.delete(f"/api/projects/{made['id']}")


def test_a_compound_asset_keeps_its_author(client):
    from PIL import Image

    def png(colour):
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), colour).save(buf, "PNG")
        return buf.getvalue()

    r = client.post("/api/library/create-compound", data={"kind": "tilt_set", "name": "u2", "author": " Ada "},
                    files=[("files", ("a.png", png("red"), "image/png")), ("files", ("b.png", png("blue"), "image/png"))])
    assert r.status_code == 200, r.text
    item = r.json().get("item") or r.json()
    try:
        assert item["author"] == "Ada"
    finally:
        client.delete(f"/api/library/{item['id']}")


def test_settings_can_only_be_saved_on_the_asset_the_hologram_tab_holds():
    jsharness.run(
        jsharness.func("syncLibProfileAdd")
        + "const libState = {}; const libLoadsInto3D = () => true;\n"
        + "$('#lib-profiles-panel').closest = () => $('.lib-isec-profiles');\n"
        + "$('#holo-library-item-id').value = 'b';\n"
        + "syncLibProfileAdd({ id: 'a', profiles: [] });\n"
        + "check($('#btn-lib-save-current-profile').disabled, 'save is off for another asset');\n"
        + "check($('#lib-profile-save-reason').textContent.includes('load this asset'), 'the reason is shown');\n"
        + "syncLibProfileAdd({ id: 'b', profiles: [] });\n"
        + "check(!$('#btn-lib-save-current-profile').disabled, 'save is on for the loaded asset');"
    )


def test_an_uploaded_depth_map_is_not_replaced_without_asking():
    jsharness.run(
        jsharness.func("confirmDepthReplace")
        + "const confirmDialog = async (o) => { calls.push(o.title); return false; };\n"
        + "check(await confirmDepthReplace({ has_depth: true, depth_engine: 'custom' }) === false, 'cancel keeps it');\n"
        + "check(calls.length === 1, 'asked once');\n"
        + "check(await confirmDepthReplace({ has_depth: true, depth_engine: 'model' }) === true && calls.length === 1, 'no question');"
    )


def test_a_failed_library_load_offers_retry_and_keeps_loaded_cards():
    jsharness.run(
        jsharness.func("showLibraryLoadError")
        + "const libState = { items: [] };\n"
        + "showLibraryLoadError(); check($('#lib-grid').innerHTML.includes('data-lib-retry'), 'retry');\n"
        + "$('#lib-grid').innerHTML = 'cards'; libState.items = [1];\n"
        + "showLibraryLoadError(); check($('#lib-grid').innerHTML === 'cards', 'kept');"
    )


def test_a_picker_search_with_no_hit_does_not_claim_the_library_is_empty():
    jsharness.run(
        "const GO_ICON = '';\n" + jsharness.func("pickerNoMatchHtml") + jsharness.func("renderLibraryPickerGrid")
        + "renderLibraryPickerGrid([], 'robot');\n"
        + "let html = $('#lib-picker-grid').innerHTML;\n"
        + "check(html.includes('No matches for \"robot\"') && html.includes('data-clear-search'), html);\n"
        + "check(!html.includes('Import'), 'no import advice on a search');\n"
        + "renderLibraryPickerGrid([]);\n"
        + "html = $('#lib-picker-grid').innerHTML;\n"
        + "check(html.includes('data-picker-import') && !html.includes('No matches'), html);"
    )


def shader_state(edited):
    return (
        "const _shaderLibState = { edited: %s, dirty: %s, isNew: false, selectedId: 'x' };\n" % (edited, edited)
        + "const confirmDialog = async (o) => { calls.push(o.title); return false; };\n"
    )


def test_unsaved_shader_edits_are_not_dropped_without_asking():
    jsharness.run(
        jsharness.func("confirmDiscardShaderEdits") + jsharness.func("requestCloseShaderLibrary")
        + shader_state("true") + "const closeShaderLibraryModal = () => calls.push('closed');\n"
        + "await requestCloseShaderLibrary();\n"
        + "check(calls.join() === 'Discard Shader Changes?', 'kept open: ' + calls);\n"
        + "_shaderLibState.edited = false; calls.length = 0;\n"
        + "await requestCloseShaderLibrary();\n"
        + "check(calls.join() === 'closed', 'closes without a question: ' + calls);"
    )


@pytest.mark.parametrize("builtin,edited,label", [
    ("true", "false", "Apply to Model"),
    ("true", "true", "Save as Custom & Apply"),
    ("false", "true", "Update Preset & Apply"),
])
def test_the_apply_button_says_what_it_will_do(builtin, edited, label):
    jsharness.run(
        jsharness.func("syncShaderApplyLabel") + shader_state(edited)
        + f"const getShaderEntry = () => ({{ builtin: {builtin} }});\n"
        + f"syncShaderApplyLabel(); check($('#btn-shader-lib-apply').textContent === '{label}', $('#btn-shader-lib-apply').textContent);"
    )
