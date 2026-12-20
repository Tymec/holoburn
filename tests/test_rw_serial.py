"""A rewritable disc (DVD±RW, BD-RE, CD-RW) burned again keeps its serial, and the batch counts it as the same disc."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_disc_id_b import disc_id  # noqa: E402
from test_disc_id_b import SECTORS, burn_job, client, drive, stamped_iso, used_snap  # noqa: E402,F401

RW_GUARD = {"status": "ok", "title": "", "detail": "", "format": "dvd", "is_rewritable": True}


def test_a_rewritable_disc_keeps_its_serial(client, drive, tmp_path):
    srv = client.srv
    stamped_iso(drive.dev, "OLDISCAA", serial="KEEP2345", sectors=SECTORS)
    drive.snap = used_snap(media_type="DVD+RW", guardrail=RW_GUARD)
    job = burn_job(srv, stamped_iso(tmp_path / "disc.iso"))
    asyncio.run(srv._note_rw_disc_serial(job))
    srv._prepare_burn_serial(job)
    assert job.meta["rw_serial"] == "KEEP2345" and job.meta["disc_serial"] == "KEEP2345"
    srv._release_burn_serial(job)


def test_a_write_once_disc_gets_a_new_serial(client, drive, tmp_path):
    srv = client.srv
    stamped_iso(drive.dev, "OLDISCAA", serial="KEEP2345", sectors=SECTORS)
    job = burn_job(srv, stamped_iso(tmp_path / "disc.iso"))
    asyncio.run(srv._note_rw_disc_serial(job))  # used_snap() is a DVD-R
    srv._prepare_burn_serial(job)
    assert "rw_serial" not in job.meta and job.meta["disc_serial"] != "KEEP2345"
    srv._release_burn_serial(job)


def test_a_blank_rewritable_disc_gets_a_new_serial(client, drive, tmp_path):
    srv = client.srv
    drive.snap = used_snap(media_type="DVD+RW", is_blank=True, guardrail=RW_GUARD)
    job = burn_job(srv, stamped_iso(tmp_path / "disc.iso"))
    asyncio.run(srv._note_rw_disc_serial(job))
    assert "rw_serial" not in job.meta


def _batch(monkeypatch, srv, history, good=0, void=0):
    state = {"batch": {"id": "RW-1", "name": "DVD+RW", "media": "dvd", "total": 10, "burned_good": good, "void_discs": void,
                       "history": history}}
    monkeypatch.setattr(srv, "_load_batch", lambda: dict(state["batch"]))
    monkeypatch.setattr(srv, "_save_batch", lambda b: state.update(batch=b))
    return state


def _done(srv, status="done", **meta):
    return srv.Job(id="j", kind="burn", title="Burn", cmd=[], cwd="/tmp", status=status, meta={"iso": "a.iso", "media_type": "dvd", **meta})


def test_a_reburn_replaces_the_discs_last_count(client, monkeypatch):
    srv = client.srv
    state = _batch(monkeypatch, srv, [{"id": "e1", "ts": 1, "outcome": "void", "disc_serial": "KEEP2345"}], void=1)
    srv._record_burn_in_batch(_done(srv, rw_serial="KEEP2345", disc_serial="KEEP2345"))
    b = state["batch"]
    assert b["burned_good"] == 1 and b["void_discs"] == 0
    assert b["history"][0]["rewritten"] is True and b["history"][-1]["rewrite_of"] == "e1"


def test_a_reburn_of_a_disc_counted_elsewhere_is_not_counted_again(client, monkeypatch):
    srv = client.srv
    state = _batch(monkeypatch, srv, [])
    monkeypatch.setattr(srv, "find_by_disc_serial", lambda s: {"item": None, "history": [{"batch_id": "OTHER"}]})
    srv._record_burn_in_batch(_done(srv, rw_serial="KEEP2345", disc_serial="KEEP2345"))
    b = state["batch"]
    assert b["burned_good"] == 0 and b["void_discs"] == 0 and b["history"][-1]["rewrite_of"] == "other_batch"


def test_the_newest_burn_with_a_serial_is_the_one_on_the_disc(tmp_path):
    batches = [{"id": "B", "history": [{"id": "old", "ts": 1, "disc_serial": "KEEP2345"}, {"id": "new", "ts": 5, "disc_serial": "KEEP2345"}]}]
    assert disc_id.find_by_disc_serial(tmp_path, batches, "KEEP2345")["history"][0]["id"] == "new"


def test_a_used_rewritable_disc_without_a_serial_is_marked_reused(client, drive, tmp_path):
    srv = client.srv
    drive.snap = used_snap(media_type="BD-RE", guardrail=RW_GUARD)  # used, nothing HoloBurn stamped at its end
    job = burn_job(srv, stamped_iso(tmp_path / "disc.iso"))
    asyncio.run(srv._note_rw_disc_serial(job))
    assert job.meta.get("rw_reused") is True and "rw_serial" not in job.meta


def test_rewriting_the_calibration_disc_does_not_use_another_blank(client, monkeypatch):
    """ONYX-5, 2026-12-20: the BD-RE that held the calibration image was burned with a picture: still one disc."""
    srv = client.srv
    state = _batch(monkeypatch, srv, [{"id": "c1", "ts": 1, "outcome": "calibration"}], void=1)
    srv._record_burn_in_batch(_done(srv, rw_reused=True, disc_serial="NEWSERAA"))
    b = state["batch"]
    assert b["burned_good"] == 1 and b["void_discs"] == 0
    assert b["history"][0]["rewritten"] is True and b["history"][-1]["rewrite_of"] == "c1"


def test_a_used_rewritable_disc_with_nothing_to_match_counts_as_a_blank(client, monkeypatch):
    srv = client.srv
    state = _batch(monkeypatch, srv, [{"id": "g1", "ts": 1, "outcome": "good", "disc_serial": "OTHERSAA"}], good=1)
    srv._record_burn_in_batch(_done(srv, rw_reused=True, disc_serial="NEWSERAA"))
    b = state["batch"]
    assert b["burned_good"] == 2 and "rewrite_of" not in b["history"][-1] and not b["history"][0].get("rewritten")


def test_growisofs_refusing_a_used_disc_does_not_void_it(client, monkeypatch):
    srv = client.srv
    state = _batch(monkeypatch, srv, [])
    job = _done(srv, status="failed")
    job.logs = ["$ growisofs -Z /dev/sr0=a.iso", "FATAL: /dev/sr0 already carries isofs!"]
    srv._record_burn_in_batch(job)
    assert state["batch"]["void_discs"] == 0 and state["batch"]["history"] == []
