"""Everything you can operate, and everything that moves."""

import re

import pytest
from conftest import DESKTOP, PHONE
from helpers import difference, frames, has_gl, picture, scroll_to, top, wait_still

HERO, MAKE = "#hero-disc", "#make-disc"
STILL = 0.05  # less is rounding in the browser; the moving disc changes by 0.2 and more


def hero(visit, size=DESKTOP, theme="dark", **options):
    page = visit("/", size, theme, **options)
    if not has_gl(page):
        pytest.skip("this browser build has no WebGL; test_without_webgl covers what it shows")
    page.locator("#hero.live").wait_for()
    page.locator(".disc-slot").scroll_into_view_if_needed()
    page.wait_for_timeout(1100)  # the disc fades in over its still picture
    return page


def stop_light(page):
    """Press Pause, unless the light has stopped by itself on a slow machine."""
    if (button := page.locator("#hero-pause")).inner_text() == "Pause":
        button.click()


def make(visit, size=DESKTOP, **options):
    page = hero(visit, size, **options)
    page.evaluate("document.querySelector('#make').scrollIntoView()")
    page.locator(".live-bench .kinds .on").wait_for()
    return page


# ── The disc at the top ──

@pytest.mark.every_browser
def test_disc_moves_pauses_and_resumes(visit):
    page = hero(visit, (480, 800))
    assert page.locator("#hero-lamp").input_value() != "-24", "the light does not start by itself"
    # It stops by itself on a machine that cannot keep up, such as a busy test server. After Play it keeps going.
    pause = page.locator("#hero-pause")
    if pause.inner_text() == "Pause":
        pause.click()
    pause.click()
    page.mouse.move(5, 5)  # off the hero, which would hold the light still
    page.wait_for_timeout(5500)
    a = picture(page, HERO)
    page.wait_for_timeout(700)
    assert difference(a, picture(page, HERO)) > 0.2, "the disc does not move"

    pause.click()
    assert pause.inner_text() == "Play"
    stopped = wait_still(page, HERO)
    page.wait_for_timeout(1500)
    assert difference(stopped, picture(page, HERO)) < STILL, "it still moves after Pause"

    pause.click()
    assert pause.inner_text() == "Pause"
    page.mouse.move(5, 5)
    page.wait_for_timeout(6500)
    a = picture(page, HERO)
    page.wait_for_timeout(700)
    assert difference(a, picture(page, HERO)) > 0.2, "it does not move again after Play"


@pytest.mark.every_browser
def test_light_slider(visit):
    page = hero(visit)
    slider = page.locator("#hero-lamp")
    slider.focus()
    page.keyboard.press("ArrowRight")
    assert page.locator("#hero-pause").inner_text() == "Play", "using the slider should stop the automatic light"
    seen = []
    for x in (0.1, 0.5, 0.9):
        box = slider.bounding_box()
        page.mouse.click(box["x"] + box["width"] * x, box["y"] + box["height"] / 2)
        seen.append((int(slider.input_value()), wait_still(page, HERO)))
    values, pictures = zip(*seen)
    assert values[0] < -100 < values[1] < 40 < values[2]
    assert all(difference(a, b) > 1 for a, b in zip(pictures, pictures[1:]))


@pytest.mark.every_browser
def test_pointer_moves_the_light(visit):
    page = hero(visit)
    stop_light(page)
    box = page.locator(".disc-slot").bounding_box()
    at = lambda x, y: page.mouse.move(box["x"] + box["width"] * x, box["y"] + box["height"] * y)  # noqa: E731
    at(0.3, 0.2)
    left = wait_still(page, HERO)
    at(0.8, 0.3)
    assert difference(left, wait_still(page, HERO)) > 1


def test_light_goes_back_when_the_pointer_leaves_the_disc(visit):
    page = hero(visit)
    stop_light(page)
    page.locator("#hero-lamp").evaluate("e => { e.value = 60; e.dispatchEvent(new Event('input')); }")
    chosen = wait_still(page, HERO)
    box = page.locator(".disc-slot").bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.25)
    assert difference(chosen, wait_still(page, HERO)) > 1
    page.mouse.move(40, box["y"] + box["height"] * 0.25)  # beside the disc
    page.wait_for_timeout(3000)
    assert difference(chosen, wait_still(page, HERO)) < 0.5, "the light does not go back to the slider"
    page.mouse.move(60, box["y"] + box["height"] * 0.6)
    assert difference(chosen, wait_still(page, HERO)) < 0.5, "the pointer beside the disc moves the light"


