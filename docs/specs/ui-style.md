# Spec: UI Style & Components

| | |
|---|---|
| **Status** | Active |
| **Scope** | Every screen in `app/static/` (`index.html`, `app.js`, `style.css`), both themes, all colour schemes |
| **Owner** | Repository maintainer |
| **Last revised** | 2026-12-14 |

## 0. How to read this spec
- **MUST / MUST NOT** are hard rules. A change that breaks one is a bug, even if it "looks fine".
- **SHOULD** marks the default. Deviate only with a stated reason in the PR.
- Rules are referenced by section number (e.g. "UI §5 Picker slots") in reviews and commits.
- **Acceptance:** a UI change is done only after it has been viewed in a browser at **~1080 px** (portrait monitor) and **~1920 px**, in **dark and light** themes, with any drawers it touches expanded.
- UI changes MUST meet **WCAG 2.2 AA**, including text contrast (4.5:1, or 3:1 for large text), keyboard access, visible focus and 24×24 px minimum targets. Existing screens have not been audited yet.
- Tokens and components named here live in `app/static/style.css`. If code and spec disagree, fix the code or update this spec in the same change; never leave them out of sync.

## 1. Design Tokens (`:root` in `app/static/style.css`)

### Spacing Scale (4px grid)
- `--space-1: 4px` — tight inline gaps (badge padding, icon gaps)
- `--space-2: 8px` — compact control/row gaps
- `--space-3: 12px` — standard vertical & grid rhythm between stacked panels, form grids, and cards
- `--space-4: 16px` — section dividers, card footer separation, modal padding
- `--space-5: 20px` — page/panel gutters

### Control & Button Heights
- `--ctrl-h: 38px` — standard height for text inputs, selects, custom number steppers, and inline pickers
- `--btn-h-sm: 30px` — compact inline/header/toolbar buttons (`.btn.small`, `.btn.btn-sm`)
- `--btn-h-md: 36px` — standard buttons (`.btn`)
- `--btn-h-lg: 42px` — primary footer & CTA buttons (`.btn.big`, and ALL buttons inside `.actions`)

### Radii
- `--radius-xs: 5px` — checkboxes, tiny tags
- `--radius-sm: 7px` — tabs, segmented buttons, small badges
- `--radius-control: 9px` — inputs, selects, buttons, attach bars
- `--radius-panel: 11px` — nested panels, accordions, drawers
- `--radius-card: 14px` — top-level cards & modals
- `--radius-pill: 999px` — pills, chips, status dots

### Surfaces & Themes
- **Surfaces:** `--bg`, `--surface`, `--surface2`, `--surface-elevated`, `--input-bg`
- **Typography:** `--font-sans`, `--font-mono`; card headings `h2` at `1.02rem`, `h3` at `0.92rem`, hints `0.83rem` (`--muted`).
- **Themes:** `data-theme="dark"` (default) and `data-theme="light"`.
- **Color Schemes:** `data-scheme="cyber"` (default cyan/magenta), `"azo"` (deep indigo/violet), `"emerald"` (laser green/teal), `"amber"` (gold/orange).

## 2. Custom Form Controls (Zero Unstyled Browser Chrome)
- **Number Inputs:** Native browser spin arrows are hidden globally (`appearance: textfield`). Standalone `<input type="number">` controls are automatically enhanced into `.num-stepper` (`−` / value / `+`) sharing `--ctrl-h` (`38px`), `--input-bg`, and `--border`. Use `data-no-stepper` only for huge pasted integers (e.g. raw sector count).
- **Checkboxes:** Styled globally with `appearance: none` (`16×16px`, `--radius-xs`, `--input-bg`, `--border`, filled `--primary` + crisp white checkmark when checked). Never fall back to bright white browser-native checkboxes.
- **Sliders:** Custom dark track + themed fill + bordered thumb across all panels.

## 3. Layout, Spacing & Alignment Rules
- **Single Vertical Rhythm in `form.card`:** Because `form.card` is a flex column (where vertical margins do NOT collapse), direct child panels (`.preset-drawer-wrap`, `.tiling-panel`, `.inline-drawer`, `.mixtape-attach-bar`, `.distance-bar`, `.form-grid`) must NOT stack conflicting top+bottom margins. Every stacked block uses a uniform `var(--space-3)` (`12px`) rhythm; `.actions` footers sit below a subtle top border with `var(--space-4)` (`16px`) separation.
- **Uniform Action Footers (`.actions`):** Every button in an `.actions` footer shares the exact same height (`var(--btn-h-lg)` = `42px`), baseline, and visual hierarchy (`secondary` vs `primary`/`accent`). Never mix 2–3 different button heights in the same action bar.
- **Zero-Shift Navigation Tabs:** `.tab` has a fixed `height: 30px` (`box-sizing: border-box`), and `.nav-pill-badge` (`height: 16px`) fits strictly inside it so toggling Mixtape or updating counts never shifts the tab bar height.
- **No wrapping `?` help buttons:** `.label-row` and `.check-help-group` are `inline-flex; align-items: center; gap: 6px; flex-wrap: nowrap;`. The `?` button has `flex-shrink: 0` and only highlights on `.help-btn:hover` / `:focus-visible`.
- **Consistent form grids:** `.form-grid` (`2 cols`), `.cols-3`, `.cols-4`, `.cols-5`, `.cols-step5` align items to `end` so inputs, checkboxes, and buttons share a clean baseline.
- **Equal-height & non-shifting cards:** `.iso-grid` uses `align-items: start`; `<details class="raw-box">` constrains expanded height (`max-height: 210px; overflow: auto`).
- **Pills & Segmented Controls:** Active `.pill.active` uses `border-color: transparent` and `background-origin: border-box` to prevent edge artifacts.

