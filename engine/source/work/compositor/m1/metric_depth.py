"""Local metric-depth estimates and explicit one-point scale calibration.

Metres remain metres in the interchange format; display inverse depth is a
separate, normalized compatibility map. No model downloads or API calls occur.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import time
import numpy as np

from .core import file_sha256

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEPTHPRO_PATH = ROOT.parent.parent / "work" / "depth-pro-hf"
MAX_META_BYTES = 16384


def depth_pro_available(model_path: Path | str = DEFAULT_DEPTHPRO_PATH) -> bool:
    folder = Path(model_path)
    return all((folder / name).is_file() for name in ("config.json", "preprocessor_config.json", "model.safetensors"))


def validate_metric_depth(depth, expected_hw=None):
    value = np.asarray(depth)
    if value.dtype != np.float32 or value.ndim != 3 or value.shape[2] != 1:
        raise ValueError("Metric depth must be float32 H x W x 1 metres")
    if min(value.shape[:2]) < 1 or (expected_hw is not None and tuple(value.shape[:2]) != tuple(expected_hw)):
        raise ValueError("Metric depth dimensions do not match the image")
    if not np.isfinite(value).all() or np.any(value <= 0):
        raise ValueError("Metric depth must be finite and strictly positive; no silent clipping")
    return value


def _number(value, name, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(f"{name} outside [{lo},{hi}]")
    return float(value)


def calibrate_metric_depth(depth, *, anchor_distance_m=None, point_xy=(.5, .5), roi_radius=.015):
    """Align a small ROI median with a user-supplied distance by scale only.

    This does not correct local shape, focal-length errors, or certify a user's
    distance as a measurement. It never modifies the original input array.
    """
    value = validate_metric_depth(depth)
    if anchor_distance_m is None:
        return value.copy(), {"enabled": False, "scale": 1., "point_xy_normalized": None,
                              "anchor_distance_m": None, "predicted_roi_median_m": None}
    anchor = _number(anchor_distance_m, "anchor distance metres", .05, 1000.)
    if not isinstance(point_xy, (tuple, list)) or len(point_xy) != 2:
        raise ValueError("Calibration point must contain normalized x,y")
    x, y = [_number(v, "calibration coordinate", 0., 1.) for v in point_xy]
    radius = _number(roi_radius, "calibration ROI radius", .001, .1)
    h, w = value.shape[:2]
    x0, x1 = max(0, int((x-radius)*w)), min(w, max(1, math.ceil((x+radius)*w)))
    y0, y1 = max(0, int((y-radius)*h)), min(h, max(1, math.ceil((y+radius)*h)))
    median = float(np.median(value[y0:y1, x0:x1, 0]))
    factor = anchor / median
    if not math.isfinite(factor) or not 1e-4 <= factor <= 1e4:
        raise ValueError("Calibration scale is implausible; verify distance and point")
    calibrated = (value * np.float32(factor)).astype(np.float32)
    validate_metric_depth(calibrated)
    return calibrated, {"enabled": True, "scale": factor, "point_xy_normalized": [x, y],
        "anchor_distance_m": anchor, "predicted_roi_median_m": median,
        "roi_radius_normalized": radius, "roi_pixel_xyxy": [x0, y0, x1, y1],
        "method": "user_supplied_single_roi_median_multiplicative_scale",
        "local_geometry_corrected": False, "anchor_was_independently_verified": False}


def validate_metric_meta(metadata):
    if not isinstance(metadata, dict) or metadata.get("schema") != "metric_depth_v1":
        raise ValueError("Unsupported metric depth schema")
    if metadata.get("units") != "m" or metadata.get("axis") != "camera_z" or metadata.get("source") != "depth_pro":
        raise ValueError("Unsupported metric depth units, axis or source")
    if metadata.get("estimated_not_measured") is not True:
        raise ValueError("Depth Pro estimates must not be labelled measured")
    calibration = metadata.get("calibration")
    if not isinstance(calibration, dict) or type(calibration.get("enabled")) is not bool:
        raise ValueError("Metric calibration declaration is required")
    scale = _number(calibration.get("scale"), "calibration scale", 1e-4, 1e4)
    if calibration["enabled"]:
        point = calibration.get("point_xy_normalized")
        if not isinstance(point, list) or len(point) != 2:
            raise ValueError("Calibration point is missing")
        for p in point: _number(p, "calibration coordinate", 0, 1)
        anchor = _number(calibration.get("anchor_distance_m"), "anchor distance", .05, 1000)
        median = _number(calibration.get("predicted_roi_median_m"), "predicted ROI distance", 1e-6, 1e6)
        if not math.isclose(scale, anchor/median, rel_tol=2e-5):
            raise ValueError("Calibration scale disagrees with recorded anchor")
    elif scale != 1. or any(calibration.get(k) is not None for k in ("point_xy_normalized", "anchor_distance_m", "predicted_roi_median_m")):
        raise ValueError("Disabled calibration must preserve the original scale")
    return metadata


def encode_metric_meta(metadata):
    validate_metric_meta(metadata)
    raw = json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if not 0 < len(raw) <= MAX_META_BYTES:
        raise ValueError("Metric metadata exceeds its size limit")
    return np.frombuffer(raw, np.uint8).copy()


def decode_metric_meta(array):
    value = np.asarray(array)
    if value.dtype != np.uint8 or value.ndim != 1 or not 0 < len(value) <= MAX_META_BYTES:
        raise ValueError("Metric metadata must be bounded UTF8 JSON uint8[N]")
    try:
        metadata = json.loads(value.tobytes().decode("utf-8"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid metric depth metadata JSON") from exc
    return validate_metric_meta(metadata)


def infer_metric_depth(image, *, model_path=DEFAULT_DEPTHPRO_PATH, device="auto"):
    if device not in {"auto", "cpu", "cuda"}:
        raise ValueError("Unsupported metric-depth device")
    folder = Path(model_path)
    if not depth_pro_available(folder):
        raise RuntimeError("Depth Pro weights are missing. Supply an existing local model directory; automatic download is disabled.")
    try:
        import torch
        from transformers import DepthProForDepthEstimation, DepthProImageProcessor
    except ImportError as exc:
        raise RuntimeError("Depth Pro needs torch, transformers and matching torchvision installed locally.") from exc
    actual = "cuda" if device == "auto" and torch.cuda.is_available() else device
    actual = "cpu" if actual == "auto" else actual
    if actual == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but unavailable for Depth Pro")
    dtype = torch.bfloat16 if actual == "cuda" and torch.cuda.is_bf16_supported() else (torch.float16 if actual == "cuda" else torch.float32)
    started = time.perf_counter()
    processor = DepthProImageProcessor.from_pretrained(str(folder), local_files_only=True)
    model = DepthProForDepthEstimation.from_pretrained(str(folder), local_files_only=True,
                torch_dtype=dtype, attn_implementation="sdpa", trust_remote_code=False).to(actual).eval()
    if model.config.use_fov_model is not True:
        raise RuntimeError("This Depth Pro integration requires its FOV model")
    inputs = processor(images=image.convert("RGB"), return_tensors="pt").to(device=actual, dtype=dtype)
    try:
        with torch.inference_mode():
            outputs = model(**inputs)
            outputs.predicted_depth = outputs.predicted_depth.float()
            outputs.field_of_view = outputs.field_of_view.float()
            result = processor.post_process_depth_estimation(outputs, target_sizes=[(image.height, image.width)])[0]
            depth = result["predicted_depth"].float().cpu().numpy().astype(np.float32)[..., None]
    except RuntimeError as exc:
        if "out of memory" in str(exc).lower():
            raise RuntimeError("Depth Pro ran out of GPU memory; choose CPU or release other GPU jobs") from exc
        raise
    validate_metric_depth(depth, (image.height, image.width))
    info = {"schema": "metric_depth_v1", "units": "m", "axis": "camera_z", "source": "depth_pro",
        "estimated_not_measured": True, "model_id": "apple/DepthPro-hf", "local_files_only": True,
        "weights_sha256": file_sha256(folder / "model.safetensors"),
        "model_fov_estimate_degrees": float(result["field_of_view"].cpu()),
        "model_focal_length_estimate_pixels": float(result["focal_length"].cpu()),
        "intrinsics_were_measured": False, "device": actual, "dtype": str(dtype),
        "elapsed_seconds": round(time.perf_counter()-started, 4),
        "calibration": {"enabled": False, "scale": 1., "point_xy_normalized": None,
                        "anchor_distance_m": None, "predicted_roi_median_m": None}}
    return np.ascontiguousarray(depth), info
