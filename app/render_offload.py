"""Server side of the named render operations (render_ops.py): frame renders and depth maps.

Each one runs on the PC render worker when it is set up, reachable, idle and built from the same
rendering code, and on this server otherwise or when the worker fails part way.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image

import parallax
import render_ops
import render_worker as rw
from shaders import BUILTIN_BY_ID, get_shader

MAX_OUTPUT_BYTES = 64 * 1024 * 1024  # per file; a 2048 px RGB PNG is at most about 12 MB
IDLE_TIMEOUT_S = 60  # the worker sends a keep-alive line every few seconds


class Cancelled(Exception):
    pass


# ───────────────────────── negotiation ─────────────────────────


def op_state(info: dict[str, Any], op: str) -> str:
    """"ok", "missing" (the worker cannot run it) or "different" (built from other rendering code)."""
    ops = info.get("ops")
    theirs = ops.get(op) if isinstance(ops, dict) else None
    if not theirs:
        return "missing"
    return "ok" if theirs == render_ops.fingerprint(op) else "different"


def op_states(info: dict[str, Any]) -> dict[str, str]:
    return {op: op_state(info, op) for op in render_ops.OPS}


def _unusable(op: str) -> Callable[[dict[str, Any]], str]:
    what = "estimate depth" if op == "depth-map" else "render views"
    return lambda info: {
        "ok": "",
        "missing": f"cannot {what} (update the worker image)",
        "different": f"has different rendering code (use the same version as HoloBurn to {what} on it)",
    }[op_state(info, op)]


# ───────────────────────── inputs ─────────────────────────


def _has_external_files(model: Path) -> bool:
    """True when the model may load other files (buffers, materials, textures) from its folder."""
    ext = model.suffix.lower()
    if ext == ".gltf":
        return True
    with model.open("rb") as fh:
        if ext == ".glb":
            head = fh.read(20)
            return b'"uri"' in fh.read(min(int.from_bytes(head[12:16], "little"), 64 << 20))
        if ext == ".ply":
            return b"texturefile" in fh.read(64 << 10).lower()
        if ext == ".obj":
            return any(line.lstrip().startswith(b"mtllib") for line in fh)
    return False


def bundle(files: dict[str, Optional[Path]]) -> list[tuple[Path, dict[str, Any]]]:
    """Local files to send, each with its entry for the worker request. Raises ValueError."""
    out: list[tuple[Path, dict[str, Any]]] = []

    def add(src: Path, role: str, rel: str, main: bool) -> None:
        out.append((src, {"upload": f"f{len(out):03d}", "role": role, "path": render_ops.safe_relpath(rel), "main": main}))

    for role, path in files.items():
        if path is None or (role != "model" and not path.is_file()):  # a missing texture is skipped locally too
            continue
        add(path, role, path.name, True)
        if role == "model" and _has_external_files(path):
            # The loader only looks below the model's own folder, so this is everything it can reach.
            for p in sorted(path.parent.rglob("*")):
                if p != path and p.is_file() and not p.is_symlink():
                    if len(out) >= render_ops.MAX_FILES:
                        raise ValueError("too many files next to the model")
                    add(p, role, p.relative_to(path.parent).as_posix(), False)
    return out


def _request(op: str, params: dict[str, Any], sources: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    body: dict[str, Any] = {"op": op, "params": params, "files": [e for _, e in sources]}
    shader = params.get("shader_mode")
    if shader and shader not in BUILTIN_BY_ID:
        preset = get_shader(shader)
        if preset["id"] == shader:
            body["shader"] = preset["params"]
    return render_ops.check_request(body)


# ───────────────────────── transfer ─────────────────────────


def _fetch_output(url: str, token: str, jid: str, item: dict[str, Any], dest: Path, cancelled: Callable[[], bool]) -> None:
    """Stream one result file to disk and check its size, hash and format."""
    size = int(item.get("size") or 0)
    if not 0 < size <= MAX_OUTPUT_BYTES:
        raise RuntimeError(f"unexpected size for {dest.name}")
    h, got = hashlib.sha256(), 0
    with rw._req(f"{url}/api/jobs/{jid}/files/out/{dest.name}", token, timeout=IDLE_TIMEOUT_S) as resp, dest.open("wb") as fh:
        while chunk := resp.read(1 << 20):
            got += len(chunk)
            if got > size:
                break
            if cancelled():
                raise Cancelled()
            h.update(chunk)
            fh.write(chunk)
    if got != size or h.hexdigest() != item.get("sha256"):
        raise RuntimeError(f"{dest.name} arrived damaged")
    with Image.open(dest) as im:
        if im.format != "PNG":
            raise RuntimeError(f"{dest.name} is not a PNG")


def run_remote(op: str, params: dict[str, Any], files: dict[str, Optional[Path]], out_dir: Path,
               url: str, token: str, info: dict[str, Any], emit: Callable[[str], None],
               cancelled: Callable[[], bool], jid_box: list) -> int:
    """Run an operation on the worker and put its files in out_dir. Returns 0, or -1 when cancelled;
    raises on any failure, leaving out_dir untouched. The caller deletes the job on the worker."""
    sources = bundle(files)
    body = _request(op, params, sources)
    names = render_ops.output_names(op, body["params"])
    sizes = [p.stat().st_size for p, _ in sources]
    if max(sizes) > (int(info.get("max_file_bytes") or 0) or max(sizes)) or sum(sizes) > (int(info.get("max_total_bytes") or 0) or sum(sizes)):
        raise RuntimeError("the inputs exceed the worker upload limit")

    json_hdr = {"Content-Type": "application/json"}
    with rw._req(f"{url}/api/jobs", token, "POST", data=b"{}", headers=json_hdr) as r:
        jid = str(json.loads(r.read())["job_id"])
    jid_box.append(jid)
    emit(f"Uploading {len(sources)} file(s), {sum(sizes) / 1e6:.1f} MB")
    for (path, entry), size in zip(sources, sizes):
        if cancelled():
            return -1
        with path.open("rb") as fh:
            rw._req(f"{url}/api/jobs/{jid}/files/in/{entry['upload']}", token, "PUT", data=rw._Upload(fh, cancelled),
                    headers={"Content-Length": str(size), "Content-Type": "application/octet-stream"}, timeout=120).read()

    if cancelled():
        return -1
    done: Optional[dict[str, Any]] = None
    last = ""
    with rw._req(f"{url}/api/jobs/{jid}/op", token, "POST", data=json.dumps(body).encode(), headers=json_hdr,
                 timeout=IDLE_TIMEOUT_S) as resp:
        for raw in rw.stream_lines(resp, cancelled):
            if cancelled():
                return -1
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("t") == "log":
                last = str(msg.get("line", ""))
                emit(last)
            elif msg.get("t") == "done":
                done = msg
    if cancelled():
        return -1
    if not done:
        raise RuntimeError("worker connection dropped before the render finished")
    if int(done.get("rc", 1)) != 0:
        raise RuntimeError(last.removeprefix("error: ") if last.startswith("error: ") else f"worker renderer exited with code {done.get('rc')}")
    items = {str(f.get("name")): f for f in done.get("files") or [] if isinstance(f, dict)}

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{out_dir.name}-", dir=out_dir.parent))
    try:
        for name in names:
            if name not in items:
                raise RuntimeError(f"the worker did not return {name}")
            _fetch_output(url, token, jid, items[name], tmp / name, cancelled)
        if cancelled():
            return -1
        out_dir.mkdir(parents=True, exist_ok=True)
        for name in names:
            (tmp / name).replace(out_dir / name)
    except Cancelled:
        return -1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


# ───────────────────────── frame renders (a step of a job) ─────────────────────────


@dataclass
class FrameRender:
    """Views to render before a job's ISO build. `paths` are the files it will produce. With `turned_dir` (vertical
    parallax) the views are then also written turned for the disc, as `turned_paths`; view 1 is first in both."""

    op: str
    files: dict[str, Optional[Path]]
    params: dict[str, Any]
    out_dir: Path
    work_dir: Path
    turned_dir: Optional[Path] = None

    @property
    def paths(self) -> list[Path]:
        return [self.out_dir / n for n in render_ops.output_names(self.op, self.params)]

    @property
    def turned_paths(self) -> list[Path]:
        return parallax.turned_paths(len(self.paths), self.turned_dir, "view") if self.turned_dir else []

    def discard(self) -> None:
        for d in (self.out_dir, self.turned_dir):
            if d is not None:
                shutil.rmtree(d, ignore_errors=True)


async def run_frames(job: Any, req: FrameRender, settings: dict[str, Any], lock: Any) -> int:
    """Render the views on the worker or here. Returns 0, or -1 when the job was cancelled."""
    cancelled = lambda: job.status == "cancelled"  # noqa: E731
    rc: Optional[int] = None
    target = rw.worker_target(settings)
    if target is not None:
        rc = await rw.run_session(
            job, target, lambda *a: run_remote(req.op, req.params, req.files, req.out_dir, *a), _unusable(req.op))
    if rc is None:
        loop = asyncio.get_running_loop()

        def on_view(done: int, total: int) -> None:
            if cancelled():
                raise Cancelled()
            loop.call_soon_threadsafe(job.emit, f"Rendered view {done} of {total}")

        def local() -> None:
            with lock:
                if cancelled():
                    raise Cancelled()
                render_ops.run_op(req.op, req.files, req.params, req.out_dir, req.work_dir, on_view)

        job.emit(f"Rendering {len(req.paths)} views on this server")
        try:
            await asyncio.to_thread(local)
            rc = 0
        except Cancelled:
            rc = -1
        except Exception as exc:
            req.discard()
            raise RuntimeError(f"Rendering the views failed: {exc}") from exc
    if rc == 0 and req.turned_dir is not None and not cancelled():
        try:
            await asyncio.to_thread(parallax.turn_all, req.paths, req.turned_dir, "view")
        except Exception as exc:
            req.discard()
            raise RuntimeError(f"Could not turn the views for vertical parallax: {exc}") from exc
    if rc != 0 or cancelled():
        req.discard()
        return -1
    return 0


# ───────────────────────── depth maps (inside a request, no job) ─────────────────────────


class DepthOffload:
    """`offload` hook for depth_ai.estimate_depth_map. `worker` names the worker that did the work."""

    def __init__(self, settings: dict[str, Any]) -> None:
        self.target = rw.worker_target(settings)
        self.worker = ""

    def __call__(self, img: Image.Image) -> Any:
        if self.target is None:
            return None
        import numpy as np

        url, token = self.target
        jid_box: list[str] = []
        log = lambda line: print(f"[render worker] {line}", flush=True)  # noqa: E731
        try:
            info = rw.fetch_info(url, token)
            reason = "is busy" if info.get("busy") else _unusable("depth-map")(info)
            if reason:
                log(f"{info.get('name')} {reason}; estimating depth on this server")
                return None
            with tempfile.TemporaryDirectory(prefix="holoburn-depth-") as td:
                src = Path(td) / "image.png"
                img.save(src, "PNG", compress_level=1)
                run_remote("depth-map", {}, {"image": src}, Path(td) / "out", url, token, info, log, lambda: False, jid_box)
                with Image.open(Path(td) / "out" / "depth.png") as im:
                    if im.size != img.size:
                        raise RuntimeError("depth map has the wrong size")
                    raw = np.asarray(im.convert("L"), dtype=np.float32) / 255.0
            self.worker = str(info.get("name") or url)
            return raw
        except Exception as exc:
            log(f"depth failed ({rw._err_text(exc)}); estimating depth on this server")
            return None
        finally:
            if jid_box:
                try:
                    rw._req(f"{url}/api/jobs/{jid_box[0]}", token, "DELETE", timeout=10).read()
                except Exception:
                    pass
