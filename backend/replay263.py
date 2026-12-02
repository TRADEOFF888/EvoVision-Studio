"""Isolated worker for reproducing a saved Metric-Large lens recipe."""
import os
from pathlib import Path
import sys
import types

HERE = Path(__file__).resolve().parent
weights = HERE.parent/"models/da3metric-large/4010e39f3634a45bc60553321fb49fb760bd594e/model.safetensors"
os.environ["EVOVISION_V6_MODEL_FILE"] = str(weights)
from runtime_paths import APP, ENGINE

def legacy_module(name, logical_directory):
    # Preserve the physical tree layout used by the historical renderer to find
    # its immutable calibrations, while loading the versioned source bytes.
    path = logical_directory/(name+'.py')
    module = types.ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module
    exec(compile((HERE/'compat263'/(name+'.py')).read_bytes(), str(path), 'exec'), module.__dict__)
    return module

for folder in (APP,ENGINE):
    sys.path.insert(0,str(folder))
legacy_module('pipeline',APP)
legacy_module('photo_analysis',APP)
engine_adapter=legacy_module('engine_adapter',HERE)

if __name__=="__main__":
    engine_adapter.main()
