#!/usr/bin/env python3
"""Collect the source code that goes with a built HoloBurn image (GPL / LGPL conditions).

Give it the image(s) of one release and it writes, for exactly what those images contain:

  holoburn-<ver>-gpl-source.tar.gz      HoloStudio3D at the pinned commit, our changes (cli-patch/), both
                                        Dockerfiles, build instructions, and disc-probe at its pinned commit
  holoburn-<ver>-debian-source-N.tar    the Debian source package of every Debian package installed in the
                                        images, at the exact installed source version (split under 2 GiB)
  holoburn-<ver>-wheel-source.tar       source of the LGPL/GPL libraries that Python wheels bundle
                                        (FFmpeg in opencv, GCC runtime libraries, libimagequant, FriBiDi)
  holoburn-<ver>-manifest.json          what is in the image and every file above, with sources and hashes
  holoburn-<ver>-SHA256SUMS             checksums of the files above

Usage:
  scripts/collect-sources.py --version 1.4.0 --out DIR --image holoburn:1.4.0 --image holoburn-worker:1.4.0

A release has both images for linux/amd64 and linux/arm64, and the archives must cover all four: the union of
their Debian source packages and bundled wheel libraries. Each is inspected on a machine of its own
architecture (no emulation), and the results are then handed to one run that collects:

  scripts/collect-sources.py --image <image> --inspect-only facts.json          (on each architecture)
  scripts/collect-sources.py --version 1.5.0 --out DIR --facts a.json --facts b.json ...

It needs docker, git and network access to the Debian archive (snapshot.debian.org as a fallback), GitHub,
PyPI, ffmpeg.org and the AlmaLinux and CentOS vaults. It stops with a non-zero exit code and a list of everything it could
not get; a release must not go out with a missing source. For an older image give --source-ref <tag> so the
Dockerfiles and cli-patch/ come from that tag, and --holostudio3d-ref if the image does not record the
HoloStudio3D commit (images before 1.2.0).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import io
import json
import lzma
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
UA = "holoburn-collect-sources (+https://github.com/Tymec/holoburn)"
DEBIAN = "https://deb.debian.org/debian"
DEBIAN_SECURITY = "https://deb.debian.org/debian-security"
SNAPSHOT = "https://snapshot.debian.org"
HOLOSTUDIO3D_URL = "https://github.com/drewmedina55-ux/HoloStudio3D.git"
DISC_PROBE_URL = "https://github.com/Ashley-QwQ/disc-probe.git"
ALMA_VAULT = "https://vault.almalinux.org/8.10/BaseOS/Source/Packages"
CENTOS_VAULT = "https://vault.centos.org/7.9.2009/os/Source/SPackages"
MAX_PART = int(1.9 * 1024**3)  # GitHub allows under 2 GiB per release file

# Files of the repository that go with the GPL archive (the ones that exist at --source-ref)
REPO_FILES = ["Dockerfile", "Dockerfile.worker", "cli-patch", "LICENSE", "THIRD-PARTY-NOTICES.md"]

# Libraries inside Python wheels (the <dist>.libs directories) whose licence asks for nothing beyond the
# notice that the wheel already carries (BSD, MIT, Zlib, FTL, IJG, public domain ...). Anything not listed
# here and not handled below stops the script, so a new bundled library gets a decision.
PERMISSIVE_LIBS = {
    "libaom", "libavif", "libdav1d", "libvpx", "libpng16", "libopenblasp", "libscipy_openblas64_",
    "libscipy_openblas", "libXau", "libbrotlicommon", "libbrotlidec", "libfreetype", "libharfbuzz",
    "libjpeg", "liblcms2", "liblzma", "libopenjp2", "libsharpyuv", "libtiff", "libwebp", "libwebpdemux",
    "libwebpmux", "libxcb", "libzstd",
}  # fmt: skip
FFMPEG_LIBS = {"libavcodec", "libavformat", "libavutil", "libavfilter", "libavdevice", "libswscale", "libswresample"}
GCC_LIBS = {"libgfortran", "libquadmath", "libgomp"}
# GCC libraries that a wheel took over from another wheel, which auditwheel names <lib>-<hash1>-<hash2>.so and
# does not list in the SBOM. <hash1> is the start of the sha256 of the original file, so it names one exact build:
# hash1 -> CentOS 7 source package (checked: same sha256 prefix and build ID as the file in the CentOS 7 rpm).
# These come with scipy's OpenBLAS (the scipy-openblas wheel, built on manylinux2014).
GRAFTED_GCC = {
    "040039e1": "gcc-libraries-8.3.1-2.1.1.el7.src.rpm",  # libgfortran, x86_64
    "daac5196": "gcc-libraries-8.3.1-2.1.1.el7.src.rpm",  # libgfortran, aarch64
    "96973f99": "gcc-4.8.5-44.el7.src.rpm",  # libquadmath, x86_64
}
# SBOM components (auditwheel / pillow) that are not copyleft and need no source
PERMISSIVE_COMPONENTS = {"openblas-threads", "libxau"}
COPYLEFT = re.compile(r"(^|[^A-Za-z])(A|L)?GPL", re.I)


def needs_source(expression: str) -> bool:
    """True if an SPDX-like expression forces a copyleft licence: some AND-term whose every OR-choice is GPL/LGPL.
    "MIT OR Apache-2.0 OR LGPL-2.1-or-later" is not (we take MIT); "MIT AND LGPL-2.1-or-later" is."""
    for term in expression.replace("(", "").replace(")", "").split(" AND "):
        if all(COPYLEFT.search(choice) for choice in term.split(" OR ")):
            return True
    return False


class Problems:
    def __init__(self):
        self.items: list[str] = []

    def add(self, msg: str):
        print(f"  MISSING: {msg}", file=sys.stderr)
        self.items.append(msg)


# ---------------------------------------------------------------------------------------------- helpers
def log(msg: str):
    print(msg, flush=True)


def run(cmd, **kw) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw).stdout


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def http_get(url: str, dest: Path | None = None, tries: int = 4) -> bytes | None:
    """GET url; return the bytes, or write them to dest and return None. Raises after the last try."""
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                if dest is None:
                    return r.read()
                tmp = dest.with_name(dest.name + ".part")
                with tmp.open("wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                tmp.replace(dest)
                return None
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            err: Exception = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            err = e
        time.sleep(2 * (n + 1))
    raise err


def docker_run(image: str, entrypoint: str, *args: str) -> str:
    return run(["docker", "run", "--rm", "--entrypoint", entrypoint, image, *args])


# ------------------------------------------------------------------------------------------ image facts
PY_INSPECT = r"""
import importlib.metadata as m, json, os, site
out = {"dists": [], "libs": {}}
for d in m.distributions():
    sboms = []
    for f in d.files or []:
        if "/sboms/" in str(f) and str(f).endswith(".json"):
            try:
                sboms.append(json.load(open(d.locate_file(f))))
            except Exception:
                pass
    out["dists"].append({"name": d.metadata["Name"], "version": d.version, "sboms": sboms})
