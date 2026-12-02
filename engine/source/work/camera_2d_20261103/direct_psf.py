"""Image-space PSF gather. One observed RGB image, one scalar blur map.

No ray geometry, depth ordering, layer split, coverage, splat, or alpha over.
Depth may be used upstream to choose a 2D kernel radius; neighbouring source
depths are never examined while filtering. This is not a scene recapture.
"""
from pathlib import Path
import sys, time
import numpy as np
import torch
import torch.nn.functional as F

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'work/camera_unified_20261103'))
import unified_optics as optical

IDENTITY='photo_2d_destination_psf_gather_v1'

def refine_blur_map(rgb, rms, radius=5, epsilon=.0001):
    """RGB-guided regularization of a scalar 2D blur map, not depth recovery.

    RGB stays immutable. The guide has no objects, masks, distance candidates,
    or visibility labels. Small radius outliers are reduced, but real fine
    depth structure may also be lost; keep the unmodified control available.
    """
    import cv2
    g=np.asarray(rgb,np.float32);p=np.asarray(rms,np.float32)
    box=lambda a:cv2.boxFilter(a,-1,(2*radius+1,)*2,normalize=True,borderType=cv2.BORDER_REFLECT_101)
    mean_g=box(g);mean_p=box(p)
    cov=np.stack([box(g[...,i]*p)-mean_g[...,i]*mean_p for i in range(3)],-1)
    matrix=np.empty((*p.shape,3,3),np.float32)
    for i in range(3):
        for j in range(3):matrix[...,i,j]=box(g[...,i]*g[...,j])-mean_g[...,i]*mean_g[...,j]+(epsilon if i==j else 0)
    a=np.linalg.solve(matrix,cov[...,None])[...,0]
    b=mean_p-(a*mean_g).sum(-1)
    result=(box(a)*g).sum(-1)+box(b)
    result=np.clip(result,0,float(p.max())).astype(np.float32)
    return result,{'method':'RGB_guided_scalar_blur_map','radius_px':radius,'epsilon_linear_RGB':epsilon,
        'RGB_changed':False,'semantic_masks':False,'true_depth_claimed':False,
        'raw_RMS_sha256':optical.array_sha(p),'used_RMS_sha256':optical.array_sha(result),
        'mean_absolute_RMS_change_px':float(np.mean(abs(result-p))),
        'p99_absolute_RMS_change_px':float(np.percentile(abs(result-p),99)),
        'warning':'Local scalar field repair changes local kernel sizes; it is a separate ablation, not exact equal-per-pixel-radius rendering.'}

