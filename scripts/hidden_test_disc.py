#!/usr/bin/env python3
"""The test disc for "a picture that runs through the Mixtape" (docs/specs/hidden-mixtape.md, "Test disc").

Takes a finished full-size picture ISO (Blu-ray or DVD, built by the app) and writes test files into it, band by band:
a solid ring, 10 / 25 / 50 % share, rings of 12 / 20 / 30 / 60 um, a fixed step, a soft edge, and one file in 40 pieces.
Only the files and the file system at the hub are written, the picture between them stays as it is. The files are noise
from a fixed seed, so the same ISO and preset always give the same bytes. No drive is used.

    python scripts/hidden_test_disc.py --iso picture.iso --preset bdre-25-cmcmag-cn2 --presets-dir DIR --out test.iso
    python scripts/hidden_test_disc.py --iso copy.iso --preset dvd-5-120mm --in-place
    python scripts/hidden_test_disc.py --preset dvd-5-120mm --dry-run      # the plan only (an --iso is checked too)

Next to the new ISO it leaves <name>.hashes.json ({disc path: sha256}) and <name>.plan.json (the bands and the manifest).
On the disc the same is in INFO/HASHES.TXT (for `sha256sum -c`, run in the disc's root folder) and INFO/PLAN.TXT.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

# The app of this checkout, or that of the container (/app) when the script was copied there alone.
sys.path[:0] = [str(d) for d in (Path(__file__).resolve().parent.parent / "app", Path("/app")) if (d / "mixtape.py").is_file()][:1]

import mixtape as mx  # noqa: E402
from bluray_disc import image_contents  # noqa: E402
from disc_id import DISC_ID_SECTORS, read_id_from  # noqa: E402
from dvd_geometry import full_image_sectors  # noqa: E402

S = mx.SECTOR_SIZE
SEED = 20261225
MADE = datetime(2026, 12, 25, tzinfo=timezone.utc)  # the date in the file system: fixed, so a second run is identical
LABEL = "HIDDEN TEST"
INFO = "INFO"  # the folder of the plan and the hash list, right after the file system at the hub
MAX_GB = 6.0
MIN_BAND_MM = 0.5
WHOLE_FILE_BYTES = 40_000_000  # the split file, and each file of the solid ring, so that their reading times compare
SPLIT_PIECES = 40
REFERENCE_MM = (26.0, 29.0)


class TestDiscError(ValueError):
    """The test disc cannot be made. The message says why."""

    __test__ = False  # not a test class, whatever pytest thinks of its name


@dataclass(frozen=True)
class Band:
    folder: str
    start_mm: float
    end_mm: float
    share: float
    ring_um: float  # 0: no rings, a solid one
    kind: str  # "solid", "rings", "step" (rings at a fixed step), "soft" (a soft edge towards the hub) or "split"
    note: str


BANDS = (
    Band("01_SOLID", 29, 32, 1.0, 0, "solid", "solid ring"),
    Band("02_SHARE_10", 32, 35, 0.10, 12, "rings", "share"),
    Band("03_SHARE_25", 35, 38, 0.25, 12, "rings", "share"),
    Band("04_SHARE_50", 38, 41, 0.50, 12, "rings", "share"),
    Band("05_RING_20", 41, 44, 0.25, 20, "rings", "ring width"),
    Band("06_RING_30", 44, 47, 0.25, 30, "rings", "ring width"),
    Band("07_RING_60", 47, 50, 0.25, 60, "rings", "ring width"),
    # 100 um is a multiple of the 0.05 mm picture cells, which is the risk to look at. At 25 % that makes 25 um rings.
    Band("08_STEP_100", 50, 52, 0.25, 25, "step", "fixed step of 100 um"),
    Band("09_SOFT_EDGE", 52, 55, 0.25, 12, "soft", f"soft edge, {mx.SOFT_EDGE_MM:g} mm towards the hub"),
    Band("10_SPLIT", 55, 57, 0.25, 12, "split", f"one file in {SPLIT_PIECES} pieces, then normal files"),
)


@dataclass(frozen=True)
class Disc:
    preset: str
    total: int  # sectors of the image
    radii: tuple[float, float]
    align: int  # a file starts on a multiple of this many sectors
    usable: int  # the first sector that no file may use

    def lba(self, mm: float) -> int:
        return mx.radius_mm_to_lba(mm, *self.radii, self.total) // self.align * self.align

    def mm(self, lba: float) -> float:
        return mx.lba_to_radius_mm(lba, *self.radii, self.total)


@dataclass
class PlacedBand:
    band: Band
    area: tuple[int, int]  # first and last sector
    files: list[tuple[str, list[tuple[int, int]]]] = field(default_factory=list)  # (disc path, [(LBA, bytes)])
    soft_edge_mm: float = 0.0

    @property
    def data_bytes(self) -> int:
        return sum(n for _, pieces in self.files for _, n in pieces)


@dataclass
class Plan:
    disc: Disc
    bands: list[PlacedBand]
    narrowed: list[str]
    inputs: list[mx.MixtapeInputFile]
    hashes: dict[str, str]  # filled while the files are written
    text: str

    @property
    def data_bytes(self) -> int:
        return sum(b.data_bytes for b in self.bands)


# ── Where everything goes ──


def disc_for(preset: str, presets_dir: Optional[Path], iso_sectors: Optional[int] = None) -> Disc:
    """The disc of this preset, with the sectors of the image. Refuses what the test disc cannot be made of."""
    if mx._cd_preset_geometry(preset, presets_dir) is not None:
        raise TestDiscError(mx.CD_HIDDEN)
    known = mx._loaded_geometry(preset, presets_dir)
    if known is None:
        raise TestDiscError(f"Unknown disc preset '{preset}'. Is --presets-dir the folder with its file?")
    bd = known["media_type"] == "bdr"
    full = mx._bd_full_image_sectors(preset, presets_dir) if bd else full_image_sectors(preset, presets_dir)
    total = full if iso_sectors is None else iso_sectors
    if total < full:
        raise TestDiscError(mx.BD_SMALL_HIDDEN if bd else f"This disc image has {total:,} sectors, and a full one for '{preset}' has {full:,}.")
    if total > known["total_sectors"]:
        raise TestDiscError(f"This disc image ({total:,} sectors) is larger than a '{preset}' disc ({known['total_sectors']:,}). Is it the right preset?")
    if known["r_outer_mm"] < BANDS[-1].end_mm:
        raise TestDiscError(f"The bands reach {BANDS[-1].end_mm:g} mm, so the test disc needs a 12 cm disc.")
    align = mx.BD_CLUSTER_SECTORS if bd else 1
    reserve = DISC_ID_SECTORS if not bd and mx.carries_disc_id(total) else 0
    return Disc(preset, total, (known["r_inner_mm"], known["r_outer_mm"]), align, (total - reserve) // align * align)


def ring_sectors(disc: Disc, um: float, at: float) -> int:
    """The sectors of a ring `um` wide at sector `at`, in whole clusters."""
    wide = mx.radius_mm_to_lba(disc.mm(at) + um / 1000, *disc.radii, disc.total) - at
    return max(1, round(wide / disc.align)) * disc.align


def fill_rings(disc: Disc, band: Band, at: float, end: int) -> list[int]:
    """The sizes of files that are one ring each and fill the sectors `at`..end-1 at the band's share."""
    sizes: list[int] = []
    while at + (n := ring_sectors(disc, band.ring_um, at)) / band.share <= end:
        sizes.append(n)
        at += n / band.share
    return sizes


