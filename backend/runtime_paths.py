"""Relocatable offline dependencies; development paths live in a separate config."""
from pathlib import Path
import importlib.util
import json
import os
import sys

HERE = Path(__file__).resolve().parent
BUNDLE_ROOT=HERE.parent
_explicit=os.environ.get('EVOVISION_DEPENDENCIES_JSON')
_config=Path(_explicit).resolve() if _explicit else BUNDLE_ROOT/'dependencies.json'
if not _config.is_file() and not _explicit:_config=HERE/'local-dependencies.json'
CONFIG=json.loads(_config.read_text('utf-8-sig')) if _config.is_file() else {}
DEVELOPMENT=bool(CONFIG.get('development',False)) and _config.name=='local-dependencies.json'

def _path(value,name,external=False):
    value=Path(value)
    if value.is_absolute():
        if not external and not DEVELOPMENT:raise ValueError(name+' must be relative to the installation root.')
        return value.resolve()
    target=(BUNDLE_ROOT/value).resolve()
    if not target.is_relative_to(BUNDLE_ROOT):raise ValueError(name+' escapes the installation root.')
    return target

def _configured(key,environment,default):
    value=os.environ.get(environment)
    return _path(value,key,True) if value else _path(CONFIG.get(key,default),key)

APP=_configured('legacyApp','EVOVISION_LEGACY_APP','engine/source/work/camera_user_app')
ENGINE = APP.parent / 'camera_studio_next'
COMPOSITOR=_configured('compositor','EVOVISION_COMPOSITOR_ROOT','engine/source/work/compositor')
MODEL_FILE=_configured('modelFile','EVOVISION_V6_MODEL_FILE','models/da3metric-large/4010e39f3634a45bc60553321fb49fb760bd594e/model.safetensors')
if os.environ.get('EVOVISION_MAIN_PYTHON'):
    MAIN_PYTHON=_path(os.environ['EVOVISION_MAIN_PYTHON'],'mainPython',True)
else:
    _candidates=[_path(p,'mainCandidates') for p in CONFIG.get('mainCandidates',['runtime/gpu/python.exe','runtime/main/python.exe'])]
    MAIN_PYTHON=next((p for p in _candidates if p.is_file()),_candidates[-1])
FILM_PYTHON=_configured('filmPython','EVOVISION_FILM_PYTHON','runtime/film/python.exe')
_default_data=(Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'.local/share')))/'EvoVision/Studio-v6/data').resolve()
DATA=Path(os.environ.get('EVOVISION_V6_DATA',CONFIG.get('dataRoot',str(_default_data)))).resolve()
os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
os.environ.setdefault('PYTHONDONTWRITEBYTECODE', '1')
sys.dont_write_bytecode = True

def tifffile_module():
    """Import only the pure Python TIFF package, not another environment's numpy."""
    try:
        import tifffile
        return tifffile
    except ImportError:
        candidates=[FILM_PYTHON.parent/'Lib/site-packages/tifffile',FILM_PYTHON.parent.parent/'Lib/site-packages/tifffile']
        package=next((p for p in candidates if (p/'__init__.py').is_file()),None)
        if package is None:raise RuntimeError('Offline TIFF runtime is unavailable: install the film runtime component.')
        spec = importlib.util.spec_from_file_location('tifffile', package / '__init__.py', submodule_search_locations=[str(package)])
        module = importlib.util.module_from_spec(spec)
        sys.modules['tifffile'] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop('tifffile', None)
            raise
        return module
