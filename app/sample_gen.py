import math
from pathlib import Path

from PIL import Image, ImageDraw


# Static samples render at 4x the legacy 256px design size so inspector previews stay crisp.
SAMPLE_PX = 1024
_REF = 256.0


def _make_star_frame(size: int, angle: float, pulse: float) -> Image.Image:
    im = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(im)
    cx = cy = size / 2.0
    r_outer = size * (0.40 + 0.04 * pulse)
    r_inner = size * (0.16 - 0.02 * pulse)
    pts = []
    for i in range(16):
        a = angle + i * (math.pi / 8.0)
        r = r_outer if i % 2 == 0 else r_inner
        pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    draw.polygon(pts, fill=255)
    r_hole = size * 0.07
    draw.ellipse((cx - r_hole, cy - r_hole, cx + r_hole, cy + r_hole), fill=0)
    return im


def _make_wave_frame(size: int, phase: float) -> Image.Image:
    im = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(im)
    cx = cy = size / 2.0
    for k in range(3):
        t = (phase / (2 * math.pi) + k / 3.0) % 1.0
        r = size * (0.10 + 0.36 * t)
        w = max(4, int(round(size * 0.035 * (1.0 - 0.4 * t))))
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=255, width=w)
    for j in range(6):
        a = phase + j * (math.pi / 3.0)
        ox = cx + math.cos(a) * size * 0.30
        oy = cy + math.sin(a) * size * 0.30
        dr = size * 0.045
        draw.ellipse((ox - dr, oy - dr, ox + dr, oy + dr), fill=255)
    return im


def _make_tilt_geo(target_dir: Path) -> None:
    size = SAMPLE_PX
    k = size / 512.0
    cx = cy = size / 2.0
    specs = [
        ("tilt-geo-1.png", "triangle"),
        ("tilt-geo-2.png", "diamond"),
        ("tilt-geo-3.png", "star"),
        ("tilt-geo-4.png", "ring"),
    ]
    for fname, kind in specs:
        p = target_dir / fname
        if p.exists():
            continue
        im = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(im)
        if kind == "triangle":
            pts = [
                (cx + math.cos(a - math.pi / 2) * 185 * k, cy + math.sin(a - math.pi / 2) * 185 * k)
                for a in (0, 2 * math.pi / 3, 4 * math.pi / 3)
            ]
            draw.polygon(pts, fill=255)
            pts_in = [
                (cx + math.cos(a - math.pi / 2) * 95 * k, cy + math.sin(a - math.pi / 2) * 95 * k)
                for a in (0, 2 * math.pi / 3, 4 * math.pi / 3)
            ]
            draw.polygon(pts_in, fill=0)
        elif kind == "diamond":
            pts = [(cx, cy - 195 * k), (cx + 150 * k, cy), (cx, cy + 195 * k), (cx - 150 * k, cy)]
            draw.polygon(pts, fill=255)
            pts_in = [(cx, cy - 100 * k), (cx + 75 * k, cy), (cx, cy + 100 * k), (cx - 75 * k, cy)]
            draw.polygon(pts_in, fill=0)
        elif kind == "star":
            pts = []
            for i in range(12):
                a = i * math.pi / 6.0 - math.pi / 2
                r = 195 * k if i % 2 == 0 else 85 * k
                pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
            draw.polygon(pts, fill=255)
        elif kind == "ring":
            draw.ellipse((cx - 190 * k, cy - 190 * k, cx + 190 * k, cy + 190 * k), outline=255, width=round(36 * k))
            draw.ellipse((cx - 105 * k, cy - 105 * k, cx + 105 * k, cy + 105 * k), outline=255, width=round(28 * k))
            draw.ellipse((cx - 32 * k, cy - 32 * k, cx + 32 * k, cy + 32 * k), fill=255)
        im.save(p, "PNG")


