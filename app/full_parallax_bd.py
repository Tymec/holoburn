"""The gate disc as a ready Blu-ray image (experimental; docs/specs/full-parallax.md, "The gate disc on BD-RE").

One command plans the disc, writes the full 25 GB image and the note for the viewer. From the repository root:

    python app/full_parallax_bd.py --preset my-stock.json --out gate-bd.iso      # also writes gate-bd.txt

Every byte is chosen for the exact place where the drive writes it: `_bdr_user_positions` gives its frame and
column, `byte_centre_bits` the place inside the frame, the preset the place on the disc. `Atlas.contrast` then
says light or dark, as on DVD. About 13 % of each cluster (parity) cannot be chosen. The image must start at the
first sector of the disc, so a BD-RE must be formatted without spare areas.
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional

import numpy as np

import bluray as bd
from full_parallax import BD, TAU, Atlas, read_atlas, write_atlas
from full_parallax_gate import gate_atlas, viewer_note
from preset_files import BD_TYPES, entry_problem

FRAMES = bd.LDC_DATA_FRAMES  # recording frames of a cluster that hold user data (the other 64 hold parity)
RUNS = bd.FRAME_RUNS
RUN_BYTES = bd.LDC_COLUMNS // RUNS
USER_POSITIONS = bd._bdr_user_positions()
MARGIN_MM = 0.05  # a run reaches 17 um to both sides of its middle
BATCH = 32  # clusters per piece of work: 2 MB of image


def byte_centre_bits() -> np.ndarray:
    """Middle of each of a frame's 152 data bytes, in channel bits from the start of the frame.

    A frame is 30 sync bits, then 155 bytes (one BIS byte after each of the first three runs of 38) with a DC control
    bit after the first 25 data bits and after every 45 more. Each data bit takes 1.5 channel bits (1-7PP).
    """
    column = np.arange(bd.LDC_COLUMNS)
    p = 8 * (column + column // RUN_BYTES) + 4
    dc = np.where(p < bd.DC_FIRST_BLOCK_BITS, 0, 1 + (p - bd.DC_FIRST_BLOCK_BITS) // bd.DC_BLOCK_BITS)
    return bd.FRAME_SYNC_CHANNEL_BITS + 1.5 * (p + dc)


def locate(geom: Any, arc_mm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Radius (mm) and the whole spiral angle (rad, not wrapped: the control ring needs the turn number)."""
    if isinstance(geom, bd.BluRayCubicPitchGeometry):
        r, angle = geom._locate(arc_mm)
        return r, angle + geom.shear_trim_rad
    r, _ = geom.radius_and_theta_vectorized(arc_mm)
    return r, (r - geom.r0) / geom.b + geom.shear_trim_rad


