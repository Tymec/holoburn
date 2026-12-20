"""M4.6 package B: server-side Physical LED render (app/holo_preview.py) and view target=output_hologram."""

import base64
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import holo_preview as hp  # noqa: E402

FRAC = hp.DISC_FRAC["hologram"]


def disc_layout(n=512, ring_mm=(30, 40), frac=FRAC):
    """A synthetic disc layout: black, with one white ring in the data zone (60 mm = the rim)."""
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    r_mm = np.hypot(xx + 0.5 - n / 2, yy + 0.5 - n / 2) / (n / 2 * frac) * 60.0
    a = np.where((r_mm >= ring_mm[0]) & (r_mm <= ring_mm[1]), 255, 0).astype(np.uint8)
    return Image.fromarray(np.stack([a, a, a], -1), "RGB")


def mm_pixels(img, r_mm, size, frac=hp.SHADER_RIM):
    """Pixels of a rendered image at a radius (mm, 60 = rim) on 8 angles."""
    out = []
    for k in range(8):
        ang = k * np.pi / 4 + 0.3
        rr = r_mm / 60.0 * frac * size / 2
        out.append(np.asarray(img)[int(size / 2 - rr * np.cos(ang)), int(size / 2 + rr * np.sin(ang))].astype(float))
    return np.array(out)


def test_cie_and_spectral_constants_match_the_js_formulas():
    # constants computed with float64 from the formulas in app.js (cie1931WavelengthToRGB, spectralSum)
    assert hp.cie1931_rgb(550.0) == pytest.approx([0.0, 1.4455500028, 0.0], abs=2e-3)
    assert hp.spectral_sum(740.0) == pytest.approx([0, 0, 0])  # 740 is excluded; 370 and 246 are out of range
    assert hp.spectral_sum(600.0) == pytest.approx([2.8140727956, 0.1913910125, 0.0], abs=3e-3)
    assert hp.spectral_sum(1100.0) == pytest.approx([0.0, 0.7950525015, 0.0], abs=3e-3)
    assert hp.spectral_sum(1300.0) == pytest.approx([0.4579150868, 0.0, 0.3701816634], abs=3e-3)  # 2nd and 3rd orders


def test_render_size_hub_outside_and_signal():
    n = 384
    img = hp.render_led(disc_layout(), size=n, disc_frac=FRAC, show_led=False)
    assert img.mode == "RGB" and img.size == (n, n)
    bg = (8, 11, 18)  # round(bgStudio * 255)
    a = np.asarray(img)
    assert tuple(a[n // 2, n // 2]) == bg  # spindle hole
    assert tuple(a[2, 2]) == bg and tuple(a[n - 3, n - 3]) == bg  # outside the disc
    ring = mm_pixels(img, 35, n).sum(1).mean()
    plain = mm_pixels(img, 50, n).sum(1).mean()
    assert ring > plain + 60  # data-zone pixels with signal are brighter than without


def test_dvd_and_bdr_differ_and_off_mode_changes_background():
    src = disc_layout()
    dvd = np.asarray(hp.render_led(src, size=256, disc_frac=FRAC)).astype(int)
    bdr = np.asarray(hp.render_led(src, size=256, disc_frac=FRAC, is_bdr=True)).astype(int)
    assert np.abs(dvd - bdr).mean() > 1
    mix = np.asarray(hp.render_led(src, size=256, disc_frac=FRAC, off_mode="mix")).astype(int)
    assert np.abs(dvd - mix).mean() > 0.5
    assert np.abs(dvd - np.asarray(hp.render_led(src, size=256, disc_frac=FRAC, led_az_deg=180)).astype(int)).mean() > 1


def test_led_dot_on_the_rim():
    img = hp.render_led(disc_layout(), size=512, disc_frac=FRAC, led_az_deg=90)
    off = hp.render_led(disc_layout(), size=512, disc_frac=FRAC, led_az_deg=90, show_led=False)
    x, y = int(256 + 512 * 0.478), 256
    assert np.asarray(img)[y, x].sum() > np.asarray(off)[y, x].sum() + 100


def test_timing():
    src = disc_layout(1024)
    t = time.perf_counter()
    hp.render_led(src, size=1024, disc_frac=FRAC)
    assert time.perf_counter() - t < 10
    src = disc_layout(512)
    t = time.perf_counter()
    hp.render_led(src, size=256, disc_frac=FRAC)
    assert time.perf_counter() - t < 1


def test_source_checks(tmp_path):
    sq = tmp_path / "a-map.png"
    disc_layout(64).save(sq)
    wide = tmp_path / "a-views.png"
    Image.new("RGB", (300, 100)).save(wide)
    assert hp.open_source(sq, "hologram")[1] == FRAC
    with pytest.raises(hp.PreviewError, match="not a disc layout"):
        hp.open_source(wide, "hologram")
    with pytest.raises(hp.PreviewError, match="not a disc layout"):
        hp.open_source(sq, "art-2d")


def test_cache_hit_and_prune(tmp_path, monkeypatch):
    out = tmp_path / "outputs" / "o1"
    out.mkdir(parents=True)
    src = out / "o1-map.png"
    disc_layout(128).save(src)
    before = sorted(p.name for p in out.iterdir())
    params = {"led_az_deg": 0, "led_el_deg": 62, "tilt_deg": 0.0, "spin_deg": 0, "off_mode": "dark", "view_dist_cm": 40,
              "is_bdr": False, "size": 256}
    p1, cached1 = hp.render_to_cache(tmp_path, "o1", src, "hologram", params)
    p2, cached2 = hp.render_to_cache(tmp_path, "o1", src, "hologram", params)
    assert (cached1, cached2) == (False, True) and p1 == p2
    assert p1.parent == tmp_path / "cache" / "holo-led" and Image.open(p1).size == (256, 256)
    assert sorted(p.name for p in out.iterdir()) == before  # never writes into the output folder
    monkeypatch.setattr(hp, "CACHE_MAX_FILES", 2)
    for az in (10, 20, 30, 40):
        hp.render_to_cache(tmp_path, "o1", src, "hologram", {**params, "led_az_deg": az})
    assert len(list(p1.parent.glob("*.png"))) <= 3


# ───────────────────────── view output_hologram ─────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.server = server
        yield c


@pytest.fixture(scope="module")
def key(client):
    r = client.post("/api/assistants", json={"name": "holo", "where": "pytest", "type": "mcp"})
    assert r.status_code == 201, r.text
    return r.json()["secret"]


def call(client, key, name, **args):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["result"]


@pytest.fixture()
def output(client):
    d = Path(client.server.OUTPUTS_DIR) / "20260102-000000_pytest-led"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"name": "led", "kind": "hologram", "preset": "dvd-5-120mm", "media_type": "dvd"}))
    (d / "project.json").write_text(json.dumps({"name": "led", "kind": "hologram", "params": {"off_mode": "mix"}}))
    disc_layout(300).save(d / "led-map.png")
    Image.new("RGB", (300, 100)).save(d / "led-views.png")
    (d / "led.iso").write_bytes(b"")
    yield d
    import shutil

    shutil.rmtree(d, ignore_errors=True)


