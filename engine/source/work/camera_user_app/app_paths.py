"""Version-independent desktop storage; program files are never writable data.

The source editor retains its existing data directory unless the desktop launcher
selects a shared library. Explicit roots must be absolute. No resolver moves or
deletes existing files; importing a legacy library is an explicit copy operation.
"""
from dataclasses import dataclass
import os
from pathlib import Path

APP = Path(__file__).resolve().parent
DA3_REVISION = '4010e39f3634a45bc60553321fb49fb760bd594e'


def _absolute(value, name):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f'{name} 必须使用绝对路径。')
    return path.resolve()


def desktop_base():
    explicit = os.environ.get('EVOVISION_DESKTOP_HOME')
    if explicit:
        return _absolute(explicit, 'EVOVISION_DESKTOP_HOME')
    base = os.environ.get('LOCALAPPDATA')
    if not base:
        base = str(Path.home()/'.local/share')
    return _absolute(base, 'LOCALAPPDATA')/'EvoVision'/'ReClick'


def _root(name, default):
    value = os.environ.get(name)
    return _absolute(value, name) if value else Path(default).resolve()


def data_root(app=None):
    app = Path(app or APP).resolve()
    default = desktop_base()/'library' if os.environ.get('EVOVISION_DESKTOP') == '1' else app/'data'
    return _root('EVOVISION_DATA_ROOT', default)


@dataclass(frozen=True)
class Layout:
    data: Path
    config: Path
    logs: Path
    cache: Path
    models: Path
    index: Path
    temp: Path
    runtime: Path

    def ensure(self):
        for folder in (self.data, self.config, self.logs, self.cache,
                       self.index.parent, self.temp, self.runtime):
            folder.mkdir(parents=True, exist_ok=True)
        return self

    def public(self):
        return {name: str(getattr(self, name)) for name in self.__dataclass_fields__}


def layout(data=None, app=None):
    app = Path(app or APP).resolve()
    selected = data_root(app)
    data = _absolute(data, '照片资料库') if data is not None else selected
    # Test/project-specific data roots remain independent of a running desktop.
    managed = data == selected
    desktop = managed and os.environ.get('EVOVISION_DESKTOP') == '1'
    base = desktop_base() if desktop else data
    def area(variable, default):
        return _root(variable, default) if managed else Path(default).resolve()
    config = area('EVOVISION_CONFIG_ROOT', base/'config' if desktop else data/'runtime')
    logs = area('EVOVISION_LOG_ROOT', base/'logs' if desktop else data/'runtime')
    cache = area('EVOVISION_CACHE_ROOT', base/'cache' if desktop else data/'cache')
    models = area('EVOVISION_MODEL_ROOT', desktop_base()/'models' if desktop else app.parent/'camera_rgb_route_20261102/depth/model')
    # Cleaning the cache must never reach originals, history, analysis or models.
    protected = (data, data/'photos', data/'tasks', data/'analysis', config, logs, models)
    if any(cache == root or root.is_relative_to(cache) for root in protected):
        raise ValueError('缓存目录不能包含照片资料库、配置、日志或模型。')
    if any(cache.is_relative_to(root) for root in (data/'photos', data/'tasks', data/'analysis', models)):
        raise ValueError('缓存目录不能位于原片、历史结果、深度分析或模型目录内。')
    index = data/'index/library.sqlite3' if desktop else data/'analysis.sqlite3'
    return Layout(data, config, logs, cache, models, index, cache/'temporary', base/'runtime')


def model_path(app=None):
    roots = layout(app=app)
    if os.environ.get('EVOVISION_MODEL_ROOT') or os.environ.get('EVOVISION_DESKTOP') == '1':
        return roots.models/'da3metric-large'/DA3_REVISION/'model.safetensors'
    return roots.models/'model.safetensors'
