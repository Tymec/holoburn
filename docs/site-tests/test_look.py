"""How it looks: nothing sticks out, overlaps or jumps, and the main views match the pictures in baselines/."""

import io
import os
from pathlib import Path

import pytest
from conftest import DESKTOP, PATHS, PHONE, TABLET
from helpers import frames, has_gl, scroll_to, wait_still
from PIL import Image, ImageChops, ImageFilter

BASELINES = Path(__file__).parent / "baselines"
WIDTHS = [320, 360, 390, 480, 600, 768, 820, 821, 1020, 1021, 1024, 1161, 1239, 1240, 1440, 1920, 2560]

WIDE = """() => { const w = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth <= w && document.body.scrollWidth <= w) return [];
  return [...document.querySelectorAll('body *')].filter(e => e.getBoundingClientRect().right > w + 1 && !e.closest('pre, .table')).slice(0, 5).map(e => `${e.tagName}.${e.className} ends at ${Math.round(e.getBoundingClientRect().right)}`).concat(`page is ${document.documentElement.scrollWidth}`); }"""

# Text that is cut off, leaves the window, or lies on other text.
TEXT = """() => {
  const W = document.documentElement.clientWidth, found = [], boxes = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = walk.nextNode());) {
    const el = n.parentElement, text = n.textContent.trim();
    if (!text || !el.checkVisibility({ visibilityProperty: true }) || el.closest('script, .skip, option')) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    let clip = null, box = el;
    for (; box && box !== document.body; box = box.parentElement) { const o = getComputedStyle(box).overflowX; if (o !== 'visible') { clip = box; break; } }
    for (const r of range.getClientRects()) {
      if (r.width < 2) continue;
      const scrolls = clip && /auto|scroll/.test(getComputedStyle(clip).overflowX);
      if (!scrolls && (r.right > W + 1 || r.left < -1)) found.push(`leaves the window: ${text.slice(0, 40)}`);
      if (clip && !scrolls) { const c = clip.getBoundingClientRect(); if (r.right > c.right + 1 || r.bottom > c.bottom + 3 || r.top < c.top - 3) found.push(`cut off: ${text.slice(0, 40)}`); }
      if (!scrolls) boxes.push([r, n, text]);
    }
  }
  const fixed = (n) => n.parentElement.closest('.top');
  boxes.sort((a, b) => a[0].top - b[0].top);
  boxes.forEach(([a, n, s], i) => { for (let j = i + 1; j < boxes.length && boxes[j][0].top < a.bottom; j++) {
    const [b, m, t] = boxes[j]; if (n === m || fixed(n) !== fixed(m)) continue;
    const x = Math.min(a.right, b.right) - Math.max(a.left, b.left), y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (x > 2 && y > Math.min(a.height, b.height) * .35) found.push(`overlap: ${s.slice(0, 30)} / ${t.slice(0, 30)}`);
  } });
  return [...new Set(found)].slice(0, 8);
}"""


def whole_landing(page):
    page.evaluate("document.querySelector('#make')?.scrollIntoView()")
    if page.url.rstrip("/").count("/") == 2 and has_gl(page) and page.locator(".motion").get_attribute("aria-pressed") == "true":
        page.locator(".live-bench .kinds .on").wait_for()
        page.wait_for_timeout(450)
    scroll_to(page, 0)


@pytest.mark.parametrize("group", range(4))
def test_no_overflow_or_overlap(visit, group):
    """Every page from 320 to 2560 px."""
    problems = []
    for path in [*PATHS, "/404.html"][group::4]:
        page = visit(path, reduced_motion="reduce")
        whole_landing(page)
        for look in ("static", "animated") if path == "/" else ("static",):
            if look == "animated":
                page.locator(".motion").click()
                whole_landing(page)
            for width in WIDTHS:
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_timeout(40)
                problems += [f"{path} at {width}, {look}: {p}" for p in page.evaluate(WIDE) + page.evaluate(TEXT)]
        page.context.close()
    assert not problems, "\n".join(problems)


