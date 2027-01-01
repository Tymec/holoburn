"""Disc images that something still needs (a waiting burn request, a queued Mixtape copy, a build) and images that a stop
of the server left half built."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import func, run  # noqa: E402
from test_iso_cleanup import burn, client, fake_burn, make_output, report, rows, settings  # noqa: E402,F401


@pytest.fixture()
def request_burn(client):
    burns = client.srv.app.state.assistants.burns
    for d in (burns._reqs, burns._denied, burns._last_create):
        d.clear()

    def make(iso):
        snapshot = {"iso_id": iso.parent.name, "iso_path": str(iso), "iso_name": iso.name}
        return burns.create(key={"id": "k1", "name": "k", "prefix": "p"}, source="mcp", snapshot=snapshot)

    yield make
    burns._reqs.clear()


def put_job(client, status, finished=False, **meta):
    job = client.srv.Job(id="j1", kind="mixtape-splice", title="t", cmd=[], cwd="/", status=status, meta=meta)
    if finished:
        job.finished_at = 1.0
    client.srv.JOBS["j1"] = job
    return job


def image(client, name="o"):
    d = make_output(client, name)
    burn(client, name)
    return d, next(d.glob("*.iso"))


def listed(client, name="o"):
    return next(i for i in client.get("/api/outputs").json()["items"] if i["id"] == name)


# ───────────────────────── a burn request that waits for the owner ─────────────────────────


def test_cleanup_keeps_an_iso_with_a_waiting_burn_request(client, request_burn):
    _, iso = image(client)
    req = request_burn(iso)
    row = rows(report(client))["o"]
    assert not row["cleanable"] and "burn request" in row["reason"]
    assert client.delete("/api/iso-cleanup").json()["freed_bytes"] == 0 and iso.is_file()

    client.srv.app.state.assistants.burns._reqs[req["id"]]["status"] = "denied"
    assert rows(report(client))["o"]["cleanable"]


def test_after_burn_keeps_an_iso_with_a_waiting_burn_request(client, request_burn):
    settings(client, delete_iso_after_burn="true")
    _, iso = image(client)
    request_burn(iso)
    assert "burn request" in fake_burn(client, "o")[-1] and iso.is_file()


def test_the_owner_can_still_delete_it_by_hand(client, request_burn):
    d, iso = image(client)
    request_burn(iso)
    assert client.delete("/api/outputs/o").status_code == 200 and not d.exists()


# ───────────────────────── a Mixtape copy that still reads its source ─────────────────────────


@pytest.mark.parametrize("status", ["queued", "running", "cancelled"])  # a cancelled copy reads on until it has stopped
def test_the_source_of_a_copy_is_kept_until_the_copy_is_done(client, status):
    d, iso = image(client)
    job = put_job(client, status, output_dir="o-mixtape", source_dir="o")
    assert not rows(report(client))["o"]["cleanable"]
    for r in (client.delete("/api/outputs/o"), client.post("/api/outputs/o/rename", data={"name": "new"})):
        assert r.status_code == 409 and "copy of this disc image" in r.json()["detail"]
    assert iso.is_file()

    job.finished_at = 1.0
    assert rows(report(client))["o"]["cleanable"]
    assert client.delete("/api/outputs/o").status_code == 200 and not d.exists()


# ───────────────────────── a build ─────────────────────────


def test_an_image_is_not_deleted_while_it_is_built(client):
    d, iso = image(client)
    (d / client.srv.BUILDING).touch()
    job = put_job(client, "queued", output_dir="o", iso=str(iso))
    job.kind = "generate"
    r = client.delete("/api/outputs/o")
    assert r.status_code == 409 and "still being built" in r.json()["detail"] and iso.is_file()
    job.finished_at = 1.0
    assert client.delete("/api/outputs/o").status_code == 200


def test_a_build_cut_off_by_a_server_stop_is_labelled_and_can_be_deleted(client):
    d, iso = image(client)
    marker = d / client.srv.BUILDING
    marker.touch()
    assert listed(client)["unfinished"] is False  # began after this start
    before = client.srv._IMPORTED_AT - 60
    os.utime(marker, (before, before))
    item = listed(client)
    assert item["unfinished"] is True and item["unfinished_bytes"] == 4096 and item["iso_name"] is None

    put_job(client, "running", output_dir="o")
    assert listed(client)["unfinished"] is False
    client.srv.JOBS.clear()
    assert client.delete("/api/outputs/o").status_code == 200 and not d.exists()


def test_a_finished_image_is_not_unfinished(client):
    image(client)
    assert listed(client)["unfinished"] is False


def test_the_list_says_unfinished_instead_of_building():
    base = {"id": "a", "name": "a", "kind": "hologram", "previews": [], "iso_name": None}
    stubs = """
      const outState = { items: [], openId: "a", targetId: null, seeded: true };
      const OUT_DISC_KINDS = new Set(["hologram"]), GO_ICON = "", appSettings = {};
      const renderBurnTarget = () => {}, outIsBdr = () => false, outIsCd = () => false, outKind = () => "", outThumb = () => "";
      const fmtBytes = (n) => `${n} B`, isCalibrationIso = () => false;
    """
    run(stubs + func("audioCdText") + func("renderOutputs") + f"""
      const show = (more) => {{ outState.items = [{{ ...{json.dumps(base)}, ...more }}]; renderOutputs(); return $("#outputs-list").innerHTML; }};
      const cut = show({{ unfinished: true, unfinished_bytes: 77 }});
      check(cut.includes(">Unfinished<") && cut.includes("77 B") && !cut.includes("Building…"), "a cut-off build is unfinished");
      check(cut.includes("not complete"), "the open card says why");
      check(show({{ unfinished: false, building: true }}).includes("Building…"), "a running build");
      check(show({{ unfinished: false, building: false }}).includes(">Incomplete<"), "no job owns it");
    """)
