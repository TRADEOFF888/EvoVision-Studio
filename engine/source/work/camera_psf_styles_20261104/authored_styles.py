"""Eight authored, achromatic image-space PSF distributions.

These describe selected bokeh/core/tail characteristics, not measured lens
replicas. They never grade RGB, reconstruct a scene, alter blur strength or
add a finishing filter. Every pupil is centred with radial RMS exactly one.
The same central profile is used at every field and on both defocus sides;
in particular, the final style does not claim to simulate Petzval swirl.
"""
from pathlib import Path
import math
import sys
import numpy as np
from scipy.integrate import cumulative_trapezoid
from scipy.stats import qmc

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'work/camera_unified_20261103'))
import unified_optics as optical

SCHEMA = 'authored_cinema_PSF_styles_v2_20261104'
SEED = 20261104
TAIL_INTENSITY_CUTOFF = 1e-12

# Mixture weights denote integrated radial energy BEFORE a declared rim
# multiplier. No component is a delta or a negative sharpening lobe.
STYLES = {
    'cinema_silk': {
        'name': '大画幅柔润', 'family': 'modern_cinema',
        'description': '平顺主体能量配少量宽尾，突出柔润过渡；不改变照片色彩。',
        'components': [[.95, 3.4, 1.], [.05, 2., 2.8]],
        'rim': 0., 'polygon': 0., 'polygon_blades': 0,
        'axis_ratio': 1., 'ellipse_angle_deg': 0.,
        'inspiration_scope': '现代大画幅电影镜头的平顺散景取向；非任何具体镜头实测。',
    },
    'precision_round': {
        'name': '现代精密圆斑', 'family': 'modern_cinema',
        'description': '较均匀的圆形光斑主体与连续软边，轮廓明确；没有硬圆盘截断。',
        'components': [[1., 12., 1.]],
        'rim': 0., 'polygon': 0., 'polygon_blades': 0,
        'axis_ratio': 1., 'ellipse_angle_deg': 0.,
        'inspiration_scope': '现代校正型电影镜头的规整光斑取向；非解析力或MTF复刻。',
    },
    'classic_round': {
        'name': '经典柔圆', 'family': 'classic_cinema',
        'description': '中心逐渐衰减并带连续长尾，焦外细节向外缓慢融合。',
        'components': [[1., 1.25, 1.]],
        'rim': 0., 'polygon': 0., 'polygon_blades': 0,
        'axis_ratio': 1., 'ellipse_angle_deg': 0.,
        'inspiration_scope': '经典球面电影镜头的柔和散景取向；不包含品牌色彩或透视变化。',
    },
    'portrait_bloom': {
        'name': '人像微光', 'family': 'portrait_cinema',
        'description': '有限宽度的细致核心加弱宽尾，形成轻微扩散感；不是清晰原图叠糊图。',
        'components': [[.88, 4., .72], [.12, 2., 3.2]],
        'rim': 0., 'polygon': 0., 'polygon_blades': 0,
        'axis_ratio': 1., 'ellipse_angle_deg': 0.,
        'inspiration_scope': '人像电影镜头的温和核心/宽尾能量取向；不声称真实眩光或柔光镜复刻。',
    },
    'hex_cinema': {
        'name': '圆润六叶', 'family': 'cinema_iris',
        'description': '近似平顶六叶光斑与连续软边，叶片形状明确，适合有形状的焦外点光源。',
        'components': [[1., 18., 1.]],
        'rim': 0., 'polygon': 1., 'polygon_blades': 6,
        'axis_ratio': 1., 'ellipse_angle_deg': 0.,
        'inspiration_scope': '电影镜头收光圈后的多叶光斑取向；不是某个镜头的真实叶片机构。',
    },
    'octa_vintage': {
        'name': '复古八叶', 'family': 'vintage_iris',
        'description': '圆角八边形与温和边缘能量增强，保留中心能量，避免空心硬环。',
        'components': [[1., 8.5, 1.]],
        'rim': 1.2, 'rim_radius': .83, 'rim_width': .16,
        'polygon': .96, 'polygon_blades': 8, 'polygon_rotation_deg': 22.5,
        'axis_ratio': 1., 'ellipse_angle_deg': 0.,
        'inspiration_scope': '复古球面光学的多叶与弱边缘强调取向；不声称年代镜头完整复刻。',
    },
    'anamorphic_soft': {
        'name': '宽银幕柔椭圆', 'family': 'anamorphic_inspired',
        'description': '竖向柔椭圆光斑，主轴比例约1.7；同径向RMS下横纵虚化宽度不同。',
        'components': [[.98, 4., 1.], [.02, 2., 2.]],
        'rim': 0., 'polygon': 0., 'polygon_blades': 0,
        'axis_ratio': 1.7, 'ellipse_angle_deg': 90.,
        'inspiration_scope': '变形宽银幕镜头的竖椭圆散景取向；不变形画面、不添加蓝色耀斑。',
    },
    'vintage_oval': {
        'name': '复古斜椭圆', 'family': 'stylized_vintage',
        'description': '倾斜30度的轻椭圆光斑和宽缓肩部，提供方向感；没有伪称旋转散景。',
        'components': [[1., 3., 1.]],
        'rim': .65, 'rim_radius': .86, 'rim_width': .20,
        'polygon': .28, 'polygon_blades': 8,
        'axis_ratio': 1.3, 'ellipse_angle_deg': 30.,
        'inspiration_scope': '复古方向性光斑的自研造型；中央斜椭圆不等于Petzval旋焦、猫眼或彗差。',
    },
}

