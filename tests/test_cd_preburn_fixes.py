"""Fixes from the architect's review of the CD burn path, before the first real CD burn (docs/specs/cd-support.md).
No drive, no disc, no network: the drive probe and start_job are stubbed (tests/test_cd_calibrate_burn.py fixtures)."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bluray  # noqa: E402
import cd_build  # noqa: E402
from test_cd_calibrate_burn import ATIP, USABLE, cd_output, client, drive, make_batch, snap, sparse  # noqa: E402,F401

CD_INFO = ("ATIP: CD-R, lead-in start 97:24:01 (manufacturer code), last lead-out start 79:59:71 = LBA 359846\n")


def written_cd_snap():
    """What the drive probe gives for a burned CD-R: the guardrail's own verdict is "warn", burn_allowed False."""
    gr = bluray.analyze_drive_media(no_disc=False, is_blank=False, media_type="CD-R", mid=None, free_sectors=0, raw_info=CD_INFO)
    assert gr["status"] == "warn" and gr["burn_allowed"] is False and gr["is_cd"]
    return {"no_disc": False, "is_blank": False, "drive_model": "TEST", "media_type": "CD-R", "mid": "ATIP 97:24:01",
            "free_sectors": 0, "capacity_sectors": 359846, "write_speeds": [4, 8, 16], "guardrail": gr}


# ───────────────────────── D1: xorriso refusals leave the blank good ─────────────────────────

XORRISO_REFUSALS = [
    "libburn : FAILURE : Closed media with data detected. Need blank media.\nxorriso : FAILURE : -as cdrecord: Job could not be performed properly.",
    "libburn : SORRY : Media is not blank\nxorriso : FAILURE : -as cdrecord: Job could not be performed properly.",
    "xorriso : FAILURE : Image size 359849s exceeds free space on media 359846s",
    "xorriso : FAILURE : Cannot start writing: the disc does not fit the image",
    "xorriso : FAILURE : The media does not accept the write mode",
    "xorriso : FAILURE : No appendable/blank media in the drive",
    "xorriso : FAILURE : Cannot determine free space of the media",
    "libburn : SORRY : No media detected in drive\nxorriso : FAILURE : -as cdrecord: Job could not be performed properly.",
    "libburn : SORRY : Unsuitable media detected: profile 0x0043 \"BD-RE\", media is not recognized as recordable",
    "libburn : FAILURE : Cannot acquire drive '/dev/sr0'",
]


def failed_burn(srv, lines, **meta):
    job = srv.Job(id="b1", kind="burn", title="Burn CD", cmd=["x"], cwd=".", status="failed", returncode=5,
                  meta={"media_type": "cd", "iso": "a.iso", **meta})
    job.logs = list(lines)
    job._spawned = True  # the burn program ran
    return job


@pytest.mark.parametrize("text", XORRISO_REFUSALS)
def test_an_xorriso_refusal_before_writing_is_a_rejection(client, text):
    assert client.srv._drive_rejected_media(failed_burn(client.srv, text.split("\n")))


@pytest.mark.parametrize("text", XORRISO_REFUSALS[:3])
def test_a_refused_cd_burn_does_not_void_the_blank_or_empty_the_drive(client, text):
    srv = client.srv
    make_batch(srv, in_drive=True, capacity_sectors=ATIP)
    srv._record_burn_in_batch(failed_burn(srv, text.split("\n")))
    b = srv._load_batch()
    assert b.get("void_discs", 0) == 0 and b["in_drive"] is True and not b.get("history")


def test_a_failure_after_the_drive_began_to_write_still_voids_the_blank(client):
    srv = client.srv
    make_batch(srv, in_drive=True, capacity_sectors=ATIP)
    lines = ["xorriso : UPDATE : Writing:     12000s   3.3%   fifo 100%  buf  99%  8.0xD",
             "libburn : FAILURE : SCSI error on write(12000,16): [4 08 03] Logical unit communication CRC error",
             "xorriso : FAILURE : Cannot determine free space after the write failed"]
    assert not srv._drive_rejected_media(failed_burn(srv, lines))
    srv._record_burn_in_batch(failed_burn(srv, lines))
    b = srv._load_batch()
    assert b["void_discs"] == 1 and b["in_drive"] is False


