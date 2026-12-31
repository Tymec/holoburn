"""The header, the menu and the links: can they be reached and clicked, wherever you are on the page?"""

import re
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse

import pytest
from conftest import DESKTOP, DIST, PATHS, PHONE
from helpers import REACHABLE, name_of, open_menu_if_small, scroll_to, top

HEADER = ["Get started", "Guide", "What you can make", "Supported drives", "Troubleshooting"]
# Writes down what a real click reached, without leaving the page.
CATCH = """() => { window.clicked = []; addEventListener('click', (e) => {
  const a = e.target.closest('a, button, summary, input'); clicked.push(a ? a.getAttribute('aria-label') || a.textContent.trim().replace(/\\s+/g, ' ') : e.target.tagName);
  if (a?.matches('a')) e.preventDefault(); }, true); }"""


def places(page, path):
    """Scroll positions: top, middle, bottom, and the middle of every section of the front page."""
    height = page.evaluate("document.documentElement.scrollHeight")
    found = {"top": 0, "middle": height / 2, "bottom": height}
    if path == "/":
        for i, (name, y, h) in enumerate(page.evaluate(
            "[...document.querySelectorAll('main > section')].map(s => [s.id || s.className, s.getBoundingClientRect().top + scrollY, s.offsetHeight])"
        )):
            found[name] = y + h / 2
            if h > 2000:
                found[f"{name}, start"], found[f"{name}, end"] = y + 10, y + h - 900
    return found


@pytest.mark.every_browser
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [360, 768, 1024, 1440, 1920])
@pytest.mark.parametrize("path", ["/", "/getting-started/"])
def test_header_is_clickable_everywhere(visit, browser_name, path, width, theme):
    if browser_name != "chromium" and (theme == "dark" or width in (768, 1920)):
        pytest.skip("the full matrix runs in Chromium")
    page = visit(path, (width, 800), theme)
    page.evaluate(CATCH)
    controls = [c for c in page.locator(".top a, .top button").all() if c.is_visible()]
    assert len(controls) >= 4
    problems = []
    for place, y in places(page, path).items():
        scroll_to(page, y)
        for c in controls:
            name = name_of(c)
            if hidden := c.evaluate(REACHABLE):
                problems.append(f"{place}: {name}: {hidden[0]}")
                continue
            box = c.bounding_box()
            if name in ("Light theme", "Search the guide", "Menu"):
                continue  # they change the page; they have tests of their own
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            if (got := page.evaluate("clicked.splice(0)")) != [name]:
                problems.append(f"{place}: a click on {name} reached {got}")
    assert not problems, "\n".join(dict.fromkeys(problems))


@pytest.mark.every_browser
def test_header_hit_areas(visit):
    """At least 44 by 44 px for everything in the header, also where nobody touches the screen."""
    small = []
    for width in (320, 360, 768, 1024, 1440):
        page = visit("/tilt/", (width, 800))
        for c in page.locator(".top a, .top button").all():
            if c.is_visible() and min((box := c.bounding_box())["width"], box["height"]) < 43.5:
                small.append(f"{name_of(c)} at {width} px is only {box['width']:.0f}x{box['height']:.0f}")
    assert not small, "\n".join(small)


@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
@pytest.mark.parametrize("path", ["/", "/tilt/"])
def test_header_links_lead_somewhere(visit, path, size):
    page = visit(path, size)
    for name in HEADER:
        if page.url.rstrip("/") != page.evaluate("location.origin") + path.rstrip("/"):
            page.goto(path)
        scroll_to(page, 2500)  # from the middle of the page, where it used to fail
        open_menu_if_small(page)
        link = page.locator(".main-nav a", has_text=name)
        target = link.evaluate("a => a.href")
        link.click()
        page.wait_for_url(target)


def test_same_header_on_every_page(visit):
    page = visit("/")
    seen = {}
    for path in [*PATHS, "/404.html"]:
        page.goto(path)
        seen[path] = page.evaluate("[...document.querySelectorAll('.top .main-nav a, .top > button')].map(e => e.textContent + (e.getAttribute('href') || '')).join('|')")
    assert len(set(seen.values())) == 1


def test_current_page_is_marked(visit):
    page = visit("/")
    for path in PATHS:
        page.goto(path)
        marked = page.evaluate("[...document.querySelectorAll('.top .brand, .main-nav a')].filter(a => a.ariaCurrent).map(a => [a.textContent, a.ariaCurrent])")
        assert len(marked) == 1, f"{path}: {marked}"
        exact = page.evaluate("[...document.querySelectorAll('.side a[aria-current=page]')].map(a => a.getAttribute('href'))")
        assert exact == ([] if path == "/" else [path])
        if path != "/":
            assert page.locator(".side a[aria-current=page]").is_visible(), f"{path}: its group in the sidebar is closed"


