"""Expanded pinned Spektrafilm pipeline; scalar controls and every actual stage.

All stock data are immutable upstream profiles. Photo adaptation is explicit,
separate from the native spectral stock output, and never claims RAW recovery.
"""
from pathlib import Path
import sys,json,dataclasses,time,copy,functools,hashlib,os
import numpy as np
from PIL import Image,ImageCms
from studio_options import validate_film_options
import film_runtime as old
ROOT=Path(__file__).resolve().parents[2]
CATALOG=ROOT/'outputs/camera_studio_20261103/film_catalog.json'
LUMA=np.array([.2126,.7152,.0722]);PIVOT=.184

def catalog():return json.loads(CATALOG.read_text('utf-8'))
def resolve(settings):
 r=validate_film_options(settings);c=catalog();films={p['id']:p for p in c['film']};papers={p['id']:p for p in c['print']}
 r.update(film_profile=settings.get('film_profile','kodak_vision3_250d'),print_profile=settings.get('print_profile','kodak_2383'),render_version='v4')
 if r['film_profile'] not in films or r['print_profile'] not in papers:raise ValueError('胶片/相纸不在固定上游资料库。')
 positive=films[r['film_profile']]['type']=='positive'
 r['effective_process']='film_scan' if r['process_mode']=='film_scan' or r['process_mode']=='auto' and positive else 'print'
 if positive and r['effective_process']=='print':raise ValueError('本版反转片使用胶片直扫；请选择自动或胶片直扫。')
 if not positive and r['effective_process']=='film_scan' and (r['response_mode']!='stock' or r['color_mode']!='stock'):raise ValueError('负片直扫显示负相，请选原生片种响应与片种颜色；通常请使用印放流程。')
 return r

def build(r,spatial=True,grain=True,chart=False):
 p=old.init_params(r['film_profile'],r['print_profile'])
 p.camera.auto_exposure=False;p.camera.exposure_compensation_ev=0.;p.camera.film_format_mm=r['film_format_mm']
 p.camera.lens_blur_um=0.;p.camera.diffusion_filter.active=spatial and r['diffusion_strength']>0
 p.camera.diffusion_filter.strength=r['diffusion_strength']
 p.film_render.density_curve_gamma=r['development_gamma']
 p.enlarger.print_exposure=2**r['print_exposure_ev'];p.enlarger.print_exposure_compensation=False;p.enlarger.normalize_print_exposure=True
 p.enlarger.y_filter_shift=r['print_y'];p.enlarger.m_filter_shift=r['print_m'];p.enlarger.preflash_exposure=r['preflash']
 p.enlarger.lens_blur=0.;p.enlarger.diffusion_filter.active=False
 p.print_render.density_curves_morph=dataclasses.replace(p.print_render.density_curves_morph,
  active=r['paper_gamma']!=1 or r['paper_exhaustion']!=0,gamma_factor=r['paper_gamma'],developer_exhaustion=r['paper_exhaustion'])
 p.scanner.lens_blur=r['scan_softness'] if spatial else 0.
 p.scanner.unsharp_mask=(r['scan_sharp_radius'],r['scan_sharp_amount'] if spatial else 0.)
 p.scanner.white_correction=r['scan_white_correction'];p.scanner.black_correction=r['scan_black_correction']
 p.io.input_color_space='sRGB';p.io.input_cctf_decoding=False;p.io.output_color_space='sRGB';p.io.output_cctf_encoding=False
 p.io.crop=False;p.io.upscale_factor=1.;p.io.scan_film=r['effective_process']=='film_scan'
 p.io.output_gamut_compress=dataclasses.replace(p.io.output_gamut_compress,lightness_compression=None)
 p.settings.use_fast_stats=True;p.settings.preview_mode=False;p.settings.use_enlarger_lut=False;p.settings.use_scanner_lut=False
 p.settings.neutral_print_filters_from_database=True
 p.debug.deactivate_spatial_effects=chart;p.debug.deactivate_stochastic_effects=chart
 p=old.digest_params(p)
 p.film_render.grain.active=grain and r['grain'] and r['grain_strength']>0
 p.film_render.grain.particle_area_um2*=r['grain_size']**2;p.film_render.grain.blur_dye_clouds_um*=r['grain_size']
 h=p.film_render.halation;h.active=spatial and (r['halation'] or r['scatter_strength']>0)
 h.halation_amount=r['halation_strength'] if r['halation'] else 0.;h.halation_spatial_scale=r['halation_radius']
 h.scatter_amount=r['scatter_strength'] if spatial else 0.
 p.film_render.dir_couplers.active=r['coupler_strength']>0;p.film_render.dir_couplers.amount=r['coupler_strength']
 p.film_render.dir_couplers.diffusion_size_um=r['coupler_diffusion_um'] if not chart else 0.
 p.film_render.glare.active=False;p.print_render.glare.active=spatial and r['glare_percent']>0;p.print_render.glare.percent=r['glare_percent']
 return p

