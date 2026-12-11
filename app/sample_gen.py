import math
from pathlib import Path

from PIL import Image, ImageDraw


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
    size = 512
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
                (cx + math.cos(a - math.pi / 2) * 185, cy + math.sin(a - math.pi / 2) * 185)
                for a in (0, 2 * math.pi / 3, 4 * math.pi / 3)
            ]
            draw.polygon(pts, fill=255)
            pts_in = [
                (cx + math.cos(a - math.pi / 2) * 95, cy + math.sin(a - math.pi / 2) * 95)
                for a in (0, 2 * math.pi / 3, 4 * math.pi / 3)
            ]
            draw.polygon(pts_in, fill=0)
        elif kind == "diamond":
            pts = [(cx, cy - 195), (cx + 150, cy), (cx, cy + 195), (cx - 150, cy)]
            draw.polygon(pts, fill=255)
            pts_in = [(cx, cy - 100), (cx + 75, cy), (cx, cy + 100), (cx - 75, cy)]
            draw.polygon(pts_in, fill=0)
        elif kind == "star":
            pts = []
            for i in range(12):
                a = i * math.pi / 6.0 - math.pi / 2
                r = 195 if i % 2 == 0 else 85
                pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
            draw.polygon(pts, fill=255)
        elif kind == "ring":
            draw.ellipse((cx - 190, cy - 190, cx + 190, cy + 190), outline=255, width=36)
            draw.ellipse((cx - 105, cy - 105, cx + 105, cy + 105), outline=255, width=28)
            draw.ellipse((cx - 32, cy - 32, cx + 32, cy + 32), fill=255)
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


def _draw_apple(draw: ImageDraw.ImageDraw, ax: float, ay: float, r: float, fg: int, bg: int, rot: float = 0.0) -> None:
    """Draw a bold high-contrast Bad Apple silhouette with stem, leaf, and bite."""
    ca, sa = math.cos(rot), math.sin(rot)

    def _pt(dx: float, dy: float) -> tuple[float, float]:
        return (ax + dx * ca - dy * sa, ay + dx * sa + dy * ca)

    # Twin-lobed apple body via smooth parametric heart-apple contour
    pts = []
    for i in range(48):
        th = (2 * math.pi * i) / 48.0
        # Slight top dimple and bottom taper
        rx = r * (0.98 + 0.12 * math.sin(th) * math.sin(th))
        ry = r * (0.92 - 0.18 * math.exp(-((th - 1.5 * math.pi) ** 2) * 5.0))
        dx = math.cos(th) * rx
        dy = math.sin(th) * ry
        # Indent bottom slightly
        if math.sin(th) > 0.75:
            dy -= r * 0.08 * (math.sin(th) - 0.75) / 0.25
        pts.append(_pt(dx, dy))
    draw.polygon(pts, fill=fg)

    # Stem
    stem_pts = [_pt(-r * 0.05, -r * 0.72), _pt(r * 0.14, -r * 1.28), _pt(r * 0.26, -r * 1.22), _pt(r * 0.07, -r * 0.72)]
    draw.polygon(stem_pts, fill=fg)

    # Leaf
    leaf_pts = [
        _pt(r * 0.10, -r * 1.02),
        _pt(r * 0.56, -r * 1.32),
        _pt(r * 0.84, -r * 1.02),
        _pt(r * 0.44, -r * 0.80),
    ]
    draw.polygon(leaf_pts, fill=fg)

    # Subtle crescent highlight cut inside apple for instant silhouette recognition
    bx, by = _pt(r * 0.42, -r * 0.18)
    br = r * 0.22
    draw.ellipse((bx - br, by - br, bx + br, by + br), fill=bg)


