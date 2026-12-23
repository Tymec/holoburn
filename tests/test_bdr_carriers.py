"""BD-R carriers: one grating per view, never more views than carriers, and a dark background (audit 19-1, 19-2)."""

from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import jsharness

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "scripts")]
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bdr_carriers  # noqa: E402
import bluray  # noqa: E402

BD = "bdr-25-htl"
PRIMARIES = [p.id for p in bluray.PRESET_BYTE_PATTERNS]


def period(cid):
    return bluray.PRESET_PATTERN_MAP[cid].grating_um


def png(path, size=120):
    Image.fromarray((np.indices((size, size)).sum(0) % 256).astype(np.uint8)).save(path)
    return path


# sha256 of the picture data of small images built before the view carriers changed (commit 66fc983)
ONE_VIEW = {
    "hologram": "93400bbb787c03df5f93659592b35e9196ad612a0dcb2140a220552e9b8f6c0f",
    "tilt": "a4153407d33ce1e15b7e4733d23e502493ecaa69bec78a027f2a4f27b5c44c97",
    "art2d": "a4153407d33ce1e15b7e4733d23e502493ecaa69bec78a027f2a4f27b5c44c97",
}


@pytest.mark.parametrize("kind", ONE_VIEW)
def test_one_view_output_is_byte_identical(kind, monkeypatch, tmp_path):
    """The default bright and dark carriers are burn-verified: a disc with one view must not change."""
    monkeypatch.setattr(bluray, "_compute_bdr_cluster_count", lambda *a, **k: 48)
    out = tmp_path / "o.iso"
    if kind == "hologram":
        view = (np.add.outer(np.arange(48), np.arange(64)) % 50 / 49).astype(np.float32)
        bluray.build_bdr_hologram_iso(out, [view], full_disc=True, width_mm=116, volume_id="T")
    elif kind == "tilt":
        bluray.build_bdr_tilt_iso(out, [png(tmp_path / "a.png")], volume_id="T")
    else:
        bluray.build_bdr_art2d_iso(out, png(tmp_path / "a.png"), volume_id="T")
    data = np.fromfile(out, np.uint8)[8 * 65536 :]  # the first clusters hold the file system, with its date
    out.unlink()
    assert hashlib.sha256(data.tobytes()).hexdigest() == ONE_VIEW[kind]


@pytest.mark.parametrize("cid", list(bluray.PRESET_PATTERN_MAP))
def test_the_listed_grating_is_what_the_channel_path_makes(cid):
    p = bluray.PRESET_PATTERN_MAP[cid]
    um, share = bdr_carriers.main_grating(p.bytes)  # also exits when a mark leaves 2T-8T
    assert um == pytest.approx(p.grating_um, rel=0.01) and share == pytest.approx(p.grating_share, abs=0.02)


@pytest.mark.parametrize("primary", [*PRIMARIES, *bluray.BDR_VIEW_CARRIERS, "unknown"])
@pytest.mark.parametrize("n", [2, 3])
def test_every_view_has_its_own_period_in_order(primary, n):
    ids = bluray.bdr_view_carriers(n, primary)
    periods = [period(c) for c in ids]
    assert len(ids) == n and all(b / a > 1.2 for a, b in zip(periods, periods[1:])), periods
    assert all(p > 0.55 and bluray.PRESET_PATTERN_MAP[c].grating_share >= 0.5 for p, c in zip(periods, ids))
    if primary in ("11", "44", "09", "4892", "34"):
        assert primary in ids


def test_a_view_is_dim_where_another_view_is_seen():
    _, seen = bdr_carriers.crosstalk([bluray.PRESET_PATTERN_MAP[c].bytes for c in bluray.BDR_VIEW_CARRIERS])
    assert (seen - np.eye(3)).max() < 0.25, seen
    _, old = bdr_carriers.crosstalk([(0x11,), (0x44,), (0x09,)])
    assert old.min() > 0.8, old  # what the first three views used to be: one angle


def test_one_view_gets_the_chosen_carrier():
    assert all(bluray.bdr_view_carriers(1, p) == [p] for p in PRIMARIES)
    assert PRIMARIES == ["aa", "779de779de", "0b72", "11", "44", "09", "9e"]  # the seven bands of the test disc


def captured(monkeypatch, build, *args, **kw):
    got, log = {}, []
    monkeypatch.setattr(bluray, "_stream_bdr_iso", lambda *a, **k: got.update(bright=a[4], dark=a[5]) or {})
    build(*args, emit=log.append, **kw)
    return got["bright"], got["dark"], " ".join(log)


def test_builders_use_the_view_carriers_and_say_they_are_untested(monkeypatch, tmp_path):
    view = np.ones((20, 20), np.float32)
    first = lambda tiles: [int(np.asarray(t).flat[0]) for t in tiles]  # noqa: E731
    bright, dark, log = captured(monkeypatch, bluray.build_bdr_hologram_iso, tmp_path / "h.iso", [view] * 3)
    assert first(bright) == [0x34, 0x48, 0x11] and first([dark]) == [0xAA] and "untested on a real disc" in log
    pics = [png(tmp_path / f"{i}.png") for i in range(3)]
    bright, dark, log = captured(monkeypatch, bluray.build_bdr_tilt_iso, tmp_path / "t.iso", pics)
    assert first(bright) == [0x11, 0x48, 0x34] and "untested on a real disc" in log  # picture 1: the longest period
    _, _, log = captured(monkeypatch, bluray.build_bdr_hologram_iso, tmp_path / "h.iso", [view])
    assert "untested" not in log


