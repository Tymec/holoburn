"""CD media kind core (docs/specs/cd-support.md package A): ATIP capacity, CD speeds, guardrail, CD presets, batches."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bluray  # noqa: E402
import disc_id  # noqa: E402
import media_kinds as mk  # noqa: E402
import preset_files as pf  # noqa: E402

INFO_BLANK = """Drive: HL-DT-ST BD-RE BP60NB10
Current profile: CD-R (0x0009)
Disc status: empty, sessions 1, erasable False
Next writable address: LBA 0 (295232 sectors free)
ATIP: CD-R, lead-in start 97:24:01 (manufacturer code), last lead-out start 79:59:71 = LBA 359846
Write speed descriptor: write 706 kB/s
Write speed descriptor: write 1411 kB/s
Write speed descriptor: write 2822 kB/s
Write speed descriptor: write 4234 kB/s
"""
MOCK_STYLE_ATIP = "ATIP: CD-R, lead-in start 97m24s01f (manufacturer code), last lead-out start 79:59:74 = LBA 359849"


def guard(raw=INFO_BLANK, blank=True, media="CD-R (0x0009)", free=295232):
    return bluray.analyze_drive_media(no_disc=False, is_blank=blank, media_type=media, mid=None, free_sectors=free, raw_info=raw)


# ───────────────────────── ATIP and capacity ─────────────────────────


def test_atip_line_parses_in_both_spellings():
    got = bluray.parse_atip(INFO_BLANK)
    assert got == {"capacity_sectors": 359846, "lead_in": "97:24:01", "media_id": "ATIP 97:24:01"}
    assert bluray.parse_atip(MOCK_STYLE_ATIP)["capacity_sectors"] == 359849
    assert bluray.parse_atip(MOCK_STYLE_ATIP)["media_id"] == "ATIP 97:24:01"
    assert bluray.parse_atip("Drive: x\nCurrent profile: DVD-R") is None
    assert bluray.parse_atip("") is None


def test_a_blank_cd_reports_the_atip_capacity_not_the_packet_count():
    gr = guard()
    assert gr["format"] == "cd" and gr["is_cd"] and not gr["is_rewritable"]
    assert gr["capacity_sectors"] == 359846 and gr["capacity_source"] == "atip" and gr["track_free_blocks"] == 295232
    assert gr["free_sectors"] == 359846
    assert gr["mid"] == "ATIP 97:24:01"
    assert gr["title"] == "CD-R (2D pictures)" and gr["status"] == "info" and gr["burn_allowed"] is True
    assert "experimental" not in gr["detail"]
    assert "295,232 sectors for packet writing" in gr["detail"] and "359,846 (ATIP)" in gr["detail"]
    assert "2D pictures" in gr["detail"] and "Ritek Medical Aqua" in gr["detail"]


def test_the_packet_note_is_left_out_when_the_counts_do_not_match_32_over_39():
    gr = guard(free=359000)
    assert "packet writing" not in gr["detail"] and gr["free_sectors"] == 359846


def test_a_cd_without_an_atip_line_keeps_the_drives_count_and_has_no_capacity():
    gr = guard(raw="Current profile: CD-R (0x0009)\nDisc status: empty", free=300000)
    assert gr["capacity_sectors"] is None and gr["capacity_source"] is None and gr["free_sectors"] == 300000


def test_a_cd_rw_is_rewritable_and_a_written_cd_r_is_refused():
    rw = guard(media="CD-RW (0x000A)", blank=False)
    assert rw["is_rewritable"] and rw["burn_allowed"] and rw["title"] == "CD-RW (2D pictures)"
    cd_r = guard(blank=False)
    assert cd_r["burn_allowed"] is False and cd_r["status"] == "warn"


def test_the_empty_guardrail_has_the_capacity_keys():
    gr = bluray.analyze_drive_media(no_disc=True, is_blank=False, media_type=None, mid=None, free_sectors=None)
    assert gr["capacity_sectors"] is None and gr["format"] is None


# ───────────────────────── server: speeds, snapshot, batches ─────────────────────────


@pytest.fixture()
def srv(monkeypatch, tmp_path):
    server = importlib.import_module("server")
    monkeypatch.setattr(server, "BATCHES_FILE", tmp_path / "batches.json")
    monkeypatch.setattr(server, "BATCH_FILE", tmp_path / "batch.json")
    monkeypatch.setattr(server, "PRESETS_DIR", tmp_path / "presets")
    monkeypatch.setattr(server, "_auto_backup_data", lambda: None)
    return server


class FakeDrive:
    def __init__(self, raw, mediainfo=""):
        self.raw, self.mediainfo = raw, mediainfo

    async def probe_raw(self):
        return self.raw, self.mediainfo

    def present(self):
        return True


def run(coro):
    return asyncio.run(coro)


def upd(srv, **kw):
    args = dict(action=None, name=None, total=None, burned_good=None, void_discs=None, in_drive=None, notes=None,
                label=None, media_id=None, media=None, code=None, capacity_sectors=None)
    return run(srv.update_batch(**{**args, **kw}))


def test_cd_write_speeds_are_real_cd_multiples(srv, monkeypatch):
    monkeypatch.setattr(srv, "_drive", lambda: FakeDrive(INFO_BLANK))
    snap = run(srv._probe_drive_snapshot())
    assert snap["write_speeds"] == [4, 8, 16, 24]  # 706/1411/2822/4234 kB/s at 176 kB/s
    assert snap["capacity_sectors"] == 359846 and snap["capacity_source"] == "atip" and snap["track_free_blocks"] == 295232
    assert snap["free_sectors"] == 359846 and snap["mid"] == "ATIP 97:24:01" and snap["is_blank"]
    assert srv._snap_media_kind(snap) == "cd"


def test_cd_without_speed_lines_defaults_to_4_8_16(srv, monkeypatch):
    raw = "\n".join(ln for ln in INFO_BLANK.splitlines() if "Write speed" not in ln)
    monkeypatch.setattr(srv, "_drive", lambda: FakeDrive(raw))
    assert run(srv._probe_drive_snapshot())["write_speeds"] == [4, 8, 16]


def test_a_dvd_probe_has_no_capacity_and_keeps_its_speeds(srv, monkeypatch):
    raw = "Current profile: DVD-R (0x0011)\nDisc status: empty\nNext writable address: LBA 0 (2295104 sectors free)\nWrite speed descriptor: write 5540 kB/s"
    monkeypatch.setattr(srv, "_drive", lambda: FakeDrive(raw))
    snap = run(srv._probe_drive_snapshot())
    assert snap["write_speeds"] == [4] and snap["capacity_sectors"] is None and srv._snap_media_kind(snap) == "dvd"


def test_the_cd_media_id_keeps_its_colons():
    assert disc_id.clean_media_id("ATIP 97:24:01") == "ATIP 97:24:01"


def test_batch_media_knows_cd(srv):
    assert srv._batch_media({"media": "cd"}) == "cd"
    assert srv._batch_media({"name": "Verbatim CD-R AZO"}) == "cd"
    assert srv._batch_media({"name": "Ritek CD-RW 4x"}) == "cd"
    assert srv._batch_media({"name": "Verbatim AZO DVD-R"}) == "dvd"
    assert srv._batch_media({"name": "Verbatim BD-R 25"}) == "bdr"
    assert srv._batch_media({"name": "x", "calibrated_preset": "cd-80"}) == "cd"
    assert srv._normalize_batch({"id": "A", "media": "CD", "media_id": "ATIP 97:24:01", "capacity_sectors": "359846"}) | {} \
        == srv._normalize_batch({"id": "A", "media": "cd", "media_id": "ATIP 97:24:01", "capacity_sectors": 359846})
    assert srv._normalize_batch({"id": "A", "media": "cd"})["capacity_sectors"] is None


def test_create_and_update_batch_accept_cd_and_refuse_other_kinds(srv):
    store = run(srv.create_batch(name="CD-R", total=10, code="CD-1", notes="", media_id="ATIP 97:24:01", media="cd",
                                 in_drive=False, from_drive=False, capacity_sectors=359846))
    b = next(x for x in store["batches"] if x["id"] == "CD-1")
    assert (b["media"], b["media_id"], b["capacity_sectors"]) == ("cd", "ATIP 97:24:01", 359846)
    for bad in ("hd", "DVDR"):
        with pytest.raises(Exception) as ei:
            run(srv.create_batch(name="x", total=5, code=None, notes="", media_id="", media=bad, in_drive=False, from_drive=False))
        assert getattr(ei.value, "status_code", 400) == 400 and '"cd"' in str(ei.value.detail)
    got = upd(srv, media="dvd", capacity_sectors=0)
    assert got["media"] == "dvd" and got["capacity_sectors"] is None
    with pytest.raises(Exception):
        upd(srv, media="hd")


def test_every_media_kind_is_accepted_by_the_rest_validators(srv):
    for kind in mk.MEDIA_KINDS:
        got = upd(srv, media=kind)
        assert got["media"] == kind


def test_from_drive_makes_a_cd_batch_with_the_atip_capacity(srv, monkeypatch):
    monkeypatch.setattr(srv, "_drive", lambda: FakeDrive(INFO_BLANK))
    store = run(srv.create_batch(name="CD", total=10, code="CD-2", notes="", media_id="", media="", in_drive=False, from_drive=True))
    b = next(x for x in store["batches"] if x["id"] == "CD-2")
    assert (b["media"], b["media_id"], b["capacity_sectors"], b["in_drive"]) == ("cd", "ATIP 97:24:01", 359846, True)


def test_work_preset_for_a_cd_batch(srv, monkeypatch):
    batch = {"id": "A", "media": "cd", "calibrated": False}
    monkeypatch.setattr(srv, "_load_batch", lambda: batch)
    monkeypatch.setattr(srv, "_load_settings", lambda: {"default_preset": "dvd-5-120mm"})
    assert srv.work_preset() == "cd-80"
    batch["capacity_sectors"] = 333000
    assert srv.work_preset() == "cd-74"
    batch.update(calibrated=True, calibrated_preset="file:m:meas")
    assert srv.work_preset() == "file:m:meas"
    assert srv._build_preset("", False) == "file:m:meas"
    dvd = {"id": "B", "media": "dvd", "calibrated": False}
    monkeypatch.setattr(srv, "_load_batch", lambda: dvd)
    assert srv.work_preset() == "dvd-5-120mm"


def test_preset_mismatch_only_compares_the_same_kind(srv, monkeypatch):
    monkeypatch.setattr(srv, "_load_batch", lambda: {"calibrated": True, "calibrated_preset": "cd-80"})
    assert srv.preset_mismatch("dvd-5-120mm") == ""  # another kind: the media guardrail covers that
    assert "cd-80" in srv.preset_mismatch("cd-74")


def test_estimates_and_limits_know_cd(srv):
    assert srv.ESTIMATED_ISO_BYTES["cd"] == 737_000_000
    assert srv._estimated_iso_bytes("cd") == 737_000_000 and srv._estimated_iso_bytes("dvd") == 4_700_000_000
    srv.check_generation_limits("cd")


def test_the_one_2d_only_refusal(srv):
    mk.refuse_2d_only("dvd", "hologram")
    mk.refuse_2d_only("bdr", "tilt")
    with pytest.raises(mk.MediaKindRefused, match="Use 2D Art or Zoetrope for CD"):
        mk.refuse_2d_only("cd", "hologram")
    with pytest.raises(Exception) as ei:
        srv.refuse_2d_only("cd", "tilt")
    assert ei.value.status_code == 400 and ei.value.detail == mk.REFUSE_2D_ONLY_TEXT


# ───────────────────────── media kind of an image ─────────────────────────


def test_detect_iso_media_format_reads_meta_and_the_sidecar_never_the_size(tmp_path):
    iso = tmp_path / "a.iso"
    iso.write_bytes(b"\0" * 4096)
    assert bluray.detect_iso_media_format(iso, {"media_type": "cd"}) == "cd"
    assert bluray.detect_iso_media_format(iso, {"media_type": "dvd"}) == "dvd"
    assert bluray.detect_iso_media_format(iso, {}) == "dvd"
    (tmp_path / "a.iso.json").write_text(json.dumps({"format": "cd-rom-mode1-v1"}))
    assert bluray.detect_iso_media_format(iso, {}) == "cd"
    assert bluray.detect_iso_media_format(iso, None) == "cd"
    (tmp_path / "a.iso.json").write_text("not json")
    assert bluray.detect_iso_media_format(iso, {}) == "dvd"


# ───────────────────────── CD presets ─────────────────────────


def test_builtin_cd_presets_match_upstream():
    by = {p["id"]: p for p in mk.builtin_cd_presets()}
    assert set(by) == {"cd-80", "cd-74", "ritek-medical-aqua", "verbatim-azo-43438"}
    assert by["cd-80"]["sectors"] == 359849 and by["cd-74"]["sectors"] == 333000
    assert by["ritek-medical-aqua"]["innerRadiusMm"] == pytest.approx(24.911275)
    assert all(pf.entry_problem(p, "cd") is None for p in by.values())
    geo = mk.cd_entry_geometry(by["cd-80"])
    assert geo == {"sectors": 359849, "r0": 24.5, "r1": 56.8, "velocity": 1200.0, "pitch_linear": 0.0, "pitch_quadratic": 0.0, "pitch_cubic": 0.0}


def test_a_cd_entry_takes_sectors_or_total_sectors_and_defaults_the_rest():
    base = {"id": "x", "innerRadiusMm": 24.5, "outerRadiusMm": 56.8}
    assert pf.entry_problem({**base, "sectors": 359849}, "cd") is None
    assert pf.entry_problem({**base, "totalSectors": 359849}, "cd") is None
    assert pf.entry_problem(base, "cd") == "missing sectors"
    assert pf.entry_problem({**base, "sectors": 0}, "cd") == "sectors must be a positive number"
    assert pf.entry_problem({**base, "sectors": 1, "linearVelocityMmPerSecond": -1}, "cd") == "linearVelocityMmPerSecond must be a positive number"
    assert pf.entry_problem({**base, "sectors": 1, "pitchCubic": "x"}, "cd") == "pitchCubic must be a number"
    assert pf.entry_problem({"id": "x", "sectors": 1}, "cd") == "missing innerRadiusMm"
    geo = mk.cd_entry_geometry({**base, "totalSectors": 5, "pitchQuadratic": 0.1})
    assert geo["sectors"] == 5 and geo["velocity"] == 1200.0 and geo["pitch_quadratic"] == 0.1


def test_preset_media_tells_the_three_kinds_apart(tmp_path):
    (tmp_path / "meas.json").write_text(json.dumps({"cdPresets": [{"id": "m1", "sectors": 359846, "innerRadiusMm": 24.9, "outerRadiusMm": 57.9, "capacitySectors": 359846}]}))
    (tmp_path / "multi.json").write_text(json.dumps({"dvdPresets": [{"id": "d", "totalSectors": 1, "innerRadiusMm": 24, "outerRadiusMm": 58}],
                                                      "cdPresets": [{"id": "c", "sectors": 1, "innerRadiusMm": 24, "outerRadiusMm": 58}]}))
    (tmp_path / "flat-cd.json").write_text(json.dumps({"mediaType": "cd", "sectors": 1, "innerRadiusMm": 24, "outerRadiusMm": 58}))
    assert mk.preset_media("cd-80", tmp_path) == "cd" and mk.preset_media("CD-74") == "cd"
    assert mk.preset_media("ritek-medical-aqua") == "cd"
    assert mk.preset_media("file:meas:m1", tmp_path) == "cd" and mk.preset_media("meas", tmp_path) == "cd"
    assert mk.preset_media("file:multi:c", tmp_path) == "cd" and mk.preset_media("file:multi:d", tmp_path) == "dvd"
    assert mk.preset_media("flat-cd", tmp_path) == "cd"
    assert mk.preset_media("dvd-5-120mm", tmp_path) == "dvd" and mk.preset_media("", tmp_path) == "dvd"
    assert mk.preset_media("bdr-25-htl", tmp_path) == "bdr"
    assert mk.preset_media("file:../x:y", tmp_path) == "dvd"
    assert bluray.is_bdr_preset("cd-80") is False  # the thin wrapper stays BD-R only


def test_presets_listing_has_the_builtin_cd_presets_usable(srv, monkeypatch):
    async def engine():
        return "dvd-5-120mm  Standard DVD"
    monkeypatch.setattr(srv, "_engine_presets_text", engine)
    data = run(srv.list_presets())
    by = {p["id"]: p for p in data["presets"]}
    cd = by["cd-80"]
    assert cd["media_type"] == "cd" and cd["usable"] is True and cd["track_pitch_um"] == 1.6 and cd["total_sectors"] == 359849
    assert cd["media_label"] == "CD-R" and cd["scope"] == "builtin" and cd["custom"] is False
    assert {"cd-74", "ritek-medical-aqua", "verbatim-azo-43438"} <= set(by)
    assert by["dvd-5-120mm"]["media_type"] == "dvd"


def test_the_lr_pair_setter_refuses_a_cd_preset(srv, monkeypatch):
    monkeypatch.setattr(srv, "_load_settings", lambda: {})
    with pytest.raises(Exception) as ei:
        run(srv.post_settings_lr_pair(preset="cd-80", pair=sorted(srv.GRATING_PAIRS)[0]))
    assert ei.value.status_code == 400 and ei.value.detail == "CD presets have no L/R grating pair"
