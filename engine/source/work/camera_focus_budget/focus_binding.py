"""Bind a fixed image target to an updated, visible depth surface.

This module only returns a scalar camera focus and diagnostics. It does not
change an image, alpha, depth, object mask, or lens weight. Candidate foreground
and background distances are kept separate; their average is never a focus.
All local support weights are continuous. The final discrete choice is the
choice of a camera focus target, not segmentation of the rendered photograph.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import numpy as np


def _weighted_quantile(values, weights, q):
    order = np.argsort(values.ravel(), kind='stable')
    v = values.ravel()[order]
    w = weights.ravel()[order]
    total = float(w.sum())
    if not total > 0:
        raise ValueError('No weighted samples')
    i = np.searchsorted(w.cumsum(), float(q) * total, side='left')
    return float(v[min(i, len(v)-1)])


def _candidate_at(alpha, depths, x, y, sigma_px, relative_depth_bandwidth):
    h, w = alpha.shape
    radius = int(np.ceil(4 * sigma_px))
    x0, x1 = max(0, x-radius), min(w, x+radius+1)
    y0, y1 = max(0, y-radius), min(h, y+radius+1)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    spatial = np.exp(-((xx-x)**2+(yy-y)**2)/(2*sigma_px**2))
    local_alpha = alpha[y0:y1, x0:x1]
    candidate_rows = []
    for layer in range(2):
        visible = local_alpha if layer == 0 else 1-local_alpha
        anchor_visibility = float(alpha[y,x] if layer == 0 else 1-alpha[y,x])
        local_visibility = float((spatial*visible).sum()/spatial.sum())
        anchor_d = float(depths[y,x,layer])
        local_d = depths[y0:y1,x0:x1,layer]
        # Conditioning on the target depth prevents a larger focus ROI from
        # silently changing to another leaf/surface in the same near layer.
        bandwidth = max(.004, relative_depth_bandwidth*anchor_d)
        depth_affinity = np.exp(-.5*((local_d-anchor_d)/bandwidth)**2)
        weights = spatial*visible*depth_affinity
        mass = float(weights.sum())
        score = .75*anchor_visibility + .25*local_visibility
        if mass > 0:
            selected_d = _weighted_quantile(local_d, weights, .5)
            quantiles = [_weighted_quantile(local_d, weights, q) for q in [.1,.5,.9]]
            effective_pixels = mass*mass/float((weights*weights).sum())
            local_supported_mass = mass/max(float((spatial*visible).sum()),1e-30)
        else:
            selected_d = anchor_d
            quantiles = [anchor_d]*3
            effective_pixels = 0.
            local_supported_mass = 0.
        candidate_rows.append({
            'layer_index':layer,
            'layer_name':'front' if layer == 0 else 'back',
            'anchor_depth_diopters':anchor_d,
            'anchor_distance_m':1/anchor_d,
            'candidate_depth_diopters':selected_d,
            'candidate_distance_m':1/selected_d,
            'depth_diopter_quantiles_p10_p50_p90':quantiles,
            'anchor_visibility':anchor_visibility,
            'local_soft_visibility':local_visibility,
            'selection_evidence':score,
            'effective_supported_pixel_count':effective_pixels,
            'depth_affinity_mass_fraction':local_supported_mass,
            'depth_affinity_bandwidth_diopters':bandwidth,
            'support_present':mass>0,
        })
    chosen = max(range(2), key=lambda j:candidate_rows[j]['selection_evidence'])
    evidence = [c['selection_evidence'] for c in candidate_rows]
    margin = abs(evidence[0]-evidence[1])/max(sum(evidence),1e-30)
    selected = candidate_rows[chosen]
    return {
        'focus_diopters':selected['candidate_depth_diopters'],
        'focus_distance_m':selected['candidate_distance_m'],
        'selected_layer_index':chosen,
        'selected_layer':selected['layer_name'],
        'visibility_margin':margin,
        'candidates':candidate_rows,
        'roi_xyxy':[x0,y0,x1,y1],
        'sigma_px':float(sigma_px),
        'mixed_visibility':margin<.2,
        'weak_local_depth_support':selected['effective_supported_pixel_count']<16,
    }


def bind_focus(alpha, depths, focus_xy, *, original_focus_m=None,
               sigma_px=None, relative_depth_bandwidth=.02, with_stability=True):
    """Select one updated layer at the unchanged normalized image target.

    Inputs are coverage [H,W] and inverse metres [H,W,2], front then back.
    Pixel convention intentionally matches the existing photo plan: floor(x*W),
    floor(y*H). No RGB/semantic data or previous focus distance influences the
    returned focus. The old focus is recorded only for the before/after audit.

    A weighted median stays on supported depth samples. Gaussian spatial and
    depth affinities soften local evidence without averaging different layers.
    Perturbation tests are diagnostics; their results never replace the target.
    """
    alpha = np.asarray(alpha, np.float64)
    depths = np.asarray(depths, np.float64)
    if alpha.ndim != 2 or depths.shape != (*alpha.shape,2):
        raise ValueError('Expected alpha [H,W], depths [H,W,2]')
    if not np.isfinite(alpha).all() or not np.isfinite(depths).all():
        raise ValueError('Inputs must be finite')
    if alpha.min()<0 or alpha.max()>1 or depths.min()<=0:
        raise ValueError('Coverage must be [0,1], inverse depths positive')
    if len(focus_xy)!=2 or not all(np.isfinite(focus_xy)) or not all(0<=v<=1 for v in focus_xy):
        raise ValueError('focus_xy must be normalized within [0,1]')
    h,w = alpha.shape
    x,y = min(w-1,int(focus_xy[0]*w)), min(h-1,int(focus_xy[1]*h))
    sigma = max(2.,max(h,w)*.003) if sigma_px is None else float(sigma_px)
    if not sigma>0 or not np.isfinite(sigma) or not relative_depth_bandwidth>0 or not np.isfinite(relative_depth_bandwidth):
        raise ValueError('Positive finite support parameters required')
    result = _candidate_at(alpha,depths,x,y,sigma,relative_depth_bandwidth)
    result.update({
        'schema':'camera_focus_target_binding_v1',
        'focus_xy_normalized':[float(v) for v in focus_xy],
        'anchor_xy_pixels':[x,y],
        'anchor_coordinate_convention':'floor(normalized_xy * native_width_height), as in frozen photo_plan',
        'native_size_wh':[w,h],
        'original_focus_distance_m':original_focus_m,
        'rule':'Separate front/back candidates; continuous local visibility chooses one layer; spatial and target-depth Gaussian affinities yield a weighted median within that layer.',
        'layer_distances_averaged':False,
        'changes_to_alpha_depth_rgb':False,
        'distance_is_measured':False,
        'focus_moved_to_another_image_point':False,
    })
    if with_stability:
        perturbations=[]
        for step in [2,4]:
            for dx,dy in [(-step,0),(step,0),(0,-step),(0,step)]:
                nx,ny=int(np.clip(x+dx,0,w-1)),int(np.clip(y+dy,0,h-1))
                p=_candidate_at(alpha,depths,nx,ny,sigma,relative_depth_bandwidth)
                perturbations.append({'offset_xy_pixels':[dx,dy],
                    'focus_distance_m':p['focus_distance_m'],
                    'focus_diopters':p['focus_diopters'],
                    'selected_layer_index':p['selected_layer_index'],
                    'visibility_margin':p['visibility_margin']})
        sigma_probes=[]
        for factor in [.5,1.,2.]:
            p=_candidate_at(alpha,depths,x,y,max(1.,sigma*factor),relative_depth_bandwidth)
            sigma_probes.append({'sigma_factor':factor,'focus_distance_m':p['focus_distance_m'],
                                'selected_layer_index':p['selected_layer_index']})
        max_delta=max(abs(p['focus_diopters']-result['focus_diopters']) for p in perturbations)
        max_relative=max_delta/result['focus_diopters']
        layer_changes=sum(p['selected_layer_index']!=result['selected_layer_index'] for p in perturbations)
        result['stability']={'pixel_perturbations':perturbations,'support_radius_probes':sigma_probes,
            'max_4px_diopter_change':max_delta,'max_4px_relative_diopter_change':max_relative,
            'selected_layer_changes':layer_changes,
            'point_near_depth_change':bool(max_relative>.05 or layer_changes>0),
            'diagnostic_only':True,
            'interpretation':'A nearby tap can belong to another actual/estimated surface; instability is disclosed, not smoothed across the boundary or used to change the selected target.'}
    return result


def self_test():
    h,w=80,100
    d=np.empty((h,w,2),np.float32);d[...,0]=.5;d[...,1]=.125
    front=bind_focus(np.ones((h,w),np.float32),d,[.5,.5])
    back=bind_focus(np.zeros((h,w),np.float32),d,[.5,.5])
    mixed=bind_focus(np.full((h,w),.5,np.float32),d,[.5,.5])
    assert front['focus_distance_m']==2 and back['focus_distance_m']==8
    assert mixed['focus_distance_m'] in [2,8] and mixed['mixed_visibility']
    # A wide same-layer neighbourhood contains another depth. The selected
    # point's surface must remain the target, not the majority depth nearby.
    d2=d.copy();d2[...,0]=1/1.95;d2[36:45,47:56,0]=1/2.46
    selected=bind_focus(np.ones((h,w),np.float32),d2,[.5,.5],sigma_px=8)
    assert abs(selected['focus_distance_m']-2.46)<1e-6
    changed_old_focus=bind_focus(np.ones((h,w),np.float32),d,[.5,.5],original_focus_m=99.)
    assert changed_old_focus['focus_distance_m']==front['focus_distance_m']
    assert np.all(d[...,0]==.5) and np.all(d[...,1]==.125)
    return {'passed':True,'cases':['opaque front','transparent front','mixed coverage never averages layers',
        'target-depth support avoids majority-neighbour drift','old numeric focus does not influence new target','input arrays unchanged']}


def audit_existing_photos(root):
    root=Path(root)
    plans=json.loads((root/'outputs/camera_route_20261101/photo_plan.json').read_text(encoding='utf-8'))
    selected=[p for p in plans if p['photo_id'] in [8133860,6370165,17734003]]
    rows=[]
    for info in selected:
        pid=info['photo_id'];path=root/f'work/camera_route_v4/scene_packet_{pid}.npz'
        with np.load(path) as p:
            a=p['coverage'];d=p['inverse_depth_per_m']
        old=json.loads((root/f'outputs/camera_route_20261101/optics_{pid}.json').read_text(encoding='utf-8'))
        row=bind_focus(a,d,info['focus_xy'],original_focus_m=old['focus_distance_m'])
        x,y=row['anchor_xy_pixels'];h,w=a.shape;r=max(2,int(max(h,w)*.015))
        roi=np.s_[max(0,y-r):min(h,y+r+1),max(0,x-r):min(w,x+r+1)]
        row.update({'photo_id':pid,'scene_packet_path':str(path),
            'scene_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'historical_square_ROI_front_median_m_NOT_selected':float(np.median(1/d[roi][...,0])),
            'historical_square_ROI_coverage_median':float(np.median(a[roi])),
            'historical_square_ROI_radius_px':r})
        rows.append(row)
    return {'self_tests':self_test(),'photos':rows,
        'freeze_rule_before_rendering':True,'lens_training_steps':0,'masks_written':False,
        'scope':'Binding a fixed target to updated estimated depth, not correcting metric depth accuracy or recovering the original camera focus.'}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--audit',type=Path);args=parser.parse_args()
    root=Path(__file__).resolve().parents[2]
    result=audit_existing_photos(root)
    if args.audit:
        args.audit.parent.mkdir(parents=True,exist_ok=True)
        args.audit.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps({'self_tests':result['self_tests'],'photos':[{
        'photo_id':r['photo_id'],'old_focus_m':r['original_focus_distance_m'],
        'new_focus_m':r['focus_distance_m'],'selected_layer':r['selected_layer'],
        'margin':r['visibility_margin'],'jitter_relative_max':r['stability']['max_4px_relative_diopter_change'],
        'point_near_depth_change':r['stability']['point_near_depth_change']} for r in result['photos']]},ensure_ascii=False,indent=2))
