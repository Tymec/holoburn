"""The photo check on drawn photos: a picture burned with one track geometry onto a disc that has another, seen at an
angle, turned, mirrored, partly dark."""
import importlib.util
import json
import math
from pathlib import Path

import cv2
import numpy as np
import pytest

from app import bluray as B
from app import disc_photo as D

SECTORS = 12_219_392
BURNED = {"r_inner_mm": 23.9873, "track_pitch_um": 0.31992, "total_sectors": SECTORS}
REAL = B.BluRayTrackGeometry(23.9872131, 0.31992153)  # what the Hidden-test disc was measured to be, by hand


def draw_map(seed: int = 3, px: int = 600) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((px, px, 3), 18, np.uint8)
    f = px / 120.0
    for _ in range(170):
        r, a = rng.uniform(24, 58), rng.uniform(0, 2 * np.pi)
        at = (int(px / 2 + f * r * np.sin(a)), int(px / 2 - f * r * np.cos(a)))
        size = (int(f * rng.uniform(1.5, 5)), int(f * rng.uniform(1.5, 5)))
        cv2.ellipse(img, at, size, rng.uniform(0, 180), rng.uniform(0, 90), rng.uniform(200, 360), (102, 214, 255), 2, cv2.LINE_AA)
    y, x = np.mgrid[:px, :px]
    r = np.hypot(x + 0.5 - px / 2, y + 0.5 - px / 2) / f
    img[(r < 24) | (r > 58)] = 18
    return img


def sector_twist(real) -> tuple[np.ndarray, np.ndarray]:
    """Where sectors land against where the encoder thought they would, one sector at a time (rad, from the hub out)."""
    burned = B.track_geometry(BURNED)
    pts = [(burned.locate_sector(s), real.locate_sector(s)) for s in range(1000, SECTORS, 60_000)]
    r = np.array([a["radius_mm"] for a, _ in pts])
    return r, np.array([b["spiral_angle_rad"] - a["spiral_angle_rad"] for a, b in pts])


def shoot(map_img: np.ndarray, twist=None, turn_deg: float = 70.0, tilt: float = 0.25, mirror: bool = False,
          lit=lambda r, t: np.ones_like(r), shift=(0, 0), size=(760, 700), scale: float = 5.0, seed: int = 1) -> np.ndarray:
    """A photo of the disc. `twist` = (radii, rad); `tilt` = how strong the perspective is."""
    h, w = size
    v, u = np.mgrid[:h, :w].astype(float)
    hom = np.array([[scale, 0.4, w / 2 + shift[0]], [-0.2, scale * 0.85, h / 2 + shift[1]], [tilt / 300, tilt / 150, 1.0]])
    x, y = D._project(np.linalg.inv(hom), u, v)
    if mirror:
        x = -x
    r, t = np.hypot(x, y), np.arctan2(x, -y) - math.radians(turn_deg)
    if twist is not None:
        t = t - np.interp(r, *twist)
    f = map_img.shape[1] / 120.0
    pic = cv2.remap(map_img, ((r * np.sin(t) + 60) * f - 0.5).astype(np.float32), ((-r * np.cos(t) + 60) * f - 0.5).astype(np.float32),
                    cv2.INTER_LINEAR).astype(float)
    out = np.where((r < 60)[..., None], 30 + (pic - 18) * (0.45 * lit(r, t + math.radians(turn_deg)))[..., None], 95.0)
    out[r < 20] = 12
    out[r < 16] = 190
    out[r < 7.5] = 95
    noise = np.random.default_rng(seed).normal(0, 3, out.shape)
    return np.clip(cv2.GaussianBlur(out, (0, 0), 0.7) + noise, 0, 255).astype(np.uint8)


@pytest.fixture(scope="module")
def map_img():
    return draw_map()


@pytest.fixture(scope="module")
def target(map_img):
    return D.MapPicture.of(map_img)


@pytest.fixture(scope="module")
def twisted(map_img, target):
    """One photo of a twisted disc, matched once for the tests that only need a match."""
    return D.match_photo(shoot(map_img, sector_twist(REAL)), target, "a.png")


def expected(real, r):
    return np.degrees(D.preset_twist(B.track_geometry(BURNED), real, np.asarray(r, float)))


