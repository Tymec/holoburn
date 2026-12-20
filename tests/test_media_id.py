"""The blank's media ID: in the disc ID record (written with the serial at burn time), on batches, and the new-spindle
match that drive_info reports."""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
import tempfile
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import disc_id  # noqa: E402

S = 2048


def sealed(buf: bytearray) -> bytes:
    buf[60:64] = zlib.crc32(bytes(buf[:60])).to_bytes(4, "little")
    return bytes(buf)


# ───────────────────────── the record ─────────────────────────


def test_media_id_round_trips_with_the_serial():
    rec = disc_id.make_record("ABCDEFGH", "ZZZZ2345", "my disc", "MCC 03RG20")
    assert len(rec) == disc_id.RECORD_SIZE
    got = disc_id.parse_record(rec)
    assert (got.iso_id, got.disc_serial, got.hint, got.media_id) == ("ABCDEFGH", "ZZZZ2345", "my disc", "MCC 03RG20")
    assert rec[38] == len("MCC 03RG20") and rec[39:49] == b"MCC 03RG20" and rec[4] == 1  # still version 1


def test_media_id_with_a_slash_and_in_a_tail_block():
    block = disc_id.build_tail_block("ABCDEFGH", "ZZZZ2345", "x", media_id="CMCMAG/BA5")
    assert len(block) == disc_id.DISC_ID_SECTORS * S
    found = disc_id.parse_tail(block)
    assert found.media_id == "CMCMAG/BA5" and found.disc_serial == "ZZZZ2345" and found.copies == disc_id.DISC_ID_SECTORS * 32


def test_a_record_without_a_media_id_is_valid_and_has_none():
    rec = disc_id.make_record("ABCDEFGH", "ZZZZ2345", "my disc")
    assert rec[38:60] == b"\x00" * 22  # the 22 reserved bytes of the old layout, all zero
    got = disc_id.parse_record(rec)
    assert got is not None and got.media_id is None and got.iso_id == "ABCDEFGH"
    assert disc_id.parse_record(disc_id.make_record("ABCDEFGH", media_id="")).media_id is None


def test_an_old_record_written_by_the_old_layout_still_reads():
    old = bytearray(64)
    old[0:4], old[4], old[5] = b"HBID", 1, 3
    old[6:14], old[14:22], old[22:25] = b"ABCDEFGH", b"ZZZZ2345", b"abc"
    got = disc_id.parse_record(sealed(old))
    assert (got.iso_id, got.disc_serial, got.hint, got.media_id) == ("ABCDEFGH", "ZZZZ2345", "abc", None)


def test_the_media_id_is_covered_by_the_checksum():
    rec = disc_id.make_record("ABCDEFGH", "ZZZZ2345", media_id="MCC 03RG20")
    for pos in (38, 39, 48):
        bad = bytearray(rec)
        bad[pos] ^= 0x01
        assert disc_id.parse_record(bytes(bad)) is None
    assert disc_id.parse_tail(bytes(bytearray(rec[:60]) + b"\x00\x00\x00\x00")) is None  # bad CRC: no record at all


def test_twenty_characters_fit_and_more_are_cut():
    twenty = "ABCDEFGHIJ0123456789"
    assert disc_id.parse_record(disc_id.make_record("ABCDEFGH", media_id=twenty)).media_id == twenty
    assert disc_id.parse_record(disc_id.make_record("ABCDEFGH", media_id=twenty + "XYZ")).media_id == twenty
    assert disc_id.clean_media_id("x" * 50) == "x" * 20


def test_non_ascii_and_odd_characters_are_stripped():
    assert disc_id.clean_media_id("  MCC 03RG20 — é ") == "MCC03RG20"
    assert disc_id.clean_media_id("MCC  03RG20\x00\n") == "MCC 03RG20"
    rec = disc_id.make_record("ABCDEFGH", media_id="CMCéMAG/BA5")
    assert disc_id.parse_record(rec).media_id == "CMCMAG/BA5"
    assert disc_id.parse_record(disc_id.make_record("ABCDEFGH", media_id="éè")).media_id is None


