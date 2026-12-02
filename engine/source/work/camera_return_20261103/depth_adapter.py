"""Existing local DA3 Metric + Depth Pro adapter. No download, no depth averaging.

DA3's camera-Z metres are conditional on the source focal estimate. The target
lens focal length is never an input here. Frozen legacy outputs remain read-only.
"""
from pathlib import Path
import argparse,hashlib,json,math,os,subprocess,sys,time
import numpy as np
from PIL import Image

ROOT=Path(__file__).resolve().parents[2]
WO=ROOT.parent.parent/'2026-10-28/wo-x'
APP=WO/'outputs/camera-m1-prototype'
PYTHON=WO/'work/m1-prototype/.venv/Scripts/python.exe'
DA3_HOME=ROOT/'work/camera_rgb_route_20261102/depth'
LEGACY_MANIFEST=ROOT/'outputs/camera_rgb_route_20261102/depth/resolution_1008/manifest.json'
VERSION='separate_da3_metric_depthpro_v1'
DA3_ID='depth-anything/DA3METRIC-LARGE'
DA3_REV='4010e39f3634a45bc60553321fb49fb760bd594e'
DA3_WEIGHTS='bbea5b0b3ee389849cffa7ddae89de064a90abd2b055fc5aa99aac68db324776'

def read(p):return json.loads(Path(p).read_text('utf-8-sig'))
def sha(p):
 with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def write(p,value):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix(p.suffix+'.tmp');tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),'utf-8');tmp.replace(p)
def validate(a,wh):
 a=np.asarray(a,np.float32).squeeze()
 if a.shape!=(wh[1],wh[0]) or not np.isfinite(a).all() or (a<=0).any():raise ValueError('深度必须是与原片同尺寸、有限且为正的 camera-Z 米数')
 return np.ascontiguousarray(a)
def notify(progress,p,message):
 if progress is not None:progress(p,message,'prepare')
def save_array(path,array):
 tmp=Path(str(path)+'.tmp')
 with tmp.open('wb') as f:np.save(f,array)
 tmp.replace(path)

def find_da3_cache(source_sha,wh):
 if not LEGACY_MANIFEST.is_file():return None
 for item in read(LEGACY_MANIFEST).get('rows',[]):
  if item.get('source_sha256')!=source_sha or item.get('native_wh')!=list(wh):continue
  p=Path(item['output_depth_path'])
  if item.get('model_id')!=DA3_ID or item.get('model_revision')!=DA3_REV or item.get('model_weights_sha256')!=DA3_WEIGHTS:continue
  if item.get('preprocess',{}).get('process_res')!=1008:continue
  if p.is_file() and sha(p)==item['output_depth_sha256']:
   return item,validate(np.load(p),wh)
 return None

def legacy_depthpro(folder,source_sha,wh,da3_meta):
 # Paired frozen comparison ties DP depth bytes to the exact source SHA.
 if da3_meta and Path(da3_meta.get('comparison_path','')).is_file():
  comparison=read(da3_meta['comparison_path']);p=Path(comparison['DepthPro_path'])
  if p.is_file() and sha(p)==comparison['DepthPro_sha256']:
   meta={'model_id':'apple/DepthPro-hf','source':'frozen_comparison','legacy_path':str(p),'legacy_sha256':sha(p)}
   cp=Path(da3_meta['source_camera']['record_path'])
   if cp.is_file() and sha(cp)==da3_meta['source_camera']['record_sha256']:
    original=read(cp);meta['original_record']=original.get('depth',original)
   return validate(np.load(p),wh),meta
 # Current photo preparation has a source hash and paired raw RGB. No V4 depth.
 prep=folder/'analysis/prepare.json';p=folder/'analysis/depth_m.npy';rgbp=folder/'analysis/rgb_linear.npy'
 if prep.is_file() and p.is_file() and rgbp.is_file():
  m=read(prep)
  if m.get('source_sha256')==source_sha and m.get('native_wh')==list(wh):
   return validate(np.load(p),wh),{'model_id':'apple/DepthPro-hf','source':'source_hash_paired_legacy_prepare','legacy_path':str(p),'legacy_sha256':sha(p),'original_record':m['depth']}
 return None

