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


# ── Models that ask for more memory than they need (P4-2) ──


def glb(gltf, binary=b""):
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    out = struct.pack("<II", len(js), 0x4E4F534A) + js
    if binary:
        out += struct.pack("<II", len(binary), 0x004E4942) + binary
    return struct.pack("<III", 0x46546C67, 2, 12 + len(out)) + out


def triangle(**accessor):
    return {
        "nodes": [{"mesh": 0}], "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [{"componentType": 5126, "type": "VEC3", "count": 3, **accessor}],
        "bufferViews": [{"buffer": 0, "byteLength": 36}], "buffers": [{"byteLength": 36}],
    }


@pytest.fixture()
def loads(monkeypatch):
    """What reaches trimesh.load."""
    import types

    seen = []
    monkeypatch.setitem(sys.modules, "trimesh", types.SimpleNamespace(load=lambda *a, **k: seen.append(a) or "scene"))
    return seen


def load(tmp_path, data, name="m.glb"):
    import gltf_pose

    (tmp_path / name).write_bytes(data)
    return gltf_pose.load_posed(tmp_path / name)


def test_a_normal_model_still_loads(tmp_path, loads):
    model = triangle(bufferView=0)
    assert load(tmp_path, glb(model, bytes(36))) == "scene"
    assert load(tmp_path, json.dumps(model).encode(), "m.gltf") == "scene"
    model["bufferViews"][0]["byteStride"] = 12
    assert load(tmp_path, glb(model, bytes(36))) == "scene"


@pytest.mark.parametrize("name", ["m.glb", "m.gltf"])
def test_a_count_without_data_cannot_ask_for_endless_memory(tmp_path, loads, name):
    model = triangle(count=10**12)
    with pytest.raises(ValueError, match="too big"):
        load(tmp_path, glb(model) if name.endswith("glb") else json.dumps(model).encode(), name)
    assert loads == []


def test_a_skinned_mesh_has_its_own_limit(tmp_path, loads):
    model = triangle(count=2_100_000)
    model["accessors"].append({"componentType": 5121, "type": "VEC4", "count": 3})
    model["nodes"][0]["skin"] = 0
    model["skins"] = [{"joints": [0]}]
    with pytest.raises(ValueError, match="animated parts"):
        load(tmp_path, glb(model))


def test_one_mesh_cannot_be_placed_without_end(tmp_path, loads):
    model = triangle(count=1_000_000)
    model["nodes"] *= 14
    with pytest.raises(ValueError, match="placed too many times"):
        load(tmp_path, glb(model))


@pytest.mark.parametrize("change", [
    {"accessors": {"count": 4}}, {"accessors": {"count": -1}}, {"accessors": {"count": True}}, {"accessors": {"count": "3"}},
    {"accessors": {"byteOffset": -4}}, {"bufferViews": {"byteStride": -12}}, {"bufferViews": {"byteStride": 4}},
    {"accessors": {"bufferView": 9}},
])
def test_data_outside_the_file_is_refused(tmp_path, loads, change):
    model = triangle(bufferView=0)
    for part, values in change.items():
        model[part][0].update(values)
    with pytest.raises(ValueError, match="damaged"):
        load(tmp_path, glb(model, bytes(36)))
    assert loads == []


def test_the_check_and_the_loader_read_the_same_json(tmp_path):
    """A second JSON part must not replace the one that was checked."""
    import gltf_pose

    first, second = triangle(), json.dumps(triangle(count=10**9)).encode()
    second += b" " * (-len(second) % 4)
    data = glb(first, bytes(36)) + struct.pack("<II", len(second), 0x4E4F534A) + second
    assert gltf_pose._read_glb(data)[0] == first


# ── Pictures (P4-3) ──


def png_header(w, h):
    """A PNG that names its size and holds no picture."""
    import zlib

    def part(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(b"")) + part(b"IEND", b"")


def test_the_limit_is_100_megapixels():
    import server
    from PIL import Image

    assert server.Image.open(io.BytesIO(png_header(10000, 10000))).size == (10000, 10000)
    with pytest.raises(Image.DecompressionBombError):
        Image.open(io.BytesIO(png_header(10001, 10000)))


def test_the_library_refuses_a_picture_that_is_too_big(client):
    before = {p.name for p in client.srv.LIBRARY_DIR.glob("*")} if client.srv.LIBRARY_DIR.exists() else set()
    r = client.post("/api/library/import", files={"file": ("big.png", png_header(12000, 11000), "image/png")})
    assert (r.status_code, "100 megapixels" in r.json()["detail"]) == (400, True), r.text
    r = client.post("/api/library/create-compound", data={"kind": "tilt_set", "name": "x"},
                    files=[("files", ("a.png", png_header(12000, 11000), "image/png"))] * 2)
    assert (r.status_code, "100 megapixels" in r.json()["detail"]) == (400, True), r.text
    left = {p.name for p in client.srv.LIBRARY_DIR.glob("item_*")} - before
    assert not left


