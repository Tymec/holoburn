"""A data disc file over one extent is written as several, and macOS shows only the last: the owner is told. The extent
limit is made tiny here, so no large file is ever made. No drive, disc or network."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mixtape  # noqa: E402
import server  # noqa: E402

LIMIT = 4096
FILES = [
    {"name": "big.bin", "folder": "Extras", "size_bytes": LIMIT + 1},
    {"name": "edge.bin", "folder": "Extras", "size_bytes": LIMIT},
]


@pytest.fixture(autouse=True)
def tiny_extents(monkeypatch):
    monkeypatch.setattr(mixtape, "MAX_SINGLE_EXTENT_BYTES", LIMIT)


def test_only_a_file_over_one_extent_is_named():
    text = mixtape.large_file_warning(FILES)
    assert "macOS will only read part" in text and "Windows reads it fully" in text
    assert "'big.bin'" in text and "edge.bin" not in text
    assert mixtape.large_file_warning(FILES[1:]) == ""


def test_the_layout_warns_but_not_for_a_dvd_player_disc():
    assert "big.bin" in mixtape.compute_mixtape_layout(FILES)["large_file_warning"]
    assert "large_file_warning" not in mixtape.compute_mixtape_layout(FILES[1:])
    dvd = {"bytes": 1_000_000, "meta_sectors": 400, "tail_sectors": 512}
    assert "large_file_warning" not in mixtape.compute_mixtape_layout(FILES, dvd=dvd)


def test_the_build_log_and_a_finished_iso_warn(tmp_path):
    iso = tmp_path / "disc.iso"
    with iso.open("wb") as f:
        f.truncate(4096 * 2048)
    data = b"x" * (LIMIT + 1)
    log: list[str] = []
    manifest = mixtape.splice_mixtape_into_iso(
        iso, [mixtape.MixtapeInputFile(folder="Extras", name="big.bin", inline_bytes=data, size_bytes=len(data))],
        "BIG", "outer", verify=False, log=log.append,
    )
    assert any(line.startswith("[warning] macOS") and "big.bin" in line for line in log)
    (tmp_path / "mixtape.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert "big.bin" in server._output_large_file_warning(tmp_path)
    # A DVD-Video disc has a UDF file system too, which macOS reads.
    (tmp_path / "mixtape.json").write_text(json.dumps({**manifest, "dvd_video": {"files": 1}}), encoding="utf-8")
    assert server._output_large_file_warning(tmp_path) == ""
