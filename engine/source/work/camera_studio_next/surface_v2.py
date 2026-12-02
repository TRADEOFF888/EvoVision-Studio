"""Original-photo RGB through the frozen V2 depth-surface compositor.

This adapter changes the operator, not the observed colours. A scalar metric
depth has already been repaired upstream using W. No semantic cutout, inferred
hidden RGB, scene reprojection or final source-colour mix is introduced here.
Only the spatially constant central authored pupil has been cross-validated;
field-dependent optics are deliberately not inferred by this adapter.
"""
from pathlib import Path
import hashlib
import math
import sys
import time
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT/'work/compositor'
for _path in (APP, ROOT/'work/camera_unified_20261103'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
from m2.depth_composition import build_depth_plan, compose_torch, PROTOCOL_V2
from unified_optics import geometric_rms, array_sha

IDENTITY = 'photo_original_rgb_surface_v2_v1'
LIMITS = {'max_long_edge_px': 2048, 'max_pixels': 2048*2048,
          'max_target_RMS_px': 180., 'max_kernel_side_px': 1025,
          'max_unique_kernel_bytes': 256*1024*1024}


class SurfaceV2ResourceError(ValueError):
    """Explicit work-budget failure; no hidden resize, clipping or fallback."""


def _sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _stats(values):
    return {str(q): float(np.percentile(values, q)) for q in (0, 1, 50, 90, 95, 99, 100)}


def _plain(value):
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _number(value, name, lo, hi):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(name+' 必须是数值。')
    x = float(value)
    if not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError(name+' 超出允许范围。')
    return x


def _settings(value):
    if not isinstance(value, dict):
        raise ValueError('V2 成像参数必须是字典。')
    return {'f_mm': _number(value.get('f_mm', value.get('focal_mm', 50)), '焦距', 8, 300),
            'N': _number(value.get('N', value.get('aperture', 8)), '光圈', .95, 32),
            'sensor_long_mm': _number(value.get('sensor_long_mm', 36), '画幅长边', 3, 70),
            'blur_strength': _number(value.get('blur_strength', 1), '虚化倍率', 0, 4)}


def _hat(d, nodes, i):
    left = np.ones_like(d) if i == 0 else (d-nodes[i-1])/(nodes[i]-nodes[i-1])
    right = np.ones_like(d) if i == len(nodes)-1 else (nodes[i+1]-d)/(nodes[i+1]-nodes[i])
    return np.clip(np.minimum(left, right), 0, 1)


def _kernel(points, radius):
    """Bilinear deposition, same sign and common origin as grid-sample PSF."""
    q = points*float(radius)
    pad = int(np.ceil(np.max(np.abs(q))))+1 if radius else 0
    k = np.zeros((2*pad+1, 2*pad+1), np.float64)
    ix = np.floor(q[:, 0]).astype(np.int64)
    iy = np.floor(q[:, 1]).astype(np.int64)
    u, v = q[:, 0]-ix, q[:, 1]-iy
    for dx, dy, weight in ((0, 0, (1-u)*(1-v)), (1, 0, u*(1-v)),
                           (0, 1, (1-u)*v), (1, 1, u*v)):
        ok = weight > 0
        np.add.at(k, (iy[ok]+dy+pad, ix[ok]+dx+pad), weight[ok]/len(q))
    k = (k/k.sum()).astype(np.float32)
    return np.broadcast_to(k, (3, *k.shape)).copy()


def _moments(kernel):
    k = np.asarray(kernel[0], np.float64)
    r = k.shape[0]//2
    yy, xx = np.mgrid[-r:r+1, -r:r+1]
    mass = float(k.sum())
    mx, my = float((k*xx).sum()/mass), float((k*yy).sum()/mass)
    second = float((k*(xx*xx+yy*yy)).sum()/mass)
    return {'mass': mass, 'centroid_xy': [mx, my], 'raw_second_moment_px2': second,
            'radial_RMS_px': float(np.sqrt(max(0, second-mx*mx-my*my))),
            'kernel_size': int(k.shape[0])}


def render(rgb, depth_m, focus_m, settings, profile, *, device='cuda', progress=None):
    """Return float32 HWC output, JSON-safe metadata and three HW maps.

    Maps are ``target_rms``, ``effective_bank_rms`` and ``surface_labels``.
    ``settings`` accepts focal_mm/aperture or f_mm/N aliases. Native image
    geometry is retained; output size reduction belongs to the caller.
    """
    started = time.perf_counter()
    notify = lambda percent, message: progress(percent, message) if progress else None
    rgb = np.asarray(rgb, np.float32)
    depth = np.asarray(depth_m, np.float32)
    if depth.ndim != 2 or min(depth.shape) < 5 or rgb.shape != (*depth.shape, 3):
        raise ValueError('V2 需要尺寸相同的 RGB H×W×3 和米制距离 H×W，长宽至少 5 像素。')
    if (not np.isfinite(rgb).all() or rgb.min() < 0 or rgb.max() > 1 or
            not np.isfinite(depth).all() or depth.min() <= 0):
        raise ValueError('V2 需要有限的原片线性 RGB [0,1] 和正米制距离。')
    if max(depth.shape) > LIMITS['max_long_edge_px'] or depth.size > LIMITS['max_pixels']:
        raise SurfaceV2ResourceError('V2 当前原生处理上限为长边 2048 像素；没有自动缩图。')
    if device not in ('cpu', 'cuda'):
        raise ValueError('V2 计算设备只能是 cpu 或 cuda。')
    focus = _number(focus_m, '对焦距离', .05, 10000)
    cfg = _settings(settings)
    shapes = np.asarray(profile.get('unit_shapes'), np.float32) if isinstance(profile, dict) else np.empty(0)
    if (shapes.ndim != 5 or shapes.shape[1:] != (2, 3, 3, 2) or len(shapes) < 16 or
            not np.isfinite(shapes).all()):
        raise ValueError('V2 需要经过验证的自研近/远 3×3 孔径样本。')
    if not np.array_equal(shapes[:, 0], shapes[:, 1]):
        raise ValueError('V2 原片适配仅支持近远形状相同的自研 PSF，不接受深度符号切换镜头形状。')
    samples = settings.get('samples', len(shapes))
    if type(samples) is not int or samples != len(shapes):
        raise ValueError('V2 参数采样数必须与实际孔径样本数相同。')
    points = shapes[:, 0, 1, 1].astype(np.float64)
    pupil_rms = float(np.sqrt(np.mean(np.sum(points*points, axis=1))))
    if abs(points.mean(0)).max() > 2e-6 or abs(pupil_rms-1) > 2e-6:
        raise ValueError('V2 中央 PSF 必须已居中并归一至单位径向 RMS；没有隐藏缩放。')
    notify(5, '原片 RGB + 实际米制距离 → 共同中央 PSF')
    d = np.ascontiguousarray(1/depth, np.float32)
    fd = 1/focus
    target = geometric_rms(d, focus, cfg, max(depth.shape))
    if float(target.max()) > LIMITS['max_target_RMS_px']:
        raise SurfaceV2ResourceError('目标光斑超过 V2 当前 180 原生像素 RMS 上限；没有自动减弱虚化。')
    plan = build_depth_plan(d, focus_diopters=fd, depth_layers=7, tile_nodes=3,
                            protocol=PROTOCOL_V2, scene_conditions=None)
    nodes = plan['centres']
    radii = geometric_rms(nodes, focus, cfg, max(depth.shape))
    pupil_extent = float(np.max(np.abs(points)))
    sizes = [2*(int(np.ceil(pupil_extent*float(r)))+1)+1 if r else 1 for r in radii]
    bytes_required = sum(3*side*side*4 for side in sizes)
    if max(sizes) > LIMITS['max_kernel_side_px'] or bytes_required > LIMITS['max_unique_kernel_bytes']:
        raise SurfaceV2ResourceError('本次 V2 光斑核超出当前显存工作预算；请减小焦距或收小光圈。没有截断核或减少采样。')
    kernels = [_kernel(points, r) for r in radii]
    moments = [_moments(k) for k in kernels]
    for i, m in enumerate(moments):
        m.update(diopters=float(nodes[i]), target_continuous_RMS_px=float(radii[i]),
                 raster_RMS_minus_continuous_px=float(m['radial_RMS_px']-radii[i]))
    second, mx, my, partition = [np.zeros(depth.shape, np.float64) for _ in range(4)]
    for i, m in enumerate(moments):
        hat = _hat(d, nodes, i)
        partition += hat
        second += hat*m['raw_second_moment_px2']
        mx += hat*m['centroid_xy'][0]
        my += hat*m['centroid_xy'][1]
    if np.max(abs(partition-1)) > 3e-6:
        raise ArithmeticError('V2 深度插值权重不守恒，已停止成像。')
    effective = np.sqrt(np.maximum(second-mx*mx-my*my, 0))
    notify(25, '旧 V2 表面内 PSF 插值及前后覆盖积分；保持原片颜色')
    strict_identity = not np.any(target)
    if strict_identity:
        out = rgb.copy()
        old_meta = {'coverage_min': 1., 'coverage_max': 1., 'used_tile_layer_pairs': 0,
                    'depth_layers_actual': int(len(nodes)), 'composition': 'whole_image_zero_defocus_identity'}
    else:
        import torch
        try:
            with torch.inference_mode():
                source_t = torch.from_numpy(rgb.transpose(2, 0, 1).copy()).to(device)
                d_t = torch.from_numpy(d.copy()).to(device)
                quality = torch.ones((1, *d.shape), dtype=torch.float32, device=device)
                unique_t = [torch.from_numpy(k).to(device) for k in kernels]
                all_t = [k for _ in plan['tiles'] for k in unique_t]
                result, old_meta = compose_torch(source_t, d_t, quality, all_t, plan,
                                                  quality_conservative=False)
                out = result.permute(1, 2, 0).cpu().numpy().copy()
                del source_t, d_t, quality, unique_t, all_t, result
        except torch.cuda.OutOfMemoryError as exc:
            raise SurfaceV2ResourceError('V2 本次成像显存不足，任务已停止；没有自动降采样、减弱虚化或回填原片。') from exc
    if not np.isfinite(out).all() or out.min() < -1e-6 or out.max() > 1+1e-5:
        raise ArithmeticError('V2 输出出现无效数值，已停止保存。')
    coverage_min = float(old_meta['coverage_min'])
    if not math.isfinite(coverage_min) or coverage_min <= 1e-7:
        raise ArithmeticError('V2 出现支持不足区域，不能确认原片兜底为零；已停止保存，未静默回填。')
    meta = {
        'operator': IDENTITY, 'renderer_identity': IDENTITY,
        'composition_protocol': PROTOCOL_V2, 'device': device,
        'historical_compositor_called_unchanged': not strict_identity,
        'algebraic_central_tile_collapse': False,
        'historical_plan_spatial_tiles_collapsed': False,
        'strict_identity': strict_identity,
        'code_sha256': _sha(__file__),
        'historical_source_SHA256': _sha(APP/'m2/depth_composition.py'),
        'historical_geometry_SHA256': _sha(APP/'m2/depth_surfaces.py'),
        'source_RGB_sha256': array_sha(rgb), 'used_depth_sha256': array_sha(depth),
        'source_split': 'depth-derived discrete source surfaces inside frozen V2; no semantic cutout',
        'original_RGB_only': True, 'RGB_global_grade': False,
        'V4_foreground_background_colour_prediction': False, 'scene_reprojection': False,
        'quality_conservative': False, 'quality_input_all_ones': True,
        'quality_RGB_blend': False, 'W_role': 'upstream_depth_repair_only',
        'finish_smoothing': False, 'geometry_settings': {**cfg, 'focus_m': focus},
        'native_shape_hw': list(depth.shape), 'samples': len(points),
        'central_PSF_constant_across_field': True,
        'PSF': {'samples': len(points), 'pupil_RMS': pupil_rms,
                'pupil_centroid_xy': points.mean(0).tolist(), 'nodes': moments,
                'unit_central_points_sha256': array_sha(points.astype(np.float32)),
                'rasterization': 'bilinear_mass_deposition_of_same_continuous_offsets',
                'RGB_same_kernel': True, 'kernel_origin': 'common_RGB_K//2',
                'field_variation_enabled': False,
                'bilinear_reconstruction_footprint_included_in_discrete_moments': True},
        'plan': {'depth_layers_requested': 7, 'tile_nodes': 3,
                 'actual_depth_knots': nodes.tolist(), 'active_spatial_tiles': len(plan['tiles']),
                 'surface_records': _plain(plan['surfaces']),
                 'surface_diagnostics': _plain(plan['surface_diagnostics']),
                 'sampling_diagnostics': _plain(plan['sampling_diagnostics']),
                 'scene_conditions': None},
        'RMS': {'target_percentiles_px': _stats(target),
                'effective_bank_percentiles_px': _stats(effective),
                'absolute_effective_minus_target_percentiles_px': _stats(abs(effective-target)),
                'signed_effective_minus_target_percentiles_px': _stats(effective-target),
                'identical_to_continuous_2D_kernel_distribution': False},
        'v2': _plain(old_meta),
        'fallback': {'coverage_threshold': 1e-7, 'proved_zero': True,
                     'pixel_count': 0, 'RGB_channel_count': 0,
                     'policy': 'reject result when coverage_min does not prove zero source fallback'},
        'work_budget': {**LIMITS, 'unique_kernel_bytes': bytes_required,
                        'max_kernel_side_used_px': max(sizes), 'native_processing': True,
                        'silent_resize_or_sample_reduction': False, 'RMS_or_kernel_clipping': False},
        'limits': ['Estimated scalar depth does not resolve mixed hair pixels or recover hidden background.',
                   'V2 retains depth thresholds, conditional watershed, small-region merging and hard source ownership.',
                   'f/8 reduces edge stress; it does not establish that strong-defocus hair is solved.',
                   'Kernel-mass interpolation can add a sharp core and wide tail between nodes.',
                   'Source-camera blur is retained; this is not optical deconvolution or a scene recapture.',
                   'Only the central authored PSF is enabled; field-dependent lens replication is not claimed.'],
        'output_min_max': [float(out.min()), float(out.max())],
        'training_steps': 0, 'API_calls': 0, 'seconds': time.perf_counter()-started,
    }
    maps = {'target_rms': target.astype(np.float32),
            'effective_bank_rms': effective.astype(np.float32),
            'surface_labels': plan['surface_labels'].astype(np.int16)}
    notify(100, 'V2 原片成像完成；距离、实际光斑与表面归属可查')
    return out.astype(np.float32, copy=False), meta, maps
