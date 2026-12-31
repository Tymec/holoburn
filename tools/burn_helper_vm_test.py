#!/usr/bin/env python3
"""Test the burn helper on a Windows virtual machine with the virtual burner, in one command.

    python tools/burn_helper_vm_test.py --node draco-pve --vm 120 --attach

Run it with a Python that has HoloBurn's packages (requirements.txt), on a machine the Windows VM can reach. It

1. starts tools/virtual_burner on the Proxmox node over ssh, and with --attach plugs it into the VM (this RESTARTS the VM);
2. starts a throwaway HoloBurn here, with an empty data folder, no drive and a Burn PIN;
3. lets Windows download the paired helper from it, the way the page does, and starts that file;
4. burns a small random ISO through /api/burn (first without the PIN, which must be refused);
5. compares the virtual disc with the ISO on the node, prints PASS or FAIL per disc, and cleans up.

The VM needs the QEMU guest agent (the only way in that is used) and Python 3.9+ for all users: --install-python installs it.
The guest agent runs as SYSTEM, so the "allow changes" prompt of a normal double-click is not part of this test.
Without --attach the VM's settings are not touched: the burner must be in its `args` already (tools/virtual_burner/README.md).

--rehearse runs the same steps on this machine alone, with a simulated guest: no ssh, no VM. It proves this script, the
server and the helper's burn code, and nothing about Windows.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = "482915"
NODE_DIR = "/var/tmp/holoburn-vm-test"
GUEST_DIR = r"C:\holoburn-vm-test"
PYTHON_URL = "https://www.python.org/ftp/python/3.13.5/python-3.13.5-amd64.exe"
QEMU_ARGS = ("-device qemu-xhci,id=burnusb -chardev socket,id=burnchr,host=127.0.0.1,port={port},reconnect-ms=1000 "
             "-device usb-redir,chardev=burnchr,id=burner,bus=burnusb.0")
RUN_REHEARSAL = r"""
import sys
sys.path[:0] = [sys.argv[2]]
from virtual_burner.client import Client
source = open(sys.argv[1], encoding="utf-8").read().split("\n", 1)[1]  # what `python -x` does
helper = {"__name__": "helper", "__file__": sys.argv[1]}
exec(compile(source, sys.argv[1], "exec"), helper)
port = int(sys.argv[3])
def connect(exclusive):
    usb = Client("127.0.0.1", port)
    def send(cdb, out, want, timeout):
        code, data, _ = usb.raw_command(cdb, out, want)
        if code:
            raise helper["ScsiError"](cdb, 2, usb.raw_command(bytes([3, 0, 0, 0, 18, 0]), want=18)[1])
        return data
    return send, usb.close
