#!/usr/bin/env python3
"""Build the GitHub wiki and the website from docs/wiki, docs/drives.toml and docs/discs.toml.

    pip install -r docs/requirements.txt
    python scripts/build_docs.py          # writes dist/wiki and dist/site
"""

import hashlib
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
TAGLINE = "Burn 3D holograms onto blank discs"
RAW = "https://raw.githubusercontent.com/Tymec/holoburn/main"

# Sidebar order. Every page in docs/wiki has to be listed here.
NAV = [
    ("Start here", ["Home", "Getting-Started", "First-Disc", "Calibration", "Burning-and-Viewing", "Troubleshooting"]),
    ("Make a disc", ["Making-a-Disc", "3D-Hologram", "Vertical-Parallax", "Tilt", "2D-Art", "Zoetrope", "Mixtape"]),
    ("Prepare your files", ["Asset-Library", "3D-Models", "Gaussian-Splats", "Photos-and-Depth", "Shaders"]),
    ("Discs and drives", ["Discs", "Tested-Discs", "Supported-Drives", "Blu-ray", "Batches", "Disc-ID"]),
    ("Run HoloBurn", ["Projects", "Settings", "Security", "Backup-and-Upgrade", "Render-Worker", "Burn-Helper"]),
    ("Automate it", ["AI-Assistants", "Command-Line", "REST-API"]),
    ("Background", ["How-It-Works", "FAQ", "Glossary"]),
]

# Shown in search results and link previews; keep each under 160 characters.
DESCRIPTIONS = {
    "Home": "Turn 3D models, photos and short animations into holograms on ordinary blank discs. Free, open source and self-hosted in Docker.",
    "Getting-Started": "Install HoloBurn with Docker on Linux, Windows or macOS, connect your disc burner and check that everything works.",
    "First-Disc": "Burn your first holographic disc step by step with a built-in model, from a blank disc to seeing it in 3D.",
    "Calibration": "Measure the track spacing of your discs so HoloBurn can place holograms accurately. It costs one blank disc per spindle.",
    "Burning-and-Viewing": "How to burn a holographic disc with HoloBurn, how to light and hold it so the image appears, and how to film it.",
    "Troubleshooting": "Fixes for common HoloBurn problems: drives that aren't found, failed calibration or burns, and faint, blurry or doubled holograms.",
    "Making-a-Disc": "The kinds of disc HoloBurn can make: 3D holograms, tilt images, 2D disc art, zoetropes and Mixtape. What works well on a disc.",
    "3D-Hologram": "Make a 3D hologram disc from a model, splat, photo, stereo pair or frames. What each setting does and good starting values.",
    "Vertical-Parallax": "Experimental: a disc whose picture changes when you tip it towards or away from you. How to view it, and its limits.",
    "Tilt": "Put up to four pictures on one disc and switch between them by tipping it. Settings, good pictures and common mistakes.",
    "2D-Art": "Draw a logo or line art across the whole data side of a disc with HoloBurn, and how to prepare the image.",
    "Zoetrope": "Turn a GIF or video into a disc that plays an animation when it spins, and how to film it at the right speed.",
    "Mixtape": "Put music, videos and other files on the same disc as a hologram, so a computer can open it like a normal data disc.",
    "Asset-Library": "Import 3D models, photos, videos and Sketchfab downloads into HoloBurn, with the supported file types and import modes.",
    "3D-Models": "Get a 3D model ready for a hologram disc: level it, crop off the stand, choose the front and reduce its size.",
    "Gaussian-Splats": "Turn a Gaussian splat capture in .ply or .splat format into a hologram disc, without converting it to a mesh.",
    "Photos-and-Depth": "Turn an ordinary photo into a 3D hologram with an AI depth map made on your own machine, and how to improve the result.",
    "Shaders": "The eight built-in shaders compared, which one to use for which model, and how to make your own.",
    "Discs": "Which blank DVD-Rs work for holograms, what BD-R and CD-R can do, and how to check the Media ID before you burn.",
    "Tested-Discs": "Which blank discs show a hologram, how they compare with Verbatim AZO, and how to report yours.",
    "Supported-Drives": "Disc burners tested with HoloBurn, with firmware, calibration and hologram results, and how to report yours.",
    "Blu-ray": "Build and burn holograms on 25 GB BD-R HTL discs: which discs fit, the output bands, and what is still experimental.",
    "Disc-ID": "The tiny ID at the rim of every DVD HoloBurn makes: what it holds, how to read an unknown disc, and how a disc links to its project.",
    "Batches": "Keep track of your spindles of blank discs: how many are left, which calibration fits them and how each disc came out.",
    "Projects": "Save a disc design, open it again later, and share it as one .holoburn file with its model and shader.",
    "Settings": "What the HoloBurn settings do, which defaults to change first, and the environment variables for the container.",
    "Security": "Protect HoloBurn with a site password and a Burn PIN, what they don't stop, how to reset them, and safe access from outside.",
    "Render-Worker": "Build HoloBurn disc images on a faster PC with a small Docker container, instead of on your server.",
    "Burn-Helper": "Burn from HoloBurn with the disc drive of a Windows PC or a Mac: set up the optional burn helper, and what is untested.",
    "AI-Assistants": "Connect Claude Code, Codex, Cursor, VS Code and other MCP clients to HoloBurn, with keys, permissions and burn approval.",
    "Command-Line": "Use HoloBurn from a terminal: import models, build and download disc images, and ask for burns with the holoburn command.",
    "REST-API": "Use HoloBurn from scripts: get a key, import a model, build a disc image and ask for a burn with curl.",
    "Backup-and-Upgrade": "Back up your HoloBurn library, projects and calibrations, restore them, and update to a new version.",
    "How-It-Works": "How an ordinary blank disc can show a 3D picture: diffraction gratings made of data, views for each eye, and why light matters.",
    "FAQ": "Short answers about HoloBurn: burners, operating systems, colours, CD-R, rewritable discs, privacy and more.",
    "Glossary": "Short explanations of the words used in HoloBurn, from AZO and diffraction to track pitch and turn step.",
}

