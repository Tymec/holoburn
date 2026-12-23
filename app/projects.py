"""Saved Projects & portable .holoburn bundle export/import for HoloBurn."""

from __future__ import annotations

import base64
import io
import json
import lzma
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import Any, Optional

try:
    from mesh_render import ArchiveLimit, normalize_crop_box
except ImportError:  # imported as app.projects
    from app.mesh_render import ArchiveLimit, normalize_crop_box


PROJECTS_SCHEMA_VERSION = 1


def projects_dir(data_dir: Path) -> Path:
    d = data_dir / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_json(path: Path, doc: Any) -> None:
    """Write through a temp file and a rename, so a full disk or a crash leaves the old file."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _slug(name: str, fallback: str = "project") -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip()).strip("-_").lower()
    return s[:48] or fallback


def _safe_project_dir(data_dir: Path, project_id: str) -> Path:
    pid = Path(str(project_id or "")).name
    if not pid or pid in (".", "..") or "/" in pid or "\\" in pid:
        raise ValueError("Invalid project id")
    root = projects_dir(data_dir).resolve()
    p = (root / pid).resolve()
    if p.parent != root:
        raise ValueError("Invalid project id")
    return p


def library_item_path(library_dir: Path, item_id: Any) -> Optional[Path]:
    """The folder of a library item, or None when `item_id` is not a plain folder name directly in the library."""
    if not isinstance(item_id, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", item_id):
        return None
    p = (library_dir / item_id).resolve()
    return p if p.parent == library_dir.resolve() else None


def as_number(value: Any) -> float:
    """`value` when it is a normal number, else 0. A hand-made or old file can hold anything."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 2 ** 53  # False for NaN
    return value if ok else 0