def place_band(disc: Disc, band: Band, most_bytes: float = math.inf) -> PlacedBand:
    """The files of one band. With more than `most_bytes` of data it is narrowed, from the rim side."""
    start, end = disc.lba(band.start_mm), disc.lba(band.end_mm)
    if (end - start) * band.share * S > most_bytes:
        end = start + int(most_bytes / S / band.share) // disc.align * disc.align
    tag, free = band.folder[:2], end - start
    whole = WHOLE_FILE_BYTES // S // disc.align * disc.align

    if band.kind == "solid":
        count = max(1, round(free / whole))
        each = free // count // disc.align * disc.align
        if not each:
            raise TestDiscError(f"The image is too small for the band {band.folder}.")
        files = [(f"{band.folder}/{tag}_{i + 1:03}.BIN", [(start + i * each, each * S)]) for i in range(count)]
        return PlacedBand(band, (start, start + count * each - 1), files)

    pieces = 0
    grow, soft_from = "inner", math.inf
    if band.kind == "soft":  # against the rim side, as the app does it: the share falls towards the picture
        size = ring_sectors(disc, band.ring_um, (start + end) / 2)
        grow, soft_from = "outer", 0.75 * mx.SOFT_EDGE_MM
        sizes = [size] * int(free * band.share / size)
    elif band.kind == "split":
        pieces = SPLIT_PIECES
        piece = min(whole, int(free * band.share / 2)) // pieces // disc.align * disc.align or disc.align
        sizes = [piece] * pieces
        sizes += fill_rings(disc, band, start + sum(sizes) / band.share, end)
    else:
        sizes = fill_rings(disc, band, start, end)

    def spread() -> mx.Spread:
        return mx.spread_spans(sizes, band.share, start, end, grow, disc.radii, disc.total, disc.align,
                               piece_um=0.0, vary=band.kind != "step", soft_from_mm=soft_from)

    placed = spread()
    while band.kind == "soft" and sizes and placed.soft_edge_mm < mx.SOFT_EDGE_MM:  # until the whole edge has room
        sizes.pop()
        placed = spread()
    if placed.problem or not sizes:
        raise TestDiscError(f"The image is too small for the band {band.folder}.")
    spots = [(at, n * S) for at, n in zip(placed.starts, sizes)]
    files = [(f"{band.folder}/{tag}_{i + 1:03}.BIN", [spot]) for i, spot in enumerate(spots[pieces:])]
    if pieces:
        last, size = spots[pieces - 1]
        spots[pieces - 1] = (last, size - 777)  # a size that ends inside a sector, as most real files have
        files.insert(0, (f"{band.folder}/{tag}_SPLIT.BIN", spots[:pieces]))
    return PlacedBand(band, placed.area, files, placed.soft_edge_mm)


