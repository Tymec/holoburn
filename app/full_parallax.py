"""Full-parallax planner and the HBFP1 phase atlas (experimental, M5.6; docs/specs/full-parallax.md).

Pure numpy: geometry, cell lattice, the per-cell phase retrieval (IFTA) and the file a disc layout reads. Not
wired into the app. `scripts/sim_full_parallax.py` imports from here, so the maths exists once.

Coordinates: disc mm, x right, y down toward the viewer (6 o'clock = +y), z up from the data side toward lamp
and eye. The lamp sits on the disc axis at (0, 0, lamp_mm). Frequencies are in cycles per um.

`Atlas.contrast` is the reference for the C# layout: one word in, light (+1) or dark (-1) out.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

TAU = 2 * np.pi


# ───────────────────────── media: everything that differs between DVD and BD ─────────────────────────


def _dvd_word_um(sectors=2297888, r_in=23.991460627731737, r_out=57.964893657925366, pitch_um=0.74) -> float:
    """Code word length of the measured preset verbatim-dvd-r-azo-43533 (area / pitch / channel bits)."""
    bit_mm = math.pi * (r_out ** 2 - r_in ** 2) / (pitch_um * 1e-3 * sectors * 38688)
    return 16 * bit_mm * 1e3


@dataclass(frozen=True)
class Medium:
    name: str
    atlas_id: int  # the medium byte of an HBFP1 file
    light: int  # byte written for light
    dark: int  # byte written for dark
    pitch_um: float  # track pitch
    word_um: float  # length of one controllable byte on the track
    r_inner_mm: float
    mark_um: float  # mark width across the track (box across)
    ecc: str  # "dvd": real DVD row/sector structure; "iid": a fixed share of random uncontrolled slots
    iid_uncontrolled: float = 0.0
    frame_slots: tuple[int, int] = (2, 93)  # (sync slots, slots per sync frame)

    @property
    def nyquist_t(self) -> float:
        return 0.5 / self.word_um

    @property
    def nyquist_r(self) -> float:
        return 0.5 / self.pitch_um


DVD = Medium("DVD-R", 1, 0x92, 0xA5, 0.74, _dvd_word_um(), 23.991460627731737, 0.35, "dvd")
# BD: 12 channel bits x 74.5 nm per byte. The ECC/shuffle structure is a placeholder: 13 % uncontrolled slots at
# random places (the real LDC/BIS interleave is in app/bluray.py and unchecked on a disc).
BD = Medium("BD-R", 2, 0x9E, 0x22, 0.32, 12 * 0.0745, 24.0, 0.15, "iid", 0.13, (2, 161))
MEDIA = {"dvd": DVD, "bd": BD}


def hash01(k: np.ndarray, salt: int = 0) -> np.ndarray:
    """Stable pseudo-random numbers in [0, 1) per integer (splitmix64).

    hash01(turn + 1) equals Scramble(turn) of cli-patch/TrackAlignmentLayout.cs.
    """
    with np.errstate(over="ignore"):
        h = (np.asarray(k).astype(np.uint64) + np.uint64(salt * 0x632BE59BD9B4E019 & 0xFFFFFFFFFFFFFFFF)) \
            * np.uint64(0x9E3779B97F4A7C15)
        h ^= h >> np.uint64(30)
        h *= np.uint64(0xBF58476D1CE4E5B9)
        h ^= h >> np.uint64(27)
        h *= np.uint64(0x94D049BB133111EB)
        h ^= h >> np.uint64(31)
    return (h >> np.uint64(11)).astype(np.float64) / float(1 << 53)


# ───────────────────────── grating equation ─────────────────────────


def g_req(px, py, lamp, ex, ey, ez, lam_um):
    """Frequency (cycles/um, disc plane) a cell at (px, py) needs to send lamp light into an eye at (ex, ey, ez)."""
    lx, ly, lz = lamp
    ix, iy, iz = px - lx, py - ly, -lz
    ni = np.sqrt(ix * ix + iy * iy + iz * iz)
    ox, oy, oz = ex - px, ey - py, ez
    no = np.sqrt(ox * ox + oy * oy + oz * oz)
    return (ox / no - ix / ni) / lam_um, (oy / no - iy / ni) / lam_um


def cycles(x, y, lamp_mm, ex, ey, eye_mm, lam_um):
    """Zone-plate phase in cycles at disc points (mm) for the axis lamp and an eye: (|P-L| + |P-E|) / lam."""
    return (np.sqrt(x * x + y * y + lamp_mm * lamp_mm)
            + np.sqrt((x - ex) ** 2 + (y - ey) ** 2 + eye_mm * eye_mm)) / (lam_um * 1e-3)


def lattice_phases(x, y, lamp_mm, eyes, steps, eye_mm, lam_um):
    """(c00, p1, p2) in cycles at disc points (mm): the zone plate phase of view (0, 0) and its step per view.

    The lattice is pinned at the middle of the viewing zone and its steps are taken across the whole zone,
    because it is straight and the eye places are not: a lattice taken from view (0, 0) and its two neighbours
    misses the far views by 1.4 mm, more than a 0.2 mm cell can resolve (1.3 mm). This one misses by 0.3 mm.
    """
    ac, bc, su, sv = steps
    mid, left, right, near, far = (cycles(x, y, lamp_mm, *e, eye_mm, lam_um) for e in eyes)
    p1, p2 = (right - left) / su, (far - near) / sv
    return mid - ac * p1 - bc * p2, p1, p2


# ───────────────────────── planner ─────────────────────────


@dataclass
class Setup:
    medium: Medium = DVD
    lamp_mm: float = 300.0  # lamp height above the hub
    lamp_diam_mm: float = 5.0  # emitter (or diffuser) diameter
    eye_mm: float = 500.0  # eye height above the disc
    pupil_mm: float = 4.0
    lam0_um: float = 0.53  # design wavelength (green LED)
    cell_mm: float = 0.2  # hogel size
    nh: int = 9  # views left/right
    nv: int = 11  # views toward/away (rows)
    view_dx: float = 7.0  # view spacing at the eye, mm
    view_dy: float = 7.0
    eye0: tuple[float, float] = (-28.0, 0.0)  # eye position of view (0, 0)
    torus: int = 32  # phase table size per cell
    guard: int = 2  # dark slots kept around the viewing zone
    ifta_iters: int = 30
    view_power: float = 0.0  # light per lit view (eta); 0 = 0.75 / most lit views of any cell
    # the rest is only used by the simulator
    sigma_t_um: float = 0.6  # random per-turn wander along the track (from the Track Alignment fit)
    sigma_r_um: float = 0.05  # across (guess)
    glare: float = 3.0  # lamp mirror image brightness, eta units (guess)
    floor_eta: float = 0.0  # white background per frequency sample (eta); 0 = uncontrolled words only.
    # run_sheet measures it word by word (uncontrolled words + higher harmonics + twin leftovers) and sets it.

    def eye(self, a, b):
        return self.eye0[0] + a * self.view_dx, self.eye0[1] + b * self.view_dy

    def lattice(self):
        """(eyes, steps) that fix every cell's view lattice, see `lattice_phases`.

        eyes = (middle, left, right, near, far) places, steps = (ac, bc, su, sv): the middle view's index and
        how many view steps lie between left and right, and between near and far.
        """
        ac, bc = (self.nh - 1) / 2, (self.nv - 1) / 2
        su, sv = max(self.nh - 1, 1), max(self.nv - 1, 1)
        eyes = (self.eye(ac, bc), self.eye(ac - su / 2, bc), self.eye(ac + su / 2, bc),
                self.eye(ac, bc - sv / 2), self.eye(ac, bc + sv / 2))
        return eyes, (ac, bc, float(su), float(sv))


@dataclass
class Scene:
    """The Direction Test's side 2 object: a cross floating in front of a square frame (cli-patch/DirectionTestLayout.cs)."""
    centre: tuple[float, float] = (0.0, 41.0)
    look_from: tuple[float, float] = (0.0, 35.0)  # cross centred in the frame from here
    cross_half: float = 3.5
    frame_half: float = 7.0
    stroke: float = 1.4
    near: float = 15.0  # mm in front of the disc
    far: float = -15.0  # mm behind it
    half: float = 10.0  # picture box half size, mm

    def hogels(self, cell):
        n = int(round(2 * self.half / cell))
        c = (np.arange(n) + 0.5) * cell - self.half
        X, Y = np.meshgrid(c + self.centre[0], c + self.centre[1])
        return X.ravel(), Y.ravel(), n

    def seen(self, px, py, ex, ey, eye_mm):
        """Whether the line from the eye through each disc point hits the cross or the frame."""
        def at(h):
            k = h / eye_mm
            qx, qy = px + (ex - px) * k, py + (ey - py) * k
            sc = (eye_mm - h) / eye_mm
            cx = self.look_from[0] + (self.centre[0] - self.look_from[0]) * sc
            cy = self.look_from[1] + (self.centre[1] - self.look_from[1]) * sc
            return qx - cx, qy - cy
        u, v = at(self.near)
        cross = ((np.abs(u) < self.stroke / 2) & (np.abs(v) < self.cross_half)) | \
                ((np.abs(v) < self.stroke / 2) & (np.abs(u) < self.cross_half))
        u, v = at(self.far)
        edge = np.maximum(np.abs(u), np.abs(v))
        frame = (edge < self.frame_half) & (edge >= self.frame_half - self.stroke)
        return cross | frame


