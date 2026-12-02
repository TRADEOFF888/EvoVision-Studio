"""Complete missing background light for an out-of-focus foreground.

The private compositor reports its already integrated aperture coverage.
Only the unobserved fraction receives a low-frequency estimate from
visible, nearly focused background samples. All arithmetic is scene linear.
"""
import ast
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

import cv2
import numpy as np

VERSION = "observed-backdrop-coverage-v1"
_active = ContextVar("far_aperture_coverage", default=None)
_observer = ContextVar("far_aperture_observer", default=None)


def _capture(value):
    state = _active.get()
    if state is None:
        return
    if isinstance(value, np.ndarray):
        state["coverage"] = np.ascontiguousarray(value[...,0])
    else:
        state["coverage"] = value[0].detach().contiguous().cpu().numpy()


def instrument_source(source):
    if source.count("from far_coverage import _capture")==2:
        return source
    replacements = (
        ("    output = np.divide(colour, coverage, out=rgb.copy(), where=coverage > 1e-7)",
         "    from far_coverage import _capture\n    _capture(coverage)\n"),
        ("        output = torch.where(valid, colour / safe, rgb)",
         "        from far_coverage import _capture\n        _capture(coverage)\n"),
    )
    for old, prefix in replacements:
        if source.count(old) != 1:
            raise RuntimeError("Incompatible V2 aperture coverage interface")
        source = source.replace(old,prefix+old)
    return source


@contextmanager
def observe():
    """Expose the measured fields to isolated verification code."""
    observations = {}
    token = _observer.set(observations)
    try:
        yield observations
    finally:
        _observer.reset(token)


def _restore_hooks(composition):
    # Test harnesses can start with a loaded baseline instance. Recompile
    # just these two renderers from the same frozen, optimized source.
    if "_capture" in composition._compose_torch_v2.__code__.co_names:
        return
    import v6_gpu_optimizations
    path = Path(composition.__file__).resolve()
    source = v6_gpu_optimizations.optimize("work/compositor/m2/depth_composition.py",path.read_text("utf8"))
    tree = ast.parse(instrument_source(source),str(path))
    tree.body = [x for x in tree.body if isinstance(x,ast.FunctionDef) and
                 x.name in ("_compose_numpy_v2","_compose_torch_v2")]
    if len(tree.body) != 2:
        raise RuntimeError("V2 aperture coverage functions missing")
    exec(compile(tree,str(path),"exec"),composition.__dict__)


def _ramp(low, high, x):
    t=np.clip((x-low)/(high-low),0.,1.)
    return t*t*(3.-2.*t)


def _background(source, valid, levels):
    # A normalized pull/push estimate uses only visible, focused samples.
    # With constant visible background it reproduces that colour exactly.
    weight=valid.astype(np.float32)
    field=np.dstack((source*weight[...,None],weight))
    pyramid=[field]
    for _ in range(levels):
        if min(pyramid[-1].shape[:2])<=3:
            break
        pyramid.append(cv2.pyrDown(pyramid[-1]))
    filled=None
    for layer in reversed(pyramid):
        h,w=layer.shape[:2]
        support=layer[...,3:4]
        local=layer[...,:3] / np.maximum(support,1e-8)
        if filled is None:
            filled=local
        else:
            inherited=cv2.pyrUp(filled,dstsize=(w,h))
            trust=_ramp(.02,.38,support)
            filled=inherited+(local-inherited)*trust
    return np.clip(filled,0.,1.)


