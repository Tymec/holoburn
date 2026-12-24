"""An audio CD with a picture as an output, and its burn with cdrdao (docs/specs/native-playback.md, slice CD-3).
No drive and no cdrdao: the probe and start_job are stubs, or the mock drive stands in for both."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]

import audio_cd as ac  # noqa: E402
import disc_id  # noqa: E402
import jsharness  # noqa: E402
from mixtape_media import MediaCancelled, MediaError  # noqa: E402
from mock_drive.backend import tail_bytes  # noqa: E402
from mock_drive.cdrdao import read_toc  # noqa: E402
from test_audio_cd import CD80, _tone, needs_ffmpeg  # noqa: E402
from test_cd_calibrate_burn import ATIP, USABLE, client, drive, snap, sparse  # noqa: E402,F401
from test_disc_id_sg import _fake_drive  # noqa: E402
from test_mock_burner import DEV, Rig, make_state, wait_for  # noqa: E402

FORBIDDEN = ("--eject", "--reload", "--overburn", "--force", "--multi", "--remote")


def cd_folder(out: Path, sectors: int = 1200, *, stamp: bool = True, **meta) -> Path:
    """A finished CD output: a full-disc image (small here) and its meta.json."""
    iso = sparse(out / "picture.iso", sectors)
    if stamp:
        assert disc_id.stamp_iso(iso, "A" * 8, "picture")
    (out / "meta.json").write_text(json.dumps({"preset": "cd-80", "name": "picture", "media_type": "cd", "kind": "art2d", **meta}))
    return iso


def audio_output(out: Path, sectors: int = 1200, songs: int = 2) -> tuple[Path, dict]:
    """What make_audio_cd leaves, made by hand (sparse files, no ffmpeg)."""
    iso = cd_folder(out, sectors)
    folder = out / ac.FOLDER
    folder.mkdir()
    tracks = [ac.Track(sparse(folder / f"track{i:02d}.raw", 0), 300, f"Song {i}", "Band") for i in range(1, songs + 1)]
    for t in tracks:
        with open(t.path, "wb") as fh:
            fh.truncate(t.sectors * ac.AUDIO_SECTOR)
    marker = {**ac.plan_album(tracks, CD80, image_sectors=sectors), "album": "Mine", "artist": "Band"}
    picture = sparse(folder / ac.PICTURE_FILE, sectors - marker["picture_start"])
    assert disc_id.stamp_iso(picture, "A" * 8, "picture")
    meta = json.loads((out / "meta.json").read_text())
    (out / "meta.json").write_text(json.dumps({**meta, "disc_id": "A" * 8, ac.MARKER: marker}))
    return iso, marker


def server_output(srv, sectors: int = USABLE) -> Path:
    out = srv.OUTPUTS_DIR / f"20240101-000000_audio{time.monotonic_ns()}"
    audio_output(out, sectors)
    return out


def burn(client, out: Path, **data):
    return client.post("/api/burn", data={"item_id": out.name, "speed": "8", **data})


# ───────────────────────── the command line ─────────────────────────


@pytest.mark.parametrize("simulate,verb", [(False, "write"), (True, "simulate")])
def test_command_line(simulate, verb):
    cmd = ac.cdrdao_command("/dev/sr0", Path("/x/disc.toc"), 8, simulate=simulate)
    assert cmd == ["cdrdao", verb, "--device", "/dev/sr0", "--driver", "generic-mmc:0x10", "--speed", "8", "-n", "/x/disc.toc"]
    assert not set(cmd) & set(FORBIDDEN)


# ───────────────────────── make_audio_cd and burn_files ─────────────────────────


@needs_ffmpeg
@pytest.mark.parametrize("stamp", [True, False])
def test_make_audio_cd(tmp_path, stamp):
    out = tmp_path / "out"
    iso = cd_folder(out, stamp=stamp)
    before = iso.read_bytes()
    songs = [_tone(tmp_path / "a.wav", 1), _tone(tmp_path / "b.wav", 1)]
    marker = ac.make_audio_cd(out, iso, songs, CD80, names=["One", "Two"], album="Mine", artist="Band", capacity_sectors=1350)
    meta = json.loads((out / "meta.json").read_text())
    assert ac.marker_of(meta) == marker and meta["name"] == "picture"
    assert marker["picture_start"] == 600 + ac.GAP_SECTORS and marker["disc_sectors"] == 1350
    assert [t["title"] for t in marker["tracks"]] == ["One", "Two"] and marker["album"] == "Mine"
    assert {"minutes", "warnings"} <= set(marker)
    folder = out / ac.FOLDER
    assert sorted(p.name for p in folder.iterdir()) == ["disc.toc", "picture.bin", "track01.raw", "track02.raw"]
    assert (folder / ac.PICTURE_FILE).read_bytes() == iso.read_bytes()[marker["picture_start"] * 2048:]
    ident = disc_id.read_id_from(folder / ac.PICTURE_FILE)
    assert ident is not None and ident.iso_id == meta["disc_id"] and ident.disc_serial is None
    if stamp:
        assert ident.iso_id == "A" * 8 and iso.read_bytes() == before
    tracks, picture, gap = read_toc(str(folder / ac.TOC_FILE))
    assert [t["mode"] for t in tracks] == ["AUDIO", "AUDIO", "MODE1"] and gap == 150 and picture == str(folder / ac.PICTURE_FILE)
    assert sum(t["sectors"] for t in tracks) == marker["disc_sectors"]
    assert not (out / "audio-cd.part").exists()


def plain(out: Path) -> bool:
    return ac.marker_of(json.loads((out / "meta.json").read_text())) is None and not list(out.glob("audio-cd*"))


@needs_ffmpeg
def test_a_failed_or_cancelled_album_leaves_a_plain_cd(tmp_path, monkeypatch):
    out = tmp_path / "out"
    iso = cd_folder(out)
    song = _tone(tmp_path / "a.wav", 1)
    with pytest.raises(MediaCancelled):
        ac.make_audio_cd(out, iso, [song], CD80, cancel=lambda: True)
    assert plain(out)
    with pytest.raises(ac.AlbumError, match="blank holds"):
        ac.make_audio_cd(out, iso, [song], CD80, capacity_sectors=1349)
    assert plain(out)
    monkeypatch.setattr(ac, "_write_atomic", lambda *a: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        ac.make_audio_cd(out, iso, [song], CD80)
    assert plain(out)


def test_make_audio_cd_refusals(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "probe", lambda p: {"duration_s": 10})
    monkeypatch.setattr(ac, "convert_songs", lambda *a, **k: pytest.fail("converted"))
    dvd = cd_folder(tmp_path / "dvd", media_type="dvd")
    with pytest.raises(ac.AlbumError, match="made for a CD"):
        ac.make_audio_cd(dvd.parent, dvd, [Path("a")], CD80)
    mix = cd_folder(tmp_path / "mix")
    (mix.parent / "mixtape.json").write_text("{}")
    with pytest.raises(ac.AlbumError, match="Mixtape"):
        ac.make_audio_cd(mix.parent, mix, [Path("a")], CD80)
    iso = cd_folder(tmp_path / "cd")
    with pytest.raises(ac.AlbumError, match="too long"):
        ac.make_audio_cd(iso.parent, iso, [Path("a")] * 4, CD80)  # 40 s, and the image is 16 s
    rim = cd_folder(tmp_path / "rim", stamp=False)
    rim.write_bytes(b"\x55" * 1200 * 2048)
    with pytest.raises(ac.AlbumError, match="rim"):
        ac.make_audio_cd(rim.parent, rim, [Path("a")], CD80)
    iso.write_bytes(b"x" * 3000)
    with pytest.raises(MediaError, match="whole number"):
        ac.make_audio_cd(iso.parent, iso, [Path("a")], CD80)


def test_burn_files_writes_the_toc_for_where_the_files_are_now(tmp_path):
    audio_output(tmp_path / "old")
    (tmp_path / "old").rename(tmp_path / "new")
    out = tmp_path / "new"
    marker = ac.marker_of(json.loads((out / "meta.json").read_text()))
    toc, picture = ac.burn_files(out, marker, out / "picture.iso")
    assert str(out) in toc.read_text() and str(tmp_path / "old") not in toc.read_text()
    assert picture == out / "audio-cd" / "picture.bin" and 'TITLE "Mine"' in toc.read_text()


def test_burn_files_refuses_damaged_files(tmp_path):
    iso, marker = audio_output(tmp_path)
    for bad in ({}, {**marker, "tracks": None}, {**marker, "picture_start": marker["picture_start"] + 1}):
        with pytest.raises(ac.AlbumError, match="missing or damaged"):
            ac.burn_files(tmp_path, bad, iso)
    picture = tmp_path / ac.FOLDER / ac.PICTURE_FILE
    kept = picture.read_bytes()
    picture.write_bytes(kept[:-disc_id.DISC_ID_SECTORS * 2048] + disc_id.build_tail_block("B" * 8, None, "other"))
    with pytest.raises(ac.AlbumError, match="does not belong"):
        ac.burn_files(tmp_path, marker, iso)
    picture.write_bytes(kept)
    ac.burn_files(tmp_path, marker, iso)
    (tmp_path / ac.FOLDER / "track02.raw").write_bytes(b"short")
    with pytest.raises(ac.AlbumError, match="missing or damaged"):
        ac.burn_files(tmp_path, marker, iso)


# ───────────────────────── POST /api/burn ─────────────────────────


@pytest.fixture()
def installed(client, monkeypatch):
    which = client.srv.shutil.which
    monkeypatch.setattr(client.srv.shutil, "which", lambda name, *a, **k: "/usr/bin/cdrdao" if name == "cdrdao" else which(name, *a, **k))


@pytest.mark.parametrize("engine", ["auto", "growisofs", "xorriso"])
def test_burn_uses_cdrdao_whatever_engine_is_asked(client, drive, installed, engine):
    out = server_output(client.srv)
    r = burn(client, out, engine=engine, eject_after="false")
    assert r.status_code == 200, r.text
    s = drive.started[0]
    assert s["cmd"] == ac.cdrdao_command(client.srv.DISC_DEVICE, out / "audio-cd" / "disc.toc", 8)
    meta = s["meta"]
    assert meta["engine"] == "cdrdao" and meta["media_type"] == "cd" and meta["eject_with_helper"] is False
    assert meta["stamp_path"] == str(out / "audio-cd" / "picture.bin") and meta["stamp_serial"]
    assert meta["audio_cd"]["tracks"] == 2 and s["label"].startswith("Burn audio CD (cdrdao)")
    assert any("written by cdrdao" in line for line in s["job"].logs)


def test_eject_after_is_done_by_our_helper_never_by_cdrdao(client, drive, installed):
    assert burn(client, server_output(client.srv), eject_after="true").status_code == 200
    s = drive.started[0]
    assert s["meta"]["eject_with_helper"] is True and not set(s["cmd"]) & set(FORBIDDEN)


def test_the_post_gap_must_fit_the_blank(client, drive, installed):
    from fastapi import HTTPException

    check = client.srv._check_cd_image_fits
    check(USABLE, ATIP, "the CD-R", 150)
    check(1000, 1246, "the CD-R", 150)
    with pytest.raises(HTTPException) as e:
        check(ATIP - 149, ATIP, "the CD-R", 150)
    assert "and 150 empty ones after it" in e.value.detail
    drive.snap = snap(capacity=USABLE + 149)
    r = burn(client, server_output(client.srv))
    assert r.status_code == 409 and "and 150 empty ones after it" in r.json()["detail"] and drive.started == []


def cd_rw(**kw):
    s = snap("CD-RW", **kw)
    s["guardrail"]["is_rewritable"] = True
    return s


@pytest.mark.parametrize("disc", [snap(blank=False), cd_rw(blank=False), snap("DVD-R", "dvd", capacity=2_298_496),
                                  snap("BD-R", "bdr", capacity=12_219_392), {**snap(), "no_disc": True, "is_blank": False}])
def test_only_a_blank_cd_is_accepted_also_with_override(client, drive, installed, disc):
    out = server_output(client.srv)
    drive.snap = disc
    for force in ("false", "true"):
        r = burn(client, out, force_override=force)
        assert r.status_code == 409, r.text
        assert "x-holoburn-burn" not in r.headers  # no "burn anyway" for this one
    assert drive.started == []


def test_a_probe_that_fails_refuses_too(client, drive, installed, monkeypatch):
    async def broken():
        raise RuntimeError("no answer")

    monkeypatch.setattr(client.srv, "_probe_drive_snapshot", broken)
    r = burn(client, server_output(client.srv), force_override="true")
    assert r.status_code >= 400 and drive.started == []


def test_a_blank_cd_rw_is_fine(client, drive, installed):
    drive.snap = cd_rw()
    r = burn(client, server_output(client.srv))
    assert r.status_code == 200, r.text
    assert drive.started[0]["cmd"][0] == "cdrdao"


def test_missing_cdrdao_says_so(client, drive, monkeypatch):
    monkeypatch.setattr(client.srv.shutil, "which", lambda name, *a, **k: None)
    r = burn(client, server_output(client.srv))
    assert r.status_code == 409 and "needs cdrdao, which is not installed" in r.json()["detail"] and drive.started == []


def test_damaged_tracks_are_refused(client, drive, installed):
    out = server_output(client.srv)
    (out / "audio-cd" / "track01.raw").unlink()
    r = burn(client, out)
    assert r.status_code == 409 and r.json()["detail"].endswith("Nothing was burned.") and drive.started == []


def test_laser_off_run_only_on_the_mock_drive(client, drive, installed):
    r = burn(client, server_output(client.srv), dummy="true")
    assert r.status_code == 409 and drive.started == []


def test_laser_off_run_on_the_mock_drive_is_a_simulate(client, drive, mock_drive):
    out = server_output(client.srv)
    r = burn(client, out, dummy="true")
    assert r.status_code == 200, r.text
    assert drive.started[0]["cmd"][:2] == ["cdrdao", "simulate"] and drive.started[0]["meta"]["engine"] == "cdrdao"
    drive.snap = snap(blank=False)  # a used disc: cdrdao would ask to reload it, also for a simulate
    assert burn(client, out, dummy="true").status_code == 409


def test_a_plain_cd_still_burns_with_xorriso(client, drive):
    out = client.srv.OUTPUTS_DIR / f"20240101-000000_plain{time.monotonic_ns()}"
    cd_folder(out)
    assert burn(client, out).status_code == 200
    assert drive.started[0]["cmd"][0] == "xorriso" and "stamp_path" not in drive.started[0]["meta"]


def test_the_assistant_check_names_the_same_problems(client, drive, monkeypatch):
    """burn_preflight (the MCP dry run and the approval form) sees what POST /api/burn would refuse."""
    import asyncio
    import mcp_burn

    out = server_output(client.srv)

    async def drive_info():
        return {"device_present": True, **drive.snap}

    monkeypatch.setattr(client.srv, "drive_info", drive_info)

    def problems():
        return " | ".join(asyncio.run(mcp_burn.burn_preflight(client.srv, out.name))["problems"])

    assert "CD-RW is not blank" not in problems() and "empty ones after it" not in problems()
    drive.snap = cd_rw(blank=False)
    assert "this CD-RW is not blank" in problems()
    drive.snap = snap(capacity=USABLE + 149)
    assert "and 150 empty ones after it" in problems()


# ───────────────────────── the other paths of the output ─────────────────────────


def test_download_and_mixtape_refuse_and_the_list_has_the_marker(client):
    out = server_output(client.srv, 1200)
    r = client.get(f"/api/outputs/{out.name}/file/picture.iso")
    assert r.status_code == 409 and "no music" in r.json()["detail"]
    rows = client.get("/api/outputs").json()
    rows = rows if isinstance(rows, list) else next(v for v in rows.values() if isinstance(v, list))
    row = next(x for x in rows if out.name in (x.get("id"), x.get("item_id"), x.get("name")))
    assert len(row["audio_cd"]["tracks"]) == 2 and row["rebuildable"] is False
    got = client.srv._apply_mixtape_check(out / "picture.iso", "", {})
    assert "music tracks" in got["reason"]


def test_the_serial_goes_into_the_picture_track_and_out_again(client):
    srv = client.srv
    out = server_output(srv, 1200)
    picture, iso = out / "audio-cd" / "picture.bin", out / "picture.iso"
    job = srv.Job(id="s1", kind="burn", title="x", cmd=[], cwd=".", meta={"iso_path": str(iso), "stamp_path": str(picture), "stamp_serial": True})
    srv._prepare_burn_serial(job)
    assert disc_id.read_id_from(picture).disc_serial and disc_id.read_id_from(iso).disc_serial is None
    srv._clear_leftover_serials()  # as after a crash
    assert disc_id.read_id_from(picture).disc_serial is None


# ───────────────────────── what cdrdao prints ─────────────────────────

BEFORE_WRITE = ["Cdrdao version 1.2.5 - (C) Andreas Mueller <andreas@daneb.de>", "Starting write at speed 8...",
                "Using generic SCSI-3/MMC - Version 2.0 (options 0x0010)"]


def _rejected(srv, *lines):
    job = srv.Job(id="r1", kind="burn", title="x", cmd=[], cwd=".", meta={})
    job.logs, job.status = list(lines), "failed"
    return srv._drive_rejected_media(job)


def test_a_refusal_keeps_the_blank_and_a_started_write_does_not(client):
    srv = client.srv
    for line in ("ERROR: Unit not ready, giving up.", "ERROR: Inserted disk is not empty and not appendable.",
                 "ERROR: Length of toc (359750 blocks) exceeds capacity of CD-R (336000 blocks).",
                 'ERROR: Toc file "/x/disc.toc" is inconsistent.', "ERROR: Cannot setup device /dev/sr0."):
        assert _rejected(srv, BEFORE_WRITE[0], line), line
        assert not _rejected(srv, *BEFORE_WRITE, "Writing track 01 (mode AUDIO/AUDIO )...", line), line
        assert not _rejected(srv, "Wrote 1 of 790 MB (Buffers 100%  98%).", line), line
    assert srv._BURN_BEGUN.search(BEFORE_WRITE[1]) and srv._BURN_BEGUN.search("Starting write simulation at speed 8...")


def test_the_progress_bar_shows_the_written_part_not_the_buffers():
    jsharness.run(jsharness.func("parseProgressFromLine") + """
      const p = parseProgressFromLine;
      check(p("Wrote 0 of 790 MB (Buffers 100%  98%).") === 0, "start");
      check(p("Wrote 395 of 790 MB (Buffers 100%  98%).") === 50, "half");
      check(p("Wrote 359750 blocks. Buffer fill min 12%/max 100%.") === 100, "end");
      check(p("Wrote 0 of 0 MB (Buffers 0%  0%).") === null, "no total");
      check(p("  1048576/8388608 (12.5%) @4.0x") === 12.5, "growisofs");
    """)


RELOAD = "Disk seems to be written - hit return to reload disk."


# ───────────────────────── the mock cdrdao ─────────────────────────


@pytest.fixture()
def mock(tmp_path):
    r = Rig(tmp_path, make_state("cd-r"))
    r.out = tmp_path / "out"
    r.full, r.marker = audio_output(r.out, 6000)
    r.toc, r.picture = ac.burn_files(r.out, r.marker, r.full)
    r.cmd = lambda simulate=False: ac.cdrdao_command(DEV, r.toc, 8, simulate=simulate)
    return r


def _open_input(r, cmd):
    return subprocess.Popen(r.backend.job_command("burn", cmd), env=r.backend.env(), cwd=str(r.tmp), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def test_mock_write(mock):
    assert mock.backend.job_command("burn", mock.cmd())[1:3] == ["-m", "mock_drive.burner"]
    rc, out = mock.run(mock.cmd())
    assert rc == 0, out
    assert out.index("Starting write at speed") < out.index("Writing track 01 (mode AUDIO") < out.index("Writing track 03 (mode MODE1")
    assert " MB (Buffers " in out and "Wrote 6150 blocks." in out and "Writing finished successfully." in out
    disc = mock.disc()
    assert disc["state"] == "finalized" and disc["written_sectors"] == 6150 and disc["post_gap"] == 150
    found = disc_id.parse_tail(tail_bytes(disc))
    assert found is not None and found.iso_id == "A" * 8
    assert mock.state.snapshot()["drive"]["tray"] == "closed"


def test_mock_simulate_writes_nothing(mock):
    rc, out = mock.run(mock.cmd(simulate=True))
    assert rc == 0 and "Starting write simulation at speed" in out and "Simulation finished successfully." in out
    assert mock.disc()["state"] == "blank" and not mock.disc().get("tail")


def test_mock_used_disc_waits_for_enter(mock):
    assert mock.run(mock.cmd())[0] == 0
    p = _open_input(mock, mock.cmd())
    line = b""
    while RELOAD.encode() not in line:
        line = p.stdout.readline()
        assert line, "ended without asking"
    time.sleep(0.5)
    assert p.poll() is None
    p.terminate()
    p.wait(timeout=20)
    p.communicate()
    assert "tray opened" not in mock.events()
    p = subprocess.run(mock.backend.job_command("burn", mock.cmd()), env=mock.backend.env(), stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=30)
    assert p.returncode == 1 and "tray opened and closed" in mock.events()  # why HoloBurn keeps the input open


def test_mock_cancel_wastes_the_disc(mock):
    with mock.state.edit() as d:
        d["speed"] = 1
    p = mock.popen(mock.cmd())
    line = b""
    while b"Writing track 01" not in line:
        line = p.stdout.readline()
        assert line, "ended early"
    p.terminate()
    p.communicate(timeout=20)
    assert p.returncode != 0 and mock.disc()["state"] == "partial"


@pytest.mark.parametrize("fault,text", [("media_not_recognized", "Cannot determine status"), ("buffer_underrun", "under run")])
def test_mock_faults_end_with_1(mock, fault, text):
    mock.arm(fault)
    rc, out = mock.run(mock.cmd())
    assert rc == 1 and text in out
    assert mock.disc()["state"] == ("blank" if fault == "media_not_recognized" else "partial")


def test_mock_too_small_a_blank_and_a_wrong_disc(mock, tmp_path):
    with mock.state.edit() as d:
        d["discs"]["d1"]["atip_sectors"] = 6149
    rc, out = mock.run(mock.cmd())
    assert rc == 1 and "exceeds capacity" in out and mock.disc()["state"] == "blank"
    (tmp_path / "dvd").mkdir()
    other = Rig(tmp_path / "dvd", make_state("dvd-r"))
    rc, out = other.run(mock.cmd())
    assert rc == 1 and other.disc()["state"] == "blank"


@pytest.mark.parametrize("flag", FORBIDDEN[:5])
def test_mock_refuses_flags_we_must_not_pass(mock, flag):
    cmd = mock.cmd()
    rc, out = mock.run([*cmd[:2], flag, *cmd[2:]])
    assert rc == 2 and mock.disc()["state"] == "blank"


# ───────────────────────── the disc ID behind the post-gap ─────────────────────────


@pytest.fixture()
def device(tmp_path):
    f = tmp_path / "fake"
    f.write_bytes(b"x")
    return f


@pytest.mark.parametrize("gap,found", [(0, True), (150, True), (149, True), (300, False)])
def test_the_disc_id_is_found_before_the_post_gap(device, monkeypatch, gap, found):
    disc = bytes(500 * 2048) + disc_id.build_tail_block("LI4KPEJB", "HSWLS7QX", "goku") + bytes(gap * 2048)
    monkeypatch.setattr(disc_id, "_sg_cmd", _fake_drive(disc))
    data = disc_id.read_tail_sg(device)
    rec = disc_id.parse_tail(data)
    assert len(data) == disc_id.READ_SECTORS * 2048
    assert (rec is not None and rec.disc_serial == "HSWLS7QX") is found


def test_damage_where_the_id_belongs_is_an_error(device, monkeypatch):
    disc = bytes(700 * 2048)
    good = _fake_drive(disc)

    def scratched(fd, cdb, length):
        lba, count = int.from_bytes(cdb[2:6], "big"), int.from_bytes(cdb[7:9], "big")
        if cdb[0] == 0x28 and lba + count <= 550 and lba >= 500:
            raise OSError("medium error")
        return good(fd, cdb, length)

    monkeypatch.setattr(disc_id, "_sg_cmd", scratched)
    with pytest.raises(OSError):
        disc_id.read_tail_sg(device)


def test_a_dvd_is_read_once():
    calls = []
    disc_id.find_tail(2_298_496, 32, lambda end: (calls.append(end), (bytes(32 * 2048), None))[1])
    assert calls == [2_298_496]
