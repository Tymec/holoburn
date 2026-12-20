"""Rim reserve for the disc ID: every DVD generator leaves the last DISC_ID_SECTORS sectors clear, the finished image is
zero-extended back to its full length and then stamped; a picture in the strip fails the build."""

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

import disc_id  # noqa: E402
import dvd_geometry as dg  # noqa: E402
import mixtape  # noqa: E402

S = 2048
N = disc_id.DISC_ID_SECTORS
PREFIX = "file:hb-idtail-"


def flag(cmd, name):
    return cmd[cmd.index(name) + 1]


def preset_file(presets: Path, name: str, **over) -> Path:
    entry = {"id": name, "totalSectors": 100_003, "usableSectors": 100_000, "innerRadiusMm": 24.0, "outerRadiusMm": 58.0, **over}
    path = presets / f"{name}.json"
    path.write_text(json.dumps({"schemaVersion": 4, "dvdPresets": [entry]}))
    return path


# ───────────────────────── geometry ─────────────────────────


@pytest.mark.parametrize("preset", sorted(dg.BUILTIN_DVD_GEOMETRY))
def test_solve_fill_is_the_image_minus_the_strip_and_aligned(preset):
    args = dg.solve_geometry_args(preset)
    total, fill = int(flag(args, "--total-sectors")), int(flag(args, "--fill-sectors"))
    assert total == dg.BUILTIN_DVD_GEOMETRY[preset]["totalSectors"]  # the total still sets the geometry
    assert fill == total // 16 * 16 - N and fill % 16 == 0


def test_the_small_disc_keeps_its_strip():
    args = dg.solve_geometry_args("dvd-5-80mm")
    assert int(flag(args, "--fill-sectors")) == 714544 // 16 * 16 - N == 714528


def test_a_file_preset_with_usable_sectors_is_reduced_from_those(tmp_path):
    preset_file(tmp_path, "mine")
    args = dg.solve_geometry_args("mine", tmp_path)
    assert flag(args, "--total-sectors") == "100003" and flag(args, "--fill-sectors") == str(100_000 - N)
    assert dg.full_image_sectors("mine", tmp_path) == 100_000
    assert dg.full_image_sectors("dvd-5-120mm") == 2295104 // 16 * 16
    assert dg.full_image_sectors("user:nothing-like-it") is None


def test_output_and_reserved_fill(tmp_path):
    assert dg.output_sectors({"totalSectors": 4099}) == 4096
    assert dg.output_sectors({"totalSectors": 4099, "usableSectors": 4000}) == 4000
    assert dg.reserved_fill_sectors({"totalSectors": 4099}) == 4096 - N


def test_reserve_preset_writes_the_expected_json_and_is_idempotent(tmp_path):
    pid, full = dg.reserve_preset("dvd-5-120mm", tmp_path)
    stem = pid.split(":")[1]
    assert pid == f"file:{stem}:{stem}" and stem.startswith(dg.RESERVE_PRESET_PREFIX) and full == 2295104 // 16 * 16
    path = tmp_path / f"{stem}.json"
    doc = json.loads(path.read_text())
    (entry,) = doc["dvdPresets"]
    assert doc["schemaVersion"] == 4 and doc["cdPresets"] == [] and doc["bluRayPresets"] == []
    assert entry["id"] == stem and entry["totalSectors"] == 2295104 and entry["usableSectors"] == full - N
    assert (entry["innerRadiusMm"], entry["outerRadiusMm"]) == (24.0, 58.0)
    assert (entry["pitchLinear"], entry["pitchQuadratic"], entry["pitchCubic"]) == (0.0, 0.0, 0.0)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert dg.reserve_preset("dvd-5-120mm", tmp_path) == (pid, full)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert [p.name for p in tmp_path.iterdir()] == [path.name]  # no temp file left behind
    # the geometry reads back, with the reduced usableSectors (so a second reserve of the copy is a different file)
    assert dg.dvd_geometry(pid, tmp_path)["usableSectors"] == full - N
    assert dg.reserve_preset("dvd-5-80mm", tmp_path)[0] != pid


