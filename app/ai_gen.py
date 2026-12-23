"""Optional BYOK Generative AI 3D & Holo Art Assistant (M3.3) for HoloBurn.

Strictly opt-in (disabled by default in /data/settings.json). Uses only the
Python standard library + Pillow so no heavy client SDKs are required.

Supported workflows:
  1. Prompt -> High-Contrast Holo Art PNG (+ optional auto Depth Anything V2 map)
     Providers: OpenAI Images, Google Gemini / Imagen, Replicate, Custom (OpenAI-compatible / A1111 / ComfyUI bridge)
  2. Prompt / Reference Image -> 3D GLB Mesh
     Providers: Meshy (Text/Image-to-3D), Replicate (TripoSR / TRELLIS / etc.), Custom (local TripoSR / ComfyUI / REST)
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import logging
import os
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from PIL import Image

try:
    from depth_ai import read_limited
except ImportError:
    from app.depth_ai import read_limited

MAX_ANSWER_BYTES = 128_000_000  # a JSON answer is held in memory several times over
MAX_RESULT_BYTES = 250_000_000

IMAGE_PROVIDERS = ("openai", "gemini", "replicate", "custom")
MESH_PROVIDERS = ("meshy", "replicate", "custom")

DEFAULT_IMAGE_MODELS: dict[str, str] = {
    "openai": "gpt-image-2.5-flare",
    "gemini": "gemini-nano-banana-3",
    "replicate": "black-forest-labs/flux-schnell",
    "custom": "",
}

DEFAULT_MESH_MODELS: dict[str, str] = {
    "meshy": "latest",  # Meshy retires its numbered models
    "replicate": "tencent/hunyuan-3d-3.6",  # an official model: needs no version, takes a prompt or a picture
    "custom": "",
}

MESH_WAIT_S = 30 * 60  # a provider's queue or cold start can be long, and the result is paid for


def _mock_mode() -> bool:
    return os.environ.get("HOLOBURN_MOCK", "") == "1"


def _mock_ai_stub() -> bool:
    """Mock mode with HOLOBURN_MOCK_AI=stub: AI calls answer with a fixed local placeholder."""
    return _mock_mode() and os.environ.get("HOLOBURN_MOCK_AI", "") == "stub"


def _refuse_paid_call(url: str) -> None:
    if _mock_mode():
        raise RuntimeError(f"[mock] refused: no outside AI calls in mock mode ({_url_host(url)})")


def _request(url: str, data: Optional[bytes], headers: Optional[dict[str, str]], method: str = "GET") -> urllib.request.Request:
    """A request to a web address only (urllib also opens file: ones). The key is not sent on to where a redirect points."""
    if not url.lower().startswith(("http://", "https://")):
        raise RuntimeError("Refused an AI address that is not an http(s) one.")
    headers = dict(headers or {})
    key = headers.pop("Authorization", None)
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "HoloBurn/1.0", **headers}, method=method)
    if key:
        req.add_unredirected_header("Authorization", key)
    return req


def _stub_png() -> bytes:
    """A fixed placeholder image: a bright ring on black, like a holo art subject."""
    img = Image.new("RGB", (1024, 1024), (0, 0, 0))
    px = img.load()
    for y in range(1024):
        for x in range(1024):
            d = ((x - 512) ** 2 + (y - 512) ** 2) ** 0.5
            if 200 < d < 360:
                v = int(255 - abs(d - 280) * 3)
                px[x, y] = (v, v // 2 + 60, 255 - v // 2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _stub_glb() -> bytes:
    """A fixed placeholder model: one triangle as a valid binary GLB."""
    positions = struct.pack("<9f", -0.5, -0.5, 0.0, 0.5, -0.5, 0.0, 0.0, 0.5, 0.0)
    doc = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3", "min": [-0.5, -0.5, 0.0], "max": [0.5, 0.5, 0.0]}
        ],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(positions)}],
        "buffers": [{"byteLength": len(positions)}],
    }
    js = json.dumps(doc, separators=(",", ":")).encode("ascii")
    js += b" " * (-len(js) % 4)
    total = 12 + 8 + len(js) + 8 + len(positions)
    return (
        struct.pack("<4sII", b"glTF", 2, total)
        + struct.pack("<I4s", len(js), b"JSON")
        + js
        + struct.pack("<I4s", len(positions), b"BIN\0")
        + positions
    )


HOLO_ART_STYLE_SUFFIX = (
    ", centered single sculpted subject floating on a pure solid pitch-black #000000 background, "
    "dramatic high-contrast studio rim lighting, clean crisp silhouette, rich 3D depth relief, "
    "no frame, no text, no watermark, no background clutter"
)


def _url_host(url: str) -> str:
    """The host of an address, for messages: the rest of it (login, query) can hold a token."""
    try:
        return urllib.parse.urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    timeout: int = 120,
) -> tuple[int, Any, bytes, str]:
    """Perform an HTTP request returning (status, parsed_json_or_none, raw_bytes, content_type)."""
    _refuse_paid_call(url)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", **(headers or {})}
    req = _request(url, data, headers, method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = read_limited(resp, MAX_ANSWER_BYTES)
            ctype = resp.headers.get("Content-Type", "")
            parsed = None
            if "json" in ctype.lower() or (raw[:1] in (b"{", b"[")):
                try:
                    parsed = json.loads(raw.decode("utf-8", errors="replace"))
                except Exception:
                    parsed = None
            return int(resp.status), parsed, raw, ctype
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read1(2000).decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code} from {_url_host(url)}: {err_body or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error contacting {_url_host(url)}: {exc.reason}") from exc


def _keep(log_cb: Optional[Callable[[str], None]], msg: str) -> None:
    """A task id or result link of paid work: the job log is lost with a restart, so the server log gets it too."""
    logging.getLogger("holoburn").warning("%s", msg)
    if log_cb:
        log_cb(msg)


def _passing_error(exc: Exception) -> bool:
    """A failure a second try can get past: the network, a time-out, a busy or broken server."""
    code = exc.code if isinstance(exc, urllib.error.HTTPError) else None
    if isinstance(exc, RuntimeError):  # what _http_json raises
        found = re.match(r"HTTP (\d+) ", str(exc))
        if not found:
            return str(exc).startswith("Network error")
        code = int(found.group(1))
    if code is not None:
        return code in (408, 429) or code >= 500
    return isinstance(exc, (OSError, http.client.HTTPException))


def _patiently(call: Callable[[], Any], deadline: float, log_cb: Optional[Callable[[str], None]] = None) -> Any:
    """A GET for work the provider already charges for: try again until the deadline."""
    while True:
        try:
            return call()
        except Exception as exc:
            if not _passing_error(exc) or time.time() + 3.0 > deadline:
                raise
            if log_cb:
                log_cb(f"[ai] {exc}. Trying again...")
            time.sleep(3.0)


def _download_bytes(url: str, headers: Optional[dict[str, str]] = None, timeout: int = 180) -> bytes:
    _refuse_paid_call(url)
    req = _request(url, None, headers)

    def get() -> bytes:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return read_limited(resp, MAX_RESULT_BYTES)

    return _patiently(get, time.time() + timeout)


def ai_status_summary(settings: dict[str, Any]) -> dict[str, Any]:
    if _mock_mode():  # keys in the settings are ignored in mock mode
        settings = {**settings, "ai_enabled": _mock_ai_stub(), "ai_image_api_key": "stub", "ai_3d_api_key": "stub"}
    enabled = bool(settings.get("ai_enabled", False))
    img_p = str(settings.get("ai_image_provider") or "openai").strip().lower()
    if img_p not in IMAGE_PROVIDERS:
        img_p = "openai"
    m3d_p = str(settings.get("ai_3d_provider") or "meshy").strip().lower()
    if m3d_p not in MESH_PROVIDERS:
        m3d_p = "meshy"

    img_key = bool(str(settings.get("ai_image_api_key") or "").strip())
    img_ep = bool(str(settings.get("ai_image_endpoint") or "").strip())
    m3d_key = bool(str(settings.get("ai_3d_api_key") or "").strip())
    m3d_ep = bool(str(settings.get("ai_3d_endpoint") or "").strip())

    img_ready = enabled and (img_ep if img_p == "custom" else img_key)
    m3d_ready = enabled and (m3d_ep if m3d_p == "custom" else m3d_key)

    return {
        "enabled": enabled,
        "image_provider": img_p,
        "image_model": str(settings.get("ai_image_model") or DEFAULT_IMAGE_MODELS.get(img_p, "")).strip(),
        "image_configured": img_ready,
        "mesh_provider": m3d_p,
        "mesh_model": str(settings.get("ai_3d_model") or DEFAULT_MESH_MODELS.get(m3d_p, "")).strip(),
        "mesh_configured": m3d_ready,
    }


def build_holo_art_prompt(user_prompt: str, optimize_for_holo: bool = True) -> str:
    clean = (user_prompt or "").strip()
    if not clean:
        raise ValueError("Prompt cannot be empty")
    if not optimize_for_holo:
        return clean
    return f"{clean}{HOLO_ART_STYLE_SUFFIX}"


def _normalize_png_bytes(raw: bytes, max_side: int = 1024) -> bytes:
    im = Image.open(io.BytesIO(raw))
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGB")
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def generate_holo_art_image(
    prompt: str,
    settings: dict[str, Any],
    *,
    optimize_for_holo: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Generate a high-contrast hologram artwork PNG using the user's configured BYOK provider."""
    if _mock_mode():
        if not _mock_ai_stub():
            raise RuntimeError("[mock] AI is off in mock mode. Set HOLOBURN_MOCK_AI=stub for a placeholder.")
        return _stub_png(), {"provider": "stub", "model": "mock", "prompt": build_holo_art_prompt(prompt, optimize_for_holo=optimize_for_holo)}
    if not settings.get("ai_enabled"):
        raise RuntimeError("BYOK Generative AI is disabled. Enable it in Settings → AI Providers (BYOK).")

    provider = str(settings.get("ai_image_provider") or "openai").strip().lower()
    api_key = str(settings.get("ai_image_api_key") or "").strip()
    model = str(settings.get("ai_image_model") or DEFAULT_IMAGE_MODELS.get(provider, "")).strip()
    endpoint = str(settings.get("ai_image_endpoint") or "").strip()
    final_prompt = build_holo_art_prompt(prompt, optimize_for_holo=optimize_for_holo)

    if provider == "openai":
        if not api_key:
            raise RuntimeError("OpenAI API key is not configured in Settings.")
        mdl = model or DEFAULT_IMAGE_MODELS[provider]
        body: dict[str, Any] = {"model": mdl, "prompt": final_prompt, "n": 1, "size": "1024x1024"}
        if mdl.startswith("dall-e"):
            body["response_format"] = "b64_json"
        _, data, _, _ = _http_json(
            "https://api.openai.com/v1/images/generations",
            method="POST",
            payload=body,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=150,
        )
        items = (data or {}).get("data") or []
        if not items:
            raise RuntimeError("OpenAI returned no image data.")
        first = items[0]
        if first.get("b64_json"):
            raw = base64.b64decode(first["b64_json"])
        elif first.get("url"):
            raw = _download_bytes(first["url"])
        else:
            raise RuntimeError("Unexpected OpenAI image response format.")
        return _normalize_png_bytes(raw), {"provider": "openai", "model": mdl, "prompt": final_prompt}

    if provider == "gemini":
        if not api_key:
            raise RuntimeError("Google Gemini API key is not configured in Settings.")
        mdl = model or DEFAULT_IMAGE_MODELS[provider]
        if "imagen" in mdl.lower():
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(mdl)}:predict?key={urllib.parse.quote(api_key)}"
            _, data, _, _ = _http_json(
                url,
                method="POST",
                payload={
                    "instances": [{"prompt": final_prompt}],
                    "parameters": {"sampleCount": 1, "aspectRatio": "1:1"},
                },
                timeout=150,
            )
            preds = (data or {}).get("predictions") or []
            b64 = preds[0].get("bytesBase64Encoded") if preds and isinstance(preds[0], dict) else None
            if not b64:
                raise RuntimeError("Google Imagen returned no image bytes.")
            raw = base64.b64decode(b64)
        else:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(mdl)}:generateContent?key={urllib.parse.quote(api_key)}"
            _, data, _, _ = _http_json(
                url,
                method="POST",
                payload={
                    "contents": [{"parts": [{"text": final_prompt}]}],
                    "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
                },
                timeout=150,
            )
            raw = b""
            for cand in (data or {}).get("candidates") or []:
                for part in (cand.get("content") or {}).get("parts") or []:
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        raw = base64.b64decode(inline["data"])
                        break
                if raw:
                    break
            if not raw:
                raise RuntimeError(f"Gemini model '{mdl}' returned no inline image data.")
        return _normalize_png_bytes(raw), {"provider": "gemini", "model": mdl, "prompt": final_prompt}

    if provider == "replicate":
        if not api_key:
            raise RuntimeError("Replicate API token is not configured in Settings.")
        mdl = model or "black-forest-labs/flux-schnell"
        headers = {"Authorization": f"Bearer {api_key}", "Prefer": "wait=60"}
        if ":" in mdl:
            _, version = mdl.split(":", 1)
            url = "https://api.replicate.com/v1/predictions"
            payload = {"version": version, "input": {"prompt": final_prompt, "aspect_ratio": "1:1"}}
        else:
            url = f"https://api.replicate.com/v1/models/{mdl}/predictions"
            payload = {"input": {"prompt": final_prompt, "aspect_ratio": "1:1"}}
        _, pred, _, _ = _http_json(url, method="POST", payload=payload, headers=headers, timeout=90)
        pred = _poll_replicate_prediction(pred, api_key, timeout_s=180)
        out_url = _extract_first_url(pred.get("output"))
        if not out_url:
            raise RuntimeError("Replicate prediction succeeded but returned no image URL.")
        raw = _download_bytes(out_url)
        return _normalize_png_bytes(raw), {"provider": "replicate", "model": mdl, "prompt": final_prompt}

    if provider == "custom":
        if not endpoint:
            raise RuntimeError("Custom Image Endpoint URL is not configured in Settings.")
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        ep_l = endpoint.lower()
        if "/sdapi/v1/txt2img" in ep_l:
            payload = {"prompt": final_prompt, "width": 768, "height": 768, "steps": 24}
        else:
            payload = {"prompt": final_prompt, "n": 1, "size": "1024x1024", "response_format": "b64_json"}
            if model:
                payload["model"] = model
        _, data, raw, ctype = _http_json(endpoint, method="POST", payload=payload, headers=headers, timeout=180)
        if ctype.lower().startswith("image/"):
            return _normalize_png_bytes(raw), {"provider": "custom", "model": model or "custom", "prompt": final_prompt}
        img_bytes = _extract_image_from_json(data)
        if not img_bytes:
            raise RuntimeError("Custom endpoint did not return a recognized image response (b64_json, images[], or url).")
        return _normalize_png_bytes(img_bytes), {"provider": "custom", "model": model or "custom", "prompt": final_prompt}

    raise RuntimeError(f"Unsupported AI image provider '{provider}'.")


