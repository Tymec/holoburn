"""Parametric shader preset library shared by WebGL preview, thumbnails, and 3D hologram views."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

DEFAULT_SHADER_PARAMS: dict[str, Any] = {
    "ambient": 0.28,
    "diffuse": 0.66,
    "diffuse_gamma": 1.10,
    "fill": 0.30,
    "spec_strength": 0.22,
    "spec_power": 24.0,
    "rim_strength": 0.14,
    "rim_power": 2.5,
    "cel_steps": 0,
    "outline_width": 0.0,
    "albedo_mix": 1.0,
    "contrast": 1.0,
    "unlit": False,
    "invert": False,
}

BUILTIN_SHADERS: list[dict[str, Any]] = [
    {
        "id": "standard",
        "label": "Standard (Smooth)",
        "description": "Balanced key + fill studio lighting with natural model textures.",
        "builtin": True,
        "params": {
            "ambient": 0.28,
            "diffuse": 0.66,
            "diffuse_gamma": 1.10,
            "fill": 0.30,
            "spec_strength": 0.22,
            "spec_power": 24.0,
            "rim_strength": 0.14,
            "rim_power": 2.5,
            "cel_steps": 0,
            "outline_width": 0.0,
            "albedo_mix": 1.0,
            "contrast": 1.0,
            "unlit": False,
            "invert": False,
        },
    },
    {
        "id": "dramatic",
        "label": "Dramatic (Holo Contrast)",
        "description": "Deep shadows, punchy key light, crisp rim and specular for high-contrast discs.",
        "builtin": True,
        "params": {
            "ambient": 0.05,
            "diffuse": 1.12,
            "diffuse_gamma": 1.85,
            "fill": 0.08,
            "spec_strength": 0.65,
            "spec_power": 28.0,
            "rim_strength": 0.58,
            "rim_power": 2.5,
            "cel_steps": 0,
            "outline_width": 0.0,
            "albedo_mix": 1.0,
            "contrast": 1.18,
            "unlit": False,
            "invert": False,
        },
    },
    {
        "id": "toon",
        "label": "Toon (Cel + Outline)",
        "description": "3-band cel shading with dark silhouette ink outline.",
        "builtin": True,
        "params": {
            "ambient": 0.20,
            "diffuse": 0.80,
            "diffuse_gamma": 1.0,
            "fill": 0.0,
            "spec_strength": 0.0,
            "spec_power": 24.0,
            "rim_strength": 0.0,
            "rim_power": 2.5,
            "cel_steps": 3,
            "outline_width": 0.28,
            "albedo_mix": 1.0,
            "contrast": 1.05,
            "unlit": False,
            "invert": False,
        },
    },
    {
        "id": "unlit",
        "label": "Unlit (Flat / No Lighting)",
        "description": "Pure texture or vertex color with no shading or shadows.",
        "builtin": True,
        "params": {
            "ambient": 1.0,
            "diffuse": 0.0,
            "diffuse_gamma": 1.0,
            "fill": 0.0,
            "spec_strength": 0.0,
            "spec_power": 24.0,
            "rim_strength": 0.0,
            "rim_power": 2.5,
            "cel_steps": 0,
            "outline_width": 0.0,
            "albedo_mix": 1.0,
            "contrast": 1.0,
            "unlit": True,
            "invert": False,
        },
    },
    {
        "id": "xray_holo",
        "label": "X-Ray / Hologram Rim",
        "description": "Dark interior with bright Fresnel silhouette glow — pops on diffraction discs.",
        "builtin": True,
        "params": {
            "ambient": 0.04,
            "diffuse": 0.24,
            "diffuse_gamma": 1.50,
            "fill": 0.04,
            "spec_strength": 0.35,
            "spec_power": 32.0,
            "rim_strength": 1.45,
            "rim_power": 1.9,
            "cel_steps": 0,
            "outline_width": 0.0,
            "albedo_mix": 0.20,
            "contrast": 1.15,
            "unlit": False,
            "invert": False,
        },
    },
    {
        "id": "sculpt_clay",
        "label": "Sculpt / Clay (Geometry)",
        "description": "Ignores noisy or dark textures so pure 3D geometry reads cleanly on disc.",
        "builtin": True,
        "params": {
            "ambient": 0.16,
            "diffuse": 0.84,
            "diffuse_gamma": 1.35,
            "fill": 0.22,
            "spec_strength": 0.18,
            "spec_power": 20.0,
            "rim_strength": 0.32,
            "rim_power": 2.6,
            "cel_steps": 0,
            "outline_width": 0.0,
            "albedo_mix": 0.0,
            "contrast": 1.10,
            "unlit": False,
            "invert": False,
        },
    },
    {
        "id": "chrome_spec",
        "label": "Chrome / Specular",
        "description": "Tight, high-intensity metallic highlights ideal for armor, mechs, and glass.",
        "builtin": True,
        "params": {
            "ambient": 0.08,
            "diffuse": 0.58,
            "diffuse_gamma": 1.60,
            "fill": 0.10,
            "spec_strength": 1.55,
            "spec_power": 56.0,
            "rim_strength": 0.72,
            "rim_power": 2.2,
            "cel_steps": 0,
            "outline_width": 0.0,
            "albedo_mix": 0.55,
            "contrast": 1.22,
            "unlit": False,
            "invert": False,
        },
    },
    {
        "id": "blueprint",
        "label": "Blueprint / Inked Contour",
        "description": "High-contrast 2-tone cel shading with crisp outlines and minimal texture noise.",
        "builtin": True,
        "params": {
            "ambient": 0.14,
            "diffuse": 0.88,
            "diffuse_gamma": 1.15,
            "fill": 0.0,
            "spec_strength": 0.0,
            "spec_power": 24.0,
            "rim_strength": 0.0,
            "rim_power": 2.5,
            "cel_steps": 2,
            "outline_width": 0.34,
            "albedo_mix": 0.25,
            "contrast": 1.20,
            "unlit": False,
            "invert": False,
        },
    },
]

BUILTIN_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in BUILTIN_SHADERS}


def _default_data_dir() -> Path:
    return Path(os.environ.get("HOLOBURN_DATA_DIR", "/data"))


def _shaders_file(data_dir: Path | None = None) -> Path:
    return (data_dir or _default_data_dir()) / "shaders.json"


def clamp_shader_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}

    def _f(key: str, lo: float, hi: float) -> float:
        try:
            v = float(src.get(key, DEFAULT_SHADER_PARAMS[key]))
        except (TypeError, ValueError):
            v = float(DEFAULT_SHADER_PARAMS[key])
        return round(max(lo, min(hi, v)), 3)

    try:
        cel = int(round(float(src.get("cel_steps", DEFAULT_SHADER_PARAMS["cel_steps"]))))
    except (TypeError, ValueError, OverflowError):
        cel = 0
    cel = max(0, min(5, cel))

    return {
        "ambient": _f("ambient", 0.0, 1.0),
        "diffuse": _f("diffuse", 0.0, 1.6),
        "diffuse_gamma": _f("diffuse_gamma", 0.4, 3.0),
        "fill": _f("fill", 0.0, 1.0),
        "spec_strength": _f("spec_strength", 0.0, 2.0),
        "spec_power": _f("spec_power", 4.0, 96.0),
        "rim_strength": _f("rim_strength", 0.0, 2.0),
        "rim_power": _f("rim_power", 0.8, 6.0),
        "cel_steps": cel,
        "outline_width": _f("outline_width", 0.0, 0.5),
        "albedo_mix": _f("albedo_mix", 0.0, 1.0),
        "contrast": _f("contrast", 0.5, 2.0),
        "unlit": bool(src.get("unlit", False)),
        "invert": bool(src.get("invert", False)),
    }


def _slugify_shader_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    if not slug:
        slug = "custom_shader"
    if slug in BUILTIN_BY_ID:
        slug = f"custom_{slug}"
    return slug[:40]


def load_custom_shaders(data_dir: Path | None = None) -> list[dict[str, Any]]:
    path = _shaders_file(data_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set(BUILTIN_BY_ID.keys())
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("id") or "").strip().lower()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        out.append(
            {
                "id": sid,
                "label": str(entry.get("label") or sid).strip()[:64] or sid,
                "description": str(entry.get("description") or "").strip()[:180],
                "builtin": False,
                "params": clamp_shader_params(entry.get("params")),
            }
        )
    return out


def _write_custom_shaders(items: list[dict[str, Any]], data_dir: Path | None = None) -> None:
    path = _shaders_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(items, indent=2), encoding="utf-8")
    tmp.replace(path)


def list_shaders(data_dir: Path | None = None) -> dict[str, Any]:
    custom = load_custom_shaders(data_dir)
    return {
        "builtin": BUILTIN_SHADERS,
        "custom": custom,
        "shaders": [*BUILTIN_SHADERS, *custom],
    }


def is_valid_shader_id(shader_id: str | None, data_dir: Path | None = None) -> bool:
    sid = (shader_id or "").strip().lower()
    if not sid:
        return False
    if sid in BUILTIN_BY_ID:
        return True
    return any(s["id"] == sid for s in load_custom_shaders(data_dir))


def get_shader(shader_id: str | None, data_dir: Path | None = None) -> dict[str, Any]:
    sid = (shader_id or "standard").strip().lower()
    if sid in BUILTIN_BY_ID:
        return BUILTIN_BY_ID[sid]
    for s in load_custom_shaders(data_dir):
        if s["id"] == sid:
            return s
    return BUILTIN_BY_ID["standard"]


def _free_shader_id(base: str, custom: list[dict[str, Any]], same: Any) -> str:
    """`base`, or base_2, base_3...: the first id no preset has, unless that preset is `same` one. Two names often give
    one slug ("custom_shader" for every name without Latin letters) and must not replace each other."""
    held = {s["id"]: s for s in custom}
    sid, n = base, 1
    while sid in held and not same(held[sid]):
        n += 1
        sid = f"{base[:36]}_{n}"
    return sid


def restore_custom_shader(payload: dict[str, Any], data_dir: Path | None = None) -> dict[str, Any]:
    """Bring in the shader of a .holoburn file. A preset of this name with the same values is reused; a different one
    here is never replaced."""
    label = str(payload.get("label") or payload.get("name") or "").strip()[:64]
    params = clamp_shader_params(payload.get("params"))
    req_id = str(payload.get("id") or "").strip().lower()
    base = re.sub(r"[^a-z0-9_-]+", "_", req_id).strip("_")[:40]
    if not base or base in BUILTIN_BY_ID:
        base = _slugify_shader_id(label)
    custom = load_custom_shaders(data_dir)
    sid = _free_shader_id(base, custom, lambda s: s["label"] == label and s["params"] == params)
    found = next((s for s in custom if s["id"] == sid), None)
    return found or save_custom_shader({**payload, "label": label, "id": sid}, data_dir)


def save_custom_shader(payload: dict[str, Any], data_dir: Path | None = None) -> dict[str, Any]:
    label = str(payload.get("label") or "").strip()[:64]
    if not label:
        raise ValueError("Shader label is required")
    req_id = str(payload.get("id") or "").strip().lower()
    if req_id in BUILTIN_BY_ID:
        raise ValueError("Cannot overwrite a built-in shader; save under a new name")
    custom = load_custom_shaders(data_dir)
    sid = re.sub(r"[^a-z0-9_-]+", "_", req_id).strip("_")[:40]
    if not sid or sid in BUILTIN_BY_ID:
        sid = _free_shader_id(_slugify_shader_id(label), custom, lambda s: s["label"] == label)
    desc = str(payload.get("description") or "").strip()[:180]
    params = clamp_shader_params(payload.get("params"))
    entry = {
        "id": sid,
        "label": label,
        "description": desc,
        "builtin": False,
        "params": params,
    }
    replaced = False
    for idx, cur in enumerate(custom):
        if cur["id"] == sid:
            custom[idx] = entry
            replaced = True
            break
    if not replaced:
        custom.append(entry)
    _write_custom_shaders(custom, data_dir)
    return entry


def delete_custom_shader(shader_id: str, data_dir: Path | None = None) -> bool:
    sid = (shader_id or "").strip().lower()
    if sid in BUILTIN_BY_ID:
        raise ValueError("Cannot delete a built-in shader")
    custom = load_custom_shaders(data_dir)
    next_list = [s for s in custom if s["id"] != sid]
    if len(next_list) == len(custom):
        return False
    _write_custom_shaders(next_list, data_dir)
    return True


def import_custom_shaders(payload: Any, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Import one or more parametric shader presets from a JSON payload."""
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("shaders"), list):
            raw_items = payload["shaders"]
        elif isinstance(payload.get("custom"), list):
            raw_items = payload["custom"]
        else:
            raw_items = [payload]
    else:
        raise ValueError("Invalid shader JSON: expected an object or list of presets")

    if not raw_items:
        raise ValueError("No shader presets found in JSON")
    if len(raw_items) > 50:
        raise ValueError("Too many presets in one import (max 50)")

    param_keys = set(DEFAULT_SHADER_PARAMS.keys())
    custom = load_custom_shaders(data_dir)
    by_id = {s["id"]: idx for idx, s in enumerate(custom)}
    imported: list[dict[str, Any]] = []

    for i, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        raw_params = item.get("params")
        if not isinstance(raw_params, dict):
            # Allow raw parameter dicts (e.g. {"ambient": 0.1, ...}) as a single preset
            if any(k in param_keys for k in item.keys()):
                raw_params = item
            else:
                continue
        if not any(k in param_keys for k in raw_params.keys()):
            continue

        label = str(item.get("label") or item.get("name") or f"Imported Shader {i + 1}").strip()[:64]
        if not label:
            label = f"Imported Shader {i + 1}"
        desc = str(item.get("description") or "").strip()[:180]
        req_id = str(item.get("id") or "").strip().lower()
        sid = re.sub(r"[^a-z0-9_-]+", "_", req_id).strip("_")[:40]
        used = {e["id"] for e in imported}
        if not sid or sid in BUILTIN_BY_ID or sid in used:  # an id of the file's own replaces: the file is meant to
            sid = _free_shader_id(_slugify_shader_id(label), custom, lambda s: s["label"] == label and s["id"] not in used)

        entry = {
            "id": sid,
            "label": label,
            "description": desc,
            "builtin": False,
            "params": clamp_shader_params(raw_params),
        }
        if sid in by_id:
            custom[by_id[sid]] = entry
        else:
            by_id[sid] = len(custom)
            custom.append(entry)
        imported.append(entry)

    if not imported:
        raise ValueError("JSON did not contain any valid HoloBurn shader parameters")

    _write_custom_shaders(custom, data_dir)
    return imported