@pytest.mark.every_browser
def test_mobile_menu(visit):
    page = visit("/tilt/", PHONE)
    scroll_to(page, 500)
    page.wait_for_timeout(300)
    before = page.evaluate("scrollY")
    button, menu = page.get_by_role("button", name="Menu"), page.locator("#menu")
    assert not menu.is_visible() and button.get_attribute("aria-expanded") == "false"
    box = button.bounding_box()
    page.mouse.click(box["x"] + 20, box["y"] + 20)  # button.click() may scroll the page first
    assert menu.is_visible() and button.get_attribute("aria-expanded") == "true"
    assert page.evaluate("document.querySelector('main').closest('[inert]') !== null"), "the page behind the menu can be focused"
    page.mouse.move(200, 600)
    page.mouse.wheel(0, 300)
    page.wait_for_timeout(200)
    assert page.evaluate("scrollY") == before > 0, "the page scrolls behind the menu"

    # every item can be scrolled to and clicked, also after all groups are opened
    for summary in menu.locator("summary").all():
        if not summary.evaluate("s => s.parentElement.open"):
            summary.click()
    page.evaluate(CATCH)
    links = [a for a in menu.locator("a").all()]
    assert len(links) == 5 + 35 + 1  # the GitHub link is in the menu on a phone
    for a in links:
        a.scroll_into_view_if_needed()
        assert a.is_visible() and not a.evaluate(REACHABLE), name_of(a)
        assert a.bounding_box()["height"] >= 44, name_of(a)

    page.keyboard.press("Escape")
    assert not menu.is_visible() and button.get_attribute("aria-expanded") == "false"
    assert button.evaluate("b => b === document.activeElement"), "Escape must put the focus back on the button"
    assert not page.evaluate("!!document.querySelector('[inert]')")
    button.click()
    button.click()
    assert not menu.is_visible()


@pytest.mark.every_browser
def test_menu_closes_after_a_choice_and_on_wide_windows(visit):
    page = visit("/", PHONE)
    page.locator(".menu-button").click()
    page.locator(".main-nav a", has_text="Guide").click()
    page.wait_for_url("**/guide/")
    assert not page.locator("#menu").is_visible()
    page.locator(".menu-button").click()
    page.set_viewport_size({"width": 1300, "height": 800})
    page.wait_for_function("!document.documentElement.classList.contains('menu-open')")
    assert page.locator(".main-nav").is_visible() and not page.evaluate("!!document.querySelector('[inert]')")
    page.set_viewport_size({"width": 390, "height": 800})
    page.wait_for_timeout(100)
    assert not page.locator("#menu").is_visible()


@pytest.mark.every_browser
def test_sidebar_groups(visit):
    page = visit("/tilt/")
    groups = page.locator(".side details").all()
    assert [g.evaluate("d => d.open") for g in groups].count(True) == 1
    for g in groups:
        before = g.evaluate("d => d.open")
        g.locator("summary").click()
        assert g.evaluate("d => d.open") is not before
        if not before:
            assert all(a.is_visible() for a in g.locator("a").all())
    page.goto("/guide/")
    assert page.evaluate("[...document.querySelectorAll('.side details')].every(d => d.open)")


@pytest.mark.every_browser
def test_table_of_contents(visit):
    page = visit("/calibration/")
    links = page.locator(".toc a").all()
    assert len(links) >= 3
    for a in links:
        a.click()
        page.wait_for_timeout(60)
        y = page.evaluate("id => document.getElementById(id).getBoundingClientRect().top", unquote(a.get_attribute("href")[1:]))
        assert y >= top(page), f"{name_of(a)} is hidden under the header"
        assert y < 500 or page.evaluate("scrollY + innerHeight >= document.documentElement.scrollHeight - 2")
    page.go_back()
    assert page.url.endswith(links[-2].get_attribute("href"))
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(100)
    assert not links[0].is_visible(), "on a phone it starts folded"
    page.locator(".toc summary").click()
    links[1].click()
    assert page.evaluate("scrollY") > 0