def test_a_field_with_a_bad_length_or_bytes_does_not_spoil_the_record():
    base = bytearray(disc_id.make_record("ABCDEFGH", "ZZZZ2345"))
    too_long = bytearray(base)
    too_long[38] = 21
    non_ascii = bytearray(base)
    non_ascii[38:41] = bytes([2, 0xC3, 0xA9])
    for rec in (sealed(too_long), sealed(non_ascii)):
        got = disc_id.parse_record(rec)
        assert got is not None and got.iso_id == "ABCDEFGH" and got.media_id is None


def test_same_media_id_ignores_case_and_spacing():
    assert disc_id.same_media_id("mcc 03rg20", "MCC  03RG20 ")
    assert not disc_id.same_media_id("MCC 03RG20", "CMCMAG/BA5")
    assert not disc_id.same_media_id("", "")
    assert not disc_id.same_media_id(None, "MCC 03RG20")


def test_burn_swap_writes_the_media_id_and_the_release_takes_it_out(tmp_path):
    iso = tmp_path / "disc.iso"
    iso.write_bytes(b"\x00" * (4096 * S))
    assert disc_id.stamp_iso(iso, "ABCDEFGH", "disc")
    before = iso.read_bytes()
    swap = disc_id.swap_serial(iso, "ZZZZ2345", "MCC 03RG20")
    assert swap.found.media_id == "MCC 03RG20" and swap.found.disc_serial == "ZZZZ2345"
    assert disc_id.read_id_from(iso).media_id == "MCC 03RG20"
    assert disc_id.set_serial(iso, None).media_id is None  # the ISO file is as it was
    assert iso.read_bytes() == before


def test_burn_swap_without_a_media_id_is_as_before(tmp_path):
    iso = tmp_path / "disc.iso"
    iso.write_bytes(b"\x00" * (4096 * S))
    disc_id.stamp_iso(iso, "ABCDEFGH", "disc")
    got = disc_id.set_serial(iso, "ZZZZ2345")
    assert got.disc_serial == "ZZZZ2345" and got.media_id is None


# ───────────────────────── batches ─────────────────────────


@pytest.fixture()
def srv(monkeypatch, tmp_path):
    server = importlib.import_module("server")
    monkeypatch.setattr(server, "BATCHES_FILE", tmp_path / "batches.json")
    monkeypatch.setattr(server, "BATCH_FILE", tmp_path / "batch.json")
    monkeypatch.setattr(server, "_auto_backup_data", lambda: None)
    return server


def run(coro):
    return asyncio.run(coro)


def burn_job(srv, status="done", **meta):
    return srv.Job(id="j1", kind="burn", title="Burn", cmd=[], cwd="/tmp", status=status,
                   meta={"iso": "disc.iso", "media_type": "dvd", **meta})


def test_batch_media_field_wins_and_old_batches_are_guessed(srv):
    assert srv._batch_media({"name": "Verbatim BD-R 25", "media": "dvd"}) == "dvd"
    assert srv._batch_media({"name": "Some spindle", "media": "bdr"}) == "bdr"
    assert srv._batch_media({"name": "Verbatim BD-R 25"}) == "bdr"  # no field: the old guess
    assert srv._batch_media({"name": "Verbatim AZO DVD-R"}) == "dvd"
    assert srv._normalize_batch({"id": "A", "media": "CD"})["media"] == "cd"
    assert srv._normalize_batch({"id": "A", "media": "HD"})["media"] == ""
    assert srv._normalize_batch({"id": "A", "media": "BDR", "media_id": " MCC 03RG20 "})["media"] == "bdr"


def test_create_batch_stores_media_id_media_and_the_disc_in_drive(srv):
    store = run(srv.create_batch(name="Verbatim", total=50, code="AAA-1", notes="", media_id="MCC 03RG20", media="dvd",
                                 in_drive=True, from_drive=False))
    b = next(x for x in store["batches"] if x["id"] == "AAA-1")
    assert (b["media_id"], b["media"], b["in_drive"], b["in_spindle"]) == ("MCC 03RG20", "dvd", True, 49)
    assert store["active_id"] == "AAA-1"
    with pytest.raises(Exception):
        run(srv.create_batch(name="x", total=5, code=None, notes="", media_id="", media="hd", in_drive=False, from_drive=False))


