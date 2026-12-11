# HoloDisc Studio — UI/UX Style Guide

Single source of truth for layout, spacing, components, and themes across all tabs.

## 1. Design Tokens (`:root` in `app/static/style.css`)
- **Surfaces:** `--bg`, `--surface`, `--surface2`, `--surface-elevated`
- **Borders & Radii:** `--border`, `--radius-card: 14px`, `--radius-control: 9px`, `--radius-pill: 999px`
- **Typography:** `--font-sans`, `--font-mono`; card headings `h2` at `1.02rem`, `h3` at `0.92rem`, hints `0.83rem` (`--muted`).
- **Themes:** `data-theme="dark"` (default) and `data-theme="light"`.
- **Color Schemes:** `data-scheme="cyber"` (default cyan/magenta), `"azo"` (deep indigo/violet), `"emerald"` (laser green/teal), `"amber"` (gold/orange).

## 2. Layout & Alignment Rules
- **No wrapping `?` help buttons:** `.label-row` and `.check-help-group` are `inline-flex; align-items: center; gap: 6px; flex-wrap: nowrap;`. The `?` button has `flex-shrink: 0` and only highlights on `.help-btn:hover` / `:focus-visible` (never on parent label hover).
- **Consistent form grids:** `.form-grid` (`2 cols`), `.cols-3`, `.cols-4`, `.cols-5`, `.cols-step5` all align items to `end` so inputs, checkboxes, and action buttons share a clean baseline.
- **Equal-height & non-shifting cards:** `.iso-grid` uses `align-items: start`; `<details class="raw-box">` constrains expanded height (`max-height: 210px; overflow: auto`) so toggling never distorts sibling cards.
- **Pills & Segmented Controls:** Active `.pill.active` uses `border-color: transparent` and `background-origin: border-box` to prevent edge artifacts.

## 3. Safety & Confirmation Rules
- **Physical Disc Writes:** Burning an ISO or regenerating `random.iso` when one exists requires explicit confirmation.
- **Burn Cancellation:** Cancelling an active burn displays a high-severity warning that cancelling will permanently void the physical DVD-R disc.
