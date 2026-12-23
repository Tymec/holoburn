"""Library ids and paths from imported files stay inside the library, and an archive cannot fill the disk."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mesh_render  # noqa: E402
import projects  # noqa: E402

TRIANGLE = "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"


def zipped(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items() if isinstance(members, dict) else members:
            zf.writestr(name, data if isinstance(data, (str, bytes)) else json.dumps(data))
    return buf.getvalue()


def files_in(root: Path):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


@pytest.fixture()
def data(tmp_path):
    (tmp_path / "library").mkdir()
    (tmp_path / "site_auth.json").write_text("SECRET")
    return tmp_path


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


@pytest.fixture()
def item(client):
    """A library item with one good model file, next to a file that no item may reach."""
    lid = f"unsafe-{uuid.uuid4().hex[:8]}"
    d = client.srv.LIBRARY_DIR / lid
    (d / "files").mkdir(parents=True)
    (d / "files" / "m.obj").write_text(TRIANGLE)
    (d / "files-private.txt").write_text("SECRET")
    meta = {"id": lid, "name": "T", "kind": "model", "format": "obj", "model_relpath": "m.obj"}
    (d / "meta.json").write_text(json.dumps(meta))
    yield d
    shutil.rmtree(d, ignore_errors=True)


# ───────────────────────── project bundles ─────────────────────────


@pytest.mark.parametrize("lid", ["../..", "..", ".", "/etc", "a/b", "a\\b", "x\ny"])
def test_a_project_cannot_name_a_folder_outside_the_library(data, lid):
    lib = data / "library"
    with pytest.raises(ValueError, match="Invalid library item ID"):
        projects.save_project(data, lib, {"name": "p", "library_item_id": lid})
    with pytest.raises(ValueError, match="Invalid library item ID"):
        projects.import_holoburn_bundle(data, lib, zipped({"project.json": {"name": "p", "library_item_id": "a/" + lid}}))
    assert files_in(data / "projects") == []
    # A project saved by an older version: nothing outside the library is exported.
    out = projects.build_holoburn_bundle(data, lib, {"name": "p", "library_item_id": lid})
    assert zipfile.ZipFile(io.BytesIO(out)).namelist() == ["project.json"]


def test_export_skips_links_out_of_the_asset(data):
    d = data / "library" / "item1"
    d.mkdir()
    (d / "meta.json").write_text("{}")
    (d / "link").symlink_to(data / "site_auth.json")
    out = projects.build_holoburn_bundle(data, data / "library", {"library_item_id": "item1"})
    assert zipfile.ZipFile(io.BytesIO(out)).namelist() == ["project.json", "library_asset/meta.json"]


def bundle(meta=None, lid="asset_1", extra=()):
    return zipped([("project.json", {"name": "p", "library_item_id": lid}),
                   ("library_asset/meta.json", meta if meta is not None else {"id": "old", "model_relpath": "m.obj", "frames_relpaths": ["a/1.png"]}),
                   ("library_asset/files/m.obj", TRIANGLE), *extra])


def test_a_good_bundle_still_imports(data):
    saved = projects.import_holoburn_bundle(data, data / "library", bundle(lid="a.b", extra=[("thumb.png", b"PNG")]))
    lid = saved["library_item_id"]
    assert lid.startswith("imp_") and saved["has_thumbnail"]
    assert files_in(data / "library") == [lid, f"{lid}/files", f"{lid}/files/m.obj", f"{lid}/meta.json"]
    assert json.loads((data / "library" / lid / "meta.json").read_text())["id"] == lid
    again = projects.import_holoburn_bundle(data, data / "library", bundle(lid=lid))  # the asset is there already
    assert again["library_item_id"] == lid and again["id"] != saved["id"]


BAD_BUNDLES = {
    "model path": (bundle({"model_relpath": "../../../site_auth.json"}), "outside its own folder"),
    "absolute path": (bundle({"texture_relpath": "/etc/passwd"}), "outside its own folder"),
    "frame path": (bundle({"frames_relpaths": ["ok.png", "../x"]}), "outside its own folder"),
    "not a path": (bundle({"depth_relpath": {"a": 1}}), "outside its own folder"),
    "second meta.json": (bundle(extra=[("library_asset/./meta.json", {"model_relpath": "../x"})]), "outside its own folder"),
    "meta is a list": (bundle([1]), "damaged meta.json"),
    "meta is not JSON": (bundle("{"), "damaged"),
    "member path": (bundle(extra=[("library_asset/../../evil", "x")]), "unsafe path"),
    "absolute member": (bundle(extra=[("library_asset//evil", "x")]), "unsafe path"),
    "deep JSON": (zipped({"project.json": "[" * 200_000}), "damaged"),
    "not UTF-8": (zipped({"project.json": b"\xff\xfe{"}), "damaged"),
    "not a zip": (b"PK but no zip", "Not a valid"),
}


@pytest.mark.parametrize("name", BAD_BUNDLES)
def test_a_bad_bundle_is_refused_and_leaves_nothing(data, name):
    raw, message = BAD_BUNDLES[name]
    with pytest.raises(ValueError, match=message):
        projects.import_holoburn_bundle(data, data / "library", raw)
    assert files_in(data / "library") == [] and not list((data / "projects").glob("*/*"))


def test_a_damaged_bundle_is_refused(data):
    raw = bytearray(bundle())
    at = raw.index(b"library_asset/files/m.obj") + len("library_asset/files/m.obj")
    raw[at:at + 12] = b"\xff" * 12
    shaders = []
    with pytest.raises(ValueError, match="damaged or cannot be read"):
        projects.import_holoburn_bundle(data, data / "library", bytes(raw), shaders.append)
    assert files_in(data / "library") == [] and shaders == []


def test_bundle_limits(data, monkeypatch):
    monkeypatch.setattr(mesh_render, "ARCHIVE_MAX_BYTES", 10_000)
    with pytest.raises(ValueError, match="too big"):
        projects.import_holoburn_bundle(data, data / "library", bundle(extra=[("library_asset/files/big", bytes(20_000))]))
    monkeypatch.setattr(mesh_render, "ARCHIVE_MAX_FILES", 2)
    with pytest.raises(ValueError, match="too many files"):
        projects.import_holoburn_bundle(data, data / "library", bundle())
    monkeypatch.setattr(projects, "_BUNDLE_JSON_MAX", 5)
    with pytest.raises(ValueError, match="project.json in this project file is too big"):
        projects.import_holoburn_bundle(data, data / "library", zipped({"project.json": {"name": "long"}}))
    assert files_in(data / "library") == []


def test_project_routes_say_what_is_wrong(client):
    r = client.post("/api/projects/import", files={"file": ("p.holoburn", BAD_BUNDLES["model path"][0])})
    assert r.status_code == 400 and "outside its own folder" in r.json()["detail"]
    pid = client.post("/api/projects", json={"name": "unsafe-ids"}).json()["project"]["id"]
    try:
        assert client.post("/api/projects", json={"name": "x", "library_item_id": "../.."}).status_code == 400
        assert client.patch(f"/api/projects/{pid}", json={"library_item_id": "../.."}).status_code == 400
        assert client.patch(f"/api/projects/{pid}", json={"name": "unsafe-ids-2"}).status_code == 200
    finally:
        client.delete(f"/api/projects/{pid}")


# ───────────────────────── paths in the meta.json of a library item ─────────────────────────


def set_meta(d: Path, **kw):
    meta = {**json.loads((d / "meta.json").read_text()), **kw}
    (d / "meta.json").write_text(json.dumps(meta))


# "../files-private.txt" also starts with the text of the files folder's path
@pytest.mark.parametrize("rel", ["../meta.json", "../files-private.txt", "/etc/hostname", "..", "."])
def test_library_paths_stay_in_the_item(client, item, rel):
    from fastapi import HTTPException

    srv, lid = client.srv, item.name
    with pytest.raises(HTTPException) as exc:
        srv._resolve_library_subfile(lid, rel)
    assert exc.value.status_code == 404
    set_meta(item, texture_relpath=rel, parts_checked=True)
    assert srv._resolve_library_asset(lid)[2] is None
    set_meta(item, model_relpath=rel)
    with pytest.raises(HTTPException) as exc:
        srv._resolve_library_asset(lid)
    assert exc.value.status_code == 404
    set_meta(item, model_relpath="m.obj", texture_relpath=None)
    assert srv._resolve_library_asset(lid)[1].name == "m.obj"


def test_deleting_a_depth_map_deletes_nothing_else(client, item):
    set_meta(item, depth_relpath="../files-private.txt")
    assert client.delete(f"/api/library/{item.name}/depth").status_code == 200
    assert (item / "files-private.txt").exists()
    (item / "files" / "depth.png").write_text("x")
    set_meta(item, depth_relpath="depth.png")
    assert client.delete(f"/api/library/{item.name}/depth").status_code == 200
    assert not (item / "files" / "depth.png").exists()


# ───────────────────────── model archives ─────────────────────────


def refused(tmp_path, raw, message):
    z = tmp_path / "a.zip"
    z.write_bytes(raw)
    with pytest.raises(Exception, match=message):
        mesh_render.extract_model_archive(z, tmp_path / "out")
    assert files_in(tmp_path) == ["a.zip"]


def test_model_archive_limits(tmp_path, monkeypatch):
    assert (mesh_render.ARCHIVE_MAX_BYTES, mesh_render.ARCHIVE_MAX_FILES) == (1024 ** 3, 5000)
    monkeypatch.setattr(mesh_render, "ARCHIVE_MAX_BYTES", 100_000)
    monkeypatch.setattr(mesh_render, "ARCHIVE_MAX_FILES", 6)
    refused(tmp_path, zipped({"m.obj": TRIANGLE, "big.bin": bytes(200_000)}), "too big")
    refused(tmp_path, zipped({f"{i}.obj": TRIANGLE for i in range(7)}), "too many files")
    # The limit covers the archives inside the archive too.
    inner = zipped({"m.obj": TRIANGLE, "big.bin": bytes(60_000)})
    refused(tmp_path, zipped({"1.zip": inner, "2.zip": inner}), "too big")
    refused(tmp_path, zipped({"1.zip": zipped({f"{i}.obj": TRIANGLE for i in range(6)})}), "too many files")
    refused(tmp_path, b"no zip", "not a zip file")


def test_the_real_size_counts(tmp_path, monkeypatch):
    raw = zipped({"m.obj": TRIANGLE + "#" * 50_000})
    z = tmp_path / "a.zip"
    z.write_bytes(raw)
    monkeypatch.setattr(mesh_render, "ARCHIVE_MAX_BYTES", 10_000)
    monkeypatch.setattr(mesh_render.ArchiveLimit, "open", lambda self, zf: zf.infolist())  # as if the stated size were fine
    with pytest.raises(ValueError, match="too big"):
        mesh_render.extract_model_archive(z, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_model_archive_members_stay_inside(tmp_path):
    z = tmp_path / "a.zip"
    z.write_bytes(zipped({"ok/m.obj": TRIANGLE, "../out-evil/x.obj": "x", "/abs.obj": "x"}))
    model, _, info = mesh_render.extract_model_archive(z, tmp_path / "out")
    assert model.name == "m.obj" and info["file_count"] == 1
    assert files_in(tmp_path) == ["a.zip", "out", "out/ok", "out/ok/m.obj"]


def test_library_import_refuses_a_big_archive(client, monkeypatch):
    monkeypatch.setattr(mesh_render, "ARCHIVE_MAX_BYTES", 1000)
    before = files_in(client.srv.LIBRARY_DIR)
    r = client.post("/api/library/import", files={"file": ("m.zip", zipped({"m.obj": TRIANGLE, "b.bin": bytes(5000)}))})
    assert r.status_code == 400 and "too big" in r.json()["detail"]
    assert files_in(client.srv.LIBRARY_DIR) == before


def test_generate_refuses_a_big_archive_and_drops_the_upload(client, monkeypatch):
    monkeypatch.setattr(mesh_render, "ARCHIVE_MAX_BYTES", 1000)
    srv = client.srv
    before = files_in(srv.UPLOADS_DIR), files_in(srv.OUTPUTS_DIR)
    r = client.post("/api/generate/hologram", data={"name": "zip-bomb", "mode": "model"},
                    files={"model_file": ("m.zip", zipped({"m.obj": TRIANGLE, "b.bin": bytes(5000)}))})
    assert r.status_code == 400 and "too big" in r.json()["detail"]
    assert (files_in(srv.UPLOADS_DIR), files_in(srv.OUTPUTS_DIR)) == before