def _extract_image_from_json(data: Any) -> Optional[bytes]:
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("data"), list) and data["data"]:
        first = data["data"][0]
        if isinstance(first, dict):
            if first.get("b64_json"):
                return base64.b64decode(first["b64_json"])
            if first.get("url"):
                return _download_bytes(first["url"])
    if isinstance(data.get("images"), list) and data["images"]:
        first = data["images"][0]
        if isinstance(first, str):
            b64 = first.split(",", 1)[-1]
            return base64.b64decode(b64)
    if isinstance(data.get("image_base64"), str):
        return base64.b64decode(data["image_base64"].split(",", 1)[-1])
    if isinstance(data.get("image_url"), str):
        return _download_bytes(data["image_url"])
    return None


def _extract_first_url(output: Any, preferred_ext: str = "") -> Optional[str]:
    urls: list[str] = []

    def _walk(obj: Any) -> None:
        if isinstance(obj, str) and (obj.startswith("http://") or obj.startswith("https://")):
            urls.append(obj)
        elif isinstance(obj, list):
            for x in obj:
                _walk(x)
        elif isinstance(obj, dict):
            for v in obj.values():
                _walk(v)

    _walk(output)
    if not urls:
        return None
    if preferred_ext:
        for u in urls:
            if preferred_ext.lower() in urllib.parse.urlparse(u).path.lower():
                return u
    return urls[0]