def test_a_mid_write_medium_loss_is_not_a_rejection(client):
    lines = ["libburn : FAILURE : SCSI error on write(1,16): [2 3A 00] Medium not present",
             "xorriso : FAILURE : -as cdrecord: Job could not be performed properly."]
    assert not client.srv._drive_rejected_media(failed_burn(client.srv, lines))


def test_the_growisofs_marker_still_works(client):
    assert client.srv._drive_rejected_media(failed_burn(client.srv, [":-( media is not recognized as recordable DVD: 9"]))


def test_the_mock_burner_says_what_the_app_recognises():
    src = (ROOT / "app" / "mock_drive" / "burner.py").read_text(encoding="utf-8")
    assert "TODO" not in src
    import server

    mock_text = "xorriso : FAILURE : Image size 359849s exceeds free space on media 359846s"  # what the mock prints for no_room_cd
    assert "Image size {kw['need']}s exceeds free space on media {kw['free']}s" in src
    assert any(m in mock_text.lower() for m in server.REJECTED_MEDIA_MARKERS)


# ───────────────────────── D2: a burned disc without a disc ID is refused ─────────────────────────


def test_a_burned_calibration_cd_is_refused_as_not_blank(client, drive):
    sparse(client.srv.CALIB_DIR / "random-cd.iso", USABLE)
    drive.snap = written_cd_snap()
    r = client.post("/api/burn", data={"item_id": "__calibration_random_cd__", "speed": "4"})
    assert r.status_code == 409 and "not blank" in r.json()["detail"] and drive.started == []


def test_a_burned_cd_refuses_a_cd_picture_too(client, drive):
    d = cd_output(client.srv, USABLE)
    drive.snap = written_cd_snap()
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4"})
    assert r.status_code == 409 and "not blank" in r.json()["detail"] and drive.started == []


def test_a_burned_dvd_refuses_random_iso(client, drive):
    sparse(client.srv.CALIB_DIR / "random.iso", 4096)
    gr = bluray.analyze_drive_media(no_disc=False, is_blank=False, media_type="DVD-R", mid="MCC 03RG20", free_sectors=0)
    assert gr["status"] == "warn"
    drive.snap = {"no_disc": False, "is_blank": False, "drive_model": "T", "media_type": "DVD-R", "mid": "MCC 03RG20",
                  "free_sectors": 0, "capacity_sectors": None, "write_speeds": [], "guardrail": gr}
    r = client.post("/api/burn", data={"item_id": "__calibration_random__", "speed": "2"})
    assert r.status_code == 409 and "not blank" in r.json()["detail"] and drive.started == []


def test_an_override_does_not_pass_a_written_disc_but_a_test_burn_does(client, drive, mock_drive):
    d = cd_output(client.srv, USABLE)
    drive.snap = written_cd_snap()
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4", "force_override": "true"})
    assert r.status_code == 409 and "not blank" in r.json()["detail"] and drive.started == []
    assert "x-holoburn-burn" not in r.headers
    assert client.post("/api/burn", data={"item_id": d.name, "speed": "4", "dummy": "true"}).status_code == 200


# ───────────────────────── D3: the disc's ATIP beats the batch's number ─────────────────────────


def stub_atip(client, monkeypatch, value):
    async def cap():
        return value

    monkeypatch.setattr(client.srv, "_disc_in_drive_capacity", cap)


def test_a_stale_batch_capacity_is_corrected_to_the_atip_and_said_so(client, drive, monkeypatch):
    srv = client.srv
    make_batch(srv, capacity_sectors=333_000)
    stub_atip(client, monkeypatch, ATIP)
    r = client.post("/api/calibrate/random", data={"media": "cd"})
    assert r.status_code == 200, r.text
    assert drive.started[0]["cmd"][drive.started[0]["cmd"].index("--sectors") + 1] == str(USABLE)
    assert srv._load_batch()["capacity_sectors"] == ATIP
    notes = r.json()["notes"]
    assert len(notes) == 1 and "333,000" in notes[0] and "359,846" in notes[0] and "differ by 26,846" in notes[0]
    assert any("333,000" in line for line in drive.started[0]["job"].logs)