def spectral(image,r,spatial=True,grain=True,chart=False,on_node=None):
 p=build(r,spatial,grain,chart);previous_threads=old.get_num_threads();rng=np.random.get_state()
 try:
  old.set_num_threads(1);np.random.seed(r['seed']);old._seed_numba(r['seed'])
  pipeline=old.SimulationPipeline(p);state={'rgb_in':np.asarray(image,np.float64)};timings={}
  for node in pipeline._topology:
   started=time.perf_counter()
   if node.label=='filming.develop':
    gp=pipeline.film_render.grain;active=gp.active;gp.active=False
    try:node.fire(state)
    finally:gp.active=active
    state['cmy_film_base']=state['cmy_film'].copy()
    if active and r['grain_model']=='structure_preserving':
     state['cmy_film'],state['cmy_grain_residual'],state['grain_metadata']=old.grain_residual_v2(state['cmy_film_base'],pipeline.film,gp,pipeline._resize_service.pixel_size_um,r['grain_strength'])
    elif active:
     # Upstream model is available explicitly, including its native softness.
     old._seed_numba(r['seed']);node.fire(state)
     if r['grain_strength']!=1:state['cmy_film']=state['cmy_film_base']+r['grain_strength']*(state['cmy_film']-state['cmy_film_base'])
     state['cmy_grain_residual']=state['cmy_film']-state['cmy_film_base']
    else:state['cmy_grain_residual']=np.zeros_like(state['cmy_film'])
   else:node.fire(state)
   timings[node.label]=time.perf_counter()-started
   if any(not np.isfinite(state[k]).all() for k in node.writes):raise ValueError('Spektrafilm产生非有限值：'+node.label)
   if on_node:on_node(node.label)
  return state,p,timings
 finally:np.random.set_state(rng);old.set_num_threads(previous_threads)

@functools.lru_cache(maxsize=64)
def calibration(film,paper,process):
 r=resolve({'film_profile':film,'print_profile':paper,'process_mode':process,'response_mode':'stock','color_mode':'stock'})
 grid=np.unique(np.r_[0,np.geomspace(1e-7,64,1024),PIVOT,1.]);chart=np.repeat(grid[None,:,None],3,-1)
 state,_,_=spectral(chart,r,False,False,True);raw=state['rgb_out'][0]@LUMA
 envelope=np.maximum.accumulate(raw);delta=float(abs(envelope-raw).max());span=float(envelope[-1]-envelope[0])
 black,mid,white=[float(np.interp(v,grid,envelope)) for v in (0,PIVOT,1)]
 ok=black<mid<white and delta<max(1e-6,span*.005)
 return {'grid':grid,'raw_y':raw,'scan_y':envelope,'black':black,'mid':mid,'white':white,
  'photo_adaptation_valid':bool(ok),'monotonic_envelope_max_change':delta,'raw_profiles_modified':False}

def norm_y(y,c):
 return np.where(y<=c['mid'],(y-c['black'])*PIVOT/(c['mid']-c['black']),PIVOT+(y-c['mid'])*(1-PIVOT)/(c['white']-c['mid']))
