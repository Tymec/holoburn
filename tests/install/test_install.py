"""install.sh and install.ps1 against a fake docker (fake_docker.py). Needs only pytest.

    python -m pytest --confcutdir=tests/install tests/install
"""

import http.server
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fake_docker import Server

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SH, PS1 = ROOT / "install.sh", ROOT / "install.ps1"
TOOLS = ("sh", "cat", "uname", "sed", "grep", "tail", "tr", "rm", "mkdir", "head", "awk", "readlink", "hostname",
         "curl", "sleep", "env", "ipconfig")  # wget: see the proxy test
POWERSHELLS = [found for p in ("pwsh", "powershell") if (found := shutil.which(p))]  # full paths: the tests change PATH
posix = pytest.mark.skipif(os.name == "nt", reason="install.sh is for Linux and macOS")
# install.sh asks a port with curl or wget; without either (python:slim images) it cannot tell what answers there
HTTP_CLIENT = bool(shutil.which("curl") or shutil.which("wget"))
needs_http = pytest.mark.skipif(not HTTP_CLIENT, reason="needs curl or wget")
LINUX = sys.platform == "linux"  # only there install.sh offers a disc drive
linux = pytest.mark.skipif(not LINUX, reason="a disc drive is offered on Linux only")
powershell = pytest.mark.parametrize("shell", POWERSHELLS or [pytest.param("", marks=pytest.mark.skip("no PowerShell"))])


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Box:
    """One fake machine: a PATH with the fake docker, a home folder and a folder for drives."""

    def __init__(self, tmp: Path):
        self.bin, self.tools, self.state, self.home, self.dev = (tmp / n for n in ("bin", "tools", "state", "home", "dev"))
        for folder in (self.bin, self.tools, self.state, self.home, self.dev):
            folder.mkdir()
        fake = HERE / "fake_docker.py"
        if os.name == "nt":
            (self.bin / "docker.cmd").write_text(f'@"{sys.executable}" "{fake}" %*\n')
        else:
            shim = self.bin / "docker"
            shim.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fake))} "$@"\n')
            shim.chmod(0o755)
            for tool in TOOLS:
                if found := shutil.which(tool):
                    (self.tools / tool).symlink_to(found)
        self.port = free_port()

    def env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HOLOBURN_", "FAKE_")) and k != "TZ"
               and not k.lower().endswith("_proxy")}
        if os.name == "nt":
            path = [str(self.bin), os.environ["PATH"]]
        else:
            path = [str(self.bin), str(self.tools)]
        drive, rest = os.path.splitdrive(str(self.home))  # Windows PowerShell makes $HOME from these two
        env.update(HOMEDRIVE=drive, HOMEPATH=rest)
        env.update(PATH=os.pathsep.join(path), HOME=str(self.home), USERPROFILE=str(self.home), FAKE_STATE=str(self.state),
                   HOLOBURN_DEV_DIR=str(self.dev), HOLOBURN_WAIT="5")
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def run(self, *args, **env):
        """Piped into sh, as `curl ... | sh -s -- args` does, with no terminal."""
        with SH.open("rb") as script:
            return subprocess.run(["sh", "-s", "--", *args], stdin=script, env=self.env(**env), capture_output=True,
                                  text=True, timeout=60, start_new_session=True)

    def talk(self, answers, **env):
        """Piped into sh on a real terminal: answers is a list of (words of the question, what to type)."""
        import pty

        pid, fd = pty.fork()
        if pid == 0:
            os.execve("/bin/sh", ["sh", "-c", 'cat "$0" | sh', str(SH)], self.env(**env))
        out, seen, todo, end = b"", 0, list(answers), time.time() + 60
        while time.time() < end:
            if not select.select([fd], [], [], 1)[0]:  # a script waiting for input must not block the test
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            if todo and (at := out.find(todo[0][0].encode(), seen)) >= 0 and out.find(b"]: ", at) >= 0:
                seen = out.find(b"]: ", at) + 3
                os.write(fd, (todo.pop(0)[1] + "\n").encode())
        else:
            os.killpg(pid, signal.SIGKILL)
            print(out.decode(errors="replace"))
        _, status = os.waitpid(pid, 0)
        os.close(fd)
        return os.waitstatus_to_exitcode(status), out.decode(errors="replace").replace("\r", ""), todo

    def ps(self, shell, *args, answers=None, **env):
        flags = [] if answers is not None else ["-NonInteractive"]
        return subprocess.run([shell, "-NoProfile", *flags, "-ExecutionPolicy", "Bypass", "-File", str(PS1), *args],
                              input=None if answers is None else "".join(a + "\n" for a in answers),
                              env=self.env(**env), capture_output=True, text=True, timeout=120)

    def calls(self) -> list[str]:
        log = self.state / "calls.log"
        return [" ".join(json.loads(line)["args"]) for line in log.read_text().splitlines()] if log.exists() else []

    def stop_app(self):
        pid = self.state / "pid"
        if pid.exists():
            try:
                os.kill(int(pid.read_text()), signal.SIGTERM)
            except OSError:
                pass
            pid.unlink()


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    yield b
    b.stop_app()