def test_twist_has_the_sign_and_size_of_the_sectors():
    r, t = sector_twist(REAL)
    got = D.preset_twist(B.track_geometry(BURNED), REAL, r)
    assert got - got[0] == pytest.approx(t - t[0], abs=1e-4)
    # the values measured by hand from the video of the real disc
    hand = {25: -18.2, 28: -9.4, 32: -2.8, 36: -0.1, 44: -2.0, 48: -5.4, 52: -9.8, 56: -15.2, 57: -16.7}
    assert expected(REAL, list(hand)) == pytest.approx(list(hand.values()), abs=0.25)


def test_a_turned_tilted_photo_gives_the_preset_of_the_disc(twisted):
    check = D.check_photos([twisted], BURNED)
    assert check.status == "twisted" and check.mirrored is False
    rings = check.rings()
    assert len(rings) >= 10 and all(0 <= q["confidence"] <= 1 for q in rings)
    assert [q["twist_deg"] for q in rings] == pytest.approx(list(expected(REAL, [q["radius_mm"] for q in rings])), abs=0.5)
    assert check.preset is not None
    fixed = B.BluRayTrackGeometry(check.preset["innerRadiusMm"], check.preset["trackPitchUm"])
    left = np.degrees(D.preset_twist(fixed, REAL, np.linspace(24, 58, 12)))
    assert np.abs(left).max() < 0.4
    json.dumps(check.as_dict())


def test_a_straight_picture_keeps_its_preset(map_img, target):
    check = D.check_photos([D.match_photo(shoot(map_img, turn_deg=200), target)], BURNED)
    assert check.status == "straight" and check.preset is None


def test_mirrored_is_seen_and_gives_no_preset_unless_the_camera_did_it(map_img, target):
    m = D.match_photo(shoot(map_img, sector_twist(REAL), mirror=True), target)
    check = D.check_photos([m], BURNED)
    assert check.mirrored and check.status == "unknown" and check.preset is None and "mirrored" in check.message
    selfie = D.check_photos([m], BURNED, camera_mirrored=True)
    assert selfie.preset and selfie.preset["innerRadiusMm"] == pytest.approx(REAL.r0, abs=3e-6)


def test_photos_that_each_show_a_part_add_up(map_img, target):
    tw = sector_twist(REAL)
    shots = [shoot(map_img, tw, turn_deg=a, tilt=b, lit=lambda r, t, c=c: (np.cos(t - c) > -0.2).astype(float), shift=s, seed=n)
             for n, (a, b, c, s) in enumerate([(20, 0.2, 0.5, (120, 0)), (250, -0.2, 2.5, (0, 60))])]
    matches = [D.match_photo(p, target, str(i)) for i, p in enumerate(shots)]
    assert all(m.good for m in matches)
    check = D.check_photos(matches, BURNED)
    assert check.preset and check.preset["innerRadiusMm"] == pytest.approx(REAL.r0, abs=4e-6)
    assert sum(q["patches"] for q in check.rings()) > max(sum(q["patches"] for q in D.check_photos([m], BURNED).rings()) for m in matches)


def test_another_picture_cannot_tell(map_img):
    other = D.MapPicture.of(draw_map(seed=99))
    m = D.match_photo(shoot(map_img), other, "x.png")
    check = D.check_photos([m], BURNED)
    assert check.status == "unknown" and check.preset is None and check.rings() == [] and "x.png" in check.reasons[0]


def test_a_narrow_lit_ring_cannot_tell(map_img, target):
    lit = shoot(map_img, sector_twist(REAL), lit=lambda r, t: ((r > 40) & (r < 50)).astype(float))
    check = D.check_photos([D.match_photo(lit, target)], BURNED)
    assert check.status == "unknown" and check.preset is None
    assert all(38 <= q["radius_mm"] <= 52 for q in check.rings())


