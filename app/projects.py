"""Saved Projects & portable .holoburn bundle export/import for HoloBurn."""

from __future__ import annotations

import base64
import io
import json
import lzma
import os
import re
import shutil
import time
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import Any, Optional

try:
    from mesh_render import ArchiveLimit
except ImportError:  # imported as app.projects
    from app.mesh_render import ArchiveLimit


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
            if lib_exists and not lib_name:
                try:
                    lib_name = json.loads(lib_meta_p.read_text(encoding="utf-8")).get("name", "")
                except Exception:
                    pass
        proj["library_item_exists"] = lib_exists
        proj["library_item_name"] = lib_name
        if not proj.get("thumbnail_url") and lib_exists:
            lib_thumb = lib_dir / "thumb.png"
            if lib_thumb.is_file():
                proj["thumbnail_url"] = f"/api/library/{lid}/thumbnail"
        items.append(proj)
    items.sort(key=lambda x: float(x.get("updated_at") or x.get("created_at") or 0), reverse=True)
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

    record: dict[str, Any] = {
        "schema_version": PROJECTS_SCHEMA_VERSION,
        "id": pdir.name,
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
        "created_at": float(existing.get("created_at") or now),
        "updated_at": now,
    }
    # "auto": made and kept up to date by HoloBurn after a generate job. Only a payload that says so keeps it: a save
    # from the Projects tab or a rename makes the project the owner's, and a generate job never overwrites it again.
    if payload.get("auto"):
        record["auto"] = True
    _write_json(pdir / "project.json", record)
    return load_project(data_dir, pdir.name) or record


def delete_project(data_dir: Path, project_id: str) -> bool:
    pdir = _safe_project_dir(data_dir, project_id)
    if not pdir.is_dir():
        return False
    shutil.rmtree(pdir, ignore_errors=True)
    return True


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

        lid = clean_proj.get("library_item_id")
        if lid:
            ldir = library_item_path(library_dir, lid)
            if ldir is not None and ldir.is_dir():
                for f in sorted(ldir.rglob("*")):
                    if not f.is_file() or not f.resolve().is_relative_to(ldir):
                        continue
                    rel = f.relative_to(ldir).as_posix()
                    # Skip huge cached decimation/temp files; keep meta, source, thumb, textures, depth
                    if rel.startswith("__") or rel.endswith(".tmp"):
                        continue
                    zf.write(f, f"library_asset/{rel}")
    return buf.getvalue()


_BUNDLE_JSON_MAX = 16 * 1024 * 1024


def _check_asset_meta(path: Path) -> dict[str, Any]:
    """The meta.json of a bundled asset. Every file it names must be inside the asset's own files folder."""
    if path.stat().st_size > _BUNDLE_JSON_MAX:
        raise ValueError("The meta.json of the library asset in this project file is too big.")
    meta = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(meta, dict):
        raise ValueError("The library asset in this project file has a damaged meta.json.")
    root = Path("/files")
    for key, value in meta.items():
        if not key.endswith(("_relpath", "_relpaths")) or value is None:
            continue
        for rel in value if key.endswith("s") and isinstance(value, list) else [value]:
            if not isinstance(rel, str) or "\0" in rel or ".." in Path(rel).parts or not (root / rel).is_relative_to(root):
                raise ValueError(f"The library asset in this project file names a file outside its own folder ({key}). Nothing was imported.")
    return meta


def _unpack_bundled_asset(zf: zipfile.ZipFile, limit: ArchiveLimit, entries: list[str], dest: Path) -> None:
    dest.mkdir(parents=True)
    root = dest.resolve()
    for member in entries:
        rel = member[len("library_asset/"):]
        out_p = (root / rel).resolve()
        if ".." in Path(rel).parts or out_p == root or not out_p.is_relative_to(root):
            raise ValueError("This project file holds a file with an unsafe path. Nothing was imported.")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        limit.copy(zf, zf.getinfo(member), out_p)


def import_holoburn_bundle(
    data_dir: Path,
    library_dir: Path,
    bundle_bytes: bytes,
    save_custom_shader_fn: Optional[Any] = None,
) -> dict[str, Any]:
    """Import a .holoburn (ZIP) bundle into /data/projects and restore any bundled library asset & custom shader.
    Raises ValueError with a readable reason; a refused bundle leaves nothing in the library."""
    staging = library_dir / f".import-{uuid.uuid4().hex}"  # the asset is not listed until it is complete
    try:
        return _import_bundle(data_dir, library_dir, bundle_bytes, save_custom_shader_fn, staging / "item")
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
    bundle_bytes: bytes,
    save_custom_shader_fn: Optional[Any],
    staged: Path,
) -> dict[str, Any]:
    if not zipfile.is_zipfile(io.BytesIO(bundle_bytes)):
        raise ValueError("Not a valid .holoburn archive (expected ZIP format).")

    with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zf:
        limit = ArchiveLimit()
        limit.open(zf)
        names = zf.namelist()
        if "project.json" not in names:
            raise ValueError("Archive is missing project.json.")
        for name in ("project.json", "shader.json"):
            if name in names and zf.getinfo(name).file_size > _BUNDLE_JSON_MAX:
                raise ValueError(f"{name} in this project file is too big.")
        proj_raw = json.loads(zf.read("project.json").decode("utf-8"))
        if not isinstance(proj_raw, dict):
            raise ValueError("Invalid project.json structure.")

        # Check and unpack the bundled library asset first, so a bad file is refused before anything is saved
        orig_lid = str(proj_raw.get("library_item_id") or "").strip()
        if orig_lid and library_item_path(library_dir, orig_lid) is None:
            raise ValueError("Invalid library item ID in this project file. Nothing was imported.")
        lib_entries = [n for n in names if n.startswith("library_asset/") and not n.endswith("/")]
        target_ldir: Optional[Path] = None
        if lib_entries:
            target_lid = orig_lid if orig_lid and re.fullmatch(r"[a-zA-Z0-9_-]{4,64}", orig_lid) else f"imp_{uuid.uuid4().hex[:10]}"
            if not (library_dir / target_lid).exists():  # else the asset is still in the library
                target_ldir = library_dir / target_lid
                _unpack_bundled_asset(zf, limit, lib_entries, staged)
                meta_p = staged / "meta.json"
                if meta_p.is_file():
                    asset_meta = _check_asset_meta(meta_p)
                    asset_meta["id"] = target_lid  # the id must match the folder
                    _write_json(meta_p, asset_meta)
            proj_raw["library_item_id"] = target_lid

        # Restore custom shader if bundled
        if "shader.json" in names and save_custom_shader_fn is not None:
            try:
                shader_obj = json.loads(zf.read("shader.json").decode("utf-8"))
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
        proj_raw.pop("auto", None)  # brought in on purpose: a later build must not overwrite it
        if target_ldir is not None:
            staged.rename(target_ldir)
        try:
            saved = save_project(data_dir, library_dir, proj_raw)
        except BaseException:
            if target_ldir is not None:
                shutil.rmtree(target_ldir, ignore_errors=True)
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
