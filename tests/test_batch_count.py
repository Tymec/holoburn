"""What counts against a batch.

Two burns used a blank from the spindle that they did not use: one the drive refused before writing (the disc was
just inserted), and one on another kind of disc (a BD-R burn counted against the DVD-R batch).
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))


@pytest.fixture()
def srv(monkeypatch):
    server = importlib.import_module("server")
    state = {"batch": {"id": "DVD-1", "name": "Verbatim AZO DVD-R", "total": 50, "burned_good": 0, "void_discs": 0, "history": []}}
    monkeypatch.setattr(server, "_load_batch", lambda: dict(state["batch"]))
    monkeypatch.setattr(server, "_save_batch", lambda b: state.update(batch=b))
    server.state_for_test = state
    return server


def burn_job(srv, status, logs=(), media="dvd", **meta):
    job = srv.Job(id="j1", kind="burn", title="Burn", cmd=[], cwd="/tmp", status=status,
                  meta={"iso": "disc.iso", "media_type": media, **meta})
    job.logs = list(logs)
    job._spawned = True  # the burn program ran
    return job


def test_finished_burn_is_good(srv):
    srv._record_burn_in_batch(burn_job(srv, "done"))
    b = srv.state_for_test["batch"]
    assert b["burned_good"] == 1 and b["history"][-1]["outcome"] == "good"


def test_failed_burn_after_writing_is_void(srv):
    srv._record_burn_in_batch(burn_job(srv, "failed", ["  1048576/4700000000 ( 0.0%) @2.0x", "ERROR: write failed"]))
    b = srv.state_for_test["batch"]
    assert b["void_discs"] == 1 and b["history"][-1]["outcome"] == "void"


def test_media_rejected_before_writing_is_not_logged(srv):
    logs = ["$ growisofs -Z /dev/sr0=disc.iso", ":-( /dev/sr0: media is not recognized as recordable DVD: 0"]
    srv._record_burn_in_batch(burn_job(srv, "failed", logs))
    b = srv.state_for_test["batch"]
    assert b["void_discs"] == 0 and b["burned_good"] == 0 and b["history"] == []


def test_bdr_burn_does_not_count_against_dvd_batch(srv):
    srv._record_burn_in_batch(burn_job(srv, "done", media="bdr"))
    srv._record_burn_in_batch(burn_job(srv, "failed", ["ERROR: write failed"], media="bdr"))
    b = srv.state_for_test["batch"]
    assert b["burned_good"] == 0 and b["void_discs"] == 0
    assert [(e["outcome"], e["uncounted"], e.get("disc_no")) for e in b["history"]] == [("good", True, None), ("void", True, None)]


def test_bdr_burn_counts_against_bdr_batch(srv):
    srv.state_for_test["batch"]["name"] = "Verbatim BD-R 25 GB"
    srv._record_burn_in_batch(burn_job(srv, "done", media="bdr"))
    assert srv.state_for_test["batch"]["burned_good"] == 1
    srv._record_burn_in_batch(burn_job(srv, "done", media="dvd"))  # a DVD burn is not from this spindle
    assert srv.state_for_test["batch"]["burned_good"] == 1


def test_measured_bdr_preset_makes_a_bdr_batch(srv):
    srv.state_for_test["batch"]["name"] = "My discs"
    srv.state_for_test["batch"]["calibrated_preset"] = "bdr-25gb-htl"
    assert srv._batch_media(srv.state_for_test["batch"]) == "bdr"


def test_burn_without_media_type_still_counts(srv):
    job = burn_job(srv, "done")
    del job.meta["media_type"]
    srv._record_burn_in_batch(job)
    assert srv.state_for_test["batch"]["burned_good"] == 1


def test_dry_run_is_not_logged(srv):
    srv._record_burn_in_batch(burn_job(srv, "done", dummy=True))
    assert srv.state_for_test["batch"]["history"] == []
