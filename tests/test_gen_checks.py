"""Generator numbers and choices are refused, not clamped; BD-R presets per batch; preset names; the view preview."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path

import pytest
from jsharness import func, run
from PIL import Image
from test_r2_decisions import _settings, client, srv, started  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))


def _depth_post(client, preset="dvd-5-120mm", **data):  # noqa: F811
    buf = io.BytesIO()
    Image.linear_gradient("L").resize((64, 64)).save(buf, "PNG")
    files = {f: (f"{f}.png", buf.getvalue(), "image/png") for f in ("image_file", "depth_file")}
    return client.post("/api/generate/hologram", data={"mode": "depth", "preset": preset, "name": "h", **data}, files=files)


@pytest.mark.parametrize(
    "data, field",
    [
        ({"turn": "31"}, "turn"), ({"turn": "nan"}, "turn"), ({"distance": "10"}, "distance"), ({"detail": "0.5"}, "detail"),
        ({"views": "8"}, "views"), ({"copies": "9"}, "copies"), ({"width": "90"}, "width"), ({"width": "10"}, "width"),
        ({"move_x": "41"}, "move_x"), ({"move_y": "-35"}, "move_y"), ({"seam_feather": "21"}, "seam_feather"),
        ({"zoom": "inf"}, "zoom"), ({"patterns": "dots"}, "patterns"), ({"off_mode": "off"}, "off_mode"),
        ({"splat_render_mode": "cloud"}, "splat_render_mode"),
    ],
)
def test_a_dvd_hologram_refuses_what_the_engine_would_change(client, started, data, field):  # noqa: F811
    r = _depth_post(client, **data)
    assert r.status_code == 400 and r.json()["detail"].startswith(field), r.text
    assert not started


@pytest.mark.parametrize(
    "data", [{"width": "90", "large": "true"}, {"parallax_axis": "vertical", "move_y": "-35"}, {"full_disc": "true", "move_y": "-35"}]
)
def test_the_wider_limits_of_large_vertical_and_full_disc(client, started, data):  # noqa: F811
    r = _depth_post(client, **data)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "url, data, field",
    [
        ("tilt", {"threshold": "2"}, "threshold"), ("tilt", {"width": "300"}, "width"), ("tilt", {"move_y": "-200"}, "move_y"),
        ("art2d", {"width": "300"}, "width"), ("art2d", {"rotate": "nan"}, "rotate"),
        ("zoetrope", {"frames": "500"}, "frames"), ("zoetrope", {"threshold": "-1"}, "threshold"), ("zoetrope", {"engine": "lower"}, "engine"),
        ("art2d", {"preset": "bdr-25-htl", "bdr_carrier": "zz"}, "bdr_carrier"),
        ("tilt", {"preset": "bdr-25-htl", "bdr_band_mode": "wide"}, "bdr_band_mode"),
    ],
)
def test_the_other_builders_refuse_too(client, started, url, data, field):  # noqa: F811
    buf = io.BytesIO()
    Image.new("L", (16, 16)).save(buf, "PNG")
    r = client.post(f"/api/generate/{url}", data={"name": "x", "preset": "dvd-5-120mm", **data},
                    files={"image_file": ("a.png", buf.getvalue(), "image/png")})
    assert r.status_code == 400 and r.json()["detail"].startswith(field), r.text
    assert not started


def test_bdr_takes_three_views_from_a_higher_setting_and_says_so(srv, client, started, monkeypatch):  # noqa: F811
    _settings(srv, default_views=7)
    monkeypatch.setattr(srv, "build_bdr_hologram_iso", lambda *a, **k: None)
    assert _depth_post(client, "bdr-25-htl", views="4").status_code == 400
    r = _depth_post(client, "bdr-25-htl")
    assert r.status_code == 200, r.text
    logs: list[str] = []
    try:
        started[-1]["py_task"](logs.append, lambda: False)
    except Exception:  # the stubbed builder writes no disc
        pass
    assert logs and "Settings asks for 7 views" in logs[0]


def test_mcp_refuses_a_number_that_is_not_finite_and_shows_the_real_limits():
    import gen_limits
    import mcp_server

    schema = mcp_server._obj({"turn": mcp_server._n("Turn")})
    with pytest.raises(mcp_server.ToolError, match="finite"):
        mcp_server.validate_args(schema, {"turn": float("nan")})
    assert gen_limits.problem("turn", float("inf"), 1, 30)
    src = (ROOT / "app" / "mcp_server.py").read_text(encoding="utf-8")
    assert '"Total turn across views, degrees", **_r("turn")' in src


def test_renaming_a_measured_cd_preset_changes_the_shown_name(tmp_path, monkeypatch):
    import server

    monkeypatch.setattr(server, "PRESETS_DIR", tmp_path)
    f = tmp_path / "calibrated-cdr.json"
    f.write_text(json.dumps({"cdPresets": [{"id": "calibrated-cdr", "displayName": "Old", "name": "Old"}]}))
    out = asyncio.run(server.rename_preset(preset_id="calibrated-cdr", new_name="New"))
    [now] = tmp_path.glob("*.json") if not f.exists() else [f]
    assert json.loads(now.read_text())["cdPresets"][0]["displayName"] == "New", out


def test_a_preset_name_never_holds_two_dots():
    import server

    assert server.slugify("v..2...final") == "v.2.final"


def test_a_batch_only_preset_is_listed_for_every_batch_calibrated_with_it(srv):  # noqa: F811
    srv.BATCHES_FILE.write_text(json.dumps({"batches": [
        {"id": "A", "calibrated": True, "calibrated_preset": "mine"},
        {"id": "B", "calibrated": True, "calibrated_preset": "mine"},
    ], "active": "B"}))
    presets = [{"id": "mine", "scope": "batch", "batch_ids": ["A"]}]
    srv._show_with_calibrated_batches(presets)
    assert presets[0]["batch_ids"] == ["A", "B"]


def test_a_blank_known_disc_keeps_the_batchs_own_measured_preset(srv, started, monkeypatch):  # noqa: F811
    monkeypatch.setattr(srv, "builtin_bd_preset_for_media_id", lambda mid: "bdr-25-htl")
    monkeypatch.setattr(srv, "_measured_bd_preset_kept", lambda known, batch_id="": "bdr-x-measured")
    srv._start_bdr_calibration(None, "CMCMAG/BA5", blank=True)
    logs: list[str] = []
    started[-1]["py_task"](logs.append, lambda: False)
    assert "preset_file" not in started[-1]["meta"] and "bdr-x-measured" in logs[0]


VIEW_STUBS = r"""
const holoPreviewState = { frameImages: [1, 2, 3, 4, 5] };
const fields = {}, form = $("#form-hologram");
form.querySelector = (s) => fields[(s.match(/name="(\w+)"/) || [])[1]] || null;
const isVerticalParallax = () => false, isSplatDepth = () => false, HOLO_DEFAULT_WIDTH = 26;
"""


def test_a_stereo_pair_and_a_frame_set_are_previewed_with_their_own_views():
    run(VIEW_STUBS + func("getHoloFormVals") + func("holoViewAt") + func("getViewPanels") + r"""