def test_touch_moves_the_light(visit):
    page = hero(visit, PHONE, has_touch=True, is_mobile=True)
    stop_light(page)
    page.evaluate("scrollBy(0, document.querySelector('.disc-slot').getBoundingClientRect().top - 90)")
    before = wait_still(page, HERO)
    box, touch = page.locator(".disc-slot").bounding_box(), page.context.new_cdp_session(page)
    at = lambda x: [{"x": box["x"] + box["width"] * x, "y": box["y"] + 60}]  # noqa: E731
    touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": at(0.2)})
    for x in (0.4, 0.6, 0.8, 0.9):
        touch.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": at(x)})
    held = wait_still(page, HERO)                             # the finger is still down: the light stays with it
    touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    assert difference(before, held) > 1


# ── The five kinds ──

@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_kinds_of_disc(visit, size):
    page = make(visit, size)
    items, last = page.locator(".kinds li").all(), None
    assert len(items) == 5
    for li in items:
        page.evaluate("document.querySelector('#make').scrollIntoView()")  # the test itself may have scrolled
        button = li.locator("button")
        button.click()
        page.wait_for_function("[...document.querySelectorAll('.kinds li')].every(li => (getComputedStyle(li.querySelector('.body')).visibility === 'visible') === li.matches('.on'))")
        assert [x.locator("button").get_attribute("aria-expanded") for x in items].count("true") == 1
        assert button.get_attribute("aria-expanded") == "true"
        li.locator(".body p").first.wait_for()
        assert li.locator(".more a").is_visible()
        assert [x.locator(".body p").first.is_visible() for x in items].count(True) == 1
        assert page.locator(MAKE).bounding_box()["y"] + 150 > top(page), "the disc is out of view"
        spin = page.locator("#make-spin")
        if li.get_attribute("data-mode") == "zoetrope":
            assert spin.inner_text() == "Stop" and page.locator("#make-strobe").is_visible()
            spin.click()
        else:
            assert not spin.is_visible()
        now = wait_still(page, MAKE)
        assert last is None or difference(last, now) > 1, f"{button.inner_text()} looks like the one before"
        last = now


def test_zoetrope_buttons_and_turn_slider(visit):
    page = make(visit)
    page.locator('[data-mode="zoetrope"] button').click()
    spin, strobe = page.locator("#make-spin"), page.locator("#make-strobe")
    strobe.wait_for()
    page.wait_for_timeout(1500)
    for text in ("Turn strobe on", "Turn strobe off"):
        strobe.click()
        assert strobe.inner_text() == text
        a = picture(page, MAKE)
        page.wait_for_timeout(230)
        assert difference(a, picture(page, MAKE)) > 0.1, "the zoetrope does not play"
    spin.click()
    assert spin.inner_text() == "Spin" and not strobe.is_visible()
    wait_still(page, MAKE)

    page.locator('[data-mode="tilt"] button').click()
    page.locator("#make-label", has_text="Tilt").wait_for()
    slider, seen = page.locator("#make-turn"), []
    for key in ("Home", "End"):
        slider.press(key)
        seen.append(wait_still(page, MAKE))
    assert difference(*seen) > 1
    box = page.locator(MAKE).bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.3)
    assert difference(seen[1], wait_still(page, MAKE)) > 1, "pointing at the disc should turn it"


# ── How it works ──

STEPS = ["Start with the groove", "Fine lines split light", "Data can do the same", "One spacing for each eye", "Two pictures, one object"]


def step_places(page):
    """Where each step is being read: its words are pinned and its drawing has played for a while."""
    return page.evaluate("[...document.querySelectorAll('.how-steps article')].map(a => a.getBoundingClientRect().top + scrollY - innerHeight * .3 + a.offsetHeight * .25)")


def reading(page):
    """The headings you can see in full, below the header and in front of the drawing."""
    return page.evaluate("""() => [...document.querySelectorAll('.how-steps h3')].filter(h => { const r = h.getBoundingClientRect();
      return r.top > 64 && r.bottom < innerHeight && [.1, .5].every(x => h.contains(document.elementFromPoint(r.x + r.width * x, r.y + r.height / 2))); }).map(h => h.textContent)""")


