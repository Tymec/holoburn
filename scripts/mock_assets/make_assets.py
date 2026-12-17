#!/usr/bin/env python3
"""Fake assets for the HoloBurn mock drive and the bug bash (docs/specs/mock-drive.md, section 5).

Everything is made by code: no downloads, no licences, nothing from anybody else. The same run always gives the same
bytes (fixed seed, fixed zip dates, bit-exact ffmpeg flags, no timestamps), and MANIFEST.sha256 lists the hashes.

    python scripts/mock_assets/make_assets.py                  # writes scripts/mock_assets/out/
    python scripts/mock_assets/make_assets.py --out /tmp/x     # somewhere else
    python scripts/mock_assets/make_assets.py --update-catalogue   # also rewrite scripts/mock_assets/catalogue.json

Needs numpy, Pillow and trimesh (all in the app image); ffmpeg for the MP3, FLAC tone and MP4 (those are skipped with a
warning when it is missing). Output is about 15 MB.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import struct
import subprocess
import sys
import time
import wave
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
SEED = 20261217
RNG = lambda salt=0: np.random.default_rng(SEED + salt)  # noqa: E731
HAVE_FFMPEG = shutil.which("ffmpeg") is not None

# --------------------------------------------------------------------------------------------- registry


@dataclass
class Asset:
    id: str
    files: list[str]  # relative to the output folder; a set lists all of its files
    kind: str
    scenario: str
    tab: str  # the HoloBurn tab or feature it exercises
    via: str  # how it gets into the app: library | library+depth | compound:<kind> | mixtape
    how: str  # how it was made
    expect: str = "ok"  # "ok", or "error" for an item that must be refused on purpose
    needs_ffmpeg: bool = False
    build: Callable[[Path], None] = field(default=lambda out: None, repr=False)


ASSETS: list[Asset] = []


def asset(id, files, kind, scenario, tab, via, how, expect="ok", needs_ffmpeg=False):
    def deco(fn):
        ASSETS.append(Asset(id, [files] if isinstance(files, str) else list(files), kind, scenario, tab, via, how, expect, needs_ffmpeg, fn))
        return fn

    return deco


# --------------------------------------------------------------------------------------------- mesh helpers


def _trimesh():
    import trimesh

    return trimesh


def write_obj(path: Path, verts, faces, normals=None, comment="HoloBurn mock asset") -> None:
    """A plain OBJ. With `normals` (one per face) the faces are written as v//vn, without them only v and f."""
    lines = [f"# {comment}"]
    lines += [f"v {x:.5f} {y:.5f} {z:.5f}" for x, y, z in verts]
    if normals is not None:
        lines += [f"vn {x:.5f} {y:.5f} {z:.5f}" for x, y, z in normals]
        lines += [f"f {a + 1}//{i + 1} {b + 1}//{i + 1} {c + 1}//{i + 1}" for i, (a, b, c) in enumerate(faces)]
    else:
        lines += [f"f {a + 1} {b + 1} {c + 1}" for a, b, c in faces]
    path.write_text("\n".join(lines) + "\n", encoding="ascii")


def box_mesh(sx: float, sy: float, sz: float):
    """Verts and 12 triangles of a box centred on the origin (outward winding), plus one normal per triangle."""
    v = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], dtype=float) * (sx / 2, sy / 2, sz / 2)
    # indices: bit 2 = x, bit 1 = y, bit 0 = z
    quads = [  # (four corners, outward normal)
        ((0, 1, 3, 2), (-1, 0, 0)), ((4, 6, 7, 5), (1, 0, 0)),
        ((0, 4, 5, 1), (0, -1, 0)), ((2, 3, 7, 6), (0, 1, 0)),
        ((0, 2, 6, 4), (0, 0, -1)), ((1, 5, 7, 3), (0, 0, 1)),
    ]
    faces, normals = [], []
    for (a, b, c, d), n in quads:
        faces += [(a, b, c), (a, c, d)]
        normals += [n, n]
    return v, np.array(faces), np.array(normals, dtype=float)


def _coloured(mesh, rgb):
    mesh.visual.vertex_colors = np.tile(np.array([*rgb, 255], dtype=np.uint8), (len(mesh.vertices), 1))
    return mesh


def _capsule(p0, p1, r, rgb):
    tm = _trimesh()
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    d = p1 - p0
    length = float(np.linalg.norm(d))
    m = tm.creation.capsule(height=max(length, 1e-3), radius=r, count=[12, 16])
    m.apply_transform(tm.geometry.align_vectors([0, 0, 1], d / length))
    m.apply_translation((p0 + p1) / 2)
    return _coloured(m, rgb)


def _ball(c, r, rgb, squash=(1, 1, 1)):
    m = _trimesh().creation.uv_sphere(radius=r, count=[16, 24])
    m.apply_scale(squash)
    m.apply_translation(c)
    return _coloured(m, rgb)


def _tube(c, r, h, rgb):
    m = _trimesh().creation.cylinder(radius=r, height=h, sections=32)
    m.apply_translation(c)
    return _coloured(m, rgb)


def _cone(c, r, h, rgb):
    m = _trimesh().creation.cone(radius=r, height=h, sections=32)
    m.apply_translation(c)
    return _coloured(m, rgb)


