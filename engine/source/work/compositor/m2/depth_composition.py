"""Shared conditional-PSF scattering and approximate surface visibility.

Kernels are RGB unit-mass arrays on one common odd-sized pixel grid, centred
at K//2.  No lens identity, metric-depth calibration or distance limit is
implied here. V2 interpolates sampled PSFs additively within a surface before
compositing distinct surfaces far to near. V3 retains continuous source PSF
interpolation while ordering visible surfaces locally in bounded output tiles.
V1/V2 remain available for frozen historical models. No implementation builds
a full-image tile/depth RGB stack.
"""
from __future__ import annotations

import math
import numpy as np

from .render import _fast_len


def _hats(length, nodes):
    x = np.linspace(0, 1, length, dtype=np.float32)
    centres = np.linspace(0, 1, nodes, dtype=np.float32)
    values = np.maximum(1 - np.abs(x[None, :] - centres[:, None]) * (nodes - 1), 0)
    return values / values.sum(axis=0, keepdims=True)


def _diopters(value):
    if (not isinstance(value, np.ndarray) or value.dtype != np.float32 or value.ndim != 2 or
            min(value.shape) < 2 or not np.isfinite(value).all() or np.any(value < 0)):
        raise ValueError("Diopters must be finite nonnegative float32 H,W with both dimensions >=2")


PROTOCOL_V1 = "depth_psf_composition_v1"
PROTOCOL_V2 = "depth_psf_composition_v2"
PROTOCOL_V3 = "scene_psf_composition_v3"


def build_depth_plan(diopters_np, *, focus_diopters, depth_layers=7, tile_nodes=3,
                     protocol=PROTOCOL_V2, scene_conditions=None):
    """Build deterministic PSF interpolation and fixed visibility geometry.

    V2/V3 use occupied-depth, gradient-guided knots and estimated surface labels;
    V3 additionally uses soft top-two object evidence at supported depth edges
    and local visibility ordering rather than one median order per surface.
    V1 exactly retains the historical linspace/percentile/round-to-six knots.
    Plan construction is outside autograd. RGB and supplied kernels remain
    differentiable; the plan does not claim calibrated geometry or visibility.
    """
    _diopters(diopters_np)
    if (isinstance(focus_diopters, (bool, np.bool_)) or
            not isinstance(focus_diopters, (int, float, np.integer, np.floating)) or
            not math.isfinite(float(focus_diopters)) or focus_diopters < 0):
        raise ValueError("Focus diopters must be finite and nonnegative")
    if type(depth_layers) is not int or not 3 <= depth_layers <= 16:
        raise ValueError("Depth layers must be 3..16")
    if type(tile_nodes) is not int or not 2 <= tile_nodes <= 5:
        raise ValueError("Spatial tile nodes must be 2..5")
    if protocol not in {PROTOCOL_V1, PROTOCOL_V2, PROTOCOL_V3}:
        raise ValueError("Unsupported depth composition protocol")
    if protocol == PROTOCOL_V1 and scene_conditions is not None:
        raise ValueError("Scene condition guidance requires a scene-capable V2/V3 visibility protocol")
    height, width = diopters_np.shape
    additions = {}
    if protocol in {PROTOCOL_V2, PROTOCOL_V3}:
        from .depth_surfaces import surface_geometry, adaptive_depth_knots
        labels, surfaces, diagnostics, gx, gy, jumps = surface_geometry(diopters_np,
            scene_conditions=scene_conditions, soft_geometry=(protocol == PROTOCOL_V3))
        centres, sampling = adaptive_depth_knots(diopters_np, focus_diopters=focus_diopters,
            depth_layers=depth_layers, surfaces=surfaces, gradient_x=gx, gradient_y=gy,
            discontinuity=jumps)
        additions = {"surface_labels": labels, "surfaces": surfaces,
                     "surface_diagnostics": diagnostics, "sampling_diagnostics": sampling}
        if protocol == PROTOCOL_V3:
            additions["visibility_tile_size"] = 256
            additions["surface_diagnostics"] = {**diagnostics,
                "surface_record_order": "median_diopters_for_storage_only",
                "visibility_order": "deferred_to_v3_per_pixel_local_depth_compositor",
                "limitations": ["Image-space estimated-depth segmentation is not measured surface geometry.",
                    "Local nearest-visible-source depth extrapolation cannot recover hidden surfaces or all interleaved geometry.",
                    "Small-region merging and gradient-seeded watershed remain bounded-work geometry approximations."]}
    else:
        centres = np.unique(np.round(np.r_[np.linspace(float(diopters_np.min()), float(diopters_np.max()), depth_layers),
                                          np.percentile(diopters_np, [10, 25, 50, 75, 90]), focus_diopters], 6)).astype(np.float32)
    # At large dioptre values, two distinct rounded float64 knots can map to
    # the same float32 value. Remove only those unrepresentable duplicates.
    centres = np.unique(centres)
    xweights, yweights = _hats(width, tile_nodes), _hats(height, tile_nodes)
    tiles = []
    for ty in range(tile_nodes):
        for tx in range(tile_nodes):
            xs = np.flatnonzero(xweights[tx] > 0)
            ys = np.flatnonzero(yweights[ty] > 0)
            # Extremely small test frames may have an unoccupied interior node.
            if not len(xs) or not len(ys):
                continue
            tiles.append((ty, tx, max(0, int(ys[0]) - 1), min(height, int(ys[-1]) + 2),
                          max(0, int(xs[0]) - 1), min(width, int(xs[-1]) + 2)))
    return {"centres": centres, "xweights": xweights, "yweights": yweights,
            "tiles": tuple(tiles), "shape_hw": (height, width), "focus_diopters": float(focus_diopters),
            "protocol": protocol, **additions}


