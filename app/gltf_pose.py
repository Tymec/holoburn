"""Bake a GLB's pose into plain geometry before trimesh loads it.

trimesh ignores skins and animations, so rigged models load in
their bind pose (often a T-pose, sometimes with parts flung far from the body).
Viewers like Sketchfab show the skinned pose, and the first animation frame
when there is one. This rewrites the GLB so each skinned primitive carries its
posed positions and is no longer skinned.
"""

from __future__ import annotations

import io
import json
import struct
from pathlib import Path
from typing import Any, Optional

import numpy as np

_COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
_JSON_CHUNK, _BIN_CHUNK = 0x4E4F534A, 0x004E4942

# A few bytes in a file can ask for any amount of memory: a count needs no data behind it, and one mesh can be placed many times.
MAX_VALUES = 60_000_000  # numbers in all accessors together: 7.5 million vertices with normals and texture coordinates
MAX_PLACED_VALUES = 40_000_000  # the same for the meshes as the nodes place them
MAX_SKINNED_VERTICES = 2_000_000  # posing takes about 250 bytes per vertex


def _read_glb(data: bytes) -> Optional[tuple[dict, bytearray]]:
    if data[:4] != b"glTF" or len(data) < 20:
        return None
    gltf, binary, pos = None, bytearray(), 12
    while pos + 8 <= len(data):
        length, kind = struct.unpack_from("<II", data, pos)
        chunk = data[pos + 8 : pos + 8 + length]
        # The first of each kind counts, as in trimesh and in check_model.
        if kind == _JSON_CHUNK and gltf is None:
            gltf = json.loads(chunk)
        elif kind == _BIN_CHUNK and not binary:
            binary = bytearray(chunk)
        pos += 8 + length
    return (gltf, binary) if gltf else None


def _read_outline(path: Path) -> tuple[Any, Optional[int]]:
    """The JSON of a .glb or .gltf and the size of the GLB's own data (None: the data is elsewhere)."""
    if path.suffix.lower() == ".gltf":
        return json.loads(path.read_bytes()), None
    size = path.stat().st_size
    gltf, binary_len, pos = None, 0, 12
    with path.open("rb") as f:
        while pos + 8 <= size:
            f.seek(pos)
            length, kind = struct.unpack("<II", f.read(8))
            if kind == _JSON_CHUNK and gltf is None:
                gltf = json.loads(f.read(length))
            elif kind == _BIN_CHUNK and not binary_len:
                binary_len = min(length, size - pos - 8)
            pos += 8 + length
    return gltf, binary_len


def check_model(path: Path) -> None:
    """ValueError when a .glb or .gltf asks for far more memory than a real model needs. Call it before anything loads the file."""
    if path.suffix.lower() not in (".glb", ".gltf"):
        return
    try:
        gltf, binary_len = _read_outline(path)
    except (ValueError, RecursionError):
        return  # not readable as glTF: the loader says so
    if gltf is None:
        return
    try:
        _check_counts(gltf, binary_len)
    except (TypeError, KeyError, IndexError, AttributeError) as exc:
        raise ValueError("This glTF model is damaged.") from exc