def drawn(page):
    """The share of the drawing that is not background."""
    return page.evaluate("""() => { const c = document.querySelector('#how-canvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
      let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 40) n++; return n / (d.length / 4); }""")


@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_how_it_works_down_and_up(visit, size):
    page = visit("/", size)
    places = step_places(page)
    down = {}
    for order, label in ((range(5), "down"), (reversed(range(5)), "up")):
        for i in order:
            scroll_to(page, places[i])
            now = wait_still(page, "#how-canvas") if i < 4 else page.wait_for_timeout(2500)  # the last one keeps turning
            assert STEPS[i] in reading(page), f"step {i + 1}, scrolling {label}: you see {reading(page)}"
            assert drawn(page) > 0.004, f"step {i + 1}, scrolling {label}: the drawing is empty"
            if i < 4:
                assert difference(down.setdefault(i, now), now) < 2, f"step {i + 1} looks different on the way up"
    assert all(difference(down[i], down[i + 1]) > 0.5 for i in range(3))


@pytest.mark.every_browser
def test_nothing_sticks_after_fast_scrolling_resizing_and_theme(visit):
    page = visit("/")
    end = page.evaluate("document.documentElement.scrollHeight")
    for y in (end, 0, end * 0.5, end * 0.1, end * 0.9, 0):
        page.evaluate("y => scrollTo(0, y)", y)
        page.wait_for_timeout(30)
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".lights").click()
    page.set_viewport_size({"width": 1200, "height": 800})
    frames(page)
    for i, y in enumerate(step_places(page)):
        scroll_to(page, y)
        page.wait_for_timeout(1000)
        assert STEPS[i] in reading(page) and drawn(page) > 0.004, f"step {i + 1}"
        box = page.evaluate("(() => { const c = document.querySelector('#how-canvas'); return c.width / c.clientWidth / Math.min(2, devicePixelRatio); })()")
        assert abs(box - 1) < 0.01, "the drawing kept its old size"
    scroll_to(page, 0)
    page.wait_for_timeout(1200)
    if has_gl(page):
        a = picture(page, HERO)
        page.wait_for_timeout(700)
        assert difference(a, picture(page, HERO)) > 0.2, "the disc stopped"


# ── Animation on or off ──

def motion(page):
    """What the page shows now, and what the button says."""
    on = page.locator(".motion").get_attribute("aria-pressed")
    now = page.evaluate("document.documentElement.dataset.motion")
    assert on == ("true" if now == "full" else "false")
    return now


def assert_still(page):
    """Still pictures stand in for both discs and the drawing, and nothing moves."""
    assert motion(page) == "static"
    scroll_to(page, 0)
    assert page.locator(".poster").is_visible()
    for hidden in (HERO, "#hero-pause", "#hero-lamp", ".make-stage", ".how-stage"):
        assert not page.locator(hidden).is_visible(), hidden
    assert not page.locator(".live-bench").count() and not page.locator(".kinds button").count()
    for img in page.locator(".how-steps img, .kinds img").all():
        img.scroll_into_view_if_needed()
        assert img.is_visible()
    assert all(p.is_visible() for p in page.locator(".kinds li p").all())
    page.evaluate("document.querySelector('.app').scrollIntoView()")
    before = wait_still(page, "main")
    page.wait_for_timeout(700)
    assert difference(before, picture(page, "main")) < STILL


@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_reduced_motion_shows_still_pictures(visit, size):
    assert_still(visit("/", size, reduced_motion="reduce"))


@pytest.mark.every_browser
def test_motion_button(visit):
    page = visit("/", reduced_motion="reduce")
    button = page.locator(".motion")
    assert motion(page) == "static"
    button.click()
    assert motion(page) == "full"
    if has_gl(page):
        page.locator("#hero.live").wait_for()
        assert page.locator("#hero-pause").inner_text() == "Pause", "asking for animation should start the light"
        page.locator(".live-bench .kinds .on").wait_for()
    scroll_to(page, step_places(page)[0])
    wait_still(page, "#how-canvas")
    assert drawn(page) > 0.004

    page.reload()
    assert motion(page) == "full", "the choice is lost after a reload"
    page.goto("/tilt/")
    assert motion(page) == "full", "the choice is lost on another page"
    button.click()
    assert motion(page) == "static"
    page.goto("/")
    assert_still(page)
    page.emulate_media(reduced_motion="no-preference")  # the pick stays, whatever the system says
    frames(page)
    assert motion(page) == "static"


