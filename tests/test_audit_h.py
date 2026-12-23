"""Audit 2026-12-23, package H: the small leftovers (docs, CI, CLI, render worker and S4 fixes)."""

import asyncio
import json
import os
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cli"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

from jsharness import JS, block, func, run  # noqa: E402


@pytest.fixture(scope="module")
def srv():
    import server

    return server


def _read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_ci_runs_tests_for_every_file_a_test_guards():
    ci = _read(".github/workflows/ci.yml")
    skip = re.search(r"grep -qE '(\^\([^']+)'", ci).group(1)
    for path in (".github/workflows/release.yml", "scripts/x.py", "docker-compose.nodrive.yaml", "THIRD-PARTY-NOTICES.md",
                 ".gitignore", "docs/bug-bash.md", "docs/specs/cd-support.md", "docs/wiki/Calibration.md"):
        assert re.search(skip, path), path
    assert not re.search(skip, "docs/wiki/Home.md")


def test_a_hyphen_tag_is_a_pre_release():
    assert "prerelease: ${{ contains(github.ref_name, '-') }}" in _read(".github/workflows/release.yml")


def test_worker_cache_folder_belongs_to_the_worker():
    assert "install -d -o worker -g worker /home/worker/.cache" in _read("Dockerfile.worker")


def test_the_worker_says_why_a_cd_is_built_on_the_server(monkeypatch):
    import render_worker as rw

    lines = []
    job = type("J", (), {"cmd": ["disc-image-studio", "cd-generate"], "emit": lambda self, s: lines.append(s)})()
    monkeypatch.setattr(rw, "worker_target", lambda settings: ("http://worker", "t" * 32))
    assert asyncio.run(rw.try_offload(job, {}, ROOT)) is None
    assert lines == ["[render worker] CD images are always built on the server"]


