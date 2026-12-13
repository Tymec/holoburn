"""Client side of the optional PC render worker (see worker/holodisc_worker.py).

The Studio offloads ISO generator CLI runs (`holostudio3d` / `disc-image-studio`)
to a faster machine. Any problem (disabled, offline, busy, failed mid-job) makes
`try_offload` return None, and the caller runs the CLI locally as before.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shlex
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Body, HTTPException

try:
    import zstandard as zstd  # type: ignore
except Exception:  # pragma: no cover
    zstd = None

ALLOWED = {
    "holostudio3d": ("hologram", "tilt-image", "diffraction-test"),
    "disc-image-studio": ("solve",),
}
OUT_FLAGS = ("--out", "--iso-output")
MASK = "•" * 8

router = APIRouter()


# ───────────────────────── settings helpers ─────────────────────────


def mask_token(token: str) -> str:
    return f"{MASK}{token[-4:]}" if token else ""


def mask_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Copy of settings that never carries the worker token in full."""
    out = dict(settings)
    tok = str(out.get("render_worker_token") or "")
    out["render_worker_token"] = mask_token(tok)
    out["render_worker_token_set"] = bool(tok)
    return out


def _norm_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and not re.match(r"^https?://", url, re.I):
        url = "http://" + url
    p = urlparse(url)
    if url and not p.hostname:
        raise ValueError("Invalid worker URL")
    return url[:300]


def _req(url: str, token: str, method: str = "GET", data: Any = None, headers: Optional[dict] = None,
         timeout: float = 30) -> Any:
    h = {"Authorization": f"Bearer {token}"}
    h.update(headers or {})
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    return urllib.request.urlopen(r, timeout=timeout)


