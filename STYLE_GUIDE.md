# HoloDisc Studio — UI/UX Style Guide

Single source of truth for layout, spacing, components, controls, and themes across all tabs.
Every new component MUST use these tokens and primitives — no ad-hoc pixel heights, random margins, or unstyled native browser controls.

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
