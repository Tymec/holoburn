# Docs

| Path | What it is |
|---|---|
| [`wiki/`](wiki) | The user guide. Source for both the GitHub wiki and the website |
| [`drives.toml`](drives.toml) | Drive test results |
| [`site/`](site) | HTML template and CSS for the website |
| [`specs/`](specs) | How the app has to behave and look |

## Change a page

Edit the Markdown in `wiki/` and open a pull request. Don't edit the GitHub wiki directly, because the next publish overwrites it.

- Link to other pages by file name, such as `[Discs](Discs.md)`. The build fails on broken links.
- A new page also has to be added to `NAV` and `DESCRIPTIONS` in [`scripts/build_docs.py`](../scripts/build_docs.py).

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
