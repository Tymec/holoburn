"""The generator of the hidden Mixtape's test disc (scripts/hidden_test_disc.py). No drive, no server.

The disc images are small ones for made-up presets. Every sector of them holds its own number, so a byte in the wrong
place shows. The plans are also checked at the size of a real disc, which needs no image."""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "scripts")]

import hidden_test_disc as htd  # noqa: E402
import mixtape  # noqa: E402

S = 2048
SMALL = {"small-dvd": 40_000, "small-bd": 96_000}
REAL = ["dvd-5-120mm", "verbatim-dvd-r-azo-43533", "bdre-25-cmcmag-cn2"]
RINGS = [b.folder for b in htd.BANDS if b.kind in ("rings", "step")]


def quiet(_line):
    pass


def presets(folder: Path) -> Path:
    for name, sectors in SMALL.items():
        doc = {"innerRadiusMm": 24.0, "outerRadiusMm": 58.0, "totalSectors": sectors}
        (folder / f"{name}.json").write_text(json.dumps({**doc, "mediaType": "bdr"} if name == "small-bd" else doc))
    return folder


def picture(path: Path, sectors: int) -> Path:
    """An image in which sector i is filled with the number i + 1."""
    np.repeat(np.arange(1, sectors + 1, dtype="<u4"), S // 4).tofile(path)
    return path


def read_tree(image, joliet: bool = True) -> dict[str, list[tuple[int, int]]]:
    """{path: [(LBA, bytes)]}: a small ISO 9660 reader that collects all the extents of a file."""
    def sector(lba: int) -> bytes:
        return image[lba * S:(lba + 1) * S].tobytes()

    vd = sector(17 if joliet else 16)
    assert vd[:6] == (b"\x02CD001" if joliet else b"\x01CD001")
    out: dict[str, list[tuple[int, int]]] = {}
    unfinished = set()

    def walk(record: bytes, path: str) -> None:
        at, size = struct.unpack("<I", record[2:6])[0], struct.unpack("<I", record[10:14])[0]
        for lba in range(at, at + size // S):
            data, pos = sector(lba), 0
            while pos < S and data[pos]:
                rec = data[pos:pos + data[pos]]
                pos += data[pos]
                ident = rec[33:33 + rec[32]]
                if ident in (b"\0", b"\1"):
                    continue
                name = f"{path}{ident.decode('utf-16-be' if joliet else 'ascii').removesuffix(';1')}"
                if rec[25] & 2:
                    walk(rec, name + "/")
                    continue
                assert name not in out or name in unfinished, "a second record without the multi-extent flag before it"
                out.setdefault(name, []).append((struct.unpack("<I", rec[2:6])[0], struct.unpack("<I", rec[10:14])[0]))
                (unfinished.add if rec[25] & 0x80 else unfinished.discard)(name)

    walk(vd[156:190], "")
    assert not unfinished
    return out


def file_bytes(image, pieces) -> bytes:
    return b"".join(image[lba * S:lba * S + n].tobytes() for lba, n in pieces)


def sectors_of(pieces, align: int) -> list[tuple[int, int]]:
    """[first, end) of every piece, with the rest of its last cluster."""
    return [(lba, lba + -(-n // (S * align)) * align) for lba, n in pieces]


@pytest.fixture(scope="module", params=list(SMALL))
def made(request, tmp_path_factory):
    folder = presets(tmp_path_factory.mktemp(request.param))
    iso = picture(folder / "picture.iso", SMALL[request.param])
    doc = htd.make_test_disc(iso, request.param, folder, folder / "test.iso", log=quiet)
    yield request.param, folder, doc
    shutil.rmtree(folder)


# ── The plan of a real disc ──


@pytest.fixture(scope="module", params=REAL)
def real(request):
    return htd.make_plan(htd.disc_for(request.param, None))


def test_the_bands_lie_where_the_spec_puts_them(real):
    disc, end = real.disc, 0
    assert [b.band.folder for b in real.bands] == [b.folder for b in htd.BANDS]
    for b in real.bands:
        lo, hi = disc.mm(b.area[0]), disc.mm(b.area[1] + 1)
        assert b.area[0] >= end
        end = b.area[1] + 1
        assert b.band.start_mm - 0.001 <= lo and hi <= b.band.end_mm + 0.001
        if b.band.folder not in real.narrowed:  # less than one step is left at the end
            assert lo < b.band.start_mm + 0.1 and hi > b.band.end_mm - 0.25


def test_the_share_and_the_ring_width_of_each_band(real):
    disc = real.disc
    for b in real.bands:
        sectors = sum(e - a for _, pieces in b.files for a, e in sectors_of(pieces, disc.align))
        share = sectors / (b.area[1] - b.area[0] + 1)
        if b.band.kind == "soft":
            assert b.soft_edge_mm == mixtape.SOFT_EDGE_MM and 0.15 < share < 0.20
            half = (b.area[0] + b.area[1]) // 2
            assert sum(p[0][0] < half for _, p in b.files) < 0.35 * len(b.files)
            continue
        assert share == pytest.approx(b.band.share, rel=0.01)
        if b.band.folder in RINGS:
            for _, [(lba, n)] in b.files:
                assert (disc.mm(lba + n // S) - disc.mm(lba)) * 1000 == pytest.approx(b.band.ring_um, rel=0.01)


def test_only_the_step_band_has_a_fixed_step(real):
    steps = {}
    for b in real.bands:
        if b.band.folder in RINGS:
            at = [real.disc.mm(p[0][0]) * 1000 for _, p in b.files]
            steps[b.band.folder] = np.diff(at)
    fixed = steps.pop("08_STEP_100")
    assert np.allclose(fixed, 100, atol=0.5)
    assert all(np.ptp(d) > 10 for d in steps.values())


def test_no_two_files_overlap_or_touch(real):
    """Only the solid ring's files, the two texts and the files on either side of a band's border may touch."""
    disc = real.disc
    runs = sorted((*run, f.path) for f in real.inputs for run in sectors_of(f.fixed_extents, disc.align))
    for (_, end, one), (start, _, two) in zip(runs, runs[1:]):
        assert start >= end if one != two or one in ("01_SOLID", "INFO") else start > end
    assert runs[-1][1] <= disc.usable and all(a % disc.align == 0 for a, _, _ in runs)


def test_the_split_file_has_40_pieces(real):
    split = next(f for f in real.inputs if f.name == "10_SPLIT.BIN")
    assert len(split.fixed_extents) == 40
    assert all(n % (S * real.disc.align) == 0 for _, n in split.fixed_extents[:-1]) and split.fixed_extents[-1][1] % S
    assert 35e6 < split.size_bytes < 41e6


def test_a_blu_ray_is_narrowed_and_a_dvd_is_not(real):
    if real.disc.align == 1:
        assert not real.narrowed and real.data_bytes < 1.4e9
    else:
        assert real.narrowed == ["01_SOLID", "04_SHARE_50"] and 5.9e9 < real.data_bytes <= 6e9
        less = htd.make_plan(real.disc, 4)
        assert 3.8e9 < less.data_bytes <= 4e9 and len(less.narrowed) > 2
        with pytest.raises(htd.TestDiscError, match="too little"):
            htd.make_plan(real.disc, 1)


# ── A small disc, written and read back ──


def test_all_hashes_read_back_in_both_name_trees(made):
    preset, folder, doc = made
    image = np.memmap(folder / "test.iso", np.uint8, "r")
    want = json.loads((folder / "test.hashes.json").read_text())
    trees = [read_tree(image, joliet) for joliet in (True, False)]
    assert trees[0] == trees[1] and set(trees[0]) == set(want)
    for path, pieces in trees[0].items():
        assert hashlib.sha256(file_bytes(image, pieces)).hexdigest() == want[path], path
    assert len(trees[0]["10_SPLIT/10_SPLIT.BIN"]) == 40
    assert len(set(want.values())) == len(want)

    lines = file_bytes(image, trees[0]["INFO/HASHES.TXT"]).decode().splitlines()
    assert {path: sha for sha, path in (line.split("  ") for line in lines)} == {p: h for p, h in want.items() if p != "INFO/HASHES.TXT"}
    text = file_bytes(image, trees[0]["INFO/PLAN.TXT"]).decode()
    assert all(b.folder in text for b in htd.BANDS) and preset in text


def test_only_the_files_and_the_file_system_are_written(made):
    preset, folder, doc = made
    before, after = (np.memmap(folder / f"{n}.iso", np.uint32, "r").reshape(-1, S // 4) for n in ("picture", "test"))
    assert before.shape == after.shape
    allowed = np.zeros(len(after), bool)
    allowed[:doc["manifest"]["metadata_sectors"]] = True
    align = 32 if preset == "small-bd" else 1
    for pieces in read_tree(np.memmap(folder / "test.iso", np.uint8, "r")).values():
        for a, end in sectors_of(pieces, align):
            assert not allowed[a:end].any(), "two files share a sector"
            allowed[a:end] = True
    changed = np.zeros(len(after), bool)
    for i in range(0, len(after), 4096):
        changed[i:i + 4096] = (before[i:i + 4096] != after[i:i + 4096]).any(axis=1)
    assert not (changed & ~allowed).any()
    first, last = (mixtape.radius_mm_to_lba(mm, 24, 58, len(after)) for mm in htd.REFERENCE_MM)
    assert not changed[first:last - align].any()
    for band in doc["manifest"]["free_bands"]:
        assert not allowed[band["lba_start"]:band["lba_end"] + 1].any()


def test_the_manifest_lists_every_piece(made):
    _, folder, doc = made
    assert json.loads((folder / "test.plan.json").read_text())["bands"] == doc["bands"]
    tree = read_tree(np.memmap(folder / "test.iso", np.uint8, "r"))
    files = {f["path"].lstrip("/"): f for f in doc["manifest"]["files"]}
    assert set(files) == set(tree) and len(files) == doc["manifest"]["file_count"]
    for path, pieces in tree.items():
        assert [a for a, _ in files[path]["extents"]] == [a for a, _ in pieces]
        assert files[path]["size_bytes"] == sum(n for _, n in pieces)
        assert files[path]["sectors"] == sum(n for _, n in files[path]["extents"])
    assert len(doc["manifest"]["bands"]) == len(htd.BANDS)


def test_a_second_run_gives_the_same_bytes_and_in_place_does_too(made):
    preset, folder, _ = made
    copy = folder / "copy.iso"
    shutil.copy(folder / "picture.iso", copy)
    htd.make_test_disc(copy, preset, folder, log=quiet)
    one, two = (np.memmap(p, np.uint8, "r") for p in (folder / "test.iso", copy))
    assert all(np.array_equal(one[i:i + (1 << 24)], two[i:i + (1 << 24)]) for i in range(0, len(one), 1 << 24))
    assert (folder / "test.hashes.json").read_text() == (folder / "copy.hashes.json").read_text()
    copy.unlink()


def test_the_app_can_clear_the_split_file_piece_by_piece(made):
    """Cleaning up an old Mixtape follows the pieces, so the picture between them survives."""
    _, folder, doc = made
    copy = folder / "wiped.iso"
    shutil.copy(folder / "test.iso", copy)
    split = next(f for f in doc["manifest"]["files"] if f["name"] == "10_SPLIT.BIN")
    total = doc["manifest"]["total_sectors"]
    mixtape._wipe_old_mixtape(copy, {"files": [split]}, total, quiet, None)
    before, after = (np.memmap(p, np.uint32, "r").reshape(-1, S // 4) for p in (folder / "test.iso", copy))
    for (a, n), (b, _) in zip(split["extents"], split["extents"][1:]):
        assert not after[a:a + n].any() and np.array_equal(before[a + n:b], after[a + n:b])
    copy.unlink()


# ── Refusals ──


@pytest.fixture
def small(tmp_path):
    return picture(tmp_path / "picture.iso", SMALL["small-dvd"]), presets(tmp_path)


def test_an_image_with_something_in_it_is_refused(small):
    iso, folder = small
    for sector, mark, text in [(17, b"\x02CD001", "holds a Mixtape"), (20, b"\x00NSR02", "holds a movie"), (21, b"\x00NSR03", "holds a movie"),
                               (16, b"HOLOBURN: THIS IMAGE IS NOT FINISHED", "not finished")]:
        data = iso.read_bytes()
        with iso.open("r+b") as f:
            f.seek(sector * S)
            f.write(mark)
        held = hashlib.sha256(iso.read_bytes()).hexdigest()
        for out in (folder / "test.iso", None):
            with pytest.raises(htd.TestDiscError, match=text):
                htd.make_test_disc(iso, "small-dvd", folder, out, log=quiet)
        assert hashlib.sha256(iso.read_bytes()).hexdigest() == held
        iso.write_bytes(data)
    assert not (folder / "test.iso").exists()


def test_a_finished_test_disc_is_refused(made):
    preset, folder, _ = made
    with pytest.raises(htd.TestDiscError, match="holds a Mixtape"):
        htd.make_test_disc(folder / "test.iso", preset, folder, log=quiet)


@pytest.mark.parametrize("preset,text", [
    ("small-bd", "smaller than a full disc"), ("dvd-5-120mm", "a full one"), ("dvd-5-80mm", "sectors"), ("no-such-disc", "Unknown disc preset"),
])
def test_the_wrong_preset_is_refused(small, preset, text):
    iso, folder = small
    with pytest.raises(htd.TestDiscError, match=text):
        htd.make_test_disc(iso, preset, folder, folder / "test.iso", log=quiet)


def test_a_cd_and_a_small_disc_are_refused():
    with pytest.raises(htd.TestDiscError, match="12 cm"):
        htd.disc_for("dvd-5-80mm", None)
    cd = json.loads((ROOT / "app" / "presets" / "cd-builtin.json").read_text())
    name = next(iter(next(v for v in cd.values() if isinstance(v, list))))["id"]
    with pytest.raises(htd.TestDiscError, match="CD"):
        htd.disc_for(name, ROOT / "app" / "presets")


def test_too_little_disk_space_writes_nothing(small, monkeypatch):
    iso, folder = small
    before = hashlib.sha256(iso.read_bytes()).hexdigest()
    monkeypatch.setattr(htd.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(10**9, 10**9, 20_000_000))
    for out in (folder / "test.iso", None):
        with pytest.raises(mixtape.NotEnoughSpace):
            htd.make_test_disc(iso, "small-dvd", folder, out, log=quiet)
    assert hashlib.sha256(iso.read_bytes()).hexdigest() == before
    assert not list(folder.glob("test*")) and not list(folder.glob("*.hashes.json"))


def test_a_failed_write_leaves_no_new_image(small, monkeypatch):
    iso, folder = small
    monkeypatch.setattr(htd, "write_json", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        htd.make_test_disc(iso, "small-dvd", folder, folder / "test.iso", log=quiet)
    assert not list(folder.glob("test*"))


def test_the_command_line(small, capsys):
    iso, folder = small
    args = ["--preset", "small-dvd", "--presets-dir", str(folder)]
    names = sorted(p.name for p in folder.iterdir())
    assert htd.main([*args, "--iso", str(iso), "--dry-run"]) == 0
    assert "10_SPLIT" in capsys.readouterr().out and sorted(p.name for p in folder.iterdir()) == names
    for wrong in ([], ["--iso", str(iso)], ["--iso", str(iso), "--out", "x.iso", "--in-place"]):
        with pytest.raises(SystemExit):
            htd.main([*args, *wrong])
    assert htd.main([*args, "--iso", str(iso), "--out", str(iso)]) == 1
    assert "already exists" in capsys.readouterr().err


# ── Noise ──


def test_noise_does_not_depend_on_the_chunk_size():
    def stream(chunk):
        hashes: dict[str, str] = {}
        src, out = htd.Noise(3, 100_003, "a", hashes), b""
        while data := src.read(chunk):
            out += data
        assert hashes == {"a": hashlib.sha256(out).hexdigest()}
        return out

    assert stream(1 << 20) == stream(4096) == stream(1000) and len(stream(8)) == 100_003
    assert htd.Noise(3, 64, "a", {}).read(64) != htd.Noise(4, 64, "a", {}).read(64)
