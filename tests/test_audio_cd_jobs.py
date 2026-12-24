"""cdrdao under the job runner (docs/specs/native-playback.md, slice CD-3): it must never reload a disc, and the serial of the
disc goes into the picture track. No drive: a small script or the mock drive stands in for cdrdao."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]

import disc_id  # noqa: E402
from mock_drive.backend import tail_bytes  # noqa: E402
from test_audio_cd_burn import RELOAD, mock  # noqa: E402,F401
from test_interrupted_burn import batch, burn_job, client, records, rig as job_rig, run as run_job  # noqa: E402,F401


def test_a_disc_that_is_not_blank_never_makes_cdrdao_reload(job_rig):
    """The stand-in does what cdrdao does: print the line, wait for Enter (or a closed input), then move the tray."""
    moved = job_rig.tmp / "tray-moved"
    script = f"import sys, pathlib; sys.stdin.read(1); pathlib.Path({str(moved)!r}).write_text('x'); sys.exit(1)"
    job = burn_job(job_rig, RELOAD, then=script, engine="cdrdao", stamp_serial=False)
    t0 = time.monotonic()
    run_job(job_rig, job)
    assert job.status == "failed" and time.monotonic() - t0 < 20
    assert not moved.exists()
    assert any("Nothing was written" in line for line in job.logs)
    assert job_rig.srv._drive_rejected_media(job)  # the disc is not logged as wasted


def test_mock_through_the_real_job_runner(mock, job_rig, monkeypatch):
    srv = job_rig.srv
    monkeypatch.setattr(srv, "_drive", lambda: mock.backend)
    monkeypatch.setattr(srv.drive_backend, "guarded_job_command", lambda _be, kind, cmd: mock.backend.job_command(kind, cmd))
    meta = {"engine": "cdrdao", "iso_path": str(mock.full), "stamp_path": str(mock.picture), "media_type": "cd"}
    job = burn_job(job_rig, **meta)
    job.cmd = mock.cmd()
    run_job(job_rig, job)
    assert job.status == "done", job.logs
    on_disc = disc_id.parse_tail(tail_bytes(mock.disc()))
    assert on_disc.iso_id == "A" * 8 and on_disc.disc_serial  # this disc's serial was in the picture track
    assert disc_id.read_id_from(mock.picture).disc_serial is None and records(job_rig) == []
    again = burn_job(job_rig, **meta)
    again.id, again.cmd = "j2", mock.cmd()
    run_job(job_rig, again)
    assert again.status == "failed" and "tray opened" not in mock.events()
    assert disc_id.parse_tail(tail_bytes(mock.disc())).disc_serial == on_disc.disc_serial
