"""Disc ID, part B: the per-burn serial swapped in place, reading the disc in the drive, the re-burn warning,
output IDs in the batch history, and the automatic project saved for each generate job.

The drive is a regular file (DISC_DEVICE) and the disc probe is replaced; nothing here builds or burns a real disc."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import disc_id  # noqa: E402

from test_disc_id import S, SECTORS, fake_job, make_output, put, sparse_iso  # noqa: E402,F401

SERIAL = "ZZZZ2345"


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


def stamped_iso(path: Path, iso_id: str = "ABCDEFGH", serial: str | None = None, sectors: int = 4096) -> Path:
    sparse_iso(path, sectors)
    assert disc_id.stamp_iso(path, iso_id, "hint", disc_serial=serial)
    return path


def used_snap(**over):
    return {
        "no_disc": False, "is_blank": False, "drive_model": "TEST", "media_type": "DVD-R", "mid": "X", "free_sectors": 0,
        "guardrail": {"status": "warn", "title": "Disc is Already Written (Not Blank)", "detail": "", "format": "dvd"},
        **over,
    }


@pytest.fixture()
def drive(client, tmp_path, monkeypatch):
    """A drive whose disc is a stamped ISO file; `drive.snap` is what the probe answers."""
    srv = client.srv
    dev = stamped_iso(tmp_path / "dev.iso", "DRIVEAAA", sectors=SECTORS)
    state = type("Drive", (), {})()
    state.dev, state.snap, state.probes = dev, used_snap(), 0
    monkeypatch.setattr(srv, "DISC_DEVICE", str(dev))

    async def probe():
        state.probes += 1
        return dict(state.snap)

    monkeypatch.setattr(srv, "_probe_drive_snapshot", probe)
    srv.forget_disc_id_read()
    yield state
    srv.forget_disc_id_read()


# ───────────────────────── the serial swap ─────────────────────────


def test_set_serial_round_trip_keeps_length_and_time(tmp_path):
    iso = stamped_iso(tmp_path / "a.iso")
    before_head = iso.read_bytes()[: -disc_id.DISC_ID_SECTORS * S]
    os.utime(iso, (1_000_000_000, 1_000_000_000))
    st = iso.stat()
    got = disc_id.set_serial(iso, SERIAL)
    assert (got.iso_id, got.disc_serial) == ("ABCDEFGH", SERIAL)
    assert iso.stat().st_size == st.st_size and iso.stat().st_mtime_ns == st.st_mtime_ns
    assert disc_id.read_id_from(iso).disc_serial == SERIAL
    assert disc_id.has_serial(iso)
    assert iso.read_bytes()[: -disc_id.DISC_ID_SECTORS * S] == before_head  # only the last 16 sectors changed
    assert disc_id.set_serial(iso, None).disc_serial is None
    assert not disc_id.has_serial(iso)
    assert iso.read_bytes() == stamped_iso(tmp_path / "same.iso").read_bytes()  # back to the byte


def test_set_serial_leaves_a_foreign_or_missing_tail_alone(tmp_path):
    plain = sparse_iso(tmp_path / "plain.iso")
    assert disc_id.set_serial(plain, SERIAL) is None
    assert not any(plain.read_bytes())
    iso = stamped_iso(tmp_path / "a.iso")
    put(iso, 4096 - 2, b"\x07picture")  # a sector of the block overwritten: not the block this tool wrote
    before = iso.read_bytes()
    assert disc_id.set_serial(iso, SERIAL) is None
    assert iso.read_bytes() == before
    odd = tmp_path / "odd.iso"
    odd.write_bytes(b"x" * (100 * S + 5))
    assert disc_id.set_serial(odd, SERIAL) is None


def test_set_serial_refuses_a_bad_serial(tmp_path):
    iso = stamped_iso(tmp_path / "a.iso")
    with pytest.raises(ValueError):
        disc_id.set_serial(iso, "not valid!")
    assert not disc_id.has_serial(iso)


# ───────────────────────── the burn job around it ─────────────────────────


def burn_job(srv, iso: Path, **meta):
    job = srv.Job(id="b", kind="burn", title="Burn disc.iso", cmd=[], cwd=str(iso.parent),
                  meta={"iso": iso.name, "iso_path": str(iso), "stamp_serial": True, **meta}, uses_drive=True)
    return job


def test_a_burn_puts_a_serial_in_the_iso_and_takes_it_out_again(client, tmp_path):
    srv = client.srv
    iso = stamped_iso(tmp_path / "disc.iso")
    job = burn_job(srv, iso, output_id="out1")
    srv._prepare_burn_serial(job)
    serial = job.meta["disc_serial"]
    assert disc_id.is_valid_id(serial) and job.meta["serial_on_disc"] is True and job.meta["disc_id"] == "ABCDEFGH"
    assert disc_id.read_id_from(iso).disc_serial == serial  # what the burn program reads
    assert job._serial_iso == iso
    srv._release_burn_serial(job)
    assert job._serial_iso is None and not disc_id.has_serial(iso)
    assert iso.read_bytes() == stamped_iso(tmp_path / "ref.iso").read_bytes()


def test_a_running_burn_program_keeps_its_serial_until_the_next_start(client, tmp_path):
    srv = client.srv
    iso = stamped_iso(tmp_path / "disc.iso")
    job = burn_job(srv, iso)
    srv._prepare_burn_serial(job)
    srv._release_burn_serial(job, burner_running=True)
    assert disc_id.has_serial(iso) and any("still running" in line for line in job.logs)
    srv._clear_leftover_serials()  # at the next start: clears what a stopped burn left in a library ISO
    assert disc_id.has_serial(iso)  # (not in the library folder: untouched)
    d = make_output(srv)
    disc_id.stamp_iso(d / "disc.iso", "LEFTOVER", reserved=True)
    disc_id.set_serial(d / "disc.iso", SERIAL)
    assert disc_id.has_serial(d / "disc.iso")
    srv._clear_leftover_serials()
    assert not disc_id.has_serial(d / "disc.iso") and disc_id.read_id_from(d / "disc.iso").iso_id == "LEFTOVER"


def test_an_iso_without_a_block_is_burned_as_it_is_and_says_so(client, tmp_path):
    srv = client.srv
    iso = sparse_iso(tmp_path / "disc.iso")
    before = iso.read_bytes()
    job = burn_job(srv, iso)
    srv._prepare_burn_serial(job)
    assert job.meta["serial_on_disc"] is False and "disc_serial" not in job.meta and job._serial_iso is None
    assert iso.read_bytes() == before
    assert any("without a serial" in line for line in job.logs)
    job2 = burn_job(srv, stamped_iso(tmp_path / "x.iso"), stamp_serial=False)  # a dry run never asks for one
    srv._prepare_burn_serial(job2)
    assert "disc_serial" not in job2.meta and "serial_on_disc" not in job2.meta


def test_the_history_entry_links_the_output_the_disc_and_the_serial(client):
    srv = client.srv
    job = srv.Job(id="h", kind="burn", title="Burn disc.iso", cmd=[], cwd="/", uses_drive=True, meta={
        "iso": "disc.iso", "output_id": "20240101-000000_idabc123", "project_id": "p1", "disc_id": "ABCDEFGH",
        "disc_serial": SERIAL, "library_item_id": "lib1"})
    job.status = "done"
    srv._record_burn_in_batch(job)
    entry = srv._load_batch()["history"][-1]
    assert (entry["output_id"], entry["project_id"], entry["disc_id"], entry["disc_serial"], entry["iso_name"]) == (
        "20240101-000000_idabc123", "p1", "ABCDEFGH", SERIAL, "disc.iso")
    assert "serial_on_disc" not in entry
    nojob = srv.Job(id="h2", kind="burn", title="t", cmd=[], cwd="/", uses_drive=True, meta={"iso": "disc.iso", "serial_on_disc": False})
    nojob.status = "failed"
    srv._record_burn_in_batch(nojob)
    last = srv._load_batch()["history"][-1]
    assert last["serial_on_disc"] is False and last["outcome"] == "void" and "disc_serial" not in last
    dry = srv.Job(id="h3", kind="burn", title="t", cmd=[], cwd="/", uses_drive=True, meta={"iso": "d.iso", "dummy": True})
    dry.status = "done"
    n = len(srv._load_batch()["history"])
    srv._record_burn_in_batch(dry)
    assert len(srv._load_batch()["history"]) == n  # dry runs are not logged


# ───────────────────────── reading the disc in the drive ─────────────────────────


def test_reading_a_stamped_disc_names_it(client, drive):
    srv = client.srv
    d = make_output(srv, disc_id="DRIVEAAA")
    got = asyncio.run(srv.read_drive_disc_id())
    assert got["status"] == "stamped" and got["disc_id"] == "DRIVEAAA" and got["disc_serial"] is None
    assert got["match"]["output_id"] == d.name and got["match"]["exact"] is False
    disc_id.set_serial(drive.dev, SERIAL)
    srv.forget_disc_id_read()
    got = asyncio.run(srv.read_drive_disc_id())
    assert got["disc_serial"] == SERIAL


def test_the_other_drive_states(client, drive, tmp_path):
    srv = client.srv
    for snap, status in (
        ({"no_disc": True}, "no_disc"),
        ({"is_blank": True}, "blank"),
        ({"guardrail": {"is_bdr": True}}, "unsupported"),
    ):
        drive.snap = used_snap(**snap)
        assert asyncio.run(srv.read_drive_disc_id())["status"] == status
    drive.snap = used_snap()
    sparse_iso(drive.dev, SECTORS)  # a written disc from before disc IDs: nothing stamped
    srv.forget_disc_id_read()
    assert asyncio.run(srv.read_drive_disc_id())["status"] == "not_stamped"
    srv.DISC_DEVICE = str(tmp_path / "missing")
    assert asyncio.run(srv.read_drive_disc_id())["status"] == "no_drive"


def test_a_busy_drive_is_not_read(client, drive):
    srv = client.srv

    async def go():
        async with srv.DRIVE_LOCK:
            return await srv.read_drive_disc_id()

    assert asyncio.run(go())["status"] == "busy"


def test_the_disc_is_read_once_per_drive_state_and_again_after_a_change(client, drive, monkeypatch):
    srv = client.srv
    reads = []
    real = srv._read_drive_tail
    monkeypatch.setattr(srv, "_read_drive_tail", lambda: (reads.append(1), real())[1])
    for _ in range(4):
        assert asyncio.run(srv.read_drive_disc_id())["status"] == "stamped"
    assert len(reads) == 1  # the same disc: cached
    srv.forget_disc_id_read()  # a burn or a tray move
    asyncio.run(srv.read_drive_disc_id())
    assert len(reads) == 2
    drive.snap = used_snap(mid="OTHER")  # another disc in the drive
    asyncio.run(srv.read_drive_disc_id())
    assert len(reads) == 3
    srv._disc_id_cache["at"] -= srv.DISC_ID_CACHE_S + 1  # older than the cache time
    asyncio.run(srv.read_drive_disc_id())
    assert len(reads) == 4


def test_a_read_that_fails_is_unreadable_not_an_error(client, drive, monkeypatch):
    srv = client.srv

    def boom():
        raise OSError("input/output error")

    monkeypatch.setattr(srv, "_read_drive_tail", boom)
    got = asyncio.run(srv.read_drive_disc_id())
    assert got["status"] == "unreadable" and "input/output error" in got["message"]
    monkeypatch.setattr(srv, "_read_drive_tail", lambda: (0, None))
    assert asyncio.run(srv.read_drive_disc_id())["status"] == "unreadable"


def test_the_drive_routes_carry_the_disc_id(client, drive):
    srv = client.srv
    info = client.get("/api/drive/info").json()
    assert info["disc_id"] == "DRIVEAAA" and info["disc_id_status"] == "stamped"
    assert "DRIVEAAA" in info["disc_id_message"] and "blank disc" in info["guardrail"]["detail"]
    assert client.get("/api/drive/disc-id").json()["disc_id"] == "DRIVEAAA"
    srv.forget_disc_id_read()
    n = drive.probes
    plain = client.get("/api/drive/info", params={"read_disc_id": "false"}).json()
    assert "disc_id" not in plain and drive.probes == n + 1


def test_a_disc_that_is_already_burned_blocks_a_real_burn_but_not_a_dry_run(client, drive):
    srv = client.srv
    d = make_output(srv)
    disc_id.stamp_iso(d / "disc.iso", "BURNME22", reserved=True)
    r = client.post("/api/burn", data={"item_id": d.name, "dummy": "false"})
    assert r.status_code == 409 and "DRIVEAAA" in r.json()["detail"] and "blank disc" in r.json()["detail"]
    assert not [j for j in srv.JOBS.values() if j.kind == "burn" and j.meta.get("output_id") == d.name]


def test_a_dry_run_carries_the_ids_but_asks_for_no_serial(client, drive, monkeypatch):
    srv = client.srv
    started = []
    monkeypatch.setattr(srv, "start_job", lambda kind, label, cmd, cwd, uses_drive=False, meta=None: (
        started.append(meta), srv.Job(id="s", kind=kind, title=label, cmd=[], cwd=str(cwd), meta=meta))[1])
    d = make_output(srv, project_id="proj1")
    disc_id.stamp_iso(d / "disc.iso", "BURNME22", reserved=True)
    assert client.post("/api/burn", data={"item_id": d.name, "dummy": "true"}).status_code == 200
    assert client.post("/api/burn", data={"item_id": d.name, "force_override": "true"}).status_code == 200
    dry, real = started
    assert dry["disc_id"] == real["disc_id"] == "BURNME22" and dry["output_id"] == d.name and dry["project_id"] == "proj1"
    assert dry["stamp_serial"] is False and real["stamp_serial"] is True


# ───────────────────────── the re-burn warning and old history ─────────────────────────


def add_history(srv, *entries):
    store = srv._load_batches_store()
    store["batches"][0]["history"] = list(entries)
    srv._save_batches_store(store)


def test_the_reburn_warning_counts_earlier_burns(client):
    srv = client.srv
    d = make_output(srv)
    assert srv.reburn_warning(d.name) == ""
    add_history(srv, {"id": "a", "ts": 1_700_000_000, "outcome": "good", "output_id": d.name})
    text = srv.reburn_warning(d.name)
    assert "already burned on 2023-" in text and "outcome good" in text and "more time" not in text
    add_history(
        srv,
        {"id": "a", "ts": 1_700_000_000, "outcome": "bad", "output_id": d.name},
        {"id": "b", "ts": 1_800_000_000, "outcome": "good", "output_id": d.name},
        {"id": "c", "ts": 1_900_000_000, "outcome": "void", "output_id": "someone-else"},
    )
    text = srv.reburn_warning(d.name)
    assert "2027-" in text and "outcome good" in text and "and 1 more time before" in text
    assert srv.reburn_warning("__calibration_random__") == ""


def test_old_history_is_linked_when_it_is_certain_and_only_then(client):
    srv = client.srv
    name = f"only{uuid.uuid4().hex[:6]}.iso"
    one = make_output(srv, iso_name=name, disc_id="BYID2222")
    twin = f"twin{uuid.uuid4().hex[:6]}.iso"
    make_output(srv, iso_name=twin)
    make_output(srv, iso_name=twin)
    add_history(
        srv,
        {"id": "n", "ts": 1, "outcome": "good", "iso_name": name},
        {"id": "i", "ts": 2, "outcome": "good", "iso_name": "gone.iso", "disc_id": "BYID2222"},
        {"id": "t", "ts": 3, "outcome": "good", "iso_name": twin},  # two outputs share the name: not certain
        {"id": "k", "ts": 4, "outcome": "good", "iso_name": "x.iso", "output_id": "kept"},
    )
    store = srv._load_batches_store()
    assert srv._backfill_output_ids(store) is True
    by_id = {h["id"]: h.get("output_id") for h in store["batches"][0]["history"]}
    assert by_id == {"n": one.name, "i": one.name, "t": None, "k": "kept"}
    assert srv._backfill_output_ids(store) is False  # nothing more is certain: the twin stays unlinked


def test_the_library_list_shows_the_warning_and_the_project(client):
    srv = client.srv
    burned = make_output(srv, project_id="projX", library_item_id="libX")
    fresh = make_output(srv)
    add_history(srv, {"id": "a", "ts": int(time.time()), "outcome": "good", "output_id": burned.name})
    items = {i["id"]: i for i in client.get("/api/outputs").json()["items"]}
    assert len(items[burned.name]["burned_before"]) == 1 and "already burned" in items[burned.name]["burn_warning"]
    assert items[burned.name]["project_id"] == "projX"
    assert items[fresh.name]["burned_before"] == [] and not items[fresh.name]["burn_warning"]


def test_the_assistant_preflight_warns_and_stops_on_a_burned_disc(client, drive):
    from mcp_burn import burn_preflight

    srv = client.srv
    d = make_output(srv)
    add_history(srv, {"id": "a", "ts": int(time.time()), "outcome": "good", "output_id": d.name})
    pre = asyncio.run(burn_preflight(srv, d.name))
    assert any("already burned" in w for w in pre["warnings"])
    assert any("already burned" in p and "DRIVEAAA" in p for p in pre["problems"])
    assert pre["drive"]["disc_id"] == "DRIVEAAA"


# ───────────────────────── the automatic project ─────────────────────────


def generate_output(srv, lib_id: str, kind: str = "hologram", **proj):
    d = make_output(srv)
    (d / "project.json").write_text(json.dumps({
        "kind": kind, "mode": "model", "preset": "dvd-5-120mm", "library_item_id": lib_id, "library_item_name": "My Model",
        "params": {"width": 30, **proj}}))
    return d


def settle(srv, d: Path, status="done", job_kind="generate-hologram", **meta):
    job = fake_job(srv, d, kind=job_kind)
    job.status = status
    job.meta.update(meta)
    srv._settle_output(job)
    return job


def projects_of(srv, lib_id: str):
    return [p for p in srv.list_projects(srv.DATA_DIR, srv.LIBRARY_DIR) if p.get("library_item_id") == lib_id]


def test_a_finished_generate_job_saves_one_automatic_project(client):
    srv = client.srv
    lib = f"lib{uuid.uuid4().hex[:6]}"
    first = generate_output(srv, lib)
    job = settle(srv, first)
    (proj,) = projects_of(srv, lib)
    assert proj["auto"] is True and proj["kind"] == "hologram" and proj["name"] == "My Model (3D Hologram)"
    assert proj["params"]["width"] == 30 and proj["last_output_id"] == first.name
    assert job.meta["project_id"] == proj["id"]
    assert json.loads((first / "meta.json").read_text())["project_id"] == proj["id"]
    again = generate_output(srv, lib, width=44)  # the same asset and kind: the same project, not a second one
    settle(srv, again)
    (proj2,) = projects_of(srv, lib)
    assert proj2["id"] == proj["id"] and proj2["params"]["width"] == 44 and proj2["last_output_id"] == again.name
    other_kind = generate_output(srv, lib, kind="tilt")
    settle(srv, other_kind, job_kind="generate-tilt")
    assert sorted(p["kind"] for p in projects_of(srv, lib)) == ["hologram", "tilt"]


def test_a_project_the_owner_saved_is_never_overwritten(client):
    srv = client.srv
    lib = f"lib{uuid.uuid4().hex[:6]}"
    mine = srv.save_project(srv.DATA_DIR, srv.LIBRARY_DIR, {
        "name": "Mine", "kind": "hologram", "library_item_id": lib, "library_item_name": "My Model", "params": {"width": 11}})
    assert not mine.get("auto")
    d = generate_output(srv, lib, width=99)
    job = settle(srv, d, project_id=mine["id"])  # the request came from this saved project
    (only,) = projects_of(srv, lib)
    assert only["id"] == mine["id"] and only["name"] == "Mine" and only["params"]["width"] == 11 and not only.get("auto")
    assert only["last_output_id"] == d.name and job.meta["project_id"] == mine["id"]
    d2 = generate_output(srv, lib, width=55)  # no project asked for: the owner's project is not an auto one, so a new auto one
    settle(srv, d2)
    assert sorted(bool(p.get("auto")) for p in projects_of(srv, lib)) == [False, True]
    wrong = generate_output(srv, f"{lib}-other")  # a project of another asset is not used
    settle(srv, wrong, project_id=mine["id"])
    assert [p["id"] for p in projects_of(srv, f"{lib}-other")] != [mine["id"]]
    assert len(projects_of(srv, f"{lib}-other")) == 1


def test_failed_cancelled_and_test_jobs_save_no_project(client):
    srv = client.srv
    lib = f"lib{uuid.uuid4().hex[:6]}"
    for status in ("failed", "cancelled"):
        d = generate_output(srv, lib)
        settle(srv, d, status=status)
        assert not d.exists()
    assert projects_of(srv, lib) == []
    patches = generate_output(srv, lib)
    proj = json.loads((patches / "project.json").read_text())
    (patches / "project.json").write_text(json.dumps({**proj, "mode": "test-patches"}))
    settle(srv, patches)
    assert projects_of(srv, lib) == []
    no_asset = generate_output(srv, "")
    job = settle(srv, no_asset)
    assert "project_id" not in job.meta
    calib = generate_output(srv, lib)
    settle(srv, calib, job_kind="generate-test")  # the Direction Test is not an auto-project kind
    assert projects_of(srv, lib) == []
    assert "project_id" not in json.loads((calib / "meta.json").read_text())


def test_editing_an_automatic_project_makes_it_the_owners(client):
    srv = client.srv
    lib = f"lib{uuid.uuid4().hex[:6]}"
    settle(srv, generate_output(srv, lib))
    (proj,) = projects_of(srv, lib)
    assert proj["auto"] is True
    r = client.patch(f"/api/projects/{proj['id']}", json={"name": "Renamed"})
    assert r.status_code == 200 and not r.json()["project"].get("auto")
    settle(srv, generate_output(srv, lib, width=70))  # the renamed one is left alone; a new auto project appears
    assert sorted(bool(p.get("auto")) for p in projects_of(srv, lib)) == [False, True]
    keep = next(p for p in projects_of(srv, lib) if p.get("auto"))
    r = client.patch(f"/api/projects/{keep['id']}", json={"name": "Still auto", "auto": True})
    assert r.json()["project"]["auto"] is True


def test_the_generate_forms_take_a_project_id(client):
    srv = client.srv
    import inspect

    for fn in (srv.generate_hologram, srv.generate_tilt, srv.generate_art2d, srv.generate_zoetrope):
        assert "project_id" in inspect.signature(fn).parameters