def chroma(a):
 peak=a.max(-1);return np.divide(a,peak[...,None],out=np.ones_like(a),where=peak[...,None]>0)

def with_luminance(rgb,target_y):
 """Keep a nonnegative RGB direction while assigning linear-sRGB Y.

 A black direction has no chromaticity: use neutral RGB for added light.
 Preserve RGB exactly when its requested luminance is already unchanged.
 """
 y=rgb@LUMA
 unit=np.divide(rgb,y[...,None],out=np.ones_like(rgb),where=y[...,None]>0)
 return np.where((target_y==y)[...,None],rgb,unit*target_y[...,None])

def render_array(image,settings,on_node=None,*,native_only=False):
 r=resolve(settings);a=np.asarray(image,np.float64)
 if a.ndim!=3 or a.shape[-1]!=3 or not np.isfinite(a).all() or a.min()<0:raise ValueError('输入必须是有限、非负的线性RGB')
 exposed=a*2**r['exposure_ev']
 has_spatial=r['halation'] or r['scatter_strength']>0 or r['diffusion_strength']>0 or r['scan_softness']>0 or r['scan_sharp_amount']>0 or r['glare_percent']>0
 has_grain=r['grain'] and r['grain_strength']>0
 if native_only and r['response_mode']=='stock':
  # Stock output uses only the final physical scan. Separate base and spatial
  # scans exist for the diagnostics and the photo-balanced response below.
  final,p,timings=spectral(exposed,r,has_spatial or has_grain,has_grain,on_node=on_node)
 else:
  base,p,timings=spectral(exposed,r,False,False,on_node=on_node)
  spatial=base
  if has_spatial:spatial,p,t=spectral(exposed,r,True,False,on_node=on_node);timings.update({'spatial.'+k:v for k,v in t.items()})
  final=spatial
  if has_grain:final,p,t=spectral(exposed,r,True,True,on_node=on_node);timings.update({'grain.'+k:v for k,v in t.items()})
  raw_base=base['rgb_out'];raw_spatial=spatial['rgb_out']
 raw_final=final['rgb_out']
 calibration_meta=None
 if r['response_mode']=='photo_balanced':
  c=calibration(r['film_profile'],r['print_profile'],r['effective_process'])
  if not c['photo_adaptation_valid']:raise ValueError('此片种/相纸组合未通过照片适配灰阶校准，请改用原生片种响应或其他相纸。')
  # Tone, spatial light and grain all use the same luminance domain. A Y
  # value must never be used as max(RGB), especially for saturated colours.
  base_norm=norm_y(raw_base@LUMA,c)
  spatial_norm=base_norm if spatial is base else norm_y(raw_spatial@LUMA,c)
  final_norm=spatial_norm if final is spatial else norm_y(raw_final@LUMA,c)
  base_y=(1-r['tone_strength'])*(exposed@LUMA)+r['tone_strength']*base_norm
  halo_delta=spatial_norm-base_norm
  grain_delta=final_norm-spatial_norm
  if r['grain_model']=='structure_preserving':grain_delta-=grain_delta.mean()
  output_y=np.maximum(base_y+halo_delta+grain_delta,0)
  strength=r['color_strength'] if r['color_mode']=='stock' else 0
  direction=exposed if strength==0 else (1-strength)*chroma(exposed)+strength*chroma(np.maximum(raw_final,0))
  output=with_luminance(direction,output_y)
  if not native_only:tone_base=with_luminance(exposed,np.maximum(base_y,0))
  calibration_meta={k:c[k] for k in ['black','mid','white','photo_adaptation_valid','monotonic_envelope_max_change','raw_profiles_modified']}
  calibration_meta.update(adaptation_domain='linear_sRGB_Y',colour_blend_preserves_target_Y=True)
 else:
  peak=np.maximum(raw_final.max(-1),0)
  source_chroma=chroma(exposed);strength=r['color_strength'] if r['color_mode']=='stock' else 0
  output=peak[...,None]*((1-strength)*source_chroma+strength*chroma(np.maximum(raw_final,0)))
  if not native_only:
   base_peak=raw_base.max(-1);spatial_peak=raw_spatial.max(-1)
   halo_delta=spatial_peak-base_peak;grain_delta=raw_final.max(-1)-spatial_peak
   tone_base=np.maximum(base_peak,0)[...,None]*source_chroma
 state={'rgb_out':output}
 if not native_only:
  state={**final,'rgb_input':a,'rgb_exposed':exposed,'rgb_stock_scan':raw_final,'rgb_tone_base':tone_base,
   'spatial_delta':np.repeat(halo_delta[...,None],3,-1),'grain_delta':np.repeat(grain_delta[...,None],3,-1),'rgb_out':output}
 return state,p,{'timings':timings,'calibration':calibration_meta,'settings':r,'grain_metadata':final.get('grain_metadata',{}),
   'spatial_effects_are_separate_from_grain':True,'photo_mode_is_explicit_adaptation':r['response_mode']=='photo_balanced'}

