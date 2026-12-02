# SPDX-License-Identifier: GPL-3.0-only
"""Standalone linear RGB / CMY TIFF converter for Spektrafilm 0.3.4."""
import argparse
from contextlib import redirect_stdout
from dataclasses import asdict, fields, replace
import json
from pathlib import Path
import sys
import os
import hashlib
import threading
import time
from zipfile import BadZipFile

import numpy as np
import tifffile
from numba import _helperlib, config as numba_config, set_num_threads

vendor = Path(__file__).resolve().parent.parent / 'spektrafilm' / 'src'
if vendor.is_dir():
    sys.path.insert(0, str(vendor))
# Use content stamps so installer timestamps and paths do not invalidate machine-code
# shipped with the offline package. Numba still checks its version and target CPU.
from numba.core.caching import UserProvidedCacheLocator

class FilmSourceCache(UserProvidedCacheLocator):
    def __init__(self, py_func, py_file):
        super().__init__(py_func,py_file)
        self.source_sha=hashlib.sha256(Path(py_file).read_bytes()).hexdigest()
        self._cache_path=os.path.join(numba_config.CACHE_DIR,'physical-'+self.source_sha)

    def get_source_stamp(self):
        return self.source_sha

    @classmethod
    def from_function(cls,py_func,py_file):
        if not Path(py_file).is_relative_to(vendor):
            return None
        return super().from_function(py_func,py_file)

numba_config.CACHE_LOCATOR_CLASSES=__name__+'.FilmSourceCache,UserProvidedCacheLocator,InTreeCacheLocator'

from spektrafilm import digest_params, init_params
from spektrafilm.model.density_curves import interp_density_cmy_layers
from spektrafilm.model.grain import apply_grain
from spektrafilm.runtime.pipeline import SimulationPipeline
from spektrafilm.utils.spectral_projection import usage


def change(obj, route, value, multiply):
    """Edit declared dataclass fields, including immutable parameter groups."""
    field, *nested = route.split('.')
    if not field.isidentifier() or field not in {f.name for f in fields(obj)}:
        raise ValueError('Unknown profile setting: ' + route)
    previous = getattr(obj, field)
    if nested:
        value = change(previous, '.'.join(nested), value, multiply)
    elif multiply:
        value = previous * value
    elif isinstance(previous, tuple) and isinstance(value, list):
        value = tuple(value)
    return replace(obj, **{field: value})


def profile(config):
    result=init_params(config['film_stock'],config['print_stock'])
    for key,val in config.get('profile_settings',{}).items():
        result=change(result,key,val,False)
    result=digest_params(result)
    for group,scale in [('render_settings',False),('render_scales',True)]:
        for key,val in config.get(group,{}).items():
            result=change(result,key,val,scale)
    return result


def write_image(folder,name,arr):
    tifffile.imwrite(folder/(name+'.tif'),np.ascontiguousarray(arr),photometric='rgb',metadata=None)


_job_directory=None
_initial_projections=0

def read_developed(record):
    """Optional cache. Read and verify the original double-precision channel values."""
    path=Path(record['path'])
    with np.load(path,allow_pickle=False) as saved:
        header=json.loads(saved['manifest'].tobytes())
        density=saved['density']
        if (header['key']!=record['key'] or list(density.shape)!=record['shape']
                or density.dtype!=np.float64 or not np.isfinite(density).all()):
            raise ValueError('Invalid developed negative')
    try:
        os.utime(path,None)
    except OSError:
        pass
    return density,header['grain']

def write_developed(record,density):
    temporary=Path(record['temporary'])
    started=time.perf_counter()
    stored=False
    try:
        if density.dtype==np.float64 and list(density.shape)==record['shape']:
            header=json.dumps(dict(key=record['key'],grain=record.get('grain')),allow_nan=False)
            np.savez(temporary,manifest=np.frombuffer(header.encode(),np.uint8),density=density)
            temporary.replace(record['path'])
            stored=True
    except OSError:
        pass
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # A locked or interrupted provisional entry remains eligible for
            # the owner's explicit clear and the usual cache-size eviction.
            pass
    return dict(status='write' if stored else 'write-skipped',seconds=time.perf_counter()-started,bytes=density.nbytes if stored else 0)

