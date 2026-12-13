#!/usr/bin/env python3
"""Render the README's title and disc pictures (docs/assets/readme-*.webp).

The discs are drawn by the website's simulated disc (docs/site/js/disc.js), the same one as on holoburn.com.
Each comes for GitHub's dark and light theme, as a loop and as a still for people who ask for less motion.
Run this after changing disc.js:

    pip install playwright pillow && playwright install chromium
    python scripts/readme_pictures.py            # or name some: python scripts/readme_pictures.py title hero
"""

import functools
import http.server
import io
import math
import sys
import threading
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "docs" / "site"
OUT = ROOT / "docs" / "assets"
FLAGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
TAU = math.tau

PAGE = """<style>@font-face{font-family:Anybody;src:url(/fonts/anybody.woff2);font-weight:300 700;font-stretch:100% 150%}
*{margin:0}canvas{display:block;width:100vw;height:100vh}
h1{display:inline-flex;align-items:center;gap:20px;padding:6px 4px;font:600 76px/1 Anybody;font-stretch:125%;letter-spacing:-.5px}
h1 svg{width:84px;height:84px}</style><canvas id="c"></canvas>"""

# The favicon's disc without its dark tile, so it sits on GitHub's own background.
TITLE = """(ink) => {
  document.body.innerHTML = `<h1 style="color:${ink}"><svg viewBox="0 0 52 52">
    <defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#22d3ee"/><stop offset=".35" stop-color="#818cf8"/>
    <stop offset=".7" stop-color="#f472b6"/><stop offset="1" stop-color="#fde047"/></linearGradient>
    <radialGradient id="b" cx=".35" cy=".3" r=".7"><stop offset="0" stop-color="#fff" stop-opacity=".55"/>
    <stop offset=".45" stop-color="#fff" stop-opacity=".08"/><stop offset="1" stop-color="#0b0d14" stop-opacity=".3"/></radialGradient></defs>
    <path fill="url(#a)" fill-rule="evenodd" d="M26 1a25 25 0 1 0 0 50a25 25 0 1 0 0-50zm0 20.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9z"/>
    <path fill="url(#b)" fill-rule="evenodd" d="M26 1a25 25 0 1 0 0 50a25 25 0 1 0 0-50zm0 20.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9z"/>
    <path fill="#fff" fill-opacity=".24" d="M26 1a25 25 0 0 1 20.8 11.1L26 26zM26 51a25 25 0 0 1-20.8-11.1L26 26z"/>
    <circle cx="26" cy="26" r="8.6" fill="none" stroke="#fff" stroke-opacity=".5" stroke-width="1.2"/></svg>HoloBurn</h1>`;
  return document.fonts.load('600 76px Anybody');
}"""

SETUP = """async ([mode, light, r, cy]) => {
  const d = window.disc = new HoloDisc(document.getElementById("c"), { layout: (w) => ({ cx: w / 2, cy: w * cy, r: w * r }), pose: [0.13, 0], maxScale: 1 });
  d.mode = mode; d.light = light; await d.load(mode);
}"""
FRAME = "(s) => { Object.assign(window.disc, s); window.disc.render(); }"


def hero(t: float) -> dict:
    a = TAU * t
    return {"lamp": [-0.1 + 0.56 * math.sin(a - 0.3), 0.68 + 0.2 * math.cos(a)], "tilt": [0.15 * math.sin(a + 1.0), 0.04 * math.sin(2 * a)]}


def tilt(t: float) -> dict:
    # rests on each of the four pictures in turn, there and back
    x = 1 - abs(2 * t - 1)
    step = min(3.0, x * 3.6)
    at = math.floor(step) + min(1.0, (step - math.floor(step)) / 0.45) ** 2 * (3 - 2 * min(1.0, (step - math.floor(step)) / 0.45))
    turn = (at - 1.5) / 9
    return {"lamp": [-0.3 + turn * 1.4, 0.92], "tilt": [turn, 0]}


def art(t: float) -> dict:
    a = TAU * t
    return {"lamp": [0.62 * math.sin(a), 0.62 * math.cos(a)], "tilt": [0.05 * math.sin(a), 0.03 * math.cos(a)]}


def zoetrope(t: float) -> dict:
    a = TAU * t
    return {"lamp": [0.35 + 0.12 * math.sin(a), 0.8], "tilt": [0, 0], "shift": round(t * 32) % 16}


