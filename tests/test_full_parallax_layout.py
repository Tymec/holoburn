"""The C# full parallax layout (cli-patch/FullParallaxLayout.cs) and the files that check it in CI.

No dotnet is needed here: the bytes are compared by tests/full_parallax_points.py where the engine is compiled.
"""

from __future__ import annotations

import re
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]

import full_parallax as fp  # noqa: E402
import full_parallax_points as points  # noqa: E402

CS = (ROOT / "cli-patch" / "FullParallaxLayout.cs").read_text()


@pytest.fixture(scope="module")
def written(tmp_path_factory):
    out = tmp_path_factory.mktemp("fp")
    return out, points.write(out)


def read_points(path):
    data = path.read_bytes()
    assert data[:5] == b"HBFPP"
    count, = struct.unpack_from("<I", data, 5)
    assert len(data) == 9 + count * points.POINT.itemsize
    return np.frombuffer(data, points.POINT, offset=9)


@pytest.mark.parametrize("name,medium", [(name, medium) for name, medium, _, _ in points.ATLASES])
def test_points_hold_the_bytes_of_atlas_contrast(written, name, medium):
    out, counts = written
    atlas = fp.read_atlas(out / f"{name}.hbfp")
    p = read_points(out / f"{name}.points")
    assert atlas.medium == medium and len(p) == counts[name] > 20000
    light = atlas.contrast(p["x"], p["y"], p["theta"]) > 0
    assert np.array_equal(p["byte"], np.where(light, medium.light, medium.dark))
    assert 0.2 < light.mean() < 0.6


def test_points_reach_every_part_of_the_atlas(written):
    out, _ = written
    atlas = fp.read_atlas(out / "ok-dvd4.hbfp")
    p = read_points(out / "ok-dvd4.points")
    x, y = p["x"], p["y"]
    for patch in atlas.patches:
        assert patch.covers(x, y).sum() > 1000
    taken = np.zeros(len(p), bool)
    for patch in atlas.patches:
        taken |= patch.covers(x, y)
    for b in atlas.blocks:
        i = np.floor((x - b.x0) / b.cell_mm).astype(int)
        j = np.floor((y - b.y0) / b.cell_mm).astype(int)
        inside = (i >= 0) & (i < b.nx) & (j >= 0) & (j < b.ny)
        lit = np.zeros(len(p), bool)
        lit[inside] = b.lit[j[inside], i[inside]]
        assert (lit & ~taken).sum() > 30 and (inside & ~lit & ~taken).sum() > 30
        # words exactly on the block's edges, where the engine's radius skip must not differ
        assert np.sum((x == b.x0) & (y >= b.y0) & (y < b.y0 + b.ny * b.cell_mm)) > 3
        taken |= lit
    assert (~taken).sum() > 1000


def test_edge_points_are_left_out_only_next_to_a_switch():
    rng = np.random.default_rng(0)
    atlas = points.make_atlas(fp.DVD, 4, 8, rng)
    x, y = rng.uniform(-60, 60, (2, 50000))
    theta = rng.uniform(0, 1e5, 50000)
    assert points.near_switch(atlas, x, y, theta).mean() < 0.001
    # a patch edge off the axes, and a phase table boundary (p1 is 0 at x = 0 for a centred lattice)
    patch = atlas.patches[0]
    x = np.array([patch.r_in * np.sin(0.2), 0.0])
    y = np.array([patch.r_in * np.cos(0.2), 40.0])
    assert points.near_switch(atlas, x, y, np.zeros(2)).all()


def test_broken_atlases_are_refused_by_python_too(written):
    out, _ = written
    paths = sorted(out.glob("bad-*.hbfp"))
    assert len(paths) == len(points.broken_atlases((out / "ok-dvd4.hbfp").read_bytes())) >= 8
    for path in paths:
        with pytest.raises(ValueError):
            fp.read_atlas(path)


@pytest.mark.parametrize("answer", ["exit 0", "echo '1 points checked, 1 mismatches.'; exit 1"])
def test_the_check_fails_when_the_engine_does(written, tmp_path, answer):
    out, counts = written
    engine = tmp_path / "engine"
    engine.write_text(f"#!/bin/sh\n{answer}\n")
    engine.chmod(0o755)
    with pytest.raises(SystemExit, match="differs from Python"):
        points.run_engine(str(engine), out, counts)


