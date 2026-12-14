#!/usr/bin/env python3
"""Keeps the HoloBurn render worker container up to date. Runs on the worker PC (Linux, Docker).

Pulls the image the container was started from and, only when it changed and the worker has no
job, makes the container again with the same settings. If the new one does not answer, the old
one is put back. Standard library and the `docker` command only; the token stays in the container.

    holoburn-worker-update                                  # follow the container's image tag
    holoburn-worker-update --image ghcr.io/tymec/holoburn-worker:edge     # switch to another tag
"""
from __future__ import annotations

import argparse
import fcntl
import http.client
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

PREVIOUS = "-before-update"  # what the old container is called while the new one is tried

# Runs inside the worker container: reads the worker's own settings the way it does, and asks
# /api/info whether it is busy. A job folder counts too: busy is only true while rendering, not
# while HoloBurn uploads the inputs or downloads the disc image.
PROBE = r'''
import json, os, re, tempfile, time, urllib.request
from pathlib import Path
argv = Path("/proc/1/cmdline").read_bytes().decode().split("\0")
def opt(flag, env, default):
    value = os.environ.get(env, default)
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            value = argv[i + 1]
        elif a.startswith(flag + "="):
            value = a[len(flag) + 1:]
    return value
token = opt("--token", "HOLOBURN_WORKER_TOKEN", "")
token_file = opt("--token-file", "HOLOBURN_WORKER_TOKEN_FILE", "")
if token_file:
    token = Path(token_file).read_text().strip()
host = opt("--host", "HOLOBURN_WORKER_HOST", "0.0.0.0")
host = "127.0.0.1" if host in ("0.0.0.0", "") else host
port = opt("--port", "HOLOBURN_WORKER_PORT", "8766")
req = urllib.request.Request(f"http://{host}:{port}/api/info", headers={"Authorization": "Bearer " + token})
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
info = json.load(opener.open(req, timeout=10))
work = Path(opt("--work-dir", "HOLOBURN_WORKER_DIR", str(Path(tempfile.gettempdir()) / "holoburn-worker")))
jobs = work.is_dir() and any(re.fullmatch("[0-9a-f]{32}", d.name) and time.time() - d.stat().st_mtime < 7200
                             for d in work.iterdir())
print("busy" if info.get("busy") or jobs else "idle")
'''


class Failed(Exception):
    pass


def log(message: str) -> None:
    print(message, flush=True)


def docker(*args: str, stdin: str | None = None, timeout: int = 1800) -> str:
    try:
        r = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Failed(f"docker {args[0]}: {exc}") from exc
    if r.returncode != 0:
        lines = r.stderr.strip().splitlines()
        raise Failed(f"docker {args[0]}: {lines[-1] if lines else f'exit {r.returncode}'}")
    return r.stdout.strip()


def inspect(kind: str, name: str) -> dict[str, Any] | None:
    try:
        return json.loads(docker(kind, "inspect", name))[0]
    except Failed as exc:
        if "no such" in str(exc).lower():
            return None
        raise


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str) -> None:
        super().__init__("localhost", timeout=120)
        self.path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def docker_socket() -> str:
    host = os.environ.get("DOCKER_HOST") or docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not host.startswith("unix://"):
        raise Failed(f"only a local Docker socket is supported, not {host}")
    return host[len("unix://"):]


def api_create(name: str, body: dict[str, Any]) -> None:
    """Creates a container through the Engine API: `docker create` cannot express every setting."""
    conn = _UnixConnection(docker_socket())
    try:
        conn.request("POST", "/containers/create?name=" + urllib.parse.quote(name), json.dumps(body),
                     {"Content-Type": "application/json"})
        res = conn.getresponse()
        data = res.read()
    except OSError as exc:
        raise Failed(f"could not reach Docker: {exc}") from exc
    finally:
        conn.close()
    if res.status != 201:
        try:
            message = json.loads(data)["message"]
        except (ValueError, KeyError):
            message = f"HTTP {res.status}"
        raise Failed(f"could not create the container: {message}")


def create_body(container: dict[str, Any], old_image: dict[str, Any], image: str) -> dict[str, Any]:
    """The request that makes `container` again from `image`. What the container only took over
    from its old image is left out, so the new image's values apply."""
    cfg = dict(container["Config"])
    base = old_image.get("Config") or {}
    host = container["HostConfig"]
    mode = str(host.get("NetworkMode") or "default")

    cfg["Env"] = [e for e in cfg.get("Env") or [] if e not in (base.get("Env") or [])]
    cfg["Labels"] = {k: v for k, v in (cfg.get("Labels") or {}).items() if (base.get("Labels") or {}).get(k) != v}
    for key in ("Cmd", "Entrypoint", "User", "WorkingDir", "Healthcheck", "StopSignal", "Volumes"):
        if cfg.get(key) == base.get(key):
            cfg.pop(key, None)
    if cfg.get("Hostname") == container["Id"][:12] or mode == "host" or mode.startswith("container:"):
        cfg.pop("Hostname", None)  # Docker picks it
    cfg.pop("MacAddress", None)
    cfg["Image"] = image

    # Volumes without a name in the settings (`-v /path`) keep their data too
    host = dict(host)
    binds = list(host.get("Binds") or [])
    mounted = {b.split(":")[1] for b in binds if ":" in b} | {m.get("Target") for m in host.get("Mounts") or []}
    binds += [f"{m['Name']}:{m['Destination']}" for m in container.get("Mounts") or []
              if m.get("Type") == "volume" and m["Destination"] not in mounted]
    host["Binds"] = binds
    cfg["HostConfig"] = host

    networks = (container.get("NetworkSettings") or {}).get("Networks") or {}
    if mode not in ("default", "bridge", "host", "none") and not mode.startswith("container:"):
        endpoints = {}
        for net, e in networks.items():
            keep = {k: e[k] for k in ("IPAMConfig", "Links", "Aliases", "DriverOpts") if e.get(k)}
            if "Aliases" in keep:
                keep["Aliases"] = [a for a in keep["Aliases"] if a != container["Id"][:12]]
            endpoints[net] = keep
        cfg["NetworkingConfig"] = {"EndpointsConfig": endpoints}
    return cfg


