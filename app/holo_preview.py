"""Server-side "Physical LED" disc render (numpy port of HoloBurn's WebGL preview shader).

Spec: docs/specs/assistants.md section 11.5. This reproduces the look of HoloBurn's LED preview from an
output's disc-layout preview PNG; it is not a physical grating simulation.

The formulas follow `_ensureOpticalGL` (fragment shader: cie1931WavelengthToRGB, spectralSum, hub, poly-ring
and data-zone branches, tone map) and `applyOpticalLedPreview` (uniform mapping and the LED dot) in
app/static/app.js, in float32, processed in bands of BAND rows so the extra RAM stays small.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageOps

MAX_SOURCE_PIXELS = 25_000_000
RENDER_VERSION = 1
BAND = 128
MIN_SIZE, MAX_SIZE, DEFAULT_SIZE = 256, 1024, 768
CACHE_MAX_FILES = 64
CACHE_MAX_BYTES = 64 * 1024 * 1024
SHADER_RIM = 0.92  # where the disc rim sits in the shader's canvas (drawDiscCanvas), as a fraction of the half-width

# Where the disc rim sits in each kind of output preview PNG, as a fraction of its half-width (rim radius / (width / 2)).
# Measured on real outputs generated in the Docker image (Dec 2026), by finding the outer edge of the disc
# against the flat background:
#   - diffraction-test, track-alignment-test, direction-test, hologram (test-patches and model/depth outputs) and tilt-image write a
#     1500 px "<name>-map.png" whose disc spans pixels 25..1474 on the centre row and column: radius 724.5 / 750 = 0.966 (hole edge at 0.40).
#   - zoetrope writes "<name>-zoetrope.png" at 1200 px for a 120 mm disc (px_per_mm = size / 120), so the 60 mm rim is
#     the image edge: 1.0. The frames fill up to 0.91 of the half-width (56.5 mm outer edge, minus margins).
#   - art-2d writes no preview PNG, and the hologram "<name>-views.png" is 3:1 (refused by the aspect check).
DISC_FRAC: dict[str, float] = {
    "hologram": 0.9667,
    "diffraction-test": 0.9667,
    "track-alignment-test": 0.9667,
    "direction-test": 0.9667,
    "tilt-image": 0.9667,
    "zoetrope": 1.0,
}

NOT_A_DISC = "this preview is not a disc layout; use output_preview"

_BG_STUDIO = np.array([0.032, 0.042, 0.072], dtype=np.float32)
_OFF_CONTRAST = {"dark": 0.0, "fixed": 0.45, "mix": 0.72}


class PreviewError(Exception):
    """User-facing problem; callers re-raise it as a ToolError."""


# ───────────────────────── GLSL helpers in numpy ─────────────────────────


def _f(x: Any) -> np.ndarray:
    return np.asarray(x, dtype=np.float32)


def _smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - np.float32(e0)) / np.float32(e1 - e0), 0.0, 1.0)  # reversed edges work like the GPU does
    return t * t * (np.float32(3.0) - np.float32(2.0) * t)


def _norm3(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = np.sqrt(x * x + y * y + z * z)
    n = np.maximum(n, np.float32(1e-12))
    return x / n, y / n, z / n


def _gauss(wave: np.ndarray, centre: float, lo: float, hi: float) -> np.ndarray:
    t = (wave - np.float32(centre)) * np.where(wave < np.float32(centre), np.float32(lo), np.float32(hi))
    return np.exp(np.float32(-0.5) * t * t)


def cie1931_rgb(wave: Any) -> np.ndarray:
    """Port of cie1931WavelengthToRGB (Wyman, Sloan, Shirley 2013). wave in nm; returns (..., 3) linear sRGB >= 0."""
    w = _f(wave)
    x = (np.float32(0.362) * _gauss(w, 442.0, 0.0624, 0.0374) + np.float32(1.056) * _gauss(w, 599.8, 0.0264, 0.0323)
         - np.float32(0.065) * _gauss(w, 501.1, 0.0490, 0.0382))
    y = np.float32(0.821) * _gauss(w, 568.8, 0.0213, 0.0247) + np.float32(0.286) * _gauss(w, 530.9, 0.0613, 0.0322)
    z = np.float32(1.217) * _gauss(w, 437.0, 0.0845, 0.0278) + np.float32(0.681) * _gauss(w, 459.0, 0.0385, 0.0725)
    r = np.float32(3.2406) * x - np.float32(1.5372) * y - np.float32(0.4986) * z
    g = np.float32(-0.9689) * x + np.float32(1.8758) * y + np.float32(0.0415) * z
    b = np.float32(0.0557) * x - np.float32(0.2040) * y + np.float32(1.0570) * z
    return np.maximum(np.stack([r, g, b], axis=-1), np.float32(0.0))


def spectral_sum(opd_nm: Any) -> np.ndarray:
    """Port of spectralSum: 1st, 2nd and 3rd diffraction orders. Returns (..., 3)."""
    o = _f(opd_nm)
    col = np.zeros(o.shape + (3,), dtype=np.float32)
    for wave, gain in ((o, 1.15), (o * np.float32(0.5), 0.55), (o / np.float32(3.0), 0.22)):
        ok = (wave > 370.0) & (wave < 740.0)
        col += cie1931_rgb(wave) * (ok[..., None] * np.float32(gain))
    return col


# ───────────────────────── render ─────────────────────────


def _luminance(src: Image.Image, size: int) -> np.ndarray:
    """Source reduced to at most `size`, as float32 luminance 0..1 (the shader only uses luminance)."""
    im = src
    if im.mode in ("RGBA", "LA", "P", "PA"):
        im = im.convert("RGBA")
        flat = Image.new("RGB", im.size, (0, 0, 0))
        flat.paste(im, mask=im.getchannel("A"))
        im = flat
    elif im.mode != "RGB":
        im = im.convert("RGB")
    if max(im.size) > size:
        im = im.copy()
        im.thumbnail((size, size), Image.LANCZOS)
    a = np.asarray(im, dtype=np.float32) / np.float32(255.0)
    return a[..., 0] * np.float32(0.299) + a[..., 1] * np.float32(0.587) + a[..., 2] * np.float32(0.114)


def _sample(lum: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Bilinear sample at texture uv (0..1, v down), clamped to the edge (LINEAR + CLAMP_TO_EDGE)."""
    from scipy.ndimage import map_coordinates

    h, w = lum.shape
    coords = np.stack([np.clip(v, 0, 1) * h - 0.5, np.clip(u, 0, 1) * w - 0.5])
    return map_coordinates(lum, coords, order=1, mode="nearest").astype(np.float32)


