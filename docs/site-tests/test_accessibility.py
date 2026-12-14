"""axe-core, the keyboard, touch targets and zoom. axe-core comes from a Python package; the site never loads it."""

import pytest
from axe_playwright_python.sync_playwright import Axe
from conftest import DESKTOP, PATHS, PHONE
from helpers import has_gl, scroll_to, top


def serious(page, where):
    found = Axe().run(page, options={"resultTypes": ["violations"]}).response["violations"]
    return [f"{where}: {v['id']} ({v['impact']}): {n['target']} {n.get('failureSummary', '').splitlines()[-1].strip()}"
            for v in found if v["impact"] in ("serious", "critical") for n in v["nodes"][:4]]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("group", range(3))
def test_axe_every_page(visit, theme, group):
    problems = []
    for path in [*PATHS, "/404.html"][group::3]:
        page = visit(path, theme=theme, reduced_motion="reduce")
        if path == "/":
            problems += serious(page, "/ without animation")
            page.locator(".motion").click()
            page.evaluate("document.querySelector('#make').scrollIntoView()")
            page.locator(".live-bench .kinds .on").wait_for()
            page.wait_for_timeout(500)
        problems += serious(page, path)
        page.context.close()
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_axe_phone_menu_and_search(visit, theme):
    problems = []
    for path in ("/", "/tilt/"):
        page = visit(path, PHONE, theme, reduced_motion="reduce")
        problems += serious(page, f"{path} on a phone")
        page.locator(".menu-button").click()
        problems += serious(page, f"{path} with the menu open")
        page.locator(".find").click()
        page.locator("dialog.search input").fill("disc")
        page.locator("dialog.search li").first.wait_for()
        problems += serious(page, f"{path} with the search open")
    assert not problems, "\n".join(problems)


# Where the focus is, whether you can see it, and whether anything lies on top of it.
FOCUS = """() => { const e = document.activeElement; if (!e || e === document.body) return null;
  const r = e.getClientRects()[0] || e.getBoundingClientRect(), s = getComputedStyle(e), w = getComputedStyle(e.closest('.search-box') || e);
  const t = document.elementFromPoint(Math.min(innerWidth - 1, Math.max(0, r.x + r.width / 2)), Math.min(innerHeight - 1, Math.max(0, r.y + r.height / 2)));
  window.order ??= [...document.querySelectorAll('*')];
  return { name: (e.getAttribute('aria-label') || e.textContent || e.id).trim().replace(/\\s+/g, ' ').slice(0, 40), at: order.indexOf(e),
    ring: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2 || w.boxShadow !== 'none', seen: r.bottom > 0 && r.top < innerHeight && r.width > 0,
    clear: e === t || e.contains(t) || !!t?.contains(e) }; }"""


@pytest.mark.every_browser
@pytest.mark.parametrize("path, size", [("/", DESKTOP), ("/", PHONE), ("/supported-drives/", DESKTOP), ("/supported-drives/", PHONE),
                                        ("/tested-discs/", DESKTOP), ("/tested-discs/", PHONE)])
def test_tab_through_the_page(visit, browser_name, path, size):
    page = visit(path, size, reduced_motion="reduce", motion="full")
    if path == "/" and has_gl(page):
        page.evaluate("document.querySelector('#make').scrollIntoView()")
        page.locator(".live-bench .kinds .on").wait_for()
        scroll_to(page, 0)
    stops, problems = [], []
    for _ in range(150):
        page.keyboard.press("Tab")
        now = page.evaluate(FOCUS)
        if now is None or (stops and now["at"] <= stops[0]["at"]):
            break
        page.wait_for_timeout(20)
        now = page.evaluate(FOCUS)
        if stops and now["at"] <= stops[-1]["at"]:
            problems.append(f"the focus goes back from {stops[-1]['name']} to {now['name']}")
            break
        problems += [f"{now['name']}: {why}" for why, ok in (("no visible focus", now["ring"]), ("out of view", now["seen"]), ("covered", now["clear"])) if not ok]
        stops.append(now)
    assert not problems, "\n".join(problems)
    assert stops[0]["name"] == "Skip to content" and len(stops) > 15, [s["name"] for s in stops]


