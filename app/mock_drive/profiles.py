"""Drive profiles and disc types of the mock drive (docs/specs/mock-drive.md, sections 3.2 and 3.3). Plain data, so a
scenario file can add a profile or override any field of a disc.

The tool texts here (error lines, sense data) follow the real tools: util-linux `eject`, the SG_IO fallback in
drive_backend.RealBackend.tray_command, disc-probe's mmc.py and info.py, and dvd+rw-mediainfo. WP0 (real transcripts
from the owner's drive) may still correct some wording; the strings live here so that is a one-line change.
"""

from typing import Any

# ---------------------------------------------------------------- texts shared by the profiles

EJECT_CLOSE_ENOENT = "eject: CD-ROM tray close command failed: No such file or directory"  # the UD03 (M5.9)
EJECT_CLOSE_EIO = "eject: CD-ROM tray close command failed: Input/output error"
EJECT_CLOSE_ENOTSUP = "eject: CD-ROM tray close command failed: Operation not supported"
EJECT_FAILED = "eject: unable to eject"
EJECT_BUSY = "eject: cannot open /dev/sr0: Device or resource busy"

# What drive_backend._describe_sense prints for a CHECK CONDITION answer to SCSI START STOP UNIT.
SG_ILLEGAL_24 = "SCSI status 0x02, sense key 0x5 (illegal request), ASC/ASCQ 24/00"  # invalid field in CDB (UD03)
SG_ILLEGAL_20 = "SCSI status 0x02, sense key 0x5 (illegal request), ASC/ASCQ 20/00"  # invalid command operation code
SG_NO_TRAY = "SCSI status 0x02, sense key 0x5 (illegal request), ASC/ASCQ 53/00"  # media load or eject failed

# disc-probe mmc.py texts for TEST UNIT READY answers (copied, so the mock prints exactly what disc-probe prints).
DP_NO_DISC = ("No disc in the drive, or the tray is open (some burners eject the disc when they finish). "
              "Put it back in, wait a few seconds and run this again")
DP_TRAY_OPEN = ("The drive says its tray is open (some burners eject the disc when they finish). "
                "Put the disc in, close the tray, wait a few seconds and run this again")
DP_NOT_RECOGNISED = ("The drive says its tray is closed, but it finds no disc. If one is in there, wait a few seconds and "
                     "run this again. If it keeps saying this, the drive can't read that disc: check it sits flat, label "
                     "up, and is clean, or try another disc")
DP_LOADING = "The drive is not ready yet, it may still be loading the disc. Wait a few seconds and run this again"

ONE_X_KBS = {"cd": 176, "dvd": 1385, "bd": 4495}
CD_ONE_X_EXACT = 176.4  # a CD descriptor reports 4/8/16/24x as 706/1411/2822/4234 kB/s

# ---------------------------------------------------------------- drive profiles