def settings(folder: Path) -> dict:
    return dict(line.split("=", 1) for line in (folder / ".env").read_text().splitlines())


def body(text: str) -> list[str]:
    """The settings of a compose file, without comment lines and the build line (the installer has no source)."""
    return [line.rstrip() for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#") and line != "    build: ."]


def inside(script: Path, start: str, end: str) -> str:
    return script.read_text().split(start, 1)[1].split(f"\n{end}", 1)[0]


# ── The files stay the same ──


@pytest.mark.parametrize("script, start, end", [(SH, "<<'COMPOSE'\n", "COMPOSE"), (PS1, "$compose = @'\n", "'@")],
                         ids=["sh", "ps1"])
def test_the_installers_carry_the_compose_file_of_the_repository(script, start, end):
    assert body(inside(script, start, end)) == body((ROOT / "docker-compose.nodrive.yaml").read_text())


def test_the_drive_file_of_the_installer_is_the_one_of_the_repository():
    written = inside(SH, "<<DRIVE\n", "DRIVE").split("\n", 1)[1].replace("\\$", "$").replace("\\`", "`")
    assert body(written) == body((ROOT / "docker-compose.drive.yaml").read_text())


def test_the_old_compose_file_still_has_the_drive():
    """Who runs `git pull && docker compose up -d` with a burner keeps it."""
    text = (ROOT / "docker-compose.yaml").read_text()
    assert "      - /dev/sr0:/dev/sr0" in text and "      DISC_DEVICE: /dev/sr0" in text and '"8765:8765"' in text


@pytest.mark.parametrize("name", ["docker-compose.nodrive.yaml", "install.sh", "install.ps1"])
def test_the_limits_are_those_of_the_main_compose_file(name):
    main, other = (ROOT / "docker-compose.yaml").read_text(), (ROOT / name).read_text()
    for key in ("mem_limit", "memswap_limit", "cpus", "pids_limit", "max-size", "max-file"):
        value = re.search(rf"{key}: (\S+)", main)[1]
        assert re.search(rf"{key}: (\S+)", other)[1] == value, key


def test_powershell_file_is_ascii():
    PS1.read_bytes().decode("ascii")


# ── install.sh ──


@posix
def test_yes_installs_with_the_defaults(box):
    done = box.run("--yes", "--port", str(box.port), TZ="Europe/Warsaw")
    assert done.returncode == 0, done.stderr
    folder = box.home / "holoburn"
    assert settings(folder) == {"HOLOBURN_PUBLISH": f"127.0.0.1:{box.port}", "HOLOBURN_TZ": "Europe/Warsaw"}
    assert not (folder / "docker-compose.override.yaml").exists()
    assert f"HoloBurn is running: http://localhost:{box.port}" in done.stdout
    assert "compose pull holoburn" in box.calls() and "compose up -d holoburn" in box.calls()


@posix
def test_environment_variables_work_like_options(box, tmp_path):
    folder = tmp_path / "my discs"
    done = box.run(HOLOBURN_YES=1, HOLOBURN_DIR=folder, HOLOBURN_PORT=box.port, HOLOBURN_LAN=1)
    assert done.returncode == 0, done.stderr
    assert settings(folder)["HOLOBURN_PUBLISH"] == str(box.port)
    assert "no password" in done.stdout


@posix
def test_every_question_on_a_terminal(box, tmp_path):
    (box.dev / "sr0").touch()
    folder = tmp_path / "hb"
    answers = [("Folder", str(folder)), ("Port", "banana"), ("Port", str(box.port)),
               ("Open to your network?", "maybe"), ("Open to your network?", "y")]
    code, out, left = box.talk(answers + ([("Use the disc drive", "y")] if LINUX else []))
    assert code == 0 and not left, out
    assert "banana is not a port number" in out and "Please answer y or n." in out
    drive = str(box.dev / "sr0")
    written = settings(folder)
    assert written.pop("HOLOBURN_TZ")
    assert written == {"HOLOBURN_PUBLISH": str(box.port)} | ({"HOLOBURN_DRIVE": drive} if LINUX else {})
    assert (folder / "docker-compose.override.yaml").exists() == LINUX


@posix
@needs_http
def test_taken_port_asks_again(box):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen(8)
        taken = other.getsockname()[1]
        code, out, left = box.talk([("Folder", ""), ("Port", str(taken)), ("Port", str(box.port)), ("Open to your", "")])
        assert code == 0 and not left, out
        assert f"Port {taken} is taken" in out
        box.stop_app()
        done = box.run("--yes", "--dir", str(box.home / "two"), "--port", str(taken))
    assert done.returncode == 1 and "taken" in done.stderr
    assert not (box.home / "two" / "docker-compose.yaml").exists()


@linux
def test_two_drives_and_a_wrong_path(box):
    (box.dev / "sr0").touch(), (box.dev / "sr1").touch()
    code, out, left = box.talk([("Folder", ""), ("Port", str(box.port)), ("Open to your", "n"),
                                ("Which drive", "/no/such"), ("Which drive", str(box.dev / "sr1"))])
    assert code == 0 and not left, out
    assert "/no/such does not exist" in out
    assert settings(box.home / "holoburn")["HOLOBURN_DRIVE"] == str(box.dev / "sr1")


@linux
def test_no_drive_and_docker_desktop(box):
    done = box.run("--yes", "--port", str(box.port))
    assert "No disc drive found" in done.stdout
    box.stop_app()
    (box.dev / "sr0").touch()
    done = box.run("--yes", "--port", str(box.port), "--dir", str(box.home / "d"), FAKE_OS="Docker Desktop")
    assert done.returncode == 0, done.stderr
    assert "Docker Desktop cannot reach a disc drive" in done.stdout
    assert not (box.home / "d" / "docker-compose.override.yaml").exists()


@linux
def test_running_again_keeps_settings_and_data(box):
    (box.dev / "sr0").touch()
    folder = box.home / "holoburn"
    assert box.run("--yes", "--port", str(box.port), "--lan").returncode == 0
    (folder / "data").mkdir()
    (folder / "data" / "keep").write_text("work")
    with (folder / ".env").open("a") as env:
        env.write("MY_OWN=1\n")
    compose = (folder / "docker-compose.yaml").read_text() + "# my edit\n"
    (folder / "docker-compose.yaml").write_text(compose)
    before = settings(folder)

    code, out, _ = box.talk([("Folder", "")])
    assert code == 0 and "Keeping your settings" in out and "Port [" not in out, out
    assert settings(folder) == before
    assert (folder / "docker-compose.yaml").read_text() == compose
    assert (folder / "data" / "keep").read_text() == "work"
    assert (folder / "docker-compose.override.yaml").exists()

    box.stop_app()
    new = free_port()
    done = box.run("--yes", "--port", str(new), "--local", "--drive", "none")
    assert done.returncode == 0, done.stderr
    assert settings(folder) == before | {"HOLOBURN_PUBLISH": f"127.0.0.1:{new}", "HOLOBURN_DRIVE": "none"}
    assert not (folder / "docker-compose.override.yaml").exists()


@posix
def test_running_again_changes_only_what_you_ask_for(box):
    folder = box.home / "holoburn"
    assert box.run("--yes", "--port", str(box.port)).returncode == 0
    before = settings(folder)
    done = box.run("--yes")
    assert done.returncode == 0 and "Keeping your settings" in done.stdout, done.stderr
    assert settings(folder) == before


@posix
def test_your_own_compose_file_stays(box):
    folder = box.home / "holoburn"
    folder.mkdir()
    (folder / "docker-compose.yaml").write_text("# mine\n")
    done = box.run("--yes", "--port", str(box.port), HOLOBURN_WAIT=1)
    assert (folder / "docker-compose.yaml").read_text() == "# mine\n"
    assert not (folder / ".env").exists()
    assert "options are ignored" in done.stdout


@posix
def test_the_folder_of_an_existing_install_is_the_default(box):
    folder = box.home / "elsewhere"
    folder.mkdir()
    code, out, left = box.talk([("Folder", ""), ("Port", str(box.port)), ("Open to your", "")], FAKE_EXISTING=folder)
    assert code == 0 and not left, out
    assert (folder / "docker-compose.yaml").exists()
    done = box.run("--yes", "--dir", str(box.home / "other"), FAKE_EXISTING=folder)
    assert done.returncode == 1 and "installed in" in done.stderr
    done = box.run("--yes", FAKE_EXISTING="<no value>")
    assert done.returncode == 1 and "docker rm -f holoburn" in done.stderr


@posix
@pytest.mark.parametrize("env, words", [
    ({"FAKE_NO_COMPOSE": 1}, "docker compose"),
    ({"FAKE_DOWN": "Cannot connect to the Docker daemon"}, "not running"),
    ({"FAKE_DOWN": "permission denied while trying to connect"}, "docker group"),
    ({"FAKE_PULL_FAIL": 1}, "download failed"),
    pytest.param({"FAKE_NO_APP": 1, "HOLOBURN_WAIT": 1}, "does not answer", marks=needs_http),
])
def test_docker_problems_say_what_to_do(box, env, words):
    done = box.run("--yes", "--port", str(box.port), **env)
    assert done.returncode == 1 and words in done.stderr, done.stderr


@posix
def test_missing_docker(box):
    (box.bin / "docker").unlink()
    done = box.run("--yes")
    assert done.returncode == 1 and "Docker is not installed" in done.stderr and "docs.docker.com" in done.stderr
    assert not (box.home / "holoburn").exists()


@posix
def test_no_terminal_needs_yes(box):
    done = box.run()
    assert done.returncode == 1 and "--yes" in done.stderr
    assert not (box.home / "holoburn").exists()


@posix
@pytest.mark.parametrize("args", [["--port", "70000"], ["--port"], ["--nope"]])
def test_wrong_options(box, args):
    done = box.run("--yes", *args)
    assert done.returncode == 1 and "Error:" in done.stderr
    assert not box.calls()


@posix
def test_half_a_download_runs_nothing(box):
    whole = SH.read_text().removesuffix('main "$@"\n')
    assert whole != SH.read_text()
    for share in (0.3, 0.6, 0.9, 1):
        subprocess.run(["sh"], input=whole[: int(len(whole) * share)], env=box.env(), capture_output=True, text=True,
                       timeout=30, start_new_session=True)
    assert not box.calls() and not (box.home / "holoburn").exists()


def old_install(box, name="docker-compose.nodrive.yaml") -> Path:
    """A folder as the 1.8.0 guide made it: only the no-drive file, started with -f."""
    folder = box.home / "holoburn"
    folder.mkdir()
    shutil.copy(ROOT / name, folder / name)
    return folder


@posix
@pytest.mark.parametrize("container", [True, False])
def test_the_no_drive_file_alone_is_updated(box, container):
    folder = old_install(box)
    env = {}
    if container:
        env = {"FAKE_EXISTING": folder, "FAKE_FILES": folder / "docker-compose.nodrive.yaml"}
    with socket.socket() as other:  # HoloBurn itself holds the default port
        other.bind(("127.0.0.1", 0))
        done = box.run("--yes", HOLOBURN_WAIT=1, FAKE_NO_APP=1, **env)
    assert "compose -f " + str(folder.resolve() / "docker-compose.nodrive.yaml") + " up -d holoburn" in box.calls()
    assert "taken" not in done.stderr and not (folder / "docker-compose.yaml").exists()


@posix
def test_the_files_of_the_running_container_are_used(box):
    folder = box.home / "holoburn"
    folder.mkdir()
    for name in ("docker-compose.yaml", "docker-compose.nodrive.yaml", "docker-compose.drive.yaml"):
        shutil.copy(ROOT / name, folder / name)
    files = [folder / "docker-compose.nodrive.yaml", folder / "docker-compose.drive.yaml"]
    done = box.run("--yes", FAKE_EXISTING=folder, FAKE_FILES=",".join(map(str, files)), FAKE_NO_APP=1, HOLOBURN_WAIT=1)
    flags = " ".join(f"-f {f.parent.resolve() / f.name}" for f in files)
    assert f"compose {flags} pull holoburn" in box.calls() and f"compose {flags} up -d holoburn" in box.calls(), done.stderr


@posix
@pytest.mark.parametrize("value", ["127.0.0.2:{}", '"127.0.0.1:{}"', "[::1]:{}", "'{}'"])
def test_an_update_leaves_the_published_address_alone(box, value):
    if value.startswith("127.0.0.2") and not LINUX:
        pytest.skip("127.0.0.2 is on Linux only")
    folder = box.home / "holoburn"
    assert box.run("--yes", "--port", str(box.port)).returncode == 0
    box.stop_app()
    kept = f"HOLOBURN_PUBLISH={value.format(box.port)}"
    file = folder / ("." + "env")
    file.write_text(re.sub(r"HOLOBURN_PUBLISH=.*", lambda _: kept, file.read_text()))
    before = file.read_text()
    done = box.run("--yes")
    assert done.returncode == 0, done.stderr
    assert file.read_text() == before


@posix
def test_a_new_port_keeps_the_address(box):
    if not LINUX:
        pytest.skip("127.0.0.2 is on Linux only")
    assert box.run("--yes", "--port", str(box.port)).returncode == 0
    box.stop_app()
    folder = box.home / "holoburn"
    file = folder / ("." + "env")
    file.write_text(file.read_text().replace("127.0.0.1:", "127.0.0.2:"))
    new = free_port()
    done = box.run("--yes", "--port", str(new))
    assert done.returncode == 0, done.stderr
    assert settings(folder)["HOLOBURN_PUBLISH"] == f"127.0.0.2:{new}"
    assert f"http://127.0.0.2:{new}" in done.stdout


@posix
def test_a_stack_without_a_holoburn_service_stops(box):
    folder = box.home / "holoburn"
    folder.mkdir()
    (folder / "docker-compose.yaml").write_text("# mine\n")
    done = box.run("--yes", FAKE_SERVICES="web db")
    assert done.returncode == 1 and "no service named holoburn" in done.stderr
    assert not [c for c in box.calls() if " pull" in c or " up " in c]


@posix
def test_an_image_named_holoburn_is_not_a_container(box):
    done = box.run("--yes", "--port", str(box.port), FAKE_IMAGE=1)
    assert done.returncode == 0, done.stderr


class Proxy(http.server.BaseHTTPRequestHandler):
    """Answers every request, so a port that is asked for through it looks taken."""

    def do_GET(self):
        self.send_response(502)
        self.end_headers()

    def log_message(self, *args):
        pass


@posix
@pytest.mark.parametrize("tool", ["curl", "wget"])
def test_a_proxy_is_not_used_for_this_machine(box, tool):
    if tool == "wget":
        if not shutil.which("wget"):
            pytest.skip("no wget")
        (box.tools / "curl").unlink(missing_ok=True)
        (box.tools / "wget").symlink_to(shutil.which("wget"))
    with Server(("127.0.0.1", 0), Proxy) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        done = box.run("--yes", "--port", str(box.port), http_proxy=f"http://127.0.0.1:{proxy.server_address[1]}")
        proxy.shutdown()
    assert done.returncode == 0, done.stderr


# ── install.ps1 ──


@powershell
def test_ps1_parses(shell):
    command = ("$e = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile("
               f"'{PS1}', [ref]$null, [ref]$e); $e; exit $e.Count")
    done = subprocess.run([shell, "-NoProfile", "-Command", command], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout


@powershell
def test_ps1_yes_installs_and_runs_again(box, shell):
    folder = box.home / "my discs"
    done = box.ps(shell, "-Yes", "-Dir", str(folder), "-Port", str(box.port), TZ="Europe/Warsaw")
    assert done.returncode == 0, done.stdout + done.stderr
    assert settings(folder) == {"HOLOBURN_PUBLISH": f"127.0.0.1:{box.port}", "HOLOBURN_TZ": "Europe/Warsaw"}
    assert body((folder / "docker-compose.yaml").read_text()) == body((ROOT / "docker-compose.nodrive.yaml").read_text())
    with (folder / ".env").open("a") as env:
        env.write("MY_OWN=1\n")
    done = box.ps(shell, "-Yes", "-Dir", str(folder), "-Lan")
    assert done.returncode == 0 and "Keeping your settings" in done.stdout, done.stdout + done.stderr
    assert settings(folder) == {"HOLOBURN_PUBLISH": str(box.port), "HOLOBURN_TZ": "Europe/Warsaw", "MY_OWN": "1"}


@powershell
def test_ps1_every_question(box, shell):
    folder = box.home / "asked"
    done = box.ps(shell, answers=[str(folder), "banana", str(box.port), "maybe", "y"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "banana is not a port number" in done.stdout and "Please answer y or n." in done.stdout
    assert settings(folder)["HOLOBURN_PUBLISH"] == str(box.port)


@powershell
@pytest.mark.parametrize("env, words", [
    ({"FAKE_NO_COMPOSE": 1}, "docker compose"),
    ({"FAKE_DOWN": "Cannot connect"}, "not running"),
    ({"FAKE_OSTYPE": "windows"}, "Linux containers"),
    ({"FAKE_PULL_FAIL": 1}, "download failed"),
    pytest.param({"FAKE_NO_APP": 1, "HOLOBURN_WAIT": 1}, "does not answer", marks=needs_http),
])
def test_ps1_docker_problems_say_what_to_do(box, shell, env, words):
    done = box.ps(shell, "-Yes", "-Port", str(box.port), **env)
    assert done.returncode == 1 and words in done.stdout, done.stdout + done.stderr


@powershell
def test_ps1_missing_docker(box, shell):
    (box.bin / ("docker.cmd" if os.name == "nt" else "docker")).unlink()
    path = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if "docker" not in p.lower())
    if shutil.which("docker", path=path):
        pytest.skip("docker is next to other programs here")
    done = box.ps(shell, "-Yes", PATH=path)
    assert done.returncode == 1 and "Docker is not installed" in done.stdout


@powershell
def test_ps1_iex_leaves_the_window_open(box, shell):
    """As `irm ... | iex`: an error must not exit PowerShell, and nothing leaks into the session."""
    command = (f"$ErrorActionPreference = 'Stop'; Get-Content -Raw '{PS1}' | Invoke-Expression; "
               "\"still here $yes $ErrorActionPreference\"")
    done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True, text=True,
                          env=box.env(FAKE_NO_COMPOSE=1), timeout=60)
    assert "still here  Stop" in done.stdout and "docker compose" in done.stdout, done.stdout + done.stderr


@powershell
def test_ps1_the_no_drive_file_alone_is_updated(box, shell):
    folder = old_install(box)
    done = box.ps(shell, "-Yes", FAKE_EXISTING=folder, FAKE_FILES=folder / "docker-compose.nodrive.yaml",
                  FAKE_NO_APP=1, HOLOBURN_WAIT=1)
    assert any(c.startswith("compose -f ") and c.endswith("nodrive.yaml up -d holoburn") for c in box.calls()), done.stdout
    assert not (folder / "docker-compose.yaml").exists()


@powershell
def test_ps1_an_update_keeps_the_address_and_the_text(box, shell):
    folder = box.home / "holoburn"
    assert box.ps(shell, "-Yes", "-Port", str(box.port)).returncode == 0
    box.stop_app()
    file = folder / ("." + "env")
    text = file.read_text().replace(f"127.0.0.1:{box.port}", f'"[::1]:{box.port}"') + "MY_OWN=za\u017c\u00f3\u0142\u0107\n"
    file.write_bytes(text.encode())
    done = box.ps(shell, "-Yes")
    assert done.returncode == 0, done.stdout + done.stderr
    assert file.read_bytes().decode() == text
    box.stop_app()
    new = free_port()
    done = box.ps(shell, "-Yes", "-Port", str(new))
    assert done.returncode == 0, done.stdout + done.stderr
    written = file.read_text(encoding="utf-8").splitlines()
    assert f"HOLOBURN_PUBLISH=[::1]:{new}" in written and "MY_OWN=za\u017c\u00f3\u0142\u0107" in written


@powershell
def test_ps1_a_stack_without_holoburn_and_an_image_of_that_name(box, shell):
    folder = box.home / "holoburn"
    done = box.ps(shell, "-Yes", "-Port", str(box.port), FAKE_IMAGE=1,
                  http_proxy="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1")
    assert done.returncode == 0, done.stdout + done.stderr
    box.stop_app()
    (folder / "docker-compose.yaml").write_text("# mine\n")
    done = box.ps(shell, "-Yes", FAKE_SERVICES="web db")
    assert done.returncode == 1 and "no service named holoburn" in done.stdout, done.stdout + done.stderr