def test_a_difference_of_three_sectors_or_less_is_corrected_without_the_warning_about_another_disc(client, drive, monkeypatch):
    srv = client.srv
    make_batch(srv, capacity_sectors=ATIP + 2)
    stub_atip(client, monkeypatch, ATIP)
    r = client.post("/api/calibrate/random", data={"media": "cd"})
    assert srv._load_batch()["capacity_sectors"] == ATIP
    assert "differ" not in r.json()["notes"][0]


def test_an_agreeing_capacity_has_no_note(client, drive, monkeypatch):
    make_batch(client.srv, capacity_sectors=ATIP)
    stub_atip(client, monkeypatch, ATIP)
    assert "notes" not in client.post("/api/calibrate/random", data={"media": "cd"}).json()


def test_the_batch_capacity_is_used_when_no_cd_is_in_the_drive(client, drive, monkeypatch):
    make_batch(client.srv, capacity_sectors=333_000)
    stub_atip(client, monkeypatch, None)
    client.post("/api/calibrate/random", data={"media": "cd"})
    assert "332754" in drive.started[0]["cmd"]


def test_the_export_uses_the_disc_atip_too(client, drive, monkeypatch):
    srv = client.srv
    make_batch(srv, capacity_sectors=333_000)
    stub_atip(client, monkeypatch, ATIP)
    r = client.post("/api/calibrate/export", data={"preset_name": "x-cd", "media": "cd"})
    assert r.status_code == 200, r.text
    cmd = drive.started[0]["cmd"]
    assert cmd[cmd.index("--sectors") + 1] == str(USABLE) and drive.started[0]["meta"]["capacity_sectors"] == ATIP
    assert r.json()["notes"] and srv._load_batch()["capacity_sectors"] == ATIP


# ───────────────────────── D4: a DVD read speed is not a CD read speed ─────────────────────────


@pytest.mark.parametrize("given,expected", [("8x", "1411"), ("8", "1411"), ("1411", "1411"), ("1411 kB/s", "1411"), ("4x", "706"), ("24x", "4234"), ("1x", "176")])
def test_a_valid_cd_read_speed_is_given_in_kbs(client, given, expected):
    assert client.srv._cd_read_speed(given) == (expected, None)


@pytest.mark.parametrize("given", ["5540", "2770 ", "100x", "0x", "-3", "fast", "9000"])
def test_a_dvd_or_bad_read_speed_is_ignored_for_a_cd(client, given):
    speed, note = client.srv._cd_read_speed(given)
    assert speed is None and "not a CD speed" in note and "8x" in note


def test_a_blank_cd_read_speed_is_the_default_without_a_note(client):
    assert client.srv._cd_read_speed("") == (None, None) and client.srv._cd_read_speed(None) == (None, None)


def test_timing_and_geo_drop_the_dvd_speed_on_a_cd_and_keep_it_on_a_dvd(client, drive):
    srv = client.srv
    drive.in_drive = ("ATIP 97:24:01", "cd", False)
    r = client.post("/api/calibrate/timing", data={"speed": "5540", "media": "cd"})
    assert r.status_code == 200 and "--speed" not in drive.started[0]["cmd"] and "not a CD speed" in r.json()["notes"][0]
    r = client.post("/api/calibrate/geo", data={"speed": "5540", "media": "cd"})
    assert r.status_code == 200 and "--speed" not in (drive.started[1]["cmd"] or drive.started[1]["meta"]["ring_cmd"]) and r.json()["notes"]
    assert client.post("/api/calibrate/geo", data={"speed": "8x", "media": "cd"}).status_code == 200
    assert (drive.started[2]["cmd"] or drive.started[2]["meta"]["ring_cmd"])[-2:] == ["--speed", "1411"]
    drive.in_drive = ("MCC 03RG20", "dvd", False)
    r = client.post("/api/calibrate/timing", data={"speed": "5540"})
    assert r.status_code == 200 and drive.started[3]["cmd"][-2:] == ["--speed", "5540"] and "notes" not in r.json()


def test_the_calibrate_tab_keeps_a_separate_cd_read_speed():
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "function syncCalReadSpeeds(cd)" in js and "syncCalReadSpeeds(cd);" in js
    body = js[js.index("function syncCalReadSpeeds(cd)"):][:900]
    assert '"#cal-timing-speed"' in body and '"#cal-geo-speed"' in body and "dataset.dvd" in body and 'dataset.cd = "1"' in body
    assert 'dataset.cd === "1"' in js[js.index("function collectSettingsFromUI"):][:1200]  # never saved as the DVD setting


