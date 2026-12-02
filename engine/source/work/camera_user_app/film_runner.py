"""One offline film job; writes only within this independent app's data tree."""
from pathlib import Path
from contextlib import contextmanager
from functools import wraps
import json
import os
import sys
import time
import app_paths

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]/'work/camera_studio_next'))
import numpy as np
import film_v4_runtime as engine
from spektrafilm.model import grain
from spektrafilm.runtime.topology import Node


def stable_binomial(original_sampler, trials, probabilities):
    """Mirror only the numerically singular tail of the pinned particle sampler."""
    n = np.asarray(trials)
    p = np.asarray(probabilities)
    candidates = (n >= 25) & (p > .5) & (p < 1) & (n * p * (1 - p) <= 10)
    if not candidates.any():
        return original_sampler(n, p)
    mask = candidates.copy()
    # Below the smallest normal probability the forward CDF recurrence loses
    # precision or starts at zero and loops n times. Bin(n,p) = n-Bin(n,1-p).
    mask[candidates] = n[candidates] * np.log1p(-p[candidates]) < np.log(np.finfo(np.float64).tiny)
    if not mask.any():
        return original_sampler(n, p)
    q = p.copy()
    q[mask] = 1 - p[mask]
    samples = original_sampler(n, q)
    samples[mask] = n[mask] - samples[mask]
    return samples


_NODE_NAMES = {
    'cache': '读取已保存结果',
    'preprocess': '准备输入', 'filming.expose': '乳剂曝光', 'filming.develop': '显影',
    'printing.expose': '印片曝光', 'printing.develop': '印片显影',
    'scanning.scan_film': '直扫', 'scanning.scan_print': '扫描印片',
}
_PASSES = {
    'base': ('基础片层', .02, .23), 'spatial': ('光晕与散射', .23, .46),
    'grain': ('颗粒', .46, .76), 'calibration': ('灰阶校准', .76, .84),
}


@contextmanager
def user_film_job(job, report):
    """Install hooks only in this one-job child process; the shared engine stays read-only."""
    original_spectral, original_fire = engine.spectral, Node.fire
    original_sampler, original_render = grain.fast_binomial, engine.render_array
    phase = {}
    base_y = None

    def update(fraction, phase_id, message):
        if phase.get('id') == phase_id:
            return
        phase['id'] = phase_id
        report({'progress': fraction, 'phase_id': phase_id, 'message': message, 'phase_started_epoch': time.time()})

    @wraps(original_spectral)
    def spectral(image, r, spatial=True, grain=True, chart=False, on_node=None):
        nonlocal base_y
        name = 'calibration' if chart else 'grain' if grain else 'spatial' if spatial else 'base'
        phase.update(name=name, seen=[], total=4 if r['effective_process'] == 'film_scan' else 6)
        state, params, timings = original_spectral(image, r, spatial, grain, chart, on_node)
        if name == 'base':
            base_y = (state['rgb_out'] @ engine.LUMA).astype(np.float32)
        return state, params, timings

    @wraps(original_fire)
    def fire(node, state):
        seen = phase['seen']
        if node.label not in seen:
            name = phase['name']
            title, start, end = _PASSES[name]
            fraction = start + len(seen) / phase['total'] * (end - start)
            update(fraction, 'film.' + name + '.' + node.label, title + ' · ' + _NODE_NAMES.get(node.label, node.label))
            seen.append(node.label)
        return original_fire(node, state)

    @wraps(original_render)
    def render(*args, **kwargs):
        result = original_render(*args, **kwargs)
        update(.86, 'film.write', '写入胶片成片与诊断文件')
        if base_y is not None:
            np.save(Path(job['output_dir']) / 'stock_base_y.npy', base_y, allow_pickle=False)
        return result

    engine.spectral, Node.fire = spectral, fire
    engine.render_array = render
    grain.fast_binomial = lambda n, p: stable_binomial(original_sampler, n, p)
    try:
        update(0, 'film.start', '启动光谱冲洗')
        yield
    finally:
        engine.spectral, Node.fire = original_spectral, original_fire
        engine.render_array, grain.fast_binomial = original_render, original_sampler


def write(path, value):
    path = Path(path);temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), 'utf-8')
    for attempt in range(30):
        try:temporary.replace(path);break
        except PermissionError:
            if attempt==29:raise
            time.sleep(.01)


def run(job_path):
    job_path = Path(job_path).resolve()
    allowed = app_paths.data_root()
    if not job_path.is_relative_to(allowed):raise ValueError('Film job must remain inside user app data.')
    job = json.loads(job_path.read_text('utf-8'))
    out = Path(job['output_dir']).resolve();source = Path(job['input_path']).resolve()
    if not out.is_relative_to(allowed) or not source.is_relative_to(allowed):raise ValueError('Film inputs and outputs must remain inside user app data.')
    for name in ('DEEPSEEK_API_KEY', 'CAMERA_STUDIO_VISION_KEY'):os.environ.pop(name, None)
    try:
        with user_film_job(job, lambda event: write(out/'film_progress.json', event)):
            result = engine.run_job(job)
        write(out/'film_reply.json', {'result': result})
    except Exception as error:
        write(out/'film_reply.json', {'error': str(error)[:1200]})
        raise


if __name__=='__main__':
    if sys.argv[1:] == ['--batch']:
        for line in sys.stdin:
            name, preference = json.loads(line)
            path = Path(name).resolve()
            if not path.is_relative_to(app_paths.data_root()) or preference not in ('auto','cpu'):
                raise ValueError('Unexpected film job')
            out = path.parent/'film'
            os.environ['EVOVISION_FILM_SCRATCH'] = str(out)
            os.environ['EVOVISION_FILM_COMPUTE'] = preference
            with (out/'worker.log').open('a',encoding='utf8') as log:
                from contextlib import redirect_stdout, redirect_stderr
                with redirect_stdout(log), redirect_stderr(log):
                    run(path)
    else:
        run(sys.argv[1])
