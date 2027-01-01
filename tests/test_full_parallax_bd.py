"""The Blu-ray gate disc image (docs/specs/full-parallax.md). Only a few clusters are made, never a whole image."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "scripts")]

import bluray as bd  # noqa: E402
import full_parallax as fp  # noqa: E402
import full_parallax_bd as fbd  # noqa: E402
import full_parallax_gate as gate  # noqa: E402
import sim_full_parallax as sim  # noqa: E402
import sim_gate_disc as dvd  # noqa: E402
import sim_gate_disc_bd as check  # noqa: E402

PRESET = {"mediaType": "bdr", "innerRadiusMm": 23.987214, "outerRadiusMm": 57.9887784, "totalSectors": 12219392,
          "trackPitchUm": 0.31992126, "channelBitLengthNm": 74.5}


@pytest.fixture(scope="module")
def preset(tmp_path_factory):
    path = tmp_path_factory.mktemp("preset") / "my-cn2.json"
    path.write_text(json.dumps(PRESET), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def planned():
    near = {"A": (-4.1, 34.1), "B": (-1.3, 48.1), "D": (0.1, 44.1)}
    places = np.array(list(near.values()))
    return gate.gate_atlas(fp.BD, 4, lambda vx, vy: (np.abs(np.stack([vx, vy], -1)[:, None] - places).max(-1) < 1.0).any(1))


@pytest.fixture(scope="module", params=["flat", "cubic"])
def encoder(request, preset, planned):
    pgeom = fbd.load_preset(str(preset) if request.param == "flat" else "bdre-25-cmcmag-cn2")
    return fbd.Encoder(planned[0], bd.track_geometry(pgeom))


def clusters_at(geom, radii):
    return np.array([int(geom.arc_length_at_radius(r) / geom.cluster_length_mm) + i for r in radii for i in range(5)])


def test_byte_centres_match_the_modulator():
    """Each data byte sits where the encoder's own DC control and 1-7PP steps put its 8 bits."""
    bits = np.zeros(bd.FRAME_PAYLOAD_BITS, int)
    with_dc, _ = bd.insert_dc_control(list(bits))
    assert len(with_dc) == bd.FRAME_DATA_BITS and len(bd.modulate_17pp(with_dc)) == bd.FRAME_DATA_CHANNEL_BITS
    # where every payload bit lands: walk the blocks as insert_dc_control does
    place, pos, left = [], 0, bd.DC_FIRST_BLOCK_BITS
    for _ in range(bd.FRAME_PAYLOAD_BITS):
        if left == 0:
            pos, left = pos + 1, bd.DC_BLOCK_BITS
        place.append(pos)
        pos, left = pos + 1, left - 1
    place = np.array(place).reshape(155, 8)
    middle = bd.FRAME_SYNC_CHANNEL_BITS + 1.5 * (place.mean(1) + 0.5)
    slots = [j for j in range(155) if j not in (38, 77, 116)]
    assert np.abs(fbd.byte_centre_bits() - middle[slots]).max() <= 1.0  # 1 bit = 0.07 um, only where a DC bit splits a byte
    assert np.allclose(fbd.byte_centre_bits(), check.SLOT_BITS[slots])


def test_every_byte_is_the_atlas_value_where_the_drive_writes_it(encoder, planned):
    """Image bytes -> drive model -> the reference `Atlas.byte_at` at each byte's own place on the spiral."""
    geom, atlas = encoder.geom, planned[0]
    clusters = clusters_at(geom, [26.0, 34.1, 44.1, 48.1, 54.0, 56.5])
    image = encoder.payload(clusters)
    arc = (2760 + np.arange(496)[:, None] * 1932 + check.SLOT_BITS) * geom.cluster_length_mm / 962_136
    lit = same = total = 0
    for c, payload in zip(clusters, image):
        data, chosen = check.recorded(payload, int(c), np.random.default_rng(0))
        assert chosen.sum() == 65536
        r, theta = fbd.locate(geom, (c * geom.cluster_length_mm + arc)[chosen])
        want = atlas.byte_at(r * np.sin(theta), -r * np.cos(theta), theta)
        same += int((data[chosen] == want).sum())
        lit += int((want == fp.BD.light).sum())
        total += len(want)
    assert lit > 50_000  # the clusters do cross the picture
    assert total - same <= total * 1e-6  # a phase on the very edge between light and dark may round either way


