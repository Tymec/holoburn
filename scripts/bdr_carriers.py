#!/usr/bin/env python3
"""Which repeated byte patterns make a usable grating on a BD-R, and at which period.

It runs a pattern through the channel path of app/bluray.py (3 BIS bytes in every 152, DC control, 1-7PP, NRZI) and
looks at the spectrum of the marks. Everything here is computed; no disc was measured. See docs/specs/bdr-carriers.md.

    python scripts/bdr_carriers.py                 # the patterns the app knows, and how well three views separate
    python scripts/bdr_carriers.py 34 4892         # these patterns
    python scripts/bdr_carriers.py --pictures DIR  # the three tilt pictures of the BD-R view test disc
    python scripts/bdr_carriers.py --search 1      # the best byte for each period (2: byte pairs, about half an hour)
"""

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import bluray

T_UM = bluray.CHANNEL_BIT_LENGTH_NM / 1000.0
NEAR = 0.06  # power within 6 % of the strongest period counts as that grating


def frame_levels(pattern, frames=12, seed=1):
    """Pit/land levels of whole recording frames (without the sync), one row per frame. The BIS bytes are random:
    the drive makes them, so no image can choose them."""
    rng = np.random.default_rng(seed)
    tile = list(bluray.repeat_bytes(pattern, bluray.LDC_COLUMNS))
    rows = []
    for _ in range(frames):
        data = []
        for start in range(0, 152, 38):
            data += tile[start : start + 38]
            if start < 114:
                data.append(int(rng.integers(256)))
        bits, _ = bluray.insert_dc_control(bluray.bytes_to_bits(data))
        channel = bluray.modulate_17pp(bits)
        run = bluray.check_rll17(channel)
        if not run["ok"]:
            raise SystemExit(f"{bytes(pattern).hex()}: marks outside 2T-8T: {run}")
        rows.append(bluray.synthesize_waveform(channel)["levels"])
    return np.array(rows) * 2.0 - 1.0


def spectrum(levels):
    """Frequencies (1/um) and the share of the mark power at each."""
    n = levels.shape[1]
    power = (np.abs(np.fft.rfft(levels, axis=1)) ** 2).mean(0) / n**2
    power[1:] *= 2
    return np.arange(power.size) / (n * T_UM), power


def main_grating(pattern, frames=12):
    """(period in um, share of the mark power in it) of a pattern's strongest grating."""
    f, p = spectrum(frame_levels(pattern, frames))
    total, moment = np.concatenate([[0], np.cumsum(p)]), np.concatenate([[0], np.cumsum(f * p)])
    lo, hi = np.searchsorted(f, f * (1 - NEAR)), np.searchsorted(f, f * (1 + NEAR), side="right")
    share = np.where(f > 0.5, total[hi] - total[lo], 0.0)  # past 2 um there is only the slow drift
    best = int(share.argmax())
    return float(share[best] / (moment[hi[best]] - moment[lo[best]])), float(share[best])


def brightness(f, p, s):
    """What an eye sees at path s = sin(light) + sin(eye): the period d sends the wavelength s * d there."""
    f, p = f[1:], p[1:]
    nm = 1000.0 * s / f
    seen = np.where((nm > 400) & (nm < 700), np.vectorize(bluray._cie_y)(nm), 0.0)
    return float((seen * p * s / f**2).sum())


def crosstalk(patterns, frames=12):
    """For each pattern the path where it is brightest, and there the brightness of every pattern next to its own."""
    spectra = [spectrum(frame_levels(p, frames)) for p in patterns]
    paths = np.linspace(0.4, 1.4, 101)
    seen = np.array([[brightness(f, p, s) for s in paths] for f, p in spectra])
    best = seen.argmax(1)
    return paths[best], seen[:, best].T / seen.max(1)[:, None]


def write_pictures(folder):
    """Three 120 mm pictures for the Tilt tab. Upper half: the digits 1, 2 and 3 on one spot. Lower half: one band
    per picture, picture 1 nearest the hub. What to look for is in docs/specs/bdr-carriers.md."""
    from PIL import Image, ImageDraw, ImageFont

    size = 1024  # the tilt builder's own limit
    mm, hub = size / 120.0, size / 2.0
    font = ImageFont.load_default(size=int(36 * mm))
    folder.mkdir(parents=True, exist_ok=True)
    for n in (1, 2, 3):
        im = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(im)
        draw.text((hub, hub - 41 * mm), str(n), fill=255, font=font, anchor="mm")
        inner = 19 + 9 * n  # 28-35, 37-44 and 46-53 mm from the hub
        outer = (inner + 7) * mm
        draw.arc((hub - outer, hub - outer, hub + outer, hub + outer), 60, 120, fill=255, width=round(7 * mm))
        im.save(folder / f"bdr-view-test-{n}.png")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("patterns", nargs="*", help="hex bytes, such as 34 or 4892")
    ap.add_argument("--search", type=int, choices=(1, 2))
    ap.add_argument("--pictures", type=Path, metavar="DIR")
    args = ap.parse_args()
    if args.pictures:
        write_pictures(args.pictures)
        return
    if args.search:
        found: dict[float, list] = {}
        for value in range(256**args.search):
            pat = value.to_bytes(args.search, "big")
            period, share = main_grating(pat, frames=2)
            found.setdefault(round(period / T_UM), []).append((share, pat.hex(), period))
        for period_t in sorted(found):
            print(f"{period_t:3d}T  " + "  ".join(f"{h} {d:.3f} um {s:.0%}" for s, h, d in sorted(found[period_t])[:-4:-1]))
        return
    pats = [bytes.fromhex(p) for p in args.patterns] or [bytes(p.bytes) for p in bluray.PRESET_PATTERN_MAP.values()]
    print("pattern      period um  share  first order at 550 nm")
    for pat in pats:
        period, share = main_grating(pat)
        deg = f"{np.degrees(np.arcsin(0.55 / period)):.0f} deg" if period > 0.55 else "none leaves the disc"
        print(f"{pat.hex():12s} {period:8.3f} {share:6.0%}  {deg}")
    if not args.patterns:
        ids = bluray.BDR_VIEW_CARRIERS
        paths, table = crosstalk([bluray.PRESET_PATTERN_MAP[i].bytes for i in ids])
        print("\nBrightness of each carrier where one of them is brightest (1.00 = its own view)")
        for i, s, row in zip(ids, paths, table):
            print(f"  at {i:5s} (path {s:.2f}): " + "  ".join(f"{j} {v:.2f}" for j, v in zip(ids, row)))


if __name__ == "__main__":
    main()
