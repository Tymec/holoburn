"""Audit 05-5: measured presets are one per spindle, and the name says which batch each belongs to."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bdr_calibration as bc  # noqa: E402
import preset_files  # noqa: E402
import server  # noqa: E402

SUMMARY = {"fit": {"r0_mm": 24.0, "pitch_um": 0.32, "measured_span_mm": [39, 57]}}


def test_a_bd_preset_name_says_its_batch(monkeypatch):
    monkeypatch.setattr(bc, "_geometry", lambda fit: (24.0, 0.32))
    monkeypatch.setattr(bc, "total_sectors", lambda s: 12_000_000)
    monkeypatch.setattr(bc, "quality_note", lambda s: "")
    assert bc.to_preset(SUMMARY, mid="CMCMAG/BA5", batch="ONYX-5")["name"] == "Measured BD-R CMCMAG/BA5 (ONYX-5)"


def test_the_shown_name_says_the_batch_and_the_number():
    name = server._preset_shown_name
    assert name("", "calibrated-dvdr", "calibrated-dvdr", "ONYX-5") == "calibrated-dvdr (ONYX-5)"
    assert name("My DVD-R", "my-dvd-r", "my-dvd-r-2", "ONYX-5") == "My DVD-R (ONYX-5, 2)"
    assert len(name("x" * 200, "x", "x", "ONYX-5")) == 80


def test_a_dvd_export_is_listed_under_its_batch(tmp_path):
    path = tmp_path / "calibrated-dvdr.json"
    preset = {"id": "discprobe-dvd-r", "displayName": "DVD-R", "innerRadiusMm": 24.0, "outerRadiusMm": 58.0,
              "trackPitchUm": 0.74, "totalSectors": 2_295_104}
    path.write_text(json.dumps({"preset": preset, "fit": {}, "source": {}}))
    server._name_dvd_preset(SimpleNamespace(meta={"preset_file": str(path), "preset_name": "calibrated-dvdr (ONYX-5)"}))
    doc = json.loads(path.read_text())
    assert doc["name"] == "calibrated-dvdr (ONYX-5)" and doc["preset"] == preset
    scan = preset_files.scan_document(doc, path.stem, path.name)
    assert [(p["id"], p["name"]) for p in scan["listed"]] == [("calibrated-dvdr", "calibrated-dvdr (ONYX-5)")]
