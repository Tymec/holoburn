#!/usr/bin/env python3
"""Do x86-64 and ARM64 images make the same discs? (M6.1, see .github/workflows/arch.yml)

    arch_compare.py run OUT [--model-cache DIR] [--only NAME,...]   inside the HoloBurn image
    arch_compare.py compare A B [--diff-out DIR]                    needs pillow, on two OUT folders

`run` makes fixed small inputs into ISOs through every generator that needs neither a drive nor a
network (the depth model is the one download), and writes OUT/results.json: name -> sha256 of every
intermediate and output, and the seconds each step took. OUT/files/ keeps the intermediates. ISOs are
too big to keep, so for each one only a hash of every 32 KiB block (one ECC block) is kept.

The one thing masked is "elapsedSeconds" in the engine's JSON report. The two Python ISO writers (BD-R and Mixtape) stamp the current time into
their volume descriptors, so their clock is frozen here; the engine's ISOs carry no time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

BLOCK = 32 * 1024
DIGEST = 8  # bytes kept per block
FROZEN = (2026, 1, 1)


# ───────────────────────── hashing ─────────────────────────


def hash_file(path: Path, blocks_out: Path | None = None) -> str:
    """sha256 of a file; with `blocks_out`, also write a short hash of each block of it."""
    whole = hashlib.sha256()
    blocks = bytearray()
    with open(path, "rb") as f:
        while chunk := f.read(32 * BLOCK):
            whole.update(chunk)
            if blocks_out is not None:
                view = memoryview(chunk)
                for i in range(0, len(chunk), BLOCK):
                    blocks += hashlib.blake2b(view[i : i + BLOCK], digest_size=DIGEST).digest()
    if blocks_out is not None:
        blocks_out.write_bytes(blocks)
    return whole.hexdigest()


# ───────────────────────── run ─────────────────────────


class Run:
    def __init__(self, out: Path, work: Path, only: set[str]):
        self.out, self.work, self.only = out, work, only
        self.hashes: dict[str, str] = {}
        self.sizes: dict[str, int] = {}
        self.seconds: dict[str, float] = {}
        self.errors: dict[str, str] = {}

    def record(self, step: str, path: Path, rel: str) -> None:
        name = f"{step}/{rel}"
        keep = self.out / "files" / name
        keep.parent.mkdir(parents=True, exist_ok=True)
        self.sizes[name] = path.stat().st_size
        if path.suffix == ".iso":
            self.hashes[name] = hash_file(path, keep.with_name(keep.name + ".blocks"))
        else:
            shutil.copyfile(path, keep)
            if path.suffix == ".json":
                _drop_timing(keep)
            self.hashes[name] = hash_file(keep)

    def step(self, name: str, func, keep_iso: bool = False) -> None:
        """Run func(folder), time it, then hash everything it left in the folder."""
        if self.only and name not in self.only:
            return
        folder = self.work / name
        folder.mkdir(parents=True)
        print(f"== {name}", flush=True)
        start = time.monotonic()
        try:
            func(folder)
        except Exception as exc:
            traceback.print_exc()
            self.errors[name] = f"{exc.__class__.__name__}: {exc}"[:600]
        self.seconds[name] = round(time.monotonic() - start, 2)
        print(f"   {self.seconds[name]:.1f} s", flush=True)
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            self.record(name, path, path.relative_to(folder).as_posix())
            if path.suffix == ".iso" and not keep_iso:
                path.unlink()


def _drop_timing(path: Path) -> None:
    """`disc-image-studio solve` writes how long it took into its report."""
    text = path.read_text(encoding="utf-8-sig")
    path.write_text(re.sub(r'("elapsedSeconds"\s*:\s*)[0-9.eE+-]+', r"\g<1>0", text), encoding="utf-8")


def sh(*cmd: object) -> None:
    proc = subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} {cmd[1]} failed ({proc.returncode}): {proc.stdout[-500:]}")


def _freeze_clocks(*modules) -> None:
    import datetime as dt

    class Frozen(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(*FROZEN, tzinfo=tz)

    for module in modules:
        module.datetime = Frozen


def run(out: Path, model_cache: Path, app_dir: Path, work: Path, only: set[str]) -> int:
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(out / "files", ignore_errors=True)
    work.mkdir(parents=True)
    out.mkdir(parents=True, exist_ok=True)
    data = work / "_data"  # the server's data folder: nothing is read from or left in /data
    os.environ.update(HOLOBURN_DATA_DIR=str(data), HOLOBURN_MODEL_CACHE=str(model_cache))
    sys.path.insert(0, str(app_dir))

    import bluray
    import depth_ai
    import mixtape
    import parallax
    import render_ops
    import sample_gen
    import server
    from mesh_render import convert_fbx_to_glb

    _freeze_clocks(bluray, mixtape)
    r = Run(out, work, only)
    inputs = work / "_inputs"
    inputs.mkdir()

    # Every step below reads these, so they are made even when --only leaves their step out
    samples = work / "samples"
    r.step("samples", sample_gen.ensure_builtin_samples)
    sample_gen.ensure_builtin_samples(samples)

    obj = Path("/opt/samples/sample-torus-knot.obj")
    dvd = "dvd-5-120mm"

    def holo(folder: Path, *source: object, width: float = 26.0, move: tuple[float, float] = (0, 0), copies: int = 1, extra: tuple = ()) -> None:
        """`holostudio3d hologram` with the flags the app passes for a new project."""
        sh("holostudio3d", "hologram", "--out", folder / "disc.iso", "--preset", dvd, *source,
           "--distance", 40.0, "--patterns", "ladder", "--width", width, "--move-x", move[0], "--move-y", move[1],
           "--copies", copies, "--detail", 0.05, "--off-dark", "--no-test", *extra)

    def views(op: str, files: dict, folder: Path, **params) -> list[Path]:
        """The app's own view renderer (shared with the render worker)."""
        base = {"views": 3, "turn": 6.0, "yaw": 20.0, "pitch": 15.0, "zoom": 1.0}
        return render_ops.run_op(op, files, {**base, **params}, folder, work / "_scratch")

    def frames(paths: list[Path]) -> tuple[str, str]:
        return "--frames", ",".join(str(p) for p in paths)

    def rendered(step: str) -> list[Path]:
        found = sorted((work / step).glob("*frame_*.png"))
        if not found:
            raise RuntimeError(f"step {step} left no rendered views")
        return found

    # 3D renders, as the app makes them before the engine runs
    r.step("render-mesh", lambda d: views("mesh-views", {"model": obj}, d))
    r.step("render-mesh-textured", lambda d: views("mesh-views", {"model": obj, "texture": samples / "art-mandala.png"}, d))
    r.step("render-mesh-shader", lambda d: views("mesh-views", {"model": obj}, d, shader_mode="chrome_spec"))
    r.step("render-splat", lambda d: views("splat-views", {"model": samples / "splat-ringed-planet.splat"}, d))

    def splat_depth(folder: Path) -> None:
        from splat_render import load_gaussian_splat, render_splat_depth_pair

        cloud = load_gaussian_splat(samples / "splat-ringed-planet.splat")
        render_splat_depth_pair(cloud, 20.0, 15.0, 1.0, folder)

    r.step("render-splat-depth", splat_depth)

    def fbx(folder: Path) -> None:
        source = inputs / "model.fbx"  # not hashed: assimp writes the date into an FBX
        sh("assimp", "export", obj, source)
        views("mesh-views", {"model": convert_fbx_to_glb(source, inputs / "model.glb")}, folder)

    r.step("render-fbx", fbx)

    # Hologram discs, one per input mode
    r.step("holo-test-patches", lambda d: holo(d, "--test-patches"))
    r.step("holo-model", lambda d: holo(d, "--model", obj, "--views", 3, "--turn", 6.0, "--yaw", 20.0, "--pitch", 15.0, "--zoom", 1.0))
    r.step("holo-mesh-views", lambda d: holo(d, *frames(rendered("render-mesh"))))
    r.step("holo-splat-views", lambda d: holo(d, *frames(rendered("render-splat"))))
    r.step("holo-splat-depth", lambda d: holo(
        d, "--image", work / "render-splat-depth" / "splat_color.png",
        "--depthmap", work / "render-splat-depth" / "splat_depth.png", "--views", 3, "--strength", 3.0, "--focus", 0.5))
    r.step("holo-depth", lambda d: holo(
        d, "--image", samples / "depth-orb-img.png", "--depthmap", samples / "depth-orb-map.png",
        "--views", 3, "--strength", 3.0, "--focus", 0.5))
    r.step("holo-sbs", lambda d: holo(d, "--sbs", samples / "sbs-pyramid.png"))
    r.step("holo-left-right", lambda d: holo(d, "--left", samples / "lr-cube-left.png", "--right", samples / "lr-cube-right.png"))
    cube = [samples / f"frames-cube-{i}.png" for i in range(1, 6)]
    r.step("holo-frames-copies", lambda d: holo(d, *frames(cube), copies=3, extra=("--seam-feather", 4.0)))

    def vertical(folder: Path) -> None:
        cmd, aspect, _ = parallax.turn_hologram_cmd(["holostudio3d", "hologram", *frames(cube)], folder / "turned")
        holo(folder, *cmd[2:], width=round(parallax.width_to_disc(26.0, aspect), 3), move=parallax.move_to_disc(0.0, 0.0))

    r.step("holo-vertical", vertical)

    # Test discs
    r.step("test-diffraction", lambda d: sh("holostudio3d", "diffraction-test", "--out", d / "disc.iso", "--preset", dvd))
    r.step("test-track-alignment", lambda d: sh("holostudio3d", "track-alignment-test", "--out", d / "disc.iso", "--preset", dvd))
    r.step("test-direction", lambda d: sh("holostudio3d", "direction-test", "--out", d / "disc.iso", "--preset", dvd))

    # Tilt disc: the app bakes its preview layout into the pictures first
    def tilt(folder: Path) -> None:
        cmd: list[object] = ["holostudio3d", "tilt-image", "--out", folder / "disc.iso", "--preset", dvd]
        for i in range(1, 5):
            src = samples / f"tilt-geo-{i}.png"
            cmd += [f"--image{i}", server._place_tilt_image(src, 80.0, 2.0, -30.0, folder, f"img{i}", 10.0)]
        sh(*cmd)

    r.step("tilt", tilt, keep_iso=True)

    def mixtape_splice(folder: Path) -> None:
        iso = folder / "disc.iso"
        (work / "tilt" / "disc.iso").rename(iso)
        track = bytes(range(256)) * 4096  # 1 MiB
        files = [mixtape.MixtapeInputFile(folder=mixtape.MIXTAPE_FOLDERS[0], name=name, inline_bytes=track, size_bytes=len(track))
                 for name in ("01 - Track One.mp3", "02 - Zwei Töne.mp3")]
        mixtape.splice_mixtape_into_iso(iso, files, preset=dvd)

    r.step("mixtape-splice", mixtape_splice)

    # Zoetrope and 2D disc art
    def zoetrope(folder: Path, source: Path, count: int) -> None:
        extracted = server._extract_zoetrope_frames(source, [], count)
        for i, frame in enumerate(extracted):
            frame.save(folder / f"frame-{i:02d}.png")
        server._compose_zoetrope_disc(extracted, size=1200).save(folder / "disc.png")

    r.step("zoetrope-gif", lambda d: zoetrope(d, samples / "zoe-spinning-star.gif", 16))

    def zoetrope_video(folder: Path) -> None:
        video = folder / "clip.mkv"
        sh("ffmpeg", "-y", "-framerate", 5, "-i", samples / "frames-cube-%d.png", "-c:v", "ffv1",
           "-fflags", "+bitexact", "-flags:v", "+bitexact", video)
        zoetrope(folder, video, 6)

    r.step("zoetrope-video", zoetrope_video)
    r.step("zoetrope-tilt", lambda d: sh(
        "holostudio3d", "tilt-image", "--out", d / "disc.iso", "--preset", dvd,
        "--image1", work / "zoetrope-gif" / "disc.png", "--threshold", 0.5))
    r.step("zoetrope-art2d", lambda d: sh(*server._art2d_solve_cmd(work / "zoetrope-gif" / "disc.png", d / "disc.iso", dvd)))
    r.step("art2d-solve", lambda d: sh(*server._art2d_solve_cmd(samples / "art-mandala.png", d / "disc.iso", dvd)))

    # BD-R (pure Python). A real disc is many GiB, so each is the 64 MiB "lab" slice, moved out to
    # r = 40.5 mm where the artwork is.
    presets = inputs / "presets"
    presets.mkdir()
    (presets / "bdr-25-htl.json").write_text('{"innerRadiusMm": 40.5}')
    bd = {"presets_dir": presets, "band_mode": "lab", "volume_id": "ARCH"}

    def bdr_holo(folder: Path) -> None:
        import numpy as np
        from PIL import Image

        arrays = []
        for p in cube[: bluray.BDR_MAX_VIEWS]:
            with Image.open(p) as im:
                arrays.append(np.asarray(im.convert("L"), dtype=np.float32) / 255.0)
        bluray.build_bdr_hologram_iso(folder / "disc.iso", arrays, **bd)

    r.step("bdr-hologram", bdr_holo)
    r.step("bdr-tilt", lambda d: bluray.build_bdr_tilt_iso(
        d / "disc.iso", [samples / f"tilt-geo-{i}.png" for i in range(1, bluray.BDR_MAX_VIEWS + 1)], **bd))
    r.step("bdr-art2d", lambda d: bluray.build_bdr_art2d_iso(d / "disc.iso", samples / "art-mandala.png", **bd))
    r.step("bdr-calibration", lambda d: bluray.build_bdr_calibration_iso(d / "disc.iso", **bd))

    # Depth estimation. The model is downloaded once into --model-cache, outside the timed step.
    depth_data = work / "_depth"
    depth_data.mkdir()
    model_cache.mkdir(parents=True, exist_ok=True)

    def depth(folder: Path) -> None:
        png, _, _ = depth_ai.estimate_depth_map((samples / "depth-orb-img.png").read_bytes(), depth_data, engine="local")
        (folder / "depth.png").write_bytes(png)

    if not only or "depth-estimate" in only:
        models = depth_ai.models_dir(depth_data)
        shutil.rmtree(models, ignore_errors=True)
        models.symlink_to(model_cache.resolve(), target_is_directory=True)
        try:
            r.hashes["depth-model/model.onnx"] = hash_file(depth_ai._ensure_local_model(depth_data))
        except Exception as exc:
            r.errors["depth-model"] = str(exc)[:600]
    r.step("depth-estimate", depth)

    import cv2
    import numpy
    import onnxruntime
    import PIL
    import scipy

    meta = {
        "machine": platform.machine(), "cpus": os.cpu_count(), "python": platform.python_version(),
        "numpy": numpy.__version__, "scipy": scipy.__version__, "pillow": PIL.__version__,
        "opencv": cv2.__version__, "onnxruntime": onnxruntime.__version__,
    }
    result = {"meta": meta, "hashes": r.hashes, "sizes": r.sizes, "seconds": r.seconds, "errors": r.errors}
    (out / "results.json").write_text(json.dumps(result, indent=1, sort_keys=True))
    shutil.rmtree(work, ignore_errors=True)
    total = sum(r.seconds.values())
    print(f"{len(r.hashes)} hashes, {len(r.seconds)} steps, {total:.0f} s, {len(r.errors)} failed: {', '.join(r.errors) or '-'}")
    return 1 if r.errors else 0