@pytest.mark.every_browser
def test_keyboard_only(visit):
    """From the front page to a guide page and back, without a mouse."""
    page = visit("/", PHONE)

    def tab_to(name, limit=60):
        for _ in range(limit):
            page.keyboard.press("Tab")
            if page.evaluate("name => (document.activeElement.getAttribute('aria-label') || document.activeElement.textContent).trim() === name", name):
                return
        raise AssertionError(f"Tab never reaches {name}")

    tab_to("Menu")
    page.keyboard.press("Enter")
    tab_to("What you can make")
    page.keyboard.press("Enter")
    page.wait_for_url("**/making-a-disc/")
    page.keyboard.press("Tab")  # the skip link
    page.keyboard.press("Enter")
    page.wait_for_timeout(100)
    assert page.evaluate("document.activeElement.id") == "content"
    page.locator(".menu-button").focus()
    page.keyboard.press("Space")
    tab_to("Automate it")
    page.keyboard.press("Enter")
    tab_to("REST API")
    page.keyboard.press("Enter")
    page.wait_for_url("**/rest-api/")


def test_keyboard_kinds_and_sliders(visit):
    page = visit("/", reduced_motion="reduce", motion="full")
    page.evaluate("document.querySelector('#make').scrollIntoView()")
    button = page.locator('[data-mode="mixtape"] button')
    button.focus()
    page.keyboard.press("Enter")
    assert button.get_attribute("aria-expanded") == "true"
    for slider in ("#hero-lamp", "#make-turn"):
        before = page.locator(slider).input_value()
        page.locator(slider).press("ArrowRight")
        assert page.locator(slider).input_value() != before


def test_touch_targets(visit):
    """44 px for everything but links inside a sentence, which have no minimum."""
    problems = []
    for path in ("/", "/tilt/", "/guide/", "/supported-drives/"):
        page = visit(path, PHONE, has_touch=True, is_mobile=True, reduced_motion="reduce", motion="full")
        if path == "/":
            page.evaluate("document.querySelector('#make').scrollIntoView()")
            page.locator(".live-bench .kinds .on").wait_for()
        problems += page.evaluate("""path => [...document.querySelectorAll('button, summary, input, .button, .next a, .toc a, .foot nav a, .more a, .after a, .where a, .main-nav a')]
          .filter(e => e.checkVisibility({ visibilityProperty: true })).map(e => [e, e.getBoundingClientRect()]).filter(([, r]) => r.height < (43.5) && r.height)
          .map(([e, r]) => `${path}: ${(e.getAttribute('aria-label') || e.textContent).trim().slice(0, 30)}: ${Math.round(r.width)}x${Math.round(r.height)}`)""", path)
    assert not problems, "\n".join(problems)


@pytest.mark.every_browser
@pytest.mark.parametrize("size", [(640, 360), (720, 450), (844, 390)], ids=["zoom-1280", "zoom-1440", "phone-sideways"])
def test_zoom_200_percent(visit, size):
    """A browser window at 200% zoom is half as many CSS pixels wide and high. A phone on its side is as low."""
    page = visit("/", size)
    assert page.locator(".menu-button").is_visible()
    scroll_to(page, 10**5)
    page.locator(".menu-button").click()
    link = page.locator(".main-nav a", has_text="Troubleshooting")
    link.scroll_into_view_if_needed()
    assert link.is_visible() and top(page) < size[1] / 4
    page.keyboard.press("Escape")
    # each step of "how it works" can be read in full, with its picture
    for article in page.locator(".how-steps article").all():
        text = article.locator("p")
        text.scroll_into_view_if_needed()
        page.wait_for_timeout(50)
        box = text.bounding_box()
        assert box["height"] < size[1] - top(page) and box["y"] >= top(page) - 1, "the words do not fit in the window"
        assert article.locator("img").is_visible()
