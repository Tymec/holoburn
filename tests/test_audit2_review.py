"""The final review of the second audit: hologram limits for older projects, AI 3D requests at the same time, console names."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.get("HOLOBURN_DATA_DIR") or os.environ.setdefault("HOLOBURN_DATA_DIR", tempfile.mkdtemp(prefix="hd-test-"))

import gen_limits  # noqa: E402
import mcp_tools  # noqa: E402
import server  # noqa: E402
from jsharness import JS, block, func, run  # noqa: E402

PARALLAX = (ROOT / "app/static/parallax.js").read_text(encoding="utf-8")


def js_func(name: str) -> str:
    i = PARALLAX.index(f"\nfunction {name}(")
    return PARALLAX[i + 1 : PARALLAX.index("\n}\n", i) + 3]


def test_an_older_project_is_rebuilt_at_the_limits_the_disc_builder_stopped_at():
    old = {"width": 12.0, "move_x": 5.0, "move_y": -35.0}
    mcp_tools._clamp_saved_place(old, {}, gen_limits, bdr=False)
    assert old == {"width": 15.0, "move_x": 5.0, "move_y": -30.0}
    turned = {"move_x": -35.0, "move_y": -35.0, "parallax_axis": "vertical"}
    mcp_tools._clamp_saved_place(turned, {}, gen_limits, bdr=False)
    assert (turned["move_x"], turned["move_y"]) == (-30.0, -35.0)
    asked = {"move_y": -35.0}
    mcp_tools._clamp_saved_place(asked, {"move_y": -35.0}, gen_limits, bdr=False)
    assert asked["move_y"] == -35.0  # the caller's own number is refused later, not changed
    bdr = {"width": 9.0, "move_y": -45.0}
    mcp_tools._clamp_saved_place(bdr, {}, gen_limits, bdr=True)
    assert bdr == {"width": 9.0, "move_y": -45.0}


def test_a_size_of_its_own_does_not_get_the_default_coverages_place(monkeypatch):
    monkeypatch.setattr(server, "_load_settings", lambda: {**server.DEFAULT_SETTINGS, "default_coverage": "full"})
    blank = dict.fromkeys(("width", "large", "move_x", "move_y"))
    fill = lambda **sent: server._hologram_defaults({**blank, **sent}, patches=False, placed=False, vertical=False)  # noqa: E731
    assert fill() == {"width": 116.0, "large": True, "move_x": 0.0, "move_y": -30.0}
    assert fill(large=False) == {"width": server.HOLO_DEFAULT_WIDTH, "large": False, "move_x": 0.0, "move_y": 0.0}
    assert fill(width=30.0) == {"width": 30.0, "large": False, "move_x": 0.0, "move_y": 0.0}
    assert fill(move_x=5.0) == {"width": 116.0, "large": True, "move_x": 5.0, "move_y": -30.0}


def test_ai_3d_requests_at_the_same_time_are_limited(monkeypatch):
    answer, calls = threading.Event(), []

    def generate(prompt, settings, **_):
        calls.append(prompt)
        assert answer.wait(10)
        raise RuntimeError("no model")

    monkeypatch.setattr(server, "generate_3d_mesh_glb", generate)
    monkeypatch.setattr(server, "_load_settings", lambda: {"ai_enabled": True, "ai_3d_provider": "meshy"})
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "JOB_ORDER", [])
    monkeypatch.setattr(server, "_AI_3D_WAITING", [])

    async def until(cond):
        for _ in range(300):
            if cond():
                return
            await asyncio.sleep(0.02)
        raise AssertionError("timed out")

    async def ask(prompt):
        return await server.api_ai_generate_3d(prompt=prompt, name="", tags="", ref_library_item_id=None, ref_image=None)

    async def main():
        jobs = [server.JOBS[(await ask(f"cube {n}"))["job_id"]] for n in range(server.MAX_AI_3D)]
        await until(lambda: len(calls) == server.MAX_AI_3D)
        # a cancelled one still counts: the provider has the request
        await server.cancel_job(jobs[0].id)
        await until(lambda: jobs[0].finished_at is not None)
        with pytest.raises(HTTPException) as e:
            await ask("one more")
        assert e.value.status_code == 429 and len(calls) == server.MAX_AI_3D
        answer.set()
        await until(lambda: server._ai_3d_open() == 0)
        await ask("later")
        await until(lambda: len(calls) == server.MAX_AI_3D + 1 and server._ai_3d_open() == 0)

    asyncio.run(main())


def test_the_hologram_form_stays_inside_the_limits():
    run("const PARALLAX_FORMS = " + PARALLAX[PARALLAX.index("const PARALLAX_FORMS = ") + 23 : PARALLAX.index("\n};\n", PARALLAX.index("const PARALLAX_FORMS = ")) + 3]
        + "\nconst FULL_DISC_MOVE_MM = 40; let bdr = false, vertical = false;\n"
        + "const isBdrPresetId = () => bdr, isVerticalParallax = () => vertical, isHoloFullDisc = () => false;\n"
        + js_func("holoMoveLimits") + js_func("syncHoloMoveRange") + js_func("clampHoloMoves") + """
const f = (n) => $(`#form-hologram [name="${n}"]`);
const set = (w, x, y) => { f("width").value = w; f("width").max = "116"; f("move_x").value = x; f("move_y").value = y; clampHoloMoves(); };
const got = () => ["width", "move_x", "move_y"].map((n) => f(n).value).join();
set("12", "5", "-35"); check(got() === "15,5,-30", "horizontal " + got());
vertical = true; set("50", "-35", "-35"); check(got() === "50,-30,-35", "vertical " + got());
vertical = false; bdr = true; set("9", "0", "-40"); check(got() === "9,0,-40", "BD-R " + got());
set("", "0", "0"); check(got() === ",0,0", "an empty field stays empty " + got());
""")


def test_an_invalid_field_in_a_closed_drawer_opens_it():
    run("const handlers = {}; document.addEventListener = (t, fn, capture) => { handlers[t] = [fn, capture]; };\n"
        + block('document.addEventListener("invalid"', "}, true);\n") + """
const outer = { open: false, parentElement: { closest: () => null } };
const inner = { open: false, parentElement: { closest: () => outer } };
handlers.invalid[0]({ target: { closest: () => inner } });
check(inner.open && outer.open && handlers.invalid[1] === true, "closed");
""")


def test_the_loading_order_of_the_hologram_form():
    load = func("applyHologramParams")
    assert load.index("syncHoloFullDiscUI()") < load.index("clampHoloMoves()") < load.index("setHoloFitRing(")
    panels = func("syncBdrPanels")
    assert panels.index("[data-bdr-off]") < panels.index("syncGratingPairUI()")
    assert "currentJobInfo?.id === jobId ? currentJobInfo : null" in JS
