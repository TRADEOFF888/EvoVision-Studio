"""High-bit-depth RGB IO. Working pixels are signed, unbounded linear-sRGB f32."""
from pathlib import Path
import io
import math
import struct
import warnings
import numpy as np
from PIL import Image, ImageCms, ImageOps
from runtime_paths import tifffile_module
from input_metadata import inspect_container, check_icc, check_declared_metadata

MAX_PIXELS = 60_000_000
MAX_BYTES = 512 * 1024 * 1024
LUMA = np.array([.2126, .7152, .0722], np.float32)
XYZ_TO_SRGB = np.array([[3.2404542, -1.5371385, -.4985314], [-.969266, 1.8760108, .041556], [.0556434, -.2040259, 1.0572252]], np.float64)
D50_TO_D65 = np.array([[.9555766, -.0230393, .0631636], [-.0282895, 1.0099416, .0210077], [.0122982, -.020483, 1.3299098]], np.float64)

def srgb_decode(a):
    a = np.asarray(a)
    return np.where(a <= .04045, a / 12.92, np.maximum((a + .055) / 1.055, 0) ** 2.4)

def srgb_encode(a):
    a = np.asarray(a)
    return np.where(a <= .0031308, a * 12.92, 1.055 * np.maximum(a, 0) ** (1 / 2.4) - .055)

def validate_pixels(a):
    a = np.asarray(a)
    if a.ndim != 3 or a.shape[2] != 3 or min(a.shape[:2]) < 1 or a.shape[0] * a.shape[1] > MAX_PIXELS:
        raise ValueError('Expected an RGB image with at most 60 million pixels.')
    if not np.isfinite(a).all():
        raise ValueError('NaN and infinity are not valid image pixels.')
    return np.ascontiguousarray(a, dtype='<f4')

def _icc_matrix_decode(encoded, profile):
    """ICC matrix/TRC relative-colorimetric conversion, retaining 16-bit input precision."""
    if len(profile) < 132 or profile[16:20] != b'RGB ' or profile[20:24] != b'XYZ ':
        raise ValueError('This ICC profile is not a supported RGB matrix/TRC profile.')
    tags = {}
    count = struct.unpack_from('>I', profile, 128)[0]
    if count > 4096 or len(profile) < 132 + 12 * count:
        raise ValueError('Invalid ICC tag directory.')
    for i in range(count):
        tag, offset, size = struct.unpack_from('>4sII', profile, 132 + i * 12)
        if offset + size > len(profile): raise ValueError('Truncated ICC tag.')
        tags[tag] = profile[offset:offset + size]
    def fixed(data, at): return struct.unpack_from('>i', data, at)[0] / 65536
    def trc(x, tag):
        data = tags[tag]
        if data[:4] == b'curv':
            n = struct.unpack_from('>I', data, 8)[0]
            if n == 0: return x
            if n == 1: return np.maximum(x, 0) ** (struct.unpack_from('>H', data, 12)[0] / 256)
            if len(data) < 12 + n * 2: raise ValueError('Truncated ICC curve.')
            if np.any((x < 0) | (x > 1)): raise ValueError('ICC table profile does not define HDR values; select explicit linear-sRGB interpretation.')
            return np.interp(x, np.linspace(0, 1, n), np.frombuffer(data, '>u2', n, 12) / 65535)
        if data[:4] != b'para': raise ValueError('Unsupported ICC tone curve.')
        kind = struct.unpack_from('>H', data, 8)[0]
        lengths = {0: 1, 1: 3, 2: 4, 3: 5, 4: 7}
        if kind not in lengths or len(data) < 12 + 4 * lengths[kind]: raise ValueError('Invalid ICC parametric curve.')
        p = [fixed(data, 12 + 4 * i) for i in range(lengths[kind])]
        g = p[0]
        if kind == 0: return np.maximum(x, 0) ** g
        a, b = p[1:3]
        if a <= 0: raise ValueError('Invalid ICC curve slope.')
        if kind == 1: return np.where(x >= -b/a, np.maximum(a*x+b, 0)**g, 0)
        if kind == 2: return np.where(x >= -b/a, np.maximum(a*x+b, 0)**g+p[3], p[3])
        c, d = p[3:5]
        return np.where(x >= d, np.maximum(a*x+b, 0)**g+(p[5] if kind == 4 else 0), c*x+(p[6] if kind == 4 else 0))
    try:
        matrix = np.column_stack([[fixed(tags[tag], 8 + 4*i) for i in range(3)] for tag in (b'rXYZ', b'gXYZ', b'bXYZ')])
        linear = np.stack([trc(encoded[..., i], tag) for i, tag in enumerate((b'rTRC', b'gTRC', b'bTRC'))], -1)
    except (KeyError, struct.error, IndexError) as exc:
        raise ValueError('Unsupported ICC LUT profile. Export a matrix-profile RGB file or explicitly choose the correct interpretation.') from exc
    return linear @ (XYZ_TO_SRGB @ D50_TO_D65 @ matrix).T

