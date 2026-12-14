"""3D Gaussian Splatting (.ply / .splat) loader, cropper, and rasterizer for HoloBurn.

Designed to stay comfortably within the 1.5 GiB Docker container RAM cap:
  - Streams large binary .ply files in fixed-size chunks, immediately discarding
    low-opacity / non-finite splats and extra spherical-harmonics rest bands.
  - Subsamples deterministically by visual importance (opacity * radius^2) when
    a scene exceeds the memory/render budget.
  - Shares exact coordinate orientation (_front_rot_matrix) and crop-box semantics
    with mesh_render.py so preview, crop box, floor straightener, thumbnails, and
    multi-angle hologram renders match 1:1.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image

try:
    from mesh_render import (
        _euler_from_front_matrix,
        _front_rot_matrix,
        normalize_crop_box,
        release_memory,
    )
    from shaders import get_shader
except ImportError:
    from app.mesh_render import (
        _euler_from_front_matrix,
        _front_rot_matrix,
        normalize_crop_box,
        release_memory,
    )
    from app.shaders import get_shader


SH_C0 = 0.28209479177387814
SPLAT_EXTS = (".splat",)
DEFAULT_MAX_SPLATS = 220_000
DEFAULT_RASTER_SPLATS = 65_000

PREVIEW_QUALITY_SPLATS: dict[str, int] = {
    "low": 25_000,
    "medium": 60_000,
    "high": 120_000,
    "ultra": 220_000,
}

_PLY_TYPE_MAP: dict[str, tuple[str, int]] = {
    "char": ("i1", 1),
    "int8": ("i1", 1),
    "uchar": ("u1", 1),
    "uint8": ("u1", 1),
    "short": ("i2", 2),
    "int16": ("i2", 2),
    "ushort": ("u2", 2),
    "uint16": ("u2", 2),
    "int": ("i4", 4),
    "int32": ("i4", 4),
    "uint": ("u4", 4),
    "uint32": ("u4", 4),
    "float": ("f4", 4),
    "float32": ("f4", 4),
    "double": ("f8", 8),
    "float64": ("f8", 8),
}


@dataclass
class GaussianSplatCloud:
    """Compact normalized representation of a 3D Gaussian Splat scene."""

    positions: np.ndarray  # (N, 3) float32 normalized roughly into [-0.5, 0.5]
    colors: np.ndarray     # (N, 3) uint8 RGB [0..255]
    radii: np.ndarray      # (N,) float32 isotropic radius in normalized units
    opacities: np.ndarray  # (N,) float32 alpha [0..1]
    orig_count: int        # original splat count in source file
    format_name: str       # "splat" or "ply-gs"


def _parse_ply_header(path: Path) -> Optional[dict[str, Any]]:
    """Parse PLY header without reading the body. Returns None if not a valid PLY."""
    try:
        with open(path, "rb") as fh:
            first = fh.readline()
            if not first.strip().startswith(b"ply"):
                return None
            fmt = ""
            vertex_count = 0
            face_count = 0
            in_vertex = False
            vertex_props: list[tuple[str, str]] = []
            header_bytes = len(first)
            for _ in range(4096):
                raw = fh.readline()
                if not raw:
                    return None
                header_bytes += len(raw)
                line = raw.decode("ascii", errors="ignore").strip()
                if not line or line.startswith("comment"):
                    continue
                if line == "end_header":
                    return {
                        "format": fmt,
                        "vertex_count": vertex_count,
                        "face_count": face_count,
                        "vertex_props": vertex_props,
                        "data_offset": header_bytes,
                    }
                parts = line.split()
                if parts[0] == "format" and len(parts) >= 2:
                    fmt = parts[1].lower()
                elif parts[0] == "element" and len(parts) >= 3:
                    el = parts[1].lower()
                    cnt = int(parts[2])
                    if el == "vertex":
                        vertex_count = cnt
                        in_vertex = True
                    else:
                        if el == "face":
                            face_count = cnt
                        in_vertex = False
                elif parts[0] == "property" and in_vertex:
                    if len(parts) >= 3 and parts[1] != "list":
                        vertex_props.append((parts[1].lower(), parts[2]))
    except Exception:
        return None
    return None


def is_gaussian_splat_file(path: Path) -> bool:
    """Auto-detect whether a .splat or .ply file contains 3D Gaussian Splats."""
    ext = path.suffix.lower()
    if ext == ".splat":
        try:
            sz = path.stat().st_size
            return sz >= 32 and (sz % 32 == 0)
        except OSError:
            return False
    if ext != ".ply":
        return False
    hdr = _parse_ply_header(path)
    if not hdr or hdr["vertex_count"] <= 0:
        return False
    prop_names = {name for _, name in hdr["vertex_props"]}
    has_xyz = {"x", "y", "z"}.issubset(prop_names)
    if not has_xyz:
        return False
    # Standard 3DGS PLY has SH DC terms (f_dc_0..2) and/or scale_0 + opacity + rot_0
    if "f_dc_0" in prop_names:
        return True
    if {"scale_0", "opacity", "rot_0"}.issubset(prop_names):
        return True
    if {"scale_0", "scale_1", "scale_2", "opacity"}.issubset(prop_names):
        return True
    return False


def _sigmoid(x: np.ndarray) -> np.ndarray:
    x_clip = np.clip(x.astype(np.float32, copy=False), -18.0, 18.0)
    return 1.0 / (1.0 + np.exp(-x_clip))


def _subsample_arrays(
    pos: np.ndarray,
    col: np.ndarray,
    rad: np.ndarray,
    alp: np.ndarray,
    max_splats: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    n = len(pos)
    if n <= max_splats or max_splats <= 0:
        return pos, col, rad, alp
    # Combine importance-biased selection (70% highest visual contribution)
    # with uniform stratified sampling (30%) so fine details aren't lost.
    imp = alp * np.clip(rad, 1e-4, 0.25) ** 1.5
    k_imp = int(max_splats * 0.72)
    k_uni = max_splats - k_imp
    part_idx = np.argpartition(imp, -k_imp)[-k_imp:]
    mask = np.ones(n, dtype=bool)
    mask[part_idx] = False
    rem_idx = np.flatnonzero(mask)
    if len(rem_idx) > k_uni > 0:
        step = np.linspace(0, len(rem_idx) - 1, k_uni, dtype=np.int64)
        uni_idx = rem_idx[step]
    else:
        uni_idx = rem_idx
    keep = np.concatenate([part_idx, uni_idx])
    keep.sort()
    return pos[keep], col[keep], rad[keep], alp[keep]


def _read_raw_splat_binary(
    path: Path, max_splats: int = DEFAULT_MAX_SPLATS
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    """Read standard Antimatter15 .splat binary format (32 bytes per splat)."""
    rec_dtype = np.dtype(
        [
            ("pos", "<f4", (3,)),
            ("scale", "<f4", (3,)),
            ("rgba", "u1", (4,)),
            ("rot", "u1", (4,)),
        ]
    )
    total = path.stat().st_size // 32
    if total <= 0:
        raise ValueError("Empty .splat file")

    chunk_rows = 200_000
    pos_parts: list[np.ndarray] = []
    col_parts: list[np.ndarray] = []
    rad_parts: list[np.ndarray] = []
    alp_parts: list[np.ndarray] = []
    stride = max(1, total // max(max_splats * 2, 1))

    with open(path, "rb") as fh:
        read_so_far = 0
        while read_so_far < total:
            take = min(chunk_rows, total - read_so_far)
            arr = np.fromfile(fh, dtype=rec_dtype, count=take)
            read_so_far += len(arr)
            if len(arr) == 0:
                break
            if stride > 1:
                arr = arr[::stride]
            p = arr["pos"].astype(np.float32, copy=False)
            s = np.abs(arr["scale"].astype(np.float32, copy=False))
            rgba = arr["rgba"]
            a = rgba[:, 3].astype(np.float32) / 255.0
            finite = np.isfinite(p).all(axis=1) & np.isfinite(s).all(axis=1) & (a >= 0.02)
            if not finite.any():
                continue
            p = p[finite]
            s = s[finite]
            c = rgba[finite, :3].copy()
            a = a[finite]
            # Geometric mean of 3 axis scales gives an accurate isotropic radius estimate
            r = np.cbrt(np.maximum(s[:, 0] * s[:, 1] * s[:, 2], 1e-18)).astype(np.float32)
            pos_parts.append(p)
            col_parts.append(c)
            rad_parts.append(r)
            alp_parts.append(a)

    if not pos_parts:
        raise ValueError("No valid splats found in .splat file")
    pos = np.concatenate(pos_parts, axis=0)
    col = np.concatenate(col_parts, axis=0)
    rad = np.concatenate(rad_parts, axis=0)
    alp = np.concatenate(alp_parts, axis=0)
    return pos, col, rad, alp, total


def _read_raw_ply_splat(
    path: Path, max_splats: int = DEFAULT_MAX_SPLATS
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    """Read 3D Gaussian Splat .ply (binary little/big endian or ASCII) in bounded RAM."""
    hdr = _parse_ply_header(path)
    if not hdr:
        raise ValueError("Invalid PLY header")
    fmt = hdr["format"]
    total = int(hdr["vertex_count"])
    props: list[tuple[str, str]] = hdr["vertex_props"]
    prop_names = {n for _, n in props}

    if total <= 0:
        raise ValueError("PLY contains zero vertices")

    if fmt in ("binary_little_endian", "binary_big_endian"):
        endian = "<" if fmt == "binary_little_endian" else ">"
        fields = []
        for ptype, pname in props:
            if ptype not in _PLY_TYPE_MAP:
                raise ValueError(f"Unsupported PLY property type '{ptype}' for '{pname}'")
            code, _ = _PLY_TYPE_MAP[ptype]
            fields.append((pname, endian + code))
        rec_dtype = np.dtype(fields)

        chunk_rows = 150_000
        # If very large (> 400k), stride lightly during streaming so peak RAM stays tiny
        stride = max(1, total // max(max_splats * 2, 1))
        pos_parts: list[np.ndarray] = []
        col_parts: list[np.ndarray] = []
        rad_parts: list[np.ndarray] = []
        alp_parts: list[np.ndarray] = []

        has_fdc = {"f_dc_0", "f_dc_1", "f_dc_2"}.issubset(prop_names)
        has_rgb = {"red", "green", "blue"}.issubset(prop_names)
        has_scale = {"scale_0", "scale_1", "scale_2"}.issubset(prop_names)
        has_op = "opacity" in prop_names

        with open(path, "rb") as fh:
            fh.seek(hdr["data_offset"])
            read_so_far = 0
            while read_so_far < total:
                take = min(chunk_rows, total - read_so_far)
                arr = np.fromfile(fh, dtype=rec_dtype, count=take)
                read_so_far += len(arr)
                if len(arr) == 0:
                    break
                if stride > 1:
                    arr = arr[::stride]
                p = np.stack(
                    [
                        arr["x"].astype(np.float32, copy=False),
                        arr["y"].astype(np.float32, copy=False),
                        arr["z"].astype(np.float32, copy=False),
                    ],
                    axis=1,
                )
                if has_op:
                    a = _sigmoid(arr["opacity"].astype(np.float32, copy=False))
                else:
                    a = np.full(len(p), 0.9, dtype=np.float32)

                finite = np.isfinite(p).all(axis=1) & np.isfinite(a) & (a >= 0.025)
                if not finite.any():
                    continue
                arr = arr[finite]
                p = p[finite]
                a = a[finite]

                if has_fdc:
                    dc = np.stack(
                        [
                            arr["f_dc_0"].astype(np.float32, copy=False),
                            arr["f_dc_1"].astype(np.float32, copy=False),
                            arr["f_dc_2"].astype(np.float32, copy=False),
                        ],
                        axis=1,
                    )
                    rgb = np.clip((0.5 + SH_C0 * dc) * 255.0, 0.0, 255.0).astype(np.uint8)
                elif has_rgb:
                    r0 = arr["red"].astype(np.float32, copy=False)
                    g0 = arr["green"].astype(np.float32, copy=False)
                    b0 = arr["blue"].astype(np.float32, copy=False)
                    scale_c = 255.0 if float(np.max(r0)) <= 1.05 else 1.0
                    rgb = np.clip(np.stack([r0, g0, b0], axis=1) * scale_c, 0.0, 255.0).astype(np.uint8)
                else:
                    rgb = np.full((len(p), 3), 210, dtype=np.uint8)

                if has_scale:
                    s0 = np.exp(np.clip(arr["scale_0"].astype(np.float32, copy=False), -14.0, 6.0))
                    s1 = np.exp(np.clip(arr["scale_1"].astype(np.float32, copy=False), -14.0, 6.0))
                    s2 = np.exp(np.clip(arr["scale_2"].astype(np.float32, copy=False), -14.0, 6.0))
                    r = np.cbrt(np.maximum(s0 * s1 * s2, 1e-18)).astype(np.float32)
                else:
                    r = np.full(len(p), 0.006, dtype=np.float32)

                pos_parts.append(p)
                col_parts.append(rgb)
                rad_parts.append(r)
                alp_parts.append(a)

        if not pos_parts:
            raise ValueError("No valid splats found in binary PLY")
        return (
            np.concatenate(pos_parts, axis=0),
            np.concatenate(col_parts, axis=0),
            np.concatenate(rad_parts, axis=0),
            np.concatenate(alp_parts, axis=0),
            total,
        )

    if fmt == "ascii":
        idx_map = {pname: i for i, (_, pname) in enumerate(props)}
        ix, iy, iz = idx_map["x"], idx_map["y"], idx_map["z"]
        ifdc = (idx_map.get("f_dc_0"), idx_map.get("f_dc_1"), idx_map.get("f_dc_2"))
        irgb = (idx_map.get("red"), idx_map.get("green"), idx_map.get("blue"))
        isc = (idx_map.get("scale_0"), idx_map.get("scale_1"), idx_map.get("scale_2"))
        iop = idx_map.get("opacity")

        stride = max(1, total // max(max_splats * 2, 1))
        pos_l: list[tuple[float, float, float]] = []
        col_l: list[tuple[int, int, int]] = []
        rad_l: list[float] = []
        alp_l: list[float] = []

        with open(path, "rb") as fh:
            fh.seek(hdr["data_offset"])
            for row_i in range(total):
                raw = fh.readline()
                if not raw:
                    break
                if stride > 1 and (row_i % stride != 0):
                    continue
                toks = raw.decode("ascii", errors="ignore").split()
                if len(toks) < len(props):
                    continue
                try:
                    x, y, z = float(toks[ix]), float(toks[iy]), float(toks[iz])
                    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                        continue
                    a = 1.0 / (1.0 + math.exp(-max(-18.0, min(18.0, float(toks[iop]))))) if iop is not None else 0.9
                    if a < 0.025:
                        continue
                    if None not in ifdc:
                        r_c = int(max(0.0, min(255.0, (0.5 + SH_C0 * float(toks[ifdc[0]])) * 255.0)))
                        g_c = int(max(0.0, min(255.0, (0.5 + SH_C0 * float(toks[ifdc[1]])) * 255.0)))
                        b_c = int(max(0.0, min(255.0, (0.5 + SH_C0 * float(toks[ifdc[2]])) * 255.0)))
                    elif None not in irgb:
                        r_c = int(max(0.0, min(255.0, float(toks[irgb[0]]))))
                        g_c = int(max(0.0, min(255.0, float(toks[irgb[1]]))))
                        b_c = int(max(0.0, min(255.0, float(toks[irgb[2]]))))
                    else:
                        r_c = g_c = b_c = 210
                    if None not in isc:
                        s0 = math.exp(max(-14.0, min(6.0, float(toks[isc[0]]))))
                        s1 = math.exp(max(-14.0, min(6.0, float(toks[isc[1]]))))
                        s2 = math.exp(max(-14.0, min(6.0, float(toks[isc[2]]))))
                        rad_v = (s0 * s1 * s2) ** (1.0 / 3.0)
                    else:
                        rad_v = 0.006
                    pos_l.append((x, y, z))
                    col_l.append((r_c, g_c, b_c))
                    rad_l.append(rad_v)
                    alp_l.append(a)
                except ValueError:
                    continue

        if not pos_l:
            raise ValueError("No valid splats found in ASCII PLY")
        return (
            np.asarray(pos_l, dtype=np.float32),
            np.asarray(col_l, dtype=np.uint8),
            np.asarray(rad_l, dtype=np.float32),
            np.asarray(alp_l, dtype=np.float32),
            total,
        )

    raise ValueError(f"Unsupported PLY format '{fmt}'")


def load_gaussian_splat(
    path: Path,
    *,
    max_splats: int = DEFAULT_MAX_SPLATS,
    front_yaw: float = 0.0,
    front_pitch: float = 0.0,
    front_roll: float = 0.0,
    crop_box: Optional[dict[str, float]] = None,
) -> GaussianSplatCloud:
    """Load, normalize, orient, and optionally crop a .splat or 3DGS .ply file."""
    ext = path.suffix.lower()
    if ext == ".splat":
        pos, col, rad, alp, total = _read_raw_splat_binary(path, max_splats=max_splats)
        fmt_name = "splat"
    else:
        pos, col, rad, alp, total = _read_raw_ply_splat(path, max_splats=max_splats)
        fmt_name = "ply-gs"

    # Robust bounding normalization so stray background floaters don't collapse the hero subject
    if len(pos) >= 256:
        lo = np.percentile(pos, 1.5, axis=0)
        hi = np.percentile(pos, 98.5, axis=0)
        core_ext = float(np.max(hi - lo))
        if core_ext <= 1e-6:
            lo = pos.min(axis=0)
            hi = pos.max(axis=0)
            core_ext = float(np.max(hi - lo)) or 1.0
        center = (lo + hi) * 0.5
        # Drop extreme skybox/floater outliers (> 3x core extent away from center)
        dist_max = np.max(np.abs(pos - center), axis=1)
        keep_core = dist_max <= core_ext * 2.2
        if int(keep_core.sum()) >= max(32, int(len(pos) * 0.5)):
            pos = pos[keep_core]
            col = col[keep_core]
            rad = rad[keep_core]
            alp = alp[keep_core]
    else:
        lo = pos.min(axis=0)
        hi = pos.max(axis=0)
        center = (lo + hi) * 0.5
        core_ext = float(np.max(hi - lo)) or 1.0

    # Recompute exact tight bounds of remaining points for unit normalization into [-0.5, 0.5]
    pmin = pos.min(axis=0)
    pmax = pos.max(axis=0)
    ctr = (pmin + pmax) * 0.5
    extent = float(np.max(pmax - pmin)) or 1.0
    pos = ((pos - ctr) / extent).astype(np.float32, copy=False)
    rad = (rad / extent).astype(np.float32, copy=False)
    # Clamp outlier splat radii so giant background ellipsoids don't wash out the object
    med_r = float(np.median(rad)) if len(rad) else 0.008
    max_r = max(0.035, min(0.09, med_r * 6.0))
    min_r = max(0.0012, min(0.004, med_r * 0.35))
    rad = np.clip(rad, min_r, max_r)

    # Apply saved front orientation matching mesh_render._apply_front_orientation
    if abs(front_yaw) >= 1e-4 or abs(front_pitch) >= 1e-4 or abs(front_roll) >= 1e-4:
        R = _front_rot_matrix(front_yaw, front_pitch, front_roll).astype(np.float32)
        pos = pos @ R.T

    # Apply 3D crop box clipping in oriented normalized space (matching mesh_render.apply_crop_box)
    cb = normalize_crop_box(crop_box)
    if cb is not None and len(pos) > 0:
        bmin = pos.min(axis=0)
        bmax = pos.max(axis=0)
        span = np.maximum(bmax - bmin, 1e-6)
        cmin = bmin + np.array([cb["x_min"], cb["y_min"], cb["z_min"]], dtype=np.float32) * span
        cmax = bmin + np.array([cb["x_max"], cb["y_max"], cb["z_max"]], dtype=np.float32) * span
        inside = (
            (pos[:, 0] >= cmin[0]) & (pos[:, 0] <= cmax[0])
            & (pos[:, 1] >= cmin[1]) & (pos[:, 1] <= cmax[1])
            & (pos[:, 2] >= cmin[2]) & (pos[:, 2] <= cmax[2])
        )
        if int(inside.sum()) >= 8:
            pos = pos[inside]
            col = col[inside]
            rad = rad[inside]
            alp = alp[inside]
            # Re-center & normalize cropped selection so it fills the hologram nicely
            pmin2 = pos.min(axis=0)
            pmax2 = pos.max(axis=0)
            ctr2 = (pmin2 + pmax2) * 0.5
            ext2 = float(np.max(pmax2 - pmin2)) or 1.0
            pos = ((pos - ctr2) / ext2).astype(np.float32, copy=False)
            rad = np.clip(rad / ext2, 0.0012, 0.09).astype(np.float32, copy=False)

    pos, col, rad, alp = _subsample_arrays(pos, col, rad, alp, max_splats)
    return GaussianSplatCloud(
        positions=pos,
        colors=col,
        radii=rad,
        opacities=alp,
        orig_count=total,
        format_name=fmt_name,
    )


def estimate_splat_floor_straighten(
    cloud: GaussianSplatCloud,
    front_yaw: float = 0.0,
    front_pitch: float = 0.0,
    front_roll: float = 0.0,
) -> dict[str, Any]:
    """Estimate a floor/base plane from the bottom slice of splats and return level Euler angles."""
    pts = cloud.positions.astype(np.float64)
    if len(pts) < 20:
        return {
            "front_yaw": front_yaw,
            "front_pitch": front_pitch,
            "front_roll": front_roll,
            "confidence": 0.0,
            "method": "too-few-splats",
        }
    R0 = _front_rot_matrix(front_yaw, front_pitch, front_roll)
    # Assume cloud is already oriented by R0 if loaded with those angles; find bottom 12%
    ymin = float(np.percentile(pts[:, 1], 1.0))
    ymax = float(np.percentile(pts[:, 1], 99.0))
    band = max(0.04, (ymax - ymin) * 0.12)
    low = pts[pts[:, 1] <= ymin + band]
    if len(low) < 16:
        order = np.argsort(pts[:, 1])[: min(64, len(pts))]
        low = pts[order]

    # PCA on bottom slice: smallest-variance eigenvector is the candidate floor normal
    mu = low.mean(axis=0)
    cov = (low - mu).T @ (low - mu) / max(1, len(low))
    eigvals, eigvecs = np.linalg.eigh(cov)
    normal = eigvecs[:, 0]
    if normal[1] < 0:
        normal = -normal
    nlen = float(np.linalg.norm(normal)) or 1.0
    normal /= nlen

    up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    dot = max(-1.0, min(1.0, float(np.dot(normal, up))))
    angle = math.acos(dot)
    if angle < math.radians(0.4) or angle > math.radians(48.0):
        return {
            "front_yaw": round(front_yaw, 2),
            "front_pitch": round(front_pitch, 2),
            "front_roll": round(front_roll, 2),
            "confidence": round(max(0.0, 1.0 - abs(angle) / math.radians(48.0)), 2),
            "method": "splat-pca-noop",
        }

    axis = np.cross(normal, up)
    alen = float(np.linalg.norm(axis))
    if alen < 1e-6:
        return {
            "front_yaw": round(front_yaw, 2),
            "front_pitch": round(front_pitch, 2),
            "front_roll": round(front_roll, 2),
            "confidence": 0.0,
            "method": "splat-pca-aligned",
        }
    axis /= alen
    K = np.array(
        [
            [0.0, -axis[2], axis[1]],
            [axis[2], 0.0, -axis[0]],
            [-axis[1], axis[0], 0.0],
        ],
        dtype=np.float64,
    )
    R_corr = np.eye(3) + math.sin(angle) * K + (1.0 - math.cos(angle)) * (K @ K)
    R_new = R_corr @ R0
    nyaw, npitch, nroll = _euler_from_front_matrix(R_new)
    flatness = 1.0 - float(eigvals[0] / max(eigvals[1], 1e-9))
    return {
        "front_yaw": nyaw,
        "front_pitch": npitch,
        "front_roll": nroll,
        "confidence": round(max(0.1, min(1.0, flatness)), 2),
        "method": "splat-bottom-pca",
    }


def build_splat_preview_payload(
    cloud: GaussianSplatCloud,
    max_points: int = 60_000,
) -> dict[str, Any]:
    """Build compact JSON payload for the browser WebGL Gaussian Splat preview."""
    pos, col, rad, alp = _subsample_arrays(
        cloud.positions, cloud.colors, cloud.radii, cloud.opacities, max_points
    )
    return {
        "is_splat": True,
        "format": cloud.format_name,
        "vertices": np.round(pos, 4).tolist(),
        "colors": col.tolist(),
        "sizes": np.round(rad, 5).tolist(),
        "opacities": np.round(alp, 3).tolist(),
        "faces": [],
        "splat_count": int(cloud.orig_count),
        "preview_splats": int(len(pos)),
        "face_count": int(cloud.orig_count),
        "preview_faces": int(len(pos)),
        "structure": {"parts": [], "animations": [], "shaders": []},
        "model_shaders": [],
    }


def prune_splat_to_file(
    src_path: Path,
    out_splat_path: Path,
    target_splats: int = 80_000,
) -> tuple[int, int]:
    """Prune a Gaussian Splat to target_splats and export compact Antimatter15 .splat binary."""
    ext = src_path.suffix.lower()
    if ext == ".splat":
        pos, col, rad, alp, orig_total = _read_raw_splat_binary(src_path, max_splats=target_splats)
    else:
        pos, col, rad, alp, orig_total = _read_raw_ply_splat(src_path, max_splats=target_splats)

    pos, col, rad, alp = _subsample_arrays(pos, col, rad, alp, target_splats)
    n = len(pos)
    rec_dtype = np.dtype(
        [
            ("pos", "<f4", (3,)),
            ("scale", "<f4", (3,)),
            ("rgba", "u1", (4,)),
            ("rot", "u1", (4,)),
        ]
    )
    out = np.zeros(n, dtype=rec_dtype)
    out["pos"] = pos.astype(np.float32)
    out["scale"][:, 0] = rad
    out["scale"][:, 1] = rad
    out["scale"][:, 2] = rad
    out["rgba"][:, :3] = col
    out["rgba"][:, 3] = np.clip(np.round(alp * 255.0), 0, 255).astype(np.uint8)
    # Identity quaternion encoded as uint8 (128 + 128 * q) -> (255, 128, 128, 128)
    out["rot"][:, 0] = 255
    out["rot"][:, 1:] = 128
    out_splat_path.parent.mkdir(parents=True, exist_ok=True)
    out.tofile(out_splat_path)
    return int(orig_total), int(n)


# ---------------------------------------------------------------------------
# Fast Back-to-Front Gaussian Alpha Splatting Rasterizer (NumPy + OpenCV)
# ---------------------------------------------------------------------------

_GAUSS_KERNEL_CACHE: dict[int, np.ndarray] = {}


def _gauss_kernel(radius_px: int) -> np.ndarray:
    r = max(1, min(22, int(radius_px)))
    k = _GAUSS_KERNEL_CACHE.get(r)
    if k is not None:
        return k
    ax = np.arange(-r, r + 1, dtype=np.float32) / max(float(r), 1.0)
    xx, yy = np.meshgrid(ax, ax)
    r2 = xx * xx + yy * yy
    k = np.exp(-2.8 * r2).astype(np.float32)
    k[r2 > 1.0] = 0.0
    _GAUSS_KERNEL_CACHE[r] = k
    return k


def _project_splats(
    cloud: GaussianSplatCloud,
    yaw_deg: float,
    pitch_deg: float,
    zoom: float,
    size: int,
    max_raster_splats: int = DEFAULT_RASTER_SPLATS,
    framing: float = 0.42,
    pivot: Optional[tuple[float, float, float]] = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Project splats to screen coordinates using the exact camera math of mesh_render._rasterize_view."""
    pos, col, rad, alp = _subsample_arrays(
        cloud.positions, cloud.colors, cloud.radii, cloud.opacities, max_raster_splats
    )
    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)
    cyaw, syaw = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)

    x = pos[:, 0]
    y = pos[:, 1]
    z = pos[:, 2]
    x1 = x * cyaw + z * syaw
    z1 = -x * syaw + z * cyaw
    y2 = y * cp - z1 * sp
    z2 = y * sp + z1 * cp

    scale = size * framing * max(0.2, float(zoom))
    cx = size * 0.5
    cy = size * 0.5
    if pivot is not None:
        px, py, pz = pivot
        cx -= (px * cyaw + pz * syaw) * scale
        cy += (py * cp - (-px * syaw + pz * cyaw) * sp) * scale
    sx = cx + x1 * scale
    sy = cy - y2 * scale
    rpx = np.clip(rad * scale * 1.45, 0.9, max(4.0, size * 0.032))

    # Cull off-screen splats early
    margin = rpx + 2.0
    vis = (sx >= -margin) & (sx < size + margin) & (sy >= -margin) & (sy < size + margin)
    return sx[vis], sy[vis], z2[vis], rpx[vis], col[vis], alp[vis]