## 4. Safety & Confirmation Rules
- **Physical Disc Writes:** Burning an ISO or regenerating `random.iso` when one exists requires explicit confirmation.
- **Burn Cancellation:** Cancelling an active burn displays a high-severity warning that cancelling will permanently void the physical DVD-R disc.

## 5. Component Conventions
- **One setting, one control:** a setting that appears in more than one place (job tabs, Settings, modals) MUST use the same control type, option labels and option order everywhere. If one tab shows it as cards, no other place shows it as a dropdown.
- **One preview:** screens that preview a disc MUST share one preview panel, in the same position, with the same zoom and drag navigation. Functions a disc type doesn't support are hidden or disabled with a reason.
- Existing breaks of these two rules are tracked in `BACKLOG.md` (M8.5, M8.6, M8.9) and are not precedent.
- **Headings inside a card (two levels only):**
  - `.section-sub` = sub-section heading: `0.9rem`, weight 600, `color: var(--text)`. Never accent or purple text.
  - `.lib-section-eyebrow` = group eyebrow: uppercase, `0.7rem`, letter-spaced, `--muted`. Examples: "Model Setup", "Stereo Setup".
  - Accent color is only for interactive state (active seg/card, focus, primary buttons, links). It is never used for static text.
- **Capitalisation:** one convention everywhere, including strings built in JS.
  - **Title Case** (lowercase a/an/the/and/or/to/in/on/of/for/with/from/by unless first) for: buttons, tab labels, card titles (`h2`), modal titles and confirm titles, segmented-control options, menu/select options that act as commands, `.lib-section-eyebrow` text, short field and checkbox labels (about five words or fewer), and Help topic titles.
  - **Sentence case** for: hints, descriptions, placeholders, toasts, status and error messages, Help topic body text, confirmation dialog body text, and long explanatory labels.
  - Product and format names keep their own spelling: HoloBurn, MCP, BD-R, DVD-R, `.holoburn`, Claude Code, Antigravity (agy), Sketchfab, CIE 1931. Parenthetical hints inside a label stay lowercase, e.g. "In-Place (0 extra disk)".
  - Body text that names a button uses the button's exact label, e.g. press "Test Connection".
- **Code in headings and labels:** inline `<code>` inside `h2`/`h3`/eyebrows/labels is rendered chip-less and tight (see the scoped rule in `style.css`), so "Default Burn Settings (/dev/sr0)" has no gaps.
- **Picker slots:** every "pick an asset / ISO / shader" control is a **slot card** (`.lib-slot`): a thumb or icon, a name, a muted sub-line, and a `Pick` / `Change` button.
  - Never a fake `<select>` with a chevron that opens a modal.
  - The hidden native `<select>` stays the source of truth.
- **Button labels:**
  - No trailing `…` on buttons, so "Configure", not "Configure…". `…` is allowed only in placeholders and progress text.
  - A button that **navigates to another tab** ends with the `#i-go` icon (arrow up-right, `.ico-go`).
  - A button that **opens a modal** has no trailing icon.
- **Disabled controls must say why:**
  - A disabled checkbox, button or seg shows a visible muted reason next to it or under it, e.g. "Needs a full-width SBS image".
  - A `title` alone is not enough.
- **Uneven card collections:** grids of cards with different heights use the shared `masonry()` helper (JS column packing that keeps reading order). Examples: Settings cards, Help topics, ISO list. Never stretch cards to equal height with empty filler, and never pin a footer with `margin-top:auto` across a big gap.
- **Long setup stacks:** a stack of 3+ optional setup panels uses `<details class="setup-panel">`, collapsed by default, with **Expand All / Collapse All** text buttons in the eyebrow row. Each summary shows the panel title plus a one-line status, e.g. "Cropped 98%" or "24/24 parts".
- **Field rows:** in any `.form-grid` row, every field is label-on-top. Labels use one line (`nowrap` + ellipsis) and sit on the same baseline, and controls share `--ctrl-h`. A checkbox in a field row is wrapped as a field with an empty label slot, so it aligns to the control row.
