"""The player is picked for the staged files and the disc type (player_auto); the owner can override it."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import bd_mixtape  # noqa: E402
import dvd_video  # noqa: E402
import server  # noqa: E402

from tests.jsharness import func, run  # noqa: E402

JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
CD, DVD, BD = "cd-80", "dvd-5-120mm", "bdr-25-120mm"
URL = "/api/mixtape/staging/config"


@pytest.fixture()
def stage(monkeypatch):
    """`stage(names)` stages files with the default settings. The looks at songs and films are stubs: `stage.album` and
    `stage.film` are their answers."""
    state = SimpleNamespace(album={"not_songs": [], "error": None}, film={"error": None})
    monkeypatch.setattr(dvd_video, "tools_available", lambda: True)
    monkeypatch.setattr(dvd_video, "media_info", lambda path: (False, 10.0))
    monkeypatch.setattr(bd_mixtape, "tools_available", lambda: True)
    monkeypatch.setattr(server, "_cd_player_problem", lambda preset, files: None)
    monkeypatch.setattr(server, "_cd_player_album", lambda preset, files: ({}, state.album))
    monkeypatch.setattr(server, "_bd_player_problem", lambda preset, files: None)
    monkeypatch.setattr(server, "_bd_player_film", lambda *a, **kw: state.film)
    before = server._load_mixtape_staging()
    server.MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    made = []

    class Stage:
        def __call__(self, *names, tree=False, **settings):
            files = []
            for name in names:
                p = server.MIXTAPE_FILES_DIR / f"auto-{name}"
                p.write_bytes(b"x" * 40_000)
                made.append(p)
                files.append({"id": p.name, "name": name, "folder": "", "stored_name": p.name, **({"path": f"dir/{name}"} if tree else {})})
            server._save_mixtape_staging({**server._default_mixtape_staging(), "files": files, **settings})
            return server._load_mixtape_staging()

    st = Stage()
    st.state = state
    yield st
    server._save_mixtape_staging(before)
    for p in made:
        p.unlink(missing_ok=True)


@pytest.mark.parametrize("names, preset, want", [
    (["a.mp3", "b.flac"], CD, "cd_player"),
    (["a.mp3", "b.flac"], DVD, "dvd_player"),
    (["a.mp3", "note.txt"], DVD, "dvd_player"),
    (["film.mkv"], DVD, "dvd_player"),  # never AVCHD by itself
    (["film.mkv"], BD, "bd_player"),
    (["a.mp3"], BD, None),
    (["film.mkv", "note.txt"], BD, None),
    (["note.txt"], DVD, None),
    ([], DVD, None),
])
def test_the_files_and_the_disc_type_pick_the_player(stage, names, preset, want):
    player, note = server._auto_player(stage(*names), preset)
    assert player == want and note
    assert not names or note.startswith("Data disc: ") == (want is None)


@pytest.mark.parametrize("settings, preset", [
    ({"hidden": True}, DVD), ({"zone": "middle"}, DVD), ({"zone": "middle"}, BD), ({"tree": True}, DVD), ({"tree": True}, CD),
])
def test_some_settings_need_a_data_disc(stage, settings, preset):
    assert server._auto_player(stage("film.mkv", **settings), preset)[0] is None


def test_a_player_that_cannot_work_is_not_picked(stage, monkeypatch):
    stage.state.album = {"not_songs": ["note.txt"], "error": None}
    assert server._auto_player(stage("a.mp3", "note.txt"), CD)[0] is None
    stage.state.album = {"not_songs": [], "error": "Too long."}
    assert server._auto_player(stage("a.mp3"), CD) == (None, "Data disc: Too long.")
    stage.state.film = {"error": "Too big."}
    assert server._auto_player(stage("film.mkv"), BD) == (None, "Data disc: Too big.")
    monkeypatch.setattr(dvd_video, "media_info", lambda path: (False, 15 * 3600.0))  # about 3.6 GB of DVD video: hardly any picture left
    assert server._auto_player(stage("a.mp3"), DVD)[0] is None
    monkeypatch.setattr(dvd_video, "tools_available", lambda: False)
    assert server._auto_player(stage("a.mp3"), DVD) == (None, f"Data disc: {server.DVD_TOOLS_PROBLEM}")


def test_the_page_gets_the_pick_and_it_is_not_saved(stage):
    stage("a.mp3")
    got = TestClient(server.app).get("/api/mixtape/staging", params={"preset": DVD}).json()
    assert got["player_auto"] and got["dvd_player"] and got["player_note"].startswith("DVD player:")
    assert got["layout"]["dvd_video"]["files"] == 1
    assert server._load_mixtape_staging()["dvd_player"] is False
    got = TestClient(server.app).get("/api/mixtape/staging", params={"preset": BD}).json()
    assert not got["dvd_player"] and not got["bd_player"] and got["player_note"].startswith("Data disc:")


def test_a_choice_of_your_own_wins_until_automatic_is_back(stage):
    stage("a.mp3")
    client = TestClient(server.app)
    got = client.post(URL, data={"dvd_player": "false", "preset": DVD}).json()
    assert (got["player_auto"], got["dvd_player"], got["player_note"]) == (False, False, None)
    got = client.post(URL, data={"zone": "inner", "preset": DVD}).json()  # another setting leaves the choice alone
    assert (got["player_auto"], got["dvd_player"]) == (False, False)
    assert client.post(URL, data={"player_auto": "true", "dvd_player": "true", "preset": DVD}).status_code == 400
    got = client.post(URL, data={"dvd_player": "true", "preset": DVD}).json()
    assert (got["player_auto"], got["dvd_player"]) == (False, True)
    got = client.post(URL, data={"player_auto": "true", "preset": BD}).json()
    assert (got["player_auto"], got["dvd_player"]) == (True, False)
    client.post(URL, data={"player_auto": "false", "preset": DVD})
    assert client.delete("/api/mixtape/staging").json()["player_auto"] is True  # new files, new pick


def test_files_staged_before_this_existed_stay_as_they_were(stage):
    stage("a.mp3")
    raw = json.loads(server.MIXTAPE_MANIFEST_FILE.read_text(encoding="utf-8"))
    del raw["player_auto"]
    server.MIXTAPE_MANIFEST_FILE.write_text(json.dumps(raw), encoding="utf-8")
    assert server._load_mixtape_staging()["player_auto"] is False
    server.MIXTAPE_MANIFEST_FILE.write_text(json.dumps({**raw, "files": []}), encoding="utf-8")
    assert server._load_mixtape_staging()["player_auto"] is True


def test_a_build_uses_the_pick(stage, tmp_path):
    stage("a.mp3")
    spec = server._prepare_mixtape_splice_spec(tmp_path, tmp_path / "x.iso", DVD, "x", form_enabled=True)
    assert spec["dvd_player"] is True
    off = {"dvd_player": False}
    assert not server._prepare_mixtape_splice_spec(tmp_path, tmp_path / "x.iso", DVD, "x", form_enabled=True, dvd_options=off).get("dvd_player")


def test_an_automatic_pick_never_refuses_a_disc(stage):
    doc, asked = stage("a.mp3"), []

    def build(options):
        asked.append(options)
        if options.get("dvd_player"):
            raise HTTPException(status_code=409, detail="The picture is in the way.")
        return {"files": 1}

    assert server._with_auto_player(doc, DVD, {"tv": "ntsc", "bd_player": None}, build) == {"files": 1}
    assert asked == [{"tv": "ntsc", "dvd_player": True}, {"tv": "ntsc", "dvd_player": False}]


def test_the_switch_is_on_the_page():
    assert 'role="switch" id="mixtape-player-auto" aria-describedby="mixtape-player-help"' in HTML
    assert 'id="mixtape-player-pick" role="status"' in HTML
    assert 'fd.append("player_auto"' in JS and "data.player_auto" in JS and "data.player_note" in JS
    # Turned off, the picked player stays on as the owner's choice.
    assert "e.target.checked ? { player_auto: true } : picked ? { [picked]: true } : { player_auto: false }" in JS


def test_the_page_shows_the_pick_and_blocks_nothing():
    state = {"player_auto": True, "player_note": "DVD player: the files have music or video.", "dvd_player": True,
             "cd_player": True, "bd_player": True, "enabled": True, "files": [{}]}
    run(f"const mixtapeState = {json.dumps(state)};\n" + func("renderMixtapePlayer") + func("dvdMixtapeConflict")
        + func("cdMixtapeConflict") + func("bdMixtapeConflict") + """
renderMixtapePlayer();
assert.equal($("#mixtape-player-auto").checked, true);
assert.equal($("#mixtape-player-pick").textContent, mixtapeState.player_note);
for (const f of [dvdMixtapeConflict, cdMixtapeConflict, bdMixtapeConflict]) assert.equal(f({}), null);
mixtapeState.player_auto = false;
renderMixtapePlayer();
assert.equal($("#mixtape-player-auto").checked, false);
assert.equal($("#mixtape-player-pick").textContent, "");
""")
