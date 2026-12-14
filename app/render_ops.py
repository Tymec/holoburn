"""Named render operations, shared by the HoloBurn server and the PC render worker.

The server runs an operation in-process (`run_op`). The worker runs the same file as a child
process (`render_ops.py <job dir>`), so there is one copy of the rendering code. Both sides compare
`fingerprint(op)`, a hash of the source files behind an operation: a worker built from different
rendering code is never used for it, so the pictures do not depend on where they were rendered.

Importing this module needs only the standard library; the heavy imports happen inside the operations.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Optional

HERE = Path(__file__).resolve().parent
OnView = Optional[Callable[[int, int], None]]

# ───────────────────────── parameter checks ─────────────────────────

_REQUIRED = object()


@dataclass(frozen=True)
class Param:
    check: Callable[[Any], Any]  # returns the value, or raises ValueError
    default: Any = _REQUIRED


def _int(lo: int, hi: int) -> Callable[[Any], int]:
    def check(v: Any) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError(f"must be a whole number from {lo} to {hi}")
        return v

    return check


def _num(lo: float, hi: float) -> Callable[[Any], float]:
    def check(v: Any) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
            raise ValueError(f"must be a number from {lo:g} to {hi:g}")
        return v

    return check


def _bool(v: Any) -> bool:
    if not isinstance(v, bool):
        raise ValueError("must be true or false")
    return v


def _opt(inner: Callable[[Any], Any]) -> Callable[[Any], Any]:
    return lambda v: None if v is None else inner(v)


def _choice(*values: str) -> Callable[[Any], str]:
    def check(v: Any) -> str:
        if not isinstance(v, str) or v not in values:
            raise ValueError("must be one of " + ", ".join(values))
        return v

    return check


def _match(pattern: str) -> Callable[[Any], str]:
    rx = re.compile(pattern)

    def check(v: Any) -> str:
        if not isinstance(v, str) or not rx.fullmatch(v):
            raise ValueError("has an unexpected format")
        return v

    return check


def _names(max_items: int, max_len: int) -> Callable[[Any], list[str]]:
    def check(v: Any) -> list[str]:
        if not isinstance(v, list) or len(v) > max_items or not all(isinstance(x, str) and len(x) <= max_len for x in v):
            raise ValueError(f"must be a list of at most {max_items} short names")
        return v

    return check


def _crop_box(v: Any) -> dict[str, float]:
    keys = {f"{axis}_{end}" for axis in "xyz" for end in ("min", "max")}
    if not isinstance(v, dict) or set(v) != keys:
        raise ValueError("must have x, y and z minimum and maximum")
    return {k: _num(0, 1)(v[k]) for k in sorted(v)}


# Passed by name to render_textured_views() and render_splat_views().
# A new argument of both functions needs one line here.
VIEW_PARAMS: dict[str, Param] = {
    "views": Param(_int(1, 64)),
    "turn": Param(_num(-360, 360)),
    "yaw": Param(_num(-3600, 3600)),
    "pitch": Param(_num(-3600, 3600)),
    "zoom": Param(_num(0, 100)),
    "size": Param(_int(64, 2048), 720),
    "shader_mode": Param(_match(r"[a-z0-9_-]{1,64}"), "standard"),
    "axis": Param(_choice("yaw", "pitch"), "yaw"),
    "focus_front": Param(_bool, False),
}

# Passed by name to load_mesh_with_texture() and load_gaussian_splat().
ORIENT_PARAMS: dict[str, Param] = {
    "front_yaw": Param(_num(-360, 360), 0.0),
    "front_pitch": Param(_num(-360, 360), 0.0),
    "front_roll": Param(_num(-360, 360), 0.0),
    "crop_box": Param(_opt(_crop_box), None),
}
MESH_LOAD_PARAMS: dict[str, Param] = {
    **ORIENT_PARAMS,
    "pose_index": Param(_int(0, 100_000), 0),
    "pose_time": Param(_opt(_num(0, 1)), None),
    "hidden_parts": Param(_names(5000, 400), []),
}


# ───────────────────────── operations ─────────────────────────


def _pick(params: dict[str, Any], table: dict[str, Param]) -> dict[str, Any]:
    return {k: params[k] for k in table}


def _run_mesh_views(files: dict[str, Path], params: dict[str, Any], out_dir: Path, work_dir: Path, on_view: OnView) -> list[Path]:
    from mesh_render import load_mesh_with_texture, release_memory, render_textured_views

    load = _pick(params, MESH_LOAD_PARAMS)
    load["hidden_parts"] = set(load["hidden_parts"]) or None
    mesh = None
    try:
        mesh = load_mesh_with_texture(
            files["model"],
            texture_path=files.get("texture"),
            auto_texture_path=files.get("auto_texture"),
            work_dir=work_dir,
            **load,
        )
        return render_textured_views(mesh, out_dir=out_dir, on_view=on_view, **_pick(params, VIEW_PARAMS))
    finally:
        del mesh
        release_memory("render_ops.mesh_views")


def _run_splat_views(files: dict[str, Path], params: dict[str, Any], out_dir: Path, work_dir: Path, on_view: OnView) -> list[Path]:
    from splat_render import load_gaussian_splat, release_memory, render_splat_views

    cloud = None
    try:
        cloud = load_gaussian_splat(files["model"], **_pick(params, ORIENT_PARAMS))
        return render_splat_views(cloud, out_dir=out_dir, on_view=on_view, **_pick(params, VIEW_PARAMS))
    finally:
        del cloud
        release_memory("render_ops.splat_views")


def _run_depth_map(files: dict[str, Path], params: dict[str, Any], out_dir: Path, work_dir: Path, on_view: OnView) -> list[Path]:
    """Raw Depth Anything V2 map. `HOLOBURN_MODEL_CACHE` is where the model is kept between jobs."""
    import numpy as np
    from PIL import Image

    from depth_ai import _infer_local_onnx

    with Image.open(files["image"]) as im:
        raw = _infer_local_onnx(im.convert("RGB"), Path(os.environ.get("HOLOBURN_MODEL_CACHE") or work_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "depth.png"
    Image.fromarray(np.round(np.clip(raw, 0.0, 1.0) * 255.0).astype(np.uint8), mode="L").save(out, "PNG")
    return [out]


@dataclass(frozen=True)
class Op:
    run: Callable[..., list[Path]]
    params: dict[str, Param]
    roles: dict[str, Optional[tuple[str, ...]]]  # input role -> allowed extensions (None: any)
    required: str  # the one role that must be present
    sources: tuple[str, ...]  # rendering code the result depends on
    modules: tuple[str, ...]  # imported by the worker's self-check
    outputs: Callable[[dict[str, Any]], list[str]]


_MESH_EXTS = (".glb", ".gltf", ".fbx", ".obj", ".ply", ".stl", ".off", ".3mf")
_MESH_SRC = ("mesh_render.py", "gltf_pose.py", "shaders.py")

OPS: dict[str, Op] = {
    "mesh-views": Op(
        _run_mesh_views, {**VIEW_PARAMS, **MESH_LOAD_PARAMS}, {"model": _MESH_EXTS, "texture": None, "auto_texture": None},
        "model", _MESH_SRC, ("mesh_render", "trimesh", "scipy.spatial", "cv2"),
        lambda p: [f"frame_{i:02d}.png" for i in range(p["views"])],
    ),
    "splat-views": Op(
        _run_splat_views, {**VIEW_PARAMS, **ORIENT_PARAMS}, {"model": (".splat", ".ply")},
        "model", ("splat_render.py", *_MESH_SRC), ("splat_render",),
        lambda p: [f"splat_frame_{i:02d}.png" for i in range(p["views"])],
    ),
    "depth-map": Op(
        _run_depth_map, {}, {"image": (".png",)},
        "image", ("depth_ai.py",), ("depth_ai", "onnxruntime"),
        lambda p: ["depth.png"],
    ),
}


def source_files() -> list[str]:
    """Every file the worker needs to run the operations."""
    return sorted({"render_ops.py", "mesh_render.py", *(s for op in OPS.values() for s in op.sources)})


def fingerprint(op: str) -> str:
    h = hashlib.sha256()
    for name in ("render_ops.py", *OPS[op].sources):
        h.update(name.encode() + b"\0" + (HERE / name).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()[:16]


def check_params(op: str, raw: Any) -> dict[str, Any]:
    """Complete, checked parameters for an operation. Raises ValueError."""
    table = OPS[op].params
    if not isinstance(raw, dict):
        raise ValueError("params must be an object")
    unknown = set(raw) - set(table)
    if unknown:
        raise ValueError(f"unknown parameter: {sorted(map(str, unknown))[0][:60]}")
    out: dict[str, Any] = {}
    for name, p in table.items():
        if name not in raw:
            if p.default is _REQUIRED:
                raise ValueError(f"missing parameter: {name}")
            out[name] = p.default
            continue
        try:
            out[name] = p.check(raw[name])
        except ValueError as exc:
            raise ValueError(f"{name} {exc}")
    return out


def with_defaults(op: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Parameters for a local run: defaults filled in, values used as they are."""
    return {**{k: p.default for k, p in OPS[op].params.items() if p.default is not _REQUIRED}, **raw}


