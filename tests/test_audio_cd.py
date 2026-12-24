"""Music on a CD (docs/specs/native-playback.md, slices CD-1 and CD-2). No drive and no engine: a few seconds of
audio and a small fake image."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import audio_cd as ac  # noqa: E402
import media_kinds as mk  # noqa: E402
from mixtape_media import MediaCancelled, MediaError  # noqa: E402

CD80 = mk.cd_entry_geometry(mk.cd_preset_entry("cd-80"))
CD74 = mk.cd_entry_geometry(mk.cd_preset_entry("cd-74"))
MIN = 60 * 75
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")


def album(minutes: float, songs: int = 1) -> list[ac.Track]:
    each = int(minutes * MIN) // songs
    return [ac.Track(Path(f"/x/track{i:02d}.raw"), each, f"Song {i}", "Band") for i in range(1, songs + 1)]


def test_sector_rounding():
    assert ac.track_sectors(0) == 300
    assert ac.track_sectors(2352 * 300) == 300
    assert ac.track_sectors(2352 * 300 + 1) == 301
    assert ac.track_sectors(2352 * 1000 - 1) == 1000


# The table "Album length and picture": minutes, 80 min (from, width, area %), 74 min (from, area %)
TABLE = [
    (10, (30.5, 26.3, 87), (30.9, 86)),
    (20, (35.5, 21.3, 75), (36.2, 73)),
    (30, (39.8, 17.0, 62), (40.8, 59)),
    (40, (43.8, 13.0, 50), (45.0, 46)),
    (45, (45.6, 11.2, 44), (46.9, 39)),
    (50, (47.4, 9.4, 37), (48.7, 32)),
    (60, (50.7, 6.1, 25), (52.3, 19)),
    (70, (53.9, 2.9, 12), (55.6, 5)),
    (75, (55.4, 1.4, 6), None),
]


@pytest.mark.parametrize("minutes,long_cd,short_cd", TABLE)
def test_table_numbers(minutes, long_cd, short_cd):
    plan = ac.plan_album(album(minutes), CD80)
    got = (round(plan["picture_from_mm"], 1), round(plan["ring_width_mm"], 1), round(plan["area_left"] * 100))
    assert got == long_cd
    assert plan["picture_start"] == minutes * MIN + 225
    if short_cd is None:
        with pytest.raises(ac.AlbumError, match="too long"):
            ac.plan_album(album(minutes), CD74)
    else:
        plan = ac.plan_album(album(minutes), CD74)
        assert (round(plan["picture_from_mm"], 1), round(plan["area_left"] * 100)) == short_cd


def test_plan_warnings_limits_and_list():
    assert ac.plan_album(album(60), CD80)["warnings"] == []
    assert "Little picture" in ac.plan_album(album(61), CD80)["warnings"][0]
    plan = ac.plan_album(album(10, 2), CD80, image_sectors=359_600, capacity_sectors=359_846)
    assert [t["number"] for t in plan["tracks"]] == [1, 2]
    assert plan["tracks"][0]["minutes"] == 5 and plan["minutes"] == 10
    assert plan["picture_start"] + plan["picture_sectors"] == 359_600
    assert plan["disc_sectors"] == 359_750
    with pytest.raises(ac.AlbumError, match="blank holds"):
        ac.plan_album(album(10), CD80, capacity_sectors=359_846)  # the preset's full size leaves no room for the post-gap
    with pytest.raises(ac.AlbumError, match="at least one"):
        ac.plan_album([], CD80)
    with pytest.raises(ac.AlbumError, match="at most 98"):
        ac.plan_album(album(10, 99), CD80)


def _image(path: Path, sectors: int) -> bytes:
    data = b"".join(i.to_bytes(4, "big") * 512 for i in range(sectors))
    path.write_bytes(data)
    return data


def test_picture_bytes_equal_the_image(tmp_path):
    data = _image(tmp_path / "full.iso", 1000)
    out = tmp_path / "picture.iso"
    assert ac.cut_picture_track(tmp_path / "full.iso", out, 525, chunk_sectors=7) == 475
    assert out.read_bytes() == data[525 * 2048:]


def test_cut_errors(tmp_path):
    img, out = tmp_path / "full.iso", tmp_path / "picture.iso"
    _image(img, 400)
    with pytest.raises(ac.AlbumError):
        ac.cut_picture_track(img, out, 101)  # under 4 seconds of picture left
    with pytest.raises(MediaCancelled):
        ac.cut_picture_track(img, out, 0, cancel=lambda: True)
    img.write_bytes(b"x" * 3000)
    with pytest.raises(MediaError, match="whole number"):
        ac.cut_picture_track(img, out, 0)
    assert list(tmp_path.glob("picture*")) == []


def test_text_and_escaping():
    assert ac.cd_text_bytes("Café  –\tŁódź “x” 音") == b'Caf\xe9 - ?\xf3dz "x" ?'
    assert ac.toc_string(b'a "b" \\ \xe9') == r'"a \042b\042 \134 \351"'


def test_toc_text(tmp_path):
    tracks = [
        ac.Track(tmp_path / "track01.raw", 300, 'Say "Hi"', "Zoë"),
        ac.Track(tmp_path / "track02.raw", 300, "Two", ""),
    ]
    toc = tmp_path / "disc.toc"
    text = ac.write_toc(toc, tracks, tmp_path / "picture.iso", album="Mine", artist="Zoë")
    assert toc.read_text(encoding="ascii") == text
    assert text.startswith("CD_ROM\n\nCD_TEXT {\n  LANGUAGE_MAP { 0 : EN }\n")
    assert text.count("LANGUAGE_MAP") == 1
    assert text.count("TRACK AUDIO") == 2 and text.count("TRACK MODE1") == 1
    assert text.count("TITLE ") == 4 and text.count('PERFORMER "Zo\\353"') == 4
    assert r'TITLE "Say \042Hi\042"' in text
    assert f'FILE "{tmp_path}/track02.raw" 0\nSILENCE 00:01:00\n' in text
    assert text.endswith(f'ZERO 00:02:00\nSTART\nDATAFILE "{tmp_path}/picture.iso"\nZERO 00:02:00\n')


def test_toc_without_artists_and_long_titles(tmp_path):
    tracks = [ac.Track(tmp_path / f"{i}.raw", 300, "T" * 200) for i in range(98)]
    text = ac.write_toc(tmp_path / "disc.toc", tracks, tmp_path / "picture.iso")
    assert "PERFORMER" not in text
    titles = [line.split('"')[1] for line in text.splitlines() if "TITLE " in line]
    assert len(titles) == 100 and sum(len(t) + 1 for t in titles) <= ac.CD_TEXT_BYTES


def _tone(path: Path, seconds: float, *extra: str) -> Path:
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", *extra, str(path)],
        check=True,
    )
    return path


@needs_ffmpeg
def test_convert_songs(tmp_path):
    short = _tone(tmp_path / "short.wav", 1)
    long = _tone(tmp_path / "long.mp3", 5, "-metadata", "title=Long one", "-metadata", "artist=Me")
    tracks = ac.convert_songs([short, long], tmp_path / "out")
    assert [t.path.name for t in tracks] == ["track01.raw", "track02.raw"]
    assert all(t.path.stat().st_size == t.sectors * 2352 for t in tracks)
    assert tracks[0].sectors == 300 and 375 <= tracks[1].sectors <= 380
    assert (tracks[0].title, tracks[1].title, tracks[1].artist) == ("short", "Long one", "Me")
    pcm = tracks[0].path.read_bytes()
    assert not any(pcm[75 * 2352:]) and any(pcm[:2352])  # 1 s of tone, then padding
    be = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(short), "-ac", "2", "-ar", "44100", "-f", "s16be", "-"],
        check=True, capture_output=True,
    ).stdout
    assert pcm[:len(be)] == be


@needs_ffmpeg
def test_convert_failure_leaves_nothing(tmp_path):
    good = _tone(tmp_path / "good.wav", 1)
    bad = tmp_path / "bad.wav"
    bad.write_text("not audio")
    with pytest.raises(MediaError):
        ac.convert_songs([good, bad], tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []
    with pytest.raises(ac.AlbumError):
        ac.convert_songs([good] * 99, tmp_path / "out")


@pytest.mark.skipif(not shutil.which("cdrdao"), reason="cdrdao is not installed")
def test_cdrdao_reads_the_toc(tmp_path):
    tracks = [ac.Track(tmp_path / "track01.raw", 300, 'Über "1" \\ 音', "A")]
    tracks[0].path.write_bytes(bytes(300 * 2352))
    _image(tmp_path / "picture.iso", 300)
    ac.write_toc(tmp_path / "disc.toc", tracks, tmp_path / "picture.iso")
    res = subprocess.run(["cdrdao", "show-toc", str(tmp_path / "disc.toc")], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
