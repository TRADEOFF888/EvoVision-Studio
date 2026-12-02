"""Release disposable intermediates when a ReClick instance is removed."""
from contextlib import closing
import json
import re
import sqlite3
import time
import uuid

from lens_versions import LEGACY
from atomic_json import atomic_json
from depth_memory import ARRAYS
from motion_preview import FILES as MOTION_FILES
from storage_settings import regular


DIGEST = re.compile(r'[0-9a-f]{64}')


def lens_signature(job):
    lens, optics = job['settings']['lens'], job['settings']['optics']
    if (job['purpose'] == 'focus-analysis' or not lens['enabled'] or
            lens.get('focus_mode') == 'preserve' or optics['effect_strength'] == 0):
        return None
    return json.dumps([job['imageId'], job.get('engineSchema',LEGACY), lens, optics, job['device'], job['quality'],
                       job['resolutionPolicy'], job['workingMaxEdge']], sort_keys=True)


def reuse_lens(job, data, shape):
    """The service supplies an ID from this engine process's completed jobs only."""
    previous = job.get('reuseLensJob')
    if not isinstance(previous, str) or not re.fullmatch(r'[a-f0-9]{32}', previous):
        return None
    from stage_cache import StageCache, BAD_ENTRY
    try:
        meta = _json(data/'jobs'/previous/'metadata.json')
        if meta.get('imageId') != job['imageId'] or meta.get('sourceSha256') != job['sourceMetadata']['sha256']:
            return None
        stage = meta['stages']['lens']
        keys = stage['cache']
        if not DIGEST.fullmatch(keys['lensKey']):
            return None
        pixels, _ = StageCache(data).read_array(keys['lensKey'], shape)
        # Read the physical, nonnegative tensor. Signed residual belongs to the final blend.
        stage['cache'] = {**keys, 'lens':'hit', 'geometry':'included_in_lens', 'depth':'included_in_lens',
                          'upstreamJob':previous}
        stage['computedDevice'] = stage.get('computedDevice', stage.get('device'))
        stage['device'] = 'cache'
        return pixels, stage
    except BAD_ENTRY:
        return None


def _json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


def plugin_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[\w.-]{1,128}', value):
        raise ValueError('插件实例编号无效。')
    return value


def schedule(store, image_id, owner):
    store.image(image_id)
    owner = plugin_id(owner)
    folder = store.root / 'cache' / 'pending-reclick-clears'
    with store.lock:
        folder.mkdir(exist_ok=True)
        ticket = folder / (uuid.uuid4().hex + '.json')
        atomic_json(ticket, dict(image=image_id, owner=owner, through=time.time()))
        store.queue.put(ticket)
    return {'queued': True}


def _keys(folder):
    # The lens record is available even when film processing is subsequently cancelled.
    lens = _json(folder / 'lens-cache.json')
    if not lens:
        lens = _json(folder / 'metadata.json').get('stages', {}).get('lens', {}).get('cache', {})
    keys = set()
    for kind, candidate in (('depth', _json(folder / 'depth-ready.json').get('key')),
                            ('depth', lens.get('analysisKey')), ('stage', lens.get('geometryKey')),
                            ('stage', lens.get('lensKey'))):
        if isinstance(candidate, str) and DIGEST.fullmatch(candidate):
            keys.add((kind, candidate))
    film = folder / 'film' / 'pass-keys.txt'
    if film.is_file():
        keys.update(('film', key) for key in film.read_text('ascii').splitlines() if DIGEST.fullmatch(key))
    return keys


def _unlink(root, file):
    if file.resolve().is_relative_to(root) and regular(file):
        file.unlink(missing_ok=True)


def _empty_folder(root, folder):
    if regular(folder) and folder.resolve().is_relative_to(root) and not any(folder.iterdir()):
        folder.rmdir()


def release(store, ticket):
    request = _json(ticket)
    if not request:
        return
    image_id, owner, through = request['image'], request['owner'], request['through']
    source, _ = store.image(image_id)
    mine, others, legacy_focus = [], [], []
    for job in store.jobs.values():
        if job.get('derivedCacheReleased'):
            continue
        identity = job['instanceId'].split('/')
        belongs = identity == [owner] or identity == ['focus', owner] or (len(identity)==3 and identity[1]==owner)
        if job['imageId'] == image_id and belongs and job['created'] <= through:
            mine.append(job)
        elif (job['imageId'] == image_id and job['created'] <= through and
              job.get('purpose') == 'focus-analysis' and identity == ['reclick']):
            legacy_focus.append(job)
        else:
            others.append(job)
    still_owned = any(j['imageId']==image_id and j['created']<=through and j['settings']['lens']['enabled'] for j in others)
    (others if still_owned else mine).extend(legacy_focus)

    exclusive = set()
    for job in mine:
        exclusive.update(_keys(store.root / 'jobs' / job['id']))
    for job in others:
        if not exclusive:
            break
        exclusive.difference_update(_keys(store.root / 'jobs' / job['id']))

    removed_depths = []
    for kind, key in exclusive:
        if kind == 'depth':
            store.depth_memory.forget(key)
            folder = store.root / 'analysis' / key
            for name in ('manifest.json', *ARRAYS, 'analysis.lock'):
                _unlink(store.root, folder / name)
            _empty_folder(store.root, folder)
            removed_depths.append(key)
        else:
            category = 'stages-v1' if kind == 'stage' else 'film-passes-v1'
            _unlink(store.root, store.root/'cache'/category/(key+'.npz'))
    if removed_depths:
        # Studio runs the isolated photo-analysis worker with its local data root.
        index = store.root/'analysis.sqlite3'
        if regular(index) and index.resolve().is_relative_to(store.root):
            with closing(sqlite3.connect(index)) as db, db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='photo_analysis'").fetchone():
                    db.executemany('DELETE FROM photo_analysis WHERE key=?', [(k,) for k in removed_depths])
    if mine and not still_owned:
        _unlink(store.root, source/'autofocus-v1.json')
        for proxy in (store.root/'photos').glob(image_id+'-*'):
            if not re.fullmatch(re.escape(image_id)+r'-[0-9a-f]{16}', proxy.name):
                continue
            _unlink(store.root, proxy/'analysis-proxy.png')
            portable = proxy/'analysis_portable'
            for name in ('da3_canonical_depth.npy', 'da3_m.npy', 'da3_sky_score.npy', 'depth_models.json'):
                _unlink(store.root, portable/name)
            _empty_folder(store.root, portable)
            _empty_folder(store.root, proxy)
    for job in mine:
        folder = store.root/'jobs'/job['id']
        for name in ('film-positive.npy','film/film_linear_native.npy','film/stock_base_y.npy',*MOTION_FILES):
            _unlink(store.root, folder/name)
        job['derivedCacheReleased'] = True
        atomic_json(folder/'job.json', job)
    ticket.unlink(missing_ok=True)
