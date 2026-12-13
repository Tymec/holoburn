#!/usr/bin/env python3
"""Build the GitHub wiki and the website from docs/wiki and docs/drives.toml.

    pip install -r docs/requirements.txt
    python scripts/build_docs.py          # writes dist/wiki and dist/site
"""

import html
import json
import re
import shutil
import tomllib
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "wiki"
ASSETS = ROOT / "docs" / "assets"
DIST = ROOT / "dist"
REPO = "https://github.com/Tymec/holoburn"
SITE = "https://holoburn.com"
TAGLINE = "Burn 3D holograms onto DVD-R and Blu-ray discs"
RAW = "https://raw.githubusercontent.com/Tymec/holoburn/main"

# Sidebar order. Every page in docs/wiki has to be listed here.
NAV = [
    ("Start here", ["Home", "Getting-Started", "First-Disc", "Calibration", "Burning-and-Viewing", "Troubleshooting"]),
    ("Make a disc", ["Making-a-Disc", "3D-Hologram", "Vertical-Parallax", "Tilt", "2D-Art", "Zoetrope", "Mixtape"]),
    ("Prepare your files", ["Asset-Library", "3D-Models", "Gaussian-Splats", "Photos-and-Depth", "Shaders"]),
    ("Discs and drives", ["Discs", "Supported-Drives", "Blu-ray", "Batches"]),
    ("Run HoloBurn", ["Projects", "Settings", "Security", "Backup-and-Upgrade", "Render-Worker"]),
    ("Automate it", ["AI-Assistants", "Command-Line", "REST-API"]),
    ("Background", ["How-It-Works", "FAQ", "Glossary"]),
]

# Shown in search results and link previews; keep each under 160 characters.
DESCRIPTIONS = {
    "Home": "Turn 3D models, photos and short animations into holograms on ordinary DVD-R and Blu-ray discs. Free, open source and self-hosted in Docker.",
    "Getting-Started": "Install HoloBurn with Docker on a Linux machine, connect your disc burner and check that everything works.",
    "First-Disc": "Burn your first holographic DVD-R step by step with a built-in model, from a blank disc to seeing it in 3D.",
    "Calibration": "Measure the track spacing of your discs so HoloBurn can place holograms accurately. It costs one blank disc per spindle.",
    "Burning-and-Viewing": "How to burn a holographic disc with HoloBurn, how to light and hold it so the image appears, and how to film it.",
    "Troubleshooting": "Fixes for common HoloBurn problems: drives that aren't found, failed calibration or burns, and faint, blurry or doubled holograms.",
    "Making-a-Disc": "The kinds of disc HoloBurn can make: 3D holograms, tilt images, 2D disc art, zoetropes and Mixtape. What works well on a disc.",
    "3D-Hologram": "Make a 3D hologram disc from a model, splat, photo, stereo pair or frames. What each setting does and good starting values.",
    "Vertical-Parallax": "Make a disc whose picture changes when you tip it towards you or away from you, how to view it, and its limits.",
    "Tilt": "Put up to four pictures on one disc and switch between them by tipping it. Settings, good pictures and common mistakes.",
    "2D-Art": "Draw a logo or line art across the whole data side of a DVD-R with HoloBurn, and how to prepare the image.",
    "Zoetrope": "Turn a GIF or video into a disc that plays an animation when it spins, and how to film it at the right speed.",
    "Mixtape": "Put music, videos and other files on the same disc as a hologram, so a computer can open it like a normal data disc.",
    "Asset-Library": "Import 3D models, photos, videos and Sketchfab downloads into HoloBurn, with the supported file types and import modes.",
    "3D-Models": "Get a 3D model ready for a hologram disc: level it, crop off the stand, choose the front and reduce its size.",
    "Gaussian-Splats": "Turn a Gaussian splat capture in .ply or .splat format into a hologram disc, without converting it to a mesh.",
    "Photos-and-Depth": "Turn an ordinary photo into a 3D hologram with an AI depth map made on your own machine, and how to improve the result.",
    "Shaders": "The eight built-in shaders compared, which one to use for which model, and how to make your own.",
    "Discs": "Which blank DVD-R and BD-R discs work for burning holograms, and how to check the Media ID before you burn.",
    "Supported-Drives": "DVD and Blu-ray burners tested with HoloBurn, with firmware, calibration and hologram results, and how to report yours.",
    "Blu-ray": "Build and burn holograms on 25 GB BD-R HTL discs: which discs fit, the output bands, and what is still experimental.",
    "Batches": "Keep track of your spindles of blank discs: how many are left, which calibration fits them and how each disc came out.",
    "Projects": "Save a disc design, open it again later, and share it as one .holoburn file with its model and shader.",
    "Settings": "What the HoloBurn settings do, which defaults to change first, and the environment variables for the container.",
    "Security": "Protect HoloBurn with a site password and a Burn PIN, what they don't stop, how to reset them, and safe access from outside.",
    "Render-Worker": "Build HoloBurn disc images on a faster PC with a small Docker container, instead of on your server.",
    "AI-Assistants": "Connect Claude Code, Codex, Cursor, VS Code and other MCP clients to HoloBurn, with keys, permissions and burn approval.",
    "Command-Line": "Use HoloBurn from a terminal: import models, build and download disc images, and ask for burns with the holoburn command.",
    "REST-API": "Use HoloBurn from scripts: get a key, import a model, build a disc image and ask for a burn with curl.",
    "Backup-and-Upgrade": "Back up your HoloBurn library, projects and calibrations, restore them, and update to a new version.",
    "How-It-Works": "How an ordinary DVD-R can show a 3D picture: diffraction gratings made of data, views for each eye, and why light matters.",
    "FAQ": "Short answers about HoloBurn: burners, operating systems, colours, CD-R, rewritable discs, privacy and more.",
    "Glossary": "Short explanations of the words used in HoloBurn, from AZO and diffraction to track pitch and turn step.",
}

