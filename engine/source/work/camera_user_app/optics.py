"""Controllable photo-space optics for the separate user application.

These are authored analytical camera effects, not measured lens profiles or a
spectral/multi-element ray tracer. Work in nonnegative linear RGB; display
encoding and the source/lens total-strength blend belong to the caller.
"""
from __future__ import annotations

import math
from collections.abc import Mapping

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter


SCHEMA = 'camera_user_analytical_optics_v1'
LUMA = np.array([.2126, .7152, .0722], dtype=np.float64)
RANGES = {
    'micro_contrast': (-50., 50., 0.),
    'edge_softness': (0., 100., 0.),
    'distortion': (-20., 20., 0.),
    'vignette': (0., 100., 0.),
    'chromatic_aberration': (0., 30., 0.),
    'flare': (0., 100., 0.),
    'effect_strength': (0., 100., 100.),
}


def validate_optics(options=None):
    """Return all seven scalar controls, rejecting malformed/unknown options."""
    if options is None:
        options = {}
    if not isinstance(options, Mapping):
        raise ValueError('光学参数必须是对象。')
    if set(options) - set(RANGES):
        raise ValueError('未知的光学参数：' + ', '.join(sorted(map(str, set(options) - set(RANGES)))))
    result = {}
    for key, (lower, upper, default) in RANGES.items():
        value = options.get(key, default)
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
            raise ValueError(key + ' 必须是有限数值。')
        value = float(value)
        if not math.isfinite(value) or not lower <= value <= upper:
            raise ValueError(f'{key} 超出允许范围 {lower:g}–{upper:g}。')
        result[key] = value
    return result


def _number(value, name, lower, upper):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(name + ' 必须是数值。')
    value = float(value)
    if not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError(name + ' 超出允许范围。')
    return value


def _field(shape):
    """Image-plane coordinates in half-long-edge units, not stretched to square."""
    h, w = shape
    long = max(h - 1, w - 1, 1)
    x = (np.arange(w, dtype=np.float64) - (w - 1) / 2) * 2 / long
    y = (np.arange(h, dtype=np.float64) - (h - 1) / 2) * 2 / long
    xx, yy = np.meshgrid(x, y)
    radius2 = xx * xx + yy * yy
    corner2 = max(float(radius2.max()), np.finfo(float).eps)
    return xx, yy, radius2, radius2 / corner2


def _blur(rgb, sigma):
    return gaussian_filter(rgb, sigma=(sigma, sigma) + (0,) * (rgb.ndim - 2), mode='reflect')


def _safe_radial_scale(max_coefficient):
    # Inverse radial mapping: s*(1+k*s^2*r_corner^2) <= 1. A common scale
    # for all RGB channels gives a rectangular safe crop without black wedges.
    if max_coefficient <= 0:
        return 1.
    lo, hi = 0., 1.
    for _ in range(40):
        mid = (lo + hi) / 2
        if mid * (1 + max_coefficient * mid * mid) > 1:
            hi = mid
        else:
            lo = mid
    return lo


def _geometry(rgb, distortion, aberration, field):
    h, w = rgb.shape[:2]
    xx, yy, _, radius2 = field
    k = distortion / 100.
    ca = aberration / 1000.  # At maximum, +/-3% radial chromatic displacement.
    coefficients = (k + ca, k, k - ca)
    scale = _safe_radial_scale(max(coefficients))
    half_long = max(h - 1, w - 1, 1) / 2
    out = np.empty_like(rgb)
    map_bounds = []
    for channel, coefficient in enumerate(coefficients):
        factor = scale * (1 + coefficient * scale * scale * radius2)
        mx = np.clip((w - 1) / 2 + xx * factor * half_long, 0, w - 1).astype(np.float32)
        my = np.clip((h - 1) / 2 + yy * factor * half_long, 0, h - 1).astype(np.float32)
        out[..., channel] = cv2.remap(rgb[..., channel], mx, my, interpolation=cv2.INTER_LINEAR,
                                      borderMode=cv2.BORDER_REPLICATE)
        map_bounds.append([float(mx.min()), float(mx.max()), float(my.min()), float(my.max())])
    return out, {
        'radial_coefficients_RGB': list(coefficients), 'safe_common_field_scale': scale,
        'safety_crop_percent_per_axis': (1 - scale) * 100,
        'source_map_bounds_xy_RGB': map_bounds, 'black_border_pixels_introduced': 0,
        'positive_distortion': 'barrel in this inverse-map convention; negative is pincushion',
        'interpolation': 'bilinear, independent RGB; common safe field crop, no black border fill',
        'chromatic_aberration_model': 'lateral radial R/B displacement; not longitudinal focus colour',
    }