def _validate_plan(plan, shape):
    if not isinstance(plan, dict) or not {"centres", "xweights", "yweights", "tiles"}.issubset(plan):
        raise ValueError("A complete depth/spatial plan is required")
    height, width = shape
    centres, xweights, yweights = plan["centres"], plan["xweights"], plan["yweights"]
    if (not isinstance(centres, np.ndarray) or centres.dtype != np.float32 or centres.ndim != 1 or
            not len(centres) or not np.isfinite(centres).all() or np.any(centres < 0) or
            np.any(np.diff(centres) <= 0)):
        raise ValueError("Depth centres must be finite strictly increasing float32 diopters")
    for values, length in ((xweights, width), (yweights, height)):
        if (not isinstance(values, np.ndarray) or values.dtype != np.float32 or values.ndim != 2 or
                values.shape[1] != length or not np.isfinite(values).all() or np.any(values < 0) or
                not np.allclose(values.sum(0), 1, atol=2e-6)):
            raise ValueError("Spatial weights must be nonnegative float32 partitions of unity")
    if not plan["tiles"]:
        raise ValueError("The plan has no active spatial tiles")
    seen = set()
    for tile in plan["tiles"]:
        if not isinstance(tile, (tuple, list)) or len(tile) != 6 or any(type(v) is not int for v in tile):
            raise ValueError("Invalid spatial tile bounds")
        ty, tx, y0, y1, x0, x1 = tile
        if not (0 <= ty < yweights.shape[0] and 0 <= tx < xweights.shape[0] and
                0 <= y0 < y1 <= height and 0 <= x0 < x1 <= width) or (ty, tx) in seen:
            raise ValueError("Spatial tile bounds do not match the plan dimensions")
        seen.add((ty, tx))


def _numpy_kernel(kernel):
    if (not isinstance(kernel, np.ndarray) or kernel.dtype != np.float32 or kernel.ndim != 3 or
            kernel.shape[0] != 3 or kernel.shape[1] != kernel.shape[2] or kernel.shape[1] % 2 != 1 or
            not np.isfinite(kernel).all() or np.any(kernel < 0) or
            not np.allclose(kernel.sum((-2, -1)), 1, atol=3e-5)):
        raise ValueError("Each PSF must be finite nonnegative float32 3,K,K, odd K, with unit RGB mass")


