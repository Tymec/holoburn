"""The other tests build many discs in one data folder. The Settings limits (Max queued jobs, Max ISO storage) would
refuse them, so the check is switched off for them (a test that wants it back uses `server.check_generation_limits.real`).
test_queue_limits.py runs the real check."""

import sys

import pytest


@pytest.fixture(autouse=True)
def _no_build_limits(request, monkeypatch):
    server = sys.modules.get("server")
    if server is not None and request.module.__name__ != "test_queue_limits":
        real = server.check_generation_limits

        def off(*args, **kwargs):
            return None

        off.real = real
        monkeypatch.setattr(server, "check_generation_limits", off)
    yield


@pytest.fixture(autouse=True)
def _own_tray_caps(request, monkeypatch, tmp_path):
    """tray_caps.json is per test: what one test records about the tray (close works, a manual override) must not
    change the eject approval rule of another. The kernel info file is a fake that says nothing (unknown)."""
    server = sys.modules.get("server")
    if server is not None:
        monkeypatch.setattr(server, "TRAY_CAPS_FILE", tmp_path / "tray_caps.json")
        import tray_caps

        monkeypatch.setattr(tray_caps, "INFO_FILE", str(tmp_path / "no-cdrom-info"))
    yield