def place_bands(disc: Disc, max_bytes: float) -> tuple[list[PlacedBand], list[str]]:
    """All bands, and the folders of those that had to be narrowed. The bands with the most data are cut to one common
    amount, the soft edge and the split file keep their width."""
    placed = [place_band(disc, b) for b in BANDS]
    if sum(b.data_bytes for b in placed) <= max_bytes:
        return placed, []
    can = sorted(b.data_bytes for b in placed if b.band.kind not in ("soft", "split"))
    left = max_bytes - sum(b.data_bytes for b in placed) + sum(can)
    most = 0.0
    for i, size in enumerate(can):
        most = left / (len(can) - i)
        if size > most:
            break
        left -= size
    narrowed = []
    for i, b in enumerate(placed):
        if b.band.kind not in ("soft", "split") and b.data_bytes > most:
            if most > 0:
                placed[i] = place_band(disc, b.band, most)
            if most <= 0 or disc.mm(placed[i].area[1] + 1) - disc.mm(placed[i].area[0]) < MIN_BAND_MM:
                raise TestDiscError(f"{max_bytes / 1e9:g} GB is too little: the band {b.band.folder} would be under {MIN_BAND_MM:g} mm wide.")
            narrowed.append(b.band.folder)
    return placed, narrowed


# ── The files ──