COMMON_LIMITS = [
    'Authored achromatic intensity distributions, not extracted optical measurements or named-lens replicas.',
    'Radial RMS is held equal; elliptical profiles still have different horizontal/vertical and principal-axis widths.',
    'Spatially constant central PSF only; no field-dependent cat-eye, swirl, coma, breathing, distortion or depth-sign transition.',
    'No colour-response, coating spectrum, flare ghosts, streak flare or sensor/film response is inferred here.',
    'Weak wide tails can make fine detail softer at equal RMS; shape distinction is not evidence of better photo quality.',
]

for _style in STYLES.values():
    _style.update(field_compression=0., field_variation_enabled=False,
                  reference_lens_replication_claimed=False,
                  limitation='中央解析风格；强虚化边缘仍须实拍否决检查。椭圆风格需同时看两轴宽度。')


def _inverse_cdf(x, density, u):
    mass = np.r_[0., cumulative_trapezoid(density, x)]
    if not np.isfinite(mass).all() or mass[-1] <= 0:
        raise ArithmeticError('Nonpositive authored distribution mass')
    mass /= mass[-1]
    return np.interp(u, mass, x)


def _radial_distribution(spec):
    end = max(scale * (-math.log(TAIL_INTENSITY_CUTOFF))**(1/power)
              for weight,power,scale in spec['components'])
    r = np.linspace(0., end, 65537, dtype=np.float64)
    density = np.zeros_like(r)
    for weight,power,scale in spec['components']:
        component = r*np.exp(-(r/scale)**power)
        mass = np.trapezoid(component, r)
        density += weight*component/mass
    if spec.get('rim', 0):
        density *= 1+spec['rim']*np.exp(-.5*((r-spec.get('rim_radius', .85))/spec.get('rim_width', .16))**2)
    return r, density


