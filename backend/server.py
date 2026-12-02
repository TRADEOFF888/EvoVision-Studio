"""Independent loopback V6 image/job/export service. No cloud or account access."""
from __future__ import annotations
import argparse
import atexit
from contextlib import ExitStack
import copy
from email import policy
from email.parser import BytesParser
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit
import uuid
import numpy as np
from runtime_paths import HERE, APP, DATA, MAIN_PYTHON, FILM_PYTHON, MODEL_FILE
from atomic_json import atomic_json
import image_io
from legacy_catalog import catalog, pipeline_module, validate_plugin
from owned_process import OwnedProcess
from lens_versions import LEGACY, NESTED
from nested_jobs import LensPool
from superseded_depth import offer_depth_handoff
from nested_constants import MODEL_ID as NESTED_MODEL_ID, REVISION as NESTED_REVISION
from depth_memory import DepthMemory, attach
import region_focus
from lens_advice import recommend_lens
import reclick_cache
import storage_settings
import motion_preview
from activity import history as activity_history, retry as retry_activity

ROOT = HERE.parent
WEB_ASSETS = frozenset((
    'index.html', 'styles.css', 'panel.css', 'rgb-panel.css', 'refraction.css', 'reclick.css',
    'demo.js', 'font.js', 'curves.js', 'renderer.js', 'linear-grade.js', 'linear-export.js',
    'export-worker.js', 'detail-worker.js', 'detail-preview.js', 'rgb-panel.js', 'refraction.js', 'panel.js', 'reclick.js', 'host-ui.js',
    'workspace.js', 'reclick-window.html', 'reclick-window.js', 'reclick-window.css',
    'studio-tabs.js', 'desktop.css', 'project-transfer.js', 'interaction.css', 'interaction.js', 'curve-card.js',
    'app-preferences.js', 'app-settings.js', 'app-settings.css', 'card-preferences.js', 'card-preferences.css',
    'io-settings.js', 'io-settings.css', 'activity-center.js', 'activity-center.css',
    'start-client.html', 'start-client.css', 'start-client.js', 'studio-home.js',
))
SAMPLE_PATH = re.compile(r'reclick-assets/(?:manifest\.json|(?:lens|film)-source\.webp|(?:lens|film)/[a-z0-9_-]+\.webp)')
ID = re.compile(r'^[a-f0-9]{32}$')
FORMATS = {'png8':('.png','image/png'), 'png16':('.png','image/png'), 'tiff16':('.tif','image/tiff'), 'tiff32':('.tif','image/tiff'), 'exr':('.exr','image/x-exr'), 'npy':('.npy','application/x-npy')}

def checked_id(value):
    if not isinstance(value,str) or not ID.fullmatch(value): raise ValueError('Invalid resource identifier.')
    return value

def read_json(path): return json.loads(path.read_text('utf-8'))

