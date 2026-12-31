"""Photo-to-Depth AI estimation for HoloBurn.

Supports two engines:
  1. Local CPU ONNX Runtime (`Depth-Anything-V2-Small` quantized ONNX, ~25 MB download on first use)
     with immediate session teardown + release_memory() to stay well under the 1.5 GiB container cap.
  2. HuggingFace Inference API (`depth-anything/Depth-Anything-V2-Small-hf`) using an optional HF token.

Raw depth maps are cached by image SHA-256 so post-processing (contrast, near/far clipping,
Gaussian smoothing, polarity invert) runs instantaneously without re-running inference.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import threading
import time
import urllib.error
import urllib.request
import warnings
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# Pillow refuses a picture with more than twice this many pixels: 100 megapixels, which take 400 MB once decoded.
Image.MAX_IMAGE_PIXELS = 50_000_000
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)  # between once and twice the number

try:
    from mesh_render import release_memory
except ImportError:
    try:
        from app.mesh_render import release_memory
    except ImportError:
        def release_memory(label: str = "") -> None:
            import gc
            gc.collect()



def read_limited(resp: Any, cap: int, seconds: float = 600) -> bytes:
    """The body of an answer from another server, with a size limit and a total time limit."""
    out, end = io.BytesIO(), time.monotonic() + seconds
    while chunk := resp.read1(256 * 1024):
        if out.tell() + len(chunk) > cap:
            raise RuntimeError(f"The answer is over the {cap // 1_000_000} MB limit")
        if time.monotonic() > end:
            raise RuntimeError(f"The answer took longer than {seconds / 60:.0f} minutes")
        out.write(chunk)
    if getattr(resp, "length", None):  # http.client ends a cut-off body like a complete one
        raise RuntimeError("Network error: the connection closed before the whole answer arrived")
    return out.getvalue()


MAX_MODEL_BYTES = 200_000_000  # the models are 25 to 50 MB
LOCAL_MODEL_FILENAME = "depth-anything-v2-small-q8.onnx"
# One fixed commit of the model repository, so a changed or replaced file is never loaded
_MODEL_REPO = "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/4472b7362082ad9968fee890ca0f1e5aca36b93d/onnx"
LOCAL_MODELS = [  # (url, SHA-256), tried in this order
    (f"{_MODEL_REPO}/model_quantized.onnx", "fcf51f1b230362b28690bb9d1809bf0431f29cad20534e3f589bd7285547f20d"),
    (f"{_MODEL_REPO}/model_fp16.onnx", "2df6223f206b5164e21f664ace61dabeb9bb6a49b8b5a3e00510b4807d0f5b04"),
]
HF_API_DEFAULT_MODEL = "depth-anything/Depth-Anything-V2-Small-hf"
HF_API_ENDPOINT_TMPL = "https://router.huggingface.co/hf-inference/models/{model}"

_DOWNLOAD_LOCK = threading.Lock()
_INFER_LOCK = threading.Lock()


def upright(im: Image.Image) -> Image.Image:
    """`im` turned the way its EXIF orientation says. An upright one comes back as it is: a copy of a big picture costs memory."""
    return ImageOps.exif_transpose(im) if im.getexif().get(0x0112, 1) != 1 else im


def to_8bit(im: Image.Image) -> Image.Image:
    """16-bit and float greyscale scaled down to 8 bits. PIL's convert() clips them at 255: a 16-bit PNG turns white."""
    if not (im.mode.startswith("I") or im.mode == "F"):
        return im
    values = np.asarray(im, dtype=np.float64)
    top = float(values.max()) if values.size else 0.0
    if im.mode == "F":
        scale = 255.0 if top <= 1.0 else 255.0 / max(top, 255.0)
    elif im.mode.startswith("I;16") or 255 < top <= 65535:
        scale = 1.0 / 256.0
    else:
        scale = 255.0 / max(top, 255.0)
    return Image.fromarray(np.clip(values * scale, 0, 255).astype(np.uint8))