def _orient(a, orientation):
    return {2: lambda x: x[:, ::-1], 3: lambda x: x[::-1, ::-1], 4: lambda x: x[::-1], 5: lambda x: x.swapaxes(0, 1),
            6: lambda x: np.rot90(x, 3), 7: lambda x: x.swapaxes(0, 1)[::-1, ::-1], 8: lambda x: np.rot90(x)}.get(orientation, lambda x: x)(a)

def _exr_header(payload):
    offset = 8; result={'chromaticities':None,'channelBits':{}}
    while offset < min(len(payload), 1_048_576):
        end = payload.find(b'\0', offset)
        if end < 0 or end-offset > 256: raise ValueError('Invalid EXR header.')
        name = payload[offset:end]; offset = end+1
        if not name: return result
        end = payload.find(b'\0', offset)
        if end < 0 or end-offset > 256 or end+5 > len(payload): raise ValueError('Invalid EXR attribute.')
        kind = payload[offset:end]; size = struct.unpack_from('<I', payload, end+1)[0]; offset = end+5
        if size > MAX_BYTES or offset+size > len(payload): raise ValueError('Truncated EXR attribute.')
        if name == b'dataWindow' and size == 16:
            x0,y0,x1,y1 = struct.unpack_from('<4i', payload, offset)
            if x1 < x0 or y1 < y0 or (x1-x0+1)*(y1-y0+1) > MAX_PIXELS: raise ValueError('EXR exceeds 60 million pixels.')
        if name == b'chromaticities' and kind == b'chromaticities' and size == 32:
            result['chromaticities']=struct.unpack_from('<8f', payload, offset)
        if kind==b'string':
            check_declared_metadata({name.decode('utf-8',errors='ignore'):payload[offset:offset+size].decode('utf-8',errors='ignore')},'EXR header')
        if name.lower() in (b'iccprofile',b'icc_profile'):check_icc(payload[offset:offset+size])
        if name == b'channels' and kind == b'chlist':
            at=offset
            while at<offset+size and payload[at]:
                end_name=payload.find(b'\0',at,offset+size)
                if end_name<0 or end_name+17>offset+size:raise ValueError('Invalid EXR channel list.')
                channel=payload[at:end_name].decode('ascii',errors='replace');pixel_type=struct.unpack_from('<i',payload,end_name+1)[0]
                result['channelBits'][channel]={0:32,1:16,2:32}.get(pixel_type,0);at=end_name+17
        offset += size
    raise ValueError('EXR header exceeds the supported header budget.')