def rasterize_splat_view(
    cloud: GaussianSplatCloud,
    yaw_deg: float,
    pitch_deg: float,
    zoom: float,
    *,
    size: int = 720,
    color_mode: bool = False,
    shader_mode: str = "standard",
    return_depth: bool = False,
    max_raster_splats: int = DEFAULT_RASTER_SPLATS,
    framing: float = 0.42,  # picture widths per model unit
    pivot: Optional[tuple[float, float, float]] = None,  # model-space point that stays in the middle
) -> Image.Image | tuple[Image.Image, Image.Image]:
    """Render a Gaussian Splat view via back-to-front depth-sorted Gaussian alpha splatting.

    When color_mode=False, outputs a hologram-ready grayscale RGB image respecting shader_mode.
    When return_depth=True, also returns an alpha-weighted normalized 8-bit depth map (white = near).
    """
    sx, sy, z2, rpx, col, alp = _project_splats(
        cloud, yaw_deg, pitch_deg, zoom, size, max_raster_splats=max_raster_splats, framing=framing, pivot=pivot
    )
    if len(sx) == 0:
        blank = Image.new("RGB", (size, size), (0, 0, 0))
        if return_depth:
            return blank, Image.new("L", (size, size), 0)
        return blank

    # Sort back-to-front (smallest z2 farthest, largest z2 nearest to +Z camera)
    order = np.argsort(z2, kind="mergesort")
    sx = sx[order]
    sy = sy[order]
    z2 = z2[order]
    rpx = rpx[order]
    col_f = col[order].astype(np.float32) / 255.0
    alp = np.clip(alp[order], 0.02, 0.98)

    # Normalize z2 into [0.05..1.0] for depth-cue shading & depth map output
    z_lo = float(np.percentile(z2, 1.0))
    z_hi = float(np.percentile(z2, 99.0))
    z_span = max(z_hi - z_lo, 1e-4)
    z_norm = np.clip((z2 - z_lo) / z_span, 0.0, 1.0).astype(np.float32)

    if color_mode:
        # Full RGB buffer for thumbnails
        canvas = np.zeros((size, size, 3), dtype=np.float32)
        bg_alpha = np.zeros((size, size), dtype=np.float32)
        depth_acc = np.zeros((size, size), dtype=np.float32) if return_depth else None

        ix_all = np.rint(sx).astype(np.int32)
        iy_all = np.rint(sy).astype(np.int32)
        ir_all = np.clip(np.rint(rpx).astype(np.int32), 1, 20)

        # Fast path for radius-1 subpixel splats + kernel path for r >= 2
        for i in range(len(sx)):
            x0 = int(ix_all[i])
            y0 = int(iy_all[i])
            r = int(ir_all[i])
            a = float(alp[i])
            c0, c1, c2 = float(col_f[i, 0]), float(col_f[i, 1]), float(col_f[i, 2])
            if r <= 1:
                if 0 <= x0 < size and 0 <= y0 < size:
                    inv_a = 1.0 - a
                    canvas[y0, x0, 0] = canvas[y0, x0, 0] * inv_a + c0 * a
                    canvas[y0, x0, 1] = canvas[y0, x0, 1] * inv_a + c1 * a
                    canvas[y0, x0, 2] = canvas[y0, x0, 2] * inv_a + c2 * a
                    bg_alpha[y0, x0] = bg_alpha[y0, x0] * inv_a + a
                    if depth_acc is not None:
                        depth_acc[y0, x0] = depth_acc[y0, x0] * inv_a + float(z_norm[i]) * a
                continue
            y_start = max(0, y0 - r)
            y_end = min(size, y0 + r + 1)
            x_start = max(0, x0 - r)
            x_end = min(size, x0 + r + 1)
            if y_start >= y_end or x_start >= x_end:
                continue
            k = _gauss_kernel(r)[
                (y_start - (y0 - r)) : (y_end - (y0 - r)),
                (x_start - (x0 - r)) : (x_end - (x0 - r)),
            ]
            ka = k * a
            inv_ka = 1.0 - ka
            sub = canvas[y_start:y_end, x_start:x_end]
            sub[:, :, 0] = sub[:, :, 0] * inv_ka + c0 * ka
            sub[:, :, 1] = sub[:, :, 1] * inv_ka + c1 * ka
            sub[:, :, 2] = sub[:, :, 2] * inv_ka + c2 * ka
            bg_alpha[y_start:y_end, x_start:x_end] = bg_alpha[y_start:y_end, x_start:x_end] * inv_ka + ka
            if depth_acc is not None:
                depth_acc[y_start:y_end, x_start:x_end] = (
                    depth_acc[y_start:y_end, x_start:x_end] * inv_ka + float(z_norm[i]) * ka
                )

        # Unpremultiply lightly where opaque enough for crisp edges on dark studio bg
        rgb_u8 = np.clip(canvas * 255.0, 0.0, 255.0).astype(np.uint8)
        out_img = Image.fromarray(rgb_u8, mode="RGB")
        if return_depth and depth_acc is not None:
            dep_norm = np.where(bg_alpha > 0.05, depth_acc / np.maximum(bg_alpha, 1e-4), 0.0)
            dep_u8 = np.clip(dep_norm * 255.0, 0.0, 255.0).astype(np.uint8)
            return out_img, Image.fromarray(dep_u8, mode="L")
        return out_img

    # Grayscale hologram luminance path (faster: 1 channel!)
    shader_p = get_shader(shader_mode)["params"]
    lum = 0.299 * col_f[:, 0] + 0.587 * col_f[:, 1] + 0.114 * col_f[:, 2]
    albedo_mix = float(shader_p.get("albedo_mix", 1.0))
    lum = lum * albedo_mix + 0.76 * (1.0 - albedo_mix)
    if not shader_p.get("unlit", False):
        # Gentle depth-relief shading so front features pop brighter on the diffraction grating
        depth_cue = 0.72 + 0.34 * z_norm
        lum = np.clip(lum * depth_cue, 0.04, 1.0)
    contrast = float(shader_p.get("contrast", 1.0))
    if abs(contrast - 1.0) > 1e-3:
        lum = np.clip((lum - 0.5) * contrast + 0.5, 0.0, 1.0)
    if shader_p.get("invert", False):
        lum = 1.0 - lum

    canvas_l = np.zeros((size, size), dtype=np.float32)
    alpha_buf = np.zeros((size, size), dtype=np.float32)
    depth_acc = np.zeros((size, size), dtype=np.float32) if return_depth else None

    ix_all = np.rint(sx).astype(np.int32)
    iy_all = np.rint(sy).astype(np.int32)
    ir_all = np.clip(np.rint(rpx).astype(np.int32), 1, 20)

    for i in range(len(sx)):
        x0 = int(ix_all[i])
        y0 = int(iy_all[i])
        r = int(ir_all[i])
        a = float(alp[i])
        lv = float(lum[i])
        if r <= 1:
            if 0 <= x0 < size and 0 <= y0 < size:
                inv_a = 1.0 - a
                canvas_l[y0, x0] = canvas_l[y0, x0] * inv_a + lv * a
                alpha_buf[y0, x0] = alpha_buf[y0, x0] * inv_a + a
                if depth_acc is not None:
                    depth_acc[y0, x0] = depth_acc[y0, x0] * inv_a + float(z_norm[i]) * a
            continue
        y_start = max(0, y0 - r)
        y_end = min(size, y0 + r + 1)
        x_start = max(0, x0 - r)
        x_end = min(size, x0 + r + 1)
        if y_start >= y_end or x_start >= x_end:
            continue
        k = _gauss_kernel(r)[
            (y_start - (y0 - r)) : (y_end - (y0 - r)),
            (x_start - (x0 - r)) : (x_end - (x0 - r)),
        ]
        ka = k * a
        inv_ka = 1.0 - ka
        canvas_l[y_start:y_end, x_start:x_end] = canvas_l[y_start:y_end, x_start:x_end] * inv_ka + lv * ka
        alpha_buf[y_start:y_end, x_start:x_end] = alpha_buf[y_start:y_end, x_start:x_end] * inv_ka + ka
        if depth_acc is not None:
            depth_acc[y_start:y_end, x_start:x_end] = (
                depth_acc[y_start:y_end, x_start:x_end] * inv_ka + float(z_norm[i]) * ka
            )

    gray_u8 = np.clip(canvas_l * 255.0, 0.0, 255.0).astype(np.uint8)
    out_img = Image.fromarray(gray_u8, mode="L").convert("RGB")
    if return_depth and depth_acc is not None:
        dep_norm = np.where(alpha_buf > 0.05, depth_acc / np.maximum(alpha_buf, 1e-4), 0.0)
        dep_u8 = np.clip(dep_norm * 255.0, 0.0, 255.0).astype(np.uint8)
        return out_img, Image.fromarray(dep_u8, mode="L")
    return out_img


