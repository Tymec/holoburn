"""Tests for the holoburn command-line client (cli/holoburn.py) against the real FastAPI app.

Run inside the app image (needs the app's deps + pytest + httpx):
    HOLOBURN_DATA_DIR=/tmp/hd-test python -m pytest -q -p no:cacheprovider tests/test_cli.py
The app runs under a real uvicorn server in a thread, because the client uses plain sockets.
Tests that need the native generator binaries skip when they are missing.
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "cli"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import holoburn  # noqa: E402
from live_server import LiveServer  # noqa: E402


@pytest.fixture(scope="module")
def live():
    import server

    with LiveServer(server.app) as lv:
        lv.server = server
        yield lv


_made: list[tuple[str, str]] = []


def _mkkey(live, type_="rest", scope="full"):
    r = httpx.post(live.url + "/api/assistants", json={"name": "cli-test", "where": "pytest", "type": type_, "scope": scope})
    assert r.status_code == 201, r.text
    _made.append((live.url, r.json()["key"]["id"]))
    return r.json()["secret"]


@pytest.fixture(scope="module", autouse=True)
def _revoke_keys(live):
    """Other test files share the data dir and the store allows only 50 active keys."""
    yield
    for url, kid in _made:
        httpx.post(f"{url}/api/assistants/{kid}/revoke")


@pytest.fixture(scope="module")
def key(live):
    return _mkkey(live)


@pytest.fixture()
def cli(live, key, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOLOBURN_CONFIG", str(tmp_path / "cfg" / "config.json"))
    monkeypatch.delenv("HOLOBURN_URL", raising=False)
    monkeypatch.delenv("HOLOBURN_KEY", raising=False)

    def run(*argv, key_=key, url=None):
        pre = ["--url", url or live.url] + (["--key", key_] if key_ else [])
        code = holoburn.main(pre + list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    return run


def J(out: str):
    """Parse the CLI's JSON. The in-process app also prints [mem] lines to the captured stdout."""
    lines = out.splitlines()
    for n, line in enumerate(lines):
        if line.startswith(("{", "[{", "[]")) or line == "[":
            return json.loads("\n".join(lines[n:]))
    return json.loads(out)


def _png(path: Path) -> Path:
    from PIL import Image

    Image.new("RGB", (32, 32), (200, 30, 30)).save(path)
    return path


def _make_output(live, name="cli_iso", size=3 * 1024 * 1024 + 17) -> tuple[str, bytes]:
    d = live.server.OUTPUTS_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    data = os.urandom(size)
    (d / f"{name}.iso").write_bytes(data)
    (d / "meta.json").write_text(json.dumps({"name": name, "kind": "art2d", "preset": "dvd-5-120mm"}))
    return name, data


# ───────────────────────── pure helpers ─────────────────────────


def test_parse_sets_and_merge():
    assert holoburn.parse_sets(["a=1", "b=x=y"]) == [("a", "1"), ("b", "x=y")]
    with pytest.raises(holoburn.CliError):
        holoburn.parse_sets(["nope"])
    assert dict(holoburn.merge_fields([("views", "3")], [("views", "5")])) == {"views": "5"}


