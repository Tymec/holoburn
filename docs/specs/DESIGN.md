---
name: HoloBurn
description: The design system of the HoloBurn app, a neutral optics bench where colour comes from the disc and one main action.
colors:
  bench-black: "#0b0d14"
  bench-surface: "#131724"
  bench-raised: "#1a2033"
  bench-elevated: "#202840"
  input-well: "#0d101b"
  edge: "#262e47"
  text: "#e8ecf8"
  text-soft: "#cbd5e1"
  muted: "#8f9bb8"
  on-accent: "#090b12"
  primary: "#4f7cff"
  accent-cyan: "#38bdf8"
  accent-indigo: "#818cf8"
  accent-pink: "#f472b6"
  accent-text: "#a5b4fc"
  accent-tint: "#282f4f"
  gradient-start: "#22d3ee"
  danger: "#ef4444"
  ok: "#22c55e"
  warn: "#f59e0b"
  light-bg: "#f3f6fb"
  light-surface: "#ffffff"
  light-raised: "#f1f5f9"
  light-edge: "#d4dce9"
  light-text: "#0f172a"
  light-muted: "#5b6982"
  light-accent-text: "#4338ca"
typography:
  title:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Segoe UI\", Roboto, Inter, sans-serif"
    fontSize: "1.02rem"
    fontWeight: 700
  section:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "0.9rem"
    fontWeight: 600
    lineHeight: 1.35
  control:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "0.87rem"
    fontWeight: 400
    lineHeight: 1.25
  button:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "0.85rem"
    fontWeight: 600
    lineHeight: 1
  label:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "0.82rem"
    fontWeight: 400
    lineHeight: 1.48
  small:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "0.78rem"
    fontWeight: 600
  eyebrow:
    fontFamily: "{typography.title.fontFamily}"
    fontSize: "0.71rem"
    fontWeight: 700
    letterSpacing: "0.07em"
  mono:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
rounded:
  xs: "5px"
  sm: "7px"
  control: "9px"
  panel: "11px"
  card: "14px"
  pill: "999px"
spacing:
  "1": "4px"
  "2": "8px"
  "3": "12px"
  "4": "16px"
  "5": "20px"
components:
  button-main:
    backgroundColor: "{colors.accent-indigo}"
    textColor: "{colors.on-accent}"
    typography: "{typography.button}"
    rounded: "{rounded.control}"
    height: "42px"
    padding: "0 20px"
  button-secondary:
    backgroundColor: "{colors.bench-raised}"
    textColor: "{colors.text}"
    typography: "{typography.button}"
    rounded: "{rounded.control}"
    height: "36px"
    padding: "0 14px"
  button-small:
    typography: "{typography.small}"
    height: "30px"
    padding: "0 11px"
  button-danger:
    backgroundColor: "{colors.danger}"
    rounded: "{rounded.control}"
    height: "36px"
  input:
    backgroundColor: "{colors.input-well}"
    textColor: "{colors.text}"
    typography: "{typography.control}"
    rounded: "{rounded.control}"
    height: "38px"
    padding: "0 10px"
  card:
    backgroundColor: "{colors.bench-surface}"
    rounded: "{rounded.card}"
    padding: "18px 20px"
  choice-card:
    backgroundColor: "{colors.bench-raised}"
    textColor: "{colors.text-soft}"
    rounded: "{rounded.panel}"
    padding: "8px 6px"
  choice-card-selected:
    backgroundColor: "{colors.accent-tint}"
    textColor: "{colors.text}"
  tab:
    textColor: "{colors.muted}"
    rounded: "{rounded.sm}"
    height: "30px"
    padding: "0 10px"
  slot:
    backgroundColor: "{colors.bench-raised}"
    rounded: "{rounded.control}"
    padding: "5px 8px"
---

# Design System: HoloBurn

This is the design spec for the app (`app/static/`). It covers every screen, both themes and all colour schemes. The website, holoburn.com, shares the identity described in [`PRODUCT.md`](PRODUCT.md) but keeps its own expressive layer.

- **MUST / MUST NOT** are hard rules. **SHOULD** is the default; deviate only with a stated reason in the PR.
- Tokens live in `app/static/style.css`. If code and spec disagree, fix the code or update this spec in the same change. Places where the code is known to disagree are listed under Known Gaps and are not precedent.
- **Acceptance:** a UI change is done after it has been viewed in a browser at about 1080 px (portrait monitor) and 1920 px, in dark and light themes, with the drawers it touches expanded.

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