def _poll_replicate_prediction(
    pred: dict[str, Any],
    api_key: str,
    *,
    timeout_s: int = 300,
    late_note: str = "",
    log_cb: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    if not isinstance(pred, dict):
        raise RuntimeError("Invalid Replicate prediction payload.")
    get_url = (pred.get("urls") or {}).get("get")
    deadline = time.time() + timeout_s
    headers = {"Authorization": f"Bearer {api_key}"}
    what = f"prediction {pred.get('id') or '?'}"
    _keep(log_cb, f"[ai] Replicate {what} submitted: {get_url}")
    while True:
        status = str(pred.get("status") or "").lower()
        if status == "succeeded":
            return pred
        if status in ("failed", "canceled"):
            raise RuntimeError(f"Replicate {what} {status}: {pred.get('error') or 'unknown error'}")
        if not get_url:
            raise RuntimeError("Replicate response missing polling URL.")
        if not str(get_url).startswith("https://api.replicate.com/"):  # the token goes with every poll
            raise RuntimeError("Replicate gave a polling URL on another server.")
        if time.time() > deadline:
            raise RuntimeError(f"Timed out after {timeout_s // 60} minutes waiting for Replicate {what}.{late_note}")
        if log_cb:
            log_cb(f"[ai3d] Replicate status: {status or 'running'}...")
        time.sleep(3.0)
        _, pred, _, _ = _patiently(lambda: _http_json(get_url, headers=headers, timeout=45), deadline, log_cb)


def _replicate_mesh_input(mdl: str, prompt: str, data_uri: str, log_cb: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    """The inputs for a Replicate 3D model: the families known here differ. Refuses before anything is paid for."""
    name = mdl.split(":", 1)[0].lower()
    if name.startswith("tencent/hunyuan"):  # a picture or a prompt, not both
        if data_uri and prompt and log_cb:
            log_cb("[ai3d] This model takes a picture or a prompt: the picture is used.")
        return {"image": data_uri} if data_uri else {"prompt": prompt}
    if name.startswith("firtoz/trellis"):
        if not data_uri:
            raise RuntimeError(f"{name} makes a model from a picture only. Add a reference picture, or use another model.")
        if ":" not in mdl:
            raise RuntimeError(f"{name} needs a version: enter {name}:<version id> from its page on Replicate, or clear the model field.")
        return {"images": [data_uri], "generate_model": True}  # without this it answers with videos only
    inp: dict[str, Any] = {}
    if data_uri:
        inp["images"] = [data_uri]
        inp["image"] = data_uri
    if prompt:
        inp["prompt"] = prompt
    return inp


def generate_3d_mesh_glb(
    prompt: str,
    settings: dict[str, Any],
    *,
    ref_image_bytes: Optional[bytes] = None,
    ref_image_mime: str = "image/png",
    log_cb: Optional[Callable[[str], None]] = None,
) -> tuple[bytes, dict[str, Any]]:
    """Generate a 3D GLB mesh from a text prompt and/or reference image using the user's BYOK 3D provider."""
    if _mock_mode():
        if not _mock_ai_stub():
            raise RuntimeError("[mock] AI is off in mock mode. Set HOLOBURN_MOCK_AI=stub for a placeholder.")
        return _stub_glb(), {"provider": "stub", "model": "mock", "prompt": (prompt or "").strip()}
    if not settings.get("ai_enabled"):
        raise RuntimeError("BYOK Generative AI is disabled. Enable it in Settings → AI Providers (BYOK).")

    provider = str(settings.get("ai_3d_provider") or "meshy").strip().lower()
    api_key = str(settings.get("ai_3d_api_key") or "").strip()
    model = str(settings.get("ai_3d_model") or DEFAULT_MESH_MODELS.get(provider, "")).strip()
    endpoint = str(settings.get("ai_3d_endpoint") or "").strip()
    clean_prompt = (prompt or "").strip()

    if not clean_prompt and not ref_image_bytes:
        raise ValueError("Provide a text prompt or a reference image for 3D generation.")

    data_uri = ""
    if ref_image_bytes:
        data_uri = f"data:{ref_image_mime};base64,{base64.b64encode(ref_image_bytes).decode('ascii')}"

    if provider == "meshy":
        if not api_key:
            raise RuntimeError("Meshy API key is not configured in Settings.")
        headers = {"Authorization": f"Bearer {api_key}"}
        if data_uri:
            if log_cb:
                log_cb("[ai3d] Submitting Image-to-3D task to Meshy...")
            _, resp, _, _ = _http_json(
                "https://api.meshy.ai/openapi/v1/image-to-3d",
                method="POST",
                payload={"image_url": data_uri, "enable_pbr": True, "should_remesh": True, **({"ai_model": model} if model else {})},
                headers=headers,
                timeout=60,
            )
            task_id = (resp or {}).get("result")
            poll_url = f"https://api.meshy.ai/openapi/v1/image-to-3d/{task_id}"
        else:
            if log_cb:
                log_cb("[ai3d] Submitting Text-to-3D task to Meshy...")
            _, resp, _, _ = _http_json(
                "https://api.meshy.ai/openapi/v2/text-to-3d",
                method="POST",
                payload={
                    "mode": "preview",
                    "prompt": clean_prompt,
                    "ai_model": model or DEFAULT_MESH_MODELS["meshy"],
                },
                headers=headers,
                timeout=60,
            )
            task_id = (resp or {}).get("result")
            poll_url = f"https://api.meshy.ai/openapi/v2/text-to-3d/{task_id}"
        if not task_id:
            raise RuntimeError(f"Meshy did not return a task ID: {resp}")
        _keep(log_cb, f"[ai3d] Meshy task {task_id} submitted: {poll_url}")

        deadline = time.time() + MESH_WAIT_S
        glb_url = ""
        while True:
            _, st, _, _ = _patiently(lambda: _http_json(poll_url, headers=headers, timeout=45), deadline, log_cb)
            status = str((st or {}).get("status") or "").upper()
            prog = (st or {}).get("progress")
            if log_cb:
                log_cb(f"[ai3d] Meshy task {task_id}: {status} ({prog if prog is not None else '?'}%)")
            if status == "SUCCEEDED":
                glb_url = ((st or {}).get("model_urls") or {}).get("glb") or ""
                break
            if status in ("FAILED", "EXPIRED", "CANCELED"):
                err = ((st or {}).get("task_error") or {}).get("message") or status
                raise RuntimeError(f"Meshy task {task_id} failed: {err}")
            if time.time() > deadline:
                raise RuntimeError(
                    f"Timed out after {MESH_WAIT_S // 60} minutes waiting for Meshy task {task_id}. Meshy still has the task and may "
                    "charge for it: look for the model in your Meshy account before you generate again.")
            time.sleep(3.5)

        if not glb_url:
            raise RuntimeError("Meshy succeeded but no GLB download URL was returned.")
        _keep(log_cb, f"[ai3d] Meshy task {task_id}: downloading {glb_url}")
        glb_bytes = _download_bytes(glb_url, timeout=180)
        _validate_glb(glb_bytes)
        return glb_bytes, {"provider": "meshy", "model": model or DEFAULT_MESH_MODELS["meshy"], "task_id": task_id}

    if provider == "replicate":
        if not api_key:
            raise RuntimeError("Replicate API token is not configured in Settings.")
        mdl = model or DEFAULT_MESH_MODELS[provider]
        headers = {"Authorization": f"Bearer {api_key}"}
        inp = _replicate_mesh_input(mdl, clean_prompt, data_uri, log_cb)
        if ":" in mdl:
            _, version = mdl.split(":", 1)
            url = "https://api.replicate.com/v1/predictions"
            payload = {"version": version, "input": inp}
        else:
            url = f"https://api.replicate.com/v1/models/{mdl}/predictions"
            payload = {"input": inp}
        if log_cb:
            log_cb(f"[ai3d] Starting Replicate 3D prediction ({mdl})...")
        _, pred, _, _ = _http_json(url, method="POST", payload=payload, headers=headers, timeout=60)
        pred = _poll_replicate_prediction(
            pred, api_key, timeout_s=MESH_WAIT_S, log_cb=log_cb,
            late_note=" It may still finish there and be charged: look for it in your Replicate account (files are kept for about "
                      "an hour) before you generate again.")
        glb_url = _extract_first_url(pred.get("output"), preferred_ext=".glb")
        if not glb_url:
            raise RuntimeError("Replicate 3D prediction succeeded but returned no .glb URL.")
        _keep(log_cb, f"[ai3d] Replicate prediction {pred.get('id') or '?'}: downloading {glb_url}")
        glb_bytes = _download_bytes(glb_url, timeout=180)
        _validate_glb(glb_bytes)
        return glb_bytes, {"provider": "replicate", "model": mdl}

    if provider == "custom":
        if not endpoint:
            raise RuntimeError("Custom 3D Endpoint URL is not configured in Settings.")
        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {"prompt": clean_prompt}
        if model:
            payload["model"] = model
        if ref_image_bytes:
            payload["image_base64"] = base64.b64encode(ref_image_bytes).decode("ascii")
            payload["image_data_uri"] = data_uri
        if log_cb:
            log_cb(f"[ai3d] Calling custom 3D endpoint {_url_host(endpoint)}...")
        try:
            _, data, raw, _ = _http_json(endpoint, method="POST", payload=payload, headers=headers, timeout=MESH_WAIT_S)
        except Exception as exc:
            if "timed out" not in str(exc).lower():
                raise
            raise RuntimeError(f"{exc}. The 3D endpoint may still be working on it: check there before you generate again.") from exc
        if raw[:4] == b"glTF":
            return raw, {"provider": "custom", "model": model or "custom"}
        if isinstance(data, dict):
            if data.get("glb_base64"):
                glb_bytes = base64.b64decode(str(data["glb_base64"]).split(",", 1)[-1])
                _validate_glb(glb_bytes)
                return glb_bytes, {"provider": "custom", "model": model or "custom"}
            glb_url = data.get("glb_url") or data.get("model_url") or _extract_first_url(data, preferred_ext=".glb")
            if glb_url:
                _keep(log_cb, f"[ai3d] Custom endpoint: downloading {glb_url}")
                glb_bytes = _download_bytes(str(glb_url), timeout=180)
                _validate_glb(glb_bytes)
                return glb_bytes, {"provider": "custom", "model": model or "custom"}
        raise RuntimeError("Custom 3D endpoint did not return a GLB binary, glb_base64, or glb_url.")

    raise RuntimeError(f"Unsupported AI 3D provider '{provider}'.")


def _validate_glb(raw: bytes) -> None:
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise RuntimeError("Downloaded 3D asset is not a valid binary GLB file (missing 'glTF' header).")


def test_ai_configuration(settings: dict[str, Any]) -> dict[str, Any]:
    """Validate BYOK AI provider settings (lightweight reachability check without generating assets)."""
    if _mock_mode():
        return {"ok": True, "enabled": _mock_ai_stub(), "message": "Mock mode: AI answers with placeholders, never a paid call.", "checks": {}}
    summary = ai_status_summary(settings)
    if not summary["enabled"]:
        return {"ok": True, "enabled": False, "message": "BYOK Generative AI is currently disabled.", "checks": {}}

    checks: dict[str, dict[str, Any]] = {}

    # Check Image Provider
    img_p = summary["image_provider"]
    img_key = str(settings.get("ai_image_api_key") or "").strip()
    img_ep = str(settings.get("ai_image_endpoint") or "").strip()
    if img_p == "custom":
        checks["image"] = {
            "provider": img_p,
            "ok": bool(img_ep.startswith(("http://", "https://"))),
            "detail": f"Endpoint configured ({img_ep})" if img_ep else "Set Custom Image Endpoint URL",
        }
    elif not img_key:
        checks["image"] = {"provider": img_p, "ok": False, "detail": "API key not set"}
    else:
        try:
            if img_p == "openai":
                _http_json("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {img_key}"}, timeout=15)
            elif img_p == "gemini":
                _http_json(f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(img_key)}", timeout=15)
            elif img_p == "replicate":
                _http_json("https://api.replicate.com/v1/account", headers={"Authorization": f"Bearer {img_key}"}, timeout=15)
            checks["image"] = {"provider": img_p, "ok": True, "detail": f"{img_p} credentials verified"}
        except Exception as exc:
            checks["image"] = {"provider": img_p, "ok": False, "detail": str(exc)}

    # Check 3D Provider
    m3d_p = summary["mesh_provider"]
    m3d_key = str(settings.get("ai_3d_api_key") or "").strip()
    m3d_ep = str(settings.get("ai_3d_endpoint") or "").strip()
    if m3d_p == "custom":
        checks["mesh"] = {
            "provider": m3d_p,
            "ok": bool(m3d_ep.startswith(("http://", "https://"))),
            "detail": f"Endpoint configured ({m3d_ep})" if m3d_ep else "Set Custom 3D Endpoint URL",
        }
    elif not m3d_key:
        checks["mesh"] = {"provider": m3d_p, "ok": False, "detail": "API key not set"}
    else:
        try:
            if m3d_p == "replicate":
                _http_json("https://api.replicate.com/v1/account", headers={"Authorization": f"Bearer {m3d_key}"}, timeout=15)
                checks["mesh"] = {"provider": m3d_p, "ok": True, "detail": "Replicate token verified"}
            elif m3d_p == "meshy":
                _http_json("https://api.meshy.ai/openapi/v2/text-to-3d?page_size=1", headers={"Authorization": f"Bearer {m3d_key}"}, timeout=15)
                checks["mesh"] = {"provider": m3d_p, "ok": True, "detail": "Meshy API key verified"}
        except Exception as exc:
            checks["mesh"] = {"provider": m3d_p, "ok": False, "detail": str(exc)}

    any_ok = any(c.get("ok") for c in checks.values())
    return {"ok": any_ok, "enabled": True, "summary": summary, "checks": checks}