STATUSES = ("verified", "reported", "broken")
RESULTS = {"yes": "✅ Yes", "partly": "⚠️ Partly", "faint": "⚠️ Faint", "no": "❌ No", "untested": "Not tested"}
REQUIRED = ("model", "firmware", "interface", "media", "status", "calibration", "hologram", "reported_by")

# For the guide's first page on the website; DESCRIPTIONS["Home"] describes the front page there.
GUIDE_DESCRIPTION = "How to set up HoloBurn, calibrate a spindle of discs, make a hologram, burn it and see it."

# The links in the page header, in order. Text, and a guide page or an address.
HEADER = [
    ("Get started", "Getting-Started"),
    ("Guide", "Home"),
    ("What you can make", "Making-a-Disc"),
    ("Supported drives", "Supported-Drives"),
    ("Troubleshooting", "Troubleshooting"),
]

LINK = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)\)")
MARKER = re.compile(r"<!-- (?:drives|discs):(\w+) -->")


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


DISC_GROUPS = ("yes", "faint", "no", "untested")  # the value of `hologram`
DISC_TYPES = ("DVD-R", "DVD+R", "BD-R", "CD-R", "CD-RW")
CD_TYPES = ("CD-R", "CD-RW")  # these hold 2D pictures only, so their result is about the 2D picture
VS_AZO = {"reference": "The reference", "brighter": "Brighter than AZO", "same": "Like AZO",
          "dimmer": "Dimmer than AZO", "untested": "Not compared"}
DISC_REQUIRED = ("name", "type", "media_id", "hologram", "drive", "reported_by")


def load_discs() -> list[dict]:
    discs = tomllib.loads((ROOT / "docs" / "discs.toml").read_text("utf-8")).get("disc", [])
    for d in discs:
        name = d.get("name", "?")
        if missing := [k for k in DISC_REQUIRED if not d.get(k)]:
            raise SystemExit(f"discs.toml: {name}: missing {', '.join(missing)}")
        if d["hologram"] != "untested" and not d.get("vs_azo"):
            raise SystemExit(f"discs.toml: {name}: missing vs_azo")
        d.setdefault("vs_azo", "untested")
        for key, allowed in (("type", DISC_TYPES), ("hologram", DISC_GROUPS), ("vs_azo", tuple(VS_AZO))):
            if d[key] not in allowed:
                raise SystemExit(f"discs.toml: {name}: {key} must be one of {', '.join(allowed)}")
    return sorted(discs, key=lambda d: d["name"].lower())