def _shade_band(lum: np.ndarray, y0: int, y1: int, size: int, *, k: float, light: tuple[float, float, float],
                view: tuple[float, float, float], spin: float, bg_contrast: float, dist_scale: float, is_bdr: float) -> np.ndarray:
    """Fragment shader main() for rows y0..y1; returns (rows, size, 3) float32 sRGB 0..1."""
    f32 = np.float32
    xs = (np.arange(size, dtype=np.float32) + f32(0.5)) / f32(size)
    ys = (np.arange(y0, y1, dtype=np.float32) + f32(0.5)) / f32(size)
    px = np.broadcast_to(xs[None, :] * f32(2.0) - f32(1.0), (y1 - y0, size)).astype(np.float32)
    py = np.broadcast_to(f32(1.0) - ys[:, None] * f32(2.0), (y1 - y0, size)).astype(np.float32)
    r = np.sqrt(px * px + py * py)
    r_outer = f32(SHADER_RIM)
    r_data_max = r_outer * f32(58.0 / 60.0)
    r_data_min = r_outer * f32(24.0 / 60.0)
    r_stack = r_outer * f32(16.5 / 60.0)
    r_hub = r_outer * f32(7.5 / 60.0)

    # texture lookup (spin rotation, then the source's own rim fraction)
    cs, sn = f32(math.cos(-spin)), f32(math.sin(-spin))
    prx = px * cs - py * sn
    pry = px * sn + py * cs
    u = prx * f32(k) * f32(0.5) + f32(0.5)
    v = f32(0.5) - pry * f32(k) * f32(0.5)
    hol_signal = _smoothstep(0.16, 0.88, _sample(lum, u, v))

    # lighting geometry
    sx, sy = px * f32(0.55), py * f32(0.55)
    lx, ly, lz = _norm3(f32(light[0] * dist_scale) - sx, f32(light[1] * dist_scale) - sy, np.full_like(sx, f32(light[2] * dist_scale)))
    vx, vy, vz = _norm3(f32(view[0] * dist_scale) - sx, f32(view[1] * dist_scale) - sy, np.full_like(sx, f32(view[2] * dist_scale)))
    hx, hy, hz = _norm3(lx + vx, ly + vy, lz + vz)
    n_dot_h = np.maximum(hz, f32(0.0))
    n_dot_l = np.maximum(lz, f32(0.0))

    edge_aa = _smoothstep(0.92 + 0.006, 0.92 - 0.004, r)
    bg = _BG_STUDIO

    # clear polycarbonate clamping ring and outer rim
    spec = n_dot_h ** f32(96.0)
    rim_glow = _smoothstep(0.92 - 0.018, 0.92, r) * f32(0.14)
    poly = (np.array([0.016, 0.020, 0.036], f32) + np.array([0.45, 0.55, 0.80], f32) * (spec * f32(0.45))[..., None]
            + np.array([0.18, 0.25, 0.42], f32) * rim_glow[..., None])
    bevel = (_smoothstep(0.009, 0.0, np.abs(r - r_data_min)) * f32(0.16) + _smoothstep(0.008, 0.0, np.abs(r - r_stack)) * f32(0.07)
             + _smoothstep(0.010, 0.0, np.abs(r - r_hub)) * f32(0.18))
    poly = poly + np.array([0.35, 0.44, 0.65], f32) * bevel[..., None]
    mapped = poly / (poly + f32(0.65)) * f32(1.45)
    poly_rgb = np.clip(mapped, 0.0, 1.0) ** f32(1.0 / 2.2)

    # data zone
    rs = np.maximum(r, f32(0.0001))
    gx, gy = px / rs, py / rs  # radial grating vector
    tx, ty = -gy, gx  # spiral track tangent
    sum_x, sum_y = lx + vx, ly + vy
    sin_rad = np.abs(sum_x * gx + sum_y * gy)
    sin_tan = np.abs(sum_x * tx + sum_y * ty)
    d_pitch = f32(740.0 + (894.0 - 740.0) * is_bdr)
    h_len = np.sqrt(hx * hx + hy * hy)
    h_len_s = np.maximum(h_len, f32(0.001))
    hdx, hdy = hx / h_len_s, hy / h_len_s
    fan_base = f32(1.0) - np.minimum(np.abs(hdx * tx + hdy * ty), f32(1.0))
    gate = _smoothstep(0.015, 0.22, h_len)
    radial_bowtie = fan_base ** f32(22.0) * gate * f32(1.0 + (0.07 - 1.0) * is_bdr)
    soft_fan = fan_base ** f32(5.0) * gate * f32(1.0 + (0.12 - 1.0) * is_bdr)

    opd_base = f32(740.0) * (f32(0.42) + f32(0.72) * sin_rad + f32(0.16) * r)
    base_spec = spectral_sum(opd_base)
    spin_wave = f32(0.16) * np.sin(f32(spin) + np.arctan2(py, px))
    mix_a = f32(0.66 + (0.28 - 0.66) * is_bdr)
    mix_b = f32(0.34 + (0.78 - 0.34) * is_bdr)
    opd_holo = d_pitch * (f32(0.46) + mix_a * sin_rad + mix_b * sin_tan + f32(0.12) * (py * f32(0.5) + f32(0.5)) + spin_wave)
    holo_spec = spectral_sum(opd_holo)

    direct_spec = n_dot_h ** f32(72.0)
    grooves = f32(0.96) + f32(0.04) * np.sin(r * f32(520.0 + (880.0 - 520.0) * is_bdr))

    sub_tint = np.array([0.012, 0.016, 0.052], f32) * f32(1 - is_bdr) + np.array([0.004, 0.005, 0.012], f32) * f32(is_bdr)
    azo_base = sub_tint * (f32(0.55) + f32(0.45) * n_dot_l)[..., None]

    bg_level = f32((0.045 + bg_contrast * 0.28) * (1.0 + (0.14 - 1.0) * is_bdr))
    bg_col = azo_base + base_spec * (bg_level * (f32(0.18) + f32(1.35) * radial_bowtie + f32(0.35) * soft_fan) * grooves)[..., None]

    led_align = (f32(0.52 + (0.62 - 0.52) * is_bdr) + f32(0.78) * n_dot_h ** f32(1.6) + f32(0.65) * radial_bowtie
                 + f32(0.42 * is_bdr) * sin_tan)
    iri_mix = f32(0.78 + (0.88 - 0.78) * is_bdr)
    iri_gain = f32(1.45 + (1.72 - 1.45) * is_bdr)
    holo_iri = np.array([0.76, 0.86, 1.0], f32) * (f32(1) - iri_mix) + holo_spec * (iri_gain * iri_mix)
    holo_col = ((holo_iri + np.array([0.55, 0.65, 0.85], f32) * (direct_spec * f32(0.65))[..., None])
                * (led_align * hol_signal * grooves)[..., None])
    final_lin = bg_col + holo_col + np.array([0.75, 0.84, 1.0], f32) * (direct_spec * f32(0.14))[..., None]
    mapped = final_lin / (final_lin + f32(0.65)) * f32(1.48)
    data_rgb = np.clip(mapped, 0.0, 1.0) ** f32(1.0 / 2.2)

    poly_zone = (r < r_data_min) | (r > r_data_max)
    rgb = np.where(poly_zone[..., None], poly_rgb, data_rgb)
    rgb = bg + (rgb - bg) * edge_aa[..., None]
    outside = (r > r_outer + f32(0.008)) | (r < r_hub)
    return np.where(outside[..., None], bg, rgb).astype(np.float32)


