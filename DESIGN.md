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

<!-- impeccable:design-map -->
Name: HoloBurn
Colors: neutral: bg #0b0d14; accent: acc #9a6bff; status: ok #22c55e; neutral: surface #131724; neutral: raised #1a2033; neutral: elev #232b45; neutral: well #0d101b; neutral: line #262e47 (+21 more in the sidecar)
Fonts: -apple-system (title); {typography.title.fontFamily} (section, body, small, eyebrow); ui-monospace (mono)
Type sizes: title 16px, section 14px, body 13px, small 12px, eyebrow 11px
Spacing: 1 4px, 2 8px, 3 12px, 4 16px, 5 20px, 6 24px
Radius: xs 4px, sm 6px, md 8px, lg 12px, pill 999px
North Star: "The Optics Bench"
Rules:
- The One Beam Rule. A screen has at most one gradient action: the thing it exists to do (Generate, Burn, Save).
- The Interactive Colour Rule. Accent colour marks only actions and interactive state.
- The Tint and Edge Rule. Every selected state is `--tint` with an `--acc` edge and normal text.
Don't:
- Don't put two gradient buttons on one screen, or fill a selected option with the gradient.
- Don't write `outline: none` without a visible focus replacement.
- Don't hard-code a colour, radius or spacing value that a token covers.
- Don't carry the website's display type, foil or decorative animation into the app.
Do:
- Do use the same control type, option labels and option order for a setting wherever it appears, including job tabs, Settings and modals.
- Do show why something is disabled, in visible muted text next to it.
- Do meet WCAG 2.2 AA: text contrast 4.5:1 (3:1 for large text), keyboard access, visible focus, reduced motion, and 24×24 px minimum targets.
- Do label a simulated preview as a simulation.
- Do use the CSS variables, so both themes and all four schemes follow.
Components (18): Buttons, Selection, Tables, Inputs and fields, Cards and notices, Picker slots, Preview, Help buttons, Neutral Button, Main Action, Primary Button, Danger Button, Text Input, Choice Card, Segmented Control, Filter Pill, Rail Item, Picker Slot
Map: app/static/
Map: PRODUCT.md
Map: app/static/style.css
Full: docs/specs/DESIGN.md (read a section when you need its detail)