# close: "works" | "ud03" (eject -t fails with ENOENT, SG_IO close answers 5/24/00, the tray never moves; M5.9)
#        | "no_motor" (the kernel admits it: "Can close tray: 0") | "slot" (no tray: eject spits the disc out)
# reads / writes: media families the drive reads / writes ("cd", "dvd", "dvd-dl", "dvd-ram", "bd", "bd-dl").
# no_disc_sense: what TEST UNIT READY answers with the tray closed and no disc (3A/01: "finds no disc").
PROFILES: dict[str, dict[str, Any]] = {
    "pioneer-bdr-ud03": {
        "label": "Pioneer BDR-UD03 (the owner's drive, tray close fails as in M5.9)",
        "vendor": "PIONEER", "product": "BD-RW   BDR-UD03", "revision": "1.14", "bus": "usb",
        "reads": ["cd", "dvd", "dvd-dl", "dvd-ram", "bd", "bd-dl"],
        "writes": ["cd", "dvd", "dvd-dl", "bd", "bd-dl"],
        "proc": {"can_open": 1, "can_close": 1, "can_lock": 1},
        "close": "ud03",
        "close_errors": {"eject": EJECT_CLOSE_ENOENT, "sg": SG_ILLEGAL_24},
        "tray_status": True,
        "write_speeds": {"cd": [4, 8, 16, 24], "dvd": [2, 4, 6, 8], "bd": [2, 4, 6]},
        "no_disc_sense": "01",
        "probe_s": 2.5,
    },
    "lg-gh24nsd5": {
        "label": "LG GH24NSD5 (SATA DVD writer, everything works)",
        "vendor": "HL-DT-ST", "product": "DVDRAM GH24NSD5", "revision": "LG00", "bus": "sata",
        "reads": ["cd", "dvd", "dvd-dl", "dvd-ram"],
        "writes": ["cd", "dvd", "dvd-dl", "dvd-ram"],
        "proc": {"can_open": 1, "can_close": 1, "can_lock": 1},
        "close": "works",
        "close_errors": {},
        "tray_status": True,
        "write_speeds": {"cd": [16, 24, 48], "dvd": [4, 8, 16, 24]},
        "no_disc_sense": "01",
        "probe_s": 1.5,
    },
    "asus-sdrw-slim": {
        "label": "ASUS SDRW-08D2S-U (slim USB, no tray motor)",
        "vendor": "ASUS", "product": "SDRW-08D2S-U", "revision": "B901", "bus": "usb",
        "reads": ["cd", "dvd", "dvd-dl"],
        "writes": ["cd", "dvd"],
        "proc": {"can_open": 1, "can_close": 0, "can_lock": 1},
        "close": "no_motor",
        "close_errors": {"eject": EJECT_CLOSE_EIO, "sg": SG_ILLEGAL_20},
        "tray_status": True,
        "write_speeds": {"cd": [10, 24], "dvd": [4, 8]},
        "no_disc_sense": "01",
        "probe_s": 2.0,
    },
    "slot-loader": {
        "label": "Panasonic UJ8C2 slot loader (no tray, the tray state cannot be read)",
        "vendor": "MATSHITA", "product": "DVD-RAM UJ8C2", "revision": "1.00", "bus": "sata",
        "reads": ["cd", "dvd", "dvd-dl", "dvd-ram"],
        "writes": ["dvd"],
        "proc": {"can_open": 1, "can_close": 0, "can_lock": 1},
        "close": "slot",
        "close_errors": {"eject": EJECT_CLOSE_ENOTSUP, "sg": SG_NO_TRAY},
        "tray_status": False,
        "write_speeds": {"dvd": [8]},
        "no_disc_sense": "00",
        "probe_s": 2.0,
    },
    "flaky-usb": {
        "label": "Pioneer BDR-XD07B (USB, default for fault scenarios)",
        "vendor": "PIONEER", "product": "BD-RW   BDR-XD07B", "revision": "1.03", "bus": "usb",
        "reads": ["cd", "dvd", "dvd-dl", "dvd-ram", "bd", "bd-dl"],
        "writes": ["cd", "dvd", "dvd-dl", "bd", "bd-dl"],
        "proc": {"can_open": 1, "can_close": 1, "can_lock": 1},
        "close": "works",
        "close_errors": {},
        "tray_status": True,
        "write_speeds": {"cd": [10, 24], "dvd": [2, 4, 6, 8], "bd": [2, 4, 6]},
        "no_disc_sense": "01",
        "probe_s": 4.0,
    },
    "none": {"label": "No drive", "absent": True},
}

DEFAULT_PROFILE = "pioneer-bdr-ud03"

# ---------------------------------------------------------------- disc types

DVD_R_SECTORS = 2_298_496
DVD_PLUS_SECTORS = 2_295_104
DVD_RAM_SECTORS = 2_236_704
DVD_DL_SECTORS = 4_173_824
BD_SECTORS = 12_219_392
BD_DL_SECTORS = 24_438_784
CD_ATIP_SECTORS = 359_846  # an 80 minute blank, last lead-out start 79:59:71
CD_74_ATIP_SECTORS = 333_000  # a 74 minute blank
CD_SECTORS = CD_ATIP_SECTORS

# Disc ID records the written types carry (base32, 8 characters). A seed scenario overrides them with the IDs of
# its own outputs; these defaults match nothing.
SEED_HOLOBURN_ID = "MOCKDSC2"
UNKNOWN_ID = "UNKNWN22"

# family: cd | dvd | bd. profile: (MMC profile code, name), as disc-probe prints "Current profile:" and
# dvd+rw-mediainfo prints "Mounted Media:". mid_line: which disc-probe line carries the MID ("dvd-r", "dvd+r";
# BD and CD have none there: dvd+rw-mediainfo's "Media ID:" is the only source). state: blank | appendable |
# finalized | partial | damaged. tail: None | "holoburn" (stamped with disc_id) | "unknown-id" | "foreign".
_DVD_R = {"family": "dvd", "profile": (0x11, "DVD-R Sequential"), "mid": "MCC 03RG20", "mid_line": "dvd-r",
          "sectors": DVD_R_SECTORS, "layers": 1, "erasable": False, "state": "blank"}
_BD_R = {"family": "bd", "profile": (0x41, "BD-R SRM"), "mid_line": None, "sectors": BD_SECTORS, "layers": 1,
         "erasable": False, "state": "blank"}