def _numpy_layer_convolution(rgb, weighted_mask, psfs):
    radius = psfs.shape[-1] // 2
    height, width = weighted_mask.shape
    sources = np.concatenate((weighted_mask[None], np.moveaxis(rgb * weighted_mask[..., None], -1, 0)), axis=0)
    padded = np.pad(sources, ((0, 0), (radius, radius), (radius, radius)), mode="edge")
    fft_shape = (_fast_len(height + 4 * radius), _fast_len(width + 4 * radius))
    source_fft = np.fft.rfft2(padded, s=fft_shape, axes=(-2, -1))
    kernel_fft = np.fft.rfft2(psfs, s=fft_shape, axes=(-2, -1))
    alpha = np.fft.irfft2(source_fft[0][None] * kernel_fft, s=fft_shape, axes=(-2, -1))
    colour = np.fft.irfft2(source_fft[1:] * kernel_fft, s=fft_shape, axes=(-2, -1))
    start = radius * 2
    cropped = (..., slice(start, start + height), slice(start, start + width))
    return (np.maximum(np.moveaxis(colour[cropped], 0, -1), 0).astype(np.float32),
            np.maximum(np.moveaxis(alpha[cropped], 0, -1), 0).astype(np.float32))


def _stats(plan, kernels, used, coverage_min, coverage_max):
    return {"used_tile_layer_pairs": used, "depth_layers_actual": len(plan["centres"]),
            "queried_psf_count": len(kernels), "max_native_kernel_size": max(k.shape[-1] for k in kernels),
            "coverage_min": coverage_min, "coverage_max": coverage_max,
            "composition": "far_to_near_premultiplied_RGB_coverage", "kernel_origin": "common_RGB_K//2"}


def compose_numpy(rgb, diopters, quality, kernels, plan, *, quality_conservative=True):
    """Compose HWC float32 RGB using tile-major, then ascending-depth kernels."""
    if isinstance(plan, dict) and plan.get("protocol") == PROTOCOL_V3:
        from .scene_composition import compose_scene_numpy
        return compose_scene_numpy(rgb, diopters, quality, kernels, plan,
                                   quality_conservative=quality_conservative)
    if isinstance(plan, dict) and plan.get("protocol") == PROTOCOL_V2:
        return _compose_numpy_v2(rgb, diopters, quality, kernels, plan,
                                 quality_conservative=quality_conservative)
    if isinstance(plan, dict) and plan.get("protocol", PROTOCOL_V1) != PROTOCOL_V1:
        raise ValueError("Unsupported depth composition protocol")
    _diopters(diopters)
    if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.float32 or rgb.shape != (*diopters.shape, 3) or
            not np.isfinite(rgb).all() or np.any(rgb < 0) or
            not isinstance(quality, np.ndarray) or quality.dtype != np.float32 or
            quality.shape != (*diopters.shape, 1) or not np.isfinite(quality).all() or
            np.any(quality < 0) or np.any(quality > 1)):
        raise ValueError("RGB/quality must be aligned finite float32 H,W,3 / H,W,1 arrays")
    if type(quality_conservative) is not bool:
        raise ValueError("Quality policy must be boolean")
    _validate_plan(plan, diopters.shape)
    centres, xweights, yweights, tiles = (plan[k] for k in ("centres", "xweights", "yweights", "tiles"))
    if not isinstance(kernels, (list, tuple)) or len(kernels) != len(tiles) * len(centres):
        raise ValueError("PSF list must be in tile-major/depth-minor order with one kernel per condition")
    for kernel in kernels:
        _numpy_kernel(kernel)
    height, width = diopters.shape
    output_colour, output_coverage = np.zeros_like(rgb), np.zeros_like(rgb)
    used = 0
    for index, centre in enumerate(centres):
        left = np.ones_like(diopters) if index == 0 else (diopters - centres[index - 1]) / (centre - centres[index - 1])
        right = np.ones_like(diopters) if index == len(centres) - 1 else (centres[index + 1] - diopters) / (centres[index + 1] - centre)
        mask = np.clip(np.minimum(left, right), 0, 1)
        if not mask.any():
            continue
        layer_colour, layer_alpha = np.zeros_like(rgb), np.zeros_like(rgb)
        for tile_index, (ty, tx, sy0, sy1, sx0, sx1) in enumerate(tiles):
            kernel = kernels[tile_index * len(centres) + index]
            radius = kernel.shape[-1] // 2
            y0, y1 = max(0, sy0 - radius), min(height, sy1 + radius)
            x0, x1 = max(0, sx0 - radius), min(width, sx1 + radius)
            weighted = mask[y0:y1, x0:x1] * yweights[ty, y0:y1, None] * xweights[tx, None, x0:x1]
            if not weighted.any():
                continue
            colour, alpha = _numpy_layer_convolution(rgb[y0:y1, x0:x1], weighted, kernel)
            layer_colour[y0:y1, x0:x1] += colour
            layer_alpha[y0:y1, x0:x1] += alpha
            used += 1
        correction = np.maximum(layer_alpha, 1)
        layer_colour /= correction
        layer_alpha = np.clip(layer_alpha, 0, 1)
        output_colour = layer_colour + output_colour * (1 - layer_alpha)
        output_coverage = layer_alpha + output_coverage * (1 - layer_alpha)
    output = np.divide(output_colour, output_coverage, out=rgb.copy(), where=output_coverage > 1e-7)
    if quality_conservative:
        output = output * quality + rgb * (1 - quality)
    output = np.maximum(output, 0).astype(np.float32)
    if not np.isfinite(output).all():
        raise ValueError("Depth composition produced nonfinite output")
    return output, _stats(plan, kernels, used, float(output_coverage.min()), float(output_coverage.max()))


