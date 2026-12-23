"""The playing-time readout of the Mixtape panel: hours of MP3 and video for a number of bytes, and the
capacity table by hologram reach."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import mixtape  # noqa: E402


def test_playtime_estimates():
    pt = mixtape.playtime_estimates(720_000_000)
    assert pt["mp3_128_hours"] == 12.5
    assert pt["mp3_320_hours"] == 5.0
    assert pt["video_2mbps_hours"] == 0.8
    assert pt["video_4mbps_hours"] == 0.4
    assert mixtape.playtime_estimates(-5)["mp3_128_hours"] == 0


def test_capacity_by_reach_shrinks_with_reach():
    rows = mixtape.capacity_by_reach("dvd-5-120mm")
    assert [r["reach_mm"] for r in rows] == [50.0, 52.0, 54.0, 55.0, 56.0, 57.0]
    sizes = [r["data_bytes"] for r in rows]
    assert sizes == sorted(sizes, reverse=True)
    # a hologram that reaches 50 mm leaves well over 1 GB, one that reaches 57 mm leaves under 300 MB
    assert sizes[0] > 1_000_000_000
    assert sizes[-1] < 300_000_000


def test_layout_carries_playtime_and_table():
    lay = mixtape.compute_mixtape_layout([{"name": "a.mp3", "size_bytes": 5_000_000, "folder": "Audio"}])
    assert lay["playtime"]["mp3_128_hours"] > 0
    assert len(lay["capacity_by_reach"]) == 6


def test_layout_says_how_much_still_fits():
    one = [{"name": "a.mp3", "size_bytes": 5_000_000, "folder": "Audio"}]
    lay = mixtape.compute_mixtape_layout(one)
    more = mixtape.compute_mixtape_layout(one + [{"name": "b.mp3", "size_bytes": 500_000_000, "folder": "Audio"}])
    assert lay["free_playtime"]["mp3_128_hours"] > more["free_playtime"]["mp3_128_hours"] > 0