def test_reserve_preset_of_a_file_preset_and_an_unknown_one(tmp_path):
    preset_file(tmp_path, "mine")
    pid, full = dg.reserve_preset("mine", tmp_path)
    assert full == 100_000
    assert json.loads((tmp_path / f"{pid.split(':')[1]}.json").read_text())["dvdPresets"][0]["usableSectors"] == 100_000 - N
    with pytest.raises(ValueError):
        dg.reserve_preset("user:unknown", tmp_path)


def test_is_reserve_preset():
    assert dg.is_reserve_preset("hb-idtail-0123456789") and dg.is_reserve_preset("file:hb-idtail-ab:hb-idtail-ab")
    assert not dg.is_reserve_preset("dvd-5-120mm") and not dg.is_reserve_preset("") and not dg.is_reserve_preset(None)


# ───────────────────────── the commands ─────────────────────────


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
    return f"rr-{uuid.uuid4().hex[:8]}"


def reduced(client, cmd, full):
    """The engine command points at a preset file that keeps the strip free."""
    pid = cmd[cmd.index("--preset") + 1]
    assert pid.startswith(PREFIX)
    stem = pid.split(":")[1]
    entry = json.loads((client.srv.PRESETS_DIR / f"{stem}.json").read_text())["dvdPresets"][0]
    assert entry["usableSectors"] == full - N


def test_test_patches_hologram_uses_the_reduced_preset(client, started):
    r = client.post("/api/generate/hologram", data={"name": name(), "mode": "test-patches", "preset": "dvd-5-120mm"})
    assert r.status_code == 200, r.text
    kind, cmd, meta = started[-1]
    assert "--test-patches" in cmd and meta["iso_sectors"] == 2295104 // 16 * 16
    reduced(client, cmd, meta["iso_sectors"])


@pytest.mark.parametrize("pattern", ["rainbow", "track-alignment", "direction-test"])
def test_the_test_discs_use_the_reduced_preset(client, started, pattern):
    r = client.post("/api/generate/diffraction-test", data={"name": name(), "pattern": pattern, "preset": "dvd-5-80mm"})
    assert r.status_code == 200, r.text
    kind, cmd, meta = started[-1]
    assert kind == "generate-test" and meta["iso_sectors"] == 714544 // 16 * 16 and meta["media_type"] == "dvd"
    reduced(client, cmd, meta["iso_sectors"])