A cool neutral ramp, one spectrum gradient taken from the light off a disc, and three status colours.

### Primary

- **Disc Spectrum** (`--accent-grad`, cyan `#22d3ee` through indigo `#818cf8` to pink `#f472b6`): the main action on a screen, the logo and progress fill.
- **Bench Blue** (`--primary`, `#4f7cff`): checked checkboxes.

### Secondary

- **Selection Indigo** (`--accent2`, `--accent-soft`, `--accent-border`, `--accent-text`): selected, focused and linked states, and slider fill.

### Neutral

- **Surfaces**, from back to front: `--bg`, `--surface` (cards), `--surface2` (nested controls and panels), `--surface-elevated` (active tab), `--input-bg` (wells).
- **Edges:** `--border`, `--border-subtle`.
- **Text:** `--text`, `--text-soft`, `--muted` (labels and hints).
- **Status:** `--danger`, `--ok`, `--warn`, each with a `-soft` fill.

### Themes and schemes

`data-theme` is `dark` (default) or `light`. The disc canvas and the console stay dark in both. `data-scheme` is `cyber` (default, shown above), `azo` (blue to violet), `emerald` (green to cyan) or `amber` (amber to rose). A scheme changes only the accent tokens, never surfaces or status colours.

### Named Rules

**The One Beam Rule.** A screen has at most one gradient action: the thing it exists to do (Generate, Burn, Save). A modal counts as its own screen. Actions repeated in a list, and everything else, are neutral.

**The Interactive Colour Rule.** Accent colour marks only actions and interactive state. It MUST NOT colour static text.

## Typography

**Body Font:** the system sans (`--font-sans`). **Mono Font:** the system monospace (`--font-mono`), for code, paths, raw logs and the console.

Small, plain and even. No display face: hierarchy comes from weight and muted colour.

### Hierarchy

- **Title** (700, 1.02rem): card headings (`h2`).
- **Section** (600, 0.9rem, `.section-sub`): sub-sections inside a card.
- **Control** (400, 0.87rem): input and select text.
- **Button** (600, 0.85rem).
- **Label** (400, 0.82rem, `--muted`): field labels and hints.
- **Small** (600, 0.78rem): small buttons and segmented options.
- **Eyebrow** (700, 0.71rem, uppercase, 0.07em, `.lib-section-eyebrow`): group names.

New text MUST use one of these sizes. A card has two levels of inner heading only: `.section-sub` and `.lib-section-eyebrow`.

## Layout

A header with status pills, a tab bar in three groups (Workspace, Create, Disc), one working area and a console drawer pinned to the bottom. Generator screens are two columns: the form card on the left and the preview card on the right.

- Spacing follows the 4px grid (`--space-1` to `--space-5`).
- **One vertical rhythm in `form.card`:** it is a flex column, so margins do not collapse. Stacked blocks use `--space-3` and MUST NOT add their own top and bottom margins. `.actions` footers sit under a subtle top edge with `--space-4`.
- **One height per action bar:** every button in `.actions` is `--btn-h-lg`. Secondary actions come before the main one.
- **Field rows:** in `.form-grid` (2 to 5 columns) every field is label-on-top, labels stay on one line, items align to the end and controls share `--ctrl-h`. A checkbox in a row is wrapped as a field with an empty label slot.
- **Tabs do not shift:** `.tab` has a fixed height and count badges fit inside it.
- **Uneven card collections** (Settings, Help, ISO list) use the shared `masonry()` helper. Do not stretch cards with empty filler or pin footers across a gap.
- **Long setup stacks** (3 or more optional panels) use `<details class="setup-panel">`, collapsed by default, each summary showing a title and a one-line status, with Expand All / Collapse All in the eyebrow row.

## Elevation & Depth

Flat, layered by tone. Depth comes from the surface ramp and 1px edges, not from shadows. Cards, panels and inputs have no shadow.

### Shadow Vocabulary

- **Selected ring** (`0 0 0 1px var(--accent-border)`): selected choice and coverage cards.
- **Overlay** (`0 24px 60px rgba(0,0,0,0.55)`): modals, over an 82% dark scrim with a 4px blur.
- **Status glow** (`0 0 8px` of the status colour): status dots only.

## Shapes

Gently rounded and nested: an inner corner is smaller than the one around it. `--radius-xs` for checkboxes and tags, `--radius-sm` for tabs and segments, `--radius-control` for inputs and buttons, `--radius-panel` for nested panels and choice cards, `--radius-card` for cards and modals, `--radius-pill` for pills, chips and dots. New rules MUST use these tokens, not pixel values.

