"""The disc ID in the last sectors of a DVD image: stamp and read back, never over picture data, survives a bad
sector; the Mixtape layout keeps those sectors free and puts the ID in the volume label."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import disc_id  # noqa: E402
import mixtape  # noqa: E402

SECTORS = 70000
S = 2048


def sparse_iso(path: Path, sectors: int = 4096) -> Path:
    with path.open("wb") as f:
        f.truncate(sectors * S)
    return path


def put(path: Path, sector: int, data: bytes) -> None:
    with path.open("r+b") as f:
        f.seek(sector * S)
        f.write(data)


# ───────────────────────── the record ─────────────────────────


def test_record_has_a_fixed_size_and_checks_itself():
    rec = disc_id.make_record("ABCDEFGH", hint="my disc")
    assert len(rec) == disc_id.RECORD_SIZE and rec[:4] == b"HBID"
    parsed = disc_id.parse_record(rec)
    assert (parsed.iso_id, parsed.disc_serial, parsed.hint) == ("ABCDEFGH", None, "my disc")
    flipped = bytearray(rec)
    flipped[8] ^= 0x01
    assert disc_id.parse_record(bytes(flipped)) is None


def test_both_ids_are_in_the_record_and_covered_by_the_checksum():
    rec = disc_id.make_record("ABCDEFGH", "ZZZZ2345")
    parsed = disc_id.parse_record(rec)
    assert (parsed.iso_id, parsed.disc_serial) == ("ABCDEFGH", "ZZZZ2345")
    for pos in (6, 13, 14, 21):  # any byte of either ID
        bad = bytearray(rec)
        bad[pos] ^= 0x01
        assert disc_id.parse_record(bytes(bad)) is None
    assert disc_id.make_record("ABCDEFGH")[14:22] == b"\x00" * 8  # not burned yet


def test_bad_ids_are_refused():
    with pytest.raises(ValueError):
        disc_id.make_record("abc")
    with pytest.raises(ValueError):
        disc_id.make_record("ABCDEFGH", "1111111!")
    assert disc_id.is_valid_id(disc_id.new_id())


def test_tail_block_is_whole_sectors_of_copies():
    block = disc_id.build_tail_block("ABCDEFGH", "ZZZZ2345", "x")
    assert len(block) == disc_id.DISC_ID_SECTORS * S
    assert block[:S] == block[S : 2 * S]
    assert disc_id.parse_tail(block).disc_serial == "ZZZZ2345"
    # Part B swaps the block of a finished ISO on the fly: the bytes must be exactly what stamp_iso writes
    assert disc_id.build_tail_block("ABCDEFGH", None, "x") == block.replace(disc_id.make_record("ABCDEFGH", "ZZZZ2345", "x"), disc_id.make_record("ABCDEFGH", None, "x"))


# ───────────────────────── stamp and read ─────────────────────────


def test_stamp_and_read_round_trip(tmp_path):
    iso = sparse_iso(tmp_path / "a.iso")
    assert disc_id.stamp_iso(iso, "ABCDEFGH", "my disc")
    found = disc_id.read_id_from(iso)
    assert (found.iso_id, found.disc_serial, found.hint) == ("ABCDEFGH", None, "my disc")
    assert found.copies == disc_id.READ_SECTORS // 2 * disc_id.RECORDS_PER_SECTOR // 1 or found.copies > 0
    assert iso.stat().st_size == 4096 * S  # the size does not change
    # nothing before the block is touched
    assert not any((iso.read_bytes()[: (4096 - disc_id.DISC_ID_SECTORS) * S]))


def test_a_stamp_can_be_replaced_and_gets_a_serial(tmp_path):
    iso = sparse_iso(tmp_path / "a.iso")
    assert disc_id.stamp_iso(iso, "ABCDEFGH")
    assert disc_id.stamp_iso(iso, "ABCDEFGH", disc_serial="ZZZZ2345")
    found = disc_id.read_id_from(iso)
    assert (found.iso_id, found.disc_serial) == ("ABCDEFGH", "ZZZZ2345")


def test_refuses_a_tail_that_is_not_empty(tmp_path):
    iso = sparse_iso(tmp_path / "a.iso")
    put(iso, 4096 - 3, b"\x01picture")
    before = iso.read_bytes()
    warnings: list[str] = []
    assert disc_id.stamp_iso(iso, "ABCDEFGH", warn=warnings.append) is False
    assert iso.read_bytes() == before
    assert warnings and "not empty" in warnings[0]
    assert disc_id.read_id_from(iso) is None


def test_a_reserved_tail_is_written_whatever_it_held(tmp_path):
    iso = sparse_iso(tmp_path / "a.iso")
    put(iso, 4096 - 3, b"\x01picture")
    assert disc_id.stamp_iso(iso, "ABCDEFGH", reserved=True)
    assert disc_id.read_id_from(iso).iso_id == "ABCDEFGH"


def test_survives_a_corrupted_sector_and_even_most_of_them(tmp_path):
    iso = sparse_iso(tmp_path / "a.iso")
    assert disc_id.stamp_iso(iso, "ABCDEFGH", "h")
    put(iso, 4096 - 5, os.urandom(S))
    put(iso, 4096 - 1, b"\xff" * S)
    assert disc_id.read_id_from(iso).iso_id == "ABCDEFGH"
    for sec in range(4096 - disc_id.DISC_ID_SECTORS, 4096 - 1):
        put(iso, sec, os.urandom(S))
    assert disc_id.read_id_from(iso) is None  # the last copy is destroyed too


def test_a_flipped_bit_in_one_copy_does_not_change_the_answer(tmp_path):
    iso = sparse_iso(tmp_path / "a.iso")
    disc_id.stamp_iso(iso, "ABCDEFGH", disc_serial="ZZZZ2345")
    data = bytearray(iso.read_bytes())
    data[-S + 10] ^= 0x04
    iso.write_bytes(bytes(data))
    found = disc_id.read_id_from(iso)
    assert (found.iso_id, found.disc_serial) == ("ABCDEFGH", "ZZZZ2345")


def test_ignores_files_that_were_not_stamped(tmp_path):
    assert disc_id.read_id_from(sparse_iso(tmp_path / "zeros.iso")) is None
    noise = tmp_path / "noise.iso"
    noise.write_bytes(os.urandom(64 * S))
    assert disc_id.read_id_from(noise) is None
    tiny = tmp_path / "tiny.iso"
    tiny.write_bytes(b"HBID")
    assert disc_id.read_id_from(tiny) is None
    assert disc_id.read_id_from(tmp_path / "missing.iso") is None
    assert disc_id.read_id_from(tmp_path) is None  # a folder


def test_a_file_that_is_not_whole_sectors_is_left_alone(tmp_path):
    iso = tmp_path / "odd.iso"
    iso.write_bytes(b"\x00" * (100 * S + 5))
    assert disc_id.stamp_iso(iso, "ABCDEFGH") is False


# ───────────────────────── the Mixtape ─────────────────────────


def test_the_label_carries_the_id_and_replaces_an_old_one():
    assert mixtape.volume_label_with_id("HOLOBURN_MIXTAPE", "ABCDEFGH") == "HOLOBURN_MIXTAPE HB-ABCDEFGH"
    again = mixtape.volume_label_with_id("HOLOBURN_MIXTAPE HB-ABCDEFGH", "ZZZZ2345")
    assert again == "HOLOBURN_MIXTAPE HB-ZZZZ2345"
    long = mixtape.volume_label_with_id("x" * 40, "ABCDEFGH")
    assert len(long) <= 32 and long.endswith("HB-ABCDEFGH")
    assert mixtape.volume_label_with_id("Mix", None) == "Mix"


def test_the_layout_keeps_the_last_sectors_free():
    files = [{"name": "a.mp3", "size_bytes": 3 * S, "folder": "Audio"}]
    outer = mixtape.compute_mixtape_layout(files, zone="outer")
    assert outer["disc_id_sectors"] == disc_id.DISC_ID_SECTORS
    assert outer["data_lba_range"][1] == outer["total_sectors"] - disc_id.DISC_ID_SECTORS - 1
    assert outer["disc_id_lba_range"] == [outer["total_sectors"] - disc_id.DISC_ID_SECTORS, outer["total_sectors"] - 1]
    inner = mixtape.compute_mixtape_layout(files, zone="inner")
    assert inner["holo_lba_range"][1] == inner["total_sectors"] - disc_id.DISC_ID_SECTORS - 1
    bd = mixtape.compute_mixtape_layout(files, preset="bdr-25-htl")
    assert bd["disc_id_sectors"] == 0 and bd["data_lba_range"][1] == bd["total_sectors"] - 1


@pytest.mark.parametrize("zone", ["outer", "inner"])
def test_splice_reserves_the_tail_stamps_it_and_labels_the_disc(tmp_path, zone):
    iso = sparse_iso(tmp_path / "disc.iso", SECTORS)
    song = tmp_path / "song.mp3"
    song.write_bytes(os.urandom(5 * S + 100))
    manifest = mixtape.splice_mixtape_into_iso(
        iso,
        [mixtape.MixtapeInputFile(folder="Audio", name="song.mp3", source_path=song, size_bytes=song.stat().st_size)],
        volume_label="Road trip",
        zone=zone,
        verify=False,
        disc_id="ABCDEFGH",
        disc_hint="disc",
    )
    assert manifest["disc_id"] == "ABCDEFGH"
    assert manifest["volume_label"] == "Road trip HB-ABCDEFGH"
    assert disc_id.read_id_from(iso).iso_id == "ABCDEFGH"
    assert manifest["reserved_tail_sectors"] == disc_id.DISC_ID_SECTORS
    assert all(f["start_lba"] + f["sectors"] <= SECTORS - disc_id.DISC_ID_SECTORS for f in manifest["files"])
    assert manifest["holo_lba_range"][1] <= SECTORS - disc_id.DISC_ID_SECTORS - 1
    data = iso.read_bytes()
    assert "HB-ABCDEFGH".encode("utf-16-be") in data[16 * S : 18 * S]  # Joliet label
    assert b"HB_ABCDEFGH" in data[16 * S : 17 * S]  # ISO-9660 label (no hyphen allowed there)


def test_splice_leaves_picture_data_in_the_tail_alone_and_adds_no_id_or_label(tmp_path):
    iso = sparse_iso(tmp_path / "disc.iso", SECTORS)
    put(iso, SECTORS - 3, b"\x07picture-from-the-base-image")
    tail_before = iso.read_bytes()[-disc_id.DISC_ID_SECTORS * S :]
    song = tmp_path / "song.mp3"
    song.write_bytes(os.urandom(5 * S + 100))
    log: list[str] = []
    manifest = mixtape.splice_mixtape_into_iso(
        iso,
        [mixtape.MixtapeInputFile(folder="Audio", name="song.mp3", source_path=song, size_bytes=song.stat().st_size)],
        volume_label="Road trip", zone="outer", verify=False, disc_id="ABCDEFGH", disc_hint="disc", log=log.append,
    )
    assert manifest["disc_id"] is None
    assert iso.read_bytes()[-disc_id.DISC_ID_SECTORS * S :] == tail_before  # picture data untouched
    assert disc_id.read_id_from(iso) is None
    assert "HB-ABCDEFGH" not in manifest["volume_label"]
    assert any("not empty" in m and m.startswith("[warning]") for m in log)


def test_splice_keeps_the_id_a_finished_image_already_has(tmp_path):
    iso = sparse_iso(tmp_path / "disc.iso", SECTORS)
    assert disc_id.stamp_iso(iso, "OLDOLD22", "disc")
    manifest = mixtape.splice_mixtape_into_iso(iso, [], zone="outer", verify=False, disc_id="OLDOLD22", disc_hint="disc")
    assert manifest["disc_id"] == "OLDOLD22" and disc_id.read_id_from(iso).iso_id == "OLDOLD22"


def test_a_blu_ray_sized_image_gets_no_id(tmp_path):
    iso = sparse_iso(tmp_path / "bd.iso", 6_000_000)
    manifest = mixtape.splice_mixtape_into_iso(iso, [], zone="outer", preset="bdr-25-htl", verify=False, disc_id="ABCDEFGH")
    assert manifest["disc_id"] is None and manifest["reserved_tail_sectors"] == 0
    assert disc_id.read_id_from(iso) is None


# ───────────────────────── the server ─────────────────────────


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


def make_output(srv, iso_name="disc.iso", **meta) -> Path:
    d = srv.OUTPUTS_DIR / f"20240101-000000_id{uuid.uuid4().hex[:6]}"
    d.mkdir(parents=True)
    sparse_iso(d / iso_name, SECTORS)
    (d / "meta.json").write_text(json.dumps({"preset": "dvd-5-120mm", "name": "disc", **meta}))
    (d / "project.json").write_text(json.dumps({"params": {}}))
    return d


def fake_job(srv, d: Path, media_type="dvd", kind="generate-hologram"):
    job = srv.Job(id="t", kind=kind, title="t", cmd=[], cwd=str(d), meta={"iso": str(d / "disc.iso"), "media_type": media_type})
    job.status = "done"
    job._new_output = d
    (d / srv.BUILDING).touch()
    return job


def test_a_finished_generate_job_stamps_the_iso_before_it_is_listed(client):
    srv = client.srv
    d = make_output(srv)
    job = fake_job(srv, d)
    srv._settle_output(job)
    stamped = disc_id.read_id_from(d / "disc.iso")
    assert stamped is not None
    assert job.meta["disc_id"] == stamped.iso_id
    assert json.loads((d / "meta.json").read_text())["disc_id"] == stamped.iso_id
    assert not (d / srv.BUILDING).exists()
    item = next(i for i in client.get("/api/outputs").json()["items"] if i["id"] == d.name)
    assert item["disc_id"] == stamped.iso_id


def test_a_full_tail_fails_the_job_and_a_blu_ray_image_is_left_alone(client):
    srv = client.srv
    d = make_output(srv)
    put(d / "disc.iso", SECTORS - 2, b"\x01data")
    job = fake_job(srv, d)
    job.meta["iso_sectors"] = SECTORS
    srv._settle_output(job)
    assert job.status == "failed" and job.returncode == 1
    assert any("no room for the disc ID" in line and "[help:disc-id]" in line and "Disc-ID" in line for line in job.logs)
    assert not d.exists()  # not published: the output folder is removed like any failed build
    d1 = make_output(srv)
    put(d1 / "disc.iso", SECTORS - 2, b"\x01data")
    job1 = fake_job(srv, d1)  # a preset whose geometry is unknown: said so
    srv._settle_output(job1)
    assert job1.status == "failed" and any("does not know the geometry" in line and "[help:disc-id]" in line for line in job1.logs)
    d2 = make_output(srv)
    srv._settle_output(fake_job(srv, d2, media_type="bdr"))
    assert disc_id.read_id_from(d2 / "disc.iso") is None


def test_lookup_by_iso_id_and_by_serial(client):
    srv = client.srv
    d = make_output(srv, disc_id="LOOKUP22")
    batches = srv._load_batches_store()
    b = batches["batches"][0]
    b["history"] = [
        {"id": "h1", "ts": 1, "outcome": "good", "label": "Burn disc.iso", "disc_id": "LOOKUP22", "disc_serial": "SERIAL22", "iso_name": "disc.iso"},
        {"id": "h2", "ts": 2, "outcome": "void", "label": "Burn other.iso", "disc_id": "OTHERID2"},
        {"id": "h3", "ts": time.time() + 60, "outcome": "bad", "label": "Burn disc.iso", "iso_name": "disc.iso", "output_id": d.name},  # no ID on the entry: by its output
    ]
    srv._save_batches_store(batches)
    found = srv.find_by_disc_id("LOOKUP22")
    assert found["item"]["id"] == d.name and found["item"]["iso_name"] == "disc.iso"
    assert [h["id"] for h in found["history"]] == ["h1", "h3"]
    assert found["history"][0]["batch_id"] == b["id"]
    by_serial = srv.find_by_disc_serial("SERIAL22")
    assert by_serial["item"]["id"] == d.name and by_serial["history"][0]["id"] == "h1"
    assert srv.find_by_disc_id("NOSUCHID") is None
    assert srv.find_by_disc_serial("NOSERIAL") is None
    assert srv.find_by_disc_id("OTHERID2")["item"] is None  # the ISO is gone, the burn is still logged


def wait_done(client, r):
    assert r.status_code == 200, r.text
    job = client.srv.JOBS[r.json()["id"]]
    end = time.time() + 30
    while job.finished_at is None and time.time() < end:
        time.sleep(0.02)
    assert job.finished_at is not None
    return job


def test_a_splice_of_a_finished_iso_keeps_its_id_in_stamp_label_and_meta(client):
    srv = client.srv
    d = make_output(srv)
    disc_id.stamp_iso(d / "disc.iso", "KEEPME22", "disc")
    job = wait_done(client, client.post(f"/api/outputs/{d.name}/apply-mixtape", data={"include_guide": "true"}))
    assert job.status == "done", job.logs[-5:]
    assert disc_id.read_id_from(d / "disc.iso").iso_id == "KEEPME22"
    assert json.loads((d / "meta.json").read_text())["disc_id"] == "KEEPME22"
    assert json.loads((d / "mixtape.json").read_text())["volume_label"].endswith("HB-KEEPME22")
    assert srv.find_by_disc_id("KEEPME22")["item"]["id"] == d.name


def test_the_16_character_joliet_label_keeps_the_name_and_iso9660_keeps_the_id(tmp_path):
    iso = sparse_iso(tmp_path / "disc.iso", SECTORS)
    name = "HOLOBURN_MIXTAPE"
    mixtape.splice_mixtape_into_iso(iso, [], volume_label=name, zone="outer", verify=False, disc_id="ABCDEFGH", disc_hint="disc")
    with iso.open("rb") as f:
        f.seek(16 * S)
        primary, joliet = f.read(S), f.read(S)
    assert primary[40:72].decode("ascii") == "HOLOBURN_MIXTAPE_HB_ABCDEFGH    "
    assert joliet[0] == 2 and joliet[40:72].decode("utf-16-be") == name