# ───────────────────────── D5: a real burn is never unchecked ─────────────────────────


class BusyLock:
    def locked(self):
        return True


def test_a_real_burn_refuses_when_the_drive_is_busy_and_the_disc_cannot_be_checked(client, drive, mock_drive, monkeypatch):
    d = cd_output(client.srv, USABLE)
    monkeypatch.setattr(client.srv, "DRIVE_LOCK", BusyLock())
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4"})
    assert r.status_code == 503 and "Could not check the disc" in r.json()["detail"] and "try again" in r.json()["detail"].lower()
    assert drive.started == []
    assert client.post("/api/burn", data={"item_id": d.name, "speed": "4", "dummy": "true"}).status_code == 200  # a test burn goes on


def test_a_real_burn_refuses_when_the_probe_fails_for_a_cd_and_a_dvd(client, drive, mock_drive, monkeypatch):
    from test_disc_id import make_output

    async def boom():
        raise OSError("sg_read failed")

    monkeypatch.setattr(client.srv, "_probe_drive_snapshot", boom)
    for d in (cd_output(client.srv, USABLE), make_output(client.srv)):
        r = client.post("/api/burn", data={"item_id": d.name, "speed": "4"})
        assert r.status_code == 503 and "Could not check the disc" in r.json()["detail"], r.text
    assert drive.started == []
    d = cd_output(client.srv, USABLE)
    assert client.post("/api/burn", data={"item_id": d.name, "speed": "4", "dummy": "true"}).status_code == 200  # dry run keeps its behaviour


# ───────────────────────── D6: the image leaves room to close the disc ─────────────────────────


def test_the_usable_sectors_are_the_atip_less_246_never_below_90_percent():
    assert cd_build.CD_CLOSING_MARGIN_SECTORS == 246
    assert cd_build.cd_usable_sectors(359_846) == 359_600
    assert cd_build.cd_usable_sectors(333_000) == 332_754
    assert cd_build.cd_usable_sectors(1_000) == 900  # the floor: 90 % of the capacity


def test_a_preset_for_the_blank_builds_the_usable_size_and_a_bigger_gap_is_refused():
    assert cd_build.cd_build_sectors(359_849, 359_846) == 359_600  # generic cd-80 on the owner's blank
    assert cd_build.cd_build_sectors(359_600, 359_846) == 359_600  # a measured preset (its sectors are the image's)
    assert cd_build.cd_build_sectors(359_700, 359_846) == 359_600
    assert cd_build.cd_build_sectors(359_849, 359_850) == 359_604
    with pytest.raises(cd_build.CdCapacityMismatch):
        cd_build.cd_build_sectors(359_849, 359_845)


def test_the_random_image_and_the_preset_export_use_the_usable_size(client, drive):
    srv = client.srv
    make_batch(srv, capacity_sectors=ATIP)
    client.post("/api/calibrate/random", data={"media": "cd"})
    client.post("/api/calibrate/export", data={"preset_name": "m-cd", "media": "cd"})
    for s in drive.started:
        assert s["cmd"][s["cmd"].index("--sectors") + 1] == str(USABLE)
    assert drive.started[0]["meta"]["capacity_sectors"] == ATIP and drive.started[1]["meta"]["capacity_sectors"] == ATIP


def test_a_burn_refuses_an_image_without_room_to_close_and_takes_the_usable_one(client, drive):
    over = cd_output(client.srv, ATIP)
    r = client.post("/api/burn", data={"item_id": over.name, "speed": "4"})
    assert r.status_code == 409 and "359,600" in r.json()["detail"] and "room to close" in r.json()["detail"]
    r = client.post("/api/burn", data={"item_id": over.name, "speed": "4", "force_override": "true"})
    assert r.status_code == 409 and "room to close" in r.json()["detail"]  # no CD batch capacity known: the drive is asked
    drive.snap["capacity_sectors"] = None
    r = client.post("/api/burn", data={"item_id": over.name, "speed": "4", "force_override": "true"})
    assert r.status_code == 200, r.text  # nobody knows the capacity: the override has nothing to check
    ok = cd_output(client.srv, USABLE)
    assert client.post("/api/burn", data={"item_id": ok.name, "speed": "4"}).status_code == 200


