"""Restore Backup: a dry run that says what would change, then the settings, batches and presets of the zip. All or nothing."""

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import func, run  # noqa: E402
from test_damaged_settings import client  # noqa: E402,F401

PRESET = """{"nominal_radius_mm": %s, "track_pitch_um": 0.74, "channel_bit_length_um": 0.1333}"""


@pytest.fixture(autouse=True)
def usable(monkeypatch, client):  # noqa: F811
    """Only the names decide here whether a preset is usable: test_preset_files covers the format."""
    def scan(text, stem, filename):
        ok = text.startswith("{")
        return {"usable": {stem: ok}, "problems": [] if ok else [{"reason": "it is not JSON"}]}

    import backup_restore
    monkeypatch.setattr(backup_restore.preset_files, "scan_text", scan)
    client.srv.PRESETS_DIR.mkdir(exist_ok=True)
    client.srv.JOBS.clear()


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body if isinstance(body, (str, bytes)) else json.dumps(body))
    return buf.getvalue()


def post(c, raw, **data):
    return c.post("/api/backup/restore", files={"file": ("b.zip", raw)}, data=data)


def state(c):
    return {str(p.relative_to(c.tmp)): p.read_bytes() for p in c.tmp.rglob("*") if p.is_file() and p.parent != c.srv.BACKUPS_DIR}


def add_batch(c, code):
    r = c.post("/api/batches", data={"name": code, "code": code, "total": 10})
    assert r.status_code == 200, r.text


def test_a_downloaded_backup_comes_back(client):  # noqa: F811
    c, srv = client, client.srv
    add_batch(c, "OLD-1")
    c.post("/api/settings", data={"burn_speed": 6, "hf_api_token": "hf_secret", "burn_engine": "growisofs"})
    c.post("/api/settings/lr-pair", data={"preset": "dvd-5-120mm", "pair": "A5,66"})
    (srv.PRESETS_DIR / "mine.json").write_text(PRESET % 1)
    srv._save_preset_meta({"mine": {"scope": "batch", "batch_ids": ["OLD-1"]}})
    raw = c.get("/api/backup/download").content
    saved = srv._load_settings()

    add_batch(c, "NEW-1")
    c.post("/api/settings", data={"burn_speed": 2, "hf_api_token": "", "burn_engine": "xorriso"})
    (srv.PRESETS_DIR / "mine.json").write_text(PRESET % 2)
    (srv.PRESETS_DIR / "other.json").write_text(PRESET % 3)
    srv._save_preset_meta({"other": {"scope": "shared", "batch_ids": []}})

    before = state(c)
    dry = post(c, raw)
    assert dry.status_code == 200, dry.text
    plan = dry.json()
    assert state(c) == before and plan["dry_run"] is True and "hf_secret" not in dry.text
    assert {"burn_speed", "hf_api_token", "burn_engine"} <= set(plan["settings"])
    assert plan["batches"]["removed"] == ["NEW-1"] and "OLD-1" not in plan["batches"]["added"]
    assert plan["presets"] == {"added": [], "replaced": ["mine"]} and plan["skipped"] == []

    done = post(c, raw, dry_run="false")
    assert done.status_code == 200, done.text
    assert srv._load_settings() == saved
    store = srv._load_batches_store()
    assert store["active_id"] == "OLD-1" and "NEW-1" not in [b["id"] for b in store["batches"]]
    assert (srv.PRESETS_DIR / "mine.json").read_text() == PRESET % 1 and (srv.PRESETS_DIR / "other.json").exists()
    assert srv._load_preset_meta() == {"mine": {"scope": "batch", "batch_ids": ["OLD-1"]}, "other": {"scope": "shared", "batch_ids": []}}
    assert srv.SETTINGS_FILE.stat().st_mode & 0o777 == 0o600

    kept = srv.BACKUPS_DIR / done.json()["kept"]
    assert kept.stat().st_mode & 0o777 == 0o600
    assert post(c, raw).json()["presets"] == {"added": [], "replaced": []}  # nothing left to restore
    assert post(c, kept.read_bytes(), dry_run="false").status_code == 200  # and the restore can be undone
    assert "NEW-1" in [b["id"] for b in srv._load_batches_store()["batches"]] and srv._load_settings()["burn_speed"] == 2


