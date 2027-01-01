"""Seed scenarios of the mock drive (docs/specs/mock-drive.md section 4, WP7): counts, links between history, outputs and
projects, the marker, the refusals, determinism, speed, and that the server module's folders are put back. Run inside the
app image:
    python -m pytest -q -p no:cacheprovider tests/test_mock_seed.py
"""

import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import server  # noqa: E402
from assistants import Actor, current_actor  # noqa: E402
from mock_drive import api, scenario, seed  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, default_state  # noqa: E402

import drive_backend  # noqa: E402

# user assets, outputs, projects (the built-in samples are not in the library folder and do not count)
COUNTS = {
    "fresh-install": (0, 0, 0),
    "mid-project": (8, 4, 3),
    "power-user": (25, 20, 12),
    "empty-spindle": (3, 4, 0),
    "bd-r-user": (5, 3, 2),
    "everything-broken": (2, 5, 2),
    "cd-spindle": (0, 0, 0),
}
DVD_BYTES = 2_298_496 * 2048


@pytest.fixture(scope="module", autouse=True)
def _mock_env():
    mp = pytest.MonkeyPatch()
    mp.setenv("HOLOBURN_MOCK", "1")
    yield
    mp.undo()


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    """Each scenario seeded once (a folder per scenario) with the time it took."""
    out: dict[str, tuple[Path, float]] = {}

    def get(name: str) -> Path:
        if name not in out:
            d = tmp_path_factory.mktemp(name)
            t0 = time.monotonic()
            res = seed.seed(name, d)
            out[name] = (d, time.monotonic() - t0)
            assert res["name"] == name
        return out[name][0]

    get.times = lambda: {k: v[1] for k, v in out.items()}
    return get