STATUSES = ("verified", "reported", "broken")
RESULTS = {"yes": "✅ Yes", "partly": "⚠️ Partly", "faint": "⚠️ Faint", "no": "❌ No", "untested": "Not tested"}
REQUIRED = ("model", "firmware", "interface", "media", "status", "calibration", "hologram", "reported_by")

LINK = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)\)")
MARKER = re.compile(r"<!-- drives:(\w+) -->")


def load_drives() -> list[dict]:
    drives = tomllib.loads((ROOT / "docs" / "drives.toml").read_text("utf-8")).get("drive", [])
    for d in drives:
        name = d.get("model", "?")
        if missing := [k for k in REQUIRED if not d.get(k)]:
            raise SystemExit(f"drives.toml: {name}: missing {', '.join(missing)}")
        if d["status"] not in STATUSES:
            raise SystemExit(f"drives.toml: {name}: status must be one of {', '.join(STATUSES)}")
        for key in ("calibration", "hologram"):
            if d[key] not in RESULTS:
                raise SystemExit(f"drives.toml: {name}: {key} must be one of {', '.join(RESULTS)}")
    return sorted(drives, key=lambda d: d["model"].lower())


def drive_table(drives: list[dict], status: str) -> str:
    if status not in STATUSES:
        raise SystemExit(f"unknown drives marker: {status}")
    rows = [d for d in drives if d["status"] == status]
    if not rows:
        return "None yet."
    notes = any(d.get("notes") for d in rows)
    head = ["Drive", "Firmware", "Interface", "Disc", "Calibration", "Hologram", "Reported by"] + ["Notes"] * notes
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for d in rows:
        by = d["reported_by"]
        if d.get("report"):
            by += f" ([#{d['report']}]({REPO}/issues/{d['report']}))"
        cells = [d["model"], d["firmware"], d["interface"], d["media"], RESULTS[d["calibration"]], RESULTS[d["hologram"]], by]
        cells += [d.get("notes", "")] * notes
        out.append("| " + " | ".join(str(c).replace("|", r"\|").replace("\n", " ") for c in cells) + " |")
    return "\n".join(out)


def rewrite_links(page: str, text: str, pages: set[str], to_page, to_asset) -> str:
    """Point relative links at their published location. A dead link fails the build."""

    def repl(m: re.Match) -> str:
        bang, label, target = m.groups()
        if re.match(r"[a-z]+:|#", target):
            return m.group(0)
        path, _, anchor = target.partition("#")
        file = (SRC / path).resolve()
        if not file.exists():
            raise SystemExit(f"{page}.md: broken link: {target}")
        if file.parent == SRC and file.stem in pages:
            url = to_page(file.stem)
        elif file.parent == ASSETS:
            url = to_asset(file.name)
        else:
            url = f"{REPO}/blob/main/{file.relative_to(ROOT)}"
        return f"{bang}[{label}]({url}{'#' + anchor if anchor else ''})"

    return LINK.sub(repl, text)


def page_title(name: str, text: str) -> str:
    if not text.startswith("# "):
        raise SystemExit(f"{name}.md: the first line must be a '# ' heading")
    return text.split("\n", 1)[0][2:].strip()


def nav_label(name: str, titles: dict[str, str]) -> str:
    return "Home" if name == "Home" else titles[name]


def build_wiki(pages: dict[str, str], titles: dict[str, str]) -> None:
    out = DIST / "wiki"
    out.mkdir(parents=True)
    for name, text in pages.items():
        body = rewrite_links(name, text, set(pages), lambda p: p, lambda a: f"{RAW}/docs/assets/{a}")
        # GitHub prints the page name as the title, so drop our own heading.
        (out / f"{name}.md").write_text(body.split("\n", 1)[1].lstrip("\n"), "utf-8")
    side = []
    for group, names in NAV:
        side += [f"**{group}**", ""] + [f"- [{nav_label(n, titles)}]({n})" for n in names] + [""]
    (out / "_Sidebar.md").write_text("\n".join(side), "utf-8")
    (out / "_Footer.md").write_text(
        f"This wiki is built from [`docs/wiki`]({REPO}/tree/main/docs/wiki). "
        "Edits made here are overwritten, so please open a pull request there.\n",
        "utf-8",
    )