def _torch_layer_convolution(rgb, weighted_mask, psfs):
    import torch
    from torch.nn import functional as F
    radius = psfs.shape[-1] // 2
    height, width = weighted_mask.shape
    sources = torch.cat((weighted_mask[None], rgb * weighted_mask[None]), dim=0)
    padded = F.pad(sources, (radius, radius, radius, radius), mode="replicate")
    fft_shape = (_fast_len(height + 4 * radius), _fast_len(width + 4 * radius))
    # Half-precision FFT is both less stable and restricted to power-of-two
    # sizes on CUDA. Gradients still flow through these float32 casts.
    source_fft = torch.fft.rfft2(padded.float(), s=fft_shape, dim=(-2, -1))
    kernel_fft = torch.fft.rfft2(psfs.float(), s=fft_shape, dim=(-2, -1))
    alpha = torch.fft.irfft2(source_fft[:1] * kernel_fft, s=fft_shape, dim=(-2, -1))
    colour = torch.fft.irfft2(source_fft[1:] * kernel_fft, s=fft_shape, dim=(-2, -1))
    start = radius * 2
    return (colour[:, start:start + height, start:start + width].clamp_min(0),
            alpha[:, start:start + height, start:start + width].clamp_min(0))


def compose_torch(rgb, diopters, quality, kernels, plan, *, quality_conservative=True):
    """Differentiable CHW float32 composition, with the same shared NumPy plan.

    No tensor is detached on the RGB/kernel computation path. Geometry is fixed
    by the supplied depth plan; this API does not promise gradients for knot
    selection. Training should use crops and inference should use no_grad.
    """
    if isinstance(plan, dict) and plan.get("protocol") == PROTOCOL_V3:
        from .scene_composition import compose_scene_torch
        return compose_scene_torch(rgb, diopters, quality, kernels, plan,
                                   quality_conservative=quality_conservative)
    if isinstance(plan, dict) and plan.get("protocol") == PROTOCOL_V2:
        return _compose_torch_v2(rgb, diopters, quality, kernels, plan,
                                 quality_conservative=quality_conservative)
    if isinstance(plan, dict) and plan.get("protocol", PROTOCOL_V1) != PROTOCOL_V1:
        raise ValueError("Unsupported depth composition protocol")
    import torch
    if (not isinstance(rgb, torch.Tensor) or rgb.dtype != torch.float32 or rgb.ndim != 3 or rgb.shape[0] != 3 or
            not isinstance(diopters, torch.Tensor) or diopters.dtype != torch.float32 or diopters.shape != rgb.shape[1:] or
            not isinstance(quality, torch.Tensor) or quality.dtype != torch.float32 or quality.shape != (1, *rgb.shape[1:]) or
            any(v.device != rgb.device for v in (diopters, quality))):
        raise ValueError("Torch inputs must be aligned float32 3,H,W / H,W / 1,H,W on one device")
    if (not all(bool(torch.isfinite(value).all()) for value in (rgb, diopters, quality)) or
            bool((rgb < 0).any()) or bool((diopters < 0).any()) or
            bool((quality < 0).any()) or bool((quality > 1).any())):
        raise ValueError("Torch RGB/depth/quality contain invalid values")
    if type(quality_conservative) is not bool:
        raise ValueError("Quality policy must be boolean")
    height, width = diopters.shape
    _validate_plan(plan, (height, width))
    if not isinstance(kernels, (list, tuple)) or len(kernels) != len(plan["tiles"]) * len(plan["centres"]):
        raise ValueError("PSF list must contain one tile-major/depth-minor kernel per condition")
    for kernel in kernels:
        if (not isinstance(kernel, torch.Tensor) or not kernel.is_floating_point() or kernel.device != rgb.device or
                kernel.ndim != 3 or kernel.shape[0] != 3 or kernel.shape[1] != kernel.shape[2] or kernel.shape[1] % 2 != 1 or
                not bool(torch.isfinite(kernel).all()) or bool((kernel < 0).any()) or
                not torch.allclose(kernel.float().sum((-2, -1)), torch.ones(3, device=rgb.device), atol=3e-5)):
            raise ValueError("Each torch PSF must be finite nonnegative 3,K,K, odd K, with unit RGB mass")
    with torch.autocast(device_type=rgb.device.type, enabled=False):
        centres = torch.as_tensor(plan["centres"], device=rgb.device, dtype=torch.float32)
        xweights = torch.as_tensor(plan["xweights"], device=rgb.device, dtype=torch.float32)
        yweights = torch.as_tensor(plan["yweights"], device=rgb.device, dtype=torch.float32)
        output_colour, output_coverage = torch.zeros_like(rgb), torch.zeros_like(rgb)
        used = 0
        for index, centre in enumerate(centres):
            left = torch.ones_like(diopters) if index == 0 else (diopters - centres[index - 1]) / (centre - centres[index - 1])
            right = torch.ones_like(diopters) if index == len(centres) - 1 else (centres[index + 1] - diopters) / (centres[index + 1] - centre)
            mask = torch.minimum(left, right).clamp(0, 1)
            if not bool(mask.any()):
                continue
            layer_colour, layer_alpha = torch.zeros_like(rgb), torch.zeros_like(rgb)
            for tile_index, (ty, tx, sy0, sy1, sx0, sx1) in enumerate(plan["tiles"]):
                kernel = kernels[tile_index * len(centres) + index]
                radius = kernel.shape[-1] // 2
                y0, y1 = max(0, sy0 - radius), min(height, sy1 + radius)
                x0, x1 = max(0, sx0 - radius), min(width, sx1 + radius)
                weighted = mask[y0:y1, x0:x1] * yweights[ty, y0:y1, None] * xweights[tx, None, x0:x1]
                if not bool(weighted.any()):
                    continue
                colour, alpha = _torch_layer_convolution(rgb[:, y0:y1, x0:x1], weighted, kernel)
                layer_colour[:, y0:y1, x0:x1] = layer_colour[:, y0:y1, x0:x1] + colour
                layer_alpha[:, y0:y1, x0:x1] = layer_alpha[:, y0:y1, x0:x1] + alpha
                used += 1
            correction = layer_alpha.clamp_min(1)
            layer_colour = layer_colour / correction
            layer_alpha = layer_alpha.clamp(0, 1)
            output_colour = layer_colour + output_colour * (1 - layer_alpha)
            output_coverage = layer_alpha + output_coverage * (1 - layer_alpha)
        valid = output_coverage > 1e-7
        safe_coverage = torch.where(valid, output_coverage, torch.ones_like(output_coverage))
        output = torch.where(valid, output_colour / safe_coverage, rgb)
        if quality_conservative:
            output = output * quality + rgb * (1 - quality)
        output = output.clamp_min(0)
    if not bool(torch.isfinite(output).all()):
        raise ValueError("Torch depth composition produced nonfinite output")
    return output, _stats(plan, kernels, used, float(output_coverage.detach().min()), float(output_coverage.detach().max()))


