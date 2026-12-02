"""Deterministic colour processing; these operations are not HDR recovery."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import hashlib

import numpy as np
from PIL import Image, ImageCms, ImageOps


def srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    x = np.asarray(rgb, dtype=np.float32)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4).astype(np.float32)


def linear_to_srgb(rgb: np.ndarray) -> np.ndarray:
    x = np.maximum(np.asarray(rgb, dtype=np.float32), 0)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * x ** (1 / 2.4) - 0.055).astype(np.float32)


def to_pil(encoded_rgb: np.ndarray) -> Image.Image:
    return Image.fromarray(np.rint(np.clip(encoded_rgb, 0, 1) * 255).astype(np.uint8))


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_srgb(path: Path) -> tuple[np.ndarray, dict]:
    """Apply EXIF orientation and embedded ICC once, before any maps are made."""
    with Image.open(path) as source:
        if getattr(source, "n_frames", 1) != 1:
            raise ValueError("Animated/multiframe input is unsupported; select one photo first.")
        if source.mode in {"I", "F", "I;16", "I;16B", "I;16L"}:
            raise ValueError("This prototype accepts ordinary 8-bit photos, not RAW/16-bit/HDR input.")
        original_size = list(source.size)
        original_mode = source.mode
        orientation = int(source.getexif().get(274, 1))
        icc = source.info.get("icc_profile")
        image = ImageOps.exif_transpose(source)
        if "A" in image.getbands() or "transparency" in image.info:
            rgba = image.convert("RGBA")
            if rgba.getchannel("A").getextrema() != (255, 255):
                raise ValueError("Transparent input needs a deliberate background; use an opaque RGB photo.")
            image = rgba.convert("RGB")
        if icc:
            try:
                image = ImageCms.profileToProfile(
                    image, ImageCms.ImageCmsProfile(BytesIO(icc)),
                    ImageCms.createProfile("sRGB"), outputMode="RGB",
                )
            except (OSError, ValueError, ImageCms.PyCMSError) as exc:
                raise ValueError("Embedded ICC conversion failed; export a valid sRGB photo first.") from exc
            colour_note = "embedded_ICC_converted_to_sRGB"
        else:
            if original_mode == "CMYK":
                raise ValueError("Untagged CMYK has no reliable colour interpretation; export tagged sRGB first.")
            image = image.convert("RGB")
            colour_note = "assumed_sRGB_no_embedded_ICC"
        rgb = np.asarray(image, dtype=np.float32) / 255.0
    return rgb, {
        "source_size_wh": original_size, "oriented_size_wh": [rgb.shape[1], rgb.shape[0]],
        "source_mode": original_mode, "exif_orientation_applied": orientation,
        "colour_handling": colour_note,
    }


def output_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    if max_edge not in (1024, 2048):
        raise ValueError("max_edge must be 1024 or 2048")
    factor = min(1.0, max_edge / max(width, height))
    return max(1, round(width * factor)), max(1, round(height * factor))


def resize_float(array: np.ndarray, size: tuple[int, int], *, area: bool = False) -> np.ndarray:
    x = np.asarray(array, dtype=np.float32)
    if (x.shape[1], x.shape[0]) == size:
        return x.copy()
    method = Image.Resampling.BOX if area else Image.Resampling.LANCZOS
    if x.ndim == 2:
        return np.asarray(Image.fromarray(x).resize(size, method), dtype=np.float32).copy()
    return np.stack([
        np.asarray(Image.fromarray(x[..., channel]).resize(size, method), dtype=np.float32)
        for channel in range(x.shape[-1])
    ], axis=-1)


def source_risks(encoded_rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Near-code-limit flags, NOT evidence that the true scene was clipped."""
    highlight = np.clip((encoded_rgb.max(axis=-1) - 0.97) / 0.03, 0, 1)
    dark = np.clip((0.025 - encoded_rgb.max(axis=-1)) / 0.025, 0, 1)
    return highlight.astype(np.float32), dark.astype(np.float32)


