"""The six seed scenarios of docs/specs/mock-drive.md section 4, as data for seed.py.

A plan is a dict: library [..], presets [..], projects [..], outputs [..], batches [..] + active, settings, mixtape,
tray, keys + activity, pin. See the build_* functions in seed.py for what each field means.
"""

from __future__ import annotations

from typing import Any, Callable

AZO = "MCC 03RG20"
CMC = "CMC MAG. AM3"
BDR_MID = "CMCMAG/BA5/0"
P_AZO = "azo-mcc03rg20-measured"
P_CMC = "cmc-am3-measured"
P_BDR = "bdr-cmcmag-ba5-0-measured"
BUILTIN_DVD = "dvd-5-120mm"


def L(key: str, name: str, rel: str, how: str = "file", **kw: Any) -> dict[str, Any]:
    return {"key": key, "name": name, "rel": rel, "how": how, **kw}


def O(key: str, name: str, lib: str, days: float, preset: str, media: str = "dvd", mode: str = "model", **kw: Any) -> dict[str, Any]:
    return {"key": key, "name": name, "lib": lib, "days": days, "preset": preset, "media": media, "mode": mode, **kw}


def P(key: str, name: str, lib: str, preset: str, **kw: Any) -> dict[str, Any]:
    return {"key": key, "name": name, "lib": lib, "preset": preset, **kw}


def good(out: str, after: float = 0.2, label: str = "") -> dict[str, Any]:
    return {"out": out, "outcome": "good", "after": after, "label": label}


def dvd_preset(pid: str, name: str, batch: str, shift: float = 0.0) -> dict[str, Any]:
    return {"id": pid, "kind": "dvd", "name": name, "scope": "batch", "batch_ids": [batch], "shift": shift}


def bdr_preset(batch: str = "BDR-1") -> dict[str, Any]:
    return {"id": P_BDR, "kind": "bdr", "name": "Measured BD-R CMCMAG/BA5/0", "mid": BDR_MID, "scope": "batch", "batch_ids": [batch]}


def needed_assets(plan: dict[str, Any]) -> set[str]:
    rels = set()
    for it in plan.get("library", []):
        rels.add(it["rel"])
        if it.get("depth"):
            rels.add(it["depth"])
    for f in (plan.get("mixtape") or {}).get("files", []):
        if f.get("rel"):
            rels.add(f["rel"])
    return rels


# ------------------------------------------------------------------------------------------------ fresh-install

def fresh_install() -> dict[str, Any]:
    return {"batches": [{"id": "BATCH-1", "name": "My discs", "total": 50, "media": "", "calibrated": False}], "active": "BATCH-1"}


# ------------------------------------------------------------------------------------------------ mid-project

def mid_project() -> dict[str, Any]:
    lib = [
        L("cube", "Cube", "cube.obj", tags=["test"], days=24),
        L("torus", "Torus", "torus.stl", days=22),
        L("figure", "Figure", "figure.glb", tags=["figure"], days=20),
        L("orb", "Orb photo with depth", "photo-orb.png", depth="photo-orb-depth.png", days=18),
        L("sbs", "SBS cubes", "sbs-cubes.png", "stereo", days=16),
        L("star", "Line art star", "lineart-star.png", days=14),
        L("ball", "Bouncing ball (16 frames)", "zoe-16", "video", days=12),
        L("tilt", "Tilt arrows (4 angles)", "tilt-4", "tilt_set", days=10),
    ]
    outs = [
        O("cube3", "cube-three-copies", "cube", 20, P_AZO, copies=3, project="p-cube"),
        O("figure", "figure-whole-disc", "figure", 14, P_AZO, full_disc=True, project="p-figure"),
        O("orb", "orb-depth", "orb", 9, P_AZO, mode="depth", project="p-orb"),
        O("ball", "ball-zoetrope", "ball", 4, P_AZO, kind="zoetrope", mode="zoetrope"),
    ]
    projs = [
        P("p-cube", "Cube, three copies", "cube", P_AZO, days=20, params={"copies": 3}, notes="Owner-saved: the one I keep going back to"),
        P("p-figure", "figure-whole-disc", "figure", P_AZO, days=14, auto=True, params={"full_disc": True}),
        P("p-orb", "orb-depth", "orb", P_AZO, days=9, auto=True, mode="depth"),
    ]
    burns = [
        {"outcome": "calibration", "ago": 27, "label": "Calibration disc"},
        good("cube3", 0.2, "First cube"),
        good("cube3", 5, "Re-burn for Anna's frame"),
        good("figure", 0.3, "Figure, whole disc"),
        good("orb", 0.2, "Orb in the sun"),
    ]
    return {
        "library": lib, "outputs": outs, "projects": projs, "presets": [dvd_preset(P_AZO, "Measured AZO MCC 03RG20", "BATCH-1")],
        "batches": [{"id": "BATCH-1", "name": "Verbatim AZO DVD-R", "media": "dvd", "mid": AZO, "total": 50, "calibrated": True,
                     "preset": P_AZO, "in_drive": True, "notes": "Spindle opened 3 weeks ago", "burns": burns,
                     "fill": {"good": 2, "void": 2}, "span": 26}],
        "active": "BATCH-1",
        "mixtape": {"enabled": True, "files": [{"name": "jingle.mp3", "rel": "jingle.mp3"}, {"name": "tone-440.flac", "rel": "tone-440.flac"}],
                    "fill": 0.5, "pad_name": "album-part-1.flac"},
    }


