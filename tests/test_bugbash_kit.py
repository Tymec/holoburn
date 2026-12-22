"""The bug-bash kit (docs/bug-bash.md): the start script must never give a container a drive."""

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "scripts" / "bugbash" / "run.sh"


def _run(tmp_path, *args, mode='{"mock": true}'):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "calls"
    log.write_text("")
    for tool, body in (("docker", ""), ("curl", f"echo '{mode}'"), ("sleep", "")):
        p = bin_dir / tool
        p.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{log}"\n{body}\n')
        p.chmod(0o755)
    r = subprocess.run(["bash", str(RUN), *args], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"})
    return r, log.read_text()


def test_it_starts_a_mock_with_its_own_port_and_volume_and_no_drive(tmp_path):
    r, calls = _run(tmp_path, "3", "power-user")
    assert r.returncode == 0, r.stderr
    start = next(line for line in calls.splitlines() if line.startswith("docker run"))
    assert "HOLOBURN_MOCK=1" in start and "127.0.0.1:8769:8765" in start and "data-mock-3:/data" in start
    assert not re.search(r"--device|--cap-add|--privileged|/dev/", start)
    assert '{"name": "power-user"}' in calls


def test_it_refuses_a_bad_number_or_scenario_and_a_server_that_is_not_a_mock(tmp_path):
    for args in ((), ("x",), ("1", "no-such"), ("1", "../../x")):
        r, calls = _run(tmp_path, *args)
        assert r.returncode == 2 and "docker" not in calls
    r, calls = _run(tmp_path, "1", mode='{"mock": false}')
    assert r.returncode == 1 and "/api/mock/scenario" not in calls


def test_the_scenarios_the_guide_names_exist():
    names = {p.stem for p in (ROOT / "app/mock_drive/scenarios").glob("*.json")}
    table = [line.split("|")[2] for line in (ROOT / "docs/bug-bash.md").read_text().splitlines() if line.startswith("| ") and "`" in line]
    used = set(re.findall(r"`([a-z0-9-]+)`", " ".join(table)))
    assert used and used <= names
