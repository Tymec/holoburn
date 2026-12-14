"""A custom preset can be downloaded, to share it."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))


def test_download_is_the_uploaded_file_and_nothing_else():
    from fastapi.testclient import TestClient
    import server

    body = b'{"name": "mine", "totalSectors": 2298496, "innerRadiusMm": 23.9, "outerRadiusMm": 58.0}'
    with TestClient(server.app) as c:
        assert c.post("/api/presets/upload", files={"file": ("mine-download.json", body)}).status_code == 200
        r = c.get("/api/presets/mine-download/download")
        assert r.status_code == 200 and r.content == body
        assert 'filename="mine-download.json"' in r.headers["content-disposition"]
        assert c.get("/api/presets/nothing-here/download").status_code == 404
        assert c.get("/api/presets/..%2F..%2Fsettings/download").status_code in (400, 404)
