"""A Mixtape that plays in a Blu-ray player: one film as a movie disc (BDMV), the picture on the rest of the disc.

Joins the parts for the server: `bluray_video` looks at the film and converts it, `bluray_disc` says where it lies and
writes it into the picture image (docs/specs/native-playback.md part A). No FastAPI imports, nothing here burns.
With a DVD preset the film becomes an AVCHD disc instead (disc_kind), which some Blu-ray players play too.

`check_film` says before anything is built whether the staged files make such a disc and where the picture may go.
`movie_layout` gives the same answer in the fields every other Mixtape has. `run` does the work inside a job.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

try:
    from bluray import SECTORS_PER_LAYER
    from bluray_disc import DISCS, MovieDiscError, _REFUSALS, image_contents, plan_movie_disc, splice_movie_into_iso
    from bluray_video import MediaError, make_bdmv, plan_video, probe, tools_available
    from disc_id import new_id as new_disc_id, read_id_from
    from dvd_geometry import full_image_sectors
    from media_kinds import preset_media
    from mixtape import (
        MixtapeCancelled, NotEnoughSpace, SECTOR_SIZE, SWAP_MARGIN_BYTES, categorize_filename, compute_mixtape_layout, copy_file_cancellable,
        ensure_room_for_copy,
    )
except ImportError:
    from app.bluray import SECTORS_PER_LAYER
    from app.bluray_disc import DISCS, MovieDiscError, _REFUSALS, image_contents, plan_movie_disc, splice_movie_into_iso
    from app.bluray_video import MediaError, make_bdmv, plan_video, probe, tools_available
    from app.disc_id import new_id as new_disc_id, read_id_from
    from app.dvd_geometry import full_image_sectors
    from app.media_kinds import preset_media
    from app.mixtape import (
        MixtapeCancelled, NotEnoughSpace, SECTOR_SIZE, SWAP_MARGIN_BYTES, categorize_filename, compute_mixtape_layout, copy_file_cancellable,
        ensure_room_for_copy,
    )

DISC_SECTORS = SECTORS_PER_LAYER  # of a full 25 GB disc; read at call time, so tests can use a tiny one
KIND = DISCS["bdmv"].manifest  # "kind" in mixtape.json, and the marker in the summary in meta.json
FILM_SUFFIXES = {".m2ts", ".mts", ".ts", ".vob", ".ogv", ".3gp", ".m2v"}  # besides the Video folder's own
WORK_FACTOR = 2.1  # make_bdmv's work files, in film sizes
RESULT_FACTOR = 1.06  # the finished movie folder, in estimated film sizes
FAILED_PROBE_S = 60.0  # a film that could not be read is tried again after this
PROBES_KEPT = 32

NOTE = "The disc may not play in every player. For players, use a BD-R: many do not play a BD-RE."
NOTES = {"bdmv": NOTE, "avchd": "The disc plays only in Blu-ray players that also play AVCHD discs, and in no DVD player."}
NAMES = {"bdmv": "a Blu-ray movie", "avchd": "an AVCHD movie"}
LABELS = {"bdmv": "Blu-ray", "avchd": "AVCHD"}
PRESET_PROBLEM = "A disc that plays in a Blu-ray player needs a 25 GB Blu-ray preset or a single layer DVD preset."
TOOLS_PROBLEM = ("A disc that plays in a Blu-ray player needs ffmpeg and tsMuxeR, which this server does not have. "
                 "Install both on the server that runs HoloBurn.")
TREE_REFUSED = "A disc that plays in a Blu-ray player can't hold a folder as it is. Remove the folder, or turn Blu-ray player off."
NO_FILM = "Add the film that should play in the Blu-ray player."
ZONE_PROBLEM = "A film for a Blu-ray player goes in one ring: choose the outer or the inner ring."

Emit = Callable[[str], None]


def disc_kind(preset: str, presets_dir: Optional[Path] = None) -> str:
    """The kind of movie disc a preset gives (bluray_disc.DISCS): "avchd" for a DVD, else "bdmv"."""
    return "avchd" if preset_media(preset, presets_dir) == "dvd" else "bdmv"


def _target(preset: str, presets_dir: Optional[Path]) -> dict[str, Any]:
    """The disc, as plan_movie_disc and splice_movie_into_iso take it."""
    kind = disc_kind(preset, presets_dir)
    return {"preset": preset, "presets_dir": presets_dir, "kind": kind,
            "disc_sectors": DISC_SECTORS if kind == "bdmv" else full_image_sectors(preset, presets_dir)}


# ───────────────────────── the film ─────────────────────────


class _Probe:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.info: Optional[dict[str, Any]] = None
        self.plans: dict[str, dict[str, Any]] = {}  # by kind of disc
        self.error: Optional[str] = None
        self.at = 0.0


_probes: "OrderedDict[tuple[str, int, int], _Probe]" = OrderedDict()
_probes_lock = threading.Lock()


def film_plan(path: Path, kind: str = "bdmv") -> dict[str, Any]:
    """plan_video() of a film, or MediaError. Looking at an H.264 film reads the whole file, so the answer is kept until
    the file changes, and requests at the same time wait for one look."""
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    with _probes_lock:
        entry = _probes.setdefault(key, _Probe())
        _probes.move_to_end(key)
        while len(_probes) > PROBES_KEPT:
            _probes.popitem(last=False)
    with entry.lock:
        if entry.info is None and (entry.error is None or time.monotonic() - entry.at > FAILED_PROBE_S):
            entry.error = None
            try:
                entry.info = probe(path)
            except MediaError as exc:
                entry.error, entry.at = str(exc), time.monotonic()
        if entry.info is None:
            raise MediaError(entry.error or "This file cannot be read as a video.")
        if kind not in entry.plans:
            entry.plans[kind] = plan_video(entry.info, kind)
        return entry.plans[kind]


def is_film(name: str) -> bool:
    return categorize_filename(name) == "Video" or Path(name).suffix.lower() in FILM_SUFFIXES


def _names(names: Sequence[str]) -> str:
    shown = ", ".join(f"'{n}'" for n in names[:3])
    return shown + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def the_film(files: Sequence[tuple[str, Path]]) -> tuple[str, Path]:
    """The one film among (name, path), or MovieDiscError with what is wrong with the files."""
    films = [f for f in files if is_film(f[0])]
    others = [n for n, _ in files if not is_film(n)]
    if not films:
        raise MovieDiscError(NO_FILM + (f" {_names(others)} can't play there: remove {'it' if len(others) == 1 else 'them'}." if others else ""))
    if len(films) > 1:
        raise MovieDiscError(f"A disc for a Blu-ray player holds one film, and there are {len(films)}: {_names([n for n, _ in films])}. Keep one of them.")
    if others:
        raise MovieDiscError(f"A disc for a Blu-ray player holds only the film. Remove {_names(others)}, or turn Blu-ray player off.")
    return films[0]


def check_film(
    files: Sequence[tuple[str, Path]], preset: str, zone: str, presets_dir: Optional[Path] = None, total_sectors: Optional[int] = None,
) -> dict[str, Any]:
    """What the staged files (name, path) become on the disc: a Blu-ray movie, or with a DVD preset an AVCHD one. `error`
    says why it can't be made (None when it can).

    The size is an estimate until the film is converted. `movie` is the film's ring and `picture` what is left for the
    picture, as in plan_movie_disc; both are empty while there is an error. `total_sectors` is that of the picture image
    the film goes into (without it, a full disc)."""
    target = _target(preset, presets_dir)
    kind, total = target["kind"], total_sectors or target["disc_sectors"] or 0
    ring = zone if zone in ("outer", "inner") else "outer"

    def plan(size: int) -> dict[str, Any]:
        return plan_movie_disc(size, total, ring, **target)

    empty = plan(1)
    out: dict[str, Any] = {
        "name": None, "duration_s": None, "estimated_bytes": 0, "room_bytes": empty["room_bytes"], "zone": ring, "converts": False,
        "video": None, "audio": [], "reasons": [], "notes": [], "movie": None, "picture": [], "file_system_sectors": 0,
        "total_sectors": total, "error": None,
    }
    try:
        out["name"], path = the_film(files)
        found = film_plan(path, kind)
        video = found["video"]
        out.update(
            duration_s=round(found["duration_s"], 1), estimated_bytes=found["estimated_bytes"], reasons=found["reasons"], notes=found["notes"],
            video={k: video.get(k) for k in ("action", "width", "height", "rate", "kbps")},
            audio=[{k: a.get(k) for k in ("action", "codec", "channels", "kbps", "lang")} for a in found["audio"]],
            converts=video["action"] != "copy" or any(a["action"] != "copy" for a in found["audio"]),
        )
        if zone not in ("outer", "inner"):
            raise MovieDiscError(ZONE_PROBLEM)
        placed = plan(found["estimated_bytes"])
        if not placed["fits"]:
            hint = " Use a shorter film or a smaller file." if empty["fits"] else ""
            if hint and kind == "avchd":  # a DVD is small: say how much of the film it holds
                hint = f" About {int(found['duration_s'] * empty['room_bytes'] / found['estimated_bytes'] / 60)} minutes of this film fit.{hint}"
            raise MovieDiscError(placed["reason"] + hint)
        out.update(movie=placed["movie"], picture=placed["picture"], file_system_sectors=placed["file_system_sectors"])
    except MediaError as exc:
        out["error"] = f"'{out['name']}' can't go on {NAMES[kind]} disc: {exc}"
    except (MovieDiscError, OSError) as exc:
        out["error"] = str(exc)
    return out


def movie_layout(files: list[dict[str, Any]], preset: str, film: dict[str, Any], presets_dir: Optional[Path] = None) -> dict[str, Any]:
    """compute_mixtape_layout with the film (check_film) as a movie disc instead of a file."""
    total = film["total_sectors"]
    layout = compute_mixtape_layout(files, preset=preset, zone=film["zone"], include_guide=False, presets_dir=presets_dir, iso_total_sectors=total)
    r_in, r_out = round(layout["r_inner_mm"], 2), round(layout["r_outer_mm"], 2)
    movie = film["movie"]
    if movie:
        free = film["picture"][0] if film["picture"] else {"r0_mm": movie["r0_mm"], "r1_mm": movie["r0_mm"], "lba_start": 0, "lba_end": 0}
        data, holo = [movie["r0_mm"], movie["r1_mm"]], [free["r0_mm"], free["r1_mm"]]
        sectors, data_lba, holo_lba = movie["lba_end"] + 1 - movie["lba_start"], [movie["lba_start"], movie["lba_end"]], [free["lba_start"], free["lba_end"]]
    else:  # nothing is placed yet
        edge = r_out if film["zone"] == "outer" else r_in
        data, holo, sectors = [edge, edge], [r_in, r_out], 0
        data_lba, holo_lba = [0, 0], [0, total - 1]
    left = max(0, total - sectors - film["file_system_sectors"])
    pct = round(100 * (total - left) / total, 2)
    size = film["estimated_bytes"]
    layout.update(
        bands=[dict(movie)] if movie else [], data_band_mm=data, holo_band_mm=holo, data_width_mm=round(data[1] - data[0], 2),
        holo_width_mm=round(holo[1] - holo[0], 2), data_lba_range=data_lba, holo_lba_range=holo_lba, data_sectors=sectors,
        metadata_sectors=film["file_system_sectors"], effective_data_bytes=size, free_hologram_sectors=left, free_hologram_bytes=left * SECTOR_SIZE,
        data_pct=pct, holo_pct=round(100 - pct, 2), fits=not film["error"], overflow_bytes=max(0, size - film["room_bytes"]),
        limit_error=film["error"], low_holo_warning=holo[1] - holo[0] < 10.0,
    )
    return layout


# ───────────────────────── the disc image ─────────────────────────


def image_problem(iso: Path, *, movie: bool, kind: str = "bdmv") -> Optional[str]:
    """Why nothing more can be added to a disc image: it holds a movie, or writing one stopped halfway. With `movie` (a
    film is to be added) a Mixtape is in the way too."""
    found = image_contents(iso)
    if found == "movie" and not movie:
        return f"This disc image holds {NAMES[kind]}, so it can't get a Mixtape. Build the picture again without the movie."
    return None if found is None or (found == "mixtape" and not movie) else _REFUSALS[found]


def space_problem(film_bytes: int, work: Path, out: Path, *, image: int = 0, copy: int = 0, kind: str = "bdmv") -> Optional[str]:
    """Why the free disk space is not enough to convert and write a film (None when it is). `image` is the picture image
    that is still to be made, `copy` the copy of an image that is made once the film is converted."""
    def folder(p: Path) -> Path:
        while not p.is_dir() and p != p.parent:
            p = p.parent
        return p

    work, out = folder(work), folder(out)
    film, copy = int(film_bytes * WORK_FACTOR), copy + SWAP_MARGIN_BYTES if copy else 0
    if os.stat(work).st_dev == os.stat(out).st_dev:
        needs = [(work, image + max(film, int(film_bytes * RESULT_FACTOR) + copy))]
    else:
        needs = [(work, film), (out, image + copy)]
    for where, need in needs:
        free = shutil.disk_usage(where).free
        if need > free:
            return f"Not enough free disk space to make the {NAMES[kind].split(' ', 1)[1]}: about {need / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free."
    return None


def verify_movie(iso: Path, kind: str = "bdmv") -> dict[str, Any]:
    """The check of a finished movie disc image, in verify_iso_with_xorriso's form. xorriso can't read this file system.
    `kind` is that of disc_kind or movie_kind."""
    disc = DISCS[kind]
    try:
        sectors = iso.stat().st_size // SECTOR_SIZE
        found = image_contents(iso)
        anchors = 0
        with open(iso, "rb") as f:
            places = (256, sectors - 257, *([sectors - 1] if disc.last_anchor else []))
            for lba in places:
                f.seek(lba * SECTOR_SIZE)
                tag = f.read(16)
                anchors += len(tag) == 16 and tag[:2] == b"\x02\x00" and int.from_bytes(tag[12:16], "little") == lba
    except OSError as exc:
        return {"checked": True, "ok": False, "kind": disc.manifest, "reason": str(exc)}
    reason = (None if found == "movie" and anchors == len(places) else _REFUSALS["unfinished"] if found == "unfinished"
              else f"The {'Blu-ray' if kind == 'bdmv' else 'movie'} file system in this disc image is damaged. Build the disc again.")
    return {"checked": True, "ok": reason is None, "kind": disc.manifest, "anchors": anchors, **({"reason": reason} if reason else {})}


def movie_kind(manifest: Any) -> Optional[str]:
    """The kind of movie disc ("bdmv" or "avchd") a mixtape.json, or its summary in meta.json, is of; None if of none."""
    if not isinstance(manifest, dict):
        return None
    return next((k for k, disc in DISCS.items() if manifest.get("kind") == disc.manifest or manifest.get(disc.manifest)), None)


def is_movie(manifest: Any) -> bool:
    """Whether a mixtape.json, or its summary in meta.json, is of a disc with a movie for a Blu-ray player."""
    return movie_kind(manifest) is not None


def _details(manifest: dict[str, Any], spec: dict[str, Any], verified: bool) -> dict[str, Any]:
    """The movie's manifest with the fields that every mixtape.json has."""
    movie, picture = manifest["movie"], manifest["picture"][0] if manifest["picture"] else None
    total = manifest["total_sectors"]
    film = spec.get("film") or {}
    return {
        **manifest,
        "file_count": 1, "data_bytes": movie["bytes"], "data_sectors": movie["lba_end"] + 1 - movie["lba_start"],
        "metadata_sectors": manifest["file_system_sectors"], "bands": [dict(movie)],
        "data_band_mm": [movie["r0_mm"], movie["r1_mm"]], "holo_band_mm": [picture["r0_mm"], picture["r1_mm"]] if picture else [movie["r0_mm"]] * 2,
        "data_lba_range": [movie["lba_start"], movie["lba_end"]], "holo_lba_range": [picture["lba_start"], picture["lba_end"]] if picture else [total - 1] * 2,
        "film": {k: film.get(k) for k in ("name", "duration_s", "converts", "video", "audio", "reasons", "notes")},
        "note": NOTES[movie_kind(manifest) or "bdmv"], "verified": verified,
    }