def markdown_table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for cells in rows:
        out.append("| " + " | ".join(str(c).replace("|", r"\|").replace("\n", " ") for c in cells) + " |")
    return "\n".join(out)


def disc_table(discs: list[dict], group: str) -> str:
    if group not in DISC_GROUPS:
        raise SystemExit(f"unknown discs marker: {group}")
    rows = [d for d in discs if d["hologram"] == group]
    if not rows:
        return "None reported yet."

    def by(d: dict) -> str:
        return d["reported_by"] + (f" ([#{d['report']}]({REPO}/issues/{d['report']}))" if d.get("report") else "")

    if group == "untested":  # nothing burned, so nothing to compare: say what the disc is for instead
        head = ["Disc", "Type", "Media ID", "Result", "Drive", "Reported by"]
        fourth = lambda d: disc_result(d)[1]  # noqa: E731
    else:
        head = ["Disc", "Type", "Media ID", "Against Verbatim AZO", "Drive", "Reported by"]
        fourth = lambda d: VS_AZO[d["vs_azo"]]  # noqa: E731
    table = markdown_table(head, [[d["name"], d["type"], d["media_id"], fourth(d), d["drive"], by(d)] for d in rows])
    return table + details([(d["name"], [("Speed", d.get("speed")), ("Settings", d.get("settings")), ("Notes", d.get("notes"))])
                            for d in rows])


def details(entries: list[tuple[str, list[tuple[str, str | None]]]]) -> str:
    """Long text does not fit a table column, so the wiki lists it under the table, one line per entry."""
    lines = []
    for name, parts in entries:
        if text := " · ".join(f"{k}: {v}" if k else v for k, v in parts if v):
            lines.append(f"- **{name}**: {text}")
    return "\n\n" + "\n".join(lines) if lines else ""


def drop_empty(text: str, table) -> str:
    """Fills each marker with its table. A section whose table is empty is left out, heading and all."""
    out = []
    for section in re.split(r"(?m)^(?=## )", text):
        m = MARKER.search(section)
        if not m:
            out.append(section)
        elif rows := table(m[1]):
            out.append(section.replace(m[0], rows))
    return "".join(out)


def drive_table(drives: list[dict], status: str) -> str:
    if status not in STATUSES:
        raise SystemExit(f"unknown drives marker: {status}")
    rows = [d for d in drives if d["status"] == status]
    if not rows:
        return ""  # the wiki and the website both leave out an empty group
    head = ["Drive", "Firmware", "Interface", "Disc", "Calibration", "Hologram", "Reported by"]
    out = []
    for d in rows:
        by = d["reported_by"]
        if d.get("report"):
            by += f" ([#{d['report']}]({REPO}/issues/{d['report']}))"
        out.append([d["model"], d["firmware"], d["interface"], d["media"], RESULTS[d["calibration"]], RESULTS[d["hologram"]], by])
    return markdown_table(head, out) + details([(d["model"], [("", d.get("notes"))]) for d in rows])


# The website lists the drives one per row instead of in a table: class of the result mark, then its words.
CALIBRATION = {"yes": ("yes", "Calibrates"), "partly": ("part", "Calibrates partly"),
               "no": ("no", "Does not calibrate"), "untested": ("none", "Calibration not tested")}
HOLOGRAM = {"yes": ("yes", "Hologram visible"), "faint": ("part", "Faint hologram"),
            "no": ("no", "No hologram"), "untested": ("none", "Hologram not tested")}
TALLY = {"verified": "verified", "reported": "reported working", "broken": "not working"}


def clean(d: dict) -> dict[str, str]:
    return {k: html.escape(" ".join(str(v).split())) for k, v in d.items()}


def fact(term: str, value: str, cls: str = "") -> str:
    return f'<div{f' class="{cls}"' if cls else ""}><dt>{term}</dt><dd>{value}</dd></div>'