def output_names(op: str, params: dict[str, Any]) -> list[str]:
    return OPS[op].outputs(params)


def run_op(op: str, files: dict[str, Optional[Path]], params: dict[str, Any], out_dir: Path, work_dir: Path,
           on_view: OnView = None) -> list[Path]:
    """Run an operation in this process. `on_view(done, total)` is called after each view; it may raise to stop."""
    given = {k: v for k, v in files.items() if v is not None}
    return OPS[op].run(given, with_defaults(op, params), out_dir, work_dir, on_view)


# ───────────────────────── worker request ─────────────────────────

MAX_FILES = 400
_UPLOAD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")


def safe_relpath(raw: Any) -> str:
    """A relative POSIX path that stays below its folder. Raises ValueError."""
    if not isinstance(raw, str) or not raw or len(raw) > 500 or "\\" in raw or any(ord(c) < 32 for c in raw):
        raise ValueError("bad file path")
    parts = raw.split("/")
    if len(parts) > 12 or any(p in ("", ".", "..") or len(p.encode("utf-8", "replace")) > 255 for p in parts):
        raise ValueError("bad file path")
    return str(PurePosixPath(raw))


def check_request(raw: Any) -> dict[str, Any]:
    """Validate a worker request and return only the known fields. Raises ValueError.

    {"op": name, "params": {...}, "files": [{"upload", "role", "path", "main"}], "shader": {...} or absent}
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("op"), str) or raw["op"] not in OPS:
        raise ValueError("unknown operation")
    op = OPS[raw["op"]]
    params = check_params(raw["op"], raw.get("params"))
    entries = raw.get("files")
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_FILES:
        raise ValueError(f"files must list 1 to {MAX_FILES} files")
    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    mains: set[str] = set()
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("role"), str) or e["role"] not in op.roles:
            raise ValueError("unknown file role")
        if not isinstance(e.get("upload"), str) or not _UPLOAD_RE.fullmatch(e["upload"]):
            raise ValueError("bad upload name")
        role, path = e["role"], safe_relpath(e.get("path"))
        if f"{role}/{path}" in seen or e["upload"] in seen:
            raise ValueError("duplicate file")
        seen.update((f"{role}/{path}", e["upload"]))
        main = e.get("main") is True
        if main:
            exts = op.roles[role]
            if role in mains or (exts and PurePosixPath(path).suffix.lower() not in exts):
                raise ValueError(f"unexpected {role} file")
            mains.add(role)
        files.append({"upload": e["upload"], "role": role, "path": path, "main": main})
    if op.required not in mains:
        raise ValueError(f"missing {op.required} file")
    out: dict[str, Any] = {"op": raw["op"], "params": params, "files": files}
    if raw.get("shader") is not None:  # a custom shader preset, which only the server knows
        from shaders import clamp_shader_params

        if not isinstance(raw["shader"], dict):
            raise ValueError("shader must be an object")
        out["shader"] = clamp_shader_params(raw["shader"])
    return out


# ───────────────────────── worker child process ─────────────────────────
# Job folder: request.json (checked by the worker), bundle/<role>/<path>, scratch/, out/


def _probe() -> dict[str, str]:
    """Operations this installation can run, with their fingerprints."""
    import importlib

    ready: dict[str, str] = {}
    for name, op in OPS.items():
        try:
            for m in op.modules:
                importlib.import_module(m)
            ready[name] = fingerprint(name)
        except Exception as exc:
            print(f"[worker] {name} is not available: {exc}", file=sys.stderr, flush=True)
    return ready


def _child(job_dir: Path) -> int:
    log = sys.stdout  # becomes the HoloBurn job console; everything else printed goes to the worker's own log
    sys.stdout = sys.stderr

    def say(line: str) -> None:
        print(line, file=log, flush=True)

    try:
        req = check_request(json.loads((job_dir / "request.json").read_text(encoding="utf-8")))
        scratch = job_dir / "scratch"
        if "shader" in req:  # get_shader() reads custom presets from the data folder
            (scratch / "shaders.json").write_text(json.dumps([{"id": req["params"]["shader_mode"], "params": req["shader"]}]))
        os.environ["HOLOBURN_DATA_DIR"] = str(scratch)
        files = {f["role"]: job_dir / "bundle" / f["role"] / f["path"] for f in req["files"] if f["main"]}
        run_op(req["op"], files, req["params"], job_dir / "out", scratch,
               lambda done, total: say(f"Rendered view {done} of {total}"))
    except Exception as exc:
        say(f"error: {str(exc)[:500] or exc.__class__.__name__}")
        return 2
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        real_stdout, sys.stdout = sys.stdout, sys.stderr
        print(json.dumps(_probe()), file=real_stdout)
    else:
        sys.exit(_child(Path(sys.argv[1]).resolve()))