def test_a_failed_probe_stops_an_override_burn_too(client, drive, monkeypatch):
    async def broken():
        raise RuntimeError("no answer")

    monkeypatch.setattr(client.srv, "_probe_drive_snapshot", broken)
    d = cd_output(client.srv, USABLE)  # an override cannot pass "not blank", so the disc has to be checked
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4", "force_override": "true"})
    assert r.status_code == 503 and drive.started == []


def test_an_iso_deleted_during_the_drive_check_is_not_burned(client, drive, monkeypatch):
    d = cd_output(client.srv, USABLE)

    async def probe():
        for iso in d.glob("*.iso"):
            iso.unlink()
        return dict(drive.snap)

    monkeypatch.setattr(client.srv, "_probe_drive_snapshot", probe)
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4"})
    assert r.status_code == 404 and "Nothing was burned" in r.json()["detail"] and drive.started == []


GROWISOFS_REFUSALS = [
    ":-( /dev/sr0: 2295104 blocks are free, 2298496 to be written!",
    ":-( /dev/sr0: no media mounted, exiting...",
    ':-( unable to open64("/dev/sr0",O_RDONLY): No such file or directory',
]


@pytest.mark.parametrize("text", GROWISOFS_REFUSALS)
def test_a_growisofs_refusal_before_writing_keeps_the_blank(client, text):
    srv = client.srv
    make_batch(srv, in_drive=True, media="dvd")
    srv._record_burn_in_batch(failed_burn(srv, [text], media_type="dvd"))
    b = srv._load_batch()
    assert b.get("void_discs", 0) == 0 and b["in_drive"] is True and not b.get("history")
    writing = "    1048576/8388608 (12.5%) @4.0x, remaining 1:00 RBU 100.0% UBU  99.8%"
    srv._record_burn_in_batch(failed_burn(srv, [writing, text], media_type="dvd"))
    assert srv._load_batch()["void_discs"] == 1


def test_the_override_path_checks_the_batch_capacity_the_same_way(client, drive):
    make_batch(client.srv, capacity_sectors=ATIP)
    over = cd_output(client.srv, ATIP)
    r = client.post("/api/burn", data={"item_id": over.name, "speed": "4", "force_override": "true"})
    assert r.status_code == 409 and "room to close" in r.json()["detail"]


def test_the_docs_say_359600_for_the_image():
    spec = (ROOT / "docs" / "specs" / "cd-support.md").read_text(encoding="utf-8")
    assert "359,600" in spec and "246" in spec
    wiki = ROOT / "docs" / "wiki"
    assert any("359,600" in p.read_text(encoding="utf-8") for p in wiki.glob("*alibration*.md"))


# ───────────────────────── D7: the cdrdao advice is not shown ─────────────────────────


def cd_random_job(srv, media="cd"):
    return srv.Job(id="r1", kind="calibrate-random", title="t", cmd=["x"], cwd=".", meta={"media": media} if media else {})


def test_the_cdrdao_advice_is_hidden_on_a_cd_calibration_image(client):
    job = cd_random_job(client.srv)
    for line in ("Writing random-cd.iso: 359600 sectors",
                 "Burn with `cdrdao write --device /dev/sr0 random-cd.iso.toc`: any other mode makes the picture textures come out as noise.",
                 "Wrote random-cd.iso.toc",
                 "ISO ready: random-cd.iso"):
        job.emit(line)
    assert job.logs == ["Writing random-cd.iso: 359600 sectors", "Wrote random-cd.iso.toc", "ISO ready: random-cd.iso"]


def test_other_jobs_keep_their_lines(client):
    job = cd_random_job(client.srv, media="")
    job.emit("cdrdao is mentioned here")
    assert job.logs == ["cdrdao is mentioned here"]


def test_a_laser_off_test_burn_is_refused_on_a_real_drive(client, drive):
    """2026-12-19: xorriso -dummy on a real CD-R really wrote and closed the blank. Test burns are for the mock drive only."""
    d = cd_output(client.srv, USABLE)
    r = client.post("/api/burn", data={"item_id": d.name, "speed": "4", "dummy": "true"})
    assert r.status_code == 409 and "mock drive" in r.json()["detail"]
