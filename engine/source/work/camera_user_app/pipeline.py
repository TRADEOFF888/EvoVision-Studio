"""Independent user-app imaging. Historical inputs are opened read-only.

All new caches, depth preparations and results live below this app's data/.
The original research workbench and its catalog are never mutated here.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import types

sys.dont_write_bytecode = True

import numpy as np
from PIL import Image
from PIL import ImageCms, PngImagePlugin
import rgb_curves
import color_grade
import stage_cache
import app_paths

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ENGINE = ROOT / 'work/camera_studio_next'
for _path in (ENGINE, ROOT/'work/camera_return_20261103', ROOT/'work/camera_rgbdw_20261103', ROOT/'work/camera_focus_budget'):
    if str(_path) not in sys.path:sys.path.insert(0, str(_path))

LUMA = np.array([.2126, .7152, .0722], np.float32)
PREPROCESS_DEFAULTS = dict(exposure_ev=0., temperature=0., tint=0., contrast=0., highlights=0., shadows=0.)
LENS_DEFAULTS = dict(enabled=True, style_id='clean', focal_mm=50., aperture=8., sensor_long_mm=36., focus_xy=None, focus_m=None, samples=512)
FILM_DEFAULTS = dict(enabled=True, film_profile='kodak_vision3_250d', print_profile='kodak_2383', response_mode='photo_balanced', color_mode='stock', process_mode='auto', grain=True, halation=True)
EXPORT_DEFAULTS = dict(format='png',jpeg_quality=95,max_edge=0,filename='EvoVision-ReClick',sharpen=0.,include_metadata=True)


class Cancelled(RuntimeError):pass


def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream, 'sha256').hexdigest()


def read(path):return json.loads(Path(path).read_text('utf-8'))


def write(path, value):
    path = Path(path);path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), 'utf-8')
    for attempt in range(30):
        try:temporary.replace(path);break
        except PermissionError:
            if attempt==29:raise
            time.sleep(.01)


def number(value, low, high, label):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{label}必须在{low}到{high}之间。')
    return float(value)


def validate_settings(value):
    if not isinstance(value, dict):raise ValueError('settings必须是对象。')
    from psf_styles import STYLES
    from studio_options import validate_film_options
    from optics import validate_optics
    for key in ('lens', 'optics', 'preprocess', 'film', 'export'):
        if key in value and not isinstance(value[key], dict):raise ValueError(key+'必须是对象。')
    lens = {**LENS_DEFAULTS, **value.get('lens', {})}
    if type(lens['enabled']) is not bool:raise ValueError('镜头开关必须是布尔值。')
    if not isinstance(lens['style_id'], str) or lens['style_id'] not in STYLES:raise ValueError('未知PSF风格。')
    for key, low, high in [('focal_mm', 8, 300), ('aperture', .95, 32), ('sensor_long_mm', 3, 70)]:
        lens[key] = number(lens[key], low, high, key)
    if type(lens['samples']) is not int or lens['samples'] not in (512, 1024):raise ValueError('采样数仅支持512/1024。')
    if lens['focus_m'] in ('', None):lens['focus_m'] = None
    else:lens['focus_m'] = number(lens['focus_m'], .05, 10000, '对焦距离')
    if lens['focus_xy'] is not None:
        if not isinstance(lens['focus_xy'], (list, tuple)) or len(lens['focus_xy']) != 2:raise ValueError('对焦点需要x/y坐标。')
        lens['focus_xy'] = [number(v, 0, 1, '对焦坐标') for v in lens['focus_xy']]
    preprocess = {**PREPROCESS_DEFAULTS, **value.get('preprocess', {})}
    for key in PREPROCESS_DEFAULTS:
        preprocess[key] = number(preprocess[key], -6 if key=='exposure_ev' else -100, 6 if key=='exposure_ev' else 100, key)
    preprocess['rgb_curves']=rgb_curves.validate(preprocess.get('rgb_curves'))
    preprocess['color_grade'] = color_grade.validate(preprocess.get('color_grade'))
    film_input = {**FILM_DEFAULTS, **value.get('film', {})}
    if type(film_input['enabled']) is not bool:raise ValueError('胶片开关必须是布尔值。')
    film = {**validate_film_options(film_input), 'enabled': film_input['enabled'], 'render_version': 'v4'}
    catalog = film_profiles()
    for key, group in [('film_profile', 'film'), ('print_profile', 'print')]:
        profile = film_input[key]
        if not isinstance(profile, str) or not any(p['id']==profile and p.get('available', True) for p in catalog[group]):raise ValueError('未知或不可用的片种：'+str(profile))
        film[key] = profile
    positive = next(p for p in catalog['film'] if p['id']==film['film_profile'])['type']=='positive'
    if positive and film['process_mode']=='print':raise ValueError('反转片请选择自动或直扫。')
    if not positive and film['process_mode']=='film_scan' and (film['response_mode']!='stock' or film['color_mode']!='stock'):raise ValueError('负片直扫需选择原生响应和片种颜色。')
    return dict(lens=lens, preprocess=preprocess, optics=validate_optics(value.get('optics', {})), film=film, export=validate_export(value.get('export',{})))


def validate_export(value):
    if not isinstance(value,dict):raise ValueError('导出设置必须是对象。')
    if set(value)-set(EXPORT_DEFAULTS)-{'rgb_curves','color_grade'}:raise ValueError('未知导出设置。')
    result={**EXPORT_DEFAULTS,**value}
    aliases={'jpg':'jpeg','tif':'tiff'}
    result['format']=aliases.get(result['format'],result['format']) if isinstance(result['format'],str) else result['format']
    if result['format'] not in ('png','jpeg','tiff','npy'):raise ValueError('导出格式仅支持PNG/JPEG/TIFF/NPY。')
    if type(result['jpeg_quality']) is not int or not 1<=result['jpeg_quality']<=100:raise ValueError('JPEG质量需为1–100整数。')
    if type(result['max_edge']) is not int or not 0<=result['max_edge']<=8192:raise ValueError('导出长边需为0–8192整数；0保持原尺寸。')
    result['sharpen']=number(result['sharpen'],0,100,'导出锐化')
    if type(result['include_metadata']) is not bool:raise ValueError('参数记录开关必须是布尔值。')
    filename=result['filename']
    if not isinstance(filename,str) or not filename.strip() or len(filename)>100 or any(ord(c)<32 or c in '<>:"/\\|?*' for c in filename):raise ValueError('文件名不能包含路径或系统保留字符。')
    filename=filename.strip().rstrip('. ')
    if filename in ('.','..','') or filename.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}:raise ValueError('文件名无效。')
    if Path(filename).suffix.lower() in ('.png','.jpg','.jpeg','.tif','.tiff','.npy'):filename=Path(filename).stem
    result['filename']=filename;result['rgb_curves']=rgb_curves.validate(result.get('rgb_curves'))
    result['color_grade'] = color_grade.validate(result.get('color_grade'))
    return result


def film_profiles():
    catalog = read(ROOT/'outputs/camera_studio_20261103/film_catalog.json')
    return {key: [{k: p.get(k) for k in ('id', 'name', 'type', 'available', 'target_print', 'recommended_print')} for p in catalog[key]] for key in ('film', 'print')}


def defaults():
    from studio_options import public_options, validate_film_options
    from optics import validate_optics
    return dict(lens=copy.deepcopy(LENS_DEFAULTS), preprocess={**copy.deepcopy(PREPROCESS_DEFAULTS),'rgb_curves':rgb_curves.validate(),'color_grade':color_grade.validate()}, optics=validate_optics({}), film={**validate_film_options(FILM_DEFAULTS), **FILM_DEFAULTS}, export=validate_export({}), film_options=public_options())


def srgb_decode(rgb):return np.where(rgb<=.04045, rgb/12.92, ((rgb+.055)/1.055)**2.4).astype(np.float32)


def srgb_encode(rgb):return np.where(rgb<=.0031308, 12.92*rgb, 1.055*np.maximum(rgb, 0)**(1/2.4)-.055)


def resize(array, size):
    h, w = array.shape[:2]
    if max(h, w)<=size:return array.copy()
    wh = (max(1, round(w*size/max(h,w))), max(1, round(h*size/max(h,w))))
    if array.ndim==2:return np.asarray(Image.fromarray(array).resize(wh, Image.Resampling.BILINEAR), np.float32)
    return np.stack([np.asarray(Image.fromarray(array[...,i]).resize(wh, Image.Resampling.LANCZOS), np.float32) for i in range(array.shape[-1])], -1)


def apply_color_controls(rgb, options):
    result, curves = rgb_curves.apply(rgb, options.get('rgb_curves'))
    return color_grade.apply(result, options.get('color_grade')), curves


def apply_preprocess(rgb, options):
    """Explicit display-referred controls in linear RGB; no hidden auto tone."""
    o = {**PREPROCESS_DEFAULTS, **options}
    if all(o[key]==0 for key in PREPROCESS_DEFAULTS):
        result, curve_meta = apply_color_controls(rgb, o)
        identity = curve_meta['identity'] and not color_grade.active(color_grade.validate(o.get('color_grade')))
        return result, {'identity':identity,'settings':o,'rgb_curves':curve_meta}
    a = np.asarray(rgb, np.float32)*2**o['exposure_ev']
    temperature, tint = o['temperature']/100, o['tint']/100
    gains = np.array([2**(.35*temperature+.14*tint), 2**(-.14*tint), 2**(-.35*temperature+.14*tint)], np.float32)
    a = a*gains
    y = np.maximum(a@LUMA, 0)
    contrast = 2**(o['contrast']/100)
    adjusted = .184*np.power(np.maximum(y, 1e-8)/.184, contrast)
    adjusted = np.where(y==0, 0, adjusted)
    shadow_weight = np.exp(-y/.18)
    highlight_weight = y/(y+.65)
    adjusted *= 2**(o['shadows']/100*shadow_weight + o['highlights']/100*highlight_weight)
    gain = np.divide(adjusted, y, out=np.ones_like(y), where=y>0)
    result,curve_meta=apply_color_controls(np.maximum(a*gain[...,None],0).astype(np.float32),o)
    return result, {'identity': False, 'settings': o, 'white_balance_gains': gains.tolist(), 'domain': 'linear_sRGB_display_referred','rgb_curves':curve_meta}


def reuse_legacy_depth(photo, folder):
    """Copy only hash-verified depth arrays and a rewritten record into new data."""
    legacy = photo.get('_legacy_folder')
    if not legacy:return False
    from depth_adapter import DA3_REV, DA3_WEIGHTS, VERSION, validate
    record_path = Path(legacy)/'analysis_return/depth_models.json'
    if not record_path.is_file():return False
    record = read(record_path)
    source = Path(photo['_source'])
    with Image.open(source) as image:wh = image.size
    if record.get('schema')!=VERSION or record.get('source_sha256')!=sha(source) or record.get('native_wh')!=list(wh):return False
    da3 = record.get('models', {}).get('da3_metric', {})
    if da3.get('model_revision')!=DA3_REV or da3.get('model_weights_sha256')!=DA3_WEIGHTS:return False
    arrays = {}
    for key, model in record['models'].items():
        if model.get('status')!='ready':continue
        source_array = Path(model['path'])
        if not source_array.is_file() or sha(source_array)!=model['sha256']:return False
        arrays[key] = (source_array, validate(np.load(source_array, allow_pickle=False), wh))
    if 'da3_metric' not in arrays:return False
    destination = Path(folder)/'analysis_return';destination.mkdir(parents=True, exist_ok=True)
    rewritten = copy.deepcopy(record)
    for key, (source_array, _) in arrays.items():
        target = destination/(key+'_m.npy');shutil.copyfile(source_array, target)
        rewritten['models'][key].update(path=str(target), sha256=sha(target), metadata_path=None, user_app_read_only_cache_copy=True)
    rewritten.update(source_path=str(source), selected_depth_path=rewritten['models']['da3_metric']['path'], legacy_files_written=False, user_app_cache_source=str(record_path))
    write(destination/'depth_models.json', rewritten)
    return True


def run_local_depth(kind, source, out, camera=None, progress=None):
    """Offline inference runner with an explicit, unmigrated model location."""
    out=Path(out).resolve()
    if not out.is_relative_to(app_paths.data_root()):raise ValueError('深度推理仅允许写入当前照片资料库。')
    request=out/(kind+'_request.json');response=out/(kind+'_response.json')
    write(request,{'source':str(source),'out':str(out),'camera':camera})
    if kind=='da3' and os.environ.get('EVOVISION_PORTABLE')=='1':
        from depth_worker import infer
        return infer(read(request),app_paths.data_root(),progress)
    environment=os.environ.copy()
    environment.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    for key in ('DEEPSEEK_API_KEY','CAMERA_STUDIO_VISION_KEY'):environment.pop(key,None)
    log_path=out/(kind+'_worker.log')
    with log_path.open('w',encoding='utf-8') as log:
        process=subprocess.Popen([sys.executable,str(HERE/'user_depth_runner.py'),'--infer',kind,'--request',str(request)],stdout=log,stderr=log,env=environment,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        started=time.monotonic()
        try:
            while process.poll() is None:
                if time.monotonic()-started>600:raise RuntimeError(kind+' 本地推理超过600秒。')
                if progress:progress(12 if kind=='depthpro' else 17,'正在本机运行 '+('Depth Pro' if kind=='depthpro' else 'DA3 Metric'))
                time.sleep(.15)
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(timeout=3)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
    if process.returncode:
        detail=read(response).get('error') if response.is_file() else log_path.read_text('utf-8',errors='replace')[-1200:]
        raise RuntimeError(kind+' 本地推理失败：'+str(detail))
    return read(response)


def isolated_depth_preparer(progress=None):
    # Clone only the function's globals. Never patch depth_adapter or the
    # historical workbench, including when a different app runs in parallel.
    import depth_adapter
    original=depth_adapter.prepare_depths
    runner=run_local_depth if progress is None else lambda kind,source,out,camera=None:run_local_depth(kind,source,out,camera,progress=progress)
    namespace={**original.__globals__,'run_local':runner}
    cloned=types.FunctionType(original.__code__,namespace,original.__name__,original.__defaults__,original.__closure__)
    cloned.__kwdefaults__=original.__kwdefaults__
    return cloned


def source_focal_35mm(photo):
    # normalized_image reads these tags from the original bytes, before EXIF
    # rotation, colour conversion, or reduction to the working image.
    value=photo.get('upload_metadata',{}).get('exif',{}).get('focal_35mm')
    if type(value) in (float,int) and math.isfinite(value) and 1<=value<=65534:
        return float(value),'exif_35mm_equivalent'
    return 35.,'assumed_35mm_equivalent'


def portable_metric_depth(photo, folder, progress):
    from depth_adapter import DA3_REV, DA3_WEIGHTS, validate
    source=Path(photo['_source'])
    with Image.open(source) as im:
        width,height=im.size
    focal,method=source_focal_35mm(photo)
    fp=focal*math.hypot(width,height)/math.hypot(36,24)
    camera=dict(fx=fp,fy=fp,cx=width/2,cy=height/2,source=method,focal_35mm=focal)
    signature=dict(source_sha256=sha(source),source_camera=camera,native_wh=[width,height],
                   model_revision=DA3_REV,model_weights_sha256=DA3_WEIGHTS)
    out=folder/'analysis_portable'
    record=out/'depth_models.json'
    array=out/'da3_m.npy'
    if record.is_file() and array.is_file():
        try:
            saved=read(record)
            if saved['signature']==signature and sha(array)==saved['depth_sha256']:
                return validate(np.load(array,allow_pickle=False),(width,height)),{'record_path':str(record),'source_camera':camera}
        except (OSError,ValueError,KeyError):
            pass
    progress(12,'使用原片等效焦距估算深度' if method.startswith('exif') else '原片缺少等效焦距，按 35 mm 估算深度')
    out.mkdir(parents=True,exist_ok=True)
    result=run_local_depth('da3',source,out,camera,progress)
    depth=validate(np.load(array,allow_pickle=False),(width,height))
    if result['metadata']['source_sha256']!=signature['source_sha256']:
        raise ValueError('照片已变化，请重新处理。')
    write(record,dict(signature=signature,depth_sha256=sha(array),selected_model='da3_metric',
                      inference=result['metadata'],estimated_not_measured=True))
    return depth,{'record_path':str(record),'source_camera':camera}


def _load_depth_uncached(photo, folder, progress):
    folder = Path(folder)
    if os.environ.get('EVOVISION_PORTABLE')=='1':
        return portable_metric_depth(photo,folder,progress)
    if not (folder/'analysis_return/depth_models.json').is_file():reuse_legacy_depth(photo, folder)
    result = isolated_depth_preparer(progress)(photo['_source'], folder, lambda p,m,*_: progress(8+p*.45, m))
    return np.load(result['selected_depth_path'], allow_pickle=False).astype(np.float32), result


def load_depth(photo, folder, progress):
    from photo_analysis import prepare
    arrays, record, _ = prepare(photo, folder, progress, geometry=False)
    return arrays['depth.npy'], record['depth']


def bind_focus(depth, photo, lens):
    if lens['focus_m'] is not None:return lens['focus_m'], 'manual_distance', lens.get('focus_xy')
    xy = lens.get('focus_xy')
    origin = 'user_point'
    if xy is None:
        xy = photo.get('_curated_focus_xy')
        if xy is not None:origin = 'demo_curated_focus_point'
        else:
            xy = photo.get('_subject_xy')
            origin = 'existing_subject_cache' if xy is not None else 'image_center_default'
    if xy is None:xy = [.5, .5]
    from focus_binding import bind_focus as bind
    inverse = 1/depth
    result = bind(np.ones_like(inverse), np.stack([inverse, inverse], -1), xy)
    return float(result['focus_distance_m']), origin, xy


def save_png(path, rgb):
    Image.fromarray(np.uint8(np.clip(srgb_encode(rgb), 0, 1)*255+.5), 'RGB').save(path)


def film_python():
    configured = os.environ.get('EVOVISION_FILM_PYTHON')
    interpreter = Path(configured or read(ENGINE/'film_manifest.json')['python_path'])
    if not interpreter.is_absolute() or not interpreter.is_file():
        raise RuntimeError('找不到胶片运行环境。请将 EVOVISION_FILM_PYTHON 设置为独立胶片环境的 Python 绝对路径。')
    return str(interpreter)


def run_film(input_path, destination, settings, progress):
    job_path = Path(destination)/'film_job.json'
    write(job_path, {'input_path': str(input_path), 'output_dir': str(destination), 'settings': {k:v for k,v in settings.items() if k!='enabled'}, 'input_provenance': {'kind': 'independent_user_app_lens_output', 'input_sha256': sha(input_path)}})
    environment = os.environ.copy()
    environment.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    environment['NUMBA_CACHE_DIR'] = str(app_paths.layout().cache/'numba')
    for key in ('DEEPSEEK_API_KEY', 'CAMERA_STUDIO_VISION_KEY'):environment.pop(key, None)
    with (Path(destination)/'film_worker.log').open('w', encoding='utf-8') as log:
        process = subprocess.Popen([film_python(), str(HERE/'film_runner.py'), str(job_path)], cwd=HERE, env=environment, stdout=log, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        started = time.monotonic()
        try:
            while process.poll() is None:
                if time.monotonic()-started>600:raise RuntimeError('胶片处理超时（600秒）。')
                report = Path(destination)/'film_progress.json'
                if report.is_file():
                    try:r=read(report);progress(80+float(r['progress'])*18, r['message'])
                    except (OSError, ValueError, KeyError):pass
                else:progress(80, '正在运行本地光谱胶片引擎')
                time.sleep(.15)
            response = read(Path(destination)/'film_reply.json') if (Path(destination)/'film_reply.json').exists() else {}
            if process.returncode or response.get('error'):raise RuntimeError(response.get('error', '胶片进程意外退出，请查看本地film_worker.log。'))
            return response['result']
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(timeout=3)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)


def run_tiff(input_path, destination, metadata_path=None):
    """Export display-referred 16-bit sRGB with the installed film environment."""
    environment=os.environ.copy()
    environment.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1')
    for key in ('DEEPSEEK_API_KEY','CAMERA_STUDIO_VISION_KEY'):environment.pop(key,None)
    command=[film_python(),str(HERE/'tiff_runner.py'),str(input_path),str(destination)]
    if metadata_path is not None:command.append(str(metadata_path))
    process=subprocess.run(command,cwd=HERE,env=environment,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if process.returncode:raise RuntimeError('16位TIFF导出失败：'+(process.stderr or process.stdout)[-800:])
    if not Path(destination).is_file():raise RuntimeError('TIFF进程未生成输出文件。')
    return str(destination)


def export_stage(source_path,source_task,settings,quality,output,progress):
    """Export only an existing linear result; never call depth, optics or film."""
    if source_task.get('status')!='completed' or source_task.get('stage') not in ('preprocess','lens','film'):raise ValueError('导出源必须是已完成的非导出阶段。')
    if quality not in ('preview','full') or quality=='full' and source_task.get('quality')!='full':raise ValueError('完整导出必须使用完整成像源。')
    options=validate_export(settings.get('export',{}));source_path=Path(source_path);source_hash=sha(source_path)
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    progress(4,'读取已完成的线性成片；不重新运行镜头或胶片')
    source=np.load(source_path,allow_pickle=False)
    if source.ndim!=3 or source.shape[-1]!=3 or not np.isfinite(source).all() or source.min()<0:raise ValueError('导出源不是有效的线性RGB。')
    result,curves=apply_color_controls(source,options)
    edge=options['max_edge'] or max(source.shape[:2])
    if quality=='preview':edge=min(edge,960)
    result=np.maximum(resize(result,edge),0)
    if options['sharpen']:
        from scipy.ndimage import gaussian_filter
        sigma=.3+.6*max(result.shape[:2])/960
        blurred=gaussian_filter(result,sigma=(sigma,sigma,0),mode='reflect')
        result=np.maximum(result+options['sharpen']/100*1.5*(result-blurred),0).astype(np.float32)
    progress(34,'应用导出曲线、调色预设、尺寸和锐化')
    prefix=output/options['filename'];linear=prefix.with_suffix(prefix.suffix+'.npy');png=prefix.with_suffix(prefix.suffix+'.png');jpeg=prefix.with_suffix(prefix.suffix+'.jpg');tiff=prefix.with_suffix(prefix.suffix+'.tif')
    np.save(linear,np.asarray(result,np.float32))
    metadata={'stage':'export','quality':quality,'source_task_id':source_task['id'],'source_stage':source_task['stage'],'source_quality':source_task['quality'],'source_linear_sha256':source_hash,'source_wh':[source.shape[1],source.shape[0]],'output_wh':[result.shape[1],result.shape[0]],'settings':options,'rgb_curves':curves,'processing_order':['export_RGB_curves','downsize_only','linear_unsharp_mask','encode_once_for_display_files'],'engine_rerun':False,'cloud_calls':0,'float_encoding':'linear_sRGB float32; above-white retained','display_encoding':'sRGB; PNG/JPEG8/TIFF16 clip display range; NPY retains headroom','include_metadata':options['include_metadata']}
    if color_grade.active(options['color_grade']):
        metadata['processing_order'].insert(1, 'export_color_grade')
    metadata_path=output/'metadata.json';write(metadata_path,metadata)
    icc=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes();pixels=np.uint8(np.clip(srgb_encode(result),0,1)*255+.5)
    png_info=None;exif=Image.Exif()
    if options['include_metadata']:
        png_info=PngImagePlugin.PngInfo();png_info.add_text('Software','EvoVision-ReClick');png_info.add_text('Parameters',json.dumps(metadata,ensure_ascii=False))
        exif[305]='EvoVision-ReClick';exif[270]='Export source task '+source_task['id']
    Image.fromarray(pixels,'RGB').save(png,icc_profile=icc,pnginfo=png_info)
    Image.fromarray(pixels,'RGB').save(jpeg,quality=options['jpeg_quality'],subsampling=0,icc_profile=icc,exif=exif)
    progress(62,'导出PNG、JPEG与16位TIFF')
    run_tiff(linear,tiff,metadata_path if options['include_metadata'] else None)
    if sha(source_path)!=source_hash:raise RuntimeError('导出阶段意外修改了输入文件。')
    chosen={'png':png,'jpeg':jpeg,'tiff':tiff,'npy':linear}[options['format']]
    progress(99,'独立导出已完成')
    return dict(image_path=str(png),png_path=str(png),jpeg_path=str(jpeg),linear_path=str(linear),tiff_path=str(tiff),download_path=str(chosen),metadata_path=str(metadata_path),include_metadata=options['include_metadata'],source_task_id=source_task['id'],format=options['format'],bit_depth={'png':8,'jpeg':8,'tiff':16,'npy':32}[options['format']],color_space='sRGB',filename=chosen.name,output_wh=metadata['output_wh'])


def geometry_cache_key(photo, source_sha256, settings, quality):
    lens = settings['lens']
    auto_focus = lens['focus_xy'] is None and lens['focus_m'] is None
    identity = dict(source_sha256=source_sha256, lens=lens,
                    auto_subject_xy=photo.get('_subject_xy') if auto_focus else None,
                    curated_focus_xy=photo.get('_curated_focus_xy') if auto_focus else None,
                    preprocess=color_grade.equivalent_settings(settings['preprocess']), quality=quality, schema='user_app_geometry_v1')
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


@functools.lru_cache(maxsize=128)
def _code_sha(path, modified, size):
    return sha(path)


def component_version(*paths):
    hashes = []
    for path in paths:
        stat = path.stat()
        hashes.append(_code_sha(path, stat.st_mtime_ns, stat.st_size))
    return hashes


def _render_geometry(photo, folder, prepared, original, native_wh, lens, progress, *, focus_resolver=None):
    from photo_analysis import prepare
    import compute_settings
    arrays, record, _ = prepare(photo, folder, progress)
    used = resize(arrays['resolved.npy'], max(original.shape[:2]))
    provenance = record['depth']
    reliability, repair = record['reliability'], record['repair']
    if focus_resolver is None:
        focus, focus_source, xy = bind_focus(used, photo, lens)
    else:
        focus, focus_source, xy = focus_resolver(arrays)
    from psf_styles import profile
    from surface_v2 import render as surface_render
    bank, style = profile(lens['style_id'], lens['samples'])
    # The frozen V2 operator needs [0,1]. Preserve overrange via a shared linear gain.
    scale = max(float(prepared.max()), 1.)
    normalized = np.clip(prepared/scale, 0, 1).astype(np.float32)
    selected_device = compute_settings.device()
    rendered, optics_meta, _ = surface_render(normalized, used, focus, lens, bank, device=selected_device, sky_evidence=provenance.get('skyEvidence'),
                                                progress=lambda p,m:progress(28+float(p)*.34, m))
    details = dict(focus_m=focus, focus_source=focus_source, focus_xy=xy, depth=provenance['record_path'],
                   reliability=reliability, repair=repair, style=style, geometry=optics_meta, rgb_common_scale=scale)
    return rendered*scale, details


def _file_stamp(stat):
    # Windows file handles and path queries can report different ctime values.
    # Compare the shared identity fields on the open handle, and the full stamp on the path.
    return stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_dev, stat.st_ctime_ns


@functools.lru_cache(maxsize=96)
def _source_identity(path, stamp):
    with path.open('rb') as stream:
        if _file_stamp(os.fstat(stream.fileno()))[:-1] != stamp[:-1]:
            raise ValueError('原片已变化，请重新生成。')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        with Image.open(stream) as image:
            native_wh = image.size
        if _file_stamp(path.stat()) != stamp:
            raise ValueError('原片已变化，请重新生成。')
    return digest, native_wh


def _stage_keys(photo, settings, quality, stage, digest, native_wh, output_wh):
    keys = {}
    keys['original'] = stage_cache.key('original-linear-v1', photo=photo['id'], source=digest, quality=quality,
        native_wh=native_wh, output_wh=output_wh, version=component_version(HERE/'pipeline.py'))
    prep_settings = color_grade.equivalent_settings(settings['preprocess'])
    dependencies = [HERE/'rgb_curves.py']
    if 'color_grade' in prep_settings:
        dependencies.extend((HERE/'color_grade.py', color_grade.CATALOG))
    keys['preprocess'] = stage_cache.key('preprocess-v1', upstream=keys['original'], settings=prep_settings,
                                         version=component_version(*dependencies))
    lens = settings['lens']
    if stage != 'preprocess' and lens['enabled'] and settings['optics']['effect_strength'] > 0:
        auto = lens['focus_xy'] is None and lens['focus_m'] is None
        keys['geometry'] = stage_cache.key('geometry-v2', upstream=keys['preprocess'], lens=lens,
            source_optics=source_focal_35mm(photo) if os.environ.get('EVOVISION_PORTABLE')=='1' else 'research',
            auto_focus=[photo.get('_curated_focus_xy'),photo.get('_subject_xy')] if auto else None,
            version=component_version(ENGINE/'surface_v2.py', ENGINE/'psf_styles.py', HERE/'user_depth_runner.py',
                HERE/'photo_analysis.py',HERE/'gpu_runtime.py',
                ROOT/'work/camera_psf_styles_20261104/authored_styles.py', ROOT/'work/camera_style_20261103/style_psf.py',
                ROOT/'work/camera_rgbdw_20261103/minimal_input.py', ROOT/'work/camera_return_20261103/depth_adapter.py',
                ROOT/'work/camera_focus_budget/focus_binding.py', ROOT/'work/camera_unified_20261103/unified_optics.py'))
        keys['lens'] = stage_cache.key('lens-v1', geometry=keys['geometry'], optics=settings['optics'],
                                      version=component_version(HERE/'optics.py'))
    if stage == 'film' and settings['film']['enabled']:
        profiles = ENGINE/'vendor/spektrafilm/src/spektrafilm/data/profiles'
        keys['film'] = stage_cache.key('film-v2', upstream=keys.get('lens', keys['preprocess']), settings=settings['film'],
            version=component_version(HERE/'film_runner.py', HERE/'film_pass_cache.py', ENGINE/'film_v4_runtime.py', ENGINE/'film_runtime.py',
                ENGINE/'studio_options.py', ENGINE/'film_manifest.json', profiles/(settings['film']['film_profile']+'.json'),
                profiles/(settings['film']['print_profile']+'.json'), ROOT/'outputs/camera_studio_20261103/film_catalog.json'))
    return keys


def _task_input(cache, keys, source_path, stamp, shape, native_wh, photo, settings, progress, hits):
    from optics import apply_optics
    def decode():
        with source_path.open('rb') as stream:
            if _file_stamp(os.fstat(stream.fileno()))[:-1] != stamp[:-1]:
                raise ValueError('原片已变化，请重新生成。')
            with Image.open(stream) as image:
                rgb = np.asarray(image.convert('RGB'), np.float32)/255
            if _file_stamp(source_path.stat()) != stamp:
                raise ValueError('原片已变化，请重新生成。')
        return np.clip(resize(srgb_decode(rgb), max(shape[:2])), 0, 1), {}

    @functools.lru_cache(maxsize=1)
    def original():
        rgb, _, _ = cache.array(keys['original'], shape, decode, lambda:progress(3, '缓存原片线性图像'))
        return rgb

    def prepare():
        rgb, info, hits['preprocess'] = cache.array(keys['preprocess'], shape,
            lambda:apply_preprocess(original(), settings['preprocess']), lambda:progress(6,'缓存预处理结果'))
        return rgb, info

    if 'lens' not in keys:
        rgb, prep = prepare()
        return rgb, dict(preprocess=prep)

    lens = settings['lens']
    strength = settings['optics']['effect_strength']/100
    def compute_lens():
        prepared, prep = prepare()
        rendered, geometry, hits['geometry'] = cache.array(keys['geometry'], shape,
            lambda: _render_geometry(photo, cache.tasks.parent/'photos'/photo['id'], prepared,
                prepared if prep['identity'] else original(), native_wh, lens, progress),
            lambda: progress(63,'缓存镜头几何结果'))
        progress(66,'计算光学特征')
        optical, info = apply_optics(rendered, settings['optics'], focal_mm=lens['focal_mm'],
            aperture=lens['aperture'], sensor_long_mm=lens['sensor_long_mm'], progress=lambda p,m:progress(66+float(p)*.1,m))
        return (1-strength)*prepared + strength*optical, dict(preprocess=prep, lens=geometry, optics=info)

    rgb, details, hits['lens'] = cache.array(keys['lens'], shape, compute_lens, lambda:progress(77,'缓存镜头结果'))
    if hits['lens'] == 'hit':
        hits.update(geometry='included_in_lens', preprocess='included_in_lens')
        progress(77,'复用镜头结果')
    return rgb, details


def render(photo, settings, quality, stage, output, data, progress, *, lens_source=None):
    import compute_settings
    with compute_settings.using(data):
        from gpu_runtime import session
        with session(compute_settings.current()['performance_mode']):
            return _render(photo, settings, quality, stage, output, data, progress, lens_source=lens_source)


def _render(photo, settings, quality, stage, output, data, progress, *, lens_source=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    cache = stage_cache.StageCache(data)
    hits = dict(preprocess='pending', geometry='bypassed', lens='bypassed', film='bypassed')
    progress(2, '检查原片与阶段缓存')
    source_path = Path(photo['_source']).resolve()
    stamp = _file_stamp(source_path.stat())
    digest, native_wh = _source_identity(source_path, stamp)
    edge = 960 if quality == 'preview' else 2048
    ratio = min(1., edge/max(native_wh))
    width, height = [max(1, round(side*ratio)) for side in native_wh]
    shape = (height, width, 3)
    keys = _stage_keys(photo, settings, quality, stage, digest, native_wh, [width,height])
    metadata = dict(stage=stage, quality=quality, source_sha256=digest, native_wh=list(native_wh), output_wh=[width,height],
                    settings=settings, cloud_calls=0, stage_cache=hits, stage_cache_keys=keys)
    if 'lens' in keys:
        metadata.update(geometry_cache_key=keys['geometry'], geometry_cache_format='stage-npz-v1', effect_strength_applied_once=True)
    else:
        metadata['strict_lens_bypass'] = True
        metadata['bypass_reason'] = 'preprocess_stage' if stage=='preprocess' else 'lens_disabled' if not settings['lens']['enabled'] else 'effect_strength_zero'

    linear, image, tiff = output/'linear.npy', output/'image.png', None
    destination = output/'film'
    if lens_source is not None:
        lens_id, lens_path, lens_meta_path = lens_source
        lens_meta = read(lens_meta_path)
        # This key includes the source bytes, resolution, engine, preprocessing,
        # lens and optics. Never pass pixels from an outdated lens into film.
        upstream_keys = {k:v for k,v in keys.items() if k != 'film'}
        if ('film' not in keys or lens_meta.get('stage') != 'lens' or
                lens_meta.get('stage_cache_keys') != upstream_keys):
            raise ValueError('镜头成片与当前照片或参数不匹配，请重新生成镜头。')
        metadata['lens_task_id'] = lens_id
    restored = cache.restore_film(keys['film'], destination, lambda:progress(80,'读取已冲洗的胶片结果')) if 'film' in keys else None
    if restored:
        film_result, upstream = restored
        hits.update(film='hit', preprocess='included_in_film')
        if 'lens' in keys:
            hits.update(lens='included_in_film', geometry='included_in_film')
    else:
        if lens_source is None:
            result, upstream = _task_input(cache, keys, source_path, stamp, shape, native_wh, photo, settings, progress, hits)
        else:
            progress(77,'读取已完成的镜头成片')
            result = np.load(lens_path, allow_pickle=False)
            if result.shape != shape or result.dtype != np.float32:
                raise ValueError('镜头成片的尺寸或像素格式不匹配。')
            upstream = {k:lens_meta[k] for k in ('preprocess','lens','optics') if k in lens_meta}
            hits['preprocess'] = 'included_in_lens'
            if 'lens' in keys:
                hits.update(geometry='included_in_lens', lens='completed_task')
        progress(78,'写入当前任务的线性图像')
        np.save(linear, result)
        save_png(image, result)
        if 'film' in keys:
            film_result = run_film(linear, destination, settings['film'], progress)
            hits['film'] = 'computed'
            cache.remember_film(keys['film'], destination, film_result, upstream, lambda:progress(98,'登记已冲洗的胶片结果'))
    metadata.update(upstream)
    if 'lens' in keys:
        metadata['lens']['cache_hit'] = hits['geometry'] != 'computed'
    if 'film' in keys:
        metadata['film_result'] = film_result
        image = Path(film_result['image_path'])
        linear = Path(film_result['native_linear_path'])
        tiff = Path(film_result['tiff16_path'])
    elif quality == 'full':
        progress(96,'导出16位sRGB TIFF；原生浮点高光独立保留')
        tiff = Path(run_tiff(linear,output/'image_16bit.tif'))
        metadata['tiff_export'] = {'bits_per_sample':16,'encoding':'sRGB encoded once; embedded ICC','overrange':'display-clipped in TIFF; retained in linear NPY'}
    write(output/'metadata.json', metadata)
    progress(99, '图像已完成')
    return dict(image_path=str(image), linear_path=str(linear), tiff_path=str(tiff) if tiff else None,
                metadata_path=str(output/'metadata.json'), focus_source=metadata.get('lens',{}).get('focus_source'),
                geometry_cache_hit=metadata.get('lens',{}).get('cache_hit', False), stage_cache=hits, output_wh=[width,height])