for sp in site.getsitepackages():
    for e in sorted(os.listdir(sp)):
        if e.endswith(".libs") and os.path.isdir(os.path.join(sp, e)):
            out["libs"][e] = sorted(os.listdir(os.path.join(sp, e)))
print(json.dumps(out))
"""


def inspect_image(image: str) -> dict:
    info = json.loads(run(["docker", "image", "inspect", image]))[0]
    cfg = info["Config"]
    labels = cfg.get("Labels") or {}
    env = dict(e.split("=", 1) for e in cfg.get("Env") or [])
    dpkg = docker_run(image, "dpkg-query", "-W", "-f", "${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n")
    pkgs = [dict(zip(("binary", "version", "source", "source_version"), line.split("\t"))) for line in dpkg.splitlines() if line]
    osrel = docker_run(image, "cat", "/etc/os-release")
    codename = re.search(r"^VERSION_CODENAME=(\w+)", osrel, re.M)
    py = json.loads(docker_run(image, "python3", "-I", "-c", PY_INSPECT))
    disc_probe = None
    try:
        out = docker_run(image, "cat", "/usr/share/doc/holoburn/disc-probe/COMMIT").strip()
        disc_probe = out or None
    except subprocess.CalledProcessError:
        try:  # images before 1.5 kept the .git directory
            disc_probe = docker_run(image, "git", "-C", "/opt/disc-probe", "rev-parse", "HEAD").strip()
        except subprocess.CalledProcessError:
            pass
    return {
        "image": image,
        "platform": f"{info['Os']}/{info['Architecture']}",
        "id": info["Id"],
        "repo_digests": info.get("RepoDigests") or [],
        "holostudio3d_ref": labels.get("io.holoburn.holostudio3d.ref") or env.get("HOLOSTUDIO3D_REF") or None,
        "disc_probe_ref": disc_probe,
        "codename": codename.group(1) if codename else None,
        "debian_packages": pkgs,
        "python": py,
    }


# ----------------------------------------------------------------------------------------- GPL archive
def git_checkout(url: str, ref: str, dest: Path):
    dest.mkdir(parents=True)
    run(["git", "init", "-q", str(dest)])
    run(["git", "-C", str(dest), "fetch", "-q", "--depth", "1", url, ref])
    run(["git", "-C", str(dest), "checkout", "-q", "FETCH_HEAD"])
    head = run(["git", "-C", str(dest), "rev-parse", "HEAD"]).strip()
    if head != ref:
        raise RuntimeError(f"{url}: fetched {head}, wanted {ref}")
    shutil.rmtree(dest / ".git")


def cli_dockerfile(dockerfile: str, ref: str | None = None) -> str:
    """The dotnet-build stage of a Dockerfile, with the clone of HoloStudio3D replaced by a COPY of the
    copy in this archive, so the CLIs can be built from the archive alone (plus NuGet and the .NET SDK image)."""
    lines = dockerfile.splitlines()
    start = next(i for i, l in enumerate(lines) if re.match(r"FROM .* AS dotnet-build", l))  # ARG lines above it are kept
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("FROM ") and "dotnet-build" not in lines[i])
    stage = lines[start:end]
    if ref is None:
        ref = next(re.fullmatch(r"ARG HOLOSTUDIO3D_REF=(\S+)", l).group(1) for l in lines if l.startswith("ARG HOLOSTUDIO3D_REF="))
    stage = [l for l in stage if l != "ARG HOLOSTUDIO3D_REF" and not l.startswith("# Re-declared")]
    stage.insert(1, "ARG HOLOSTUDIO3D_REF")  # inherits the default declared above FROM
    stage = [f"ARG HOLOSTUDIO3D_REF={ref}", ""] + stage
    while stage[-1].startswith("#") or not stage[-1].strip():  # the next stage's heading comment
        stage.pop()
    out, i = [], 0
    replaced = False
    while i < len(stage):
        if stage[i].startswith("RUN git init") or re.match(r"RUN git clone .*HoloStudio3D", stage[i]):  # before 1.2.0: unpinned clone
            while stage[i].rstrip().endswith("\\"):
                i += 1
            i += 1
            out.append("COPY holostudio3d/ /src/HoloStudio3D/")
            # upstream's .gitattributes keeps .cs files in CRLF; our patches are LF, which only git apply inside
            # a repository can match against them (the real build applies them in a clone)
            out.append("RUN git -C /src/HoloStudio3D init -q")
            replaced = True
            continue
        # The SDK writes the git commit of a checkout into the programs' version string; this copy has no
        # history, so give it the commit explicitly. That makes the result identical to the image's programs.
        out.append(stage[i].replace("-p:PublishSingleFile=true", "-p:SourceRevisionId=$HOLOSTUDIO3D_REF -p:PublishSingleFile=true"))
        i += 1
    if not replaced:
        raise RuntimeError("the Dockerfile has no 'RUN git init' step for HoloStudio3D; update cli_dockerfile()")
    head = [
        "# Builds holostudio3d and disc-image-studio from the copy of HoloStudio3D in this archive, with the",
        "# patches in cli-patch/. Generated by scripts/collect-sources.py from the dotnet-build stage of",
        "# Dockerfile (the real images fetch the same commit from GitHub instead).",
        "#   docker build -f Dockerfile.cli --output type=local,dest=out .",
        "",
    ]
    return "\n".join(head + out).rstrip() + "\n\nFROM scratch AS cli-out\nCOPY --from=dotnet-build /out /\n"


BUILD_MD = """# Building HoloBurn {version} from this archive