def view_masks(setup: Setup, scene: Scene, hx, hy) -> np.ndarray:
    """(H, nv, nh) bool: which views see each cell lit."""
    m = np.zeros((len(hx), setup.nv, setup.nh), bool)
    for b in range(setup.nv):
        for a in range(setup.nh):
            ex, ey = setup.eye(a, b)
            m[:, b, a] = scene.seen(hx, hy, ex, ey, setup.eye_mm)
    return m


def cell_lattice(setup: Setup, hx, hy):
    """Per cell: carrier of view (0,0) and the lattice steps u (next view right) and w (next row), cycles/um."""
    L = (0.0, 0.0, setup.lamp_mm)
    eyes, (ac, bc, su, sv) = setup.lattice()
    mid, left, right, near, far = (np.stack(g_req(hx, hy, L, *e, setup.eye_mm, setup.lam0_um), -1) for e in eyes)
    u, w = (right - left) / su, (far - near) / sv
    return mid - ac * u - bc * w, u, w


def conj_coords(setup: Setup, hx, hy):
    """Lattice coordinates (A, B) of 2 * g00 per cell.

    A binary pattern has the twin (conjugate) order too: table slot (a, b) also sends light to
    -(g00 + a u + b w), which is view (a', b') when (a, b) = (-A - a', -B - b').
    """
    g00, u, w = cell_lattice(setup, hx, hy)
    det = u[:, 0] * w[:, 1] - u[:, 1] * w[:, 0]
    dx, dy = 2 * g00[:, 0], 2 * g00[:, 1]
    return (dx * w[:, 1] - dy * w[:, 0]) / det, (u[:, 0] * dy - u[:, 1] * dx) / det


