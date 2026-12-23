"""Entry point of the fake disc-probe: see the package docstring. Run only through MockBackend.job_command()."""

import copy
import csv
import datetime
import json
import math
import os
import random
import sys
import time
import zlib
from pathlib import Path
from typing import Any, Optional

from .. import render
from ..common import Child, out
from ..state import disc_view, drive_profile, log_event, take_fault

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
DVD_SUMMARY = FIXTURES / "dvd_geo_summary.json"
DVD_TARGETS = FIXTURES / "dvd_geo_targets.csv"
BD_SUMMARY = FIXTURES / "bd_geo_summary.json"

# Real-time lengths of the real runs (seconds); the mock waits base / speed.
RANDOM_S = 25.0
TIMING_S = 120.0
GEO_DVD_S = 300.0
GEO_BD_S = 1200.0
DVD_RANDOM_SECTORS = 2_298_496
BD_RANDOM_SECTORS = 12_219_392
CD_RANDOM_SECTORS = 359_600  # what disc-probe makes for an 80 minute blank: the ATIP capacity less room to close the disc
CD_FULL_SECTORS = 359_846  # the ring below is the whole 80 minute disc (ATIP)
CD_R0_MM, CD_R_END_MM = 24.5, 56.8  # the CD ring of a full 80 minute disc (spec cd-support.md: r(0), r(N))
CD_GEO_POINTS = 22
HEAD_BYTES = 1024 * 1024  # the only real bytes of the random ISO: the rest is a sparse hole
BD_SECTOR_TRACK_MM = 30066.75 * 74.5e-6  # one BD sector along the track (channel bits x bit length)
GEO_CD_S = 150.0
MEDIUM_ERROR = "MEDIUM ERROR 3/11/05 (unrecovered read error)"

# Options that take a value; every other --option is a flag.
VALUE_OPTS = frozenset(("--drive", "--speed", "--media", "--max-targets", "--ranges", "--output", "--sectors", "--geo",
                        "--correction", "--id", "--name", "--out", "--seed", "--bd-zones", "--r-min", "--r-max",
                        "--dis-presets", "--write-correction", "--order", "--targets", "--reps", "--run", "--manual-l", "--along-track-frames", "--ref-lba"))
# The DVD-R AZO preset the fake export starts from (app/dvd_geometry.py BUILTIN_DVD_GEOMETRY).
AZO = {"innerRadiusMm": 23.991460627731737, "outerRadiusMm": 57.964893657925366, "pitchLinear": -3.9256854319227684e-05,
       "pitchQuadratic": 6.964795915429256e-05, "pitchCubic": -4.670918950137523e-05}