def _draw_led(img: Image.Image, az: float) -> None:
    """The crisp LED dot on the rim, as applyOpticalLedPreview draws it (a 9 px radial gradient at 512 px)."""
    size = img.size[0]
    scale = size / 512.0
    rad = 9.0 * scale
    cx = size / 2 + math.sin(az) * size * 0.478
    cy = size / 2 - math.cos(az) * size * 0.478
    x0, x1 = max(0, int(cx - rad) - 1), min(size, int(cx + rad) + 2)
    y0, y1 = max(0, int(cy - rad) - 1), min(size, int(cy + rad) + 2)
    if x0 >= x1 or y0 >= y1:
        return
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    t = np.clip(np.hypot(xx + 0.5 - cx, yy + 0.5 - cy) / rad, 0, 1)
    r0 = 0.5 * scale / rad  # inner radius of the gradient (0.5 px)
    stops_t = [r0, 0.4, 1.0]
    alpha = np.interp(t, stops_t, [0.95, 0.45, 0.0])
    colour = np.stack([np.interp(t, stops_t, [255, 186, 56]), np.interp(t, stops_t, [255, 230, 189]), np.interp(t, stops_t, [255, 253, 248])], -1)
    alpha = np.where(t >= 1.0, 0.0, alpha)[..., None]
    box = np.asarray(img.crop((x0, y0, x1, y1)), dtype=np.float32)
    img.paste(Image.fromarray(np.clip(box * (1 - alpha) + colour * alpha + 0.5, 0, 255).astype(np.uint8), "RGB"), (x0, y0))


