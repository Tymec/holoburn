#!/usr/bin/env python3
"""HoloBurn render worker.

A small standalone HTTP service that runs the HoloBurn generator CLIs
(`holostudio3d`, `disc-image-studio`) on a fast machine and returns the ISO to the
HoloBurn server. Python stdlib only; `zstandard` is optional and enables
compressed ISO transfer. With HoloBurn's rendering code next to it (the Docker image has it)
it also renders model views and estimates depth: see app/render_ops.py.

Security model
  * Every request must carry `Authorization: Bearer <token>` (constant-time compare).
  * Only the two known generator binaries are ever executed, always from an argv
    list (never through a shell), with a fixed subcommand allow-list.
  * All files live inside a per-job temp directory; file names are validated
    against a strict pattern, and any argv element that is not a flag, a number,
    a plain word or a job-file placeholder is rejected.
  * Render operations are a fixed list with checked parameters. They run HoloBurn's own code in
    a child process; the request cannot name a program, a module or a path outside the job.
  * Upload size is capped; job directories are deleted after use (and by a reaper).
The protocol is plain HTTP: run it on a trusted LAN/VPN only.
"""
from __future__ import annotations

import argparse
import ctypes
import functools
import hashlib
import hmac
import json
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

try:  # optional
    import zstandard as zstd  # type: ignore
except Exception:  # pragma: no cover
    zstd = None

VERSION = "1.4"
PROTOCOL = 1
PAIR_RE = re.compile(r"^[0-9a-f]{32,128}$")
PAIR_LOCK = threading.Lock()  # /api/pair is unauthenticated: serialize and slow it down

# binary -> allowed subcommands. Nothing else is ever executed.
ALLOWED: dict[str, tuple[str, ...]] = {
    "holostudio3d": ("hologram", "tilt-image", "diffraction-test", "track-alignment-test",
                    "direction-test"),
    "disc-image-studio": ("solve",),
}
BIN_ENV = {"holostudio3d": "HOLOSTUDIO3D_BIN", "disc-image-studio": "DISC_IMAGE_STUDIO_BIN"}

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
PLACEHOLDER_RE = re.compile(r"^@(in|out)/([A-Za-z0-9][A-Za-z0-9._-]{0,119})$")
PRESET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.json$")
# Plain argv words/numbers: flags, numbers, preset ids, pairs like "B9,92".
SAFE_ARG_RE = re.compile(r"^(?:-{1,2}[A-Za-z0-9][A-Za-z0-9-]*|-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|[A-Za-z0-9][A-Za-z0-9._,+:=-]{0,200})$")

MAX_ARGS = 200
JOB_TTL_S = 2 * 3600
PING_S = 5  # keep-alive line while a job prints nothing, so both ends notice a lost connection
OP_TIMEOUT_S = 30 * 60
MAX_COMPANION = 32 * 1024 * 1024


class Config:
    token: bytes = b""
    name: str = socket.gethostname()
    work_root: Path = Path(tempfile.gettempdir()) / f"holoburn-worker-{os.getuid()}"
    max_file: int = 2048 * 1024 * 1024
    max_total: int = 4096 * 1024 * 1024
    zstd_level: int = 3
    model_cache: Path = Path(os.path.expanduser("~")) / ".cache" / "holoburn-worker"


CFG = Config()
RUN_LOCK = threading.Lock()  # one render at a time: the CLI already uses every thread
PROCS: dict[str, subprocess.Popen] = {}
CANCELLED: set[str] = set()
OPS: dict[str, str] = {}  # render operations this worker can run -> fingerprint of their code (load_ops)
render_ops: Any = None


def find_binary(name: str) -> Optional[str]:
    env = os.environ.get(BIN_ENV[name])
    if env and os.access(env, os.X_OK):
        return env
    return shutil.which(name)


def cli_version(name: str) -> str:
    path = find_binary(name)
    if not path:
        return "missing"
    return _cli_version(path, os.stat(path).st_mtime)


@functools.lru_cache(maxsize=8)
def _cli_version(path: str, mtime: float) -> str:  # asked before every job, so remembered until the file changes
    for flag in ("--version", "version"):
        try:
            r = subprocess.run([path, flag], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
            text = (r.stdout or r.stderr or "").strip().splitlines()
            if r.returncode == 0 and text:
                return text[0][:120]
        except Exception:
            continue
    return "installed"


def child_env(job_dir: Optional[Path] = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "DOTNET_ROOT", "TMPDIR")}
    if job_dir is not None:
        env["HOME"] = str(job_dir / "home")
    return env


