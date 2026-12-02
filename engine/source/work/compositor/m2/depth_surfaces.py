"""Fixed geometry plans for continuous-PSF interpolation and surface visibility.

The labels are a conservative image-space heuristic, not reconstructed meshes.
They prevent ordinary smooth depth changes from being treated as translucent
occluding layers. Disconnected small regions may be merged to bound work; the
plan reports that fallback explicitly. No depth values are blurred or replaced.
"""
from __future__ import annotations

import numpy as np


def prepare_scene_condition_arrays(scene_conditions, expected_hw, *, size_wh=None,
                                   metric_depth=None, rotate_clockwise=False):
    """Align one compact semantic tuple without averaging class identities.

    RGB and metric depth can be area-reduced by the caller. The complete
    primary/secondary ID+weight tuple uses the same nearest-neighbor sample,
    so unknown and object weights never become attached to different classes.
    This helper does not apply metric calibration or edit a source bundle.
    """
    if scene_conditions is None:
        return None
    if not isinstance(scene_conditions, dict) or "instance_id" not in scene_conditions:
        raise ValueError("Scene conditions must contain aligned coarse instance IDs")
    import cv2
    from m1.metric_depth import validate_metric_depth
    expected_hw = tuple(expected_hw)
    size = tuple(size_wh) if size_wh is not None else expected_hw[::-1]
    if len(size) != 2 or any(type(x) is not int or x < 2 for x in size):
        raise ValueError("Scene resize needs positive integer image dimensions")
    names = ("instance_id", "secondary_instance_id", "membership_weight", "secondary_membership_weight",
             "unknown_weight", "residual_membership_weight", "coverage_estimate", "coverage", "boundary_strength")
    result = {}
    for name in names:
        if name not in scene_conditions:
            continue
        value = np.asarray(scene_conditions[name])
        if value.shape not in (expected_hw, (*expected_hw, 1)):
            raise ValueError("Scene conditions must align with M1 RGB before resolution selection")
        if name in ("instance_id", "secondary_instance_id"):
            if value.dtype.kind not in "ui" or np.any(value < 0) or np.any(value > 65534):
                raise ValueError("Scene instance IDs must be bounded integers before resampling")
            value = value.astype(np.uint16, copy=False)
        elif value.dtype != np.float32 or not np.isfinite(value).all() or np.any(value < 0) or np.any(value > 1):
            raise ValueError("Scene membership evidence must be finite float32 before resampling")
        if value.shape[:2] != size[::-1]:
            value = cv2.resize(value, size, interpolation=cv2.INTER_NEAREST)
        if rotate_clockwise:
            value = np.rot90(value, k=-1).copy()
        result[name] = value
    if metric_depth is not None and "depth_m" in scene_conditions:
        declared = validate_metric_depth(np.asarray(scene_conditions["depth_m"]), expected_hw)
        reference = validate_metric_depth(np.asarray(metric_depth), expected_hw)
        if not np.allclose(declared, reference, rtol=3e-6, atol=1e-7):
            raise ValueError("Scene condition metres differ from the depth supplied to the lens")
    return result


