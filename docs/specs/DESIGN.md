---
name: HoloBurn
description: The design system of the HoloBurn app, a neutral optics bench where colour comes from the disc and one main action.
colors:
  bg: "#0b0d14"
  surface: "#131724"
  raised: "#1a2033"
  elev: "#232b45"
  well: "#0d101b"
  line: "#262e47"
  line2: "#3a4466"
  edge: "#6f7b9c"
  text: "#e8ecf8"
  soft: "#cbd5e1"
  muted: "#96a2bf"
  acc: "#9a6bff"
  acc-fill: "#7c45f5"
  on-acc: "#ffffff"
  acc-text: "#b79aff"
  gradient-start: "#5b4bff"
  gradient-mid: "#8f37f2"
  gradient-end: "#c81fd6"
  ok: "#22c55e"
  warn: "#f59e0b"
  bad: "#f87171"
  danger: "#dc2626"
  light-bg: "#f3f6fb"
  light-surface: "#ffffff"
  light-raised: "#eef2f8"
  light-line: "#d4dce9"
  light-text: "#0f172a"
  light-muted: "#55627a"
  light-acc: "#6d32e8"
typography:
  title:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Segoe UI\", Roboto, Inter, sans-serif"
    fontSize: "16px"
    fontWeight: 700
  section:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "14px"
    fontWeight: 700
  body:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.4
  small:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "12px"
    fontWeight: 600
  eyebrow:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "11px"
    fontWeight: 700
    letterSpacing: "0.07em"
  mono:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
rounded:
  xs: "4px"
  sm: "6px"
  md: "8px"
  lg: "12px"
  pill: "999px"
spacing:
  "1": "4px"
  "2": "8px"
  "3": "12px"
  "4": "16px"
  "5": "20px"
  "6": "24px"
components:
  button:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.text}"
    rounded: "{rounded.md}"
    height: "34px"
  button-small:
    typography: "{typography.small}"
    rounded: "{rounded.sm}"
    height: "28px"
    padding: "0 10px"
  button-main:
    textColor: "#ffffff"
    rounded: "{rounded.md}"
    height: "40px"
    padding: "0 18px"
  button-primary:
    backgroundColor: "{colors.acc-fill}"
    textColor: "{colors.on-acc}"
  button-danger:
    backgroundColor: "{colors.danger}"
    textColor: "#ffffff"
  input:
    backgroundColor: "{colors.well}"
    textColor: "{colors.text}"
    rounded: "{rounded.md}"
    height: "34px"
  card:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
    padding: "18px 20px"
---

# Design System: HoloBurn

This is the design spec for the app (`app/static/`). It covers every screen, both themes and all colour schemes. The website, holoburn.com, shares the identity described in [`PRODUCT.md`](PRODUCT.md) but keeps its own expressive layer.

- **MUST / MUST NOT** are hard rules. **SHOULD** is the default; deviate only with a stated reason in the PR.
- Tokens live in `app/static/style.css`. If code and spec disagree, fix the code or update this spec in the same change. Places where the code is known to disagree are listed under Known Gaps and are not precedent.
- **Acceptance:** a UI change is done after it has been viewed in a browser at about 390 px (phone), 1080 px (portrait monitor) and 1920 px, in dark and light themes, with the drawers it touches expanded and no sideways scrolling.

## Overview

**Creative North Star: "The Optics Bench"**

A dim, precise instrument. Surfaces are neutral and quiet, controls line up, and colour comes mostly from the disc preview and from the one action that matters on the screen. The app is used to set up a physical job that costs a blank disc, so it reads calmly and states what will happen.

It is dense on purpose: the users are technical enough to run it and want every control, ordered and explained. It is not the website, which is expressive and animated, and it should not look like a stock Gradio app.

**Key Characteristics:**

- Neutral blue-black surfaces (dark is the default), with a light theme that mirrors it.
- One gradient action per screen.
- Flat tonal layering and 1px edges.
- The same control for the same setting, everywhere.

## Colors

A cool neutral ramp, one accent family with its gradient, and three status colours.

### Tokens

