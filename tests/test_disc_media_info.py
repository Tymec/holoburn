"""The disc type never blocks a burn: it only adds an info note (owner rule, 2026-12-17)."""
import pytest

from app.bluray import analyze_drive_media, parse_mediainfo_extra


def probe(media, *, blank=True, sectors=None, mid=None, raw_mediainfo=""):
    return analyze_drive_media(
        no_disc=False, is_blank=blank, media_type=media, mid=mid, free_sectors=sectors, raw_mediainfo=raw_mediainfo
    )


@pytest.mark.parametrize("media", ["DVD-RW", "DVD+RW", "DVD-RAM"])
@pytest.mark.parametrize("blank", [True, False])
def test_rewritable_dvd_is_info_and_burns(media, blank):
    r = probe(media, blank=blank, sectors=2_295_104)
    assert r["status"] == "info" and r["burn_allowed"] is True
    assert r["is_rewritable"] is True and r["recommended_engine"] == "growisofs"
    assert "dimmer, lower-contrast" in r["detail"]
    assert ("overwrite it" in r["detail"]) is (not blank)


@pytest.mark.parametrize("blank", [True, False])
def test_bd_re_is_info_and_burns(blank):
    r = probe("BD-RE", blank=blank, sectors=12_219_392)
    assert r["status"] == "info" and r["burn_allowed"] is True
    assert r["is_rewritable"] is True and r["media_class"] == "bd-re"
    assert r["recommended_engine"] == "growisofs"


def test_bd_r_lth_is_info():
    r = probe("BD-R", sectors=12_219_392, mid="VERBAT-IML-000")
    assert r["is_lth"] is True and r["status"] == "info" and r["burn_allowed"] is True
    assert "untested" in r["detail"] and "results may vary" in r["detail"]


def test_dual_layer_bd_and_dvd_are_info():
    bd = probe("BD-R DL", sectors=24_000_000)
    assert bd["is_dual_layer"] and bd["status"] == "info" and bd["burn_allowed"] is True
    dvd = probe("DVD+R DL", sectors=4_000_000)
    assert dvd["is_dual_layer"] and dvd["status"] == "info" and dvd["burn_allowed"] is True
    assert dvd["recommended_engine"] == "growisofs"


def test_formatted_spare_area_bd_r_is_info():
    r = probe("BD-R", sectors=11_826_176)
    assert r["has_spare_areas"] and r["status"] == "info" and r["burn_allowed"] is True


@pytest.mark.parametrize("media", ["CD-R", "CD-RW"])
def test_cd_is_info_and_uses_xorriso(media):
    r = probe(media)
    assert r["status"] == "info" and r["burn_allowed"] is True and r["is_cd"] is True
    assert r["recommended_engine"] == "xorriso" and "experimental" not in r["detail"] and "2D pictures" in r["detail"] and r["format"] == "cd"


@pytest.mark.parametrize("media,sectors", [("DVD-R", 2_295_104), ("DVD+R", 2_295_104), ("BD-R", 12_219_392)])
def test_plain_blank_discs_are_ok(media, sectors):
    r = probe(media, sectors=sectors)
    assert r["status"] == "ok" and r["burn_allowed"] is True
    assert r["recommended_engine"] == ("xorriso" if media == "BD-R" else "growisofs")


@pytest.mark.parametrize("media,sectors", [("DVD-R", 2_295_104), ("BD-R", 12_219_392), ("CD-R", None), ("DVD+R DL", 4_000_000)])
def test_written_write_once_disc_is_the_only_refusal(media, sectors):
    r = probe(media, blank=False, sectors=sectors)
    assert r["status"] == "warn" and r["burn_allowed"] is False
    assert "Already Written" in r["title"]


def test_no_disc_is_empty():
    r = analyze_drive_media(no_disc=True, is_blank=False, media_type=None, mid=None, free_sectors=None)
    assert r["status"] == "empty" and r["burn_allowed"] is False


def test_drive_named_bd_re_does_not_make_a_dvd_r_rewritable():
    r = analyze_drive_media(
        no_disc=False, is_blank=True, media_type="DVD-R Sequential", mid="RITEKF1", free_sectors=2_297_888,
        raw_info="Device: HL-DT-ST BD-RE BP60NB10", raw_mediainfo="Product: HL-DT-ST BD-RE BP60NB10",
    )
    assert r["is_rewritable"] is False and r["is_bdr"] is False and r["is_dvd"] is True


@pytest.mark.parametrize("sectors, spare", [(12219392, False), (11826176, True)])
def test_used_bd_re_spare_areas_go_by_its_size(sectors, spare):
    raw = (
        "INQUIRY:                [PIONEER ][BD-RW   BDR-UD03][1.14]\n"
        " Mounted Media:         43h, BD-RE\n"
        "READ FORMAT CAPACITIES:\n"
        f" formatted:\t\t{sectors}*2048=0\n"
        " 00h(3000):\t\t11826176*2048=24220008448\n"
        " Free Blocks:           0*2KB\n"
        f"READ CAPACITY:          {sectors}*2048=0\n"
    )
    assert parse_mediainfo_extra(raw)["has_spare_areas"] is spare
