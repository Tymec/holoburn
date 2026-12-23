"""Owner decisions of the audit: what an override may pass, what a key may cancel, and Settings defaults for API callers.

No drive, disc, ISO build or burn program: the drive probe and the job starter are replaced.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    import server

    for name, path in (
        ("SETTINGS_FILE", tmp_path / "settings.json"),
        ("BATCH_FILE", tmp_path / "batch.json"),
        ("BATCHES_FILE", tmp_path / "batches.json"),
        ("OUTPUTS_DIR", tmp_path / "outputs"),
        ("CALIB_DIR", tmp_path / "calibration"),
    ):
        monkeypatch.setattr(server, name, path)
        if name.endswith("_DIR"):
            path.mkdir()
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "JOB_ORDER", [])
    monkeypatch.setattr(server, "_require_drive", lambda: None)
    return server


@pytest.fixture()
def client(srv):
    from fastapi.testclient import TestClient

    return TestClient(srv.app)


@pytest.fixture()
def started(srv, monkeypatch):
    jobs = []

    def start_job(kind, title, cmd, cwd, **kw):
        jobs.append({"kind": kind, "cmd": list(cmd), **kw})
        return srv.Job(id="s", kind=kind, title=title, cmd=list(cmd), cwd=str(cwd), meta=kw.get("meta") or {})

    monkeypatch.setattr(srv, "start_job", start_job)
    return jobs


def _settings(srv, **values):
    srv.SETTINGS_FILE.write_text(json.dumps(values))


def _arg(job, flag):
    cmd = job["cmd"]
    return cmd[cmd.index(flag) + 1] if flag in cmd else None


# ───────────────────────── calibration ─────────────────────────


@pytest.fixture()
def dvd_drive(srv, monkeypatch):
    async def disc():
        return "MID", "dvd", False

    monkeypatch.setattr(srv, "_disc_in_drive_media", disc)


@pytest.mark.parametrize("what", ["timing", "geo"])
def test_a_measurement_without_a_speed_takes_the_saved_one(srv, client, started, dvd_drive, what):
    _settings(srv, **{f"cal_{what}_speed": "4"})
    for data in ({}, {"speed": "8"}, {"speed": "default"}):  # "default": the page's empty field
        assert client.post(f"/api/calibrate/{what}", data={**data, "media": "dvd"}).status_code == 200
    saved, explicit, empty = (_arg(j, "--speed") for j in started)
    assert (saved, explicit, empty) == (srv._probe_speed_arg("4"), srv._probe_speed_arg("8"), None)


def test_a_cd_measurement_does_not_take_the_saved_dvd_speed(srv, client, started, dvd_drive):
    _settings(srv, cal_timing_speed="4")
    assert client.post("/api/calibrate/timing", data={"media": "cd"}).status_code == 200
    assert client.post("/api/calibrate/timing", data={"media": "cd", "speed": "default"}).status_code == 200
    assert started[0]["cmd"] == started[1]["cmd"]


def test_an_export_without_name_or_correction_takes_the_saved_ones(srv, client, started, dvd_drive, monkeypatch):
    _settings(srv, cal_preset_name="my-dvd", cal_quadratic=True)
    seen = []

    def refuse(name, fallback):
        seen.append(name)

    monkeypatch.setattr(srv, "_refuse_builtin_preset_name", refuse)
    client.post("/api/calibrate/export", data={"media": "dvd"})
    client.post("/api/calibrate/export", data={"media": "dvd", "preset_name": "other", "quadratic": "false"})
    assert seen == ["my-dvd", "other"]


# ───────────────────────── holograms ─────────────────────────


def test_holograms_left_out_fields_follow_settings_and_explicit_values_win(srv):
    srv.SETTINGS_FILE.write_text(json.dumps({
        "default_views": 5, "default_turn": 9.0, "default_distance": 55.0, "default_patterns": "classic",
        "default_off_mode": "fixed", "default_detail": 0.1, "default_no_test": True, "default_coverage": "upper",
    }))
    fields = ("views", "turn", "distance", "patterns", "off_mode", "width", "large", "move_x", "move_y", "detail", "no_test")
    blank = dict.fromkeys(fields)
    got = srv._hologram_defaults(blank, patches=False, placed=False, vertical=False)
    assert got == {"views": 5, "turn": 9.0, "distance": 55.0, "patterns": "classic", "off_mode": "fixed", "width": 110.0,
                   "large": True, "move_x": 0.0, "move_y": -8.0, "detail": 0.1, "no_test": True}
    turned = srv._hologram_defaults(blank, patches=False, placed=False, vertical=True)
    assert (turned["move_x"], turned["move_y"]) == (-8.0, 0.0)
    explicit = srv._hologram_defaults({**blank, "no_test": False, "large": False, "move_y": 0.0, "width": 30.0},
                                      patches=False, placed=False, vertical=False)
    assert (explicit["no_test"], explicit["large"], explicit["move_y"], explicit["width"]) == (False, False, 0.0, 30.0)
    # full disc and Fit to ring size and place themselves; test patches keep their fixed values
    assert srv._hologram_defaults(blank, patches=False, placed=True, vertical=False)["width"] == srv.HOLO_DEFAULT_WIDTH
    assert srv._hologram_defaults(blank, patches=True, placed=False, vertical=False) == {**srv.HOLO_FIXED_DEFAULTS}


@pytest.fixture()
def holo(srv, client, started):
    """POST a depth-image hologram and give the job's command line."""
    import io

    from PIL import Image

    def _post(**data):
        data.setdefault("name", f"h{len(started)}")
        files = {}
        for field in ("image_file", "depth_file"):
            buf = io.BytesIO()
            Image.linear_gradient("L").resize((64, 64)).save(buf, "PNG")
            files[field] = (f"{field}.png", buf.getvalue(), "image/png")
        r = client.post("/api/generate/hologram", data={"mode": "depth", "preset": "dvd-5-120mm", **data}, files=files)
        assert r.status_code == 200, r.text
        return started[-1]

    return _post