- **Surfaces**, back to front: `--bg`, `--surface` (bars, inspector, cards, tables), `--raised` (buttons, nested panels), `--elev` (hover), `--well` (fields).
- **Edges:** `--line` (separators, card edges), `--line2` (button edges), `--edge` (field and checkbox edges, at least 3:1).
- **Text:** `--text`, `--soft`, `--muted` (labels and hints).
- **Accent:** `--acc` (edges, sliders, selected marks), `--acc-fill` with `--on-acc` (solid fills), `--acc-text` (links, focus, accent text), `--tint` (selected fill).
- **Gradient:** `--grad` with `--on-grad`, for the main action and progress fill.
- **Status**, shared by all schemes: `--ok`, `--warn` and `--bad` are text colours, `--danger` is the fill under white text; `--ok-soft`, `--warn-soft`, `--danger-soft` are soft fills.
- **Console:** `--con-bg`, `--con-text`.

Older names (`--primary`, `--surface2`, `--border`, `--accent-*`, `--space-*`, `--btn-h-*`, `--radius-*`) are aliases. New rules SHOULD use the names above.

### Themes and schemes

`data-theme` is `dark` (default) or `light`. `data-scheme` picks the accent family and changes nothing else. An unknown stored value falls back to `ultraviolet`.

| Scheme | `--acc` dark / light | Gradient | Text on gradient |
|---|---|---|---|
| `ultraviolet` (default) | `#9a6bff` / `#6d32e8` | `#5b4bff`, `#8f37f2`, `#c81fd6` | white |
| `cobalt` | `#4d8dff` / `#1f55e0` | `#0c70e4`, `#2b5df0`, `#5b50f2` | white |
| `plasma` | `#ff4fc3` / `#c4158f` | `#ff58d6`, `#ff5f98`, `#ff8a57` | dark |
| `lagoon` | `#1ecbe6` / `#007791` | `#1fe3ec`, `#25bcff`, `#5c9bff` | dark |

### Named Rules

**The One Beam Rule.** A screen has at most one gradient action: the thing it exists to do (Generate, Burn, Save). A modal counts as its own screen. A screen with several equal actions has none. Actions repeated in a list, banners and everything else are neutral or solid.

**The Interactive Colour Rule.** Accent colour marks only actions and interactive state. It MUST NOT colour static text.

## Typography

The system sans (`--font`) everywhere, and the system monospace (`--mono`) for code, paths, raw logs, counts and the console. No display face: hierarchy comes from weight and muted colour.

The scale is `--fs-xs` 11px (eyebrows, table headers), `--fs-sm` 12px (labels, hints, small buttons), `--fs` 13px (body and controls), `--fs-md` 14px (inspector section titles, main buttons, row names) and `--fs-lg` 16px (screen titles). New text MUST use one of these.

## Layout

### Shell

- **Rail** (`nav.rail`): navigation in groups, drive and batch status pills, theme and GitHub buttons. 216px wide, 196px up to 1440px, a 64px icon rail at 761 to 960px, and a drawer behind a sticky top bar at 760px and below.
- **Console:** a status bar pinned to the bottom (newest log line, progress, cancel) whose log panel opens above it. On phones the panel always starts closed; the user can open it.
- **Command bar** (`.cmd-bar`): every screen starts with a flat bar, 56px, with a bottom rule: title, help or hint, then the fields, search and buttons that act on the whole screen.

### Screen frames

A screen is `.gen-screen`: the command bar and, under it, a frame that fills the window down to the console. It has no outer card.

- **Stage and inspector** (generator screens): the preview on the left (toolbar, disc, a band of view controls) and a 448px `.insp` on the right with a section index, a scrolling body of `.isec` sections and a pinned foot holding Save and Generate. Stage and body scroll on their own. ISOs & Burn, Asset Library and Mixtape use the same split with a list on the left, and drop the index.
- **List screen** (`.list-work`): one scrolling column of tables or cards (Projects, Drive & Calibrate, Test Discs, Batches).
- **Section list** (Settings, Help): a vertical list left of the content, a wrapping row at 1180px and below.
- At 860px and below every frame is one column and the page scrolls.

### Spacing and rows

- Spacing follows the 4px grid (`--s1` to `--s6`). Inside an inspector, sections are separated by a rule and controls by `--s3`.
- **Field rows:** in `.form-grid` every field is label-on-top, labels stay on one line, items align to the end and controls share one height.
- **Settings rows:** label on the left, control on the right, one bordered row per field; stacked in cards up to 560px.
- Uneven card collections (Settings, Help) use the shared `masonry()` helper. Do not stretch cards with empty filler.
- **Long setup stacks** use `<details class="setup-panel">`, collapsed by default, each summary showing a title and a one-line status.
- A drawer summary's values that do not fit beside its title move to their own line; they are never cut off at the start.

