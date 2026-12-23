"""The fake burner (docs/specs/mock-drive.md section 3.4, WP3): the child process MockBackend.job_command() runs in place
of growisofs and `xorriso -as cdrecord`. Nothing here touches a drive. Run inside the app image:
    python -m pytest -q -p no:cacheprovider tests/test_mock_burner.py
"""

import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import disc_id  # noqa: E402
from mock_drive.backend import MockBackend  # noqa: E402
from mock_drive.state import MockState, arm_fault, default_state, new_disc  # noqa: E402

DEV = "/dev/sr0"
ISO_SECTORS = 4096  # 8 MiB: a quick burn at speed 200
ISO_ID = "BURNTEST"


def make_state(disc="dvd-r", profile="pioneer-bdr-ud03", tray="closed", **over):
    st = default_state(speed=200)
    st["drive"].update(profile=profile, tray=tray)
    if disc is None:
        st["discs"], st["drive"]["slot"] = {}, None
    else:
        st["discs"] = {"d1": new_disc(disc, **over)}
        st["drive"]["slot"] = "d1"
    return st


class Rig:
    def __init__(self, tmp_path, state):
        self.tmp = tmp_path
        self.backend = MockBackend(MockState(tmp_path / "mock" / "state.json", initial=state))
        self.state = self.backend.state
        self.iso = tmp_path / "disc.iso"
        self.make_iso()

    def make_iso(self, sectors=ISO_SECTORS):
        data = bytearray(os.urandom(2048 * sectors))
        data[-disc_id.DISC_ID_SECTORS * 2048:] = b"\0" * (disc_id.DISC_ID_SECTORS * 2048)
        self.iso.write_bytes(bytes(data))
        assert disc_id.stamp_iso(self.iso, "A" * 8, "mock", "B" * 8)

    def growisofs(self, speed=2):
        return ["growisofs", "-use-the-force-luke=notray", "-dvd-compat", f"-speed={speed}", "-Z", f"{DEV}={self.iso}"]

    def xorriso(self, speed=2, dummy=False, eject=False, bd=False):
        cmd = ["xorriso", "-as", "cdrecord", "-v", f"dev={DEV}", f"speed={speed}{'b' if bd else ''}", "-dao", "-nopad"]
        if dummy:
            cmd.append("-dummy")
        if eject:
            cmd.append("-eject")
        return cmd + [str(self.iso)]

    def popen(self, cmd):
        return subprocess.Popen(self.backend.job_command("burn", cmd), env=self.backend.env(), cwd=str(self.tmp),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)  # bytes: keep the \r of the progress lines

    def run(self, cmd, timeout=60):
        p = self.popen(cmd)
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out.decode()

    def disc(self, key="d1"):
        return self.state.snapshot()["discs"][key]

    def events(self):
        return "\n".join(e["text"] for e in self.state.snapshot()["events"])

    def arm(self, name, **args):
        with self.state.edit() as d:
            arm_fault(d, name, args)


