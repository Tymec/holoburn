"""Write a finished Blu-ray movie folder (BDMV) into a finished full-size BD-R picture image, so the disc plays in a
Blu-ray player and keeps the picture everywhere else. Why, and the sector map: docs/specs/native-playback.md, part A.
The same for an AVCHD folder in a DVD picture (kind="avchd", see DISCS).

UDF 2.50 only, like real movie discs: the picture image's own small ISO 9660 view is in the first cluster, which the UDF
file system replaces. Everything is written in whole 64 KiB clusters, so a cluster holds the movie or the picture.

The disc ID (disc_id.py) and the last UDF anchor share the disc's last cluster. N is the last sector:
  N-31 to N-16   zeros
  N-15 to N-1    the disc ID, as on a DVD but one sector shorter
  N              the anchor
A DVD has no anchor at N, only the two at 256 and N-256: its last 16 sectors are the disc ID, as on every DVD.
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable, Optional, Sequence, Union

try:
    from bluray import SECTORS_PER_LAYER
    from bluray_video import Bdmv
    from disc_id import DISC_ID_SECTORS, read_id_from, stamp_iso, tail_state
    from dvd_geometry import full_image_sectors
    from dvd_video import ECC_SECTORS, MAX_SECTORS as DVD_MAX_SECTORS
    from mixtape import (SWAP_MARGIN_BYTES, MixtapeCancelled, NotEnoughSpace, _drop_next_json, _finish_next_json, _fsync_dir,
                         _write_next_json, copy_file_cancellable, disc_geometry_for_preset, lba_to_radius_mm)
    from udf250 import ANCHOR, CLUSTER, SECTOR, Udf250Error, UdfFile, UdfLayout, _up, build_udf250, data_area
except ImportError:  # run as a package
    from app.bluray import SECTORS_PER_LAYER
    from app.bluray_video import Bdmv
    from app.disc_id import DISC_ID_SECTORS, read_id_from, stamp_iso, tail_state
    from app.dvd_geometry import full_image_sectors
    from app.dvd_video import ECC_SECTORS, MAX_SECTORS as DVD_MAX_SECTORS
    from app.mixtape import (SWAP_MARGIN_BYTES, MixtapeCancelled, NotEnoughSpace, _drop_next_json, _finish_next_json, _fsync_dir,
                             _write_next_json, copy_file_cancellable, disc_geometry_for_preset, lba_to_radius_mm)
    from app.udf250 import ANCHOR, CLUSTER, SECTOR, Udf250Error, UdfFile, UdfLayout, _up, build_udf250, data_area

ZONES = ("outer", "inner", "middle")
CHUNK = 4 * 1024 * 1024
UNFINISHED = b"HOLOBURN: THIS IMAGE IS NOT FINISHED"  # in sector 16 while a movie is being written
FOLDERS = ("BDMV/AUXDATA", "BDMV/BACKUP/BDJO", "BDMV/BACKUP/JAR", "BDMV/BDJO", "BDMV/JAR", "BDMV/META", "CERTIFICATE/BACKUP")


class MovieDiscError(ValueError):
    """The movie cannot be put on this disc image. The message is for the person using the app."""


@dataclass(frozen=True)
class MovieDisc:
    media: str  # media_type of the presets it is for
    manifest: str  # "kind" in the manifest
    last_anchor: bool  # a UDF anchor in the last sector too
    wrong_media: str


# by the kind of folder, as in bluray_video.KINDS
DISCS = {
    "bdmv": MovieDisc("bdr", "bluray_movie", True, "A Blu-ray movie needs a BD-R picture."),
    "avchd": MovieDisc("dvd", "avchd_movie", False, "An AVCHD movie needs the picture of a single-layer DVD."),
}


def movie_files(stream_bytes: int) -> list[UdfFile]:
    """The files tsMuxeR makes for one film whose stream is about this large, the small ones estimated high."""
    small = [("index.bdmv", 4096), ("MovieObject.bdmv", 4096), ("PLAYLIST/00000.mpls", 65536), ("CLIPINF/00000.clpi", 131072)]
    return [UdfFile("BDMV/STREAM/00000.m2ts", stream_bytes),
            *(UdfFile(f"BDMV/{folder}{name}", size) for folder in ("", "BACKUP/") for name, size in small)]


def _disc_sectors(kind: str, preset: str, presets_dir: Optional[Path], given: Optional[int]) -> int:
    """The sectors an image of the whole disc has: one Blu-ray layer, or what the DVD preset says."""
    if kind not in DISCS:
        raise MovieDiscError(f"Unknown kind of movie disc '{kind}'.")
    if kind == "bdmv":
        return given or SECTORS_PER_LAYER
    sectors = given or full_image_sectors(preset, presets_dir)
    if not sectors or sectors > DVD_MAX_SECTORS:
        raise MovieDiscError(DISCS[kind].wrong_media)
    return sectors


def _band_problem(total_sectors: int, disc_sectors: int, kind: str = "bdmv") -> Optional[str]:
    if kind == "avchd":  # a burn fills up the last block, which would move the end that the second anchor is counted from
        return ("This image does not have the size of the chosen DVD, and a player looks for the file system near the end of the "
                "disc: choose the preset the picture was built with, or build the picture again."
                ) if total_sectors != disc_sectors or total_sectors % ECC_SECTORS else None
    if total_sectors < disc_sectors:
        return ("This image covers only part of the disc (Compact or Lab Slice), and a movie disc needs the whole disc, because "
                "a player looks for the file system at its very end: build the picture again with Full Disc.")
    if total_sectors > disc_sectors:
        return "This image is larger than the disc, so a movie cannot be put on it."
    return None


def _name(path: Union[str, Sequence[str]]) -> str:
    return path if isinstance(path, str) else "/".join(path)


def _clusters(size: int) -> int:
    """The sectors of a file, up to the end of its last cluster."""
    return _up(-(-size // SECTOR), CLUSTER)


def _layout(files: Sequence[UdfFile], folders: Iterable[str], total_sectors: int, zone: str, start_sector: Optional[int],
            label: str, now: Optional[datetime] = None, last_anchor: bool = True) -> tuple[UdfLayout, int, int]:
    """The file system with every file placed, and the movie's first and end sector. The files lie in one run: the small
    ones, the streams, then the BACKUP copies, so that one scratch is unlikely to hit a small file and its copy."""
    lo, hi = data_area(files, total_sectors, folders)
    span = sum(_clusters(f.size) for f in files)
    if not span:
        raise MovieDiscError("There is no movie to write.")
    if span > hi - lo:
        raise MovieDiscError(f"The movie needs {span * SECTOR / 1e9:,.2f} GB and this disc has room for {(hi - lo) * SECTOR / 1e9:,.2f} GB.")
    if zone == "middle":
        if start_sector is None:
            raise MovieDiscError("A movie in the middle ring needs the sector where it starts.")
        start = start_sector // CLUSTER * CLUSTER
        if start < lo:
            raise MovieDiscError(f"The movie cannot start before sector {lo:,}, where the file system ends.")
        if start > hi - span:
            raise MovieDiscError(f"From sector {start:,} the movie would run past the end of the disc: start it at sector {hi - span:,} or before.")
    else:
        start = lo if zone == "inner" else hi - span

    def order(i: int) -> tuple[int, str]:
        name = _name(files[i].path)
        return (2 if name.startswith("BDMV/BACKUP/") else 1 if name.startswith("BDMV/STREAM/") else 0, name)

    placed = list(files)
    at = start
    for i in sorted(range(len(files)), key=order):
        placed[i] = UdfFile(files[i].path, files[i].size, at)
        at += _clusters(files[i].size)
    return build_udf250(placed, total_sectors, label, now=now, folders=folders, last_anchor=last_anchor), start, at


def _zone(zone: str, start_sector: Optional[int]) -> str:
    if start_sector is not None:
        return "middle"
    if zone not in ZONES:
        raise MovieDiscError(f"A movie goes in one ring: {', '.join(ZONES)}, not '{zone}'.")
    return zone


def _describe(layout: UdfLayout, start: int, end: int, total_sectors: int, zone: str, geo: dict[str, Any]) -> dict[str, Any]:
    def band(name: str, first: int, stop: int, size: int) -> dict[str, Any]:
        r0, r1 = (round(lba_to_radius_mm(s, geo["r_inner_mm"], geo["r_outer_mm"], total_sectors), 2) for s in (first, stop))
        return {"zone": name, "r0_mm": r0, "r1_mm": r1, "lba_start": first, "lba_end": stop - 1, "bytes": size}

    rest = ((layout.data_start, start), (end, layout.data_end))
    return {
        "zone": zone,
        "total_sectors": total_sectors,
        "movie": band(zone, start, end, sum(size for _, size in layout.files.values())),
        "picture": [band("picture", a, b, (b - a) * SECTOR) for a, b in rest if b > a],
        "file_system_sectors": sum(n for _, n in layout.claimed) - (end - start),
    }


def plan_movie_disc(
    files: Union[int, Sequence[UdfFile]],
    total_sectors: int,
    zone: str = "outer",
    start_sector: Optional[int] = None,
    *,
    folders: Iterable[str] = FOLDERS,
    preset: str = "bdr-25-htl",
    presets_dir: Optional[Path] = None,
    disc_sectors: Optional[int] = None,
    kind: str = "bdmv",
) -> dict[str, Any]:
    """Where a movie would lie, without touching a file. `files` are names and sizes, or one number: the film's estimated
    size in bytes. `start_sector` puts it in a middle ring (rounded down to a cluster) whatever `zone` says.
    `kind` is "bdmv" (BD-R) or "avchd" (DVD, which needs its `preset`). `disc_sectors` is the real capacity of the disc,
    which the image must have (without it, that of the kind and the preset).

    Always: fits, reason (None or one sentence), zone, total_sectors, room_bytes (the most a movie can take). When it
    fits: movie and picture (one or two), as bands {zone, r0_mm, r1_mm, lba_start, lba_end (the last sector), bytes}, and
    file_system_sectors, which the picture loses too, at the hub and at the rim."""
    files, folders = (movie_files(files) if files > 0 else []) if isinstance(files, int) else list(files), list(folders)
    out: dict[str, Any] = {"fits": False, "reason": None, "zone": zone, "total_sectors": total_sectors, "room_bytes": 0}
    try:
        out["zone"] = zone = _zone(zone, start_sector)
        if problem := _band_problem(total_sectors, _disc_sectors(kind, preset, presets_dir, disc_sectors), kind):
            raise MovieDiscError(problem)
        lo, hi = data_area(files, total_sectors, folders)
        out["room_bytes"] = (hi - lo) * SECTOR
        layout, start, end = _layout(files, folders, total_sectors, zone, start_sector, "MOVIE", last_anchor=DISCS[kind].last_anchor)
    except (MovieDiscError, Udf250Error) as exc:
        out["reason"] = str(exc)
        return out
    geo = disc_geometry_for_preset(preset, presets_dir=presets_dir, iso_total_sectors=total_sectors)
    return {**out, "fits": True, **_describe(layout, start, end, total_sectors, zone, geo)}


def image_contents(iso_path: Path) -> Optional[str]:
    """What was already added to a disc image: "mixtape", "movie" (or any other UDF disc), "unfinished" (writing a movie
    into it stopped halfway) or None for a plain picture."""
    with open(iso_path, "rb") as f:
        f.seek(16 * SECTOR)
        head = f.read(16 * SECTOR)
    if head.startswith(UNFINISHED):
        return "unfinished"
    marks = [head[at:at + 6] for at in range(0, len(head), SECTOR)]
    if b"\x02CD001" in marks:  # the Joliet names; a plain picture image has none
        return "mixtape"
    return "movie" if any(m[1:5] == b"NSR0" for m in marks) else None


_REFUSALS = {
    "mixtape": "This disc image already holds a Mixtape: build the picture again without it, then add the movie.",
    "movie": "This disc image already holds a movie: build the picture again, then add the new one.",
    "unfinished": "Writing a movie into this disc image stopped halfway: build the picture again.",
}


def _check_movie(bdmv: Bdmv, kind: str) -> tuple[list[UdfFile], dict[str, Path]]:
    if bdmv.plan.get("kind", kind) != kind:  # a player shows a Blu-ray folder on a DVD as a data disc
        raise MovieDiscError("This movie folder was made for another kind of disc: convert the film again for this one.")
    names = [_name(f.path) for f in bdmv.files]
    if "BDMV/index.bdmv" not in names or not any(n.startswith("BDMV/STREAM/") for n in names):
        raise MovieDiscError("This is not a finished Blu-ray movie folder: BDMV/index.bdmv or the film itself is missing.")
    for f, name in zip(bdmv.files, names):
        source = bdmv.sources.get(name)
        if source is None or not source.is_file():
            raise MovieDiscError(f"'{name}' of the movie folder is missing.")
        if source.stat().st_size != f.size:
            raise MovieDiscError(f"'{name}' of the movie folder has changed since it was made.")
    return list(bdmv.files), bdmv.sources


def _write_file(iso: BinaryIO, name: str, source: Path, start: int, size: int, tick: Callable[[int], None]) -> None:
    iso.seek(start * SECTOR)
    left = size
    with open(source, "rb") as src:
        while left:
            tick(0)
            chunk = src.read(min(CHUNK, left))
            if not chunk:
                raise OSError(f"'{name}' ended {left:,} bytes too early.")
            iso.write(chunk)
            left -= len(chunk)
            tick(len(chunk))
    iso.write(bytes(_clusters(size) * SECTOR - size))


def splice_movie_into_iso(
    iso_path: Path,
    bdmv: Bdmv,
    zone: str = "outer",
    start_sector: Optional[int] = None,
    *,
    label: str = "HOLOBURN_MOVIE",
    preset: str = "bdr-25-htl",
    presets_dir: Optional[Path] = None,
    disc_sectors: Optional[int] = None,
    kind: str = "bdmv",
    disc_id: Optional[str] = None,
    disc_hint: str = "",
    atomic: bool = True,
    log: Optional[Callable[[str], None]] = None,
    progress: Optional[Callable[[float], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
    before_swap: Optional[Callable[[], None]] = None,
    json_files: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Write the movie into the picture image and return the manifest. Only the UDF file system, the files with the zeros
    up to the end of their last cluster, and the disc ID are written. Everything that can be refused is refused first
    (MovieDiscError, Udf250Error), with the image unchanged.

    As in splice_mixtape_into_iso, atomic=True works in a copy `<name>.iso.part`, which needs the image's size in free
    space (NotEnoughSpace) and only replaces the image at the end; a failure or a cancel (MixtapeCancelled) removes it.
    `before_swap`, `json_files` and finish_interrupted_swap() at startup work as they do there.
    atomic=False writes into the image itself, for one nobody keeps yet. If that stops halfway the image has no file system
    and is marked, so nothing takes it for a finished one (image_contents); the caller deletes it.

    `kind` and `disc_sectors` are those of plan_movie_disc. `disc_id` is the ISO ID to stamp. Without one, an ID that is
    already in the image is kept. A DVD whose picture reaches into the last 16 sectors gets the movie but no ID (disc_id is
    None in the manifest), as with a Mixtape: those sectors are never cleared."""
    say = log or (lambda _msg: None)
    if not iso_path.is_file():
        raise FileNotFoundError(f"ISO not found: {iso_path}")
    iso_size = iso_path.stat().st_size
    if iso_size % SECTOR:
        raise MovieDiscError("This is not a disc image: it does not hold whole 2048-byte sectors.")
    total = iso_size // SECTOR
    geo = disc_geometry_for_preset(preset, presets_dir=presets_dir, iso_total_sectors=total)
    capacity = _disc_sectors(kind, preset, presets_dir, disc_sectors)
    disc = DISCS[kind]
    if geo.get("media_type") != disc.media:
        raise MovieDiscError(disc.wrong_media)
    if problem := _band_problem(total, capacity, kind):
        raise MovieDiscError(problem)
    if found := image_contents(iso_path):
        raise MovieDiscError(_REFUSALS[found])
    zone = _zone(zone, start_sector)
    files, sources = _check_movie(bdmv, kind)
    layout, start, end = _layout(files, bdmv.folders, total, zone, start_sector, label, now, disc.last_anchor)
    old_id = read_id_from(iso_path)
    if disc_id is None and old_id is not None:
        disc_id, disc_hint = old_id.iso_id, disc_hint or old_id.hint
    if disc_id and not disc.last_anchor and tail_state(iso_path) == "occupied":  # with an anchor there, the layout clears them
        say(f"[warning] No disc ID for {iso_path.name}: the picture reaches the rim, so its last {DISC_ID_SECTORS} sectors are not empty. "
            "Build the picture again with the current HoloBurn to give it an ID.")
        disc_id = None

    anchors = [ANCHOR, total - 257, *([total - 1] if disc.last_anchor else [])]
    manifest = {
        "schema_version": 1,
        "kind": disc.manifest,
        "volume_label": label,
        "preset": geo["preset"],
        "total_bytes": iso_size,
        **_describe(layout, start, end, total, zone, geo),
        "file_system": [{"start_lba": s, "sectors": len(blob) // SECTOR} for s, blob in sorted(layout.pieces.items())],
        "anchors": anchors,
        "files": [{"path": "/".join(path), "size_bytes": size, "start_lba": at, "sectors": _clusters(size)}
                  for path, (at, size) in layout.files.items()],
        "folders": list(bdmv.folders),
        "disc_id": disc_id,
        "disc_id_lba_range": [total - DISC_ID_SECTORS, total - 1 - disc.last_anchor] if disc_id else None,
        "created_at": time.time(),
    }

    movie_bytes = sum(f.size for f in files)
    copy_bytes = iso_size if atomic else 0
    done = 0

    def tick(n: int) -> None:
        nonlocal done
        done += n
        if progress is not None:
            progress(min(1.0, done / (copy_bytes + movie_bytes)))
        if cancel is not None and cancel():
            raise MixtapeCancelled()

    part = iso_path.with_name(iso_path.name + ".part") if atomic else None
    target = part or iso_path

    def copy_tick() -> bool:
        if part is not None and part.exists():
            tick(part.stat().st_size - done)
        return False  # tick has raised if it was cancelled

    movie = manifest["movie"]
    if part is not None:
        free = shutil.disk_usage(iso_path.parent).free
        if free < iso_size + SWAP_MARGIN_BYTES:
            raise NotEnoughSpace(f"Not enough free disk space to add the movie safely: a working copy needs {(iso_size + SWAP_MARGIN_BYTES) / 1e9:.1f} GB "
                                 f"and only {free / 1e9:.1f} GB is free. The disc image was not changed.")
    tick(0)
    try:
        if part is not None:
            say(f"[movie] Copying '{iso_path.name}' to a working copy (the disc image stays unchanged until the end)...")
            copy_file_cancellable(iso_path, part, copy_tick)
            tick(copy_bytes - done)
        say(f"[movie] Writing {len(files)} files ({movie_bytes / 1e6:,.1f} MB) at {movie['r0_mm']:.2f} to {movie['r1_mm']:.2f} mm "
            f"(sectors {start:,} to {end - 1:,})...")
        with open(target, "r+b") as f:
            # The first cluster is what makes it a disc: gone first, written last. Each step is on the disk before the next.
            f.write(bytes(16 * SECTOR) + UNFINISHED.ljust(16 * SECTOR, b"\x00"))
            f.flush()
            os.fsync(f.fileno())
            for path, (at, size) in layout.files.items():
                if size:
                    _write_file(f, "/".join(path), sources["/".join(path)], at, size, tick)
            for at, blob in layout.pieces.items():
                skip = CLUSTER if at == 0 else 0
                f.seek((at + skip) * SECTOR)
                f.write(blob[skip * SECTOR:])
            f.flush()
            os.fsync(f.fileno())
            if disc_id and not stamp_iso(target, disc_id, disc_hint, warn=say):
                raise RuntimeError("The disc ID could not be written into the disc image.")
            tick(0)
            f.seek(0)
            f.write(layout.pieces[0][:CLUSTER * SECTOR])
            f.flush()
            os.fsync(f.fileno())
        if part is None:
            return manifest
        if part.stat().st_size != iso_size:
            raise RuntimeError("The working copy has the wrong size. The disc image was not changed.")
        _write_next_json(iso_path.parent, json_files(manifest) if json_files else {})
        if before_swap is not None:
            before_swap()
        os.replace(part, iso_path)
    except BaseException:
        if part is not None:
            _drop_next_json(iso_path.parent)  # before the copy: see finish_interrupted_swap
            part.unlink(missing_ok=True)
        raise

    # The new image is in place. Nothing from here on may make the job look failed.
    try:
        _fsync_dir(iso_path.parent)
        _finish_next_json(iso_path.parent)
    except OSError as exc:
        say(f"[warning] The disc image is updated, but its details could not be saved ({exc}). They will be when HoloBurn restarts.")
    return manifest
