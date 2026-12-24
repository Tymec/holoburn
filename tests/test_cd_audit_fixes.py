"""Gaps found by the end-to-end CD audit (mock drive, 2026-12-18): the real disexport output, the Mixtape volume label,
the calibration burn's tray, the renamed image's sidecar and the CD speed the guardrail recommends. No drive, no engine."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import test_cd_build as tb  # noqa: E402  (sets HOLOBURN_DATA_DIR and sys.path before the server is imported)
from test_cd_calibrate_burn import ATIP, USABLE, client, drive, make_batch, run_export_job, sparse  # noqa: E402,F401

import media_kinds as mk  # noqa: E402


# ───────────────────────── the real disexport output ─────────────────────────

# What `discprobe disexport --media cd --output F` really writes (disexport.py preset_json): the entry under "preset".
REAL_DISEXPORT = {
    "preset": {"id": "cd-measured", "displayName": "Measured CD", "description": "from geo", "sectors": ATIP,
               "innerRadiusMm": 24.6, "outerRadiusMm": 56.9, "linearVelocityMmPerSecond": 1198.5,
               "pitchLinear": 0.0, "pitchQuadratic": 0.0, "pitchCubic": 0.0},
    "fit": {"rms": 0.01},
    "source": "geo latest",
}


def test_the_real_disexport_file_becomes_a_usable_cd_preset_named_by_its_file(client):
    srv = client.srv
    make_batch(srv)
    pfile = srv.PRESETS_DIR / "verbatim-cdr-cd1.json"
    pfile.write_text(json.dumps(REAL_DISEXPORT))
    job = run_export_job(srv, {"preset_file": str(pfile), "media_id": "ATIP 97:24:01", "media": "cd",
                               "capacity_sectors": ATIP, "preset_name": "Verbatim CD-R CD-1"})
    assert job.status == "done", job.logs
    doc = json.loads(pfile.read_text())
    assert doc["id"] == "verbatim-cdr-cd1" and doc["mediaType"] == "cd" and doc["displayName"] == "Verbatim CD-R CD-1"
    assert doc["sectors"] == ATIP and doc["linearVelocityMmPerSecond"] == 1198.5  # disexport's numbers are kept
    assert doc["capacitySectors"] == ATIP and doc["mediaId"] == "ATIP 97:24:01" and doc["fit"] == {"rms": 0.01}
    assert mk.preset_media("verbatim-cdr-cd1", srv.PRESETS_DIR) == "cd"
    b = srv._load_batch()
    assert b["calibrated"] and b["calibrated_preset"] == "verbatim-cdr-cd1" and srv.work_preset() == "verbatim-cdr-cd1"
    listed = {p["id"]: p for p in client.get("/api/presets").json()["presets"]}
    assert listed["verbatim-cdr-cd1"]["media_type"] == "cd"


def test_the_export_job_carries_the_name_the_user_typed(client, drive):
    make_batch(client.srv, capacity_sectors=ATIP)
    assert client.post("/api/calibrate/export", data={"preset_name": "My CD-R"}).status_code == 200
    assert drive.started[0]["meta"]["preset_name"].startswith("My CD-R (")


# ───────────────────────── the Mixtape's volume label names the CD ─────────────────────────


@pytest.fixture()
def build(monkeypatch):
    """The module-scoped server client of test_cd_build, and the jobs it would start."""
    from fastapi.testclient import TestClient
    import server

    jobs, dirs = [], []

    def fake(kind, title, cmd, cwd, **kw):
        dirs.append(Path(cwd))
        jobs.append((kind, cmd, kw.get("meta") or {}))
        from types import SimpleNamespace
        return SimpleNamespace(to_dict=lambda: {"id": "t-1", "kind": kind, "title": title, "status": "queued", "log": []})

    monkeypatch.setattr(server, "start_job", fake)
    tb.cd_batch(monkeypatch, server)

    def spec(out_dir, out_iso, preset, name, **_):
        return {"out_dir": str(out_dir), "preset": preset, "volume_label": "MY_MIXTAPE", "zone": "outer",
                "include_guide": False, "include_playlist": False, "hologram_name": name, "files": [],
                "bands": [], "rim_mm": 58.0}

    monkeypatch.setattr(server, "_prepare_mixtape_splice_spec", spec)
    with TestClient(server.app) as c:
        yield c, jobs
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)


def test_a_cd_art_with_a_mixtape_is_labelled_with_the_mixtapes_volume_label(build):
    c, jobs = build
    r = c.post("/api/generate/art2d", data={"name": tb.name(), "preset": "cd-80", "mixtape_enabled": "true"},
               files={"image_file": tb.picture()})
    assert r.status_code == 200, r.text
    assert tb.flag(jobs[-1][1], "--volume-label") == "MY_MIXTAPE"


def test_a_cd_zoetrope_with_a_mixtape_is_labelled_with_the_mixtapes_volume_label(build, monkeypatch):
    import server

    c, jobs = build
    monkeypatch.setattr(server, "_load_mixtape_staging", lambda: {"zone": "outer"})
    frames = [("frame_%02d.png" % i, tb.picture()[1], "image/png") for i in range(8)]
    r = c.post("/api/generate/zoetrope", data={"name": tb.name(), "preset": "cd-80", "frames": "8", "mixtape_enabled": "true"},
               files=[("frame_files", f) for f in frames])
    assert r.status_code == 200, r.text
    assert tb.flag(jobs[-1][1], "--volume-label") == "MY_MIXTAPE"


def test_a_cd_art_without_a_mixtape_keeps_its_own_name_as_the_label(build):
    c, jobs = build
    r = c.post("/api/generate/art2d", data={"name": "plain cd", "preset": "cd-80"}, files={"image_file": tb.picture()})
    assert r.status_code == 200, r.text
    assert tb.flag(jobs[-1][1], "--volume-label").lower().startswith("plain")


# ───────────────────────── the calibration burn keeps the tray closed ─────────────────────────


def test_the_cd_calibration_burn_never_ejects_so_the_timing_read_finds_the_disc(client, drive):
    srv = client.srv
    sparse(srv.CALIB_DIR / "random-cd.iso", USABLE)
    # the web UI's calibration step sends eject_after=true (app.js #btn-cal-burn)
    r = client.post("/api/burn", data={"item_id": "__calibration_random_cd__", "speed": "4", "eject_after": "true"})
    assert r.status_code == 200, r.text
    assert "-eject" not in drive.started[0]["cmd"] and not drive.started[0]["meta"]["eject_with_helper"]


def test_a_cd_picture_burn_still_ejects_when_asked(client, drive):
    from test_cd_calibrate_burn import cd_output

    d = cd_output(client.srv, USABLE)
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4", "eject_after": "true"})
    assert r.status_code == 200, r.text
    assert drive.started[0]["cmd"][-2] == "-eject"


# ───────────────────────── rename keeps the engine's sidecar with its image ─────────────────────────


def test_renaming_a_cd_output_renames_its_sidecar_too(client):
    srv = client.srv
    d = srv.OUTPUTS_DIR / f"20240101-000000_{tb.name()}"
    d.mkdir(parents=True)
    try:
        sparse(d / "picture.iso", 16)
        (d / "picture.iso.json").write_text(json.dumps({"format": "cd-rom-mode1-v1"}))
        (d / "meta.json").write_text(json.dumps({"name": "picture", "media_type": "cd"}))
        r = client.post(f"/api/outputs/{d.name}/rename", data={"name": f"renamed {d.name[-8:]}"})
        assert r.status_code == 200, r.text
        new_iso = d / r.json()["iso_name"]
        assert new_iso.is_file() and new_iso.with_name(new_iso.name + ".json").is_file()
        assert not (d / "picture.iso.json").exists()
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ───────────────────────── the recommended CD speed ─────────────────────────


def test_the_guardrail_recommends_the_lowest_cd_speed(monkeypatch):
    import asyncio

    import server
    from test_cd_capacity import INFO_BLANK, FakeDrive

    monkeypatch.setattr(server, "_drive", lambda: FakeDrive(INFO_BLANK))
    snap = asyncio.run(server._probe_drive_snapshot())
    assert snap["write_speeds"] == [4, 8, 16, 24] and snap["guardrail"]["recommended_speed"] == 4


# ───────────────────────── the web UI treats both calibration images alike ─────────────────────────


def test_app_js_hides_rename_and_mixtape_for_the_cd_calibration_image_too():
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    assert 'it.id !== "__calibration_random__"' not in js  # a check for the DVD id alone lets random-cd.iso through
    assert 'it?.kind === "calibration"' in js and js.count("isCalibrationIso(it)") >= 5


def test_the_iso_list_badges_a_cd_image_as_cd_r_not_dvd_r():
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    row = js[js.index("const row = (it) => {"):]
    row = row[: row.index("const vertical")]
    assert 'outIsCd(it)\n      ? `<span class="iso-media-badge is-cd">CD-R</span>`' in row


# ───────────────────────── the CD burn speed menus (calibrate tab and main burn) ─────────────────────────

JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")


def _node_speeds(write_speeds, is_cd, picked):
    """Run the app's own driveCdSpeeds/effectiveCdSpeed on a fake drive info; returns (menu, effective)."""
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = JS.index("function driveCdSpeeds()")
    end = JS.index("let burnSpeedDefaultHtml")
    code = (
        "const window = {_lastDriveInfo: %s};\n"
        "function driveDiscIsCd() { const d = window._lastDriveInfo; return !!(d && !d.no_disc && d.guardrail && d.guardrail.is_cd); }\n"
        "%s\nconsole.log(JSON.stringify([driveCdSpeeds(), effectiveCdSpeed(%r)]));"
        % (json.dumps({"no_disc": False, "write_speeds": write_speeds, "guardrail": {"is_cd": is_cd}}), JS[start:end], picked)
    )
    return json.loads(subprocess.run([node, "-e", code], capture_output=True, text=True, check=True).stdout)