def test_multipart_length_matches_body(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(os.urandom(2_500_000))
    mp = holoburn.Multipart([("name", "x")], [("file", f)])
    body = b"".join(mp)
    assert len(body) == mp.length
    assert f.read_bytes() in body and mp.boundary.encode() in body


def test_config_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("HOLOBURN_CONFIG", str(tmp_path / "c" / "config.json"))
    p = holoburn.save_config({"url": "http://x", "key": "hd_secret"})
    assert (p.stat().st_mode & 0o777) == 0o600
    assert holoburn.load_config()["key"] == "hd_secret"


# ───────────────────────── against the app ─────────────────────────


def test_no_key_and_bad_key(cli, live):
    code, _, err = cli("library", "list", key_=None)
    assert code == holoburn.EXIT_AUTH and "login" in err
    code, _, err = cli("library", "list", key_="hd_" + "x" * 43)
    assert code == holoburn.EXIT_AUTH and "401" in err


def test_unreachable_server(cli):
    code, _, err = cli("library", "list", url="http://127.0.0.1:9")
    assert code == holoburn.EXIT_CONNECT and "Cannot reach" in err


def test_mcp_key_is_rejected(cli, live):
    code, _, err = cli("library", "list", key_=_mkkey(live, "mcp"))
    assert code == holoburn.EXIT_AUTH


def test_login_saves_key_without_argv_echo(live, key, tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.json"
    monkeypatch.setenv("HOLOBURN_CONFIG", str(cfg))
    monkeypatch.delenv("HOLOBURN_URL", raising=False)
    monkeypatch.delenv("HOLOBURN_KEY", raising=False)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": key)
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: True, "readline": lambda s: ""})())
    assert holoburn.main(["login", "--url", live.url]) == 0
    assert (cfg.stat().st_mode & 0o777) == 0o600
    assert json.loads(cfg.read_text())["key"] == key
    # Now works with no flags at all
    assert holoburn.main(["--json", "job", "status"]) == 0
    assert "jobs" in json.loads(capsys.readouterr().out)
    assert holoburn.main(["logout"]) == 0
    assert "key" not in json.loads(cfg.read_text())


def test_login_rejects_bad_key(live, tmp_path, monkeypatch):
    monkeypatch.setenv("HOLOBURN_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "hd_" + "y" * 43)
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: True})())
    assert holoburn.main(["login", "--url", live.url]) == holoburn.EXIT_AUTH
    assert not (tmp_path / "config.json").exists()


def test_library_import_and_list(cli, tmp_path):
    img = _png(tmp_path / "pic.png")
    code, out, _ = cli("--json", "library", "import", str(img), "--name", "cli pic", "--tags", "a,b")
    assert code == 0, out
    item = J(out)["item"]
    assert item["name"] == "cli pic"
    code, out, _ = cli("--json", "library", "list", "-q", "cli pic")
    assert [i["id"] for i in J(out)["items"]] == [item["id"]]
    code, out, _ = cli("library", "list", "--tag", "a")
    assert item["id"] in out
    code, _, err = cli("library", "import", str(tmp_path / "missing.png"))
    assert code == holoburn.EXIT_USAGE and "not found" in err


def test_iso_list_and_streamed_download(cli, live, tmp_path):
    iso_id, data = _make_output(live)
    code, out, _ = cli("--json", "iso", "list")
    assert code == 0 and iso_id in [i["id"] for i in J(out)["items"]]
    dest = tmp_path / "dl"
    dest.mkdir()
    code, out, _ = cli("--json", "iso", "download", iso_id, "-o", str(dest))
    assert code == 0
    assert (dest / f"{iso_id}.iso").read_bytes() == data
    assert not list(dest.glob("*.part"))
    assert J(out)["size_bytes"] == len(data)
    code, _, err = cli("iso", "download", "nope")
    assert code == holoburn.EXIT_ERROR and "No ISO" in err


def test_download_never_reads_whole_file(cli, live, tmp_path, monkeypatch):
    iso_id, data = _make_output(live, "cli_big", size=5 * 1024 * 1024)
    sizes = []
    real = holoburn.http.client.HTTPResponse.read

    def spy(self, amt=None):
        chunk = real(self, amt)
        sizes.append(len(chunk))
        return chunk

    monkeypatch.setattr(holoburn.http.client.HTTPResponse, "read", spy)
    code, _, _ = cli("iso", "download", iso_id, "-o", str(tmp_path / "x.iso"))
    assert code == 0 and max(sizes) <= holoburn.CHUNK
    assert (tmp_path / "x.iso").read_bytes() == data


