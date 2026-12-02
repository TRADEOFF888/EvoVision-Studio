"""Use same-pass Nested geometry at small, contradicted sky overrides.

The official depth and focus binding are kept. An optional sparse optical
depth patch travels with the analysis cache and is reused for either focus.
"""
from contextvars import ContextVar
from functools import wraps
from threading import RLock

import cv2
import numpy as np

VERSION = "sky-override-evidence-2"
_original_plan_input = ContextVar("original_lens_depth", default=None)
_model_lock = RLock()


def assess(aligned, official, probability, rgb, *, scale=1., inspect=False):
    """Look for weak isolated sky inside a boundary supported by the two visible surfaces."""
    h,w=aligned.shape
    sky=(probability>=.3).astype(np.uint8)
    labels, index, stats, _ = cv2.connectedComponentsWithStats(sky, connectivity=8)
    accepted=np.zeros((h,w),bool)
    candidates=[i for i in range(1,labels)
                if 6*scale <= stats[i,4] <= min(180,.00025*h*w)/scale
                and max(stats[i,2:4])<=32/scale]
    if not candidates:
        return accepted,[]
    # Use this photograph's own large, confidently detected sky for a colour
    # reference. If this evidence is absent, preserve the official assignment.
    ref_mask=(probability>min(.94,.75+.12*(scale-1))) & (stats[index,4]>=max(128,.001*h*w)*scale)
    if np.count_nonzero(ref_mask)<32:
        return accepted,[]
    resized=cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA)
    lab=cv2.cvtColor(resized.astype(np.float32)/255,cv2.COLOR_RGB2Lab)
    sky_colours=lab[ref_mask][::max(1,int(ref_mask.sum())//2048)]
    rows=[]
    for i in candidates:
        x,y,bw,bh,area=map(int,stats[i])
        if min(x,y)==0 or x+bw==w or y+bh==h:
            continue
        region=np.s_[max(0,y-4):min(h,y+bh+4),max(0,x-4):min(w,x+bw+4)]
        core=index[region]==i
        pre=aligned[region]
        predicted=np.median(pre[core])
        neighbourhood=cv2.dilate(core.astype(np.uint8),np.ones((7,7),np.uint8)).astype(bool)
        ring=neighbourhood & (sky[region]==0)
        same_depth=abs(np.log(pre/predicted))<.22
        near=ring&same_depth
        far=ring&(pre>1.5*predicted)
        if near.sum()<8 or far.sum()<8:
            continue
        local=lab[region]
        core_lab=local[core]
        near_colour=np.median(local[near],axis=0)
        colour_error=float(np.quantile(np.linalg.norm(core_lab-near_colour,axis=1),.75))
        sky_distance=float(np.quantile(np.linalg.norm(sky_colours-np.median(core_lab,axis=0),axis=1),.05))
        ratio=float(np.median(official[region][core]/pre[core]))
        peak=float(probability[region][core].max())
        ring_share=float(min(near.sum(),far.sum())/ring.sum())
        near_fraction=float(same_depth[core].mean())
        # All four kinds of evidence must agree: weak sky, a large override,
        # a mixed-depth boundary, and recorded colour better explained locally.
        allow=(peak < .65-.15*(scale-1) and ratio>=3*scale and ring_share>=.20*scale
               and near_fraction>=.50*scale and colour_error<16/scale
               and sky_distance>colour_error+18*scale)
        if allow:
            accepted[region]|=core
        if allow or inspect:
            rows.append(dict(component=i,nativeBox=[x,y,bw,bh],nativeCount=area,accepted=bool(allow),
                             skyPeak=peak,skyMedian=float(np.median(probability[region][core])),
                             overriddenDepthRatio=ratio,referenceM=float(predicted),nearFraction=near_fraction,
                             ringMinorityFraction=ring_share,colourError=colour_error,skyColourDistance=sky_distance))
    return accepted,rows


def make_record(aligned, official, probability, rgb, *, diagnostics=None):
    from nested_repair import prepare_repaired_depth
    from minimal_input import RULE
    import pipeline
    mask,rows=assess(aligned,official,probability,rgb)
    h,w=rgb.shape[:2]
    record=dict(version=VERSION,workingHW=[h,w],components=rows,patches=[])
    if not mask.any():
        return record
    candidate=np.where(mask,aligned,official)
    raw=cv2.resize(official,(w,h),interpolation=cv2.INTER_LINEAR)
    corrected=cv2.resize(candidate,(w,h),interpolation=cv2.INTER_LINEAR)
    changed=raw!=corrected
    # Each of the two RGB-guided median passes has a finite radius. Use
    # the same implementation with a halo, then save only its exact deltas.
    halo=2*int(RULE['radius_px'])
    dilation=np.ones((2*halo+1,2*halo+1),np.uint8)
    possible=cv2.dilate(changed.astype(np.uint8),dilation)
    n,_,regions,_=cv2.connectedComponentsWithStats(possible)
    if possible.sum()>min(h*w*.015,4096):
        record["guard"]="ambiguous_area"
        return record
    for x,y,bw,bh,_ in regions[1:]:
        # A donor gives the optical sample its neighbouring surface identity.
        # Its location depends on geometry only. Select it once per photo,
        # instead of running a 33 x 33 search for every refocus.
        margin=halo+16
        left=max(0,x-margin);top=max(0,y-margin)
        window=np.s_[top:min(h,y+bh+margin),left:min(w,x+bw+margin)]
        body=np.s_[y-top:y-top+bh,x-left:x-left+bw]
        colour=pipeline.srgb_decode(rgb[window].astype(np.float32)/255)
        ref_grid=prepare_repaired_depth(colour,raw[window],workers=1)[1]
        new_grid=prepare_repaired_depth(colour,corrected[window],workers=1)[1]
        reference=ref_grid[body];updated=new_grid[body]
        yy,xx=np.where((updated!=reference)&possible[y:y+bh,x:x+bw].astype(bool))
        if yy.size:
            donors=[]
            for row,col in zip(yy+y-top,xx+x-left):
                y0=max(0,row-16);y1=min(ref_grid.shape[0],row+17)
                x0=max(0,col-16);x1=min(ref_grid.shape[1],col+17)
                r=np.s_[y0:y1,x0:x1]
                ry,rx=np.ogrid[y0:y1,x0:x1]
                z=new_grid[row,col]
                score=abs(z/ref_grid[r]-1)+.004*np.hypot(ry-row,rx-col)
                score[ref_grid[r]!=new_grid[r]]=np.inf
                sy,sx=np.unravel_index(score.argmin(),score.shape)
                donors.append(int((top+y0+sy)*w+left+x0+sx) if np.isfinite(score[sy,sx]) else int((row+top)*w+col+left))
            record['patches'].append(dict(indices=((yy+y)*w+xx+x).tolist(),metres=updated[yy,xx].tolist(),donors=donors))
    if diagnostics is not None:
        diagnostics.update(mask=mask,workingChanged=changed,correctedRaw=corrected)
    return record


def observe_model(model, tensor, rgb):
    """Capture the two outputs before the official sky call returns, on one forward pass."""
    fields={}
    with _model_lock:
        original=model._handle_sky_regions
        def handle(out,metric):
            before=out.depth.detach().clone()
            result=original(out,metric)
            fields["aligned"]=before.float().squeeze().cpu().numpy()
            fields["probability"]=metric.sky.detach().float().squeeze().cpu().numpy()
            return result
        override=model.__dict__.get("_handle_sky_regions")
        model._handle_sky_regions=handle
        try:
            result=model(tensor)
        finally:
            if override is None:
                del model._handle_sky_regions
            else:
                model._handle_sky_regions=override
    final=result.depth.detach().float().squeeze().cpu().numpy()
    return result,make_record(fields["aligned"],final,fields["probability"],rgb)


def _patched_plan(plan, used, indices, donors):
    # The original calibrated aperture knots are retained. Assign a moved
    # sample to a neighbouring visible surface consistent with its metric
    # distance. Unchanged pixels retain their original surface identity.
    labels=plan["surface_labels"].copy()
    labels.flat[indices]=plan['surface_labels'].flat[donors]
    if np.array_equal(labels.flat[indices],plan['surface_labels'].flat[indices]):
        return plan
    from automatic_visibility import _records
    present=np.unique(labels)
    if len(present)!=len(plan['surfaces']):
        labels=np.searchsorted(present,labels).astype(np.int32)
    return dict(plan,surface_labels=labels,surfaces=_records(labels,used,len(present)))


def install(surface):
    if getattr(surface.render,"_sky_evidence",False):
        return
    base=surface.render
    build=surface.build_depth_plan
    @wraps(build)
    def plan(diopters,*args,**kwargs):
        active=_original_plan_input.get()
        if active is None:
            return build(diopters,*args,**kwargs)
        original,indices,donors=active
        return _patched_plan(build(original,*args,**kwargs),diopters,indices,donors)
    @wraps(base)
    def render(source,depth,focus,settings,profile,*,sky_evidence=None,**kwargs):
        record=sky_evidence or {}
        if record.get('version')!=VERSION or list(depth.shape)!=record.get('workingHW') or not record.get('patches'):
            return base(source,depth,focus,settings,profile,**kwargs)
        used=depth.copy()
        all_indices=[]; all_donors=[]; count=0
        for patch in record['patches']:
            idx=np.asarray(patch['indices'])
            donors=np.asarray(patch['donors'])
            values=np.asarray(patch['metres'],dtype=np.float32)
            count+=idx.size
            if (idx.ndim!=1 or idx.dtype.kind not in 'iu' or donors.dtype.kind not in 'iu'
                or idx.shape!=values.shape or idx.shape!=donors.shape or idx.size==0 or count>4096
                or np.any(idx<0) or np.any(idx>=depth.size) or np.any(donors<0) or np.any(donors>=depth.size)
                or not np.isfinite(values).all() or values.min()<=0):
                raise ValueError("Invalid optical sky evidence")
            used.flat[idx]=values
            all_indices.append(idx);all_donors.append(donors)
        indices=np.concatenate(all_indices)
        if len(np.unique(indices))!=len(indices):
            raise ValueError("Duplicate optical depth indices")
        token=_original_plan_input.set((np.ascontiguousarray(1/depth,np.float32),indices,np.concatenate(all_donors)))
        try:
            frame,meta,maps=base(source,used,focus,settings,profile,**kwargs)
        finally:
            _original_plan_input.reset(token)
        meta=dict(meta,sky_boundary_evidence=dict(version=VERSION,changedOpticalDepthPixels=int(np.count_nonzero(used.flat[indices]!=depth.flat[indices])),
                  referenceDepthSHA256=surface.array_sha(depth),officialKnotsRetained=True))
        return frame,meta,maps
    render._sky_evidence=True
    surface.build_depth_plan=plan
    surface.render=render