def _err_text(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            return f"HTTP {exc.code}: {json.loads(exc.read()).get('error', '')}"
        except Exception:
            return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return f"unreachable ({exc.reason})"
    return str(exc) or exc.__class__.__name__


def fetch_info(url: str, token: str, timeout: float = 6) -> dict[str, Any]:
    with _req(f"{url}/api/info", token, timeout=timeout) as resp:
        return json.loads(resp.read())


# ───────────────────────── API routes (config + test) ─────────────────────────


def _srv():
    import server  # lazy: avoids a circular import at module load

    return server


@router.get("/api/render-worker/config")
async def get_config() -> dict[str, Any]:
    s = _srv()._load_settings()
    tok = str(s.get("render_worker_token") or "")
    return {
        "enabled": bool(s.get("render_worker_enabled")),
        "url": str(s.get("render_worker_url") or ""),
        "token_masked": mask_token(tok),
        "token_set": bool(tok),
        "zstd": zstd is not None,
    }


@router.post("/api/render-worker/config")
async def post_config(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    srv = _srv()
    cur = srv._load_settings()
    if payload.get("enabled") is not None:
        cur["render_worker_enabled"] = bool(payload["enabled"])
    if payload.get("url") is not None:
        try:
            cur["render_worker_url"] = _norm_url(str(payload["url"]))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    tok = payload.get("token")
    if tok is not None:
        tok = str(tok).strip()
        # An empty or still-masked value means "keep the stored token".
        if tok and MASK not in tok:
            cur["render_worker_token"] = tok[:200]
        elif payload.get("clear_token"):
            cur["render_worker_token"] = ""
    srv.SETTINGS_FILE.write_text(json.dumps(cur, indent=2))
    srv._auto_backup_data()
    return await get_config()

# ───────────────────────── setup snippets (UI only) ─────────────────────────

DEFAULT_WORKER_IMAGE = "ghcr.io/tymec/holodisc-studio-worker"
WORKER_PORT = 8766
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
# Shown when no token is saved. Shorter than the worker's 16-character minimum, so a pasted
# snippet fails to start instead of running a worker with a known token; no shell metacharacters.
TOKEN_PLACEHOLDER = "PASTE_TOKEN"


def _worker_image(version: str) -> str:
    repo = os.environ.get("HOLODISC_WORKER_IMAGE") or DEFAULT_WORKER_IMAGE
    tag = os.environ.get("HOLODISC_WORKER_TAG") or ".".join(version.split(".")[:2])
    return f"{repo}:{tag}"


def build_setup(image: str, token: str, port: int, name: str) -> dict[str, Any]:
    tok = token or TOKEN_PLACEHOLDER
    q = shlex.quote
    docker_run = (
        f"docker run -d --name holodisc-worker --restart unless-stopped -p {int(port)}:{WORKER_PORT} "
        f"-e {q('HOLODISC_WORKER_TOKEN=' + tok)} -e {q('HOLODISC_WORKER_NAME=' + name)} {q(image)}"
    )
    def y(v: str) -> str:
        # JSON strings are valid YAML double-quoted scalars (quotes, backslashes, controls escaped);
        # "$$" keeps Compose from interpolating a "$" in the value.
        return json.dumps(v).replace("$", "$$")

    compose = (
        "services:\n"
        "  holodisc-worker:\n"
        f"    image: {y(image)}\n"
        "    container_name: holodisc-worker\n"
        "    restart: unless-stopped\n"
        "    ports:\n"
        f'      - "{int(port)}:{WORKER_PORT}"\n'
        "    environment:\n"
        f"      HOLODISC_WORKER_TOKEN: {y(tok)}\n"
        f"      HOLODISC_WORKER_NAME: {y(name)}\n"
        "      # Optional upload caps (MB):\n"
        '      # HOLODISC_WORKER_MAX_FILE_MB: "2048"\n'
        '      # HOLODISC_WORKER_MAX_TOTAL_MB: "4096"\n'
    )
    notes = [
        "Run it on a trusted LAN or VPN only (plain HTTP).",
        "x86-64 only: on Apple Silicon or ARM it runs slowly under emulation.",
        f"Update: `docker pull {image}` and recreate (`docker compose pull && docker compose up -d`).",
        f"Then set the worker URL to `http://<this PC's IP>:{port}` and press Test connection.",
    ]
    return {"image": image, "token_set": bool(token), "port": port, "name": name,
            "docker_run": docker_run, "compose": compose, "notes": notes}


@router.get("/api/render-worker/setup")
async def get_setup(name: str = "desktop") -> dict[str, Any]:
    if not NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="Name must be 1-40 characters: letters, digits, '.', '_' or '-'.")
    srv = _srv()
    s = srv._load_settings()
    token = str(s.get("render_worker_token") or "")
    port = WORKER_PORT
    try:
        port = urlparse(str(s.get("render_worker_url") or "")).port or WORKER_PORT
    except ValueError:
        pass
    res = build_setup(_worker_image(str(srv.app.version)), token, port, name)
    ctx = getattr(srv.app.state, "assistants", None)
    if ctx is not None:
        ctx.activity.append(source="ui", tool="render_worker.setup_viewed", result="ok", args={"name": name})
    return res


@router.post("/api/render-worker/test")
async def test_connection(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    cur = _srv()._load_settings()
    try:
        url = _norm_url(str(payload.get("url") or cur.get("render_worker_url") or ""))
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    tok = str(payload.get("token") or "").strip()
    if not tok or MASK in tok:
        tok = str(cur.get("render_worker_token") or "")
    if not url or not tok:
        return {"ok": False, "error": "Enter the worker URL and token first."}
    t0 = time.time()
    try:
        info = await asyncio.to_thread(fetch_info, url, tok)
    except Exception as exc:
        return {"ok": False, "error": _err_text(exc)}
    return {
        "ok": True,
        "name": info.get("name"),
        "threads": info.get("threads"),
        "cli": info.get("cli") or {},
        "zstd": bool(info.get("zstd")),
        "busy": bool(info.get("busy")),
        "version": info.get("version"),
        "latency_ms": int((time.time() - t0) * 1000),
    }


def generate_token() -> str:
    return secrets.token_hex(24)


# ───────────────────────── offload ─────────────────────────


def _plan(cmd: list[str], out_cap: int) -> tuple[list[str], list[tuple[Path, str]], str]:
    """Translate a local argv into a worker argv. Returns (argv, [(local_file, upload_name)], out_name).
    Raises ValueError when the command cannot be offloaded."""
    if len(cmd) < 2 or cmd[0] not in ALLOWED or cmd[1] not in ALLOWED[cmd[0]]:
        raise ValueError("not an offloadable generator command")
    uploads: list[tuple[Path, str]] = []
    names: dict[str, str] = {}
    out_name = ""
    argv = [cmd[0]]
    prev = ""
    for tok in cmd[1:]:
        if prev in OUT_FLAGS:
            out_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(tok).name)[:100].lstrip(".-_") or "out.iso"
            if not out_name.lower().endswith(".iso"):
                raise ValueError("output is not an .iso")
            argv.append(f"@out/{out_name}")
            prev = tok
            continue
        prev = tok
        parts = tok.split(",")
        if tok.startswith("/") and all(p and Path(p).is_file() for p in parts):
            mapped = []
            for p in parts:
                if p not in names:
                    base = re.sub(r"[^A-Za-z0-9._-]", "_", Path(p).name)[:100].lstrip(".-_") or "f"
                    nm = f"{len(names):02d}_{base}"
                    names[p] = nm
                    uploads.append((Path(p), nm))
                mapped.append(f"@in/{names[p]}")
            argv.append(",".join(mapped))
        elif tok.startswith("/") or "/" in tok:
            raise ValueError(f"unmapped path argument: {tok[:80]}")
        else:
            argv.append(tok)
    if not out_name:
        raise ValueError("no output ISO in command")
    return argv, uploads, out_name


def _run_remote(
    job: Any, url: str, token: str, info: dict, presets_dir: Path, emit: Callable[[str], None],
    cancelled: Callable[[], bool], job_id_box: list,
) -> int:
    """Blocking implementation (runs in a thread). Returns the CLI exit code, raises on transport/protocol failure."""
    out_iso = Path(next(t for p, t in zip(job.cmd, job.cmd[1:]) if p in OUT_FLAGS))
    argv, uploads, out_name = _plan(job.cmd, 0)
    max_file = int(info.get("max_file_bytes") or 0)
    max_total = int(info.get("max_total_bytes") or 0)
    sizes = [p.stat().st_size for p, _ in uploads]
    if max_file and any(s > max_file for s in sizes):
        raise RuntimeError("an input file exceeds the worker upload limit")
    if max_total and sum(sizes) > max_total:
        raise RuntimeError("inputs exceed the worker total upload limit")

    with _req(f"{url}/api/jobs", token, "POST", data=b"{}", headers={"Content-Type": "application/json"}) as r:
        jid = json.loads(r.read())["job_id"]
    job_id_box.append(jid)

    # Custom preset JSON (built-in presets live inside the CLI).
    preset = ""
    preset_file: Optional[Path] = None
    if "--preset" in job.cmd:
        preset = job.cmd[job.cmd.index("--preset") + 1]
    if preset and re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$", preset):
        pf = presets_dir / f"{preset}.json"
        if pf.is_file():
            preset_file = pf
    queue = [(p, n, "in") for p, n in uploads]
    if preset_file:
        queue.append((preset_file, preset_file.name, "preset"))
    total = sum(p.stat().st_size for p, _, _ in queue)
    emit(f"Uploading {len(queue)} file(s), {total / 1e6:.1f} MB")
    t0 = time.time()
    for path, nm, kind in queue:
        with path.open("rb") as fh:
            _req(f"{url}/api/jobs/{jid}/files/{kind}/{nm}", token, "PUT", data=fh,
                 headers={"Content-Length": str(path.stat().st_size), "Content-Type": "application/octet-stream"},
                 timeout=120).read()
    emit(f"Upload done in {time.time() - t0:.1f}s; rendering")

    body = json.dumps({"argv": argv}).encode()
    done: Optional[dict] = None
    with _req(f"{url}/api/jobs/{jid}/run", token, "POST", data=body,
              headers={"Content-Type": "application/json"}, timeout=120) as resp:
        for raw in resp:
            if cancelled():
                return -1
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("t") == "log":
                emit(str(msg.get("line", "")))
            elif msg.get("t") == "done":
                done = msg
    if cancelled():
        return -1
    if not done:
        raise RuntimeError("worker connection dropped before the job finished")
    if int(done.get("rc", 1)) != 0:
        raise RuntimeError(f"worker CLI exited with code {done.get('rc')}")
    raw_size = int(done.get("size") or 0)

    part = out_iso.with_name(out_iso.name + ".part")
    use_zstd = zstd is not None and bool(info.get("zstd"))
    emit(f"Downloading ISO ({raw_size / 1e6:.0f} MB{', zstd' if use_zstd else ''})")
    t1 = time.time()
    written = 0
    try:
        with _req(f"{url}/api/jobs/{jid}/output", token, headers={"X-Accept-Zstd": "1"} if use_zstd else {},
                  timeout=120) as resp, part.open("wb") as fout:
            compressed = resp.headers.get("X-Encoding") == "zstd"
            src: Any = zstd.ZstdDecompressor().stream_reader(resp) if compressed else resp
            nxt = 0.0
            while True:
                if cancelled():
                    return -1
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                fout.write(chunk)
                written += len(chunk)
                if raw_size and written / raw_size >= nxt:
                    emit(f"Downloading ISO {int(100 * written / raw_size)}%")
                    nxt += 0.25
        if written != raw_size:
            raise RuntimeError(f"ISO size mismatch ({written} of {raw_size} bytes)")
        out_iso.parent.mkdir(parents=True, exist_ok=True)
        part.replace(out_iso)
    finally:
        part.unlink(missing_ok=True)
    emit(f"ISO received in {time.time() - t1:.1f}s ({written / 1e6:.0f} MB)")
    return 0


async def try_offload(job: Any, settings: dict[str, Any], presets_dir: Path) -> Optional[int]:
    """Run a generator job on the render worker. Returns the exit code on success (0) or -1 when the
    job was cancelled; returns None to tell the caller to run the CLI locally."""
    if not settings.get("render_worker_enabled") or not job.cmd or job.cmd[0] not in ALLOWED:
        return None
    url = str(settings.get("render_worker_url") or "").rstrip("/")
    token = str(settings.get("render_worker_token") or "")
    if not url or not token:
        return None
    try:
        _plan(job.cmd, 0)
    except ValueError as exc:
        job.emit(f"[render worker] not used: {exc}; generating locally")
        return None

    loop = asyncio.get_running_loop()

    def emit(msg: str) -> None:
        loop.call_soon_threadsafe(job.emit, msg)

    try:
        info = await asyncio.to_thread(fetch_info, url, token)
    except Exception as exc:
        job.emit(f"[render worker] offline ({_err_text(exc)}); generating locally")
        return None
    if info.get("busy"):
        job.emit(f"[render worker] {info.get('name')} is busy; generating locally")
        return None

    name = info.get("name") or url
    job.emit(f"Rendering on {name} ({info.get('threads')} threads)")
    jid_box: list[str] = []
    cancelled = lambda: job.status == "cancelled"  # noqa: E731
    task = asyncio.create_task(asyncio.to_thread(_run_remote, job, url, token, info, presets_dir, emit, cancelled, jid_box))

    async def _watch_cancel() -> None:
        while not task.done():
            if cancelled() and jid_box:
                try:
                    await asyncio.to_thread(lambda: _req(f"{url}/api/jobs/{jid_box[0]}/cancel", token, "POST", data=b"", timeout=10).read())
                except Exception:
                    pass
                return
            await asyncio.sleep(1)

    watcher = asyncio.create_task(_watch_cancel())
    try:
        rc = await task
    except Exception as exc:
        job.emit(f"[render worker] failed ({_err_text(exc)}); falling back to local generation")
        rc = None
    finally:
        watcher.cancel()
        if jid_box:
            try:
                await asyncio.to_thread(lambda: _req(f"{url}/api/jobs/{jid_box[0]}", token, "DELETE", timeout=10).read())
            except Exception:
                pass
    if rc is None:
        return None
    if rc != 0:  # cancelled
        return rc
    return 0
