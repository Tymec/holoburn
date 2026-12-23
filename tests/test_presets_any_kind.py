"""Presets for any disc kind: BD-R and CD entries are listed, and a bad preset is reported instead of vanishing."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bluray  # noqa: E402
import preset_files as pf  # noqa: E402

ENGINE_SKIP = "Skipped 2 of the presets in bad.json that HoloStudio3D can't use (a: missing innerRadiusMm; c: missing innerRadiusMm)."
ENGINE_UNREADABLE = "Couldn't read the preset file broken.json ('x' is an invalid start of a value. LineNumber: 0 | BytePositionInLine: 0.)."


def dvd(pid, **over):
    return {"id": pid, "totalSectors": 100_000, "innerRadiusMm": 24.0, "outerRadiusMm": 58.0, **over}


def write(d: Path, name: str, doc) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    return p


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import server

    monkeypatch.setattr(server, "PRESETS_DIR", tmp_path / "presets")
    monkeypatch.setattr(server, "PRESET_META_FILE", tmp_path / "preset_meta.json")
    monkeypatch.setattr(server, "DISC_DEVICE", "/dev/null")
    engine = {"text": ""}

    async def fake_engine():
        return engine["text"]

    monkeypatch.setattr(server, "_engine_presets_text", fake_engine)
    with TestClient(server.app) as c:
        c.server = server
        c.engine = engine
        yield c


# ───────────────────────── engine output ─────────────────────────


def test_the_engine_skip_and_unreadable_lines_become_problems():
    got = pf.engine_problems(f"dvd-5-120mm  Standard\n{ENGINE_SKIP} {ENGINE_UNREADABLE}")
    assert [(p["file"], p["id"]) for p in got] == [("bad.json", "a"), ("bad.json", "c"), ("broken.json", None)]
    assert got[0]["reason"] == "missing innerRadiusMm"
    assert "invalid start of a value" in got[2]["reason"]


def test_a_skipped_preset_is_in_problems_and_the_good_ones_stay(client):
    d = client.server.PRESETS_DIR
    write(d, "bad.json", {"schemaVersion": 4, "dvdPresets": [dvd("a", innerRadiusMm=None), dvd("b")]})
    client.engine["text"] = f"file:bad:b  File: b\n{ENGINE_SKIP}"
    data = client.get("/api/presets").json()
    assert "file:bad:b" in {p["id"] for p in data["presets"]}
    probs = {(p["file"], p["id"]): p["reason"] for p in data["problems"]}
    assert probs[("bad.json", "a")] == "missing innerRadiusMm"
    assert ("bad.json", "c") in probs  # the engine reported it, the file lacks it: engine's report is kept
    assert len([p for p in data["problems"] if p["id"] == "a"]) == 1  # engine and own check are one entry


def test_a_file_that_cannot_be_read_or_holds_no_preset_is_reported(client):
    d = client.server.PRESETS_DIR
    write(d, "broken.json", "xx{")
    write(d, "junk.json", {"nope": 1})
    data = client.get("/api/presets").json()
    reasons = {p["file"]: p["reason"] for p in data["problems"]}
    assert "not valid JSON" in reasons["broken.json"]
    assert "no presets found" in reasons["junk.json"]


def test_no_problems_when_everything_is_fine(client):
    write(client.server.PRESETS_DIR, "ok.json", {"dvdPresets": [dvd("a")]})
    assert client.get("/api/presets").json()["problems"] == []


# ───────────────────────── BD-R and CD entries ─────────────────────────


def schema4(d: Path):
    write(d, "multi.json", {
        "schemaVersion": 4,
        "dvdPresets": [dvd("d1")],
        "bluRayPresets": [
            {"id": "bq", "displayName": "My BD-R LTH", "totalSectors": 12_000_000, "trackPitchUm": 0.32},
            {"id": "bad-bd", "totalSectors": "lots"},
        ],
        "cdPresets": [dvd("cd1", displayName="My CD-R"), {"id": "cd2"}],
    })


def test_bluray_and_cd_entries_are_listed(client):
    schema4(client.server.PRESETS_DIR)
    data = client.get("/api/presets").json()
    by = {p["id"]: p for p in data["presets"]}
    bd = by["file:multi:bq"]
    assert bd["media_type"] == "bdr" and bd["usable"] is True and bd["media_label"] == "BD-R LTH"
    assert bd["total_sectors"] == 12_000_000 and bd["track_pitch_um"] == pytest.approx(0.32)
    cd = by["file:multi:cd1"]
    assert cd["media_type"] == "cd" and cd["usable"] is True and "note" not in cd
    assert cd["track_pitch_um"] == pytest.approx(1.6) and cd["total_sectors"] == 100_000
    assert "file:multi:cd2" not in by and "file:multi:bad-bd" not in by
    probs = {p["id"]: p["reason"] for p in data["problems"]}
    assert probs["bad-bd"] == "totalSectors must be a positive number" and probs["cd2"] == "missing innerRadiusMm"


def test_a_bluray_entry_counts_as_a_bdr_preset_and_gives_its_geometry(tmp_path):
    schema4(tmp_path)
    assert bluray.is_bdr_preset("file:multi:bq", tmp_path)
    assert not bluray.is_bdr_preset("file:multi:d1", tmp_path)
    geo = bluray.load_bdr_preset_geometry("file:multi:bq", tmp_path)
    assert geo["total_sectors"] == 12_000_000
    assert not bluray.is_bdr_preset("file:../x:y", tmp_path)


def test_a_flat_cd_file_is_listed_and_a_flat_bdr_file_stays_as_before(client):
    d = client.server.PRESETS_DIR
    write(d, "my-cd.json", dict(dvd("x"), mediaType="cd", name="Flat CD"))
    write(d, "my-bdr.json", {"mediaType": "bdr", "name": "Flat BD-RE", "trackPitchUm": 0.32, "totalSectors": 12_219_392})
    by = {p["id"]: p for p in client.get("/api/presets").json()["presets"]}
    assert by["my-cd"]["usable"] is True and by["my-cd"]["media_label"] == "CD-R"
    assert by["my-bdr"]["media_type"] == "bdr" and by["my-bdr"]["media_label"] == "BD-RE"
    assert "usable" not in by["my-bdr"]  # unchanged fields for BD-R


def test_a_flat_bdr_file_with_a_wrong_number_is_a_problem(client):
    write(client.server.PRESETS_DIR, "oops.json", {"mediaType": "bdr", "trackPitchUm": "wide"})
    data = client.get("/api/presets").json()
    assert "oops" not in {p["id"] for p in data["presets"]}
    assert any(p["file"] == "oops.json" and "positive number" in p["reason"] for p in data["problems"])


# ───────────────────────── labels ─────────────────────────


@pytest.mark.parametrize(
    "pid,name,mt,label",
    [
        ("a", "Verbatim DVD-RW", "dvd", "DVD-RW"),
        ("a", "Philips DVD+RW (mine)", "dvd", "DVD+RW"),
        ("verbatim-dvd-plus-rw", "x", "dvd", "DVD+RW"),
        ("a", "DVD+R AZO", "dvd", "DVD+R"),
        ("a", "DVD-R", "dvd", "DVD-R"),
        ("a", "plain", "dvd", "DVD"),
        ("a", "Panasonic BD-RE", "bdr", "BD-RE"),
        ("bdr-lth-1", "Sony BD-R LTH", "bdr", "BD-R LTH"),
        ("bdr-25-htl", "BD-R 25GB HTL", "bdr", "BD-R"),
    ],
)
def test_media_labels(client, pid, name, mt, label):
    assert client.server._preset_media_label(pid, name, mt) == label


# ───────────────────────── upload ─────────────────────────


def upload(client, name, content, **data):
    body = content if isinstance(content, (str, bytes)) else json.dumps(content)
    return client.post("/api/presets/upload", files={"file": (name, body, "application/json")}, data=data)


def test_upload_with_nothing_usable_is_refused_and_not_saved(client):
    r = upload(client, "junk.json", {"nope": 1})
    assert r.status_code == 400 and "no presets found" in r.json()["detail"]
    r = upload(client, "bad.json", {"dvdPresets": [dvd("a", innerRadiusMm=None)]})
    assert r.status_code == 400 and "a: missing innerRadiusMm" in r.json()["detail"]
    r = upload(client, "broken.json", "xx{")
    assert r.status_code == 400 and "not valid JSON" in r.json()["detail"]
    assert not any(client.server.PRESETS_DIR.glob("*.json"))


@pytest.mark.parametrize("name, text", [
    ("bdr", '{"bluRayPresets": [{"id": "a", "trackPitchUm": 1e999}]}'),
    ("bdr-nan", '{"bluRayPresets": [{"id": "a", "totalSectors": NaN}]}'),
    ("cd", '{"cdPresets": [{"id": "a", "innerRadiusMm": 24, "outerRadiusMm": Infinity, "sectors": 1000}]}'),
    ("dvd", '{"dvdPresets": [{"id": "a", "innerRadiusMm": 24, "outerRadiusMm": 58, "totalSectors": 1' + "0" * 400 + "}]}"),
    ("flat", '{"mediaType": "bdr", "trackPitchUm": NaN}'),
    ("flat-old-names", '{"mediaType": "bdr", "track_pitch_um": 1e999}'),
    ("flat-sectors", '{"mediaType": "bdr", "total_sectors": 1e999}'),
])
def test_a_number_without_an_end_is_refused_and_never_breaks_the_list(client, name, text):
    r = upload(client, f"{name}.json", text)
    assert r.status_code == 400 and ("must be a positive number" in r.text or "is not a number" in r.text)
    assert not list(client.server.PRESETS_DIR.glob("*.json")) if client.server.PRESETS_DIR.exists() else True
    # One that is in the folder already (an older version saved it) is reported, and the rest still lists.
    write(client.server.PRESETS_DIR, f"{name}.json", text)
    write(client.server.PRESETS_DIR, "good.json", {"mediaType": "bdr", "trackPitchUm": 0.33})
    d = client.get("/api/presets")
    assert d.status_code == 200
    assert any(p["id"] == "good" for p in d.json()["presets"])
    assert any(p["file"] == f"{name}.json" for p in d.json()["problems"])


def test_upload_with_some_usable_is_saved_and_lists_the_skipped(client):
    doc = {"dvdPresets": [dvd("good"), dvd("bad", outerRadiusMm=None)], "bluRayPresets": [{"id": "bq"}], "cdPresets": [dvd("cd")]}
    r = upload(client, "mixed.json", doc, scope="shared")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["usable"] == {"dvd": 1, "bdr": 1, "cd": 1}
    assert out["skipped"] == [{"file": "mixed.json", "id": "bad", "reason": "missing outerRadiusMm"}]
    assert "1 DVD, 1 BD-R, 1 CD presets found" in out["summary"] and "1 skipped" in out["summary"]
    assert (client.server.PRESETS_DIR / "mixed.json").is_file()
    assert "file:mixed:bq" in {p["id"] for p in out["presets"]}


def test_upload_of_a_non_json_name_is_still_refused(client):
    assert upload(client, "x.txt", "{}").status_code == 400


# ───────────────────────── BD-RE in the drive ─────────────────────────


@pytest.mark.parametrize("media", ["BD-RE", "BD-R", "BD-R LTH", "BD-RE DL"])
def test_a_bluray_disc_maps_to_the_bd_preset_list(client, media):
    g = bluray.analyze_drive_media(no_disc=False, is_blank=True, media_type=media, mid="MEI/RE", free_sectors=None)
    assert g["is_bdr"] and g["burn_allowed"]
    assert client.server._snap_media_kind({"guardrail": g}) == "bdr"


def test_dvd_discs_map_to_the_dvd_list_and_cd_discs_to_the_cd_list(client):
    for media, kind in (("DVD-RW", "dvd"), ("DVD+R", "dvd"), ("CD-R", "cd"), ("CD-RW", "cd")):
        g = bluray.analyze_drive_media(no_disc=False, is_blank=True, media_type=media, mid=None, free_sectors=None)
        assert client.server._snap_media_kind({"guardrail": g}) == kind


def test_measured_dvd_export_is_not_a_problem():
    from app.preset_files import scan_document
    doc = {"preset": {"id": "discprobe-dvd-r", "totalSectors": 2295104, "innerRadiusMm": 23.98, "outerRadiusMm": 57.99}, "fit": {}, "source": {}}
    out = scan_document(doc, "CIPHER-7-DVD-RW-measured", "CIPHER-7-DVD-RW-measured.json")
    assert out["problems"] == []
    assert out["usable"]["dvd"] == 1


# ───────────────────────── measured DVD exports and long ids (issue 21) ─────────────────────────


def export(**over):
    """What `discprobe disexport --output` writes: the preset under "preset", always with the same id and name."""
    return {"preset": dvd("discprobe-dvd-r", displayName="DVD-R (drive-timing calibration)", totalSectors=2_295_104, **over), "fit": {}, "source": {}}


def test_a_measured_dvd_export_is_listed_under_its_file_name(client):
    write(client.server.PRESETS_DIR, "SPARK-5-DVD-R-measured.json", export())
    data = client.get("/api/presets").json()
    p = {p["id"]: p for p in data["presets"]}["SPARK-5-DVD-R-measured"]
    assert p["name"] == "SPARK-5-DVD-R-measured" and p["media_type"] == "dvd" and p["media_label"] == "DVD-R"
    assert p["track_pitch_um"] == pytest.approx(0.74) and p["total_sectors"] == 2_295_104
    assert p["usable"] is True and p["custom"] is True and data["problems"] == []


def test_a_measured_dvd_export_with_a_wrong_number_is_a_problem(client):
    write(client.server.PRESETS_DIR, "bad.json", export(innerRadiusMm=70.0))
    data = client.get("/api/presets").json()
    assert "bad" not in {p["id"] for p in data["presets"]}
    assert [(p["file"], p["id"]) for p in data["problems"]] == [("bad.json", "bad")]


def test_a_batch_keeps_its_measured_dvd_preset_also_after_a_rename(client, tmp_path, monkeypatch):
    srv = client.server
    monkeypatch.setattr(srv, "BATCHES_FILE", tmp_path / "batches.json")
    monkeypatch.setattr(srv, "BATCH_FILE", tmp_path / "batch.json")
    monkeypatch.setattr(srv, "_auto_backup_data", lambda *a, **k: None)
    write(srv.PRESETS_DIR, "mine.json", export())
    srv._save_batch({**srv._load_batch(), "calibrated": True, "calibrated_preset": "mine"})
    assert client.get("/api/presets").json()["calibrated_preset"] == "mine"
    r = client.post("/api/presets/rename", data={"preset_id": "mine", "new_name": "Azo Best"})
    assert r.status_code == 200, r.text
    by = {p["id"]: p for p in r.json()["presets"]}
    assert "mine" not in by and by["azo-best"]["name"] == "Azo Best"
    assert r.json()["calibrated_preset"] == "azo-best"


def test_an_id_longer_than_the_engine_column_is_listed(client):
    write(client.server.PRESETS_DIR, "verbatim-azo43538.json", {"schemaVersion": 4, "dvdPresets": [dvd("verbatim-azo43538")]})
    client.engine["text"] = (
        "dvd-5-120mm                      Standard DVD\n"
        "file:verbatim-azo43538:verbatim-azo43538 File: Verbatim  AZO 43538 (DVD-R)\n"
        "file:gone-from-the-folder-meanwhile:x1 File: Other\n"
        "Couldn't read the preset file broken.json (bad)."
    )
    by = {p["id"]: p["name"] for p in client.get("/api/presets").json()["presets"] if p["media_type"] == "dvd"}
    assert by == {
        "dvd-5-120mm": "Standard DVD",
        "file:verbatim-azo43538:verbatim-azo43538": "File: Verbatim  AZO 43538 (DVD-R)",
        "file:gone-from-the-folder-meanwhile:x1": "File: Other",
    }