def _ort_available() -> bool:
    try:
        import onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def models_dir(data_dir: Path) -> Path:
    d = data_dir / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def depth_cache_dir(data_dir: Path) -> Path:
    d = data_dir / "cache" / "depth"
    d.mkdir(parents=True, exist_ok=True)
    return d


def local_model_path(data_dir: Path) -> Path:
    return models_dir(data_dir) / LOCAL_MODEL_FILENAME


def depth_status(data_dir: Path, hf_token: str = "") -> dict[str, Any]:
    mp = local_model_path(data_dir)
    has_ort = _ort_available()
    has_model = mp.is_file() and mp.stat().st_size > 1_000_000
    has_hf = bool((hf_token or os.environ.get("HF_TOKEN") or "").strip())
    return {
        "onnxruntime_installed": has_ort,
        "local_model_cached": has_model,
        "local_model_size_mb": round(mp.stat().st_size / (1024 * 1024), 1) if has_model else 0.0,
        "hf_token_configured": has_hf,
        "recommended_engine": "local" if has_ort else ("hf_api" if has_hf else "local"),
    }


def _ensure_local_model(data_dir: Path) -> Path:
    mp = local_model_path(data_dir)
    if mp.is_file() and mp.stat().st_size > 1_000_000:
        return mp
    with _DOWNLOAD_LOCK:
        if mp.is_file() and mp.stat().st_size > 1_000_000:
            return mp
        tmp = mp.with_suffix(".onnx.tmp")
        last_err: Optional[Exception] = None
        for url, sha256 in LOCAL_MODELS:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "HoloBurn/1.0"})
                with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as out:
                    while chunk := resp.read(256 * 1024):
                        if out.tell() + len(chunk) > MAX_MODEL_BYTES:
                            raise RuntimeError("the file is far bigger than the model")
                        out.write(chunk)
                    if resp.length:  # http.client ends a cut-off body like a complete one
                        raise RuntimeError("the connection closed before the whole file arrived")
                with open(tmp, "rb") as got:
                    if hashlib.file_digest(got, "sha256").hexdigest() != sha256:
                        raise RuntimeError("the downloaded file does not match its checksum")
                tmp.replace(mp)
                return mp
            except Exception as exc:
                last_err = exc
                tmp.unlink(missing_ok=True)
        raise RuntimeError(
            f"Could not download Depth-Anything-V2-Small ONNX model ({last_err}). "
            "Check internet access or configure a HuggingFace API token in Settings."
        )


def _infer_local_onnx(img: Image.Image, data_dir: Path) -> np.ndarray:
    """Run Depth-Anything-V2-Small ONNX on CPU and return float32 [0..1] depth (white = near)."""
    try:
        import onnxruntime as ort
    except ImportError as exc:
        raise RuntimeError(
            "onnxruntime is not installed in this environment. Switch to HuggingFace API or rebuild the container."
        ) from exc

    mp = _ensure_local_model(data_dir)
    orig_w, orig_h = img.size

    # Depth Anything V2 expects 518x518 (patch size 14 * 37) RGB normalized with ImageNet mean/std
    target = 518
    rgb = img.convert("RGB").resize((target, target), Image.Resampling.BICUBIC)
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    arr = (arr - mean) / std
    inp = np.transpose(arr, (2, 0, 1))[None, ...].astype(np.float32)

    with _INFER_LOCK:
        sess = None
        try:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            opts.enable_mem_pattern = False
            opts.enable_cpu_mem_arena = False
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
            try:
                sess = ort.InferenceSession(str(mp), sess_options=opts, providers=["CPUExecutionProvider"])
            except Exception as exc:
                if type(exc).__name__ not in ("InvalidProtobuf", "InvalidGraph"):  # anything else is not the file's fault
                    raise
                mp.unlink(missing_ok=True)
                raise RuntimeError("The depth model file was damaged and has been deleted. "
                                   "Try again to download a new one.") from exc
            input_name = sess.get_inputs()[0].name
            outputs = sess.run(None, {input_name: inp})
            raw = np.squeeze(outputs[0]).astype(np.float32)
        finally:
            del sess
            release_memory("depth_ai.local_onnx")

    lo = float(np.percentile(raw, 0.5))
    hi = float(np.percentile(raw, 99.5))
    if hi - lo < 1e-6:
        norm = np.zeros_like(raw, dtype=np.float32)
    else:
        norm = np.clip((raw - lo) / (hi - lo), 0.0, 1.0)

    # Resize back to original aspect ratio
    depth_u8 = np.round(norm * 255.0).astype(np.uint8)
    depth_im = Image.fromarray(depth_u8, mode="L").resize((orig_w, orig_h), Image.Resampling.BICUBIC)
    return np.asarray(depth_im, dtype=np.float32) / 255.0


