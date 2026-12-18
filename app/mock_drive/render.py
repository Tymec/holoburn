"""Mock state -> the text the real tools print (docs/specs/mock-drive.md, section 3).

- `discprobe_info()` follows disc-probe's info.summarize() line by line (the formats are copied from info.py).
- `mediainfo()` follows dvd+rw-mediainfo's layout (only the lines server.py / bluray.py read, plus enough context
  to look real in the drive panel's raw text).
- `proc_cdrom_info()` follows the kernel's /proc/sys/dev/cdrom/info.
The app's own parsers (server._probe_drive_snapshot, bluray.analyze_drive_media, tray_caps.parse_info) read this
text unchanged; tests/test_mock_backend.py checks the round trip for every disc type. WP0 fixtures may refine it.
"""

import os
import time
from typing import Any, Optional

from . import profiles
from .state import disc_view, drive_profile

SPINUP_S = 3.0  # after a close, probes within this (scaled) time say "not ready", like a drive spinning up

_STATUS_DP = {"blank": "empty", "appendable": "incomplete", "partial": "incomplete", "finalized": "complete",
              "damaged": "complete"}
_STATUS_MI = {"blank": "blank", "appendable": "appendable", "partial": "appendable", "finalized": "complete",
              "damaged": "complete"}


def base_family(family: str) -> str:
    return family.split("-", 1)[0]  # dvd-dl / dvd-ram -> dvd, bd-dl -> bd


def condition(data: dict[str, Any], now: Optional[float] = None) -> str:
    """What the drive would say: absent | tray_open | no_disc | loading | not_recognised | disc."""
    now = time.time() if now is None else now
    drv = data["drive"]
    prof = drive_profile(data)
    if prof.get("absent") or not drv.get("connected", True):
        return "absent"
    if drv.get("tray") == "open":
        return "tray_open"
    disc = disc_view(data, drv.get("slot"))
    if disc is None:
        return "no_disc"
    speed = max(1, int(data.get("speed") or 1))
    if now < float(drv.get("closed_at") or 0.0) + SPINUP_S / speed:
        return "loading"
    if not profiles.reads_family(prof, disc["family"]):
        return "not_recognised"
    return "disc"


def _write_speeds(prof: dict[str, Any], disc: dict[str, Any]) -> list[int]:
    fam = base_family(disc["family"])
    if disc["family"] not in prof.get("writes", []):
        return []
    return sorted(prof.get("write_speeds", {}).get(fam, []), reverse=True)


def _not_ready_line(cond: str, prof: dict[str, Any]) -> str:
    if cond == "tray_open":
        # A slot loader has no tray: with the disc spat out it just has no disc.
        return profiles.DP_NO_DISC if prof.get("close") == "slot" else profiles.DP_TRAY_OPEN
    if cond == "loading":
        return profiles.DP_LOADING
    if cond == "not_recognised":
        return profiles.DP_NOT_RECOGNISED
    return {"01": profiles.DP_NOT_RECOGNISED, "02": profiles.DP_TRAY_OPEN}.get(prof.get("no_disc_sense", "00"),
                                                                             profiles.DP_NO_DISC)


def _blank_or_open(disc: dict[str, Any]) -> bool:
    return disc["state"] in ("blank", "appendable", "partial")


def atip_sectors(disc: dict[str, Any]) -> int:
    """A CD's ATIP capacity (disc-at-once): the disc's `atip_sectors`, default 359,846 (an 80 minute blank)."""
    return int(disc.get("atip_sectors") or profiles.CD_ATIP_SECTORS)


def _msf(frames: int) -> str:
    m, rest = divmod(frames, 75 * 60)
    s, f = divmod(rest, 75)
    return f"{m:02d}:{s:02d}:{f:02d}"


