"""Dockerfile pin checks (M4.6 package D)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHA = r"[0-9a-f]{40}"


def _read(name):
    return (ROOT / name).read_text()


def _ref(text, var):
    m = re.search(rf"^ARG {var}=({SHA})$", text, re.M)
    assert m, f"{var} must default to a full 40-hex SHA"
    return m.group(1)


def test_holostudio3d_pin_matches_in_both_dockerfiles():
    a, b = _read("Dockerfile"), _read("Dockerfile.worker")
    assert _ref(a, "HOLOSTUDIO3D_REF") == _ref(b, "HOLOSTUDIO3D_REF")
    for text in (a, b):
        assert "git clone" not in text.split("FROM python")[0]
        assert not re.search(r"git clone[^\n]*HoloStudio3D", text)
        assert 'rev-parse HEAD)" = "$HOLOSTUDIO3D_REF"' in text
        assert "LABEL io.holodisc.holostudio3d.ref=" in text


def test_disc_probe_pin():
    text = _read("Dockerfile")
    _ref(text, "DISC_PROBE_REF")
    assert not re.search(r"git clone[^\n]*disc-probe", text)


def test_release_notes_read_the_pin():
    assert "ARG HOLOSTUDIO3D_REF=" in _read(".github/workflows/release.yml")
    assert "build-args" not in _read(".github/workflows/release.yml")
