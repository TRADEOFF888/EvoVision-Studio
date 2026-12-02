"""Suggest editable lens settings from the registered photo's original preview."""
import math
from pathlib import Path

import numpy as np
from PIL import Image


def _detail_concentration(preview):
    with Image.open(preview) as image:
        image.thumbnail((240, 240), Image.Resampling.LANCZOS)
        if min(image.size) < 16:
            return None
        gray = np.asarray(image.convert('L'), dtype=np.float32)

    # Ignore weak noise and cap strong transitions so one clipped edge
    # cannot outweigh all the midtone texture in the rest of the frame.
    dx = np.diff(gray, axis=1, prepend=gray[:, :1])
    dy = np.diff(gray, axis=0, prepend=gray[:1, :])
    contrast = np.clip(np.hypot(dx, dy) - 3., 0., 36.)
    if contrast.mean() < 0.35:
        return None
    grid = np.asarray(Image.fromarray(contrast).resize((8, 8), Image.Resampling.BOX))
    total = grid.sum()
    # Require concentration on both axes. A horizon spanning the entire
    # frame should not be treated as an isolated subject.
    window = np.ones(4)
    half_frame_shares = [np.convolve(grid.sum(axis), window, mode='valid').max() / total
                         for axis in (0, 1)]
    return float(np.clip((min(half_frame_shares) - 0.53) / 0.36, 0., 1.))


def recommend_lens(folder, meta):
    """Read a small, display-referred preview. Never change a photo or recipe."""
    try:
        recorded = float(meta.get('focal35mm'))
    except (TypeError, ValueError):
        recorded = None
    if recorded is not None and not (math.isfinite(recorded) and 1 <= recorded <= 65534):
        recorded = None

    try:
        concentration = _detail_concentration(Path(folder) / 'preview.png')
    except OSError as exc:
        if recorded is None:
            raise ValueError('照片预览暂不可读。') from exc
        concentration = None

    if concentration is None:
        focal, aperture = 40., 7.1
        reason = '采用较深景深作为起点。'
    else:
        focal = 32. + 23. * concentration
        aperture = 8. - 3.5 * concentration
        if concentration < 0.3:
            reason = '纹理分布较广，建议保留更多景深。'
        elif concentration > 0.7:
            reason = '细节较集中，可适度分离背景。'
        else:
            reason = '兼顾局部细节与环境，建议适度虚化。'

    if recorded is not None:
        # EXIF is a framing cue. Long telephoto values would amplify depth
        # map errors if copied literally into the simulation.
        focal = 0.6 * min(70., max(24., recorded)) + 0.4 * focal
        reason = '已参考原片拍摄焦距。' + reason
    focal = int(round(focal))
    # For a fixed scene distance, defocus grows roughly as focal² / f-number.
    # Keep the starting strength modest even if EXIF suggests a long lens.
    aperture = max(aperture, 4.5 * (focal / 50.) ** 2)
    stops = (4.5, 5., 5.6, 6.3, 7.1, 8.)
    return {'focalLength': focal, 'aperture': min(stops, key=lambda f: abs(f - aperture)),
            'reason': reason}