def test_image_passes_the_bd_encoders_own_round_trip(encoder):
    clusters = clusters_at(encoder.geom, [54.0])[:2]
    image = encoder.payload(clusters)
    disc = encoder.wanted(clusters).reshape(2, -1)[:, fbd.USER_POSITIONS].reshape(2, 32, 2048)
    for i, c in enumerate(clusters):
        for s in (0, 31):
            assert bd.verify_inverted_sector(image[i, s].tobytes(), disc[i, s].tobytes(), bd.FIRST_LAYER0_PSN + int(c) * 32 + s)["ok"]


def test_first_cluster_has_the_file_system(encoder):
    data = encoder.payload(np.arange(2))
    assert bytes(data[0, 16, 1:6]) == b"CD001"
    assert int.from_bytes(bytes(data[0, 16, 80:84]), "little") == bd.SECTORS_PER_LAYER
    assert bytes(data[1, 16, 1:6]) != b"CD001"


def test_zones_do_not_overlap_on_bd(planned):
    """The encoder works zone by zone, which is only right when no place belongs to two of them."""
    atlas = planned[0]
    x, y = np.meshgrid(np.arange(-58, 58, 0.1), np.arange(-58, 58, 0.1))
    hits = sum(p.covers(x, y).astype(int) for p in atlas.patches)
    for s in gate.gate_sectors(fp.BD):
        x0, x1, y0, y1 = s.box
        vx, vy = gate.turn(-s.clock_deg, x, y)
        hits = hits + ((vx > x0) & (vx < x1) & (vy > y0) & (vy < y1))
    assert hits.max() == 1


def test_fan_patch_lights_as_the_maths_says(preset, planned):
    """A patch 60 degrees to the side through the drive model: as bright as the same zone plate on paper, and far
    brighter than the same patch on a DVD, whose bytes are longer."""
    geom = bd.track_geometry(fbd.load_preset(str(preset)))
    x, y = dvd.ring_point("outer", 60)
    small = 0.08  # mm: a smaller cell than the picture's, to keep the test fast
    words, s, share = check.read_cell(geom, fbd.Encoder(planned[0], geom).payload, x, y, small)
    eta = check.light_to(planned[0], words, s, [(0.0, 70.0)])[0]
    ft = abs(float(sim.fan_ring(54.25, 60)[0]))
    word = lambda medium: float(np.sinc(ft * medium.word_um) ** 2)  # noqa: E731
    assert 0.78 < share < 0.9
    assert eta == pytest.approx(share ** 2 * word(fp.BD), rel=0.12)
    assert word(fp.BD) > 1.8 * word(fp.DVD)


@pytest.mark.parametrize("change, message", [
    ({"mediaType": "dvd"}, "mediaType"), ({"innerRadiusMm": None}, "missing innerRadiusMm"),
    ({"outerRadiusMm": "wide"}, "positive number"), ({"totalSectors": 11826176}, "whole layer"),
    ({"outerRadiusMm": 50}, "24 to 58"), ({"innerRadiusMm": 60}, "smaller")])
def test_a_wrong_preset_is_an_error(tmp_path, change, message):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({**PRESET, **change}), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        fbd.load_preset(str(path))


def test_preset_names(tmp_path, preset):
    with pytest.raises(ValueError, match="built-in"):
        fbd.load_preset("no-such-preset")
    with pytest.raises(ValueError, match="cannot read"):
        fbd.load_preset(str(tmp_path / "gone.json"))
    clash = tmp_path / "bdr-25-htl.json"  # the app's loader would use the built-in of that name
    clash.write_text(json.dumps(PRESET), encoding="utf-8")
    with pytest.raises(ValueError, match="Rename"):
        fbd.load_preset(str(clash))
    assert bd.track_geometry(fbd.load_preset(str(preset))).pitch_mm == pytest.approx(0.3199212576e-3, abs=1e-12)


def test_write_image_in_pieces(tmp_path, preset, planned):
    """A 4 MB stand-in: pieces land at their own place, the temporary file is gone, a full disk is refused."""
    pgeom = fbd.load_preset(str(preset))
    out = tmp_path / "small.iso"
    fbd.write_image(planned[0], pgeom, out, 2, clusters=70, say=lambda line: None)
    want = fbd.Encoder(planned[0], bd.track_geometry(pgeom)).payload(np.arange(70))
    got = np.fromfile(out, np.uint8).reshape(want.shape)
    got[0, 16:21] = want[0, 16:21]  # the file system holds the time of the build
    assert np.array_equal(got, want)
    assert list(tmp_path.iterdir()) == [out]
    with pytest.raises(ValueError, match="GB free"):
        fbd.write_image(planned[0], pgeom, out, 1, clusters=10 ** 9)


def test_bd_note_and_medium():
    note = gate.viewer_note(fp.BD)
    assert "BD" in note and "spare" in note and "GO" in note
    assert "spare" not in gate.viewer_note(fp.DVD)