def _make_art2d_samples(target_dir: Path) -> None:
    size = 800
    cx = cy = size / 2.0

    mandala = target_dir / "art-mandala.png"
    if not mandala.exists():
        im = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(im)
        for ring_r in (340, 275, 210):
            draw.ellipse((cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r), outline=255, width=10)
        for i in range(16):
            a = i * (2 * math.pi / 16)
            x1 = cx + math.cos(a) * 185
            y1 = cy + math.sin(a) * 185
            x2 = cx + math.cos(a) * 355
            y2 = cy + math.sin(a) * 355
            draw.line((x1, y1, x2, y2), fill=255, width=8)
            px = cx + math.cos(a + math.pi / 16) * 245
            py = cy + math.sin(a + math.pi / 16) * 245
            draw.ellipse((px - 18, py - 18, px + 18, py + 18), fill=255)
        # Keep center hub clean
        draw.ellipse((cx - 165, cy - 165, cx + 165, cy + 165), fill=0)
        im.save(mandala, "PNG")

    spiral = target_dir / "art-spiral.png"
    if not spiral.exists():
        im = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(im)
        for arm in range(8):
            base_a = arm * (2 * math.pi / 8)
            pts = []
            for step in range(45):
                t = step / 44.0
                r = 175 + t * 185
                a = base_a + t * 1.45
                pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
            draw.line(pts, fill=255, width=14)
        im.save(spiral, "PNG")


def _make_runner_frame(size: int, phase: float) -> Image.Image:
    """High-contrast stop-motion silhouette sprinter for Zoetrope preview & burning."""
    im = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(im)
    cx, cy = size * 0.5, size * 0.46
    bob = math.sin(phase * 2.0) * size * 0.03
    hip = (cx - size * 0.02, cy + size * 0.06 + bob)
    shoulder = (cx + size * 0.05, cy - size * 0.12 + bob)
    head_c = (shoulder[0] + size * 0.03, shoulder[1] - size * 0.11)
    r_head = size * 0.065
    draw.ellipse((head_c[0] - r_head, head_c[1] - r_head, head_c[0] + r_head, head_c[1] + r_head), fill=255)
    lw = max(8, int(size * 0.055))
    draw.line([hip, shoulder], fill=255, width=lw + 2)

    for leg_shift in (0.0, math.pi):
        a = phase + leg_shift
        thigh_a = math.sin(a) * 0.85 + 0.15
        knee = (hip[0] + math.sin(thigh_a) * size * 0.16, hip[1] + math.cos(thigh_a) * size * 0.16)
        shin_a = thigh_a - (0.95 if math.sin(a) < 0 else 0.2)
        foot = (knee[0] + math.sin(shin_a) * size * 0.16, knee[1] + math.cos(shin_a) * size * 0.16)
        draw.line([hip, knee, foot], fill=255, width=lw)

    for arm_shift in (math.pi, 0.0):
        a = phase + arm_shift
        uarm_a = math.sin(a) * 0.9
        elbow = (shoulder[0] + math.sin(uarm_a) * size * 0.13, shoulder[1] + math.cos(uarm_a) * size * 0.13)
        hand = (elbow[0] + math.sin(uarm_a + 1.1) * size * 0.11, elbow[1] + math.cos(uarm_a + 1.1) * size * 0.11)
        draw.line([shoulder, elbow, hand], fill=255, width=max(6, lw - 2))

    # Ground line for crisp stop-motion reference
    gy = size * 0.86
    draw.line([(size * 0.16, gy), (size * 0.84, gy)], fill=180, width=4)
    return im


# ── "Bad Apple" style silhouette zoetrope (original shapes, drawn from primitives) ──
_BA_SS = 4  # supersampling factor
_BA_FRAMES = 24  # fewer, larger frames read better on a 12 cm disc (36 max)


def _ba_ease_io(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * u * (u * (u * 6.0 - 15.0) + 10.0)  # smootherstep


def _ba_ease_out_back(u: float) -> float:
    u = max(0.0, min(1.0, u))
    c1, c3 = 1.4, 2.4
    return 1.0 + c3 * (u - 1.0) ** 3 + c1 * (u - 1.0) ** 2


def _ba_bezier(p0, p1, p2, p3, n: int = 14):
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t**3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def _ba_thick(draw: ImageDraw.ImageDraw, pts, w: float) -> None:
    """Polyline with round joints/caps (pts already in pixel space)."""
    draw.line(pts, fill=255, width=max(1, int(round(w))))
    for x, y in pts:
        draw.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=255)


