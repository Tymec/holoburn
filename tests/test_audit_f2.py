"""Audit 2026-12-23, package F2: calibration and disc presets. No drive, disc or GPU."""
from __future__ import annotations

import json

import pytest

from app import bluray, iso_cleanup, mixtape
from app.dvd_geometry import BUILTIN_DVD_GEOMETRY, dvd_geometry

BUILTIN_ID = "verbatim-dvd-r-azo-43523"
OTHER = {"totalSectors": 2000000, "innerRadiusMm": 30.0, "outerRadiusMm": 50.0}


def write(folder, name, doc):
    (folder / f"{name}.json").write_text(json.dumps(doc))


def test_an_uploaded_files_inner_id_never_replaces_a_builtin(tmp_path):
    write(tmp_path, "mine", {"dvdPresets": [{"id": BUILTIN_ID, **OTHER}, {"id": "own-id", **OTHER}]})
    assert dvd_geometry(BUILTIN_ID, tmp_path) == BUILTIN_DVD_GEOMETRY[BUILTIN_ID]
    assert dvd_geometry(f"file:mine:{BUILTIN_ID}", tmp_path)["innerRadiusMm"] == 30.0
    assert dvd_geometry("own-id", tmp_path)["innerRadiusMm"] == 30.0


def test_a_files_name_beats_another_files_inner_id(tmp_path):
    write(tmp_path, "a-first", {"dvdPresets": [{"id": "z-named", **OTHER}]})
    write(tmp_path, "z-named", {"dvdPresets": [{"id": "x", **OTHER, "innerRadiusMm": 25.0}]})
    assert dvd_geometry("z-named", tmp_path)["innerRadiusMm"] == 25.0


def test_a_file_named_like_a_builtin_still_overrides_it(tmp_path):  # owner decision: unchanged
    write(tmp_path, BUILTIN_ID, {"preset": {"id": "x", **OTHER}})
    assert dvd_geometry(BUILTIN_ID, tmp_path)["innerRadiusMm"] == 30.0


def test_a_deleted_file_preset_does_not_fall_back_to_another(tmp_path):
    write(tmp_path, "mine", {"dvdPresets": [{"id": BUILTIN_ID, **OTHER}, {"id": "own-id", **OTHER}]})
    for pid in (f"file:gone:{BUILTIN_ID}", "file:gone:own-id"):
        with pytest.raises(ValueError):
            dvd_geometry(pid, tmp_path)
        assert not iso_cleanup._preset_available(pid, tmp_path)
    assert iso_cleanup._preset_available("file:mine:own-id", tmp_path)
    with pytest.raises(ValueError):
        bluray.load_bdr_preset_geometry("file:gone:bd-r-mine", tmp_path)
    assert mixtape._loaded_geometry("file:gone:bd-r-mine", tmp_path) is None