def test_builders_refuse_a_fourth_view(monkeypatch, tmp_path):
    monkeypatch.setattr(bluray, "_stream_bdr_iso", lambda *a, **k: {})  # never write 25 GB, even when it fails
    with pytest.raises(ValueError, match="at most 3 views"):
        bluray.build_bdr_hologram_iso(tmp_path / "h.iso", [np.ones((20, 20), np.float32)] * 4)
    with pytest.raises(ValueError, match="at most 3 tilt images"):
        bluray.build_bdr_tilt_iso(tmp_path / "t.iso", [png(tmp_path / "a.png")] * 4)


def test_catalog_says_what_is_untested():
    cat = bluray.get_carrier_catalog()
    assert cat["multi_view"]["max_views"] == 3 and cat["multi_view"]["tested_on_disc"] is False
    assert "untested" in cat["multi_view"]["note"]
    assert "Pure 8T" not in str(cat)


def test_the_test_disc_pictures_hold_one_band_each(tmp_path):
    bdr_carriers.write_pictures(tmp_path)
    for n in (1, 2, 3):
        im = np.asarray(Image.open(tmp_path / f"bdr-view-test-{n}.png"))
        assert im.shape == (1024, 1024) and im[:512].max() == 255
        down = [im[512 + round(r * 1024 / 120), 512] > 0 for r in (31.5, 40.5, 49.5)]
        assert down == [n == 1, n == 2, n == 3]


# --- the server ---------------------------------------------------------------------------------------------------


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    import server

    for name in ("build_bdr_hologram_iso", "build_bdr_tilt_iso"):  # never write 25 GB, even when a check fails
        monkeypatch.setattr(server, name, lambda out, *a, **k: Path(out).write_bytes(b"ISO") and {})
    with TestClient(server.app) as c:
        c.srv = server
        yield c


def upload(field):
    b = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(b, "PNG")
    return (field, ("p.png", b.getvalue(), "image/png"))


@pytest.mark.parametrize("url,data,files", [
    ("hologram", {"mode": "model", "views": 4}, [("model_file", ("m.obj", b"v 0 0 0\n", "text/plain"))]),
    ("hologram", {"mode": "depth", "views": 7}, [upload("image_file")]),
    ("hologram", {"mode": "frames"}, [upload("frame_files")] * 4),
    ("tilt", {}, [upload(f"image{i}") for i in (1, 2, 3, 4)]),
])
def test_the_server_refuses_more_than_three_bd_r_views(client, url, data, files):
    r = client.post(f"/api/generate/{url}", data={"name": "bd-views", "preset": BD, **data}, files=files)
    assert r.status_code == 400 and "at most 3" in r.text, r.text
    assert not [p for p in Path(client.srv.OUTPUTS_DIR).iterdir() if p.name.endswith("_bd-views")]


@pytest.mark.parametrize("off_mode", ["dark", "fixed", "mix"])
def test_off_mode_is_ignored_on_bd_r_with_a_note(client, monkeypatch, off_mode):
    import time

    seen = {}

    def build(out, views, **kw):
        seen.update(kw)
        Path(out).write_bytes(b"ISO")
        return {}

    monkeypatch.setattr(client.srv, "build_bdr_hologram_iso", build)
    r = client.post("/api/generate/hologram", files=[upload("frame_files")] * 2, data={
        "name": f"bd-off-{off_mode}", "preset": BD, "mode": "frames", "off_mode": off_mode, "bdr_dark_carrier": "779de779de"})
    assert r.status_code == 200, r.text
    job = client.srv.JOBS[r.json()["id"]]
    end = time.time() + 20
    while job.finished_at is None and time.time() < end:
        time.sleep(0.02)
    log = " ".join(map(str, job.logs))
    assert seen["dark_carrier_id"] == "779de779de" and "off_mode" not in seen, log
    assert ("off-angle background" in log) == (off_mode != "dark"), log
    assert "untested" in job.meta["bdr_note"]


# --- the page -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("preset,hidden", [(BD, "true"), ("verbatim-dvd-r-azo-43533", "false")])
def test_the_off_angle_background_is_hidden_for_bd_r(preset, hidden):
    jsharness.run(f"""
const state = {{}};
const el = (id) => ({{ value: {preset!r}, dataset: {{}}, classList: {{ toggle: (c, on) => (state[id] = on) }}, querySelector: () => el("select") }});
const $ = (s) => el(s), $$ = () => [];
const document = {{ querySelectorAll: () => [] }};
const isBdrPresetId = (id) => id.startsWith("bdr");
let summaries = 0;
const updateHoloDrawerSummaries = () => summaries++;
const syncMediaLabels = () => {{}}, syncMediaButtons = () => {{}}, syncParallaxUI = () => {{}};
const mediaKindForForm = () => isBdrPresetId({preset!r}) ? "bdr" : "dvd", updateTiltDrawerSummaries = () => {{}}, syncGratingPairUI = () => {{}}, syncBdrCarrierChips = () => {{}};
{jsharness.func("syncBdrPanels")}
syncBdrPanels();
for (const id of ["#holo-offmode-field", '#holo-optics-cards [data-optics="balanced"]', '#holo-optics-cards [data-optics="classic"]'])
  if (state[id] !== {hidden}) throw new Error(id + " " + state[id]);
if (summaries !== 1) throw new Error("chips not refreshed");
""")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    assert 'id="holo-offmode-field"' in html and html.count("untested on a real disc") >= 2 and "Pure 6T" not in html
