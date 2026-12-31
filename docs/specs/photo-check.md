# Check with a photo

You photograph a burned flat picture; HoloBurn straightens the photo, lays it over what it meant to burn, says how far the picture is twisted and suggests corrected preset numbers.

Built: the measuring core (`app/disc_photo.py`) and a command line (`scripts/photo_check.py`), for Blu-ray presets. Not built: the web page, the REST API and the assistant tool. No corrected preset from it has been burned yet.

## What is measured

A Blu-ray preset places each sector by a start radius and a track pitch. An error of nanometres leaves every sector at the right radius but at the wrong angle, and the angle depends on the radius. For a start radius off by `dr0` and a pitch off by `dp`:

`twist(r) = 2π/p · ( -(r - r0)/r · dr0 - dp/p · (r - r0)²/(2r) )`, which is `a + b/r + c·r`.

`a` is how the disc was turned in the photo and says nothing. `b` and `c` give the two preset numbers. Angles are against 40 mm, + is clockwise as the map preview (`<name>-map.png`) shows the disc.

## Rules

- It never saves or changes a preset. The suggested numbers keep all digits, because rounding alone twists a picture.
- The photo must be matched with the preset the disc was burned with. `load_bdr_preset_geometry` solves the pitch from `innerRadiusMm` and `outerRadiusMm` and ignores a stated `trackPitchUm` unless the file has `pitchFromRadii: false`, so the outer radius in that file matters to the nanometre too. The suggested radii and pitch agree with each other, so they mean the same disc either way.
- It answers "unknown", with the reasons and no preset, when: no photo matches the map; fewer than 5 rings or less than 15 mm of radius matched; the twist at hub or rim is not known to 0.7°; the rings are more than 0.6° rms off the curve above; photos disagree on mirroring.
- A mirrored picture is reported, not corrected: a disc burned mirrored turns the other way than a mirrored photo of a good disc. `--camera-mirrors` says the camera did it.
- Radii without a usable match are left out, not filled in.

## How

1. Find the rim: ellipses in the edges, and large ellipses around the hub's when the rim is cut off or covered. By hand: five or more points on the rim, optionally the middle of the hole.
2. Unroll the photo and the map around the hub and search rotation, mirroring and rough twist (up to 60° at hub and rim).
3. Look up 5 mm patches of the map in the straightened photo, and fit perspective and twist together by robust least squares. Repeat five times. Twist is the same at every angle and never moves a point in or out, a wrong perspective is not, so half a disc is enough.
4. Put the patches of all photos in one fit. The uncertainty is the larger of the patch scatter and the spread between photos.

## Checked on a real disc

Three frames of a phone video of a BD-RE, the rim partly out of the frame. Twist in degrees against 40 mm, next to values measured by hand:

| mm | 25 | 28 | 32 | 36 | 44 | 48 | 52 | 56 | 57 |
|---|---|---|---|---|---|---|---|---|---|
| by hand | -18.2 | -9.4 | -2.8 | -0.1 | -2.0 | -5.4 | -9.8 | -15.2 | -16.7 |
| measured | -18.0 | -9.4 | -2.8 | -0.1 | -2.1 | -5.4 | -9.9 | -15.2 | -16.7 |

The curve fits the rings to 0.07° rms.

## Limits

- Blu-ray only, flat pictures only. The map must have detail at most radii; plain rings give no angle.
- Bright lines on a dark disc. A photo in which the picture shows dark on bright is not matched.
- Lens distortion is not modelled. Several photos from different sides average it out.
- A preset that is off by more than about 60° at hub or rim (roughly 0.13 µm of start radius) is not found.
