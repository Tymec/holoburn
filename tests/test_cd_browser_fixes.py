"""Fixes from the first look at the CD flow in the browser (mock drive): the 2D Art size on a CD, calibration burns in the
batch log, the sidebar tagline and Disc Layout label, the burn modal's capacity box, the mock banner on a phone."""

from __future__ import annotations

import importlib
import io
import os
import re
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
import media_kinds as mk  # noqa: E402

HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/style.css").read_text(encoding="utf-8")


# ── 2D Art size on a CD ──


def test_the_cd_default_width_is_the_data_ring_never_wider_than_the_canvas():
    assert cb.cd_default_width_mm(56.8) == 113.6  # cd-80: the data ring, not the 116 mm of a DVD
    assert cb.cd_default_width_mm(57.93) == 115.0  # a wider measured preset stops at the 115 mm canvas
    assert cb.cd_default_width_mm(50.0) == 100.0
    r1 = mk.cd_entry_geometry(mk.cd_preset_entry("cd-80"))["r1"]
    assert cb.cd_default_width_mm(r1) <= cb.CD_CANVAS_MM


def test_app_js_gives_the_art_form_the_cd_default_size():
    assert "function art2dDefaultWidth" in JS and "function syncArt2dDefaultWidth" in JS
    assert "CD_PICTURE_SQUARE_MM" in re.search(r"function art2dDefaultWidth.*?\n}\n", JS, re.S).group(0)
    assert "art2dDefaultWidth()" in re.search(r"function art2dLayout.*?\n}\n", JS, re.S).group(0)


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


@pytest.fixture()
def started(client, monkeypatch):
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


def _red_square():
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (40, 40), (255, 0, 0)).save(b, "PNG")
    return ("p.png", b.getvalue(), "image/png")


def _painted_mm(cmd):
    """The width, in mm of the 115 mm canvas, of the red picture the engine is handed."""
    from PIL import Image

    i = cmd.index("--input")
    with Image.open(cmd[i + 1]) as im:
        im = im.convert("L")
        bg = im.getpixel((0, 0))  # the corner is the canvas, whatever it is painted
        box = im.point(lambda v: 255 if v != bg else 0).getbbox()
        return (box[2] - box[0]) / im.size[0] * cb.CD_CANVAS_MM


def _art(client, monkeypatch, **data):
    monkeypatch.setattr(client.srv, "_load_batch", lambda: {"media": "cd", "capacity_sectors": 359846, "calibrated": False, "calibrated_preset": ""})
    r = client.post("/api/generate/art2d", data={"name": f"cda-{uuid.uuid4().hex[:8]}", "preset": "cd-80", **data}, files={"image_file": _red_square()})
    assert r.status_code == 200, r.text


def test_art2d_on_a_cd_without_a_size_fits_the_data_ring(client, started, monkeypatch):
    _art(client, monkeypatch)
    assert abs(_painted_mm(started[-1][1]) - 113.6) < 0.3


def test_art2d_on_a_cd_still_takes_an_explicit_size(client, started, monkeypatch):
    _art(client, monkeypatch, width="60")
    assert abs(_painted_mm(started[-1][1]) - 60) < 0.3


def test_a_dvd_keeps_the_116_mm_default():
    import art_layout

    assert art_layout.DEFAULT_WIDTH_MM == 116.0


# ── a calibration burn is not a good disc ──


@pytest.fixture()
def srv(monkeypatch):
    server = importlib.import_module("server")
    state = {"batch": {"id": "B-1", "name": "Verbatim", "total": 10, "burned_good": 0, "void_discs": 0, "history": []}}
    monkeypatch.setattr(server, "_load_batch", lambda: dict(state["batch"]))
    monkeypatch.setattr(server, "_save_batch", lambda b: state.update(batch=b))
    server.state_for_test = state
    return server


def _burn(srv, status, media="dvd", **meta):
    job = srv.Job(id="j1", kind="burn", title="Burn", cmd=[], cwd="/tmp", status=status,
                  meta={"iso": "random-cd.iso", "media_type": media, **meta})
    job.logs = ["  1048576/4700000000 ( 0.0%) @2.0x"] if status != "done" else []
    job._spawned = True  # the burn program ran
    return job


@pytest.mark.parametrize("media", ["cd", "dvd"])
def test_a_finished_calibration_burn_is_logged_as_calibration(srv, media):
    srv.state_for_test["batch"]["media"] = media
    srv._record_burn_in_batch(_burn(srv, "done", media=media, calibration=True))
    b = srv.state_for_test["batch"]
    assert b["history"][-1]["outcome"] == "calibration"
    assert b["burned_good"] == 0 and b["void_discs"] == 1  # the blank is used up, no good disc was made


def test_a_failed_calibration_burn_is_void_and_a_plain_burn_is_good(srv):
    srv._record_burn_in_batch(_burn(srv, "failed", calibration=True))
    assert srv.state_for_test["batch"]["history"][-1]["outcome"] == "void"
    srv._record_burn_in_batch(_burn(srv, "done"))
    b = srv.state_for_test["batch"]
    assert b["history"][-1]["outcome"] == "good" and b["burned_good"] == 1 and b["void_discs"] == 1


def test_the_burn_job_of_a_calibration_image_carries_the_mark():
    src = (ROOT / "app/server.py").read_text(encoding="utf-8")
    assert '"calibration": bool(is_calibration)' in src


# ── the sidebar tagline and the Disc Layout label follow the batch kind ──


def test_tagline_and_layout_label_follow_the_batch():
    assert 'id="app-subtitle"' in HTML
    assert HTML.count("data-disc-layout-label") == 2
    assert "Disc Layout (120 mm DVD-R)" not in HTML
    assert "function syncMediaLabels" in JS
    tag = re.search(r"const APP_TAGLINE = \{(.*?)\};", JS, re.S).group(1)
    assert "CD-R 2D Art" in tag and "DVD-R 3D Hologram" in tag and "BD-R 3D Hologram" in tag
    sync = re.search(r"function syncMediaKind\(\) \{(.*?)\n\}", JS, re.S).group(1)
    assert "syncMediaLabels()" in sync
    assert "syncMediaLabels();" in re.search(r"function syncBdrPanels\(\) \{(.*?)\n\}", JS, re.S).group(1)


# ── the burn modal ──


def test_burn_modal_shows_capacity_and_plain_media_names():
    assert "function cdCapacityLine" in JS and "Image too large" in JS
    assert "function plainMediaType" in JS and "plainMediaType(window._lastDriveInfo?.media_type)" in JS
    assert 'm === "cd" ? "CD-R 700 MB"' in JS  # the burn-request card names a CD, not "cd"


def test_2d_art_outputs_are_disc_images_in_the_iso_list():
    assert '"art-2d"' in re.search(r"const OUT_DISC_KINDS = new Set\(\[(.*?)\]\)", JS).group(1)  # what the 2D Art meta.json says
    assert '"art-2d": "2D Art"' in JS


# ── the mock banner on a phone ──


def test_mock_banner_wraps_in_two_lines_on_a_phone():
    m = re.search(r"@media \(max-width: 560px\) \{\s*body\.mock \{ --mock-h: 44px; \}(.*?)\n\}", CSS, re.S)
    assert m, "no phone rule for the mock banner"
    assert "flex-wrap: wrap" in m.group(1) and "#mock-banner-info" in m.group(1) and "text-overflow: ellipsis" in m.group(1)