@pytest.mark.parametrize("raw", [
    b"not a zip", make_zip({"photo.jpg": "x"}), make_zip({"settings.json": "{"}), make_zip({"settings.json": "[]"}),
    make_zip({"settings.json": {"burn_speed": "fast"}}), make_zip({"settings.json": {"render_worker_url": "http://:80"}}),
    make_zip({"batches.json": "{"}), make_zip({"batches.json": {"batches": []}}),
    make_zip({"batches.json": {"batches": [{"id": "A-1", "name": "a"}, {"id": "A-1", "name": "b"}]}}),
    make_zip({"batches.json": {"batches": [{"id": "A-1", "name": "a", "history": [{"ts": "yesterday"}]}]}}),
    make_zip({"settings.json": {"burn_speed": 3}, "batches.json": "{"}), make_zip({"settings.json": "[" * 200_000}),
], ids=["no-zip", "other-zip", "cut", "list", "bad-value", "bad-url", "cut-batches", "no-batches", "same-id", "bad-time", "half-good", "deep"])
@pytest.mark.parametrize("dry_run", ["true", "false"])
def test_a_bad_backup_changes_nothing(client, raw, dry_run):  # noqa: F811
    add_batch(client, "KEEP-1")
    before = state(client)
    r = post(client, raw, dry_run=dry_run)
    assert r.status_code == 400 and "Nothing was changed" in r.json()["detail"], r.text
    assert state(client) == before


def test_a_zip_that_unpacks_to_too_much_is_refused(client, monkeypatch):  # noqa: F811
    import backup_restore
    monkeypatch.setattr(backup_restore, "MAX_FILE", 1000)
    assert "too big" in post(client, make_zip({"settings.json": "{" + " " * 5000 + "}"})).json()["detail"]
    monkeypatch.setattr(backup_restore, "MAX_TOTAL", 1500)
    many = make_zip({f"presets/p{n}.json": "{" + " " * 700 + "}" for n in range(3)})
    assert "too big" in post(client, many).json()["detail"]
    monkeypatch.setattr(backup_restore, "MAX_ENTRIES", 2)
    assert "too many" in post(client, many).json()["detail"]


def test_presets_that_cannot_be_used_and_paths_are_left_out(client):  # noqa: F811
    c = client
    raw = make_zip({"presets/ok.json": "{}", "presets/dvd-5-120mm.json": "{}", "presets/bad.json": "oops", "presets/../../evil.json": "{}",
                    "../evil.json": "{}", "/etc/evil.json": "{}", "site_auth.json": "{}"})
    r = post(c, raw, dry_run="false").json()
    assert r["presets"]["added"] == ["ok"] and r["settings"] == []
    assert {s["file"] for s in r["skipped"]} == {"dvd-5-120mm.json", "bad.json", "../../evil.json"} and all(s["reason"] for s in r["skipped"])
    assert [p.name for p in c.srv.PRESETS_DIR.iterdir()] == ["ok.json"]
    assert not list(c.tmp.parent.rglob("evil.json")) and not (c.tmp / "site_auth.json").exists()


def test_growisofs_that_was_only_the_old_default_becomes_automatic(client):  # noqa: F811
    assert post(client, make_zip({"settings.json": {"burn_engine": "growisofs"}}), dry_run="false").status_code == 200
    assert client.srv._load_settings()["burn_engine"] == "auto"


@pytest.mark.parametrize("job", [{"status": "running"}, {"status": "done"}, {"status": "cancelled"}, {"status": "done", "_over": True, "_unlogged": True}])
def test_an_unfinished_job_refuses_the_restore_but_not_the_dry_run(client, job):  # noqa: F811
    srv = client.srv
    raw = make_zip({"settings.json": {"burn_speed": 3}})
    srv.JOBS["j"] = srv.Job(id="j", kind="burn", title="t", cmd=[], cwd="/", **job)
    try:
        assert post(client, raw).status_code == 200
        before = state(client)
        r = post(client, raw, dry_run="false")
        assert r.status_code == 409 and "running" in r.json()["detail"] and state(client) == before
    finally:
        srv.JOBS.clear()


