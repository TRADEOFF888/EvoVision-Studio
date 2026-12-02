"""Bounded, locally ordered scene-conditioned PSF composition.

Source ownership and continuous PSF interpolation precede visibility. Optical
coverage is produced by filtering a geometric source indicator with the same
PSF as colour, never by treating semantic recognition scores as opacity.

Local ordering extrapolates *visible* surface depth to a PSF-sized neighbourhood
using the nearest source. This improves on one median depth for an entire
surface, but is an image-space approximation: no hidden background, aperture
rays, translucent material, or calibrated physical alpha are reconstructed.
"""
from __future__ import annotations

import numpy as np


def _validate_numpy(rgb, d, q, kernels, plan, quality_conservative):
    from .depth_composition import _diopters, _validate_surfaces, _numpy_kernel
    _diopters(d)
    if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.float32 or rgb.shape != (*d.shape, 3)
            or not np.isfinite(rgb).all() or np.any(rgb < 0) or not isinstance(q, np.ndarray)
            or q.dtype != np.float32 or q.shape != (*d.shape, 1) or not np.isfinite(q).all()
            or np.any(q < 0) or np.any(q > 1) or type(quality_conservative) is not bool):
        raise ValueError("V3 needs aligned finite nonnegative float32 RGB/depth and unit-range quality")
    _validate_surfaces(plan, d)
    _validate_options(plan, kernels)
    for kernel in kernels:
        _numpy_kernel(kernel)


def _validate_options(plan, kernels):
    if plan.get("protocol") != "scene_psf_composition_v3":
        raise ValueError("V3 composition requires its explicit protocol")
    tile_size = plan.get("visibility_tile_size", 256)
    if type(tile_size) is not int or not 16 <= tile_size <= 512:
        raise ValueError("Visibility tile size must be an integer in 16..512")
    if not isinstance(kernels, (tuple, list)) or len(kernels) != len(plan["tiles"]) * len(plan["centres"]):
        raise ValueError("V3 needs a tile-major/depth-minor RGB PSF list")


