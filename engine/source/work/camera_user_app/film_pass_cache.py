"""Reusable physical passes, keyed by the actual input and effective profile."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from zipfile import BadZipFile

import numpy as np


def spectral(image,recipe,spatial,grain,chart,profile,compute,notify=None,compute_developed=None):
    import compute_settings
    config=profile(recipe,spatial,grain,chart)
    grain_active=grain and recipe['grain'] and recipe['grain_strength']>0
    # Print glare also samples a random field. Its final overrides are applied
    # after stock digestion, and film scans never run that print-only effect.
    effective={**config.get('profile_settings',{}),**config.get('render_settings',{})}
    glare_active=(not effective.get('io.scan_film',recipe['effective_process']=='film_scan')
                  and effective.get('print_render.glare.active',False)
                  and effective.get('print_render.glare.percent',0)>0)
    if not grain_active:
        config.pop('render_scales',None)
    seed=recipe['seed'] if grain_active or glare_active else None
    source=np.ascontiguousarray(image,np.float64)
    digest=hashlib.sha256(source.view(np.uint8))
    from pipeline import component_version,ENGINE,ROOT
    versions=component_version(ENGINE/'film_runtime.py',ENGINE/'film_v4_runtime.py',
        ENGINE/'vendor/spektrafilm-cli/convert.py',ROOT/'outputs/camera_studio_20261103/film_catalog.json',
        ENGINE/'vendor/spektrafilm/src/spektrafilm/utils/spectral_projection.py',
        ENGINE/'vendor/spektrafilm/src/spektrafilm/model/grain.py',
        ENGINE/'vendor/spektrafilm/src/spektrafilm/runtime/stages/scanning.py',
        ENGINE/'vendor/spektrafilm/src/spektrafilm/runtime/stages/printing.py',
        ENGINE/'vendor/spektrafilm/src/spektrafilm/utils/fast_stats.py',
        ENGINE/'vendor/spektrafilm/src/spektrafilm/data/profiles'/(recipe['film_profile']+'.json'),
        ENGINE/'vendor/spektrafilm/src/spektrafilm/data/profiles'/(recipe['print_profile']+'.json'))
    dependencies={'version':'physical-pass-v3','compute':os.environ.get('EVOVISION_FILM_COMPUTE','cpu'),
                  'native_only':os.environ.get('EVOVISION_FILM_NATIVE_ONLY')=='1','profile':config,'seed':seed,
                  'grain_model':recipe['grain_model'] if grain_active else None,
                  'grain_strength':recipe['grain_strength'] if grain_active else None,
                  'shape':source.shape,'chart':chart,'engine':versions}
    ready=ROOT/'ready.json'
    if ready.is_file():
        dependencies['isolated_engine']=json.loads(ready.read_text('utf8'))['sourceFingerprint']
    density_key=None
    # The retained tap is the physical negative delivered to the enlarger,
    # including any reconstructed grain. Only the downstream EV is omitted.
    if (compute_developed is not None and dependencies['native_only'] and not chart
            and recipe['effective_process']=='print' and not glare_active
            and not recipe['scan_black_correction'] and not recipe['scan_white_correction']
            and (not grain_active or seed is not None)
            and os.environ.get('EVOVISION_FILM_DEVELOPED_CACHE')!='off'):
        upstream=dict(config,profile_settings=dict(config['profile_settings']))
        del upstream['profile_settings']['enlarger.print_exposure']
        keyed=dict(dependencies,version='developed-cmy-v1',profile=upstream,spatial=spatial,grain=grain)
        hashed=digest.copy()
        hashed.update(json.dumps(keyed,sort_keys=True).encode())
        density_key=hashed.hexdigest()
    digest.update(json.dumps(dependencies,sort_keys=True).encode())
    import app_paths
    data=compute_settings.current_data()
    directory=app_paths.layout(data).cache/'film-passes-v1'
    directory.mkdir(parents=True,exist_ok=True)
    key=digest.hexdigest()
    target=directory/(key+'.npz')
    scratch=os.environ.get('EVOVISION_FILM_SCRATCH')
    if scratch and not chart:
        # This isolated worker owns one job. Log an interest before reading or
        # computing so cancellation and shared cache hits can both be reclaimed.
        ledger=Path(scratch)/'pass-keys.txt'
        with ledger.open('a+',encoding='ascii') as stream:
            stream.seek(0)
            registered=set(stream.read().splitlines())
            for used in (key,density_key):
                if used is not None and used not in registered:
                    stream.write(used+'\n')
    try:
        with np.load(target,allow_pickle=False) as saved:
            meta=json.loads(saved['manifest'].tobytes())
            if meta['key']!=digest.hexdigest():
                raise ValueError('胶片缓存记录不匹配。')
            state={name:saved[name] for name in meta['arrays']}
            if not all(np.isfinite(v).all() for v in state.values()):
                raise ValueError('胶片缓存内容无效。')
            state.update(meta['state'])
        target.touch()
        if notify:notify('cache')
        return state,meta['parameters'],{'cached_pass':0.}
    except (OSError,ValueError,KeyError,EOFError,BadZipFile):
        pass
    if density_key is None:
        state,parameters,timings=compute()
    else:
        # Readers only address the canonical key. Register the distinct
        # provisional name before publishing anything so a killed worker is
        # covered by both this plugin's clear and the normal capacity limit.
        provisional=hashlib.sha256(b'pending-developed-cmy\0'+os.urandom(32)).hexdigest()
        if scratch:
            with (Path(scratch)/'pass-keys.txt').open('a',encoding='ascii') as stream:
                stream.write(provisional+'\n')
        state,parameters,timings=compute_developed(dict(key=density_key,path=str(directory/(density_key+'.npz')),
                                                      temporary=str(directory/(provisional+'.npz')),shape=list(source.shape)))
    arrays={name:value for name,value in state.items() if isinstance(value,np.ndarray)}
    other={name:value for name,value in state.items() if name not in arrays}
    meta=json.dumps({'key':digest.hexdigest(),'parameters':parameters,'arrays':list(arrays),'state':other},
                    default=lambda value:value.tolist() if isinstance(value,np.ndarray) else value.item(),allow_nan=False).encode()
    with tempfile.NamedTemporaryFile(dir=directory,delete=False) as file:
        temporary=Path(file.name)
    try:
        with temporary.open('wb') as file:
            np.savez(file,**arrays,manifest=np.frombuffer(meta,np.uint8))
        temporary.replace(target)
        compute_settings.trim_effects(data)
    except OSError:
        pass
    finally:
        temporary.unlink(missing_ok=True)
    return state,parameters,timings
