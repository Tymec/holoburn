"""The mock optical drive (docs/specs/mock-drive.md, section 3).

Only imported when HOLOBURN_MOCK=1 (drive_backend.select_backend), and by tests. Nothing in this package opens a
device node, runs a drive tool or sends an ioctl: the drive and its discs are data in MockState, and render.py turns
that data into the same text the real tools print, so the app's real parsers run on it.

    profiles.py  drive profiles and disc types (data)
    state.py     MockState: the drive, the discs, the armed faults and the event log, behind one lock
    render.py    state -> `discprobe info` text, `dvd+rw-mediainfo` text, /proc/sys/dev/cdrom/info text
    backend.py   MockBackend, the DriveBackend of the mock drive
"""