def _glb_yup(parts, path: Path) -> None:
    """Merge the parts (built Z up, facing -Y) and write a GLB with Y up facing +Z."""
    tm = _trimesh()
    m = tm.util.concatenate(parts)
    m.apply_transform(tm.transformations.rotation_matrix(-math.pi / 2, [1, 0, 0]))
    path.write_bytes(m.export(file_type="glb"))


SKIN, BLACK, WHITE, RED, GOLD = (236, 190, 150), (30, 30, 34), (245, 245, 245), (196, 30, 36), (230, 190, 60)


def figure_parts(santa: bool):
    """A figure from spheres and capsules, about 40 mm tall. santa=True dresses it in red and white with a hat."""
    shirt, trousers, boots = ((RED, RED, BLACK) if santa else ((70, 120, 200), (50, 60, 90), (90, 60, 40)))
    parts = [
        _capsule((-2.6, 0, 4), (-2.6, 0, 12), 2.3, trousers), _capsule((2.6, 0, 4), (2.6, 0, 12), 2.3, trousers),
        _ball((-2.6, -0.8, 1.6), 2.5, boots, (1, 1.5, 0.7)), _ball((2.6, -0.8, 1.6), 2.5, boots, (1, 1.5, 0.7)),
        _ball((0, 0, 20), 6.3, shirt, (1, 0.85, 1.35)),
        _capsule((-6.0, 0, 25), (-9.5, -2.0, 17), 1.8, shirt), _capsule((6.0, 0, 25), (9.5, -2.0, 17), 1.8, shirt),
        _ball((-9.7, -2.2, 16.2), 1.9, WHITE if santa else SKIN), _ball((9.7, -2.2, 16.2), 1.9, WHITE if santa else SKIN),
        _ball((0, 0, 31.5), 4.6, SKIN),
        _ball((-1.7, -4.1, 32.4), 0.55, BLACK), _ball((1.7, -4.1, 32.4), 0.55, BLACK),
        _ball((0, -4.8, 31.0), 0.8, (225, 120, 110)),
    ]
    if santa:
        parts += [
            _tube((0, 0, 14.6), 6.0, 1.6, BLACK), _tube((0, -0.2, 14.6), 6.05, 1.65, BLACK), _ball((0, -5.8, 14.6), 1.4, GOLD, (1, 0.4, 1)),
            _tube((0, 0, 8.2), 5.0, 1.2, WHITE),
            _ball((0, -2.4, 28.2), 4.2, WHITE, (1.05, 0.9, 0.9)),  # beard
            _ball((0, -4.3, 30.2), 1.6, WHITE, (2.2, 0.8, 0.7)),  # moustache
            _tube((0, 0, 35.2), 4.9, 1.6, WHITE),  # hat brim
            _cone((0, 0, 40.0), 4.4, 9.0, RED),
            _ball((2.2, 0, 44.6), 1.4, WHITE),  # pom
            _ball((-5.5, 4.0, 22.0), 5.0, (120, 80, 40), (1, 0.8, 1.1)),  # sack
        ]
    return parts


# --------------------------------------------------------------------------------------------- models


@asset("cube", "cube.obj", "model", "3 copies of a model on one disc", "3D Hologram (copies, Disc ID)", "library",
       "box, 12 triangles, with normals, written by hand")
def _cube(out: Path):
    v, f, n = box_mesh(10, 10, 10)
    write_obj(out / "cube.obj", v, f, n, "cube 10 mm, 12 triangles")


@asset("torus", "torus.stl", "model", "BD-R whole disc: pick a BD-R preset and the Whole Disc card; or torus at 26 mm, then move it to the rim until the disc-ID warning shows",
       "3D Hologram (BD-R, Whole Disc, Disc ID)", "library", "parametric torus, 4096 triangles, binary STL")
def _torus(out: Path):
    big_r, small_r, nu, nv = 10.0, 3.5, 64, 32
    u = np.linspace(0, 2 * np.pi, nu, endpoint=False)[:, None]
    w = np.linspace(0, 2 * np.pi, nv, endpoint=False)[None, :]
    x = (big_r + small_r * np.cos(w)) * np.cos(u)
    y = (big_r + small_r * np.cos(w)) * np.sin(u)
    z = small_r * np.sin(w) + 0 * u
    v = np.stack([x, y, z], -1)
    tris = []
    for i in range(nu):
        for j in range(nv):
            a, b, c, d = v[i, j], v[(i + 1) % nu, j], v[(i + 1) % nu, (j + 1) % nv], v[i, (j + 1) % nv]
            tris += [(a, b, c), (a, c, d)]
    buf = bytearray(b"HoloBurn mock asset: torus".ljust(80, b" ") + struct.pack("<I", len(tris)))
    for a, b, c in tris:
        nrm = np.cross(b - a, c - a)
        nrm = nrm / (np.linalg.norm(nrm) or 1.0)
        buf += struct.pack("<12fH", *nrm, *a, *b, *c, 0)
    (out / "torus.stl").write_bytes(bytes(buf))


@asset("figure", "figure.glb", "model", "a model covering the whole disc (Whole Disc card)", "3D Hologram (Whole Disc)", "library",
       "spheres and capsules merged (head, body, arms, legs), vertex colours, GLB")