def _free(disc: dict[str, Any]) -> int:
    """What the drive counts free for the track. With write_type "packet" a CD counts 32 user blocks per 39 (7 link
    blocks), as the BDR-UD03 does: floor(K / 39) * 32 of the ATIP capacity K."""
    written = int(disc.get("written_sectors") or 0)
    if disc.get("write_type") == "packet" and base_family(disc["family"]) == "cd":
        return max(0, (atip_sectors(disc) // 39) * 32 - written)
    return max(0, int(disc["sectors"]) - written)


def discprobe_info(data: dict[str, Any], device: str = "/dev/sr0", now: Optional[float] = None) -> str:
    """`python -m discprobe info --drive <device>` as disc-probe prints it."""
    cond = condition(data, now)
    if cond == "absent":
        return f"error: cannot open {device}: No such file or directory\n"
    prof = drive_profile(data)
    lines = [f"Drive: {prof['vendor']} {prof['product']} rev {prof['revision']}"]
    if cond != "disc":
        lines.append(_not_ready_line(cond, prof))
        lines += ["", f"Full dump: {os.getcwd()}/results/info"]
        return "\n".join(lines) + "\n"
    disc = disc_view(data, data["drive"]["slot"])
    assert disc is not None
    code, name = disc["profile"]
    lines.append(f"Current profile: {name} (0x{code:04X})")
    status = _STATUS_DP.get(disc["state"], "complete")
    lines.append(f"Disc status: {status}, sessions 1, erasable {bool(disc.get('erasable'))}")
    written = int(disc.get("written_sectors") or 0)
    if status in ("empty", "incomplete"):
        lines.append(f"Next writable address: LBA {written} ({_free(disc)} sectors free)")
    if written:
        lines.append(f"Readable capacity: last LBA {written - 1} x 2048 B")
    fam = base_family(disc["family"])
    if fam == "cd":
        lines.append(f"ATIP: {name}, lead-in start {disc.get('atip', '97m24s01f')} (manufacturer code), "
                     f"last lead-out start {_msf(atip_sectors(disc) + 150)} = LBA {atip_sectors(disc)}")
    if fam == "dvd":
        layers = int(disc.get("layers") or 1)
        lines.append(f"DVD physical: {name.split(' ')[0]} 120mm, {layers} layer(s), 0.267 um/bit, 0.74 um/track "
                     f"(nominal codes), PSN 0x30000..0x{0x30000 + int(disc['sectors']) - 1:X}")
    mid = disc.get("mid")
    if mid and disc.get("mid_line") == "dvd-r":
        lines.append(f"DVD-R MID: {mid!r}")
    elif mid and disc.get("mid_line") == "dvd+r":
        lines.append(f"DVD+R MID: {mid}")
    one_x = profiles.CD_ONE_X_EXACT if fam == "cd" else profiles.ONE_X_KBS[fam]  # CD: 4x = 706 kB/s (176.4 per x)
    for x in _write_speeds(prof, disc):
        lines.append(f"Write speed descriptor: read {round(x * 2 * one_x)} / write {round(x * one_x)} kB/s "
                     f"to LBA {disc['sectors'] - 1}")
    lines += ["", f"Full dump: {os.getcwd()}/results/info"]
    return "\n".join(lines) + "\n"


def _mi_mid(disc: dict[str, Any]) -> Optional[str]:
    """dvd+rw-mediainfo prints DVD+R and BD MIDs as MAKER/TYPE, without the revision disc-probe adds."""
    mid = disc.get("mid")
    if not mid:
        return None
    if "/" in mid:
        return "/".join(mid.split("/")[:2])
    return mid


def mediainfo(data: dict[str, Any], device: str = "/dev/sr0", now: Optional[float] = None) -> str:
    """`dvd+rw-mediainfo <device>`."""
    cond = condition(data, now)
    if cond == "absent":
        return f":-( unable to open(\"{device}\",O_RDONLY): No such file or directory\n"
    prof = drive_profile(data)
    vendor = f"{prof['vendor']:<8}"[:8]
    product = f"{prof['product']:<16}"[:16]
    head = f"INQUIRY:                [{vendor}][{product}][{prof['revision']}]"
    if cond != "disc":
        return f"{head}\n:-( no media mounted, exiting...\n"
    disc = disc_view(data, data["drive"]["slot"])
    assert disc is not None
    code, name = disc["profile"]
    fam = base_family(disc["family"])
    one_x = profiles.ONE_X_KBS[fam]
    lines = [head, "GET [CURRENT] CONFIGURATION:", f" Mounted Media:         {code:X}h, {name}"]
    if fam == "cd":
        lines.append(":-( non-DVD media mounted, exiting...")
        return "\n".join(lines) + "\n"
    mid = _mi_mid(disc)
    if mid:
        lines.append(f" Media ID:              {mid}")
    speeds = _write_speeds(prof, disc)
    if speeds:
        lines.append(f" Current Write Speed:   {speeds[0]:.1f}x{one_x}={speeds[0] * one_x}KB/s")
        for i, x in enumerate(speeds):
            lines.append(f" Write Speed #{i}:        {x:.1f}x{one_x}={x * one_x}KB/s")
    lines.extend(disc.get("mediainfo_extra") or [])
    status = _STATUS_MI.get(disc["state"], "complete")
    written = int(disc.get("written_sectors") or 0)
    sectors = int(disc["sectors"])
    if fam == "bd":
        lines += ["READ FORMAT CAPACITIES:", f" unformatted:           {sectors}*2048={sectors * 2048}"]
    lines += [
        "READ DISC INFORMATION:",
        f" Disc status:           {status}",
        " Number of Sessions:    1",
        f" State of Last Session: {'empty' if status == 'blank' else ('incomplete' if status == 'appendable' else 'complete')}",
        ' "Next" Track:          1',
        " Number of Tracks:      1",
        "READ TRACK INFORMATION[#1]:",
        f" Track State:           {'blank' if status == 'blank' else ('incomplete' if status == 'appendable' else 'complete')}",
        " Track Start Address:   0*2KB",
    ]
    if status != "complete":
        lines.append(f" Next Writable Address: {written}*2KB")
    lines += [
        f" Free Blocks:           {_free(disc) if status != 'complete' else 0}*2KB",
        f" Track Size:            {sectors if status != 'complete' else written}*2KB",
        f"READ CAPACITY:          {written}*2048={written * 2048}",
    ]
    return "\n".join(lines) + "\n"


def proc_cdrom_info(data: dict[str, Any], device: str = "/dev/sr0") -> str:
    """/proc/sys/dev/cdrom/info for the one mock drive ("" without a drive, like an unreadable file)."""
    prof = drive_profile(data)
    if prof.get("absent") or not data["drive"].get("connected", True):
        return ""
    p = prof.get("proc", {})
    w = prof.get("writes", [])
    rows = [
        ("drive name", os.path.basename(device.split(":", 1)[-1]) or "sr0"),
        ("drive speed", 24),
        ("drive # of slots", 1),
        ("Can close tray", p.get("can_close", 1)),
        ("Can open tray", p.get("can_open", 1)),
        ("Can lock tray", p.get("can_lock", 1)),
        ("Can change speed", 1),
        ("Can select disk", 0),
        ("Can read multisession", 1),
        ("Can read MCN", 1),
        ("Reports media changed", 1),
        ("Can play audio", 1),
        ("Can write CD-R", int("cd" in w)),
        ("Can write CD-RW", int("cd" in w)),
        ("Can read DVD", int(any(r.startswith("dvd") for r in prof.get("reads", [])))),
        ("Can write DVD-R", int("dvd" in w)),
        ("Can write DVD-RAM", int("dvd-ram" in w)),
        ("Can read MRW", 1),
        ("Can write MRW", 1),
        ("Can write RAM", int("dvd-ram" in w)),
    ]
    body = "\n".join(f"{k}:{chr(9) * (2 if len(k) < 15 else 1)}{v}" for k, v in rows)
    return f"CD-ROM information, Id: cdrom.c 3.20 2003/12/17\n\n{body}\n\n"
