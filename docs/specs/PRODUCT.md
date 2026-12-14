# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

People who self-host HoloBurn. They are technical enough to start a Docker container and expect to do so, but they are not necessarily disc or optics experts. They come to turn a model, picture or animation into a disc, and many come back to calibrate, tune and burn more.

## Product Purpose

HoloBurn turns 3D models, images and animations into disc images that show a hologram, tilt picture, zoetrope or 2D art on an ordinary recordable disc, and burns them. It succeeds when a user can make a good disc without being walked through it by someone else, and can still reach every control when they want to tune the result.

## Positioning

The picture is written as ordinary data by an ordinary DVD or Blu-ray burner onto a blank disc. It runs on the user's own machine and is used from a browser.

## Operating Context

- Used in a browser against a Docker container on the user's own machine or home server.
- A typical job: add an asset, choose a disc type, adjust, check the preview, build the ISO, burn it, then look at the disc under one small light.
- A burn uses up a physical blank and takes real time.
- Also driven by AI assistants over MCP and by the `holoburn` command. A real burn needs the user's approval.

## Capabilities and Constraints

- Disc types: 3D hologram, tilt, zoetrope, 2D art, and Mixtape (a picture on a disc that still holds files).
- Runs under Docker on x86-64 and ARM64. The aim is to run on Windows, macOS and Linux.
- Today burning from HoloBurn needs Linux. On Windows and macOS you design and build the image, then burn it with another program. Burning from those systems is a goal, planned for later and not shipped.
- The preview is a simulation, not a photo of a burned disc.
- Terms: "the app" is HoloBurn itself; "the website" or "site" is holoburn.com.

## Brand Commitments

- The name is "HoloBurn".
- The app's existing style is the starting point for the app. New ideas for it are welcome.
- The app does not take on the identity of holoburn.com. The website is a showcase.
- One identity: app and website share the name, neutral surfaces, accent, wording and icons, in two registers. The app is still and dense. The website is expressive and animated.
- The website has a header switch, beside the dark and light one, between the expressive version and a static one with still pictures. It follows the system's reduced-motion setting until the visitor picks, then keeps the pick.

## Evidence on Hand

- Simulated disc renders and app screenshots in `docs/assets/`, and site media in `docs/site/img/`.
- One drive is confirmed to work (see `docs/drives.toml`). No BD-R hologram has been confirmed.
- No testimonials or user numbers. Do not invent any.

## Product Principles

1. **Intuitive without dumbing down.** Make things easier by ordering and explaining them, not by removing functions.
2. **The same thing behaves the same everywhere.** A setting that appears on two screens uses the same control on both, and screens that do the same job share one component.
3. **Say why.** Anything unavailable states the reason where the user is looking.
4. **Protect the blank.** Nothing writes to a disc without the user clearly asking for it.
5. **Show what is real.** A simulation is labelled as one, and untested hardware is called untested.

## Accessibility & Inclusion

The app and the website aim for WCAG 2.2 AA. Neither has been audited against it yet. The website and README already serve still pictures to people who prefer reduced motion, and animation on the website should keep doing so.
