"""CD build (docs/specs/cd-support.md package B): the cd-generate call, the sector count, the data folder, the 2D-only refusals,
the disc ID strip. No test needs the engine or a drive: jobs are not started, or the engine is replaced by a stub."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import cd_build as cb  # noqa: E402
import disc_id  # noqa: E402
import media_kinds as mk  # noqa: E402

CD80 = mk.cd_entry_geometry(mk.cd_preset_entry("cd-80"))
S = 2048


def flag(cmd, name):
    return cmd[cmd.index(name) + 1]


# ───────────────────────── pure ─────────────────────────


def test_sectors_cap_at_the_blank_by_three_or_fewer():
    assert CD80["sectors"] == 359849
    assert cb.cd_build_sectors(359849, 359846) == 359600  # the owner's blank: ATIP 359,846 less 246 sectors to close the disc
    assert cb.cd_build_sectors(359849, 359849) == 359603
    assert cb.cd_build_sectors(359849, 400000) == 359849  # a bigger blank takes it as it is
    assert cb.cd_build_sectors(359849, None) == 359849


def test_a_gap_of_4000_sectors_is_refused_with_the_advice():
    with pytest.raises(cb.CdCapacityMismatch) as e:
        cb.cd_build_sectors(359849, 355849, "cd-80")
    assert "359,849" in str(e.value) and "355,849" in str(e.value) and "cd-74" in str(e.value)


def test_cd_generate_argv_for_cd_80_on_a_359846_blank_builds_359600(tmp_path):
    n = cb.cd_build_sectors(CD80["sectors"], 359846)
    cmd = cb.cd_generate_argv(tmp_path / "a.png", tmp_path / "a.iso", CD80, data_dir=tmp_path / "d", sectors=n)
    assert cmd[:2] == ["disc-image-studio", "cd-generate"]
    assert flag(cmd, "--sectors") == "359600" and flag(cmd, "--r0") == "24.5" and flag(cmd, "--r1") == "56.8"
    assert flag(cmd, "--velocity") == "1200.0" and flag(cmd, "--outer") == "57.5"
    assert flag(cmd, "--tone-levels") == "2" and flag(cmd, "--file-position") == "inner"
    assert flag(cmd, "--reserve-tail-sectors") == str(disc_id.DISC_ID_SECTORS) == "16"
    assert flag(cmd, "--data-dir") == str(tmp_path / "d")  # always given: without it the engine writes CD audio
    for pitch in ("--pitch-linear", "--pitch-quadratic", "--pitch-cubic"):
        assert flag(cmd, pitch) == "0.0"


def test_cd_generate_argv_for_a_measured_file_preset_and_four_levels(tmp_path):
    entry = {"id": "ritek-cd", "sectors": 359846, "innerRadiusMm": 24.43, "outerRadiusMm": 56.71,
             "linearVelocityMmPerSecond": 1190.5, "pitchLinear": 0.001, "pitchQuadratic": -0.002, "pitchCubic": 0.0003}
    geo = mk.cd_entry_geometry(entry)
    cmd = cb.cd_generate_argv(tmp_path / "a.png", tmp_path / "a.iso", geo, data_dir=tmp_path, file_position="outer", tone_levels=4)
    assert flag(cmd, "--r0") == "24.43" and flag(cmd, "--r1") == "56.71" and flag(cmd, "--velocity") == "1190.5"
    assert flag(cmd, "--pitch-linear") == "0.001" and flag(cmd, "--pitch-quadratic") == "-0.002" and flag(cmd, "--pitch-cubic") == "0.0003"
    assert flag(cmd, "--tone-levels") == "4" and flag(cmd, "--file-position") == "outer" and flag(cmd, "--sectors") == "359846"
    with pytest.raises(ValueError):
        cb.cd_generate_argv(tmp_path / "a", tmp_path / "b", geo, data_dir=tmp_path, file_position="middle")
    with pytest.raises(ValueError):
        cb.cd_generate_argv(tmp_path / "a", tmp_path / "b", geo, data_dir=tmp_path, tone_levels=3)


def test_the_picture_canvas_is_115_mm():
    assert cb.CD_CANVAS_MM == 115.0


def test_the_ring_formula_and_the_data_bands():
    r0, r1, n = 24.5, 56.8, 359849
    assert cb.ring_radius_mm(0, r0, r1, n) == pytest.approx(24.5)
    assert cb.ring_radius_mm(n, r0, r1, n) == pytest.approx(56.8)
    assert cb.ring_radius_mm(0.8204 * n, r0, r1, n) == pytest.approx(52.48, abs=0.01)
    inner = cb.data_band_mm("inner", r0, r1, n, drawing_start_lba=26)
    assert inner[0] == 24.5 and 24.5 <= inner[1] < 24.6
    outer = cb.data_band_mm("outer", r0, r1, n, drawing_end_lba=359845 - 16)
    assert outer[1] == pytest.approx(cb.ring_radius_mm(n - 16, r0, r1, n), abs=0.01) and outer[0] < outer[1] + 1e-9 and outer[0] > 50
    planned = cb.data_band_mm("outer", r0, r1, n, meta_sectors=30, data_sectors=70_000)
    assert planned[0] == pytest.approx(cb.ring_radius_mm(n - 16 - 70_000, r0, r1, n), abs=0.01)


def test_the_mixtape_geometry_of_a_cd_preset_is_the_presets():
    import mixtape

    geo = mixtape.disc_geometry_for_preset("cd-80")
    assert (geo["r_inner_mm"], geo["r_outer_mm"], geo["total_sectors"]) == (24.5, 56.8, 359849)
    layout = mixtape.compute_mixtape_layout([{"size_bytes": 600_000_000, "name": "a.mp3"}], "cd-80", "outer", True)
    assert layout["fits"] and layout["disc_id_sectors"] == 16
    assert layout["data_band_mm"][1] == 56.8 and layout["data_band_mm"][0] < 54
    assert not mixtape.compute_mixtape_layout([{"size_bytes": 800_000_000, "name": "a.mp3"}], "cd-80", "outer", True)["fits"]


# ───────────────────────── the server ─────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


@pytest.fixture()
def started(client, monkeypatch):
    """(kind, cmd, meta) of every job the server would start; nothing runs."""
    srv = client.srv
    jobs, dirs = [], []

    def fake(kind, title, cmd, cwd, **kw):
        dirs.append(Path(cwd))
        jobs.append((kind, cmd, kw.get("meta") or {}))
        return SimpleNamespace(to_dict=lambda: {"id": "t-1", "kind": kind, "title": title, "status": "queued", "log": []})

    monkeypatch.setattr(srv, "start_job", fake)
    yield jobs
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)


def picture():
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(b, "PNG")
    return ("p.png", b.getvalue(), "image/png")


def name():
    return f"cdb-{uuid.uuid4().hex[:8]}"


def cd_batch(monkeypatch, srv, capacity=359846, calibrated=""):
    batch = {"media": "cd", "capacity_sectors": capacity, "calibrated": bool(calibrated), "calibrated_preset": calibrated}
    monkeypatch.setattr(srv, "_load_batch", lambda: batch)


def test_3d_generators_are_refused_for_a_cd_with_the_shared_text(client, started):
    for path, files in (("/api/generate/hologram", None), ("/api/generate/tilt", [("image1", picture())]),
                        ("/api/generate/diffraction-test", None)):
        r = client.post(path, data={"name": name(), "preset": "cd-80"}, files=files)
        assert r.status_code == 400, (path, r.text)
        assert r.json()["detail"] == mk.REFUSE_2D_ONLY_TEXT
    assert started == []


def test_a_cd_batch_without_a_preset_refuses_3d_and_builds_2d_with_its_preset(client, started, monkeypatch):
    cd_batch(monkeypatch, client.srv)
    r = client.post("/api/generate/hologram", data={"name": name()}, files=[("image1", picture())])
    assert r.status_code == 400 and "DVD or BD-R" in r.json()["detail"]
    r = client.post("/api/generate/art2d", data={"name": name()}, files={"image_file": picture()})
    assert r.status_code == 200, r.text
    assert flag(started[-1][1], "--sectors") == "359600" and started[-1][2]["media_type"] == "cd"


def test_art2d_on_a_cd_builds_an_n_sector_image_with_the_engine_call(client, started, monkeypatch):
    from PIL import Image

    cd_batch(monkeypatch, client.srv)
    r = client.post("/api/generate/art2d", data={"name": name(), "preset": "cd-80", "shades": "true"}, files={"image_file": picture()})
    assert r.status_code == 200, r.text
    kind, cmd, meta = started[-1]
    assert kind == "generate-2d" and cmd[:2] == ["disc-image-studio", "cd-generate"]
    assert flag(cmd, "--sectors") == "359600" and flag(cmd, "--tone-levels") == "4"
    assert meta["media_type"] == "cd" and meta["iso_sectors"] == 359600 and "mixtape_splice" not in meta
    assert meta["cd"]["geo"]["r1"] == 56.8
    assert Path(flag(cmd, "--data-dir")).is_dir() and not list(Path(flag(cmd, "--data-dir")).iterdir())
    with Image.open(flag(cmd, "--input")) as im:  # the picture is always laid out for the 115 mm square, never passed through
        assert im.size == (2400, 2400)


def test_a_4000_sector_gap_is_a_409_and_nothing_is_saved(client, started, monkeypatch):
    cd_batch(monkeypatch, client.srv, capacity=355849)
    r = client.post("/api/generate/art2d", data={"name": name(), "preset": "cd-80"}, files={"image_file": picture()})
    assert r.status_code == 409 and "cd-74" in r.json()["detail"]
    assert started == []


def test_zoetrope_on_a_cd_uses_the_engine_and_the_115_mm_canvas(client, started, monkeypatch):
    from PIL import Image

    cd_batch(monkeypatch, client.srv)
    frames = [("frame_%02d.png" % i, picture()[1], "image/png") for i in range(8)]
    r = client.post("/api/generate/zoetrope", data={"name": name(), "preset": "cd-80", "frames": "8", "engine": "tilt"},
                    files=[("frame_files", f) for f in frames])
    assert r.status_code == 200, r.text
    kind, cmd, meta = started[-1]
    assert kind == "generate-zoetrope" and cmd[:2] == ["disc-image-studio", "cd-generate"]
    assert meta["media_type"] == "cd" and meta["iso_sectors"] == 359600
    out = client.srv.OUTPUTS_DIR / meta["output_dir"]
    assert json.loads((out / "meta.json").read_text())["engine"] == "cd-generate"
    with Image.open(flag(cmd, "--input")) as im:
        assert im.size == (1200, 1200)


def test_the_zoetrope_canvas_scales_to_the_cd_square(client):
    from PIL import Image

    srv = client.srv
    frames = [Image.new("L", (40, 40), 255) for _ in range(12)]
    def reach(canvas_mm):
        im = srv._compose_zoetrope_disc(frames, threshold=None, size=1150, canvas_mm=canvas_mm)
        return max(max(x, y) for x, y in [(im.getbbox()[2] - 575, 575 - im.getbbox()[1])]) / (1150 / canvas_mm)
    assert reach(120.0) == pytest.approx(56.5, abs=1.0)
    assert reach(115.0) == pytest.approx(56.5, abs=1.0)  # the same mm on the disc, whatever the square spans


def test_mixtape_goes_into_the_data_folder_inner_and_outer(client, tmp_path):
    srv = client.srv
    src = tmp_path / "song.mp3"
    src.write_bytes(b"x" * 5000)
    src2 = tmp_path / "song2.mp3"
    src2.write_bytes(b"y" * 3000)
    for zone in ("inner", "outer"):
        out = tmp_path / zone
        out.mkdir()
        spec = {"out_dir": str(out), "preset": "cd-80", "volume_label": "MIX", "zone": zone, "include_guide": True, "include_playlist": True,
                "hologram_name": "x", "files": [
                    {"id": "1", "folder": "Audio", "name": "song.mp3", "source_path": str(src), "size_bytes": 5000},
                    {"id": "2", "folder": "Audio", "name": "song2.mp3", "source_path": str(src2), "size_bytes": 3000}]}
        plan, data_dir, position, extra = srv._cd_prepare("cd-80", out, tmp_path / f"up-{zone}", spec, "x")
        assert position == zone and plan["sectors"] == 359849
        names = sorted(str(p.relative_to(data_dir)) for p in data_dir.rglob("*") if p.is_file())
        assert names == ["Audio/playlist.m3u", "Audio/song.mp3", "Audio/song2.mp3", "Extras/HOLOGRAM-GUIDE.txt"]
        assert extra["mixtape"]["zone"] == zone and extra["mixtape"]["file_count"] == 4
        band = extra["mixtape"]["data_band_mm"]
        assert (band[0] == 24.5) if zone == "inner" else (band[1] == pytest.approx(56.8, abs=0.01))
        assert (out / "mixtape.json").is_file()


def test_a_cd_output_without_its_picture_is_refused_a_mixtape(client):
    srv = client.srv
    d = srv.OUTPUTS_DIR / f"20260101-000000_{name()}"
    d.mkdir(parents=True)
    try:
        (d / "x.iso").write_bytes(b"\0" * 64 * S)
        (d / "meta.json").write_text(json.dumps({"name": "x", "media_type": "cd", "preset": "cd-80"}))
        r = client.post(f"/api/outputs/{d.name}/apply-mixtape", data={"in_place": "true"})
        assert r.status_code == 409 and "picture is no longer stored" in r.json()["detail"]  # built again by tests/test_cd_mixtape_apply.py
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ───────────────────────── the disc ID strip ─────────────────────────


class FakeJob:
    kind = "generate-2d"

    def __init__(self, iso, sectors):
        self.meta = {"iso": str(iso), "iso_sectors": sectors, "media_type": "cd"}
        self.logs, self.returncode, self.status = [], 0, "done"

    def emit(self, line):
        self.logs.append(line)


def stub_engine_image(path, sectors, tail_data):
    """What cd-generate writes: N sectors, a sidecar; the tail empty (with the patch) or holding picture (without)."""
    body = bytearray(b"\x5a" * ((sectors - 16) * S))
    body += (b"\xa5" if tail_data else b"\0") * (16 * S)
    path.write_bytes(bytes(body))
    Path(str(path) + ".json").write_text(json.dumps({"drawingStartLba": 26, "drawingEndLbaExclusive": sectors - 16, "filesAtOuterRing": False}))


def test_a_cd_image_with_a_free_tail_gets_its_disc_id(client, tmp_path):
    iso = tmp_path / "a.iso"
    stub_engine_image(iso, 359846, tail_data=False)
    (tmp_path / "meta.json").write_text("{}")
    job = FakeJob(iso, 359846)
    client.srv._stamp_generated_iso(job)
    assert job.status == "done" and job.meta["disc_id"] and iso.stat().st_size == 359846 * S
    assert disc_id.read_id_from(iso).iso_id == job.meta["disc_id"]


def test_a_cd_image_whose_tail_holds_picture_fails_the_build(client, tmp_path):
    iso = tmp_path / "a.iso"
    stub_engine_image(iso, 359846, tail_data=True)  # an engine without cd-reserve-tail.patch
    job = FakeJob(iso, 359846)
    client.srv._stamp_generated_iso(job)
    assert job.status == "failed" and any("[error]" in l for l in job.logs)


def test_the_cd_preview_step_runs_track_and_measured_warp(client, tmp_path, monkeypatch):
    srv = client.srv
    iso = tmp_path / "a.iso"
    stub_engine_image(iso, 359846, tail_data=False)
    img = tmp_path / "p.png"
    img.write_bytes(b"x")
    cd_batch(monkeypatch, srv, calibrated="cd-74")
    job = FakeJob(iso, 359846)
    job.meta["cd"] = {"preset": "cd-80", "sectors": 359846, "geo": CD80, "image": str(img), "data_dir": str(tmp_path), "position": "inner", "label": "X", "levels": 2}
    seen = []
    monkeypatch.setattr(srv.subprocess, "run", lambda argv, **kw: seen.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    srv._render_cd_preview(job)
    assert [a[1] for a in seen] == ["cd-preview-track", "cd-preview-warp"]
    assert flag(seen[0], "--track") == str(iso) and flag(seen[0], "--size") == "1000"
    assert "--actual-r1" in seen[1] and "--actual-r0" in seen[1]
