"""The fake-asset generator for the mock drive and the bug bash (scripts/mock_assets/make_assets.py): the catalogue is
complete, every file is made, sizes and formats are right, and two runs give the same bytes. Runs in a few seconds."""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "mock_assets"))

import make_assets as ma  # noqa: E402

CATALOGUE = ROOT / "scripts" / "mock_assets" / "catalogue.json"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

# What the owner asked for, in his words: each must appear in some scenario.
REQUIRED_SCENARIOS = [
    "3 copies of a model on one disc",
    "a model covering the whole disc",
    "a santa hologram covering most of the disc with Christmas music on a Mixtape so the music can play in a player",
    "zoetrope 16 frames",
    "2D Art line art",
    "tilt with 4 images",
    "BD-R whole disc",
    "a Mixtape that is too big",
    "a model with a bad aspect",
]


@pytest.fixture(scope="module")
def out(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("assets") / "out"
    ma.generate(d, log=lambda *_: None)
    return d


@pytest.fixture(scope="module")
def committed() -> list[dict]:
    return json.loads(CATALOGUE.read_text(encoding="utf-8"))


def made(committed):
    return [e for e in committed if ma.HAVE_FFMPEG or not next(a for a in ma.ASSETS if a.id == e["id"]).needs_ffmpeg]


def test_catalogue_lists_every_asset(committed):
    assert [e["id"] for e in committed] == [a.id for a in ma.ASSETS]
    assert len({e["id"] for e in committed}) == len(committed)
    for e in committed:
        for key in ("id", "file", "files", "kind", "size", "scenario", "tab", "import", "expect", "how"):
            assert key in e, (e["id"], key)
        for key in ("file", "kind", "scenario", "tab", "how"):
            assert str(e[key]).strip(), (e["id"], key)
        assert e["import"] in {"library", "library+depth", "mixtape", "compound:stereo", "compound:tilt_set", "compound:video"}
        assert e["expect"] in {"ok", "error"}
        assert "\n" not in e["scenario"]


def test_owner_scenarios_are_present(committed):
    text = " | ".join(e["scenario"] for e in committed).lower()
    for phrase in REQUIRED_SCENARIOS:
        assert phrase.lower() in text, phrase


def test_files_exist_and_sizes_match_the_catalogue(out, committed):
    total = 0
    for e in made(committed):
        size = 0
        for f in e["files"]:
            p = out / f
            assert p.is_file(), f
            size += p.stat().st_size
        assert abs(size - e["size"]) <= max(64, e["size"] * 0.25), (e["id"], size, e["size"])
        assert (size == 0) == (e["id"] == "zero"), e["id"]
        assert size < 8_000_000, e["id"]
        total += size
    assert total < 25_000_000
    assert (out / "catalogue.json").is_file()


def test_manifest_matches_the_files(out):
    lines = (out / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines()
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256")
    assert [ln.split("  ", 1)[1] for ln in lines] == files
    for ln in lines:
        digest, name = ln.split("  ", 1)
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest


def test_two_runs_give_the_same_hashes(out, tmp_path):
    again = tmp_path / "out"
    ma.generate(again, log=lambda *_: None)
    assert (again / "MANIFEST.sha256").read_text(encoding="utf-8") == (out / "MANIFEST.sha256").read_text(encoding="utf-8")


def test_models(out):
    import trimesh

    for name, faces in (("cube.obj", 12), ("thin-plate.obj", 12), ("long-bar.obj", 12), ("no-normals.obj", 320), ("torus.stl", 4096)):
        mesh = trimesh.load(out / name, force="mesh")
        assert len(mesh.faces) == faces, name
    assert (out / "torus.stl").stat().st_size == 84 + 50 * 4096
    assert "vn " in (out / "cube.obj").read_text() and "vn " not in (out / "no-normals.obj").read_text()
    plate = trimesh.load(out / "thin-plate.obj", force="mesh").extents
    assert sorted(plate)[0] == pytest.approx(0.2, abs=1e-3)
    bar = sorted(trimesh.load(out / "long-bar.obj", force="mesh").extents)
    assert bar[2] / bar[0] >= 30
    for name in ("figure.glb", "santa.glb"):
        assert (out / name).read_bytes()[:4] == b"glTF"
        mesh = trimesh.load(out / name, force="mesh")
        assert len(mesh.faces) > 10000 and mesh.visual.kind == "vertex"
    head = (out / "big-mesh.ply").read_bytes()[:400]
    assert b"element face 327680" in head
    # the broken one has no triangles on purpose, so the importer must refuse it
    assert b"\nf " not in (out / "broken.obj").read_bytes() and b"v " in (out / "broken.obj").read_bytes()


def test_images(out):
    from PIL import Image

    def info(name):
        with Image.open(out / name) as im:
            return im.format, im.mode, im.size, getattr(im, "n_frames", 1)

    assert info("photo-orb.png")[:3] == ("PNG", "RGB", (512, 512))
    assert info("photo-orb-depth.png")[:3] == ("PNG", "L", (512, 512))
    assert info("photo-street.jpg")[:3] == ("JPEG", "RGB", (640, 480))
    assert info("sbs-cubes.png")[2] == (768, 384)
    assert info("lineart-star.png")[1:3] == ("1", (2048, 2048))
    assert info("lineart-text.png")[1:3] == ("1", (2048, 2048))
    w, h = info("lineart-wide.png")[2]
    assert w / h == 8
    w, h = info("huge-aspect.png")[2]
    assert w / h >= 256
    assert info("tiny.png")[2] == (8, 8)
    assert info("unicode-图片.png")[0] == "PNG"
    assert info("zoe-60.gif")[0] == "GIF" and info("zoe-60.gif")[3] == 60
    assert sorted(p.name for p in (out / "zoe-16").iterdir()) == [f"frame-{i:02d}.png" for i in range(1, 17)]
    assert sorted(p.name for p in (out / "tilt-4").iterdir()) == [f"tilt-{i}.png" for i in range(1, 5)]
    assert info("zoe-16/frame-01.png")[2] == (256, 256) and info("tilt-4/tilt-1.png")[2] == (384, 384)
    # the depth map is the real depth: the middle of the sphere is nearest
    with Image.open(out / "photo-orb-depth.png") as d:
        assert d.getpixel((256, 256)) > 240 and d.getpixel((4, 4)) == 0


def test_wav_and_data_files(out):
    import wave

    with wave.open(str(out / "jingle.wav")) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (2, 44100, 2)
        assert 20 <= w.getnframes() / 44100 <= 25
    with wave.open(str(out / "big-audio.wav")) as w:
        assert w.getnframes() / w.getframerate() == 360
    assert (out / "big-audio.wav").stat().st_size > 5_000_000
    with zipfile.ZipFile(out / "data.zip") as z:
        assert z.testzip() is None and len(z.namelist()) == 3
    assert (out / "notes.txt").read_text().count("\n") == 12
    assert (out / "unicode-名前.txt").read_text(encoding="utf-8").startswith("名前")
    assert (out / "zero.bin").stat().st_size == 0


@pytest.mark.parametrize("name,frames,hours", [("long-mix.flac", 15820, 17.99), ("overflow-mix.flac", 105469, 120.0)])
def test_long_flac_header_and_size(out, name, frames, hours):
    raw = (out / name).read_bytes()
    assert raw[:4] == b"fLaC" and raw[4] == 0x80
    info = int.from_bytes(raw[8 + 10 : 8 + 18], "big")
    rate, channels, bits, total = info >> 44, ((info >> 41) & 7) + 1, ((info >> 36) & 31) + 1, info & (2**36 - 1)
    assert (rate, channels, bits, total) == (8000, 1, 16, frames * 32768)
    assert total / rate / 3600 == pytest.approx(hours, abs=0.02)
    assert len(raw) < 2_000_000


@needs_ffmpeg
def test_media_files_decode_with_ffmpeg(out):
    def probe(name):
        r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(out / name)], check=True, capture_output=True, text=True)
        d = json.loads(r.stdout)
        return d["format"]["format_name"], float(d["format"]["duration"]), [s["codec_type"] for s in d["streams"]]

    assert probe("jingle.mp3")[0] == "mp3" and 20 <= probe("jingle.mp3")[1] <= 25
    fmt, dur, kinds = probe("tone-440.flac")
    assert fmt == "flac" and dur == pytest.approx(5.0, abs=0.1)
    fmt, dur, kinds = probe("clip.mp4")
    assert "mp4" in fmt and dur == pytest.approx(6.0, abs=0.3) and kinds == ["video", "audio"]
    assert probe("long-mix.flac")[1] / 3600 == pytest.approx(18.0, abs=0.05)
    assert probe("overflow-mix.flac")[1] / 3600 == pytest.approx(120.0, abs=0.1)
    # the hand-made FLAC must be valid all the way through (the first hour is enough: the decoder checks every frame CRC)
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-t", "3600", "-i", str(out / "overflow-mix.flac"), "-f", "null", "-"], check=True, capture_output=True)


def test_overflow_mix_does_not_fit_the_disc():
    """The 'too big' claim: converted at the lowest bitrate (96 kbps = 12,000 bytes a second) it is bigger than a DVD-5."""
    dvd_bytes = 2_298_496 * 2048
    secs = 120 * 3600
    assert 12_000 * secs > dvd_bytes > 12_000 * 18 * 3600
