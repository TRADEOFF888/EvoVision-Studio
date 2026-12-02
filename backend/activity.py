"""Compact activity records for the local application shell."""
import copy
import json
from pathlib import Path
import re


ACTIVE = frozenset(('queued', 'running', 'cancelling'))
RETRYABLE = frozenset(('failed', 'interrupted', 'cancelled'))


def _read(path):
    return json.loads(path.read_text('utf-8'))


def history(store, *, summary=False):
    with store.lock:
        if summary:
            return {'running': [item['id'] for item in store.jobs.values() if item['status'] in ACTIVE]}
        jobs = copy.deepcopy(list(store.jobs.values()))
    running = [item for item in jobs if item['status'] in ACTIVE]
    retries = {item['instanceId'].removeprefix('activity-retry/'): item for item in jobs
               if item['instanceId'].startswith('activity-retry/')}
    recent = sorted((item for item in jobs if item['status'] not in ACTIVE
                     and item.get('cancelReason') != 'superseded'),
                    key=lambda item: item.get('finished', item.get('created', 0)), reverse=True)[:30]
    records = []
    for item in running + recent:
        identifier, source = item['id'], item['imageId']
        try:
            source_info = store.image(source)[1]
        except (OSError, ValueError, KeyError):
            source_info = {}
        record = {key: item.get(key) for key in ('id', 'imageId', 'purpose', 'status', 'stage', 'progress',
                  'created', 'finished', 'error', 'cancelReason')}
        record.update(name=source_info.get('filename', '照片'), kind='physical',
                      thumbnail=f'/api/images/{source}/preview' if source_info else None,
                      canRetry=bool(source_info and item['status'] in RETRYABLE
                                    and item['purpose'] == 'interactive' and item.get('cancelReason') != 'superseded'))
        if item['status'] == 'completed' and item['purpose'] != 'focus-analysis':
            record['previewUrl'] = f'/api/results/{identifier}/preview'
        repeated = retries.get(identifier)
        if repeated and repeated['status'] in ACTIVE | {'completed'}:
            record['canRetry'] = False
            record['message'] = '正在重试' if repeated['status'] in ACTIVE else '已重试'
            if repeated['status'] == 'completed':
                record['previewUrl'] = f"/api/results/{repeated['id']}/preview"
                record['resultLabel'] = '查看重试结果'
        records.append(record)
    exports = []
    for path in (store.root / 'exports').glob('*/metadata.json'):
        try:
            info = _read(path)
            if not re.fullmatch('[a-f0-9]{32}', info.get('id', '')):
                continue
            exported = {key: info.get(key) for key in ('id', 'filename', 'format', 'width', 'height', 'created')}
            try:
                delivery = _read(path.parent / 'delivery.json')
                exported['saved'] = bool(delivery.get('path'))
                if exported['saved']:
                    exported['filename'] = Path(delivery['path']).name
            except (OSError, ValueError):
                exported['saved'] = False
            exports.append(exported)
        except (OSError, ValueError, TypeError):
            continue
    return {'running': [item['id'] for item in running], 'jobs': records,
            'exports': sorted(exports, key=lambda item: item.get('created', 0), reverse=True)[:30]}


def retry(store, identifier):
    if not isinstance(identifier, str) or not re.fullmatch('[a-f0-9]{32}', identifier):
        raise ValueError('任务编号无效。')
    with store.lock:
        previous = store.jobs[identifier]
        if previous['status'] not in RETRYABLE or previous['purpose'] != 'interactive' or previous.get('cancelReason') == 'superseded':
            raise ValueError('这个任务无需重新处理。')
        # The first retry is idempotent while it remains queued, running or completed.
        instance = 'activity-retry/' + identifier
        existing = next((job for job in reversed(store.jobs.values()) if job['instanceId'] == instance
                         and job['status'] in ('queued', 'running', 'completed')), None)
        if existing:
            return store.public_job(existing['id'])
        attempts = [job['revision'] for job in store.jobs.values() if job['instanceId'] == instance]
        request = {key: previous[key] for key in ('imageId', 'quality', 'resolutionPolicy',
                   'workingMaxEdge', 'negativePolicy', 'device')}
        from lens_versions import LEGACY
        request['engineSchema']=previous.get('engineSchema',LEGACY)
        request.update(copy.deepcopy(previous['settings']))
        request.update(instanceId=instance, revision=max(attempts, default=0) + 1, purpose='interactive')
        # This detached instance preserves the original recipe without publishing into an editor.
        return store.submit(request)