DISC_TYPES: dict[str, dict[str, Any]] = {
    "dvd-r": {**_DVD_R, "label": "Verbatim AZO DVD-R"},
    "dvd-r-cmc": {**_DVD_R, "mid": "CMC MAG. AM3", "label": "CMC DVD-R (another spindle)"},
    "dvd+r": {"family": "dvd", "profile": (0x1B, "DVD+R"), "mid": "MCC/004/00", "mid_line": "dvd+r",
              "sectors": DVD_PLUS_SECTORS, "layers": 1, "erasable": False, "state": "blank", "label": "Verbatim DVD+R"},
    "dvd-rw": {"family": "dvd", "profile": (0x13, "DVD-RW Restricted Overwrite"), "mid": "MCC 01RW11n9",
               "mid_line": "dvd-r", "sectors": DVD_R_SECTORS, "layers": 1, "erasable": True, "state": "blank",
               "label": "Verbatim DVD-RW"},
    "dvd+rw": {"family": "dvd", "profile": (0x1A, "DVD+RW"), "mid": "MKM/A02/00", "mid_line": "dvd+r",
               "sectors": DVD_PLUS_SECTORS, "layers": 1, "erasable": True, "state": "blank", "label": "Verbatim DVD+RW"},
    "dvd-ram": {"family": "dvd-ram", "profile": (0x12, "DVD-RAM"), "mid": "MXL RG04", "mid_line": "dvd-r",
                "sectors": DVD_RAM_SECTORS, "layers": 1, "erasable": True, "state": "blank", "label": "Maxell DVD-RAM"},
    "dvd+r-dl": {"family": "dvd-dl", "profile": (0x2B, "DVD+R DL"), "mid": "MKM/003/00", "mid_line": "dvd+r",
                 "sectors": DVD_DL_SECTORS, "layers": 2, "erasable": False, "state": "blank",
                 "label": "Verbatim DVD+R DL"},
    "bd-r-htl": {**_BD_R, "mid": "CMCMAG/BA5/0", "label": "CMC BD-R HTL"},
    # dvd+rw-mediainfo prints no recording polarity: real LTH detection is by MID (see the LTH note in
    # tests/test_mock_backend.py). The spec asks for "LTH in mediainfo", so this type adds a line the real tool
    # never prints. It is marked as such in the text.
    "bd-r-lth": {**_BD_R, "mid": "RITEK/BR3/0", "label": "Ritek BD-R LTH",
                 "mediainfo_extra": [" Recording Polarity:    LTH (low-to-high)  [mock-only line]"]},
    "bd-re": {"family": "bd", "profile": (0x43, "BD-RE"), "mid": "VERBAT/IMf/0", "mid_line": None,
              "sectors": BD_SECTORS, "layers": 1, "erasable": True, "state": "blank", "label": "Verbatim BD-RE"},
    "bd-r-dl": {**_BD_R, "family": "bd-dl", "mid": "VERBAT/IMk/0", "sectors": BD_DL_SECTORS, "layers": 2,
                "label": "Verbatim BD-R DL 50 GB"},
    "cd-r": {"family": "cd", "profile": (0x09, "CD-R"), "mid": None, "mid_line": None, "sectors": CD_SECTORS,
             "layers": 1, "erasable": False, "state": "blank", "atip": "97m24s01f", "atip_sectors": CD_ATIP_SECTORS,
             "write_type": "packet", "label": "Verbatim CD-R"},
    "cd-r-74": {"family": "cd", "profile": (0x09, "CD-R"), "mid": None, "mid_line": None,
                "sectors": CD_74_ATIP_SECTORS, "layers": 1, "erasable": False, "state": "blank", "atip": "97m26s66f",
                "atip_sectors": CD_74_ATIP_SECTORS, "write_type": "packet", "label": "Ritek CD-R 74 min"},
    "cd-rw": {"family": "cd", "profile": (0x0A, "CD-RW"), "mid": None, "mid_line": None, "sectors": CD_SECTORS,
              "layers": 1, "erasable": True, "state": "blank", "atip": "97m34s21f", "label": "Verbatim CD-RW"},
    "written-holoburn": {**_DVD_R, "state": "finalized", "tail": "holoburn", "iso_id": SEED_HOLOBURN_ID,
                         "disc_serial": None, "label": "A HoloBurn disc (stamped)"},
    "written-unknown-id": {**_DVD_R, "mid": None, "state": "finalized", "tail": "unknown-id", "iso_id": UNKNOWN_ID,
                           "label": "A stamped disc nobody knows"},
    "written-foreign": {**_DVD_R, "mid": None, "state": "finalized", "tail": "foreign", "label": "A movie disc"},
    "written-bd": {**_BD_R, "mid": "CMCMAG/BA5/0", "state": "finalized", "label": "A burned BD-R"},
    "unreadable": {**_DVD_R, "mid": None, "state": "finalized", "unreadable": True, "label": "An unreadable DVD-R"},
    "scratched": {**_DVD_R, "mid": None, "state": "finalized", "medium_error": "3/11/05", "label": "A scratched DVD-R"},
}


def profile(pid: str) -> dict[str, Any]:
    if pid not in PROFILES:
        raise KeyError(f"Unknown mock drive profile {pid!r}. Known: {', '.join(PROFILES)}")
    return PROFILES[pid]


def disc_type(tid: str) -> dict[str, Any]:
    if tid not in DISC_TYPES:
        raise KeyError(f"Unknown mock disc type {tid!r}. Known: {', '.join(DISC_TYPES)}")
    return DISC_TYPES[tid]


def reads_family(prof: dict[str, Any], family: str) -> bool:
    return family in prof.get("reads", [])
