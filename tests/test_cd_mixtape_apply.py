"""Adding a Mixtape to a CD output that is already built (docs/specs/cd-support.md 2.1): apply-mixtape builds the same
picture again with the files as the data folder, keeping the preset, the 16-sector ID reserve, the disc ID (in place) and the
checks of the DVD apply path. The engine is replaced by a script that writes an N-sector image and its sidecar."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import cd_build  # noqa: E402
import disc_id  # noqa: E402
import server  # noqa: E402

ATIP = 359_846  # the batch's blank (ATIP); cd-80 has 359,849
N = 359_600  # the image: the ATIP capacity less the 246 sectors the disc needs to close
S = 2048
GEO = {"r0": 24.5, "r1": 56.8}
SIDE_START = 123_456  # what the stub engine says it drew (inner): the band must follow it, not the estimate
SIDE_END = N - 16 - 5_000

STUB = """#!/bin/sh
cmd=$1; shift
echo "$cmd $*" >> "{log}"
out=; sectors=; data=
while [ $# -gt 0 ]; do case $1 in --output) out=$2;; --sectors) sectors=$2;; --data-dir) data=$2;; esac; shift; done
[ "$cmd" = cd-generate ] || exit 0
[ -e "{fail}" ] && {{ echo "engine failed"; exit 1; }}
[ -n "$data" ] && (cd "$data" && find . -type f | sort) >> "{log}.files"
truncate -s $((sectors*2048)) "$out"
printf '{{"format":"cd-rom-mode1-v1","drawingStartLba":{start},"drawingEndLbaExclusive":{end},"filesAtOuterRing":false}}' > "$out.json"
"""


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    log, fail = tmp_path / "engine.log", tmp_path / "fail"
    cli = tmp_path / "disc-image-studio"
    cli.write_text(STUB.format(log=log, fail=fail, start=SIDE_START, end=SIDE_END))
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    return SimpleNamespace(log=log, fail=fail)


@pytest.fixture()
def client(engine, monkeypatch):
    from fastapi.testclient import TestClient

    batch = {"media": "cd", "capacity_sectors": ATIP, "calibrated": False, "calibrated_preset": ""}
    monkeypatch.setattr(server, "_load_batch", lambda: batch)
    before = set(server.JOBS)
    with TestClient(server.app) as c:
        c.batch = batch
        yield c
        end = time.time() + 60
        while time.time() < end and any(j.status in ("queued", "running") for i, j in list(server.JOBS.items()) if i not in before):
            time.sleep(0.02)


@pytest.fixture()
def staging():
    """A Mixtape with two MP3s in the zone asked for; the staging is put back afterwards."""
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []

    def put(zone="inner", sizes=(5_000, 3_000), label="CD_MIX"):
        items = []
        for size in sizes:
            p = server.MIXTAPE_FILES_DIR / f"cdm-{uuid.uuid4().hex[:8]}.mp3"
            with p.open("wb") as f:
                f.truncate(size)  # sparse
            made.append(p)
            items.append({"id": p.stem, "name": f"{p.stem}-song.mp3", "folder": "Audio", "stored_name": p.name})
        server._save_mixtape_staging({**server._load_mixtape_staging(), "zone": zone, "include_guide": True, "volume_label": label, "files": items})

    yield put
    server._save_mixtape_staging(before)
    for p in made:
        p.unlink(missing_ok=True)


def png(field="image_file"):
    b = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(b, "PNG")
    return (field, (f"{field}-{uuid.uuid4().hex[:6]}.png", b.getvalue(), "image/png"))


def wait(response):
    assert response.status_code == 200, response.text
    job = server.JOBS[response.json()["id"]]
    end = time.time() + 30
    while job.finished_at is None and time.time() < end:
        time.sleep(0.02)
    return job


def build_art(client, **data):
    job = wait(client.post("/api/generate/art2d", data={"name": f"cdm-{uuid.uuid4().hex[:8]}", "preset": "cd-80", **data}, files=[png()]))
    assert job.status == "done", job.logs[-8:]
    return server.OUTPUTS_DIR / job.meta["output_dir"]


def build_zoetrope(client):
    job = wait(client.post("/api/generate/zoetrope", data={"name": f"cdz-{uuid.uuid4().hex[:8]}", "preset": "cd-80", "frames": "16"},
                           files=[png("frame_files") for _ in range(16)]))
    assert job.status == "done", job.logs[-8:]
    return server.OUTPUTS_DIR / job.meta["output_dir"]


def apply(client, out, **data):
    return client.post(f"/api/outputs/{out.name}/apply-mixtape", data=data)


def argv_of_last_build(engine):
    line = [ln for ln in engine.log.read_text().splitlines() if ln.startswith("cd-generate ")][-1].split()

    def flag(name):
        return line[line.index(name) + 1]

    return flag


def test_a_built_cd_gets_its_mixtape_in_place(client, engine, staging):
    out = build_art(client)
    iso = next(out.glob("*.iso"))
    before_id = disc_id.read_id_from(iso).iso_id
    assert not (out / "mixtape.json").exists()
    staging("inner", label="MY_MIX")

    job = wait(apply(client, out, in_place="true"))
    assert job.status == "done", job.logs[-8:]

    flag = argv_of_last_build(engine)
    assert flag("--sectors") == str(N) and flag("--reserve-tail-sectors") == "16" and flag("--file-position") == "inner"
    assert flag("--volume-label") == "MY_MIX" and flag("--r0") == "24.5" and flag("--r1") == "56.8" and flag("--outer") == "57.5"
    assert flag("--output") == str(iso) + ".part" and flag("--input") == str(out / "cd-source" / "picture.png")
    listing = Path(str(engine.log) + ".files").read_text().splitlines()
    assert "./Extras/HOLOGRAM-GUIDE.txt" in listing and "./Audio/playlist.m3u" in listing and sum(x.startswith("./Audio/") for x in listing) == 3

    assert iso.stat().st_size == N * S and not list(out.glob("*.part*")) and not list(out.glob("*.tmp"))
    assert Path(str(iso) + ".json").is_file()
    assert disc_id.read_id_from(iso).iso_id == before_id  # the disc keeps its ID
    mix = json.loads((out / "mixtape.json").read_text())
    band = [24.5, round(cd_build.ring_radius_mm(SIDE_START, GEO["r0"], GEO["r1"], N), 2)]
    assert mix["zone"] == "inner" and mix["volume_label"] == "MY_MIX" and mix["preset"] == "cd-80" and mix["data_band_mm"] == band
    meta = json.loads((out / "meta.json").read_text())
    assert meta["mixtape"]["data_band_mm"] == band and meta["disc_id"] == before_id and meta["media_type"] == "cd"
    assert meta["iso_sectors"] == N and meta["preset"] == "cd-80"
    assert client.get(f"/api/outputs/{out.name}/mixtape").json()["has_mixtape"] is True


def test_the_outer_ring_and_a_copy_leave_the_original_alone(client, engine, staging):
    out = build_art(client)
    iso = next(out.glob("*.iso"))
    original = iso.read_bytes()[:4096], iso.stat().st_mtime, disc_id.read_id_from(iso).iso_id
    staging("outer")
    dirs = set(server.OUTPUTS_DIR.iterdir())

    job = wait(apply(client, out, in_place="false", zone="outer"))
    assert job.status == "done", job.logs[-8:]
    assert job.meta["source_dir"] == out.name  # keeps the original while the copy is made
    (new,) = set(server.OUTPUTS_DIR.iterdir()) - dirs
    new_iso = next(new.glob("*.iso"))
    assert new_iso != iso and new_iso.stat().st_size == N * S
    assert argv_of_last_build(engine)("--file-position") == "outer"
    assert argv_of_last_build(engine)("--output") == str(new_iso)  # a new output is built directly, not beside an old ISO
    assert (iso.read_bytes()[:4096], iso.stat().st_mtime, disc_id.read_id_from(iso).iso_id) == original and not (out / "mixtape.json").exists()
    new_id = disc_id.read_id_from(new_iso).iso_id
    assert new_id != original[2]
    assert [p.name for p in new.glob("*.iso.json")] == [new_iso.name + ".json"]  # the old image's sidecar did not come along
    meta = json.loads((new / "meta.json").read_text())
    assert meta["disc_id"] == new_id and meta["mixtape"]["zone"] == "outer" and meta["name"] == new.name.split("_", 1)[1]
    assert json.loads((new / "mixtape.json").read_text())["data_band_mm"][0] == round(
        cd_build.ring_radius_mm(SIDE_END, GEO["r0"], GEO["r1"], N), 2)
    assert not (new / "BUILDING").exists() and (new / "cd-source" / "picture.png").is_file()


def test_a_failed_rebuild_leaves_the_cd_as_it_was(client, engine, staging):
    out = build_art(client)
    iso = next(out.glob("*.iso"))
    before = (iso.stat().st_size, iso.stat().st_mtime, (out / "meta.json").read_text())
    staging("inner")
    engine.fail.write_text("x")
    job = wait(apply(client, out, in_place="true"))
    assert job.status == "failed"
    assert (iso.stat().st_size, iso.stat().st_mtime, (out / "meta.json").read_text()) == before
    assert not list(out.glob("*.part*")) and not (out / "mixtape.json").exists()
    dirs = set(server.OUTPUTS_DIR.iterdir())
    assert wait(apply(client, out, in_place="false")).status == "failed"
    assert set(server.OUTPUTS_DIR.iterdir()) == dirs  # the copy's folder is dropped


def test_a_cd_apply_checks_capacity_the_picture_and_the_preset(client, engine, staging):
    out = build_art(client)
    staging("inner", sizes=(800_000_000,))
    r = apply(client, out, in_place="true")
    assert r.status_code == 400 and "exceed disc capacity" in r.json()["detail"]
    assert client.get(f"/api/outputs/{out.name}/mixtape", params={"check": "true"}).json()["apply"]["reason"].startswith("Mixtape files exceed")

    staging("inner")
    client.batch["capacity_sectors"] = ATIP - 4_000  # a blank of another size than the preset's
    r = apply(client, out, in_place="true")
    assert r.status_code == 409 and "cd-74" in r.json()["detail"]
    client.batch["capacity_sectors"] = ATIP

    (out / "cd-source" / "picture.png").unlink()
    (server.UPLOADS_DIR / out.name / "art-disc.png").unlink()
    r = apply(client, out, in_place="true")
    assert r.status_code == 409 and "picture is no longer stored" in r.json()["detail"]
    assert "picture is no longer stored" in client.get(f"/api/outputs/{out.name}/mixtape", params={"check": "true"}).json()["apply"]["reason"]
    assert not list(out.glob("*.part*"))


def test_an_older_cd_output_finds_its_picture_in_the_upload_folder(client, engine, staging):
    out = build_art(client)
    up = server.UPLOADS_DIR / out.name
    assert (up / "art-disc.png").is_file()
    import shutil
    shutil.rmtree(out / "cd-source")  # as built before the picture was kept
    staging("inner")
    job = wait(apply(client, out, in_place="true"))
    assert job.status == "done", job.logs[-8:]
    assert argv_of_last_build(engine)("--input") == str(up / "art-disc.png")


def test_a_zoetrope_cd_is_checked_against_the_data_ring(client, engine, staging):
    out = build_zoetrope(client)
    staging("outer", sizes=(600_000_000,))
    r = apply(client, out, in_place="true", zone="outer")
    assert r.status_code == 400 and "picture overlaps the Mixtape outer data ring" in r.json()["detail"]
    staging("inner")
    job = wait(apply(client, out, in_place="true", zone="inner"))
    assert job.status == "done", job.logs[-8:]
    assert argv_of_last_build(engine)("--input").endswith("-zoetrope.png") and argv_of_last_build(engine)("--tone-levels") == "2"


def test_shades_stay_four_levels_on_the_rebuild(client, engine, staging):
    out = build_art(client, shades="true")
    staging("inner")
    assert wait(apply(client, out, in_place="true")).status == "done"
    assert argv_of_last_build(engine)("--tone-levels") == "4"


def test_a_mixtape_in_the_build_form_still_works_for_a_cd(client, engine, staging):
    staging("inner")
    out = build_art(client, mixtape_enabled="true")
    iso = next(out.glob("*.iso"))
    assert iso.stat().st_size == N * S and json.loads((out / "mixtape.json").read_text())["data_band_mm"][1] == round(
        cd_build.ring_radius_mm(SIDE_START, GEO["r0"], GEO["r1"], N), 2)
    assert argv_of_last_build(engine)("--volume-label") == "CD_MIX"
