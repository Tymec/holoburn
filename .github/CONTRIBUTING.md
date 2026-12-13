# Contributing to HoloDisc Studio

Thanks for considering a contribution to HoloDisc Studio.
Please follow the [Code of Conduct](CODE_OF_CONDUCT.md), and add a line to
[CHANGELOG.md](../CHANGELOG.md) under the next version for user-facing changes.

## Local Development

1. Clone the repository and build the container:
   ```bash
   git clone https://github.com/Tymec/holodisc-studio.git
   cd holodisc-studio
   docker compose up --build
   ```
2. The web UI runs on `http://localhost:8765`.
3. Before opening a pull request, run basic syntax checks:
   ```bash
   python3 -m py_compile app/*.py worker/*.py
   node --check app/static/app.js
   node --check app/static/holodisc-sketchfab.user.js
   ```

## UI & Design Conventions

- Read [`docs/specs/ui-style.md`](../docs/specs/ui-style.md) before changing layouts, colors, or burn safety dialogs.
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
