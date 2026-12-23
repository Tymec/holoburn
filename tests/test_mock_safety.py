"""Mock drive safety (docs/specs/mock-drive.md section 6, WP5): the mock must never burn, never move a real tray and never
change real data. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_mock_safety.py
"""

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import ai_gen  # noqa: E402
import drive_backend as db  # noqa: E402
import server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


class WrappingBackend:
    """What MockBackend.job_command() does (spec section 2): the real command line, run through mock_drive."""

    name = "mock"
    device = "mock:/dev/sr0"

    def job_command(self, kind, cmd):
        tool = "discprobe" if "discprobe" in cmd[:3] else "burner"
        return [sys.executable, "-m", f"mock_drive.{tool}", "--", *cmd]


class PlainBackend(WrappingBackend):
    """A mock that forgets to wrap: the guard must still refuse."""

    def job_command(self, kind, cmd):
        return cmd


@pytest.fixture()
def mock_env(monkeypatch):
    monkeypatch.setenv("HOLOBURN_MOCK", "1")
    monkeypatch.delenv("HOLOBURN_MOCK_AI", raising=False)


# ---- rule 1: explicit switch only ----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["true", "yes", "0", "on", "2", " 1"])
def test_other_values_refuse_to_start(tmp_path, value):
    with pytest.raises(SystemExit) as exc:
        db.startup_checks(tmp_path, env={"HOLOBURN_MOCK": value}, dev_dir=str(tmp_path / "dev"))
    assert "HOLOBURN_MOCK" in str(exc.value)


def test_unset_and_one(tmp_path):
    assert db.startup_checks(tmp_path, env={}, dev_dir=str(tmp_path / "dev")) is False
    assert db.startup_checks(tmp_path / "m", env={"HOLOBURN_MOCK": "1"}, dev_dir=str(tmp_path / "dev")) is True


# ---- rule 2: a real device in the container ------------------------------------------------------------------------


@pytest.mark.parametrize("node", ["sr0", "sr1", "sg1", "cdrom"])
def test_real_device_refuses_mock(tmp_path, node):
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / node).write_text("")
    with pytest.raises(SystemExit) as exc:
        db.startup_checks(tmp_path / "data", env={"HOLOBURN_MOCK": "1"}, dev_dir=str(dev))
    assert "a disc drive is mapped into this container" in str(exc.value)
    assert not (tmp_path / "data").exists()  # nothing was written


