"""CPU implementation of the two production RGB-guided depth medians.

Tiles carry a reliability halo so both passes can reuse the same color affinities
and neighbor order without retaining a full-image 49-channel buffer.
"""
from concurrent.futures import ThreadPoolExecutor
import os

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def _windows(plane, top, bottom, left, right, radius):
    size = radius * 2 + 1
    patch = plane[top:bottom + 2*radius, left:right + 2*radius]
    return sliding_window_view(patch, (size, size))


def _median(values, weights):
    # The reference sums an axis strided across the tile in neighborhood order.
    # A contiguous np.sum would select a different pairwise reduction.
    cumulative = np.cumsum(weights, axis=-1)
    total = cumulative[..., -1]
    at = np.argmax(cumulative >= total[..., None] * .5, axis=-1)
    return np.take_along_axis(values, at[..., None], axis=-1)[..., 0], total


def prepare_repaired_depth(rgb, depth, rule=None, *, workers=None):
    """Return reliability, repaired camera-Z, and their production metadata."""
    from minimal_input import RULE

    rule = {**RULE, **(rule or {})}
    rgb = np.asarray(rgb, dtype=np.float32)
    depth = np.asarray(depth, dtype=np.float32)
    if depth.ndim != 2 or min(depth.shape) < 2 or rgb.shape != (*depth.shape, 3):
        raise ValueError("Expected aligned H x W x 3 RGB and H x W camera-Z")
    if not np.isfinite(depth).all() or depth.min() <= 0:
        raise ValueError("Depth must be positive finite camera-Z metres")
    if not np.isfinite(rgb).all() or rgb.min() < 0 or rgb.max() > 1:
        raise ValueError("Linear RGB must lie in [0,1]")
    radius = int(rule["radius_px"])
    if radius < 0 or min(rule["linear_RGB_sigma_per_channel"], rule["spatial_sigma_px"], rule["log_distance_sigma"]) <= 0:
        raise ValueError("Invalid weighted median rule")
    if radius > 4:
        from minimal_input import estimate_reliability, pack, resolve_depth
        weight, rel = estimate_reliability(rgb, depth, rule)
        used, repair = resolve_depth(pack(rgb, depth, weight), rule)
        return weight, used, rel, repair

    height, width = depth.shape
    log_depth = np.log(depth)
    padded_log = np.pad(log_depth, radius, mode="edge")
    channels = [np.pad(np.ascontiguousarray(rgb[..., i]), radius, mode="edge") for i in range(3)]
    grid = np.arange(-radius, radius+1)
    spatial = (grid[:, None]**2 + grid[None, :]**2) / (2*rule["spatial_sigma_px"]**2)
    spatial = np.asarray(spatial, dtype=np.float32)
    color_denom = 6*rule["linear_RGB_sigma_per_channel"]**2
    weight = np.empty_like(depth)
    used = depth.copy()

    def compute(tile):
        y0, y1, x0, x1 = tile
        top, bottom = max(0, y0-radius), min(height, y1+radius)
        left, right = max(0, x0-radius), min(width, x1+radius)
        wh = (bottom-top, right-left)
        dy, dx = slice(y0-top, y1-top), slice(x0-left, x1-left)
        def squared_difference(plane):
            center = plane[top+radius:bottom+radius, left+radius:right+radius]
            return np.square(_windows(plane, top, bottom, left, right, radius) - center[..., None, None])
        affinity = squared_difference(channels[0])
        for channel in channels[1:]:
            affinity += squared_difference(channel)
        np.negative(affinity, out=affinity)
        affinity /= color_denom
        affinity -= spatial
        np.exp(affinity, out=affinity)
        affinity = affinity.reshape(*wh, -1)
        values = _windows(padded_log, top, bottom, left, right, radius).reshape(*wh, -1)
        order = np.argsort(values, axis=-1)
        values = np.take_along_axis(values, order, axis=-1)
        sorted_w = np.take_along_axis(affinity, order, axis=-1)
        first, _ = _median(values, sorted_w)
        original_log = log_depth[top:bottom, left:right]
        rel = np.exp(-.5*((original_log-first)/rule["log_distance_sigma"])**2)
        local_w = rel[dy,dx]
        weight[y0:y1,x0:x1] = local_w
        uncertain = local_w != 1
        if not np.any(uncertain):
            return 0
        extension = ((max(0,radius-y0), max(0,y1+radius-height)),
                     (max(0,radius-x0), max(0,x1+radius-width)))
        if any(a or b for a,b in extension):
            rel = np.pad(rel, extension, mode="edge")
        neighbor_w = sliding_window_view(rel, spatial.shape)[uncertain]
        neighbor_w = neighbor_w.reshape(len(neighbor_w), -1)
        neighbor_w = np.take_along_axis(neighbor_w, order[dy,dx][uncertain], axis=-1)
        neighbor_w *= sorted_w[dy,dx][uncertain]
        second, total = _median(values[dy,dx][uncertain], neighbor_w)
        ok = total > np.finfo(np.float32).tiny
        w = local_w[uncertain]
        z = original_log[dy,dx][uncertain]
        mixed = np.exp(w*z + (1-w)*second)
        block = used[y0:y1,x0:x1]
        block[uncertain] = np.where(ok, mixed, block[uncertain])
        return int(np.count_nonzero(~ok))

    block_height, block_width = 64, 192
    tiles = [(y,min(y+block_height,height),x,min(x+block_width,width))
             for y in range(0,height,block_height) for x in range(0,width,block_width)]
    n_workers = min(len(tiles), workers if workers is not None else min(os.cpu_count() or 1, 6))
    if n_workers == 1:
        unsupported = sum(map(compute, tiles))
    else:
        with ThreadPoolExecutor(max_workers=n_workers, thread_name_prefix="depth-repair") as pool:
            unsupported = sum(pool.map(compute, tiles))
    rel_meta = {"rule":rule, "depth_model_confidence_available":False, "calibrated_probability":False,
                "semantic_mask_used":False, "no_penalty_for_depth_gradient_alone":True,
                "limitation":"A coherent but wrong depth surface may receive high weight. Valid thin structures with similar RGB may also be marked uncertain."}
    repair = {"all_one_weight_exact_identity": bool(np.all(weight == 1)),
              "unsupported_pixels":unsupported, "RGB_changed":False}
    if not repair["all_one_weight_exact_identity"]:
        repair.update(unsupported_rule="keep original input depth; no invented distance", colour_alpha_used=False,
                      depth_ordering_used=False, depth_repair="D = exp(W*log(D_original) + (1-W)*RGB-affinity reliable-neighbour median(logD))",
                      metric_units_retained=True, per_image_depth_normalization=False)
    return weight, used, rel_meta, repair