def mixtape(t: float) -> dict:
    a = TAU * t
    return {"lamp": [0.25 + 0.4 * math.sin(a), 0.78 + 0.1 * math.cos(a)], "tilt": [0.13 * math.sin(a + 0.8), 0]}


# name: (disc mode, pixels, disc radius and centre as parts of the width, frames, ms a frame, time of the still, motion)
DISCS = {
    "hero": ("hologram", 720, 0.42, 0.49, 80, 100, 0.93, hero),
    "tilt": ("tilt", 320, 0.42, 0.49, 48, 100, 0.3, tilt),
    "zoetrope": ("zoetrope", 320, 0.42, 0.49, 32, 84, 0.0, zoetrope),
    "art": ("art", 320, 0.42, 0.49, 40, 100, 0.9, art),
    "mixtape": ("mixtape", 320, 0.42, 0.49, 40, 100, 0.1, mixtape),
}


def views(t: float) -> list[dict]:
    """The same 3D hologram disc seen from the left, the middle and the right, each swaying around its place."""
    sway = 0.09 * math.sin(TAU * t)
    return [{"lamp": [-0.1 + 0.42 * s + 2.4 * sway, 0.76], "tilt": [0.15 * s + sway, 0]} for s in (-1, 0, 1)]


# GitHub's text and page colours
THEMES = {"dark": ("#f0f6fc", "#0d1117"), "light": ("#1f2328", "#ffffff")}


def flatten(image: Image.Image, theme: str) -> Image.Image:
    """Keeps the files small. Every one of GitHub's light themes has a white page, so the light pictures are painted on
    white and need no transparency for their soft shadow. Its dark themes differ, so the dark pictures stay see-through
    around the disc, and only the hub gets the page colour."""
    on_page = Image.alpha_composite(Image.new("RGBA", image.size, THEMES[theme][1]), image)
    if theme == "light":
        return on_page.convert("RGB")
    return Image.composite(on_page, image, image.getchannel("A").point(lambda v: 255 if v >= 110 else 0))


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def main() -> None:
    wanted = sys.argv[1:] or ["title", "views", *DISCS]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(SITE)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as p:
        browser = p.chromium.launch(args=FLAGS)

        def open_page(width: int, height: int, scale: float = 1):
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale)
            page.route("**/still", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=PAGE))
            page.goto(f"{base}/still")
            return page

        def grab(page, target=None) -> Image.Image:
            return Image.open(io.BytesIO((target or page).screenshot(omit_background=True))).convert("RGBA")

        for theme, (ink, _) in THEMES.items():
            if "title" in wanted:
                page = open_page(900, 200)
                page.evaluate(TITLE, ink)
                grab(page, page.locator("h1")).save(OUT / f"readme-title-{theme}.webp", lossless=True, method=6)
                page.close()
            if "views" in wanted:
                size = 300
                page = open_page(size, size)
                page.add_script_tag(url="/js/disc.js")
                page.evaluate(SETUP, ["hologram", theme == "light", 0.45, 0.49])

                def row(t: float, page=page, size=size, theme=theme) -> Image.Image:
                    image = Image.new("RGBA", (size * 3, size))
                    for i, view in enumerate(views(t)):
                        page.evaluate(FRAME, view)
                        image.paste(grab(page), (size * i, 0))
                    return flatten(image, theme)

                row(0).save(OUT / f"readme-views-{theme}-still.webp", quality=84, method=6)
                frames = [row(i / 40) for i in range(40)]
                frames[0].save(OUT / f"readme-views-{theme}.webp", save_all=True, append_images=frames[1:], duration=100, loop=0,
                               quality=45, alpha_quality=50, method=4)
                page.close()
            for name, (mode, size, r, cy, count, ms, rest, motion) in DISCS.items():
                if name not in wanted:
                    continue
                page = open_page(size, size)
                page.add_script_tag(url="/js/disc.js")
                page.evaluate(SETUP, [mode, theme == "light", r, cy])

                def frame(t: float, page=page, motion=motion, theme=theme) -> Image.Image:
                    page.evaluate(FRAME, {"shift": 0, **motion(t)})
                    return flatten(grab(page), theme)

                frame(rest).save(OUT / f"readme-{name}-{theme}-still.webp", quality=84, method=6)
                frames = [frame(i / count) for i in range(count)]
                frames[0].save(OUT / f"readme-{name}-{theme}.webp", save_all=True, append_images=frames[1:], duration=ms, loop=0,
                               quality=45, alpha_quality=50, method=4)
                page.close()
        browser.close()
    server.shutdown()


if __name__ == "__main__":
    main()
