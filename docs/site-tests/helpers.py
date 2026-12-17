import io

from PIL import Image, ImageChops, ImageStat

# Every point of a control that should react to a click: the middle and near each edge.
REACHABLE = """(el) => {
  const r = el.getBoundingClientRect(), at = [[.5, .5], [.08, .5], [.92, .5], [.5, .12], [.5, .88]];
  return at.map(([x, y]) => [r.x + r.width * x, r.y + r.height * y]).map(([x, y]) => {
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return `outside the window at ${Math.round(x)},${Math.round(y)}`;
    const t = document.elementFromPoint(x, y);
    return t === el || el.contains(t) ? "" : `covered by <${t?.tagName.toLowerCase()} class="${t?.className}">`;
  }).filter(Boolean);
}"""


def name_of(el) -> str:
    return el.evaluate("e => (e.getAttribute('aria-label') || e.textContent || e.id).trim().replace(/\\s+/g, ' ')")


def top(page) -> float:
    """Where the header ends."""
    return page.evaluate("document.querySelector('.top').getBoundingClientRect().bottom")


def scroll_to(page, y) -> None:
    page.evaluate("y => scrollTo(0, y)", y)
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def frames(page, count=2) -> None:
    page.evaluate("n => new Promise(r => { const f = () => n-- ? requestAnimationFrame(f) : r(); f(); })", count)


def picture(page, selector) -> Image.Image:
    """What is on the screen where `selector` is."""
    box = page.locator(selector).bounding_box()
    size = page.viewport_size
    x, y = max(0, box["x"]), max(0, box["y"])
    clip = {"x": x, "y": y, "width": min(size["width"], box["x"] + box["width"]) - x,
            "height": min(size["height"], box["y"] + box["height"]) - y}
    return Image.open(io.BytesIO(page.screenshot(clip=clip, timeout=90_000))).convert("RGB")


def difference(a: Image.Image, b: Image.Image) -> float:
    """Mean difference of two pictures, 0 to 255."""
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3


def wait_still(page, selector, tries=40) -> Image.Image:
    """Waits until the picture stops changing."""
    last, same = picture(page, selector), 0
    for _ in range(tries):
        page.wait_for_timeout(250)
        frames(page)
        now = picture(page, selector)
        same = same + 1 if difference(last, now) < 0.01 else 0
        if same == 2:
            return now
        last = now
    raise AssertionError(f"{selector} never came to rest")


def has_gl(page) -> bool:
    return page.evaluate("!!document.createElement('canvas').getContext('webgl2')")


def open_menu_if_small(page) -> int:
    """Returns the number of clicks it took."""
    button = page.locator(".menu-button")
    if not button.is_visible():
        return 0
    button.click()
    return 1