@pytest.mark.every_browser
def test_anchors_stop_below_the_header(visit):
    page = visit("/")
    page.get_by_role("link", name="See how it works").click()
    page.wait_for_timeout(100)
    y = page.evaluate("document.querySelector('#how').getBoundingClientRect().top")
    assert abs(y - top(page)) < 4
    title = page.locator("#how-title").bounding_box()
    assert top(page) < title["y"] < 400
    page = visit("/troubleshooting/")
    for anchor in page.evaluate("[...document.querySelectorAll('.body [id]')].map(h => h.id)")[:6]:
        page.goto(f"/troubleshooting/#{anchor}")
        page.wait_for_timeout(50)
        assert page.evaluate("id => document.getElementById(id).getBoundingClientRect().top", anchor) >= top(page)


@pytest.mark.every_browser
def test_back_and_forward(visit):
    page = visit("/")
    page.locator(".main-nav a", has_text="Supported drives").click()
    page.wait_for_url("**/supported-drives/")
    page.locator(".side a", has_text="Discs").first.click()
    page.wait_for_url("**/discs/")
    page.go_back()
    assert page.url.endswith("/supported-drives/") and page.get_by_role("heading", level=1).is_visible()
    page.go_back()
    assert page.evaluate("location.pathname") == "/"
    page.locator("#hero-title").wait_for()
    page.go_forward()
    assert page.url.endswith("/supported-drives/")


def test_page_not_found(visit):
    page = visit("/no/such/page/", expect_404=True)
    assert page.get_by_role("heading", level=1).inner_text() == "Page not found"
    page.locator("main a", has_text="home page").click()
    page.wait_for_function("location.pathname === '/'")
    assert page.locator("#hero-title").is_visible()