def test_an_api_hologram_follows_settings(srv, holo):
    _settings(srv, default_no_test=True, default_distance=55.0, default_coverage="large")
    job = holo()
    assert "--no-test" in job["cmd"] and "--large" in job["cmd"]
    assert (float(_arg(job, "--distance")), float(_arg(job, "--width"))) == (55.0, 65.0)
    job = holo(no_test="false", large="false", width="26", distance="40")
    assert "--no-test" not in job["cmd"] and "--large" not in job["cmd"] and float(_arg(job, "--distance")) == 40.0


def test_the_seam_feather_default_is_the_pages(srv, holo):
    assert float(_arg(holo(copies="3"), "--seam-feather")) == 4.0
    assert "--seam-feather" not in holo(copies="3", seam_feather="0")["cmd"]
    page = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'aria-label="Seam feather" value="4"' in page


def test_a_saved_project_without_a_value_keeps_the_old_one(srv):
    import mcp_tools

    got = mcp_tools._regenerate_values({"mode": "depth", "params": {"views": 7}}, "hologram", srv.HOLO_FIXED_DEFAULTS)
    assert (got["no_test"], got["distance"], got["views"], got["seam_feather"], got["width"]) == (False, 40.0, 7, 0.0, 50.0)


# ───────────────────────── override and cancel ─────────────────────────


def test_an_override_passes_a_size_mismatch_but_not_a_written_disc(srv, client, started, monkeypatch):
    import bluray

    snap = {}

    async def probe():
        gr = bluray.analyze_drive_media(no_disc=False, **snap, free_sectors=0)
        return {"no_disc": False, "is_blank": snap["is_blank"], "drive_model": "T", "media_type": snap["media_type"],
                "mid": "", "free_sectors": None, "capacity_sectors": None, "write_speeds": [], "guardrail": gr}

    monkeypatch.setattr(srv, "_probe_drive_snapshot", probe)
    monkeypatch.setattr(srv, "DISC_DEVICE", "/dev/null")
    out = srv.OUTPUTS_DIR / "a"
    out.mkdir()
    (out / "disc.iso").write_bytes(b"\0" * 4096)
    (out / "meta.json").write_text(json.dumps({"name": "a", "media_type": "dvd"}))

    def burn(**data):
        return client.post("/api/burn", data={"item_id": "a", "engine": "growisofs", **data})

    snap.update(is_blank=True, media_type="BD-R", mid="")
    r = burn()
    assert r.status_code == 409 and r.headers.get("x-holoburn-burn") == "override", r.text
    assert burn(force_override="true").status_code == 200
    srv.JOBS.clear()
    for media in ("DVD-R", "BD-R"):  # written, the second one also of another size
        snap.update(is_blank=False, media_type=media)
        for extra in ({}, {"force_override": "true"}):
            r = burn(**extra)
            assert r.status_code == 409 and "x-holoburn-burn" not in r.headers, r.text
            assert "not blank" in r.json()["detail"].lower() or "already" in r.json()["detail"].lower()


def test_a_key_cannot_cancel_a_running_burn(srv, client):
    from fastapi import HTTPException
    import asyncio

    def job(**kw):
        j = srv.Job(id=kw.pop("id"), title="t", cmd=[], cwd=".", **{"kind": "burn", "status": "running", "meta": {}, **kw})
        srv.JOBS[j.id] = j
        return j

    def cancel(job_id, source):
        actor = None if source is None else type("A", (), {"source": source, "confirmed_cancel": None})()
        token = srv.current_actor.set(actor)
        try:
            return asyncio.run(srv.cancel_job(job_id))
        finally:
            srv.current_actor.reset(token)

    burning = job(id="burn")
    for source in ("rest", "mcp"):
        with pytest.raises(HTTPException) as e:
            cancel("burn", source)
        assert e.value.status_code == 403 and "cancel it in HoloBurn" in e.value.detail and burning.status == "running"
    for spec, source in (({"id": "queued", "status": "queued"}, "rest"), ({"id": "dry", "meta": {"dummy": True}}, "rest"),
                         ({"id": "gen", "kind": "generate"}, "rest"), ({"id": "gen-mcp", "kind": "generate"}, "mcp"), ({"id": "web"}, None)):
        j = job(**spec)
        cancel(j.id, source)
        assert j.status == "cancelled", spec