def _figure(out: Path):
    _glb_yup(figure_parts(False), out / "figure.glb")


@asset("santa", "santa.glb", "model", "a santa hologram covering most of the disc with Christmas music on a Mixtape so the music can play in a player",
       "3D Hologram + Mixtape", "library", "the figure in red and white with a cone hat, beard, belt and sack, vertex colours, GLB")
def _santa(out: Path):
    _glb_yup(figure_parts(True), out / "santa.glb")


@asset("thin-plate", "thin-plate.obj", "model", "near-flat model: auto-level and depth range edge cases", "3D Hologram (Auto-level, depth range)",
       "library", "box 40 x 30 x 0.2 mm, with normals")
def _plate(out: Path):
    v, f, n = box_mesh(40, 30, 0.2)
    write_obj(out / "thin-plate.obj", v, f, n, "plate 40 x 30 x 0.2 mm")


@asset("long-bar", "long-bar.obj", "model", "a model with a bad aspect: a bar 40 times longer than it is thick, fitted on the disc",
       "3D Hologram (layout, aspect warnings)", "library", "box 120 x 3 x 3 mm, with normals")
def _bar(out: Path):
    v, f, n = box_mesh(120, 3, 3)
    write_obj(out / "long-bar.obj", v, f, n, "bar 120 x 3 x 3 mm")


@asset("no-normals", "no-normals.obj", "model", "a model with no normals: shading and thumbnail must still work", "3D Hologram (shader, thumbnail)",
       "library", "icosphere, 320 triangles, only v and f lines (no vn, no vt)")
def _no_normals(out: Path):
    m = _trimesh().creation.icosphere(subdivisions=2, radius=8.0)
    write_obj(out / "no-normals.obj", m.vertices, m.faces, None, "icosphere without normals")


@asset("big-mesh", "big-mesh.ply", "model", "optimize / decimation prompt on import, preview quality setting", "Asset Library (auto-optimize), 3D Hologram",
       "library", "icosphere with 327,680 triangles, binary PLY (about 6 MB)")
def _big(out: Path):
    m = _trimesh().creation.icosphere(subdivisions=7, radius=10.0)
    (out / "big-mesh.ply").write_bytes(m.export(file_type="ply"))


@asset("broken", "broken.obj", "model", "import error text for a damaged model", "Asset Library (import error)", "library",
       "cube.obj cut off inside the vertex list, so no triangles survive", expect="error")
def _broken(out: Path):
    v, f, n = box_mesh(10, 10, 10)
    write_obj(out / "broken.obj", v, f, n)
    text = (out / "broken.obj").read_text()
    cut = text.index("vn ") + 5  # inside the first normal
    (out / "broken.obj").write_text(text[:cut].replace("\nf ", "\n"), encoding="ascii")


# --------------------------------------------------------------------------------------------- images


def png(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", compress_level=9)


def _font(size: int):
    return ImageFont.load_default(size=size)


@asset("photo-orb", "photo-orb.png", "image", "photo with a depth map: attach photo-orb-depth.png, then make a hologram with 3 views",
       "Asset Library (image + depth), 3D Hologram", "library", "shaded sphere on a gradient, 512 px, numpy")
def _orb(out: Path):
    n = 512
    ys, xs = np.mgrid[0:n, 0:n].astype(float)
    cx = cy = n / 2
    r = 190.0
    dx, dy = (xs - cx) / r, (ys - cy) / r
    rr = dx**2 + dy**2
    inside = rr < 1.0
    dz = np.sqrt(np.clip(1 - rr, 0, 1))
    light = np.array([-0.5, -0.6, 0.62])
    light /= np.linalg.norm(light)
    lam = np.clip(dx * light[0] + dy * light[1] + dz * light[2], 0, 1)
    spec = np.clip(lam, 0, 1) ** 40
    base = np.array([210.0, 90.0, 60.0])
    img = np.zeros((n, n, 3))
    bg = np.linspace(40, 120, n)[:, None] * np.array([0.7, 0.85, 1.0])[None, :]
    img[:] = bg[:, None, :]
    shade = (0.2 + 0.8 * lam)[..., None] * base + 255 * spec[..., None] * 0.6
    img = np.where(inside[..., None], shade, img)
    png(Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "RGB"), out / "photo-orb.png")
    depth = np.where(inside, 40 + 215 * dz, 0)
    png(Image.fromarray(depth.astype(np.uint8), "L"), out / "photo-orb-depth.png")


ASSETS.append(Asset("photo-orb-depth", ["photo-orb-depth.png"], "depth map", "the true depth of photo-orb.png (white is near): attach it, or compare with Estimate depth",
                    "Asset Library (Attach depth map)", "library+depth", "sphere height, 8-bit grey, made together with photo-orb.png"))


@asset("photo-street", "photo-street.jpg", "image", "estimate depth (local) on a photo without a depth map", "Asset Library (Estimate depth)", "library",
       "procedural street in perspective with noise, JPEG, 640 x 480")
