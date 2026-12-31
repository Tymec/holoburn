#!/usr/bin/env python3
"""Check a burned flat picture with a photo: how far it is twisted, and which preset numbers would put it right.

    python3 scripts/photo_check.py --map My-disc-map.png --preset my-preset.json photo1.jpg [photo2.jpg ...]

The photos show the burned side of one disc, sharp and with as much of the picture lit as possible; a frame of a video is
fine. The map is the layout picture HoloBurn made next to the image (<name>-map.png). --preset is the Blu-ray preset the
disc was burned with: a preset file, or the id of a built-in one. If the disc is not found, give five or more points on
its rim, in pixels of the photo: --rim "x,y x,y x,y x,y x,y" (and --hub x,y, the middle of the hole). With several photos
repeat --rim and --hub once per photo, "-" for one that needs no help.

It writes an overlay picture and prints the numbers. It never saves or changes a preset. Exit code: 0 measured, 1 cannot
tell, 2 wrong use.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import cv2  # noqa: E402

import bluray  # noqa: E402
import disc_photo  # noqa: E402


def load_preset(name: str) -> dict[str, Any]:
    """The geometry of a preset file or built-in id. The app's loader falls back to the standard disc for one it cannot
    read, which would give a wrong correction here, so that is refused first."""
    if name.strip().lower() in bluray.BUILTIN_BDR_PRESET_MAP:
        return bluray.load_bdr_preset_geometry(name)
    path = Path(name)
    if not path.is_file():
        raise disc_photo.PhotoError(f"No preset file {name}, and no built-in Blu-ray preset of that name.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        float(data["innerRadiusMm"])
        float(data["trackPitchUm"] if data.get("trackPitchUm") is not None else data["outerRadiusMm"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise disc_photo.PhotoError(f"{name} is not a flat Blu-ray preset (innerRadiusMm, trackPitchUm or outerRadiusMm).") from exc
    if path.suffix != ".json" or path.stem.startswith(".") or path.stem.lower() in bluray._builtin_preset_ids():
        raise disc_photo.PhotoError(f"{name}: the file needs a name of its own ending in .json, not that of a built-in preset.")
    return bluray.load_bdr_preset_geometry(path.stem, path.resolve().parent)


def read_image(path: str) -> Any:
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        raise disc_photo.PhotoError(f"Cannot read the picture {path}.")
    return img


def _points(text: str) -> list[tuple[float, float]]:
    try:
        return [(float(x), float(y)) for x, y in (p.split(",") for p in text.split())]
    except ValueError as exc:
        raise disc_photo.PhotoError(f'Points are written "x,y x,y": {text!r}') from exc


def _hints(given: list[str], photos: int, option: str) -> list[Optional[list[tuple[float, float]]]]:
    if given and len(given) != photos:
        raise disc_photo.PhotoError(f'Give {option} once per photo ("-" for one that needs no help).')
    return [None if g.strip() == "-" else _points(g) for g in given] or [None] * photos


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Measure the twist of a burned Blu-ray picture from photos.")
    ap.add_argument("photos", nargs="+", help="photos of the burned side of one disc")
    ap.add_argument("--map", required=True, help="the layout picture <name>-map.png of the burned image")
    ap.add_argument("--preset", required=True, help="the preset it was burned with: a .json file or a built-in id")
    ap.add_argument("--rim", action="append", default=[], help='five or more points on the rim, "x,y x,y ..."')
    ap.add_argument("--hub", action="append", default=[], help="the middle of the hole, x,y")
    ap.add_argument("--camera-mirrors", action="store_true", help="the camera saved a mirror image (a selfie camera)")
    ap.add_argument("--overlay", default="photo-check.jpg", help="where to write the overlay picture (default: %(default)s)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args(argv)
    try:
        pgeom, map_img = load_preset(args.preset), read_image(args.map)
        photos = [read_image(p) for p in args.photos]
        rims, hubs = _hints(args.rim, len(photos), "--rim"), _hints(args.hub, len(photos), "--hub")
        if any(h and not r for r, h in zip(rims, hubs)):
            raise disc_photo.PhotoError("--hub needs --rim for the same photo.")
        target = disc_photo.MapPicture.of(map_img)
        matches = [disc_photo.match_photo(img, target, Path(p).name, r, h[0] if h else None)
                   for img, p, r, h in zip(photos, args.photos, rims, hubs)]
        check = disc_photo.check_photos(matches, pgeom, args.camera_mirrors)
        out = Path(args.overlay)
        if out.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            raise disc_photo.PhotoError("--overlay must end in .jpg or .png")
        if out.resolve() in {Path(p).resolve() for p in (*args.photos, args.map)}:
            raise disc_photo.PhotoError("--overlay would overwrite an input picture.")
        if not cv2.imwrite(str(out), disc_photo.overlay(check, photos, map_img)):
            raise disc_photo.PhotoError(f"Cannot write {out}.")
    except (disc_photo.PhotoError, cv2.error) as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(check.as_dict(), indent=2))
        return 1 if check.status == "unknown" else 0
    for p in check.photos:
        print(f"{p.name}: {p.matched} of {p.patches.tried} spots matched" + (f" ({p.note})" if p.note else ""))
    if check.rings():
        print(f"\nTwist against {disc_photo.REFERENCE_MM:g} mm, + is clockwise on the burned side:")
        for q in check.rings():
            print(f"  {q['radius_mm']:5.1f} mm  {q['twist_deg']:+7.2f} deg  +-{q['sigma_deg']:.2f}  confidence {q['confidence']:.2f}")
        print(f"  A wrong preset explains this to {check.model_rms_deg:.2f} deg rms.")
    print(f"\n{check.message}")
    if check.preset:
        print("Suggested preset numbers (not saved, not burn-checked):")
        print(json.dumps(check.preset, indent=2))
    print(f"Overlay: {out}")
    return 1 if check.status == "unknown" else 0


if __name__ == "__main__":
    sys.exit(main())
