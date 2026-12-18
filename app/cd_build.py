"""Building a CD image: the `disc-image-studio cd-generate` call, the sector count to build and the ring geometry.

Pure functions, no FastAPI imports (docs/specs/cd-support.md section 2). The server owns the folders and the jobs.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

try:
    from media_kinds import CD_IMAGE_OUTER_MM
except ImportError:
    from app.media_kinds import CD_IMAGE_OUTER_MM

try:
    from disc_id import DISC_ID_SECTORS
except ImportError:
    from app.disc_id import DISC_ID_SECTORS

CD_CANVAS_MM = 2 * CD_IMAGE_OUTER_MM  # the square picture maps to a disc of radius `--outer`: 115 mm
CD_CAPACITY_SLACK_SECTORS = 3  # a blank this much shorter than the preset still takes it (r1 moves by about 0.0005 mm)
CD_CLOSING_MARGIN_SECTORS = 246  # an image leaves this much of the ATIP capacity free: the disc needs room to close (IMAPI's rule)
CD_FILE_POSITIONS = ("inner", "outer")


def cd_default_width_mm(outer_radius_mm: float) -> float:
    """The 2D Art size that fills a CD: the diameter of the data ring (2 * r1), at most the 115 mm square the engine maps to
    the disc, rounded down to 0.1 mm (cd-80: 113.6 mm). A picture larger than the ring is only cut off by it."""
    return math.floor(round(min(2.0 * float(outer_radius_mm), CD_CANVAS_MM) * 1000) / 100) / 10


class CdCapacityMismatch(ValueError):
    """The preset is for a disc of another size than the blank. The message is the 409 text."""


def cd_usable_sectors(atip_sectors: int) -> int:
    """The most sectors an image for a blank of this ATIP capacity may have: the capacity less CD_CLOSING_MARGIN_SECTORS of
    room to close the disc (an 80 minute blank: 359,846 -> 359,600, what disc-probe's own CD random image is), never below
    90 % of it."""
    atip = int(atip_sectors)
    return max(atip - CD_CLOSING_MARGIN_SECTORS, math.ceil(atip * 0.9))


def cd_build_sectors(preset_sectors: int, capacity_sectors: Optional[int], preset_id: str = "") -> int:
    """N: the sector count to build. The preset's, capped at the blank's usable room (cd_usable_sectors of the batch's ATIP
    capacity) when it is more, as long as the preset is not larger than the blank by more than CD_CAPACITY_SLACK_SECTORS.
    A bigger gap means the preset is for another disc, so it never builds an image that will not fit."""
    n = int(preset_sectors)
    cap = int(capacity_sectors) if isinstance(capacity_sectors, int) and not isinstance(capacity_sectors, bool) else 0
    if cap <= 0:
        return n
    usable = cd_usable_sectors(cap)
    if n <= usable:
        return n
    if n - cap <= CD_CAPACITY_SLACK_SECTORS:
        return usable
    name = f" {preset_id}" if preset_id else ""
    raise CdCapacityMismatch(
        f"This preset{name} is for a disc of {n:,} sectors; the batch's CD-R holds {cap:,}. Calibrate, or pick cd-74."
    )


def cd_generate_argv(
    image: Path,
    out_iso: Path,
    geo: dict[str, float],
    *,
    data_dir: Path,
    file_position: str = "inner",
    volume_label: str = "HOLOBURN",
    tone_levels: int = 2,
    reserve_tail: int = DISC_ID_SECTORS,
    sectors: Optional[int] = None,
) -> list[str]:
    """`disc-image-studio cd-generate` for a 2D picture. `geo` is `media_kinds.cd_entry_geometry` of the preset;
    `sectors` is N from cd_build_sectors. A data folder is always given: without one the engine writes CD audio."""
    if file_position not in CD_FILE_POSITIONS:
        raise ValueError(f"file_position must be one of: {', '.join(CD_FILE_POSITIONS)}")
    if tone_levels not in (2, 4):
        raise ValueError("tone_levels must be 2 or 4")
    n = int(sectors if sectors is not None else geo["sectors"])
    return [
        "disc-image-studio", "cd-generate",
        "--input", str(image), "--output", str(out_iso),
        "--r0", repr(float(geo["r0"])), "--r1", repr(float(geo["r1"])),
        "--sectors", str(n), "--velocity", repr(float(geo["velocity"])),
        "--outer", repr(float(CD_IMAGE_OUTER_MM)),
        "--pitch-linear", repr(float(geo.get("pitch_linear", 0.0))),
        "--pitch-quadratic", repr(float(geo.get("pitch_quadratic", 0.0))),
        "--pitch-cubic", repr(float(geo.get("pitch_cubic", 0.0))),
        "--tone-levels", str(tone_levels),
        "--volume-label", volume_label,
        "--data-dir", str(data_dir), "--file-position", file_position,
        "--reserve-tail-sectors", str(int(reserve_tail)),
    ]


def _geo_args(geo: dict[str, float], n: int, prefix: str = "") -> list[str]:
    """The geometry flags of the CD commands. `prefix` "actual-" gives the measured set of cd-preview-warp."""
    out = [f"--{prefix}r0", repr(float(geo["r0"])), f"--{prefix}r1", repr(float(geo["r1"]))]
    if not prefix:
        out += ["--sectors", str(int(n)), "--velocity", repr(float(geo["velocity"])), "--outer", repr(float(CD_IMAGE_OUTER_MM))]
    for key, flag in (("pitch_linear", "pitch-linear"), ("pitch_quadratic", "pitch-quadratic"), ("pitch_cubic", "pitch-cubic")):
        out += [f"--{prefix}{flag}", repr(float(geo.get(key, 0.0)))]
    return out


def cd_preview_track_argv(iso: Path, out_png: Path, geo: dict[str, float], n: int, size: int = 1000) -> list[str]:
    """`cd-preview-track`: the finished image drawn as the disc will carry it (what MCP `view output_preview` returns)."""
    return ["disc-image-studio", "cd-preview-track", "--track", str(iso), "--output", str(out_png), *_geo_args(geo, n), "--size", str(size)]


def cd_preview_warp_argv(
    image: Path, out_png: Path, geo: dict[str, float], actual: dict[str, float], n: int, *,
    data_dir: Path, file_position: str, volume_label: str, tone_levels: int = 2, size: int = 1000,
) -> list[str]:
    """`cd-preview-warp`: the picture as the batch's measured disc will really show it (the build preset is the plan).
    Approximate: cd-preview-warp has no reserve-tail option, so it lays out 16 sectors more than the real image."""
    return [
        "disc-image-studio", "cd-preview-warp", "--input", str(image), "--output", str(out_png),
        *_geo_args(geo, n), *_geo_args(actual, n, "actual-"), "--tone-levels", str(tone_levels),
        "--data-dir", str(data_dir), "--volume-label", volume_label, "--file-position", file_position, "--size", str(size),
    ]


def ring_radius_mm(sector: float, r0: float, r1: float, n: int) -> float:
    """Radius of sector s on a CD: r(s) = sqrt(r0^2 + (r1^2 - r0^2) * s / N). The client uses the same formula."""
    if n <= 0:
        return r0
    frac = max(0.0, min(1.0, float(sector) / float(n)))
    return math.sqrt(r0 * r0 + (r1 * r1 - r0 * r0) * frac)


def data_band_mm(
    zone: str, r0: float, r1: float, n: int,
    *, drawing_start_lba: Optional[int] = None, drawing_end_lba: Optional[int] = None,
    meta_sectors: int = 0, data_sectors: int = 0, tail: int = DISC_ID_SECTORS,
) -> tuple[float, float]:
    """(inner, outer) radius in mm of the ring the Mixtape files fill. After a build the sidecar's drawing range gives
    it (`drawingStartLba` / `drawingEndLbaExclusive`); before a build the same plan comes from the file sectors."""
    if zone == "outer":
        start = drawing_end_lba if drawing_end_lba is not None else max(meta_sectors, n - tail - data_sectors)
        return round(ring_radius_mm(start, r0, r1, n), 2), round(ring_radius_mm(n - tail, r0, r1, n), 2)
    end = drawing_start_lba if drawing_start_lba is not None else meta_sectors + data_sectors
    return round(ring_radius_mm(0, r0, r1, n), 2), round(ring_radius_mm(end, r0, r1, n), 2)