class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        for name in ('images','jobs','exports','logs','analysis','cache','runtime'):(self.root/name).mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock(); self.jobs={}; self.processes={}; self.queue=queue.Queue(); self.stopping=False
        self.job_finished = threading.Condition(self.lock)
        self.depth_memory = DepthMemory(self.root)
        self.lens_pool = LensPool(self.root)
        self.film_pool = LensPool(self.root, film_only=True)
        self.recent_lenses = {}
        for path in (self.root/'jobs').glob('*/job.json'):
            try:
                value=read_json(path); checked_id(value['id'])
                if value['status'] in ('queued','running','cancelling'):value.update(status='interrupted',message='本地服务上次退出；原片与已完成结果保留。');atomic_json(path,value)
                self.jobs[value['id']]=value
            except (OSError,ValueError,KeyError):pass
        for ticket in (self.root/'cache'/'pending-reclick-clears').glob('*.json'):
            self.queue.put(ticket)
        self.worker=threading.Thread(target=self.work,daemon=True,name='v6-physical-job');self.worker.start();atexit.register(self.close)
    def image(self, identifier):
        identifier=checked_id(identifier); folder=self.root/'images'/identifier
        return folder,read_json(folder/'metadata.json')
    def descriptor(self, folder, info, kind, identifier, upstream=False):
        prefix=f'/api/{kind}/{identifier}'+('/upstream' if upstream else '')
        return {**info,'id':identifier,'imageId':info.get('imageId',identifier) if kind=='images' else info.get('imageId'),
                'pixelFormat':'rgb-f32-le','colorSpace':'linear-srgb','pixelsUrl':prefix+'/pixels','previewUrl':prefix+'/preview'}
    def import_image(self, payload, filename, encoding):
        pixels,info=image_io.decode(payload,filename,encoding)
        identifier=uuid.uuid4().hex;folder=self.root/'images'/identifier;folder.mkdir()
        try:
            (folder/'original.bin').write_bytes(payload);np.save(folder/'linear.npy',pixels,allow_pickle=False)
            (folder/'preview.png').write_bytes(image_io.preview_bytes(pixels));info.update(id=identifier,imageId=identifier,filename=Path(filename.replace('\\','/')).name[:180],sha256=hashlib.sha256(payload).hexdigest(),created=time.time())
            atomic_json(folder/'metadata.json',info)
        except BaseException:
            # A failed import has no published metadata and is never selected as a source.
            raise
        return self.descriptor(folder,info,'images',identifier)
    def wait_for_preview(self, identifier):
        identifier = checked_id(identifier)
        with self.job_finished:
            self.job_finished.wait_for(
                lambda: self.stopping or self.jobs[identifier]['status'] not in
                ('queued', 'running', 'cancelling'), timeout=.23)
        return self.public_job(identifier, include_completed_motion=True)

    def public_job(self, identifier, *, include_completed_motion=False):
        with self.lock:value=copy.deepcopy(self.jobs[checked_id(identifier)])
        folder=self.root/'jobs'/identifier
        ready=folder/'upstream.json'
        if ready.is_file():value['upstream']=self.descriptor(folder,read_json(ready),'results',identifier,True)
        if value['status']=='completed' and value['purpose']!='focus-analysis':value['result']=self.descriptor(folder,read_json(folder/'metadata.json'),'results',identifier)
        motion = motion_preview.payload(folder, value, include_completed=include_completed_motion)
        if motion is not None:
            value['motion'] = motion
        return value
    def focus_region(self, body):
        box = region_focus.checked_box(body.get('box'))
        _, image = self.image(body.get('imageId'))
        policy = body.get('resolutionPolicy','native')
        if policy not in ('native','working-copy'):
            raise ValueError('处理尺寸无效。')
        w,h = image['width'],image['height']
        if max(w,h)>2048 and policy=='native':
            raise ValueError('原尺寸超出镜头分析范围，请求应使用长边 2048 px 的分析尺寸。')
        def grid(limit):
            scale = min(1.,limit/max(w,h))
            return [max(1,round(w*scale)),max(1,round(h*scale))]
        shape = grid(2048)
        receipt = {'imageId':image['id'],'box':box}
        if (box[2]-box[0])*shape[0] < 8 or (box[3]-box[1])*shape[1] < 8:
            return {**receipt,'status':'uncertain','message':'选区过小。请扩大选框，或点选主体。'}
        pipeline = pipeline_module()
        from nested_constants import REVISION as DA3_REV, WEIGHTS_SHA256 as DA3_WEIGHTS, geometry_version
        from photo_analysis import SCHEMA, read_record
        version = geometry_version(pipeline)
        with self.lock:
            matches = [job for job in reversed(self.jobs.values()) if job['imageId']==image['id'] and not job.get('derivedCacheReleased')
                       and job.get('engineSchema',LEGACY)==NESTED
                       and (job['purpose']=='focus-analysis' or job['settings']['lens']['enabled'] and job['settings']['lens'].get('focus_mode')!='preserve' and job['settings']['optics']['effect_strength']>0)
                       and (grid(job['workingMaxEdge']) if job['resolutionPolicy']=='working-copy' else [w,h])==shape]
            waited = body.get('waitJobId')
            prior = None
            if waited:
                prior = self.jobs.get(checked_id(waited))
                if not prior or prior not in matches:raise ValueError('选区分析与当前照片不匹配。')
            tried = set()
            for job in matches:
                marker = self.root/'jobs'/job['id']/'depth-ready.json'
                if not marker.is_file():continue
                key = read_json(marker).get('key')
                if not isinstance(key,str) or not re.fullmatch('[a-f0-9]{64}',key) or key in tried:continue
                tried.add(key)
                folder = self.root/'analysis'/key
                try:
                    self.depth_memory.remember(key,image['sha256'])
                    entry = self.depth_memory.for_source(image['sha256']).get(key)
                    record = entry['record'] if entry else read_json(folder/'manifest.json')
                    sig = record['signature']
                    if (record['schema']!=SCHEMA or sig['analysis_schema']!=SCHEMA or sig['native_wh']!=shape
                            or sig['model']!=DA3_REV or sig['weights']!=DA3_WEIGHTS or sig['mode']!='portable'
                            or record.get('geometry_version')!=version
                            or hashlib.sha256(json.dumps(sig,sort_keys=True).encode()).hexdigest()!=key):continue
                    with ExitStack() as handles:
                        planes = attach(entry,sig,version,handles) if entry else None
                        arrays = planes[0] if planes else read_record(folder,sig)[0]
                        return {**receipt, **region_focus.response(arrays['resolved.npy'],box)}
                except (ValueError,OSError,KeyError,TypeError,EOFError):
                    continue
            if prior and prior['purpose']=='focus-analysis' and prior['status'] in ('failed','completed','cancelled','interrupted'):
                raise ValueError(prior.get('error') or '无法读取已验证的照片深度。请重新框选。')
            pending = next((job for job in matches if job['status'] in ('queued','running')),None)
            if pending is None:
                instance = 'focus/' + reclick_cache.plugin_id(body['pluginId']) if 'pluginId' in body else 'reclick'
                pending = self.submit({'imageId':image['id'],'instanceId':instance,'resolutionPolicy':policy,'device':body.get('device','auto'),
                                       'lens':{'enabled':True},'film':{'enabled':False}},analysis_only=True)
            return {**receipt,'status':'pending','jobId':pending['id']}

    def submit(self, body, *, analysis_only=False):
        folder,image=self.image(body.get('imageId'))
        instance=body.get('instanceId','reclick');revision=body.get('revision',0)
        if not isinstance(instance,str) or not 1<=len(instance)<=128 or type(revision) is not int or revision<0:raise ValueError('Invalid instanceId or revision.')
        purpose='focus-analysis' if analysis_only else body.get('purpose','interactive')
        if not analysis_only and purpose not in ('interactive','export'):raise ValueError('purpose must be interactive or export.')
        if body.get('quality','full') not in ('full','preview'):raise ValueError('quality must be full or preview.')
        resolution=body.get('resolutionPolicy','native')
        if resolution not in ('native','working-copy'):raise ValueError('Invalid resolutionPolicy.')
        max_edge=body.get('workingMaxEdge',2048 if body.get('quality','full')=='full' else 960)
        if type(max_edge) is not int or not 32<=max_edge<=2048:raise ValueError('workingMaxEdge must be 32..2048.')
        negative=body.get('negativePolicy','preserve-residual')
        if negative not in ('preserve-residual','reject'):raise ValueError('Invalid negativePolicy.')
        engine_schema=body.get('engineSchema',NESTED)
        if engine_schema not in (LEGACY,NESTED):raise ValueError('未知的镜头算法版本。')
        plugin=validate_plugin(body)
        active=plugin['lens']['enabled'] and plugin['optics']['effect_strength']>0 or plugin['film']['enabled']
        lens_active=plugin['lens']['enabled'] and plugin['optics']['effect_strength']>0
        if lens_active and resolution=='native' and max(image['width'],image['height'])>2048:
            raise ValueError('engine_limit:原尺寸超出镜头计算范围，镜头任务支持的长边上限为 2048 px。')
        if active and negative=='reject' and image['negativeValues']:
            raise ValueError('真实物理算子要求非负光量。可明确选择preserve-residual包装策略；原片与原片导出始终保留负值。')
        device=body.get('device','auto')
        if device not in ('auto','cpu','cuda'):raise ValueError('device must be auto, cpu or cuda.')
        identifier=uuid.uuid4().hex;work=self.root/'jobs'/identifier
        value={'id':identifier,'jobId':identifier,'imageId':image['id'],'instanceId':instance,'revision':revision,'purpose':purpose,'quality':body.get('quality','full'),
               'resolutionPolicy':resolution,'workingMaxEdge':max_edge,'negativePolicy':negative,'device':device,'engineSchema':engine_schema,'settings':plugin,'status':'queued','progress':0,'stage':'queued','message':'等待本地物理引擎','created':time.time()}
        if (body.get('previewMotion') is True and purpose == 'interactive' and engine_schema == NESTED
                and lens_active and plugin['lens'].get('focus_mode') != 'preserve'):
            value['previewMotion'] = True
            if body.get('previewScene') is False:
                value['previewScene'] = False
        request={**value,'sourcePath':str(folder/'linear.npy'),'sourceMetadata':image,'dataRoot':str(self.root)}
        with self.lock:
            if purpose=='interactive':
                same=[old for old in self.jobs.values() if old['purpose']=='interactive' and old['imageId']==image['id'] and old['instanceId']==instance]
                if same and revision<max(old['revision'] for old in same):
                    raise ValueError('stale_revision: a newer revision of this image/plugin instance was already accepted.')
                for old in same:
                    fields=('settings','quality','resolutionPolicy','workingMaxEdge','negativePolicy','device')
                    same_engine=old.get('engineSchema',LEGACY)==engine_schema
                    if old['revision']==revision and old['status'] in ('queued','running','completed') and same_engine and all(old.get(k)==value.get(k) for k in fields):
                        return self.public_job(old['id'])
                    if old['revision']==revision and (not same_engine or any(old.get(k)!=value.get(k) for k in fields)):
                        raise ValueError('revision_conflict: changed settings require a new revision number.')
                    if old['revision']<revision and old['status'] in ('queued','running','cancelling'):
                        self.cancel(old['id'],'superseded')
            work.mkdir();atomic_json(work/'request.json',request)
            self.jobs[identifier]=value;atomic_json(work/'job.json',value);self.queue.put(identifier)
        return self.public_job(identifier)
    def cancel(self,identifier,reason='user'):
        with self.lock:
            value=self.jobs[checked_id(identifier)]
            if value['status'] in ('queued','running','cancelling'):
                if value.get('cancelReason') == 'user':
                    reason = 'user'
                value.update(cancelRequested=True,cancelReason=reason,status='cancelled' if value['status']=='queued' else 'cancelling',message='取消本地作业')
                atomic_json(self.root/'jobs'/identifier/'job.json',value)
        return self.public_job(identifier)
    def kill(self,process):
        if hasattr(process,'kill_tree'):
            process.kill_tree();return
        if process.poll() is not None:return
        if os.name=='nt':subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
        else:os.killpg(process.pid,signal.SIGTERM)
        try:process.wait(timeout=10)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
    def work(self):
        while True:
            try:
                identifier=self.queue.get(timeout=30)
            except queue.Empty:
                self.lens_pool.expire()
                self.film_pool.expire()
                continue
            if identifier is None:
                self.depth_memory.close()
                return
            self.lens_pool.expire()
            self.film_pool.expire()
            if isinstance(identifier, Path):
                try:
                    with self.lock:
                        reclick_cache.release(self, identifier)
                except Exception:
                    import logging
                    logging.exception('ReClick cache cleanup will retry on restart')
                finally:
                    self.queue.task_done()
                continue
            work=self.root/'jobs'/identifier;process=None
            try:
                with self.lock:
                    value=self.jobs[identifier]
                    if value.get('cancelRequested') or self.stopping:continue
                    value.update(status='running',started=time.time(),stage='starting',message='启动真实Re-Click引擎');atomic_json(work/'job.json',value)
                request = read_json(work/'request.json')
                source_sha = request['sourceMetadata']['sha256']
                signature = reclick_cache.lens_signature(request)
                with self.lock:
                    request['depthMemory'] = self.depth_memory.for_source(source_sha)
                    previous = self.recent_lenses.get(signature)
                    if previous and not self.jobs[previous].get('derivedCacheReleased'):
                        request['reuseLensJob'] = previous
                atomic_json(work/'request.json', request)
                has_lens = request['settings']['lens']['enabled'] and request['settings']['lens'].get('focus_mode') != 'preserve' and request['settings']['optics']['effect_strength'] > 0
                depth_ready = work/'depth-ready.json'
                env=os.environ.copy();env.update(PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='1',PYTHONIOENCODING='utf-8',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',NUMBA_CACHE_DIR=str(self.root/'cache/numba'))
                with (work/'worker.log').open('w',encoding='utf-8') as log:
                    legacy_replay = has_lens and request.get('engineSchema',LEGACY)==LEGACY
                    if not legacy_replay and (has_lens or request['purpose']=='focus-analysis'):
                        self.film_pool.stop()
                        process=self.lens_pool.submit(work)
                    elif request['settings']['film']['enabled'] and request.get('engineSchema')==NESTED:
                        # A worker that has already completed a lens job is ready for
                        # film. A first film-only job must not queue behind lens imports.
                        pool=self.lens_pool if self.lens_pool.has_served_job() else self.film_pool
                        process=pool.submit(work)
                    else:
                        adapter=HERE/('replay263.py' if legacy_replay else 'engine_adapter.py')
                        process=OwnedProcess([sys.executable,'-B',str(adapter),str(work/'request.json')],HERE,work/'worker.log',env)
                    self.processes[identifier]=process;started=time.monotonic();previous=None
                    handoff_offered = False
                    while process.poll() is None:
                        finishing_depth = value.get('cancelReason') == 'superseded' and has_lens and not depth_ready.is_file()
                        if finishing_depth and not handoff_offered:
                            handoff_offered = offer_depth_handoff(self, value, work)
                        if self.stopping or (value.get('cancelRequested') and not finishing_depth):
                            if not self.stopping and value.get('cancelReason')=='superseded' and hasattr(process,'supersede'):
                                process.supersede()
                            else:
                                self.kill(process)
                                break
                        if time.monotonic()-started>1800:self.kill(process);raise RuntimeError('真实物理任务超过30分钟，已停止其进程树。')
                        try:
                            progress=read_json(work/'progress.json')
                            if progress!=previous:
                                with self.lock:value.update({k:v for k,v in progress.items() if k in ('progress','stage','message')});atomic_json(work/'job.json',value)
                                previous=progress
                        except (OSError,ValueError):pass
                        if has_lens and value['purpose'] == 'interactive':
                            # Detect a finished resident worker promptly while keeping progress-file
                            # and cancellation checks on their existing 150 ms cadence.
                            deadline = time.monotonic() + .15
                            while process.poll() is None:
                                remaining = deadline - time.monotonic()
                                if remaining <= 0:
                                    break
                                time.sleep(min(.025, remaining))
                        else:
                            time.sleep(.15)
                    with self.lock:
                        if depth_ready.is_file():
                            self.depth_memory.remember(read_json(depth_ready).get('key'), source_sha)
                        if value.get('cancelRequested') or self.stopping:value.update(status='cancelled',message='已取消；原片与已有结果保留。')
                        elif process.returncode==0 and value['purpose']=='focus-analysis' and depth_ready.is_file():value.update(status='completed',progress=100,stage='analysis',message='照片深度已就绪')
                        elif process.returncode==0 and (work/'metadata.json').is_file() and (work/'linear.npy').is_file():value.update(status='completed',progress=100,stage='completed',message='真实物理成像已完成')
                        else:
                            error=read_json(work/'error.json').get('error') if (work/'error.json').is_file() else '真实引擎退出，请查看本任务worker.log。'
                            value.update(status='failed',message='真实物理成像失败',error=str(error)[:1200])
                        if signature and value['status']=='completed':
                            self.recent_lenses.pop(signature, None)
                            self.recent_lenses[signature] = identifier
                            if len(self.recent_lenses)>128:
                                del self.recent_lenses[next(iter(self.recent_lenses))]
                        value['finished']=time.time();atomic_json(work/'job.json',value)
            except Exception as exc:
                if process is not None:
                    try:self.kill(process)
                    except Exception:pass
                with self.lock:self.jobs[identifier].update(status='failed',error=str(exc)[:1200],finished=time.time());atomic_json(work/'job.json',self.jobs[identifier])
            finally:
                with self.job_finished:
                    self.job_finished.notify_all()
                if process is not None:process.close()
                self.processes.pop(identifier,None);self.queue.task_done()
        self.depth_memory.close()
    def export(self,pixels,format,filename,provenance=None):
        if format not in FORMATS:raise ValueError('Unsupported export format.')
        identifier=uuid.uuid4().hex;folder=self.root/'exports'/identifier;folder.mkdir();suffix,mime=FORMATS[format];file=folder/('image'+suffix)
        metadata=image_io.encode(pixels,file,format);name=re.sub(r'[\x00-\x1f<>:"/\\|?*]','_',str(filename or 'EvoVision'))
        # The editor sends a stem; API callers can also supply an image extension.
        extension=Path(name).suffix
        if extension.lower() in ('.tif','.tiff','.exr','.png','.jpg','.jpeg','.webp','.bmp','.hdr','.npy'):
            name=name[:-len(extension)]
        name=name.strip(' .')[:120].rstrip(' .') or 'EvoVision'
        metadata.update(id=identifier,format=format,width=pixels.shape[1],height=pixels.shape[0],filename=name+suffix,mime=mime,sha256=hashlib.sha256(file.read_bytes()).hexdigest(),created=time.time(),provenance=provenance or {})
        atomic_json(folder/'metadata.json',metadata);return {**metadata,'downloadUrl':f'/api/exports/{identifier}/download'}
    def close(self):
        if self.stopping:return
        self.stopping=True
        for process in list(self.processes.values()):
            try:self.kill(process)
            except Exception:pass
        self.lens_pool.stop()
        self.film_pool.stop()
        self.queue.put(None)

class Handler(BaseHTTPRequestHandler):
    server_version='EvoVisionLocal/6'
    def log_message(self,fmt,*args):pass
    def _origin(self):
        allowed={f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}
        if self.headers.get('Host','') not in allowed:raise PermissionError('Only this loopback host is accepted.')
        origin=self.headers.get('Origin')
        if origin and origin not in {'http://'+host for host in allowed}:raise PermissionError('Cross-origin requests are not accepted.')
    def send_data(self,data,mime='application/json; charset=utf-8',status=200,headers=None):
        if isinstance(data,(dict,list)):data=json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8')
        self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        for k,v in (headers or {}).items():self.send_header(k,v)
        self.end_headers()
        try:self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):pass
    def body(self,max_bytes):
        length=int(self.headers.get('Content-Length','0'))
        if not 0<length<=max_bytes:raise ValueError('Request size is missing or exceeds the supported limit.')
        data=self.rfile.read(length)
        if len(data)!=length:raise ValueError('Incomplete request body.')
        return data
    def do_OPTIONS(self):
        try:self._origin();self.send_data(b'','text/plain',204,{'Allow':'GET, POST, OPTIONS'})
        except PermissionError as exc:self.send_data({'error':str(exc)},status=403)
    def do_GET(self):self.route()
    def do_POST(self):self.route()
    def route(self):
        try:
            self._origin();parsed=urlsplit(self.path);path=unquote(parsed.path);parts=path.strip('/').split('/');query=parse_qs(parsed.query);q=lambda key,default='':query.get(key,[default])[0];store=self.server.store
            if self.command=='GET' and path=='/api/health':
                return self.send_data({'ok':True,'application':'EvoVisionStudio','apiVersion':'6.1','version':'6.3.1','workspaceVersion':'0.1.0-preview.2.6.6','root':str(ROOT),'dataRoot':str(store.root),'pid':os.getpid(),**({'launchToken':os.environ['EVOVISION_LAUNCH_TOKEN']} if os.environ.get('EVOVISION_LAUNCH_TOKEN') else {}),'localOnly':True,'cloudCalls':0,'engineAvailable':APP.is_dir(),'modelAvailable':MODEL_FILE.is_file(),'lensEngine':'nested-1.1','visibility':'full-frame-automatic','depthModel':NESTED_MODEL_ID,'depthModelRevision':NESTED_REVISION,'mainRuntimeAvailable':MAIN_PYTHON.is_file(),'filmRuntimeAvailable':FILM_PYTHON.is_file(),'capabilities':{'float32Pixels':True,'signedHDRIO':True,'hdrStorage':'linear float TIFF/EXR/RGBE; not PQ/HLG display encoding','pqInput':False,'hlgInput':False,'hdrGainMapInput':False,'pngCicp':'full-range RGB BT.709/BT.2020/Display-P3; linear or sRGB transfer only','png16':True,'tiff16':True,'tiff32':True,'exr':True,'physicalMaxEdge':2048}})
            if self.command=='POST' and path=='/api/nested/warm':
                if json.loads(self.body(256)) != {}:raise ValueError('无效的预热请求。')
                with store.lock:
                    if store.stopping:raise ValueError('服务即将退出。')
                    store.lens_pool.start()
                return self.send_data({'accepted':True},status=202)
            if self.command=='GET' and path=='/api/catalog':return self.send_data(catalog())
            if self.command=='GET' and path=='/api/storage':return self.send_data(storage_settings.inventory(store))
            if self.command=='GET' and path=='/api/processing':return self.send_data(storage_settings.processing())
            if self.command=='POST' and path=='/api/storage/clear-cache':
                if json.loads(self.body(1024)) != {'scope':'render-cache'}:raise ValueError('Unknown cache scope.')
                return self.send_data(storage_settings.clear(store))
            if self.command=='GET' and path=='/api/activity':return self.send_data(activity_history(store, summary=q('summary')=='1'))
            if self.command=='POST' and path=='/api/activity/retry':return self.send_data(retry_activity(store,json.loads(self.body(8192)).get('jobId')),status=202)
            if self.command=='GET' and len(parts)==5 and parts[:3]==['api','catalog','lenses'] and parts[4]=='preview':
                if parts[3] not in {item['id'] for item in catalog()['lenses']}:raise ValueError('Unknown authored PSF.')
                kernel=APP.parents[1]/'outputs/camera_studio_20261103/psf_expansion_20261104/kernels'/(parts[3]+'.png')
                return self.send_data(kernel.read_bytes(),'image/png')
            if self.command=='GET' and path=='/api/images':
                values=[]
                for meta in (store.root/'images').glob('*/metadata.json'):
                    info=read_json(meta);values.append(store.descriptor(meta.parent,info,'images',info['id']))
                return self.send_data({'images':values})
            if self.command=='POST' and path=='/api/images':
                payload=self.body(image_io.MAX_BYTES);name=q('filename','image');encoding=q('encoding','auto');content=self.headers.get('Content-Type','')
                if content.startswith('multipart/form-data'):
                    message=BytesParser(policy=policy.default).parsebytes(('Content-Type: '+content+'\r\nMIME-Version: 1.0\r\n\r\n').encode()+payload);found=False
                    for part in message.iter_parts():
                        if part.get_filename() is not None and not found:name=part.get_filename();payload=part.get_payload(decode=True);found=True
                        elif part.get_param('name',header='content-disposition')=='encoding':encoding=part.get_content().strip()
                    if not found:raise ValueError('Multipart upload requires a file.')
                return self.send_data(store.import_image(payload,name,encoding),status=201)
            if self.command=='POST' and len(parts)==5 and parts[:2]==['api','images'] and parts[3:]==['reclick-cache','clear']:
                body=json.loads(self.body(8192))
                return self.send_data(reclick_cache.schedule(store,checked_id(parts[2]),body.get('pluginId')),status=202)
            if self.command=='POST' and path=='/api/focus-region':return self.send_data(store.focus_region(json.loads(self.body(8192))))
            if self.command=='POST' and path=='/api/jobs':return self.send_data(store.submit(json.loads(self.body(1_048_576))),status=202)
            if self.command=='GET' and path=='/api/jobs':return self.send_data({'jobs':[store.public_job(x) for x in list(store.jobs)]})
            if len(parts)==3 and parts[:2]==['api','jobs'] and self.command=='GET':
                if q('wait') == 'preview':
                    return self.send_data(store.wait_for_preview(parts[2]))
                return self.send_data(store.public_job(parts[2], include_completed_motion=True))
            if self.command=='GET' and len(parts)==5 and parts[:2]==['api','jobs'] and parts[3]=='motion':
                identifier,kind = checked_id(parts[2]),parts[4]
                with store.lock:
                    job = store.jobs.get(identifier, {})
                    allowed = job.get('previewMotion') and job.get('status') in ('running','completed') and not job.get('derivedCacheReleased')
                if not allowed or kind not in motion_preview.KINDS:
                    return self.send_data({'error':'Not found.'},status=404)
                folder = store.root/'jobs'/identifier
                try:
                    if (folder/f'motion-{kind}.json').is_file():
                        return self.send_data((folder/f'motion-{kind}.webp').read_bytes(),'image/webp')
                except FileNotFoundError:
                    pass
                return self.send_data({'error':'Not found.'},status=404)
            if len(parts)==4 and parts[:2]==['api','jobs'] and parts[3]=='cancel' and self.command=='POST':
                options=json.loads(self.body(4096)) if int(self.headers.get('Content-Length','0')) else {}
                reason=options.get('reason','user')
                if reason not in ('user','superseded'):raise ValueError('Unknown cancellation reason.')
                return self.send_data(store.cancel(parts[2],reason))
            if self.command=='GET' and len(parts)>=3 and parts[0]=='api' and parts[1] in ('images','results'):
                kind,identifier=parts[1],checked_id(parts[2]);upstream=len(parts)==5 and parts[3]=='upstream';field=parts[-1]
                if kind=='images':
                    folder,info=store.image(identifier);array=folder/'linear.npy';preview=folder/'preview.png'
                    if len(parts)==4 and field=='lens-advice':
                        return self.send_data({'imageId':identifier, **recommend_lens(folder,info)})
                else:
                    folder=store.root/'jobs'/identifier;meta=folder/('upstream.json' if upstream else 'metadata.json');info=read_json(meta);array=folder/('upstream.npy' if upstream else 'linear.npy');preview=folder/('upstream.png' if upstream else 'preview.png')
                if len(parts)==3:return self.send_data(store.descriptor(folder,info,kind,identifier,upstream))
                if field=='pixels':
                    value=np.load(array,allow_pickle=False);return self.send_data(np.ascontiguousarray(value,dtype='<f4').tobytes(),'application/octet-stream',headers={'X-Image-Width':str(value.shape[1]),'X-Image-Height':str(value.shape[0]),'X-Pixel-Format':'rgb-f32-le','X-Color-Space':'linear-srgb'})
                if field=='linear':return self.send_data(array.read_bytes(),'application/x-npy')
                if field=='preview':return self.send_data(preview.read_bytes(),'image/png')
            if self.command=='POST' and path=='/api/exports/pixels':
                width,height=int(q('width')),int(q('height'))
                if min(width,height)<1 or width*height>image_io.MAX_PIXELS:raise ValueError('Invalid export size.')
                payload=self.body(image_io.MAX_PIXELS*12)
                if len(payload)!=width*height*12:raise ValueError('Expected exactly width*height*3 little-endian float32 values.')
                pixels=image_io.validate_pixels(np.frombuffer(payload,'<f4').reshape(height,width,3));return self.send_data(store.export(pixels,q('format','tiff16'),q('filename','EvoVision'),{'kind':'host-rendered-float32','sourceId':q('sourceId'),'revision':q('revision')}),status=201)
            if self.command=='POST' and path=='/api/exports':
                body=json.loads(self.body(1_048_576))
                if 'resultId' in body:
                    identifier=checked_id(body['resultId']);job=store.public_job(identifier)
                    if not job.get('result'):raise ValueError('Export requires a completed physical result.')
                    source=store.root/'jobs'/identifier/'linear.npy'
                else:source=store.image(body.get('imageId'))[0]/'linear.npy'
                return self.send_data(store.export(np.load(source,allow_pickle=False),body.get('format','tiff16'),body.get('filename','EvoVision'),{'kind':'registered-source','sourceId':body.get('resultId',body.get('imageId'))}),status=201)
            if self.command=='GET' and len(parts)==4 and parts[:2]==['api','exports'] and parts[3]=='download':
                folder=store.root/'exports'/checked_id(parts[2]);meta=read_json(folder/'metadata.json');suffix,mime=FORMATS[meta['format']]
                return self.send_data((folder/('image'+suffix)).read_bytes(),mime,headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['filename'])})
            if self.command=='GET' and not path.startswith('/api/'):
                name=path.removeprefix('/') or 'index.html'
                if name in WEB_ASSETS or SAMPLE_PATH.fullmatch(name):
                    file=ROOT/name
                    if file.is_file():return self.send_data(file.read_bytes(),mimetypes.guess_type(name)[0] or 'application/octet-stream')
                elif name.lower().startswith(('backend/', 'runtime/', 'resources/')) or '/' in name or name.startswith('.'):
                    raise PermissionError('This file is not public.')
            self.send_data({'error':'Not found.'},status=404)
        except PermissionError as exc:self.send_data({'error':str(exc)},status=403)
        except (ValueError,TypeError,KeyError,FileNotFoundError,json.JSONDecodeError) as exc:self.send_data({'error':str(exc)[:1200]},status=422)
        except Exception as exc:self.send_data({'error':type(exc).__name__+': '+str(exc)[:1200]},status=500)