def test_create_batch_from_drive_reads_the_disc(srv, monkeypatch):
    async def fake():
        return "CMCMAG/BA5", "bdr", True
    monkeypatch.setattr(srv, "_disc_in_drive_media", fake)
    store = run(srv.create_batch(name="BD", total=25, code="BD-1", notes="", media_id="", media="", in_drive=False, from_drive=True))
    b = next(x for x in store["batches"] if x["id"] == "BD-1")
    assert (b["media_id"], b["media"], b["in_drive"]) == ("CMCMAG/BA5", "bdr", True)


def test_a_burn_logged_in_a_batch_without_a_media_id_stores_it(srv):
    srv._save_batch({"id": "A-1", "name": "Verbatim", "total": 50, "history": []})
    srv._record_burn_in_batch(burn_job(srv, media_id="MCC 03RG20"))
    b = srv._load_batch()
    assert b["media_id"] == "MCC 03RG20" and b["history"][-1]["media_id"] == "MCC 03RG20"


def test_a_burn_never_overwrites_the_media_id_of_a_batch(srv):
    srv._save_batch({"id": "A-1", "name": "Verbatim", "total": 50, "media_id": "MCC 03RG20", "history": []})
    srv._record_burn_in_batch(burn_job(srv, media_id="RITEK-R10-0"))
    b = srv._load_batch()
    assert b["media_id"] == "MCC 03RG20" and b["history"][-1]["media_id"] == "RITEK-R10-0"


def test_batch_match_for_a_blank_new_and_known_spindle(srv):
    srv._save_batch({"id": "A-1", "name": "Old", "total": 50, "media_id": "MCC 03RG20"})
    srv._save_batch({"id": "B-1", "name": "BD", "total": 25, "media_id": "CMCMAG/BA5", "media": "bdr"})
    known = srv._drive_batch_match({"no_disc": False, "is_blank": True, "mid": "mcc 03rg20"})
    assert known["id"] == "A-1" and known["active"] is False and known["media"] == "dvd"
    assert srv._drive_batch_match({"no_disc": False, "is_blank": True, "mid": "BRAND NEW"}) is None
    assert srv._drive_batch_match({"no_disc": False, "is_blank": True, "mid": None}) is None
    assert srv._drive_batch_match({"no_disc": True, "is_blank": False, "mid": "MCC 03RG20"}) is None
    assert srv._drive_batch_match({"no_disc": False, "is_blank": True, "mid": "CMCMAG/BA5"})["active"] is True


def test_batch_match_for_a_written_disc_uses_the_disc_id_first(srv):
    srv._save_batch({"id": "A-1", "name": "Old", "total": 50, "media_id": "MCC 03RG20"})
    srv._save_batch({"id": "B-1", "name": "Other", "total": 50, "media_id": "OTHER-1"})
    used = {"no_disc": False, "is_blank": False, "mid": "OTHER-1", "media_id": "OTHER-1",
            "disc_match": {"batch_id": "A-1", "batch_name": "Old"}}
    assert srv._drive_batch_match(used)["id"] == "A-1"  # the burn log wins over the media ID
    assert srv._drive_batch_match({**used, "disc_match": None, "media_id": "MCC 03RG20"})["id"] == "A-1"  # from its record
    assert srv._drive_batch_match({**used, "disc_match": None, "media_id": None, "mid": None}) is None


def test_use_current_batch_gives_the_active_batch_the_media_id_and_kind(srv):
    srv._save_batch({"id": "A-1", "name": "My discs", "total": 50, "burned_good": 3})
    out = run(srv.update_batch(action=None, name=None, total=None, burned_good=None, void_discs=None, in_drive=None,
                               notes=None, label=None, media_id="MCC 03RG20", media="dvd", code=None))
    assert (out["media_id"], out["media"], out["burned_good"]) == ("MCC 03RG20", "dvd", 3)
    assert srv._drive_batch_match({"no_disc": False, "is_blank": True, "mid": "MCC 03RG20"})["id"] == "A-1"
    with pytest.raises(Exception):
        run(srv.update_batch(action=None, name=None, total=None, burned_good=None, void_discs=None, in_drive=None,
                             notes=None, label=None, media_id=None, media="hd", code=None))