class Encoder:
    """Turns cluster numbers into the bytes of the image."""

    def __init__(self, atlas: Atlas, geom: Any, volume_id: str = "HOLOBURN_GATE"):
        self.geom, self.medium = geom, atlas.medium
        self.metadata = bd.build_bdr_iso9660_metadata(bd.SECTORS_PER_LAYER, volume_id)
        bit_mm = geom.cluster_length_mm / bd.CHANNEL_BITS_PER_RUB
        centres = byte_centre_bits().reshape(RUNS, RUN_BYTES)
        run_bits = centres.mean(1)
        self.byte_arc = (centres - run_bits[:, None]) * bit_mm  # byte middle from the middle of its run
        self.run_arc = ((bd.RUN_IN_CHANNEL_BITS + np.arange(FRAMES)[:, None] * bd.CHANNEL_BITS_PER_FRAME + run_bits)
                        * bit_mm).ravel()
        # The zones of the gate disc do not overlap, so each can be worked out alone
        head = (atlas.medium, atlas.bits, atlas.n, atlas.lam_um, atlas.lamp_mm, atlas.eye_mm)
        self.zones = [(self._near_patch(p), Atlas(*head, [p], [])) for p in atlas.patches]
        self.zones += [(self._near_block(b), Atlas(*head, [], [b])) for b in atlas.blocks]

    @staticmethod
    def _near_patch(p):
        half = p.half_deg + math.degrees(MARGIN_MM / p.r_in)

        def near(x, y, r, clock):
            idx = np.nonzero((r > p.r_in - MARGIN_MM) & (r < p.r_out + MARGIN_MM))[0]
            return idx[np.abs((clock[idx] - p.clock_deg + 180.0) % 360.0 - 180.0) < half]
        return near

    @staticmethod
    def _near_block(b):
        grown = np.pad(b.lit, 2)
        grown = np.logical_or.reduce([np.roll(grown, (i, j), (0, 1)) for i in (-1, 0, 1) for j in (-1, 0, 1)])

        def near(x, y, r, clock):
            i = np.floor((x - b.x0) / b.cell_mm).astype(np.int64) + 2
            j = np.floor((y - b.y0) / b.cell_mm).astype(np.int64) + 2
            idx = np.nonzero((i >= 0) & (i < grown.shape[1]) & (j >= 0) & (j < grown.shape[0]))[0]
            return idx[grown[j[idx], i[idx]]]
        return near

    def wanted(self, clusters: np.ndarray) -> np.ndarray:
        """The bytes to have on the disc, (clusters, 432 frames, 152 columns)."""
        out = np.full((len(clusters) * FRAMES * RUNS, RUN_BYTES), self.medium.dark, np.uint8)
        arcs = (clusters[:, None] * self.geom.cluster_length_mm + self.run_arc).ravel()
        r, theta = locate(self.geom, arcs)
        x, y = r * np.sin(theta), -r * np.cos(theta)
        clock = np.degrees(np.arctan2(x, y))
        run = np.arange(len(arcs)) % RUNS
        for near, zone in self.zones:
            idx = near(x, y, r, clock)
            if not len(idx):
                continue
            d_theta = self.byte_arc[run[idx]] / r[idx, None]  # the radius changes by less than 1e-7 mm inside a run
            a = theta[idx, None] + d_theta
            rr = r[idx, None] + self.geom.b * d_theta
            light = zone.contrast((rr * np.sin(a)).ravel(), (-rr * np.cos(a)).ravel(), a.ravel()) > 0
            rows = out[idx]
            rows[light.reshape(rows.shape)] = self.medium.light
            out[idx] = rows
        return out.reshape(len(clusters), FRAMES, bd.LDC_COLUMNS)

    def payload(self, clusters: np.ndarray) -> np.ndarray:
        """Image bytes of the clusters, (clusters, 32, 2048): the drive's scrambler undone."""
        clusters = np.asarray(clusters, np.int64)
        disc = self.wanted(clusters).reshape(len(clusters), -1)
        target = disc[:, USER_POSITIONS].reshape(-1, bd.SECTORS_PER_CLUSTER, bd.BYTES_PER_SECTOR)
        keys = bd.batch_cluster_keystreams_2048(bd.FIRST_LAYER0_PSN + clusters * bd.SECTORS_PER_CLUSTER)
        data = target ^ keys[:, None, :]
        for i in np.nonzero(clusters == 0)[0]:  # the small file system, so a computer accepts the disc
            for lba, sector in self.metadata.items():
                if lba < bd.SECTORS_PER_CLUSTER:
                    data[i, lba] = np.frombuffer(sector, np.uint8)
        return data


# ───────────────────────── preset ─────────────────────────


def load_preset(preset: str) -> dict[str, Any]:
    """A measured BD preset, from a flat preset file or by built-in id. Anything unclear is an error here: the
    app's loader falls back to the standard disc, which would put the picture in the wrong place."""
    path = Path(preset)
    if path.suffix.lower() != ".json":
        if preset.lower() not in bd.BUILTIN_BDR_PRESET_MAP:
            raise ValueError(f"'{preset}' is not a .json file or a built-in BD preset ({', '.join(bd.BUILTIN_BDR_PRESET_MAP)})")
        pgeom = bd.load_bdr_preset_geometry(preset)
    else:
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot read the preset {path}: {exc}") from exc
        if not isinstance(entry, dict) or str(entry.get("mediaType", "")).lower() not in BD_TYPES:
            raise ValueError(f'{path} is not a single BD preset (it needs "mediaType": "bdr")')
        missing = [k for k in ("innerRadiusMm", "outerRadiusMm", "totalSectors") if entry.get(k) in (None, "")]
        problem = f"missing {', '.join(missing)}" if missing else entry_problem({"id": path.stem, **entry}, "bdr")
        if problem:
            raise ValueError(f"{path}: {problem}")
        pgeom = bd.load_bdr_preset_geometry(path.stem, path.parent)
        read = [pgeom[k] for k in ("r_inner_mm", "r_outer_mm", "total_sectors")]
        if read != [float(entry["innerRadiusMm"]), float(entry["outerRadiusMm"]), int(entry["totalSectors"])]:
            raise ValueError(f"{path}: a built-in preset has the same name, or a value cannot be read. Rename the file.")
    return check_preset(pgeom)