def conservative_denoise(linear_rgb: np.ndarray, strength: float) -> np.ndarray:
    """A bounded blend with a 3x3 bilateral estimate, no learned restoration."""
    x = np.asarray(linear_rgb, dtype=np.float32)
    if strength == 0:
        return x.copy()
    padded = np.pad(x, ((1, 1), (1, 1), (0, 0)), mode="reflect")
    numerator = np.zeros_like(x)
    denominator = np.zeros(x.shape[:2], np.float32)
    spatial = (1.0, 2.0, 1.0)
    for dy in range(3):
        for dx in range(3):
            neighbor = padded[dy:dy + x.shape[0], dx:dx + x.shape[1]]
            distance = np.mean((neighbor - x) ** 2, axis=-1)
            weight = np.exp(-distance / (2 * 0.035 ** 2)) * spatial[dy] * spatial[dx]
            numerator += neighbor * weight[..., None]
            denominator += weight
    filtered = numerator / np.maximum(denominator[..., None], 1e-8)
    return ((1 - strength) * x + strength * filtered).astype(np.float32)


def make_radiance(linear_rgb: np.ndarray, analysis: dict) -> np.ndarray:
    base = conservative_denoise(linear_rgb, analysis["denoise_strength"])
    gains = np.asarray(analysis["wb_gains"], dtype=np.float32)
    # Deliberately do not clip at 1.0 and do not normalize each photo by its peak.
    result = base * np.float32(2 ** analysis["exposure_ev"]) * gains
    if not np.isfinite(result).all() or np.min(result) < 0:
        raise ValueError("Invalid linear RGB output")
    return result.astype(np.float32)


def make_quality(highlight: np.ndarray, dark: np.ndarray, inverse_depth: np.ndarray,
                 depth_meta: dict) -> tuple[np.ndarray, dict]:
    d = inverse_depth[..., 0]
    dy = np.gradient(d, axis=0) if d.shape[0] > 1 else np.zeros_like(d)
    dx = np.gradient(d, axis=1) if d.shape[1] > 1 else np.zeros_like(d)
    edge = np.clip(np.hypot(dx, dy) / 0.03, 0, 1)
    # Source risks are independent of subsequent EV/WB adjustments.
    quality = 0.95 * (1 - 0.75 * highlight) * (1 - 0.45 * dark) * (1 - 0.25 * edge)
    if depth_meta.get("degenerate", False):
        quality *= 0.5
    if depth_meta.get("is_synthetic", False):
        quality *= 0.0  # a synthetic test plane cannot establish scene reliability
    quality = np.clip(quality, 0, 1).astype(np.float32)[..., None]
    return quality, {
        "semantics": "heuristic_processing_weight_not_accuracy_probability",
        "highlight_mean_risk": float(highlight.mean()), "dark_mean_risk": float(dark.mean()),
        "depth_edge_mean_risk": float(edge.mean()),
        "depth_edge_interpretation": "boundary_processing_risk_not_estimated_depth_error",
        "formula": "0.95*(1-0.75*highlight)*(1-0.45*dark)*(1-0.25*depth_edge)",
        "degenerate_depth_multiplier": 0.5 if depth_meta.get("degenerate", False) else 1.0,
        "synthetic_depth_forces_zero": bool(depth_meta.get("is_synthetic", False)),
    }


def validate_arrays(radiance: np.ndarray, depth: np.ndarray, quality: np.ndarray) -> None:
    if radiance.ndim != 3 or radiance.shape[-1] != 3:
        raise ValueError("radiance_rgb must have shape H,W,3")
    expected = (*radiance.shape[:2], 1)
    for name, array in (("radiance_rgb", radiance), ("inverse_depth", depth), ("quality", quality)):
        if array.dtype != np.float32 or not np.isfinite(array).all():
            raise ValueError(f"{name} must contain finite float32 values")
        if name != "radiance_rgb" and (array.shape != expected or array.min() < 0 or array.max() > 1):
            raise ValueError(f"{name} must have shape H,W,1 and range [0,1]")
    if radiance.min() < 0:
        raise ValueError("radiance_rgb must be nonnegative")


def radiance_preview(radiance: np.ndarray) -> Image.Image:
    """Display-clipped preview; the actual .npy/.npz retains all float values."""
    return to_pil(linear_to_srgb(np.clip(radiance, 0, 1)))


def scalar_preview(array: np.ndarray) -> Image.Image:
    return Image.fromarray(np.rint(np.clip(array.squeeze(-1), 0, 1) * 255).astype(np.uint8))
