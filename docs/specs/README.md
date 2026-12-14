# Specs

The specs are the contract for how HoloBurn behaves and looks. The code implements them, and reviews check changes against them. When a change alters behaviour that a spec covers, update the spec in the same PR.

| Spec | Covers |
|---|---|
| [`PRODUCT.md`](PRODUCT.md) | Who HoloBurn is for, what it does, brand commitments and design principles (also linked from the repository root) |
| [`ui-style.md`](ui-style.md) | Design tokens, form controls, layout and spacing, component conventions, and burn-safety confirmations |
| [`assistants.md`](assistants.md) | Assistant/script keys, the `/mcp` endpoint and its tools, burn gating, and the Activity log |

The product roadmap is tracked separately. Hardware notes are in [`../drives.toml`](../drives.toml).