## Components

### Buttons

Compact and firm.

- **Main** (`.btn.accent.big`): Disc Spectrum fill, dark text, 700. See the One Beam Rule.
- **Secondary** (`.btn.secondary`): `--surface2` fill and 1px edge. The default for every other action.
- **Danger** (`.btn.danger`): solid, for destructive actions. Never gradient.
- **Sizes:** `--btn-h-sm` (30px), `--btn-h-md` (36px), `--btn-h-lg` (42px).
- **States:** hover dims slightly; disabled is 45% opacity with a visible reason; keyboard focus MUST show an outline.
- No trailing `…` on a label. A button that goes to another tab ends with the `#i-go` icon. A button that opens a modal has no trailing icon.

### Selection (choice cards, segments, tabs, filter pills)

**The Tint and Ring Rule.** Every selected state is a soft accent tint with an accent edge and normal text. It is never a gradient fill.

- **Choice cards** (`.choice-card`, `.cov-card`): icon, name, muted sub-line. Used when options need a picture or a short explanation.
- **Segmented control** (`.seg-btn`): two or three short, self-explaining options.
- **Tabs** (`.tab`): tinted `--surface-elevated` when active.
- **Filter pills** (`.pill`): filtering a list.

### Inputs and fields

No unstyled browser chrome.

- **Text and select:** `--input-bg`, 1px edge, `--ctrl-h`; focus changes the edge to `--accent2`.
- **Numbers:** native spinners are hidden and `<input type="number">` becomes `.num-stepper` (minus, value, plus). Use `data-no-stepper` only for huge pasted integers such as a raw sector count.
- **Checkboxes:** `appearance: none`, 16px, filled `--primary` with a white check.
- **Sliders:** themed with `--accent2`.

### Cards and containers

`.card` is `--surface` with a 1px edge and `--radius-card`. Panels nested in a card use `--surface2` and `--radius-panel`. Do not nest a card in a card. Grids of cards align to the top (`align-items: start`), and raw output (`details.raw-box`) scrolls inside 210px instead of growing the card.

### Picker slots

Every "pick an asset, ISO or shader" control is a slot (`.lib-slot`): thumb or icon, name, muted sub-line, and a `Pick` or `Change` button. Never a fake `<select>` that opens a modal. The hidden native `<select>` stays the source of truth.

### Preview

Screens that preview a disc MUST share one preview panel: the same position, header, toolbar order and zoom and drag navigation. Functions a disc type does not support are hidden, or disabled with a reason.

### Help buttons

A `?` sits on one line with its label (`.label-row`, `.check-help-group`: `nowrap`) and highlights only on its own hover or focus.

## Do's and Don'ts

### Do:

- **Do** use the same control type, option labels and option order for a setting wherever it appears, including job tabs, Settings and modals.
- **Do** show why something is disabled, in visible muted text next to it. A `title` alone is not enough.
- **Do** meet **WCAG 2.2 AA**: text contrast 4.5:1 (3:1 for large text), keyboard access, visible focus, and 24×24 px minimum targets.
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

Found on 2026-12-14. Screen contrast, keyboard use and target sizes have not been fully audited.

- **Two main-action styles:** 2D Art uses solid `.btn.primary`; other generators use `.btn.accent`.
- **Extra gradient buttons:** `Pick`, `Change`, the Sketchfab banner and others break the One Beam Rule.
- **Gradient selection:** `.seg-btn.active`, `.pill.active` and `.pill-btn.active` break the Tint and Ring Rule.
- **Same setting, different control:** Settings shows dropdowns where job tabs show cards (M8.9); Zoetrope shading is loose controls (M8.6).
- **Preview:** the LED Angle and LED Height sliders are on Hologram only; elsewhere the light moves with Shift+drag.
- **Contrast below AA:** white on `--primary` (3.7:1 cyber, 3.8 emerald, 3.2 amber, 4.47 azo); white on dark-theme `--danger` (3.76); light-theme `--ok` and `--warn` as text (about 3.2); dark text on the azo gradient's middle stop (4.4). Input edges are faint (about 1.3:1).
- **Focus and motion:** several rules remove the outline, some leaving only an edge colour change; the app stylesheet has no `prefers-reduced-motion` rule.
- **Token drift:** 39 font sizes; radii of 6, 8 and 10px outside the scale; gaps of 5, 6 and 10px off the grid; some hard-coded colours.