## Elevation & Depth

Flat, layered by tone. Depth comes from the surface ramp and 1px edges, not from shadows. Bars, cards, tables and fields have no shadow. Only modals cast one (`0 24px 60px rgba(0,0,0,0.55)`), over an 82% dark scrim with a 4px blur.

## Shapes

Gently rounded and nested: an inner corner is smaller than the one around it. `--r-xs` for checkboxes and tags, `--r-sm` for small buttons, segments and rail items, `--r-md` for buttons, fields and nested panels, `--r-lg` for cards, tables and modals, `--r-pill` for pills and dots. New rules MUST use these tokens, not pixel values.

## Components

### Buttons

- **Neutral** (`.btn`): `--raised` fill and `--line2` edge. The default.
- **Main** (`.btn.accent`): the gradient. See the One Beam Rule.
- **Primary** (`.btn.primary`): solid `--acc-fill`, for the lead action of a card or notice that may not take the gradient.
- **Ghost** (`.btn.ghost`): no fill or edge, for dismissing.
- **Danger** (`.btn.danger`): solid, for destructive actions; ghost with red text inside tables. Never gradient.
- **Sizes:** `.small` 28px, default 34px, `.big` 40px (`--h-sm`, `--h-md`, `--h-lg`).
- **States:** hover shifts the tone; disabled is 45% opacity with a visible reason; keyboard focus MUST show an outline.
- No trailing `…` on a label. A button that goes to another tab ends with the `#i-go` icon. A button that opens a modal has no trailing icon.

### Selection

**The Tint and Edge Rule.** Every selected state is `--tint` with an `--acc` edge and normal text. It is never a gradient or solid fill.

- **Choice cards** (`.choice-card`, `.cov-card`): icon, name, muted sub-line. Used when options need a picture or a short explanation.
- **Segmented control** (`.seg-btn`): two or three short, self-explaining options.
- **Filter pills** (`.filter-pills` of `.pillb`): filtering a list, with a count.
- **Rows and lists:** a selected table row is tinted with a 3px `--acc` bar on its left; the inspector index marks the current section with a bottom edge.

### Tables

`.tbl` is a `--surface` box with a 1px edge: uppercase eyebrow headers, rows separated by `--line`, actions at the right. A row expands in place (`tr.ex`) to show its detail. On narrower windows optional columns hide, and at 760px and below rows wrap with the actions under the name instead of scrolling sideways.

### Inputs and fields

No unstyled browser chrome.

- **Text and select:** `--well`, `--edge` border; focus changes the edge to `--focus`.
- **Numbers:** native spinners are hidden and `<input type="number">` becomes `.num-stepper` (minus, value, plus). Use `data-no-stepper` only for huge pasted integers such as a raw sector count.
- **Checkboxes:** `appearance: none`, 18px, filled `--acc-fill` with the `--check` tick.
- **Sliders:** themed with `--acc`.

### Cards and notices

`.card` is `--surface` with a 1px edge and `--r-lg`, used on list screens and in Settings. Do not nest a card in a card. Raw output (`details.raw-box`) scrolls inside its box instead of growing the card. A **notice** (the userscript and L/R tile banners) is a `--raised` strip without edge or shadow: icon, bold title, one line of text, small buttons.

### Picker slots

Every "pick an asset, ISO or shader" control is a slot (`.lib-slot`): thumb or icon, name, muted sub-line, and a `Pick` or `Change` button. Never a fake `<select>` that opens a modal. The hidden native `<select>` stays the source of truth.

### Preview

Screens that preview a disc MUST share one stage: the same position, toolbar order and zoom and drag navigation. Functions a disc type does not support are hidden, or disabled with a reason. With the LED on, every preview has the same LED controls.

The preview follows the theme: in light, the disc, view tiles and stages are light too. Canvases MUST take their colours from the preview tokens (`pvTok()`) and `getDiscPalette()`, and repaint on the `holoburn-theme` event. Black-background artwork is made see-through on screen only (`screenArt()`), never in the encoder or the ISO. 2D Art instead draws the whole picture, paper for etched and ink for the rest, so photos stay positive. Saved thumbnails are baked dark, so their frames (`--canvas-bg`) stay dark.

### Help buttons

A `?` sits on one line with its label (`.label-row`, `.check-help-group`: `nowrap`) and highlights only on its own hover or focus.

## Do's and Don'ts

### Do:

