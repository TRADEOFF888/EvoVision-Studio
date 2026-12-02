"""Local compute preferences and reusable-data accounting for this installation."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import threading
import app_paths

DEFAULTS = {'gpu_enabled':True, 'gpu_device':0, 'performance_mode':'auto',
            'keep_model':True, 'cache_limit_gb':5}
_local = threading.local()
_settings_lock = threading.RLock()
_active = {}
_idle_callbacks = {}


def read(data):
    try:
        selected=app_paths.layout(data).config/'compute-settings.json'
        # Older installs keep preferences beside lifecycle logs. Read them
        # without modifying the old copy until the user explicitly saves.
        if not selected.is_file():selected=Path(data)/'runtime/compute-settings.json'
        stored = json.loads(selected.read_bytes())
        return validate({**DEFAULTS, **stored})
    except (OSError, ValueError, TypeError):
        return dict(DEFAULTS)


def validate(value):
    if not isinstance(value,dict) or set(value)-DEFAULTS.keys():
        raise ValueError('计算设置无效。')
    result = {**DEFAULTS, **value}
    if type(result['gpu_enabled']) is not bool or type(result['keep_model']) is not bool:
        raise ValueError('加速开关无效。')
    if type(result['gpu_device']) is not int or not 0 <= result['gpu_device'] <= 15:
        raise ValueError('显卡选择无效。')
    if result['performance_mode'] not in ('auto','performance','memory'):
        raise ValueError('性能模式无效。')
    if type(result['cache_limit_gb']) is not int or not 1 <= result['cache_limit_gb'] <= 100:
        raise ValueError('缓存上限需为 1–100 GB。')
    return result


def save(data, changes):
    with _settings_lock:
        if _active.get(str(Path(data).resolve()),0):
            raise ValueError('请等待当前照片分析或处理完成后再更改计算设置。')
        result = validate({**read(data),**changes})
        folder = app_paths.layout(data).config
        folder.mkdir(parents=True,exist_ok=True)
        temporary = folder/'compute-settings.tmp'
        temporary.write_text(json.dumps(result),'utf8')
        temporary.replace(folder/'compute-settings.json')
        return result


@contextmanager
def using(data):
    previous = getattr(_local,'data',None)
    previous_config=getattr(_local,'config',None)
    _local.data = Path(data).resolve()
    key=str(_local.data)
    with _settings_lock:
        _active[key]=_active.get(key,0)+1
    _local.config=read(data)
    try:
        yield _local.config
    finally:
        _local.data = previous
        _local.config=previous_config
        with _settings_lock:
            _active[key]-=1
            if not _active[key]:
                # Hold the admission lock while releasing idle resources, so a
                # new focus request cannot start between the check and cleanup.
                for callback in _idle_callbacks.pop(key,{}).values():
                    callback()


def when_idle(data, name, callback):
    """Run one cleanup per name after all render/focus users of this library exit."""
    key=str(Path(data).resolve())
    with _settings_lock:
        if _active.get(key,0):
            _idle_callbacks.setdefault(key,{})[name]=callback
        else:
            callback()


def current():
    if getattr(_local,'config',None) is not None:
        return dict(_local.config)
    return read(current_data())


def current_data():
    return getattr(_local,'data',None) or app_paths.data_root()


def device():
    config = current()
    if config['gpu_enabled']:
        import torch
        if torch.cuda.is_available():
            torch.cuda.set_device(config['gpu_device'])
            return 'cuda'
    return 'cpu'


def usage(data):
    data = Path(data)
    roots=app_paths.layout(data)
    areas = {'analysis':data/'analysis', 'effects':roots.cache/'stages-v1', 'film':roots.cache/'film-passes-v1'}
    sizes = {}
    for name,folder in areas.items():
        sizes[name] = sum(p.stat().st_size for p in folder.rglob('*') if p.is_file() and not p.is_symlink()) if folder.exists() else 0
    model = app_paths.model_path()
    return {**sizes,'model':model.stat().st_size if model.is_file() else 0}


def hardware():
    import torch
    devices = []
    for index in range(torch.cuda.device_count()):
        info = torch.cuda.get_device_properties(index)
        devices.append({'index':index,'name':info.name,'memory_bytes':info.total_memory})
    return devices


def clear_effects(data):
    """Only disposable content-addressed arrays and manifests may be removed."""
    data = Path(data).resolve()
    with _settings_lock:
        if _active.get(str(data),0):
            raise ValueError('请等待当前照片分析或处理完成后再清理缓存。')
    removed = 0
    cache=app_paths.layout(data).cache
    for folder in (cache/'stages-v1',cache/'film-passes-v1'):
        if folder.is_symlink() or folder.resolve()!=folder:
            raise ValueError('缓存路径无效。')
        for path in folder.glob('*') if folder.exists() else ():
            if (path.is_file() and not path.is_symlink() and path.suffix in ('.npz','.json')
                    and len(path.stem)==64 and all(c in '0123456789abcdef' for c in path.stem)):
                removed += path.stat().st_size
                path.unlink()
    return removed


def trim_effects(data,limit_bytes=None):
    data=Path(data)
    entries=[]
    cache=app_paths.layout(data).cache
    for folder in (cache/'stages-v1',cache/'film-passes-v1'):
        for path in folder.glob('*') if folder.exists() else ():
            if path.suffix in ('.npz','.json') and len(path.stem)==64 and not path.is_symlink():
                try:
                    info=path.stat()
                    entries.append((info.st_mtime_ns,path,info.st_size))
                except FileNotFoundError:
                    pass
    total=sum(entry[2] for entry in entries)
    limit=read(data)['cache_limit_gb']*1024**3 if limit_bytes is None else limit_bytes
    for _,path,size in sorted(entries):
        if total<=limit:
            break
        try:
            path.unlink()
            total-=size
        except OSError:
            pass