def _validate_surfaces(plan, diopters):
    _validate_plan(plan, diopters.shape)
    labels, surfaces = plan.get("surface_labels"), plan.get("surfaces")
    if (not isinstance(labels, np.ndarray) or labels.dtype != np.int32 or labels.shape != diopters.shape or
            not isinstance(surfaces, (tuple, list)) or not 1 <= len(surfaces) <= 12 or
            np.any(labels < 0) or np.any(labels >= len(surfaces))):
        raise ValueError("V2 needs bounded aligned int32 surface labels and surface records")
    ids, last_depth = set(), -1.
    height, width = diopters.shape
    for surface in surfaces:
        if not isinstance(surface, dict) or not {"id", "median_diopters", "pixel_count", "bounds_yxyx"}.issubset(surface):
            raise ValueError("Incomplete surface record")
        sid, depth = surface["id"], surface["median_diopters"]
        if (type(sid) is not int or sid in ids or not 0 <= sid < len(surfaces) or
                not math.isfinite(depth) or depth < last_depth):
            raise ValueError("Surface records must be unique and ordered far to near")
        ids.add(sid); last_depth = depth
        bounds = surface["bounds_yxyx"]
        if (not isinstance(bounds, (tuple, list)) or len(bounds) != 4 or
                any(type(value) is not int for value in bounds)):
            raise ValueError("Invalid surface bounds")
        y0, y1, x0, x1 = bounds
        if not (0 <= y0 < y1 <= height and 0 <= x0 < x1 <= width):
            raise ValueError("Surface bounds lie outside the scene")
        if int(np.count_nonzero(labels[y0:y1, x0:x1] == sid)) != surface["pixel_count"]:
            raise ValueError("Surface bounds or coverage disagree with its labels")


