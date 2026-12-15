"""DVD-RW / DVD+RW / DVD-RAM are an untested warning, not a block (M8.26)."""
import pytest

from app.bluray import analyze_drive_media


@pytest.mark.parametrize("media", ["DVD-RW", "DVD+RW", "DVD-RAM"])
@pytest.mark.parametrize("is_blank", [True, False])
def test_rewritable_dvd_warns_but_burns(media, is_blank):
    r = analyze_drive_media(
        no_disc=False, is_blank=is_blank, media_type=media, mid=None, free_sectors=2_295_104
    )
    assert r["status"] == "warn"
    assert r["burn_allowed"] is True
    assert r["is_rewritable"] is True
    assert "untested" in r["title"].lower()


def test_dual_layer_and_cd_stay_blocked():
    cd = analyze_drive_media(no_disc=False, is_blank=True, media_type="CD-R", mid=None, free_sectors=None)
    assert cd["status"] == "block" and cd["burn_allowed"] is False
