"""Build the DA3-only Windows worker from the same inference as the development workstation."""
import ast
from pathlib import Path


def portable_depth_source(name, code):
    if name.endswith('/depth_adapter.py'):
        required = {'read', 'sha', 'write', 'validate', 'save_array', 'infer_da3'}
        constants = {'ROOT', 'DA3_HOME', 'VERSION', 'DA3_ID', 'DA3_REV', 'DA3_WEIGHTS'}
        header = ['"""Local CUDA DA3 Metric adapter."""', 'import hashlib, json, os, sys, time',
                  'from pathlib import Path', 'import numpy as np', 'from PIL import Image']
    elif name.endswith('/user_depth_runner.py'):
        return Path(__file__).with_name('portable_worker.py').read_text('utf8')
    else:
        return code
    pieces = []
    found = set()
    for node in ast.parse(code).body:
        key = None
        if isinstance(node, ast.FunctionDef) and node.name in required:
            key = node.name
        elif isinstance(node, ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in constants:
                key = node.targets[0].id
        if key:
            if key == 'main':
                pieces += ["sys.path.insert(0, str(ROOT/'work/camera_return_20261103'))",
                           'from depth_adapter import read, write, infer_da3']
            pieces.append(ast.get_source_segment(code,node))
            found.add(key)
    if found != required | constants:
        raise ValueError('DA3 source API has changed')
    text = '\n\n'.join(header+pieces)+'\n'
    if name.endswith('/depth_adapter.py'):
        text=text.replace('import hashlib, json, os, sys, time','import hashlib, json, os, sys, time\nfrom contextlib import nullcontext\n_MODEL_CACHE={}')
        old_weights="weights=DA3_HOME/'model/model.safetensors'"
        assert text.count(old_weights)==1
        text=text.replace(old_weights,"from app_paths import model_path;weights=model_path()")
        # Close the source handle before model execution; Windows updates/migration
        # must not retain a photograph handle through the entire inference.
        text=text.replace("wh=Image.open(source).size;cam=request['camera'];", "cam=request['camera'];")
        # The original function uses compact semicolon-separated declarations.
        text=text.replace(";from app_paths import model_path;weights=model_path()", ";from app_paths import model_path;weights=model_path()\n with Image.open(source) as source_image:wh=source_image.size")
        start=text.index(" if sha(weights)!=DA3_WEIGHTS:")
        end=text.index(' inputs,_,intrinsics=',start)
        text=text[:start]+''' config=request.get('compute',{})
 device='cuda:'+str(config.get('gpu_device',0)) if config.get('gpu_enabled',True) else 'cpu'
 model_key=(str(weights),weights.stat().st_size,weights.stat().st_mtime_ns,device)
 if model_key not in _MODEL_CACHE:
  if sha(weights)!=DA3_WEIGHTS:raise RuntimeError('本机DA3权重与已审核版本不一致')
  cfg=read(DA3_HOME/'model/config.json');net=create_object(OmegaConf.create(cfg['config']));state=load_file(str(weights));state={k.removeprefix('model.'):v for k,v in state.items()};net.load_state_dict(state,strict=True);del state
  _MODEL_CACHE.clear()
  _MODEL_CACHE[model_key]=net.to(device).eval()
 net=_MODEL_CACHE[model_key];K=np.array([[cam['fx'],0,cam['cx']],[0,cam['fy'],cam['cy']],[0,0,1]],np.float32)
'''+text[end:]
        text=text.replace("with torch.inference_mode(),torch.autocast(device_type='cuda',dtype=torch.bfloat16):raw=net(inputs[None].cuda().float())",
                          "with torch.inference_mode(),(torch.autocast(device_type='cuda',dtype=torch.bfloat16) if device.startswith('cuda') else nullcontext()):raw=net(inputs[None].to(device).float())")
    if name.endswith('/user_depth_runner.py'):
        # Ship only the worker mode actually selected by portable_metric_depth.
        for old, new in [("choices=['depthpro','da3']", "choices=['da3']"),
                         ('infer_depthpro(request) if args.infer==\'depthpro\' else infer_da3(request)',
                          'infer_da3(request)')]:
            if old not in text:
                raise ValueError('Unexpected DA3 worker entry point')
            text = text.replace(old,new)
    return text