def mark(cls: str, words: str) -> str:
    return f'<span class="res {cls}">{words}</span>'


def reporter(e: dict[str, str]) -> str:
    by = e["reported_by"]
    if e.get("report"):
        by += f' (<a href="{REPO}/issues/{e["report"]}">#{e["report"]}</a>)'
    return by


def row(name: str, results: str, facts: str, note: str = "") -> str:
    note = f'<p class="d-note">{note}</p>' if note else ""
    return (f'<li class="drive"><p class="d-name">{name}</p><p class="d-res">{results}</p>'
            f'<dl class="d-facts">{facts}</dl>{note}</li>')


def drive_row(d: dict) -> str:
    e = clean(d)
    facts = (fact("Firmware", e["firmware"]) + fact("Interface", e["interface"], "quiet")
             + fact("Disc", e["media"]) + fact("Reported by", reporter(e), "by"))
    return row(e["model"], mark(*CALIBRATION[d["calibration"]]) + mark(*HOLOGRAM[d["hologram"]]), facts, e.get("notes", ""))


PICTURE_2D = {"yes": ("yes", "2D picture visible"), "faint": ("part", "Faint 2D picture"),
              "no": ("no", "No 2D picture"), "untested": ("none", "2D picture, untested")}


def disc_result(d: dict) -> tuple[str, str]:
    """Class and words of a disc's result mark. A CD holds 2D pictures only, so it never claims a hologram."""
    return (PICTURE_2D if d["type"] in CD_TYPES else HOLOGRAM)[d["hologram"]]


AZO_MARK = {"reference": "yes", "brighter": "yes", "same": "yes", "dimmer": "part", "untested": "none"}


def disc_row(d: dict) -> str:
    e = clean(d)
    facts = (fact("Type", e["type"]) + fact("Media ID", e["media_id"]) + fact("Drive", e["drive"])
             + (fact("Speed", e["speed"]) if e.get("speed") else "")
             + fact("Reported by", reporter(e), "by"))
    results = mark(*disc_result(d))
    if d["hologram"] != "untested":
        results += mark(AZO_MARK[d["vs_azo"]], VS_AZO[d["vs_azo"]])
    note = " ".join(x for x in (f"Settings: {e['settings']}." if e.get("settings") else "", e.get("notes", "")) if x)
    return row(e["name"], results, facts, note)


def list_page(text: str, groups: list[tuple[str, str, str, str]], label: str, missing: tuple[str, str, str]) -> str:
    """A tested-hardware page for the website: counts first, no empty groups, and a panel for what is not listed.

    `groups` is (marker value, id of its heading, words after the count, the rows as HTML) and `missing` is (the heading that starts
    the panel, the question above the list, the words of the link to it)."""
    heading, question, link = missing
    anchor = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
    tally = "".join(
        f'<li><a href="#{target}"><b>{rows.count('<li class="drive">')}</b> {words}</a></li>' if rows
        else f"<li><span><b>0</b> {words}</span></li>"
        for _, target, words, rows in groups
    )
    top = (f'<ul class="tally" aria-label="{label}">{tally}</ul>\n'
           f'<p class="jump">{question} <a href="#{anchor}">{link}</a> and tell us how it went.</p>')
    intro, *sections = re.split(r"(?m)^(?=## )", text)
    out = [intro, top + "\n\n"]
    by_key = {key: rows for key, _, _, rows in groups}
    for section in sections:
        if m := MARKER.search(section):
            if not by_key[m[1]]:
                continue
            section = section.replace(m[0], f'<ul class="drives">{by_key[m[1]]}</ul>')
        elif section.startswith(f"## {heading}"):
            section = f'<div class="unlisted">\n\n{section.rstrip()}\n\n</div>\n\n'
        out.append(section)
    return "".join(out)


def drive_page(text: str, drives: list[dict]) -> str:
    groups = [(s, TALLY[s].replace(" ", "-"), TALLY[s], "".join(drive_row(d) for d in drives if d["status"] == s))
              for s in STATUSES]
    return list_page(text, groups, "Drives tested so far", ("My drive isn't listed", "Yours is not here?", "Test it yourself"))