class Noise:
    """A stream of noise that is the same every time for the same number. Its hash goes into `hashes` at the end."""

    def __init__(self, number: int, size: int, path: str, hashes: dict[str, str]) -> None:
        self.bits = np.random.PCG64(np.random.SeedSequence([SEED, number]))  # its raw stream never changes in numpy
        self.left, self.path, self.hashes, self.sha = size, path, hashes, hashlib.sha256()

    def __enter__(self) -> "Noise":
        return self

    def __exit__(self, *_exc: Any) -> None:
        pass

    def read(self, count: int) -> bytes:
        count = min(self.left, max(8, count // 8 * 8))
        data = self.bits.random_raw((count + 7) // 8).astype("<u8").tobytes()[:count]
        self.left -= count
        self.sha.update(data)
        if not self.left:
            self.hashes[self.path] = self.sha.hexdigest()
        return data


def hash_list(hashes: dict[str, str]) -> bytes:
    return "".join(f"{sha}  {path}\n" for path, sha in hashes.items()).encode("ascii")


def disc_inputs(disc: Disc, bands: list[PlacedBand], text: str, hashes: dict[str, str]) -> list[mx.MixtapeInputFile]:
    """Every file of the disc. The hash list comes last: it is made when it is written, from the hashes of the others."""
    def item(path: str, pieces: list[tuple[int, int]], **source: Any) -> mx.MixtapeInputFile:
        folder, name = path.split("/")
        return mx.MixtapeInputFile("Extras", name, path=folder, size_bytes=sum(n for _, n in pieces), fixed_extents=pieces, **source)

    files = [f for b in bands for f in b.files]
    out = []
    for number, (path, pieces) in enumerate(files):
        size = sum(n for _, n in pieces)
        out.append(item(path, pieces, open_data=lambda number=number, size=size, path=path: Noise(number, size, path, hashes)))
    plan_txt = text.replace("\n", "\r\n").encode("ascii")
    names = [path for path, _ in files] + [f"{INFO}/PLAN.TXT"]
    list_size = len(hash_list(dict.fromkeys(names, "0" * 64)))

    def info(at: int) -> list[mx.MixtapeInputFile]:
        after = at + mx._align_up(mx._sectors_for_bytes(len(plan_txt)), disc.align)
        return [
            item(f"{INFO}/PLAN.TXT", [(at, len(plan_txt))], inline_bytes=plan_txt),
            item(f"{INFO}/HASHES.TXT", [(after, list_size)], open_data=lambda: io.BytesIO(hash_list(hashes))),
        ]

    # The file system is as long wherever the files are, so a first plan tells where the two fit behind it.
    meta = mx.build_iso_filesystem_plan(out + info(disc.align), disc.total, now_dt=MADE, zone="middle", cluster_align=disc.align)["meta_sectors"]
    out += info(mx._align_up(meta, disc.align))
    hashes[f"{INFO}/PLAN.TXT"] = hashlib.sha256(plan_txt).hexdigest()
    lba, size = out[-1].fixed_extents[0]
    if lba + mx._align_up(mx._sectors_for_bytes(size), disc.align) > min(disc.lba(REFERENCE_MM[0]), bands[0].area[0]):
        raise TestDiscError("The image is too small: the file system reaches into the bands.")
    if max(b.area[1] for b in bands) >= disc.usable:
        raise TestDiscError("The image is too small: the bands reach the disc ID at the rim.")
    return out


def band_row(disc: Disc, b: PlacedBand) -> dict[str, Any]:
    first, last = b.area
    sectors = sum(mx._align_up(mx._sectors_for_bytes(n), disc.align) for _, pieces in b.files for _, n in pieces)
    return {
        "folder": b.band.folder, "note": b.band.note,
        "start_mm": round(disc.mm(first), 3), "end_mm": round(disc.mm(last + 1), 3),
        "lba_start": first, "lba_end": last,
        "share": b.band.share, "average_share": round(sectors / (last - first + 1), 4),
        "ring_um": b.band.ring_um or None, "soft_edge_mm": b.soft_edge_mm,
        "files": len(b.files), "mb": round(b.data_bytes / 1e6, 1),
    }


def plan_text(disc: Disc, bands: list[PlacedBand], narrowed: list[str]) -> str:
    lines = [
        "HoloBurn test disc: a picture that runs through the files",
        f"Preset {disc.preset}, {disc.total:,} sectors",
        "",
        f"{'Folder':<14}{'From mm':>8}{'To mm':>8}{'Share':>8}{'Average':>9}{'Ring um':>9}{'Files':>7}{'MB':>9}  What",
        f"{'(no files)':<14}{REFERENCE_MM[0]:>8.2f}{REFERENCE_MM[1]:>8.2f}{'0 %':>8}{'0 %':>9}{'-':>9}{0:>7}{0:>9.1f}  picture only, the reference",
    ]
    for b in bands:
        r = band_row(disc, b)
        lines.append(
            f"{r['folder']:<14}{r['start_mm']:>8.2f}{r['end_mm']:>8.2f}{r['share'] * 100:>6.0f} %{r['average_share'] * 100:>7.1f} %"
            f"{r['ring_um'] or '-':>9}{r['files']:>7}{r['mb']:>9.1f}  {r['note']}"
        )
    lines += ["", f"All test files: {sum(b.data_bytes for b in bands) / 1e6:,.1f} MB in {sum(len(b.files) for b in bands)} files."]
    if narrowed:
        lines.append(f"Narrowed to keep the data small: {', '.join(narrowed)}. Picture follows up to the next band.")
    return "\n".join(lines) + "\n"


def make_plan(disc: Disc, max_gb: float = MAX_GB) -> Plan:
    bands, narrowed = place_bands(disc, max_gb * 1e9)
    text, hashes = plan_text(disc, bands, narrowed), {}
    return Plan(disc, bands, narrowed, disc_inputs(disc, bands, text, hashes), hashes, text)


# ── The disc image ──


def check_iso(iso: Path) -> int:
    """The sectors of the image. Refuses one that already holds something."""
    if not iso.is_file():
        raise TestDiscError(f"No such disc image: {iso}")
    size = iso.stat().st_size
    if size < 64 * S or size % S:
        raise TestDiscError(f"{iso.name} is not a disc image: {size:,} bytes is no whole number of sectors.")
    if held := image_contents(iso):
        what = {"mixtape": "already holds a Mixtape", "movie": "already holds a movie"}.get(held, "was not finished")
        raise TestDiscError(f"{iso.name} {what}, so the picture under it is gone. Build the picture again without it.")
    return size // S


def check_room(need: int, folder: Path) -> None:
    need += mx.SWAP_MARGIN_BYTES
    free = shutil.disk_usage(folder).free
    if free < need:
        raise mx.NotEnoughSpace(f"Not enough free disk space in {folder}: {need / 1e9:.2f} GB needed, {free / 1e9:.2f} GB free. Nothing was written.")


def splice(image: Path, plan: Plan, presets_dir: Optional[Path], log: Callable[[str], None]) -> dict[str, Any]:
    """Write the file system and the files into `image`: the app's own splice, with our places. Returns its manifest."""
    disc = plan.disc
    old_id = read_id_from(image)  # a DVD image from the app has one at the rim, and it stays there

    def build(**given: Any) -> dict[str, Any]:
        label = mx.volume_label_with_id(LABEL, old_id.iso_id if old_id else None)
        out = mx.build_iso_filesystem_plan(**{**given, "volume_label": label, "now_dt": MADE})
        at, size = plan.inputs[-1].fixed_extents[0]
        gaps, free_from = [], at + mx._align_up(mx._sectors_for_bytes(size), disc.align)
        for first, stop in [b.area for b in plan.bands] + [(disc.usable, disc.usable)]:
            if first > free_from:
                gaps.append((free_from, first - 1))
            free_from = stop + 1
        widest = max(gaps, key=lambda g: disc.mm(g[1] + 1) - disc.mm(g[0]))
        rows = [band_row(disc, b) for b in plan.bands]
        sectors = sum(mx._align_up(mx._sectors_for_bytes(f.size_bytes), disc.align) for f in plan.inputs)
        out.update(
            file_align=disc.align, hidden=True, share=mx.SHARE_DEFAULT, data_sectors=sectors,
            average_share=round(sum(r["average_share"] * (r["lba_end"] - r["lba_start"] + 1) for r in rows)
                                / sum(r["lba_end"] - r["lba_start"] + 1 for r in rows), 4),
            soft_edge_mm=max(b.soft_edge_mm for b in plan.bands),
            hidden_area=[{"zone": "middle", **{k: r[k] for k in ("start_mm", "end_mm", "lba_start", "lba_end")}, "share": r["average_share"]} for r in rows],
            bands=[{"zone": "middle", "lba_start": b.area[0], "lba_end": b.area[1], "bytes": b.data_bytes} for b in plan.bands],
            free_bands=[{"lba_start": a, "lba_end": b} for a, b in gaps],
            data_start_lba=plan.bands[0].area[0], data_end_lba=plan.bands[-1].area[1],
            holo_start_lba=widest[0], holo_end_lba=widest[1],
        )
        return out

    manifest = mx.splice_mixtape_into_iso(image, plan.inputs, zone="middle", preset=disc.preset, presets_dir=presets_dir, log=log, build_plan=build)
    if not manifest["verified"]:
        raise RuntimeError("xorriso could not confirm the new file system (see above).")
    return manifest


def write_json(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def make_test_disc(
    iso: Path, preset: str, presets_dir: Optional[Path] = None, out: Optional[Path] = None, max_gb: float = MAX_GB,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Make the test disc at `out`, or in `iso` itself without one. Returns what <name>.plan.json holds."""
    disc = disc_for(preset, presets_dir, check_iso(iso))
    plan = make_plan(disc, max_gb)
    log(plan.text)
    image = target = out or iso
    if out is not None:
        if out.exists():
            raise TestDiscError(f"{out} already exists. Pick another name or delete it first.")
        check_room(disc.total * S, out.parent)
        image = out.with_name(out.name + ".part")
        log(f"Copying {iso.name}...")
        mx.copy_file_cancellable(iso, image)
    else:  # an image with holes, or on a copy-on-write disk, grows by what is written
        check_room(plan.data_bytes, iso.parent)
    try:
        manifest = splice(image, plan, presets_dir, log)
        doc = {"preset": preset, "data_mb": round(plan.data_bytes / 1e6, 1), "narrowed": plan.narrowed,
               "reference_mm": list(REFERENCE_MM), "bands": [band_row(disc, b) for b in plan.bands], "manifest": manifest}
        listed = hash_list(plan.hashes)
        write_json(target.with_suffix(".hashes.json"), {**plan.hashes, f"{INFO}/HASHES.TXT": hashlib.sha256(listed).hexdigest()})
        write_json(target.with_suffix(".plan.json"), doc)
        if image != target:
            os.replace(image, target)
    except BaseException:
        if image != target:
            image.unlink(missing_ok=True)
        else:
            log(f"[warning] {iso.name} may be half written: do not burn it, copy the picture image again.")
        raise
    log(f"Done: {target}")
    return doc


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iso", type=Path, help="the finished picture image (only a --dry-run works without one)")
    ap.add_argument("--preset", required=True, help="the disc preset the picture was built for")
    ap.add_argument("--presets-dir", type=Path, help="the folder with your own preset files")
    ap.add_argument("--out", type=Path, help="the test disc image to make")
    ap.add_argument("--in-place", action="store_true", help="write into --iso itself, which must be a copy you can lose")
    ap.add_argument("--max-gb", type=float, default=MAX_GB, help="narrow the bands above this much data (default %(default)g)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    args = ap.parse_args(argv)
    if not args.dry_run and (args.iso is None or (args.out is None) != args.in_place):
        ap.error("give --iso and either --out or --in-place, or use --dry-run")
    if "fixed_extents" not in mx.MixtapeInputFile.__dataclass_fields__:
        ap.error(f"{mx.__file__} is too old for this script: run it from a checkout that has both")
    try:
        if args.dry_run:
            disc = disc_for(args.preset, args.presets_dir, check_iso(args.iso) if args.iso else None)
            print(make_plan(disc, args.max_gb).text)
        else:
            make_test_disc(args.iso, args.preset, args.presets_dir, args.out, args.max_gb)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
