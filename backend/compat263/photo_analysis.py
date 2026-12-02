"""Persistent, verified per-photograph geometry, shared by focus and rendering."""
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

import numpy as np
from PIL import Image

SCHEMA = 'photo-analysis-v1'


@contextmanager
def entry_lock(folder, progress):
    folder.mkdir(parents=True,exist_ok=True)
    with (folder/'analysis.lock').open('a+b') as stream:
        while True:
            try:
                stream.seek(0)
                if os.name=='nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
                if os.fstat(stream.fileno()).st_size==0:
                    stream.write(b'0')
                    stream.flush()
                break
            except OSError:
                progress(12,'等待这张照片的分析完成')
                time.sleep(.1)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name=='nt':
                msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:
                fcntl.flock(stream,fcntl.LOCK_UN)


def identity(photo):
    import pipeline
    from depth_adapter import DA3_REV,DA3_WEIGHTS
    source=Path(photo['_source']).resolve()
    digest,wh=pipeline._source_identity(source,pipeline._file_stamp(source.stat()))
    signature={'analysis_schema':SCHEMA,'source_sha256':digest,'native_wh':list(wh),'source_optics':pipeline.source_focal_35mm(photo),
               'model':DA3_REV,'weights':DA3_WEIGHTS,'mode':'portable' if os.environ.get('EVOVISION_PORTABLE')=='1' else 'research'}
    key=hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()
    return key,signature


def read_record(folder,signature):
    import pipeline
    record=pipeline.read(folder/'manifest.json')
    if record['schema']!=SCHEMA or record['signature']!=json.loads(json.dumps(signature)):
        raise ValueError('照片分析版本不匹配。')
    arrays={}
    for name,digest in record['files'].items():
        if name not in ('depth.npy','reliability.npy','resolved.npy'):
            raise ValueError('照片分析记录无效。')
        path=folder/name
        try:
            if path.is_symlink() or pipeline.sha(path)!=digest:
                raise ValueError('照片分析校验失败。')
            value=np.load(path,allow_pickle=False)
            if value.dtype!=np.float32 or value.ndim!=2 or not np.isfinite(value).all():
                raise ValueError('照片分析像素无效。')
            if name=='reliability.npy' and (value.min()<0 or value.max()>1):
                raise ValueError('可靠性范围无效。')
            if name!='reliability.npy' and value.min()<=0:
                raise ValueError('深度范围无效。')
            arrays[name]=value
        except (OSError,ValueError,EOFError):
            if name=='depth.npy':raise
    return arrays,record


def publish(folder,arrays,signature,details):
    import pipeline
    files={}
    for name,array in arrays.items():
        with tempfile.NamedTemporaryFile(dir=folder,delete=False) as stream:
            tmp=Path(stream.name)
            np.save(stream,np.asarray(array,np.float32),allow_pickle=False)
        try:
            tmp.replace(folder/name)
        finally:
            tmp.unlink(missing_ok=True)
        files[name]=pipeline.sha(folder/name)
    record={'schema':SCHEMA,'signature':signature,'files':files,**details}
    pipeline.write(folder/'manifest.json',record)
    return record


def index(data,key,record):
    import app_paths
    target=app_paths.layout(data).index
    target.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(target,timeout=20)) as db:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS photo_analysis (key TEXT PRIMARY KEY, source_sha TEXT, manifest TEXT, updated REAL)')
            db.execute('INSERT OR REPLACE INTO photo_analysis VALUES (?,?,?,?)',
                       (key,record['signature']['source_sha256'],str(Path('analysis')/key/'manifest.json'),time.time()))


def prepare(photo,folder,progress=lambda *args:None,geometry=True):
    import pipeline
    from depth_adapter import validate
    folder=Path(folder).resolve()
    data=folder.parent.parent
    key,signature=identity(photo)
    target=data/'analysis'/key
    with entry_lock(target,progress):
        try:
            arrays,record=read_record(target,signature)
            depth=validate(arrays['depth.npy'],signature['native_wh'])
            hit=True
        except (OSError,ValueError,KeyError,EOFError,TypeError):
            depth,provenance=pipeline._load_depth_uncached(photo,folder,progress)
            depth=validate(depth,signature['native_wh'])
            record=publish(target,{'depth.npy':depth},signature,{'depth':provenance,'depth_computations':1})
            arrays={'depth.npy':depth}
            hit=False
        # Analysis always uses the same full working grid, independent of lens and preview.
        geometry_version=pipeline.component_version(pipeline.ROOT/'work/camera_rgbdw_20261103/minimal_input.py')
        if geometry and (not {'resolved.npy','reliability.npy'}<=arrays.keys()
                         or record.get('geometry_version')!=geometry_version):
            from minimal_input import estimate_reliability,pack,resolve_depth
            with Image.open(photo['_source']) as image:
                original=pipeline.resize(pipeline.srgb_decode(np.asarray(image.convert('RGB'),np.float32)/255),2048)
            original=np.clip(original,0,1)
            working_depth=pipeline.resize(depth,2048)
            progress(23,'计算并保存照片可靠性与修正深度')
            weight,reliability=estimate_reliability(original,working_depth)
            used,repair=resolve_depth(pack(original,working_depth,weight))
            arrays.update({'reliability.npy':weight,'resolved.npy':used})
            record=publish(target,arrays,signature,{**{k:v for k,v in record.items() if k not in ('files','signature','schema')},
                           'reliability':reliability,'repair':repair,'reliability_computations':1,
                           'geometry_version':geometry_version})
        try:
            index(data,key,record)
        except sqlite3.Error:
            # The authenticated files are authoritative. The index can be rebuilt.
            pass
        progress(24,'复用照片深度与可靠性' if hit else '照片分析已保存')
        return arrays,record,target


def available(photo,folder):
    try:
        import pipeline
        key,signature=identity(photo)
        target=Path(folder).parent.parent/'analysis'/key
        record=pipeline.read(target/'manifest.json')
        return (record['schema']==SCHEMA and record['signature']==json.loads(json.dumps(signature))
                and (target/'depth.npy').is_file())
    except (OSError,ValueError,KeyError,TypeError,EOFError):
        return False
