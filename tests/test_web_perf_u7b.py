"""UI performance and motion (design audit X4): small thumbnails, gzip for the page, preview loops and caches."""

import gzip
import os
import sys
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from jsharness import JS, block, func, run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import server  # noqa: E402

PLAIN = {"Accept-Encoding": "identity"}
GZ = {"Accept-Encoding": "gzip"}


@pytest.fixture
def client():
    return TestClient(server.app)


@pytest.fixture
def output(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUTS_DIR", tmp_path)
    d = tmp_path / "20260101-000000_cat"
    d.mkdir()
    Image.new("RGB", (1200, 900), (200, 40, 40)).save(d / "cat.png")
    os.utime(d, ns=(1_000_000_000, 1_000_000_000))
    return d


def url(d, name="cat.png", q="?w=256"):
    return f"/api/outputs/{d.name}/file/{name}{q}"


def size_of(response):
    return Image.open(BytesIO(response.content)).size


def test_the_small_copy_is_made_once_and_follows_the_picture(client, output):
    r = client.get(url(output))
    assert r.status_code == 200 and size_of(r) == (256, 192)
    thumb = output / ".thumbs" / "cat.png"
    assert thumb.is_file() and output.stat().st_mtime_ns == 1_000_000_000, "the list order stays"
    assert sorted(p.name for p in output.glob("*.png")) == ["cat.png"]
    assert sorted(p.name for p in thumb.parent.iterdir()) == ["cat.png"], "no temporary file left"
    made = thumb.stat().st_ino
    client.get(url(output))
    assert thumb.stat().st_ino == made, "made once"
    Image.new("RGB", (900, 1200), (1, 2, 3)).save(output / "cat.png")
    assert size_of(client.get(url(output))) == (192, 256)
    assert size_of(client.get(url(output, q=""))) == (900, 1200), "the original is as it was"
    listed = next(i for i in client.get("/api/outputs").json()["items"] if i["id"] == output.name)
    assert listed["previews"] == [url(output, q="")]
    assert client.delete(f"/api/outputs/{output.name}").status_code == 200
    assert not output.exists()


def test_what_cannot_be_reduced_is_served_as_it_is(client, output, monkeypatch):
    (output / "broken.png").write_bytes(b"not a picture")
    assert client.get(url(output, "broken.png")).content == b"not a picture"
    monkeypatch.setattr(server, "OUTPUT_THUMB_MAX_PIXELS", 1000)
    assert size_of(client.get(url(output))) == (1200, 900)
    assert not (output / ".thumbs" / "cat.png").exists()


def test_w_takes_one_size_of_png_files_inside_the_folder(client, output):
    assert client.get(url(output, q="?w=128")).status_code == 400
    assert client.get(url(output, q="?w=abc")).status_code == 422
    (output / "cat-key.txt").write_text("key", encoding="utf-8")
    assert client.get(url(output, "cat-key.txt")).content == b"key"
    assert client.get(url(output, "missing.png")).status_code == 404
    assert client.get("/api/outputs/%2E%2E/file/cat.png?w=256").status_code == 404
    assert not (output / ".thumbs").exists()


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/static/style.css"])
def test_the_page_is_compressed_for_those_who_take_it(client, path):
    plain = client.get(path, headers=PLAIN)
    packed = client.get(path, headers=GZ)
    assert "content-encoding" not in plain.headers and packed.headers["content-encoding"] == "gzip"
    assert packed.content == plain.content  # the client unpacks it
    assert int(packed.headers["content-length"]) < len(plain.content) / 2
    assert plain.headers["etag"] != packed.headers["etag"]
    for r in (plain, packed):
        assert r.headers["vary"] == "Accept-Encoding" and r.headers["cache-control"] == "no-cache"
        assert "frame-ancestors" in r.headers["content-security-policy"]
    for head, r in ((PLAIN, plain), (GZ, packed)):
        again = client.get(path, headers={**head, "If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and again.headers["etag"] == r.headers["etag"] and not again.content
        h = client.head(path, headers=head)
        assert h.status_code == 200 and not h.content
        assert h.headers["content-length"] == r.headers["content-length"] and h.headers["etag"] == r.headers["etag"]
    ranged = client.get(path, headers={**GZ, "Range": "bytes=0-9"})
    assert "content-encoding" not in ranged.headers and ranged.content[:10] == plain.content[:10]
    assert "content-encoding" not in client.get(path, headers={"Accept-Encoding": "gzip;q=0, br"}).headers


def test_a_changed_file_is_compressed_again_and_nothing_else_is(client, output, tmp_path):
    from web_gzip import GzipStaticFiles

    static = tmp_path / "static"
    static.mkdir()
    (static / "a.js").write_text("one();" * 100, encoding="utf-8")
    c = TestClient(GzipStaticFiles(directory=static))
    with c.stream("GET", "/a.js", headers=GZ) as r:
        assert gzip.decompress(b"".join(r.iter_raw())) == b"one();" * 100
    (static / "a.js").write_text("two();" * 120, encoding="utf-8")
    assert c.get("/a.js", headers=GZ).content == b"two();" * 120
    assert "content-encoding" not in client.get(url(output, q=""), headers=GZ).headers


# ── app.js ──

CANVAS = r"""
let made = 0, loops = 0;
document.createElement = () => ({ n: ++made, getContext: () => ({ drawImage() {}, putImageData() {},
  getImageData: () => { loops++; return { data: new Uint8ClampedArray([255, 255, 255, 255]) }; } }) });
""" + block("const TILT_TINT_MAX", "\n") + "const tiltTints = [];\n" + func("tintedTiltPicture")


def test_a_tilt_picture_is_tinted_once_per_look():
    run(CANVAS + r"""
const img = { src: "a", width: 4, height: 4 };
const first = tintedTiltPicture(img, 100, null, [1, 2, 3], false);
check(tintedTiltPicture(img, 100, null, [1, 2, 3], false) === first && loops === 1, "cached");
for (const args of [[img, 101, null, [1, 2, 3], false], [img, 100, 128, [1, 2, 3], false], [img, 100, null, [9, 2, 3], false],
                    [img, 100, null, [1, 2, 3], true], [{ ...img }, 100, null, [1, 2, 3], false]]) {
  check(tintedTiltPicture(...args) !== first, "a new one for " + JSON.stringify(args));
}
img.src = "b";
check(tintedTiltPicture(img, 100, null, [1, 2, 3], false) !== first, "another picture in the same element");
for (let sz = 200; sz < 250; sz++) tintedTiltPicture(img, sz, null, [1, 2, 3], false);
check(tiltTints.length === TILT_TINT_MAX, "bounded: " + tiltTints.length);
""")


def test_auto_tilt_draws_on_a_change_and_only_in_sight():
    run(r"""
let draws = 0, frame = null;
const requestAnimationFrame = (fn) => { frame = fn; return 1; };
const cancelAnimationFrame = () => {};
const drawTiltArtPreview = () => { draws++; };
const opticalState = { enabled: false };
const tiltPreviewState = { autoRaf: 0, autoTimer: null, autoLastTs: 0, autoPhase: 0 };
""" + func("stopTiltAuto") + func("startTiltTimer") + r"""
$("#tilt-preview-slider").max = "1"; $("#tilt-preview-slider").value = "0";
$("#tilt-modal").classList.add("hidden");
startTiltTimer();
let ts = 0;
const step = (n) => { for (let i = 0; i < n; i++) frame(ts += 16); };
step(100);
check(draws === 0 && tiltPreviewState.autoPhase === 0 && frame, "out of sight: nothing, but still running");
$("#tab-tilt").classList.add("active");
step(200);
check(draws > 0 && draws < 20, "only when the picture changes: " + draws);
opticalState.enabled = true; draws = 0; step(10);
check(draws === 10, "the light follows the angle");
$("#tab-tilt").classList.remove("active"); $("#tilt-modal").classList.remove("hidden"); draws = 0; step(3);
check(draws === 3, "the enlarged view counts as in sight");
""")


def test_spin_and_turntable_rest_out_of_sight():
    run(r"""
let draws = 0, syncs = 0, spin = null;
const setInterval = (fn) => { spin = fn; return 1; };
const requestAnimationFrame = () => 1;
const zoeState = { angle: 0, spinTimer: null };
const drawZoetropeCanvas = () => { draws++; };
""" + block('$("#btn-zoe-spin")?.addEventListener', "\n});") + r"""
$("#btn-zoe-spin").handlers.click({ currentTarget: $("#btn-zoe-spin") });
spin();
check(draws === 0 && zoeState.angle === 0, "hidden");
$("#tab-zoetrope").classList.add("active"); spin();
check(draws === 1 && zoeState.angle < 0, "back on the screen it goes on");

const opticalState = { turntable: true, enabled: true, ledAzDeg: 0, _raf: 0, _lastTs: 0 };
let modal = false;
const isPreviewModalOpen = () => modal;
const syncOpticalButtons = () => { syncs++; };
const redrawAllOpticalCanvases = () => {};
""" + func("_opticalSpinTick") + r"""
$("#tab-zoetrope").classList.remove("active");
_opticalSpinTick(16);
check(syncs === 0 && opticalState._raf === 1, "resting, still scheduled");
modal = true; _opticalSpinTick(32); modal = false;
$("#tab-art2d").classList.add("active"); _opticalSpinTick(48);
check(syncs === 2, "drawn: " + syncs);
""")


def test_2d_art_draws_small_while_moving_and_full_at_the_end():
    start = JS.index("let art2dFrame = 0")
    run(r"""
const timers = new Map(); let ids = 0, frames = [];
const setTimeout = (fn) => { timers.set(++ids, fn); return ids; };
const clearTimeout = (id) => timers.delete(id);
const requestAnimationFrame = (fn) => frames.push(fn);
const art2dPreviewState = { moving: false, zoom: 2 };
const drawn = [];
const drawArt2dPreview = () => drawn.push(art2dPreviewState.moving);
""" + JS[start : JS.index("// Drag moves the art", start)] + r"""
drawArt2dLive(); drawArt2dLive(); drawArt2dLive();
check(frames.length === 1 && timers.size === 1 && drawn.length === 0, "one frame, one timer");
frames.shift()();
check(drawn.join() === "true", "small while moving");
[...timers.values()][0](); timers.clear();
check(drawn.join() === "true,false", "full after the last change");
drawArt2dLive(); settleArt2dPreview(); settleArt2dPreview();
check(drawn.join() === "true,false,false" && timers.size === 0, "pointerup or change: full at once, once");
""")
    bind = func("bindArt2dLayout")
    for event in ("pointerup", "pointercancel", "lostpointercapture"):
        assert f'addEventListener("{event}", end)' in bind
    assert "settleArt2dPreview();" in bind[bind.index("const end =") :]
    assert "art2dPreviewState.moving || zoom < 1.5 ? 1" in func("paintArt2dPreview")


def test_small_cells_ask_for_the_small_copy():
    run(block("const thumbUrl", "\n") + block("const outThumb", "`;\n") + r"""
check(thumbUrl("/api/outputs/a/file/b.png") === "/api/outputs/a/file/b.png?w=256", "png");
check(thumbUrl("/api/library/a/thumb") === "/api/library/a/thumb" && thumbUrl("") === "", "others as they are");
check(outThumb({ previews: ["/api/outputs/a/file/b.png"] }, "x").includes("b.png?w=256"), "cell");
""")
    assert 'data-preview-src="${escapeHtml(u)}"' in JS and 'src="${escapeHtml(thumbUrl(u))}"' in JS


def test_coverage_cards_stay_put_on_hover():
    css = (server.APP_DIR / "static/style.css").read_text(encoding="utf-8")
    rule = css[css.index(".cov-card:hover {") :]
    assert "transform" not in rule[: rule.index("}")]
