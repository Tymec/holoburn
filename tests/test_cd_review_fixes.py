"""Regression tests for the CD review findings (docs/specs/cd-support.md). Mock only: no drive, no disc."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cd_calibrate_burn import ATIP, CD_ENTRY, cd_output, client, drive, make_batch, run_export_job, sparse  # noqa: E402,F401

import media_kinds  # noqa: E402


def test_an_export_name_that_matches_a_builtin_cd_preset_is_refused(client, drive):
    make_batch(client.srv, capacity_sectors=ATIP)
    for name in ("Ritek Medical Aqua", "cd-80", "CD-74"):
        r = client.post("/api/calibrate/export", data={"preset_name": name})
        assert r.status_code == 400 and "built-in" in r.json()["detail"], name
    assert drive.started == []


def test_a_preset_file_in_the_folder_wins_over_a_builtin_of_the_same_id(tmp_path):
    (tmp_path / "cd-80.json").write_text(json.dumps({"cdPresets": [dict(CD_ENTRY, id="cd-80", sectors=123_456)]}))
    assert media_kinds.cd_preset_entry("cd-80", tmp_path)["sectors"] == 123_456
    assert media_kinds.cd_preset_entry("cd-80", tmp_path / "none")["id"] == "cd-80"  # no file: the built-in


def test_a_cd_export_never_marks_an_old_batch_that_has_no_media_field(client):
    srv = client.srv
    make_batch(srv, media="", name="Verbatim DVD-R")
    pfile = srv.PRESETS_DIR / "cd.json"
    pfile.write_text(json.dumps({"cdPresets": [CD_ENTRY]}))
    job = run_export_job(srv, {"preset_file": str(pfile), "media_id": "", "media": "cd", "capacity_sectors": ATIP})
    b = srv._load_batch()
    assert job.status == "done" and not b["calibrated"] and b.get("media") != "cd"


def test_an_export_on_a_cd_batch_with_no_cd_in_the_drive_is_a_cd_export(client, drive):
    make_batch(client.srv, capacity_sectors=ATIP)
    drive.in_drive = ("", "dvd", True)
    assert client.post("/api/calibrate/export", data={"preset_name": "ritek-x"}).status_code == 200
    assert drive.started[0]["meta"]["media"] == "cd" and "--media" in drive.started[0]["cmd"]


def test_a_dvd_preset_never_marks_a_cd_batch_calibrated(client):
    srv = client.srv
    make_batch(srv)
    pfile = srv.PRESETS_DIR / "dvd-measured.json"
    pfile.write_text(json.dumps({"dvdPresets": [{"id": "dvd-measured", "name": "x"}]}))
    run_export_job(srv, {"preset_file": str(pfile), "media_id": "", "media": "dvd"})
    assert not srv._load_batch()["calibrated"]


def test_mcp_calibrate_passes_media_through(client, monkeypatch):
    import mcp_tools
    srv = client.srv
    seen = {}

    async def fake_random(media=None):
        seen["random"] = media
        return {"id": "j", "kind": "calibrate-random", "status": "running"}

    async def fake_export(preset_name="", sectors=None, quadratic=False, media=None):
        seen["export"] = {"media": media}
        return {"id": "j", "kind": "calibrate-export", "status": "running"}

    monkeypatch.setattr(srv, "calibrate_random", fake_random)
    monkeypatch.setattr(srv, "calibrate_export", fake_export)
    r = client.post("/api/assistants", json={"name": "cd-review", "where": "pytest", "type": "mcp"})
    h = {"Authorization": f"Bearer {r.json()['secret']}", "Accept": "application/json, text/event-stream"}
    for args in ({"action": "make_random_iso", "media": "cd"}, {"action": "export_preset", "media": "cd", "preset_name": "p"}):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "calibrate", "arguments": args}}
        resp = client.post("/mcp", json=body, headers=h)
        assert resp.status_code == 200, resp.text
        assert not resp.json()["result"].get("isError"), resp.text
    assert seen["random"] == "cd" and seen["export"]["media"] == "cd"
    assert "__calibration_random_cd__" in Path(mcp_tools.__file__).read_text()  # the tool text names the CD image


def test_the_mcp_preflight_treats_the_cd_measuring_image_as_cd(client, drive):
    import mcp_burn
    srv = client.srv
    sparse(srv.CALIB_DIR / "random-cd.iso", ATIP)
    pre = asyncio.run(mcp_burn.burn_preflight(srv, "__calibration_random_cd__"))
    assert pre["media_type"] == "cd"
    assert not any("mismatch" in p for p in pre["problems"])


def test_a_burn_request_allows_cd_speed_above_16_only_for_a_cd(client, drive):
    from test_disc_id import make_output
    srv = client.srv
    r = client.post("/api/assistants", json={"name": "cd-speed", "where": "pytest", "type": "rest"})
    h = {"Authorization": f"Bearer {r.json()['secret']}"}
    cd = cd_output(srv, ATIP)
    dvd = make_output(srv)
    ok = client.post("/api/burn-requests", json={"iso_id": cd.name, "speed": 40}, headers=h)
    assert "speed must be" not in ok.text, ok.text
    bad = client.post("/api/burn-requests", json={"iso_id": dvd.name, "speed": 40}, headers=h)
    assert bad.status_code == 400 and "1-16" in bad.text


def test_force_override_still_refuses_a_cd_image_bigger_than_the_known_capacity(client, drive):
    make_batch(client.srv, capacity_sectors=ATIP)
    d = cd_output(client.srv, ATIP + 3)
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4", "force_override": "true"})
    assert r.status_code == 409 and "Rebuild" in r.json()["detail"]
    assert drive.started == []