@pytest.mark.every_browser
def test_no_overflow_main_pages(visit, browser_name):
    problems = []
    for path in ("/", "/guide/", "/supported-drives/", "/rest-api/"):
        page = visit(path)
        for width in (320, 390, 820, 1024, 1440, 2560):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(60)
            problems += [f"{path} at {width}: {p}" for p in page.evaluate(WIDE) + page.evaluate(TEXT)]
    assert not problems, "\n".join(problems)


def test_disc_is_whole(visit):
    """The disc used to run off the side of the window. Now all of it has to fit, next to or below the words."""
    for size in [(320, 640), PHONE, TABLET, (1024, 768), DESKTOP, (1920, 1080), (2560, 1440)]:
        page = visit("/", size)
        slot, text = page.locator(".disc-slot").bounding_box(), page.locator(".hero-text").bounding_box()
        assert slot["x"] >= 0 and slot["x"] + slot["width"] <= size[0], size
        assert slot["width"] >= 270 and slot["height"] <= size[1], size
        if size[0] > 820:
            assert slot["x"] >= text["x"] + text["width"] - 1 and slot["y"] + slot["height"] <= size[1], size
        else:
            assert slot["y"] >= text["y"] + text["height"], size


@pytest.mark.parametrize("path", ["/", "/guide/", "/tilt/", "/supported-drives/"])
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_nothing_jumps_while_loading(visit, report, path, size):
    page = visit("/404.html", size, expect_404=True)
    page.add_init_script("""window.jumps = []; new PerformanceObserver((l) => { for (const e of l.getEntries()) if (!e.hadRecentInput) jumps.push(e.value); }).observe({ type: "layout-shift", buffered: true });""")
    page.goto(path)
    page.wait_for_timeout(1200)
    total = page.evaluate("jumps.reduce((a, b) => a + b, 0)")
    report(f"layout shift on {path} at {size[0]} px: {total:.3f}")
    assert total < 0.1


# ── Pictures ──

# The words on guide pages change all the time, so the pictures show a fixed text in the real layout.
WORDS = """<p>A short text, only for this picture. It has a <a href="#a">link</a>, <strong>strong words</strong> and <code>code</code>, and it is long enough for two or three lines.</p>
<h2 id="a">A list</h2><ol><li>First do this.</li><li>Then do that.</li></ol>
<div class="note note-tip"><p class="note-title">Tip</p><p>A note looks like this.</p></div>
<h2 id="b">A table</h2><div class="table"><table><thead><tr><th>Drive</th><th>Works</th></tr></thead><tbody><tr><td>One</td><td>Yes</td></tr><tr><td>Two</td><td>No</td></tr></tbody></table></div>
<pre><code>docker compose up -d</code></pre>"""
FOUND = [{"t": "A page", "h": f"Heading {i}", "u": "/guide/", "x": "Some words about a disc and a burner, to fill the line."} for i in range(4)]


def hold(page, slider, value):
    """Sets a slider without giving it the focus, which stops the animation that drives it."""
    page.locator(slider).evaluate("(e, v) => { e.value = v; e.dispatchEvent(new Event('input')); }", value)


