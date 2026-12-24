"""A Mixtape that carries a whole folder tree unchanged (a game or program folder): the ISO 9660 and Joliet file
systems, the layout's metadata bound, upload / edit / delete, the CD data folder and the splice. The images are small and
sparse. They are read back with the Python reader below, and with xorriso / isoinfo / 7z where installed."""

from __future__ import annotations

import asyncio
import io
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

sys.path.insert(0, str(ROOT / "tests"))
from jsharness import block, func, run  # noqa: E402

import dvd_video  # noqa: E402
import mixtape  # noqa: E402
import server  # noqa: E402
from mcp_server import call_endpoint  # noqa: E402
from mixtape import MixtapeInputFile, build_iso_filesystem_plan, clean_tree_path, compute_mixtape_layout  # noqa: E402

S = 2048
SECTORS = 40_000  # an 80 MiB sparse image
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


# ── An independent reader: path tables and directory records, as ECMA-119 lays them out ─────────────────────


def read_volume(img, joliet: bool) -> tuple[dict[str, bytes], set[str]]:
    """({path: content} of every file, every folder path), checking the structure on the way. `img` reads and seeks."""

    def sector(lba: int, count: int = 1) -> bytes:
        img.seek(lba * S)
        return img.read(count * S)

    vd = sector(17 if joliet else 16)
    assert vd[0] == (2 if joliet else 1) and vd[1:6] == b"CD001"
    enc = "utf-16-be" if joliet else "ascii"

    def both32(b: bytes) -> int:
        little, big = struct.unpack("<I", b[:4])[0], struct.unpack(">I", b[4:8])[0]
        assert little == big
        return little

    def records(lba: int, size: int):
        assert size % S == 0 and size > 0
        data = sector(lba, size // S)
        for at in range(0, size, S):
            pos = 0
            while pos < S and data[at + pos]:
                n = data[at + pos]
                assert pos + n <= S, "a record crosses a sector"
                r = data[at + pos : at + pos + n]
                yield r[33 : 33 + r[32]], both32(r[2:10]), both32(r[10:18]), r[25]
                pos += n

    files: dict[str, bytes] = {}
    folders: set[str] = set()
    extents: dict[str, list[tuple[int, int]]] = {}
    dirs: dict[int, tuple[str, int, int, int]] = {}  # extent -> (path, size, parent extent, level)

    root = vd[156:190]
    root_lba, root_size = both32(root[2:10]), both32(root[10:18])
    queue = [("", root_lba, root_size, root_lba, root_size, 0)]
    while queue:
        path, lba, size, up, up_size, level = queue.pop(0)
        dirs[lba] = (path, size, up, level)
        got = list(records(lba, size))
        assert got[0][:3] == (b"\x00", lba, size), f"'.' of /{path}"
        assert got[1][:3] == (b"\x01", up, up_size), f"'..' of /{path}"
        ids = [g[0] for g in got[2:]]
        assert ids == sorted(ids), f"records of /{path} are out of order"
        for ident, at, length, flags in got[2:]:
            name = ident.decode(enc)
            if flags & 2:
                child = f"{path}/{name}" if path else name
                folders.add(child)
                queue.append((child, at, length, lba, size, level + 1))
            else:
                name = name.removesuffix(";1")
                extents.setdefault(f"{path}/{name}" if path else name, []).append((at, length))

    names = [p.lower() for p in [*folders, *extents]]
    assert len(names) == len(set(names)), "two entries of one folder have the same name"

    # Path tables: the same folders, in order of level, parent number and name, with the right parent numbers.
    pt_size = both32(vd[132:140])
    l_lba, m_lba = struct.unpack("<I", vd[140:144])[0], struct.unpack(">I", vd[148:152])[0]
    for table_lba, order in ((l_lba, "<"), (m_lba, ">")):
        data = sector(table_lba, (pt_size + S - 1) // S)[:pt_size]
        pos, rows = 0, []
        while pos < pt_size:
            n = data[pos]
            at, parent = struct.unpack(f"{order}IH", data[pos + 2 : pos + 8])
            rows.append((data[pos + 8 : pos + 8 + n], at, parent))
            pos += 8 + n + (n & 1)
        assert len(rows) == len(dirs) and rows[0] == (b"\x00", root_lba, 1)
        keys = []
        for number, (ident, at, parent) in enumerate(rows[1:], 2):
            path, _, up, level = dirs[at]
            assert rows[parent - 1][1] == up and ident.decode(enc) == path.rsplit("/", 1)[-1]
            assert parent < number
            keys.append((level, parent, ident))
        assert keys == sorted(keys), "path table out of order"

    for path, parts in extents.items():
        content = bytearray()
        for at, length in parts:
            img.seek(at * S)
            content += img.read(length)
        files[path] = bytes(content)
    return files, folders


def make_image(tmp_path: Path, inputs: list[MixtapeInputFile], zone: str = "outer", sectors: int = SECTORS) -> tuple[Path, dict]:
    iso = tmp_path / "disc.iso"
    with iso.open("wb") as f:
        f.truncate(sectors * S)
    manifest = mixtape.splice_mixtape_into_iso(iso, inputs, "TREE", zone, verify=False)
    return iso, manifest


def read_iso(iso: Path, joliet: bool = True):
    with iso.open("rb") as f:
        return read_volume(f, joliet)


def tree_input(path: str, name: str, content: bytes = b"x", **more) -> MixtapeInputFile:
    return MixtapeInputFile(folder="Extras", name=name, path=path, inline_bytes=content, size_bytes=len(content), **more)


def check_tools(iso: Path, expected: dict[str, bytes], out: Path) -> None:
    """Read the image with whatever real tools this machine has."""
    if shutil.which("isoinfo"):  # it cannot print names outside its own charsets: the ASCII ones only
        listing = subprocess.run(["isoinfo", "-J", "-f", "-i", str(iso)], capture_output=True, timeout=60, check=True).stdout
        found = {line.strip().removesuffix(";1") for line in listing.decode("latin-1").splitlines()}
        assert {f"/{p}" for p in expected if p.isascii()} <= found
    if shutil.which("xorriso"):
        dest = out / "xorriso"
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", "/", str(dest)], capture_output=True, timeout=90, check=True)
        for path, content in expected.items():
            assert (dest / path).read_bytes() == content, path
    if sevenzip := shutil.which("7z") or shutil.which("7zz"):
        dest = out / "7z"
        subprocess.run([sevenzip, "x", "-y", f"-o{dest}", str(iso)], capture_output=True, timeout=90, check=True)
        for path, content in expected.items():
            assert (dest / path).read_bytes() == content, path


# ── Paths ──────────────────────────────────────────────────────────────────────────────


def test_clean_tree_path_keeps_names():
    assert clean_tree_path("") == clean_tree_path(None) == clean_tree_path(".") == ""
    assert clean_tree_path("MyGame\\data//maps/./") == "MyGame/data/maps"
    assert clean_tree_path("My Game [v1.2]/.cache/ spaced;x ") == "My Game [v1.2]/.cache/ spaced;x "
    assert clean_tree_path("Ünï/日本") == "Ünï/日本"
    assert clean_tree_path("MyGame/VIDEO_TS") == "MyGame/VIDEO_TS"  # only the root folder is reserved


@pytest.mark.parametrize("bad", [
    "../x", "a/../b", "a/..", "/abs", "\\abs", "C:/x", "a\x00b", "a\nb", "a\x7fb", "a*b", "a?b", 'a"b', "a|b",
    "emoji/😀", "  /x", "x" * 65, "/".join("d" * 40), "/".join(["long-folder-name"] * 20),
    "VIDEO_TS", "video_ts/x", "Audio_TS",
])
def test_clean_tree_path_refuses(bad):
    with pytest.raises(ValueError):
        clean_tree_path(bad)


def test_full_path_is_limited_to_255_bytes():
    path = "/".join(["p" * 40] * 6)  # 245
    assert clean_tree_path(path, "a" * 9) == path
    with pytest.raises(ValueError):
        clean_tree_path(path, "a" * 10)


# ── The file systems ─────────────────────────────────────────────────────────────────


def test_nested_tree_reads_back(tmp_path):
    expected = {
        "MyGame/setup.exe": b"MZ" * 3000,
        "MyGame/.hidden": b"h",
        "MyGame/data/a.bin": b"a" * 5000,
        "MyGame/data/maps/level 1;final.map": b"map",
        "MyGame/data/maps/empty.dat": b"",
        "MyGame/Data2/日本語.txt": "日本".encode(),
        "MyGame/a.b/no_extension": b"n",
        "Other/readme": b"r",
    }
    deep = "Deep/" + "/".join(f"l{i:02d}" for i in range(14))  # past ISO 9660's 8 levels
    expected[f"{deep}/bottom.txt"] = b"deep"
    inputs = [tree_input(p.rsplit("/", 1)[0], p.rsplit("/", 1)[1], c) for p, c in expected.items()]
    inputs.append(MixtapeInputFile(folder="Audio", name="song.mp3", inline_bytes=b"ID3", size_bytes=3))
    expected["Audio/song.mp3"] = b"ID3"
    iso, manifest = make_image(tmp_path, inputs)

    files, folders = read_iso(iso)
    assert files == expected
    assert {"MyGame", "MyGame/data", "MyGame/data/maps", deep} <= folders
    primary, _ = read_iso(iso, joliet=False)
    assert sorted(primary.values()) == sorted(expected.values())
    assert "MYGAME/DATA/MAPS/EMPTY.DAT" in primary

    assert manifest["renamed"] == []
    assert manifest["folders"] == ["Audio", "Deep", "MyGame", "Other"]
    by_path = {f["path"]: f for f in manifest["files"]}
    assert set(by_path) == {f"/{p}" for p in expected}
    assert by_path["/MyGame/data/a.bin"]["folder"] == "MyGame/data"
    check_tools(iso, expected, tmp_path)


def test_three_thousand_files(tmp_path):
    expected = {}
    for i in range(3000):
        folder = f"Game/assets/pack{i % 7}" if i % 3 else "Game"
        expected[f"{folder}/texture_with_a_rather_long_name_number_{i:05d}.dds"] = str(i).encode()
    for i in range(40):  # many folders: path tables and a directory of folders over one sector
        expected[f"Game/levels/a_level_folder_with_a_long_name_{i:03d}/x.lvl"] = b"l"
    inputs = [tree_input(*p.rsplit("/", 1), content=c) for p, c in expected.items()]
    plan = build_iso_filesystem_plan(inputs, SECTORS, zone="outer", now_dt=NOW)
    staged = [{"folder": "Extras", "name": i.name, "path": i.path, "size_bytes": i.size_bytes} for i in inputs]
    layout = compute_mixtape_layout(staged, include_guide=False, iso_total_sectors=SECTORS)
    assert layout["metadata_sectors"] == plan["meta_sectors"]
    iso, _ = make_image(tmp_path, inputs)
    files, _ = read_iso(iso)
    assert files == expected
    check_tools(iso, expected, tmp_path)


def test_duplicates_and_long_names_are_listed_as_renamed(tmp_path):
    long = "n" * 70 + ".pak"
    inputs = [
        tree_input("Game/data", "File.bin", b"1"),
        tree_input("Game/data", "file.BIN", b"2"),
        tree_input("game/Data", "other.bin", b"3"),  # the same folders, spelled differently
        tree_input("Game", "data", b"4"),  # a file with a folder's name
        tree_input("Game", long, b"5"),
        tree_input("Game", "what?.txt", b"6"),
        tree_input("Game", "smile😀.txt", b"7"),
    ]
    iso, manifest = make_image(tmp_path, inputs)
    files, _ = read_iso(iso)
    cut = "n" * 58 + ".pak"
    assert files == {
        "Game/data/File.bin": b"1", "Game/data/file_2.BIN": b"2", "Game/data/other.bin": b"3",
        "Game/data_2": b"4", f"Game/{cut}": b"5", "Game/what_.txt": b"6", "Game/smile_.txt": b"7",
    }
    assert {(r["from"], r["to"]) for r in manifest["renamed"]} == {
        ("Game/data/file.BIN", "Game/data/file_2.BIN"),
        ("game", "Game"),
        ("game/Data", "Game/data"),
        ("Game/data", "Game/data_2"),
        (f"Game/{long}", f"Game/{cut}"),
        ("Game/what?.txt", "Game/what_.txt"),
        ("Game/smile😀.txt", "Game/smile_.txt"),
    }


def test_a_tree_shares_a_canonical_folder(tmp_path):
    inputs = [
        tree_input("audio/sfx", "boom.wav", b"b"),
        tree_input("audio", "Song.mp3", b"tree"),
        MixtapeInputFile(folder="Audio", name="song.mp3", inline_bytes=b"flat", size_bytes=4),
    ]
    iso, manifest = make_image(tmp_path, inputs)
    files, _ = read_iso(iso)
    assert files == {"Audio/song.mp3": b"flat", "Audio/Song_2.mp3": b"tree", "Audio/sfx/boom.wav": b"b"}
    assert {r["from"] for r in manifest["renamed"]} == {"audio", "audio/Song.mp3"}
    # HoloBurn's own guide joins the tree's "extras" instead of renaming the tree's folder.
    plan = build_iso_filesystem_plan(
        [tree_input("extras", "a.txt"), MixtapeInputFile(folder="Extras", name="HOLOGRAM-GUIDE.txt", inline_bytes=b"g", generated=True)],
        SECTORS, now_dt=NOW,
    )
    assert plan["folders"] == ["extras"] and plan["renamed"] == []


def test_both_rings_and_clearing_the_old_tree(tmp_path):
    inputs = [tree_input("Game", f"f{i}.bin", bytes([i + 1]) * 9000) for i in range(6)]
    iso, manifest = make_image(tmp_path, inputs, zone="both")
    assert {b["zone"] for b in manifest["bands"]} == {"outer", "inner"}
    assert len(read_iso(iso)[0]) == 6
    mixtape.splice_mixtape_into_iso(iso, [tree_input("New", "a", b"a")], "TREE", verify=False, previous=manifest)
    assert read_iso(iso)[0] == {"New/a": b"a"}
    assert bytes([3]) * 9000 not in iso.read_bytes()


def test_too_many_folders_are_refused(monkeypatch):
    monkeypatch.setattr(mixtape, "MAX_DIRECTORIES", 3)
    inputs = [tree_input("a/b/c", "x")]
    with pytest.raises(ValueError, match="Too many folders"):
        build_iso_filesystem_plan(inputs, SECTORS)
    layout = compute_mixtape_layout([{"name": "x", "path": "a/b/c", "size_bytes": 1}], iso_total_sectors=SECTORS)
    assert "Too many folders" in layout["limit_error"]


ALPHABET = ["a", "A", "b", ".", " ", "_", "?", ";", "é", "日", "😀", "-"]


def random_disc(rng: random.Random, tree: bool = True) -> list[MixtapeInputFile]:
    def word(longest: int) -> str:
        return "".join(rng.choice(ALPHABET) for _ in range(rng.choice([1, 2, 5, longest]))).strip() or "w"

    paths = [""]
    for _ in range(rng.randrange(1, 40) if tree else 0):
        parent = rng.choice(paths)
        name = "".join(c for c in word(60) if c not in "?😀")
        if name not in ("", ".", ".."):
            path = f"{parent}/{name}" if parent else name
            if len(path.encode()) < 120:
                paths.append(path)
    out = []
    for _ in range(rng.randrange(1, 250)):
        name = word(rng.choice([8, 62, 80]))
        if name in (".", ".."):
            continue
        path = rng.choice(paths)
        if path and len(f"{path}/{name}".encode()) > 255:
            continue
        folder = rng.choice(["Audio", "Extras", "Images"])
        out.append(MixtapeInputFile(folder=folder, name=name, path=path, size_bytes=rng.choice([0, 1, 4000])))
    return out


@pytest.mark.parametrize("seed", range(60))
def test_layout_metadata_is_never_less_than_the_written_disc(seed):
    rng = random.Random(seed)
    inputs = random_disc(rng, tree=bool(seed % 4))  # every fourth disc has no tree: the old estimate
    guide = rng.random() < 0.5
    staged = [{"folder": i.folder, "name": i.name, "path": i.path, "size_bytes": i.size_bytes} for i in inputs]
    layout = compute_mixtape_layout(staged, include_guide=guide, iso_total_sectors=SECTORS, zone="both")
    written = list(inputs)
    if any(not i.path and i.folder == "Audio" for i in inputs):
        written.append(MixtapeInputFile(folder="Audio", name="playlist.m3u", inline_bytes=b"p", generated=True))
    if guide:
        written.append(MixtapeInputFile(folder="Extras", name="HOLOGRAM-GUIDE.txt", inline_bytes=b"g" * 4096, generated=True))
    plan = build_iso_filesystem_plan(written, SECTORS, zone="both", now_dt=NOW)
    assert layout["metadata_sectors"] >= plan["meta_sectors"]
    # and the disc it describes is sound
    blob = io.BytesIO(plan["meta_blob"])
    read_volume(blob, True)
    read_volume(blob, False)
    assert len(plan["placed_files"]) == len(written)


def test_dvd_player_refuses_a_tree(tmp_path):
    with pytest.raises(dvd_video.DvdVideoError, match="folder tree"):
        dvd_video.build_dvd_plan(video_ts=[], inputs=[tree_input("Game", "a")], total_sectors=2_295_104)


# ── The server ──────────────────────────────────────────────────────────────────────


@pytest.fixture()
def staging():
    """An empty staging list; what was there is put back."""
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    had = set(server.MIXTAPE_FILES_DIR.iterdir())
    server._save_mixtape_staging({**before, "files": [], "zone": "outer", "dvd_player": False, "keep_originals": True, "enabled": False,
                                  "outer_max_mb": 0.0, "inner_max_mb": 0.0, "include_guide": True, "include_playlist": True})
    yield
    server._save_mixtape_staging(before)
    for p in set(server.MIXTAPE_FILES_DIR.iterdir()) - had:
        p.unlink(missing_ok=True)


def upload(files: dict[str, bytes] | list[tuple[str, bytes]], paths=..., folder=None) -> dict:
    items = list(files.items()) if isinstance(files, dict) else files
    if paths is ...:
        paths = json.dumps([p for p, _ in items])
    ups = [UploadFile(filename=p.rsplit("/", 1)[-1], file=io.BytesIO(c)) for p, c in items]
    return asyncio.run(call_endpoint(server.api_mixtape_upload_files, files=ups, paths=paths, folder=folder))


GAME = {
    "MyGame/setup.exe": b"MZ setup",
    "MyGame/data/a.bin": b"data a",
    "MyGame/data/maps/one.map": b"map one",
    "MyGame/ music .mp3": b"ID3 game",
}


def test_upload_keeps_the_tree(staging, monkeypatch):
    monkeypatch.setattr(dvd_video, "tools_available", lambda: True)
    got = upload({**GAME, "loose.txt": b"loose", "file.exe": b"exe"})
    added = {(f.get("path", ""), f["name"]): f for f in got["added"]}
    assert set(added) == {
        ("MyGame", "setup.exe"), ("MyGame/data", "a.bin"), ("MyGame/data/maps", "one.map"), ("MyGame", " music .mp3"),
        ("", "loose.txt"), ("", "file.exe"),
    }
    assert "path" not in added[("", "loose.txt")]
    assert got["layout"]["folders"]["Extras"]["count"] == 2  # a tree counts in no folder
    assert got["dvd_problem"] == dvd_video.TREE_REFUSED
    assert server._load_mixtape_staging()["files"] == got["files"]


@pytest.mark.parametrize("paths", [
    "not json", "{}", "[1]", '["a"]', '["../x", "b"]', '["/etc/passwd", "b"]', '["a/..", "b"]', '["a/", "b"]',
    '["VIDEO_TS/x", "b"]', '["a\\u0000/x", "b"]', '["ok/a", "x/' + "y" * 300 + '"]',
])
def test_a_bad_paths_list_stores_nothing(staging, paths):
    before = set(server.MIXTAPE_FILES_DIR.iterdir())
    with pytest.raises(HTTPException) as err:
        upload([("a", b"1"), ("b", b"2")], paths=paths)
    assert err.value.status_code == 400
    assert set(server.MIXTAPE_FILES_DIR.iterdir()) == before and server._load_mixtape_staging()["files"] == []


def test_edit_and_delete_a_tree(staging):
    got = upload(GAME)
    upload({"Other/x.bin": b"x", "loose.txt": b"loose"})
    ids = {f["name"]: f["id"] for f in got["added"]}

    def patch(which, **kw):
        files = asyncio.run(call_endpoint(server.api_mixtape_update_file, file_id=ids[which], **kw))["files"]
        return next(f for f in files if f["id"] == ids[which])

    assert patch("setup.exe", name="install.exe", folder="Extras")["path"] == "MyGame"  # same folder: stays
    assert patch("a.bin", path="Moved\\here")["path"] == "Moved/here"
    out = patch("a.bin", path="")
    assert "path" not in out and out["folder"] == "Extras"
    out = patch("one.map", folder="Images")
    assert "path" not in out and out["folder"] == "Images"
    with pytest.raises(HTTPException) as err:
        patch("setup.exe", path="../up")
    assert err.value.status_code == 400

    def delete(path):
        return asyncio.run(call_endpoint(server.api_mixtape_delete_tree, path=path))

    for bad, status in (("", 404), ("Nope", 404), ("MyGam", 404), ("../x", 400)):
        with pytest.raises(HTTPException) as err:
            delete(bad)
        assert err.value.status_code == status
    stored = [server.MIXTAPE_FILES_DIR / f["stored_name"] for f in server._load_mixtape_staging()["files"] if f.get("path", "").startswith("MyGame")]
    assert len(stored) == 2 and all(p.is_file() for p in stored)
    left = delete("mygame")["files"]
    assert not any(p.exists() for p in stored)
    assert sorted(f["name"] for f in left) == ["a.bin", "loose.txt", "one.map", "x.bin"]


def test_dvd_player_cannot_be_turned_on_with_a_tree(staging, monkeypatch):
    upload(GAME)
    monkeypatch.setattr(dvd_video, "tools_available", lambda: True)
    with pytest.raises(HTTPException) as err:
        asyncio.run(call_endpoint(server.api_mixtape_update_config, dvd_player=True))
    assert err.value.detail == dvd_video.TREE_REFUSED
    doc = server._load_mixtape_staging()
    server._save_mixtape_staging({**doc, "dvd_player": True})  # turned on before the tree was added
    with pytest.raises(HTTPException) as err:
        server._prepare_mixtape_splice_spec(Path("."), Path("no.iso"), "dvd-5-120mm", "h", force_enabled=True)
    assert err.value.detail == dvd_video.TREE_REFUSED
    assert asyncio.run(call_endpoint(server.api_mixtape_get_staging))["layout"]["fits"]


def test_staged_tree_is_spliced(staging, tmp_path):
    upload({**GAME, "MyGame/playlist.m3u": b"the game's own"})
    upload([("one.mp3", b"ID3 one"), ("two.mp3", b"ID3 two")], paths=None)
    iso = tmp_path / "disc.iso"
    with iso.open("wb") as f:
        f.truncate(SECTORS * S)
    spec = server._prepare_mixtape_splice_spec(tmp_path, iso, "dvd-5-120mm", "h", force_enabled=True, zone_override="inner")
    server._execute_mixtape_splice_sync(spec, lambda _m: None)
    files, _ = read_iso(iso)
    for path, content in GAME.items():
        assert files[path] == content, path
    assert files["MyGame/playlist.m3u"] == b"the game's own"
    playlist = files["Audio/playlist.m3u"].decode()
    assert "one.mp3" in playlist and "two.mp3" in playlist and "music" not in playlist
    assert "Extras/HOLOGRAM-GUIDE.txt" in files
    assert json.loads((tmp_path / "mixtape.json").read_text(encoding="utf-8"))["renamed"] == []


def test_cd_data_folder_holds_the_tree(staging, tmp_path):
    long = "L" * 62 + ".dll"
    upload({**GAME, f"MyGame/{long}": b"long", "MyGame/a;b": b"semi", "extras/notes/n.txt": b"n", "MyGame/Data/A.bin": b"dup"})
    upload([("one.mp3", b"ID3 one"), ("two.mp3", b"ID3 two")], paths=None)
    spec = server._prepare_mixtape_splice_spec(tmp_path, tmp_path / "no.iso", "dvd-5-120mm", "h", force_enabled=True)
    dest = tmp_path / "cd-data"
    count = server._stage_cd_data_dir(dest, spec, "T")
    got = {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file()}
    cut = "L" * 54 + ".dll"
    for path, content in GAME.items():
        assert got[path] == content, path
    assert got[f"MyGame/{cut}"] == b"long" and got["MyGame/a_b"] == b"semi" and got["MyGame/data/A_2.bin"] == b"dup"
    assert got["extras/notes/n.txt"] == b"n" and "extras/HOLOGRAM-GUIDE.txt" in got
    assert "music" not in got["Audio/playlist.m3u"].decode()
    assert count == len(got)
    assert {(r["from"], r["to"]) for r in spec["renamed"]} == {
        (f"MyGame/{long}", f"MyGame/{cut}"), ("MyGame/a;b", "MyGame/a_b"),
        ("MyGame/Data", "MyGame/data"), ("MyGame/Data/A.bin", "MyGame/data/A_2.bin"),
    }


# ---- the page (app/static/app.js) ----

PAGE = "\n".join(func(n) for n in ("mixtapeTrees", "renamedText", "treeBatches", "addMixtapeTree", "removeMixtapeTree",
                                   "showTreeStatus")) + block("  const filesText", ";") + block("  const TREE_JUNK", ";") + """
const mixtapeState = { files: [], uploading: false }, treeUpload = { stop: null };
const els = {};
globalThis.$ = (id) => (els[id] ??= { textContent: "", classList: { toggle() {}, add() {}, remove() {} } });
const activePresetId = () => "p", toast = () => {}, MIXTAPE_ON_TEXT = "", fmtBytes = (n) => `${n} B`;
const failReason = (e) => e.message;
const applyMixtapePayload = (d) => { mixtapeState.files = d.files; return false; };
const sent = [], deleted = [];
let answer = () => ({ ok: true });
globalThis.fetch = async (url) => { deleted.push(url); mixtapeState.files = []; return { ok: true, json: async () => ({ files: [] }) }; };
const postFormWithProgress = async (url, fd) => {
  const paths = JSON.parse(fd.get("paths"));
  sent.push(paths);
  const r = answer(sent.length);
  const files = paths.map((p) => ({ path: p.slice(0, p.lastIndexOf("/")), size_bytes: 1 }));
  return r.ok ? { ok: true, status: 200, data: { files: [...mixtapeState.files, ...files] } } : { ok: false, status: 400, data: { detail: r.detail } };
};
const picked = (n, root = "Game") => Array.from({ length: n }, (_, i) => ({ file: new File(["x"], `${i}`), path: `${root}/data/${i}` }));
const eq = (a, b) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(`${JSON.stringify(a)} is not ${JSON.stringify(b)}`); };
"""


def test_page_sends_a_big_folder_in_parts_without_junk():
    run(PAGE + """
      await addMixtapeTree([...picked(1201), { file: new File(["x"], "t"), path: "Game/Thumbs.db" }]);
      eq(sent.map((p) => p.length), [500, 500, 201]);
      eq(mixtapeTrees(mixtapeState.files), [{ root: "Game", count: 1201, bytes: 1201 }]);
      eq($("#tree-status").textContent, "Added 'Game': 1,201 files, 1201 B.");
      await addMixtapeTree(picked(1, "GAME"));  // the same folder on a disc
      eq(sent.length, 3);
      eq($("#tree-status").textContent, "'GAME' is already in the Mixtape. Remove it from the list first.");
      eq(treeBatches([{ file: { size: 6 } }, { file: { size: 6 } }, { file: { size: 1 } }], 9, 10).map((b) => b.length), [1, 2]);
    """)


def test_page_takes_a_half_uploaded_folder_out_again():
    run(PAGE + """
      answer = (n) => (n < 2 ? { ok: true } : { ok: false, detail: "The disk is full" });
      await addMixtapeTree(picked(700));
      eq(deleted, ["/api/mixtape/staging/tree?path=Game&preset=p"]);
      eq($("#tree-status").textContent, "The disk is full. Nothing was added.");
      eq(mixtapeState.uploading, false);
      answer = (n) => { treeUpload.stop.abort(); return { ok: true }; };
      await addMixtapeTree(picked(700));
      eq($("#tree-status").textContent, "Cancelled. Nothing was added.");
    """)


def test_page_shows_the_changed_names():
    run(PAGE + """
      eq(renamedText([]), "");
      eq(renamedText([{ from: "G/a", to: "G/b" }]), "This disc cannot hold one of the names in the folder: G/a becomes G/b. A game or program that looks for the old name may not start.");
      const many = Array.from({ length: 5 }, (_, i) => ({ from: `a${i}`, to: `b${i}` }));
      if (!renamedText(many).includes("5 of the names in the folder: a0 becomes b0; a1 becomes b1; a2 becomes b2; and 2 more.")) throw new Error(renamedText(many));
    """)