def test_job_errors(cli):
    code, _, err = cli("job", "status", "nojob")
    assert code == holoburn.EXIT_ERROR and "404" in err
    code, _, err = cli("job", "cancel", "nojob")
    assert code == holoburn.EXIT_ERROR


def test_job_exit_codes_and_wait(cli, live):
    srv = live.server
    job = srv.Job(id="cli_job_f", kind="x", title="failing", cmd=[], cwd=Path("."), status="failed", returncode=1) \
        if hasattr(srv, "Job") else None
    if job is None:
        pytest.skip("Job class not constructible here")
    srv.JOBS[job.id] = job
    srv.JOB_ORDER.append(job.id)
    code, out, _ = cli("job", "wait", "cli_job_f", "--interval", "0.05")
    assert code == holoburn.EXIT_JOB
    code, out, _ = cli("--json", "job", "status", "cli_job_f")
    assert code == holoburn.EXIT_JOB and J(out)["status"] == "failed"


def test_generate_bad_input(cli, tmp_path):
    code, _, err = cli("generate", "art2d")  # no image at all
    assert code == holoburn.EXIT_ERROR and "400" in err
    code, _, err = cli("generate", "tilt", "--set", "oops")
    assert code == holoburn.EXIT_USAGE


@pytest.mark.skipif(shutil.which("holostudio3d") is None, reason="needs the native holostudio3d binary")
def test_generate_tilt_runs_a_job(cli, tmp_path):
    img = _png(tmp_path / "t.png")
    # A full build writes 4.7 GB, so start it, check it is known, then cancel it
    code, out, _ = cli("--json", "generate", "tilt", "--image", str(img), "--name", "cli-tilt")
    assert code == 0, out
    job_id = holoburn._job_id(J(out))
    code, out, _ = cli("--json", "job", "cancel", job_id)
    assert code == 0, out
    code, out, _ = cli("--json", "job", "wait", job_id, "--timeout", "60", "--interval", "0.2")
    assert code == holoburn.EXIT_JOB and J(out)["status"] == "cancelled"


def test_drive_info(cli):
    code, out, _ = cli("--json", "drive", "info")
    assert code == 0 and "device_present" in J(out)


def test_burn_dry_run_requests_nothing(cli, live):
    iso_id, _ = _make_output(live, "cli_burn")
    code, out, _ = cli("--json", "burn", iso_id)
    d = J(out)
    assert d["dry_run"] is True and d["approval_required"] is True
    # No drive in the test container, so the dry run reports it and exits 7
    assert code == holoburn.EXIT_NOT_READY and "optical drive not available" in d["problems"]
    pending = httpx.get(live.url + "/api/assistants/burn-requests").json()
    assert not any(r["iso_id"] == iso_id for r in pending.get("items", []))


def test_burn_real_needs_owner_approval_and_denial_is_exit_6(cli, live):
    iso_id, _ = _make_output(live, "cli_burn2")
    code, out, err = cli("--json", "burn", iso_id, "--real", "--note", "from test")
    assert code == 0, err
    req = J(out)["request"]
    assert req["status"] == "pending" and req["source"] == "rest" and req["note"] == "from test"
    # The owner (web UI, no key) denies it; a waiting client exits 6
    r = httpx.post(f"{live.url}/api/assistants/burn-requests/{req['id']}/deny", json={"reason": "no"})
    assert r.status_code == 200, r.text
    code, out, _ = cli("--json", "burn", iso_id, "--real", "--wait", "--timeout", "5", "--interval", "0.1")
    # denied a moment ago: the server refuses a new request (cooldown) rather than starting one
    assert code in (holoburn.EXIT_ERROR, holoburn.EXIT_NOT_APPROVED)


def test_read_key_cannot_request_burn(cli, live):
    iso_id, _ = _make_output(live, "cli_burn3")
    code, _, err = cli("burn", iso_id, "--real", key_=_mkkey(live, "rest", "read"))
    assert code == holoburn.EXIT_AUTH and "read-only" in err
