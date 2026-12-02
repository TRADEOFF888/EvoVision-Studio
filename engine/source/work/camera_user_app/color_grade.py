"""Shared display-sRGB tone recipes, applied to nonnegative linear camera pixels."""
import json
import math
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator


CATALOG = Path(__file__).resolve().parent / 'src/color-grades.json'
RECIPES = {r['id']: r for r in json.loads(CATALOG.read_text('utf8'))}
_CURVES = {k: PchipInterpolator(*np.asarray(r['tone']).T) for k,r in RECIPES.items()}
_LUMA = np.asarray([.2126,.7152,.0722],np.float32)


def validate(value=None):
    value = {} if value is None else value
    if not isinstance(value,dict) or set(value)-{'id','strength'}:
        raise ValueError('调色预设设置无效。')
    key = value.get('id','none')
    if not isinstance(key,str) or key!='none' and key not in RECIPES:
        raise ValueError('未知调色预设。')
    s = value.get('strength',1)
    if type(s) not in (int,float) or not math.isfinite(s) or not 0 <= s <= 1:
        raise ValueError('调色预设强度需为0–1。')
    return {'id':key,'strength':float(s) if key!='none' else 1.}


def active(grade):
    return grade['id']!='none' and grade['strength']>0


def equivalent_settings(options):
    """Missing, cleared and zero-strength grades share the original pixel recipe."""
    normalized = dict(options)
    grade = validate(normalized.pop('color_grade', None))
    if active(grade):
        normalized['color_grade'] = grade
    return normalized


def _smooth(x):
    t = np.clip(x,0,1)
    return t*t*(3-2*t)


def apply(linear, value=None):
    grade = validate(value)
    if not active(grade):
        return linear
    image = np.asarray(linear, np.float32)
    result = np.empty_like(image)
    # Split-toning has several intermediate RGB arrays. Bound their combined
    # working set even for a full-size export alongside a running physical job.
    rows = max(1, 262144 // image.shape[1])
    for start in range(0, image.shape[0], rows):
        band = image[start:start+rows]
        result[start:start+rows] = _apply_band(band, RECIPES[grade['id']], grade['strength'])
    return result


def _apply_band(image, recipe, strength):
    y = image @ np.asarray(recipe['weights'],np.float32)
    encoded = np.where(y<=.0031308,12.92*y,1.055*np.power(y,1/2.4)-.055)
    mapped = np.asarray(_CURVES[recipe['id']](encoded.clip(0,1)),np.float32) + np.maximum(encoded-1,0)
    target = np.where(mapped<=.04045,mapped/12.92,((mapped+.055)/1.055)**2.4)
    if recipe['saturation']==0:
        colored = target[...,None]
    else:
        shadow = 1-_smooth((encoded-.12)/.58)
        highlight = _smooth((encoded-.38)/.58)
        stops = shadow[...,None]*np.asarray(recipe['shadows'],np.float32) + highlight[...,None]*np.asarray(recipe['highlights'],np.float32)
        weights = np.exp2(stops)
        mixed = np.maximum(y[...,None] + recipe['saturation']*(image-y[...,None]),0)
        # The tone curve can lift black. Give black the recipe's neutral tinted
        # direction; avoid replacing its luminance by zero during normalization.
        direction = np.where((y>0)[...,None],mixed,1) * weights
        lum = direction @ _LUMA
        colored = np.divide(direction,lum[...,None],out=np.ones_like(direction),where=lum[...,None]>0)*target[...,None]
    return (1-strength)*image + strength*colored