def render_led(src: Image.Image, *, size: int = DEFAULT_SIZE, disc_frac: float, led_az_deg: float = 0, led_el_deg: float = 62,
               tilt_deg: float = 0, spin_deg: float = 0, off_mode: str = "dark", view_dist_cm: float = 40,
               is_bdr: bool = False, show_led: bool = True, tilt_axis: str = "horizontal") -> Image.Image:
    """Render the Physical LED look of a disc-layout image. Returns an RGB image of size x size.
    tilt_axis "vertical" (vertical parallax discs): positive tilt tips the top edge toward the viewer."""
    size = max(64, min(MAX_SIZE, int(size)))
    lum = _luminance(src, size)
    az, el = math.radians(led_az_deg), math.radians(led_el_deg)
    light = (math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el))
    vx = math.sin(math.radians(tilt_deg))
    vy = -0.18
    if tilt_axis == "vertical":
        vx, vy = 0.0, vy + vx
    view = (vx, vy, math.sqrt(max(0.1, 1.0 - vx * vx - vy * vy)))
    out = np.empty((size, size, 3), dtype=np.uint8)
    for y0 in range(0, size, BAND):
        y1 = min(size, y0 + BAND)
        band = _shade_band(
            lum, y0, y1, size, k=disc_frac / SHADER_RIM, light=light, view=view, spin=math.radians(spin_deg),
            bg_contrast=_OFF_CONTRAST.get(off_mode, 0.0), dist_scale=max(1.2, min(3.5, (view_dist_cm or 40) / 18.0)),
            is_bdr=1.0 if is_bdr else 0.0)
        out[y0:y1] = np.clip(band * np.float32(255.0) + np.float32(0.5), 0, 255).astype(np.uint8)
    img = Image.fromarray(out, "RGB")
    if show_led:
        _draw_led(img, az)
    return img


