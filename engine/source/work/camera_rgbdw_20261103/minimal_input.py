"""Five-channel original-photo input: metric Z, linear R/G/B, depth reliability.

Reliability is a local self-consistency heuristic, NOT calibrated probability,
alpha, coverage or a colour contribution weight. RGB is never attenuated by W.
"""
from pathlib import Path
import sys,time
import numpy as np
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'work/camera_2d_20261103'),str(ROOT/'work/camera_style_20261103')]
from direct_psf import filter_rgb
from style_psf import profile,optical

CHANNELS=['depth_m','R_linear','G_linear','B_linear','depth_reliability']
SCHEMA='original_photo_RGB_D_depth_reliability_5ch_v1'
RULE={'radius_px':3,'spatial_sigma_px':2.,'linear_RGB_sigma_per_channel':.04,'log_distance_sigma':.18,
      'weight_meaning':'local RGB-conditioned distance self-consistency, not a calibrated correctness probability'}

def validate(pixels):
 a=np.asarray(pixels)
 if a.ndim!=3 or a.shape[-1]!=5 or min(a.shape[:2])<2 or a.dtype!=np.float32:raise ValueError('Expected float32 H x W x 5')
 if not np.isfinite(a).all() or a[...,0].min()<=0:raise ValueError('Depth must be positive finite camera-Z metres')
 if a[...,1:4].min()<0 or a[...,1:4].max()>1:raise ValueError('Linear RGB must lie in [0,1]')
 if a[...,4].min()<0 or a[...,4].max()>1:raise ValueError('Reliability must lie in [0,1]')
 return a

def pack(rgb,depth,weight):
 rgb=np.asarray(rgb,np.float32);d=np.asarray(depth,np.float32);w=np.asarray(weight,np.float32)
 if d.shape!=rgb.shape[:2] or w.shape!=d.shape:raise ValueError('RGB/depth/weight dimensions differ')
 return validate(np.concatenate([d[...,None],rgb,w[...,None]],-1))

def local_weighted_median(rgb,log_depth,confidence=None,rule=None,tile_rows=64):
 """Colour-affinity weighted median; no semantic or visibility decisions."""
 rule={**RULE,**(rule or {})};radius=int(rule['radius_px']);h,w=log_depth.shape
 r=np.pad(rgb,((radius,radius),(radius,radius),(0,0)),mode='edge')
 d=np.pad(log_depth,((radius,radius),(radius,radius)),mode='edge')
 c=np.pad(confidence,((radius,radius),(radius,radius)),mode='edge') if confidence is not None else None
 output=np.empty_like(log_depth);supported=np.empty((h,w),bool)
 offsets=[(dy,dx) for dy in range(-radius,radius+1) for dx in range(-radius,radius+1)]
 for y0 in range(0,h,tile_rows):
  y1=min(y0+tile_rows,h);centre=rgb[y0:y1];depths=[];weights=[]
  for dy,dx in offsets:
   ys=slice(y0+radius+dy,y1+radius+dy);xs=slice(radius+dx,radius+dx+w)
   difference=((r[ys,xs]-centre)**2).sum(-1)
   affinity=np.exp(-difference/(6*rule['linear_RGB_sigma_per_channel']**2)-(dx*dx+dy*dy)/(2*rule['spatial_sigma_px']**2)).astype(np.float32)
   if c is not None:affinity*=c[ys,xs]
   depths.append(d[ys,xs]);weights.append(affinity)
  values=np.stack(depths);weights=np.stack(weights);order=np.argsort(values,axis=0)
  sorted_values=np.take_along_axis(values,order,axis=0);sorted_weights=np.take_along_axis(weights,order,axis=0)
  total=sorted_weights.sum(0);cs=np.cumsum(sorted_weights,axis=0)
  index=np.argmax(cs>=total[None]*.5,axis=0)[None]
  proposal=np.take_along_axis(sorted_values,index,axis=0)[0]
  ok=total>np.finfo(np.float32).tiny
  output[y0:y1]=np.where(ok,proposal,log_depth[y0:y1]);supported[y0:y1]=ok
 return output,supported