This archive holds the source for the GPL-licensed programs in the HoloBurn Docker images
(ghcr.io/tymec/holoburn and ghcr.io/tymec/holoburn-worker), version {version}.

| Directory / file | What it is |
| --- | --- |
| `holostudio3d/` | HoloStudio3D and DiscImageStudio, upstream commit `{hs3d}`, GPL-3.0-or-later. Unmodified; our changes are in `cli-patch/` |
| `cli-patch/` | Our changes to it (GPL-3.0-or-later, see `cli-patch/NOTICE.md`): applied on top of `holostudio3d/` by the Dockerfiles |
| `disc-probe/` | disc-probe, upstream commit `{dp}`, GPL-3.0-or-later, unmodified (main image only) |
| `Dockerfile`, `Dockerfile.worker` | How the two images are built (these fetch the same two commits from GitHub) |
| `Dockerfile.cli` | The same build of the two command line programs, using the copies in this archive |
| `THIRD-PARTY-NOTICES.md`, `LICENSE` | Notices; HoloBurn itself is MIT |
| `collect-sources.py` | The script that made this archive |
| `SOURCE-COMMITS.txt` | The two commits above, one per line |

Also attached to the same release, covering the images of both architectures: the Debian source packages of every Debian package in the images
(`holoburn-{version}-debian-source-*.tar`), the source of GPL/LGPL libraries bundled in Python wheels
(`holoburn-{version}-wheel-source.tar`), `holoburn-{version}-manifest.json` and `holoburn-{version}-SHA256SUMS`.

## Build the two programs from this archive

    docker build -f Dockerfile.cli --output type=local,dest=out .

