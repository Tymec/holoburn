"""Direction Test disc: API, MCP, the render worker allow-lists and the layout's optics limits."""

import math
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))
URL = "/api/generate/diffraction-test"
CS = (ROOT / "cli-patch/DirectionTestLayout.cs").read_text()


def const(name):
    return float(re.search(rf"\b{name} = (-?[\d.]*\d(?:e-?\d+)?)", CS).group(1))


def array(name):
    return [float(v) for v in re.search(rf"\b{name} = \[([^\]]+)\]", CS).group(1).split(",")]


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        yield c


@pytest.fixture()
def built(client, monkeypatch):
    """Records (title, cmd, meta.json) of started jobs without running them."""
    import json

    import server as srv
    jobs, dirs = [], []

    def fake(kind, title, cmd, cwd, **kw):
        dirs.append(Path(cwd))
        jobs.append((title, cmd, json.loads((Path(cwd) / "meta.json").read_text())))
        return SimpleNamespace(to_dict=lambda: {"id": "t-1", "kind": kind, "title": title, "status": "queued", "log": []})

    monkeypatch.setattr(srv, "start_job", fake)
    yield jobs
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)


def test_direction_test_runs_its_own_cli_command(client, built):
    r = client.post(URL, data={"pattern": "direction-test", "preset": "dvd-5-120mm"})
    assert r.status_code == 200, r.text
    title, cmd, meta = built[-1]
    assert cmd[:2] == ["holostudio3d", "direction-test"] and cmd[-2] == "--preset" and cmd[-1].startswith("file:hb-idtail-")  # the preset with the disc ID strip left free
    assert meta["kind"] == meta["name"] == "direction-test" and "direction test ISO" in title


def test_bdr_is_rejected_by_name(client, built):
    r = client.post(URL, data={"pattern": "direction-test", "preset": "bdr-25-htl"})
    assert r.status_code == 400 and r.json()["detail"] == "The Direction Test is for DVD-R only. Pick a DVD preset."
    assert not built


def test_mcp_offers_the_pattern():
    source = (ROOT / "app/mcp_tools.py").read_text()
    assert 'enum=["rainbow", "track-alignment", "direction-test"]' in source


def test_both_allow_lists_have_the_command():
    for name in ("app/render_worker.py", "worker/holoburn_worker.py"):
        assert '"direction-test"' in re.search(r"^ALLOWED.*?^}", (ROOT / name).read_text(), re.S | re.M).group(0)


def test_led_preview_knows_the_disc():
    import holo_preview

    assert holo_preview.DISC_FRAC["direction-test"] == holo_preview.DISC_FRAC["diffraction-test"]


def test_ui_text_matches_the_layout():
    cm = lambda mm: f"{mm / 10:g}"
    xs, ys = array("EyeX"), array("EyeY")
    assert xs == [-xs[2], 0, xs[2]] and ys[0] == 0
    html = (ROOT / "app/static/index.html").read_text().split('id="form-dirtest"')[1].split("</form>")[0]
    columns = [f"{cm(xs[2])} cm left", "Middle", f"{cm(xs[2])} cm right"]
    assert re.findall(r'<th scope="col">([^<]+)</th>', html) == columns
    rows = re.findall(r'<th scope="row">([^<]+)</th><td>(\d)</td><td>(\d)</td><td>(\d)</td>', html)
    assert rows == [("Right above the hole", "1", "2", "3"), (f"{cm(ys[1])} cm toward you", "4", "5", "6"),
                    (f"{cm(ys[2])} cm toward you", "7", "8", "9")]
    js = (ROOT / "app/static/app.js").read_text().split("card_dirtest: {")[1].split("dirtest_preset: {")[0]
    for text in (html, js):
        assert f"torch {cm(const('LampMm'))} cm straight above the hole" in text
        assert f"about {cm(const('EyeMm'))} cm above the disc" in text
    for value in (xs[2], ys[1], ys[2]):
        assert f"{cm(value)} cm" in js


def test_gratings_stay_within_what_a_dvd_can_hold():
    """Across the tracks at most half a cycle per turn; along them no half cycle shorter than one code word."""
    lamp, eye, wave = const("LampMm"), const("EyeMm"), 550e-6
    assert re.search(r"WavelengthMm = 550e-6", CS)
    xs, ys, px, py = array("EyeX"), array("EyeY"), array("PatchX"), array("PatchY")
    pitch_mm, word_mm = 0.74e-3, 2.13e-3
    reach = const("FrameHalf") + 4

    def frequency(x, y, ex, ey):
        """Cycles per mm, radial and tangential: the gradient of DirectionTestLayout.Cycles."""
        to_lamp, to_eye = math.hypot(x, y, lamp), math.hypot(x - ex, y - ey, eye)
        gx, gy = (x / to_lamp + (x - ex) / to_eye) / wave, (y / to_lamp + (y - ey) / to_eye) / wave
        r = math.hypot(x, y)
        return abs(gx * x + gy * y) / r, abs(gy * x - gx * y) / r

    heads = [(ex, ey) for ey in ys for ex in xs]
    # Each digit is only drawn for its own head position; the side 2 object, turned half a turn, for all nine.
    points = [(px[k % 3] + dx, py[k // 3] + dy, *heads[k]) for k in range(9) for dx in (-2.5, 2.5) for dy in (-3.5, 3.5)]
    points += [(dx, -const("ObjectY") + dy, -ex, -ey) for ex, ey in heads
               for dx in (-reach, 0, reach) for dy in (-reach, reach)]
    # The distance strip at 3 o'clock: digits 1 to 3, head at x = 0 and the three distances.
    points += [(const("StripX") + dx, array("StripY")[k] + dy, 0, ys[k]) for k in range(3) for dx in (-2.5, 2.5) for dy in (-3.5, 3.5)]
    points += [(const("RingOuter") * math.cos(a), const("RingOuter") * math.sin(a), 0, 0) for a in (0, 1, 2, 3, 4, 5)]
    for point in points:
        radial, along = frequency(*point)
        assert radial * pitch_mm < 0.5, point
        assert along * 2 * word_mm < 1, point
    # The digit and object areas stay clear of the lamp-check ring.
    assert math.hypot(reach, const("ObjectY") + reach) < const("RingInner") < const("RingOuter") <= 58


def test_strip_stays_clear_of_the_other_areas():
    """The strip (3 o'clock) sits between the 3 x 3 digits and the ring, and its three digits do not touch."""
    sx, sy = const("StripX"), array("StripY")
    assert sy[1] - sy[0] > 7 and sy[2] - sy[1] > 7  # a digit is 6.3 mm tall
    assert sx - 2.5 > max(array("PatchX")) + 2.5 + 4
    assert math.hypot(sx + 2.5, max(abs(v) for v in sy) + 3.5) < const("RingInner")
