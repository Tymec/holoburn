"""Fixes from the second look at the CD flow in the browser (mock drive): the 2D Art size cap on a CD, the burn dialog's drive
device and its single packet-writing note, the 3D preset menus on a CD batch."""

from __future__ import annotations

import io
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bluray  # noqa: E402
import cd_build as cb  # noqa: E402

HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/style.css").read_text(encoding="utf-8")

INFO_BLANK = """Drive: HL-DT-ST BD-RE BP60NB10
Current profile: CD-R (0x0009)
Disc status: empty, sessions 1, erasable False
Next writable address: LBA 0 (295232 sectors free)
ATIP: CD-R, lead-in start 97:24:01 (manufacturer code), last lead-out start 79:59:71 = LBA 359846
"""


def _func(name):
    m = re.search(rf"function {name}\b.*?\n}}\n", JS, re.S)
    assert m, f"no function {name}"
    return m.group(0)


# ── 1. 2D Art size on a CD ──


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import server

    with TestClient(server.app) as c:
        c.srv = server
        yield c


@pytest.fixture()
def started(client, monkeypatch):
    srv = client.srv
    jobs, dirs = [], []

    def fake(kind, title, cmd, cwd, **kw):
        dirs.append(Path(cwd))
        jobs.append((kind, cmd, kw.get("meta") or {}))
        return SimpleNamespace(to_dict=lambda: {"id": "t-1", "kind": kind, "title": title, "status": "queued", "log": []})

    monkeypatch.setattr(srv, "start_job", fake)
    yield jobs
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)


def _art(client, monkeypatch, **data):
    from PIL import Image

    monkeypatch.setattr(client.srv, "_load_batch", lambda: {"media": "cd", "capacity_sectors": 359846, "calibrated": False, "calibrated_preset": ""})
    b = io.BytesIO()
    Image.new("RGB", (40, 40), (255, 0, 0)).save(b, "PNG")
    return client.post("/api/generate/art2d", data={"name": f"cdf-{uuid.uuid4().hex[:8]}", "preset": "cd-80", **data}, files={"image_file": ("p.png", b.getvalue(), "image/png")})


@pytest.mark.parametrize("width", ["115.5", "116", "150", "240"])
def test_art2d_on_a_cd_refuses_a_size_over_the_115_mm_canvas(client, started, monkeypatch, width):
    r = _art(client, monkeypatch, width=width)
    assert r.status_code == 400
    assert "at most 115 mm on a CD" in r.json()["detail"] and "canvas" in r.json()["detail"]
    assert not started  # nothing was built


@pytest.mark.parametrize("width", ["5", "60", "113.6", "115"])
def test_art2d_on_a_cd_takes_every_size_up_to_the_canvas(client, started, monkeypatch, width):
    assert _art(client, monkeypatch, width=width).status_code == 200


def test_a_cd_without_a_size_still_defaults_to_the_data_ring(client, started, monkeypatch):
    assert _art(client, monkeypatch).status_code == 200
    assert cb.cd_default_width_mm(56.8) == 113.6


def test_a_dvd_keeps_its_240_mm_maximum(client, started, monkeypatch):
    monkeypatch.setattr(client.srv, "_load_batch", lambda: {"media": "dvd", "calibrated": False, "calibrated_preset": ""})
    b = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (40, 40), (255, 0, 0)).save(b, "PNG")
    r = client.post("/api/generate/art2d", data={"name": f"cdf-{uuid.uuid4().hex[:8]}", "preset": "", "width": "200"}, files={"image_file": ("p.png", b.getvalue(), "image/png")})
    assert r.status_code == 200, r.text  # 200 mm is fine for a DVD
    assert client.post("/api/generate/art2d", data={"name": "x", "preset": "", "width": "241"}, files={"image_file": ("p.png", b.getvalue(), "image/png")}).status_code == 400


