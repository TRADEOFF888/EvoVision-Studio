"""Reconcile the source's captured detail with the Nested geometric PSF near focus."""
from functools import wraps
import cv2
import numpy as np


VERSION = "nested-focus-detail-2"


def _smoothstep(lo, hi, values):
    weight = np.clip((values - lo) / (hi - lo), 0., 1.)
    return weight * weight * (3. - 2. * weight)


def protect_detail(source, rendered, depth_m, focus_m, radius):
    """Preserve small texture and limit bright spill only on the near side of depth steps.

    Both images are in the same linear RGB space. At every channel the result
    stays between the source and the simulated image; distant bokeh and the
    lens's computed radii stay intact. The radii use native working pixels.
    """
    if focus_m <= 0 or not np.any(radius):
        return rendered

    inverse_depth = np.reciprocal(depth_m)
    relative_defocus = np.abs(float(focus_m) * inverse_depth - 1.)
    near_focus = 1. - _smoothstep(.20, .32, relative_defocus)
    small_spot = 1. - _smoothstep(1.25, 4., radius)
    near_focus *= small_spot
    if not np.any(near_focus):
        return rendered

    # Keep the existing low-frequency colour and illumination. Restore only
    # the part of the rendered-to-source difference attributable to fine detail.
    residual = source - rendered
    low = cv2.GaussianBlur(residual, (0, 0), 2.4, borderType=cv2.BORDER_REFLECT_101)
    difference = residual - low
    # An overshoot of one channel creates coloured fringes on otherwise neutral edges.
    correction = np.clip(difference, np.minimum(residual, 0.), np.maximum(residual, 0.))
    # A subpixel optical footprint carries less evidence of a true loss of
    # texture. Limit its correction to keep native skin microcontrast natural.
    recovery = (.29 + .30 * _smoothstep(.6, 1.8, radius)) * near_focus
    adjusted = rendered + correction * recovery[:, :, None]

    # A bright, more distant surface can scatter into a focused foreground edge.
    # Select just the near side of a substantial step, over a finite neighbourhood.
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    far_neighbour = cv2.erode(inverse_depth, kernel)
    jump = (inverse_depth - far_neighbour) / inverse_depth
    edge = _smoothstep(.20, .55, jump)
    edge = cv2.GaussianBlur(edge, (5, 5), .85) * edge
    delta = adjusted - source
    brighter = .2126 * delta[:, :, 0] + .7152 * delta[:, :, 1] + .0722 * delta[:, :, 2]
    spill = _smoothstep(.002, .035, brighter) * edge * near_focus * .65
    adjusted -= delta * spill[:, :, None]
    return adjusted


def wrap_render(base_render):
    if getattr(base_render, "nested_detail_version", None) == VERSION:
        return base_render

    @wraps(base_render)
    def render(source, depth_m, focus_m, settings, profile, **kwargs):
        frame, meta, maps = base_render(source, depth_m, focus_m, settings, profile, **kwargs)
        frame = protect_detail(source, frame, depth_m, focus_m, maps["target_rms"])
        meta = {**meta, "nested_near_focus_detail": VERSION,
                "near_focus_source_texture": True,
                "near_side_bright_spill_protection": True,
                "source_texture_blend_space": "scene_linear_rgb",
                "output_min_max": [float(frame.min()), float(frame.max())]}
        return frame, meta, maps

    render.nested_detail_version = VERSION
    return render
