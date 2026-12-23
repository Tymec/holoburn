"""Control API, `/mock` page and banner of the mock drive (docs/specs/mock-drive.md, sections 3.6 and 3.7).

`install(app, backend)` is called by server.py only when HOLOBURN_MOCK=1, so on a real install none of these routes
exist (404). They are for the web UI only: a request that carries an assistant or script key gets 403, so an agent
under test cannot reach the drive's switches through MCP. The routes work on the process's MockBackend (looked up on
each call, so a test can swap it).
"""

import contextlib
import html
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse

from . import controls, profiles, scenario, seed
from .backend import MockBackend
from .controls import ControlError
from .state import drive_profiles

try:
    import drive_backend
    from assistants import current_actor
except ImportError:  # pragma: no cover - imported as a package
    from app import drive_backend
    from app.assistants import current_actor

STATIC_DIR = Path(__file__).resolve().parent / "static"
SCENARIO_ENV = "HOLOBURN_MOCK_SCENARIO"

router = APIRouter()


def _backend() -> MockBackend:
    be = drive_backend.get_backend()
    if not isinstance(be, MockBackend):  # not mock mode: the routes must not exist
        raise HTTPException(status_code=404, detail="Not Found")
    return be


def _owner_only() -> MockBackend:
    be = _backend()
    if current_actor.get() is not None:
        raise HTTPException(status_code=403, detail="The mock drive controls are for the owner, in the web UI: keys cannot use them")
    return be


def _do(be: MockBackend, name: str, args: Any) -> None:
    try:
        with be.state.edit() as d:
            controls.ACTIONS[name](d, args, "api")
    except ControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None


def _view(be: MockBackend) -> dict[str, Any]:
    d = be.state.snapshot()
    return {
        "state": d,
        "profiles": {pid: {"label": p.get("label", pid)} for pid, p in drive_profiles(d).items()},
        "disc_types": {tid: {"label": t.get("label", tid), "family": t.get("family"), "mid": t.get("mid"),
                             "state": t.get("state", "blank")} for tid, t in profiles.DISC_TYPES.items()},
        "faults": list(controls.FAULTS),
        "disc_states": list(controls.DISC_STATES),
        "scenarios": scenario.list_scenarios(be.state),
        "scenario": d.get("scenario"),
        "device": be.device,
        "present": be.present(),
    }