def test_disc_device_path_refuses_mock(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir()
    odd = tmp_path / "odd-drive"
    odd.write_text("")
    with pytest.raises(SystemExit):
        db.startup_checks(tmp_path / "data", env={"HOLOBURN_MOCK": "1", "DISC_DEVICE": str(odd)}, dev_dir=str(dev))
    # a DISC_DEVICE that does not exist (the default /dev/sr0 in a container) is fine
    assert db.startup_checks(tmp_path / "data", env={"HOLOBURN_MOCK": "1", "DISC_DEVICE": "/nope/sr0"}, dev_dir=str(dev))


def test_no_override_flag(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "sr0").write_text("")
    env = {"HOLOBURN_MOCK": "1", "HOLOBURN_MOCK_FORCE": "1", "HOLOBURN_MOCK_AI": "stub", "HOLOBURN_ALLOW_REAL": "1"}
    with pytest.raises(SystemExit):
        db.startup_checks(tmp_path / "data", env=env, dev_dir=str(dev))


# ---- rule 3: separate, marked data ---------------------------------------------------------------------------------


def test_empty_folder_gets_the_marker(tmp_path):
    data = tmp_path / "data"
    assert db.startup_checks(data, env={"HOLOBURN_MOCK": "1"}, dev_dir=str(tmp_path / "dev"))
    assert (data / db.MOCK_MARKER).exists()
    assert db.startup_checks(data, env={"HOLOBURN_MOCK": "1"}, dev_dir=str(tmp_path / "dev"))  # again: fine


@pytest.mark.parametrize("name", ["batches.json", "batch.json", "tray_caps.json", "outputs", "library", "Documents", "settings.json"])
def test_mock_refuses_unmarked_real_data(tmp_path, name):
    data = tmp_path / "data"
    data.mkdir()
    (data / name).mkdir() if "." not in name else (data / name).write_text("{}")
    with pytest.raises(SystemExit) as exc:
        db.startup_checks(data, env={"HOLOBURN_MOCK": "1"}, dev_dir=str(tmp_path / "dev"))
    assert "real data" in str(exc.value)
    assert not (data / db.MOCK_MARKER).exists()


def test_mock_state_alone_counts_as_empty(tmp_path):
    (tmp_path / "data" / "mock").mkdir(parents=True)
    assert db.startup_checks(tmp_path / "data", env={"HOLOBURN_MOCK": "1"}, dev_dir=str(tmp_path / "dev"))
    assert (tmp_path / "data" / db.MOCK_MARKER).exists()


def test_mock_accepts_marked_data_with_history(tmp_path):
    data = tmp_path / "data"
    (data / "outputs").mkdir(parents=True)
    (data / db.MOCK_MARKER).write_text("")
    assert db.startup_checks(data, env={"HOLOBURN_MOCK": "1"}, dev_dir=str(tmp_path / "dev"))


def test_real_instance_refuses_marked_data(tmp_path):
    (tmp_path / db.MOCK_MARKER).write_text("")
    with pytest.raises(SystemExit) as exc:
        db.startup_checks(tmp_path, env={}, dev_dir=str(tmp_path / "dev"))
    assert "MOCK data folder" in str(exc.value)


def test_real_instance_accepts_real_data(tmp_path):
    (tmp_path / "batches.json").write_text("{}")
    assert db.startup_checks(tmp_path, env={}, dev_dir=str(tmp_path / "dev")) is False


def test_the_app_checks_at_import():
    src = (ROOT / "app" / "drive_backend.py").read_text()
    assert 'startup_checks(os.environ.get("HOLOBURN_DATA_DIR"' in src.splitlines()[-1]


# ---- rule 4: the choke point in _run_job ---------------------------------------------------------------------------

REFUSED = [
    ["growisofs", "-Z", "/dev/sr0=/x.iso"],
    ["/usr/bin/growisofs", "-dvd-compat"],
    ["xorriso", "-as", "cdrecord", "-v", "dev=/dev/sr0", "/x.iso"],
    ["xorriso", "-outdev", "/dev/sr0", "-commit"],
    ["xorriso", "-dev", "/dev/sr0"],
    ["cdrecord", "dev=/dev/sr0", "x.iso"],
    ["wodim", "dev=/dev/sr0", "x.iso"],
    ["cdrskin", "dev=/dev/sr0", "x.iso"],
    ["eject", "/dev/sr0"],
    ["eject", "-t", "/dev/sr0"],
    ["dvd+rw-format", "-force", "/dev/sr0"],
    ["dvd+rw-mediainfo", "/dev/sr0"],
    ["dvd+rw-booktype", "/dev/sr0"],
    ["sg_raw", "/dev/sg1", "1b", "00"],
    ["sg_inq", "/dev/sg1"],
    ["discprobe", "timing", "--drive", "/dev/sr0"],
    ["discprobe", "geo", "--drive=/dev/sr0"],
    ["python3", "-m", "discprobe", "timing", "--drive", "/dev/sr0"],
    [sys.executable, "-m", "discprobe", "geo", "--drive", "/dev/sr0"],
    ["dd", "if=/dev/sr0", "of=/dev/null"],
    ["cat", "/dev/sg1"],
]
ALLOWED = [
    ["python3", "-m", "discprobe", "random", "--output", "/data/calibration/random.iso.part"],
    ["python3", "-m", "discprobe", "disexport", "--geo", "latest", "--output", "/x.json"],
    ["xorriso", "-as", "mkisofs", "-o", "/x.iso", "/data/files"],
    ["python3", "/app/geo_polyfit.py", "x"],
    ["ffmpeg", "-i", "a.mp4", "b.mp4"],
]


@pytest.mark.parametrize("cmd", REFUSED, ids=lambda c: " ".join(c)[:40])
def test_refused_in_mock_mode(mock_env, cmd):
    # xorriso -as mkisofs is not a drive command, the rest are
    with pytest.raises(RuntimeError) as exc:
        db.guarded_job_command(PlainBackend(), "burn", cmd)
    assert "[mock] refused: real burn tool" in str(exc.value)


@pytest.mark.parametrize("cmd", [c for c in REFUSED if not c[0].startswith(("python", "/"))] + ALLOWED[:0], ids=lambda c: c[0])
def test_wrapped_commands_pass(mock_env, cmd):
    argv = db.guarded_job_command(WrappingBackend(), "burn", cmd)
    assert db.is_wrapped(argv) and argv[-len(cmd):] == cmd


@pytest.mark.parametrize("cmd", ALLOWED, ids=lambda c: " ".join(c)[:40])
def test_harmless_commands_are_not_refused(mock_env, cmd):
    assert db.guarded_job_command(PlainBackend(), "calibrate-random", cmd) == cmd


def test_real_mode_never_refuses(monkeypatch):
    monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
    real = SimpleNamespace(name="real", job_command=lambda kind, cmd: cmd)
    for cmd in REFUSED:
        assert db.guarded_job_command(real, "burn", cmd) == cmd


def test_a_forged_wrapper_name_does_not_pass(mock_env):
    with pytest.raises(RuntimeError):
        db.guarded_job_command(PlainBackend(), "burn", ["growisofs", "-m", "mock_drive.burner"])
    with pytest.raises(RuntimeError):
        db.guarded_job_command(PlainBackend(), "burn", ["/tmp/python", "-m", "discprobe", "--drive", "x"])


def _run(job, backend):
    async def go():
        await server._run_job(job)

    db._backend, saved = backend, db._backend
    try:
        asyncio.run(go())
    finally:
        db._backend = saved


def test_run_job_fails_a_real_burn_before_it_starts(mock_env, tmp_path, monkeypatch):
    started = []

    async def never(*a, **kw):
        started.append(a)
        raise AssertionError("a process was started")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", never)
    job = server.Job(id="mocksafe01", kind="burn", title="t", cmd=["growisofs", "-Z", "/dev/sr0=/x.iso"], cwd=str(tmp_path),
                     uses_drive=True, meta={"dummy": True})
    server.JOBS[job.id] = job
    try:
        _run(job, PlainBackend())
    finally:
        server.JOBS.pop(job.id, None)
    assert job.status == "failed" and started == []
    assert any("[mock] refused: real burn tool" in line for line in job.logs)


def test_run_job_runs_a_wrapped_command(mock_env, tmp_path):
    class Echo(WrappingBackend):
        def job_command(self, kind, cmd):
            return [sys.executable, "-c", "print('wrapped ok')"]

        def env(self):
            return dict(os.environ)

    job = server.Job(id="mocksafe02", kind="calibrate-timing", title="t", cmd=["growisofs", "-Z", "x"], cwd=str(tmp_path),
                     uses_drive=True, meta={})
    server.JOBS[job.id] = job
    try:
        _run(job, Echo())
    finally:
        server.JOBS.pop(job.id, None)
    # The guard looked at the command the backend built, which is not a real tool: it ran.
    assert any("wrapped ok" in line for line in job.logs), job.logs


# ---- rule 4 checklist: every command the app builds for burns and calibration is wrapped ---------------------------


@pytest.fixture()
def built(monkeypatch, tmp_path):
    """Every command line burn_iso and the calibrate endpoints hand to start_job."""
    monkeypatch.setattr(server, "DISC_DEVICE", "/dev/null")
    monkeypatch.setattr(server, "CALIB_DIR", tmp_path / "calib")
    (tmp_path / "calib").mkdir()
    cmds = []

    def fake_start_job(kind, title, cmd, cwd, **kw):
        cmds.append((kind, list(cmd), kw.get("py_task")))
        return SimpleNamespace(to_dict=lambda: {"id": "j", "kind": kind}, emit=lambda *_: None)

    async def disc():
        return "MID", "dvd", False

    monkeypatch.setattr(server, "start_job", fake_start_job)
    monkeypatch.setattr(server, "_disc_in_drive_media", disc)

    async def blank_disc():
        return {"no_disc": False, "is_blank": True, "drive_model": "T", "media_type": "DVD-R", "mid": "MID",
                "guardrail": {"status": "ok", "format": "dvd"}}

    monkeypatch.setattr(server, "_probe_drive_snapshot", blank_disc)
    out = server.OUTPUTS_DIR / f"20261217-000000_mock-safety-{time.time_ns()}"
    out.mkdir(parents=True)
    (out / "disc.iso").write_bytes(b"\0" * 4096)
    (out / "meta.json").write_text(json.dumps({"name": "x", "media_type": "dvd"}))
    with TestClient(server.app) as client:
        yield client, cmds, out
    for p in out.iterdir():
        p.unlink()
    out.rmdir()


def test_every_built_command_is_wrapped(built, mock_env):
    client, cmds, out = built
    base = {"item_id": out.name, "force_override": "true"}
    for extra in (
        {},  # growisofs DVD
        {"speed": "8", "eject_after": "false"},
        {"dummy": "true"},  # xorriso -dummy
        {"dummy": "true", "eject_after": "true"},
        {"engine": "xorriso"},  # xorriso -as cdrecord
    ):
        assert client.post("/api/burn", data={**base, **extra}).status_code == 200
    assert client.post("/api/calibrate/timing").status_code == 200
    assert client.post("/api/calibrate/timing", data={"speed": "4"}).status_code == 200
    assert client.post("/api/calibrate/geo", data={"media": "dvd"}).status_code == 200
    assert client.post("/api/calibrate/geo", data={"media": "dvd", "speed": "2"}).status_code == 200
    assert client.post("/api/calibrate/random").status_code == 200
    tools = {c[1][0] for c in cmds if c[1]}
    assert {"growisofs", "xorriso", "python3"} <= tools, cmds
    for kind, cmd, _task in cmds:
        argv = db.guarded_job_command(WrappingBackend(), kind, cmd)  # raises when unwrapped
        assert db.is_wrapped(argv), (kind, cmd)
        # and the same command, unwrapped, is a refusal exactly when it touches a drive
        touches = bool(db.real_tool_reason(cmd))
        if touches:
            with pytest.raises(RuntimeError):
                db.guarded_job_command(PlainBackend(), kind, cmd)
        else:
            assert kind == "calibrate-random"
    drive_cmds = [c for c in cmds if c[0] != "calibrate-random"]
    assert len(drive_cmds) == 9 and all(db.real_tool_reason(c[1]) for c in drive_cmds)


def test_calibrate_export_commands_are_not_drive_commands(built, mock_env, tmp_path, monkeypatch):
    """calibrate-export builds `discprobe disexport` (no --drive): it needs no drive, and the polyfit run goes through
    job_command() already (server.calibrate_export)."""
    src = (ROOT / "app" / "server.py").read_text()
    assert '_drive().job_command("calibrate-polyfit"' in src
    assert db.real_tool_reason(["python3", "-m", "discprobe", "disexport", "--geo", "latest", "--output", "o.json"]) == ""


def test_no_other_exec_of_a_burn_tool_in_the_app():
    """Rule 4 relies on _run_job and the backend being the only places that start a drive tool."""
    for path in (ROOT / "app").glob("*.py"):
        if path.name in ("drive_backend.py", "bdr_calibration.py"):
            continue
        text = path.read_text()
        for tool in ("growisofs", "cdrecord", "wodim", "dvd+rw-format"):
            for line in text.splitlines():
                code = line.split("#")[0]
                if "create_subprocess_exec" in code or "subprocess.run" in code or "Popen" in code:
                    assert tool not in code, (path.name, line)


# ---- rule 6: compose file and .gitignore ---------------------------------------------------------------------------


def test_mock_compose_file():
    import yaml

    doc = yaml.safe_load((ROOT / "docker-compose.mock.yaml").read_text())
    svc = doc["services"]["holoburn-mock"]
    assert "devices" not in svc and "cap_add" not in svc and "privileged" not in svc
    assert svc["environment"]["HOLOBURN_MOCK"] == "1"
    assert svc.get("restart", "no") == "no" and svc["container_name"] == "holoburn-mock"
    assert svc["ports"] == ["8766:8765"]
    vols = svc["volumes"]
    assert vols == ["holoburn-mock-data:/data"] and "holoburn-mock-data" in doc["volumes"]
    assert "DISC_DEVICE" not in svc["environment"]
    for other in ("docker-compose.yaml", "docker-compose.nodrive.yaml"):
        o = yaml.safe_load((ROOT / other).read_text())["services"]["holoburn"]
        assert o["container_name"] != svc["container_name"]
        assert not set(o["ports"]) & set(svc["ports"])
        assert not any("holoburn-mock" in v for v in o["volumes"])


def test_gitignore_has_the_mock_data():
    lines = (ROOT / ".gitignore").read_text().splitlines()
    assert "data-mock/" in lines and ".holoburn-mock" in lines


# ---- rule 7: paid calls --------------------------------------------------------------------------------------------


def test_ai_is_off_in_mock_mode(mock_env):
    keys = {"ai_enabled": True, "ai_image_api_key": "sk-real", "ai_3d_api_key": "mk-real", "ai_image_provider": "openai"}
    summary = ai_gen.ai_status_summary(keys)
    assert summary["enabled"] is False and summary["image_configured"] is False
    with pytest.raises(RuntimeError, match=r"\[mock\]"):
        ai_gen.generate_holo_art_image("a cat", keys)
    with pytest.raises(RuntimeError, match=r"\[mock\]"):
        ai_gen.generate_3d_mesh_glb("a cat", keys)
    assert ai_gen.test_ai_configuration(keys)["enabled"] is False


def test_http_helpers_refuse_in_mock_mode(mock_env, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("network used")

    monkeypatch.setattr(ai_gen.urllib.request, "urlopen", boom)
    with pytest.raises(RuntimeError, match=r"\[mock\]"):
        ai_gen._http_json("https://api.openai.com/v1/models")
    with pytest.raises(RuntimeError, match=r"\[mock\]"):
        ai_gen._download_bytes("https://example.com/x.png")


def test_ai_stub_returns_placeholders_and_never_calls_out(mock_env, monkeypatch):
    monkeypatch.setenv("HOLOBURN_MOCK_AI", "stub")

    def boom(*a, **kw):
        raise AssertionError("network used")

    monkeypatch.setattr(ai_gen.urllib.request, "urlopen", boom)
    keys = {"ai_enabled": False, "ai_image_api_key": "", "ai_image_provider": "openai"}  # ignored in mock mode
    png, info = ai_gen.generate_holo_art_image("a cat", keys)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and info["provider"] == "stub"
    assert ai_gen.generate_holo_art_image("a cat", keys)[0] == png  # fixed
    glb, info = ai_gen.generate_3d_mesh_glb("a cat", keys)
    assert glb[:4] == b"glTF" and int.from_bytes(glb[8:12], "little") == len(glb) and info["provider"] == "stub"
    assert ai_gen.ai_status_summary(keys)["enabled"] is True
    assert ai_gen.test_ai_configuration(keys)["enabled"] is True


def test_ai_unchanged_without_mock(monkeypatch):
    monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
    monkeypatch.setenv("HOLOBURN_MOCK_AI", "stub")  # the stub switch alone does nothing
    with pytest.raises(RuntimeError, match="disabled"):
        ai_gen.generate_holo_art_image("a cat", {"ai_enabled": False})
    assert ai_gen.ai_status_summary({"ai_enabled": True, "ai_image_api_key": "k"})["image_configured"] is True


# ---- the MOCK flag -------------------------------------------------------------------------------------------------


def test_settings_carry_the_mock_flag(monkeypatch):
    with TestClient(server.app) as client:
        monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
        assert "mock" not in client.get("/api/settings").json()
        monkeypatch.setenv("HOLOBURN_MOCK", "1")
        assert client.get("/api/settings").json()["mock"] is True


def test_set_backend_never_installs_a_real_backend_in_mock_mode(mock_env, monkeypatch, tmp_path):
    monkeypatch.setattr(db, "_backend", db._backend)
    monkeypatch.setenv("HOLOBURN_DATA_DIR", str(tmp_path))
    db.set_backend(db.RealBackend(lambda: "/dev/sr0"))  # the mock replaces it: never goes real
    assert db.get_backend().name == "mock"