def plan_cells(setup: Setup, masks: np.ndarray, hx=None, hy=None, seed: int = 1, batch: int = 2048,
               twin_guard: bool = True, p_view=None):
    """Phase tables per cell (H, n, n) complex exp(i arg Z) and their view powers (H, n, n) = |FFT2|^2.

    Lattice slot (a, b) sits at torus index [b mod n, a mod n]. Lit views get a fixed power each, unlit views
    in the zone and a guard band around it get none, everything else is free (light thrown outside the zone),
    except (twin_guard) the free slots whose twin order lands on the zone + guard: those are kept dark too.

    p_view is the light asked for per lit view: one number, or one per cell. None = setup.view_power, else
    0.75 / most lit views of any cell.
    """
    n, g = setup.torus, setup.guard
    H = masks.shape[0]
    if p_view is None:
        p_view = setup.view_power or 0.75 / max(1, int(masks.reshape(H, -1).sum(1).max()))
    power = np.broadcast_to(np.asarray(p_view, float), (H,))
    zone = np.zeros((n, n), bool)
    for b in range(-g, setup.nv + g):
        for a in range(-g, setup.nh + g):
            zone[b % n, a % n] = True
    con_all = np.broadcast_to(zone, (H, n, n)).copy()
    if twin_guard and hx is not None:
        A, B = conj_coords(setup, hx, hy)
        hidx = np.arange(H)
        for b in range(-g, setup.nv + g):
            for a in range(-g, setup.nh + g):
                for fa in (np.floor, np.ceil):
                    for fb in (np.floor, np.ceil):
                        ia = fa(-A - a).astype(int) % n
                        ib = fb(-B - b).astype(int) % n
                        con_all[hidx, ib, ia] = True
    rng = np.random.default_rng(seed)
    U_all = np.empty((H, n, n), np.complex64)
    P_all = np.empty((H, n, n), np.float32)
    for s in range(0, H, batch):
        T = np.zeros((min(batch, H - s), n, n))
        mm = masks[s:s + batch]
        con = con_all[s:s + batch]
        T[:, :setup.nv, :setup.nh] = np.sqrt(power[s:s + batch])[:, None, None] * mm
        C = T * np.exp(1j * TAU * rng.random(T.shape))
        C[~con] = 0.05 * np.exp(1j * TAU * rng.random(int((~con).sum())))
        for _ in range(setup.ifta_iters):
            Z = np.fft.ifft2(C)
            U = np.exp(1j * np.angle(Z))
            C = np.fft.fft2(U) / (n * n)
            C[con] = T[con] * np.exp(1j * np.angle(C[con]))
        Z = np.fft.ifft2(C)
        U = np.exp(1j * np.angle(Z))
        C = np.fft.fft2(U) / (n * n)
        U_all[s:s + batch] = U
        P_all[s:s + batch] = np.abs(C) ** 2
    return U_all, P_all, p_view


