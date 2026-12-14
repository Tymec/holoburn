#!/usr/bin/env python3
"""Render the website's still pictures (docs/site/img) from its own WebGL and canvas code.

They are what visitors see without JavaScript or WebGL. Run this after changing disc.js or how.js:

    pip install playwright pillow && playwright install chromium
    python scripts/site_stills.py
"""

import functools
import http.server
import io
import threading
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

SITE = Path(__file__).resolve().parent.parent / "docs" / "site"
OUT = SITE / "img"
FLAGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
PAGE = """<style>@font-face{font-family:"Instrument Sans";src:url(/fonts/instrument-sans.woff2);font-weight:400 700}
*{margin:0}html{background:BG}canvas{display:block;width:100vw;height:100vh}</style><canvas id="c"></canvas>"""
DISC = """async ([mode, lamp, tilt]) => {
  const d = new HoloDisc(document.getElementById("c"), { layout: (w) => ({ cx: w / 2, cy: w / 2, r: w * 0.46 }), pose: [0.13, 0] });
  Object.assign(d, { mode, lamp, tilt }); await d.load(mode); d.render();
}"""
HOW = """async (p) => {
  await document.fonts.load('500 14px "Instrument Sans"');
  const h = HoloHow(document.getElementById("c")); h.resize(); h.draw(p, 0.6);
}"""
DISCS = {
    "disc": (1200, "hologram", [-0.38, 0.86], [-0.06, 0]),
    "make-hologram": (480, "hologram", [-0.45, 0.75], [0.08, 0]),
    "make-tilt": (480, "tilt", [-0.3, 0.95], [0.055, 0]),
    "make-art": (480, "art", [-0.6, 0.5], [0, 0]),
    "make-zoetrope": (480, "zoetrope", [0.35, 0.8], [0, 0]),
    "make-mixtape": (480, "mixtape", [0.4, 0.8], [0, 0]),
}
STEPS = [0.97, 1.95, 2.97, 3.97, 4.97]


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def main() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(SITE)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as p:
        browser = p.chromium.launch(args=FLAGS)

        def shoot(name: str, width: int, height: int, scale: float, script: str, code: str, arg, alpha: bool) -> None:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale)
            page.route("**/still", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=PAGE.replace("BG", "none" if alpha else "#0b0d14")))
            page.goto(f"{base}/still")
            page.add_script_tag(url=f"/js/{script}")
            page.evaluate(code, arg)
            png = page.screenshot(omit_background=alpha)
            page.close()
            image = Image.open(io.BytesIO(png)).convert("RGBA" if alpha else "RGB")
            image.save(OUT / f"{name}.webp", quality=72, method=6)

        for name, (size, *arg) in DISCS.items():
            shoot(name, size, size, 1 if name == "disc" else 2, "disc.js", DISC, arg, True)
        for i, step in enumerate(STEPS, 1):
            shoot(f"how-{i}", 800, 500, 2, "how.js", HOW, step, False)
            # For phones: drawn at their width, so that the labels stay readable.
            shoot(f"how-{i}-narrow", 390, 320, 2, "how.js", HOW, step, False)
        browser.close()
    server.shutdown()


if __name__ == "__main__":
    main()
