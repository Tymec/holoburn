"""The burn helper's own program (app/burn_helper_client), driven against the virtual burner. Needs no drive or network."""

import ctypes
import io
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app" / "burn_helper_client"))

import holoburn_helper as hh  # noqa: E402
from tools.virtual_burner.check import run_check  # noqa: E402
from tools.virtual_burner.disc import MEDIA, Disc  # noqa: E402
from tools.virtual_burner.journal import Journal, read_journal  # noqa: E402
from tools.virtual_burner.mmc import Drive  # noqa: E402


class Burner:
    """The virtual burner behind the helper's transport, as Windows would connect it."""

    def __init__(self, folder: Path, kind: str):
        self.folder = folder
        self.disc = Disc(MEDIA[kind], folder / "disc.img")
        self.drive = Drive(self.disc, lambda e: self.journal.add(e))
        self.journal = Journal(folder, self.drive.as_dict)
        self.cdbs = []
        self.lines = []

    def send(self, cdb, out, want, timeout):
        self.cdbs.append(bytes(cdb))
        status, data, entry = self.drive.execute(cdb, out)
        self.journal.add(entry)
        if status:
            key, asc, ascq = self.last_sense(entry)
            raise hh.ScsiError(cdb, status, bytes([0x70, 0, key, 0, 0, 0, 0, 10, 0, 0, 0, 0, asc, ascq]) + bytes(4))
        return data[:want]

    @staticmethod
    def last_sense(entry):
        sense = entry["sense"]
        if isinstance(sense, str):
            return tuple(int(x, 16) for x in sense.replace(" ", "/").split("/")[:3])
        return tuple(sense)[:3]

    def mmc(self):
        return hh.Mmc(self.send, sleep=lambda s: None)

    def burn(self, data, media, speed=4, cancelled=lambda: False, go=lambda: None):
        self.mmc().burn(io.BytesIO(data), len(data) // 2048, media, speed, self.lines.append, cancelled, go)

    def check(self, **kwargs):
        self.journal.flush()
        self.journal.save_state()
        return [text for ok, text in run_check(self.folder, **kwargs) if not ok]

    def ops(self):
        return [c[0] for c in self.cdbs]


@pytest.fixture
def burner(tmp_path):
    made = []

    def make(kind):
        folder = tmp_path / kind
        folder.mkdir()
        made.append(Burner(folder, kind))
        return made[-1]

    yield make
    for b in made:
        b.journal.close()
        b.disc.close_file()


def image(sectors):
    return b"".join(struct.pack(">I", n) * 512 for n in range(sectors))


@pytest.mark.parametrize("kind,media,profile", [("dvd-r", "dvd", 0x11), ("dvd+r", "dvd", 0x1B), ("bd-r", "bdr", 0x41)])
def test_a_burn_is_complete_and_the_bytes_match(burner, tmp_path, kind, media, profile):
    b = burner(kind)
    assert b.mmc().info()["profile"] == profile
    iso = tmp_path / "x.iso"
    iso.write_bytes(image(1001))  # not a multiple of 16
    asked = []
    b.burn(iso.read_bytes(), media, go=lambda: asked.append(0x2A in b.ops() or 0xAA in b.ops()))
    assert asked == [False]  # the server is asked before the first write
    assert b.check(iso=iso, speed=4) == []
    assert any(line.startswith("Starting write at speed 4.0x") for line in b.lines)
    info = b.mmc().info()
    assert info["status"] == "complete"


def test_a_bd_r_is_never_formatted_and_is_streamed(burner):
    b = burner("bd-r")
    b.burn(image(64), "bdr")
    assert 0x04 not in b.ops()  # FORMAT UNIT would add spare areas
    writes = [c for c in b.cdbs if c[0] in (0x2A, 0xAA)]
    assert writes and all(c[0] == 0xAA and c[10] == 0x80 for c in writes)


@pytest.mark.parametrize("kind,media", [("dvd-r", "bdr"), ("bd-r", "dvd"), ("dvd+r", "cd")])
def test_the_wrong_kind_of_disc_is_refused_untouched(burner, kind, media):
    b = burner(kind)
    with pytest.raises(hh.Refused, match="another kind of disc"):
        b.burn(image(16), media)
    assert not {0x2A, 0xAA, 0x53, 0x5B, 0x04} & set(b.ops())


def test_a_written_disc_is_refused(burner):
    b = burner("dvd+r")
    b.burn(image(32), "dvd")
    with pytest.raises(hh.Refused, match="not blank"):
        b.burn(image(32), "dvd")


def test_an_empty_drive_is_refused(burner):
    b = burner("dvd-r")
    b.drive.disc = None
    with pytest.raises(hh.Refused, match="No media detected"):
        b.burn(image(32), "dvd")


def test_a_cancel_before_the_go_writes_nothing(burner):
    b = burner("dvd-r")

    def no():
        raise hh.Refused("cancelled")

    with pytest.raises(hh.Refused):
        b.burn(image(32), "dvd", go=no)
    assert not {0x2A, 0xAA, 0x53} & set(b.ops())


def test_a_cancel_during_the_burn_stops_it(burner):
    b = burner("dvd-r")
    with pytest.raises(hh.Cancelled):
        b.burn(image(3200), "dvd", cancelled=lambda: b.ops().count(0x2A) >= 5)
    assert b.ops().count(0x2A) == 5


def blank(**changes):
    return {"disc": True, "profile": 0x41, "name": "BD-R SRM", "status": "blank", "erasable": False, "layers": 1, "nwa": 0,
            "free": hh.BD_R_SECTORS, "spare": False, "speeds": [], **changes}


@pytest.mark.parametrize("changes,text", [
    ({"spare": True, "free": 11826176}, "spare areas"),
    ({"layers": 2}, "more than one layer"),
    ({"profile": 0x43, "name": "BD-RE", "erasable": True}, "writes DVD-R"),
    ({"free": 100}, "does not fit"),
    ({"status": "appendable"}, "not blank"),
])
def test_discs_that_are_refused(changes, text):
    with pytest.raises(hh.Refused, match=text):
        hh.check_disc(blank(**changes), "bdr", 1000)
    hh.check_disc(blank(), "bdr", 1000)


def test_the_speed_is_the_fastest_that_is_not_above_the_request():
    offered = [2770, 5540, 11080]
    assert hh.pick_speed(offered, "dvd", 4) == 5540
    assert hh.pick_speed(offered, "dvd", 6) == 5540
    assert hh.pick_speed(offered, "dvd", 1) == 2770
    assert hh.pick_speed([], "dvd", 2) == 2770


class FakeCd:
    """Only enough of a CD-R drive to see the commands: the virtual burner has no CD."""

    def __init__(self):
        self.sent = []
        self.done = False

    def send(self, cdb, out, want, timeout):
        self.sent.append((cdb, out))
        op = cdb[0]
        if op == 0x35:
            self.done = True
        if op == 0x12:
            return bytes(8) + b"FAKE    CD BURNER       1.00"
        if op == 0x46:
            return bytes([0, 0, 0, 8, 0, 0, 0, 9, 0, 0, 3, 4, 0, 9, 1, 0])
        if op == 0x51:
            return bytes([0, 32, 0x0E if self.done else 0]) + bytes(31)
        if op == 0x52:
            return bytes([0, 34, 1, 1, 0, 4, 0, 1]) + bytes(4) + struct.pack(">II", 0, 359846) + bytes(16)
        if op == 0x43:
            return bytes([0, 26, 0, 0, 0, 0, 0, 0, 97, 24, 1, 0, 79, 59, 71]) + bytes(13)
        if op == 0xAC:
            raise hh.ScsiError(cdb, 2, bytes([0x70, 0, 5, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x20, 0]))
        if op == 0x5A:
            return bytes(8) + bytes([0x85, 0x32]) + bytes(50)
        return b""


def test_a_cd_is_sent_as_one_disc_at_once_track():
    cd = FakeCd()
    hh.Mmc(cd.send, sleep=lambda s: None).burn(io.BytesIO(image(300)), 300, "cd", 8, lambda s: None, lambda: False, lambda: None)
    cue = next(out for cdb, out in cd.sent if cdb[0] == 0x5D)
    assert [cue[n:n + 8].hex() for n in range(0, 32, 8)] == [
        "4100001400000000", "4101001000000000", "4101011000000200", "41aa011400000600"]
    writes = [(struct.unpack_from(">i", cdb, 2)[0], len(out) // 2048) for cdb, out in cd.sent if cdb[0] == 0x2A]
    assert writes[0][0] == -150
    assert all(a + n == b for (a, n), (b, _) in zip(writes, writes[1:]))
    assert sum(writes[-1]) == 300
    page = next(out for cdb, out in cd.sent if cdb[0] == 0x55)[8:]
    assert page[2] == 0x42 and page[3] & 15 == 4 and page[4] & 15 == 8


def test_sense_data_in_both_formats():
    assert hh.parse_sense(bytes([0x70, 0, 2, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x3A, 1])) == (2, 0x3A, 1)
    assert hh.parse_sense(bytes([0x72, 5, 0x21, 2])) == (5, 0x21, 2)
    assert hh.parse_sense(b"") == (0, 0, 0)


def test_the_windows_structure_matches_ntddscsi_h():
    c = hh.spti_command(bytes([0x2A] + [0] * 9), 0x1000, 65536, reading=False, timeout=60)
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        T = hh.SptiCommand
        assert (T.DataTransferLength.offset, T.TimeOutValue.offset, T.DataBuffer.offset, T.SenseInfoOffset.offset, T.Cdb.offset) == (12, 16, 24, 32, 36)
        assert c.Length == 56 and c.SenseInfoOffset == T.Sense.offset
    assert c.SenseInfoOffset >= c.Length  # or Windows answers every command with error 87
    assert c.DataIn == 0 and hh.spti_command(bytes(6), 0, 0, True, 1).DataIn == 2


DRUTIL = """ Vendor   Product           Rev 
 HL-DT-ST DVDRAM GP65NB60   RF01

           Type: DVD-R                Name: /dev/disk4
       Sessions: 0                  Tracks: 0 
   Overwritable:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
     Space Free:  510:28:16         blocks:  2297888 /   4.71GB /   4.38GiB
     Space Used:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
    Writability: appendable, blank, overwritable
  Write Speeds: 8x, 4x, 2.4x
"""


def test_drutil_status_is_read():
    info = hh.parse_drutil(DRUTIL)
    assert (info["profile"], info["status"], info["free"], info["node"]) == (0x11, "blank", 2297888, "/dev/disk4")
    assert info["model"] == "HL-DT-ST DVDRAM GP65NB60" and len(info["speeds"]) == 3
    assert hh.parse_drutil(" Vendor   Product  Rev\n A  B  1\n\n   Type: No Media Inserted\n")["disc"] is False


# What macOS 15.8.5 printed for the virtual burner.
DRUTIL_15 = """ Vendor   Product           Rev 
 HOLOBURN VIRTUAL BURNER    1.00

           Type: DVD-R                Name: /dev/disk3
   Write Speeds: 2x, 4x, 6x, 8x
   Overwritable:  510:46:46         blocks:  2298496 /   4.71GB /   4.38GiB
     Space Free:  510:46:46         blocks:  2298496 /   4.71GB /   4.38GiB
     Space Used:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
    Writability: appendable, blank, overwritable
      Book Type: DVD-R (v5)
       Media ID: MCC 03RG20
"""


def test_drutil_of_macos_15_is_read():
    info = hh.parse_drutil(DRUTIL_15)
    assert (info["model"], info["revision"], info["profile"], info["status"]) == ("HOLOBURN VIRTUAL BURNER", "1.00", 0x11, "blank")
    assert (info["free"], info["node"], len(info["speeds"])) == (2298496, "/dev/disk3", 4)


def test_a_mac_without_growisofs_refuses_a_bdr_before_the_copy(monkeypatch, tmp_path):
    drive = hh.MacDrive()
    monkeypatch.setattr(hh, "growisofs_path", lambda: "")
    monkeypatch.setattr(hh, "check_disc", lambda *_a: None)
    monkeypatch.setattr(drive, "info", lambda: {"node": "/dev/disk4"})
    monkeypatch.setattr(hh, "fetch_image", lambda *_a: pytest.fail("25 GB were copied for nothing"))
    sent = []

    class FakeServer:
        def call(self, name, message, timeout=30.0):
            sent.append(message)
            return {}

    helper = hh.Helper(FakeServer(), lambda: drive, str(tmp_path))
    assert helper.burn("1", {"media": "bdr", "speed": 4, "size": 4096, "device": "disc drive"}) == 1
    assert "MacPorts" in str(sent) and "Nothing was written" in str(sent)


def test_hdiutil_output_becomes_a_tidy_log(monkeypatch, tmp_path):
    iso = tmp_path / "x.iso"
    iso.write_bytes(bytes(2048 * 100))
    tool = tmp_path / "hdiutil"
    tool.write_text("#!/bin/sh\nprintf 'MESSAGE:Writing track\\nPERCENT:-1.0\\nPERCENT:50.0\\nPERCENT:50.0\\nMESSAGE:Closing track\\nPERCENT:100.0\\n'\n")
    tool.chmod(0o755)
    drive = hh.MacDrive()
    monkeypatch.setattr(drive, "info", lambda: {})
    monkeypatch.setattr(hh, "check_disc", lambda *_a: None)
    monkeypatch.setattr(hh, "mac_burn_command", lambda *_a: [str(tool)])
    monkeypatch.setattr(hh, "run_tool", lambda *_a, **_k: (0, DRUTIL_LIST))
    log = []
    drive.burn(str(iso), "dvd", 4, log.append, lambda: False, lambda: None)
    assert log[1:] == ["Writing track", "102400/204800 ( 50.0%)", "Closing track", "204800/204800 (100.0%)"]


def test_a_new_python_on_a_mac_uses_the_certificates_of_macos(monkeypatch, tmp_path):
    asked = []
    known = hh.ssl.get_default_verify_paths()
    monkeypatch.setattr(hh.ssl, "create_default_context", lambda cafile=None: asked.append(cafile))
    apple = tmp_path / "cert.pem"
    apple.write_text("")
    monkeypatch.setattr(hh.sys, "platform", "darwin")
    monkeypatch.setattr(hh.ssl, "get_default_verify_paths", lambda: known._replace(cafile=None, capath=None))
    hh.trusted_roots(str(apple))
    monkeypatch.setattr(hh.ssl, "get_default_verify_paths", lambda: known._replace(cafile="/some/list.pem"))
    hh.trusted_roots(str(apple))
    assert asked == [str(apple), None]


DRUTIL_LIST = """   Vendor   Product           Rev   Bus       SupportLevel
1  MATSHITA DVD-R   UJ-85J    FM0S  ATAPI     Apple Shipping
"""
DRUTIL_LIST_TWO = DRUTIL_LIST + "2  HL-DT-ST DVDRAM GP65NB60   RF01  USB       Unsupported\n"


@pytest.mark.parametrize("listed", [(0, DRUTIL_LIST_TWO), (1, "drutil failed")])
def test_a_mac_burns_only_with_one_burner_it_can_be_sure_of(monkeypatch, tmp_path, listed):
    assert (hh.count_burners(DRUTIL_LIST), hh.count_burners(DRUTIL_LIST_TWO)) == (1, 2)
    iso = tmp_path / "x.iso"
    iso.write_bytes(bytes(2048 * 100))
    drive = hh.MacDrive()
    monkeypatch.setattr(drive, "info", lambda: {})
    monkeypatch.setattr(hh, "check_disc", lambda *_a: None)
    monkeypatch.setattr(hh, "run_tool", lambda cmd, *_a, **_k: listed if cmd == ["drutil", "list"] else pytest.fail(str(cmd)))
    monkeypatch.setattr(hh.subprocess, "Popen", lambda *_a, **_k: pytest.fail("a burn tool was started"))
    with pytest.raises(hh.Refused, match="Nothing was written"):
        drive.check_tools({}, "dvd")
    with pytest.raises(hh.Refused, match="Nothing was written"):
        drive.burn(str(iso), "dvd", 4, lambda _l: None, lambda: False, lambda: pytest.fail("go"))


@pytest.mark.parametrize("devices, copied", [(["F:"], False), (["E:", "F:"], True), (["E:", None], True)])
def test_a_drive_that_is_not_the_checked_one_is_not_burned(monkeypatch, tmp_path, devices, copied):
    class Fake:
        def __init__(self, device):
            self.device = device

        def info(self):
            return {}

        def check_tools(self, info, media):
            pass

        def burn(self, *_a):
            pytest.fail(f"burned on {self.device}")

    seen = list(devices)

    def find():
        device = seen.pop(0) if len(seen) > 1 else seen[0]
        return Fake(device) if device else None

    fetched, sent = [], []

    def fetch(*_a):
        fetched.append(True)
        path = tmp_path / "copy.iso"
        path.write_bytes(b"x")
        return str(path)

    class FakeServer:
        def call(self, name, message, timeout=30.0):
            sent.append(message)
            return {}

    monkeypatch.setattr(hh, "check_disc", lambda *_a: None)
    monkeypatch.setattr(hh, "fetch_image", fetch)
    helper = hh.Helper(FakeServer(), find, str(tmp_path))
    assert helper.burn("1", {"media": "dvd", "speed": 4, "size": 4096, "device": "E:"}) == 1
    assert bool(fetched) == copied and "Nothing was written" in str(sent)
    assert not (tmp_path / "copy.iso").exists()


def test_the_mac_burn_commands():
    info = {"node": "/dev/disk4"}
    bdr = hh.mac_burn_command(info, "/t/x.iso", "bdr", 4, "/x/growisofs")
    assert bdr[0] == "/x/growisofs" and bdr[-1] == "/dev/disk4=/t/x.iso" and "-use-the-force-luke=spare:none" in bdr
    assert hh.mac_burn_command(info, "/t/x.iso", "dvd", 4, "/x/growisofs")[0] == "hdiutil"  # what was tested on a Mac
    assert hh.mac_burn_command(info, "/t/x.iso", "dvd", 4, "")[0] == "hdiutil"
    assert hh.mac_burn_command(info, "/t/x.iso", "cd", 8, "/x/growisofs")[0] == "hdiutil"
    with pytest.raises(hh.Refused, match="growisofs"):
        hh.mac_burn_command(info, "/t/x.iso", "bdr", 4, "")
