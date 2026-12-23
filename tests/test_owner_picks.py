"""Archived batches, the Automatic burner engine and the project sort."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import func, run  # noqa: E402
from test_damaged_settings import client  # noqa: E402,F401


def add(c, code, mid=""):
    r = c.post("/api/batches", data={"name": code, "code": code, "total": 10, "media_id": mid})
    assert r.status_code == 200, r.text


def archive(c, code, on=True):
    return c.post("/api/batch", data={"batch_id": code, "archived": str(on).lower()})


def batches(c):
    store = c.srv._load_batches_store()
    return store["active_id"], {b["id"]: b for b in store["batches"]}


def only(c, *codes):
    """A store with just these batches; the last one is active."""
    for code in codes:
        add(c, code)
    store = c.srv._load_batches_store()
    store["batches"] = [b for b in store["batches"] if b["id"] in codes]
    c.srv._save_batches_store(store)


def test_archiving_the_active_batch_makes_the_last_burned_one_active(client):  # noqa: F811
    only(client, "ONE-1", "TWO-1", "ACT-1")
    store = client.srv._load_batches_store()
    for b, ts in zip(store["batches"], (100, 900, 500)):
        b["history"] = [{"id": f"h{ts}", "ts": ts, "outcome": "good", "label": "x"}]
    client.srv._save_batches_store(store)
    newest = max((b for b in store["batches"] if b["id"] != "ACT-1"), key=lambda b: b["history"][0]["ts"])["id"]
    assert archive(client, "ACT-1").status_code == 200
    active, all_ = batches(client)
    assert active == newest and all_["ACT-1"]["archived"] is True and len(all_["ACT-1"]["history"]) == 1


def test_the_only_batch_cannot_be_archived(client):  # noqa: F811
    only(client, "ONE-1", "TWO-1")
    assert archive(client, "ONE-1").status_code == 200
    r = archive(client, "TWO-1")
    assert r.status_code == 409 and "only batch" in r.json()["detail"]
    assert batches(client)[1]["TWO-1"]["archived"] is False


def test_select_and_update_bring_a_batch_back(client):  # noqa: F811
    only(client, "ONE-1", "TWO-1")
    archive(client, "ONE-1")
    assert archive(client, "ONE-1", False).status_code == 200
    active, all_ = batches(client)
    assert active == "TWO-1" and not all_["ONE-1"]["archived"]
    archive(client, "ONE-1")
    assert client.post("/api/batches/select", data={"batch_id": "ONE-1"}).status_code == 200
    active, all_ = batches(client)
    assert active == "ONE-1" and not all_["ONE-1"]["archived"]


def test_a_blank_disc_never_matches_an_archived_batch(client):  # noqa: F811
    only(client, "ONE-1", "TWO-1")
    client.post("/api/batch", data={"batch_id": "ONE-1", "media_id": "MCC 03RG20"})
    match = client.srv._batch_match
    assert match("MCC 03RG20", blank=True)["id"] == "ONE-1"
    archive(client, "ONE-1")
    assert match("MCC 03RG20", blank=True) is None and match("MCC 03RG20")["id"] == "ONE-1"
    client.post("/api/batch", data={"batch_id": "TWO-1", "media_id": "MCC 03RG20"})
    assert match("MCC 03RG20")["id"] == "TWO-1"


def test_a_store_from_before_archiving_loads(client):  # noqa: F811
    client.srv.BATCHES_FILE.write_text(json.dumps({"active_id": "GONE", "batches": [{"id": "A-1", "name": "a", "archived": "yes"}, {"id": "B-1", "name": "b"}]}))
    active, all_ = batches(client)
    assert active == "A-1" and [b["archived"] for b in all_.values()] == [False, False]


def test_the_batch_card_lists_archived_batches_apart():
    run("let archivedBatchIds = new Set(); const toasts = []; const toast = (t) => toasts.push(t);" + func("renderArchivedBatches") + """
    const a = { id: "A-1", name: "a", archived: false }, b = { id: "B-1", name: "b", archived: true };
    renderArchivedBatches([a, b], a);
    check($("#batch-archived-select").innerHTML.includes("B-1") && !$("#batch-archived-select").innerHTML.includes("A-1"), "only archived");
    check(!$("#batch-archived").classList.contains("hidden") && $("#btn-batch-archive").disabled, "the only one in use");
    b.archived = false;
    renderArchivedBatches([a, b], b);
    check($("#batch-archived").classList.contains("hidden") && !$("#btn-batch-archive").disabled && toasts.length === 1, "back");
    """)


@pytest.mark.parametrize("media,rewritable,engine", [
    ("cd", False, "xorriso"), ("cd", True, "xorriso"), ("bdr", False, "xorriso"), ("bdr", True, "growisofs"), ("dvd", False, "growisofs"), (None, False, "growisofs")])
def test_the_automatic_engine_is_the_same_on_the_server_and_the_page(media, rewritable, engine):
    from app.bluray import pick_burn_engine

    assert pick_burn_engine(media, rewritable) == engine
    run("const appSettings = {}; " + func("burnEngineFor") + f"""
    let picked = "auto"; const pickedBurnEngine = () => picked;
    window._lastDriveInfo = {{ guardrail: {{ is_rewritable: {str(rewritable).lower()} }} }};
    check(burnEngineFor({json.dumps(media)}) === "{engine}", "auto");
    picked = "growisofs";
    check(burnEngineFor({json.dumps(media)}) === ({json.dumps(media)} === "cd" ? "xorriso" : "growisofs"), "picked");
    """)


def test_the_old_default_engine_becomes_automatic_and_a_pick_stays(client):  # noqa: F811
    srv = client.srv
    assert srv._load_settings()["burn_engine"] == "auto"
    for old, now in (("growisofs", "auto"), ("xorriso", "xorriso")):
        srv.SETTINGS_FILE.write_text(json.dumps({"burn_engine": old}))
        client.post("/api/settings", data={"burn_speed": 4})  # another setting: no pick
        assert srv._load_settings()["burn_engine"] == now
    client.post("/api/settings", data={"burn_engine": "growisofs"})
    client.post("/api/settings", data={"burn_speed": 2})
    assert srv._load_settings()["burn_engine"] == "growisofs"


def test_assistants_get_the_engine_the_disc_needs(client, monkeypatch):  # noqa: F811
    import mcp_burn

    def eng(fmt, drive=None, cd=False, asked=None):
        return mcp_burn.burn_params(client.srv, None, asked, False, cd=cd, fmt=fmt, drive=drive)[1]

    bdr, bdre = ({"guardrail": {"status": "ok", "is_rewritable": rw}} for rw in (False, True))
    assert eng("bdr", {"guardrail": {"status": "empty"}}) == "auto"  # no disc yet: the burn decides
    assert [eng("bdr", bdr), eng("bdr", bdre), eng("dvd", bdr), eng("cd", cd=True)] == ["xorriso", "growisofs", "growisofs", "xorriso"]
    assert eng("bdr") == "auto" and eng("bdr", bdr, asked="growisofs") == "growisofs"


def test_projects_sort_by_name_or_keep_newest_first():
    run(func("sortProjects") + """
    const items = ["disc 10", "Disc 2", "apple", undefined].map((name) => ({ name }));
    check(sortProjects(items, "newest") === items, "as the server sent them");
    check(sortProjects(items, "name").map((x) => x.name).join() === ",apple,Disc 2,disc 10", "by name");
    check(items[0].name === "disc 10", "the list itself is not changed");
    """)