@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_every_control_on_every_page_can_be_clicked(visit, size):
    """Scrolls to each link, button, slider and fold on all pages and clicks it with the mouse."""
    page = visit("/", size, reduced_motion="reduce", motion="full")
    problems, count = [], 0
    for path in PATHS:
        page.goto(path)
        if path == "/":
            page.add_style_tag(content="* { transition: none !important; }")  # nothing still folding open at the moment of the click
            page.evaluate("document.querySelector('#make').scrollIntoView()")
            page.wait_for_selector(".live-bench .kinds button")
        page.evaluate(CATCH)
        # folds last, because clicking them hides other controls
        for el in page.locator("main a, main button, main input, .side a, .foot a").all() + page.locator("main summary, .side summary").all():
            if not el.is_visible():
                continue
            count += 1
            el.evaluate("e => e.scrollIntoView({ block: 'center', inline: 'center' })")
            # a link that runs over two lines has a gap in its box, so click its first line
            x, y = el.evaluate("e => { const r = e.getClientRects()[0]; return [r.x + r.width / 2, r.y + r.height / 2]; }")
            page.evaluate("clicked.length = 0")
            name = name_of(el)
            page.mouse.click(x, y)
            got = page.evaluate("clicked.splice(0)")
            if not got or not (got[0] == name or el.evaluate("(e, t) => e.matches('input') || e.textContent.includes(t)", got[0])):
                problems.append(f"{path}: a click on {name!r} reached {got}")
    assert not problems, "\n".join(problems)
    assert count > 300


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.ids, self.urls = [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag in ("a", "img", "script", "link", "source") and (url := attrs.get("href") or attrs.get("src")):
            self.urls.append(url)


def test_long_cached_files_are_asked_for_by_their_hash():
    """_headers lets a browser keep these for a year, so an address without the hash would stay stale that long."""
    rules = re.findall(r"^(/\S*)\n((?:[ \t]+.*\n?)*)", (DIST / "_headers").read_text("utf-8"), re.M)
    cached = [path for path, headers in rules if "immutable" in headers]
    assert cached
    address = re.compile("(?<=[\"'( ])(?:%s)[^\"') ?]*(?=[\"') ])" % "|".join(
        re.escape(rule).replace(r"/\*\.css", r"/[\w-]+\.css").replace(r"\*", r"[\w.-]+") for rule in cached))
    for file in [*DIST.rglob("*.html"), *DIST.rglob("*.css"), *DIST.glob("js/*.js")]:
        assert not address.findall(file.read_text("utf-8")), f"{file.relative_to(DIST)} names a file without its hash"


def test_the_install_scripts_are_served_as_the_repository_has_them():
    for name in ("install.sh", "install.ps1"):
        assert (DIST / name).read_bytes() == (DIST.parent.parent / name).read_bytes(), name
        assert f"/{name}\n  Content-Type: text/plain" in (DIST / "_headers").read_text("utf-8")


def test_no_broken_links():
    pages = {p: Page((DIST / p.strip("/") / "index.html").read_text("utf-8")) for p in PATHS}
    pages["/404.html"] = Page((DIST / "404.html").read_text("utf-8"))
    problems = []
    for path, page in pages.items():
        if twice := {i for i in page.ids if page.ids.count(i) > 1}:
            problems.append(f"{path}: the same id twice: {twice}")
        for url in page.urls:
            full = urlparse(urljoin(f"https://holoburn.com{path}", url))
            if full.netloc != "holoburn.com":
                if not re.match(r"https://", url):
                    problems.append(f"{path}: {url}")
            elif full.path in pages:
                if full.fragment and unquote(full.fragment) not in pages[full.path].ids:
                    problems.append(f"{path}: {url}: no such heading")
            elif not (DIST / full.path.strip("/")).is_file():
                problems.append(f"{path}: {url}: no such page")
    assert not problems, "\n".join(problems)


# ── Tasks: can a first-time visitor get there with what is on the screen? ──

@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
@pytest.mark.parametrize("task, steps", [
    ("install", ["Get started"]),
    ("first disc", ["Guide", "Make your first disc"]),
    ("supported drives", ["Supported drives"]),
    ("troubleshooting", ["Troubleshooting"]),
    ("mixtape", ["What you can make", "Mixtape"]),
])
def test_tasks_from_the_front_page(visit, report, browser_name, task, steps, size):
    page = visit("/", size)
    clicks = 0
    for i, step in enumerate(steps):
        if i == 0:
            clicks += open_menu_if_small(page)
            link = page.locator(".main-nav").get_by_role("link", name=step, exact=True)
        else:  # in the sidebar, or else in the text
            link = next(a for a in page.get_by_role("link", name=step).all() if a.is_visible())
        link.click()
        clicks += 1
        page.wait_for_load_state()
    goal = {"install": "/getting-started/", "first disc": "/first-disc/"}.get(task, f"/{task.replace(' ', '-')}/")
    page.wait_for_url(f"**{goal}")
    assert page.get_by_role("heading", level=1).is_visible()
    assert clicks <= (3 if size == PHONE else 2)
    if browser_name == "chromium":
        report(f"clicks to {task} on {'a phone' if size == PHONE else 'desktop'}: {clicks}")


@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_every_disc_is_listed(visit, size):
    page = visit("/tested-discs/", size)
    discs = page.evaluate("fetch('/discs.json').then(r => r.json())")
    rows = page.locator(".drive")
    assert rows.count() == len(discs)
    assert page.locator("main table").count() == 0
    for disc in discs:
        assert rows.filter(has_text=disc["media_id"]).count() >= 1
    assert page.locator('.unlisted a[href*="disc_report"]').is_visible()


@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_every_drive_is_listed(visit, size):
    page = visit("/supported-drives/", size)
    drives = page.evaluate("fetch('/drives.json').then(r => r.json())")
    rows = page.locator(".drive")
    assert rows.count() == len(drives)
    assert page.locator("main table").count() == 0
    for drive in drives:
        row = rows.filter(has_text=drive["model"])
        assert drive["reported_by"] in row.locator(".by").inner_text()
        by, results = row.locator(".by").bounding_box(), row.locator(".d-res").bounding_box()
        if size == DESKTOP:  # the reporter ends where the results end
            assert abs((by["x"] + by["width"]) - (results["x"] + results["width"])) < 2



@pytest.mark.every_browser
@pytest.mark.parametrize("size", [PHONE, DESKTOP])
def test_footer_folds_and_phones_get_narrow_pictures(visit, size):
    page = visit("/", size)
    groups = page.locator(".foot details")
    assert groups.evaluate_all("all => all.map(d => d.open)") == [size == DESKTOP] * groups.count()
    first = groups.first
    first.locator("summary").scroll_into_view_if_needed()
    if size == PHONE:
        first.locator("summary").click()
        assert first.locator("a").first.is_visible()
    pictures = page.locator("main picture")
    assert pictures.count() == 6
    for i in range(pictures.count()):
        img = pictures.nth(i).locator("img")
        source = pictures.nth(i).locator("source").get_attribute("srcset")
        assert (DIST / source.lstrip("/").split("?")[0]).is_file()  # the address carries a hash of the file
        if size == PHONE:
            assert img.evaluate("i => { i.loading = 'eager'; return i.decode().then(() => i.currentSrc) }").endswith(source)
