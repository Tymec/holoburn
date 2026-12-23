"""CD calibrate and burn (docs/specs/cd-support.md §3, §4.1, §4.3, §4.5; package C). No drive, no disc, no network:
the drive probe and start_job are stubbed, and the export hook runs a no-op command."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

ATIP = 359_846
USABLE = 359_600  # ATIP less the 246 sectors the disc needs to close: the biggest image


def sparse(path: Path, sectors: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(sectors * 2048)
    return path


def cd_output(srv, sectors: int) -> Path:
    d = srv.OUTPUTS_DIR / f"20240101-000000_cd{uuid.uuid4().hex[:6]}"
    d.mkdir(parents=True)
    sparse(d / "picture.iso", sectors)
    (d / "meta.json").write_text(json.dumps({"preset": "cd-80", "name": "picture", "media_type": "cd", "kind": "art2d"}))
    return d


def snap(media="CD-R", fmt="cd", blank=True, capacity=ATIP, speeds=(4, 8, 16, 24)):
    gr = {"status": "info", "title": f"{media} (2D pictures)", "detail": "", "format": fmt, "media_type": media,
          "is_bdr": fmt == "bdr", "is_cd": fmt == "cd", "is_rewritable": False}
    return {"no_disc": False, "is_blank": blank, "drive_model": "TEST", "media_type": media, "mid": "ATIP 97:24:01",
            "free_sectors": capacity, "capacity_sectors": capacity if fmt == "cd" else None,
            "write_speeds": list(speeds), "guardrail": gr}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import server

    monkeypatch.setattr(server, "CALIB_DIR", tmp_path / "calibration")
    monkeypatch.setattr(server, "PRESETS_DIR", tmp_path / "presets")
    monkeypatch.setattr(server, "BATCHES_FILE", tmp_path / "batches.json")
    monkeypatch.setattr(server, "BATCH_FILE", tmp_path / "batch.json")
    monkeypatch.setattr(server, "_auto_backup_data", lambda: None)
    (tmp_path / "calibration").mkdir()
    (tmp_path / "presets").mkdir()
    with TestClient(server.app) as c:
        c.srv = server
        yield c


@pytest.fixture()
def drive(client, monkeypatch):
    """The probe answers `drive.snap`; start_job is recorded and starts nothing; the Burn PIN check passes."""
    srv = client.srv
    state = type("Drive", (), {})()
    state.snap, state.started, state.in_drive = snap(), [], ("ATIP 97:24:01", "cd", False)
    monkeypatch.setattr(srv, "_require_drive", lambda: None)

    async def probe():
        return dict(state.snap)

    async def in_drive():
        return state.in_drive

    async def no_pin(actor, pin):
        return None

    def start(kind, label, cmd, cwd, uses_drive=False, meta=None, publish=None, **_):
        job = srv.Job(id=uuid.uuid4().hex[:8], kind=kind, title=label, cmd=cmd, cwd=str(cwd), meta=meta or {})
        state.started.append({"kind": kind, "label": label, "cmd": cmd, "meta": meta or {}, "publish": publish, "job": job})
        return job

    monkeypatch.setattr(srv, "_probe_drive_snapshot", probe)
    monkeypatch.setattr(srv, "_disc_in_drive_media", in_drive)
    def along_track(run_dir, media):  # `discprobe photo --manual-l` on a stitched run: recorded, nothing run
        state.along_track.append((run_dir.name, media))
        return []

    state.along_track = []
    monkeypatch.setattr(srv, "_apply_along_track", along_track)
    monkeypatch.setattr(srv, "start_job", start)
    monkeypatch.setattr(client.app.state.site_auth, "guard_real_burn", no_pin)
    return state


def make_batch(srv, **kw):
    b = {"id": "CD-1", "name": "Ritek CD-R", "total": 10, "media": "cd", **kw}
    srv._save_batch(b)
    return srv._load_batch()


# ───────────────────────── burn (§4.1, §4.3) ─────────────────────────


def test_a_cd_image_larger_than_the_blank_is_refused_before_anything_starts(client, drive):
    d = cd_output(client.srv, 359_849)
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4"})
    assert r.status_code == 409
    assert r.json()["detail"] == "This image has 359,849 sectors; the CD-R in the drive holds 359,846. Rebuild it for this batch."
    assert drive.started == []


def test_a_cd_image_that_fits_burns_with_xorriso_dao_at_the_lowest_cd_speed(client, drive):
    d = cd_output(client.srv, USABLE)
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "2", "engine": "growisofs", "eject_after": "false"})
    assert r.status_code == 200, r.text
    s = drive.started[0]
    dev = client.srv.DISC_DEVICE
    assert s["cmd"] == ["xorriso", "-as", "cdrecord", "-v", f"dev={dev}", "speed=4", "-dao", "-nopad", str(d / "picture.iso")]
    assert s["meta"]["media_type"] == "cd" and s["meta"]["engine"] == "xorriso" and s["meta"]["iso_sectors"] == USABLE
    assert s["label"].startswith("Burn CD (xorriso)")
    for banned in ("stream_recording=on", "-multi", "-overburn", "-dummy"):
        assert banned not in s["cmd"]


@pytest.mark.parametrize("asked,used", [(8, "speed=8"), (40, "speed=40"), (99, "speed=52")])
def test_the_cd_speed_clamp_is_1_to_52(client, drive, asked, used):
    d = cd_output(client.srv, USABLE)
    assert client.post("/api/burn", data={"item_id": d.name, "speed": str(asked), "engine": "xorriso"}).status_code == 200
    assert used in drive.started[0]["cmd"]


def test_a_dvd_image_still_clamps_at_16(client, drive):
    from test_disc_id import make_output

    drive.snap = snap("DVD-R", "dvd", capacity=2_298_496)
    d = make_output(client.srv)
    assert client.post("/api/burn", data={"item_id": d.name, "speed": "40", "engine": "xorriso"}).status_code == 200
    assert "speed=16" in drive.started[0]["cmd"]


def test_a_cd_test_burn_is_allowed_and_keeps_dummy(client, drive, mock_drive):
    d = cd_output(client.srv, USABLE)
    r = client.post("/api/burn", data={"item_id": d.name, "dummy": "true", "speed": "4"})
    assert r.status_code == 200 and "-dummy" in drive.started[0]["cmd"] and "-dao" in drive.started[0]["cmd"]


@pytest.mark.parametrize("media,fmt", [("DVD-R", "dvd"), ("BD-R", "bdr")])
def test_a_cd_image_on_another_disc_kind_is_a_format_mismatch(client, drive, media, fmt):
    drive.snap = snap(media, fmt)
    d = cd_output(client.srv, ATIP)
    r = client.post("/api/burn", data={"item_id": d.name})
    assert r.status_code == 409 and "ISO targets CD-R" in r.json()["detail"] and drive.started == []


def test_a_dvd_image_on_a_cd_is_a_format_mismatch(client, drive):
    from test_disc_id import make_output

    d = make_output(client.srv)
    r = client.post("/api/burn", data={"item_id": d.name})
    assert r.status_code == 409 and "ISO targets 4.7 GB DVD-R" in r.json()["detail"]


def test_an_unknown_capacity_is_a_note_not_a_block(client, drive):
    drive.snap = snap(capacity=None)
    d = cd_output(client.srv, 359_849)
    assert client.post("/api/burn", data={"item_id": d.name, "speed": "4"}).status_code == 200
    assert any("capacity was not read" in line for line in drive.started[0]["job"].logs)


def test_the_cd_measuring_image_burns_as_cd_without_an_output_or_serial(client, drive):
    srv = client.srv
    sparse(srv.CALIB_DIR / "random-cd.iso", USABLE)
    r = client.post("/api/burn", data={"item_id": "__calibration_random_cd__", "speed": "4"})
    assert r.status_code == 200, r.text
    meta = drive.started[0]["meta"]
    assert meta["media_type"] == "cd" and "output_id" not in meta and not meta.get("stamp_serial")
    assert drive.started[0]["cmd"][-1] == str(srv.CALIB_DIR / "random-cd.iso")


def test_the_cd_measuring_image_is_listed_and_the_dvd_one_is_kept(client):
    srv = client.srv
    sparse(srv.CALIB_DIR / "random.iso", 16)
    sparse(srv.CALIB_DIR / "random-cd.iso", 16)
    ids = [i["id"] for i in client.get("/api/outputs").json()["items"]]
    assert "__calibration_random__" in ids and "__calibration_random_cd__" in ids
    st = client.get("/api/calibrate/status").json()
    assert st["random_iso_exists"] and st["random_cd_iso_exists"]
    assert client.post("/api/outputs/__calibration_random_cd__/apply-mixtape").status_code == 400


# ───────────────────────── batch accounting (§4.5) ─────────────────────────


def burn_job(srv, media_type, status="done"):
    job = srv.Job(id="b", kind="burn", title="t", cmd=[], cwd="/", uses_drive=True, meta={"media_type": media_type})
    job.status = status
    job._spawned = True  # the burn program ran
    return job


@pytest.mark.parametrize("batch_media,burn_media,counted", [
    ("cd", "cd", True), ("dvd", "cd", False), ("cd", "dvd", False), ("bdr", "cd", False),
])
def test_a_cd_burn_counts_only_on_a_cd_batch(client, batch_media, burn_media, counted):
    srv = client.srv
    make_batch(srv, media=batch_media)
    srv._record_burn_in_batch(burn_job(srv, burn_media))
    assert srv._load_batch()["burned_good"] == (1 if counted else 0)


def test_an_old_batch_named_cd_r_counts_a_cd_burn(client):
    srv = client.srv
    make_batch(srv, media="", name="Verbatim CD-R 80min")
    srv._record_burn_in_batch(burn_job(srv, "cd", status="failed"))
    b = srv._load_batch()
    assert b["void_discs"] == 1 and b["burned_good"] == 0


def test_a_cd_test_burn_never_counts(client):
    srv = client.srv
    make_batch(srv)
    job = burn_job(srv, "cd")
    job.meta["dummy"] = True
    srv._record_burn_in_batch(job)
    assert srv._load_batch()["burned_good"] == 0


# ───────────────────────── calibration argv (§3) ─────────────────────────


def test_the_cd_random_image_uses_the_batch_capacity_and_its_own_file(client, drive):
    srv = client.srv
    make_batch(srv, capacity_sectors=ATIP)
    r = client.post("/api/calibrate/random", data={"media": "cd"})
    assert r.status_code == 200, r.text
    s = drive.started[0]
    out = srv.CALIB_DIR / "random-cd.iso"
    assert s["cmd"] == ["python3", "-m", "discprobe", "random", "--media", "cd", "--sectors", str(USABLE), "--output", str(out) + ".part"]
    assert s["publish"] == out and s["meta"]["media"] == "cd"


def test_the_cd_random_image_reads_the_capacity_from_the_drive_and_keeps_it(client, drive, monkeypatch):
    srv = client.srv
    make_batch(srv)

    async def cap():
        return 333_000

    monkeypatch.setattr(srv, "_disc_in_drive_capacity", cap)
    assert client.post("/api/calibrate/random", data={"media": "cd"}).status_code == 200
    assert "332754" in drive.started[0]["cmd"] and srv._load_batch()["capacity_sectors"] == 333_000  # 333,000 less 246


def test_the_cd_random_image_needs_a_known_capacity(client, drive, monkeypatch):
    srv = client.srv
    make_batch(srv)

    async def none():
        return None

    monkeypatch.setattr(srv, "_disc_in_drive_capacity", none)
    r = client.post("/api/calibrate/random", data={"media": "cd"})
    assert r.status_code == 400 and "capacity" in r.json()["detail"] and drive.started == []


def test_the_dvd_random_image_is_unchanged(client, drive):
    assert client.post("/api/calibrate/random").status_code == 200
    assert drive.started[0]["cmd"] == ["python3", "-m", "discprobe", "random", "--output", str(client.srv.CALIB_DIR / "random.iso.part")]


@pytest.mark.parametrize("media", ["hd", "CD-R"])
def test_calibration_routes_refuse_an_unknown_kind(client, drive, media):
    for route in ("random", "timing", "geo", "export"):
        assert client.post(f"/api/calibrate/{route}", data={"media": media}).status_code == 400


def cd_timing(srv, period_ms: float, kbps: int = 1411, name: str = "timing-sr0-20991231-000000") -> None:
    """A CD timing result whose drive spins every zone at period_ms (12.1 = a BDR-UD03 ignoring 8x)."""
    d = srv.CALIB_DIR / "results" / name
    d.mkdir(parents=True, exist_ok=True)
    zones = [{"nominal_radius_mm": r, "period_ms": period_ms * (r / 27.8 if period_ms > 13 else 1)} for r in (27.8, 45.7, 58.4)]
    (d / "summary.json").write_text(json.dumps({"set_cd_speed": {"requested_kBps": kbps}, "setup": {"family": "cd", "last_lba": 359599},
                                                "period": {"zones": zones}}))


def test_timing_and_geo_carry_media_cd(client, drive):
    srv = client.srv
    cd_timing(srv, 15.5)  # a drive that keeps 8x CLV: one whole-disc run
    drive.in_drive = ("ATIP 97:24:01", "cd", False)  # the burned measuring disc
    assert client.post("/api/calibrate/timing", data={"speed": "8"}).status_code == 200
    assert client.post("/api/calibrate/geo", data={"media": "cd"}).status_code == 200
    timing, geo = drive.started
    assert timing["cmd"] == ["python3", "-m", "discprobe", "timing", "--drive", srv.DISC_DEVICE, "--media", "cd", "--speed", "1411"]
    assert geo["cmd"] == ["python3", "-m", "discprobe", "geo", "--drive", srv.DISC_DEVICE, "--media", "cd"]
    assert geo["kind"] == "calibrate-geo" and geo["meta"] == {"media": "cd"}


def test_a_dvd_timing_has_no_media_flag(client, drive):
    drive.in_drive = ("MCC 03RG20", "dvd", False)
    assert client.post("/api/calibrate/timing").status_code == 200
    assert "--media" not in drive.started[0]["cmd"]


def test_geo_refuses_a_blank_cd_and_a_dvd_for_cd(client, drive):
    drive.in_drive = ("ATIP 97:24:01", "cd", True)
    assert client.post("/api/calibrate/geo", data={"media": "cd"}).status_code == 400
    drive.in_drive = ("MCC 03RG20", "dvd", False)
    assert client.post("/api/calibrate/geo", data={"media": "cd"}).status_code == 400
    assert drive.started == []


def test_the_cd_export_carries_media_and_capacity(client, drive):
    srv = client.srv
    make_batch(srv, capacity_sectors=ATIP)
    r = client.post("/api/calibrate/export", data={"preset_name": "ritek-cd-r"})
    assert r.status_code == 200, r.text
    s = drive.started[0]
    out = srv.PRESETS_DIR / "ritek-cd-r.json"
    assert s["cmd"] == ["python3", "-m", "discprobe", "disexport", "--geo", "latest", "--media", "cd", "--sectors", str(USABLE),
                        "--output", str(srv._part_path(out))]
    assert s["meta"] == {"preset_file": str(out), "media_id": "ATIP 97:24:01", "media": "cd", "capacity_sectors": ATIP,
                         "image_sectors": USABLE, "preset_name": "ritek-cd-r (CD-1)"}
    assert client.post("/api/calibrate/export", data={"media": "cd", "quadratic": "true"}).status_code == 400


def run_export_job(srv, meta):
    job = srv.Job(id=uuid.uuid4().hex[:8], kind="calibrate-export", title="t", cmd=[sys.executable, "-c", "pass"],
                  cwd=str(srv.CALIB_DIR), meta=meta)
    asyncio.run(srv._run_job(job))
    return job


CD_ENTRY = {"id": "measured", "displayName": "Measured", "sectors": ATIP, "innerRadiusMm": 24.6, "outerRadiusMm": 56.9,
            "linearVelocityMmPerSecond": 1200}


def test_a_finished_cd_export_adds_the_holoburn_fields_and_marks_the_cd_batch(client):
    srv = client.srv
    make_batch(srv)
    pfile = srv.PRESETS_DIR / "ritek-cd-r.json"
    pfile.write_text(json.dumps({"schemaVersion": 4, "cdPresets": [CD_ENTRY]}))
    job = run_export_job(srv, {"preset_file": str(pfile), "media_id": "ATIP 97:24:01", "media": "cd", "capacity_sectors": ATIP})
    assert job.status == "done", job.logs
    entry = json.loads(pfile.read_text())["cdPresets"][0]
    assert entry["capacitySectors"] == ATIP and entry["mediaId"] == "ATIP 97:24:01" and entry["measuredAt"].endswith("Z")
    assert entry["sectors"] == ATIP  # disexport's own keys are kept
    b = srv._load_batch()
    assert b["calibrated"] and b["calibrated_preset"] == "ritek-cd-r" and b["capacity_sectors"] == ATIP
    assert srv.work_preset() == "ritek-cd-r"


def test_a_cd_export_never_marks_a_dvd_batch(client):
    srv = client.srv
    make_batch(srv, media="dvd", name="Verbatim DVD-R")
    pfile = srv.PRESETS_DIR / "cd.json"
    pfile.write_text(json.dumps({"cdPresets": [CD_ENTRY]}))
    job = run_export_job(srv, {"preset_file": str(pfile), "media_id": "", "media": "cd", "capacity_sectors": ATIP})
    assert job.status == "done" and not srv._load_batch()["calibrated"]


def test_a_cd_export_that_wrote_no_cd_preset_fails_and_does_not_calibrate(client):
    srv = client.srv
    make_batch(srv)
    pfile = srv.PRESETS_DIR / "broken.json"
    pfile.write_text(json.dumps({"dvdPresets": []}))
    job = run_export_job(srv, {"preset_file": str(pfile), "media_id": "", "media": "cd", "capacity_sectors": ATIP})
    assert job.status == "failed" and not srv._load_batch()["calibrated"]


def test_a_cd_export_fits_every_usable_ring_as_one_spiral(client, drive):
    """Rings of a zoned drive (one geo run each) are fitted together; a stopped run and a DVD run are left out."""
    sys.path.insert(0, str(Path(__file__).parent))
    from test_cd_stitch import _ring

    srv = client.srv
    make_batch(srv, capacity_sectors=ATIP)
    res = srv.CALIB_DIR / "results"
    a = _ring(res / "geo-sr0-a", list(range(15000, 140000, 6000)), 10.0, seed=1)
    b = _ring(res / "geo-sr0-b", list(range(143000, 216000, 3500)), 20.0, seed=2)
    for d, status in ((a, "partial_readable"), (b, "correction_unvalidated")):
        s = json.loads((d / "summary.json").read_text())
        s["fit"]["completion_status"] = status
        (d / "summary.json").write_text(json.dumps(s))
    bad = _ring(res / "geo-sr0-c", list(range(220000, 355000, 6000)), 0.0, seed=3)
    s = json.loads((bad / "summary.json").read_text())
    s["fit"]["completion_status"] = "unwrap_ambiguous"
    (bad / "summary.json").write_text(json.dumps(s))
    r = client.post("/api/calibrate/export", data={"preset_name": "spark-cd"})
    assert r.status_code == 200, r.text
    cmd = drive.started[0]["cmd"]
    geo = Path(cmd[cmd.index("--geo") + 1])
    assert geo.name == "summary.json" and geo.parent.name.startswith("stitch-cd-")
    assert drive.along_track == []  # a CD gets its along-track constant as a disexport argument, not a run file
    assert ("--along-track-frames" in cmd) == ("BDR-UD03" in srv._tray_store().key_for(srv.DISC_DEVICE))
    assert "--force" not in drive.started[0]["cmd"] or json.loads(geo.read_text())["fit"]["angle_sigma_deg"] <= 15
    fit = json.loads(geo.read_text())["fit"]
    assert len(fit["rings"]) == 2 and fit["media"] == "cd"
    # disc-probe's 0.6 deg hologram gate is passed over (--force) only for a stitched fit within the 2D CD limit
    assert ("--force" in cmd) == (fit["angle_sigma_deg"] <= srv.CD_STITCH_MAX_SIGMA_DEG)
    assert any("Fitted 2 geo ring(s)" in n for n in r.json().get("notes", []))
    # named runs: exactly those; an unknown name is a 400
    r = client.post("/api/calibrate/export", data={"preset_name": "spark-cd2", "geo_runs": "geo-sr0-b"})
    assert r.status_code == 200, r.text
    assert client.post("/api/calibrate/export", data={"preset_name": "x", "geo_runs": "../etc"}).status_code == 400


def test_a_single_cd_ring_is_not_forced_past_disc_probes_gate(client, drive):
    """One ring cannot fix the spiral over the disc (hundreds of degrees): no --force, a note says to measure more rings."""
    sys.path.insert(0, str(Path(__file__).parent))
    from test_cd_stitch import _ring

    srv = client.srv
    make_batch(srv, capacity_sectors=ATIP)
    d = _ring(srv.CALIB_DIR / "results" / "geo-sr0-one", list(range(143000, 216000, 3500)), 20.0, seed=2)
    s = json.loads((d / "summary.json").read_text())
    s["fit"]["completion_status"] = "target_reached"
    (d / "summary.json").write_text(json.dumps(s))
    r = client.post("/api/calibrate/export", data={"preset_name": "one-ring"})
    assert r.status_code == 200, r.text
    assert "--force" not in drive.started[0]["cmd"]
    assert any("Measure more rings" in n for n in r.json().get("notes", []))


def test_a_drive_that_ignores_the_cd_speed_is_measured_in_rings(client, drive):
    srv = client.srv
    cd_timing(srv, 12.1)  # 4950 rpm whatever speed was asked
    drive.in_drive = ("ATIP 97:24:01", "cd", False)
    r = client.post("/api/calibrate/geo", data={"media": "cd"})
    assert r.status_code == 200
    (geo,) = drive.started
    assert geo["cmd"] == [] and geo["meta"]["cd_rings"] is True and "6 rings" in geo["label"]
    assert any("ignores the CD read speed" in n for n in r.json()["notes"])


def test_cd_geo_mode_setting_overrides_the_detection(client, drive, monkeypatch):
    srv = client.srv
    cd_timing(srv, 12.1)
    drive.in_drive = ("ATIP 97:24:01", "cd", False)
    base = srv._load_settings()
    monkeypatch.setattr(srv, "_load_settings", lambda: dict(base, cd_geo_mode="whole"))
    client.post("/api/calibrate/geo", data={"media": "cd"})
    assert drive.started[-1]["cmd"][:4] == ["python3", "-m", "discprobe", "geo"]
    monkeypatch.setattr(srv, "_load_settings", lambda: dict(base, cd_geo_mode="rings"))
    cd_timing(srv, 15.5, name="timing-sr0-20991231-000001")
    client.post("/api/calibrate/geo", data={"media": "cd"})
    assert drive.started[-1]["meta"].get("cd_rings") is True


def test_an_explicit_ring_is_one_run_whatever_the_mode(client, drive):
    srv = client.srv
    cd_timing(srv, 12.1)
    drive.in_drive = ("ATIP 97:24:01", "cd", False)
    client.post("/api/calibrate/geo", data={"media": "cd", "ranges": "2000-48000", "ref_lba": 30000})
    assert "--ranges" in drive.started[-1]["cmd"]


def test_the_export_fits_only_the_last_ring_jobs_rings(client, drive):
    srv = client.srv
    import time as _t
    results = srv.CALIB_DIR / "results"
    old = results / "geo-old"
    new_a, new_b = results / "geo-new-a", results / "geo-new-b"
    for d in (old, new_a, new_b):
        d.mkdir(parents=True)
        (d / "summary.json").write_text(json.dumps({"fit": {"media": "cd", "completion_status": "target_reached"}}))
        (d / "targets.csv").write_text("")
    os.utime(old, (_t.time() - 100, _t.time() - 100))
    (srv.CALIB_DIR / "cd-rings-last.json").write_text(json.dumps({"runs": ["geo-new-a", "geo-new-b"]}))
    assert {p.name for p in srv._cd_geo_rings(None)} == {"geo-new-a", "geo-new-b"}
    os.utime(old, (_t.time() + 100, _t.time() + 100))  # a newer single run: back to every usable ring
    assert "geo-old" in {p.name for p in srv._cd_geo_rings(None)}


def test_a_newer_dvd_timing_is_not_taken_for_the_cd_one(client, drive):
    srv = client.srv
    cd_timing(srv, 12.1, name="timing-sr0-20991231-000000")
    d = srv.CALIB_DIR / "results" / "timing-sr0-20991231-000009"
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"set_cd_speed": {"requested_kBps": 5540}, "setup": {"family": "dvd"}}))
    assert srv._latest_cd_timing()["setup"]["family"] == "cd"


# ───────────────────────── BD calibration image ─────────────────────────


def test_the_bd_random_image_fills_the_disc_and_has_its_own_file(client, drive):
    """make_random_iso media=bdr made the 4.7 GB DVD image, which covers only the inner rings of a BD (a partial fit)."""
    srv = client.srv
    r = client.post("/api/calibrate/random", data={"media": "bdr"})
    assert r.status_code == 200, r.text
    s = drive.started[0]
    out = srv.CALIB_DIR / "random-bd.iso"
    assert s["cmd"] == ["python3", "-m", "discprobe", "random", "--media", "bd", "--sectors", str(srv.BD_RANDOM_SECTORS), "--output", str(out) + ".part"]
    assert s["publish"] == out and s["meta"]["media"] == "bdr"
    assert srv.BD_RANDOM_SECTORS < 11_826_176  # fits a BD-RE formatted with spare areas


def test_the_bd_measuring_image_is_listed_and_burns_as_bd(client, drive):
    srv = client.srv
    sparse(srv.CALIB_DIR / "random-bd.iso", 16)
    ids = [i["id"] for i in client.get("/api/outputs").json()["items"]]
    assert "__calibration_random_bd__" in ids
    assert client.get("/api/calibrate/status").json()["random_bd_iso_exists"]
    drive.snap = snap(media="BD-RE (0x0043)", fmt="bdr", capacity=None)
    r = client.post("/api/burn", data={"item_id": "__calibration_random_bd__", "speed": "2"})
    assert r.status_code == 200, r.text
    meta = drive.started[0]["meta"]
    assert meta["media_type"] == "bdr" and meta["calibration"] and not meta.get("stamp_serial")
    assert drive.started[0]["cmd"][-1].endswith("random-bd.iso")