TAPS={
 'rgb_exposed':('胶片曝光输入','linear RGB',(0,1),'胶片曝光EV只应用一次；颜色输入来自所选镜头或原片。'),
 'log_e_film':('胶片层曝光','log10 exposure',(-3,3),'三感光层对数曝光伪彩图；不是照片颜色。'),
 'cmy_film_base':('无颗粒胶片密度','CMY optical density',(0,3),'显影后的染料密度伪彩图，显示反转方便观察；正负片按所选片种计算。'),
 'cmy_grain_residual':('乳剂颗粒密度残差','CMY density difference',(-.15,.15),'颗粒本身的密度变化，与照片结构分开。'),
 'cmy_film':('实际胶片密度','CMY optical density',(0,3),'本次实际参与后续印放/扫描的密度伪彩图。'),
 'log_e_print':('印片/相纸曝光','log10 exposure',(-3,3),'光穿过负片及滤片后到达相纸的曝光；直扫分支不生成。'),
 'cmy_print':('印片/相纸密度','CMY optical density',(0,3),'相纸显影后的染料密度；非照片，直扫分支不生成。'),
 'rgb_stock_scan':('原生片种扫描','linear RGB',(0,1),'未做照片适配的实际Spektrafilm输出；负片直扫可能是负相。'),
 'rgb_tone_base':('照片适配色调基底','linear RGB',(0,1),'照片模式显式保持输入RGB比例；不是恢复现场光谱。'),
 'spatial_delta':('光晕/散射/扫描空间增量','linear scalar difference; neutral RGB visualisation',(-.05,.05),'仅启用的空间效果，不含颗粒；照片适配为线性Y增量，原生模式为RGB峰值增量。'),
 'grain_delta':('最终颗粒增量','linear scalar difference; neutral RGB visualisation',(-.03,.03),'颗粒的单独贡献；照片适配为线性Y增量，原生模式为RGB峰值增量。'),
}