def camera_from_depthpro(meta,wh):
 m=meta.get('original_record',meta);f=m.get('model_focal_length_estimate_pixels')
 if f is None:f=m.get('focal_pixels',m.get('focal_length_pixels'))
 if f is None or not math.isfinite(float(f)) or float(f)<=0:raise ValueError('DA3 米制转换缺少可信来源的原相机像素焦距；不会代入目标镜头焦距或猜测数值')
 reference=m.get('native_wh',list(wh));fx=float(f)*wh[0]/reference[0];fy=float(f)*wh[1]/reference[1]
 return {'fx':fx,'fy':fy,'cx':wh[0]/2,'cy':wh[1]/2,'reference_focal_pixels':float(f),'reference_wh':list(reference),'native_wh':list(wh),
  'source':'DepthPro_estimated_source_focal_not_target_lens','measured_intrinsics':False,'independent_metric_calibration':False,
  'focal_resize_formula':'fx=reference_focal_pixels*native_width/reference_width; fy analogously',
  'limitation':'DA3 metric depth shares this estimated source focal; metres are not independently calibrated.'}

def run_local(kind,source,out,camera=None):
 request=out/(kind+'_request.json');response=out/(kind+'_response.json')
 write(request,{'source':str(source),'out':str(out),'camera':camera})
 env=os.environ.copy();env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
 process=subprocess.run([str(PYTHON),str(Path(__file__).resolve()),'--infer',kind,'--request',str(request)],capture_output=True,text=True,encoding='utf-8',errors='replace',env=env,timeout=600)
 if process.returncode:
  detail=read(response).get('error') if response.is_file() else (process.stderr or process.stdout)[-1000:]
  raise RuntimeError(kind+' 本地推理失败：'+str(detail))
 return read(response)

