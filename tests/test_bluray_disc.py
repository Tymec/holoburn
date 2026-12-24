"""Tests for writing a Blu-ray movie folder into a BD-R picture image (app/bluray_disc.py): the plan, what is written and
what is not, the disc ID next to the last UDF anchor, refusals and cancel. The images are 8 MB "discs" full of a pattern.
Run from the repo root:  .venv/bin/python -m pytest tests/test_bluray_disc.py
"""

from __future__ import annotations

import random
import re
import shutil
import struct
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]

import bluray_disc as bd  # noqa: E402
import bluray_video as bv  # noqa: E402
import disc_id  # noqa: E402
import mixtape  # noqa: E402
from bluray_disc import MovieDiscError, plan_movie_disc, splice_movie_into_iso  # noqa: E402
from bluray_video import Bdmv  # noqa: E402
from test_udf250 import Reader, tag  # noqa: E402
from udf250 import Udf250Error, UdfFile, data_area  # noqa: E402

S = 2048
CLUSTER = 32 * S
SMALL = 4096  # sectors of the test disc
BD25 = 12_219_392
NOW = datetime(2026, 12, 24, 13, 14, 15, tzinfo=timezone.utc)
SIZES = {
    "BDMV/BACKUP/CLIPINF/00000.clpi": 384,
    "BDMV/BACKUP/index.bdmv": 120,
    "BDMV/CLIPINF/00000.clpi": 384,
    "BDMV/MovieObject.bdmv": 2048,
    "BDMV/STREAM/00000.m2ts": 20 * CLUSTER + 1,
    "BDMV/STREAM/00001.m2ts": 2 * CLUSTER,
    "BDMV/index.bdmv": 120,
}


class FileImage:
    def __init__(self, path):
        self.data = Path(path).read_bytes()
        self.total = len(self.data) // S

    def read(self, lba, count=1):
        assert 0 <= lba and lba + count <= self.total
        return self.data[lba * S:(lba + count) * S]


def picture(path: Path, sectors: int = SMALL) -> Path:
    """An image where no byte is zero, with the header sectors of the real encoder."""
    data = bytearray(random.Random(7).randbytes(sectors * S).replace(b"\x00", b"\x01"))
    data[16 * S:18 * S] = b"\x01CD001\x01".ljust(S, b"\x00") + b"\xffCD001\x01".ljust(S, b"\x00")
    path.write_bytes(data)
    return path


@pytest.fixture()
def iso(tmp_path):
    (tmp_path / "out").mkdir()
    return picture(tmp_path / "out" / "disc.iso")


@pytest.fixture()
def movie(tmp_path):
    sources = {}
    for name, size in SIZES.items():
        sources[name] = tmp_path / "movie" / name
        sources[name].parent.mkdir(parents=True, exist_ok=True)
        sources[name].write_bytes(random.Random(name).randbytes(size).replace(b"\x00", b"\x02"))
    return Bdmv([UdfFile(n, s) for n, s in SIZES.items()], sources, list(bd.FOLDERS))


def splice(iso, movie, *args, **options):
    return splice_movie_into_iso(iso, movie, *args, **{"disc_sectors": SMALL, "now": NOW, **options})


def left_over(iso):
    return sorted(p.name for p in iso.parent.iterdir())


# ───────────────────────── the plan ─────────────────────────


def test_plan_of_an_estimated_film_on_a_real_disc():
    outer = plan_movie_disc(8_200_000_000, BD25)
    assert outer["fits"] and outer["reason"] is None
    movie, (left,) = outer["movie"], outer["picture"]
    assert movie["r0_mm"] == pytest.approx(49.5, abs=0.1) and movie["r1_mm"] == pytest.approx(58, abs=0.01)
    assert left["r0_mm"] == pytest.approx(24, abs=0.01) and left["r1_mm"] == movie["r0_mm"]
    assert left["lba_end"] + 1 == movie["lba_start"] and movie["lba_start"] % 32 == 0 == (movie["lba_end"] + 1) % 32
    assert outer["file_system_sectors"] < 600  # about a dozen clusters of 381,856

    inner = plan_movie_disc(8_200_000_000, BD25, "inner")
    assert inner["movie"]["r1_mm"] == pytest.approx(38.6, abs=0.1)
    assert [b["lba_start"] for b in inner["picture"]] == [inner["movie"]["lba_end"] + 1]

    middle = plan_movie_disc(8_200_000_000, BD25, start_sector=4_000_010)
    assert middle["zone"] == "middle" and middle["movie"]["lba_start"] == 4_000_000
    assert len(middle["picture"]) == 2
    assert middle["picture"][0]["lba_end"] == 3_999_999 and middle["picture"][1]["lba_start"] == middle["movie"]["lba_end"] + 1