def _infer_local(img: Image.Image, data_dir: Path, offload: Optional[Callable[[Image.Image], Optional[np.ndarray]]]) -> np.ndarray:
    """Run the local model on the render worker if `offload` returns a result, else on this server."""
    if offload is not None:
        raw = offload(img)
        if raw is not None:
            return raw
    return _infer_local_onnx(img, data_dir)


def _infer_hf_api(img: Image.Image, hf_token: str, model_id: str = HF_API_DEFAULT_MODEL) -> np.ndarray:
    """Call HuggingFace Inference API for depth estimation."""
    token = (hf_token or os.environ.get("HF_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "HuggingFace API token is not set. Add your token in Settings (or use the Local ONNX engine)."
        )
    orig_w, orig_h = img.size
    # Resize large photos to <= 1024px before upload to keep API fast
    send_im = img.convert("RGB")
    send_im.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    send_im.save(buf, format="JPEG", quality=92)
    payload = buf.getvalue()

    url = HF_API_ENDPOINT_TMPL.format(model=model_id.strip() or HF_API_DEFAULT_MODEL)
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "image/jpeg",
            "Accept": "image/png, application/json",
            "User-Agent": "HoloBurn/1.0",
        },
    )
    req.add_unredirected_header("Authorization", f"Bearer {token}")  # never sent on to where a redirect points
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            body = read_limited(resp, 100_000_000)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read1(2000).decode("utf-8", errors="replace")[:260]
        except Exception:
            pass
        raise RuntimeError(f"HuggingFace API error ({exc.code}): {detail or exc.reason}") from exc
    except Exception as exc:
        raise RuntimeError(f"HuggingFace API request failed: {exc}") from exc

    depth_im: Optional[Image.Image] = None
    if "image/" in ctype:
        depth_im = Image.open(io.BytesIO(body)).convert("L")
    else:
        import json
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception as exc:
            raise RuntimeError("Unexpected response from HuggingFace API.") from exc
        if isinstance(parsed, dict) and parsed.get("error"):
            raise RuntimeError(f"HuggingFace API: {parsed['error']}")
        b64 = None
        if isinstance(parsed, dict):
            b64 = parsed.get("depth") or parsed.get("image") or parsed.get("predicted_depth")
        if isinstance(b64, str):
            raw_bytes = base64.b64decode(b64.split(",")[-1])
            depth_im = Image.open(io.BytesIO(raw_bytes)).convert("L")

    if depth_im is None:
        raise RuntimeError("Could not decode depth image from HuggingFace API response.")

    depth_im = depth_im.resize((orig_w, orig_h), Image.Resampling.BICUBIC)
    arr = np.asarray(depth_im, dtype=np.float32) / 255.0
    lo, hi = float(arr.min()), float(arr.max())
    if hi - lo > 1e-6:
        arr = (arr - lo) / (hi - lo)
    return arr