def _geometry(source, depth, focus, radius):
    delta = focus/depth - 1.
    # These must be farther than the nearby defocused surface and close to
    # focus. An in-focus foreground cannot receive invented far-side light.
    # Pixels in the interpolated depth transition can themselves appear to
    # be in focus. The measured coverage belongs to the aperture footprint,
    # not the source depth at this one integer coordinate. Borrow geometric
    # eligibility across the narrow sampling transition, never colour.
    vicinity=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(11,11))
    front_radius=cv2.dilate(np.where(delta>.30,radius,0.).astype(np.float32),vicinity)
    front_delta=cv2.dilate(delta,vicinity)
    eligible=(front_delta>.3)&(front_radius>2.5)
    if not eligible.any():
        return None
    support=(np.abs(delta)<.42)&(radius<np.maximum(2.,.17*float(front_radius[eligible].max())))
    support=cv2.erode(support.astype(np.uint8),np.ones((5,5),np.uint8))
    if int(support.sum())<12:
        return None
    distance=cv2.distanceTransform(1-support,cv2.DIST_L2,5)
    aperture_band=2.*front_radius+1.
    gate=_ramp(.30,.55,front_delta)*_ramp(2.5,5.,front_radius)
    gate*=1.-_ramp(.65,1.02,distance/np.maximum(aperture_band,1.))
    actual=gate>.0002
    if not np.any(actual):
        return None
    levels=max(2,int(np.ceil(np.log2(max(4.,float(distance[actual].max())*2.)))))
    back=_background(source,support,levels)
    # Compare low-frequency background estimates. Fine texture on a lawn is
    # compatible with a reliable mean colour, while large colour blocks
    # competing at this edge make the hidden local mean less certain.
    small=cv2.pyrDown(cv2.pyrDown(back))
    narrow=cv2.GaussianBlur(small,(0,0),1.25)
    broad=cv2.GaussianBlur(small,(0,0),4.0)
    disagreement=np.sqrt(np.mean((narrow-broad)**2,axis=2))/(.20+np.mean(narrow,axis=2))
    confidence=1.-.55*_ramp(.12,.45,cv2.resize(disagreement,dsize=(depth.shape[1],depth.shape[0])))
    gate*=confidence
    # A narrow mixed RGB sample can be assigned to the sharp background
    # even when some of its recorded colour came from the foreground.
    # Seek both sides of a strong depth step at native sample spacing.
    nr=(delta>.60)&(radius>4.5)
    rim=np.zeros_like(radius)
    if np.any(nr):
        # Exactly zero outside this intersection in the full-frame formula.
        falloff=1.-_ramp(.45,.79,radius/np.maximum(front_radius,.01))
        border=1.-_ramp(4.,7.,distance)
        idx=np.nonzero((gate>0.) & (falloff>0.) & (border>0.))
        if idx[0].size:
            weights=nr.astype(np.float32)
            weighted=cv2.GaussianBlur(np.dstack((source*weights[...,None],weights)),(13,13),2.5)[idx]
            front=weighted[:,:3]/np.maximum(weighted[:,3:4],1e-8)
            contrast=front-back[idx]
            squared=np.sum(contrast*contrast,axis=1)
            difference=source[idx]-back[idx]
            fraction=np.clip(np.sum(difference*contrast,axis=1)/np.maximum(squared,1e-8),0.,1.)
            residual=np.linalg.norm(difference-fraction[:,None]*contrast,axis=1)
            colour_match=1.-_ramp(.07,.28,residual/(np.sqrt(squared)+.05))
            values=falloff[idx].copy()
            values*=gate[idx]*_ramp(.01,.08,weighted[:,3])*_ramp(.045,.13,np.sqrt(squared))
            values*=colour_match*_ramp(.03,.18,fraction)
            rim[idx]=values*border[idx]
    return back,gate,rim,support,distance


def _complete(frame, geometry, coverage):
    if geometry is None:
        return frame,{"correctedPixels":0}
    back,gate,rim,support,distance=geometry
    weight=np.clip(1.-coverage,0.,1.)*gate
    output=frame+(back-frame)*weight[...,None]
    record={"correctedPixels":int(np.count_nonzero(weight>.0002)),"maxMissingWeight":float(weight.max()),
            "mixedEmitterPixels":int(np.count_nonzero(rim>.01)),
            "visibleBackgroundSamples":int(support.sum())}
    probe=_observer.get()
    if probe is not None:
        probe.update(weight=weight,background=back,support=support,distance=distance,rim=rim)
    return output,record


def install(surface, composition):
    _restore_hooks(composition)
    base=surface.render
    if getattr(base,"far_coverage_version",None)==VERSION:
        return
    @wraps(base)
    def render(rgb,depth_m,focus_m,settings,profile,**kwargs):
        radius=surface.geometric_rms(np.ascontiguousarray(1/depth_m,np.float32),
            focus_m,surface._settings(settings),max(depth_m.shape)).astype(np.float32,copy=False)
        geometry=_geometry(rgb,depth_m,float(focus_m),radius)
        emitted=rgb
        if geometry is not None:
            back,_,rim,_,_=geometry
            if np.any(rim):
                emitted=np.clip(rgb+(back-rgb)*rim[...,None],0.,1.)
            else:
                emitted=np.clip(rgb,0.,1.)
        state={}
        token=_active.set(state)
        try:
            frame,meta,maps=base(emitted,depth_m,focus_m,settings,profile,**kwargs)
        finally:
            _active.reset(token)
        coverage=state.get("coverage")
        record={"correctedPixels":0}
        probe=_observer.get()
        if coverage is not None:
            if probe is not None:
                probe.update(coverage=coverage,before=frame,radius=maps["target_rms"])
            frame,record=_complete(frame,geometry,coverage)
        meta={**meta,"far_background_coverage":{"version":VERSION,**record},
              "output_min_max":[float(frame.min()),float(frame.max())]}
        if record["correctedPixels"] or record.get("mixedEmitterPixels",0):
            meta["estimated_emitter_RGB_sha256"]=meta.get("source_RGB_sha256")
            meta["source_RGB_sha256"]=surface.array_sha(rgb)
            meta["V4_foreground_background_colour_prediction"]=True
            meta["original_RGB_only"]=False
        return frame,meta,maps
    render.far_coverage_version=VERSION
    surface.render=render
