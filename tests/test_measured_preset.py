"""The batch's measured disc preset is what gets built, unless somebody says otherwise.

A test disc built with the generic DVD preset came out with only its rim visible: every radius was off by a
different angle. Agents and scripts now need off_calibration:true to leave the measured preset.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

MEASURED = "verbatim-dvd-r-azo-43533"


@pytest.fixture()
def srv(monkeypatch):
    server = importlib.import_module("server")
    batch = {"calibrated": True, "calibrated_preset": MEASURED}
    monkeypatch.setattr(server, "_load_batch", lambda: batch)
    monkeypatch.setattr(server, "_load_settings", lambda: {"default_preset": "dvd-5-120mm"})
    server.batch_for_test = batch
    return server


def as_key(srv, fn):
    """Run fn the way a request with an assistant or script key runs."""
    token = srv.current_actor.set(object())
    try:
        return fn()
    finally:
        srv.current_actor.reset(token)


def test_nothing_asked_builds_the_measured_preset(srv):
    assert srv.work_preset() == MEASURED
    assert as_key(srv, lambda: srv._build_preset("", False)) == MEASURED


def test_uncalibrated_batch_uses_the_settings_default(srv):
    srv.batch_for_test["calibrated"] = False
    assert srv.work_preset() == "dvd-5-120mm"
    assert srv.preset_mismatch("dvd-5-120mm") == ""


def test_key_cannot_quietly_leave_the_measured_preset(srv):
    with pytest.raises(HTTPException) as err:
        as_key(srv, lambda: srv._build_preset("dvd-5-120mm", False))
    assert err.value.status_code == 409
    assert MEASURED in err.value.detail and "off_calibration" in err.value.detail


def test_override_and_web_ui_may_choose_another_preset(srv):
    assert as_key(srv, lambda: srv._build_preset("dvd-5-120mm", True)) == "dvd-5-120mm"
    assert srv._build_preset("dvd-5-120mm", False) == "dvd-5-120mm"  # the person picked it in the UI


def test_other_kind_of_disc_is_not_a_mismatch(srv):
    assert srv.preset_mismatch("bdr-25-htl") == ""
    assert "scrambled" in srv.preset_mismatch("dvd-5-120mm")
