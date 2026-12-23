"""Batches are write-once or rewritable, and every disc has an ID (ONYX-5·2). A write-once batch numbers its burns; a
rewritable one has fixed slots 1..N, each with its own serial and what it holds now."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_disc_id import make_output  # noqa: E402
from test_disc_id_b import SECTORS, client, disc_id, drive, stamped_iso, used_snap  # noqa: E402,F401
from test_rw_serial import RW_GUARD  # noqa: E402

SER_A, SER_B = "AAAAAAA2", "BBBBBBB3"


@pytest.fixture()
def store(client, tmp_path, monkeypatch):
    srv = client.srv
    monkeypatch.setattr(srv, "BATCHES_FILE", tmp_path / "batches.json")
    monkeypatch.setattr(srv, "BATCH_FILE", tmp_path / "batch.json")
    monkeypatch.setattr(srv, "_auto_backup_data", lambda *a, **k: None)
    return srv


def make_batch(srv, code="ONYX-5", total=5, **kw):
    kw = {"name": code, "total": total, "code": code, "notes": "", "media_id": "", "media": "dvd", "in_drive": False,
          "from_drive": False, **kw}
    return asyncio.run(srv.create_batch(**kw))


def active(srv):
    return srv._load_batch()


def done(srv, **meta):
    return srv.Job(id="j", kind="burn", title="Burn", cmd=[], cwd="/tmp", status="done", meta={"iso": "goku.iso", "media_type": "dvd", **meta})


# ───────────────────────── write-once or rewritable ─────────────────────────


def test_a_batch_takes_rewritable_from_the_disc_in_the_drive(store, monkeypatch):
    async def media():
        return "MID", "bdr", True

    async def rewritable():
        return True

    monkeypatch.setattr(store, "_disc_in_drive_media", media)
    monkeypatch.setattr(store, "_disc_in_drive_rewritable", rewritable)
    make_batch(store, "ONYX-5", from_drive=True, media="")
    assert active(store)["rewritable"] is True
    monkeypatch.setattr(store, "_disc_in_drive_rewritable", lambda: asyncio.sleep(0, False))
    make_batch(store, "SPARK-5", from_drive=True, media="")
    assert active(store)["rewritable"] is False


def test_rewritable_follows_the_name_and_an_explicit_choice_wins(store):
    make_batch(store, "BD-RE-1", name="Verbatim BD-RE 25GB")
    assert active(store)["rewritable"] is True
    make_batch(store, "DVD-1", name="Verbatim AZO DVD-R")
    assert active(store)["rewritable"] is False
    make_batch(store, "DVD-2", name="Verbatim AZO DVD-R", rewritable=True)
    assert active(store)["rewritable"] is True


def test_the_editor_changes_rewritable(store):
    make_batch(store, "ONYX-5")
    none = dict.fromkeys(("action", "name", "total", "burned_good", "void_discs", "in_drive", "notes", "label", "media_id", "media", "code"))
    out = asyncio.run(store.update_batch(rewritable=True, **none))
    assert out["rewritable"] is True and active(store)["rewritable"] is True


# ───────────────────────── write-once numbering ─────────────────────────


def test_a_write_once_batch_numbers_its_burns(store):
    make_batch(store, "SPARK-5")
    store._record_burn_in_batch(done(store))
    store._record_burn_in_batch(done(store, calibration=True))
    asyncio.run(store.update_batch(action="add_void", label="x", **dict.fromkeys(("name", "total", "burned_good", "void_discs", "in_drive", "notes", "media_id", "media", "code"))))
    b = store._batch_out(active(store))
    assert [h["disc_no"] for h in b["history"]] == [1, 2, 3]
    assert [h["disc_id"] for h in b["history"]] == ["SPARK-5·1", "SPARK-5·2", "SPARK-5·3"]
    assert b["burned_good"] == 1 and b["void_discs"] == 2


def test_disc_ids_and_refs():
    srv = sys.modules["server"]
    b = {"id": "ONYX-5", "total": 5}
    assert srv.disc_ref("ONYX-5", 2) == "ONYX-5·2"
    for ref in ("2", 2, "ONYX-5·2", "onyx-5.2", "ONYX-5:2", "ONYX-5#2", "ONYX-5-2"):
        assert srv.parse_disc_ref(b, ref) == 2
    for bad in ("0", "6", "OTHER-1·2", "ONYX-5", "x"):
        with pytest.raises(ValueError):
            srv.parse_disc_ref(b, bad)


# ───────────────────────── rewritable slots ─────────────────────────


def rw_batch(srv, code="ONYX-5", total=5, media="dvd"):
    return make_batch(srv, code, total, media=media, rewritable=True)


def test_slots_list_what_each_disc_holds_and_preselect_a_never_used_one(store):
    rw_batch(store)
    b = active(store)
    b["slots"] = {"1": SER_A}
    b["history"] = [{"id": "e1", "ts": 10, "outcome": "good", "label": "Burn x", "disc_no": 1, "iso_name": "goku.iso", "library_item_name": "Goku"}]
    store._save_batch(b)
    out = store._batch_out(active(store))
    d = out["discs"]
    assert [s["id"] for s in d] == [f"ONYX-5·{i}" for i in range(1, 6)]
    assert d[0]["holding"] == "Goku" and d[0]["used"] and d[0]["serial"] == SER_A
    assert d[1]["used"] is False and d[1].get("preselected") is True and not d[0].get("preselected")
    # all used: the oldest content is preselected
    b = active(store)
    b["history"] += [{"id": f"e{n}", "ts": 100 - n, "outcome": "good", "disc_no": n, "iso_name": f"d{n}.iso"} for n in range(2, 6)]
    store._save_batch(b)
    pre = [s for s in store._batch_out(active(store))["discs"] if s.get("preselected")]
    assert [s["no"] for s in pre] == [1]  # slot 1 holds the oldest burn (ts 10)


def burn_via_api(client, drive, **form):
    d = make_output(client.srv)
    started = []
    real = client.srv.start_job

    def fake(kind, label, cmd, cwd, uses_drive=False, meta=None):
        started.append(meta)
        return client.srv.Job(id="s", kind=kind, title=label, cmd=[], cwd=str(cwd), meta=meta)

    client.srv.start_job = fake
    try:
        r = client.post("/api/burn", data={"item_id": d.name, "dummy": "false", **form})
    finally:
        client.srv.start_job = real
    return r, started


def test_the_disc_in_the_drive_is_found_by_its_serial(client, drive, mock_drive, store):
    rw_batch(store)
    b = active(store)
    b["slots"] = {"2": SER_B}
    b["history"] = [{"id": "e1", "ts": 10, "outcome": "good", "disc_no": 2, "iso_name": "goku.iso", "library_item_name": "Goku", "disc_serial": SER_B}]
    store._save_batch(b)
    stamped_iso(drive.dev, "OLDISCAA", serial=SER_B, sectors=SECTORS)
    drive.snap = used_snap(media_type="DVD+RW", guardrail=RW_GUARD)
    info = client.get("/api/drive/info").json()
    assert info["disc_slot"]["id"] == "ONYX-5·2" and info["disc_slot"]["holding"] == "Goku"
    r, started = burn_via_api(client, drive)
    assert r.status_code == 200, r.text
    meta = started[0]
    assert meta["disc_no"] == 2 and meta["disc_slot"] == "ONYX-5·2" and meta["disc_slot_how"] == "detected" and meta["rw_serial"] == SER_B


def test_an_unknown_disc_goes_to_the_chosen_slot_or_the_preselected_one(client, drive, mock_drive, store):
    rw_batch(store)
    b = active(store)
    b["history"] = [{"id": "e1", "ts": 10, "outcome": "good", "disc_no": 1, "iso_name": "goku.iso"}]
    b["slots"] = {"1": SER_A}
    store._save_batch(b)
    drive.snap = used_snap(media_type="DVD+RW", guardrail=RW_GUARD)
    stamped_iso(drive.dev, "OLDISCAA", serial=None, sectors=SECTORS)
    r, started = burn_via_api(client, drive)
    assert r.status_code == 200 and started[0]["disc_no"] == 2 and started[0]["disc_slot_how"] == "default"
    slot2 = started[0]["rw_serial"]
    assert disc_id.is_valid_id(slot2) and active(store)["slots"]["2"] == slot2  # made on first use and kept
    r, started = burn_via_api(client, drive, disc="ONYX-5·4")
    assert started[0]["disc_no"] == 4 and started[0]["disc_slot_how"] == "chosen"
    r, started = burn_via_api(client, drive, disc="2")
    assert started[0]["rw_serial"] == slot2  # the slot's serial does not change
    r, _ = burn_via_api(client, drive, disc="9")
    assert r.status_code == 400 and "1-5" in r.json()["detail"]


def test_a_disc_choice_on_a_write_once_batch_is_refused(client, drive, mock_drive, store):
    make_batch(store, "SPARK-5")
    drive.snap = used_snap(media_type="DVD-R", is_blank=True, guardrail={"status": "ok", "format": "dvd"})
    r, started = burn_via_api(client, drive, disc="1")
    assert r.status_code == 400 and "write-once" in r.json()["detail"] and not started
    r, started = burn_via_api(client, drive)
    assert r.status_code == 200 and "disc_no" not in started[0]


def test_the_slots_own_serial_is_the_one_written_to_the_disc(client, drive, store, tmp_path):
    srv = client.srv
    stamped_iso(drive.dev, "OLDISCAA", serial="KEEP2345", sectors=SECTORS)
    drive.snap = used_snap(media_type="DVD+RW", guardrail=RW_GUARD)
    job = srv.Job(id="b", kind="burn", title="Burn", cmd=[], cwd=str(tmp_path), uses_drive=True,
                  meta={"iso": "d.iso", "iso_path": str(stamped_iso(tmp_path / "d.iso")), "stamp_serial": True,
                        "disc_no": 3, "disc_slot": "ONYX-5·3", "rw_serial": SER_A})
    asyncio.run(srv._note_rw_disc_serial(job))
    srv._prepare_burn_serial(job)
    assert job.meta["rw_serial"] == SER_A and job.meta["disc_serial"] == SER_A and job.meta["rw_reused"] is True
    srv._release_burn_serial(job)


def test_burning_a_slot_again_does_not_use_another_blank(store):
    rw_batch(store)
    store._record_burn_in_batch(done(store, disc_no=2, rw_serial=SER_B, disc_serial=SER_B, rw_reused=False))
    b = active(store)
    assert b["burned_good"] == 1 and b["history"][-1]["disc_no"] == 2
    store._record_burn_in_batch(done(store, disc_no=2, rw_serial=SER_B))  # a BD-RE: no serial on the disc, the slot is enough
    store._record_burn_in_batch(done(store, disc_no=3, rw_serial=SER_A))
    b = active(store)
    assert b["burned_good"] == 2 and b["void_discs"] == 0
    assert [h.get("rewritten", False) for h in b["history"]] == [True, False, False]
    assert b["history"][1]["rewrite_of"] == b["history"][0]["id"] and "rewrite_of" not in b["history"][2]
    held = {s["no"]: s["entry_id"] for s in store.rw_slots(b) if s["used"]}
    assert held == {2: b["history"][1]["id"], 3: b["history"][2]["id"]}


def test_the_first_slot_burn_on_the_calibration_disc_takes_over_its_count(store):
    rw_batch(store, media="bdr")
    b = active(store)
    b["history"] = [{"id": "c1", "ts": 1, "outcome": "calibration"}]
    b["void_discs"] = 1
    store._save_batch(b)
    store._record_burn_in_batch(done(store, media_type="bdr", disc_no=1, rw_serial=SER_A, rw_reused=True))
    b = active(store)
    assert b["void_discs"] == 0 and b["burned_good"] == 1 and b["history"][0].get("rewritten") is True


# ───────────────────────── existing data ─────────────────────────


def test_old_batches_get_rewritable_slots_and_numbers_without_losing_anything(store):
    old_rw = {"id": "ONYX-5", "name": "Verbatim BD-RE", "media": "bdr", "total": 5, "burned_good": 2, "void_discs": 1, "history": [
        {"id": "a", "ts": 1, "outcome": "good", "disc_serial": SER_A, "rewritten": True},
        {"id": "b", "ts": 2, "outcome": "good", "disc_serial": SER_A, "rewrite_of": "a"},
        {"id": "c", "ts": 3, "outcome": "good", "disc_serial": SER_B},
        {"id": "d", "ts": 4, "outcome": "calibration"},  # no serial: left alone
    ]}
    old_wo = {"id": "SPARK-5", "name": "CD-R", "media": "cd", "total": 10, "burned_good": 2, "void_discs": 1, "history": [
        {"id": "x", "ts": 1, "outcome": "good"}, {"id": "y", "ts": 2, "outcome": "void"}, {"id": "z", "ts": 3, "outcome": "good"}]}
    store.BATCHES_FILE.write_text(__import__("json").dumps({"active_id": "ONYX-5", "batches": [old_rw, old_wo]}))
    batches = {b["id"]: b for b in store._load_batches_store()["batches"]}
    rw, wo = batches["ONYX-5"], batches["SPARK-5"]
    assert rw["rewritable"] is True and wo["rewritable"] is False
    assert rw["slots"] == {"1": SER_A, "2": SER_B}
    assert [h.get("disc_no") for h in rw["history"]] == [1, 1, 2, None]
    assert (rw["burned_good"], rw["void_discs"], len(rw["history"])) == (2, 1, 4)
    assert [h["disc_no"] for h in wo["history"]] == [1, 2, 3]
    assert (wo["burned_good"], wo["void_discs"]) == (2, 1)
    store._save_batches_store(store._load_batches_store())  # saved once, the numbers stay
    again = {b["id"]: b for b in store._load_batches_store()["batches"]}
    assert again["ONYX-5"]["slots"] == rw["slots"] and [h["disc_no"] for h in again["SPARK-5"]["history"]] == [1, 2, 3]


# ───────────────────────── assistants ─────────────────────────


def test_burn_preflight_names_the_slot_and_refuses_a_bad_disc(client, store, monkeypatch):
    import mcp_burn

    srv = client.srv
    rw_batch(store)
    iso = make_output(srv)

    async def fake_info():
        return {"device_present": True, "busy": False, "media_type": "DVD+RW", "is_blank": False, "no_disc": False,
                "guardrail": {"status": "ok", "format": "dvd", "is_rewritable": True}}

    monkeypatch.setattr(srv, "drive_info", fake_info)
    pre = asyncio.run(mcp_burn.burn_preflight(srv, iso.name))
    assert pre["disc_slot"]["id"] == "ONYX-5·1" and pre["disc_slot"]["how"] == "default" and "not used yet" in pre["disc_slot"]["text"]
    assert not pre["problems"]
    pre = asyncio.run(mcp_burn.burn_preflight(srv, iso.name, "ONYX-5·3"))
    assert pre["disc_slot"]["no"] == 3 and pre["disc_slot"]["how"] == "chosen"
    pre = asyncio.run(mcp_burn.burn_preflight(srv, iso.name, "12"))
    assert pre["disc_slot"] is None and any("1-5" in p for p in pre["problems"])
    make_batch(store, "SPARK-5")
    pre = asyncio.run(mcp_burn.burn_preflight(srv, iso.name, "1"))
    assert any("write-once" in p for p in pre["problems"])
    assert asyncio.run(mcp_burn.burn_preflight(srv, iso.name))["disc_slot"] is None


def test_the_request_keeps_the_disc_and_the_job_summary_says_which_disc(client, store):
    from mcp_server import _job_summary

    job = done(store, disc_no=2, disc_slot="ONYX-5·2", disc_slot_how="default")
    assert _job_summary(job.to_dict())["disc"] == {"id": "ONYX-5·2", "no": 2, "how": "default"}


# ───────────────────────── the log and the counts ─────────────────────────


def counts(srv):
    b = active(srv)
    return b["burned_good"], b["void_discs"], b["remaining"]


def remove(srv, entry_id):
    asyncio.run(srv.delete_batch_entry(entry_id))


def test_removing_the_newest_burn_of_a_reused_disc_counts_the_older_one_again(store):
    rw_batch(store)
    for _ in range(2):
        store._record_burn_in_batch(done(store, disc_no=1))
    store._record_burn_in_batch(done(store, disc_no=1, calibration=True))
    first, second, third = active(store)["history"]
    assert counts(store) == (0, 1, 4)
    remove(store, second["id"])  # in the middle: the last burn still counts, once
    assert counts(store) == (0, 1, 4)
    remove(store, third["id"])
    assert counts(store) == (1, 0, 4)  # the disc is used, as its first burn says
    assert not active(store)["history"][0].get("rewritten")
    remove(store, first["id"])
    assert counts(store) == (0, 0, 5)


def test_a_disc_keeps_its_last_burn_when_the_log_is_full(store):
    rw_batch(store, total=4)
    store._record_burn_in_batch(done(store, disc_no=1, iso="first.iso"))
    for i in range(60):
        store._record_burn_in_batch(done(store, disc_no=2 + i % 2))
    b = active(store)
    assert len(b["history"]) == 51  # the last 50, and the only burn of disc 1
    slots = store.rw_slots(b)
    assert slots[0]["used"] and slots[0]["holding"] == "first" and store._default_slot(slots)["no"] == 4
    assert counts(store) == (3, 0, 1)

    make_batch(store, "SPARK-5", total=100)
    for _ in range(60):
        store._record_burn_in_batch(done(store))
    assert len(active(store)["history"]) == 50


def test_a_disc_with_a_serial_but_no_burn_in_the_log_is_not_preferred_to_a_blank_one(store):
    rw_batch(store, total=3)
    b = active(store)
    b["slots"] = {"1": SER_A}
    b["history"] = [{"id": "e2", "ts": 5, "outcome": "good", "disc_no": 2}]
    store._save_batch(b)
    assert store._default_slot(store.rw_slots(active(store)))["no"] == 3
    b["history"].append({"id": "e3", "ts": 6, "outcome": "good", "disc_no": 3})
    store._save_batch(b)
    assert store._default_slot(store.rw_slots(active(store)))["no"] == 1


def test_a_batch_has_a_largest_size(client, store):
    assert client.post("/api/batches", data={"name": "x", "total": "10001"}).status_code == 400
    rw_batch(store)
    r = client.post("/api/batch", data={"total": "2000000"})
    assert r.status_code == 400 and "at most 10000" in r.json()["detail"] and active(store)["total"] == 5
    assert client.post("/api/batch", data={"total": "10000"}).status_code == 200
    b = active(store)
    b["total"] = 2_000_000  # saved by an older version
    store._save_batch(b)
    assert active(store)["total"] == 10_000
