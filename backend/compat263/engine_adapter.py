"""A local, real Re-Click operator adapter. Existing project files are read-only.

Only the nonnegative component is passed to the unchanged physical operators.
Signed negative residual is added once after this combined operator, explicitly.
"""
from pathlib import Path
from contextlib import ExitStack, contextmanager
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import types

from runtime_paths import HERE, APP, ENGINE, FILM_PYTHON, COMPOSITOR, MODEL_FILE, DATA
from depth_memory import attach as attach_depth
from atomic_json import atomic_json

def _load_source(name,path,transform=None):
    module=types.ModuleType(name);module.__file__=str(path);module.__package__=name.rpartition('.')[0]
    module.__spec__=importlib.util.spec_from_file_location(name,path)
    sys.modules[name]=module
    code=path.read_text('utf-8');exec(compile(transform(code) if transform else code,str(path),'exec'),module.__dict__)
    return module

def _film_runtime(data_root=None):
    """Build only isolated source/data adapters below V6, using shipped transforms."""
    prepare_file=APP/'deploy/film_isolation/prepare.py'
    dependencies=[prepare_file,APP/'deploy/film_isolation/private/physical_io.py',APP/'deploy/film_isolation/public/convert.py',
                  ENGINE/'film_runtime.py',ENGINE/'film_v4_runtime.py',ENGINE/'studio_options.py',APP/'film_runner.py',APP/'film_pass_cache.py']
    digest=hashlib.sha256(b'v6-independent-film-v1')
    dependencies.extend([ENGINE/'film_manifest.json',ENGINE.parents[1]/'outputs/camera_studio_20261103/film_catalog.json'])
    dependencies.extend(sorted(path for path in (ENGINE/'vendor/spektrafilm/src/spektrafilm').rglob('*') if path.is_file() and '__pycache__' not in path.parts and path.suffix not in ('.pyc','.nbc','.nbi')))
    for path in dependencies:digest.update(str(path.relative_to(APP.parents[1])).encode());digest.update(path.read_bytes())
    key=digest.hexdigest()[:20];target=Path(data_root or DATA)/'runtime/film'/key
    if (target/'ready.json').is_file():return target
    target.mkdir(parents=True,exist_ok=True)
    dest=target/'work/camera_studio_next';dest.mkdir(parents=True,exist_ok=True)
    # Copy immutable public stock data and code; do not import a different numpy runtime.
    vendor=ENGINE/'vendor/spektrafilm';vendor_out=dest/'vendor/spektrafilm'
    shutil.copytree(vendor/'src/spektrafilm',vendor_out/'src/spektrafilm',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc','*.nbc','*.nbi'))
    for name in ('LICENSE','README.md','SPEKTRAFILM_LICENSE.txt'):
        if (vendor/name).is_file():shutil.copyfile(vendor/name,vendor_out/name)
    prepare=_load_source('v6_film_prepare',prepare_file);prepare.prepare(APP,target,target)
    shutil.copyfile(ENGINE/'studio_options.py',dest/'studio_options.py');shutil.copyfile(ENGINE/'film_manifest.json',dest/'film_manifest.json')
    catalog=target/'outputs/camera_studio_20261103';catalog.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(ENGINE.parents[1]/'outputs/camera_studio_20261103/film_catalog.json',catalog/'film_catalog.json')
    app_out=target/'work/camera_user_app'
    for name in ('pipeline.py','app_paths.py','compute_settings.py','film_pass_cache.py','rgb_curves.py','color_grade.py','stage_cache.py'):
        shutil.copyfile(APP/name,app_out/name)
    (app_out/'src').mkdir(exist_ok=True);shutil.copyfile(APP/'src/color-grades.json',app_out/'src/color-grades.json')
    atomic_json(target/'ready.json',{'sourceFingerprint':key,'existingSourcesModified':False,'runtime':'isolated real physical converter'})
    return target

def _physical_environment(data,device,notify):
    import lens_compute
    os.environ.update(EVOVISION_DATA_ROOT=str(data),EVOVISION_CACHE_ROOT=str(data/'cache'),EVOVISION_CONFIG_ROOT=str(data/'runtime'),
                      EVOVISION_PORTABLE='1',PYTHONDONTWRITEBYTECODE='1',NUMBA_CACHE_DIR=str(data/'cache/numba'),HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    # Development source uses its existing read-only model. No installed profile or grant is opened.
    os.environ.pop('EVOVISION_DESKTOP',None);os.environ.pop('EVOVISION_MODEL_ROOT',None)
    from legacy_catalog import pipeline_module
    pipeline=pipeline_module()
    import torch
    import compute_settings
    selected='cuda' if device=='cuda' or device=='auto' and torch.cuda.is_available() else 'cpu'
    if selected=='cuda' and not torch.cuda.is_available():raise ValueError('当前 NVIDIA GPU 不可用，请在设置的处理设备中选择自动或 CPU。')
    compute_settings.save(data,{'gpu_enabled':selected=='cuda','gpu_device':0,'keep_model':False,'performance_mode':'auto'})
    portable=_load_source('v6_portable_depth_transform',APP/'deploy/windows_portable_depth.py')
    adapter=APP.parent/'camera_return_20261103/depth_adapter.py'
    def portable_model_source(text):
        result=portable.portable_depth_source('work/camera_return_20261103/depth_adapter.py',text)
        marker='from app_paths import model_path;weights=model_path()'
        if result.count(marker)!=1:raise ValueError('Portable model path contract changed.')
        result=result.replace(marker,'weights=Path(os.environ["EVOVISION_V6_MODEL_FILE"])')
        # Pre-Ampere CUDA devices cannot execute the model's bfloat16 path.
        return result.replace("if device.startswith('cuda') else nullcontext()",
                              "if device.startswith('cuda') and torch.cuda.is_bf16_supported(including_emulation=False) else nullcontext()")
    os.environ['EVOVISION_V6_MODEL_FILE']=str(MODEL_FILE)
    depth=_load_source('v6_portable_depth',adapter,portable_model_source)
    def infer(kind,source,out,camera=None,progress=None):
        if kind!='da3':raise ValueError('Only the existing DA3 Metric analysis is available.')
        out=Path(out);out.mkdir(parents=True,exist_ok=True)
        notify(10,'analysis','正在本机运行真实 DA3 Metric 深度模型')
        request={'source':str(source),'out':str(out),'camera':camera,'compute':{'gpu_enabled':selected=='cuda','gpu_device':0}}
        try:
            return depth.infer_da3(request)
        except RuntimeError as error:
            if device!='auto' or selected!='cuda' or not lens_compute.accelerator_failure(error):raise
        depth._MODEL_CACHE.clear()
        lens_compute.release_cuda_memory()
        notify(10,'analysis','CUDA 深度分析不可用，正在使用 CPU 运行相同模型')
        request['compute']['gpu_enabled']=False
        return depth.infer_da3(request)
    pipeline.run_local_depth=infer
    # Apply only the established deployment's numerically equivalent FFT scheduling.
    optim=_load_source('v6_gpu_optimizations',APP/'deploy/gpu_optimizations.py')
    lib=COMPOSITOR
    if str(lib) not in sys.path:sys.path.insert(0,str(lib))
    import m2
    composition=_load_source('m2.depth_composition',lib/'m2/depth_composition.py',lambda text:optim.optimize('work/compositor/m2/depth_composition.py',text))
    surface=_load_source('surface_v2',ENGINE/'surface_v2.py',lambda text:optim.optimize('work/camera_studio_next/surface_v2.py',text))
    surface.APP=COMPOSITOR
    lens_compute.attach(surface,composition,device=='auto',notify)
    return pipeline,compute_settings,selected

@contextmanager
def use_photo_depth(job, work, analysis_key, signature, pipeline, notify):
    import photo_analysis
    prepare = photo_analysis.prepare
    target = Path(job['dataRoot']) / 'analysis' / analysis_key
    version = pipeline.component_version(pipeline.ROOT / 'work/camera_rgbdw_20261103/minimal_input.py')
    stats = {'access': 'geometry-cache'}
    with ExitStack() as handles:
        def cached(photo, folder, progress=lambda *args: None, geometry=True):
            entry = job.get('depthMemory', {}).get(analysis_key)
            try:
                attached = attach_depth(entry, signature, version, handles)
            except (OSError, ValueError, KeyError, BufferError):
                attached = None
            if attached is None:
                result = prepare(photo, folder, progress, geometry)
                stats['access'] = 'analysis-store'
            else:
                arrays, record = attached
                result = arrays, record, target
                stats['access'] = 'memory'
                notify(24, 'lens', '已复用内存中的照片深度')
            # The service can retire a superseded job as soon as depth is available.
            atomic_json(work/'depth-ready.json', {'key': analysis_key})
            return result
        photo_analysis.prepare = cached
        try:
            yield stats
        finally:
            photo_analysis.prepare = prepare


def apply_lens_optics(rendered, original, settings, notify):
    from optics import apply_optics
    from optics_compute import gaussian_blur
    lens = settings['lens']
    optical, details = apply_optics(rendered, settings['optics'], focal_mm=lens['focal_mm'],
        aperture=lens['aperture'], sensor_long_mm=lens['sensor_long_mm'], blur=gaussian_blur,
        progress=lambda pct,msg: notify(58 + float(pct)*.08, 'lens', msg))
    if original is rendered and details['strict_bypass']:
        return original, details
    strength = settings['optics']['effect_strength'] / 100
    return (1-strength)*original + strength*optical, details


def run_job(job, work):
    import numpy as np
    import cv2
    from PIL import Image
    import image_io
    from legacy_catalog import validate_plugin
    started=time.perf_counter();data=Path(job['dataRoot']).resolve();work=Path(work).resolve()
    if not work.is_relative_to(data/'jobs'):raise ValueError('Task output must remain in the independent V6 job directory.')
    source=Path(job['sourcePath']).resolve()
    if not source.is_relative_to(data/'images') or source.name!='linear.npy':raise ValueError('Task source is not a registered V6 image.')
    settings=validate_plugin(job['settings']);input_rgb=image_io.validate_pixels(np.load(source,allow_pickle=False));original_shape=input_rgb.shape
    def notify(percent,stage,message):atomic_json(work/'progress.json',{'progress':float(percent),'stage':stage,'message':str(message)})
    notify(1,'starting','读取已登记的原生浮点图像')
    analysis_only=job['purpose']=='focus-analysis'
    lens_active=analysis_only or settings['lens']['enabled'] and settings['optics']['effect_strength']>0;film_active=settings['film']['enabled']
    result=input_rgb
    if (lens_active or film_active) and job['resolutionPolicy']=='working-copy' and max(result.shape[:2])>job['workingMaxEdge']:
        scale=job['workingMaxEdge']/max(result.shape[:2]);result=cv2.resize(result,(max(1,round(result.shape[1]*scale)),max(1,round(result.shape[0]*scale))),interpolation=cv2.INTER_AREA)
    if lens_active and max(result.shape[:2])>2048:raise ValueError('engine_limit:真实镜头算子长边上限2048，不自动缩小或上采样。')
    metadata={'imageId':job['imageId'],'instanceId':job['instanceId'],'revision':job['revision'],'width':result.shape[1],'height':result.shape[0],
              'sourceWidth':original_shape[1],'sourceHeight':original_shape[0],'resolutionPolicy':job['resolutionPolicy'],'downsampled':result.shape!=original_shape,
              'upsampled':False,'colorSpace':'linear-srgb','pixelFormat':'rgb-f32-le','settings':settings,'engine':'real Re-Click source + established portable transforms',
              'cloudCalls':0,'negativePolicy':job['negativePolicy'],'negativeResidualSemantics':'Physical chain processes positive light max(input,0); unprocessed negative min(input,0) is added exactly once at combined-plugin output.',
              'negativeResidualValues':int(np.count_nonzero(result<0)), 'sourceSha256':job['sourceMetadata']['sha256'],'stages':{},'preview':'SDR sRGB; display clipped; not an export source'}
    if not lens_active and not film_active:
        output=result.copy();metadata['strictBypass']=True
    else:
        if job['negativePolicy']=='reject' and np.any(result<0):raise ValueError('The real physical operator requires nonnegative light. Signed source remains available for export.')
        residual=np.minimum(result,0);positive=np.maximum(result,0)
        focus_mode = settings['lens'].get('focus_mode', 'legacy')
        untouched_lens = not lens_active
        reused_lens = None
        if lens_active and job.get('reuseLensJob') and not analysis_only:
            from reclick_cache import reuse_lens
            begun = time.perf_counter()
            reused_lens = reuse_lens(job, data, positive.shape)
        if reused_lens is not None:
            positive, stage = reused_lens
            stage['seconds'] = time.perf_counter() - begun
            metadata['stages']['lens'] = stage
            keys = stage['cache']
            atomic_json(work/'lens-cache.json', {k:keys[k] for k in ('geometryKey','lensKey','analysisKey')})
            atomic_json(work/'depth-ready.json', {'key':keys['analysisKey']})
            notify(66, 'lens', '已复用这张照片的镜头成片')
        elif lens_active and focus_mode == 'preserve' and not analysis_only:
            begun = time.perf_counter()
            positive, optics = apply_lens_optics(positive, positive, settings, notify)
            untouched_lens = optics['strict_bypass']
            metadata['stages']['lens'] = {
                'seconds':time.perf_counter()-begun, 'device':'cpu', 'optics':optics,
                'focus':{'mode':'preserve', 'source':'original_depth_of_field', 'distanceM':None, 'xy':None},
                'cache':{'geometry':'skipped', 'depth':'skipped'}}
        elif lens_active:
            pipeline,compute_settings,device=_physical_environment(data,job.get('device','auto'),notify)
            proxy_scale=max(1.,float(np.percentile(positive.max(-1),99.9)));proxy_rgb=np.clip(positive/proxy_scale,0,1)
            proxy_hash=hashlib.sha256(proxy_rgb.tobytes()+str(job['sourceMetadata'].get('focal35mm')).encode()).hexdigest()
            photo_id=job['imageId']+'-'+proxy_hash[:16];photo_folder=data/'photos'/photo_id;photo_folder.mkdir(parents=True,exist_ok=True)
            proxy=photo_folder/'analysis-proxy.png'
            if not proxy.is_file():Image.fromarray(np.uint8(np.clip(image_io.srgb_encode(proxy_rgb),0,1)*255+.5),'RGB').save(proxy)
            photo={'id':photo_id,'_source':str(proxy),'upload_metadata':{'exif':{'focal_35mm':job['sourceMetadata'].get('focal35mm')}}}
            from gpu_runtime import session
            import stage_cache
            from photo_analysis import identity as analysis_identity
            analysis_key,analysis_signature=analysis_identity(photo)
            if analysis_only:
                import photo_analysis
                with compute_settings.using(data), use_photo_depth(job, work, analysis_key, analysis_signature, pipeline, notify):
                    photo_analysis.prepare(photo, photo_folder, lambda pct,msg:notify(pct,'analysis',msg))
                return
            code_files=[Path(__file__),HERE/'lens_compute.py',APP/'pipeline.py',APP/'photo_analysis.py',APP/'gpu_runtime.py',APP/'optics.py',APP/'deploy/windows_portable_depth.py',APP/'deploy/gpu_optimizations.py',
                        ENGINE/'surface_v2.py',ENGINE/'psf_styles.py',APP.parent/'camera_style_20261103/style_psf.py',APP.parent/'camera_psf_styles_20261104/authored_styles.py',
                        APP.parent/'camera_rgbdw_20261103/minimal_input.py',APP.parent/'camera_return_20261103/depth_adapter.py',APP.parent/'camera_focus_budget/focus_binding.py',
                        APP.parent/'camera_unified_20261103/unified_optics.py',COMPOSITOR/'m2/depth_composition.py',COMPOSITOR/'m2/depth_surfaces.py']
            focus_resolver = None
            if focus_mode == 'auto':
                from autofocus import for_photo
                def focus_resolver(arrays):
                    return for_photo(source.parent, job['sourceMetadata']['sha256'], arrays, proxy)
                code_files.append(HERE/'autofocus.py')
            import torch
            geometry_key=stage_cache.key('v6-native-float-geometry-v1',source_sha256=job['sourceMetadata']['sha256'],positive_sha256=hashlib.sha256(np.ascontiguousarray(positive).tobytes()).hexdigest(),
                        shape=list(positive.shape),resolution_policy=job['resolutionPolicy'],quality=job['quality'],lens=settings['lens'],analysis_key=analysis_key,analysis_signature=analysis_signature,
                        auto_photo=job['imageId'] if focus_resolver is not None else None,
                        engine=pipeline.component_version(*code_files),device=device,requested_device=job.get('device','auto'),gpu_device=0,torch_version=torch.__version__)
            lens_key=stage_cache.key('v6-native-float-lens-v1',geometry=geometry_key,optics=settings['optics'],optics_engine=pipeline.component_version(HERE/'optics_compute.py'))
            atomic_json(work/'lens-cache.json', {'geometryKey':geometry_key, 'lensKey':lens_key, 'analysisKey':analysis_key})
            cache=stage_cache.StageCache(data);geometry_hit='included_in_lens'
            with compute_settings.using(data), session('auto'), use_photo_depth(job, work, analysis_key, analysis_signature, pipeline, notify) as depth_stats:
                begun=time.perf_counter()
                def compute_lens():
                    nonlocal geometry_hit
                    rendered,lens_meta,geometry_hit=cache.array(geometry_key,positive.shape,
                        lambda:pipeline._render_geometry(photo,photo_folder,positive,positive,[positive.shape[1],positive.shape[0]],settings['lens'],lambda pct,msg:notify(5+float(pct)*.55,'lens',msg),focus_resolver=focus_resolver),
                        lambda:notify(58,'lens','复用无损镜头几何缓存'))
                    optical,optical_meta=apply_lens_optics(rendered,positive,settings,notify)
                    return optical,{'geometry':lens_meta,'optics':optical_meta}
                positive,details,lens_hit=cache.array(lens_key,positive.shape,compute_lens,lambda:notify(66,'lens','复用无损镜头上游'))
                actual_backend=details.get('geometry',{}).get('geometry',{}).get('composition_backend',device)
                bound=details['geometry']
                details['focus']={'mode':focus_mode,'source':bound['focus_source'],'distanceM':bound['focus_m'],'xy':bound['focus_xy']}
                metadata['stages']['lens']={'seconds':time.perf_counter()-begun,'device':actual_backend,**details,'analysisProxy':'8-bit SDR geometry-only proxy; actual physical RGB remains native float32','analysisProxyScale':proxy_scale,
                    'sourceFocal35mm':job['sourceMetadata'].get('focal35mm'),'cache':{'lens':lens_hit,'geometry':geometry_hit,'depth':depth_stats['access'],'lensKey':lens_key,'geometryKey':geometry_key,'analysisKey':analysis_key}}
                if not (work/'depth-ready.json').is_file():
                    atomic_json(work/'depth-ready.json', {'key': analysis_key})
        # Publish a signed lens-stage view, but do not feed its residual through film twice.
        upstream=result if untouched_lens else np.asarray(positive+residual,np.float32)
        np.save(work/'upstream.npy',upstream,allow_pickle=False)
        (work/'upstream.png').write_bytes(image_io.preview_bytes(upstream));atomic_json(work/'upstream.json',{**{k:metadata[k] for k in ('imageId','width','height','colorSpace','pixelFormat','downsampled','sourceWidth','sourceHeight')},'stage':'lens' if lens_active else 'source','negativeResidualAddedForDisplayOnly':True})
        if film_active:
            notify(68,'film','运行真实光谱胶片物理流程')
            runtime=_film_runtime(data);film_dir=work/'film';film_dir.mkdir();film_input=work/'film-positive.npy';np.save(film_input,np.asarray(positive,np.float32),allow_pickle=False)
            film_job=work/'film-job.json';atomic_json(film_job,{'input_path':str(film_input),'output_dir':str(film_dir),'native_only':True,'settings':{k:v for k,v in settings['film'].items() if k!='enabled'},'input_provenance':{'kind':'V6 positive-light lens result','negativeResidualExcluded':True}})
            env=os.environ.copy();env.update(EVOVISION_DATA_ROOT=str(data),EVOVISION_CACHE_ROOT=str(data/'cache'),EVOVISION_CONFIG_ROOT=str(data/'runtime'),EVOVISION_FILM_SCRATCH=str(film_dir),PYTHONDONTWRITEBYTECODE='1',NUMBA_CACHE_DIR=str(data/'cache/numba'),HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
            begun=time.perf_counter()
            with (film_dir/'worker.log').open('w',encoding='utf-8') as log:
                env['EVOVISION_FILM_COMPUTE']='cpu' if job.get('device')=='cpu' else 'auto'
                env['EVOVISION_FILM_NATIVE_ONLY']='1'
                # Read the matching film interpreter's compiled dependencies;
                # the public converter writes them under the user's cache.
                bytecode='pycache_prefix='+str(data/'cache/film-python')
                process=subprocess.Popen([str(FILM_PYTHON),'-B','-X',bytecode,str(runtime/'work/camera_user_app/film_runner.py'),str(film_job)],cwd=runtime,env=env,stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                while process.poll() is None:
                    try:
                        event=json.loads((film_dir/'film_progress.json').read_text('utf-8'));notify(68+float(event['progress'])*28,'film',event['message'])
                    except (OSError,ValueError,KeyError):pass
                    time.sleep(.15)
                reply=json.loads((film_dir/'film_reply.json').read_text('utf-8')) if (film_dir/'film_reply.json').is_file() else {}
                if process.returncode or 'error' in reply:raise RuntimeError(reply.get('error','真实胶片执行器退出，详见本任务film/worker.log。'))
            positive=np.load(reply['result']['native_linear_path'],allow_pickle=False)
            if positive.shape!=residual.shape:raise ValueError('Physical film changed native pixel dimensions unexpectedly.')
            used=film_dir/'film-device.json'
            compute=json.loads(used.read_text('utf8')) if used.is_file() else {'device':'cache'}
            metadata['stages']['film']={'seconds':time.perf_counter()-begun,**compute,'realPhysicalEngine':True,'resultMetadata':str(Path(reply['result']['metadata_path']).name) if 'metadata_path' in reply['result'] else None}
        output=np.asarray(positive+residual,np.float32) if film_active else upstream
        metadata['strictBypass']=untouched_lens and not film_active
    output=image_io.validate_pixels(output);notify(98,'saving','保存原生浮点结果与独立SDR预览')
    np.save(work/'linear.npy',output,allow_pickle=False);(work/'preview.png').write_bytes(image_io.preview_bytes(output));metadata.update(seconds=time.perf_counter()-started,min=float(output.min()),max=float(output.max()),aboveWhiteValues=int(np.count_nonzero(output>1)),negativeValues=int(np.count_nonzero(output<0)))
    atomic_json(work/'metadata.json',metadata);notify(100,'completed','真实成像完成')
    return metadata

def main():
    sys.dont_write_bytecode=True
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    request=Path(sys.argv[1]).resolve();job=json.loads(request.read_text('utf-8'));work=request.parent
    try:run_job(job,work)
    except Exception as exc:
        atomic_json(work/'error.json',{'error':type(exc).__name__+': '+str(exc)});traceback.print_exc();raise

if __name__=='__main__':main()
