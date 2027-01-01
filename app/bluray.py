"""Blu-ray BD-R 25GB HTL Optical Engine — ISO/IEC 30190 1-7PP + TIR Dark Field.

Implements the physical-layer optical encoding pipeline for single-layer 25 GB
BD-R HTL (High-to-Low inorganic dye) discs:

  * ISO/IEC 30190 physical constants (0.32 um track pitch, 74.5 nm channel bit,
    12,219,392 sectors = 381,856 clusters of 32 sectors / 64 KiB, PSN 0x00100000)
  * ISO/IEC 30190 §13.4 CRC-32 EDC (poly 0x80000011) & 16-bit LFSR data-frame
    scrambler (x^16 + x^15 + x^13 + x^4 + 1, seed 0x8000 | ((psn >> 5) & 0x7FFF))
    plus NumPy-vectorized cluster scrambler inversion (>400 MB/s)
  * ISO/IEC 30190 rate-2:3 1-7PP (RLL d=1, k=7, Parity Preserve / RMTR)
    modulator, demodulator, DC-control insertion, NRZI waveform synthesizer,
    and RLL(1,7) validator
  * Q byte carriers: dark (0xAA 3T, 77 9D E7 79 DE 2T/3T) and bright (0x11, 0x44
    and 0x09 all make the same 0.91 um grating; 0x48 0x92 0.72 um and 0x34 0.59 um
    are for the other views of a multi-view disc, computed and untested on a disc)
    and CIE 1931 / TIR escaping-energy optics analyzer
  * Exact Archimedean spiral geometry r(theta) = r0 + b*theta with Halley
    arc-length inversion
  * Streaming low-RAM (<80 MiB) BD-R ISO builders for:
      - 3D Multi-View / Stereo Holograms (models, depth maps, frames, SBS, L+R)
      - 1-3 Image Tilt Discs
      - 2D Disc Art & Zoetrope Animation Discs
      - 7-Band Q-Carrier & TIR Calibration Test Discs
  * Optical media classification: BD-R HTL (measured) vs BD-R LTH, BD-RE, BD-R DL/TL/QL, formatted
    spare-area BD-R, DVD-RW and CD. Only info notes, the disc type never blocks a burn.

Optical physics reference derived from ISO/IEC 30190:2021 and the Apache-2.0
reference implementation in blosmo/holodisc (core/optical/).
"""

from __future__ import annotations

import json
import math
import re
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np
from PIL import Image

try:
    from depth_ai import to_8bit
except ImportError:
    from app.depth_ai import to_8bit

# ───────────────────────── ISO/IEC 30190 Constants ─────────────────────────

INNER_RADIUS_MM = 24.0
OUTER_RADIUS_MM = 58.0
DISC_RIM_MM = 60.0
HUB_HOLE_RADIUS_MM = 7.5
CLAMP_RING_OUTER_MM = 16.5

TRACK_PITCH_UM = 0.32
CHANNEL_BIT_LENGTH_NM = 74.5
TRACK_PITCH_MM = TRACK_PITCH_UM / 1000.0
SPIRAL_B_MM = TRACK_PITCH_MM / (2.0 * math.pi)
CHANNEL_BIT_LENGTH_MM = CHANNEL_BIT_LENGTH_NM * 1e-6

BYTES_PER_SECTOR = 2048
DATA_FRAME_BYTES = 2052
SECTORS_PER_CLUSTER = 32
PAYLOAD_BYTES_PER_CLUSTER = BYTES_PER_SECTOR * SECTORS_PER_CLUSTER  # 65,536

SECTORS_PER_LAYER = 12_219_392
CLUSTERS_PER_LAYER = SECTORS_PER_LAYER // SECTORS_PER_CLUSTER  # 381,856
FORMATTED_SPARE_SECTORS = 11_826_176  # Default BD-R capacity with 256+512 MiB spare areas
FIRST_LAYER0_PSN = 0x0010_0000

RECORDING_FRAMES_PER_RUB = 496
FRAME_SYNC_CHANNEL_BITS = 30
FRAME_DATA_CHANNEL_BITS = 1902
CHANNEL_BITS_PER_FRAME = 1932
RUN_IN_CHANNEL_BITS = 2760
RUN_OUT_CHANNEL_BITS = 1104
GUARD3_CHANNEL_BITS = 540
CHANNEL_BITS_PER_RUB = 962_136

# Long-distance code interleave: the drive does not write a cluster's bytes in file order. Each run of 216 bytes of
# the data frames (2048 user + 4 EDC bytes per sector) is one codeword l, whose byte n goes to recording frame
# 2n + l % 2, column (l // 2 - 3n) % 152. The frames after those 432 hold parity, which follows from the data.
LDC_DATA_BYTES = 216
LDC_COLUMNS = 152
LDC_DATA_FRAMES = 2 * LDC_DATA_BYTES
FRAME_RUNS = 4  # burst-indicator bytes split the 152 columns of a frame into 4 runs of 38

FRAME_DATA_BITS = (FRAME_DATA_CHANNEL_BITS * 2) // 3  # 1268
FRAME_PAYLOAD_BITS = 1240
DC_CONTROL_BITS_PER_FRAME = 28
DC_FIRST_BLOCK_BITS = 25
DC_BLOCK_BITS = 45

POLYCARBONATE_N = 1.6
BD_COVER_LAYER_UM = 100.0
BD_LASER_NM = 405.0
BD_ONE_X_KBS = 4496.0
DVD_ONE_X_KBS = 1385.0
DVD_TRACK_PITCH_UM = 0.74

CLUSTER_TRACK_LENGTH_MM = CHANNEL_BITS_PER_RUB * CHANNEL_BIT_LENGTH_MM
SECTOR_TRACK_LENGTH_MM = CLUSTER_TRACK_LENGTH_MM / SECTORS_PER_CLUSTER

# ISO-9660 layout constants (matches ISO-9660 & blosmo/holodisc)
PVD_LBA = 16
TERMINATOR_LBA = 17
L_PATH_LBA = 18
M_PATH_LBA = 19
ROOT_DIR_LBA = 20
DATA_START_LBA = 32
MAX_FILE_SECTORS = 65_535 * SECTORS_PER_CLUSTER

# Built-in BD presets: the burn-verified per-stock calibrations that holodisc (core/optical/bdStock.ts) and the
# DiscImageStudio community (Discussions, "dis-github" calibrations) ship. A Blu-ray disc's sector positions follow its
# pre-grooved wobble addresses, so the inner/outer radius of a stock (its media ID) is the same in every drive. Each is
# a radius pair over a full layer: the encoder solves the pitch from them (pitch_from_radii), with DiscImageStudio's
# cubic pitch profile when the stock has one. `media_ids` pick the preset by itself for a disc of that stock.


def _bd_stock(pid: str, name: str, inner: float, outer: float, media_ids: tuple[str, ...], source: str,
              coeffs: tuple[float, float, float] = (0.0, 0.0, 0.0), note: str = "") -> dict[str, Any]:
    return {
        "id": pid,
        "name": name,
        "media_type": "bdr",
        "r_inner_mm": inner,
        "r_outer_mm": outer,
        "diam_mm": 120.0,
        "track_pitch_um": 0.32,  # replaced by the solved pitch in load_bdr_preset_geometry
        "channel_bit_length_nm": 74.5,
        "total_sectors": SECTORS_PER_LAYER,
        "shear_trim_deg": 0.0,
        "pitch_from_radii": True,
        "pitch_linear": coeffs[0],
        "pitch_quadratic": coeffs[1],
        "pitch_cubic": coeffs[2],
        "media_ids": list(media_ids),
        "source": source,
        "note": note,
        "custom": False,
        "scope": "builtin",
        "batch_ids": [],
    }


BUILTIN_BDR_PRESETS: list[dict[str, Any]] = [
    _bd_stock("bdr-25-htl", "BD-R 25GB standard (24-58 mm, unknown stock)", 24.0, 58.0, (),
              "holodisc bdStock 'standard': the nominal Blu-ray layer, for a stock with no measured preset"),
    _bd_stock("bdr-25-cmcmag-ba5", "BD-R 25GB CMC MAG BA5", 23.986982, 57.9879, ("CMCMAG BA5",),
              "holodisc bdStock cmcmagBA5 (burn-verified)"),
    _bd_stock("bdr-25-verbatim-htl", "BD-R 25GB Verbatim VERBAT IMf (64099 / 64293)", 23.987042157339335,
              57.987960341783236, ("VERBAT IMF",), "holodisc bdStock verbatimHTL = DiscImageStudio Verbatim 64099/64293"),
    _bd_stock("bdr-25-verbatim-mkm", "BD-R 25GB Verbatim MKM 003", 23.962489434873689, 57.932193309676293, ("MKM 003",),
              "holodisc bdStock verbatimMKM (burn-verified)"),
    _bd_stock("bdr-25-ritek-htl", "BD-R 25GB Ritek / Maxell RITEK BR3", 23.988051132988176, 58.02240348485193,
              ("RITEK BR3",), "holodisc bdStock ritekHTL = DiscImageStudio Ritek 10x"),
    _bd_stock("bdr-25-verbatim-ime-bx6a031", "BD-R 25GB Verbatim VERBAT IMe (hub MK-BX6A031 S-0824 only)", 23.985465,
              57.972866, (), "holodisc bdStock verbatIMeBX6A031",
              note="VERBAT IMe covers several stocks: use this only when the hub code reads MK-BX6A031 S-0824."),
    _bd_stock("bdre-25-cmcmag-cn2", "BD-RE 25GB Verbatim CMC MAG CN2", 23.987214600876946, 57.9887780554598,
              ("CMCMAG CN2",), "DiscImageStudio community calibration D210-1 (Discussions #210, burn-verified)",
              coeffs=(5.353557479261097e-06, -1.2601632295120012e-05, 8.143890308263768e-06),
              note="Format the BD-RE without spare areas (full 12,219,392-sector layer), or the picture is not visible."),
]


def normalized_bd_media_id(raw: Optional[str]) -> str:
    """A BD media ID as holodisc matches it: upper case, 'CMC MAG' joined, a trailing numeric revision dropped
    ('CMCMAG-BA5-000' and 'CMCMAG/BA5' are both 'CMCMAG BA5'; 'MKM-003' stays 'MKM 003')."""
    parts = [x for x in re.split(r"[-_/\s]+", (raw or "").strip().upper()) if x]
    if parts[:2] == ["CMC", "MAG"]:
        parts[:2] = ["CMCMAG"]
    if len(parts) == 3 and parts[2].isdigit():
        parts.pop()
    return " ".join(parts)


def builtin_bd_preset_for_media_id(media_id: Optional[str]) -> Optional[str]:
    """The id of the built-in, burn-verified preset of a BD stock, by its media ID, or None for an unknown stock."""
    key = normalized_bd_media_id(media_id)
    if not key:
        return None
    for p in BUILTIN_BDR_PRESETS:
        if key in p["media_ids"]:
            return str(p["id"])
    return None


BUILTIN_BDR_PRESET_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in BUILTIN_BDR_PRESETS}


def _file_bd_entry(preset_id: str, presets_dir: Optional[Path]) -> Optional[dict[str, Any]]:
    try:
        from preset_files import file_entry
    except ImportError:
        from app.preset_files import file_entry
    return file_entry(preset_id, presets_dir, "bdr")


def _builtin_preset_ids() -> set[str]:
    try:
        from media_kinds import builtin_preset_ids
    except ImportError:
        from app.media_kinds import builtin_preset_ids
    return builtin_preset_ids()


def is_bdr_preset(preset_id: str, presets_dir: Optional[Path] = None) -> bool:
    """Return True if preset_id refers to a Blu-ray BD-R preset (built-in or custom JSON)."""
    pid = (preset_id or "").strip().lower()
    if not pid:
        return False
    if pid in BUILTIN_BDR_PRESET_MAP or pid.startswith("bdr-") or "bluray" in pid or "blu-ray" in pid or "bd-r" in pid:
        return True
    if pid.startswith("file:") and _file_bd_entry(preset_id, presets_dir) is not None:
        return True  # an entry of a schema-4 file's bluRayPresets
    if presets_dir and presets_dir.exists() and pid not in _builtin_preset_ids():
        cand = presets_dir / f"{preset_id}.json"
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                mt = str(data.get("mediaType") or data.get("media_type") or data.get("format") or "").lower()
                if mt in ("bdr", "bd-r", "bluray", "blu-ray"):
                    return True
                pitch = data.get("trackPitchUm") or data.get("track_pitch_um")
                if pitch is not None and float(pitch) < 0.5:
                    return True
                sectors = data.get("totalSectors") or data.get("total_sectors") or data.get("sectors")
                if sectors is not None and int(sectors) > 6_000_000:
                    return True
            except Exception:
                pass
    return False


def list_flat_bdr_presets(presets_dir: Optional[Path]) -> list[dict[str, Any]]:
    """The flat BD-R preset files in `presets_dir` (what a BD-R calibration saves): id (the file name), name, pitch, sectors.
    `holostudio3d presets` does not list these."""
    found: list[dict[str, Any]] = []
    if not presets_dir or not presets_dir.is_dir():
        return found
    for path in sorted(presets_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        mt = str(data.get("mediaType") or data.get("media_type") or data.get("format") or "").lower()
        if mt not in ("bdr", "bd-r", "bluray", "blu-ray"):
            continue
        try:
            pitch = float(data.get("trackPitchUm") or data.get("track_pitch_um") or TRACK_PITCH_UM)
            sectors = int(data.get("totalSectors") or data.get("total_sectors") or SECTORS_PER_LAYER)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(pitch):
            continue
        found.append({"id": path.stem, "name": str(data.get("name") or path.stem), "track_pitch_um": pitch, "total_sectors": sectors})
    return found


def load_bdr_preset_geometry(preset_id: str, presets_dir: Optional[Path] = None) -> dict[str, Any]:
    """Load BD-R physical geometry parameters for a built-in or custom JSON preset."""
    pid = (preset_id or "bdr-25-htl").strip()
    base = dict(BUILTIN_BDR_PRESET_MAP.get(pid.lower(), BUILTIN_BDR_PRESETS[0]))
    data: Optional[dict[str, Any]] = _file_bd_entry(pid, presets_dir)
    if data is None and pid.startswith("file:"):
        raise ValueError(f"Unknown BD-R preset '{pid}': its file or entry is gone.")
    if data is None and presets_dir and presets_dir.exists() and "/" not in pid and not pid.startswith(".") \
            and pid.lower() not in _builtin_preset_ids():
        cand = presets_dir / f"{pid}.json"
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                data = None
    if isinstance(data, dict):
        try:
            if data.get("innerRadiusMm") is not None:
                base["r_inner_mm"] = float(data["innerRadiusMm"])
            if data.get("outerRadiusMm") is not None:
                base["r_outer_mm"] = float(data["outerRadiusMm"])
            if data.get("trackPitchUm") is not None:
                base["track_pitch_um"] = float(data["trackPitchUm"])
            if data.get("channelBitLengthNm") is not None:
                base["channel_bit_length_nm"] = float(data["channelBitLengthNm"])
            if data.get("totalSectors") is not None:
                base["total_sectors"] = int(data["totalSectors"])
            if data.get("shearTrimDeg") is not None:
                base["shear_trim_deg"] = float(data["shearTrimDeg"])
            for src, dst in (("pitchLinear", "pitch_linear"), ("pitchQuadratic", "pitch_quadratic"), ("pitchCubic", "pitch_cubic")):
                if data.get(src) is not None:
                    base[dst] = float(data[src])
            # DiscImageStudio / holodisc presets are inner radius, outer radius and sector count (and an optional cubic
            # pitch profile): the pitch is solved from them. A stated trackPitchUm is used only with pitchFromRadii: false,
            # because the default preset this starts from already solves the pitch from the radii.
            if data.get("pitchFromRadii") is not None:
                base["pitch_from_radii"] = bool(data["pitchFromRadii"])
            elif data.get("trackPitchUm") is None and data.get("outerRadiusMm") is not None:
                base["pitch_from_radii"] = True
        except Exception:
            pass
    if base.get("pitch_from_radii"):
        base["track_pitch_um"] = pitch_from_radii_um(base["r_inner_mm"], base["r_outer_mm"], int(base["total_sectors"]),
                                                     float(base.get("channel_bit_length_nm", CHANNEL_BIT_LENGTH_NM)))
    return base


# ───────────────────────── ISO/IEC 30190 EDC ─────────────────────────

EDC_POLY = 0x80000011


def _build_edc_table() -> list[int]:
    table: list[int] = [0] * 256
    for i in range(256):
        crc = (i << 24) & 0xFFFFFFFF
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ EDC_POLY) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
        table[i] = crc
    return table


