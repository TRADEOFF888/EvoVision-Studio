"""Shape-preserving display-domain RGB curves shared by input and export."""
from __future__ import annotations
import copy
import math
import numpy as np
from scipy.interpolate import PchipInterpolator

CHANNELS=('master','red','green','blue')
IDENTITY={key:[[0.,0.],[1.,1.]] for key in CHANNELS}


def validate(value=None):
    if value is None:return copy.deepcopy(IDENTITY)
    if not isinstance(value,dict) or set(value)-set(CHANNELS):raise ValueError('RGB曲线只支持master/red/green/blue四个通道。')
    result={}
    for key in CHANNELS:
        points=value.get(key,IDENTITY[key])
        if not isinstance(points,(list,tuple)) or not 2<=len(points)<=64:raise ValueError(key+'曲线需要2–64个控制点。')
        parsed=[]
        for point in points:
            if not isinstance(point,(list,tuple)) or len(point)!=2:raise ValueError('曲线控制点需要[x,y]。')
            if any(type(v) not in (float,int) or not math.isfinite(v) or not 0<=v<=1 for v in point):raise ValueError('曲线坐标必须是0到1的有限数值。')
            parsed.append([float(point[0]),float(point[1])])
        if parsed[0][0]!=0 or parsed[-1][0]!=1 or any(a[0]>=b[0] for a,b in zip(parsed,parsed[1:])):raise ValueError('曲线x必须严格递增，并包含0和1端点。')
        result[key]=parsed
    return result


def identity(curves):return all(all(x==y for x,y in curves[key]) for key in CHANNELS)


def _map(values,points):
    if all(x==y for x,y in points):return values.copy()
    points=np.asarray(points,np.float64)
    interpolator=PchipInterpolator(points[:,0],points[:,1],extrapolate=False)
    mapped=np.clip(interpolator(np.clip(values,0,1)),0,1)
    # Above-white remains relative headroom. The endpoint shifts its baseline;
    # identity never encodes/decodes and therefore retains exact input bytes.
    return mapped+np.maximum(values-1,0)


def apply(rgb,value=None):
    curves=validate(value);a=np.asarray(rgb)
    if a.ndim!=3 or a.shape[-1]!=3 or not np.isfinite(a).all() or a.min()<0:raise ValueError('曲线输入需要有限、非负的线性RGB。')
    if identity(curves):return a.copy(),{'identity':True,'curves':curves,'domain':'sRGB_display','order':'master_then_RGB'}
    encoded=np.where(a<=.0031308,12.92*a,1.055*np.maximum(a,0)**(1/2.4)-.055).astype(np.float64)
    result=_map(encoded,curves['master'])
    for index,key in enumerate(CHANNELS[1:]):result[...,index]=_map(result[...,index],curves[key])
    linear=np.where(result<=.04045,result/12.92,((result+.055)/1.055)**2.4)
    return linear.astype(np.float32),{'identity':False,'curves':curves,'domain':'sRGB_display','order':'master_then_RGB','interpolation':'PCHIP shape-preserving cubic Hermite; no interval overshoot','above_white':'preserve encoded positive residual above endpoint'}
