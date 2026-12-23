"""A burn asked for by an assistant or the command line: the dry run says what is wrong with the disc, and the burn goes
only onto the disc that was in the drive when it was asked for."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cli"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_disc_id import make_output  # noqa: E402
from test_disc_id_b import SECTORS, client, drive, stamped_iso, used_snap  # noqa: E402,F401
from test_disc_slots import SER_A, SER_B, active, rw_batch, store  # noqa: E402,F401
from test_rw_serial import RW_GUARD  # noqa: E402

import holoburn  # noqa: E402

USED = {"status": "warn", "title": "Disc is Already Written (Not Blank)", "detail": "", "format": "dvd", "burn_allowed": False,
        "is_rewritable": False}
BLANK = {"status": "ok", "title": "", "detail": "", "format": "dvd", "burn_allowed": True, "is_rewritable": False}


def rw_snap(blank):
    return used_snap(media_type="DVD+RW", is_blank=blank, guardrail={**RW_GUARD, "burn_allowed": True})


@pytest.fixture()
def ask(client, monkeypatch):
    """ask() makes a burn request with a new key; ask.approve(request) is the owner's yes."""
    burns = client.srv.app.state.assistants.burns
    for d in (burns._reqs, burns._denied, burns._last_create):
        d.clear()
    started, keys = [], []

    def fake(kind, label, cmd, cwd, uses_drive=False, meta=None):
        started.append(meta)
        return client.srv.Job(id="s", kind=kind, title=label, cmd=[], cwd=str(cwd), meta=meta)

    monkeypatch.setattr(client.srv, "start_job", fake)

    def make():
        key = client.post("/api/assistants", json={"name": "named-disc", "where": "pytest", "type": "rest"}).json()
        keys.append(key["key"]["id"])
        r = client.post("/api/burn-requests", json={"iso_id": make_output(client.srv).name},
                        headers={"Authorization": f"Bearer {key['secret']}"})
        assert r.status_code == 202, r.text
        return r.json()["request"]

    make.approve = lambda req: client.post(f"/api/assistants/burn-requests/{req['id']}/approve", json={})
    make.started = started
    yield make
    for k in keys:
        client.post(f"/api/assistants/{k}/revoke")
    burns._reqs.clear()


def refused(ask, r):
    assert r.status_code == 409 and "changed since this burn was asked for" in r.json()["detail"], r.text
    assert r.json()["request"]["status"] == "pending" and not ask.started


def test_a_blank_rewritable_disc_swapped_for_a_used_one_is_not_overwritten(client, drive, store, ask):
    rw_batch(store)
    drive.snap = rw_snap(True)
    req = ask()
    assert not req["problems"] and "not used yet" in req["disc_note"]
    drive.snap = rw_snap(False)
    refused(ask, ask.approve(req))
    drive.snap = rw_snap(True)  # the first disc is back
    r = ask.approve(req)
    assert r.status_code == 200, r.text
    assert len(ask.started) == 1


def test_another_disc_of_the_batch_is_not_overwritten(client, drive, store, ask):
    rw_batch(store)
    b = active(store)
    b["slots"] = {"1": SER_A, "2": SER_B}
    store._save_batch(b)
    drive.snap = rw_snap(False)
    stamped_iso(drive.dev, "OLDISCAA", serial=SER_A, sectors=SECTORS)
    req = ask()
    assert req["disc_note"].startswith("ONYX-5·1")
    stamped_iso(drive.dev, "OLDISCAA", serial=SER_B, sectors=SECTORS)
    client.srv.forget_disc_id_read()
    refused(ask, ask.approve(req))


def test_the_same_disc_burns_and_a_request_without_a_disc_names_none(client, drive, store, ask):
    rw_batch(store)
    drive.snap = rw_snap(False)
    stamped_iso(drive.dev, "OLDISCAA", serial=SER_A, sectors=SECTORS)
    assert ask.approve(ask()).status_code == 200
    drive.snap = used_snap(no_disc=True, guardrail={"status": "empty", "burn_allowed": False})
    req = ask()
    assert req["problems"] == ["no disc in the drive"]
    drive.snap = rw_snap(True)  # put in afterwards
    r = ask.approve(req)
    assert r.status_code == 200, r.text


def test_the_dry_run_reports_a_used_disc_without_a_disc_id(client, monkeypatch):
    import mcp_burn

    iso = make_output(client.srv)

    async def info():
        return {"device_present": True, "busy": False, "is_blank": False, "no_disc": False, "guardrail": USED}

    monkeypatch.setattr(client.srv, "drive_info", info)
    pre = asyncio.run(mcp_burn.burn_preflight(client.srv, iso.name))
    assert pre["problems"] == ["the disc in the drive is not blank (Disc is Already Written (Not Blank))"]


def test_the_dry_run_reports_a_cd_image_that_does_not_fit(client, monkeypatch):
    import mcp_burn

    iso = make_output(client.srv, media_type="cd", preset="cd-r")

    async def info():
        return {"device_present": True, "busy": False, "is_blank": True, "no_disc": False, "capacity_sectors": 1000,
                "guardrail": {**BLANK, "format": "cd", "is_cd": True}}

    monkeypatch.setattr(client.srv, "drive_info", info)
    pre = asyncio.run(mcp_burn.burn_preflight(client.srv, iso.name))
    assert pre["media_type"] == "cd" and len(pre["problems"]) == 1 and "holds 1,000" in pre["problems"][0]


class FakeClient:
    def __init__(self, info):
        self.info = info

    def request(self, method, path, **kw):
        assert (method, path) == ("GET", "/api/drive/info")
        return self.info


@pytest.mark.parametrize("info, says", [
    ({"device_present": True, "not_answering": True, "message": "The drive is not answering."}, "not answering"),
    ({"device_present": True, "guardrail": USED}, "not blank"),
    ({"device_present": True, "guardrail": {**BLANK, "status": "ok"}, "disc_id_status": "stamped", "disc_id_message": "Goku"}, "already burned: Goku"),
    ({"device_present": True, "guardrail": BLANK}, None),
    ({"device_present": True, "guardrail": RW_GUARD, "disc_id_status": "stamped", "disc_id_message": "Goku"}, None),
])
def test_the_command_line_dry_run_says_why_the_disc_cannot_be_burned(info, says):
    problems, _ = holoburn.burn_problems(FakeClient(info), {"media_type": "dvd"})
    assert (says is None and not problems) or (len(problems) == 1 and says in problems[0])


def test_the_command_line_drive_info_says_that_the_drive_is_not_answering(capsys):
    args = type("Args", (), {"json": False, "quiet": False})()
    info = {"device_present": True, "not_answering": True, "message": "The drive stopped answering."}
    assert holoburn.cmd_drive_info(FakeClient(info), args) == holoburn.EXIT_OK
    assert "stopped answering" in capsys.readouterr().out
