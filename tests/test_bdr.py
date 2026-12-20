"""BD-R builds put each byte where the drive will write it, not where it sits in the file."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import bluray


def _as_written(user: np.ndarray) -> np.ndarray:
    """A cluster's 32 x 2048 user bytes as frames x columns, placed codeword by codeword like the drive does."""
    frames = np.full((496, 152), -1, dtype=np.int16)
    block = np.concatenate([user, np.full((32, 4), -1, dtype=np.int16)], axis=1).ravel()  # 4 EDC bytes per sector
    for word in range(304):
        for n in range(216):
            frames[2 * n + word % 2, (word // 2 - 3 * n) % 152] = block[word * 216 + n]
    return frames


def test_bytes_land_in_disc_order(tmp_path):
    columns = np.arange(152, dtype=np.uint8)
    tiles = [np.zeros(152, np.uint8), columns, 255 - columns]  # dark, two carriers
    seen: list[np.ndarray] = []

    def sampler(r_mm, theta_rad):
        seen.append(r_mm.copy())
        picked = (np.arange(r_mm.size) % 3 - 1).astype(np.int8)  # -1, 0, 1 in turn along the track
        return picked, np.ones(r_mm.size, np.float32)

    iso = tmp_path / "bd.iso"
    bluray._stream_bdr_iso(iso, 2, bluray.BD_GEOMETRY, "TEST", tiles[1:], tiles[0], sampler)

    samples = 432 * 4  # per cluster
    assert seen[0].size == 2 * samples and np.all(np.diff(seen[0]) > 0)  # in order along the track

    # Cluster 1 (cluster 0 carries the filesystem): undo the scrambler, then write it the way the drive does.
    payload = np.fromfile(iso, np.uint8).reshape(2, 32, 2048)[1]
    keys = bluray.batch_cluster_keystreams_2048(np.array([bluray.FIRST_LAYER0_PSN + 32]))
    written = _as_written((payload ^ keys).astype(np.int16))

    run = samples + np.arange(432)[:, None] * 4 + np.arange(152) // 38  # sample behind each frame and column
    expected = np.vstack(tiles)[run % 3, np.arange(152)].astype(np.int16)
    ours = written[:432]
    mine = ours >= 0  # EDC bytes are the drive's own
    assert mine.sum() == 32 * 2048
    np.testing.assert_array_equal(ours[mine], expected[mine])


def fold(x, y, copies, **kw):
    x, y = np.array(x, float), np.array(y, float)
    theta = np.arctan2(y, x)
    return bluray._apply_copies_transform(x, y, np.hypot(x, y), theta, -50.0, 20.0, copies,
                                          kw.pop("upright", False), 0.0, **kw)


def test_mirrored_turned_copy_reflects_about_its_centre_line():
    top_and_bottom = ([10.0, 10.0], [-40.0, 40.0])
    px, py, mirrored = fold(*top_and_bottom, 2)
    assert np.allclose(px, [10, -10]) and np.allclose(py, [-40, -40]) and not mirrored.any()
    px, py, mirrored = fold(*top_and_bottom, 2, mirror=True)
    assert np.allclose(px, [10, 10]) and np.allclose(py, [-40, -40]) and mirrored.tolist() == [False, True]


def test_mirrored_upright_copy_flips_where_it_sits():
    px, py, mirrored = fold([13.0, 13.0], [-40.0, 40.0], 2, upright=True, mirror=True, box_cx=3.0)
    assert np.allclose(px, [13, -7]) and np.allclose(py, [-40, -40]) and mirrored.tolist() == [False, True]


def test_every_second_copy_is_mirrored_and_only_with_an_even_count():
    at = np.radians([0, 90, 180, 270])
    x, y = 40 * np.sin(at), -40 * np.cos(at)
    assert fold(x, y, 4, mirror=True)[2].tolist() == [False, True, False, True]
    assert not fold(x, y, 3, mirror=True)[2].any() and not fold(x, y, 1, mirror=True)[2].any()


def _bdr_sampler(monkeypatch, tmp_path, **kw):
    """The sampler a BD-R hologram build would stream with, and its log, without writing the disc."""
    got, log = {}, []
    monkeypatch.setattr(bluray, "_stream_bdr_iso", lambda *a, **k: got.setdefault("sampler", a[6]) and {})
    view = np.full((40, 40), 1.0, np.float32)
    bluray.build_bdr_hologram_iso(tmp_path / "bd.iso", [view, view], emit=log.append, **kw)
    return got["sampler"], " ".join(log)


def test_full_disc_bd_r_picture_covers_both_halves(monkeypatch, tmp_path):
    r = np.array([40.0, 40.0])
    theta = np.array([0.0, np.pi])  # 12 and 6 o'clock
    full, log = _bdr_sampler(monkeypatch, tmp_path, width_mm=116, full_disc=True, copies=2)
    assert "box=116.0x116.0 mm" in log and "copies=1" in log
    assert (full(r, theta)[0] >= 0).tolist() == [True, True]
    top, log = _bdr_sampler(monkeypatch, tmp_path, width_mm=116, large=True)
    assert "box=116.0x116.0 mm" in log  # without full disc: the same size, its middle 41 mm up
    assert (top(r, theta)[0] >= 0).tolist() == [True, False]


def test_a_bd_build_writes_its_layout_map(monkeypatch, tmp_path):
    """A BD output had no preview at all (2026-12-20): <name>-map.png is drawn from the encoder's own sampler."""
    from PIL import Image

    sampler, _ = _bdr_sampler(monkeypatch, tmp_path, width_mm=116, full_disc=True)
    geom = bluray.BluRayTrackGeometry(inner_radius_mm=24.0, track_pitch_um=0.32, channel_bit_length_nm=74.5)
    out = bluray.write_bdr_map_preview(tmp_path / "bd-map.png", sampler, geom, bluray.CLUSTERS_PER_LAYER, 2, px=200)
    im = np.asarray(Image.open(out).convert("RGB")).astype(int)
    assert im.shape == (200, 200, 3)
    assert im[100, 100].sum() < 3 * 40  # the hub: no data
    assert im[100 - 67, 100].sum() > 3 * 60 and im[100 + 67, 100].sum() > 3 * 60  # 40 mm up and down: the bright picture