`out/holostudio3d/holostudio3d` and `out/disc-image-studio/disc-image-studio` are the programs the
images contain. The images are published for linux/amd64 and linux/arm64, and the build makes the programs
for the architecture it runs on (BuildKit sets `TARGETARCH`), so build on the one you want. The build uses the `mcr.microsoft.com/dotnet/sdk:10.0` image (the .NET SDK is MIT) and
downloads the NuGet packages it needs (StbImageSharp, StbImageWriteSharp and the .NET runtime pack) from
nuget.org; those are permissively licensed and are not part of this archive. With the same SDK image
version the two programs come out byte for byte the same as the ones in the images (checked on x86-64).

## Build the images

From a checkout of https://github.com/Tymec/holoburn at tag v{version}:

    docker build -t holoburn .
    docker build -f Dockerfile.worker -t holoburn-worker .

The Dockerfiles fetch HoloStudio3D and disc-probe at the commits listed above. If those servers are gone,
replace the `git fetch` step of the Dockerfile by a `COPY` of the directories in this archive, as
`Dockerfile.cli` does.
"""


def build_gpl_archive(args, facts, out_dir: Path, work: Path, problems: Problems) -> dict:
    hs3d = args.holostudio3d_ref or next(f["holostudio3d_ref"] for f in facts)
    dps = {f["disc_probe_ref"] for f in facts if f["disc_probe_ref"]}
    if len(dps) > 1:
        raise SystemExit(f"images disagree on the disc-probe commit: {sorted(dps)}")
    dp = next(iter(dps), None)
    name = f"holoburn-{args.version}-gpl-source"
    root = work / name
    root.mkdir(parents=True)
    log(f"GPL archive: HoloStudio3D {hs3d}, disc-probe {dp or '(not in these images)'}")
    git_checkout(HOLOSTUDIO3D_URL, hs3d, root / "holostudio3d")
    if dp:
        git_checkout(DISC_PROBE_URL, dp, root / "disc-probe")
    # Our files, at the tag (or ref) the image was built from
    listed = run(["git", "-C", str(REPO), "ls-tree", "--name-only", args.source_ref]).split()
    want = [p for p in REPO_FILES if p in listed]
    for need in ("Dockerfile", "cli-patch"):
        if need not in want:
            raise SystemExit(f"{args.source_ref} has no {need}")
    tar = subprocess.run(["git", "-C", str(REPO), "archive", args.source_ref, *want], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(root, filter="data")
    for extra in ("LICENSE", "THIRD-PARTY-NOTICES.md"):  # older tags lack some; the current ones apply
        if not (root / extra).exists() and (REPO / extra).exists():
            shutil.copy(REPO / extra, root / extra)
    shutil.copy(Path(__file__).resolve(), root / "collect-sources.py")
    (root / "Dockerfile.cli").write_text(cli_dockerfile((root / "Dockerfile").read_text(), hs3d))
    (root / "SOURCE-COMMITS.txt").write_text(f"HoloStudio3D {hs3d}\n" + (f"disc-probe {dp}\n" if dp else ""))
    (root / "BUILD.md").write_text(BUILD_MD.format(version=args.version, hs3d=hs3d, dp=dp or "(not in these images)"))
    pinned = re.search(r"^ARG HOLOSTUDIO3D_REF=([0-9a-f]{40})$", (root / "Dockerfile").read_text(), re.M)
    if pinned and pinned.group(1) != hs3d and not args.holostudio3d_ref:
        problems.add(f"Dockerfile at {args.source_ref} pins HoloStudio3D {pinned.group(1)} but the image says {hs3d}")
    dest = out_dir / f"{name}.tar.gz"
    run(["tar", "-C", str(work), "--sort=name", "--owner=0", "--group=0", "--numeric-owner", "-czf", str(dest), name])
    shutil.rmtree(root)
    return {"holostudio3d": hs3d, "disc_probe": dp, "file": dest.name}


# -------------------------------------------------------------------------------------- Debian archive
def parse_sources(text: str, wanted: set[tuple[str, str]]) -> dict:
    """Stanzas of a Debian Sources index for the wanted (source, version) pairs -> directory and files."""
    found = {}
    for stanza in text.split("\n\n"):
        m = re.search(r"^Package: (\S+)\n", stanza, re.M)
        v = re.search(r"^Version: (\S+)$", stanza, re.M)
        if not (m and v and (m.group(1), v.group(1)) in wanted):
            continue
        d = re.search(r"^Directory: (\S+)$", stanza, re.M).group(1)
        block = re.search(r"^Checksums-Sha256:\n((?: .*\n?)+)", stanza, re.M)
        files = {}
        for line in block.group(1).splitlines():
            sha, size, fname = line.split()
            files[fname] = {"sha256": sha, "size": int(size)}
        found[(m.group(1), v.group(1))] = {"directory": d, "files": files}
    return found


def parse_dsc_checksums(dsc: str) -> dict[str, str]:
    block = re.search(r"^Checksums-Sha256:\n((?: .*\n?)+)", dsc, re.M)
    if not block:
        return {}
    return {line.split()[2]: line.split()[0] for line in block.group(1).splitlines()}


def load_indexes(codename: str, wanted: set, cache: Path) -> dict:
    found: dict = {}
    for base, suite in ((DEBIAN, codename), (DEBIAN, f"{codename}-updates"), (DEBIAN_SECURITY, f"{codename}-security")):
        for comp in ("main",):
            url = f"{base}/dists/{suite}/{comp}/source/Sources.xz"
            try:
                raw = http_get(url)
            except urllib.error.HTTPError:
                continue
            text = lzma.decompress(raw).decode("utf-8", "replace")
            for key, val in parse_sources(text, wanted - set(found)).items():
                val["base"] = base
                found[key] = val
            log(f"  index {suite}/{comp}: {len(found)}/{len(wanted)} source packages located")
    return found


def fetch_from_archive(key, entry, dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    for fname, meta in entry["files"].items():
        target = dest / fname
        http_get(f"{entry['base']}/{entry['directory']}/{fname}", target)
        if sha256_file(target) != meta["sha256"]:
            raise RuntimeError(f"{fname}: sha256 differs from the Sources index")


def fetch_from_snapshot(key, dest: Path):
    src, ver = key
    dest.mkdir(parents=True, exist_ok=True)
    meta = json.loads(http_get(f"{SNAPSHOT}/mr/package/{src}/{ver}/srcfiles?fileinfo=1"))
    hashes = [h["hash"] for h in meta["result"]]
    if not hashes:
        raise RuntimeError("snapshot.debian.org lists no source files")
    for h in hashes:
        info = meta["fileinfo"][h][0]
        target = dest / info["name"]
        http_get(f"{SNAPSHOT}/file/{h}", target)
        if hashlib.sha1(target.read_bytes()).hexdigest() != h:
            raise RuntimeError(f"{info['name']}: sha1 differs from snapshot.debian.org")
    dsc = next(dest.glob("*.dsc"))
    for fname, sha in parse_dsc_checksums(dsc.read_text(errors="replace")).items():
        if not (dest / fname).exists() or sha256_file(dest / fname) != sha:
            raise RuntimeError(f"{fname}: missing or differs from the .dsc")


def fetch_one(key, entry, dest: Path):
    errors = []
    if entry:
        try:
            fetch_from_archive(key, entry, dest)
            return "archive"
        except Exception as e:  # noqa: BLE001
            errors.append(f"archive: {e}")
            shutil.rmtree(dest, ignore_errors=True)
    try:
        fetch_from_snapshot(key, dest)
        return "snapshot"
    except Exception as e:  # noqa: BLE001
        errors.append(f"snapshot: {e}")
        shutil.rmtree(dest, ignore_errors=True)
    raise RuntimeError("; ".join(errors))


def split_volumes(sizes: dict[str, int], limit: int) -> list[list[str]]:
    """Greedy packing of whole source packages into volumes under limit bytes."""
    volumes: list[tuple[int, list[str]]] = []
    for key, size in sorted(sizes.items(), key=lambda kv: -kv[1]):
        if size > limit:
            raise RuntimeError(f"{key} alone is {size} bytes, over the {limit} limit")
        for i, (used, items) in enumerate(volumes):
            if used + size <= limit:
                volumes[i] = (used + size, items + [key])
                break
        else:
            volumes.append((size, [key]))
    return [sorted(items) for _, items in volumes]


def debian_sources(facts) -> tuple[dict, dict]:
    """The union over all images: (source, version) -> binary packages, and -> the platforms that have it."""
    binaries: dict[tuple[str, str], set] = {}
    platforms: dict[tuple[str, str], set] = {}
    for f in facts:
        for p in f["debian_packages"]:
            key = (p["source"], p["source_version"])
            binaries.setdefault(key, set()).add(p["binary"])
            platforms.setdefault(key, set()).add(f["platform"])
    return binaries, platforms


def build_debian_archive(args, facts, out_dir: Path, work: Path, problems: Problems) -> dict:
    codenames = {f["codename"] for f in facts}
    if len(codenames) != 1 or None in codenames:
        raise SystemExit(f"images must be on the same Debian release, got {codenames}")
    codename = codenames.pop()
    sources, platforms = debian_sources(facts)
    log(f"Debian ({codename}): {sum(len(f['debian_packages']) for f in facts)} installed packages, {len(sources)} source packages")
    index = load_indexes(codename, set(sources), work)
    root = work / "debian-source"
    root.mkdir()
    cache = Path(args.cache) if args.cache else None
    results, sizes = {}, {}

    def job(key):
        dest = root / f"{key[0]}_{key[1].replace(':', '%3a')}"
        if cache and (cache / dest.name).is_dir():
            shutil.copytree(cache / dest.name, dest)
            return key, "cache", None
        try:
            where = fetch_one(key, index.get(key), dest)
            if cache:
                shutil.copytree(dest, cache / dest.name)
            return key, where, None
        except Exception as e:  # noqa: BLE001
            return key, None, str(e)

    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for n, (key, where, err) in enumerate(ex.map(job, sorted(sources)), 1):
            if err:
                problems.add(f"Debian source {key[0]} {key[1]}: {err}")
                continue
            d = root / f"{key[0]}_{key[1].replace(':', '%3a')}"
            files = {p.name: sha256_file(p) for p in sorted(d.iterdir())}
            if not any(n.endswith(".dsc") for n in files):
                problems.add(f"Debian source {key[0]} {key[1]}: no .dsc")
            sizes[d.name] = sum(p.stat().st_size for p in d.iterdir())
            results[d.name] = {"source": key[0], "version": key[1], "from": where, "binaries": sorted(sources[key]), "platforms": sorted(platforms[key]), "files": files}
            if n % 25 == 0:
                log(f"  {n}/{len(sources)} fetched")
    if problems.items:
        return {}
    volumes = split_volumes(sizes, MAX_PART)
    files_out = []
    (root / "PACKAGES.json").write_text(json.dumps(results, indent=1, sort_keys=True))
    for i, items in enumerate(volumes, 1):
        name = f"holoburn-{args.version}-debian-source-{i}.tar"
        dest = out_dir / name
        with tarfile.open(dest, "w") as t:
            for item in items + (["PACKAGES.json"] if i == 1 else []):
                t.add(root / item, arcname=f"debian-source/{item}", filter=_zero_owner)
        files_out.append(name)
        log(f"  {name}: {dest.stat().st_size / 1024**2:.0f} MiB, {len(items)} source packages")
    shutil.rmtree(root)
    every = {f["platform"] for f in facts}
    only = {f"{src} {ver}": sorted(on) for (src, ver), on in sorted(platforms.items()) if on != every}
    return {"codename": codename, "source_packages": results, "platform_specific": only, "files": files_out}


def _zero_owner(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


# ----------------------------------------------------------------------------------------- wheel libs
def lib_stem(filename: str) -> str:
    return filename.split("-")[0] if "-" in filename else filename.split(".so")[0]


def sbom_components(facts) -> list[dict]:
    out = []
    for f in facts:
        for d in f["python"]["dists"]:
            for sbom in d["sboms"]:
                for c in sbom.get("components", []):
                    lic = [
                        (x.get("license") or {}).get("id") or (x.get("license") or {}).get("name") or x.get("expression") or ""
                        for x in c.get("licenses", [])
                    ]
                    out.append({"dist": d["name"], "name": c.get("name", ""), "version": c.get("version"), "license": " AND ".join(x for x in lic if x)})
    return out


def plan_wheel_sources(facts, problems: Problems) -> list[dict]:
    """Decide, for what the wheels bundle, which sources must be kept. Anything unknown is a problem.
    Each image is looked at on its own (the wheels of the two architectures differ); the plan is the union."""
    items: dict[str, dict] = {}

    def keep(key: str, platform: str, **info) -> dict:
        it = items.setdefault(key, {**info, "platforms": []})
        if platform not in it["platforms"]:
            it["platforms"] = sorted([*it["platforms"], platform])
        return it

    for f in facts:
        platform = f["platform"]
        comps = sbom_components([f])
        dists = {d["name"].lower().replace("_", "-"): d["version"] for d in f["python"]["dists"]}
        for c in comps:
            n = c["name"].lower()
            v = c["version"]
            if n in GCC_LIBS and v:
                keep(f"gcc-{v}.src.rpm", platform, what=f"GCC runtime libraries ({c['name']}, from {c['dist']})", url=f"{ALMA_VAULT}/gcc-{v}.src.rpm")
            elif n == "fribidi":
                keep(f"fribidi-{v}.tar.xz", platform, what="FriBiDi (LGPL-2.1+, Pillow)", url=f"https://github.com/fribidi/fribidi/releases/download/v{v}/fribidi-{v}.tar.xz")
            elif n == "libimagequant":
                keep(f"libimagequant-{v}.tar.gz", platform, what="libimagequant (GPL-3.0+, Pillow)", url=f"https://github.com/ImageOptim/libimagequant/archive/refs/tags/{v}.tar.gz")
            elif needs_source(c["license"]) and n not in PERMISSIVE_COMPONENTS:
                problems.add(f"{platform}: wheel {c['dist']} bundles {c['name']} {v} ({c['license']}): no source recipe in collect-sources.py")
        # an SBOM only speaks for its own wheel's <dist>.libs directory
        sbom_names = {(c["dist"].lower().replace("_", "-"), c["name"].lower()) for c in comps}
        for libdir, libs in f["python"]["libs"].items():
            for lib in libs:
                stem = lib_stem(lib)
                if stem in PERMISSIVE_LIBS:
                    continue
                if stem in GCC_LIBS:
                    grafted = re.match(rf"{stem}-([0-9a-f]{{8}})-[0-9a-f]{{8}}\.so", lib)
                    if grafted:
                        srpm = GRAFTED_GCC.get(grafted.group(1))
                        if srpm:
                            keep(srpm, platform, what=f"GCC runtime libraries ({stem}, copied from another wheel)", url=f"{CENTOS_VAULT}/{srpm}")
                        else:
                            problems.add(f"{platform}: {libdir}/{lib}: GCC runtime library copied from another wheel, not in GRAFTED_GCC in collect-sources.py")
                    elif (libdir.removesuffix(".libs").lower().replace("_", "-"), stem) not in sbom_names:
                        problems.add(f"{platform}: {libdir}/{lib}: GCC runtime library without an SBOM entry that gives its version")
                elif stem in FFMPEG_LIBS:
                    ver = next((v for k, v in dists.items() if k.startswith("opencv-python")), None)
                    if not ver:
                        problems.add(f"{platform}: {libdir}/{lib}: FFmpeg library but no opencv distribution found")
                    else:
                        it = keep(f"ffmpeg::opencv-{ver}", platform, what=f"FFmpeg (LGPL-2.1+, bundled by opencv-python {ver})", opencv_version=ver, libs={})
                        have = it["libs"].setdefault(platform, [])
                        if f"{libdir}/{lib}" not in have:
                            have.append(f"{libdir}/{lib}")
                else:
                    problems.add(f"{platform}: {libdir}/{lib}: bundled library with no decision in collect-sources.py (permissive list or a source recipe)")
    return [{"name": k, **v} for k, v in sorted(items.items())]


# How the opencv sdist names the build recipes of the two architectures
RECIPE_ARCH = {"linux/amd64": "x86_64", "linux/arm64": "aarch64"}


def recipe_ffmpeg_versions(keep: dict[str, bytes], platforms) -> dict[str, list[str]]:
    """FFmpeg version -> the platforms whose opencv wheel was built with it, from the sdist's build recipes."""
    found: dict[str, list[str]] = {}
    for platform in sorted(platforms):
        arch = RECIPE_ARCH.get(platform)
        for rel in (f"docker/manylinux_2_28/Dockerfile_{arch}", f"docker/manylinux2014/Dockerfile_{arch}"):
            m = re.search(r"^ARG FFMPEG_VERSION=(\S+)", keep.get(rel, b"").decode(), re.M)
            if m:
                found.setdefault(m.group(1), []).append(platform)
                break
        else:
            raise RuntimeError(f"no FFMPEG_VERSION for {platform} in the opencv sdist's Dockerfiles")
    return found


