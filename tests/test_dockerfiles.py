"""Dockerfile pin checks (M4.6 package D)."""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHA = r"[0-9a-f]{40}"


def _read(name):
    return (ROOT / name).read_text()


def _ref(text, var):
    m = re.search(rf"^ARG {var}=({SHA})$", text, re.M)
    assert m, f"{var} must default to a full 40-hex SHA"
    return m.group(1)


def test_holostudio3d_pin_matches_in_both_dockerfiles():
    a, b = _read("Dockerfile"), _read("Dockerfile.worker")
    assert _ref(a, "HOLOSTUDIO3D_REF") == _ref(b, "HOLOSTUDIO3D_REF")
    for text in (a, b):
        assert "git clone" not in text.split("FROM python")[0]
        assert not re.search(r"git clone[^\n]*HoloStudio3D", text)
        assert 'rev-parse HEAD)" = "$HOLOSTUDIO3D_REF"' in text
        assert "LABEL io.holoburn.holostudio3d.ref=" in text


def test_disc_probe_pin():
    text = _read("Dockerfile")
    _ref(text, "DISC_PROBE_REF")
    assert not re.search(r"git clone[^\n]*disc-probe", text)


def test_tsmuxer_pin():
    text = _read("Dockerfile")
    ref = _ref(text, "TSMUXER_REF")
    assert ref in _read("THIRD-PARTY-NOTICES.md")
    assert 'rev-parse HEAD)" = "$TSMUXER_REF"' in text


def test_release_notes_read_the_pin():
    assert "ARG HOLOSTUDIO3D_REF=" in _read(".github/workflows/release.yml")
    assert "build-args" not in _read(".github/workflows/release.yml")


def test_cli_patches_are_applied_the_same_way_in_both_dockerfiles():
    a, b = (re.findall(r"^(?:COPY cli-patch/.*| *(?:RUN|&&) git .* apply .*)$", _read(n), re.M) for n in ("Dockerfile", "Dockerfile.worker"))
    assert a == b
    for f in (ROOT / "cli-patch").iterdir():
        assert any(f"cli-patch/{f.name}" in line for line in a), f"{f.name} is not copied into the images"
        if f.suffix == ".patch":
            assert any(line.rstrip(" \\").endswith(f"apply /src/{f.name}") for line in a), f"{f.name} is not applied"


def _dotnet_stage(name):
    """The dotnet-build stage without its comments."""
    text = _read(name)
    stage = text[text.index("AS dotnet-build") : text.index("\nFROM python")]
    return [l for l in stage.splitlines() if l.strip() and not l.startswith("#")]


def test_dotnet_build_stage_is_the_same_in_both_dockerfiles():
    assert _dotnet_stage("Dockerfile") == _dotnet_stage("Dockerfile.worker")


@pytest.mark.parametrize("name", ["Dockerfile", "Dockerfile.worker"])
def test_dotnet_runtime_follows_the_target_platform(name, tmp_path):
    text = _read(name)
    assert "linux-x64" not in text.replace("amd64) echo linux-x64", "")
    assert text.count('-r "$(cat /src/rid)"') == 2  # both programs
    assert "ARG TARGETARCH" in _dotnet_stage(name)
    # Run the mapping itself, as the image build would
    step = re.search(r'^RUN (case "\$TARGETARCH" in.*?> /src/rid)$', text, re.M | re.S).group(1)
    script = step.replace("\\\n", "\n").replace("/src/rid", str(tmp_path / "rid"))
    for arch, rid in (("amd64", "linux-x64"), ("arm64", "linux-arm64"), ("arm", None), ("386", None), ("", None)):
        (tmp_path / "rid").unlink(missing_ok=True)
        done = subprocess.run(["sh", "-c", script], env={"TARGETARCH": arch, "PATH": os.environ["PATH"]}, capture_output=True)
        if rid:
            assert done.returncode == 0 and (tmp_path / "rid").read_text().strip() == rid
        else:
            assert done.returncode != 0, f"TARGETARCH {arch!r} must fail the build"


# --- Licences and source offers (GPL / LGPL) -------------------------------------------------------