class Stop(Exception):
    """End the run with this message and exit code (what sys.exit(str) does in the real tool)."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def parse(argv: list[str]) -> tuple[str, dict[str, str], set[str]]:
    """The real command line -> (subcommand, options, flags)."""
    if argv and argv[0] == "--":
        argv = argv[1:]
    i = 0
    while i < len(argv) and (os.path.basename(argv[i]).startswith("python") or argv[i] in ("-m", "discprobe")
                             or os.path.basename(argv[i]) == "discprobe"):
        i += 1
    if i >= len(argv):
        raise ValueError("no disc-probe subcommand")
    sub, rest = argv[i], argv[i + 1:]
    opts: dict[str, str] = {}
    flags: set[str] = set()
    j = 0
    while j < len(rest):
        a = rest[j]
        if a.startswith("--") and "=" in a:
            k, v = a.split("=", 1)
            opts[k] = v
        elif a in VALUE_OPTS and j + 1 < len(rest):
            opts[a] = rest[j + 1]
            j += 1
        elif a.startswith("--"):
            flags.add(a)
        j += 1
    return sub, opts, flags


def _int(text: Optional[str], default: int) -> int:
    try:
        return int(float(text)) if text not in (None, "") else default
    except ValueError:
        raise Stop(f"not a number: {text!r}", 2)


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def run_dir(out_dir: str, kind: str, dev: str) -> Path:
    """results/<kind>-<dev>-<yyyymmdd-hhmmss>, a second later when that name is taken (fast mock runs)."""
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    t = datetime.datetime.now()
    while True:
        path = base / f"{kind}-{os.path.basename(dev) or 'sr0'}-{t.strftime('%Y%m%d-%H%M%S')}"
        try:
            path.mkdir()
            return path
        except FileExistsError:
            t += datetime.timedelta(seconds=1)


class Probe:
    def __init__(self, child: Child, sub: str, opts: dict[str, str], flags: set[str]) -> None:
        self.child = child
        self.sub = sub
        self.opts = opts
        self.flags = flags
        self.dev = opts.get("--drive", "/dev/sr0")

    # ------------------------------------------------------------ helpers
    def wait(self, seconds: float) -> None:
        if not self.child.sleep(seconds):
            self.child.die_by_sigterm()  # SIGTERM kills the real tool where it stands

    def steps(self, base_s: float, n: int) -> float:
        """Wall seconds per step for a run that takes base_s at speed 1."""
        return self.child.state.scaled(base_s) / max(1, n)

    def event(self, text: str) -> None:
        with self.child.state.edit() as d:
            log_event(d, "discprobe", text)

    def need_disc(self, family: str) -> dict[str, Any]:
        """The written disc of this family in the drive, or the real tool's refusal."""
        with self.child.state.edit() as d:
            cond = render.condition(d)
            disc = disc_view(d, d["drive"].get("slot"))
            prof = drive_profile(d)
            log_event(d, "discprobe", f"{self.sub} on {self.dev} ({cond})")
        if cond == "absent":
            raise Stop(f"cannot open {self.dev}: No such file or directory")
        if cond in ("tray_open", "no_disc") or disc is None:
            raise Stop(f"{self.dev}: no disc in the drive. Put the burned calibration disc in and close the tray.")
        if cond == "loading":
            raise Stop(f"{self.dev}: the drive is not ready yet (still loading the disc). Try again in a few seconds.")
        if render.base_family(disc["family"]) != family:
            names = {"bd": "Blu-ray", "cd": "CD", "dvd": "DVD"}
            raise Stop(f"The disc in {self.dev} is {disc['profile'][1]}, not a {names[family]}"
                       f" disc: use --media {render.base_family(disc['family'])} or put the calibration disc in.")
        if disc.get("state") == "blank" or not int(disc.get("written_sectors") or 0):
            raise Stop(f"The disc in {self.dev} is blank: there is nothing to time. Burn the random calibration ISO first.")
        disc["_model"] = " ".join(f"{prof.get('vendor', '')} {prof.get('product', '')}".split())
        disc["_firmware"] = prof.get("revision", "")
        return disc

    def identity(self, disc: dict[str, Any]) -> dict[str, Any]:
        return {"drive": disc.get("_model") or "MOCK DRIVE", "firmware": disc.get("_firmware") or "",
                "disc": disc.get("mid") or ""}

    def media(self) -> str:
        """--media as dvd | bd | cd (the real tool's default is dvd)."""
        m = self.opts.get("--media")
        return m if m in ("bd", "cd") else "dvd"

    # ------------------------------------------------------------ subcommands
    def info(self) -> int:
        out(render.discprobe_info(self.child.state.snapshot(), self.dev).rstrip("\n"))
        return 0

    def random(self) -> int:
        output = self.opts.get("--output")
        if not output:
            raise Stop("random needs --output", 2)
        bd = self.media() == "bd"
        sectors = _int(self.opts.get("--sectors"), {"bd": BD_RANDOM_SECTORS, "cd": CD_RANDOM_SECTORS}.get(self.media(), DVD_RANDOM_SECTORS))
        if bd and sectors > BD_RANDOM_SECTORS:
            raise Stop(f"{sectors:,} sectors do not fit on a single-layer Blu-ray ({BD_RANDOM_SECTORS:,}); lower --sectors")
        seed = _int(self.opts.get("--seed"), 1)
        with self.child.state.edit() as d:
            full = take_fault(d, "disk_full", "discprobe")
            log_event(d, "discprobe", f"random {sectors} sectors -> {os.path.basename(output)}")
        path = Path(output)
        out(f"Writing {path.resolve()}: {sectors} sectors of seeded random data")
        out(f"Random-mirror length: {sectors} sectors; random --sectors controls this file, not the geometric total "
            "or blank writable capacity.")
        size = sectors * 2048
        n = 20
        per = self.steps(RANDOM_S, n)
        with open(path, "wb") as fh:
            fh.write(random.Random(seed).randbytes(min(HEAD_BYTES, size)))
            for i in range(1, n + 1):
                self.wait(per)
                if full is not None and i >= int(full.get("at", 35)) * n // 100:
                    fh.flush()
                    out(f"OSError: [Errno 28] No space left on device: '{path}'")
                    self.event("random: disk full (fault)")
                    return 1
                fh.truncate(max(min(HEAD_BYTES, size), size * i // n))  # a sparse hole after the random head
                out(f"  {100 * i // n:3d}%  {size * i // n // 1_000_000} MB of {size // 1_000_000} MB")
            fh.truncate(size)
        if self.media() == "cd":  # the real disc-probe says this; the app hides it (it burns Mode 1 with xorriso)
            out(f"Burn with `cdrdao write --device {self.dev} {path.resolve()}.toc`: any other mode makes the picture textures come out as noise.")
        out("Burn it, then run `geo` on it.")
        out(f"ISO ready: {path.resolve()}")
        self.event("random: done")
        return 0

    def timing(self) -> int:
        disc = self.need_disc(self.media())
        out_dir = run_dir(self.opts.get("--out", "results"), "timing", self.dev)
        out(f"Timing {self.dev}: {disc.get('_model') or 'drive'}, {disc['profile'][1]}")
        n = 12
        per = self.steps(TIMING_S, n)
        rng = random.Random(zlib.crc32(out_dir.name.encode()))
        period = 20.75 + rng.uniform(-0.02, 0.02)
        for i in range(1, n + 1):
            self.wait(per)
            out(f"  target {i}/{n}: period {period + rng.gauss(0, 0.004):.4f} ms, jitter {abs(rng.gauss(0.03, 0.01)):.3f} ms")
        with open(out_dir / "events.csv", "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(["experiment", "label", "lba", "command", "fua", "t_start_ns", "t_end_ns",
                                     "duration_us", "status", "sense"])
        summary = {"period": {"rotation": {"mode": "CAV", "period_ms": round(period, 5)}},
                   "identity": self.identity(disc), "device": self.dev, "mock": True,
                   "args": {"drive": self.dev, "speed": self.opts.get("--speed"), "out": str(out_dir.parent)}}
        _write_json(out_dir / "summary.json", summary)
        out(f"\nRaw events and summary: {out_dir.resolve()}")
        self.event(f"timing done: {out_dir.name}")
        return 0

    def geo(self) -> int:
        if self.media() == "cd":
            return self.geo_cd()
        bd = self.media() == "bd"
        disc = self.need_disc("bd" if bd else "dvd")
        with self.child.state.edit() as d:
            medium = take_fault(d, "geo_medium_error", "discprobe")
        if medium is None and (disc.get("medium_errors") or disc.get("type") == "scratched"):
            medium = {}
        out_dir = run_dir(self.opts.get("--out", "results"), "geo", self.dev)
        summary = json.loads((BD_SUMMARY if bd else DVD_SUMMARY).read_text(encoding="utf-8"))
        rows = [] if bd else list(csv.DictReader(DVD_TARGETS.open(encoding="utf-8")))
        n = int(summary["fit"].get("rungs") or 24) if bd else len(rows)
        per = self.steps(GEO_BD_S if bd else GEO_DVD_S, n)
        rng = random.Random(zlib.crc32(out_dir.name.encode()))
        speed = self.opts.get("--speed")
        out(f"Measuring {'Blu-ray (angle method)' if bd else 'DVD (angle ladder)'} on {self.dev}"
            + (f" at {speed} kB/s" if speed else ""))
        stop_at = max(1, int(float((medium or {}).get("at", 40)) * n / 100)) if medium is not None else None
        for i in range(1, n + 1):
            self.wait(per)
            if stop_at is not None and i >= stop_at:
                return self.geo_stopped(out_dir, summary, disc, i, n)
            if bd:
                out(f"  rung {i}/{n}: LBA {214759 + i * 469_000}, angle {rng.uniform(0, 360):7.3f} deg")
            else:
                r = rows[i - 1]
                out(f"  rung {i}/{n}: LBA {r['lba']}, phase {float(r['phase_deg']):7.3f} deg, "
                    f"sigma {float(r['sigma_deg']):.3f} deg")
        fit = summary["fit"]
        if not bd:  # a few hundredths of a micrometre of spread between runs, never identical
            fit["v"] = fit["v"] * (1 + rng.uniform(-2e-5, 2e-5))
        summary["identity"] = self.identity(disc)
        summary.setdefault("setup", {})["last_lba"] = int(disc.get("written_sectors") or 1) - 1
        args = dict(summary.get("args") or {})
        args.update(drive=self.dev, out=str(out_dir.parent), media="bd" if bd else "dvd")
        if speed:
            args["speed"] = _int(speed, 0)
            summary.setdefault("read_speed", {})["requested_kBps"] = args["speed"]
        summary["args"] = args
        summary["mock"] = True
        _write_json(out_dir / "summary.json", summary)
        if rows:
            with open(out_dir / "targets.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
        out(f"Fit: u={fit['u']:.8f}, v={fit['v']:.10f}; chi2/dof {fit.get('chi2_per_dof', 0):.3f}")
        out(f"targets.csv, summary.json, events.csv: {out_dir.resolve()}")
        self.event(f"geo done: {out_dir.name}")
        return 0

    def geo_cd(self) -> int:
        """`geo --media cd`: a CD-shaped run (a fit over the 24.5-56.8 mm ring of the written part, 1.6 um pitch)."""
        disc = self.need_disc("cd")
        with self.child.state.edit() as d:
            medium = take_fault(d, "geo_medium_error", "discprobe")
        if medium is None and (disc.get("medium_errors") or disc.get("type") == "scratched"):
            medium = {}
        out_dir = run_dir(self.opts.get("--out", "results"), "geo", self.dev)
        n = CD_GEO_POINTS
        per = self.steps(GEO_CD_S, n)
        rng = random.Random(zlib.crc32(out_dir.name.encode()))
        last = max(1, int(disc.get("written_sectors") or 1) - 1)
        speed = self.opts.get("--speed")
        out(f"Measuring CD (angle ladder) on {self.dev}" + (f" at {speed} kB/s" if speed else ""))
        rows = [{"lba": last * i // n, "phase_deg": round(rng.uniform(-180, 180), 3), "sigma_deg": round(rng.uniform(0.01, 0.06), 3)}
                for i in range(1, n + 1)]
        stop_at = max(1, int(float((medium or {}).get("at", 40)) * n / 100)) if medium is not None else None
        for i in range(1, n + 1):
            self.wait(per)
            if stop_at is not None and i >= stop_at:
                return self.geo_stopped(out_dir, {"fit": {}}, disc, i, n)
            r = rows[i - 1]
            out(f"  rung {i}/{n}: LBA {r['lba']}, phase {r['phase_deg']:7.3f} deg, sigma {r['sigma_deg']:.3f} deg")
        fit = {"media": "cd", "model": "cav", "u": 1.0 + rng.uniform(-1e-3, 1e-3), "v": CD_R0_MM * (1 + rng.uniform(-2e-3, 2e-3)),
               "r0_mm_at_bit": CD_R0_MM, "rungs": n, "chi2_per_dof": round(rng.uniform(0.8, 1.3), 3),
               "pitch_um_estimate": 1.6}
        args = {"drive": self.dev, "out": str(out_dir.parent), "media": "cd"}
        if speed:
            args["speed"] = _int(speed, 0)
        summary = {"fit": fit, "identity": self.identity(disc), "setup": {"last_lba": last}, "args": args, "mock": True}
        _write_json(out_dir / "summary.json", summary)
        with open(out_dir / "targets.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        out(f"Fit: u={fit['u']:.8f}, v={fit['v']:.10f}; chi2/dof {fit['chi2_per_dof']:.3f}")
        out(f"targets.csv, summary.json, events.csv: {out_dir.resolve()}")
        self.event(f"geo (cd) done: {out_dir.name}")
        return 0

    def geo_stopped(self, out_dir: Path, summary: dict[str, Any], disc: dict[str, Any], i: int, n: int) -> int:
        lba = 214759 + i * 97_000
        for k in range(3):
            out(f"  read error at LBA {lba + k * 16}: {MEDIUM_ERROR}")
        reason = f"{MEDIUM_ERROR} at LBA {lba}: the disc cannot be read here (scratched or a bad burn)"
        stopped = {k: v for k, v in summary.items() if k not in ("fit", "cache")}
        stopped.update(stopped=reason, identity=self.identity(disc), mock=True, rungs_done=i - 1)
        _write_json(out_dir / "summary.json", stopped)
        _write_json(out_dir / "failure.json", {"reason": reason, "rung": i, "of": n})
        out(f"Stopped: {reason}")
        out("It stopped early, so `--geo latest` won't use these. Don't burn from them.")
        self.event(f"geo stopped: medium error at rung {i}/{n}")
        return 1

    def disexport(self) -> int:
        geo = self.opts.get("--geo")
        if not geo:
            raise Stop("disexport needs --geo", 2)
        path = self.find_geo(geo)
        summary = json.loads((path / "summary.json").read_text(encoding="utf-8"))
        fit = summary.get("fit") or {}
        if not fit:
            raise Stop(f"{path / 'summary.json'} is not the summary.json of a geo run (it has no geometry fit)")
        cd = fit.get("media") == "cd"
        bd = not cd and (fit.get("media") == "bd" or fit.get("model") == "clv")
        kind = "cd" if cd else ("bd" if bd else "dvd")
        if self.opts.get("--media") and self.opts["--media"] != kind:
            raise Stop(f"--media {self.opts['--media']} does not match {geo}, which measured a "
                       f"{ {'cd': 'CD', 'bd': 'Blu-ray', 'dvd': 'DVD'}[kind] }")
        sectors = _int(self.opts.get("--sectors"), 0)
        if not sectors:
            raise Stop("A preset needs --sectors: the capacity of your disc (`info` prints it)")
        out("Preparing the design and image data; this may take a few seconds...")
        self.wait(self.child.state.scaled(4.0))
        rng = random.Random(zlib.crc32(path.name.encode()))
        r0 = float((fit.get("dis_equivalent") or {}).get("inner_radius_mm") or fit.get("r0_mm_at_bit") or AZO["innerRadiusMm"])
        if cd:
            r_end = math.sqrt(r0 * r0 + (CD_R_END_MM ** 2 - CD_R0_MM ** 2) * sectors / CD_FULL_SECTORS)
            preset = {"id": self.opts.get("--id") or "discprobe-cd",
                      "displayName": self.opts.get("--name") or "CD (drive-timing calibration)",
                      "sectors": sectors, "innerRadiusMm": r0, "outerRadiusMm": r_end,
                      "linearVelocityMmPerSecond": 1200.0}
        elif bd:
            pitch = float((fit.get("dis_equivalent") or {}).get("pitch_um_estimate") or 0.32)
            preset = {"id": self.opts.get("--id") or "discprobe-bd",
                      "displayName": self.opts.get("--name") or "Blu-ray (drive-timing calibration)",
                      "totalSectors": sectors, "innerRadiusMm": r0,
                      "outerRadiusMm": math.sqrt(r0 * r0 + pitch * 1e-3 * BD_SECTOR_TRACK_MM * sectors / math.pi),
                      "channelBitLengthNm": 74.5}
        else:
            shift = r0 - AZO["innerRadiusMm"]
            preset = {"id": self.opts.get("--id") or "discprobe-dvd-r",
                      "displayName": self.opts.get("--name") or "DVD-R (drive-timing calibration)",
                      "description": "Drive-timing calibration (discprobe, mock drive); fitted over 25.8-54.4 mm",
                      "totalSectors": sectors, "innerRadiusMm": r0, "outerRadiusMm": AZO["outerRadiusMm"] + shift,
                      "channelBitLengthNm": 133.3,
                      "pitchLinear": AZO["pitchLinear"] * (1 + rng.uniform(-0.05, 0.05)),
                      "pitchQuadratic": AZO["pitchQuadratic"] * (1 + rng.uniform(-0.05, 0.05)),
                      "pitchCubic": AZO["pitchCubic"] * (1 + rng.uniform(-0.05, 0.05))}
        doc = {"preset": preset,
               "fit": {**{k: preset[k] for k in ("innerRadiusMm", "outerRadiusMm")},
                       "fit_range_mm": [25.8, 54.4], "max_angle_diff_deg": round(rng.uniform(0.0005, 0.002), 4),
                       "rms_angle_diff_deg": round(rng.uniform(0.0001, 0.0005), 4)},
               "source": {"geo": str(path / "summary.json"), "correction": self.opts.get("--correction"),
                          "mock": True}}
        output = self.opts.get("--output") or (None if "--install" in self.flags else "dis_preset.json")
        if output:
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            _write_json(Path(output), doc)
        if cd or bd:
            out(f"inner {preset['innerRadiusMm']:.9f} mm, outer {preset['outerRadiusMm']:.9f} mm, {sectors} sectors")
        else:
            out(f"inner {preset['innerRadiusMm']:.9f} mm, outer {preset['outerRadiusMm']:.9f} mm, pitch shape "
                f"{preset['pitchLinear']:.3e} {preset['pitchQuadratic']:.3e} {preset['pitchCubic']:.3e}")
            out(f"angle difference to the measured map over 25.8-54.4 mm: max {doc['fit']['max_angle_diff_deg']:.4f} deg,"
                f" rms {doc['fit']['rms_angle_diff_deg']:.4f} deg")
        if output:
            out(f"DiscImageStudio {'CD' if cd else ('Blu-ray' if bd else 'DVD')} preset object in {Path(output).resolve()} (key 'preset')")
        if "--install" in self.flags:
            self.install(preset, bd, cd)
        self.event(f"disexport: {preset['id']} from {path.name}")
        return 0

    def photo(self) -> int:
        """`photo --run DIR --media cd|dvd --manual-l MM`: the manual along-track L, saved next to the run's summary.json
        (the real file also carries the run's hash and drive; disexport reads it back). Photos are not faked."""
        run, media, l_mm = self.opts.get("--run"), self.opts.get("--media"), self.opts.get("--manual-l")
        if not run or media not in ("cd", "dvd") or l_mm is None:
            raise Stop("the mock drive's photo only takes --run DIR --media cd|dvd --manual-l MM", 2)
        if not (Path(run) / "summary.json").is_file():
            raise Stop(f"{run}: no summary.json there")
        _write_json(Path(run) / "photo-manual.json", {"policy": "manual-photo-l-v1", "origin": "manual-cli",
                                                      "media": media, "L_mm": float(l_mm)})
        out(f"Manual along-track L: {float(l_mm):+.6f} mm (manual-cli)")
        return 0

    def install(self, preset: dict[str, Any], bd: bool, cd: bool = False) -> None:
        """--install: add the preset to a DiscImageStudio presets document (schema 4), as the real tool does."""
        target = Path(self.opts.get("--dis-presets") or Path.home() / "Documents" / "DiscImageStudio" / "presets.json")
        try:
            doc = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = {}
        if not isinstance(doc, dict):
            doc = {}
        for key in ("cdPresets", "dvdPresets", "bluRayPresets", "disabledCdPresetIds", "disabledDvdPresetIds",
                    "disabledBluRayPresetIds"):
            doc.setdefault(key, [])
        doc["schemaVersion"] = 4
        key = "cdPresets" if cd else ("bluRayPresets" if bd else "dvdPresets")
        doc[key] = [p for p in doc[key] if not (isinstance(p, dict) and p.get("id") == preset["id"])] + [copy.deepcopy(preset)]
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_json(target, doc)
        out(f"Added preset '{preset['id']}' (\"{preset['displayName']}\") to {target}")

    def resolve(self) -> int:
        """What the server asks before a DVD export: the summary.json `--geo latest` would use."""
        out(str(self.find_geo("latest") / "summary.json"))
        return 0

    def polyfit(self) -> int:
        """tools/geo_polyfit.py --write-correction: a correction that changes nothing."""
        target = self.opts.get("--write-correction")
        if not target:
            raise Stop("polyfit needs --write-correction", 2)
        _write_json(Path(target), {"mock": True, "order": self.opts.get("--order", "quadratic"), "coefficients": [0.0, 0.0, 0.0]})
        return 0

    def find_geo(self, geo: str) -> Path:
        if geo.lower() != "latest":
            p = Path(geo)
            p = p.parent if p.name == "summary.json" else p
            if not (p / "summary.json").is_file():
                raise Stop(f"{geo}: no summary.json there")
            return p
        results = Path(self.opts.get("--out", "results"))
        runs = []
        for p in results.glob("geo-*") if results.is_dir() else []:
            if "geo-SIM-" in p.name or not (p / "summary.json").is_file():
                continue
            try:
                s = json.loads((p / "summary.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if s.get("fit") and not s.get("stopped"):
                runs.append(p)
        if not runs:
            raise Stop("No complete geo measurement in results/ yet: run geo on the burned calibration disc first.")
        return max(runs, key=lambda p: (p.stat().st_mtime, p.name))


def main(argv: Optional[list[str]] = None) -> int:
    child = Child("discprobe")
    try:
        sub, opts, flags = parse(list(sys.argv[1:] if argv is None else argv))
    except ValueError as exc:
        out(f"[mock] discprobe: {exc}")
        return 2
    probe = Probe(child, sub, opts, flags)
    handler = {"info": probe.info, "random": probe.random, "timing": probe.timing, "geo": probe.geo,
               "disexport": probe.disexport, "resolve": probe.resolve, "polyfit": probe.polyfit, "photo": probe.photo}.get(sub)
    if handler is None:
        out(f"[mock] discprobe: the mock drive has no `{sub}` (it fakes info, random, timing, geo, disexport and photo --manual-l)")
        return 2
    try:
        return handler()
    except Stop as exc:
        out(str(exc))
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