def match(page, name):
    """Compares the window with baselines/<name>.webp at half size, after a light blur."""
    shot = Image.open(io.BytesIO(page.screenshot(animations="disabled", caret="hide"))).convert("RGB")
    shot = shot.resize((shot.width // 2, shot.height // 2), Image.Resampling.LANCZOS)
    file = BASELINES / f"{name}.webp"
    if os.environ.get("SITE_UPDATE"):
        shot.save(file, quality=80, method=6)
        return
    assert file.exists(), f"no {file.name}: run SITE_UPDATE=1 scripts/test_site.sh -k picture"
    want = Image.open(file).convert("RGB")
    assert want.size == shot.size
    soft = ImageFilter.GaussianBlur(1.5)
    diff = ImageChops.difference(want.filter(soft), shot.filter(soft)).convert("L").point(lambda v: 255 if v > 24 else 0)
    share = diff.histogram()[255] / (diff.width * diff.height)
    if share > 0.004:
        out = Path(os.environ.get("SITE_DIFF") or BASELINES.parents[2] / "dist" / "site-diff")
        out.mkdir(parents=True, exist_ok=True)
        shot.save(out / f"{name}-now.png")
        want.save(out / f"{name}-want.png")
        diff.save(out / f"{name}-diff.png")
    assert share <= 0.004, f"{name}: {share:.1%} of the picture changed, see dist/site-diff"


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("label, size", [("phone", PHONE), ("tablet", TABLET), ("desktop", DESKTOP)])
def test_picture_landing(visit, label, size, theme):
    page = visit("/", size, theme, reduced_motion="reduce", motion="full")  # reduced motion stops the transitions
    page.evaluate("document.fonts.ready")
    page.locator("#hero.live").wait_for()
    hold(page, "#hero-lamp", -24)  # the light moves by itself until somebody holds it
    page.wait_for_timeout(1100)
    wait_still(page, "#hero-disc")
    match(page, f"top-{label}-{theme}")
    page.evaluate("document.querySelector('#make').scrollIntoView()")
    page.locator(".live-bench .kinds .on").wait_for()
    disc = page.locator("#make-disc").bounding_box()  # it shows itself off until it is pointed at, which sets the light
    page.mouse.move(disc["x"] + disc["width"] * 0.35, disc["y"] + disc["height"] * 0.15)
    page.mouse.move(1, 1)
    page.wait_for_timeout(900)
    wait_still(page, "#make-disc")
    match(page, f"make-{label}-{theme}")
    page.evaluate("() => { const a = document.querySelectorAll('.how-steps article')[3]; scrollTo(0, a.getBoundingClientRect().top + scrollY - innerHeight * .3 + a.offsetHeight * .25); }")
    page.wait_for_timeout(700)
    wait_still(page, "#how-canvas")
    match(page, f"how-{label}-{theme}")
    scroll_to(page, 10**6)
    page.wait_for_timeout(300)
    match(page, f"bottom-{label}-{theme}")


@pytest.mark.parametrize("label, size", [("phone", PHONE), ("desktop", DESKTOP)])
def test_picture_landing_without_animation(visit, label, size):
    page = visit("/", size, "dark", reduced_motion="reduce")
    page.evaluate("document.fonts.ready")
    for name, selector in (("top", "#hero"), ("make", "#make"), ("how", "#how")):
        page.evaluate("s => document.querySelector(s).scrollIntoView()", selector)
        page.evaluate("s => Promise.all([...document.querySelectorAll(`${s} img`)].map(i => { i.loading = 'eager'; return i.decode(); }))", selector)
        frames(page)
        match(page, f"still-{name}-{label}")


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("label, size", [("phone", PHONE), ("tablet", TABLET), ("desktop", DESKTOP)])
def test_picture_guide_menu_search(visit, label, size, theme):
    page = visit("/tilt/", size, theme, reduced_motion="reduce")
    page.route("**/search.json", lambda r: r.fulfill(json=FOUND))
    page.evaluate("document.fonts.ready")
    page.evaluate("words => { document.querySelector('.body').innerHTML = words; document.querySelector('.toc ul').innerHTML = '<li><a href=\"#a\">A list</a></li><li><a href=\"#b\">A table</a></li>'; }", WORDS)
    page.wait_for_timeout(200)
    match(page, f"guide-{label}-{theme}")
    if page.locator(".menu-button").is_visible():
        page.locator(".menu-button").click()
        page.mouse.move(1, 1)
        page.wait_for_timeout(100)
        match(page, f"menu-{label}-{theme}")
        page.keyboard.press("Escape")
    page.locator(".find").click()
    page.locator("dialog.search input").fill("disc")
    page.locator("dialog.search li").first.wait_for()
    page.mouse.move(1, 1)
    page.wait_for_timeout(100)
    match(page, f"search-{label}-{theme}")