def _draw_apple(draw: ImageDraw.ImageDraw, ax: float, ay: float, r: float, fg: int, bg: int,
                rot: float = 0.0, sx: float = 1.0, sy: float = 1.0) -> None:
    """Apple silhouette (polar outline with top dimple, curved stem, pointed leaf, scalloped bite)."""
    ca, sa = math.cos(rot), math.sin(rot)

    def pt(dx: float, dy: float) -> tuple[float, float]:
        dx, dy = dx * sx, dy * sy
        return (ax + (dx * ca - dy * sa) * r, ay + (dx * sa + dy * ca) * r)

    body = []
    n = 72
    for i in range(n):
        th = 2 * math.pi * i / n  # 0 = top, clockwise
        x = math.sin(th) * (1.0 + 0.10 * math.cos(th)) * 0.98
        y = -math.cos(th) * 0.90
        # top dimple and tiny bottom notch
        d = min(th, 2 * math.pi - th)
        y += 0.20 * math.exp(-((d / 0.34) ** 2))
        y -= 0.05 * math.exp(-(((th - math.pi) / 0.25) ** 2))
        body.append(pt(x, y))
    draw.polygon(body, fill=fg)

    stem = (_ba_bezier((-0.07, -0.62), (-0.06, -0.85), (0.02, -1.05), (0.16, -1.20), 8)
            + _ba_bezier((0.26, -1.15), (0.14, -1.0), (0.07, -0.85), (0.07, -0.62), 8))
    draw.polygon([pt(*p) for p in stem], fill=fg)

    leaf = (_ba_bezier((0.12, -0.98), (0.30, -1.28), (0.62, -1.36), (0.92, -1.20), 10)
            + _ba_bezier((0.92, -1.20), (0.78, -0.92), (0.44, -0.82), (0.12, -0.98), 10))
    draw.polygon([pt(*p) for p in leaf], fill=fg)

    # bite on the right (scalloped), carved out of the body
    for bx, by, br in ((0.93, -0.12, 0.26), (0.84, 0.16, 0.19), (0.92, -0.40, 0.17)):
        cx, cy = pt(bx, by)
        rr = br * r * 0.5 * (sx + sy)
        draw.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=bg)


