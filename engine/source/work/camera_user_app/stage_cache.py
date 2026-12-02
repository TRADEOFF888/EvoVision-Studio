"""Bounded, content-addressed intermediates belonging to the independent editor."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import zipfile

import numpy as np


LIMIT_BYTES = None
FOLDER = 'stages-v1'
BAD_ENTRY = (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile)


def key(stage, **recipe):
    payload = json.dumps([stage, recipe], sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(payload.encode('utf8')).hexdigest()


class StageCache:
    def __init__(self, data):
        import app_paths
        self.root = app_paths.layout(data).cache / FOLDER
        self.tasks = (Path(data) / 'tasks').resolve()

    @contextmanager
    def writer(self, path):
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.root, prefix='.writing-', delete=False) as stream:
            temporary = Path(stream.name)
        try:
            yield temporary
            # Windows readers can briefly deny replacing an open archive.
            for attempt in range(8):
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError:
                    if attempt == 7:
                        raise
                    time.sleep(.01)
            self.trim()
        finally:
            temporary.unlink(missing_ok=True)

    def trim(self):
        from compute_settings import trim_effects
        trim_effects(self.tasks.parent,LIMIT_BYTES)

    def read_array(self, fingerprint, shape=None):
        path = self.root / (fingerprint + '.npz')
        with np.load(path, allow_pickle=False) as archive:
            meta = json.loads(archive['manifest'].tobytes())
            if meta['key'] != fingerprint:
                raise ValueError('缓存键不匹配。')
            rgb = archive['rgb']
        if rgb.dtype != np.float32 or rgb.ndim != 3 or rgb.shape[-1] != 3 or shape and rgb.shape != shape:
            raise ValueError('缓存像素尺寸无效。')
        if not np.isfinite(rgb).all() or rgb.min() < 0:
            raise ValueError('缓存像素无效。')
        try:
            os.utime(path)
        except OSError:
            pass
        return rgb, meta['details']

    def array(self, fingerprint, shape, compute, check_cancel):
        try:
            rgb, details = self.read_array(fingerprint, shape)
            return rgb, details, 'hit'
        except BAD_ENTRY:
            pass
        rgb, details = compute()
        rgb = np.asarray(rgb, np.float32)
        if rgb.shape != shape or not np.isfinite(rgb).all() or rgb.min() < 0:
            raise RuntimeError('成像产生无效的线性 RGB。')
        record = json.dumps({'key': fingerprint, 'details': details}, allow_nan=False).encode('utf8')
        check_cancel()
        try:
            with self.writer(self.root / (fingerprint + '.npz')) as temporary:
                with temporary.open('wb') as stream:
                    np.savez(stream, rgb=rgb, manifest=np.frombuffer(record, dtype=np.uint8))
                check_cancel()
        except OSError:
            # Caches are optional. An independent task may still save its own outputs.
            pass
        return rgb, details, 'computed'

    def remember_film(self, fingerprint, folder, result, details, check_cancel):
        # The produced task owns its original film and diagnostics. Store only checksums
        # and a relative path to it, never another 90+ MB copy in the cache.
        try:
            relative = folder.resolve().relative_to(self.tasks)
        except ValueError:
            return
        if len(relative.parts) != 2 or relative.name != 'film':
            return
        files = {}
        for item in folder.iterdir():
            if item.suffix not in ('.npy', '.png', '.tif', '.json') or item.name.startswith(('film_job.', 'film_progress.', 'film_reply.')):
                continue
            check_cancel()
            with item.open('rb') as stream:
                files[item.name] = hashlib.file_digest(stream, 'sha256').hexdigest()
        inputs = {}
        for name in ('linear.npy', 'image.png'):
            with (folder.parent / name).open('rb') as stream:
                inputs[name] = hashlib.file_digest(stream, 'sha256').hexdigest()
        record = dict(key=fingerprint, task=relative.parts[0], files=files, result=result, old_dir=str(folder),
                      inputs=inputs, upstream=details)
        try:
            with self.writer(self.root / (fingerprint + '.json')) as tmp:
                tmp.write_text(json.dumps(record, ensure_ascii=False, allow_nan=False), encoding='utf8')
                check_cancel()
        except OSError:
            pass

    def restore_film(self, fingerprint, destination, check_cancel):
        manifest = self.root / (fingerprint + '.json')
        try:
            record = json.loads(manifest.read_bytes())
            task = record['task']
            if record['key'] != fingerprint or Path(task).name != task or task in ('', '.', '..'):
                return None
            folder = (self.tasks / task / 'film').resolve()
            if not folder.is_relative_to(self.tasks) or not folder.is_dir() or not isinstance(record['files'],dict) or not record['files']:
                return None
            task_record = folder.parent/'task.json'
            if task_record.is_file() and json.loads(task_record.read_bytes()).get('status') != 'completed':
                return None
            with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.film-cache-') as temporary:
                staging = Path(temporary) / 'film'
                staging.mkdir()
                inputs = record['inputs']
                if set(inputs) != {'image.png', 'linear.npy'} or not isinstance(record['upstream'], dict):
                    return None
                copies = [(name, digest, folder, staging) for name, digest in record['files'].items()]
                copies.extend((name, digest, folder.parent, staging.parent) for name, digest in inputs.items())
                for name, digest, src_base, dst_base in copies:
                    check_cancel()
                    if Path(name).name != name or name in ('.', '..'):
                        return None
                    source = (src_base / name).resolve()
                    if not source.is_relative_to(src_base):
                        return None
                    with source.open('rb') as inp, (dst_base / name).open('wb') as out:
                        actual = hashlib.sha256()
                        while block := inp.read(1024 * 1024):
                            out.write(block)
                            actual.update(block)
                    if actual.hexdigest() != digest:
                        return None
                result = remap(record['result'], record['old_dir'], str(destination))
                for field in ('image_path', 'native_linear_path', 'tiff16_path'):
                    name = Path(result[field]).name
                    if Path(result[field]) != destination / name or not (staging / name).is_file():
                        return None
                metadata = staging / 'metadata.json'
                if metadata.is_file():
                    contents = remap(json.loads(metadata.read_bytes()), record['old_dir'], str(destination))
                    contents['input_path'] = str(destination.parent / 'linear.npy')
                    metadata.write_text(json.dumps(contents, ensure_ascii=False, allow_nan=False), encoding='utf8')
                check_cancel()
                for name in inputs:
                    (Path(temporary) / name).replace(destination.parent / name)
                staging.rename(destination)
            try:
                os.utime(manifest)
            except OSError:
                pass
            return result, record['upstream']
        except BAD_ENTRY:
            return None


def remap(value, old_dir, new_dir):
    """Point restored film diagnostics at the requesting task's own copies."""
    if isinstance(value, dict):
        return {k: remap(v, old_dir, new_dir) for k, v in value.items()}
    if isinstance(value, list):
        return [remap(v, old_dir, new_dir) for v in value]
    if isinstance(value, str) and value.startswith(old_dir + os.sep):
        return str(Path(new_dir) / Path(value).relative_to(old_dir))
    return value