# ------------------------------------------------------------------------------------------------ power-user

def power_user() -> dict[str, Any]:
    lib = [
        L("cube", "Cube", "cube.obj", days=60), L("torus", "Torus", "torus.stl", days=58), L("figure", "Figure", "figure.glb", days=56),
        L("santa", "Santa", "santa.glb", tags=["christmas"], days=54), L("plate", "Thin plate", "thin-plate.obj", days=52),
        L("bar", "Long bar", "long-bar.obj", days=50), L("nonorm", "Cube without normals", "no-normals.obj", days=48),
        L("cube-b", "Cube B", "cube.obj", variant=2, days=46), L("cube-c", "Cube C", "cube.obj", variant=3, days=44),
        L("cube-d", "Cube D", "cube.obj", variant=4, days=42), L("cube-e", "Cube E", "cube.obj", variant=5, days=40),
        L("cube-f", "Cube F", "cube.obj", variant=6, days=38),
        L("orb", "Orb photo with depth", "photo-orb.png", depth="photo-orb-depth.png", days=36),
        L("street", "Street photo", "photo-street.jpg", days=34), L("star", "Line art star", "lineart-star.png", days=32),
        L("text", "Line art text", "lineart-text.png", days=30), L("wide", "Line art wide", "lineart-wide.png", days=28),
        L("star-b", "Line art star B", "lineart-star.png", variant=2, days=26), L("star-c", "Line art star C", "lineart-star.png", variant=3, days=24),
        L("orb-b", "Orb photo B", "photo-orb.png", variant=2, days=22),
        L("sbs", "SBS cubes", "sbs-cubes.png", "stereo", days=20), L("tilt", "Tilt arrows (4 angles)", "tilt-4", "tilt_set", days=18),
        L("ball", "Bouncing ball (16 frames)", "zoe-16", "video", days=16),
        L("frames", "Ball, 4 views", "zoe-16", "frames", count=4, days=14),
        L("tilt-b", "Tilt arrows (2 angles)", "tilt-4", "tilt_set", count=2, days=12),
    ]
    libkeys = [it["key"] for it in lib]
    outs, projs, burns_a, burns_c, burns_b = [], [], [], [], []
    for i in range(10):  # AZO DVD-R outputs
        key = f"a{i + 1}"
        deleted = i in (6, 7, 8)
        outs.append(O(key, f"azo-{libkeys[i]}", libkeys[i], 3 + i * 3.5, P_AZO, iso="deleted" if deleted else "present",
                      project=f"p{i + 1}", copies=3 if i == 0 else 1, full_disc=(i == 2)))
        burns_a.append(good(key, 0.2))
        if i % 3 == 0:
            burns_a.append(good(key, 4))
    for i in range(4):  # CMC DVD-R outputs
        key = f"c{i + 1}"
        outs.append(O(key, f"cmc-{libkeys[10 + i]}", libkeys[10 + i], 6 + i * 6, P_CMC, project=f"p{11 + i}" if i < 2 else None,
                      iso="deleted" if i == 3 else "present"))
        if i < 2:
            burns_c.append(good(key, 0.3))
    for i in range(6):  # BD-R outputs
        key = f"b{i + 1}"
        outs.append(O(key, f"bdr-{libkeys[16 + i]}", libkeys[16 + i], 5 + i * 5, P_BDR, media="bdr", full_disc=(i == 0),
                      iso="deleted" if i == 5 else "present"))
        if i < 2:
            burns_b.append(good(key, 0.4))
    for i in range(12):
        o = outs[i]
        projs.append(P(f"p{i + 1}", f"{o['name']}", o["lib"], o["preset"], days=o["days"], auto=(i % 4 != 0), params={"copies": o.get("copies", 1)}))
    linked_good = len(burns_a)
    return {
        "library": lib, "outputs": outs, "projects": projs,
        "presets": [dvd_preset(P_AZO, "Measured AZO MCC 03RG20", "BATCH-1"), dvd_preset(P_CMC, "Measured CMC AM3", "CMC-1", 0.05), bdr_preset("BDR-1")],
        "batches": [
            {"id": "BATCH-1", "name": "Verbatim AZO DVD-R", "media": "dvd", "mid": AZO, "total": 50, "calibrated": True, "preset": P_AZO,
             "in_drive": True, "notes": "Opened 2026-11-02. Stored in a dry box. Discs 1-9 had a dusty drive.", "burns": burns_a,
             "fill": {"good": 26 - linked_good, "void": 3, "calibration": 1, "bad": 1}, "span": 44},
            {"id": "CMC-1", "name": "CMC DVD-R", "media": "dvd", "mid": CMC, "total": 25, "calibrated": True, "preset": P_CMC,
             "burns": burns_c, "fill": {"calibration": 1}, "span": 25},
            {"id": "BDR-1", "name": "Verbatim BD-R HTL", "media": "bdr", "mid": BDR_MID, "total": 10, "calibrated": True, "preset": P_BDR,
             "burns": burns_b, "fill": {"calibration": 1, "void": 1}, "span": 25},
        ],
        "active": "BATCH-1",
        "settings": {"max_iso_storage_gb": 200},
        "mixtape": {"enabled": True, "files": [{"name": "jingle.mp3", "rel": "jingle.mp3"}, {"name": "jingle.wav", "rel": "jingle.wav"},
                                              {"name": "tone-440.flac", "rel": "tone-440.flac"}], "fill": "full", "pad_name": "album.flac"},
        "tray": {"record": [("close", "failed", "The tray did not close: the UD03 ignores the close command"), ("eject", "works", "")]},
        "keys": [{"name": "Claude Desktop", "where": "Desktop PC", "type": "mcp", "days": 30, "used_h_ago": 2},
                 {"name": "Home script", "where": "Raspberry Pi", "type": "rest", "days": 12, "used_h_ago": 30, "scope": "full"}],
        "activity": 30,
        "pin": "2468",
    }