def jread(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def batches(d: Path) -> dict:
    return jread(d / "batches.json")


def outputs(d: Path) -> dict[str, dict]:
    return {o.name: jread(o / "meta.json") for o in sorted((d / "outputs").iterdir()) if (o / "meta.json").exists()}


def n_dirs(p: Path) -> int:
    return sum(1 for x in p.iterdir() if x.is_dir()) if p.is_dir() else 0


def all_history(d: Path):
    for b in batches(d)["batches"]:
        for e in b.get("history", []):
            yield b, e


# ---------------------------------------------------------------- counts, marker, links


@pytest.mark.parametrize("name", list(COUNTS))
def test_counts_marker_and_seeded_json(seeded, name):
    d = seeded(name)
    lib, outs, projs = COUNTS[name]
    assert n_dirs(d / "library") == lib
    assert n_dirs(d / "outputs") == outs
    assert n_dirs(d / "projects") == projs
    assert (d / ".holoburn-mock").read_text(encoding="utf-8").startswith("HoloBurn mock data folder")
    info = jread(d / "mock" / "seeded.json")
    assert info["name"] == name and info["seed_version"] == seed.SEED_VERSION
    assert seed.seeded_name(d) == name


@pytest.mark.parametrize("name", list(COUNTS))
def test_history_output_project_links(seeded, name):
    d = seeded(name)
    outs = outputs(d)
    libs = {p.name for p in (d / "library").iterdir() if p.is_dir()}
    projs = {p.name: jread(p / "project.json") for p in (d / "projects").iterdir() if (p / "project.json").exists()}
    for _b, e in all_history(d):
        oid = e.get("output_id")
        if not oid:
            continue
        if name == "everything-broken" and not (d / "outputs" / oid).exists():
            continue  # the planned "history points at a deleted output"
        assert oid in outs, f"history entry {e['id']} points at {oid}"
        m = outs[oid]
        assert m.get("disc_id") == e.get("disc_id") or not e.get("disc_id")
        assert e["library_item_id"] == m["library_item_id"]
        if e.get("project_id"):
            assert e["project_id"] in projs and projs[e["project_id"]].get("last_output_id") in outs
    for oid, m in outs.items():
        if name != "everything-broken":
            assert m["library_item_id"] in libs
    for pid, p in projs.items():
        assert p["id"] == pid
        if p.get("last_output_id") and name != "everything-broken":
            assert p["last_output_id"] in outs


@pytest.mark.parametrize("name", [n for n in COUNTS if n != "fresh-install"])
def test_isos_are_sparse_and_stamped(seeded, name):
    d = seeded(name)
    for o in (d / "outputs").iterdir():
        for iso in o.glob("*.iso"):
            st = iso.stat()
            assert st.st_size in (DVD_BYTES,) or st.st_size > 10_000_000  # DVD or BD-R sized
            assert st.st_blocks * 512 < 50_000_000, "an ISO must be sparse"


# ---------------------------------------------------------------- the scenarios of section 4


def test_fresh_install(seeded):
    d = seeded("fresh-install")
    b = batches(d)
    assert [x["name"] for x in b["batches"]] == ["My discs"]
    x = b["batches"][0]
    assert x["total"] == 50 and not x["calibrated"] and not x.get("history") and not x.get("burned_good")
    assert not (d / "tray_caps.json").exists() or jread(d / "tray_caps.json").get("drives") in ({}, None)
    assert not list((d / "outputs").iterdir()) and not list((d / "library").iterdir())


def test_mid_project(seeded):
    d = seeded("mid-project")
    x = batches(d)["batches"][0]
    assert x["total"] == 50 and x["calibrated"] and x["media_id"] == "MCC 03RG20" and x["calibrated_preset"]
    outc = [e["outcome"] for e in x["history"]]
    assert outc.count("good") == 6 and outc.count("void") == 2 and outc.count("calibration") == 1
    assert all(e.get("label") for e in x["history"])
    assert (d / "Documents" / "HoloStudio3D" / "Presets" / f"{x['calibrated_preset']}.json").exists()
    burned = [e["output_id"] for e in x["history"] if e.get("output_id")]
    assert any(burned.count(o) == 2 for o in set(burned)), "one output burned twice"
    projs = [jread(p / "project.json") for p in (d / "projects").iterdir()]
    assert sum(1 for p in projs if p.get("auto")) == 2 and sum(1 for p in projs if not p.get("auto")) == 1
    files = jread(d / "mixtape" / "staging" / "manifest.json")["files"]
    assert files and all((d / "mixtape" / "staging" / "files" / f["stored_name"]).exists() for f in files)
    assert jread(d / "mock" / "seeded.json")["name"] == "mid-project"


def test_power_user(seeded):
    d = seeded("power-user")
    bs = {b["id"]: b for b in batches(d)["batches"]}
    assert len(bs) == 3
    azo, cmc, bdr = bs["BATCH-1"], bs["CMC-1"], bs["BDR-1"]
    assert (azo["total"], azo["burned_good"] + azo["void_discs"]) == (50, 31)
    assert (cmc["total"], cmc["burned_good"] + cmc["void_discs"]) == (25, 3)
    assert (bdr["total"], bdr["burned_good"] + bdr["void_discs"]) == (10, 4)
    assert azo["calibrated"] and cmc["calibrated"] and bdr["calibrated"] and bdr["media"] == "bdr"
    assert {e["outcome"] for e in azo["history"]} >= {"good", "void", "calibration"}
    assert any(e.get("notes") or e.get("note") or e.get("label") for e in azo["history"])
    pres = {p.stem for p in (d / "Documents" / "HoloStudio3D" / "Presets").glob("*.json")}
    assert {azo["calibrated_preset"], cmc["calibrated_preset"], bdr["calibrated_preset"]} <= pres
    media = {m.get("media_type") for m in outputs(d).values()}
    assert media == {"dvd", "bdr"}
    assert any(not list(o.glob("*.iso")) for o in (d / "outputs").iterdir()), "some outputs have only their history left"
    assert len(jread(d / "assistants.json")["keys"]) == 2
    assert len((d / "activity.jsonl").read_text(encoding="utf-8").splitlines()) >= 2
    assert (d / "site_auth.json").exists()
    caps = jread(d / "tray_caps.json")["drives"][seed.MOCK_DEVICE]
    assert caps["close"]["state"] == "failed" and caps["eject"]["state"] == "works"
    files = jread(d / "mixtape" / "staging" / "manifest.json")["files"]
    assert len(files) >= 3
    with seed.bound(server, d):
        assert server._mixtape_free_bytes("dvd-5-120mm") < 50 * 1024**2, "a full Mixtape: no room for another file"


def test_power_user_pin_is_2468(seeded):
    d = seeded("power-user")
    text = (d / "site_auth.json").read_text(encoding="utf-8")
    assert "2468" not in text, "the PIN is stored hashed"
    desc = jread(ROOT / "app" / "mock_drive" / "scenarios" / "power-user.json")["description"]
    assert "2468" in desc


def test_empty_spindle(seeded):
    d = seeded("empty-spindle")
    b = batches(d)
    bs = b["batches"]
    active = next(x for x in bs if x["id"] == b["active_id"])
    assert (active["total"], active["burned_good"], active["void_discs"], active["remaining"]) == (50, 49, 1, 0)
    assert any(x["remaining"] == 2 for x in bs if x is not active)
    assert any(not x["calibrated"] and not x.get("history") for x in bs)


def test_bd_r_user(seeded):
    d = seeded("bd-r-user")
    bs = batches(d)["batches"]
    assert bs and all(x["media"] == "bdr" for x in bs)
    assert outputs(d) and all(m["media_type"] == "bdr" for m in outputs(d).values())
    scn = jread(ROOT / "app" / "mock_drive" / "scenarios" / "bd-r-user.json")
    assert any(x["type"] == "bd-r-htl" for x in scn["desk"]) and scn["drive"]["profile"]


def test_everything_broken(seeded):
    d = seeded("everything-broken")
    s = jread(d / "settings.json")
    assert s["max_queued_jobs"] == 1 and s["max_iso_storage_gb"] == 5
    isos = [i for i in (d / "outputs").rglob("*.iso")]
    assert sum(i.stat().st_size for i in isos) > 5 * 1024**3, "the ISO storage limit is already exceeded"
    outs = [o for o in (d / "outputs").iterdir()]
    assert any(not list(o.glob("*.iso")) and not list(o.glob("*.part")) for o in outs), "an output with a missing ISO"
    assert any((o / server.BUILDING).exists() for o in outs), "an output still marked BUILDING"
    assert list((d / "outputs").rglob("*.part")), "a .part file"
    projs = [jread(p / "project.json") for p in (d / "projects").iterdir()]
    libs = {p.name for p in (d / "library").iterdir()}
    assert any(p["library_item_id"] not in libs for p in projs), "a project of a deleted asset"
    ids = {o.name for o in outs}
    assert any(e.get("output_id") and e["output_id"] not in ids for _b, e in all_history(d)), "history of a deleted output"
    bad = [p for p in (d / "Documents" / "HoloStudio3D" / "Presets").glob("*.json")]
    broken = 0
    for p in bad:
        try:
            json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            broken += 1
    assert broken == 1 or any(p.read_bytes()[:1] != b"{" for p in bad), "a preset file the app cannot parse"
    caps = jread(d / "tray_caps.json")["drives"][seed.MOCK_DEVICE]
    assert caps["close"]["state"] == "failed" and caps["close_unsupported_manual"] is True
    scn = jread(ROOT / "app" / "mock_drive" / "scenarios" / "everything-broken.json")
    assert scn["drive"]["profile"] == "flaky-usb" and any("usb_disconnect" in str(f) for f in scn["faults"])
    assert any(x.get("state") == "unreadable" or x["type"] == "unreadable" for x in scn["desk"])


# ---------------------------------------------------------------- refusals


def test_refuses_a_folder_with_real_data(tmp_path):
    (tmp_path / "batches.json").write_text("{}")
    with pytest.raises(seed.SeedError) as e:
        seed.seed("fresh-install", tmp_path)
    assert e.value.status == 409 and "real data" in str(e.value)
    assert (tmp_path / "batches.json").read_text() == "{}", "nothing was replaced"
    d = tmp_path / "other"
    (d / "library").mkdir(parents=True)
    with pytest.raises(seed.SeedError):
        seed.seed("fresh-install", d)


@pytest.mark.parametrize("entry", ["seed", "cli", "startup"])
def test_refuses_any_unmarked_folder_that_is_not_empty(tmp_path, monkeypatch, entry):
    # A home folder, say: none of the files HoloBurn keeps, but a seed would delete its Documents.
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "tax.pdf").write_text("mine")
    (tmp_path / "settings.json").write_text("{}")
    if entry == "cli":
        monkeypatch.setenv("HOLOBURN_DATA_DIR", os.environ["HOLOBURN_DATA_DIR"])  # main() sets it: put it back afterwards
        assert seed.main(["fresh-install", "--data-dir", str(tmp_path)]) == 2
    else:
        with pytest.raises(seed.SeedError) as e:
            if entry == "seed":
                seed.seed("fresh-install", tmp_path)
            else:
                seed.apply_for_scenario(tmp_path, {"seed": "fresh-install"}, "startup")
        assert e.value.status == 409 and "Documents, settings.json" in str(e.value)
    assert (tmp_path / "Documents" / "tax.pdf").read_text() == "mine" and (tmp_path / "settings.json").exists()
    assert not (tmp_path / ".holoburn-mock").exists()