def test_the_cd_speed_menu_is_the_drives_own_list_and_the_confirmation_names_the_real_speed():
    assert _node_speeds([4, 8, 16, 24], True, "2") == [[4, 8, 16, 24], 4]  # no DVD 2x: it is raised to the drive's lowest
    assert _node_speeds([4, 8, 16, 24], True, "16") == [[4, 8, 16, 24], 16]
    assert _node_speeds([2, 4, 6, 8], False, "2") == [[], 2]  # a DVD in the drive: no CD list


def test_the_cd_menus_offer_no_invented_speeds_and_default_to_the_lowest():
    assert "[...(d.write_speeds || []), 2, 4]" not in JS  # the main menu no longer adds 2x and 4x
    assert "function syncCalSpeeds()" in JS and "syncCalSpeeds();" in JS[JS.index("function applyCalMedia()"):JS.index("function applyCalMedia()") + 3500]
    cal = JS[JS.index('$("#btn-cal-burn")?.addEventListener'):]
    cal = cal[: cal.index("attachJob")]
    assert "effectiveCdSpeed(pickedSpeed)" in cal  # the text and the form field carry the speed the server will use
    assert "speeds.includes(4) ? 4" not in JS  # default is the lowest, not 4x


# ───────────────────────── Mixtape on CD: the band comes from the engine's sidecar ─────────────────────────


