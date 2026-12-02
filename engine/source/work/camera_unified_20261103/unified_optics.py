"""One photo-space blur-size gauge, frozen lens research shapes.

This is NOT a calibrated target-aperture lens simulator. Canon and Cooke use
valid fixed f/5.6, 50 mm, 2 m reference queries; ZEISS uses fixed T2/RMS30
shape-only queries. All requested photo geometry is independent of those
conditions. No old weights or modules are modified, and no model uses CUDA.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
APP = ROOT/'work/compositor'
LENS_IDS = ('canon-depth-9a64de87116a', 'cooke-depth-91713b250a89', 'scene-psf-83b56553d734')
SCHEMA = 'common_geometry_frozen_reference_pixel_area_shapes_v2'
REFERENCE = {'f_mm': 50., 'N': 5.6, 'focus_m': 2., 'focus_diopters': .5,
             'signed_defocus_diopters': [-.25, .25], 'resolution_scale': 1.,
             'ZEISS_shape_T': 2., 'ZEISS_shape_rms_2k': 30.}


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def array_sha(value):
    a = np.ascontiguousarray(value)
    h = hashlib.sha256()
    h.update(str(a.dtype).encode()); h.update(str(a.shape).encode()); h.update(a.tobytes())
    return h.hexdigest()


def json_sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def load_module(name, path):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def number(value, name, lo, hi):
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(name + ' must be numeric, not bool')
    try:
        n = float(value)
    except (ValueError, TypeError):
        raise ValueError(name + ' must be numeric') from None
    if not math.isfinite(n) or not lo <= n <= hi:
        raise ValueError(f'{name} must be within {lo}..{hi}; no silent clamp')
    return n


def settings(value=None):
    s = dict(value or {})
    lid = s.get('lens_id', LENS_IDS[2])
    if lid not in LENS_IDS:
        raise ValueError('Unknown frozen lens id')
    enabled = s.get('lens_enabled', True)
    if type(enabled) is not bool:
        raise ValueError('lens_enabled must be bool')
    if s.get('fusion_mode', 'off') != 'off' or s.get('bokehme_enabled', False):
        raise ValueError('The unified optical acceptance route does not mix BokehMe or finished renders')
    if s.get('geometry_mode', 'common_geometric_rms') != 'common_geometric_rms':
        raise ValueError('Only explicit common_geometric_rms is implemented here; native diagnostics remain historical')
    if s.get('shape_mode', 'frozen_reference') != 'frozen_reference':
        raise ValueError('Only frozen_reference research shapes are implemented')
    samples = s.get('samples', 512)
    if type(samples) is not int or samples not in (128, 256, 512, 1024):
        raise ValueError('samples must be 128/256/512/1024')
    edge = s.get('max_edge', 1024)
    if type(edge) is not int or edge not in (1024, 2048):
        raise ValueError('max_edge must be 1024 or 2048')
    device = s.get('device', 'cuda')
    if device not in ('cpu', 'cuda'):
        raise ValueError('device must be explicitly cpu or cuda')
    return {'lens_id': lid, 'lens_enabled': enabled,
            'blur_strength': number(s.get('blur_strength', 1), 'blur_strength', 0, 4),
            'f_mm': number(s.get('f_mm', s.get('focal_mm', 50)), 'focal mm', 8, 300),
            'N': number(s.get('N', s.get('aperture', 2.8)), 'effective f-number', .95, 32),
            'sensor_long_mm': number(s.get('sensor_long_mm', 36), 'sensor long mm', 3, 70),
            'focus_m': None if s.get('focus_m') is None else number(s['focus_m'], 'focus metres', 0, 10000),
            'samples': samples, 'max_edge': edge, 'device': device,
            'geometry_mode': 'common_geometric_rms', 'shape_mode': 'frozen_reference', 'fusion_mode': 'off'}


def geometric_rms(inverse_depth, focus_m, cfg, long_edge):
    d = np.asarray(inverse_depth, np.float64)
    f = float(cfg['f_mm']) / 1000
    focus = float(focus_m)
    if not np.isfinite(d).all() or np.any(d < 0) or np.any(d*f >= 1):
        raise ValueError('All object distances must exceed the focal length')
    if focus != 0 and (not math.isfinite(focus) or focus <= f):
        raise ValueError('Focus must exceed the focal length, or be 0 for infinity')
    fd = 0. if focus == 0 else 1/focus
    factor = 1. if focus == 0 else focus/(focus-f)
    diameter = cfg['f_mm']**2/(1000*cfg['N'])*factor*np.abs(d-fd)
    return diameter*float(long_edge)/cfg['sensor_long_mm']/(2*np.sqrt(2))*cfg['blur_strength']


def _snapshot(lens_id):
    catalog = json.loads((APP/'studio_data/catalog.json').read_text(encoding='utf-8'))
    record = catalog['models'][lens_id]
    folder = Path(record['_snapshot_dir']).resolve()
    if not record.get('available') or not folder.is_relative_to((APP/'studio_data/model_versions').resolve()):
        raise ValueError('Lens snapshot is not an available frozen local model')
    names = ('model.safetensors', 'model_config.json', 'training_report.json')
    hashes = {name: sha(folder/name) for name in names}
    if hashes['model.safetensors'] != record['weights_sha256']:
        raise ValueError('Registered frozen model hash changed')
    return folder, hashes


def field_coefficients(unit_shapes):
    """Exact squared-RMS polynomial for bilinear 3x3 pupil interpolation.

    Each cell is a+b*x+c*y+d*x*y. Dot products over equally weighted pupils
    give a bivariate degree-two polynomial. Its positive convex Gram bound
    also conservatively bounds border support after field normalization.
    """
    p = np.asarray(unit_shapes, np.float64)
    if p.ndim != 5 or p.shape[1:] != (2, 3, 3, 2) or not np.isfinite(p).all():
        raise ValueError('Shape samples must be [pupil,far/near,3,3,xy]')
    if np.max(abs(p.mean(0))) > 2e-6 or np.max(abs(np.sqrt(np.mean(np.sum(p*p, -1), 0))-1)) > 2e-6:
        raise ValueError('Every reference pupil must be centered with unit radial RMS')
    coef = np.empty((2, 2, 2, 3, 3), np.float64)
    lower = 1.
    for side in range(2):
        for y in range(2):
            for x in range(2):
                corners = p[:, side, [y,y,y+1,y+1], [x,x+1,x,x+1]]
                gram = np.einsum('nic,njc->ij', corners, corners)/len(p)
                lower = min(lower, float(gram.min()))
                a,b,c,d = (corners[:,0], corners[:,1]-corners[:,0], corners[:,2]-corners[:,0],
                           corners[:,3]-corners[:,1]-corners[:,2]+corners[:,0])
                dot = lambda u,v: float(np.mean(np.sum(u*v, -1)))
                coef[side,y,x] = [[dot(a,a), 2*dot(a,c), dot(c,c)],
                    [2*dot(a,b), 2*(dot(a,d)+dot(b,c)), 2*dot(c,d)],
                    [dot(b,b), 2*dot(b,d), dot(d,d)]]
    if lower <= .05:
        raise ValueError('Reference cross-field pupil correspondence has no stable positive RMS bound; no hidden fallback')
    return coef.astype(np.float32), lower


def sample_kernel_area(kernel, uv):
    """Invert the continuous row/column CDF of pixel-area PSF masses.

    A kernel texel is a unit-square cell of piecewise-constant density, not a
    delta at its center. Preserve each Sobol quantile's residual within its
    selected row/cell. This avoids magnifying a tiny native kernel into sparse
    integer-grid stamps. It is an explicit reconstruction convention, NOT new
    optical evidence. Exact cell integration adds 1/12 variance per axis;
    finite quadrature centroid and radial RMS are matched to those moments.
    """
    k=np.asarray(kernel,np.float64);uv=np.asarray(uv,np.float64)
    if k.ndim!=2 or not np.isfinite(k).all() or k.min()<0 or k.sum()<=0:
        raise ValueError('PSF must be a finite nonnegative 2D kernel')
    if uv.ndim!=2 or uv.shape[1]!=2 or len(uv)<2 or not np.isfinite(uv).all() or uv.min()<0 or uv.max()>=1:
        raise ValueError('Pupil quantiles must be finite Nx2 within [0,1)')
    k=k/k.sum();rows=k.sum(1);row_cdf=np.cumsum(rows);row_cdf[-1]=1.
    yy=np.minimum(np.searchsorted(row_cdf,uv[:,0],side='right'),len(rows)-1)
    row_before=np.r_[0.,row_cdf[:-1]][yy]
    fy=(uv[:,0]-row_before)/rows[yy]
    xx=np.empty(len(uv),np.int32);fx=np.empty(len(uv),np.float64)
    for row in np.unique(yy):
        indices=np.flatnonzero(yy==row)
        probability=k[row]/rows[row];cdf=np.cumsum(probability);cdf[-1]=1.
        columns=np.minimum(np.searchsorted(cdf,uv[indices,1],side='right'),len(cdf)-1)
        before=np.r_[0.,cdf[:-1]][columns]
        xx[indices]=columns;fx[indices]=(uv[indices,1]-before)/probability[columns]
    points=np.stack([xx-k.shape[1]//2-.5+fx,yy-k.shape[0]//2-.5+fy],-1)
    gy,gx=np.indices(k.shape,dtype=np.float64);gx-=k.shape[1]//2;gy-=k.shape[0]//2
    centre=np.array([(k*gx).sum(),(k*gy).sum()])
    discrete_variance=float(np.sum(k*((gx-centre[0])**2+(gy-centre[1])**2)))
    area_rms=math.sqrt(discrete_variance+1/6)
    points-=points.mean(0)
    actual=float(np.sqrt(np.mean(np.sum(points*points,-1))))
    if actual<1e-12:
        raise ArithmeticError('Continuous PSF quadrature degenerated; no fallback shape')
    factor=area_rms/actual;points=points*factor+centre
    result=points.astype(np.float32);measured=result.astype(np.float64)
    got_centre=measured.mean(0)
    got_rms=float(np.sqrt(np.mean(np.sum((measured-got_centre)**2,-1))))
    return result,{'sampling':'continuous row/conditional-column CDF with within-cell quantile residual',
        'reconstruction':'unit-square piecewise-constant pixel density',
        'native_discrete_kernel_rms':math.sqrt(discrete_variance),'target_rms':area_rms,
        'pixel_area_radial_variance_added':1/6,'sample_rms':got_rms,
        'centroid_error':float(abs(got_centre-centre).max()),
        'quadrature_moment_scale':factor,'tiny_halo_fallback':False,
        'distinct_sample_count':int(len(np.unique(result,axis=0))),
        'optical_interpolation_measured':False}


def sample_profile(lens_id, samples=512, portrait=False, progress=None):
    """Query 18 legal fixed reference conditions on CPU, and unitize shapes.

    Near/far quantiles give deterministic research correspondence, not actual
    measured lens rays. ZEISS has no supervised focus-side shape difference.
    Native model reference coordinates are normalized to the current photo;
    this is explicitly not a native sensor crop or calibrated field mapping.
    """
    if lens_id not in LENS_IDS or samples not in (128,256,512,1024):
        raise ValueError('Unsupported lens/samples')
    from scipy.stats import qmc
    folder, hashes = _snapshot(lens_id)
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    kind = lens_id.split('-')[0]
    if kind == 'canon':
        from realbokeh_lab.depth_inference import DepthPSFPredictor
        model = DepthPSFPredictor(folder, device='cpu', require_validation_pass=True)
    elif kind == 'cooke':
        from lens_lab.near_inference import NearPSFPredictor
        model = NearPSFPredictor(folder, device='cpu', require_validation_pass=True)
    else:
        from psf_extract.learning import LearnedResponsePredictor
        model = LearnedResponsePredictor(folder, device='cpu', require_validation_pass=False)
    uv = qmc.Sobol(2, scramble=True, seed=20261103).random_base2(int(math.log2(samples)))
    points = np.empty((samples,2,3,3,2), np.float32)
    conditions = []; errors = []; native_rms = []
    for side, delta in enumerate(REFERENCE['signed_defocus_diopters']):
        for y in range(3):
            for x in range(3):
                fx, fy = ((-(y-1),x-1) if portrait else (x-1,y-1))
                diagnostics = {}
                if kind == 'canon':
                    query = [5.6,50.,.5,delta,fx,fy,1.]
                    kernels, diagnostics = model.query_batch(np.array([query],np.float32))
                    if diagnostics['support_cap_affected_fraction'] != 0:
                        raise ValueError('Frozen Canon reference reached the support cap')
                    rgb_kernel = kernels[0]
                elif kind == 'cooke':
                    query = [5.6,.5,delta,fx,fy,1.]
                    rgb_kernel = model.query_batch_native(np.array([query],np.float32))[0]
                else:
                    query = {'T':2.,'field_xy':[fx,fy],'rms_2k':30.,'side':'near' if side else 'far',
                             'resolution_scale':1.,'kernel_size':None}
                    kernel, diagnostics = model.query_with_metadata(2., [fx,fy], 30., side=query['side'],
                                                                     resolution_scale=1., kernel_size=None)
                    if diagnostics.get('support_discarded_mass_before_renormalization',0) > 1e-6:
                        raise ValueError('ZEISS fixed reference shape support truncated')
                    rgb_kernel = np.repeat(kernel[None],3,0)
                k = np.asarray(rgb_kernel,np.float64)
                if k.ndim != 3 or k.shape[0] != 3 or not np.isfinite(k).all() or k.min() < 0:
                    raise ValueError('Frozen reference kernel must be nonnegative finite RGB')
                mass_error = float(np.max(abs(k.sum((-1,-2))-1)))
                if mass_error > 3e-5:
                    raise ValueError('Frozen reference kernel mass failed')
                kernel = k.mean(0); kernel /= kernel.sum()
                xy, sm = sample_kernel_area(kernel, 1-uv if side else uv)
                if sm['tiny_halo_fallback']:
                    raise ValueError('Reference pupil quadrature degenerated; circle fallback is not allowed')
                xy = xy.astype(np.float64); xy -= xy.mean(0)
                rms = float(np.sqrt(np.mean(np.sum(xy*xy,-1))))
                if rms < 1e-8:
                    raise ValueError('Reference PSF has no recoverable shape')
                xy /= rms
                if portrait:
                    xy = np.stack([xy[:,1],-xy[:,0]],-1)
                points[:,side,y,x] = xy
                native_rms.append(rms)
                errors.append({'kernel_mass_error':mass_error, 'sampling':sm})
                conditions.append({'side':'near' if side else 'far','photo_field_xy':[x-1,y-1],
                    'native_query':query,'native_kernel_shape':list(kernel.shape), 'native_kernel_sha256':array_sha(kernel),
                    'native_radial_rms_2k':rms,'native_discrete_kernel_rms_2k':sm['native_discrete_kernel_rms'],
                    'native_radial_rms_includes_pixel_area':True,'diagnostics':diagnostics})
                if progress:
                    progress(100*len(conditions)/18, f'固定研究形状 {len(conditions)}/18')
    coeff, lower = field_coefficients(points)
    meta = {'schema':SCHEMA,'lens_id':lens_id,'samples':samples,'reference':REFERENCE,
        'lens_artifacts_sha256':hashes, 'query_conditions':conditions, 'checks':errors,
        'reference_shape_sha256':array_sha(points), 'reference_native_RMS_range_2k':[min(native_rms),max(native_rms)],
        'field_squared_RMS_lower_bound':lower, 'field_reference_grid':'full normalized native reference field 3x3',
        'native_sensor_reference_mm': [36.,None] if kind == 'canon' else [30.,20.] if kind == 'cooke' else None,
        'native_sensor_short_edge_calibrated': kind == 'cooke',
        'Canon_native_short_edge_note': 'Only the 36mm long-edge convention is registered; normalized fields do not establish a 24mm short edge' if kind == 'canon' else None,
        'sensor_reference_is_current_photo_crop':False,'normalized_field_transfer_is_calibrated':False,
        'portrait_reference_rotation_applied':bool(portrait), 'field_shape_interpolation':'bilinear pupil quantiles; exactly renormalized radial RMS at each query',
        'requested_aperture_changes_reference_shape':False,'requested_focus_changes_reference_shape':False,
        'native_reference_centroids_removed':True, 'native_reference_width_removed':True,
        'reference_pixel_reconstruction':'unit-square piecewise-constant density; continuous CDF pixel-area quadrature',
        'native_texel_centres_are_not_delta_spikes':True,
        'reference_pixel_area_is_new_measured_optics':False,
        'source_core_separated_from_defocus':False,'separate_in_focus_core_added':False,
        'colour_policy':'mean of unit-mass RGB kernels; achromatic unit gain',
        'joint_pupil_mapping_measured':False, 'true_target_lens_PSF':False,
        'ZEISS_focus_side_supervised':False if kind == 'scene' else None,
        'source_evidence': ('processed JPEG incremental learned response, not measured lens-only PSF' if kind == 'canon' else
            'published numerical 50mm triplet, not measured commercial Cooke' if kind == 'cooke' else
            'sparse observed effective shapes; full 3x3 fields include extrapolation outside observed support'),
        'shape_inference_device':'cpu','new_training_steps':0,'code_sha256':sha(__file__)}
    return {'unit_shapes':points,'field_rms_coefficients':coeff,'field_squared_rms_lower_bound':lower}, meta


def build_bank(profile, inverse_depth, focus_m, cfg, long_edge):
    """Three depth nodes suffice: each side has one frozen shape and linear size."""
    d = np.asarray(inverse_depth,np.float32)
    if d.ndim != 2 or not np.isfinite(d).all() or np.any(d <= 0):
        raise ValueError('Expected positive finite inverse depth HW')
    fd = 0. if focus_m == 0 else 1/float(focus_m)
    lo, hi = min(float(d.min()),fd), max(float(d.max()),fd)
    nodes = np.unique(np.array([lo,fd,hi],np.float64))
    if len(nodes) == 1:
        nodes = np.array([0.,fd]) if fd else np.array([0.,.01])
    # Reciprocal round trips can differ by one float64 ulp at an actual
    # float32 scene endpoint. Such nodes collapse after storage and used to
    # fail the renderer's strictly-increasing contract. Touch only this case,
    # retaining exact requested focus for its zero-radius node; ordinary
    # accepted banks remain bitwise unchanged.
    if np.any(np.diff(nodes.astype(np.float32)) <= 0):
        unique32 = np.unique(nodes.astype(np.float32))
        focus32 = np.float32(fd)
        nodes = np.array([fd if node == focus32 else float(node) for node in unique32],np.float64)
        if len(nodes) == 1:
            nodes = np.array([0.,fd]) if fd else np.array([0.,.01])
    if np.any(np.diff(nodes.astype(np.float32)) <= 0):
        raise ArithmeticError('Cannot construct a strictly increasing float32 optical depth grid')
    rms = geometric_rms(nodes, focus_m, cfg, long_edge)
    target = geometric_rms(d, focus_m, cfg, long_edge).astype(np.float32)
    if float(rms.max()) > 180:
        raise ValueError('Requested geometric RMS exceeds 180 native pixels; no silent blur clamp')
    p = np.asarray(profile['unit_shapes'],np.float32)
    coeff, lower = field_coefficients(p)
    lut = np.stack([p[:,int(node>fd)]*float(radius) for node,radius in zip(nodes,rms)],axis=1)
    return {'nodes':nodes.astype(np.float32), 'lut':lut.astype(np.float32), 'focus_diopters':fd,
        'unit_shapes':p,'field_rms_coefficients':coeff,'field_squared_rms_lower_bound':lower,
        'target_rms_native_px':target,'depth_node_target_rms_native_px':rms.astype(np.float32)}