def prepare_depths(source_path,photo_folder,progress=None):
 source=Path(source_path).resolve();folder=Path(photo_folder).resolve()
 # Source code may stay on C: while outputs resolve through a junction to F:.
 # Compare physical paths against both legitimate project locations.
 allowed_roots=(ROOT.resolve(),(ROOT/'outputs').resolve())
 if not any(folder.is_relative_to(root) for root in allowed_roots):
  raise ValueError('新增深度文件必须位于当前项目目录或其输出目录')
 out=folder/'analysis_return';out.mkdir(parents=True,exist_ok=True);record_path=out/'depth_models.json'
 wh=Image.open(source).size;source_sha=sha(source);dp_path=out/'depthpro_m.npy';da3_path=out/'da3_m.npy'
 if record_path.is_file():
  old=read(record_path)
  old_da3=old.get('models',{}).get('da3_metric',{})
  if old.get('schema')==VERSION and old.get('source_sha256')==source_sha and old.get('native_wh')==list(wh) and old_da3.get('model_revision')==DA3_REV and old_da3.get('model_weights_sha256')==DA3_WEIGHTS:
   paths={k:Path(v['path']) for k,v in old.get('models',{}).items() if v.get('status')=='ready'}
   if 'da3_metric' in paths and all(p.is_file() and sha(p)==old['models'][k]['sha256'] for k,p in paths.items()):
    for p in paths.values():validate(np.load(p),wh)
    notify(progress,20,'复用已校验的 DA3 / Depth Pro 独立深度记录')
    return result_from_record(old,record_path,cache_hit=True)
 notify(progress,5,'读取本机深度模型与已校验的历史深度')
 cached=find_da3_cache(source_sha,wh);da3_meta=cached[0] if cached else None
 dp=legacy_depthpro(folder,source_sha,wh,da3_meta);dp_error=None;models={}
 if dp is None:
  notify(progress,7,'Depth Pro：估计原相机视角和对照距离')
  try:
   response=run_local('depthpro',source,out);dp=(validate(np.load(response['depth_path']),wh),response['metadata'])
  except Exception as exc:
   dp_error=str(exc)
   if cached is None:raise RuntimeError('新照片缺少原相机焦距，DA3 不会静默猜测或改用其他深度。'+dp_error) from exc
 if dp is not None:
  a,meta=dp;save_array(dp_path,a);write(out/'depthpro_metadata.json',meta)
  models['depthpro']={'status':'ready','name':'Depth Pro','model_id':'apple/DepthPro-hf','path':str(dp_path),'sha256':sha(dp_path),'metadata_path':str(out/'depthpro_metadata.json'),'frozen_cache_reused':meta.get('source') in ['frozen_comparison','source_hash_paired_legacy_prepare'],'units':'estimated camera-Z metres'}
 else:models['depthpro']={'status':'unavailable','name':'Depth Pro','error':dp_error,'path':None,'frozen_cache_reused':False}
 if cached:
  meta,a=cached;save_array(da3_path,a);camera=meta['source_camera'];reused=True
  provenance={'legacy_metadata':meta,'legacy_manifest_path':str(LEGACY_MANIFEST),'legacy_manifest_sha256':sha(LEGACY_MANIFEST),'source_sha_verified':True,'depth_sha_verified':True}
 else:
  camera=camera_from_depthpro(dp[1],wh);notify(progress,13,'DA3 Metric：用原相机视角估计独立深度，不平均两个模型')
  response=run_local('da3',source,out,camera);a=validate(np.load(response['depth_path']),wh);save_array(da3_path,a);meta=response['metadata'];reused=False;provenance={'inference':meta}
 write(out/'da3_metadata.json',provenance)
 models['da3_metric']={'status':'ready','name':'DA3 Metric-Large','model_id':DA3_ID,'model_revision':DA3_REV,'model_weights_sha256':DA3_WEIGHTS,'path':str(da3_path),'sha256':sha(da3_path),'metadata_path':str(out/'da3_metadata.json'),'frozen_cache_reused':reused,'units':'conditional estimated camera-Z metres','process_res':1008}
 record={'schema':VERSION,'source_path':str(source),'source_sha256':source_sha,'native_wh':list(wh),'models':models,'selected_model':'da3_metric','selected_depth_path':str(da3_path),'source_camera':camera,
  'depths_averaged':False,'target_lens_used_to_estimate_depth':False,'measured_depth':False,'calibrated_depth_confidence':False,'sky_is_confidence':False,
  'adapter_path':str(Path(__file__).resolve()),'adapter_source_sha256':sha(__file__),'no_new_download':True,'legacy_files_written':False,
  'limitation':'两个模型分别输出供对照；DA3米数依赖原相机焦距估计，不是实测或独立标定。未恢复隐藏背景。'}
 if sha(source)!=source_sha:raise RuntimeError('深度推理期间原片发生改变，拒绝保存混合来源的深度记录')
 write(record_path,record);notify(progress,20,'DA3 与 Depth Pro 已分别保存；镜头默认使用 DA3')
 return result_from_record(record,record_path,cache_hit=False)

def result_from_record(record,record_path,cache_hit):
 return {'selected_depth_path':record['selected_depth_path'],'da3_path':record['models']['da3_metric']['path'],'depthpro_path':record['models']['depthpro'].get('path'),
  'record_path':str(record_path),'models':record['models'],'source_camera':record['source_camera'],'selected_model':'da3_metric','provenance':record,
  'frozen_cache_reused':{k:v.get('frozen_cache_reused',False) for k,v in record['models'].items()},'adapter_cache_reused':cache_hit}

