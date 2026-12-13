# Docs

| Path | What it is |
|---|---|
| [`wiki/`](wiki) | The user guide. Source for both the GitHub wiki and the website |
| [`drives.toml`](drives.toml) | Drive test results |
| [`site/`](site) | The website: front page, guide template, styles and scripts |
| [`site-tests/`](site-tests) | Browser tests for the website |
| [`specs/`](specs) | How the app has to behave and look |

## Change a page

Edit the Markdown in `wiki/` and open a pull request. Don't edit the GitHub wiki directly, because the next publish overwrites it.

- Link to other pages by file name, such as `[Discs](Discs.md)`. The build fails on broken links.
- A new page also has to be added to `NAV` and `DESCRIPTIONS` in [`scripts/build_docs.py`](../scripts/build_docs.py).

## Change the website

The guide pages on the website come from `wiki/`. Everything else is in `site/`, in plain HTML, CSS and JavaScript:

| File | What it is |
|---|---|
| `landing.html`, `landing.css`, `js/landing.js` | The front page |
| `js/disc.js` | The simulated disc (WebGL) |
| `js/how.js` | The drawing in "How data becomes a picture" |
| `template.html`, `guide.css`, `js/guide.js` | Guide pages |
| `header.html`, `style.css`, `js/common.js`, `js/search.js` | Header, menu, search and theme, the same on every page |
| `meta.html` | The `<head>` of every page |

- `{{page:Getting-Started}}` in `landing.html` links to a guide page. The compose file there is copied from `Getting-Started.md`.
- Visitors without JavaScript or WebGL get still pictures. After changing `disc.js` or `how.js`, make new ones with `python scripts/site_stills.py`.
- The README's title and disc pictures (`docs/assets/readme-*.webp`, except the two app screenshots) are drawn by the same `disc.js`. Make new ones with `python scripts/readme_pictures.py`.
- The links in the header are in `HEADER` in `scripts/build_docs.py`.
- Label every simulated disc as a simulation.

## Add a drive

Add a `[[drive]]` block to `drives.toml`. The fields are explained at the top of the file.

## Build

Needs Python 3.11 or newer.

```bash
pip install -r docs/requirements.txt
python scripts/build_docs.py
python -m http.server -d dist/site
```

This writes `dist/wiki` and `dist/site`. The site also contains `drives.json`, with the same data as the table. [`docs.yml`](../.github/workflows/docs.yml) publishes the wiki after every merge to `main`.

## Test the website

Needs Docker. The tests open the built site in Chromium, Firefox and WebKit, click through it and compare it with pictures.

```bash
python scripts/build_docs.py
scripts/test_site.sh                                 # everything
scripts/test_site.sh -k menu                         # some of it
SITE_UPDATE=1 scripts/test_site.sh -k picture        # after a wanted change to the look
```

`docs.yml` runs the same tests, and a failure stops the deploy. When a picture no longer matches, `dist/site-diff` shows what changed. Changing the text of a guide page does not affect the pictures.
