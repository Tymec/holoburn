"""Tests for one film as AVCHD on a picture DVD (kind="avchd" of app/bluray_disc.py, bluray_video.py and bd_mixtape.py):
the two anchors, what is written and what is not, the disc ID at the rim, the bitrate limits, and what a film check says.
The images are 8 MB "discs" full of a pattern, and no film is converted. What a DVD shares with a BD-R is tested in
test_bluray_disc.py and test_bd_mixtape.py.
Run from the repo root:  .venv/bin/python -m pytest tests/test_avchd_dvd.py
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]

import bd_mixtape as bm  # noqa: E402
import bluray_disc as bd  # noqa: E402
import bluray_video as bv  # noqa: E402
import disc_id  # noqa: E402
import mixtape  # noqa: E402
from bluray_disc import MovieDiscError, plan_movie_disc, splice_movie_into_iso  # noqa: E402
from bluray_video import Bdmv, MediaError  # noqa: E402
from dvd_geometry import BUILTIN_DVD_GEOMETRY  # noqa: E402
from test_bluray_disc import NOW, SMALL, FileImage, S, cancel_after, left_over, movie, picture  # noqa: E402, F401
from test_bluray_video import astream, probed, vstream  # noqa: E402
from test_udf250 import Reader  # noqa: E402
from udf250 import UdfFile  # noqa: E402

DVD, MINI, BD = "dvd-5-120mm", "dvd-5-80mm", "bdr-25-htl"
DVD_SECTORS = bd.full_image_sectors(DVD)
ODD = SMALL + 16  # a whole number of DVD blocks but not of UDF clusters, like the 80 mm disc
RIM = 16 * S  # bytes of the disc ID


def dvd_picture(path, sectors=SMALL, rim=False):
    """A picture that leaves the last 16 sectors empty, as HoloBurn builds them (with `rim`, one that does not)."""
    picture(path, sectors)
    if not rim:
        with open(path, "r+b") as f:
            f.seek(-RIM, 2)
            f.write(bytes(RIM))
    return path


@pytest.fixture()
def iso(tmp_path):
    (tmp_path / "out").mkdir()
    return dvd_picture(tmp_path / "out" / "disc.iso")


def splice(iso, movie, *args, **options):  # noqa: F811
    return splice_movie_into_iso(iso, movie, *args, **{"kind": "avchd", "preset": DVD, "disc_sectors": iso.stat().st_size // S, "now": NOW, **options})


def disc(iso):
    return Reader(FileImage(iso), last_anchor=False)


# ───────────────────────── the plan ─────────────────────────


def test_plan_on_a_real_dvd():
    outer = plan_movie_disc(2_000_000_000, DVD_SECTORS, preset=DVD, kind="avchd")
    assert outer["fits"] and outer["reason"] is None
    ring, (left,) = outer["movie"], outer["picture"]
    assert ring["r1_mm"] == pytest.approx(58, abs=0.1) and 24 < left["r1_mm"] == ring["r0_mm"] < 58
    assert left["lba_end"] + 1 == ring["lba_start"] and ring["lba_start"] % 32 == 0
    assert ring["lba_end"] < DVD_SECTORS - 257

    inner = plan_movie_disc(2_000_000_000, DVD_SECTORS, "inner", preset=DVD, kind="avchd")
    assert [b["lba_start"] for b in inner["picture"]] == [inner["movie"]["lba_end"] + 1]
    # the same fields as a BD-R's
    assert outer.keys() == plan_movie_disc(2_000_000_000, bd.SECTORS_PER_LAYER).keys()


def test_every_single_layer_dvd_preset_takes_a_film():
    for preset in BUILTIN_DVD_GEOMETRY:
        total = bd.full_image_sectors(preset)
        plan = plan_movie_disc(500_000_000, total, preset=preset, kind="avchd")
        assert plan["fits"], (preset, plan["reason"])
        assert plan["movie"]["lba_end"] < total - 257


@pytest.mark.parametrize("options, words", [
    ({"files": 5_000_000_000}, "needs 5.00 GB and this disc has room for 4.7"),
    ({"total_sectors": DVD_SECTORS - 16}, "does not have the size of the chosen DVD"),
    ({"total_sectors": DVD_SECTORS + 16}, "does not have the size of the chosen DVD"),
    ({"preset": BD}, "single-layer DVD"),
    ({"preset": "cd-80"}, "single-layer DVD"),
    ({"preset": "no-such-disc"}, "single-layer DVD"),
    ({"disc_sectors": 4_000_000, "total_sectors": 4_000_000}, "single-layer DVD"),
    ({"kind": "vcd"}, "Unknown kind"),
    ({"zone": "both"}, "one ring"),
])
def test_plan_says_why_not(options, words):
    plan = plan_movie_disc(**{"files": 1_000_000_000, "total_sectors": DVD_SECTORS, "preset": DVD, "kind": "avchd", **options})
    assert not plan["fits"] and words in plan["reason"]


# ───────────────────────── writing ─────────────────────────


@pytest.mark.parametrize("sectors", [SMALL, ODD])
@pytest.mark.parametrize("atomic", [True, False])
@pytest.mark.parametrize("zone", ["outer", "inner"])
def test_only_the_film_the_file_system_and_the_id_are_written(tmp_path, movie, zone, atomic, sectors):  # noqa: F811
    iso = dvd_picture(tmp_path / "disc.iso", sectors)
    before = iso.read_bytes()
    plan = plan_movie_disc(movie.files, sectors, zone, folders=movie.folders, preset=DVD, disc_sectors=sectors, kind="avchd")
    done = splice(iso, movie, zone, disc_id="ABCDEFGH", atomic=atomic)
    after = iso.read_bytes()
    assert {k: done[k] for k in ("zone", "movie", "picture", "file_system_sectors")} == {
        k: plan[k] for k in ("zone", "movie", "picture", "file_system_sectors")}

    written = {s for f in done["files"] + done["file_system"] for s in range(f["start_lba"], f["start_lba"] + f["sectors"])}
    assert max(written) < sectors - 16
    for s in range(sectors - 16):
        if s not in written:
            assert after[s * S:(s + 1) * S] == before[s * S:(s + 1) * S], f"sector {s} was changed"
    for band in done["picture"]:
        assert not written & set(range(band["lba_start"], band["lba_end"] + 1))

    found = disc(iso)
    assert {"/".join(p): found.content(e) for p, e in found.files.items()} == {n: p.read_bytes() for n, p in movie.sources.items()}
    assert done["kind"] == "avchd_movie" and done["anchors"] == [256, sectors - 257]
    assert bd.image_contents(iso) == "movie"
    assert b"CD001" not in after[:32 * S]


def test_the_disc_id_has_the_last_16_sectors(iso, movie):  # noqa: F811
    done = splice(iso, movie, disc_id="ABCDEFGH", disc_hint="my film")
    assert done["disc_id_lba_range"] == [SMALL - 16, SMALL - 1]
    found = disc_id.read_id_from(iso)
    assert (found.iso_id, found.hint, found.copies) == ("ABCDEFGH", "my film", 16 * 32)  # no anchor among them
    assert disc_id.swap_serial(iso, "SERIAL22").written and disc(iso).files


def test_without_an_id_the_strip_stays_free(iso, movie):  # noqa: F811
    assert splice(iso, movie)["disc_id"] is None
    assert iso.read_bytes()[-RIM:] == bytes(RIM) and disc_id.tail_state(iso) == "clear"
    assert disc_id.stamp_iso(iso, "ABCDEFGH") and disc(iso).files


def test_an_id_already_in_the_picture_is_kept(iso, movie):  # noqa: F811
    assert disc_id.stamp_iso(iso, "OLDOLD22")
    assert splice(iso, movie)["disc_id"] == "OLDOLD22" == disc_id.read_id_from(iso).iso_id


def test_a_picture_in_the_strip_is_not_overwritten(tmp_path, movie):  # noqa: F811
    iso = dvd_picture(tmp_path / "disc.iso", rim=True)
    strip, said = iso.read_bytes()[-RIM:], []
    done = splice(iso, movie, disc_id="ABCDEFGH", log=said.append)
    assert done["disc_id"] is done["disc_id_lba_range"] is None
    assert iso.read_bytes()[-RIM:] == strip and any("No disc ID" in s for s in said) and disc(iso).files


# ───────────────────────── refusals, cancel and failure ─────────────────────────


def test_refusals_leave_the_image_alone(iso, movie, tmp_path):  # noqa: F811
    def refuse(words, bdmv=movie, **options):
        before = iso.read_bytes()
        for atomic in (True, False):
            with pytest.raises(MovieDiscError, match=words):
                splice(iso, bdmv, atomic=atomic, **options)
            assert iso.read_bytes() == before and left_over(iso) == ["disc.iso"]

    refuse("single-layer DVD", preset=BD)
    refuse("does not have the size", disc_sectors=None)  # the real size of the preset
    refuse("another kind of disc", Bdmv(movie.files, movie.sources, movie.folders, {"kind": "bdmv"}))
    with pytest.raises(MovieDiscError, match="another kind of disc"):  # and the other way round
        splice(iso, Bdmv(movie.files, movie.sources, movie.folders, {"kind": "avchd"}), kind="bdmv", preset=BD)
    refuse("past the end", start_sector=3500)
    splice(iso, movie)
    refuse("already holds a movie")


def test_an_image_with_a_mixtape_is_refused(iso, movie, tmp_path):  # noqa: F811
    song = tmp_path / "song.mp3"
    song.write_bytes(b"song" * 1000)
    mixtape.splice_mixtape_into_iso(iso, [mixtape.MixtapeInputFile("Audio", "song.mp3", song)], preset=DVD, verify=False)
    with pytest.raises(MovieDiscError, match="already holds a Mixtape"):
        splice(iso, movie)


def test_a_failed_copy_leaves_the_image_as_it_was(iso, movie):  # noqa: F811
    before = iso.read_bytes()

    def no_swap():
        raise RuntimeError("being burned")

    with pytest.raises(RuntimeError, match="being burned"):
        splice(iso, movie, before_swap=no_swap, json_files=lambda m: {"movie.json": m})
    assert iso.read_bytes() == before and left_over(iso) == ["disc.iso"]


def test_stopping_halfway_never_leaves_a_valid_disc(tmp_path, movie, monkeypatch):  # noqa: F811
    stops = 1  # the first check comes before anything is written
    while True:
        iso = dvd_picture(tmp_path / "x.iso")
        try:
            splice(iso, movie, atomic=False, cancel=cancel_after(stops), disc_id="ABCDEFGH")
            break
        except mixtape.MixtapeCancelled:
            stops += 1
        assert bd.image_contents(iso) == "unfinished"
        assert bm.verify_movie(iso, "avchd")["reason"] == bd._REFUSALS["unfinished"]
        with pytest.raises(MovieDiscError, match="stopped halfway"):
            splice(iso, movie, atomic=False)
    assert stops > 8 and bd.image_contents(iso) == "movie"

    dvd_picture(iso)
    monkeypatch.setattr(bd, "stamp_iso", lambda *a, **k: False)
    with pytest.raises(RuntimeError, match="disc ID"):
        splice(iso, movie, atomic=False, disc_id="ABCDEFGH")
    assert bd.image_contents(iso) == "unfinished"


# ───────────────────────── bitrates ─────────────────────────


def total_kbps(plan):
    return (plan["video"]["vbv_max"] + sum(a["kbps"] for a in plan["audio"])) * bv.OVERHEAD


def test_picture_and_sound_stay_under_18_mbps():
    one = bv.plan_video(probed(vstream(codec_name="hevc"), astream(codec="aac")), "avchd", 30000)
    assert one["video"]["kbps"] == 15000 and one["video"]["vbv_max"] == 16000 and total_kbps(one) <= 18000

    many = bv.plan_video(probed(vstream(codec_name="hevc"), *(astream(i, "dts", 6) for i in range(1, 9))), "avchd", 30000)
    assert 1 <= len(many["audio"]) < 8 and sum(a["kbps"] for a in many["audio"]) <= 2560 and total_kbps(many) <= 18000
    assert many["video"]["kbps"] <= many["video"]["vbv_max"] < 16000
    assert f"Only the first {len(many['audio'])} sound tracks are kept." in many["notes"]
    assert f"vbv-maxrate={many['video']['vbv_max']}" in bv._x264_params(many["video"], "avchd").split(":")


def test_a_film_with_peaks_over_the_limit_is_converted():
    doc = probed(None, astream(bit_rate="448000"))
    doc["keyframes"]["peak_kbps"] = 15_900
    assert bv.plan_video(doc, "avchd")["video"]["action"] == "copy"
    doc["keyframes"]["peak_kbps"] = 16_100
    plan = bv.plan_video(doc, "avchd")
    assert plan["video"]["action"] == "encode" and "over 16 Mbps" in plan["reasons"][0]
    assert bv.plan_video(doc)["video"]["action"] == "copy"  # a BD-R takes it


def test_sound_is_always_ac3():
    tracks = [astream(1, "pcm_s16le"), astream(2, "dts", 6), astream(3, "ac3", 6)]
    assert [a["codec"] for a in bv.plan_video(probed(None, *tracks), "avchd")["audio"]] == ["ac3"] * 3
    assert [a["codec"] for a in bv.plan_video(probed(None, *tracks))["audio"]] == ["lpcm", "dts", "ac3"]


# ───────────────────────── the check before a build, and the job ─────────────────────────


@pytest.fixture()
def film(tmp_path, monkeypatch):
    """A film file. `film.doc` is what a look at it gives, `film.looks` counts them."""
    path = tmp_path / "film.mkv"
    path.write_bytes(b"film")

    class Film:
        doc, looks, files = probed(vstream(codec_name="hevc"), astream(codec="aac"), duration=1800), 0, [("film.mkv", path)]

    def probe(_path, cancel=None):
        Film.looks += 1
        return Film.doc

    monkeypatch.setattr(bm, "probe", probe)
    bm._probes.clear()
    yield Film
    bm._probes.clear()


def test_check_film_on_a_dvd(film):
    dvd, bdr = bm.check_film(film.files, DVD, "outer"), bm.check_film(film.files, BD, "outer")
    assert dvd["error"] is bdr["error"] is None and film.looks == 1  # one look serves both
    assert dvd.keys() == bdr.keys()
    assert dvd["total_sectors"] == DVD_SECTORS and dvd["movie"]["zone"] == "outer" and len(dvd["picture"]) == 1
    layout = bm.movie_layout([], DVD, dvd)
    assert layout["fits"] and layout["data_band_mm"] == [dvd["movie"]["r0_mm"], dvd["movie"]["r1_mm"]]


def test_check_film_says_how_much_fits(film):
    film.doc = probed(vstream(codec_name="hevc"), astream(codec="aac"), duration=3 * 3600)
    found = bm.check_film(film.files, DVD, "outer")
    assert found["movie"] is None and "this disc has room for 4.7" in found["error"]
    minutes = int(found["error"].split("About ")[1].split(" minutes of this film fit.")[0])
    assert minutes == int(180 * found["room_bytes"] / found["estimated_bytes"]) and 60 < minutes < 80
    assert "minutes" not in (bm.check_film(film.files, BD, "outer")["error"] or "")


def test_check_film_errors_name_the_disc(film, monkeypatch):
    def fail(_path, cancel=None):
        raise MediaError("no.")

    monkeypatch.setattr(bm, "probe", fail)
    assert bm.check_film(film.files, DVD, "outer")["error"] == "'film.mkv' can't go on an AVCHD movie disc: no."
    assert bm.check_film(film.files, BD, "outer")["error"] == "'film.mkv' can't go on a Blu-ray movie disc: no."


def test_run_makes_an_avchd_disc(tmp_path, movie, film, monkeypatch):  # noqa: F811
    out = tmp_path / "out"
    out.mkdir()
    iso = dvd_picture(out / "disc.iso")
    (out / "meta.json").write_text(json.dumps({"name": "disc"}))
    asked = []

    def make(src, work, progress=None, cancel=None, kind="bdmv"):
        asked.append(kind)
        return Bdmv(movie.files, movie.sources, movie.folders, {"kind": kind})

    monkeypatch.setattr(bm, "full_image_sectors", lambda *_a: SMALL)
    monkeypatch.setattr(bm, "make_bdmv", make)
    said = []
    done = bm.run({"out_dir": str(out), "out_iso": str(iso), "zone": "outer", "preset": DVD, "atomic": True, "volume_label": "FILM",
                   "estimated_bytes": 3_000_000, "files": [{"name": "film.mkv", "source_path": str(film.files[0][1])}]}, tmp_path / "work", said.append)
    meta = json.loads((out / "meta.json").read_text())
    assert asked == ["avchd"] and done["kind"] == "avchd_movie" and done["note"] == bm.NOTES["avchd"] and done["note"] in said[-1]
    assert meta["mixtape"]["avchd_movie"] is True and "bluray_movie" not in meta["mixtape"]
    assert meta["disc_id"] == done["disc_id"] == disc_id.read_id_from(iso).iso_id
    for doc in (done, meta["mixtape"]):
        assert bm.is_movie(doc) and bm.movie_kind(doc) == "avchd"
    assert bm.movie_kind({"kind": "bluray_movie"}) == "bdmv" and not bm.is_movie({"kind": "mixtape"}) and not bm.is_movie(None)
    assert bm.verify_movie(iso, "avchd") == {"checked": True, "ok": True, "kind": "avchd_movie", "anchors": 2}
    assert "holds an AVCHD movie" in bm.image_problem(iso, movie=False, kind="avchd")

    data = bytearray(iso.read_bytes())
    data[(SMALL - 257) * S] ^= 1
    iso.write_bytes(data)
    assert not bm.verify_movie(iso, "avchd")["ok"]


# ───────────────────────── other people's readers, if they are installed ─────────────────────────


@pytest.fixture()
def readable(tmp_path):
    """A disc with an index and a movie object that readers can parse. Its film is random bytes."""
    title = struct.pack(">IHHI", 0x40000000, 0x4000, 0, 0)
    index = (b"INDX0200" + struct.pack(">II", 78, 0) + bytes(24) + struct.pack(">I", 34) + bytes(34)).ljust(78, b"\0")
    index += struct.pack(">I", 26) + title * 2 + struct.pack(">H", 0)
    objects = b"MOBJ0200" + bytes(32) + struct.pack(">IIH", 22, 0, 1) + struct.pack(">HH", 0x8000, 1) + bytes.fromhex("50020000" + "00000000" * 2)
    contents = {"BDMV/index.bdmv": index, "BDMV/MovieObject.bdmv": objects, "BDMV/STREAM/00000.m2ts": b"\x05" * 100_000}
    sources = {}
    for name, data in contents.items():
        sources[name] = tmp_path / "movie" / name
        sources[name].parent.mkdir(parents=True, exist_ok=True)
        sources[name].write_bytes(data)
    iso = dvd_picture(tmp_path / "disc.iso")
    splice(iso, Bdmv([UdfFile(n, len(d)) for n, d in contents.items()], sources, list(bd.FOLDERS)), "inner", label="My film", disc_id="ABCDEFGH")
    return iso


def tool(*command):
    if not shutil.which(command[0]):
        pytest.skip(f"{command[0]} is not installed")
    return subprocess.run([str(c) for c in command], capture_output=True, text=True, timeout=60)


def test_udfinfo_agrees(readable):
    out = tool("udfinfo", readable)
    assert out.returncode == 0 and "label=My film" in out.stdout and "udfrev=2.50" in out.stdout


def test_bd_info_sees_the_folder(readable):
    out = tool("bd_info", readable)
    assert "BluRay detected" in out.stdout and "My film" in out.stdout, out.stdout + out.stderr
