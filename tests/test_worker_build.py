"""The worker keeps itself up to date: the build id, the :edge workflow and the updater."""

import asyncio
import re
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "app", ROOT / "worker"):
    sys.path.insert(0, str(p))

import holoburn_worker  # noqa: E402
import holoburn_worker_update as updater  # noqa: E402
import worker_build  # noqa: E402

REF = "a" * 40


def _read(name):
    return (ROOT / name).read_text()


def _copy_sources(dest):
    for name in ("app", "worker", "cli-patch"):
        shutil.copytree(ROOT / name, dest / name, ignore=shutil.ignore_patterns("__pycache__", "static", "samples"))
    shutil.copy(ROOT / "Dockerfile.worker", dest)
    return dest


# ───────────────────────── build id ─────────────────────────

def test_the_id_follows_the_worker_sources_only(tmp_path):
    src = _copy_sources(tmp_path)
    first = worker_build.compute(src, REF)
    assert first == worker_build.compute(ROOT, REF)
    assert worker_build.compute(src, "b" * 40) != first

    (src / "app" / "server.py").write_text("# not part of the worker")
    with (src / "app" / "requirements.txt").open("a") as f:
        f.write("\nsomething-else==1\n")
    shaders = src / "app" / "shaders.py"
    shaders.write_bytes(shaders.read_bytes().replace(b"\n", b"\r\n"))  # a Windows checkout
    assert worker_build.compute(src, REF) == first

    for name in ("app/render_ops.py", "worker/holoburn_worker.py", "cli-patch/seam-feather.patch", "Dockerfile.worker"):
        path = src / name
        old = path.read_bytes()
        path.write_bytes(old + b"#\n")
        assert worker_build.compute(src, REF) != first, name
        path.write_bytes(old)


def test_the_id_covers_what_the_worker_image_takes():
    text = _read("Dockerfile.worker")
    copied = re.search(r"^COPY (app/.*) /opt/holoburn_app/$", text, re.M).group(1).split()
    assert sorted(copied) == sorted(f"app/{n}" for n in worker_build.APP_FILES)
    for package in re.search(r'grep -E "\^\((.*)\)\[>=\]"', text).group(1).replace("$(", "|").split("|"):
        if re.fullmatch(r"[a-z-]{4,}", package):
            assert worker_build.REQUIREMENT_RE.match(package + ">=1"), package


def test_both_images_write_the_id_from_the_same_mounts():
    def step(name):
        return re.search(r"^RUN --mount=type=bind,source=app,.*?worker_build\.py /ctx > (\S+)$", _read(name), re.M | re.S)

    a, b = step("Dockerfile"), step("Dockerfile.worker")
    assert a.group(0).replace(a.group(1), "") == b.group(0).replace(b.group(1), "")
    assert a.group(1) == "/app/worker_build.id"
    assert b.group(1) == "/opt/holoburn_app/worker_build.id"


@pytest.mark.parametrize("mine, info, out", [
    ("abc", {"build": "abc"}, False),
    ("abc", {"build": "def"}, True),
    ("abc", {}, True),  # a worker from before build ids
    ("abc", {"build": ""}, False),  # run without the image
    ("", {"build": "def"}, False),  # HoloBurn run from source
])
def test_out_of_date(monkeypatch, mine, info, out):
    monkeypatch.setattr(worker_build, "build_id", lambda: mine)
    assert worker_build.out_of_date(info) is out


def test_the_worker_reports_its_build_and_hologram_server_says_it(monkeypatch, tmp_path):
    import render_worker

    assert holoburn_worker.build_id() == ""  # no image here
    monkeypatch.setattr(worker_build, "build_id", lambda: "abc")
    monkeypatch.setattr(render_worker, "fetch_info", lambda *a, **k: {"name": "desktop", "build": "old", "busy": True})
    lines = []

    class Job:
        def emit(self, line):
            lines.append(line)

    class Work:
        op = None

    target = {"url": "http://worker:8766", "token": "t" * 24}
    assert asyncio.run(render_worker.run_session(Job(), target, Work(), lambda info: None)) is None
    assert lines[0] == "[render worker] Worker is out of date: desktop does not match this HoloBurn build"


# ───────────────────────── :edge image ─────────────────────────

def test_edge_workflow():
    text = _read(".github/workflows/worker-edge.yml")
    paths = re.findall(r'^      - "([^"]+)"$', text, re.M)
    needed = ["Dockerfile.worker", "worker/holoburn_worker.py", "app/worker_build.py", "app/requirements.txt",
              *(f"app/{n}" for n in worker_build.APP_FILES)]
    assert set(needed) <= set(paths) and "cli-patch/**" in paths
    assert all((ROOT / p).is_file() for p in paths if "*" not in p)
    assert re.search(r"^    branches: \[main\]$", text, re.M)
    assert re.findall(r"^          tags: (.*)$", text, re.M) == ["${{ steps.image.outputs.name }}:edge"]
    assert "latest" not in re.sub(r"^#.*$|runs-on: .*$", "", text, flags=re.M)
    assert "file: Dockerfile.worker" in text and "platforms: linux/amd64" in text


# ───────────────────────── updater ─────────────────────────

