"""The web controls of "This disc plays in a CD player"."""

import json
import re
from pathlib import Path

from tests.jsharness import block, func, run

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")

ALBUM = {"track_count": 2, "minutes": 5.5, "picture_from_mm": 27.04, "warnings": [], "error": None, "tracks": [
    {"number": 1, "title": "<b>One</b>", "artist": "A & B", "minutes": 3.4166}, {"number": 2, "title": "Two", "artist": "", "minutes": 2.0833},
]}
STATE = {"cd_player": True, "cd_problem": None, "cd_note": "Old players note.", "audio_cd": ALBUM, "enabled": True, "files": [{}, {}],
         "layout": {"holo_band_mm": [27.14, 56.8]}}
# the harness's escapeHtml does nothing: use a real one
ESCAPE = 'const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");\n'


def const(name: str) -> str:
    return block(f"const {name} = ", ";\n")


def render(state: dict, script: str) -> None:
    run(ESCAPE + f"const mixtapeState = {json.dumps(state)};\n" + const("cdAlbumText")
        + func("renderMixtapeCd").replace("escapeHtml(", "esc(") + '$("#mixtape-cd-player").removeAttribute = () => {};\n'
        + "renderMixtapeCd();\n" + script)


def test_switch_is_off_by_default_and_points_at_its_help_and_reason():
    m = re.search(r'<input[^>]*id="mixtape-cd-player"[^>]*>', HTML)
    assert m and 'role="switch"' in m.group(0) and "checked" not in m.group(0)
    assert 'aria-describedby="mixtape-cd-help mixtape-cd-reason"' in m.group(0)
    assert "<span>This disc plays in a CD player</span>" in HTML


def test_saves_the_switch_and_reads_the_answer_back():
    assert 'fd.append("cd_player"' in JS
    for field in ("cd_player", "cd_problem", "cd_note", "audio_cd"):
        assert f"data.{field}" in JS
    assert "saveMixtapeConfig({ cd_player: e.target.checked })" in JS


def test_shows_songs_minutes_picture_and_tracks_with_titles_escaped():
    render(STATE, """
const list = $("#mixtape-cd-tracks").innerHTML;
check($("#mixtape-cd-summary").textContent === "2 songs, 6 min · picture starts at 27.1 mm", $("#mixtape-cd-summary").textContent);
check(list.includes("&lt;b>One") && !list.includes("<b>"), "title is escaped");
check(list.includes("A &amp; B") && list.includes(">3:25<") && list.includes(">2:05<"), list);
check($("#mixtape-cd-note").textContent === "Old players note.", "note");
check($("#mixtape-cd-warnings").classList.contains("hidden"), "no warnings");
""")


def test_controls_without_effect_are_off_and_come_back():
    render(STATE, """
for (const s of ["#mixtape-include-guide", "#mixtape-include-playlist", "#mixtape-volume-label"]) check($(s).disabled, s);
for (const s of ["#mixtape-zone-cards", ".mixtape-limits"]) check($(s).classList.contains("hidden"), s);
check(!$("#mixtape-cd-unused").classList.contains("hidden"), "reason shown");
mixtapeState.cd_player = false;
renderMixtapeCd();
check(!$("#mixtape-include-guide").disabled && !$("#mixtape-zone-cards").classList.contains("hidden"), "back");
check($("#mixtape-cd-options").classList.contains("hidden"), "no track list");
""")


def test_the_switch_of_the_disc_kind_is_shown_and_one_that_is_on_stays():
    run(f"""
let cd = true;
const mixtapeState = {{ cd_player: false, dvd_player: false }};
const mixtapeIsCd = () => cd, mixtapeDvdText = {{}};
{func("syncMixtapeKindText")}
const hidden = (s) => $(s).classList.contains("hidden");
syncMixtapeKindText();
check(!hidden("#mixtape-cd") && hidden("#mixtape-dvd"), "CD preset");
mixtapeState.dvd_player = true;
syncMixtapeKindText();
check(!hidden("#mixtape-dvd"), "DVD switch that is on stays");
cd = false; mixtapeState.dvd_player = false;
syncMixtapeKindText();
check(hidden("#mixtape-cd") && !hidden("#mixtape-dvd"), "DVD preset");
mixtapeState.cd_player = true;
syncMixtapeKindText();
check(!hidden("#mixtape-cd"), "CD switch that is on stays");
""")


def test_generator_bars_say_why_generating_would_be_refused():
    assert "dvdMixtapeConflict(bar) || cdMixtapeConflict(bar) ||" in JS
    run(f"""
const mixtapeState = {{ cd_player: true, cd_problem: null, audio_cd: {{ error: "Too long." }}, enabled: true, files: [] }};
const cdBandOf = (p) => (p === "cd-80" ? {{}} : null), mixtapeIsCd = () => true, activePresetId = () => "cd-80";
{func("cdMixtapeConflict")}
const bar = (preset) => ({{ closest: () => ({{ querySelector: () => ({{ value: preset }}) }}) }});
check(cdMixtapeConflict(bar("cd-80")) === "Too long.", "album error");
check(cdMixtapeConflict(bar("dvd-5-120mm")).includes("needs a CD preset"), "DVD form");
mixtapeState.cd_player = false;
check(cdMixtapeConflict(bar("cd-80")) === null, "off");
""")


def test_outputs_and_burn_dialog_name_the_audio_cd_and_cdrdao():
    run(f"""
{func("audioCdText")}
{func("burnEngineFor")}
check(audioCdText({{ audio_cd: {{ tracks: Array(12).fill({{}}), minutes: 47.6 }} }}) === "Audio CD, 12 songs, 48 min", "text");
check(audioCdText({{}}) === "", "other discs");
check(burnEngineFor("cd", true) === "cdrdao", "engine");
""")
    assert 'audio ? "cdrdao simulate" : "xorriso -dummy"' in JS