for (const [mode, views] of [["sbs", 2], ["two", 2], ["frames", 5]]) {
  $("#holo-mode-input").value = mode;
  const v = { ...getHoloFormVals(), tilt: 0 };
  check(v.views === views, mode + " views " + v.views);
  check(getViewPanels(600, 400, false, v).every((p) => !p.label.includes("°")), mode + " shows degrees");
}
""")


def test_a_squeezed_picture_is_drawn_at_full_width():
    parallax = (ROOT / "app" / "static" / "parallax.js").read_text(encoding="utf-8")
    picture = parallax[parallax.index("function holoViewPicture"):]
    picture = picture[: picture.index("\n}\n") + 3]
    run(VIEW_STUBS + picture + func("drawViewPanel") + r"""
holoPreviewState.image = { width: 200, height: 100 };
const screenArt = (i) => i, pvTok = () => ({}), drawn = [];
const ctx = new Proxy({}, { get: (_, k) => (k === "drawImage" ? (...a) => drawn.push(a) : () => {}), set: () => true });
fields.squeezed = { checked: true };
drawViewPanel(ctx, { px: 0, py: 0, pw: 212, ph: 112, cx: 106, yaw: 0, shift: -1, label: "Left" }, { mode: "sbs", vertical: false });
check(drawn[0][7] === 200 && drawn[0][8] === 100, "drawn " + drawn[0][7] + " x " + drawn[0][8]);
""")