def test_the_cli_does_not_take_a_redirect_for_success(tmp_path, monkeypatch, capsys):
    import holoburn

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(301)
            self.send_header("Location", "https://elsewhere.example/api")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    monkeypatch.setenv("HOLOBURN_CONFIG", str(tmp_path / "config.json"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        code = holoburn.main(["--url", f"http://127.0.0.1:{httpd.server_port}", "--key", "hd_" + "x" * 43, "library", "list"])
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert code != 0 and "redirects to https://elsewhere.example/api" in capsys.readouterr().err


def test_shader_params_survive_an_infinite_cel_steps():
    import shaders

    assert shaders.clamp_shader_params({"cel_steps": float("inf")})["cel_steps"] == 0


def test_a_suggested_project_name_fits_the_name_limit(srv):
    base = "a" * 64
    assert srv._suggest_unique_slug(base, {base}) == "a" * 62 + "-2"


def test_a_full_job_queue_keeps_the_newest_status(srv):
    async def go():
        job = srv.Job(id="h", kind="x", title="x", cmd=[], cwd=".", meta={})
        q = asyncio.Queue(maxsize=1)
        q.put_nowait("old")
        job._subscribers.add(q) if hasattr(job._subscribers, "add") else job._subscribers.append(q)
        job.emit_status()
        return q.get_nowait()

    assert asyncio.run(go()) != "old"


def test_a_refused_request_also_drops_the_upload_folder(srv, tmp_path):
    out, up = tmp_path / "out", tmp_path / "up"
    token = srv._claimed_outputs.set([])
    try:
        srv._claim_output_dir(out)
        up.mkdir()
        srv._drop_on_error(up)
        assert srv._claimed_outputs.get() == [up, out]  # start_job() takes the last one as the job's output
    finally:
        srv._claimed_outputs.reset(token)


def test_an_mcp_method_that_is_not_a_string_is_refused():
    import mcp_server

    reply = asyncio.run(mcp_server.McpServer.handle_message(None, {"jsonrpc": "2.0", "id": 1, "method": 5}, None))
    assert reply["error"]["code"] == -32600


def test_the_calibration_prompt_names_the_iso_of_each_disc_kind():
    import mcp_prompts

    text = mcp_prompts._calibrate_new_spindle({})
    assert "__calibration_random_cd__" in text and "__calibration_random_bd__" in text


def test_old_burns_are_matched_by_their_output_not_by_file_name():
    import disc_id

    batches = [{"id": "b", "history": [
        {"id": "old", "iso_name": "knot.iso"},
        {"id": "linked", "iso_name": "knot.iso", "output_id": "new-folder"},
    ]}]
    assert [h["id"] for h in disc_id.history_for(batches, "NEWID222", "new-folder")] == ["linked"]


@pytest.fixture()
def client(srv):
    from fastapi.testclient import TestClient

    with TestClient(srv.app) as c:
        yield c


def test_a_preset_with_two_dots_in_its_file_name_can_be_deleted(client, srv):
    preset = {"name": "dots", "trackPitchUm": 0.74, "clv": 3.49, "innerRadiusMm": 24.0, "outerRadiusMm": 58.0, "sectors": 2298496}
    r = client.post("/api/presets/upload", files={"file": ("h..dots.json", json.dumps(preset), "application/json")})
    if r.status_code == 400 and "no preset" in r.text:
        pytest.fail(r.text)
    assert r.status_code == 200, r.text
    assert (srv.PRESETS_DIR / "h.dots.json").is_file()
    assert client.delete("/api/presets/h.dots").status_code == 200


def test_saving_settings_does_not_return_the_worker_token(client, srv):
    srv._save_settings({"render_worker_token": "s" * 32})
    try:
        r = client.post("/api/settings", data={})
        assert r.status_code == 200 and "s" * 32 not in r.text
    finally:
        srv._save_settings({"render_worker_token": ""})


def test_deleting_a_missing_profile_says_so(client, srv):
    item = next(i for i in client.get("/api/library").json()["items"])
    assert client.delete(f"/api/library/{item['id']}/profiles/nope").status_code == 404


# ───────────────────────── web UI ─────────────────────────


def test_the_ready_line_follows_the_disc_type():
    run(func("syncCalRandomStatus") + """
let calMedia = "cd";
let latestCalStatus = { random_iso_exists: true, random_iso_size: 1, random_cd_iso_exists: false };
const fmtBytes = (n) => n + " B";
$("#cal-random-status").textContent = "Ready: random.iso";
syncCalRandomStatus();
check($("#cal-random-status").textContent === "", "a CD shows no DVD file");
calMedia = "dvd"; syncCalRandomStatus();
check($("#cal-random-status").textContent === "Ready: random.iso (1 B)", "DVD shows its file");
""")
    assert "syncCalRandomStatus();" in func("applyCalMedia")


def test_a_refused_token_is_not_reported_as_saved():
    assert "if (!(await saveRenderWorkerSettings())) return;" in block('$("#btn-rw-generate").addEventListener', "loadRwSetup();")


def test_ring_room_leaves_out_the_tail_the_server_reserves():
    run(func("mixtapeRingRoom") + """
const lay = { r_inner_mm: 24, r_outer_mm: 58, total_sectors: 2000000, metadata_sectors: 0, disc_id_sectors: 16 };
const short = mixtapeRingRoom(lay, 40, 45).outer_mb;
check(mixtapeRingRoom({ ...lay, tail_sectors: 5000 }, 40, 45).outer_mb < short, "the DVD player tail takes room");
""")


def test_a_failed_change_of_a_staged_file_is_shown_and_the_list_reloaded():
    run(func("mixtapeFileFailed") + """
const toast = (m) => calls.push(m);
const loadMixtapeStaging = async () => calls.push("reload");
mixtapeFileFailed(reply({ detail: "File not found" }, 404)).then(() => check(calls.join() === "File not found,reload", calls.join()));
""")
    assert JS.count("else await mixtapeFileFailed(r);") == 2


def test_library_messages_and_slots():
    assert "showToast" not in JS  # no such function: the message was never shown
    assert "return libSaveFailed(res);" in JS and JS.count("else await libSaveFailed(res);") >= 4
    assert "clearLibrarySlot(slot)" in block("libMetaDrafts.delete(item.id);", "libState.selectedId !== item.id")
    assert "window.syncFieldResets?.();" in func("applyHologramParams")