def opencv_recipe(version: str, work: Path) -> dict[str, bytes]:
    """The build recipes and licence files of the opencv sdist."""
    meta = json.loads(http_get(f"https://pypi.org/pypi/opencv-python-headless/{version}/json"))
    sdist = next(u for u in meta["urls"] if u["packagetype"] == "sdist")
    tgz = work / "opencv-sdist.tar.gz"
    http_get(sdist["url"], tgz)
    if sha256_file(tgz) != sdist["digests"]["sha256"]:
        raise RuntimeError("opencv sdist sha256 differs from PyPI")
    keep: dict[str, bytes] = {}
    with tarfile.open(tgz) as t:
        for m in t:
            rel = m.name.split("/", 1)[-1]
            if m.isfile() and re.fullmatch(r"docker/manylinux[^/]*/Dockerfile_(x86_64|aarch64)|LICENSE(-3RD-PARTY)?\.txt", rel):
                keep[rel] = t.extractfile(m).read()
    tgz.unlink()
    return keep


def build_wheel_archive(args, facts, out_dir: Path, work: Path, problems: Problems) -> dict:
    plan = plan_wheel_sources(facts, problems)
    root = work / "wheel-source"
    root.mkdir()
    entries = []
    for item in plan:
        try:
            if item["name"].startswith("ffmpeg::"):
                keep = opencv_recipe(item["opencv_version"], work)
                rec = root / f"opencv-{item['opencv_version']}-build-recipe"
                rec.mkdir()
                for rel, data in keep.items():
                    (rec / rel.replace("/", "_")).write_bytes(data)
                for ffver, on in recipe_ffmpeg_versions(keep, item["platforms"]).items():
                    fname = f"ffmpeg-{ffver}.tar.gz"
                    dest = root / fname
                    http_get(f"https://ffmpeg.org/releases/{fname}", dest)
                    with tarfile.open(dest) as t:  # the libavcodec major version must match the bundled library
                        h = t.extractfile(f"ffmpeg-{ffver}/libavcodec/version_major.h").read().decode()
                    major = re.search(r"LIBAVCODEC_VERSION_MAJOR\s+(\d+)", h).group(1)
                    libs = {p: item["libs"][p] for p in on}
                    for lib in (x for names in libs.values() for x in names):
                        if "/libavcodec" in lib and not re.search(rf"\.so\.{major}\.", lib):
                            raise RuntimeError(f"FFmpeg {ffver} has libavcodec {major}, the wheel has {lib}")
                    entries.append({**item, "platforms": on, "libs": libs, "file": fname, "version": ffver, "sha256": sha256_file(dest), "url": f"https://ffmpeg.org/releases/{fname}"})
            else:
                dest = root / item["name"]
                http_get(item["url"], dest)
                entries.append({**item, "file": item["name"], "sha256": sha256_file(dest)})
        except Exception as e:  # noqa: BLE001
            problems.add(f"wheel source {item['name']}: {e}")
    if problems.items:
        return {}
    name = f"holoburn-{args.version}-wheel-source.tar"
    if entries:
        with tarfile.open(out_dir / name, "w") as t:
            t.add(root, arcname="wheel-source", filter=_zero_owner)
        files = [name]
    else:
        files = []
    shutil.rmtree(root)
    return {"sources": entries, "files": files}