def _container(mode="default", **config):
    return {
        "Id": "0123456789ab" + "c" * 52,
        "Image": "sha256:old",
        "Config": {
            "Hostname": "0123456789ab",
            "Image": "ghcr.io/tymec/holoburn-worker:1.8",
            "Env": ["HOLOBURN_WORKER_TOKEN=secret-token-0123456789", "HOLOSTUDIO3D_REF=old"],
            "Cmd": ["python3", "/opt/holoburn_worker.py"],
            "User": "worker",
            "Labels": {"io.holoburn.holostudio3d.ref": "old", "mine": "1"},
            "Volumes": {"/data": {}},
            **config,
        },
        "HostConfig": {"NetworkMode": mode, "Binds": ["cache:/cache:rw"], "Memory": 5,
                       "RestartPolicy": {"Name": "unless-stopped"}},
        "Mounts": [{"Type": "volume", "Name": "cache", "Destination": "/cache"},
                   {"Type": "volume", "Name": "anon", "Destination": "/data"}],
        "NetworkSettings": {"Networks": {mode: {"Aliases": ["wk", "0123456789ab"], "IPAddress": "10.0.0.2"}}},
    }


OLD_IMAGE = {"Config": {"Env": ["HOLOSTUDIO3D_REF=old"], "Cmd": ["python3", "/opt/holoburn_worker.py"],
                        "User": "worker", "Labels": {"io.holoburn.holostudio3d.ref": "old"}}, "RepoTags": []}


def test_the_new_container_keeps_the_settings_and_takes_the_new_images_defaults():
    body = updater.create_body(_container(), OLD_IMAGE, "img:edge")
    assert body["Image"] == "img:edge"
    assert body["Env"] == ["HOLOBURN_WORKER_TOKEN=secret-token-0123456789"]
    assert body["Labels"] == {"mine": "1"}
    assert not {"Cmd", "User", "Hostname", "NetworkingConfig"} & set(body)
    assert body["HostConfig"]["Binds"] == ["cache:/cache:rw", "anon:/data"]
    assert body["HostConfig"]["Memory"] == 5 and body["HostConfig"]["RestartPolicy"] == {"Name": "unless-stopped"}

    own = updater.create_body(_container(Cmd=["python3", "x.py"], Hostname="pc"), OLD_IMAGE, "img:edge")
    assert own["Cmd"] == ["python3", "x.py"] and own["Hostname"] == "pc"

    net = updater.create_body(_container(mode="lan"), OLD_IMAGE, "img:edge")
    assert net["NetworkingConfig"] == {"EndpointsConfig": {"lan": {"Aliases": ["wk"]}}}


class FakeDocker:
    """Enough of `docker` to follow what the updater does to the containers."""

    def __init__(self, new_answers=True, busy=False):
        old = _container()
        old["State"] = {"Status": "running"}
        self.containers = {"holoburn-worker": old}
        self.new_answers, self.busy, self.calls = new_answers, busy, []

    def docker(self, *args, **kwargs):
        self.calls.append(args[0])
        if args[0] == "rename":
            self.containers[args[2]] = self.containers.pop(args[1])
        elif args[0] in ("start", "stop"):
            self.containers[args[-1]]["State"]["Status"] = "running" if args[0] == "start" else "exited"
        elif args[0] == "rm":
            del self.containers[args[-1]]
        return ""

    def inspect(self, kind, name):
        if kind == "container":
            return self.containers.get(name)
        return OLD_IMAGE if name == "sha256:old" else {"Id": "sha256:new"}

    def api_create(self, name, body):
        self.containers[name] = {"Image": "sha256:new", "Config": body, "State": {"Status": "created"},
                                 "HostConfig": body["HostConfig"]}

    def probe(self, name):
        if self.containers[name]["Image"] == "sha256:new" and not self.new_answers:
            return None
        return "busy" if self.busy else "idle"

    def install(self, monkeypatch, tmp_path):
        for name in ("docker", "inspect", "api_create", "probe"):
            monkeypatch.setattr(updater, name, getattr(self, name))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        return self


def test_update_swaps_the_container(monkeypatch, tmp_path):
    fake = FakeDocker().install(monkeypatch, tmp_path)
    assert updater.main(["--wait", "0"]) == 0
    assert list(fake.containers) == ["holoburn-worker"]
    assert fake.containers["holoburn-worker"]["Image"] == "sha256:new"


def test_a_busy_worker_is_left_alone(monkeypatch, tmp_path):
    fake = FakeDocker(busy=True).install(monkeypatch, tmp_path)
    assert updater.main([]) == 0
    assert fake.calls == ["pull"]


def test_an_image_that_does_not_answer_is_rolled_back_and_not_tried_again(monkeypatch, tmp_path):
    fake = FakeDocker(new_answers=False).install(monkeypatch, tmp_path)
    assert updater.main(["--wait", "0"]) == 1
    assert list(fake.containers) == ["holoburn-worker"]
    assert fake.containers["holoburn-worker"]["Image"] == "sha256:old"
    assert fake.containers["holoburn-worker"]["State"]["Status"] == "running"

    fake.calls.clear()
    assert updater.main(["--wait", "0"]) == 0
    assert fake.calls == ["pull"]


def test_a_cut_off_update_is_undone(monkeypatch, tmp_path):
    fake = FakeDocker().install(monkeypatch, tmp_path)
    old = fake.containers.pop("holoburn-worker")
    old["State"]["Status"] = "exited"
    fake.containers["holoburn-worker" + updater.PREVIOUS] = old
    updater.recover("holoburn-worker")
    assert fake.containers == {"holoburn-worker": old} and old["State"]["Status"] == "running"
