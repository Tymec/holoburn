import ctypes
import gc
import json
import math
import resource
import shutil
import subprocess
import warnings
import zipfile
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image

# Pillow refuses a picture with more than twice this many pixels: 100 megapixels, which take 400 MB once decoded.
Image.MAX_IMAGE_PIXELS = 50_000_000
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)  # between once and twice the number

_LIBC = None


def _current_rss_mb() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return float(line.split()[1]) / 1024.0
    except Exception:
        pass
    return 0.0


def release_memory(label: str = "") -> None:
    """Reclaim Python objects and return freed glibc heap arenas to the OS."""
    global _LIBC
    gc.collect()
    try:
        if _LIBC is None:
            _LIBC = ctypes.CDLL("libc.so.6")
        _LIBC.malloc_trim(0)
    except Exception:
        pass
    if label:
        peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
        cur_mb = _current_rss_mb()
        print(f"[mem] {label}: rss={cur_mb:.1f} MiB peak={peak_mb:.1f} MiB", flush=True)

try:
    from gltf_pose import detect_model_shaders, list_animations, load_posed
except ImportError:
    from app.gltf_pose import detect_model_shaders, list_animations, load_posed

MODEL_EXT_PRIORITY = (".glb", ".gltf", ".fbx", ".obj", ".splat", ".ply", ".stl", ".off")
TEXTURE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tga")
_NON_COLOR_TEX_HINTS = ("normal", "norm", "nrm", "rough", "metal", "metallic", "ao", "ambient", "bump", "height", "disp", "emissive", "opacity", "alpha", "spec", "gloss")
_COLOR_TEX_HINTS = ("basecolor", "base_color", "albedo", "diffuse", "diff", "color", "col", "tex")


# What one uploaded archive (with the archives inside it) may unpack to. A small zip can hold a huge file.
ARCHIVE_MAX_BYTES = 1024 ** 3
ARCHIVE_MAX_FILES = 5000


class ArchiveLimit:
    """Counts what is unpacked from an upload. Raises ValueError when it is too much."""

    def __init__(self) -> None:
        self.bytes_left = ARCHIVE_MAX_BYTES
        self.files_left = ARCHIVE_MAX_FILES

    def _too_big(self) -> ValueError:
        return ValueError(f"the archive is too big: it may unpack to at most {ARCHIVE_MAX_BYTES / 1024 ** 3:g} GB")

    def open(self, zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
        """The files in `zf`, after a check of the sizes it states, so most bad archives stop before anything is written."""
        members = zf.infolist()
        self.files_left -= len(members)
        if self.files_left < 0:
            raise ValueError(f"the archive holds too many files: at most {ARCHIVE_MAX_FILES} are allowed")
        files = [i for i in members if not i.is_dir()]
        if sum(i.file_size for i in files) > self.bytes_left:
            raise self._too_big()
        return files

    def copy(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path) -> None:
        """Unpack one file in pieces and count the real bytes: the stated size can be a lie."""
        with zf.open(info, "r") as src, open(target, "wb") as dst:
            while chunk := src.read(1024 * 1024):
                self.bytes_left -= len(chunk)
                if self.bytes_left < 0:
                    raise self._too_big()
                dst.write(chunk)


def _safe_extract_zip(zip_path: Path, dest_dir: Path, limit: Optional[ArchiveLimit] = None) -> list[Path]:
    limit = limit or ArchiveLimit()
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in limit.open(zf):
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            if any(p.startswith(".") or p == "__MACOSX" for p in rel.parts):
                continue
            target = (dest_root / rel).resolve()
            if not target.is_relative_to(dest_root):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            limit.copy(zf, info, target)
            extracted.append(target)
    return extracted


def _find_best_texture(root_dir: Path) -> Optional[Path]:
    candidates: list[tuple[int, int, Path]] = []
    for p in root_dir.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in TEXTURE_EXTS:
            continue
        name = p.stem.lower()
        if any(h in name for h in _NON_COLOR_TEX_HINTS):
            score = 0
        elif any(h in name for h in _COLOR_TEX_HINTS):
            score = 2
        else:
            score = 1
        if "textures" in [part.lower() for part in p.parts]:
            score += 1
        candidates.append((score, p.stat().st_size, p))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2] if candidates[0][0] > 0 else None


SCENE_EXTS = (".glb", ".gltf", ".fbx")
PART_EXTS = (".obj", ".ply", ".stl", ".off")
MERGED_MODEL_NAME = "_holoburn_merged.glb"
MAX_MERGE_PARTS = 64


def _read_zbrush_polypaint(obj_path: Path) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """ZBrush OBJs keep polypaint in '#MRGB' comments (MMRRGGBB per vertex, in 'v' order).

    Returns (positions, rgb uint8) for the raw vertices, or None when there is no polypaint.
    """
    pos: list[tuple[float, float, float]] = []
    cols: list[str] = []
    try:
        with open(obj_path, "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if line.startswith("v "):
                    parts = line.split()
                    if len(parts) >= 4:
                        pos.append((float(parts[1]), float(parts[2]), float(parts[3])))
                elif line.startswith("#MRGB "):
                    hexes = line[6:].strip()
                    cols.extend(hexes[i:i + 8] for i in range(0, len(hexes) - 7, 8))
    except (OSError, ValueError):
        return None
    if not cols or len(cols) < len(pos) or not pos:
        return None
    rgb = np.array([[int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16)] for h in cols[: len(pos)]], dtype=np.uint8)
    return np.asarray(pos, dtype=np.float32), rgb


def _apply_polypaint(mesh, obj_path: Path) -> bool:
    """Colour a loaded OBJ from ZBrush polypaint. Matched by position, so loader re-ordering is harmless."""
    pp = _read_zbrush_polypaint(obj_path)
    if pp is None:
        return False
    from scipy.spatial import cKDTree

    pos, rgb = pp
    _, idx = cKDTree(pos).query(np.asarray(mesh.vertices, dtype=np.float32), k=1)
    alpha = np.full((len(idx), 1), 255, dtype=np.uint8)
    import trimesh

    mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, vertex_colors=np.hstack([rgb[idx], alpha]))
    return True


def _load_part(path: Path):
    import trimesh

    mesh = trimesh.load(str(path), force="mesh")
    if path.suffix.lower() == ".obj" and extract_vertex_colors(mesh) is None:
        _apply_polypaint(mesh, path)
    return mesh


def _collect_parts(models: list[Path]) -> list[Path]:
    """Model files that together make one model: every file of the best part format.

    Only used when the archive has no scene file (.glb/.gltf/.fbx), e.g. ZBrush
    SubTool exports that ship one OBJ per part.
    """
    if any(p.suffix.lower() in SCENE_EXTS or p.suffix.lower() == ".splat" for p in models):
        return []
    parts = [p for p in models if p.suffix.lower() in PART_EXTS]
    if not parts:
        return []
    best = min(parts, key=lambda p: PART_EXTS.index(p.suffix.lower())).suffix.lower()
    same = sorted(p for p in parts if p.suffix.lower() == best)
    return same if len(same) > 1 else []


def merge_model_parts(parts: list[Path], out_glb: Path, strict: bool = True):
    """Load every part, keep per-part colours (texture/material/polypaint as vertex colours) and write one GLB.

    `strict` refuses (ValueError) to leave parts out: more than MAX_MERGE_PARTS, or one that cannot be read.
    """
    import trimesh

    if strict and len(parts) > MAX_MERGE_PARTS:
        raise ValueError(
            f"The archive has {len(parts)} model parts and at most {MAX_MERGE_PARTS} can be merged. "
            "Join some parts and upload it again."
        )
    meshes = []
    unreadable: list[str] = []
    for p in parts[:MAX_MERGE_PARTS]:
        try:
            m = _load_part(p)
        except Exception:
            unreadable.append(p.name)
            continue
        if hasattr(m, "faces") and len(m.faces) > 0:
            meshes.append(m)
    if strict and unreadable:
        raise ValueError(
            f"{len(unreadable)} of {len(parts)} model parts cannot be read: {', '.join(unreadable[:3])}"
        )
    if not meshes:
        raise ValueError("Archive parts contain no triangles")

    cols = [extract_vertex_colors(m) for m in meshes]
    if any(c is not None for c in cols):
        neutral = np.array([200, 200, 200], dtype=np.float32)
        for m, c in zip(meshes, cols):
            rgb = c if c is not None else np.tile(neutral, (len(m.vertices), 1))
            rgba = np.hstack([np.clip(rgb, 0, 255), np.full((len(rgb), 1), 255.0)]).astype(np.uint8)
            m.visual = trimesh.visual.ColorVisuals(mesh=m, vertex_colors=rgba)
    merged = trimesh.util.concatenate(meshes)
    out_glb.parent.mkdir(parents=True, exist_ok=True)
    merged.export(str(out_glb))
    return merged


def merge_sibling_parts(model_path: Path) -> Optional[Path]:
    """For library items imported before part merging: merge the model's sibling parts, if it has any."""
    if model_path.suffix.lower() not in PART_EXTS:
        return None
    siblings = [p for p in model_path.parent.iterdir() if p.is_file() and p.suffix.lower() in MODEL_EXT_PRIORITY]
    parts = _collect_parts(siblings)
    if not parts:
        return None
    out = model_path.parent / MERGED_MODEL_NAME
    # An old item that shows only one part is better with most of them than left as it is.
    merge_model_parts(parts, out, strict=False)
    return out


def extract_model_archive(zip_path: Path, extract_dir: Path) -> tuple[Path, Optional[Path], dict[str, Any]]:
    """Safely extract a Sketchfab or multi-file 3D model .zip archive and locate the primary model and texture.

    When the archive holds several part files and no scene file, the parts are
    merged into one GLB so every caller (preview, library, burn) sees the whole model.
    An archive that is refused (ValueError and others) leaves no `extract_dir` behind.
    """
    try:
        return _extract_model_archive(zip_path, extract_dir)
    except BaseException:
        shutil.rmtree(extract_dir, ignore_errors=True)
        raise


def _extract_model_archive(zip_path: Path, extract_dir: Path) -> tuple[Path, Optional[Path], dict[str, Any]]:
    limit = ArchiveLimit()
    extracted = _safe_extract_zip(zip_path, extract_dir, limit)

    def _find_models(root: Path) -> list[Path]:
        found: list[Path] = []
        for p in root.rglob("*"):
            if p.is_file() and p.suffix.lower() in MODEL_EXT_PRIORITY and p.name != MERGED_MODEL_NAME:
                found.append(p)
        return found

    models = _find_models(extract_dir)
    if not models:
        # Sketchfab 'Original format' archives sometimes nest a single .zip under source/
        nested_zips = [p for p in extracted if p.suffix.lower() == ".zip"]
        for nz in nested_zips[:2]:
            _safe_extract_zip(nz, nz.parent / f"{nz.stem}_unzipped", limit)
        models = _find_models(extract_dir)

    if not models:
        raise ValueError("Archive contains no supported 3D model or Gaussian Splat (.glb, .gltf, .fbx, .obj, .splat, .ply, .stl)")

    auto_tex = _find_best_texture(extract_dir)
    parts = _collect_parts(models)
    part_count = 1
    if parts:
        model_path = extract_dir / MERGED_MODEL_NAME
        merged = merge_model_parts(parts, model_path)
        part_count = len(parts)
        if extract_vertex_colors(merged) is not None:
            auto_tex = None
    else:
        prio_map = {ext: idx for idx, ext in enumerate(MODEL_EXT_PRIORITY)}
        models.sort(key=lambda p: (prio_map.get(p.suffix.lower(), 99), -p.stat().st_size))
        model_path = models[0]

    info = {
        "format": model_path.suffix.lower().lstrip("."),
        "model_relpath": str(model_path.relative_to(extract_dir)),
        "texture_relpath": str(auto_tex.relative_to(extract_dir)) if auto_tex else None,
        "file_count": len(extracted),
        "part_count": part_count,
    }
    return model_path, auto_tex, info