def test_art2d_stops_the_picture_before_the_strip(client, started):
    srv = client.srv
    cmd = srv._art2d_solve_cmd(Path("/x/a.png"), Path("/x/a.iso"), "dvd-5-120mm")
    assert cmd[:2] == ["disc-image-studio", "solve"] and flag(cmd, "--fill-sectors") == str(2295104 // 16 * 16 - N)
    r = client.post("/api/generate/art2d", data={"name": name(), "preset": "dvd-5-80mm"}, files={"image_file": picture()})
    assert r.status_code == 200, r.text
    kind, cmd, meta = started[-1]
    assert flag(cmd, "--fill-sectors") == str(714544 // 16 * 16 - N) and meta["iso_sectors"] == 714544 // 16 * 16


def test_art2d_shades_hand_the_engine_a_dot_picture(client, started):
    from PIL import Image

    b = io.BytesIO()
    Image.new("L", (20, 20), 90).save(b, "PNG")
    r = client.post("/api/generate/art2d", data={"name": name(), "preset": "dvd-5-120mm", "shades": "true"},
                    files={"image_file": ("grey.png", b.getvalue(), "image/png")})
    assert r.status_code == 200, r.text
    with Image.open(flag(started[-1][1], "--image")) as im:
        levels = {v for _, v in im.getcolors()}
    assert levels == {0, 255}


def test_tilt_uses_the_reduced_preset(client, started):
    r = client.post("/api/generate/tilt", data={"name": name(), "preset": "dvd-5-120mm"}, files=[("image1", picture())])
    assert r.status_code == 200, r.text
    kind, cmd, meta = started[-1]
    assert cmd[:2] == ["holostudio3d", "tilt-image"] and meta["iso_sectors"] == 2295104 // 16 * 16
    reduced(client, cmd, meta["iso_sectors"])


def test_an_unknown_preset_is_passed_on_as_it_is(client):
    assert client.srv._engine_preset("user:nothing-like-it") == ("user:nothing-like-it", None)


def test_the_reserve_presets_are_hidden_from_the_list(client):
    pid, _ = client.srv._engine_preset("dvd-5-120mm")
    stem = pid.split(":")[1]
    assert (client.srv.PRESETS_DIR / f"{stem}.json").is_file()
    text = json.dumps(client.get("/api/presets").json())
    assert "hb-idtail-" not in text


# ───────────────────────── pad, stamp, refuse ─────────────────────────

FULL = 4096


def make_output(srv, sectors: int) -> Path:
    d = srv.OUTPUTS_DIR / f"20240101-000000_rr{uuid.uuid4().hex[:6]}"
    d.mkdir(parents=True)
    with (d / "disc.iso").open("wb") as f:
        f.write(b"\x01picture" + bytes(sectors * S - 8))
    (d / "meta.json").write_text(json.dumps({"preset": "dvd-5-120mm", "name": "disc"}))
    (d / "project.json").write_text(json.dumps({"params": {}}))
    return d


def job_for(srv, d: Path, **meta):
    job = srv.Job(id="t", kind="generate-hologram", title="t", cmd=[], cwd=str(d),
                  meta={"iso": str(d / "disc.iso"), "media_type": "dvd", "iso_sectors": FULL, **meta})
    job.status = "done"
    job._new_output = d
    (d / srv.BUILDING).touch()
    return job


def test_pad_extends_to_the_full_length_with_a_clear_tail_and_settle_stamps_it(client):
    srv = client.srv
    d = make_output(srv, FULL - N)
    job = job_for(srv, d)
    srv._pad_reserved_tail(job)
    iso = d / "disc.iso"
    assert iso.stat().st_size == FULL * S
    assert disc_id.tail_state(iso) == "clear" and iso.read_bytes()[:8] == b"\x01picture"
    srv._settle_output(job)
    assert job.status == "done"
    found = disc_id.read_id_from(iso)
    assert found is not None and job.meta["disc_id"] == found.iso_id and iso.stat().st_size == FULL * S
    assert json.loads((d / "meta.json").read_text())["disc_id"] == found.iso_id


def test_pad_leaves_other_lengths_and_blu_ray_alone(client):
    srv = client.srv
    d = make_output(srv, FULL - N + 3)  # not the short length: not touched
    srv._pad_reserved_tail(job_for(srv, d))
    assert (d / "disc.iso").stat().st_size == (FULL - N + 3) * S
    d2 = make_output(srv, FULL - N)
    srv._pad_reserved_tail(job_for(srv, d2, media_type="bdr"))
    assert (d2 / "disc.iso").stat().st_size == (FULL - N) * S
    d3 = make_output(srv, FULL - N)
    srv._pad_reserved_tail(job_for(srv, d3, iso_sectors=None))
    assert (d3 / "disc.iso").stat().st_size == (FULL - N) * S


def test_a_picture_in_the_strip_fails_the_build_with_the_marker(client):
    srv = client.srv
    d = make_output(srv, FULL)
    with (d / "disc.iso").open("r+b") as f:
        f.seek((FULL - 2) * S)
        f.write(b"\x07rim")
    job = job_for(srv, d)
    srv._settle_output(job)
    assert job.status == "failed" and job.returncode == 1
    line = next(m for m in job.logs if "no room for the disc ID" in m)
    assert line.startswith("[error]") and line.endswith("[help:disc-id]")
    assert not d.exists()


def test_the_splice_on_a_padded_image_stamps_and_labels(client, tmp_path):
    srv = client.srv
    d = make_output(srv, FULL - N)
    job = job_for(srv, d)
    srv._pad_reserved_tail(job)
    iso = d / "disc.iso"
    song = tmp_path / "song.mp3"
    song.write_bytes(os.urandom(5 * S + 100))
    manifest = mixtape.splice_mixtape_into_iso(
        iso,
        [mixtape.MixtapeInputFile(folder="Audio", name="song.mp3", source_path=song, size_bytes=song.stat().st_size)],
        volume_label="Road trip", zone="outer", verify=False, disc_id="ABCDEFGH", disc_hint="disc",
    )
    assert manifest["disc_id"] == "ABCDEFGH" and manifest["volume_label"].endswith("HB-ABCDEFGH")
    assert disc_id.read_id_from(iso).iso_id == "ABCDEFGH" and iso.stat().st_size == FULL * S
    shutil.rmtree(d, ignore_errors=True)