def _linear_primaries_to_srgb(a, values):
    points = np.asarray(values, np.float64).reshape(4, 2)
    if not np.isfinite(points).all() or np.any(points[:,1] <= 0): raise ValueError('Invalid RGB chromaticities.')
    xyz = np.column_stack([points[:,0]/points[:,1], np.ones(4), (1-points.sum(1))/points[:,1]])
    basis = xyz[:3].T
    try:scale = np.linalg.solve(basis, xyz[3])
    except np.linalg.LinAlgError as exc:raise ValueError('Invalid singular RGB chromaticities.') from exc
    source_to_xyz = basis @ np.diag(scale)
    bradford = np.array([[.8951,.2664,-.1614],[-.7502,1.7135,.0367],[.0389,-.0685,1.0296]])
    target_white = np.array([.95047,1.,1.08883])
    adaptation = np.linalg.inv(bradford) @ np.diag((bradford@target_white)/(bradford@xyz[3])) @ bradford
    return a @ (XYZ_TO_SRGB @ adaptation @ source_to_xyz).T

def decode(payload, filename='', encoding='auto'):
    if not payload or len(payload) > MAX_BYTES: raise ValueError('Image must be nonempty and at most 512 MiB.')
    if encoding not in ('auto', 'srgb', 'linear-srgb'): raise ValueError('encoding must be auto, srgb or linear-srgb.')
    png_info=inspect_container(payload)
    extension = Path(filename).suffix.lower()
    exr = payload[:4] == b'\x76\x2f\x31\x01'
    exr_header = _exr_header(payload) if exr else None
    exr_primaries = exr_header['chromaticities'] if exr_header else None
    icc = None; orientation = 1; focal = None; alpha = None; notes = []; associated_alpha=False; encoded_bits=None
    try:
        with Image.open(io.BytesIO(payload)) as im:
            if im.width * im.height > MAX_PIXELS: raise ValueError('Image exceeds 60 million pixels.')
            icc = im.info.get('icc_profile'); exif = im.getexif(); orientation = int(exif.get(274, 1))
            check_icc(icc);check_declared_metadata(im.info,'image metadata')
            for field in ('xmp','XML:com.adobe.xmp','description','comment'):
                check_declared_metadata(im.info.get(field),'image '+field)
            details = exif.get_ifd(34665) if 34665 in exif else {}
            focal = details.get(41989, exif.get(41989))
            if im.mode == 'CMYK':
                if not icc: raise ValueError('CMYK requires an ICC profile.')
                rgb = np.asarray(ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile('sRGB'), outputMode='RGB'))
                icc = None; notes.append('CMYK converted to sRGB using the embedded ICC profile.')
            else: rgb = None
    except Image.UnidentifiedImageError:
        rgb = None
    is_tiff = payload[:4] in (b'II*\x00', b'MM\x00*', b'II+\x00', b'MM\x00+')
    if is_tiff:
        tf = tifffile_module()
        with tf.TiffFile(io.BytesIO(payload)) as image:
            page = image.pages[0]
            if int(page.photometric) not in (0,1,2):raise ValueError('Only grayscale or RGB TIFF photometry is supported; convert palette/CMYK/Lab TIFF explicitly.')
            if len(image.pages) != 1: notes.append('Only the first TIFF page is imported.')
            if page.imagewidth * page.imagelength > MAX_PIXELS: raise ValueError('Image exceeds 60 million pixels.')
            if page.compression == 5:
                from tiff_lzw import read_samples
                a = read_samples(tf, payload, page, MAX_PIXELS)
            else:
                a = page.asarray()
            if a.ndim == 3 and page.planarconfig == 2: a = a.transpose(1, 2, 0)
            encoded_bits=int(page.bitspersample)
            if a.dtype.kind=='u' and encoded_bits not in (8,16):raise ValueError('Only 8-bit and 16-bit integer TIFF samples are supported.')
            if int(page.photometric)==0:a=np.iinfo(a.dtype).max-a if a.dtype.kind=='u' else 1-a
            associated_alpha=bool(page.extrasamples and int(page.extrasamples[0])==1)
            icc = page.tags[34675].value if 34675 in page.tags else icc
            check_icc(icc)
            for tag in (270,700):
                if tag in page.tags:check_declared_metadata(page.tags[tag].value,'TIFF '+str(tag))
            if 301 in page.tags and not icc:raise ValueError('Unsupported TIFF transfer-function table without a supported ICC profile; it is not assumed to be sRGB.')
            orientation = int(page.tags[274].value) if 274 in page.tags else orientation
    elif rgb is not None:
        a = rgb
    else:
        import cv2
        a = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_UNCHANGED)
        if a is None: raise ValueError('Unsupported or damaged image. Supported: PNG, JPEG, TIFF, WebP, BMP, RGB OpenEXR and Radiance HDR.')
        if a.ndim == 3 and a.shape[2] in (3, 4): a = a[..., [2, 1, 0] + ([3] if a.shape[2] == 4 else [])]
    if a.ndim == 2: a = np.repeat(a[..., None], 3, axis=2)
    if a.ndim != 3 or a.shape[2] not in (3, 4): raise ValueError('Only RGB, grayscale and RGBA images are supported.')
    dtype = str(a.dtype); bits = encoded_bits or (max(exr_header['channelBits'].values()) if exr_header and exr_header['channelBits'] else a.dtype.itemsize*8); floating = a.dtype.kind == 'f'
    if not floating and a.dtype not in (np.uint8, np.uint16): raise ValueError('Supported integer depths are 8 and 16 bits.')
    a = a.astype(np.float64) if floating else a.astype(np.float64) / np.iinfo(a.dtype).max
    a = _orient(a, orientation)
    if a.shape[2] == 4:
        alpha = a[..., 3:4].clip(0, 1); a = a[..., :3]
        if associated_alpha:
            a=np.divide(a,alpha,out=np.zeros_like(a),where=alpha>0)
            notes.append('Associated TIFF alpha unpremultiplied before colour conversion.')
    interpretation = ('linear-srgb' if floating or exr or extension == '.hdr' else 'srgb') if encoding == 'auto' else encoding
    if encoding=='auto' and png_info and 'cicp' in png_info:
        cicp=png_info['cicp'];a=srgb_decode(a) if cicp['transfer']==13 else a
        primaries={9:(.708,.292,.170,.797,.131,.046,.3127,.3290),12:(.680,.320,.265,.690,.150,.060,.3127,.3290)}
        if cicp['primaries'] in primaries:a=_linear_primaries_to_srgb(a,primaries[cicp['primaries']])
        interpreted='PNG cICP '+{1:'BT.709',9:'BT.2020',12:'Display-P3'}[cicp['primaries']]+' / '+('sRGB transfer' if cicp['transfer']==13 else 'linear transfer')+' → linear-sRGB'
        notes.append('PNG cICP takes precedence over embedded ICC, sRGB, gAMA and cHRM. PQ/HLG is not supported.')
    elif encoding == 'auto' and icc:
        a = _icc_matrix_decode(a, icc)
        interpreted = 'embedded ICC matrix/TRC → linear-sRGB, relative colorimetric'
    elif encoding=='auto' and png_info and b'sRGB' not in png_info and ('gamma' in png_info or 'chromaticities' in png_info):
        a=np.maximum(a,0)**(1/png_info['gamma']) if 'gamma' in png_info else srgb_decode(a)
        if 'chromaticities' in png_info:a=_linear_primaries_to_srgb(a,png_info['chromaticities'])
        interpreted='PNG '+('gAMA power transfer' if 'gamma' in png_info else 'assumed sRGB transfer')+(' and cHRM primaries' if 'chromaticities' in png_info else ' with assumed BT.709 primaries')+' → linear-sRGB'
    else:
        a = srgb_decode(a) if interpretation == 'srgb' else a
        interpreted = interpretation
        if exr_primaries is not None and encoding == 'auto':
            a = _linear_primaries_to_srgb(a, exr_primaries)
            interpreted = 'EXR chromaticities → linear-sRGB, Bradford white adaptation'
        if icc: notes.append('Embedded ICC explicitly overridden by the selected interpretation.')
        if floating and encoding == 'auto': notes.append('Floating RGB is interpreted as linear-sRGB. No HDR display transfer function is assumed.')
    if alpha is not None:
        a = a * alpha + (1-alpha)
        notes.append('Alpha composited over linear-sRGB white; physical Re-Click operates on RGB.')
    a = validate_pixels(a)
    return a, {'width': a.shape[1], 'height': a.shape[0], 'bitDepth': bits, 'sourceDtype': dtype, 'sourceFloating': floating,
               'sourceEncoding': interpreted, 'colorSpace': 'linear-srgb', 'pixelFormat': 'rgb-f32-le', 'min': float(a.min()), 'max': float(a.max()),
               'aboveWhiteValues': int(np.count_nonzero(a > 1)), 'negativeValues': int(np.count_nonzero(a < 0)), 'focal35mm': float(focal) if focal and 1 <= float(focal) <= 65534 else None,
               'iccPresent': bool(icc), 'inputCicp':png_info.get('cicp') if png_info else None, 'notes': notes}

