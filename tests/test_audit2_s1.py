"""Security fixes of the second audit: login body limit, recovery on a full disk, file modes, host names, frames,
files from imported archives and GETs that do something. No drive, no network."""

import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import assistants  # noqa: E402
import site_auth  # noqa: E402

PW = "correct horse battery"
UI = {"X-HoloBurn-UI": "1"}


def mode(p):
    return p.stat().st_mode & 0o777


@pytest.fixture()
def srv(monkeypatch):
    import server

    for name in ("HOLOBURN_PUBLIC_URL", "HOLOBURN_ALLOWED_HOSTS", "HOLOBURN_FRAME_ANCESTORS"):
        monkeypatch.delenv(name, raising=False)
    return server


@pytest.fixture()
def client(srv):
    from fastapi.testclient import TestClient

    with TestClient(srv.app) as c:
        yield c


@pytest.fixture()
def key(srv, client):
    rec, secret = srv.app.state.assistants.keys.create("s1", "", "rest")
    yield {"Authorization": f"Bearer {secret}"}
    srv.app.state.assistants.keys.revoke(rec["id"])


# ───────────── login and recovery ─────────────


def test_a_huge_login_body_is_refused_before_it_is_parsed(client):
    big = b'{"password": "' + b"x" * 200_000 + b'"}'
    for body in (big, iter([big[:100_000], big[100_000:]])):  # with and without Content-Length
        r = client.post("/api/site-auth/login", content=body, headers={"Content-Type": "application/json"})
        assert r.status_code == 413
    ok = json.dumps({"password": "\u00e9" * site_auth.PASSWORD_MAX})
    assert client.post("/api/site-auth/login", content=ok, headers={"Content-Type": "application/json"}).status_code != 413