@router.get("/api/mock/state")
async def mock_state(be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    return _view(be)


@router.post("/api/mock/drive")
async def mock_drive(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    _do(be, "drive", payload)
    return _view(be)


@router.post("/api/mock/tray")
async def mock_tray(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    _do(be, "tray", payload)
    return _view(be)


@router.post("/api/mock/disc")
async def mock_disc(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    _do(be, "disc", payload)
    return _view(be)


@router.post("/api/mock/fault")
async def mock_fault(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    _do(be, "fault", payload)
    return _view(be)


@router.delete("/api/mock/fault")
async def mock_fault_clear_all(be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    try:
        with be.state.edit() as d:
            controls.unfault(d, None)
    except ControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    return _view(be)


@router.delete("/api/mock/fault/{name}")
async def mock_fault_clear(name: str, be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    try:
        with be.state.edit() as d:
            controls.unfault(d, name)
    except ControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    return _view(be)


@router.post("/api/mock/speed")
async def mock_speed(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    _do(be, "speed", payload)
    return _view(be)


@router.post("/api/mock/reset")
async def mock_reset(be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    scenario._cancel_timers()
    be.state.reset()
    with be.state.edit() as d:
        controls.log_event(d, "api", "mock state reset to the default")
    return _view(be)


@router.get("/api/mock/scenarios")
async def mock_scenarios(be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    return {"scenarios": scenario.list_scenarios(be.state)}


@router.post("/api/mock/scenario")
async def mock_scenario(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    """{"name": "..."} loads a shipped or saved scenario; any other JSON object is a scenario itself."""
    try:
        scn = scenario.read_scenario(be.state, payload["name"]) if set(payload) == {"name"} else payload
        scenario.apply(be.state, scn, "api")
    except ControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    return _view(be)


@router.post("/api/mock/seed")
def mock_seed(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    """{"scenario": "..."}: replace the data folder with the scenario's seed (spec section 4) and load its mock state.
    Refused (409) while a job is queued or running. A plain `def`: seeding takes seconds and must not block the loop."""
    name = payload.get("scenario")
    if not isinstance(name, str) or not name:
        raise HTTPException(status_code=400, detail='Give {"scenario": "<name>"}')
    if seed.jobs_busy():
        raise HTTPException(status_code=409, detail="A job is queued or running: seeding would pull its data away. Wait or cancel it.")
    if be.state.path is None:
        raise HTTPException(status_code=409, detail="This mock drive keeps its state in memory only: it has no data folder to seed")
    try:
        scn = scenario.read_scenario(be.state, name)
        if not scn.get("seed"):
            raise HTTPException(status_code=400, detail=f"Scenario {name!r} has no data seed")
        scenario.apply(be.state, scn, "api")  # seeds the data folder first (seed.seed), then loads the mock state
    except ControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    return {"seeded": seed.seeded_name(be.state.path.parent.parent), **_view(be)}


@router.get("/api/mock/scenario/export")
async def mock_scenario_export(name: str = "export", be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    try:
        return scenario.export(be.state, scenario.valid_name(name))
    except ControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None


@router.post("/api/mock/scenario/save")
async def mock_scenario_save(payload: dict[str, Any] = Body(...), be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    try:
        path = scenario.save(be.state, payload.get("name"), str(payload.get("description", "")))
    except ControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    return {"saved": path.name, **_view(be)}


@router.get("/api/mock/events")
async def mock_events(be: MockBackend = Depends(_owner_only)) -> dict[str, Any]:
    return {"events": be.state.snapshot()["events"]}


@router.get("/mock", response_class=HTMLResponse)
async def mock_page(be: MockBackend = Depends(_owner_only)) -> FileResponse:
    return FileResponse(STATIC_DIR / "mock.html", media_type="text/html", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- banner (section 3.7)


def mode_info(backend: Any) -> dict[str, Any]:
    """GET /api/mode: {"mock": false} on a real install."""
    if not isinstance(backend, MockBackend):
        return {"mock": False}
    d = backend.state.snapshot()
    return {"mock": True, "scenario": d.get("scenario"), "speed": d.get("speed")}


def inject_banner(page: str, backend: Any) -> str:
    """index.html with the MOCK banner, body.mock and "(mock)" in the title. Done on the server, so the banner shows
    even when app.js fails; app.js only keeps its text current."""
    info = mode_info(backend)
    if not info["mock"]:
        return page
    scn = html.escape(str(info.get("scenario") or "none"))
    banner = (
        f'<div id="mock-banner" class="mock-banner" role="alert"><strong>MOCK DRIVE - nothing is real.</strong> '
        f'<span id="mock-banner-info">Scenario: {scn}, speed x{int(info.get("speed") or 0)}.</span> '
        f'<a href="/mock">Open mock controls</a></div>'
    )
    page = page.replace("<title>HoloBurn</title>", "<title>HoloBurn (mock)</title>", 1)
    return page.replace("<body>", f'<body class="mock">\n  {banner}', 1)


def install(app: FastAPI, backend: Any = None) -> None:
    """Add the routes (mock mode only) and load the scenario named by HOLOBURN_MOCK_SCENARIO, if any."""
    app.include_router(router)
    be = backend if backend is not None else drive_backend.get_backend()
    name = os.environ.get(SCENARIO_ENV, "").strip()
    if name and isinstance(be, MockBackend):
        try:
            scenario.apply(be.state, scenario.read_scenario(be.state, name), "startup")
        except ControlError as e:
            raise SystemExit(f"{SCENARIO_ENV}={name!r}: {e}") from None
    if seed.PENDING:  # a seed asked for at start-up runs after the server's own start-up (it removes stuck-build files)
        _run_seeds_after_startup(app)



def _run_seeds_after_startup(app: FastAPI) -> None:
    orig = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a: FastAPI):
        async with orig(a) as state:
            await run_in_threadpool(seed.run_pending)
            yield state

    app.router.lifespan_context = lifespan