def build_id() -> str:
    """The id the image was built with (app/worker_build.py). "" when run without the image."""
    try:
        return (Path(__file__).resolve().parent / "holoburn_app" / "worker_build.id").read_text().strip()
    except OSError:
        return ""


def load_ops() -> None:
    """Find HoloBurn's rendering code and ask it which operations work here. None is fine: ISO builds only."""
    global render_ops
    OPS.clear()
    here = Path(__file__).resolve().parent
    for d in (os.environ.get("HOLOBURN_WORKER_APP_DIR"), here / "holoburn_app", here.parent / "app"):
        if d and (Path(d) / "render_ops.py").is_file():
            break
    else:
        return
    try:
        if str(d) not in sys.path:
            sys.path.append(str(d))
        import render_ops as mod

        render_ops = mod
        r = subprocess.run([sys.executable, "-B", str(mod.HERE / "render_ops.py"), "--probe"], env=child_env(),
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=180)
        OPS.update(json.loads(r.stdout))
    except Exception as exc:
        print(f"[worker] render operations are off: {exc}", file=sys.stderr, flush=True)


PRCTL = getattr(ctypes.CDLL(None), "prctl", None)  # Linux only; looked up here because little is safe between fork and exec


def die_with(parent: int) -> None:
    """Runs in a new child: the kernel kills it when the worker is gone, however the worker ended (PR_SET_PDEATHSIG)."""
    if PRCTL is not None:
        PRCTL(1, signal.SIGKILL)
        if os.getppid() != parent:  # the worker ended before the line above
            os._exit(1)


def private_dir(d: Path) -> None:
    """The default work folder is in the shared temp folder: only this user may own it, read it or write to it."""
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = d.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        sys.exit(f"{d} belongs to another user. Remove it or choose another folder with --work-dir.")
    d.chmod(0o700)