def test_plan_agrees_with_what_is_written(iso, movie):
    for options in ({"zone": "outer"}, {"zone": "inner"}, {"start_sector": 1600}):
        plan = plan_movie_disc(movie.files, SMALL, disc_sectors=SMALL, folders=movie.folders, **options)
        copy = Path(shutil.copy(iso, iso.with_name("copy.iso")))
        done = splice(copy, movie, **options)
        assert {k: done[k] for k in ("zone", "movie", "picture", "file_system_sectors")} == {
            k: plan[k] for k in ("zone", "movie", "picture", "file_system_sectors")}


def test_a_movie_may_fill_the_whole_disc_but_no_more():
    lo, hi = data_area(movie_only := [UdfFile("BDMV/STREAM/00000.m2ts", 1)], BD25)
    size = (hi - lo) * S
    full = plan_movie_disc([UdfFile(movie_only[0].path, size)], BD25, folders=[])
    assert full["fits"] and full["picture"] == [] and full["room_bytes"] == size
    over = plan_movie_disc([UdfFile(movie_only[0].path, size + 1)], BD25, folders=[])
    assert not over["fits"] and "movie" not in over and re.fullmatch(r"The movie needs [\d.]+ GB and this disc has room for [\d.]+ GB\.", over["reason"])


@pytest.mark.parametrize("options, words", [
    ({"start_sector": 0}, "cannot start before sector"),
    ({"start_sector": BD25 - 32}, "run past the end of the disc"),
    ({"zone": "middle"}, "needs the sector"),
    ({"zone": "both"}, "goes in one ring"),
    ({"total_sectors": 6_000_000}, "build the picture again with Full Disc"),
    ({"total_sectors": 32_768}, "build the picture again with Full Disc"),
    ({"total_sectors": 2 * BD25}, "larger than the disc"),
    ({"files": 0}, "no movie"),
    ({"files": 26_000_000_000}, "needs 26.00 GB and this disc has room for 25.0"),
    ({"files": [UdfFile("a//b", 5)]}, "not a valid path"),
])
def test_plan_says_why_not(options, words):
    plan = plan_movie_disc(**{"files": 5_000_000_000, "total_sectors": BD25, **options})
    assert not plan["fits"] and words in plan["reason"] and plan["reason"].count(". ") == 0


# ───────────────────────── writing ─────────────────────────