def _surface_jobs(diopters, kernels, plan):
    """Small lists of crop coordinates; no dense layer stack is constructed."""
    height, width = diopters.shape
    centres = plan["centres"]
    max_radius = max(kernel.shape[-1] // 2 for kernel in kernels)
    for surface in plan["surfaces"]:
        sy0, sy1, sx0, sx1 = surface["bounds_yxyx"]
        values = diopters[sy0:sy1, sx0:sx1][plan["surface_labels"][sy0:sy1, sx0:sx1] == surface["id"]]
        low, high = float(values.min()), float(values.max())
        bounds = (max(0, sy0 - max_radius), min(height, sy1 + max_radius),
                  max(0, sx0 - max_radius), min(width, sx1 + max_radius))
        jobs = []
        for index, _centre in enumerate(centres):
            left = -np.inf if index == 0 else float(centres[index - 1])
            right = np.inf if index == len(centres) - 1 else float(centres[index + 1])
            if high < left or low > right:
                continue
            for tile_index, (ty, tx, ty0, ty1, tx0, tx1) in enumerate(plan["tiles"]):
                iy0, iy1, ix0, ix1 = max(sy0, ty0), min(sy1, ty1), max(sx0, tx0), min(sx1, tx1)
                if iy0 >= iy1 or ix0 >= ix1:
                    continue
                kernel_index = tile_index * len(centres) + index
                radius = kernels[kernel_index].shape[-1] // 2
                jobs.append((kernel_index, index, ty, tx,
                    max(0, iy0 - radius), min(height, iy1 + radius),
                    max(0, ix0 - radius), min(width, ix1 + radius)))
        yield surface, bounds, jobs


def _surface_weight(diopters, plan, surface, job):
    _kernel_index, index, ty, tx, y0, y1, x0, x1 = job
    d, centres = diopters[y0:y1, x0:x1], plan["centres"]
    left = np.ones_like(d) if index == 0 else (d - centres[index - 1]) / (centres[index] - centres[index - 1])
    right = np.ones_like(d) if index == len(centres) - 1 else (centres[index + 1] - d) / (centres[index + 1] - centres[index])
    weight = np.clip(np.minimum(left, right), 0, 1)
    weight *= plan["surface_labels"][y0:y1, x0:x1] == surface["id"]
    weight *= plan["yweights"][ty, y0:y1, None]
    weight *= plan["xweights"][tx, None, x0:x1]
    return weight


def _v2_stats(plan, kernels, used, coverage_min, coverage_max):
    return {**_stats(plan, kernels, used, coverage_min, coverage_max),
        "protocol": PROTOCOL_V2, "composition": "surface_additive_PSF_interpolation_then_far_to_near_coverage",
        "psf_interpolation_is_opacity": False, "surface_count": len(plan["surfaces"]),
        "surface_geometry": plan["surface_diagnostics"],
        "adaptive_sampling": plan["sampling_diagnostics"],
        "depth_gradient_used_for": "discontinuity_partition_and_smooth_geometry_sampling_importance",
        "depth_values_modified": False, "visibility_is_approximate": True,
        "scene_conditions_used": bool(plan["surface_diagnostics"].get("scene_conditions", {}).get("used")),
        "scene_condition_role": "reliable_coarse_object_geometry_guidance_before_PSF_coverage_composition",
        "scene_scores_are_physical_alpha": False}


def _compose_numpy_v2(rgb, diopters, quality, kernels, plan, *, quality_conservative):
    _diopters(diopters)
    if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.float32 or rgb.shape != (*diopters.shape, 3) or
            not np.isfinite(rgb).all() or np.any(rgb < 0) or
            not isinstance(quality, np.ndarray) or quality.dtype != np.float32 or
            quality.shape != (*diopters.shape, 1) or not np.isfinite(quality).all() or
            np.any(quality < 0) or np.any(quality > 1) or type(quality_conservative) is not bool):
        raise ValueError("V2 RGB/quality need aligned nonnegative float32 arrays and a boolean quality policy")
    _validate_surfaces(plan, diopters)
    if not isinstance(kernels, (list, tuple)) or len(kernels) != len(plan["tiles"]) * len(plan["centres"]):
        raise ValueError("PSF list must contain one tile-major/depth-minor kernel per condition")
    for kernel in kernels:
        _numpy_kernel(kernel)
    colour, coverage = np.zeros_like(rgb), np.zeros_like(rgb)
    used = 0
    for surface, (by0, by1, bx0, bx1), jobs in _surface_jobs(diopters, kernels, plan):
        surface_colour = np.zeros((by1 - by0, bx1 - bx0, 3), np.float32)
        surface_alpha = np.zeros_like(surface_colour)
        for job in jobs:
            kernel_index, _index, _ty, _tx, y0, y1, x0, x1 = job
            weight = _surface_weight(diopters, plan, surface, job)
            if not weight.any():
                continue
            emitted, alpha = _numpy_layer_convolution(rgb[y0:y1, x0:x1], weight, kernels[kernel_index])
            ys, xs = slice(y0 - by0, y1 - by0), slice(x0 - bx0, x1 - bx0)
            surface_colour[ys, xs] += emitted
            surface_alpha[ys, xs] += alpha
            used += 1
        correction = np.maximum(surface_alpha, 1)
        surface_colour /= correction
        surface_alpha = np.clip(surface_alpha, 0, 1)
        ys, xs = slice(by0, by1), slice(bx0, bx1)
        colour[ys, xs] = surface_colour + colour[ys, xs] * (1 - surface_alpha)
        coverage[ys, xs] = surface_alpha + coverage[ys, xs] * (1 - surface_alpha)
    output = np.divide(colour, coverage, out=rgb.copy(), where=coverage > 1e-7)
    if quality_conservative:
        output = output * quality + rgb * (1 - quality)
    output = np.maximum(output, 0).astype(np.float32)
    if not np.isfinite(output).all():
        raise ValueError("V2 surface composition produced nonfinite output")
    return output, _v2_stats(plan, kernels, used, float(coverage.min()), float(coverage.max()))