def kill_tree(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # started in its own session, so this includes its children
    except (ProcessLookupError, PermissionError):
        pass


def dir_size(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file())


def validate_argv(argv: Any) -> list[str]:
    if not isinstance(argv, list) or not argv or len(argv) > MAX_ARGS or not all(isinstance(a, str) for a in argv):
        raise ValueError("argv must be a non-empty list of strings")
    binary = argv[0]
    if binary not in ALLOWED:
        raise ValueError(f"binary not allowed: {binary!r}")
    if len(argv) < 2 or argv[1] not in ALLOWED[binary]:
        raise ValueError(f"subcommand not allowed for {binary}: {argv[1:2]!r}")
    for a in argv[1:]:
        if len(a) > 4096:
            raise ValueError("argument too long")
        parts = a.split(",")
        if any(p.startswith("@") for p in parts):
            if not all(PLACEHOLDER_RE.match(p) for p in parts):
                raise ValueError(f"bad file placeholder: {a[:80]!r}")
            continue
        if "/" in a or "\\" in a or ".." in a or a.startswith("~") or "\x00" in a:
            raise ValueError(f"path-like argument rejected: {a[:80]!r}")
        if not SAFE_ARG_RE.match(a):
            raise ValueError(f"unsafe argument rejected: {a[:80]!r}")
    return argv


def resolve_argv(argv: list[str], job_dir: Path) -> tuple[list[str], Path]:
    """Replace @in/@out placeholders with absolute paths inside job_dir. Returns (argv, output_path)."""
    out_path: Optional[Path] = None
    root = job_dir.resolve()
    resolved: list[str] = []
    for a in argv:
        if "@" in a:
            vals = []
            for p in a.split(","):
                m = PLACEHOLDER_RE.match(p)
                if not m:
                    raise ValueError("bad placeholder")
                sub = m.group(1)
                path = (root / sub / m.group(2)).resolve()
                if root not in path.parents:
                    raise ValueError("path escapes job dir")
                if sub == "out":
                    if out_path is not None or not m.group(2).lower().endswith(".iso"):
                        raise ValueError("exactly one .iso output allowed")
                    out_path = path
                elif not path.is_file():
                    raise ValueError(f"missing input file: {m.group(2)}")
                vals.append(str(path))
            resolved.append(",".join(vals))
        else:
            resolved.append(a)
    if out_path is None:
        raise ValueError("no output placeholder in argv")
    return resolved, out_path


def file_entry(p: Path) -> dict[str, Any]:
    return {"name": p.name, "size": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}


def companions(iso: Path) -> list[dict[str, Any]]:
    """The key and preview pictures the CLI wrote next to the ISO: <iso name>-key.txt, -map.png, -views.png."""
    return [file_entry(p) for p in sorted(iso.parent.iterdir())
            if p.name.startswith(iso.stem + "-") and p.suffix in (".txt", ".png") and NAME_RE.match(p.name)
            and p.is_file() and not p.is_symlink() and p.stat().st_size <= MAX_COMPANION]


def job_dir_for(job_id: str) -> Path:
    if not JOB_ID_RE.match(job_id):
        raise ValueError("bad job id")
    return CFG.work_root / job_id


def reaper() -> None:
    while True:
        time.sleep(300)
        try:
            now = time.time()
            for d in CFG.work_root.iterdir():
                if d.is_dir() and JOB_ID_RE.match(d.name) and now - d.stat().st_mtime > JOB_TTL_S and d.name not in PROCS:
                    shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "HoloBurnWorker/" + VERSION
    protocol_version = "HTTP/1.0"  # streaming bodies are close-delimited
    timeout = 60  # s without a byte moving: a caller that stops half way does not keep its thread

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[worker] %s %s\n" % (self.address_string(), fmt % args))

    def _send_json(self, code: int, obj: Any) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authed(self) -> bool:
        hdr = self.headers.get("Authorization", "")
        got = hdr[7:].strip().encode() if hdr.lower().startswith("bearer ") else b""
        ok = hmac.compare_digest(got, CFG.token) if CFG.token else False
        if not ok:
            time.sleep(0.4)  # blunt brute-force throttle
            self._send_json(401, {"error": "unauthorized"})
        return ok

    def _read_json(self, limit: int = 1 << 20) -> Any:
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > limit:
            raise ValueError("body too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/hello":  # discovery: no auth, reveals nothing but identity
            return self._send_json(200, {"service": "holoburn-worker", "name": CFG.name, "version": VERSION,
                                         "protocol": PROTOCOL, "pairing": "hmac-sha256-v1"})
        if not self._authed():
            return
        if path == "/api/info":
            return self._info()
        m = re.match(r"^/api/jobs/([0-9a-f]{32})/output$", path)
        if m:
            return self._output(m.group(1))
        m = re.match(r"^/api/jobs/([0-9a-f]{32})/files/out/([^/]+)$", path)
        if m:
            return self._result_file(m.group(1), m.group(2))
        self._send_json(404, {"error": "not found"})

    def _pair(self) -> None:
        """Proves the worker knows the token without revealing it (HMAC over the caller's nonce)."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > 1024:
                raise ValueError("body too large")
            nonce = json.loads(self.rfile.read(n) or b"{}").get("nonce")
            if not isinstance(nonce, str) or not PAIR_RE.match(nonce):
                raise ValueError("nonce must be 32-128 lowercase hex characters")
        except Exception as exc:
            return self._send_json(400, {"error": str(exc)})
        with PAIR_LOCK:
            time.sleep(0.2)
            proof = hmac.new(CFG.token, b"holoburn-worker-pair:v1:" + nonce.encode(), "sha256").hexdigest()
        self._send_json(200, {"proof": proof})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/pair":
            return self._pair()
        if not self._authed():
            return
        if path == "/api/jobs":
            return self._create()
        m = re.match(r"^/api/jobs/([0-9a-f]{32})/(run|op|cancel)$", path)
        if m:
            return {"run": self._run, "op": self._run_op, "cancel": self._cancel}[m.group(2)](m.group(1))
        self._send_json(404, {"error": "not found"})

    def do_PUT(self) -> None:  # noqa: N802
        if not self._authed():
            return
        m = re.match(r"^/api/jobs/([0-9a-f]{32})/files/(in|preset)/([^/]+)$", self.path.split("?", 1)[0])
        if not m:
            return self._send_json(404, {"error": "not found"})
        self._upload(m.group(1), m.group(2), m.group(3))

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._authed():
            return
        m = re.match(r"^/api/jobs/([0-9a-f]{32})$", self.path.split("?", 1)[0])
        if not m:
            return self._send_json(404, {"error": "not found"})
        self._cancel(m.group(1), reply=False)
        shutil.rmtree(job_dir_for(m.group(1)), ignore_errors=True)
        self._send_json(200, {"ok": True})

    def _info(self) -> None:
        self._send_json(200, {
            "name": CFG.name,
            "version": VERSION,
            "build": build_id(),
            "holostudio3d_ref": os.environ.get("HOLOSTUDIO3D_REF", ""),
            "threads": os.cpu_count() or 1,
            "zstd": zstd is not None,
            "busy": RUN_LOCK.locked(),
            "cli": {n: cli_version(n) for n in ALLOWED},
            "max_file_bytes": CFG.max_file,
            "max_total_bytes": CFG.max_total,
            "ops": OPS,
        })

    def _create(self) -> None:
        job_id = uuid.uuid4().hex
        d = job_dir_for(job_id)
        d.mkdir(mode=0o700, parents=True)
        for sub in ("in", "out", "home"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        self._send_json(200, {"job_id": job_id})

    def _upload(self, job_id: str, kind: str, name: str) -> None:
        d = job_dir_for(job_id)
        if not d.is_dir():
            return self._send_json(404, {"error": "no such job"})
        ok = PRESET_RE.match(name) if kind == "preset" else NAME_RE.match(name)
        if not ok:
            return self._send_json(400, {"error": "bad file name"})
        length = int(self.headers.get("Content-Length") or -1)
        if length < 0 or length > CFG.max_file:
            return self._send_json(413, {"error": f"upload exceeds {CFG.max_file} bytes"})
        total = dir_size(d)
        if total + length > CFG.max_total:
            return self._send_json(413, {"error": "job upload total exceeds limit"})
        if kind == "preset":
            dest_dir = d / "home" / "Documents" / "HoloStudio3D" / "Presets"
            dest_dir.mkdir(parents=True, exist_ok=True)
        else:
            dest_dir = d / "in"
        dest = dest_dir / name
        left = length
        with dest.open("wb") as f:
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            dest.unlink(missing_ok=True)
            return self._send_json(400, {"error": "truncated upload"})
        self._send_json(200, {"ok": True, "size": length})

    def _stream(self, obj: dict) -> bool:
        try:
            self.wfile.write(json.dumps(obj).encode() + b"\n")
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionError, OSError):
            return False

    def _run(self, job_id: str) -> None:
        try:
            body = self._read_json()
            d = job_dir_for(job_id)
            if not d.is_dir():
                return self._send_json(404, {"error": "no such job"})
            argv = validate_argv(body.get("argv"))
            resolved, out_path = resolve_argv(argv, d)
        except Exception as exc:
            return self._send_json(400, {"error": str(exc)})
        binary = find_binary(argv[0])
        if not binary:
            return self._send_json(503, {"error": f"{argv[0]} is not installed on the worker"})

        def result(rc: int) -> dict[str, Any]:
            size = out_path.stat().st_size if out_path.is_file() else 0
            if rc == 0 and size == 0:
                rc = 1
                self._stream({"t": "log", "line": "[worker] CLI exited 0 but produced no ISO"})
            return {"rc": rc, "size": size, "files": companions(out_path) if rc == 0 else []}

        env = child_env(d)
        env.update({
            "XDG_DATA_HOME": str(d / "home" / ".local" / "share"),
            "DOTNET_BUNDLE_EXTRACT_BASE_DIR": str(d / "home" / ".net"),
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        })
        (d / "home" / ".local" / "share" / "DiscImageStudio").mkdir(parents=True, exist_ok=True)
        self._execute(job_id, [binary, *resolved[1:]], env, f"{argv[0]} {argv[1]}", result)

    def _run_op(self, job_id: str) -> None:
        """Run one named render operation (see render_ops.OPS) on the uploaded files."""
        d = job_dir_for(job_id)
        try:
            body = self._read_json(4 << 20)
            if not d.is_dir():
                return self._send_json(404, {"error": "no such job"})
            if render_ops is None or not isinstance(body, dict) or body.get("op") not in OPS:
                return self._send_json(400, {"error": "operation not available on this worker"})
            req = render_ops.check_request(body)
            root = (d / "bundle").resolve()
            for f in req["files"]:
                src, dest = d / "in" / f["upload"], (root / f["role"] / f["path"]).resolve()
                if root not in dest.parents:
                    raise ValueError("path escapes job dir")
                if not src.is_file():
                    raise ValueError(f"missing input file: {f['upload']}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dest)
            (d / "scratch").mkdir(exist_ok=True)
            (d / "request.json").write_text(json.dumps(req), encoding="utf-8")
        except Exception as exc:
            return self._send_json(400, {"error": str(exc)})

        def result(rc: int) -> dict[str, Any]:
            files = []
            for name in render_ops.output_names(req["op"], req["params"]) if rc == 0 else []:
                p = d / "out" / name
                if not p.is_file():
                    return {"rc": 1, "files": []}
                files.append(file_entry(p))
            return {"rc": rc, "files": files}

        env = child_env(d)
        env.update({"TMPDIR": str(d / "scratch"), "HOLOBURN_MODEL_CACHE": str(CFG.model_cache)})
        self._execute(job_id, [sys.executable, "-B", str(render_ops.HERE / "render_ops.py"), str(d)], env, req["op"], result,
                      stderr=None, timeout=OP_TIMEOUT_S)

    def _execute(self, job_id: str, cmd: list[str], env: dict[str, str], label: str, result: Any,
                 stderr: Any = subprocess.STDOUT, timeout: float = 0) -> None:
        """Run one child process and stream its output as JSON lines. `result(rc)` completes the last line."""
        d = job_dir_for(job_id)
        if not RUN_LOCK.acquire(blocking=False):
            return self._send_json(409, {"error": "worker busy"})
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            started = time.time()
            self._stream({"t": "log", "line": f"[worker {CFG.name}] {label} ({os.cpu_count()} threads)"})
            parent = os.getpid()
            proc = subprocess.Popen(  # argv list, never a shell. This thread waits for it: die_with is tied to the thread.
                cmd, cwd=str(d / "out"), env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=stderr, shell=False, start_new_session=True, preexec_fn=lambda: die_with(parent),
            )
            PROCS[job_id] = proc
            alive = True
            buf = b""
            assert proc.stdout is not None
            fd = proc.stdout.fileno()
            while True:
                if timeout and time.time() - started > timeout:
                    self._stream({"t": "log", "line": f"error: stopped after {int(timeout)} s"})
                    kill_tree(proc)
                    break
                if not select.select([fd], [], [], PING_S)[0]:
                    alive = self._stream({"t": "ping"})
                else:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    buf += chunk
                while True:
                    cut = [i for i in (buf.find(b"\n"), buf.find(b"\r")) if i != -1]
                    if not cut:
                        break
                    line = buf[: min(cut)].decode("utf-8", errors="replace")
                    buf = buf[min(cut) + 1:]
                    if line.strip() and alive:
                        alive = self._stream({"t": "log", "line": line})
                if not alive:
                    kill_tree(proc)
                    break
            if buf.strip() and alive:
                self._stream({"t": "log", "line": buf.decode("utf-8", errors="replace")})
            rc = proc.wait()
            proc.stdout.close()
            PROCS.pop(job_id, None)
            if job_id in CANCELLED:
                CANCELLED.discard(job_id)
                self._stream({"t": "done", "rc": -9, "error": "cancelled"})
                return
            if not alive:  # nobody is left to fetch the result
                shutil.rmtree(d, ignore_errors=True)
                return
            self._stream({"t": "done", **result(rc), "seconds": round(time.time() - started, 1)})
        finally:
            RUN_LOCK.release()

    def _result_file(self, job_id: str, name: str) -> None:
        p = job_dir_for(job_id) / "out" / name
        if not NAME_RE.match(name) or p.is_symlink() or not p.is_file():
            return self._send_json(404, {"error": "no such file"})
        with p.open("rb") as f:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
            self.end_headers()
            shutil.copyfileobj(f, self.wfile, 1 << 20)

    def _output(self, job_id: str) -> None:
        d = job_dir_for(job_id)
        isos = sorted((d / "out").glob("*.iso")) if d.is_dir() else []
        if not isos:
            return self._send_json(404, {"error": "no output"})
        iso = isos[0]
        size = iso.stat().st_size
        want_zstd = zstd is not None and self.headers.get("X-Accept-Zstd") == "1"
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("X-Raw-Size", str(size))
        if want_zstd:
            self.send_header("X-Encoding", "zstd")
        else:
            self.send_header("Content-Length", str(size))
        self.end_headers()
        with iso.open("rb") as f:
            if want_zstd:
                cctx = zstd.ZstdCompressor(level=CFG.zstd_level, threads=-1, write_checksum=True)
                cctx.copy_stream(f, self.wfile, read_size=1 << 20, write_size=1 << 20)
            else:
                shutil.copyfileobj(f, self.wfile, 1 << 20)

    def _cancel(self, job_id: str, reply: bool = True) -> None:
        proc = PROCS.get(job_id)
        if proc:
            CANCELLED.add(job_id)
            kill_tree(proc)
            if not reply:  # the job dir is about to be deleted
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
        if reply:
            self._send_json(200, {"ok": True})


def main() -> None:
    ap = argparse.ArgumentParser(description="HoloBurn render worker")
    ap.add_argument("--host", default=os.environ.get("HOLOBURN_WORKER_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("HOLOBURN_WORKER_PORT", "8766")))
    ap.add_argument("--token", default=os.environ.get("HOLOBURN_WORKER_TOKEN", ""), help="shared token (prefer the env var or --token-file)")
    ap.add_argument("--token-file", default=os.environ.get("HOLOBURN_WORKER_TOKEN_FILE", ""))
    ap.add_argument("--name", default=os.environ.get("HOLOBURN_WORKER_NAME", socket.gethostname()))
    ap.add_argument("--work-dir", default=os.environ.get("HOLOBURN_WORKER_DIR", str(CFG.work_root)))
    ap.add_argument("--model-cache", default=os.environ.get("HOLOBURN_WORKER_MODEL_CACHE", str(CFG.model_cache)),
                    help="where the depth model is kept after its first download")
    ap.add_argument("--max-file-mb", type=int, default=int(os.environ.get("HOLOBURN_WORKER_MAX_FILE_MB", "2048")))
    ap.add_argument("--max-total-mb", type=int, default=int(os.environ.get("HOLOBURN_WORKER_MAX_TOTAL_MB", "4096")))
    args = ap.parse_args()

    token = args.token
    if args.token_file:
        token = Path(args.token_file).read_text().strip()
    if len(token) < 16:
        sys.exit("A shared token of at least 16 characters is required (HOLOBURN_WORKER_TOKEN, --token-file or --token).")
    CFG.token = token.encode()
    CFG.name = args.name
    CFG.work_root = Path(args.work_dir)
    CFG.model_cache = Path(args.model_cache)
    CFG.max_file = args.max_file_mb * 1024 * 1024
    CFG.max_total = args.max_total_mb * 1024 * 1024
    srv = ThreadingHTTPServer((args.host, args.port), Handler)  # first: with the port taken, another worker may be using the folder
    srv.daemon_threads = True
    if CFG.work_root == Config.work_root:
        private_dir(CFG.work_root)
    CFG.work_root.mkdir(parents=True, exist_ok=True)
    for d in CFG.work_root.iterdir():  # leftovers from a previous run
        if d.is_dir() and JOB_ID_RE.match(d.name):
            shutil.rmtree(d, ignore_errors=True)
    threading.Thread(target=reaper, daemon=True).start()

    load_ops()
    for sig in (signal.SIGTERM, signal.SIGHUP):  # SIGHUP: the terminal was closed. nohup ignores it, so it stays ignored.
        if signal.getsignal(sig) != signal.SIG_IGN:
            signal.signal(sig, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())
    print(f"[worker] {CFG.name} listening on {args.host}:{args.port} "
          f"(threads={os.cpu_count()}, zstd={'yes' if zstd else 'no'}, "
          f"holostudio3d={'ok' if find_binary('holostudio3d') else 'MISSING'}, "
          f"disc-image-studio={'ok' if find_binary('disc-image-studio') else 'MISSING'}, "
          f"render operations={', '.join(OPS) or 'none'})", flush=True)
    print("[worker] plain HTTP: only expose this on a trusted LAN/VPN.", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    for proc in list(PROCS.values()):
        kill_tree(proc)


if __name__ == "__main__":
    main()
