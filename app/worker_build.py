"""The render worker build that belongs to this HoloBurn: a hash of everything that makes the worker image.

Both images run this while they are built (`python3 worker_build.py <repo> > worker_build.id`, from a
mount of the sources), so it needs no git checkout. The worker reports its id in `/api/info`, and
HoloBurn says "Worker is out of date" when it differs from its own. Standard library only.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Any

ID_FILE = Path(__file__).resolve().parent / "worker_build.id"

# The rendering code Dockerfile.worker copies into the image (tests/test_worker_build.py checks the list)
APP_FILES = ("render_ops.py", "mesh_render.py", "gltf_pose.py", "shaders.py", "splat_render.py", "depth_ai.py")
# The lines of app/requirements.txt that Dockerfile.worker installs
REQUIREMENT_RE = re.compile(
    r"^(?:numpy|pillow|scipy|opencv-python-headless|trimesh|fast-simplification|zstandard|onnxruntime)[>=]"
)


def compute(root: Path, holostudio3d_ref: str) -> str:
    """The id of a worker built from the checkout at `root`."""
    dockerfile = (root / "Dockerfile.worker").read_text(encoding="utf-8")
    patches = sorted(set(re.findall(r"cli-patch/[\w.-]+", dockerfile)))  # only what the image takes
    files = ["Dockerfile.worker", "worker/holoburn_worker.py", *(f"app/{n}" for n in APP_FILES), *patches]
    requirements = (root / "app" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    parts = [(name, (root / name).read_bytes().replace(b"\r\n", b"\n")) for name in files]
    parts.append(("requirements", "\n".join(sorted(x.strip() for x in requirements if REQUIREMENT_RE.match(x))).encode()))
    parts.append(("holostudio3d", holostudio3d_ref.encode()))
    h = hashlib.sha256()
    for name, data in parts:
        h.update(f"{name}\0{len(data)}\0".encode() + data)
    return h.hexdigest()[:16]


def build_id() -> str:
    """This image's worker build id. "" when not running from a built image."""
    try:
        return ID_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def out_of_date(info: dict[str, Any]) -> bool:
    """True when the worker behind this `/api/info` answer was built from other sources.
    A worker without the field is from before ids; "" means one run without the image, which is not judged."""
    mine = build_id()
    theirs = info.get("build")
    if not mine or theirs == "":
        return False
    return theirs != mine


if __name__ == "__main__":
    print(compute(Path(sys.argv[1]), os.environ.get("HOLOSTUDIO3D_REF", "")))