@pytest.mark.every_browser
def test_motion_follows_the_system_until_picked(visit):
    page = visit("/")
    assert motion(page) == "full"
    page.emulate_media(reduced_motion="reduce")
    page.wait_for_function("document.documentElement.dataset.motion === 'static'")
    assert_still(page)
    page.emulate_media(reduced_motion="no-preference")
    page.wait_for_function("document.documentElement.dataset.motion === 'full'")
    assert motion(page) == "full"


@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_motion_switch_keeps_your_place(visit, size):
    page = visit("/", size)
    button = page.locator(".motion")
    for selector in ("#make-title", ".how-steps article:nth-of-type(3)", ".app", ".kit"):
        page.evaluate("s => scrollBy({ top: document.querySelector(s).getBoundingClientRect().top - document.querySelector('.top').getBoundingClientRect().bottom, behavior: 'instant' })", selector)
        frames(page)
        for now in ("static", "full"):
            was = page.locator(selector).bounding_box()["y"]
            box = button.bounding_box()  # click() would scroll the page to the button first
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            frames(page)
            assert motion(page) == now
            assert abs(page.locator(selector).bounding_box()["y"] - was) < 3, f"{selector} moved when turned {now}"


@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_without_webgl(visit, size):
    page = visit("/", size, gl=False)
    assert page.locator(".poster").is_visible() and page.locator(".poster").evaluate("i => i.decode().then(() => i.naturalWidth > 0 && getComputedStyle(i).opacity === '1')")
    assert not page.locator("#hero-pause").is_visible() and not page.locator("#hero-lamp").is_visible()
    page.evaluate("document.querySelector('#make').scrollIntoView()")
    assert not page.locator(".make-stage").is_visible()
    for li in page.locator(".kinds li").all():
        li.locator("img").scroll_into_view_if_needed()
        assert li.locator("img").is_visible() and li.locator("p").first.is_visible()


@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_without_javascript(visit, size):
    page = visit("/", size, java_script_enabled=False)
    for name in ("Get started", "Troubleshooting"):
        assert page.locator(".main-nav a", has_text=name).is_visible()
    assert not any(page.locator(x).is_visible() for x in (".find", ".lights", ".motion"))
    assert page.locator(".poster").is_visible()
    assert all(img.is_visible() for img in page.locator(".how-steps img, .kinds img").all())
    page.locator(".main-nav a", has_text="Guide").click()
    page.wait_for_url("**/guide/")
    nav = page.locator(".side" if size == DESKTOP else ".menu-guide")
    group = nav.locator("details", has_text="Automate it")
    if not group.locator("a").first.is_visible():
        group.locator("summary").click()
    group.locator("a", has_text="REST API").click()
    page.wait_for_url("**/rest-api/")


def test_scrolling_frame_times(visit, report):
    """Only measured: without a graphics card the numbers say more about the machine than about the site."""
    for name, size in (("phone", PHONE), ("desktop", DESKTOP)):
        page = visit("/", size, "dark")
        page.wait_for_timeout(1000)
        page.evaluate("""() => { window.ms = []; let last = performance.now();
          const f = (now) => { ms.push([scrollY, now - last]); last = now; requestAnimationFrame(f); }; requestAnimationFrame(f); }""")
        page.mouse.move(size[0] / 2, 300)
        end = page.evaluate("document.documentElement.scrollHeight - innerHeight")
        for _ in range(400):
            page.mouse.wheel(0, 120)
            page.wait_for_timeout(16)
            if page.evaluate("scrollY") >= end - 2:
                break
        ms = sorted(d for _, d in page.evaluate("ms.slice(2)"))
        report(f"scrolling the front page, {name}: {len(ms)} frames, median {ms[len(ms) // 2]:.0f} ms, "
               f"95% under {ms[int(len(ms) * .95)]:.0f} ms, longest {ms[-1]:.0f} ms")
        assert page.evaluate("scrollY") >= end - 2


# ── Theme, search, copy ──

