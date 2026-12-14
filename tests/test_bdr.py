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