def test_a_twist_no_preset_makes_is_not_corrected(twisted):
    want = twisted.patches.want
    r, t = np.hypot(*want.T), np.arctan2(want[:, 0], -want[:, 1])
    t = t + np.radians(2.0) * np.sin((r - 24) / 34 * 4 * np.pi)
    p = D.Patches(want, np.stack([r * np.sin(t), -r * np.cos(t)], 1), twisted.patches.ncc, twisted.patches.tried)
    fit = D.fit_patches([p], [np.zeros(3)], per_radius=False)
    fit.inliers = [np.ones(len(r), bool)]
    wavy = D.PhotoMatch("wavy", twisted.photo, np.zeros(3), False, 9.0, p, fit)
    check = D.check_photos([wavy], BURNED)
    assert check.status == "unknown" and check.preset is None and "does not follow" in check.message


def test_no_disc_needs_points_and_rough_points_do(map_img, target):
    flat = np.full((300, 300, 3), 90, np.uint8)
    assert "rim" in D.match_photo(flat, target).note
    # the photo of the first test, clicked a few pixels off
    hom = np.array([[5.0, 0.4, 350], [-0.2, 4.25, 380], [0.25 / 300, 0.25 / 150, 1.0]])
    a = np.radians([10, 80, 150, 200, 260, 320])
    x, y = D._project(hom, 60 * np.sin(a), -60 * np.cos(a))
    rim = np.stack([x + [3, -3, 2, -2, 3, 0], y + [-2, 3, 3, -3, 0, 2]], 1)
    m = D.match_photo(shoot(map_img, sector_twist(REAL)), target, rim=rim)
    assert m.good
    with pytest.raises(D.PhotoError):
        D.views_from_points(flat, rim[:4])


@pytest.mark.parametrize("pgeom", [
    BURNED,
    dict(BURNED, r_outer_mm=57.9887, pitch_from_radii=True, shear_trim_deg=3.0),
    dict(B.BUILTIN_BDR_PRESET_MAP["bdre-25-cmcmag-cn2"]),
])
def test_the_corrected_preset_loads_and_takes_the_twist_out(pgeom, tmp_path):
    b, c = np.linalg.solve(D._ENDS_M, np.radians([-23.7, -18.9]))
    preset = D.correct_preset(pgeom, b, c)
    (tmp_path / "fixed.json").write_text(json.dumps(preset))
    fixed = B.track_geometry(B.load_bdr_preset_geometry("fixed", tmp_path))
    r = np.linspace(24.5, 57.5, 9)
    got = np.degrees(D.preset_twist(B.track_geometry(pgeom), fixed, r))
    assert got == pytest.approx(np.degrees(b * (1 / r - 1 / 40) + c * (r - 40)), abs=0.02)


def _script():
    spec = importlib.util.spec_from_file_location("photo_check", Path(__file__).parents[1] / "scripts" / "photo_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_command_line(map_img, tmp_path, capsys):
    cli = _script()
    cv2.imwrite(str(tmp_path / "m.png"), map_img)
    cv2.imwrite(str(tmp_path / "p.png"), shoot(map_img, sector_twist(REAL)))
    outer = B.BluRayTrackGeometry(23.9873, 0.31992).radius_at_arc(SECTORS * REAL.sector_length_mm)[0]
    preset = tmp_path / "used.json"
    preset.write_text(json.dumps({"mediaType": "bdr", "innerRadiusMm": 23.9873, "outerRadiusMm": outer, "trackPitchUm": 0.31992,
                                  "totalSectors": SECTORS}))
    before = preset.read_text()
    args = ["--map", str(tmp_path / "m.png"), "--overlay", str(tmp_path / "o.jpg"), "--json", str(tmp_path / "p.png"), "--preset"]
    assert cli.main([*args, str(preset)]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["preset"]["innerRadiusMm"] == pytest.approx(REAL.r0, abs=3e-6)
    assert cv2.imread(str(tmp_path / "o.jpg")).shape[1] == 1800
    assert preset.read_text() == before and sorted(p.name for p in tmp_path.iterdir()) == ["m.png", "o.jpg", "p.png", "used.json"]


@pytest.mark.parametrize("text", [None, "{", "[]", '{"mediaType": "bdr"}'])
def test_command_line_refuses_a_preset_it_cannot_read(text, tmp_path, capsys):
    path = tmp_path / "bad.json"
    if text is not None:
        path.write_text(text)
    assert _script().main(["--map", "m.png", "--preset", str(path), "p.png"]) == 2
    assert "bad.json" in capsys.readouterr().err
