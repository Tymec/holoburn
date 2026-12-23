"""Second audit, package S2: files from other people (.holoburn projects, models, pictures) cannot harm the app."""

import io
import json
import os
import re
import struct
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import jsharness  # noqa: E402
import projects  # noqa: E402

BAD = '"><img src=x onerror=alert(1)>'


@pytest.fixture()
def data(tmp_path):
    (tmp_path / "library").mkdir()
    return tmp_path


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


def bundle(meta, lid="asset_1", project=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.json", json.dumps({"name": "p", "library_item_id": lid, **(project or {})}))
        zf.writestr("library_asset/meta.json", meta if isinstance(meta, str) else json.dumps(meta))
        zf.writestr("library_asset/files/m.obj", "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    return buf.getvalue()


def imported_meta(data, meta):
    saved = projects.import_holoburn_bundle(data, data / "library", bundle(meta))
    return json.loads((data / "library" / saved["library_item_id"] / "meta.json").read_text())


# Every field HoloBurn writes itself, with a value it can have
GOOD_META = {
    "name": "Robot", "kind": "model", "format": "glb", "source": "sketchfab", "source_url": "https://example.com/m", "author": "A",
    "notes": "n", "original_filename": "r.glb", "sha256": "ab", "texture_sha256": "", "model_relpath": "m.obj",
    "asset_relpath": "a.png", "texture_relpath": "t.png", "left_relpath": "l.png", "right_relpath": "r.png", "depth_relpath": "d.png",
    "depth_engine": "local", "stereo_layout": "lr", "shader_mode": "unlit", "imported": True, "optimized": True, "has_colors": False,
    "has_thumb": True, "has_depth": True, "depth_invert": False, "is_splat": False, "squeezed": True, "cross_eyed": False,
    "face_count": 12, "original_face_count": 99, "splat_count": 5, "frame_count": 3, "pose_index": 0, "pose_time": 0.5,
    "front_yaw": -90.0, "front_pitch": 0.0, "front_roll": 1.5, "thumb_v": 7, "created_at": 1700000000.5, "updated_at": 1700000001.5,
    "tags": ["a", "b"], "hidden_parts": ["Body"], "frames_relpaths": ["1.png", "2.png"],
    "profiles": [{"id": "p1", "name": "P", "target_tab": "hologram", "mode": "model", "params": {"turn": 6}, "updated_at": 1.0}],
    "crop_box": {"x_min": 0.1, "x_max": 0.9, "y_min": 0.0, "y_max": 1.0, "z_min": 0.0, "z_max": 1.0},
}


def test_every_known_field_survives_the_import(data):
    meta = imported_meta(data, GOOD_META)
    assert meta == {"id": "asset_1", **GOOD_META}


def test_every_field_the_server_writes_is_known():
    src = (ROOT / "app/server.py").read_text(encoding="utf-8")
    body = src[src.index("def _ingest_library_file("):src.index("async def save_library_profile(")]
    written = set(re.findall(r'\b(?:meta|cur|m)\["([a-z_0-9]+)"\] = ', body))
    assert "depth_relpath" in written and "thumb_v" in written
    assert written - set(GOOD_META) - {"burn_outcomes"} == set()  # burn_outcomes is only in the answer, never saved


def test_wrong_types_are_dropped(data):
    meta = imported_meta(data, {
        "name": 5, "kind": "model", "tags": "text", "profiles": {"length": BAD}, "thumb_v": BAD, "created_at": "2026",
        "updated_at": [1], "face_count": {"a": 1}, "frame_count": True, "hidden_parts": 3, "crop_box": "x", "has_thumb": BAD,
        "builtin": True, "seed_version": 999, "something_else": BAD, "source_url": "javascript:alert(1)",
    })
    assert BAD not in json.dumps(meta)
    assert set(meta) == {"id", "name", "kind", "profiles", "created_at", "source_url"}
    assert meta["name"] == "Imported asset" and meta["profiles"] == [] and meta["created_at"] > 1e9 and meta["source_url"] == ""


@pytest.mark.parametrize("meta", [
    '{"face_count": NaN}', '{"profiles": [{"params": {"a": 1e999}}]}', '{"name": "\\ud800"}', '{"kind": "<b>"}',
])
def test_values_no_answer_can_hold_are_refused(data, meta):
    with pytest.raises(ValueError, match="Nothing was imported"):
        projects.import_holoburn_bundle(data, data / "library", bundle(meta))
    assert list((data / "library").iterdir()) == []


def test_a_bundled_sample_opens_with_the_sample_that_is_here(data):
    here = data / "library" / "sample_1"
    here.mkdir()
    (here / "meta.json").write_text('{"id": "sample_1", "builtin": true}')
    saved = projects.import_holoburn_bundle(data, data / "library", bundle({"kind": "model", "builtin": True}, lid="sample_1"))
    assert saved["library_item_id"] == "sample_1"
    assert json.loads((here / "meta.json").read_text())["builtin"] is True  # the one here is left alone


def test_the_library_lists_a_damaged_item(client):
    lid = f"odd-{uuid.uuid4().hex[:8]}"
    d = client.srv.LIBRARY_DIR / lid
    d.mkdir(parents=True)
    try:
        (d / "meta.json").write_text(json.dumps({"id": lid, "name": 4, "created_at": "2026"}))
        r = client.get("/api/library")
        assert r.status_code == 200 and lid in [i["id"] for i in r.json()["items"]]
    finally:
        (d / "meta.json").unlink()
        d.rmdir()


def test_projects_list_with_odd_dates_and_the_thumbnail_address(data):
    for name, stamp in (("a", "2026"), ("b", 5), ("c", None)):
        p = data / "projects" / name
        p.mkdir(parents=True)
        (p / "project.json").write_text(json.dumps({"id": name, "updated_at": stamp, "library_item_id": "x1"}))
    (data / "library" / "x1").mkdir()
    (data / "library" / "x1" / "meta.json").write_text("{}")
    (data / "library" / "x1" / "thumb.png").write_bytes(b"x")
    items = projects.list_projects(data, data / "library")
    assert items[0]["id"] == "b" and len(items) == 3
    assert {i["thumbnail_url"] for i in items} == {"/api/library/x1/thumb"}


@pytest.mark.parametrize("name,box", [("renderLibraryGrid", "#lib-grid"), ("renderLibraryPickerGrid", "#lib-picker-grid")])
def test_cards_never_show_imported_fields_as_html(name, box):
    item = {"id": "a", "name": BAD, "kind": "model", "has_thumb": True, "thumb_v": BAD, "updated_at": BAD,
            "profiles": {"length": BAD}, "face_count": BAD, "format": 7, "source": 8, "source_url": 9, "author": BAD}
    items = json.dumps([item, {**item, "kind": BAD, "face_count": 0, "frame_count": BAD, "has_thumb": False, "format": BAD}])
    jsharness.run(
        jsharness.func("escapeHtml") + jsharness.func("isSketchfabItem") + jsharness.func("getLibraryKindBadge") + jsharness.func(name)
        + f"const libState = {{ query: '', kind: 'all', items: {items} }}; const matchesLibraryFilter = () => true;\n"
        + f"{name}(libState.items);\n"
        + f"const html = $('{box}').innerHTML;\n"
        + "check(html.includes('lib-card'), 'cards are drawn');\n"
        + "check(!html.toLowerCase().includes('<img src=x'), 'a field was shown as HTML: ' + html);"
    )


def test_a_source_link_is_only_a_web_address():
    assert '/^https?:\\/\\//i.test(item.source_url || "") ? `<a class="lib-source-link"' in jsharness.JS


def test_the_mock_drive_page_escapes_scenario_text():
    html = (ROOT / "app/mock_drive/static/mock.html").read_text(encoding="utf-8")
    script = html[html.index("const esc ="):html.index("const tag =")]
    jsharness.run(script + "check(esc('<b a=\"1\">\\'&') === '&#60;b a=&#34;1&#34;&#62;&#39;&#38;', esc('<b>')); check(esc(null) === '', 'null');")
    for raw in ("${V.device}", "${drv.tray}", "${slot.type}, ${slot.state}, ${slot.mid || \"no MID\"}`}", "${k}</strong>", "${disc.type}", "${disc.label}", '${V.scenario ||'):
        assert raw not in html.replace("esc(`${drv.slot}: ${slot.type}, ${slot.state}, ${slot.mid || \"no MID\"}`)", ""), raw
