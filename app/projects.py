"""Saved Projects & portable .holoburn bundle export/import for HoloBurn."""

from __future__ import annotations

import base64
import io
import json
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional


PROJECTS_SCHEMA_VERSION = 1


def projects_dir(data_dir: Path) -> Path:
    d = data_dir / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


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
        if lid:
            lib_meta_p = library_dir / str(lid) / "meta.json"
            lib_exists = lib_meta_p.is_file()
            if lib_exists and not lib_name:
                try:
                    lib_name = json.loads(lib_meta_p.read_text(encoding="utf-8")).get("name", "")
                except Exception:
                    pass
        proj["library_item_exists"] = lib_exists
        proj["library_item_name"] = lib_name
        if not proj.get("thumbnail_url") and lib_exists:
            lib_thumb = library_dir / str(lid) / "thumb.png"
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
    lib_name = str(payload.get("library_item_name") or existing.get("library_item_name") or "").strip()
    if lid and not lib_name:
        lib_meta_p = library_dir / lid / "meta.json"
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
        lib_thumb = library_dir / lid / "thumb.png"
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
    (pdir / "project.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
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
            ldir = library_dir / str(lid)
            if ldir.is_dir():
                for f in sorted(ldir.rglob("*")):
                    if not f.is_file():
                        continue
                    rel = f.relative_to(ldir).as_posix()
                    # Skip huge cached decimation/temp files; keep meta, source, thumb, textures, depth
                    if rel.startswith("__") or rel.endswith(".tmp"):
                        continue
                    zf.write(f, f"library_asset/{rel}")
    return buf.getvalue()


def import_holoburn_bundle(
    data_dir: Path,
    library_dir: Path,
    bundle_bytes: bytes,
    save_custom_shader_fn: Optional[Any] = None,
) -> dict[str, Any]:
    """Import a .holoburn (ZIP) bundle into /data/projects and restore any bundled library asset & custom shader."""
    if not zipfile.is_zipfile(io.BytesIO(bundle_bytes)):
        raise ValueError("Not a valid .holoburn archive (expected ZIP format).")

    with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zf:
        names = zf.namelist()
        if "project.json" not in names:
            raise ValueError("Archive is missing project.json.")
        proj_raw = json.loads(zf.read("project.json").decode("utf-8"))
        if not isinstance(proj_raw, dict):
            raise ValueError("Invalid project.json structure.")

        # Restore custom shader if bundled
        if "shader.json" in names and save_custom_shader_fn is not None:
            try:
                shader_obj = json.loads(zf.read("shader.json").decode("utf-8"))
                if isinstance(shader_obj, dict) and shader_obj.get("name"):
                    saved_shader = save_custom_shader_fn(shader_obj)
                    if saved_shader and saved_shader.get("id"):
                        proj_raw["shader_id"] = saved_shader["id"]
                        if isinstance(proj_raw.get("params"), dict):
                            proj_raw["params"]["shader_mode"] = saved_shader["id"]
            except Exception:
                pass

        # Restore bundled library asset if present and not already on disk
        lib_entries = [n for n in names if n.startswith("library_asset/") and not n.endswith("/")]
        if lib_entries:
            orig_lid = str(proj_raw.get("library_item_id") or "").strip()
            target_lid = orig_lid if orig_lid and re.fullmatch(r"[a-zA-Z0-9_-]{4,64}", orig_lid) else f"imp_{uuid.uuid4().hex[:10]}"
            target_ldir = (library_dir / target_lid).resolve()
            if target_ldir.parent == library_dir.resolve() and not target_ldir.exists():
                target_ldir.mkdir(parents=True, exist_ok=True)
                for member in lib_entries:
                    rel = member[len("library_asset/"):]
                    if not rel or ".." in Path(rel).parts or rel.startswith("/"):
                        continue
                    out_p = (target_ldir / rel).resolve()
                    if not str(out_p).startswith(str(target_ldir)):
                        continue
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(zf.read(member))
                # Ensure meta.json has matching id
                meta_p = target_ldir / "meta.json"
                if meta_p.is_file():
                    try:
                        m = json.loads(meta_p.read_text(encoding="utf-8"))
                        m["id"] = target_lid
                        meta_p.write_text(json.dumps(m, indent=2), encoding="utf-8")
                    except Exception:
                        pass
            proj_raw["library_item_id"] = target_lid

        # Always allocate a fresh project id so we never clobber an existing project
        proj_raw.pop("id", None)
        saved = save_project(data_dir, library_dir, proj_raw)

        # Restore bundled thumbnail if present
        if "thumb.png" in names:
            try:
                pdir = _safe_project_dir(data_dir, saved["id"])
                (pdir / "thumb.png").write_bytes(zf.read("thumb.png"))
                saved = load_project(data_dir, saved["id"]) or saved
            except Exception:
                pass

    return saved