def _make_bad_apple_frame(size: int, idx: int, total: int) -> Image.Image:
    """Iconic high-contrast B&W Bad Apple!! shadow-art silhouette loop for Zoetrope discs."""
    t = (idx % total) / float(total)
    phase = 2.0 * math.pi * t

    # Dramatic polarity inversion during the middle chorus beat (classic Bad Apple PV motif)
    invert_beat = 0.46 <= t < 0.78
    bg = 255 if invert_beat else 0
    fg = 0 if invert_beat else 255

    im = Image.new("L", (size, size), bg)
    draw = ImageDraw.Draw(im)
    cx, cy = size * 0.5, size * 0.5

    # Circular frame clip glow / moon backdrop
    moon_r = size * 0.42
    if not invert_beat:
        # Sweeping crescent moon arc behind the silhouette
        moon_shift = math.sin(phase) * size * 0.05
        draw.ellipse(
            (cx - moon_r + moon_shift, cy - moon_r, cx + moon_r + moon_shift, cy + moon_r),
            outline=fg,
            width=max(3, int(size * 0.016)),
        )
    else:
        # Rotating Yin-Yang ring backdrop during inverted beat
        ring_r = size * 0.41
        draw.ellipse((cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r), outline=fg, width=max(4, int(size * 0.02)))
        for k in range(2):
            a = phase * 2.0 + k * math.pi
            ox = cx + math.cos(a) * size * 0.30
            oy = cy + math.sin(a) * size * 0.30
            pr = size * 0.045
            draw.ellipse((ox - pr, oy - pr, ox + pr, oy + pr), fill=fg)

    # Silhouette dancer with iconic pointed witch hat & billowing skirt
    sway = math.sin(phase) * size * 0.045
    bob = abs(math.sin(phase * 2.0)) * size * 0.025
    fx = cx - size * 0.08 + sway
    fy = cy + size * 0.08 - bob

    # Flowing skirt / dress (flares with spin motion)
    flare = size * (0.17 + 0.05 * math.sin(phase * 2.0))
    skirt_pts = [
        (fx - size * 0.035, fy - size * 0.04),
        (fx + size * 0.045, fy - size * 0.04),
        (fx + flare + sway * 0.5, fy + size * 0.25),
        (fx + size * 0.02, fy + size * 0.28),
        (fx - flare * 0.92 + sway * 0.5, fy + size * 0.24),
    ]
    draw.polygon(skirt_pts, fill=fg)

    # Torso & head
    torso_pts = [
        (fx - size * 0.04, fy - size * 0.03),
        (fx + size * 0.045, fy - size * 0.03),
        (fx + size * 0.055, fy - size * 0.16),
        (fx - size * 0.035, fy - size * 0.16),
    ]
    draw.polygon(torso_pts, fill=fg)
    hx, hy = fx + size * 0.01, fy - size * 0.215
    hr = size * 0.058
    draw.ellipse((hx - hr, hy - hr, hx + hr, hy + hr), fill=fg)

    # Flowing hair ribbon trailing behind
    hair_wave = math.sin(phase * 2.0 - 0.8) * size * 0.05
    hair_pts = [
        (hx - size * 0.03, hy - size * 0.01),
        (hx - size * 0.15, hy + size * 0.04 + hair_wave),
        (hx - size * 0.20, hy + size * 0.13 + hair_wave),
        (hx - size * 0.06, hy + size * 0.09),
    ]
    draw.polygon(hair_pts, fill=fg)

    # Pointed witch hat (tilts gently with motion)
    hat_tilt = math.sin(phase) * size * 0.035
    brim_pts = [
        (hx - size * 0.13, hy - size * 0.035),
        (hx + size * 0.13, hy - size * 0.055),
        (hx + size * 0.10, hy - size * 0.015),
        (hx - size * 0.11, hy - size * 0.005),
    ]
    draw.polygon(brim_pts, fill=fg)
    cone_pts = [
        (hx - size * 0.075, hy - size * 0.04),
        (hx + size * 0.075, hy - size * 0.05),
        (hx - size * 0.03 + hat_tilt, hy - size * 0.21),
    ]
    draw.polygon(cone_pts, fill=fg)

    # Outstretched arm tossing/catching the apple
    arm_lift = math.sin(phase) * size * 0.09
    shoulder = (fx + size * 0.04, fy - size * 0.13)
    hand = (fx + size * 0.20, fy - size * 0.15 - arm_lift)
    draw.line([shoulder, hand], fill=fg, width=max(6, int(size * 0.034)))

    # Trailing cape / second arm
    back_hand = (fx - size * 0.14, fy - size * 0.05 + arm_lift * 0.5)
    draw.line([(fx - size * 0.03, fy - size * 0.13), back_hand], fill=fg, width=max(5, int(size * 0.03)))

    # Tossed Bad Apple arcing high above her outstretched hand and spinning smoothly
    arc = math.sin(math.pi * ((t + 0.12) % 1.0))
    apple_x = cx + size * 0.17 + math.cos(phase) * size * 0.05
    apple_y = cy + size * 0.03 - arc * size * 0.30
    apple_r = size * (0.085 + 0.025 * arc)
    _draw_apple(draw, apple_x, apple_y, apple_r, fg=fg, bg=bg, rot=phase * 1.5)

    # Orbiting shadow petals / musical sparkles
    for p_i in range(5):
        pa = phase + p_i * (2.0 * math.pi / 5.0)
        px = cx + math.cos(pa) * size * 0.36
        py = cy + math.sin(pa * 1.0) * size * 0.33
        pr = size * 0.022
        draw.polygon(
            [(px, py - pr * 1.4), (px + pr, py), (px, py + pr * 1.4), (px - pr, py)],
            fill=fg,
        )

    return im