def _street(out: Path):
    w, h = 640, 480
    im = Image.new("RGB", (w, h), (150, 190, 230))
    d = ImageDraw.Draw(im)
    vx, vy = w // 2, 200
    d.rectangle([0, vy, w, h], fill=(90, 90, 96))
    d.polygon([(0, vy), (vx - 40, vy), (0, h)], fill=(170, 140, 120))
    d.polygon([(w, vy), (vx + 40, vy), (w, h)], fill=(160, 150, 140))
    for i, (x0, col) in enumerate([(30, (200, 120, 90)), (110, (120, 150, 190)), (190, (210, 190, 120))]):
        top = vy - 90 + i * 25
        d.polygon([(x0, vy + 30 - i * 5), (x0 + 60 - i * 12, vy + 20), (x0 + 60 - i * 12, top), (x0, top - 30 + i * 8)], fill=col)
    for i in range(1, 14):  # road markings getting smaller towards the vanishing point
        t = i / 14
        y = vy + (h - vy) * t**2
        half = 4 + 40 * t**2
        d.polygon([(vx - half / 2, y), (vx + half / 2, y), (vx + half / 3, y - 6 * t - 1), (vx - half / 3, y - 6 * t - 1)], fill=(235, 235, 235))
    for k in range(-6, 7):
        d.line([(vx, vy), (vx + k * 300, h)], fill=(70, 70, 78), width=1)
    arr = np.asarray(im).astype(float) + RNG(1).normal(0, 4, (h, w, 1))
    Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).save(out / "photo-street.jpg", "JPEG", quality=85, optimize=False)


def _render_cube(yaw_deg: float, size: int = 384) -> Image.Image:
    v, f, _ = box_mesh(2, 2, 2)
    yaw, pitch = math.radians(yaw_deg), math.radians(22)
    ry = np.array([[math.cos(yaw), 0, math.sin(yaw)], [0, 1, 0], [-math.sin(yaw), 0, math.cos(yaw)]])
    rx = np.array([[1, 0, 0], [0, math.cos(pitch), -math.sin(pitch)], [0, math.sin(pitch), math.cos(pitch)]])
    p = v @ ry.T @ rx.T + np.array([0, 0, 6.0])
    sx = size / 2 + p[:, 0] / p[:, 2] * size * 1.6
    sy = size / 2 - p[:, 1] / p[:, 2] * size * 1.6
    im = Image.new("RGB", (size, size), (24, 26, 40))
    d = ImageDraw.Draw(im)
    order = sorted(range(len(f)), key=lambda i: -p[f[i]][:, 2].mean())
    for i in order:
        a, b, c = p[f[i]]
        nrm = np.cross(b - a, c - a)
        if nrm[2] > 0:  # facing away
            continue
        nrm /= np.linalg.norm(nrm)
        lam = 0.3 + 0.7 * abs(float(nrm @ np.array([0.3, 0.5, -0.8]) / np.linalg.norm([0.3, 0.5, 0.8])))
        col = tuple(int(c_ * lam) for c_ in (230, 170, 60))
        d.polygon([(sx[j], sy[j]) for j in f[i]], fill=col)
    return im


@asset("sbs-cubes", "sbs-cubes.png", "stereo pair", "SBS import as a Stereo asset, then swap eyes", "Asset Library (Stereo SBS), 3D Hologram", "compound:stereo",
       "two renders of a cube 6 degrees apart, side by side, 768 x 384")
def _sbs(out: Path):
    left, right = _render_cube(25 - 3), _render_cube(25 + 3)
    sbs = Image.new("RGB", (768, 384))
    sbs.paste(left, (0, 0))
    sbs.paste(right, (384, 0))
    png(sbs, out / "sbs-cubes.png")


@asset("lineart-star", "lineart-star.png", "line art", "2D Art line art at full disc: a star with rings", "2D Art", "library", "Pillow, 1-bit, 2048 px")
def _star(out: Path):
    n = 2048
    im = Image.new("1", (n, n), 1)
    d = ImageDraw.Draw(im)
    c = n / 2
    for k, r in enumerate(range(1000, 100, -140)):
        d.ellipse([c - r, c - r, c + r, c + r], outline=0, width=6)
    pts = [(c + (900 if i % 2 == 0 else 380) * math.sin(i * math.pi / 5), c - (900 if i % 2 == 0 else 380) * math.cos(i * math.pi / 5)) for i in range(10)]
    d.line(pts + [pts[0]], fill=0, width=10, joint="curve")
    png(im, out / "lineart-star.png")


@asset("lineart-text", "lineart-text.png", "line art", "2D Art with tiny text: does it stay readable on the disc?", "2D Art", "library",
       "Pillow, 1-bit, 2048 px, lines of text from 120 px down to 12 px (the biggest line fills the width)")
def _text(out: Path):
    n = 2048
    im = Image.new("1", (n, n), 1)
    d = ImageDraw.Draw(im)
    y = 60
    for size in (120, 80, 56, 40, 28, 20, 14, 12):
        d.text((80, y), f"Mock text {size}px: quick brown fox", font=_font(size), fill=0)
        y += int(size * 1.6) + 20
    d.rectangle([60, 40, n - 60, y], outline=0, width=4)
    png(im, out / "lineart-text.png")


@asset("lineart-wide", "lineart-wide.png", "line art", "extreme aspect ratio (8:1) layout in 2D Art", "2D Art (layout)", "library",
       "Pillow, 1-bit, 2048 x 256, a sine wave")