def convert_fbx_to_glb(fbx_path: Path, out_glb: Path) -> Path:
    proc = subprocess.run(
        ["assimp", "export", str(fbx_path), str(out_glb), "-fglb2"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0 or not out_glb.exists():
        # Fallback without explicit -fglb2 flag
        proc2 = subprocess.run(
            ["assimp", "export", str(fbx_path), str(out_glb)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc2.returncode != 0 or not out_glb.exists():
            err = (proc2.stderr or proc.stderr or proc2.stdout or "assimp export failed").strip()
            raise RuntimeError(f"FBX conversion failed: {err[:300]}")
    return out_glb


def _apply_texture_to_mesh(mesh, texture_path: Path) -> None:
    import trimesh

    with Image.open(texture_path) as tex:
        tex_rgb = tex.convert("RGBA")
    verts = np.asarray(mesh.vertices, dtype=np.float32)
    uv = getattr(getattr(mesh, "visual", None), "uv", None)
    if uv is None or len(uv) != len(verts):
        # Planar/cylindrical fallback UV from normalized bounds
        vmin = verts.min(axis=0)
        vmax = verts.max(axis=0)
        span = np.maximum(vmax - vmin, 1e-5)
        u = (verts[:, 0] - vmin[0]) / span[0]
        v = (verts[:, 1] - vmin[1]) / span[1]
        uv = np.column_stack([u, v]).astype(np.float32)
    mat = trimesh.visual.material.SimpleMaterial(image=tex_rgb)
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=mat)


def _part_texture(part) -> tuple[Optional[Image.Image], np.ndarray]:
    """(texture image or None, RGBA colour factor 0–1) of one scene part."""
    mat = getattr(getattr(part, "visual", None), "material", None)
    img = getattr(mat, "baseColorTexture", None) or getattr(mat, "image", None)
    factor = getattr(mat, "baseColorFactor", None)
    # A glTF (PBR) material without a factor is white; trimesh's main_color says grey.
    if factor is None and type(mat).__name__ != "PBRMaterial":
        factor = getattr(mat, "main_color", None)
    f = np.asarray(factor if factor is not None else (255, 255, 255, 255), dtype=np.float32).ravel()
    if f.size == 3:
        f = np.append(f, 255.0)
    if f.max() > 1.0:
        f = f / 255.0
    return img, np.clip(f[:4], 0.0, 1.0)


def _part_emissive(part, size: int, reps: tuple[int, int] = (1, 1)) -> Optional[np.ndarray]:
    """glTF emissive light of a part as an sRGB 0–255 (size, size, 3) array, or None.

    The preview has no glow pass, so emissive parts (energy balls, glowing
    trims) are baked in by adding their light to the base colour.
    """
    mat = getattr(getattr(part, "visual", None), "material", None)
    factor = getattr(mat, "emissiveFactor", None)
    if factor is None:
        return None
    factor = np.asarray(factor, dtype=np.float32).ravel()[:3]
    if factor.max() > 1.0:
        factor = factor / 255.0
    if factor.max() <= 0.0:
        return None
    tex = getattr(mat, "emissiveTexture", None)
    if tex is not None and getattr(part.visual, "uv", None) is not None:
        light = np.asarray(_tile_image(tex.convert("RGB"), size, reps, Image.LANCZOS).convert("RGB"), dtype=np.float32)
        light = light * factor[None, None, :]
    else:
        light = np.broadcast_to(_linear_to_srgb(factor) * 255.0, (size, size, 3)).astype(np.float32)
    return light if light.max() > 1.0 else None


def _drop_sky_boxes(scene) -> None:
    """Remove sky domes and backdrop boxes that enclose the rest of a scene.

    Seen from outside they hide the whole model behind one big box.
    """
    import trimesh

    boxes = []
    for node in scene.graph.nodes_geometry:
        transform, name = scene.graph[node]
        geom = scene.geometry.get(name)
        if not isinstance(geom, trimesh.Trimesh) or len(geom.vertices) == 0:
            continue
        boxes.append((node, name, len(geom.faces), trimesh.transform_points(geom.bounds, transform)))
    if len(boxes) < 2:
        return
    for node, name, faces, b in boxes:
        lo, hi = b.min(axis=0), b.max(axis=0)
        others = [o for o in boxes if o[0] != node]
        olo = np.min([o[3].min(axis=0) for o in others], axis=0)
        ohi = np.max([o[3].max(axis=0) for o in others], axis=0)
        encloses = np.all(lo <= olo + 1e-6) and np.all(hi >= ohi - 1e-6)
        named = "sky" in f"{node} {name}".lower()
        if encloses and (named or faces <= 24):
            scene.delete_geometry(name)


def _linear_to_srgb(rgb: np.ndarray) -> np.ndarray:
    """glTF colour factors are linear; images and swatches are sRGB."""
    return np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.power(rgb, 1 / 2.4) - 0.055)


def _is_sketchfab_export(path: Path) -> bool:
    """Sketchfab's glTF exporter writes vertex colours as sRGB, not linear."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(20)
            raw = fh.read(int.from_bytes(head[12:16], "little")) if head[:4] == b"glTF" else head + fh.read()
        return str(json.loads(raw)["asset"].get("generator", "")).startswith("Sketchfab")
    except Exception:
        return False


def _apply_gltf_vertex_colors(scene, srgb_colours: bool = False) -> None:
    """Turn glTF ``COLOR_0`` into real vertex colours on untextured parts.

    trimesh parks it in a side attribute of the material visual, which
    renders as plain grey and is dropped when the scene is merged.
    """
    import trimesh

    parts = list(scene.geometry.values())

    def side_colour(part):
        return getattr(part.visual, "vertex_attributes", {}).get("color")

    if not any(side_colour(p) is not None for p in parts):
        return
    for part in parts:
        mat = getattr(part.visual, "material", None)
        if not isinstance(mat, trimesh.visual.material.PBRMaterial) or mat.baseColorTexture is not None:
            continue
        colour = side_colour(part)
        if colour is None:
            rgb = np.ones((len(part.vertices), 3), dtype=np.float32)
        else:
            colour = np.asarray(colour)
            scale = np.iinfo(colour.dtype).max if colour.dtype.kind in "ui" else 1.0
            rgb = colour[:, :3].astype(np.float32) / scale
        factor = _linear_to_srgb(_part_texture(part)[1][:3])
        if not srgb_colours and colour is not None:
            rgb = _linear_to_srgb(rgb)
        rgb = np.clip(rgb * factor, 0.0, 1.0)
        part.visual = trimesh.visual.ColorVisuals(part, vertex_colors=np.round(rgb * 255).astype(np.uint8))


def _is_outline_part(part) -> bool:
    """Inverted-hull outline shells (toon models): offset copies drawn back-face only in game engines."""
    mat = getattr(getattr(part, "visual", None), "material", None)
    names = f"{part.metadata.get('name', '')} {getattr(mat, 'name', '') or ''}".lower()
    return "outline" in names or "outlione" in names


def _part_is_outline_candidate(part) -> bool:
    """Return True if a single-sided PBR part may be an unnamed inverted-hull toon outline shell."""
    import trimesh

    mat = getattr(getattr(part, "visual", None), "material", None)
    return isinstance(mat, trimesh.visual.material.PBRMaterial) and not bool(mat.doubleSided)


def _drop_inverted_hulls(named_parts: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    """Drop unnamed inverted-hull outline shells without touching real geometry.

    Toon models draw outlines with a slightly larger, inside-out, single-sided
    copy of a surface (black, brown, or colored/textured). Only single-sided PBR
    parts with negative signed volume AND >85% inward opposite-facing backing are
    dropped, and the global KD-tree check is skipped on very dense scenes (>250k
    tris) to keep preview latency and memory bounded.
    """
    import trimesh
    from scipy.spatial import cKDTree

    parts = [p for _, p in named_parts]
    total_faces = sum(len(p.faces) for p in parts)
    if total_faces == 0 or total_faces > 250_000:
        return named_parts

    cand_parts = [_part_is_outline_candidate(p) for p in parts]
    if not any(cand_parts):
        return named_parts

    labels, count = [], 0  # connected piece of every face, numbered across parts
    for is_cand, part in zip(cand_parts, parts):
        if is_cand:
            _, inverse = np.unique(np.round(part.vertices, 3), axis=0, return_inverse=True)
            faces = inverse.ravel()[part.faces]
            lab = trimesh.graph.connected_component_labels(
                trimesh.graph.face_adjacency(faces), node_count=len(faces)
            )
            labels.append(lab + count)
            count += int(lab.max()) + 1
        else:
            labels.append(np.full(len(part.faces), count, dtype=np.int64))
            count += 1
    label = np.concatenate(labels)
    tri = np.vstack([p.triangles for p in parts])
    normals = np.vstack([p.face_normals for p in parts])
    centres = tri.mean(axis=1)
    sizes = np.bincount(label, minlength=count)

    # Signed volume about each piece's own centre: negative means inside out.
    mid = np.column_stack([np.bincount(label, centres[:, k], count) for k in range(3)]) / np.maximum(sizes[:, None], 1)
    t = tri - mid[label][:, None, :]
    volume = np.bincount(label, np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])), count)
    candidate = np.repeat(cand_parts, [len(p.faces) for p in parts])
    candidate &= volume[label] < 0
    if not candidate.any():
        return named_parts

    lo = np.full((count, 3), np.inf)
    hi = np.full((count, 3), -np.inf)
    np.minimum.at(lo, label, tri.min(axis=1))
    np.maximum.at(hi, label, tri.max(axis=1))
    reach = 0.01 * np.linalg.norm(hi - lo, axis=1)

    # A shell face has an opposite-facing face of another piece right in front of its inward normal.
    idx = np.flatnonzero(candidate)
    dist, near = cKDTree(centres).query(centres[idx], k=min(16, len(centres)))
    if dist.ndim == 1:
        dist = dist[:, None]
        near = near[:, None]
    near = np.minimum(near, len(centres) - 1)
    to_near = centres[near] - centres[idx][:, None, :]
    inward = np.einsum("ikj,ij->ik", to_near, normals[idx]) > 0.0
    backed = (
        (dist < reach[label[idx]][:, None])
        & (label[near] != label[idx][:, None])
        & (np.einsum("ij,ikj->ik", normals[idx], normals[near]) < -0.5)
        & inward
    ).any(axis=1)
    share = np.bincount(label[idx], backed, count) / np.maximum(sizes, 1)
    hull = (share > 0.85)[label]

    out: list[tuple[str, Any]] = []
    start = 0
    for nm, part in named_parts:
        is_hull = hull[start : start + len(part.faces)]
        start += len(part.faces)
        if is_hull.any():
            part = part.copy()
            existing = part.metadata.get("_outline_faces")
            if isinstance(existing, np.ndarray) and len(existing) == len(part.faces):
                part.metadata["_outline_faces"] = existing | is_hull
            else:
                part.metadata["_outline_faces"] = is_hull.copy()
        out.append((nm, part))
    return out or named_parts


def _slice_submesh(mesh, face_mask: np.ndarray):
    """Extract a Trimesh subset preserving UVs/material or vertex colours without slow trimesh.split."""
    import trimesh

    sub_faces = np.asarray(mesh.faces, dtype=np.int64)[face_mask]
    used, inv = np.unique(sub_faces.reshape(-1), return_inverse=True)
    new_verts = np.asarray(mesh.vertices, dtype=np.float64)[used]
    new_faces = inv.reshape(-1, 3)
    sub = trimesh.Trimesh(vertices=new_verts, faces=new_faces, process=False)
    vis = getattr(mesh, "visual", None)
    if vis is not None:
        kind = getattr(vis, "kind", None)
        if kind == "texture" and getattr(vis, "uv", None) is not None and len(vis.uv) == len(mesh.vertices):
            sub.visual = trimesh.visual.TextureVisuals(
                uv=np.asarray(vis.uv, dtype=np.float64)[used],
                material=getattr(vis, "material", None),
            )
        elif kind == "vertex" and getattr(vis, "vertex_colors", None) is not None and len(vis.vertex_colors) == len(mesh.vertices):
            sub.visual = trimesh.visual.ColorVisuals(mesh=sub, vertex_colors=np.asarray(vis.vertex_colors)[used])
    return sub


def _fast_split_components(
    mesh, base_name: str, min_faces: int = 20, max_parts: int = 24
) -> list[tuple[str, Any]]:
    """Fast connected-component split via scipy csgraph (works up to 1.5M+ tris).

    Groups tiny stray fragments into a single 'Small Details' bucket when a
    complex model has more than ``max_parts`` disconnected pieces.
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    faces = np.asarray(mesh.faces, dtype=np.int64)
    n_verts = len(mesh.vertices)
    n_faces = len(faces)
    if n_faces < min_faces * 2 or n_verts == 0:
        return []
    # Build undirected vertex adjacency from triangle edges (fast C sparse graph)
    rows = np.concatenate([faces[:, 0], faces[:, 1], faces[:, 2]])
    cols = np.concatenate([faces[:, 1], faces[:, 2], faces[:, 0]])
    data = np.ones(len(rows), dtype=np.uint8)
    adj = coo_matrix((data, (rows, cols)), shape=(n_verts, n_verts))
    n_comp, v_labels = connected_components(adj, directed=False)
    if n_comp < 2:
        return []

    f_labels = v_labels[faces[:, 0]]
    counts = np.bincount(f_labels, minlength=n_comp)
    order = np.argsort(counts)[::-1]
    sig_thresh = max(min_faces, int(n_faces * 0.002))
    major = [int(c) for c in order if counts[c] >= sig_thresh]
    if len(major) < 2:
        # Try a looser threshold in case secondary props are smaller than 0.2%
        major = [int(c) for c in order if counts[c] >= min_faces]
    if len(major) < 2:
        return []

    if len(major) > max_parts:
        keep_ids = major[: max_parts - 1]
        keep_set = set(keep_ids)
        rem_mask = ~np.isin(f_labels, keep_ids)
    else:
        keep_ids = major
        keep_set = set(keep_ids)
        rem_mask = ~np.isin(f_labels, keep_ids)

    parts: list[tuple[str, Any]] = []
    for i, cid in enumerate(keep_ids):
        mask = f_labels == cid
        if np.any(mask):
            parts.append((f"{base_name} #{i + 1}", _slice_submesh(mesh, mask)))
    if np.any(rem_mask):
        rem_comps = int(np.sum((counts > 0) & (~np.isin(np.arange(n_comp), list(keep_set)))))
        parts.append((f"Other Details ({rem_comps})", _slice_submesh(mesh, rem_mask)))
    return parts if len(parts) >= 2 else []


def _named_scene_parts(scene, texture_overrides_factor: bool = False) -> list[tuple[str, Any]]:
    """Return [(unique_name, Trimesh), ...] for a trimesh.Scene, dropping outlines."""
    import trimesh

    raw_parts: list[tuple[str, Any]] = []
    for node_name in scene.graph.nodes_geometry:
        try:
            mat, geom_name = scene.graph[node_name]
        except Exception:
            continue
        geom = scene.geometry.get(geom_name)
        if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
            continue
        p = geom.copy()
        if mat is not None:
            p.apply_transform(mat)
        mat_name = str(getattr(getattr(p.visual, "material", None), "name", "") or "").strip()
        label = str(node_name or geom_name or mat_name or f"Object {len(raw_parts) + 1}").strip()
        if mat_name and mat_name.lower() not in label.lower() and label.lower().startswith(("mesh", "node", "geometry", "object")):
            label = f"{label} · {mat_name}"
        raw_parts.append((label, p))
    if not raw_parts:
        for idx, p in enumerate(scene.dump(concatenate=False)):
            if isinstance(p, trimesh.Trimesh) and len(p.faces) > 0:
                label = str(p.metadata.get("node") or p.metadata.get("name") or f"Object {idx + 1}").strip()
                raw_parts.append((label, p))
    if not raw_parts:
        return []
    meshes_only = [p for _, p in raw_parts]
    has_non_outline = any(not _is_outline_part(p) for p in meshes_only)
    if has_non_outline:
        tagged_parts: list[tuple[str, Any]] = []
        for nm, p in raw_parts:
            if _is_outline_part(p):
                p = p.copy()
                p.metadata["_outline_faces"] = np.ones(len(p.faces), dtype=bool)
            tagged_parts.append((nm, p))
        raw_parts = tagged_parts
    if not texture_overrides_factor and len(raw_parts) > 1:
        raw_parts = _drop_inverted_hulls(raw_parts)

    # If the model is a single mesh node with multiple disconnected objects (e.g. character + props),
    # split into connected components so the user can hide background objects.
    if len(raw_parts) == 1 and len(raw_parts[0][1].faces) <= 1_500_000:
        base_name, single = raw_parts[0]
        try:
            comps = _fast_split_components(single, base_name, min_faces=20, max_parts=24)
            if len(comps) >= 2:
                raw_parts = comps
        except Exception:
            pass

    seen: dict[str, int] = {}
    named: list[tuple[str, Any]] = []
    for nm, p in raw_parts:
        cnt = seen.get(nm, 0) + 1
        seen[nm] = cnt
        uniq = nm if cnt == 1 else f"{nm} ({cnt})"
        named.append((uniq, p))
    return named


def _paste_tile_with_gutter(atlas: Image.Image, tile_img: Image.Image, x0: int, y0: int, tile: int, gutter: int) -> None:
    """Paste a resized tile into the atlas with edge-extruded border gutters to stop mipmap bleeding."""
    inner = tile - 2 * gutter
    if inner <= 2 or gutter <= 0:
        atlas.paste(tile_img.resize((tile, tile), Image.LANCZOS), (x0, y0))
        return
    arr = np.asarray(tile_img.convert("RGBA").resize((inner, inner), Image.LANCZOS), dtype=np.uint8)
    padded = np.pad(arr, ((gutter, gutter), (gutter, gutter), (0, 0)), mode="edge")
    atlas.paste(Image.fromarray(padded, "RGBA"), (x0, y0))


def _uv_repeats(uv_raw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(shift, span) per UV axis, so that (uv - shift) / span lies in [0, 1].

    UVs inside [0, 1] give (0, 1). Outside it the texture repeats: shift is a whole number of repeats and span
    is how many of them the UVs cover.
    """
    uv = np.asarray(uv_raw, dtype=np.float64)
    shift = np.zeros(2)
    span = np.ones(2, dtype=np.int64)
    if uv.size == 0:
        return shift, span
    for axis in range(2):
        lo, hi = float(uv[:, axis].min()), float(uv[:, axis].max())
        if not (math.isfinite(lo) and math.isfinite(hi)) or (lo >= -0.02 and hi <= 1.02):
            continue
        shift[axis] = math.floor(lo + 0.02)
        span[axis] = max(1, math.ceil(hi - shift[axis] - 0.02))
    return shift, span


def _tile_image(img: Image.Image, size: int, reps: tuple[int, int], resample) -> Image.Image:
    """`img` repeated reps = (across, down) times in a (size, size) picture."""
    across, down = reps
    if across <= 1 and down <= 1:
        return img.resize((size, size), resample)
    small = img.convert("RGBA").resize((math.ceil(size / across), math.ceil(size / down)), resample)
    tiled = np.tile(np.asarray(small), (down, across, 1))
    return Image.fromarray(tiled, "RGBA").resize((size, size), resample)


def flatten_textured_scene(
    scene,
    texture_overrides_factor: bool = False,
    hidden_parts: Optional[set[str]] = None,
    named_parts: Optional[list[tuple[str, Any]]] = None,
):
    """Merge a multi-part scene into one textured mesh with our own atlas.

    trimesh's own packing (``force="mesh"``) scrambles the textures of some
    multi-material models into rainbow noise, so every unique texture gets its
    own edge-padded tile while untextured flat-color parts share a single swatch
    tile (keeping maximum resolution for real textures). Toon outline shells are
    dropped, and glTF OPAQUE materials force alpha=255 so unused PNG alpha never
    punches holes in the WebGL preview.
    """
    import trimesh

    if named_parts is None:
        named_parts = _named_scene_parts(scene, texture_overrides_factor=texture_overrides_factor)
    if hidden_parts:
        vis_parts = [p for nm, p in named_parts if nm not in hidden_parts]
        parts = vis_parts or [p for _, p in named_parts]
    else:
        parts = [p for _, p in named_parts]
    if not parts:
        return None
    info = [_part_texture(p) for p in parts]
    materials = [getattr(p.visual, "material", None) for p in parts]
    gltf_pbr = [
        not texture_overrides_factor and isinstance(m, trimesh.visual.material.PBRMaterial) for m in materials
    ]
    textured_flags = [
        img is not None and getattr(p.visual, "uv", None) is not None and len(p.visual.uv) == len(p.vertices)
        for p, (img, _) in zip(parts, info)
    ]
    if not any(textured_flags):
        has_colour = any(g and m.baseColorFactor is not None for g, m in zip(gltf_pbr, materials))
        has_vertex_colour = any(p.visual.kind in ("vertex", "face") for p in parts)
        if not has_colour or has_vertex_colour:
            return None

    # Deduplicate textured tiles and pack all flat-color swatches into a single shared tile.
    tex_tile_key_to_idx: dict[tuple[Any, ...], int] = {}
    tex_tiles: list[tuple[int, Image.Image, np.ndarray, bool, Any]] = []  # (part_idx, img, factor, is_pbr, part)
    part_slot: list[tuple[str, int]] = []  # ("tex", tile_idx) or ("swatch", swatch_idx)
    swatch_colors: list[tuple[int, int, int]] = []

    for i, (part, (img, factor), is_tex, is_pbr) in enumerate(zip(parts, info, textured_flags, gltf_pbr)):
        if is_tex and img is not None:
            mat = materials[i]
            alpha_mode = str(getattr(mat, "alphaMode", "") or "").upper() if is_pbr else ""
            em_f = getattr(mat, "emissiveFactor", None)
            em_tex = getattr(mat, "emissiveTexture", None)
            em_key = (
                tuple(round(float(x), 3) for x in np.asarray(em_f, dtype=np.float32).ravel()[:3])
                if em_f is not None
                else None,
                id(em_tex) if em_tex is not None else 0,
            )
            key = (
                id(img),
                img.size,
                tuple(round(float(x), 3) for x in factor[:4]) if not texture_overrides_factor else None,
                alpha_mode,
                em_key,
            )
            t_idx = tex_tile_key_to_idx.get(key)
            if t_idx is None:
                t_idx = len(tex_tiles)
                tex_tile_key_to_idx[key] = t_idx
                tex_tiles.append((i, img, factor, is_pbr, part))
            part_slot.append(("tex", t_idx))
        else:
            vc = extract_vertex_colors(part)
            flat = _linear_to_srgb(factor[:3]) if is_pbr else factor[:3]
            rgb = vc.mean(axis=0) if vc is not None else flat * 255.0
            glow = _part_emissive(part, 1)
            if glow is not None:
                rgb = rgb[:3] + glow[0, 0]
            swatch_colors.append(tuple(int(v) for v in np.clip(rgb, 0, 255)))
            part_slot.append(("swatch", len(swatch_colors) - 1))

    has_swatches = len(swatch_colors) > 0
    total_tiles = len(tex_tiles) + (1 if has_swatches else 0)
    cols = max(1, math.ceil(math.sqrt(total_tiles)))
    rows = max(1, math.ceil(total_tiles / cols))
    # Cap atlas at 2048px wide so RGBA/float32 texture buffers stay bounded in memory.
    max_atlas = 2048
    tile = int(min(2048, max(256, max_atlas // cols)))
    gutter = max(4, min(12, tile // 64)) if total_tiles > 1 else 0
    atlas = Image.new("RGBA", (cols * tile, rows * tile), (0, 0, 0, 255))
    any_alpha_mask = False
    inner = max(16, tile - 2 * gutter)

    # Repeating UVs (floors, fabric): the repeats are drawn into the tile, as far as it has pixels for them.
    part_uv = [
        _uv_repeats(p.visual.uv) if kind == "tex" else None for p, (kind, _) in zip(parts, part_slot)
    ]
    tile_reps = [[1, 1] for _ in tex_tiles]
    for found, (kind, idx) in zip(part_uv, part_slot):
        if kind == "tex":
            for axis in range(2):
                tile_reps[idx][axis] = max(tile_reps[idx][axis], min(int(found[1][axis]), inner // 4))

    for t_idx, (part_i, img, factor, is_pbr, part) in enumerate(tex_tiles):
        c, r = t_idx % cols, t_idx // cols
        mat = materials[part_i]
        alpha_mode = str(getattr(mat, "alphaMode", "") or "").upper() if is_pbr else ""
        keep_alpha = (alpha_mode == "MASK") if is_pbr else (img.mode in ("RGBA", "LA", "PA"))
        reps = (tile_reps[t_idx][0], tile_reps[t_idx][1])
        t = _tile_image(img, inner, reps, Image.LANCZOS).convert("RGBA")
        arr = np.asarray(t, dtype=np.float32)
        if not texture_overrides_factor and np.any(factor[:3] < 0.999):
            # A glTF factor is linear light, the texture pixels are sRGB.
            arr[..., :3] *= (_linear_to_srgb(factor[:3]) if is_pbr else factor[:3])[None, None, :]
        if keep_alpha:
            if not texture_overrides_factor and factor[3] < 0.999:
                arr[..., 3] *= factor[3]
            a_min, a_max = float(arr[..., 3].min()), float(arr[..., 3].max())
            if a_min < 128.0 and a_max > 180.0:
                any_alpha_mask = True
            else:
                arr[..., 3] = 255.0
        else:
            arr[..., 3] = 255.0
        # Bake tangent-space normalTexture relief & occlusionTexture into albedo so stone cracks/crevices
        # show up cleanly in WebGL preview, thumbnails, optimized GLBs, and burned hologram views.
        norm_tex = getattr(mat, "normalTexture", None) if is_pbr else None
        if norm_tex is not None:
            try:
                nt = np.asarray(_tile_image(norm_tex, inner, reps, Image.BILINEAR).convert("RGB"), dtype=np.float32) / 127.5 - 1.0
                nx, ny, nz = nt[..., 0], nt[..., 1], np.clip(nt[..., 2], 0.0, 1.0)
                relief = np.clip(0.55 + 0.55 * (nx * 0.45 + ny * 0.55 + nz * 0.70), 0.30, 1.38)
                cavity = 0.62 + 0.38 * nz
                arr[..., :3] *= (relief * cavity)[..., None]
                del nt, nx, ny, nz, relief, cavity
            except Exception:
                pass
        occ_tex = getattr(mat, "occlusionTexture", None) if is_pbr else None
        if occ_tex is not None:
            try:
                ao = np.asarray(_tile_image(occ_tex, inner, reps, Image.BILINEAR).convert("L"), dtype=np.float32) / 255.0
                arr[..., :3] *= (0.35 + 0.65 * ao)[..., None]
                del ao
            except Exception:
                pass
        glow = _part_emissive(part, inner, reps)
        if glow is not None:
            arr[..., :3] += glow * 1.35
        t_final = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGBA")
        _paste_tile_with_gutter(atlas, t_final, c * tile, r * tile, tile, gutter)
        del t, arr, glow, t_final

    swatch_tile_idx = len(tex_tiles)
    sw_grid = max(1, math.ceil(math.sqrt(max(1, len(swatch_colors)))))
    if has_swatches:
        sc, sr = swatch_tile_idx % cols, swatch_tile_idx // cols
        sw_img = Image.new("RGBA", (tile, tile), (200, 200, 200, 255))
        cell = max(1, tile // sw_grid)
        for s_idx, rgb in enumerate(swatch_colors):
            sx, sy = s_idx % sw_grid, s_idx // sw_grid
            box = Image.new("RGBA", (cell, cell), rgb + (255,))
            sw_img.paste(box, (sx * cell, sy * cell))
        atlas.paste(sw_img, (sc * tile, sr * tile))

    pad = (gutter + 0.5) / float(tile) if total_tiles > 1 else 0.0
    all_uv = []
    for part, (slot_kind, slot_idx) in zip(parts, part_slot):
        if slot_kind == "tex":
            c, r = slot_idx % cols, slot_idx // cols
            shift, span = part_uv[len(all_uv)]
            covered = np.maximum(span, tile_reps[slot_idx])
            uv = np.clip((np.asarray(part.visual.uv, dtype=np.float64) - shift) / covered, 0.0, 1.0)
            u = (c + pad + uv[:, 0] * (1.0 - 2.0 * pad)) / cols
            v = 1.0 - (r + pad + (1.0 - uv[:, 1]) * (1.0 - 2.0 * pad)) / rows
            all_uv.append(np.column_stack([u, v]))
        else:
            sc, sr = swatch_tile_idx % cols, swatch_tile_idx // cols
            sx, sy = slot_idx % sw_grid, slot_idx // sw_grid
            cell = max(1, tile // sw_grid)
            u_local = (sx * cell + cell * 0.5) / float(tile)
            v_local = 1.0 - (sy * cell + cell * 0.5) / float(tile)
            u_val = (sc + u_local) / cols
            v_val = 1.0 - (sr + (1.0 - v_local)) / rows
            all_uv.append(np.tile(np.array([u_val, v_val], dtype=np.float64), (len(part.vertices), 1)))

    offsets = np.cumsum([0] + [len(p.vertices) for p in parts[:-1]])
    verts = np.vstack([np.asarray(p.vertices, dtype=np.float64) for p in parts])
    faces = np.vstack([np.asarray(p.faces, dtype=np.int64) + o for p, o in zip(parts, offsets)])
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    outline_chunks = []
    any_outline = False
    for p in parts:
        of = p.metadata.get("_outline_faces") if isinstance(getattr(p, "metadata", None), dict) else None
        if isinstance(of, np.ndarray) and len(of) == len(p.faces):
            outline_chunks.append(of.astype(bool))
            if of.any():
                any_outline = True
        else:
            outline_chunks.append(np.zeros(len(p.faces), dtype=bool))
    if any_outline:
        mesh.metadata["outline_faces"] = np.concatenate(outline_chunks)
    mat = trimesh.visual.material.SimpleMaterial(image=atlas)
    mat._holoburn_alpha_mask = any_alpha_mask
    mat._holoburn_is_atlas = total_tiles > 1
    mesh.visual = trimesh.visual.TextureVisuals(uv=np.vstack(all_uv), material=mat)
    return mesh


def _merge_keeping_uvs(parts: list):
    """One mesh with every part's own UVs, for a user's texture. Parts without UVs get the planar fallback."""
    import trimesh

    verts = np.vstack([np.asarray(p.vertices, dtype=np.float64) for p in parts])
    offsets = np.cumsum([0] + [len(p.vertices) for p in parts[:-1]])
    faces = np.vstack([np.asarray(p.faces, dtype=np.int64) + o for p, o in zip(parts, offsets)])
    vmin = verts.min(axis=0)
    span = np.maximum(verts.max(axis=0) - vmin, 1e-5)
    uvs = []
    outline = []
    for p in parts:
        uv = getattr(p.visual, "uv", None)
        if uv is None or len(uv) != len(p.vertices):
            uv = ((np.asarray(p.vertices, dtype=np.float64) - vmin) / span)[:, :2]
        uvs.append(np.asarray(uv, dtype=np.float64))
        of = p.metadata.get("_outline_faces") if isinstance(getattr(p, "metadata", None), dict) else None
        outline.append(of.astype(bool) if isinstance(of, np.ndarray) and len(of) == len(p.faces)
                       else np.zeros(len(p.faces), dtype=bool))
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    if any(o.any() for o in outline):
        mesh.metadata["outline_faces"] = np.concatenate(outline)
    mesh.visual = trimesh.visual.TextureVisuals(uv=np.vstack(uvs))
    return mesh


def _build_flattened_from_loaded(
    loaded,
    path: Path,
    from_fbx: bool = False,
    hidden_parts: Optional[set[str]] = None,
    keep_uvs: bool = False,
) -> tuple[Any, list[dict[str, Any]]]:
    """Flatten an already-loaded trimesh Scene/Trimesh and return (mesh, parts_summary)."""
    import trimesh

    parts_summary: list[dict[str, Any]] = []
    if isinstance(loaded, trimesh.Scene):
        _drop_sky_boxes(loaded)
        _apply_gltf_vertex_colors(loaded, srgb_colours=_is_sketchfab_export(path))
        named = _named_scene_parts(loaded, texture_overrides_factor=from_fbx)
        for nm, p in named:
            parts_summary.append({"id": nm, "name": nm, "faces": int(len(p.faces))})
        if keep_uvs and named:
            # An atlas would replace the UVs that the user's texture is drawn for.
            vis = [p for nm, p in named if not hidden_parts or nm not in hidden_parts]
            return _merge_keeping_uvs(vis or [p for _, p in named]), parts_summary
        try:
            flat = flatten_textured_scene(
                loaded,
                texture_overrides_factor=from_fbx,
                hidden_parts=hidden_parts,
                named_parts=named,
            )
        except Exception as exc:
            print(f"[mesh] own texture atlas failed, using trimesh's: {exc}", flush=True)
            flat = None
        if flat is not None:
            return flat, parts_summary
        if hidden_parts:
            vis = [p for nm, p in named if nm not in hidden_parts]
            if vis:
                return trimesh.util.concatenate(vis), parts_summary
        mesh = loaded.to_mesh() if hasattr(loaded, "to_mesh") else loaded.dump(concatenate=True)
        return mesh, parts_summary

    if isinstance(loaded, trimesh.Trimesh):
        if len(loaded.faces) <= 1_500_000:
            try:
                comps = _fast_split_components(loaded, "Object", min_faces=20, max_parts=24)
            except Exception:
                comps = []
            if len(comps) >= 2:
                for nm, c in comps:
                    parts_summary.append({"id": nm, "name": nm, "faces": int(len(c.faces))})
                if hidden_parts:
                    vis = [c for nm, c in comps if nm not in hidden_parts]
                    if vis:
                        merge = _merge_keeping_uvs if keep_uvs else trimesh.util.concatenate
                        return merge(vis), parts_summary
        if not parts_summary and len(loaded.faces) > 0:
            parts_summary.append({"id": "Object #1", "name": "Object #1", "faces": int(len(loaded.faces))})
    return loaded, parts_summary


def _load_flattened(
    path: Path,
    from_fbx: bool = False,
    pose_index: int = 0,
    pose_time: Optional[float] = None,
    hidden_parts: Optional[set[str]] = None,
    keep_uvs: bool = False,
):
    """Load a model as one mesh, merging multi-part textured scenes with our own atlas."""
    loaded = load_posed(path, anim_index=pose_index, anim_time=pose_time)
    mesh, _ = _build_flattened_from_loaded(
        loaded, path, from_fbx=from_fbx, hidden_parts=hidden_parts, keep_uvs=keep_uvs
    )
    return mesh


def normalize_crop_box(raw: Any) -> Optional[dict[str, float]]:
    """Validate and normalize a 3D bounding crop box (0..1 per axis).

    Returns None when the box covers the full uncropped mesh so callers can
    skip clipping and keep fast-path checks simple.
    """
    if not isinstance(raw, dict):
        return None
    out: dict[str, float] = {}
    for axis in ("x", "y", "z"):
        try:
            lo = float(raw.get(f"{axis}_min", 0.0))
        except (TypeError, ValueError):
            lo = 0.0
        try:
            hi = float(raw.get(f"{axis}_max", 1.0))
        except (TypeError, ValueError):
            hi = 1.0
        if not math.isfinite(lo):
            lo = 0.0
        if not math.isfinite(hi):
            hi = 1.0
        lo = max(0.0, min(1.0, lo))
        hi = max(0.0, min(1.0, hi))
        if hi < lo:
            lo, hi = hi, lo
        if hi - lo < 0.02:
            mid = 0.5 * (lo + hi)
            lo = max(0.0, min(0.98, mid - 0.01))
            hi = min(1.0, lo + 0.02)
            lo = max(0.0, hi - 0.02)
        out[f"{axis}_min"] = round(lo, 4)
        out[f"{axis}_max"] = round(hi, 4)
    if (
        out["x_min"] <= 1e-4
        and out["y_min"] <= 1e-4
        and out["z_min"] <= 1e-4
        and out["x_max"] >= 1.0 - 1e-4
        and out["y_max"] >= 1.0 - 1e-4
        and out["z_max"] >= 1.0 - 1e-4
    ):
        return None
    return out


def _front_rot_matrix(front_yaw: float = 0.0, front_pitch: float = 0.0, front_roll: float = 0.0) -> np.ndarray:
    """Return 3x3 rotation matrix R = Rz(roll) @ Rx(pitch) @ Ry(yaw)."""
    ry = math.radians(float(front_yaw or 0.0))
    rp = math.radians(float(front_pitch or 0.0))
    rr = math.radians(float(front_roll or 0.0))
    cy, sy = math.cos(ry), math.sin(ry)
    cp, sp = math.cos(rp), math.sin(rp)
    cr, sr = math.cos(rr), math.sin(rr)
    return np.array(
        [
            [cr * cy - sr * sy * sp, -sr * cp, cr * sy + sr * cy * sp],
            [sr * cy + cr * sy * sp, cr * cp, sr * sy - cr * cy * sp],
            [-sy * cp, sp, cy * cp],
        ],
        dtype=np.float64,
    )


def _euler_from_front_matrix(R: np.ndarray) -> tuple[float, float, float]:
    """Extract (yaw_deg, pitch_deg, roll_deg) from R = Rz(roll) @ Rx(pitch) @ Ry(yaw)."""
    sp = max(-1.0, min(1.0, float(R[2, 1])))
    pitch = math.asin(sp)
    cp = math.cos(pitch)
    if abs(cp) > 1e-5:
        yaw = math.atan2(-float(R[2, 0]), float(R[2, 2]))
        roll = math.atan2(-float(R[0, 1]), float(R[1, 1]))
    else:
        roll = 0.0
        yaw = math.atan2(float(R[0, 2]), float(R[0, 0]))
    yaw_deg = math.degrees(yaw) % 360.0
    if yaw_deg > 180.0:
        yaw_deg -= 360.0
    pitch_deg = max(-90.0, min(90.0, math.degrees(pitch)))
    roll_deg = math.degrees(roll) % 360.0
    if roll_deg > 180.0:
        roll_deg -= 360.0
    return round(yaw_deg, 2), round(pitch_deg, 2), round(roll_deg, 2)


def _apply_front_orientation(
    mesh,
    front_yaw: float = 0.0,
    front_pitch: float = 0.0,
    front_roll: float = 0.0,
) -> None:
    """Rotate mesh vertices around its bounding center so the chosen front faces +Z and floor is level."""
    fy = float(front_yaw or 0.0)
    fp = float(front_pitch or 0.0)
    fr = float(front_roll or 0.0)
    if abs(fy) < 1e-4 and abs(fp) < 1e-4 and abs(fr) < 1e-4:
        return
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(verts) == 0:
        return
    ctr = (verts.min(axis=0) + verts.max(axis=0)) * 0.5
    v = verts - ctr
    if abs(fy) >= 1e-4:
        ry = math.radians(fy)
        cy, sy = math.cos(ry), math.sin(ry)
        x = v[:, 0] * cy + v[:, 2] * sy
        z = -v[:, 0] * sy + v[:, 2] * cy
        v[:, 0], v[:, 2] = x, z
    if abs(fp) >= 1e-4:
        rp = math.radians(fp)
        cp, sp = math.cos(rp), math.sin(rp)
        y = v[:, 1] * cp - v[:, 2] * sp
        z = v[:, 1] * sp + v[:, 2] * cp
        v[:, 1], v[:, 2] = y, z
    if abs(fr) >= 1e-4:
        rr = math.radians(fr)
        cr, sr = math.cos(rr), math.sin(rr)
        x = v[:, 0] * cr - v[:, 1] * sr
        y = v[:, 0] * sr + v[:, 1] * cr
        v[:, 0], v[:, 1] = x, y
    mesh.vertices = v + ctr


def _clip_triangles_halfspace(
    verts: np.ndarray,
    faces: np.ndarray,
    axis: int,
    bound: float,
    keep_greater: bool,
    uvs: Optional[np.ndarray] = None,
    vcolors: Optional[np.ndarray] = None,
    outline_mask: Optional[np.ndarray] = None,
) -> tuple[np.ndarray, np.ndarray, Optional[np.ndarray], Optional[np.ndarray], Optional[np.ndarray]]:
    """Exact vectorized Sutherland-Hodgman clipping of triangles against one axis-aligned plane.

    Preserves winding order, UVs, vertex colors, and outline face tags while cleanly
    splitting straddling triangles along the exact cut plane.
    """
    if len(faces) == 0:
        return verts, faces, uvs, vcolors, outline_mask

    d = (verts[:, axis] - bound) if keep_greater else (bound - verts[:, axis])
    f0, f1, f2 = faces[:, 0], faces[:, 1], faces[:, 2]
    in0 = d[f0] >= -1e-7
    in1 = d[f1] >= -1e-7
    in2 = d[f2] >= -1e-7
    n_in = in0.astype(np.int8) + in1.astype(np.int8) + in2.astype(np.int8)

    if np.all(n_in == 3):
        return verts, faces, uvs, vcolors, outline_mask

    m3 = n_in == 3
    m1 = n_in == 1
    m2 = n_in == 2

    face_chunks: list[np.ndarray] = []
    outline_chunks: list[np.ndarray] = []
    new_v_chunks: list[np.ndarray] = [verts]
    new_uv_chunks: list[np.ndarray] = [uvs] if uvs is not None else []
    new_vc_chunks: list[np.ndarray] = [vcolors] if vcolors is not None else []
    next_vi = len(verts)

    if np.any(m3):
        face_chunks.append(faces[m3])
        if outline_mask is not None:
            outline_chunks.append(outline_mask[m3])

    def _lerp_edges(ia: np.ndarray, ib: np.ndarray) -> np.ndarray:
        nonlocal next_vi
        da = d[ia]
        db = d[ib]
        denom = da - db
        t = np.where(np.abs(denom) > 1e-12, da / np.where(np.abs(denom) > 1e-12, denom, 1.0), 0.5)
        t = np.clip(t, 0.0, 1.0)[:, None]
        vp = verts[ia] + (verts[ib] - verts[ia]) * t
        vp[:, axis] = bound
        new_v_chunks.append(vp)
        if uvs is not None:
            new_uv_chunks.append(uvs[ia] + (uvs[ib] - uvs[ia]) * t)
        if vcolors is not None:
            new_vc_chunks.append(vcolors[ia] + (vcolors[ib] - vcolors[ia]) * t)
        ids = np.arange(next_vi, next_vi + len(ia), dtype=np.int64)
        next_vi += len(ia)
        return ids

    if np.any(m1):
        sub_f = faces[m1]
        s0, s1 = in0[m1], in1[m1]
        # Cyclically rotate so vertex a is the single inside vertex (even permutation keeps winding).
        a = np.where(s0, sub_f[:, 0], np.where(s1, sub_f[:, 1], sub_f[:, 2]))
        b = np.where(s0, sub_f[:, 1], np.where(s1, sub_f[:, 2], sub_f[:, 0]))
        c = np.where(s0, sub_f[:, 2], np.where(s1, sub_f[:, 0], sub_f[:, 1]))
        p_ab = _lerp_edges(a, b)
        p_ac = _lerp_edges(a, c)
        face_chunks.append(np.column_stack([a, p_ab, p_ac]))
        if outline_mask is not None:
            outline_chunks.append(outline_mask[m1])

    if np.any(m2):
        sub_f = faces[m2]
        s0, s1, s2 = in0[m2], in1[m2], in2[m2]
        # Cyclically rotate so vertex c is the single outside vertex (even permutation keeps winding).
        a = np.where(~s2, sub_f[:, 0], np.where(~s0, sub_f[:, 1], sub_f[:, 2]))
        b = np.where(~s2, sub_f[:, 1], np.where(~s0, sub_f[:, 2], sub_f[:, 0]))
        c = np.where(~s2, sub_f[:, 2], np.where(~s0, sub_f[:, 0], sub_f[:, 1]))
        p_ac = _lerp_edges(a, c)
        p_bc = _lerp_edges(b, c)
        face_chunks.append(np.column_stack([a, b, p_bc]))
        face_chunks.append(np.column_stack([a, p_bc, p_ac]))
        if outline_mask is not None:
            om = outline_mask[m2]
            outline_chunks.append(om)
            outline_chunks.append(om)

    if not face_chunks:
        return (
            verts[:0],
            np.zeros((0, 3), dtype=np.int64),
            uvs[:0] if uvs is not None else None,
            vcolors[:0] if vcolors is not None else None,
            np.zeros((0,), dtype=bool) if outline_mask is not None else None,
        )

    out_v = np.vstack(new_v_chunks)
    out_f = np.vstack(face_chunks)
    out_uv = np.vstack(new_uv_chunks) if uvs is not None else None
    out_vc = np.vstack(new_vc_chunks) if vcolors is not None else None
    out_om = np.concatenate(outline_chunks) if outline_mask is not None else None
    return out_v, out_f, out_uv, out_vc, out_om


def apply_crop_box(mesh, crop_box: Optional[dict[str, float]] = None):
    """Clip a mesh cleanly to the normalized 0..1 bounding crop box (preserving UVs & colors)."""
    box = normalize_crop_box(crop_box)
    if box is None:
        return mesh
    import trimesh

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(verts) == 0 or len(faces) == 0:
        return mesh

    vmin = verts.min(axis=0)
    vmax = verts.max(axis=0)
    span = vmax - vmin

    vis = getattr(mesh, "visual", None)
    vis_kind = getattr(vis, "kind", None) if vis is not None else None
    uvs = None
    material = None
    vcolors = None
    if vis_kind == "texture" and getattr(vis, "uv", None) is not None and len(vis.uv) == len(verts):
        uvs = np.asarray(vis.uv, dtype=np.float64)
        material = getattr(vis, "material", None)
    elif vis_kind == "vertex" and getattr(vis, "vertex_colors", None) is not None and len(vis.vertex_colors) == len(verts):
        vcolors = np.asarray(vis.vertex_colors, dtype=np.float64)

    outline_mask = None
    raw_of = getattr(mesh, "metadata", {}).get("outline_faces") if isinstance(getattr(mesh, "metadata", None), dict) else None
    if isinstance(raw_of, np.ndarray) and len(raw_of) == len(faces):
        outline_mask = raw_of.astype(bool)

    planes: list[tuple[int, float, bool]] = []
    for ax, key in enumerate(("x", "y", "z")):
        if span[ax] <= 1e-9:
            continue
        lo = box[f"{key}_min"]
        hi = box[f"{key}_max"]
        if lo > 1e-4:
            planes.append((ax, float(vmin[ax] + lo * span[ax]), True))
        if hi < 1.0 - 1e-4:
            planes.append((ax, float(vmin[ax] + hi * span[ax]), False))

    if not planes:
        return mesh

    cur_v, cur_f, cur_uv, cur_vc, cur_om = verts, faces, uvs, vcolors, outline_mask
    for ax, bound, keep_gt in planes:
        nv, nf, nuv, nvc, nom = _clip_triangles_halfspace(
            cur_v, cur_f, ax, bound, keep_gt, uvs=cur_uv, vcolors=cur_vc, outline_mask=cur_om
        )
        if len(nf) == 0:
            # Guard against cropping away 100% of geometry (keep last valid state).
            break
        cur_v, cur_f, cur_uv, cur_vc, cur_om = nv, nf, nuv, nvc, nom

    if len(cur_f) == 0:
        return mesh

    # Compact unused vertices & drop degenerate triangles produced right on cut seams.
    used, inv = np.unique(cur_f.reshape(-1), return_inverse=True)
    comp_v = cur_v[used]
    comp_f = inv.reshape(-1, 3)
    valid_f = (comp_f[:, 0] != comp_f[:, 1]) & (comp_f[:, 1] != comp_f[:, 2]) & (comp_f[:, 0] != comp_f[:, 2])
    if not np.any(valid_f):
        return mesh
    comp_f = comp_f[valid_f]
    if cur_om is not None:
        cur_om = cur_om[valid_f]

    out = trimesh.Trimesh(vertices=comp_v, faces=comp_f, process=False)
    if cur_uv is not None and material is not None:
        out.visual = trimesh.visual.TextureVisuals(uv=cur_uv[used], material=material)
    elif cur_vc is not None:
        rgba = np.clip(np.round(cur_vc[used]), 0, 255).astype(np.uint8)
        out.visual = trimesh.visual.ColorVisuals(mesh=out, vertex_colors=rgba)
    if cur_om is not None and cur_om.any():
        out.metadata["outline_faces"] = cur_om
    return out


def estimate_floor_straighten(
    mesh,
    current_yaw: float = 0.0,
    current_pitch: float = 0.0,
    current_roll: float = 0.0,
) -> dict[str, Any]:
    """Estimate pitch/roll correction to level a tilted base/floor plane to horizontal XZ.

    Expects ``mesh`` to already have (current_yaw, current_pitch, current_roll) applied.
    """
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(verts) < 3 or len(faces) == 0:
        return {
            "found": False,
            "front_yaw": round(float(current_yaw), 2),
            "front_pitch": round(float(current_pitch), 2),
            "front_roll": round(float(current_roll), 2),
            "corrected_deg": 0.0,
        }

    ymin = float(verts[:, 1].min())
    ymax = float(verts[:, 1].max())
    yspan = max(ymax - ymin, 1e-6)

    v0, v1, v2 = verts[faces[:, 0]], verts[faces[:, 1]], verts[faces[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    dbl_area = np.linalg.norm(cross, axis=1)
    valid = dbl_area > 1e-10
    n_floor: Optional[np.ndarray] = None

    if np.any(valid):
        fn = cross[valid] / dbl_area[valid, None]
        cent_y = (v0[valid, 1] + v1[valid, 1] + v2[valid, 1]) / 3.0
        areas = 0.5 * dbl_area[valid]
        y_thresh = ymin + 0.18 * yspan
        # Prefer downward-pointing faces near the base of the model.
        base_mask = (cent_y <= y_thresh) & (fn[:, 1] < -0.55)
        if int(np.sum(base_mask)) >= 6 and float(areas[base_mask].sum()) > 1e-10:
            avg = (fn[base_mask] * areas[base_mask, None]).sum(axis=0)
            norm = float(np.linalg.norm(avg))
            if norm > 1e-8:
                cand = avg / norm
                if cand[1] < -0.55:
                    n_floor = cand

    if n_floor is None:
        # Fallback: PCA plane fit over vertices in the bottom 12% slice.
        low_pts = verts[verts[:, 1] <= ymin + 0.12 * yspan]
        if len(low_pts) >= 12:
            centered = low_pts - low_pts.mean(axis=0)
            try:
                _, _, vh = np.linalg.svd(centered, full_matrices=False)
                cand = vh[-1]
                if cand[1] > 0:
                    cand = -cand
                if cand[1] < -0.55:
                    n_floor = cand / float(np.linalg.norm(cand))
            except Exception:
                n_floor = None

    if n_floor is None:
        return {
            "found": False,
            "front_yaw": round(float(current_yaw), 2),
            "front_pitch": round(float(current_pitch), 2),
            "front_roll": round(float(current_roll), 2),
            "corrected_deg": 0.0,
        }

    target = np.array([0.0, -1.0, 0.0], dtype=np.float64)
    c = max(-1.0, min(1.0, float(np.dot(n_floor, target))))
    tilt_deg = math.degrees(math.acos(c))
    axis = np.cross(n_floor, target)
    s = float(np.linalg.norm(axis))
    if s < 1e-6 or tilt_deg < 0.05:
        return {
            "found": True,
            "front_yaw": round(float(current_yaw), 2),
            "front_pitch": round(float(current_pitch), 2),
            "front_roll": round(float(current_roll), 2),
            "corrected_deg": round(tilt_deg, 2),
        }

    u = axis / s
    K = np.array(
        [
            [0.0, -u[2], u[1]],
            [u[2], 0.0, -u[0]],
            [-u[1], u[0], 0.0],
        ],
        dtype=np.float64,
    )
    R_level = np.eye(3, dtype=np.float64) + s * K + (1.0 - c) * (K @ K)
    R_cur = _front_rot_matrix(current_yaw, current_pitch, current_roll)
    R_new = R_level @ R_cur
    ny, npitch, nroll = _euler_from_front_matrix(R_new)
    return {
        "found": True,
        "front_yaw": ny,
        "front_pitch": npitch,
        "front_roll": nroll,
        "corrected_deg": round(tilt_deg, 2),
    }


def load_mesh_and_structure(
    model_path: Path,
    texture_path: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    auto_texture_path: Optional[Path] = None,
    pose_index: int = 0,
    pose_time: Optional[float] = None,
    hidden_parts: Optional[set[str]] = None,
    front_yaw: float = 0.0,
    front_pitch: float = 0.0,
    front_roll: float = 0.0,
    crop_box: Optional[dict[str, float]] = None,
) -> tuple[Any, dict[str, Any]]:
    """Load a model once and return both the flattened mesh and its structure metadata."""
    target = model_path
    from_fbx = model_path.suffix.lower() == ".fbx"
    if from_fbx:
        out_dir = work_dir or model_path.parent
        target = convert_fbx_to_glb(model_path, out_dir / f"{model_path.stem}_converted.glb")

    animations = list_animations(target) if target.suffix.lower() == ".glb" else []
    shaders = detect_model_shaders(target) if target.suffix.lower() in (".glb", ".gltf") else []
    loaded = load_posed(target, anim_index=pose_index, anim_time=pose_time)
    mesh, parts = _build_flattened_from_loaded(
        loaded, target, from_fbx=from_fbx, hidden_parts=hidden_parts,
        keep_uvs=texture_path is not None and texture_path.exists(),
    )

    if target.suffix.lower() == ".obj" and extract_vertex_colors(mesh) is None:
        _apply_polypaint(mesh, target)
    if not hasattr(mesh, "vertices") or len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise ValueError("Model contains no triangles")
    if texture_path is not None and texture_path.exists():
        _apply_texture_to_mesh(mesh, texture_path)
    elif auto_texture_path is not None and auto_texture_path.exists() and extract_vertex_colors(mesh) is None:
        _apply_texture_to_mesh(mesh, auto_texture_path)
    _apply_front_orientation(mesh, front_yaw=front_yaw, front_pitch=front_pitch, front_roll=front_roll)
    if crop_box is not None:
        mesh = apply_crop_box(mesh, crop_box)
    return mesh, {"animations": animations, "parts": parts, "shaders": shaders}


def inspect_model_structure(
    model_path: Path,
    work_dir: Optional[Path] = None,
    pose_index: int = 0,
    pose_time: Optional[float] = None,
) -> dict[str, Any]:
    """Return available GLB animations, model-detected shaders, and selectable scene object parts."""
    _, struct = load_mesh_and_structure(
        model_path,
        work_dir=work_dir,
        pose_index=pose_index,
        pose_time=pose_time,
    )
    return struct


def load_mesh_with_texture(
    model_path: Path,
    texture_path: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    auto_texture_path: Optional[Path] = None,
    pose_index: int = 0,
    pose_time: Optional[float] = None,
    hidden_parts: Optional[set[str]] = None,
    front_yaw: float = 0.0,
    front_pitch: float = 0.0,
    front_roll: float = 0.0,
    crop_box: Optional[dict[str, float]] = None,
):
    import trimesh

    target = model_path
    if model_path.suffix.lower() == ".fbx":
        out_dir = work_dir or model_path.parent
        out_glb = out_dir / f"{model_path.stem}_converted.glb"
        target = convert_fbx_to_glb(model_path, out_glb)

    mesh = _load_flattened(
        target,
        from_fbx=model_path.suffix.lower() == ".fbx",
        pose_index=pose_index,
        pose_time=pose_time,
        hidden_parts=hidden_parts,
        keep_uvs=texture_path is not None and texture_path.exists(),
    )
    if target.suffix.lower() == ".obj" and extract_vertex_colors(mesh) is None:
        _apply_polypaint(mesh, target)
    if not hasattr(mesh, "vertices") or len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise ValueError("Model contains no triangles")
    if texture_path is not None and texture_path.exists():
        _apply_texture_to_mesh(mesh, texture_path)
    elif auto_texture_path is not None and auto_texture_path.exists() and extract_vertex_colors(mesh) is None:
        _apply_texture_to_mesh(mesh, auto_texture_path)
    _apply_front_orientation(mesh, front_yaw=front_yaw, front_pitch=front_pitch, front_roll=front_roll)
    if crop_box is not None:
        mesh = apply_crop_box(mesh, crop_box)
    return mesh


def extract_vertex_colors(mesh) -> Optional[np.ndarray]:
    try:
        vis = getattr(mesh, "visual", None)
        if vis is None or getattr(vis, "kind", None) is None:
            # trimesh reports a default grey for meshes with no colour at all
            return None
        if getattr(vis, "kind", None) == "texture" and hasattr(vis, "to_color"):
            c_vis = vis.to_color()
            vc = np.asarray(getattr(c_vis, "vertex_colors", None))
        else:
            vc = np.asarray(getattr(vis, "vertex_colors", None))
        if vc is not None and vc.ndim == 2 and len(vc) == len(mesh.vertices) and vc.shape[1] >= 3:
            return vc[:, :3].astype(np.float32)
    except Exception:
        return None
    return None


def model_framing(points: np.ndarray, percentile: float = 100.0) -> float:
    """Picture widths per model unit: the model's bounding sphere fills the picture, as in the engine's own
    model renderer, so a model burns at the same size whichever of the two draws it."""
    pts = np.asarray(points, dtype=np.float32)
    radius = float(np.percentile(np.sqrt((pts**2).sum(axis=1)), percentile)) if len(pts) else 0.0
    return 1.0 / (2.04 * (radius or 0.5))


def view_step(yaw: float, pitch: float, step: float, axis: str) -> tuple[float, float]:
    """The model's (yaw, pitch) for a view `step` degrees along the sweep. View 1 comes first from the left eye's
    side, which is the model turned the other way; with vertical parallax it is seen from below."""
    return (yaw, pitch + step) if axis == "pitch" else (yaw - step, pitch)


def front_pivot(points: np.ndarray, yaw: float, pitch: float, percentile: float = 100.0) -> tuple[float, float, float]:
    """The model-space point straight ahead at the depth of the model's nearest part, seen at (yaw, pitch).
    Keeping it still between views puts the front of the model on the disc surface."""
    y, p = math.radians(yaw), math.radians(pitch)
    pts = np.asarray(points, dtype=np.float32)
    depth = pts[:, 1] * math.sin(p) + (-pts[:, 0] * math.sin(y) + pts[:, 2] * math.cos(y)) * math.cos(p)
    d = float(np.percentile(depth, percentile))
    return (-d * math.cos(p) * math.sin(y), d * math.sin(p), d * math.cos(p) * math.cos(y))


def _rasterize_view(
    verts: np.ndarray,
    faces: np.ndarray,
    vnormals: np.ndarray,
    vcolors: Optional[np.ndarray],
    yaw_deg: float,
    pitch_deg: float,
    zoom: float,
    size: int = 720,
    shader_mode: str = "standard",
    framing: float = 0.42,  # picture widths per model unit
    pivot: Optional[tuple[float, float, float]] = None,  # model-space point that stays in the middle
) -> Image.Image:
    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)
    cyaw, syaw = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)

    x = verts[:, 0]
    y = verts[:, 1]
    z = verts[:, 2]
    x1 = x * cyaw + z * syaw
    z1 = -x * syaw + z * cyaw
    y2 = y * cp - z1 * sp
    z2 = y * sp + z1 * cp

    nx1 = vnormals[:, 0] * cyaw + vnormals[:, 2] * syaw
    nz1 = -vnormals[:, 0] * syaw + vnormals[:, 2] * cyaw
    ny2 = vnormals[:, 1] * cp - nz1 * sp
    nz2 = vnormals[:, 1] * sp + nz1 * cp

    scale = size * framing * max(0.2, zoom)
    cx = size * 0.5
    cy = size * 0.5
    if pivot is not None:
        px, py, pz = pivot
        cx -= (px * cyaw + pz * syaw) * scale
        cy += (py * cp - (-px * syaw + pz * cyaw) * sp) * scale
    sx = cx + x1 * scale
    sy = cy - y2 * scale

    # Triangle coordinates
    f0, f1, f2 = faces[:, 0], faces[:, 1], faces[:, 2]
    ax, ay, az = sx[f0], sy[f0], z2[f0]
    bx, by, bz = sx[f1], sy[f1], z2[f1]
    cxp, cyp, cz = sx[f2], sy[f2], z2[f2]

    # Screen-space signed area (keep front-facing or double-sided)
    area = (bx - ax) * (cyp - ay) - (by - ay) * (cxp - ax)
    valid = np.abs(area) > 0.25
    ax, ay, az = ax[valid], ay[valid], az[valid]
    bx, by, bz = bx[valid], by[valid], bz[valid]
    cxp, cyp, cz = cxp[valid], cyp[valid], cz[valid]
    area = area[valid]

    # Per-face lighting from smooth vertex normals
    from shaders import get_shader

    shader_p = get_shader(shader_mode)["params"]
    fnx = (nx1[f0[valid]] + nx1[f1[valid]] + nx1[f2[valid]]) / 3.0
    fny = (ny2[f0[valid]] + ny2[f1[valid]] + ny2[f2[valid]]) / 3.0
    fnz = (nz2[f0[valid]] + nz2[f1[valid]] + nz2[f2[valid]]) / 3.0
    nlen = np.maximum(np.sqrt(fnx * fnx + fny * fny + fnz * fnz), 1e-6)
    fnx /= nlen
    fny /= nlen
    fnz /= nlen
    ndotl = np.abs(fnx * 0.42 + fny * 0.48 + fnz * 0.77)
    fill_l = np.clip(np.abs(fnx * -0.52 + fny * 0.18 + fnz * 0.83), 0.0, 1.0)
    # Blinn-Phong half-vector specular (key + view +Z) for metallic/armor highlights in hologram views
    spec_h = np.abs(fnx * 0.22 + fny * 0.25 + fnz * 0.94)
    spec = np.power(np.clip(spec_h, 0.0, 1.0), float(shader_p["spec_power"])) * float(shader_p["spec_strength"])
    rim = np.power(np.clip(1.0 - np.abs(fnz), 0.0, 1.0), float(shader_p["rim_power"])) * float(shader_p["rim_strength"])

    if shader_p["unlit"]:
        shade = np.ones_like(ndotl)
    else:
        kd = np.power(np.clip(ndotl, 0.0, 1.0), float(shader_p["diffuse_gamma"]))
        cel_steps = int(shader_p["cel_steps"])
        if cel_steps >= 2:
            kd = np.floor(kd * cel_steps + 0.35) / float(cel_steps)
            kd = np.clip(kd, 0.0, 1.0)
        shade = float(shader_p["ambient"]) + float(shader_p["diffuse"]) * kd + float(shader_p["fill"]) * fill_l + spec + rim
        ow = float(shader_p["outline_width"])
        if ow > 0.01:
            outline = np.where(np.abs(fnz) < ow, 0.14, 1.0)
            shade = shade * outline
        shade = np.clip(shade, 0.02, 1.45)

    albedo_mix = float(shader_p["albedo_mix"])
    if vcolors is not None and albedo_mix > 0.001:
        fc = (vcolors[f0[valid]] + vcolors[f1[valid]] + vcolors[f2[valid]]) / (3.0 * 255.0)
        lum = 0.299 * fc[:, 0] + 0.587 * fc[:, 1] + 0.114 * fc[:, 2]
        lum = lum * albedo_mix + 0.78 * (1.0 - albedo_mix)
        if shader_p["unlit"]:
            val_f = np.clip(lum, 0.0, 1.0)
        else:
            val_f = np.clip((0.30 + 0.70 * shade) * (0.20 + 0.90 * lum), 0.0, 1.0)
    else:
        val_f = np.clip(shade, 0.0, 1.0)

    contrast = float(shader_p["contrast"])
    if abs(contrast - 1.0) > 1e-3:
        val_f = np.clip((val_f - 0.5) * contrast + 0.5, 0.0, 1.0)
    if shader_p["invert"]:
        val_f = 1.0 - val_f
    val = np.clip(val_f * 255.0, 0, 255).astype(np.uint8)

    # Painter's algorithm sort (back to front) — fast vectorized bounding-box fill via OpenCV/PIL or z-buffer
    z_mid = (az + bz + cz) / 3.0
    order = np.argsort(z_mid)

    import cv2

    img = np.zeros((size, size), dtype=np.uint8)
    pts = np.stack(
        [
            np.stack([ax, ay], axis=1),
            np.stack([bx, by], axis=1),
            np.stack([cxp, cyp], axis=1),
        ],
        axis=1,
    )
    pts_i = np.round(pts).astype(np.int32)
    for idx in order:
        c = int(val[idx])
        cv2.fillConvexPoly(img, pts_i[idx], c, lineType=cv2.LINE_AA)

    return Image.fromarray(img, mode="L").convert("RGB")


def _prepare_normalized_mesh(mesh, decimate_threshold: int = 25000, grid: int = 64):
    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    vcolors = extract_vertex_colors(mesh)

    vmin = verts.min(axis=0)
    vmax = verts.max(axis=0)
    center = (vmin + vmax) * 0.5
    extent = float((vmax - vmin).max()) or 1.0
    verts_norm = (verts - center) / extent

    vnormals = np.zeros_like(verts_norm)
    p0 = verts_norm[faces[:, 0]]
    p1 = verts_norm[faces[:, 1]]
    p2 = verts_norm[faces[:, 2]]
    fn = np.cross(p1 - p0, p2 - p0)
    np.add.at(vnormals, faces[:, 0], fn)
    np.add.at(vnormals, faces[:, 1], fn)
    np.add.at(vnormals, faces[:, 2], fn)
    nlen = np.maximum(np.linalg.norm(vnormals, axis=1, keepdims=True), 1e-6)
    vnormals = vnormals / nlen

    if len(faces) > decimate_threshold:
        q = np.floor((verts_norm + 0.5) * grid).astype(np.int32)
        keys = q[:, 0] * (grid + 2) ** 2 + q[:, 1] * (grid + 2) + q[:, 2]
        _, first_idx, inv_v = np.unique(keys, return_index=True, return_inverse=True)
        counts = np.bincount(inv_v).astype(np.float32)
        c_verts = np.zeros((len(first_idx), 3), dtype=np.float32)
        c_norms = np.zeros((len(first_idx), 3), dtype=np.float32)
        for ax in range(3):
            c_verts[:, ax] = np.bincount(inv_v, weights=verts_norm[:, ax]) / counts
            c_norms[:, ax] = np.bincount(inv_v, weights=vnormals[:, ax]) / counts
        c_norms /= np.maximum(np.linalg.norm(c_norms, axis=1, keepdims=True), 1e-6)
        if vcolors is not None:
            c_cols = np.zeros((len(first_idx), 3), dtype=np.float32)
            for ch in range(3):
                c_cols[:, ch] = np.bincount(inv_v, weights=vcolors[:, ch]) / counts
            vcolors = c_cols
        c_faces = inv_v[faces]
        valid = (c_faces[:, 0] != c_faces[:, 1]) & (c_faces[:, 1] != c_faces[:, 2]) & (c_faces[:, 0] != c_faces[:, 2])
        verts_norm, vnormals, faces = c_verts, c_norms, c_faces[valid]

    return verts_norm, faces, vnormals, vcolors


def _cut_alpha_faces(mesh, alpha_cutoff: int = 128):
    """The mesh without the see-through parts of its alpha cut-outs (leaf and hair cards), for the burn frames.

    The rasterizer draws each face in one colour, so a face that is partly see-through is split into small
    triangles and the see-through ones are dropped, as the preview drops those pixels.
    """
    import trimesh

    vis = getattr(mesh, "visual", None)
    mat = getattr(vis, "material", None)
    if not getattr(mat, "_holoburn_alpha_mask", False):
        return mesh
    uv = getattr(vis, "uv", None)
    img = getattr(mat, "image", None) or getattr(mat, "baseColorTexture", None)
    colours = extract_vertex_colors(mesh)
    if img is None or colours is None or uv is None or len(uv) != len(mesh.vertices):
        return mesh
    rgba = np.asarray(img.convert("RGBA"))
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    uv = np.asarray(uv, dtype=np.float64)

    # n * n small triangles per face: the fewer faces the model has, the finer (about 4 million samples).
    n = int(min(32, max(1, math.isqrt(4_000_000 // max(1, len(faces))))))
    corners = []
    for i in range(n):
        for j in range(n - i):
            corners.append(((i, j), (i + 1, j), (i, j + 1)))
            if i + j < n - 1:
                corners.append(((i + 1, j), (i + 1, j + 1), (i, j + 1)))
    grid = np.asarray(corners, dtype=np.float64) / n  # (n*n, 3, 2)
    bary = np.concatenate([1.0 - grid.sum(axis=2, keepdims=True), grid], axis=2)
    centres = bary.mean(axis=1)  # (n*n, 3)

    at = np.einsum("sk,fkc->fsc", centres, uv[faces])
    h, w = rgba.shape[:2]
    x = np.clip(np.round(at[..., 0] * (w - 1)).astype(np.int64), 0, w - 1)
    y = np.clip(np.round((1.0 - at[..., 1]) * (h - 1)).astype(np.int64), 0, h - 1)
    solid = rgba[y, x, 3] >= alpha_cutoff
    whole = solid.all(axis=1)
    if whole.all():
        return mesh
    face_i, sub_i = np.nonzero(solid & ~whole[:, None])
    if not whole.any() and not len(face_i):
        return mesh
    new_verts = np.einsum("tvk,tkc->tvc", bary[sub_i], verts[faces[face_i]]).reshape(-1, 3)
    new_colours = np.repeat(rgba[y[face_i, sub_i], x[face_i, sub_i], :3].astype(np.float32), 3, axis=0)
    new_faces = np.arange(len(new_verts), dtype=np.int64).reshape(-1, 3) + len(verts)
    all_colours = np.clip(np.vstack([colours, new_colours]), 0, 255).astype(np.uint8)
    # The original vertices all stay, so the model keeps its centre and size.
    cut = trimesh.Trimesh(
        vertices=np.vstack([verts, new_verts]), faces=np.vstack([faces[whole], new_faces]), process=False
    )
    cut.visual = trimesh.visual.ColorVisuals(mesh=cut, vertex_colors=all_colours)
    return cut


def render_textured_views(
    mesh,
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
    """Render the hologram's views, `turn` degrees apart. axis "yaw" steps around the model, left-most first;
    "pitch" steps from below to above at a fixed yaw (vertical parallax). focus_front puts the front of the model
    on the disc surface instead of its middle."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # Exclude inverted-hull outline shells from grayscale burn frames so hologram luminance stays crisp.
    burn_mesh = mesh
    of = getattr(mesh, "metadata", {}).get("outline_faces") if isinstance(getattr(mesh, "metadata", None), dict) else None
    if isinstance(of, np.ndarray) and len(of) == len(mesh.faces) and of.any() and not of.all():
        burn_mesh = _slice_submesh(mesh, ~of)
    burn_mesh = _cut_alpha_faces(burn_mesh)
    verts_norm, faces, vnormals, vcolors = _prepare_normalized_mesh(burn_mesh, decimate_threshold=25000, grid=64)

    framing = model_framing(verts_norm)
    pivot = front_pivot(verts_norm, yaw, pitch) if focus_front else None
    paths: list[Path] = []
    half = (views - 1) * 0.5
    for i in range(views):
        view_yaw, view_pitch = view_step(yaw, pitch, (i - half) * turn, axis)
        im = _rasterize_view(verts_norm, faces, vnormals, vcolors, view_yaw, view_pitch, zoom, size=size,
                             shader_mode=shader_mode, framing=framing, pivot=pivot)
        fp = out_dir / f"frame_{i:02d}.png"
        im.save(fp, "PNG")
        paths.append(fp)
        if on_view is not None:
            on_view(i + 1, views)
    return paths


THUMB_VERSION = 9
AUTO_OPTIMIZE_THRESHOLD = 150000
DEFAULT_OPTIMIZE_FACES = 80000


def optimize_mesh_to_glb(
    mesh,
    out_path: Path,
    target_faces: int = DEFAULT_OPTIMIZE_FACES,
    max_tex_size: int = 2048,
) -> tuple[Any, int, int]:
    """Decimate a loaded mesh while preserving UVs/textures/colors and export a compact binary GLB."""
    import trimesh

    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    orig_faces = int(len(faces))

    vis = getattr(mesh, "visual", None)
    uv = None
    tex_pil = None
    has_alpha = False
    is_atlas = False
    if vis is not None and getattr(vis, "kind", None) == "texture":
        cand_uv = getattr(vis, "uv", None)
        mat = getattr(vis, "material", None)
        cand_img = getattr(mat, "baseColorTexture", None) or getattr(mat, "image", None) if mat is not None else None
        if cand_uv is not None and len(cand_uv) == len(verts) and cand_img is not None:
            uv = np.asarray(cand_uv, dtype=np.float32)
            has_alpha = bool(getattr(mat, "_holoburn_alpha_mask", False))
            is_atlas = bool(getattr(mat, "_holoburn_is_atlas", False))
            tex_pil = cand_img.copy()
            if max(tex_pil.size) > max_tex_size:
                scale_t = float(max_tex_size) / float(max(tex_pil.size))
                tex_pil = tex_pil.resize(
                    (max(1, int(tex_pil.width * scale_t)), max(1, int(tex_pil.height * scale_t))),
                    Image.LANCZOS,
                )
            tex_pil = tex_pil.convert("RGBA" if has_alpha else "RGB")

    vcolors = None if tex_pil is not None else extract_vertex_colors(mesh)
    if orig_faces > target_faces:
        dec_v, dec_f, dec_uv, dec_c = decimate_mesh_preserve_uvs(
            verts, faces, uvs=uv, vcolors=vcolors, target_faces=target_faces
        )
    else:
        dec_v, dec_f, dec_uv, dec_c = verts, faces, uv, vcolors

    opt_mesh = trimesh.Trimesh(vertices=dec_v, faces=dec_f, process=False)
    if tex_pil is not None and dec_uv is not None and len(dec_uv) == len(opt_mesh.vertices):
        pbr_mat = trimesh.visual.material.PBRMaterial(
            baseColorTexture=tex_pil,
            metallicFactor=0.0,
            roughnessFactor=0.85,
            alphaMode="MASK" if has_alpha else "OPAQUE",
        )
        pbr_mat._holoburn_alpha_mask = has_alpha
        pbr_mat._holoburn_is_atlas = is_atlas
        opt_mesh.visual = trimesh.visual.TextureVisuals(uv=dec_uv, material=pbr_mat)
    elif dec_c is not None and len(dec_c) == len(opt_mesh.vertices):
        rgba = np.column_stack([
            np.clip(dec_c, 0, 255).astype(np.uint8),
            np.full((len(dec_c), 1), 255, dtype=np.uint8),
        ])
        opt_mesh.visual = trimesh.visual.ColorVisuals(mesh=opt_mesh, vertex_colors=rgba)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    opt_mesh.export(str(out_path), file_type="glb")
    return opt_mesh, orig_faces, int(len(opt_mesh.faces))


def decimate_mesh_preserve_uvs(
    verts: np.ndarray,
    faces: np.ndarray,
    uvs: Optional[np.ndarray] = None,
    vcolors: Optional[np.ndarray] = None,
    target_faces: int = 60000,
) -> tuple[np.ndarray, np.ndarray, Optional[np.ndarray], Optional[np.ndarray]]:
    """Watertight quadric decimation that preserves UVs across UV seams & multi-part atlases.

    1. Welds 3D vertices split at UV/normal seams before running ``fast_simplification``
       so decimation never tears holes open along seams.
    2. When ``uvs`` are provided, labels UV islands on the original unwelded graph
       (fast scipy csgraph) and assigns each decimated face-corner its nearest
       original vertex within the same UV island, then splits only seam vertices
       back into compact indexed arrays.
    """
    verts = np.asarray(verts, dtype=np.float32)
    faces = np.asarray(faces, dtype=np.int64)
    if len(faces) <= target_faces:
        return verts, faces, uvs, vcolors

    try:
        import fast_simplification
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        from scipy.spatial import cKDTree
    except Exception:
        return verts, faces, uvs, vcolors

    try:
        # Weld coincident 3D vertices first so UV seams stay completely watertight.
        _, first, inverse = np.unique(np.round(verts, 5), axis=0, return_index=True, return_inverse=True)
        w_verts = verts[first]
        w_faces = inverse.ravel()[faces]
        valid = (w_faces[:, 0] != w_faces[:, 1]) & (w_faces[:, 1] != w_faces[:, 2]) & (w_faces[:, 0] != w_faces[:, 2])
        w_faces = w_faces[valid]
        if len(w_faces) == 0:
            return verts, faces, uvs, vcolors

        reduction = min(0.995, max(0.0, 1.0 - float(target_faces) / float(len(w_faces))))
        new_v, new_f = fast_simplification.simplify(
            np.ascontiguousarray(w_verts, dtype=np.float32),
            np.ascontiguousarray(w_faces, dtype=np.int32),
            target_reduction=reduction,
        )
        if new_f is None or len(new_f) == 0:
            return verts, faces, uvs, vcolors
        new_v = np.asarray(new_v, dtype=np.float32)
        new_f = np.asarray(new_f, dtype=np.int64)
        valid_nf = (new_f[:, 0] != new_f[:, 1]) & (new_f[:, 1] != new_f[:, 2]) & (new_f[:, 0] != new_f[:, 2])
        new_f = new_f[valid_nf]
        if len(new_f) == 0:
            return verts, faces, uvs, vcolors

        if uvs is not None and len(uvs) == len(verts):
            del w_verts, w_faces, first, inverse, valid, valid_nf
            uvs_f = np.asarray(uvs, dtype=np.float32)
            # Label UV islands on the original unwelded mesh (UV seams are already split vertices).
            n_orig = len(verts)
            rows = np.concatenate([faces[:, 0], faces[:, 1], faces[:, 2]])
            cols = np.concatenate([faces[:, 1], faces[:, 2], faces[:, 0]])
            adj = coo_matrix((np.ones(len(rows), dtype=np.uint8), (rows, cols)), shape=(n_orig, n_orig))
            _, v_isl = connected_components(adj, directed=False)
            del rows, cols, adj
            f_isl = v_isl[faces[:, 0]]

            orig_cent = verts[faces].mean(axis=1)
            new_cent = new_v[new_f].mean(axis=1)
            tree_f = cKDTree(orig_cent)
            _, near_f = tree_f.query(new_cent, k=1)
            del orig_cent, new_cent, tree_f
            target_isl = f_isl[near_f]
            del f_isl

            k = min(8, n_orig)
            tree_v = cKDTree(verts)
            _, near_v = tree_v.query(new_v, k=k)
            del tree_v
            if near_v.ndim == 1:
                near_v = near_v[:, None]

            # Match each decimated face-corner to its nearest original vertex in the same UV island.
            cand_v = near_v[new_f]  # (m, 3, k)
            del near_v
            match = v_isl[cand_v] == target_isl[:, None, None]
            del v_isl, target_isl
            has_match = match.any(axis=2)  # (m, 3)
            first_match = match.argmax(axis=2)
            del match
            best_v = np.take_along_axis(cand_v, first_match[..., None], axis=2)[..., 0]
            del cand_v, first_match

            # Fallback for corners spanning an island edge: nearest corner of the matched original face.
            orig_tri_v = faces[near_f]  # (m, 3)
            del near_f
            orig_tri_pos = verts[orig_tri_v]  # (m, 3, 3)
            new_tri_pos = new_v[new_f]  # (m, 3, 3)
            d2 = np.sum((new_tri_pos[:, :, None, :] - orig_tri_pos[:, None, :, :]) ** 2, axis=-1)  # (m, 3, 3)
            del orig_tri_pos, new_tri_pos
            fb_local = np.argmin(d2, axis=2)  # (m, 3)
            del d2
            fb_v = np.take_along_axis(orig_tri_v, fb_local, axis=1)
            del orig_tri_v, fb_local

            corner_orig_v = np.where(has_match, best_v, fb_v)
            del has_match, best_v
            corner_uv = uvs_f[corner_orig_v]  # (m, 3, 2)

            # Guard against any single triangle stretching across a wrap seam inside one island.
            uv_span = corner_uv.max(axis=1) - corner_uv.min(axis=1)
            bad_tri = (uv_span[:, 0] > 0.35) | (uv_span[:, 1] > 0.35)
            if np.any(bad_tri):
                corner_orig_v[bad_tri] = fb_v[bad_tri]
                corner_uv[bad_tri] = uvs_f[fb_v[bad_tri]]

            # Re-index compactly: interior vertices stay shared, only UV-seam vertices split.
            flat_v = new_f.reshape(-1).astype(np.int64)
            flat_uv = corner_uv.reshape(-1, 2)
            u_q = np.clip(np.round(flat_uv[:, 0] * 10000.0).astype(np.int64), 0, 65535)
            v_q = np.clip(np.round(flat_uv[:, 1] * 10000.0).astype(np.int64), 0, 65535)
            keys = (flat_v << 32) | (u_q << 16) | v_q
            _, first_k, inv_k = np.unique(keys, return_index=True, return_inverse=True)

            out_v = new_v[flat_v[first_k]]
            out_uv = flat_uv[first_k]
            out_f = inv_k.reshape(-1, 3).astype(np.int64)
            out_c = None
            if vcolors is not None and len(vcolors) == len(verts):
                flat_orig = corner_orig_v.reshape(-1)
                out_c = np.asarray(vcolors, dtype=np.float32)[flat_orig[first_k]]
            return out_v, out_f, out_uv, out_c

        # Untextured path: smooth inverse-distance weighted vertex colour transfer
        out_c = None
        if vcolors is not None and len(vcolors) == len(verts):
            vc_arr = np.asarray(vcolors, dtype=np.float32)
            counts = np.bincount(inverse).astype(np.float32)
            w_cols = np.zeros((len(first), 3), dtype=np.float32)
            for ch in range(3):
                w_cols[:, ch] = np.bincount(inverse, weights=vc_arr[:, ch]) / np.maximum(counts, 1.0)
            k = min(3, len(w_verts))
            dists, idx = cKDTree(w_verts).query(new_v, k=k)
            if k == 1:
                out_c = w_cols[idx]
            else:
                w = 1.0 / np.maximum(dists, 1e-6)
                w /= w.sum(axis=1, keepdims=True)
                out_c = (w_cols[idx] * w[:, :, None]).sum(axis=1)
        return new_v, new_f, None, out_c
    except Exception as exc:
        print(f"[mesh] UV-preserving decimation failed: {exc}", flush=True)
        return verts, faces, uvs, vcolors


def _shade_albedo_rgb(
    alb: np.ndarray,
    light_rgb: np.ndarray,
    rim_rgb: np.ndarray,
    shader_params: dict[str, Any] | None = None,
) -> np.ndarray:
    """Apply parametric shader preset to linear-ready sRGB albedo (0..1) and return uint8 RGB."""
    sp = shader_params or {}
    albedo_mix = float(sp.get("albedo_mix", 1.0))
    if albedo_mix < 0.999:
        clay = np.array([0.76, 0.80, 0.90], dtype=np.float32)
        alb = alb * albedo_mix + clay * (1.0 - albedo_mix)

    if sp.get("unlit"):
        out = np.clip(alb, 0.0, 1.0)
    else:
        lin = (alb ** 2.0) * light_rgb + rim_rgb
        if int(sp.get("cel_steps") or 0) >= 2:
            out = np.sqrt(np.clip(lin * 1.12, 0.0, 1.0))
        else:
            out = np.sqrt(np.clip(lin / (1.0 + lin * 0.22) * 1.14, 0.0, 1.0))

    contrast = float(sp.get("contrast", 1.0))
    if abs(contrast - 1.0) > 1e-3:
        out = np.clip((out - 0.5) * contrast + 0.5, 0.0, 1.0)
    if sp.get("invert"):
        out = 1.0 - out
    return np.clip(out * 255.0, 0, 255).astype(np.uint8)


def _sample_textured_triangles(
    img: np.ndarray,
    zbuf: np.ndarray,
    pts_f: np.ndarray,
    z_vals: np.ndarray,
    uv_tri: np.ndarray,
    tex_arr: np.ndarray,
    light_rgb: np.ndarray,
    rim_rgb: np.ndarray,
    indices: np.ndarray,
    shader_params: dict[str, Any] | None = None,
) -> None:
    """Rasterize textured triangles with barycentric UV sampling into img/zbuf."""
    S = img.shape[0]
    th, tw = tex_arr.shape[:2]
    for i in indices:
        x0, y0 = pts_f[i, 0]
        x1, y1 = pts_f[i, 1]
        x2, y2 = pts_f[i, 2]
        minx = max(0, int(math.floor(min(x0, x1, x2))))
        maxx = min(S - 1, int(math.ceil(max(x0, x1, x2))))
        miny = max(0, int(math.floor(min(y0, y1, y2))))
        maxy = min(S - 1, int(math.ceil(max(y0, y1, y2))))
        if minx > maxx or miny > maxy:
            continue
        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(denom) < 1e-6:
            continue
        inv_d = 1.0 / denom
        xs = np.arange(minx, maxx + 1, dtype=np.float32)[None, :] + 0.5
        ys = np.arange(miny, maxy + 1, dtype=np.float32)[:, None] + 0.5
        w0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) * inv_d
        w1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) * inv_d
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not np.any(inside):
            continue
        zp = w0 * z_vals[i, 0] + w1 * z_vals[i, 1] + w2 * z_vals[i, 2]
        sub_z = zbuf[miny : maxy + 1, minx : maxx + 1]
        mask = inside & (zp > sub_z)
        if not np.any(mask):
            continue
        sub_z[mask] = zp[mask]
        u = np.clip(w0 * uv_tri[i, 0, 0] + w1 * uv_tri[i, 1, 0] + w2 * uv_tri[i, 2, 0], 0.0, 1.0)
        v = 1.0 - np.clip(w0 * uv_tri[i, 0, 1] + w1 * uv_tri[i, 1, 1] + w2 * uv_tri[i, 2, 1], 0.0, 1.0)
        tx = np.clip((u[mask] * (tw - 1)).astype(np.int32), 0, tw - 1)
        ty = np.clip((v[mask] * (th - 1)).astype(np.int32), 0, th - 1)
        alb = tex_arr[ty, tx] / 255.0
        rgb = _shade_albedo_rgb(alb, light_rgb[i], rim_rgb[i], shader_params=shader_params)
        sub_img = img[miny : maxy + 1, minx : maxx + 1]
        sub_img[mask] = rgb[:, ::-1]


def render_mesh_thumbnail(mesh, out_path: Path, size: int = 256, shader_mode: str = "standard") -> Path:
    """Colour 3/4 thumbnail for the Asset Library, framed tightly on the model.

    Separate from _rasterize_view (which makes the grayscale burn frames):
    keeps texture/vertex colours, decimates dense meshes (>60k tris) while
    preserving UVs, uses a consistent z-buffer across large & sub-pixel faces,
    and honours all built-in and custom parametric shaders.
    """
    import cv2
    from shaders import get_shader

    shader_p = get_shader(shader_mode)["params"]

    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    vis = getattr(mesh, "visual", None)
    tex_img = None
    uv = None
    if vis is not None and getattr(vis, "kind", None) == "texture":
        cand_uv = getattr(vis, "uv", None)
        mat = getattr(vis, "material", None)
        cand_img = getattr(mat, "baseColorTexture", None) or getattr(mat, "image", None) if mat is not None else None
        if cand_uv is not None and len(cand_uv) == len(verts) and cand_img is not None:
            uv = np.asarray(cand_uv, dtype=np.float32)
            # Thumbnails render at 256..512px; cap texture at 1024px to avoid 192MB+ float32 buffers.
            if max(cand_img.size) > 1024:
                scale_t = 1024.0 / float(max(cand_img.size))
                cand_img = cand_img.resize(
                    (max(1, int(cand_img.width * scale_t)), max(1, int(cand_img.height * scale_t))),
                    Image.LANCZOS,
                )
            tex_img = np.asarray(cand_img.convert("RGB"), dtype=np.float32)
            tint = getattr(mat, "baseColorFactor", None)
            if tint is not None and len(tint) >= 3:
                tex_img = np.clip(tex_img * (np.asarray(tint[:3], dtype=np.float32) / 255.0), 0, 255)

    vcolors = None if tex_img is not None else extract_vertex_colors(mesh)
    outline_mask = None
    raw_of = getattr(mesh, "metadata", {}).get("outline_faces") if isinstance(getattr(mesh, "metadata", None), dict) else None
    if isinstance(raw_of, np.ndarray) and len(raw_of) == len(faces) and raw_of.any():
        outline_mask = raw_of.astype(bool)

    vmin, vmax = verts.min(axis=0), verts.max(axis=0)
    verts = (verts - (vmin + vmax) * 0.5) / (float((vmax - vmin).max()) or 1.0)
    if len(faces) > 60000:
        if outline_mask is not None and not outline_mask.all():
            faces = faces[~outline_mask]
            outline_mask = None
        verts, faces, uv, vcolors = decimate_mesh_preserve_uvs(
            verts, faces, uvs=uv, vcolors=vcolors, target_faces=60000
        )

    # Render dead-on front (0° / 0°) so thumbnails match the Asset Library 3D inspector & Front Direction 1:1.
    rv = verts

    ss = 2 if tex_img is not None else 3
    S = size * ss
    pmin, pmax = rv[:, :2].min(axis=0), rv[:, :2].max(axis=0)
    span = float(max(pmax[0] - pmin[0], pmax[1] - pmin[1])) or 1.0
    scale = S * 0.84 / span
    ctr = (pmin + pmax) * 0.5
    sx = S * 0.5 + (rv[:, 0] - ctr[0]) * scale
    sy = S * 0.5 - (rv[:, 1] - ctr[1]) * scale

    a, b, c = rv[faces[:, 0]], rv[faces[:, 1]], rv[faces[:, 2]]
    fn = np.cross(b - a, c - a)
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-9)
    # Inverted-hull outline shells: back-face cull (keep only fn_z > 0) so front of shell doesn't cover the model.
    if outline_mask is not None:
        keep_f = (~outline_mask) | (fn[:, 2] > 0.0)
        if keep_f.any() and not keep_f.all():
            faces = faces[keep_f]
            a, b, c = a[keep_f], b[keep_f], c[keep_f]
            fn = fn[keep_f]
            outline_mask = outline_mask[keep_f]
    fn[fn[:, 2] < 0] *= -1.0  # two-sided for regular faces
    key = np.clip(fn @ np.array([0.45, 0.55, 0.70], dtype=np.float32), 0, 1)
    fill = np.clip(fn @ np.array([-0.60, 0.15, 0.78], dtype=np.float32), 0, 1)
    half_v = np.array([0.24, 0.29, 0.92], dtype=np.float32)
    spec = np.power(np.clip(fn @ half_v, 0.0, 1.0), float(shader_p["spec_power"])) * float(shader_p["spec_strength"])
    rim = np.power(np.clip(1.0 - fn[:, 2], 0.0, 1.0), float(shader_p["rim_power"])) * float(shader_p["rim_strength"])

    if shader_p["unlit"]:
        light = np.ones_like(key)
        rim_add = np.zeros((len(faces), 3), dtype=np.float32)
    else:
        kd = np.power(key, float(shader_p["diffuse_gamma"]))
        cel_steps = int(shader_p["cel_steps"])
        if cel_steps >= 2:
            kd = np.floor(kd * cel_steps + 0.35) / float(cel_steps)
            kd = np.clip(kd, 0.0, 1.0)
        light = float(shader_p["ambient"]) + float(shader_p["diffuse"]) * kd + float(shader_p["fill"]) * fill
        ow = float(shader_p["outline_width"])
        if ow > 0.01:
            outline = np.where(np.abs(fn[:, 2]) < ow, 0.14, 1.0).astype(np.float32)
            light = light * outline
        rim_add = rim[:, None] * np.array([0.55, 0.75, 1.0], dtype=np.float32) + spec[:, None] * np.array([0.92, 0.95, 1.0], dtype=np.float32)
    if outline_mask is not None and outline_mask.any():
        light = np.where(outline_mask, 1.0, light).astype(np.float32)
        rim_add[outline_mask] = 0.0

    # Card-coloured vertical gradient (BGR for OpenCV).
    top, bot = np.array([0x26, 0x1c, 0x18], np.float32), np.array([0x14, 0x0e, 0x0b], np.float32)
    t = np.linspace(0, 1, S, dtype=np.float32)[:, None]
    img = np.ascontiguousarray(np.repeat((top * (1 - t) + bot * t)[:, None, :], S, axis=1).astype(np.uint8))

    pts_f = np.stack([np.stack([sx[faces[:, k]], sy[faces[:, k]]], axis=1) for k in range(3)], axis=1)
    if tex_img is not None and uv is not None:
        z_vals = np.stack([a[:, 2], b[:, 2], c[:, 2]], axis=1)
        uv_tri = np.stack([uv[faces[:, 0]], uv[faces[:, 1]], uv[faces[:, 2]]], axis=1)
        zbuf = np.full((S, S), -1e9, dtype=np.float32)
        light_rgb = light[:, None]
        rim_rgb = rim_add
        span_x = pts_f[:, :, 0].max(axis=1) - pts_f[:, :, 0].min(axis=1)
        span_y = pts_f[:, :, 1].max(axis=1) - pts_f[:, :, 1].min(axis=1)
        large = (span_x > 1.8) | (span_y > 1.8)

        # Rasterize large triangles FIRST so zbuf holds exact per-pixel depth for them.
        large_idx = np.where(large)[0]
        if len(large_idx):
            _sample_textured_triangles(
                img, zbuf, pts_f, z_vals, uv_tri, tex_img, light_rgb, rim_rgb, large_idx, shader_params=shader_p
            )

        # Then rasterize tiny sub-pixel triangles back-to-front WITH zbuf testing across their full tiny bbox.
        small_idx = np.where(~large)[0]
        if len(small_idx):
            z_mid = z_vals[small_idx].mean(axis=1)
            order = small_idx[np.argsort(z_mid)]
            th, tw = tex_img.shape[:2]
            uv_mid = np.clip(uv_tri[order].mean(axis=1), 0.0, 1.0)
            tx = np.clip((uv_mid[:, 0] * (tw - 1)).astype(np.int32), 0, tw - 1)
            ty = np.clip(((1.0 - uv_mid[:, 1]) * (th - 1)).astype(np.int32), 0, th - 1)
            alb = tex_img[ty, tx] / 255.0
            rgb = _shade_albedo_rgb(alb, light_rgb[order], rim_rgb[order], shader_params=shader_p)
            bgr = rgb[:, ::-1]
            minx = np.clip(np.floor(pts_f[order, :, 0].min(axis=1)).astype(np.int32), 0, S - 1)
            maxx = np.clip(np.ceil(pts_f[order, :, 0].max(axis=1)).astype(np.int32), 0, S - 1)
            miny = np.clip(np.floor(pts_f[order, :, 1].min(axis=1)).astype(np.int32), 0, S - 1)
            maxy = np.clip(np.ceil(pts_f[order, :, 1].max(axis=1)).astype(np.int32), 0, S - 1)
            zm = z_vals[order].mean(axis=1)
            for k in range(len(order)):
                x0, x1_k = int(minx[k]), int(maxx[k]) + 1
                y0, y1_k = int(miny[k]), int(maxy[k]) + 1
                zk = float(zm[k])
                sub_z = zbuf[y0:y1_k, x0:x1_k]
                m = zk >= sub_z
                if np.any(m):
                    sub_z[m] = zk
                    img[y0:y1_k, x0:x1_k][m] = bgr[k]
    else:
        if vcolors is not None:
            alb = (vcolors[faces[:, 0]] + vcolors[faces[:, 1]] + vcolors[faces[:, 2]]) / (3.0 * 255.0)
        else:
            alb = np.tile(np.array([0.76, 0.80, 0.90], dtype=np.float32), (len(faces), 1))
        col = _shade_albedo_rgb(alb, light[:, None], rim_add, shader_params=shader_p)
        pts = np.round(pts_f).astype(np.int32)
        order = np.argsort((a[:, 2] + b[:, 2] + c[:, 2]))
        bgr = col[:, ::-1].astype(np.int32)
        for i in order:
            cv2.fillConvexPoly(img, pts[i], tuple(int(v) for v in bgr[i]), lineType=cv2.LINE_8)

    im = Image.fromarray(img[:, :, ::-1].copy(), mode="RGB").resize((size, size), Image.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path, "PNG")
    return out_path