def _draw_witch(draw: ImageDraw.ImageDraw, cx: float, cy: float, ang: float, k: float, ph: float) -> None:
    """Witch on a broom, facing right. Local units: 1.0 = broom length; k = pixels per unit."""
    ca, sa = math.cos(ang), math.sin(ang)

    def T(x: float, y: float) -> tuple[float, float]:
        return (cx + (x * ca - y * sa) * k, cy + (x * sa + y * ca) * k)

    def poly(pts) -> None:
        draw.polygon([T(*p) for p in pts], fill=255)

    def limb(pts, w: float) -> None:
        _ba_thick(draw, [T(*p) for p in pts], w * k)

    # Cape / dress streaming behind, rippling along its length
    top, bot = [], []
    for i in range(14):
        s = i / 13.0
        x = -0.02 - 0.55 * s
        amp = 0.012 + 0.05 * s
        top.append((x, -0.30 - 0.07 * s + amp * math.sin(ph - 9.0 * s)))
        bot.append((-0.12 - 0.45 * s, 0.00 - 0.20 * s + amp * 1.15 * math.sin(ph + 0.9 - 9.0 * s)))
    poly(top + bot[::-1])

    # Broom: handle, tapered bristle fan with flutter, binding
    poly([(-0.46, -0.014), (0.50, -0.020), (0.54, 0.0), (0.50, 0.020), (-0.46, 0.014)])
    bris = [(-0.42, -0.04)]
    for j in range(6):
        ty = -0.14 + j * 0.056
        fl = 0.018 * math.sin(ph * 1.3 + j * 1.1)
        bris.append((-0.86 + 0.02 * math.sin(ph + j) , ty + fl))
        bris.append((-0.72, ty + 0.028 + fl * 0.6))
    bris.append((-0.42, 0.04))
    poly(bris)
    poly([(-0.46, -0.05), (-0.39, -0.05), (-0.39, 0.05), (-0.46, 0.05)])

    # Torso (leaning forward into the wind)
    poly([(-0.19, 0.01), (-0.08, -0.32), (0.09, -0.30), (0.08, 0.01)])

    # Legs dangling and swinging a little
    sw = 0.035 * math.sin(ph * 1.1)
    limb([(-0.05, -0.02), (0.07 + sw, 0.08), (0.03 + sw * 1.8, 0.23)], 0.07)
    poly([(-0.01 + sw * 1.8, 0.21), (0.065 + sw * 1.8, 0.21), (0.14 + sw * 1.8, 0.275), (-0.01 + sw * 1.8, 0.275)])
    limb([(-0.10, -0.02), (0.00 - sw, 0.09), (-0.05 - sw * 1.5, 0.23)], 0.062)

    # Arm reaching to the handle
    limb([(0.03, -0.26), (0.13, -0.15), (0.21, -0.02)], 0.055)

    # Head, nose, flowing hair
    hx, hy, hr = 0.08, -0.375, 0.078
    draw.ellipse((T(hx, hy)[0] - hr * k, T(hx, hy)[1] - hr * k, T(hx, hy)[0] + hr * k, T(hx, hy)[1] + hr * k), fill=255)
    poly([(0.13, -0.405), (0.225, -0.35), (0.14, -0.335)])
    hair = []
    for i in range(9):
        s = i / 8.0
        hair.append((0.01 - 0.30 * s, -0.40 + 0.04 * s + 0.03 * s * math.sin(ph * 1.2 - 8.0 * s)))
    hair2 = []
    for i in range(9):
        s = i / 8.0
        hair2.append((0.03 - 0.30 * s, -0.33 + 0.09 * s + 0.03 * s * math.sin(ph * 1.2 + 0.7 - 8.0 * s)))
    poly(hair + hair2[::-1])

    # Pointed hat with brim; tip bends back and wobbles in the wind
    fl = 0.025 * math.sin(ph * 1.4)
    tip = (-0.20 + fl, -0.72 + fl * 0.4)
    cone = (_ba_bezier((-0.03, -0.44), (-0.01, -0.54), (-0.08, -0.64), tip, 10)
            + _ba_bezier(tip, (0.00, -0.66), (0.10, -0.55), (0.17, -0.44), 10))
    poly(cone)
    brim = []
    for i in range(24):
        a = 2 * math.pi * i / 24
        brim.append((0.07 + 0.15 * math.cos(a), -0.44 + 0.024 * math.sin(a) - 0.022 * math.cos(a)))
    poly(brim)


def _make_bad_apple_frame(size: int, idx: int, total: int) -> Image.Image:
    """Original shadow-play loop sized for a zoetrope disc: every frame is white-on-black with a
    large, centred subject (small or empty frames vanish on the disc). First half: an apple
    squashes, hops and spins. Second half: a witch on a broom flies in place, bobbing."""
    t = (idx % total) / float(total)
    S = size * _BA_SS
    sil = Image.new("L", (S, S), 0)
    draw = ImageDraw.Draw(sil)

    if t < 0.5:
        u = t / 0.5
        r = S * 0.28
        ground = S * 0.93
        sx = sy = 1.0
        rot = 0.0
        h = 0.0
        if u < 0.15:  # anticipation squash
            q = math.sin(math.pi * u / 0.15)
            sy, sx = 1.0 - 0.18 * q, 1.0 + 0.14 * q
        elif u < 0.75:  # hop with one full spin, stretched on the way up/down
            v = (u - 0.15) / 0.60
            h = 4.0 * v * (1.0 - v) * S * 0.13
            rot = 2.0 * math.pi * _ba_ease_io(v)
            st = 0.10 * (1.0 - abs(2 * v - 1)) * math.cos(math.pi * v)
            sy, sx = 1.0 + abs(st), 1.0 - abs(st) * 0.7
        else:  # landing squash settling out
            v = (u - 0.75) / 0.25
            q = 0.20 * math.exp(-v * 4.0) * math.cos(math.pi * v * 1.5)
            sy, sx = 1.0 - q, 1.0 + q * 0.8
        ay = ground - 0.95 * r * sy - h
        _draw_apple(draw, S * 0.5, ay, r, 255, 0, rot, sx, sy)
    else:
        u = (t - 0.5) / 0.5
        k = S * 0.60
        bob = math.sin(2.0 * math.pi * u)
        ang = -0.08 + 0.07 * math.cos(2.0 * math.pi * u)
        cx = S * 0.5 + 0.16 * k
        cy = S * 0.5 + 0.22 * k + bob * S * 0.035
        _draw_witch(draw, cx, cy, ang, k, 2.0 * math.pi * 2.0 * u)

    return sil.resize((size, size), Image.LANCZOS)


