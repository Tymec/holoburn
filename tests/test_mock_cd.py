"""The CD side of the mock drive (docs/specs/cd-support.md section 7): the ATIP line, packet-write free blocks, CD speeds,
the xorriso capacity check, `discprobe --media cd` and the cd-spindle scenario. Nothing here touches a drive."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import bluray  # noqa: E402
import media_kinds  # noqa: E402
from mock_drive import profiles, render, scenario  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, default_state, new_disc  # noqa: E402

DEV = "/dev/sr0"
ATIP = 359_846


def state_with(disc, **over):
    st = default_state(speed=200)
    st["drive"].update(profile="pioneer-bdr-ud03", tray="closed")
    st["discs"] = {"d1": new_disc(disc, **over)}
    st["drive"]["slot"] = "d1"
    return st


class Rig:
    def __init__(self, tmp_path, state):
        self.tmp = tmp_path
        self.backend = MockBackend(MockState(tmp_path / "mock" / "state.json", initial=state))

    def run(self, cmd, timeout=60):
        wrapped = self.backend.job_command("burn", cmd)
        p = subprocess.run(wrapped, env=self.backend.env(), cwd=str(self.tmp), capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr

    def iso(self, sectors):
        path = self.tmp / "image.iso"
        with open(path, "wb") as fh:
            fh.truncate(sectors * 2048)
        return path

    def xorriso(self, iso, dummy=False):
        cmd = ["xorriso", "-as", "cdrecord", "-v", f"dev={DEV}", "speed=4", "-dao", "-nopad"]
        return cmd + (["-dummy"] if dummy else []) + [str(iso)]


def info(state):
    return render.discprobe_info(state, DEV)


def test_info_text_has_atip_msf_packet_free_and_cd_speeds():
    text = info(state_with("cd-r"))
    assert f"last lead-out start 79:59:71 = LBA {ATIP}" in text
    assert f"Next writable address: LBA 0 ({ATIP // 39 * 32} sectors free)" in text and ATIP // 39 * 32 == 295_232
    kbs = [int(line.split("write ")[1].split(" ")[0]) for line in text.splitlines() if line.startswith("Write speed")]
    assert kbs == [4234, 2822, 1411, 706]


def test_app_parsers_read_the_mock_text():
    text = info(state_with("cd-r"))
    atip = bluray.parse_atip(text)
    assert atip["capacity_sectors"] == ATIP and atip["media_id"] == "ATIP 97:24:01"


def test_a_74_minute_blank_has_its_own_capacity():
    text = info(state_with("cd-r-74"))
    assert "= LBA 333000" in text and f"({333_000 // 39 * 32} sectors free)" in text
    assert render._msf(333_000 + 150) == "74:02:00"


def test_cd_rw_keeps_the_plain_free_count():
    assert f"({profiles.CD_SECTORS} sectors free)" in info(state_with("cd-rw"))


def test_xorriso_on_cd_refuses_an_image_above_the_atip_capacity(tmp_path):
    rig = Rig(tmp_path, state_with("cd-r"))
    rc, out = rig.run(rig.xorriso(rig.iso(ATIP + 3)))
    assert rc != 0 and f"exceeds free space on media {ATIP}s" in out


def test_xorriso_on_cd_takes_the_whole_atip_capacity(tmp_path):
    rig = Rig(tmp_path, state_with("cd-r"))
    rc, out = rig.run(rig.xorriso(rig.iso(ATIP)))
    assert rc == 0, out
    rc, out = Rig(tmp_path, state_with("cd-r")).run(rig.xorriso(rig.iso(ATIP), dummy=True))
    assert rc == 0, out


def test_growisofs_on_cd_still_fails(tmp_path):
    rig = Rig(tmp_path, state_with("cd-r"))
    rc, out = rig.run(["growisofs", "-speed=4", "-Z", f"{DEV}={rig.iso(4096)}"])
    assert rc != 0 and "not recognized as recordable DVD" in out


# ---------------------------------------------------------------- discprobe --media cd


def probe(rig, *args):
    return rig.run(["python3", "-m", "discprobe", *map(str, args)])


def test_discprobe_random_cd_defaults_to_the_atip_capacity(tmp_path):
    rig = Rig(tmp_path, state_with("cd-r"))
    out_iso = tmp_path / "random-cd.iso"
    rc, out = probe(rig, "random", "--media", "cd", "--output", out_iso)
    assert rc == 0, out
    assert out_iso.stat().st_size == 359_600 * 2048  # what disc-probe makes for an 80 minute blank (ATIP less 246)
    rc, out = probe(rig, "random", "--media", "cd", "--sectors", 300_000, "--output", out_iso)
    assert rc == 0 and out_iso.stat().st_size == 300_000 * 2048


def written_cd(tmp_path, sectors=ATIP):
    return Rig(tmp_path, state_with("cd-r", state="finalized", written_sectors=sectors))


def test_discprobe_geo_and_disexport_cd_make_a_cd_preset_with_sectors(tmp_path):
    rig = written_cd(tmp_path)
    rc, out = probe(rig, "geo", "--drive", DEV, "--media", "cd")
    assert rc == 0, out
    summ = json.loads(sorted((tmp_path / "results").glob("geo-*"))[-1].joinpath("summary.json").read_text())
    assert summ["fit"]["media"] == "cd" and summ["args"]["media"] == "cd"
    target = tmp_path / "presets.json"
    rc, out = probe(rig, "disexport", "--geo", "latest", "--media", "cd", "--sectors", ATIP, "--install", "--dis-presets", target)
    assert rc == 0, out
    doc = json.loads(target.read_text())
    (entry,) = doc["cdPresets"]
    assert entry["sectors"] == ATIP and doc["dvdPresets"] == [] and doc["bluRayPresets"] == []
    assert media_kinds.cd_entry_sectors(entry) == ATIP
    assert abs(entry["innerRadiusMm"] - 24.5) < 1e-9 and abs(entry["outerRadiusMm"] - 56.8) < 1e-6
    rc, out = probe(rig, "disexport", "--geo", "latest", "--media", "dvd", "--sectors", ATIP)
    assert rc != 0 and "does not match" in out


def test_discprobe_geo_cd_refuses_a_dvd_and_a_blank(tmp_path):
    dvd = Rig(tmp_path, state_with("dvd-r", state="finalized", written_sectors=2_298_496))
    rc, out = probe(dvd, "geo", "--media", "cd")
    assert rc != 0 and "not a CD" in out
    blank = Rig(tmp_path, state_with("cd-r"))
    rc, out = probe(blank, "geo", "--media", "cd")
    assert rc != 0 and "blank" in out


def test_discprobe_timing_cd(tmp_path):
    rc, out = probe(written_cd(tmp_path), "timing", "--drive", DEV, "--media", "cd")
    assert rc == 0, out


# ---------------------------------------------------------------- the scenario


def test_cd_spindle_scenario_validates_and_applies(tmp_path, monkeypatch):
    monkeypatch.setenv("HOLOBURN_MOCK", "1")
    st = MockState(tmp_path / "mock" / "state.json", initial=default_state(speed=200))
    assert "cd-spindle" in {s["name"] for s in scenario.list_scenarios(st)}
    scn = scenario.validate(scenario.read_scenario(st, "cd-spindle"))
    assert scn["seed"] == "cd-spindle" and [d["type"] for d in scn["desk"]] == ["cd-r", "cd-r-74", "dvd-r"]
    scenario.apply(st, scn)
    snap = st.snapshot()
    assert snap["discs"][snap["drive"]["slot"]]["type"] == "cd-r"


def test_cd_spindle_seed_is_one_uncalibrated_cd_batch(tmp_path, monkeypatch):
    monkeypatch.setenv("HOLOBURN_MOCK", "1")
    from mock_drive import seed

    seed.seed("cd-spindle", tmp_path)
    store = json.loads((tmp_path / "batches.json").read_text())
    (b,) = store["batches"]
    assert b["media"] == "cd" and b["total"] == 10 and b["calibrated"] is False and b["capacity_sectors"] == ATIP
