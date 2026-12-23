"""Mixtape staging and CD staging: no original is written over, nothing staged is silently lost, and the Blu-ray and DVD
geometry comes from the preset loaders. No drive, disc or network."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import dvd_video  # noqa: E402
import server  # noqa: E402
from mixtape import disc_geometry_for_preset  # noqa: E402

APP_JS = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def staging_kept():
    """The staging manifest and its files are put back afterwards."""
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    had = set(server.MIXTAPE_FILES_DIR.iterdir())
    server._save_mixtape_staging({**before, "files": [], "zone": "inner", "dvd_player": False, "keep_originals": True,
                                  "outer_max_mb": 0.0, "inner_max_mb": 0.0, "include_guide": True, "include_playlist": True})
    yield
    server._save_mixtape_staging(before)
    for p in set(server.MIXTAPE_FILES_DIR.iterdir()) - had:
        p.unlink(missing_ok=True)


def entry(tmp_path, name, folder="Audio", content=b"x"):
    p = tmp_path / f"{uuid.uuid4().hex}.bin"
    p.write_bytes(content)
    return {"id": p.stem, "name": name, "folder": folder, "source_path": str(p), "size_bytes": len(content)}


def test_cd_stage_never_writes_onto_a_staged_original(tmp_path):
    files = [
        entry(tmp_path, "song.mp3", content=b"first"),
        entry(tmp_path, "SONG.mp3", content=b"second"),
        entry(tmp_path, "playlist.m3u", content=b"own playlist"),
        entry(tmp_path, "HOLOGRAM-GUIDE.txt", folder="Extras", content=b"own guide"),
        entry(tmp_path, "..", folder="Documents", content=b"dots"),
    ]
    dest = tmp_path / "cd-data"
    spec = {"files": files, "out_dir": str(tmp_path), "include_playlist": True, "include_guide": True, "volume_label": "T", "zone": "inner"}
    server._stage_cd_data_dir(dest, spec, "T")
    assert [Path(f["source_path"]).read_bytes() for f in files] == [b"first", b"second", b"own playlist", b"own guide", b"dots"]
    assert (dest / "Audio" / "song.mp3").read_bytes() == b"first"
    assert (dest / "Audio" / "SONG_2.mp3").read_bytes() == b"second"
    assert (dest / "Audio" / "playlist.m3u").read_bytes() == b"own playlist"
    assert (dest / "Extras" / "HOLOGRAM-GUIDE.txt").read_bytes() == b"own guide"
    assert "2. SONG_2" in (dest / "Extras" / "HOLOGRAM-GUIDE_2.txt").read_text(encoding="utf-8")
    assert not (tmp_path / "file").exists() and len(list((dest / "Documents").iterdir())) == 1


def test_a_removed_file_stops_the_build(tmp_path):
    gone = entry(tmp_path, "gone.mp3")
    Path(gone["source_path"]).unlink()
    spec = {"files": [gone], "include_playlist": False, "include_guide": False, "volume_label": "T", "zone": "inner"}
    with pytest.raises(HTTPException) as e:
        server._stage_cd_data_dir(tmp_path / "cd", spec, "T")
    assert "gone.mp3" in e.value.detail
    base = tmp_path / "base.iso"
    base.write_bytes(b"\0" * 4096)
    spec = {**spec, "out_dir": str(tmp_path / "out"), "out_iso": str(tmp_path / "out" / "o.iso"), "copy_from_iso": str(base)}
    with pytest.raises(RuntimeError, match="gone.mp3"):
        server._execute_mixtape_splice_sync(spec, lambda *_: None)
    assert not (tmp_path / "out").exists()  # refused before the image was copied


def test_playlist_uses_the_names_on_the_disc(tmp_path, monkeypatch):
    seen: dict[str, bytes] = {}

    def fake_splice(**kw):
        seen.update({f"{i.folder}/{i.name}": i.inline_bytes for i in kw["inputs"] if i.inline_bytes})
        return {"volume_label": "T", "zone": "inner", "file_count": 0, "data_bytes": 0, "data_band_mm": [0, 0],
                "holo_band_mm": [0, 0], "verified": True}

    monkeypatch.setattr(server, "splice_mixtape_into_iso", fake_splice)
    spec = {
        "files": [entry(tmp_path, "a?.mp3"), entry(tmp_path, "a*.mp3"), entry(tmp_path, "#1.mp3")],
        "out_dir": str(tmp_path), "out_iso": str(tmp_path / "o.iso"), "preset": "dvd-5-120mm", "zone": "inner",
        "volume_label": "T", "include_guide": True, "include_playlist": True,
    }
    server._execute_mixtape_splice_sync(spec, lambda *_: None)
    used: set[str] = set()
    on_disc = [server._sanitize_joliet_name(n, used=used) for n in ("a?.mp3", "a*.mp3", "#1.mp3")]
    lines = seen["Audio/playlist.m3u"].decode().splitlines()[1:]
    assert sorted(lines) == sorted("./" + n if n.startswith("#") else n for n in on_disc)
    assert all(n in seen["Extras/HOLOGRAM-GUIDE.txt"].decode() for n in map(lambda n: Path(n).stem, on_disc))


class Upload:
    def __init__(self, name, content=b"abc", during=None, fail=False):
        self.filename, self._chunks, self.during, self.fail = name, [content], during, fail

    async def read(self, _n):
        if self.during:
            self.during()
            self.during = None
        if self.fail:
            raise OSError("connection lost")
        return self._chunks.pop() if self._chunks else b""


def test_upload_keeps_changes_made_while_it_ran():
    def other_request():
        doc = server._load_mixtape_staging()
        server._stage_entry(doc, name="other.mp3", fid="other", stored_name="other.mp3", size=1)
        (server.MIXTAPE_FILES_DIR / "other.mp3").write_bytes(b"o")
        server._save_mixtape_staging({**doc, "zone": "both"})

    asyncio.run(server.api_mixtape_upload_files(files=[Upload("mine.mp3", during=other_request)], folder=None, preset="dvd-5-120mm"))
    doc = server._load_mixtape_staging()
    assert sorted(f["name"] for f in doc["files"]) == ["mine.mp3", "other.mp3"] and doc["zone"] == "both"


def test_failed_upload_leaves_no_files():
    before = set(server.MIXTAPE_FILES_DIR.iterdir())
    with pytest.raises(OSError):
        asyncio.run(server.api_mixtape_upload_files(files=[Upload("a.mp3"), Upload("b.mp3", fail=True)], folder=None, preset="dvd-5-120mm"))
    assert set(server.MIXTAPE_FILES_DIR.iterdir()) == before and not server._load_mixtape_staging()["files"]


def test_manifest_is_replaced_not_rewritten(monkeypatch):
    def boom(*_):
        raise OSError("disk full")

    before = server.MIXTAPE_MANIFEST_FILE.read_bytes()
    doc = {**server._load_mixtape_staging(), "zone": "both"}
    with monkeypatch.context() as m, pytest.raises(OSError):
        m.setattr(server.os, "replace", boom)
        server._save_mixtape_staging(doc)
    assert server.MIXTAPE_MANIFEST_FILE.read_bytes() == before


def test_room_left_counts_the_dvd_video(monkeypatch):
    monkeypatch.setattr(dvd_video, "estimate_bytes", lambda media, **_: int(sum(s for _v, s in media) * 1_000_000))
    monkeypatch.setattr(server, "_dvd_problem", lambda *a: None)
    plain = server._mixtape_free_bytes("dvd-5-120mm", (True, 100.0))
    server._save_mixtape_staging({**server._load_mixtape_staging(), "dvd_player": True})
    assert plain - server._mixtape_free_bytes("dvd-5-120mm", (True, 100.0)) >= 100_000_000
    server._save_mixtape_staging({**server._load_mixtape_staging(), "inner_max_mb": 50.0})
    assert server._mixtape_free_bytes("dvd-5-120mm", (True, 100.0)) == 0  # the video alone is over the ring limit


def test_small_bd_image_refuses_an_outer_ring(tmp_path):
    server._save_mixtape_staging({**server._load_mixtape_staging(), "zone": "outer"})
    iso = tmp_path / "compact.iso"
    with iso.open("wb") as f:
        f.truncate(200_000 * 2048)
    with pytest.raises(HTTPException) as e:
        server._prepare_mixtape_splice_spec(tmp_path, iso, "bdr-25-htl", "x", force_enabled=True)
    assert e.value.status_code == 400 and "smaller than a full disc" in e.value.detail
    assert server._prepare_mixtape_splice_spec(tmp_path, iso, "bdr-25-htl", "x", force_enabled=True, zone_override="inner")


def test_bd_test_disc_with_an_outer_ring_is_refused():
    from fastapi.testclient import TestClient

    server._save_mixtape_staging({**server._load_mixtape_staging(), "zone": "outer"})
    with TestClient(server.app) as c:
        r = c.post("/api/generate/hologram", data={"mode": "test-patches", "preset": "bdr-25-htl", "mixtape_enabled": "true"})
    assert r.status_code == 400 and "Full 25 GB Disc" in r.json()["detail"], r.text


def test_geometry_comes_from_the_preset_loaders(tmp_path):
    ba5 = disc_geometry_for_preset("bdr-25-cmcmag-ba5")
    loaded = server.load_bdr_preset_geometry("bdr-25-cmcmag-ba5", server.PRESETS_DIR)
    assert (ba5["r_inner_mm"], ba5["r_outer_mm"], ba5["total_sectors"]) == (loaded["r_inner_mm"], loaded["r_outer_mm"], loaded["total_sectors"])
    assert ba5["r_inner_mm"] != 24.0 and ba5["media_type"] == "bdr"
    (tmp_path / "mine.json").write_text(json.dumps({"dvdPresets": [{"id": "a", "innerRadiusMm": 23.5, "outerRadiusMm": 57.5, "totalSectors": 2_000_000}]}))
    (tmp_path / "measured.json").write_text(json.dumps({"preset": {"innerRadiusMm": 23.8, "outerRadiusMm": 57.9, "totalSectors": 2_100_000}}))
    for pid, ri in (("file:mine:a", 23.5), ("measured", 23.8)):
        assert disc_geometry_for_preset(pid, tmp_path)["r_inner_mm"] == ri, pid


def test_js_bar_keeps_the_choice_and_rings_follow_the_form():
    assert "if (conflict) mixtapeGenEnabled[key] = false" not in APP_JS
    assert "const on = !conflict && mixtapeGenEnabled[key];" in APP_JS
    assert "window.followFormPreset?.(tabName)" in APP_JS
    assert '$(`#form-${tab}`)?.querySelector(\'[name="preset"]\')?.addEventListener("change", () => followFormPreset(tab));' in APP_JS
    assert APP_JS.count("setFormPreset(form, proj.preset);") == 3
    assert 'if (k === "preset") { setFormPreset(form, v); return; }' in APP_JS
    assert "Mixtape files exceed disc capacity." not in APP_JS and "~4.4 GiB" not in APP_JS.split("function mixtapeApplyDialog")[1][:900]
    assert "mixtapeBandText(mixtapeBands(info))" in APP_JS