def center_pupils(style, n=1024):
    """Return deterministic float32 Nx2 offsets, zero centre and unit radial RMS."""
    if style not in STYLES or type(n) is not int or n < 16 or n & (n-1):
        raise ValueError('Known authored style and power-of-two samples >=16 required')
    s = STYLES[style]
    uv = qmc.Sobol(2, scramble=True, seed=SEED).random_base2(int(math.log2(n))-1)
    theta = np.linspace(0., 2*np.pi, 32769, dtype=np.float64)
    blades = s['polygon_blades']
    if blades:
        rotation = np.deg2rad(s.get('polygon_rotation_deg', 0.))
        folded = (theta-rotation+np.pi/blades)%(2*np.pi/blades)-np.pi/blades
        polygon = np.cos(np.pi/blades)/np.cos(folded)
        boundary = 1-s['polygon']+s['polygon']*polygon
    else:
        boundary = np.ones_like(theta)
    # Angular mass accounts for area when the radial profile is deformed by a
    # polygon boundary; this is not equal-angle sampling of bright vertices.
    angles = _inverse_cdf(theta, boundary**2, uv[:,0])
    b = np.interp(angles, theta, boundary)
    r, density = _radial_distribution(s)
    radii = _inverse_cdf(r, density, uv[:,1])*b
    xy = np.stack([np.cos(angles)*radii, np.sin(angles)*radii], -1)
    ratio = float(s['axis_ratio']);angle = np.deg2rad(s['ellipse_angle_deg'])
    transform = np.array([[np.cos(angle),-np.sin(angle)],
                          [np.sin(angle), np.cos(angle)]]) @ np.diag([np.sqrt(ratio),1/np.sqrt(ratio)])
    xy = xy @ transform.T
    xy = np.concatenate([xy,-xy])
    xy -= xy.mean(0)
    xy /= np.sqrt(np.mean(np.sum(xy*xy,axis=-1)))
    return xy.astype(np.float32)


def pupil_statistics(points):
    """Finite quadrature diagnostics; axis widths are not hidden by equal RMS."""
    p = np.asarray(points,np.float64)
    c = p.mean(0);q = p-c
    covariance = q.T@q/len(q)
    values,vectors = np.linalg.eigh(covariance)
    major = vectors[:,-1]
    radial = np.linalg.norm(q,axis=-1)
    return {'sample_mass':1.,'centroid_xy':c.tolist(),
            'radial_RMS':float(np.sqrt(np.mean(radial*radial))),
            'axis_RMS_xy':np.sqrt(np.diag(covariance)).tolist(),
            'principal_axis_RMS_minor_major':np.sqrt(values).tolist(),
            'principal_axis_ratio':float(np.sqrt(values[-1]/values[0])),
            'major_axis_angle_deg_mod180':float(np.rad2deg(np.arctan2(major[1],major[0]))%180),
            'radius_quantiles':{str(q):float(np.percentile(radial,q)) for q in [10,50,80,90,95,99,100]},
            'energy_outside_radius2':float(np.mean(radial>2)),
            'fourth_radial_moment':float(np.mean(radial**4))}


def profile(style, n=1024):
    points = center_pupils(style,n)
    bank = np.broadcast_to(points[:,None,None,None,:],(n,2,3,3,2)).copy()
    coefficients,lower = optical.field_coefficients(bank)
    meta = {'schema':SCHEMA,'style_id':style,**STYLES[style],
            'samples':n,'unit_shapes_sha256':optical.array_sha(bank),
            'code_sha256':optical.sha(__file__),
            'native_lens_sample_extraction':False,'trained_model_used':False,
            'unit_energy':True,'nonnegative_intensity':True,'same_RGB_kernel':True,
            'centred':True,'near_far_shapes_identical':True,
            'central_PSF_constant_across_field':True,
            'RMS_gauge':'equal radial RMS; ellipse axis RMS and principal widths disclosed separately',
            'sample_rule':'continuous nonnegative radial-mixture CDF and polygon-area angle CDF; antithetic Sobol',
            'sample_seed':SEED,'tail_intensity_cutoff':TAIL_INTENSITY_CUTOFF,
            'delta_core_used':False,'negative_lobes':False,
            'pupil_statistics':pupil_statistics(points),'limits':COMMON_LIMITS}
    return {'unit_shapes':bank,'field_rms_coefficients':coefficients,
            'field_squared_rms_lower_bound':lower},meta