def _local_depth(d, labels, sid, bounds, output_bounds):
    """Fixed local ordering evidence; no RGB/PSF tensors enter this function."""
    import cv2
    y0, y1, x0, x1 = bounds
    oy0, oy1, ox0, ox1 = output_bounds
    source = labels[y0:y1, x0:x1] == sid
    if not source.any():
        return None
    if source.all():
        return d[oy0:oy1, ox0:ox1].copy()
    _, nearest = cv2.distanceTransformWithLabels((~source).astype(np.uint8),
        cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    values = np.zeros(int(nearest.max()) + 1, np.float32)
    values[nearest[source]] = d[y0:y1, x0:x1][source]
    return values[nearest[oy0-y0:oy1-y0, ox0-x0:ox1-x0]]


def _tiles(d, kernels, plan):
    """Yield only small metadata; no full-image per-surface RGB stack."""
    from .depth_composition import _surface_jobs
    height, width = d.shape
    radius = max(kernel.shape[-1] // 2 for kernel in kernels)
    tile_size = plan.get("visibility_tile_size", 256)
    jobs = list(_surface_jobs(d, kernels, plan))
    for oy0 in range(0, height, tile_size):
        for ox0 in range(0, width, tile_size):
            output = (oy0, min(height, oy0 + tile_size), ox0, min(width, ox0 + tile_size))
            oy0, oy1, ox0, ox1 = output
            source_bounds = (max(0, oy0-radius), min(height, oy1+radius),
                             max(0, ox0-radius), min(width, ox1+radius))
            sy0, sy1, sx0, sx1 = source_bounds
            active = []
            for surface, (by0, by1, bx0, bx1), surface_jobs in jobs:
                if by1 <= oy0 or by0 >= oy1 or bx1 <= ox0 or bx0 >= ox1:
                    continue
                local_d = _local_depth(d, plan["surface_labels"], surface["id"], source_bounds, output)
                if local_d is None:
                    continue
                local_jobs = []
                for job in surface_jobs:
                    kernel_index, index, ty, tx, y0, y1, x0, x1 = job
                    # Each job already includes its own kernel halo. Intersect
                    # with an output tile plus the global maximum halo. Only
                    # the central output tile is retained after convolution.
                    y0, y1, x0, x1 = max(y0, sy0), min(y1, sy1), max(x0, sx0), min(x1, sx1)
                    if y1 <= oy0 or y0 >= oy1 or x1 <= ox0 or x0 >= ox1:
                        continue
                    local_jobs.append((kernel_index, index, ty, tx, y0, y1, x0, x1))
                if local_jobs:
                    active.append((surface, local_d, local_jobs))
            # Stable ties preserve deterministic plan order; ID values never
            # enter the depth arithmetic. The stack is at most 12 x tile area.
            order = np.argsort(np.stack([a[1] for a in active]), axis=0, kind="stable") if active else None
            yield output, active, order


def _crop(job, output):
    *_, y0, y1, x0, x1 = job
    oy0, oy1, ox0, ox1 = output
    a, b, c, e = max(y0, oy0), min(y1, oy1), max(x0, ox0), min(x1, ox1)
    destination = (slice(a-oy0, b-oy0), slice(c-ox0, e-ox0))
    source = (slice(a-y0, b-y0), slice(c-x0, e-x0))
    return destination, source


def _stats(plan, kernels, used, coverage_min, coverage_max, tile_count, active_max):
    from .depth_composition import _v2_stats
    return {**_v2_stats(plan, kernels, used, coverage_min, coverage_max),
        "protocol": "scene_psf_composition_v3",
        "composition": "within_surface_continuous_PSF_then_local_depth_ordered_coverage",
        "visibility_order": "per_pixel_nearest_visible_source_depth_far_to_near",
        "visibility_depth_is_fixed_geometry": True,
        "visibility_tile_size": plan.get("visibility_tile_size", 256),
        "visibility_tile_count": tile_count, "max_tile_surface_count": active_max,
        "full_frame_surface_colour_stack_allocated": False,
        "source_ownership": "disjoint_geometric_surface_partition_exactly_once",
        "source_weights_partition_unity": True,
        "psf_and_spatial_interpolation": "nonnegative_partition_of_unity",
        "semantic_membership_applied_as_opacity": False,
        "original_silhouette_post_clip": False,
        "local_depth_extrapolation": "nearest_visible_source_within_PSF_halo",
        "hidden_background_reconstructed": False,
        "aperture_ray_visibility": False,
        "physical_alpha_recovered": False,
        "coverage_normalization_is_energy_conservation_proof": False,
        "scene_condition_role": "source_geometry_and_local_visibility_before_and_after_PSF",
        "limitations": ["Local visible-depth extension approximates hidden geometry; ordering can still be wrong at complex crossings.",
            "Filtered geometric coverage is an image-space visibility approximation, not measured physical transparency.",
            "Where occluded background is absent, coverage normalization can retain overly sharp foreground detail inside a defocused silhouette.",
            "Surface-budget merging and imperfect input depth or segmentation can retain edge artifacts."]}


def compose_scene_numpy(rgb, diopters, quality, kernels, plan, *, quality_conservative=True):
    from .depth_composition import _surface_weight, _numpy_layer_convolution
    _validate_numpy(rgb, diopters, quality, kernels, plan, quality_conservative)
    output = np.empty_like(rgb)
    used = tile_count = active_max = 0
    coverage_min, coverage_max = float("inf"), 0.
    for bounds, active, order in _tiles(diopters, kernels, plan):
        y0, y1, x0, x1 = bounds
        height, width = y1-y0, x1-x0
        colours, alphas = [], []
        for surface, _local_d, jobs in active:
            colour = np.zeros((height, width, 3), np.float32)
            alpha = np.zeros_like(colour)
            for job in jobs:
                weight = _surface_weight(diopters, plan, surface, job)
                if not weight.any():
                    continue
                *_, sy0, sy1, sx0, sx1 = job
                emitted, coverage = _numpy_layer_convolution(rgb[sy0:sy1, sx0:sx1], weight, kernels[job[0]])
                dst, src = _crop(job, bounds)
                colour[dst] += emitted[src]
                alpha[dst] += coverage[src]
                used += 1
            colours.append(colour / np.maximum(alpha, 1))
            alphas.append(np.clip(alpha, 0, 1))
        combined, coverage = np.zeros((height, width, 3), np.float32), np.zeros((height, width, 3), np.float32)
        if active:
            colour_stack, alpha_stack = np.stack(colours), np.stack(alphas)
            yy, xx = np.indices((height, width))
            for level in range(len(active)):
                colour, alpha = colour_stack[order[level], yy, xx], alpha_stack[order[level], yy, xx]
                combined = colour + combined * (1-alpha)
                coverage = alpha + coverage * (1-alpha)
        source = rgb[y0:y1, x0:x1]
        tile = np.divide(combined, coverage, out=source.copy(), where=coverage > 1e-7)
        if quality_conservative:
            q = quality[y0:y1, x0:x1]
            tile = tile*q + source*(1-q)
        output[y0:y1, x0:x1] = np.maximum(tile, 0)
        tile_count += 1
        active_max = max(active_max, len(active))
        coverage_min, coverage_max = min(coverage_min, float(coverage.min())), max(coverage_max, float(coverage.max()))
    if not np.isfinite(output).all():
        raise ValueError("V3 scene composition produced nonfinite output")
    return output, _stats(plan, kernels, used, coverage_min, coverage_max, tile_count, active_max)


def compose_scene_torch(rgb, diopters, quality, kernels, plan, *, quality_conservative=True):
    import torch
    from .depth_composition import _diopters, _validate_surfaces, _surface_weight, _torch_layer_convolution
    if (not isinstance(rgb, torch.Tensor) or rgb.dtype != torch.float32 or rgb.ndim != 3 or rgb.shape[0] != 3
            or not isinstance(diopters, torch.Tensor) or diopters.dtype != torch.float32 or diopters.shape != rgb.shape[1:]
            or not isinstance(quality, torch.Tensor) or quality.dtype != torch.float32 or quality.shape != (1, *rgb.shape[1:])
            or any(v.device != rgb.device for v in (diopters, quality)) or type(quality_conservative) is not bool):
        raise ValueError("V3 torch inputs need aligned float32 RGB/depth/quality on one device")
    if (not all(bool(torch.isfinite(v).all()) for v in (rgb, diopters, quality)) or bool((rgb < 0).any())
            or bool((diopters < 0).any()) or bool((quality < 0).any()) or bool((quality > 1).any())):
        raise ValueError("V3 torch inputs contain invalid values")
    d = diopters.detach().cpu().numpy()
    _diopters(d)
    _validate_surfaces(plan, d)
    _validate_options(plan, kernels)
    for kernel in kernels:
        if (not isinstance(kernel, torch.Tensor) or not kernel.is_floating_point() or kernel.device != rgb.device
                or kernel.ndim != 3 or kernel.shape[0] != 3 or kernel.shape[1] != kernel.shape[2]
                or kernel.shape[-1] % 2 != 1 or not bool(torch.isfinite(kernel).all())
                or bool((kernel < 0).any()) or not torch.allclose(kernel.float().sum((-2, -1)),
                    torch.ones(3, device=rgb.device), atol=3e-5)):
            raise ValueError("V3 torch PSFs need finite nonnegative unit-mass RGB odd kernels")
    output_rows, current_row, last_y = [], [], None
    used = tile_count = active_max = 0
    coverage_min, coverage_max = float("inf"), 0.
    with torch.autocast(device_type=rgb.device.type, enabled=False):
        for bounds, active, order in _tiles(d, kernels, plan):
            y0, y1, x0, x1 = bounds
            if last_y is not None and y0 != last_y:
                output_rows.append(torch.cat(current_row, dim=2)); current_row = []
            last_y = y0
            colours, alphas = [], []
            for surface, _local_d, jobs in active:
                colour = torch.zeros((3, y1-y0, x1-x0), dtype=torch.float32, device=rgb.device)
                alpha = torch.zeros_like(colour)
                for job in jobs:
                    weight_np = _surface_weight(d, plan, surface, job)
                    if not weight_np.any():
                        continue
                    weight = torch.as_tensor(weight_np, device=rgb.device)
                    *_, sy0, sy1, sx0, sx1 = job
                    emitted, coverage = _torch_layer_convolution(rgb[:, sy0:sy1, sx0:sx1], weight, kernels[job[0]])
                    dst, src = _crop(job, bounds)
                    # Out-of-place addition through pad avoids a graph carrying
                    # mutable views that later compositing could invalidate.
                    from torch.nn import functional as F
                    patch_colour, patch_alpha = emitted[(slice(None), *src)], coverage[(slice(None), *src)]
                    dy, dx = dst
                    padding = (dx.start, x1-x0-dx.stop, dy.start, y1-y0-dy.stop)
                    colour = colour + F.pad(patch_colour, padding)
                    alpha = alpha + F.pad(patch_alpha, padding)
                    used += 1
                colours.append(colour / alpha.clamp_min(1))
                alphas.append(alpha.clamp(0, 1))
            combined = torch.zeros((3, y1-y0, x1-x0), dtype=torch.float32, device=rgb.device)
            coverage = torch.zeros_like(combined)
            if active:
                colour_stack, alpha_stack = torch.stack(colours), torch.stack(alphas)
                order_t = torch.as_tensor(order, dtype=torch.long, device=rgb.device)
                for level in range(len(active)):
                    index = order_t[level][None, None].expand(1, 3, y1-y0, x1-x0)
                    colour = torch.gather(colour_stack, 0, index)[0]
                    alpha = torch.gather(alpha_stack, 0, index)[0]
                    combined = colour + combined*(1-alpha)
                    coverage = alpha + coverage*(1-alpha)
            source = rgb[:, y0:y1, x0:x1]
            valid = coverage > 1e-7
            tile = torch.where(valid, combined / torch.where(valid, coverage, torch.ones_like(coverage)), source)
            if quality_conservative:
                q = quality[:, y0:y1, x0:x1]
                tile = tile*q + source*(1-q)
            current_row.append(tile.clamp_min(0))
            tile_count += 1
            active_max = max(active_max, len(active))
            coverage_min = min(coverage_min, float(coverage.detach().min()))
            coverage_max = max(coverage_max, float(coverage.detach().max()))
        output_rows.append(torch.cat(current_row, dim=2))
        output = torch.cat(output_rows, dim=1)
    if not bool(torch.isfinite(output).all()):
        raise ValueError("V3 torch scene composition produced nonfinite output")
    return output, _stats(plan, kernels, used, coverage_min, coverage_max, tile_count, active_max)
