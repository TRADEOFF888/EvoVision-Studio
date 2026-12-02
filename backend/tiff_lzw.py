"""Read stored TIFF samples with the offline film component's libtiff."""
import ctypes
from functools import lru_cache
from pathlib import Path
import tempfile

import numpy as np

from runtime_paths import FILM_PYTHON


@lru_cache(maxsize=1)
def _libtiff():
    for root in (FILM_PYTHON.parent, FILM_PYTHON.parent.parent):
        path = root / 'Lib/site-packages/OpenImageIO/bin/tiff.dll'
        if path.is_file():
            library = ctypes.CDLL(str(path))
            break
    else:
        raise ValueError('离线 TIFF 解码组件缺失，请修复胶片运行时。')
    library.TIFFOpenW.argtypes = [ctypes.c_wchar_p, ctypes.c_char_p]
    library.TIFFOpenW.restype = ctypes.c_void_p
    library.TIFFClose.argtypes = [ctypes.c_void_p]
    library.TIFFClose.restype = None
    for read in (library.TIFFReadEncodedStrip, library.TIFFReadEncodedTile):
        read.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_ssize_t]
        read.restype = ctypes.c_ssize_t
    return library


def read_samples(tf, payload, page, max_pixels):
    try:
        tf.TIFF.DECOMPRESSORS[5]
    except KeyError:
        pass  # The offline main/GPU runtimes do not include imagecodecs.
    else:
        return page.asarray()
    # Read raw strips/tiles. The RGBA convenience API applies orientation and
    # alpha conversions, and can round 16-bit channels down to eight bits.
    height, width = page.imagelength, page.imagewidth
    samples = page.samplesperpixel
    dtype = np.dtype(page.dtype).newbyteorder('=')
    if (page.imagedepth != 1 or samples not in (1, 3, 4)
            or dtype.kind not in 'uf' or page.bitspersample != dtype.itemsize * 8):
        raise ValueError('Unsupported LZW TIFF sample layout.')
    separate = page.planarconfig == 2
    planes, channels = (samples, 1) if separate else (1, samples)
    tiled = page.is_tiled
    rows = page.tilelength if tiled else min(page.rowsperstrip, height)
    cols = page.tilewidth if tiled else width
    if rows < 1 or cols < 1 or rows * cols > max_pixels or (tiled and page.tiledepth != 1):
        raise ValueError('Invalid TIFF strip or tile dimensions.')
    blocks = ((height + rows - 1) // rows) * ((width + cols - 1) // cols)
    if len(page.dataoffsets) != planes * blocks:
        raise ValueError('Unexpected number of TIFF strips or tiles.')
    lib = _libtiff()
    read = lib.TIFFReadEncodedTile if tiled else lib.TIFFReadEncodedStrip
    result = np.empty((planes, height, width, channels), dtype)
    tile = np.empty((rows, cols, channels), dtype) if tiled else None
    with tempfile.TemporaryDirectory(prefix='evovision-tiff-') as folder:
        path = Path(folder) / 'input.tif'
        path.write_bytes(payload)
        handle = lib.TIFFOpenW(str(path), b'r')
        if not handle:
            raise ValueError('Cannot open LZW TIFF.')
        try:
            index = 0
            for plane in result:
                for y in range(0, height, rows):
                    for x in range(0, width, cols):
                        dest = plane[y:y + rows, x:x + cols]
                        block = tile if tiled else dest
                        if read(handle, index, block.ctypes.data, block.nbytes) != block.nbytes:
                            raise ValueError('Incomplete LZW TIFF strip or tile.')
                        if tiled:
                            dest[:] = block[:dest.shape[0], :dest.shape[1]]
                        index += 1
        finally:
            lib.TIFFClose(handle)
    if samples == 1:
        return result[0, ..., 0]
    return result[..., 0] if separate else result[0]
