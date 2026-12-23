"""Audit scope 20: repeating UVs, user textures, tint factors, alpha cut-outs and archive parts."""

import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

trimesh = pytest.importorskip("trimesh")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import mesh_render  # noqa: E402

QUAD = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
FACES = np.array([[0, 1, 2], [0, 2, 3]])
UNIT = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=float)


def quad(uv, material, shift=0.0):
    mesh = trimesh.Trimesh(vertices=QUAD + [shift, 0, 0], faces=FACES, process=False)
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    return mesh


def pbr(**kw):
    return trimesh.visual.material.PBRMaterial(**kw)


def red_green():
    """Left half red, right half green."""
    a = np.zeros((64, 64, 3), np.uint8)
    a[:, :32, 0] = 255
    a[:, 32:, 1] = 255
    return Image.fromarray(a)


def texel(mesh, u, v):
    img = np.asarray(mesh.visual.material.image.convert("RGBA"))
    h, w = img.shape[:2]
    return img[int(round((1 - v) * (h - 1))), int(round(u * (w - 1)))]


def test_repeating_uvs_repeat_the_texture():
    scene = trimesh.Scene()
    scene.add_geometry(quad(UNIT * 4, pbr(baseColorTexture=red_green())), geom_name="floor")
    flat = mesh_render.flatten_textured_scene(scene)
    uv = flat.visual.uv
    (u0, v0), (u1, _), (_, v2) = uv[0], uv[1], uv[2]
    assert u1 - u0 > 0.9 and v2 - v0 > 0.9
    # Four repeats across: red, green, red, green, ...
    colours = [texel(flat, u0 + (u1 - u0) * (i + 0.5) / 8, v0 + (v2 - v0) * 0.5) for i in range(8)]
    assert [int(np.argmax(c[:3])) for c in colours] == [0, 1] * 4


def test_uvs_across_the_edge_are_not_folded_back():
    shift, span = mesh_render._uv_repeats(np.array([[0.9, 0.5], [1.1, 0.5]]))
    assert shift.tolist() == [0.0, 0.0] and span.tolist() == [2, 1]


def test_texture_tint_is_converted_from_linear():
    scene = trimesh.Scene()
    white = Image.new("RGB", (32, 32), (255, 255, 255))
    scene.add_geometry(quad(UNIT, pbr(baseColorTexture=white, baseColorFactor=[51, 51, 51, 255])), geom_name="a")
    flat = mesh_render.flatten_textured_scene(scene)
    assert texel(flat, 0.5, 0.5)[0] == pytest.approx(0.4845 * 255, abs=2)


def test_a_users_texture_uses_the_models_own_uvs(tmp_path):
    scene = trimesh.Scene()
    for i, name in enumerate(("a", "b")):
        scene.add_geometry(quad(UNIT, pbr(baseColorFactor=[200, 100, 50, 255]), shift=2.0 * i), geom_name=name)
    model = tmp_path / "m.glb"
    scene.export(model)
    picture = tmp_path / "t.png"
    red_green().save(picture)
    for mesh in (
        mesh_render.load_mesh_with_texture(model, texture_path=picture, work_dir=tmp_path),
        mesh_render.load_mesh_and_structure(model, texture_path=picture, work_dir=tmp_path)[0],
    ):
        uv = np.asarray(mesh.visual.uv)
        assert len(uv) == 8
        assert np.ptp(uv[:4], axis=0).min() > 0.9 and np.ptp(uv[4:], axis=0).min() > 0.9


def test_alpha_cut_outs_are_dropped_from_burn_frames():
    a = np.full((64, 64, 4), 255, np.uint8)
    a[:, 32:, 3] = 0  # right half see-through
    scene = trimesh.Scene()
    scene.add_geometry(quad(UNIT, pbr(baseColorTexture=Image.fromarray(a), alphaMode="MASK")), geom_name="leaf")
    flat = mesh_render.flatten_textured_scene(scene)
    cut = mesh_render._cut_alpha_faces(flat)
    centres = cut.triangles_center
    assert centres[:, 0].max() < 0.55
    assert cut.area == pytest.approx(0.5, abs=0.05)
    assert cut.vertices[:, 0].max() == pytest.approx(1.0)  # framing unchanged
    assert mesh_render.extract_vertex_colors(cut) is not None


def stl_zip(path, count, broken=0):
    one = trimesh.Trimesh(vertices=QUAD, faces=FACES, process=False).export(file_type="stl")
    with zipfile.ZipFile(path, "w") as z:
        for i in range(count):
            z.writestr(f"part{i:03d}.stl", one)
        for i in range(broken):
            z.writestr(f"bad{i}.stl", b"solid nothing\nfacet normal x\n\xff\xfe broken")
    return path


def test_too_many_parts_are_refused(tmp_path):
    zipped = stl_zip(tmp_path / "many.zip", mesh_render.MAX_MERGE_PARTS + 6)
    with pytest.raises(ValueError, match="70 model parts"):
        mesh_render.extract_model_archive(zipped, tmp_path / "out")


def test_an_unreadable_part_is_refused(tmp_path, monkeypatch):
    zipped = stl_zip(tmp_path / "bad.zip", 2)
    load = mesh_render._load_part

    def flaky(p):
        if p.name == "part001.stl":
            raise ValueError("broken")
        return load(p)

    monkeypatch.setattr(mesh_render, "_load_part", flaky)
    with pytest.raises(ValueError, match="1 of 2 model parts cannot be read: part001.stl"):
        mesh_render.extract_model_archive(zipped, tmp_path / "out")