def test_the_art_form_caps_and_explains_the_size_on_a_cd():
    assert "function art2dMaxWidth" in JS and "function syncArt2dWidthLimit" in JS
    assert "CD_PICTURE_SQUARE_MM" in _func("art2dMaxWidth")
    lim = _func("syncArt2dWidthLimit")
    assert "el.max" in lim and "setCustomValidity" in lim and "Too big" in lim
    assert "syncArt2dWidthLimit();" in _func("syncArt2dDefaultWidth")
    assert "art2dMaxWidth()" in _func("art2dLayout")
    assert 'id="art2d-width-note"' in HTML
    assert ".hint.is-over" in CSS


# ── 2. burn dialog: the real device, the packet note once ──


def test_no_dialog_hardcodes_the_drive_device():
    assert "/dev/sr0" not in JS.replace("(/dev/sr0 is only the default)", "")
    assert JS.count("driveDeviceHtml()") >= 4  # live-burn cancel, calibration burn, burn dialog (x1), plus the helper itself
    assert "function driveDevice()" in JS and "window._lastDriveInfo?.device" in _func("driveDevice")
    assert HTML.count("data-drive-device") == 2 and "Querying /dev/sr0" not in HTML
    assert "syncDriveDeviceLabels();" in re.search(r"async function loadDriveInfo\([^)]*\) \{.*?\n\}\n", JS, re.S).group(0)


def test_the_guardrail_sends_the_packet_note_apart_as_well():
    gr = bluray.analyze_drive_media(no_disc=False, is_blank=True, media_type="CD-R (0x0009)", mid=None, free_sectors=295232, raw_info=INFO_BLANK)
    assert gr["packet_note"] and "295,232 sectors for packet writing" in gr["packet_note"]
    assert gr["packet_note"] in gr["detail"]  # the drive panel still shows the whole detail
    other = bluray.analyze_drive_media(no_disc=False, is_blank=True, media_type="DVD-R", mid=None, free_sectors=2297888, raw_info="")
    assert other["packet_note"] is None


def test_the_burn_dialog_shows_the_packet_note_once():
    src = re.search(r"window\.burnItem = async.*?\n};\n", JS, re.S).group(0)
    assert src.index("const capLine") < src.index("let guardrailWarn")  # the capacity box is known before the info box is built
    assert ".replace(gr.packet_note" in src  # taken out of the info box when the capacity box has it
    assert src.count("gr?.packet_note") + src.count("gr.packet_note") >= 2
    assert src.count("packet writing") == 0  # the text itself comes from the server, one copy


# ── 3. the 3D preset menus on a CD batch ──


def test_3d_preset_menus_are_greyed_on_a_cd_and_live_again_after():
    lp = re.search(r"\$\$\(\"\.preset-select\"\)\.forEach\(\(sel\) => \{(.*?)\n  \}\);\n  syncBdrPanels", JS, re.S).group(1)
    assert "cdCtx && !cdOk && !isSettingsSel" in lp
    assert 'sel.disabled = true' in lp and 'Not for CD' in lp and "return;" in lp
    assert "sel.disabled = false" in lp and 'delete sel.dataset.cdOff' in lp  # no stale state on the next kind
    assert lp.index("sel.disabled = true") < lp.index("const cur =")  # no BD-R/DVD option is ever built for it
    sync = _func("syncMediaKind")
    assert "loadPresets()" in sync and "delete sel.dataset.userChanged" in sync


# ── 4. the media names in the dialogs never break across lines ──


def test_media_names_in_the_dialogs_do_not_wrap_at_the_hyphen():
    assert JS.count("white-space:nowrap") >= 2  # the CD-R / DVD-R span of the calibration dialog and the media name of the burn dialog
    assert 'white-space:nowrap">${cdBurn ? "CD-R" : "DVD-R"}' in JS
    burn = re.search(r"window\.burnItem = async.*?\n};\n", JS, re.S).group(0)
    assert "white-space:nowrap" in burn and "<strong" in burn


# ── 5. the drive panel reads the drive again when a drive job ends ──


def test_the_drive_is_read_again_when_a_drive_job_ends():
    attach = _func("attachJob")
    done = attach[attach.index('["done", "failed", "cancelled"].includes(msg.status)'):]
    assert "jobFinished(jobId)" in done  # also run when the server no longer knows the job
    finished = _func("jobFinished")
    assert "currentJobInfo?.uses_drive" in finished and "loadDriveInfo()" in finished
