"""Seed scenarios of the mock drive (docs/specs/mock-drive.md, section 4).

A seed REPLACES the content of a mock data folder with a named scenario: settings, batches, presets, library,
outputs, projects, Mixtape staging, tray_caps, assistant keys, the Burn PIN. It is deterministic (a fixed random
seed and a fixed clock), so two agents on the same scenario see the same IDs.

    seed("mid-project", data_dir)                          # from code
    POST /api/mock/seed {"scenario": "mid-project"}        # mock mode only, refused while a job runs
    python -m mock_drive.seed mid-project --data-dir DIR   # a scenario's folder, before the server starts

Library items go through the app's own import code (`server._ingest_library_file`, and the compound and depth
endpoints), so seeded items look like real ones. Outputs are written directly: a folder with meta.json, project.json,
a preview PNG and a SPARSE ISO of the right size (stamped with a disc ID on a DVD). The scenario plans live in
`plans.py`; this file is the engine.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator, Optional

SEED_VERSION = 1
RNG_SEED = 20261217
NOW = 1797444000  # 2026-12-16 18:00:00 UTC: "now" for every seeded timestamp
DAY = 86400
MARKER_TEXT = "HoloBurn mock data folder. A real (non-mock) instance refuses to open it.\n"
MOCK_DEVICE = "mock:/dev/sr0"
BASE32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
# Everything a seed replaces (relative to the data folder). mock/state.json, mock/scenarios and the marker stay.
WIPE = ("library", "outputs", "projects", "mixtape", "Documents", "calibration", "uploads", "backups", "batches.json",
        "batch.json", "settings.json", "tray_caps.json", "preset_meta.json", "assistants.json", "activity.jsonl", "activity-keys.jsonl",
        "site_auth.json", "mock/seeded.json")

PENDING: list[tuple[Path, str]] = []  # seeds asked for at start-up, before the server module is complete


class SeedError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _mod(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError:
        return importlib.import_module(f"app.{name}")


def _server() -> Any:
    for n in ("server", "app.server"):
        if n in sys.modules and hasattr(sys.modules[n], "_ingest_library_file"):
            return sys.modules[n]
    return _mod("server")


def check_safe(data_dir: Path) -> None:
    """A seed replaces data, so it only runs in a folder that is a mock folder: the marker exists, or HOLOBURN_MOCK=1
    and the folder is empty (apart from mock/). Same rule as drive_backend.startup_checks (importing that here would run
    its start-up check on the wrong folder)."""
    if (data_dir / ".holoburn-mock").exists():
        return
    if data_dir.exists() and not data_dir.is_dir():
        raise SeedError(f"{data_dir} is not a folder.", 409)
    try:
        from app.drive_backend import data_entries
    except ImportError:
        from drive_backend import data_entries
    found = data_entries(data_dir)
    if found:
        names = ", ".join(found[:5]) + (", ..." if len(found) > 5 else "")
        raise SeedError(f"{data_dir} is not empty ({names}) and has no .holoburn-mock marker: it may be real data. A seed would replace it, so it refuses.", 409)
    if os.environ.get("HOLOBURN_MOCK", "") != "1":
        raise SeedError("Seeding needs HOLOBURN_MOCK=1 (or a data folder that already has the .holoburn-mock marker).", 409)


def jobs_busy() -> bool:
    """Is a job queued or running on the server in this process? (Not importable before the server module exists.)"""
    for n in ("server", "app.server"):
        srv = sys.modules.get(n)
        jobs = getattr(srv, "JOBS", None)
        if isinstance(jobs, dict):
            return any(getattr(j, "status", "") in ("queued", "running") for j in list(jobs.values()))
    return False


def seeded_name(data_dir: Path) -> Optional[str]:
    try:
        return str(json.loads((data_dir / "mock" / "seeded.json").read_text())["name"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ------------------------------------------------------------------------------------------------ small helpers

def ts_name(ts: float) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime(ts))


def dumps(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)


def b32(rng: random.Random, n: int = 8) -> str:
    return "".join(rng.choice(BASE32) for _ in range(n))


def sparse(path: Path, size: int) -> None:
    with open(path, "wb") as f:
        f.truncate(size)


class Ctx:
    def __init__(self, data_dir: Path, srv: Any, assets: Path) -> None:
        self.data = data_dir
        self.srv = srv
        self.assets = assets
        self.rng = random.Random(RNG_SEED)
        self.lib: dict[str, dict[str, Any]] = {}  # plan key -> library meta
        self.projects: dict[str, dict[str, Any]] = {}
        self.outputs: dict[str, dict[str, Any]] = {}  # plan key -> {dir, ts, meta}
        self.presets = data_dir / "Documents" / "HoloStudio3D" / "Presets"


@contextlib.contextmanager
def bound(srv: Any, data: Path) -> Iterator[None]:
    """Point the server module's data-folder globals at `data` (tests and the CLI use another folder than the one the
    module was imported with), and put them back."""
    mix = data / "mixtape" / "staging"
    names = {
        "DATA_DIR": data, "CALIB_DIR": data / "calibration", "UPLOADS_DIR": data / "uploads", "OUTPUTS_DIR": data / "outputs",
        "LIBRARY_DIR": data / "library", "MIXTAPE_DIR": data / "mixtape", "MIXTAPE_STAGING_DIR": mix,
        "MIXTAPE_FILES_DIR": mix / "files", "MIXTAPE_MANIFEST_FILE": mix / "manifest.json",
        "PRESETS_DIR": data / "Documents" / "HoloStudio3D" / "Presets", "BACKUPS_DIR": data / "backups",
        "PRESET_META_FILE": data / "preset_meta.json", "BATCH_FILE": data / "batch.json", "BATCHES_FILE": data / "batches.json",
        "SETTINGS_FILE": data / "settings.json", "TRAY_CAPS_FILE": data / "tray_caps.json",
    }
    old = {n: getattr(srv, n) for n in names if hasattr(srv, n)}
    try:
        for n, v in names.items():
            if n in old:
                setattr(srv, n, v)
        yield
    finally:
        for n, v in old.items():
            setattr(srv, n, v)


# ------------------------------------------------------------------------------------------------ assets

def _make_assets_module() -> Any:
    here = Path(__file__).resolve().parents[2] / "scripts" / "mock_assets"
    if not (here / "make_assets.py").is_file():
        raise SeedError("scripts/mock_assets/make_assets.py is not here: pass an assets folder (assets_dir)", 500)
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    return importlib.import_module("make_assets")


def generate_assets(rels: set[str], out: Path) -> Path:
    """Build only the catalogue assets whose files are named in `rels` (relative paths or top folders)."""
    ma = _make_assets_module()
    cat = json.loads((Path(ma.__file__).parent / "catalogue.json").read_text(encoding="utf-8"))
    tops = {r.split("/")[0] for r in rels}
    ids = {e["id"] for e in cat if any(Path(f).parts[0] in tops for f in (e.get("files") or [e.get("file", "")]))}
    if "jingle-mp3" in ids:  # the mp3 is encoded from the wav
        ids.add("jingle-wav")
    if "photo-orb-depth" in ids:  # the orb's builder makes the depth map
        ids.add("photo-orb")
    ma.generate(out, only=ids, log=lambda *a, **k: None)
    return out


# ------------------------------------------------------------------------------------------------ library

def _variant_file(src: Path, variant: int, tmp: Path) -> Path:
    """A copy of an asset that differs in bytes (the import dedupes by hash) but not in content."""
    dst = tmp / f"{src.stem}-v{variant}{src.suffix}"
    if src.suffix == ".obj":
        dst.write_bytes(f"# variant {variant}\n".encode() + src.read_bytes())
    elif src.suffix == ".png":
        from PIL import Image, PngImagePlugin

        info = PngImagePlugin.PngInfo()
        info.add_text("variant", str(variant))
        with Image.open(src) as im:
            im.save(dst, "PNG", pnginfo=info)
    else:
        dst.write_bytes(src.read_bytes() + b"\0" * variant)
    return dst


def _renumber(ctx: Ctx, old_id: str, ts: float) -> dict[str, Any]:
    """Give a library item a fixed id and fixed times (the import code uses the clock and uuid)."""
    lib = ctx.data / "library"
    new_id = f"{ts_name(ts)}-{ctx.rng.getrandbits(24):06x}"
    (lib / old_id).rename(lib / new_id)
    f = lib / new_id / "meta.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    meta.update(id=new_id, created_at=float(ts), updated_at=float(ts))
    f.write_text(dumps(meta), encoding="utf-8")
    return meta


def _upload(path: Path) -> tuple[str, bytes, str]:
    return (path.name, path.read_bytes(), "application/octet-stream")


def build_library(ctx: Ctx, items: list[dict[str, Any]], client: Any) -> None:
    srv = ctx.srv
    tmp = Path(tempfile.mkdtemp(prefix="seed-lib-"))
    try:
        for n, it in enumerate(items):
            ts = NOW - it.get("days", 30 - n) * DAY - 3600 * (n % 7)
            how, rel = it["how"], it["rel"]
            src = ctx.assets / rel
            tags = ",".join(it.get("tags", []))
            if how == "file":
                path = _variant_file(src, it["variant"], tmp) if it.get("variant") else src
                meta = srv._ingest_library_file(path, orig_name=src.name if not it.get("variant") else path.name,
                                                name=it["name"], tags=it.get("tags", []), notes=it.get("notes", ""))
            else:
                data = {"name": it["name"], "tags": tags, "notes": it.get("notes", "")}
                frames = sorted(src.glob("*.png"))[: it.get("count", 99)] if src.is_dir() else []
                if how == "stereo":
                    r = client.post("/api/library/create-compound", data={**data, "kind": "stereo", "stereo_layout": "sbs"},
                                    files=[("sbs_file", _upload(src))])
                elif how in ("tilt_set", "frames", "video"):
                    r = client.post("/api/library/create-compound", data={**data, "kind": how, "fps": "8"},
                                    files=[("files", _upload(p)) for p in frames])
                else:
                    raise SeedError(f"unknown library item kind {how!r}", 500)
                if r.status_code != 200:
                    raise SeedError(f"library item {it['name']!r} failed: {r.text[:200]}", 500)
                meta = r.json()["item"]
            if it.get("depth"):
                r = client.post(f"/api/library/{meta['id']}/depth", files={"depth_file": _upload(ctx.assets / it["depth"])})
                if r.status_code != 200:
                    raise SeedError(f"depth map for {it['name']!r} failed: {r.text[:200]}", 500)
            meta = _renumber(ctx, meta["id"], ts)
            ctx.lib[it["key"]] = meta
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------------------------------------ presets

def build_presets(ctx: Ctx, presets: list[dict[str, Any]]) -> None:
    bdr = _mod("bdr_calibration")
    pdir = ctx.presets
    pdir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {}
    for p in presets:
        pid = p["id"]
        if p["kind"] == "dvd":
            doc = {"id": pid, "name": p["name"], "totalSectors": 2298496, "innerRadiusMm": 23.9915 + p.get("shift", 0.0),
                   "outerRadiusMm": 57.9649, "pitchLinear": -3.9257e-05, "pitchQuadratic": 6.9648e-05,
                   "pitchCubic": -4.6709e-05}
            (pdir / f"{pid}.json").write_text(dumps(doc) + "\n", encoding="utf-8")
        elif p["kind"] == "bdr":
            doc = {"name": p["name"], "mediaType": "bdr", "innerRadiusMm": 24.0021, "outerRadiusMm": 57.9873,
                   "totalSectors": 12219392, "trackPitchUm": 0.32, "channelBitLengthNm": 74.5, "shearTrimDeg": 0.0,
                   "note": "mock seed", "media_id": p.get("mid", ""),
                   "measured": {"date": "20261201", "run": "geo-seed", "chi2PerDof": 1.1, "residualRmsDeg": 0.4,
                                "spanMm": [24.0, 58.0], "rungs": 12, "readSpeedKBps": 4495, "method": "angle"}}
            bdr.save_preset(doc, pdir, pid)
        elif p["kind"] == "broken":
            (pdir / f"{pid}.json").write_text('{"id": "' + pid + '", "totalSectors": 22984', encoding="utf-8")  # cut off
        if p.get("scope"):
            meta[pid] = {"scope": p["scope"], "batch_ids": p.get("batch_ids", [])}
    if meta:
        (ctx.data / "preset_meta.json").write_text(dumps(meta), encoding="utf-8")


# ------------------------------------------------------------------------------------------------ outputs and projects

def _preview(dst: Path, thumb: Optional[Path], tint: int) -> None:
    from PIL import Image, ImageDraw

    size = 320
    im = Image.new("RGB", (size, size), (14, 14, 18))
    if thumb is not None and thumb.is_file():
        with Image.open(thumb) as t:
            t = t.convert("RGB").resize((size - 80, size - 80))
            im.paste(t, (40, 40))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((4, 4, size - 4, size - 4), fill=255)
    ImageDraw.Draw(mask).ellipse((size // 2 - 20, size // 2 - 20, size // 2 + 20, size // 2 + 20), fill=0)
    disc = Image.new("RGB", (size, size), (28 + tint % 40, 30, 44))
    disc.paste(im, (0, 0), Image.eval(mask, lambda v: 255 if v else 0))
    out = Image.new("RGB", (size, size), (0, 0, 0))
    out.paste(disc, (0, 0), mask)
    out.save(dst, "PNG")


def _params(spec: dict[str, Any]) -> dict[str, Any]:
    return {"mode": spec["mode"], "preset": spec["preset"], "views": 24, "turn": 360, "yaw": 0, "pitch": 0, "zoom": 1.0,
            "strength": 1.0, "focus": 0.5, "width": spec.get("width", 26.0), "large": False,
            "full_disc": bool(spec.get("full_disc")), "move_x": 0.0, "move_y": 0.0, "copies": spec.get("copies", 1),
            "detail": 2, "no_test": False, "shader_mode": "standard", "sample_model": "", "sample_depth": "",
            "sample_frames": "", "sample_sbs": "", "sample_two": ""}


def build_outputs(ctx: Ctx, outs: list[dict[str, Any]]) -> None:
    srv = ctx.srv
    projects = _mod("projects")
    dvd_geo = _mod("dvd_geometry")
    disc_id = _mod("disc_id")
    bluray = _mod("bluray")
    odir = ctx.data / "outputs"
    odir.mkdir(parents=True, exist_ok=True)
    for spec in outs:
        ts = NOW - spec["days"] * DAY - ctx.rng.randrange(0, 20000)
        slug = projects._slug(spec["name"], "output")
        d = odir / f"{ts_name(ts)}_{slug}"
        d.mkdir()
        bdr = spec.get("media") == "bdr"
        lib = ctx.lib.get(spec.get("lib", ""))
        meta: dict[str, Any] = {"kind": spec.get("kind", "hologram"), "mode": spec["mode"], "name": slug,
                                "preset": spec["preset"], "media_type": "bdr" if bdr else "dvd", "parallax_axis": "x"}
        if lib:
            meta.update(library_item_id=lib["id"], library_item_name=lib["name"])
        meta["picture"] = {"reach_mm": [0.0, 31.0 if spec.get("full_disc") else 13.0], "copies": spec.get("copies", 1)}
        if spec.get("project"):
            meta["project_id"] = ctx.projects[spec["project"]]["id"]
        iso = d / f"{slug}.iso"
        state = spec.get("iso", "present")
        did = None
        if state in ("present", "building"):
            if bdr:
                size = bluray.SECTORS_PER_LAYER * 2048
            else:
                try:
                    size = dvd_geo.output_sectors(dvd_geo.dvd_geometry(spec["preset"], ctx.presets)) * 2048
                except ValueError:
                    size = 2298496 * 2048
            sparse(iso, size)
            if not bdr:
                did = spec.get("disc_id") or b32(ctx.rng)
                if state == "present":
                    disc_id.stamp_iso(iso, did, slug[:16])
                    meta["disc_id"] = did
            if state == "building":
                (d / srv.BUILDING).write_text("", encoding="utf-8")
        elif state == "deleted":
            meta["iso_deleted_at"] = float(ts + 9 * DAY)
        elif state == "part":
            sparse(d / f"{slug}.iso.part", 300 * 1024 * 1024)
        (d / "meta.json").write_text(dumps(meta), encoding="utf-8")
        proj = {"schema_version": projects.PROJECTS_SCHEMA_VERSION, "name": slug, "kind": meta["kind"], "mode": spec["mode"],
                "preset": spec["preset"], "library_item_id": meta.get("library_item_id"),
                "library_item_name": meta.get("library_item_name"), "shader_id": "standard", "params": _params(spec),
                "last_output_id": d.name, "created_at": float(ts), "updated_at": float(ts)}
        (d / "project.json").write_text(dumps(proj), encoding="utf-8")
        if spec.get("preview", True):
            _preview(d / f"{slug}_preview.png", ctx.data / "library" / lib["id"] / "thumb.png" if lib else None, ctx.rng.randrange(40))
        os.utime(d, (ts, ts))
        if spec.get("project"):  # the project remembers its newest output
            pf = ctx.data / "projects" / ctx.projects[spec["project"]]["id"] / "project.json"
            pdoc = json.loads(pf.read_text(encoding="utf-8"))
            pdoc["last_output_id"] = d.name
            pf.write_text(dumps(pdoc), encoding="utf-8")
        ctx.outputs[spec["key"]] = {"dir": d.name, "ts": ts, "disc_id": did, "slug": slug, "lib": lib, "spec": spec,
                                    "iso": f"{slug}.iso"}


def build_projects(ctx: Ctx, projs: list[dict[str, Any]]) -> None:
    projects = _mod("projects")
    for n, p in enumerate(projs):
        lib = ctx.lib.get(p.get("lib", ""))
        ts = NOW - p.get("days", 20 - n) * DAY
        pid = f"{projects._slug(p['name'])}_{ctx.rng.getrandbits(32):08x}"
        payload: dict[str, Any] = {"id": pid, "name": p["name"], "kind": p.get("kind", "hologram"), "mode": p.get("mode", "model"),
                                   "preset": p["preset"], "library_item_id": lib["id"] if lib else p.get("lib_id"),
                                   "library_item_name": lib["name"] if lib else p.get("lib_name"),
                                   "params": _params({"mode": p.get("mode", "model"), "preset": p["preset"], **p.get("params", {})}),
                                   "notes": p.get("notes", ""), "auto": bool(p.get("auto"))}
        rec = projects.save_project(ctx.data, ctx.data / "library", payload)
        f = ctx.data / "projects" / rec["id"] / "project.json"
        doc = json.loads(f.read_text(encoding="utf-8"))
        doc.update(created_at=float(ts), updated_at=float(ts))
        f.write_text(dumps(doc), encoding="utf-8")
        os.utime(f.parent, (ts, ts))
        ctx.projects[p["key"]] = {"id": rec["id"], "name": p["name"]}


# ------------------------------------------------------------------------------------------------ batches

def build_batches(ctx: Ctx, batches: list[dict[str, Any]], active: str) -> None:
    """Each batch spec: id, name, media, mid, total, calibrated, preset, in_drive, notes, burns: [{out, outcome, label,
    after (days after the output) | ago (days)}], fill: {outcome: count} of burns that left no output."""
    srv = ctx.srv
    labels = ["Test in the player", "Gift for Anna", "Desk piece", "Second try, better angle", "Seen in the sun", "Shelf copy",
              "Friend's birthday", "For the window", "Rainbow looks even", "Too dark at the rim", "Keep", "Demo for the club"]
    out: list[dict[str, Any]] = []
    for b in batches:
        rows: list[tuple[float, dict[str, Any]]] = []
        for burn in b.get("burns", []):
            o = ctx.outputs.get(burn["out"]) if burn.get("out") else None
            ts = (o["ts"] + burn.get("after", 0.1) * DAY + 3600 * ctx.rng.randrange(1, 5)) if o and "after" in burn \
                else NOW - burn.get("ago", 5) * DAY - ctx.rng.randrange(0, 40000)
            e: dict[str, Any] = {"id": f"{ctx.rng.getrandbits(32):08x}", "ts": int(ts), "outcome": burn["outcome"],
                                 "label": burn.get("label") or ("Calibration disc" if burn["outcome"] == "calibration" else labels[ctx.rng.randrange(len(labels))])}
            if o:
                e.update(output_id=o["dir"], iso_name=o["iso"])
                if o["lib"]:
                    e.update(library_item_id=o["lib"]["id"], library_item_name=o["lib"]["name"])
                if o["spec"].get("project"):
                    e["project_id"] = ctx.projects[o["spec"]["project"]]["id"]
                if o["disc_id"]:
                    e["disc_id"] = o["disc_id"]
                    e["disc_serial"] = b32(ctx.rng)
            elif burn.get("dangling_output"):
                e.update(output_id=burn["dangling_output"], iso_name="gone.iso")
            if b.get("mid"):
                e["media_id"] = b["mid"]
            rows.append((ts, e))
        for outcome, count in (b.get("fill") or {}).items():
            span = b.get("span", 40)
            for i in range(count):
                ts = NOW - (span * (i + 1) / (count + 1)) * DAY - ctx.rng.randrange(0, 40000)
                e = {"id": f"{ctx.rng.getrandbits(32):08x}", "ts": int(ts), "outcome": outcome,
                     "label": "Calibration disc" if outcome == "calibration" else
                     ("Dust in the drive, void" if outcome == "void" else "Bad hologram: too dim" if outcome == "bad" else
                      labels[ctx.rng.randrange(len(labels))])}
                if b.get("mid"):
                    e["media_id"] = b["mid"]
                rows.append((ts, e))
        rows.sort(key=lambda r: r[0])
        hist = [e for _, e in rows]
        good = sum(1 for e in hist if e["outcome"] == "good")
        out.append({"id": b["id"], "name": b["name"], "total": b["total"], "burned_good": good, "void_discs": len(hist) - good,
                    "in_drive": b.get("in_drive", False), "notes": b.get("notes", ""), "calibrated": bool(b.get("calibrated")),
                    "calibrated_preset": b.get("preset", ""), "media_id": b.get("mid", ""), "media": b.get("media", "dvd"),
                    "capacity_sectors": b.get("capacity_sectors"), "history": hist})
    store = {"active_id": active, "batches": [srv._normalize_batch(b) for b in out]}
    (ctx.data / "batches.json").write_text(json.dumps({"active_id": active, "batches": store["batches"]}, indent=2), encoding="utf-8")
    act = next((b for b in store["batches"] if b["id"] == active), store["batches"][0])
    (ctx.data / "batch.json").write_text(json.dumps(act, indent=2), encoding="utf-8")


# ------------------------------------------------------------------------------------------------ Mixtape, tray, keys, PIN

def build_mixtape(ctx: Ctx, cfg: dict[str, Any]) -> None:
    srv = ctx.srv
    mixtape = _mod("mixtape")
    files_dir = ctx.data / "mixtape" / "staging" / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    entries = []
    for n, f in enumerate(cfg.get("files", [])):
        fid = f"mx{ctx.rng.getrandbits(40):010x}"
        name = f["name"]
        stored = f"{fid}_{name}"
        if f.get("rel"):
            shutil.copyfile(ctx.assets / f["rel"], files_dir / stored)
        else:
            sparse(files_dir / stored, int(f["size"]))
        entries.append({"id": fid, "name": name, "folder": mixtape.normalize_folder(None, name), "size_bytes": (files_dir / stored).stat().st_size,
                        "source_type": "staged", "stored_name": stored, "added_at": float(NOW - (12 - n) * DAY)})
    doc = {"enabled": bool(cfg.get("enabled", True)), "volume_label": cfg.get("volume_label", "HOLOBURN_MIXTAPE"), "zone": cfg.get("zone", "outer"),
           "include_guide": True, "include_playlist": True, "files": entries, "updated_at": float(NOW - DAY)}
    (ctx.data / "mixtape" / "staging" / "manifest.json").write_text(dumps(doc), encoding="utf-8")
    fill = cfg.get("fill")  # "full" / fraction: one padding file sized to what the layout still has room for
    if fill:
        free = srv._mixtape_free_bytes(cfg.get("preset", "dvd-5-120mm"))
        size = free if fill == "full" else int(free * float(fill))
        fid = f"mx{ctx.rng.getrandbits(40):010x}"
        stored = f"{fid}_{cfg.get('pad_name', 'album.flac')}"
        sparse(files_dir / stored, max(0, size - 1_000_000 if fill == "full" else size))
        doc["files"].append({"id": fid, "name": cfg.get("pad_name", "album.flac"), "folder": mixtape.normalize_folder(None, cfg.get("pad_name", "album.flac")),
                             "size_bytes": (files_dir / stored).stat().st_size, "source_type": "staged", "stored_name": stored,
                             "added_at": float(NOW - 2 * DAY)})
        (ctx.data / "mixtape" / "staging" / "manifest.json").write_text(dumps(doc), encoding="utf-8")


def build_tray(ctx: Ctx, cfg: dict[str, Any]) -> None:
    tc = _mod("tray_caps")
    store = tc.TrayCapsStore(ctx.data / "tray_caps.json")
    for action, state, err in cfg.get("record", []):
        store.record(MOCK_DEVICE, action, state, err)
    if cfg.get("manual"):
        store.set_manual(MOCK_DEVICE, True)
    f = ctx.data / "tray_caps.json"  # the store stamps the clock: use the seed's own, so two seeds are byte-equal
    data = json.loads(f.read_text(encoding="utf-8"))
    for drive in (data.get("drives") or {}).values():
        for rec in drive.values():
            if isinstance(rec, dict) and rec.get("ts") is not None:
                rec["ts"] = NOW - DAY
    f.write_text(dumps(data), encoding="utf-8")


def build_keys(ctx: Ctx, keys: list[dict[str, Any]], activity: int) -> None:
    ass = _mod("assistants")
    recs = []
    for k in keys:
        secret = ass.KEY_PREFIX + hashlib.sha256(f"seed-key-{k['name']}".encode()).hexdigest()[:40]
        recs.append({"id": "key_" + f"{ctx.rng.getrandbits(48):012x}", "name": k["name"], "where": k["where"], "type": k["type"],
                     "scope": k.get("scope", "full"), "hash": ass.hash_key(secret), "prefix": secret[: len(ass.KEY_PREFIX) + ass.DISPLAY_CHARS],
                     "created_at": NOW - k["days"] * DAY, "last_used_at": NOW - 3600 * k.get("used_h_ago", 5), "revoked": False,
                     "revoked_at": None})
    version = ass.KEYSTORE_VERSION_SCOPE if any(r["scope"] == "read" for r in recs) else ass.KEYSTORE_VERSION
    (ctx.data / "assistants.json").write_text(dumps({"version": version, "keys": recs}), encoding="utf-8")
    tools = [("list_library", "ok", {}), ("generate_hologram", "ok", {"preset": "dvd-5-120mm"}), ("job_status", "ok", {}),
             ("view", "ok", {"target": "output_preview"}), ("burn_iso", "error", {"dry_run": True}), ("lookup", "ok", {}),
             ("drive_info", "ok", {}), ("generate_tilt", "ok", {}), ("delete", "error", {})]
    lines = []
    for i in range(activity):
        k = recs[i % len(recs)]
        tool, result, args = tools[ctx.rng.randrange(len(tools))]
        e = {"ts": round(NOW - (activity - i) * 4100 - ctx.rng.random(), 6), "source": keys[i % len(keys)]["type"], "key_id": k["id"],
             "key_name": k["name"], "tool": tool, "args": args, "result": result, "job_id": None, "destructive": tool == "delete"}
        if result == "error":
            e["error"] = "Needs the owner's approval in HoloBurn" if tool == "burn_iso" else "Cancelled by the owner"
        e["duration_ms"] = 20 + ctx.rng.randrange(900)
        lines.append(json.dumps(e, ensure_ascii=False))
    (ctx.data / "activity.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_pin(ctx: Ctx, pin: str) -> None:
    sa = _mod("site_auth")
    salt = hashlib.sha256(b"seed-pin-salt").digest()[:16]
    rec = {"algo": "scrypt", **sa.SCRYPT, "salt": salt.hex(), "hash": sa._scrypt(pin, salt, **sa.SCRYPT).hex()}
    doc = {"version": sa.AUTH_VERSION, "device_key": hashlib.sha256(b"seed-device-key").hexdigest(), "site": None, "pin": rec,
           "pin_all_burns": True, "sessions": {}}
    p = ctx.data / "site_auth.json"
    p.write_text(dumps(doc), encoding="utf-8")
    p.chmod(0o600)


# ------------------------------------------------------------------------------------------------ the seed

def wipe(data: Path) -> None:
    for rel in WIPE:
        p = data / rel
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        elif p.exists() or p.is_symlink():
            p.unlink()


def seed(scenario: Any, data_dir: Any, assets_dir: Optional[Path] = None) -> dict[str, Any]:
    """Replace the content of `data_dir` with a seed. `scenario` is a builder name, or a scenario dict whose "seed" is
    one. Returns {"name", "counts"}. Raises SeedError."""
    from . import plans

    name = scenario.get("seed") if isinstance(scenario, dict) else scenario
    if isinstance(name, dict):
        name = name.get("builder")
    if name not in plans.BUILDERS:
        raise SeedError(f"No seed named {name!r}. Known: {', '.join(plans.BUILDERS)}", 404)
    data = Path(data_dir).resolve()
    check_safe(data)
    srv = _server()
    plan = plans.BUILDERS[name]()
    wipe(data)
    data.mkdir(parents=True, exist_ok=True)
    (data / ".holoburn-mock").write_text(MARKER_TEXT, encoding="utf-8")
    for d in ("library", "outputs", "projects", "calibration", "uploads", "backups"):
        (data / d).mkdir(exist_ok=True)
    own = assets_dir is None
    assets = Path(assets_dir) if assets_dir else Path(tempfile.mkdtemp(prefix="seed-assets-"))
    try:
        if own:
            generate_assets(plans.needed_assets(plan), assets)
        ctx = Ctx(data, srv, assets)
        with bound(srv, data):
            from fastapi.testclient import TestClient

            if plan.get("library"):
                build_library(ctx, plan["library"], TestClient(srv.app))
            build_presets(ctx, plan.get("presets", []))
            build_projects(ctx, plan.get("projects", []))
            build_outputs(ctx, plan.get("outputs", []))
            build_batches(ctx, plan["batches"], plan["active"])
            if plan.get("settings"):
                (data / "settings.json").write_text(dumps(plan["settings"]), encoding="utf-8")
            if plan.get("mixtape"):
                build_mixtape(ctx, plan["mixtape"])
            if plan.get("tray"):
                build_tray(ctx, plan["tray"])
            if plan.get("keys"):
                build_keys(ctx, plan["keys"], plan.get("activity", 0))
            if plan.get("pin"):
                build_pin(ctx, plan["pin"])
    finally:
        if own:
            shutil.rmtree(assets, ignore_errors=True)
    (data / "mock").mkdir(exist_ok=True)
    (data / "mock" / "seeded.json").write_text(dumps({"name": name, "ts": NOW, "seed_version": SEED_VERSION}), encoding="utf-8")
    return {"name": name, "counts": {"library": len(ctx.lib), "outputs": len(ctx.outputs), "projects": len(ctx.projects)}}


def apply_for_scenario(data_dir: Optional[Path], scn: dict[str, Any], source: str) -> Optional[str]:
    """Called by scenario.apply when a scenario names a seed. Start-up: only when the folder is not that seed yet, and
    later (the server module is not complete while the mock API installs). Returns a note for the event log."""
    name = scn.get("seed")
    if not name:
        return None
    if data_dir is None:
        return f"scenario names the data seed {name!r}, but this mock drive keeps its state in memory only: no seed"
    if source == "startup":
        if seeded_name(data_dir) == name:
            return f"data folder already seeded as {name!r}: kept"
        check_safe(data_dir)
        PENDING.append((data_dir, str(name)))
        return f"data seed {name!r} will run when the server has started"
    if jobs_busy():
        raise SeedError("A job is queued or running: seeding would pull its data away. Wait or cancel it.", 409)
    res = seed(scn, data_dir)
    return f"data folder seeded: {res['name']} ({res['counts']['library']} assets, {res['counts']['outputs']} outputs)"


def run_pending() -> None:
    """Run the seeds asked for at start-up (the server's lifespan calls this once it is up)."""
    while PENDING:
        data, name = PENDING.pop(0)
        res = seed(name, data)
        print(f"[mock] data folder seeded: {res['name']} {res['counts']}", flush=True)


def main(argv: Optional[list[str]] = None) -> int:
    from . import plans

    ap = argparse.ArgumentParser(description="Seed a mock data folder with a scenario (replaces its content).")
    ap.add_argument("scenario", choices=sorted(plans.BUILDERS))
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--assets-dir", type=Path, help="a folder made by scripts/mock_assets/make_assets.py (default: made on the fly)")
    args = ap.parse_args(argv)
    data = args.data_dir.resolve()
    os.environ["HOLOBURN_MOCK"] = "1"
    try:
        os.environ["HOLOBURN_DATA_DIR"] = str(data)
        check_safe(data)  # before the server module is imported: it creates outputs/ and library/ on import
        data.mkdir(parents=True, exist_ok=True)
        print(json.dumps(seed(args.scenario, data, args.assets_dir)))
    except SeedError as e:
        print(f"seed: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
