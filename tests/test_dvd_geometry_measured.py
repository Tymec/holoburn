import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from dvd_geometry import dvd_geometry  # noqa: E402


def test_a_measured_dvd_export_is_found_by_its_file_name(tmp_path):
    preset = {"id": "discprobe-dvd-r", "totalSectors": 2295104, "innerRadiusMm": 23.98,
              "outerRadiusMm": 57.99, "pitchLinear": 0.74, "pitchQuadratic": 0.0, "pitchCubic": 0.0}
    (tmp_path / "CIPHER-7-DVD-RW-measured.json").write_text(
        json.dumps({"preset": preset, "fit": {}, "source": {}}), encoding="utf-8")
    geo = dvd_geometry("CIPHER-7-DVD-RW-measured", tmp_path)
    assert geo["totalSectors"] == 2295104
    assert abs(geo["innerRadiusMm"] - 23.98) < 1e-9
