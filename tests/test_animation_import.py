"""An animation can come in as a ZIP of frames, and an animated WebP counts as one."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import zipfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))


def _png(shade: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (shade, shade, shade)).save(buf, "PNG")
    return buf.getvalue()


def test_zip_of_frames_in_name_order_and_animated_webp():
    from fastapi.testclient import TestClient
    import server

    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as zf:
        for n in (10, 2, 1):
            zf.writestr(f"frames/f{n}.png", _png(n * 20))
        zf.writestr("__MACOSX/frames/._f1.png", b"junk")
        zf.writestr("readme.txt", "hi")

    moving = io.BytesIO()
    a, b = Image.new("RGB", (16, 16), "black"), Image.new("RGB", (16, 16), "white")
    a.save(moving, "WEBP", save_all=True, append_images=[b], duration=100)

    with TestClient(server.app) as c:
        r = c.post("/api/library/create-compound", data={"kind": "video"}, files=[("files", ("a.zip", packed.getvalue()))])
        assert r.status_code == 200, r.text
        item = r.json()["item"]
        assert (item["kind"], item["frame_count"]) == ("video", 3)
        gif = server._library_item_dir(item["id"]) / "files" / "animation.gif"
        with Image.open(gif) as im:
            shades = []
            for i in range(3):
                im.seek(i)
                shades.append(im.convert("L").getpixel((0, 0)))
        assert shades == sorted(shades)

        r = c.post("/api/library/import", files={"file": ("clip.webp", moving.getvalue())})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.get("item", body)["kind"] == "video"