# ------------------------------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", help="release version without the v, e.g. 1.4.0")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--image", action="append", default=[], help="a built image to inspect; repeat for the worker image")
    ap.add_argument("--facts", action="append", default=[], type=Path, help="a file written by --inspect-only; repeat for each")
    ap.add_argument("--inspect-only", type=Path, metavar="FILE", help="only inspect the --image images and write what they contain to FILE")
    ap.add_argument("--source-ref", default="HEAD", help="git ref of this repository the images were built from (default HEAD)")
    ap.add_argument("--holostudio3d-ref", help="HoloStudio3D commit, for images that do not record it (before 1.2.0)")
    ap.add_argument("--work", type=Path, help="scratch directory (default: <out>/.work)")
    ap.add_argument("--cache", help="directory that keeps downloaded Debian sources between runs")
    args = ap.parse_args()
    if args.inspect_only:
        if not args.image or args.facts:
            ap.error("--inspect-only needs --image and takes no --facts")
    elif not (args.version and args.out and (args.image or args.facts)):
        ap.error("--version, --out and at least one --image or --facts are needed")

    t0 = time.time()
    facts = [fact for path in args.facts for fact in json.loads(path.read_text())]
    for image in args.image:
        log(f"Inspecting {image}")
        facts.append(inspect_image(image))
    if args.inspect_only:
        args.inspect_only.write_text(json.dumps(facts))
        return 0

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    work = (args.work or out / ".work").resolve()
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    problems = Problems()
    if not args.holostudio3d_ref:
        refs = {f["holostudio3d_ref"] for f in facts}
        if None in refs or len(refs) != 1:
            raise SystemExit(f"cannot tell which HoloStudio3D commit the images were built from ({refs}); pass --holostudio3d-ref")

    platforms = sorted({f["platform"] for f in facts})
    log(f"Platforms: {', '.join(platforms)}")
    manifest: dict = {"version": args.version, "source_ref": args.source_ref, "platforms": platforms, "images": facts}
    manifest["gpl"] = build_gpl_archive(args, facts, out, work, problems)
    manifest["debian"] = build_debian_archive(args, facts, out, work, problems)
    manifest["wheels"] = build_wheel_archive(args, facts, out, work, problems)
    shutil.rmtree(work, ignore_errors=True)

    if problems.items:
        print(f"\nFAILED: {len(problems.items)} source(s) missing; no manifest written, do not release.", file=sys.stderr)
        for p in problems.items:
            print(f"  - {p}", file=sys.stderr)
        return 1

    for f in manifest["images"]:  # the package lists are in the Debian archive's PACKAGES.json; keep the manifest short
        f["debian_packages"] = [f"{p['binary']} {p['version']}" for p in f["debian_packages"]]
        f["python"] = {"distributions": sorted(f"{d['name']} {d['version']}" for d in f["python"]["dists"]), "bundled_libs": f["python"]["libs"]}
    manifest["debian"].pop("source_packages", None)
    names = manifest["gpl"]["file"], *manifest["debian"]["files"], *manifest["wheels"]["files"]
    manifest["files"] = {n: {"sha256": sha256_file(out / n), "bytes": (out / n).stat().st_size} for n in names}
    mpath = out / f"holoburn-{args.version}-manifest.json"
    mpath.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    allfiles = [*names, mpath.name]
    (out / f"holoburn-{args.version}-SHA256SUMS").write_text("".join(f"{sha256_file(out / n)}  {n}\n" for n in allfiles))
    log(f"\nDone in {time.time() - t0:.0f} s. Files in {out}:")
    for n in [*allfiles, f"holoburn-{args.version}-SHA256SUMS"]:
        log(f"  {(out / n).stat().st_size / 1024**2:8.1f} MiB  {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