def images(res):
    return [c for c in res["content"] if c["type"] == "image"]


def test_view_output_hologram(client, key, output):
    res = call(client, key, "view", target="output_hologram", id=output.name, max_px=256)
    assert res["isError"] is False, res["content"][0]["text"]
    assert len(images(res)) == 1
    png = Image.open(io.BytesIO(base64.b64decode(images(res)[0]["data"])))
    assert png.size == (256, 256)
    r = res["structuredContent"]["render"]
    assert r["off_mode"] == "mix" and r["is_bdr"] is False and r["disc_frac"] == FRAC and r["led_el"] == 62 and r["cached"] is False
    again = call(client, key, "view", target="output_hologram", id=output.name, max_px=256)
    assert again["structuredContent"]["render"]["cached"] is True
    assert call(client, key, "view", target="output_hologram", id=output.name, max_px=256, off_mode="dark")["structuredContent"]["render"]["off_mode"] == "dark"


def test_view_output_hologram_sweep_and_errors(client, key, output):
    res = call(client, key, "view", target="output_hologram", id=output.name, max_px=256, sweep=True)
    assert res["isError"] is False and len(images(res)) == 4
    assert [r["led_az"] for r in res["structuredContent"]["render"]] == [0, 90, 180, 270]
    bad = call(client, key, "view", target="output_hologram", id=output.name, file="led-views.png")
    assert bad["isError"] and "not a disc layout" in bad["content"][0]["text"]
    assert call(client, key, "view", target="output_hologram", id="nope")["isError"]
    assert call(client, key, "view", target="output_hologram", id=output.name, file="meta.json")["isError"]
    (output / "meta.json").write_text(json.dumps({"name": "led", "kind": "art-2d", "preset": "dvd-5-120mm"}))
    assert "not a disc layout" in call(client, key, "view", target="output_hologram", id=output.name)["content"][0]["text"]
    assert not list(output.glob("*.tmp")) and sorted(p.name for p in output.glob("*.png")) == ["led-map.png", "led-views.png"]


def test_view_output_hologram_new_render_budget(client, output, monkeypatch):
    import mcp_tools

    monkeypatch.setattr(mcp_tools, "LED_RENDERS_PER_MIN", 2)
    r = client.post("/api/assistants", json={"name": "led-budget", "where": "pytest", "type": "mcp", "scope": "read"})
    assert r.status_code == 201, r.text
    k = r.json()["secret"]
    try:
        for az in (10, 20):
            assert call(client, k, "view", target="output_hologram", id=output.name, max_px=64, led_az=az)["isError"] is False
        over = call(client, k, "view", target="output_hologram", id=output.name, max_px=64, led_az=30)
        assert over["isError"] and "Too many new LED renders" in over["content"][0]["text"]
        # Cached parameters still come back, and other keys have their own budget.
        cached = call(client, k, "view", target="output_hologram", id=output.name, max_px=64, led_az=10)
        assert cached["isError"] is False and cached["structuredContent"]["render"]["cached"] is True
    finally:
        mcp_tools._led_renders.clear()


def test_tools_list_still_small_and_complete(client, key):
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=h)
    assert len(r.content) <= 48 * 1024 and len(r.json()["result"]["tools"]) == 32