def _collect_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("collect_sources", ROOT / "scripts" / "collect-sources.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_third_party_notices_commits_match_the_dockerfiles():
    notices = _read("THIRD-PARTY-NOTICES.md")
    assert f"HoloStudio3D: `{_ref(_read('Dockerfile'), 'HOLOSTUDIO3D_REF')}`" in notices
    assert f"disc-probe: `{_ref(_read('Dockerfile'), 'DISC_PROBE_REF')}`" in notices
    assert f"tsMuxeR: `{_ref(_read('Dockerfile'), 'TSMUXER_REF')}`" in notices
    # Every full commit named anywhere in the notices is one of the pinned ones
    pinned = {_ref(_read("Dockerfile"), name) for name in ("HOLOSTUDIO3D_REF", "DISC_PROBE_REF", "TSMUXER_REF")}
    assert set(re.findall(SHA, notices)) == pinned


def test_images_ship_licence_texts_and_notices():
    for name in ("Dockerfile", "Dockerfile.worker"):
        text = _read(name)
        assert "/usr/share/doc/holoburn/GPL-3.0.txt" in text
        assert "COPY LICENSE THIRD-PARTY-NOTICES.md /usr/share/doc/holoburn/" in text
        assert "COPY cli-patch/NOTICE.md /usr/share/doc/holoburn/cli-patch-NOTICE.md" in text
        assert "/usr/share/doc/holoburn/holostudio3d/" in text
        assert "THIRD-PARTY-NOTICES.txt" in text  # upstream's notices are copied out of the build stage
    ignore = _read(".dockerignore").split()
    for needed in ("LICENSE", "THIRD-PARTY-NOTICES.md", "cli-patch"):
        assert needed not in ignore, f".dockerignore hides {needed} from the build"


def test_disc_probe_licence_is_kept_and_git_history_is_not():
    text = _read("Dockerfile")
    assert "cp /opt/disc-probe/LICENSE /usr/share/doc/holoburn/disc-probe/LICENSE" in text
    assert 'echo "$DISC_PROBE_REF" > /usr/share/doc/holoburn/disc-probe/COMMIT' in text
    assert "rm -rf /opt/disc-probe/.git" in text


def test_licence_labels_agree_between_dockerfiles_and_release_workflow():
    workflow = _read(".github/workflows/release.yml")
    values = set()
    for name in ("Dockerfile", "Dockerfile.worker"):
        m = re.search(r'org\.opencontainers\.image\.licenses="([^"]+)"', _read(name))
        assert m, f"{name} has no licenses label"
        values.add(m.group(1))
        assert 'org.opencontainers.image.source="https://github.com/Tymec/holoburn"' in _read(name)
    assert len(values) == 1
    # docker/metadata-action would otherwise set the repository's licence (MIT only) over the Dockerfile's label
    # Once as a label in the one job that builds all four, and once per image as an annotation of its index
    assert workflow.count(f"org.opencontainers.image.licenses={values.pop()}") == 3
    assert workflow.count("labels: ${{ steps.meta.outputs.labels }}") == 1


def test_cli_patch_files_are_marked_as_modified_gpl():
    notice = _read("cli-patch/NOTICE.md")
    assert "GPL-3.0-or-later" in notice and "not MIT" in notice
    for f in (ROOT / "cli-patch").iterdir():
        if f.name == "NOTICE.md":
            continue
        assert f.name in notice, f"{f.name} is not listed in cli-patch/NOTICE.md"
        head = "\n".join(f.read_text().splitlines()[:3])
        assert "GPL-3.0-or-later" in head and re.search(r"Modified: 20\d\d-\d\d-\d\d", head), f"{f.name} lacks the modification notice"


def test_release_workflow_collects_sources_before_tagging_any_image():
    jobs = _release_jobs()
    sources = jobs["sources"]
    assert sources["needs"] == "build" and "if" not in sources
    runs = " ".join(s.get("run", "") for s in sources["steps"])
    assert "scripts/collect-sources.py" in runs and "rm -rf /usr/share/dotnet" in runs
    assert "holoburn-${ver}-gpl-source.tar.gz" in runs and "-debian-source-1.tar" in runs and "sha256sum -c" in runs
    assert "for name in main-amd64 main-arm64 worker-amd64 worker-arm64; do" in runs and '--facts "$RUNNER_TEMP/release/facts-$name.json"' in runs
    upload = sources["steps"][-1]["with"]
    # not matched by the "release-*" download patterns
    assert upload["name"] == "sources" and upload["compression-level"] == 0 and upload["if-no-files-found"] == "error"
    for name in ("docker-release", "worker-release"):
        assert jobs[name]["needs"] == ["build", "sources"]


def test_release_attaches_the_collected_sources():
    release = _release_jobs()["github-release"]
    assert release["needs"] == ["docker-release", "worker-release", "sources"]
    download = next(s for s in release["steps"] if "download-artifact" in s.get("uses", ""))["with"]
    assert download["name"] == "sources"
    publish = release["steps"][-1]["with"]
    assert publish["fail_on_unmatched_files"] is True and publish["files"].strip() == f"{download['path']}/holoburn-*"
    assert not any("collect-sources.py" in s.get("run", "") for s in release["steps"])
    assert any("Source code and licences" in s.get("run", "") for s in release["steps"])


def test_collect_sources_builds_the_cli_from_the_archive_copy():
    mod = _collect_module()
    for name in ("Dockerfile", "Dockerfile.worker"):
        out = mod.cli_dockerfile(_read(name))
        assert "COPY holostudio3d/ /src/HoloStudio3D/" in out
        code = "\n".join(l for l in out.splitlines() if not l.startswith("#"))
        assert "git init" not in code and "fetch" not in code
        assert "apply /src/seam-feather.patch" in out and "apply /src/track-alignment.patch" in out
        assert "apply /src/direction-test.patch" in out
        assert "ARG TARGETARCH" in out and "amd64) echo linux-x64" in out and "arm64) echo linux-arm64" in out
        assert "ARG HOLOSTUDIO3D_REF=" in out and "-p:SourceRevisionId=$HOLOSTUDIO3D_REF" in out
        assert "FROM python" not in out and "FROM scratch AS cli-out" in out


def test_collect_sources_handles_the_unpinned_dockerfile_of_early_releases():
    old = (
        "FROM mcr.microsoft.com/dotnet/sdk:10.0 AS dotnet-build\nWORKDIR /src\n"
        "RUN git clone --depth 1 https://github.com/drewmedina55-ux/HoloStudio3D.git /src/HoloStudio3D\n"
        "RUN dotnet publish x -p:PublishSingleFile=true -o /out\n\nFROM python:3.12-slim\nRUN true\n"
    )
    out = _collect_module().cli_dockerfile(old, "a" * 40)
    assert out.count("ARG HOLOSTUDIO3D_REF") == 2 and "ARG HOLOSTUDIO3D_REF=" + "a" * 40 in out
    assert "COPY holostudio3d/" in out and "git clone" not in out and "FROM python" not in out


def test_collect_sources_helpers():
    mod = _collect_module()
    sources = (
        "Package: foo\nVersion: 1:2.0-1\nDirectory: pool/main/f/foo\nChecksums-Sha256:\n"
        " " + "a" * 64 + " 10 foo_2.0-1.dsc\n " + "b" * 64 + " 20 foo_2.0.orig.tar.xz\n\n"
        "Package: bar\nVersion: 1.0\nDirectory: pool/main/b/bar\nChecksums-Sha256:\n " + "c" * 64 + " 5 bar_1.0.dsc\n"
    )
    found = mod.parse_sources(sources, {("foo", "1:2.0-1")})
    assert list(found) == [("foo", "1:2.0-1")]
    assert found[("foo", "1:2.0-1")]["files"]["foo_2.0.orig.tar.xz"]["size"] == 20
    assert mod.split_volumes({"a": 6, "b": 5, "c": 4, "d": 1}, 10) == [["a", "c"], ["b", "d"]]
    try:
        mod.split_volumes({"big": 11}, 10)
    except RuntimeError:
        pass
    else:
        raise AssertionError("a package over the limit must fail")
    assert not mod.needs_source("MIT OR Apache-2.0 OR LGPL-2.1-or-later")
    assert not mod.needs_source("(MIT OR Apache-2.0) AND Unicode-DFS-2016")
    assert mod.needs_source("MIT AND LGPL-2.1-or-later") and mod.needs_source("GPL-3.0-or-later")
    assert mod.lib_stem("libgfortran-040039e1-0352e75f.so.5.0.0") == "libgfortran"
    assert mod.lib_stem("libopenblasp-r0-59ffcd50.3.15.so") == "libopenblasp"


def test_collect_sources_stops_on_unknown_bundled_libraries():
    mod = _collect_module()
    facts = [{
        "platform": "linux/arm64",
        "python": {
            "dists": [{"name": "opencv-python-headless", "version": "5.1.0.95", "sboms": [{"components": [
                {"name": "libgfortran", "version": "8.5.0-30.el8_10.alma.1", "licenses": []},
                {"name": "mystery", "version": "1", "licenses": [{"license": {"id": "GPL-2.0-only"}}]},
            ]}]}],
            "libs": {"x.libs": ["libavcodec-1.so.63.1.102", "libgfortran-1.so.5", "libsomethingnew-9.so.1"]},
        }
    }]
    problems = mod.Problems()
    plan = mod.plan_wheel_sources(facts, problems)
    names = {p["name"] for p in plan}
    assert "gcc-8.5.0-30.el8_10.alma.1.src.rpm" in names and "ffmpeg::opencv-5.1.0.95" in names
    text = " ".join(problems.items)
    assert "mystery" in text and "libsomethingnew" in text and "linux/arm64" in text


# --- Two architectures -------------------------------------------------------------------------------


def _release_jobs():
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(_read(".github/workflows/release.yml"))["jobs"]


def test_release_builds_each_architecture_on_its_own_runner():
    build = _release_jobs()["build"]
    matrix = build["strategy"]["matrix"]
    assert matrix["image"] == ["main", "worker"] and matrix["arch"] == ["amd64", "arm64"]
    include = matrix["include"]
    assert {i["arch"]: i["runner"] for i in include if "arch" in i} == {"amd64": "ubuntu-latest", "arm64": "ubuntu-24.04-arm"}
    assert {i["image"]: (i["dockerfile"], i["suffix"]) for i in include if "image" in i} == {"main": ("Dockerfile", ""), "worker": ("Dockerfile.worker", "-worker")}
    assert "setup-qemu" not in _read(".github/workflows/release.yml")
    step = next(s for s in build["steps"] if s.get("id") == "build")["with"]
    assert step["platforms"] == "linux/${{ matrix.arch }}" and "push-by-digest=true" in step["outputs"] and "tags" not in step
    scope = "scope=${{ matrix.image }}-${{ matrix.arch }}"
    assert scope in step["cache-from"] and scope in step["cache-to"]
    assert any("--inspect-only" in s.get("run", "") for s in build["steps"])


def test_release_tags_one_manifest_list_per_image():
    jobs = _release_jobs()
    for name, image, title in (("docker-release", "main", "holoburn"), ("worker-release", "worker", "holoburn-worker")):
        job = jobs[name]
        step = next(s for s in job["steps"] if s.get("id") == "meta")
        meta = step["with"]
        assert step["env"]["DOCKER_METADATA_ANNOTATIONS_LEVELS"] == "index"
        for annotation in (f"title={title}\n", "licenses=MIT AND GPL-3.0-or-later\n", "source="):
            assert f"org.opencontainers.image.{annotation}" in meta["annotations"]
        assert job["steps"][-1]["env"]["ANNOTATIONS"] == "${{ steps.meta.outputs.annotations }}"
        assert '--annotation "$annotation"' in job["steps"][-1]["run"]
        for tag in ("pattern={{version}}", "pattern={{major}}.{{minor}}", "value=latest"):
            assert tag in meta["tags"]
        merge = job["steps"][-1]["run"]
        assert f"release/digest-{image}-$arch" in merge and "for arch in amd64 arm64; do" in merge
        assert "docker buildx imagetools create" in merge and 'test "$platforms" = "amd64,arm64"' in merge


def _facts(platform, packages, gcc, libs):
    """What inspect_image returns, cut down to what the collection reads."""
    return {
        "image": f"holoburn-{platform[6:]}",
        "platform": platform,
        "holostudio3d_ref": "a" * 40,
        "codename": "trixie",
        "debian_packages": [dict(zip(("binary", "version", "source", "source_version"), p)) for p in packages],
        "python": {
            "dists": [{
                "name": "opencv-python-headless",
                "version": "5.1.0.95",
                # auditwheel lists each bundled GCC library; aarch64 has no libquadmath
                "sboms": [{"components": [{"name": n.split("-")[0], "version": gcc} for n in libs if n.startswith(("libgfortran", "libquadmath"))]}],
            }],
            "libs": {"opencv_python_headless.libs": libs},
        },
    }


AMD64 = _facts(
    "linux/amd64",
    [("bash", "5.2-1", "bash", "5.2-1"), ("libquadmath0:amd64", "14.2-1", "gcc-14", "14.2-1"), ("foo:amd64", "1-1+b1", "foo", "1-1")],
    "8.5.0-30.el8_10.alma.1",
    ["libavcodec-aaaa.so.63.1.102", "libgfortran-aaaa.so.5", "libquadmath-aaaa.so.0"],
)
ARM64 = _facts(
    "linux/arm64",
    [("bash", "5.2-1", "bash", "5.2-1"), ("onlyarm:arm64", "2-1", "onlyarm", "2-1"), ("foo:arm64", "1-2", "foo", "1-2")],
    "8.5.0-28.el8_10.alma.1",
    ["libavcodec-bbbb.so.63.1.102", "libgfortran-bbbb.so.5"],
)


def test_collect_sources_takes_the_union_of_both_architectures():
    mod = _collect_module()
    binaries, platforms = mod.debian_sources([AMD64, ARM64])
    assert set(binaries) == {("bash", "5.2-1"), ("gcc-14", "14.2-1"), ("foo", "1-1"), ("foo", "1-2"), ("onlyarm", "2-1")}
    assert platforms[("bash", "5.2-1")] == {"linux/amd64", "linux/arm64"}
    assert platforms[("onlyarm", "2-1")] == {"linux/arm64"}

    problems = mod.Problems()
    plan = {p["name"]: p for p in mod.plan_wheel_sources([AMD64, ARM64], problems)}
    assert not problems.items
    assert plan["gcc-8.5.0-30.el8_10.alma.1.src.rpm"]["platforms"] == ["linux/amd64"]
    assert plan["gcc-8.5.0-28.el8_10.alma.1.src.rpm"]["platforms"] == ["linux/arm64"]
    ffmpeg = plan["ffmpeg::opencv-5.1.0.95"]
    assert ffmpeg["platforms"] == ["linux/amd64", "linux/arm64"]
    assert ffmpeg["libs"]["linux/arm64"] == ["opencv_python_headless.libs/libavcodec-bbbb.so.63.1.102"]


def test_collect_sources_checks_each_architecture_on_its_own():
    mod = _collect_module()
    # amd64's SBOM naming libgfortran must not stand in for a missing one on arm64
    bare = _facts("linux/arm64", [], "8.5.0", ["libgfortran-bbbb.so.5"])
    bare["python"]["dists"][0]["sboms"] = []
    problems = mod.Problems()
    mod.plan_wheel_sources([AMD64, bare], problems)
    assert len(problems.items) == 1 and problems.items[0].startswith("linux/arm64: ")


def test_collect_sources_handles_gcc_libraries_copied_from_another_wheel():
    mod = _collect_module()
    # scipy's SBOM names libgfortran once; its second copy came with scipy-openblas and is another build
    libs = ["libgfortran-e1b7dfc8.so.5.0.0", "libgfortran-daac5196-038a5e3c.so.5.0.0"]
    problems = mod.Problems()
    plan = {p["name"]: p for p in mod.plan_wheel_sources([_facts("linux/arm64", [], "8.5.0", libs)], problems)}
    assert not problems.items
    assert set(plan) == {"gcc-8.5.0.src.rpm", "gcc-libraries-8.3.1-2.1.1.el7.src.rpm"}
    assert plan["gcc-libraries-8.3.1-2.1.1.el7.src.rpm"]["url"].startswith("https://vault.centos.org/")
    mod.plan_wheel_sources([_facts("linux/arm64", [], "8.5.0", ["libgfortran-12345678-038a5e3c.so.5.0.0"])], problems)
    assert len(problems.items) == 1 and "GRAFTED_GCC" in problems.items[0]


def test_collect_sources_takes_an_sbom_only_for_its_own_wheel():
    mod = _collect_module()
    facts = _facts("linux/arm64", [], "8.5.0", ["libgfortran-bbbb.so.5"])
    facts["python"]["libs"]["numpy.libs"] = ["libgfortran-cccc.so.5"]
    problems = mod.Problems()
    mod.plan_wheel_sources([facts], problems)
    assert len(problems.items) == 1 and "numpy.libs" in problems.items[0]


def test_collect_sources_reads_the_ffmpeg_version_of_each_architecture():
    mod = _collect_module()
    recipes = {
        "docker/manylinux_2_28/Dockerfile_x86_64": b"ARG FFMPEG_VERSION=9.0\n",
        "docker/manylinux_2_28/Dockerfile_aarch64": b"ARG FFMPEG_VERSION=9.0\n",
    }
    assert mod.recipe_ffmpeg_versions(recipes, ["linux/arm64", "linux/amd64"]) == {"9.0": ["linux/amd64", "linux/arm64"]}
    recipes["docker/manylinux_2_28/Dockerfile_aarch64"] = b"ARG FFMPEG_VERSION=8.1\n"
    assert mod.recipe_ffmpeg_versions(recipes, ["linux/amd64", "linux/arm64"]) == {"9.0": ["linux/amd64"], "8.1": ["linux/arm64"]}
    del recipes["docker/manylinux_2_28/Dockerfile_aarch64"]
    with pytest.raises(RuntimeError, match="linux/arm64"):
        mod.recipe_ffmpeg_versions(recipes, ["linux/arm64"])


def test_collect_sources_merges_facts_from_two_machines(tmp_path, monkeypatch):
    mod = _collect_module()
    images = {f["image"]: f for f in (AMD64, ARM64)}
    monkeypatch.setattr(mod, "inspect_image", lambda image: images[image])
    for image in images:
        monkeypatch.setattr("sys.argv", ["x", "--image", image, "--inspect-only", str(tmp_path / f"{image}.json")])
        assert mod.main() == 0
    seen = []
    monkeypatch.setattr(mod, "build_gpl_archive", lambda *a: seen.append(a[1]) or {"file": "g"})
    monkeypatch.setattr(mod, "build_debian_archive", lambda *a: {"files": []})
    monkeypatch.setattr(mod, "build_wheel_archive", lambda *a: {"files": []})
    out = tmp_path / "out"
    out.mkdir()
    (out / "g").write_text("g")
    facts = [arg for image in images for arg in ("--facts", str(tmp_path / f"{image}.json"))]
    monkeypatch.setattr("sys.argv", ["x", "--version", "9.9.9", "--out", str(out), *facts])
    assert mod.main() == 0
    assert [f["platform"] for f in seen[0]] == ["linux/amd64", "linux/arm64"]
    import json

    manifest = json.loads((out / "holoburn-9.9.9-manifest.json").read_text())
    assert manifest["platforms"] == ["linux/amd64", "linux/arm64"]
    assert "onlyarm:arm64 2-1" in manifest["images"][1]["debian_packages"] and manifest["images"][1]["platform"] == "linux/arm64"


def test_cd_reserve_tail_patch_is_in_both_images():
    for name in ("Dockerfile", "Dockerfile.worker"):
        text = _read(name)
        assert "cli-patch/cd-reserve-tail.patch" in text and "apply /src/cd-reserve-tail.patch" in text
    assert "reserve-tail-sectors" in _read("cli-patch/cd-reserve-tail.patch")
