"""Second audit, package S3: what may stand on the engine's command line and travel to the render worker, presets that keep
their file, model conversion and frame names, safe writes, log limits. No engine, worker or drive runs here."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_parallax import api, build, corner_png, png  # noqa: E402,F401

import render_worker  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PICS = [("image1", png(corner_png(), "a.png")), ("image2", png(corner_png(), "b.png"))]


@pytest.fixture()
def secret(tmp_path):
    p = tmp_path / "secret.json"
    p.write_text("{}")
    return p


# ── P7-1, P7-5: gratings and preset ──


@pytest.mark.parametrize("field, value", [("gratings", "{s}"), ("gratings", "{s},{s}"), ("gratings", "--out=/x"), ("gratings", "92,"),
                                          ("preset", "{s}"), ("preset", "--overwrite"), ("preset", "../settings"), ("preset", "a,b")])
def test_a_tilt_build_refuses_paths_and_options(api, secret, field, value):  # noqa: F811
    before = set(api.srv.OUTPUTS_DIR.glob("*")) if api.srv.OUTPUTS_DIR.is_dir() else set()
    r = api.post("/api/generate/tilt", data={"name": "s3-tilt", field: value.format(s=secret)}, files=PICS)
    assert r.status_code == 400, r.text
    assert api.jobs == [] and (set(api.srv.OUTPUTS_DIR.glob("*")) if api.srv.OUTPUTS_DIR.is_dir() else set()) == before


@pytest.mark.parametrize("route, field", [("hologram", "image_file"), ("tilt", "image1"), ("diffraction-test", ""), ("art2d", "image_file"),
                                          ("zoetrope", "strip_file")])
def test_every_builder_checks_the_preset_id(api, secret, route, field):  # noqa: F811
    files = [(field, png(corner_png(), "a.png"))] if field else []
    r = api.post(f"/api/generate/{route}", data={"name": "s3", "preset": str(secret)}, files=files)
    assert r.status_code == 400 and "preset id" in r.text and api.jobs == [], r.text


def test_the_usual_gratings_and_presets_still_work(api):  # noqa: F811
    cmd = build(api, "tilt", PICS, gratings=" 92, B9 ", preset="dvd-5-120mm")
    assert cmd[cmd.index("--gratings") + 1] == "92,B9"
    for ok in ("file:my.preset:Verbatim 16x/8x", "bdr-25-htl", "calibrated-ABC_1"):
        assert api.srv.PRESET_ID_RE.fullmatch(ok), ok


def test_only_file_flags_inside_our_folders_are_uploaded(tmp_path, secret):
    root = tmp_path / "uploads"
    root.mkdir()
    pic, comma = root / "a.png", root / "a,b.png"
    pic.write_bytes(b"x"), comma.write_bytes(b"x")
    base = ["holostudio3d", "tilt-image", "--out", "/o/x.iso"]
    argv, uploads, _ = render_worker._plan([*base, "--image1", str(pic), "--image2", str(comma)], 0, (root,))
    assert [p for p, _ in uploads] == [pic, comma]
    for extra in (["--gratings", str(secret)], ["--preset", str(secret)], ["--image1", str(secret)], ["--frames", f"{pic},{secret}"]):
        with pytest.raises(ValueError):
            render_worker._plan([*base, *extra], 0, (root,))
    (root / "link.png").symlink_to(secret)
    with pytest.raises(ValueError):
        render_worker._plan([*base, "--image1", str(root / "link.png")], 0, (root,))


# ── P7-2: a preset keeps its file ──


@pytest.fixture()
def presets(api, tmp_path, monkeypatch):  # noqa: F811
    srv = api.srv
    folder = tmp_path / "presets"
    folder.mkdir()
    monkeypatch.setattr(srv, "PRESETS_DIR", folder)
    monkeypatch.setattr(srv, "PRESET_META_FILE", tmp_path / "preset_meta.json")
    monkeypatch.setattr(srv, "JOBS", {})
    return folder


FLAT = {"name": "Mine", "innerRadiusMm": 24.0, "outerRadiusMm": 58.0, "totalSectors": 2298496, "trackPitchUm": 0.74}


def export_job(srv, folder):
    job = srv.Job(id="e1", kind="calibrate-export", title="Export", cmd=["x"], cwd=".", status="running", started_at=1.0,
                  meta={"preset_file": str(folder / "newcal.json")}, _publish=folder / "newcal.json")
    srv._part_path(job._publish).write_text('{"from": "export"}')
    srv.JOBS[job.id] = job
    return job


def test_no_preset_takes_the_name_of_a_running_export(api, presets):  # noqa: F811
    (presets / "mine.json").write_text(json.dumps(FLAT))
    job = export_job(api.srv, presets)
    r = api.post("/api/presets/rename", data={"preset_id": "mine", "new_name": "newcal"})
    assert r.status_code == 409 and (presets / "mine.json").is_file()
    doc = {"schemaVersion": 4, "cdPresets": [], "bluRayPresets": [], "dvdPresets": [
        {"id": "x", "displayName": "X", "totalSectors": 2298496, "usableSectors": 2298496, "innerRadiusMm": 24.0, "outerRadiusMm": 58.0,
         "channelBitLengthNm": 133.3, "pitchLinear": 0.0, "pitchQuadratic": 0.0, "pitchCubic": 0.0}]}
    r = api.post("/api/presets/upload", files={"file": ("newcal.json", json.dumps(doc), "application/json")})
    assert r.status_code == 409, r.text
    job.status = "done"
    api.srv._settle_output(job)
    assert json.loads((presets / "newcal.json").read_text()) == {"from": "export"}


def test_an_export_never_replaces_a_preset_that_got_its_name(api, presets):  # noqa: F811
    job = export_job(api.srv, presets)
    (presets / "newcal.json").write_text('{"mine": 1}')
    job.status = "done"
    api.srv._settle_output(job)
    assert json.loads((presets / "newcal.json").read_text()) == {"mine": 1}
    assert json.loads((presets / "newcal-2.json").read_text()) == {"from": "export"}
    assert job.meta["preset_file"] == str(presets / "newcal-2.json")


def test_a_measured_bd_preset_is_never_written_over_another(tmp_path):
    import bdr_calibration as bc

    bc.save_preset({"a": 1}, tmp_path, "p")
    with pytest.raises(FileExistsError):
        bc.save_preset({"b": 1}, tmp_path, "p")
    assert json.loads((tmp_path / "p.json").read_text()) == {"a": 1}


# ── P7-3, P7-4: conversion and frame names ──


def test_a_converted_model_goes_into_the_build_folder(api, tmp_path, monkeypatch):  # noqa: F811
    class Mesh:
        def export(self, path):
            assert api.srv.MESH_WORK_LOCK.locked()
            Path(path).write_text("CONVERTED")

    monkeypatch.setitem(sys.modules, "trimesh", types.SimpleNamespace(load=lambda *a, **k: Mesh()))
    item, work = tmp_path / "item", tmp_path / "work"
    item.mkdir()
    (item / "a.ply").write_text("ply"), (item / "a.obj").write_text("ORIGINAL")
    out = api.srv.maybe_convert_model(item / "a.ply", work)
    assert out == work / "model.obj" and out.read_text() == "CONVERTED" and (item / "a.obj").read_text() == "ORIGINAL"
    assert api.srv.maybe_convert_model(item / "a.obj", work) == item / "a.obj"


def test_a_comma_in_a_frame_name_does_not_split_the_list(api, tmp_path, monkeypatch):  # noqa: F811
    files = []
    for n in ("view,1.png", "view 2.png"):
        corner_png().save(tmp_path / n)
        files.append(tmp_path / n)
    monkeypatch.setattr(api.srv, "_load_library_meta", lambda lid: {"id": lid, "kind": "frames", "name": "x", "frames_relpaths": [f.name for f in files]})
    monkeypatch.setattr(api.srv, "_resolve_library_subfile", lambda lid, rel: tmp_path / rel)
    cmd = build(api, "hologram", mode="frames", library_item_id="item1")
    frames = cmd[cmd.index("--frames") + 1].split(",")
    assert len(frames) == 2 and all(Path(f).is_file() for f in frames)
    assert Path(frames[0]).read_bytes() == files[0].read_bytes()


def test_an_uploads_suffix_is_cleaned(api):  # noqa: F811
    cmd = build(api, "hologram", [("frame_files", png(corner_png(), n)) for n in ("a.p,ng", "b.png")], mode="frames")
    frames = cmd[cmd.index("--frames") + 1].split(",")
    assert [Path(f).name for f in frames] == ["a.png", "b.png"]


# ── P9-2: a full disk keeps the old file ──


@pytest.fixture()
def full_disk(monkeypatch):
    """Every write of JSON text stops half way."""
    real_text, real_dumps = Path.write_text, json.dumps

    def write_text(self, data, *a, **k):
        real_text(self, data[:10], *a, **k)
        raise OSError(28, "No space left on device")

    def on():
        monkeypatch.setattr(Path, "write_text", write_text)
        monkeypatch.setattr(render_worker.os, "replace", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))

    assert real_dumps({}) == "{}"
    return on


def test_a_project_survives_a_failed_save(tmp_path, full_disk):
    import projects

    p = projects.save_project(tmp_path, tmp_path, {"name": "keep me", "kind": "hologram", "notes": "one"})
    full_disk()
    with pytest.raises(OSError):
        projects.save_project(tmp_path, tmp_path, {**p, "notes": "two"})
    assert projects.load_project(tmp_path, p["id"])["notes"] == "one"
    assert [f.name for f in (tmp_path / "projects" / p["id"]).iterdir()] == ["project.json"]


def test_an_outputs_meta_survives_a_failed_change(api, tmp_path, full_disk):  # noqa: F811
    (tmp_path / "meta.json").write_text('{"name": "x"}')
    full_disk()
    api.srv._set_output_meta(tmp_path, a=1)
    api.srv._set_output_disc_id(tmp_path, "ID1")
    assert json.loads((tmp_path / "meta.json").read_text()) == {"name": "x"}


# ── P9-3, P9-4, P9-5 ──


def test_the_userscript_button_needs_a_real_click():
    text = (ROOT / "app/static/holoburn-sketchfab.user.js").read_text()
    assert "importCurrentModel(btn)" in text
    assert all("event.isTrusted" in ln for ln in text.splitlines() if "importCurrentModel(btn)" in ln and "function" not in ln)
    version = text.split("// @version", 1)[1].split()[0]
    assert f'SCRIPT_VERSION = "{version}"' in text
    assert f'LATEST_USERSCRIPT_VERSION = "{version}"' in (ROOT / "app/static/app.js").read_text()


@pytest.mark.parametrize("name", ["docker-compose.yaml", "docker-compose.nodrive.yaml"])
def test_the_container_log_is_limited(name):
    text = (ROOT / name).read_text()
    assert "    logging:" in text and 'max-size: "10m"' in text and 'max-file: "3"' in text


def test_workflows_pin_what_runs_with_a_token():
    import re

    flows = {p.name: p.read_text() for p in (ROOT / ".github/workflows").glob("*.y*ml")}
    for name, text in flows.items():
        for ref in re.findall(r"uses:\s*(\S+)", text):
            if ref.split("/")[0] not in ("actions", "docker", ".", "github"):
                assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref), f"{name}: {ref}"
        assert all(re.fullmatch(r"\d+\.\d+\.\d+", v) for v in re.findall(r"wrangler@(\S+)", text)), name
    top = flows["release.yml"].split("\njobs:")[0]
    assert "contents: read" in top and "write" not in top
