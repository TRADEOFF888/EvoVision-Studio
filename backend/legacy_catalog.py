"""Read-only catalogue and validation from the existing Re-Click source."""
from lens_versions import NESTED
import copy
import sys
from runtime_paths import APP, ENGINE

def pipeline_module():
    for folder in (str(APP), str(ENGINE)):
        if folder not in sys.path: sys.path.insert(0, folder)
    import pipeline
    return pipeline

def validate_plugin(body):
    pipeline = pipeline_module()
    lens = copy.deepcopy(body.get('lens', {})); optics = copy.deepcopy(body.get('optics', lens.pop('optics', {})))
    if 'focus_mode' in lens:
        mode = lens['focus_mode']
        if mode not in ('auto', 'point', 'preserve'):
            raise ValueError('未知的对焦方式。')
        if mode in ('auto', 'preserve'):
            lens['focus_xy'] = lens['focus_m'] = None
        elif lens.get('focus_xy') is None and lens.get('focus_m') in ('', None):
            raise ValueError('点选对焦需要画面坐标或对焦距离。')
    settings = pipeline.validate_settings({'lens': lens, 'optics': optics, 'film': body.get('film', {})})
    return {k: settings[k] for k in ('lens', 'optics', 'film')}

def catalog():
    pipeline = pipeline_module()
    from psf_styles import public_styles
    from optics import RANGES
    defaults = pipeline.defaults()
    defaults = {key: defaults[key] for key in ('lens', 'optics', 'film')}
    defaults['lens'] = {**defaults['lens'], 'focus_mode': 'auto'}
    options = pipeline.film_profiles()
    from studio_options import public_options
    lenses=public_styles()
    for item in lenses:item['previewUrl']=item['preview_url']='/api/catalog/lenses/'+item['id']+'/preview'
    return {'schema': NESTED, 'lenses': lenses, 'films': options['film'], 'prints': options['print'],
            'defaults': defaults, 'filmControls': public_options(),
            'filmEnums': {'response_mode': ['photo_balanced', 'stock'], 'color_mode': ['preserve', 'stock'], 'process_mode': ['auto', 'print', 'film_scan'], 'grain_model': ['structure_preserving', 'upstream']},
            'lensRanges': {'focal_mm': [8,300], 'aperture': [.95,32], 'sensor_long_mm': [3,70], 'focus_m': [.05,10000], 'samples': [512,1024]},
            'opticsControls': [{'id':k,'min':v[0],'max':v[1],'default':v[2]} for k,v in RANGES.items()],
            'limits': {'maxPhysicalLongEdge':2048, 'maxLensLongEdge':2048, 'maxLensPixels':2048*2048, 'filmNativeSize':True, 'nativePolicy':'reject-lens-above-limit',
                       'workingCopyOptIn':True, 'negativePolicy':'preserve-residual', 'negativeResidualSemantics':'Physical operators process max(input,0); unchanged min(input,0) is added once after the combined operator.',
                       'signedSourceAndExports':True, 'physicalInput':'nonnegative linear-sRGB', 'pixelFormat':'rgb-f32-le',
                       'pqInput':False,'hlgInput':False,'hdrGainMapInput':False,'hdrStorage':'linear float TIFF/EXR/RGBE; not PQ/HLG',
                       'preview':'8-bit sRGB SDR; display-range clipped; never used as an export source'},
            'execution': {'lens':'Re-Click central PSF and analytical optics; CUDA or CPU, with eligible OpenCL convolutions in auto mode', 'film':'spectral film; eligible double-precision OpenCL projection or CPU'}}