def _make_depth_samples(target_dir: Path) -> None:
    sz = SAMPLE_PX
    k = sz / _REF
    cx = cy = sz / 2.0

    # 1. Floating Glowing Orb
    orb_img = target_dir / "depth-orb-img.png"
    orb_map = target_dir / "depth-orb-map.png"
    if not (orb_img.exists() and orb_map.exists()):
        im = Image.new("L", (sz, sz), 16)
        dm = Image.new("L", (sz, sz), 20)
        pi, pd = im.load(), dm.load()
        r_max = sz * 0.38
        for y in range(sz):
            for x in range(sz):
                dx, dy = (x - cx) / r_max, (y - cy) / r_max
                r2 = dx * dx + dy * dy
                if r2 <= 1.0:
                    z = math.sqrt(max(0.0, 1.0 - r2))
                    # Lit sphere with concentric holographic rings
                    ndotl = max(0.0, dx * -0.45 + dy * -0.45 + z * 0.77)
                    ring = 0.85 + 0.15 * math.sin(math.sqrt(r2) * 26.0)
                    pi[x, y] = int(min(255, max(0, (40 + 215 * ndotl) * ring)))
                    pd[x, y] = int(min(255, max(0, 40 + 215 * z)))
                else:
                    # Subtle starfield background
                    if (int(x / k) * 37 + int(y / k) * 91) % 211 == 0 and x % int(k) < 2 and y % int(k) < 2:
                        pi[x, y] = 170
        im.save(orb_img)
        dm.save(orb_map)

    # 2. Stepped Pyramid Relief
    pyr_img = target_dir / "depth-pyramid-img.png"
    pyr_map = target_dir / "depth-pyramid-map.png"
    if not (pyr_img.exists() and pyr_map.exists()):
        im = Image.new("L", (sz, sz), 14)
        dm = Image.new("L", (sz, sz), 10)
        di, dd = ImageDraw.Draw(im), ImageDraw.Draw(dm)
        steps = 6
        for s in range(steps):
            frac = 1.0 - s / steps
            pad = int(sz * (0.08 + 0.36 * (1.0 - frac)))
            depth_v = int(45 + (s / (steps - 1)) * 210)
            shade_v = int(65 + (s / (steps - 1)) * 185)
            dd.rectangle([pad, pad, sz - pad, sz - pad], fill=depth_v)
            di.rectangle([pad, pad, sz - pad, sz - pad], fill=shade_v, outline=255 if s % 2 == 0 else 200, width=max(1, round(2 * k)))
        im.save(pyr_img)
        dm.save(pyr_map)

    # 3. Faceted Crystal Emblem
    cry_img = target_dir / "depth-crystal-img.png"
    cry_map = target_dir / "depth-crystal-map.png"
    if not (cry_img.exists() and cry_map.exists()):
        im = Image.new("L", (sz, sz), 12)
        dm = Image.new("L", (sz, sz), 15)
        pi, pd = im.load(), dm.load()
        for y in range(sz):
            for x in range(sz):
                ax = abs(x - cx) / (sz * 0.40)
                ay = abs(y - cy) / (sz * 0.44)
                d_oct = max(ax * 0.9 + ay * 0.65, ay * 0.95)
                if d_oct <= 1.0:
                    z = 1.0 - d_oct
                    facet = 0.72 + 0.28 * (1 if (x - cx) * (y - cy) >= 0 else -0.35)
                    edge = 1.0 if d_oct > 0.92 else 0.0
                    pi[x, y] = int(min(255, max(0, (70 + 185 * z) * facet + edge * 80)))
                    pd[x, y] = int(min(255, max(0, 35 + 220 * z)))
        im.save(cry_img)
        dm.save(cry_map)