# ───────────────────────── compare ─────────────────────────


def _count_bytes(a: bytes, b: bytes) -> int:
    n = min(len(a), len(b))
    return sum(x != y for x, y in zip(a[:n], b[:n])) + abs(len(a) - len(b))


def rounding(name: str, a: Path, b: Path) -> str | None:
    """Why this difference is accepted, or None. Only pictures can be: a disc must match to the byte.

    Measured 2026-12-13: the splat renderer differs in 1 or 2 pixels by 1 level (floating point), and the depth
    model's int8 kernels differ between the two processors (mean 0.9 of 255, at worst 19). 2026-12-20: the BD layout
    map (a preview, not disc data) had 1 of 810000 pixels on the other side of a colour edge."""
    if not name.endswith(".png"):
        return None
    from PIL import Image, ImageChops

    with Image.open(a) as ia, Image.open(b) as ib:
        if ia.size != ib.size:
            return None
        diff = ImageChops.difference(ia.convert("RGB"), ib.convert("RGB"))
    bands = diff.split()
    worst = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
    counts = worst.histogram()
    pixels = sum(counts)
    largest = max(i for i, c in enumerate(counts) if c)
    if largest <= 1 and sum(counts[1:]) <= pixels / 10_000:
        return "rounding"
    if name.endswith("map.png") and sum(counts[1:]) <= pixels / 100_000:
        return "a pixel on a colour edge of the layout map (floating point)"
    if name == "depth-estimate/depth.png" and largest <= 32 and sum(i * c for i, c in enumerate(counts)) <= 2 * pixels:
        return "the depth model's arithmetic"
    return None