DISC_TALLY = {"yes": ("works", "with a hologram"), "faint": ("faint", "faint"), "no": ("no-hologram", "without one"),
              "untested": ("not-burned-yet", "not burned yet")}


def disc_page(text: str, discs: list[dict]) -> str:
    groups = [(g, *DISC_TALLY[g], "".join(disc_row(d) for d in discs if d["hologram"] == g)) for g in DISC_GROUPS]
    return list_page(text, groups, "Discs tested so far", ("My disc isn't listed", "Tried another disc?", "Add it"))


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
    """Address of a guide page. The site's front page is docs/site/landing.html, so Home.md opens the guide."""
    return "/guide/" if name == "Home" else f"/{name.lower()}/"


def structured_data() -> str:
    data = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": "HoloBurn",
        "description": TAGLINE,
        "url": f"{SITE}/",
        "image": f"{SITE}/assets/social-preview.png",
        "applicationCategory": "MultimediaApplication",
        "operatingSystem": "Linux, macOS, Windows",
        "license": f"{REPO}/blob/main/LICENSE",
        "sameAs": REPO,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
    }
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def plain(tok) -> str:
    """The text of an inline token without its Markdown."""
    return "".join(" " if c.type in ("softbreak", "hardbreak") else c.content for c in tok.children or [])


def image_size(path: Path) -> tuple[int, int] | None:
    """Width and height of a WebP, PNG or SVG, so that the page keeps room for it and does not jump while it loads."""
    if not path.is_file():
        return None
    if path.suffix == ".svg":
        m = re.search(r'viewBox="[\d.]+ [\d.]+ ([\d.]+) ([\d.]+)"', path.read_text("utf-8"))
        return (round(float(m[1])), round(float(m[2]))) if m else None
    b = path.read_bytes()[:32]
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")
    if b[8:16] == b"WEBPVP8 ":
        return int.from_bytes(b[26:28], "little") & 0x3FFF, int.from_bytes(b[28:30], "little") & 0x3FFF
    if b[8:16] == b"WEBPVP8L":
        bits = int.from_bytes(b[21:25], "little")
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    if b[8:16] == b"WEBPVP8X":
        return int.from_bytes(b[24:27], "little") + 1, int.from_bytes(b[27:30], "little") + 1
    return None


def render_page(text: str) -> tuple[str, list[tuple[int, str, str]], list[dict[str, str]]]:
    """Returns the HTML, the headings as (level, id, text), and the text under each heading for the search."""
    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(text)
    headings: list[tuple[int, str, str]] = []
    sections = [{"id": "", "heading": "", "text": ""}]
    seen: dict[str, int] = {}
    pictures = 0
    for i, tok in enumerate(tokens):
        if tok.type == "heading_open":
            slug = re.sub(r"[^\w\- ]", "", tokens[i + 1].content.lower()).replace(" ", "-")
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            if count:  # GitHub numbers repeated headings the same way
                slug = f"{slug}-{count}"
            tok.attrSet("id", slug)
            level, label = int(tok.tag[1]), plain(tokens[i + 1])
            if level > 1:
                headings.append((level, slug, label))
                sections.append({"id": slug, "heading": label, "text": ""})
        elif tok.type == "inline" and tokens[i - 1].type != "heading_open":
            sections[-1]["text"] += plain(tok) + " "
            for child in tok.children or []:
                if child.type == "image":
                    # the first picture of a page is the one in view: it comes with the page, the rest when scrolled to
                    child.attrSet(*(("loading", "lazy") if pictures else ("fetchpriority", "high")))
                    pictures += 1
                    if size := image_size(ASSETS / Path(child.attrGet("src")).name):
                        child.attrSet("width", str(size[0]))
                        child.attrSet("height", str(size[1]))
        elif tok.type == "fence":
            sections[-1]["text"] += tok.content + " "
        elif tok.type == "html_block":  # the drive list
            sections[-1]["text"] += html.unescape(re.sub(r"<[^>]*>", " ", tok.content)) + " "
    body = md.renderer.render(tokens, md.options, {})
    body = body.replace("<table>", '<div class="table"><table>')
    body = body.replace("</table>", "</table></div>")
    # a screenshot opens at full size, for where the column is too narrow to read it
    body = re.sub(r'<p>(<img src="([^"]+\.webp)"[^>]*>)</p>', r'<p><a class="zoom" href="\2">\1</a></p>', body)
    # GitHub alerts: > [!NOTE]
    body = re.sub(
        r"<blockquote>\s*<p>\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*?)</blockquote>",
        lambda m: f'<div class="note note-{m[1].lower()}"><p class="note-title">{m[1].title()}</p><p>{m[2]}</div>',
        body,
        flags=re.S,
    )
    return body, headings, sections