def test_a_full_disk_puts_everything_back(client, monkeypatch):  # noqa: F811
    srv = client.srv
    add_batch(client, "KEEP-1")
    client.post("/api/settings", data={"burn_speed": 6})
    (srv.PRESETS_DIR / "mine.json").write_text("{}")
    before = state(client)
    real = srv._write_json_atomic

    def full(path, doc):
        if path == srv.SETTINGS_FILE:  # the last file
            raise OSError(28, "No space left on device")
        real(path, doc)

    monkeypatch.setattr(srv, "_write_json_atomic", full)
    raw = make_zip({"settings.json": {"burn_speed": 3}, "batches.json": {"batches": [{"id": "B-1", "name": "b"}]},
                    "presets/mine.json": '{"a": 1}', "presets/new.json": "{}"})
    r = post(client, raw, dry_run="false")
    assert r.status_code == 500 and "No space left" in r.json()["detail"]
    assert state(client) == before


def test_a_failed_way_back_is_said(client, monkeypatch):  # noqa: F811
    srv = client.srv
    add_batch(client, "KEEP-1")
    client.post("/api/settings", data={"burn_speed": 6})
    real_write, real_open = srv._write_json_atomic, srv.os.open

    def broken(path, doc):
        if path == srv.SETTINGS_FILE:
            monkeypatch.setattr(srv.os, "open", lambda p, *a, **k: (_ for _ in ()).throw(OSError(5, "I/O error")) if "batches" in str(p) else real_open(p, *a, **k))
            raise OSError(5, "I/O error")
        real_write(path, doc)

    monkeypatch.setattr(srv, "_write_json_atomic", broken)
    r = post(client, make_zip({"settings.json": {"burn_speed": 3}, "batches.json": {"batches": [{"id": "B-1", "name": "b"}]}}), dry_run="false")
    detail = r.json()["detail"]
    assert r.status_code == 500 and "batches.json" in detail and "holoburn-before-restore-" in detail and "Nothing was changed" not in detail


def test_the_page_shows_the_plan_and_restores_only_after_a_yes():
    run(func("restoreChanges") + func("restoreBackup") + """
    class FormData { constructor() { this.d = {}; } append(k, v) { this.d[k] = v; } }
    const plan = { settings: ["burn_speed"], batches: { added: ["A-1"], changed: [], removed: ["B-1"] }, presets: { added: [], replaced: ["mine"] },
                   skipped: [{ file: "x.json", reason: "bad" }], kept: "k.zip" };
    let answer = false, now = plan, reloaded = 0;
    const boxes = [], sent = [];
    const location = { reload() { reloaded += 1; } };
    const send = async (url, o) => { sent.push(o.body.d.dry_run); return reply(now); };
    const showFailed = async () => { throw new Error("not expected"); };
    const confirmDialog = async (o) => { boxes.push(o); return answer; };
    await restoreBackup({ name: "b.zip" });
    check(sent.join() === "true" && !reloaded, "no is no");
    for (const t of ["Settings: 1", "A-1", "removed: B-1", "mine", "x.json (bad)"]) check(boxes[0].details.includes(t), t);
    check(!boxes[0].details.includes("undefined") && boxes[0].danger, "the box");
    answer = true;
    await restoreBackup({ name: "b.zip" });
    check(sent.join() === "true,true,false" && reloaded === 1, "yes restores");
    now = { settings: [], batches: { added: [], changed: [], removed: [] }, presets: { added: [], replaced: [] }, skipped: [] };
    await restoreBackup({ name: "b.zip" });
    check(sent.length === 4 && boxes.at(-1).title === "Nothing to Restore" && !$("#btn-backup-restore").disabled, "nothing to do");
    """)