def describe(name: str, a: Path, b: Path) -> str:
    """How far apart two differing files are."""
    if name.endswith(".iso"):
        x, y = (Path(f"{p}.blocks").read_bytes() for p in (a, b))
        bad = [i for i in range(0, max(len(x), len(y)), DIGEST) if x[i : i + DIGEST] != y[i : i + DIGEST]]
        total = max(len(x), len(y)) // DIGEST
        return f"{len(bad)} of {total} blocks of 32 KiB differ ({100 * len(bad) / total:.3f} %), first at byte {bad[0] // DIGEST * BLOCK}"
    x, y = a.read_bytes(), b.read_bytes()
    if name.endswith((".png", ".gif")):
        try:
            from PIL import Image, ImageChops

            with Image.open(a) as ia, Image.open(b) as ib:
                if ia.size != ib.size:
                    return f"picture size {ia.size} and {ib.size}"
                diff = ImageChops.difference(ia.convert("RGBA"), ib.convert("RGBA"))
            bands = diff.split()
            worst = bands[0]
            for band in bands[1:]:
                worst = ImageChops.lighter(worst, band)
            counts = worst.histogram()
            changed = sum(counts[1:])
            if not changed:
                return f"same pixels, the file bytes differ ({len(x)} and {len(y)} bytes)"
            biggest = max(i for i, c in enumerate(counts) if c)
            return f"{changed} of {sum(counts)} pixels differ ({100 * changed / sum(counts):.3f} %), largest step {biggest}/255"
        except ImportError:
            pass
    return f"{_count_bytes(x, y)} bytes differ ({len(x)} and {len(y)} bytes)"