def load_project(data_dir: Path, project_id: str) -> Optional[dict[str, Any]]:
    try:
        pdir = _safe_project_dir(data_dir, project_id)
    except ValueError:
        return None
    pf = pdir / "project.json"
    if not pf.is_file():
        return None
    try:
        data = json.loads(pf.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    data.setdefault("id", pdir.name)
    data["has_thumbnail"] = (pdir / "thumb.png").is_file()
    if data["has_thumbnail"]:
        ts = int((pdir / "thumb.png").stat().st_mtime)
        data["thumbnail_url"] = f"/api/projects/{pdir.name}/thumbnail?v={ts}"
    else:
        data["thumbnail_url"] = None
    return data


def list_projects(data_dir: Path, library_dir: Path) -> list[dict[str, Any]]:
    root = projects_dir(data_dir)
    items: list[dict[str, Any]] = []
    for d in root.iterdir():
        if not d.is_dir():
            continue
        proj = load_project(data_dir, d.name)
        if not proj:
            continue
        lid = proj.get("library_item_id")
        lib_exists = False
        lib_name = proj.get("library_item_name") or ""
        lib_dir = library_item_path(library_dir, lid) if lid else None
        if lib_dir:
            lib_meta_p = lib_dir / "meta.json"
            lib_exists = lib_meta_p.is_file()
            if lib_exists:  # the asset's name now: it may have been renamed since the project was saved
                try:
                    now_name = str(json.loads(lib_meta_p.read_text(encoding="utf-8")).get("name") or "")
                except Exception:
                    now_name = ""
                name = str(proj.get("name") or "")
                if proj.get("auto") and lib_name and now_name and name.startswith(f"{lib_name} ("):
                    proj["name"] = now_name + name[len(lib_name):]
                lib_name = now_name or lib_name
        proj["library_item_exists"] = lib_exists
        proj["library_item_name"] = lib_name
        if not proj.get("thumbnail_url") and lib_exists:
            lib_thumb = lib_dir / "thumb.png"
            if lib_thumb.is_file():
                proj["thumbnail_url"] = f"/api/library/{lid}/thumb"
        items.append(proj)
    items.sort(key=lambda x: as_number(x.get("updated_at")) or as_number(x.get("created_at")), reverse=True)
    return items


def _save_thumbnail_data_url(dest: Path, data_url: str) -> bool:
    if not data_url or not isinstance(data_url, str):
        return False
    m = re.match(r"^data:image/(?:png|jpeg|webp);base64,(.+)$", data_url.strip(), re.S)
    if not m:
        return False
    try:
        raw = base64.b64decode(m.group(1))
        if len(raw) > 8 * 1024 * 1024:
            return False
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGBA")
            im.thumbnail((420, 420), Image.Resampling.LANCZOS)
            im.save(dest, "PNG", optimize=True)
        return True
    except Exception:
        return False


def save_project(
    data_dir: Path,
    library_dir: Path,
    payload: dict[str, Any],
    keep_date: bool = False,
) -> dict[str, Any]:
    new_lid = payload.get("library_item_id")
    if new_lid and library_item_path(library_dir, str(new_lid).strip()) is None:
        raise ValueError("Invalid library item ID")
    now = time.time()
    req_id = str(payload.get("id") or "").strip()
    if req_id:
        pdir = _safe_project_dir(data_dir, req_id)
        existing = load_project(data_dir, req_id) or {}
    else:
        name_slug = _slug(str(payload.get("name") or "project"))
        pid = f"{name_slug}_{uuid.uuid4().hex[:8]}"
        pdir = _safe_project_dir(data_dir, pid)
        existing = {}
    pdir.mkdir(parents=True, exist_ok=True)
    record, lib_dir = _project_record(library_dir, payload, existing, pdir.name, now)
    if keep_date:  # a rename is not a new save
        record["updated_at"] = as_number(existing.get("updated_at")) or now
    lid = record["library_item_id"]

    thumb_url = payload.get("thumbnail_data_url")
    thumb_path = pdir / "thumb.png"
    if isinstance(thumb_url, str) and thumb_url:
        _save_thumbnail_data_url(thumb_path, thumb_url)
    elif not thumb_path.is_file() and lid:
        lib_thumb = lib_dir / "thumb.png"
        if lib_thumb.is_file():
            try:
                shutil.copy2(lib_thumb, thumb_path)
            except Exception:
                pass

    _write_json(pdir / "project.json", record)
    return load_project(data_dir, pdir.name) or record


def _project_record(
    library_dir: Path, payload: dict[str, Any], existing: dict[str, Any], pid: str, now: float
) -> tuple[dict[str, Any], Optional[Path]]:
    """The project.json of a payload laid over `existing`, and the folder of its library asset. Writes nothing."""
    kind = str(payload.get("kind") or existing.get("kind") or "hologram").strip().lower()
    if kind not in ("hologram", "tilt", "art2d", "zoetrope"):
        kind = "hologram"

    name = str(payload.get("name") or existing.get("name") or "Untitled Project").strip()[:120]
    mode = str(payload.get("mode") or existing.get("mode") or ("model" if kind == "hologram" else kind)).strip()
    preset = str(payload.get("preset") or existing.get("preset") or "dvd-5-120mm").strip()
    lid = payload.get("library_item_id")
    if lid is None:
        lid = existing.get("library_item_id")
    lid = str(lid).strip() if lid else ""
    lib_dir = library_item_path(library_dir, lid) if lid else None
    if lib_dir is None:
        lid = ""  # none, or a bad id in an older project
    lib_name = str(payload.get("library_item_name") or existing.get("library_item_name") or "").strip()
    if lid and not lib_name:
        lib_meta_p = lib_dir / "meta.json"
        if lib_meta_p.is_file():
            try:
                lib_name = json.loads(lib_meta_p.read_text(encoding="utf-8")).get("name", "")
            except Exception:
                pass

    params = payload.get("params")
    if not isinstance(params, dict):
        params = existing.get("params") if isinstance(existing.get("params"), dict) else {}

    shader_id = str(payload.get("shader_id") or params.get("shader_mode") or existing.get("shader_id") or "").strip()
    shader_params = payload.get("shader_params")
    if not isinstance(shader_params, dict):
        shader_params = existing.get("shader_params") if isinstance(existing.get("shader_params"), dict) else None

    record: dict[str, Any] = {
        "schema_version": PROJECTS_SCHEMA_VERSION,
        "id": pid,
        "name": name,
        "kind": kind,
        "mode": mode,
        "preset": preset,
        "library_item_id": lid or None,
        "library_item_name": lib_name or None,
        "shader_id": shader_id or None,
        "shader_params": shader_params,
        "params": params,
        "notes": str(payload.get("notes") if payload.get("notes") is not None else existing.get("notes") or "")[:1000],
        "last_output_id": payload.get("last_output_id") or existing.get("last_output_id") or None,
        "created_at": as_number(existing.get("created_at")) or now,
        "updated_at": now,
    }
    # "auto": made and kept up to date by HoloBurn after a generate job. Only a payload that says so keeps it: a save
    # from the Projects tab or a rename makes the project the owner's, and a generate job never overwrites it again.
    if payload.get("auto"):
        record["auto"] = True
    return record, lib_dir


def unsaved_bundle(
    library_dir: Path, payload: dict[str, Any], custom_shader: Optional[dict[str, Any]] = None
) -> tuple[str, bytes]:
    """A .holoburn file of what a form shows, as (project name, bytes). No saved project is read, changed or added."""
    lid = payload.get("library_item_id")
    if lid and library_item_path(library_dir, str(lid).strip()) is None:
        raise ValueError("Invalid library item ID")
    pid = f"{_slug(str(payload.get('name') or 'project'))}_{uuid.uuid4().hex[:8]}"
    record, lib_dir = _project_record(library_dir, {**payload, "auto": False}, {}, pid, time.time())
    with tempfile.TemporaryDirectory() as tmp:
        thumb = Path(tmp) / "thumb.png"
        if not _save_thumbnail_data_url(thumb, payload.get("thumbnail_data_url") or "") and lib_dir:
            thumb = lib_dir / "thumb.png"
        data = build_holoburn_bundle(library_dir.parent, library_dir, record, custom_shader, thumb)
    return record["name"], data


def delete_project(data_dir: Path, project_id: str) -> bool:
    pdir = _safe_project_dir(data_dir, project_id)
    if not pdir.is_dir():
        return False
    shutil.rmtree(pdir, ignore_errors=True)
    return True


def _asset_ids(project: dict[str, Any]) -> list[str]:
    """Every library asset a project names: its own, and each *library_item_id* in its params (the other tilt views,
    the second eye, the depth map). The project's own comes first."""
    params = project.get("params") if isinstance(project.get("params"), dict) else {}
    ids = [project.get("library_item_id")]
    for key, value in params.items():
        if "library_item_id" in key:
            ids += value if isinstance(value, list) else [value]
    return list(dict.fromkeys(v.strip() for v in ids if isinstance(v, str) and v.strip()))


def build_holoburn_bundle(
    data_dir: Path,
    library_dir: Path,
    project: dict[str, Any],
    custom_shader: Optional[dict[str, Any]] = None,
    thumb_path: Optional[Path] = None,
) -> bytes:
    """Create a self-contained .holoburn (ZIP) bundle in memory."""
    buf = io.BytesIO()
    clean_proj = {k: v for k, v in project.items() if k not in ("has_thumbnail", "thumbnail_url", "library_item_exists")}
    clean_proj.setdefault("schema_version", PROJECTS_SCHEMA_VERSION)

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("project.json", json.dumps(clean_proj, indent=2))
        if thumb_path and thumb_path.is_file():
            zf.write(thumb_path, "thumb.png")
        if custom_shader:
            zf.writestr("shader.json", json.dumps(custom_shader, indent=2))

        # The project's own asset keeps the old folder name, so an older HoloBurn still imports it.
        own = str(clean_proj.get("library_item_id") or "").strip()
        for lid in _asset_ids(clean_proj):
            ldir = library_item_path(library_dir, lid)
            if ldir is None or not ldir.is_dir():
                continue
            prefix = "library_asset" if lid == own else f"library_assets/{lid}"
            for f in sorted(ldir.rglob("*")):
                if not f.is_file() or not f.resolve().is_relative_to(ldir):
                    continue
                rel = f.relative_to(ldir).as_posix()
                # Skip huge cached decimation/temp files; keep meta, source, thumb, textures, depth
                if rel.startswith("__") or rel.endswith(".tmp"):
                    continue
                zf.write(f, f"{prefix}/{rel}")
    return buf.getvalue()


_BUNDLE_JSON_MAX = 16 * 1024 * 1024


def _bundle_json(raw: bytes) -> Any:
    """JSON from a project file. NaN, infinite numbers and broken text are refused: no answer that holds them can be sent."""
    obj = json.loads(raw.decode("utf-8"))
    try:
        json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except ValueError as exc:
        raise ValueError("This project file holds a number or a text that is not valid. Nothing was imported.") from exc
    return obj


def _is_number(value: Any) -> bool:
    return value == 0 and not isinstance(value, bool) or as_number(value) != 0


def _texts(value: Any) -> Optional[list[str]]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else None


def _profiles(value: Any) -> list[dict[str, Any]]:
    """The saved profiles of an asset: text fields and a dict with the settings."""
    good = []
    for prof in value if isinstance(value, list) else []:
        if not isinstance(prof, dict) or not all(isinstance(prof.get(k), str) for k in ("id", "name")):
            continue
        entry = {k: prof[k] for k in ("id", "name", "target_tab", "mode") if isinstance(prof.get(k), str)}
        entry["params"] = prof["params"] if isinstance(prof.get("params"), dict) else {}
        entry["updated_at"] = as_number(prof.get("updated_at"))
        good.append(entry)
    return good


ASSET_KINDS = ("model", "image", "video", "stereo", "tilt_set", "frames")
_META_TEXT = (
    "name", "kind", "format", "source", "source_url", "author", "notes", "original_filename", "sha256", "texture_sha256",
    "model_relpath", "asset_relpath", "texture_relpath", "left_relpath", "right_relpath", "depth_relpath",
    "depth_engine", "stereo_layout", "shader_mode",
)
_META_FLAGS = ("imported", "optimized", "has_colors", "has_thumb", "has_depth", "depth_invert", "is_splat", "squeezed", "cross_eyed")
_META_NUMBERS = (
    "face_count", "original_face_count", "splat_count", "frame_count", "pose_index", "pose_time",
    "front_yaw", "front_pitch", "front_roll", "thumb_v", "created_at", "updated_at",
)


def _clean_asset_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """Only the fields HoloBurn itself writes, each with the type it expects. `builtin` and `seed_version` are left out:
    an imported asset is never a built-in sample. A new meta.json field must be added here to survive an export."""
    clean: dict[str, Any] = {k: meta[k] for k in _META_TEXT if isinstance(meta.get(k), str)}
    clean.update({k: meta[k] for k in _META_FLAGS if isinstance(meta.get(k), bool)})
    clean.update({k: meta[k] for k in _META_NUMBERS if _is_number(meta.get(k))})
    if clean.get("kind") not in (None, *ASSET_KINDS):
        raise ValueError("The library asset in this project file is of an unknown kind. Nothing was imported.")
    if not re.match(r"https?://", clean.get("source_url", ""), re.I):
        clean["source_url"] = ""  # shown as a link
    clean.setdefault("name", "Imported asset")
    clean.setdefault("created_at", time.time())
    for key in ("tags", "hidden_parts", "frames_relpaths"):
        texts = _texts(meta.get(key))
        if texts is not None:
            clean[key] = texts
    clean["profiles"] = _profiles(meta.get("profiles"))
    crop = normalize_crop_box(meta.get("crop_box"))
    if crop:
        clean["crop_box"] = crop
    return clean


def _check_asset_meta(path: Path) -> dict[str, Any]:
    """The meta.json of a bundled asset. Every file it names must be inside the asset's own files folder."""
    if path.stat().st_size > _BUNDLE_JSON_MAX:
        raise ValueError("The meta.json of the library asset in this project file is too big.")
    meta = _bundle_json(path.read_bytes())
    if not isinstance(meta, dict):
        raise ValueError("The library asset in this project file has a damaged meta.json.")
    root = Path("/files")
    for key, value in meta.items():
        if not key.endswith(("_relpath", "_relpaths")) or value is None:
            continue
        for rel in value if key.endswith("s") and isinstance(value, list) else [value]:
            if not isinstance(rel, str) or "\0" in rel or ".." in Path(rel).parts or not (root / rel).is_relative_to(root):
                raise ValueError(f"The library asset in this project file names a file outside its own folder ({key}). Nothing was imported.")
    return _clean_asset_meta(meta)


def _unpack_bundled_asset(
    zf: zipfile.ZipFile, limit: ArchiveLimit, entries: list[str], dest: Path, prefix: str = "library_asset/"
) -> None:
    dest.mkdir(parents=True)
    root = dest.resolve()
    for member in entries:
        rel = member[len(prefix):]
        out_p = (root / rel).resolve()
        if ".." in Path(rel).parts or out_p == root or not out_p.is_relative_to(root):
            raise ValueError("This project file holds a file with an unsafe path. Nothing was imported.")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        limit.copy(zf, zf.getinfo(member), out_p)


def import_holoburn_bundle(
    data_dir: Path,
    library_dir: Path,
    bundle: Any,
    save_custom_shader_fn: Optional[Any] = None,
) -> dict[str, Any]:
    """Import a .holoburn (ZIP) bundle into /data/projects and restore any bundled library asset & custom shader.
    `bundle`: its bytes, or an open file.
    Raises ValueError with a readable reason; a refused bundle leaves nothing in the library."""
    staging = library_dir / f".import-{uuid.uuid4().hex}"  # the asset is not listed until it is complete
    try:
        return _import_bundle(data_dir, library_dir, bundle, save_custom_shader_fn, staging)
    except (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, UnicodeDecodeError, json.JSONDecodeError, RuntimeError) as exc:
        # RuntimeError: a password, an unknown compression method, or JSON nested too deep
        raise ValueError(f"This project file is damaged or cannot be read ({exc}). Nothing was imported.") from exc
    except OSError as exc:
        raise ValueError(f"The project could not be imported: {exc.strerror or exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _import_bundle(
    data_dir: Path,
    library_dir: Path,
    bundle: Any,
    save_custom_shader_fn: Optional[Any],
    staging: Path,
) -> dict[str, Any]:
    if isinstance(bundle, bytes):
        bundle = io.BytesIO(bundle)
    if not zipfile.is_zipfile(bundle):
        raise ValueError("Not a valid .holoburn archive (expected ZIP format).")

    with zipfile.ZipFile(bundle, "r") as zf:
        limit = ArchiveLimit()
        limit.open(zf)
        names = zf.namelist()
        if "project.json" not in names:
            raise ValueError("Archive is missing project.json.")
        for name in ("project.json", "shader.json"):
            if name in names and zf.getinfo(name).file_size > _BUNDLE_JSON_MAX:
                raise ValueError(f"{name} in this project file is too big.")
        proj_raw = _bundle_json(zf.read("project.json"))
        if not isinstance(proj_raw, dict):
            raise ValueError("Invalid project.json structure.")

        # Check and unpack the bundled library asset first, so a bad file is refused before anything is saved
        orig_lid = str(proj_raw.get("library_item_id") or "").strip()
        if orig_lid and library_item_path(library_dir, orig_lid) is None:
            raise ValueError("Invalid library item ID in this project file. Nothing was imported.")
        # (folder in the file, id in the project): the project's own asset, then the other pictures it names
        bundled: list[tuple[str, str]] = []
        if any(n.startswith("library_asset/") and not n.endswith("/") for n in names):
            bundled.append(("library_asset/", orig_lid))
        others = sorted({n.split("/")[1] for n in names if n.startswith("library_assets/") and n.count("/") >= 2 and not n.endswith("/")})
        for other in others:
            if other in (".", "..") or library_item_path(library_dir, other) is None:
                raise ValueError("Invalid library item ID in this project file. Nothing was imported.")
            if other != orig_lid:
                bundled.append((f"library_assets/{other}/", other))

        renamed: dict[str, str] = {}
        moves: list[tuple[Path, Path]] = []  # staged folder -> library folder
        for n, (prefix, old_lid) in enumerate(bundled):
            target_lid = old_lid if old_lid and re.fullmatch(r"[a-zA-Z0-9_-]{4,64}", old_lid) else f"imp_{uuid.uuid4().hex[:10]}"
            if old_lid and old_lid != target_lid:
                renamed[old_lid] = target_lid
            if prefix == "library_asset/":
                proj_raw["library_item_id"] = target_lid
            if (library_dir / target_lid).exists():  # the asset is still in the library
                continue
            staged = staging / str(n)
            entries = [e for e in names if e.startswith(prefix) and not e.endswith("/")]
            _unpack_bundled_asset(zf, limit, entries, staged, prefix)
            meta_p = staged / "meta.json"
            if meta_p.is_file():
                asset_meta = _check_asset_meta(meta_p)
                asset_meta["id"] = target_lid  # the id must match the folder
                _write_json(meta_p, asset_meta)
            moves.append((staged, library_dir / target_lid))
        if renamed and isinstance(proj_raw.get("params"), dict):
            for key, value in proj_raw["params"].items():
                if "library_item_id" in key and isinstance(value, str):
                    proj_raw["params"][key] = renamed.get(value, value)

        # Restore custom shader if bundled
        if "shader.json" in names and save_custom_shader_fn is not None:
            try:
                shader_obj = _bundle_json(zf.read("shader.json"))
                if isinstance(shader_obj, dict) and (shader_obj.get("label") or shader_obj.get("name")):
                    saved_shader = save_custom_shader_fn(shader_obj)
                    if saved_shader and saved_shader.get("id"):
                        proj_raw["shader_id"] = saved_shader["id"]
                        if isinstance(proj_raw.get("params"), dict):
                            proj_raw["params"]["shader_mode"] = saved_shader["id"]
            except Exception:
                pass

        # Always allocate a fresh project id so we never clobber an existing project
        proj_raw.pop("id", None)
        if not isinstance(proj_raw.get("last_output_id"), str):
            proj_raw.pop("last_output_id", None)
        proj_raw.pop("auto", None)  # brought in on purpose: a later build must not overwrite it
        moved: list[Path] = []
        try:
            for staged, target in moves:
                staged.rename(target)
                moved.append(target)
            saved = save_project(data_dir, library_dir, proj_raw)
        except BaseException:
            for target in moved:
                shutil.rmtree(target, ignore_errors=True)
            raise

        # Restore bundled thumbnail if present
        if "thumb.png" in names:
            thumb_p = _safe_project_dir(data_dir, saved["id"]) / "thumb.png"
            try:
                limit.copy(zf, zf.getinfo("thumb.png"), thumb_p)
            except Exception:
                thumb_p.unlink(missing_ok=True)
            saved = load_project(data_dir, saved["id"]) or saved

    return saved