def _make_depth_samples(target_dir: Path) -> None:
    sz = 256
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
                    if (x * 37 + y * 91) % 211 == 0:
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
            di.rectangle([pad, pad, sz - pad, sz - pad], fill=shade_v, outline=255 if s % 2 == 0 else 200, width=2)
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
        dr.line([proj[a][:2], proj[b][:2]], fill=col, width=4)
    for a in (0, 1):
        for b in (2, 3, 4, 5):
            dr.line([iproj[a][:2], iproj[b][:2]], fill=245, width=3)
    for px, py, z2 in proj:
        r = 5 if z2 > 0 else 4
        dr.ellipse([px - r, py - r, px + r, py + r], fill=255)
    return im


def _render_saturn_view(sz: int, yaw_deg: float) -> Image.Image:
    im = Image.new("L", (sz, sz), 10)
    dr = ImageDraw.Draw(im)
    cx = cy = sz / 2.0
    shift = math.sin(math.radians(yaw_deg)) * sz * 0.14
    # Back ring arc
    dr.ellipse([cx - 94 + shift * 0.5, cy - 30, cx + 94 + shift * 0.5, cy + 30], outline=195, width=6)
    dr.ellipse([cx - 78 + shift * 0.5, cy - 22, cx + 78 + shift * 0.5, cy + 22], outline=140, width=3)
    # Planet body
    r = 46
    dr.ellipse([cx - r - shift * 0.35, cy - r, cx + r - shift * 0.35, cy + r], fill=225, outline=255, width=2)
    # Front ring arc overlay
    dr.arc([cx - 94 + shift * 0.5, cy - 30, cx + 94 + shift * 0.5, cy + 30], start=0, end=180, fill=255, width=7)
    return im


def _make_multiview_and_stereo_samples(target_dir: Path) -> None:
    sz = 256
    # Multi-angle frames: 5-view cube & 5-view saturn
    angles = [-16, -8, 0, 8, 16]
    for i, ang in enumerate(angles, start=1):
        p1 = target_dir / f"frames-cube-{i}.png"
        if not p1.exists():
            _render_wire_cube(sz, ang + 22).save(p1)
        p2 = target_dir / f"frames-saturn-{i}.png"
        if not p2.exists():
            _render_saturn_view(sz, ang * 1.4).save(p2)

    # Left + Right stereo pairs
    if not (target_dir / "lr-cube-left.png").exists():
        _render_wire_cube(sz, 16).save(target_dir / "lr-cube-left.png")
    if not (target_dir / "lr-cube-right.png").exists():
        _render_wire_cube(sz, 28).save(target_dir / "lr-cube-right.png")

    def _rings_eye(offset_px: float) -> Image.Image:
        im = Image.new("L", (sz, sz), 10)
        dr = ImageDraw.Draw(im)
        cx = cy = sz / 2.0
        for idx, (rad, depth) in enumerate([(92, -0.6), (68, 0.0), (44, 0.65), (20, 1.2)]):
            ox = cx + offset_px * depth
            col = 140 + idx * 38
            dr.ellipse([ox - rad, cy - rad, ox + rad, cy + rad], outline=min(255, col), width=6)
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
                pad = int(20 + s * 16)
                shift = int(sign * (s - 2) * 3.2)
                col = int(110 + s * 28)
                dr.rectangle([pad + shift, pad, sz - pad + shift, sz - pad], outline=min(255, col), width=4)
            sbs.paste(eye, (side * sz, 0))
        sbs.save(sbs_pyr)

    sbs_tun = target_dir / "sbs-tunnel.png"
    if not sbs_tun.exists():
        sbs = Image.new("L", (sz * 2, sz), 10)
        sbs.paste(_rings_eye(-10.0), (0, 0))
        sbs.paste(_rings_eye(10.0), (sz, 0))
        sbs.save(sbs_tun)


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
        frames = [_make_bad_apple_frame(256, k, 32) for k in range(32)]
        frames[0].save(
            bad_apple_gif,
            save_all=True,
            append_images=frames[1:],
            duration=65,
            loop=0,
            disposal=2,
        )

    _make_tilt_geo(target_dir)
    _make_art2d_samples(target_dir)
    _make_depth_samples(target_dir)
    _make_multiview_and_stereo_samples(target_dir)
