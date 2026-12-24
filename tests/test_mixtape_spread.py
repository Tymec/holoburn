"""Hidden Mixtape files: thin whole-file rings with the picture between them (docs/specs/hidden-mixtape.md). No server.

The disc images are 16 MB files in which every sector holds its own number, so a byte in the wrong place shows."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

import dvd_video  # noqa: E402
import mixtape  # noqa: E402
from test_mixtape_middle import (  # noqa: E402
    BD, DVD, MB, RADII, SECTORS, S, bd_preset, changed_sectors, claimed, inputs, patterned, read_files, sized, staged,
)

DISCS = [(DVD, 1), (BD, 32)]
GROW = ["outer", "inner", "middle"]
ZONES = ["outer", "inner", "middle", "both"]


def radius(lba, total):
    return mixtape.lba_to_radius_mm(lba, *RADII, total)


def songs(count, low, high):
    """Sector counts that vary, the same ones every time."""
    return [low + (i * 7919) % (high - low + 1) for i in range(count)]


def spread(sizes, share=0.25, grow="outer", total=DVD, align=1, start=None, end=None):
    first = 64 if grow != "middle" else mixtape.radius_mm_to_lba(38, *RADII, total) // align * align
    return mixtape.spread_spans(sizes, share, start or first, end or total // align * align, grow, RADII, total, align)


def pieces_of(result, sizes, align=1):
    """[first LBA, end) of every run of files that touch, in disc order."""
    runs = []
    for at, n in sorted((a, mixtape._align_up(n, align)) for a, n in zip(result.starts, sizes) if n):
        if runs and runs[-1][1] == at:
            runs[-1][1] = at + n
        else:
            runs.append([at, at + n])
    return runs


def many(count=30):
    """File contents for an image: count files of up to 20 KB, one of them empty."""
    return {f"song {i:02}.mp3": hashlib.shake_256(bytes([i])).digest(0 if i == 4 else 1 + (i * 7919) % 20_000) for i in range(count)}


# ── spread_spans ──


@pytest.mark.parametrize("grow", GROW)
@pytest.mark.parametrize("total,align", DISCS)
@pytest.mark.parametrize("share", [0.10, 0.25, 0.50])
def test_files_keep_their_order_and_never_overlap(grow, total, align, share):
    sizes = songs(200, 1, 700)
    got = spread(sizes, share, grow, total, align)
    assert got.problem is None and len(got.starts) == len(sizes)
    end = got.area[0]
    for at, n in zip(got.starts, sizes):
        assert at % align == 0 and at >= end
        end = at + mixtape._align_up(n, align)
    assert end <= got.area[1] + 1
    assert got.area[0] % align == 0 and (got.area[1] + 1) % align == 0
    assert got == spread(sizes, share, grow, total, align)


@pytest.mark.parametrize("grow", GROW)
def test_the_area_starts_where_it_should_and_grows_the_right_way(grow):
    small, big = spread(songs(20, 50, 90), grow=grow), spread(songs(200, 50, 90), grow=grow)
    if grow == "outer":
        assert small.area[1] == big.area[1] == DVD - 1 and big.area[0] < small.area[0]
    else:
        assert small.area[0] == big.area[0] and big.area[1] > small.area[1]


@pytest.mark.parametrize("grow", GROW)
@pytest.mark.parametrize("total,align", DISCS)
@pytest.mark.parametrize("share", [0.10, 0.25, 0.50])
def test_the_share_is_right_outside_the_soft_edge(grow, total, align, share):
    # Most of the disc: at a share of 10 % a narrower area holds under 100 pieces, and then one at its border is over 1 %.
    sizes = [32] * (int(total * share * 0.7) // 32)
    start = mixtape.radius_mm_to_lba(26, *RADII, total) // align * align
    got = spread(sizes, share, grow, total, align, start=start)
    assert got.soft_edge_mm == mixtape.SOFT_EDGE_MM
    r0, r1 = radius(got.area[0], total), radius(got.area[1] + 1, total)
    assert r1 - r0 >= mixtape.SOFT_EDGE_FROM_MM
    near = r0 + (got.soft_edge_mm if grow != "inner" else 0)
    far = r1 - (got.soft_edge_mm if grow != "outer" else 0)
    a, b = (mixtape.radius_mm_to_lba(r, *RADII, total) for r in (near, far))
    held = sum(max(0, min(b, at + 32) - max(a, at)) for at in got.starts)
    assert held / (b - a) == pytest.approx(share, rel=0.01)

    # In the soft edge the share falls all the way: 3/4 of it on average in the first half, 1/4 in the second.
    for k, want in enumerate((0.75, 0.25)):
        a, b = sorted(mixtape.radius_mm_to_lba(near - k - j if grow == "outer" else far + k + j, *RADII, total) for j in (0, 1))
        held = sum(max(0, min(b, at + 32) - max(a, at)) for at in got.starts)
        assert held / (b - a) == pytest.approx(share * want, abs=0.024)  # two pieces of 12 µm in 1 mm


@pytest.mark.parametrize("grow", GROW)
@pytest.mark.parametrize("total,align", DISCS)
def test_a_narrow_area_has_no_soft_edge_and_the_exact_share(grow, total, align):
    sizes = [32] * (int(total * 0.25 * 0.05) // 32)
    got = spread(sizes, 0.25, grow, total, align)
    assert got.soft_edge_mm == 0
    assert sum(sizes) / (got.area[1] - got.area[0] + 1) == pytest.approx(0.25, rel=0.001)


def test_the_soft_edge_gets_narrower_when_there_is_no_room_for_it():
    """What fits without a soft edge also fits with one: the area never needs more room than files / share."""
    room = DVD - 64
    for used in (0.80, 0.94, 0.97, 0.999, 1.0):
        for grow in ("outer", "inner"):
            got = spread([int(room * used * 0.25) // 100] * 100, grow=grow)
            assert got.problem is None and got.area[0] >= 64 and got.area[1] < DVD
    assert got.soft_edge_mm < mixtape.SOFT_EDGE_MM


@pytest.mark.parametrize("total,align", DISCS)
def test_small_neighbours_share_a_piece_and_large_files_do_not(total, align):
    sizes = [align] * 5000
    got = spread(sizes, total=total, align=align)
    runs = pieces_of(got, sizes, align)
    widths = [(radius(b, total) - radius(a, total)) * 1000 for a, b in runs]
    assert len(runs) < 2500 and max(widths) <= mixtape.PIECE_UM * 1.01
    big = [mixtape._align_up(int(40 / 1000 * 2 * total / (RADII[1]**2 - RADII[0]**2) * 57), align)] * 20
    assert len(pieces_of(spread(big, total=total, align=align), big, align)) == 20


def test_the_step_between_rings_is_not_fixed():
    starts = spread([3000] * 50).starts
    steps = {b - a for a, b in zip(starts, starts[1:])}
    assert len(steps) > 2 and max(steps) - min(steps) > 3000


def test_empty_files_and_no_files():
    assert spread([]).starts == []
    got = spread([0, 0])
    assert got.starts == [64, 64] and got.area == (64, 63)
    with_empty, without = spread([500, 0, 700]), spread([500, 700])
    assert [with_empty.starts[0], with_empty.starts[2]] == without.starts


def test_the_reason_names_a_share_that_works():
    sizes = [DVD // 30] * 10
    got = spread(sizes, 0.25)
    assert got.starts == [] and got.problem == (
        "The files do not fit at a share of 25 %, so raise the share to at least 34 % or use fewer files.")
    assert spread(sizes, 0.33).problem and spread(sizes, 0.34).problem is None
    assert "even at the highest share of 50 %, so use fewer files" in spread([DVD * 6 // 10]).problem


@pytest.mark.parametrize("share", [0.0, 0.09, 0.51, 25, -1])
def test_a_share_outside_the_limits_is_refused(share):
    with pytest.raises(ValueError, match="from 10 to 50 %"):
        spread([10], share)


@pytest.mark.parametrize("value,want", [(None, 0.25), ("", 0.25), ("x", 0.25), (float("nan"), 0.25), ("0.4", 0.4), (0, 0.0)])
def test_normalize_share(value, want):
    assert mixtape.normalize_share(value) == want


# ── Layout and plan ──


def plan_for(files, lay, total, zone, align, **more):
    return mixtape.build_iso_filesystem_plan(
        files, total, zone=zone, radii=RADII, cluster_align=align, reserve_tail_sectors=lay["disc_id_sectors"], hidden=True, **more)


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("preset,total,align", [("dvd-5-120mm", DVD, 1), ("bdr-25-htl", BD, 32)])
def test_layout_and_plan_agree(zone, preset, total, align):
    sizes = [3 + (i * 37 % 90) / 10 for i in range(30)]
    lay = mixtape.compute_mixtape_layout(staged(*sizes), preset=preset, zone=zone, iso_total_sectors=total, hidden=True, share=0.3)
    assert lay["fits"] and lay["limit_error"] is None
    # The layout does not know the playlist or the real size of the guide: that must not move anything.
    own = [mixtape.MixtapeInputFile("Audio", "playlist.m3u", size_bytes=700, generated=True),
           mixtape.MixtapeInputFile("Extras", "HOLOGRAM-GUIDE.txt", size_bytes=9000, generated=True)]
    for extra in (own, own[1:], []):
        plan = plan_for(sized(*sizes) + extra, lay, total, zone, align, share=0.3)
        assert plan["hidden_area"] == lay["hidden_area"] and plan["average_share"] == lay["average_share"]
        assert [(b["zone"], b["lba_start"], b["lba_end"]) for b in plan["bands"]] == [
            (b["zone"], b["lba_start"], b["lba_end"]) for b in lay["bands"]]
        assert [[b["lba_start"], b["lba_end"]] for b in plan["free_bands"]] == [[b["lba_start"], b["lba_end"]] for b in lay["free_bands"]]
        areas = [(b["lba_start"], b["lba_end"]) for b in plan["bands"]]
        end = plan["meta_sectors"]
        for at, n in sorted((pf.extents[0][0], mixtape._align_up(mixtape._sectors_for_bytes(pf.size), align)) for pf in plan["placed_files"]):
            assert at >= end and at % align == 0 and any(a <= at and at + n - 1 <= b for a, b in areas)
            end = at + n
        starts = [pf.extents[0][0] for pf in plan["placed_files"][:30]]
        assert starts == [pf.extents[0][0] for pf in plan_for(sized(*sizes), lay, total, zone, align, share=0.3)["placed_files"]]


def test_layout_says_what_the_user_gets():
    lay = mixtape.compute_mixtape_layout(staged(*[1] * 21, *[9] * 9), hidden=True)
    (area,) = lay["hidden_area"]
    assert (lay["hidden"], lay["share"], lay["hidden_files"], lay["wide_files"]) == (True, 0.25, 30, 9)
    assert area["zone"] == "outer" and area["start_mm"] < area["end_mm"] <= 58
    assert lay["average_share"] == area["share"] == pytest.approx(0.25, abs=0.001)
    assert lay["widest_um"] == pytest.approx(9 * MB / S / (DVD / (58**2 - 24**2)) / 2 / 57.5 * 1000, rel=0.02)
    assert len(lay["wide_file_names"]) == 9
    assert lay["summary"] == (
        f"Files spread over {area['start_mm']:.1f} to {area['end_mm']:.1f} mm. The picture is about 25 % dimmer there. "
        "9 of 30 files may show as thin rings.")
    # The free bands are the space without any file.
    (free,) = lay["free_bands"]
    assert free["lba_end"] == area["lba_start"] - 1 and lay["holo_lba_range"] == [free["lba_start"], free["lba_end"]]


def test_the_summary_with_one_wide_file_no_wide_file_and_two_areas():
    text = lambda *mb, **o: mixtape.compute_mixtape_layout(staged(*mb), hidden=True, **o)["summary"]  # noqa: E731
    assert text(50).endswith("The file may show as a thin ring.")
    assert text(1, 1).endswith("% dimmer there.")
    assert text(5, 5, zone="both").count(" mm") == 2 and " and " in text(5, 5, zone="both")
    assert mixtape.compute_mixtape_layout([], hidden=True, include_guide=False)["hidden_area"] == []


def test_a_wide_middle_area_has_a_lower_average_share_and_picture_on_both_sides():
    lay = mixtape.compute_mixtape_layout(staged(*[5] * 60), zone="middle", hidden=True)
    assert lay["soft_edge_mm"] == 2 and 0.1 < lay["average_share"] < 0.24
    hub, rim = lay["free_bands"]
    assert hub["end_mm"] - hub["start_mm"] == pytest.approx(rim["end_mm"] - rim["start_mm"], abs=0.03)
    lo, hi = lay["middle_range_mm"]
    for mm in (lo, hi, lay["middle_mm"]):
        again = mixtape.compute_mixtape_layout(staged(*[5] * 60), zone="middle", hidden=True, middle_mm=mm)
        assert again["limit_error"] is None
    assert again["hidden_area"] == lay["hidden_area"]
    assert f"from {lo:.2f} to {hi:.2f} mm" in mixtape.compute_mixtape_layout(
        staged(*[5] * 60), zone="middle", hidden=True, middle_mm=57)["limit_error"]


@pytest.mark.parametrize("zone", ZONES)
def test_files_that_are_too_large(zone):
    for sizes, words in (([1500, 10], "raise the share to at least"), ([3000, 10], "use fewer files or turn off"), ([9000], "use fewer files or turn off")):
        lay = mixtape.compute_mixtape_layout(staged(*sizes), zone=zone, hidden=True)
        assert not lay["fits"] and lay["overflow_bytes"] > 0 and words in lay["limit_error"] and lay["hidden_area"] == []
        with pytest.raises(ValueError, match=words):
            plan_for(sized(*sizes), lay, DVD, zone, 1)
    pct = int(mixtape.compute_mixtape_layout(staged(1500, 10), zone=zone, hidden=True)["limit_error"].split("at least ")[1].split(" ")[0])
    assert mixtape.compute_mixtape_layout(staged(1500, 10), zone=zone, hidden=True, share=pct / 100)["fits"]


def test_a_folder_tree_works():
    files = [{"name": f"{i}.dat", "path": f"Game/d{i % 5}", "size_bytes": 40_000 * i} for i in range(40)]
    lay = mixtape.compute_mixtape_layout(files, hidden=True)
    plan = plan_for([mixtape.MixtapeInputFile("", f["name"], path=f["path"], size_bytes=f["size_bytes"]) for f in files], lay, DVD, "outer", 1)
    assert plan["hidden_area"] == lay["hidden_area"] and lay["hidden_files"] == 39


def test_hidden_files_leave_less_capacity():
    solid, hidden = (mixtape.compute_mixtape_layout(staged(5), hidden=h) for h in (False, True))
    for a, b in zip(solid["capacity_by_reach"], hidden["capacity_by_reach"]):
        assert b["data_bytes"] < a["data_bytes"] * 0.26
    assert hidden["free_playtime"]["mp3_320_hours"] < solid["free_playtime"]["mp3_320_hours"] * 0.26


def test_five_thousand_files_are_planned_quickly():
    files = [{"name": f"file {i:05}.txt", "folder": "Extras", "size_bytes": 3000 + i} for i in range(5000)]
    began = time.monotonic()
    mixtape.compute_mixtape_layout(files, hidden=True)
    mixtape.build_iso_filesystem_plan(
        [mixtape.MixtapeInputFile("Extras", f["name"], size_bytes=f["size_bytes"]) for f in files], DVD, radii=RADII, hidden=True)
    print(f"5000 files: {time.monotonic() - began:.2f} s")
    assert time.monotonic() - began < 6  # a busy machine; about a second alone
    began = time.monotonic()
    spread([2] * 5000)
    assert time.monotonic() - began < 1


# ── Without hidden nothing changes ──


@pytest.mark.parametrize("zone", ZONES)
def test_a_plan_without_hidden_is_the_old_one(zone):
    """Fixed values from commit f3b4610, before hidden files existed."""
    now = mixtape.datetime(2026, 1, 2, 3, 4, 5, tzinfo=mixtape.timezone.utc)
    files = sized(3, 0, 2.5, 0.001) + [mixtape.MixtapeInputFile("Extras", "HOLOGRAM-GUIDE.txt", size_bytes=3000, generated=True)]
    plan = mixtape.build_iso_filesystem_plan(files, SECTORS, zone=zone, now_dt=now, radii=RADII, reserve_tail_sectors=16)
    assert not {"hidden", "share", "hidden_area", "file_align"} & set(plan)
    got = [hashlib.sha256(plan["meta_blob"]).hexdigest()[:16], [pf.extents[0][0] for pf in plan["placed_files"]],
           [[b["lba_start"], b["lba_end"]] for b in plan["bands"]]]
    assert got == OLD_PLANS[zone]
    lay = mixtape.compute_mixtape_layout(staged(3, 2), zone=zone)
    assert not {"hidden", "share", "hidden_area", "summary", "wide_files"} & set(lay)


OLD_PLANS = json.loads("""{
  "outer": ["8ea47048cac9e186", [5295, 5295, 6760, 7981, 7982], [[5295, 7983]]],
  "inner": ["d308df918b8c47db", [29, 29, 1494, 2715, 2716], [[29, 2717]]],
  "middle": ["deaf0df7b6bf4496", [1939, 1939, 3404, 4625, 4626], [[1939, 4627]]],
  "both": ["359e5faae04b7ce3", [29, 6760, 6760, 7981, 7982], [[6760, 7983], [29, 1493]]]
}""")


# ── On a disc image ──


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("preset,align", [("dvd-5-120mm", 1), ("small-bd", 32)])
def test_splice_writes_only_the_files_and_the_file_system(tmp_path, zone, preset, align):
    iso, files = tmp_path / "disc.iso", many()
    before = patterned(iso)
    guide = mixtape.MixtapeInputFile("Extras", "HOLOGRAM-GUIDE.txt", inline_bytes=b"look here", generated=True)
    options = {"zone": zone, "preset": preset, "presets_dir": bd_preset(tmp_path), "hidden": True, "share": 0.4}
    manifest = mixtape.splice_mixtape_into_iso(iso, [*inputs(files), guide], verify=False, **options)
    after = iso.read_bytes()

    assert changed_sectors(before, after) <= claimed(manifest)
    runs = 0
    end = manifest["metadata_sectors"]
    for f in sorted((f for f in manifest["files"] if f["sectors"]), key=lambda f: f["start_lba"]):
        at, n = f["start_lba"], f["sectors"]
        assert at >= end and at % align == 0 and n % align == 0
        assert not after[at * S + f["size_bytes"]:(at + n) * S].strip(b"\0")  # the rest of its last cluster
        assert after[end * S:at * S] == before[end * S:at * S]  # the gap
        runs += at > end
        end = at + n
    assert after[end * S:] == before[end * S:]
    assert runs > 5
    want = {f"/Audio/{n}": d for n, d in files.items()} | {"/Extras/HOLOGRAM-GUIDE.txt": b"look here"}
    assert read_files(after) == want
    assert sorted(read_files(after, joliet=False).values()) == sorted(want.values())

    assert (manifest["hidden"], manifest["share"]) == (True, 0.4)
    json.dumps(manifest)
    lay = mixtape.compute_mixtape_layout(
        [{"name": n, "folder": "Audio", "size_bytes": len(d)} for n, d in files.items()], iso_total_sectors=SECTORS, include_guide=False,
        **{k: options[k] for k in ("zone", "preset", "presets_dir", "hidden", "share")})
    assert lay["hidden_area"] == manifest["hidden_area"] and lay["average_share"] == manifest["average_share"]


@pytest.mark.parametrize("zone", ZONES)
def test_one_file_and_an_empty_one(tmp_path, zone):
    iso = tmp_path / "disc.iso"
    before = patterned(iso)
    files = {"a.mp3": b"x" * 100_001, "empty.txt": b""}
    manifest = mixtape.splice_mixtape_into_iso(iso, inputs(files), zone=zone, hidden=True, verify=False)
    after = iso.read_bytes()
    assert changed_sectors(before, after) <= claimed(manifest)
    assert read_files(after) == {f"/Audio/{n}": d for n, d in files.items()}
    only_empty = tmp_path / "empty.iso"
    before = patterned(only_empty)
    manifest = mixtape.splice_mixtape_into_iso(only_empty, inputs({"empty.txt": b""}), zone=zone, hidden=True, verify=False)
    assert changed_sectors(before, only_empty.read_bytes()) <= set(range(manifest["metadata_sectors"]))
    assert manifest["hidden_area"] == []


def test_clearing_hidden_files_again(tmp_path):
    iso, new = tmp_path / "disc.iso", {"b.mp3": b"y" * 5000}
    before = patterned(iso)
    one = json.loads(json.dumps(mixtape.splice_mixtape_into_iso(iso, inputs(many()), hidden=True, verify=False)))
    log = []
    two = mixtape.splice_mixtape_into_iso(iso, inputs(new), previous=one, verify=False, log=log.append)
    after = iso.read_bytes()
    assert read_files(after) == {"/Audio/b.mp3": new["b.mp3"]} and "hidden" not in two
    assert not any(after[i * S:(i + 1) * S].strip(b"\0") for i in claimed(one) - claimed(two))
    assert changed_sectors(before, after) <= claimed(one) | claimed(two)
    assert any("thin dark rings" in line for line in log)


# ── Refusals ──


def refused(tmp_path, text, sectors=SECTORS, prepare=None, **options):
    iso = tmp_path / "disc.iso"
    patterned(iso, sectors)
    if prepare:
        prepare(iso)
    before = iso.read_bytes()
    with pytest.raises(ValueError) as err:
        mixtape.splice_mixtape_into_iso(iso, inputs({"a.mp3": b"x" * 9000}), hidden=True, verify=False, **options)
    assert str(err.value) == text and "\u2014" not in text
    assert iso.read_bytes() == before


def test_a_cd_refuses_it(tmp_path):
    refused(tmp_path, mixtape.CD_HIDDEN, preset="cd-80")
    lay = mixtape.compute_mixtape_layout(staged(5), preset="cd-80", hidden=True)
    assert lay["limit_error"] == mixtape.CD_HIDDEN and lay["hidden_area"] == [] and lay["summary"] == ""


def test_a_dvd_player_disc_refuses_it(tmp_path):
    iso = tmp_path / "disc.iso"
    before = patterned(iso)
    with pytest.raises(dvd_video.DvdVideoError, match="cannot run the picture through the files"):
        dvd_video.splice_dvd_mixtape_into_iso(iso, [], [], hidden=True, verify=False)
    assert iso.read_bytes() == before
    lay = mixtape.compute_mixtape_layout(
        staged(5), hidden=True, dvd={"bytes": 50 * MB, "meta_sectors": 400, "tail_sectors": dvd_video.TAIL_RESERVE})
    assert lay["limit_error"] == mixtape.DVD_PLAYER_HIDDEN and lay["hidden_area"] == []


@pytest.mark.parametrize("zone", ZONES)
def test_a_compact_blu_ray_image_refuses_it(tmp_path, zone):
    text = mixtape.BD_SMALL_MIDDLE_RING if zone == "middle" else mixtape.BD_SMALL_HIDDEN
    refused(tmp_path, text, sectors=4000, preset="bdr-25-htl", zone=zone)
    lay = mixtape.compute_mixtape_layout(staged(1), preset="bdr-25-htl", zone=zone, iso_total_sectors=4000, hidden=True)
    assert lay["limit_error"] == mixtape.BD_SMALL_HIDDEN


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("first", [{}, {"hidden": True}])
def test_an_image_with_a_mixtape_refuses_it(tmp_path, first, known):
    """Also when nobody passes the old manifest: the file system on the image shows it."""
    old = {}

    def prepare(iso):
        old.update(mixtape.splice_mixtape_into_iso(iso, inputs({"old.mp3": b"o" * 5000}), verify=False, **first))

    refused(tmp_path, mixtape.HIDDEN_OVER_MIXTAPE, prepare=prepare, previous=old if known else None)


def test_a_wrong_share_is_refused(tmp_path):
    refused(tmp_path, mixtape.BAD_SHARE, share=0.6)
    lay = mixtape.compute_mixtape_layout(staged(5), hidden=True, share=0.05)
    assert lay["limit_error"] == mixtape.BAD_SHARE and lay["hidden_area"] == []


def test_a_plan_needs_the_radii():
    with pytest.raises(ValueError, match="inner and outer radius"):
        mixtape.build_iso_filesystem_plan(sized(1), DVD, hidden=True)


def test_wide_files_do_not_touch():
    sizes = [4000] * 60
    assert len(pieces_of(spread(sizes), sizes)) == 60