def run_job(job,progress=None):
 started=time.perf_counter();source=Path(job['input_path']);out=Path(job['output_dir']);out.mkdir(parents=True,exist_ok=True)
 if (out/'metadata.json').exists():raise ValueError('请选择新的胶片结果目录；不覆盖历史。')
 image=np.load(source,allow_pickle=False);source_sha=old._sha(source);r=resolve(job['settings']);count=0
 def on_node(label):
  nonlocal count
  count+=1
  if progress:progress({'progress':min(.86,.03+count*.035),'message':label})
 state,params,info=render_array(image,r,on_node,native_only=bool(job.get('native_only')))
 native=state['rgb_out'].astype(np.float32);np.save(out/'film_linear_native.npy',native)
 if job.get('native_only'):
  if old._sha(source)!=source_sha:raise RuntimeError('胶片输入发生改变。')
  old._json(out/'metadata.json',{'engine':'spektrafilm','render_version':'v4','input_sha256':source_sha,
      'native_wh':[native.shape[1],native.shape[0]],'adapter_effects':info,'elapsed_seconds':time.perf_counter()-started})
  return {'native_linear_path':str(out/'film_linear_native.npy'),'metadata_path':str(out/'metadata.json'),'render_version':'v4'}
 view=old._fit(native,r['max_edge']);np.save(out/'film_linear.npy',view);old._save_png(out/'film.png',old.srgb_encode(view))
 diagnostics=[]
 for key,(title,units,bounds,meaning) in TAPS.items():
  if key not in state:continue
  a=np.asarray(state[key],np.float32);np.save(out/(key+'.npy'),a);v=old._fit(a,min(r['max_edge'],1024))
  if key.startswith('rgb'):v=old.srgb_encode(v)
  else:
   v=(v-bounds[0])/(bounds[1]-bounds[0])
   if key.startswith('cmy') and key!='cmy_grain_residual':v=1-v
  old._save_png(out/(key+'.png'),v)
  diagnostics.append({'id':key,'title':title,'kind':'image','stage':'film','path':str(out/(key+'.png')),'array_path':str(out/(key+'.npy')),
   'units':units,'meaning':meaning,'display_range':list(bounds),'image_wh':[v.shape[1],v.shape[0]],'array_wh':[a.shape[1],a.shape[0]]})
 # 16-bit sRGB TIFF; floating overrange remains available in NPY.
 import tifffile
 icc=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes();encoded=np.uint16(np.clip(old.srgb_encode(view),0,1)*65535+.5)
 tifffile.imwrite(out/'film_16bit.tif',encoded,photometric='rgb',metadata=None,extratags=[(34675,'B',len(icc),icc,False)])
 catalog_profiles={p['id']:p for group in ('film','print') for p in catalog()[group]}
 metadata={'render_version':'v4','engine':'spektrafilm','version':old.VERSION,'commit':old.COMMIT,'adapter_source_sha256':old._sha(__file__),
  'input_path':str(source),'input_sha256':source_sha,'input_provenance':job.get('input_provenance'),
  'requested_settings':job['settings'],'resolved_settings':r,'adapter_effects':info,'native_wh':[native.shape[1],native.shape[0]],'output_wh':[view.shape[1],view.shape[0]],
  'profiles':{k:catalog_profiles[r[k]] for k in ('film_profile','print_profile')},
  'effective_params':{k:dataclasses.asdict(getattr(params,k)) for k in ('camera','film_render','print_render','enlarger','scanner','io','settings')},
  'pixel_size_um':r['film_format_mm']*1000/max(image.shape[:2]),'diagnostics':diagnostics,'display_overrange_fraction':float((native>1).mean()),
  'elapsed_seconds':time.perf_counter()-started,'float_encoding':'linear sRGB float32; above-white retained in NPY',
  'limitations':['JPEG is already rendered; original camera processing, clipped highlights and spectrum are not recovered.',
   'Photo-balanced mode and RGB preservation are explicit artistic adaptations, not native spectral stock reproduction.',
   'Only the selected stock/native option outputs the actual upstream stock colour; authored lens styles are a separate stage.',
   'TIFF16 export increases storage precision, not information absent from an 8-bit source.',
   'SpektraLab black-and-white/silver engine extensions are not simulated by the pinned colour engine.'],
  'paths':{'linear_native':str(out/'film_linear_native.npy'),'tiff16':str(out/'film_16bit.tif')}}
 if old._sha(source)!=source_sha:raise RuntimeError('胶片输入发生改变。')
 old._json(out/'metadata.json',metadata)
 return {'image_path':str(out/'film.png'),'linear_path':str(out/'film_linear.npy'),'metadata_path':str(out/'metadata.json'),
  'native_linear_path':str(out/'film_linear_native.npy'),'tiff16_path':str(out/'film_16bit.tif'),'render_version':'v4','diagnostics':diagnostics,
  'summary':{'native_wh':metadata['native_wh'],'output_wh':metadata['output_wh'],'elapsed_seconds':metadata['elapsed_seconds'],'source_is_true_scene_linear':False}}
