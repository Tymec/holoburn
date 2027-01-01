import asyncio
import itertools
import contextlib
import contextvars
import functools
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from PIL import Image
from pydantic.fields import FieldInfo
from urllib.parse import urlparse

import drive_backend
import drive_health
import album as album_files
import burn_helper
import render_worker
import tray_caps
from render_offload import DepthOffload, FrameRender, run_frames

APP_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("HOLOBURN_DATA_DIR", "/data"))
# Music on the network, mounted read-only (docs/wiki/Mixtape.md). None: not set up.
CALIB_DIR = DATA_DIR / "calibration"
UPLOADS_DIR = DATA_DIR / "uploads"
OUTPUTS_DIR = DATA_DIR / "outputs"
LIBRARY_DIR = DATA_DIR / "library"
MIXTAPE_DIR = DATA_DIR / "mixtape"
MIXTAPE_STAGING_DIR = MIXTAPE_DIR / "staging"
MIXTAPE_FILES_DIR = MIXTAPE_STAGING_DIR / "files"
MIXTAPE_MANIFEST_FILE = MIXTAPE_STAGING_DIR / "manifest.json"
PRESETS_DIR = DATA_DIR / "Documents" / "HoloStudio3D" / "Presets"
BACKUPS_DIR = DATA_DIR / "backups"
PRESET_META_FILE = DATA_DIR / "preset_meta.json"
BATCH_FILE = DATA_DIR / "batch.json"
BATCHES_FILE = DATA_DIR / "batches.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
TRAY_CAPS_FILE = DATA_DIR / "tray_caps.json"
SAMPLES_DIR = Path("/opt/samples")
BUILTIN_SAMPLES_DIR = APP_DIR / "samples"
DISC_PROBE_DIR = Path(os.environ.get("DISC_PROBE_DIR", "/opt/disc-probe"))
DISC_DEVICE = os.environ.get("DISC_DEVICE", "/dev/sr0")
# The drive hardware seam (docs/specs/mock-drive.md section 2). The lambdas read DISC_DEVICE / CALIB_DIR at each call.
# With HOLOBURN_MOCK=1 the mock drive (app/mock_drive) answers instead.
drive_backend.set_backend(
    drive_backend.select_backend(
        drive_backend.RealBackend(lambda: DISC_DEVICE, env=lambda: discprobe_env(), cwd=lambda: str(CALIB_DIR)),
        DATA_DIR,
    )
)


def _drive() -> drive_backend.DriveBackend:
    """The server's own drive, or the one of the paired burn helper when the server has none."""
    return burn_helper.choose(drive_backend.get_backend())


def _drive_device() -> str:
    """The drive's name for the page and the key of its test results."""
    backend = _drive()
    return backend.device if burn_helper.is_remote(backend) else DISC_DEVICE


# Time limits of single drive commands. Far past a spin-up or a slow disc: only a drive that stopped answering gets here.
DRIVE_PROBE_LIMIT_S = 90.0  # wake read (25 s, twice at most) + disc-probe info (about 27 s) + dvd+rw-mediainfo (8 s)
TRAY_STATUS_LIMIT_S = 15.0  # open() and the CDROM_DRIVE_STATUS ioctl
TRAY_COMMAND_LIMIT_S = 90.0  # eject / close


def _drive_identity() -> Any:
    backend = _drive()
    if not backend.present():
        return None
    identity = getattr(backend, "identity", None)
    return identity() if identity is not None else "drive"


def _drive_stuck() -> bool:
    """Is the drive marked as not answering (drive_health)? Sends nothing to the drive; a replug clears the mark."""
    global _tray_call
    if not drive_health.HEALTH.marked():
        return False
    if drive_health.HEALTH.stuck(_drive_identity()):
        return True
    _tray_call = None  # a replug: the next tray read asks the new device, it does not wait for the old, stuck read
    return False


def _drive_hung(reason: str, alive: Any = None) -> None:
    """Mark the drive. Never while a burn or calibration is running on it: a busy drive is not a hung one."""
    if any(j.uses_drive and j.status == "running" and (j._spawned or j._py_task is not None) for j in list(JOBS.values())):
        logging.getLogger("holoburn").info("A drive check was slow during a drive job (%s): not marked.", reason)
        return
    drive_health.HEALTH.mark(reason, _drive_identity(), alive)


def _no_drive_text() -> str:
    if burn_helper.is_remote(_drive()):
        return burn_helper.BACKEND.missing()
    return f"No disc drive at {DISC_DEVICE}. You can still build discs and download the ISO. Burning and calibration need a drive."


def _require_local_drive() -> None:
    """For calibration: it runs disc-probe on the drive itself."""
    if burn_helper.is_remote(_drive()):
        raise HTTPException(status_code=409, detail=burn_helper.LOCAL_ONLY)
    _require_drive()


def _require_drive(answering: bool = True) -> None:
    if burn_helper.is_remote(_drive()) and not _drive().present():
        raise HTTPException(status_code=400, detail=_no_drive_text())
    if not _drive().present():
        raise HTTPException(
            status_code=400,
            detail=f"Optical drive {DISC_DEVICE} not available. Burning and calibration reads need a disc drive.",
        )
    if answering and _drive_stuck():
        raise drive_health.DriveNotAnswering()

SAMPLE_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
SAMPLE_VIDEO_EXTS = (".gif", ".webp", ".apng", ".mp4", ".webm", ".mov", ".avi")

try:
    from sample_gen import ensure_builtin_samples
    from depth_ai import depth_status, estimate_depth_map, to_8bit, upright
    from bluray import (
        BD_ONE_X_KBS,
        BUILTIN_BDR_PRESETS,
        BUILTIN_BDR_PRESET_MAP,
        load_bdr_preset_geometry,
        CLUSTERS_PER_LAYER,
        SECTORS_PER_CLUSTER,
        builtin_bd_preset_for_media_id,
        DVD_ONE_X_KBS,
        analyze_drive_media,
        build_bdr_art2d_iso,
        build_bdr_calibration_iso,
        build_bdr_hologram_iso,
        build_bdr_tilt_iso,
        BDR_UNTESTED,
        bdr_view_limit_problem,
        BDR_MAX_VIEWS,
        PRESET_PATTERN_MAP,
        detect_iso_media_format,
        pick_burn_engine,
        get_carrier_catalog,
        is_bdr_preset,
        list_flat_bdr_presets,
        load_grayscale_view,
        split_sbs_views,
        synthesize_depth_views,
    )
    from disc_id import (
        DISC_ID_SECTORS,
        clean_media_id,
        same_media_id,
        parse_tail,
        tail_state,
        find_by_disc_id as _find_by_disc_id,
        find_by_disc_serial as _find_by_disc_serial,
        new_id as new_disc_id,
        is_valid_id as is_valid_disc_id,
        read_id_from,
        StuckRead,
        set_serial as _set_disc_serial,
        swap_serial as _swap_disc_serial,
        stamp_iso,
    )
    import art_layout
    import gen_limits
    import bdr_calibration
    from dvd_geometry import dvd_geometry, full_image_sectors, is_reserve_preset, reserve_preset
    import backup_restore
    import preset_files
    import media_kinds
    import audio_cd
    import bd_mixtape
    import cd_build
    import cd_stitch
    import cd_rings
    import dvd_video
    from mixtape import (
        MIXTAPE_FOLDERS,
        MixtapeInputFile,
        build_default_guide_text,
        categorize_filename,
        cd_tree_names,
        clean_tree_path,
        compute_mixtape_layout,
        large_file_warning,
        normalize_folder,
        sanitize_volume_label,
        SECTOR_SIZE,
        carries_disc_id,
        volume_label_with_id,
        _sanitize_joliet_name,
        splice_mixtape_into_iso,
        MixtapeCancelled,
        NotEnoughSpace,
        copy_file_cancellable,
        finish_interrupted_swap,
        ensure_room_for_copy,
        verify_iso_with_xorriso,
        MIXTAPE_ZONES,
        BD_SMALL_HIDDEN,
        BD_SMALL_MIDDLE_RING,
        CD_HIDDEN,
        DVD_PLAYER_HIDDEN,
        HIDDEN_OVER_MIXTAPE,
        SHARE_DEFAULT,
        _holds_mixtape,
        normalize_max_mb,
        normalize_middle_mm,
        normalize_share,
        normalize_zone,
        radius_mm_to_lba,
        ring_room,
        share_problem,
        disc_geometry_for_preset,
        lba_to_radius_mm,
    )
    from projects import (
        as_number,
        PROJECTS_SCHEMA_VERSION,
        build_holoburn_bundle,
        delete_project,
        import_holoburn_bundle,
        library_item_path,
        list_projects,
        load_project,
        save_project,
        unsaved_bundle,
    )
    from shaders import (
        delete_custom_shader,
        get_shader,
        import_custom_shaders,
        is_valid_shader_id,
        list_shaders,
        restore_custom_shader,
        save_custom_shader,
    )
    from gltf_pose import check_model
    from upload_limits import UploadLimitMiddleware
    from web_gzip import GzipStaticFiles, page_response
    from mesh_render import (
        AUTO_OPTIMIZE_THRESHOLD,
        DEFAULT_OPTIMIZE_FACES,
        MODEL_EXT_PRIORITY,
        THUMB_VERSION,
        decimate_mesh_preserve_uvs,
        estimate_floor_straighten,
        extract_model_archive,
        extract_vertex_colors,
        load_mesh_and_structure,
        merge_sibling_parts,
        load_mesh_with_texture,
        normalize_crop_box,
        optimize_mesh_to_glb,
        release_memory,
        render_mesh_thumbnail,
    )
    from splat_render import (
        PREVIEW_QUALITY_SPLATS,
        build_splat_preview_payload,
        estimate_splat_floor_straighten,
        is_gaussian_splat_file,
        load_gaussian_splat,
        prune_splat_to_file,
        render_splat_depth_pair,
        render_splat_thumbnail,
    )
    import parallax
    import mixtape_media
    import iso_cleanup
    from ai_gen import (
        IMAGE_PROVIDERS as AI_IMAGE_PROVIDERS,
        MESH_PROVIDERS as AI_MESH_PROVIDERS,
        ai_status_summary,
        generate_3d_mesh_glb,
        generate_holo_art_image,
        test_ai_configuration,
    )
except ImportError:
    from app.sample_gen import ensure_builtin_samples
    from app.depth_ai import depth_status, estimate_depth_map, to_8bit, upright
    from app.bluray import (
        BD_ONE_X_KBS,
        BUILTIN_BDR_PRESETS,
        BUILTIN_BDR_PRESET_MAP,
        load_bdr_preset_geometry,
        CLUSTERS_PER_LAYER,
        SECTORS_PER_CLUSTER,
        builtin_bd_preset_for_media_id,
        DVD_ONE_X_KBS,
        analyze_drive_media,
        build_bdr_art2d_iso,
        build_bdr_calibration_iso,
        build_bdr_hologram_iso,
        build_bdr_tilt_iso,
        BDR_UNTESTED,
        bdr_view_limit_problem,
        BDR_MAX_VIEWS,
        PRESET_PATTERN_MAP,
        detect_iso_media_format,
        pick_burn_engine,
        get_carrier_catalog,
        is_bdr_preset,
        list_flat_bdr_presets,
        load_grayscale_view,
        split_sbs_views,
        synthesize_depth_views,
    )
    from app.disc_id import (
        DISC_ID_SECTORS,
        clean_media_id,
        same_media_id,
        parse_tail,
        tail_state,
        find_by_disc_id as _find_by_disc_id,
        find_by_disc_serial as _find_by_disc_serial,
        new_id as new_disc_id,
        is_valid_id as is_valid_disc_id,
        read_id_from,
        StuckRead,
        set_serial as _set_disc_serial,
        swap_serial as _swap_disc_serial,
        stamp_iso,
    )
    from app import art_layout
    from app import gen_limits
    from app import bdr_calibration
    from app.dvd_geometry import dvd_geometry, full_image_sectors, is_reserve_preset, reserve_preset
    from app import backup_restore, preset_files
    from app import media_kinds
    from app import audio_cd
    from app import bd_mixtape
    from app import cd_build
    from app import cd_stitch
    from app import cd_rings
    from app import dvd_video
    from app.mixtape import (
        MIXTAPE_FOLDERS,
        MixtapeInputFile,
        build_default_guide_text,
        categorize_filename,
        cd_tree_names,
        clean_tree_path,
        compute_mixtape_layout,
        large_file_warning,
        normalize_folder,
        sanitize_volume_label,
        SECTOR_SIZE,
        carries_disc_id,
        volume_label_with_id,
        _sanitize_joliet_name,
        splice_mixtape_into_iso,
        MixtapeCancelled,
        NotEnoughSpace,
        copy_file_cancellable,
        finish_interrupted_swap,
        ensure_room_for_copy,
        verify_iso_with_xorriso,
        MIXTAPE_ZONES,
        BD_SMALL_HIDDEN,
        BD_SMALL_MIDDLE_RING,
        CD_HIDDEN,
        DVD_PLAYER_HIDDEN,
        HIDDEN_OVER_MIXTAPE,
        SHARE_DEFAULT,
        _holds_mixtape,
        normalize_max_mb,
        normalize_middle_mm,
        normalize_share,
        normalize_zone,
        radius_mm_to_lba,
        ring_room,
        share_problem,
        disc_geometry_for_preset,
        lba_to_radius_mm,
    )
    from app.projects import (
        as_number,
        PROJECTS_SCHEMA_VERSION,
        build_holoburn_bundle,
        delete_project,
        import_holoburn_bundle,
        library_item_path,
        list_projects,
        load_project,
        save_project,
        unsaved_bundle,
    )
    from app.shaders import (
        delete_custom_shader,
        get_shader,
        import_custom_shaders,
        is_valid_shader_id,
        list_shaders,
        restore_custom_shader,
        save_custom_shader,
    )
    from app.gltf_pose import check_model
    from app.web_gzip import GzipStaticFiles, page_response
    from app.upload_limits import UploadLimitMiddleware
    from app.mesh_render import (
        AUTO_OPTIMIZE_THRESHOLD,
        DEFAULT_OPTIMIZE_FACES,
        MODEL_EXT_PRIORITY,
        THUMB_VERSION,
        decimate_mesh_preserve_uvs,
        estimate_floor_straighten,
        extract_model_archive,
        extract_vertex_colors,
        load_mesh_and_structure,
        merge_sibling_parts,
        load_mesh_with_texture,
        normalize_crop_box,
        optimize_mesh_to_glb,
        release_memory,
        render_mesh_thumbnail,
    )
    from app.splat_render import (
        PREVIEW_QUALITY_SPLATS,
        build_splat_preview_payload,
        estimate_splat_floor_straighten,
        is_gaussian_splat_file,
        load_gaussian_splat,
        prune_splat_to_file,
        render_splat_depth_pair,
        render_splat_thumbnail,
    )
    from app import parallax
    from app import mixtape_media
    from app import iso_cleanup
    from app.ai_gen import (
        IMAGE_PROVIDERS as AI_IMAGE_PROVIDERS,
        MESH_PROVIDERS as AI_MESH_PROVIDERS,
        ai_status_summary,
        generate_3d_mesh_glb,
        generate_holo_art_image,
        test_ai_configuration,
    )

for d in (CALIB_DIR, UPLOADS_DIR, OUTPUTS_DIR, LIBRARY_DIR, MIXTAPE_FILES_DIR, PRESETS_DIR, BACKUPS_DIR):
    d.mkdir(parents=True, exist_ok=True, mode=0o700 if d == BACKUPS_DIR else 0o777)


def _keep_secrets_private() -> None:
    """settings.json, its damaged copies and the backup zips hold API tokens: only the owner of the files may read them.
    New ones are made that way; this fixes the ones an older version left. Never stops the start."""
    for folder, pattern in ((DATA_DIR, f"{SETTINGS_FILE.stem}*.json*"), (BACKUPS_DIR, "holoburn-*.zip"), (BACKUPS_DIR, ".holoburn-*.part")):
        try:
            for f in folder.glob(pattern):
                if not f.is_symlink() and f.is_file() and f.stat().st_mode & 0o077:
                    f.chmod(0o600)
        except OSError as exc:
            print(f"[startup] could not make the files {pattern} in {folder} private: {exc}", flush=True)


_keep_secrets_private()


@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    _note_first_start()  # defined further down, as is the next one
    _clean_up_after_a_stop()  # defined further down; runs when the server starts
    yield


app = FastAPI(title="HoloBurn", version="2.0.0", lifespan=_lifespan)
app.include_router(render_worker.router)
app.include_router(burn_helper.router)
app.mount("/static", GzipStaticFiles(directory=str(APP_DIR / "static")), name="static")
app.add_middleware(UploadLimitMiddleware, data_dir=lambda: DATA_DIR)  # inside the login and key checks, which are added later


@app.middleware("http")
async def _revalidate_static(request: Request, call_next):
    # Without Cache-Control, browsers heuristically cache app.js/style.css and keep running an
    # old build after a deploy. no-cache still allows cheap 304s via ETag/Last-Modified.
    response = await call_next(request)
    path = request.url.path
    if (path == "/" or path.startswith("/static/")) and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response


def slugify(text: str, fallback: str = "disc") -> str:
    cleaned = re.sub(r"\.{2,}", ".", re.sub(r"[^a-zA-Z0-9._-]+", "-", (text or "").strip())).strip("-._")
    return cleaned[:64] or fallback


def _existing_project_slugs(exclude_id: Optional[str] = None) -> set[str]:
    slugs: set[str] = set()
    if not OUTPUTS_DIR.exists():
        return slugs
    for d in OUTPUTS_DIR.iterdir():
        if not d.is_dir() or (exclude_id and d.name == exclude_id):
            continue
        meta_file = d / "meta.json"
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                nm = str(meta.get("name") or "").strip()
                if nm:
                    slugs.add(slugify(nm, "").lower())
            except Exception:
                pass
        # Also match folder suffix after timestamp prefix (YYYYMMDD-HHMMSS_slug)
        if "_" in d.name:
            slugs.add(d.name.split("_", 1)[1].lower())
    slugs.discard("")
    return slugs


def _suggest_unique_slug(slug: str, existing: set[str]) -> str:
    base = re.sub(r"-\d+$", "", slug) or slug
    n = 2
    # slugify() cuts a name at 64 characters, so the number has to fit inside them
    while (slug := f"{base[:63 - len(str(n))]}-{n}").lower() in existing:
        n += 1
    return slug


def _ensure_unique_project_slug(name: str, fallback: str, exclude_id: Optional[str] = None) -> str:
    slug = slugify(name, fallback)
    existing = _existing_project_slugs(exclude_id=exclude_id)
    if slug.lower() in existing:
        suggested = _suggest_unique_slug(slug, existing)
        raise HTTPException(
            status_code=409,
            detail=f"A project named '{slug}' already exists. Try '{suggested}' or rename/delete the existing ISO first.",
        )
    return slug


# Output folders made by the request being handled, for _drop_output_on_error.
_claimed_outputs: contextvars.ContextVar[Optional[list[Path]]] = contextvars.ContextVar("claimed_outputs", default=None)
_CLAIMED_NOW: set[str] = set()  # output folders of build requests that have not started their job yet


BUILDING = ".building"  # in an output folder until its build succeeds; an ISO next to it is not finished


_IMPORTED_AT = time.time()


def _is_unfinished_output(out_dir: Path) -> bool:
    """True for a build that a stop of the server cut off: marked as building since before this start, with no job for it."""
    try:
        began = (out_dir / BUILDING).stat().st_mtime
    except OSError:
        return False
    return began < _IMPORTED_AT and not any(j.finished_at is None and j.meta.get("output_dir") == out_dir.name for j in list(JOBS.values()))


def _claim_output_dir(out_dir: Path) -> Path:
    """Make a new output folder. From here on its name is taken. start_job() hands it to the job, which removes it
    again if the build fails, so this must never return a folder that was already there."""
    out_dir.mkdir(parents=True)
    (out_dir / BUILDING).touch()
    claimed = _claimed_outputs.get()
    if claimed is not None:
        claimed.append(out_dir)
        _CLAIMED_NOW.add(out_dir.name)
    return out_dir


def _drop_on_error(extra: Path) -> None:
    """A folder to remove with the output folder when the request is refused (it goes first: start_job takes the last)."""
    claimed = _claimed_outputs.get()
    if claimed is not None:
        claimed.insert(0, extra)


def _drop_output_on_error(endpoint: Any) -> Any:
    """For endpoints that use _claim_output_dir(): a refused request leaves no folder that blocks the name."""
    @functools.wraps(endpoint)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        claimed: list[Path] = []
        token = _claimed_outputs.set(claimed)
        try:
            return await endpoint(*args, **kwargs)
        except BaseException:
            for d in claimed:
                shutil.rmtree(d, ignore_errors=True)
            raise
        finally:
            _CLAIMED_NOW.difference_update(d.name for d in claimed)
            _claimed_outputs.reset(token)

    return wrapper


def _settle_output(job: "Job") -> None:
    """When a job has ended: accept the files it made, or remove them if it failed or was cancelled. Only touches
    what the job itself made; a job that changes a finished output (a Mixtape splice) has neither of these set.
    An ISO that cannot carry the disc ID makes the job fail here (_stamp_generated_iso), and it is then removed too."""
    ok = job.status == "done"
    if not ok and job.status not in ("failed", "cancelled"):
        return  # the server is stopping: BUILDING stays and marks the ISO as unfinished
    if job.kind == "mixtape-convert" and job.started_at is None:  # cancelled while queued: its task never cleans up
        shutil.rmtree(job.meta.get("work_dir") or "", ignore_errors=True)
    rebuild = job.meta.get("cd_mixtape")
    if not ok and isinstance(rebuild, dict) and rebuild.get("in_place"):  # the CD rebuilt beside its ISO never replaced it
        part = _part_path(Path(str(rebuild["target_iso"])))
        part.unlink(missing_ok=True)
        part.with_name(part.name + ".json").unlink(missing_ok=True)
    if job._new_output is not None:
        if ok:
            _stamp_generated_iso(job)  # before BUILDING goes: the ISO is final before it appears in the library
            ok = job.status == "done"  # the stamp step can refuse the image
        if ok:
            (job._new_output / BUILDING).unlink(missing_ok=True)  # the ISO is final: nothing below may leave it marked as building
            _auto_save_project(job)
        else:
            shutil.rmtree(job._new_output, ignore_errors=True)
            shutil.rmtree(UPLOADS_DIR / job._new_output.name, ignore_errors=True)  # the build's input copies, same name
    if job._publish is not None and job.started_at is not None:  # a job that never ran has no part file of its own
        part = _part_path(job._publish)
        if ok:
            if job.kind == "calibrate-export" and job._publish.exists():  # a preset got this name meanwhile: it stays
                job._publish = PRESETS_DIR / f"{_free_preset_slug(job._publish.stem)}.json"
                job.meta["preset_file"] = str(job._publish)
                job.emit(f"[preset] another preset got this name meanwhile, so this one is saved as {job._publish.stem}")
            part.replace(job._publish)
        else:
            part.unlink(missing_ok=True)


def _set_output_disc_id(out_dir: Path, iso_id: str) -> None:
    """Remember the ISO's disc ID in its output folder's meta.json, where the library list and the lookup read it."""
    meta_file = out_dir / "meta.json"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if isinstance(meta, dict) and meta.get("disc_id") != iso_id:
            _write_json_atomic(meta_file, {**meta, "disc_id": iso_id})
    except (OSError, ValueError):
        pass  # no meta.json (or an unreadable one): the ID is still in the ISO itself


AUTO_PROJECT_KINDS = {"generate-hologram": "3D Hologram", "generate-tilt": "Tilt", "generate-2d": "2D Art", "generate-zoetrope": "Zoetrope"}
# What a build is called when nobody typed a name: the form values in index.html and the API defaults.
DEFAULT_OUTPUT_NAMES = ("hologram", "my-holo", "tilt-disc", "tilt-art", "disc-art", "zoetrope-disc", "my-zoetrope")


def _name_key(name: Any) -> str:
    """A name as compared between a build and a project: slug, without the number a "Taken" suggestion adds."""
    return re.sub(r"-\d+$", "", slugify(str(name or ""), "").lower())


def _typed_name(name: str, lib_name: str) -> str:
    """The Project Name of a build if somebody typed it, "" for a form or asset default (app.js makes that from the asset's name)."""
    asset = re.sub(r"[^a-z0-9._-]+", "-", lib_name.lower()).strip("-") or "asset"
    return "" if not _name_key(name) or _name_key(name) in {_name_key(n) for n in (*DEFAULT_OUTPUT_NAMES, asset)} else name


def _set_output_meta(out_dir: Path, **fields: Any) -> None:
    meta_file = out_dir / "meta.json"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if isinstance(meta, dict):
            _write_json_atomic(meta_file, {**meta, **fields})
    except (OSError, ValueError):
        pass


def _auto_save_project(job: "Job") -> None:
    """After a generate job that worked: keep one saved project per (asset, kind), flagged `auto`, so the ISO can be
    linked to the settings that made it. A project the owner saved (no `auto` flag) is never overwritten: if the
    request came from one, only its last_output_id moves. Direction Tests, test patches and jobs without an asset get none.
    Never fails the job."""
    if job.kind not in AUTO_PROJECT_KINDS or job._new_output is None:
        return
    out_dir = job._new_output
    try:
        proj = json.loads((out_dir / "project.json").read_text(encoding="utf-8"))
        lid = str(proj.get("library_item_id") or "")
        kind = str(proj.get("kind") or "")
        if not isinstance(proj, dict) or not lid or not kind or str(proj.get("mode") or "") == "test-patches":
            return
        payload = {k: proj.get(k) for k in ("kind", "mode", "preset", "library_item_id", "library_item_name", "shader_id", "params")}
        payload["last_output_id"] = out_dir.name
        lib_name = str(proj.get("library_item_name") or lid)
        default_name = f"{lib_name} ({AUTO_PROJECT_KINDS[job.kind]})"
        typed = _typed_name(str(proj.get("name") or ""), lib_name)

        def named_so(p: dict[str, Any]) -> bool:
            return not typed or _name_key(p.get("name")) == _name_key(typed)

        target = None
        asked = str(job.meta.get("project_id") or "")
        if asked:
            loaded = load_project(DATA_DIR, asked)
            if loaded and str(loaded.get("library_item_id") or "") == lid and loaded.get("kind") == kind and named_so(loaded):
                target = loaded  # the settings the request was made from (checked: same asset and kind)
        if target is None:
            same = [p for p in list_projects(DATA_DIR, LIBRARY_DIR)
                    if p.get("kind") == kind and str(p.get("library_item_id") or "") == lid]
            if typed:
                target = next((p for p in same if named_so(p)), None)
            else:  # the automatic project, not one that was made for a typed name
                autos = [p for p in same if p.get("auto")]
                target = next((p for p in autos if p.get("name") == default_name), autos[0] if autos else None)
        if target is not None and not target.get("auto"):
            payload = {"last_output_id": out_dir.name}  # the owner's own project: only the link to its latest ISO
        else:
            payload["auto"] = True
        if target is not None:
            payload["id"] = target["id"]
        else:
            payload["name"] = typed or default_name
        saved = save_project(DATA_DIR, LIBRARY_DIR, payload)
        job.meta["project_id"] = saved["id"]
        _set_output_meta(out_dir, project_id=saved["id"])
    except Exception as exc:  # whatever goes wrong here, the finished ISO and the job are not affected
        try:
            job.emit(f"[warning] could not save the project for this disc: {exc}")
        except Exception:
            pass


def find_by_disc_id(iso_id: str) -> Optional[dict[str, Any]]:
    """The output (the ISO) with this disc ID and the batch history entries of its burns, or None.
    {"item": {...} or None, "history": [...]}: the item is None when the ISO was deleted but a burn of it is logged."""
    store = _load_batches_store()
    _backfill_output_ids(store)  # in memory only: links old burns to their output where that is certain
    return _find_by_disc_id(OUTPUTS_DIR, store["batches"], iso_id)


def find_by_disc_serial(disc_serial: str) -> Optional[dict[str, Any]]:
    """The burn (batch history entry) with this per-burn serial, and the ISO it burned."""
    return _find_by_disc_serial(OUTPUTS_DIR, _load_batches_store()["batches"], disc_serial)


HELP_MARKER_RE = re.compile(r"\[help:([a-z0-9-]+)\]")  # in a failure message: the app shows it as a "Learn more" link
DISC_ID_REFUSED = (
    "The picture reaches the rim of the disc, so there is no room for the disc ID. "
    "Make the picture a little smaller or use a measured disc preset. "
    "See Help: Disc ID and Linking (wiki page Disc-ID). [help:disc-id]"
)
DISC_ID_UNKNOWN_PRESET = (
    "HoloBurn does not know the geometry of this disc preset, so it could not keep room at the rim of the disc for the "
    "disc ID, and the picture reaches it. Pick a built-in or measured disc preset. "
    "See Help: Disc ID and Linking (wiki page Disc-ID). [help:disc-id]"
)


def _engine_preset(preset: str) -> tuple[str, Optional[int]]:
    """The preset id to give `holostudio3d --preset` for a DVD image, and the length in sectors the finished image
    is padded to. The engine has no flag to leave the end of the image empty, so it gets a copy of the preset whose
    usableSectors stops DISC_ID_SECTORS early (dvd_geometry.reserve_preset); the strip is added back as zeros after
    the build (_stamp_generated_iso). A preset the app cannot read the geometry of is passed as it is: the image then
    fills the strip, and the stamp step refuses it if the picture is there."""
    try:
        pid, full = reserve_preset(preset, PRESETS_DIR)
    except (ValueError, OSError):
        return preset, None
    return pid, full


def _pad_reserved_tail(job: "Job") -> None:
    """Right after the generator ended: it stopped DISC_ID_SECTORS before the end of the image (see _engine_preset and
    dvd_geometry.solve_geometry_args), so the file is that much short of meta "iso_sectors". Add the strip back, all zero,
    so the image has the length the disc geometry (and a Mixtape splice) expects."""
    full = int(job.meta.get("iso_sectors") or 0)
    iso = job.meta.get("iso")
    if not full or not iso or job.meta.get("media_type") == "bdr":
        return
    path = Path(iso)
    if path.is_file() and path.stat().st_size == (full - DISC_ID_SECTORS) * SECTOR_SIZE:
        with open(path, "r+b") as f:
            f.truncate(full * SECTOR_SIZE)
            f.flush()
            os.fsync(f.fileno())


def _stamp_generated_iso(job: "Job") -> None:
    """Put a disc ID in the last sectors of a DVD image this job built (disc_id.py), unless a Mixtape splice
    already did. The generators keep that strip free (_pad_reserved_tail adds it back as zeros). If the strip still holds picture data the job FAILS (the image is not published): without it the
    disc could not be recognised later. A BD-R image and a file that is not a whole disc image are left alone."""
    iso = job.meta.get("iso")
    if job.kind not in ISO_GENERATION_KINDS or not iso or job.meta.get("media_type") == "bdr":
        return
    path = Path(iso)
    try:
        existing = read_id_from(path)
        iso_id = existing.iso_id if existing else new_disc_id()
        if existing is None:
            if tail_state(path) == "occupied" and path.stat().st_size >= 64 * SECTOR_SIZE and path.stat().st_size % SECTOR_SIZE == 0:
                job.emit(f"[error] {DISC_ID_REFUSED if job.meta.get('iso_sectors') else DISC_ID_UNKNOWN_PRESET}")
                job.returncode = 1
                job.status = "failed"
                return
            if not stamp_iso(path, iso_id, path.stem, warn=lambda m: job.emit(f"[warning] {m}")):
                return
        job.meta["disc_id"] = iso_id
        _set_output_disc_id(path.parent, iso_id)
        job.emit(f"[disc-id] {iso_id} in the last sectors of {path.name}")
    except OSError as exc:
        job.emit(f"[warning] Disc ID not written to {path.name}: {exc}")


def _prepare_burn_serial(job: "Job") -> None:
    """A real DVD burn: give this disc its own serial. The ISO already holds the disc ID block (disc_id.py); its
    serial field is swapped in place, in the same bytes (the 4.7 GB file is not copied or rewritten), right before
    the burn program reads the file, and swapped back when the burn has ended (_release_burn_serial). Never fails the
    burn: if the block is not exactly the one this tool wrote, the disc is burned as the ISO is, without a serial."""
    path = Path(str(job.meta.get("stamp_path") or job.meta.get("iso_path") or ""))
    if not job.meta.get("stamp_serial") or not path.is_file():
        return
    serial = str(job.meta.get("rw_serial") or "") or new_disc_id()  # a rewritable disc keeps the serial it already has
    try:
        written, touched = _swap_disc_serial(path, serial, job.meta.get("media_id"))
    except (OSError, ValueError) as exc:
        written, touched = None, False
        job.emit(f"[warning] {exc}")
    if touched:
        job._serial_iso = path  # the file may have changed (even if the write then failed): release always puts it right
    if written is None or written.disc_serial != serial:
        job.meta["serial_on_disc"] = False
        if touched:
            job.emit(f"[warning] the serial could not be written to {path.name} cleanly: it is burned without a serial.")
        else:
            job.emit(f"[warning] {path.name} has no disc ID block to put a serial in: it is burned as it is, without a serial.")
        return
    job.meta["disc_id"] = written.iso_id
    job.meta["disc_serial"] = serial
    job.meta["serial_on_disc"] = True
    mid_note = f", media ID {written.media_id}" if written.media_id else ""
    again = f" ({job.meta['disc_slot']}'s own serial)" if job.meta.get("disc_slot") else (" (kept from the last burn of this rewritable disc)" if job.meta.get("rw_serial") else "")
    job.emit(f"[disc-id] this disc's serial is {serial}{again} (ISO {written.iso_id}{mid_note}), written into its last {DISC_ID_SECTORS} sectors")


def _release_burn_serial(job: "Job", burner_running: bool = False) -> None:
    """Take the serial out of the ISO file again once the burn has ended, so the file is the same as before and a
    copy of it never carries the serial of a disc it was not burned onto. Left alone while the burn program may
    still be reading the file (the next burn or the next start puts it right)."""
    path, job._serial_iso = job._serial_iso, None
    if path is None:
        return
    if burner_running:
        job.emit(f"[warning] the burn program is still running: the serial stays in {path.name} until the next burn or start.")
        return
    try:
        cleared = _set_disc_serial(path, None)
    except (OSError, ValueError):
        cleared = None
    if cleared is None or cleared.disc_serial is not None:
        job.emit(f"[warning] could not take the serial out of {path.name}; it is put right at the next burn or start.")


def _clear_leftover_serials() -> None:
    """At startup no burn runs, so a serial found in a library ISO is left over from a stop in the middle of a burn."""
    if not OUTPUTS_DIR.is_dir():
        return
    for d in OUTPUTS_DIR.iterdir():
        for iso in [*d.glob("*.iso"), *d.glob(f"{audio_cd.FOLDER}/{audio_cd.PICTURE_FILE}")] if d.is_dir() else []:
            try:
                found = read_id_from(iso)
                if found is not None and found.disc_serial is not None:
                    _set_disc_serial(iso, None)
            except (OSError, ValueError) as exc:
                print(f"[startup] could not clear the disc serial in {iso}: {exc}", flush=True)


def _part_path(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _clean_up_after_a_stop() -> None:
    """At startup no job exists, so every `<name>.iso.part` is left over from a run that stopped midway
    (a generate, a calibration ISO or a Mixtape splice of a finished ISO). They are never listed (the list
    only takes `*.iso`) and nothing could finish them, so they only waste disk space. A splice that had already
    swapped its ISO gets its JSON files put in place. A folder that can't be cleaned never stops the start."""
    shutil.rmtree(MIXTAPE_DIR / DVD_WORK_DIR, ignore_errors=True)  # a DVD conversion that was cut off
    folders = [CALIB_DIR]
    if OUTPUTS_DIR.is_dir():
        folders += [d for d in OUTPUTS_DIR.iterdir() if d.is_dir()]
    for folder in folders:
        try:
            finish_interrupted_swap(folder)
            shutil.rmtree(folder / f"{audio_cd.FOLDER}.part", ignore_errors=True)  # an audio CD build that was cut off
        except OSError as exc:
            print(f"[startup] could not clean up {folder}: {exc}", flush=True)
    _log_interrupted_burns()
    _clear_leftover_serials()


def discprobe_env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{DISC_PROBE_DIR}:{existing}" if existing else str(DISC_PROBE_DIR)
    env["HOME"] = str(DATA_DIR)
    env["XDG_DATA_HOME"] = str(DATA_DIR / ".local" / "share")
    env["PYTHONUNBUFFERED"] = "1"
    return env


# disc-probe's `random --media cd` tells the user to burn the image with cdrdao ("textures come out as noise" otherwise).
# HoloBurn burns a CD image as Mode 1 with xorriso (random data does not care about the sector layout), so the line is hidden.
_CDRDAO_ADVICE = re.compile(r"cdrdao|come out as noise", re.IGNORECASE)


@dataclass
class Job:
    id: str
    kind: str
    title: str
    cmd: list[str]
    cwd: str
    uses_drive: bool = False
    status: str = "queued"  # queued | running | done | failed | cancelled
    returncode: Optional[int] = None
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    logs: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    _proc: Optional[asyncio.subprocess.Process] = field(default=None, repr=False)
    _py_task: Optional[Any] = field(default=None, repr=False)
    _frame_render: Optional[FrameRender] = field(default=None, repr=False)
    _new_output: Optional[Path] = field(default=None, repr=False)  # the output folder made for this job
    _publish: Optional[Path] = field(default=None, repr=False)  # the job writes <this>.part; renamed when it is done
    _subscribers: list[asyncio.Queue] = field(default_factory=list, repr=False)
    # A Mixtape splice of a finished ISO: cancelling is refused once it has committed to the swap (_committed).
    _commit_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _committed: bool = field(default=False, repr=False)
    _serial_iso: Optional[Path] = field(default=None, repr=False)  # a burn put its serial into this ISO's tail; taken out at the end
    _spawned: bool = field(default=False, repr=False)  # the job's program was started
    _burn_record: Optional[dict[str, Any]] = field(default=None, repr=False)  # a real burn's file on disk (_save_burn_record)
    _burn_record_end: str = field(default="", repr=False)  # the status in that file's name, once the burn has ended (_mark_burn_ended)
    _unlogged: bool = field(default=False, repr=False)  # the burn ended but the batch log could not be written: tried again later
    _over: bool = field(default=False, repr=False)  # nothing of the job is left to do (finished_at comes before its records are written)

    def to_dict(self, include_logs: bool = False) -> dict[str, Any]:
        data = {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "uses_drive": self.uses_drive,
            "status": self.status,
            "returncode": self.returncode,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "over": self._over,
            "meta": self.meta,
            "log_lines": len(self.logs),
            "queue_position": self.queue_position(),
        }
        if include_logs:
            data["logs"] = self.logs[-500:]
        return data

    def queue_position(self) -> Optional[int]:
        """Place in line for the lock this job waits on (1 = next to start); None unless it is queued."""
        if self.status != "queued" or self.id not in JOB_ORDER:
            return None
        older = JOB_ORDER[JOB_ORDER.index(self.id) + 1:]  # newest first: what follows was created earlier
        ahead = sum(1 for jid in older if (j := JOBS.get(jid)) is not None and j.status == "queued" and j.uses_drive == self.uses_drive)
        return ahead + 1

    def emit(self, line: str) -> None:
        if self.kind == "calibrate-random" and self.meta.get("media") == "cd" and _CDRDAO_ADVICE.search(line):
            return  # disc-probe's "burn with cdrdao" advice: the app burns the CD image as Mode 1 with xorriso, so it would mislead
        self.logs.append(line)
        if len(self.logs) > 4000:
            self.logs = self.logs[-3000:]
        for q in list(self._subscribers):
            try:
                q.put_nowait({"type": "log", "line": line})
            except asyncio.QueueFull:
                pass

    def emit_status(self) -> None:
        payload = {"type": "status", "status": self.status, "returncode": self.returncode, "over": self._over}
        for q in list(self._subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:  # a slow reader: drop the oldest line, the last status must arrive
                q.get_nowait()
                q.put_nowait(payload)





_LAST_BACKUP_TS = 0.0


def _write_backup_zip(target: io.IOBase) -> None:
    """The backup (batches, settings, presets) into an open file."""
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in (BATCHES_FILE, BATCH_FILE, SETTINGS_FILE, PRESET_META_FILE):
            if f.exists():
                zf.write(f, arcname=f.name)
        if PRESETS_DIR.exists():
            for pf in PRESETS_DIR.glob("*.json"):
                if is_reserve_preset(pf.stem):
                    continue  # made again when needed
                zf.write(pf, arcname=f"presets/{pf.name}")


def _auto_backup_data(force: bool = False, strict: bool = False) -> None:
    global _LAST_BACKUP_TS
    now = time.time()
    if not force and (now - _LAST_BACKUP_TS) < 10.0:
        return
    _LAST_BACKUP_TS = now
    try:
        _snapshot("holoburn-data", 20)
    except Exception:
        if strict:
            raise


def _snapshot(prefix: str, keep: int) -> Path:
    """A new backup zip in the backups folder. Only the newest `keep` with this name are kept."""
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    zpath = BACKUPS_DIR / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    part = BACKUPS_DIR / f".{zpath.name}.{threading.get_ident()}.part"  # renamed when complete: never a half zip
    try:
        with os.fdopen(os.open(part, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600), "w+b") as f:  # it holds the API tokens
            _write_backup_zip(f)
        part.replace(zpath)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    for old in sorted(BACKUPS_DIR.glob(f"{prefix}-*.zip"))[:-keep]:
        old.unlink(missing_ok=True)
    return zpath


_DAMAGED_JSON = (ValueError, TypeError, AttributeError, KeyError, OverflowError)


def _set_aside(path: Path) -> Path:
    """Keep a copy of a damaged state file next to it, before it is written again."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    aside = path.with_name(f"{path.stem}.damaged-{stamp}{path.suffix}")
    n = 1
    while aside.exists():
        n += 1
        aside = path.with_name(f"{path.stem}.damaged-{stamp}-{n}{path.suffix}")
    try:
        if path == SETTINGS_FILE:  # it can hold API tokens
            os.close(os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            shutil.copyfile(path, aside)
        else:
            shutil.copy2(path, aside)
    except OSError:
        aside.unlink(missing_ok=True)  # a full disk: no half copies
        raise
    return aside


def _json_object(raw: bytes) -> Optional[dict[str, Any]]:
    """The JSON object in the bytes of a state file, None when they are damaged."""
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


def _damaged_copy(path: Path) -> Path:
    """The copy kept of a damaged state file as it is now. Made once: these files are read all the time."""
    raw = path.read_bytes()
    for aside in path.parent.glob(f"{path.stem}.damaged-*{path.suffix}"):
        if aside.read_bytes() == raw:
            return aside
    aside = _set_aside(path)
    logging.getLogger("holoburn").error("%s is damaged, so the defaults are used; a copy is kept as %s", path.name, aside.name)
    return aside


def _read_state(path: Path, to_change: bool = False) -> dict[str, Any]:
    """The JSON object in a state file, {} when there is no file or it is damaged (a copy is kept).
    With `to_change` the caller writes the file next: then a file that cannot be read or copied is an error, so that
    a save never replaces what it did not see."""
    try:
        raw = path.read_bytes()
        doc = _json_object(raw)
        if doc is not None:
            return doc
        _damaged_copy(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        if to_change:
            raise HTTPException(status_code=500, detail=f"{path.name} in the data folder cannot be read or copied ({exc.strerror or exc}). Nothing was saved.") from exc
    return {}


def _load_preset_meta(to_change: bool = False) -> dict[str, Any]:
    return _read_state(PRESET_META_FILE, to_change)


def _save_preset_meta(meta: dict[str, Any]) -> None:
    _write_json_atomic(PRESET_META_FILE, meta)
    _auto_backup_data(force=True)

# A new 3D hologram is 26 mm wide: the largest whole-mm square that leaves a CD's worth (700 MB) of Mixtape data
# in the outer ring of a DVD clear. Saved projects keep their own width.
HOLO_DEFAULT_WIDTH = 26.0
HOLO_DEFAULT_SEAM_FEATHER = 4.0  # mm, the page's slider starts here
# What a hologram used before the Settings defaults applied to REST, CLI and MCP: still used for test patches, and for
# projects saved without these values.
HOLO_FIXED_DEFAULTS: dict[str, Any] = {
    "patterns": "ladder", "off_mode": "dark", "detail": 0.05, "distance": 40.0, "views": 3, "turn": 6.0, "no_test": False,
    "width": HOLO_DEFAULT_WIDTH, "large": False, "move_x": 0.0, "move_y": 0.0,
}
# Settings > Defaults > coverage: (width, large, move_x, move_y). Mirrors HOLO_SIZE_PRESETS in app.js; "custom" has none.
HOLO_COVERAGE: dict[str, tuple[float, bool, float, float]] = {
    "small": (20.0, False, 0.0, 0.0), "medium": (HOLO_DEFAULT_WIDTH, False, 0.0, 0.0), "large": (65.0, True, 0.0, 0.0),
    "upper": (110.0, True, 0.0, -8.0), "full": (116.0, True, 0.0, -30.0),
}
# How far a hologram's box may reach into the Mixtape ring before it counts as overlapping.
MIXTAPE_OVERLAP_TOLERANCE_MM = 0.1

BURN_ENGINES = ("auto", "growisofs", "xorriso")
DEFAULT_SETTINGS: dict[str, Any] = {
    "burn_engine": "auto",  # auto | growisofs | xorriso (bluray.pick_burn_engine)
    "show_all_presets": False,
    "burn_speed": 2,
    "burn_dummy": False,
    "burn_eject": True,
    "cal_burn_speed": 2,
    "cal_timing_speed": "",
    "cal_geo_speed": "",
    "cd_geo_mode": "auto",
    "cal_preset_name": "",
    "cal_quadratic": False,
    "default_preset": "dvd-5-120mm",
    "default_patterns": "ladder",
    "default_off_mode": "dark",
    "default_detail": 0.05,
    "default_distance": 40.0,
    "default_coverage": "medium",
    "default_views": 3,
    "default_turn": 6.0,
    "default_no_test": True,
    "disc_grid_mm": 5.0,
    "max_queued_jobs": 4,
    "max_iso_storage_gb": 50,
    "delete_iso_after_burn": False,
    "rw_burn_approval": "ask",  # ask | never: whether a burn onto a rewritable disc asks for approval (write-once discs always ask)
    "iso_auto_clean": "never",  # always | ask | never: free room for a build by deleting old burned, rebuildable ISOs
    "ui_theme": "dark",
    "ui_scheme": "ultraviolet",
    "preview_quality": "medium",
    "model_optimize_budget": 80000,
    "depth_engine": "auto",
    "hf_api_token": "",
    "ai_enabled": False,
    "ai_image_provider": "openai",
    "ai_image_api_key": "",
    "ai_image_model": "",
    "ai_image_endpoint": "",
    "ai_3d_provider": "meshy",
    "ai_3d_api_key": "",
    "ai_3d_model": "",
    "ai_3d_endpoint": "",
    # Winning L/R test-tile pair per disc preset (preset id -> "A5,66"), used by 2-view holograms.
    "lr_pairs": {},
}

# WebGL draws these budgets easily; they mainly bound the JSON payload size.
# Most Sketchfab-style models stay under "medium" and are sent undecimated,
# which also keeps their UVs (and therefore the real texture) intact.
PREVIEW_QUALITY_FACES: dict[str, int] = {
    "low": 20000,
    "medium": 60000,
    "high": 150000,
    "ultra": 400000,
}


def _preview_target_faces(quality: Optional[str] = None) -> int:
    q = (quality or str(_load_settings().get("preview_quality") or "medium")).strip().lower()
    return PREVIEW_QUALITY_FACES.get(q, PREVIEW_QUALITY_FACES["medium"])


def _preview_target_splats(quality: Optional[str] = None) -> int:
    q = (quality or str(_load_settings().get("preview_quality") or "medium")).strip().lower()
    return PREVIEW_QUALITY_SPLATS.get(q, PREVIEW_QUALITY_SPLATS["medium"])


def _default_settings() -> dict[str, Any]:
    return dict(DEFAULT_SETTINGS)


def _note_first_start() -> None:
    """Once per data folder (install.json marks it as done). A folder that 1.8.0 or earlier already used gets no Max ISO
    storage limit: the limit is new, and the ISOs it holds could be over the default. Never stops the start."""
    marker = DATA_DIR / "install.json"
    if drive_backend.mock_mode() or marker.exists():
        return
    try:
        if SETTINGS_FILE.exists():
            saved = _json_object(SETTINGS_FILE.read_bytes())
            if saved is None:
                return  # damaged: look again at the next start
        else:
            saved = {}
        used = SETTINGS_FILE.exists() or BATCH_FILE.exists() or BATCHES_FILE.exists() or any(
            d.is_dir() and any(d.iterdir()) for d in (OUTPUTS_DIR, LIBRARY_DIR))
        if used and "max_iso_storage_gb" not in saved:
            _write_json_atomic(SETTINGS_FILE, {**saved, "max_iso_storage_gb": 0})
        _write_json_atomic(marker, {"first_start": app.version})
    except OSError as exc:
        logging.getLogger("holoburn").warning("could not note the first start of the data folder: %s", exc)


SIMULATION_REMOVED = ("Simulation was removed in HoloBurn 2.0. You had it on, but Burn now writes a real disc. "
                      "Confirm this once in HoloBurn, on the ISOs & Burn tab, then burn again.")


def simulation_notice() -> bool:
    """True while a Simulation switch saved by 1.8.0 is still on: no real burn starts before the owner has acknowledged
    that it is gone (POST /api/settings/simulation-ack). The mock drive keeps its test burn."""
    return not drive_backend.mock_mode() and bool(_load_settings().get("burn_dummy"))


BDR_LAYOUT = 2  # meta.json bdr_layout: the byte order of a Blu-ray picture; images without it were built wrong
OLD_BDR_WARNING = ("This Blu-ray image was built with HoloBurn 1.8.0 or earlier, which put parts of the picture in the "
                   "wrong places. Rebuild it before you burn it.")


def old_bdr_warning(meta: dict[str, Any], media_type: str) -> str:
    """A warning (not a block) for a Blu-ray picture built by 1.8.0 or earlier, else ""."""
    return OLD_BDR_WARNING if media_type == "bdr" and meta.get("kind") and meta.get("bdr_layout") != BDR_LAYOUT else ""


def _load_settings(to_change: bool = False) -> dict[str, Any]:
    base = _default_settings()
    base.update((k, v) for k, v in _read_state(SETTINGS_FILE, to_change).items() if v is not None)
    if base["burn_engine"] == "growisofs" and not base.get("burn_engine_picked"):
        base["burn_engine"] = "auto"  # saved before "Automatic" existed: it was only the default
    return base


def _merge_settings(cur: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Put the settings of `data` that are allowed into `cur`. A choice that does not exist is left out."""
    if data.get("burn_engine") in BURN_ENGINES:
        cur["burn_engine"] = data["burn_engine"]
        cur["burn_engine_picked"] = True
    if "burn_speed" in data and data["burn_speed"] is not None:
        cur["burn_speed"] = max(1, min(16, int(data["burn_speed"])))
    if "cal_burn_speed" in data and data["cal_burn_speed"] is not None:
        cur["cal_burn_speed"] = max(1, min(16, int(data["cal_burn_speed"])))
    # Outside the mock drive only the acknowledgement turns off a Simulation switch left by 1.8.0.
    if "burn_dummy" in data and data["burn_dummy"] is not None and drive_backend.mock_mode():
        cur["burn_dummy"] = bool(data["burn_dummy"])
    for bkey in ("burn_eject", "cal_quadratic", "default_no_test", "show_all_presets", "delete_iso_after_burn"):
        if bkey in data and data[bkey] is not None:
            cur[bkey] = bool(data[bkey])
    if data.get("iso_auto_clean") in ISO_AUTO_CLEAN_MODES:
        cur["iso_auto_clean"] = data["iso_auto_clean"]
    if data.get("rw_burn_approval") in RW_BURN_APPROVAL_MODES:
        cur["rw_burn_approval"] = data["rw_burn_approval"]
    for key in ("cal_timing_speed", "cal_geo_speed", "cal_preset_name", "default_preset"):
        if key in data and data[key] is not None:
            cur[key] = str(data[key]).strip()[:80]
    if "cd_geo_mode" in data and data["cd_geo_mode"] in cd_rings.MODES:
        cur["cd_geo_mode"] = data["cd_geo_mode"]
    if "default_patterns" in data and data["default_patterns"] in ("ladder", "classic"):
        cur["default_patterns"] = data["default_patterns"]
    if "default_off_mode" in data and data["default_off_mode"] in ("dark", "fixed", "mix"):
        cur["default_off_mode"] = data["default_off_mode"]
    if "default_detail" in data and data["default_detail"] is not None:
        cur["default_detail"] = max(gen_limits.LIMITS["detail"][0], min(gen_limits.LIMITS["detail"][1], float(data["default_detail"])))
    if "default_distance" in data and data["default_distance"] is not None:
        cur["default_distance"] = max(15.0, min(100.0, float(data["default_distance"])))
    if "default_coverage" in data and data["default_coverage"] in ("small", "medium", "ring", "large", "upper", "full", "custom"):
        cur["default_coverage"] = data["default_coverage"]
    if "default_views" in data and data["default_views"] is not None:
        cur["default_views"] = max(2, min(7, int(data["default_views"])))
    if "default_turn" in data and data["default_turn"] is not None:
        cur["default_turn"] = max(1.0, min(30.0, float(data["default_turn"])))
    if "disc_grid_mm" in data and data["disc_grid_mm"] is not None:
        cur["disc_grid_mm"] = max(1.0, min(20.0, float(data["disc_grid_mm"])))
    for lkey, lmax in (("max_queued_jobs", 100), ("max_iso_storage_gb", 100000)):
        if lkey in data and data[lkey] is not None:
            try:
                cur[lkey] = max(0, min(lmax, int(data[lkey])))
            except (TypeError, ValueError):
                pass
    if "ui_theme" in data and data["ui_theme"] in ("dark", "light"):
        cur["ui_theme"] = data["ui_theme"]
    if "ui_scheme" in data and data["ui_scheme"] in ("ultraviolet", "cobalt", "plasma", "lagoon"):
        cur["ui_scheme"] = data["ui_scheme"]
    if "preview_quality" in data and data["preview_quality"] in ("low", "medium", "high", "ultra"):
        cur["preview_quality"] = data["preview_quality"]
    if "model_optimize_budget" in data and data["model_optimize_budget"] is not None:
        try:
            cur["model_optimize_budget"] = max(15000, min(250000, int(data["model_optimize_budget"])))
        except (TypeError, ValueError):
            pass
    if "depth_engine" in data and data["depth_engine"] in ("auto", "local", "hf_api"):
        cur["depth_engine"] = data["depth_engine"]
    if "hf_api_token" in data and data["hf_api_token"] is not None:
        cur["hf_api_token"] = str(data["hf_api_token"]).strip()[:200]
    if "ai_enabled" in data and data["ai_enabled"] is not None:
        cur["ai_enabled"] = bool(data["ai_enabled"])
    if "ai_image_provider" in data and str(data["ai_image_provider"]).strip().lower() in AI_IMAGE_PROVIDERS:
        cur["ai_image_provider"] = str(data["ai_image_provider"]).strip().lower()
    if "ai_3d_provider" in data and str(data["ai_3d_provider"]).strip().lower() in AI_MESH_PROVIDERS:
        cur["ai_3d_provider"] = str(data["ai_3d_provider"]).strip().lower()
    for akey in ("ai_image_api_key", "ai_image_model", "ai_image_endpoint", "ai_3d_api_key", "ai_3d_model", "ai_3d_endpoint"):
        if akey in data and data[akey] is not None:
            cur[akey] = str(data[akey]).strip()[:300]
    return cur


def _save_settings(data: dict[str, Any]) -> dict[str, Any]:
    cur = _merge_settings(_load_settings(to_change=True), data)
    _write_json_atomic(SETTINGS_FILE, cur)
    _auto_backup_data()
    return cur


BATCH_WORDS = [
    "AMBER", "COBALT", "PRISM", "QUARTZ", "FALCON", "ORBIT", "NOVA", "SPARK",
    "LUNAR", "SOLAR", "DELTA", "SIGMA", "ZENITH", "VERTEX", "AURORA", "CIPHER",
    "DRIFT", "FLARE", "HELIX", "IONIC", "JADE", "ONYX", "PULSE", "VECTOR",
]
DEFAULT_BATCH_ID = "BATCH-1"
BATCH_TOTAL_MAX = 10_000  # every disc of a rewritable batch is a row in the answers
HISTORY_MAX = 50
VALID_OUTCOMES = ("good", "void", "calibration", "bad")


def _gen_batch_code(existing_ids: set[str]) -> str:
    import random
    for _ in range(100):
        code = f"{random.choice(BATCH_WORDS)}-{random.randint(1, 9)}"
        if code not in existing_ids:
            return code
    return f"BOX-{uuid.uuid4().hex[:4].upper()}"


# Disc IDs inside a batch: "ONYX-5·2" is disc 2 of batch ONYX-5. The middle dot reads cleanly next to the hyphen of the
# batch code (ONYX-5-2 would not say where the code ends), is the plain way to number a part of a code, and is safe in JSON
# (UTF-8) and in form fields. The API also takes the bare number, or "ONYX-5.2", "ONYX-5:2", "ONYX-5#2".
DISC_SEP = "\u00b7"
_RW_NAME = re.compile(r"\b(BD-?RE|DVD[+-]?RW|CD-?RW|DVD-?RAM)\b", re.IGNORECASE)
_DISC_REF = re.compile(r"(?:(.+?)\s*[\u00b7.:#/ -]\s*)?(\d+)")


def disc_ref(batch_id: str, no: int) -> str:
    """The ID of one disc of a batch, e.g. "ONYX-5·2"."""
    return f"{batch_id}{DISC_SEP}{int(no)}"


def _derive_rewritable(b: dict[str, Any]) -> bool:
    """A batch with no `rewritable` yet: rewritable when its name says so (BD-RE, DVD+RW, ...) or it already reused a disc."""
    if _RW_NAME.search(str(b.get("name") or "")):
        return True
    return any(isinstance(h, dict) and (h.get("rewrite_of") or h.get("rewritten")) for h in (b.get("history") or []))


def _off_batch(e: dict[str, Any]) -> bool:
    """True for a logged burn that never used a blank of its batch: the disc is counted in another batch, or it was another
    kind of disc than the batch holds (`uncounted`)."""
    return e.get("rewrite_of") == "other_batch" or bool(e.get("uncounted"))


def _number_history(hist: list[dict[str, Any]], slots: dict[str, str], rewritable: bool, total: int, counted: int) -> None:
    """Give old history entries their disc number (in place). Write-once: the next numbers in order. Rewritable: the slot
    of the entry's disc serial (a serial not seen before takes the lowest free slot); an entry with no serial is left alone."""
    if rewritable:
        for e in hist:
            if e.get("disc_no") or not e.get("disc_serial") or _off_batch(e):
                continue
            no = next((int(k) for k, v in slots.items() if v == e["disc_serial"]), None)
            if no is None:
                no = next((n for n in range(1, total + 1) if str(n) not in slots), None)
                if no is None:
                    continue
                slots[str(no)] = e["disc_serial"]
            e["disc_no"] = no
        return
    todo = [e for e in hist if not e.get("disc_no") and not e.get("uncounted")]
    if todo:
        top = max([int(e.get("disc_no") or 0) for e in hist] + [0])
        base = max(top, counted - len(todo))
        for i, e in enumerate(todo, 1):
            e["disc_no"] = base + i


def next_disc_no(b: dict[str, Any]) -> int:
    """The number the next burn of a write-once batch takes."""
    top = max([int(e.get("disc_no") or 0) for e in (b.get("history") or []) if isinstance(e, dict)] + [0])
    return max(top, int(b.get("burned_good", 0)) + int(b.get("void_discs", 0))) + 1


def _slot_holding(b: dict[str, Any], no: int) -> Optional[dict[str, Any]]:
    """The newest burn of slot `no` of a rewritable batch: what the disc holds now."""
    return next((e for e in reversed(b.get("history") or []) if isinstance(e, dict) and int(e.get("disc_no") or 0) == no
                 and not _off_batch(e)), None)


def rw_slots(b: dict[str, Any]) -> list[dict[str, Any]]:
    """The fixed disc slots 1..total of a rewritable batch, each with its ID, its serial (None until the slot is first
    burned) and what it holds now. [] for a write-once batch."""
    if not b.get("rewritable"):
        return []
    out = []
    for no in range(1, max(0, int(b.get("total", 0))) + 1):
        e = _slot_holding(b, no)
        holding = ""
        if e:
            holding = str(e.get("library_item_name") or "") or (Path(str(e.get("iso_name") or "")).stem) or str(e.get("label") or "")
        out.append({"no": no, "id": disc_ref(str(b.get("id")), no), "serial": (b.get("slots") or {}).get(str(no)), "used": e is not None,
                    "holding": holding, "outcome": e.get("outcome") if e else None, "ts": e.get("ts") if e else None, "entry_id": e.get("id") if e else None})
    return out


def _default_slot(slots: list[dict[str, Any]]) -> dict[str, Any]:
    """The slot to preselect: one never used, else one with a serial but no burn in the log (it may hold an old burn), else
    the one whose content is the oldest."""
    unused = [s for s in slots if not s["used"]]
    return next((s for s in unused if not s["serial"]), None) or next(iter(unused), None) or min(slots, key=lambda s: (float(s.get("ts") or 0), s["no"]))


def parse_disc_ref(b: dict[str, Any], ref: Any) -> int:
    """A slot number from "2", 2, "ONYX-5·2" and the like. ValueError (a sentence for the user) when it is not one of the batch's."""
    text = str(ref).strip()
    m = _DISC_REF.fullmatch(text)
    total = int(b.get("total", 0))
    if not m or (m.group(1) and m.group(1).strip().upper() != str(b.get("id")).upper()):
        raise ValueError(f"'{text}' is not a disc of batch {b.get('id')}: use a number 1-{total} or an ID like {disc_ref(str(b.get('id')), 1)}")
    no = int(m.group(2))
    if not 1 <= no <= total:
        raise ValueError(f"Batch {b.get('id')} has discs 1-{total}, not {no}")
    return no


def resolve_rw_slot(b: dict[str, Any], ref: Any = "", serial: str = "") -> Optional[dict[str, Any]]:
    """Which slot of a rewritable batch a burn goes to: the one asked for (`ref`, how "chosen"), else the one whose serial
    is on the disc (how "detected"), else the preselected one (how "default"). None for a write-once batch or one with no
    slots. Raises ValueError for a `ref` that is not a slot."""
    slots = rw_slots(b)
    if not slots:
        return None
    detected = next((s for s in slots if serial and s["serial"] == serial), None)
    if ref not in (None, ""):
        slot, how = slots[parse_disc_ref(b, ref) - 1], "chosen"
    elif detected is not None:
        slot, how = detected, "detected"
    else:
        slot, how = _default_slot(slots), "default"
    return {**slot, "how": how, "detected": detected["id"] if detected else None}


def disc_slot_text(slot: dict[str, Any]) -> str:
    """"ONYX-5·2, holding Goku" / "ONYX-5·3, not used yet"."""
    return f"{slot['id']}, " + (f"holding {slot['holding']}" if slot.get("used") else "not used yet")


def _slot_serial(b: dict[str, Any], no: int) -> str:
    """The stable 8-character serial of a slot (made the first time it is needed; the caller saves the batch)."""
    slots = b.setdefault("slots", {})
    if not is_valid_disc_id(str(slots.get(str(no)) or "")):
        slots[str(no)] = new_disc_id()
    return str(slots[str(no)])


def _slot_for_serial_any(serial: str) -> Optional[dict[str, Any]]:
    """The slot of any rewritable batch that has this disc serial, or None."""
    if not serial:
        return None
    for b in _load_batches_store()["batches"]:
        for s in rw_slots(b):
            if s["serial"] == serial:
                return {"batch_id": b["id"], "no": s["no"], "id": s["id"], "holding": s["holding"], "used": s["used"]}
    return None


def _batch_out(b: dict[str, Any]) -> dict[str, Any]:
    """A batch for the API: with its disc slots when it is rewritable."""
    if b.get("rewritable"):
        slots = rw_slots(b)
        if slots:
            _default_slot(slots)["preselected"] = True  # the slot a burn takes when the disc cannot say which it is
        b["discs"] = slots
    for h in b.get("history") or []:
        if isinstance(h, dict) and h.get("disc_no"):
            h["disc_id"] = disc_ref(str(b.get("id")), int(h["disc_no"]))
    return b


def _trim_history(hist: list[Any], rewritable: bool) -> list[Any]:
    """The log keeps the last 50 burns, and for a rewritable batch also the newest burn of each disc: what it holds now."""
    old = hist[:-HISTORY_MAX]
    if not rewritable or not old:
        return hist[-HISTORY_MAX:]
    keep, seen = [], set()
    for e in reversed(hist):
        disc = (e.get("disc_no") or e.get("disc_serial")) if not _off_batch(e) else None
        keep.append(bool(disc) and disc not in seen)
        seen.add(disc)
    keep.reverse()
    return [e for e, k in zip(old, keep) if k] + hist[-HISTORY_MAX:]


def _check_batch_total(total: Any) -> None:
    if isinstance(total, int) and total > BATCH_TOTAL_MAX:
        raise HTTPException(status_code=400, detail=f"A batch can have at most {BATCH_TOTAL_MAX} discs")


def _normalize_batch(b: dict[str, Any], code: str = "") -> dict[str, Any]:
    total = min(BATCH_TOTAL_MAX, max(0, int(b.get("total", 50))))
    good = max(0, int(b.get("burned_good", 0)))
    void = max(0, int(b.get("void_discs", 0)))
    in_drive = bool(b.get("in_drive", False))
    remaining = max(0, total - good - void)
    in_spindle = max(0, remaining - (1 if in_drive and remaining > 0 else 0))
    media_kind = str(b.get("media") or "").strip().lower()
    if media_kind not in media_kinds.MEDIA_KINDS:
        media_kind = ""
    try:  # a CD batch keeps the ATIP capacity of its blank (sectors); None = not read yet
        capacity = int(b.get("capacity_sectors") or 0)
    except (TypeError, ValueError):
        capacity = 0
    rewritable = b["rewritable"] if isinstance(b.get("rewritable"), bool) else _derive_rewritable(b)
    hist = []
    for h in _trim_history(list(b.get("history") or []), rewritable):
        item = dict(h)
        if not item.get("id"):
            item["id"] = uuid.uuid4().hex[:8]
        if item.get("outcome") not in VALID_OUTCOMES:
            item["outcome"] = "void"
        hist.append(item)
    slots = {str(int(k)): str(v) for k, v in dict(b.get("slots") or {}).items() if str(k).isdigit() and int(k) >= 1 and is_valid_disc_id(str(v))}
    _number_history(hist, slots, rewritable, total, good + void)
    return {
        "id": str(b.get("id") or code or DEFAULT_BATCH_ID).strip().upper()[:24],
        "archived": b.get("archived") is True,  # out of the batch list, its burn log stays; never the active batch
        "name": str(b.get("name") or "Verbatim AZO DVD-R").strip()[:80],
        "total": total,
        "burned_good": good,
        "void_discs": void,
        "in_drive": in_drive and remaining > 0,
        "remaining": remaining,
        "in_spindle": in_spindle,
        "notes": str(b.get("notes") or "").strip()[:300],
        "calibrated": bool(b.get("calibrated", False)),
        "calibrated_preset": str(b.get("calibrated_preset") or "").strip()[:80],
        "media_id": clean_media_id(b.get("media_id")),  # the MID of the spindle ("" = not known yet)
        "media": media_kind,  # "dvd", "bdr" or "cd"; "" for an old batch: _batch_media guesses
        "capacity_sectors": capacity if capacity > 0 else None,  # CD: the blank's ATIP capacity
        "rewritable": rewritable,  # True: fixed disc slots 1..total that are burned again; False: each burn takes the next number
        "slots": slots,  # rewritable: slot number -> the stable serial of that disc
        "history": hist,
    }


def _default_batch() -> dict[str, Any]:
    return {
        "id": DEFAULT_BATCH_ID,
        "name": "My discs",
        "total": 50,
        "burned_good": 0,
        "void_discs": 0,
        "in_drive": False,
        "notes": "",
        "history": [],
    }


# Held over every read-modify-write of the batch store. The event loop and worker threads both take it: never await under it.
_BATCHES_LOCK = threading.RLock()


def _batch_locked(fn: Any) -> Any:
    """Run a (not async) function under the batch store lock."""
    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        with _BATCHES_LOCK:
            return fn(*args, **kwargs)

    return run


def _active_batch(batches: list[dict[str, Any]], active_id: Any) -> dict[str, Any]:
    """The batch active_id names, else the first one that is not archived. The active batch is never archived."""
    active = next((b for b in batches if b["id"] == active_id), None) or next((b for b in batches if not b["archived"]), batches[0])
    active["archived"] = False
    return active


def _parse_batches(raw: bytes) -> Optional[dict[str, Any]]:
    """The store in the bytes of a batches.json, None when it holds no batch. Raises _DAMAGED_JSON when it is damaged."""
    store = json.loads(raw)
    batches = store.get("batches") or []
    if not batches:
        return None
    normed = [_normalize_batch(b) for b in batches]
    return {"active_id": _active_batch(normed, store.get("active_id"))["id"], "batches": normed}


def _batches_from_backup() -> Optional[tuple[str, dict[str, Any]]]:
    """(backup name, store) from the newest backup that holds a readable batches.json."""
    for zpath in sorted(BACKUPS_DIR.glob("holoburn-data-*.zip"), reverse=True):
        try:
            with zipfile.ZipFile(zpath) as zf:
                store = _parse_batches(zf.read(BATCHES_FILE.name))
        except Exception:
            continue
        if store:
            return zpath.name, store
    return None


def _with_newer_active_batch(backup: str, store: dict[str, Any]) -> dict[str, Any]:
    """The restored store with the active batch from batch.json, when that was written after the backup (backups are
    throttled, so the last changes may be only there). A batch.json that is not used is set aside: the save replaces it."""
    try:
        newer = BATCH_FILE.stat().st_mtime >= (BACKUPS_DIR / backup).stat().st_mtime
        batch = _normalize_batch(json.loads(BATCH_FILE.read_bytes()), DEFAULT_BATCH_ID)
    except FileNotFoundError:
        return store
    except _DAMAGED_JSON:
        newer = False
    if not newer:
        _set_aside(BATCH_FILE)
        return store
    others = [b for b in store["batches"] if b["id"] != batch["id"]]
    return {"active_id": batch["id"], "batches": [*others, batch]}


@_batch_locked
def _load_batches_store() -> dict[str, Any]:
    # Only a missing file means "no batches yet". Another OSError is raised: a store that cannot be read is never rebuilt.
    log = logging.getLogger("holoburn")
    try:
        store = _parse_batches(BATCHES_FILE.read_bytes())
        if store:
            return store
    except FileNotFoundError:
        pass
    except _DAMAGED_JSON as exc:
        aside = _set_aside(BATCHES_FILE)
        log.error("%s is damaged (%s); a copy is kept as %s", BATCHES_FILE.name, exc, aside.name)
        found = _batches_from_backup()
        if found:
            log.error("batches restored from the backup %s", found[0])
            return _save_batches_store(_with_newer_active_batch(*found))
        log.error("no backup has readable batches: rebuilding from %s", BATCH_FILE.name)
    # Migrate single batch.json if present
    try:
        first = _normalize_batch(json.loads(BATCH_FILE.read_bytes()), DEFAULT_BATCH_ID)
    except FileNotFoundError:
        first = _default_batch()
    except _DAMAGED_JSON as exc:
        aside = _set_aside(BATCH_FILE)
        log.error("%s is damaged (%s); a copy is kept as %s", BATCH_FILE.name, exc, aside.name)
        first = _default_batch()
    return _save_batches_store({"active_id": first["id"], "batches": [first]})


def _json_file_holds(path: Path, doc: Any) -> bool:
    try:
        return json.loads(path.read_text(encoding="utf-8")) == doc
    except (OSError, ValueError):
        return False


@_batch_locked
def _save_batches_store(store: dict[str, Any]) -> dict[str, Any]:
    batches = [_normalize_batch(b) for b in (store.get("batches") or [])]
    if not batches:
        batches = [_normalize_batch(_default_batch())]
    active = _active_batch(batches, store.get("active_id"))
    out = {"active_id": active["id"], "batches": batches}
    # Pages read through here. Writing (and backing up) only a change keeps reads from rotating every backup away.
    if _json_file_holds(BATCHES_FILE, out) and _json_file_holds(BATCH_FILE, active):
        return out
    _write_json_atomic(BATCHES_FILE, out)
    _write_json_atomic(BATCH_FILE, active)
    _auto_backup_data()
    return out


def _load_batch() -> dict[str, Any]:
    store = _load_batches_store()
    return next((b for b in store["batches"] if b["id"] == store["active_id"]), store["batches"][0])


def _batch_by_id(batch_id: str) -> Optional[dict[str, Any]]:
    return next((b for b in _load_batches_store()["batches"] if b["id"] == batch_id), None)


def _job_batch(job: "Job") -> Optional[dict[str, Any]]:
    """The batch that was active when the job started, None when it is gone (no other batch is charged instead)."""
    batch_id = job.meta.get("batch_id")
    return _batch_by_id(str(batch_id)) if batch_id else _load_batch()


@_batch_locked
def _save_batch(data: dict[str, Any]) -> dict[str, Any]:
    """Write one batch back. It does not switch the active batch; only a new one becomes active, and archiving the active
    one makes the batch that was burned to last active."""
    store = _load_batches_store()
    bid = data.get("id") or store["active_id"]
    norm = _normalize_batch(data, bid)
    replaced = False
    for idx, b in enumerate(store["batches"]):
        if b["id"] == bid:
            store["batches"][idx] = norm
            replaced = True
            break
    if not replaced:
        store["batches"].append(norm)
        store["active_id"] = norm["id"]
    if norm["archived"] and store["active_id"] == norm["id"]:
        others = [b for b in store["batches"] if not b["archived"]]
        if others:
            store["active_id"] = max(others, key=lambda b: max((float(h.get("ts") or 0) for h in b["history"]), default=0.0))["id"]
        else:
            norm["archived"] = False
    _save_batches_store(store)
    return norm


def _known_bd_preset(b: dict[str, Any]) -> str:
    """The built-in, burn-verified preset of a BD batch's stock (by its media ID), or ""."""
    if _batch_media(b) != "bdr":
        return ""
    return builtin_bd_preset_for_media_id(b.get("media_id")) or ""


def _is_bd_timing_preset(preset: str) -> bool:
    """A BD preset saved by the zone timing of an old calibration: at CLV that pins the spiral's shape, not its scale
    (the pitch was assumed), so a burn-verified stock preset replaces it."""
    if not preset or "/" in preset or preset.startswith("."):
        return False
    try:
        data = json.loads((PRESETS_DIR / f"{preset}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and (data.get("measured") or {}).get("method") == "zones"


def calibrated_preset() -> str:
    """The active batch's disc preset, or "" when the batch is not calibrated. A BD stock with a burn-verified
    preset (holodisc / DiscImageStudio, by media ID) has it from the start; it also replaces an old timing-only one."""
    b = _load_batch()
    measured = str(b.get("calibrated_preset") or "") if b.get("calibrated") else ""
    known = _known_bd_preset(b)
    if known and (not measured or _is_bd_timing_preset(measured)):
        return known
    return measured


def work_preset() -> str:
    """The preset to build with when none is asked for. The web UI picks the same way (loadPresets in app.js)."""
    measured = calibrated_preset()
    if measured:
        return measured
    b = _load_batch()
    if _batch_media(b) == "cd":
        cap = b.get("capacity_sectors")
        short = isinstance(cap, int) and 0 < cap < media_kinds.CD_SHORT_BELOW_SECTORS
        return media_kinds.CD_SHORT_PRESET if short else media_kinds.CD_DEFAULT_PRESET
    return str(_load_settings().get("default_preset") or "dvd-5-120mm")


def refuse_2d_only(kind: str, what: str = "") -> None:
    """The one shared 400 for a generator that needs a holographic kind (DVD, BD-R) when the preset is a CD's."""
    try:
        media_kinds.refuse_2d_only(kind, what)
    except media_kinds.MediaKindRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def preset_mismatch(preset: str) -> str:
    """A warning when a disc is built with other settings than the batch's measured ones, else ""."""
    measured = calibrated_preset()
    if not preset or not measured or preset == measured:
        return ""
    if media_kinds.preset_media(preset, PRESETS_DIR) != media_kinds.preset_media(measured, PRESETS_DIR):
        return ""  # another kind of disc: the media guardrail covers that
    return (f"This disc is built for preset {preset}, but your discs are measured as {measured}. "
            "The picture can come out scrambled or missing.")


PRESET_ID_RE = re.compile(r"file:[A-Za-z0-9][A-Za-z0-9._-]*:[^\x00-\x1f]{1,200}|[A-Za-z0-9][^/\\,\x00-\x1f]{0,199}")
GRATINGS_RE = re.compile(r"(?:0[xX])?[0-9A-Fa-f]{2}(?:,(?:0[xX])?[0-9A-Fa-f]{2}){0,15}")  # the byte pattern of each picture, e.g. 92,B9,66,A5


def _build_preset(preset: str, off_calibration: bool) -> str:
    """The preset for a new disc image. A key (assistant or script) has to say so to leave the measured one."""
    if not preset:
        return work_preset()
    if not PRESET_ID_RE.fullmatch(preset):  # it goes on the engine's command line: an id, never a path or an option
        raise HTTPException(status_code=400, detail="That is not a preset id. Pick one from the preset list.")
    warning = preset_mismatch(preset)
    if warning and not off_calibration and current_actor.get() is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{warning} Leave preset out to use the measured one, or set off_calibration:true if the user asked for this preset.",
        )
    return preset


CDRDAO_MISSING = "This disc has music tracks and needs cdrdao, which is not installed. Update the HoloBurn image (or install the cdrdao package)."
AUDIO_CD_NEEDS_BLANK = "An audio CD with a picture needs a blank CD-R, or a CD-RW that was blanked. Insert one to burn."
CDRDAO_RELOAD = "Disk seems to be written"  # cdrdao then waits for Enter, and opens and closes the tray


# What the tool says when it refuses a disc before it writes anything. The blank is still good then. growisofs says
# "media is not recognized"; xorriso (-as cdrecord, libburn) says the rest: a disc that is not blank, an image that does not
# fit, no medium, a drive it cannot open or reserve. Every one is a refusal that comes before the first sector is written.
REJECTED_MEDIA_MARKERS = (
    "media is not recognized",  # growisofs
    "already carries isofs",  # growisofs refused to overwrite a used rewritable disc before writing
    "unsuitable media detected",  # libburn: a profile it cannot write
    "media is not blank",
    "disc is not blank",
    "closed media with data detected",  # libburn: "Need blank media"
    "need blank media",
    "no appendable",  # "no appendable/blank media"
    "no blank or appendable",
    "cannot start writing",
    "media does not accept",
    "does not fit",
    "exceeds free space",  # "Image size 359849s exceeds free space on media 359600s"
    "cannot determine free space",
    "cannot determine the free space",
    "cannot determine media free space",
    "no media detected",  # "No media detected in drive"
    "no medium found in drive",
    "no medium present",
    "cannot acquire drive",
    "cannot reserve",
    "cannot open drive",
    "cannot grab drive",
    "drive is busy on attempt to write",
    "blocks are free",  # growisofs: "2295104 blocks are free, 2298496 to be written!"
    "no media mounted",  # growisofs
    "unable to open64",  # growisofs: the drive or the ISO is not there
    "cannot determine attributes of source file",  # xorriso: the ISO is not there
    # cdrdao (its other messages before the write)
    "cannot setup device",
    "unit not ready, giving up",
    "cannot get disk information",
    "inquiry failed",
    CDRDAO_RELOAD.lower(),  # HoloBurn stops it there
    "is not empty and not appendable",
    "cannot determine status of inserted medium",
    "inserted medium is not appendable",
    "exceeds capacity of",
    "not supported by device",  # "Writing speed 99 not supported by device."
    "is inconsistent",  # the TOC file
    "is not suitable for this drive",
    "cannot setup write parameters",
    "does not accept any cue sheet",
)
# Lines that show the drive has begun to write: after one of them the blank is spent whatever the log says.
# (cdrdao: "Writing track 01 (mode AUDIO/AUDIO )..." comes after the lead-in, then "Wrote 12 of 790 MB (Buffers ...".)
_BURN_WRITING = re.compile(r"writing:\s+[1-9]\d*s|^\s*[1-9]\d*/\d+ \(\s*\d|^\s*writing track \d+ \(mode|^\s*wrote \d+ of \d+ MB",
                           re.IGNORECASE | re.MULTILINE)


def _drive_rejected_media(job: "Job") -> bool:
    """True when the burn failed because the tool refused the disc or the job, before it wrote a single byte."""
    if job.status != "failed":
        return False
    text = "\n".join(job.logs)
    if _BURN_WRITING.search(text):
        return False
    text = text.lower()
    return any(marker in text for marker in REJECTED_MEDIA_MARKERS)


def _burn_used_disc(job: "Job") -> bool:
    """False when an ended burn left the blank untouched: the drive refused it before it wrote anything, or the job was
    cancelled or failed before the burn program was started. A burn helper's job starts with a copy of the image: its
    disc is used only once the helper was told to start the laser."""
    started = job.meta.get("helper_go") if job.meta.get("engine") == "helper" else job._spawned
    return not _drive_rejected_media(job) and bool(job.status == "done" or started)


def _blank_media_id(snap: dict[str, Any]) -> str:
    """The cleaned media ID of the blank disc a drive probe saw ("" when it is not blank, or has none)."""
    if snap.get("no_disc") or not snap.get("is_blank"):
        return ""
    return clean_media_id(snap.get("mid"))


def _batch_media(b: dict[str, Any]) -> str:
    """"dvd", "bdr" or "cd": the kind of blank a batch holds. The batch's own `media` field wins; an old batch without
    one takes the kind of its measured preset, else is BD-R or CD when its name says so, and DVD otherwise."""
    if b.get("media") in media_kinds.MEDIA_KINDS:
        return str(b["media"])
    preset = str(b.get("calibrated_preset") or "")
    if preset:
        kind = media_kinds.preset_media(preset, PRESETS_DIR)
        if kind != "dvd":
            return kind
    if re.search(r"\bBD(-?R|-?RE)?\b|blu-?ray", str(b.get("name") or ""), re.IGNORECASE):
        return "bdr"
    if re.search(r"\bCD-?R(W)?\b", str(b.get("name") or ""), re.IGNORECASE):
        return "cd"
    return "dvd"


def _record_test_burn(job: "Job") -> None:
    """A finished laser-off burn goes into the drive record (never into a batch). A cancelled one says nothing."""
    if job.kind != "burn" or not job.meta.get("dummy") or job.status not in ("done", "failed"):
        return
    try:
        _tray_store().record_test_burn(_tray_key(), job.meta.get("test_media") or "", job.meta.get("test_speed"),
                                       "ok" if job.status == "done" else "failed", list(job.logs))
    except (OSError, ValueError) as exc:
        job.emit(f"[warning] could not save the test burn result: {exc}")


@_batch_locked
def _record_burn_in_batch(job: "Job") -> None:
    if job.kind != "burn" or job.meta.get("dummy"):
        return
    if job.status not in ("done", "failed", "cancelled"):
        return
    if not _burn_used_disc(job):
        return
    b = _job_batch(job)
    if b is None:
        note = f"batch {job.meta.get('batch_id')} no longer exists: this burn is not counted in any batch"
        logging.getLogger("holoburn").warning("burn %s: %s", job.id, note)
        job.emit(f"[warning] {note}")
        return
    burn_media = job.meta.get("media_type")
    uncounted = bool(burn_media) and burn_media != _batch_media(b)  # a BD-R burn does not use up a DVD blank (and the other way round)
    # A finished calibration disc (random.iso / random-cd.iso) is a measuring disc, not a picture: it uses up a blank like
    # the "Calibration" +1 button does (counted in void_discs, outcome "calibration"). A failed one is plain void.
    outcome = ("calibration" if job.meta.get("calibration") else "good") if job.status == "done" else "void"
    hist = list(b.get("history") or [])
    entry: dict[str, Any] = {"id": uuid.uuid4().hex[:8], "ts": int(time.time()), "outcome": outcome, "label": job.title, "job_id": job.id}
    if job.meta.get("interrupted") or job._unlogged:  # found at startup, or the log could not be written when it ended
        if any(e.get("job_id") == job.id for e in hist):
            return  # it was logged just before the stop
        entry["ts"] = int(job.finished_at or job.started_at or time.time())
    if job.meta.get("interrupted"):
        entry.update(label=f"{job.title[:100]} {INTERRUPTED_NOTE}", interrupted=True)
    # A rewritable disc burned again (it kept its serial, _note_rw_disc_serial) is the same blank: its last burn in this
    # batch stops counting and this one counts instead; a disc last counted in another batch is not counted again here.
    rw_serial = job.meta.get("rw_serial")
    slot_no = int(job.meta.get("disc_no") or 0) if b.get("rewritable") else 0  # the slot of a rewritable batch this burn went to
    if slot_no:
        prev = next((e for e in reversed(hist) if int(e.get("disc_no") or 0) == slot_no and not e.get("rewritten")
                     and not _off_batch(e)), None)
    else:
        prev = next((e for e in reversed(hist) if rw_serial and e.get("disc_serial") == rw_serial and not e.get("rewritten") and not e.get("uncounted")), None)
    if uncounted:
        entry["uncounted"] = True  # in the log, so the disc and its ISO are known, but in no count and with no disc number
    elif prev is not None and prev.get("rewrite_of") == "other_batch":
        # this disc is counted in another batch: no count of this one is taken back, and none is added
        prev["rewritten"] = True
        entry["rewrite_of"] = "other_batch"
        entry["replaced_entry"] = prev.get("id")
    elif prev is not None:
        key = "burned_good" if prev.get("outcome") == "good" else "void_discs"
        b[key] = max(0, int(b.get(key, 0)) - 1)
        prev["rewritten"] = True
        entry["rewrite_of"] = prev.get("id")
    elif rw_serial and not slot_no and _serial_counted(str(rw_serial)):
        entry["rewrite_of"] = "other_batch"
    elif job.meta.get("rw_reused") and (slot_no or not rw_serial):
        # A used rewritable disc with no HoloBurn serial on it (a calibration image, another program's data, a burn
        # that died early): it is one of this batch's discs burned before, so the newest counted burn without a serial
        # (or slot) stops counting. None to match (it held something else before): it counts as a new blank of this batch.
        # In a write-once batch every burn has a running number, so there only a burn noted as one onto a rewritable disc.
        prev = next((e for e in reversed(hist) if not e.get("disc_serial") and not e.get("rewritten") and not e.get("uncounted")
                     and (not e.get("disc_no") or (e.get("rw_disc") and not b.get("rewritable"))) and e.get("outcome") in ("good", "void", "calibration")), None)
        if prev is not None:
            key = "burned_good" if prev.get("outcome") == "good" else "void_discs"
            b[key] = max(0, int(b.get(key, 0)) - 1)
            prev["rewritten"] = True
            entry["rewrite_of"] = prev.get("id")
    if job.meta.get("rw_disc"):
        entry["rw_disc"] = True
    if uncounted:
        pass
    elif slot_no:
        entry["disc_no"] = slot_no
    elif not b.get("rewritable"):
        entry["disc_no"] = next_disc_no(b)  # a write-once batch: each burn takes the next number
    if not _off_batch(entry):
        if outcome == "good":
            b["burned_good"] = int(b.get("burned_good", 0)) + 1
        else:
            b["void_discs"] = int(b.get("void_discs", 0)) + 1
    if not uncounted:
        b["in_drive"] = False
    if job.meta.get("library_item_id"):
        entry["library_item_id"] = job.meta["library_item_id"]
    if job.meta.get("library_item_name"):
        entry["library_item_name"] = job.meta["library_item_name"]
    for key in ("iso", "disc_id", "disc_serial", "media_id", "output_id", "project_id"):  # which ISO, disc, blank, output folder and project
        if job.meta.get(key):
            entry["iso_name" if key == "iso" else key] = job.meta[key]
    if job.meta.get("serial_on_disc") is False:  # the ISO had no block to put a serial in: nothing links this disc to the burn
        entry["serial_on_disc"] = False
    hist.append(entry)
    b["history"] = _trim_history(hist, bool(b.get("rewritable")))
    if job.meta.get("media_id") and not b.get("media_id") and not uncounted:
        b["media_id"] = clean_media_id(job.meta["media_id"])  # the first burn tells the batch which spindle it is
    _save_batch(b)
    if uncounted:
        job.emit(f"[warning] {other_kind_note(b, str(burn_media))}")


def other_kind_note(b: dict[str, Any], burn_media: str) -> str:
    """What the user is told when a burn is of another kind than the batch it is logged in; "" when they match."""
    have = _batch_media(b)
    if not burn_media or burn_media == have:
        return ""
    return (f"Batch {b.get('id')} holds {media_kinds.MEDIA_LABEL[have]} discs and this is a {media_kinds.MEDIA_LABEL.get(burn_media, burn_media)} burn: "
            "it goes into the batch log, but it is not counted there.")


def _serial_counted(serial: str) -> bool:
    """True when a logged burn of this disc counts in some batch."""
    found = find_by_disc_serial(serial)
    if found is None:
        return False
    return any(not h.get("uncounted") for h in found["history"]) or any(
        h.get("disc_serial") == serial and not h.get("uncounted") for x in _load_batches_store()["batches"] for h in x.get("history") or [])


# ───────────────────────── A burn cut off by a stop of the server ─────────────────────────

INTERRUPTED_NOTE = "(interrupted: HoloBurn stopped during this burn)"
# What the tools print between their checks of the disc and the first sector they write.
_BURN_BEGUN = re.compile(r'"current write speed" is|beginning to write data track|^\s*starting write .*at speed', re.IGNORECASE)


_BURN_RECORD_LOCK = threading.Lock()


def _burn_record_path(job_id: str, end: str = "") -> Path:
    """The file of a running burn; with `end` (done, failed, cancelled) the file of one that ended but is not in the log yet."""
    return DATA_DIR / f"burn-in-progress-{job_id}{'.' + end if end else ''}.json"


def _save_burn_record(job: "Job", writing: bool = False) -> None:
    """Keep what the batch log needs of a real burn on disk while it runs: a server that is stopped or crashes takes the
    job with it, but the disc is used. Never fails the burn."""
    with _BURN_RECORD_LOCK:  # a batch rename must not write an older "writing" over a newer one
        rec = {"id": job.id, "title": job.title, "started_at": job.started_at, "meta": job.meta,
               "writing": writing or bool((job._burn_record or {}).get("writing"))}
        try:
            path = _burn_record_path(job.id, job._burn_record_end)
            _write_json_atomic(path, rec)
            with path.open("rb") as f:
                os.fsync(f.fileno())
        except (OSError, TypeError, ValueError) as exc:
            if job._burn_record is None:
                job.emit(f"[warning] could not note that this burn runs ({exc}): if HoloBurn stops during it, log the disc yourself.")
        job._burn_record = rec


def _clear_burn_record(job: "Job") -> None:
    """The burn ended and is in the batch log. A job that has not ended (the server stops) keeps its file."""
    if job._burn_record is None or job.status not in ("done", "failed", "cancelled"):
        return
    try:
        _burn_record_path(job.id, job._burn_record_end).unlink(missing_ok=True)
    except OSError as exc:
        job.emit(f"[warning] could not remove the note of the running burn: {exc}")


def _mark_burn_ended(job: "Job") -> None:
    """Say in the burn's file on disk how the burn ended, before the batch log is written: a stop or a full disk in between
    must not make the next start log a finished disc as void. By a rename, which needs no free space."""
    if job._burn_record is None or job._burn_record_end or job.status not in ("done", "failed", "cancelled") or not _burn_used_disc(job):
        return
    with _BURN_RECORD_LOCK:
        try:
            os.replace(_burn_record_path(job.id), _burn_record_path(job.id, job.status))
            job._burn_record_end = job.status
        except OSError:
            pass  # _log_ended_burn deals with it if the log cannot be written either


def _log_ended_burn(job: "Job") -> None:
    """Put an ended burn into the batch log and drop its file. Never raises: when the log cannot be written (a full disk) the
    user is told, the file stays, and it is tried again (_retry_unlogged_burns, else _log_interrupted_burns at the next start)."""
    _mark_burn_ended(job)
    try:
        _record_burn_in_batch(job)
    except Exception as exc:
        logging.getLogger("holoburn").warning("burn %s is not in the batch log: %s", job.id, exc)
        if job._unlogged:
            return
        job._unlogged = True
        kept = bool(job._burn_record_end)
        if not kept and job.status == "done":  # the file still says "writing": the next start would call this good disc void
            _clear_burn_record(job)
        ended = {"done": "The burn itself worked", "failed": "The burn failed"}.get(job.status, "The burn was cancelled")
        job.emit(f"[warning] {ended}, but the batch log could not be written ({exc}). Free some disk space: HoloBurn "
                 + ("tries again by itself, and at its next start." if kept else "tries again while it runs. If it is stopped before that, log the disc yourself."))
        return
    if job._unlogged:
        job._unlogged = False
        job.emit("[batch] the burn is in the batch log now")
    _clear_burn_record(job)


@_batch_locked
def _retry_unlogged_burns() -> None:
    for job in list(JOBS.values()):
        if job._unlogged:
            _log_ended_burn(job)


def _log_interrupted_burns() -> None:
    """At startup no burn runs, so a burn record on disk is a burn that was cut off. One that had begun to write used its
    disc: it goes into its batch as void with its serial, and the owner can correct the entry. A record of a burn that had
    ended (_mark_burn_ended) is logged as it ended. Never stops the start."""
    for path in sorted(DATA_DIR.glob("burn-in-progress-*.json")):
        try:
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
                end = next((e for e in ("done", "failed", "cancelled") if path.name.endswith(f".{e}.json")), "")
                job = Job(id=str(rec["id"]), kind="burn", title=str(rec["title"]), cmd=[], cwd=".", uses_drive=True, status=end or "failed",
                          started_at=float(rec.get("started_at") or 0) or None, meta={**rec["meta"], **({} if end else {"interrupted": True})})
            except (ValueError, KeyError, TypeError) as exc:
                path.replace(path.with_suffix(".damaged"))
                print(f"[startup] {path.name} is damaged ({exc}): a burn may be missing in the batch log", flush=True)
                continue
            if end:
                job._spawned = job._unlogged = True
                job.meta["helper_go"] = True  # only a burn that used its disc gets an ended file (_mark_burn_ended)
                _record_burn_in_batch(job)
                print(f"[startup] burn {job.id} had ended ({end}) but was not in the batch log: it is logged now", flush=True)
            elif rec.get("writing"):
                job._spawned = True
                job.meta["helper_go"] = True
                _record_burn_in_batch(job)
                print(f"[startup] burn {job.id} was cut off by a stop: its disc is logged as void", flush=True)
            path.unlink(missing_ok=True)
        except Exception as exc:  # the file stays, the next start tries again
            print(f"[startup] could not log the interrupted burn {path.name}: {exc}", flush=True)


# ───────────────────────── Disc ID: history links, re-burn warning, reading the drive ─────────────────────────


def _output_index() -> tuple[dict[str, list[str]], dict[str, str]]:
    """({iso file name: [output folders]}, {ISO disc ID: output folder}) of the library, for linking old history."""
    by_name: dict[str, list[str]] = {}
    by_id: dict[str, str] = {}
    try:
        folders = [d for d in OUTPUTS_DIR.iterdir() if d.is_dir()]
    except OSError:
        return by_name, by_id
    for d in folders:
        for iso in d.glob("*.iso"):
            by_name.setdefault(iso.name, []).append(d.name)
        try:
            did = json.loads((d / "meta.json").read_text(encoding="utf-8")).get("disc_id")
        except (OSError, ValueError, AttributeError):
            did = None
        if did:
            by_id[str(did)] = d.name
    return by_name, by_id


def _output_created_ts(folder: str) -> Optional[float]:
    """When an output folder was made, from its name (YYYYMMDD-HHMMSS_...), or None if the name has no such time."""
    try:
        return time.mktime(time.strptime(folder[:15], "%Y%m%d-%H%M%S"))
    except (ValueError, OverflowError):
        return None


def _backfill_output_ids(store: dict[str, Any]) -> bool:
    """Give history entries from before output_id existed the output folder they burned, when that is certain: the
    entry's disc ID names one output, or its ISO file name belongs to exactly one output. Returns True if it changed any."""
    pending = [h for b in store.get("batches") or [] for h in b.get("history") or [] if not h.get("output_id")]
    if not pending:
        return False
    by_name, by_id = _output_index()
    changed = False
    for h in pending:
        if h.get("output_id"):
            continue  # an existing link is never rewritten
        target = by_id.get(str(h.get("disc_id") or ""))
        if target is None:
            names = by_name.get(str(h.get("iso_name") or ""), [])
            target = names[0] if len(names) == 1 else None
            if target is not None:
                # Only a name to go on: the burn must have happened after the output was made, or it was another ISO of that name.
                made = _output_created_ts(target)
                try:
                    burned = float(h.get("ts"))
                except (TypeError, ValueError):
                    burned = None
                if made is None or burned is None or burned < made:
                    target = None
        if target:
            h["output_id"] = target
            changed = True
    return changed


def _burn_date(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "an unknown date"


@_batch_locked
def burns_of_output(item_id: str) -> list[dict[str, Any]]:
    """Every logged burn of this output's ISO, oldest first, each with its batch. Old entries are linked by disc ID
    or by an unambiguous ISO name (and saved that way)."""
    store = _load_batches_store()
    if _backfill_output_ids(store):
        _save_batches_store(store)
    out = []
    for b in store["batches"]:
        for h in b.get("history") or []:
            if h.get("output_id") == item_id:
                out.append({**h, "batch_id": b.get("id"), "batch_name": b.get("name")})
    return sorted(out, key=lambda h: float(h.get("ts") or 0))


def reburn_warning(item_id: str) -> str:
    """A warning (not a block) when this ISO was burned before, else ""."""
    if item_id in CALIBRATION_RANDOM_ISOS:
        return ""
    return _reburn_text(burns_of_output(item_id))


def _reburn_text(burns: list[dict[str, Any]]) -> str:
    if not burns:
        return ""
    last = burns[-1]
    text = f"This ISO was already burned on {_burn_date(last.get('ts'))} (outcome {last.get('outcome') or 'unknown'})"
    if len(burns) > 1:
        text += f", and {len(burns) - 1} more time{'s' if len(burns) > 2 else ''} before"
    return text + "."


def _disc_match(rec: Any) -> Optional[dict[str, Any]]:
    """What the batch history and the library know about a disc ID read from a disc."""
    found, exact = None, False
    if rec.disc_serial:
        found = find_by_disc_serial(rec.disc_serial)
        exact = found is not None
    if found is None:
        found = find_by_disc_id(rec.iso_id)
    if found is None:
        return None
    item = found.get("item") or {}
    hist = sorted(found.get("history") or [], key=lambda h: float(h.get("ts") or 0))
    last = hist[-1] if hist else {}
    library_item_id = item.get("library_item_id") or last.get("library_item_id")
    return {
        "exact": exact,  # True: this very disc (its serial is in the log); False: the ISO is known, the burn is not certain
        "output_id": item.get("id") or last.get("output_id"),
        "name": item.get("name"),
        "kind": item.get("kind"),
        "iso_name": item.get("iso_name") or last.get("iso_name"),
        "library_item_id": library_item_id,
        "library_item_name": item.get("library_item_name") or last.get("library_item_name"),
        "asset_exists": _library_item_exists(library_item_id),  # False when the asset was deleted from the Library
        "iso_exists": bool(item),
        "preview": _output_first_preview(item.get("id")),  # URL of the first preview image of the ISO, None when it has none
        "burn_count": len(hist),
        "burned_at": last.get("ts"),
        "outcome": last.get("outcome"),
        "entry_id": last.get("id"),
        "batch_id": last.get("batch_id"),
        "batch_name": last.get("batch_name"),
        "project_id": last.get("project_id") or _output_project_id(item.get("id")),
    }


def _library_item_exists(item_id: Optional[str]) -> bool:
    if not item_id:
        return False
    try:
        return (_library_item_dir(str(item_id)) / "meta.json").exists()
    except HTTPException:
        return False


def _output_first_preview(output_id: Optional[str]) -> Optional[str]:
    if not output_id:
        return None
    d = OUTPUTS_DIR / Path(output_id).name
    first = next(iter(sorted(d.glob("*.png"))), None) if d.is_dir() else None
    return f"/api/outputs/{d.name}/file/{first.name}" if first else None


def _output_project_id(output_id: Optional[str]) -> Optional[str]:
    if not output_id:
        return None
    try:
        return json.loads((OUTPUTS_DIR / Path(output_id).name / "meta.json").read_text(encoding="utf-8")).get("project_id")
    except (OSError, ValueError, AttributeError):
        return None


def _disc_sentence(rec: Any, match: Optional[dict[str, Any]]) -> str:
    ids = f"disc ID {rec.iso_id}" + (f", serial {rec.disc_serial}" if rec.disc_serial else "")
    if match is None:
        return f"This disc carries HoloBurn {ids}, but this HoloBurn has no record of it (made elsewhere, or deleted)."
    name = match.get("name") or match.get("iso_name") or f"ISO {rec.iso_id}"
    if match.get("exact"):
        return f"This is {name}, burned {_burn_date(match.get('burned_at'))}, outcome {match.get('outcome') or 'unknown'}."
    n = int(match.get("burn_count") or 0)
    if not n:
        return f"This disc holds {name} ({ids}); no burn of it is logged."
    return (f"This disc holds {name} ({ids}); that ISO was burned {n} time{'s' if n != 1 else ''}, last on "
            f"{_burn_date(match.get('burned_at'))} (outcome {match.get('outcome') or 'unknown'}), "
            "and the disc has no serial to tell the burns apart.")


DISC_ID_READ_TIMEOUT_S = 25.0
DISC_ID_CACHE_S = 10.0
DISC_ID_FAIL_CACHE_S = 30.0  # a read that failed or timed out is not tried again for the same drive state this long
_disc_id_cache: dict[str, Any] = {"key": None, "at": 0.0, "raw": None, "fail_key": None, "fail_at": 0.0, "fail_msg": ""}


def forget_disc_id_read() -> None:
    """A burn started or ended, or the tray moved: the disc may be another one, so the next call reads it again."""
    _disc_id_cache.update(key=None, at=0.0, raw=None, fail_key=None, fail_at=0.0, fail_msg="")


def _drive_key(snap: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(snap.get(k) for k in ("drive_model", "media_type", "mid", "free_sectors", "is_blank", "no_disc"))


def _read_drive_tail() -> tuple[int, Any]:
    """Read the end of the disc in a child process that is killed after DISC_ID_READ_TIMEOUT_S, so a stuck read has
    really ended when this returns or raises (the caller holds DRIVE_LOCK until then)."""
    if _drive_stuck():
        raise drive_health.DriveNotAnswering()
    try:
        data = _drive().read_tail(DISC_ID_READ_TIMEOUT_S)
    except StuckRead as exc:
        _drive_hung("a read of the disc did not end after it was killed", exc.alive)
        raise
    return len(data), (parse_tail(data) if data else None)


async def _read_disc_id_locked(snap: Optional[dict[str, Any]] = None, fresh: bool = False) -> dict[str, Any]:
    """The disc ID on the disc in the drive. The caller holds DRIVE_LOCK (a burn holds it too, so none is running).
    `snap` is a drive probe of the same moment; with none given, the disc is read whatever it is. `fresh` reads the
    disc whatever was cached (the burn guard: two finished discs of one make look alike to the drive probe)."""
    out: dict[str, Any] = {"status": "", "message": "", "disc_id": None, "disc_serial": None, "media_id": None, "match": None}
    if not _drive().present():
        return {**out, "status": "no_drive", "message": _no_drive_text() if burn_helper.is_remote(_drive()) else f"No disc drive at {DISC_DEVICE}."}
    if snap is not None:
        if snap.get("no_disc"):
            return {**out, "status": "no_disc", "message": "No disc in the drive."}
        if snap.get("is_blank"):
            return {**out, "status": "blank", "message": "The disc is blank: there is nothing to read."}
    key = _drive_key(snap) if snap is not None and not fresh else None
    cached = _disc_id_cache
    if key is not None and cached["key"] == key and time.monotonic() - cached["at"] < DISC_ID_CACHE_S:
        return _disc_id_result_for(cached["raw"])  # the same disc, read a moment ago: not read again
    if key is not None and cached["fail_key"] == key and time.monotonic() - cached["fail_at"] < DISC_ID_FAIL_CACHE_S:
        return {**out, "status": "unreadable", "message": cached["fail_msg"]}  # it failed a moment ago: not started again
    try:
        size, rec = await asyncio.to_thread(_read_drive_tail)  # bounded: the child process is killed at the timeout
    except drive_health.DriveNotAnswering:
        return {**out, "status": "no_answer", "message": drive_health.MESSAGE}
    except (OSError, asyncio.TimeoutError, subprocess.SubprocessError, ValueError) as exc:
        timed_out = isinstance(exc, (asyncio.TimeoutError, subprocess.TimeoutExpired))
        reason = "it took too long" if timed_out else str(exc) or exc.__class__.__name__
        msg = f"Could not read the end of the disc: {reason}."
        if key is not None:
            cached.update(fail_key=key, fail_at=time.monotonic(), fail_msg=msg)
        return {**out, "status": "unreadable", "message": msg}
    if not size:
        msg = "Could not read the end of the disc (no data)."
        if key is not None:
            cached.update(fail_key=key, fail_at=time.monotonic(), fail_msg=msg)
        return {**out, "status": "unreadable", "message": msg}
    if key is not None:
        cached.update(key=key, at=time.monotonic(), raw=(size, rec), fail_key=None)
    return _disc_id_result_for((size, rec))


def _batch_ref(b: dict[str, Any], active_id: str) -> dict[str, Any]:
    return {"id": b.get("id"), "name": b.get("name"), "active": b.get("id") == active_id, "media_id": b.get("media_id") or None,
            "media": _batch_media(b)}


def _batch_match(*media_ids: Optional[str], blank: bool = False) -> Optional[dict[str, Any]]:
    """The batch whose media ID is the first of these that any batch has, as {id, name, active, media_id, media}, or
    None. This only names the spindle a disc belongs to; counts stay burn-based. An archived batch comes last, and never
    for a blank: that disc is from a new spindle."""
    store = _load_batches_store()
    batches = [b for b in store["batches"] if not b["archived"]] + [b for b in store["batches"] if b["archived"] and not blank]
    for mid in media_ids:
        for b in batches:
            if same_media_id(b.get("media_id"), mid):
                return _batch_ref(b, store["active_id"])
    return None


def _used_batch_match(disc_match: Optional[dict[str, Any]], *media_ids: Optional[str]) -> Optional[dict[str, Any]]:
    """For a written disc: the batch of its burn log entry (found by the disc ID), else the batch with its media ID."""
    if disc_match and disc_match.get("batch_id"):
        store = _load_batches_store()
        b = next((x for x in store["batches"] if x["id"] == disc_match["batch_id"]), None)
        if b is not None:
            return _batch_ref(b, store["active_id"])
    return _batch_match(*media_ids)


def _disc_id_result_for(raw: tuple[int, Any]) -> dict[str, Any]:
    """The answer for what was read (the history is looked at again each time, only the disc is cached)."""
    rec = raw[1]
    if rec is None:
        return {"status": "not_stamped", "disc_id": None, "disc_serial": None, "media_id": None, "match": None, "batch_match": None,
                "message": "No HoloBurn disc ID on this disc. Discs burned before disc IDs existed, other discs and Blu-ray discs without a movie have none."}
    match = _disc_match(rec)
    return {"status": "stamped", "message": _disc_sentence(rec, match), "disc_id": rec.iso_id, "disc_serial": rec.disc_serial,
            "media_id": rec.media_id, "hint": rec.hint, "copies": rec.copies, "match": match,
            "batch_match": _used_batch_match(match, rec.media_id)}


async def read_drive_disc_id() -> dict[str, Any]:
    """Read the disc ID of the disc in the drive (never while a burn or another drive job holds the drive)."""
    if _drive_stuck() and _drive().present():
        return {"status": "no_answer", "message": drive_health.MESSAGE, "disc_id": None, "disc_serial": None, "media_id": None, "match": None}
    if DRIVE_LOCK.locked():
        return {"status": "busy", "message": "The drive is busy with an active job.", "disc_id": None, "disc_serial": None, "media_id": None, "match": None}
    if not _drive().present():
        return await _read_disc_id_locked(None)
    async with DRIVE_LOCK:
        snap = await _probe_drive_snapshot()
        return await _read_disc_id_locked(snap)


JOBS: dict[str, Job] = {}
JOB_ORDER: list[str] = []
# Called with each new Job right after it is registered (assistants_api: activity log + key attribution).
JOB_START_HOOKS: list[Any] = []
DRIVE_LOCK = asyncio.Lock()
GEN_LOCK = asyncio.Lock()


def drive_busy_reason() -> Optional[str]:
    """Why the tray must not move now, or None. The one check every tray path uses (UI buttons, the test buttons,
    plain eject and close, an approved eject, the MCP drive_tray tool). A burn, calibration or any other drive job
    holds DRIVE_LOCK while it runs; a queued one is checked by its status too. The burn's own auto-eject runs inside
    the job and does not call this."""
    jobs = [j for j in list(JOBS.values()) if j.uses_drive and j.status in ("running", "queued")]
    job = next((j for j in jobs if j.status == "running"), jobs[0] if jobs else None)
    if job is not None:
        what = "burn" if job.kind == "burn" else "calibration" if job.kind.startswith("calibrate") else re.sub(r"[^\w -]", "", job.kind)[:40]
        return f"A {what} is {job.status} (job {job.id}); the tray stays shut until it finishes."
    if DRIVE_LOCK.locked():
        return "The drive is busy with a check; the tray stays shut until it finishes."
    return None
# Serialize all heavy mesh loading, decimation, preview, and thumbnail jobs so peak RAM stays 1x.
MESH_WORK_LOCK = threading.Lock()
# L/R test-tile grating pairs (tile 1..5) accepted by `holostudio3d hologram --pair`.
GRATING_PAIRS =("B9,92", "66,B9", "A5,66", "CE,9A", "66,92")


# Jobs that build a disc image: the ones the "Max queued jobs" and "Max ISO storage" settings limit. Burns, calibration
# measurements, AI jobs and Mixtape splices are never refused by them.
ISO_GENERATION_KINDS = frozenset({"generate-hologram", "generate-tilt", "generate-test", "generate-2d", "generate-zoetrope"})
# Rough size of a finished image, in bytes (1 GB = 10^9, as on the disc's box).
ESTIMATED_ISO_BYTES = {"dvd": 4_700_000_000, "bdr": 25_000_000_000, "cd": 737_000_000}


def _estimated_iso_bytes(media_type: str) -> int:
    return ESTIMATED_ISO_BYTES[media_type if media_type in ESTIMATED_ISO_BYTES else "dvd"]


def _pending_generation_jobs() -> list[Job]:
    return [j for j in JOBS.values() if j.kind in ISO_GENERATION_KINDS and j.status in ("queued", "running")]


def _library_iso_bytes() -> int:
    """Size of the finished ISOs in the library. A folder still being built is left out: its job is estimated instead."""
    total = 0
    try:
        folders = [d for d in OUTPUTS_DIR.iterdir() if d.is_dir() and not (d / BUILDING).exists()]
    except OSError:
        return 0
    for d in folders:
        for iso in d.glob("*.iso"):
            try:
                total += iso.stat().st_size
            except OSError:
                pass
    return total


ISO_AUTO_CLEAN_MODES = ("always", "ask", "never")
RW_BURN_APPROVAL_MODES = ("ask", "never")


def _rw_burn_needs_no_approval(cfg: Optional[dict[str, Any]] = None) -> bool:
    """True when the owner chose "never" ask before burning a rewritable disc (the caller still checks the disc and the PIN)."""
    return (cfg if cfg is not None else _load_settings()).get("rw_burn_approval") == "never"


class IsoStorageFull(HTTPException):
    """409: a new build does not fit under Max ISO storage. `plan` lists the old burned, rebuildable ISOs whose deletion
    would make room (oldest first, [] when cleaning cannot make enough), and `mode` is the iso_auto_clean setting. In
    "ask" mode the app shows the plan in a confirmation and calls DELETE /api/iso-cleanup?ids=..., and an assistant's call
    asks the user in the client's form (mcp_server.call_endpoint); then the build is tried again."""

    def __init__(self, detail: str, *, mode: str, plan: list[dict[str, Any]], need_bytes: float) -> None:
        super().__init__(status_code=409, detail=detail)
        self.mode = mode
        self.plan = plan
        self.need_bytes = need_bytes

    def clean(self) -> int:
        """Delete the ISOs of the plan (after the owner said yes). Returns the bytes freed."""
        return clean_isos_by_id([r["id"] for r in self.plan], "ask")

    def payload(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "need_bytes": int(self.need_bytes),
            "free_bytes": sum(int(r["size_bytes"]) for r in self.plan),
            "items": [{"id": r["id"], "name": r.get("name") or r["id"], "size_bytes": int(r["size_bytes"])} for r in self.plan],
        }


PICTURE_TOO_BIG = "This picture is too big: at most 100 megapixels (for example 10000 x 10000 pixels) are allowed."


@app.exception_handler(Image.DecompressionBombError)
async def _picture_too_big_response(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": PICTURE_TOO_BIG})


@app.exception_handler(IsoStorageFull)
async def _iso_storage_full_response(_request: Request, exc: IsoStorageFull) -> JSONResponse:
    # detail stays the message every caller already shows; iso_clean is what the app needs to ask about the clean-up.
    return JSONResponse(status_code=409, content={"detail": exc.detail, "iso_clean": exc.payload()})


def _iso_auto_clean_mode(cfg: Optional[dict[str, Any]] = None) -> str:
    mode = str((cfg if cfg is not None else _load_settings()).get("iso_auto_clean") or "never")
    return mode if mode in ISO_AUTO_CLEAN_MODES else "never"


def _iso_clean_plan(need_bytes: float) -> list[dict[str, Any]]:
    """The oldest burned ISOs that can be rebuilt and are not in use, just enough of them to free need_bytes;
    [] when even all of them would not be enough (cleaning then would delete ISOs and still refuse the build)."""
    try:
        rows = [r for r in _iso_cleanup_scan()["items"] if r.get("cleanable")]
    except Exception as exc:
        logging.getLogger("holoburn").warning("ISO clean-up could not scan the library: %s", exc)
        return []

    def age(row: dict[str, Any]) -> float:
        try:
            return min(p.stat().st_mtime for p in (OUTPUTS_DIR / row["id"]).glob("*.iso"))
        except (OSError, ValueError):
            return float("inf")

    plan: list[dict[str, Any]] = []
    got = 0
    for row in sorted(rows, key=age):
        if got >= need_bytes:
            break
        plan.append(row)
        got += int(row["size_bytes"])
    return plan if got >= need_bytes else []


def clean_isos_by_id(ids: list[str], why: str) -> int:
    """Delete the ISOs of these output folders (project, previews, disc ID and history stay), each only when it is
    still burned, rebuildable and not in use, as the scan says now. Returns the bytes freed."""
    try:
        ok = {r["id"] for r in _iso_cleanup_scan()["items"] if r.get("cleanable")}
    except Exception:
        return 0
    freed = 0
    for oid in ids:
        name = Path(str(oid)).name
        if name not in ok:
            continue
        try:
            got = _delete_iso_keep_project(OUTPUTS_DIR / name, why)
        except Exception as exc:
            logging.getLogger("holoburn").warning("ISO clean-up could not delete %s: %s", name, exc)
            continue
        if got:
            logging.getLogger("holoburn").info("ISO clean-up (%s): deleted the ISO of %s (%.2f GB)", why, name, got / 1e9)
            freed += got
    return freed


def check_generation_limits(media_type: str = "dvd") -> None:
    """Refuse a new ISO generation job over the queue or storage limit (Settings), before anything is made for it.
    429 when the queue is full, 409 (IsoStorageFull) when the disk budget is used up. Settings "Clean old ISOs"
    (iso_auto_clean): always = delete the oldest burned, rebuildable ISOs that make room, with no question; ask = the 409
    carries that list and the caller asks the user, then calls again; never = only the 409. The limit itself is never
    changed here. The message is for the owner and for assistants."""
    cfg = _load_settings()
    pending = _pending_generation_jobs()
    max_jobs = int(cfg.get("max_queued_jobs") or 0)
    if max_jobs > 0 and len(pending) >= max_jobs:
        raise HTTPException(
            status_code=429,
            detail=(
                f"The queue is full: {len(pending)} disc builds are already waiting or running, and the limit is {max_jobs}. "
                "Wait for one to finish (or cancel one), or raise 'Max queued jobs' in Settings."
            ),
        )
    max_gb = float(cfg.get("max_iso_storage_gb") or 0)
    if max_gb <= 0:
        return
    library = _library_iso_bytes()
    queued = sum(_estimated_iso_bytes(str((j.meta or {}).get("media_type") or "dvd")) for j in pending)
    new = _estimated_iso_bytes(media_type)
    need = library + queued + new - max_gb * 1e9
    if need <= 0:
        return
    mode = _iso_auto_clean_mode(cfg)
    plan = _iso_clean_plan(need) if mode != "never" else []
    if mode == "always" and plan:
        clean_isos_by_id([r["id"] for r in plan], "auto-clean")
        library = _library_iso_bytes()
        need = library + queued + new - max_gb * 1e9
        if need <= 0:
            return
        plan = []
    label = media_kinds.MEDIA_LABEL.get(media_type, "DVD")
    detail = (
        f"ISO storage is full: the library holds {library / 1e9:.1f} GB, the builds in the queue are expected to add about "
        f"{queued / 1e9:.1f} GB, and this {label} needs about {new / 1e9:.1f} GB, which is over the Max ISO storage limit of "
        f"{max_gb:g} GB."
    )
    if plan:
        freed = sum(int(r["size_bytes"]) for r in plan)
        detail += (f" Deleting the ISOs of the {len(plan)} oldest burned disc(s) that can be rebuilt would free "
                   f"{freed / 1e9:.1f} GB and make room; this needs the owner's OK.")
    else:
        try:
            freeable = _iso_cleanup_scan()["cleanable_bytes"]
        except Exception:
            freeable = 0
        hint = f" (Clean ISOs would free {freeable / 1e9:.1f} GB of burned ISOs that can be rebuilt)" if freeable else ""
        detail += f" Clean up ISO storage on the ISOs & Burn tab{hint}, then build again. Nothing was built."
    raise IsoStorageFull(detail, mode=mode, plan=plan, need_bytes=need)


async def _note_rw_disc_serial(job: Job) -> None:
    """A burn onto a rewritable disc (DVD±RW, BD-RE, CD-RW) that already holds a HoloBurn burn: keep that disc's serial,
    so the same physical disc keeps one serial however often it is rewritten, and the batch counts the burn as a reuse
    of that disc, not a new blank (_record_burn_in_batch). An image without a serial (a BD without a movie, a calibration image) keeps
    none, but it is a reuse just the same. The job holds DRIVE_LOCK. Never fails the burn."""
    stamps = bool(job.meta.get("stamp_serial"))
    if not _drive().present():
        return
    try:
        snap = await _probe_drive_snapshot()
        gr = snap.get("guardrail") or {}
        if snap.get("no_disc") or not gr.get("is_rewritable"):
            return
        job.meta["rw_disc"] = True
        if snap.get("is_blank"):
            return
        # A used rewritable disc: whatever is on it, this burn reuses a blank the batch counted before (_record_burn_in_batch).
        job.meta["rw_reused"] = True
        size, rec = await asyncio.to_thread(_read_drive_tail)
    except Exception as exc:
        job.emit(f"[warning] could not read the serial of this rewritable disc: {exc}")
        return
    if job.meta.get("disc_no"):
        return  # the owner (or the detection at the burn start) named the slot: the slot's serial is the one written
    if size and rec is not None and is_valid_disc_id(rec.disc_serial):
        job.meta["rw_serial"] = rec.disc_serial
        job.emit(f"[disc-id] rewritable disc with serial {rec.disc_serial}: " + ("it keeps that serial" if stamps else "this image has no place for it, so the disc loses it"))


async def _note_blank_media_id(job: Job) -> None:
    """The burn endpoint could not read the blank's media ID (the drive was busy, or the guard was skipped): read it
    now, right before the burn, from the same probe. The job holds DRIVE_LOCK. Never fails the burn."""
    if not _drive().present():
        return
    try:
        snap = await _probe_drive_snapshot()
    except Exception as exc:
        job.emit(f"[warning] could not read the media ID of the blank: {exc}")
        return
    mid = _blank_media_id(snap)
    if mid:
        job.meta["media_id"] = mid


CANCEL_KILL_AFTER_S = 20.0  # growisofs and xorriso get this long to stop cleanly after terminate()


def _stop_process(proc: asyncio.subprocess.Process) -> None:
    """terminate(), and kill() later if it is still there. Does not block the event loop."""
    def kill() -> None:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    proc.terminate()
    asyncio.get_running_loop().call_later(CANCEL_KILL_AFTER_S, kill)


@_batch_locked
def _mark_batch_calibrated(job: Job) -> None:
    """A finished calibration marks the batch that was active when it started, without switching batches."""
    try:
        b = _job_batch(job)
        if b is None:
            note = f"batch {job.meta.get('batch_id')} no longer exists: no batch was marked calibrated"
            logging.getLogger("holoburn").warning("calibration %s: %s", job.id, note)
            job.emit(f"[warning] {note}")
            return
        pfile = (job.meta or {}).get("preset_file")
        if pfile:
            kind, have = media_kinds.preset_media(Path(pfile).stem, PRESETS_DIR), _batch_media(b)
            # an old batch with no `media` and no preset reads as DVD by default: a BD-R calibration may still name it
            unknown = not b.get("media") and have == "dvd" and not b.get("calibrated_preset") and kind == "bdr"
            if kind != have and not unknown:
                job.emit(f"[warning] the preset is for {media_kinds.MEDIA_LABEL[kind]} and batch {b.get('id')} holds "
                         f"{media_kinds.MEDIA_LABEL[have]}, so the batch was not marked calibrated.")
                return
        b["calibrated"] = True
        if job.meta.get("media") == "cd" and job.meta.get("capacity_sectors") and not b.get("capacity_sectors"):
            b["capacity_sectors"] = int(job.meta["capacity_sectors"])
        if pfile:
            b["calibrated_preset"] = Path(pfile).stem
        if not b.get("media_id"):  # the disc in the drive, else the one the calibration burn logged
            logged = next((h["media_id"] for h in reversed(b.get("history") or []) if h.get("media_id") and not h.get("uncounted")), "")
            b["media_id"] = clean_media_id(job.meta.get("media_id") or logged)
        if not b.get("media") and job.meta.get("media") and (job.meta["media"] != "cd" or _batch_media(b) == "cd"):
            b["media"] = job.meta["media"]
        _save_batch(b)
    except Exception as exc:
        job.emit(f"[warning] the batch was not marked calibrated: {exc}")


async def _run_job_steps(job: Job) -> None:
    lock = DRIVE_LOCK if job.uses_drive else GEN_LOCK
    if job.kind == "ai-3d":  # it mostly waits for the provider: builds must not wait behind it (the import takes MESH_WORK_LOCK)
        lock = contextlib.nullcontext()
    async with lock:
        if job.status == "cancelled":
            _settle_output(job)
            job.finished_at = job.finished_at or time.time()
            return
        job.status = "running"
        job.started_at = time.time()
        if job.uses_drive:
            forget_disc_id_read()
        if job.cmd:
            job.emit(f"$ {' '.join(job.cmd)}")
        job.emit_status()
        geo_before = _geo_run_names(_run_prefix(job)) if job.kind in ("calibrate-geo", "calibrate-timing") and job.uses_drive else None

        try:
            rc = 0
            if job.kind == "burn" and not job.meta.get("dummy") and not job.meta.get("media_id") and job.status != "cancelled":
                await _note_blank_media_id(job)
            if job.kind == "burn" and (job.meta.get("stamp_serial") or not job.meta.get("dummy")) and job.status != "cancelled":
                await _note_rw_disc_serial(job)
                await asyncio.to_thread(_prepare_burn_serial, job)  # (does nothing without stamp_serial)
            if job.kind == "burn" and not job.meta.get("dummy") and job.cmd and job.status != "cancelled":
                await asyncio.to_thread(_save_burn_record, job)
            if job.uses_drive and _drive_stuck():  # no burn or measurement is started on a drive that does not answer
                raise RuntimeError(drive_health.MESSAGE)
            if job._frame_render is not None:
                rc = await run_frames(job, job._frame_render, _load_settings(), MESH_WORK_LOCK)
            rw_rc = await render_worker.try_offload(job, _load_settings(), PRESETS_DIR, (UPLOADS_DIR, LIBRARY_DIR, OUTPUTS_DIR, SAMPLES_DIR, BUILTIN_SAMPLES_DIR)) if job.cmd and rc == 0 else None
            if job.status == "cancelled":
                rc = -1  # while rendering the views or looking for the worker
            elif rw_rc is not None:
                rc = rw_rc
            elif job.cmd:
                cdrdao = job.kind == "burn" and job.meta.get("engine") == "cdrdao"
                proc: Any = burn_helper.LINK.start_burn(job.meta) if job.kind == "burn" and job.meta.get("engine") == "helper" else await asyncio.create_subprocess_exec(
                    *drive_backend.guarded_job_command(_drive(), job.kind, job.cmd),  # mock mode refuses real burn tools
                    cwd=job.cwd,
                    env=_drive().env(),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    # cdrdao asks for Enter before it reloads a disc that is not blank, and takes a closed input for a yes.
                    # An open one that nobody writes to keeps the tray where it is.
                    **({"stdin": asyncio.subprocess.PIPE} if cdrdao else {}),
                )
                job._proc = proc
                job._spawned = True
                if job.status == "cancelled":  # while the process was starting
                    _stop_process(proc)
                assert proc.stdout is not None
                buf = b""
                while True:
                    chunk = await proc.stdout.read(256)
                    if not chunk:
                        if buf:
                            job.emit(buf.decode("utf-8", errors="replace").rstrip("\r\n"))
                        break
                    buf += chunk
                    if cdrdao and CDRDAO_RELOAD.encode() in buf:
                        cdrdao = False  # once
                        job.emit(f"[error] The disc is not blank. {AUDIO_CD_NEEDS_BLANK} Nothing was written.")
                        _stop_process(proc)
                    while b"\n" in buf or b"\r" in buf:
                        idx_n = buf.find(b"\n")
                        idx_r = buf.find(b"\r")
                        candidates = [i for i in (idx_n, idx_r) if i != -1]
                        cut = min(candidates)
                        line = buf[:cut].decode("utf-8", errors="replace")
                        buf = buf[cut + 1 :]
                        if line.strip():
                            job.emit(line)
                            if job._burn_record and not job._burn_record["writing"] and (_BURN_BEGUN.search(line) or _BURN_WRITING.search(line)):
                                await asyncio.to_thread(_save_burn_record, job, True)
                rc = await proc.wait()
                if job.kind == "burn" and rc == 0:  # the disc is good: nothing after this line may log it as void
                    if job.status == "cancelled":  # a stopped burn program does not end with 0
                        job.emit("[burn] the disc was already finished when the cancel arrived")
                    job.status, job.returncode = "done", 0
                    await asyncio.to_thread(_mark_burn_ended, job)
            elif job._py_task is not None:
                loop = asyncio.get_running_loop()

                def _emit_py(msg: str) -> None:
                    loop.call_soon_threadsafe(job.emit, msg)

                def _is_cancelled() -> bool:
                    return job.status == "cancelled"

                await asyncio.to_thread(job._py_task, _emit_py, _is_cancelled)
                rc = 0
            if rc == 0 and job.status != "cancelled":
                await asyncio.to_thread(_pad_reserved_tail, job)
                await asyncio.to_thread(_finish_cd_mixtape_rebuild, job)  # a CD rebuilt with a Mixtape: ID, swap, JSON (no-op for other jobs)
                await asyncio.to_thread(_refresh_cd_mixtape_band, job)  # the engine's real ring (no-op for other jobs)
                await asyncio.to_thread(_render_cd_preview, job)  # a CD build's disc preview (no-op for other jobs)
                loop = asyncio.get_running_loop()
                await asyncio.to_thread(_finish_audio_cd, job, lambda msg: loop.call_soon_threadsafe(job.emit, msg))  # music tracks (no-op for other jobs)
            vertical_cfg = (job.meta or {}).get("vertical_parallax")
            if rc == 0 and job.status != "cancelled" and vertical_cfg:
                try:
                    await asyncio.to_thread(parallax.finish_output, Path(job.cwd), **vertical_cfg)
                except Exception as exc:  # the ISO itself is fine
                    job.emit(f"[warning] could not turn the preview for vertical parallax: {exc}")
            mixtape_cfg = (job.meta or {}).get("mixtape_splice")
            if rc == 0 and job.status != "cancelled" and mixtape_cfg:
                loop = asyncio.get_running_loop()

                def _emit_ts(msg: str) -> None:
                    loop.call_soon_threadsafe(job.emit, msg)

                def _is_cancelled_now() -> bool:
                    return job.status == "cancelled"

                def _commit_to_swap() -> None:
                    with job._commit_lock:  # a cancel after this point is refused, so status and files agree
                        if job.status == "cancelled":
                            raise MixtapeCancelled()
                        job._committed = True

                spliced = await asyncio.to_thread(_execute_mixtape_splice_sync, mixtape_cfg, _emit_ts, _is_cancelled_now, _commit_to_swap)
                if bd_mixtape.is_movie(spliced):  # a movie disc is the one Blu-ray image that has a disc ID
                    job.meta["disc_id"] = spliced["disc_id"]
            job.returncode = rc
            if job.status != "cancelled":
                job.status = "done" if rc == 0 else "failed"
            if job.status == "done" and (job.meta or {}).get("eject_with_helper"):
                # growisofs has no eject flag, and cdrdao gets none. Only after a successful burn, with the drive lock still held.
                try:
                    res = await _run_tray("eject")
                    job.emit("[eject] tray opened" if res["ok"] else f"[eject] failed: {res['output']}")
                except Exception as exc:
                    job.emit(f"[eject] failed: {exc}")
        except Exception as exc:
            if job.kind == "burn" and job.status == "done":  # the burn program had finished the disc
                job.emit(f"[warning] {exc}")
            else:
                job.returncode = -1
            if job.status != "cancelled" and job.returncode != 0:  # a cancelled py_task stops by raising: keep "cancelled"
                job.emit(f"[error] {str(exc).rstrip('.')}. Try again; if it repeats, report this line.")
                job.status = "failed"
        finally:
            burner_running = job._proc is not None and job._proc.returncode is None
            if isinstance(job._proc, burn_helper.RemoteBurn):
                job.meta["helper_go"] = job._proc.go  # else the blank is untouched (_burn_used_disc)
            job._proc = None
            if job._serial_iso is not None:
                try:
                    await asyncio.to_thread(_release_burn_serial, job, burner_running)
                except Exception as exc:  # the burn is still logged below
                    job.emit(f"[warning] could not put the ISO file right after the burn: {exc}")
            try:
                _settle_output(job)
            except OSError as exc:
                job.emit(f"[error] could not finish the output files: {exc}")
                job.status = "failed"
            job.finished_at = time.time()
            if geo_before is not None:
                _record_geo_runs(job, geo_before)
            if job.uses_drive:
                forget_disc_id_read()
            _log_ended_burn(job)
            _record_test_burn(job)
            if not job._unlogged:
                await asyncio.to_thread(_maybe_delete_iso_after_burn, job)
            if job.status == "done" and job.kind == "calibrate-export" and (job.meta or {}).get("media") == "cd":
                try:  # a CD preset gets the measured blank's capacity and media ID; a file that is no CD preset fails the job
                    if not job.meta.get("media_id"):
                        hist = (_job_batch(job) or {}).get("history") or []
                        job.meta["media_id"] = next((h["media_id"] for h in reversed(hist) if h.get("media_id") and not h.get("uncounted")), "")
                    await asyncio.to_thread(_finish_cd_preset, job)
                except Exception as exc:
                    job.emit(f"[error] the CD preset could not be finished: {exc}")
                    job.status = "failed"
                jb = _job_batch(job)
                if job.status == "done" and jb is not None and _batch_media(jb) != "cd":  # (an old batch without `media` is judged by its preset and name)
                    # A CD preset never becomes the measured preset of a DVD or BD-R batch (work_preset would build with it).
                    job.emit("[warning] the batch this calibration started on is not a CD batch, so it was not marked calibrated. Select the CD batch and pick this preset there.")
                    job.meta["skip_batch_mark"] = True
            if job.status == "done" and job.kind == "calibrate-export" and (job.meta or {}).get("media") != "cd":
                try:
                    await asyncio.to_thread(_name_dvd_preset, job)
                except (OSError, ValueError) as exc:  # the preset itself is fine
                    job.emit(f"[warning] could not name the preset after its batch: {exc}")
            if job.status == "done" and not (job.meta or {}).get("skip_batch_mark") and (job.kind == "calibrate-export" or (job.kind == "calibrate-geo" and (job.meta or {}).get("preset_file"))):
                _mark_batch_calibrated(job)


async def _run_job(job: Job) -> None:
    """Run the job to its very end. Its last status is sent here, when its records are written too, so the page reads them
    complete; nothing that goes wrong in them leaves the job open."""
    try:
        await _run_job_steps(job)
    except Exception as exc:
        logging.getLogger("holoburn").exception("job %s: the work after the run failed", job.id)
        job.emit(f"[error] could not finish the records of this job: {exc}")
        if job.status in ("queued", "running"):
            job.status = "failed"
    _retry_unlogged_burns()
    job.finished_at = job.finished_at or time.time()
    job._over = True
    job.emit_status()


def start_job(
    kind: str,
    title: str,
    cmd: list[str],
    cwd: Path,
    uses_drive: bool = False,
    meta: Optional[dict[str, Any]] = None,
    py_task: Optional[Any] = None,
    frame_render: Optional[FrameRender] = None,
    publish: Optional[Path] = None,
) -> Job:
    job_id = uuid.uuid4().hex[:10]
    claimed = _claimed_outputs.get()
    meta = meta or {}
    if kind in ("burn", "calibrate-export", "calibrate-geo", "calibrate-timing"):  # these belong to the batch active now
        meta.setdefault("batch_id", _load_batch()["id"])
    job = Job(
        id=job_id,
        kind=kind,
        title=title,
        cmd=cmd,
        cwd=str(cwd),
        uses_drive=uses_drive,
        meta=meta,
        _py_task=py_task,
        _frame_render=frame_render,
        _new_output=claimed[-1] if claimed else None,
        _publish=publish,
    )
    JOBS[job_id] = job
    for hook in JOB_START_HOOKS:
        try:
            hook(job)
        except Exception:
            pass  # attribution/audit hooks must never block a job
    JOB_ORDER.insert(0, job_id)
    if len(JOB_ORDER) > 50:
        # Forget the oldest job that is over. One that isn't must stay: the burn/splice/delete guards look it up here.
        old = next((jid for jid in reversed(JOB_ORDER) if jid not in JOBS or JOBS[jid].finished_at is not None), None)
        if old is not None:
            JOB_ORDER.remove(old)
            JOBS.pop(old, None)
    asyncio.create_task(_run_job(job))
    return job


async def _store_upload(file: UploadFile, dest: Path) -> None:
    with dest.open("wb") as f:
        while chunk := await file.read(1024 * 1024):
            f.write(chunk)


async def save_upload(file: UploadFile, dest_dir: Path, prefix: str = "") -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    orig = Path(file.filename or "upload.bin").name
    safe = slugify(Path(orig).stem, "file") + re.sub(r"[^a-z0-9.]", "", Path(orig).suffix.lower())
    if prefix:
        safe = f"{prefix}-{safe}"
    dest = dest_dir / safe
    n = 1
    while True:
        try:
            f = dest.open("xb")  # two uploads can slug to one name: each keeps its own file
            break
        except FileExistsError:
            n += 1
            dest = dest_dir / f"{Path(safe).stem}-{n}{Path(safe).suffix}"
    with f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    return dest


def maybe_convert_model(path: Path, work_dir: Path) -> Path:
    """`path`, or its .obj copy in `work_dir` for a format the engine does not read. Slow: run it in a thread."""
    ext = path.suffix.lower()
    if ext in (".obj", ".stl"):
        return path
    if ext in (".glb", ".gltf", ".ply", ".off"):
        import trimesh

        try:
            check_model(path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        work_dir.mkdir(parents=True, exist_ok=True)
        out_path = work_dir / "model.obj"
        with MESH_WORK_LOCK:
            trimesh.load(str(path), force="mesh").export(str(out_path))
        return out_path
    raise HTTPException(
        status_code=400,
        detail=f"Unsupported 3D model format '{ext}'. Use .obj, .stl, .glb, .gltf, or .ply.",
    )


# ───────────────────────── UI ─────────────────────────


@app.head("/", include_in_schema=False)
@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> Response:
    page = (APP_DIR / "static" / "index.html").read_text(encoding="utf-8")
    page = page.replace("__APP_VERSION__", app.version)
    if drive_backend.mock_mode():
        page = _mock_api().inject_banner(page, _drive())  # the MOCK banner, on the server so it shows even if app.js fails
    return await page_response(page, request)


def _mock_api() -> Any:
    try:
        from mock_drive import api as mock_api
    except ImportError:
        from app.mock_drive import api as mock_api
    return mock_api


@app.get("/api/mode")
async def api_mode() -> dict[str, Any]:
    """{"mock": false} on a real install; the mock drive says so, with its scenario and speed."""
    return _mock_api().mode_info(_drive()) if drive_backend.mock_mode() else {"mock": False}


if drive_backend.mock_mode():
    _mock_api().install(app, _drive())  # /api/mock/* and /mock exist only here (404 on a real install)


# ───────────────────────── Drive & Presets ─────────────────────────


async def _probe_drive_snapshot() -> dict[str, Any]:
    """Query disc-probe info + dvd+rw-mediainfo (for BD-R HTL/LTH/spare-area detection). Raises DriveNotAnswering
    when the drive is marked as not answering, or does not answer within DRIVE_PROBE_LIMIT_S."""
    if _drive_stuck():
        raise drive_health.DriveNotAnswering()
    try:
        raw, raw_mediainfo = await asyncio.wait_for(_drive().probe_raw(), DRIVE_PROBE_LIMIT_S)
    except asyncio.TimeoutError:
        _drive_hung(f"the drive probe did not end in {DRIVE_PROBE_LIMIT_S:g} s")
        raise drive_health.DriveNotAnswering() from None
    except drive_health.DriveNotAnswering:
        _drive_hung("a read of the disc did not come back, or a drive tool could not be killed")
        raise

    drive_model = None
    media_type = None
    mid = None
    write_kbps: list[int] = []
    free_sectors = None
    no_disc = (
        drive_backend.says_no_disc(raw)
        or ("no media" in raw_mediainfo.lower() and not raw.strip())
    )

    for line in raw.splitlines():
        if line.startswith("Drive:"):
            drive_model = line.split(":", 1)[1].strip()
        elif line.startswith("Media:") or line.startswith("Current profile:"):
            media_type = line.split(":", 1)[1].strip()
        elif line.startswith("MID:") or "Media ID:" in line or "DVD-R MID:" in line or "BD-R MID:" in line:
            mid = line.split(":", 1)[1].strip().strip("'")
        elif "Write speed descriptor:" in line:
            m = re.search(r"write\s+(\d+)\s+kB/s", line)
            if m:
                write_kbps.append(int(m.group(1)))
        m_sec = re.search(r"free[_ ]sectors[\"']?\s*[:=]\s*(\d+)", line, re.IGNORECASE) or re.search(
            r"\((\d+)\s+sectors\s+free\)", line, re.IGNORECASE
        )
        if m_sec:
            free_sectors = int(m_sec.group(1))

    is_blank = (
        "disc status: empty" in raw.lower()
        or "disc status:           blank" in raw_mediainfo.lower()
        or "disc status: blank" in raw_mediainfo.lower()
    )
    guardrail = analyze_drive_media(
        no_disc=no_disc,
        is_blank=is_blank,
        media_type=media_type,
        mid=mid,
        free_sectors=free_sectors,
        raw_info=raw,
        raw_mediainfo=raw_mediainfo,
    )
    eff_media = guardrail.get("media_type") or media_type
    eff_mid = guardrail.get("mid") or mid
    eff_sectors = guardrail.get("free_sectors") if guardrail.get("free_sectors") is not None else free_sectors

    if guardrail.get("is_bdr"):
        one_x = BD_ONE_X_KBS
    elif guardrail.get("is_cd"):
        one_x = media_kinds.CD_ONE_X_KBS  # 4x/8x/16x/24x are 706/1411/2822/4234 kB/s, not DVD multiples
    else:
        one_x = DVD_ONE_X_KBS
    write_speeds: list[int] = []
    for kbps in write_kbps:
        x_speed = max(1, round(kbps / one_x))
        if x_speed not in write_speeds:
            write_speeds.append(x_speed)
    write_speeds.sort()
    if guardrail.get("is_cd"):
        # cd-support.md §4.4: the lowest CD speed the drive offers (a CD burn below it is raised to it, burn_iso)
        guardrail["recommended_speed"] = (write_speeds or [4])[0]

    combined_raw = raw if not raw_mediainfo else f"{raw.rstrip()}\n\n─── dvd+rw-mediainfo ───\n{raw_mediainfo}"
    return {
        "drive_model": drive_model or "Optical Drive",
        "no_disc": no_disc,
        "is_blank": is_blank,
        "media_type": eff_media,
        "mid": eff_mid,
        "free_sectors": eff_sectors,
        "write_speeds": write_speeds or ([2, 4, 6] if guardrail.get("is_bdr") else ([4, 8, 16] if guardrail.get("is_cd") else [2, 4, 6, 8])),
        "write_speeds_listed": bool(write_speeds),  # False: the list above is the stock one, not the drive's
        "capacity_sectors": guardrail.get("capacity_sectors"),
        "capacity_source": guardrail.get("capacity_source"),
        "track_free_blocks": guardrail.get("track_free_blocks"),
        "guardrail": guardrail,
        "raw": combined_raw,
    }


def _drive_batch_match(snap: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Which batch the disc in the drive belongs to, by media ID: a blank disc with a media ID gets the batch that
    has it (None: no batch does, a new spindle). A written disc is found by its disc ID first (the batch its burn
    was logged in); the media ID (the drive's, or the one in its record) only names the batch when that fails."""
    if snap.get("no_disc"):
        return None
    if snap.get("is_blank"):
        return _batch_match(clean_media_id(snap.get("mid")), blank=True) if clean_media_id(snap.get("mid")) else None
    return _used_batch_match(snap.get("disc_match"), snap.get("media_id"), snap.get("mid"))


@app.get("/api/drive/disc-id")
async def drive_disc_id() -> dict[str, Any]:
    """The HoloBurn disc ID on the disc in the drive, and what the batch history knows about it."""
    return await read_drive_disc_id()


def _not_answering_info() -> dict[str, Any]:
    """drive_info while the drive is marked: no command is sent."""
    return {
        "busy": False,
        "device": _drive_device(),
        "device_present": True,
        "not_answering": True,
        "message": drive_health.MESSAGE,
        "tray": _tray_summary(),
        "setup": _setup_brief(),
    }


@app.get("/api/drive/info")
async def drive_info(read_disc_id: bool = Query(True), retry: bool = Query(False)) -> dict[str, Any]:
    """`retry` is the owner's Check Again: it lets the drive be asked once more after it stopped answering."""
    # A direct Python call leaves the Query object here. A key can't clear the mark: that sends a command to a hung drive.
    if retry is True and current_actor.get() is None:
        drive_health.HEALTH.retry()
    if _drive_stuck() and _drive().present():
        return _not_answering_info()
    if DRIVE_LOCK.locked():
        return {
            "busy": True,
            "device": _drive_device(),
            "device_present": _drive().present(),
            "message": "Drive is busy with an active job.",
            "tray": _tray_summary(),
            "setup": _setup_brief(),
        }
    if not _drive().present():
        return {
            "busy": False,
            "device": _drive_device(),
            "device_present": False,
            "message": _no_drive_text(),
            "tray": _tray_summary(),
            "setup": _setup_brief(),
        }
    async with DRIVE_LOCK:
        try:
            snap = await _probe_drive_snapshot()
        except drive_health.DriveNotAnswering:
            return _not_answering_info()
        _tray_store().remember_model(_drive_device(), snap.get("drive_model"))
        disc: Optional[dict[str, Any]] = None
        # A written DVD-R or Blu-ray movie disc can carry a disc ID: read it, so the drive panel and the burn guard can name the disc.
        if read_disc_id and not snap["no_disc"] and not snap["is_blank"]:
            disc = await _read_disc_id_locked(snap)
    if _drive_stuck():
        return _not_answering_info()
    if disc is not None:
        snap = {**snap, "disc_id": disc["disc_id"], "disc_serial": disc["disc_serial"], "media_id": disc.get("media_id"), "disc_id_status": disc["status"],
                "disc_id_message": disc["message"], "disc_match": disc["match"]}
        if disc["status"] == "stamped" and not (snap.get("guardrail") or {}).get("is_rewritable"):
            gr = dict(snap.get("guardrail") or {})
            gr["detail"] = f"{disc['message']} Insert a fresh blank disc to burn."
            snap["guardrail"] = gr

    snap = {"media_id": None, **snap}  # media_id: the one in a written disc's ID record (mid is what the drive reads)
    snap["batch_match"] = _drive_batch_match(snap)
    snap["disc_slot"] = _slot_for_serial_any(str(snap.get("disc_serial") or ""))  # a rewritable batch's disc, found by its serial
    with _BATCHES_LOCK:
        b = _load_batch()
        if snap["no_disc"] and b.get("in_drive"):
            b["in_drive"] = False
            _save_batch(b)
        elif (not snap["no_disc"]) and snap["is_blank"] and not b.get("in_drive") and _snap_media_kind(snap) == _batch_media(b):
            b["in_drive"] = True
            _save_batch(b)

    return {
        "busy": False,
        "device": _drive_device(),
        "device_present": True,
        **snap,
        "tray": _tray_summary(),
        "setup": _setup_brief(),
    }


@app.get("/api/bluray/carriers")
async def bluray_carriers() -> dict[str, Any]:
    """Return the ISO/IEC 30190 1-7PP Q byte carriers (computed) and BD-R vs DVD-R TIR optics."""
    return get_carrier_catalog()



@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    out = render_worker.mask_settings(_load_settings())
    out["simulation_removed_notice"] = simulation_notice()
    try:
        if _json_object(SETTINGS_FILE.read_bytes()) is None:
            out["damaged_copy"] = _damaged_copy(SETTINGS_FILE).name  # until the next save; the UI tells the owner
    except OSError:
        pass
    return out


@app.post("/api/settings/simulation-ack")
async def post_simulation_ack() -> dict[str, Any]:
    """The owner has read that Simulation was removed and Burn writes a real disc. Only HoloBurn's page may say so."""
    if current_actor.get() is not None:
        raise HTTPException(status_code=403, detail="Only the owner can confirm this, in HoloBurn")
    cur = _load_settings(to_change=True)
    cur["burn_dummy"] = False
    _write_json_atomic(SETTINGS_FILE, cur)
    _auto_backup_data()
    return {"ok": True}


def _preset_lr_pair(preset: str) -> str:
    """Stored winning L/R grating pair for a disc preset, or "" when none is set."""
    pairs = _load_settings().get("lr_pairs") or {}
    pair = str(pairs.get(str(preset or "").strip(), "") if isinstance(pairs, dict) else "").strip().upper()
    return pair if pair in GRATING_PAIRS else ""


@app.post("/api/settings/lr-pair")
async def post_settings_lr_pair(preset: str = Form(...), pair: str = Form(default="")) -> dict[str, Any]:
    """Set (or clear, with an empty pair) the default L/R grating pair for one disc preset."""
    preset_id = (preset or "").strip()[:120]
    if not preset_id:
        raise HTTPException(status_code=400, detail="Missing preset")
    eff = (pair or "").strip().upper()
    if eff and eff not in GRATING_PAIRS:
        raise HTTPException(status_code=400, detail=f"Unknown L/R grating pair: {pair}")
    if media_kinds.preset_media(preset_id, PRESETS_DIR) == "cd":
        raise HTTPException(status_code=400, detail="CD presets have no L/R grating pair")
    cur = _load_settings(to_change=True)
    pairs = dict(cur.get("lr_pairs") or {}) if isinstance(cur.get("lr_pairs"), dict) else {}
    if eff:
        pairs[preset_id] = eff
    else:
        pairs.pop(preset_id, None)
    cur["lr_pairs"] = pairs
    _write_json_atomic(SETTINGS_FILE, cur)
    _auto_backup_data()
    return {"ok": True, "lr_pairs": pairs}


CLEARABLE_SETTINGS = (
    "cal_timing_speed", "cal_geo_speed", "cal_preset_name", "hf_api_token",
    "ai_image_api_key", "ai_image_model", "ai_image_endpoint", "ai_3d_api_key", "ai_3d_model", "ai_3d_endpoint",
)


@app.post("/api/settings")
async def post_settings(
    burn_engine: Optional[str] = Form(None),
    burn_speed: Optional[int] = Form(None),
    cal_burn_speed: Optional[int] = Form(None),
    burn_dummy: Optional[bool] = Form(None),
    burn_eject: Optional[bool] = Form(None),
    show_all_presets: Optional[bool] = Form(None),
    cal_timing_speed: Optional[str] = Form(None),
    cal_geo_speed: Optional[str] = Form(None),
    cd_geo_mode: Optional[str] = Form(None),
    cal_preset_name: Optional[str] = Form(None),
    cal_quadratic: Optional[bool] = Form(None),
    default_preset: Optional[str] = Form(None),
    default_patterns: Optional[str] = Form(None),
    default_off_mode: Optional[str] = Form(None),
    default_detail: Optional[float] = Form(None),
    default_distance: Optional[float] = Form(None),
    default_coverage: Optional[str] = Form(None),
    default_views: Optional[int] = Form(None),
    default_turn: Optional[float] = Form(None),
    default_no_test: Optional[bool] = Form(None),
    disc_grid_mm: Optional[float] = Form(None),
    max_queued_jobs: Optional[int] = Form(None),
    max_iso_storage_gb: Optional[int] = Form(None),
    delete_iso_after_burn: Optional[bool] = Form(None),
    iso_auto_clean: Optional[str] = Form(None),
    rw_burn_approval: Optional[str] = Form(None),
    ui_theme: Optional[str] = Form(None),
    ui_scheme: Optional[str] = Form(None),
    preview_quality: Optional[str] = Form(None),
    model_optimize_budget: Optional[int] = Form(None),
    depth_engine: Optional[str] = Form(None),
    hf_api_token: Optional[str] = Form(None),
    ai_enabled: Optional[bool] = Form(None),
    ai_image_provider: Optional[str] = Form(None),
    ai_image_api_key: Optional[str] = Form(None),
    ai_image_model: Optional[str] = Form(None),
    ai_image_endpoint: Optional[str] = Form(None),
    ai_3d_provider: Optional[str] = Form(None),
    ai_3d_api_key: Optional[str] = Form(None),
    ai_3d_model: Optional[str] = Form(None),
    ai_3d_endpoint: Optional[str] = Form(None),
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    # FastAPI reads an empty form field as "not sent". These can be emptied, so look at the raw form.
    if request is not None:
        form = await request.form()
        patch.update({k: "" for k in CLEARABLE_SETTINGS if form.get(k) == ""})
    for k, val in (
        ("burn_engine", burn_engine),
        ("burn_speed", burn_speed),
        ("cal_burn_speed", cal_burn_speed),
        ("burn_dummy", burn_dummy),
        ("burn_eject", burn_eject),
        ("show_all_presets", show_all_presets),
        ("cal_timing_speed", cal_timing_speed),
        ("cal_geo_speed", cal_geo_speed),
        ("cd_geo_mode", cd_geo_mode),
        ("cal_preset_name", cal_preset_name),
        ("cal_quadratic", cal_quadratic),
        ("default_preset", default_preset),
        ("default_patterns", default_patterns),
        ("default_off_mode", default_off_mode),
        ("default_detail", default_detail),
        ("default_distance", default_distance),
        ("default_coverage", default_coverage),
        ("default_views", default_views),
        ("default_turn", default_turn),
        ("default_no_test", default_no_test),
        ("disc_grid_mm", disc_grid_mm),
        ("max_queued_jobs", max_queued_jobs),
        ("max_iso_storage_gb", max_iso_storage_gb),
        ("delete_iso_after_burn", delete_iso_after_burn),
        ("iso_auto_clean", iso_auto_clean),
        ("rw_burn_approval", rw_burn_approval),
        ("ui_theme", ui_theme),
        ("ui_scheme", ui_scheme),
        ("preview_quality", preview_quality),
        ("model_optimize_budget", model_optimize_budget),
        ("depth_engine", depth_engine),
        ("hf_api_token", hf_api_token),
        ("ai_enabled", ai_enabled),
        ("ai_image_provider", ai_image_provider),
        ("ai_image_api_key", ai_image_api_key),
        ("ai_image_model", ai_image_model),
        ("ai_image_endpoint", ai_image_endpoint),
        ("ai_3d_provider", ai_3d_provider),
        ("ai_3d_api_key", ai_3d_api_key),
        ("ai_3d_model", ai_3d_model),
        ("ai_3d_endpoint", ai_3d_endpoint),
    ):
        if val is not None:
            patch[k] = val
    return render_worker.mask_settings(_save_settings(patch))


@app.get("/api/batches")
async def list_batches() -> dict[str, Any]:
    with _BATCHES_LOCK:
        _retry_unlogged_burns()
        store = _load_batches_store()
        _backfill_output_ids(store)  # old entries get the output they burned, when that is certain
        store = _save_batches_store(store)
    for b in store.get("batches") or []:
        for h in b.get("history") or []:
            lid = h.get("library_item_id")
            if lid:
                lib_dir = library_item_path(LIBRARY_DIR, lid)
                meta_p = lib_dir / "meta.json" if lib_dir else None
                h["library_item_exists"] = meta_p is not None and meta_p.exists()
                if h["library_item_exists"] and not h.get("library_item_name"):
                    try:
                        h["library_item_name"] = json.loads(meta_p.read_text(encoding="utf-8")).get("name", "")
                    except Exception:
                        pass
    for b in store.get("batches") or []:
        _batch_out(b)
    return store


def _snap_media_kind(snap: dict[str, Any]) -> str:
    """"dvd", "bdr" or "cd" for the disc a drive probe saw (BD-R, BD-R LTH, BD-RE and other Blu-ray discs count as "bdr";
    CD-R and CD-RW as "cd")."""
    gr = snap.get("guardrail") or {}
    return "bdr" if gr.get("is_bdr") else ("cd" if gr.get("is_cd") else "dvd")


async def _disc_in_drive_capacity() -> Optional[int]:
    """The ATIP capacity (sectors) of the CD in the drive, read now, or None (no drive, busy, not a CD, no ATIP)."""
    if not _drive().present() or DRIVE_LOCK.locked():
        return None
    try:
        async with DRIVE_LOCK:
            snap = await _probe_drive_snapshot()
    except Exception:
        return None
    return snap.get("capacity_sectors") if _snap_media_kind(snap) == "cd" else None


async def _disc_in_drive_rewritable() -> bool:
    """True when the disc in the drive is rewritable (BD-RE, DVD±RW, CD-RW), read now; False when it is not or cannot be read."""
    if not _drive().present() or DRIVE_LOCK.locked():
        return False
    try:
        async with DRIVE_LOCK:
            snap = await _probe_drive_snapshot()
    except Exception:
        return False
    return not snap.get("no_disc") and bool((snap.get("guardrail") or {}).get("is_rewritable"))


async def _disc_in_drive_media() -> tuple[str, str, bool]:
    """(media ID, "dvd"/"bdr"/"cd", is_blank) of the disc in the drive, read now, or ("", "", False) when there is no drive,
    it is busy, or nothing is in it. The media ID of a written disc may be "" (a burned BD-R does not give it)."""
    if not _drive().present() or DRIVE_LOCK.locked():
        return "", "", False
    try:
        async with DRIVE_LOCK:
            snap = await _probe_drive_snapshot()
    except Exception:
        return "", "", False
    if snap.get("no_disc"):
        return "", "", False
    return clean_media_id(snap.get("mid")), _snap_media_kind(snap), bool(snap.get("is_blank"))


def _media_kind_error() -> str:
    return "media is " + ", ".join(f'"{k}"' for k in media_kinds.MEDIA_KINDS[:-1]) + f' or "{media_kinds.MEDIA_KINDS[-1]}"'


@app.post("/api/batches")
async def create_batch(
    name: str = Form("Verbatim AZO DVD-R (MCC 03RG20)"),
    total: int = Form(50),
    code: Optional[str] = Form(None),
    notes: str = Form(""),
    media_id: str = Form(""),
    media: str = Form(""),
    in_drive: bool = Form(False),
    from_drive: bool = Form(False),
    capacity_sectors: int = Form(0),
    rewritable: Optional[bool] = Form(None),
) -> dict[str, Any]:
    """Make a batch and select it. media_id and media ("dvd", "bdr" or "cd") say which blank it holds; from_drive reads
    them from the disc in the drive instead (a blank in the drive then also counts as in the drive). rewritable says the
    discs are BD-RE / DVD±RW / CD-RW (fixed disc slots); left out, it is read from the disc in the drive (from_drive) or the name."""
    _check_batch_total(total)
    media_id = clean_media_id(media_id)
    media = media.strip().lower()
    capacity_sectors = capacity_sectors if isinstance(capacity_sectors, int) else 0  # (a direct call may leave it at the Form default)
    if media and media not in media_kinds.MEDIA_KINDS:
        raise HTTPException(status_code=400, detail=_media_kind_error())
    if from_drive:
        d_mid, d_media, d_blank = await _disc_in_drive_media()
        media_id = media_id or d_mid
        media = media or d_media
        in_drive = in_drive or (d_blank and bool(d_media))
        if d_media == "cd" and not capacity_sectors:
            capacity_sectors = await _disc_in_drive_capacity() or 0
        if not isinstance(rewritable, bool):
            rewritable = await _disc_in_drive_rewritable() if d_media else None
    if not isinstance(rewritable, bool):  # (a direct call may leave it at the Form default)
        rewritable = _derive_rewritable({"name": name})
    with _BATCHES_LOCK:
        store = _load_batches_store()
        existing = {b["id"] for b in store["batches"]}
        bid = (code or "").strip().upper()[:24] or _gen_batch_code(existing)
        if bid in existing:  # only a typed ID: a generated one is new
            raise HTTPException(status_code=409, detail=f"Batch code {bid} is already used by another batch.")
        nb = _normalize_batch({
            "id": bid,
            "name": name,
            "total": total,
            "burned_good": 0,
            "void_discs": 0,
            "in_drive": in_drive,
            "notes": notes,
            "media_id": media_id,
            "media": media,
            "capacity_sectors": capacity_sectors,
            "rewritable": rewritable,
            "history": [],
        }, bid)
        store["batches"].append(nb)
        store["active_id"] = nb["id"]
        return _save_batches_store(store)


@app.post("/api/batches/select")
async def select_batch(batch_id: str = Form(...)) -> dict[str, Any]:
    """Make a batch the active one. An archived batch comes back into the list."""
    with _BATCHES_LOCK:
        store = _load_batches_store()
        if not any(b["id"] == batch_id for b in store["batches"]):
            raise HTTPException(status_code=404, detail="Batch not found")
        store["active_id"] = batch_id
        return _save_batches_store(store)


def _entry_counted(entry: dict[str, Any]) -> bool:
    """False for a burn whose disc was burned again (rewritten) or never used a blank of this batch (_off_batch)."""
    return not entry.get("rewritten") and not _off_batch(entry)


def _batch_of_entry(entry_id: str) -> dict[str, Any]:
    """The batch whose log holds this entry, which need not be the selected one (another tab or an assistant may have
    switched). The selected batch when none does."""
    store = _load_batches_store()
    for b in store["batches"]:
        if any(h.get("id") == entry_id for h in b.get("history") or []):
            return b
    return next((b for b in store["batches"] if b["id"] == store["active_id"]), store["batches"][0])


@app.post("/api/batches/entry/{entry_id}")
async def update_batch_entry(
    entry_id: str,
    outcome: Optional[str] = Form(None),
    label: Optional[str] = Form(None),
    library_item_id: Optional[str] = Form(None),
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    if outcome is not None and outcome not in VALID_OUTCOMES:
        raise HTTPException(status_code=400, detail="Invalid outcome")
    # FastAPI reads an empty form field as "not sent": an empty model means unlink.
    if library_item_id is None and request is not None and (await request.form()).get("library_item_id") == "":
        library_item_id = ""
    with _BATCHES_LOCK:
        b = _batch_of_entry(entry_id)
        for item in b.get("history", []):
            if item.get("id") == entry_id:
                if outcome is not None:
                    old_out = item.get("outcome", "void")
                    if old_out != outcome:
                        if not _entry_counted(item):
                            pass  # its count was already taken back, or it was never counted here
                        elif old_out == "good" and outcome != "good":
                            b["burned_good"] = max(0, int(b.get("burned_good", 0)) - 1)
                            b["void_discs"] = int(b.get("void_discs", 0)) + 1
                        elif old_out != "good" and outcome == "good":
                            b["void_discs"] = max(0, int(b.get("void_discs", 0)) - 1)
                            b["burned_good"] = int(b.get("burned_good", 0)) + 1
                        item["outcome"] = outcome
                if label is not None:
                    item["label"] = label.strip()[:160]
                if library_item_id is not None:
                    lid = library_item_id.strip()
                    if not lid:
                        item.pop("library_item_id", None)
                        item.pop("library_item_name", None)
                    else:
                        try:
                            lmeta = _load_library_meta(lid)
                            item["library_item_id"] = lid
                            item["library_item_name"] = str(lmeta.get("name") or lid)[:120]
                        except HTTPException:
                            raise HTTPException(status_code=404, detail="Library item not found")
                _save_batch(b)
                return _load_batches_store()
    raise HTTPException(status_code=404, detail="Entry not found")


def _undo_rewrite(b: dict[str, Any], hist: list[dict[str, Any]], removed: dict[str, Any]) -> None:
    """`removed` left the log: the burn it wrote over is the disc's last one again and counts again (_record_burn_in_batch
    took its count back). When the disc was burned once more after `removed`, that later burn now follows the older one."""
    if removed.get("rewrite_of") == "other_batch":  # nothing was counted: only the chain of this disc's burns
        later = next((e for e in hist if e.get("replaced_entry") == removed.get("id")), None)
        if later is not None:
            later["replaced_entry"] = removed.get("replaced_entry")
            return
        prev = next((e for e in hist if removed.get("replaced_entry") and e.get("id") == removed["replaced_entry"]), None)
        if prev is not None:
            prev.pop("rewritten", None)
        return
    later = next((e for e in hist if e.get("rewrite_of") == removed.get("id")), None)
    if later is not None:
        later["rewrite_of"] = removed.get("rewrite_of")
        return
    prev = next((e for e in hist if e.get("id") == removed.get("rewrite_of") and e.get("rewritten")), None)
    if prev is not None:
        prev.pop("rewritten")
        key = "burned_good" if prev.get("outcome") == "good" else "void_discs"
        b[key] = int(b.get(key, 0)) + 1


@app.delete("/api/batches/entry/{entry_id}")
async def delete_batch_entry(entry_id: str) -> dict[str, Any]:
    with _BATCHES_LOCK:
        b = _batch_of_entry(entry_id)
        hist = list(b.get("history") or [])
        for idx, item in enumerate(hist):
            if item.get("id") == entry_id:
                out = item.get("outcome", "void")
                if not _entry_counted(item):
                    pass
                elif out == "good":
                    b["burned_good"] = max(0, int(b.get("burned_good", 0)) - 1)
                else:
                    b["void_discs"] = max(0, int(b.get("void_discs", 0)) - 1)
                hist.pop(idx)
                _undo_rewrite(b, hist, item)
                b["history"] = hist
                _save_batch(b)
                return _load_batches_store()
    raise HTTPException(status_code=404, detail="Entry not found")


@app.get("/api/batch")
async def get_batch() -> dict[str, Any]:
    with _BATCHES_LOCK:
        return _batch_out(_save_batch(_load_batch()))


@app.post("/api/batch")
async def update_batch(
    action: Optional[str] = Form(None),
    name: Optional[str] = Form(None),
    total: Optional[int] = Form(None),
    burned_good: Optional[int] = Form(None),
    void_discs: Optional[int] = Form(None),
    in_drive: Optional[bool] = Form(None),
    notes: Optional[str] = Form(None),
    label: Optional[str] = Form(None),
    media_id: Optional[str] = Form(None),
    media: Optional[str] = Form(None),
    code: Optional[str] = Form(None),
    capacity_sectors: Optional[int] = Form(None),
    rewritable: Optional[bool] = Form(None),
    archived: Optional[bool] = Form(None),
    batch_id: Optional[str] = Form(None),
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Change the active batch, or the batch_id one. code renames it (RANDOM gives a word code like AMBER-1). archived
    takes it out of the batch list (its burn log stays); archiving the active batch makes another one active."""
    _check_batch_total(total)
    if media is not None and media.strip().lower() not in ("", *media_kinds.MEDIA_KINDS):
        raise HTTPException(status_code=400, detail=_media_kind_error())
    if request is not None and (await request.form()).get("notes") == "":
        notes = ""  # FastAPI reads an emptied field as "not sent", and only changed fields are sent
    with _BATCHES_LOCK:
        if isinstance(batch_id, str) and batch_id:  # (a direct call gets the Form default, not a str)
            b = _batch_by_id(batch_id)
            if b is None:
                raise HTTPException(status_code=404, detail="That batch is gone. Nothing was saved.")
        else:
            b = _load_batch()
        if isinstance(total, int) and total < int(b.get("total", 0)):
            if b.get("rewritable"):  # burns overwrite the same discs, so count disc numbers
                used = max([int(e.get("disc_no") or 0) for e in b.get("history") or []] + [0])
            else:
                used = next_disc_no({
                    **b,
                    "burned_good": burned_good if isinstance(burned_good, int) else b.get("burned_good", 0),
                    "void_discs": void_discs if isinstance(void_discs, int) else b.get("void_discs", 0),
                }) - 1
            if total < used and action is None:
                raise HTTPException(status_code=400, detail=f"This batch already has {used} discs logged, so its total cannot be {total}. Enter {used} or more.")
        # (a direct call that leaves it out gets the Form default, not a bool)
        if archived is True and not any(x["id"] != b["id"] and not x["archived"] for x in _load_batches_store()["batches"]):
            raise HTTPException(status_code=409, detail="This is the only batch in use, so it cannot be archived. Add or restore another batch first.")
        if code is not None:
            store = _load_batches_store()
            others = {x["id"] for x in store["batches"] if x["id"] != b["id"]}
            new_id = code.strip().upper()[:24]
            if new_id in ("", "RANDOM"):
                new_id = _gen_batch_code(others)
            if new_id in others:
                raise HTTPException(status_code=409, detail=f"Batch code {new_id} is already used")
            old_id = b["id"]
            if new_id != old_id:
                meta = _load_preset_meta()
                changed = False
                for m in meta.values():
                    ids = m.get("batch_ids") if isinstance(m, dict) else None
                    if ids and old_id in ids:
                        m["batch_ids"] = [new_id if i == old_id else i for i in ids]
                        changed = True
                if changed:
                    _save_preset_meta(meta)
                for x in store["batches"]:
                    if x["id"] == old_id:
                        x["id"] = new_id
                if store.get("active_id") == old_id:
                    store["active_id"] = new_id
                _save_batches_store(store)
                b = _batch_by_id(new_id) or _load_batch()
                _rename_geo_run_batch(old_id, new_id)
                for job in JOBS.values():  # a job of this batch still finds it under its new code
                    if job.meta.get("batch_id") == old_id:
                        job.meta["batch_id"] = new_id
                        if job._burn_record is not None and (job.status == "running" or (job._unlogged and job._burn_record_end)):
                            _save_burn_record(job)
        if action in ("add_good", "add_void", "add_calibration", "add_bad"):
            outcome_map = {
                "add_good": ("good", "Manual +1 Good"),
                "add_void": ("void", "Manual +1 Void"),
                "add_calibration": ("calibration", "Calibration disc"),
                "add_bad": ("bad", "Bad hologram"),
            }
            outcome, default_lbl = outcome_map[action]
            manual_no = None if b.get("rewritable") else next_disc_no(b)
            if outcome == "good":
                b["burned_good"] = int(b.get("burned_good", 0)) + 1
            else:
                b["void_discs"] = int(b.get("void_discs", 0)) + 1
            b["in_drive"] = False
            b.setdefault("history", []).append({
                "id": uuid.uuid4().hex[:8],
                "ts": int(time.time()),
                "outcome": outcome,
                "label": label or default_lbl,
                **({} if manual_no is None else {"disc_no": manual_no}),
            })
        elif action == "sub_good":
            b["burned_good"] = max(0, int(b.get("burned_good", 0)) - 1)
        elif action == "sub_void":
            b["void_discs"] = max(0, int(b.get("void_discs", 0)) - 1)
        elif action == "reset":  # counts and log only: the batch stays what it is (id, name, kind, size, calibration)
            b.update(burned_good=0, void_discs=0, in_drive=False, history=[])
        else:
            if name is not None:
                b["name"] = name
            if total is not None:
                b["total"] = total
            if burned_good is not None:
                b["burned_good"] = burned_good
            if void_discs is not None:
                b["void_discs"] = void_discs
            if in_drive is not None:
                b["in_drive"] = in_drive
            if notes is not None:
                b["notes"] = notes
            if media_id is not None:
                b["media_id"] = clean_media_id(media_id)
            if media is not None:
                b["media"] = media.strip().lower()
            if isinstance(capacity_sectors, int):  # (a direct call that leaves it out gets the Form default, not an int)
                b["capacity_sectors"] = max(0, capacity_sectors)
            if isinstance(rewritable, bool):  # (same: the Form default is not a bool)
                b["rewritable"] = rewritable
            if isinstance(archived, bool):
                b["archived"] = archived
        return _save_batch(b)


def _tray_store() -> tray_caps.TrayCapsStore:
    return tray_caps.TrayCapsStore(TRAY_CAPS_FILE)


def _tray_key() -> str:
    """Results are kept per drive model (learned by drive_info), else per device path."""
    return _tray_store().key_for(_drive_device())


def eject_needs_approval() -> bool:
    """An assistant's eject needs the owner's approval until Test close has worked on this drive (close is verified).

    The kernel's "Can close tray" does not count, and neither does a drive the owner marked as unable to close."""
    return not tray_caps.close_verified(_tray_store().get(_tray_key()))


def _tray_summary() -> dict[str, Any]:
    """The short `tray` field of drive_info and drive_tray: what an assistant needs to know before it moves the tray.

    eject / close: works | failed (tested here), reported_yes | reported_no (the kernel says so, not tested), unknown;
    close is marked_unable when the owner says the drive cannot close its tray."""
    d = _tray_store().get(_tray_key())
    rep = tray_caps.parse_info(_drive().proc_cdrom_info(), _drive().device)

    def level(action: str) -> str:
        st = d[action]["state"]
        return st if st != "untested" else (f"reported_{rep[action]}" if rep[action] in ("yes", "no") else "unknown")

    return {
        "eject": level("eject"),
        "close": "marked_unable" if d["close_unsupported_manual"] else level("close"),
        "close_unsupported_manual": d["close_unsupported_manual"],
        "eject_needs_approval": not tray_caps.close_verified(d),
    }


# ---------------------------------------------------------------- drive setup (docs/specs/mock-drive.md, section 8)
# The first-time setup of a drive: tray test, what it writes, its speeds, an optional test-burn record. It sits in
# tray_caps.json (the drive record) and gates the Spindle Calibration Wizard. Nothing here moves the tray or burns:
# the tray tests are the owner's buttons, and the only drive access is the read-only scan.

def _setup_brief() -> dict[str, Any]:
    """The short `setup` field of drive_info: where the setup stands, and whether the calibration wizard may run."""
    drive = _tray_store().get(_tray_key())
    st = tray_caps.setup_state(drive, _drive().present())
    s = drive["drive_setup"]
    last = s["test_burns"][-1] if s["test_burns"] else None
    return {
        "state": st,
        "calibration_ready": st in ("complete", "skipped") or (st != "no_drive" and tray_caps.drive_test_done(drive)),
        "steps": tray_caps.setup_steps(drive),
        "missing": tray_caps.setup_missing(drive),
        "summary": tray_caps.setup_summary(drive),
        "capabilities": {f: s["capabilities"].get(f, {}).get("level", "unknown") for f in tray_caps.FAMILIES},
        "speeds": s["speeds"],
        "last_test_burn": {k: last[k] for k in ("ts", "media", "speed", "result")} if last else None,
        "done_at": s["done_at"],
        "skipped_at": s["skipped_at"],
    }


def _setup_view() -> dict[str, Any]:
    """Everything the setup card shows (GET /api/drive/setup): the brief, plus the capability table with its source,
    the stored test burns and the tray results the setup rests on."""
    present = _drive().present()
    key = _tray_key()
    drive = _tray_store().get(key)
    s = drive["drive_setup"]
    brief = _setup_brief()
    return {
        **brief,
        "device": _drive_device(),
        "device_present": present,
        "drive": key,
        "identity": s["identity"],
        "scanned_at": s["scanned_at"],
        "capabilities": {f: {"level": s["capabilities"].get(f, {}).get("level", "unknown"),
                             "source": s["capabilities"].get(f, {}).get("source", ""),
                             "name": tray_caps.FAMILY_NAMES[f]} for f in tray_caps.FAMILIES},
        "test_burns": s["test_burns"],
        "tray": {"eject": drive["eject"]["state"], "close": drive["close"]["state"],
                 "close_unsupported_manual": drive["close_unsupported_manual"],
                 "done": tray_caps.drive_test_done(drive)},
        "gate_message": "" if brief["calibration_ready"] else (
            "No disc drive found." if not present else "Set up your drive first."),
    }


_TRAY_STATE_NAMES = {tray_caps.CDS_TRAY_OPEN: "open", tray_caps.CDS_NO_DISC: "closed", tray_caps.CDS_DISC_OK: "closed",
                     tray_caps.CDS_DRIVE_NOT_READY: "not_ready"}


_tray_call: Optional[tuple["asyncio.Future[Optional[int]]", threading.Thread]] = None


async def _tray_status() -> Optional[int]:
    """CDS_* or None. One open/ioctl at a time: callers share it, and past TRAY_STATUS_LIMIT_S the drive is marked.
    It runs in a daemon thread of its own, as a thread stuck in the kernel cannot be stopped."""
    global _tray_call
    if _drive_stuck():
        return None
    loop = asyncio.get_running_loop()
    if _tray_call is None or _tray_call[0].done() or _tray_call[0].get_loop() is not loop:
        future: asyncio.Future[Optional[int]] = loop.create_future()
        read = _drive().tray_status

        def work() -> None:
            try:
                value, error = read(), None
            except Exception as exc:
                value, error = None, exc

            def done() -> None:
                if not future.done():
                    future.set_exception(error) if error is not None else future.set_result(value)

            with contextlib.suppress(RuntimeError):  # the loop is closed
                loop.call_soon_threadsafe(done)

        thread = threading.Thread(target=work, daemon=True, name="tray-status")
        _tray_call = (future, thread)
        thread.start()
    future, thread = _tray_call
    try:
        return await asyncio.wait_for(asyncio.shield(future), TRAY_STATUS_LIMIT_S)
    except asyncio.TimeoutError:
        _drive_hung("reading the tray state did not return", thread.is_alive)
        return None


async def _tray_caps_view() -> dict[str, Any]:
    """Everything the Optical Drive card and the drive test card show (GET /api/drive/tray-caps)."""
    present = _drive().present()
    key = _tray_key()
    drive = _tray_store().get(key)
    busy = drive_busy_reason() if present else None
    status = await _tray_status() if present and not busy else None
    stuck = present and _drive_stuck()
    tray = "busy" if busy else _TRAY_STATE_NAMES.get(status, "unknown") if present else "unknown"
    manual = drive["close_unsupported_manual"]
    if not present:
        reason = _no_drive_text() if burn_helper.is_remote(_drive()) else f"No disc drive at {DISC_DEVICE}."
    else:
        reason = busy or (drive_health.MESSAGE if stuck else "")
    if reason:
        eject_hint = close_hint = reason
    else:
        eject_hint = "The tray is already open. Test close first." if tray == "open" else ""
        close_hint = ("This drive is marked as unable to close its tray." if manual
                      else "Open the tray first." if tray != "open" else "")
    return {
        "device": _drive_device(),
        "device_present": present,
        "drive": key,
        "busy": bool(busy),
        "busy_reason": busy or "",
        "not_answering": stuck,
        "reported": tray_caps.parse_info(_drive().proc_cdrom_info(), _drive().device),
        "tested": {"eject": drive["eject"], "close": drive["close"]},
        "close_unsupported_manual": manual,
        "tray_state": tray,
        "disc_inside": True if status == tray_caps.CDS_DISC_OK else False if status in (tray_caps.CDS_NO_DISC, tray_caps.CDS_TRAY_OPEN) else None,
        "can_test_eject": not eject_hint,
        "can_test_close": not close_hint,
        "eject_hint": eject_hint,
        "close_hint": close_hint,
        "drive_test_done": tray_caps.drive_test_done(drive),
        "eject_needs_approval": not tray_caps.close_verified(drive),
        "approval_rule": ("Assistants can eject without approval: close works on this drive."
                          if tray_caps.close_verified(drive)
                          else "Assistants need your approval to eject until Test close works."),
    }


@app.get("/api/drive/tray-caps")
async def drive_tray_caps() -> dict[str, Any]:
    """What the kernel reports, what was tested here, the manual override and the tray state now."""
    return await _tray_caps_view()


@app.post("/api/drive/tray-caps")
async def drive_tray_caps_set(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Set the owner's override "this drive can't close its tray". The web UI only: a key gets 403."""
    if current_actor.get() is not None:
        raise HTTPException(status_code=403, detail="The tray settings are for the owner, in HoloBurn")
    value = payload.get("close_unsupported_manual")
    if not isinstance(value, bool):
        raise HTTPException(status_code=400, detail="close_unsupported_manual must be true or false")
    _tray_store().set_manual(_tray_key(), value)
    return await _tray_caps_view()


@app.post("/api/drive/tray-test")
async def drive_tray_test(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Test eject / Test close. Close is checked by reading the tray state afterwards. The web UI only: a key gets 403."""
    if current_actor.get() is not None:
        raise HTTPException(status_code=403, detail="The tray tests are for the owner, in HoloBurn")
    action = payload.get("action")
    if action not in ("eject", "close"):
        raise HTTPException(status_code=400, detail="action must be eject or close")
    _require_drive()
    busy = drive_busy_reason()
    if busy:
        raise HTTPException(status_code=409, detail=busy)
    if action == "close" and _tray_store().get(_tray_key())["close_unsupported_manual"]:
        raise HTTPException(status_code=409, detail=tray_caps.MANUAL_CLOSE_MESSAGE)
    async with DRIVE_LOCK:
        status = await _tray_status()
        if action == "close":
            if status is None:
                raise HTTPException(status_code=409, detail="HoloBurn cannot read the tray state of this drive, so it cannot check a close.")
            if status != tray_caps.CDS_TRAY_OPEN:
                raise HTTPException(status_code=409, detail="Open the tray first (Test eject), then run Test close.")
        elif status == tray_caps.CDS_TRAY_OPEN:
            raise HTTPException(status_code=409, detail="The tray is already open. Run Test close first.")
        res = await _run_tray(action)
    drive = _tray_store().get(_tray_key())
    return {"action": action, "ok": res["ok"], "output": res["output"], "result": drive[action]["state"],
            "raw": res.get("raw", False), "caps": await _tray_caps_view()}


@app.get("/api/drive/setup")
async def drive_setup() -> dict[str, Any]:
    """The drive-setup record: state (no_drive, needs_setup, in_progress, complete, skipped), the steps, the capability
    table, write speeds, test-burn records, and `calibration_ready` for the Spindle Calibration Wizard. Reads the
    record only: it never probes or moves anything."""
    return _setup_view()


@app.post("/api/drive/setup")
async def drive_setup_set(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Run a setup action: scan (a read-only look at the drive: what it writes, its speeds), complete, skip or reset.
    The web UI only: a key gets 403. Never moves the tray and never burns."""
    if current_actor.get() is not None:
        raise HTTPException(status_code=403, detail="The drive setup is for the owner, in HoloBurn")
    action = payload.get("action")
    if action not in ("scan", "complete", "skip", "reset"):
        raise HTTPException(status_code=400, detail="action must be scan, complete, skip or reset")
    _require_drive(answering=action == "scan")  # the other actions only write the record
    store = _tray_store()
    if action == "scan":
        busy = drive_busy_reason()
        if busy:
            raise HTTPException(status_code=409, detail=busy)
        async with DRIVE_LOCK:
            snap = await _probe_drive_snapshot()
            parsed = tray_caps.parse_probe(snap.get("raw") or "")
            if not parsed["identity"]:
                raise HTTPException(status_code=409, detail="The drive did not answer. Check the cable and try again.")
            store.remember_model(_drive_device(), snap.get("drive_model"))
            kernel = tray_caps.kernel_capabilities(_drive().proc_cdrom_info(), _drive().device)
        store.record_scan(_tray_key(), parsed["identity"], kernel, parsed["family"],
                          bool(parsed["speeds"]), parsed["speeds"])
    elif action == "complete":
        missing = tray_caps.setup_missing(store.get(_tray_key()))
        if missing:
            raise HTTPException(status_code=409, detail=(
                "Finish the " + " and ".join({"tray": "tray test", "scan": "drive scan"}[m] for m in missing)
                + " first, or skip the setup."))
        store.mark_setup(_tray_key(), "complete")
    else:
        store.mark_setup(_tray_key(), action)
    return _setup_view()


@app.post("/api/drive/{action}")
async def drive_tray(action: str) -> dict[str, Any]:
    if action not in ("eject", "close"):
        raise HTTPException(status_code=400, detail="Invalid tray action")
    actor = current_actor.get()
    if action == "eject" and actor is not None and not actor.approved_eject and eject_needs_approval():
        # Until Test close has worked here, keys cannot open the tray on their own: only the eject approval path sets
        # approved_eject (UI requests carry no key).
        raise HTTPException(
            status_code=403,
            detail="Ejecting the tray needs the owner's approval: ask for it with the drive_tray tool (MCP), or eject it in HoloBurn",
        )
    _require_drive()
    busy = drive_busy_reason()  # a burn, calibration or any drive job: the tray stays shut, for everyone
    if busy:
        raise HTTPException(status_code=409, detail=busy)
    async with DRIVE_LOCK:
        res = await _run_tray(action)
    return {**res, "tray": _tray_summary()}


TRAY_VERIFY_S = 15.0  # how long a close is watched for the tray to shut
TRAY_POLL_S = 1.0
TRAY_STILL_OPEN = (
    "The drive took the close command, but the tray was still open after {s} seconds. Push the tray in with your finger."
)


async def _tray_command(action: str) -> dict[str, Any]:
    """Run the tray command through the drive backend (eject / eject -t, then the SG_IO close fallback). The caller
    holds DRIVE_LOCK."""
    forget_disc_id_read()
    return await _drive().tray_command(action)


async def _wait_tray_shut() -> Optional[bool]:
    """Watch the tray after a close command: True once it is no longer open, False if it stays open for TRAY_VERIFY_S
    seconds, None when its state cannot be read."""
    for _ in range(int(TRAY_VERIFY_S / TRAY_POLL_S) + 1):
        status = await _tray_status()
        if status is None:
            return None
        if status != tray_caps.CDS_TRAY_OPEN:
            return True
        await asyncio.sleep(TRAY_POLL_S)
    return False


async def _run_tray(action: str) -> dict[str, Any]:
    """Eject or close the tray, and remember how it went for this drive (tray_caps.json). The caller holds DRIVE_LOCK
    and has checked drive_busy_reason() (the burn's own auto-eject runs inside the burn job and skips that).

    A close counts as working only when the tray was seen open before and not open after: the command's exit code
    alone proves nothing. Close is skipped when the owner marked the drive as unable to close its tray."""
    not_answering = {"ok": False, "output": drive_health.MESSAGE}
    if _drive_stuck():
        return not_answering
    store, key = _tray_store(), _tray_key()
    if action == "close" and store.get(key)["close_unsupported_manual"]:
        return {"ok": False, "output": tray_caps.MANUAL_CLOSE_MESSAGE}
    before = await _tray_status() if action == "close" else None
    was_open = before == tray_caps.CDS_TRAY_OPEN
    closed_before = before in (tray_caps.CDS_NO_DISC, tray_caps.CDS_DISC_OK)  # then a close proves nothing either way
    if _drive_stuck():
        return not_answering
    try:
        res = await asyncio.wait_for(_tray_command(action), TRAY_COMMAND_LIMIT_S)
    except asyncio.TimeoutError:  # a hang says nothing about what the tray can do: not recorded
        _drive_hung(f"the {action} command did not end in {TRAY_COMMAND_LIMIT_S:g} s")
        return not_answering
    except FileNotFoundError:
        store.record(key, "eject", "failed", "eject: command not found")
        raise
    if action == "eject":
        store.record(key, "eject", "works" if res["ok"] else "failed", res["output"])
        if not res["ok"]:
            res["raw"] = True  # the command's own output: the page shows a sentence and keeps this under Raw output
        return res
    if res["ok"] and was_open:
        shut = await _wait_tray_shut()
        if _drive_stuck():
            return not_answering
        if shut:
            res["verified"] = True
            store.record(key, "close", "works")
        elif shut is False:
            res = {"ok": False, "output": TRAY_STILL_OPEN.format(s=int(TRAY_VERIFY_S))}
            store.record(key, "close", "failed", res["output"])
    elif not res["ok"] and not closed_before:
        store.record(key, "close", "failed", res["output"])
    if not res["ok"] and res["output"] != TRAY_STILL_OPEN.format(s=int(TRAY_VERIFY_S)):
        res["raw"] = True
    return res


@app.get("/api/presets")
async def list_presets() -> dict[str, Any]:
    text = await _engine_presets_text()
    return _presets_response(text)


async def _engine_presets_text() -> str:
    """What `holostudio3d presets` prints ("" when the engine is not installed)."""
    text = ""
    if shutil.which("holostudio3d"):
        proc = await asyncio.create_subprocess_exec(
            "holostudio3d",
            "presets",
            env=discprobe_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        text = out.decode("utf-8", errors="replace")
    return text


def _presets_response(text: str) -> dict[str, Any]:
    """The preset list from the engine's output plus the preset files it ignores. `problems` has one entry per preset
    or file that could not be used (file, id, reason), so a bad preset is never dropped without a word."""
    meta = _load_preset_meta()
    custom_files = {p.stem for p in PRESETS_DIR.glob("*.json")} if PRESETS_DIR.exists() else set()
    active = _load_batch()
    active_batch = active.get("id", DEFAULT_BATCH_ID)
    work = calibrated_preset()  # what a build with no preset uses, a known BD stock's own included

    presets: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    scan = preset_files.scan_dir(PRESETS_DIR)
    builtin_ids = media_kinds.builtin_preset_ids()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("Skipped "):
            continue
        parts = preset_files.split_engine_line(line, scan["dvd_ids"])
        if parts:
            pid, pname = parts
            if is_reserve_preset(pid):
                continue  # the copies of presets made to keep the disc ID strip free are not for choosing
            stem = _preset_stem(pid)
            is_custom = stem in custom_files and pid.lower() not in builtin_ids
            pmeta = meta.get(stem, {})
            scope = pmeta.get("scope", "shared" if is_custom else "builtin")
            batch_ids = list(pmeta.get("batch_ids") or [])
            mt = "bdr" if is_bdr_preset(pid, PRESETS_DIR) else "dvd"
            presets.append({
                "id": pid,
                "name": pname,
                "media_type": mt,
                "media_label": _preset_media_label(pid, pname, mt),
                "track_pitch_um": 0.32 if mt == "bdr" else 0.74,
                "custom": is_custom,
                "scope": scope,
                "batch_ids": batch_ids,
            })
            seen_ids.add(pid)
    # Append built-in BD-R 25GB HTL presets (ISO/IEC 30190 1-7PP + TIR)
    for bp in BUILTIN_BDR_PRESETS:
        if bp["id"] not in seen_ids:
            presets.append({
                "id": bp["id"],
                "name": bp["name"],
                "media_type": "bdr",
                "media_label": "BD-R",
                "track_pitch_um": round(load_bdr_preset_geometry(bp["id"])["track_pitch_um"], 6),
                "total_sectors": bp["total_sectors"],
                "media_ids": list(bp.get("media_ids") or []),
                "source": bp.get("source", ""),
                "note": bp.get("note", ""),
                "custom": False,
                "scope": "builtin",
                "batch_ids": [],
            })
            seen_ids.add(bp["id"])
    for fp in list_flat_bdr_presets(PRESETS_DIR):  # saved by a BD-R calibration; holostudio3d presets does not print them
        if fp["id"] in seen_ids or is_reserve_preset(fp["id"]):
            continue
        pmeta = meta.get(fp["id"], {})
        presets.append({
            "id": fp["id"],
            "name": fp["name"],
            "media_type": "bdr",
            "media_label": _preset_media_label(fp["id"], fp["name"], "bdr"),
            "track_pitch_um": fp["track_pitch_um"],
            "total_sectors": fp["total_sectors"],
            "custom": True,
            "scope": pmeta.get("scope", "shared"),
            "batch_ids": list(pmeta.get("batch_ids") or []),
        })
        seen_ids.add(fp["id"])
    for cp in media_kinds.builtin_cd_presets():  # upstream's CD presets: holostudio3d presets does not list them
        cid = str(cp["id"])
        if cid in seen_ids:
            continue
        presets.append({
            "id": cid,
            "name": str(cp.get("displayName") or cid),
            "media_type": "cd",
            "media_label": "CD-R",
            "track_pitch_um": media_kinds.CD_TRACK_PITCH_UM,
            "total_sectors": media_kinds.cd_entry_sectors(cp),
            **({"inner_radius_mm": g["r0"], "outer_radius_mm": g["r1"]} if (g := media_kinds.cd_entry_geometry(cp))["r0"] and g["r1"] > g["r0"] else {}),
            "usable": True,
            "custom": False,
            "scope": "builtin",
            "batch_ids": [],
        })
        seen_ids.add(cid)
    for lp in scan["listed"]:  # bluRayPresets / cdPresets entries, flat CD files and measured DVD exports: the engine ignores them
        if lp["id"] in seen_ids:
            continue
        stem = _preset_stem(lp["id"])
        pmeta = meta.get(stem, {})
        item = {
            **lp,
            "media_label": "CD-R" if lp["media_type"] == "cd" else _preset_media_label(lp["id"], lp["name"], lp["media_type"]),
            "custom": True,  # from a file in the preset folder: it can be renamed, shared and deleted (the whole file)
            "scope": pmeta.get("scope", "shared"),
            "batch_ids": list(pmeta.get("batch_ids") or []),
        }
        presets.append(item)
        seen_ids.add(lp["id"])
    problems = preset_files.merge_problems(preset_files.engine_problems(text), scan["problems"])
    problems += [{"file": f"{stem}.json", "id": None, "kind": "", "reason": "it is named like a built-in preset, so HoloBurn uses the built-in. Rename the file to use it."}
                 for stem in sorted(custom_files) if stem.lower() in builtin_ids]
    _show_with_calibrated_batches(presets)
    if work and not any(p["id"] == work for p in presets):
        work = ""
    return {"active_batch": active_batch, "calibrated_preset": work, "presets": presets, "problems": problems}


def _preset_media_label(pid: str, name: str, media_type: str) -> str:
    """Short media tag for the preset list: BD-RE, BD-R LTH, BD-R, DVD+RW, DVD-RW, DVD+R, DVD-R, or plain DVD when
    the preset doesn't say. It is only a label: it never limits which disc a preset is used on."""
    key = f"{pid} {name}".lower().replace("-plus-", "+")
    if media_type == "bdr":
        if re.search(r"bd-?re\b|bdre\b", key):
            return "BD-RE"
        if "lth" in key:
            return "BD-R LTH"
        return "BD-R"
    if "dvd+rw" in key or "dvd-plus-rw" in key:
        return "DVD+RW"
    if "dvd-rw" in key:
        return "DVD-RW"
    if "dvd+r" in key:
        return "DVD+R"
    if "dvd-r" in key:
        return "DVD-R"
    return "DVD"


@app.post("/api/presets/upload")
async def upload_preset(
    file: UploadFile = File(...),
    scope: str = Form("batch"),
) -> dict[str, Any]:
    if not (file.filename or "").lower().endswith(".json"):
        raise HTTPException(status_code=400, detail="Preset must be a .json file")
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail=f"{file.filename}: the file is not valid UTF-8 text, so no preset can be read from it.")
    # ".." in a preset id is refused by rename and delete, so it must not get into one
    stem = re.sub(r"\.{2,}", ".", slugify(Path(file.filename or "preset").stem, "file"))
    scan = preset_files.scan_text(text, stem, f"{stem}.json")
    usable = scan["usable"]
    if not any(usable.values()):
        why = "; ".join(f"{p['id'] + ': ' if p.get('id') else ''}{p['reason']}" for p in scan["problems"]) or "no presets found"
        raise HTTPException(status_code=400, detail=f"{file.filename}: no preset in this file can be used ({why}). The file was not saved.")
    _refuse_builtin_preset_name(stem, "file")
    meta = _load_preset_meta(to_change=True)  # before the file is saved: this can refuse
    saved = PRESETS_DIR / f"{stem}.json"
    PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if _preset_name_taken(stem):
            raise FileExistsError(str(saved))
        with saved.open("xb") as f:
            f.write(raw)
    except FileExistsError:
        raise HTTPException(status_code=409, detail=f"A preset file named {saved.name} already exists. "
                            "Rename the file you are uploading, or delete the existing preset first. Nothing was changed.")
    bid = _load_batch().get("id", DEFAULT_BATCH_ID)
    meta[saved.stem] = {
        "scope": "shared" if scope == "shared" else "batch",
        "batch_ids": [] if scope == "shared" else [bid],
    }
    _save_preset_meta(meta)
    kinds = {"dvd": "DVD", "bdr": "BD-R", "cd": "CD"}
    summary = ", ".join(f"{n} {kinds[k]}" for k, n in usable.items() if n)
    skipped = [{"file": p["file"], "id": p.get("id"), "reason": p["reason"]} for p in scan["problems"]]
    return {
        "ok": True,
        "path": str(saved),
        "usable": usable,
        "skipped": skipped,
        "summary": f"{summary} preset{'s' if sum(usable.values()) != 1 else ''} found in {saved.name}"
        + (f", {len(skipped)} skipped" if skipped else ""),
        "presets": (await list_presets())["presets"],
    }


def _show_with_calibrated_batches(presets: list[dict[str, Any]]) -> None:
    """A batch-only preset is also listed for every batch calibrated with it: that batch builds with it."""
    users: dict[str, list[str]] = {}
    for b in _load_batches_store()["batches"]:
        if b.get("calibrated") and b.get("calibrated_preset"):
            users.setdefault(_preset_stem(str(b["calibrated_preset"])), []).append(b["id"])
    for p in presets:
        if p["scope"] == "batch":
            p["batch_ids"] = list(dict.fromkeys([*p["batch_ids"], *users.get(_preset_stem(p["id"]), [])]))


def _custom_preset_path(preset_id: str) -> Path:
    """Path of a custom preset file; rejects ids that could escape PRESETS_DIR."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", preset_id or "") or ".." in preset_id:
        raise HTTPException(status_code=400, detail="Invalid preset id")
    return PRESETS_DIR / f"{preset_id}.json"


def _preset_stem(preset_id: str) -> str:
    """The preset file behind an id: `file:<stem>:<id>` (one entry of an uploaded file) is file <stem>."""
    return preset_id.split(":")[1] if preset_id.startswith("file:") and preset_id.count(":") >= 2 else preset_id


@app.post("/api/presets/assign")
async def assign_preset(
    preset_id: str = Form(...),
    action: str = Form("toggle_shared"),
    target_batch_id: Optional[str] = Form(default=None),
) -> dict[str, Any]:
    meta = _load_preset_meta(to_change=True)
    preset_id = _preset_stem(preset_id)
    src = _custom_preset_path(preset_id)
    if not src.exists():
        raise HTTPException(status_code=404, detail="Custom preset not found")
    if action == "make_shared":
        cur = meta.get(preset_id, {})
        cur["scope"] = "shared"
        meta[preset_id] = cur
    elif action == "make_batch":
        bid = target_batch_id or _load_batch().get("id", DEFAULT_BATCH_ID)
        meta[preset_id] = {"scope": "batch", "batch_ids": [bid]}
    elif action == "duplicate" and target_batch_id:
        slug_b = slugify(target_batch_id, "batch").lower().replace(".", "-")[:24]
        data, n = src.read_bytes(), 1
        while True:  # the first free id: an existing preset is never overwritten
            tail = f"-{slug_b}" + (f"-{n}" if n > 1 else "")
            new_id = preset_id[:60 - len(tail)] + tail
            if _preset_name_taken(new_id):
                n += 1
                continue
            try:
                with (PRESETS_DIR / f"{new_id}.json").open("xb") as f:
                    f.write(data)
                break
            except FileExistsError:
                n += 1
        meta[new_id] = {"scope": "batch", "batch_ids": [target_batch_id]}
    _save_preset_meta(meta)
    return {"ok": True, **(await list_presets())}


def _moved_preset(value: Any, old: str, new: str) -> str:
    value = str(value or "")
    if value == old:
        return new
    if value.startswith(f"file:{old}:"):  # one entry of a file that holds several
        return f"file:{new}:{value[len(old) + 6:]}" if new else ""
    return value


def _repoint_saved_presets(old: str, new: str) -> None:
    """Rename `old` to `new` in the saved outputs (meta.json, project.json) and projects, so they do not warn about a
    preset that is gone and can still be rebuilt. A file that cannot be read or written is left as it is."""
    paths = [p for name in ("meta.json", "project.json") for p in OUTPUTS_DIR.glob(f"*/{name}")]
    paths += list((DATA_DIR / "projects").glob("*/project.json"))
    for path in paths:
        doc = _read_json_dict(path)
        params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
        changed = False
        for part in (doc, params):
            value = part.get("preset")
            if isinstance(value, str) and _moved_preset(value, old, new) != value:
                part["preset"] = _moved_preset(value, old, new)
                changed = True
        if not changed:
            continue
        try:
            folder = path.parent.stat()
            _write_json_atomic(path, doc)
            os.utime(path.parent, ns=(folder.st_atime_ns, folder.st_mtime_ns))  # the lists sort by it
        except OSError as exc:
            logging.getLogger("holoburn").warning("%s still names preset %s: %s", path, old, exc)


def _repoint_preset(old: str, new: str) -> None:
    """Move what names the preset file `old` (batches, the default preset, the L/R pairs) to `new`, or clear it when
    `new` is "" (the file was deleted)."""
    def moved(value: Any) -> str:
        return _moved_preset(value, old, new)

    with _BATCHES_LOCK:
        store = _load_batches_store()
        named = [b for b in store["batches"] if moved(b.get("calibrated_preset")) != str(b.get("calibrated_preset") or "")]
        for b in named:
            b["calibrated_preset"] = moved(b.get("calibrated_preset"))
            if not b["calibrated_preset"]:
                b["calibrated"] = False
        if named:
            _save_batches_store(store)
    cur = _load_settings()
    default = str(cur.get("default_preset") or "")
    pairs = cur.get("lr_pairs") if isinstance(cur.get("lr_pairs"), dict) else {}
    kept = {moved(k): v for k, v in pairs.items() if moved(k)}
    if moved(default) != default or kept != pairs:
        cur["default_preset"] = moved(default) or DEFAULT_SETTINGS["default_preset"]
        cur["lr_pairs"] = kept
        _write_json_atomic(SETTINGS_FILE, cur)
        _auto_backup_data()


@app.post("/api/presets/rename")
async def rename_preset(preset_id: str = Form(...), new_name: str = Form(...)) -> dict[str, Any]:
    preset_id = _preset_stem(preset_id)
    src = _custom_preset_path(preset_id)
    if not src.exists():
        raise HTTPException(status_code=404, detail="Custom preset not found")
    new_slug = re.sub(r"\.{2,}", ".", slugify(new_name, preset_id)).lower()
    if not new_slug:
        raise HTTPException(status_code=400, detail="Invalid preset name")
    _refuse_builtin_preset_name(new_slug, preset_id)
    dst = PRESETS_DIR / f"{new_slug}.json"
    if dst != src and _preset_name_taken(new_slug):
        raise HTTPException(status_code=409, detail="A preset with that name already exists, or an export that is running will have it")
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            title, entries = new_name.strip()[:80], data.get("cdPresets")
            # A list shows `displayName` before `name`, so a file that has one (a measured CD preset) gets both.
            named = [e for e in (data, entries[0] if isinstance(entries, list) and len(entries) == 1 else None)
                     if isinstance(e, dict) and "displayName" in e]
            for entry in named:
                entry["displayName"] = title
            if "name" in data or isinstance(data.get("preset"), dict):  # flat file or measured DVD export
                data["name"] = title
                named.append(data)
            if named:
                _write_json_atomic(src, data)
    except ValueError:
        pass  # not JSON: only the file name changes
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"The preset could not be renamed ({exc.strerror or exc}). Nothing was changed.") from exc
    if dst != src:
        src.rename(dst)
        meta = _load_preset_meta()
        if preset_id in meta:
            meta[new_slug] = meta.pop(preset_id)
            _save_preset_meta(meta)
        if preset_id.lower() not in media_kinds.builtin_preset_ids():  # else those names mean the built-in
            _repoint_preset(preset_id, new_slug)
            await asyncio.to_thread(_repoint_saved_presets, preset_id, new_slug)
    return {"ok": True, **(await list_presets())}


@app.delete("/api/presets/{preset_id}")
async def delete_preset(preset_id: str) -> dict[str, Any]:
    preset_id = _preset_stem(preset_id)
    src = _custom_preset_path(preset_id)
    if not src.exists():
        raise HTTPException(status_code=404, detail="Custom preset not found")
    src.unlink(missing_ok=True)
    meta = _load_preset_meta()
    if preset_id in meta:
        meta.pop(preset_id, None)
        _save_preset_meta(meta)
    if preset_id.lower() not in media_kinds.builtin_preset_ids():
        _repoint_preset(preset_id, "")
    return {"ok": True, **(await list_presets())}


@app.get("/api/backup/download")
async def download_backup() -> Response:
    """Made for this download only: the kept snapshots in the backups folder stay as they are."""
    buf = io.BytesIO()
    try:
        await asyncio.to_thread(_write_backup_zip, buf)
    except Exception as exc:  # an older snapshot would look like today's backup
        raise HTTPException(status_code=500, detail=f"The backup could not be made ({exc}). Nothing was downloaded.") from exc
    name = f"holoburn-data-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def _restored_settings(saved: dict[str, Any]) -> dict[str, Any]:
    """The settings of a backup, each checked like a change on the Settings page. What the backup does not name gets its default."""
    saved = {k: v for k, v in saved.items() if v is not None}
    if saved.get("burn_engine") == "growisofs" and not saved.get("burn_engine_picked"):
        del saved["burn_engine"]  # see _load_settings
    pairs = saved.get("lr_pairs")
    out = _default_settings()
    out["lr_pairs"] = {str(k)[:120]: v for k, v in pairs.items() if v in GRATING_PAIRS} if isinstance(pairs, dict) else {}
    try:
        _merge_settings(out, saved)
        out.update(render_worker.clean_config(saved))
    except (ValueError, TypeError, OverflowError) as exc:
        raise backup_restore.BadBackup("settings.json in this backup is damaged.") from exc
    if saved.get("burn_dummy"):
        out["burn_dummy"] = True  # Simulation from 1.8.0: the owner still has to hear that it is gone
    if "max_iso_storage_gb" not in saved:  # a backup from 1.8.0: an upgraded install keeps having no limit
        out["max_iso_storage_gb"] = _load_settings()["max_iso_storage_gb"]
    return out


def _restored_batches(raw: bytes) -> dict[str, Any]:
    try:
        store = _parse_batches(raw)
        for h in (h for b in (store or {}).get("batches", []) for h in b["history"]):
            if not math.isfinite(float(h.get("ts") or 0)):
                raise ValueError("ts")
    except (*_DAMAGED_JSON, RecursionError, TypeError, OverflowError):
        store = None
    if store is None or len({b["id"] for b in store["batches"]}) != len(store["batches"]):
        raise backup_restore.BadBackup("batches.json in this backup is damaged or empty.")
    return store


class _HalfRestored(Exception):
    pass


def _apply_restore(files: dict[Path, Any]) -> Path:
    """Write every file (a JSON document, or bytes), or none: when one fails, the others go back to what they were.
    Returns the backup made first."""
    kept = _snapshot("holoburn-before-restore", 5)
    before = {p: p.read_bytes() if p.exists() else None for p in files}
    PRESETS_DIR.mkdir(parents=True, exist_ok=True)

    def put(path: Path, raw: bytes) -> None:
        part = path.with_name(f".{path.name}.part")
        try:
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if path == SETTINGS_FILE else 0o666), "wb") as f:
                f.write(raw)
            part.replace(path)
        finally:
            part.unlink(missing_ok=True)

    try:
        for path, doc in files.items():
            if isinstance(doc, bytes):
                put(path, doc)
            else:
                _write_json_atomic(path, doc)
    except Exception:
        stuck = []
        for path, raw in before.items():
            try:
                if raw is None:
                    path.unlink(missing_ok=True)
                elif not path.exists() or path.read_bytes() != raw:
                    put(path, raw)
            except OSError:
                stuck.append(path.name)
        if stuck:
            raise _HalfRestored(f"The restore failed, and these files could not be put back: {', '.join(stuck)}. "
                                f"The state before is in the backups folder as {kept.name}.")
        raise
    return kept


@app.post("/api/backup/restore")
async def restore_backup(file: UploadFile = File(...), dry_run: bool = Form(True)) -> dict[str, Any]:
    """Put the settings, batches and presets of a downloaded backup back. dry_run (the default) only says what would change.
    Settings and batches become those of the backup; a preset with the same name is replaced and the others stay."""
    try:
        backup = await asyncio.to_thread(backup_restore.read, file.file, media_kinds.builtin_preset_ids())
        settings = None if backup.settings is None else _restored_settings(backup.settings)
        store = None if backup.batches is None else _restored_batches(backup.batches)
    except backup_restore.BadBackup as exc:
        raise HTTPException(status_code=400, detail=f"{exc} Nothing was changed.") from exc
    # No await from here on: nothing else on the event loop writes these files in between.
    with _BATCHES_LOCK:
        now = _load_batches_store()
        have = {p.stem: p.read_bytes() for p in PRESETS_DIR.glob("*.json")} if PRESETS_DIR.exists() else {}
        presets = {stem: raw for stem, raw in backup.presets.items() if have.get(stem) != raw}
        old_settings = _load_settings()
        old_batches = {b["id"]: b for b in now["batches"]}
        new_batches = {b["id"]: b for b in store["batches"]} if store else old_batches
        out: dict[str, Any] = {
            "ok": True,
            "dry_run": dry_run,
            # names only: the values can be API tokens
            "settings": sorted(k for k in {*settings, *old_settings} if settings.get(k) != old_settings.get(k) and k != "burn_engine_picked") if settings else [],
            "batches": {
                "added": [i for i in new_batches if i not in old_batches],
                "changed": [i for i, b in new_batches.items() if i in old_batches and b != old_batches[i]],
                "removed": [i for i in old_batches if i not in new_batches],
            },
            "presets": {"added": sorted(s for s in presets if s not in have), "replaced": sorted(s for s in presets if s in have)},
            "skipped": backup.skipped,
        }
        if dry_run:
            return out
        if any(not j._over or j._unlogged for j in JOBS.values()):  # its records may still have to be written
            raise HTTPException(status_code=409, detail="A build, burn or calibration is running or still finishing. Wait until it ends, then restore. Nothing was changed.")
        files: dict[Path, Any] = {PRESETS_DIR / f"{stem}.json": raw for stem, raw in presets.items()}
        meta = _load_preset_meta(to_change=True)
        for stem in backup.presets:
            entry = backup.preset_meta.get(stem)
            if isinstance(entry, dict):
                ids = entry.get("batch_ids")
                meta[stem] = {**entry, "scope": "batch" if entry.get("scope") == "batch" else "shared",
                              "batch_ids": [str(i) for i in ids] if isinstance(ids, list) else []}
        if backup.presets:
            files[PRESET_META_FILE] = meta
        if store:
            files[BATCHES_FILE] = store
            files[BATCH_FILE] = next(b for b in store["batches"] if b["id"] == store["active_id"])
        if settings is not None:
            files[SETTINGS_FILE] = settings
        try:
            kept = _apply_restore(files)
        except _HalfRestored as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"The backup could not be restored ({exc.strerror or exc}). Nothing was changed.") from exc
    _auto_backup_data(force=True)  # a damaged batches.json is read from the newest of these
    return {**out, "kept": kept.name}


def _resolve_sample(name: str, allowed_exts: Optional[tuple[str, ...]] = None) -> Path:
    clean = Path(name).name
    if not clean or clean != name or clean in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid sample name")
    if allowed_exts and Path(clean).suffix.lower() not in allowed_exts:
        raise HTTPException(status_code=400, detail=f"Unsupported sample extension for '{clean}'")
    ensure_builtin_samples(BUILTIN_SAMPLES_DIR)
    for base in (BUILTIN_SAMPLES_DIR, SAMPLES_DIR):
        if base.exists():
            candidate = (base / clean).resolve()
            if candidate.parent == base.resolve() and candidate.is_file():
                return candidate
    raise HTTPException(status_code=404, detail=f"Sample '{clean}' not found")


def _parse_opt_float(val: Optional[str], default: Optional[float] = None) -> Optional[float]:
    if val is None or not str(val).strip():
        return default
    try:
        return float(str(val).strip())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid numeric value: {val}")


@app.get("/api/samples")
async def list_samples() -> dict[str, Any]:
    ensure_builtin_samples(BUILTIN_SAMPLES_DIR)
    models: set[str] = set()
    images: set[str] = set()
    videos: set[str] = set()
    for base in (BUILTIN_SAMPLES_DIR, SAMPLES_DIR):
        if base.exists():
            for p in base.glob("*"):
                if not p.is_file():
                    continue
                ext = p.suffix.lower()
                if ext in (".obj", ".stl", ".glb", ".gltf", ".ply", ".fbx"):
                    models.add(p.name)
                elif ext in SAMPLE_IMAGE_EXTS:
                    images.add(p.name)
                elif ext in SAMPLE_VIDEO_EXTS:
                    videos.add(p.name)
    curated_zoe = (
        ("zoe-bad-apple.gif", "Bad Apple!! Silhouette (24f)", 24),
        ("zoe-stopmotion-runner.gif", "Stop-Motion Runner (16f)", 16),
        ("zoe-spinning-star.gif", "Spinning Starburst (36f)", 36),
        ("zoe-wave-rings.gif", "Harmonic Wave Rings (36f)", 36),
    )
    curated_files = {f for f, _, _ in curated_zoe}
    zoetrope = [
        {"file": f, "name": label, "frames": fc, "url": f"/api/samples/file/{f}"}
        for f, label, fc in curated_zoe
        if (BUILTIN_SAMPLES_DIR / f).is_file()
    ]
    for v in sorted(videos):
        if v not in curated_files:
            zoetrope.append({"file": v, "name": v, "frames": 16, "url": f"/api/samples/file/{v}"})
    tilt_sets = [
        {
            "id": "geometric-4",
            "name": "Geometric Shapes (4 angles)",
            "images": ["tilt-geo-1.png", "tilt-geo-2.png", "tilt-geo-3.png", "tilt-geo-4.png"],
            "urls": [f"/api/samples/file/tilt-geo-{i}.png" for i in range(1, 5)],
        }
    ]
    depth_sets = [
        {
            "id": "depth-orb",
            "name": "Glowing Floating Orb",
            "image": "depth-orb-img.png",
            "depth": "depth-orb-map.png",
            "image_url": "/api/samples/file/depth-orb-img.png",
            "depth_url": "/api/samples/file/depth-orb-map.png",
        },
        {
            "id": "depth-pyramid",
            "name": "Stepped Temple Relief",
            "image": "depth-pyramid-img.png",
            "depth": "depth-pyramid-map.png",
            "image_url": "/api/samples/file/depth-pyramid-img.png",
            "depth_url": "/api/samples/file/depth-pyramid-map.png",
        },
        {
            "id": "depth-crystal",
            "name": "Faceted Crystal Emblem",
            "image": "depth-crystal-img.png",
            "depth": "depth-crystal-map.png",
            "image_url": "/api/samples/file/depth-crystal-img.png",
            "depth_url": "/api/samples/file/depth-crystal-map.png",
        },
    ]
    frame_sets = [
        {
            "id": "frames-cube",
            "name": "Wireframe Cube (5 views)",
            "files": [f"frames-cube-{i}.png" for i in range(1, 6)],
            "urls": [f"/api/samples/file/frames-cube-{i}.png" for i in range(1, 6)],
        },
        {
            "id": "frames-saturn",
            "name": "Tilted Saturn Ring (5 views)",
            "files": [f"frames-saturn-{i}.png" for i in range(1, 6)],
            "urls": [f"/api/samples/file/frames-saturn-{i}.png" for i in range(1, 6)],
        },
    ]
    sbs_samples = [
        {"file": "sbs-pyramid.png", "name": "3D Stepped Pyramid (Parallel SBS)", "url": "/api/samples/file/sbs-pyramid.png"},
        {"file": "sbs-tunnel.png", "name": "Concentric Depth Tunnel (Parallel SBS)", "url": "/api/samples/file/sbs-tunnel.png"},
    ]
    lr_sets = [
        {
            "id": "lr-cube",
            "name": "Wireframe Cube (Left + Right)",
            "left": "lr-cube-left.png",
            "right": "lr-cube-right.png",
            "left_url": "/api/samples/file/lr-cube-left.png",
            "right_url": "/api/samples/file/lr-cube-right.png",
        },
        {
            "id": "lr-rings",
            "name": "Floating Concentric Rings (Left + Right)",
            "left": "lr-rings-left.png",
            "right": "lr-rings-right.png",
            "left_url": "/api/samples/file/lr-rings-left.png",
            "right_url": "/api/samples/file/lr-rings-right.png",
        },
    ]
    art2d = [
        {"file": f, "name": label, "url": f"/api/samples/file/{f}"}
        for f, label in (
            ("art-mandala.png", "Diffraction Mandala"),
            ("art-spiral.png", "Optical Spiral"),
        )
        if (BUILTIN_SAMPLES_DIR / f).is_file()
    ]
    skip_prefixes = ("tilt-geo-", "depth-", "frames-", "sbs-", "lr-")
    for im in sorted(images):
        if not im.startswith(skip_prefixes) and im not in ("art-mandala.png", "art-spiral.png"):
            art2d.append({"file": im, "name": im, "url": f"/api/samples/file/{im}"})
    return {
        "models": sorted(models),
        "images": sorted(images),
        "videos": sorted(videos),
        "zoetrope": zoetrope,
        "tilt_sets": tilt_sets,
        "art2d": art2d,
        "depth_sets": depth_sets,
        "frame_sets": frame_sets,
        "sbs_samples": sbs_samples,
        "lr_sets": lr_sets,
    }


@app.get("/api/samples/file/{name}")
async def get_sample_file(name: str) -> FileResponse:
    import mimetypes

    path = _resolve_sample(name, SAMPLE_IMAGE_EXTS + SAMPLE_VIDEO_EXTS + (".obj", ".stl", ".glb", ".gltf", ".ply", ".fbx"))
    mime, _ = mimetypes.guess_type(path.name)
    return FileResponse(str(path), media_type=mime or "application/octet-stream")


# ───────────────────────── Calibration (disc-probe) ─────────────────────────


@app.get("/api/calibrate/status")
async def calibrate_status() -> dict[str, Any]:
    results_dir = CALIB_DIR / "results"
    geo_runs = []
    timing_runs = []
    if results_dir.exists():
        for p in sorted(results_dir.iterdir(), reverse=True):
            if not p.is_dir():
                continue
            if p.name.startswith("geo-"):
                summary = p / "summary.json"
                geo_runs.append(
                    {
                        "name": p.name,
                        "path": str(p),
                        "has_summary": summary.exists(),
                        "mtime": p.stat().st_mtime,
                        **_run_owner(p),
                    }
                )
            elif p.name.startswith("timing-"):
                timing_runs.append({"name": p.name, "mtime": p.stat().st_mtime, **_run_owner(p)})
    random_iso = CALIB_DIR / "random.iso"
    random_cd_iso = CALIB_DIR / CALIBRATION_RANDOM_ISOS[CALIBRATION_RANDOM_CD]
    random_bd_iso = CALIB_DIR / CALIBRATION_RANDOM_ISOS[CALIBRATION_RANDOM_BD]
    return {
        "random_bd_iso_exists": random_bd_iso.exists(),
        "random_bd_iso_size": random_bd_iso.stat().st_size if random_bd_iso.exists() else 0,
        "random_iso_exists": random_iso.exists(),
        "random_iso_size": random_iso.stat().st_size if random_iso.exists() else 0,
        "random_cd_iso_exists": random_cd_iso.exists(),
        "random_cd_iso_size": random_cd_iso.stat().st_size if random_cd_iso.exists() else 0,
        "timing_runs": timing_runs[:10],
        "geo_runs": geo_runs[:10],
        "bdr_last": _read_json_dict(CALIB_DIR / "bdr-last.json") or None,
    }


def _run_owner(run: Path) -> dict[str, Any]:
    """Which batch and disc type a measurement belongs to and how its job ended (all None for an unrecorded run)."""
    rec = _geo_run_record(run)
    return {key: rec.get(key) for key in ("batch_id", "media", "status")}


def _calib_media(media: Optional[str]) -> str:
    """The checked `media` form field of a calibration route: "", "dvd", "bdr" or "cd"."""
    kind = media.strip().lower() if isinstance(media, str) else ""  # (a direct call may leave it at the Form default)
    if kind and kind not in media_kinds.MEDIA_KINDS:
        raise HTTPException(status_code=400, detail=_media_kind_error())
    return kind


async def _cd_calibration_capacity_checked(sectors: Optional[int] = None) -> tuple[int, list[str]]:
    """(ATIP capacity in sectors, notes) a CD calibration uses. The one given wins. Else the CD in the drive: its ATIP is what
    the disc really holds, so a batch capacity that differs (a stale value, or another disc type) is corrected to it, with a
    note, and a note that says so when they differ by more than CD_CAPACITY_SLACK_SECTORS. With no CD in the drive, the CD
    batch's capacity. 400 when none is known: a CD image must never be larger than the blank."""
    if isinstance(sectors, int) and not isinstance(sectors, bool) and sectors > 0:
        return sectors, []
    notes: list[str] = []
    b = _load_batch()
    batch_cap = b.get("capacity_sectors") if _batch_media(b) == "cd" else None
    batch_cap = batch_cap if isinstance(batch_cap, int) and not isinstance(batch_cap, bool) and batch_cap > 0 else None
    drive_cap = await _disc_in_drive_capacity()
    if not drive_cap:
        if batch_cap:
            return batch_cap, notes
        raise HTTPException(
            status_code=400,
            detail="The capacity of the CD-R is not known yet. Insert a blank CD-R from the batch and press Refresh, then try again.",
        )
    drive_cap = int(drive_cap)
    with _BATCHES_LOCK:
        b = _load_batch()  # read again: the drive probe awaited
        if _batch_media(b) == "cd":
            old = b.get("capacity_sectors")
            old = old if isinstance(old, int) and not isinstance(old, bool) and old > 0 else None
            if old != drive_cap:
                if old:
                    big = abs(old - drive_cap) > cd_build.CD_CAPACITY_SLACK_SECTORS
                    note = (
                        f"The batch said its CD-R holds {old:,} sectors; the CD-R in the drive reads {drive_cap:,} (ATIP). Using {drive_cap:,}"
                        + (f" (the two differ by {abs(old - drive_cap):,} sectors: a 74 and an 80 minute disc, or a different blank?)." if big else ".")
                    )
                    notes.append(note)
                    logging.getLogger("holoburn").warning("CD capacity: %s", note)
                b["capacity_sectors"] = drive_cap
                _save_batch(b)
    return drive_cap, notes


async def _cd_calibration_capacity(sectors: Optional[int] = None) -> int:
    """The ATIP capacity (sectors) a CD calibration uses (see _cd_calibration_capacity_checked)."""
    return (await _cd_calibration_capacity_checked(sectors))[0]


def _job_with_notes(job: "Job", notes: list[str]) -> dict[str, Any]:
    """The job as the response body, its notes (what was corrected on the way) in the job log and in `notes`."""
    for note in notes:
        job.emit(f"[note] {note}")
    data = job.to_dict()
    if notes:
        data["notes"] = notes
    return data


@app.post("/api/calibrate/random")
async def calibrate_random(media: Optional[str] = Form(default=None)) -> dict[str, Any]:
    """Make the random-data measuring image. media "cd" makes a CD-sized one (random-cd.iso, the batch's ATIP capacity), a
    separate file so the DVD random.iso survives; "bdr" a Blu-ray one (random-bd.iso, BD_RANDOM_SECTORS). Any other kind (or
    none) makes random.iso, as before."""
    kind = _calib_media(media)
    if kind == "cd":
        capacity, notes = await _cd_calibration_capacity_checked()
        image = cd_build.cd_usable_sectors(capacity)  # the ATIP capacity less room to close the disc (359,600 on an 80 minute blank)
        out_iso = CALIB_DIR / CALIBRATION_RANDOM_ISOS[CALIBRATION_RANDOM_CD]
        _refuse_if_iso_burning(out_iso)
        cmd = ["python3", "-m", "discprobe", "random", "--media", "cd", "--sectors", str(image), "--output", str(_part_path(out_iso))]
        job = start_job(
            "calibrate-random", "Generate random CD calibration ISO", cmd, CALIB_DIR, uses_drive=False, publish=out_iso,
            meta={"media": "cd", "capacity_sectors": capacity, "image_sectors": image},
        )
        return _job_with_notes(job, notes)
    if kind == "bdr":
        out_iso = CALIB_DIR / CALIBRATION_RANDOM_ISOS[CALIBRATION_RANDOM_BD]
        _refuse_if_iso_burning(out_iso)
        cmd = ["python3", "-m", "discprobe", "random", "--media", "bd", "--sectors", str(BD_RANDOM_SECTORS), "--output", str(_part_path(out_iso))]
        job = start_job(
            "calibrate-random", "Generate random BD calibration ISO", cmd, CALIB_DIR, uses_drive=False, publish=out_iso,
            meta={"media": "bdr", "image_sectors": BD_RANDOM_SECTORS},
        )
        return job.to_dict()
    out_iso = CALIB_DIR / "random.iso"
    _refuse_if_iso_burning(out_iso)
    cmd = ["python3", "-m", "discprobe", "random", "--output", str(_part_path(out_iso))]
    job = start_job("calibrate-random", "Generate random calibration ISO", cmd, CALIB_DIR, uses_drive=False, publish=out_iso)
    return job.to_dict()


CD_READ_SPEED_MAX_X = 24  # 4,234 kB/s: the fastest read speed a CD measurement takes
CD_ONE_X_KBS_FLOAT = 176.4


def _cal_read_speed(speed: Optional[str], setting: str, kind: str) -> Optional[str]:
    """A measurement's read speed. Left out, a DVD takes the saved Settings value (a CD has its own default: the saved
    speeds are DVD ones). "default" is the page's empty field: no speed."""
    if isinstance(speed, str):
        return "" if speed == "default" else speed
    return str(_load_settings().get(setting) or "") if kind in ("", "dvd") else None


def _probe_speed_arg(speed: str) -> str:
    """disc-probe's --speed for a DVD/BD read: a bare number up to 52 is a multiple ("4" = 4x), like the burn speed;
    disc-probe would read it as kB/s (4 kB/s). Larger numbers are kB/s, "keep" and "4x" pass as they are."""
    text = speed.strip()
    try:
        if 0 < float(text) <= 52:
            return f"{text}x"
    except ValueError:
        pass
    return text


def _cd_read_speed(speed: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """(kB/s for disc-probe's --speed or None, a note) for a CD measurement's read speed. The read-speed settings are shared with
    DVD (e.g. 5540 kB/s = 4x DVD), which would make a CD read far too fast, so only a valid CD speed passes: "8x" (1-24x) or
    kB/s that is a whole multiple of 176.4, 1x to 24x (176-4,234); a bare number up to 52 is a multiple ("8" = 8x). Anything else is dropped (disc-probe then reads a CD at its own 8x = 1411 kB/s)."""
    text = (speed or "").strip().lower().replace(" ", "")
    if not text:
        return None, None
    try:
        if text.endswith("x"):
            x = float(text[:-1])
            kbs = int(round(x * CD_ONE_X_KBS_FLOAT))
            ok = 1 <= x <= CD_READ_SPEED_MAX_X
        else:
            value = float(text.removesuffix("kb/s").removesuffix("kbs"))
            if value <= 52:  # a bare small number is a multiple, like the burn speed ("8" = 8x)
                kbs, ok = int(round(value * CD_ONE_X_KBS_FLOAT)), 1 <= value <= CD_READ_SPEED_MAX_X
            else:
                kbs = int(value)
                x = value / CD_ONE_X_KBS_FLOAT
                # a real CD speed is a whole multiple of 176.4 kB/s: a DVD speed (2x = 2770) falls between two of them
                ok = 1 <= round(x) <= CD_READ_SPEED_MAX_X and abs(x - round(x)) <= 0.01 * round(x)
    except ValueError:
        ok, kbs = False, 0
    if ok:
        return str(kbs), None
    return None, (
        f'The read speed "{(speed or "").strip()}" is not a CD speed (it may be the DVD one): using the CD default, 8x (1411 kB/s). '
        f"A CD takes 1x to {CD_READ_SPEED_MAX_X}x, like 8x."
    )


@app.post("/api/calibrate/timing")
async def calibrate_timing(speed: Optional[str] = Form(default=None), media: Optional[str] = Form(default=None)) -> dict[str, Any]:
    """Time the drive on the burned measuring disc. media "cd" (or a CD in the drive when it is left out) adds `--media cd`."""
    _require_local_drive()
    kind = _calib_media(media)
    if not kind:
        _mid, d_media, _blank = await _disc_in_drive_media()
        kind = d_media
    speed = _cal_read_speed(speed, "cal_timing_speed", kind)
    cmd = ["python3", "-m", "discprobe", "timing", "--drive", DISC_DEVICE]
    notes: list[str] = []
    if kind == "cd":
        cmd += ["--media", "cd"]
        speed, note = _cd_read_speed(speed)
        notes += [note] if note else []
    if speed and speed.strip():
        cmd += ["--speed", _probe_speed_arg(speed)]
    title = "Measure drive CAV & timing jitter" + (" (CD)" if kind == "cd" else "")
    job = start_job("calibrate-timing", title, cmd, CALIB_DIR, uses_drive=True, meta={"media": kind or "dvd"})
    return _job_with_notes(job, notes)


@app.post("/api/calibrate/geo")
async def calibrate_geo(
    speed: Optional[str] = Form(default=None),
    media: Optional[str] = Form(default=None),
    ref_lba: Optional[int] = Form(default=None),
    ranges: Optional[str] = Form(default=None),
    max_targets: Optional[int] = Form(default=None),
) -> dict[str, Any]:
    """Measure the spiral of the disc in the drive. media is "dvd", "bdr" or "cd"; left out, it is the kind of disc in the drive.
    ref_lba, ranges ("a-b,c-d") and max_targets limit one run to one ring of the disc (DVD and CD): a drive that changes its
    speed between zones loses the reference there, so each zone is measured on its own and the rings are fitted together
    (POST /api/calibrate/stitch)."""
    _require_local_drive()
    extra = _geo_ring_args(ref_lba if isinstance(ref_lba, int) else None, ranges if isinstance(ranges, str) else None, max_targets if isinstance(max_targets, int) else None)  # direct calls pass Form defaults
    kind = _calib_media(media)
    mid = ""
    if kind != "dvd":
        d_mid, d_media, d_blank = await _disc_in_drive_media()
        kind = kind or d_media or "dvd"
        if kind == "cd":
            if d_blank and d_media == "cd":
                raise HTTPException(status_code=400, detail="The CD-R in the drive is blank, and a blank disc has nothing to time. Burn the CD calibration disc first, then measure it.")
            if d_media in ("dvd", "bdr"):
                raise HTTPException(status_code=400, detail=f"The disc in the drive is a {media_kinds.MEDIA_LABEL[d_media]}, not a CD. Pick its kind, or put the burned CD calibration disc in the drive.")
        if kind == "bdr":
            if d_media == "dvd":
                raise HTTPException(status_code=400, detail="The disc in the drive is a DVD, not a BD-R. Pick DVD-R, or put a BD-R in the drive.")
            b = _load_batch()  # a written BD-R may not give its MID: the spindle's, when this is not a DVD or CD batch
            mid = d_mid or (clean_media_id(b.get("media_id")) if b.get("media") in (None, "", "bdr") else "")
            if d_blank and not builtin_bd_preset_for_media_id(mid):  # a known stock has a preset to use while the disc is blank
                raise HTTPException(status_code=400, detail="The BD-R in the drive is blank, and a blank disc has nothing to time. Burn the calibration disc first, then measure it.")
    if kind == "bdr":
        if extra:
            raise HTTPException(status_code=400, detail="ref_lba, ranges and max_targets are for DVD and CD; a BD-R is measured in one run.")
        # The saved read speeds are DVD values, so a BD-R does not take them.
        return _start_bdr_calibration("" if speed == "default" else speed, mid, blank=bool(d_blank)).to_dict()
    speed = _cal_read_speed(speed, "cal_geo_speed", kind)
    cmd = ["python3", "-m", "discprobe", "geo", "--drive", DISC_DEVICE] + (["--media", "cd"] if kind == "cd" else []) + extra
    notes: list[str] = []
    if kind == "cd":
        speed, note = _cd_read_speed(speed)
        notes += [note] if note else []
    if speed and speed.strip():
        cmd += ["--speed", _probe_speed_arg(speed)]
    if kind == "cd" and not extra:
        timing = _latest_cd_timing()
        rings, why = cd_rings.decide(str(_load_settings().get("cd_geo_mode") or "auto"), cd_rings.spin_check(timing or {}) if timing else None)
        if rings:
            return _job_with_notes(_start_cd_ring_geo(cmd, ((timing or {}).get("setup") or {}).get("last_lba")), notes + [why])
        notes.append(why)
    title = "Measure CD spiral geometry" if kind == "cd" else "Measure disc spiral geometry (~5 min)"
    job = start_job("calibrate-geo", title, cmd, CALIB_DIR, uses_drive=True, meta={"media": "cd" if kind == "cd" else "dvd"})
    return _job_with_notes(job, notes)


def _latest_cd_timing() -> Optional[dict[str, Any]]:
    """The newest CD timing summary (disc-probe timing --media cd), or None."""
    for d in sorted((CALIB_DIR / "results").glob("timing-*"), key=lambda p: p.name, reverse=True):
        try:
            data = json.loads((d / "summary.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and (data.get("setup") or {}).get("family") == "cd":  # a DVD timing has set_cd_speed too
            return data
    return None


def _start_cd_ring_geo(base_cmd: list[str], last_lba: Any) -> Job:
    """One job that measures a CD as cd_rings.RINGS (for a drive that ignores the CD speed); the export fits the rings."""
    plan = cd_rings.ring_plan(last_lba if isinstance(last_lba, int) else None)
    meta: dict[str, Any] = {"media": "cd", "cd_rings": True, "ring_cmd": list(base_cmd)}  # each ring adds --ranges/--ref-lba

    def task(emit: Any, cancelled: Any) -> None:
        backend = _drive()
        base_runner = bdr_calibration.subprocess_runner(backend.env(), CALIB_DIR)

        def runner(cmd: list[str], emit_line: Any, is_cancelled: Any) -> int:
            return base_runner(drive_backend.guarded_job_command(backend, "calibrate-geo", cmd), emit_line, is_cancelled)

        stopped: list[str] = []
        made = cd_rings.run_rings(base_cmd, plan, CALIB_DIR / "results", runner, emit, cancelled, stopped)
        meta["geo_runs"] = made
        try:  # written also when no ring came out, so the export does not take older rings for this disc
            (CALIB_DIR / "cd-rings-last.json").write_text(
                json.dumps({"runs": made, "finished_at": time.time(), "batch_id": meta.get("batch_id")}), encoding="utf-8")
        except OSError:
            pass
        if cancelled():
            return
        if not made:
            raise RuntimeError(" ".join(["No CD ring could be measured."] + stopped))
        emit(f"[done] {len(made)} ring(s) measured: {', '.join(made)}. Export fits them as one spiral.")

    mins = len(plan) * 5
    return start_job("calibrate-geo", f"Measure CD spiral geometry in {len(plan)} rings (about {mins} min)", [], CALIB_DIR,
                     uses_drive=True, meta=meta, py_task=task)


def _geo_ring_args(ref_lba: Optional[int], ranges: Optional[str], max_targets: Optional[int]) -> list[str]:
    """disc-probe geo options that limit a run to one ring: --ref-lba, --ranges a-b[,c-d], --max-targets. 400 on bad values."""
    out: list[str] = []
    spans: list[tuple[int, int]] = []
    text = (ranges or "").replace(" ", "")
    if text:
        for part in text.split(","):
            m = re.fullmatch(r"(\d{1,8})-(\d{1,8})", part)
            if not m or int(m.group(1)) >= int(m.group(2)):
                raise HTTPException(status_code=400, detail='ranges are LBA spans like "20000-140000" or "20000-60000,80000-140000".')
            spans.append((int(m.group(1)), int(m.group(2))))
        out += ["--ranges", ",".join(f"{a}-{b}" for a, b in spans)]
    if ref_lba is not None:
        if isinstance(ref_lba, bool) or not isinstance(ref_lba, int) or ref_lba < 0:
            raise HTTPException(status_code=400, detail="ref_lba is a sector number (0 or more).")
        if spans and not any(a <= ref_lba < b for a, b in spans):
            raise HTTPException(status_code=400, detail="ref_lba must lie inside one of the ranges.")
        out += ["--ref-lba", str(ref_lba)]
    if max_targets is not None:
        if isinstance(max_targets, bool) or not isinstance(max_targets, int) or not 4 <= max_targets <= 60:
            raise HTTPException(status_code=400, detail="max_targets is 4 to 60.")
        out += ["--max-targets", str(max_targets)]
    return out


def _bdr_speed(speed: Optional[str]) -> Optional[int]:
    """The read speed in kB/s from "1x", "2x", "4495" or "": None = the default."""
    text = (speed or "").strip().lower()
    if not text:
        return None
    try:
        if text.endswith("x"):
            return int(round(float(text[:-1]) * bdr_calibration.SPEED_1X))
        value = int(float(text))
    except ValueError:
        raise HTTPException(status_code=400, detail='The read speed is like "1x", "2x" or 4495 (kB/s).')
    if value <= 0:
        raise HTTPException(status_code=400, detail="The read speed must be above zero.")
    return value * bdr_calibration.SPEED_1X if value <= 16 else value


def _save_bdr_last(result: dict[str, Any]) -> None:
    try:
        CALIB_DIR.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(CALIB_DIR / "bdr-last.json", dict(result, finished_at=time.time()))
    except OSError:
        pass


def _drive_vendor() -> str:
    try:
        return Path(f"/sys/block/{Path(DISC_DEVICE).name}/device/vendor").read_text(encoding="utf-8").strip().upper()
    except OSError:
        return ""


def _pioneer_performance_mode(emit: Any) -> None:
    """Pioneer BD writers ship in QuietMode, which caps the spin; Performance mode reads the outer part of a BD at a
    constant 2500 rpm, where the angles can be measured. The setting is kept by the drive."""
    tool = shutil.which("cdvdcontrol")
    if not tool or _drive().name == "mock" or "PIONEER" not in _drive_vendor():
        return
    try:
        out = subprocess.run([tool, "-d", DISC_DEVICE, "--pio-quiet", "perf"], capture_output=True, text=True, timeout=60)
        emit("Pioneer drive: QuietMode set to Performance" if out.returncode == 0 else f"Pioneer drive: could not leave QuietMode (exit {out.returncode})")
    except (OSError, subprocess.TimeoutExpired) as e:
        emit(f"Pioneer drive: could not leave QuietMode ({e})")


def _measured_bd_preset_kept(known: str, batch_id: str = "") -> str:
    """The job's (or active) batch's own measured BD preset, which a failed re-measure keeps (never the stock's generic one)."""
    b = (_batch_by_id(batch_id) if batch_id else _load_batch()) or {}
    measured = str(b.get("calibrated_preset") or "") if b.get("calibrated") else ""
    if not measured or measured == known or _is_bd_timing_preset(measured) or not (PRESETS_DIR / f"{measured}.json").is_file():
        return ""
    return measured


def _start_bdr_calibration(speed: Optional[str], mid: str, blank: bool = False) -> Job:
    """A BD-R calibration job: measure (the outer part at constant spin first, then zone timing), check the result,
    save the measured preset. A stock with a burn-verified preset uses it when the disc cannot be measured."""
    kbps = _bdr_speed(speed)
    meta: dict[str, Any] = {"media": "bdr", "media_id": mid}
    known = builtin_bd_preset_for_media_id(mid)
    if known and blank:
        # A blank disc has nothing to read; this stock has a burn-verified calibration (holodisc, DiscImageStudio).
        def known_task(emit: Any, cancelled: Any) -> None:
            kept = _measured_bd_preset_kept(known, str(meta.get("batch_id") or ""))
            if kept:
                emit(f"[kept] The disc is blank, so there is nothing to measure. The batch keeps its measured preset, {kept}.")
                return
            preset = BUILTIN_BDR_PRESET_MAP[known]
            emit(f"Media ID {mid}: this stock has a burn-verified preset, {preset['name']} ({preset['source']}).")
            if preset.get("note"):
                emit(f"[note] {preset['note']}")
            emit("The disc is blank, so this preset is used. Burn the calibration disc and measure it to make one from this drive.")
            meta["preset_file"] = known
            meta["known_stock"] = True

        return start_job("calibrate-geo", "BD preset for this stock", [], CALIB_DIR, uses_drive=False, meta=meta, py_task=known_task)

    def task(emit: Any, cancelled: Any) -> None:
        # The drive seam: the backend reads the capacity and builds each disc-probe command (the mock drive's
        # fake disc-probe in mock mode; guarded_job_command refuses a real one there).
        backend = _drive()
        read_capacity = getattr(backend, "capacity_sectors", None)
        capacity = read_capacity() if read_capacity is not None else bdr_calibration.read_capacity_sectors(DISC_DEVICE)
        base_runner = bdr_calibration.subprocess_runner(backend.env(), CALIB_DIR)

        def runner(cmd: list[str], emit_line: Any, is_cancelled: Any) -> int:
            return base_runner(drive_backend.guarded_job_command(backend, "calibrate-geo", cmd), emit_line, is_cancelled)

        _pioneer_performance_mode(emit)
        result = bdr_calibration.calibrate(
            device=DISC_DEVICE,
            results_dir=CALIB_DIR / "results",
            presets_dir=PRESETS_DIR,
            runner=runner,
            emit=emit,
            cancelled=cancelled,
            speed=kbps,
            capacity=capacity,
            mid=mid,
            batch=str(meta.get("batch_id") or ""),
            own_preset=_measured_bd_preset_kept("", str(meta.get("batch_id") or "")),
        )
        meta["result"] = result
        if cancelled():
            return
        _save_bdr_last(result)
        if result["ok"]:
            meta["preset_file"] = result["preset_file"]
            return
        kept = _measured_bd_preset_kept(known, str(meta.get("batch_id") or ""))
        if result.get("code") == "not-ready" or kept:
            if kept:
                emit(f"[kept] the batch keeps its measured preset, {kept}.")
            emit(f"[failed] {result['message']}")
            raise RuntimeError(result["message"])
        if known:
            preset = BUILTIN_BDR_PRESET_MAP[known]
            emit(f"[fallback] {result['message']} This stock ({mid}) has a burn-verified preset, so it is used: {preset['name']} ({preset['source']}).")
            meta["preset_file"] = known
            meta["known_stock"] = True
            return
        emit(f"[failed] {result['message']}")
        raise RuntimeError(result["message"])

    return start_job("calibrate-geo", "Measure BD-R disc geometry (about 10 min)", [], CALIB_DIR, uses_drive=True, meta=meta, py_task=task)


def _refuse_builtin_preset_name(preset_name: str, fallback: str) -> None:
    """400 for a preset name whose file would share an id with a built-in preset (a file never replaces a built-in)."""
    slug = slugify(preset_name, fallback)
    if slug.lower() in media_kinds.builtin_preset_ids():
        raise HTTPException(status_code=400, detail=f"'{preset_name}' is the name of a built-in preset. Pick another name.")


def _preset_name_taken(stem: str) -> bool:
    """True when a preset file, or an export that has not written its file yet, has this name."""
    path = PRESETS_DIR / f"{stem}.json"
    return path.exists() or any(j._publish == path for j in JOBS.values() if j.status in ("running", "queued"))


def _free_preset_slug(slug: str) -> str:
    """`slug`, or `slug-2`, ... when a preset file (or an export still running) has that name: a measurement never
    replaces another one, which a batch may still be using."""
    free, n = slug, 1
    while _preset_name_taken(free):
        n += 1
        free = f"{slug}-{n}"
    return free


def _taken_note(wanted: str, slug: str) -> list[str]:
    return [] if slug == wanted else [f"A preset named {wanted} already exists, so this one is saved as {slug}."]


def _preset_shown_name(preset_name: str, wanted: str, slug: str, batch_id: str) -> str:
    """The name in the preset lists of a measured DVD or CD preset. It says which batch (spindle) was measured, and the
    number of the file when the name was taken, so two entries never read the same."""
    tag = ", ".join(x for x in (batch_id, slug[len(wanted) + 1:]) if x)
    return f"{(preset_name.strip() or wanted)[:max(0, 77 - len(tag))]} ({tag})"


@app.post("/api/calibrate/export")
async def calibrate_export(
    preset_name: Optional[str] = Form(default=None),
    sectors: Optional[int] = Form(default=None),
    quadratic: Optional[bool] = Form(default=None),
    media: Optional[str] = Form(default=None),
    geo_runs: Optional[str] = Form(default=None),  # geo result folders to fit as one spiral (CD default: every usable CD ring of the last 7 days; DVD default: none, the latest run)
) -> dict[str, Any]:
    kind = _calib_media(media)
    in_drive: Optional[tuple[str, str, bool]] = None
    if kind in ("", "cd"):
        in_drive = await _disc_in_drive_media()  # the disc being calibrated: its kind and its spindle's media ID
        if in_drive[1] in ("cd", "bdr") and not kind:
            kind = in_drive[1]
        elif not kind and _batch_media(_load_batch()) == "cd":
            kind = "cd"  # no CD in the drive now, but the active batch is a CD batch
        elif not kind and not in_drive[1] and _batch_media(_load_batch()) == "bdr":
            kind = "bdr"
    if kind == "bdr":
        raise HTTPException(status_code=400, detail="A BD-R preset is not exported: it is saved by measuring the BD-R.")
    # Left out, both follow Settings, but never with a value this export would refuse.
    if not isinstance(preset_name, str):
        preset_name = str(_load_settings().get("cal_preset_name") or "")
        if slugify(preset_name, "calibrated").lower() in media_kinds.builtin_preset_ids():
            preset_name = ""
    if not isinstance(quadratic, bool):
        stitched = isinstance(geo_runs, str) and bool(geo_runs.strip())
        quadratic = bool(_load_settings().get("cal_quadratic")) and kind != "cd" and not stitched
    _refuse_builtin_preset_name(preset_name, "calibrated-cdr" if kind == "cd" else "calibrated-dvdr")
    if kind == "cd":
        assert in_drive is not None
        return await _calibrate_export_cd(preset_name, sectors if isinstance(sectors, int) else None, quadratic is True, in_drive[0], in_drive[1], geo_runs if isinstance(geo_runs, str) else None)
    wanted = slugify(preset_name, "calibrated-dvdr")
    corr_json = CALIB_DIR / f"{_free_preset_slug(wanted)}-correction.json"

    if quadratic and isinstance(geo_runs, str) and geo_runs.strip():
        raise HTTPException(status_code=400, detail="The quadratic correction fits one whole-disc run. Leave it off for stitched rings.")
    if quadratic and not _geo_run_names():
        raise HTTPException(status_code=400, detail="No geometry measurement found yet. Run geo first.")
    try:
        geo_path, geo_notes, geo_force = await asyncio.to_thread(_dvd_geo_for_export, geo_runs if isinstance(geo_runs, str) else None)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=500, detail="Reading the geometry results took too long. Try the export again.")
    if quadratic:
        corr_json.unlink(missing_ok=True)  # a file from an earlier export is another measurement's correction
        polyfit = DISC_PROBE_DIR / "tools" / "geo_polyfit.py"
        if not polyfit.exists():
            geo_notes = geo_notes + ["The quadratic correction tool is not installed, so the preset has no correction."]
        else:
            if geo_path == "latest":
                raise HTTPException(status_code=400, detail="No geometry measurement to fit a correction to. Run geo first.")
            polyfit_run = functools.partial(
                subprocess.run,
                _drive().job_command("calibrate-polyfit", [
                    "python3",
                    str(polyfit),
                    str(Path(geo_path).parent),  # the run the preset is made from
                    "--write-correction",
                    str(corr_json),
                    "--order",
                    "quadratic",
                ]),
                cwd=str(CALIB_DIR),
                env=_drive().env(),
                check=False,
                timeout=300,
            )
            try:  # disc-probe takes a while: never on the event loop
                res = await asyncio.to_thread(polyfit_run)
            except subprocess.TimeoutExpired:
                raise HTTPException(status_code=500, detail="The quadratic fit did not finish within 5 minutes. Try again, or export without it.")
            if res.returncode != 0 or not corr_json.is_file():
                raise HTTPException(status_code=500, detail="The quadratic fit failed. Export without the correction, or measure the disc again.")
    in_drive = in_drive or await _disc_in_drive_media()  # the disc being calibrated: its spindle's media ID
    slug = _free_preset_slug(wanted)  # after the last await, so two exports cannot take one name
    out_json = PRESETS_DIR / f"{slug}.json"
    geo_notes = geo_notes + _taken_note(wanted, slug)
    cmd = [
        "python3",
        "-m",
        "discprobe",
        "disexport",
        "--geo",
        geo_path,
        "--output",
        str(_part_path(out_json)),  # written aside and renamed when the job is done (_settle_output); a failed run leaves nothing
    ]
    if sectors and sectors > 0:
        cmd += ["--sectors", str(sectors)]
    if quadratic and corr_json.exists():
        cmd += ["--correction", str(corr_json)]
    if geo_force:
        cmd.append("--force")  # a stitched fit within DVD_STITCH_MAX_SIGMA_DEG (see _dvd_geo_for_export)

    d_mid, d_media, _blank = in_drive
    job = start_job(
        "calibrate-export",
        f"Export calibrated preset '{slug}'",
        cmd,
        CALIB_DIR,
        uses_drive=False,
        meta={"preset_file": str(out_json), "media_id": d_mid, "media": d_media,
              "preset_name": _preset_shown_name(preset_name, wanted, slug, _load_batch()["id"])},
        publish=out_json,
    )
    return _job_with_notes(job, geo_notes)


CD_RING_OK_STATUS = ("target_reached", "candidates_exhausted", "correction_unvalidated", "partial_readable", "coverage_incomplete",
                     "interrupted")  # not unwrap_ambiguous (whole turns unsure); interrupted: a stopped run, its rungs so far
CD_RING_MAX_AGE_S = 7 * 86400
CD_STITCH_MAX_SIGMA_DEG = 15.0  # a stitched CD fit up to this angle sigma is exported (2D pictures only)


DVD_STITCH_MAX_SIGMA_DEG = 15.0

GEO_RUN_RECORD = "holoburn.json"  # in a geo result folder: the batch and job that measured it


def _geo_run_names(prefix: str = "geo") -> set[str]:
    return {d.name for d in (CALIB_DIR / "results").glob(f"{prefix}-*") if d.is_dir()}


def _run_prefix(job: "Job") -> str:
    return "timing" if job.kind == "calibrate-timing" else "geo"


def _geo_run_record(run: Path) -> dict[str, Any]:
    try:
        doc = json.loads((run / GEO_RUN_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _record_geo_runs(job: "Job", before: set[str]) -> None:
    for name in _geo_run_names(_run_prefix(job)) - before:
        try:
            _write_json_atomic(CALIB_DIR / "results" / name / GEO_RUN_RECORD,
                               {"batch_id": job.meta.get("batch_id"), "status": job.status, "media": job.meta.get("media")})
        except OSError as exc:
            job.emit(f"[warning] could not note which batch measured {name}: {exc}")


def _rename_geo_run_batch(old_id: str, new_id: str) -> None:
    for path in [*(CALIB_DIR / "results").glob(f"*/{GEO_RUN_RECORD}"), CALIB_DIR / "cd-rings-last.json"]:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("batch_id") == old_id:
                _write_json_atomic(path, {**doc, "batch_id": new_id})
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            logging.getLogger("holoburn").warning("could not move %s to batch %s: %s", path, new_id, exc)


def _geo_fit(run: Path) -> Optional[dict[str, Any]]:
    try:
        fit = json.loads(cd_stitch.ring_file(run).read_text(encoding="utf-8")).get("fit")
    except (OSError, ValueError, AttributeError):
        return None
    return fit if isinstance(fit, dict) else None


def _geo_run_problem(run: Path, batch_id: str, whole: bool = False) -> str:
    """Why `run` must not make a preset for batch `batch_id` ("" when it may). `whole` is a run disc-probe picked
    itself: its job must not have failed. Other runs need a fit (a stopped ring's rungs count)."""
    rec = _geo_run_record(run)
    owner = str(rec.get("batch_id") or "")
    if owner and owner != batch_id:
        return f"The measurement {run.name} belongs to batch {owner}, not to the active batch {batch_id}. Measure this batch's disc first."
    if (rec.get("status") in ("failed", "cancelled")) if whole else _geo_fit(run) is None:
        return f"The measurement {run.name} failed. Measure the disc again."
    return ""


def _geo_runs_note(runs: list[Path]) -> str:
    unknown = [r.name for r in runs if not _geo_run_record(r).get("batch_id")]
    note = f"Uses the measurement {', '.join(r.name for r in runs)}."
    return note + (f" HoloBurn does not know which batch measured {', '.join(unknown)}." if unknown else "")

# The read path's along-track constant (disc-probe's "photo L"), per drive model and media: how far along the track each
# sector really sits from where the drive's read timing puts it. Timing cannot see it (it looks like a 0.3-0.5 um change
# of the start radius), so a preset without it turns a 2D picture by L/r: the inside further than the outside, and the
# art comes out sheared ("stretched") around the disc. It belongs to the drive, not the disc, so it is measured once per
# drive model and applied to every calibration on that model with no step for the user. BDR-UD03: measured 2026-12-20
# by fitting that twist to videos of two burned discs, SPARK-5 CD-R (dragons, about 50 mm) and CIPHER-7 DVD+RW
# (Cinnamoroll & Pokemon, about 14 mm). Both are about 3 sectors (a CD sector is 16.0 mm of track, a DVD sector
# 5.16 mm). disc-probe's sign is theta(n - d): a sector that sits further along than its timing says is a negative L.
# CD: disexport --along-track-frames. DVD: a manual L in the run folder (`discprobe photo --manual-l`), which disexport
# applies; both are recorded in the preset.
ALONG_TRACK_MM: dict[str, dict[str, float]] = {"BDR-UD03": {"cd": -50.0, "dvd": -14.0}}
CD_FRAME_MM = 588 * 277.66e-6  # one CD channel frame along the track (disc-probe pcal.CD_FRAME_MM)


def _along_track_mm(media: str) -> tuple[Optional[float], list[str]]:
    """(L in mm or None, notes) for the drive's model and `media` ("cd" or "dvd")."""
    model = _tray_store().key_for(_drive_device())
    for key, per in ALONG_TRACK_MM.items():
        if key in model and media in per:
            l_mm = per[media]
            return l_mm, [f"Along-track constant {l_mm:+g} mm applied ({key}, {media.upper()}), so the picture is not turned "
                          f"further on the inside than on the outside."]
    return None, [f"No along-track constant is known for this drive ({model}) on {media.upper()} yet, so a 2D picture "
                  f"may turn slightly further on the inside than on the outside."]


def _cd_along_track_args() -> tuple[list[str], list[str]]:
    """(disexport arguments, notes) that give a CD preset the drive's along-track constant."""
    l_mm, notes = _along_track_mm("cd")
    return (["--along-track-frames", f"{l_mm / CD_FRAME_MM:.1f}"] if l_mm is not None else []), notes


def _apply_along_track(run_dir: Path, media: str) -> list[str]:
    """Save the drive's along-track L as the manual L of a geo run folder (before disexport reads it). Notes."""
    l_mm, notes = _along_track_mm(media)
    if l_mm is None:
        return notes
    cmd = ["python3", "-m", "discprobe", "photo", "--run", str(run_dir), "--media", media, "--manual-l", f"{l_mm:g}"]
    res = subprocess.run(_drive().job_command("calibrate-along-track", cmd), cwd=str(CALIB_DIR), env=_drive().env(),
                         capture_output=True, text=True, timeout=120, check=False)
    if res.returncode != 0:
        tail = (res.stderr or res.stdout or "").strip().splitlines()[-1:] or ["no output"]
        raise HTTPException(status_code=500, detail=f"Could not set the along-track constant on {run_dir.name}: {tail[0]}")
    return notes


_RESOLVE_LATEST_DVD = ("from discprobe import guide\nfrom discprobe.coverage import DVD_PRESET_MM\n"
                       "print(guide.resolve_geo('latest', None, radius_range=DVD_PRESET_MM))")


def _latest_dvd_geo() -> Optional[Path]:
    """The summary.json disexport's `--geo latest` would use for a DVD preset (disc-probe's own rule), or None."""
    res = subprocess.run(_drive().job_command("calibrate-resolve", ["python3", "-c", _RESOLVE_LATEST_DVD]),
                         cwd=str(CALIB_DIR), env=_drive().env(), capture_output=True, text=True, timeout=60, check=False)
    lines = (res.stdout or "").strip().splitlines()
    if res.returncode != 0 or not lines:
        return None  # disexport says what is missing
    path = Path(lines[-1].strip())
    path = path if path.is_absolute() else CALIB_DIR / path
    return path if path.is_file() else None


def _dvd_geo_for_export(names: Optional[str]) -> tuple[str, list[str], bool]:
    """(--geo for disexport, notes, force) of a DVD preset. Without names: the latest whole-disc run ("latest").
    With comma-separated geo result folders: those rings fitted as one spiral (cd_stitch, media dvd), for a disc whose
    drive loses the phase on long seeks (a DVD+RW in the BDR-UD03: past about 80,000 sectors from the reference the
    seek time varies by more than a turn). Each ring keeps its own phase constant, so like a stitched CD the fit is
    good for 2D pictures, not holograms; up to DVD_STITCH_MAX_SIGMA_DEG it is written with --force."""
    if not (names and names.strip()):
        batch_id = _load_batch()["id"]
        latest = _latest_dvd_geo()
        if latest is None:  # disc-probe picks the run (or says what is missing): check the newest DVD measurement
            ran = [d for d in (CALIB_DIR / "results").glob("geo-*") if _geo_run_record(d).get("media") == "dvd"]
            problem = _geo_run_problem(max(ran, key=lambda p: p.stat().st_mtime), batch_id, whole=True) if ran else ""
            if problem:
                raise HTTPException(status_code=400, detail=problem)
            return "latest", [], False
        problem = _geo_run_problem(latest.parent, batch_id, whole=True)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        return str(latest), _apply_along_track(latest.parent, "dvd") + [_geo_runs_note([latest.parent])], False
    rings = _cd_geo_rings(names)
    out_dir = CALIB_DIR / "results" / time.strftime("stitch-dvd-%Y%m%d-%H%M%S")
    try:
        fit = cd_stitch.stitch(rings, out_dir, media="dvd")
    except cd_stitch.StitchError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    lo, hi = fit["measured_span_mm"]
    sigma = float(fit["angle_sigma_deg"])
    notes = [f"Fitted {len(rings)} DVD geo ring(s) as one spiral: measured {lo:.1f}-{hi:.1f} mm, angle uncertainty across the disc about {sigma:.1f} deg."]
    notes += [_geo_runs_note(rings)] + _apply_along_track(out_dir, "dvd")
    force = sigma <= DVD_STITCH_MAX_SIGMA_DEG
    if force:
        notes.append(f"Experimental: a stitched DVD preset is for 2D pictures (lines may twist by about {sigma:.0f} deg between the inside and the outside), not holograms.")
    return str(out_dir / "summary.json"), notes, force


def _cd_geo_rings(names: Optional[str]) -> list[Path]:
    """The CD geo runs to fit together. names: comma-separated result folder names. Left out: the rings of the last ring
    job, else every usable CD ring of the last 7 days (media cd, a data disc, its ladder finished), newest first, else
    this batch's newest older one. A run of another batch or a failed one is never used."""
    results = CALIB_DIR / "results"
    batch_id = _load_batch()["id"]
    if names and names.strip():
        out = []
        for name in [x.strip() for x in names.split(",") if x.strip()]:
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name) or not (results / name).is_dir():
                raise HTTPException(status_code=400, detail=f"No geo result named {name!r}.")
            problem = _geo_run_problem(results / name, batch_id)
            if problem:
                raise HTTPException(status_code=400, detail=problem)
            out.append(results / name)
        return out
    try:
        last = json.loads((CALIB_DIR / "cd-rings-last.json").read_text(encoding="utf-8"))
        last = last if last.get("batch_id") in (None, "", batch_id) else {}  # another batch's ring job says nothing here
        last_set, finished = set(last.get("runs") or []), last.get("finished_at")
    except (OSError, ValueError, AttributeError):
        last_set, finished = set(), None
    now = time.time()

    def recent(d: Path) -> bool:
        return now - d.stat().st_mtime < CD_RING_MAX_AGE_S

    usable = []  # of this batch at any age, or of an unknown batch and recent
    for d in results.glob("geo-*"):
        fit = _geo_fit(d) or {}
        if (fit.get("media") == "cd" and fit.get("track") != "audio" and fit.get("completion_status") in CD_RING_OK_STATUS
                and (d / "targets.csv").is_file() and not _geo_run_problem(d, batch_id)
                and (_geo_run_record(d).get("batch_id") == batch_id or recent(d))):
            usable.append(d)
    usable.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    if isinstance(finished, (int, float)) and not any(d.name not in last_set and d.stat().st_mtime > finished for d in usable):
        mine = [d for d in usable if d.name in last_set]  # nothing newer than the ring job: fit its rings and no others
        if not mine:
            raise HTTPException(status_code=400, detail="The last CD ring measurement gave no usable ring. Measure the disc again.")
        return mine
    found = [d for d in usable if recent(d)]
    if found and found[0].name in last_set:  # the newest CD geo was the last ring job: fit only its rings (the same disc)
        found = [d for d in found if d.name in last_set]
    found = found or usable[:1]
    refused = (d for d in results.glob("geo-*")
               if _geo_run_problem(d, batch_id) and "cd" in (_geo_run_record(d).get("media"), (_geo_fit(d) or {}).get("media")))
    if not found and any(refused):  # never leave the pick to disc-probe then: it knows nothing of batches
        raise HTTPException(status_code=400, detail="No usable CD measurement for this batch. Measure the disc first.")
    return found


def _cd_geo_for_export(names: Optional[str]) -> tuple[str, list[str], bool]:
    """(--geo path for disexport, notes, force). Several rings are fitted as one spiral (cd_stitch) into a stitch-cd-* result;
    a ring that does not fit the others is left out with a note. None at all: "latest" (disc-probe says what is missing)."""
    explicit = bool(names and names.strip())
    rings = _cd_geo_rings(names)
    if not rings:
        return "latest", [], False
    notes: list[str] = []
    out_dir = CALIB_DIR / "results" / time.strftime("stitch-cd-%Y%m%d-%H%M%S")
    if explicit:
        try:
            fit = cd_stitch.stitch(rings, out_dir)
        except cd_stitch.StitchError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        used = rings
    else:
        used, fit = [], None
        for ring in rings:  # newest first; keep each ring that still fits one spiral with the ones kept so far
            try:
                fit = cd_stitch.stitch(used + [ring], out_dir)
                used.append(ring)
            except cd_stitch.StitchError as exc:
                notes.append(f"Left out {ring.name}: {exc}")
        if fit is None:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=" ".join(["No CD ring could be fitted."] + notes))
        cd_stitch.stitch(used, out_dir)  # the folder holds the last successful fit
    notes.append(_geo_runs_note(used))
    lo, hi = fit["measured_span_mm"]
    notes.append(
        f"Fitted {len(used)} geo ring(s) ({', '.join(r.name for r in used)}) as one spiral: measured {lo:.1f}-{hi:.1f} mm, "
        f"angle uncertainty across the disc about {fit['angle_sigma_deg']:.0f} deg."
    )
    # disc-probe refuses any export above 0.6 deg (a hologram needs that). Rings of a zoned drive each have their own
    # phase constant, so only the spiral's shape is measured and the floor is a few degrees: fine for a 2D CD picture
    # (a slight twist between the inside and the outside), so a stitched fit up to CD_STITCH_MAX_SIGMA_DEG is written
    # with --force. Above it, the export stops with disc-probe's own reason.
    sigma = float(fit["angle_sigma_deg"])
    force = sigma <= CD_STITCH_MAX_SIGMA_DEG
    if force:
        notes.append(
            f"Experimental: disc-probe's 0.6 deg limit is for holograms; a 2D CD picture is written with up to "
            f"{CD_STITCH_MAX_SIGMA_DEG:.0f} deg. Expect lines to twist by about {sigma:.0f} deg (1 sigma) between the inside and the outside."
        )
    else:
        notes.append(
            "Only part of the disc is measured, so straight lines can come out twisted. Measure more rings first: "
            "geo with ranges and ref_lba in the parts not yet covered (e.g. ranges 10000-141000 ref_lba 75000, ranges 220000-355000 ref_lba 290000)."
        )
    return str(out_dir / "summary.json"), notes, force


async def _calibrate_export_cd(preset_name: str, sectors: Optional[int], quadratic: bool, d_mid: str, d_media: str, geo_runs: Optional[str] = None) -> dict[str, Any]:
    """The CD preset export: `disexport --geo latest --media cd --sectors <ATIP capacity>`. When it is done, _run_job adds
    capacitySectors, mediaId and measuredAt to the file (_finish_cd_preset) and marks the batch calibrated."""
    if quadratic:
        raise HTTPException(status_code=400, detail="The quadratic correction is for DVD. Leave it off for a CD preset.")
    capacity, notes = await _cd_calibration_capacity_checked(sectors)  # the ATIP capacity of the disc
    image = cd_build.cd_usable_sectors(capacity)  # the preset's `sectors`: what the measuring image had (ATIP less the closing room)
    wanted = slugify(preset_name, "calibrated-cdr")
    slug = _free_preset_slug(wanted)
    out_json = PRESETS_DIR / f"{slug}.json"
    name = _preset_shown_name(preset_name, wanted, slug, _load_batch()["id"])
    notes += _taken_note(wanted, slug)
    geo_path, geo_notes, geo_force = _cd_geo_for_export(geo_runs)
    notes += geo_notes
    cmd = ["python3", "-m", "discprobe", "disexport", "--geo", geo_path, "--media", "cd", "--sectors", str(image),
           "--output", str(_part_path(out_json))]  # written aside, renamed when the job is done (_settle_output)
    along_args, along_notes = _cd_along_track_args()  # stitched or a whole-disc run alike
    cmd += along_args
    notes += along_notes
    if geo_force:
        cmd.append("--force")  # a stitched fit within CD_STITCH_MAX_SIGMA_DEG (see _cd_geo_for_export)
    b = _load_batch()
    mid = d_mid if d_media == "cd" else ""
    if not mid and _batch_media(b) == "cd":
        mid = clean_media_id(b.get("media_id"))  # a written CD-R still has its ATIP; else the spindle's
    job = start_job(
        "calibrate-export",
        f"Export calibrated CD preset '{slug}'",
        cmd,
        CALIB_DIR,
        uses_drive=False,
        meta={"preset_file": str(out_json), "media_id": mid, "media": "cd", "capacity_sectors": capacity,
              "image_sectors": image, "preset_name": name},
        publish=out_json,
    )
    return _job_with_notes(job, notes)


def _name_dvd_preset(job: "Job") -> None:
    """After a DVD export: disexport gives every preset the same name, so the file gets ours (`name`, as a rename writes)."""
    path = Path(str((job.meta or {}).get("preset_file") or ""))
    name = str((job.meta or {}).get("preset_name") or "")
    doc = json.loads(path.read_text(encoding="utf-8")) if name and path.is_file() else None
    if isinstance(doc, dict) and isinstance(doc.get("preset"), dict):
        _write_json_atomic(path, {**doc, "name": name})


def _finish_cd_preset(job: "Job") -> None:
    """After a CD export: add HoloBurn's fields (capacitySectors, mediaId, measuredAt) to each cdPresets entry of the file
    disexport wrote (or to a flat CD file), written atomically. Raises if the file is not a usable CD preset, so the batch
    is not marked calibrated with a preset that cannot build."""
    meta = job.meta or {}
    path = Path(str(meta.get("preset_file") or ""))
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path.name} is not a preset file")
    extra: dict[str, Any] = {"measuredAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if meta.get("capacity_sectors"):
        extra["capacitySectors"] = int(meta["capacity_sectors"])
    if meta.get("media_id"):
        extra["mediaId"] = clean_media_id(meta["media_id"])
    entries = doc.get("cdPresets")
    wrapped = doc.get("preset")
    if isinstance(entries, list) and entries:
        doc["cdPresets"] = [dict(e, **extra) if isinstance(e, dict) else e for e in entries]
    elif isinstance(wrapped, dict):
        # What disc-probe's `disexport --output` really writes: {"preset": {...}, "fit": ..., "source": ...}. Make it a
        # flat CD file whose id is the file name, so the batch's calibrated_preset (the stem) names it in every list.
        rest = {k: v for k, v in doc.items() if k != "preset"}
        name = str(meta.get("preset_name") or "").strip()
        doc = {**wrapped, "id": path.stem, **({"displayName": name} if name else {}), "mediaType": "cd", **rest, **extra}
    else:
        doc.update(extra)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    if media_kinds.preset_media(path.stem, PRESETS_DIR) != "cd":
        path.unlink(missing_ok=True)  # never leave a file the preset list would show as a problem
        raise ValueError(f"{path.name} is not a usable CD preset")


# ───────────────────────── Generators ─────────────────────────


def _parallax_axis(value: str, preset: str, mode: str = "") -> str:
    """Checked parallax_axis form field."""
    try:
        axis = parallax.parse_axis(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if axis == "vertical":
        if mode == "test-patches":
            raise HTTPException(status_code=400, detail="The test-patch disc has no views, so it has no vertical parallax.")
        if is_bdr_preset(preset, PRESETS_DIR):
            raise HTTPException(status_code=400, detail="Vertical parallax is not available on BD-R yet. Pick a DVD preset or use horizontal.")
    return axis


def _check_numbers(*checks: tuple[str, Any, tuple[float, float]]) -> None:
    """400 for the first number that is not finite or not in its range (gen_limits)."""
    if why := gen_limits.first_problem(checks):
        raise HTTPException(status_code=400, detail=why)


def _check_choices(*checks: tuple[str, Any, tuple[str, ...]]) -> None:
    for label, value, allowed in checks:
        if value and value not in allowed:  # None or "": not given
            raise HTTPException(status_code=400, detail=f"{label} must be one of: {', '.join(allowed)}")


def _check_bdr_choices(carrier: str, dark: str, band: str) -> tuple[str, str, str]:
    """The BD-R carriers and band mode, lower case; 400 for one the encoder would quietly replace."""
    carrier, dark, band = (v.strip().lower() for v in (carrier, dark, band))
    _check_choices(("bdr_carrier", carrier, tuple(PRESET_PATTERN_MAP)), ("bdr_dark_carrier", dark, tuple(PRESET_PATTERN_MAP)),
                   ("bdr_band_mode", band, ("compact", "full", "lab")))
    return carrier, dark, band


def _hologram_defaults(sent: dict[str, Any], *, patches: bool, placed: bool, vertical: bool) -> dict[str, Any]:
    """A hologram's fields with the ones left out filled from Settings, as the page fills its form. patches: test patches
    take the fixed values. placed: full disc and Fit to ring set the size and place themselves."""
    values = dict(HOLO_FIXED_DEFAULTS)
    if not patches:
        s = _load_settings()
        values.update({k: s[f"default_{k}"] for k in ("patterns", "off_mode", "detail", "distance", "views", "turn", "no_test")})
        for k in ("detail", "distance", "views", "turn"):  # an older saved setting outside what a disc takes
            lo, hi = gen_limits.LIMITS[k]
            values[k] = max(type(values[k])(lo), min(type(values[k])(hi), values[k]))
        # Size and place belong together: with a size of its own, a disc does not take the place of the default one.
        sized = any(v is not None and not isinstance(v, FieldInfo) for v in (sent.get("width"), sent.get("large")))
        box = None if placed or sized else HOLO_COVERAGE.get(s["default_coverage"])
        if box:
            width, large, x, y = box
            if vertical:  # the coverage sizes are written for horizontal discs (turnParallaxMove in parallax.js)
                x, y = y, 0.0 - x
            values.update(width=width, large=large, move_x=x, move_y=y)
    return {k: values[k] if v is None or isinstance(v, FieldInfo) else v for k, v in sent.items()}


@app.post("/api/generate/hologram")
@_drop_output_on_error
async def generate_hologram(
    project_id: str = Form(""),  # the saved project the settings were loaded from, if any (links the new ISO to it)
    mode: str = Form("model"),  # model | depth | frames | sbs | two | test-patches
    name: str = Form("hologram"),
    preset: str = Form(""),
    off_calibration: bool = Form(False),
    views: Optional[int] = Form(None),
    turn: Optional[float] = Form(None),
    yaw: float = Form(0.0),
    pitch: float = Form(0.0),
    zoom: float = Form(1.0),
    strength: float = Form(3.0),
    focus: float = Form(0.5),
    invert_depth: Optional[bool] = Form(None),  # not sent: a library picture's own depth map keeps its "Black = Near" flag
    squeezed: bool = Form(False),
    cross_eyed: bool = Form(False),
    distance: Optional[float] = Form(None),
    patterns: Optional[str] = Form(None),  # classic | ladder
    off_mode: Optional[str] = Form(None),  # mix | fixed | dark
    width: Optional[float] = Form(None),
    large: Optional[bool] = Form(None),
    full_disc: bool = Form(False),  # experimental: the picture centred on the disc centre, covering the whole ring
    fit_ring: Optional[bool] = Form(None),  # the largest size that fits whole between hub and rim; sets width, large and the moves
    move_x: Optional[float] = Form(None),
    move_y: Optional[float] = Form(None),
    copies: int = Form(1),
    upright_bottom: bool = Form(False),
    seam_feather: float = Form(HOLO_DEFAULT_SEAM_FEATHER),
    mirror_copies: bool = Form(False),
    detail: Optional[float] = Form(None),
    swap: bool = Form(False),
    no_test: Optional[bool] = Form(None),
    sample_model: Optional[str] = Form(default=None),
    sample_depth: Optional[str] = Form(default=None),
    sample_frames: Optional[str] = Form(default=None),
    sample_sbs: Optional[str] = Form(default=None),
    sample_two: Optional[str] = Form(default=None),
    library_item_id: Optional[str] = Form(default=None),
    depth_image_library_item_id: Optional[str] = Form(default=None),
    depth_map_library_item_id: Optional[str] = Form(default=None),
    sbs_library_item_id: Optional[str] = Form(default=None),
    left_library_item_id: Optional[str] = Form(default=None),
    right_library_item_id: Optional[str] = Form(default=None),
    render_textured: bool = Form(False),
    shader_mode: str = Form(default=""),
    splat_render_mode: str = Form(default="frames"),
    grating_pair: str = Form(default=""),
    mixtape_enabled: bool = Form(False),
    bdr_carrier: str = Form("11"),
    bdr_dark_carrier: str = Form("aa"),
    bdr_band_mode: str = Form("compact"),
    parallax_axis: str = Form("horizontal"),  # horizontal | vertical
    focus_front: bool = Form(False),  # keep the nearest part of a model still, on the disc surface
    model_file: Optional[UploadFile] = File(default=None),
    texture_file: Optional[UploadFile] = File(default=None),
    image_file: Optional[UploadFile] = File(default=None),
    depth_file: Optional[UploadFile] = File(default=None),
    sbs_file: Optional[UploadFile] = File(default=None),
    left_file: Optional[UploadFile] = File(default=None),
    right_file: Optional[UploadFile] = File(default=None),
    frame_files: Optional[list[UploadFile]] = File(default=None),
) -> dict[str, Any]:
    preset = _build_preset(preset, off_calibration)
    refuse_2d_only(media_kinds.preset_media(preset, PRESETS_DIR), "hologram")
    bdr = is_bdr_preset(preset, PRESETS_DIR)
    patterns, off_mode, splat_render_mode = (v.strip().lower() if isinstance(v, str) else v for v in (patterns, off_mode, splat_render_mode))
    _check_choices(("patterns", patterns, ("classic", "ladder")), ("off_mode", off_mode, ("mix", "fixed", "dark")),
                   ("splat_render_mode", splat_render_mode, ("frames", "depth")))
    if bdr:
        bdr_carrier, bdr_dark_carrier, bdr_band_mode = _check_bdr_choices(bdr_carrier, bdr_dark_carrier, bdr_band_mode)
        if views is not None:
            _check_numbers(("views", views, gen_limits.LIMITS["views"]))
    views_sent, detail_sent = views, detail
    if frame_files and len([f for f in frame_files if f and f.filename]) > gen_limits.LIMITS["views"][1]:
        raise HTTPException(status_code=400, detail=f"frame_files takes at most {gen_limits.LIMITS['views'][1]} pictures.")
    parallax_axis = _parallax_axis(parallax_axis, preset, mode)
    vertical = parallax_axis == "vertical"
    patches = mode == "test-patches"
    if patches and is_bdr_preset(preset, PRESETS_DIR):
        raise HTTPException(status_code=400, detail="The Optical Grating Test Disc is DVD-R only. For BD-R, use the Rainbow Diffraction Test Disc.")
    if not isinstance(fit_ring, bool):  # not sent: Fit to ring as the default coverage holds unless a size or place was given
        sized = any(v is not None and not isinstance(v, FieldInfo) for v in (width, large, move_x, move_y))
        fit_ring = not (sized or patches or full_disc is True) and _load_settings()["default_coverage"] == "ring"
    filled = _hologram_defaults(
        {"views": views, "turn": turn, "distance": distance, "patterns": patterns, "off_mode": off_mode, "width": width,
         "large": large, "move_x": move_x, "move_y": move_y, "detail": detail, "no_test": no_test},
        patches=patches, placed=(full_disc is True or fit_ring is True), vertical=vertical)
    views, turn, distance, patterns, off_mode, width, large, move_x, move_y, detail, no_test = filled.values()
    if full_disc and mode != "test-patches":
        # One picture already covers the disc, and the test tiles at 6 o'clock would sit on top of it.
        copies, upright_bottom, seam_feather, mirror_copies, no_test = 1, False, 0.0, False, True
    else:
        full_disc = False
    fit_ring = fit_ring and not full_disc and mode != "test-patches"
    if bdr and detail_sent is None:
        detail = max(detail, gen_limits.BDR_MIN_DETAIL)
    if patches:
        _check_numbers(("distance", distance, gen_limits.LIMITS["distance"]))
    else:
        limits = gen_limits.LIMITS
        _check_numbers(
            *((k, v, limits[k]) for k, v in (
                ("views", views), ("turn", turn), ("yaw", yaw), ("pitch", pitch), ("zoom", zoom), ("strength", strength),
                ("focus", focus), ("distance", distance), ("copies", copies), ("seam_feather", seam_feather))),
            ("detail", detail, (gen_limits.BDR_MIN_DETAIL, limits["detail"][1]) if bdr else limits["detail"]),
        )
        if not fit_ring:  # Fit to ring sets the size and the place itself
            x_range, y_range = gen_limits.hologram_moves(bdr=bdr, vertical=vertical, full=full_disc)
            wide = large or full_disc
            _check_numbers(("move_x", move_x, x_range), ("move_y", move_y, y_range))
            if why := gen_limits.problem("width", width, *gen_limits.hologram_width(bdr=bdr, large=wide)):
                hint = "" if wide or not width > 0 else ". Turn Large on for a wider picture"
                raise HTTPException(status_code=400, detail=why + hint)
    check_generation_limits("bdr" if is_bdr_preset(preset, PRESETS_DIR) else "dvd")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = _ensure_unique_project_slug(name, "hologram")
    out_dir = _claim_output_dir(OUTPUTS_DIR / f"{stamp}_{slug}")
    up_dir = UPLOADS_DIR / f"{stamp}_{slug}"
    _drop_on_error(up_dir)
    out_iso = out_dir / f"{slug}.iso"

    eff_grating_pair = (grating_pair or "").strip().upper()
    grating_pair_source = "explicit" if eff_grating_pair else ""
    if eff_grating_pair == "AUTO":
        # Explicitly ignore the preset default and let the CLI pick from viewing distance.
        eff_grating_pair = ""
    elif not eff_grating_pair:
        eff_grating_pair = _preset_lr_pair(preset)
        grating_pair_source = "preset" if eff_grating_pair else ""
    if eff_grating_pair and eff_grating_pair not in GRATING_PAIRS:
        raise HTTPException(status_code=400, detail=f"Unknown L/R grating pair: {grating_pair}")
    use_bdr = is_bdr_preset(preset, PRESETS_DIR)
    engine_preset, iso_sectors = (preset, None) if use_bdr else _engine_preset(preset)  # leaves the disc ID strip free
    cmd = [] if use_bdr else ["holostudio3d", "hologram", "--out", str(out_iso), "--preset", engine_preset]
    bdr_view_paths: list[Path] = []
    frame_render: Optional[FrameRender] = None
    bdr_depth_args: Optional[tuple[Path, Path]] = None
    bdr_sbs_path: Optional[Path] = None

    # Unified 3D Library Asset auto-dispatch: when a single library_item_id is passed,
    # automatically infer mode from the asset's kind & metadata (unless test-patches).
    unified_lib_meta: Optional[dict[str, Any]] = None
    # Assets named per role (a depth map, a second picture) decide the mode: the main asset's kind must not override it.
    named_roles = {
        "depth": depth_map_library_item_id or depth_image_library_item_id,
        "sbs": sbs_library_item_id,
        "two": left_library_item_id or right_library_item_id,
    }.get(mode)
    if mode != "test-patches" and not named_roles and library_item_id and library_item_id.strip():
        try:
            unified_lib_meta = _load_library_meta(library_item_id.strip())
            ukind = unified_lib_meta.get("kind")
            if ukind == "model":
                mode = "model"
            elif ukind == "image" and unified_lib_meta.get("has_depth"):
                mode = "depth"
            elif ukind == "stereo":
                mode = "two" if unified_lib_meta.get("stereo_layout") == "lr" else "sbs"
            elif ukind == "frames":
                mode = "frames"
        except HTTPException:
            unified_lib_meta = None

    views_capped = ""
    if use_bdr and mode in ("model", "depth"):
        if views_sent is None and views > BDR_MAX_VIEWS:
            views_capped = f"[bdr] Settings asks for {views} views, but a BD-R disc takes at most {BDR_MAX_VIEWS}: using {BDR_MAX_VIEWS}."
            views = BDR_MAX_VIEWS
        if problem := bdr_view_limit_problem(views):
            raise HTTPException(status_code=400, detail=problem)

    if mode == "test-patches":
        if not use_bdr:
            cmd += ["--test-patches"]
    elif mode == "model":
        tex_path: Optional[Path] = None
        auto_tex_path: Optional[Path] = None
        if texture_file and texture_file.filename:
            tex_path = await save_upload(texture_file, up_dir, "tex")
        v_count = max(2, min(7, views))
        raw_ext = ""
        lib_meta: dict[str, Any] = {}  # stays empty for an uploaded or sample model
        if model_file and model_file.filename:
            raw_ext = Path(model_file.filename).suffix.lower()
            saved = await save_upload(model_file, up_dir)
            if raw_ext == ".zip":
                try:
                    model_path, auto_tex_path, _ = extract_model_archive(saved, up_dir / "archive")
                    raw_ext = model_path.suffix.lower()
                except Exception as exc:
                    shutil.rmtree(up_dir, ignore_errors=True)
                    print(f"[error] ZIP archive extraction failed: {exc}", flush=True)
                    raise HTTPException(status_code=400, detail=_unpack_detail(exc, "Could not open the ZIP. Unpack it and import the model file, or download it again."))
            else:
                model_path = saved
        elif sample_model:
            raw_ext = Path(sample_model).suffix.lower()
            model_path = _resolve_sample(sample_model, (".obj", ".stl", ".glb", ".gltf", ".ply", ".fbx"))
        elif library_item_id:
            lib_meta, model_path, auto_tex_path = _resolve_library_asset(library_item_id)
            if lib_meta.get("kind") != "model":
                raise HTTPException(status_code=400, detail="Selected library item is not a 3D model.")
            raw_ext = model_path.suffix.lower()
        else:
            raise HTTPException(status_code=400, detail="Upload a 3D model (.obj/.stl/.glb/.fbx/.ply/.zip), pick a sample, or load from Asset Library.")

        pose_idx, pose_t, hidden_set, item_shader, front_yaw, front_pitch, front_roll, crop_box = _model_render_opts(
            lib_meta
        )
        req_shader = (shader_mode or "").strip().lower()
        eff_shader = req_shader if is_valid_shader_id(req_shader, DATA_DIR) else item_shader
        has_custom_model_opts = bool(
            hidden_set
            or pose_idx
            or pose_t is not None
            or eff_shader != "standard"
            or abs(front_yaw) > 1e-4
            or abs(front_pitch) > 1e-4
            or abs(front_roll) > 1e-4
            or crop_box is not None
        )
        use_tex_render = bool(
            use_bdr or vertical or render_textured or tex_path is not None or auto_tex_path is not None or raw_ext == ".fbx" or has_custom_model_opts
            or focus_front
        )
        view_params = {
            "views": v_count,
            "turn": turn,
            "yaw": yaw,
            "pitch": pitch,
            "zoom": zoom,
            "shader_mode": eff_shader,
            "axis": "pitch" if vertical else "yaw",
            "focus_front": focus_front,
        }
        orient_params = {"front_yaw": front_yaw, "front_pitch": front_pitch, "front_roll": front_roll, "crop_box": crop_box}
        is_splat_model = bool(lib_meta.get("is_splat") or is_gaussian_splat_file(model_path))
        if is_splat_model:
            srm = (splat_render_mode or "frames").strip().lower()
            if srm == "depth":
                def _render_splat_depth() -> tuple[Path, Path]:
                    with MESH_WORK_LOCK:
                        cloud = None
                        try:
                            cloud = load_gaussian_splat(
                                model_path,
                                front_yaw=front_yaw,
                                front_pitch=front_pitch,
                                front_roll=front_roll,
                                crop_box=crop_box,
                            )
                            return render_splat_depth_pair(
                                cloud, yaw, pitch, zoom, up_dir / "rendered_splat", shader_mode=eff_shader
                            )
                        finally:
                            del cloud
                            release_memory("generate_hologram.splat_depth")

                try:
                    sp_img, sp_dep = await asyncio.to_thread(_render_splat_depth)
                    bdr_depth_args = (sp_img, sp_dep)
                    if not use_bdr:
                        cmd += [
                            "--image",
                            str(sp_img),
                            "--depthmap",
                            str(sp_dep),
                            "--views",
                            str(v_count),
                            "--strength",
                            str(strength),
                            "--focus",
                            str(focus),
                        ]
                        if invert_depth:
                            cmd += ["--invert-depth"]
                except Exception as exc:
                    raise HTTPException(status_code=400, detail=f"Gaussian Splat depth render failed: {exc}")
            else:
                frame_render = FrameRender(
                    "splat-views",
                    {"model": model_path},
                    {**view_params, **orient_params},
                    up_dir / "rendered_splat",
                    up_dir,
                )
        elif use_tex_render:
            frame_render = FrameRender(
                "mesh-views",
                {"model": model_path, "texture": tex_path, "auto_texture": auto_tex_path},
                {
                    **view_params,
                    **orient_params,
                    "pose_index": pose_idx,
                    "pose_time": pose_t,
                    "hidden_parts": sorted(hidden_set or ()),
                },
                up_dir / "rendered_views",
                up_dir,
            )
        else:
            model_path = await asyncio.to_thread(maybe_convert_model, model_path, up_dir)
            cmd += [
                "--model",
                str(model_path),
                "--views",
                str(v_count),
                "--turn",
                str(turn),
                "--yaw",
                str(yaw),
                "--pitch",
                str(pitch),
                "--zoom",
                str(zoom),
            ]
        if frame_render is not None:
            # Rendered as the job's first step (here or on the render worker), so the files do not exist yet.
            bdr_view_paths = frame_render.paths
            if not use_bdr:
                cmd += ["--frames", ",".join(str(p) for p in frame_render.paths)]
    elif mode == "depth":
        img_p: Optional[Path] = None
        dep_p: Optional[Path] = None
        eff_img_lid = (depth_image_library_item_id or "").strip() or (library_item_id or "").strip()
        eff_dep_lid = (depth_map_library_item_id or "").strip()
        if image_file and image_file.filename:
            img_p = await save_upload(image_file, up_dir, "img")
        elif eff_img_lid:
            lib_meta, asset_p, _ = _resolve_library_asset(eff_img_lid)
            if lib_meta.get("kind") in ("image", "video"):
                img_p = asset_p
                # Auto-use depth map attached directly to this Image asset in Asset Library
                if not dep_p and not eff_dep_lid and not (depth_file and depth_file.filename):
                    dep_rel = lib_meta.get("depth_relpath")
                    if dep_rel:
                        try:
                            dep_p = _resolve_library_subfile(eff_img_lid, dep_rel)
                        except HTTPException:
                            dep_p = None
                        if dep_p and invert_depth is None:
                            invert_depth = bool(lib_meta.get("depth_invert"))
        if depth_file and depth_file.filename:
            dep_p = await save_upload(depth_file, up_dir, "depth")
        elif eff_dep_lid:
            lib_meta, asset_p, _ = _resolve_library_asset(eff_dep_lid)
            if lib_meta.get("kind") in ("image", "video"):
                dep_p = asset_p
        if sample_depth and (not img_p or not dep_p):
            s_img = _resolve_sample(f"{sample_depth}-img.png", SAMPLE_IMAGE_EXTS)
            s_dep = _resolve_sample(f"{sample_depth}-map.png", SAMPLE_IMAGE_EXTS)
            if not img_p and s_img:
                img_p = s_img
            if not dep_p and s_dep:
                dep_p = s_dep
        if not (img_p and dep_p):
            raise HTTPException(status_code=400, detail="Selected image has no depth map yet — open it in Asset Library to attach or generate one via AI.")
        # The engine reads neither EXIF orientation nor 16 bits, and the AI depth map was made from the upright picture.
        img_p = _engine_picture(img_p, up_dir, "img")
        dep_p = _engine_picture(dep_p, up_dir, "depth")
        bdr_depth_args = (img_p, dep_p)
        if not use_bdr:
            cmd += [
                "--image",
                str(img_p),
                "--depthmap",
                str(dep_p),
                "--views",
                str(max(2, min(7, views))),
                "--strength",
                str(strength),
                "--focus",
                str(focus),
            ]
            if invert_depth:
                cmd += ["--invert-depth"]
    elif mode == "frames":
        saved_frames = []
        if frame_files and len([f for f in frame_files if f and f.filename]) >= 2:
            for f in sorted([f for f in frame_files if f and f.filename], key=lambda x: _natural_key(x.filename or ""))[:7]:
                saved_frames.append(str(await save_upload(f, up_dir)))
        elif library_item_id and library_item_id.strip():
            fmeta = _load_library_meta(library_item_id.strip())
            if fmeta.get("kind") != "frames":
                raise HTTPException(status_code=400, detail="Selected library item is not a Multi-Angle Frames asset.")
            for rel in (fmeta.get("frames_relpaths") or [])[:7]:
                saved_frames.append(str(_resolve_library_subfile(library_item_id.strip(), rel)))
        elif sample_frames:
            for idx in range(1, 8):
                sp = _resolve_sample(f"{sample_frames}-{idx}.png", SAMPLE_IMAGE_EXTS)
                if sp:
                    saved_frames.append(str(sp))
        if len(saved_frames) < 2:
            raise HTTPException(status_code=400, detail="Pick a Multi-Angle Frames asset (2–7 views) from Asset Library.")
        if use_bdr and (problem := bdr_view_limit_problem(len(saved_frames))):
            raise HTTPException(status_code=400, detail=problem)
        bdr_view_paths = [Path(p) for p in saved_frames]
        if not use_bdr:
            for i, p in enumerate(saved_frames, 1):  # the engine splits the list at commas
                if "," in p:
                    up_dir.mkdir(parents=True, exist_ok=True)
                    saved_frames[i - 1] = str(shutil.copyfile(p, up_dir / f"comma-frame{i}{re.sub(r'[^a-z0-9.]', '', Path(p).suffix.lower())}"))
            cmd += ["--frames", ",".join(saved_frames)]
    elif mode == "sbs":
        sbs_p: Optional[Path] = None
        eff_sbs_lid = (sbs_library_item_id or "").strip() or (library_item_id or "").strip()
        if sbs_file and sbs_file.filename:
            sbs_p = await save_upload(sbs_file, up_dir, "sbs")
        elif eff_sbs_lid:
            lib_meta, asset_p, _ = _resolve_library_asset(eff_sbs_lid)
            if lib_meta.get("kind") not in ("stereo", "image", "video"):
                raise HTTPException(status_code=400, detail="Selected library item is not a Stereo SBS image.")
            sbs_p = asset_p
        elif sample_sbs:
            sbs_p = _resolve_sample(sample_sbs, SAMPLE_IMAGE_EXTS)
        if not sbs_p:
            raise HTTPException(status_code=400, detail="Pick a Stereo SBS asset from Asset Library.")
        bdr_sbs_path = sbs_p
        if not use_bdr:
            cmd += ["--sbs", str(sbs_p)]
            if squeezed:
                cmd += ["--squeezed"]
            if cross_eyed:
                cmd += ["--cross-eyed"]
    elif mode == "two":
        lp: Optional[Path] = None
        rp: Optional[Path] = None
        eff_left_lid = (left_library_item_id or "").strip()
        eff_right_lid = (right_library_item_id or "").strip()
        # Unified Stereo (L+R) Library asset support
        if library_item_id and library_item_id.strip() and not eff_left_lid and not eff_right_lid:
            smeta = _load_library_meta(library_item_id.strip())
            if smeta.get("kind") == "stereo" and smeta.get("stereo_layout") == "lr":
                lrel = smeta.get("left_relpath")
                rrel = smeta.get("right_relpath")
                if lrel and rrel:
                    lp = _resolve_library_subfile(library_item_id.strip(), lrel)
                    rp = _resolve_library_subfile(library_item_id.strip(), rrel)
        if left_file and left_file.filename:
            lp = await save_upload(left_file, up_dir, "left")
        elif eff_left_lid and not lp:
            lib_meta, asset_p, _ = _resolve_library_asset(eff_left_lid)
            if lib_meta.get("kind") not in ("image", "video", "stereo"):
                raise HTTPException(status_code=400, detail="Selected Left Eye library item is not an image.")
            lp = asset_p
        if right_file and right_file.filename:
            rp = await save_upload(right_file, up_dir, "right")
        elif eff_right_lid and not rp:
            lib_meta, asset_p, _ = _resolve_library_asset(eff_right_lid)
            if lib_meta.get("kind") not in ("image", "video", "stereo"):
                raise HTTPException(status_code=400, detail="Selected Right Eye library item is not an image.")
            rp = asset_p
        if sample_two and (not lp or not rp):
            sl = _resolve_sample(f"{sample_two}-left.png", SAMPLE_IMAGE_EXTS)
            sr = _resolve_sample(f"{sample_two}-right.png", SAMPLE_IMAGE_EXTS)
            if not lp and sl:
                lp = sl
            if not rp and sr:
                rp = sr
        if not (lp and rp):
            raise HTTPException(status_code=400, detail="Pick a Stereo (Left + Right) asset from Asset Library.")
        bdr_view_paths = [lp, rp]
        if not use_bdr:
            cmd += ["--left", str(lp), "--right", str(rp)]
    else:
        raise HTTPException(status_code=400, detail=f"Unknown hologram mode: {mode}")

    # Vertical parallax: the pictures and their placement are given as the user sees them on the turned disc.
    # From here on disc_* is the same placement in the engine's own frame, for everything that reads it.
    hologram_aspect: Optional[float] = 1.0  # models and test patches are square
    if mode not in ("model", "test-patches"):
        if not use_bdr:
            hologram_aspect = parallax.cmd_aspect(cmd, vertical=vertical)
        elif bdr_sbs_path is not None:
            sbs_aspect = parallax.shared_aspect([bdr_sbs_path])
            hologram_aspect = (sbs_aspect if squeezed else sbs_aspect / 2) if sbs_aspect else None  # squeezed: each half is stretched back
        else:
            hologram_aspect = parallax.shared_aspect([bdr_depth_args[0]] if bdr_depth_args else bdr_view_paths)
    if fit_ring:
        if not parallax.ring_fits(hologram_aspect or 1.0, vertical=vertical, bdr=use_bdr):
            shape = "wide and low" if vertical else "tall and narrow"
            raise HTTPException(
                status_code=400,
                detail=f"This picture is too {shape} to fit the ring. Turn Fit to ring off, or crop the picture.",
            )
        width, move_x, move_y = parallax.ring_placement(hologram_aspect or 1.0, vertical=vertical)
        large = True
    patches = mode == "test-patches"  # the engine uses its own 50 mm at 12 o'clock, which can't be made smaller
    mix_spec, space, picture_fit = None, None, None
    if mixtape_enabled:
        covered = (
            *parallax.hologram_reach(50.0, False, 0.0, 0.0, aspect=1.0), "The hologram overlaps",
            "Remove Mixtape files, or switch the data ring zone.",
        ) if patches else None
        await _bd_film_ready(preset)
        mix_spec = _prepare_mixtape_splice_spec(out_dir, out_iso, preset, slug, form_enabled=True, covered=covered)
        space = _mixtape_space(mix_spec)
    asked = {"width": width, "move_x": move_x, "move_y": move_y}  # what the project keeps
    if space and not patches:
        fitted = parallax.fit_hologram(
            space, width, large, move_x, move_y, vertical=vertical, bdr=use_bdr, aspect=hologram_aspect, full=full_disc,
            limits=gen_limits.hologram_moves(bdr=use_bdr, vertical=vertical, full=full_disc),
        )
        width, move_x, move_y = _fitted_or_400(fitted, space, mix_spec)
        picture_fit = _picture_fit(asked, {"width": width, "move_x": move_x, "move_y": move_y}, space)
    disc_width, (disc_x, disc_y), disc_swap = width, (move_x, move_y), swap
    vertical_meta: Optional[dict[str, Any]] = None
    if vertical and frame_render is not None:
        # The job turns these views after rendering them. They are always square.
        frame_render.turned_dir = up_dir / "turned"
        cmd[cmd.index("--frames") + 1] = ",".join(str(p) for p in parallax.hologram_order(frame_render.turned_paths))
        pic_aspect, view_count = 1.0, len(frame_render.paths)
    elif vertical:
        try:
            cmd, pic_aspect, view_count = await asyncio.to_thread(parallax.turn_hologram_cmd, cmd, up_dir / "turned")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not turn the pictures for vertical parallax: {exc}")
    if vertical:
        disc_width = round(parallax.width_to_disc(width, pic_aspect), 3)
        disc_x, disc_y = parallax.move_to_disc(move_x, move_y)
        if "--image" in cmd:
            disc_swap = parallax.depth_swap(swap)
        vertical_meta = {"kind": "hologram", "views": view_count}

    if (not use_bdr) and mode != "test-patches":
        cmd += [
            "--distance",
            str(distance),
            "--patterns",
            patterns if patterns in ("classic", "ladder") else "classic",
            "--width",
            str(disc_width),
            "--move-x",
            str(disc_x),
            "--move-y",
            str(disc_y),
            "--copies",
            str(max(1, min(8, copies))),
            "--detail",
            str(detail),
        ]
        if off_mode == "dark":
            cmd += ["--off-dark"]
        elif off_mode == "fixed":
            cmd += ["--off-fixed"]
        if large:
            cmd += ["--large"]
        if full_disc:
            cmd += ["--full-disc"]
        if upright_bottom:
            cmd += ["--upright-bottom"]
        if copies > 1 and seam_feather > 0:
            cmd += ["--seam-feather", str(max(0.0, min(20.0, seam_feather)))]
        if mirror_copies and max(1, min(8, copies)) % 2 == 0:
            # On a turned disc (vertical parallax) the viewer's left-right is the engine's up-down.
            cmd += ["--mirror-copies", "y" if vertical else "x"]
        if disc_swap:
            cmd += ["--swap"]
        if no_test:
            cmd += ["--no-test"]
        # Forced L/R grating pair only applies to exactly 2 views (CLI ignores it otherwise).
        if eff_grating_pair:
            eff_view_count: Optional[int] = None
            if "--frames" in cmd:
                eff_view_count = len(str(cmd[cmd.index("--frames") + 1]).split(","))
            elif "--views" in cmd:
                try:
                    eff_view_count = int(cmd[cmd.index("--views") + 1])
                except (ValueError, IndexError):
                    eff_view_count = None
            elif "--sbs" in cmd or "--left" in cmd:
                eff_view_count = 2
            if eff_view_count == 2:
                cmd += ["--pair", eff_grating_pair]

    out_meta: dict[str, Any] = {
        "kind": "hologram",
        "mode": mode,
        "name": slug,
        "preset": preset,
        "media_type": "bdr" if use_bdr else "dvd",
        "parallax_axis": parallax_axis,
    }
    if use_bdr:
        out_meta["bdr_carrier"] = bdr_carrier
        out_meta["bdr_dark_carrier"] = bdr_dark_carrier
        out_meta["bdr_band_mode"] = bdr_band_mode
    primary_lib_id = (
        (library_item_id or "").strip() if mode == "model"
        else ((depth_image_library_item_id or "").strip() or (library_item_id or "").strip()) if mode == "depth"
        else ((sbs_library_item_id or "").strip() or (library_item_id or "").strip()) if mode == "sbs"
        else ((left_library_item_id or "").strip() or (right_library_item_id or "").strip() or (library_item_id or "").strip()) if mode == "two"
        else (library_item_id or "").strip()
    ) or None
    if primary_lib_id:
        out_meta["library_item_id"] = primary_lib_id
        try:
            out_meta["library_item_name"] = _load_library_meta(primary_lib_id).get("name", "")
        except Exception:
            pass
    # Where the picture lies, for the Mixtape overlap check: as the user gave it, with the picture's own shape.
    # Copies are turned around the hub, so each one reaches as near and as far as the first.
    footprint = {
        "width": width, "large": large, "move_x": move_x, "move_y": move_y,
        "vertical": vertical, "bdr": use_bdr, "aspect": hologram_aspect, "full": full_disc,
    }
    if patches:  # no size or placement is passed on
        footprint.update(width=50.0, large=False, move_x=0.0, move_y=0.0)
    out_meta["picture"] = _picture_record(_picture_beside_data(parallax.hologram_reach(**footprint), space, mix_spec), copies)
    if picture_fit:
        out_meta["picture_fit"] = picture_fit
    if use_bdr:
        out_meta["bdr_layout"] = BDR_LAYOUT
    (out_dir / "meta.json").write_text(
        json.dumps(out_meta, indent=2),
        encoding="utf-8",
    )
    eff_shader_id = shader_mode.strip() if shader_mode and is_valid_shader_id(shader_mode.strip(), DATA_DIR) else "standard"
    if mode == "model":
        eff_shader_id = eff_shader  # the shader the views were drawn with: the asset's own when none was asked for
    holo_project: dict[str, Any] = {
        "schema_version": PROJECTS_SCHEMA_VERSION,
        "name": slug,
        "kind": "hologram",
        "mode": mode,
        "preset": preset,
        "library_item_id": primary_lib_id,
        "library_item_name": out_meta.get("library_item_name") or None,
        "shader_id": eff_shader_id,
        "params": {
            "mode": mode,
            "preset": preset,
            "views": views,
            "turn": turn,
            "yaw": yaw,
            "pitch": pitch,
            "zoom": zoom,
            "strength": strength,
            "focus": focus,
            "invert_depth": bool(invert_depth),
            "squeezed": squeezed,
            "cross_eyed": cross_eyed,
            "distance": distance,
            "patterns": patterns,
            "off_mode": off_mode,
            "width": asked["width"],
            "large": large,
            "full_disc": full_disc,
            "fit_ring": fit_ring,
            "move_x": asked["move_x"],
            "move_y": asked["move_y"],
            "copies": copies,
            "upright_bottom": upright_bottom,
            "parallax_axis": parallax_axis,
            "focus_front": focus_front,
            "seam_feather": seam_feather,
            "mirror_copies": mirror_copies,
            "detail": detail,
            "swap": swap,
            "no_test": no_test,
            "render_textured": render_textured,
            "splat_render_mode": (splat_render_mode or "frames").strip().lower(),
            # AUTO is kept as such: "" would pick the preset's pair when the project is built again.
            "grating_pair": "AUTO" if grating_pair_source == "explicit" and not eff_grating_pair else eff_grating_pair,
            "grating_pair_source": grating_pair_source,
            "depth_image_library_item_id": (depth_image_library_item_id or "").strip(),
            "depth_map_library_item_id": (depth_map_library_item_id or "").strip(),
            "sbs_library_item_id": (sbs_library_item_id or "").strip(),
            "left_library_item_id": (left_library_item_id or "").strip(),
            "right_library_item_id": (right_library_item_id or "").strip(),
            **({"views_depth": views} if mode == "depth" else {}),  # the depth form's Views control has this name
            "mixtape_enabled": bool(mixtape_enabled),
            "shader_mode": eff_shader_id,
            "bdr_carrier": bdr_carrier,
            "bdr_dark_carrier": bdr_dark_carrier,
            "bdr_band_mode": bdr_band_mode,
            "sample_model": sample_model or "",
            "sample_depth": sample_depth or "",
            "sample_frames": sample_frames or "",
            "sample_sbs": sample_sbs or "",
            "sample_two": sample_two or "",
        },
        "last_output_id": out_dir.name,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    (out_dir / "project.json").write_text(json.dumps(holo_project, indent=2), encoding="utf-8")
    job_meta: dict[str, Any] = {"output_dir": out_dir.name, "iso": str(out_iso), "media_type": "bdr" if use_bdr else "dvd", "iso_sectors": iso_sectors}
    if project_id.strip():
        job_meta["project_id"] = project_id.strip()
    if vertical_meta:
        job_meta["vertical_parallax"] = vertical_meta
    if use_bdr:
        job_meta["bdr_note"] = BDR_UNTESTED
    if picture_fit:
        job_meta["picture_fit"] = picture_fit
    if mix_spec:
        job_meta["mixtape_splice"] = mix_spec

    py_task = None
    if use_bdr:
        force_full_bdr = _mixtape_needs_full_bdr(mix_spec)
        def _bdr_holo_task(emit_fn: Any, cancel_fn: Any) -> None:
            if views_capped:
                emit_fn(views_capped)
            ignored = [
                label
                for label, asked in (
                    ("test tiles", not no_test),
                    ("grating pair", grating_pair_source == "explicit" and bool(eff_grating_pair)),
                    ("pattern ladder", patterns == "ladder"),
                    ("viewing distance", distance != 40.0),
                    ("off-angle background", off_mode not in ("", "dark")),
                )
                if asked
            ]
            if ignored:
                emit_fn(f"[bdr] Not used on BD-R (DVD only): {', '.join(ignored)}")
            if bdr_depth_args is not None:
                arrs = synthesize_depth_views(
                    bdr_depth_args[0], bdr_depth_args[1], views=views, strength=strength, focus=focus, invert_depth=bool(invert_depth)
                )
            elif bdr_sbs_path is not None:
                arrs = split_sbs_views(bdr_sbs_path, squeezed=squeezed, cross_eyed=cross_eyed)
            else:
                arrs = [load_grayscale_view(p, max_dim=1024) for p in bdr_view_paths]
            build_bdr_hologram_iso(
                out_iso,
                arrs,
                preset_id=preset,
                presets_dir=PRESETS_DIR,
                volume_id=slug,
                width_mm=width,
                large=large,
                full_disc=full_disc,
                move_x_mm=move_x,
                move_y_mm=move_y,
                copies=copies,
                upright_bottom=upright_bottom,
                seam_feather_mm=max(0.0, min(20.0, seam_feather)),
                mirror_copies=mirror_copies,
                detail_mm=detail,
                swap=swap,
                carrier_id=bdr_carrier,
                dark_carrier_id=bdr_dark_carrier,
                band_mode=bdr_band_mode,
                force_full=force_full_bdr,
                emit=emit_fn,
                cancel_check=cancel_fn,
            )

        py_task = _bdr_holo_task

    job = start_job(
        "generate-hologram",
        f"Build {'BD-R 25GB ' if use_bdr else ''}3D hologram{_mixtape_title(mix_spec)} ISO: {slug}",
        cmd,
        out_dir,
        uses_drive=False,
        meta=job_meta,
        py_task=py_task,
        frame_render=frame_render,
    )
    return job.to_dict()


TILT_MAX_WIDTH_MM = 240.0  # past the 120 mm disc = zoomed in (the disc edge crops the picture)


def _place_tilt_image(
    path: Path,
    width_mm: float,
    move_x_mm: float,
    move_y_mm: float,
    dest_dir: Optional[Path] = None,
    out_stem: Optional[str] = None,
    rotate_deg: float = 0.0,
) -> Path:
    """Bake the tilt preview's layout (width, move, clockwise rotation) into a 120 mm square PNG,
    which the CLI then fits to the disc 1:1."""
    rotate_deg = ((float(rotate_deg) + 180.0) % 360.0) - 180.0
    if abs(width_mm - 116.0) <= 0.5 and abs(move_x_mm) < 0.1 and abs(move_y_mm + 41.0) < 0.1 and abs(rotate_deg) < 0.05:
        try:
            if art_layout.is_plain_square(path):  # anything else is drawn as the preview shows it
                return path
        except (OSError, ValueError) as exc:
            print(f"[error] Could not read the picture: {exc}", flush=True)
            raise HTTPException(status_code=400, detail="Could not read the picture. Save it as PNG or JPG and pick it again.")
    from PIL import Image, ImageOps

    px_per_mm = 10.0  # 120mm -> 1200px
    size = 1200
    canvas = Image.new("RGB", (size, size), (0, 0, 0))
    with Image.open(path) as im:
        im = upright(im).convert("RGBA")
        box_px = max(20, int(round(max(15.0, min(TILT_MAX_WIDTH_MM, width_mm)) * px_per_mm)))
        scale = min(box_px / im.width, box_px / im.height)
        nw = max(1, int(round(im.width * scale)))
        nh = max(1, int(round(im.height * scale)))
        placed = im.resize((nw, nh), Image.Resampling.LANCZOS)
        if abs(rotate_deg) >= 0.05:
            # PIL turns counter-clockwise; the UI's angle is clockwise, like the canvas preview.
            placed = placed.rotate(-rotate_deg, resample=Image.Resampling.BICUBIC, expand=True)
        cx = int(round(size / 2 + move_x_mm * px_per_mm))
        cy = int(round(size / 2 - (41.0 + move_y_mm) * px_per_mm))
        canvas.paste(placed, (cx - placed.width // 2, cy - placed.height // 2), placed)
    target_dir = dest_dir or path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    out_p = target_dir / f"{out_stem or path.stem}_placed.png"
    canvas.save(out_p, "PNG")
    return out_p


def _tilt_reach(width_mm: float, move_x_mm: float, move_y_mm: float, rotate_deg: float, aspect: Optional[float]) -> tuple[float, float]:
    """(nearest, farthest) distance in mm from the disc centre of a picture placed by _place_tilt_image.
    `aspect` is width / height; None counts as square, which reaches the farthest either way."""
    return parallax.placed_reach(width_mm, move_x_mm, 41.0 + move_y_mm, rotate_deg, aspect, max_width=TILT_MAX_WIDTH_MM)


def _viewed_aspect(src: Path) -> Optional[float]:
    try:
        return parallax.viewed_aspect(src)
    except (OSError, ValueError):
        return None


@app.post("/api/generate/tilt")
@_drop_output_on_error
async def generate_tilt(
    project_id: str = Form(""),  # the saved project the settings were loaded from, if any (links the new ISO to it)
    name: str = Form("tilt-disc"),
    preset: str = Form(""),
    off_calibration: bool = Form(False),
    gratings: Optional[str] = Form(default=None),
    threshold: Optional[str] = Form(default=None),
    width: float = Form(116.0),
    move_x: float = Form(0.0),
    move_y: float = Form(-41.0),
    rotate: float = Form(0.0),
    image1: Optional[UploadFile] = File(default=None),
    image2: Optional[UploadFile] = File(default=None),
    image3: Optional[UploadFile] = File(default=None),
    image4: Optional[UploadFile] = File(default=None),
    sample_image1: Optional[str] = Form(default=None),
    sample_image2: Optional[str] = Form(default=None),
    sample_image3: Optional[str] = Form(default=None),
    sample_image4: Optional[str] = Form(default=None),
    library_item_id: Optional[str] = Form(default=None),
    library_item_id_1: Optional[str] = Form(default=None),
    library_item_id_2: Optional[str] = Form(default=None),
    library_item_id_3: Optional[str] = Form(default=None),
    library_item_id_4: Optional[str] = Form(default=None),
    mixtape_enabled: bool = Form(False),
    bdr_dark_carrier: str = Form("aa"),
    bdr_band_mode: str = Form("compact"),
    parallax_axis: str = Form("horizontal"),  # horizontal | vertical
) -> dict[str, Any]:
    preset = _build_preset(preset, off_calibration)
    refuse_2d_only(media_kinds.preset_media(preset, PRESETS_DIR), "tilt")
    parallax_axis = _parallax_axis(parallax_axis, preset)
    thresh_val = _parse_opt_float(threshold, None)
    limits = gen_limits.LIMITS
    _check_numbers(("threshold", thresh_val, limits["threshold"]), ("width", width, limits["tilt_width"]),
                   ("move_x", move_x, limits["move"]), ("move_y", move_y, limits["move"]), ("rotate", rotate, limits["rotate"]))
    if is_bdr_preset(preset, PRESETS_DIR):
        _, bdr_dark_carrier, bdr_band_mode = _check_bdr_choices("11", bdr_dark_carrier, bdr_band_mode)
    uploads = (image1, image2, image3, image4)
    samples = (sample_image1, sample_image2, sample_image3, sample_image4)
    slot_lib_ids = (
        (library_item_id_1 or "").strip() or (library_item_id or "").strip(),
        (library_item_id_2 or "").strip(),
        (library_item_id_3 or "").strip(),
        (library_item_id_4 or "").strip(),
    )
    resolved_samples: list[Optional[Path]] = [None, None, None, None]
    # First check if primary library_item_id is a compound Tilt Set (1-4 frames)
    if slot_lib_ids[0] and not any(slot_lib_ids[1:]):
        try:
            tmeta = _load_library_meta(slot_lib_ids[0])
            if tmeta.get("kind") == "tilt_set":
                for i, rel in enumerate((tmeta.get("frames_relpaths") or [])[:4]):
                    resolved_samples[i] = _resolve_library_subfile(slot_lib_ids[0], rel)
        except HTTPException:
            pass
    if not any(resolved_samples):
        resolved_samples = []
        for idx, (up, smp, lid) in enumerate(zip(uploads, samples, slot_lib_ids), start=1):
            if up and up.filename:
                resolved_samples.append(None)
            elif smp and smp.strip():
                resolved_samples.append(_resolve_sample(smp.strip(), SAMPLE_IMAGE_EXTS))
            elif lid:
                lib_meta, asset_p, _ = _resolve_library_asset(lid)
                if lib_meta.get("kind") not in ("image", "video", "tilt_set"):
                    raise HTTPException(status_code=400, detail=f"Selected library item for Image {idx} is not an image.")
                resolved_samples.append(asset_p)
            else:
                resolved_samples.append(None)
    if not ((image1 and image1.filename) or resolved_samples[0]):
        raise HTTPException(status_code=400, detail="Pick a Tilt Set or Image from Asset Library.")
    image_count = sum(1 for up, smp in zip(uploads, resolved_samples) if (up and up.filename) or smp)
    if is_bdr_preset(preset, PRESETS_DIR) and (problem := bdr_view_limit_problem(image_count, "tilt images")):
        raise HTTPException(status_code=400, detail=problem)

    grating_list = re.sub(r"\s+", "", gratings or "")
    if grating_list and not GRATINGS_RE.fullmatch(grating_list):
        raise HTTPException(status_code=400, detail="Gratings are two-digit hex values with commas between them, for example 92,B9,66,A5.")
    check_generation_limits("bdr" if is_bdr_preset(preset, PRESETS_DIR) else "dvd")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = _ensure_unique_project_slug(name, "tilt-disc")
    out_dir = _claim_output_dir(OUTPUTS_DIR / f"{stamp}_{slug}")
    up_dir = UPLOADS_DIR / f"{stamp}_{slug}"
    up_dir.mkdir(parents=True, exist_ok=True)
    _drop_on_error(up_dir)
    out_iso = out_dir / f"{slug}.iso"

    use_bdr = is_bdr_preset(preset, PRESETS_DIR)
    engine_preset, iso_sectors = (preset, None) if use_bdr else _engine_preset(preset)  # leaves the disc ID strip free
    cmd = [] if use_bdr else ["holostudio3d", "tilt-image", "--out", str(out_iso), "--preset", engine_preset]
    pictures: list[tuple[int, Path]] = []
    for idx, (up, smp_path) in enumerate(zip(uploads, resolved_samples), start=1):
        if up and up.filename:
            p = await save_upload(up, up_dir, f"img{idx}")
            pictures.append((idx, p))
        elif smp_path:
            p = up_dir / f"img{idx}{smp_path.suffix.lower()}"
            shutil.copy2(smp_path, p)
            pictures.append((idx, p))
    aspects = [_viewed_aspect(p) for _, p in pictures]
    await _bd_film_ready(preset, mixtape_enabled)
    mix_spec = _prepare_mixtape_splice_spec(out_dir, out_iso, preset, slug, form_enabled=True) if mixtape_enabled else None
    space, picture_fit = _mixtape_space(mix_spec), None
    asked = {"width": width, "move_x": move_x, "move_y": move_y}  # what the project keeps
    if space:
        fitted = parallax.fit_placed(space, width, move_x, 41.0 + move_y, rotate, aspects, max_width=TILT_MAX_WIDTH_MM)
        width, move_x, cy = _fitted_or_400(fitted, space, mix_spec)
        move_y = round(cy - 41.0, 2)
        picture_fit = _picture_fit(asked, {"width": width, "move_x": move_x, "move_y": move_y}, space)
    slots = [idx for idx, _ in pictures]
    placed_paths = [
        _place_tilt_image(p, width, move_x, move_y, dest_dir=up_dir, out_stem=f"img{idx}", rotate_deg=rotate) for idx, p in pictures
    ]
    if parallax_axis == "vertical":
        # The placed 120 mm canvas is what the user sees on the turned disc: turn it whole.
        try:
            turned = await asyncio.to_thread(parallax.turn_all, placed_paths, up_dir / "turned", "img")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not turn the pictures for vertical parallax: {exc}")
        placed_paths = parallax.tilt_order(turned)
    if not use_bdr:
        for idx, p in zip(slots, placed_paths):
            cmd += [f"--image{idx}", str(p)]
        if grating_list:
            cmd += ["--gratings", grating_list]
        if thresh_val is not None:
            cmd += ["--threshold", str(thresh_val)]

    tilt_meta: dict[str, Any] = {
        "kind": "tilt-image",
        "name": slug,
        "preset": preset,
        "media_type": "bdr" if use_bdr else "dvd",
        "parallax_axis": parallax_axis,
    }
    primary_tilt_lib_id = slot_lib_ids[0] or None
    if primary_tilt_lib_id:
        tilt_meta["library_item_id"] = primary_tilt_lib_id
        try:
            tilt_meta["library_item_name"] = _load_library_meta(primary_tilt_lib_id).get("name", "")
        except Exception:
            pass
    if any(slot_lib_ids):
        tilt_meta["library_item_ids"] = list(slot_lib_ids)
    reaches = [_tilt_reach(width, move_x, move_y, rotate, a) for a in aspects]
    reach = (min(n for n, _ in reaches), max(f for _, f in reaches))
    tilt_meta["picture"] = _picture_record(_picture_beside_data(reach, space, mix_spec))
    if picture_fit:
        tilt_meta["picture_fit"] = picture_fit
    if use_bdr:
        tilt_meta["bdr_layout"] = BDR_LAYOUT
    (out_dir / "meta.json").write_text(
        json.dumps(tilt_meta, indent=2),
        encoding="utf-8",
    )
    tilt_project: dict[str, Any] = {
        "schema_version": PROJECTS_SCHEMA_VERSION,
        "name": slug,
        "kind": "tilt",
        "mode": "tilt",
        "preset": preset,
        "library_item_id": primary_tilt_lib_id,
        "library_item_name": tilt_meta.get("library_item_name") or None,
        "params": {
            "preset": preset,
            **asked,
            "rotate": rotate,
            "parallax_axis": parallax_axis,
            "gratings": gratings or "",
            "threshold": threshold or "",
            "bdr_dark_carrier": bdr_dark_carrier,
            "bdr_band_mode": bdr_band_mode,
            "sample_image1": sample_image1 or "",
            "sample_image2": sample_image2 or "",
            "sample_image3": sample_image3 or "",
            "sample_image4": sample_image4 or "",
            "mixtape_enabled": bool(mixtape_enabled),
            **{f"library_item_id_{n}": lid for n, lid in enumerate(slot_lib_ids, start=1)},
        },
        "last_output_id": out_dir.name,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    (out_dir / "project.json").write_text(json.dumps(tilt_project, indent=2), encoding="utf-8")
    tilt_job_meta: dict[str, Any] = {"output_dir": out_dir.name, "iso": str(out_iso), "media_type": "bdr" if use_bdr else "dvd", "iso_sectors": iso_sectors}
    if project_id.strip():
        tilt_job_meta["project_id"] = project_id.strip()
    if parallax_axis == "vertical":
        tilt_job_meta["vertical_parallax"] = {"kind": "tilt"}
    if use_bdr and image_count > 1:
        tilt_job_meta["bdr_note"] = BDR_UNTESTED
    if picture_fit:
        tilt_job_meta["picture_fit"] = picture_fit
    if mix_spec:
        tilt_job_meta["mixtape_splice"] = mix_spec
    py_task = None
    if use_bdr:
        force_full_bdr = _mixtape_needs_full_bdr(mix_spec)

        def _bdr_tilt_task(emit_fn: Any, cancel_fn: Any) -> None:
            if grating_list:
                emit_fn("[bdr] Not used on BD-R (DVD only): grating list")
            build_bdr_tilt_iso(
                out_iso,
                placed_paths,
                preset_id=preset,
                presets_dir=PRESETS_DIR,
                volume_id=slug,
                threshold=thresh_val,
                dark_carrier_id=bdr_dark_carrier,
                band_mode=bdr_band_mode,
                force_full=force_full_bdr,
                emit=emit_fn,
                cancel_check=cancel_fn,
            )

        py_task = _bdr_tilt_task
    job = start_job(
        "generate-tilt",
        f"Build {'BD-R 25GB ' if use_bdr else ''}tilt-image{_mixtape_title(mix_spec)} ISO: {slug}",
        cmd,
        out_dir,
        uses_drive=False,
        meta=tilt_job_meta,
        py_task=py_task,
    )
    return job.to_dict()


# Test disc pattern -> (holostudio3d command, also the default name and output kind; words for the job title)
TEST_DISC_PATTERNS = {
    "rainbow": ("diffraction-test", "rainbow diffraction"),
    "track-alignment": ("track-alignment-test", "track alignment"),
    "direction-test": ("direction-test", "direction"),
}


@app.post("/api/generate/diffraction-test")
@_drop_output_on_error
async def generate_diffraction_test(
    name: str = Form(""),
    preset: str = Form(""),
    off_calibration: bool = Form(False),
    bdr_band_mode: str = Form("compact"),
    pattern: str = Form("rainbow"),
) -> dict[str, Any]:
    preset = _build_preset(preset, off_calibration)
    refuse_2d_only(media_kinds.preset_media(preset, PRESETS_DIR), "test disc")
    if pattern not in TEST_DISC_PATTERNS:
        raise HTTPException(status_code=400, detail=f"Unknown test disc pattern: {pattern}. Use one of: {', '.join(TEST_DISC_PATTERNS)}.")
    command, what = TEST_DISC_PATTERNS[pattern]
    if is_bdr_preset(preset, PRESETS_DIR):
        _, _, bdr_band_mode = _check_bdr_choices("11", "aa", bdr_band_mode)
    if pattern != "rainbow" and is_bdr_preset(preset, PRESETS_DIR):
        raise HTTPException(status_code=400, detail=f"The {what.title()} Test is for DVD-R only. Pick a DVD preset.")
    check_generation_limits("bdr" if is_bdr_preset(preset, PRESETS_DIR) else "dvd")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = _ensure_unique_project_slug(name, command)
    out_dir = _claim_output_dir(OUTPUTS_DIR / f"{stamp}_{slug}")
    out_iso = out_dir / f"{slug}.iso"
    use_bdr = is_bdr_preset(preset, PRESETS_DIR)
    engine_preset, iso_sectors = (preset, None) if use_bdr else _engine_preset(preset)  # leaves the disc ID strip free
    cmd = [] if use_bdr else ["holostudio3d", command, "--out", str(out_iso), "--preset", engine_preset]
    (out_dir / "meta.json").write_text(
        json.dumps({"kind": command, "name": slug, "preset": preset, "media_type": "bdr" if use_bdr else "dvd",
                    **({"bdr_layout": BDR_LAYOUT} if use_bdr else {})}, indent=2),
        encoding="utf-8",
    )
    py_task = None
    if use_bdr:
        def _bdr_cal_task(emit_fn: Any, cancel_fn: Any) -> None:
            build_bdr_calibration_iso(
                out_iso,
                preset_id=preset,
                presets_dir=PRESETS_DIR,
                volume_id=slug,
                band_mode=bdr_band_mode,
                emit=emit_fn,
                cancel_check=cancel_fn,
            )
        py_task = _bdr_cal_task
    job = start_job(
        "generate-test",
        f"Build {'BD-R 25GB 7-band TIR' if use_bdr else what} test ISO: {slug}",
        cmd,
        out_dir,
        uses_drive=False,
        meta={"output_dir": out_dir.name, "iso": str(out_iso), "media_type": "bdr" if use_bdr else "dvd", "iso_sectors": iso_sectors},
        py_task=py_task,
    )
    return job.to_dict()


@app.post("/api/generate/art2d")
@_drop_output_on_error
async def generate_art2d(
    project_id: str = Form(""),  # the saved project the settings were loaded from, if any (links the new ISO to it)
    name: str = Form("disc-art"),
    preset: str = Form(""),
    off_calibration: bool = Form(False),
    image_file: Optional[UploadFile] = File(default=None),
    sample_image: Optional[str] = Form(default=None),
    library_item_id: Optional[str] = Form(default=None),
    mixtape_enabled: bool = Form(False),
    bdr_carrier: str = Form("11"),
    bdr_dark_carrier: str = Form("aa"),
    bdr_band_mode: str = Form("compact"),
    width: Optional[float] = Form(None),  # left out: the disc's full size (116 mm DVD/BD-R; the data ring of a CD)
    move_x: float = Form(0.0),
    move_y: float = Form(0.0),
    rotate: float = Form(0.0),
    repeat: str = Form("none"),
    repeat_count: int = Form(6),
    repeat_gap: float = Form(0.0),
    fit_ring: bool = Form(False),  # the largest size that fits whole between hub and rim; sets width, the moves and rotate
    shades: bool = Form(False),  # DVD only: dither greys (the BD-R encoder always renders them)
) -> dict[str, Any]:
    preset = _build_preset(preset, off_calibration)
    repeat = repeat.strip() or "none"
    if repeat not in art_layout.REPEATS:
        raise HTTPException(status_code=400, detail=f"repeat must be one of: {', '.join(art_layout.REPEATS)}")
    limits = gen_limits.LIMITS
    _check_numbers(
        ("width", width, limits["art_width"]), ("move_x", move_x, limits["move"]), ("move_y", move_y, limits["move"]),
        ("rotate", rotate, limits["rotate"]), ("repeat_count", repeat_count, limits["repeat_count"]),
        ("repeat_gap", repeat_gap, limits["repeat_gap"]),
    )
    if is_bdr_preset(preset, PRESETS_DIR):
        bdr_carrier, bdr_dark_carrier, bdr_band_mode = _check_bdr_choices(bdr_carrier, bdr_dark_carrier, bdr_band_mode)
    smp_path: Optional[Path] = None
    if not (image_file and image_file.filename):
        if sample_image and sample_image.strip():
            smp_path = _resolve_sample(sample_image.strip(), SAMPLE_IMAGE_EXTS)
        elif library_item_id:
            lib_meta, asset_p, _ = _resolve_library_asset(library_item_id)
            if lib_meta.get("kind") not in ("image", "video"):
                raise HTTPException(status_code=400, detail="Selected library item is not an image.")
            smp_path = asset_p
        else:
            raise HTTPException(status_code=400, detail="Upload an image, pick a built-in sample, or load from Asset Library")

    use_cd = media_kinds.preset_media(preset, PRESETS_DIR) == "cd"
    cd_plan = _cd_build_plan(preset) if use_cd else None  # before anything is saved: a preset that cannot build is a 4xx here
    if use_cd and width is not None and width > cd_build.CD_CANVAS_MM:
        raise HTTPException(
            status_code=400,
            detail=f"width must be at most {cd_build.CD_CANVAS_MM:g} mm on a CD: the picture canvas is {cd_build.CD_CANVAS_MM:g} mm wide (got {width:g}).",
        )
    if width is None:
        width = cd_build.cd_default_width_mm(cd_plan["geo"]["r1"]) if cd_plan else art_layout.DEFAULT_WIDTH_MM
    check_generation_limits("cd" if use_cd else "bdr" if is_bdr_preset(preset, PRESETS_DIR) else "dvd")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = _ensure_unique_project_slug(name, "disc-art")
    out_dir = _claim_output_dir(OUTPUTS_DIR / f"{stamp}_{slug}")
    up_dir = UPLOADS_DIR / f"{stamp}_{slug}"
    up_dir.mkdir(parents=True, exist_ok=True)
    _drop_on_error(up_dir)
    if image_file and image_file.filename:
        img_p = await save_upload(image_file, up_dir, "art")
    else:
        assert smp_path is not None
        img_p = up_dir / f"art{smp_path.suffix.lower()}"
        shutil.copy2(smp_path, img_p)
    if img_p.name == "art-disc.png":  # an upload called disc.png: the laid-out picture below would replace it
        img_p = img_p.rename(up_dir / "art-picture.png")
    out_iso = out_dir / f"{slug}.iso"

    if fit_ring:
        try:
            ring_w, ring_h, move_y = parallax.ring_box(parallax.viewed_aspect(img_p))
        except (OSError, ValueError) as exc:
            print(f"[error] Could not read the picture: {exc}", flush=True)
            raise HTTPException(status_code=400, detail="Could not read the picture. Save it as PNG or JPG and pick it again.")
        width, move_x, move_y, rotate = math.floor(max(ring_w, ring_h) * 100) / 100, 0.0, round(move_y, 2), 0.0
    use_bdr = is_bdr_preset(preset, PRESETS_DIR)
    await _bd_film_ready(preset, mixtape_enabled)
    mix_spec = _prepare_mixtape_splice_spec(out_dir, out_iso, preset, slug, form_enabled=True) if mixtape_enabled else None
    space, picture_fit, drawn_gap = _mixtape_space(mix_spec), None, repeat_gap
    asked = {"width": width, "move_x": move_x, "move_y": move_y}  # what the project keeps
    if space:
        fitted = parallax.fit_placed(space, width, move_x, move_y, rotate, [_viewed_aspect(img_p)], cover=repeat == "grid")
        drawn_width, move_x, move_y = _fitted_or_400(fitted, space, mix_spec)
        drawn_gap, width = repeat_gap * drawn_width / width, drawn_width
        picture_fit = _picture_fit(asked, {"width": width, "move_x": move_x, "move_y": move_y}, space)
        if repeat != "grid":
            _picture_beside_data(parallax.placed_reach(width, move_x, move_y, rotate, _viewed_aspect(img_p)), space, mix_spec)
    # The encoder maps a square picture onto the disc: draw the layout into one, as the preview shows it.
    disc_img = img_p
    try:
        if use_cd or use_bdr or shades or not art_layout.is_untouched(img_p, width, move_x, move_y, rotate, repeat):
            canvas_mm = cd_build.CD_CANVAS_MM if use_cd else 120.0 if use_bdr else 2 * dvd_geometry(preset, PRESETS_DIR)["outerRadiusMm"]
            disc_img = await asyncio.to_thread(
                art_layout.compose, img_p, up_dir / "art-disc.png", canvas_mm=canvas_mm, width=width,
                move_x=move_x, move_y=move_y, rotate=rotate, repeat=repeat, count=repeat_count, gap=drawn_gap,
                shades=shades and not use_bdr and not use_cd,  # CD takes the greys as 4 tone levels
            )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Could not lay out the picture: {exc}")
    media_type = "cd" if use_cd else "bdr" if use_bdr else "dvd"
    cd_extra: dict[str, Any] = {}
    if use_cd:
        assert cd_plan is not None
        cd_plan, cd_data, cd_position, cd_extra = _cd_prepare(preset, out_dir, up_dir, mix_spec, slug)
        cd_label = sanitize_volume_label(mix_spec["volume_label"] if mix_spec else slug, default="HOLOBURN")  # as _cd_prepare: the Mixtape's label names the disc
        cmd = cd_build.cd_generate_argv(
            disc_img, out_iso, cd_plan["geo"], data_dir=cd_data, file_position=cd_position,
            volume_label=cd_label, tone_levels=4 if shades else 2, sectors=cd_plan["sectors"],
        )
        cd_job = _cd_job_meta(cd_plan, preset, disc_img, cd_data, cd_position, cd_label, 4 if shades else 2)
    else:
        cmd = [] if use_bdr else _art2d_solve_cmd(disc_img, out_iso, preset)
    art_meta: dict[str, Any] = {
        "kind": "art-2d",
        "name": slug,
        "preset": preset,
        "media_type": media_type,
        **cd_extra,
    }
    if use_cd:
        art_meta.update(engine="cd-generate", iso_sectors=cd_plan["sectors"] if cd_plan else None, cd_tone_levels=4 if shades else 2)
        _save_cd_source(out_dir, disc_img)  # a Mixtape added later rebuilds the disc from this picture
    if picture_fit:
        art_meta["picture_fit"] = picture_fit
    if library_item_id:
        art_meta["library_item_id"] = library_item_id
        try:
            art_meta["library_item_name"] = _load_library_meta(library_item_id).get("name", "")
        except Exception:
            pass
    if use_bdr:
        art_meta["bdr_layout"] = BDR_LAYOUT
    (out_dir / "meta.json").write_text(
        json.dumps(art_meta, indent=2),
        encoding="utf-8",
    )
    art_project: dict[str, Any] = {
        "schema_version": PROJECTS_SCHEMA_VERSION,
        "name": slug,
        "kind": "art2d",
        "mode": "art2d",
        "preset": preset,
        "library_item_id": library_item_id or None,
        "library_item_name": art_meta.get("library_item_name") or None,
        "params": {
            "preset": preset,
            "sample_image": sample_image or "",
            "bdr_carrier": bdr_carrier,
            "bdr_dark_carrier": bdr_dark_carrier,
            "bdr_band_mode": bdr_band_mode,
            **asked,
            "rotate": rotate,
            "repeat": repeat,
            "repeat_count": repeat_count,
            "repeat_gap": repeat_gap,
            "shades": shades,
            "mixtape_enabled": bool(mixtape_enabled),
        },
        "last_output_id": out_dir.name,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    (out_dir / "project.json").write_text(json.dumps(art_project, indent=2), encoding="utf-8")
    art_job_meta: dict[str, Any] = {
        "output_dir": out_dir.name, "iso": str(out_iso), "media_type": media_type,
        "iso_sectors": cd_plan["sectors"] if cd_plan else None if use_bdr else full_image_sectors(preset, PRESETS_DIR),  # the picture stops DISC_ID_SECTORS before it
    }
    if project_id.strip():
        art_job_meta["project_id"] = project_id.strip()
    if use_cd:
        art_job_meta.update(cd_job)
    if picture_fit:
        art_job_meta["picture_fit"] = picture_fit
    if mix_spec and not use_cd:  # a CD takes its Mixtape as the data folder of the build
        art_job_meta["mixtape_splice"] = mix_spec
    py_task = None
    if use_bdr:
        force_full_bdr = _mixtape_needs_full_bdr(mix_spec)

        def _bdr_art_task(emit_fn: Any, cancel_fn: Any) -> None:
            build_bdr_art2d_iso(
                out_iso,
                disc_img,
                preset_id=preset,
                presets_dir=PRESETS_DIR,
                volume_id=slug,
                carrier_id=bdr_carrier,
                dark_carrier_id=bdr_dark_carrier,
                band_mode=bdr_band_mode,
                force_full=force_full_bdr,
                emit=emit_fn,
                cancel_check=cancel_fn,
            )

        py_task = _bdr_art_task
    job = start_job(
        "generate-2d",
        f"Build {'CD ' if use_cd else 'BD-R 25GB ' if use_bdr else '2D DVD '}art{_mixtape_title(mix_spec)} ISO: {slug}",
        cmd,
        out_dir,
        uses_drive=False,
        meta=art_job_meta,
        py_task=py_task,
    )
    return job.to_dict()




def _cd_build_plan(preset: str) -> dict[str, Any]:
    """What a CD build needs from a CD preset: its geometry and N, the sector count to build (the preset's, capped at
    the batch's blank by a few sectors; a bigger gap is a 409, so an image that will not fit is never built)."""
    entry = media_kinds.cd_preset_entry(preset, PRESETS_DIR)
    geo = media_kinds.cd_entry_geometry(entry) if entry else None
    if not geo or not geo["sectors"] or not 0 < geo["r0"] < geo["r1"]:
        raise HTTPException(status_code=400, detail=f"{preset} is not a CD preset the app can read (it needs radii and a sector count).")
    cap = _load_batch().get("capacity_sectors")
    try:
        n = cd_build.cd_build_sectors(int(geo["sectors"]), cap if isinstance(cap, int) else None, preset)
    except cd_build.CdCapacityMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"geo": geo, "sectors": n, "capacity_sectors": cap if isinstance(cap, int) and cap > 0 else None}


def _mixtape_missing(name: Any) -> str:
    return f"'{name}' was removed from the Mixtape before the disc was written, so the disc was not built. Start again."


def _stage_cd_data_dir(dest: Path, spec: Optional[dict[str, Any]], volume_label: str) -> int:
    """The folder `cd-generate --data-dir` writes into the ring: the staged Mixtape files (hard links, else copies),
    its playlist and viewing guide. Without a Mixtape the folder is empty (the engine writes CD audio without one).
    Returns the number of files."""
    dest.mkdir(parents=True, exist_ok=True)
    if not spec:
        return 0
    count = 0
    names: list[str] = []
    used: dict[str, set[str]] = {}  # folder from the root -> lower case names taken in it
    files = spec.get("files") or []
    places, renamed = cd_tree_names(files, used)  # the tree's folders first, so their names are kept
    for place in places:
        if place:
            (dest / place[0]).mkdir(parents=True, exist_ok=True)
    spec["renamed"] = renamed

    def new_target(folder: str, name: str) -> Path:
        """A path that nothing is at yet: a staged file is a hard link to its original, so writing onto it destroys that."""
        folder = next((p.name for p in dest.iterdir() if p.name.lower() == folder.lower()), folder)
        d = dest / folder
        d.mkdir(parents=True, exist_ok=True)
        taken = used.setdefault(folder, set())
        taken.update(p.name.lower() for p in d.iterdir())
        return d / _sanitize_joliet_name(name, used=taken)

    # Files without a path take their names first, then the tree's, as on a DVD.
    for f, place in sorted(zip(files, places), key=lambda fp: fp[1] is not None):
        src = Path(f["source_path"])
        if not src.is_file():
            raise HTTPException(status_code=409, detail=_mixtape_missing(f.get("name")))
        target = dest / place[0] / place[1] if place else new_target(f["folder"], f["name"])
        try:
            os.link(src, target)
        except FileExistsError:
            raise
        except OSError:
            shutil.copy2(src, target)
        count += 1
        if not place and f["folder"] == "Audio" and mixtape_media.is_mp3(target.name):
            names.append(target.name)
    tracks = sorted(names, key=album_files.natural_key)
    playlist = bool(spec.get("include_playlist")) and len(tracks) >= 2 and "playlist.m3u" not in used.get("Audio", set())
    if playlist:
        new_target("Audio", "playlist.m3u").write_bytes(mixtape_media.build_playlist(tracks).encode("utf-8"))
        count += 1
    if spec.get("include_guide"):
        key_text = ""
        keys = list(Path(spec["out_dir"]).glob("*-key.txt"))
        if keys:
            try:
                key_text = keys[0].read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        guide = build_default_guide_text(volume_label=volume_label, zone=spec["zone"], key_text=key_text, hologram_name=spec.get("hologram_name", ""))
        if len(tracks) >= 2:
            guide += b"\r\n" + mixtape_media.build_track_listing(tracks, playlist=playlist).encode("utf-8")
        new_target("Extras", "HOLOGRAM-GUIDE.txt").write_bytes(guide)
        count += 1
    return count


def _cd_mixtape_summary(spec: dict[str, Any], plan: dict[str, Any], files: int) -> dict[str, Any]:
    """The `mixtape` block of meta.json / project.json for a CD (the splice writes the same for DVD)."""
    geo = plan["geo"]
    layout = compute_mixtape_layout(
        spec["files"], preset=spec["preset"], zone=spec["zone"], include_guide=bool(spec["include_guide"]),
        presets_dir=PRESETS_DIR, iso_total_sectors=plan["sectors"],
        outer_max_mb=spec.get("outer_max_mb", 0.0), inner_max_mb=spec.get("inner_max_mb", 0.0),
    )
    band = cd_build.data_band_mm(
        spec["zone"], geo["r0"], geo["r1"], plan["sectors"],
        meta_sectors=layout["metadata_sectors"], data_sectors=layout["data_sectors"],
    )
    return {
        "volume_label": spec["volume_label"], "zone": spec["zone"], "file_count": files,
        "data_bytes": layout["effective_data_bytes"], "data_band_mm": list(band), "holo_band_mm": [], "verified": False,
        **({"renamed": spec["renamed"]} if spec.get("renamed") else {}),
    }


def _cd_job_meta(plan: dict[str, Any], preset: str, image: Path, data_dir: Path, position: str, label: str, levels: int) -> dict[str, Any]:
    """What the preview step needs after the build (kept in the job's meta, not in meta.json)."""
    return {"cd": {
        "preset": preset, "sectors": plan["sectors"], "geo": plan["geo"], "image": str(image), "data_dir": str(data_dir),
        "position": position, "label": label, "levels": levels,
        **({"audio_cd": plan["audio_cd"]} if plan.get("audio_cd") else {}),
    }}


def _stage_cd_songs(dest: Path, spec: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """What _finish_audio_cd needs. The songs are hard links (else copies) in `dest`, so changing the Mixtape while the
    disc is built does not change it."""
    dest.mkdir(parents=True, exist_ok=True)
    songs = []
    for i, f in enumerate(spec["files"], 1):
        src, target = Path(f["source_path"]), dest / f"{i:02d}{Path(f['name']).suffix.lower()}"
        if not src.is_file():
            raise HTTPException(status_code=409, detail=_mixtape_missing(f["name"]))
        try:
            os.link(src, target)
        except OSError:
            shutil.copy2(src, target)
        songs.append(str(target))
    return {"dir": str(dest), "songs": songs, "names": [f["name"] for f in spec["files"]], "album": spec["album"], "artist": spec["artist"],
            "capacity_sectors": plan["capacity_sectors"], "picture_from_mm": spec["bands"][0]["r1_mm"]}


def _finish_audio_cd(job: "Job", emit: Any) -> None:
    """After a CD build for CD players: convert the songs and cut the picture track (audio_cd.make_audio_cd). A failure
    fails the job, as a failed Mixtape splice does."""
    cd = (job.meta or {}).get("cd")
    info = cd.get("audio_cd") if isinstance(cd, dict) else None
    if not info:
        return
    try:
        if job.status == "cancelled":
            return
        iso = Path(job.meta["iso"])
        marker = audio_cd.make_audio_cd(
            iso.parent, iso, [Path(s) for s in info["songs"]], cd["geo"], names=info["names"], album=info["album"], artist=info["artist"],
            capacity_sectors=info["capacity_sectors"], cancel=lambda: job.status == "cancelled", emit=emit,
        )
        if marker["picture_from_mm"] > info["picture_from_mm"]:
            emit("[warning] The songs are longer than their files said, so the inner edge of the picture may be cut off.")
        emit(f"[audio-cd] Ready: {len(marker['tracks'])} songs, {marker['minutes']:.1f} min, the picture starts at {marker['picture_from_mm']:.1f} mm.")
    finally:
        shutil.rmtree(info["dir"], ignore_errors=True)


def _refresh_cd_mixtape_band(job: "Job") -> None:
    """After a CD build with a Mixtape: replace the pre-build estimate of `data_band_mm` (mixtape.json and the `mixtape`
    block of meta.json / project.json) with the ring the engine really used, read from the sidecar `<iso>.json`
    (cd-support.md section 2.4). No sidecar, or one without the drawing range: the estimate stays."""
    info = (job.meta or {}).get("cd")
    iso = (job.meta or {}).get("iso")
    if not isinstance(info, dict) or not iso or job.status == "cancelled":
        return
    out_dir = Path(iso).parent
    mix_file = out_dir / "mixtape.json"
    if not mix_file.is_file():
        return
    try:
        side = json.loads(Path(str(iso) + ".json").read_text(encoding="utf-8"))
        mix = json.loads(mix_file.read_text(encoding="utf-8"))
        geo, n = info["geo"], int(info["sectors"])
        zone = str(mix.get("zone") or info.get("position") or "inner")
        start, end = side.get("drawingStartLba"), side.get("drawingEndLbaExclusive")
        if not isinstance(start, int) or not isinstance(end, int) or isinstance(start, bool) or isinstance(end, bool):
            return
        band = list(cd_build.data_band_mm(zone, geo["r0"], geo["r1"], n, drawing_start_lba=start, drawing_end_lba=end))
    except (OSError, ValueError, KeyError, TypeError):
        return
    for name, key in (("mixtape.json", None), ("meta.json", "mixtape"), ("project.json", "mixtape")):
        path = out_dir / name
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            block = doc if key is None else doc.get(key)
            if not isinstance(block, dict) or "data_band_mm" not in block:
                continue
            block["data_band_mm"] = band
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except (OSError, ValueError):
            continue


def _render_cd_preview(job: "Job") -> None:
    """After a CD build: draw the finished image (`cd-preview-track` -> preview.png), and, when the batch's measured
    preset is another CD preset, the picture as that disc will really show it (`cd-preview-warp` ->
    preview-measured.png). A preview that fails is a warning: the ISO itself is fine."""
    info = (job.meta or {}).get("cd")
    iso = (job.meta or {}).get("iso")
    if not isinstance(info, dict) or not iso or job.status == "cancelled" or not Path(iso).is_file():
        return
    out_dir = Path(iso).parent
    geo, n = info["geo"], int(info["sectors"])

    def run(argv: list[str], label: str) -> None:
        try:
            res = subprocess.run(argv, capture_output=True, text=True, timeout=300, cwd=str(out_dir))
            if res.returncode != 0:
                job.emit(f"[warning] {label} preview failed: {(res.stdout + res.stderr).strip()[-300:]}")
        except (OSError, subprocess.SubprocessError) as exc:
            job.emit(f"[warning] {label} preview failed: {exc}")

    run(cd_build.cd_preview_track_argv(Path(iso), out_dir / "preview.png", geo, n), "disc")
    measured = calibrated_preset()
    entry = media_kinds.cd_preset_entry(measured, PRESETS_DIR) if measured and measured != info["preset"] else None
    if entry is not None:
        run(cd_build.cd_preview_warp_argv(
            Path(info["image"]), out_dir / "preview-measured.png", geo, media_kinds.cd_entry_geometry(entry), n,
            data_dir=Path(info["data_dir"]), file_position=info["position"], volume_label=info["label"], tone_levels=int(info["levels"]),
        ), "measured")


def _cd_prepare(
    preset: str, out_dir: Path, up_dir: Path, mix_spec: Optional[dict[str, Any]], slug: str,
) -> tuple[dict[str, Any], Path, str, dict[str, Any]]:
    """Everything a CD job needs besides the picture: the plan, the data folder, the ring side and the meta fields."""
    plan = _cd_build_plan(preset)
    data_dir = up_dir / "cd-data"
    if mix_spec and mix_spec.get("cd_player"):  # music tracks come after the build; the image itself holds no files
        plan["audio_cd"] = _stage_cd_songs(up_dir / "cd-songs", mix_spec, plan)
        mix_spec = None
    label = sanitize_volume_label(mix_spec["volume_label"] if mix_spec else slug, default="HOLOBURN")
    files = _stage_cd_data_dir(data_dir, mix_spec, label)
    position = str(mix_spec["zone"]) if mix_spec else "inner"
    extra: dict[str, Any] = {}
    if mix_spec:
        summary = _cd_mixtape_summary(mix_spec, plan, files)
        extra["mixtape"] = summary
        (out_dir / "mixtape.json").write_text(json.dumps(dict(summary, preset=preset), indent=2), encoding="utf-8")
    return plan, data_dir, position, extra


CD_SOURCE_DIR = "cd-source"  # in an output folder: the picture a CD image was built from (a subfolder, so it is no preview)


def _save_cd_source(out_dir: Path, picture: Path) -> None:
    """Keep the disc-sized picture a CD was built from, so a Mixtape added later builds the same picture again."""
    try:
        (out_dir / CD_SOURCE_DIR).mkdir(parents=True, exist_ok=True)
        shutil.copy2(picture, out_dir / CD_SOURCE_DIR / "picture.png")
    except OSError:
        pass  # without it a later Mixtape is refused with a clear reason (_cd_rebuild_picture)


def _cd_rebuild_picture(out_dir: Path, meta: dict[str, Any]) -> Path:
    """The disc picture to build a CD output again: the one saved with it, a Zoetrope's disc PNG, or (older outputs) the
    composed picture still in the upload folder of that build. 409 when none is left."""
    candidates = [out_dir / CD_SOURCE_DIR / "picture.png", *sorted(out_dir.glob("*-zoetrope.png")), UPLOADS_DIR / out_dir.name / "art-disc.png"]
    for p in candidates:
        if p.is_file():
            return p
    raise HTTPException(
        status_code=409,
        detail="This CD image's picture is no longer stored, so a Mixtape cannot be added to it. Build the disc again with Mixtape turned on (Rebuild from its project).",
    )


def _start_cd_mixtape_rebuild(
    spec: dict[str, Any], src_iso: Path, src_meta: dict[str, Any], target_dir: Path, target_iso: Path, in_place: bool,
) -> dict[str, Any]:
    """Add the staged Mixtape to a CD output: build the same picture again with the files as the data folder
    (cd-support.md 2.1; the engine owns a CD's filesystem, so it cannot be spliced). Same preset, same sector count rules
    and 16-sector ID reserve as a first build. In place, the new image is written as `<iso>.part` and replaces the ISO
    only when it is built and stamped (_finish_cd_mixtape_rebuild); it keeps the disc ID. A copy is a new output."""
    preset = str(spec["preset"])
    plan = _cd_build_plan(preset)
    picture = _cd_rebuild_picture(src_iso.parent, src_meta)
    levels = 4 if int(src_meta.get("cd_tone_levels") or 0) == 4 else 2
    try:
        ensure_room_for_copy(int(plan["sectors"]) * SECTOR_SIZE, target_dir)
    except NotEnoughSpace as exc:
        raise HTTPException(status_code=507, detail=str(exc))
    data_dir = UPLOADS_DIR / target_dir.name / "cd-data"
    shutil.rmtree(data_dir, ignore_errors=True)  # an earlier build's files must not come along
    label = sanitize_volume_label(spec["volume_label"], default="HOLOBURN")
    files = _stage_cd_data_dir(data_dir, spec, label)
    summary = _cd_mixtape_summary(spec, plan, files)
    build_iso = _part_path(target_iso) if in_place else target_iso
    cmd = cd_build.cd_generate_argv(
        picture, build_iso, plan["geo"], data_dir=data_dir, file_position=spec["zone"], volume_label=label,
        tone_levels=levels, sectors=plan["sectors"],
    )
    existing = read_id_from(src_iso) if in_place and src_iso.is_file() else None
    meta: dict[str, Any] = {
        "output_dir": target_dir.name, "iso": str(build_iso), "media_type": "cd", "iso_sectors": plan["sectors"],
        "cd_mixtape": {
            "target_iso": str(target_iso), "in_place": in_place, "summary": summary, "preset": preset,
            "disc_id": existing.iso_id if existing else None,
        },
        **({} if in_place else {"source_dir": src_iso.parent.name}),
        **_cd_job_meta(plan, preset, picture, data_dir, spec["zone"], label, levels),
    }
    job = start_job(
        "mixtape-splice",
        f"Rebuild CD with Mixtape ({spec['zone']} ring): {target_iso.name}",
        cmd,
        target_dir,
        uses_drive=False,
        meta=meta,
    )
    return job.to_dict()


def _write_json_atomic(path: Path, doc: Any) -> None:
    """Write through a temp file and a rename, so a crash or a full disk leaves the old file. Keeps the file's mode,
    but settings.json, which holds API tokens, is always readable by its owner only."""
    try:
        mode: Optional[int] = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        mode = None
    if path == SETTINGS_FILE:
        mode = 0o600
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o666 if mode is None else mode), "w", encoding="utf-8") as f:
            if mode is not None:
                os.fchmod(f.fileno(), mode)
            f.write(json.dumps(doc, indent=2))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _finish_cd_mixtape_rebuild(job: "Job") -> None:
    """After `cd-generate` of a CD rebuilt with a Mixtape (job.meta["cd_mixtape"]): write the disc ID into the free tail,
    then (past this point a cancel is refused) swap the new image and its sidecar in for the old ones and write mixtape.json,
    meta.json and project.json. A failure before the swap leaves the old ISO and JSON files as they were. A no-op for other jobs."""
    info = (job.meta or {}).get("cd_mixtape")
    if not isinstance(info, dict) or job.status == "cancelled":
        return
    build, target = Path(str(job.meta["iso"])), Path(str(info["target_iso"]))
    out_dir = target.parent
    if tail_state(build) == "occupied":
        raise RuntimeError(DISC_ID_REFUSED)
    iso_id = str(info.get("disc_id") or new_disc_id())
    if not stamp_iso(build, iso_id, target.stem, warn=lambda m: job.emit(f"[warning] {m}")):
        raise RuntimeError(f"The disc ID could not be written to {build.name}.")
    with job._commit_lock:  # a cancel after this point is refused, so status and files agree
        if job.status == "cancelled":
            return
        job._committed = True
    if info.get("in_place"):
        side = build.with_name(build.name + ".json")
        os.replace(build, target)
        if side.is_file():
            os.replace(side, target.with_name(target.name + ".json"))
    job.meta["iso"] = str(target)
    summary = info["summary"]
    _write_json_atomic(out_dir / "mixtape.json", dict(summary, preset=info["preset"]))
    for name, extra in (("meta.json", {"disc_id": iso_id, "iso_sectors": job.meta["iso_sectors"], "media_type": "cd", "engine": "cd-generate"}), ("project.json", {})):
        try:
            doc = json.loads((out_dir / name).read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                _write_json_atomic(out_dir / name, {**doc, **extra, "mixtape": summary})
        except (OSError, ValueError):
            pass  # missing or unreadable: left as it is
    job.meta["disc_id"] = iso_id
    job.emit(f"[disc-id] {iso_id} in the last sectors of {target.name}")
    job.emit(f"[mixtape] {summary['file_count']} file(s) written into the {summary['zone']} ring of {target.name}")


def _art2d_solve_cmd(image: Path, out_iso: Path, preset: str) -> list[str]:
    """`disc-image-studio solve` for a DVD preset: image mapping needs explicit disc geometry."""
    try:
        from dvd_geometry import solve_geometry_args
    except ImportError:
        from app.dvd_geometry import solve_geometry_args
    try:
        geo_args = solve_geometry_args(preset, PRESETS_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return ["disc-image-studio", "solve", "--image", str(image), "--iso-output", str(out_iso), *geo_args]


ZOETROPE_MAX_FRAMES = 120  # a square frame is about 2.4 mm tall there
ANIMATION_MAX_PIXELS = 4_000_000_000  # frames x width x height of a GIF, WebP or APNG: 1900 frames of 1920 x 1080


def _engine_picture(path: Path, up_dir: Path, prefix: str) -> Path:
    """`path`, or an upright 8-bit copy in `up_dir` when the file itself is rotated by EXIF or has 16-bit greys."""
    from PIL import Image

    try:
        with Image.open(path) as im:
            if im.getexif().get(0x0112, 1) == 1 and not (im.mode.startswith("I") or im.mode == "F"):
                return path
            upright = _load_upright(im)
            if upright.mode not in ("L", "LA", "RGB", "RGBA", "P"):
                upright = upright.convert("RGB")
            up_dir.mkdir(parents=True, exist_ok=True)
            out = up_dir / f"{prefix}-upright.png"
            upright.save(out, "PNG")
            return out
    except (OSError, ValueError):
        return path  # not a still picture: the engine says what is wrong with it


def _load_upright(im: Any) -> Any:
    """A picture turned the way its EXIF orientation says, with 16-bit greys scaled to 8 bits."""
    return to_8bit(upright(im))


def _shrunk(im: Any, side: int) -> Any:
    """A copy of a picture, upright and at most `side` pixels wide and high, for work that needs no more than that."""
    from PIL import Image

    im.draft(None, (side, side))  # a JPEG is then decoded at 1/2 to 1/8 of its size
    up = _load_upright(im)
    if max(up.size) <= side:
        return up.copy()
    if up.mode in ("1", "P", "PA") or "transparency" in up.info:  # these cannot be scaled smoothly
        up = up.convert("RGBA" if "transparency" in up.info or up.mode == "PA" else "RGB")
    k = side / max(up.size)
    return up.resize((max(1, round(up.width * k)), max(1, round(up.height * k))), Image.Resampling.LANCZOS, reducing_gap=2.0)


def _zoetrope_grey(im: Any) -> Any:
    """One zoetrope frame as 2D Art would draw it: upright, transparent areas dark. A frame covers under 700 pixels of the disc picture."""
    from PIL import Image

    im = _shrunk(im, 1600)
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = Image.alpha_composite(Image.new("RGBA", im.size, (0, 0, 0, 255)), im.convert("RGBA"))
    return im.convert("L")


def _extract_zoetrope_frames(
    media_path: Optional[Path],
    frame_paths: list[Path],
    target_n: int,
) -> list[Any]:
    from PIL import Image
    import tempfile

    target_n = max(6, min(ZOETROPE_MAX_FRAMES, int(target_n)))
    pil_frames: list[Image.Image] = []

    if frame_paths:
        chosen = frame_paths
        if len(chosen) > target_n:
            idxs = [int(i * (len(chosen) - 1) / (target_n - 1)) for i in range(target_n)]
            chosen = [chosen[i] for i in idxs]
        for p in chosen:
            with Image.open(p) as im:
                pil_frames.append(_zoetrope_grey(im))
        return pil_frames

    if not media_path:
        raise HTTPException(status_code=400, detail="Upload a video (.mp4/.webm/.gif) or frame images.")

    ext = media_path.suffix.lower()
    if ext in (".gif", ".webp", ".apng"):
        with Image.open(media_path) as im:
            total = getattr(im, "n_frames", 1)
            if total * im.width * im.height > ANIMATION_MAX_PIXELS:
                raise HTTPException(status_code=400, detail=f"This animation is too big: {total} frames of {im.width} x {im.height} pixels. Make it smaller or shorter.")
            # A frame shown longer (equal pictures are saved as one) takes as many places on the ring as it lasts.
            durations = []
            for i in range(total):
                im.seek(i)
                im.load()  # WebP gives the duration only after this
                durations.append(float(im.info.get("duration") or 0))
            unit = min((d for d in durations if d > 0), default=0.0)
            slots = [i for i, d in enumerate(durations) for _ in range(min(1000, max(1, round(d / unit))) if unit else 1)]
            idxs = slots
            if len(slots) > target_n:
                idxs = [slots[int(i * (len(slots) - 1) / (target_n - 1))] for i in range(target_n)]
            for i in idxs:
                im.seek(i)
                pil_frames.append(_zoetrope_grey(im))
        return pil_frames

    # Video via ffmpeg
    with tempfile.TemporaryDirectory() as tmpd:
        out_pat = Path(tmpd) / "f_%04d.png"
        # Probe duration
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)],
            capture_output=True, text=True, timeout=15,
        )
        dur = 0.0
        try:
            dur = float((probe.stdout or "").strip() or "0")
        except Exception:
            dur = 0.0
        fps = (target_n / dur) if dur > 0.2 else 4.0
        res = subprocess.run(
            ["ffmpeg", "-y", "-i", str(media_path), "-vf", f"fps={fps:.4f}", "-frames:v", str(target_n), str(out_pat)],
            capture_output=True, text=True, timeout=60,
        )
        files = sorted(Path(tmpd).glob("f_*.png"))
        if not files:
            raise HTTPException(status_code=400, detail=f"ffmpeg failed to extract frames: {(res.stderr or '')[-200:]}")
        for f in files:
            with Image.open(f) as im:
                pil_frames.append(_shrunk(im, 1600).convert("L"))
    return pil_frames


def _zoetrope_reach(n: int, aspect: float, band: Optional[tuple[float, float]] = None) -> tuple[float, float]:
    """(nearest, farthest) mm the frames cover: the band, plus how far their outer corners stick out past it."""
    r_in, r_out = band or parallax.zoetrope_band(n, aspect) or (0.0, 0.0)  # never None without data rings
    return r_in, math.hypot(r_out, (r_out - r_in) * max(0.2, min(5.0, aspect)) / 2)


def _compose_zoetrope_disc(
    frames: list[Any],
    invert: bool = False,
    threshold: Optional[float] = 0.5,
    size: int = 1200,
    canvas_mm: float = 120.0,  # what the square spans: 120 mm for DVD/BD, 115 mm for the CD engine
    band: Optional[tuple[float, float]] = None,  # the frames' ring in mm; None: the biggest
) -> Any:
    from PIL import Image, ImageOps

    n = len(frames)
    if n < 2:
        raise HTTPException(status_code=400, detail="Need at least 2 frames for a zoetrope disc.")

    px_per_mm = size / canvas_mm
    canvas = Image.new("L", (size, size), 0)
    first = frames[0]
    aspect = max(0.2, min(5.0, first.width / float(first.height or 1)))
    r_in_mm, r_out_mm = band or parallax.zoetrope_band(n, aspect) or (0.0, 0.0)
    fh_mm = r_out_mm - r_in_mm
    r_mid_px = (r_out_mm - fh_mm / 2.0) * px_per_mm
    # No bigger floor: many or wide frames are only a few pixels tall and must not spill into their neighbours.
    arc_w_px = max(4, int(round(fh_mm * aspect * px_per_mm)))
    rad_h_px = max(4, int(round(fh_mm * px_per_mm)))

    for i, raw in enumerate(frames):
        im = ImageOps.invert(raw) if invert else raw.copy()
        if threshold is not None:
            t_val = int(max(0.0, min(1.0, float(threshold))) * 255)
            im = im.point(lambda p, tv=t_val: 255 if p >= tv else 0)
        scale = min(arc_w_px / im.width, rad_h_px / im.height)
        nw = max(2, int(round(im.width * scale)))
        nh = max(2, int(round(im.height * scale)))
        im_r = im.resize((nw, nh), Image.Resampling.LANCZOS)

        # Place on transparent/black patch and rotate around disc center
        angle_deg = -(i * 360.0 / n)
        patch = Image.new("L", (size, size), 0)
        cx = size // 2
        cy = int(round(size / 2 - r_mid_px))
        patch.paste(im_r, (cx - nw // 2, cy - nh // 2))
        rot = patch.rotate(angle_deg, resample=Image.Resampling.BILINEAR, center=(size // 2, size // 2))
        # Max-composite onto disc
        from PIL import ImageChops
        canvas = ImageChops.lighter(canvas, rot)

    return canvas


def _frame_aspect(frames: list[Any]) -> float:
    return frames[0].width / float(frames[0].height or 1)


async def _blank_threshold(request: Optional[Request]) -> bool:
    """True when the form sent an empty `threshold` (Dithered). FastAPI reads that as "not sent" (the default)."""
    return request is not None and (await request.form()).get("threshold") == ""


@app.post("/api/preview/zoetrope")
async def preview_zoetrope(
    frames: int = Form(16),
    invert: bool = Form(False),
    threshold: Optional[str] = Form(default="0.5"),
    sample_video: Optional[str] = Form(default=None),
    library_item_id: Optional[str] = Form(default=None),
    mixtape_enabled: bool = Form(False),
    media: str = Form(""),  # "cd": draw it on the CD engine's 115 mm square instead of 120 mm
    free_inner: float = Form(0.0),  # the ring in mm the Mixtape's files leave free (free_outer 0: up to the rim)
    free_outer: float = Form(0.0),
    media_file: Optional[UploadFile] = File(default=None),
    frame_files: Optional[list[UploadFile]] = File(default=None),
    request: Request = None,  # type: ignore[assignment]
) -> Any:
    import io
    import tempfile
    from fastapi.responses import Response

    thresh_val = None if await _blank_threshold(request) else _parse_opt_float(threshold, None)
    with tempfile.TemporaryDirectory() as tmpd:
        td = Path(tmpd)
        m_path: Optional[Path] = None
        f_paths: list[Path] = []
        if frame_files:
            for idx, ff in enumerate(sorted(frame_files, key=lambda x: _natural_key(x.filename or ""))):
                if ff.filename:
                    fp = td / f"img_{idx:04d}{Path(ff.filename).suffix.lower()}"
                    await _store_upload(ff, fp)
                    f_paths.append(fp)
        if not f_paths and media_file and media_file.filename:
            m_path = td / f"media{Path(media_file.filename).suffix.lower()}"
            await _store_upload(media_file, m_path)
        elif not f_paths and sample_video and sample_video.strip():
            m_path = _resolve_sample(sample_video.strip(), SAMPLE_VIDEO_EXTS)
        elif not f_paths and library_item_id and library_item_id.strip():
            lib_meta, asset_p, _ = _resolve_library_asset(library_item_id.strip())
            if lib_meta.get("kind") not in ("video", "image"):
                raise HTTPException(status_code=400, detail="Selected library item is not a video/GIF/image.")
            m_path = asset_p

        extracted = await asyncio.to_thread(_extract_zoetrope_frames, m_path, f_paths, frames)
        band = None
        if free_inner > 0 or free_outer > 0:  # too little room: the frames at their full size, and the page says why
            space = parallax.Space(free_inner, free_outer if free_outer > 0 else 58.0, 58.0)
            band = parallax.zoetrope_band(len(extracted), _frame_aspect(extracted), space)
        disc_img = await asyncio.to_thread(
            _compose_zoetrope_disc, extracted, invert=invert, threshold=thresh_val, size=600,
            canvas_mm=cd_build.CD_CANVAS_MM if media.strip().lower() == "cd" else 120.0, band=band,
        )
        buf = io.BytesIO()
        disc_img.save(buf, format="PNG")
        headers = {  # the Mixtape strip needs the frames' shape and number
            "X-Frame-Aspect": f"{_frame_aspect(extracted):.6f}",
            "X-Frame-Count": str(len(extracted)),
        }
        return Response(content=buf.getvalue(), media_type="image/png", headers=headers)


@app.post("/api/generate/zoetrope")
@_drop_output_on_error
async def generate_zoetrope(
    project_id: str = Form(""),  # the saved project the settings were loaded from, if any (links the new ISO to it)
    name: str = Form("zoetrope-disc"),
    preset: str = Form(""),
    off_calibration: bool = Form(False),
    frames: int = Form(16),
    invert: bool = Form(False),
    threshold: Optional[str] = Form(default="0.5"),
    engine: str = Form("tilt"),
    sample_video: Optional[str] = Form(default=None),
    library_item_id: Optional[str] = Form(default=None),
    mixtape_enabled: bool = Form(False),
    bdr_carrier: str = Form("11"),
    bdr_dark_carrier: str = Form("aa"),
    bdr_band_mode: str = Form("compact"),
    media_file: Optional[UploadFile] = File(default=None),
    frame_files: Optional[list[UploadFile]] = File(default=None),
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    preset = _build_preset(preset, off_calibration)
    if await _blank_threshold(request):
        threshold = ""
    thresh_val = _parse_opt_float(threshold, None)
    _check_numbers(("threshold", thresh_val, gen_limits.LIMITS["threshold"]), ("frames", frames, gen_limits.LIMITS["frames"]))
    engine = engine.strip().lower()
    _check_choices(("engine", engine, ("tilt", "art2d")))
    if is_bdr_preset(preset, PRESETS_DIR):
        bdr_carrier, bdr_dark_carrier, bdr_band_mode = _check_bdr_choices(bdr_carrier, bdr_dark_carrier, bdr_band_mode)
    has_frames =bool(frame_files and any(ff.filename for ff in frame_files))
    has_media = bool(media_file and media_file.filename)
    smp_path: Optional[Path] = None
    if not has_frames and not has_media:
        if sample_video and sample_video.strip():
            smp_path = _resolve_sample(sample_video.strip(), SAMPLE_VIDEO_EXTS)
        elif library_item_id:
            lib_meta, asset_p, _ = _resolve_library_asset(library_item_id)
            if lib_meta.get("kind") not in ("video", "image"):
                raise HTTPException(status_code=400, detail="Selected library item is not a video/GIF/image.")
            smp_path = asset_p
        else:
            raise HTTPException(status_code=400, detail="Upload a video/GIF, frame images, pick a built-in sample, or load from Asset Library")

    use_cd = media_kinds.preset_media(preset, PRESETS_DIR) == "cd"
    cd_plan = _cd_build_plan(preset) if use_cd else None  # before anything is saved
    check_generation_limits("cd" if use_cd else "bdr" if is_bdr_preset(preset, PRESETS_DIR) else "dvd")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = _ensure_unique_project_slug(name, "zoetrope")
    out_dir = _claim_output_dir(OUTPUTS_DIR / f"{stamp}_{slug}")
    up_dir = UPLOADS_DIR / f"{stamp}_{slug}"
    up_dir.mkdir(parents=True, exist_ok=True)
    _drop_on_error(up_dir)
    out_iso = out_dir / f"{slug}.iso"

    m_path: Optional[Path] = None
    f_paths: list[Path] = []
    if has_frames and frame_files:
        for idx, ff in enumerate(sorted(frame_files, key=lambda x: _natural_key(x.filename or ""))):
            if ff.filename:
                f_paths.append(await save_upload(ff, up_dir, f"f{idx:03d}"))
    elif has_media and media_file:
        m_path = await save_upload(media_file, up_dir, "media")
    elif smp_path:
        m_path = up_dir / f"sample{smp_path.suffix.lower()}"
        shutil.copy2(smp_path, m_path)

    extracted = await asyncio.to_thread(_extract_zoetrope_frames, m_path, f_paths, frames)
    canvas_mm = cd_build.CD_CANVAS_MM if use_cd else 120.0
    if not use_cd and engine == "art2d" and not is_bdr_preset(preset, PRESETS_DIR):
        try:  # the DVD 2D solver puts the square on the disc's recorded diameter, not on 120 mm
            canvas_mm = 2 * dvd_geometry(preset, PRESETS_DIR)["outerRadiusMm"]
        except ValueError:
            pass  # an unknown preset: _art2d_solve_cmd refuses it below
    await _bd_film_ready(preset, mixtape_enabled)
    mix_spec = _prepare_mixtape_splice_spec(out_dir, out_iso, preset, slug, form_enabled=True) if mixtape_enabled else None
    space, picture_fit, frame_aspect = _mixtape_space(mix_spec), None, _frame_aspect(extracted)
    band = whole = parallax.zoetrope_band(len(extracted), frame_aspect)
    if space:
        band = _fitted_or_400(parallax.zoetrope_band(len(extracted), frame_aspect, space), space, mix_spec)
        if whole and band != whole:
            picture_fit = _picture_fit({"ring_mm": _mm(whole)}, {"ring_mm": _mm(band)}, space)
    disc_img = await asyncio.to_thread(
        _compose_zoetrope_disc, extracted, invert=invert, threshold=thresh_val, size=1200, canvas_mm=canvas_mm, band=band,
    )
    disc_png = out_dir / f"{slug}-zoetrope.png"
    disc_img.save(disc_png, "PNG")

    use_bdr = is_bdr_preset(preset, PRESETS_DIR)
    iso_sectors: Optional[int] = None
    cd_extra: dict[str, Any] = {}
    if use_cd:
        assert cd_plan is not None
        cd_plan, cd_data, cd_position, cd_extra = _cd_prepare(preset, out_dir, up_dir, mix_spec, slug)
        iso_sectors = cd_plan["sectors"]
        cd_label = sanitize_volume_label(mix_spec["volume_label"] if mix_spec else slug, default="HOLOBURN")  # as _cd_prepare: the Mixtape's label names the disc
        cmd = cd_build.cd_generate_argv(
            disc_png, out_iso, cd_plan["geo"], data_dir=cd_data, file_position=cd_position,
            volume_label=cd_label, tone_levels=2, sectors=iso_sectors,
        )
        cd_job = _cd_job_meta(cd_plan, preset, disc_png, cd_data, cd_position, cd_label, 2)
    elif use_bdr:
        cmd = []
    elif engine == "art2d":
        cmd = _art2d_solve_cmd(disc_png, out_iso, preset)
        iso_sectors = full_image_sectors(preset, PRESETS_DIR)  # the picture stops DISC_ID_SECTORS before it
    else:
        engine_preset, iso_sectors = _engine_preset(preset)  # leaves the disc ID strip free
        cmd = ["holostudio3d", "tilt-image", "--out", str(out_iso), "--preset", engine_preset, "--image1", str(disc_png)]
        if thresh_val is not None:
            cmd += ["--threshold", str(thresh_val)]

    zoe_meta: dict[str, Any] = {
        "kind": "zoetrope",
        "name": slug,
        "preset": preset,
        "frames": len(extracted),
        "engine": "cd-generate" if use_cd else "bdr-17pp" if use_bdr else engine,
        "media_type": "cd" if use_cd else "bdr" if use_bdr else "dvd",
        **cd_extra,
    }
    if use_cd:
        zoe_meta["cd_tone_levels"] = 2  # the disc picture is `<slug>-zoetrope.png`, which a later Mixtape rebuild reuses
    reach = _zoetrope_reach(len(extracted), frame_aspect, band)
    zoe_meta["picture"] = _picture_record(_picture_beside_data(reach, space, mix_spec))
    if picture_fit:
        zoe_meta["picture_fit"] = picture_fit
    if library_item_id:
        zoe_meta["library_item_id"] = library_item_id
        try:
            zoe_meta["library_item_name"] = _load_library_meta(library_item_id).get("name", "")
        except Exception:
            pass
    if use_bdr:
        zoe_meta["bdr_layout"] = BDR_LAYOUT
    (out_dir / "meta.json").write_text(
        json.dumps(zoe_meta, indent=2),
        encoding="utf-8",
    )
    zoe_project: dict[str, Any] = {
        "schema_version": PROJECTS_SCHEMA_VERSION,
        "name": slug,
        "kind": "zoetrope",
        "mode": "zoetrope",
        "preset": preset,
        "library_item_id": library_item_id or None,
        "library_item_name": zoe_meta.get("library_item_name") or None,
        "params": {
            "preset": preset,
            "frames": frames,
            "engine": engine,
            "invert": invert,
            "threshold": threshold or "",
            "bdr_carrier": bdr_carrier,
            "bdr_dark_carrier": bdr_dark_carrier,
            "bdr_band_mode": bdr_band_mode,
            "sample_media": sample_video or "",
            "mixtape_enabled": bool(mixtape_enabled),
        },
        "last_output_id": out_dir.name,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    (out_dir / "project.json").write_text(json.dumps(zoe_project, indent=2), encoding="utf-8")
    zoe_job_meta: dict[str, Any] = {"output_dir": out_dir.name, "iso": str(out_iso), "media_type": "cd" if use_cd else "bdr" if use_bdr else "dvd", "iso_sectors": iso_sectors}
    if project_id.strip():
        zoe_job_meta["project_id"] = project_id.strip()
    if use_cd:
        zoe_job_meta.update(cd_job)
    if picture_fit:
        zoe_job_meta["picture_fit"] = picture_fit
    if mix_spec and not use_cd:  # a CD takes its Mixtape as the data folder of the build
        zoe_job_meta["mixtape_splice"] = mix_spec
    py_task = None
    if use_bdr:
        force_full_bdr = _mixtape_needs_full_bdr(mix_spec)

        def _bdr_zoe_task(emit_fn: Any, cancel_fn: Any) -> None:
            build_bdr_art2d_iso(
                out_iso,
                disc_png,
                preset_id=preset,
                presets_dir=PRESETS_DIR,
                volume_id=slug,
                carrier_id=bdr_carrier,
                dark_carrier_id=bdr_dark_carrier,
                band_mode=bdr_band_mode,
                force_full=force_full_bdr,
                emit=emit_fn,
                cancel_check=cancel_fn,
            )

        py_task = _bdr_zoe_task
    job = start_job(
        "generate-zoetrope",
        f"Build {'CD ' if use_cd else 'BD-R 25GB ' if use_bdr else ''}Zoetrope{_mixtape_title(mix_spec)} ISO ({len(extracted)} frames): {slug}",
        cmd,
        out_dir,
        uses_drive=False,
        meta=zoe_job_meta,
        py_task=py_task,
    )
    return job.to_dict()


# ───────────────────────── Outputs & Burning ─────────────────────────


# The reserved ids of the random-data measuring images in CALIB_DIR (not outputs): DVD/BD-R, and CD (spec cd-support §3).
CALIBRATION_RANDOM_CD = "__calibration_random_cd__"
CALIBRATION_RANDOM_BD = "__calibration_random_bd__"
CALIBRATION_RANDOM_ISOS = {"__calibration_random__": "random.iso", CALIBRATION_RANDOM_CD: "random-cd.iso", CALIBRATION_RANDOM_BD: "random-bd.iso"}
# A BD calibration image: almost the whole single-layer disc, so the BD measurement reads the spiral out to about 58 mm. It
# stays under a formatted BD-RE's default capacity (11,826,176 sectors with spare areas), so it fits every 25 GB BD-R and BD-RE.
BD_RANDOM_SECTORS = 11_800_000


def _calibration_random_id(media: Optional[str]) -> str:
    """The reserved ISO id of the random-data measuring image for a kind of disc."""
    return CALIBRATION_RANDOM_CD if media == "cd" else CALIBRATION_RANDOM_BD if media == "bdr" else "__calibration_random__"


# The drive setup's test image (docs/specs/mock-drive.md section 8, step 5): a few blank megabytes made on demand,
# only ever "burned" with the laser off (burn_iso refuses a real burn of it).
TEST_BURN_ID = "__test_burn__"
TEST_BURN_BYTES = 4 * 1024 * 1024


def _resolve_iso(item_id: str) -> Path:
    if item_id == TEST_BURN_ID:
        p = CALIB_DIR / "test-burn.iso"
        if not p.is_file() or p.stat().st_size != TEST_BURN_BYTES:
            CALIB_DIR.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_bytes(bytes(TEST_BURN_BYTES))
            tmp.replace(p)
        return p
    if item_id in CALIBRATION_RANDOM_ISOS:
        p = CALIB_DIR / CALIBRATION_RANDOM_ISOS[item_id]
        if not p.exists():
            raise HTTPException(status_code=404, detail=f"Calibration {p.name} not found")
        return p
    target_dir = (OUTPUTS_DIR / Path(item_id).name).resolve()
    if target_dir.parent != OUTPUTS_DIR.resolve() or not target_dir.is_dir():
        raise HTTPException(status_code=404, detail="Output not found")
    isos = list(target_dir.glob("*.iso"))
    if not isos:
        if _iso_was_deleted(target_dir):
            raise HTTPException(status_code=404, detail="This ISO was deleted to save space. Rebuild it from its project (Rebuild on the ISOs & Burn tab, or generate it again) before burning.")
        raise HTTPException(status_code=404, detail="No ISO found in output folder")
    if (target_dir / BUILDING).exists() and _iso_busy_job(isos[0], burns=False) is None:
        raise HTTPException(status_code=404, detail="This ISO was never finished (HoloBurn stopped while building it). Delete it and build it again.")
    return isos[0]


def _job_uses_iso(job: "Job", iso_path: Path) -> bool:
    """True when `job` targets `iso_path`: by full path (meta iso / iso_path), by its output folder
    (meta output_dir), or as the calibration random-ISO generator."""
    target = os.path.realpath(iso_path)
    meta = job.meta or {}
    for key in ("iso", "iso_path"):
        v = meta.get(key)
        if isinstance(v, str) and os.path.isabs(v) and os.path.realpath(v) == target:
            return True
    out_dir = meta.get("output_dir")
    if isinstance(out_dir, str) and out_dir:
        parent = Path(target).parent
        if parent.name == out_dir and str(parent.parent) == os.path.realpath(OUTPUTS_DIR):
            return True
    if job.kind == "calibrate-random" and target == os.path.realpath(
        CALIB_DIR / CALIBRATION_RANDOM_ISOS[_calibration_random_id(meta.get("media"))]
    ):
        return True
    return False


def _iso_busy_job(iso_path: Path, *, burns: bool) -> Optional["Job"]:
    """A queued or running job using `iso_path`: a burn of it (burns=True) or a job that writes it
    (burns=False: generators, Mixtape splices, calibrate-random). Spec: assistants.md §10.3.
    A cancelled job counts until it has really stopped."""
    for j in list(JOBS.values()):
        stopping = j.status == "cancelled" and j.started_at is not None and j.finished_at is None
        if (j.status in ("queued", "running") or stopping) and (j.kind == "burn") == burns and _job_uses_iso(j, iso_path):
            return j
    return None


def _refuse_if_iso_written(iso_path: Path) -> None:
    j = _iso_busy_job(iso_path, burns=False)
    if j is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{iso_path.name} is being written by a {j.status} {j.kind} job ({j.id}); try again after that job finishes",
            headers={"X-HoloBurn-Burn": "busy"},
        )


def _refuse_if_iso_burning(iso_path: Path) -> None:
    j = _iso_busy_job(iso_path, burns=True)
    if j is not None:
        if j.status == "cancelled":
            raise HTTPException(status_code=409, detail=f"{iso_path.name} is used by a cancelled burn ({j.id}) that is still stopping; try again in a moment")
        raise HTTPException(
            status_code=409,
            detail=f"{iso_path.name} is used by a {j.status} burn job ({j.id}); change it after the burn finishes or is cancelled",
        )


def _refuse_if_iso_copied(out_dir: Path) -> None:
    """409 while a queued or running Mixtape copy still has to read this output (the job's meta source_dir)."""
    if _output_copy_job(out_dir) is not None:
        raise HTTPException(status_code=409, detail="A copy of this disc image with a Mixtape is being made. Cancel that job or wait until it is done.")


def _output_copy_job(out_dir: Path) -> Optional["Job"]:
    # finished_at, not the status: a cancelled copy still reads its source until it has really stopped.
    return next((j for j in list(JOBS.values()) if j.finished_at is None and j.meta.get("source_dir") == out_dir.name), None)


def _output_has_lr_test_tile(out_dir: Path) -> bool:
    """True when a hologram build etched the 5-tile L/R alignment test (2 views, test tile on)."""
    try:
        proj = json.loads((out_dir / "project.json").read_text(encoding="utf-8"))
    except Exception:
        return False
    params = proj.get("params") if isinstance(proj, dict) else None
    if not isinstance(params, dict) or params.get("no_test"):
        return False
    mode = str(params.get("mode") or proj.get("mode") or "")
    if mode in ("sbs", "two"):
        return True
    if mode in ("model", "depth"):
        try:
            return int(params.get("views") or 0) == 2
        except (TypeError, ValueError):
            return False
    return False


# ───────────────────────── ISO cleanup: throw away ISOs the project can build again ─────────────────────────


def _iso_rebuild_check(out_dir: Path) -> tuple[bool, str]:
    """(True, "") when the ISO in this output folder can be built again from its project; else (False, why)."""
    return iso_cleanup.rebuild_check(
        out_dir, library_dir=LIBRARY_DIR, presets_dir=PRESETS_DIR, data_dir=DATA_DIR,
        sample_dirs=(BUILTIN_SAMPLES_DIR, SAMPLES_DIR),
    )


def _iso_in_use(iso: Path) -> bool:
    """For the clean-ups, which never ask per ISO: a job uses it, or a burn request for it waits for the owner."""
    if _output_copy_job(iso.parent) is not None or os.path.realpath(iso) in {os.path.realpath(p) for p in app.state.assistants.burns.waiting_iso_paths()}:
        return True
    return _iso_busy_job(iso, burns=True) is not None or _iso_busy_job(iso, burns=False) is not None


def _iso_was_deleted(out_dir: Path) -> bool:
    """True when the ISO of this output folder was deleted by the clean-up (its meta.json says so)."""
    try:
        return bool(json.loads((out_dir / "meta.json").read_text(encoding="utf-8")).get("iso_deleted_at"))
    except (OSError, ValueError, AttributeError):
        return False


def _iso_cleanup_scan(include_unburned: bool = False) -> dict[str, Any]:
    report = iso_cleanup.scan(
        OUTPUTS_DIR, library_dir=LIBRARY_DIR, presets_dir=PRESETS_DIR, data_dir=DATA_DIR,
        sample_dirs=(BUILTIN_SAMPLES_DIR, SAMPLES_DIR), batches=_load_batches_store()["batches"],
        is_busy=_iso_in_use, include_unburned=include_unburned, building=BUILDING,
    )
    # The Max ISO storage setting, next to what the library holds, so the answer reads "x of y GB, cleaning frees z".
    cfg = _load_settings()
    report["max_iso_storage_gb"] = float(cfg.get("max_iso_storage_gb") or 0)
    report["library_bytes"] = _library_iso_bytes()
    report["delete_iso_after_burn"] = bool(cfg.get("delete_iso_after_burn"))
    return report


def _delete_iso_keep_project(out_dir: Path, why: str) -> int:
    """Delete the ISO file(s) of an output folder and keep everything else: project, previews, key text, disc ID, history.
    The folder's meta.json records when and why, so the card can say "ISO deleted" and offer Rebuild. Returns the bytes freed.
    The caller has checked that the ISO can be rebuilt and is not in use."""
    isos = sorted(out_dir.glob("*.iso"))
    if not isos:
        return 0
    try:
        stamped = read_id_from(isos[0])
        if stamped is not None:
            _set_output_disc_id(out_dir, stamped.iso_id)  # the ID stays findable (Disc ID lookup, burn history) once the file is gone
    except Exception:
        pass
    freed = 0
    for iso in isos:
        try:
            size = iso.stat().st_size
            iso.unlink()
            freed += size
        except OSError:
            pass
    if freed:
        _set_output_meta(out_dir, iso_deleted_at=time.time(), iso_deleted_bytes=freed, iso_deleted_reason=why)
    return freed


def _maybe_delete_iso_after_burn(job: "Job") -> None:
    """Settings "Delete the ISO after a successful burn": once a real burn worked, drop the ISO if the project can build it
    again. A test, calibration or hand-made ISO (no project) is never deleted, nor is one another job still uses.
    Never fails the job."""
    if job.kind != "burn" or job.meta.get("dummy") or job.status != "done" or not job.meta.get("output_id"):
        return
    try:
        if not _load_settings().get("delete_iso_after_burn"):
            return
        out_dir = (OUTPUTS_DIR / Path(str(job.meta["output_id"])).name).resolve()
        if out_dir.parent != OUTPUTS_DIR.resolve() or not out_dir.is_dir() or (out_dir / BUILDING).exists():
            return
        isos = sorted(out_dir.glob("*.iso"))
        if not isos:
            return
        if _iso_in_use(isos[0]):
            job.emit("[iso] kept: another job or a waiting burn request still needs this ISO")
            return
        ok, why = _iso_rebuild_check(out_dir)
        if not ok:
            job.emit(f"[iso] kept: {why}")
            return
        freed = _delete_iso_keep_project(out_dir, "after-burn")
        if freed:
            job.emit(f"[iso] deleted {isos[0].name} ({freed / 1e9:.2f} GB freed) after the burn; Rebuild makes it again from the project")
    except Exception as exc:
        job.emit(f"[warning] could not delete the ISO after the burn: {exc}")


@app.get("/api/outputs")
async def list_outputs() -> dict[str, Any]:
    items = []
    random_iso = CALIB_DIR / "random.iso"
    if random_iso.exists():
        items.append(
            {
                "id": "__calibration_random__",
                "name": "Calibration Random Data Disc",
                "kind": "calibration",
                "iso_name": random_iso.name,
                "size_bytes": random_iso.stat().st_size,
                "mtime": random_iso.stat().st_mtime,
                "previews": [],
                "key_text": "Burn this random-data ISO once per Verbatim AZO spindle, then run Timing + Geometry calibration.",
            }
        )
    random_cd_iso = CALIB_DIR / CALIBRATION_RANDOM_ISOS[CALIBRATION_RANDOM_CD]
    if random_cd_iso.exists():
        items.append(
            {
                "id": CALIBRATION_RANDOM_CD,
                "name": "Calibration Random Data CD",
                "kind": "calibration",
                "media_type": "cd",
                "iso_name": random_cd_iso.name,
                "size_bytes": random_cd_iso.stat().st_size,
                "mtime": random_cd_iso.stat().st_mtime,
                "previews": [],
                "key_text": "Burn this random-data ISO on one blank CD-R of the batch at the lowest speed, then run Timing + Geometry calibration with CD-R.",
            }
        )
    random_bd_iso = CALIB_DIR / CALIBRATION_RANDOM_ISOS[CALIBRATION_RANDOM_BD]
    if random_bd_iso.exists():
        items.append(
            {
                "id": CALIBRATION_RANDOM_BD,
                "name": "Calibration Random Data BD",
                "kind": "calibration",
                "media_type": "bdr",
                "iso_name": random_bd_iso.name,
                "size_bytes": random_bd_iso.stat().st_size,
                "mtime": random_bd_iso.stat().st_mtime,
                "previews": [],
                "key_text": "Burn this random-data ISO on one blank BD-R or BD-RE of the batch, then measure it (Calibrate, BD-R).",
            }
        )

    with _BATCHES_LOCK:
        store = _load_batches_store()
        if _backfill_output_ids(store):
            _save_batches_store(store)
    burns_by_output: dict[str, list[dict[str, Any]]] = {}
    for b in store["batches"]:
        for h in b.get("history") or []:
            if h.get("output_id"):
                burns_by_output.setdefault(h["output_id"], []).append({**h, "batch_name": b.get("name")})
    for rows in burns_by_output.values():
        rows.sort(key=lambda h: float(h.get("ts") or 0))
    for d in sorted(OUTPUTS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        meta = {}
        meta_file = d / "meta.json"
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        isos = [] if (d / BUILDING).exists() else list(d.glob("*.iso"))
        iso = isos[0] if isos else None
        unfinished = _is_unfinished_output(d)
        iso_removed = iso is None and bool(meta.get("iso_deleted_at")) if isinstance(meta, dict) else False
        rebuildable, rebuild_reason = _iso_rebuild_check(d) if iso or iso_removed else (False, "")
        project_id = meta.get("project_id") if isinstance(meta, dict) else None
        previews = [f"/api/outputs/{d.name}/file/{p.name}" for p in sorted(d.glob("*.png"))]
        keys = list(d.glob("*-key.txt"))
        key_text = keys[0].read_text(encoding="utf-8", errors="replace") if keys else ""
        lid = meta.get("library_item_id")
        lib_exists = False
        lib_name = meta.get("library_item_name") or ""
        lib_dir = library_item_path(LIBRARY_DIR, lid) if lid else None
        if lib_dir:
            lib_meta_p = lib_dir / "meta.json"
            lib_exists = lib_meta_p.exists()
            if lib_exists and not lib_name:
                try:
                    lib_name = json.loads(lib_meta_p.read_text(encoding="utf-8")).get("name", "")
                except Exception:
                    pass
        mixtape_info = None
        mixtape_file = d / "mixtape.json"
        lr_test = False
        if meta.get("kind") == "hologram" and meta.get("media_type", "dvd") != "bdr":
            lr_test = _output_has_lr_test_tile(d)
        if mixtape_file.exists():
            try:
                mixtape_info = json.loads(mixtape_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        items.append(
            {
                "id": d.name,
                "name": meta.get("name", d.name),
                "kind": meta.get("kind", "disc"),
                "preset": meta.get("preset"),
                "preset_warning": preset_mismatch(str(meta.get("preset") or "")) if iso else "",
                "bdr_warning": old_bdr_warning(meta, detect_iso_media_format(iso, meta)) if iso else "",
                "burn_warning": _reburn_text(burns_by_output.get(d.name, [])) if iso else "",
                "large_file_warning": _output_large_file_warning(d) if iso else "",
                "burned_before": [
                    {"ts": h.get("ts"), "outcome": h.get("outcome"), "batch_name": h.get("batch_name"), "disc_serial": h.get("disc_serial")}
                    for h in burns_by_output.get(d.name, [])
                ] if iso else [],
                "project_id": project_id,
                "project_name": (load_project(DATA_DIR, project_id) or {}).get("name") if project_id else None,
                "media_type": detect_iso_media_format(iso, meta) if iso else (meta.get("media_type") or media_kinds.preset_media(str(meta.get("preset") or ""), PRESETS_DIR)),
                "iso_name": iso.name if iso else None,
                "size_bytes": iso.stat().st_size if iso else 0,
                "mtime": d.stat().st_mtime,
                "previews": previews,
                "key_text": key_text,
                "library_item_id": lid,
                "library_item_name": lib_name,
                "library_item_exists": lib_exists,
                "has_project": (d / "project.json").is_file(),
                "unfinished": unfinished,
                "building": d.name in _CLAIMED_NOW
                or any(j.finished_at is None and j.meta.get("output_dir") == d.name for j in list(JOBS.values())),
                "unfinished_bytes": sum(p.stat().st_size for p in d.glob("*.iso")) if unfinished else 0,
                "iso_removed": iso_removed,
                "iso_removed_at": meta.get("iso_deleted_at") if iso_removed else None,
                "iso_removed_bytes": int(meta.get("iso_deleted_bytes") or 0) if iso_removed else 0,
                "rebuildable": rebuildable,
                "rebuild_reason": rebuild_reason,
                "mixtape": mixtape_info,
                "audio_cd": audio_cd.marker_of(meta),  # music tracks before the picture: burned by cdrdao
                "disc_id": meta.get("disc_id"),
                "lr_test": lr_test,
                "parallax_axis": meta.get("parallax_axis") or "horizontal",
            }
        )
    return {"items": items}


OUTPUT_THUMB_DIR = ".thumbs"  # in the output folder: out of the *.png previews, deleted with the output
OUTPUT_THUMB_SIDE = 256
OUTPUT_THUMB_MAX_PIXELS = 100_000_000  # the limit of PICTURE_TOO_BIG
_output_thumb_lock = threading.Lock()  # one picture is decoded at a time


def _output_thumb(src: Path) -> Path:
    """The reduced copy of a preview, made once and again when the preview changes. The preview itself when it is
    already small, is too big to decode, is broken, or the copy cannot be written."""
    thumb = src.parent / OUTPUT_THUMB_DIR / src.name
    try:
        stamp = src.stat().st_mtime_ns  # the copy carries it, so a changed picture shows
        with _output_thumb_lock:
            if thumb.is_file() and thumb.stat().st_mtime_ns == stamp:
                return thumb
            with Image.open(src) as raw:
                if raw.width * raw.height > OUTPUT_THUMB_MAX_PIXELS or max(raw.size) <= OUTPUT_THUMB_SIDE:
                    return src
                small = _shrunk(raw, OUTPUT_THUMB_SIDE)
            if not thumb.parent.is_dir():
                folder = src.parent.stat()
                thumb.parent.mkdir(exist_ok=True)
                os.utime(src.parent, ns=(folder.st_atime_ns, folder.st_mtime_ns))  # the lists sort by it
            tmp = thumb.with_name(f"{uuid.uuid4().hex}.tmp")
            try:
                small.save(tmp, "PNG")
                os.utime(tmp, ns=(stamp, stamp))
                os.replace(tmp, thumb)
            finally:
                tmp.unlink(missing_ok=True)
        return thumb
    except Exception as exc:
        logging.getLogger("holoburn").warning("No small preview for %s: %s", src.name, exc)
        return src


@app.get("/api/outputs/{item_id}/file/{filename}")
async def get_output_file(item_id: str, filename: str, w: Optional[int] = None) -> FileResponse:
    if w not in (None, OUTPUT_THUMB_SIDE):
        raise HTTPException(status_code=400, detail=f"w can only be {OUTPUT_THUMB_SIDE}")
    if item_id in CALIBRATION_RANDOM_ISOS and filename == CALIBRATION_RANDOM_ISOS[item_id]:
        p = CALIB_DIR / filename
        if p.exists():
            return FileResponse(str(p), filename=filename)
        raise HTTPException(status_code=404, detail="Not found")
    target = (OUTPUTS_DIR / Path(item_id).name / Path(filename).name).resolve()
    if not target.is_relative_to(OUTPUTS_DIR.resolve()) or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if target.suffix.lower() == ".iso":
        _refuse_if_iso_burning(target)  # during a burn the file holds that disc's serial: no copy of it leaves
        _refuse_audio_cd(target, "The disc image alone has no music, so it can't be downloaded. Burn this disc with HoloBurn.")
    if w and target.suffix.lower() == ".png":
        return FileResponse(str(await asyncio.to_thread(_output_thumb, target)), filename=target.name)
    return FileResponse(str(target), filename=target.name)


@app.post("/api/outputs/{item_id}/rename")
async def rename_output(item_id: str, name: str = Form(...)) -> dict[str, Any]:
    if item_id in CALIBRATION_RANDOM_ISOS:
        raise HTTPException(status_code=400, detail="Calibration ISO cannot be renamed")
    target = (OUTPUTS_DIR / Path(item_id).name).resolve()
    if target.parent != OUTPUTS_DIR.resolve() or not target.is_dir():
        raise HTTPException(status_code=404, detail="Output not found")
    for j in JOBS.values():
        if (j.status == "running" or (j.kind == "mixtape-splice" and j.finished_at is None)) and (
            j.meta.get("output_dir") == target.name or target.name in " ".join(j.cmd)
        ):
            raise HTTPException(status_code=409, detail="Cannot rename while a job is using this output")
    _refuse_if_iso_copied(target)
    for iso in target.glob("*.iso"):
        _refuse_if_iso_burning(iso)
    new_name = name.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Name cannot be empty")
    slug = _ensure_unique_project_slug(new_name, "disc", exclude_id=target.name)
    meta_file = target / "meta.json"
    meta: dict[str, Any] = {}
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    meta["name"] = new_name
    _write_library_meta(meta_file, meta)
    isos = list(target.glob("*.iso"))
    iso_name = isos[0].name if isos else None
    if isos:
        new_iso = target / f"{slug}.iso"
        if isos[0] != new_iso and not new_iso.exists():
            sidecar = isos[0].with_name(isos[0].name + ".json")  # a CD image's engine sidecar (detect_iso_media_format)
            isos[0].rename(new_iso)
            iso_name = new_iso.name
            if sidecar.is_file():
                sidecar.rename(new_iso.with_name(new_iso.name + ".json"))
    return {"ok": True, "id": target.name, "name": new_name, "iso_name": iso_name}


@app.delete("/api/outputs/{item_id}")
async def delete_output(item_id: str) -> dict[str, Any]:
    if item_id in CALIBRATION_RANDOM_ISOS:
        p = CALIB_DIR / CALIBRATION_RANDOM_ISOS[item_id]
        _refuse_if_iso_burning(p)
        if item_id in (CALIBRATION_RANDOM_CD, CALIBRATION_RANDOM_BD):
            _refuse_if_iso_written(p)
        if p.exists():
            p.unlink()
        return {"ok": True}
    target = (OUTPUTS_DIR / Path(item_id).name).resolve()
    if target.parent != OUTPUTS_DIR.resolve() or not target.is_dir():
        raise HTTPException(status_code=404, detail="Output not found")
    for j in JOBS.values():
        # finished_at, not the status: a cancelled splice still holds its working copy until it has really stopped.
        if j.kind == "mixtape-splice" and j.finished_at is None and j.meta.get("output_dir") == target.name:
            raise HTTPException(status_code=409, detail="A Mixtape is being added to this disc image. Cancel it or wait until it has stopped.")
        if j.finished_at is None and j.meta.get("output_dir") == target.name:
            raise HTTPException(status_code=409, detail="This disc image is still being built. Cancel its job or wait until it is done, then delete it.")
    _refuse_if_iso_copied(target)
    for iso in target.glob("*.iso"):
        _refuse_if_iso_burning(iso)
    shutil.rmtree(target)
    shutil.rmtree(UPLOADS_DIR / target.name, ignore_errors=True)  # the build's input copies (old CD images rebuild from them)
    return {"ok": True}


@app.get("/api/iso-cleanup")
async def iso_cleanup_report(include_unburned: bool = Query(False)) -> dict[str, Any]:
    """How much room the ISOs take, which ones can be deleted because the project can build them again, and how much
    that frees. By default only burned ones count (include_unburned adds rebuildable ones that were never burned).
    Nothing is deleted."""
    return await asyncio.to_thread(_iso_cleanup_scan, include_unburned)


@app.delete("/api/iso-cleanup")
async def iso_cleanup_run(include_unburned: bool = Query(False), ids: str = Query("")) -> dict[str, Any]:
    """Delete the ISO files the report lists as cleanable (or only those named in `ids`, comma separated), and keep
    everything else of each disc: project, previews, key text, disc ID, burn history. Each one is checked again here:
    an ISO with no project, a missing asset or preset, or one a job is using is skipped with the reason."""
    wanted = {i.strip() for i in ids.split(",") if i.strip()}

    def run() -> dict[str, Any]:
        report = _iso_cleanup_scan(include_unburned)
        removed: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        freed = 0
        for row in report["items"]:
            if wanted and row["id"] not in wanted:
                continue
            if not row["cleanable"]:
                if wanted:
                    skipped.append({"id": row["id"], "name": row["name"], "reason": row["reason"]})
                continue
            out_dir = OUTPUTS_DIR / row["id"]
            got = _delete_iso_keep_project(out_dir, "cleanup")
            if got:
                freed += got
                removed.append({"id": row["id"], "name": row["name"], "freed_bytes": got})
            else:
                skipped.append({"id": row["id"], "name": row["name"], "reason": "The ISO could not be deleted."})
        for missing in sorted(wanted - {r["id"] for r in report["items"]}):
            skipped.append({"id": missing, "name": missing, "reason": "No finished ISO with this id."})
        return {"ok": True, "freed_bytes": freed, "removed": removed, "skipped": skipped}

    return await asyncio.to_thread(run)


def _is_audio_cd(iso_path: Path) -> bool:
    return audio_cd.marker_of(_read_json_dict(iso_path.parent / "meta.json")) is not None


def _refuse_audio_cd(iso_path: Path, detail: str) -> None:
    """409 for an audio CD with a picture: its ISO is only the picture, the start of it is music on the disc."""
    if _is_audio_cd(iso_path):
        raise HTTPException(status_code=409, detail=detail)


def _check_cd_image_fits(iso_sectors: int, atip: int, holder: str, post_gap: int = 0) -> None:
    """409 when a CD image will not fit the blank: more than its ATIP capacity, or more than it leaves room to close the
    disc with (cd_build.cd_usable_sectors; 359,600 on an 80 minute blank). A burn that fails at the close wastes the blank.
    `post_gap`: the empty sectors an audio CD with a picture has after the image (they lie in the room to close)."""
    if iso_sectors + post_gap > atip:
        gap = f" and {post_gap} empty ones after it" if post_gap else ""
        raise HTTPException(
            status_code=409,
            detail=f"This image has {iso_sectors:,} sectors{gap}; {holder} holds {atip:,}. Rebuild it for this batch.",
        )
    usable = cd_build.cd_usable_sectors(atip)
    if iso_sectors > usable:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This image has {iso_sectors:,} sectors; {holder} holds {atip:,}, and the disc needs {cd_build.CD_CLOSING_MARGIN_SECTORS} "
                f"sectors of room to close, so at most {usable:,} fit. Rebuild it for this batch."
            ),
        )


@app.post("/api/burn")
async def burn_iso(
    item_id: str = Form(...),
    speed: int = Form(2),
    engine: str = Form("auto"),
    dummy: bool = Form(False),
    eject_after: bool = Form(True),
    force_override: bool = Form(False),
    burn_pin: str = Form(""),
    disc: str = Form(""),
) -> dict[str, Any]:
    """Burn an ISO. `disc` (a slot number or ID like ONYX-5·2) says which disc of a rewritable batch this is: left out, it is
    the disc whose serial is on the disc in the drive, else the batch's preselected slot (the job's meta.disc_slot says which)."""
    disc = disc if isinstance(disc, str) else ""  # (a direct call may leave it at the Form default)
    engine = engine if isinstance(engine, str) else "auto"
    if engine not in BURN_ENGINES:
        raise HTTPException(status_code=400, detail=f"Unknown burn engine '{engine[:40]}'. Use auto, growisofs or xorriso.")
    actor = current_actor.get()
    if actor is not None:
        # Keyed requests (assistant/script keys; docs/specs/assistants.md §10.3). UI requests carry no key.
        if force_override:
            raise HTTPException(status_code=403, detail="Keys cannot override the media guardrail")
        approved = actor.approved_burn
        if not dummy and (not approved or approved.get("iso_id") != item_id):
            # Only HoloBurn's approve handler sets approved_burn, for exactly the approved ISO.
            raise HTTPException(
                status_code=403,
                detail="Real burns requested with a key need your approval: use burn_iso (MCP) or POST /api/burn-requests, "
                "then approve it in HoloBurn",
            )
    is_test_image = item_id == TEST_BURN_ID
    if is_test_image and not dummy:
        raise HTTPException(status_code=400, detail="The test image is only for a test burn with the laser off.")
    if not dummy:
        if simulation_notice():
            raise HTTPException(status_code=409, detail=SIMULATION_REMOVED, headers={"X-HoloBurn-Burn": "simulation"})
        await app.state.site_auth.guard_real_burn(actor, burn_pin)
    iso_path = _resolve_iso(item_id)
    _refuse_if_iso_written(iso_path)  # checked again right before start_job, after the awaits below
    _require_drive()
    checked_drive = (_drive(), _drive_identity())  # the burn goes to the drive that is probed below, or to none

    out_meta: dict[str, Any] = {}
    out_meta_file = iso_path.parent / "meta.json"
    if out_meta_file.exists():
        try:
            out_meta = json.loads(out_meta_file.read_text(encoding="utf-8"))
        except Exception:
            out_meta = {}
    # "bdr" | "dvd" | "cd". The CD measuring image has no meta or sidecar, and a CD is never guessed from the size.
    iso_format = "cd" if item_id == CALIBRATION_RANDOM_CD else "bdr" if item_id == CALIBRATION_RANDOM_BD else detect_iso_media_format(iso_path, out_meta)
    is_bdr_iso = iso_format == "bdr"
    is_cd_iso = iso_format == "cd"
    is_calibration = item_id in CALIBRATION_RANDOM_ISOS
    iso_sectors = -(-iso_path.stat().st_size // 2048)
    # An audio CD with a picture is written by cdrdao from its own files (audio_cd.py), whatever engine was asked for.
    audio = None if is_calibration or is_test_image else audio_cd.marker_of(out_meta)
    post_gap = audio_cd.POST_GAP_SECTORS if audio else 0
    if audio and not drive_backend.mock_mode() and shutil.which("cdrdao") is None:
        raise HTTPException(status_code=409, detail=CDRDAO_MISSING)
    capacity_checked = False
    cd_speeds: list[int] = []
    # Test burn (laser off, `dummy`): for the mock drive only; the app offers it in Drive Setup there. It never counts against a batch, never
    # gets a disc serial, never deletes the ISO and never sets in_drive (those are all keyed on job.meta["dummy"]).
    test_burn_refusal = (
        "A laser-off test is not possible on BD-R / DVD+R: the disc format has no test mode. Use Check drive instead."
    )
    if dummy and is_bdr_iso:
        raise HTTPException(status_code=409, detail=test_burn_refusal)
    if dummy and not drive_backend.mock_mode():
        # 2026-12-19: on the real drive a 'laser-off' xorriso -dummy burn of a CD really wrote and closed the blank, and this
        # path needs no approval. A test burn is for the mock drive only; use Check drive (dry run) on real hardware.
        raise HTTPException(
            status_code=409,
            detail="A laser-off test burn is only available on the mock drive: on a real drive it may really write the disc. Use Check drive instead.",
        )

    # Pre-burn media check. The disc type never blocks (info note only). A burn is refused for: no disc, a
    # finished write-once disc (disc ID, or not blank) and a format mismatch (the ISO is built for another disc size).
    # Only the format mismatch may be overridden (force_override): the checks of the disc always run.
    guardrail_notes: list[str] = []
    probed_cd = False
    blank_mid = ""
    detected_serial = ""  # the serial on the disc in the drive (a written DVD/CD), to find its slot in a rewritable batch
    probed_blank: Optional[bool] = None
    probed_rw: Optional[bool] = None  # whether the drive probe saw a rewritable disc (None: not probed)
    if not dummy and DRIVE_LOCK.locked():
        # A real burn never goes ahead unchecked: the format, capacity and written-disc checks need the probe, which waits for the lock.
        raise HTTPException(
            status_code=503,
            detail="Could not check the disc: the drive is busy with another job. Try again when it is done.",
            headers={"Retry-After": "10"},
        )
    if not DRIVE_LOCK.locked():
        try:
            async with DRIVE_LOCK:
                snap = await _probe_drive_snapshot()
                used = None
                if not dummy and not snap["no_disc"] and not snap["is_blank"]:
                    used = await _read_disc_id_locked(snap, fresh=True)
            gr = snap.get("guardrail") or {}
            blank_mid = "" if dummy else _blank_media_id(snap)
            probed_rw, probed_blank = bool(gr.get("is_rewritable")), bool(snap["is_blank"])
            if used is not None and used.get("status") == "stamped":
                detected_serial = str(used.get("disc_serial") or "")
            if gr.get("status") == "empty":
                raise HTTPException(status_code=409, detail="No disc detected in optical drive.")
            if dummy:
                disc_media = str(gr.get("media_type") or "").upper()
                if gr.get("is_bdr") or "+" in disc_media or "RAM" in disc_media:
                    raise HTTPException(status_code=409, detail=test_burn_refusal)
                # A test writes nothing, so a disc that already holds data is no reason to refuse it.
                guardrail_notes.append("[note] Test burn: nothing is written, so the disc stays as it is.")
                if is_test_image and gr.get("format") in ("dvd", "cd"):
                    iso_format, is_cd_iso = gr["format"], gr["format"] == "cd"  # the test image fits either disc
            if used is not None and used["status"] == "stamped" and not gr.get("is_rewritable"):
                raise HTTPException(status_code=409, detail=f"{used['message']} Insert a blank disc to burn.")
            if not dummy and gr.get("status") == "warn" and gr.get("burn_allowed") is False:
                # The guardrail's own verdict: a write-once disc that holds data (any image kind). Not only a disc with a disc ID:
                # a burned calibration disc (random.iso, random-cd.iso) has none, and a second burn would ruin it.
                raise HTTPException(status_code=409, detail=f"The disc in the drive is not blank ({gr.get('title') or 'already written'}). Insert a blank disc to burn.")
            # An image bigger than the disc can never be written, so no override. CD images are checked below, by ATIP.
            room = (snap.get("capacity_sectors") or 450_000) if gr.get("is_cd") else snap.get("free_sectors") if snap["is_blank"] else None
            if not is_cd_iso and isinstance(room, int) and room > 0 and iso_sectors > room:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"This image is larger than the disc in the drive ({iso_sectors * 2048 / 1e9:.2f} GB on a "
                        f"{room * 2048 / 1e9:.2f} GB disc). Insert a larger disc."
                    ),
                )
            if (audio or not force_override) and gr.get("format") and gr["format"] != iso_format:
                target = {"bdr": "25 GB BD-R HTL", "cd": "CD-R"}.get(iso_format, "4.7 GB DVD-R")
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Disc format mismatch: ISO targets {target}, "
                        f"but drive holds {gr.get('media_type') or gr['format'].upper()}."
                    ),
                    headers=None if audio else {"X-HoloBurn-Burn": "override"},  # the one refusal the page may offer to override
                )
            probed_cd = bool(gr.get("is_cd"))
            cap = snap.get("capacity_sectors") if probed_cd else None
            if is_cd_iso and isinstance(cap, int) and cap > 0:
                # A size check, not a disc-type block: a disc-at-once burn of a larger image fails at the close and
                # wastes the blank. The ATIP capacity is the whole room (the drive's packet count is smaller), less the
                # room the disc needs to close.
                _check_cd_image_fits(iso_sectors, cap, "the CD-R in the drive", post_gap)
                capacity_checked = True
            if probed_cd:
                cd_speeds = [int(s) for s in (snap.get("write_speeds") or []) if isinstance(s, int) and s > 0]
            if gr.get("title"):
                guardrail_notes.append(f"[guardrail] {gr['title']}" + (f": {gr['detail']}" if gr.get("status") == "info" and gr.get("detail") else ""))
        except HTTPException:
            raise
        except Exception as exc:
            if not dummy:
                raise HTTPException(
                    status_code=503,
                    detail=f"Could not check the disc: the drive probe failed ({exc.__class__.__name__}). Try again.",
                    headers={"Retry-After": "10"},
                )
            # A test burn writes nothing: it goes on without the check, as before.
    if audio and not (probed_cd and probed_blank):
        # Also for a test burn and for a used CD-RW: cdrdao opens and closes the tray by itself when the disc is not blank.
        raise HTTPException(
            status_code=409,
            detail=AUDIO_CD_NEEDS_BLANK if probed_cd else "Could not see a blank CD in the drive. " + AUDIO_CD_NEEDS_BLANK,
        )
    _require_drive()  # the check above may have found that the drive stopped answering
    if (_drive(), _drive_identity()) != checked_drive:  # plugged in, unplugged or replaced during the check
        raise HTTPException(status_code=409, detail="The disc drive changed while the disc was checked. Nothing was burned. Try again.")
    remote = burn_helper.is_remote(_drive())
    if remote and (audio or dummy):
        raise HTTPException(status_code=409, detail="The burn helper cannot burn an audio CD: that needs a drive on the HoloBurn server.")
    if remote and is_calibration:  # the disc could not be measured afterwards
        raise HTTPException(status_code=409, detail=burn_helper.LOCAL_ONLY)
    if remote and probed_rw:
        raise HTTPException(status_code=409, detail="The burn helper writes DVD-R, DVD+R, CD-R and BD-R only, not rewritable discs. Insert a write-once blank.")

    # A rewritable batch has fixed disc slots: this burn goes to one of them (asked for, found by the serial on the disc, or the
    # preselected one). Worked out here, before the job exists, so a wrong `disc` refuses the burn.
    disc_slot: Optional[dict[str, Any]] = None
    slot_batch = _load_batch()
    if not dummy and disc.strip() and not slot_batch.get("rewritable"):
        raise HTTPException(status_code=400, detail=f"Batch {slot_batch['id']} is write-once: it has no disc slots to choose from")
    if not dummy and slot_batch.get("rewritable") and _batch_media(slot_batch) == iso_format and probed_rw is not False:
        try:
            disc_slot = resolve_rw_slot(slot_batch, disc.strip(), detected_serial)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    named = ((actor.approved_burn or {}).get("named_disc") if actor is not None else None) if not dummy else None
    if named and (named["blank"] != probed_blank or named["serial"] != detected_serial
                  or (named["slot"] and named["slot"] != (disc_slot or {}).get("id"))):
        # The owner said yes to the disc that was in the drive when the burn was asked for.
        raise HTTPException(
            status_code=409,
            detail="The disc in the drive changed since this burn was asked for. Nothing was burned. Put the first disc back, or ask for the burn again.",
        )

    if is_cd_iso and force_override and not dummy and not capacity_checked:
        # A format mismatch was overridden, or the disc gave no capacity: no override makes a too-big image fit, so use the
        # batch's known ATIP capacity.
        fb = _load_batch()
        fcap = fb.get("capacity_sectors")
        if _batch_media(fb) == "cd" and isinstance(fcap, int) and fcap > 0:
            _check_cd_image_fits(iso_sectors, fcap, "the CD-R", post_gap)
            capacity_checked = True
    if is_cd_iso or probed_cd:
        # xorriso counts CD speed in 1x = 176.4 kB/s steps. Below the drive's lowest CD speed, use that lowest one.
        spd = max(1, min(52, speed))
        if cd_speeds and spd < min(cd_speeds):
            guardrail_notes.append(f"[note] The drive's lowest CD speed for this blank is {min(cd_speeds)}x: using it instead of {spd}x.")
            spd = min(cd_speeds)
    else:
        spd = max(1, min(16, speed))
    if is_cd_iso and not capacity_checked:
        guardrail_notes.append(
            f"[note] The CD-R's capacity was not read, so it is not known whether this {iso_sectors:,}-sector image fits. Press Refresh on the drive card to check."
        )
    if audio:
        engine = "cdrdao"
    elif remote:
        engine = "helper"  # it has its own burn program, whatever was asked for
    elif engine == "auto":
        rewritable = bool(slot_batch.get("rewritable")) if probed_rw is None else probed_rw
        engine = pick_burn_engine(iso_format, rewritable)
    effective_engine = engine if audio else "xorriso" if dummy else engine
    if (probed_cd or is_cd_iso) and effective_engine == "growisofs":
        effective_engine = "xorriso"  # growisofs cannot write CD; xorriso's cdrecord mode can
        guardrail_notes.append("[note] A CD image or a CD in the drive: using xorriso, because growisofs cannot write CD.")
    if audio:
        cmd = []  # made below, when the files were checked
    elif remote:
        cmd = ["burn-helper", _drive_device(), iso_path.name, f"{spd}x"]  # for the log: the helper is asked, no program is started
    elif effective_engine == "growisofs":
        if is_bdr_iso:
            # Zero spare areas (defect management off) preserves exact LBA 0 -> PSN 0x00100000 alignment
            cmd = [
                "growisofs",
                "-use-the-force-luke=spare:none",
                "-use-the-force-luke=notray",
                # tty: a BD-RE that already holds a burn "already carries isofs", and growisofs refuses to overwrite it unless
                # it runs on a terminal; this lets the overwrite go ahead (it waits 5 s, then writes) as it would there.
                "-use-the-force-luke=tty",
                "-dvd-compat",
                f"-speed={spd}",
                "-Z",
                f"{DISC_DEVICE}={iso_path}",
            ]
        else:
            # notray: growisofs would eject and reload the tray itself at the end, and a drive that cannot close it leaves the
            # disc out (the "eject after" setting is the only thing that may open the tray).
            # tty: overwrite a DVD±RW that already holds a burn (growisofs refuses that off a terminal, see above).
            cmd = ["growisofs", "-use-the-force-luke=notray", "-use-the-force-luke=tty", "-dvd-compat", f"-speed={spd}", "-Z", f"{DISC_DEVICE}={iso_path}"]
    else:
        speed_arg = f"speed={spd}b" if is_bdr_iso else f"speed={spd}"
        cmd = [
            "xorriso",
            "-as",
            "cdrecord",
            "-v",
            f"dev={DISC_DEVICE}",
            speed_arg,
            "-dao",
            "-nopad",
        ]
        if is_bdr_iso:
            cmd.append("stream_recording=on")
        if dummy:
            cmd.append("-dummy")
        if eject_after and not is_calibration:  # the calibration flow reads the disc back next: keep the tray closed
            cmd.append("-eject")
        cmd.append(str(iso_path))

    label = f"{'[TEST BURN] ' if dummy else ''}Burn {'BD-R ' if is_bdr_iso else 'audio CD ' if audio else ('CD ' if is_cd_iso else '')}({effective_engine}) {iso_path.name} @ {spd}x"
    burn_meta: dict[str, Any] = {
        "iso": iso_path.name,
        "iso_path": str(iso_path),  # full path: writers of this ISO refuse while the burn is queued/running
        "dummy": dummy,
        "engine": effective_engine,
        "media_type": iso_format,
        "calibration": bool(is_calibration),  # the batch log files it as a calibration disc, not a good one
        # The calibration flow reads the disc back right after the burn, so it keeps the tray closed.
        "eject_with_helper": bool(
            eject_after and effective_engine in ("growisofs", "cdrdao", "helper") and not is_calibration
        ),
    }
    if remote:
        burn_meta["helper_drive"] = _drive_device()  # the drive that was checked: the burn goes to no other
        burn_meta["speed"] = spd
    if is_cd_iso:
        burn_meta["iso_sectors"] = iso_sectors
    if audio:
        burn_meta["audio_cd"] = {"tracks": len(audio.get("tracks") or []), "minutes": audio.get("minutes")}
    if blank_mid:
        burn_meta["media_id"] = blank_mid  # stamped into a DVD's disc ID with its serial; logged in the batch history
    if out_meta.get("library_item_id"):
        burn_meta["library_item_id"] = out_meta["library_item_id"]
    if out_meta.get("library_item_name"):
        burn_meta["library_item_name"] = out_meta["library_item_name"]
    if dummy:
        burn_meta["test_media"] = "CD" if (is_cd_iso or probed_cd) else "DVD"  # for the drive record
        burn_meta["test_speed"] = spd
    if not is_calibration and not is_test_image:
        burn_meta["output_id"] = iso_path.parent.name
        if out_meta.get("project_id"):
            burn_meta["project_id"] = out_meta["project_id"]
    if not is_calibration and not is_test_image:  # BD-R and DVD: either can hold a movie
        # (an image deleted during the drive check is refused below, with its own message)
        if iso_path.is_file() and bd_mixtape.image_contents(iso_path) == "unfinished":
            raise HTTPException(status_code=409, detail="Writing the movie into this disc image stopped halfway, so it can't be burned. Build it again.")
        if movie := bd_mixtape.movie_kind(out_meta.get("mixtape")):
            guardrail_notes.append(f"[note] {bd_mixtape.LABELS[movie]} movie disc: {bd_mixtape.NOTES[movie]}")
    stamped = read_id_from(iso_path) if not is_calibration else None
    if stamped is not None:
        burn_meta["disc_id"] = stamped.iso_id
        # A real burn gives the disc its own serial (_prepare_burn_serial, when the job starts). A test burn has none.
        burn_meta["stamp_serial"] = not dummy
    elif out_meta.get("disc_id"):
        burn_meta["disc_id"] = out_meta["disc_id"]
    # A second burn would wait in line and then write onto whatever disc is in the drive by then, override or not.
    # (No await from here to start_job.)
    busy = next((j for j in JOBS.values() if (j.uses_drive or j.kind == "burn")
                 and (j.status in ("queued", "running") or (j.started_at is not None and j.finished_at is None))), None)
    if busy is not None:
        raise HTTPException(
            status_code=409,
            detail=f"The drive is taken by a {busy.kind} job ({busy.id}). Burn after it has finished, or cancel it first.",
            headers={"X-HoloBurn-Burn": "busy"},  # the page offers no override for this one
        )
    if disc_slot is not None:
        with _BATCHES_LOCK:
            slot_batch = _load_batch()  # (no await since the slot was worked out)
            burn_meta["disc_no"] = disc_slot["no"]
            burn_meta["disc_slot"] = disc_slot["id"]
            burn_meta["disc_slot_how"] = disc_slot["how"]
            burn_meta["rw_serial"] = _slot_serial(slot_batch, disc_slot["no"])  # the slot's own serial is the one written to the disc
            _save_batch(slot_batch)
    reburn = "" if dummy else reburn_warning(iso_path.parent.name if not is_calibration else item_id)
    # No await from here to start_job: a writer queued during the drive probe above is caught here,
    # and one queued after start_job sees this burn job and refuses.
    _refuse_if_iso_written(iso_path)
    if not iso_path.is_file():  # deleted or cleaned up while the drive was checked
        raise HTTPException(status_code=404, detail=f"{iso_path.name} was deleted in the meantime. Nothing was burned.")
    if audio:
        try:
            toc, picture = audio_cd.burn_files(iso_path.parent, audio, iso_path)
        except audio_cd.AlbumError as exc:
            raise HTTPException(status_code=409, detail=f"{exc} Nothing was burned.")
        cmd = audio_cd.cdrdao_command(DISC_DEVICE, toc, spd, simulate=dummy)
        burn_meta["stamp_path"] = str(picture)  # the file that is burned, so the one that gets this disc's serial
        guardrail_notes.append("[note] Audio CD with a picture: written by cdrdao, the music first and the picture as the last track.")
    job = start_job("burn", label, cmd, DATA_DIR, uses_drive=True, meta=burn_meta)
    for note in guardrail_notes:
        job.emit(note)
    mismatch = preset_mismatch(str(out_meta.get("preset") or ""))
    if mismatch:
        job.emit(f"[warning] {mismatch}")
    if reburn:
        job.emit(f"[warning] {reburn}")
    if not is_calibration and (large := _output_large_file_warning(iso_path.parent)):
        job.emit(f"[warning] {large}")
    other_kind = "" if dummy else other_kind_note(slot_batch, iso_format)
    if other_kind:
        job.emit(f"[warning] {other_kind}")
    old_bdr = old_bdr_warning(out_meta, iso_format)
    if old_bdr:
        job.emit(f"[warning] {old_bdr}")
    if disc_slot is not None:
        how = {"detected": "This is", "chosen": "Burning onto", "default": "No disc ID on this disc, so it is taken as"}[disc_slot["how"]]
        job.emit(f"[disc] {how} {disc_slot_text(disc_slot)}.")
        if disc_slot["how"] == "chosen" and disc_slot["detected"] and disc_slot["detected"] != disc_slot["id"]:
            job.emit(f"[warning] The disc in the drive carries the serial of {disc_slot['detected']}, but this burn was sent to {disc_slot['id']}.")
    if is_bdr_iso:
        job.emit("[bdr] Defect management disabled (zero spare areas / stream_recording=on) to preserve PSN 0x00100000.")
    if dummy and engine == "growisofs":
        job.emit("[note] growisofs -dry-run skips streaming prebuilt ISOs; switched to xorriso -dummy for a laser-off test burn.")
    return job.to_dict()


# ───────────────────────── Jobs & Live Log Stream ─────────────────────────


@app.get("/api/jobs")
async def list_jobs() -> dict[str, Any]:
    return {"jobs": [JOBS[jid].to_dict() for jid in JOB_ORDER if jid in JOBS]}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job.to_dict(include_logs=True)


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status in ("done", "failed"):  # over, even if the tray is still opening
        return job.to_dict()
    actor = current_actor.get()
    if actor is not None and actor.confirmed_cancel != job.id and job.kind == "burn" and job.status == "running" and not job.meta.get("dummy"):
        # A key may not ruin a disc on its own. The page asks its own question, and MCP asks the owner in a form
        # (t_cancel_job sets confirmed_cancel); a client that cannot show the form is refused like a script.
        raise HTTPException(
            status_code=403,
            detail="This burn is writing a disc, and stopping it would ruin the disc. A key cannot cancel it: cancel it in HoloBurn.",
        )
    if job.kind == "burn" and job._proc and job._proc.returncode == 0:
        return job.to_dict()  # the burn program has just finished the disc: there is nothing left to cancel
    with job._commit_lock:
        if job._committed:  # the Mixtape splice is already swapping in the new ISO: it finishes
            return job.to_dict()
        job.status = "cancelled"
    if job._proc and job._proc.returncode is None:
        _stop_process(job._proc)
    if job.started_at is None and job.finished_at is None:  # it never ran, so there is nothing to wait for
        _settle_output(job)
        job.finished_at = time.time()
        job._over = True
    job.emit("[cancelled by user]")
    job.emit_status()  # "over" only for a job that never ran: _run_job says it when the program has stopped and all is written down
    return job.to_dict()


@app.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str, after: int = 0) -> StreamingResponse:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    async def event_gen():
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        job._subscribers.append(q)
        try:
            backlog = job.logs[after:] if after > 0 else job.logs[-400:]
            for line in backlog:
                yield f"data: {json.dumps({'type': 'log', 'line': line})}\n\n"
            yield f"data: {json.dumps({'type': 'status', 'status': job.status, 'returncode': job.returncode, 'over': job._over})}\n\n"
            if job._over:
                return
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(msg)}\n\n"
                    if msg.get("type") == "status" and msg.get("over"):
                        break
                except asyncio.TimeoutError:
                    if job._over:  # its last status did not fit in the queue
                        yield f"data: {json.dumps({'type': 'status', 'status': job.status, 'returncode': job.returncode, 'over': True})}\n\n"
                        break
                    yield ": keepalive\n\n"
        finally:
            if q in job._subscribers:
                job._subscribers.remove(q)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ───────────────────────── MODEL LIBRARY ─────────────────────────


def _library_item_dir(item_id: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", item_id or ""):
        raise HTTPException(status_code=400, detail="Invalid library item ID")
    p = library_item_path(LIBRARY_DIR, item_id)
    if p is None:
        raise HTTPException(status_code=400, detail="Invalid library item path")
    return p


# Every change to a library meta.json holds this lock: PATCH runs on the event loop while thumbnail, depth and
# optimize runs finish in threads. Do slow work outside it, and never take MESH_WORK_LOCK while holding it.
_LIBRARY_META_LOCK = threading.RLock()


def _library_meta_locked(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        with _LIBRARY_META_LOCK:
            return fn(*args, **kwargs)

    return run


def _write_library_meta(meta_file: Path, meta: dict[str, Any]) -> None:
    """Write aside and rename: a reader, a crash or a full disk never leaves half a meta.json."""
    tmp = meta_file.with_name(f"meta.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        os.replace(tmp, meta_file)
    finally:
        tmp.unlink(missing_ok=True)


def _update_library_meta(item_id: str, apply: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """Reload meta.json, let `apply` change its own fields and save. After slow work, never save the copy read
    before it: that would undo edits made meanwhile, or bring a deleted item back (404 here)."""
    with _LIBRARY_META_LOCK:
        meta = _load_library_meta(item_id)
        apply(meta)
        _save_library_meta(item_id, meta)
        return meta


def _drop_deleted_item_leftovers(item_id: str) -> None:
    """A renderer that was still running when the item was deleted makes its folder again: remove it."""
    with _LIBRARY_META_LOCK:
        item_dir = _library_item_dir(item_id)
        if not (item_dir / "meta.json").exists():
            shutil.rmtree(item_dir, ignore_errors=True)


def _load_library_meta(item_id: str) -> dict[str, Any]:
    item_dir = _library_item_dir(item_id)
    meta_file = item_dir / "meta.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Library item not found")
    return json.loads(meta_file.read_text(encoding="utf-8"))


def _save_library_meta(item_id: str, meta: dict[str, Any]) -> None:
    item_dir = _library_item_dir(item_id)
    meta["updated_at"] = time.time()
    _write_library_meta(item_dir / "meta.json", meta)


def _library_file(files_dir: Path, relpath: Any) -> Optional[Path]:
    """The existing file a meta.json names, or None. meta.json can come from an imported project, so a path that
    leads out of the item's own files folder counts as missing: never read, exported or deleted."""
    if not isinstance(relpath, str) or not relpath or "\0" in relpath:
        return None
    root = files_dir.resolve()
    p = (root / relpath).resolve()
    return p if p.is_relative_to(root) and p.is_file() else None


def _resolve_library_subfile(item_id: str, relpath: str) -> Path:
    cand = _library_file(_library_item_dir(item_id) / "files", relpath)
    if cand is None:
        raise HTTPException(status_code=404, detail="Library subfile not found")
    return cand


def _resolve_library_asset(item_id: str) -> tuple[dict[str, Any], Path, Optional[Path]]:
    meta = _load_library_meta(item_id)
    item_dir = _library_item_dir(item_id)
    files_dir = item_dir / "files"
    rel = meta.get("model_relpath") or meta.get("asset_relpath")
    if not rel:
        frames = meta.get("frames_relpaths") or []
        if frames:
            rel = frames[0]
        elif meta.get("left_relpath"):
            rel = meta.get("left_relpath")
    if not rel:
        raise HTTPException(status_code=404, detail="Library item asset missing")
    asset_path = _library_file(files_dir, rel)
    if asset_path is None:
        raise HTTPException(status_code=404, detail="Library asset file missing on disk")
    if (
        meta.get("kind") == "model"
        and not meta.get("parts_checked")
        and str(meta.get("original_filename") or "").lower().endswith(".zip")
    ):
        # Items imported before multi-part archives were merged kept only one part.
        try:
            merged = merge_sibling_parts(asset_path)
        except Exception as exc:
            print(f"[library] part merge failed for {item_id}: {exc}", flush=True)
            merged = None
        changes: dict[str, Any] = {"parts_checked": True}
        if merged is not None:
            asset_path = merged
            changes.update(
                model_relpath=str(merged.relative_to(files_dir.resolve())), format="glb", texture_relpath=None,
                thumb_v=0, face_count=None, has_colors=False,
            )
        meta = _update_library_meta(item_id, lambda cur: cur.update(changes))
    tex_path: Optional[Path] = None
    tex_rel = meta.get("texture_relpath")
    if tex_rel:
        tex_path = _library_file(files_dir, tex_rel)
    return meta, asset_path, tex_path


def _preview_texture(mesh, max_size: Optional[int] = None) -> Optional[tuple[Any, dict[str, Any]]]:
    """Return (uv array, texture payload) for a textured mesh, or None.

    The image is resized to power-of-two dimensions so WebGL 1 can mipmap and
    filter it cleanly, and inlined as a data URL (PNG only when an alpha mask
    is actually present; JPEG for opaque textures and multi-part atlases).
    """
    import base64
    import io

    import numpy as np
    from PIL import Image

    vis = getattr(mesh, "visual", None)
    if vis is None or getattr(vis, "kind", None) != "texture":
        return None
    uv = getattr(vis, "uv", None)
    if uv is None or len(uv) != len(mesh.vertices):
        return None
    mat = getattr(vis, "material", None)
    img = getattr(mat, "baseColorTexture", None) or getattr(mat, "image", None)
    if img is None:
        return None

    is_atlas = bool(getattr(mat, "_holoburn_is_atlas", False))
    eff_max = max_size or 2048

    def pot(n: int) -> int:
        p = 1
        while p < n and p < eff_max:
            p *= 2
        return p

    img = img.convert("RGBA")
    explicit_mask = getattr(mat, "_holoburn_alpha_mask", None)
    if explicit_mask is not None:
        has_alpha = bool(explicit_mask)
    else:
        alpha_mode = str(getattr(mat, "alphaMode", "") or "").upper()
        if alpha_mode == "OPAQUE":
            has_alpha = False
        else:
            a_lo, a_hi = img.getchannel("A").getextrema()
            has_alpha = a_lo < 128 and a_hi > 180
    img = img.resize((pot(img.width), pot(img.height)), Image.LANCZOS)
    buf = io.BytesIO()
    if has_alpha:
        img.save(buf, format="PNG", optimize=True)
        mime = "image/png"
    else:
        img.convert("RGB").save(buf, format="JPEG", quality=86 if is_atlas else 90)
        mime = "image/jpeg"
    tint = getattr(mat, "baseColorFactor", None)
    tint = [round(float(c) / 255.0, 4) for c in tint[:3]] if tint is not None else [1.0, 1.0, 1.0]
    payload = {
        "data_url": f"data:{mime};base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
        "alpha": bool(has_alpha),
        "atlas": is_atlas,
        "tint": tint,
    }
    return np.asarray(uv, dtype=np.float32), payload


def _quadric_decimate(verts, faces, vcolors, target_faces: int):
    """Shape-preserving decimation (quadric error metric) for the preview mesh.

    Vertex clustering on a coarse grid melts dense models into blobs, so this
    is the preferred path. Vertex colours are carried over from the nearest
    original vertex. Returns None when fast_simplification is unavailable or
    fails, so the caller can fall back to clustering.
    """
    import numpy as np

    try:
        import fast_simplification
    except Exception:
        return None
    try:
        reduction = 1.0 - (float(target_faces) / float(len(faces)))
        reduction = min(0.995, max(0.0, reduction))
        new_v, new_f = fast_simplification.simplify(
            np.ascontiguousarray(verts, dtype=np.float32),
            np.ascontiguousarray(faces, dtype=np.int32),
            target_reduction=reduction,
        )
        if new_f is None or len(new_f) == 0:
            return None
        new_v = np.asarray(new_v, dtype=np.float32)
        new_f = np.asarray(new_f, dtype=np.int64)
        new_c = None
        if vcolors is not None:
            from scipy.spatial import cKDTree

            k = min(3, len(verts))
            dists, idx = cKDTree(verts).query(new_v, k=k)
            if k == 1:
                new_c = np.asarray(vcolors, dtype=np.float32)[idx]
            else:
                w = 1.0 / np.maximum(dists, 1e-6)
                w /= w.sum(axis=1, keepdims=True)
                new_c = (np.asarray(vcolors, dtype=np.float32)[idx] * w[:, :, None]).sum(axis=1)
        return new_v, new_f, new_c
    except Exception as exc:
        print(f"[preview] quadric decimation failed, falling back to clustering: {exc}", flush=True)
        return None


def _decimate_with_outline(verts, faces, outline_mask, uvs, vcolors, target_faces: int):
    """Decimate main and outline faces apart; returns merged arrays, or None if decimation is unavailable."""
    import numpy as np

    parts = []
    n_total = len(faces)
    for sel in (~outline_mask, outline_mask):
        sub_f = faces[sel]
        used, inv = np.unique(sub_f.reshape(-1), return_inverse=True)
        sub_v = verts[used]
        sub_f = inv.reshape(-1, 3)
        sub_uv = uvs[used] if uvs is not None else None
        sub_c = vcolors[used] if vcolors is not None else None
        budget = max(500, int(target_faces * len(sub_f) / n_total))
        dv, df, duv, dc = decimate_mesh_preserve_uvs(sub_v, sub_f, uvs=sub_uv, vcolors=sub_c, target_faces=budget)
        if len(sub_f) > budget and len(df) >= len(sub_f):
            return None
        if (uvs is not None) != (duv is not None) or (vcolors is not None) != (dc is not None):
            return None
        parts.append((np.asarray(dv, dtype=np.float32), np.asarray(df, dtype=np.int64), duv, dc))

    (mv, mf, muv, mc), (ov, of, ouv, oc) = parts
    out_v = np.vstack([mv, ov])
    out_f = np.vstack([mf, of + len(mv)])
    out_uv = np.vstack([muv, ouv]) if uvs is not None else None
    out_c = np.vstack([mc, oc]) if vcolors is not None else None
    mask = np.concatenate([np.zeros(len(mf), dtype=bool), np.ones(len(of), dtype=bool)])
    return out_v, out_f, out_uv, out_c, mask


def _decimate_mesh_for_preview(mesh, target_faces: Optional[int] = None) -> dict[str, Any]:
    import numpy as np

    if target_faces is None:
        target_faces = _preview_target_faces()

    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    orig_faces = int(len(faces))
    outline_mask = None
    raw_of = getattr(mesh, "metadata", {}).get("outline_faces") if isinstance(getattr(mesh, "metadata", None), dict) else None
    if isinstance(raw_of, np.ndarray) and len(raw_of) == len(faces) and raw_of.any():
        outline_mask = raw_of.astype(bool)
    tex = _preview_texture(mesh)
    uvs = tex[0] if tex else None
    vcolors = None if uvs is not None else extract_vertex_colors(mesh)

    vmin = verts.min(axis=0)
    vmax = verts.max(axis=0)
    center = (vmin + vmax) * 0.5
    extent = float((vmax - vmin).max()) or 1.0
    verts = (verts - center) / extent

    if len(faces) > target_faces and outline_mask is not None and not outline_mask.all():
        # Decimate the model and its inverted-hull outline shells separately, with
        # budgets in proportion to their face counts, so big toon models keep their outline.
        split = _decimate_with_outline(verts, faces, outline_mask, uvs, vcolors, target_faces)
        if split is not None:
            verts, faces, uvs, vcolors, outline_mask = split
            target_faces = max(target_faces, len(faces))
        else:
            faces = faces[~outline_mask]
            outline_mask = None
    if len(faces) > target_faces:
        dec_v, dec_f, dec_uv, dec_c = decimate_mesh_preserve_uvs(
            verts, faces, uvs=uvs, vcolors=vcolors, target_faces=target_faces
        )
        if len(dec_f) < len(faces):
            verts, faces, uvs, vcolors = dec_v, dec_f, dec_uv, dec_c
        else:
            # Fallback when fast_simplification is unavailable: adaptive vertex clustering
            if vcolors is None:
                vcolors = extract_vertex_colors(mesh)
            uvs = None
            tex = None
            grids = (256, 200, 160, 128, 100, 80, 64, 48, 36)
            best_verts, best_faces, best_colors = verts, faces, vcolors
            for grid in grids:
                q = np.floor((verts + 0.5) * grid).astype(np.int32)
                keys = q[:, 0] * (grid + 2) ** 2 + q[:, 1] * (grid + 2) + q[:, 2]
                _, first_idx, inv_v = np.unique(keys, return_index=True, return_inverse=True)
                c_verts = np.zeros((len(first_idx), 3), dtype=np.float32)
                counts = np.bincount(inv_v).astype(np.float32)
                for axis in range(3):
                    c_verts[:, axis] = np.bincount(inv_v, weights=verts[:, axis]) / counts
                c_colors = None
                if vcolors is not None:
                    c_colors = np.zeros((len(first_idx), 3), dtype=np.float32)
                    for ch in range(3):
                        c_colors[:, ch] = np.bincount(inv_v, weights=vcolors[:, ch]) / counts
                c_faces = inv_v[faces]
                valid = (c_faces[:, 0] != c_faces[:, 1]) & (c_faces[:, 1] != c_faces[:, 2]) & (c_faces[:, 0] != c_faces[:, 2])
                c_faces = c_faces[valid]
                if len(c_faces) > 0 and len(c_faces) < 160000:
                    _, uniq_idx = np.unique(np.sort(c_faces, axis=1), axis=0, return_index=True)
                    c_faces = c_faces[np.sort(uniq_idx)]
                if len(c_faces) > 0:
                    best_verts, best_faces, best_colors = c_verts, c_faces, c_colors
                if len(c_faces) <= target_faces or grid == grids[-1]:
                    verts, faces, vcolors = best_verts, best_faces, best_colors
                    break

    outline_start: Optional[int] = None
    if outline_mask is not None and len(outline_mask) == len(faces) and outline_mask.any() and not outline_mask.all():
        main_idx = np.flatnonzero(~outline_mask)
        out_idx = np.flatnonzero(outline_mask)
        faces = np.vstack([faces[main_idx], faces[out_idx]])
        outline_start = int(len(main_idx))

    used, inv = np.unique(faces.reshape(-1), return_inverse=True)
    verts = verts[used]
    faces = inv.reshape(-1, 3)
    if vcolors is not None:
        vcolors = np.clip(np.round(vcolors[used]), 0, 255).astype(np.uint8)
    if uvs is not None:
        uvs = uvs[used]

    out: dict[str, Any] = {
        "vertices": np.round(verts, 4).tolist(),
        "faces": faces.tolist(),
        "face_count": orig_faces,
        "preview_faces": int(len(faces)),
    }
    if outline_start is not None:
        out["outline_start"] = outline_start
    if vcolors is not None:
        out["colors"] = vcolors.tolist()
    if uvs is not None and tex is not None:
        out["uvs"] = np.round(uvs, 5).tolist()
        out["texture"] = tex[1]
    return out


def _has_video_stream(path: Path) -> bool:
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and probe.stdout.strip().rstrip(",").isdigit()


def _make_media_thumbnail(src_path: Path, out_png: Path, size: int = 256) -> bool:
    from PIL import Image, ImageOps

    ext = src_path.suffix.lower()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    try:
        if ext in (".mp4", ".webm", ".mov", ".avi"):
            import cv2

            cap = cv2.VideoCapture(str(src_path))
            ok, frame = cap.read()
            cap.release()
            if not ok or frame is None:
                return False
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            im = Image.fromarray(rgb)
        else:
            with Image.open(src_path) as raw:
                im = _shrunk(raw, 2 * size).convert("RGB")
        im = ImageOps.contain(im, (size, size))
        canvas = Image.new("RGB", (size, size), (12, 16, 26))
        canvas.paste(im, ((size - im.width) // 2, (size - im.height) // 2))
        canvas.save(out_png, "PNG")
        return True
    except Image.DecompressionBombError:
        raise  # too big for every later use too, so the import must refuse it
    except Exception:
        return False


def _make_collage_thumbnail(paths: list[Path], out_png: Path, size: int = 256) -> bool:
    """Create a crisp 2-up or 2x2 collage thumbnail for compound assets (tilt_set, stereo L/R, frames)."""
    from PIL import Image, ImageDraw

    valid = [p for p in paths if p and p.is_file()]
    if not valid:
        return False
    if len(valid) == 1:
        return _make_media_thumbnail(valid[0], out_png, size=size)
    try:
        canvas = Image.new("RGB", (size, size), (13, 16, 27))
        draw = ImageDraw.Draw(canvas)
        pad = 6
        gap = 4
        if len(valid) == 2:
            cell_w = (size - pad * 2 - gap) // 2
            cell_h = size - pad * 2
            slots = [(pad, pad, cell_w, cell_h), (pad + cell_w + gap, pad, cell_w, cell_h)]
            picks = valid[:2]
        else:
            cell = (size - pad * 2 - gap) // 2
            slots = [
                (pad, pad, cell, cell),
                (pad + cell + gap, pad, cell, cell),
                (pad, pad + cell + gap, cell, cell),
                (pad + cell + gap, pad + cell + gap, cell, cell),
            ]
            # For >4 frames, sample 4 evenly across the sequence
            if len(valid) > 4:
                idxs = [0, len(valid) // 3, (2 * len(valid)) // 3, len(valid) - 1]
                picks = [valid[i] for i in idxs]
            else:
                picks = valid[:4]
        for (x, y, cw, ch), src in zip(slots, picks):
            with Image.open(src) as im:
                im = _shrunk(im, 2 * size).convert("RGB")
                im.thumbnail((cw, ch), Image.Resampling.LANCZOS)
                draw.rectangle([x, y, x + cw - 1, y + ch - 1], fill=(19, 23, 36))
                ox = x + (cw - im.width) // 2
                oy = y + (ch - im.height) // 2
                canvas.paste(im, (ox, oy))
        canvas.save(out_png, "PNG")
        return True
    except Exception:
        return False


_BUILTIN_SEED_VERSION = 2
_BUILTIN_SEED_LOCK = threading.Lock()
_BUILTIN_SEEDED = False


def _seed_single_builtin(
    item_id: str, meta_base: dict[str, Any], file_map: dict[str, Path], thumb_sources: list[Path], is_model: bool = False,
    seed_version: int = _BUILTIN_SEED_VERSION,  # raise for one item when its files change
) -> None:
    item_dir = LIBRARY_DIR / item_id
    meta_file = item_dir / "meta.json"
    old_profiles: list[Any] = []
    if meta_file.exists():
        try:
            existing = json.loads(meta_file.read_text(encoding="utf-8"))
            old_profiles = list(existing.get("profiles") or [])
            if int(existing.get("seed_version") or 0) >= seed_version and (item_dir / "thumb.png").exists():
                return
        except Exception:
            pass
    files_dir = item_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    copied: dict[str, Path] = {}
    for rel, src in file_map.items():
        if not src or not src.is_file():
            return
        dst = files_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied[rel] = dst

    thumb_path = item_dir / "thumb.png"
    has_thumb = False
    if is_model:
        main_p = next(iter(copied.values()))
        if not thumb_path.exists():
            try:
                with MESH_WORK_LOCK:
                    mesh = None
                    try:
                        mesh = load_mesh_with_texture(main_p)
                        meta_base["face_count"] = int(len(mesh.faces))
                        meta_base["has_colors"] = extract_vertex_colors(mesh) is not None
                        render_mesh_thumbnail(mesh, thumb_path, size=256)
                    finally:
                        del mesh
                        release_memory("seed.model")
            except Exception as exc:
                print(f"[library] sample model thumb failed ({item_id}): {exc}", flush=True)
        has_thumb = thumb_path.exists()
    else:
        t_paths = [copied[k] for k in copied if Path(k).name in {p.name for p in thumb_sources}] or list(copied.values())
        if len(thumb_sources) > 1:
            t_paths = [copied[rel] for rel, src in file_map.items() if src in thumb_sources] or t_paths
            has_thumb = _make_collage_thumbnail(t_paths, thumb_path, size=256)
        else:
            first_p = next((copied[rel] for rel, src in file_map.items() if src in thumb_sources), next(iter(copied.values())))
            has_thumb = _make_media_thumbnail(first_p, thumb_path, size=256)

    now = time.time()
    meta: dict[str, Any] = {
        "id": item_id,
        "builtin": True,
        "seed_version": seed_version,
        "source": "sample",
        "source_url": "",
        "author": "HoloBurn",
        "notes": "Built-in sample asset (read-only).",
        "has_thumb": has_thumb,
        "thumb_v": THUMB_VERSION,
        "profiles": old_profiles,
        "created_at": 1700000000.0,
        "updated_at": now,
    }
    meta.update(meta_base)
    tags = list(meta.get("tags") or [])
    if "sample" not in [t.lower() for t in tags]:
        tags.insert(0, "sample")
    meta["tags"] = tags
    _write_library_meta(meta_file, meta)


def _seed_builtin_splat_sample() -> None:
    """Seed the procedural Gaussian Splat sample so the splat render path can be tried without an import."""
    SAMPLE_SPLAT_NAME = "splat-ringed-planet.splat"  # written by sample_gen._make_sample_splat
    src = BUILTIN_SAMPLES_DIR / SAMPLE_SPLAT_NAME
    if not src.is_file():
        return
    item_id = "sample_splat_ringed_planet"
    item_dir = LIBRARY_DIR / item_id
    meta_file = item_dir / "meta.json"
    if meta_file.exists() and (item_dir / "thumb.png").exists():
        return
    files_dir = item_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    dest = files_dir / SAMPLE_SPLAT_NAME
    shutil.copy2(src, dest)
    meta_base: dict[str, Any] = {
        "name": "Ringed Planet (Gaussian Splat)",
        "kind": "model",
        "format": "splat",
        "original_filename": SAMPLE_SPLAT_NAME,
        "model_relpath": SAMPLE_SPLAT_NAME,
        "is_splat": True,
        "has_colors": True,
        "tags": ["sample", "gaussian-splat"],
    }
    thumb_path = item_dir / "thumb.png"
    with MESH_WORK_LOCK:
        cloud = None
        try:
            cloud = load_gaussian_splat(dest)
            meta_base["splat_count"] = int(cloud.orig_count)
            meta_base["face_count"] = int(cloud.orig_count)
            render_splat_thumbnail(cloud, thumb_path, size=256)
        finally:
            del cloud
            release_memory("seed.splat")
    now = time.time()
    meta: dict[str, Any] = {
        "id": item_id,
        "builtin": True,
        "seed_version": _BUILTIN_SEED_VERSION,
        "source": "sample",
        "source_url": "",
        "author": "HoloBurn",
        "notes": "Built-in sample asset (read-only). Procedural 3D Gaussian Splat: banded planet, tilted ring and a moon.",
        "has_thumb": thumb_path.exists(),
        "thumb_v": THUMB_VERSION,
        "profiles": [],
        "created_at": 1700000000.0,
        "updated_at": now,
    }
    meta.update(meta_base)
    _write_library_meta(meta_file, meta)


def _seed_builtin_library_samples() -> None:
    global _BUILTIN_SEEDED
    if _BUILTIN_SEEDED:
        return
    with _BUILTIN_SEED_LOCK:
        if _BUILTIN_SEEDED:
            return
        try:
            ensure_builtin_samples(BUILTIN_SAMPLES_DIR)
            LIBRARY_DIR.mkdir(parents=True, exist_ok=True)

            # 1. Built-in 3D Models from /opt/samples & app/samples
            seen_models: set[str] = set()
            for base in (SAMPLES_DIR, BUILTIN_SAMPLES_DIR):
                if not base.exists():
                    continue
                for p in sorted(base.glob("*")):
                    if not p.is_file() or p.suffix.lower() not in (".obj", ".stl", ".glb", ".gltf", ".ply", ".fbx"):
                        continue
                    if p.name in seen_models:
                        continue
                    seen_models.add(p.name)
                    slug = re.sub(r"[^a-z0-9]+", "_", p.stem.lower()).strip("_") or "model"
                    pretty = p.stem.replace("_", " ").replace("-", " ").title()
                    _seed_single_builtin(
                        f"sample_model_{slug}",
                        {
                            "name": pretty,
                            "kind": "model",
                            "format": p.suffix.lstrip(".").lower(),
                            "original_filename": p.name,
                            "model_relpath": p.name,
                            "tags": ["sample", "3d"],
                        },
                        {p.name: p},
                        [p],
                        is_model=True,
                    )

            # 2. 2D Art Images
            for sid, fname, title in (
                ("sample_art_mandala", "art-mandala.png", "Diffraction Mandala"),
                ("sample_art_spiral", "art-spiral.png", "Optical Spiral"),
            ):
                p = BUILTIN_SAMPLES_DIR / fname
                if p.is_file():
                    _seed_single_builtin(
                        sid,
                        {
                            "name": title,
                            "kind": "image",
                            "format": "png",
                            "original_filename": fname,
                            "asset_relpath": fname,
                            "has_depth": False,
                            "tags": ["sample", "2d-art"],
                        },
                        {fname: p},
                        [p],
                    )

            # 3. Photo + Depth Images (image assets with pre-attached depth maps)
            for sid, prefix, title in (
                ("sample_depth_orb", "depth-orb", "Glowing Floating Orb"),
                ("sample_depth_pyramid", "depth-pyramid", "Stepped Temple Relief"),
                ("sample_depth_crystal", "depth-crystal", "Faceted Crystal Emblem"),
            ):
                img_p = BUILTIN_SAMPLES_DIR / f"{prefix}-img.png"
                dep_p = BUILTIN_SAMPLES_DIR / f"{prefix}-map.png"
                if img_p.is_file() and dep_p.is_file():
                    _seed_single_builtin(
                        sid,
                        {
                            "name": title,
                            "kind": "image",
                            "format": "png",
                            "original_filename": img_p.name,
                            "asset_relpath": "image.png",
                            "depth_relpath": "depth.png",
                            "has_depth": True,
                            "depth_invert": False,
                            "tags": ["sample", "depth"],
                        },
                        {"image.png": img_p, "depth.png": dep_p},
                        [img_p],
                    )

            # 4. Tilt Set (4 angles)
            tilt_ps = [BUILTIN_SAMPLES_DIR / f"tilt-geo-{i}.png" for i in range(1, 5)]
            if all(p.is_file() for p in tilt_ps):
                fmap = {f"frame_{i}.png": p for i, p in enumerate(tilt_ps, start=1)}
                _seed_single_builtin(
                    "sample_tilt_geo4",
                    {
                        "name": "Geometric Shapes (4 Angles)",
                        "kind": "tilt_set",
                        "format": "tilt",
                        "original_filename": "tilt-geo.set",
                        "asset_relpath": "frame_1.png",
                        "frames_relpaths": [f"frame_{i}.png" for i in range(1, 5)],
                        "frame_count": 4,
                        "tags": ["sample", "tilt"],
                    },
                    fmap,
                    tilt_ps,
                )

            # 5. Stereo Assets (SBS & Left+Right)
            for sid, fname, title in (
                ("sample_sbs_pyramid", "sbs-pyramid.png", "3D Stepped Pyramid (SBS)"),
                ("sample_sbs_tunnel", "sbs-tunnel.png", "Concentric Depth Tunnel (SBS)"),
            ):
                p = BUILTIN_SAMPLES_DIR / fname
                if p.is_file():
                    _seed_single_builtin(
                        sid,
                        {
                            "name": title,
                            "kind": "stereo",
                            "stereo_layout": "sbs",
                            "squeezed": False,
                            "cross_eyed": False,
                            "format": "sbs",
                            "original_filename": fname,
                            "asset_relpath": fname,
                            "tags": ["sample", "stereo", "sbs"],
                        },
                        {fname: p},
                        [p],
                    )

            for sid, prefix, title in (
                ("sample_lr_cube", "lr-cube", "Wireframe Cube (Left + Right)"),
                ("sample_lr_rings", "lr-rings", "Floating Concentric Rings (Left + Right)"),
            ):
                lp = BUILTIN_SAMPLES_DIR / f"{prefix}-left.png"
                rp = BUILTIN_SAMPLES_DIR / f"{prefix}-right.png"
                if lp.is_file() and rp.is_file():
                    _seed_single_builtin(
                        sid,
                        {
                            "name": title,
                            "kind": "stereo",
                            "stereo_layout": "lr",
                            "squeezed": False,
                            "cross_eyed": False,
                            "format": "lr",
                            "original_filename": f"{prefix}.stereo",
                            "asset_relpath": "left.png",
                            "left_relpath": "left.png",
                            "right_relpath": "right.png",
                            "tags": ["sample", "stereo", "left-right"],
                        },
                        {"left.png": lp, "right.png": rp},
                        [lp, rp],
                        seed_version=3 if prefix == "lr-cube" else _BUILTIN_SEED_VERSION,  # 3: left and right swapped
                    )

            # 6. Multi-Angle Frame Sets
            for sid, prefix, title in (
                ("sample_frames_cube", "frames-cube", "Wireframe Cube (5 Views)"),
                ("sample_frames_saturn", "frames-saturn", "Tilted Saturn Ring (5 Views)"),
            ):
                fps = [BUILTIN_SAMPLES_DIR / f"{prefix}-{i}.png" for i in range(1, 6)]
                if all(p.is_file() for p in fps):
                    fmap = {f"frame_{i}.png": p for i, p in enumerate(fps, start=1)}
                    _seed_single_builtin(
                        sid,
                        {
                            "name": title,
                            "kind": "frames",
                            "format": "frames",
                            "original_filename": f"{prefix}.frames",
                            "asset_relpath": "frame_1.png",
                            "frames_relpaths": [f"frame_{i}.png" for i in range(1, 6)],
                            "frame_count": len(fps),
                            "tags": ["sample", "multi-angle"],
                        },
                        fmap,
                        fps,
                        seed_version=3,  # 3: the frames now run from the left eye's side
                    )

            # 7. Zoetrope Animations
            for sid, fname, title, fc in (
                ("sample_zoe_bad_apple", "zoe-bad-apple.gif", "Bad Apple!! Silhouette (24f)", 24),
                ("sample_zoe_runner", "zoe-stopmotion-runner.gif", "Stop-Motion Runner (16f)", 16),
                ("sample_zoe_star", "zoe-spinning-star.gif", "Spinning Starburst (36f)", 36),
                ("sample_zoe_rings", "zoe-wave-rings.gif", "Harmonic Wave Rings (36f)", 36),
            ):
                p = BUILTIN_SAMPLES_DIR / fname
                if p.is_file():
                    _seed_single_builtin(
                        sid,
                        {
                            "name": title,
                            "kind": "video",
                            "format": "gif",
                            "frame_count": fc,
                            "original_filename": fname,
                            "asset_relpath": fname,
                            "tags": ["sample", "animation", "zoetrope"],
                        },
                        {fname: p},
                        [p],
                    )
            # 8. Gaussian Splat sample (procedural ringed planet)
            try:
                _seed_builtin_splat_sample()
            except Exception as exc:
                print(f"[library] sample splat seeding failed: {exc}", flush=True)
            _BUILTIN_SEEDED = True
        except Exception as exc:
            print(f"[library] sample seeding error: {exc}", flush=True)


_IMPORT_NAME_TAG_RE = re.compile(
    r"(?:^|\s)[\(\[\{]\s*(?:free\s+)?download(?:\s+available|\s+free)?\s*[\)\]\}]"
    r"|^\s*(?:free\s+)?download\s*[-:|/]+\s*"
    r"|\s*[-:|/]+\s*(?:free\s+)?download\s*$",
    re.IGNORECASE,
)


def _clean_imported_name(raw_name: str) -> str:
    """Strip common Sketchfab '(Download)' / '[Free Download]' tags from imported titles."""
    text = (raw_name or "").strip()
    if not text:
        return ""
    cleaned = _IMPORT_NAME_TAG_RE.sub(" ", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -:|/")
    return cleaned or text


def _file_sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_library_item_by_hash(file_hash: str, tex_hash: str = "") -> Optional[dict[str, Any]]:
    """Return an existing library item with the same main file (and texture), if any.

    Items imported before hashes were stored have no ``sha256`` and never match.
    """
    if not file_hash or not LIBRARY_DIR.exists():
        return None
    for d in LIBRARY_DIR.iterdir():
        mf = d / "meta.json"
        if not d.is_dir() or not mf.exists():
            continue
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if meta.get("sha256") != file_hash or (meta.get("texture_sha256") or "") != tex_hash:
            continue
        rel = meta.get("model_relpath") or meta.get("asset_relpath")
        if _library_file(d / "files", rel):
            return meta
    return None


_ingest_locks_guard = threading.Lock()
_ingest_locks: dict[tuple[str, str], threading.Lock] = {}


def _ingest_library_file(
    src_path: Path,
    orig_name: str,
    tex_upload_path: Optional[Path] = None,
    **fields: Any,
) -> dict[str, Any]:
    """Import one file as a library item. Imports run in threads: two of the same file must end up as one item,
    so the second one waits and then finds the first."""
    tex_hash = _file_sha256(tex_upload_path) if tex_upload_path and tex_upload_path.exists() else ""
    key = (_file_sha256(src_path), tex_hash)
    with _ingest_locks_guard:
        lock = _ingest_locks.setdefault(key, threading.Lock())
    with lock:
        return _create_library_item(src_path, orig_name, tex_upload_path, **fields)


def _unpack_detail(exc: Exception, fallback: str) -> str:
    """`fallback`, unless the archive was refused on purpose: then the reason, which says what to change."""
    if isinstance(exc, ValueError) and str(exc).lower().startswith(("the archive", "archive contains")):
        return f"{fallback.split('. ')[0]}: {exc}."
    return fallback


def _create_library_item(
    src_path: Path,
    orig_name: str,
    tex_upload_path: Optional[Path] = None,
    name: str = "",
    source: str = "upload",
    source_url: str = "",
    author: str = "",
    tags: Optional[list[str]] = None,
    notes: str = "",
) -> dict[str, Any]:
    import tempfile

    if Path(orig_name).suffix.lower() == ".jfif":  # a JPEG under the name Windows often saves it as
        orig_name = str(Path(orig_name).with_suffix(".jpg"))
    ext = Path(orig_name).suffix.lower()
    file_hash = _file_sha256(src_path)
    tex_hash = _file_sha256(tex_upload_path) if tex_upload_path and tex_upload_path.exists() else ""
    existing = _find_library_item_by_hash(file_hash, tex_hash)
    if existing:
        existing["deduped"] = True
        return existing
    item_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    item_dir = LIBRARY_DIR / item_id
    files_dir = item_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    thumb_path = item_dir / "thumb.png"

    display_name = _clean_imported_name((name or "").strip() or Path(orig_name).stem)
    meta: dict[str, Any] = {
        "id": item_id,
        "name": display_name,
        "kind": "model",
        "format": ext.lstrip("."),
        "source": source or "upload",
        "source_url": source_url or "",
        "imported": bool((source and source != "upload") or source_url),
        "author": author or "",
        "tags": [str(t).strip() for t in (tags or []) if str(t).strip()][:12],
        "notes": notes or "",
        "original_filename": orig_name,
        "model_relpath": None,
        "asset_relpath": None,
        "texture_relpath": None,
        "face_count": None,
        "has_colors": False,
        "has_thumb": False,
        "profiles": [],
        "sha256": file_hash,
        "texture_sha256": tex_hash,
        "created_at": time.time(),
        "updated_at": time.time(),
    }

    try:
        if ext == ".zip":
            model_path, auto_tex, arch_info = extract_model_archive(src_path, files_dir)
            meta["kind"] = "model"
            meta["format"] = arch_info["format"]
            meta["model_relpath"] = arch_info["model_relpath"]
            meta["texture_relpath"] = arch_info["texture_relpath"]
            # Auto-detect Sketchfab source URL & author from license.txt / scene.gltf in zip archives
            if not meta.get("source_url"):
                for cand in list(files_dir.rglob("license.txt")) + list(files_dir.rglob("*.gltf")):
                    try:
                        txt = cand.read_text(encoding="utf-8", errors="ignore")[:32768]
                        m_url = re.search(r"https?://sketchfab\.com/(?:3d-models|models)/[^\s\"'<>]+", txt)
                        if m_url:
                            meta["source_url"] = m_url.group(0).rstrip(".,)")
                            meta["source"] = "sketchfab"
                            meta["imported"] = True
                            if "sketchfab" not in [t.lower() for t in meta["tags"]]:
                                meta["tags"].append("sketchfab")
                        if not meta.get("author"):
                            m_auth = re.search(r"(?:Author|author)\s*:\s*([^\n\"\(]+)", txt)
                            if m_auth:
                                meta["author"] = m_auth.group(1).strip()[:80]
                        if meta.get("source_url"):
                            break
                    except Exception:
                        pass
            if tex_upload_path and tex_upload_path.exists():
                tex_dest = files_dir / tex_upload_path.name
                shutil.copy2(tex_upload_path, tex_dest)
                meta["texture_relpath"] = tex_dest.name
                auto_tex = tex_dest
            with MESH_WORK_LOCK:
                if is_gaussian_splat_file(model_path):
                    cloud = None
                    try:
                        cloud = load_gaussian_splat(model_path)
                        meta["is_splat"] = True
                        meta["format"] = cloud.format_name
                        meta["splat_count"] = int(cloud.orig_count)
                        meta["face_count"] = int(cloud.orig_count)
                        meta["has_colors"] = True
                        if "gaussian-splat" not in [t.lower() for t in meta["tags"]]:
                            meta["tags"].append("gaussian-splat")
                        render_splat_thumbnail(cloud, thumb_path, size=256)
                    finally:
                        del cloud
                        release_memory("import.zip_splat")
                else:
                    mesh = None
                    try:
                        with tempfile.TemporaryDirectory() as workd:
                            mesh, struct = load_mesh_and_structure(
                                model_path,
                                texture_path=files_dir / meta["texture_relpath"] if tex_upload_path and meta["texture_relpath"] else None,
                                work_dir=Path(workd),
                                auto_texture_path=auto_tex,
                            )
                        opt_budget = max(15000, min(250000, int(_load_settings().get("model_optimize_budget") or DEFAULT_OPTIMIZE_FACES)))
                        if len(mesh.faces) > max(AUTO_OPTIMIZE_THRESHOLD, int(opt_budget * 1.5)) and not (struct.get("animations") or []):
                            opt_glb = files_dir / "optimized.glb"
                            opt_mesh, orig_faces, after_faces = optimize_mesh_to_glb(
                                mesh, opt_glb, target_faces=opt_budget
                            )
                            del mesh
                            mesh = opt_mesh
                            meta["model_relpath"] = "optimized.glb"
                            meta["texture_relpath"] = None
                            meta["format"] = "glb"
                            meta["original_face_count"] = orig_faces
                            meta["optimized"] = True
                            print(f"[library] auto-optimized '{orig_name}': {orig_faces} -> {after_faces} tris", flush=True)
                        meta["face_count"] = int(len(mesh.faces))
                        meta["has_colors"] = extract_vertex_colors(mesh) is not None
                        render_mesh_thumbnail(mesh, thumb_path, size=256)
                    finally:
                        del mesh
                        release_memory("import.zip_model")
            meta["has_thumb"] = thumb_path.exists()
            meta["thumb_v"] = THUMB_VERSION
        elif ext in MODEL_EXT_PRIORITY:
            dest = files_dir / Path(orig_name).name
            shutil.copy2(src_path, dest)
            meta["kind"] = "model"
            meta["model_relpath"] = dest.name
            tex_dest: Optional[Path] = None
            if tex_upload_path and tex_upload_path.exists():
                tex_dest = files_dir / tex_upload_path.name
                shutil.copy2(tex_upload_path, tex_dest)
                meta["texture_relpath"] = tex_dest.name
            with MESH_WORK_LOCK:
                if is_gaussian_splat_file(dest):
                    cloud = None
                    try:
                        cloud = load_gaussian_splat(dest)
                        meta["is_splat"] = True
                        meta["format"] = cloud.format_name
                        meta["splat_count"] = int(cloud.orig_count)
                        meta["face_count"] = int(cloud.orig_count)
                        meta["has_colors"] = True
                        if "gaussian-splat" not in [t.lower() for t in meta["tags"]]:
                            meta["tags"].append("gaussian-splat")
                        render_splat_thumbnail(cloud, thumb_path, size=256)
                    finally:
                        del cloud
                        release_memory("import.splat")
                else:
                    mesh = None
                    try:
                        with tempfile.TemporaryDirectory() as workd:
                            mesh, struct = load_mesh_and_structure(dest, texture_path=tex_dest, work_dir=Path(workd))
                        opt_budget = max(15000, min(250000, int(_load_settings().get("model_optimize_budget") or DEFAULT_OPTIMIZE_FACES)))
                        if len(mesh.faces) > max(AUTO_OPTIMIZE_THRESHOLD, int(opt_budget * 1.5)) and not (struct.get("animations") or []):
                            opt_glb = files_dir / "optimized.glb"
                            opt_mesh, orig_faces, after_faces = optimize_mesh_to_glb(
                                mesh, opt_glb, target_faces=opt_budget
                            )
                            del mesh
                            mesh = opt_mesh
                            if dest.name != "optimized.glb":
                                dest.unlink(missing_ok=True)
                            if tex_dest and tex_dest.exists():
                                tex_dest.unlink(missing_ok=True)
                            meta["model_relpath"] = "optimized.glb"
                            meta["texture_relpath"] = None
                            meta["format"] = "glb"
                            meta["original_face_count"] = orig_faces
                            meta["optimized"] = True
                            print(f"[library] auto-optimized '{orig_name}': {orig_faces} -> {after_faces} tris", flush=True)
                        meta["face_count"] = int(len(mesh.faces))
                        meta["has_colors"] = extract_vertex_colors(mesh) is not None
                        render_mesh_thumbnail(mesh, thumb_path, size=256)
                    finally:
                        del mesh
                        release_memory("import.model")
            meta["has_thumb"] = thumb_path.exists()
            meta["thumb_v"] = THUMB_VERSION
        elif ext in SAMPLE_VIDEO_EXTS or ext in SAMPLE_IMAGE_EXTS:
            dest = files_dir / Path(orig_name).name
            shutil.copy2(src_path, dest)
            is_video = ext in (".gif", ".mp4", ".webm", ".mov", ".avi", ".apng") or (ext == ".webp" and _is_animated(dest))
            meta["kind"] = "video" if is_video else "image"
            meta["asset_relpath"] = dest.name
            meta["has_thumb"] = _make_media_thumbnail(dest, thumb_path, size=256)
            # The thumbnail is the only decode. OpenCV lacks some video codecs, so ask ffprobe before refusing a video.
            if not meta["has_thumb"] and not (dest.suffix.lower() in (".mp4", ".webm", ".mov", ".avi") and _has_video_stream(dest)):
                raise HTTPException(status_code=400, detail=f"Could not read '{orig_name}': it is damaged or not a picture or video.")
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported file type '{ext}'")
    except (HTTPException, Image.DecompressionBombError):
        shutil.rmtree(item_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(item_dir, ignore_errors=True)
        print(f"[error] Failed to import '{orig_name}': {exc}", flush=True)
        raise HTTPException(status_code=400, detail=_unpack_detail(exc, f"Could not import '{orig_name}'. The file may be damaged or of another type than its name says."))

    _write_library_meta(item_dir / "meta.json", meta)
    return meta


@app.get("/api/library")
async def list_library(kind: Optional[str] = None, q: Optional[str] = None, tag: Optional[str] = None) -> dict[str, Any]:
    await asyncio.to_thread(_seed_builtin_library_samples)
    # Collect linked burn outcomes across all batches keyed by library_item_id
    outcomes_by_item: dict[str, list[dict[str, Any]]] = {}
    try:
        bstore = _load_batches_store()
        for b in bstore.get("batches") or []:
            bid = b.get("id", "")
            bname = b.get("name", "")
            for h in b.get("history") or []:
                lid = h.get("library_item_id")
                if not lid:
                    continue
                outcomes_by_item.setdefault(str(lid), []).append({
                    "id": h.get("id", ""),
                    "batch_id": bid,
                    "batch_name": bname,
                    "outcome": h.get("outcome", "void"),
                    "label": h.get("label", "Disc"),
                    "ts": h.get("ts", 0),
                })
        for arr in outcomes_by_item.values():
            arr.sort(key=lambda x: x.get("ts", 0), reverse=True)
    except Exception:
        outcomes_by_item = {}

    def _matches_kind(meta: dict[str, Any], k: Optional[str]) -> bool:
        if not k or k == "all":
            return True
        mk = meta.get("kind")
        if k == "sample":
            return bool(meta.get("builtin")) or "sample" in [t.lower() for t in (meta.get("tags") or [])]
        if k == "depth":
            return mk == "image" and bool(meta.get("has_depth"))
        if k == "hologram3d":
            return mk in ("model", "stereo", "frames") or (mk == "image" and bool(meta.get("has_depth")))
        if k == "tilt":
            return mk in ("tilt_set", "image")
        return mk == k

    items: list[dict[str, Any]] = []
    if LIBRARY_DIR.exists():
        for d in LIBRARY_DIR.iterdir():
            if not d.is_dir():
                continue
            mf = d / "meta.json"
            if not mf.exists():
                continue
            try:
                meta = json.loads(mf.read_text(encoding="utf-8"))
                if not _matches_kind(meta, kind):
                    continue
                if tag and tag.strip():
                    tl = tag.strip().lower()
                    if tl not in [str(t).lower() for t in (meta.get("tags") or [])]:
                        continue
                if q and q.strip():
                    ql = q.strip().lower()
                    hay = " ".join([
                        meta.get("name", ""),
                        meta.get("author", ""),
                        meta.get("format", ""),
                        meta.get("kind", ""),
                        " ".join(meta.get("tags", [])),
                    ]).lower()
                    if ql not in hay:
                        continue
                meta["burn_outcomes"] = outcomes_by_item.get(str(meta.get("id", "")), [])
                items.append(meta)
            except Exception:
                continue
    # User assets newest first, built-in samples neatly grouped after user assets by name
    items.sort(key=lambda x: (1 if x.get("builtin") else 0, -as_number(x.get("created_at")) if not x.get("builtin") else 0, str(x.get("name", "")).lower()))
    return {"items": items}


@app.post("/api/library/import")
async def import_library_item(
    file: UploadFile = File(...),
    texture_file: Optional[UploadFile] = File(default=None),
    name: str = Form(""),
    source: str = Form("upload"),
    source_url: str = Form(""),
    author: str = Form(""),
    tags: str = Form(""),
    notes: str = Form(""),
) -> dict[str, Any]:
    import tempfile

    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="No file uploaded")
    orig_name = Path(file.filename).name
    ext = Path(orig_name).suffix.lower() or ".bin"
    tmp_main: Optional[Path] = None
    tmp_tex: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
            tmp_main = Path(tf.name)
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                tf.write(chunk)
        if texture_file and texture_file.filename:
            tex_ext = Path(texture_file.filename).suffix.lower() or ".png"
            with tempfile.NamedTemporaryFile(suffix=tex_ext, delete=False) as ttf:
                tmp_tex = Path(ttf.name)
            await _store_upload(texture_file, tmp_tex)
        tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
        meta = await asyncio.to_thread(
            _ingest_library_file,
            tmp_main,
            orig_name=orig_name,
            tex_upload_path=tmp_tex,
            name=name,
            source=source,
            source_url=source_url,
            author=author,
            tags=tag_list,
            notes=notes,
        )
        return {"ok": True, "item": meta}
    finally:
        if tmp_main and tmp_main.exists():
            tmp_main.unlink(missing_ok=True)
        if tmp_tex and tmp_tex.exists():
            tmp_tex.unlink(missing_ok=True)


@app.post("/api/library/import-url")
async def import_library_url(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        import mcp_media
    except ImportError:  # pragma: no cover - package-style import
        from app import mcp_media

    url = str(payload.get("url") or "").strip()
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(status_code=400, detail="Provide a valid http(s) download URL")

    tmp_path: Optional[Path] = None
    try:
        # SSRF-safe fetch (public hosts only, pinned to the validated address, redirects re-checked,
        # no env proxies, 10-minute total deadline): the same path the MCP import tools use.
        try:
            tmp_path, guess_name = await asyncio.to_thread(mcp_media.fetch_public_url, url, 250 * 1024 * 1024)
        except mcp_media.MediaError as exc:  # written for people: say it, with the next step
            raise HTTPException(status_code=400, detail=f"URL import failed: {exc}. Check that it is a direct download link, or download the file and import it.")
        guess_name = guess_name if guess_name != "download" else "model.zip"
        if "." not in guess_name:
            guess_name = f"{guess_name}.zip"
        meta = await asyncio.to_thread(
            _ingest_library_file,
            tmp_path,
            orig_name=guess_name,
            name=str(payload.get("name") or ""),
            source=str(payload.get("source") or "sketchfab"),
            source_url=str(payload.get("source_url") or url),
            author=str(payload.get("author") or ""),
            tags=payload.get("tags") if isinstance(payload.get("tags"), list) else [],
            notes=str(payload.get("notes") or ""),
        )
        return {"ok": True, "item": meta}
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[error] URL import failed: {exc}", flush=True)
        raise HTTPException(status_code=400, detail="Could not import from this address. Check that it is a direct download link, or download the file and import it.")
    finally:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _resolve_public_origin(request: Request) -> str:
    env_url = os.environ.get("HOLOBURN_PUBLIC_URL", "").strip().rstrip("/")
    if env_url:
        return env_url
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc or "localhost:8765").split(",")[0].strip()
    return f"{proto}://{host}".rstrip("/")


def _render_sketchfab_userscript(request: Request) -> str:
    script_path = APP_DIR / "static" / "holoburn-sketchfab.user.js"
    if not script_path.exists():
        raise HTTPException(status_code=404, detail="Userscript not found")
    origin = _resolve_public_origin(request)
    parsed = urlparse(origin)
    host = parsed.hostname or "localhost"
    content = script_path.read_text(encoding="utf-8")
    return content.replace("__HOLOBURN_ORIGIN__", origin).replace("__HOLOBURN_HOST__", host)


@app.get("/holoburn-sketchfab.user.js")
async def get_sketchfab_userscript_inline(request: Request):
    return Response(
        content=_render_sketchfab_userscript(request),
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/library/userscript")
async def get_sketchfab_userscript(request: Request):
    return Response(
        content=_render_sketchfab_userscript(request),
        media_type="application/javascript; charset=utf-8",
        headers={
            "Content-Disposition": 'inline; filename="holoburn-sketchfab.user.js"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/library/{item_id}")
async def get_library_item(item_id: str) -> dict[str, Any]:
    return {"item": _load_library_meta(item_id)}


def _model_render_opts(
    meta: dict[str, Any],
) -> tuple[int, Optional[float], Optional[set[str]], str, float, float, float, Optional[dict[str, float]]]:
    pose_idx = max(0, int(meta.get("pose_index") or 0))
    raw_t = meta.get("pose_time")
    pose_t = max(0.0, min(1.0, float(raw_t))) if raw_t is not None else None
    hidden_list = meta.get("hidden_parts") or []
    hidden_set = {str(x) for x in hidden_list if str(x)} if isinstance(hidden_list, list) and hidden_list else None
    shader = str(meta.get("shader_mode") or "standard").strip().lower()
    if not is_valid_shader_id(shader, DATA_DIR):
        shader = "standard"
    front_yaw = float(meta.get("front_yaw") or 0.0) % 360.0
    if front_yaw > 180.0:
        front_yaw -= 360.0
    front_pitch = max(-90.0, min(90.0, float(meta.get("front_pitch") or 0.0)))
    front_roll = float(meta.get("front_roll") or 0.0) % 360.0
    if front_roll > 180.0:
        front_roll -= 360.0
    crop_box = normalize_crop_box(meta.get("crop_box"))
    return pose_idx, pose_t, hidden_set, shader, front_yaw, front_pitch, front_roll, crop_box


@_library_meta_locked
def _patch_library_meta(item_id: str, payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Apply a PATCH payload to meta.json; returns the meta and whether the thumbnail is now out of date."""
    meta = _load_library_meta(item_id)
    is_builtin = bool(meta.get("builtin"))
    if "name" in payload and str(payload["name"]).strip():
        new_name = str(payload["name"]).strip()
        if is_builtin and new_name != meta.get("name"):
            raise HTTPException(status_code=403, detail="Built-in sample assets cannot be renamed.")
        if not is_builtin:
            meta["name"] = new_name
    if "author" in payload and not is_builtin:
        meta["author"] = str(payload["author"] or "").strip()
    if "notes" in payload and not is_builtin:
        meta["notes"] = str(payload["notes"] or "")
    if "tags" in payload and isinstance(payload["tags"], list) and not is_builtin:
        meta["tags"] = [str(t).strip() for t in payload["tags"] if str(t).strip()][:12]
    if "squeezed" in payload and meta.get("kind") == "stereo" and not is_builtin:
        meta["squeezed"] = bool(payload["squeezed"])
    if "cross_eyed" in payload and meta.get("kind") == "stereo" and not is_builtin:
        meta["cross_eyed"] = bool(payload["cross_eyed"])
    if "depth_invert" in payload and meta.get("kind") == "image" and not is_builtin:
        meta["depth_invert"] = bool(payload["depth_invert"])
    thumb_dirty = False
    if "pose_index" in payload and payload["pose_index"] is not None:
        meta["pose_index"] = max(0, int(payload["pose_index"]))
        thumb_dirty = True
    if "pose_time" in payload:
        meta["pose_time"] = None if payload["pose_time"] is None else max(0.0, min(1.0, float(payload["pose_time"])))
        thumb_dirty = True
    if "hidden_parts" in payload and isinstance(payload["hidden_parts"], list):
        meta["hidden_parts"] = [str(x) for x in payload["hidden_parts"] if str(x)][:128]
        thumb_dirty = True
    if "shader_mode" in payload and is_valid_shader_id(str(payload["shader_mode"]), DATA_DIR):
        new_sh = str(payload["shader_mode"]).strip().lower()
        if meta.get("shader_mode") != new_sh:
            meta["shader_mode"] = new_sh
            thumb_dirty = True
    if "front_yaw" in payload and payload["front_yaw"] is not None:
        fy = round(float(payload["front_yaw"]) % 360.0, 2)
        if fy > 180.0:
            fy -= 360.0
        if abs(float(meta.get("front_yaw") or 0.0) - fy) > 1e-3:
            meta["front_yaw"] = fy
            thumb_dirty = True
    if "front_pitch" in payload and payload["front_pitch"] is not None:
        fp = round(max(-90.0, min(90.0, float(payload["front_pitch"]))), 2)
        if abs(float(meta.get("front_pitch") or 0.0) - fp) > 1e-3:
            meta["front_pitch"] = fp
            thumb_dirty = True
    if "front_roll" in payload and payload["front_roll"] is not None:
        fr = round(float(payload["front_roll"]) % 360.0, 2)
        if fr > 180.0:
            fr -= 360.0
        if abs(float(meta.get("front_roll") or 0.0) - fr) > 1e-3:
            meta["front_roll"] = fr
            thumb_dirty = True
    if "crop_box" in payload:
        new_cb = normalize_crop_box(payload["crop_box"])
        old_cb = normalize_crop_box(meta.get("crop_box"))
        if new_cb != old_cb:
            meta["crop_box"] = new_cb
            thumb_dirty = True
    if thumb_dirty and meta.get("kind") == "model":
        meta["thumb_v"] = 0
    _save_library_meta(item_id, meta)
    return meta, thumb_dirty


@app.patch("/api/library/{item_id}")
async def update_library_item(item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    meta, thumb_dirty = _patch_library_meta(item_id, payload)
    thumb_updated = False
    if thumb_dirty and meta.get("kind") == "model":
        if int(meta.get("face_count") or 0) <= 120_000:
            await asyncio.to_thread(_refresh_model_thumb, item_id)
            meta = _load_library_meta(item_id)
            thumb_updated = True
        else:
            _enqueue_model_thumb_refresh(item_id)
    return {"ok": True, "item": meta, "thumb_updated": thumb_updated}


def _refuse_if_library_item_in_use(item_id: str) -> None:
    """A queued or running build reads the item's files when it runs: they stay until it is over."""
    files_dir = _library_item_dir(item_id) / "files"
    inside = {os.path.join(str(files_dir), ""), os.path.join(os.path.realpath(files_dir), "")}
    for j in list(JOBS.values()):
        if not (j.status in ("queued", "running") or (j.status == "cancelled" and j.started_at is not None and j.finished_at is None)):
            continue
        render = j._frame_render.files.values() if j._frame_render else ()
        used = [*map(str, j.cmd), *(str(p) for p in render if p), json.dumps(j.meta or {}, default=str, ensure_ascii=False)]
        if any(prefix in value for value in used for prefix in inside):
            raise HTTPException(status_code=409, detail=f"This asset is used by a {j.status} job ({j.title}). "
                                "Try again after it finishes, or cancel it.")


@app.delete("/api/library/{item_id}")
async def delete_library_item(item_id: str) -> dict[str, Any]:
    item_dir = _library_item_dir(item_id)
    if not item_dir.exists():
        raise HTTPException(status_code=404, detail="Library item not found")
    try:
        meta = _load_library_meta(item_id)
        if meta.get("builtin"):
            raise HTTPException(status_code=403, detail="Built-in sample assets cannot be deleted.")
    except HTTPException:
        raise
    except Exception:
        pass
    _refuse_if_library_item_in_use(item_id)
    with _LIBRARY_META_LOCK:  # not between another writer's reload and save
        shutil.rmtree(item_dir, ignore_errors=True)
    return {"ok": True}


_thumb_refresh_lock = threading.Lock()
_thumb_refresh_queued: set[str] = set()
_thumb_refresh_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="thumb-refresh")


def _enqueue_model_thumb_refresh(item_id: str) -> None:
    """Queue a single-worker background thumbnail refresh for stale model items."""
    try:
        meta = _load_library_meta(item_id)
    except HTTPException:
        return
    if meta.get("kind") != "model" or int(meta.get("thumb_v") or 1) >= THUMB_VERSION:
        return
    with _thumb_refresh_lock:
        if item_id in _thumb_refresh_queued:
            return
        _thumb_refresh_queued.add(item_id)
    _thumb_refresh_executor.submit(_refresh_model_thumb, item_id)


@app.get("/api/library/{item_id}/thumb")
def get_library_thumb(item_id: str):  # sync: FastAPI runs it in the threadpool (may re-render)
    item_dir = _library_item_dir(item_id)
    thumb = item_dir / "thumb.png"
    if thumb.exists():
        # Serve the existing thumbnail immediately and refresh stale ones one at a time in the background.
        _enqueue_model_thumb_refresh(item_id)
        return FileResponse(thumb, media_type="image/png", headers={"Cache-Control": "no-cache"})
    _refresh_model_thumb(item_id)
    if not thumb.exists():
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    return FileResponse(thumb, media_type="image/png", headers={"Cache-Control": "no-cache"})


# What the page shows straight from a library item. Anything else in there (an imported archive can hold HTML or SVG)
# is only ever a download.
LIBRARY_INLINE_TYPES = {
    ".png": "image/png", ".apng": "image/apng", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".gif": "image/gif", ".bmp": "image/bmp", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
}


def _library_file_response(path: Path) -> FileResponse:
    """A file somebody else may have made: never a live page of HoloBurn, which could act as the owner."""
    headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'"}
    mime = LIBRARY_INLINE_TYPES.get(path.suffix.lower())
    if mime:
        return FileResponse(path, media_type=mime, headers=headers)
    return FileResponse(path, media_type="application/octet-stream", filename=path.name, headers=headers)


@app.get("/api/library/{item_id}/asset")
def get_library_asset_file(item_id: str):
    """Serve the full-resolution image or media file for a library item (used by tab previews)."""
    meta, asset_path, _ = _resolve_library_asset(item_id)
    if meta.get("kind") not in ("image", "video", "stereo", "tilt_set", "frames"):
        raise HTTPException(status_code=400, detail="Direct asset preview is only available for images and media")
    return _library_file_response(asset_path)


@app.get("/api/library/{item_id}/file/{subpath:path}")
def get_library_subfile(item_id: str, subpath: str):
    """Serve an auxiliary file inside a library item's files/ dir (depth.png, frame_N.png, left.png, right.png)."""
    p = _resolve_library_subfile(item_id, subpath)
    return _library_file_response(p)


@app.post("/api/library/{item_id}/depth")
async def attach_library_depth(
    item_id: str,
    depth_file: Optional[UploadFile] = File(default=None),
    source_library_item_id: Optional[str] = Form(default=None),
) -> dict[str, Any]:
    """Attach a custom depth map image onto an Image asset in the Asset Library."""
    meta = _load_library_meta(item_id)
    if meta.get("builtin"):
        raise HTTPException(status_code=403, detail="Built-in sample assets cannot be modified.")
    if meta.get("kind") != "image":
        raise HTTPException(status_code=400, detail="Depth maps can only be attached to Image assets.")
    from PIL import Image
    import io

    out = io.BytesIO()
    if depth_file and depth_file.filename:
        source: Any = depth_file.file
        if not source.read(1):
            raise HTTPException(status_code=400, detail="Uploaded depth map is empty.")
        source.seek(0)
    elif source_library_item_id and source_library_item_id.strip():
        src_meta, source, _ = _resolve_library_asset(source_library_item_id.strip())
        if src_meta.get("kind") != "image":
            raise HTTPException(status_code=400, detail="Selected depth map source is not an image.")
    else:
        raise HTTPException(status_code=400, detail="Provide a depth map file or library image.")

    with Image.open(source) as im:
        _load_upright(im).convert("L").save(out, "PNG")
    return {"ok": True, "item": _record_library_depth(item_id, out.getvalue(), "custom")}


def _picture_paths(files_dir: Path, meta: dict[str, Any]) -> set[Path]:
    """The files that are the asset itself: a depth map is never written over one or deleted with one."""
    rels = [meta.get(k) for k in ("asset_relpath", "model_relpath", "texture_relpath", "left_relpath", "right_relpath")]
    return {(files_dir / r).resolve() for r in [*rels, *(meta.get("frames_relpaths") or [])] if isinstance(r, str) and r and "\0" not in r}


def _free_depth_name(files_dir: Path, meta: dict[str, Any]) -> str:
    """A name for the depth map that no other file of the item has: an upload can itself be called depth.png."""
    own = _picture_paths(files_dir, meta)
    names = itertools.chain(("depth.png", "depth-map.png"), (f"depth-map-{n}.png" for n in itertools.count(2)))
    return next(n for n in names if (files_dir / n).resolve() not in own
                and (n == meta.get("depth_relpath") or not (files_dir / n).exists()))


def _record_library_depth(item_id: str, png_bytes: bytes, engine: str, *, inverted: bool = False) -> dict[str, Any]:
    """Save a depth map onto an item: 404, and nothing written, when it was deleted meanwhile.
    inverted: the map was inverted as it was made, so "Black = Near" must not invert it a second time."""
    def apply(meta: dict[str, Any]) -> None:
        files_dir = _library_item_dir(item_id) / "files"
        files_dir.mkdir(exist_ok=True)
        name = _free_depth_name(files_dir, meta)
        (files_dir / name).write_bytes(png_bytes)
        meta["depth_relpath"] = name
        meta["has_depth"] = True
        meta["depth_engine"] = engine
        # An estimated map is always near = white: a "Black = Near" tick left from an earlier map would turn it around.
        if inverted or engine != "custom":
            meta["depth_invert"] = False
        tags = list(meta.get("tags") or [])
        if "depth" not in [t.lower() for t in tags]:
            tags.append("depth")
        meta["tags"] = tags[:12]

    return _update_library_meta(item_id, apply)


@app.post("/api/library/{item_id}/depth/generate")
async def generate_library_depth(
    item_id: str,
    engine: Optional[str] = Form(default=None),
    contrast: float = Form(1.0),
    near_clip: float = Form(0.0),
    far_clip: float = Form(1.0),
    smooth: float = Form(1.0),
    invert: bool = Form(False),
) -> dict[str, Any]:
    """Generate an AI depth map for an Image asset and persist it directly on the Library item."""
    meta, asset_p, _ = _resolve_library_asset(item_id)
    if meta.get("builtin"):
        raise HTTPException(status_code=403, detail="Built-in sample assets cannot be modified.")
    if meta.get("kind") != "image":
        raise HTTPException(status_code=400, detail="AI depth estimation only applies to Image assets.")
    img_bytes = asset_p.read_bytes()
    if not img_bytes:
        raise HTTPException(status_code=400, detail="Image file is empty.")

    s = _load_settings()
    eff_engine = (engine or s.get("depth_engine") or "auto").strip().lower()
    hf_token = str(s.get("hf_api_token") or "")
    item_dir = _library_item_dir(item_id)
    offload = DepthOffload(s)
    try:
        png_bytes, used_engine, from_cache = await asyncio.to_thread(
            estimate_depth_map,
            img_bytes,
            DATA_DIR,
            engine=eff_engine,
            hf_token=hf_token,
            contrast=contrast,
            near_clip=near_clip,
            far_clip=far_clip,
            smooth=smooth,
            invert=invert,
            library_item_dir=item_dir,
            offload=offload,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        print(f"[error] Depth estimation failed: {exc}", flush=True)
        raise HTTPException(status_code=500, detail="Could not make a depth map. Try again, or upload a depth map of your own.")

    meta = _record_library_depth(item_id, png_bytes, used_engine, inverted=invert is True)
    return {"ok": True, "item": meta, "engine": used_engine, "cached": from_cache, "worker": offload.worker}


@app.delete("/api/library/{item_id}/depth")
async def delete_library_depth(item_id: str) -> dict[str, Any]:
    meta = _load_library_meta(item_id)
    if meta.get("builtin"):
        raise HTTPException(status_code=403, detail="Built-in sample assets cannot be modified.")
    _refuse_if_library_item_in_use(item_id)

    def apply(cur: dict[str, Any]) -> None:
        files_dir = _library_item_dir(item_id) / "files"
        dep_path = _library_file(files_dir, cur.get("depth_relpath"))
        if dep_path and dep_path not in _picture_paths(files_dir, cur):
            dep_path.unlink(missing_ok=True)
        cur["depth_relpath"] = None
        cur["has_depth"] = False
        cur["depth_engine"] = None
        cur["depth_invert"] = False
        cur["tags"] = [t for t in (cur.get("tags") or []) if str(t).lower() != "depth"]

    return {"ok": True, "item": _update_library_meta(item_id, apply)}


def _is_animated(path: Path) -> bool:
    from PIL import Image

    try:
        with Image.open(path) as im:
            return bool(getattr(im, "is_animated", False))
    except (OSError, ValueError):
        return False


def _natural_key(name: str) -> list[Any]:
    """Sort key that puts frame2 before frame10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _zip_frames(raw: Any, limit: int) -> list[Any]:
    """Frames from a ZIP of images, in file-name order; evenly spread when there are more than `limit`."""
    import io
    import zipfile
    from PIL import Image

    with zipfile.ZipFile(raw) as zf:
        infos = sorted(
            (
                i for i in zf.infolist()
                if Path(i.filename).suffix.lower() in (*SAMPLE_IMAGE_EXTS, ".jfif")
                and not i.filename.startswith("__MACOSX/") and not Path(i.filename).name.startswith(".")
            ),
            key=lambda i: _natural_key(i.filename),
        )
        if len(infos) > limit:
            infos = [infos[round(k * (len(infos) - 1) / max(1, limit - 1))] for k in range(limit)]
        if sum(i.file_size for i in infos) > 200 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="The images in the ZIP are too large (over 200 MB unpacked).")
        frames = []
        for info in infos:
            with Image.open(io.BytesIO(zf.read(info))) as im:
                frames.append(_shrunk(im, 1024).convert("RGB"))
    return frames


def _build_compound_item(
    kind: str, name: str, tags: str, notes: str, stereo_layout: str, squeezed: bool, cross_eyed: bool, fps: float,
    source_item_ids: str, files: Optional[list[UploadFile]], left_file: Optional[UploadFile],
    right_file: Optional[UploadFile], sbs_file: Optional[UploadFile], author: str = "",
) -> dict[str, Any]:
    """The work of create_compound_library_item: decoding and encoding pictures, so it runs in a thread."""
    from PIL import Image

    kind = (kind or "").strip().lower()
    if kind not in ("tilt_set", "stereo", "frames", "video"):
        raise HTTPException(status_code=400, detail=f"Unsupported compound asset kind: {kind}")

    item_id = f"item_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    item_dir = _library_item_dir(item_id)
    files_dir = item_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    thumb_path = item_dir / "thumb.png"

    tag_list = [t.strip() for t in re.split(r"[,;]+", tags or "") if t.strip()][:12]
    src_ids = [s.strip() for s in (source_item_ids or "").split(",") if s.strip()]
    up_files = [f for f in (files or []) if f and f.filename]
    now = time.time()

    meta: dict[str, Any] = {
        "id": item_id,
        "name": (name or "").strip() or f"Untitled {kind.replace('_', ' ').title()}",
        "kind": kind,
        "builtin": False,
        "source": "upload",
        "source_url": "",
        "author": author.strip(),
        "tags": tag_list,
        "notes": notes or "",
        "profiles": [],
        "created_at": now,
        "updated_at": now,
    }

    try:
        def _save_img_as_png(up: UploadFile, out_p: Path) -> Path:
            if not up.file.read(1):
                raise HTTPException(status_code=400, detail=f"Empty image file: {up.filename}")
            up.file.seek(0)
            with Image.open(up.file) as im:
                im = _load_upright(im)
                im.convert("RGBA" if im.mode in ("RGBA", "LA") else "RGB").save(out_p, "PNG")
            return out_p

        def _copy_lib_img_as_png(lid: str, out_p: Path) -> Path:
            lmeta, lp, _ = _resolve_library_asset(lid)
            if lmeta.get("kind") != "image":
                raise HTTPException(status_code=400, detail="Only Image assets can be combined into sets.")
            with Image.open(lp) as im:
                im = _load_upright(im)
                im.convert("RGBA" if im.mode in ("RGBA", "LA") else "RGB").save(out_p, "PNG")
            return out_p

        if kind == "stereo":
            layout = "lr" if (stereo_layout or "").strip().lower() == "lr" else "sbs"
            meta["stereo_layout"] = layout
            meta["squeezed"] = bool(squeezed) if layout == "sbs" else False
            meta["cross_eyed"] = bool(cross_eyed) if layout == "sbs" else False
            meta["format"] = layout
            if layout == "sbs":
                cand = sbs_file if (sbs_file and sbs_file.filename) else (up_files[0] if up_files else None)
                out_p = files_dir / "sbs.png"
                if cand:
                    _save_img_as_png(cand, out_p)
                    if not (name or "").strip():
                        meta["name"] = Path(cand.filename or "Stereo SBS").stem
                elif src_ids:
                    _copy_lib_img_as_png(src_ids[0], out_p)
                else:
                    raise HTTPException(status_code=400, detail="Upload a Side-by-Side stereo image.")
                meta["asset_relpath"] = "sbs.png"
                meta["original_filename"] = cand.filename if cand else "sbs.png"
                meta["has_thumb"] = _make_media_thumbnail(out_p, thumb_path, size=256)
            else:
                lf = left_file if (left_file and left_file.filename) else (up_files[0] if len(up_files) >= 1 else None)
                rf = right_file if (right_file and right_file.filename) else (up_files[1] if len(up_files) >= 2 else None)
                lp_out = files_dir / "left.png"
                rp_out = files_dir / "right.png"
                if lf:
                    _save_img_as_png(lf, lp_out)
                elif len(src_ids) >= 1:
                    _copy_lib_img_as_png(src_ids[0], lp_out)
                else:
                    raise HTTPException(status_code=400, detail="Provide both Left and Right eye images.")
                if rf:
                    _save_img_as_png(rf, rp_out)
                elif len(src_ids) >= 2:
                    _copy_lib_img_as_png(src_ids[1], rp_out)
                else:
                    raise HTTPException(status_code=400, detail="Provide both Left and Right eye images.")
                meta["asset_relpath"] = "left.png"
                meta["left_relpath"] = "left.png"
                meta["right_relpath"] = "right.png"
                meta["original_filename"] = "stereo_lr.set"
                meta["has_thumb"] = _make_collage_thumbnail([lp_out, rp_out], thumb_path, size=256)
        elif kind in ("tilt_set", "frames"):
            min_n = 1 if kind == "tilt_set" else 2
            max_n = 4 if kind == "tilt_set" else 7
            saved: list[Path] = []
            for lid in src_ids[:max_n]:
                saved.append(_copy_lib_img_as_png(lid, files_dir / f"frame_{len(saved) + 1}.png"))
            for uf in sorted(up_files, key=lambda x: _natural_key(x.filename or "")):
                if len(saved) >= max_n:
                    break
                saved.append(_save_img_as_png(uf, files_dir / f"frame_{len(saved) + 1}.png"))
            if len(saved) < min_n:
                raise HTTPException(
                    status_code=400,
                    detail=f"Provide at least {min_n} image{'s' if min_n > 1 else ''} (up to {max_n}).",
                )
            rels = [p.name for p in saved]
            meta["asset_relpath"] = rels[0]
            meta["frames_relpaths"] = rels
            meta["frame_count"] = len(rels)
            meta["format"] = "tilt" if kind == "tilt_set" else "frames"
            meta["original_filename"] = f"{meta['name']}.{meta['format']}"
            meta["has_thumb"] = _make_collage_thumbnail(saved, thumb_path, size=256)
        elif kind == "video":
            # Compile ordered uploaded frame sequence into an animated GIF asset for Zoetrope
            if len(up_files) < 2 and len(src_ids) < 2 and not any((u.filename or "").lower().endswith(".zip") for u in up_files):
                raise HTTPException(status_code=400, detail="Select at least 2 ordered frame images to build an animation.")
            pil_frames: list[Any] = []
            max_frames = 36
            for lid in src_ids[:max_frames]:
                lmeta, lp, _ = _resolve_library_asset(lid)
                if lmeta.get("kind") != "image":
                    continue
                with Image.open(lp) as im:
                    pil_frames.append(_shrunk(im, 1024).convert("RGB"))
            for uf in sorted(up_files, key=lambda x: _natural_key(x.filename or "")):
                if len(pil_frames) >= max_frames:
                    break
                if not uf.file.read(1):
                    continue
                uf.file.seek(0)
                if Path(uf.filename or "").suffix.lower() == ".zip":
                    pil_frames += _zip_frames(uf.file, max_frames - len(pil_frames))
                    continue
                with Image.open(uf.file) as im:
                    pil_frames.append(_shrunk(im, 1024).convert("RGB"))
            if len(pil_frames) < 2:
                raise HTTPException(status_code=400, detail="Need at least 2 valid images to compile an animation.")
            base_w, base_h = pil_frames[0].size
            max_dim = 512
            scale = min(1.0, max_dim / float(max(base_w, base_h, 1)))
            tw = max(32, int(round(base_w * scale)))
            th = max(32, int(round(base_h * scale)))
            norm_frames = [f.resize((tw, th), Image.Resampling.LANCZOS) for f in pil_frames]
            gif_path = files_dir / "animation.gif"
            dur_ms = max(40, min(1000, int(round(1000.0 / max(1.0, min(30.0, float(fps or 8.0)))))))
            norm_frames[0].save(
                gif_path,
                save_all=True,
                append_images=norm_frames[1:],
                duration=dur_ms,
                loop=0,
            )
            meta["asset_relpath"] = "animation.gif"
            meta["format"] = "gif"
            meta["frame_count"] = len(norm_frames)
            meta["original_filename"] = "animation.gif"
            meta["has_thumb"] = _make_media_thumbnail(gif_path, thumb_path, size=256)
    except (HTTPException, Image.DecompressionBombError):
        shutil.rmtree(item_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(item_dir, ignore_errors=True)
        print(f"[error] Failed to create asset: {exc}", flush=True)
        raise HTTPException(status_code=400, detail="Could not create the asset. The file may be damaged or of another type than its name says.")

    _write_library_meta(item_dir / "meta.json", meta)
    return {"ok": True, "item": meta}


@app.post("/api/library/create-compound")
async def create_compound_library_item(
    kind: str = Form(...),  # tilt_set | stereo | frames | video
    name: str = Form(""),
    tags: str = Form(""),
    notes: str = Form(""),
    stereo_layout: str = Form("sbs"),  # sbs | lr
    squeezed: bool = Form(False),
    cross_eyed: bool = Form(False),
    fps: float = Form(8.0),
    source_item_ids: str = Form(""),  # comma-separated existing library image IDs
    files: Optional[list[UploadFile]] = File(default=None),
    left_file: Optional[UploadFile] = File(default=None),
    right_file: Optional[UploadFile] = File(default=None),
    sbs_file: Optional[UploadFile] = File(default=None),
    author: str = Form(""),
) -> dict[str, Any]:
    """Create a compound asset (Tilt Set, Stereo SBS/L+R, Multi-Angle Frames, or Frame-Batch Animation)."""
    return await asyncio.to_thread(
        _build_compound_item, kind, name, tags, notes, stereo_layout, squeezed, cross_eyed, fps, source_item_ids,
        files, left_file, right_file, sbs_file, author if isinstance(author, str) else "",
    )


def _render_inputs(meta: dict[str, Any]) -> tuple[Any, ...]:
    """What a model's thumbnail is drawn from."""
    return (meta.get("model_relpath"), *_model_render_opts(meta))


def _refresh_model_thumb(item_id: str) -> None:
    """Re-render a model thumbnail made by an older renderer (once per item)."""
    import tempfile

    stale = False
    try:
        try:
            meta = _load_library_meta(item_id)
        except HTTPException:
            return
        if meta.get("kind") != "model" or int(meta.get("thumb_v") or 1) >= THUMB_VERSION:
            return
        item_dir = _library_item_dir(item_id)
        thumb_path = item_dir / "thumb.png"
        tmp_thumb = item_dir / "thumb.tmp.png"
        inputs: Optional[tuple[Any, ...]] = None
        drawn: dict[str, Any] = {}  # the fields this render owns
        with MESH_WORK_LOCK:
            mesh = None
            try:
                meta = _load_library_meta(item_id)
                if meta.get("kind") != "model" or int(meta.get("thumb_v") or 1) >= THUMB_VERSION:
                    return
                meta, asset_path, auto_tex = _resolve_library_asset(item_id)
                inputs = _render_inputs(meta)
                pose_idx, pose_t, hidden_set, shader_mode, front_yaw, front_pitch, front_roll, crop_box = _model_render_opts(meta)
                if meta.get("is_splat") or is_gaussian_splat_file(asset_path):
                    cloud = load_gaussian_splat(
                        asset_path,
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                        crop_box=crop_box,
                    )
                    render_splat_thumbnail(cloud, tmp_thumb, size=256, shader_mode=shader_mode)
                    os.replace(tmp_thumb, thumb_path)
                    drawn.update(is_splat=True, has_thumb=True, splat_count=int(cloud.orig_count), face_count=int(cloud.orig_count), has_colors=True)
                    del cloud
                else:
                    with tempfile.TemporaryDirectory() as workd:
                        mesh = load_mesh_with_texture(
                            asset_path,
                            work_dir=Path(workd),
                            auto_texture_path=auto_tex,
                            pose_index=pose_idx,
                            pose_time=pose_t,
                            hidden_parts=hidden_set,
                            front_yaw=front_yaw,
                            front_pitch=front_pitch,
                            front_roll=front_roll,
                            crop_box=crop_box,
                        )
                    render_mesh_thumbnail(mesh, tmp_thumb, size=256, shader_mode=shader_mode)
                    os.replace(tmp_thumb, thumb_path)
                    drawn.update(has_thumb=True, face_count=int(len(mesh.faces)), has_colors=extract_vertex_colors(mesh) is not None)
            except Exception as exc:
                tmp_thumb.unlink(missing_ok=True)
                print(f"[library] thumbnail refresh failed for {item_id}: {exc}", flush=True)
            finally:
                del mesh
                release_memory(f"thumb.{item_id}")

        def apply(cur: dict[str, Any]) -> None:
            nonlocal stale
            stale = inputs is not None and _render_inputs(cur) != inputs
            if stale:  # changed while it was drawn: draw it again
                cur["thumb_v"] = 0
                return
            cur.update(drawn)
            cur["thumb_v"] = THUMB_VERSION

        try:
            _update_library_meta(item_id, apply)
        except HTTPException:
            _drop_deleted_item_leftovers(item_id)
    finally:
        with _thumb_refresh_lock:
            _thumb_refresh_queued.discard(item_id)
        if stale:
            _enqueue_model_thumb_refresh(item_id)


@app.post("/api/library/{item_id}/preview")
async def preview_library_item(item_id: str) -> dict[str, Any]:
    import tempfile

    meta, asset_path, auto_tex = _resolve_library_asset(item_id)
    if meta.get("kind") != "model":
        return {"kind": meta.get("kind"), "thumb_url": f"/api/library/{item_id}/thumb", "item": meta}

    def build() -> dict[str, Any]:
        pose_idx, pose_t, hidden_set, _, front_yaw, front_pitch, front_roll, _ = _model_render_opts(meta)
        with MESH_WORK_LOCK:
            if meta.get("is_splat") or is_gaussian_splat_file(asset_path):
                cloud = None
                try:
                    cloud = load_gaussian_splat(
                        asset_path,
                        max_splats=_preview_target_splats(),
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                        crop_box=None,
                    )
                    return build_splat_preview_payload(cloud, max_points=_preview_target_splats())
                finally:
                    del cloud
                    release_memory(f"preview_library_splat.{item_id}")
            mesh = None
            try:
                with tempfile.TemporaryDirectory() as workd:
                    wp = Path(workd)
                    mesh, struct = load_mesh_and_structure(
                        asset_path,
                        work_dir=wp,
                        auto_texture_path=auto_tex,
                        pose_index=pose_idx,
                        pose_time=pose_t,
                        hidden_parts=hidden_set,
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                        crop_box=None,
                    )
                out = _decimate_mesh_for_preview(mesh)
                out["structure"] = struct
                out["model_shaders"] = struct.get("shaders") or []
                return out
            finally:
                del mesh
                release_memory(f"preview_library.{item_id}")

    out = await asyncio.to_thread(build)
    out["item"] = meta
    return out


@app.post("/api/library/{item_id}/auto-level")
async def auto_level_library_item(item_id: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Detect the base/floor plane of a 3D model and straighten pitch/roll to horizontal XZ."""
    import tempfile

    meta, asset_path, auto_tex = _resolve_library_asset(item_id)
    if meta.get("kind") != "model":
        raise HTTPException(status_code=400, detail="Only 3D models support floor leveling")

    pose_idx, pose_t, hidden_set, _, front_yaw, front_pitch, front_roll, _ = _model_render_opts(meta)
    if isinstance(payload, dict):
        if payload.get("front_yaw") is not None:
            front_yaw = float(payload["front_yaw"])
        if payload.get("front_pitch") is not None:
            front_pitch = float(payload["front_pitch"])
        if payload.get("front_roll") is not None:
            front_roll = float(payload["front_roll"])

    def _run_level() -> dict[str, Any]:
        with MESH_WORK_LOCK:
            if meta.get("is_splat") or is_gaussian_splat_file(asset_path):
                cloud = None
                try:
                    cloud = load_gaussian_splat(
                        asset_path,
                        max_splats=80_000,
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                        crop_box=None,
                    )
                    lvl = estimate_splat_floor_straighten(
                        cloud,
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                    )
                    lvl["found"] = bool(lvl.get("method") == "splat-bottom-pca")
                    return lvl
                finally:
                    del cloud
                    release_memory(f"auto_level_splat.{item_id}")
            mesh = None
            try:
                with tempfile.TemporaryDirectory() as workd:
                    mesh = load_mesh_with_texture(
                        asset_path,
                        work_dir=Path(workd),
                        auto_texture_path=auto_tex,
                        pose_index=pose_idx,
                        pose_time=pose_t,
                        hidden_parts=hidden_set,
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                        crop_box=None,
                    )
                return estimate_floor_straighten(
                    mesh,
                    current_yaw=front_yaw,
                    current_pitch=front_pitch,
                    current_roll=front_roll,
                )
            finally:
                del mesh
                release_memory(f"auto_level.{item_id}")

    res = await asyncio.to_thread(_run_level)
    if res.get("found"):
        cur = _update_library_meta(item_id, lambda m: m.update(
            front_yaw=res["front_yaw"], front_pitch=res["front_pitch"], front_roll=res["front_roll"], thumb_v=0,
        ))
        if int(cur.get("face_count") or 0) <= 120_000:
            await asyncio.to_thread(_refresh_model_thumb, item_id)
            cur = _load_library_meta(item_id)
        else:
            _enqueue_model_thumb_refresh(item_id)
        res["item"] = cur
    else:
        res["item"] = meta
    res["ok"] = True
    return res


@app.post("/api/library/{item_id}/pose_vertices")
async def preview_library_pose_vertices(item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Fast pose/frame scrubbing endpoint: returns only normalized Float32 vertices (no texture/face re-transfer)."""
    import base64
    import tempfile
    import numpy as np

    meta, asset_path, auto_tex = _resolve_library_asset(item_id)
    if meta.get("kind") != "model":
        raise HTTPException(status_code=400, detail="Only 3D models support pose vertices")

    base_pose_idx, base_pose_t, hidden_set, _, front_yaw, front_pitch, front_roll, _ = _model_render_opts(meta)
    pose_idx = max(0, int(payload["pose_index"])) if payload.get("pose_index") is not None else base_pose_idx
    pose_t = max(0.0, min(1.0, float(payload["pose_time"]))) if payload.get("pose_time") is not None else base_pose_t
    target_faces = _preview_target_faces()

    def build_verts() -> dict[str, Any]:
        with MESH_WORK_LOCK:
            mesh = None
            try:
                with tempfile.TemporaryDirectory() as workd:
                    wp = Path(workd)
                    mesh = load_mesh_with_texture(
                        asset_path,
                        work_dir=wp,
                        auto_texture_path=auto_tex,
                        pose_index=pose_idx,
                        pose_time=pose_t,
                        hidden_parts=hidden_set,
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                        crop_box=None,
                    )
                verts = np.asarray(mesh.vertices, dtype=np.float32)
                faces = np.asarray(mesh.faces, dtype=np.int32)
                if len(faces) > target_faces:
                    return {"ok": False, "fallback": True}
                vmin = verts.min(axis=0)
                vmax = verts.max(axis=0)
                center = (vmin + vmax) * 0.5
                extent = float((vmax - vmin).max()) or 1.0
                verts = (verts - center) / extent
                used = np.unique(faces.reshape(-1))
                verts = np.ascontiguousarray(verts[used], dtype="<f4")
                return {
                    "ok": True,
                    "vertex_count": int(len(verts)),
                    "vertices_b64": base64.b64encode(verts.tobytes()).decode("ascii"),
                }
            finally:
                del mesh
                release_memory(f"pose_vertices.{item_id}")

    return await asyncio.to_thread(build_verts)


@app.post("/api/library/{item_id}/optimize")
async def optimize_library_item(item_id: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Decimate a library 3D model into a compact binary GLB for fast previews and low-RAM renders."""
    import tempfile

    meta, _, _ = _resolve_library_asset(item_id)
    if meta.get("kind") != "model":
        raise HTTPException(status_code=400, detail="Only 3D models can be optimized")
    if meta.get("builtin"):
        raise HTTPException(status_code=403, detail="Built-in samples cannot be optimized.")
    # The new file is one still pose. Only a caller that told the user so may drop an animation.
    drop_animation = isinstance(payload, dict) and payload.get("drop_animation") is True

    default_budget = max(15000, min(250000, int(_load_settings().get("model_optimize_budget") or DEFAULT_OPTIMIZE_FACES)))
    req_faces = default_budget
    if isinstance(payload, dict) and payload.get("target_faces") is not None:
        try:
            req_faces = max(10000, min(250000, int(payload["target_faces"])))
        except (TypeError, ValueError):
            req_faces = default_budget

    def run_optimize() -> dict[str, Any]:
        item_dir = _library_item_dir(item_id)
        files_dir = item_dir / "files"
        thumb_path = item_dir / "thumb.png"
        tmp_thumb = item_dir / "thumb.tmp.png"
        _refuse_if_library_item_in_use(item_id)
        # A name no upload can have: a failed run deletes its temporary file.
        tmp_glb = files_dir / f"optimized.tmp-{uuid.uuid4().hex[:8]}.glb"
        final_glb = files_dir / "optimized.glb"
        changed = "The model was changed while it was being optimized, so nothing was replaced. Try again."

        def finish_thumbnail(saved: dict[str, Any], draw: Callable[[], None]) -> dict[str, Any]:
            """The new model is already recorded: a failed thumbnail only leaves it to be drawn later."""
            inputs = _render_inputs(saved)
            try:
                draw()
                os.replace(tmp_thumb, thumb_path)
            except Exception as exc:
                tmp_thumb.unlink(missing_ok=True)
                print(f"[library] thumbnail after optimize failed for {item_id}: {exc}", flush=True)
                return saved

            def apply(cur: dict[str, Any]) -> None:
                if _render_inputs(cur) == inputs:
                    cur["has_thumb"] = True
                    cur["thumb_v"] = THUMB_VERSION

            return _update_library_meta(item_id, apply)

        def drop_old(*rels: Any) -> None:
            for rel in rels:
                old_path = _library_file(files_dir, rel)
                if old_path:
                    old_path.unlink(missing_ok=True)

        with MESH_WORK_LOCK:
            # Read again here: another run may have replaced the model while this one waited for the lock.
            _, asset_path, auto_tex = _resolve_library_asset(item_id)
            cur_meta = _load_library_meta(item_id)
            old_rel = cur_meta.get("model_relpath")
            before_bytes = int(asset_path.stat().st_size) if asset_path.exists() else 0
            if cur_meta.get("is_splat") or is_gaussian_splat_file(asset_path):
                tmp_splat = files_dir / f"optimized.tmp-{uuid.uuid4().hex[:8]}.splat"
                final_splat = files_dir / "optimized.splat"
                cloud = None
                try:
                    before_splats, after_splats = prune_splat_to_file(
                        asset_path, tmp_splat, target_splats=req_faces
                    )
                    after_bytes = int(tmp_splat.stat().st_size)

                    def record_splat(cur: dict[str, Any]) -> None:
                        if cur.get("model_relpath") != old_rel:
                            raise HTTPException(status_code=409, detail=changed)
                        _refuse_if_library_item_in_use(item_id)  # a build may have been started meanwhile
                        os.replace(tmp_splat, final_splat)
                        cur.update(
                            is_splat=True, model_relpath="optimized.splat", format="splat",
                            original_face_count=int(cur.get("original_face_count") or before_splats),
                            splat_count=after_splats, face_count=after_splats, has_colors=True, thumb_v=0, optimized=True,
                        )

                    saved = _update_library_meta(item_id, record_splat)

                    def draw_splat() -> None:
                        nonlocal cloud
                        _, _, _, shader_mode, front_yaw, front_pitch, front_roll, crop_box = _model_render_opts(saved)
                        cloud = load_gaussian_splat(
                            final_splat,
                            front_yaw=front_yaw,
                            front_pitch=front_pitch,
                            front_roll=front_roll,
                            crop_box=crop_box,
                        )
                        render_splat_thumbnail(cloud, tmp_thumb, size=256, shader_mode=shader_mode)

                    saved = finish_thumbnail(saved, draw_splat)
                    if old_rel != "optimized.splat":
                        drop_old(old_rel)
                    return {
                        "ok": True,
                        "item": saved,
                        "before_faces": before_splats,
                        "after_faces": after_splats,
                        "before_bytes": before_bytes,
                        "after_bytes": after_bytes,
                    }
                except HTTPException:
                    tmp_splat.unlink(missing_ok=True)
                    _drop_deleted_item_leftovers(item_id)
                    raise
                except Exception as exc:
                    tmp_splat.unlink(missing_ok=True)
                    tmp_thumb.unlink(missing_ok=True)
                    print(f"[error] Gaussian Splat pruning failed: {exc}", flush=True)
                    raise HTTPException(status_code=500, detail="Could not prune this splat. The file was not changed.")
                finally:
                    del cloud
                    release_memory(f"optimize_splat.{item_id}")

            mesh = None
            opt_mesh = None
            try:
                pose_idx, pose_t, hidden_set, shader_mode, front_yaw, front_pitch, front_roll, crop_box = _model_render_opts(cur_meta)

                def baked(meta: dict[str, Any]) -> tuple[Any, ...]:
                    """What ends up inside the new file (the shader does not)."""
                    opts = _model_render_opts(meta)
                    return (meta.get("model_relpath"), *opts[:3], *opts[4:])

                inputs = baked(cur_meta)
                with tempfile.TemporaryDirectory() as workd:
                    mesh, struct = load_mesh_and_structure(
                        asset_path,
                        work_dir=Path(workd),
                        auto_texture_path=auto_tex,
                        pose_index=pose_idx,
                        pose_time=pose_t,
                        hidden_parts=hidden_set,
                        front_yaw=front_yaw,
                        front_pitch=front_pitch,
                        front_roll=front_roll,
                        crop_box=crop_box,
                    )
                if struct.get("animations") and not drop_animation:
                    raise HTTPException(status_code=409, detail="This model is animated, and optimizing would remove the animation. "
                                        "Optimize it on its own in the Asset Library to agree to that.")
                opt_mesh, before_faces, after_faces = optimize_mesh_to_glb(
                    mesh, tmp_glb, target_faces=req_faces
                )
                del mesh
                mesh = None
                after_bytes = int(tmp_glb.stat().st_size)
                has_colors = extract_vertex_colors(opt_mesh) is not None
                lost = [what for what, there in (
                    ("the animation", struct.get("animations")),
                    ("the hidden parts", hidden_set),
                    ("the cropped-away areas", crop_box),
                ) if there]
                old_tex = cur_meta.get("texture_relpath")

                def record(cur: dict[str, Any]) -> None:
                    if baked(cur) != inputs:
                        raise HTTPException(status_code=409, detail=changed)
                    _refuse_if_library_item_in_use(item_id)  # a build may have been started meanwhile
                    os.replace(tmp_glb, final_glb)
                    cur.update(
                        model_relpath="optimized.glb", texture_relpath=None, format="glb",
                        original_face_count=int(cur.get("original_face_count") or before_faces),
                        face_count=after_faces, has_colors=has_colors, thumb_v=0, optimized=True,
                        hidden_parts=[], pose_index=0, pose_time=0.0,
                        front_yaw=0.0, front_pitch=0.0, front_roll=0.0, crop_box=None,
                    )

                # Record the new model before anything can fail, and delete the old files last.
                saved = _update_library_meta(item_id, record)
                saved = finish_thumbnail(saved, lambda: render_mesh_thumbnail(opt_mesh, tmp_thumb, size=256, shader_mode=shader_mode))
                if old_rel != "optimized.glb":
                    drop_old(old_rel)
                drop_old(old_tex)
                return {
                    "ok": True,
                    "item": saved,
                    "before_faces": before_faces,
                    "after_faces": after_faces,
                    "before_bytes": before_bytes,
                    "after_bytes": after_bytes,
                    "warning": f"Removed for good: {', '.join(lost)}. The original file is not kept." if lost else "",
                }
            except HTTPException:
                tmp_glb.unlink(missing_ok=True)
                _drop_deleted_item_leftovers(item_id)
                raise
            except Exception as exc:
                tmp_glb.unlink(missing_ok=True)
                tmp_thumb.unlink(missing_ok=True)
                print(f"[error] Model optimization failed: {exc}", flush=True)
                raise HTTPException(status_code=500, detail="Could not optimize this model. The file was not changed. Try a lower triangle target or import the model again.")
            finally:
                del mesh, opt_mesh
                release_memory(f"optimize.{item_id}")

    return await asyncio.to_thread(run_optimize)


@app.post("/api/library/{item_id}/profiles")
async def save_library_profile(item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    prof_id = str(payload.get("id") or "").strip() or uuid.uuid4().hex[:8]
    prof_name = str(payload.get("name") or "").strip() or "Custom Profile"
    target_tab = str(payload.get("target_tab") or "hologram").strip()
    mode = str(payload.get("mode") or "model").strip()
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    entry = {
        "id": prof_id,
        "name": prof_name,
        "target_tab": target_tab,
        "mode": mode,
        "params": params,
        "updated_at": time.time(),
    }

    def apply(meta: dict[str, Any]) -> None:
        profiles = meta.get("profiles") or []
        for idx, existing in enumerate(profiles):
            if existing.get("id") == prof_id:
                profiles[idx] = entry
                break
        else:
            profiles.append(entry)
        meta["profiles"] = profiles

    meta = _update_library_meta(item_id, apply)
    return {"ok": True, "profile": entry, "item": meta}


@app.delete("/api/library/{item_id}/profiles/{profile_id}")
async def delete_library_profile(item_id: str, profile_id: str) -> dict[str, Any]:
    def drop(m: dict[str, Any]) -> None:
        kept = [p for p in (m.get("profiles") or []) if p.get("id") != profile_id]
        if len(kept) == len(m.get("profiles") or []):
            raise HTTPException(status_code=404, detail="Profile not found")
        m["profiles"] = kept

    meta = _update_library_meta(item_id, drop)
    return {"ok": True, "item": meta}


@app.post("/api/preview/mesh")
async def preview_mesh(
    sample_model: Optional[str] = Form(default=None),
    sample_depth: Optional[str] = Form(default=None),
    sample_frames: Optional[str] = Form(default=None),
    sample_sbs: Optional[str] = Form(default=None),
    sample_two: Optional[str] = Form(default=None),
    library_item_id: Optional[str] = Form(default=None),
    model_file: Optional[UploadFile] = File(default=None),
    texture_file: Optional[UploadFile] = File(default=None),
) -> dict[str, Any]:
    import tempfile

    tmp_path: Optional[Path] = None
    tmp_tex: Optional[Path] = None
    try:
        auto_tex: Optional[Path] = None
        arch_info: Optional[dict[str, Any]] = None
        if texture_file and texture_file.filename:
            tex_ext = Path(texture_file.filename).suffix.lower()
            with tempfile.NamedTemporaryFile(suffix=tex_ext or ".png", delete=False) as ttf:
                tmp_tex = Path(ttf.name)
            await _store_upload(texture_file, tmp_tex)

        with tempfile.TemporaryDirectory() as workd:
            work_path = Path(workd)
            lib_meta: dict[str, Any] = {}
            if model_file and model_file.filename:
                ext = Path(model_file.filename).suffix.lower()
                if ext not in (".obj", ".stl", ".glb", ".gltf", ".splat", ".ply", ".off", ".fbx", ".zip"):
                    raise HTTPException(status_code=400, detail=f"Unsupported 3D model / splat format '{ext}'")
                with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
                    tmp_path = Path(tf.name)
                    while True:
                        chunk = await model_file.read(1024 * 1024)
                        if not chunk:
                            break
                        tf.write(chunk)
                if ext == ".zip":
                    try:
                        target, auto_tex, arch_info = extract_model_archive(tmp_path, work_path / "archive")
                    except Exception as exc:
                        print(f"[error] ZIP archive extraction failed: {exc}", flush=True)
                        raise HTTPException(status_code=400, detail=_unpack_detail(exc, "Could not open the ZIP. Unpack it and import the model file, or download it again."))
                else:
                    target = tmp_path
            elif sample_model:
                target = _resolve_sample(sample_model, (".obj", ".stl", ".glb", ".gltf", ".ply", ".fbx"))
            elif library_item_id:
                lib_meta, target, auto_tex = _resolve_library_asset(library_item_id)
                if lib_meta.get("kind") != "model":
                    raise HTTPException(status_code=400, detail="Selected library item is not a 3D model")
            else:
                raise HTTPException(status_code=400, detail="No model provided")

            pose_idx, pose_t, hidden_set, _, front_yaw, front_pitch, front_roll, crop_box = _model_render_opts(lib_meta)

            def _build_preview() -> tuple[dict[str, Any], dict[str, Any]]:
                with MESH_WORK_LOCK:
                    if lib_meta.get("is_splat") or is_gaussian_splat_file(target):
                        cloud = None
                        try:
                            cloud = load_gaussian_splat(
                                target,
                                max_splats=_preview_target_splats(),
                                front_yaw=front_yaw,
                                front_pitch=front_pitch,
                                front_roll=front_roll,
                                crop_box=crop_box,
                            )
                            out = build_splat_preview_payload(cloud, max_points=_preview_target_splats())
                            return out, {"parts": [], "animations": [], "shaders": []}
                        finally:
                            del cloud
                            release_memory("preview_splat")
                    mesh = None
                    try:
                        mesh, struct = load_mesh_and_structure(
                            target,
                            texture_path=tmp_tex,
                            work_dir=work_path,
                            auto_texture_path=auto_tex,
                            pose_index=pose_idx,
                            pose_time=pose_t,
                            hidden_parts=hidden_set,
                            front_yaw=front_yaw,
                            front_pitch=front_pitch,
                            front_roll=front_roll,
                            crop_box=crop_box,
                        )
                        out = _decimate_mesh_for_preview(mesh)
                        return out, struct
                    finally:
                        del mesh
                        release_memory("preview_mesh")

            # Heavy CPU/RAM work goes to a serialized worker thread so the event loop keeps
            # serving thumbnails and job polls without concurrent memory spikes.
            out, struct = await asyncio.to_thread(_build_preview)

        out["model_shaders"] = struct.get("shaders") or []
        if arch_info:
            out["archive_info"] = arch_info
        return out
    finally:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        if tmp_tex and tmp_tex.exists():
            tmp_tex.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Shader Library API (built-in + custom parametric presets)
# ---------------------------------------------------------------------------


@app.get("/api/shaders")
async def api_list_shaders() -> dict[str, Any]:
    return list_shaders(DATA_DIR)


@app.post("/api/shaders")
async def api_save_shader(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        saved = save_custom_shader(payload, DATA_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"shader": saved, **list_shaders(DATA_DIR)}


@app.post("/api/shaders/import")
async def api_import_shaders(payload: Any = Body(...)) -> dict[str, Any]:
    try:
        imported = import_custom_shaders(payload, DATA_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"imported": imported, "count": len(imported), **list_shaders(DATA_DIR)}


@app.delete("/api/shaders/{shader_id}")
async def api_delete_shader(shader_id: str) -> dict[str, Any]:
    try:
        deleted = delete_custom_shader(shader_id, DATA_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Custom shader not found")
    return {"deleted": shader_id, **list_shaders(DATA_DIR)}


# ---------------------------------------------------------------------------
# Projects API (Saved Projects & Portable .holoburn Bundles)
# ---------------------------------------------------------------------------


@app.get("/api/projects")
async def api_list_projects() -> dict[str, Any]:
    return {"projects": list_projects(DATA_DIR, LIBRARY_DIR)}


@app.get("/api/projects/{project_id}")
async def api_get_project(project_id: str) -> dict[str, Any]:
    proj = load_project(DATA_DIR, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return proj


@app.post("/api/projects")
async def api_save_project(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        saved = save_project(DATA_DIR, LIBRARY_DIR, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"project": saved, "projects": list_projects(DATA_DIR, LIBRARY_DIR)}


@app.patch("/api/projects/{project_id}")
async def api_update_project(project_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    existing = load_project(DATA_DIR, project_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Project not found")
    merged = {**existing, **payload, "id": project_id}
    if not payload.get("auto"):
        merged.pop("auto", None)  # an edit or rename makes an automatic project the owner's
    try:
        saved = save_project(DATA_DIR, LIBRARY_DIR, merged, keep_date=set(payload) == {"name"})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"project": saved, "projects": list_projects(DATA_DIR, LIBRARY_DIR)}


@app.delete("/api/projects/{project_id}")
async def api_delete_project(project_id: str) -> dict[str, Any]:
    try:
        deleted = delete_project(DATA_DIR, project_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"deleted": project_id, "projects": list_projects(DATA_DIR, LIBRARY_DIR)}


@app.get("/api/projects/{project_id}/thumbnail")
async def api_project_thumbnail(project_id: str) -> FileResponse:
    proj = load_project(DATA_DIR, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    p = DATA_DIR / "projects" / Path(project_id).name / "thumb.png"
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    return FileResponse(p, media_type="image/png")


@app.get("/api/projects/{project_id}/export")
async def api_export_project(project_id: str) -> Response:
    proj = load_project(DATA_DIR, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    custom_shader = None
    sid = proj.get("shader_id") or (proj.get("params") or {}).get("shader_mode")
    if sid:
        sh = get_shader(str(sid), DATA_DIR)
        if sh and not sh.get("builtin"):
            custom_shader = sh
    thumb_p = DATA_DIR / "projects" / Path(project_id).name / "thumb.png"
    data = await asyncio.to_thread(
        build_holoburn_bundle,
        DATA_DIR,
        LIBRARY_DIR,
        proj,
        custom_shader,
        thumb_p if thumb_p.is_file() else None,
    )
    fname = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(proj.get("name") or project_id)).strip("-") or "project"
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}.holoburn"'},
    )


@app.post("/api/projects/export")
async def api_export_unsaved_project(payload: dict[str, Any] = Body(...)) -> Response:
    """"Export .holoburn" in the web app: the form as it is now. Nothing is saved."""
    custom_shader = None
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    sid = payload.get("shader_id") or params.get("shader_mode")
    if sid:
        sh = get_shader(str(sid), DATA_DIR)
        if sh and not sh.get("builtin"):
            custom_shader = sh
    try:
        name, data = await asyncio.to_thread(unsaved_bundle, LIBRARY_DIR, payload, custom_shader)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    fname = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-") or "project"
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}.holoburn"'},
    )


@app.post("/api/projects/import")
async def api_import_project(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.file.read(1):
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    file.file.seek(0)
    try:
        saved = await asyncio.to_thread(
            import_holoburn_bundle,
            DATA_DIR,
            LIBRARY_DIR,
            file.file,
            lambda sh: restore_custom_shader(sh, DATA_DIR),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"project": saved, "projects": list_projects(DATA_DIR, LIBRARY_DIR)}


@app.get("/api/outputs/{item_id}/project")
async def api_get_output_project(item_id: str) -> dict[str, Any]:
    target_dir = (OUTPUTS_DIR / Path(item_id).name).resolve()
    if target_dir.parent != OUTPUTS_DIR.resolve() or not target_dir.is_dir():
        raise HTTPException(status_code=404, detail="Output not found")
    pf = target_dir / "project.json"
    if not pf.is_file():
        raise HTTPException(status_code=404, detail="No saved project state for this output")
    return json.loads(pf.read_text(encoding="utf-8"))


@app.get("/api/outputs/{item_id}/export-project")
async def api_export_output_project(item_id: str) -> Response:
    target_dir = (OUTPUTS_DIR / Path(item_id).name).resolve()
    if target_dir.parent != OUTPUTS_DIR.resolve() or not target_dir.is_dir():
        raise HTTPException(status_code=404, detail="Output not found")
    pf = target_dir / "project.json"
    if not pf.is_file():
        raise HTTPException(status_code=404, detail="No saved project state for this output")
    proj = json.loads(pf.read_text(encoding="utf-8"))
    custom_shader = None
    sid = proj.get("shader_id") or (proj.get("params") or {}).get("shader_mode")
    if sid:
        sh = get_shader(str(sid), DATA_DIR)
        if sh and not sh.get("builtin"):
            custom_shader = sh
    previews = sorted(target_dir.glob("*.png"))
    thumb_p = previews[0] if previews else None
    data = await asyncio.to_thread(
        build_holoburn_bundle,
        DATA_DIR,
        LIBRARY_DIR,
        proj,
        custom_shader,
        thumb_p,
    )
    fname = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(proj.get("name") or item_id)).strip("-") or "project"
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}.holoburn"'},
    )



# ---------------------------------------------------------------------------
# Photo-to-Depth AI API (Local Depth-Anything-V2 ONNX + HuggingFace API)
# ---------------------------------------------------------------------------


@app.get("/api/depth/status")
async def api_depth_status() -> dict[str, Any]:
    s = _load_settings()
    return {
        **depth_status(DATA_DIR, str(s.get("hf_api_token") or "")),
        "configured_engine": s.get("depth_engine", "auto"),
    }


@app.post("/api/depth/estimate")
async def api_depth_estimate(
    image_file: Optional[UploadFile] = File(default=None),
    library_item_id: Optional[str] = Form(default=None),
    engine: Optional[str] = Form(default=None),
    contrast: float = Form(1.0),
    near_clip: float = Form(0.0),
    far_clip: float = Form(1.0),
    smooth: float = Form(1.0),
    invert: bool = Form(False),
) -> Response:
    lib_dir: Optional[Path] = None
    if image_file and image_file.filename:
        img_bytes = await image_file.read()
    elif library_item_id and library_item_id.strip():
        lib_meta, asset_p, _ = _resolve_library_asset(library_item_id.strip())
        if lib_meta.get("kind") != "image":
            raise HTTPException(status_code=400, detail="Selected library item is not an image.")
        img_bytes = asset_p.read_bytes()
        lib_dir = LIBRARY_DIR / Path(library_item_id.strip()).name
    else:
        raise HTTPException(status_code=400, detail="Upload a picture or select a library image first.")

    if not img_bytes:
        raise HTTPException(status_code=400, detail="Image file is empty.")

    s = _load_settings()
    eff_engine = (engine or s.get("depth_engine") or "auto").strip().lower()
    hf_token = str(s.get("hf_api_token") or "")

    try:
        png_bytes, used_engine, from_cache = await asyncio.to_thread(
            estimate_depth_map,
            img_bytes,
            DATA_DIR,
            engine=eff_engine,
            hf_token=hf_token,
            contrast=contrast,
            near_clip=near_clip,
            far_clip=far_clip,
            smooth=smooth,
            invert=invert,
            library_item_dir=lib_dir,
            offload=DepthOffload(s),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        print(f"[error] Depth estimation failed: {exc}", flush=True)
        raise HTTPException(status_code=500, detail="Could not make a depth map. Try again, or upload a depth map of your own.")

    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "X-Depth-Engine": used_engine,
            "X-Depth-Cache": "hit" if from_cache else "miss",
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Optional BYOK Generative AI 3D / Holo Art Assistant (M3.3)
# ---------------------------------------------------------------------------


@app.get("/api/ai/status")
async def api_ai_status() -> dict[str, Any]:
    return ai_status_summary(_load_settings())


@app.post("/api/ai/test")
async def api_ai_test(payload: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
    cfg = _load_settings()
    if isinstance(payload, dict):
        for kind in ("image", "3d"):  # a saved key goes only to the provider it was saved for
            provider = payload.get(f"ai_{kind}_provider")
            if provider is not None and str(provider).strip().lower() != str(cfg.get(f"ai_{kind}_provider") or "").strip().lower():
                cfg[f"ai_{kind}_api_key"] = ""
        for k in (
            "ai_enabled",
            "ai_image_provider",
            "ai_image_api_key",
            "ai_image_model",
            "ai_image_endpoint",
            "ai_3d_provider",
            "ai_3d_api_key",
            "ai_3d_model",
            "ai_3d_endpoint",
        ):
            if k in payload and payload[k] is not None:
                cfg[k] = payload[k]
    return await asyncio.to_thread(test_ai_configuration, cfg)


@app.post("/api/ai/generate-art")
async def api_ai_generate_art(
    prompt: str = Form(...),
    name: str = Form(""),
    tags: str = Form(""),
    optimize_for_holo: bool = Form(True),
    auto_depth: bool = Form(True),
) -> dict[str, Any]:
    """Generate a high-contrast Holo Art PNG via BYOK AI, import to Asset Library, and optionally run Depth Anything V2."""
    import tempfile

    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise HTTPException(status_code=400, detail="Enter a prompt to generate Holo Art.")
    s = _load_settings()
    if not s.get("ai_enabled"):
        raise HTTPException(status_code=400, detail="BYOK Generative AI is disabled. Enable it in Settings → AI Providers (BYOK).")

    try:
        png_bytes, gen_info = await asyncio.to_thread(
            generate_holo_art_image,
            clean_prompt,
            s,
            optimize_for_holo=bool(optimize_for_holo),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"AI Holo Art generation failed: {exc}")

    display_name = (name or "").strip() or (clean_prompt[:44].strip() + ("…" if len(clean_prompt) > 44 else ""))
    slug = slugify(display_name, "ai-holo-art")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    for t in ("ai", "holo-art", gen_info.get("provider", "ai")):
        if t and t.lower() not in [x.lower() for x in tag_list]:
            tag_list.append(t)

    tmp_png: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_png = Path(tf.name)
            tf.write(png_bytes)
        meta = await asyncio.to_thread(
            _ingest_library_file,
            tmp_png,
            orig_name=f"{slug}.png",
            name=display_name,
            source="ai",
            author=f"AI ({gen_info.get('provider', 'byok')})",
            tags=tag_list[:12],
            notes=f"Prompt: {clean_prompt}",
        )
    finally:
        if tmp_png and tmp_png.exists():
            tmp_png.unlink(missing_ok=True)

    depth_attached = False
    depth_error = ""
    if auto_depth:
        try:
            item_dir = _library_item_dir(meta["id"])
            eff_engine = str(s.get("depth_engine") or "auto").strip().lower()
            hf_token = str(s.get("hf_api_token") or "")
            dep_bytes, used_engine, _ = await asyncio.to_thread(
                estimate_depth_map,
                png_bytes,
                DATA_DIR,
                engine=eff_engine,
                hf_token=hf_token,
                contrast=1.15,
                near_clip=0.0,
                far_clip=1.0,
                smooth=1.0,
                invert=False,
                library_item_dir=item_dir,
                offload=DepthOffload(s),
            )
            meta = _record_library_depth(meta["id"], dep_bytes, used_engine)
            depth_attached = True
        except Exception as exc:
            depth_error = str(exc)

    return {
        "ok": True,
        "item": meta,
        "generation": gen_info,
        "depth_attached": depth_attached,
        "depth_error": depth_error,
    }


MAX_AI_3D = 3  # at the same time: each is a paid request and holds a worker thread for up to 30 minutes
_AI_3D_WAITING: list[tuple[threading.Thread, dict[str, Any]]] = []  # who waits for the provider, with the job's meta


def _ai_3d_open() -> int:
    """AI 3D requests that are not over: unfinished jobs, and cancelled ones whose provider has not answered yet."""
    unfinished = {id(j.meta) for j in list(JOBS.values()) if j.kind == "ai-3d" and j.finished_at is None}
    return len(unfinished | {id(m) for t, m in list(_AI_3D_WAITING) if t.is_alive()})


@app.post("/api/ai/generate-3d")
async def api_ai_generate_3d(
    prompt: str = Form(""),
    name: str = Form(""),
    tags: str = Form(""),
    ref_library_item_id: Optional[str] = Form(default=None),
    ref_image: Optional[UploadFile] = File(default=None),
) -> dict[str, Any]:
    """Start a tracked background job to generate a 3D GLB mesh via BYOK AI and import it into Asset Library."""
    import mimetypes
    import tempfile

    clean_prompt = (prompt or "").strip()
    s = _load_settings()
    if not s.get("ai_enabled"):
        raise HTTPException(status_code=400, detail="BYOK Generative AI is disabled. Enable it in Settings → AI Providers (BYOK).")

    ref_bytes: Optional[bytes] = None
    ref_mime = "image/png"
    ref_label = ""
    if ref_image and ref_image.filename:
        ref_bytes = await ref_image.read()
        ref_mime = ref_image.content_type or mimetypes.guess_type(ref_image.filename)[0] or "image/png"
        ref_label = Path(ref_image.filename).stem
    elif ref_library_item_id and ref_library_item_id.strip():
        rmeta, rpath, _ = _resolve_library_asset(ref_library_item_id.strip())
        if rmeta.get("kind") != "image":
            raise HTTPException(status_code=400, detail="Reference library item must be an Image asset.")
        ref_bytes = rpath.read_bytes()
        ref_mime = mimetypes.guess_type(str(rpath))[0] or "image/png"
        ref_label = str(rmeta.get("name") or "ref")

    if not clean_prompt and not ref_bytes:
        raise HTTPException(status_code=400, detail="Provide a prompt and/or a reference image to generate a 3D mesh.")

    display_name = (name or "").strip() or (
        (clean_prompt[:44].strip() + ("…" if len(clean_prompt) > 44 else "")) if clean_prompt else f"{ref_label} 3D"
    )
    slug = slugify(display_name, "ai-3d-mesh")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    provider = str(s.get("ai_3d_provider") or "meshy").strip().lower()
    for t in ("ai", "ai-3d", provider):
        if t and t.lower() not in [x.lower() for x in tag_list]:
            tag_list.append(t)

    meta_holder: dict[str, Any] = {"name": display_name, "provider": provider}

    def _fetch_and_import(emit: Any, is_cancelled: Any) -> None:
        glb_bytes, gen_info = generate_3d_mesh_glb(
            clean_prompt,
            s,
            ref_image_bytes=ref_bytes,
            ref_image_mime=ref_mime,
            log_cb=emit,
        )
        emit(f"[ai3d] Received GLB ({len(glb_bytes) / 1024:.1f} KiB) — importing into Asset Library...")
        tmp_glb: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".glb", delete=False) as tf:
                tmp_glb = Path(tf.name)
                tf.write(glb_bytes)
            lib_meta = _ingest_library_file(
                tmp_glb,
                orig_name=f"{slug}.glb",
                name=display_name,
                source="ai",
                author=f"AI ({gen_info.get('provider', provider)})",
                tags=tag_list[:12],
                notes=(f"Prompt: {clean_prompt}" if clean_prompt else f"Image-to-3D from {ref_label}")
                + ("\nAdded after its job was cancelled: the provider already had the request." if is_cancelled() else ""),
            )
            meta_holder["library_item_id"] = lib_meta["id"]
            meta_holder["library_item_name"] = lib_meta["name"]
            emit(f"[ai3d] Saved '{lib_meta['name']}' to Asset Library (id={lib_meta['id']}).")
        finally:
            if tmp_glb and tmp_glb.exists():
                tmp_glb.unlink(missing_ok=True)

    def _run_ai_3d(emit: Any, is_cancelled: Any) -> None:
        if is_cancelled():  # nothing was sent yet, so nothing is paid
            return
        emit(f"[ai3d] Generating 3D GLB mesh via {provider}...")
        meta_holder["submitted"] = True
        done, failed = threading.Event(), []

        def say(line: str) -> None:
            try:
                emit(line)
            except RuntimeError:  # the server is stopping
                pass

        # The request is paid for once sent, so waiting and importing have their own thread: Cancel only ends the job,
        # which frees the queue, and the thread still brings the model in (within the provider's time limit).
        def wait_for_model() -> None:
            try:
                _fetch_and_import(say, is_cancelled)
                if is_cancelled():
                    logging.getLogger("holoburn").warning("[ai3d] '%s' was cancelled; its model is in the Asset Library (id %s).",
                                                          display_name, meta_holder.get("library_item_id"))
            except Exception as exc:
                failed.append(exc)
                if is_cancelled():
                    msg = f"[ai3d] '{display_name}' was cancelled and the model could not be fetched afterwards: {exc}"
                    logging.getLogger("holoburn").warning("%s", msg)
                    say(msg)
            finally:
                done.set()

        waiter = threading.Thread(target=wait_for_model, name="ai-3d-wait", daemon=True)
        waiter.start()
        _AI_3D_WAITING[:] = [(t, m) for t, m in _AI_3D_WAITING if t.is_alive()] + [(waiter, meta_holder)]
        while not done.wait(0.2):
            if is_cancelled():
                say("[ai3d] Cancelled. The request was already sent to the provider, so HoloBurn keeps waiting and adds "
                    "the model to the Asset Library when it comes. The provider may charge for it.")
                return
        if failed:
            raise failed[0]

    if _ai_3d_open() >= MAX_AI_3D:
        raise HTTPException(status_code=429, detail=f"{MAX_AI_3D} AI 3D models are already being made (a cancelled one counts until "
                                                    "the provider answers). Wait for one to finish, then try again.")
    job = start_job(
        kind="ai-3d",
        title=f"AI 3D Mesh: {display_name}",
        cmd=[],
        cwd=DATA_DIR,
        uses_drive=False,
        meta=meta_holder,
        py_task=_run_ai_3d,
    )
    return {"ok": True, "job_id": job.id, "job": job.to_dict()}


# ───────────────────────── Mixtape Mode (M4.1 Hybrid ISO-9660 + Joliet) ─────────────────────────

_MIXTAPE_LOCK = threading.Lock()
DVD_WORK_DIR = "dvd-work"  # in MIXTAPE_DIR: the DVD conversion's files, removed after every job
DVD_PRESET_PROBLEM = "A disc that also plays in a DVD player needs a single layer DVD preset (not CD, Blu-ray or dual layer)."
DVD_TOOLS_PROBLEM = "A disc that also plays in a DVD player needs ffmpeg and dvdauthor, which this server does not have. Install both on the server that runs HoloBurn."


BD_SMALL_IMAGE_PROBLEM = (
    "This Blu-ray image is smaller than a full disc, so its outer edge is not where an outer ring would be written and "
    "the files would land in the picture. Use the inner ring, or build the disc again with Disc Layout set to "
    "Full 25 GB Disc or with the Mixtape turned on."
)


def _bd_full_sectors(preset: str) -> int:
    """The sectors of a full Blu-ray image for this preset (0 when it is no Blu-ray preset)."""
    if not is_bdr_preset(preset, PRESETS_DIR):
        return 0
    try:
        total = int(load_bdr_preset_geometry(preset, PRESETS_DIR)["total_sectors"])
    except ValueError:  # its preset file is gone
        return 0
    return min(total, CLUSTERS_PER_LAYER * SECTORS_PER_CLUSTER)  # a full build writes one layer


def _placed_by_radius_sectors(preset: str, zone: str, hidden: bool) -> Optional[int]:
    """The sectors a new Blu-ray image will have when its files need their exact radius (None: as the preset says)."""
    return _bd_full_sectors(preset) or None if hidden or zone == "middle" else None


def _mixtape_needs_full_bdr(mix_spec: Optional[dict[str, Any]]) -> bool:
    """Whether a Blu-ray build must write the whole disc, so that the files lie at the radii of the layout."""
    return bool(mix_spec and (mix_spec["zone"] != "inner" or mix_spec.get("hidden") or mix_spec.get("bd_player")))


def _dvd_problem(preset: str, iso_sectors: Optional[int] = None) -> Optional[str]:
    """Why "Also play in a DVD player" can't be used here (None when it can)."""
    if not dvd_video.tools_available():
        return DVD_TOOLS_PROBLEM
    if media_kinds.preset_media(preset, PRESETS_DIR) != "dvd":
        return DVD_PRESET_PROBLEM
    sectors = iso_sectors or disc_geometry_for_preset(preset, presets_dir=PRESETS_DIR).get("total_sectors") or 0
    return DVD_PRESET_PROBLEM if sectors > dvd_video.MAX_SECTORS else None


CD_PLAYER_APPLY_REFUSED = (
    "Music for CD players can only be added while a disc is built. Build the disc again with this Mixtape turned on, "
    "or turn CD player off to add the files as data."
)


BD_PLAYER_HIDDEN = "A disc that plays in a Blu-ray player cannot run the picture through the files. Turn one of the two off."
CD_PLAYER_HIDDEN = "A disc that plays in a CD player cannot run the picture through the files. Turn one of the two off."


def _hidden_problem(preset: str, options: dict[str, Any]) -> Optional[str]:
    """Why the picture can't run through the files here (None when it can). `options`: dvd_player, cd_player and bd_player."""
    if media_kinds.preset_media(preset, PRESETS_DIR) == "cd":
        return CD_HIDDEN
    if options.get("dvd_player"):
        return DVD_PLAYER_HIDDEN
    if options.get("bd_player"):
        return BD_PLAYER_HIDDEN
    return CD_PLAYER_HIDDEN if options.get("cd_player") else None


def _cd_player_problem(preset: str, files: list[dict[str, Any]]) -> Optional[str]:
    """Why "This disc plays in a CD player" can't be used here (None when it can)."""
    if media_kinds.preset_media(preset, PRESETS_DIR) != "cd":
        return audio_cd.PRESET_PROBLEM
    if not audio_cd.tools_available():
        return audio_cd.TOOLS_PROBLEM
    return audio_cd.TREE_REFUSED if _has_tree(files) else None


def _cd_player_album(preset: str, files: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the build plan, audio_cd.check_songs) of the staged files, in their order. HTTPException without a usable CD preset."""
    plan = _cd_build_plan(preset)
    paths = [(str(f.get("name") or ""), Path(f["source_path"]) if f.get("source_path") else _resolve_staged_file_path(f)) for f in files]
    return plan, audio_cd.check_songs(
        [(n, p) for n, p in paths if p], plan["geo"], image_sectors=plan["sectors"], capacity_sectors=plan["capacity_sectors"],
    )


def _cd_player_bands(plan: dict[str, Any], album: dict[str, Any]) -> list[dict[str, Any]]:
    """The songs as an inner data ring. 0.1 mm of slack: a song's header is not exact."""
    if album["picture_from_mm"] is None:
        return []
    return [{"zone": "inner", "r0_mm": round(plan["geo"]["r0"], 2), "r1_mm": round(album["picture_from_mm"] + 0.1, 2)}]


def _cd_player_layout(preset: str, files: list[dict[str, Any]], plan: dict[str, Any], album: dict[str, Any]) -> dict[str, Any]:
    """compute_mixtape_layout with the songs as music tracks instead of files."""
    layout = compute_mixtape_layout(files, preset=preset, zone="inner", include_guide=False, presets_dir=PRESETS_DIR, iso_total_sectors=plan["sectors"])
    n, r0, r1 = plan["sectors"], round(plan["geo"]["r0"], 2), round(plan["geo"]["r1"], 2)
    bands = _cd_player_bands(plan, album)
    edge = bands[0]["r1_mm"] if bands else r0
    start = round(n * (1 - album["area_left"])) if bands else 0
    for b in bands:
        b.update(lba_start=0, lba_end=start - 1, bytes=layout["data_bytes"])
    pct = round(100 * start / n, 2)
    layout.update(
        bands=bands, data_band_mm=[r0, edge], holo_band_mm=[edge, r1], data_width_mm=round(edge - r0, 2), holo_width_mm=round(r1 - edge, 2),
        data_lba_range=[0, max(0, start - 1)], holo_lba_range=[start, n - 1], data_sectors=start, metadata_sectors=0,
        free_hologram_sectors=n - start, free_hologram_bytes=(n - start) * SECTOR_SIZE, data_pct=pct, holo_pct=round(100 - pct, 2),
        fits=not album["error"], overflow_bytes=0, limit_error=album["error"], low_holo_warning=r1 - edge < 10.0,
    )
    return layout


def _cd_player_spec(out_dir: Path, out_iso: Path, preset: str, name: str, files: list[dict[str, Any]]) -> dict[str, Any]:
    """The Mixtape spec of a CD with music tracks, or HTTPException with why it can't be built. Its guide, ring and size
    limits do not count: the songs always lie at the hub."""
    if problem := _cd_player_problem(preset, files):
        raise HTTPException(status_code=400, detail=problem)
    plan, album = _cd_player_album(preset, files)
    if album["error"]:
        raise HTTPException(status_code=400, detail=album["error"])
    return {
        "cd_player": True, "out_dir": str(out_dir), "out_iso": str(out_iso), "preset": preset, "zone": "inner", "files": files,
        "volume_label": sanitize_volume_label(name, default="HOLOBURN"), "album": album["album"] or name, "artist": album["artist"],
        "bands": _cd_player_bands(plan, album), "rim_mm": plan["geo"]["r1"],
    }


def _bd_player_kind(preset: str) -> Optional[str]:
    """The kind of movie disc this preset can hold: "bdmv" (25 GB Blu-ray), "avchd" (single layer DVD), or None."""
    media = media_kinds.preset_media(preset, PRESETS_DIR)
    if media == "dvd":
        return "avchd" if 0 < (full_image_sectors(preset, PRESETS_DIR) or 0) <= dvd_video.MAX_SECTORS else None
    return "bdmv" if media == "bdr" and _bd_full_sectors(preset) >= bd_mixtape.DISC_SECTORS else None


def _bd_player_problem(preset: str, files: list[dict[str, Any]]) -> Optional[str]:
    """Why "This disc plays in a Blu-ray player" can't be used here (None when it can)."""
    if not _bd_player_kind(preset):
        return bd_mixtape.PRESET_PROBLEM
    if not bd_mixtape.tools_available():
        return bd_mixtape.TOOLS_PROBLEM
    return bd_mixtape.TREE_REFUSED if _has_tree(files) else None


def _bd_player_wanted(doc: dict[str, Any], options: Optional[dict[str, Any]] = None) -> bool:
    """The staged bd_player, unless a call's own options (dvd_options) name a player."""
    options = options or {}
    if options.get("bd_player") is not None:
        return bool(options["bd_player"])
    return bool(doc.get("bd_player")) and not options.get("dvd_player")


def _bd_player_film(preset: str, files: list[dict[str, Any]], zone: str, total_sectors: Optional[int] = None) -> dict[str, Any]:
    """bd_mixtape.check_film of the staged files. The first look at a film can take minutes: not on the event loop."""
    paths = [(str(f.get("name") or ""), Path(f["source_path"]) if f.get("source_path") else _resolve_staged_file_path(f)) for f in files]
    return bd_mixtape.check_film([(n, p) for n, p in paths if p], preset, zone, PRESETS_DIR, total_sectors)


async def _bd_film_ready(preset: str, wanted: bool = True, options: Optional[dict[str, Any]] = None) -> None:
    """Look at the staged film in a thread, so _prepare_mixtape_splice_spec finds the answer ready on the event loop."""
    def look() -> None:
        doc = _load_mixtape_staging()
        if _player_is_auto(doc, options):
            _auto_player(doc, preset)  # looks at the film (or the songs) when this disc could have a player
        elif _bd_player_wanted(doc, options) and bd_mixtape.tools_available():
            # Any preset does: the look at the file is the slow part, and a Blu-ray and a DVD disc share it.
            _bd_player_film("bdr-25-htl", doc["files"], doc["zone"])

    if wanted:
        await asyncio.to_thread(look)


PLAYER_KEYS = ("dvd_player", "cd_player", "bd_player")
AUTO_PICTURE_MM = 15.0  # what a DVD player copy picked by itself must leave for the picture


def _player_is_auto(doc: dict[str, Any], options: Optional[dict[str, Any]] = None) -> bool:
    """HoloBurn picks the player: the staging says so and the call's own options name none."""
    return bool(doc.get("player_auto")) and all((options or {}).get(k) is None for k in PLAYER_KEYS)


def _auto_player(doc: dict[str, Any], preset: str) -> tuple[Optional[str], str]:
    """(dvd_player, cd_player, bd_player or None for a data disc, why) for the staged files on this preset's disc. It only
    names a player whose disc can be made. AVCHD is never picked: few players read it. The first look at a film can take
    minutes: not on the event loop."""
    files = doc["files"]
    if not files:
        return None, "Add files and HoloBurn picks the player."
    if doc["hidden"]:
        return None, "Data disc: the picture runs through the files."
    if _has_tree(files):
        return None, "Data disc: a folder goes on as it is."
    media = media_kinds.preset_media(preset, PRESETS_DIR)
    if media == "cd":
        problem = _cd_player_problem(preset, files)
        if not problem:
            try:
                album = _cd_player_album(preset, files)[1]
            except HTTPException as exc:
                problem = str(exc.detail)
            else:
                problem = "not all files are songs." if album["not_songs"] else album["error"]
        return (None, f"Data disc: {problem}") if problem else ("cd_player", "CD player: all files are songs.")
    if doc["zone"] == "middle":
        return None, "Data disc: a disc for a player cannot use the middle ring."
    if media == "bdr":
        if len(files) != 1 or not bd_mixtape.is_film(str(files[0].get("name") or "")):
            return None, "Data disc: a Blu-ray player needs exactly one film and no other files."
        problem = _bd_player_problem(preset, files) or _bd_player_film(preset, files, doc["zone"])["error"]
        return (None, f"Data disc: {problem}") if problem else ("bd_player", "Blu-ray player: the file is one film.")
    if not any(dvd_video.converts(Path(str(f.get("name") or ""))) for f in files):
        return None, "Data disc: there is no music or video for a DVD player."
    if problem := _dvd_problem(preset):
        return None, f"Data disc: {problem}"
    layout = _mixtape_layout(
        files, dvd_player=True, keep_originals=doc["keep_originals"], preset=preset, zone=doc["zone"], include_guide=doc["include_guide"],
        presets_dir=PRESETS_DIR, outer_max_mb=doc["outer_max_mb"], inner_max_mb=doc["inner_max_mb"], **_with_placing(doc, None),
    )
    if unreadable := layout["dvd_video"]["unreadable"]:
        return None, f"Data disc: '{unreadable[0]}' cannot be read as audio or video."
    if layout.get("limit_error") or not layout["fits"]:
        return None, "Data disc: a copy for DVD players does not fit too."
    if layout["holo_width_mm"] < AUTO_PICTURE_MM:
        return None, "Data disc: a copy for DVD players leaves too little room for the picture."
    return "dvd_player", "DVD player: the files have music or video."


def _with_auto_player(doc: dict[str, Any], preset: str, options: Optional[dict[str, Any]], build: Any) -> dict[str, Any]:
    """build(options) with the player that fits the files named in the options. An automatic choice never refuses a disc:
    when that one can't be made, the files go on as data."""
    options = {k: v for k, v in (options or {}).items() if v is not None}
    player = _auto_player(doc, preset)[0]
    if player:
        try:
            return build({**options, player: True})
        except HTTPException:
            pass
    return build({**options, "dvd_player": False})


def _bd_player_spec(
    out_dir: Path, out_iso: Path, preset: str, name: str, files: list[dict[str, Any]], *, volume_label: str, zone: str,
    copy_from: Optional[Path], covered: Optional[tuple[float, float, str, str]],
) -> dict[str, Any]:
    """The Mixtape spec of a movie disc (Blu-ray, or AVCHD with a DVD preset), or HTTPException with why it can't be
    built. The guide, the playlist and the ring limits do not count: the disc holds only the film."""
    if problem := _bd_player_problem(preset, files):
        raise HTTPException(status_code=400, detail=problem)
    image = copy_from or (out_iso if out_iso.is_file() else None)  # None: it is still to be built, always as a full disc
    kind = bd_mixtape.disc_kind(preset, PRESETS_DIR)
    if image and (problem := bd_mixtape.image_problem(image, movie=True, kind=kind)):
        raise HTTPException(status_code=409, detail=problem)
    full = bd_mixtape.DISC_SECTORS if kind == "bdmv" else full_image_sectors(preset, PRESETS_DIR)
    size = image.stat().st_size if image else full * SECTOR_SIZE
    film = _bd_player_film(preset, files, zone, size // SECTOR_SIZE)
    if film["error"]:
        raise HTTPException(status_code=400, detail=film["error"])
    layout = bd_mixtape.movie_layout(files, preset, film, PRESETS_DIR)
    if covered is not None:
        near, far, what, fix = covered
        if conflict := _mixtape_ring_conflict(near, far, zone, layout["data_band_mm"], what, fix):
            raise HTTPException(status_code=400, detail=conflict)
    if problem := bd_mixtape.space_problem(film["estimated_bytes"], MIXTAPE_DIR, out_dir, **{"copy" if image else "image": size}, kind=kind):
        raise HTTPException(status_code=507, detail=problem)
    return {
        "bd_player": True, "out_dir": str(out_dir), "out_iso": str(out_iso), "copy_from_iso": str(copy_from) if copy_from else None,
        "preset": preset, "hologram_name": name, "volume_label": volume_label, "zone": zone, "files": files, "film": film,
        "estimated_bytes": film["estimated_bytes"], "bands": layout["bands"], "rim_mm": layout["r_outer_mm"],
        "reach_mm": [covered[0], covered[1]] if covered else None,  # for the check of the exact size; a generate job sets it once fitted
    }


def _write_bd_movie(spec: dict[str, Any], emit: Any, cancel: Optional[Any], before_swap: Optional[Any]) -> dict[str, Any]:
    """_execute_mixtape_splice_sync for a disc that plays in a Blu-ray player (BD-R, or AVCHD on a DVD)."""
    def overlaps(bands: list[dict[str, Any]]) -> bool:
        reach = spec.get("reach_mm")
        return bool(reach and _mixtape_ring_conflict(reach[0], reach[1], "both", None, "", "", bands=bands))

    work = MIXTAPE_DIR / DVD_WORK_DIR / uuid.uuid4().hex
    try:
        work.mkdir(parents=True)
        return bd_mixtape.run(spec, work, emit, cancel, before_swap, presets_dir=PRESETS_DIR, overlaps=overlaps)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _has_tree(files: list[dict[str, Any]]) -> bool:
    return any(f.get("path") for f in files)


def _mixtape_layout(
    files: list[dict[str, Any]], *, dvd_player: bool, keep_originals: bool, include_guide: bool, **options: Any
) -> dict[str, Any]:
    """compute_mixtape_layout, and with `dvd_player` the DVD video at its estimated size: layout["dvd_video"] has
    "estimated_bytes", "files" (how many are converted) and "unreadable" (names ffprobe can't read)."""
    if not dvd_player or _has_tree(files):  # a folder tree has no DVD player disc (dvd_video.TREE_REFUSED)
        return compute_mixtape_layout(files, include_guide=include_guide, **options)
    media: list[tuple[bool, float]] = []
    unreadable: list[str] = []
    kept: list[dict[str, Any]] = []
    for item in files:
        name = str(item.get("name") or "")
        converted = dvd_video.converts(Path(name))
        if converted:
            path = Path(item["source_path"]) if item.get("source_path") else _resolve_staged_file_path(item)
            info = dvd_video.media_info(path) if path else None
            if info:
                media.append(info)
            else:
                unreadable.append(name)
        if keep_originals or not converted:
            kept.append(item)
    size = dvd_video.estimate_bytes(media)
    extra = int(include_guide) + 1  # the guide and a playlist
    layout = compute_mixtape_layout(
        kept, include_guide=include_guide,
        dvd={"bytes": size, "meta_sectors": dvd_video.estimate_meta_sectors(len(kept) + extra), "tail_sectors": dvd_video.TAIL_RESERVE},
        **options,
    )
    layout["dvd_video"] = {"estimated_bytes": size, "files": len(media), "unreadable": unreadable}
    return layout


def _default_mixtape_staging() -> dict[str, Any]:
    return {
        "enabled": False,
        "volume_label": "HOLOBURN_MIXTAPE",
        "zone": "outer",  # outer | inner | both | middle
        "middle_mm": None,  # where the middle ring starts, in mm from the disc centre; None = centred
        "outer_max_mb": 0.0,  # size limit per ring in MB (1,000,000 bytes); 0 = none
        "inner_max_mb": 0.0,
        "include_guide": True,
        "include_playlist": True,  # Audio/playlist.m3u, made at build time when the Audio folder has 2+ MP3s
        "player_auto": True,  # HoloBurn picks one of the three below for the files and the disc (_auto_player); all three are off then
        "dvd_player": False,  # also write DVD-Video (dvd_video.py), so the disc plays in a DVD player
        "cd_player": False,  # the songs become music tracks of a CD (audio_cd.py), so the disc plays in a CD player
        "bd_player": False,  # one film becomes a Blu-ray movie disc (bd_mixtape.py), so the disc plays in a Blu-ray player
        "tv": "pal",  # pal | ntsc
        "aspect": "16:9",  # 16:9 | 4:3
        "keep_originals": True,  # with dvd_player: keep the audio and video files for computers too
        "hidden": False,  # experimental: the picture runs through the files
        "share": SHARE_DEFAULT,  # with hidden: the part of the turns in the file area that hold files
        "files": [],
        "updated_at": time.time(),
    }


def _normalize_dvd_settings(doc: dict[str, Any]) -> None:
    doc["dvd_player"] = bool(doc.get("dvd_player", False))
    doc["cd_player"] = bool(doc.get("cd_player", False))
    doc["bd_player"] = bool(doc.get("bd_player", False))
    if doc["bd_player"]:  # one disc is for one kind of player
        doc["cd_player"] = doc["dvd_player"] = False
    doc["player_auto"] = bool(doc.get("player_auto", True)) and not any(doc[k] for k in PLAYER_KEYS)  # a named player wins
    doc["tv"] = doc.get("tv") if doc.get("tv") in dvd_video.TV else "pal"
    doc["aspect"] = doc.get("aspect") if doc.get("aspect") in dvd_video.ASPECTS else "16:9"
    doc["keep_originals"] = bool(doc.get("keep_originals", True))


MIDDLE_MM_RANGE = (20.0, 60.0)  # no disc has room outside it; the layout checks the radii these files allow
BAD_MIDDLE_MM = "The middle ring starts from 20 to 60 mm from the disc centre (0 = centred)."


def _normalize_placing(doc: dict[str, Any]) -> None:
    doc["hidden"] = bool(doc.get("hidden", False))
    share = normalize_share(doc.get("share"))
    doc["share"] = SHARE_DEFAULT if share_problem(share) else share
    mm = normalize_middle_mm(doc.get("middle_mm"))
    doc["middle_mm"] = mm if mm is not None and MIDDLE_MM_RANGE[0] <= mm <= MIDDLE_MM_RANGE[1] else None


def _with_placing(doc: dict[str, Any], options: Optional[dict[str, Any]]) -> dict[str, Any]:
    """hidden, share and middle_mm: the staged ones, replaced by what `options` asks (None keeps one, middle_mm 0 is a
    centred ring). 400 for a bad value."""
    asked = {k: v for k, v in (options or {}).items() if v is not None}
    if "share" in asked and (problem := share_problem(asked["share"])):
        raise HTTPException(status_code=400, detail=problem)
    if mm := asked.get("middle_mm"):
        if not MIDDLE_MM_RANGE[0] <= mm <= MIDDLE_MM_RANGE[1]:
            raise HTTPException(status_code=400, detail=BAD_MIDDLE_MM)
    elif "middle_mm" in asked:
        asked["middle_mm"] = None
    return {**{k: doc[k] for k in ("hidden", "share", "middle_mm")}, **asked}


def _check_dvd_options(tv: Optional[str], aspect: Optional[str]) -> None:
    if tv is not None and tv not in dvd_video.TV:
        raise HTTPException(status_code=400, detail="TV standard must be pal or ntsc.")
    if aspect is not None and aspect not in dvd_video.ASPECTS:
        raise HTTPException(status_code=400, detail="Aspect must be 16:9 or 4:3.")


def _resolve_staged_file_path(entry: dict[str, Any]) -> Optional[Path]:
    src_type = entry.get("source_type", "staged")
    if src_type == "library":
        lid = entry.get("library_item_id")
        if not lid:
            return None
        try:
            _, asset_p, _ = _resolve_library_asset(str(lid))
            return asset_p if asset_p.is_file() else None
        except Exception:
            return None
    rel = entry.get("stored_name")
    if not rel:
        return None
    p = (MIXTAPE_FILES_DIR / Path(str(rel)).name).resolve()
    if p.parent != MIXTAPE_FILES_DIR.resolve() or not p.is_file():
        return None
    return p


def _load_mixtape_staging() -> dict[str, Any]:
    with _MIXTAPE_LOCK:
        MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
        doc = _default_mixtape_staging()
        if MIXTAPE_MANIFEST_FILE.exists():
            try:
                raw = json.loads(MIXTAPE_MANIFEST_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    doc.update(raw)
                    if "player_auto" not in raw:  # an older manifest: files staged before keep the choice made for them
                        doc["player_auto"] = not raw.get("files")
            except Exception:
                pass
        doc["enabled"] = bool(doc.get("enabled", False))
        doc["volume_label"] = sanitize_volume_label(str(doc.get("volume_label") or "HOLOBURN_MIXTAPE"))
        doc["zone"] = normalize_zone(doc.get("zone"))
        for key in ("outer_max_mb", "inner_max_mb"):
            doc[key] = normalize_max_mb(doc.get(key))
        doc["include_guide"] = bool(doc.get("include_guide", True))
        doc["include_playlist"] = bool(doc.get("include_playlist", True))  # an older manifest has none: on
        _normalize_dvd_settings(doc)
        _normalize_placing(doc)

        valid_files: list[dict[str, Any]] = []
        changed = False
        for item in list(doc.get("files") or []):
            if not isinstance(item, dict) or not item.get("id"):
                changed = True
                continue
            p = _resolve_staged_file_path(item)
            if p is None:
                changed = True
                continue
            sz = p.stat().st_size
            if item.get("size_bytes") != sz:
                item["size_bytes"] = sz
                changed = True
            item["folder"] = normalize_folder(item.get("folder"), item.get("name", ""))
            if "path" in item:
                try:
                    path = clean_tree_path(item["path"], str(item.get("name") or ""))
                except ValueError:  # a hand-edited manifest
                    path = ""
                if path != item["path"]:
                    item["path"] = path
                    changed = True
            valid_files.append(item)
        doc["files"] = valid_files
        if changed:
            _write_json_atomic(MIXTAPE_MANIFEST_FILE, doc)
        return doc


def _save_mixtape_staging(doc: dict[str, Any]) -> dict[str, Any]:
    with _MIXTAPE_LOCK:
        MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
        doc["volume_label"] = sanitize_volume_label(str(doc.get("volume_label") or "HOLOBURN_MIXTAPE"))
        doc["zone"] = normalize_zone(doc.get("zone"))
        for key in ("outer_max_mb", "inner_max_mb"):
            doc[key] = normalize_max_mb(doc.get(key))
        doc["enabled"] = bool(doc.get("enabled", False))
        doc["include_guide"] = bool(doc.get("include_guide", True))
        doc["include_playlist"] = bool(doc.get("include_playlist", True))
        _normalize_dvd_settings(doc)
        _normalize_placing(doc)
        doc["updated_at"] = time.time()
        _write_json_atomic(MIXTAPE_MANIFEST_FILE, doc)
        return doc


def _output_large_file_warning(out_dir: Path) -> str:
    """large_file_warning for the data disc Mixtape already in an ISO ("" for a DVD-Video or a movie disc: both have UDF)."""
    manifest = _read_json_dict(out_dir / "mixtape.json")
    if manifest.get("dvd_video") or bd_mixtape.movie_kind(manifest):
        return ""
    return large_file_warning(manifest.get("files") or [])


def _mixtape_staging_payload(preset: str = "dvd-5-120mm") -> dict[str, Any]:
    doc = _load_mixtape_staging()
    hidden_problem = _hidden_problem(preset, doc)
    auto_note = None
    if doc["player_auto"]:  # only shown: the staged ones stay off, so another disc can get another player
        player, auto_note = _auto_player(doc, preset)
        if player:
            doc[player] = True
    dvd_problem = _dvd_problem(preset) or (dvd_video.TREE_REFUSED if _has_tree(doc["files"]) else None)
    cd_problem = _cd_player_problem(preset, doc["files"])
    album = None
    if doc["cd_player"] and not cd_problem:
        try:
            plan, album = _cd_player_album(preset, doc["files"])
        except HTTPException as exc:  # the batch's blank is too small for this preset
            cd_problem = str(exc.detail)
    bd_problem = _bd_player_problem(preset, doc["files"])
    film = _bd_player_film(preset, doc["files"], doc["zone"]) if doc["bd_player"] and not bd_problem else None
    layout = _cd_player_layout(preset, doc["files"], plan, album) if album else bd_mixtape.movie_layout(
        doc["files"], preset, film, PRESETS_DIR,
    ) if film else _mixtape_layout(
        doc["files"],
        dvd_player=doc["dvd_player"] and not dvd_problem,
        keep_originals=doc["keep_originals"],
        preset=preset,
        zone=doc["zone"],
        include_guide=doc["include_guide"],
        presets_dir=PRESETS_DIR,
        iso_total_sectors=_placed_by_radius_sectors(preset, doc["zone"], doc["hidden"]),
        outer_max_mb=doc["outer_max_mb"],
        inner_max_mb=doc["inner_max_mb"],
        **_with_placing(doc, None),
    )
    if doc["hidden"] and hidden_problem:
        layout["limit_error"] = layout.get("limit_error") or hidden_problem
    return {
        "enabled": doc["enabled"],
        "volume_label": doc["volume_label"],
        "zone": doc["zone"],
        "outer_max_mb": doc["outer_max_mb"],
        "inner_max_mb": doc["inner_max_mb"],
        "middle_mm": doc["middle_mm"],
        "hidden": doc["hidden"],
        "share": doc["share"],
        "hidden_problem": hidden_problem,  # why hidden can't be used with this preset or these options (null when it can)
        "include_guide": doc["include_guide"],
        "include_playlist": doc["include_playlist"],
        "player_auto": doc["player_auto"],
        "player_note": auto_note,  # with player_auto: what was picked for this preset and why (else null)
        "dvd_player": doc["dvd_player"],
        "tv": doc["tv"],
        "aspect": doc["aspect"],
        "keep_originals": doc["keep_originals"],
        "dvd_problem": dvd_problem,  # why dvd_player can't be used with this preset or server (null when it can)
        "cd_player": doc["cd_player"],
        "cd_problem": cd_problem,  # the same for cd_player
        "cd_note": audio_cd.NOTE,
        "audio_cd": album,  # audio_cd.check_songs, while cd_player is on and can be used (else null)
        "bd_player": doc["bd_player"],
        "bd_problem": bd_problem,  # the same for bd_player
        "bd_kind": _bd_player_kind(preset),  # "bdmv", "avchd" or null (this preset can't hold a film)
        "bd_note": bd_mixtape.NOTES[bd_mixtape.disc_kind(preset, PRESETS_DIR)],
        "bd_movie": film,  # bd_mixtape.check_film, while bd_player is on and can be used (else null)
        "folders": list(MIXTAPE_FOLDERS),
        "files": doc["files"],
        "layout": layout,
    }


def _mixtape_space(mix_spec: Optional[dict[str, Any]]) -> Optional[parallax.Space]:
    """The ring a build's Mixtape leaves for the picture (None without a Mixtape, or when the picture runs through it)."""
    if not mix_spec or mix_spec.get("hidden"):
        return None
    return parallax.free_space(mix_spec["bands"], mix_spec["rim_mm"], estimated=bool(mix_spec.get("dvd_player") or mix_spec.get("bd_player")))


def _mixtape_title(mix_spec: Optional[dict[str, Any]]) -> str:
    return "" if not mix_spec else " + Music" if mix_spec.get("cd_player") else " + Movie" if mix_spec.get("bd_player") else " + Mixtape"


def _fitted_or_400(fitted: Any, space: parallax.Space, mix_spec: Optional[dict[str, Any]] = None) -> Any:
    if fitted is None and mix_spec and mix_spec.get("cd_player"):
        raise HTTPException(
            status_code=400,
            detail=f"The songs leave too little room for this picture: only {max(space.lo, parallax.RING_INNER_MM):.1f}-{space.hi:.1f} mm "
            "from the disc centre is free. Remove songs.",
        )
    if fitted is None and mix_spec and mix_spec.get("bd_player"):
        raise HTTPException(
            status_code=400,
            detail=f"The film leaves too little room for this picture: only {max(space.lo, parallax.RING_INNER_MM):.1f}-{space.hi:.1f} mm "
            "from the disc centre is free. Use a shorter film or a smaller file, or put it in the other data ring.",
        )
    if fitted is None:
        raise HTTPException(
            status_code=400,
            detail=f"The Mixtape files leave too little room for this picture: only {max(space.lo, parallax.RING_INNER_MM):.1f}-{space.hi:.1f} mm "
            "from the disc centre is free. Remove Mixtape files, or put them in another data ring.",
        )
    return fitted


def _mm(numbers: Sequence[float]) -> list[float]:
    return [round(n, 2) for n in numbers]


def _picture_fit(asked: dict[str, Any], used: dict[str, Any], space: parallax.Space) -> Optional[dict[str, Any]]:
    """The "picture_fit" note of a job and its output: how a picture was changed to fit beside the Mixtape's files.
    None when it was not."""
    if asked == used:
        return None
    return {"asked": asked, "used": used, "free_mm": _mm((max(space.lo, parallax.RING_INNER_MM), space.hi))}


def _picture_beside_data(
    reach: tuple[float, float], space: Optional[parallax.Space], mix_spec: Optional[dict[str, Any]],
) -> tuple[float, float]:
    """How near and far the picture is seen beside the data. Tells a DVD-player or Blu-ray Mixtape where a picture lies that its
    exact size must not reach; one over the disc centre may lie under the data."""
    if not space or not mix_spec:
        return reach
    near, far = reach
    if near > 0 and (mix_spec.get("dvd_player") or mix_spec.get("bd_player")):
        mix_spec["reach_mm"] = [near, far]
    return max(near, space.lo), min(far, space.hi) if space.outer else far


def _mixtape_ring_conflict(
    near: float, far: float, zone: Optional[str], band: Optional[list[float]], what: str, fix: str,
    *, bands: Optional[list[dict[str, Any]]] = None,
) -> Optional[str]:
    """The message when a picture reaching from `near` to `far` mm off the disc centre overlaps a data ring. With zone
    "both" the layout's `bands` count, and the picture must clear every one of them."""
    if str(zone or "").lower() == "both":
        for b in bands or []:
            found = _mixtape_ring_conflict(near, far, b["zone"], [b["r0_mm"], b["r1_mm"]], what, fix)
            if found:
                return found
        return None
    if band is None or len(band) < 2 or not (float(band[1]) > float(band[0]) + 0.02):
        return None
    r0, r1 = float(band[0]), float(band[1])
    z = normalize_zone(zone)
    past_r0, before_r1 = far > r0 + MIXTAPE_OVERLAP_TOLERANCE_MM, near < r1 - MIXTAPE_OVERLAP_TOLERANCE_MM
    if {"inner": before_r1, "middle": past_r0 and before_r1}.get(z, past_r0):
        return f"{what} the Mixtape {z} data ring ({r0:.1f}-{r1:.1f} mm) and would be corrupted. {fix}"
    return None


def _picture_record(reach: tuple[float, float], copies: int = 1) -> dict[str, Any]:
    """meta.json "picture": how near to and far from the disc centre the picture reaches, for a later Mixtape."""
    return {"reach_mm": [round(reach[0], 3), round(reach[1], 3)], "copies": int(copies)}


def _read_json_dict(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _output_picture(out_dir: Path) -> Optional[tuple[float, float, int, bool]]:
    """(nearest mm, farthest mm, copies, exact) of a finished output's picture; None when nothing says where it is
    (calibration discs, 2D Art, which fills the disc, and outputs without a saved project).

    meta.json records it. Older outputs are worked out from project.json: the picture's shape was not saved there,
    so for a hologram or zoetrope the largest it could be counts (exact False)."""
    meta = _read_json_dict(out_dir / "meta.json")
    project = _read_json_dict(out_dir / "project.json")
    params = project.get("params")
    try:
        record = meta.get("picture")
        if record:
            near, far = record["reach_mm"]
            return float(near), float(far), int(record["copies"]), True
        if not isinstance(params, dict):
            return None
        kind = project.get("kind")
        if kind == "hologram":
            mode = params["mode"]
            square = mode in ("model", "test-patches")  # rendered views and test patches are square
            patches = mode == "test-patches"
            near, far = parallax.hologram_reach(
                50.0 if patches else float(params["width"]),
                not patches and bool(params["large"]),
                0.0 if patches else float(params["move_x"]),
                0.0 if patches else float(params["move_y"]),
                vertical=params.get("parallax_axis") == "vertical",
                bdr=meta.get("media_type") == "bdr",
                aspect=1.0 if square else None,
                full=not patches and bool(params.get("full_disc")),
            )
            return near, far, int(params.get("copies") or 1), square
        if kind == "tilt":
            near, far = _tilt_reach(
                float(params["width"]), float(params["move_x"]), float(params["move_y"]),
                float(params.get("rotate") or 0.0), None,
            )
            return near, far, 1, False
        if kind == "zoetrope":
            frames = int(meta.get("frames") or params["frames"])
            reaches = [_zoetrope_reach(frames, 0.2 * 25 ** (i / 120)) for i in range(121)]  # aspects 0.2 to 5
            return min(n for n, _ in reaches), max(f for _, f in reaches), 1, False
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    return None


def _apply_mixtape_spec(
    src_iso: Path,
    target_dir: Path,
    target_iso: Path,
    *,
    volume_label: Optional[str] = None,
    zone: Optional[str] = None,
    include_guide: Optional[bool] = None,
    copy_from: Optional[Path] = None,
    outer_max_mb: Optional[float] = None,
    inner_max_mb: Optional[float] = None,
    dvd_options: Optional[dict[str, Any]] = None,
    placing: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """The splice spec for putting the staged Mixtape into a finished ISO, or HTTPException with why it can't."""
    meta = _read_json_dict(src_iso.parent / "meta.json")
    old = _read_json_dict(src_iso.parent / "mixtape.json")
    if _player_is_auto(doc := _load_mixtape_staging(), dvd_options):
        return _with_auto_player(doc, str(meta.get("preset") or "dvd-5-120mm"), dvd_options, lambda options: _apply_mixtape_spec(
            src_iso, target_dir, target_iso, volume_label=volume_label, zone=zone, include_guide=include_guide, copy_from=copy_from,
            outer_max_mb=outer_max_mb, inner_max_mb=inner_max_mb, dvd_options=options, placing=placing,
        ))
    if meta.get("media_type") != "cd" and not old.get("dvd_video") and src_iso.is_file():  # a Blu-ray movie disc is finished
        kind = bd_mixtape.disc_kind(str(meta.get("preset") or "dvd-5-120mm"), PRESETS_DIR)
        if problem := bd_mixtape.image_problem(src_iso, movie=_bd_player_wanted(_load_mixtape_staging(), dvd_options), kind=kind):
            raise HTTPException(status_code=409, detail=problem)
    cd_sectors: Optional[int] = None
    if meta.get("media_type") == "cd":  # a CD is rebuilt, not spliced: it needs its picture and a preset that can build
        _cd_rebuild_picture(src_iso.parent, meta)
        if not str(meta.get("preset") or "").strip():
            raise HTTPException(status_code=409, detail="This CD image did not record its disc preset, so it cannot be rebuilt with a Mixtape. Build it again.")
        cd_sectors = _cd_build_plan(str(meta["preset"]))["sectors"]
    picture = _output_picture(src_iso.parent)
    covered = None
    if picture is not None:
        near, far, _copies, exact = picture
        fix = "Switch the data ring zone, remove Mixtape files, or rebuild the disc with its picture clear of the ring."
        if not exact:
            fix += " This disc did not record its picture's shape, so the largest it could be is assumed; rebuilding it gives an exact check."
        covered = (near, far, "This disc's picture overlaps", fix)
    spec = _prepare_mixtape_splice_spec(
        target_dir,
        target_iso,
        str(meta.get("preset") or "dvd-5-120mm"),
        str(meta.get("name") or src_iso.stem),
        force_enabled=True,
        volume_label_override=volume_label,
        zone_override=zone,
        include_guide_override=include_guide,
        outer_max_mb_override=outer_max_mb,
        inner_max_mb_override=inner_max_mb,
        copy_from_iso=None if cd_sectors else copy_from,  # a CD copy is built new, not copied
        covered=covered,
        iso_sectors=cd_sectors,
        dvd_options=dvd_options,
        placing=placing,
    )
    assert spec is not None
    # DVD-Video's file system is only ever written on a freshly built image: a second splice would leave parts of the
    # old one behind, and computers would read those.
    if old.get("dvd_video"):
        raise HTTPException(status_code=409, detail="This disc already has a Mixtape for DVD players. Rebuild the disc to change its Mixtape.")
    if spec.get("dvd_player") and (src_iso.parent / "mixtape.json").is_file():
        raise HTTPException(status_code=409, detail="This disc already has a Mixtape. Rebuild the disc, then add the Mixtape for DVD players.")
    if spec.get("hidden") and (old or _holds_mixtape(src_iso)):
        raise HTTPException(status_code=409, detail=HIDDEN_OVER_MIXTAPE)
    spec["previous"] = old  # its files are cleared from the image
    return spec


def _apply_mixtape_check(
    iso_path: Path, zone: Optional[str], include_guide: Optional[bool],
    outer_max_mb: Optional[float] = None, inner_max_mb: Optional[float] = None,
    dvd_options: Optional[dict[str, Any]] = None, placing: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """What the Mixtape tab shows for a picked ISO: `reason` blocks the splice, `note` is only worth knowing, `room`
    is the most MB each ring can hold beside this disc's picture (None when nothing says where it is, or when the picture
    runs through the files)."""
    out_dir = iso_path.parent
    if _is_audio_cd(iso_path):
        return {"reason": "This disc has music tracks, so it can't get a Mixtape. Use a disc image without music.", "note": None}
    room = _output_ring_room(iso_path, dvd_options, placing)
    try:
        spec = _apply_mixtape_spec(
            iso_path, out_dir, iso_path, zone=zone, include_guide=include_guide,
            outer_max_mb=outer_max_mb, inner_max_mb=inner_max_mb, dvd_options=dvd_options, placing=placing,
        )
    except HTTPException as exc:
        return {"reason": str(exc.detail), "note": None, **({"room": room} if room else {})}
    note = None
    if spec.get("hidden"):
        note = spec["summary"]  # the picture is meant to lie under the files
    elif _read_json_dict(out_dir / "meta.json").get("kind") == "art-2d":
        part = "a ring in the middle" if spec["zone"] == "middle" else "the edge"
        note = f"2D Art fills the disc: the data ring replaces {part} of the artwork."
    elif _output_picture(out_dir) is None:
        note = "HoloBurn can't tell where this disc's picture lies, so it can't check the data ring against it."
    if not spec.get("dvd_player") and not spec.get("bd_player") and (large := large_file_warning(spec.get("files") or [])):
        note = f"{note} {large}" if note else large
    return {
        "reason": None, "note": note, "bands": spec["bands"], "iso_bytes": iso_path.stat().st_size,
        **({"bd_movie": spec["film"], "bd_kind": (kind := bd_mixtape.disc_kind(spec["preset"], PRESETS_DIR)),
            "bd_note": bd_mixtape.NOTES[kind]} if spec.get("bd_player") else {}),
        **({"room": room} if room else {}),
    }


def _output_ring_room(
    iso_path: Path, dvd_options: Optional[dict[str, Any]] = None, placing: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, float]]:
    picture = _output_picture(iso_path.parent)
    if picture is None:
        return None
    meta = _read_json_dict(iso_path.parent / "meta.json")
    if iso_path.is_file() and iso_path.stat().st_size // SECTOR_SIZE < _bd_full_sectors(str(meta.get("preset") or "")):
        return None  # a compact Blu-ray image: only a full one has these radii
    preset = str(meta.get("preset") or "dvd-5-120mm")
    doc = _load_mixtape_staging()
    asked = (placing or {}).get("hidden")
    if doc["hidden"] if asked is None else asked:
        return None  # the picture is not in the way of the files
    try:
        sectors = _cd_build_plan(preset)["sectors"] if meta.get("media_type") == "cd" else iso_path.stat().st_size // SECTOR_SIZE
        dvd = {**doc, **{k: v for k, v in (dvd_options or {}).items() if v is not None}}
        layout = _mixtape_layout(
            doc["files"], dvd_player=dvd["dvd_player"] and not _dvd_problem(preset, sectors), keep_originals=dvd["keep_originals"],
            preset=preset, include_guide=doc["include_guide"], presets_dir=PRESETS_DIR, iso_total_sectors=sectors,
        )
    except (HTTPException, OSError):
        return None
    return ring_room(layout, picture[0], picture[1])


def _prepare_mixtape_splice_spec(
    out_dir: Path, out_iso: Path, preset: str, hologram_name: str, *, dvd_options: Optional[dict[str, Any]] = None, **kw: Any
) -> Optional[dict[str, Any]]:
    """_mixtape_spec_for, with the player picked for the files and this preset while that is automatic."""
    doc = _load_mixtape_staging()
    if not _player_is_auto(doc, dvd_options) or not (kw.get("force_enabled") or kw.get("form_enabled") or doc["enabled"]):
        return _mixtape_spec_for(out_dir, out_iso, preset, hologram_name, dvd_options=dvd_options, **kw)
    return _with_auto_player(
        doc, preset, dvd_options, lambda options: _mixtape_spec_for(out_dir, out_iso, preset, hologram_name, dvd_options=options, **kw),
    )


def _mixtape_spec_for(
    out_dir: Path,
    out_iso: Path,
    preset: str,
    hologram_name: str,
    *,
    force_enabled: bool = False,
    form_enabled: bool = False,
    volume_label_override: Optional[str] = None,
    zone_override: Optional[str] = None,
    include_guide_override: Optional[bool] = None,
    outer_max_mb_override: Optional[float] = None,
    inner_max_mb_override: Optional[float] = None,
    copy_from_iso: Optional[Path] = None,
    covered: Optional[tuple[float, float, str, str]] = None,
    iso_sectors: Optional[int] = None,
    dvd_options: Optional[dict[str, Any]] = None,
    placing: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """`dvd_options`: dvd_player, bd_player, cd_player, tv, aspect, keep_originals that replace the staged ones (None keeps them).
    `placing`: the same for hidden, share and middle_mm (see _with_placing).
    `iso_sectors`: the sector count the disc will have, when it is not that of an ISO file on disk (a CD rebuild)."""
    doc = _load_mixtape_staging()
    # form_enabled: the generator's own per-form toggle wins over the global auto-embed default.
    if not force_enabled and not form_enabled and not doc.get("enabled"):
        return None
    volume_label = sanitize_volume_label(volume_label_override or doc["volume_label"])
    zone = normalize_zone(zone_override or doc["zone"])
    outer_max_mb = normalize_max_mb(doc["outer_max_mb"] if outer_max_mb_override is None else outer_max_mb_override)
    inner_max_mb = normalize_max_mb(doc["inner_max_mb"] if inner_max_mb_override is None else inner_max_mb_override)
    include_guide = doc["include_guide"] if include_guide_override is None else bool(include_guide_override)
    include_playlist = bool(doc.get("include_playlist", True))
    dvd = {k: doc[k] for k in ("dvd_player", "tv", "aspect", "keep_originals")}
    dvd.update({k: v for k, v in (dvd_options or {}).items() if v is not None})
    _check_dvd_options(dvd["tv"], dvd["aspect"])
    place = _with_placing(doc, placing)
    hidden = place["hidden"]

    snapshot_files: list[dict[str, Any]] = []
    for item in doc["files"]:
        p = _resolve_staged_file_path(item)
        if p is None:
            continue
        snapshot_files.append(
            {
                "id": item["id"],
                "folder": normalize_folder(item.get("folder"), item.get("name", "")),
                "name": str(item.get("name") or p.name),
                "source_path": str(p),
                "size_bytes": p.stat().st_size,
                **({"path": item["path"]} if item.get("path") else {}),
            }
        )

    if _bd_player_wanted(doc, dvd_options):
        if hidden:
            raise HTTPException(status_code=400, detail=BD_PLAYER_HIDDEN)
        return _bd_player_spec(
            out_dir, out_iso, preset, hologram_name, snapshot_files, volume_label=volume_label, zone=zone, copy_from=copy_from_iso, covered=covered,
        )

    if dvd.pop("cd_player", doc["cd_player"]):
        if force_enabled:  # into a finished ISO
            raise HTTPException(status_code=409, detail=CD_PLAYER_APPLY_REFUSED)
        if hidden:
            raise HTTPException(status_code=400, detail=_hidden_problem(preset, doc))
        return _cd_player_spec(out_dir, out_iso, preset, hologram_name, snapshot_files)

    if not snapshot_files and not include_guide:
        if force_enabled:
            raise HTTPException(status_code=400, detail="Add at least one file (or enable the Viewing Guide) in Mixtape before applying.")
        return None

    src_check = copy_from_iso or (out_iso if out_iso.exists() else None)
    if not iso_sectors and src_check and src_check.exists():
        iso_sectors = src_check.stat().st_size // 2048

    if (zone != "inner" or hidden) and iso_sectors and iso_sectors < _bd_full_sectors(preset):
        problem = BD_SMALL_HIDDEN if hidden else BD_SMALL_MIDDLE_RING if zone == "middle" else BD_SMALL_IMAGE_PROBLEM
        raise HTTPException(status_code=400, detail=problem)
    if hidden and (problem := _hidden_problem(preset, dvd)):
        raise HTTPException(status_code=400, detail=problem)

    if dvd["dvd_player"]:
        if _has_tree(snapshot_files):
            raise HTTPException(status_code=400, detail=dvd_video.TREE_REFUSED)
        if problem := _dvd_problem(preset, iso_sectors):
            raise HTTPException(status_code=400, detail=problem)
        if not any(dvd_video.converts(Path(f["name"])) for f in snapshot_files):
            raise HTTPException(status_code=400, detail="Add at least one audio or video file for the DVD player, or turn the DVD player option off.")

    layout = _mixtape_layout(
        snapshot_files,
        dvd_player=dvd["dvd_player"],
        keep_originals=dvd["keep_originals"],
        preset=preset,
        zone=zone,
        include_guide=include_guide,
        presets_dir=PRESETS_DIR,
        iso_total_sectors=iso_sectors or _placed_by_radius_sectors(preset, zone, hidden),
        outer_max_mb=outer_max_mb,
        inner_max_mb=inner_max_mb,
        **place,
    )
    if unreadable := (layout.get("dvd_video") or {}).get("unreadable"):
        raise HTTPException(status_code=400, detail=f"'{unreadable[0]}' cannot be read as audio or video, so it cannot play in a DVD player. Remove it.")
    if layout.get("limit_error"):
        raise HTTPException(status_code=400, detail=layout["limit_error"])
    if not layout["fits"]:
        ov_mb = layout["overflow_bytes"] / (1024 * 1024)
        raise HTTPException(
            status_code=400,
            detail=f"Mixtape files exceed disc capacity by {ov_mb:.1f} MiB. Remove files or choose a larger disc preset.",
        )

    if covered is not None and not hidden:  # a picture that can't be fitted any more: (nearest mm, farthest mm, what overlaps, how to fix it)
        near, far, what, fix = covered
        conflict = _mixtape_ring_conflict(near, far, zone, layout.get("data_band_mm"), what, fix, bands=layout.get("bands"))
        if conflict:
            raise HTTPException(status_code=400, detail=conflict)

    spec = {
        "out_dir": str(out_dir),
        "out_iso": str(out_iso),
        "copy_from_iso": str(copy_from_iso) if copy_from_iso else None,
        "preset": preset,
        "hologram_name": hologram_name,
        "volume_label": volume_label,
        "zone": zone,
        "outer_max_mb": outer_max_mb,
        "inner_max_mb": inner_max_mb,
        **place,
        "include_guide": include_guide,
        "include_playlist": include_playlist,
        "files": snapshot_files,
        "bands": layout.get("bands") or [],
        "rim_mm": layout["r_outer_mm"],
    }
    if hidden:
        spec["summary"] = layout["summary"]
    if dvd["dvd_player"]:
        # reach_mm: the picture, for the check against the DVD video's exact size (a generate job sets it once fitted)
        spec.update(dvd, reach_mm=[covered[0], covered[1]] if covered else None, estimated_dvd_bytes=layout["dvd_video"]["estimated_bytes"])
    return spec


def _execute_mixtape_splice_sync(
    spec: dict[str, Any],
    emit: Any,
    cancel: Optional[Any] = None,
    before_swap: Optional[Any] = None,
) -> dict[str, Any]:
    """Put a Mixtape into an ISO. Three cases, by the spec:
    - spec["atomic"] (apply to a finished ISO in place): the splice goes into `<iso>.part`, which replaces the
      ISO only after it is written and checked. Until then the ISO, mixtape.json, meta.json and project.json
      are unchanged; the new ones wait as `<name>.next` and are renamed after the swap. Needs the ISO's size in
      free disk space.
    - copy_from_iso (apply to a copy): the base ISO is copied to the new output folder first. A failure or
      cancel removes that folder (_settle_output).
    - otherwise (a generate job's own new ISO): spliced directly. The folder is new and removed on failure
      (_settle_output), so no extra copy is made and no extra disk is used."""
    for f in spec.get("files") or []:  # before anything is copied or converted
        if not Path(f["source_path"]).is_file():
            raise RuntimeError(_mixtape_missing(f.get("name")))
    if spec.get("bd_player"):
        return _write_bd_movie(spec, emit, cancel, before_swap)
    if not spec.get("dvd_player"):
        return _splice_mixtape(spec, emit, cancel, before_swap, None)
    work = MIXTAPE_DIR / DVD_WORK_DIR / uuid.uuid4().hex
    try:
        work.mkdir(parents=True)
        video_ts = _convert_for_dvd(spec, work, emit, cancel)
        try:
            return _splice_mixtape(spec, emit, cancel, before_swap, video_ts)
        except dvd_video.DvdVideoError as exc:  # raised before anything is written into the image
            raise dvd_video.DvdVideoError(f"{exc} The disc image was not changed.") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _convert_for_dvd(spec: dict[str, Any], work: Path, emit: Any, cancel: Optional[Any]) -> list[Path]:
    """VIDEO_TS from the audio and video files of a Mixtape splice, in `work`."""
    files = [f for f in spec["files"] if dvd_video.converts(Path(f["name"]))]
    missing = [f["name"] for f in files if not Path(f["source_path"]).is_file()]
    if missing or not files:
        raise dvd_video.DvdVideoError(f"'{missing[0]}' is missing." if missing else "There is no audio or video file for the DVD player.")
    # The converted files and the pieces they are made from, and the ISO's working copy.
    iso = Path(spec.get("copy_from_iso") or spec["out_iso"])
    copies = iso.stat().st_size if (spec.get("copy_from_iso") or spec.get("atomic")) and iso.is_file() else 0
    need = 2 * int(spec.get("estimated_dvd_bytes") or 0) + copies
    free = shutil.disk_usage(work).free
    if need > free:
        raise NotEnoughSpace(f"Not enough free disk space to convert for a DVD player: about {need / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free.")
    emit("[dvd] Converting for DVD players...")
    return dvd_video.build_video_ts(
        [Path(f["source_path"]) for f in files], work, tv=spec["tv"], aspect=spec["aspect"],
        names=[f["name"] for f in files], cancel=cancel, log=emit,
    )


def _splice_mixtape(
    spec: dict[str, Any],
    emit: Any,
    cancel: Optional[Any],
    before_swap: Optional[Any],
    video_ts: Optional[list[Path]],
) -> dict[str, Any]:
    """_execute_mixtape_splice_sync's splice; `video_ts` is given for a disc that also plays in a DVD player."""
    out_dir = Path(spec["out_dir"])
    out_iso = Path(spec["out_iso"])
    copy_from = Path(spec["copy_from_iso"]) if spec.get("copy_from_iso") else None

    if copy_from is not None:
        emit(f"[mixtape] Copying base ISO '{copy_from.name}' to '{out_iso.name}' (preserving original)...")
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_room_for_copy(copy_from.stat().st_size, out_dir)
        copy_file_cancellable(copy_from, out_iso, cancel, keep_times=True)

    # The ISO's disc ID: a splice of a finished ISO keeps the one it has, a copy gets its own, a new one is made.
    existing_id = read_id_from(out_iso) if out_iso.is_file() else None
    disc_id = existing_id.iso_id if existing_id and copy_from is None else new_disc_id()
    id_in_label = out_iso.is_file() and carries_disc_id(out_iso.stat().st_size // SECTOR_SIZE)

    inputs: list[MixtapeInputFile] = []
    for f in spec.get("files") or []:
        if video_ts and not spec.get("keep_originals", True) and dvd_video.converts(Path(f["name"])):
            continue  # it is in the DVD video only
        sp = Path(f["source_path"])
        if not sp.is_file():
            raise RuntimeError(_mixtape_missing(f.get("name")))
        inputs.append(
            MixtapeInputFile(
                folder=f["folder"],
                name=f["name"],
                path=f.get("path", ""),
                source_path=sp,
                size_bytes=sp.stat().st_size,
                file_id=str(f.get("id") or ""),
            )
        )

    # Audio/playlist.m3u: made now, from the MP3s that are really going on the disc (2 or more).
    # By the names the disc will carry: cleaned and numbered like build_iso_filesystem_plan does.
    used: set[str] = set()
    disc_names = [_sanitize_joliet_name(i.name, used=used) for i in inputs if i.folder == "Audio" and not i.path]
    tracks = sorted((n for n in disc_names if mixtape_media.is_mp3(n)), key=album_files.natural_key)
    own_playlist = any(i.folder == "Audio" and not i.path and i.name.lower() == "playlist.m3u" for i in inputs)
    playlist = bool(spec.get("include_playlist")) and len(tracks) >= 2 and not own_playlist
    if playlist:
        text = mixtape_media.build_playlist(tracks).encode("utf-8")
        inputs.append(MixtapeInputFile(folder="Audio", name="playlist.m3u", inline_bytes=text, size_bytes=len(text), file_id="playlist", generated=True))

    if spec.get("include_guide"):
        key_text = ""
        keys = list(out_dir.glob("*-key.txt"))
        if keys:
            try:
                key_text = keys[0].read_text(encoding="utf-8", errors="replace")
            except Exception:
                pass
        guide_bytes = build_default_guide_text(
            volume_label=volume_label_with_id(spec["volume_label"], disc_id if id_in_label else None),
            zone=spec["zone"],
            key_text=key_text,
            hologram_name=spec.get("hologram_name", ""),
        )
        if video_ts:
            guide_bytes += b"\r\nThis disc also plays in a DVD player (DVD-Video in the VIDEO_TS folder).\r\n"
        if len(tracks) >= 2:
            guide_bytes += b"\r\n" + mixtape_media.build_track_listing(tracks, playlist=playlist).encode("utf-8")
        inputs.append(
            MixtapeInputFile(
                folder="Extras",
                name="HOLOGRAM-GUIDE.txt",
                inline_bytes=guide_bytes,
                size_bytes=len(guide_bytes),
                file_id="guide",
                generated=True,
            )
        )

    def json_files(manifest: dict[str, Any]) -> dict[str, Any]:
        """mixtape.json, and the output's meta.json and project.json with a summary of it."""
        summary = {k: manifest[k] for k in ("volume_label", "zone", "file_count", "data_bytes", "data_band_mm", "holo_band_mm", "verified")}
        summary["bands"] = manifest.get("bands", [])
        summary.update({k: manifest[k] for k in ("middle_mm", "hidden", "share") if k in manifest})
        if manifest.get("dvd_video"):
            summary["dvd_video"] = True
        docs: dict[str, Any] = {"mixtape.json": manifest}
        for fname in ("meta.json", "project.json"):
            try:
                docs[fname] = {**json.loads((out_dir / fname).read_text(encoding="utf-8")), "mixtape": summary}
                if manifest.get("disc_id") and fname == "meta.json":
                    docs[fname]["disc_id"] = manifest["disc_id"]
            except (OSError, ValueError, TypeError):
                pass  # missing or unreadable: left as it is
        return docs

    def check_picture(plan: dict[str, Any], total_sectors: int) -> None:
        """The DVD video's exact size against the picture (the checks before the job used an estimate)."""
        geo = disc_geometry_for_preset(spec["preset"], presets_dir=PRESETS_DIR, iso_total_sectors=total_sectors)
        bands = [
            {"zone": b["zone"], **{key: lba_to_radius_mm(lba, float(geo["r_inner_mm"]), float(geo["r_outer_mm"]), total_sectors)
                                   for key, lba in (("r0_mm", b["lba_start"]), ("r1_mm", b["lba_end"] + 1))}}
            for b in plan["bands"]
        ]
        near, far = spec["reach_mm"]
        if _mixtape_ring_conflict(near, far, "both", None, "", "", bands=bands):
            raise dvd_video.DvdVideoError("With its exact size the DVD video overlaps the picture. Use a smaller picture or fewer files.")

    atomic = bool(spec.get("atomic"))
    splice = splice_mixtape_into_iso
    if video_ts:
        splice = functools.partial(
            dvd_video.splice_dvd_mixtape_into_iso, video_ts=video_ts, check=check_picture if spec.get("reach_mm") else None
        )
    manifest = splice(
        iso_path=out_iso,
        inputs=inputs,
        volume_label=spec["volume_label"],
        zone=spec["zone"],
        outer_max_mb=spec.get("outer_max_mb", 0.0),
        inner_max_mb=spec.get("inner_max_mb", 0.0),
        middle_mm=spec.get("middle_mm"),
        hidden=bool(spec.get("hidden")),
        share=spec.get("share"),
        preset=spec.get("preset", "dvd-5-120mm"),
        presets_dir=PRESETS_DIR,
        log=emit,
        verify=True,
        cancel=cancel,
        atomic=atomic,
        before_swap=before_swap,
        json_files=json_files if atomic else None,
        disc_id=disc_id,
        disc_hint=out_iso.stem,
        previous=spec.get("previous"),
    )
    if not atomic:
        for fname, doc in json_files(manifest).items():
            (out_dir / fname).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    rings = " and ".join(f"{b['r0_mm']}–{b['r1_mm']} mm" for b in manifest.get("bands") or [])
    rings = rings or f"{manifest['data_band_mm'][0]}–{manifest['data_band_mm'][1]} mm"
    emit(f"[mixtape] Hybrid ISO ready: {out_iso.name} ({manifest['file_count']} file(s), {rings}).")
    return manifest


@app.get("/api/mixtape/staging")
async def api_mixtape_get_staging(preset: str = "dvd-5-120mm") -> dict[str, Any]:
    return await asyncio.to_thread(_mixtape_staging_payload, preset=preset)


@app.post("/api/mixtape/staging/config")
async def api_mixtape_update_config(
    enabled: Optional[bool] = Form(default=None),
    volume_label: Optional[str] = Form(default=None),
    zone: Optional[str] = Form(default=None),
    include_guide: Optional[bool] = Form(default=None),
    include_playlist: Optional[bool] = Form(default=None),
    preset: str = Form(default="dvd-5-120mm"),
    outer_max_mb: Optional[float] = Form(default=None),
    inner_max_mb: Optional[float] = Form(default=None),
    dvd_player: Optional[bool] = Form(default=None),
    tv: Optional[str] = Form(default=None),
    aspect: Optional[str] = Form(default=None),
    keep_originals: Optional[bool] = Form(default=None),
    cd_player: Optional[bool] = Form(default=None),
    bd_player: Optional[bool] = Form(default=None),
    hidden: Optional[bool] = Form(default=None),
    share: Optional[float] = Form(default=None),
    middle_mm: Optional[float] = Form(default=None),
    player_auto: Optional[bool] = Form(default=None),
) -> dict[str, Any]:
    doc = _load_mixtape_staging()
    _check_dvd_options(tv, aspect)
    if player_auto and (dvd_player or cd_player or bd_player):
        raise HTTPException(status_code=400, detail="Choose a player, or let HoloBurn choose it (player_auto), not both.")
    if player_auto is not None:
        doc["player_auto"] = player_auto
        if player_auto:
            doc["dvd_player"] = doc["cd_player"] = doc["bd_player"] = False
    elif any(v is not None for v in (dvd_player, cd_player, bd_player)):
        doc["player_auto"] = False  # the owner's own choice, also when it is "no player"
    doc.update(_with_placing(doc, {"hidden": hidden, "share": share, "middle_mm": middle_mm}))
    if dvd_player and (problem := _dvd_problem(preset) or (dvd_video.TREE_REFUSED if _has_tree(doc["files"]) else None)):
        raise HTTPException(status_code=400, detail=problem)
    if cd_player and (problem := _cd_player_problem(preset, doc["files"])):
        raise HTTPException(status_code=400, detail=problem)
    if bd_player and (problem := _bd_player_problem(preset, doc["files"])):
        raise HTTPException(status_code=400, detail=problem)
    if cd_player or dvd_player or bd_player:  # one disc is for one kind of player, so the other options go off
        doc["cd_player"] = doc["dvd_player"] = doc["bd_player"] = False
    for key, value in (("dvd_player", dvd_player), ("cd_player", cd_player), ("bd_player", bd_player), ("tv", tv), ("aspect", aspect), ("keep_originals", keep_originals)):
        if value is not None:
            doc[key] = value
    if doc["hidden"] and (hidden or dvd_player or cd_player or bd_player) and (problem := _hidden_problem(preset, doc)):
        raise HTTPException(status_code=400, detail=problem)
    for key, value in (("outer_max_mb", outer_max_mb), ("inner_max_mb", inner_max_mb)):
        if value is not None:
            if not 0 <= value < 1e9:
                raise HTTPException(status_code=400, detail="A ring limit is a size in MB, 0 or more (0 = no limit).")
            doc[key] = value
    if enabled is not None:
        doc["enabled"] = bool(enabled)
    if volume_label is not None:
        doc["volume_label"] = sanitize_volume_label(volume_label)
    if zone is not None and zone.strip().lower() in MIXTAPE_ZONES:
        doc["zone"] = zone.strip().lower()
    if include_guide is not None:
        doc["include_guide"] = bool(include_guide)
    if include_playlist is not None:
        doc["include_playlist"] = bool(include_playlist)
    _save_mixtape_staging(doc)
    return await asyncio.to_thread(_mixtape_staging_payload, preset=preset)


def _append_staged(doc: dict[str, Any], entry: dict[str, Any]) -> None:
    """The first file turns "Add these files to new discs" on. After that the switch is the owner's: more files leave it alone."""
    if not doc["files"]:
        doc["enabled"] = True
    doc["files"].append(entry)


def _stage_entry(
    doc: dict[str, Any], *, name: str, fid: str, stored_name: str, size: int, folder: Optional[str] = None, path: str = ""
) -> dict[str, Any]:
    """Add a file that is already in MIXTAPE_FILES_DIR to the staging doc (an upload and a converted file alike). With
    `path` (clean_tree_path) it keeps that folder tree, and its folder counts for nothing."""
    entry = {
        "id": fid,
        "name": name,
        "folder": "Extras" if path else normalize_folder(folder if folder and folder != "auto" else None, name),
        "size_bytes": size,
        "source_type": "staged",
        "stored_name": stored_name,
        "added_at": time.time(),
        **({"path": path} if path else {}),
    }
    _append_staged(doc, entry)
    return entry


def _upload_tree_places(paths: str, count: int) -> list[tuple[str, str]]:
    """(folder path, name) of each uploaded file from the `paths` form field: a JSON list with one relative path per
    file, as a browser's webkitRelativePath gives ("MyGame/data/a.bin"). 400 for anything a disc cannot keep."""
    try:
        items = json.loads(paths)
    except (ValueError, RecursionError):
        items = None
    if not isinstance(items, list) or len(items) != count or not all(isinstance(p, str) for p in items):
        raise HTTPException(status_code=400, detail="'paths' must be a JSON list with one relative path for each file.")
    out: list[tuple[str, str]] = []
    for item in items:
        text = item.replace("\\", "/")
        folder, _, name = text.rpartition("/")
        if text.startswith("/") or name in ("", ".", "..") or any(unicodedata.category(c) in ("Cc", "Cs") for c in name):
            raise HTTPException(status_code=400, detail=f"Not a relative file path: {item[:80]!r}.")
        try:
            out.append((clean_tree_path(folder, name), name))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return out


@app.post("/api/mixtape/staging/upload")
async def api_mixtape_upload_files(
    files: list[UploadFile] = File(...),
    folder: Optional[str] = Form(default=None),
    preset: str = Form(default="dvd-5-120mm"),
    paths: Optional[str] = Form(default=None),
) -> dict[str, Any]:
    """With `paths` the files keep a folder tree (see _upload_tree_places). One request takes at most 1000 files
    (the form parser's limit), so a bigger folder is sent in several requests."""
    places = _upload_tree_places(paths, len(files)) if isinstance(paths, str) and paths else None
    stored: list[dict[str, Any]] = []
    written: list[Path] = []
    MIXTAPE_FILES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        for i, uf in enumerate(files):
            if not uf or not (uf.filename or places):
                continue
            path, orig_name = places[i] if places else ("", Path(uf.filename).name.strip() or "file.bin")
            fid = uuid.uuid4().hex[:10]
            ext = Path(orig_name).suffix.lower()[:16]
            stored_name = f"{fid}{ext}"
            dest = MIXTAPE_FILES_DIR / stored_name
            written.append(dest)
            sz = 0
            with dest.open("wb") as out_f:
                while True:
                    chunk = await uf.read(1024 * 1024)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    sz += len(chunk)
            stored.append({"name": orig_name, "path": path, "fid": fid, "stored_name": stored_name, "size": sz})
    except BaseException:  # nothing lists these yet, so nothing would ever remove them
        for p in written:
            p.unlink(missing_ok=True)
        raise
    # Load only now, with no await up to the save: what happened while the files arrived is kept.
    doc = _load_mixtape_staging()
    added = [_stage_entry(doc, folder=folder, **item) for item in stored]
    _save_mixtape_staging(doc)
    payload = await asyncio.to_thread(_mixtape_staging_payload, preset=preset)
    payload["added"] = added
    return payload


# Converting audio and video for the Mixtape (app/mixtape_media.py). Always a background job, polled at
# GET /api/jobs/{id}: a video can take hours, which no web request or proxy waits for. The job runs in the
# generate queue (one at a time, so it does not fight a build for the CPU) and can be cancelled like any job.
MIXTAPE_CONVERT_DIR = MIXTAPE_STAGING_DIR / "convert"
MIXTAPE_ROOM_RESERVE = 16 * 1024  # left over for the playlist, the new file's directory entry and rounding


def _mixtape_free_bytes(preset: str, new_media: Any = None, largest: float = 1.0) -> int:
    """Room left on the disc for one more file: what the layout says fits, minus what is already staged. For several
    files, `new_media` is a list and `largest` the biggest one's share of them all.
    `new_media` is (is a video, seconds) of the file being converted: with "Also play in a DVD player" its DVD video
    takes room too."""
    doc = _load_mixtape_staging()
    if doc["cd_player"] and not _cd_player_problem(preset, doc["files"]):
        return 10**12  # music tracks: the minutes count, not the size of the files
    if doc["bd_player"] and not _bd_player_problem(preset, doc["files"]):
        return bd_mixtape.check_film([], preset, doc["zone"], PRESETS_DIR)["room_bytes"]  # the disc is for this one film
    dvd_player = doc["dvd_player"] and not _dvd_problem(preset) and not _has_tree(doc["files"])
    keep = doc["keep_originals"]
    place = _with_placing(doc, None)
    place["hidden"] = hidden = doc["hidden"] and not _hidden_problem(preset, doc)
    lay = _mixtape_layout(
        doc["files"], dvd_player=dvd_player, keep_originals=keep,
        preset=preset, zone=doc["zone"], include_guide=doc["include_guide"], presets_dir=PRESETS_DIR,
        outer_max_mb=doc["outer_max_mb"], inner_max_mb=doc["inner_max_mb"],
        iso_total_sectors=_placed_by_radius_sectors(preset, doc["zone"], hidden), **place,
    )
    new = new_media if isinstance(new_media, list) else [new_media] if new_media else []
    dvd_bytes = dvd_video.estimate_bytes(new) if dvd_player else 0
    tail = lay.get("tail_sectors", lay["disc_id_sectors"])
    start, total, data = lay["metadata_sectors"], lay["total_sectors"], lay["data_sectors"]
    if doc["zone"] == "middle" and doc["middle_mm"]:  # the ring only grows outwards from there
        start = max(start, radius_mm_to_lba(doc["middle_mm"], lay["r_inner_mm"], lay["r_outer_mm"], total))
    free = total - tail - start
    if hidden:  # the files take only their share of the turns, each in whole clusters
        data = max(data, math.ceil(lay["effective_data_bytes"] / SECTOR_SIZE))  # a refused layout places none
        free = int(free * doc["share"]) - lay["cluster_align"]
    free -= 16 + data
    room = free * SECTOR_SIZE - MIXTAPE_ROOM_RESERVE - dvd_bytes
    if dvd_bytes and not keep:  # only the DVD video goes on the disc, so it alone has to fit
        return max(0, free * SECTOR_SIZE - MIXTAPE_ROOM_RESERVE) if room > 0 else 0
    # Ring limits: a file goes into one ring, so the most one more can be is what the roomiest ring has left.
    used = {b["zone"]: b["bytes"] for b in lay["bands"]}
    zones = ("outer", "inner") if doc["zone"] == "both" else (doc["zone"],)
    set_ring = "inner" if doc["zone"] == "inner" else "outer"  # the DVD video's ring
    left = {z: doc[f"{z}_max_mb"] * 1_000_000 - used.get(z, 0) - (dvd_bytes if z == set_ring else 0) for z in zones if doc.get(f"{z}_max_mb")}
    if set_ring in left and left[set_ring] < 0:
        return 0
    if len(left) == len(zones):
        rings = max(left.values())
        if len(left) == 2:  # several files can use both rings, but each ring can end up short of one file
            rings = max(rings, sum(max(0, v) for v in left.values()) / (1 + 2 * largest))
        room = min(room, int(rings))
    return max(0, room)


async def _mixtape_next_track() -> int:
    doc = _load_mixtape_staging()
    return mixtape_media.next_track_number(
        [str(f.get("name") or "") for f in doc["files"] if f.get("folder") == "Audio" and not f.get("path")]
    )


async def _mixtape_stage_converted(path: Path, name: str, folder: Optional[str] = None) -> dict[str, Any]:
    """Stage a converted file like an upload. Runs on the event loop, like the other staging endpoints, so it
    cannot interleave with them."""
    doc = _load_mixtape_staging()
    fid = uuid.uuid4().hex[:10]
    stored_name = f"{fid}{path.suffix.lower()}"
    os.replace(path, MIXTAPE_FILES_DIR / stored_name)
    entry = _stage_entry(doc, name=name, fid=fid, stored_name=stored_name, size=(MIXTAPE_FILES_DIR / stored_name).stat().st_size, folder=folder)
    _save_mixtape_staging(doc)
    return entry


def _new_convert_dir() -> Path:
    # Work folders older than a day are left over from a crash (a conversion stops after 4 hours at most).
    if MIXTAPE_CONVERT_DIR.is_dir():
        for old in MIXTAPE_CONVERT_DIR.iterdir():
            try:
                if time.time() - old.stat().st_mtime > 86400:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
    work = MIXTAPE_CONVERT_DIR / uuid.uuid4().hex[:10]
    work.mkdir(parents=True, exist_ok=True)
    return work


@app.post("/api/mixtape/staging/convert")
async def api_mixtape_convert(
    file: UploadFile = File(...),
    kind: str = Form(default="auto"),  # auto | audio | video
    audio_kbps: int = Form(default=0),  # 0 = fit the room left
    video_kbps: int = Form(default=0),  # 0 = fit the room left
    max_height: int = Form(default=mixtape_media.VIDEO_DEFAULT_HEIGHT),
    budget_bytes: Optional[int] = Form(default=None),  # omitted: the room the layout of `preset` has left
    preset: str = Form(default="dvd-5-120mm"),
    folder: Optional[str] = Form(default=None),  # target folder; omitted or "auto": by the converted file's type
) -> dict[str, Any]:
    kind = (kind or "auto").strip().lower()
    if kind not in ("auto", "audio", "video"):
        raise HTTPException(status_code=400, detail="kind must be auto, audio or video.")
    if audio_kbps != 0 and not 32 <= audio_kbps <= mixtape_media.AUDIO_MAX_KBPS:
        raise HTTPException(status_code=400, detail=f"audio_kbps must be 0 (fit the room) or 32 to {mixtape_media.AUDIO_MAX_KBPS}.")
    if video_kbps != 0 and not 100 <= video_kbps <= mixtape_media.VIDEO_MAX_KBPS:
        raise HTTPException(status_code=400, detail=f"video_kbps must be 0 (fit the room) or 100 to {mixtape_media.VIDEO_MAX_KBPS}.")
    if not 0 <= max_height <= 4320:
        raise HTTPException(status_code=400, detail="max_height must be between 0 and 4320.")
    max_height = max_height or mixtape_media.VIDEO_DEFAULT_HEIGHT
    orig_name = Path(file.filename or "").name.strip()
    if not orig_name:
        raise HTTPException(status_code=400, detail="No file.")

    work = _new_convert_dir()
    try:
        src = work / f"in{Path(orig_name).suffix.lower()[:16]}"
        with src.open("wb") as out_f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                out_f.write(chunk)
        try:
            info = await asyncio.to_thread(mixtape_media.probe, src)
            eff = info["kind"] if kind == "auto" else kind
            if eff == "other" or (eff == "audio" and not info["has_audio"]) or (eff == "video" and not info["has_video"]):
                raise mixtape_media.MediaError(
                    "This file has no audio or video." if eff == "other" else f"This file has no {eff}, so it can't be converted as {eff}."
                )
            new_media = (eff == "video", float(info["duration_s"] or 0))
            budget = budget_bytes if budget_bytes is not None else await asyncio.to_thread(_mixtape_free_bytes, preset, new_media)
            if budget <= 0:
                raise mixtape_media.MediaError("There is no space left on the disc for another file.")
            if eff == "video":
                mixtape_media.plan_video(info, video_kbps, max_height, budget)  # raises TooLongError now, not hours later
            else:
                mixtape_media.plan_audio(info, audio_kbps, budget)
        except mixtape_media.MediaError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise

    loop = asyncio.get_running_loop()
    meta: dict[str, Any] = {"mixtape_convert": {"source": orig_name, "kind": eff}, "work_dir": str(work)}

    def _run(emit: Any, is_cancelled: Any) -> None:
        try:
            def on_loop(coro: Any) -> Any:
                return asyncio.run_coroutine_threadsafe(coro, loop).result()

            room = budget_bytes if budget_bytes is not None else _mixtape_free_bytes(preset, new_media)  # queued behind other conversions: look again
            marks = {"next": 0.1}

            def progress(frac: float) -> None:
                if frac >= marks["next"]:
                    emit(f"[convert] {int(frac * 100)}%")
                    marks["next"] = (int(frac * 10) + 1) / 10

            emit(f"[convert] {orig_name}: {eff}, {info['duration_s']:.0f} s, room {room / 1_000_000:.1f} MB")
            common = dict(info=info, source_name=orig_name, cancel=is_cancelled, on_progress=progress)
            if eff == "video":
                res = mixtape_media.convert_video(src, work, video_kbps=video_kbps, max_height=max_height, budget_bytes=room, **common)
            else:
                res = mixtape_media.convert_audio(src, work, audio_kbps=audio_kbps, budget_bytes=room, next_track=on_loop(_mixtape_next_track()), **common)
            if is_cancelled():
                raise mixtape_media.MediaCancelled("Cancelled.")
            entry = on_loop(_mixtape_stage_converted(res["path"], res["name"], folder))
            meta["converted"] = {k: res[k] for k in ("name", "in_bytes", "out_bytes", "seconds", "kbps", "kind")}
            meta["added"] = entry
            emit(f"[convert] Staged '{res['name']}' ({res['in_bytes']} -> {res['out_bytes']} bytes, {res['kbps']} kbps).")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    job = start_job(
        kind="mixtape-convert",
        title=f"Convert for Mixtape: {orig_name}",
        cmd=[],
        cwd=work.parent,
        uses_drive=False,
        meta=meta,
        py_task=_run,
    )
    return {"ok": True, "job_id": job.id, "job": job.to_dict(), "kind": eff}


# An album uploaded as a folder (app/album.py): its songs go into the Mixtape, its cover into the Asset Library.
ALBUM_FILE_OVERHEAD = 4 * 1024  # a track's directory entries and the unused end of its last sector
ALBUM_COVER_ROOM = 200 * 1024  # the picture convert_audio puts in every MP3 (at most 600 px wide)
ALBUM_COVER_SIDE = 3000

def _plan_album(infos: list[dict[str, Any]], audio_kbps: int, keep_files: bool, room: int) -> tuple[int, int]:
    """(bitrate for every track, bytes the album takes). MediaError if it does not fit in `room`."""
    if keep_files:
        kbps, need = 0, sum(i["size_bytes"] + ALBUM_FILE_OVERHEAD for i in infos)
    else:
        def size_at(rate: int) -> int:
            return sum(
                ALBUM_FILE_OVERHEAD + (
                    i["size_bytes"] if mixtape_media.plan_audio(i, rate)["copy"]
                    else int(i["duration_s"] * rate * 125) + (ALBUM_COVER_ROOM if i["has_cover"] else 0)
                )
                for i in infos
            )

        rates = [audio_kbps] if audio_kbps else sorted(mixtape_media.AUDIO_STEPS, reverse=True)
        kbps = next((r for r in rates if size_at(r) <= room), rates[-1])
        need = size_at(kbps)
    if need > room:
        raise mixtape_media.MediaError(
            f"The album does not fit: it needs {need / 1e6:.0f} MB and the disc has {room / 1e6:.0f} MB left. "
            + ("Pick a lower quality or make" if keep_files or audio_kbps else "Make")
            + " more room, for example with a smaller picture."
        )
    return kbps, need


async def _stage_album(files: list[tuple[Path, str]], album: str) -> list[dict[str, Any]]:
    """Stage all tracks at once. On the event loop, so no other staging request comes in between."""
    doc = _load_mixtape_staging()
    if not doc["files"] and doc["volume_label"] in (_default_mixtape_staging()["volume_label"], doc.get("album_label")):
        doc["volume_label"] = doc["album_label"] = sanitize_volume_label(album)  # a label the owner typed stays
    entries: list[dict[str, Any]] = []
    moved: list[Path] = []
    try:
        for path, name in files:
            fid = uuid.uuid4().hex[:10]
            dest = MIXTAPE_FILES_DIR / f"{fid}{path.suffix.lower()}"
            os.replace(path, dest)
            moved.append(dest)
            entries.append(_stage_entry(doc, name=name, fid=fid, stored_name=dest.name, size=dest.stat().st_size, folder="Audio"))
        _save_mixtape_staging(doc)
    except BaseException:
        for p in moved:
            p.unlink(missing_ok=True)
        raise
    return entries


def _import_album_cover(data: bytes, album: str, artist: str, work: Path) -> str:
    """The cover as an Asset Library picture. Returns its item id."""
    tmp = work / "cover.jpg"
    tmp.write_bytes(data)
    return str(_ingest_library_file(tmp, "cover.jpg", name=f"{album} cover", author=artist, tags=["album cover"])["id"])


@app.post("/api/mixtape/staging/album")
async def api_mixtape_add_album(
    files: list[UploadFile] = File(...),  # the songs, and the cover if it is a file
    paths: str = Form(default=""),  # JSON list: where each file was in the folder; empty: the file names
    audio_kbps: int = Form(default=0),  # 0 = one bitrate for all songs that fits the room left
    keep_files: bool = Form(default=False),  # the files as they are, not MP3
    preset: str = Form(default="dvd-5-120mm"),
) -> dict[str, Any]:
    if audio_kbps != 0 and not 32 <= audio_kbps <= mixtape_media.AUDIO_MAX_KBPS:
        raise HTTPException(status_code=400, detail=f"audio_kbps must be 0 (fit the room) or 32 to {mixtape_media.AUDIO_MAX_KBPS}.")
    try:
        given = json.loads(paths) if paths.strip() else [f.filename or "" for f in files]
    except ValueError:
        given = None
    if not isinstance(given, list) or len(given) != len(files) or not all(isinstance(p, str) for p in given):
        raise HTTPException(status_code=400, detail="paths must be a JSON list with one path for each file.")
    rels = [album_files.clean_path(p) for p in given]
    try:
        songs, pictures = album_files.pick(rels)
    except album_files.AlbumError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    folder = album_files.folder_name([rels[i] for i in songs]) or "Music"

    work = await asyncio.to_thread(_new_convert_dir)

    def _store(i: int) -> Path:
        dest = work / f"in{i:04d}{rels[i].suffix.lower()}"  # a known ending: pick() took no others
        with dest.open("wb") as out_f:
            shutil.copyfileobj(files[i].file, out_f, 1024 * 1024)
        return dest

    try:
        need = sum(files[i].size or 0 for i in (*songs, *pictures[:1]))
        free = shutil.disk_usage(work).free
        if need > free:
            raise HTTPException(status_code=507, detail=f"Not enough free disk space for the album: about {need / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free.")
        stored = [(rels[i], await asyncio.to_thread(_store, i)) for i in songs]
        picture = await asyncio.to_thread(_store, pictures[0]) if pictures else None
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    loop = asyncio.get_running_loop()
    meta: dict[str, Any] = {"mixtape_album": {"folder": folder, "tracks": len(stored)}, "work_dir": str(work)}

    def _run(emit: Any, is_cancelled: Any) -> None:
        def on_loop(coro: Any) -> Any:
            return asyncio.run_coroutine_threadsafe(coro, loop).result()

        def check_cancel() -> None:
            if is_cancelled():
                raise mixtape_media.MediaCancelled("Cancelled.")

        try:
            emit(f"[album] {folder}: reading {len(stored)} tracks")
            tracks: list[album_files.Track] = []
            for rel, f in stored:
                check_cancel()
                try:
                    info = mixtape_media.probe(f)
                except mixtape_media.MediaError as exc:
                    raise mixtape_media.MediaError(f"'{rel.name}': {exc}") from exc
                if not info["has_audio"]:
                    raise mixtape_media.MediaError(f"'{rel.name}' has no audio.")
                tracks.append(album_files.Track(rel, f, info))
            tracks = album_files.in_track_order(tracks)
            album, artist = album_files.title_and_artist(tracks)
            meta["mixtape_album"].update(album=album, artist=artist)
            infos = [t.info for t in tracks]
            total_s = sum(i["duration_s"] for i in infos)
            sizes = [i["size_bytes"] if keep_files else i["duration_s"] for i in infos]
            room = _mixtape_free_bytes(preset, [(False, i["duration_s"]) for i in infos], max(sizes) / (sum(sizes) or 1))
            kbps, need = _plan_album(infos, audio_kbps, keep_files, room)
            free = shutil.disk_usage(work).free
            if need > free and not keep_files:
                raise NotEnoughSpace(f"Not enough free disk space for the album: about {need / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free.")
            emit(f"[album] {total_s / 60:.0f} min, {'original files' if keep_files else f'{kbps} kbps'}, about {need / 1e6:.0f} MB of {room / 1e6:.0f} MB")

            first = on_loop(_mixtape_next_track())
            done: list[tuple[Path, str]] = []
            done_s = 0.0
            shown = 0

            def progress(frac: float) -> None:
                nonlocal shown
                pct = int(100 * (done_s + frac * seconds) / total_s) if total_s else 0
                if pct >= shown + 5:
                    shown = pct - pct % 5
                    emit(f"[convert] {shown}%")

            for n, (rel, f, info) in enumerate(tracks, start=first):
                check_cancel()
                seconds = info["duration_s"]
                info = {**info, "tags": {**info["tags"], "track": n}}  # one running number, over all the album's discs
                if keep_files:
                    name = str(Path(mixtape_media.audio_name(info, rel.name)).with_suffix(f.suffix))
                    dest = f
                else:
                    try:
                        res = mixtape_media.convert_audio(f, work / f"out{n:04d}", info=info, source_name=rel.name, audio_kbps=kbps, cancel=is_cancelled, on_progress=progress)
                    except mixtape_media.MediaCancelled:
                        raise
                    except mixtape_media.MediaError as exc:
                        raise mixtape_media.MediaError(f"'{rel.name}': {exc}") from exc
                    name, dest = res["name"], res["path"]
                done.append((dest, name))
                progress(1.0)
                done_s += seconds
            cover = album_files.cover_jpeg(picture, tracks[0], ALBUM_COVER_SIDE)  # before the songs are moved away
            job_now = next(j for j in list(JOBS.values()) if j.meta is meta)
            with job_now._commit_lock:  # a cancel after this point is refused, so status and files agree
                check_cancel()
                job_now._committed = True
            entries = on_loop(_stage_album(done, album))
            meta["album_added"] = {
                "count": len(entries), "bytes": sum(e["size_bytes"] for e in entries), "kbps": kbps, "cover_item_id": None,
            }
            emit(f"[album] Staged {len(entries)} tracks.")
            try:
                if cover:
                    meta["album_added"]["cover_item_id"] = _import_album_cover(cover, album, artist, work)
            except Exception as exc:  # the songs are in: a cover that can't be read does not undo them
                emit(f"[album] The cover could not be added to the Asset Library: {exc}")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    job = start_job(
        kind="mixtape-convert",
        title=f"Add album to Mixtape: {folder}",
        cmd=[],
        cwd=work.parent,
        uses_drive=False,
        meta=meta,
        py_task=_run,
    )
    return {"ok": True, "job_id": job.id, "job": job.to_dict()}


@app.post("/api/mixtape/staging/from-library")
async def api_mixtape_add_from_library(
    library_item_id: str = Form(...),
    folder: Optional[str] = Form(default=None),
    preset: str = Form(default="dvd-5-120mm"),
) -> dict[str, Any]:
    lib_meta, asset_p, _ = _resolve_library_asset(library_item_id.strip())
    if not asset_p.is_file():
        raise HTTPException(status_code=404, detail="Library asset file not found.")
    doc = _load_mixtape_staging()
    display_name = str(lib_meta.get("name") or asset_p.stem).strip()
    if not display_name.lower().endswith(asset_p.suffix.lower()):
        display_name = f"{display_name}{asset_p.suffix.lower()}"
    kind = str(lib_meta.get("kind") or "")
    default_folder = {"model": "3D", "image": "Images", "video": "Video"}.get(kind) or categorize_filename(display_name)
    eff_folder = normalize_folder(folder if folder and folder != "auto" else default_folder, display_name)
    entry = {
        "id": uuid.uuid4().hex[:10],
        "name": display_name,
        "folder": eff_folder,
        "size_bytes": asset_p.stat().st_size,
        "source_type": "library",
        "library_item_id": library_item_id.strip(),
        "added_at": time.time(),
    }
    _append_staged(doc, entry)
    _save_mixtape_staging(doc)
    return await asyncio.to_thread(_mixtape_staging_payload, preset=preset)


@app.patch("/api/mixtape/staging/file/{file_id}")
async def api_mixtape_update_file(
    file_id: str,
    folder: Optional[str] = Form(default=None),
    name: Optional[str] = Form(default=None),
    preset: str = Form(default="dvd-5-120mm"),
    path: Optional[str] = Form(default=None),
) -> dict[str, Any]:
    """`path`: its folder tree ("" takes it out of the tree). Without one, picking another folder also takes it out."""
    doc = _load_mixtape_staging()
    target = next((f for f in doc["files"] if f.get("id") == file_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Staged file not found.")
    new_name = Path(name.strip()).name if name is not None and name.strip() else str(target.get("name") or "")
    new_folder = normalize_folder(folder, new_name) if folder is not None and folder.strip() else None
    tree = str(target.get("path") or "")
    if path is not None:
        tree = path
    elif new_folder and new_folder != target.get("folder"):
        tree = ""
    try:
        tree = clean_tree_path(tree, new_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if tree:
        new_folder = "Extras"
    elif target.get("path") and not new_folder:
        new_folder = categorize_filename(new_name)
    target["name"] = new_name
    if new_folder:
        target["folder"] = new_folder
    target.pop("path", None)
    if tree:
        target["path"] = tree
    _save_mixtape_staging(doc)
    return await asyncio.to_thread(_mixtape_staging_payload, preset=preset)


@app.delete("/api/mixtape/staging/file/{file_id}")
async def api_mixtape_delete_file(file_id: str, preset: str = "dvd-5-120mm") -> dict[str, Any]:
    doc = _load_mixtape_staging()
    kept = []
    removed = None
    for f in doc["files"]:
        if f.get("id") == file_id:
            removed = f
        else:
            kept.append(f)
    if not removed:
        raise HTTPException(status_code=404, detail="Staged file not found.")
    if removed.get("source_type") == "staged" and removed.get("stored_name"):
        p = (MIXTAPE_FILES_DIR / Path(str(removed["stored_name"])).name).resolve()
        if p.parent == MIXTAPE_FILES_DIR.resolve() and p.is_file():
            try:
                p.unlink()
            except Exception:
                pass
    doc["files"] = kept
    _save_mixtape_staging(doc)
    return await asyncio.to_thread(_mixtape_staging_payload, preset=preset)


@app.delete("/api/mixtape/staging/tree")
async def api_mixtape_delete_tree(path: str, preset: str = "dvd-5-120mm") -> dict[str, Any]:
    """Remove every staged file under one folder of a tree ("MyGame") at once."""
    try:
        root = clean_tree_path(path).lower()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    doc = _load_mixtape_staging()
    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for f in doc["files"]:
        under = root and f"{str(f.get('path') or '').lower()}/".startswith(f"{root}/")
        (removed if under else kept).append(f)
    if not removed:
        raise HTTPException(status_code=404, detail="No staged files are in that folder.")
    doc["files"] = kept
    _save_mixtape_staging(doc)
    for f in removed:
        if f.get("source_type") == "staged" and f.get("stored_name"):
            p = (MIXTAPE_FILES_DIR / Path(str(f["stored_name"])).name).resolve()
            if p.parent == MIXTAPE_FILES_DIR.resolve():
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
    return await asyncio.to_thread(_mixtape_staging_payload, preset=preset)


@app.delete("/api/mixtape/staging")
async def api_mixtape_clear_staging(preset: str = "dvd-5-120mm") -> dict[str, Any]:
    doc = _load_mixtape_staging()
    for f in doc["files"]:
        if f.get("source_type") == "staged" and f.get("stored_name"):
            p = (MIXTAPE_FILES_DIR / Path(str(f["stored_name"])).name).resolve()
            if p.parent == MIXTAPE_FILES_DIR.resolve() and p.is_file():
                try:
                    p.unlink()
                except Exception:
                    pass
    doc["files"] = []
    doc["enabled"] = False
    doc["player_auto"] = True  # the choice was made for the files that are gone
    _save_mixtape_staging(doc)
    return await asyncio.to_thread(_mixtape_staging_payload, preset=preset)


@app.post("/api/outputs/{item_id}/apply-mixtape")
@_drop_output_on_error
async def api_apply_mixtape_to_output(
    item_id: str,
    in_place: bool = Form(True),
    volume_label: Optional[str] = Form(default=None),
    zone: Optional[str] = Form(default=None),
    include_guide: Optional[bool] = Form(default=None),
    outer_max_mb: Optional[float] = Form(default=None),
    inner_max_mb: Optional[float] = Form(default=None),
    dvd_player: Optional[bool] = Form(default=None),
    tv: Optional[str] = Form(default=None),
    aspect: Optional[str] = Form(default=None),
    keep_originals: Optional[bool] = Form(default=None),
    bd_player: Optional[bool] = Form(default=None),
    hidden: Optional[bool] = Form(default=None),
    share: Optional[float] = Form(default=None),
    middle_mm: Optional[float] = Form(default=None),
) -> dict[str, Any]:
    if item_id in CALIBRATION_RANDOM_ISOS:
        raise HTTPException(status_code=400, detail="Cannot apply Mixtape to calibration random ISO.")
    src_iso = _resolve_iso(item_id)
    preset = str(_read_json_dict(src_iso.parent / "meta.json").get("preset") or "dvd-5-120mm")
    await _bd_film_ready(preset, options={"dvd_player": dvd_player, "bd_player": bd_player})
    _refuse_audio_cd(src_iso, "This disc has music tracks, so it can't get a Mixtape. Use a disc image without music.")
    _refuse_if_iso_written(src_iso)  # a generate or another splice is still writing it (or its .part copy)
    if in_place:
        _refuse_if_iso_burning(src_iso)  # the splice replaces this ISO
        try:
            ensure_room_for_copy(src_iso.stat().st_size, src_iso.parent)  # the job checks again
        except NotEnoughSpace as exc:
            raise HTTPException(status_code=507, detail=str(exc))
    src_dir = src_iso.parent
    src_meta = {}
    if (src_dir / "meta.json").is_file():
        try:
            src_meta = json.loads((src_dir / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            pass
    base_name = str(src_meta.get("name") or src_iso.stem)
    is_cd = src_meta.get("media_type") == "cd"  # the engine owns a CD's filesystem: the image is built again with the files

    if in_place:
        target_dir = src_dir
        target_iso = src_iso
        copy_from = None
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        slug = _ensure_unique_project_slug(f"{base_name}-mixtape", "mixtape")
        target_dir = _claim_output_dir(OUTPUTS_DIR / f"{stamp}_{slug}")
        _drop_on_error(UPLOADS_DIR / target_dir.name)  # a CD copy stages its data folder there
        target_iso = target_dir / f"{slug}.iso"
        copy_from = src_iso
        # Copy companion previews/keys/meta so the new hybrid output card looks complete
        for extra in src_dir.iterdir():
            if extra.is_file() and extra.suffix.lower() in (".png", ".txt", ".json") and extra.name != "mixtape.json":
                if is_cd and extra.name.endswith(".iso.json"):
                    continue  # the engine sidecar of the old image: the rebuild writes its own
                try:
                    shutil.copy2(extra, target_dir / extra.name)
                except Exception:
                    pass
        if (src_dir / CD_SOURCE_DIR).is_dir():
            shutil.copytree(src_dir / CD_SOURCE_DIR, target_dir / CD_SOURCE_DIR, dirs_exist_ok=True)
        new_meta = dict(src_meta)
        new_meta["name"] = slug
        new_meta.pop("disc_id", None)  # a copy is its own disc
        (target_dir / "meta.json").write_text(json.dumps(new_meta, indent=2), encoding="utf-8")

    spec = _apply_mixtape_spec(
        src_iso,
        target_dir,
        target_iso,
        volume_label=volume_label,
        zone=zone,
        include_guide=include_guide,
        copy_from=copy_from,
        outer_max_mb=outer_max_mb,
        inner_max_mb=inner_max_mb,
        dvd_options={"dvd_player": dvd_player, "bd_player": bd_player, "tv": tv, "aspect": aspect, "keep_originals": keep_originals},
        placing={"hidden": hidden, "share": share, "middle_mm": middle_mm},
    )
    if is_cd:
        return _start_cd_mixtape_rebuild(spec, src_iso, src_meta, target_dir, target_iso, in_place)
    spec["atomic"] = in_place  # a finished ISO is spliced on a copy and swapped in at the end
    what = "Splice Mixtape"
    if spec.get("bd_player"):
        what = f"Add {bd_mixtape.LABELS[bd_mixtape.disc_kind(spec['preset'], PRESETS_DIR)]} movie"
    job = start_job(
        "mixtape-splice",
        f"{what} ({spec['zone']} ring) into {target_iso.name}",
        [],
        target_dir,
        uses_drive=False,
        meta={"output_dir": target_dir.name, "iso": str(target_iso), "mixtape_splice": spec,
              **({} if in_place else {"source_dir": src_dir.name})},
    )
    return job.to_dict()


@app.get("/api/outputs/{item_id}/mixtape")
async def api_get_output_mixtape(
    item_id: str,
    verify: bool = False,
    check: bool = False,
    zone: Optional[str] = None,
    include_guide: Optional[bool] = None,
    outer_max_mb: Optional[float] = None,
    inner_max_mb: Optional[float] = None,
    dvd_player: Optional[bool] = None,
    tv: Optional[str] = None,
    aspect: Optional[str] = None,
    keep_originals: Optional[bool] = None,
    bd_player: Optional[bool] = None,
    hidden: Optional[bool] = None,
    share: Optional[float] = None,
    middle_mm: Optional[float] = None,
) -> dict[str, Any]:
    """The output's Mixtape. With `check`, also whether the staged one can be applied to it ("apply")."""
    iso_p = _resolve_iso(item_id)
    mf = iso_p.parent / "mixtape.json"
    out: dict[str, Any] = {"has_mixtape": mf.is_file()}
    if check:
        out["apply"] = await asyncio.to_thread(
            _apply_mixtape_check, iso_p, zone, include_guide, outer_max_mb, inner_max_mb,
            {"dvd_player": dvd_player, "bd_player": bd_player, "tv": tv, "aspect": aspect, "keep_originals": keep_originals},
            {"hidden": hidden, "share": share, "middle_mm": middle_mm},
        )
    if not out["has_mixtape"]:
        return out
    out["mixtape"] = json.loads(mf.read_text(encoding="utf-8"))
    if large := _output_large_file_warning(iso_p.parent):
        out["large_file_warning"] = large
    if verify:
        kind = bd_mixtape.movie_kind(out["mixtape"])
        check_disc = (bd_mixtape.verify_movie, iso_p, kind) if kind else (verify_iso_with_xorriso, iso_p)
        out["verification"] = await asyncio.to_thread(*check_disc)
    return out


# ───────────────────────── Assistants (keys, activity log, MCP) ─────────────────────────

try:
    from assistants import current_actor
    from assistants_api import install_assistants
    from site_auth import install_site_auth
except ImportError:
    from app.assistants import current_actor
    from app.assistants_api import install_assistants
    from app.site_auth import install_site_auth

_assistants = install_assistants(app, sys.modules[__name__])

# ───────────────────────── Site password & Burn PIN ─────────────────────────
# Last: its middleware must run before every other one.
install_site_auth(app, sys.modules[__name__], _assistants)