def filter_rgb(rgb, rms, side, profile, *, device='cuda', progress=None, batch=16, tile_rows=96):
    rgb=np.asarray(rgb,np.float32);rms=np.asarray(rms,np.float32);side=np.asarray(side)
    shapes=np.asarray(profile['unit_shapes'],np.float32)
    if rgb.ndim!=3 or rgb.shape[-1]!=3 or rms.shape!=rgb.shape[:2] or side.shape!=rms.shape:
        raise ValueError('Expected HWC RGB, HW radius and HW optical branch')
    if not np.isfinite(rgb).all() or not np.isfinite(rms).all() or rms.min()<0 or rgb.min()<0 or rgb.max()>1:
        raise ValueError('Nonnegative finite radiance and radius required')
    if not np.isin(side,[0,1]).all():raise ValueError('Optical branch must be 0 or 1')
    coeff,lower=optical.field_coefficients(shapes)
    h,w=rms.shape;n=len(shapes);started=time.perf_counter()
    if min(h,w)<2:raise ValueError('Image must be at least 2x2')
    if not rms.any():return rgb.copy(),{'operator':IDENTITY,'strict_identity':True,'samples':n}
    source=torch.from_numpy(rgb.transpose(2,0,1).copy()).to(device)[None]
    pupil=torch.from_numpy(shapes).to(device);coef=torch.from_numpy(coeff).to(device)
    result=np.empty_like(rgb);max_rms_error=0.;min_variance=1.
    # Output-centred normalized PSF; each kernel sees all observed input RGB.
    # The scalar side selects near/far optical shape, never a source colour layer.
    with torch.inference_mode():
        for y0 in range(0,h,tile_rows):
            y1=min(y0+tile_rows,h);th=y1-y0
            yy,xx=torch.meshgrid(torch.arange(y0,y1,device=device,dtype=torch.float32),torch.arange(w,device=device,dtype=torch.float32),indexing='ij')
            uv=torch.stack([xx*2/(w-1),yy*2/(h-1)],-1)
            ix=uv[...,0].floor().long().clamp(max=1);iy=uv[...,1].floor().long().clamp(max=1)
            u=uv[...,0]-ix;v=uv[...,1]-iy;fx=u[None,...,None];fy=v[None,...,None]
            branch=torch.as_tensor(side[y0:y1],device=device,dtype=torch.long)
            c=coef[branch,iy,ix]
            rows=[(c[...,k,2]*v+c[...,k,1])*v+c[...,k,0] for k in range(3)]
            variance=(rows[2]*u+rows[1])*u+rows[0]
            min_variance=min(min_variance,float(variance.min()))
            if min_variance<=0:raise ArithmeticError('Zero field RMS')
            radius=torch.as_tensor(rms[y0:y1],device=device)
            scale=(radius/variance.sqrt())[None,...,None]
            total=torch.zeros((3,th,w),device=device)
            mom=torch.zeros((th,w,3),device=device)
            for start in range(0,n,batch):
                p=pupil[start:start+batch];count=len(p)
                delta=((p[:,branch,iy,ix]*(1-fx)+p[:,branch,iy,ix+1]*fx)*(1-fy)+
                       (p[:,branch,iy+1,ix]*(1-fx)+p[:,branch,iy+1,ix+1]*fx)*fy)*scale
                # Source at x-delta yields the same kernel orientation as a
                # positive source-to-output PSF displacement in the old route.
                grid=torch.stack([2*(xx[None]-delta[...,0])/(w-1)-1,
                                  2*(yy[None]-delta[...,1])/(h-1)-1],-1)
                samples=F.grid_sample(source.expand(count,-1,-1,-1),grid,mode='bilinear',padding_mode='border',align_corners=True)
                total+=samples.sum(0)
                mom[...,:2]+=delta.sum(0);mom[...,2]+=delta.square().sum(-1).sum(0)
            tile=(total/n).permute(1,2,0)
            # Exact source at zero radius, avoiding coordinate roundoff.
            tile=torch.where((radius==0)[...,None],torch.as_tensor(rgb[y0:y1],device=device),tile)
            result[y0:y1]=tile.cpu().numpy()
            moment=mom/n;actual=(moment[...,2]-moment[...,:2].square().sum(-1)).clamp_min(0).sqrt()
            max_rms_error=max(max_rms_error,float((actual-radius).abs().max()))
            if progress:progress(100*y1/h,f'二维 PSF 原片积分 {y1}/{h}')
    if not np.isfinite(result).all() or result.min()<-1e-6 or result.max()>1+1e-5:raise ArithmeticError('Invalid convex RGB result')
    if max_rms_error>max(3e-4,float(rms.max())*3e-5):raise ArithmeticError('PSF radius mismatch')
    return result,{'operator':IDENTITY,'strict_identity':False,'samples':n,'seconds':time.perf_counter()-started,
        'max_local_RMS_error_px':max_rms_error,'field_variance_min':min_variance,
        'original_RGB_only':True,'layer_count':1,'source_split':False,'depth_ordering':False,
        'occlusion':False,'coverage':False,'alpha_over':False,'forward_splat':False,
        'scene_reprojection':False,'neighbour_depth_read':False,'finish_smoothing':False,
        'constant_normalization':1/n,'boundary_extension':'replicate',
        'limitation':'A 2D spatially-varying gather filter. Radius discontinuities and colour spill remain possible; source blur and hidden background are not recovered. Local kernel RMS excludes bilinear image reconstruction footprint.'}
