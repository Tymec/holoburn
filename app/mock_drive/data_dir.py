"""What in a mock data folder may be real data. Shared by the app's startup check and the seeder.

Kept apart from drive_backend: importing that runs the startup check.
"""
from __future__ import annotations

from pathlib import Path

# The empty folders the Dockerfile makes in /data, which a new named volume starts with.
IMAGE_DIRS = frozenset({
    "calibration", "uploads", "outputs", "Documents", "Documents/HoloStudio3D", "Documents/HoloStudio3D/Presets",
    ".local", ".local/share", ".local/share/DiscImageStudio",
})


def data_entries(data: Path) -> list[str]:
    """Names in the data folder that may be real data: everything but mock/ and, when all of them are there as in a new
    volume, the image's own folders while they hold nothing else."""
    if not data.exists():
        return []

    new_volume = all((data / d).is_dir() for d in IMAGE_DIRS)

    def from_image(p: Path) -> bool:
        return not p.is_symlink() and p.is_dir() and p.relative_to(data).as_posix() in IMAGE_DIRS

    return sorted(
        p.name for p in data.iterdir()
        if p.name != "mock" and not (new_volume and from_image(p) and all(from_image(c) for c in p.rglob("*")))
    )
