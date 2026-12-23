"""Client side of the optional PC render worker (see worker/holoburn_worker.py).

HoloBurn offloads ISO generator CLI runs (`holostudio3d` / `disc-image-studio`)
to a faster machine. Any problem (disabled, offline, busy, failed mid-job) makes
`try_offload` return None, and the caller runs the CLI locally as before.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import shlex
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Body, HTTPException, Request

import worker_build

try:
    import zstandard as zstd  # type: ignore
except Exception:  # pragma: no cover
    zstd = None

ALLOWED = {
    "holostudio3d": ("hologram", "tilt-image", "diffraction-test", "track-alignment-test",
                    "direction-test"),
    "disc-image-studio": ("solve",),
}
OUT_FLAGS = ("--out", "--iso-output")
FILE_FLAGS = ("--image", "--image1", "--image2", "--image3", "--image4", "--frames", "--model", "--depthmap", "--sbs", "--left", "--right")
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
    if os.environ.get("HOLOBURN_MOCK", "") == "1":
        out["mock"] = True  # the UI shows the MOCK banner from this
    return out


def clean_config(saved: dict[str, Any]) -> dict[str, Any]:
    """The worker's settings out of a backup's settings.json. ValueError for a URL that is none."""
    out: dict[str, Any] = {}
    if "render_worker_enabled" in saved:
        out["render_worker_enabled"] = bool(saved["render_worker_enabled"])
    if "render_worker_url" in saved:
        out["render_worker_url"] = _norm_url(str(saved["render_worker_url"]))
    if "render_worker_token" in saved:
        out["render_worker_token"] = str(saved["render_worker_token"]).strip()[:200]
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
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    r.add_unredirected_header("Authorization", f"Bearer {token}")  # never sent on to where a redirect points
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


MAX_LINE = 1 << 16
IDLE_S = 120  # without a complete line; the worker sends one at least every 5 s


def _small_json(resp: Any) -> dict[str, Any]:
    """A short JSON object; anything longer than 1 MiB is not an answer of a worker."""
    data = resp.read((1 << 20) + 1)
    obj = json.loads(data) if len(data) <= 1 << 20 else None
    if not isinstance(obj, dict):
        raise RuntimeError("the worker's answer is not understood")
    return obj


def stream_lines(resp: Any, cancelled: Callable[[], bool]) -> Iterator[bytes]:
    """The lines of a running job's answer, until it ends or the job is cancelled. Lines over MAX_LINE are left out, and
    bytes that never become a line end in an error, so a broken worker cannot hold the job or fill the memory."""
    buf, skip, last = b"", False, time.monotonic()
    while not cancelled() and (chunk := resp.read1(MAX_LINE)):
        *lines, buf = (buf + chunk).split(b"\n")
        if lines:
            last = time.monotonic()
            yield from (ln for ln in lines[skip:] if len(ln) <= MAX_LINE)
            skip = False
        elif time.monotonic() - last > IDLE_S:
            raise RuntimeError(f"the worker sent nothing readable for {IDLE_S} s")
        if len(buf) > MAX_LINE:
            buf, skip = b"", True
    if buf and not skip:
        yield buf


class _Upload:
    """A file being sent, that stops when the job is cancelled."""

    def __init__(self, fh: Any, cancelled: Callable[[], bool]) -> None:
        self.fh, self.cancelled = fh, cancelled

    def read(self, n: int = -1) -> bytes:
        if self.cancelled():
            raise RuntimeError("cancelled")
        return self.fh.read(n)


def fetch_info(url: str, token: str, timeout: float = 6) -> dict[str, Any]:
    with _req(f"{url}/api/info", token, timeout=timeout) as resp:
        return _small_json(resp)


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
        "studio_holostudio3d_ref": os.environ.get("HOLOSTUDIO3D_REF", ""),
    }


@router.post("/api/render-worker/config")
async def post_config(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    srv = _srv()
    cur = srv._load_settings(to_change=True)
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
    srv._write_json_atomic(srv.SETTINGS_FILE, cur)
    srv._auto_backup_data()
    return await get_config()

# ───────────────────────── setup snippets (UI only) ─────────────────────────

DEFAULT_WORKER_IMAGE = "ghcr.io/tymec/holoburn-worker"
WORKER_PORT = 8766
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
# Shown when no token is saved. Shorter than the worker's 16-character minimum, so a pasted
# snippet fails to start instead of running a worker with a known token; no shell metacharacters.
TOKEN_PLACEHOLDER = "PASTE_TOKEN"


def _worker_image(version: str) -> str:
    repo = os.environ.get("HOLOBURN_WORKER_IMAGE") or DEFAULT_WORKER_IMAGE
    tag = os.environ.get("HOLOBURN_WORKER_TAG") or ".".join(version.split(".")[:2])
    return f"{repo}:{tag}"


def build_setup(image: str, token: str, port: int, name: str) -> dict[str, Any]:
    tok = token or TOKEN_PLACEHOLDER
    q = shlex.quote
    docker_run = (
        f"docker run -d --name holoburn-worker --restart unless-stopped -p {int(port)}:{WORKER_PORT} "
        f"-e {q('HOLOBURN_WORKER_TOKEN=' + tok)} -e {q('HOLOBURN_WORKER_NAME=' + name)} {q(image)}"
    )
    def y(v: str) -> str:
        # JSON strings are valid YAML double-quoted scalars (quotes, backslashes, controls escaped);
        # "$$" keeps Compose from interpolating a "$" in the value.
        return json.dumps(v).replace("$", "$$")

    compose = (
        "services:\n"
        "  holoburn-worker:\n"
        f"    image: {y(image)}\n"
        "    container_name: holoburn-worker\n"
        "    restart: unless-stopped\n"
        "    ports:\n"
        f'      - "{int(port)}:{WORKER_PORT}"\n'
        "    environment:\n"
        f"      HOLOBURN_WORKER_TOKEN: {y(tok)}\n"
        f"      HOLOBURN_WORKER_NAME: {y(name)}\n"
        "      # Optional upload caps (MB):\n"
        '      # HOLOBURN_WORKER_MAX_FILE_MB: "2048"\n'
        '      # HOLOBURN_WORKER_MAX_TOTAL_MB: "4096"\n'
    )
    notes = [
        "Run it on a trusted LAN or VPN only (plain HTTP).",
        "x86-64 only: on Apple Silicon or ARM it runs slowly under emulation.",
        f"Update: `docker pull {image}` and recreate (`docker compose pull && docker compose up -d`).",
        "To update by itself on Linux, add the updater: see the Render Worker page in the docs.",
        f"Then set the worker URL to `http://<this PC's IP>:{port}` and press Test Connection.",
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


# ───────────────────────── discovery (UI only, M4.6) ─────────────────────────
# HoloBurn probes a /24 when the user asks. The token is never sent: a paired worker proves
# it knows the token by answering an HMAC challenge. Results are never auto-trusted.

DISCOVER_PORT = 8766
DISCOVER_CONCURRENCY = 64
DISCOVER_DEADLINE_S = 10.0
_DISCOVER_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))
_discover_lock = asyncio.Lock()


def _is_private(ip: Any) -> bool:
    return any(ip in n for n in _DISCOVER_NETS)


def _pick_subnet(requested: Any, saved_url: str, request_host: str) -> ipaddress.IPv4Network:
    """Validated subnet: an explicit one, else the /24 of the saved URL's IPv4 literal, else of the browser."""
    if requested:
        try:
            net = ipaddress.ip_network(str(requested).strip(), strict=False)
        except ValueError:
            raise HTTPException(status_code=400, detail="Subnet must be IPv4 CIDR, for example 192.168.1.0/24")
        if net.version != 4 or not 24 <= net.prefixlen <= 32:
            raise HTTPException(status_code=400, detail="Subnet must be IPv4 with a prefix of /24 to /32")
        if not _is_private(net.network_address) or not _is_private(net.broadcast_address):
            raise HTTPException(status_code=400, detail="Only private LAN ranges can be scanned (10/8, 172.16/12, 192.168/16, 100.64/10)")
        return net
    for host in ((urlparse(saved_url).hostname if saved_url else None), request_host):
        try:
            ip = ipaddress.ip_address(host or "")
        except ValueError:
            continue
        if ip.version == 4 and _is_private(ip) and not ip.is_loopback:
            return ipaddress.ip_network(f"{ip}/24", strict=False)
    raise HTTPException(status_code=400, detail="Enter your LAN subnet, for example 192.168.1.0/24")


