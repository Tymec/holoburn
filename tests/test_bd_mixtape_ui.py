"""The web controls of "This disc plays in a Blu-ray player"."""

import json
from pathlib import Path

from tests.jsharness import block, func, run

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
SERVER = (ROOT / "app/server.py").read_text(encoding="utf-8")

FILM = {"name": "Holiday.mkv", "duration_s": 6120, "estimated_bytes": 18_000_000_000, "room_bytes": 23_000_000_000, "zone": "outer",
        "converts": True, "reasons": ["The picture is HEVC."], "notes": ["Subtitles are not put on the disc."], "error": None,
        "movie": {"r0_mm": 35.04, "r1_mm": 58.0}, "picture": [{"r0_mm": 24.0, "r1_mm": 34.9}]}
STATE = {"bd_player": True, "bd_problem": None, "bd_movie": FILM, "hidden": False, "enabled": True, "files": [{}]}


def const(name: str) -> str:
    return block(f"const {name} = ", ";\n")


HELPERS = (const("aboutMb") + block("const filmLength = ", "\n  };\n") + const("BD_LOOKING_TEXT") + const("BD_HIDDEN_TEXT") + func("bdFilmText"))


def render(state: dict, script: str, *, disc: bool = True, setup: str = "") -> None:
    run(f"const mixtapeState = {json.dumps(state)};\n" + HELPERS + f"let bdSlow = false, bdTurningOn = false; const bdDisc = () => {json.dumps(disc)};\n"
        + func("renderMixtapeBd") + '$("#mixtape-bd-player").removeAttribute = () => {};\n' + setup + "renderMixtapeBd();\n" + script)


def test_the_switch_and_its_regions_are_on_the_page() -> None:
    assert 'role="switch" id="mixtape-bd-player" aria-describedby="mixtape-bd-help mixtape-bd-reason"' in HTML
    assert "This disc plays in a Blu-ray player" in HTML and "BD-R works best, and not every player accepts the disc." in HTML
    assert 'id="mixtape-bd-looking" role="status"' in HTML
    assert "saveMixtapeConfig({ bd_player: e.target.checked })" in JS


def test_the_texts_are_those_of_the_server() -> None:
    text = json.loads(JS.split("const BD_HIDDEN_TEXT = ")[1].split(";\n")[0])
    assert f'BD_PLAYER_HIDDEN = "{text}"' in SERVER
    from app import bd_mixtape
    assert json.loads(JS.split("const BD_ZONE_TEXT = ")[1].split(";\n")[0]) == bd_mixtape.ZONE_PROBLEM


def test_the_summary_says_size_room_conversion_and_ring() -> None:
    render(STATE, """
assert.equal($("#mixtape-bd-summary").textContent, "Holiday.mkv · 1 h 42 min");
const d = $("#mixtape-bd-details").textContent;
assert.match(d, /Estimated size about 18,000 MB, room on the disc about 23,000 MB\\./);
assert.match(d, /outer ring, from 35\\.0 to 58\\.0 mm\\. The picture goes from 24\\.0 to 34\\.9 mm\\./);
const w = $("#mixtape-bd-warnings").textContent;
assert.match(w, /can take hours/); assert.match(w, /HEVC/); assert.match(w, /Subtitles/);
assert.equal($("#mixtape-bd-options").classList.contains("hidden"), false);
assert.equal($("#mixtape-bd-looking").textContent, "");
assert.equal($("#mixtape-include-guide").disabled, true);
""")


def test_a_film_that_is_copied_and_a_film_that_does_not_fit() -> None:
    render({**STATE, "bd_movie": {**FILM, "converts": False, "notes": []}}, """
assert.match($("#mixtape-bd-details").textContent, /copied as it is/);
assert.equal($("#mixtape-bd-warnings").textContent, "");
""")
    render({**STATE, "bd_movie": {**FILM, "error": "Too large.", "movie": None, "picture": []}}, """
assert.equal($("#mixtape-bd-warnings").textContent, "Too large.");
assert.equal($("#mixtape-bd-warnings").classList.contains("is-error"), true);
""")


def test_a_slow_first_look_shows_no_stale_summary() -> None:
    render(STATE, """
assert.match($("#mixtape-bd-looking").textContent, /Looking at the film/);
assert.equal($("#mixtape-bd-options").classList.contains("hidden"), true);
""", setup="bdSlow = true;\n")