def _mixtape_build_dir(tmp_path, srv, *, sidecar, zone="outer"):
    n = 359846
    iso = tmp_path / "a.iso"
    iso.write_bytes(b"")
    est = [40.0, 41.0]
    block = {"volume_label": "MX", "zone": zone, "file_count": 2, "data_bytes": 1, "data_band_mm": est, "holo_band_mm": [], "verified": False}
    (tmp_path / "mixtape.json").write_text(json.dumps(dict(block, preset="cd-80")))
    (tmp_path / "meta.json").write_text(json.dumps({"media_type": "cd", "mixtape": block}))
    (tmp_path / "project.json").write_text(json.dumps({"mixtape": block}))
    if sidecar is not None:
        Path(str(iso) + ".json").write_text(json.dumps(sidecar))
    geo = {"r0": 24.5, "r1": 56.8}
    from types import SimpleNamespace

    job = SimpleNamespace(meta={"iso": str(iso), "cd": {"geo": geo, "sectors": n, "position": zone}}, status="done")
    return job, geo, n, est


def test_the_mixtape_band_is_taken_from_the_engines_sidecar_after_the_build(tmp_path):
    import server
    from cd_build import data_band_mm

    job, geo, n, est = _mixtape_build_dir(tmp_path, server, sidecar={"drawingStartLba": 26, "drawingEndLbaExclusive": 300000, "filesAtOuterRing": True})
    server._refresh_cd_mixtape_band(job)
    want = list(data_band_mm("outer", geo["r0"], geo["r1"], n, drawing_start_lba=26, drawing_end_lba=300000))
    assert want != est
    for name, key in (("mixtape.json", None), ("meta.json", "mixtape"), ("project.json", "mixtape")):
        doc = json.loads((tmp_path / name).read_text())
        assert (doc if key is None else doc[key])["data_band_mm"] == want, name
    assert json.loads((tmp_path / "mixtape.json").read_text())["preset"] == "cd-80"  # the rest stays


