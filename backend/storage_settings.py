"""Inventory local storage and remove only disposable physical result caches."""
import re
import json
import subprocess
import sys
import threading
import time
from runtime_paths import ENGINE, FILM_PYTHON, HERE

_probe_lock = threading.Lock()
_probe_time = 0
_probe_result = None


def processing():
    global _probe_time, _probe_result
    with _probe_lock:
        if _probe_result is not None and time.monotonic() - _probe_time < 120:
            return _probe_result
        code = """import json,torch,cv2
from lens_compute import opencl_gpu
cuda = torch.cuda.is_available()
cl = opencl_gpu()
print(json.dumps(dict(cudaAvailable=cuda, device=torch.cuda.get_device_name(0) if cuda else '',
                      opticsOpenCL=cv2.ocl.Device_getDefault().name() if cl else '', cpuAvailable=True)))
"""
        try:
            result = subprocess.run([sys.executable, '-B', '-c', code], cwd=HERE, capture_output=True, text=True,
                                    timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode:
                raise ValueError('设备检测失败。')
            _probe_result = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            _probe_result = {'cudaAvailable':False, 'cpuAvailable':True, 'device':'', 'probeFailed':True}
        try:
            utils = ENGINE / 'vendor/spektrafilm/src/spektrafilm/utils'
            probe = 'import sys,json; sys.path.insert(0,sys.argv[1]); import spectral_projection as p; print(json.dumps(p.probe()))'
            result = subprocess.run([str(FILM_PYTHON), '-B', '-c', probe, str(utils)],
                                    check=True, capture_output=True, text=True, timeout=20,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            _probe_result['film'] = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            _probe_result['film'] = {'available':False, 'device':'', 'backend':'CPU'}
        _probe_time = time.monotonic()
        return _probe_result


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return not (getattr(info, 'st_file_attributes', 0) & 0x400) and not path.is_symlink()


def entries(folder):
    try:
        return list(folder.iterdir()) if folder.is_dir() and regular(folder) else []
    except FileNotFoundError:
        return []


def size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def files(folder):
    for child in entries(folder):
        if not regular(child):
            continue
        if child.is_dir():
            yield from files(child)
        elif child.is_file():
            yield child


def removable(root):
    cache = root / 'cache'
    if not cache.is_dir() or not regular(cache):
        return
    for category in ('stages-v1', 'film-passes-v1'):
        folder = cache / category
        for file in entries(folder):
            if re.fullmatch(r'[0-9a-f]{64}\.npz', file.name) and regular(file) and file.is_file():
                yield file


def inventory(store):
    totals = dict(originals=0, working=0, history=0, previews=0, exports=0, cache=0, other=0)
    root = store.root
    for file in files(root):
        relative = file.relative_to(root)
        first = relative.parts[0]
        if first == 'images':
            key = 'originals' if file.name == 'original.bin' else 'previews' if file.name == 'preview.png' else 'working'
        elif first == 'jobs':
            key = 'previews' if file.name in ('preview.png', 'upstream.png') else 'history'
        elif first == 'exports':
            key = 'exports'
        elif first in ('cache', 'analysis', 'photos'):
            key = 'cache'
        else:
            key = 'other'
        totals[key] += size(file)
    with store.lock:
        active = any(job['status'] in ('queued', 'running', 'cancelling') for job in store.jobs.values())
    return {'dataRoot':str(root), 'bytes':totals, 'clearableBytes':sum(size(p) for p in removable(root)), 'busy':active}


def clear(store):
    with store.lock:
        if any(job['status'] in ('queued', 'running', 'cancelling') for job in store.jobs.values()) or any(p.poll() is None for p in store.processes.values()):
            raise ValueError('成像任务结束后即可清理缓存。')
        removed = 0
        retained = 0
        count = 0
        for file in removable(store.root):
            length = size(file)
            try:
                file.unlink()
                removed += length
                count += 1
            except FileNotFoundError:
                continue
            except PermissionError:
                retained += length
        return {'removedBytes':removed, 'retainedBytes':retained, 'removedFiles':count}