drive = helper["MmcDrive"]("E:", connect)
helper["Helper"](helper["Server"](helper["PAIRED"]["server"], helper["PAIRED"]["key"]), lambda: drive).run()
"""


class Failed(Exception):
    pass


def say(text: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def wait(what: str, limit: float, look, every: float = 2.0):
    until, last = time.monotonic() + limit, ""
    while time.monotonic() < until:
        try:
            got = look()
            if got:
                return got
        except (Failed, OSError, ValueError) as e:
            last = f" ({e})"
        time.sleep(every)
    raise Failed(f"waited {limit:.0f} s for {what}{last}")


class Node:
    """The Proxmox node over ssh, or this machine in a rehearsal."""

    def __init__(self, target: str, folder: str):
        self.target, self.folder = target, folder

    def sh(self, script: str, stdin: bytes | None = None, check: bool = True, timeout: float = 120) -> str:
        cmd = ["ssh", "-o", "BatchMode=yes", self.target, script] if self.target else ["sh", "-c", script]
        try:
            p = subprocess.run(cmd, input=stdin if stdin is not None else b"", capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Failed(f"no answer in {timeout:.0f} s: {script[:120]}") from None
        text = p.stdout.decode("utf-8", "replace")
        if check and p.returncode:
            raise Failed(f"{script[:120]}: exit {p.returncode}\n{text}{p.stderr.decode('utf-8', 'replace')}".strip())
        return text

    def put(self, data: bytes, path: str) -> None:
        self.sh(f"cat > {shlex.quote(path)}", stdin=data, timeout=900)


class Burner:
    def __init__(self, node: Node, port: int):
        self.node, self.port, self.dir = node, port, shlex.quote(node.folder)

    def install(self) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            tar.add(ROOT / "tools" / "virtual_burner", "virtual_burner", filter=lambda t: None if "__pycache__" in t.name else t)
        self.node.sh(f"mkdir -p {self.dir} && tar xzf - -C {self.dir}", stdin=buf.getvalue())

    def start(self, disc: str) -> None:
        self.stop()
        self.node.sh(f"cd {self.dir} && {{ setsid nohup python3 -m virtual_burner serve --disc {disc} --out run-{disc} --overwrite "
                     f"--port {self.port} > serve.log 2>&1 < /dev/null & echo $! > serve.pid; }}")
        time.sleep(1.5)
        self.node.sh(f"cd {self.dir} && kill -0 $(cat serve.pid) || {{ cat serve.log; exit 1; }}")

    def stop(self) -> None:
        # Ctrl+C is how serve ends; a shell's background job may ignore that signal, so TERM follows.
        self.node.sh(f"cd {self.dir} 2>/dev/null && [ -f serve.pid ] && p=$(cat serve.pid) && {{ kill -INT $p; sleep 1; "
                     f"kill -TERM $p; rm -f serve.pid; }} 2>/dev/null; true")

    def check(self, disc: str, iso: Path, speed: int) -> str:
        with open(iso, "rb") as f:
            self.node.put(f.read(), f"{self.node.folder}/want.iso")
        return self.node.sh(f"cd {self.dir} && python3 -m virtual_burner check --out run-{disc} --iso want.iso --speed {speed}; echo exit=$?",
                            check=False, timeout=600)

    def story(self, disc: str) -> str:
        """What the burner saw: its end state, how often each command came, and the last refused ones."""
        run = f"{self.dir}/run-{disc}"
        state = self.node.sh(f"cat {run}/state.json; tail -5 {self.dir}/serve.log", check=False)
        count, refused = {}, {}
        for line in self.node.sh(f"cat {run}/commands.jsonl", check=False).splitlines():
            try:
                c = json.loads(line)
            except ValueError:
                continue
            count[c.get("op")] = count.get(c.get("op"), 0) + int(c.get("n") or 1)
            if c.get("status") not in (None, "ok"):
                refused[(c.get("op"), str(c.get("sense")))] = line[:300]
        return (f"{state}\ncommands: " + ", ".join(f"{k} x{n}" for k, n in count.items())
                + "\nrefused, last of each kind:\n" + "\n".join("  " + x for x in refused.values()))


class WindowsGuest:
    def __init__(self, node: Node, vm: int, drive: str):
        self.node, self.vm, self.drive = node, vm, drive

    def ps(self, script: str, timeout: int = 120, check: bool = True) -> str:
        # The agent service keeps the PATH from when it started, so a Python installed since is only in the registry.
        script = ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
                  "$env:Path=[Environment]::GetEnvironmentVariable('Path','Machine'); " + script)
        code = base64.b64encode(script.encode("utf-16-le")).decode()
        raw = self.node.sh(f"qm guest exec {self.vm} --timeout {timeout} -- powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass "
                           f"-EncodedCommand {code}", timeout=timeout + 30)
        got = json.loads(raw)
        text = got.get("out-data", "")
        if check and (not got.get("exited") or got.get("exitcode")):
            raise Failed(f"in Windows: {text}{got.get('err-data', '')}".strip()[:1500])
        return text

    def ready(self) -> bool:
        return "up" in self.ps("'up'", 20)

    def prepare(self, install_python: bool) -> None:
        say("Windows: " + self.ps("(Get-CimInstance Win32_OperatingSystem).Caption").strip())
        find = "foreach ($c in 'py','python') { try { $v = & $c --version 2>&1; if ($LASTEXITCODE -eq 0) { \"$c $v\"; break } } catch {} }; exit 0"
        have = self.ps(find).strip()
        if "Python 3" not in have:
            if not install_python:
                raise Failed("no Python for all users in the VM: run again with --install-python")
            say("Installing Python in the VM")
            self.ps(f"[Net.ServicePointManager]::SecurityProtocol='Tls12'; Invoke-WebRequest -UseBasicParsing '{PYTHON_URL}' -OutFile C:\\py.exe; "
                    "$p = Start-Process C:\\py.exe '/quiet InstallAllUsers=1 PrependPath=1 Include_test=0' -Wait -PassThru; "
                    "Remove-Item C:\\py.exe; if ($p.ExitCode) { throw \"installer: $($p.ExitCode)\" }", 900)
            have = self.ps(find).strip()
        say(f"Python in the VM: {have or 'still not found'}")

    def start(self, server: str) -> None:
        self.stop()
        body = json.dumps({"os": "windows", "server_url": server})
        extra = f" --drive {self.drive}" if self.drive else ""
        self.ps(f"New-Item -ItemType Directory -Force {GUEST_DIR} | Out-Null; cd {GUEST_DIR}; "
                f"Invoke-WebRequest -UseBasicParsing -Method Post -ContentType 'application/json' -Body '{body}' "
                f"'{server}/api/burn-helper/pair' -OutFile holoburn-burn-helper.cmd; "
                f"Start-Process cmd.exe '/c holoburn-burn-helper.cmd{extra} > helper.log 2>&1 < nul' -WorkingDirectory {GUEST_DIR} -WindowStyle Hidden")

    def log(self) -> str:
        return self.ps(f"Get-Content {GUEST_DIR}\\helper.log -Tail 60; "
                       "Get-CimInstance Win32_CDROMDrive | ForEach-Object { \"drive: $($_.Drive) $($_.Name)\" }", check=False)

    def stop(self) -> None:
        self.ps("Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(cmd|py|python)' -and $_.CommandLine -match 'holoburn-burn-helper' } "
                "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
                f"Start-Sleep 1; if (Test-Path {GUEST_DIR}) {{ Remove-Item -Recurse -Force {GUEST_DIR} }}", check=False)


class RehearsalGuest:
    def __init__(self, folder: Path, port: int):
        self.folder, self.port, self.proc = folder, port, None

    def ready(self) -> bool:
        return True

    def prepare(self, install_python: bool) -> None:
        pass

    def start(self, server: str) -> None:
        self.stop()
        req = urllib.request.Request(server + "/api/burn-helper/pair", json.dumps({"os": "windows", "server_url": server}).encode(),
                                     {"Content-Type": "application/json"})
        file = self.folder / "holoburn-burn-helper.cmd"
        file.write_bytes(urllib.request.urlopen(req, timeout=30).read())
        with open(self.folder / "helper.log", "wb") as log:
            self.proc = subprocess.Popen([sys.executable, "-c", RUN_REHEARSAL, str(file), str(ROOT / "tools"), str(self.port)],
                                         stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "TMPDIR": str(self.folder)})

    def log(self) -> str:
        file = self.folder / "helper.log"
        return file.read_text("utf-8", "replace") if file.is_file() else ""

    def stop(self) -> None:
        if self.proc:
            self.proc.kill()
            self.proc.wait()
            self.proc = None


class HoloBurn:
    """A throwaway server: its own data folder and no drive of its own."""

    def __init__(self, folder: Path, port: int, host: str):
        self.folder, self.port, self.url, self.proc = folder, port, f"http://{host}:{port}", None

    def start(self, listen: str) -> None:
        data = self.folder / "data"
        (data / "outputs").mkdir(parents=True)
        env = {**os.environ, "HOLOBURN_DATA_DIR": str(data), "DISC_DEVICE": str(self.folder / "no-drive"),
               "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "app")])}
        self.log = self.folder / "server.log"
        with open(self.log, "wb") as log:
            self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server:app", "--host", listen, "--port", str(self.port)],
                                         cwd=ROOT / "app", env=env, stdout=log, stderr=subprocess.STDOUT)
        def up():
            if self.proc.poll() is not None:
                raise SystemExit(f"HoloBurn did not start:\n{self.log.read_text('utf-8', 'replace')[-3000:]}")
            return self.call("/healthz", raw=True)[0] == 200
        wait("HoloBurn to start", 90, up, 0.5)

    def call(self, path: str, body: bytes | None = None, kind: str = "application/json", raw: bool = False):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", body, {"Content-Type": kind, "X-HoloBurn-UI": "1"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                code, data = r.status, r.read()
        except urllib.error.HTTPError as e:
            code, data = e.code, e.read()
        if raw:
            return code, data.decode("utf-8", "replace")
        if code != 200:
            raise Failed(f"{path}: {code} {data.decode('utf-8', 'replace')[:500]}")
        return json.loads(data)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def burn_one(app: HoloBurn, burner: Burner, guest, disc: str, megabytes: int, speed: int) -> bool:
    say(f"── {disc}: a blank disc in the virtual burner")
    burner.start(disc)

    def blank():
        d = app.call("/api/drive/info?retry=true")
        return d if d.get("is_blank") and d.get("disc_size_sectors", 1) else None

    d = wait("HoloBurn to see the blank disc through the helper", 60, blank, 3)
    say(f"HoloBurn sees: {d.get('device')} {d.get('model') or ''} {d.get('media_type') or ''}".strip())
    item = f"vm-test-{disc.replace('+', 'p')}"
    folder = app.folder / "data" / "outputs" / item
    folder.mkdir()
    iso = folder / "disc.iso"
    iso.write_bytes(os.urandom(megabytes << 20))
    media = "bdr" if disc == "bd-r" else "dvd"
    (folder / "meta.json").write_text(json.dumps({"media_type": media, "disc_media": media}))
    form = f"item_id={item}&speed={speed}&eject_after=false"
    code, text = app.call("/api/burn", form.encode(), "application/x-www-form-urlencoded", raw=True)
    if code != 403:
        raise Failed(f"a burn without the PIN was not refused: {code} {text[:300]}")
    say("A burn without the PIN is refused")
    job = app.call("/api/burn", f"{form}&burn_pin={PIN}".encode(), "application/x-www-form-urlencoded")
    done = wait("the burn", 1800, lambda: (lambda j: j if j["over"] else None)(app.call(f"/api/jobs/{job['id']}")))
    print("\n".join("    " + line for line in done["logs"][-12:]))
    report = burner.check(disc, iso, speed)
    print("\n".join("    " + line for line in report.strip().splitlines()))
    good = done["status"] == "done" and report.strip().endswith("exit=0")
    if not good:
        print(burner.story(disc))
    say(f"{'PASS' if good else 'FAIL'}: {disc} (job {done['status']})")
    iso.unlink()
    return good


def my_address(node: str) -> str:
    """The address of this machine on the way to the node, which the VM is expected to reach too."""
    host = node.split("@")[-1]
    out = subprocess.run(["ssh", "-G", node], capture_output=True, text=True).stdout
    host = next((x.split()[1] for x in out.splitlines() if x.startswith("hostname ")), host)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((host, 9))
        return s.getsockname()[0]


def attach(node: Node, vm: int, port: int):
    """Plugs the burner into the VM and restarts it. Returns what puts the old settings back."""
    config = node.sh(f"qm config {vm}")
    old = next((x[5:].strip() for x in config.splitlines() if x.startswith("args:")), "")
    undo = f"qm set {vm} --args {shlex.quote(old)}" if old else f"qm set {vm} --delete args"
    if "burnchr" in old:
        say("The burner is in the VM's args already")
        undo = ""
    else:
        node.sh(f"qm set {vm} --args {shlex.quote((old + ' ' + QEMU_ARGS.format(port=port)).strip())}")
    try:
        running = "running" in node.sh(f"qm status {vm}")
        if undo or not running:
            say(f"{'Restarting' if running else 'Starting'} VM {vm} with the burner")
            node.sh(f"qm {'reboot' if running else 'start'} {vm}", timeout=400)
    except Failed:
        if undo:
            node.sh(undo, check=False)
        raise
    return undo


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", help="ssh target of the Proxmox node (root)")
    p.add_argument("--vm", type=int, help="VMID of the Windows VM")
    p.add_argument("--attach", action="store_true", help="put the burner in the VM's args and restart the VM, and restore the args at the end")
    p.add_argument("--install-python", action="store_true", help="install Python in the VM if it has none")
    p.add_argument("--discs", default="dvd-r,dvd+r,bd-r")
    p.add_argument("--mb", type=int, default=40, help="size of the ISO")
    p.add_argument("--speed", type=int, default=4)
    p.add_argument("--drive", default="", help="drive letter in Windows, such as E: (default: the first drive that can burn)")
    p.add_argument("--host", default="", help="address of this machine as the VM sees it (default: found from the way to the node)")
    p.add_argument("--port", type=int, default=8799, help="port of the throwaway HoloBurn on this machine")
    p.add_argument("--burner-port", type=int, default=4555, help="port of the virtual burner on the node")
    p.add_argument("--rehearse", action="store_true", help="no VM and no ssh: everything on this machine")
    a = p.parse_args()
    if not a.rehearse and not (a.node and a.vm):
        p.error("--node and --vm are needed (or --rehearse)")
    discs = [d.strip() for d in a.discs.split(",") if d.strip()]
    if bad := [d for d in discs if d not in ("dvd-r", "dvd+r", "bd-r")]:
        p.error(f"unknown disc: {', '.join(bad)}")

    work = Path(tempfile.mkdtemp(prefix="holoburn-vm-test-"))
    if a.rehearse:
        node = Node("", str(work / "node"))
        guest = RehearsalGuest(work, a.burner_port)
        host = "127.0.0.1"
    else:
        node = Node(a.node, NODE_DIR)
        guest = WindowsGuest(node, a.vm, a.drive)
        host = a.host or my_address(a.node)
    burner, app = Burner(node, a.burner_port), HoloBurn(work, a.port, host)
    undo, good, touched, disc = "", {}, False, discs[0]
    try:
        app.start("127.0.0.1" if a.rehearse else "0.0.0.0")
        app.call("/api/site-auth/pin", json.dumps({"new": PIN}).encode())
        say(f"A throwaway HoloBurn runs at {app.url}")
        burner.install()
        burner.start(discs[0])
        if a.attach and not a.rehearse:
            undo = attach(node, a.vm, a.burner_port)
        wait("the guest", 300, guest.ready, 5)
        guest.prepare(a.install_python)
        touched = True
        guest.start(app.url)
        s = wait("the helper to connect", 60, lambda: (lambda x: x if x["online"] else None)(app.call("/api/burn-helper")))
        say(f"The helper is connected from {s['computer']}")
        for disc in discs:
            good[disc] = burn_one(app, burner, guest, disc, a.mb, a.speed)
    except Failed as e:
        say(f"FAIL: {e}")
    finally:
        if len(good) < len(discs) or not all(good.values()):
            try:
                print("── the helper's window:\n" + (guest.log() if touched else ""))
            except Failed as e:
                print(e)
            print(f"── the virtual burner, {disc}:")
            try:
                print(burner.story(disc))
            except Failed as e:
                print(e)
            print("── server log:\n" + (app.log.read_text("utf-8", "replace")[-1500:] if hasattr(app, "log") else ""))
        for step in (guest.stop if touched else None, burner.stop, app.stop, (lambda: node.sh(undo)) if undo else None):
            try:
                if step:
                    step()
            except (Failed, OSError, ValueError) as e:
                say(f"Cleaning up: {e}")
        if undo:
            say("The VM's old args are back. The burner is gone after its next shutdown.")
        shutil.rmtree(work, ignore_errors=True)
    passed = len(good) == len(discs) and all(good.values())
    say(f"RESULT: {'PASS' if passed else 'FAIL'} " + ", ".join(f"{d} {'pass' if good.get(d) else 'FAIL'}" for d in discs)
        + (" (a rehearsal: Windows was not tested)" if a.rehearse else f". The runs are in {a.node}:{NODE_DIR}"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