def _render_wire_cube(sz: int, yaw_deg: float, pitch_deg: float = 18.0) -> Image.Image:
    k = sz / _REF
    im = Image.new("L", (sz, sz), 10)
    dr = ImageDraw.Draw(im)
    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    verts = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    edges = [
        (0, 1), (0, 2), (0, 4), (1, 3), (1, 5), (2, 3),
        (2, 6), (3, 7), (4, 5), (4, 6), (5, 7), (6, 7),
    ]
    proj = []
    for x, y, z in verts:
        x1 = x * cy + z * sy
        z1 = -x * sy + z * cy
        y2 = y * cp - z1 * sp
        z2 = y * sp + z1 * cp
        persp = 3.2 / (4.2 - z2)
        px = sz / 2 + x1 * sz * 0.24 * persp
        py = sz / 2 - y2 * sz * 0.24 * persp
        proj.append((px, py, z2))
    # Inner floating diamond
    inner = [(0, -0.55, 0), (0, 0.55, 0), (-0.55, 0, 0), (0.55, 0, 0), (0, 0, -0.55), (0, 0, 0.55)]
    iproj = []
    for x, y, z in inner:
        x1 = x * cy + z * sy
        z1 = -x * sy + z * cy
        y2 = y * cp - z1 * sp
        z2 = y * sp + z1 * cp
        persp = 3.2 / (4.2 - z2)
        iproj.append((sz / 2 + x1 * sz * 0.24 * persp, sz / 2 - y2 * sz * 0.24 * persp, z2))
    for a, b in edges:
        depth_avg = (proj[a][2] + proj[b][2]) * 0.5
        col = int(min(255, max(110, 185 + depth_avg * 45)))
        dr.line([proj[a][:2], proj[b][:2]], fill=col, width=round(4 * k))
    for a in (0, 1):
        for b in (2, 3, 4, 5):
            dr.line([iproj[a][:2], iproj[b][:2]], fill=245, width=round(3 * k))
    for px, py, z2 in proj:
        r = (5 if z2 > 0 else 4) * k
        dr.ellipse([px - r, py - r, px + r, py + r], fill=255)
    return im


def _render_saturn_view(sz: int, yaw_deg: float) -> Image.Image:
    k = sz / _REF
    im = Image.new("L", (sz, sz), 10)
    dr = ImageDraw.Draw(im)
    cx = cy = sz / 2.0
    shift = math.sin(math.radians(yaw_deg)) * sz * 0.14
    # Back ring arc
    dr.ellipse([cx - 94 * k + shift * 0.5, cy - 30 * k, cx + 94 * k + shift * 0.5, cy + 30 * k], outline=195, width=round(6 * k))
    dr.ellipse([cx - 78 * k + shift * 0.5, cy - 22 * k, cx + 78 * k + shift * 0.5, cy + 22 * k], outline=140, width=round(3 * k))
    # Planet body
    r = 46 * k
    dr.ellipse([cx - r - shift * 0.35, cy - r, cx + r - shift * 0.35, cy + r], fill=225, outline=255, width=round(2 * k))
    # Front ring arc overlay
    dr.arc([cx - 94 * k + shift * 0.5, cy - 30 * k, cx + 94 * k + shift * 0.5, cy + 30 * k], start=0, end=180, fill=255, width=round(7 * k))
    return im