def page_url(name: str) -> str:
    return "/" if name == "Home" else f"/{name.lower()}/"


def structured_data() -> str:
    data = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": "HoloBurn",
        "description": TAGLINE,
        "url": f"{SITE}/",
        "image": f"{SITE}/assets/social-preview.png",
        "applicationCategory": "MultimediaApplication",
        "operatingSystem": "Linux",
        "license": f"{REPO}/blob/main/LICENSE",
        "sameAs": REPO,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
    }
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def render_html(text: str) -> str:
    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(text)
    for i, tok in enumerate(tokens):
        if tok.type == "heading_open":
            slug = re.sub(r"[^\w\- ]", "", tokens[i + 1].content.lower()).replace(" ", "-")
            tok.attrSet("id", slug)
    body = md.renderer.render(tokens, md.options, {})
    return body.replace("<table>", '<div class="table"><table>').replace("</table>", "</table></div>")


def build_site(pages: dict[str, str], titles: dict[str, str], drives: list[dict]) -> None:
    out = DIST / "site"
    template = (ROOT / "docs" / "site" / "template.html").read_text("utf-8")
    (out / "assets").mkdir(parents=True)
    shutil.copy(ROOT / "docs" / "site" / "style.css", out / "style.css")
    shutil.copy(ROOT / "app" / "static" / "favicon.svg", out / "favicon.svg")
    used: set[str] = {"social-preview.png"}

    def asset(name: str) -> str:
        used.add(name)
        return f"/assets/{name}"

    def write_page(target: Path, values: dict[str, str]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template), "utf-8")

    def site_nav(current: str) -> str:
        nav = ""
        for group, names in NAV:
            items = "".join(
                f'<li><a href="{page_url(n)}"{" aria-current=page" if n == current else ""}>'
                f"{html.escape(nav_label(n, titles))}</a></li>"
                for n in names
            )
            nav += f"<h2>{html.escape(group)}</h2><ul>{items}</ul>"
        return nav

    for name, text in pages.items():
        title = f"HoloBurn - {TAGLINE}" if name == "Home" else f"{titles[name]} - HoloBurn"
        values = {
            "title": html.escape(title),
            "description": html.escape(DESCRIPTIONS[name]),
            "head": f'<link rel="canonical" href="{SITE}{page_url(name)}">' + (structured_data() if name == "Home" else ""),
            "url": f"{SITE}{page_url(name)}",
            "site": SITE,
            "nav": site_nav(name),
            "content": render_html(rewrite_links(name, text, set(pages), page_url, asset)),
            "edit": f"{REPO}/edit/main/docs/wiki/{name}.md",
            "repo": REPO,
        }
        write_page(out / page_url(name).strip("/") / "index.html", values)
    # Without a 404.html, Cloudflare Pages answers unknown addresses with the home page.
    write_page(out / "404.html", {
        "title": "Page not found - HoloBurn",
        "description": "This page does not exist.",
        "head": '<meta name="robots" content="noindex">',
        "url": f"{SITE}/",
        "site": SITE,
        "nav": site_nav(""),
        "content": '<h1>Page not found</h1><p>Try the menu, or go to the <a href="/">home page</a>.</p>',
        "edit": f"{REPO}/tree/main/docs/wiki",
        "repo": REPO,
    })
    urls = "".join(f"  <url><loc>{SITE}{page_url(n)}</loc></url>\n" for _, names in NAV for n in names)
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}</urlset>\n',
        "utf-8",
    )
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n", "utf-8")
    for name in used:
        shutil.copy(ASSETS / name, out / "assets" / name)
    (out / "drives.json").write_text(json.dumps(drives, indent=2, ensure_ascii=False) + "\n", "utf-8")


def main() -> None:
    drives = load_drives()
    sources = {p.stem: p.read_text("utf-8") for p in sorted(SRC.glob("*.md"))}
    listed = [n for _, names in NAV for n in names]
    if set(listed) != set(sources):
        raise SystemExit(f"NAV and docs/wiki disagree: {', '.join(sorted(set(listed) ^ set(sources)))}")
    if set(DESCRIPTIONS) != set(sources):
        raise SystemExit(f"DESCRIPTIONS and docs/wiki disagree: {', '.join(sorted(set(DESCRIPTIONS) ^ set(sources)))}")
    titles = {n: page_title(n, t) for n, t in sources.items()}
    pages = {n: MARKER.sub(lambda m: drive_table(drives, m.group(1)), t) for n, t in sources.items()}
    shutil.rmtree(DIST, ignore_errors=True)
    build_wiki(pages, titles)
    build_site(pages, titles, drives)
    print(f"Built {len(pages)} pages and {len(drives)} drive(s) into dist/wiki and dist/site")


if __name__ == "__main__":
    main()