def phase_codes(U: np.ndarray, bits: int) -> np.ndarray:
    """arg U as the unsigned integers an atlas stores: round(arg / 2 pi * 2^bits) mod 2^bits."""
    levels = 1 << bits
    return (np.rint(np.angle(U) / TAU * levels).astype(np.int64) % levels).astype(np.uint8)


# ───────────────────────── phase atlas HBFP1 ─────────────────────────
# Little-endian throughout. The byte layout is in docs/specs/full-parallax.md, "The phase atlas file".

MAGIC = b"HBFP1"
VERSION = 1
HEADER = struct.Struct("<5sBBBBBHHHddd")  # 40 bytes
PATCH = struct.Struct("<ddddddII")  # 56 bytes
BLOCK = struct.Struct("<dddIIII10d4dII")  # 160 bytes
RANDOM_PER_TURN = 1  # patch flag


@dataclass(frozen=True)
class Patch:
    """An annular sector written as one zone plate aimed at one eye position.

    Clock angles are atan2(x, y) in degrees: 0 at 6 o'clock, +90 at 3 o'clock.
    """
    r_in: float
    r_out: float
    clock_deg: float
    half_deg: float
    ex: float
    ey: float
    flags: int = 0

    def covers(self, x, y):
        r = np.hypot(x, y)
        off = (np.degrees(np.arctan2(x, y)) - self.clock_deg + 180.0) % 360.0 - 180.0
        return (r >= self.r_in) & (r < self.r_out) & (off >= -self.half_deg) & (off < self.half_deg)


@dataclass
class Block:
    """A grid of planned cells that share one view lattice. All positions are disc coordinates.

    lit is (ny, nx) bool; codes is (lit cells, n, n) in the order of the lit cells, row by row. codes[cell][j2, j1]
    is the phase for lattice position j1 = floor(frac(-p1) n), j2 = floor(frac(-p2) n), with p1 and p2 from
    `lattice_phases(..., eyes, steps, ...)`.
    """
    x0: float  # corner of cell (0, 0) with the smallest x and y
    y0: float
    cell_mm: float
    nh: int  # views of the plan, for information and checks; the lattice comes from eyes and steps
    nv: int
    eyes: tuple  # Setup.lattice(): (middle, left, right, near, far), each (x, y) mm
    steps: tuple  # (ac, bc, su, sv)
    lit: np.ndarray
    codes: np.ndarray

    @property
    def nx(self) -> int:
        return self.lit.shape[1]

    @property
    def ny(self) -> int:
        return self.lit.shape[0]


@dataclass
class Atlas:
    medium: Medium = DVD
    bits: int = 4  # per phase: 4 or 8
    n: int = 32  # phase table size per cell
    lam_um: float = 0.53
    lamp_mm: float = 300.0
    eye_mm: float = 500.0
    patches: list[Patch] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)

    def contrast(self, x, y, theta) -> np.ndarray:
        """+1 (light byte) or -1 (dark byte) for code words centred at (x, y) mm with spiral angle theta (rad).

        The first patch that covers a word wins, then the first block whose lit cell holds it; the rest is dark.
        """
        x, y, theta = (np.atleast_1d(np.asarray(v, float)) for v in (x, y, theta))
        out = np.full(x.shape, -1.0)
        free = np.ones(x.shape, bool)

        def write(sel, phase_cycles):
            out[sel] = np.where(np.cos(TAU * phase_cycles) >= 0, 1.0, -1.0)
            free[sel] = False

        for p in self.patches:
            sel = np.nonzero(free & p.covers(x, y))[0]
            if not len(sel):
                continue
            q = 0.0
            if p.flags & RANDOM_PER_TURN:
                q = hash01(np.floor(theta[sel] / TAU).astype(np.int64) + 1)
            write(sel, q - cycles(x[sel], y[sel], self.lamp_mm, p.ex, p.ey, self.eye_mm, self.lam_um))
        for b in self.blocks:
            i = np.floor((x - b.x0) / b.cell_mm).astype(np.int64)
            j = np.floor((y - b.y0) / b.cell_mm).astype(np.int64)
            sel = np.nonzero(free & (i >= 0) & (i < b.nx) & (j >= 0) & (j < b.ny))[0]
            sel = sel[b.lit[j[sel], i[sel]]]
            if not len(sel):
                continue
            rank = (np.cumsum(b.lit.ravel()) - 1)[j[sel] * b.nx + i[sel]]
            c00, p1, p2 = lattice_phases(x[sel], y[sel], self.lamp_mm, b.eyes, b.steps, self.eye_mm, self.lam_um)
            j1 = np.floor(((-p1) % 1.0) * self.n).astype(np.int64) % self.n
            j2 = np.floor(((-p2) % 1.0) * self.n).astype(np.int64) % self.n
            write(sel, b.codes[rank, j2, j1] / (1 << self.bits) - c00)
        return out

    def byte_at(self, x, y, theta) -> np.ndarray:
        return np.where(self.contrast(x, y, theta) > 0, self.medium.light, self.medium.dark).astype(np.uint8)


