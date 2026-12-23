"""Audit 12-9: a cancelled AI 3D job that already reached the paid provider still brings its model into the library."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402


@pytest.fixture()
def fake(monkeypatch):
    """A provider that answers when `answer` is set, and a library that only notes what it is given."""
    answer, calls, imported = threading.Event(), [], []
    result: dict = {}

    def generate(prompt, settings, *, ref_image_bytes=None, ref_image_mime="", log_cb=None, **_):
        calls.append(prompt)
        log_cb("[ai3d] Meshy task task1 submitted: https://example/task1")
        assert answer.wait(10)
        if "error" in result:
            raise RuntimeError(result["error"])
        return b"glTF" + bytes(20), {"provider": "meshy"}

    def ingest(path, **kw):
        imported.append(kw)
        return {"id": "item1", "name": kw["name"]}

    monkeypatch.setattr(server, "generate_3d_mesh_glb", generate)
    monkeypatch.setattr(server, "_ingest_library_file", ingest)
    monkeypatch.setattr(server, "_load_settings", lambda: {"ai_enabled": True, "ai_3d_provider": "meshy"})
    return answer, calls, imported, result


async def until(cond):
    for _ in range(300):
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


async def cancelled_job(calls):
    r = await server.api_ai_generate_3d(prompt="cube", name="", tags="", ref_library_item_id=None, ref_image=None)
    job = server.JOBS[r["job_id"]]
    assert await until(lambda: calls)
    await server.cancel_job(job.id)
    # the job ends and frees the queue while the provider is still busy
    assert await until(lambda: job.finished_at is not None), "Cancel did not end the job"
    assert job.status == "cancelled"
    return job


def test_a_cancelled_job_imports_the_paid_model(fake, monkeypatch):
    answer, calls, imported, _ = fake
    monkeypatch.setattr(server, "GEN_LOCK", asyncio.Lock())

    async def run():
        job = await cancelled_job(calls)
        assert not imported and not server.GEN_LOCK.locked()
        answer.set()
        assert await until(lambda: any("Saved" in line for line in job.logs))
        assert job.meta["library_item_id"] == "item1" and job.status == "cancelled"
        return job

    asyncio.run(run())
    assert len(calls) == 1 and len(imported) == 1
    assert "cancelled" in imported[0]["notes"]


def test_a_failure_after_cancel_is_logged(fake, monkeypatch, caplog):
    answer, calls, imported, result = fake
    result["error"] = "Timed out waiting for Meshy task task1."
    monkeypatch.setattr(server, "GEN_LOCK", asyncio.Lock())

    async def run():
        job = await cancelled_job(calls)
        answer.set()
        assert await until(lambda: any("could not be fetched" in line for line in job.logs))

    asyncio.run(run())
    assert not imported and len(calls) == 1
    assert "could not be fetched afterwards: Timed out waiting for Meshy task task1." in caplog.text
