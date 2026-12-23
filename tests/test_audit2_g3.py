"""Audit 2 (2026-12-23), package G3: depth maps, AI providers, assets in use."""

from __future__ import annotations

import asyncio
import functools
import io
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import ai_gen  # noqa: E402
import server  # noqa: E402
from test_mcp_parity import client, key, ok  # noqa: E402,F401


def _client():
    from fastapi.testclient import TestClient

    return TestClient(server.app)


def _picture(colour=(200, 30, 40), fmt="PNG"):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (16, 16), colour).save(out, fmt)
    return out.getvalue()


def _import(name: str, colour) -> str:
    fmt = "JPEG" if name.endswith(".jfif") else "PNG"
    r = _client().post("/api/library/import", files={"file": (name, _picture(colour, fmt))})
    assert r.status_code == 200, r.text
    return r.json()["item"]["id"]


@pytest.mark.parametrize("name, colour", [("depth.png", (10, 200, 30)), ("Depth.png", (10, 201, 31))])
def test_a_depth_map_never_replaces_or_deletes_the_picture(name, colour):
    c, item = _client(), _import(name, colour)
    original = c.get(f"/api/library/{item}/asset").content
    for _ in range(2):
        r = c.post(f"/api/library/{item}/depth", files={"depth_file": ("d.png", _picture((9, 9, 9)))})
        assert r.status_code == 200 and r.json()["item"]["depth_relpath"] != name
        assert c.get(f"/api/library/{item}/asset").content == original
    assert c.delete(f"/api/library/{item}/depth").status_code == 200
    assert c.get(f"/api/library/{item}/asset").content == original


def test_remove_depth_leaves_a_picture_an_older_version_overwrote():
    item = _import("depth.png", (10, 202, 32))
    server._update_library_meta(item, lambda m: m.update(depth_relpath="depth.png", has_depth=True))
    assert _client().delete(f"/api/library/{item}/depth").status_code == 200
    assert _client().get(f"/api/library/{item}/asset").status_code == 200


def test_an_estimated_map_is_not_inverted_by_an_old_tick():
    item = _import("tick.png", (10, 203, 33))
    server._update_library_meta(item, lambda m: m.update(depth_invert=True))
    assert server._record_library_depth(item, _picture(), "custom")["depth_invert"] is True
    assert server._record_library_depth(item, _picture(), "local")["depth_invert"] is False


def test_an_art_upload_called_disc_keeps_its_picture(monkeypatch):
    seen = []

    def compose(src, dst, **kw):
        seen.append((Path(src), Path(dst)))
        raise ValueError("stop here")

    monkeypatch.setattr(server.art_layout, "compose", compose)
    _client().post("/api/generate/art2d", data={"name": "g3-art", "width": "50"}, files={"image_file": ("disc.png", _picture())})
    assert seen and seen[0][0] != seen[0][1]


@pytest.mark.parametrize("status", ["queued", "running"])
def test_an_asset_a_build_needs_stays(monkeypatch, status):
    c, item = _client(), _import(f"busy-{status}.png", (11, 100, 40 if status == "queued" else 41))
    src = server._library_item_dir(item) / "files" / f"busy-{status}.png"
    job = server.Job(id="g3job", kind="hologram", title="Hologram", cmd=["engine", "--frames", f"/x/a.png,{src}"], cwd=".", status=status)
    monkeypatch.setitem(server.JOBS, job.id, job)
    server._update_library_meta(item, lambda m: m.update(kind="model", model_relpath=src.name))
    assert c.delete(f"/api/library/{item}").status_code == 409
    assert c.post(f"/api/library/{item}/optimize", json={}).status_code == 409
    assert src.is_file()
    job.status = "done"
    assert c.delete(f"/api/library/{item}").status_code == 200


def test_a_held_frame_keeps_its_places_on_the_ring(tmp_path):
    from PIL import Image

    frames = [Image.new("L", (32, 32), v) for v in (0, 0, 0, 0, 120, 240)]
    for ext in ("gif", "webp"):
        p = tmp_path / f"a.{ext}"
        frames[0].save(p, save_all=True, append_images=frames[1:], duration=125, loop=0, **({"lossless": True} if ext == "webp" else {}))
        got = server._extract_zoetrope_frames(p, [], 16)
        assert len(got) == 6, ext