def _make_multiview_and_stereo_samples(target_dir: Path) -> None:
    sz = SAMPLE_PX
    k = sz / _REF
    # Multi-angle frames: 5-view cube & 5-view saturn
    # Frame 1 is the leftmost camera, the left eye's side: it has the largest yaw, so near parts sit further right in it.
    angles = [16, 8, 0, -8, -16]
    for i, ang in enumerate(angles, start=1):
        p1 = target_dir / f"frames-cube-{i}.png"
        if not p1.exists():
            _render_wire_cube(sz, ang + 22).save(p1)
        p2 = target_dir / f"frames-saturn-{i}.png"
        if not p2.exists():
            _render_saturn_view(sz, ang * 1.4).save(p2)

    # Left + Right stereo pairs
    if not (target_dir / "lr-cube-left.png").exists():
        _render_wire_cube(sz, 28).save(target_dir / "lr-cube-left.png")
    if not (target_dir / "lr-cube-right.png").exists():
        _render_wire_cube(sz, 16).save(target_dir / "lr-cube-right.png")

    def _rings_eye(offset_px: float) -> Image.Image:
        im = Image.new("L", (sz, sz), 10)
        dr = ImageDraw.Draw(im)
        cx = cy = sz / 2.0
        for idx, (rad, depth) in enumerate([(92 * k, -0.6), (68 * k, 0.0), (44 * k, 0.65), (20 * k, 1.2)]):
            ox = cx + offset_px * k * depth
            col = 140 + idx * 38
            dr.ellipse([ox - rad, cy - rad, ox + rad, cy + rad], outline=min(255, col), width=round(6 * k))
        return im

    if not (target_dir / "lr-rings-left.png").exists():
        _rings_eye(-9.0).save(target_dir / "lr-rings-left.png")
    if not (target_dir / "lr-rings-right.png").exists():
        _rings_eye(9.0).save(target_dir / "lr-rings-right.png")

    # Side-by-Side (SBS) stereo images
    sbs_pyr = target_dir / "sbs-pyramid.png"
    if not sbs_pyr.exists():
        sbs = Image.new("L", (sz * 2, sz), 10)
        for side, sign in ((0, -1), (1, 1)):
            eye = Image.new("L", (sz, sz), 10)
            dr = ImageDraw.Draw(eye)
            for s in range(6):
                pad = int((20 + s * 16) * k)
                shift = int(sign * (s - 2) * 3.2 * k)
                col = int(110 + s * 28)
                dr.rectangle([pad + shift, pad, sz - pad + shift, sz - pad], outline=min(255, col), width=round(4 * k))
            sbs.paste(eye, (side * sz, 0))
        sbs.save(sbs_pyr)

    sbs_tun = target_dir / "sbs-tunnel.png"
    if not sbs_tun.exists():
        sbs = Image.new("L", (sz * 2, sz), 10)
        sbs.paste(_rings_eye(-10.0), (0, 0))
        sbs.paste(_rings_eye(10.0), (sz, 0))
        sbs.save(sbs_tun)



SAMPLE_SPLAT_NAME = "splat-ringed-planet.splat"