def _check_counts(gltf: dict, binary_len: Optional[int]) -> None:
    accessors = gltf.get("accessors") or []
    views = gltf.get("bufferViews") or []
    own_data = binary_len is not None and not (gltf.get("buffers") or [{}])[0].get("uri")
    values = []
    for acc in accessors:
        count, width = acc["count"], _WIDTH.get(acc["type"], 16)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError("This glTF model is damaged: it has a count that is not a number.")
        values.append(count * width)
        if "bufferView" not in acc:
            continue
        view = views[acc["bufferView"]]
        item = np.dtype(_COMPONENT[acc["componentType"]]).itemsize * width
        stride = view.get("byteStride") or item
        start, first = view.get("byteOffset", 0), acc.get("byteOffset", 0)
        # A step outside these bounds would make numpy read memory that is not the file's.
        if not all(isinstance(n, int) and n >= 0 for n in (stride, start, first)) or (stride != item and not item <= stride <= 252):
            raise ValueError("This glTF model is damaged: its data has impossible positions.")
        if own_data and count and view.get("buffer", 0) == 0 and start + first + stride * (count - 1) + item > binary_len:
            raise ValueError("This glTF model is damaged or cut off: it names more data than the file holds.")
    too_big = "This model is too big: {} Simplify it first."
    if sum(values) > MAX_VALUES:
        raise ValueError(too_big.format(f"it has {sum(values) / 1e6:.0f} million values, at most {MAX_VALUES / 1e6:.0f} million are allowed."))

    mesh_values, mesh_vertices = [], []
    for mesh in gltf.get("meshes") or []:
        used = vertices = 0
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            used += sum(values[i] for i in attrs.values()) + (values[prim["indices"]] if "indices" in prim else 0)
            if "POSITION" in attrs:
                vertices += accessors[attrs["POSITION"]]["count"]
        mesh_values.append(used)
        mesh_vertices.append(vertices)
    placed = [n for n in gltf.get("nodes") or [] if "mesh" in n]
    if sum(mesh_values[n["mesh"]] for n in placed) > MAX_PLACED_VALUES:
        raise ValueError(too_big.format("its meshes are placed too many times or have too many vertices."))
    if sum(mesh_vertices[n["mesh"]] for n in placed if "skin" in n) > MAX_SKINNED_VERTICES:
        raise ValueError(too_big.format(f"its animated parts have over {MAX_SKINNED_VERTICES / 1e6:.0f} million vertices."))


def _write_glb(gltf: dict, binary: bytes) -> bytes:
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    binary = bytes(binary) + b"\0" * (-len(binary) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    return (
        struct.pack("<III", 0x46546C67, 2, total)
        + struct.pack("<II", len(js), 0x4E4F534A)
        + js
        + struct.pack("<II", len(binary), 0x004E4942)
        + binary
    )


def _accessor(gltf: dict, binary: bytes, index: int) -> np.ndarray:
    acc = gltf["accessors"][index]
    dtype = np.dtype(_COMPONENT[acc["componentType"]])
    width = _WIDTH[acc["type"]]
    count = acc["count"]
    out = np.zeros((count, width), dtype=np.float64)
    if "bufferView" in acc:
        view = gltf["bufferViews"][acc["bufferView"]]
        if view.get("buffer", 0) != 0:
            raise ValueError("external buffer")
        start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        stride = view.get("byteStride") or dtype.itemsize * width
        raw = np.frombuffer(binary, dtype=np.uint8, count=stride * (count - 1) + dtype.itemsize * width, offset=start)
        rows = np.lib.stride_tricks.as_strided(raw, shape=(count, dtype.itemsize * width), strides=(stride, 1))
        out = np.ascontiguousarray(rows).view(dtype).reshape(count, width).astype(np.float64)
        if acc.get("normalized") and dtype.kind in "iu":
            info = np.iinfo(dtype)
            out = np.maximum(out / info.max, -1.0)
    if "sparse" in acc:
        sp = acc["sparse"]
        idx_view = gltf["bufferViews"][sp["indices"]["bufferView"]]
        idx_type = np.dtype(_COMPONENT[sp["indices"]["componentType"]])
        idx = np.frombuffer(
            binary,
            dtype=idx_type,
            count=sp["count"],
            offset=idx_view.get("byteOffset", 0) + sp["indices"].get("byteOffset", 0),
        )
        val_view = gltf["bufferViews"][sp["values"]["bufferView"]]
        vals = np.frombuffer(
            binary,
            dtype=dtype,
            count=sp["count"] * width,
            offset=val_view.get("byteOffset", 0) + sp["values"].get("byteOffset", 0),
        ).reshape(-1, width)
        out[idx] = vals
    return out


def _quat_matrix(q) -> np.ndarray:
    x, y, z, w = q / (np.linalg.norm(q) or 1.0)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )


def _local(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.asarray(node["matrix"], dtype=np.float64).reshape(4, 4).T
    m = np.eye(4)
    m[:3, :3] = _quat_matrix(np.asarray(node.get("rotation", [0, 0, 0, 1]), dtype=np.float64)) * np.asarray(
        node.get("scale", [1, 1, 1]), dtype=np.float64
    )
    m[:3, 3] = node.get("translation", [0, 0, 0])
    return m


def list_animations(path: Path) -> list[dict[str, Any]]:
    """Return animation clips [{index, name, duration}] from a GLB file."""
    if path.suffix.lower() != ".glb" or not path.exists():
        return []
    try:
        check_model(path)
        parsed = _read_glb(path.read_bytes())
    except Exception:
        return []
    if parsed is None:
        return []
    gltf, binary = parsed
    anims = gltf.get("animations") or []
    out: list[dict[str, Any]] = []
    for idx, anim in enumerate(anims):
        max_t = 0.0
        for sampler in anim.get("samplers", []):
            try:
                times = _accessor(gltf, binary, sampler["input"]).ravel()
                if len(times):
                    max_t = max(max_t, float(times.max() - times.min()))
            except Exception:
                pass
        out.append({
            "index": idx,
            "name": str(anim.get("name") or f"Pose {idx + 1}").strip() or f"Pose {idx + 1}",
            "duration": round(max_t, 3),
        })
    return out


def detect_model_shaders(path: Path) -> list[dict[str, Any]]:
    """Detect shading/material flags embedded in a glTF/GLB model.

    Returns descriptors usable in the Shader dropdown's "From model" group, e.g.
    ``[{"id": "unlit", "label": "Unlit (from model)", "source": "model", "extension": "KHR_materials_unlit"}]``.
    """
    ext = path.suffix.lower()
    if ext not in (".glb", ".gltf") or not path.exists():
        return []
    gltf: Optional[dict[str, Any]] = None
    try:
        if ext == ".glb":
            with open(path, "rb") as fh:
                head = fh.read(20)
                if len(head) == 20 and head[:4] == b"glTF":
                    chunk_len, chunk_type = struct.unpack_from("<II", head, 12)
                    if chunk_type == 0x4E4F534A and 0 < chunk_len <= 64 * 1024 * 1024:
                        gltf = json.loads(fh.read(chunk_len))
        else:
            gltf = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    if not isinstance(gltf, dict):
        return []

    found: list[dict[str, Any]] = []
    exts_used = set(gltf.get("extensionsUsed") or [])
    mats = gltf.get("materials") or []
    mat_exts = {k for m in mats if isinstance(m, dict) for k in (m.get("extensions") or {}).keys()}
    all_exts = exts_used | mat_exts

    if "KHR_materials_unlit" in all_exts:
        found.append({
            "id": "unlit",
            "label": "Unlit (from model)",
            "source": "model",
            "extension": "KHR_materials_unlit",
        })
    return found


def _sample_channel(times: np.ndarray, values: np.ndarray, t: float, interp: str, is_rot: bool) -> np.ndarray:
    if interp == "CUBICSPLINE":
        values = values[1::3]
    if len(times) == 1 or t <= times[0]:
        v = values[0]
    elif t >= times[-1]:
        v = values[-1]
    else:
        hi = int(np.searchsorted(times, t, side="right"))
        lo = max(0, hi - 1)
        dt = float(times[hi] - times[lo])
        alpha = float((t - times[lo]) / dt) if dt > 1e-8 else 0.0
        if interp == "STEP":
            v = values[lo]
        elif is_rot:
            q0 = values[lo].astype(np.float64)
            q1 = values[hi].astype(np.float64)
            if float(np.dot(q0, q1)) < 0.0:
                q1 = -q1
            v = (1.0 - alpha) * q0 + alpha * q1
            n = float(np.linalg.norm(v))
            if n > 1e-8:
                v = v / n
        else:
            v = (1.0 - alpha) * values[lo] + alpha * values[hi]
    return np.asarray(v, dtype=np.float64)


def _apply_pose_frame(gltf: dict, binary: bytes, anim_index: int = 0, anim_time: Optional[float] = None) -> None:
    """Pose the nodes at a selected animation clip and normalized time (0..1)."""
    anims = gltf.get("animations") or []
    if not anims:
        return
    idx = max(0, min(len(anims) - 1, int(anim_index or 0)))
    anim = anims[idx]
    t_min, t_max = None, None
    for sampler in anim.get("samplers", []):
        times = _accessor(gltf, binary, sampler["input"]).ravel()
        if len(times):
            lo, hi = float(times.min()), float(times.max())
            t_min = lo if t_min is None else min(t_min, lo)
            t_max = hi if t_max is None else max(t_max, hi)
    if t_min is None:
        t_target = 0.0
    elif anim_time is None:
        t_target = t_min
    else:
        frac = max(0.0, min(1.0, float(anim_time)))
        t_target = t_min + frac * max(0.0, (t_max or t_min) - t_min)

    for channel in anim.get("channels", []):
        target = channel.get("target", {})
        path, node_index = target.get("path"), target.get("node")
        if node_index is None or path not in ("translation", "rotation", "scale"):
            continue
        sampler = anim["samplers"][channel["sampler"]]
        values = _accessor(gltf, binary, sampler["output"])
        times = _accessor(gltf, binary, sampler["input"]).ravel()
        if not len(times):
            continue
        node = gltf["nodes"][node_index]
        sampled = _sample_channel(times, values, t_target, sampler.get("interpolation", "LINEAR"), path == "rotation")
        if "matrix" in node:
            # Animated nodes must use TRS; split the matrix just in case.
            m = np.asarray(node.pop("matrix"), dtype=np.float64).reshape(4, 4).T
            scale = np.linalg.norm(m[:3, :3], axis=0)
            node.setdefault("translation", m[:3, 3].tolist())
            node.setdefault("scale", scale.tolist())
            node.setdefault("rotation", _matrix_quat(m[:3, :3] / np.where(scale == 0, 1, scale)).tolist())
        node[path] = sampled.tolist()


def _matrix_quat(r: np.ndarray) -> np.ndarray:
    t = np.trace(r)
    if t > 0:
        s = 0.5 / np.sqrt(t + 1.0)
        return np.array([(r[2, 1] - r[1, 2]) * s, (r[0, 2] - r[2, 0]) * s, (r[1, 0] - r[0, 1]) * s, 0.25 / s])
    i = int(np.argmax(np.diag(r)))
    j, k = (i + 1) % 3, (i + 2) % 3
    s = 2.0 * np.sqrt(max(1.0 + r[i, i] - r[j, j] - r[k, k], 1e-12))
    q = np.zeros(4)
    q[i] = 0.25 * s
    q[j] = (r[j, i] + r[i, j]) / s
    q[k] = (r[k, i] + r[i, k]) / s
    q[3] = (r[k, j] - r[j, k]) / s
    return q


def _world_matrices(gltf: dict) -> list[np.ndarray]:
    nodes = gltf.get("nodes", [])
    parent = {c: i for i, n in enumerate(nodes) for c in n.get("children", [])}
    world: list[Optional[np.ndarray]] = [None] * len(nodes)

    def get(i: int) -> np.ndarray:
        if world[i] is None:
            p = parent.get(i)
            world[i] = (get(p) if p is not None else np.eye(4)) @ _local(nodes[i])
        return world[i]

    return [get(i) for i in range(len(nodes))]


def _append(gltf: dict, binary: bytearray, data: np.ndarray) -> int:
    """Append float32 VEC3 data as a new accessor; return its index."""
    binary.extend(b"\0" * (-len(binary) % 4))
    offset = len(binary)
    raw = np.ascontiguousarray(data, dtype=np.float32).tobytes()
    binary.extend(raw)
    gltf.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": offset, "byteLength": len(raw)})
    gltf["accessors"].append(
        {
            "bufferView": len(gltf["bufferViews"]) - 1,
            "componentType": 5126,
            "count": int(len(data)),
            "type": "VEC3",
            "min": data.min(axis=0).astype(float).tolist(),
            "max": data.max(axis=0).astype(float).tolist(),
        }
    )
    return len(gltf["accessors"]) - 1


def bake_pose(data: bytes, anim_index: int = 0, anim_time: Optional[float] = None) -> Optional[bytes]:
    """Posed copy of a GLB, or None when there is nothing to bake (or it cannot be read)."""
    parsed = _read_glb(data)
    if parsed is None:
        return None
    gltf, binary = parsed
    nodes = gltf.get("nodes", [])
    skinned = [i for i, n in enumerate(nodes) if "skin" in n and "mesh" in n]
    if not skinned and not gltf.get("animations"):
        return None
    if (gltf.get("buffers") or [{}])[0].get("uri"):
        return None  # GLB whose buffer lives elsewhere: leave it to trimesh

    _apply_pose_frame(gltf, binary, anim_index=anim_index, anim_time=anim_time)
    world = _world_matrices(gltf)
    meshes = gltf["meshes"]
    for i in skinned:
        node = nodes[i]
        mesh = json.loads(json.dumps(meshes[node["mesh"]]))  # own copy: meshes can be shared
        skin = gltf["skins"][node["skin"]]
        joints = skin["joints"]
        if "inverseBindMatrices" in skin:
            ibm = _accessor(gltf, binary, skin["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1)
        else:
            ibm = np.broadcast_to(np.eye(4), (len(joints), 4, 4))
        joint_mats = np.stack([world[j] for j in joints]) @ ibm
        # Skinned vertices land in world space; trimesh will still apply this
        # node's own transform, so express them in the node's frame.
        to_node = np.linalg.inv(world[i])
        for prim in mesh["primitives"]:
            attrs = prim["attributes"]
            if "POSITION" not in attrs:
                continue
            # Morph targets are left at rest: some exports store absolute positions in them.
            pos = _accessor(gltf, binary, attrs["POSITION"])[:, :3]
            if "JOINTS_0" in attrs and "WEIGHTS_0" in attrs:
                homo = np.column_stack([pos, np.ones(len(pos))])
                skinned_pos = np.zeros((len(pos), 4))
                for set_index in range(4):
                    jk, wk = f"JOINTS_{set_index}", f"WEIGHTS_{set_index}"
                    if jk not in attrs or wk not in attrs:
                        break
                    j = _accessor(gltf, binary, attrs[jk]).astype(np.int64)
                    w = _accessor(gltf, binary, attrs[wk])
                    j = np.clip(j, 0, len(joint_mats) - 1)
                    for k in range(j.shape[1]):
                        skinned_pos += w[:, k : k + 1] * np.einsum("nij,nj->ni", joint_mats[j[:, k]], homo)
                total = skinned_pos[:, 3:4]
                ok = np.abs(total[:, 0]) > 1e-6
                skinned_pos[ok, :3] /= total[ok]
                skinned_pos[~ok, :3] = pos[~ok]
                pos = (np.column_stack([skinned_pos[:, :3], np.ones(len(pos))]) @ to_node.T)[:, :3]
            for key in [k for k in attrs if k.startswith(("JOINTS_", "WEIGHTS_"))] + ["NORMAL", "TANGENT"]:
                attrs.pop(key, None)
            prim.pop("targets", None)
            prim.pop("extras", None)
            attrs["POSITION"] = _append(gltf, binary, pos)
        mesh.pop("weights", None)
        mesh.get("extras", {}).pop("targetNames", None)
        meshes.append(mesh)
        node["mesh"] = len(meshes) - 1
        node.pop("skin", None)
        node.pop("weights", None)

    gltf.pop("animations", None)
    gltf.pop("skins", None)
    if gltf.get("buffers"):
        gltf["buffers"][0]["byteLength"] = len(binary) + (-len(binary) % 4)
    return _write_glb(gltf, binary)


def load_posed(path: Path, anim_index: int = 0, anim_time: Optional[float] = None):
    """trimesh.load, with skins and the selected animation frame baked in."""
    import trimesh

    check_model(path)
    if path.suffix.lower() == ".glb":
        try:
            posed = bake_pose(path.read_bytes(), anim_index=anim_index, anim_time=anim_time)
        except Exception as exc:
            print(f"[mesh] could not bake the pose of {path.name}: {exc}", flush=True)
            posed = None
        if posed is not None:
            return trimesh.load(io.BytesIO(posed), file_type="glb")
    return trimesh.load(str(path))