def write_atlas(path, atlas: Atlas) -> None:
    n, bits = atlas.n, atlas.bits
    if bits not in (4, 8):
        raise ValueError("phase bits must be 4 or 8")
    if n < 2 or n % 2:
        raise ValueError("the table size must be even")
    with open(path, "wb") as f:
        f.write(HEADER.pack(MAGIC, VERSION, atlas.medium.atlas_id, bits, atlas.medium.light, atlas.medium.dark,
                            n, len(atlas.blocks), len(atlas.patches), atlas.lam_um, atlas.lamp_mm, atlas.eye_mm))
        for p in atlas.patches:
            f.write(PATCH.pack(p.r_in, p.r_out, p.clock_deg, p.half_deg, p.ex, p.ey, p.flags, 0))
        for b in atlas.blocks:
            codes = np.asarray(b.codes, np.uint8)
            count = int(b.lit.sum())
            if codes.shape != (count, n, n) or (count and int(codes.max()) >= 1 << bits):
                raise ValueError(f"block codes {codes.shape} do not fit {count} lit cells of {n} x {n}, {bits} bits")
            f.write(BLOCK.pack(b.x0, b.y0, b.cell_mm, b.nx, b.ny, b.nh, b.nv,
                               *(v for e in b.eyes for v in e), *b.steps, count, 0))
            f.write(np.asarray(b.lit, np.uint8).tobytes())
            if bits == 4:
                flat = codes.reshape(count, n * n)
                codes = flat[:, 0::2] | (flat[:, 1::2] << 4)  # even index in the low half
            f.write(codes.tobytes())


def read_atlas(path) -> Atlas:
    with open(path, "rb") as f:
        def take(size):
            data = f.read(size)
            if len(data) != size:
                raise ValueError("atlas file is cut short")
            return data

        magic, version, medium_id, bits, light, dark, n, n_blocks, n_patches, lam, lamp, eye = \
            HEADER.unpack(take(HEADER.size))
        if magic != MAGIC or version != VERSION:
            raise ValueError(f"not an HBFP1 version {VERSION} atlas")
        medium = next((m for m in MEDIA.values() if (m.atlas_id, m.light, m.dark) == (medium_id, light, dark)), None)
        if medium is None or bits not in (4, 8) or n < 2 or n % 2:
            raise ValueError("atlas header has an unknown medium, byte pair, phase size or table size")
        atlas = Atlas(medium, bits, n, lam, lamp, eye)
        for _ in range(n_patches):
            values = PATCH.unpack(take(PATCH.size))
            atlas.patches.append(Patch(*values[:7]))
        for _ in range(n_blocks):
            x0, y0, cell, nx, ny, nh, nv, *rest = BLOCK.unpack(take(BLOCK.size))
            eyes, steps, count = tuple(zip(rest[0:10:2], rest[1:10:2])), tuple(rest[10:14]), rest[14]
            lit = np.frombuffer(take(nx * ny), np.uint8).reshape(ny, nx).astype(bool)
            if int(lit.sum()) != count:
                raise ValueError("atlas block: lit count does not match its flags")
            raw = np.frombuffer(take(count * n * n * bits // 8), np.uint8)
            if bits == 4:
                raw = np.stack([raw & 15, raw >> 4], -1)
            atlas.blocks.append(Block(x0, y0, cell, nh, nv, eyes, steps, lit,
                                      raw.reshape(count, n, n).copy()))
        if f.read(1):
            raise ValueError("atlas file has bytes left over")
    return atlas