def postprocess_depth(
    raw_norm: np.ndarray,
    *,
    contrast: float = 1.0,
    near_clip: float = 0.0,
    far_clip: float = 1.0,
    smooth: float = 1.0,
    invert: bool = False,
) -> Image.Image:
    """Apply contrast, near/far clipping, smoothing, and optional invert to [0..1] depth."""
    arr = np.clip(raw_norm.astype(np.float32), 0.0, 1.0)
    if invert:
        arr = 1.0 - arr

    lo = max(0.0, min(0.9, float(near_clip)))
    hi = max(lo + 0.05, min(1.0, float(far_clip)))
    arr = np.clip((arr - lo) / (hi - lo), 0.0, 1.0)

    c = max(0.25, min(3.0, float(contrast)))
    if abs(c - 1.0) > 1e-3:
        # Centered S-curve / gamma blend for crisp hologram relief
        arr = np.clip(np.power(arr, 1.0 / c), 0.0, 1.0)

    im = Image.fromarray(np.round(arr * 255.0).astype(np.uint8), mode="L")
    sm = max(0.0, min(12.0, float(smooth)))
    if sm >= 0.25:
        im = im.filter(ImageFilter.GaussianBlur(radius=sm))
    return im


def estimate_depth_map(
    image_bytes: bytes,
    data_dir: Path,
    *,
    engine: str = "auto",
    hf_token: str = "",
    contrast: float = 1.0,
    near_clip: float = 0.0,
    far_clip: float = 1.0,
    smooth: float = 1.0,
    invert: bool = False,
    library_item_dir: Optional[Path] = None,
    offload: Optional[Callable[[Image.Image], Optional[np.ndarray]]] = None,
) -> tuple[bytes, str, bool]:
    """Estimate (or reuse cached) depth map and return (png_bytes, used_engine, from_cache)."""
    img_hash = hashlib.sha256(image_bytes).hexdigest()[:24]
    # Cached per engine: asking for the other one runs it instead of returning this one's result.
    used_engine = (engine or "auto").strip().lower()
    if used_engine not in ("local", "hf_api"):  # auto: prefer local ONNX if installed, else HF API
        used_engine = "local" if _ort_available() else "hf_api"
    cache_p = depth_cache_dir(data_dir) / f"{img_hash}-{used_engine}.png"
    lib_raw_p = (library_item_dir / f"depth_raw-{used_engine}.png") if library_item_dir else None

    raw_norm: Optional[np.ndarray] = None
    from_cache = False

    for cand in (lib_raw_p, cache_p):
        if cand and cand.is_file():
            try:
                with Image.open(cand) as cached_im:
                    raw_norm = np.asarray(cached_im.convert("L"), dtype=np.float32) / 255.0
                from_cache = True
                break
            except Exception:
                pass

    if raw_norm is None:
        with Image.open(io.BytesIO(image_bytes)) as src_im:
            src_im = to_8bit(upright(src_im)).convert("RGB")
            # Keep inference size reasonable for hologram depth (<= 1400px longest side)
            if max(src_im.size) > 1400:
                src_im.thumbnail((1400, 1400), Image.Resampling.LANCZOS)

            if used_engine == "hf_api":
                raw_norm = _infer_hf_api(src_im, hf_token)
            else:
                raw_norm = _infer_local(src_im, data_dir, offload)

        raw_u8 = np.round(np.clip(raw_norm, 0.0, 1.0) * 255.0).astype(np.uint8)
        raw_im = Image.fromarray(raw_u8, mode="L")
        raw_im.save(cache_p, "PNG", optimize=True)
        if lib_raw_p:
            try:
                raw_im.save(lib_raw_p, "PNG", optimize=True)
            except Exception:
                pass

    out_im = postprocess_depth(
        raw_norm,
        contrast=contrast,
        near_clip=near_clip,
        far_clip=far_clip,
        smooth=smooth,
        invert=invert,
    )
    if library_item_dir:
        try:
            out_im.save(library_item_dir / "depth_map.png", "PNG", optimize=True)
        except Exception:
            pass

    out_buf = io.BytesIO()
    out_im.save(out_buf, "PNG", optimize=True)
    return out_buf.getvalue(), used_engine, from_cache
