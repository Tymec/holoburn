"""The built-in per-stock BD presets (holodisc bdStock, DiscImageStudio community) and their geometry."""

import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import bluray as B  # noqa: E402


@pytest.mark.parametrize("pid", [p["id"] for p in B.BUILTIN_BDR_PRESETS])
def test_each_stock_preset_fills_the_layer_between_its_radii(pid):
    g = B.load_bdr_preset_geometry(pid)
    geom = B.track_geometry(g)
    assert g["pitch_from_radii"] and 0.318 < g["track_pitch_um"] < 0.322
    assert geom.r0 == pytest.approx(g["r_inner_mm"], abs=1e-12)
    assert geom.radius_after_clusters(B.CLUSTERS_PER_LAYER) == pytest.approx(g["r_outer_mm"], abs=1e-6)


@pytest.mark.parametrize("mid, pid", [
    ("CMCMAG-CN2-000", "bdre-25-cmcmag-cn2"), ("CMCMAG/CN2", "bdre-25-cmcmag-cn2"), ("CMC MAG/BA5/0", "bdr-25-cmcmag-ba5"),
    ("VERBAT-IMf-000", "bdr-25-verbatim-htl"), ("MKM-003-00", "bdr-25-verbatim-mkm"), ("RITEK/BR3/0", "bdr-25-ritek-htl"),
    ("VERBAT-IMe-000", None), ("DAXONB/BR1", None), ("", None), (None, None),
])
def test_media_ids_pick_the_stock_preset(mid, pid):
    assert B.builtin_bd_preset_for_media_id(mid) == pid


def test_holodisc_ba5_pitch_and_the_cn2_turn_count():
    assert B.load_bdr_preset_geometry("bdr-25-cmcmag-ba5")["track_pitch_um"] == pytest.approx(0.319911, abs=2e-6)
    cn2 = B.track_geometry(B.load_bdr_preset_geometry("bdre-25-cmcmag-cn2"))
    assert isinstance(cn2, B.BluRayCubicPitchGeometry)
    assert cn2._theta[-1] / (2 * math.pi) == pytest.approx(106281.04, abs=0.05)  # DiscImageStudio's D210-1 spiral


def test_a_flat_pitch_profile_is_the_constant_pitch_spiral():
    r0, r1 = 23.987, 57.988
    cubic = B.BluRayCubicPitchGeometry(r0, r1, B.SECTORS_PER_LAYER, 0.0, 0.0, 0.0)
    flat = B.BluRayTrackGeometry(r0, B.pitch_from_radii_um(r0, r1, B.SECTORS_PER_LAYER))
    arcs = np.linspace(0.0, cubic.track_length_mm, 20001)
    ra, ta = cubic.radius_and_theta_vectorized(arcs)
    rb, tb = flat.radius_and_theta_vectorized(arcs)
    assert np.abs(ra - rb).max() < 1e-9
    assert np.degrees(np.abs(np.angle(np.exp(1j * (ta - tb))))).max() < 1e-3


@pytest.mark.parametrize("shear", [-12.0, -3.0, 6.0])
def test_shear_trim_leans_the_35_to_45_mm_band_like_holodisc(shear):
    base = B.load_bdr_preset_geometry("bdr-25-cmcmag-ba5")
    nominal, trimmed = B.track_geometry(base), B.track_geometry(dict(base, shear_trim_deg=shear))
    a, b = nominal.arc_length_at_radius(35.0), nominal.arc_length_at_radius(45.0)
    extra = B._turned_between(trimmed, a, b) - B._turned_between(nominal, a, b)
    assert extra == pytest.approx(0.25 * math.tan(math.radians(shear)), rel=1e-4)
    assert abs(trimmed.radius_after_clusters(B.CLUSTERS_PER_LAYER) - base["r_outer_mm"]) < 0.002  # a few µm


def test_shear_trim_out_of_range_is_refused():
    with pytest.raises(ValueError):
        B.track_geometry(dict(B.load_bdr_preset_geometry("bdr-25-htl"), shear_trim_deg=61))


def test_a_preset_file_with_a_pitch_profile_loads_the_cubic_geometry(tmp_path):
    (tmp_path / "dis.json").write_text('{"innerRadiusMm": 23.9872146, "outerRadiusMm": 57.98877805, "totalSectors": 12219392,'
                                       ' "pitchLinear": 5.35e-06, "pitchQuadratic": -1.26e-05, "pitchCubic": 8.14e-06}')
    g = B.load_bdr_preset_geometry("dis", tmp_path)
    assert g["pitch_from_radii"] and isinstance(B.track_geometry(g), B.BluRayCubicPitchGeometry)
