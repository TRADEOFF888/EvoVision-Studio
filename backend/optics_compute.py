"""Separable Gaussian convolution with the physical operator's reflected borders."""
from functools import lru_cache
import os

import numpy as np
from scipy import fft, ndimage


@lru_cache(maxsize=32)
def _response(length, sigma):
    # A reflected row repeats after 2*N. Fold the finite, normalized Gaussian
    # onto that period, including when a small dimension is shorter than the kernel.
    radius = int(4 * sigma + .5)
    offsets = np.arange(-radius, radius + 1)
    kernel = np.exp(-.5 / (sigma * sigma) * offsets**2)
    period = np.zeros(2 * length)
    np.add.at(period, offsets % len(period), kernel / kernel.sum())
    return fft.rfft(period).real


def _cpu_rows(rows, response):
    # The first N eigenvalues of the even extension multiply a type-II DCT.
    size = rows.shape[-1]
    workers = min(8, os.cpu_count() or 1)
    spectrum = fft.dct(rows, axis=-1, workers=workers)
    spectrum *= response[:size]
    return fft.idct(spectrum, axis=-1, workers=workers)


def gaussian_blur(image, sigma):
    if sigma < 12 or image.shape[0] * image.shape[1] < 65536:
        sigmas = (sigma, sigma) + (0,) * (image.ndim - 2)
        return ndimage.gaussian_filter(image, sigmas, mode='reflect')
    result = image
    for axis in (0, 1):
        moved = np.moveaxis(result, axis, -1)
        rows = np.ascontiguousarray(moved).reshape(-1, moved.shape[-1])
        output = np.empty_like(rows)
        response = _response(rows.shape[1], float(sigma))
        # Keep the double-precision workspace bounded. Each pass casts back to
        # the source dtype, the same convention as scipy.ndimage.gaussian_filter.
        batch = max(1, 262144 // rows.shape[1])
        for start in range(0, len(rows), batch):
            chunk = rows[start:start + batch].astype(np.float64, copy=False)
            output[start:start + batch] = _cpu_rows(chunk, response)
        result = np.moveaxis(output.reshape(moved.shape), -1, axis)
    return np.ascontiguousarray(result)