def wait_for(rig, text, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and text not in rig.events():
        time.sleep(0.05)


@pytest.fixture()
def rig(tmp_path):
    return Rig(tmp_path, make_state())


# ---------------------------------------------------------------- the wrapped command


def test_job_command_wraps_the_real_command_line(rig):
    cmd = rig.growisofs()
    wrapped = rig.backend.job_command("burn", cmd)
    assert wrapped[:3] == [sys.executable, "-m", "mock_drive.burner"] and wrapped[3:] == ["--", *cmd]
    env = rig.backend.env()
    assert env["HOLOBURN_MOCK"] == "1" and env["HOLOBURN_MOCK_STATE"] == str(rig.state.path)


def test_the_burner_refuses_to_run_outside_the_mock(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOLOBURN_MOCK")}
    env["PYTHONPATH"] = str(ROOT / "app")
    p = subprocess.run([sys.executable, "-m", "mock_drive.burner", "--", "growisofs"], env=env, capture_output=True, text=True)
    assert p.returncode == 2 and "HOLOBURN_MOCK=1" in p.stdout


# ---------------------------------------------------------------- a good burn


def test_growisofs_burn_prints_the_real_lines_and_finalizes_the_disc(rig):
    rc, out = rig.run(rig.growisofs(speed=4))
    assert rc == 0, out
    assert "Executing 'builtin_dd" in out and '"Current Write Speed" is 4.0x1352KBps' in out
    assert "flushing cache" in out and "closing disc" in out and "reloading tray" not in out
    pcts = [float(x) for x in re.findall(r"\((\s*[\d.]+)%\)", out)]
    assert pcts and pcts == sorted(pcts) and pcts[-1] == 100.0 and "\r" in out
    disc = rig.disc()
    assert disc["state"] == "finalized" and disc["written_sectors"] == ISO_SECTORS and disc["tail"]
    assert rig.state.snapshot()["drive"]["tray"] == "closed"  # growisofs without -eject leaves the tray alone


def test_xorriso_burn_progress_and_closing_lines(rig):
    rc, out = rig.run(rig.xorriso(speed=4))
    assert rc == 0, out
    assert "Starting to write CD/DVD/BD at speed 4x" in out and "Writing: " in out and "100.0%" in out
    assert "Closing track/session" in out and "completed successfully" in out
    assert rig.disc()["state"] == "finalized"


def test_the_speed_is_the_fastest_the_drive_writes_not_above_the_request(rig):
    rc, out = rig.run(rig.growisofs(speed=16))  # the UD03 writes DVD-R at 2,4,6,8
    assert rc == 0 and '"Current Write Speed" is 8.0x' in out


def test_eject_option_opens_the_tray_at_the_end(rig):
    rc, out = rig.run(rig.xorriso(eject=True))
    assert rc == 0 and rig.state.snapshot()["drive"]["tray"] == "open"


def test_disc_id_round_trip_the_tail_is_what_the_iso_carries(rig):
    rc, out = rig.run(rig.growisofs())
    assert rc == 0, out
    tail = rig.backend.read_tail(5)
    rec = disc_id.parse_tail(tail)
    assert rec is not None and rec.iso_id == "A" * 8 and rec.disc_serial == "B" * 8
    assert tail[-2048 * disc_id.READ_SECTORS:] == rig.iso.read_bytes()[-2048 * disc_id.READ_SECTORS:]


def test_a_burn_logs_events_for_the_mock_page(rig):
    rig.run(rig.growisofs())
    text = rig.events()
    assert "growisofs disc.iso" in text and "burn done: d1 finalized" in text


# ---------------------------------------------------------------- laser off


def test_dummy_run_writes_nothing(rig):
    rc, out = rig.run(rig.xorriso(dummy=True))
    assert rc == 0, out
    assert "-dummy mode" in out and "prevented actual writing" in out
    disc = rig.disc()
    assert disc["state"] == "blank" and not disc["written_sectors"] and not disc["tail"]


def test_dummy_is_refused_on_media_that_cannot_simulate(tmp_path):
    r = Rig(tmp_path, make_state("dvd+r"))
    rc, out = r.run(r.xorriso(dummy=True))
    assert rc == 5 and "Simulated writing is not possible" in out
    assert r.disc()["state"] == "blank"


def test_dummy_ignores_burn_faults(rig):
    rig.arm("usb_disconnect", at=10)
    rc, out = rig.run(rig.xorriso(dummy=True))
    assert rc == 0 and rig.state.snapshot()["drive"]["connected"] is True
    assert "usb_disconnect" in rig.state.snapshot()["faults"]  # still armed for the real burn


# ---------------------------------------------------------------- refusals before writing


@pytest.mark.parametrize("fix,marker", [
    (lambda st: st["drive"].update(tray="open"), "no media mounted"),
    (lambda st: st["drive"].update(slot=None), "no media mounted"),
    (lambda st: st["discs"]["d1"].update(state="finalized", written_sectors=2_000_000), "not blank"),
])
def test_refusals_before_writing(tmp_path, fix, marker):
    st = make_state()
    fix(st)
    r = Rig(tmp_path, st)
    rc, out = r.run(r.growisofs())
    assert rc == 1 and marker in out
    assert r.disc()["state"] != "partial"


def test_no_room_on_the_disc(tmp_path):
    r = Rig(tmp_path, make_state())
    with open(r.iso, "r+b") as fh:  # a sparse file: the burner only looks at its size and its tail
        fh.truncate((2_298_496 + 4096) * 2048)
    rc, out = r.run(r.growisofs())
    assert rc == 1 and "blocks are free" in out


def test_missing_iso(rig):
    rig.iso.unlink()
    rc, out = rig.run(rig.growisofs())
    assert rc == 1 and "unable to open64" in out


def test_drive_that_does_not_write_the_media(tmp_path):
    r = Rig(tmp_path, make_state("bd-r-htl", profile="lg-gh24nsd5"))  # the LG writes no BD
    rc, out = r.run(r.growisofs())
    assert rc == 1 and "media is not recognized" in out


# ---------------------------------------------------------------- faults the burner owns


def test_media_not_recognized_uses_the_apps_marker_and_leaves_the_blank_alone(rig):
    import server
    rig.arm("media_not_recognized")
    rc, out = rig.run(rig.growisofs())
    assert rc == 1
    assert any(m in out.lower() for m in server.REJECTED_MEDIA_MARKERS)  # _drive_rejected_media(): the blank is not used up
    assert rig.disc()["state"] == "blank"
    assert "media_not_recognized" not in rig.state.snapshot()["faults"]  # once


def test_usb_disconnect_midway_voids_the_disc_and_unplugs_the_drive(rig):
    rig.arm("usb_disconnect", at=40)
    rc, out = rig.run(rig.growisofs())
    assert rc == 255 and "failed with SK=4h/ASC=08h" in out
    snap = rig.state.snapshot()
    assert snap["drive"]["connected"] is False
    disc = snap["discs"]["d1"]
    assert disc["state"] == "partial" and 0 < disc["written_sectors"] < ISO_SECTORS and not disc["tail"]


def test_buffer_underrun_fails_and_voids(rig):
    rig.arm("buffer_underrun", at=60)
    rc, out = rig.run(rig.growisofs())
    assert rc == 1 and "ASC=0Ch" in out
    assert rig.disc()["state"] == "partial" and rig.state.snapshot()["drive"]["connected"] is True


def test_buffer_underrun_xorriso_exit_code(rig):
    rig.arm("buffer_underrun", at=60)
    rc, out = rig.run(rig.xorriso())
    assert rc == 5 and "loss of streaming" in out


def test_slow_burn_takes_longer(tmp_path):
    def took(arm):
        r = Rig(tmp_path / ("slow" if arm else "fast"), make_state())
        with r.state.edit() as d:
            d["speed"] = 2
        r.make_iso(sectors=2048 * 8)
        if arm:
            r.arm("slow_burn", factor=4)
        t = time.monotonic()
        rc, _ = r.run(r.growisofs(speed=8), timeout=120)
        assert rc == 0
        return time.monotonic() - t
    (tmp_path / "slow").mkdir()
    (tmp_path / "fast").mkdir()
    assert took(True) > took(False) * 2


def test_stall_hangs_until_sigterm_then_the_disc_is_partial(rig):
    rig.arm("stall", at=30)
    p = rig.popen(rig.growisofs())
    wait_for(rig, "stalled at")
    assert "stalled at" in rig.events()
    time.sleep(0.5)
    assert p.poll() is None  # never exits on its own
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=20)
    assert p.returncode == -signal.SIGTERM  # the way a real tool killed by Job cancel ends
    assert rig.disc()["state"] == "partial"


def test_cancel_midway_voids(tmp_path):
    r = Rig(tmp_path, make_state())
    with r.state.edit() as d:
        d["speed"] = 5
    r.make_iso(sectors=2048 * 16)
    p = r.popen(r.growisofs(speed=2))
    wait_for(r, "growisofs disc.iso")
    time.sleep(0.5)
    p.send_signal(signal.SIGTERM)
    out, _ = p.communicate(timeout=20)
    assert p.returncode == -signal.SIGTERM and b"%" in out
    assert r.disc()["state"] == "partial" and r.disc()["written_sectors"] < 2048 * 16


def test_opening_the_tray_during_a_burn_is_a_write_error(tmp_path):
    r = Rig(tmp_path, make_state())
    with r.state.edit() as d:
        d["speed"] = 5
    r.make_iso(sectors=2048 * 16)
    p = r.popen(r.growisofs(speed=2))
    wait_for(r, "growisofs disc.iso")
    time.sleep(0.5)
    with r.state.edit() as d:
        d["drive"]["tray"] = "open"
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 1 and b"No medium found" in out
    assert r.disc()["state"] == "partial"


# ---------------------------------------------------------------- BD and the app's job runner


def test_bd_burn_uses_bd_speed_units(tmp_path):
    r = Rig(tmp_path, make_state("bd-r-htl"))
    rc, out = r.run(r.xorriso(speed=2, bd=True))
    assert rc == 0, out
    assert "speed 2x" in out and "xB" in out
    assert r.disc()["state"] == "finalized"


def test_the_job_runner_streams_the_burn_and_the_batch_counts_it(tmp_path, monkeypatch):
    """The app's own _run_job over the fake burner: log lines, progress and a good disc in the batch."""
    import asyncio
    import drive_backend
    import server
    from assistants import current_actor

    r = Rig(tmp_path, make_state())
    monkeypatch.setattr(drive_backend, "_backend", r.backend)
    monkeypatch.setattr(server, "DISC_DEVICE", DEV)

    async def go():
        tok = current_actor.set(None)
        try:
            job = server.start_job("burn", "t", r.growisofs(), tmp_path, uses_drive=True, meta={"iso": str(r.iso)})
            for _ in range(600):
                if job.status in ("done", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.1)
            return job
        finally:
            current_actor.reset(tok)

    job = asyncio.run(go())
    assert job.status == "done", job.logs[-5:]
    assert any("closing disc" in line for line in job.logs)


# ---------------------------------------------------------------- a used rewritable disc


@pytest.mark.parametrize("disc,cmd,text", [
    ("dvd+rw", lambda r: r.growisofs(), "already carries isofs"),
    ("cd-rw", lambda r: r.xorriso(speed=10), "closed media with data detected"),
])
def test_a_used_rewritable_disc_is_refused_without_the_overwrite_option(tmp_path, disc, cmd, text):
    import server

    r = Rig(tmp_path, make_state(disc, profile="lg-gh24nsd5", state="finalized", written_sectors=1000))
    rc, out = r.run(cmd(r))
    assert rc != 0 and text in out and r.disc()["written_sectors"] == 1000
    assert any(m in out.lower() for m in server.REJECTED_MEDIA_MARKERS)  # the app knows that nothing was written

    argv = cmd(r)
    argv.insert(1 if argv[0] == "growisofs" else 3, "-use-the-force-luke=tty" if argv[0] == "growisofs" else "blank=as_needed")
    rc, out = r.run(argv)
    assert rc == 0 and r.disc()["written_sectors"] == ISO_SECTORS, out


def test_a_blank_rewritable_disc_needs_no_option(tmp_path):
    r = Rig(tmp_path, make_state("dvd+rw", profile="lg-gh24nsd5"))
    assert r.run(r.growisofs())[0] == 0


def test_the_drive_profile_of_a_scenario_reaches_the_burner_and_a_new_start(tmp_path):
    from mock_drive import controls, profiles, scenario
    from mock_drive.state import drive_profile

    r = Rig(tmp_path, make_state())
    scenario.apply(r.state, {"name": "s", "speed": 200, "profiles": {"mine": {"based_on": "lg-gh24nsd5", "label": "My drive"}},
                             "drive": {"profile": "mine"}, "desk": [{"id": "d1", "type": "dvd-r"}], "slot": "d1"})
    rc, out = r.run(r.growisofs())
    assert rc == 0, out
    assert "mine" not in profiles.PROFILES
    again = MockState(r.state.path)  # as after a restart of the server
    assert drive_profile(again.snapshot())["label"] == "My drive"
    saved = scenario.export(again, "copy")
    assert scenario.validate(saved)["profiles"]["mine"]["label"] == "My drive"
    with again.edit() as d:
        controls.set_drive(d, {"profile": "pioneer-bdr-ud03"})
        controls.set_drive(d, {"profile": "mine"})
        controls.tray(d, {"action": "open"})