def same_workbench(port, data):
    from http.client import HTTPConnection, HTTPException

    connection = HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        connection.request('GET', '/api/health')
        response = connection.getresponse()
        if response.status != 200:
            return False
        health = json.loads(response.read(16384))
        return (isinstance(health, dict) and health.get('application') == 'EvoVisionStudio'
                and health.get('ok') is True and Path(health['root']) == ROOT
                and Path(health['dataRoot']) == data.resolve())
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        connection.close()


def open_workbench(port):
    import webbrowser

    url = f'http://127.0.0.1:{port}/'
    print(f'EvoVision Studio: {url}', flush=True)
    try:
        webbrowser.open(url)
    except (OSError, webbrowser.Error):
        pass  # The printed URL also works when no default browser is configured.


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--data', type=Path, default=DATA)
    parser.add_argument('--open-browser', action='store_true', help='Open the local workbench in the default browser.')
    args = parser.parse_args()
    address = ('127.0.0.1', args.port)
    service = ThreadingHTTPServer(address, Handler, bind_and_activate=False)
    try:
        # Windows SO_REUSEADDR can let two listeners bind the same port.
        if os.name == 'nt':
            service.allow_reuse_address = False
        service.server_bind()
        service.server_activate()
    except OSError as exc:
        service.server_close()
        if not args.open_browser:
            raise
        if same_workbench(args.port, args.data):
            open_workbench(args.port)
            return
        sys.exit(f'无法监听 127.0.0.1:{args.port}。请检查该端口是否已被其他程序占用。\n{exc}')
    service.daemon_threads = True
    service.store = Store(args.data)
    print(json.dumps({'ready':True,'url':f'http://127.0.0.1:{service.server_port}/','data':str(service.store.root)},ensure_ascii=False),flush=True)
    if args.open_browser:
        open_workbench(service.server_port)
    try:service.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:pass
    finally:service.store.close();service.server_close()

if __name__=='__main__':main()
