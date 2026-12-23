"""MCP prompts: short, reviewed workflow scripts for agents (docs/specs/assistants.md section 11.3.2).

Each prompt returns one `user` text message that names the tools in order. Argument values are quoted with
json.dumps, are at most 200 characters and may not contain control characters.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

try:
    from mcp_server import RpcError
except ImportError:  # pragma: no cover - package-style import
    from app.mcp_server import RpcError

MAX_VALUE_LEN = 200
DISC_TYPES = ("hologram", "tilt", "art2d", "zoetrope")


@dataclass
class Arg:
    name: str
    description: str
    required: bool = False


@dataclass
class Prompt:
    name: str
    title: str
    description: str
    arguments: list[Arg]
    needs_write: bool
    build: Callable[[dict[str, str]], str] = field(repr=False, default=lambda a: "")

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name, "title": self.title, "description": self.description,
            "arguments": [{"name": a.name, "description": a.description, "required": a.required} for a in self.arguments],
        }


def _q(v: Any) -> str:
    return json.dumps(str(v), ensure_ascii=False)


def _int_arg(args: dict[str, str], name: str, lo: int, hi: int) -> "int | None":
    raw = args.get(name)
    if raw is None or raw == "":
        return None
    try:
        n = int(raw.strip())
    except ValueError:
        raise RpcError(-32602, f"Argument '{name}' must be an integer from {lo} to {hi}") from None
    if not lo <= n <= hi:
        raise RpcError(-32602, f"Argument '{name}' must be an integer from {lo} to {hi}")
    return n


def _make_hologram_disc(a: dict[str, str]) -> str:
    dt = a.get("disc_type")
    if dt and dt not in DISC_TYPES:
        raise RpcError(-32602, f"Argument 'disc_type' must be one of {', '.join(DISC_TYPES)}")
    kind = (f"Make a {dt} disc (generate_{'hologram' if dt == 'hologram' else dt})." if dt
            else "Pick the disc type from the asset kind: a model, depth image, stereo pair or frame set gives generate_hologram; "
                 "tilt images give generate_tilt; a plain image gives generate_art2d; a video or GIF gives generate_zoetrope.")
    preset = f" Use preset {_q(a['preset'])}." if a.get("preset") else " Use the default preset (list_presets shows the choices)."
    return (
        f"Make a holographic disc from the library asset {_q(a['asset'])}. "
        "Find it with list_library (q=) or get_asset. If it is an image without a depth map and you want a hologram, run estimate_depth first. "
        f"{kind}{preset} "
        "Then poll job_status until the job is done. When it is done, show the layout with view target=output_preview "
        "and the LED look with view target=output_hologram, and describe what you see. "
        "Finish with a burn_iso dry run (dry_run:true) and report the result. Do not start a real burn: ask the user first."
    )


def _burn_batch(a: dict[str, str]) -> str:
    copies = _int_arg(a, "copies", 1, 50)
    n = f"Burn {copies} copies" if copies else "Burn as many copies as the selected batch still needs (see lookup what=batch)"
    return (
        f"{n} of the ISO {_q(a['iso_id'])}. Start with lookup what=batch. "
        "For each disc, in order: drive_info until a blank disc is loaded (ask the user to insert one and wait); "
        "burn_iso as a dry run; burn_iso with dry_run:false (the user confirms in a form or in the HoloBurn window; never work around that); "
        "burn_request_status and job_status until the burn is done; ask the user to inspect the disc; "
        "the burn has already logged and counted the disc, so find its entry with lookup what=batch (the newest history entry) "
        "and call log_batch_outcome with that entry_id and their verdict; drive_tray with eject. Stop at the first failure and report it."
    )


def _calibrate_new_spindle(a: dict[str, str]) -> str:
    speed = f" at speed {_q(a['speed'])}" if a.get("speed") else ""
    return (
        f"Calibrate HoloBurn for a new spindle of discs{speed}. "
        "1) calibrate action make_random_iso. 2) Burn the random ISO for this disc kind (__calibration_random__ for DVD, __calibration_random_cd__ for CD, "
        "__calibration_random_bd__ for BD-R) with burn_iso dry_run:false "
        "(the user approves it) and wait for the burn. 3) calibrate action timing. 4) calibrate action geo. "
        "5) calibrate action export_preset. Then report the new preset and what changed."
    )


def _review_recent_outputs(a: dict[str, str]) -> str:
    count = _int_arg(a, "count", 1, 10) or 5
    return (
        f"Review the {count} most recent outputs. Call list_isos (limit {count}). For each output run view target=output_preview "
        "and view target=output_hologram, and note anything wrong (empty or cropped art, missing preview). "
        "Finish with a short list of which outputs are ready to burn and which need another look. Do not start any burn."
    )


PROMPTS: list[Prompt] = [
    Prompt("make_hologram_disc", "Make a hologram disc", "Turn a library asset into a disc image and check it.",
           [Arg("asset", "Library item id or name", True), Arg("disc_type", "hologram, tilt, art2d or zoetrope (default: from the asset)"),
            Arg("preset", "Disc preset id")], True, _make_hologram_disc),
    Prompt("burn_batch", "Burn a batch of discs", "Burn copies of an ISO one disc at a time, with a check after each.",
           [Arg("iso_id", "Output id of the ISO to burn", True), Arg("copies", "How many copies, 1-50 (default: what the batch needs)")],
           True, _burn_batch),
    Prompt("calibrate_new_spindle", "Calibrate a new spindle", "Burn the calibration disc and export a preset.",
           [Arg("speed", "Burn speed")], True, _calibrate_new_spindle),
    Prompt("review_recent_outputs", "Review recent outputs", "Look at the newest outputs and say which are ready to burn.",
           [Arg("count", "How many outputs, 1-10 (default 5)")], False, _review_recent_outputs),
]
BY_NAME = {p.name: p for p in PROMPTS}


class Prompts:
    async def handle(self, method: str, params: dict[str, Any], actor: Any) -> dict[str, Any]:
        # Read-only keys (package C sets actor.scope) see only the prompts that need no write access.
        read_only = getattr(actor, "scope", "full") == "read"
        visible = [p for p in PROMPTS if not (read_only and p.needs_write)]
        if method == "prompts/list":
            return {"prompts": [p.describe() for p in visible]}
        if method == "prompts/get":
            name = params.get("name")
            prompt = next((p for p in visible if p.name == name), None) if isinstance(name, str) else None
            if prompt is None:
                raise RpcError(-32602, f"Unknown prompt: {str(name)[:80]}")
            raw = params.get("arguments")
            if raw is None:
                raw = {}
            if not isinstance(raw, dict):
                raise RpcError(-32602, "arguments must be an object")
            known = {a.name for a in prompt.arguments}
            args: dict[str, str] = {}
            for k, v in raw.items():
                if k not in known:
                    raise RpcError(-32602, f"Unknown argument '{str(k)[:40]}'")
                if not isinstance(v, str):
                    raise RpcError(-32602, f"Argument '{k}' must be a string")
                if len(v) > MAX_VALUE_LEN:
                    raise RpcError(-32602, f"Argument '{k}' is too long (max {MAX_VALUE_LEN} characters)")
                if any(ord(c) < 32 or ord(c) == 127 for c in v):
                    raise RpcError(-32602, f"Argument '{k}' contains control characters")
                args[k] = v
            for a in prompt.arguments:
                if a.required and not args.get(a.name, "").strip():
                    raise RpcError(-32602, f"Missing required argument '{a.name}'")
            text = prompt.build(args)
            return {"description": prompt.description,
                    "messages": [{"role": "user", "content": {"type": "text", "text": text[:1500]}}]}
        raise RpcError(-32601, f"Method not found: {method}")