def _edge_softness(rgb, amount, aperture, radius2, blur):
    radius = np.sqrt(radius2)
    t = np.clip((radius - .2) / .8, 0, 1)
    field_weight = (t * t * (3 - 2 * t)) ** 2
    aperture_factor = np.clip((8 / aperture) ** .12, .8, 1.3)
    sigma = max(rgb.shape[:2]) * .0022 * amount / 100 * aperture_factor
    blurred = blur(rgb, sigma)
    out = rgb + field_weight[..., None] * (blurred - rgb)
    return out, {'sigma_px': float(sigma), 'sigma_fraction_long_edge': float(sigma / max(rgb.shape[:2])),
                 'unmodified_central_radius_fraction': .2,
                 'field_weight_range': [float(field_weight.min()), float(field_weight.max())],
                 'model': 'peripheral Gaussian MTF approximation; no semantic/edge mask'}


def _micro_contrast(rgb, amount, blur):
    y = rgb @ LUMA
    sigma = max(rgb.shape[:2]) * .006
    log_y = np.log1p(32 * y)
    local_base = blur(log_y, sigma)
    detail = np.clip(log_y - local_base, -2, 2)
    gain = np.exp(amount / 100 * detail)
    # A shared scalar preserves each pixel's RGB ratios, including saturated RGB.
    return rgb * gain[..., None], {'sigma_px': float(sigma), 'sigma_fraction_long_edge': .006,
                                  'gain_range': [float(gain.min()), float(gain.max())],
                                  'model': 'bounded local log-Y detail gain; shared scalar for RGB'}


def _vignette(rgb, amount, focal_mm, aperture, sensor_long_mm, physical_radius2, corner_radius2):
    # Natural cos^4 field falloff at the selected image plane size plus an
    # explicitly authored pupil-shading term. It does not claim a real lens.
    theta_tan2 = physical_radius2 * (sensor_long_mm / 2 / focal_mm) ** 2
    cos4 = (1 + theta_tan2) ** -2
    aperture_factor = np.clip((8 / aperture) ** .2, .65, 1.55)
    strength = amount / 100 * aperture_factor
    gain = np.exp(strength * (np.log(cos4) - 1.2 * corner_radius2))
    return rgb * gain[..., None], {'gain_range': [float(gain.min()), float(gain.max())],
                                  'image_plane_long_mm': sensor_long_mm,
                                  'model': 'cos^4 field angle multiplied by authored radial pupil shading',
                                  'measured_lens_profile': False}


