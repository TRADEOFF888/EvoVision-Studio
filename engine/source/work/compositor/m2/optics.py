"""Data-only lens profiles and an explicitly idealised RGB PSF generator.

This is a numerical baseline to develop the pipeline. It does not contain the
glass prescription, measurements, coating, aberrations or identity of a ZEISS
lens. Relative depth controls blur artistically rather than in metres.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import numpy as np


_DEFAULT = {
    "schema_version": 1,
    "artifact_kind": "analytic_profile",
    "profile_id": "virtual-35mm-f28-circular-v1",
    "display_name": "Virtual 35 mm f/2.8 — ideal circular pupil",
    "identity": {"manufacturer": "virtual", "model": "ideal-35mm", "verified": False},
    "provenance": {"kind": "analytic_baseline", "target_lens_calibrated": False,
                   "note": "No ZEISS prescription or measurement is used."},
    "focal_length_mm": 35.0,
    "reference_sensor_long_edge_mm": 36.0,
    "reference_long_edge_px": 2048,
    "reference_aperture": 2.8,
    "aperture_range": [2.8, 22.0],
    "wavelengths_nm_rgb": [620.0, 540.0, 460.0],
    "pupil": {"shape": "circle"},
    "diffraction": {"model": "gaussian_airy_core_approximation", "enabled": True},
    "throughput": {"mode": "exposure_compensated", "shape_normalized": True},
    "limitations": ["virtual lens; not a measured or trained ZEISS profile",
                    "no field-dependent aberration, distortion, vignetting or flare",
                    "three effective wavelengths approximate broad RGB bands",
                    "relative depth has no metric focus-distance calibration"],
}


def default_profile() -> dict:
    return copy.deepcopy(_DEFAULT)


def _number(value, name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    value = float(value)
    if not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(f"{name} must be finite and in [{lo}, {hi}]")
    return value


def validate_profile(profile: dict) -> dict:
    """Validate the supported data-only analytic format; reject unimplemented models.

    A future measured psf_grid or trained checkpoint must have its own validated
    loader. It must not silently fall back to this uncalibrated baseline.
    """
    if not isinstance(profile, dict) or profile.get("schema_version") != 1:
        raise ValueError("Lens profile schema_version must be 1")
    if profile.get("artifact_kind") != "analytic_profile":
        raise ValueError("Only analytic_profile is supported by this baseline; psf_grid/checkpoints need a dedicated adapter")
    for key in ("profile_id", "display_name"):
        if not isinstance(profile.get(key), str) or not 1 <= len(profile[key]) <= 200:
            raise ValueError(f"{key} must be a short nonempty string")
    identity = profile.get("identity", {})
    provenance = profile.get("provenance", {})
    if not isinstance(identity, dict) or not isinstance(provenance, dict):
        raise ValueError("identity and provenance must be objects")
    if not isinstance(identity, dict) or not isinstance(provenance, dict):
        raise ValueError("identity and provenance must be objects")
    if identity.get("verified") is not False or provenance.get("target_lens_calibrated") is not False:
        raise ValueError("This baseline cannot claim a verified/calibrated target lens")
    if provenance.get("kind") != "analytic_baseline":
        raise ValueError("The bundled generator supports analytic_baseline provenance only")
    if profile.get("pupil") != {"shape": "circle"}:
        raise ValueError("Only an ideal circular pupil is implemented")
    diffraction = profile.get("diffraction", {})
    if not isinstance(diffraction, dict):
        raise ValueError("diffraction must be an object")
    if not isinstance(diffraction, dict):
        raise ValueError("diffraction must be an object")
    if diffraction.get("model") != "gaussian_airy_core_approximation" or not isinstance(diffraction.get("enabled"), bool):
        raise ValueError("Unsupported diffraction model")
    if profile.get("throughput") != {"mode": "exposure_compensated", "shape_normalized": True}:
        raise ValueError("Only separately normalized, exposure-compensated PSF shape is supported")
    _number(profile.get("focal_length_mm"), "focal_length_mm", 1, 1000)
    _number(profile.get("reference_sensor_long_edge_mm"), "reference_sensor_long_edge_mm", 1, 100)
    edge = profile.get("reference_long_edge_px")
    if isinstance(edge, bool) or not isinstance(edge, int) or not 512 <= edge <= 8192:
        raise ValueError("reference_long_edge_px must be an integer in [512,8192]")
    bounds = profile.get("aperture_range")
    if not isinstance(bounds, list) or len(bounds) != 2:
        raise ValueError("aperture_range must contain two numbers")
    low = _number(bounds[0], "minimum aperture", 0.7, 64)
    high = _number(bounds[1], "maximum aperture", low, 64)
    _number(profile.get("reference_aperture"), "reference_aperture", low, high)
    wavelengths = profile.get("wavelengths_nm_rgb")
    if not isinstance(wavelengths, list) or len(wavelengths) != 3:
        raise ValueError("wavelengths_nm_rgb must contain three effective wavelengths")
    values = [_number(w, "effective wavelength", 380, 780) for w in wavelengths]
    if not values[0] > values[1] > values[2]:
        raise ValueError("Effective RGB wavelengths must be red > green > blue")
    limitations = profile.get("limitations")
    if not isinstance(limitations, list) or not 1 <= len(limitations) <= 32 or any(not isinstance(x, str) or len(x) > 1000 for x in limitations):
        raise ValueError("limitations must contain short description strings")
    limitations = profile.get("limitations")
    if not isinstance(limitations, list) or not limitations or len(limitations) > 20 or any(
            not isinstance(item, str) or not 1 <= len(item) <= 500 for item in limitations):
        raise ValueError("limitations must be a bounded list of nonempty explanatory strings")
    return copy.deepcopy(profile)


def load_profile(path: str | Path) -> dict:
    path = Path(path)
    if path.stat().st_size > 65536:
        raise ValueError("Lens profile exceeds 64 KiB")
    return validate_profile(json.loads(path.read_text(encoding="utf-8-sig")))


def query_psf(profile: dict, *, aperture: float = 2.8, signed_defocus: float = 0.0,
              field_x: float = 0.0, field_y: float = 0.0, resolution_scale: float = 1.0,
              blur_strength: float = 12.0, kernel_size: int = 31) -> np.ndarray:
    """Return RGB PSF shapes [3,K,K], each unit-sum, finite and nonnegative.

    signed_defocus is relative inverse-depth offset [-1,1], not metres.
    blur_strength is the geometric blur radius in reference-resolution pixels
    for |offset|=1 at the reference aperture. The sign and field coordinates do
    not change this symmetric ideal pupil, but are explicit query conditions for
    future measured profiles. Diffraction uses a Gaussian fitted to the Airy
    core FWHM (sigma ~= 0.437 lambda N), not an exact Airy pattern.
    """
    profile = validate_profile(profile)
    aperture = _number(aperture, "aperture", *profile["aperture_range"])
    defocus = _number(signed_defocus, "signed_defocus", -1, 1)
    _number(field_x, "field_x", -1, 1)
    _number(field_y, "field_y", -1, 1)
    scale = _number(resolution_scale, "resolution_scale", 0.05, 4)
    strength = _number(blur_strength, "blur_strength", 0, 64)
    if isinstance(kernel_size, bool) or not isinstance(kernel_size, int) or kernel_size % 2 != 1 or not 5 <= kernel_size <= 129:
        raise ValueError("kernel_size must be an odd integer in [5,129]")
    radius = strength * abs(defocus) * profile["reference_aperture"] / aperture * scale
    pixel_um = profile["reference_sensor_long_edge_mm"] * 1000 / profile["reference_long_edge_px"] / scale
    sigmas = np.asarray(profile["wavelengths_nm_rgb"], np.float64) * 0.001 * aperture * 0.437 / pixel_um
    if not profile["diffraction"]["enabled"]:
        sigmas *= 0
    half = kernel_size // 2
    if radius + 4 * float(sigmas.max()) > half + 0.4:
        raise ValueError("PSF support is too small; increase kernel_size or reduce blur_strength/resolution_scale")
    # Subpixel area integration reduces radius quantisation. At zero geometric
    # defocus the disk is an impulse; Gaussian pixel integrals are then exact.
    coords = np.arange(-half, half + 1, dtype=np.float64)
    if radius < 1e-8:
        disk = np.zeros((kernel_size, kernel_size), np.float64)
        disk[half, half] = 1
    else:
        disk = np.zeros((kernel_size, kernel_size), np.float64)
        subpixel = (np.arange(8) + 0.5) / 8 - 0.5
        yy, xx = np.meshgrid(coords, coords, indexing="ij")
        for sy in subpixel:
            for sx in subpixel:
                disk += ((xx + sx) ** 2 + (yy + sy) ** 2 <= radius ** 2)
        if not disk.any():
            disk[half, half] = 1
        disk /= disk.sum()
    outputs = []
    for sigma in sigmas:
        if sigma < 1e-8:
            kernel = disk.copy()
        else:
            cdf = np.array([0.5 * (1 + math.erf(v / (sigma * math.sqrt(2)))) for v in coords + 0.5])
            lowcdf = np.array([0.5 * (1 + math.erf(v / (sigma * math.sqrt(2)))) for v in coords - 0.5])
            g1 = np.maximum(cdf - lowcdf, 0)
            # A discrete Gaussian-convolution approximation to diffraction on
            # top of the area-integrated geometric disk. Support validation
            # leaves four sigmas of margin; no circular wrap enters the crop.
            gaussian = np.outer(g1, g1)
            size = kernel_size * 2 - 1
            full = np.fft.irfft2(np.fft.rfft2(disk, s=(size, size)) * np.fft.rfft2(gaussian, s=(size, size)), s=(size, size))
            kernel = full[half:half + kernel_size, half:half + kernel_size]
        kernel = np.maximum(kernel, 0)
        kernel /= kernel.sum()
        outputs.append(kernel.astype(np.float32))
    return np.stack(outputs)