def infer_depthpro(request):
 sys.path.insert(0,str(APP));from m1.metric_depth import infer_metric_depth,DEFAULT_DEPTHPRO_PATH
 source=Path(request['source']);out=Path(request['out']);im=Image.open(source).convert('RGB')
 a,meta=infer_metric_depth(im,model_path=DEFAULT_DEPTHPRO_PATH,device='cuda');a=validate(a,im.size);save_array(out/'depthpro_m.npy',a)
 meta.update(native_wh=list(im.size),source_sha256=sha(source));return {'depth_path':str(out/'depthpro_m.npy'),'metadata':meta}

def infer_da3(request):
 sys.path[:0]=[str(DA3_HOME/'deps'),str(DA3_HOME/'vendor/src')];os.environ['DA3_LOG_LEVEL']='WARN'
 import cv2,torch
 from safetensors.torch import load_file
 from omegaconf import OmegaConf
 from depth_anything_3.cfg import create_object
 from depth_anything_3.utils.io.input_processor import InputProcessor
 source=Path(request['source']);out=Path(request['out']);wh=Image.open(source).size;cam=request['camera'];weights=DA3_HOME/'model/model.safetensors'
 if sha(weights)!=DA3_WEIGHTS:raise RuntimeError('本机DA3权重与已审核版本不一致')
 config=read(DA3_HOME/'model/config.json');net=create_object(OmegaConf.create(config['config']));state=load_file(str(weights));state={k.removeprefix('model.'):v for k,v in state.items()};net.load_state_dict(state,strict=True);del state
 net=net.cuda().eval();K=np.array([[cam['fx'],0,cam['cx']],[0,cam['fy'],cam['cy']],[0,0,1]],np.float32)
 inputs,_,intrinsics=InputProcessor()([str(source)],intrinsics=K[None],process_res=1008,process_res_method='upper_bound_resize',sequential=True)
 kh=intrinsics[0].numpy();focal=float((kh[0,0]+kh[1,1])/2);torch.manual_seed(42);started=time.perf_counter()
 with torch.inference_mode(),torch.autocast(device_type='cuda',dtype=torch.bfloat16):raw=net(inputs[None].cuda().float())
 canonical=raw['depth'].detach().float().cpu().numpy().squeeze();depth=cv2.resize(canonical*(focal/300),wh,interpolation=cv2.INTER_LINEAR);depth=validate(depth,wh)
 save_array(out/'da3_m.npy',depth);save_array(out/'da3_canonical_depth.npy',canonical)
 if 'sky' in raw:save_array(out/'da3_sky_score.npy',cv2.resize(raw['sky'].detach().float().cpu().numpy().squeeze(),wh,interpolation=cv2.INTER_LINEAR))
 meta={'model_id':DA3_ID,'model_revision':DA3_REV,'weights_sha256':DA3_WEIGHTS,'source_sha256':sha(source),'source_camera':cam,'native_wh':list(wh),'process_res':1008,'processor':'official InputProcessor upper_bound_resize','processed_hw':list(inputs.shape[-2:]),'processed_intrinsics':kh.tolist(),'processed_focal_pixels':focal,'conversion':'camera-Z metres = canonical_depth * mean(processed_fx,processed_fy) / 300','scale_to_metres':focal/300,'estimated_not_measured':True,'sky_is_confidence':False,'seconds':time.perf_counter()-started,'no_download':True}
 return {'depth_path':str(out/'da3_m.npy'),'metadata':meta}

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--infer',choices=['depthpro','da3']);ap.add_argument('--request');ap.add_argument('--source');ap.add_argument('--photo-folder');args=ap.parse_args()
 if args.infer:
  req=read(args.request);response=Path(req['out'])/(args.infer+'_response.json')
  try:write(response,infer_depthpro(req) if args.infer=='depthpro' else infer_da3(req))
  except Exception as exc:write(response,{'error':str(exc)[:1200]});raise
 else:print(json.dumps(prepare_depths(args.source,args.photo_folder),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