def _compose_torch_v2(rgb, diopters, quality, kernels, plan, *, quality_conservative):
    import torch
    if (not isinstance(rgb, torch.Tensor) or rgb.dtype != torch.float32 or rgb.ndim != 3 or rgb.shape[0] != 3 or
            not isinstance(diopters, torch.Tensor) or diopters.dtype != torch.float32 or diopters.shape != rgb.shape[1:] or
            not isinstance(quality, torch.Tensor) or quality.dtype != torch.float32 or quality.shape != (1, *rgb.shape[1:]) or
            any(value.device != rgb.device for value in (diopters, quality)) or type(quality_conservative) is not bool):
        raise ValueError("V2 Torch inputs need aligned float32 RGB/depth/quality and a boolean quality policy")
    if (not all(bool(torch.isfinite(value).all()) for value in (rgb, diopters, quality)) or
            bool((rgb < 0).any()) or bool((diopters < 0).any()) or
            bool((quality < 0).any()) or bool((quality > 1).any())):
        raise ValueError("V2 Torch arrays contain invalid values")
    fixed_depth = diopters.detach().cpu().numpy()
    _validate_surfaces(plan, fixed_depth)
    if not isinstance(kernels, (list, tuple)) or len(kernels) != len(plan["tiles"]) * len(plan["centres"]):
        raise ValueError("PSF list must contain one tile-major/depth-minor kernel per condition")
    for kernel in kernels:
        if (not isinstance(kernel, torch.Tensor) or not kernel.is_floating_point() or kernel.device != rgb.device or
                kernel.ndim != 3 or kernel.shape[0] != 3 or kernel.shape[1] != kernel.shape[2] or kernel.shape[1] % 2 != 1 or
                not bool(torch.isfinite(kernel).all()) or bool((kernel < 0).any()) or
                not torch.allclose(kernel.float().sum((-2, -1)), torch.ones(3, device=rgb.device), atol=3e-5)):
            raise ValueError("Each V2 Torch PSF needs finite nonnegative odd RGB unit-mass kernels")
    with torch.autocast(device_type=rgb.device.type, enabled=False):
        colour, coverage = torch.zeros_like(rgb), torch.zeros_like(rgb)
        used = 0
        for surface, (by0, by1, bx0, bx1), jobs in _surface_jobs(fixed_depth, kernels, plan):
            surface_colour = torch.zeros((3, by1 - by0, bx1 - bx0), device=rgb.device, dtype=torch.float32)
            surface_alpha = torch.zeros_like(surface_colour)
            for job in jobs:
                kernel_index, _index, _ty, _tx, y0, y1, x0, x1 = job
                fixed_weight = _surface_weight(fixed_depth, plan, surface, job)
                if not fixed_weight.any():
                    continue
                weight = torch.from_numpy(fixed_weight).to(rgb.device)
                emitted, alpha = _torch_layer_convolution(rgb[:, y0:y1, x0:x1], weight, kernels[kernel_index])
                ys, xs = slice(y0 - by0, y1 - by0), slice(x0 - bx0, x1 - bx0)
                surface_colour[:, ys, xs] = surface_colour[:, ys, xs] + emitted
                surface_alpha[:, ys, xs] = surface_alpha[:, ys, xs] + alpha
                used += 1
            correction = surface_alpha.clamp_min(1)
            surface_colour = surface_colour / correction
            surface_alpha = surface_alpha.clamp(0, 1)
            # Clone prior views before assigning: autograd must retain the old
            # background for the later near-surface opacity derivative.
            ys, xs = slice(by0, by1), slice(bx0, bx1)
            previous_colour, previous_coverage = colour[:, ys, xs].clone(), coverage[:, ys, xs].clone()
            colour[:, ys, xs] = surface_colour + previous_colour * (1 - surface_alpha)
            coverage[:, ys, xs] = surface_alpha + previous_coverage * (1 - surface_alpha)
        valid = coverage > 1e-7
        safe = torch.where(valid, coverage, torch.ones_like(coverage))
        output = torch.where(valid, colour / safe, rgb)
        if quality_conservative:
            output = output * quality + rgb * (1 - quality)
        output = output.clamp_min(0)
    if not bool(torch.isfinite(output).all()):
        raise ValueError("V2 Torch surface composition produced nonfinite output")
    return output, _v2_stats(plan, kernels, used, float(coverage.detach().min()), float(coverage.detach().max()))