def _browser_host(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return xff or request.headers.get("x-real-ip", "").strip() or (request.client.host if request.client else "")


async def _http(host: str, port: int, method: str, path: str, body: bytes = b"") -> Optional[tuple[int, dict, bytes]]:
    """One tiny HTTP/1.0 exchange. Returns (status, lower-cased headers, body) or None."""
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 0.5)
    except Exception:
        return None
    try:
        head = f"{method} {path} HTTP/1.0\r\nHost: {host}:{port}\r\n"
        if body:
            head += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        w.write(head.encode() + b"\r\n" + body)
        await w.drain()
        raw = await asyncio.wait_for(r.read(4096), 1.5)
        # HTTP/1.0 closes the connection: keep reading to the cap for bodies split across segments
        while len(raw) < 4096:
            more = await asyncio.wait_for(r.read(4096 - len(raw)), 1.5)
            if not more:
                break
            raw += more
    except Exception:
        return None
    finally:
        w.close()
    head_b, _, payload = raw.partition(b"\r\n\r\n")
    lines = head_b.decode("latin-1").split("\r\n")
    try:
        status = int(lines[0].split()[1])
    except (IndexError, ValueError):
        return None
    hdrs = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    return status, hdrs, payload


async def _probe(host: str, port: int, token: str, sem: asyncio.Semaphore) -> Optional[dict[str, Any]]:
    async with sem:
        res = await _http(host, port, "GET", "/api/hello")
        if res is None:
            return None
        status, hdrs, payload = res
        found: dict[str, Any] = {"url": f"http://{host}:{port}", "name": "", "version": "", "legacy": False, "paired": None}
        if status == 200:
            try:
                d = json.loads(payload)
            except ValueError:
                return None
            if not isinstance(d, dict) or d.get("service") != "holoburn-worker":
                return None
            found["name"] = str(d.get("name") or "")[:80]
            found["version"] = str(d.get("version") or "")[:20]
        elif status == 401 and hdrs.get("server", "").startswith("HoloBurnWorker/1.0"):
            found["legacy"] = True
        else:
            return None
        if token and not found["legacy"]:
            nonce = secrets.token_hex(32)
            pr = await _http(host, port, "POST", "/api/pair", json.dumps({"nonce": nonce}).encode())
            proof = ""
            if pr and pr[0] == 200:
                try:
                    proof = str(json.loads(pr[2]).get("proof") or "")
                except (ValueError, AttributeError):
                    pass
            expected = hmac.new(token.encode(), f"holoburn-worker-pair:v1:{nonce}".encode(), hashlib.sha256).hexdigest()
            found["paired"] = hmac.compare_digest(proof.encode("utf-8", "replace"), expected.encode())
        return found