# ------------------------------------------------------------------------------------------------ empty-spindle

def empty_spindle() -> dict[str, Any]:
    outs = [O("o1", "cube-a", "cube", 20, P_AZO), O("o2", "figure-a", "figure", 12, P_AZO), O("o3", "orb-a", "orb", 6, P_AZO, mode="depth"),
            O("last", "last-burn", "figure", 0.5, P_AZO, disc_id="EMPTYSP2")]
    return {
        "library": [L("cube", "Cube", "cube.obj", days=30), L("figure", "Figure", "figure.glb", days=28),
                    L("orb", "Orb photo with depth", "photo-orb.png", depth="photo-orb-depth.png", days=26)],
        "outputs": outs, "presets": [dvd_preset(P_AZO, "Measured AZO MCC 03RG20", "BATCH-1")],
        "batches": [
            {"id": "BATCH-1", "name": "Verbatim AZO DVD-R #7", "media": "dvd", "mid": AZO, "total": 50, "calibrated": True, "preset": P_AZO,
             "burns": [good("o1"), good("o2"), good("o3"), good("last", 0.1, "The last disc")], "fill": {"good": 45, "void": 1}, "span": 60},
            {"id": "SPINDLE-2", "name": "AZO spindle, almost done", "media": "dvd", "mid": AZO, "total": 12, "calibrated": True,
             "preset": P_AZO, "fill": {"good": 9, "calibration": 1}, "span": 30},
            {"id": "SPINDLE-3", "name": "New spindle (not calibrated)", "media": "dvd", "total": 50, "calibrated": False},
        ],
        "active": "BATCH-1",
    }