- **Do** use the same control type, option labels and option order for a setting wherever it appears, including job tabs, Settings and modals.
- **Do** show why something is disabled, in visible muted text next to it. A `title` alone is not enough.
- **Do** meet **WCAG 2.2 AA**: text contrast 4.5:1 (3:1 for large text), keyboard access, visible focus, reduced motion, and 24×24 px minimum targets.
- **Do** label a simulated preview as a simulation.
- **Do** use the CSS variables, so both themes and all four schemes follow.

### Don't:

- **Don't** put two gradient buttons on one screen, or fill a selected option with the gradient.
- **Don't** write `outline: none` without a visible focus replacement.
- **Don't** hard-code a colour, radius or spacing value that a token covers.
- **Don't** carry the website's display type, foil or decorative animation into the app.

## Conventions

- **Capitalisation:** one convention everywhere, including strings built in JavaScript.
  - **Title Case** (lowercase a/an/the/and/or/to/in/on/of/for/with/from/by unless first) for buttons, tab labels, card titles, modal and confirm titles, segmented options, menu options that act as commands, eyebrows, short field and checkbox labels (about five words or fewer) and Help topic titles.
  - **Sentence case** for hints, descriptions, placeholders, toasts, status and error messages, Help and confirmation body text, and long explanatory labels.
  - Product and format names keep their spelling: HoloBurn, MCP, BD-R, DVD-R, `.holoburn`, Claude Code, Antigravity (agy), Sketchfab, CIE 1931. Parenthetical hints stay lowercase, as in "In-Place (0 extra disk)".
  - Body text that names a button uses its exact label.
- **Code in headings and labels:** inline `<code>` inside headings, labels and eyebrows renders without a chip.

## Safety and Confirmations

- Burning an ISO, or regenerating `random.iso` when one exists, MUST require explicit confirmation.
- Cancelling an active burn MUST show a high-severity warning that the disc will be permanently ruined.

## Known Gaps

Accessibility pass on 2026-12-15 (read from the code, not tested with a screen reader).

**Checked and fine:**

- **Contrast:** every text token (`--text`, `--soft`, `--muted`, `--ok`, `--warn`, `--bad`) is at least 4.5:1 on every surface in both themes, `--edge` is at least 3:1 on surfaces and fields, `--acc-text` is at least 4.5:1 on surfaces and on `--tint` in all four schemes, and `--on-acc` and `--on-grad` are at least 4.5:1 on their fills. Fixed in that pass: the canvas label colour `--ink2` (3.1:1 in light, 4.1:1 in dark), the light-theme axis tags in the crop view, and the dirty **Save** button, which used fixed white text on the Plasma and Lagoon fills.
- **Keyboard:** every control is a button, link, field or an element with `role="button"` and `tabindex="0"` plus Enter and Space handling. Fixed in that pass: the help diagram thumbnails and the outcome rows in the library detail were click-only, and the image lightbox had no dialog role. Dialogs move focus in, keep Tab inside and give focus back on close (`initModalFocus`).
- **Target sizes (2.5.8):** controls are at least 24x24 px. Fixed in that pass: the field reset button (20 px), the tag remove button, the duplicate-name hint and the crop mode switch (22 px). The `?` help marks are 17 px with a 27 px hit area.

**Still open:**

- **Token drift:** about 190 paddings, margins and gaps are off the 4 px grid (mostly 10 px, 6 px, 14 px, and 3, 5, 7, 9, 11 px that make up for a 1 px border). They are left alone because each one was tuned by eye.
- **Canvas text sizes are fixed** and do not follow the browser font size: the disc and view previews (10 to 12 px, including the zoom and view labels), the mixtape layout (8.5 to 10.5 px), the angle fan (SVG `font-size="9"`) and the burn-area labels (minimum 9 px). The 8.5 px centre label of the mixtape disc is the smallest.
- **Checkboxes** are 18 px; the label around them is the larger target, so a bare checkbox with no label would be too small.
- **Mouse-only shortcuts that have a keyboard route elsewhere:** the angle fan dots (use the tilt sliders), double-click on a tag chip (use Backspace in the field or the remove button, which is skipped by Tab), clicking a table row to open it (use the name button), clicking a toast (the burn request toast has the **burn requests** button in the rail).
- **Toasts** disappear by themselves: after about 3 seconds, 8 for a warning or an error, up to 15 for a long text, and not while the pointer is on them. Errors that matter should also go to the console or be written in the page.