def test_ai_3d_job_does_not_hold_the_build_queue():
    async def run():
        ran = []
        async with server.GEN_LOCK:  # a build is running
            job = server.Job(id="g3ai", kind="ai-3d", title="AI", cmd=[], cwd=".")
            job._py_task = lambda emit, cancelled: ran.append(True)
            await asyncio.wait_for(server._run_job_steps(job), 10)
        return ran

    assert asyncio.run(run()) == [True]


def test_jfif_is_a_jpeg_and_compound_tags_split_on_commas_only():
    item = _import("win.jfif", (12, 90, 90))
    assert server._load_library_meta(item)["asset_relpath"] == "win.jpg"
    r = _client().post("/api/library/create-compound", data={"kind": "frames", "tags": "holo art; two", "source_item_ids": f"{item},{item}"})
    assert r.status_code == 200 and r.json()["item"]["tags"] == ["holo art", "two"], r.text


def test_current_default_models():
    assert ai_gen.DEFAULT_IMAGE_MODELS["openai"] == "gpt-image-2.5-flare"
    assert ai_gen.DEFAULT_IMAGE_MODELS["gemini"] == "gemini-nano-banana-3"
    assert ai_gen.DEFAULT_MESH_MODELS == {"meshy": "latest", "replicate": "tencent/hunyuan-3d-3.6", "custom": ""}


def test_replicate_3d_inputs():
    f = ai_gen._replicate_mesh_input
    assert f("tencent/hunyuan-3d-3.6", "a fox", "", None) == {"prompt": "a fox"}
    assert f("tencent/hunyuan-3d-3.6", "a fox", "data:x", None) == {"image": "data:x"}
    assert f("firtoz/trellis:abc", "", "data:x") == {"images": ["data:x"], "generate_model": True}
    for model, uri in (("firtoz/trellis:abc", ""), ("firtoz/trellis", "data:x")):
        with pytest.raises(RuntimeError):
            f(model, "a fox", uri)


@pytest.mark.parametrize("provider", ["meshy", "replicate"])
def test_a_slow_3d_task_is_waited_for_and_then_named(monkeypatch, provider):
    now = [1000.0]
    monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
    monkeypatch.setattr(ai_gen.time, "time", lambda: now[0])
    monkeypatch.setattr(ai_gen.time, "sleep", lambda s: now.__setitem__(0, now[0] + 300))

    def answer(url, method="GET", **kw):
        if provider == "meshy":
            return 200, ({"result": "task-9"} if method == "POST" else {"status": "PENDING"}), b"", ""
        return 200, {"id": "task-9", "status": "starting", "urls": {"get": "https://api.replicate.com/v1/predictions/task-9"}}, b"", ""

    monkeypatch.setattr(ai_gen, "_http_json", answer)
    with pytest.raises(RuntimeError) as err:
        ai_gen.generate_3d_mesh_glb("a fox", {"ai_enabled": True, "ai_3d_provider": provider, "ai_3d_api_key": "k"})
    assert "task-9" in str(err.value) and "before you generate again" in str(err.value)
    assert now[0] - 1000 >= 30 * 60


@pytest.mark.parametrize("kind, answer", [
    ("art", {"ok": True, "item": {"id": "a"}, "depth_attached": False, "depth_error": "no model"}),
    ("model3d", {"ok": True, "job_id": "j1", "job": {}}),
])
def test_mcp_ai_generate_result(client, key, monkeypatch, kind, answer):  # noqa: F811
    name = "api_ai_generate_art" if kind == "art" else "api_ai_generate_3d"

    @functools.wraps(getattr(client.server, name))  # call_endpoint reads the parameters off it
    async def fake(**k):
        return answer

    monkeypatch.setattr(client.server, name, fake)
    out = ok(client, key, "ai_generate", kind=kind, prompt="a fox")["structuredContent"]
    if kind == "art":
        assert out["depth_attached"] is False and out["depth_error"] == "no model"
    else:
        assert out["job_id"] == "j1" and "item" not in out
