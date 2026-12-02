"""A lazily started, serial film interpreter owned by one desktop rendering worker."""
import atexit
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from runtime_paths import APP, FILM_PYTHON


def compiled_directory(data, runtime):
    """Numba checks interpreter version and native CPU signature on every load."""
    seed = APP / 'deploy/film_isolation/kernel-seed'
    manifest_path = seed / 'manifest.json'
    directory = data / 'cache' / 'film-compiled' / runtime.name
    if directory.is_dir() or not manifest_path.is_file():
        return directory
    manifest = json.loads(manifest_path.read_text('utf8'))
    if manifest['filmRuntime'] != runtime.name:
        return directory
    directory.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='film-kernels-',dir=directory.parent))
    try:
        for name, expected in manifest['files'].items():
            rel = Path(name)
            if rel.is_absolute() or '..' in rel.parts or rel.suffix not in ('.nbi','.nbc'):
                raise ValueError('Invalid compiled film kernel name')
            content = (seed / rel).read_bytes()
            if hashlib.sha256(content).hexdigest() != expected:
                return directory
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        try:
            staging.rename(directory)
        except OSError:
            if not directory.is_dir():
                raise
    finally:
        # The unique directory above is private to this preparation.
        if staging.exists() and staging.resolve().parent == directory.parent.resolve():
            shutil.rmtree(staging)
    return directory


class FilmSession:
    def __init__(self):
        self.worker = None
        self.runtime = None
        self.last_use = 0.

    def close(self, *, abort=False):
        child, self.worker = self.worker, None
        if child is None:
            return
        try:
            if abort and child.poll() is None:
                child.kill()
            child.stdin.close()
        except OSError:
            pass
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()

    def expire(self):
        if self.worker is not None and time.monotonic()-self.last_use >= 60.:
            self.close()

    def run(self, data, runtime, request, preference, notify):
        output = request.parent/'film'
        if self.worker is None or self.worker.poll() is not None or self.runtime != runtime:
            self.close()
            env = os.environ.copy()
            env.update(EVOVISION_DATA_ROOT=str(data),EVOVISION_CACHE_ROOT=str(data/'cache'),
                       EVOVISION_CONFIG_ROOT=str(data/'runtime'),EVOVISION_FILM_NATIVE_ONLY='1',
                       PYTHONDONTWRITEBYTECODE='1',NUMBA_CACHE_DIR=str(compiled_directory(data,runtime)),
                       HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
            executable = runtime/'work/camera_user_app/film_runner.py'
            frozen = (FILM_PYTHON.parent/'film-imports.json').is_file()
            if frozen:
                env['EVOVISION_FILM_FROZEN_IMPORTS'] = '1'
            flags = ['-B'] if frozen else ['-B','-X','pycache_prefix='+str(data/'cache/film-python')]
            with (data/'logs/film-session.log').open('a',encoding='utf8') as log:
                self.worker = subprocess.Popen([str(FILM_PYTHON),*flags,str(executable),'--batch'],
                        cwd=runtime,env=env,stdin=subprocess.PIPE,stdout=log,stderr=log,
                        text=True,encoding='utf8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.runtime = runtime
        try:
            self.worker.stdin.write(json.dumps([str(request),preference])+'\n')
            self.worker.stdin.flush()
            last_event = None
            while not (output/'film_reply.json').is_file():
                if (request.parent/'nested-superseded').is_file():
                    raise InterruptedError('已切换成像参数')
                if self.worker.poll() is not None:
                    raise RuntimeError('胶片工作进程退出，请查看 film-session.log。')
                try:
                    event=json.loads((output/'film_progress.json').read_text('utf8'))
                except (FileNotFoundError,PermissionError):
                    event=None
                if event and event != last_event:
                    notify(68+float(event['progress'])*28,'film',event['message'])
                    last_event = event
                time.sleep(.035)
            for attempt in range(30):
                try:
                    reply = json.loads((output/'film_reply.json').read_text('utf8'))
                    break
                except PermissionError:
                    if attempt==29: raise
                    time.sleep(.01)
            if 'error' in reply:
                raise RuntimeError(reply['error'])
            return reply
        except BaseException:
            self.close(abort=True)
            raise
        finally:
            self.last_use = time.monotonic()


session = FilmSession()
atexit.register(session.close)