def _make_sample_splat(target_dir: Path, count: int = 36000) -> None:
    """Procedural 3D Gaussian Splat (Antimatter15 .splat, 32 B/splat): banded planet,
    tilted ring and a small moon. Deterministic, ~1.1 MB, no external assets."""
    out = target_dir / SAMPLE_SPLAT_NAME
    if out.exists():
        return
    import numpy as np

    rng = np.random.default_rng(1234)
    n_planet, n_moon = int(count * 0.55), int(count * 0.07)
    n_ring = count - n_planet - n_moon

    # Planet: points on a sphere (r=1), colour bands by latitude.
    v = rng.normal(size=(n_planet, 3))
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    lat = v[:, 1]
    band = 0.5 + 0.5 * np.sin(lat * 11.0 + 0.6 * np.sin(np.arctan2(v[:, 2], v[:, 0]) * 3.0))
    c_a, c_b = np.array([235, 170, 90]), np.array([120, 70, 160])
    planet_col = (c_a * band[:, None] + c_b * (1 - band[:, None]))
    planet_pos = v * 1.0
    planet_scale = np.full((n_planet, 3), 0.035)

    # Ring: annulus r in [1.45, 2.2] with gaps, tilted 24 degrees about X.
    r = rng.uniform(1.45, 2.2, n_ring)
    keep = ~((r > 1.78) & (r < 1.86))
    r = np.where(keep, r, r + 0.12)
    th = rng.uniform(0, 2 * np.pi, n_ring)
    ring = np.stack([r * np.cos(th), rng.normal(0, 0.012, n_ring), r * np.sin(th)], axis=1)
    tilt = np.radians(24.0)
    rot_x = np.array([[1, 0, 0], [0, np.cos(tilt), -np.sin(tilt)], [0, np.sin(tilt), np.cos(tilt)]])
    ring_pos = ring @ rot_x.T
    t = (r - 1.45) / 0.75
    ring_col = np.stack([90 + 120 * t, 200 - 40 * t, 255 - 60 * t], axis=1)
    ring_scale = np.stack([np.full(n_ring, 0.03), np.full(n_ring, 0.008), np.full(n_ring, 0.03)], axis=1)

    # Moon: small grey-blue sphere.
    m = rng.normal(size=(n_moon, 3))
    m /= np.linalg.norm(m, axis=1, keepdims=True)
    moon_pos = m * 0.28 + np.array([2.55, 0.85, -0.6])
    shade = 0.75 + 0.25 * m[:, 1]
    moon_col = np.stack([170 * shade, 185 * shade, 215 * shade], axis=1)
    moon_scale = np.full((n_moon, 3), 0.022)

    pos = np.concatenate([planet_pos, ring_pos, moon_pos]).astype("<f4")
    scale = np.concatenate([planet_scale, ring_scale, moon_scale]).astype("<f4")
    col = np.clip(np.concatenate([planet_col, ring_col, moon_col]), 0, 255).astype(np.uint8)
    alpha = np.concatenate([np.full(n_planet, 235), np.full(n_ring, 170), np.full(n_moon, 235)]).astype(np.uint8)

    rec = np.zeros(len(pos), dtype=[("pos", "<f4", (3,)), ("scale", "<f4", (3,)), ("rgba", "u1", (4,)), ("rot", "u1", (4,))])
    rec["pos"] = pos
    rec["scale"] = scale
    rec["rgba"][:, :3] = col
    rec["rgba"][:, 3] = alpha
    rec["rot"] = np.array([255, 128, 128, 128], dtype=np.uint8)  # identity quaternion (w=1)
    tmp = out.with_suffix(".tmp")
    rec.tofile(tmp)
    tmp.replace(out)

def ensure_builtin_samples(target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)

    star_gif = target_dir / "zoe-spinning-star.gif"
    if not star_gif.exists():
        frames = [
            _make_star_frame(256, 2 * math.pi * k / 36.0, math.sin(2 * math.pi * k / 36.0))
            for k in range(36)
        ]
        frames[0].save(
            star_gif,
            save_all=True,
            append_images=frames[1:],
            duration=60,
            loop=0,
            disposal=2,
        )

    wave_gif = target_dir / "zoe-wave-rings.gif"
    if not wave_gif.exists():
        frames = [
            _make_wave_frame(256, 2 * math.pi * k / 36.0)
            for k in range(36)
        ]
        frames[0].save(
            wave_gif,
            save_all=True,
            append_images=frames[1:],
            duration=60,
            loop=0,
            disposal=2,
        )

    runner_gif = target_dir / "zoe-stopmotion-runner.gif"
    if not runner_gif.exists():
        frames = [
            _make_runner_frame(256, 2 * math.pi * k / 16.0)
            for k in range(16)
        ]
        frames[0].save(
            runner_gif,
            save_all=True,
            append_images=frames[1:],
            duration=80,
            loop=0,
            disposal=2,
        )

    bad_apple_gif = target_dir / "zoe-bad-apple.gif"
    if not bad_apple_gif.exists():
        frames = [_make_bad_apple_frame(256, k, _BA_FRAMES) for k in range(_BA_FRAMES)]
        frames[0].save(
            bad_apple_gif,
            save_all=True,
            append_images=frames[1:],
            duration=80,
            loop=0,
            disposal=2,
        )

    _make_tilt_geo(target_dir)
    _make_art2d_samples(target_dir)
    _make_depth_samples(target_dir)
    _make_multiview_and_stereo_samples(target_dir)
    _make_sample_splat(target_dir)
