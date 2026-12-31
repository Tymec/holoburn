"""Browser tests for the built website. Run them with scripts/test_site.sh.

Tests marked `every_browser` run in Chromium, Firefox and WebKit, the others in Chromium only.
"""

import functools
import http.server
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # leave these tests out when pytest runs without a browser
    collect_ignore_glob = ["test_*.py"]

ROOT = Path(__file__).resolve().parents[2]
DIST = Path(os.environ.get("SITE_DIR") or ROOT / "dist" / "site")
PATHS = sorted("/" + p.parent.relative_to(DIST).as_posix().strip(".") + "/" for p in DIST.rglob("index.html"))
PATHS = [p.replace("//", "/") for p in PATHS]
PHONE, TABLET, DESKTOP = (390, 844), (820, 1100), (1440, 900)
BROWSERS = ("chromium", "firefox", "webkit")
# Software WebGL, so that the disc is drawn the same way on a machine without a graphics card.
ARGS = {"chromium": ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]}


def pytest_configure(config):
    config.addinivalue_line("markers", "every_browser: run in Chromium, Firefox and WebKit")


def pytest_generate_tests(metafunc):
    if "browser_name" in metafunc.fixturenames:
        every = metafunc.definition.get_closest_marker("every_browser")
        metafunc.parametrize("browser_name", BROWSERS if every else BROWSERS[:1], scope="session")


ANALYTICS = "https://static.cloudflareinsights.com/beacon.min.js"


class Handler(http.server.SimpleHTTPRequestHandler):
    """Serves dist/site, and 404.html for unknown addresses, as Cloudflare Pages does."""

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        page = DIST / "404.html"
        if code != 404 or not page.exists():
            return super().send_error(code, message, explain)
        body = page.read_bytes()
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="session")
def site():
    if url := os.environ.get("SITE_URL"):
        yield url.rstrip("/")
        return
    assert (DIST / "index.html").exists(), "build the site first: python scripts/build_docs.py"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(DIST)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="session")
def playwright():
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def browser(playwright, browser_name):
    options, screen = {"args": ARGS.get(browser_name, [])}, None
    if browser_name == "firefox" and shutil.which("Xvfb"):
        # Firefox has no WebGL without a window, so it gets a virtual screen. One for each worker, because Firefox
        # stops drawing a window that is behind another one.
        read, write = os.pipe()
        screen = subprocess.Popen(["Xvfb", "-displayfd", str(write), "-screen", "0", "2600x1600x24", "-nolisten", "tcp"],
                                  pass_fds=[write], stderr=subprocess.DEVNULL)
        os.close(write)
        with os.fdopen(read) as number:
            options |= {"headless": False, "env": {**os.environ, "DISPLAY": f":{number.readline().strip()}"}}
    b = getattr(playwright, browser_name).launch(**options)
    yield b
    b.close()
    if screen:
        screen.terminate()
        screen.wait()


@pytest.fixture
def visit(browser, site):
    """visit("/path/", size, ...) opens a page. At the end the test fails if a page logged an error, asked for a file
    that does not exist, or loaded anything from another server."""
    contexts, problems = [], []

    def open_page(path="/", size=DESKTOP, theme="light", *, gl=True, motion=None, expect_404=False, **options):
        context = browser.new_context(
            viewport={"width": size[0], "height": size[1]}, color_scheme=theme, base_url=site, **options
        )
        contexts.append(context)

        def outside(route):
            if route.request.is_navigation_request():
                route.fulfill(content_type="text/html", body="<title>Another site</title>")
            elif route.request.url == ANALYTICS:  # the one outside script: visit counts, not fetched in tests
                route.fulfill(content_type="text/javascript", body="")
            else:
                problems.append(f"loaded from another server: {route.request.url}")
                route.abort()

        context.route(lambda url: not url.startswith((site, "data:", "blob:")), outside)
        if not gl:
            context.add_init_script("""const get = HTMLCanvasElement.prototype.getContext;
              HTMLCanvasElement.prototype.getContext = function (kind, ...a) { return /webgl/.test(kind) ? null : get.call(this, kind, ...a); };""")
        if motion:  # the visitor's pick, "full" or "static", as the animation button keeps it
            context.add_init_script(f"localStorage.setItem('motion', {motion!r})")
        page = context.new_page()
        page.on("pageerror", lambda e: problems.append(f"script error on {page.url}: {e}"))
        if not expect_404:
            page.on("console", lambda m: problems.append(f"console error on {page.url}: {m.text}") if m.type == "error" else None)
            page.on("response", lambda r: problems.append(f"{r.status}: {r.url}") if r.status >= 400 else None)
        page.goto(path)
        return page

    yield open_page
    for context in contexts:
        context.close()
    assert not problems, "\n".join(problems)


@pytest.fixture
def report(request):
    """Numbers to print at the end. They do not decide whether a test passes."""
    return lambda text: request.node.user_properties.append(("report", text))


def pytest_terminal_summary(terminalreporter):
    lines = [v for reports in terminalreporter.stats.values() for r in reports
             for k, v in getattr(r, "user_properties", []) if k == "report"]
    if lines:
        terminalreporter.section("measured, not checked")
        for line in sorted(set(lines)):
            terminalreporter.line(line)