@router.post("/api/render-worker/discover")
async def discover(request: Request, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    srv = _srv()
    cur = srv._load_settings()
    saved = str(cur.get("render_worker_url") or "")
    net = _pick_subnet((payload or {}).get("subnet"), saved, _browser_host(request))
    ports = [DISCOVER_PORT]
    try:
        sp = urlparse(saved).port if saved else None
    except ValueError:
        sp = None
    if sp and sp not in ports:
        ports.append(sp)
    token = str(cur.get("render_worker_token") or "")
    if _discover_lock.locked():
        raise HTTPException(status_code=409, detail="A scan is already running")
    async with _discover_lock:
        hosts = [str(h) for h in (net if net.prefixlen == 32 else net.hosts())]
        sem = asyncio.Semaphore(DISCOVER_CONCURRENCY)
        t0 = time.time()
        tasks = [asyncio.ensure_future(_probe(h, p, token, sem)) for h in hosts for p in ports]
        done, pending = await asyncio.wait(tasks, timeout=DISCOVER_DEADLINE_S)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        workers = [r for t in done if not t.cancelled() and t.exception() is None and (r := t.result())]
    cur_url = _norm_url(saved) if saved else ""
    for w in workers:
        w["current"] = bool(cur_url) and w["url"] == cur_url
    key = lambda w: (0 if w["paired"] else 1, tuple(int(x) for x in urlparse(w["url"]).hostname.split(".")), urlparse(w["url"]).port)  # noqa: E731
    workers.sort(key=key)
    ctx = getattr(srv.app.state, "assistants", None)
    if ctx is not None:
        ctx.activity.append(source="ui", tool="render_worker.discover", result="ok", args={"subnet": str(net), "found": len(workers)})
    return {"subnet": str(net), "ports": ports, "scanned": len(hosts) * len(ports), "took_ms": int((time.time() - t0) * 1000),
            "partial": bool(pending), "workers": workers}


@router.post("/api/render-worker/test")
async def test_connection(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    import render_offload  # lazy: it imports this module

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
        "holostudio3d_ref": str(info.get("holostudio3d_ref") or ""),
        "out_of_date": worker_build.out_of_date(info),
        "ops": render_offload.op_states(info),
        "latency_ms": int((time.time() - t0) * 1000),
    }


def generate_token() -> str:
    return secrets.token_hex(24)


# ───────────────────────── offload ─────────────────────────


def _plan(cmd: list[str], out_cap: int, roots: tuple[Path, ...] = ()) -> tuple[list[str], list[tuple[Path, str]], str]:
    """Translate a local argv into a worker argv. Returns (argv, [(local_file, upload_name)], out_name). Only the value of a
    flag that takes a file (FILE_FLAGS) is sent as one, and with `roots` only a file inside one of those folders.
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
        flag, prev = prev, tok
        parts = tok.split(",") if flag == "--frames" else [tok]
        if flag in FILE_FLAGS and tok.startswith("/") and all(p and Path(p).is_file() for p in parts):
            mapped = []
            for p in parts:
                if roots and not any(Path(p).resolve().is_relative_to(r.resolve()) for r in roots):
                    raise ValueError("an input file is not in HoloBurn's own folders")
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
    cancelled: Callable[[], bool], job_id_box: list, roots: tuple[Path, ...] = (),
) -> int:
    """Blocking implementation (runs in a thread). Returns the CLI exit code, raises on transport/protocol failure."""
    out_iso = Path(next(t for p, t in zip(job.cmd, job.cmd[1:]) if p in OUT_FLAGS))
    argv, uploads, out_name = _plan(job.cmd, 0, roots)
    max_file = int(info.get("max_file_bytes") or 0)
    max_total = int(info.get("max_total_bytes") or 0)
    sizes = [p.stat().st_size for p, _ in uploads]
    if max_file and any(s > max_file for s in sizes):
        raise RuntimeError("an input file exceeds the worker upload limit")
    if max_total and sum(sizes) > max_total:
        raise RuntimeError("inputs exceed the worker total upload limit")

    with _req(f"{url}/api/jobs", token, "POST", data=b"{}", headers={"Content-Type": "application/json"}) as r:
        jid = str(_small_json(r)["job_id"])
    job_id_box.append(jid)

    # Custom preset JSON (built-in presets live inside the CLI).
    preset = ""
    preset_file: Optional[Path] = None
    if "--preset" in job.cmd:
        preset = job.cmd[job.cmd.index("--preset") + 1]
    stem = preset.split(":")[1] if preset.startswith("file:") and preset.count(":") >= 2 else preset  # file:<stem>:<id>
    if stem and re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$", stem):
        pf = presets_dir / f"{stem}.json"
        if pf.is_file():
            preset_file = pf
    queue = [(p, n, "in") for p, n in uploads]
    if preset_file:
        queue.append((preset_file, preset_file.name, "preset"))
    total = sum(p.stat().st_size for p, _, _ in queue)
    emit(f"Uploading {len(queue)} file(s), {total / 1e6:.1f} MB")
    t0 = time.time()
    for path, nm, kind in queue:
        if cancelled():
            return -1
        with path.open("rb") as fh:
            _req(f"{url}/api/jobs/{jid}/files/{kind}/{nm}", token, "PUT", data=_Upload(fh, cancelled),
                 headers={"Content-Length": str(path.stat().st_size), "Content-Type": "application/octet-stream"},
                 timeout=120).read()
    if cancelled():
        return -1
    emit(f"Upload done in {time.time() - t0:.1f}s; rendering")

    body = json.dumps({"argv": argv}).encode()
    done: Optional[dict] = None
    with _req(f"{url}/api/jobs/{jid}/run", token, "POST", data=body,
              headers={"Content-Type": "application/json"}, timeout=120) as resp:
        for raw in stream_lines(resp, cancelled):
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
    if raw_size <= 0 or raw_size % 2048:
        raise RuntimeError(f"the worker made no whole disc image ({raw_size} bytes)")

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
                written += len(chunk)
                if written > raw_size:
                    raise RuntimeError(f"the worker sent more than the {raw_size} bytes it announced")
                fout.write(chunk)
                if written / raw_size >= nxt:
                    emit(f"Downloading ISO {int(100 * written / raw_size)}%")
                    nxt += 0.25
        if written != raw_size:
            raise RuntimeError(f"ISO size mismatch ({written} of {raw_size} bytes)")
        out_iso.parent.mkdir(parents=True, exist_ok=True)
        part.replace(out_iso)
    finally:
        part.unlink(missing_ok=True)
    emit(f"ISO received in {time.time() - t1:.1f}s ({written / 1e6:.0f} MB)")
    if cancelled():
        return -1
    try:
        _fetch_companions(url, token, jid, done.get("files"), out_name, out_iso, uploads)
    except Exception as exc:  # the ISO itself is fine
        emit(f"[warning] the key and previews did not arrive ({_err_text(exc)})")
    return 0


MAX_COMPANION_BYTES = 32 * 1024 * 1024  # per file; the CLI's previews are well below 1 MB


def _fetch_companions(url: str, token: str, jid: str, files: Any, out_name: str, out_iso: Path,
                      uploads: list[tuple[Path, str]]) -> None:
    """Get the key and preview pictures written next to the ISO, named as a local build names them.
    Workers before 1.4 do not list any."""
    from PIL import Image

    rx = re.compile(re.escape(Path(out_name).stem) + r"(-[A-Za-z0-9-]{1,40}\.(?:txt|png))")
    for f in (files if isinstance(files, list) else [])[:8]:
        m = rx.fullmatch(str(f.get("name"))) if isinstance(f, dict) else None
        if not m:
            continue
        size = int(f.get("size") or 0)
        if not 0 < size <= MAX_COMPANION_BYTES:
            raise RuntimeError(f"unexpected size for {m[0]}")
        with _req(f"{url}/api/jobs/{jid}/files/out/{m[0]}", token, timeout=60) as resp:
            data = resp.read(size + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != f.get("sha256"):
            raise RuntimeError(f"{m[0]} arrived damaged")
        if m[0].endswith(".png"):
            with Image.open(io.BytesIO(data)) as im:
                if im.format != "PNG":
                    raise RuntimeError(f"{m[0]} is not a PNG")
        else:  # the key lists the pictures by their upload names
            text = data.decode("utf-8", errors="replace")
            for path, name in uploads:
                text = text.replace(name, path.name.ljust(len(name)))
            data = text.encode()
        (out_iso.parent / (out_iso.stem + m[1])).write_bytes(data)


def worker_target(settings: dict[str, Any]) -> Optional[tuple[str, str]]:
    """(url, token) of the worker, or None when it is off or not set up."""
    url = str(settings.get("render_worker_url") or "").rstrip("/")
    token = str(settings.get("render_worker_token") or "")
    return (url, token) if settings.get("render_worker_enabled") and url and token else None


async def try_offload(job: Any, settings: dict[str, Any], presets_dir: Path, roots: tuple[Path, ...] = ()) -> Optional[int]:
    """Run a generator job on the render worker; its input files must be inside `roots`, when given. Returns the exit code on success (0) or -1 when the
    job was cancelled; returns None to tell the caller to run the CLI locally."""
    target = worker_target(settings)
    if target is None or not job.cmd or job.cmd[0] not in ALLOWED:
        return None
    if job.cmd[:2] == ["disc-image-studio", "cd-generate"]:
        job.emit("[render worker] CD images are always built on the server")
        return None
    try:
        _plan(job.cmd, 0, roots)
    except ValueError as exc:
        job.emit(f"[render worker] not used: {exc}; generating locally")
        return None

    def _unusable(info: dict) -> str:
        # The CLI ignores flags it does not know, so an older build would write the copies unmirrored.
        # An empty build id (run without the image) is not judged elsewhere, but these flags need a known one.
        why = "version unknown" if info.get("build") == "" else "out of date" if worker_build.out_of_date(info) else ""
        if "--mirror-copies" in job.cmd and why:
            return f"cannot mirror copies ({why})"
        if "--full-disc" in job.cmd and why:
            return f"cannot make a full-disc picture ({why})"
        return ""

    return await run_session(job, target, lambda *a: _run_remote(job, *a[:3], presets_dir, *a[3:], roots), _unusable)


async def run_session(job: Any, target: tuple[str, str], work: Callable[..., int],
                      unusable: Callable[[dict], str] = lambda info: "") -> Optional[int]:
    """Run `work(url, token, info, emit, cancelled, job_id_box)` in a thread, with cancel and clean-up on
    the worker. Returns its result, or None (with the reason in the job console) to run locally.
    `unusable(info)` may name a reason not to use this worker."""
    url, token = target
    loop = asyncio.get_running_loop()

    def emit(msg: str) -> None:
        loop.call_soon_threadsafe(job.emit, msg)

    try:
        info = await asyncio.to_thread(fetch_info, url, token)
    except Exception as exc:
        job.emit(f"[render worker] offline ({_err_text(exc)}); generating locally")
        return None
    if worker_build.out_of_date(info):
        job.emit(f"[render worker] Worker is out of date: {info.get('name')} does not match this HoloBurn build")
    if info.get("busy"):
        job.emit(f"[render worker] {info.get('name')} is busy; generating locally")
        return None
    reason = unusable(info)
    if reason:
        job.emit(f"[render worker] {info.get('name')} {reason}; generating locally")
        return None

    name = info.get("name") or url
    job.emit(f"Rendering on {name} ({info.get('threads')} threads)")
    jid_box: list[str] = []
    cancelled = lambda: job.status == "cancelled"  # noqa: E731
    task = asyncio.create_task(asyncio.to_thread(work, url, token, info, emit, cancelled, jid_box))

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
        if cancelled():
            rc = -1
        else:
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
