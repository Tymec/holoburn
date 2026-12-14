# Contributing to HoloBurn

Thanks for considering a contribution to HoloBurn.
Please follow the [Code of Conduct](CODE_OF_CONDUCT.md), and add a line to
[CHANGELOG.md](../CHANGELOG.md) under the next version for user-facing changes.

The most useful thing you can do is [report how your drive does](https://github.com/Tymec/holoburn/issues/new?template=drive_report.yml),
or [how a blank disc does](https://github.com/Tymec/holoburn/issues/new?template=disc_report.yml). Reports are added to
`docs/drives.toml` and `docs/discs.toml`, and shared presets to `docs/presets/`.
For anything bigger than a small fix, open an issue first so we can agree on the approach.

## Local Development

You don't need a burner. Without one, everything works except calibrating and burning.

1. Clone the repository and build the image. The first build compiles HoloStudio3D, so it takes a while.
   ```bash
   git clone https://github.com/Tymec/holoburn.git
   cd holoburn
   docker build -t holoburn-dev .
   ```
2. Run it with your working copy mounted, then open `http://localhost:8765`:
   ```bash
   docker run --rm -p 127.0.0.1:8765:8765 -v "$PWD/app:/app" -v "$PWD/data:/data" holoburn-dev
   ```
   Reload the page after changing files in `app/static`. Restart the container after changing Python.
   With a burner, use `docker compose up --build` instead.
3. Before opening a pull request, run the syntax checks:
   ```bash
   python3 -m py_compile app/*.py worker/*.py cli/*.py
   node --check app/static/app.js
   node --check app/static/parallax.js
   node --check app/static/holoburn-sketchfab.user.js
   ```
4. And the tests, which need no drive. CI runs them too:
   ```bash
   printf 'FROM holoburn-dev\nRUN pip install --no-cache-dir pytest httpx\n' | docker build -t holoburn-test -
   docker run --rm -v "$PWD:/w" -w /w -e PYTHONDONTWRITEBYTECODE=1 holoburn-test \
     python -m pytest -q -p no:cacheprovider tests
   ```

## UI & Design Conventions

- Read [`docs/specs/DESIGN.md`](../docs/specs/DESIGN.md) before changing layouts, colors, or burn safety dialogs.
- Use CSS variables from `app/static/style.css` so both Dark and Light themes and all 4 color schemes stay consistent.
- Never remove physical disc burn confirmation prompts or abort warnings.

## Docs and Drive Results

The wiki is built from [`docs/wiki`](../docs/wiki), and the drive list from
[`docs/drives.toml`](../docs/drives.toml). Edit those files, not the wiki itself.
See [`docs/README.md`](../docs/README.md).

## Pull Requests

- Keep changes focused and small where possible.
- Include before/after screenshots for UI changes.
- Reference any related issue in the PR description.