def _scene_guidance(scene_conditions, diopters):
    """Validate coarse object evidence without interpreting scores as opacity.

    The compact ABI ranks all classes including unknown ID 0. Unknown weight
    is diagnostic and must not be added to the top-two partition a second time.
    """
    if scene_conditions is None:
        return None
    if not isinstance(scene_conditions, dict) or "instance_id" not in scene_conditions:
        raise ValueError("Scene conditions need aligned coarse instance IDs")
    shape = diopters.shape

    def array(name, *, ids=False, default=None):
        value = scene_conditions.get(name, default)
        if value is None:
            return None
        value = np.asarray(value)
        if value.shape == (*shape, 1):
            value = value[..., 0]
        if value.shape != shape:
            raise ValueError("Scene condition arrays must match the lens image dimensions")
        if ids:
            if value.dtype.kind not in "ui" or np.any(value < 0) or np.any(value > 65534):
                raise ValueError("Scene instance IDs must be nonnegative bounded integers")
            return value.astype(np.int32, copy=False)
        if value.dtype != np.float32 or not np.isfinite(value).all() or np.any(value < 0) or np.any(value > 1):
            raise ValueError("Scene membership evidence must be finite float32 in [0,1]")
        return value

    ids = array("instance_id", ids=True)
    second = array("secondary_instance_id", ids=True, default=np.zeros(shape, np.uint16))
    primary = array("membership_weight", default=(ids > 0).astype(np.float32))
    secondary = array("secondary_membership_weight", default=np.zeros(shape, np.float32))
    residual = array("residual_membership_weight")
    unknown = array("unknown_weight")
    coverage = array("coverage_estimate", default=scene_conditions.get("coverage"))
    boundary = array("boundary_strength")
    if np.any(primary + secondary > 1 + 3e-5):
        raise ValueError("Scene top-two membership weights exceed one")
    if residual is not None and not np.allclose(primary + secondary + residual, 1, atol=3e-5):
        raise ValueError("Scene top-two plus residual membership must sum to one")
    if np.any((ids == second) & (secondary > 1e-6)):
        raise ValueError("Scene top-two candidates cannot repeat the same class")
    reliable = (ids > 0) & (primary >= .6) & (primary - secondary >= .15)
    owners = np.where(reliable, ids, 0).astype(np.int32)
    rows = []
    minimum = max(4, min(256, diopters.size // 10000))
    for oid in np.unique(owners):
        if oid == 0:
            continue
        selected = owners == oid
        if int(selected.sum()) < minimum:
            owners[selected] = 0
            continue
        rows.append({"instance_id": int(oid), "pixel_count": int(selected.sum()),
                     "median_diopters": float(np.median(diopters[selected]))})
    return {"ids": ids, "owners": owners, "instances": rows,
            "diagnostics": {"input_present": True, "used": bool(rows),
                "instance_count": len(rows), "reliable_pixel_count": int(np.count_nonzero(owners)),
                "fallback_pixel_count": int(np.count_nonzero(owners == 0)),
                "fallback_reason": "none" if rows else "no_reliable_coarse_instance_core",
                "membership_threshold": .6, "membership_margin": .15,
                "membership_used_as": "geometry_evidence_not_physical_alpha",
                "unknown_weight_double_counted": False,
                "coverage_evidence_present": coverage is not None,
                "boundary_evidence_present": boundary is not None,
                "unknown_diagnostic_present": unknown is not None}}


def _scene_jump_edges(d, gx, gy, guidance, floor):
    """Add a boundary only when object evidence and depth evidence agree.

    Different names on one flat/sloping plane do not create occlusion layers.
    Smooth variation within one object and depth jumps within it remain intact.
    """
    import cv2
    owners = guidance["owners"]
    dx, dy = np.abs(np.diff(d, axis=1)), np.abs(np.diff(d, axis=0))
    same_x = (owners[:, :-1] == owners[:, 1:]) & (owners[:, :-1] > 0)
    same_y = (owners[:-1] == owners[1:]) & (owners[:-1] > 0)
    # Estimate ordinary within-object slope over a wider neighborhood. This is
    # a comparison threshold only; no supplied depth is smoothed or replaced.
    def interior_slope(values, same, pad):
        numerator = np.pad(values * same, pad, mode="edge")
        denominator = np.pad(same.astype(np.float32), pad, mode="edge")
        numerator = cv2.boxFilter(numerator, -1, (31, 31), normalize=True)
        denominator = cv2.boxFilter(denominator, -1, (31, 31), normalize=True)
        result = numerator / np.maximum(denominator, 1e-6)
        return result[:, :-1] if pad[1][1] else result[:-1]
    sx = interior_slope(dx, same_x, ((0, 0), (0, 1)))
    sy = interior_slope(dy, same_y, ((0, 1), (0, 0)))
    median = {r["instance_id"]: r["median_diopters"] for r in guidance["instances"]}
    candidates_x = (owners[:, :-1] != owners[:, 1:]) & (owners[:, :-1] > 0) & (owners[:, 1:] > 0)
    candidates_y = (owners[:-1] != owners[1:]) & (owners[:-1] > 0) & (owners[1:] > 0)
    median_map = np.zeros_like(d)
    for oid, value in median.items():
        median_map[owners == oid] = value
    separated_x = np.abs(np.diff(median_map, axis=1)) > np.maximum(.02 * np.maximum(d[:, :-1], d[:, 1:]), floor)
    separated_y = np.abs(np.diff(median_map, axis=0)) > np.maximum(.02 * np.maximum(d[:-1], d[1:]), floor)
    significant_x = dx > np.maximum(.005 * np.maximum(d[:, :-1], d[:, 1:]), 1.25 * sx + floor)
    significant_y = dy > np.maximum(.005 * np.maximum(d[:-1], d[1:]), 1.25 * sy + floor)
    return candidates_x & separated_x & significant_x, candidates_y & separated_y & significant_y


def _multimodal_watershed(d, discontinuity):
    """Complete an open estimated silhouette only with two reliable depth modes.

    Depth is used as a fixed watershed cost, never modified. A mere sloping
    plane has no histogram valley with two substantial modes and is rejected.
    """
    import cv2
    if np.count_nonzero(discontinuity) < max(d.shape):
        return None, {"watershed_used": False, "watershed_reason": "insufficient_discontinuity_support"}
    low, high = float(d.min()), float(d.max())
    if high <= low:
        return None, {"watershed_used": False, "watershed_reason": "constant_depth"}
    hist, edges = np.histogram(d, bins=128, range=(low, high))
    smooth = cv2.GaussianBlur(hist.astype(np.float32)[None], (13, 1), 2)[0]
    mass = np.cumsum(hist) / d.size
    best = None
    for index in range(6, 122):
        if mass[index] < .05 or mass[index] > .95:
            continue
        left = int(np.argmax(smooth[:index - 3]))
        right = index + 4 + int(np.argmax(smooth[index + 4:]))
        if right - left < 16:
            continue
        prominence = min(float(smooth[left]), float(smooth[right])) / max(float(smooth[index]), d.size * 1e-6)
        if prominence < 2. or min(smooth[left], smooth[right]) < d.size * .001:
            continue
        score = prominence * (right - left) * min(float(mass[index]), 1 - float(mass[index]))
        if best is None or score > best[0]:
            best = (score, left, index, right, prominence)
    if best is None:
        return None, {"watershed_used": False, "watershed_reason": "no_reliable_bimodal_depth_valley"}
    _, left, valley, right, prominence = best
    centres = (edges[:-1] + edges[1:]) * .5
    far_seed = float(centres[left] + .35 * (centres[valley] - centres[left]))
    near_seed = float(centres[right] - .35 * (centres[right] - centres[valley]))
    markers = np.zeros(d.shape, np.int32)
    markers[d <= far_seed] = 1
    markers[d >= near_seed] = 2
    if min(np.count_nonzero(markers == 1), np.count_nonzero(markers == 2)) < d.size * .03:
        return None, {"watershed_used": False, "watershed_reason": "insufficient_reliable_seed_area"}
    feature = np.round(np.clip((d - low) / (high - low), 0, 1) * 255).astype(np.uint8)
    # Watershed uses local differences of fixed depth features to place the
    # transition. Seeds belong to reliable near/far interiors, not depth bins
    # used indiscriminately as multiple translucent surfaces.
    result = cv2.watershed(np.repeat(feature[..., None], 3, axis=2), markers)
    boundary = result <= 0
    result[boundary] = np.where(d[boundary] <= centres[valley], 1, 2)
    return result.astype(np.int32) - 1, {"watershed_used": True,
        "watershed_reason": "open_gradient_boundary_with_reliable_near_far_modes",
        "watershed_seed_diopters": [far_seed, near_seed],
        "watershed_valley_diopters": float(centres[valley]),
        "watershed_mode_prominence_ratio": float(prominence),
        "watershed_boundary_fill_pixels": int(boundary.sum()),
        "watershed_boundary_fill": "nearest_side_of_detected_depth_valley"}


def _soft_scene_jump_edges(d, gx, gy, guidance, scene_conditions, floor):
    """Use top-two membership margins as geometric evidence, never opacity.

    Reliable interiors establish object distance modes. At uncertain edges a
    weaker known candidate may extend that evidence, but an actual depth jump
    and separated interior distances are still required. Arbitrary ID values
    do not enter arithmetic, and unknown memberships emit no extra source light.
    """
    def scalar(name, default):
        value = np.asarray(scene_conditions.get(name, default))
        return value[..., 0] if value.ndim == 3 else value
    ids = guidance["ids"]
    second = scalar("secondary_instance_id", np.zeros(d.shape, np.uint16))
    first_score = scalar("membership_weight", (ids > 0).astype(np.float32)) * (ids > 0)
    second_score = scalar("secondary_membership_weight", np.zeros(d.shape, np.float32)) * (second > 0)
    take_second = second_score > first_score
    selected = np.where(take_second, second, ids).astype(np.int32)
    margin = np.abs(first_score - second_score).astype(np.float32)
    represented = np.array([row["instance_id"] for row in guidance["instances"]], np.int32)
    selected[(margin < .1) | ~np.isin(selected, represented)] = 0
    soft = {**guidance, "owners": selected}
    sx, sy = _scene_jump_edges(d, gx, gy, soft, floor)
    # Continuous confidence changes how strong the supporting depth evidence
    # must be. No membership is multiplied into rendered RGB or optical alpha.
    support_x = np.sqrt(margin[:, :-1] * margin[:, 1:])
    support_y = np.sqrt(margin[:-1] * margin[1:])
    required_x = (.005 + .01 * (1 - support_x)) * np.maximum(d[:, :-1], d[:, 1:])
    required_y = (.005 + .01 * (1 - support_y)) * np.maximum(d[:-1], d[1:])
    return sx & (np.abs(np.diff(d, axis=1)) > np.maximum(required_x, floor)), \
        sy & (np.abs(np.diff(d, axis=0)) > np.maximum(required_y, floor))


def surface_geometry(diopters, *, max_surfaces=12, scene_conditions=None, soft_geometry=False):
    import cv2

    d = diopters
    guidance = _scene_guidance(scene_conditions, d)
    height, width = d.shape
    dx, dy = np.abs(np.diff(d, axis=1)), np.abs(np.diff(d, axis=0))
    # A slope must be both substantial relative to local depth and exceptional
    # relative to nearby slopes. A constant or smoothly sloping plane therefore
    # remains one surface, while an isolated depth discontinuity is a boundary.
    gx = np.pad(dx, ((0, 0), (0, 1)), mode="edge")
    gy = np.pad(dy, ((0, 1), (0, 0)), mode="edge")
    local_x = cv2.medianBlur(gx, 5)[:, :-1]
    local_y = cv2.medianBlur(gy, 5)[:-1, :]
    broad_x = cv2.boxFilter(gx, -1, (31, 31), normalize=True)[:, :-1]
    broad_y = cv2.boxFilter(gy, -1, (31, 31), normalize=True)[:-1, :]
    floor = max(1e-6, float(np.ptp(d)) * .002)
    contrast_x = np.minimum(4 * local_x, 2.5 * broad_x)
    contrast_y = np.minimum(4 * local_y, 2.5 * broad_y)
    threshold_x = np.maximum(np.maximum(.02 * np.maximum(d[:, :-1], d[:, 1:]), floor), contrast_x + floor)
    threshold_y = np.maximum(np.maximum(.02 * np.maximum(d[:-1], d[1:]), floor), contrast_y + floor)
    jump_x, jump_y = dx > threshold_x, dy > threshold_y
    original_jump_count = int(jump_x.sum() + jump_y.sum())
    scene_added = 0
    if guidance is not None and guidance["diagnostics"]["used"]:
        scene_x, scene_y = _scene_jump_edges(d, gx, gy, guidance, floor)
        if soft_geometry:
            soft_x, soft_y = _soft_scene_jump_edges(d, gx, gy, guidance, scene_conditions, floor)
            scene_x |= soft_x
            scene_y |= soft_y
        scene_added = int(np.count_nonzero(scene_x & ~jump_x) + np.count_nonzero(scene_y & ~jump_y))
        jump_x |= scene_x
        jump_y |= scene_y
    augmented_jump_count = int(jump_x.sum() + jump_y.sum())
    # A one-pixel hole should not connect foreground to background. Closing
    # only the detected edge maps changes labels, never the depth values.
    closing = np.ones((3, 3), np.uint8)
    jump_x = cv2.morphologyEx(jump_x.astype(np.uint8), cv2.MORPH_CLOSE, closing) != 0
    jump_y = cv2.morphologyEx(jump_y.astype(np.uint8), cv2.MORPH_CLOSE, closing) != 0
    discontinuity = np.zeros(d.shape, bool)
    discontinuity[:, :-1] |= jump_x; discontinuity[:, 1:] |= jump_x
    discontinuity[:-1] |= jump_y; discontinuity[1:] |= jump_y
    if jump_x.any() or jump_y.any():
        # Original pixels are graph vertices. Midpoints encode allowed 4-neighbor
        # edges, so marking an edge never deletes a source pixel or joins a
        # diagonal pair through the corner of a depth discontinuity.
        graph = np.zeros((height * 2 - 1, width * 2 - 1), np.uint8)
        graph[::2, ::2] = 1
        graph[::2, 1::2] = ~jump_x
        graph[1::2, ::2] = ~jump_y
        count, expanded, component_stats, _ = cv2.connectedComponentsWithStats(graph, connectivity=4, ltype=cv2.CV_32S)
        labels = expanded[::2, ::2].copy() - 1
        component_spans = np.maximum((component_stats[1:, cv2.CC_STAT_WIDTH] + 1) // 2,
                                     (component_stats[1:, cv2.CC_STAT_HEIGHT] + 1) // 2)
        del graph, expanded
        raw_count = count - 1
    else:
        labels = np.zeros(d.shape, np.int32)
        raw_count = 1
        component_spans = np.array([max(height, width)])
    counts = np.bincount(labels.ravel(), minlength=raw_count)
    initial_raw_count = raw_count
    minimum_pixels = max(4, min(1024, d.size // 5000))
    substantial = (counts >= minimum_pixels) & (counts / np.maximum(component_spans, 1) >= 2.5)
    watershed = {"watershed_used": False, "watershed_reason": "multiple_reliable_gradient_components"}
    if int(substantial.sum()) < 2:
        completed, watershed = _multimodal_watershed(d, discontinuity)
        if completed is not None:
            labels, raw_count = completed, 2
            counts = np.bincount(labels.ravel(), minlength=raw_count)
            component_spans = np.full(2, max(height, width))
            substantial = (counts >= minimum_pixels) & (counts / component_spans >= 2.5)
    sums = np.bincount(labels.ravel(), weights=d.ravel(), minlength=raw_count)
    means = sums / np.maximum(counts, 1)
    ranked = sorted(range(raw_count), key=lambda index: (-int(counts[index]), index))
    owner = np.zeros(raw_count, np.int32)
    owner_count = np.zeros(raw_count, np.int64)
    preferred = []
    if guidance is not None and guidance["diagnostics"]["used"]:
        # Keep one substantial representative for each reliable object before
        # spending the remaining bounded surface budget on depth fragments.
        for row in guidance["instances"]:
            hits = np.bincount(labels[guidance["owners"] == row["instance_id"]], minlength=raw_count)
            better = hits > owner_count
            owner[better], owner_count[better] = row["instance_id"], hits[better]
        owner[owner_count < .6 * np.maximum(counts, 1)] = 0
        for oid in np.unique(owner):
            eligible = [index for index in ranked if owner[index] == oid and substantial[index]] if oid else []
            if eligible:
                preferred.append(eligible[0])
        preferred.sort(key=lambda index: (-int(counts[index]), index))
    retained = preferred[:max_surfaces]
    retained += [index for index in ranked if substantial[index] and index not in retained][:max_surfaces - len(retained)]
    if not retained:
        retained = ranked[:1]
    mapping = np.empty(raw_count, np.int32)
    # Region merging is only a bounded-work fallback. Using the nearest retained
    # mean depth is explicit and deterministic; it is not a claim that those
    # regions belong to one physical surface.
    distances = np.full(raw_count, np.inf)
    for new_id, old_id in enumerate(retained):
        candidate = np.abs(means - means[old_id])
        if guidance is not None and guidance["diagnostics"]["used"]:
            # Prefer merging fragments back into the same coarse object when
            # one of its representatives survived. Cross-object fallback is
            # still explicit when the bounded budget cannot represent it.
            has_owner = np.isin(owner, owner[retained][owner[retained] > 0])
            candidate = candidate + ((owner != owner[old_id]) & (owner > 0) & has_owner) * (float(np.ptp(d)) + 1.)
        take = candidate < distances
        mapping[take], distances[take] = new_id, candidate[take]
    for new_id, old_id in enumerate(retained):
        mapping[old_id] = new_id
    retained_set = set(retained)
    merged = [index for index in range(raw_count) if index not in retained_set]
    labels = mapping[labels]
    surfaces = []
    for label_id in range(len(retained)):
        mask = labels == label_id
        ys, xs = np.nonzero(mask)
        values = d[mask]
        surfaces.append({"id": label_id, "median_diopters": float(np.median(values)),
            "pixel_count": int(values.size), "bounds_yxyx": (int(ys.min()), int(ys.max()) + 1,
                int(xs.min()), int(xs.max()) + 1),
            "min_diopters": float(values.min()), "max_diopters": float(values.max())})
    surfaces.sort(key=lambda surface: (surface["median_diopters"], surface["id"]))
    diagnostics = {"method": "multiscale_depth_gradient_components_with_conditional_seeded_watershed",
        "geometry_is_estimated": True, "depth_values_modified": False,
        "raw_surface_count": int(raw_count), "raw_surface_count_before_watershed": int(initial_raw_count),
        "surface_count": len(surfaces),
        "max_surfaces": max_surfaces, "minimum_component_pixels": minimum_pixels,
        "minimum_component_mean_thickness_pixels": 2.5,
        "jump_edge_count": int(jump_x.sum() + jump_y.sum()),
        "jump_edges_added_by_3px_closing": int(jump_x.sum() + jump_y.sum()) - augmented_jump_count,
        "merged_component_count": len(merged),
        "merged_pixel_count": int(counts[merged].sum()) if merged else 0,
        "fallback": ("gradient_seeded_watershed" if watershed["watershed_used"] else
                     "nearest_retained_mean_depth" if merged else "none"),
        "visibility_order": "surface_median_diopters_far_to_near",
        "limitations": ["Image-space estimated-depth segmentation is not measured surface geometry.",
            "Representative-depth ordering cannot resolve interleaving surfaces or reconstruct hidden background.",
            "Small-region merging and gradient-seeded watershed are estimated visibility approximations, not recovered physical continuity."],
        **watershed,
        "scene_conditions": ({**guidance["diagnostics"], "additional_supported_jump_edges": scene_added,
            "soft_top_two_geometry_evidence": bool(soft_geometry),
            "soft_membership_used_as": "depth_boundary_evidence_only" if soft_geometry else "not_used",
            "object_representatives_retained": int(sum(owner[index] > 0 for index in retained)),
            "object_depths_flattened": False, "hard_instance_alpha_cutout": False,
            "depth_only_jump_edges_preserved": original_jump_count,
            "cross_object_fragment_fallback_pixels": int(sum(counts[index] for index in merged
                if owner[index] > 0 and owner[retained[mapping[index]]] != owner[index]))}
            if guidance is not None else {"input_present": False, "used": False,
                "fallback_reason": "scene_conditions_not_supplied"})}
    return labels.astype(np.int32), tuple(surfaces), diagnostics, gx, gy, discontinuity


def adaptive_depth_knots(diopters, *, focus_diopters, depth_layers, surfaces,
                         gradient_x, gradient_y, discontinuity):
    """Sample occupied inverse-depth values with fixed geometry-aware density.

    This adapts to image geometry, not to an unmeasured optical-error bound.
    Discontinuity magnitudes do not pull samples across an empty depth gap.
    """
    gradient = np.maximum(gradient_x, gradient_y)
    curvature = np.zeros_like(diopters)
    curvature[:, 1:-1] += np.abs(diopters[:, 2:] - 2 * diopters[:, 1:-1] + diopters[:, :-2])
    curvature[1:-1] += np.abs(diopters[2:] - 2 * diopters[1:-1] + diopters[:-2])
    # Exclude immediate jump neighborhoods from smooth-geometry importance.
    import cv2
    jump_neighborhood = cv2.dilate(discontinuity.astype(np.uint8), np.ones((3, 3), np.uint8)) != 0
    gradient[jump_neighborhood] = 0
    curvature[jump_neighborhood] = 0
    weights = np.ones_like(diopters)
    components = {}
    for name, value, factor in (("smooth_gradient", gradient, 2.), ("smooth_curvature", curvature, 1.)):
        positive = value[value > 0]
        reference = float(np.percentile(positive, 90)) if positive.size else 0.
        if reference > 0:
            weights += factor * np.minimum(value / reference, 1)
        components[name + "_reference"] = reference
        components[name + "_active_pixels"] = int(positive.size)
    occupied, inverse = np.unique(diopters, return_inverse=True)
    mass = np.bincount(inverse.ravel(), weights=weights.ravel(), minlength=len(occupied))
    cumulative = np.cumsum(mass)
    targets = np.linspace(0, cumulative[-1], depth_layers)
    indices = np.minimum(np.searchsorted(cumulative, targets, side="left"), len(occupied) - 1)
    anchors = [float(occupied[0]), float(occupied[-1]), float(focus_diopters)]
    for surface in surfaces:
        anchors.extend((surface["min_diopters"], surface["max_diopters"]))
    # No decimal rounding: distinct representable near-focus distances remain
    # distinct PSF conditions. Only genuinely duplicate float32 knots collapse.
    centres = np.unique(np.r_[occupied[indices], np.asarray(anchors, np.float32)]).astype(np.float32)
    return centres, {"method": "occupied_depth_weighted_quantiles_surface_extrema_focus",
        "requested_quantiles": depth_layers, "actual_knots": len(centres),
        "occupied_depth_values": len(occupied), "focus_anchor_diopters": float(focus_diopters),
        "decimal_rounding": False, "jump_pixels_excluded_from_importance": int(jump_neighborhood.sum()),
        "importance_is_geometry_not_optical_error_bound": True, **components}