def compare(a: Path, b: Path, diff_out: Path | None) -> tuple[str, bool]:
    """Markdown report of two `run` folders, and whether everything matched."""
    ra, rb = (json.loads((p / "results.json").read_text()) for p in (a, b))
    arch_a, arch_b = ra["meta"]["machine"], rb["meta"]["machine"]
    names = sorted(set(ra["hashes"]) | set(rb["hashes"]))
    differing = [n for n in names if ra["hashes"].get(n) != rb["hashes"].get(n)]
    accepted = {}
    for name in differing:
        fa, fb = a / "files" / name, b / "files" / name
        if fa.is_file() and fb.is_file() and (why := rounding(name, fa, fb)):
            accepted[name] = why
    errors = [f"{arch} `{step}`: {msg}" for arch, res in ((arch_a, ra), (arch_b, rb)) for step, msg in res["errors"].items()]
    steps = list(ra["seconds"]) + [s for s in rb["seconds"] if s not in ra["seconds"]]
    rows = [f"| Step | Result | {arch_a} s | {arch_b} s |", "| --- | --- | ---: | ---: |"]
    for step in sorted(steps):
        failed = step in ra["errors"] or step in rb["errors"]
        missing = step not in ra["seconds"] or step not in rb["seconds"]
        bad = sum(n.split("/")[0] == step for n in differing)
        unexplained = sum(n.split("/")[0] == step and n not in accepted for n in differing)
        state = "FAILED" if failed or missing else f"differ ({bad})" if unexplained else f"close ({bad})" if bad else "match"
        rows.append(f"| {step} | {state} | {ra['seconds'].get(step, '-')} | {rb['seconds'].get(step, '-')} |")
    totals = [round(sum(res["seconds"].values()), 1) for res in (ra, rb)]
    rows.append(f"| **total** | {len(names) - len(differing)}/{len(names)} files match | {totals[0]} | {totals[1]} |")
    lines = [f"## {arch_a} and {arch_b}", "", *rows, ""]
    versions = [f"{k} {ra['meta'][k]} / {rb['meta'].get(k)}" for k in ra["meta"] if k != "machine" and ra["meta"][k] != rb["meta"].get(k)]
    if versions:
        lines += ["Versions that are not the same: " + ", ".join(versions), ""]
    if differing:
        lines += ["### Differences", ""]
    for name in differing:
        if name not in ra["hashes"] or name not in rb["hashes"]:
            lines.append(f"- `{name}`: only made on {arch_a if name in ra['hashes'] else arch_b}")
            continue
        fa, fb = a / "files" / name, b / "files" / name
        suffix = ".blocks" if name.endswith(".iso") else ""
        if not Path(f"{fa}{suffix}").is_file() or not Path(f"{fb}{suffix}").is_file():
            lines.append(f"- `{name}`: hashes differ, the file was not kept")
            continue
        note = f" (accepted: {accepted[name]})" if name in accepted else ""
        lines.append(f"- `{name}`: {describe(name, fa, fb)}{note}")
        if diff_out is not None:
            for arch, src in ((arch_a, fa), (arch_b, fb)):
                dst = diff_out / arch / f"{name}{suffix}"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f"{src}{suffix}", dst)
    if errors:
        lines += ["### Failed steps", "", *(f"- {e}" for e in errors)]
    return "\n".join(lines) + "\n", bool(names) and set(differing) <= set(accepted) and not errors and set(ra["seconds"]) == set(rb["seconds"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("out", type=Path)
    p.add_argument("--model-cache", type=Path, default=Path("/tmp/arch-models"))
    p.add_argument("--app", type=Path, default=Path("/app"))
    p.add_argument("--work", type=Path, default=Path("/tmp/arch-work"), help="same path on both sides: the key files name it")
    p.add_argument("--only", default="", help="comma-separated step names")
    p = sub.add_parser("compare")
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p.add_argument("--diff-out", type=Path)
    args = ap.parse_args(argv)
    if args.command == "run":
        return run(args.out, args.model_cache, args.app, args.work, {s for s in args.only.split(",") if s})
    report, same = compare(args.a, args.b, args.diff_out)
    print(report)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(report)
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