def convert(request, progress):
    global _job_directory,_initial_projections
    scratch=request.get('job_directory')
    if scratch and _job_directory!=scratch:
        _job_directory=scratch
        _initial_projections=usage()['spectralProjections']
    if scratch:
        os.environ['EVOVISION_FILM_SCRATCH']=scratch
        os.environ['EVOVISION_FILM_COMPUTE']=request['compute_device']
    action=request['operation']
    if action not in ('render','develop','scan_density'):
        raise ValueError('Unknown TIFF conversion operation')
    output=Path(request['output'])
    output.mkdir(parents=True,exist_ok=True)
    wanted=set(request.get('outputs', ['rgb_out']))
    config=request['profile']
    info={}
    record=request.get('read_developed')
    if record:
        started=time.perf_counter()
        try:
            image,grain_metadata=read_developed(record)
        except (OSError,ValueError,KeyError,TypeError,EOFError,BadZipFile):
            return dict(cache_miss=True,developed=dict(status='invalid',bytes=0,seconds=time.perf_counter()-started))
        info['developed']=dict(status='hit',bytes=image.nbytes,seconds=time.perf_counter()-started)
        info['grain_metadata']=grain_metadata
    else:
        image=tifffile.imread(request['input'])
        if image.ndim!=3 or image.shape[-1]!=3 or not np.isfinite(image).all():
            raise ValueError('Input must be finite three-channel TIFF')
    params=profile(config)
    pipeline=SimulationPipeline(params)
    seed=request.get('seed')
    if seed is not None:
        np.random.seed(seed)
        _helperlib.rnd_seed(_helperlib.rnd_get_np_state_ptr(),int(seed))
    if action=='scan_density':
        state={'cmy_film':image}
        pipeline._resize_service.pixel_size_um=params.camera.film_format_mm*1000/max(image.shape[:2])
    else:
        state={'rgb_in':image}
    timings={}
    for node in pipeline._topology:
        if not all(k in state for k in node.reads):
            continue
        # Numba's particle and glare samplers have per-thread RNG states.
        # Only deterministic image kernels may consume multiple worker threads.
        stochastic=(node.label=='filming.develop' and (params.film_render.grain.active or 'sampled_density' in wanted)
                    or node.label.startswith('scanning.') and params.print_render.glare.active)
        set_num_threads(1 if stochastic or image.size<48000 else min(numba_config.NUMBA_NUM_THREADS,8))
        progress(node.label)
        started=time.monotonic()
        if action=='develop' and node.label=='filming.develop':
            grain=pipeline.film_render.grain
            grain_on=grain.active
            grain.active=False
            try:
                node.fire(state)
            finally:
                grain.active=grain_on
            density=state['cmy_film']
            if 'sampled_density' in wanted:
                if request.get('grain_sample')=='unblurred':
                    film=pipeline.film
                    curves=np.asarray(film.data.density_curves)
                    curves=curves-np.nanmin(curves,axis=0)
                    layers=np.asarray(film.data.density_curves_layers)
                    natural=replace(grain,active=True,blur=0.,blur_dye_clouds_um=0.)
                    channels=None
                    if 'separations' in wanted:
                        # Store the unmodified emulsion layers for the controller
                        # before the particle model consumes them in place.
                        channels=interp_density_cmy_layers(density,curves,layers,positive_film=film.is_positive)
                        for i in range(channels.shape[2]):
                            write_image(output,'separation-'+str(i),channels[:,:,i,:])
                        info.update(layer_max=np.nanmax(layers,axis=0).tolist(),density_min=list(grain.density_min),
                                    blur_pixels=grain.blur,sublayers=bool(grain.sublayers_active))
                    state['sampled_density']=apply_grain(density.copy(),pipeline._resize_service.pixel_size_um,
                                                        natural,curves,layers,film.info.type,use_fast_stats=True,
                                                        density_cmy_layers=channels)
                else:
                    sampled=state.copy()
                    if seed is not None:
                        _helperlib.rnd_seed(_helperlib.rnd_get_np_state_ptr(),int(seed))
                    node.fire(sampled)
                    state['sampled_density']=sampled['cmy_film']
        else:
            node.fire(state)
        timings[node.label]=time.monotonic()-started
        if any(not np.isfinite(state[k]).all() for k in node.writes):
            raise ValueError('Nonfinite physical output: '+node.label)
        for name in node.writes:
            if name in wanted:
                write_image(output,name,state[name])
        if action=='develop' and node.label=='filming.develop':
            if 'sampled_density' in state:
                write_image(output,'sampled_density',state['sampled_density'])
            break
    if request.get('write_developed'):
        info['developed']=write_developed(request['write_developed'],state['cmy_film'])
    info['settings']={k:asdict(getattr(params,k)) for k in ('camera','film_render','print_render','enlarger','scanner','io','settings')}
    info['timings']=timings
    scratch=os.environ.get('EVOVISION_FILM_SCRATCH')
    if scratch and 'EVOVISION_FILM_COMPUTE' in os.environ:
        counters=usage()
        count=counters['spectralProjections']-_initial_projections
        counters.update(spectralProjections=count, device='opencl' if count else 'cpu')
        if not count:counters['deviceName']=''
        (Path(scratch)/'film-device.json').write_text(json.dumps(counters),encoding='utf8')
    return info


def execute(job):
    with redirect_stdout(sys.stderr):
        return convert(job,lambda name:emit({'stage':name}))


def emit(message):
    print(json.dumps(message,allow_nan=False),file=sys.__stdout__,flush=True)


def watch_parent(pid):
    """Allow a batch client to cancel its running conversion by exiting."""
    if os.name!='nt':
        def watch():
            while os.getppid()==pid:time.sleep(.2)
            os._exit(3)
    else:
        from ctypes import WinDLL
        from ctypes.wintypes import BOOL, DWORD, HANDLE
        kernel=WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.argtypes=(DWORD,BOOL,DWORD)
        kernel.OpenProcess.restype=HANDLE
        kernel.WaitForSingleObject.argtypes=(HANDLE,DWORD)
        kernel.WaitForSingleObject.restype=DWORD
        handle=kernel.OpenProcess(0x00100000,False,pid)
        if not handle:sys.exit(3)
        def watch():
            kernel.WaitForSingleObject(handle,0xffffffff)
            os._exit(3)
    threading.Thread(target=watch,daemon=True).start()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    input_group=p.add_mutually_exclusive_group(required=True)
    input_group.add_argument('--request',type=Path,help='Convert one image described in a JSON file.')
    input_group.add_argument('--batch',action='store_true',help='Read one independent JSON request per line until EOF.')
    p.add_argument('--watch-parent',type=int,help='Stop processing when this calling process exits.')
    args=p.parse_args()
    if args.watch_parent:watch_parent(args.watch_parent)
    set_num_threads(1)
    if args.request:
        emit({'complete':execute(json.loads(args.request.read_text('utf8')))})
    else:
        for line in sys.stdin:
            try:
                emit({'complete':execute(json.loads(line))})
            except Exception as error:
                emit({'error':str(error)})

if __name__=='__main__':
    main()