# ------------------------------------------------------------------------------------------------ bd-r-user

def bd_r_user() -> dict[str, Any]:
    lib = [L("torus", "Torus", "torus.stl", days=20), L("figure", "Figure", "figure.glb", days=18), L("cube", "Cube", "cube.obj", days=16),
           L("orb", "Orb photo with depth", "photo-orb.png", depth="photo-orb-depth.png", days=14), L("star", "Line art star", "lineart-star.png", days=12)]
    outs = [O("b1", "torus-whole-disc", "torus", 10, P_BDR, media="bdr", full_disc=True, project="p1"),
            O("b2", "figure-bdr", "figure", 6, P_BDR, media="bdr", project="p2"),
            O("b3", "cube-three-copies", "cube", 2, P_BDR, media="bdr", copies=3)]
    return {
        "library": lib, "outputs": outs, "presets": [bdr_preset("BDR-1")],
        "projects": [P("p1", "Torus, whole disc", "torus", P_BDR, days=10, params={"full_disc": True}),
                     P("p2", "figure-bdr", "figure", P_BDR, days=6, auto=True)],
        "batches": [{"id": "BDR-1", "name": "Verbatim BD-R HTL", "media": "bdr", "mid": BDR_MID, "total": 10, "calibrated": True, "preset": P_BDR,
                     "in_drive": True, "burns": [good("b1", 0.3), good("b2", 0.2)], "fill": {"calibration": 1}, "span": 14}],
        "active": "BDR-1",
        "settings": {"default_preset": P_BDR, "show_all_presets": False},
    }


# ------------------------------------------------------------------------------------------------ everything-broken

def everything_broken() -> dict[str, Any]:
    outs = [O("big1", "big-one", "cube", 10, BUILTIN_DVD), O("big2", "big-two", "orb", 9, BUILTIN_DVD, mode="depth"),
            O("noiso", "iso-gone-missing", "cube", 8, BUILTIN_DVD, iso="missing"),
            O("building", "stuck-building", "orb", 1, BUILTIN_DVD, mode="depth", iso="building"),
            O("part", "half-written", "cube", 2, BUILTIN_DVD, iso="part")]
    return {
        "library": [L("cube", "Cube", "cube.obj", days=20), L("orb", "Orb photo with depth", "photo-orb.png", depth="photo-orb-depth.png", days=18)],
        "outputs": outs,
        "presets": [{"id": "broken-preset", "kind": "broken", "name": "Cut-off preset"}],
        "projects": [P("ok", "A project that works", "cube", BUILTIN_DVD, days=8),
                     P("orphan", "Project of a deleted asset", "", BUILTIN_DVD, days=15, lib_id="20261101-100000-deadbe", lib_name="Deleted asset")],
        "batches": [{"id": "BATCH-1", "name": "Cheap spindle", "media": "dvd", "mid": AZO, "total": 5, "calibrated": True, "preset": "broken-preset",
                     "burns": [good("big1"), good("big2"),
                               {"outcome": "good", "ago": 7, "label": "Output deleted by hand", "dangling_output": "20261102-120000_deleted-output"}],
                     "fill": {"void": 1}, "span": 10}],
        "active": "BATCH-1",
        "settings": {"max_queued_jobs": 1, "max_iso_storage_gb": 5},
        "tray": {"record": [("close", "failed", "The tray did not close (the drive answers busy)")], "manual": True},
    }


# ------------------------------------------------------------------------------------------------ cd-spindle

def cd_spindle() -> dict[str, Any]:
    """A spindle of ten CD-R, not calibrated, a blank CD-R (80 minutes, ATIP capacity 359,846) in the BDR-UD03."""
    return {
        "batches": [{"id": "CD-1", "name": "Verbatim CD-R spindle", "media": "cd", "total": 10, "calibrated": False,
                     "capacity_sectors": 359_846}],
        "active": "CD-1",
    }


BUILDERS: dict[str, Callable[[], dict[str, Any]]] = {
    "fresh-install": fresh_install,
    "mid-project": mid_project,
    "power-user": power_user,
    "empty-spindle": empty_spindle,
    "bd-r-user": bd_r_user,
    "everything-broken": everything_broken,
    "cd-spindle": cd_spindle,
}