def preview_bytes(a, max_edge=2048):
    import cv2
    a = validate_pixels(a)
    if max(a.shape[:2]) > max_edge:
        scale = max_edge / max(a.shape[:2]); a = cv2.resize(a, (max(1, round(a.shape[1]*scale)), max(1, round(a.shape[0]*scale))), interpolation=cv2.INTER_AREA)
    encoded = np.uint8(np.clip(srgb_encode(a), 0, 1) * 255 + .5)
    stream = io.BytesIO(); Image.fromarray(encoded, 'RGB').save(stream, format='PNG', icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes())
    return stream.getvalue()

def encode(a, destination, format):
    a = validate_pixels(a); destination = Path(destination)
    clipped = np.any((a < 0) | (a > 1), axis=-1)
    if format in ('exr', 'tiff32', 'npy'):
        if format == 'exr':
            import cv2
            if not cv2.imwrite(str(destination), a[..., ::-1], [cv2.IMWRITE_EXR_TYPE, cv2.IMWRITE_EXR_TYPE_FLOAT]): raise RuntimeError('OpenEXR writer failed.')
        elif format == 'tiff32':
            tifffile_module().imwrite(destination, a, photometric='rgb', metadata=None, description='EvoVision linear-sRGB float32; unbounded signed scene/display-linear RGB; no display transfer applied')
        else:
            with destination.open('wb') as f: np.save(f, a, allow_pickle=False)
        return {'bitDepth': 32, 'colorSpace': 'linear-srgb', 'clippedPixelCount': 0, 'hdrValuesPreserved': True}
    if format not in ('tiff16', 'png16', 'png8'): raise ValueError('Unsupported export format.')
    bits = 8 if format == 'png8' else 16
    pixels = (np.clip(srgb_encode(a), 0, 1) * (2**bits-1) + .5).astype(np.uint8 if bits == 8 else np.uint16)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    if format == 'tiff16':
        tifffile_module().imwrite(destination, pixels, photometric='rgb', metadata=None, extratags=[(34675, 'B', len(icc), icc, False)])
    elif format == 'png8':
        Image.fromarray(pixels, 'RGB').save(destination, format='PNG', icc_profile=icc)
    else:
        # cv2 retains all 16 RGB bits. Add a standard sRGB chunk without re-encoding pixels.
        import cv2, zlib
        ok, result = cv2.imencode('.png', pixels[..., ::-1])
        if not ok: raise RuntimeError('16-bit PNG writer failed.')
        raw = result.tobytes(); chunk = b'sRGB' + b'\x00'
        marker = struct.pack('>I', 1) + chunk + struct.pack('>I', zlib.crc32(chunk) & 0xffffffff)
        destination.write_bytes(raw[:33] + marker + raw[33:])
    return {'bitDepth': bits, 'colorSpace': 'srgb', 'clippedPixelCount': int(clipped.sum()), 'hdrValuesPreserved': False}