def fill(template: str, values: dict[str, str]) -> str:
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template)


def drives_sentence(drives: list[dict]) -> str:
    verified = [d["model"] for d in drives if d["status"] == "verified"]
    if not verified:
        return "No drive is confirmed yet."
    name = html.escape(verified[0])
    reported = sum(d["status"] == "reported" for d in drives)
    count = {1: "One more is", 2: "Two more are"}.get(reported, f"{reported} more are")
    also = f"{count} reported working. " if reported else ""
    if len(verified) == 1:
        return f"One drive is confirmed so far, the {name}. {also}Others may work too."
    return f"{len(verified)} drives are confirmed so far, including the {name}. {also}".rstrip()


def install_example(pages: dict[str, str]) -> str:
    """The install commands from the guide, so that there is only one copy to keep up to date."""
    text = pages.get("Getting-Started", "")
    blocks = []
    for label, fence in (("Linux and macOS:", "bash"), ("Windows (PowerShell):", "powershell")):
        m = re.search(rf"```{fence}\n((?:(?!```).)*?docker compose up.*?)```", text, re.S)
        if not m:
            raise SystemExit(f"no {fence} install commands found in Getting-Started.md")
        # The site has its own copy of the compose files: the short address is easier to read.
        commands = m.group(1).replace(f"{RAW}/docker-compose.", f"{SITE}/docker-compose.")
        blocks.append(f'<p class="fine">{label}</p><div class="code"><pre><code>{html.escape(commands)}</code></pre></div>')
    return "".join(blocks)


# A stylesheet, script, picture or font of the site, named in HTML, CSS or JavaScript
ASSET_URL = re.compile(r"""(?<=["'(\s])/(?:(?:js|img|fonts|assets)/)?[\w.-]+\.(?:css|js|svg|png|webp|woff2)(?=["')\s])""")


def version_assets(out: Path) -> None:
    """Puts a hash of each file into its address, so that a browser never mixes a new page with an old, cached file."""

    def versioned(m: re.Match) -> str:
        path = out / m[0].lstrip("/")
        return f"{m[0]}?v={hashlib.sha256(path.read_bytes()).hexdigest()[:8]}" if path.is_file() else m[0]

    # The files that name other files come first: their hash must cover the new addresses.
    for pattern in ("*.css", "js/*.js", "**/*.html"):
        for path in out.glob(pattern):
            path.write_text(ASSET_URL.sub(versioned, path.read_text("utf-8")), "utf-8")