def estimate_reliability(rgb,depth,rule=None):
 rule={**RULE,**(rule or {})};d=np.asarray(depth,np.float32);logd=np.log(d)
 consensus,_=local_weighted_median(np.asarray(rgb,np.float32),logd,rule=rule)
 residual=logd-consensus
 reliability=np.exp(-.5*(residual/rule['log_distance_sigma'])**2).astype(np.float32)
 return reliability,{'rule':rule,'depth_model_confidence_available':False,
   'calibrated_probability':False,'semantic_mask_used':False,
   'no_penalty_for_depth_gradient_alone':True,
   'limitation':'A coherent but wrong depth surface may receive high weight. Valid thin structures with similar RGB may also be marked uncertain.'}

def resolve_depth(pixels,rule=None):
 """Only D is updated. W=1 gives exact original depth and RGB."""
 p=validate(pixels);d=p[...,0];rgb=p[...,1:4];w=p[...,4]
 if np.all(w==1):return d.copy(),{'all_one_weight_exact_identity':True,'unsupported_pixels':0,'RGB_changed':False}
 logd=np.log(d)
 proposed,supported=local_weighted_median(rgb,logd,w,rule)
 mixed=w*logd+(1-w)*proposed
 resolved=np.exp(mixed).astype(np.float32)
 resolved=np.where((w==1)|(~supported),d,resolved)
 return resolved,{'all_one_weight_exact_identity':False,'unsupported_pixels':int((~supported).sum()),
  'unsupported_rule':'keep original input depth; no invented distance',
  'RGB_changed':False,'colour_alpha_used':False,'depth_ordering_used':False,
  'depth_repair':'D = exp(W*log(D_original) + (1-W)*RGB-affinity reliable-neighbour median(logD))',
  'metric_units_retained':True,'per_image_depth_normalization':False}

def render_pixels(pixels,global_settings,style_profile=None,*,device='cuda',rule=None):
 p=validate(pixels);started=time.perf_counter();before=optical.array_sha(p)
 depth,repair=resolve_depth(p,rule);rgb=p[...,1:4]
 cfg=optical.settings(global_settings);focus=float(global_settings['focus_m'])
 rms=optical.geometric_rms((1/depth).astype(np.float32),focus,cfg,max(depth.shape)).astype(np.float32)
 if rms.max()>180:raise ValueError('RMS exceeds 180 native pixels; not silently clamped')
 profile_data=style_profile if style_profile is not None else profile('clean',1024)[0]
 # Authored style has identical near/far profiles, so no side/depth-order input.
 if not np.array_equal(profile_data['unit_shapes'][:,0],profile_data['unit_shapes'][:,1]):raise ValueError('Minimal route requires a depth-sign independent authored style')
 output,meta=filter_rgb(rgb,rms,np.zeros(depth.shape,np.uint8),profile_data,device=device)
 assert before==optical.array_sha(p),'Input packet changed'
 meta.update(input_schema=SCHEMA,per_pixel_channels=CHANNELS,channel_count=5,input_sha256=before,
    depth_repair=repair,RGB_sha256=optical.array_sha(rgb),weight_affects_RGB=False,
    source_depth_sha256=optical.array_sha(p[...,0]),used_depth_sha256=optical.array_sha(depth),
    weight_sha256=optical.array_sha(p[...,4]),RMS_sha256=optical.array_sha(rms),
    global_settings=global_settings,depth_confidence_is_opacity=False,
    distance_units='conditional camera-Z metres; estimated, not measured',
    absolute_distance_retained=True,previous_result_input=False,training_steps=0,paid_API_calls=0,
    minimal_route_seconds=time.perf_counter()-started,code_sha256=optical.sha(__file__))
 return output,depth,rms,meta
