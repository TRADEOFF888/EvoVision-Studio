"""Relative-depth layered renderer with approximate foreground alpha coverage."""
from __future__ import annotations

import time
import numpy as np

from m1.core import validate_arrays
from .optics import query_psf, validate_profile, _number


def _fast_len(n: int) -> int:
    best = 1 << (n - 1).bit_length()
    a = 1
    while a < best:
        b = a
        while b < best:
            c = b
            while c < n:
                c *= 5
            best = min(best, c)
            b *= 3
        a *= 2
    return best


def _convolve_edge(source: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    """Linear convolution with edge extension, no FFT wrap-around."""
    radius = kernel.shape[0] // 2
    padded = np.pad(source, radius, mode="edge")
    shape = (_fast_len(padded.shape[0] + kernel.shape[0] - 1),
             _fast_len(padded.shape[1] + kernel.shape[1] - 1))
    result = np.fft.irfft2(np.fft.rfft2(padded, s=shape) * np.fft.rfft2(kernel, s=shape), s=shape)
    start = radius * 2
    return np.maximum(result[start:start + source.shape[0], start:start + source.shape[1]], 0).astype(np.float32)


def render_lens(radiance: np.ndarray, inverse_depth: np.ndarray, quality: np.ndarray,
                profile: dict, *, aperture: float = 2.8, focus: float = 0.5,
                blur_strength: float = 12.0, depth_layers: int = 8,
                quality_conservative: bool = True, psf_query=None,
                psf_model_id: str | None = None) -> tuple[np.ndarray, dict]:
    """Render one relative-linear RGB proxy at its native <=2K resolution.

    Far-to-near premultiplied layers approximate occlusion, then coverage is
    normalized to preserve a uniform image. This does not recover hidden scene
    content. Q optionally blends the result back toward its input and is a
    processing policy, not an optical probability or transmittance.
    """
    start = time.perf_counter()
    validate_arrays(radiance, inverse_depth, quality)
    if max(radiance.shape[:2]) > 2048:
        raise ValueError("Lens prototype supports at most 2048 pixels on the long edge")
    profile = validate_profile(profile)
    aperture = _number(aperture, "aperture", *profile["aperture_range"])
    focus = _number(focus, "focus", 0, 1)
    strength = _number(blur_strength, "blur_strength", 0, 32)
    if isinstance(depth_layers, bool) or not isinstance(depth_layers, int) or not 2 <= depth_layers <= 24:
        raise ValueError("depth_layers must be an integer in [2,24]")
    if not isinstance(quality_conservative, bool):
        raise ValueError("quality_conservative must be boolean")
    scale = max(radiance.shape[:2]) / profile["reference_long_edge_px"]
    if scale < 0.05:
        # Sub-100px unit tests are accepted without claiming physical sampling.
        scale = 0.05
    max_radius = strength * max(focus, 1 - focus) * profile["reference_aperture"] / aperture * scale
    sigma_max = max(profile["wavelengths_nm_rgb"]) * 0.001 * aperture * 0.437 / (profile["reference_sensor_long_edge_mm"] * 1000 / profile["reference_long_edge_px"] / scale)
    if not profile["diffraction"]["enabled"]:
        sigma_max = 0
    half = max(2, int(np.ceil(max_radius + 4 * sigma_max)))
    if half > 64:
        raise ValueError("Required PSF exceeds the 129x129 prototype limit")
    kernel_size = max(31 if psf_query is not None else 5, half * 2 + 1)
    # Include the exact focus plane; otherwise an in-focus surface halfway
    # between two uniform bins would receive two nonzero defocus kernels.
    centres = np.unique(np.concatenate((np.linspace(0, 1, depth_layers, dtype=np.float32),
                                         np.asarray([focus], np.float32))))
    depth = inverse_depth[..., 0]
    colour = np.zeros_like(radiance)
    coverage = np.zeros_like(radiance)
    # Piecewise linear hats sum to one even with the inserted focus knot.
    for index, centre in enumerate(centres):
        if index == 0:
            left = np.ones_like(depth)
        else:
            left = (depth - centres[index - 1]) / (centre - centres[index - 1])
        if index == len(centres) - 1:
            right = np.ones_like(depth)
        else:
            right = (centres[index + 1] - depth) / (centres[index + 1] - centre)
        mask = np.clip(np.minimum(left, right), 0, 1)
        if not mask.any():
            continue
        conditions = dict(aperture=aperture, signed_defocus=float(centre - focus),
                          field_x=0., field_y=0., resolution_scale=scale,
                          blur_strength=strength, kernel_size=kernel_size)
        psfs = query_psf(profile, **conditions) if psf_query is None else psf_query(**conditions)
        if (not isinstance(psfs, np.ndarray) or psfs.shape != (3, kernel_size, kernel_size)
                or not np.isfinite(psfs).all() or psfs.min() < 0
                or not np.allclose(psfs.sum((1, 2)), 1, atol=2e-5)):
            raise ValueError("PSF provider must return three nonnegative finite unit-mass kernels")
        for channel in range(3):
            alpha = np.clip(_convolve_edge(mask, psfs[channel]), 0, 1)
            premultiplied = _convolve_edge(radiance[..., channel] * mask, psfs[channel])
            colour[..., channel] = premultiplied + colour[..., channel] * (1 - alpha)
            coverage[..., channel] = alpha + coverage[..., channel] * (1 - alpha)
    result = np.divide(colour, coverage, out=radiance.copy(), where=coverage > 1e-7)
    if quality_conservative:
        result = result * quality + radiance * (1 - quality)
    result = np.maximum(result, 0).astype(np.float32)
    if not np.isfinite(result).all():
        raise ValueError("Lens renderer produced non-finite values")
    metadata = {
        "schema_version": 1, "layer": "M2_lens", "profile_id": profile["profile_id"],
        "profile_provenance": profile["provenance"], "target_lens_calibrated": False,
        "working_space": "linear_sRGB_D65_relative", "size_wh": [result.shape[1], result.shape[0]],
        "controls": {"aperture": aperture, "focus_relative_inverse_depth": focus,
                     "blur_radius_px_at_reference": strength, "reference_long_edge_px": profile["reference_long_edge_px"],
                     "depth_layers_requested": depth_layers, "depth_layers_actual": len(centres),
                     "focus_knot_inserted": True, "quality_conservative": quality_conservative},
        "psf": {"channels": "RGB", "kernel_size": kernel_size, "each_channel_unit_mass": True,
                "throughput": "exposure_compensated_no_brightness_change",
                "model": "ideal_disc_plus_gaussian_diffraction_core" if psf_query is None else "learned_psf_provider",
                "learned_model_id": psf_model_id},
        "renderer": "far_to_near_layered_premultiplied_alpha_normalized_coverage",
        "quality_policy": "blend_q_render_plus_one_minus_q_input" if quality_conservative else "ignored_explicitly",
        "elapsed_seconds": round(time.perf_counter() - start, 3),
        "limitations": profile["limitations"] + [
            "input RGB may already contain source lens blur; no deconvolution is performed",
            "relative focus and blur strength do not identify a physical focus distance",
            "layered alpha is approximate; hidden backgrounds and exact occlusion are unavailable",
            "finite depth bins can produce transition artifacts; no calibrated spatial aberrations",
            "Q blending is an engineering policy, not lens physics"],
    }
    return result, metadata