def build_site(pages: dict[str, str], titles: dict[str, str], drives: list[dict], discs: list[dict]) -> None:
    out = DIST / "site"
    src = ROOT / "docs" / "site"
    shutil.copytree(src, out, ignore=shutil.ignore_patterns("*.html"))
    shutil.copy(ROOT / "app" / "static" / "favicon.svg", out / "favicon.svg")
    # The install scripts and compose files, at short addresses (docs/site/_headers sends the scripts as text)
    for name in ("install.sh", "install.ps1", "docker-compose.yaml", "docker-compose.nodrive.yaml", "docker-compose.drive.yaml"):
        shutil.copy(ROOT / name, out / name)
    (out / "assets").mkdir()
    meta, header, template, landing = (
        (src / f"{n}.html").read_text("utf-8").rstrip("\n") for n in ("meta", "header", "template", "landing")
    )
    used: set[str] = {"social-preview.png"}
    order = [n for _, names in NAV for n in names]

    def asset(name: str) -> str:
        used.add(name)
        return f"/assets/{name}"

    def label(name: str) -> str:
        return html.escape("Overview" if name == "Home" else titles[name])

    def page_link(m: re.Match) -> str:
        """{{page:Name}} in the landing page. A page that was renamed falls back to the guide's first page."""
        if m[1] not in pages:
            print(f"warning: landing.html links to {m[1]}, which is not in docs/wiki")
            return page_url("Home")
        return page_url(m[1])

    def links_to(names: list[str], current: str | None) -> str:
        return "".join(
            f'<li><a href="{page_url(n)}"{' aria-current="page"' if n == current else ""}>{label(n)}</a></li>'
            for n in names
        )

    def foot_nav() -> str:
        return "".join(
            f"<details open><summary><h2>{html.escape(g)}</h2></summary><ul>{links_to(names, None)}</ul></details>"
            for g, names in NAV
        )

    def page_nav(current: str | None) -> str:
        """Every guide page in groups that fold. The group you are in is open; the guide's first page opens all."""
        return "".join(
            f'<details class="group"{" open" if current in names or current == "Home" else ""}>'
            f"<summary>{html.escape(group)}</summary><ul>{links_to(names, current)}</ul></details>"
            for group, names in NAV
        )

    def site_header(current: str | None) -> str:
        """The same header for every page. `current` is the guide page, or None on the front page and the 404 page."""
        in_header = current in [target for _, target in HEADER]
        items = ""
        for text, target in HEADER:
            here = ""
            if target in pages and target == current:
                here = ' aria-current="page"'
            elif target == "Home" and current and not in_header:
                here = ' aria-current="true"'  # somewhere in the guide
            url = page_url(target) if target in pages else target
            items += f'<li><a href="{url}"{here}>{html.escape(text)}</a></li>'
        # The menu is closed at first, so here only the current group is open, also on the guide's first page.
        groups = page_nav(current) if current != "Home" else page_nav(None).replace("<details", "<details open", 1)
        return fill(header, {"links": items, "pages": groups, "repo": REPO})

    def where(name: str) -> str:
        """The way back up, for screens without the sidebar."""
        group = next(g for g, names in NAV if name in names)
        if name == "Home":
            return ""
        return f'<p class="where"><a href="{page_url("Home")}">Guide</a> <span aria-hidden="true">/</span> {html.escape(group)}</p>'

    def toc(headings: list[tuple[int, str, str]]) -> str:
        rows = [h for h in headings if h[0] in (2, 3)]
        if len(rows) < 3:
            return ""
        items = "".join(
            f'<li{" class=sub" if level == 3 else ""}><a href="#{slug}">{html.escape(text)}</a></li>'
            for level, slug, text in rows
        )
        return (
            '<nav class="toc" aria-label="On this page"><details open><summary>On this page</summary>'
            f"<ul>{items}</ul></details></nav>"
        )

    def neighbours(name: str) -> str:
        i = order.index(name)
        links = ""
        if i > 0:
            links += f'<a href="{page_url(order[i - 1])}"><span>Previous</span>{label(order[i - 1])}</a>'
        if i + 1 < len(order):
            links += f'<a class="fwd" href="{page_url(order[i + 1])}"><span>Next</span>{label(order[i + 1])}</a>'
        return f'<nav class="next" aria-label="Previous and next page">{links}</nav>'

    def write_page(target: Path, page: str, values: dict[str, str]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        shared = {"site": SITE, "repo": REPO}
        values = {**shared, **values, "meta": fill(meta, {**shared, **values})}
        target.write_text(fill(page, values), "utf-8")

    landing = re.sub(r"\{\{page:([\w-]+)\}\}", page_link, landing)
    write_page(out / "index.html", landing, {
        "title": html.escape(f"HoloBurn - {TAGLINE}"),
        "description": html.escape(DESCRIPTIONS["Home"]),
        "head": f'<link rel="canonical" href="{SITE}/">' + structured_data(),
        "url": f"{SITE}/",
        "guide": page_url("Home"),
        "drives": drives_sentence(drives),
        "compose": install_example(pages),
        "header": site_header(None).replace('href="/"', 'href="/" aria-current="page"', 1),
        "footnav": foot_nav(),
    })

    search = []
    for name, text in pages.items():
        content, headings, sections = render_page(rewrite_links(name, text, set(pages), page_url, asset))
        heading, content = content.split("\n", 1)  # the table of contents goes between the two
        title = "Guide" if name == "Home" else titles[name]
        write_page(out / page_url(name).strip("/") / "index.html", template, {
            "title": html.escape(f"{title} - HoloBurn"),
            "description": html.escape(GUIDE_DESCRIPTION if name == "Home" else DESCRIPTIONS[name]),
            "head": f'<link rel="canonical" href="{SITE}{page_url(name)}">',
            "url": f"{SITE}{page_url(name)}",
            "header": site_header(name),
            "where": where(name),
            "nav": page_nav(name),
            "toc": toc(headings),
            "heading": heading,
            "content": content,
            "next": neighbours(name),
            "edit": f"{REPO}/edit/main/docs/wiki/{name}.md",
        })
        for s in sections:
            words = re.sub(r"\s+", " ", s["text"]).strip()
            if words or s["heading"]:
                anchor = f"#{s['id']}" if s["id"] else ""
                search.append({"t": title, "h": s["heading"], "u": page_url(name) + anchor, "x": words})
    (out / "search.json").write_text(json.dumps(search, ensure_ascii=False, separators=(",", ":")), "utf-8")

    # Without a 404.html, Cloudflare Pages answers unknown addresses with the home page.
    write_page(out / "404.html", template, {
        "title": "Page not found - HoloBurn",
        "description": "This page does not exist.",
        "head": '<meta name="robots" content="noindex">',
        "url": f"{SITE}/",
        "header": site_header(None),
        "where": "",
        "nav": page_nav("Home").replace(' aria-current="page"', ""),
        "toc": "",
        "heading": "<h1>Page not found</h1>",
        "content": '<p>That address does not exist. Pick a page from the list, search the guide, or go to the <a href="/">home page</a>.</p>',
        "next": "",
        "edit": f"{REPO}/tree/main/docs/wiki",
    })
    addresses = ["/", *(page_url(n) for n in order)]
    urls = "".join(f"  <url><loc>{SITE}{a}</loc></url>\n" for a in addresses)
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}</urlset>\n',
        "utf-8",
    )
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n", "utf-8")
    for name in used:
        shutil.copy(ASSETS / name, out / "assets" / name)
    (out / "drives.json").write_text(json.dumps(drives, indent=2, ensure_ascii=False) + "\n", "utf-8")
    (out / "discs.json").write_text(json.dumps(discs, indent=2, ensure_ascii=False) + "\n", "utf-8")
    version_assets(out)