_EDC_TABLE = _build_edc_table()


def compute_bluray_edc(sector2048: bytes | bytearray | memoryview) -> bytes:
    """CRC-32 (poly 0x80000011, MSB-first, init 0, xorout 0) as 4 big-endian bytes."""
    crc = 0
    tbl = _EDC_TABLE
    for b in sector2048:
        crc = (((crc << 8) & 0xFFFFFFFF) ^ tbl[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
    return struct.pack(">I", crc)


def compute_bluray_edc_bitwise(data: bytes | bytearray | memoryview) -> int:
    """Bit-serial reference CRC-32 (used by tests to verify the lookup table)."""
    crc = 0
    for byte in data:
        for bit in range(7, -1, -1):
            in_bit = (byte >> bit) & 1
            top = (crc >> 31) & 1
            crc = (crc << 1) & 0xFFFFFFFF
            if top ^ in_bit:
                crc ^= EDC_POLY
    return crc & 0xFFFFFFFF


# ───────────────────────── ISO/IEC 30190 §13.4 Scrambler ─────────────────────────


def scrambler_step(state: int) -> int:
    """One LFSR shift: x^16 + x^15 + x^13 + x^4 feedback taps (bits 15, 14, 12, 3)."""
    fb = ((state >> 15) ^ (state >> 14) ^ (state >> 12) ^ (state >> 3)) & 1
    return ((state << 1) | fb) & 0xFFFF


def scrambler_seed(psn: int) -> int:
    """ISO/IEC 30190 §13.4 LFSR seed from Physical Sector Number."""
    return 0x8000 | ((psn >> 5) & 0x7FFF)


def _build_step8_tables() -> tuple[list[int], list[int]]:
    hi = [0] * 256
    lo = [0] * 256
    for i in range(256):
        s_hi = i << 8
        s_lo = i
        for _ in range(8):
            s_hi = scrambler_step(s_hi)
            s_lo = scrambler_step(s_lo)
        hi[i] = s_hi
        lo[i] = s_lo
    return hi, lo


_STEP8_HI, _STEP8_LO = _build_step8_tables()
_SECTOR_KEY_CACHE: dict[int, np.ndarray] = {}


def _build_sector_key_np(seed: int) -> np.ndarray:
    """Generate the 2052-byte scrambler keystream for a 16-bit seed."""
    key = bytearray(DATA_FRAME_BYTES)
    state = seed
    hi = _STEP8_HI
    lo = _STEP8_LO
    for i in range(DATA_FRAME_BYTES):
        key[i] = state & 0xFF
        state = hi[state >> 8] ^ lo[state & 0xFF]
    return np.frombuffer(bytes(key), dtype=np.uint8)


# Precompute 16-bit LFSR linearity basis for ultra-fast batch cluster keystream generation!
# Since the LFSR is linear over GF(2), key[i] = XOR_{b=0..15} (seed_bit_b ? BASIS[b, i] : 0).
# That means generating keystreams for 128 clusters at once is a single GF(2) matmul!
def _build_lfsr_basis() -> np.ndarray:
    basis = np.zeros((16, BYTES_PER_SECTOR), dtype=np.uint8)
    for b in range(16):
        state = 1 << b
        row = bytearray(BYTES_PER_SECTOR)
        for i in range(BYTES_PER_SECTOR):
            row[i] = state & 0xFF
            state = _STEP8_HI[state >> 8] ^ _STEP8_LO[state & 0xFF]
        basis[b] = np.frombuffer(row, dtype=np.uint8)
    return basis


_LFSR_BASIS_2048: Optional[np.ndarray] = None


def _get_lfsr_basis() -> np.ndarray:
    global _LFSR_BASIS_2048
    if _LFSR_BASIS_2048 is None:
        _LFSR_BASIS_2048 = _build_lfsr_basis()
    return _LFSR_BASIS_2048


def batch_cluster_keystreams_2048(psn_starts: np.ndarray) -> np.ndarray:
    """Compute (N, 2048) uint8 scrambler keystreams for N clusters via GF(2) basis.

    Because ISO/IEC 30190 §13.4 seeds with ``0x8000 | ((psn >> 5) & 0x7FFF)`` and
    resets the LFSR at byte 0 of every data frame, all 32 sectors in cluster c
    share the exact same 2048-byte user-data mask!
    """
    basis = _get_lfsr_basis()  # (16, 2048)
    seeds = (0x8000 | ((psn_starts.astype(np.uint32) >> 5) & 0x7FFF)).astype(np.uint16)
    # Build (N, 2048) starting from bit 15 (always 1 because of 0x8000)
    out = np.broadcast_to(basis[15], (len(seeds), BYTES_PER_SECTOR)).copy()
    for bit in range(15):
        mask = (seeds & (1 << bit)) != 0
        if np.any(mask):
            out[mask] ^= basis[bit]
    return out


def sector_keystream(psn: int, byte_count: int = DATA_FRAME_BYTES) -> bytes:
    """ISO/IEC 30190 §13.4 data-frame scrambler mask for ``psn``."""
    n = max(0, int(byte_count))
    seed = scrambler_seed(psn)
    if n <= DATA_FRAME_BYTES:
        cached = _SECTOR_KEY_CACHE.get(seed)
        if cached is None:
            if len(_SECTOR_KEY_CACHE) > 2048:
                _SECTOR_KEY_CACHE.clear()
            cached = _build_sector_key_np(seed)
            _SECTOR_KEY_CACHE[seed] = cached
        return cached[:n].tobytes()
    out = bytearray(n)
    state = seed
    for i in range(n):
        out[i] = state & 0xFF
        state = _STEP8_HI[state >> 8] ^ _STEP8_LO[state & 0xFF]
    return bytes(out)


def scrambler_keystream_bitwise(psn: int, byte_count: int) -> bytes:
    """Bit-serial reference keystream (used to verify fast lookup & GF(2) paths)."""
    state = scrambler_seed(psn)
    out = bytearray(byte_count)
    for i in range(byte_count):
        out[i] = state & 0xFF
        for _ in range(8):
            state = scrambler_step(state)
    return bytes(out)


def build_data_frame(payload2048: bytes | bytearray) -> bytes:
    """Build 2052-byte data frame (2048 user payload + 4-byte CRC-32 EDC)."""
    if len(payload2048) != BYTES_PER_SECTOR:
        raise ValueError(f"Expected {BYTES_PER_SECTOR} bytes, got {len(payload2048)}")
    return bytes(payload2048) + compute_bluray_edc(payload2048)


def apply_scrambler(data_frame: bytes | bytearray, psn: int) -> bytes:
    """XOR a data frame (up to 2052 bytes) with the PSN keystream."""
    key = sector_keystream(psn, len(data_frame))
    a = np.frombuffer(data_frame, dtype=np.uint8)
    k = np.frombuffer(key, dtype=np.uint8)
    return np.bitwise_xor(a, k).tobytes()


def invert_sector_scrambler(target_scrambled2048: bytes | bytearray, psn: int) -> bytes:
    """Pre-invert the burner's hardware scrambler so ``target_scrambled2048`` appears on disc."""
    if len(target_scrambled2048) != BYTES_PER_SECTOR:
        raise ValueError(f"Expected {BYTES_PER_SECTOR} bytes, got {len(target_scrambled2048)}")
    return apply_scrambler(target_scrambled2048, psn)


def verify_inverted_sector(payload2048: bytes, target_scrambled2048: bytes, psn: int) -> dict[str, Any]:
    """Simulate the BD-R burner: append EDC + scramble and compare against target Q bytes."""
    frame = build_data_frame(payload2048)
    scrambled = apply_scrambler(frame, psn)
    ok = scrambled[:BYTES_PER_SECTOR] == bytes(target_scrambled2048)
    descrambled = apply_scrambler(scrambled, psn)
    edc_check = compute_bluray_edc(descrambled[:BYTES_PER_SECTOR])
    if edc_check != descrambled[BYTES_PER_SECTOR:]:
        ok = False
    return {"ok": ok, "edc": frame[BYTES_PER_SECTOR:], "scrambled": scrambled}


# ───────────────────────── 1-7PP Modulation & Q Carriers ─────────────────────────

PP17_TABLE: dict[str, str] = {
    "11": "*0*",
    "10": "001",
    "01": "010",
    "0011": "010100",
    "0010": "010000",
    "0001": "000100",
    "000011": "000100100",
    "000010": "000100000",
    "000001": "010100100",
    "000000": "010100000",
    "00001000": "000100100100",
    "00000000": "010100100100",
}
PP17_RMTR_DATA = "110111"
PP17_RMTR_CODE = "001000000"
PP17_TERMINATION: dict[str, str] = {"00": "010", "0000": "010100"}


@dataclass(frozen=True)
class BytePattern:
    id: str
    label: str
    bytes: tuple[int, ...]
    reference_dominant_run: int
    reference_density: float
    reference_metric: str
    role: str
    grating_um: float  # period and share of the mark power of its strongest grating, from scripts/bdr_carriers.py
    grating_share: float
    is_dark_field: bool = False


PRESET_BYTE_PATTERNS: tuple[BytePattern, ...] = (
    BytePattern(
        id="aa",
        label="0xAA (Max 3T · TIR Dark Field)",
        bytes=(0xAA,),
        reference_dominant_run=3,
        reference_density=0.854,
        reference_metric="3T cluster density",
        role="Max 3T — densest short-period carrier; jet-black TIR dark field",
        grating_um=0.446,
        grating_share=0.8,
        is_dark_field=True,
    ),
    BytePattern(
        id="779de779de",
        label="77 9D E7 79 DE (6×2T+3T · Near-Nyquist TIR)",
        bytes=(0x77, 0x9D, 0xE7, 0x79, 0xDE),
        reference_dominant_run=2,
        reference_density=0.4667,
        reference_metric="transition density",
        role="6×2T + 1×3T — sub-wavelength near-Nyquist TIR dark field",
        grating_um=0.32,
        grating_share=0.46,
        is_dark_field=True,
    ),
    BytePattern(
        id="0b72",
        label="0x0B 0x72 (Mixed Runs · Weak Grating)",
        bytes=(0x0B, 0x72),
        reference_dominant_run=2,
        reference_density=0.29,
        reference_metric="transition density",
        role="Mostly 2T marks with some long ones: no clear grating, its strongest line (0.32 µm) sends no light out",
        grating_um=0.324,
        grating_share=0.16,
    ),
    BytePattern(
        id="11",
        label="0x11 (Pure 6T · Clean Grating)",
        bytes=(0x11,),
        reference_dominant_run=6,
        reference_density=1.0 / 6.0,
        reference_metric="transition density",
        role="All 6T: clean single-period grating (0.91 µm), the default bright carrier",
        grating_um=0.912,
        grating_share=0.52,
    ),
    BytePattern(
        id="44",
        label="0x44 (6T · Same Angle as 0x11)",
        bytes=(0x44,),
        reference_dominant_run=6,
        reference_density=0.627,
        reference_metric="6T cluster density",
        role="6T: the same 0.91 µm grating as 0x11",
        grating_um=0.913,
        grating_share=0.52,
    ),
    BytePattern(
        id="09",
        label="0x09 (5T/7T · Same Angle as 0x11)",
        bytes=(0x09,),
        reference_dominant_run=6,
        reference_density=0.192,
        reference_metric="transition density",
        role="Uneven 5T/7T marks: the same 0.91 µm grating as 0x11",
        grating_um=0.908,
        grating_share=0.5,
    ),
    BytePattern(
        id="9e",
        label="0x9E (High-Density 2T · Accent)",
        bytes=(0x9E,),
        reference_dominant_run=2,
        reference_density=0.3861,
        reference_metric="transition density",
        role="Highest repeated single-byte transition density",
        grating_um=0.358,
        grating_share=0.65,
    ),
)

# The other views of a multi-view disc. Not in PRESET_BYTE_PATTERNS, which are the seven bands of the test disc.
VIEW_BYTE_PATTERNS: tuple[BytePattern, ...] = (
    BytePattern(
        id="4892",
        label="0x48 0x92 (Middle Angle · Multi-View)",
        bytes=(0x48, 0x92),
        reference_dominant_run=6,
        reference_density=0.21,
        reference_metric="transition density",
        role="0.72 µm grating for the middle view, computed and untested on a real disc",
        grating_um=0.722,
        grating_share=0.50,
    ),
    BytePattern(
        id="34",
        label="0x34 (Steep Angle · Multi-View)",
        bytes=(0x34,),
        reference_dominant_run=4,
        reference_density=0.25,
        reference_metric="transition density",
        role="0.59 µm grating for the steepest view, computed and untested on a real disc",
        grating_um=0.593,
        grating_share=0.62,
    ),
)

PRESET_PATTERN_MAP: dict[str, BytePattern] = {p.id: p for p in PRESET_BYTE_PATTERNS + VIEW_BYTE_PATTERNS}

# One carrier per view, shortest period (steepest angle) first. Longer periods than 0.91 um cannot be made with
# enough power (repeating bytes stay under a third), and a fourth period in between overlaps its neighbours.
BDR_VIEW_CARRIERS: tuple[str, ...] = ("34", "4892", "11")
BDR_MAX_VIEWS = len(BDR_VIEW_CARRIERS)
SAME_AS_11: tuple[str, ...] = ("11", "44", "09")  # one period, so only one of them fits in a disc's set
DARK_CARRIER_IDS: tuple[str, ...] = ("aa", "779de779de")
BDR_UNTESTED = "Several views or tilt images on BD-R are untested on a real disc: the carrier angles are only computed."


def bdr_view_limit_problem(n: int, what: str = "views") -> str:
    """Why a BD-R disc cannot have this many views (or tilt images); empty when it can."""
    if n <= BDR_MAX_VIEWS:
        return ""
    return (
        f"A BD-R disc can have at most {BDR_MAX_VIEWS} {what} (got {n}): only {BDR_MAX_VIEWS} carriers "
        f"send their light to clearly different angles. Use {BDR_MAX_VIEWS} or fewer, or a DVD preset."
    )


def bdr_view_carriers(n_views: int, carrier_id: str = "11") -> list[str]:
    """The carrier of each view, shortest period first. One view gets exactly the chosen carrier; several views get
    neighbouring periods, with the chosen carrier at its own place (or 0x11, when it has no usable grating)."""
    chosen = carrier_id if carrier_id in PRESET_PATTERN_MAP else "11"
    if n_views == 1:
        return [chosen]
    if problem := bdr_view_limit_problem(n_views):
        raise ValueError(problem)
    slots = [*BDR_VIEW_CARRIERS[:-1], chosen if chosen in SAME_AS_11 else "11"]
    if n_views == 2:
        return slots[:2] if chosen == "34" else slots[1:]
    return slots


def parse_hex_bytes(text: str) -> list[int]:
    cleaned = re.sub(r"[^0-9a-fA-F]", "", re.sub(r"0x", "", text.strip(), flags=re.IGNORECASE))
    if not cleaned or len(cleaned) % 2 != 0:
        raise ValueError(f'Invalid hex byte string: "{text}"')
    return [int(cleaned[i : i + 2], 16) for i in range(0, len(cleaned), 2)]


def bytes_to_bits(data: Sequence[int] | bytes | bytearray) -> list[int]:
    out: list[int] = []
    for byte in data:
        for b in range(7, -1, -1):
            out.append((byte >> b) & 1)
    return out


def repeat_bytes(pattern: Sequence[int], count: int) -> bytes:
    n = len(pattern)
    if n == 0:
        raise ValueError("Pattern must not be empty")
    raw = bytes(pattern)
    reps = (count + n - 1) // n
    return (raw * reps)[:count]


def _leading_zeros(code: str) -> int:
    idx = code.find("1")
    return len(code) if idx < 0 else idx


def _parse_17pp_word(bits_str: str, i: int, last_bit: int) -> tuple[str, str, bool]:
    remain = len(bits_str) - i
    if remain >= 8:
        w8 = bits_str[i : i + 8]
        if w8 in ("00001000", "00000000"):
            return w8, PP17_TABLE[w8], False
    if remain >= 2:
        w2 = bits_str[i : i + 2]
        if w2 != "00":
            if w2 == "11":
                return w2, ("000" if last_bit else "101"), False
            return w2, PP17_TABLE[w2], False
    if remain >= 4:
        w4 = bits_str[i : i + 4]
        if w4 != "0000":
            return w4, PP17_TABLE[w4], False
    if remain >= 6:
        w6 = bits_str[i : i + 6]
        return w6, PP17_TABLE[w6], False
    if remain >= 4:
        return "0000", PP17_TERMINATION["0000"], True
    return "00", PP17_TERMINATION["00"], True


def modulate_17pp_detailed(bits: Sequence[int] | str, initial_last_bit: int = 0) -> dict[str, Any]:
    """Rate-2:3 ISO/IEC 30190 1-7PP modulation with RMTR substitution & k<=7 guard."""
    if isinstance(bits, str):
        s = bits
    else:
        s = "".join("1" if b else "0" for b in bits)
    if len(s) % 2:
        s += "0"
    out_parts: list[str] = []
    last_bit = initial_last_bit & 1
    prev_code = ""
    i = 0
    rmtr = 0
    terminated = False
    n = len(s)
    while i < n:
        if prev_code.endswith("010") and (n - i) >= 6 and s[i : i + 6] == PP17_RMTR_DATA:
            if i + 6 < n:
                _, next_code, _ = _parse_17pp_word(s, i + 6, 0)
                ok_k = _leading_zeros(next_code) <= 1
            else:
                ok_k = True
            if ok_k:
                out_parts.append(PP17_RMTR_CODE)
                prev_code = PP17_RMTR_CODE
                last_bit = 0
                i += 6
                rmtr += 1
                continue
        data_w, code_w, is_term = _parse_17pp_word(s, i, last_bit)
        if is_term:
            terminated = True
        out_parts.append(code_w)
        last_bit = 1 if code_w.endswith("1") else 0
        prev_code = code_w
        i += len(data_w)
    ch_str = "".join(out_parts)
    return {
        "channel_bits": [1 if c == "1" else 0 for c in ch_str],
        "channel_str": ch_str,
        "rmtr_substitutions": rmtr,
        "terminated": terminated,
    }


def modulate_17pp(bits: Sequence[int] | str) -> list[int]:
    return modulate_17pp_detailed(bits)["channel_bits"]


def demodulate_17pp(channel_bits: Sequence[int] | str, data_length: int) -> list[int]:
    """Backtracking 1-7PP inverse decoder used to verify round-trip fidelity."""
    ch = channel_bits if isinstance(channel_bits, str) else "".join("1" if b else "0" for b in channel_bits)
    inverse = {code: data for data, code in PP17_TABLE.items() if code != "*0*"}
    n = len(ch) - (len(ch) % 3)
    failed: set[tuple[int, int, bool]] = set()

    def solve(i: int, last_bit: int, prev010: bool) -> Optional[list[str]]:
        if i >= n:
            return []
        key = (i, last_bit, prev010)
        if key in failed:
            return None
        cands: list[tuple[str, str]] = []
        if prev010 and ch[i : i + 9] == PP17_RMTR_CODE:
            cands.append((PP17_RMTR_CODE, PP17_RMTR_DATA))
        for length in (12, 9, 6, 3):
            code = ch[i : i + length]
            if len(code) != length:
                continue
            if length == 3 and code == ("000" if last_bit else "101"):
                cands.append((code, "11"))
            data = inverse.get(code)
            if data is not None:
                cands.append((code, data))
            if i + length >= n and code == PP17_TERMINATION["0000"]:
                cands.append((code, "0000"))
            if i + length >= n and code == PP17_TERMINATION["00"]:
                cands.append((code, "00"))
        for code, data in cands:
            rest = solve(i + len(code), 1 if code.endswith("1") else 0, code == "010")
            if rest is not None:
                return [data] + rest
        failed.add(key)
        return None

    words = solve(0, 0, False) or []
    joined = "".join(words)[:data_length]
    return [1 if c == "1" else 0 for c in joined]


def nrzi_digital_sum(channel_bits: Sequence[int], start_level: int = 0) -> tuple[int, int]:
    """Return (dsv, final_level) for NRZI waveform (+1 land / -1 pit)."""
    level = start_level & 1
    dsv = 0
    for b in channel_bits:
        if b:
            level ^= 1
        dsv += 1 if level else -1
    return dsv, level


def insert_dc_control(payload_bits: Sequence[int]) -> tuple[list[int], list[int]]:
    """Insert 28 DC-control bits per 1240-bit frame (after 25 bits, then every 45 bits)."""
    blocks: list[list[int]] = []
    i = 0
    in_frame = 0
    n = len(payload_bits)
    while i < n:
        sz = DC_FIRST_BLOCK_BITS if in_frame == 0 else DC_BLOCK_BITS
        blocks.append(list(payload_bits[i : i + sz]))
        i += sz
        in_frame = (in_frame + 1) % DC_CONTROL_BITS_PER_FRAME
    chosen: list[int] = []
    dc_bits: list[int] = []
    for b_idx, blk in enumerate(blocks):
        chosen.extend(blk)
        lookahead = blocks[b_idx + 1] if b_idx + 1 < len(blocks) else []
        best = 0
        best_score = 10**12
        for cand in (0, 1):
            trial = modulate_17pp(chosen + [cand] + lookahead)
            score = abs(nrzi_digital_sum(trial)[0])
            if score < best_score:
                best_score = score
                best = cand
        chosen.append(best)
        dc_bits.append(best)
    return chosen, dc_bits


def check_rll17(channel_bits: Sequence[int]) -> dict[str, Any]:
    """Strict RLL(1,7) compliance check (min run >= 2T, max consecutive zeros <= 7)."""
    min_run = 10**9
    max_zeros = 0
    zeros = 0
    seen_one = False
    for b in channel_bits:
        if b:
            if seen_one and (zeros + 1) < min_run:
                min_run = zeros + 1
            seen_one = True
            zeros = 0
        else:
            zeros += 1
            if zeros > max_zeros:
                max_zeros = zeros
    return {
        "ok": (min_run >= 2) and (max_zeros <= 7),
        "min_run": 0 if min_run == 10**9 else min_run,
        "max_zeros": max_zeros,
    }


def synthesize_waveform(channel_bits: Sequence[int], start_level: int = 0) -> dict[str, Any]:
    """NRZI differential synthesis & run-length histogram."""
    levels: list[int] = []
    transitions: list[int] = []
    level = start_level & 1
    ones = 0
    for idx, b in enumerate(channel_bits):
        if b:
            level ^= 1
            transitions.append(idx)
            ones += 1
        levels.append(level)
    run_lengths = [transitions[t] - transitions[t - 1] for t in range(1, len(transitions))]
    counts = [0] * 10
    for r in run_lengths:
        counts[min(r, 9)] += 1
    dominant_run = 0
    for t in range(2, 10):
        if counts[t] > counts[dominant_run]:
            dominant_run = t
    mean_run_t = (sum(run_lengths) / len(run_lengths)) if run_lengths else 0.0
    dsv, _ = nrzi_digital_sum(channel_bits, start_level)
    return {
        "channel_bits": channel_bits,
        "levels": levels,
        "transitions": transitions,
        "run_lengths": run_lengths,
        "histogram": {"counts": counts, "total": len(run_lengths)},
        "transition_density": (ones / len(channel_bits)) if channel_bits else 0.0,
        "dominant_run": dominant_run,
        "mean_run_t": mean_run_t,
        "dominant_period_um": (2.0 * dominant_run * CHANNEL_BIT_LENGTH_NM) / 1000.0,
        "dsv": dsv,
        "min_run": min(run_lengths) if run_lengths else 0,
        "max_run": max(run_lengths) if run_lengths else 0,
        "rll_ok": all(2 <= r <= 8 for r in run_lengths),
    }


def analyze_byte_pattern(pattern_bytes: Sequence[int], frames: int = 2, dc_control: bool = True) -> dict[str, Any]:
    """Model 1-7PP modulation, DC control, and NRZI waveform for a repeated Q byte carrier."""
    payload_bytes = math.ceil((frames * FRAME_PAYLOAD_BITS) / 8)
    bits = bytes_to_bits(repeat_bytes(pattern_bytes, payload_bytes))[: frames * FRAME_PAYLOAD_BITS]
    if dc_control:
        data_bits, dc_bits = insert_dc_control(bits)
    else:
        data_bits, dc_bits = bits, []
    mod = modulate_17pp_detailed(data_bits)
    wf = synthesize_waveform(mod["channel_bits"])
    return {
        "bytes": list(pattern_bytes),
        "waveform": wf,
        "dc_bits": dc_bits,
        "rmtr_substitutions": mod["rmtr_substitutions"],
    }


# ───────────────────────── TIR & Grating Optics ─────────────────────────


def classify_order(u_x: float, u_y: float, n: float = POLYCARBONATE_N) -> str:
    """Classify diffracted parallel wavevector |u_par|: escaping (<1), TIR waveguide (<n), or evanescent."""
    u = math.hypot(u_x, u_y)
    if u < 1.0:
        return "escaping"
    if u < n:
        return "tir_waveguide"
    return "evanescent"


def diffract_order(
    incident_u: tuple[float, float],
    lambda_um: float,
    radial_pitch_um: float,
    tangential_period_um: float,
    inter_track_slip_um: float,
    mr: int,
    mt: int,
    n: float = POLYCARBONATE_N,
) -> dict[str, Any]:
    fr = mr / radial_pitch_um - (mt * inter_track_slip_um) / (radial_pitch_um * tangential_period_um)
    ft = mt / tangential_period_um
    ux = incident_u[0] + lambda_um * fr
    uy = incident_u[1] + lambda_um * ft
    mag = math.hypot(ux, uy)
    cls = classify_order(ux, uy, n)
    return {
        "mr": mr,
        "mt": mt,
        "u": (ux, uy),
        "magnitude": mag,
        "class": cls,
        "polar_deg": math.degrees(math.asin(mag)) if mag < 1.0 else None,
        "internal_polar_deg": math.degrees(math.asin(mag / n)) if mag < n else None,
    }


def _cie_y(lambda_nm: float) -> float:
    def pg(x: float, mu: float, s1: float, s2: float) -> float:
        t = (x - mu) / (s1 if x < mu else s2)
        return math.exp(-0.5 * t * t)

    return 0.821 * pg(lambda_nm, 568.8, 46.9, 40.5) + 0.286 * pg(lambda_nm, 530.9, 16.3, 31.1)


def track_order_budget(pitch_um: float, n: float = POLYCARBONATE_N) -> dict[str, Any]:
    """Radial first-order glare vs. TIR trapping budget across 400-700 nm and 0-80 deg incidence."""
    escaping = 0.0
    trapped = 0.0
    evanescent = 0.0
    first_escape: Optional[int] = None
    lambdas = [400 + 5 * k for k in range(61)]
    for deg in range(0, 81, 2):
        ui = math.sin(math.radians(deg))
        cos_d = math.cos(math.radians(deg))
        for sign in (-1.0, 1.0):
            for nm in lambdas:
                order = diffract_order((sign * ui, 0.0), nm / 1000.0, pitch_um, 1.0, 0.0, 1, 0, n)
                w = cos_d * _cie_y(nm)
                if order["class"] == "escaping":
                    escaping += w
                    if first_escape is None:
                        first_escape = deg
                elif order["class"] == "tir_waveguide":
                    trapped += w
                else:
                    evanescent += w
    total = max(escaping + trapped + evanescent, 1e-12)
    return {
        "pitch_um": pitch_um,
        "escaping_fraction": escaping / total,
        "tir_fraction": trapped / total,
        "evanescent_fraction": evanescent / total,
        "first_escape_incidence_deg": first_escape,
    }


_CARRIER_SUMMARY_CACHE: Optional[dict[str, Any]] = None


def get_carrier_catalog() -> dict[str, Any]:
    """Return cached computed optical profiles of all BD-R 1-7PP carriers + BD vs DVD TIR budget."""
    global _CARRIER_SUMMARY_CACHE
    if _CARRIER_SUMMARY_CACHE is not None:
        return _CARRIER_SUMMARY_CACHE
    carriers: list[dict[str, Any]] = []
    for p in PRESET_PATTERN_MAP.values():
        res = analyze_byte_pattern(p.bytes, frames=1, dc_control=False)
        wf = res["waveform"]
        period_um = p.grating_um
        plus1 = diffract_order((0.0, 0.0), 0.55, TRACK_PITCH_UM, max(period_um, 0.01), 0.0, 0, 1)
        counts = wf["histogram"]["counts"]
        total_runs = max(1, wf["histogram"]["total"])
        purity = counts[wf["dominant_run"]] / total_runs
        # Estimate visible first-order escape (400-700 nm, normal incidence): escapes when lambda < period
        esc = min(1.0, max(0.0, (period_um * 1000.0 - 400.0) / 300.0))
        carriers.append({
            "id": p.id,
            "label": p.label,
            "hex": " ".join(f"{b:02X}" for b in p.bytes),
            "bytes": list(p.bytes),
            "dominant_run_t": wf["dominant_run"],
            "mean_run_t": round(wf["mean_run_t"], 3),
            "period_um": period_um,
            "grating_share": p.grating_share,
            "purity": round(purity, 4),
            "transition_density": round(wf["transition_density"], 4),
            "escaping_fraction": round(esc, 3),
            "tir_fraction": round(1.0 - esc, 3),
            "plus_one_deg_550nm": round(plus1["polar_deg"], 1) if plus1["polar_deg"] is not None else None,
            "order_class_550nm": plus1["class"],
            "is_dark_field": p.is_dark_field,
            "role": p.role,
        })
    bd_budget = track_order_budget(TRACK_PITCH_UM)
    dvd_budget = track_order_budget(DVD_TRACK_PITCH_UM)
    _CARRIER_SUMMARY_CACHE = {
        "carriers": carriers,
        "bright_default": "11",
        "dark_default": "aa",
        "multi_view": {
            "max_views": BDR_MAX_VIEWS,
            "carriers": list(BDR_VIEW_CARRIERS),
            "tested_on_disc": False,
            "note": BDR_UNTESTED,
        },
        "dark_options": list(DARK_CARRIER_IDS),
        "optics": {
            "bd": bd_budget,
            "dvd": dvd_budget,
            "glare_ratio": round(dvd_budget["escaping_fraction"] / max(bd_budget["escaping_fraction"], 1e-9), 2),
        },
    }
    return _CARRIER_SUMMARY_CACHE


# ───────────────────────── Archimedean Spiral Geometry ─────────────────────────


class BluRayTrackGeometry:
    """Archimedean spiral track geometry r(theta) = r0 + b*theta with Halley inversion."""

    def __init__(
        self,
        inner_radius_mm: float = INNER_RADIUS_MM,
        track_pitch_um: float = TRACK_PITCH_UM,
        channel_bit_length_nm: float = CHANNEL_BIT_LENGTH_NM,
        shear_trim_deg: float = 0.0,
    ) -> None:
        self.r0 = float(inner_radius_mm)
        self.pitch_mm = float(track_pitch_um) / 1000.0
        self.b = self.pitch_mm / (2.0 * math.pi)
        bit_mm = float(channel_bit_length_nm) * 1e-6
        self.cluster_length_mm = CHANNEL_BITS_PER_RUB * bit_mm
        self.sector_length_mm = self.cluster_length_mm / SECTORS_PER_CLUSTER
        self.shear_trim_rad = math.radians(float(shear_trim_deg))
        self._f0 = self._primitive(self.r0)

    def _primitive(self, r: float) -> float:
        b = self.b
        return (r * math.sqrt(r * r + b * b) + b * b * math.asinh(r / b)) / (2.0 * b)

    def arc_length_at_radius(self, radius_mm: float) -> float:
        return self._primitive(radius_mm) - self._f0

    def radius_at_arc(self, arc_mm: float) -> tuple[float, int]:
        b = self.b
        r = math.sqrt(self.r0 * self.r0 + (arc_mm * self.pitch_mm) / math.pi)
        iters = 0
        for iters in range(1, 9):
            f = self._primitive(r) - self._f0 - arc_mm
            root = math.sqrt(r * r + b * b)
            d1 = root / b
            d2 = r / (b * root)
            step = (2.0 * f * d1) / (2.0 * d1 * d1 - f * d2)
            r -= step
            if abs(step) < 1e-13:
                break
        return r, iters

    def radius_after_clusters(self, clusters: int) -> float:
        return self.radius_at_arc(clusters * self.cluster_length_mm)[0]

    def clusters_to_radius(self, radius_mm: float) -> int:
        if radius_mm <= self.r0:
            return 2
        return min(CLUSTERS_PER_LAYER, max(2, math.ceil(self.arc_length_at_radius(radius_mm) / self.cluster_length_mm)))

    def locate_sector(self, sector_offset: int) -> dict[str, Any]:
        arc_mm = sector_offset * self.sector_length_mm
        r, _ = self.radius_at_arc(arc_mm)
        spiral_angle = (r - self.r0) / self.b + self.shear_trim_rad
        two_pi = 2.0 * math.pi
        theta = spiral_angle % two_pi
        return {
            "psn": FIRST_LAYER0_PSN + sector_offset,
            "sector_offset": sector_offset,
            "cluster_index": sector_offset // SECTORS_PER_CLUSTER,
            "arc_mm": arc_mm,
            "radius_mm": r,
            "spiral_angle_rad": spiral_angle,
            "theta_rad": theta,
            "revolution": int(spiral_angle // two_pi),
        }

    def radius_and_theta_vectorized(self, arc_mm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Vectorized Halley-refined radius (mm) and wrapped theta (rad) for an array of arc lengths."""
        b = self.b
        r = np.sqrt(self.r0 * self.r0 + (arc_mm * self.pitch_mm) / math.pi)
        # One vectorized Newton/Halley refinement brings relative accuracy below 1e-13
        root = np.sqrt(r * r + b * b)
        prim = (r * root + (b * b) * np.arcsinh(r / b)) / (2.0 * b)
        f = prim - self._f0 - arc_mm
        d1 = root / b
        r = r - f / d1
        spiral_angle = (r - self.r0) / b + self.shear_trim_rad
        theta = np.mod(spiral_angle, 2.0 * math.pi)
        return r, theta


def _spiral_primitive(r: float, b: float) -> float:
    return (r * math.sqrt(r * r + b * b) + b * b * math.asinh(r / b)) / (2.0 * b)


def pitch_from_radii_um(inner_radius_mm: float, outer_radius_mm: float, total_sectors: int,
                        channel_bit_length_nm: float = CHANNEL_BIT_LENGTH_NM) -> float:
    """The constant track pitch (µm) that puts `total_sectors` between the two radii: DiscImageStudio's BD-R model
    (BluRayTrackGeometry: track length = sectors / 32 recording units of 962,136 channel bits, run-in/out included)."""
    track_mm = total_sectors / SECTORS_PER_CLUSTER * CHANNEL_BITS_PER_RUB * channel_bit_length_nm * 1e-6
    lo, hi = 1e-15, 1.0
    for _ in range(200):
        b = (lo + hi) / 2.0
        if _spiral_primitive(outer_radius_mm, b) - _spiral_primitive(inner_radius_mm, b) > track_mm:
            lo = b
        else:
            hi = b
    return 2.0 * math.pi * (lo + hi) / 2.0 * 1000.0


class BluRayCubicPitchGeometry:
    """DiscImageStudio's variable-pitch spiral (DvdTrackGeometry with pitch coefficients), for BD presets that carry
    pitchLinear/Quadratic/Cubic: the radial growth per radian is b0 * (1 + c1*x + c2*x^2 + c3*x^3) with
    x = (r - r_inner) / (r_outer - r_inner), and b0 is solved so the track between the two radii is exactly
    `total_sectors` long. Same interface as BluRayTrackGeometry (what the encoders use)."""

    _N = 32768  # radial table intervals (~1 µm each): Hermite interpolation error is far below 1e-9 rad
    _GL_X = np.array([0.1834346424956498, 0.5255324099163290, 0.7966664774136267, 0.9602898564975363])
    _GL_W = np.array([0.3626837833783620, 0.3137066458778873, 0.2223810344533745, 0.1012285362903763])

    def __init__(self, inner_radius_mm: float, outer_radius_mm: float, total_sectors: int,
                 pitch_linear: float = 0.0, pitch_quadratic: float = 0.0, pitch_cubic: float = 0.0,
                 channel_bit_length_nm: float = CHANNEL_BIT_LENGTH_NM, shear_trim_deg: float = 0.0) -> None:
        self.r0 = float(inner_radius_mm)
        self.r1 = float(outer_radius_mm)
        self.coeffs = (float(pitch_linear), float(pitch_quadratic), float(pitch_cubic))
        x = np.linspace(0.0, 1.0, 1001)
        if np.any(self._shape_x(x) <= 0):
            raise ValueError("pitch coefficients: 1 + c1*x + c2*x^2 + c3*x^3 must stay positive")
        bit_mm = float(channel_bit_length_nm) * 1e-6
        self.cluster_length_mm = CHANNEL_BITS_PER_RUB * bit_mm
        self.sector_length_mm = self.cluster_length_mm / SECTORS_PER_CLUSTER
        self.track_length_mm = int(total_sectors) / SECTORS_PER_CLUSTER * self.cluster_length_mm
        self.shear_trim_rad = math.radians(float(shear_trim_deg))
        self._radii = np.linspace(self.r0, self.r1, self._N + 1)
        k = self._solve_inverse_growth()
        self._k = k
        self.b = 1.0 / k  # radial growth per radian at the inner edge
        self.pitch_mm = 2.0 * math.pi * self.b
        da, ds = self._segment_integrals(k)
        self._theta = np.concatenate([[0.0], np.cumsum(da)])
        arc = np.concatenate([[0.0], np.cumsum(ds)])
        self._arc = arc * (self.track_length_mm / arc[-1])  # remove the last rounding bits: the track ends at r1
        self._arc_scale = self.track_length_mm / arc[-1]
        self.total_angle_rad = float(self._theta[-1])

    def _shape_x(self, x: np.ndarray) -> np.ndarray:
        c1, c2, c3 = self.coeffs
        return 1.0 + x * (c1 + x * (c2 + x * c3))

    def _shape(self, r: np.ndarray) -> np.ndarray:
        return self._shape_x((r - self.r0) / (self.r1 - self.r0))

    def _dtheta_dr(self, r: np.ndarray, k: float) -> np.ndarray:
        return k / self._shape(r)

    def _dsdr(self, r: np.ndarray, k: float) -> np.ndarray:
        return np.hypot(1.0, r * k / self._shape(r))

    def _segment_integrals(self, k: float) -> tuple[np.ndarray, np.ndarray]:
        a, bnd = self._radii[:-1], self._radii[1:]
        mid, half = (a + bnd) / 2.0, (bnd - a) / 2.0
        da = np.zeros_like(mid)
        ds = np.zeros_like(mid)
        for xg, wg in zip(self._GL_X, self._GL_W):
            for sgn in (-1.0, 1.0):
                r = mid + sgn * half * xg
                da += wg * self._dtheta_dr(r, k)
                ds += wg * self._dsdr(r, k)
        return da * half, ds * half

    def _solve_inverse_growth(self) -> float:
        lo, hi = 0.0, 1.0
        while self._segment_integrals(hi)[1].sum() < self.track_length_mm:
            hi *= 2.0
        for _ in range(200):
            mid = (lo + hi) / 2.0
            if self._segment_integrals(mid)[1].sum() > self.track_length_mm:
                hi = mid
            else:
                lo = mid
            if hi - lo <= hi * 1e-16:
                break
        return (lo + hi) / 2.0

    def _locate(self, arc_mm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Radius and unwrapped spiral angle (before shear) at arc lengths, by cubic Hermite inversion of the table."""
        s = np.clip(np.asarray(arc_mm, dtype=np.float64), 0.0, self.track_length_mm)
        i = np.clip(np.searchsorted(self._arc, s, side="right") - 1, 0, self._N - 1)
        ra, rb = self._radii[i], self._radii[i + 1]
        h = rb - ra
        s0, s1 = self._arc[i], self._arc[i + 1]
        d0 = self._dsdr(ra, self._k) * self._arc_scale * h
        d1 = self._dsdr(rb, self._k) * self._arc_scale * h
        t = np.where(s1 > s0, (s - s0) / np.where(s1 > s0, s1 - s0, 1.0), 0.0)
        for _ in range(4):  # Newton on the Hermite arc polynomial
            t2, t3 = t * t, t * t * t
            f = (2 * t3 - 3 * t2 + 1) * s0 + (t3 - 2 * t2 + t) * d0 + (-2 * t3 + 3 * t2) * s1 + (t3 - t2) * d1 - s
            df = (6 * t2 - 6 * t) * s0 + (3 * t2 - 4 * t + 1) * d0 + (-6 * t2 + 6 * t) * s1 + (3 * t2 - 2 * t) * d1
            t = np.clip(t - f / df, 0.0, 1.0)
        a0, a1 = self._theta[i], self._theta[i + 1]
        e0 = self._dtheta_dr(ra, self._k) * h
        e1 = self._dtheta_dr(rb, self._k) * h
        t2, t3 = t * t, t * t * t
        theta = (2 * t3 - 3 * t2 + 1) * a0 + (t3 - 2 * t2 + t) * e0 + (-2 * t3 + 3 * t2) * a1 + (t3 - t2) * e1
        return ra + h * t, theta

    def arc_length_at_radius(self, radius_mm: float) -> float:
        r = min(max(float(radius_mm), self.r0), self.r1)
        i = int(min(max(np.searchsorted(self._radii, r, side="right") - 1, 0), self._N - 1))
        ra, rb = self._radii[i], self._radii[i + 1]
        h = rb - ra
        t = (r - ra) / h
        s0, s1 = self._arc[i], self._arc[i + 1]
        d0 = float(self._dsdr(np.array(ra), self._k)) * self._arc_scale * h
        d1 = float(self._dsdr(np.array(rb), self._k)) * self._arc_scale * h
        t2, t3 = t * t, t * t * t
        return float((2 * t3 - 3 * t2 + 1) * s0 + (t3 - 2 * t2 + t) * d0 + (-2 * t3 + 3 * t2) * s1 + (t3 - t2) * d1)

    def radius_at_arc(self, arc_mm: float) -> tuple[float, int]:
        r, _ = self._locate(np.array([arc_mm]))
        return float(r[0]), 4

    def radius_after_clusters(self, clusters: int) -> float:
        return self.radius_at_arc(clusters * self.cluster_length_mm)[0]

    def clusters_to_radius(self, radius_mm: float) -> int:
        if radius_mm <= self.r0:
            return 2
        return min(CLUSTERS_PER_LAYER, max(2, math.ceil(self.arc_length_at_radius(radius_mm) / self.cluster_length_mm)))

    def locate_sector(self, sector_offset: int) -> dict[str, Any]:
        arc_mm = sector_offset * self.sector_length_mm
        r, ang = self._locate(np.array([arc_mm]))
        spiral_angle = float(ang[0]) + self.shear_trim_rad
        two_pi = 2.0 * math.pi
        return {
            "psn": FIRST_LAYER0_PSN + sector_offset,
            "sector_offset": sector_offset,
            "cluster_index": sector_offset // SECTORS_PER_CLUSTER,
            "arc_mm": arc_mm,
            "radius_mm": float(r[0]),
            "spiral_angle_rad": spiral_angle,
            "theta_rad": spiral_angle % two_pi,
            "revolution": int(spiral_angle // two_pi),
        }

    def radius_and_theta_vectorized(self, arc_mm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        r, ang = self._locate(arc_mm)
        return r, np.mod(ang + self.shear_trim_rad, 2.0 * math.pi)


def _radii_geometry(r0: float, r1: float, sectors: int, coeffs: Sequence[float], bit_nm: float) -> Any:
    if any(coeffs):
        return BluRayCubicPitchGeometry(r0, r1, sectors, *coeffs, channel_bit_length_nm=bit_nm)
    return BluRayTrackGeometry(inner_radius_mm=r0, track_pitch_um=pitch_from_radii_um(r0, r1, sectors, bit_nm),
                               channel_bit_length_nm=bit_nm)


def _turned_between(geom: Any, arc_a: float, arc_b: float) -> float:
    """Spiral angle (rad, unwrapped) the track turns between two arc lengths."""
    if isinstance(geom, BluRayCubicPitchGeometry):
        _, ang = geom._locate(np.array([arc_a, arc_b]))
        return float(ang[1] - ang[0])
    return (geom.radius_at_arc(arc_b)[0] - geom.radius_at_arc(arc_a)[0]) / geom.b


MAX_SHEAR_TRIM_DEG = 60.0


def track_geometry(pgeom: dict[str, Any]) -> Any:
    """The track geometry of a loaded BD preset (load_bdr_preset_geometry). A preset is its inner and outer radius
    over its sector count (DiscImageStudio's and holodisc's model): the pitch is solved from them, with the cubic pitch
    profile when it has one. A preset that states a pitch instead (an older measured one) gives its outer radius
    from that pitch. The shear trim is holodisc's: it moves the outer radius by a few µm so that a radial line
    between 35 and 45 mm leans by `shear_trim_deg` (the angle a spoke on holodisc's drive test disc shows straight)."""
    shear = float(pgeom.get("shear_trim_deg", 0.0) or 0.0)
    if not math.isfinite(shear) or abs(shear) > MAX_SHEAR_TRIM_DEG:
        raise ValueError(f"BD shear trim must be within ±{MAX_SHEAR_TRIM_DEG:g}°")
    bit_nm = float(pgeom.get("channel_bit_length_nm", CHANNEL_BIT_LENGTH_NM))
    sectors = int(pgeom.get("total_sectors") or SECTORS_PER_LAYER)
    r0 = float(pgeom["r_inner_mm"])
    coeffs = [float(pgeom.get(k, 0.0) or 0.0) for k in ("pitch_linear", "pitch_quadratic", "pitch_cubic")]
    if pgeom.get("pitch_from_radii"):
        r1 = float(pgeom["r_outer_mm"])
    else:
        coeffs = [0.0, 0.0, 0.0]
        stated = BluRayTrackGeometry(inner_radius_mm=r0, track_pitch_um=float(pgeom["track_pitch_um"]), channel_bit_length_nm=bit_nm)
        r1 = stated.radius_at_arc(sectors / SECTORS_PER_CLUSTER * stated.cluster_length_mm)[0]
        if not shear:
            return stated
    nominal = _radii_geometry(r0, r1, sectors, coeffs, bit_nm)
    if not shear:
        return nominal
    start, end = nominal.arc_length_at_radius(35.0), nominal.arc_length_at_radius(45.0)
    target = _turned_between(nominal, start, end) + 0.25 * math.tan(math.radians(shear))
    lo, hi = -0.002, 0.002  # a larger outer radius turns the track less between the same two arc lengths
    for _ in range(28):
        mid = (lo + hi) / 2.0
        if _turned_between(_radii_geometry(r0, r1 + mid, sectors, coeffs, bit_nm), start, end) > target:
            lo = mid
        else:
            hi = mid
    return _radii_geometry(r0, r1 + (lo + hi) / 2.0, sectors, coeffs, bit_nm)


BD_GEOMETRY = BluRayTrackGeometry()


# ───────────────────────── Minimal ISO-9660 Cluster 0 Header ─────────────────────────


def _both16(val: int) -> bytes:
    return struct.pack("<H", val) + struct.pack(">H", val)


def _both32(val: int) -> bytes:
    return struct.pack("<I", val) + struct.pack(">I", val)


def _dec_date(dt: Optional[datetime]) -> bytes:
    if dt is None:
        return b"0" * 16 + b"\x00"
    u = dt.astimezone(timezone.utc)
    return f"{u.year:04d}{u.month:02d}{u.day:02d}{u.hour:02d}{u.minute:02d}{u.second:02d}00".encode("ascii") + b"\x00"


def _dir_record(name_bytes: bytes, lba: int, size_bytes: int, flags: int, dt: datetime) -> bytes:
    u = dt.astimezone(timezone.utc)
    rec_len = 33 + len(name_bytes) + (1 if len(name_bytes) % 2 == 0 else 0)
    buf = bytearray(rec_len)
    buf[0] = rec_len
    buf[2:10] = _both32(lba)
    buf[10:18] = _both32(size_bytes)
    buf[18] = max(0, u.year - 1900)
    buf[19] = u.month
    buf[20] = u.day
    buf[21] = u.hour
    buf[22] = u.minute
    buf[23] = u.second
    buf[24] = 0
    buf[25] = flags
    buf[28:32] = _both16(1)
    buf[32] = len(name_bytes)
    buf[33 : 33 + len(name_bytes)] = name_bytes
    return bytes(buf)


def build_bdr_iso9660_metadata(total_sectors: int, volume_id: str, dt: Optional[datetime] = None) -> dict[int, bytes]:
    """Build valid ISO-9660 metadata sectors (LBA 16..20) for a BD-R hologram ISO."""
    now = dt or datetime.now(timezone.utc)
    vol = re.sub(r"[^A-Z0-9_]", "_", (volume_id or "HOLOBURN_BDR").upper())[:32]
    vol_bytes = vol.encode("ascii", errors="ignore").ljust(32, b" ")

    # Primary Volume Descriptor (LBA 16)
    pvd = bytearray(BYTES_PER_SECTOR)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[6] = 1
    pvd[8:40] = b"LINUX".ljust(32, b" ")
    pvd[40:72] = vol_bytes
    pvd[80:88] = _both32(total_sectors)
    pvd[120:124] = _both16(1)
    pvd[124:128] = _both16(1)
    pvd[128:132] = _both16(BYTES_PER_SECTOR)
    pvd[132:140] = _both32(10)
    struct.pack_into("<I", pvd, 140, L_PATH_LBA)
    struct.pack_into(">I", pvd, 148, M_PATH_LBA)
    root_rec = _dir_record(b"\x00", ROOT_DIR_LBA, BYTES_PER_SECTOR, 2, now)
    pvd[156 : 156 + len(root_rec)] = root_rec
    pvd[190:318] = b"HOLOBURN".ljust(128, b" ")
    pvd[318:446] = b"HOLOBURN".ljust(128, b" ")
    pvd[446:574] = b"HOLOBURN BD-R HOLOGRAM FORGE".ljust(128, b" ")
    pvd[574:702] = b"HOLOBURN 1.0 ISO/IEC 30190 1-7PP TIR SCRAMBLER-INVERTED".ljust(128, b" ")
    pvd[702:813] = b" " * 111
    pvd[813:830] = _dec_date(now)
    pvd[830:847] = _dec_date(now)
    pvd[847:864] = _dec_date(None)
    pvd[864:881] = _dec_date(None)
    pvd[881] = 1

    # Volume Descriptor Set Terminator (LBA 17)
    term = bytearray(BYTES_PER_SECTOR)
    term[0] = 255
    term[1:6] = b"CD001"
    term[6] = 1

    # L / M Path Tables (LBA 18, 19)
    l_path = bytearray(BYTES_PER_SECTOR)
    l_path[0] = 1
    struct.pack_into("<I", l_path, 2, ROOT_DIR_LBA)
    struct.pack_into("<H", l_path, 6, 1)

    m_path = bytearray(BYTES_PER_SECTOR)
    m_path[0] = 1
    struct.pack_into(">I", m_path, 2, ROOT_DIR_LBA)
    struct.pack_into(">H", m_path, 6, 1)

    # Root directory referencing HOLO0000.BIN .. across the disc
    root = bytearray(BYTES_PER_SECTOR)
    off = 0
    for rec in (
        _dir_record(b"\x00", ROOT_DIR_LBA, BYTES_PER_SECTOR, 2, now),
        _dir_record(b"\x01", ROOT_DIR_LBA, BYTES_PER_SECTOR, 2, now),
    ):
        root[off : off + len(rec)] = rec
        off += len(rec)
    lba = DATA_START_LBA
    idx = 0
    while lba < total_sectors:
        secs = min(MAX_FILE_SECTORS, total_sectors - lba)
        name = f"HOLO{idx:04d}.BIN;1".encode("ascii")
        rec = _dir_record(name, lba, secs * BYTES_PER_SECTOR, 0, now)
        if off + len(rec) > BYTES_PER_SECTOR:
            break
        root[off : off + len(rec)] = rec
        off += len(rec)
        lba += secs
        idx += 1

    return {
        PVD_LBA: bytes(pvd),
        TERMINATOR_LBA: bytes(term),
        L_PATH_LBA: bytes(l_path),
        M_PATH_LBA: bytes(m_path),
        ROOT_DIR_LBA: bytes(root),
    }


# ───────────────────────── Depth Map View Synthesis ─────────────────────────


def synthesize_depth_views(
    image_path: Path,
    depth_path: Path,
    views: int = 3,
    strength: float = 3.0,
    focus: float = 0.5,
    invert_depth: bool = False,
    target_size: int = 768,
) -> list[np.ndarray]:
    """Synthesize N horizontal parallax grayscale views [0..1] from image + depth map."""
    img = to_8bit(Image.open(image_path)).convert("L")
    dep = to_8bit(Image.open(depth_path)).convert("L")
    # Preserve aspect ratio up to target_size
    scale = min(target_size / max(1, img.width), target_size / max(1, img.height), 1.0)
    w = max(64, int(round(img.width * scale)))
    h = max(64, int(round(img.height * scale)))
    img_arr = np.asarray(img.resize((w, h), Image.Resampling.LANCZOS), dtype=np.float32) / 255.0
    dep_arr = np.asarray(dep.resize((w, h), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    if invert_depth:
        dep_arr = 1.0 - dep_arr
    # Max pixel shift scales with strength (in % of width)
    max_shift_px = (float(strength) / 100.0) * w * 1.4
    xs = np.arange(w, dtype=np.float32)[None, :]
    out: list[np.ndarray] = []
    n_views = max(2, min(7, int(views)))
    for v in range(n_views):
        t = (v / (n_views - 1)) * 2.0 - 1.0  # -1 .. +1
        shift = (float(focus) - dep_arr) * max_shift_px * t  # view 1 is the left eye's: near parts sit further right
        src_x = np.clip(np.round(xs - shift).astype(np.int32), 0, w - 1)
        out.append(img_arr[np.arange(h)[:, None], src_x])
    return out


def load_grayscale_view(path: Path, max_dim: int = 1024) -> np.ndarray:
    """Load an image as float32 grayscale [0..1], compositing alpha over black."""
    im = to_8bit(Image.open(path))
    if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        bg.alpha_composite(rgba)
        im = bg.convert("L")
    else:
        im = im.convert("L")
    if max(im.width, im.height) > max_dim:
        sc = max_dim / max(im.width, im.height)
        im = im.resize((max(16, int(round(im.width * sc))), max(16, int(round(im.height * sc)))), Image.Resampling.LANCZOS)
    return np.asarray(im, dtype=np.float32) / 255.0


def split_sbs_views(path: Path, *, squeezed: bool = False, cross_eyed: bool = False, max_dim: int = 1536) -> list[np.ndarray]:
    """A side-by-side picture as its [left, right] views. A squeezed one has half-width views: they are stretched
    back to full width, as parallax.split_sbs does."""
    full = load_grayscale_view(path, max_dim=max_dim)
    half = full.shape[1] // 2
    views = [full[:, :half], full[:, half : 2 * half]]
    if cross_eyed:
        views.reverse()
    if squeezed:
        wide = []
        for v in views:
            im = Image.fromarray((v * 255).round().astype(np.uint8)).resize((half * 2, v.shape[0]), Image.Resampling.LANCZOS)
            wide.append(np.asarray(im, dtype=np.float32) / 255.0)
        views = wide
    return views


# ───────────────────────── Streaming NumPy BD-R ISO Writer ─────────────────────────


def _carrier_tile(carrier_id: str) -> np.ndarray:
    """One recording frame (152 columns) of a verified carrier's byte pattern."""
    pat = PRESET_PATTERN_MAP.get(carrier_id)
    if pat is None:
        pat = PRESET_PATTERN_MAP["11"]
    return np.frombuffer(repeat_bytes(pat.bytes, LDC_COLUMNS), dtype=np.uint8)


def _compute_bdr_cluster_count(
    band_mode: str,
    max_content_r_mm: float,
    geom: BluRayTrackGeometry,
    force_full: bool = False,
) -> int:
    """Decide total cluster count for a BD-R ISO based on band_mode (compact | full | lab)."""
    if force_full or band_mode == "full":
        return CLUSTERS_PER_LAYER
    if band_mode == "lab":
        return 1024  # 64 MiB quick calibration/test slice (~24.0 -> 24.4 mm)
    # Compact mode: stop 1.0 mm past the outermost artwork radius (min 28 mm, max 58 mm)
    r_stop = min(OUTER_RADIUS_MM, max(geom.r0 + 4.0, max_content_r_mm + 1.0))
    return geom.clusters_to_radius(r_stop)


def _bdr_user_positions() -> np.ndarray:
    """Where each of a cluster's 65,536 user bytes lands on the disc, as frame * 152 + column."""
    offsets = np.arange(SECTORS_PER_CLUSTER)[:, None] * DATA_FRAME_BYTES + np.arange(BYTES_PER_SECTOR)
    word, n = np.divmod(offsets.ravel(), LDC_DATA_BYTES)
    return (2 * n + word % 2) * LDC_COLUMNS + (word // 2 - 3 * n) % LDC_COLUMNS


# Preview colours of the bright carriers, view by view (dark field: near black; no data: the page background).
_MAP_COLOURS = np.array([(255, 214, 102), (102, 204, 255), (255, 128, 191), (140, 230, 140), (200, 160, 255),
                         (255, 170, 90), (120, 240, 220), (240, 240, 240)], dtype=np.float32)


def write_bdr_map_preview(
    path: Path,
    sampler_fn: Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]],
    geom: "BluRayTrackGeometry",
    total_clusters: int,
    n_carriers: int,
    px: int = 900,
) -> Path:
    """The disc layout as the DVD builds draw it (<name>-map.png): the whole 120 mm disc seen from the label side up,
    each point coloured by what the sampler writes there. It calls the same sampler as the encoder, so it shows the
    picture exactly where the data goes."""
    half = 60.0
    axis = (np.arange(px, dtype=np.float64) + 0.5) / px * (2 * half) - half  # float64 as the encoder, so both CPUs agree
    x, y = np.meshgrid(axis, axis)  # x right, y down (12 o'clock = (0, -r)), as _polar_to_disc_xy
    r = np.hypot(x, y)
    theta = np.mod(np.arctan2(x, -y), 2 * np.pi)
    r_end = geom.radius_after_clusters(total_clusters)
    data = (r >= geom.r0) & (r <= r_end)
    rgb = np.full((px, px, 3), 18.0, dtype=np.float32)
    rgb[data] = 34.0  # dark field
    if np.any(data):
        c_idx, duty = sampler_fn(r[data], theta[data])
        c_idx = np.asarray(c_idx, dtype=np.int32)
        duty = np.clip(np.asarray(duty, dtype=np.float32), 0.0, 1.0)
        bright = c_idx >= 0
        cols = _MAP_COLOURS[np.mod(np.maximum(c_idx, 0), len(_MAP_COLOURS))]
        vals = rgb[data]
        vals[bright] = 34.0 + (cols[bright] - 34.0) * duty[bright, None]
        rgb[data] = vals
    edge = np.abs(r - OUTER_RADIUS_MM - 1.5) < 0.12
    rgb[edge] = 90.0
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").save(path)
    return path


def _stream_bdr_iso(
    out_iso: Path,
    total_clusters: int,
    geom: BluRayTrackGeometry,
    volume_id: str,
    carrier_tiles: list[np.ndarray],
    dark_tile: np.ndarray,
    sampler_fn: Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]],
    emit: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    batch_clusters: int = 128,
) -> dict[str, Any]:
    """Stream a scrambler-inverted BD-R ISO to disk in vectorized batches (<80 MiB RAM).

    Bytes are picked by where the drive writes them, then put into the file order it reads them from
    (:func:`_bdr_user_positions`). ``sampler_fn(r_mm, theta_rad)`` receives 1-D arrays of shape ``(M,)`` for all
    quarter-frame runs (38 bytes, about 36 um of track) in the batch and returns:
      - ``carrier_idx``: int8/uint8 array of shape ``(M,)`` where ``-1`` means
        TIR dark field and ``0..len(carrier_tiles)-1`` picks a bright carrier tile.
      - ``duty``: float32 array of shape ``(M,)`` in ``[0..1]`` (halftone probability
        of emitting the bright carrier vs TIR dark field).
    """
    t0 = time.monotonic()
    total_clusters = max(2, min(CLUSTERS_PER_LAYER, int(total_clusters)))
    try:
        write_bdr_map_preview(out_iso.with_name(f"{out_iso.stem}-map.png"), sampler_fn, geom, total_clusters, len(carrier_tiles))
    except Exception as exc:  # the picture of the layout never stops the build
        if emit:
            emit(f"[warning] no layout preview: {exc}")
    total_sectors = total_clusters * SECTORS_PER_CLUSTER
    total_bytes = total_sectors * BYTES_PER_SECTOR

    metadata = build_bdr_iso9660_metadata(total_sectors, volume_id)
    # Stack tiles: index 0 = dark_tile, indices 1..K = carrier_tiles
    tile_bank = np.vstack([dark_tile] + list(carrier_tiles)).reshape(-1, FRAME_RUNS, LDC_COLUMNS // FRAME_RUNS)

    r_end_mm = geom.radius_after_clusters(total_clusters)
    if emit:
        emit(
            f"[bdr] ISO/IEC 30190 1-7PP + TIR encoder: {total_clusters:,} clusters "
            f"({total_sectors:,} sectors, {total_bytes / (1024 ** 3):.2f} GiB, "
            f"r={geom.r0:.1f}..{r_end_mm:.2f} mm, pitch={geom.pitch_mm * 1000:.2f} µm)"
        )

    # Arc of every run's middle from the start of its cluster, in disc order (frame, then run)
    bit_mm = geom.cluster_length_mm / CHANNEL_BITS_PER_RUB
    frames = np.arange(LDC_DATA_FRAMES)[:, None] + (np.arange(FRAME_RUNS) + 0.5) / FRAME_RUNS
    intra_arc = (RUN_IN_CHANNEL_BITS + frames.ravel() * CHANNEL_BITS_PER_FRAME) * bit_mm
    run_of_frame = np.arange(FRAME_RUNS)
    user_positions = _bdr_user_positions()

    # Deterministic 16-level ordered blue-ish threshold along the track for flicker-free halftone
    bayer16 = np.array(
        [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5], dtype=np.float32
    ) / 16.0 + (0.5 / 16.0)

    out_iso.parent.mkdir(parents=True, exist_ok=True)
    last_pct = -1
    bright_chunks_total = 0
    chunks_total = 0

    with out_iso.open("wb") as fh:
        c = 0
        while c < total_clusters:
            if cancel_check and cancel_check():
                raise RuntimeError("BD-R ISO generation cancelled")
            n_c = min(batch_clusters, total_clusters - c)
            c_indices = np.arange(c, c + n_c, dtype=np.int64)
            cluster_arcs = c_indices[:, None] * geom.cluster_length_mm + intra_arc[None, :]  # (n_c, 1728)
            flat_arcs = cluster_arcs.ravel()
            r_mm, theta_rad = geom.radius_and_theta_vectorized(flat_arcs)

            c_idx, duty = sampler_fn(r_mm, theta_rad)
            # Ordered spatial + track-phase halftone threshold
            thresh_idx = (np.arange(len(flat_arcs), dtype=np.int64) + (c * 7)) & 15
            use_bright = (c_idx >= 0) & (duty >= bayer16[thresh_idx])
            bright_chunks_total += int(np.count_nonzero(use_bright))
            chunks_total += len(flat_arcs)

            bank_idx = np.where(use_bright, c_idx + 1, 0).astype(np.intp)
            # The bytes wanted on the disc, frame by frame (parity frames left out), reordered into the file
            disc = tile_bank[bank_idx.reshape(n_c, LDC_DATA_FRAMES, FRAME_RUNS), run_of_frame]
            target = disc.reshape(n_c, -1)[:, user_positions].reshape(n_c, SECTORS_PER_CLUSTER, BYTES_PER_SECTOR)

            # Invert ISO/IEC 30190 §13.4 hardware scrambler per cluster
            psn_starts = FIRST_LAYER0_PSN + c_indices * SECTORS_PER_CLUSTER
            keys = batch_cluster_keystreams_2048(psn_starts)  # (n_c, 2048)
            payload = np.bitwise_xor(target, keys[:, None, :])  # (n_c, 32, 2048)

            # Overlay unscrambled ISO-9660 filesystem metadata sectors in Cluster 0
            if c == 0:
                for lba, sec_bytes in metadata.items():
                    if lba < SECTORS_PER_CLUSTER:
                        payload[0, lba, :] = np.frombuffer(sec_bytes, dtype=np.uint8)

            fh.write(payload.tobytes())
            c += n_c

            pct = int((c * 100) / total_clusters)
            if emit and (pct >= last_pct + 5 or c == total_clusters):
                last_pct = pct
                elapsed = max(0.01, time.monotonic() - t0)
                mb_s = (c * PAYLOAD_BYTES_PER_CLUSTER / (1024 * 1024)) / elapsed
                emit(
                    f"[bdr] {pct:3d}% — {c:,}/{total_clusters:,} clusters "
                    f"(r={geom.radius_after_clusters(c):.1f} mm · {mb_s:.0f} MiB/s)"
                )

    elapsed = max(0.01, time.monotonic() - t0)
    dark_ratio = 1.0 - (bright_chunks_total / max(1, chunks_total))
    if emit:
        emit(
            f"[bdr] Done in {elapsed:.1f}s — {out_iso.name} ({total_bytes / (1024 ** 3):.2f} GiB, "
            f"TIR dark field {dark_ratio * 100:.1f}%)"
        )
    return {
        "iso_path": str(out_iso),
        "clusters": total_clusters,
        "total_sectors": total_sectors,
        "total_bytes": total_bytes,
        "r_start_mm": geom.r0,
        "r_end_mm": round(r_end_mm, 3),
        "dark_field_ratio": round(dark_ratio, 4),
        "elapsed_s": round(elapsed, 2),
    }


# ───────────────────────── Coordinate Helpers (Preview Parity) ─────────────────────────


def _polar_to_disc_xy(r_mm: np.ndarray, theta_rad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Map disc polar (r, theta) to HoloStudio3D Cartesian (x right, y down, 12 o'clock = (0, -r))."""
    x = r_mm * np.sin(theta_rad)
    y = -r_mm * np.cos(theta_rad)
    return x, y


def _apply_copies_transform(
    x: np.ndarray,
    y: np.ndarray,
    r_mm: np.ndarray,
    theta_rad: np.ndarray,
    box_y: float,
    box_h: float,
    copies: int,
    upright_bottom: bool,
    seam_feather: float,
    mirror: bool = False,
    box_cx: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Fold (x, y) into the canonical 12-o'clock copy slot with optional upright-bottom & seam feather.

    The third array is True where the point shows a mirrored copy (`mirror` with an even `copies`: every second
    one), whose views the caller has to take in reverse order. Same rules as cli-patch/seam-feather.patch."""
    if copies <= 1:
        return x, y, np.zeros(x.shape, dtype=bool)
    mirror = mirror and copies % 2 == 0
    px = x.copy()
    py = y.copy()
    if copies == 2 and upright_bottom:
        shift = 2.0 * (box_y + box_h / 2.0)
        bottom = y > 0.0
        odd = bottom
        py = np.where(bottom, y + shift, y)
        if seam_feather > 0.0:
            seam_dist = np.abs(y)
            in_band = seam_dist < (seam_feather * 0.5)
            if np.any(in_band):
                qy = np.where(bottom, y, y + shift)
                # Stable spatial hash
                h = np.mod(np.sin(x * 12.9898 + y * 78.233) * 43758.5453, 1.0)
                prob = 0.5 * (1.0 - seam_dist / (seam_feather * 0.5))
                swap_mask = in_band & (h < prob)
                py = np.where(swap_mask, qy, py)
                odd = odd ^ swap_mask
        mirrored = odd & mirror
        # An upright copy flips where it sits.
        return np.where(mirrored, 2.0 * box_cx - px, px), py, mirrored

    slice_rad = (2.0 * math.pi) / copies
    # Angle from 12 o'clock (-Y axis), in [-pi, pi]
    angle = np.arctan2(x, -y)
    turn = np.round(angle / slice_rad) * slice_rad
    a = angle - turn
    px = r_mm * np.sin(a)
    py = -r_mm * np.cos(a)
    odd = np.mod(np.round(angle / slice_rad), 2.0) != 0.0
    if seam_feather > 0.0:
        seam_dist = r_mm * np.sin(np.maximum(0.0, slice_rad * 0.5 - np.abs(a)))
        in_band = seam_dist < (seam_feather * 0.5)
        if np.any(in_band):
            b_ang = angle - (turn + np.where(a >= 0.0, slice_rad, -slice_rad))
            qx = r_mm * np.sin(b_ang)
            qy = -r_mm * np.cos(b_ang)
            h = np.mod(np.sin(x * 12.9898 + y * 78.233) * 43758.5453, 1.0)
            prob = 0.5 * (1.0 - seam_dist / (seam_feather * 0.5))
            swap_mask = in_band & (h < prob)
            px = np.where(swap_mask, qx, px)
            py = np.where(swap_mask, qy, py)
            odd = odd ^ swap_mask
    mirrored = odd & mirror
    # A turned copy reflects about its own centre line, so it meets its neighbours like a kaleidoscope.
    return np.where(mirrored, -px, px), py, mirrored


# ───────────────────────── Public BD-R ISO Builders ─────────────────────────


def build_bdr_hologram_iso(
    out_iso: Path,
    views: list[np.ndarray],
    *,
    preset_id: str = "bdr-25-htl",
    presets_dir: Optional[Path] = None,
    volume_id: str = "HOLOBURN_BDR",
    width_mm: float = 26.0,
    large: bool = False,
    full_disc: bool = False,
    move_x_mm: float = 0.0,
    move_y_mm: float = 0.0,
    copies: int = 1,
    upright_bottom: bool = False,
    seam_feather_mm: float = 0.0,
    mirror_copies: bool = False,
    detail_mm: float = 0.05,
    swap: bool = False,
    carrier_id: str = "11",
    dark_carrier_id: str = "aa",
    band_mode: str = "compact",
    force_full: bool = False,
    emit: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Generate a BD-R 25GB HTL single-view, stereo or 3-view 3D hologram ISO using 1-7PP + TIR Dark Field."""
    if not views:
        raise ValueError("At least one view image is required")
    view_carrier_ids = bdr_view_carriers(len(views), carrier_id)  # refuses too many views
    pgeom = load_bdr_preset_geometry(preset_id, presets_dir)
    geom = track_geometry(pgeom)

    view_list = list(reversed(views)) if swap else list(views)
    n_views = len(view_list)
    h0, w0 = view_list[0].shape[:2]
    aspect = h0 / max(1, w0)

    # Match HoloStudio3D StereoPairLayout box placement (12 o'clock center at r = 41 mm). Full disc: centred on the
    # disc centre, up to 116 mm each way, one copy (the carriers run along the track, which is left-right at 6 o'clock
    # as well as 12, so the lower half works the same way).
    max_w = 116.0 if large or full_disc else 65.0
    box_w = max(8.0, min(max_w, float(width_mm)))
    box_h = box_w * aspect
    if full_disc and box_h > 116.0:
        box_w, box_h = 116.0 / aspect, 116.0
    center_y = 0.0 if full_disc else 41.0
    if full_disc:
        copies, upright_bottom, mirror_copies = 1, False, False
    box_x = -box_w * 0.5 + float(move_x_mm)
    box_y = -center_y - box_h * 0.5 - float(move_y_mm)

    # Compute outer radial extent of artwork for compact band mode
    corners_x = np.array([box_x, box_x + box_w, box_x, box_x + box_w])
    corners_y = np.array([box_y, box_y, box_y + box_h, box_y + box_h])
    max_r = float(np.max(np.hypot(corners_x, corners_y)))
    total_clusters = _compute_bdr_cluster_count(band_mode, max_r, geom, force_full=force_full)

    # View 1 gets the shortest period, as on DVD (see app/parallax.py).
    carrier_tiles = [_carrier_tile(cid) for cid in view_carrier_ids]
    dark_id = dark_carrier_id if dark_carrier_id in PRESET_PATTERN_MAP else "aa"
    dark_tile = _carrier_tile(dark_id)

    cell_mm = max(0.05, float(detail_mm))
    view_stack = np.stack([v.astype(np.float32) for v in view_list], axis=0)  # (V, H, W)
    eff_copies = max(1, min(8, int(copies)))

    if emit:
        emit(
            f"[bdr] 3D Hologram: {n_views} view(s), box={box_w:.1f}x{box_h:.1f} mm, "
            f"copies={eff_copies}, carriers={','.join(view_carrier_ids)}, dark={dark_id}"
        )
        if n_views > 1:
            if carrier_id not in view_carrier_ids:
                emit(f"[bdr] Carrier {carrier_id} has no usable angle of its own next to other views: using 0x11 instead.")
            emit(f"[bdr] {BDR_UNTESTED}")

    def sampler(r_mm: np.ndarray, theta_rad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x, y = _polar_to_disc_xy(r_mm, theta_rad)
        px, py, mirrored = _apply_copies_transform(
            x, y, r_mm, theta_rad, box_y, box_h, eff_copies, upright_bottom, seam_feather_mm,
            mirror_copies, box_x + box_w / 2.0,
        )
        inside = (
            (r_mm >= geom.r0)
            & (r_mm <= OUTER_RADIUS_MM)
            & (px >= box_x)
            & (px < box_x + box_w)
            & (py >= box_y)
            & (py < box_y + box_h)
        )
        c_idx = np.full(r_mm.shape, -1, dtype=np.int8)
        duty = np.zeros(r_mm.shape, dtype=np.float32)
        if not np.any(inside):
            return c_idx, duty

        ix = px[inside]
        iy = py[inside]
        u = (ix - box_x) / box_w
        v_coord = (iy - box_y) / box_h
        col = np.clip((u * w0).astype(np.int32), 0, w0 - 1)
        row = np.clip((v_coord * h0).astype(np.int32), 0, h0 - 1)

        # Interleave multi-view micro-cells across (cx, cy) just like StereoPairLayout
        cx = np.floor((ix - box_x) / cell_mm).astype(np.int32)
        cy = np.floor((iy - box_y) / cell_mm).astype(np.int32)
        view_sel = (cx + cy) % n_views
        lum = view_stack[view_sel, row, col]

        active = lum > 0.04
        # A mirrored copy sends its views out in the reverse order, or its depth would be inside out.
        sent = np.where(mirrored[inside], n_views - 1 - view_sel, view_sel)
        sel_out = np.where(active, sent.astype(np.int8), np.int8(-1))
        c_idx[inside] = sel_out
        duty[inside] = np.where(active, lum, 0.0)
        return c_idx, duty

    return _stream_bdr_iso(
        out_iso,
        total_clusters,
        geom,
        volume_id,
        carrier_tiles,
        dark_tile,
        sampler,
        emit=emit,
        cancel_check=cancel_check,
    )


def build_bdr_tilt_iso(
    out_iso: Path,
    image_paths: list[Path],
    *,
    preset_id: str = "bdr-25-htl",
    presets_dir: Optional[Path] = None,
    volume_id: str = "HOLOBURN_TILT_BDR",
    threshold: Optional[float] = None,
    dark_carrier_id: str = "aa",
    band_mode: str = "compact",
    force_full: bool = False,
    emit: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Generate a BD-R 25GB HTL 1-3 image Tilt ISO using distinct 1-7PP carriers over TIR dark field."""
    if not image_paths:
        raise ValueError("At least one tilt image is required")
    if problem := bdr_view_limit_problem(len(image_paths), "tilt images"):
        raise ValueError(problem)
    pgeom = load_bdr_preset_geometry(preset_id, presets_dir)
    geom = track_geometry(pgeom)

    imgs = [load_grayscale_view(p, max_dim=1024) for p in image_paths]
    # Ensure identical resolution
    h0, w0 = imgs[0].shape
    aligned = []
    for im in imgs:
        if im.shape != (h0, w0):
            pil = Image.fromarray((im * 255).astype(np.uint8)).resize((w0, h0), Image.Resampling.LANCZOS)
            aligned.append(np.asarray(pil, dtype=np.float32) / 255.0)
        else:
            aligned.append(im)
    stack = np.stack(aligned, axis=0)  # (N, H, W)
    if threshold is not None:
        stack = (stack >= float(threshold)).astype(np.float32)

    n_imgs = len(aligned)
    # Estimate outer content radius from non-black pixels (image spans [-60..60] mm)
    any_bright = np.max(stack, axis=0) > 0.04
    ys, xs = np.nonzero(any_bright)
    if len(xs) > 0:
        x_mm = ((xs / max(1, w0 - 1)) - 0.5) * 120.0
        y_mm = ((ys / max(1, h0 - 1)) - 0.5) * 120.0
        max_r = float(np.max(np.hypot(x_mm, y_mm)))
    else:
        max_r = OUTER_RADIUS_MM
    total_clusters = _compute_bdr_cluster_count(band_mode, max_r, geom, force_full=force_full)

    carrier_ids = bdr_view_carriers(n_imgs)[::-1]  # image 1 gets the longest period, as on DVD
    carrier_tiles = [_carrier_tile(cid) for cid in carrier_ids]
    dark_id = dark_carrier_id if dark_carrier_id in PRESET_PATTERN_MAP else "aa"
    dark_tile = _carrier_tile(dark_id)
    cell_mm = 0.08

    if emit:
        emit(
            f"[bdr] Tilt Disc: {n_imgs} image(s), carriers={','.join(carrier_ids)}, "
            f"TIR dark={dark_id}, threshold={'dither' if threshold is None else threshold}"
        )
        if n_imgs > 1:
            emit(f"[bdr] {BDR_UNTESTED}")

    def sampler(r_mm: np.ndarray, theta_rad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x, y = _polar_to_disc_xy(r_mm, theta_rad)
        inside = (r_mm >= geom.r0) & (r_mm <= OUTER_RADIUS_MM)
        c_idx = np.full(r_mm.shape, -1, dtype=np.int8)
        duty = np.zeros(r_mm.shape, dtype=np.float32)
        if not np.any(inside):
            return c_idx, duty
        ix = x[inside]
        iy = y[inside]
        col = np.clip(((ix / 120.0 + 0.5) * w0).astype(np.int32), 0, w0 - 1)
        row = np.clip(((iy / 120.0 + 0.5) * h0).astype(np.int32), 0, h0 - 1)
        cx = np.floor((ix + 60.0) / cell_mm).astype(np.int32)
        cy = np.floor((iy + 60.0) / cell_mm).astype(np.int32)
        slot = (cx + cy) % n_imgs
        lum = stack[slot, row, col]
        active = lum > 0.04
        c_idx[inside] = np.where(active, slot.astype(np.int8), np.int8(-1))
        duty[inside] = np.where(active, lum, 0.0)
        return c_idx, duty

    return _stream_bdr_iso(
        out_iso,
        total_clusters,
        geom,
        volume_id,
        carrier_tiles,
        dark_tile,
        sampler,
        emit=emit,
        cancel_check=cancel_check,
    )


def build_bdr_art2d_iso(
    out_iso: Path,
    image_path: Path,
    *,
    preset_id: str = "bdr-25-htl",
    presets_dir: Optional[Path] = None,
    volume_id: str = "HOLOBURN_ART_BDR",
    carrier_id: str = "11",
    dark_carrier_id: str = "aa",
    band_mode: str = "compact",
    force_full: bool = False,
    emit: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Generate a BD-R 25GB HTL 2D Disc Art or Zoetrope ISO over jet-black TIR dark field."""
    pgeom = load_bdr_preset_geometry(preset_id, presets_dir)
    geom = track_geometry(pgeom)
    img = load_grayscale_view(image_path, max_dim=1400)
    h0, w0 = img.shape
    ys, xs = np.nonzero(img > 0.04)
    if len(xs) > 0:
        x_mm = ((xs / max(1, w0 - 1)) - 0.5) * 120.0
        y_mm = ((ys / max(1, h0 - 1)) - 0.5) * 120.0
        max_r = float(np.max(np.hypot(x_mm, y_mm)))
    else:
        max_r = OUTER_RADIUS_MM
    total_clusters = _compute_bdr_cluster_count(band_mode, max_r, geom, force_full=force_full)

    bright_id = carrier_id if carrier_id in PRESET_PATTERN_MAP else "11"
    dark_id = dark_carrier_id if dark_carrier_id in PRESET_PATTERN_MAP else "aa"
    carrier_tiles = [_carrier_tile(bright_id)]
    dark_tile = _carrier_tile(dark_id)

    if emit:
        emit(f"[bdr] 2D/Zoetrope Disc: bright={bright_id}, TIR dark={dark_id}, source={w0}x{h0}")

    def sampler(r_mm: np.ndarray, theta_rad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x, y = _polar_to_disc_xy(r_mm, theta_rad)
        inside = (r_mm >= geom.r0) & (r_mm <= OUTER_RADIUS_MM)
        c_idx = np.full(r_mm.shape, -1, dtype=np.int8)
        duty = np.zeros(r_mm.shape, dtype=np.float32)
        if not np.any(inside):
            return c_idx, duty
        col = np.clip(((x[inside] / 120.0 + 0.5) * w0).astype(np.int32), 0, w0 - 1)
        row = np.clip(((y[inside] / 120.0 + 0.5) * h0).astype(np.int32), 0, h0 - 1)
        lum = img[row, col]
        active = lum > 0.04
        c_idx[inside] = np.where(active, np.int8(0), np.int8(-1))
        duty[inside] = np.where(active, lum, 0.0)
        return c_idx, duty

    return _stream_bdr_iso(
        out_iso,
        total_clusters,
        geom,
        volume_id,
        carrier_tiles,
        dark_tile,
        sampler,
        emit=emit,
        cancel_check=cancel_check,
    )


def build_bdr_calibration_iso(
    out_iso: Path,
    *,
    preset_id: str = "bdr-25-htl",
    presets_dir: Optional[Path] = None,
    volume_id: str = "HOLOBURN_CAL_BDR",
    band_mode: str = "compact",
    emit: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Generate a 7-band BD-R Q-carrier & TIR dark-field calibration test disc with 12 alignment spokes."""
    pgeom = load_bdr_preset_geometry(preset_id, presets_dir)
    geom = track_geometry(pgeom)
    if band_mode == "full":
        total_clusters = CLUSTERS_PER_LAYER
    elif band_mode == "lab":
        total_clusters = 1024
    else:
        # Compact calibration: 24..46 mm (~48% of disc, ~11 GiB — wide visible bands without full 25 GB wait)
        total_clusters = geom.clusters_to_radius(46.0)

    r_end = geom.radius_after_clusters(total_clusters)
    carrier_ids = [p.id for p in PRESET_BYTE_PATTERNS]
    carrier_tiles = [_carrier_tile(cid) for cid in carrier_ids]
    dark_tile = _carrier_tile("aa")
    n_bands = len(carrier_ids)

    if emit:
        emit(
            f"[bdr] 7-Band Q-Carrier & TIR Calibration Disc: r={geom.r0:.1f}..{r_end:.1f} mm, "
            f"bands={','.join(carrier_ids)}"
        )

    def sampler(r_mm: np.ndarray, theta_rad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        span = max(0.5, r_end - geom.r0)
        frac = np.clip((r_mm - geom.r0) / span, 0.0, 0.999999)
        band_idx = (frac * n_bands).astype(np.int8)
        # Carve 12 narrow TIR dark-field alignment spokes (every 30 deg, ~1.5 deg wide)
        spoke_phase = np.mod(theta_rad + math.radians(0.75), math.radians(30.0))
        in_spoke = spoke_phase < math.radians(1.5)
        c_idx = np.where(in_spoke, np.int8(-1), band_idx)
        duty = np.where(in_spoke, np.float32(0.0), np.float32(1.0))
        return c_idx, duty

    return _stream_bdr_iso(
        out_iso,
        total_clusters,
        geom,
        volume_id,
        carrier_tiles,
        dark_tile,
        sampler,
        emit=emit,
        cancel_check=cancel_check,
    )


# ───────────────────────── Media Compatibility Guardrails ─────────────────────────

# Known BD-R LTH (Low-to-High organic dye) MID prefixes / tokens
_LTH_MID_PATTERNS: tuple[str, ...] = (
    "VERBAT-IML",
    "VERBATIML",
    "TYG-BDL",
    "TYG-BD-L",
    "RITEK-DR3",
    "RITEK-DL",
    "CMCMAG-BL",
    "CMCMAG-L",
    "JVC-BDL",
    "PHILIP-L",
    "INFOME-L",
    "LTH",
)

# Known BD-R HTL (High-to-Low inorganic dye) MID prefixes
_HTL_MID_PATTERNS: tuple[str, ...] = (
    "VERBAT-IM",
    "MKM",
    "RITEK-BR",
    "CMCMAG-BA",
    "SONY-NN",
    "SONY-SL",
    "TDKBLD",
    "MEI-T0",
    "MEI-RA",
    "PHILIP-R",
    "OPTODISC",
    "PANASONIC",
    "MILLEN",
    "M-DISC",
    "HTL",
)


def parse_mediainfo_extra(raw_mediainfo: str) -> dict[str, Any]:
    """Extract BD-R/DVD metadata from `dvd+rw-mediainfo` output (profile, MID, LTH/HTL, spare areas, capacity)."""
    text = raw_mediainfo or ""
    low = text.lower()
    out: dict[str, Any] = {
        "mounted_media": None,
        "mid": None,
        "free_sectors": None,
        "has_spare_areas": False,
        "disc_status": None,
        "polarity_lth": False,
        "polarity_htl": False,
        "layers": 1,
    }
    for line in text.splitlines():
        ls = line.strip()
        if ls.startswith("Mounted Media:"):
            out["mounted_media"] = ls.split(":", 1)[1].strip()
        elif ls.startswith("Media ID:"):
            out["mid"] = ls.split(":", 1)[1].strip().strip("'")
        elif ls.startswith("Disc status:"):
            out["disc_status"] = ls.split(":", 1)[1].strip()
        elif "Free Blocks:" in ls or "Track Size:" in ls or "READ CAPACITY:" in ls:
            m = re.search(r"(\d+)\s*\*\s*2KB", ls, re.IGNORECASE)
            if m and out["free_sectors"] is None:
                out["free_sectors"] = int(m.group(1))
        elif "Number of Layers:" in ls:
            m = re.search(r"(\d+)", ls.split(":", 1)[1])
            if m:
                out["layers"] = int(m.group(1))

    if "low-to-high" in low or "lth" in low or "bdr-lth" in low:
        out["polarity_lth"] = True
    if "high-to-low" in low or "htl" in low:
        out["polarity_htl"] = True
    # Formatted BD-R with spare areas (defect management). A BD-RE is always formatted, so only its size tells;
    # the mounted media line is checked because the drive's own name ("BD-RW") also contains "bd-r".
    mounted = (out["mounted_media"] or "").lower()
    if (
        "spare area" in low
        or "defect management" in low
        or "srm+pow" in low
        or ("formatted" in low and "unformatted" not in low and "bd-r" in mounted and "bd-re" not in mounted)
    ):
        out["has_spare_areas"] = True
    readable = re.search(r"READ CAPACITY:\s*(\d+)\s*\*", text)  # a used disc has no free blocks left to count
    sizes = (out["free_sectors"], int(readable.group(1)) if readable else None)
    if any(n is not None and 11_000_000 <= n <= 12_050_000 for n in sizes):
        # 11,826,176 sectors is the canonical BD-R formatted-with-spare-areas capacity
        out["has_spare_areas"] = True
    return out


_ATIP_RE = re.compile(
    r"ATIP:.*?lead-in start\s+(?P<a>\d+)\D+(?P<b>\d+)\D+(?P<c>\d+).*?last lead-out start\s+[\d:]+\s*=\s*LBA\s+(?P<lba>\d+)",
    re.IGNORECASE | re.DOTALL,
)
CD_PACKET_RATIO = 32 / 39  # fixed-packet writing: 32 user blocks per 39 (7 link blocks)


def parse_atip(raw_info: str) -> Optional[dict[str, Any]]:
    """The ATIP line of disc-probe's `info`: `ATIP: ..., lead-in start A, last lead-out start M = LBA K`.
    Returns {"capacity_sectors": K, "lead_in": "mm:ss:ff", "media_id": "ATIP mm:ss:ff"} or None. The lead-in start
    names the dye maker; K is the disc-at-once capacity of a blank CD."""
    for line in (raw_info or "").splitlines():
        if "ATIP" not in line.upper():
            continue
        m = _ATIP_RE.search(line)
        if m:
            lead = f"{int(m['a']):02d}:{int(m['b']):02d}:{int(m['c']):02d}"
            return {"capacity_sectors": int(m["lba"]), "lead_in": lead, "media_id": f"ATIP {lead}"}
    return None


def analyze_drive_media(
    *,
    no_disc: bool,
    is_blank: bool,
    media_type: Optional[str],
    mid: Optional[str],
    free_sectors: Optional[int],
    raw_info: str = "",
    raw_mediainfo: str = "",
) -> dict[str, Any]:
    """Classify the inserted optical disc. Status: empty (no disc), warn (a written write-once disc: burn_allowed false),
    info (any other disc with a note, burn_allowed true) or ok. The disc type never blocks a burn."""
    extra = parse_mediainfo_extra(raw_mediainfo)
    eff_media = (media_type or extra.get("mounted_media") or "").strip()
    eff_mid = (mid or extra.get("mid") or "").strip()
    eff_sectors = free_sectors if free_sectors is not None else extra.get("free_sectors")

    combined = f"{eff_media} {eff_mid} {raw_info} {raw_mediainfo}".upper()
    media_u = eff_media.upper()
    mid_u = eff_mid.upper().replace("/", "-")  # real MIDs are MAKER/TYPE (VERBAT/IML), the patterns use dashes

    if no_disc:
        return {
            "status": "empty",
            "media_class": "none",
            "format": None,
            "is_bdr": False,
            "is_dvd": False,
            "is_cd": False,
            "is_htl": False,
            "is_lth": False,
            "is_rewritable": False,
            "is_dual_layer": False,
            "has_spare_areas": False,
            "burn_allowed": False,
            "title": "No disc in tray",
            "detail": "Insert a disc, then press Refresh.",
            "recommended_engine": "xorriso",
            "recommended_speed": 2,
            "capacity_sectors": None,
            "capacity_source": None,
            "track_free_blocks": None,
        }

    is_bd = any(k in media_u for k in ("BD-R", "BD-RE", "BD-ROM", "BLU-RAY", "BD ")) or (
        eff_sectors is not None and eff_sectors > 6_000_000
    )
    is_bd_re = "BD-RE" in media_u  # not the whole drive output: a drive named "BD-RE BP60NB10" would make every disc BD-RE
    is_cd = ("CD-R" in media_u or "CD-RW" in media_u) and not is_bd
    is_cd_rw = is_cd and "CD-RW" in media_u
    atip = parse_atip(raw_info) if is_cd else None
    track_free_blocks: Optional[int] = None
    capacity_sectors: Optional[int] = None
    capacity_source: Optional[str] = None
    if is_cd:
        track_free_blocks = eff_sectors  # what the drive counts for the track (packet writing)
        if atip:
            capacity_sectors, capacity_source = atip["capacity_sectors"], "atip"
            if is_blank:
                eff_sectors = capacity_sectors  # a disc-at-once burn uses the whole ATIP capacity
            if not eff_mid:
                eff_mid = atip["media_id"]  # a CD-R has no MID: the ATIP lead-in start names the dye maker
    is_dvd_rw = any(k in media_u for k in ("DVD-RW", "DVD+RW", "DVD-RAM"))
    is_dvd = (not is_bd and not is_cd) and (
        "DVD" in media_u or (eff_sectors is not None and 1_500_000 <= eff_sectors <= 4_500_000)
    )
    is_dl = (
        any(k in media_u for k in ("DL", "TL", "QL", "BDXL", "DUAL", "TRIPLE", "QUAD"))
        or extra.get("layers", 1) > 1
        or (is_bd and eff_sectors is not None and eff_sectors > 13_500_000)
        or (is_dvd and eff_sectors is not None and eff_sectors > 2_600_000)
    )

    is_lth = bool(
        is_bd
        and (
            extra.get("polarity_lth")
            or any(pat in mid_u for pat in _LTH_MID_PATTERNS)
            or "BD-R LTH" in combined
        )
    )
    is_htl = bool(
        is_bd
        and not is_bd_re
        and not is_lth
        and (
            extra.get("polarity_htl")
            or any(pat in mid_u for pat in _HTL_MID_PATTERNS)
            or "BD-R SRM" in combined
            or "BD-R" in media_u
        )
    )
    has_spare_areas = bool(
        is_bd
        and (
            extra.get("has_spare_areas")
            or (eff_sectors is not None and 11_000_000 <= eff_sectors <= 12_050_000)
        )
    )

    is_rewritable = is_bd_re or is_dvd_rw or is_cd_rw
    # Disc type never blocks a burn (owner rule, 2026-12-17): it only adds info notes. The one refusal is a
    # write-once disc that already holds data. A rewritable disc that holds data is let through.
    notes: list[str] = []
    packet_note: Optional[str] = None  # also sent apart: the burn dialog shows it once, in its capacity box
    if is_rewritable:
        notes.append("Rewritable discs give a dimmer, lower-contrast image than write-once discs.")
        if not is_blank:
            notes.append("This disc already holds data. Burning will overwrite it, or fail if the burn engine cannot write over it.")
    if is_bd and is_lth:
        notes.append(f"BD-R LTH (organic dye{', ' + eff_mid if eff_mid else ''}) is untested for holograms, results may vary. BD-R HTL is the measured choice.")
    if is_dl and (is_bd or is_dvd):
        notes.append("Dual-layer and multi-layer discs are untested for holograms, results may vary: the second layer's spiral runs the other way.")
    if is_bd and has_spare_areas:
        notes.append(
            f"This {'BD-RE' if is_bd_re else 'BD-R'} is formatted with spare areas (defect management), which can shift "
            "the picture. Untested, results may vary."
            + (" To format it again without them (this erases it): dvd+rw-format -force -ssa=none /dev/sr0" if is_bd_re else "")
        )
    if is_cd:
        notes.append(
            "CD takes 2D pictures (2D Art, Zoetrope), not holograms. The picture is etched in the data, and its contrast "
            "depends on the dye: Ritek Medical Aqua and Verbatim AZO are measured. CD-RW gives a fainter picture."
        )
        if (
            track_free_blocks and capacity_sectors and is_blank
            and abs(track_free_blocks / capacity_sectors - CD_PACKET_RATIO) < 0.01
        ):
            packet_note = (
                f"The drive counts {track_free_blocks:,} sectors for packet writing; a disc-at-once burn uses the whole "
                f"{capacity_sectors:,} (ATIP)."
            )
            notes.append(packet_note)

    if is_bd_re:
        mclass, info_title = "bd-re", "BD-RE (rewritable)"
    elif is_bd and is_lth:
        mclass, info_title = "bd-r-lth", "BD-R LTH"
    elif is_bd and is_dl:
        mclass, info_title = "bd-r-dl", "Multi-layer BD-R"
    elif is_bd and has_spare_areas:
        mclass, info_title = "bd-r-formatted", "BD-R with spare areas"
    elif is_dvd_rw:
        mclass, info_title = "dvd-rw", f"{eff_media or 'DVD-RW'} (rewritable)"
    elif is_dvd and is_dl:
        mclass, info_title = "dvd-r-dl", "Dual-layer DVD"
    elif is_cd:
        mclass, info_title = "cd", "CD-RW (2D pictures)" if is_cd_rw else "CD-R (2D pictures)"
    else:
        mclass, info_title = ("bd-r-htl" if is_bd else "dvd-r"), ""

    if not is_blank and not is_rewritable:
        status, allowed = "warn", False
        title = "Disc is Already Written (Not Blank)"
        detail = "A write-once disc that holds data cannot be written again. Insert a fresh blank disc before burning."
    elif notes:
        status, allowed = "info", True
        title = info_title
        detail = " ".join(notes)
    elif is_bd:
        status, allowed = "ok", True
        htl_note = "HTL verified" if any(p in mid_u for p in _HTL_MID_PATTERNS) or extra.get("polarity_htl") else "HTL assumed (unverified MID)"
        title = f"BD-R 25GB HTL Ready ({htl_note})"
        detail = (
            "Unformatted single-layer 25 GB BD-R ready for zero-spare-area sequential DAO burn "
            "(LBA 0 -> PSN 0x00100000, 0.32 µm TIR dark field)."
        )
    else:
        status, allowed = "ok", True
        title = f"{eff_media or 'DVD-R'} Ready"
        detail = "Blank single-layer DVD-R ready for DAO hologram burn at slowest supported speed."

    return {
        "status": status,
        "media_class": mclass,
        "format": "bdr" if is_bd else ("cd" if is_cd else ("dvd" if is_dvd else None)),
        "is_bdr": is_bd,
        "is_dvd": is_dvd,
        "is_cd": is_cd,
        "is_htl": is_htl,
        "is_lth": is_lth,
        "is_rewritable": is_rewritable,
        "is_dual_layer": is_dl,
        "has_spare_areas": has_spare_areas,
        "burn_allowed": allowed,
        "mid": eff_mid or None,
        "media_type": eff_media or None,
        "free_sectors": eff_sectors,
        "capacity_sectors": capacity_sectors,
        "capacity_source": capacity_source,
        "track_free_blocks": track_free_blocks,
        "title": title,
        "detail": detail,
        "packet_note": packet_note,
        "recommended_engine": pick_burn_engine("bdr" if is_bd else "cd" if is_cd else "dvd", is_rewritable),
        "recommended_speed": 2,
    }


def pick_burn_engine(media: Optional[str], rewritable: bool = False) -> str:
    """The burn program for Settings > Burner Engine "Automatic". xorriso for CD (growisofs cannot write it) and write-once
    BD-R (it writes without spare areas, which would shift the picture). growisofs for DVD and for a rewritable BD-RE:
    that is what the measured BD-RE discs were burned with."""
    if media == "cd" or (media == "bdr" and not rewritable):
        return "xorriso"
    return "growisofs"


def detect_iso_media_format(iso_path: Path, meta: Optional[dict[str, Any]] = None) -> str:
    """Detect whether an output ISO targets 'bdr', 'cd' or 'dvd'. A CD is never guessed from the size: it needs the
    meta `media_type`, a CD built-in preset, or the sidecar `<iso>.json` with `"format": "cd-rom-mode1-v1"`."""
    if meta:
        mt = str(meta.get("media_type") or "").lower()
        if mt in ("bdr", "bd-r", "bluray"):
            return "bdr"
        if mt in ("cd", "cd-r", "cd-rw"):
            return "cd"
        if mt in ("dvd", "dvd-r"):
            return "dvd"
        if is_bdr_preset(str(meta.get("preset") or "")):
            return "bdr"
    try:
        sidecar = iso_path.with_name(iso_path.name + ".json")
        if sidecar.is_file():
            doc = json.loads(sidecar.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and str(doc.get("format") or "").lower() == "cd-rom-mode1-v1":
                return "cd"
    except Exception:
        pass
    try:
        if iso_path.exists():
            # Any ISO > 4.71 GiB is definitively BD-R
            if iso_path.stat().st_size > 4_800_000_000:
                return "bdr"
            # Check PVD application / data preparer identifier at LBA 16
            with iso_path.open("rb") as fh:
                fh.seek(PVD_LBA * BYTES_PER_SECTOR)
                pvd = fh.read(BYTES_PER_SECTOR)
            if len(pvd) >= 702 and (b"BD-R" in pvd[446:702] or b"30190" in pvd[446:702]):
                return "bdr"
    except Exception:
        pass
    return "dvd"
