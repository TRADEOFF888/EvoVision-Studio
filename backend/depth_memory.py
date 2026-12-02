"""Keep verified photo depth, confidence and resolved geometry alive across isolated lens workers."""
from collections import OrderedDict
from contextlib import ExitStack
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import tempfile
import uuid

import numpy as np

ARRAYS = ('depth.npy', 'reliability.npy', 'resolved.npy')
BUDGET = 256 * 1024 * 1024


def _open_map(name, size, stack, create=False):
    if os.name == 'nt':
        return stack.enter_context(mmap.mmap(-1, size, tagname=name,
                                             access=mmap.ACCESS_WRITE if create else mmap.ACCESS_READ))
    # Linux development uses a shared-memory file. Windows uses the pagefile directly.
    folder = Path('/dev/shm') if Path('/dev/shm').is_dir() else Path(tempfile.gettempdir())
    path = folder / name
    stream = stack.enter_context(path.open('x+b' if create else 'rb'))
    if create:
        stack.callback(path.unlink, missing_ok=True)
        stream.truncate(size)
    return stack.enter_context(mmap.mmap(stream.fileno(), size, access=mmap.ACCESS_WRITE if create else mmap.ACCESS_READ))


def attach(entry, signature, geometry_version, stack):
    if not entry or entry['record']['signature'] != json.loads(json.dumps(signature)) or entry['record']['geometry_version'] != geometry_version:
        return None
    h, w = entry['shape']
    size = h * w * np.dtype('float32').itemsize
    block = _open_map(entry['name'], size * len(ARRAYS), stack)
    result = {}
    for index, filename in enumerate(ARRAYS):
        array = np.ndarray((h, w), dtype=np.float32, buffer=block, offset=index * size)
        array.flags.writeable = False
        result[filename] = array
    return result, entry['record']


class DepthMemory:
    def __init__(self, data, budget=BUDGET):
        self.analysis = Path(data) / 'analysis'
        self.entries = OrderedDict()
        self.budget = budget
        self.size = 0

    def for_source(self, source_sha):
        return {key: entry for key, (entry, _, _) in self.entries.items() if entry['source'] == source_sha}

    def remember(self, key, source_sha):
        if not isinstance(key, str) or not re.fullmatch('[a-f0-9]{64}', key):
            return
        if key in self.entries:
            self.entries.move_to_end(key)
            return
        folder = self.analysis / key
        try:
            record = json.loads((folder / 'manifest.json').read_text('utf-8'))
            signature = record['signature']
            if hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest() != key or not record.get('geometry_version'):
                return
            w, h = signature['native_wh']
            if min(w, h) < 1 or max(w, h) > 2048:
                return
            plane = w * h * 4
            size = plane * len(ARRAYS)
            if size > self.budget:
                return
            name = 'EvoVisionDepth-' + uuid.uuid4().hex
            with ExitStack() as handles:
                block = _open_map(name, size, handles, create=True)
                for index, filename in enumerate(ARRAYS):
                    path = folder / filename
                    with path.open('rb') as stream:
                        if hashlib.file_digest(stream, 'sha256').hexdigest() != record['files'][filename]:
                            return
                        stream.seek(0)
                        array = np.load(stream, allow_pickle=False)
                    if array.shape != (h, w) or array.dtype != np.float32 or not np.isfinite(array).all():
                        return
                    block[index * plane:(index + 1) * plane] = np.ascontiguousarray(array).tobytes()
                while self.size + size > self.budget:
                    _, (_, old_handles, old_size) = self.entries.popitem(last=False)
                    self.size -= old_size
                    old_handles.close()
                entry = dict(name=name, source=source_sha, shape=[h, w], record=record)
                self.entries[key] = (entry, handles.pop_all(), size)
                self.size += size
        except (OSError, ValueError, KeyError, TypeError, EOFError, MemoryError):
            # Disk-backed photo analysis remains authoritative when RAM is unavailable.
            return

    def forget(self, key):
        existing = self.entries.pop(key, None)
        if existing:
            _, handles, size = existing
            self.size -= size
            handles.close()

    def close(self):
        for _, handles, _ in self.entries.values():
            handles.close()
        self.entries.clear()
        self.size = 0