@pytest.mark.every_browser
def test_theme_button(visit):
    page = visit("/", theme="light")
    theme = lambda: page.evaluate("[document.documentElement.dataset.theme, getComputedStyle(document.body).backgroundColor]")  # noqa: E731
    button = page.locator(".lights")
    light = theme()
    assert light[0] == "light" and button.get_attribute("aria-pressed") == "true"
    button.click()
    dark = theme()
    assert dark[0] == "dark" and dark[1] != light[1] and button.get_attribute("aria-pressed") == "false"
    page.reload()
    assert theme() == dark, "the choice is lost after a reload"
    page.goto("/tilt/")
    assert theme() == dark, "the choice is lost on another page"
    page.locator(".lights").click()
    assert theme() == light
    other = visit("/", theme="dark")  # somebody who never chose follows the system
    assert other.evaluate("document.documentElement.dataset.theme") == "dark"
    other.emulate_media(color_scheme="light")
    other.wait_for_function("document.documentElement.dataset.theme === 'light'")


@pytest.mark.every_browser
@pytest.mark.parametrize("path, size", [("/", DESKTOP), ("/", PHONE), ("/tilt/", DESKTOP), ("/tilt/", PHONE)])
def test_search(visit, path, size):
    page = visit(path, size)
    dialog, box = page.locator("dialog.search"), page.locator("dialog.search input")
    page.get_by_role("button", name="Search the guide").click()
    assert dialog.is_visible() and box.evaluate("i => i === document.activeElement")
    box.fill("calibration")
    results = dialog.locator("li a")
    results.first.wait_for()
    assert results.count() > 2 and not dialog.locator(".status").is_visible()
    box.fill("xyzzy")
    assert results.count() == 0 and "Nothing found" in dialog.locator(".status").inner_text()
    box.fill("")
    assert "Type to search" in dialog.locator(".status").inner_text()
    page.keyboard.press("Escape")
    assert not dialog.is_visible()
    assert page.locator(".find").evaluate("b => b === document.activeElement"), "the focus is lost after closing"

    page.keyboard.press("/")
    assert dialog.is_visible() and box.input_value() == ""
    page.keyboard.type("mixtape")
    page.keyboard.press("ArrowDown")
    assert results.nth(0).evaluate("a => a === document.activeElement")
    page.keyboard.press("ArrowDown")
    assert results.nth(1).evaluate("a => a === document.activeElement")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    assert box.evaluate("i => i === document.activeElement")
    page.keyboard.press("Enter")
    page.wait_for_url(re.compile("/mixtape/"))

    page.keyboard.press("Control+k")
    assert dialog.is_visible()
    page.get_by_role("button", name="Close").click()
    assert not dialog.is_visible()
    page.keyboard.press("/")
    page.mouse.click(size[0] / 2, size[1] - 5)  # beside the box
    assert not dialog.is_visible()


def test_search_from_the_open_menu(visit):
    page = visit("/", PHONE)
    page.locator(".menu-button").click()
    page.locator(".find").click()
    assert page.locator("dialog.search").is_visible() and not page.locator("#menu").is_visible()


def test_copy_button(visit, browser):
    page = visit("/getting-started/", permissions=["clipboard-read", "clipboard-write"])
    copy = page.locator(".code", has_text="lsscsi").locator(".copy").first
    copy.click()
    page.locator(".copy", has_text="Copied").wait_for()
    text = page.evaluate("navigator.clipboard.readText()")
    assert text == "lsscsi -g"  # not what the command prints
    page.locator(".copy", has_text="Copied").wait_for(state="detached", timeout=4000)


def test_the_install_line_fits_the_system(visit):
    page = visit("/", permissions=["clipboard-read", "clipboard-write"])
    shown = page.locator(".install .code:visible")
    assert page.locator("#os-linux").is_checked() and "install.sh" in shown.inner_text()
    page.locator(".install label", has_text="Windows").click()
    assert shown.count() == 1 and "install.ps1" in shown.inner_text()
    shown.locator(".copy").click()
    assert page.evaluate("navigator.clipboard.readText()") == "irm https://holoburn.com/install.ps1 | iex"
    page.locator("#os-win").press("ArrowLeft")  # the arrow keys move between the systems, here to macOS
    assert page.locator("#os-mac").is_checked() and "install.sh" in shown.inner_text()


def test_pointing_at_a_link_fetches_the_pictures_of_its_page(visit):
    page = visit("/guide/", DESKTOP)
    with page.expect_request(re.compile(r"/assets/wiki-vertical\.webp")):
        page.locator('.side a[href="/vertical-parallax/"]').hover()
    assert page.url.endswith("/guide/")
