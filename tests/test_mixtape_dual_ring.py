"""Mixtape in both rings at once, and the size limit of each ring."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import mixtape  # noqa: E402
import server  # noqa: E402

SECTOR = 2048
MB = 1_000_000


def files(*sizes_mb):
    return [("Audio", f"{i}.mp3", int(mb * MB)) for i, mb in enumerate(sizes_mb)]


def inputs(*sizes_mb):
    return [mixtape.MixtapeInputFile(folder=f, name=n, size_bytes=s) for f, n, s in files(*sizes_mb)]


def test_both_fills_the_outer_ring_up_to_half_or_to_its_limit():
    assert mixtape.place_mixtape_files(files(4, 3, 2, 1), "both") == (["outer", "inner", "inner", "outer"], None)
    assert mixtape.place_mixtape_files(files(4, 3, 2, 1), "both", outer_max_mb=7) == (["outer", "outer", "inner", "inner"], None)
    # One file over half of the total still leaves the outer ring in use.
    assert mixtape.place_mixtape_files(files(9), "both")[0] == ["outer"]


def test_both_tries_largest_first_before_refusing():
    # In list order 2 + 3 go outer and the last 3 no longer fits inner; largest first it is 4 + 2 outer, 3 + 3 inner.
    assert mixtape.place_mixtape_files(files(2, 3, 4, 3), "both", 6, 6) == (["outer", "inner", "outer", "inner"], None)


@pytest.mark.parametrize("zone,limits,text", [
    ("outer", (5, 0), "1.0 MB over"),
    ("inner", (0, 5), "1.0 MB over"),
    ("both", (2, 2), "4 MB together"),
    ("both", (5, 2), "never split"),
])
def test_a_limit_refuses_and_drops_nothing(zone, limits, text):
    rings, problem = mixtape.place_mixtape_files(files(6), zone, *limits)
    assert len(rings) == 1 and text in problem, problem


def test_plan_refuses_over_the_limit():
    with pytest.raises(ValueError, match="over"):
        mixtape.build_iso_filesystem_plan(inputs(3, 3), total_sectors=70000, zone="both", outer_max_mb=2, inner_max_mb=2)


@pytest.mark.parametrize("zone", ["outer", "inner", "both"])
def test_bd_bands_start_and_end_on_clusters(zone):
    plan = mixtape.build_iso_filesystem_plan(inputs(5.001, 3.3, 0.7), total_sectors=12_219_392, zone=zone)
    assert len(plan["bands"]) == (2 if zone == "both" else 1)
    for b in plan["bands"]:
        assert b["lba_start"] % 32 == 0 and (b["lba_end"] + 1) % 32 == 0, b
    assert plan["holo_start_lba"] % 32 == 0 and (plan["holo_end_lba"] + 1) % 32 == 0


def test_splice_both_leaves_the_hologram_untouched_and_the_files_read_back(tmp_path):
    total = 70000
    iso = tmp_path / "disc.iso"
    pattern = b"\xa5" * (SECTOR * 1000)
    with iso.open("wb") as f:
        for _ in range(total // 1000):
            f.write(pattern)
    data = {"a.mp3": os.urandom(5 * MB), "b.mp3": os.urandom(3 * MB + 7), "c.mp3": os.urandom(MB)}
    items = []
    for name, blob in data.items():
        (tmp_path / name).write_bytes(blob)
        items.append(mixtape.MixtapeInputFile(folder="Audio", name=name, source_path=tmp_path / name))
    manifest = mixtape.splice_mixtape_into_iso(iso, items, zone="both", verify=False)

    bands = {b["zone"]: b for b in manifest["bands"]}
    outer, inner = bands["outer"], bands["inner"]
    assert inner["lba_end"] < outer["lba_start"] and inner["r1_mm"] < outer["r0_mm"]
    assert inner["bytes"] + outer["bytes"] == sum(map(len, data.values()))
    with iso.open("rb") as f:
        f.seek((inner["lba_end"] + 1) * SECTOR)
        gap = f.read((outer["lba_start"] - inner["lba_end"] - 1) * SECTOR)
        assert gap and gap.count(0xA5) == len(gap)
        for entry in manifest["files"]:
            lba = entry["start_lba"]
            assert any(b["lba_start"] <= lba and lba + entry["sectors"] - 1 <= b["lba_end"] for b in bands.values())
            f.seek(lba * SECTOR)
            assert f.read(entry["size_bytes"]) == data[entry["name"]]


def test_a_picture_must_clear_both_rings():
    lay = mixtape.compute_mixtape_layout(
        [{"name": n, "folder": f, "size_bytes": s} for f, n, s in files(100, 100)], zone="both",
    )
    inner, outer = sorted(lay["bands"], key=lambda b: b["r0_mm"])

    def conflict(near, far):
        return server._mixtape_ring_conflict(near, far, "both", lay["data_band_mm"], "The picture overlaps", "", bands=lay["bands"])

    assert conflict(inner["r1_mm"] + 1, outer["r0_mm"] - 1) is None
    assert "outer" in conflict(inner["r1_mm"] + 1, outer["r0_mm"] + 1)
    assert "inner" in conflict(inner["r1_mm"] - 1, outer["r0_mm"] - 1)


def test_ring_room_is_what_fits_beside_the_picture():
    lay = mixtape.compute_mixtape_layout([], zone="both")
    room = mixtape.ring_room(lay, 30.0, 45.0)
    for zone, mb in (("outer", room["outer_mb"]), ("inner", room["inner_mb"])):
        band = mixtape.compute_mixtape_layout(
            [{"name": "a.bin", "folder": "Files", "size_bytes": int(mb * MB)}], zone=zone, include_guide=False,
        )["data_band_mm"]
        assert band[0] >= 45.0 - 0.01 if zone == "outer" else band[1] <= 30.0 + 0.01
        assert band[0] == pytest.approx(45.0, abs=0.05) if zone == "outer" else band[1] == pytest.approx(30.0, abs=0.05)


@pytest.mark.parametrize("preset", ["dvd-5-120mm", "bdr-25-120mm", "cd-80"])
def test_client_ring_room_matches_server(preset):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    lay = mixtape.compute_mixtape_layout([], preset=preset)
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    start = js.index("  function mixtapeRingRoom(")
    func = js[start:js.index("\n  }\n", start) + 4]
    reaches = [(25.0, 57.0), (30.0, 45.0), (0.0, 82.0), (40.5, 40.5)]
    script = f"{func}\nconst l={json.dumps(lay)};process.stdout.write(JSON.stringify({json.dumps(reaches)}.map(([a,b])=>mixtapeRingRoom(l,a,b))))"
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == [mixtape.ring_room(lay, a, b) for a, b in reaches]


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    before = server._load_mixtape_staging()
    with TestClient(server.app) as c:
        yield c
    server._save_mixtape_staging(before)


def test_config_saves_the_zone_and_limits(client):
    r = client.post("/api/mixtape/staging/config", data={"zone": "both", "outer_max_mb": "12.5", "inner_max_mb": "0"})
    assert r.status_code == 200, r.text
    got = client.get("/api/mixtape/staging").json()
    assert (got["zone"], got["outer_max_mb"], got["inner_max_mb"]) == ("both", 12.5, 0)
    assert client.post("/api/mixtape/staging/config", data={"outer_max_mb": "-1"}).status_code == 400


def test_cd_refuses_both_rings():
    lay = mixtape.compute_mixtape_layout([{"name": "a.mp3", "folder": "Audio", "size_bytes": 1000}], preset="cd-80", zone="both")
    assert lay["limit_error"] == mixtape.CD_BOTH_RINGS
