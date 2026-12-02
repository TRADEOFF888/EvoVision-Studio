"""Select a focus distance from the photograph's visible metric depth."""
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from atomic_json import atomic_json


def _representative(depth, weights, xx, yy):
    # Choose an observed depth, including at a subject boundary with two layers.
    valid = weights > 0
    values, support = depth[valid], weights[valid]
    order = np.argsort(values, kind='stable')
    cumulative = np.cumsum(support[order], dtype=np.float64)
    distance = float(values[order[np.searchsorted(cumulative, cumulative[-1] * .5)]])
    x, y = xx[valid], yy[valid]
    dx = x - np.average(x, weights=support)
    dy = y - np.average(y, weights=support)
    # Locate an interior visible point on the chosen surface to show in the UI.
    i = np.argmin(abs(np.log(values / distance)) + dx * dx + dy * dy + .01 * (1-support/support.max()))
    return distance, [float(x[i]), float(y[i])]


def _face_regions(proxy):
    with Image.open(proxy) as image:
        gray = np.asarray(image.convert('L'))
    if min(gray.shape) < 32:
        return []
    h, w = gray.shape
    scale = min(1., 512 / max(h, w))
    gray = cv2.resize(gray, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA)
    h, w = gray.shape
    # Windows OpenCV file APIs cannot open some Unicode installation paths.
    cascade_path = Path(cv2.data.haarcascades) / 'haarcascade_frontalface_default.xml'
    if not cascade_path.is_file():
        return []
    storage = cv2.FileStorage(cascade_path.read_text('utf-8'), cv2.FILE_STORAGE_READ | cv2.FILE_STORAGE_MEMORY)
    try:
        cascade = cv2.CascadeClassifier()
        if not cascade.read(storage.getFirstTopLevelNode()):
            return []
    finally:
        storage.release()
    faces = cascade.detectMultiScale(cv2.equalizeHist(gray), scaleFactor=1.1, minNeighbors=6, minSize=(24,24))
    return [(x/w, y/h, width/w, height/h) for x,y,width,height in
            sorted(faces, key=lambda box: int(box[2]) * int(box[3]), reverse=True)]


def _foreground(depth, weights):
    valid = weights > .12
    if not valid.any():
        return None
    log_depth = np.log(depth)
    near, far = np.quantile(log_depth[valid], [.05,.80])
    if far - near < .25:
        return None
    h, w = depth.shape
    best_score, best_region = 0., None
    for split in (.25,.5,.75):
        mask = ((log_depth <= near + split * (far-near)) & valid).astype('uint8')
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        for label in range(1,count):
            x, y, width, height, pixels = stats[label]
            area = pixels / depth.size
            borders = int(x == 0) + int(y == 0) + int(x+width == w) + int(y+height == h)
            if not .035 <= area <= .55 or borders > 1 or width > .83*w:
                continue
            region = labels == label
            ring = cv2.dilate(region.astype('uint8'), np.ones((7,7),np.uint8)).astype(bool) & ~region & valid
            if np.count_nonzero(ring) < 12:
                continue
            separation = np.median(log_depth[ring]) - np.median(log_depth[region])
            if separation < .25:
                continue
            interior = cv2.distanceTransform(region.astype('uint8'), cv2.DIST_L2, 3)
            if interior.max() < 2:
                continue
            score = np.sqrt(area) * min(1.5,separation) * weights[region].mean()
            if score > best_score:
                best_score = score
                best_region = np.minimum(interior / interior.max() * 3, 1)
    return best_region


def decide(resolved, reliability, faces=()):
    # Bound the regional search, keeping registered depth and confidence samples together.
    h, w = resolved.shape
    stride = max(1, int(np.ceil(max(h,w) / 192)))
    rows = np.arange(min(stride//2,h-1), h, stride)
    cols = np.arange(min(stride//2,w-1), w, stride)
    xx, yy = np.meshgrid((cols+.5)/w, (rows+.5)/h)
    depth = resolved[np.ix_(rows,cols)]
    reliable = reliability[np.ix_(rows,cols)]
    valid = np.isfinite(depth) & (depth > 0)
    if not valid.any():
        raise ValueError('照片缺少可用的对焦深度。')
    # The physical lens accepts focus distances between 5 cm and 10 km.
    depth = np.clip(np.where(valid, depth, 1.), .05, 10000.)
    weights = np.where(valid, .05 + .95 * np.clip(np.nan_to_num(reliable),0,1), 0.)
    for x,y,width,height in faces:
        face = (abs(xx-x-.5*width)<.29*width) & (abs(yy-y-.48*height)<.24*height)
        if face.sum() < 3 or weights[face].mean() < .3:
            continue
        # A mixed near/far region is poor evidence for a detected face.
        supported = face & (weights > .12)
        low, high = np.quantile(depth[supported], [.2,.8])
        if high < 1.5 * low:
            distance, point = _representative(depth, weights*face, xx, yy)
            return distance, 'face', point
    subject = _foreground(depth, weights)
    if subject is not None:
        distance, point = _representative(depth, weights*subject, xx, yy)
        return distance, 'foreground', point
    # Bias the scene sample toward the mid-ground, away from sky and near frame edges.
    scene = np.exp(-.5 * (((xx-.5)/.4)**2 + ((yy-.59)/.23)**2))
    distance, point = _representative(depth, weights*scene, xx, yy)
    return distance, 'scene', point


def for_photo(folder, source_hash, arrays, proxy):
    from photo_analysis import entry_lock
    with entry_lock(folder, lambda *args: None):
        return _load_or_decide(folder, source_hash, arrays, proxy)


def _load_or_decide(folder, source_hash, arrays, proxy):
    # The image owns this choice across lens changes and preview resolutions.
    path = folder / 'autofocus-v1.json'
    try:
        saved = json.loads(path.read_text('utf-8'))
        distance, origin, xy = saved['distanceM'], saved['source'], saved['xy']
        if (saved['sha256'] == source_hash and origin in ('face','foreground','scene')
                and np.isfinite(distance) and .05 <= distance <= 10000 and len(xy)==2
                and all(np.isfinite(v) and 0 <= v <= 1 for v in xy)):
            return distance, origin, xy
    except (OSError, ValueError, KeyError, TypeError):
        pass
    distance, origin, xy = decide(arrays['resolved.npy'], arrays['reliability.npy'], _face_regions(proxy))
    atomic_json(path, dict(sha256=source_hash, distanceM=distance, source=origin, xy=xy))
    return distance, origin, xy
