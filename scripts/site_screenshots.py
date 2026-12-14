#!/usr/bin/env python3
"""Take the website's app screenshots (docs/site/img/app-*.webp), in two sizes so they stay sharp.

Run it against a HoloBurn with an empty data folder, after the app's look has changed:

    docker compose -f docker-compose.nodrive.yaml up -d
    pip install playwright pillow && playwright install chromium
    python scripts/site_screenshots.py            # or: python scripts/site_screenshots.py http://127.0.0.1:8802
"""

import io
import re
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs" / "site" / "img"
FLAGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
# The disc previews draw on a canvas of a fixed size. Give them a bigger one, so they are not scaled up.
SHARP = ("preview-disc-canvas", "preview-views-canvas", "zoe-preview-canvas")
# The page draws its own border round each picture, so the app's panel border is left out.
TRIM = 3
# Height over width of the two pictures that stand side by side.
SIDE_BY_SIDE = 1.16


def bigger_canvases(route) -> None:
    response = route.fetch()
    page = response.text()
    for name in SHARP:
        page = re.sub(
            rf'(id="{name}"[^>]*?width=")(\d+)(" height=")(\d+)',
            lambda m: f"{m[1]}{int(m[2]) * 2}{m[3]}{int(m[4]) * 2}",
            page,
        )
    route.fulfill(response=response, body=page)


def save(png: bytes, name: str) -> None:
    image = Image.open(io.BytesIO(png)).convert("RGB")
    image.save(OUT / f"{name}-2x.webp", quality=78, method=6)
    half = image.resize((image.width // 2, image.height // 2), Image.LANCZOS)
    half.save(OUT / f"{name}.webp", quality=82, method=6)
    print(f"{name}: {half.width}x{half.height} and {image.width}x{image.height}")


def narrow() -> None:
    """For phones, where the whole tab is unreadable: only the disc preview."""
    image = Image.open(OUT / "app-hologram-2x.webp").crop((1718, 0, 2950, 1490))
    image.resize((780, 943), Image.LANCZOS).save(OUT / "app-hologram-narrow.webp", quality=80, method=6)


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
    with sync_playwright() as p:
        browser = p.chromium.launch(args=FLAGS)
        page = browser.new_page(viewport={"width": 1600, "height": 1500}, device_scale_factor=2)
        page.route(f"{base}/", bigger_canvases)
        page.goto(f"{base}/")
        page.wait_for_load_state("networkidle")
        # Leave out the userscript banner and the job console at the bottom.
        page.add_style_tag(content="#userscript-banner, .console-drawer, footer.console { display: none !important }")
        never = page.get_by_role("button", name="Never Show Again")
        if never.is_visible():
            never.click()

        def box(selector: str, height: int | None = None) -> bytes:
            area = page.locator(selector).bounding_box()
            width = area["width"] - 2 * TRIM
            height = min(height or round(width * SIDE_BY_SIDE), area["height"] - 2 * TRIM)
            clip = {"x": area["x"] + TRIM, "y": area["y"] + TRIM, "width": width, "height": height}
            return page.screenshot(clip=clip, full_page=True)

        def tab(name: str) -> None:
            page.click(f'button.tab[data-tab="{name}"]')
            page.wait_for_timeout(1500)

        tab("library")
        page.get_by_text("Sample Torus Knot").first.click()
        page.wait_for_timeout(2500)
        save(box("#lib-inspector-card"), "app-library")

        page.get_by_role("button", name="Load in 3D Hologram").click()
        page.wait_for_timeout(3000)
        page.locator("#holo-preview-box").get_by_role("button", name="LED").first.click()
        page.wait_for_timeout(2500)
        save(box("#tab-hologram", 1000), "app-hologram")

        tab("zoetrope")
        page.locator("#form-zoetrope").get_by_role("button", name="Pick").click()
        page.wait_for_timeout(1000)
        page.locator(".lib-card-title:visible", has_text="Stop-Motion Runner").click()
        # The LED preview is one switch for the whole app, so it is still on from the hologram tab.
        page.wait_for_timeout(5000)
        save(box("#zoe-preview-box"), "app-zoetrope")
        browser.close()
    narrow()


if __name__ == "__main__":
    main()