# Behaves as the engine should, with read_atlas and Atlas.contrast in its place: the script must accept it.
STAND_IN = """
import sys
sys.path[:0] = [{app!r}, {tests!r}]
import full_parallax as fp
from test_full_parallax_layout import read_points
from pathlib import Path
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
try:
    atlas = fp.read_atlas(args["--atlas"])
    if "--check" not in args and atlas.medium != fp.DVD:
        raise ValueError("not a DVD atlas")
except ValueError as error:
    sys.exit(f"Error: {{error}}")
if "--check" in args:
    p = read_points(Path(args["--check"]))
    wrong = int((p["byte"] != atlas.byte_at(p["x"], p["y"], p["theta"])).sum())
    print(f"{{len(p)}} points checked, {{wrong}} mismatches.")
    sys.exit(1 if wrong else 0)
Path(args["--out"]).write_bytes(bytes(int(args["--sectors"]) * 2048))
"""


def test_the_check_accepts_an_engine_that_agrees_with_python(written, tmp_path):
    out, counts = written
    engine = tmp_path / "engine"
    engine.write_text(f"#!{sys.executable}\n" + STAND_IN.format(app=str(ROOT / "app"), tests=str(ROOT / "tests")))
    engine.chmod(0o755)
    points.run_engine(str(engine), out, counts)


def const(name):
    m = re.search(rf"\b{name} = (\d+)[,;]", CS)
    assert m, name
    return int(m.group(1))


def test_csharp_uses_the_file_format_of_python():
    assert const("HeaderBytes") == fp.HEADER.size and const("PatchBytes") == fp.PATCH.size
    assert const("BlockBytes") == fp.BLOCK.size and const("Version") == fp.VERSION
    assert const("RandomPerTurn") == fp.RANDOM_PER_TURN
    assert const("PointHeaderBytes") == 9 and const("PointBytes") == points.POINT.itemsize
    assert f'"{fp.MAGIC.decode()}"u8' in CS and '"HBFPP"u8' in CS
    for m in fp.MEDIA.values():
        assert f"medium == {m.atlas_id} && _light == 0x{m.light:02X} && _dark == 0x{m.dark:02X}" in CS


def test_csharp_scrambles_turns_like_the_track_alignment_test():
    def body(text):
        return re.search(r"static double Scramble\(ulong turn\)\s*\{.*?\n    \}", text, re.S).group(0)

    assert body(CS) == body((ROOT / "cli-patch" / "TrackAlignmentLayout.cs").read_text())


def test_csharp_is_a_layout_of_the_engine():
    assert "namespace Disc3DLab;" in CS and "class FullParallaxLayout : IDiffractionLayout" in CS
    assert "Grating.Constant(_light, 16), Grating.Constant(_dark, 16)" in CS
    assert "float" not in re.sub(r"//.*", "", CS)


def test_the_patch_adds_the_command():
    path = ROOT / "cli-patch" / "full-parallax.patch"
    patch = path.read_text()
    for text in ('case "full-parallax": return RunFullParallax(options);', "--atlas", "--check",
                 'if (layout.Medium != "DVD")', "FullParallaxLayout.Load"):
        assert text in patch, text
    # git reads the whole patch: a wrong line count in a hunk fails here
    stat = subprocess.run(["git", "apply", "--numstat", str(path)], cwd=ROOT, capture_output=True, text=True)
    assert stat.returncode == 0 and stat.stdout.split()[2] == "tools/Disc3DLab/Program.cs", stat.stderr


def test_ci_checks_the_compiled_engine_and_no_test_file_ships():
    yaml = pytest.importorskip("yaml")  # comes with uvicorn[standard] in CI
    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["docker"]["steps"]
    build = next(s for s in steps if s.get("name") == "Build Docker image")["with"]
    check = next(s for s in steps if "full_parallax_points.py" in s.get("run", ""))["run"]
    assert build["load"] is True and build["push"] is False and build["tags"] in check.split()
    assert "--engine holostudio3d" in check and ":/tests:ro" in check
    for name in ("Dockerfile", "Dockerfile.worker"):
        assert not re.search(r"^COPY .*tests", (ROOT / name).read_text(), re.M)