def render_splat_thumbnail(
    cloud: GaussianSplatCloud,
    out_path: Path,
    size: int = 256,
    shader_mode: str = "standard",
) -> Path:
    """Render a crisp studio-styled RGB thumbnail for a Gaussian Splat asset."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Render on a subtle studio dark backdrop with a gentle 3/4 view matching mesh thumbnails
    fg = rasterize_splat_view(
        cloud,
        yaw_deg=18.0,
        pitch_deg=10.0,
        zoom=1.08,
        size=size,
        color_mode=True,
        shader_mode=shader_mode,
        max_raster_splats=40_000,
    )
    assert isinstance(fg, Image.Image)
    arr = np.asarray(fg, dtype=np.float32)
    # Add subtle studio radial vignette backdrop behind dark pixels
    yy, xx = np.mgrid[0:size, 0:size]
    dx = (xx - size * 0.5) / (size * 0.55)
    dy = (yy - size * 0.48) / (size * 0.55)
    vig = np.clip(1.0 - 0.55 * (dx * dx + dy * dy), 0.35, 1.0)
    bg = np.stack([16.0 * vig, 22.0 * vig, 38.0 * vig], axis=-1)
    fg_mag = np.max(arr, axis=-1, keepdims=True)
    blend = np.clip(fg_mag / 18.0, 0.0, 1.0)
    comp = np.clip(arr * blend + bg * (1.0 - blend), 0.0, 255.0).astype(np.uint8)
    Image.fromarray(comp, mode="RGB").save(out_path, "PNG")
    return out_path


def render_splat_views(
    cloud: GaussianSplatCloud,
    views: int,
    turn: float,
    yaw: float,
    pitch: float,
    zoom: float,
    out_dir: Path,
    size: int = 720,
    shader_mode: str = "standard",
    axis: str = "yaw",
    on_view: Any = None,  # called as on_view(done, total) after each view; may raise to stop
    focus_front: bool = False,
) -> list[Path]:
    """Render multi-angle hologram frames from a 3D Gaussian Splat for holostudio3d --frames.

    axis "yaw" steps around the model, left-most first; "pitch" steps from below to above at a fixed yaw (vertical
    parallax). focus_front puts the front of the model on the disc surface instead of its middle.
    """
    from mesh_render import front_pivot, model_framing, view_step

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    half = (views - 1) * 0.5
    # A few stray splats far out must not shrink the picture or pull the front forward.
    framing = model_framing(cloud.positions, percentile=99.5)
    pivot = front_pivot(cloud.positions, yaw, pitch, percentile=99.0) if focus_front else None
    for i in range(views):
        view_yaw, view_pitch = view_step(yaw, pitch, (i - half) * turn, axis)
        im = rasterize_splat_view(
            cloud,
            yaw_deg=view_yaw,
            pitch_deg=view_pitch,
            zoom=zoom,
            size=size,
            color_mode=False,
            shader_mode=shader_mode,
            framing=framing,
            pivot=pivot,
        )
        assert isinstance(im, Image.Image)
        fp = out_dir / f"splat_frame_{i:02d}.png"
        im.save(fp, "PNG")
        paths.append(fp)
        if on_view is not None:
            on_view(i + 1, views)
    release_memory("splat_render.views")
    return paths


def render_splat_depth_pair(
    cloud: GaussianSplatCloud,
    yaw: float,
    pitch: float,
    zoom: float,
    out_dir: Path,
    size: int = 720,
    shader_mode: str = "standard",
) -> tuple[Path, Path]:
    """Render center luminance image + depth map pair for holostudio3d --image --depthmap."""
    from mesh_render import model_framing

    out_dir.mkdir(parents=True, exist_ok=True)
    img, dep = rasterize_splat_view(
        cloud,
        yaw_deg=yaw,
        pitch_deg=pitch,
        zoom=zoom,
        size=size,
        color_mode=False,
        shader_mode=shader_mode,
        return_depth=True,
        framing=model_framing(cloud.positions, percentile=99.5),
    )
    img_p = out_dir / "splat_color.png"
    dep_p = out_dir / "splat_depth.png"
    img.save(img_p, "PNG")
    dep.save(dep_p, "PNG")
    release_memory("splat_render.depth_pair")
    return img_p, dep_p