@pytest.mark.parametrize("atomic", [True, False])
@pytest.mark.parametrize("options", [{"zone": "outer"}, {"zone": "inner"}, {"start_sector": 1600}])
def test_only_the_movie_the_file_system_and_the_id_are_written(iso, movie, options, atomic):
    before = iso.read_bytes()
    seen: list[float] = []
    done = splice(iso, movie, disc_id="ABCDEFGH", atomic=atomic, progress=seen.append, **options)
    after = iso.read_bytes()
    assert len(after) == len(before) and left_over(iso) == ["disc.iso"]
    assert seen == sorted(seen) and seen[0] == 0 and seen[-1] == 1

    written = [(f["start_lba"], f["sectors"]) for f in done["files"] + done["file_system"]]
    clusters: set[int] = set()
    for start, count in written:  # whole clusters, none used twice
        assert start % 32 == 0 == count % 32
        mine = set(range(start // 32, (start + count) // 32))
        assert not mine & clusters
        clusters |= mine
    for c in range(SMALL // 32):
        if c not in clusters:
            assert after[c * CLUSTER:(c + 1) * CLUSTER] == before[c * CLUSTER:(c + 1) * CLUSTER], f"cluster {c} was changed"
    for f in done["files"]:  # each file, then zeros to the end of its cluster
        data = movie.sources[f["path"]].read_bytes()
        assert after[f["start_lba"] * S:(f["start_lba"] + f["sectors"]) * S] == data.ljust(f["sectors"] * S, b"\x00")
    first, last = done["movie"]["lba_start"], done["movie"]["lba_end"]
    assert last + 1 - first == sum(f["sectors"] for f in done["files"])  # one run
    for band in done["picture"]:
        assert after[band["lba_start"] * S:(band["lba_end"] + 1) * S] == before[band["lba_start"] * S:(band["lba_end"] + 1) * S]

    disc = Reader(FileImage(iso))
    assert disc.label == "HOLOBURN_MOVIE"
    assert {"/".join(p): disc.content(e) for p, e in disc.files.items()} == {n: p.read_bytes() for n, p in movie.sources.items()}
    assert set(bd.FOLDERS) <= {"/".join(p) for p in disc.folders}


def test_no_iso9660_view(iso, movie):
    splice(iso, movie)
    assert b"CD001" not in iso.read_bytes()[:32 * S]


# ───────────────────────── the disc ID and the anchor at N ─────────────────────────


def anchors(iso):
    image = FileImage(iso)
    return [tag(image.read(lba), 2, lba)[16:32] for lba in (256, SMALL - 257, SMALL - 1)]


def test_disc_id_and_last_anchor_live_together(iso, movie):
    done = splice(iso, movie, disc_id="ABCDEFGH", disc_hint="my film")
    assert done["disc_id"] == "ABCDEFGH" and done["disc_id_lba_range"] == [SMALL - 16, SMALL - 2]
    good = iso.read_bytes()
    found = disc_id.read_id_from(iso)
    assert (found.iso_id, found.disc_serial, found.hint, found.copies) == ("ABCDEFGH", None, "my film", 15 * 32)
    assert good[(SMALL - 32) * S:(SMALL - 16) * S] == bytes(16 * S)
    assert disc_id.tail_state(iso) == "stamped" and len(set(anchors(iso))) == 1

    # A new stamp, and a serial for a burn, which is taken out again
    assert disc_id.stamp_iso(iso, "ZZZZ2345")
    assert disc_id.read_id_from(iso).iso_id == "ZZZZ2345"
    Reader(FileImage(iso))
    swap = disc_id.swap_serial(iso, "SERIAL22", "CMCMAG/BA5")
    assert swap.written and (swap.found.disc_serial, swap.found.media_id) == ("SERIAL22", "CMCMAG/BA5")
    assert disc_id.read_id_from(iso) == swap.found.__class__("ZZZZ2345", "SERIAL22", copies=480, media_id="CMCMAG/BA5")
    Reader(FileImage(iso))
    assert disc_id.set_serial(iso, None).disc_serial is None
    assert disc_id.stamp_iso(iso, "ABCDEFGH", "my film", reserved=True)
    assert iso.read_bytes() == good


def test_an_image_without_an_id_can_be_stamped_later(iso, movie):
    done = splice(iso, movie)
    assert done["disc_id"] is done["disc_id_lba_range"] is None and disc_id.read_id_from(iso) is None
    assert disc_id.tail_state(iso) == "clear" and disc_id.stamp_iso(iso, "ABCDEFGH")
    assert disc_id.read_id_from(iso).iso_id == "ABCDEFGH" and Reader(FileImage(iso)).label


def test_an_id_already_in_the_picture_is_kept(iso, movie):
    assert disc_id.stamp_iso(iso, "OLDOLD22", "disc", "SERIAL22", reserved=True)
    assert splice(iso, movie)["disc_id"] == "OLDOLD22"
    found = disc_id.read_id_from(iso)
    assert (found.iso_id, found.hint, found.disc_serial) == ("OLDOLD22", "disc", None)


@pytest.mark.parametrize("change", [0, 4, 8, 12, 20])
def test_only_a_real_anchor_for_that_sector_is_kept(iso, movie, change):
    splice(iso, movie)
    data = bytearray(iso.read_bytes())
    data[-S + change] ^= 1  # the tag's kind, checksum, CRC and place, and the content
    iso.write_bytes(data)
    assert disc_id.tail_state(iso) == "occupied" and not disc_id.stamp_iso(iso, "ABCDEFGH", warn=lambda _m: None)
    assert iso.read_bytes() == data


# ───────────────────────── refusals, cancel and failure ─────────────────────────


def refuse(iso, movie, words, error=MovieDiscError, **options):
    before = iso.read_bytes()
    for atomic in (True, False):
        with pytest.raises(error, match=words):
            splice(iso, movie, atomic=atomic, **options)
        assert iso.read_bytes() == before and left_over(iso) == ["disc.iso"]


def test_a_partial_band_is_refused(iso, movie):
    refuse(iso, movie, "again with Full Disc", disc_sectors=SMALL + 32)
    refuse(iso, movie, "again with Full Disc", disc_sectors=BD25)
    refuse(iso, movie, "larger than the disc", disc_sectors=SMALL - 32)
    refuse(iso, movie, "needs a BD-R picture", preset="dvd-5-120mm")


def test_bad_places_and_names_are_refused(iso, movie):
    refuse(iso, movie, "one ring", zone="both")
    refuse(iso, movie, "past the end", start_sector=3500)
    refuse(iso, movie, "too long", Udf250Error, label="x" * 200)
    with open(iso, "ab") as f:
        f.write(b"x")
    refuse(iso, movie, "whole 2048-byte sectors")


def test_a_second_movie_or_a_mixtape_is_refused(iso, movie):
    assert bd.image_contents(iso) is None
    splice(iso, movie)
    assert bd.image_contents(iso) == "movie"
    refuse(iso, movie, "already holds a movie")


def test_an_image_with_a_mixtape_is_refused(iso, movie, tmp_path):
    song = tmp_path / "song.mp3"
    song.write_bytes(b"song" * 1000)
    mixtape.splice_mixtape_into_iso(iso, [mixtape.MixtapeInputFile("Audio", "song.mp3", song)], preset="bdr-25-htl", verify=False)
    assert bd.image_contents(iso) == "mixtape"
    refuse(iso, movie, "already holds a Mixtape")


def test_a_broken_movie_folder_is_refused(iso, movie):
    index = movie.sources["BDMV/index.bdmv"]
    index.write_bytes(b"longer than it was" * 20)
    refuse(iso, movie, "has changed")
    index.unlink()
    refuse(iso, movie, "'BDMV/index.bdmv' of the movie folder is missing")
    refuse(iso, Bdmv([f for f in movie.files if "STREAM" not in f.path], movie.sources), "not a finished Blu-ray movie folder")


def test_no_free_space_is_said_first(iso, movie, monkeypatch):
    before = iso.read_bytes()
    monkeypatch.setattr(bd.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(10**9, 10**9, 10**6))
    with pytest.raises(mixtape.NotEnoughSpace, match="not changed"):
        splice(iso, movie)
    assert iso.read_bytes() == before and left_over(iso) == ["disc.iso"]


def cancel_after(n):
    calls = iter(range(10**6))
    return lambda: next(calls) >= n


def test_cancel_at_every_step(iso, movie):
    before = iso.read_bytes()
    stops = 0
    while True:
        try:
            splice(iso, movie, cancel=cancel_after(stops), json_files=lambda m: {"movie.json": m})
            break
        except mixtape.MixtapeCancelled:
            stops += 1
            assert iso.read_bytes() == before and left_over(iso) == ["disc.iso"]
    assert stops > 10 and left_over(iso) == ["disc.iso", "movie.json"]
    assert Reader(FileImage(iso)).files


def test_cancel_in_place_leaves_no_disc(tmp_path, movie):
    stops = 1  # the first check comes before anything is written
    while True:
        iso = picture(tmp_path / "x.iso")
        try:
            splice(iso, movie, atomic=False, cancel=cancel_after(stops), disc_id="ABCDEFGH")
            break
        except mixtape.MixtapeCancelled:
            stops += 1
        assert bd.image_contents(iso) == "unfinished" and b"CD001" not in iso.read_bytes()[:32 * S]
        with pytest.raises(MovieDiscError, match="stopped halfway"):
            splice(iso, movie, atomic=False)
    assert stops > 8 and bd.image_contents(iso) == "movie"


def test_a_failure_leaves_the_image_as_it_was(iso, movie, monkeypatch):
    before = iso.read_bytes()

    def no_swap():
        raise RuntimeError("being burned")

    with pytest.raises(RuntimeError, match="being burned"):
        splice(iso, movie, before_swap=no_swap, json_files=lambda m: {"movie.json": m})
    stream = movie.sources["BDMV/STREAM/00000.m2ts"]

    def shrink(_part):  # the source is cut short while the copy runs
        if stream.stat().st_size > 1000:
            stream.write_bytes(b"x" * 1000)

    with pytest.raises(OSError, match="too early"):
        splice(iso, movie, progress=shrink)
    assert iso.read_bytes() == before and left_over(iso) == ["disc.iso"]


# ───────────────────────── a real film and other people's readers, if they are installed ─────────────────────────


@pytest.fixture(scope="module")
def real_disc(tmp_path_factory):
    if not bv.tools_available():
        pytest.skip("needs ffmpeg, ffprobe and tsMuxeR")
    tmp = tmp_path_factory.mktemp("film")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24000/1001:d=6",
                    "-f", "lavfi", "-i", "sine=r=48000:d=6", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    "-b:v", "2M", "-x264-params", "keyint=24:min-keyint=1:threads=2", "-c:a", "aac", str(tmp / "film.mkv")], check=True)
    movie = bv.make_bdmv(tmp / "film.mkv", tmp / "work")
    iso = picture(tmp / "disc.iso")
    done = splice(iso, movie, "inner", label="My film", disc_id="ABCDEFGH")
    return iso, movie, done


def run(*command, codes=(0,)):
    if not shutil.which(command[0]):
        pytest.skip(f"{command[0]} is not installed")
    out = subprocess.run([str(c) for c in command], capture_output=True, text=True, timeout=60)
    assert out.returncode in codes, out.stdout + out.stderr
    return out.stdout


def test_a_real_film_reads_back(real_disc):
    iso, movie, done = real_disc
    disc = Reader(FileImage(iso))
    assert {"/".join(p): disc.content(e) for p, e in disc.files.items()} == {n: p.read_bytes() for n, p in movie.sources.items()}
    # Our estimate of the small files is not lower than what tsMuxeR makes
    size = movie.sources["BDMV/STREAM/00000.m2ts"].stat().st_size
    plan = plan_movie_disc(size, SMALL, "inner", disc_sectors=SMALL)
    assert {f.path for f in bd.movie_files(size)} == {_f["path"] for _f in done["files"]} and set(movie.folders) == set(bd.FOLDERS)
    assert plan["movie"]["lba_end"] >= done["movie"]["lba_end"]


def test_udfinfo_agrees(real_disc):
    text = run("udfinfo", real_disc[0])
    assert "label=My film" in text and "udfrev=2.50" in text


def test_7z_unpacks_the_same_files(real_disc, tmp_path):
    iso, movie, _ = real_disc
    # Code 2: 7-Zip unpacks everything but complains of "data after the end", because it expects only zeros between the
    # anchors at N-256 and N. That is where our picture goes on, and where the disc ID is.
    run("7z", "x", "-tudf", f"-o{tmp_path}", iso, codes=(0, 2))
    for name, source in movie.sources.items():
        assert (tmp_path / name).read_bytes() == source.read_bytes()


def test_bd_info_finds_the_film(real_disc):
    text = run("bd_info", real_disc[0])
    assert re.search(r"BluRay detected\s*: yes", text)
    assert "My film" in text
    assert "duration: 00:00:06" in run("bd_list_titles", real_disc[0])