def main() -> None:
    drives, discs = load_drives(), load_discs()
    sources = {p.stem: p.read_text("utf-8") for p in sorted(SRC.glob("*.md"))}
    listed = [n for _, names in NAV for n in names]
    if set(listed) != set(sources):
        raise SystemExit(f"NAV and docs/wiki disagree: {', '.join(sorted(set(listed) ^ set(sources)))}")
    if set(DESCRIPTIONS) != set(sources):
        raise SystemExit(f"DESCRIPTIONS and docs/wiki disagree: {', '.join(sorted(set(DESCRIPTIONS) ^ set(sources)))}")
    titles = {n: page_title(n, t) for n, t in sources.items()}
    tables = {"Supported-Drives": lambda g: drive_table(drives, g), "Tested-Discs": lambda g: disc_table(discs, g)}
    pages = {n: drop_empty(t, tables[n]) if n in tables else t for n, t in sources.items()}
    shutil.rmtree(DIST, ignore_errors=True)
    build_wiki(pages, titles)
    lists = {"Supported-Drives": drive_page(sources["Supported-Drives"], drives),
             "Tested-Discs": disc_page(sources["Tested-Discs"], discs)}
    build_site({**pages, **lists}, titles, drives, discs)
    print(f"Built {len(pages)} pages, {len(drives)} drive(s) and {len(discs)} disc(s) into dist/wiki and dist/site")


if __name__ == "__main__":
    main()
