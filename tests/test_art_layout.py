"""2D Art layout: the disc picture the encoders get, and the preview's copy of the same math."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app import art_layout

APP_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "app.js"
LAYOUT = dict(canvas_mm=120.0, width=40.0, move_x=0.0, move_y=0.0, rotate=0.0, repeat="none", count=6, gap=0.0)


def _white(tmp_path, size=(100, 100)):
    p = tmp_path / "in.png"
    Image.new("L", size, 255).save(p)
    return p


def _lit_box_mm(path):
    with Image.open(path) as im:
        left, top, right, bottom = im.getbbox()
    mm = 120.0 / art_layout.CANVAS_PX
    return (left * mm - 60, 60 - top * mm, right * mm - 60, 60 - bottom * mm)


def test_picture_is_sized_and_moved_in_mm_with_y_up(tmp_path):
    out = art_layout.compose(_white(tmp_path, (200, 100)), tmp_path / "out.png", **{**LAYOUT, "move_x": 10.0, "move_y": 30.0})
    assert _lit_box_mm(out) == pytest.approx((-10, 40, 30, 20), abs=0.1)  # 40 x 20 mm: not stretched or cropped


def test_rotation_is_clockwise(tmp_path):
    src = tmp_path / "arrow.png"
    im = Image.new("L", (100, 100), 0)
    im.paste(255, (40, 0, 60, 20))  # a mark at the top
    im.save(src)
    out = art_layout.compose(src, tmp_path / "out.png", **{**LAYOUT, "rotate": 90.0})
    left, top, right, bottom = _lit_box_mm(out)
    assert left > 10 and abs(top + bottom) < 1  # now at 3 o'clock


def test_ring_and_grid_repeat_the_picture():
    ring = art_layout.placements(10, 10, 0, 40, 0, "ring", 4, 0)
    assert [(round(x), round(y), round(r)) for x, y, r in ring] == [(0, 40, 0), (40, 0, 90), (0, -40, 180), (-40, 0, 270)]
    grid = art_layout.placements(30, 30, 0, 0, 0, "grid", 6, 0)
    assert {x for x, _, _ in grid} == {-60, -30, 0, 30, 60}


def test_dithered_square_art_is_passed_through_untouched(tmp_path):
    src = _white(tmp_path)
    assert art_layout.is_untouched(src, 116.0, 0.0, 0.0, 0.0, "none")
    assert not art_layout.is_untouched(src, 116.0, 1.0, 0.0, 0.0, "none")
    assert not art_layout.is_untouched(_white(tmp_path, (200, 100)), 116.0, 0.0, 0.0, 0.0, "none")


def test_shades_turn_grey_into_dots_of_the_same_brightness(tmp_path):
    src = tmp_path / "grey.png"
    Image.new("L", (100, 100), 64).save(src)
    out = art_layout.compose(src, tmp_path / "out.png", **{**LAYOUT, "width": 60.0, "shades": True})
    with Image.open(out) as im:
        assert set(im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()) == {0, 255}
        inside = im.crop(im.getbbox()).histogram()
    assert inside[255] / (inside[0] + inside[255]) == pytest.approx(64 / 255, abs=0.01)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_preview_uses_the_same_placements():
    js = re.search(r"^function artPlacements\(.*?^}", APP_JS.read_text(encoding="utf-8"), re.M | re.S).group(0)
    cases = [(30, 20, 5, 12, 25, "none", 6, 0), (30, 20, 5, 12, 25, "ring", 5, 0), (18, 9, -7, 3, 30, "grid", 6, 2.5)]
    calls = [f"artPlacements({w},{h},{json.dumps(dict(moveX=x, moveY=y, rotate=r, repeat=rep, count=n, gap=g))})"
             for w, h, x, y, r, rep, n, g in cases]
    out = subprocess.run(["node", "-e", f"{js}\nconsole.log(JSON.stringify([{','.join(calls)}]))"],
                         capture_output=True, text=True, check=True).stdout
    for case, got in zip(cases, json.loads(out)):
        want = art_layout.placements(*case)
        assert len(got) == len(want)
        for a, b in zip(got, want):
            assert a == pytest.approx(b, abs=1e-6)