def test_the_mixtape_band_keeps_the_estimate_without_a_sidecar_or_with_a_useless_one(tmp_path):
    import server

    for sidecar in (None, {"format": "cd-rom-mode1-v1"}):
        d = tmp_path / ("none" if sidecar is None else "empty")
        d.mkdir()
        job, _g, _n, est = _mixtape_build_dir(d, server, sidecar=sidecar)
        server._refresh_cd_mixtape_band(job)
        assert json.loads((d / "mixtape.json").read_text())["data_band_mm"] == est


# ───────────────────────── a failed preset export leaves no file ─────────────────────────


def _export_job(srv, name, code, ok):
    import asyncio
    import uuid

    final = srv.PRESETS_DIR / f"{name}.json"
    part = srv._part_path(final)
    job = srv.Job(id=uuid.uuid4().hex[:8], kind="calibrate-export", title="t", cwd=str(srv.CALIB_DIR), _publish=final,
                  cmd=[sys.executable, "-c", f"import sys, pathlib; pathlib.Path(sys.argv[1]).write_text({code!r}); sys.exit({0 if ok else 1})", str(part)],
                  meta={"preset_file": str(final), "media": "cd", "media_id": "", "capacity_sectors": ATIP})
    asyncio.run(srv._run_job(job))
    return job, final, part


def test_a_failed_preset_export_leaves_no_partial_file_to_show_as_a_problem(client):
    srv = client.srv
    make_batch(srv)
    job, final, part = _export_job(srv, "broken-export", '{"preset": {"sect', ok=False)
    assert job.status == "failed" and not final.exists() and not part.exists()
    assert "broken-export" not in {p["id"] for p in client.get("/api/presets").json()["presets"]}
    assert "broken-export" not in json.dumps(client.get("/api/presets").json().get("problems", []))


def test_an_export_that_is_not_a_cd_preset_is_removed_not_left_behind(client):
    srv = client.srv
    make_batch(srv)
    job, final, part = _export_job(srv, "not-a-preset", '{"hello": 1}', ok=True)
    assert job.status == "failed" and not final.exists() and not part.exists()


def test_a_good_preset_export_appears_only_when_the_job_is_done(client):
    srv = client.srv
    make_batch(srv)
    job, final, part = _export_job(srv, "good-export", json.dumps(REAL_DISEXPORT), ok=True)
    assert job.status == "done", job.logs
    assert final.is_file() and not part.exists() and json.loads(final.read_text())["id"] == "good-export"


# ───────────────────────── wording ─────────────────────────


def test_the_refusal_names_test_discs_and_the_grey_shades_label_and_calibrate_tool_text_are_kind_aware():
    assert "Test Discs" in mk.REFUSE_2D_ONLY_TEXT and "Hologram" in mk.REFUSE_2D_ONLY_TEXT and "Tilt" in mk.REFUSE_2D_ONLY_TEXT
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    label = html[html.index('name="shades"'):]
    label = label[: label.index("</label>")]
    assert "CD" in label and "4 tone levels" in label
    tools = (ROOT / "app/mcp_tools.py").read_text(encoding="utf-8")
    assert "saves a calibrated DVD preset" not in tools and "DVD or CD preset" in tools
