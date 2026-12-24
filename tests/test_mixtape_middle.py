"""The Mixtape's middle ring: files from a chosen radius outwards, with picture on both sides. No server route here.

The disc images are 16 MB files in which every sector holds its own number, so a byte in the wrong place shows."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import dvd_video  # noqa: E402
import mixtape  # noqa: E402
import server  # noqa: E402
from disc_id import DISC_ID_SECTORS  # noqa: E402

S = 2048
SECTORS = 8000
MB = 1_000_000
RADII = (24.0, 58.0)
DVD = 2_295_104
BD = 12_219_392


def staged(*sizes_mb):
    return [{"name": f"{i}.mp3", "folder": "Audio", "size_bytes": int(mb * MB)} for i, mb in enumerate(sizes_mb)]


def sized(*sizes_mb):
    return [mixtape.MixtapeInputFile("Audio", f["name"], size_bytes=f["size_bytes"]) for f in staged(*sizes_mb)]


def content(*sizes):
    return {f"song {i}.mp3": hashlib.shake_256(bytes([i])).digest(n) for i, n in enumerate(sizes)}


def inputs(files):
    return [mixtape.MixtapeInputFile("Audio", name, inline_bytes=data) for name, data in files.items()]


def patterned(path: Path, sectors: int = SECTORS) -> bytes:
    data = b"".join(struct.pack("<I", i + 1) * (S // 4) for i in range(sectors))
    path.write_bytes(data)
    return data


def radius(lba, total=DVD):
    return mixtape.lba_to_radius_mm(lba, *RADII, total)


def read_files(image: bytes, joliet: bool = True) -> dict[str, bytes]:
    """{path: content}, read from the volume descriptor on through the extents of the directory records."""
    vd = image[(17 if joliet else 16) * S:][:S]
    out: dict[str, bytes] = {}

    def walk(record: bytes, path: str) -> None:
        at, size = struct.unpack("<I", record[2:6])[0], struct.unpack("<I", record[10:14])[0]
        for sector in range(at, at + size // S):
            data, pos = image[sector * S:(sector + 1) * S], 0
            while pos < S and data[pos]:
                rec = data[pos:pos + data[pos]]
                pos += data[pos]
                ident = rec[33:33 + rec[32]]
                if ident in (b"\0", b"\1"):
                    continue
                name = f"{path}/{ident.decode('utf-16-be' if joliet else 'ascii').removesuffix(';1')}"
                if rec[25] & 2:
                    walk(rec, name)
                else:
                    lba, length = struct.unpack("<I", rec[2:6])[0], struct.unpack("<I", rec[10:14])[0]
                    out[name] = out.get(name, b"") + image[lba * S:lba * S + length]

    walk(vd[156:190], "")
    return out


def changed_sectors(before: bytes, after: bytes) -> set[int]:
    assert len(before) == len(after)
    return {i for i in range(len(before) // S) if before[i * S:(i + 1) * S] != after[i * S:(i + 1) * S]}


def claimed(manifest) -> set[int]:
    out = set(range(manifest["metadata_sectors"]))
    for f in manifest["files"]:
        out |= set(range(f["start_lba"], f["start_lba"] + f["sectors"]))
    return out


# ── Where the ring goes ──


@pytest.mark.parametrize("total,align", [(DVD, 1), (BD, 32)])
@pytest.mark.parametrize("mm", [26.0, 33.3, 41.0, 50.5])
def test_the_ring_starts_at_the_asked_radius_and_grows_outwards(total, align, mm):
    start, end = mixtape.ring_spans(total, 40, {"middle": 1001}, 16, align, mm, RADII)["middle"]
    exact = (mm**2 - RADII[0]**2) / (RADII[1]**2 - RADII[0]**2) * total
    assert abs(start - exact) <= align
    assert start % align == 0 and end - start + 1 == mixtape._align_up(1001, align)


@pytest.mark.parametrize("total,align", [(DVD, 1), (BD, 32)])
def test_without_a_radius_the_ring_is_centred_and_any_size_that_fits_works(total, align):
    last = total // align * align
    for n in (1, 5000, total // 2, last - 64):
        start, end = mixtape.ring_spans(total, 40, {"middle": n}, 0, align, None, RADII)["middle"]
        assert 40 <= start and end < last
        hub, rim = radius(start, total) - radius(64, total), radius(last, total) - radius(end + 1, total)
        assert hub == pytest.approx(rim, abs=0.01)


@pytest.mark.parametrize("total,align,reserve", [(DVD, 1, DISC_ID_SECTORS), (BD, 32, 0)])
@pytest.mark.parametrize("mm,where", [
    (24.0, "file system"), (10, "file system"), (0, "file system"), (-3, "file system"),
    (57.5, "past the usable rim"), (58, "past the usable rim"), (80, "past the usable rim"),
])
def test_overlaps_are_refused_and_the_named_radii_work(total, align, reserve, mm, where):
    need = total // 20
    with pytest.raises(ValueError, match=where) as err:
        mixtape.ring_spans(total, 60, {"middle": need}, reserve, align, mm, RADII)
    text = str(err.value)
    ring = mixtape.middle_ring(total, mixtape._align_up(60, align), (total - reserve) // align * align, need, RADII, None, align)
    lo, hi = ring.range_mm
    assert f"from {lo:.2f} to {hi:.2f} mm" in text and text.count(". ") == 0 and "\u2014" not in text
    for ok in (lo, hi):
        start, end = mixtape.ring_spans(total, 60, {"middle": need}, reserve, align, ok, RADII)["middle"]
        assert start >= 60 and end < total - reserve
    for bad in (lo - 0.02, hi + 0.02):
        with pytest.raises(ValueError):
            mixtape.ring_spans(total, 60, {"middle": need}, reserve, align, bad, RADII)


def test_the_disc_id_sectors_stay_free():
    """The last start that works ends right before them, one sector more is refused."""
    n, last = 5000, DVD - DISC_ID_SECTORS - 5000
    assert mixtape.ring_spans(DVD, 60, {"middle": n}, DISC_ID_SECTORS, 1, radius(last), RADII)["middle"] == (last, last + n - 1)
    with pytest.raises(ValueError, match="usable rim"):
        mixtape.ring_spans(DVD, 60, {"middle": n}, DISC_ID_SECTORS, 1, radius(last + 1), RADII)


def test_files_that_leave_no_choice_say_so():
    with pytest.raises(ValueError, match="leave the start radius empty"):
        mixtape.ring_spans(DVD, 60, {"middle": DVD - 60}, 0, 1, 40.0, RADII)
    assert mixtape.ring_spans(DVD, 60, {"middle": DVD - 60}, 0, 1, None, RADII)["middle"] == (60, DVD - 1)


# ── The shown layout ──


@pytest.mark.parametrize("preset,align", [("dvd-5-120mm", 1), ("bdr-25-htl", 32)])
def test_layout_shows_the_ring_and_both_free_bands(preset, align):
    lay = mixtape.compute_mixtape_layout(staged(100, 50), preset=preset, zone="middle", middle_mm=35)
    assert lay["fits"] and lay["limit_error"] is None and lay["middle_mm"] == 35
    (band,) = lay["bands"]
    assert band["zone"] == "middle" and band["r0_mm"] == pytest.approx(35, abs=0.011) and band["r0_mm"] < band["r1_mm"]
    assert band["lba_start"] % align == 0 and (band["lba_end"] + 1) % align == 0
    assert lay["data_band_mm"] == [band["r0_mm"], band["r1_mm"]]
    hub, rim = lay["free_bands"]
    assert hub["lba_start"] >= lay["metadata_sectors"] and hub["lba_end"] == band["lba_start"] - 1
    assert rim["lba_start"] == band["lba_end"] + 1 and rim["lba_end"] == lay["total_sectors"] - lay["disc_id_sectors"] - 1
    assert (hub["end_mm"], rim["start_mm"]) == (band["r0_mm"], band["r1_mm"])
    # The widest one is the rim side here, and the hub side for a ring near the rim.
    assert lay["holo_lba_range"] == [rim["lba_start"], rim["lba_end"]]
    assert lay["holo_band_mm"] == [rim["start_mm"], rim["end_mm"]]
    far = mixtape.compute_mixtape_layout(staged(100, 50), preset=preset, zone="middle", middle_mm=52)
    assert far["holo_band_mm"] == [far["free_bands"][0]["start_mm"], far["free_bands"][0]["end_mm"]]


def test_layout_refuses_a_radius_without_raising():
    lay = mixtape.compute_mixtape_layout(staged(500), zone="middle", middle_mm=57)
    lo, hi = lay["middle_range_mm"]
    assert f"from {lo:.2f} to {hi:.2f} mm" in lay["limit_error"] and lay["fits"]
    for mm in (lo, hi):
        assert mixtape.compute_mixtape_layout(staged(500), zone="middle", middle_mm=mm)["limit_error"] is None


@pytest.mark.parametrize("preset,total,align", [("dvd-5-120mm", DVD, 1), ("bdr-25-htl", BD, 32)])
def test_a_radius_the_layout_accepts_also_works_on_the_disc(preset, total, align):
    lay = mixtape.compute_mixtape_layout(staged(300, 200), preset=preset, zone="middle", iso_total_sectors=total)
    more = sized(300, 200) + [mixtape.MixtapeInputFile("Audio", "playlist.m3u", size_bytes=9000, generated=True)]
    for mm in (*lay["middle_range_mm"], lay["middle_mm"], None):
        plan = mixtape.build_iso_filesystem_plan(
            more, total, zone="middle", middle_mm=mm, radii=(lay["r_inner_mm"], lay["r_outer_mm"]),
            cluster_align=align, reserve_tail_sectors=lay["disc_id_sectors"])
        (band,) = plan["bands"]
        assert plan["meta_sectors"] <= band["lba_start"] and band["lba_end"] < total - lay["disc_id_sectors"]


def test_too_many_files_say_that_and_not_that_the_radius_is_wrong():
    lay = mixtape.compute_mixtape_layout(staged(6000), zone="middle", middle_mm=40)
    assert not lay["fits"] and lay["limit_error"] is None and lay["middle_range_mm"] is None
    with pytest.raises(ValueError, match="exceed disc capacity"):
        mixtape.build_iso_filesystem_plan(sized(6000), DVD, zone="middle", middle_mm=40, radii=RADII)


def test_no_files_yet_still_gives_a_range():
    lay = mixtape.compute_mixtape_layout([], zone="middle", include_guide=False)
    assert lay["bands"] == [] and lay["middle_range_mm"][0] < lay["middle_mm"] < lay["middle_range_mm"][1]


@pytest.mark.parametrize("value,want", [(None, None), ("", None), ("x", None), (float("nan"), None), ("40.5", 40.5), (0, 0.0)])
def test_normalize_middle_mm(value, want):
    assert mixtape.normalize_middle_mm(value) == want


# ── The other zones stay as they were ──

# compute_mixtape_layout(staged(300, 200, 100.5), preset, zone) before the middle ring existed (commit 5c10d57):
# data_lba_range, holo_lba_range, data_band_mm, holo_band_mm, [(zone, lba_start, lba_end)]
BEFORE = json.loads("""{
  "dvd-5-120mm/outer": [[2001871, 2295087], [30, 2001870], [54.84, 58.0], [24.0, 54.84], [["outer", 2001871, 2295087]]],
  "dvd-5-120mm/inner": [[30, 293246], [293247, 2295087], [24.0, 30.53], [30.53, 58.0], [["inner", 30, 293246]]],
  "dvd-5-120mm/both": [[2148601, 2295087], [146760, 2148600], [56.44, 58.0], [27.46, 56.44], [["outer", 2148601, 2295087], ["inner", 30, 146759]]],
  "bdr-25-htl/outer": [[11926144, 12219391], [32, 11926143], [57.42, 58.0], [24.0, 57.42], [["outer", 11926144, 12219391]]],
  "bdr-25-htl/inner": [[32, 293279], [293280, 12219391], [24.0, 25.36], [25.36, 58.0], [["inner", 32, 293279]]],
  "bdr-25-htl/both": [[12072896, 12219391], [146784, 12072895], [57.71, 58.0], [24.69, 57.71], [["outer", 12072896, 12219391], ["inner", 32, 146783]]]
}""")


@pytest.mark.parametrize("key", sorted(BEFORE))
def test_other_zones_are_unchanged(key):
    preset, zone = key.split("/")
    lay = mixtape.compute_mixtape_layout(staged(300, 200, 100.5), preset=preset, zone=zone, middle_mm=40)
    got = [lay[k] for k in ("data_lba_range", "holo_lba_range", "data_band_mm", "holo_band_mm")]
    assert [*got, [[b["zone"], b["lba_start"], b["lba_end"]] for b in lay["bands"]]] == BEFORE[key]
    (free,) = lay["free_bands"]
    assert [free["lba_start"], free["lba_end"]] == lay["holo_lba_range"]
    assert [free["start_mm"], free["end_mm"]] == lay["holo_band_mm"]
    assert "middle_mm" not in lay and "middle_range_mm" not in lay


# ── On a disc image ──


def bd_preset(folder: Path) -> Path:
    """A Blu-ray preset as small as the test image, so that image is a full one."""
    (folder / "small-bd.json").write_text(json.dumps(
        {"mediaType": "bdr", "innerRadiusMm": 24.0, "outerRadiusMm": 58.0, "totalSectors": SECTORS}))
    return folder


@pytest.mark.parametrize("preset,align", [("dvd-5-120mm", 1), ("small-bd", 32)])
def test_splice_changes_only_the_files_and_the_file_system(tmp_path, preset, align):
    iso, files = tmp_path / "disc.iso", content(700_001, 5, 0, 300_000)
    before = patterned(iso)
    manifest = mixtape.splice_mixtape_into_iso(
        iso, inputs(files), zone="middle", middle_mm=41, preset=preset, presets_dir=bd_preset(tmp_path), verify=False)
    after = iso.read_bytes()

    assert changed_sectors(before, after) <= claimed(manifest)
    (band,) = manifest["bands"]
    assert band["lba_start"] % align == 0
    exact = mixtape.radius_mm_to_lba(41, *RADII, SECTORS)
    assert abs(band["lba_start"] - exact) <= align
    hub, rim = manifest["free_bands"]
    assert hub["lba_start"] == mixtape._align_up(manifest["metadata_sectors"], align) and hub["lba_end"] + 1 == band["lba_start"]
    assert rim["lba_start"] == band["lba_end"] + 1
    for b in (hub, rim):
        assert after[b["lba_start"] * S:(b["lba_end"] + 1) * S] == before[b["lba_start"] * S:(b["lba_end"] + 1) * S]
        assert b["start_mm"] < b["end_mm"]
    assert manifest["holo_lba_range"] in ([hub["lba_start"], hub["lba_end"]], [rim["lba_start"], rim["lba_end"]])
    assert (manifest["zone"], manifest["middle_mm"]) == ("middle", 41)

    for joliet in (True, False):
        got = sorted(hashlib.sha256(d).hexdigest() for d in read_files(after, joliet).values())
        assert got == sorted(hashlib.sha256(d).hexdigest() for d in files.values())
    assert read_files(after) == {f"/Audio/{n}": d for n, d in files.items()}


@pytest.mark.skipif(not shutil.which("xorriso"), reason="xorriso not installed")
def test_xorriso_reads_the_files_back(tmp_path):
    iso, files = tmp_path / "disc.iso", content(700_001, 300_000)
    patterned(iso)
    mixtape.splice_mixtape_into_iso(iso, inputs(files), zone="middle", middle_mm=41, verify=False)
    out = tmp_path / "out"
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", "/", str(out)], capture_output=True, timeout=60, check=True)
    assert {p.name: p.read_bytes() for p in (out / "Audio").iterdir()} == files


def test_a_refused_radius_leaves_the_image_alone(tmp_path):
    iso = tmp_path / "disc.iso"
    before = patterned(iso)
    with pytest.raises(ValueError, match="pick a start radius from"):
        mixtape.splice_mixtape_into_iso(iso, inputs(content(700_000)), zone="middle", middle_mm=57.9, verify=False)
    assert iso.read_bytes() == before


def test_a_compact_blu_ray_image_is_refused(tmp_path):
    iso = tmp_path / "disc.iso"
    before = patterned(iso, 4000)
    with pytest.raises(ValueError, match="smaller than a full disc"):
        mixtape.splice_mixtape_into_iso(iso, inputs(content(1000)), zone="middle", preset="bdr-25-htl", verify=False)
    assert iso.read_bytes() == before


@pytest.mark.parametrize("first,second", [
    ({"zone": "middle", "middle_mm": 35}, {"zone": "middle", "middle_mm": 48}),
    ({"zone": "middle", "middle_mm": 35}, {"zone": "outer"}),
    ({"zone": "outer"}, {"zone": "middle"}),
])
def test_replacing_a_ring_clears_the_old_one(tmp_path, first, second):
    iso, old, new = tmp_path / "disc.iso", content(700_001, 300_000), content(5, 6, 400_000)
    before = patterned(iso)
    one = mixtape.splice_mixtape_into_iso(iso, inputs(old), verify=False, **first)
    one = json.loads(json.dumps(one))
    for key in ("free_bands", "middle_mm"):  # a manifest from before the middle ring has neither
        if first["zone"] != "middle":
            one.pop(key, None)
    two = mixtape.splice_mixtape_into_iso(iso, inputs(new), verify=False, previous=one, **second)
    after = iso.read_bytes()
    assert read_files(after) == {f"/Audio/{n}": d for n, d in new.items()}
    left = claimed(one) - claimed(two)
    assert left and not any(after[i * S:(i + 1) * S].strip(b"\0") for i in left)
    assert changed_sectors(before, after) <= claimed(one) | claimed(two)


def test_the_manifest_radius_gives_the_same_ring_again(tmp_path):
    iso = tmp_path / "disc.iso"
    patterned(iso)
    one = mixtape.splice_mixtape_into_iso(iso, inputs(content(700_001)), zone="middle", verify=False)
    two = mixtape.splice_mixtape_into_iso(
        iso, inputs(content(700_001)), zone="middle", middle_mm=one["middle_mm"], verify=False, previous=one)
    assert one["bands"] == two["bands"]


# ── Where a middle ring is not possible ──


def test_dvd_player_mode_refuses_it(tmp_path):
    iso = tmp_path / "disc.iso"
    before = patterned(iso)
    with pytest.raises(dvd_video.DvdVideoError, match="cannot use a middle ring"):
        dvd_video.splice_dvd_mixtape_into_iso(iso, [], [], zone="middle", middle_mm=40, verify=False)
    assert iso.read_bytes() == before
    lay = mixtape.compute_mixtape_layout(
        staged(5), zone="middle", dvd={"bytes": 50 * MB, "meta_sectors": 400, "tail_sectors": dvd_video.TAIL_RESERVE})
    assert lay["limit_error"] == mixtape.DVD_PLAYER_MIDDLE_RING


def test_a_cd_refuses_it():
    assert mixtape.compute_mixtape_layout(staged(5), preset="cd-80", zone="middle")["limit_error"] == mixtape.CD_MIDDLE_RING


def test_the_server_can_count_free_room_with_the_new_zone():
    """The staging takes any zone that mixtape.py knows, so this must not trip over the missing middle_max_mb."""
    before = server._load_mixtape_staging()
    try:
        server._save_mixtape_staging({**before, "zone": "middle", "dvd_player": False})
        assert server._mixtape_free_bytes("dvd-5-120mm") > 1e9
        layout = server._mixtape_staging_payload()["layout"]
        assert layout["zone"] == "middle" and layout["limit_error"] is None
    finally:
        server._save_mixtape_staging(before)