def _wide(out: Path):
    im = Image.new("1", (2048, 256), 1)
    d = ImageDraw.Draw(im)
    for off in (0, 24, 48):
        d.line([(x, 128 + 80 * math.sin(x / 90.0 + off / 20)) for x in range(0, 2048, 4)], fill=0, width=6)
    d.rectangle([0, 0, 2047, 255], outline=0, width=4)
    png(im, out / "lineart-wide.png")


@asset("huge-aspect", "huge-aspect.png", "image", "a 256:1 image (8192 x 32): layout, thumbnail and 2D Art must not break", "2D Art / Tilt (layout)", "library",
       "stripes and a ramp, 8192 x 32")
def _huge(out: Path):
    x = np.arange(8192)
    r = (x * 255 // 8191).astype(np.uint8)
    g = (((x // 64) % 2) * 255).astype(np.uint8)
    b = (255 - r).astype(np.uint8)
    arr = np.tile(np.stack([r, g, b], -1)[None, :, :], (32, 1, 1))
    png(Image.fromarray(arr, "RGB"), out / "huge-aspect.png")


@asset("tiny", "tiny.png", "image", "an 8 x 8 pixel image: upscaling, thumbnail and layout", "Asset Library, 2D Art", "library", "8 x 8 checker")
def _tiny(out: Path):
    arr = np.zeros((8, 8, 3), np.uint8)
    arr[(np.indices((8, 8)).sum(0)) % 2 == 0] = (240, 80, 60)
    arr[(np.indices((8, 8)).sum(0)) % 2 == 1] = (30, 40, 90)
    png(Image.fromarray(arr, "RGB"), out / "tiny.png")


@asset("unicode-image", "unicode-图片.png", "image", "image with a non-ASCII file name: library name, search and the exported project", "Asset Library (names)", "library",
       "64 x 64 gradient, file name in Chinese")
def _uimg(out: Path):
    ys, xs = np.mgrid[0:64, 0:64]
    arr = np.stack([xs * 4, ys * 4, (xs + ys) * 2], -1).astype(np.uint8)
    png(Image.fromarray(arr, "RGB"), out / "unicode-图片.png")


ZOE_FILES = [f"zoe-16/frame-{i:02d}.png" for i in range(1, 17)]


@asset("zoe-16", ZOE_FILES, "frame set", "zoetrope 16 frames: select all 16 and create a Frames asset, then the Zoetrope tab", "Zoetrope", "compound:video",
       "a ball bouncing and squashing, 16 frames of 256 x 256")
def _zoe16(out: Path):
    for i in range(16):
        t = i / 16
        height = abs(math.sin(math.pi * t * 1))  # one bounce per cycle
        y = 215 - 150 * height
        squash = 1 + 0.35 * max(0.0, 1 - height * 6)
        rx, ry = 34 * squash, 34 / squash
        im = Image.new("RGB", (256, 256), (20, 24, 48))
        d = ImageDraw.Draw(im)
        d.ellipse([128 - 40 * (1 - 0.4 * height), 232, 128 + 40 * (1 - 0.4 * height), 246], fill=(10, 12, 24))  # shadow
        d.ellipse([128 - rx, y - ry, 128 + rx, y + ry], fill=(250, 190, 40), outline=(255, 240, 180), width=3)
        d.text((8, 8), f"{i + 1:02d}", font=_font(18), fill=(200, 200, 220))
        png(im, out / ZOE_FILES[i])


@asset("zoe-60", "zoe-60.gif", "animation", "zoetrope with too many frames: 60 frames must be cut or refused with a clear text", "Zoetrope", "library",
       "a spinning spoke wheel, 60 frames, 128 x 128 GIF")
def _zoe60(out: Path):
    frames = []
    for i in range(60):
        im = Image.new("P", (128, 128), 0)
        im.putpalette([16, 16, 32, 250, 190, 40, 90, 200, 255] + [0] * (256 * 3 - 9))
        d = ImageDraw.Draw(im)
        a0 = i * 2 * math.pi / 60 / 5
        for k in range(5):
            a = a0 + k * 2 * math.pi / 5
            d.line([(64, 64), (64 + 56 * math.cos(a), 64 + 56 * math.sin(a))], fill=1, width=6)
        d.ellipse([54, 54, 74, 74], fill=2)
        frames.append(im)
    frames[0].save(out / "zoe-60.gif", save_all=True, append_images=frames[1:], duration=50, loop=0, optimize=False, disposal=1)


TILT_FILES = [f"tilt-4/tilt-{i}.png" for i in range(1, 5)]


@asset("tilt-4", TILT_FILES, "tilt set", "tilt with 4 images: select all 4 and create a Tilt Set, then the Tilt tab", "Tilt", "compound:tilt_set",
       "four arrows pointing up, right, down and left with their number, 384 x 384")
def _tilt(out: Path):
    cols = [(230, 80, 70), (80, 190, 110), (80, 140, 230), (240, 200, 60)]
    for i in range(4):
        im = Image.new("RGB", (384, 384), (16, 18, 30))
        d = ImageDraw.Draw(im)
        arrow = [(192, 40), (300, 170), (230, 170), (230, 330), (154, 330), (154, 170), (84, 170)]
        c = (192, 192)
        ang = i * math.pi / 2
        pts = [(c[0] + (x - c[0]) * math.cos(ang) - (y - c[1]) * math.sin(ang), c[1] + (x - c[0]) * math.sin(ang) + (y - c[1]) * math.cos(ang)) for x, y in arrow]
        d.polygon(pts, fill=cols[i])
        d.text((20, 10), str(i + 1), font=_font(64), fill=(255, 255, 255))
        png(im, out / TILT_FILES[i])


# --------------------------------------------------------------------------------------------- audio


SR = 44100


def _bell(freq: float, dur: float, amp: float) -> np.ndarray:
    t = np.arange(int(SR * dur)) / SR
    env = np.exp(-t * 3.2) * np.minimum(1.0, t * 400)
    tone = np.sin(2 * np.pi * freq * t) + 0.5 * np.sin(2 * np.pi * freq * 2.76 * t) * np.exp(-t * 4) + 0.25 * np.sin(2 * np.pi * freq * 5.4 * t) * np.exp(-t * 9)
    return amp * env * tone


def jingle_pcm() -> np.ndarray:
    """An original eight-bar tune in C major, 96 bpm, 20 s: bell melody, soft bass bells, sleigh-bell noise on the off-beats.
    Not an existing tune. Returns int16 stereo."""
    midi = lambda n: 440.0 * 2 ** ((n - 69) / 12)  # noqa: E731
    C, D, E, F, G, A, B = 0, 2, 4, 5, 7, 9, 11
    n5 = lambda s, o=5: 12 * (o + 1) + s  # noqa: E731
    bars = [
        [(n5(G, 4), 1), (n5(C), 1), (n5(E), 1), (n5(C), 1)], [(n5(D), 2), (n5(B, 4), 1), (n5(G, 4), 1)],
        [(n5(A, 4), 1), (n5(D), 1), (n5(F), 1), (n5(D), 1)], [(n5(E), 2), (n5(C), 2)],
        [(n5(C), 1), (n5(E), 1), (n5(G), 1), (n5(E), 1)], [(n5(F), 1), (n5(D), 1), (n5(B, 4), 1), (n5(G, 4), 1)],
        [(n5(A, 4), 1), (n5(B, 4), 1), (n5(C), 1), (n5(D), 1)], [(n5(C), 4)],
    ]
    bass = [C, G, F, C, C, G, G, C]
    beat = 60 / 96
    total = int(SR * beat * 4 * 8) + SR * 2  # a 2 s tail for the last bells to die away
    left = np.zeros(total)
    right = np.zeros(total)
    rng = RNG(7)
    for b, bar in enumerate(bars):
        pos = b * 4 * beat
        i0 = int(SR * pos)
        bell = _bell(midi(12 * 3 + bass[b]), 2.4, 0.35)
        left[i0 : i0 + len(bell)] += bell * 0.8
        right[i0 : i0 + len(bell)] += bell * 0.8
        for midinote, beats in bar:
            i = int(SR * pos)
            bell = _bell(midi(midinote), 2.2, 0.5)
            left[i : i + len(bell)] += bell * 0.7
            right[i : i + len(bell)] += bell * 1.0
            pos += beats * beat
        for k in range(8):  # sleigh bells: short bursts of high-passed noise
            i = int(SR * (b * 4 * beat + k * beat / 2))
            burst = np.diff(rng.normal(0, 1, int(SR * 0.09)), prepend=0)
            burst *= np.exp(-np.arange(len(burst)) / SR * 55) * (0.16 if k % 2 else 0.1)
            left[i : i + len(burst)] += burst
            right[i : i + len(burst)] += burst * 0.8
    st = np.stack([left, right], -1)
    st *= 0.85 / np.abs(st).max()
    return (st * 32767).astype(np.int16)


def write_wav(path: Path, pcm: np.ndarray, rate: int) -> None:
    ch = 1 if pcm.ndim == 1 else pcm.shape[1]
    with wave.open(str(path), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.astype("<i2").tobytes())


FF_BASE = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-fflags", "+bitexact", "-flags:a", "+bitexact", "-flags:v", "+bitexact"]


def ffmpeg(*args: str) -> None:
    subprocess.run([*FF_BASE, *args], check=True, capture_output=True)


@asset("jingle-wav", "jingle.wav", "audio", "Christmas-like music for a Mixtape so it plays in a player, next to santa.glb (uncompressed, 3.5 MB)", "Mixtape (Audio)",
       "mixtape", "an original eight-bar bell melody, no existing tune: decaying sine bells and sleigh-bell noise, numpy, 44.1 kHz stereo, 22 s")
def _jingle_wav(out: Path):
    write_wav(out / "jingle.wav", jingle_pcm(), SR)


@asset("jingle-mp3", "jingle.mp3", "audio", "the Christmas-like jingle as MP3: goes on the Mixtape as it is, plays in any player; add it twice to see the playlist", "Mixtape (Audio, playlist)",
       "mixtape", "jingle.wav through ffmpeg libmp3lame, 128 kbps, with an ID3 title", needs_ffmpeg=True)
def _jingle_mp3(out: Path):
    ffmpeg("-i", str(out / "jingle.wav"), "-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3", "-write_id3v1", "1",
           "-metadata", "title=Mock Jingle", "-metadata", "artist=HoloBurn mock assets", "-map_metadata:s:a", "-1", str(out / "jingle.mp3"))


@asset("tone-440", "tone-440.flac", "audio", "Mixtape with a FLAC that must be converted to MP3", "Mixtape (Convert)", "mixtape",
       "ffmpeg lavfi sine 440 Hz, 5 s, FLAC", needs_ffmpeg=True)
def _tone(out: Path):
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=5:sample_rate=44100", "-c:a", "flac", str(out / "tone-440.flac"))


@asset("tone-1000", "tone-1000.wav", "audio", "a plain test tone as WAV: Mixtape audio folder, playlist ordering with other tracks", "Mixtape (Audio)", "mixtape",
       "1 kHz sine, 3 s, mono 16-bit WAV, numpy")
def _tone1k(out: Path):
    t = np.arange(3 * SR) / SR
    write_wav(out / "tone-1000.wav", (0.4 * np.sin(2 * np.pi * 1000 * t) * 32767).astype(np.int16), SR)


@asset("big-audio", "big-audio.wav", "audio", "a very big audio file (6 minutes of 16-bit WAV, about 5.8 MB): upload progress and convert time", "Mixtape (Upload, Convert)",
       "mixtape", "slow arpeggio of sines, 8 kHz mono 16-bit WAV, numpy")
def _bigaudio(out: Path):
    sr = 8000
    notes = [220.0, 277.18, 329.63, 440.0, 329.63, 277.18]
    n_note = sr // 2
    one = np.concatenate([np.sin(2 * np.pi * f * np.arange(n_note) / sr) * np.exp(-np.arange(n_note) / sr * 2) for f in notes])
    pcm = np.tile(one, int(360 / (len(notes) * 0.5)) + 1)[: sr * 360]
    write_wav(out / "big-audio.wav", (pcm * 0.5 * 32767).astype(np.int16), sr)


_CRC8 = [0] * 256
_CRC16 = [0] * 256
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = ((_c << 1) ^ 0x07) & 0xFF if _c & 0x80 else (_c << 1) & 0xFF
    _CRC8[_i] = _c
    _c = _i << 8
    for _ in range(8):
        _c = ((_c << 1) ^ 0x8005) & 0xFFFF if _c & 0x8000 else (_c << 1) & 0xFFFF
    _CRC16[_i] = _c


def _crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c = _CRC8[c ^ b]
    return c


def _crc16(data: bytes) -> int:
    c = 0
    for b in data:
        c = ((c << 8) & 0xFFFF) ^ _CRC16[(c >> 8) ^ b]
    return c


def _utf8_number(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    for nbytes in range(2, 7):
        if n < 1 << (5 * nbytes + 1):
            lead = (0xFF << (8 - nbytes)) & 0xFF
            out = bytearray(bytes([lead | (n >> (6 * (nbytes - 1)))]))
            for k in range(nbytes - 2, -1, -1):
                out.append(0x80 | ((n >> (6 * k)) & 0x3F))
            return bytes(out)
    raise ValueError(n)


def write_long_flac(path: Path, frames: int, rate: int = 8000, block: int = 32768, click_every: int = 15) -> float:
    """A real FLAC of `frames` x 32768 samples of mono near-silence, built by hand from CONSTANT subframes (a few
    bytes each), with a DC thump every `click_every` frames. Returns the playing time in hours."""
    total = frames * block
    info = struct.pack(">HH", block, block) + bytes(6)  # min/max frame size unknown
    info += ((rate << 44) | (0 << 41) | (15 << 36) | total).to_bytes(8, "big") + bytes(16)  # 20-bit rate, mono, 16 bit, samples, no MD5
    buf = bytearray(b"fLaC" + bytes([0x80, 0, 0, 34]) + info)
    for i in range(frames):
        value = 9000 if i % click_every == 0 else 0
        head = bytes([0xFF, 0xF8, 0xF0, 0x00]) + _utf8_number(i)  # fixed block 32768 (code 1111), rate and size from STREAMINFO, mono
        head += bytes([_crc8(head)])
        body = head + b"\x00" + struct.pack(">h", value)  # subframe header 0: constant, no wasted bits
        buf += body + struct.pack(">H", _crc16(body))
    path.write_bytes(bytes(buf))
    return total / rate / 3600


@asset("long-mix", "long-mix.flac", "audio", "a Mixtape that is too big for a hologram: about 18 hours of audio, converted to fit the room it becomes 2.6 GB (320 kbps) and leaves no space "
       "for a big picture; add it next to santa.glb or figure.glb and build (converting takes many minutes)",
       "Mixtape (Convert, ring size, conflict with the hologram)", "mixtape",
       "FLAC built by hand from constant silent blocks with a DC thump about every minute: 8 kHz mono, 17.99 h, 0.2 MB on disk")
def _long_mix(out: Path):
    write_long_flac(out / "long-mix.flac", 15820)


@asset("overflow-mix", "overflow-mix.flac", "audio", "a Mixtape that is too big for the whole disc: 120 hours is 5.2 GB even at the lowest 96 kbps, more than the 4.7 GB disc, so "
       "the result must be refused or flagged (converting takes very long: cancel it, or use the Mixtape size warning)", "Mixtape (Convert, capacity overflow)", "mixtape",
       "same construction as long-mix.flac, 120 h, 1.4 MB on disk")
def _overflow_mix(out: Path):
    write_long_flac(out / "overflow-mix.flac", 105469)


@asset("clip", "clip.mp4", "video", "Mixtape with video; or add it to the library and use it for a zoetrope", "Mixtape (Video), Zoetrope, Asset Library", "library",
       "ffmpeg lavfi testsrc2 6 s 320 x 240 25 fps, H.264, with a sine track", needs_ffmpeg=True)
def _clip(out: Path):
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=6", "-f", "lavfi", "-i", "sine=frequency=330:duration=6:sample_rate=44100",
           "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-x264-params", "threads=1:sliced-threads=0", "-c:a", "aac", "-b:a", "64k",
           "-shortest", "-movflags", "+faststart", "-map_metadata", "-1", str(out / "clip.mp4"))


# --------------------------------------------------------------------------------------------- data files


@asset("data-zip", "data.zip", "data", "a zip on the Mixtape as a plain data file (not a model): Joliet names and sizes", "Mixtape (Data files)", "mixtape",
       "zipfile with three small text files and fixed dates")
def _zip(out: Path):
    with zipfile.ZipFile(out / "data.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in (("readme.txt", "HoloBurn mock data archive\n"), ("data/numbers.csv", "n,square\n" + "".join(f"{i},{i * i}\n" for i in range(50))),
                           ("data/notes.md", "# Notes\n\nNothing to see.\n")):
            zi = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, text)


@asset("notes", "notes.txt", "data", "a text file next to the music on a Mixtape (Extras / Documents folder)", "Mixtape (Data files)", "mixtape", "text, 12 lines")
def _notes(out: Path):
    (out / "notes.txt").write_text("".join(f"Line {i}: HoloBurn mock notes for the bug bash.\n" for i in range(1, 13)), encoding="utf-8")


@asset("unicode-name", "unicode-名前.txt", "data", "a file with a non-ASCII name on a Mixtape: Joliet name, folder listing, guide text", "Mixtape (Data files, names)", "mixtape",
       "text, file name in Japanese")
def _unicode(out: Path):
    (out / "unicode-名前.txt").write_text("名前のテスト用ファイルです。\nÄÖÜ ß ñ — test.\n", encoding="utf-8")


@asset("zero", "zero.bin", "data", "empty file upload (0 bytes) to the Mixtape: must be accepted or refused with a clear text", "Mixtape (Upload)", "mixtape", "0 bytes")
def _zero(out: Path):
    (out / "zero.bin").write_bytes(b"")


# --------------------------------------------------------------------------------------------- run


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def catalogue_entry(a: Asset, out: Path) -> dict:
    return {
        "id": a.id,
        "file": a.files[0] if len(a.files) == 1 else a.files[0].split("/")[0] + "/",
        "files": a.files,
        "kind": a.kind,
        "size": sum((out / f).stat().st_size for f in a.files),
        "scenario": a.scenario,
        "tab": a.tab,
        "import": a.via,
        "expect": a.expect,
        "how": a.how,
    }


def generate(out: Path, only: set[str] | None = None, log=print) -> list[dict]:
    """Build every asset into `out` (cleared first), write MANIFEST.sha256 and catalogue.json, return the catalogue."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    done = []
    # the orb's builder also makes its depth map; jingle.mp3 reads jingle.wav, so order matters: ASSETS is in dependency order
    for a in ASSETS:
        if only and a.id not in only:
            continue
        if a.needs_ffmpeg and not HAVE_FFMPEG:
            log(f"skipped {a.id}: ffmpeg not found")
            continue
        if a.id == "photo-orb-depth":  # made by photo-orb
            if not (out / "photo-orb-depth.png").exists():
                continue
        else:
            a.build(out)
        done.append(a)
    cat = [catalogue_entry(a, out) for a in done]
    (out / "catalogue.json").write_text(json.dumps(cat, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256")
    (out / "MANIFEST.sha256").write_text("".join(f"{sha256(out / f)}  {f}\n" for f in files), encoding="utf-8")
    return cat


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=HERE / "out", help="output folder (cleared first); default scripts/mock_assets/out")
    ap.add_argument("--update-catalogue", action="store_true", help="also write scripts/mock_assets/catalogue.json (the committed one)")
    ap.add_argument("--only", nargs="*", help="build only these asset ids")
    args = ap.parse_args(argv)
    if args.update_catalogue and (not HAVE_FFMPEG or args.only):
        print("--update-catalogue needs ffmpeg and every asset", file=sys.stderr)
        return 2
    t0 = time.monotonic()
    cat = generate(args.out, set(args.only) if args.only else None)
    total = sum(e["size"] for e in cat)
    for e in cat:
        print(f"{e['id']:16} {e['file']:24} {e['kind']:12} {e['size']:>10,} B")
    print(f"{len(cat)} assets, {total / 1e6:.1f} MB, {time.monotonic() - t0:.1f} s -> {args.out}")
    if args.update_catalogue:
        (HERE / "catalogue.json").write_text((args.out / "catalogue.json").read_text(encoding="utf-8"), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