# ───────────────────────── outputs: source checks, cache ─────────────────────────


def clamp_size(size: Optional[int]) -> int:
    return max(MIN_SIZE, min(MAX_SIZE, int(size) if size else DEFAULT_SIZE))


def open_source(path: Path, kind: str) -> tuple[Image.Image, float]:
    """Open an output's preview PNG and return (image reduced for rendering, disc_frac), or raise PreviewError."""
    frac = DISC_FRAC.get(kind)
    if frac is None:
        raise PreviewError(NOT_A_DISC)
    try:
        im = Image.open(str(path))
    except Exception as exc:
        raise PreviewError(f"not a readable image: {exc}") from exc
    w, h = im.size
    if w * h > MAX_SOURCE_PIXELS:
        raise PreviewError(f"image is {w * h / 1e6:.0f} megapixels; the limit is {MAX_SOURCE_PIXELS // 1_000_000}")
    if not 0.98 <= w / float(h or 1) <= 1.02:
        raise PreviewError(NOT_A_DISC)
    try:
        im.draft("RGB", (MAX_SIZE, MAX_SIZE))
    except Exception:
        pass
    try:
        im.load()
        im = ImageOps.exif_transpose(im) or im
    except Exception as exc:
        raise PreviewError(f"not a readable image: {exc}") from exc
    return im, frac


def cache_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "cache" / "holo-led"


def cache_key(output_id: str, source: Path, params: dict[str, Any]) -> str:
    st = source.stat()
    blob = json.dumps([output_id, source.name, st.st_size, st.st_mtime_ns, params, RENDER_VERSION], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _prune(d: Path) -> None:
    try:
        files = sorted((p for p in d.glob("*.png") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
        total = 0
        for i, p in enumerate(files):
            total += p.stat().st_size
            if i >= CACHE_MAX_FILES or total > CACHE_MAX_BYTES:
                p.unlink(missing_ok=True)
    except OSError:
        pass


def _cache_target(data_dir: Path, output_id: str, source: Path, params: dict[str, Any]) -> Path:
    keyed = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in params.items()}
    return cache_dir(data_dir) / f"{cache_key(output_id, source, keyed)}.png"


def is_cached(data_dir: Path, output_id: str, source: Path, params: dict[str, Any]) -> bool:
    """Whether render_to_cache would return a cached PNG for these arguments (no render)."""
    try:
        return _cache_target(data_dir, output_id, source, params).is_file()
    except OSError:
        return False


def render_to_cache(data_dir: Path, output_id: str, source: Path, kind: str, params: dict[str, Any]) -> tuple[Path, bool]:
    """Blocking. Render (or find) the LED PNG for an output. Returns (cache path, cached). `params` are the render_led
    keyword arguments except src and disc_frac; they and the source file's identity key the cache."""
    d = cache_dir(data_dir)
    target = _cache_target(data_dir, output_id, source, params)
    if target.is_file():
        os.utime(target, None)
        return target, True
    im, frac = open_source(source, kind)
    try:
        img = render_led(im, disc_frac=frac, **params)
    finally:
        im.close()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{target.name}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    tmp.write_bytes(buf.getvalue())
    os.replace(tmp, target)
    _prune(d)
    return target, False
