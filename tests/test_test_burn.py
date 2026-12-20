"""The laser-off test burn (docs/specs/mock-drive.md section 7.3), kept for the mock drive.

The app no longer offers it: the UI shows it only when GET /api/settings says mock: true. The server `dummy` path stays, with
these rules: it checks the drive first, refuses BD-R and DVD+R up front, never counts against a batch, never gets a serial,
never deletes the ISO, never sets in_drive and never needs the PIN."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("mock_drive")  # laser-off test burns are mock-drive only

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import disc_id  # noqa: E402
from test_disc_id import make_output  # noqa: E402

REFUSAL = "A laser-off test is not possible on BD-R / DVD+R: the disc format has no test mode. Use Check drive instead."


def snap(media="DVD-R", fmt="dvd", blank=True, **gr):
    guard = {"status": "ok", "title": f"{media} Ready", "detail": "", "format": fmt, "media_type": media,
             "is_bdr": fmt == "bdr", **gr}
    return {"no_disc": False, "is_blank": blank, "drive_model": "TEST", "media_type": media, "mid": "X", "free_sectors": 2_000_000,
            "guardrail": guard}


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


@pytest.fixture()
def drive(client, monkeypatch):
    """The probe answers `drive.snap`; start_job is recorded and starts nothing."""
    srv = client.srv
    state = type("Drive", (), {})()
    state.snap, state.probes, state.started = snap(), 0, []
    monkeypatch.setattr(srv, "_require_drive", lambda: None)

    async def probe():
        state.probes += 1
        return dict(state.snap)

    def start(kind, label, cmd, cwd, uses_drive=False, meta=None):
        state.started.append({"label": label, "cmd": cmd, "meta": meta})
        return srv.Job(id="s", kind=kind, title=label, cmd=cmd, cwd=str(cwd), meta=meta)

    monkeypatch.setattr(srv, "_probe_drive_snapshot", probe)
    monkeypatch.setattr(srv, "start_job", start)
    return state


def test_a_test_burn_checks_the_drive_and_starts_xorriso_dummy(client, drive):
    d = make_output(client.srv)
    r = client.post("/api/burn", data={"item_id": d.name, "dummy": "true", "engine": "growisofs"})
    assert r.status_code == 200 and drive.probes == 1
    started = drive.started[0]
    assert started["label"].startswith("[TEST BURN]") and "-dummy" in started["cmd"] and started["cmd"][0] == "xorriso"
    assert started["meta"]["dummy"] is True and not started["meta"].get("stamp_serial")
    assert "media_id" not in started["meta"]


@pytest.mark.parametrize("media,fmt", [("BD-R", "bdr"), ("BD-RE", "bdr"), ("DVD+R", "dvd"), ("DVD+RW", "dvd"), ("DVD+R DL", "dvd"),
                                       ("DVD-RAM", "dvd")])
def test_a_test_burn_is_refused_up_front_on_a_disc_without_test_mode(client, drive, media, fmt):
    drive.snap = snap(media, fmt)
    d = make_output(client.srv)
    r = client.post("/api/burn", data={"item_id": d.name, "dummy": "true"})
    assert r.status_code == 409 and r.json()["detail"] == REFUSAL
    assert drive.started == []


@pytest.mark.parametrize("media", ["DVD-R", "DVD-RW", "CD-R"])
def test_a_test_burn_runs_on_media_that_have_test_write(client, drive, media):
    drive.snap = snap(media, "dvd", is_cd=media.startswith("CD"))
    d = make_output(client.srv)
    assert client.post("/api/burn", data={"item_id": d.name, "dummy": "true"}).status_code == 200


def test_a_bd_iso_is_refused_before_the_drive_is_asked(client, drive):
    d = make_output(client.srv, media_type="bdr")
    r = client.post("/api/burn", data={"item_id": d.name, "dummy": "true"})
    assert r.status_code == 409 and r.json()["detail"] == REFUSAL and drive.probes == 0


def test_a_test_burn_with_no_disc_is_refused(client, drive):
    drive.snap = {**snap(), "no_disc": True, "guardrail": {"status": "empty", "title": "No disc"}}
    d = make_output(client.srv)
    r = client.post("/api/burn", data={"item_id": d.name, "dummy": "true"})
    assert r.status_code == 409 and "No disc" in r.json()["detail"]


def test_a_test_burn_does_not_block_on_a_written_disc(client, drive):
    drive.snap = snap(blank=False, status="warn", title="Disc is Already Written (Not Blank)")
    d = make_output(client.srv)
    assert client.post("/api/burn", data={"item_id": d.name, "dummy": "true"}).status_code == 200
    assert client.post("/api/burn", data={"item_id": d.name, "dummy": "false"}).status_code in (200, 409)


def test_a_test_burn_never_touches_the_batch_the_serial_or_the_iso(client, drive, monkeypatch):
    srv = client.srv
    d = make_output(srv, project_id="proj1")
    disc_id.stamp_iso(d / "disc.iso", "BURNME22", reserved=True)
    before = (d / "disc.iso").read_bytes()
    meta_before = (d / "meta.json").read_text()
    client.post("/api/burn", data={"item_id": d.name, "dummy": "true"})
    meta = drive.started[0]["meta"]
    assert meta["dummy"] is True and meta["stamp_serial"] is False
    job = srv.Job(id="t", kind="burn", title="t", cmd=[], cwd="/", uses_drive=True, meta=meta)
    job.status = "done"
    saved = []
    monkeypatch.setattr(srv, "_save_batch", lambda b: saved.append(b))
    monkeypatch.setattr(srv, "_load_settings", lambda: {"delete_iso_after_burn": True})
    srv._record_burn_in_batch(job)
    srv._maybe_delete_iso_after_burn(job)
    assert saved == []  # nothing counted, nothing logged, in_drive untouched
    assert (d / "disc.iso").read_bytes() == before and (d / "meta.json").read_text() == meta_before


def test_a_test_burn_needs_no_pin(client, drive, monkeypatch):
    srv = client.srv
    seen = []

    async def guard(actor, pin):
        seen.append(pin)

    monkeypatch.setattr(client.app.state.site_auth, "guard_real_burn", guard)
    d = make_output(srv)
    client.post("/api/burn", data={"item_id": d.name, "dummy": "true"})
    assert seen == []
    client.post("/api/burn", data={"item_id": d.name, "dummy": "false"})
    assert len(seen) == 1


def test_the_mcp_schema_keeps_dry_run_and_simulate_apart(client):
    import mcp_burn

    text = Path(mcp_burn.__file__).read_text()
    assert "This is not the laser-off test burn" in text and "Not offered in the normal app" in text


def test_the_app_offers_the_test_burn_only_in_mock_mode():
    html = (ROOT / "app/static/index.html").read_text()
    js = (ROOT / "app/static/app.js").read_text()
    group = re.search(r'<div class="([^"]*)">\s*<label class="checkbox-inline">\s*<input type="checkbox" id="burn-dummy"', html)
    assert group and "hidden" in group.group(1).split()  # hidden until /api/settings says mock
    assert "function mockMode() { return !!appSettings?.mock; }" in js
    assert "if (!mockMode()) return false;" in js
    assert "Dry-run" not in js and "Dry Run" not in js and "Dry-Run" not in js and "Dry Run" not in html
    assert 'dummy ? "Start test burn" : "Burn"' in js
