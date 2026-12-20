"""The other tests build many discs in one data folder. The Settings limits (Max queued jobs, Max ISO storage) would
refuse them, so the check is switched off for them (a test that wants it back uses `server.check_generation_limits.real`).
test_queue_limits.py runs the real check."""

import os
import shutil
import sys
import tempfile

import pytest

# The one data folder of this test process (many test modules `setdefault` HOLOBURN_DATA_DIR to a temp dir when they are
# imported, so the first one won). Made here so it can be removed at the end: the built discs in it take over a GB, and
# leaving one behind per run filled /tmp (a tmpfs). A folder given from outside is the caller's and stays.
# Each process gets its own: an xdist worker inherits the controller's environment, and sharing one folder races.
_OWN_DATA_DIR = None
_owner = os.environ.get("HOLOBURN_TEST_DATA_OWNER")
if not os.environ.get("HOLOBURN_DATA_DIR") or (_owner and _owner != str(os.getpid())):
    _OWN_DATA_DIR = tempfile.mkdtemp(prefix="hd-test-")
    os.environ["HOLOBURN_DATA_DIR"] = _OWN_DATA_DIR
    os.environ["HOLOBURN_TEST_DATA_OWNER"] = str(os.getpid())


def pytest_sessionfinish(session, exitstatus):
    if _OWN_DATA_DIR:
        shutil.rmtree(_OWN_DATA_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_leaked_jobs():
    """server.JOBS is a process-wide dict, and a job a test leaves "queued" or "running" (its event loop closed with the
    test client, or `_run_job` was stubbed) makes later tests of the same xdist worker see a busy server: the mock seed
    route answers 409 "A job is queued or running", the drive lock is held. A test should wait for or remove its jobs;
    this drops the ones it forgot (quietly: many tests put a fake running job there on purpose).

    Defined first on purpose: it is then set up before `monkeypatch` and torn down after it, so a test's patched JOBS dict
    is already put back when this looks."""
    server = sys.modules.get("server")
    before = set(server.JOBS) if server is not None else set()
    yield
    server = sys.modules.get("server")
    if server is None:
        return
    for jid, job in list(server.JOBS.items()):
        if jid not in before and job.status in ("queued", "running"):
            server.JOBS.pop(jid, None)
            if jid in server.JOB_ORDER:
                server.JOB_ORDER.remove(jid)


@pytest.fixture(autouse=True)
def _no_build_limits(request, monkeypatch):
    server = sys.modules.get("server")
    if server is not None and request.module.__name__ != "test_queue_limits":
        real = server.check_generation_limits

        def off(*args, **kwargs):
            return None

        off.real = real
        monkeypatch.setattr(server, "check_generation_limits", off)
    yield


@pytest.fixture(autouse=True, scope="session")
def _no_key_limit():
    """The key store (assistants.json in the shared data dir) allows 50 active keys. Many test files make keys (some
    in module fixtures) and few revoke them, so a serial run (CI) hits the limit partway and every later key test fails
    with 409; pytest-xdist (scripts/check.sh) hid it by spreading the keys over workers. The limit is not what these
    tests check. Session scope: it must be in place before the module fixtures make their keys."""
    assistants = sys.modules.get("assistants")
    if assistants is None:
        try:
            import assistants
        except ImportError:
            yield
            return
    real = assistants.MAX_KEYS
    assistants.MAX_KEYS = 1_000_000
    yield
    assistants.MAX_KEYS = real


@pytest.fixture(autouse=True)
def _own_tray_caps(request, monkeypatch, tmp_path):
    """tray_caps.json is per test: what one test records about the tray (close works, a manual override) must not
    change the eject approval rule of another. The kernel info file is a fake that says nothing (unknown)."""
    server = sys.modules.get("server")
    if server is not None:
        monkeypatch.setattr(server, "TRAY_CAPS_FILE", tmp_path / "tray_caps.json")
        import tray_caps

        monkeypatch.setattr(tray_caps, "INFO_FILE", str(tmp_path / "no-cdrom-info"))
    yield


@pytest.fixture
def mock_drive(monkeypatch):
    """Pretend the app runs on the mock drive: laser-off test burns (dummy) are only allowed there (2026-12-19, a CD-R was really written)."""
    import server  # the tests import app/ as top-level modules, so patch the copy the server uses

    monkeypatch.setattr(server.drive_backend, "mock_mode", lambda: True)