def test_a_full_disk_does_not_stop_the_start_during_recovery(tmp_path, monkeypatch, capsys):
    st = site_auth.SiteAuthStore(tmp_path / "site_auth.json")
    st.set_record("site", site_auth.make_hash(PW), None)
    reset = site_auth.RESET_FILES["site"]
    (tmp_path / reset).touch()

    def full(*a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(site_auth, "_atomic_write_json", full)
    assert site_auth.apply_reset_files(st, tmp_path) == []
    assert st.site_set and (tmp_path / reset).exists() and "NOT cleared" in capsys.readouterr().out


def test_a_planted_cookie_does_not_hide_the_session(tmp_path):
    st = site_auth.SiteAuthStore(tmp_path / "site_auth.json")
    st.set_record("site", site_auth.make_hash(PW), None)
    token = st.new_session()
    many = [f"junk{i}" for i in range(9)] + [token]
    assert st.find_session(many)
    st.drop_sessions(many)
    assert not st.find_session([token])


# ───────────── file modes ─────────────


def test_settings_and_backups_are_readable_by_the_owner_only(srv, client):
    before = srv.SETTINGS_FILE.read_bytes() if srv.SETTINGS_FILE.exists() else None
    try:
        srv.SETTINGS_FILE.write_text("{}")
        srv.SETTINGS_FILE.chmod(0o644)
        srv._write_json_atomic(srv.SETTINGS_FILE, {"hf_api_token": "x"})
        assert mode(srv.SETTINGS_FILE) == 0o600
        srv.SETTINGS_FILE.chmod(0o644)
        aside = srv._set_aside(srv.SETTINGS_FILE)
        assert mode(aside) == 0o600
        srv._auto_backup_data(force=True, strict=True)
        snaps = list(srv.BACKUPS_DIR.glob("holoburn-data-*.zip"))
        assert snaps and all(mode(p) == 0o600 for p in snaps)
        old = [srv.SETTINGS_FILE, aside, *snaps]  # as an older version left them
        for p in old:
            p.chmod(0o644)
        srv._keep_secrets_private()
        assert [mode(p) for p in old] == [0o600] * len(old)
        aside.unlink()
    finally:
        srv.SETTINGS_FILE.write_bytes(before) if before is not None else srv.SETTINGS_FILE.unlink(missing_ok=True)


def test_files_that_cannot_be_made_private_do_not_stop_the_start(srv, monkeypatch):
    srv.SETTINGS_FILE.exists() or srv.SETTINGS_FILE.write_text("{}")
    srv.SETTINGS_FILE.chmod(0o644)

    def no(*a, **k):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(Path, "chmod", no)
    srv._keep_secrets_private()


# ───────────── host names ─────────────


@pytest.mark.parametrize("host", ["192.168.1.5:8765", "[::1]:8765", "localhost:8765", "nas", "nas.local", "nas.lan:80", "a.home.arpa",
                                  "box.internal", "box.tail1234.ts.net", "NAS.Local."])
def test_own_host_names_work(client, host):
    assert client.get("/api/settings", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("headers", [{"Host": "evil.example"}, {"Host": "evil.example:8765"}, {"Host": "x.local.evil.example"},
                                     {"Host": "nas", "X-Forwarded-Host": "evil.example"},
                                     {"Host": "evil.example", "X-Forwarded-Host": "nas"}])
def test_an_unknown_host_name_is_refused(client, headers):
    r = client.get("/api/settings", headers=headers)
    assert r.status_code == 403 and "HOLOBURN_ALLOWED_HOSTS" in r.json()["detail"]
    page = client.get("/", headers={**headers, "Accept": "text/html"})
    assert page.status_code == 403 and "HOLOBURN_ALLOWED_HOSTS" in page.text and "text/html" in page.headers["content-type"]
    assert client.get("/healthz", headers=headers).status_code == 200


def test_named_hosts_and_keys_pass(client, key, monkeypatch):
    h = {"Host": "holo.example.org"}
    assert client.get("/api/settings", headers=h).status_code == 403
    assert client.get("/api/library", headers={**h, **key}).status_code == 200
    monkeypatch.setenv("HOLOBURN_ALLOWED_HOSTS", "other.example.org, Holo.example.org")
    assert client.get("/api/settings", headers=h).status_code == 200
    monkeypatch.delenv("HOLOBURN_ALLOWED_HOSTS")
    monkeypatch.setenv("HOLOBURN_PUBLIC_URL", "https://holo.example.org/")
    assert client.get("/api/settings", headers=h).status_code == 200


# ───────────── frames ─────────────


def test_no_other_site_may_frame_holoburn(client, monkeypatch):
    for r in (client.get("/"), client.get("/api/settings"), client.get("/", headers={"Host": "evil.example"})):
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"] and r.headers["x-frame-options"] == "DENY"
        assert r.headers["x-content-type-options"] == "nosniff"
    monkeypatch.setenv("HOLOBURN_FRAME_ANCESTORS", "http://192.168.1.5:8123, javascript:x; https://ha.example.org")
    r = client.get("/")
    assert r.headers["content-security-policy"] == "frame-ancestors http://192.168.1.5:8123 https://ha.example.org"
    assert "x-frame-options" not in r.headers


# ───────────── library files ─────────────


def test_library_files_are_never_a_live_page(srv, client):
    item = srv.LIBRARY_DIR / "s1item"
    (item / "files").mkdir(parents=True, exist_ok=True)
    names = {"a.html": None, "a.svg": None, "a.xhtml": None, "a.PNG": "image/png", "a.mp4": "video/mp4"}
    try:
        for name in names:
            (item / "files" / name).write_bytes(b"<script>1</script>")
            r = srv._library_file_response(item / "files" / name)
            inline = names[name]
            assert r.media_type == (inline or "application/octet-stream")
            assert r.headers.get("content-disposition", "").startswith("attachment") is (inline is None)
            assert r.headers["content-security-policy"].startswith("sandbox") and r.headers["x-content-type-options"] == "nosniff"
        (item / "meta.json").write_text(json.dumps({"id": "s1item", "name": "x", "kind": "image", "asset_relpath": "a.html"}))
        r = client.get("/api/library/s1item/asset")
        assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment") and "html" not in r.headers["content-type"]
        r = client.get("/api/library/s1item/file/a.html")
        assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment") and "html" not in r.headers["content-type"]
    finally:
        import shutil

        shutil.rmtree(item, ignore_errors=True)


# ───────────── GETs that do something ─────────────


def test_a_page_on_another_site_cannot_use_the_gets_that_do_something(srv, client, monkeypatch):
    monkeypatch.setattr(srv, "_auto_backup_data", lambda **kw: pytest.fail("a download makes no snapshot"))
    monkeypatch.setattr(srv.drive_health.HEALTH, "retry", lambda: pytest.fail("the drive was asked again"))
    foreign = {"Sec-Fetch-Site": "cross-site"}
    for path in site_auth.GUARDED_GETS:
        assert client.get(path, headers=foreign).status_code == 403, path
    # Plain http: the browser does not say who asks, so these need the page's own header.
    assert client.get("/api/drive/info?retry=true").status_code == 403
    assert client.get("/api/render-worker/setup").status_code == 403
    assert client.get("/api/render-worker/setup", headers=UI).status_code == 200


def test_a_backup_download_leaves_the_kept_snapshots_alone(srv, client):
    before = sorted(p.name for p in srv.BACKUPS_DIR.iterdir())
    r = client.get("/api/backup/download")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    zipfile.ZipFile(io.BytesIO(r.content)).testzip()
    assert sorted(p.name for p in srv.BACKUPS_DIR.iterdir()) == before


# ───────────── keys ─────────────


def test_reads_of_a_key_cannot_push_deletes_out_of_the_log(tmp_path):
    log = assistants.ActivityLog(tmp_path / "activity.jsonl", max_bytes=4096, keep=2)
    log.append(source="mcp", key_id="k", tool="delete", args={}, destructive=True)
    log.append(source="ui", tool="assistants.key_created", args={})
    for i in range(300):
        log.append(source="rest", key_id="k", tool="GET /api/library", args={"q": f"{i}" * 20}, result="ok" if i % 2 else "error")
    tools = [e["tool"] for e in log.query(limit=500)["items"]]
    assert "delete" in tools and "assistants.key_created" in tools and tools[0] == "GET /api/library"


def test_a_polling_key_logs_one_entry_and_little_of_the_query(srv, client, key):
    def rows():
        return [e for e in client.get("/api/activity?limit=200&tool=GET /api/library").json()["items"] if "poll" in json.dumps(e["args"])]

    for _ in range(5):
        client.get("/api/library", params={"poll": "1"}, headers=key)
    assert len(rows()) == 1
    client.get("/api/library", params={"poll": "2", **{f"f{i}": "x" * 100 for i in range(20)}}, headers=key)
    assert len(rows()) == 2 and len(json.dumps(rows()[0]["args"])) < 400


def test_a_key_cannot_try_ai_settings(client, key):
    assert client.post("/api/ai/test", json={"kind": "image"}, headers=key).status_code == 403


def test_a_saved_ai_key_is_not_sent_to_another_provider(srv, client, monkeypatch):
    import ai_gen

    seen = []
    stored = {**srv._load_settings(), "ai_enabled": True, "ai_image_provider": "openai", "ai_image_api_key": "sk-saved"}
    monkeypatch.setattr(srv, "_load_settings", lambda: dict(stored))
    names = [n for n in dir(srv) if n.startswith("test_") and "ai" in n] + [n for n in dir(ai_gen) if n.startswith("test_")]
    for mod in (srv, ai_gen):
        for n in names:
            if hasattr(mod, n):
                monkeypatch.setattr(mod, n, lambda cfg, *a, **kw: seen.append(dict(cfg)) or {"ok": True})
    for extra in ({}, {"ai_image_provider": "custom"}, {"ai_image_provider": "custom", "ai_image_api_key": "sk-new"}):
        client.post("/api/ai/test", json={"kind": "image", **extra})
    assert [c["ai_image_api_key"] for c in seen] == ["sk-saved", "", "sk-new"]


def test_error_messages_leave_the_login_out_of_an_address():
    import ai_gen

    assert ai_gen._url_host("https://user:secret@ai.example.org:8443/x?key=1") == "ai.example.org"