def probe(name: str) -> str | None:
    """"busy" or "idle", or None when the worker in the container does not answer."""
    try:
        out = docker("exec", "-i", name, "python3", "-", stdin=PROBE, timeout=60)
    except Failed:
        return None
    return out if out in ("busy", "idle") else None


def wait_for_answer(name: str, seconds: int) -> bool:
    end = time.monotonic() + seconds
    while True:
        if probe(name) is not None:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(3)


def put_back(name: str) -> None:
    """Removes the new container and starts the previous one again."""
    if inspect("container", name):
        docker("rm", "-f", name)
    docker("rename", name + PREVIOUS, name)
    docker("start", name)


def recover(name: str) -> None:
    """Finishes what an update that was cut off (power, shutdown) left behind."""
    if not inspect("container", name + PREVIOUS):
        return
    current = inspect("container", name)
    if current and current["State"]["Status"] == "running" and probe(name) is not None:
        docker("rm", "-f", name + PREVIOUS)
    else:
        log("An earlier update did not finish: putting the previous worker back")
        put_back(name)


def update(name: str, image: str | None, state: Path, wait: int) -> str:
    recover(name)
    container = inspect("container", name)
    if not container:
        raise Failed(f"there is no container called {name}")
    status = container["State"]["Status"]
    if status not in ("running", "restarting"):
        return f"{name} is {status}; left alone"
    if container["HostConfig"].get("AutoRemove"):
        raise Failed(f"{name} was started with --rm, so it cannot be put back if an update fails. Start it without --rm")

    ref = image or container["Config"]["Image"]
    old_id = container["Image"]
    docker("pull", "--quiet", ref)
    new = inspect("image", ref)
    if not new:
        raise Failed(f"{ref} is missing after the pull")
    if new["Id"] == old_id and ref == container["Config"]["Image"]:
        return f"{name} is up to date ({ref})"
    failed = state / f"{name}.failed"  # an image that did not start is not tried again by the timer
    if not image and failed.is_file() and failed.read_text().strip() == new["Id"]:
        return f"the newest {ref} did not start last time; waiting for another one"
    if status == "running":
        answer = probe(name)
        if answer != "idle":
            if answer is None:
                raise Failed(f"{name} does not answer, so it may be busy; not updating")
            return "the worker is busy; trying again later"
    old_image = inspect("image", old_id)
    if not old_image:
        raise Failed("the image of the running container is gone")
    body = create_body(container, old_image, ref)

    log(f"Updating {name} to {ref}")
    docker("rename", name, name + PREVIOUS)
    try:
        api_create(name, body)
        if status == "running" and probe(name + PREVIOUS) != "idle":  # a job may have arrived meanwhile
            put_back(name)
            return "the worker is busy; trying again later"
        docker("stop", "-t", "30", name + PREVIOUS)
        docker("start", name)
        if not wait_for_answer(name, wait):
            try:
                log(docker("logs", "--tail", "20", name))
            except Failed:
                pass
            failed.write_text(new["Id"])
            raise Failed("the new worker did not answer")
    except Failed:
        put_back(name)
        log("The previous worker is running again")
        raise
    docker("rm", name + PREVIOUS)
    failed.unlink(missing_ok=True)
    if old_id != new["Id"] and not (old_image.get("RepoTags") or []):
        try:
            docker("rmi", old_id)
        except Failed:
            pass  # still used by another container
    return f"{name} now runs {ref}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Update the HoloBurn render worker container")
    ap.add_argument("--name", default="holoburn-worker", help="container name (default: %(default)s)")
    ap.add_argument("--image", help="switch to this image; without it the container's own tag is followed")
    ap.add_argument("--wait", type=int, default=120, help="seconds to wait for the new worker to answer")
    args = ap.parse_args(argv)

    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "holoburn-worker-update"
    state.mkdir(parents=True, exist_ok=True)
    with (state / f"{args.name}.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("Another update is running")
            return 0
        try:
            log(update(args.name, args.image, state, args.wait))
        except Failed as exc:
            log(f"Update failed: {exc}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
