"""Track Alignment Test disc: API, MCP and the render worker allow-lists."""

import json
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


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        yield c


@pytest.fixture()
def built(client, monkeypatch):
    """Records (title, cmd, meta.json) of started jobs without running them."""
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


def test_track_alignment_runs_its_own_cli_command(client, built):
    r = client.post(URL, data={"pattern": "track-alignment", "preset": "dvd-5-120mm"})
    assert r.status_code == 200, r.text
    title, cmd, meta = built[-1]
    assert cmd[:2] == ["holostudio3d", "track-alignment-test"] and cmd[-2] == "--preset" and cmd[-1].startswith("file:hb-idtail-")  # the preset with the disc ID strip left free
    assert meta["kind"] == meta["name"] == "track-alignment-test" and "track alignment test ISO" in title


def test_rainbow_stays_the_default(client, built):
    assert client.post(URL, data={"name": "pytest-rainbow"}).status_code == 200
    title, cmd, meta = built[-1]
    assert cmd[:2] == ["holostudio3d", "diffraction-test"] and meta["kind"] == "diffraction-test"
    assert title == "Build rainbow diffraction test ISO: pytest-rainbow"
    assert client.post(URL, data={"name": "pytest-bdr", "preset": "bdr-25-htl"}).status_code == 200
    assert built[-1][0] == "Build BD-R 25GB 7-band TIR test ISO: pytest-bdr" and built[-1][1] == []


def test_bdr_and_unknown_patterns_are_rejected(client, built):
    r = client.post(URL, data={"pattern": "track-alignment", "preset": "bdr-25-htl"})
    assert r.status_code == 400 and "DVD-R only" in r.json()["detail"]
    assert client.post(URL, data={"pattern": "nope"}).status_code == 400
    assert not built


def test_both_allow_lists_have_the_command():
    for name in ("app/render_worker.py", "worker/holoburn_worker.py"):
        assert '"track-alignment-test"' in re.search(r"^ALLOWED.*?^}", (ROOT / name).read_text(), re.S | re.M).group(0)


def test_led_preview_knows_every_test_disc(client):
    import holo_preview
    import server

    assert {kind for kind, _ in server.TEST_DISC_PATTERNS.values()} <= set(holo_preview.DISC_FRAC)


def test_ui_key_matches_the_layout():
    cs = (ROOT / "cli-patch/TrackAlignmentLayout.cs").read_text()
    rings = re.findall(r"new\(RingKind\.(\w+)(?:, ([\d.]+))?\)", cs.split("Rings =")[1].split("];")[0])
    assert len(rings) == 12
    html = (ROOT / "app/static/index.html").read_text().split('id="form-tracktest"')[1].split("</form>")[0]
    shown = re.findall(r'spec-ring">R(\d+)</span><code>([^<]+)</code>', html)
    assert shown == [(str(i), f"{um} µm" if um else "–") for i, (_, um) in enumerate(rings, 1)]
    by_length = sorted((i for i, (_, um) in enumerate(rings, 1) if um), key=lambda i: -float(rings[i - 1][1]))
    assert f"rings {', '.join(map(str, by_length))} (" in (ROOT / "app/static/app.js").read_text()
