# Specs

The specs are the contract for how HoloBurn behaves and looks. The code implements them, and reviews check changes against them. When a change alters behaviour that a spec covers, update the spec in the same PR.

| Spec | Covers |
|---|---|
| [`PRODUCT.md`](PRODUCT.md) | Who HoloBurn is for, what it does, brand commitments and design principles (the short map of it is [`DESIGN.md`](../../DESIGN.md) in the repository root; change both together) |
| [`DESIGN.md`](DESIGN.md) | The app's design system: tokens, layout, components, conventions, burn-safety confirmations and known gaps (the short map of it is [`DESIGN.md`](../../DESIGN.md) in the repository root; change both together) |
| [`assistants.md`](assistants.md) | Assistant/script keys, the `/mcp` endpoint and its tools, burn gating, and the Activity log |
| [`full-parallax.md`](full-parallax.md) | Experimental full-parallax encoder (design, simulator results, staged burn plan); not built yet |
| [`bdr-carriers.md`](bdr-carriers.md) | BD-R byte patterns for several views: computed angles, the limit of three, and the test disc that must confirm them; not tested on a disc yet |
| [`native-desktop.md`](native-desktop.md) | Research: what stops HoloBurn running natively on Windows and macOS without Docker, how it could burn, packaging, options and a staged plan; not built yet |
| [`mock-drive.md`](mock-drive.md) | Mock drive (`HOLOBURN_MOCK=1`), seed scenarios, fake assets, laser-off test burns, Drive Setup wizard and the bug-bash guide; not built yet |
| [`dvd-player-mixtape.md`](dvd-player-mixtape.md) | A Mixtape that also plays in a DVD player: sector map, UDF bridge, formats, sizes; backend core built, no UI yet |
| [`photo-check.md`](photo-check.md) | Measuring the twist of a burned Blu-ray picture from photos and correcting the preset; measuring core and script built, no app or assistant part yet |
| [`native-playback.md`](native-playback.md) | Discs that also play in a normal player: a movie on Blu-ray or DVD, an audio CD with a picture, PC games as folders; build order and what must be tested in a real player; not built yet |
| [`hidden-mixtape.md`](hidden-mixtape.md) | Research: a picture that runs through the Mixtape's files (thin file rings between picture turns), a data ring at any radius, the cost, and a test disc; not built yet |

The product roadmap is tracked separately. Hardware notes are in [`../drives.toml`](../drives.toml).