SUMMARY = ("volume_label", "zone", "file_count", "data_bytes", "data_band_mm", "holo_band_mm", "verified", "bands")


def _output_files(out_dir: Path, details: dict[str, Any]) -> dict[str, Any]:
    """mixtape.json, and the output's meta.json and project.json with a summary of it."""
    docs: dict[str, Any] = {"mixtape.json": details}
    for name in ("meta.json", "project.json"):
        try:
            doc = json.loads((out_dir / name).read_text(encoding="utf-8"))
            docs[name] = {**doc, "mixtape": {**{k: details[k] for k in SUMMARY}, details["kind"]: True}}
            if name == "meta.json":
                docs[name]["disc_id"] = details["disc_id"]
        except (OSError, ValueError, TypeError):
            pass  # missing or unreadable: left as it is
    return docs


def run(
    spec: dict[str, Any], work: Path, emit: Emit, cancel: Optional[Callable[[], bool]] = None, before_swap: Optional[Callable[[], None]] = None,
    *, presets_dir: Optional[Path] = None, overlaps: Optional[Callable[[list[dict[str, Any]]], bool]] = None,
) -> dict[str, Any]:
    """Convert the film in `work` (the caller removes that folder) and write it into the picture image. The job's spec is
    the one of _execute_mixtape_splice_sync, with the same three cases. `overlaps` says whether the film's exact bands
    reach the picture. Returns what mixtape.json holds."""
    out_dir, out_iso = Path(spec["out_dir"]), Path(spec["out_iso"])
    copy_from = Path(spec["copy_from_iso"]) if spec.get("copy_from_iso") else None
    base, zone = copy_from or out_iso, spec["zone"]
    film = Path(spec["files"][0]["source_path"])
    atomic = bool(spec.get("atomic"))
    where = _target(spec["preset"], presets_dir)
    kind = where["kind"]

    def stop() -> None:
        if cancel is not None and cancel():
            raise MixtapeCancelled()

    def percent(what: str) -> Callable[[float], None]:
        shown = {"next": 0}

        def tell(done: float) -> None:
            now = int(done * 100)
            if now >= shown["next"]:
                emit(f"[movie] {what}: {min(100, now)}%")
                shown["next"] = now - now % 5 + 5
        return tell

    stop()
    if problem := image_problem(base, movie=True):
        raise MovieDiscError(problem)
    size = base.stat().st_size
    placed = plan_movie_disc(int(spec["estimated_bytes"]), size // SECTOR_SIZE, zone, **where)
    if not placed["fits"]:
        raise MovieDiscError(placed["reason"])
    if problem := space_problem(int(spec["estimated_bytes"]), work, out_dir, copy=size if copy_from or atomic else 0, kind=kind):
        raise NotEnoughSpace(problem)

    emit(f"[movie] {spec['files'][0]['name']}: making {NAMES[kind]} of it...")
    bdmv = make_bdmv(film, work, percent("Converting"), cancel, **({"kind": kind} if kind != "bdmv" else {}))
    stop()
    placed = plan_movie_disc(bdmv.files, size // SECTOR_SIZE, zone, folders=bdmv.folders, **where)
    if not placed["fits"]:
        raise MovieDiscError(placed["reason"])
    if overlaps is not None and overlaps([placed["movie"]]):
        raise MovieDiscError("With its exact size the film overlaps the picture. Use a smaller picture or a shorter film")

    if copy_from is not None:
        emit(f"[movie] Copying '{copy_from.name}' to '{out_iso.name}' (the original stays as it is)...")
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_room_for_copy(size, out_dir)
        copy_file_cancellable(copy_from, out_iso, cancel, keep_times=True)

    def details(manifest: dict[str, Any], iso: Path) -> dict[str, Any]:
        checked = verify_movie(iso, kind)
        if not checked["ok"]:
            raise RuntimeError("The written disc image did not pass its check")
        return _details(manifest, spec, True)

    out: dict[str, Any] = {}

    def swap_files(manifest: dict[str, Any]) -> dict[str, Any]:
        out.update(details(manifest, out_iso.with_name(out_iso.name + ".part")))  # checked before it replaces the image
        return _output_files(out_dir, out)

    # A finished DVD picture already has a disc ID: it keeps it, and a copy gets its own (as with a Mixtape).
    existing = read_id_from(out_iso) if copy_from is None else None
    manifest = splice_movie_into_iso(
        out_iso, bdmv, zone, label=spec["volume_label"], disc_id=existing.iso_id if existing else new_disc_id(),
        disc_hint=out_iso.stem, atomic=atomic, log=emit,
        progress=percent("Writing"), cancel=cancel, before_swap=before_swap, json_files=swap_files if atomic else None, **where,
    )
    if not atomic:
        out.update(details(manifest, out_iso))
        for name, doc in _output_files(out_dir, out).items():
            (out_dir / name).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    band = manifest["movie"]
    emit(f"[movie] Movie disc ready: {out_iso.name} (film at {band['r0_mm']:.2f}-{band['r1_mm']:.2f} mm). {NOTES[kind]}")
    return out
