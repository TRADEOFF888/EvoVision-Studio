"""Original Re-Click focus_box estimator on the lens operator's resolved metric depth."""
import math

import numpy as np
from scipy.ndimage import gaussian_filter1d


def checked_box(value):
    if not isinstance(value, list) or len(value) != 4 or any(
            type(n) not in (int, float) or not math.isfinite(n) or not 0 <= n <= 1 for n in value):
        raise ValueError('选区坐标应为 0 到 1 之间的四个数。')
    if value[0] >= value[2] or value[1] >= value[3]:
        raise ValueError('选区为空。')
    return value


def response(depth, box):
    result = estimate(depth, box)
    if result['status'] != 'ok':
        return {'status': 'uncertain', 'message': result.get('reason', '主体深度分散') + '。请缩小框，或点选主体。'}
    return {'status': 'ok', 'focus_m': result['focus_m'], 'focus_xy': result['representative_xy'],
            'message': '已估算选区的主体距离。'}


def _quantile(values, weights, q):
    order = np.argsort(values, kind='stable')
    index = np.searchsorted(np.cumsum(weights[order]), q * weights.sum())
    return float(values[order[min(index, len(values) - 1)]])


def estimate(depth, box):
    depth = np.asarray(depth)
    if depth.ndim != 2 or min(depth.shape) < 2:
        raise ValueError('需要二维米制深度图')
    h, w = depth.shape
    coords = np.asarray(box, dtype=float)
    if coords.shape != (4,) or not np.isfinite(coords).all() or np.any((coords < 0) | (coords > 1)):
        raise ValueError('框坐标需要在0–1之间')
    x0, y0, x1, y1 = coords
    if x1 <= x0 or y1 <= y0:
        raise ValueError('框的边界顺序无效')
    if (x1-x0)*w < 8 or (y1-y0)*h < 8:
        return dict(status='rejected', reason='选区过小')
    dx, dy = x1-x0, y1-y0
    x = np.arange(max(0,int(x0*w)), min(w,math.ceil(x1*w)), max(1, math.ceil(dx*w/112)))
    y = np.arange(max(0,int(y0*h)), min(h,math.ceil(y1*h)), max(1, math.ceil(dy*h/112)))
    xx, yy = np.meshgrid(x,y)
    distances = depth[np.ix_(y,x)]
    valid = np.isfinite(distances) & (distances >= .05) & (distances <= 10000.)
    if valid.mean() < .70:
        return dict(status='rejected', reason='选区有效深度不足')
    px, py = (xx[valid]+.5)/w, (yy[valid]+.5)/h
    centered = ((px-(x0+x1)/2)/dx)**2 + ((py-(y0+y1)/2)/dy)**2
    weights = np.exp(-centered/(2*.29**2))
    z = np.log(distances[valid].astype(np.float64))
    # Search depth modes with relative (log-distance) bandwidth. A foreground
    # person and a far wall must not be averaged to an empty focal distance.
    step = .025
    edges = np.arange(math.floor(z.min()/step)-3,math.ceil(z.max()/step)+5) * step
    histogram = np.histogram(z, bins=edges, weights=weights)[0]
    density = gaussian_filter1d(histogram, sigma=2., mode='constant')
    peaks = np.where((density[1:-1]>=density[:-2]) & (density[1:-1]>=density[2:]) & (density[1:-1]>0))[0]+1
    if not len(peaks):return dict(status='rejected', reason='深度峰无法确定')
    candidates = []
    for peak in peaks:
        mode = (edges[peak]+edges[peak+1])/2
        support = abs(z-mode) < .115
        if support.any():
            candidates.append((float(weights[support].sum()/weights.sum()),mode,support))
    candidates.sort(key=lambda entry: entry[0], reverse=True)
    if not candidates:return dict(status='rejected', reason='深度缺少支持')
    best, mode, support = candidates[0]
    if best < .42 or any(score > best*.65 and abs(other-mode)>.19 for score,other,_ in candidates[1:]):
        return dict(status='rejected', reason='框内混有多个距离或背景占比太大', mode_support=round(best,3))
    center = centered < .14**2
    if center.any() and weights[center & support].sum() < .45*weights[center].sum():
        return dict(status='rejected', reason='中心与主体深度不一致，请缩小框', mode_support=round(best,3))
    z0 = _quantile(z[support],weights[support],.5)
    span = [math.exp(_quantile(z[support],weights[support],q)) for q in (.10,.90)]
    nearest = np.argmin(np.where(support,abs(z-z0)/.04+centered, np.inf))
    return dict(status='ok' if best >= .60 else 'review',focus_m=math.exp(z0), representative_xy=[float(px[nearest]),float(py[nearest])],
                subject_range_m=span,mode_support=round(best,3),
                source='selected visible depth mode; monocular conditional metres')