def test_refuses_without_mock_env(tmp_path, monkeypatch):
    monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
    with pytest.raises(seed.SeedError) as e:
        seed.seed("fresh-install", tmp_path / "new")
    assert "HOLOBURN_MOCK=1" in str(e.value)
    assert not (tmp_path / "new" / ".holoburn-mock").exists()


def test_marked_folder_is_allowed_without_env(tmp_path, monkeypatch):
    seed.seed("fresh-install", tmp_path)
    monkeypatch.delenv("HOLOBURN_MOCK", raising=False)
    assert seed.seed("fresh-install", tmp_path)["name"] == "fresh-install"


def test_unknown_scenario(tmp_path):
    with pytest.raises(seed.SeedError) as e:
        seed.seed("nope", tmp_path)
    assert e.value.status == 404


def test_cli_refuses_a_real_folder(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOLOBURN_DATA_DIR", os.environ["HOLOBURN_DATA_DIR"])  # main() sets it: put it back afterwards
    (tmp_path / "batches.json").write_text("{}")
    assert seed.main(["fresh-install", "--data-dir", str(tmp_path)]) == 2
    assert "real data" in capsys.readouterr().err


# ---------------------------------------------------------------- determinism, speed, globals


def tree_hash(d: Path) -> dict[str, str]:
    """Hash of every file, ignoring mtimes. A sparse ISO: its size and the data it really has (holes are skipped)."""
    out = {}
    for p in sorted(d.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(d).as_posix()
        if rel in ("mock/state.json", "mock/state.lock"):
            continue  # the live mock state (a clock in it), not part of the seed
        h = hashlib.sha256()
        size = p.stat().st_size
        h.update(str(size).encode())
        if p.suffix == ".iso" and p.stat().st_blocks * 512 < size // 2:
            with open(p, "rb") as f:
                pos = 0
                while True:
                    try:
                        start = os.lseek(f.fileno(), pos, os.SEEK_DATA)
                    except OSError:
                        break
                    end = os.lseek(f.fileno(), start, os.SEEK_HOLE)
                    f.seek(start)
                    h.update(f"{start}:{end}".encode())
                    h.update(f.read(end - start))
                    pos = end
        else:
            h.update(p.read_bytes())
        out[rel] = h.hexdigest()
    return out


@pytest.mark.parametrize("name", list(COUNTS))
def test_deterministic(seeded, tmp_path, name):
    first = seeded(name)
    second = tmp_path / "again"
    seed.seed(name, second)
    a, b = tree_hash(first), tree_hash(second)
    assert a.keys() == b.keys()
    assert {k for k in a if a[k] != b[k]} == set()


def test_each_scenario_loads_in_under_20_seconds(seeded):
    for n in COUNTS:
        seeded(n)
    slow = {k: round(v, 1) for k, v in seeded.times().items() if v >= 20}
    assert not slow


def test_seeding_another_folder_restores_the_server_globals(tmp_path):
    names = ["DATA_DIR", "OUTPUTS_DIR", "LIBRARY_DIR", "MIXTAPE_STAGING_DIR", "MIXTAPE_FILES_DIR", "PRESETS_DIR",
             "BATCHES_FILE", "SETTINGS_FILE", "TRAY_CAPS_FILE", "MIXTAPE_MANIFEST_FILE"]
    before = {n: getattr(server, n) for n in names if hasattr(server, n)}
    d = tmp_path / "elsewhere"
    seen = {}
    real = seed.build_batches

    def spy(ctx, *a, **k):
        seen["data"] = server.DATA_DIR
        seen["batches"] = server.BATCHES_FILE
        return real(ctx, *a, **k)

    seed.build_batches = spy
    try:
        seed.seed("mid-project", d)
    finally:
        seed.build_batches = real
    assert seen["data"] == d.resolve() and seen["batches"] == d.resolve() / "batches.json"
    assert {n: getattr(server, n) for n in before} == before
    assert (d / "batches.json").exists()


def test_seed_replaces_the_previous_content(tmp_path):
    seed.seed("power-user", tmp_path)
    seed.seed("fresh-install", tmp_path)
    assert not any((tmp_path / "outputs").iterdir()) and not any((tmp_path / "library").iterdir())
    assert not (tmp_path / "assistants.json").exists() and not (tmp_path / "tray_caps.json").exists()
    assert seed.seeded_name(tmp_path) == "fresh-install"


# ---------------------------------------------------------------- the API route and start-up


@pytest.fixture()
def api_client(tmp_path, monkeypatch):
    backend = MockBackend(MockState(tmp_path / "mock" / "state.json", default_state(speed=200)))
    monkeypatch.setattr(drive_backend, "get_backend", lambda: backend)
    app = FastAPI()

    @app.middleware("http")
    async def fake_key(request, call_next):
        tok = current_actor.set(Actor(source="rest", key={"id": "k1", "name": "agent"}) if request.headers.get("x-test-key") else None)
        try:
            return await call_next(request)
        finally:
            current_actor.reset(tok)

    api.install(app, backend)
    yield TestClient(app), backend, tmp_path
    scenario._cancel_timers()


def test_api_seed(api_client):
    c, be, d = api_client
    r = c.post("/api/mock/seed", json={"scenario": "bd-r-user"})
    assert r.status_code == 200, r.text
    assert r.json()["seeded"] == "bd-r-user" and r.json()["scenario"] == "bd-r-user"
    assert seed.seeded_name(d) == "bd-r-user" and n_dirs(d / "outputs") == 3
    assert be.state.snapshot()["scenario"] == "bd-r-user"
    ev = [e["text"] if "text" in e else str(e) for e in be.state.snapshot()["events"]]
    assert any("seeded" in t for t in ev)


def test_api_seed_errors(api_client, monkeypatch):
    c, _be, d = api_client
    assert c.post("/api/mock/seed", json={"scenario": "bd-r-user"}, headers={"x-test-key": "1"}).status_code == 403
    assert c.post("/api/mock/seed", json={}).status_code == 400
    assert c.post("/api/mock/seed", json={"scenario": "no-such-scenario"}).status_code == 404
    assert c.post("/api/mock/seed", json={"scenario": "blank-dvd-r"}).status_code == 400  # a scenario without a seed
    monkeypatch.setattr(seed, "jobs_busy", lambda: True)
    r = c.post("/api/mock/seed", json={"scenario": "bd-r-user"})
    assert r.status_code == 409 and not (d / "mock" / "seeded.json").exists()


def test_api_seed_refuses_a_real_folder(api_client):
    c, _be, d = api_client
    (d / "batches.json").write_text("{}")
    r = c.post("/api/mock/seed", json={"scenario": "bd-r-user"})
    assert r.status_code == 409 and "real data" in r.text


def test_startup_seed_runs_after_the_original_lifespan(tmp_path, monkeypatch):
    backend = MockBackend(MockState(tmp_path / "mock" / "state.json", default_state(speed=200)))
    monkeypatch.setattr(drive_backend, "get_backend", lambda: backend)
    monkeypatch.setenv(api.SCENARIO_ENV, "fresh-install")
    monkeypatch.setattr(seed, "PENDING", [])
    order = []

    import contextlib

    @contextlib.asynccontextmanager
    async def original(_a):
        order.append("original")
        yield

    app = FastAPI(lifespan=original)
    api.install(app, backend)
    assert seed.PENDING == [(tmp_path, "fresh-install")]
    real = seed.seed
    monkeypatch.setattr(seed, "seed", lambda *a, **k: order.append("seed") or real(*a, **k))
    with TestClient(app):
        assert order == ["original", "seed"]
    assert seed.seeded_name(tmp_path) == "fresh-install" and not seed.PENDING


def test_startup_does_not_seed_twice(tmp_path, monkeypatch):
    seed.seed("fresh-install", tmp_path)
    backend = MockBackend(MockState(tmp_path / "mock" / "state.json", default_state(speed=200)))
    monkeypatch.setattr(drive_backend, "get_backend", lambda: backend)
    monkeypatch.setenv(api.SCENARIO_ENV, "fresh-install")
    monkeypatch.setattr(seed, "PENDING", [])
    api.install(FastAPI(), backend)
    assert seed.PENDING == []
    assert any("kept" in str(e) for e in backend.state.snapshot()["events"])


# ---------------------------------------------------------------- Drive Setup wizard scenarios (docs/specs/mock-drive.md WP11)

WIZARD = {"wizard-ud03": "pioneer-bdr-ud03", "wizard-lg": "lg-gh24nsd5", "wizard-slim": "asus-sdrw-slim",
          "wizard-slot": "slot-loader", "wizard-nodrive": "none", "wizard-faults": "flaky-usb"}


@pytest.mark.parametrize("name", list(WIZARD))
def test_wizard_scenario_starts_on_a_drive_never_set_up(tmp_path, name):
    seed.seed("fresh-install", tmp_path)  # a mock data folder ...
    (tmp_path / "tray_caps.json").write_text("{}")  # ... where someone already ran the setup
    st = MockState(tmp_path / "mock" / "state.json", default_state(speed=200))
    scn = scenario.read_scenario(st, name)
    try:
        new = scenario.apply(st, scn)
    finally:
        scenario._cancel_timers()
    assert not (tmp_path / "tray_caps.json").exists()  # the wizard starts from nothing
    assert new["drive"]["profile"] == WIZARD[name]
    assert new["drive"]["slot"] == (None if name == "wizard-nodrive" else "d1")


def test_a_new_docker_volume_with_only_empty_folders_is_a_mock_folder(tmp_path):
    from app.drive_backend import data_entries, startup_checks

    (tmp_path / "Documents" / "HoloStudio3D" / "Presets").mkdir(parents=True)
    (tmp_path / "outputs").mkdir()
    (tmp_path / ".local" / "share" / "DiscImageStudio").mkdir(parents=True)
    assert data_entries(tmp_path) == []
    assert startup_checks(tmp_path, env={"HOLOBURN_MOCK": "1"}, dev_dir=str(tmp_path / "nodev")) is True
    assert (tmp_path / ".holoburn-mock").exists()


def test_a_file_in_a_subfolder_still_counts_as_real_data(tmp_path):
    from app.drive_backend import data_entries

    (tmp_path / "outputs" / "x").mkdir(parents=True)
    (tmp_path / "outputs" / "x" / "meta.json").write_text("{}", encoding="utf-8")
    assert data_entries(tmp_path) == ["outputs"]
