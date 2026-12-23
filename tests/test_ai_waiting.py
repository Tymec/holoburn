"""Audit 2026-12-23, package G: waiting for a paid AI job survives a bad poll and stops when the job is cancelled."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import ai_gen  # noqa: E402

GLB = b"glTF" + bytes(20)
SETTINGS = {"ai_enabled": True, "ai_3d_provider": "meshy", "ai_3d_api_key": "k"}


@pytest.fixture()
def provider(monkeypatch):
    """Meshy behind a fake network: `answers` are the polls in order, an exception is raised."""
    answers, log = [], []
    monkeypatch.setattr(ai_gen, "_mock_mode", lambda: False)
    monkeypatch.setattr(ai_gen.time, "sleep", lambda s: None)

    def http(url, method="GET", **k):
        if method == "POST":
            return 200, {"result": "task1"}, b"", ""
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return 200, a, b"", ""

    monkeypatch.setattr(ai_gen, "_http_json", http)
    monkeypatch.setattr(ai_gen, "_download_bytes", lambda *a, **k: GLB)
    return answers, log


def test_a_failed_poll_does_not_lose_the_job(provider):
    answers, log = provider
    answers += [RuntimeError("HTTP 502 from api.meshy.ai: bad gateway"), TimeoutError("timed out"),
                RuntimeError("Network error contacting api.meshy.ai: reset"),
                {"status": "SUCCEEDED", "model_urls": {"glb": "https://example/m.glb"}}]
    assert ai_gen.generate_3d_mesh_glb("cube", SETTINGS, log_cb=log.append)[0] == GLB
    assert any("https://example/m.glb" in line for line in log)


def test_a_refused_poll_fails_at_once(provider):
    answers, _ = provider
    answers += [RuntimeError("HTTP 401 from api.meshy.ai: no")]
    with pytest.raises(RuntimeError, match="401"):
        ai_gen.generate_3d_mesh_glb("cube", SETTINGS)


def test_a_cancelled_job_stops_polling(provider):
    answers, _ = provider
    answers += [{"status": "IN_PROGRESS"}] * 3
    cancelled = iter([False, True])
    with pytest.raises(ai_gen.AICancelled, match="task1"):
        ai_gen.generate_3d_mesh_glb("cube", SETTINGS, is_cancelled=lambda: next(cancelled))
    assert len(answers) == 2


def test_a_download_is_tried_again(monkeypatch):
    calls = []

    def urlopen(req, timeout):
        calls.append(req)
        if len(calls) == 1:
            raise ConnectionResetError("reset")
        import io

        return io.BytesIO(GLB)

    monkeypatch.setattr(ai_gen, "_refuse_paid_call", lambda url: None)
    monkeypatch.setattr(ai_gen.time, "sleep", lambda s: None)
    monkeypatch.setattr(ai_gen.urllib.request, "urlopen", urlopen)
    assert ai_gen._download_bytes("https://example/m.glb") == GLB and len(calls) == 2
