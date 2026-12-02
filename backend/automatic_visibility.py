"""Refine V2 visibility ownership using global, focus-independent geometry.

Depth, PSF interpolation knots, source RGB, and lens profiles remain owned by
the existing renderer. This module runs before the existing far-to-near
coverage integration and applies the same rule to every photograph.
"""
from collections import OrderedDict
from functools import wraps
import hashlib
from threading import RLock
from time import perf_counter

import cv2
import numpy as np


VERSION = "global-depth-visibility-1"
_cache = OrderedDict()
_cache_lock = RLock()


def clear_cache():
    with _cache_lock:
        _cache.clear()


def _partition(diopters):
    """Find separated depth populations on the full frame, then propagate seeds.

    Extreme predicted depths can consume a whole linear histogram. Quantiles
    only condition this diagnostic watershed; optical distances are untouched.
    """
    from m2.depth_surfaces import _multimodal_watershed

    stride = max(1, int(np.ceil(max(diopters.shape) / 640)))
    sample = diopters[::stride, ::stride]
    low, high = np.quantile(sample, (.005, .995))
    if high <= low * 1.08 + 1e-8:
        return None, {}, None
    bounded = np.clip(diopters, low, high).astype(np.float32, copy=False)
    # A smooth receding surface may span a very wide range, but has little
    # short-range depth separation. Depth texture alone must not make a layer.
    window = np.ones((9, 9), np.uint8)
    near = cv2.dilate(bounded, window)
    far = cv2.erode(bounded, window)
    steep = (near - far) > np.maximum(.17 * near, .06 * (high - low))
    bands, info = _multimodal_watershed(bounded, steep)
    if bands is None:
        return None, info, None
    seeds = info["watershed_seed_diopters"]
    if seeds[1] < 1.30 * seeds[0]:
        return None, info, None
    return bands, info, steep


def _split_sources(labels, bands, steep, count):
    """Require a supported near/far crossing *inside* the same old surface."""
    codes = 2 * labels + bands
    areas = np.bincount(codes.ravel(), minlength=2*count).reshape(-1, 2)
    contacts = np.zeros(count, np.int64)
    for a, b in ((np.s_[:, :-1], np.s_[:, 1:]), (np.s_[:-1, :], np.s_[1:, :])):
        cross = (bands[a] != bands[b]) & (labels[a] == labels[b]) & (steep[a] | steep[b])
        contacts += np.bincount(labels[a][cross], minlength=count)
    minimum = np.maximum(16, np.ceil(.005 * areas.sum(axis=1)))
    split = ((areas.min(axis=1) >= minimum)
             & (contacts >= np.maximum(6, .10 * np.sqrt(areas.sum(axis=1)))))
    return codes, split, contacts


def _bounded_groups(diopters, bands, codes, split):
    """Preserve sub-surfaces already present; respect V2's twelve-owner limit.

    When the original budget is fully occupied, coalesce only owners on the
    same side of the newly established occlusion, preferring small owners of
    similar optical distance. Never coalesce the two sides of the split.
    """
    lookup = np.arange(2 * len(split), dtype=np.int32)
    lookup[1::2][~split] = lookup[::2][~split]
    grouped = lookup[codes]
    counts = np.bincount(grouped.ravel(), minlength=lookup.size)
    sums = np.bincount(grouped.ravel(), weights=diopters.ravel(), minlength=lookup.size)
    near_count = np.bincount(grouped.ravel(), weights=bands.ravel(), minlength=lookup.size)
    means = sums / np.maximum(counts, 1)
    side = near_count > .5 * counts
    merged = []
    while np.count_nonzero(counts) > 12:
        active = np.flatnonzero(counts)
        options = []
        for i in active:
            for j in active[active < i]:
                if side[i] != side[j]:
                    continue
                small, big = (int(i), int(j)) if counts[i] < counts[j] else (int(j), int(i))
                relative_gap = abs(means[i] - means[j]) / max(means[i], means[j], 1e-6)
                options.append((float(counts[small] * (.03 + relative_gap)), small, big))
        _, small, big = min(options)
        merged.append([small, big])
        lookup[lookup == small] = big
        counts[big] += counts[small]
        sums[big] += sums[small]
        means[big] = sums[big] / counts[big]
        counts[small] = 0
    unique = np.flatnonzero(counts)
    ids = np.searchsorted(unique, lookup)
    return ids[codes].astype(np.int32), len(unique), merged


def _records(labels, diopters, count):
    records = []
    for sid in range(count):
        selected = labels == sid
        # boundingRect returns x,y,w,h in the original grid.
        x, y, w, h = cv2.boundingRect(selected.astype(np.uint8))
        values = diopters[y:y+h, x:x+w][selected[y:y+h, x:x+w]]
        records.append({"id": sid, "median_diopters": float(np.median(values)),
                        "pixel_count": int(values.size), "bounds_yxyx": (y, y+h, x, x+w),
                        "min_diopters": float(values.min()), "max_diopters": float(values.max())})
    return tuple(sorted(records, key=lambda row: (row["median_diopters"], row["id"])))


def _build(diopters, plan):
    labels, records = plan["surface_labels"], plan["surfaces"]
    info = {"version": VERSION, "input_surfaces": len(records),
            "output_surfaces": len(records), "splits": [], "merges": []}
    if plan["surface_diagnostics"].get("watershed_used"):
        info["reason"] = "existing_frame_wide_near_far_partition"
        return labels, records, info
    bands, partition, steep = _partition(diopters)
    if bands is None:
        info["reason"] = "no_supported_frame_wide_depth_modes"
        return labels, records, info
    info["watershed"] = partition
    codes, split, contacts = _split_sources(labels, bands, steep, len(records))
    if not np.any(split):
        info["reason"] = "existing_owners_separate_supported_boundaries"
        return labels, records, info
    labels, count, merges = _bounded_groups(diopters, bands, codes, split)
    info.update(output_surfaces=count, splits=np.flatnonzero(split).tolist(),
                supported_crossings=contacts[split].tolist(), merges=merges,
                reason="split_mixed_visibility_owners")
    return labels, _records(labels, diopters, count), info


def wrap_plan(original):
    if getattr(original, "_automatic_visibility", False):
        return original

    @wraps(original)
    def build(diopters, *args, **kwargs):
        plan = original(diopters, *args, **kwargs)
        if (plan.get("protocol") != "depth_psf_composition_v2"
                or kwargs.get("scene_conditions") is not None):
            return plan
        started = perf_counter()
        digest = hashlib.blake2b(memoryview(np.ascontiguousarray(diopters)), digest_size=16).digest()
        key = (diopters.shape, digest)
        with _cache_lock:
            value = _cache.get(key)
            hit = value is not None
            if hit:
                _cache.move_to_end(key)
        if value is None:
            value = _build(diopters, plan)
            with _cache_lock:
                _cache[key] = value
                _cache.move_to_end(key)
                while len(_cache) > 2:
                    _cache.popitem(last=False)
        labels, records, info = value
        result = dict(info, cache_hit=hit, geometry_seconds=perf_counter()-started)
        diagnostics = dict(plan["surface_diagnostics"], surface_count=len(records),
                           automatic_visibility=result)
        return dict(plan, surface_labels=labels, surfaces=records, surface_diagnostics=diagnostics)

    build._automatic_visibility = True
    return build


def install(surface_module):
    surface_module.build_depth_plan = wrap_plan(surface_module.build_depth_plan)