def _flare(rgb, amount, blur):
    h, w = rgb.shape[:2]
    long = max(h, w)
    y = rgb @ LUMA
    # A constant illuminated field has no isolated bright source; do not turn
    # the flare slider into a global exposure slider on such a field.
    threshold = max(.65, float(np.percentile(y, 99)) * .7, float(y.mean() + .5 * y.std()))
    excess = np.maximum(y - threshold, 0)
    fraction = np.divide(excess, y, out=np.zeros_like(y), where=y > 0)
    highlights = rgb * fraction[..., None]
    total_excess = float(excess.sum())
    parameters = {'highlight_threshold_linear_Y': threshold, 'highlight_excess_mean_Y': float(excess.mean()),
                  'highlight_pixel_fraction': float((excess > 0).mean()),
                  'bloom_sigma_fraction_long_edge': [.006, .025, .08],
                  'ghost_source_scales': [-.42, -.78],
                  'model': 'additive highlight-derived bloom, mirrored internal-reflection ghosts and veiling light',
                  'fixed_overlay_texture': False, 'physical_energy_conservation_claimed': False}
    if total_excess == 0:
        parameters['highlight_centroid_xy_normalized'] = None
        return rgb.copy(), parameters
    yy, xx = np.indices((h, w), dtype=np.float64)
    parameters['highlight_centroid_xy_normalized'] = [float((excess * xx).sum() / total_excess / max(w - 1, 1)),
                                                      float((excess * yy).sum() / total_excess / max(h - 1, 1))]
    spill = .4 * blur(highlights, long * .006) + .2 * blur(highlights, long * .025)
    spill += .08 * blur(highlights, long * .08)
    cx, cy = (w - 1) / 2, (h - 1) / 2
    for scale, weight in ((.42, .12), (.78, .05)):
        transform = np.array([[-scale, 0, cx * (1 + scale)], [0, -scale, cy * (1 + scale)]], np.float64)
        ghost = cv2.warpAffine(highlights, transform, (w, h), flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        spill += weight * blur(ghost, long * .012)
    spill += .02 * highlights.mean(axis=(0, 1), keepdims=True)
    return rgb + amount / 100 * spill, parameters


def apply_optics(image_linear, options=None, *, focal_mm=50, aperture=8, sensor_long_mm=36, progress=None, statistics=True, blur=_blur):
    """Apply six camera effects and return (linear_RGB, JSON-safe metadata).

    ``effect_strength`` is validated/recorded but intentionally not applied:
    the backend blends the preprocessed original against the lens+optics once.
    Radius-based effects scale with the current long edge, including previews.
    ``progress``, if supplied, is called as ``progress(percent, message)``.
    """
    settings = validate_optics(options)
    focal_mm = _number(focal_mm, '焦距', 8, 300)
    aperture = _number(aperture, '光圈', .95, 32)
    sensor_long_mm = _number(sensor_long_mm, '画幅长边', 3, 70)
    original = np.asarray(image_linear)
    if (original.ndim != 3 or original.shape[-1] != 3 or min(original.shape[:2]) < 1
            or original.dtype.kind not in 'fiu' or not np.isfinite(original).all() or original.min() < 0):
        raise ValueError('光学输入必须为有限、非负的 H×W×3 线性RGB。')
    active = any(settings[k] != 0 for k in RANGES if k != 'effect_strength')
    metadata = {'schema': SCHEMA, 'settings': settings, 'focal_mm': focal_mm, 'aperture': aperture,
                'sensor_long_mm': sensor_long_mm,
                'input_shape': list(original.shape), 'input_dtype': str(original.dtype),
                'strict_bypass': not active, 'effect_strength_applied': False,
                'effect_strength_owner': 'backend source vs lens+optics blend, applied exactly once',
                'working_colour_space': 'nonnegative linear sRGB; no display gamma in optics',
                'radius_scaling': 'proportional to current image long edge; previews need no second scale factor',
                'trained_model_used': False, 'measured_lens_profile': False, 'stages': [],
                'limitations': ['Authored analytical image-space camera effects, not a measured brand lens replica.',
                                'No hidden-scene recovery, optical deconvolution or multi-element spectral ray tracing.',
                                'Distortion/CA may crop the field to avoid black borders; output dimensions stay fixed.',
                                'Above-white linear values are retained; display/export must manage its own gamut.']}
    if not active:
        metadata.update(mean_absolute_RGB_change=0., output_dtype=str(original.dtype))
        if progress:
            progress(100., '光学效果关闭，原样旁路')
        return original.copy(), metadata
    dtype = np.float64 if original.dtype == np.float64 else np.float32
    rgb = original.astype(dtype, copy=True)
    xx, yy, physical_radius2, radius2 = _field(rgb.shape[:2])
    field = (xx, yy, physical_radius2, radius2)
    stage_specs = [
        ('geometry', settings['distortion'] != 0 or settings['chromatic_aberration'] != 0,
         lambda a: _geometry(a, settings['distortion'], settings['chromatic_aberration'], field)),
        ('edge_softness', settings['edge_softness'] != 0,
         lambda a: _edge_softness(a, settings['edge_softness'], aperture, radius2, blur)),
        ('micro_contrast', settings['micro_contrast'] != 0,
         lambda a: _micro_contrast(a, settings['micro_contrast'], blur)),
        ('vignette', settings['vignette'] != 0,
         lambda a: _vignette(a, settings['vignette'], focal_mm, aperture, sensor_long_mm, physical_radius2, radius2)),
        ('flare', settings['flare'] != 0, lambda a: _flare(a, settings['flare'], blur)),
    ]
    for index, (name, enabled, operation) in enumerate(stage_specs):
        if progress:
            progress(index / len(stage_specs) * 100, '计算光学效果：' + name)
        before = rgb
        parameters = {}
        if enabled:
            rgb, parameters = operation(before)
            rgb = np.maximum(rgb, 0).astype(dtype, copy=False)
            if not np.isfinite(rgb).all():
                raise ValueError('光学效果产生非有限值：' + name)
        if not statistics:
            continue
        before_y, after_y = before @ LUMA, rgb @ LUMA
        metadata['stages'].append({'id': name, 'enabled': bool(enabled), 'parameters': parameters,
                                   'mean_absolute_RGB_change': float(np.mean(np.abs(rgb - before), dtype=np.float64)),
                                   'mean_Y_before': float(before_y.mean()), 'mean_Y_after': float(after_y.mean()),
                                   'total_Y_before': float(before_y.sum()), 'total_Y_after': float(after_y.sum())})
    if statistics:
        metadata.update(mean_absolute_RGB_change=float(np.mean(np.abs(rgb - original), dtype=np.float64)),
                        output_dtype=str(rgb.dtype), output_min_max=[float(rgb.min()), float(rgb.max())])
    if progress:
        progress(100., '光学效果完成')
    return rgb, metadata