def test_why_the_option_cannot_be_used() -> None:
    render({**STATE, "bd_player": False, "bd_movie": None, "hidden": True}, """
assert.match($("#mixtape-bd-reason").textContent, /cannot run the picture through the files/);
""")
    render({**STATE, "bd_player": False, "bd_movie": None, "bd_problem": "No tsMuxeR."}, """
assert.equal($("#mixtape-bd-reason").textContent, "No tsMuxeR.");
assert.equal($("#mixtape-include-guide").disabled, false);
""")
    render({**STATE, "bd_player": False, "bd_movie": None}, """
assert.equal($("#mixtape-bd").classList.contains("hidden"), true);
""", disc=False)


def test_late_answers_are_dropped_and_newer_ones_applied() -> None:
    run("let bdAnswers = new Map(); let mixtapeSent = 3, mixtapeApplied = 0, mixtapeLoaded = false; const mixtapeState = {files: []}; const renderMixtapeUI = () => {};\n"
        + func("applyMixtapePayload") + """
applyMixtapePayload({bd_player: false, files: []}, 3);
applyMixtapePayload({bd_player: true, files: []}, 2);
assert.equal(mixtapeState.bd_player, false);
applyMixtapePayload({bd_player: true, files: []}); // an upload's answer: always the newest
assert.equal(mixtapeState.bd_player, true);
""")


def test_a_generator_form_gets_the_servers_answer_for_its_own_preset() -> None:
    run(f"const mixtapeState = {json.dumps(STATE)}; const activePresetId = () => 'dvd-5';\n" + """
const asked = [], server = {
  "cd-80": { bd_kind: null, bd_problem: "Pick a Blu-ray or DVD preset." },
  "dvd-5": { bd_kind: "avchd", bd_problem: null, bd_movie: { error: "Too large." } },
  "bdr-25": { bd_kind: "bdmv", bd_problem: null, bd_movie: { error: null } } };
const fetch = async (url) => { const id = url.split("preset=")[1]; asked.push(id); return { ok: true, json: async () => server[id] }; };
const syncGeneratorMixtapeBars = () => {};
let bdAnswers = new Map();
""" + func("bdProblemFor") + func("bdMixtapeConflict") + """
const bar = (preset) => ({ closest: () => ({ querySelector: () => ({ value: preset }) }) });
for (const id of Object.keys(server)) assert.equal(bdMixtapeConflict(bar(id)), null); // not known yet
await new Promise((r) => setTimeout(r, 5));
assert.equal(bdMixtapeConflict(bar("cd-80")), "Pick a Blu-ray or DVD preset. Turn off This disc plays in a Blu-ray player in Mixtape, or pick another preset.");
assert.equal(bdMixtapeConflict(bar("dvd-5")), "Too large.");
assert.equal(bdMixtapeConflict(bar("bdr-25")), null);
assert.equal(asked.length, 3); // each preset once
mixtapeState.bd_player = false;
assert.equal(bdMixtapeConflict(bar("cd-80")), null);
""")


def test_on_a_dvd_the_switch_says_it_is_avchd() -> None:
    script = 'assert.equal($("#mixtape-bd-dvd").classList.contains("hidden"), %s);'
    render({**STATE, "bd_kind": "avchd"}, script % "false")
    render({**STATE, "bd_kind": "bdmv"}, script % "true")
    assert "not in DVD players" in HTML


def test_an_existing_image_gets_the_option_and_says_what_it_does() -> None:
    assert 'q.set("bd_player", "true")' in JS and 'fd.append("bd_player", "true")' in JS
    assert "info?.bd_movie" in JS and "res.bd_note" in JS
    run("const escapeHtml = (s) => s;\n" + func("mixtapeFilmDialog") + func("mixtapeApplyDialog") + """
const d = mixtapeApplyDialog(false, true, 1, "outer", "35-58 mm", "", false, { name: "A.mkv", converts: true });
assert.match(d.alertHtml, /A\\.mkv.*Blu-ray movie/);
assert.match(d.details, /can take hours/);
const dvd = mixtapeApplyDialog(false, true, 1, "outer", "", "", false, { name: "A.mkv", converts: true }, "avchd");
assert.match(dvd.alertHtml, /as an AVCHD movie/);
""")


def test_the_disc_previews_say_movie() -> None:
    for text in ('"MOVIE" : lay.hidden', '"Movie" : mixtapeState.layout.hidden', 'MUSIC" : mixtapeState.bd_player ? "MOVIE"'):
        assert text in JS
