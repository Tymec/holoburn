"""Audit 2026-12-23, package C: Asset Library data loss, imports and picture loading."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402


def _png_bytes(size=(16, 16), color=(9, 9, 9)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _item(kind="model", files=None, **meta):
    item_id = "audit" + uuid.uuid4().hex[:8]
    files_dir = server._library_item_dir(item_id) / "files"
    files_dir.mkdir(parents=True)
    files = files or ({"model.glb": b"original"} if kind == "model" else {"picture.png": _png_bytes()})
    for name, data in files.items():
        (files_dir / name).write_bytes(data)
    key = "model_relpath" if kind == "model" else "asset_relpath"
    server._save_library_meta(item_id, {"id": item_id, "kind": kind, "name": "before", "tags": [], key: next(iter(files)), **meta})
    return item_id


def _meta(item_id):
    return json.loads((server._library_item_dir(item_id) / "meta.json").read_text())


def _rename(item_id, name="renamed"):
    """An edit that lands while slow work runs (on its own event loop: the stubs run in a worker thread)."""
    asyncio.run(server.update_library_item(item_id, {"name": name}))


def _delete(item_id):
    asyncio.run(server.delete_library_item(item_id))


@pytest.fixture
def mesh(monkeypatch):
    """Stand in for trimesh: `during` runs while the thumbnail or the new model is being made."""
    hooks = SimpleNamespace(during=lambda: None, fail_thumb=False, animations=[])
    fake = SimpleNamespace(faces=[0] * 10, vertices=[0] * 10)

    def thumb(_mesh, out, **kw):
        hooks.during()
        if hooks.fail_thumb:
            raise RuntimeError("no GL here")
        Path(out).parent.mkdir(parents=True, exist_ok=True)  # like the real renderer
        Path(out).write_bytes(_png_bytes())

    def optimize(_mesh, out, **kw):
        Path(out).write_bytes(b"smaller")
        return fake, 100, 10

    monkeypatch.setattr(server, "load_mesh_with_texture", lambda *a, **k: fake)
    monkeypatch.setattr(server, "load_mesh_and_structure", lambda *a, **k: (fake, {"animations": hooks.animations}))
    monkeypatch.setattr(server, "optimize_mesh_to_glb", optimize)
    monkeypatch.setattr(server, "render_mesh_thumbnail", thumb)
    monkeypatch.setattr(server, "extract_vertex_colors", lambda m: None)
    return hooks


def test_edit_during_thumbnail_render_is_kept(mesh):
    item_id = _item()
    mesh.during = lambda: _rename(item_id)
    server._refresh_model_thumb(item_id)
    meta = _meta(item_id)
    assert meta["name"] == "renamed"
    assert meta["face_count"] == 10 and meta["thumb_v"] == server.THUMB_VERSION


def test_item_deleted_during_thumbnail_render_stays_deleted(mesh):
    item_id = _item()
    mesh.during = lambda: _delete(item_id)
    server._refresh_model_thumb(item_id)
    assert not server._library_item_dir(item_id).exists()


def test_turned_during_thumbnail_render_is_drawn_again(mesh, monkeypatch):
    item_id = _item()
    again = []
    monkeypatch.setattr(server, "_enqueue_model_thumb_refresh", again.append)
    mesh.during = lambda: server._update_library_meta(item_id, lambda m: m.update(front_yaw=90.0))
    server._refresh_model_thumb(item_id)
    assert _meta(item_id)["front_yaw"] == 90.0 and _meta(item_id)["thumb_v"] == 0
    assert again == [item_id]


@pytest.mark.parametrize("meanwhile", ["rename", "delete"])
def test_depth_generation_keeps_edits_and_deletion(monkeypatch, meanwhile):
    item_id = _item("image")

    def estimate(*a, **k):
        _rename(item_id) if meanwhile == "rename" else _delete(item_id)
        return _png_bytes(), "local", False

    monkeypatch.setattr(server, "estimate_depth_map", estimate)
    run = lambda: asyncio.run(server.generate_library_depth(item_id, engine="local", invert=False))
    if meanwhile == "delete":
        with pytest.raises(server.HTTPException) as gone:
            run()
        assert gone.value.status_code == 404
        assert not server._library_item_dir(item_id).exists()
    else:
        run()
        assert _meta(item_id)["name"] == "renamed" and _meta(item_id)["has_depth"]


def test_meta_json_is_never_left_half_written(monkeypatch):
    item_id = _item("image")
    real = Path.write_text

    def disk_full(self, data, *a, **k):
        real(self, data[: len(data) // 2], *a, **k)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", disk_full)
    with pytest.raises(OSError):
        _rename(item_id)
    monkeypatch.undo()
    assert _meta(item_id)["name"] == "before"
    assert list(server._library_item_dir(item_id).glob("*.tmp")) == []


def _optimize(item_id, payload=None):
    return asyncio.run(server.optimize_library_item(item_id, payload))


def test_optimize_keeps_the_new_model_when_the_thumbnail_fails(mesh):
    item_id = _item()
    mesh.fail_thumb = True
    _optimize(item_id)
    meta = _meta(item_id)
    files = server._library_item_dir(item_id) / "files"
    assert meta["model_relpath"] == "optimized.glb" and meta["thumb_v"] == 0
    assert (files / "optimized.glb").read_bytes() == b"smaller" and not (files / "model.glb").exists()


def test_optimize_that_cannot_be_recorded_keeps_the_old_model(mesh, monkeypatch):
    item_id = _item()

    def no_room(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(server, "_save_library_meta", no_room)
    with pytest.raises(server.HTTPException):
        _optimize(item_id)
    assert (server._library_item_dir(item_id) / "files" / "model.glb").read_bytes() == b"original"
    assert _meta(item_id)["model_relpath"] == "model.glb"


def test_optimize_keeps_a_rename_made_while_it_ran(mesh):
    item_id = _item()
    mesh.during = lambda: _rename(item_id)
    _optimize(item_id)
    assert _meta(item_id)["name"] == "renamed" and _meta(item_id)["optimized"]


def test_optimize_replaces_nothing_when_the_model_was_turned_meanwhile(mesh, monkeypatch):
    item_id = _item()
    real = server.optimize_mesh_to_glb

    def turn(*a, **k):
        server._update_library_meta(item_id, lambda m: m.update(front_yaw=90.0))
        return real(*a, **k)

    monkeypatch.setattr(server, "optimize_mesh_to_glb", turn)
    with pytest.raises(server.HTTPException) as busy:
        _optimize(item_id)
    assert busy.value.status_code == 409
    files = server._library_item_dir(item_id) / "files"
    assert sorted(p.name for p in files.iterdir()) == ["model.glb"]
    assert _meta(item_id)["front_yaw"] == 90.0


def test_optimize_says_what_it_removed(mesh):
    mesh.animations = [{"index": 0, "name": "walk"}]
    reply = _optimize(_item(hidden_parts=["hat"]), {"drop_animation": True})
    assert "animation" in reply["warning"] and "hidden parts" in reply["warning"]
    mesh.animations = []
    assert _optimize(_item())["warning"] == ""


# ── Pictures ────────────────────────────────────────────────────────────────


def _gray16(path, size=(8, 4), value=0x4040):
    Image.new("I;16", size, value).save(path, "PNG")
    return path


def _sideways(path, size=(40, 30)):
    """A phone photo: stored landscape, EXIF says turn it upright (portrait)."""
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", size, (200, 10, 10)).save(path, "JPEG", exif=exif)
    return path


def _upload(name, data):
    return server.UploadFile(filename=name, file=io.BytesIO(data))


def test_16_bit_greys_are_scaled_not_clipped(tmp_path):
    import art_layout
    import bluray

    src = _gray16(tmp_path / "deep.png")
    out = art_layout.compose(src, tmp_path / "art.png", canvas_mm=120, width=100, move_x=0, move_y=0,
                             rotate=0, repeat="none", count=1, gap=0, shades=False)
    with Image.open(out) as im:
        assert im.getpixel((im.width // 2, im.height // 2)) == 0x40  # 25 % grey, not white
    assert bluray.load_grayscale_view(src)[0, 0] == pytest.approx(0x40 / 255, abs=0.01)
    item_id = _item("image")
    asyncio.run(server.attach_library_depth(item_id, depth_file=_upload("d.png", src.read_bytes()), source_library_item_id=None))
    with Image.open(server._library_item_dir(item_id) / "files" / "depth.png") as im:
        assert im.getpixel((0, 0)) == 0x40


def test_engine_gets_an_upright_copy_and_the_original_is_kept(tmp_path):
    src = _sideways(tmp_path / "photo.jpg")
    before = src.read_bytes()
    out = server._engine_picture(src, tmp_path / "up", "img")
    with Image.open(out) as im:
        assert im.size == (30, 40)
    assert out != src and src.read_bytes() == before
    plain = tmp_path / "plain.png"
    plain.write_bytes(_png_bytes())
    assert server._engine_picture(plain, tmp_path / "up", "depth") == plain


def test_compound_sets_and_thumbnails_are_upright_and_in_natural_order(tmp_path):
    photo = _sideways(tmp_path / "p.jpg").read_bytes()
    files = [_upload("view10.png", _png_bytes(color=(0, 0, 255))), _upload("view2.jpg", photo)]
    item = asyncio.run(server.create_compound_library_item(
        kind="frames", name="set", tags="", notes="", stereo_layout="sbs", squeezed=False, cross_eyed=False,
        fps=8.0, source_item_ids="", files=files, left_file=None, right_file=None, sbs_file=None,
    ))["item"]
    with Image.open(server._library_item_dir(item["id"]) / "files" / "frame_1.png") as im:
        assert im.size == (30, 40)  # view2 first, and turned upright
    assert server._make_media_thumbnail(tmp_path / "p.jpg", tmp_path / "t.png")
    with Image.open(tmp_path / "t.png") as im:
        assert im.getpixel((128, 4))[0] > 150 and im.getpixel((4, 128))[0] < 50


def test_zoetrope_frames_keep_transparency_dark_and_turn_upright(tmp_path):
    clear = tmp_path / "clear.png"
    Image.new("RGBA", (20, 20), (255, 255, 255, 0)).save(clear)
    frames = server._extract_zoetrope_frames(None, [clear, _sideways(tmp_path / "p.jpg")], 6)
    assert frames[0].getpixel((5, 5)) == 0
    assert frames[1].size == (30, 40)


def test_uploads_with_the_same_name_keep_their_own_files(tmp_path):
    a = asyncio.run(server.save_upload(_upload("左.png", b"L"), tmp_path))
    b = asyncio.run(server.save_upload(_upload("右.png", b"R"), tmp_path))
    assert a != b and a.read_bytes() == b"L" and b.read_bytes() == b"R"


@pytest.mark.parametrize("name", ["broken.png", "broken.mp4"])
def test_corrupt_media_is_refused_and_leaves_nothing(tmp_path, name):
    src = tmp_path / name
    src.write_bytes(b"<html>404 Not Found</html>" + uuid.uuid4().bytes)
    before = set(server.LIBRARY_DIR.glob("*"))
    with pytest.raises(server.HTTPException) as bad:
        server._ingest_library_file(src, name)
    assert bad.value.status_code == 400
    assert set(server.LIBRARY_DIR.glob("*")) == before


# ── Slow work stays off the event loop ──────────────────────────────────────


def _off_loop(seen):
    """Note whether this call runs on a thread without a running event loop."""
    try:
        asyncio.get_running_loop()
        seen.append(False)
    except RuntimeError:
        seen.append(True)


def _spy(monkeypatch, name, seen):
    real = getattr(server, name)

    def spy(*a, **k):
        _off_loop(seen)
        return real(*a, **k)

    monkeypatch.setattr(server, name, spy)


def _client():
    from fastapi.testclient import TestClient

    return TestClient(server.app)


def test_import_compound_and_zoetrope_run_in_threads(monkeypatch):
    seen: list[bool] = []
    for name in ("_file_sha256", "_make_media_thumbnail", "_extract_zoetrope_frames", "_compose_zoetrope_disc"):
        _spy(monkeypatch, name, seen)
    client = _client()
    color = tuple(uuid.uuid4().bytes[:3])
    assert client.post("/api/library/import", files={"file": ("a.png", _png_bytes(color=color))}).status_code == 200
    frames = [("files", (f"{i}.png", _png_bytes(color=color))) for i in (1, 2)]
    r = client.post("/api/library/create-compound", data={"kind": "frames"}, files=frames)
    assert r.status_code == 200, r.text
    r = client.post("/api/preview/zoetrope", files=[("frame_files", f[1]) for f in frames])
    assert r.status_code == 200, r.text
    assert len(seen) >= 4 and all(seen), seen


def test_the_same_file_imported_twice_at_once_makes_one_item(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    src = tmp_path / "twin.png"
    src.write_bytes(_png_bytes(color=tuple(uuid.uuid4().bytes[:3])))
    real = server._make_media_thumbnail

    def slow(*a, **k):
        import time

        time.sleep(0.2)
        return real(*a, **k)

    monkeypatch.setattr(server, "_make_media_thumbnail", slow)
    with ThreadPoolExecutor(2) as pool:
        items = list(pool.map(lambda _: server._ingest_library_file(src, "twin.png"), range(2)))
    assert items[0]["id"] == items[1]["id"]


def test_dvd_export_reads_results_off_the_event_loop_and_times_out(monkeypatch):
    seen: list[bool] = []

    def geo(_names):
        _off_loop(seen)
        raise server.subprocess.TimeoutExpired("disc-probe", 60)

    async def no_disc():
        return "", "", False

    monkeypatch.setattr(server, "_dvd_geo_for_export", geo)
    monkeypatch.setattr(server, "_disc_in_drive_media", no_disc)
    with pytest.raises(server.HTTPException) as slow:
        asyncio.run(server.calibrate_export(preset_name="t", sectors=None, quadratic=False, media="dvd", geo_runs=None))
    assert slow.value.status_code == 500 and seen == [True]


# ── Depth engine, depth polarity, Optimize warning ──────────────────────────


def test_each_depth_engine_has_its_own_cache(tmp_path, monkeypatch):
    import depth_ai
    import numpy as np

    ran = []
    monkeypatch.setattr(depth_ai, "_infer_local", lambda im, *a, **k: ran.append("local") or np.zeros((4, 4), np.float32))
    monkeypatch.setattr(depth_ai, "_infer_hf_api", lambda *a, **k: ran.append("hf_api") or np.ones((4, 4), np.float32))
    picture = _png_bytes(color=tuple(uuid.uuid4().bytes[:3]))
    item = tmp_path / "item"
    item.mkdir()
    got = [depth_ai.estimate_depth_map(picture, tmp_path, engine=e, library_item_dir=item)[1:] for e in ("local", "hf_api", "local")]
    assert got == [("local", False), ("hf_api", False), ("local", True)]
    assert ran == ["local", "hf_api"]


@pytest.mark.parametrize("stored, sent, inverted", [(True, None, True), (True, False, False), (False, None, False)])
def test_generate_takes_the_assets_depth_polarity_unless_told(monkeypatch, stored, sent, inverted):
    item_id = _item("image", depth_relpath="depth.png", depth_invert=stored)
    (server._library_item_dir(item_id) / "files" / "depth.png").write_bytes(_png_bytes())
    seen = {}

    def start(kind, title, cmd, *a, **k):
        seen["cmd"] = cmd
        return SimpleNamespace(id="j", title=title, to_dict=lambda: {"id": "j"})

    monkeypatch.setattr(server, "start_job", start)
    data = {"mode": "depth", "library_item_id": item_id, "name": f"inv-{item_id}", "no_test": "true"}
    if sent is not None:
        data["invert_depth"] = str(sent).lower()
    r = _client().post("/api/generate/hologram", data=data)
    assert "cmd" in seen, r.text
    assert ("--invert-depth" in seen["cmd"]) is inverted


def test_the_studio_always_says_whether_depth_is_inverted():
    js = (Path(server.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    submit = js[js.index('$("#form-hologram")?.addEventListener("submit"'):]
    submit = submit[:submit.index("\n});")]
    assert 'fd.set("invert_depth", fd.has("invert_depth") ? "true" : "false")' in submit