def test_small_copies_are_upright_and_small():
    import server
    from PIL import Image

    im = Image.new("RGB", (3000, 1000), "red")
    exif = Image.Exif()
    exif[0x0112] = 6
    for fmt in ("JPEG", "PNG"):
        buf = io.BytesIO()
        im.save(buf, fmt, exif=exif)
        small = server._shrunk(Image.open(buf), 600)
        assert small.size == (200, 600)
    for mode in ("P", "1", "LA", "I;16", "CMYK"):
        assert server._shrunk(Image.new(mode, (900, 300)), 300).size == (300, 100)


def gif(path, n, size=(40, 20)):
    from PIL import Image

    frames = [Image.new("L", size, 5 * i) for i in range(n)]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=50)


def test_zoetrope_takes_evenly_spread_frames_and_limits_the_animation(tmp_path, monkeypatch):
    import server
    from fastapi import HTTPException
    from PIL import Image

    gif(tmp_path / "a.gif", 40)
    got = [f.getpixel((0, 0)) for f in server._extract_zoetrope_frames(tmp_path / "a.gif", [], 12)]
    assert got == [5 * int(i * 39 / 11) for i in range(12)]
    assert len(server._extract_zoetrope_frames(tmp_path / "a.gif", [], 60)) == 40
    Image.new("RGB", (4000, 40)).save(tmp_path / "wide.png")
    assert server._extract_zoetrope_frames(None, [tmp_path / "wide.png"], 6)[0].size == (1600, 16)
    monkeypatch.setattr(server, "ANIMATION_MAX_PIXELS", 40 * 40 * 20 - 1)
    with pytest.raises(HTTPException, match="40 frames of 40 x 20"):
        server._extract_zoetrope_frames(tmp_path / "a.gif", [], 12)


# ── Formats that cannot be read are not offered (P4-7) ──


def test_3mf_is_not_offered():
    import mesh_render

    assert ".3mf" not in mesh_render.MODEL_EXT_PRIORITY
    assert "3mf" not in (ROOT / "app/static/index.html").read_text(encoding="utf-8").lower()
    assert "3mf" not in (ROOT / "docs/wiki/Asset-Library.md").read_text(encoding="utf-8").lower()


# ── Upload limits (P4-6, P4-8) ──


def test_every_upload_route_has_the_limit_of_its_kind(client):
    import upload_limits as ul

    with_files = {
        r.path for r in client.srv.app.routes
        if getattr(r, "body_field", None) is not None and "UploadFile" in str([p.field_info.annotation for p in r.dependant.body_params])
    }
    assert len(with_files) > 10
    assert {p for p in with_files if ul.limit_for(p) == ul.DEFAULT_LIMIT} == set()
    assert ul.limit_for("/api/mixtape/staging/upload") > 25 * ul.GB > ul.limit_for("/api/library/import")
    assert ul.limit_for("/api/settings") == ul.DEFAULT_LIMIT


@pytest.mark.parametrize("announce", [True, False])
def test_a_body_over_the_limit_gets_413(client, monkeypatch, announce):
    import upload_limits as ul

    monkeypatch.setattr(ul, "LIMITS", [(re.compile("/api/presets/upload"), 100_000)])
    monkeypatch.setattr(ul, "SLACK", 0)
    head = b'--b\r\nContent-Disposition: form-data; name="file"; filename="p.json"\r\n\r\n'

    def body():
        yield head
        for _ in range(50):
            yield b" " * 10_000
        yield b"\r\n--b--\r\n"

    headers = {"Content-Type": "multipart/form-data; boundary=b"}
    if announce:
        headers["Content-Length"] = str(len(head) + 500_000 + 9)
    r = client.post("/api/presets/upload", content=body(), headers=headers)
    assert r.status_code == 413 and "too big: at most 0.1 MB" in r.json()["detail"], r.text
    r = client.post("/api/presets/upload", files={"file": ("p.json", b" " * 50_000)})
    assert r.status_code == 400, "below the limit the route answers"


def test_no_room_for_the_upload_gets_507(client, monkeypatch):
    import types
    import upload_limits as ul

    monkeypatch.setattr(ul, "CHECK_ROOM_EVERY", 1000)
    monkeypatch.setattr(ul.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=ul.FREE_RESERVE + 10_000))
    files = {"file": ("p.json", b" " * 20_000)}
    assert client.post("/api/presets/upload", files=files).status_code == 507
    assert client.post("/api/presets/upload", files={"file": ("p.json", b" " * 100)}).status_code == 400


def test_a_project_file_is_read_from_disk_not_into_memory(client, monkeypatch):
    seen = []
    real = client.srv.import_holoburn_bundle
    monkeypatch.setattr(client.srv, "import_holoburn_bundle", lambda d, lib, b, fn: seen.append(type(b)) or real(d, lib, b, fn))
    r = client.post("/api/projects/import", files={"file": ("p.holoburn", bundle({"kind": "model", "name": "u"}, lid=f"up_{uuid.uuid4().hex[:8]}"))})
    assert r.status_code == 200, r.text
    assert seen and seen[0] is not bytes
    client.delete(f"/api/library/{r.json()['project']['library_item_id']}")
    assert client.post("/api/projects/import", files={"file": ("p.holoburn", b"")}).status_code == 400


def test_a_deeply_nested_preset_gets_a_readable_400(client):
    r = client.post("/api/presets/upload", files={"file": ("deep.json", b"[" * 100_000)})
    assert r.status_code == 400 and "not valid JSON" in r.json()["detail"], r.text