def check_preset(pgeom: dict[str, Any]) -> dict[str, Any]:
    if int(pgeom["total_sectors"]) != bd.SECTORS_PER_LAYER:
        raise ValueError(f"the preset must describe the whole layer: {bd.SECTORS_PER_LAYER} sectors, not {pgeom['total_sectors']}")
    geom = bd.track_geometry(pgeom)
    end = geom.radius_after_clusters(bd.CLUSTERS_PER_LAYER)
    if not (23.5 < geom.r0 < 24.5 and 57.5 < end < 58.5):
        raise ValueError(f"the preset puts the data at {geom.r0:.3f} to {end:.3f} mm; a 25 GB disc has it at about 24 to 58 mm")
    return pgeom


# ───────────────────────── writing the image ─────────────────────────

_encoder: Optional[Encoder] = None
_out: Any = None


def _start_worker(plan: str, pgeom: dict[str, Any], path: str) -> None:
    global _encoder, _out
    _encoder = Encoder(read_atlas(plan), bd.track_geometry(pgeom))
    _out = open(path, "r+b", buffering=0)


def _write_piece(first: int, count: int) -> int:
    data = memoryview(_encoder.payload(np.arange(first, first + count)).tobytes())
    _out.seek(first * bd.PAYLOAD_BYTES_PER_CLUSTER)
    while data:
        data = data[_out.write(data):]
    return count


def write_image(atlas: Atlas, pgeom: dict[str, Any], out: Path, workers: int, clusters: int = bd.CLUSTERS_PER_LAYER,
                say=print) -> None:
    """Write the image under a temporary name and rename it when it is complete. Each worker holds one 2 MB piece."""
    size = clusters * bd.PAYLOAD_BYTES_PER_CLUSTER
    free = shutil.disk_usage(out.parent).free
    if free < size + 100_000_000:
        raise ValueError(f"{out.parent} has {free / 1e9:.1f} GB free, the image needs {size / 1e9:.1f} GB")
    part = out.with_name(out.name + ".part")
    plan = out.with_name(out.name + ".hbfp")  # as a file: 25 MB sent to a worker that dies at its start would hang
    started, done, shown = time.monotonic(), 0, 0
    try:
        with open(part, "wb") as f:
            f.truncate(size)
        write_atlas(plan, atlas)
        with ProcessPoolExecutor(workers, multiprocessing.get_context("spawn"), _start_worker, (str(plan), pgeom, str(part))) as pool:
            jobs = [pool.submit(_write_piece, c, min(BATCH, clusters - c)) for c in range(0, clusters, BATCH)]
            try:
                for job in as_completed(jobs):
                    done += job.result()
                    if done * 20 // clusters > shown:
                        shown = done * 20 // clusters
                        say(f"{shown * 5:3d} %  {time.monotonic() - started:5.0f} s")
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
        with open(part, "r+b") as f:
            os.fsync(f.fileno())
        os.replace(part, out)
    finally:
        part.unlink(missing_ok=True)
        plan.unlink(missing_ok=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Write the full-parallax gate disc as a 25 GB Blu-ray image, with the viewer's note.")
    ap.add_argument("--preset", required=True, help="measured BD preset: a flat .json preset file, or a built-in id")
    ap.add_argument("--out", type=Path, required=True, help="image file, for example gate-bd.iso (25.03 GB)")
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1), help="processes (default: one per core, at most 8)")
    ap.add_argument("--bits", type=int, choices=(4, 8), default=4, help="bits per phase (default 4)")
    a = ap.parse_args(argv)
    try:
        pgeom = load_preset(a.preset)
        geom = bd.track_geometry(pgeom)
        print(f"preset {a.preset}: {geom.r0:.6f} to {geom.radius_after_clusters(bd.CLUSTERS_PER_LAYER):.6f} mm, "
              f"track pitch {geom.pitch_mm * 1000:.10f} um, {pgeom['total_sectors']} sectors", flush=True)
        print("planning the picture cells (a minute or two)", flush=True)
        atlas, _ = gate_atlas(BD, a.bits)
        write_image(atlas, pgeom, a.out, max(1, a.workers), say=lambda line: print(line, flush=True))
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    note = a.out.with_suffix(".txt")
    note.write_text(viewer_note(BD), encoding="utf-8")
    print(f"wrote {a.out} ({a.out.stat().st_size} bytes) and {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
