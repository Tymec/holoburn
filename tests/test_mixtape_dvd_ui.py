"""The web controls of "Also play in a DVD player" (docs/specs/dvd-player-mixtape.md, "For the UI task")."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")


def test_switch_is_off_by_default_and_points_at_its_help_and_reason():
    m = re.search(r'<input[^>]*id="mixtape-dvd-player"[^>]*>', HTML)
    assert m and 'role="switch"' in m.group(0) and "checked" not in m.group(0)
    assert 'aria-describedby="mixtape-dvd-help mixtape-dvd-reason"' in m.group(0)
    assert re.search(r'class="mixtape-dvd-options hidden"', HTML)


def test_options_and_honest_note_are_there():
    for part in ('id="mixtape-dvd-tv"', 'value="pal"', 'value="ntsc"', 'id="mixtape-dvd-aspect"', 'value="16:9"', 'value="4:3"',
                 "Keep the original files too", "Not tried in a real DVD player yet. Converting takes time"):
        assert part in HTML


def test_saves_all_four_settings_and_reads_them_back():
    for field in ("dvd_player", "tv", "aspect", "keep_originals"):
        assert f'fd.append("{field}"' in JS
        assert f"data.{field}" in JS
    assert "data.dvd_problem" in JS


def test_a_refused_switch_stays_focusable_and_cannot_be_turned_on():
    assert 'toggle.setAttribute("aria-disabled", "true")' in JS
    assert 'if (problem && !on)' in JS  # already on: it can still be turned off
    assert 'if (e.target.getAttribute("aria-disabled") === "true") e.preventDefault();' in JS


def test_generator_bars_say_why_generating_would_be_refused():
    assert "const conflict = dvdMixtapeConflict(bar) ||" in JS
    assert "Turn off Also play in a DVD player in Mixtape" in JS


def test_estimated_size_and_unreadable_files_are_shown():
    for part in ('id="mixtape-kpi-dvd"', 'id="mixtape-dvd-files"'):
        assert part in HTML
    assert "about ${" in JS and "dvdUnreadableText" in JS
