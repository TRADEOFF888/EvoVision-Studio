"""Pinned offline Nested depth, held by the dedicated sequential lens worker."""
from contextlib import nullcontext
from functools import lru_cache
import json
from pathlib import Path
import sys
import time

from nested_constants import MODEL_ID, REVISION, WEIGHTS_SHA256
from runtime_paths import APP, HERE, MODEL_FILE

_instance = None
_processor = None
_device = None
_loads = 0
_predictions = 0


def release():
    global _instance, _processor, _device
    _instance = _processor = _device = None
    import lens_compute
    lens_compute.release_cuda_memory()


@lru_cache(maxsize=1)
def warm_imports():
    """Prepare official Python modules only. No weight or CUDA allocation."""
    vendor = HERE/"nested_vendor"
    deps = APP.parent/"camera_rgb_route_20261102/depth/deps"
    for path in (deps, vendor):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    from depth_anything_3.cfg import create_object
    from depth_anything_3.utils.io.input_processor import InputProcessor
    return create_object, InputProcessor


def _load(device):
    import torch
    from safetensors import safe_open
    from omegaconf import OmegaConf
    directory = MODEL_FILE.parent
    create_object, InputProcessor = warm_imports()
    cfg = json.loads((directory/"config.json").read_text(encoding="utf-8"))["config"]
    # The two unused Gaussian scene export heads are independent of all depth tensors.
    for key in ("gs_head", "gs_adapter"):
        cfg["anyview"].pop(key)
    with torch.device("meta"):
        model = create_object(OmegaConf.create(cfg))
    with safe_open(directory/"model.safetensors", framework="pt", device="cpu") as weights:
        state = {}
        for key in weights.keys():
            name = key.removeprefix("model.")
            if not name.startswith(("da3.gs_head.", "da3.gs_adapter.")):
                state[name] = weights.get_tensor(key)
        for key, original in (weights.metadata() or {}).items():
            original = original.removeprefix("model.")
            if key.startswith("model.") and original in state:
                state[key.removeprefix("model.")] = state[original]
        model.load_state_dict(state, strict=True, assign=True)
    if any(t.is_meta for t in (*model.parameters(), *model.buffers())):
        raise RuntimeError("Nested 检查点未能填满模型。")
    return model.eval().to(device), InputProcessor()


def predict(rgb, device):
    global _instance, _processor, _device, _loads, _predictions
    import cv2
    import numpy as np
    import torch
    new = _instance is None or _device != device
    started = time.perf_counter()
    if new:
        if _instance is not None:
            release()
        _instance, _processor = _load(device)
        _device = device
        _loads += 1
    loaded = time.perf_counter()
    h, w = rgb.shape[:2]
    tensors, _, _ = _processor([rgb], process_res=1008,
                               process_res_method="upper_bound_resize", sequential=True)
    mixed = device == "cuda" and torch.cuda.is_bf16_supported(including_emulation=False)
    with torch.inference_mode(), (torch.autocast("cuda", dtype=torch.bfloat16) if mixed else nullcontext()):
        # Official sky/alignment quantiles sample dense predictions stochastically.
        torch.manual_seed(42)
        from sky_evidence import observe_model
        out, sky_state = observe_model(_instance, tensors[None].to(device).float(), rgb)
    if int(out.is_metric) != 1:
        raise ValueError("Nested 未返回米制深度。")
    z = cv2.resize(out.depth.float().squeeze().cpu().numpy(), (w,h),interpolation=cv2.INTER_LINEAR)
    if z.dtype != np.float32 or not np.all(np.isfinite(z) & (z>0)):
        raise ValueError("Nested 深度无效。")
    _predictions += 1
    meta = {"model":MODEL_ID, "revision":REVISION, "weights_sha256":WEIGHTS_SHA256,
            "device":device, "loadSeconds":loaded-started if new else 0.,
            "inferenceSeconds":time.perf_counter()-loaded, "processLoads":_loads,
            "processPredictions":_predictions, "processedWH":[tensors.shape[-1],tensors.shape[-2]],
            "estimatedIntrinsics":out.intrinsics.float().reshape(-1,3,3)[0].cpu().tolist(),
            "scaleFactor":float(out.scale_factor),"metricOutput":True}
    meta['skyEvidence'] = sky_state
    return z, meta


def photo_loader(selected, automatic, notify):
    from PIL import Image
    import numpy as np
    import lens_compute
    def load(photo, folder, progress):
        from photo_analysis import identity
        with Image.open(photo["_source"]) as im:
            proxy = np.array(im.convert("RGB"))
        progress(12, "正在计算官方 Nested 米制深度")
        result = None
        try:
            result = predict(proxy, selected)
        except (RuntimeError, ValueError) as error:
            if not (automatic and selected=="cuda" and lens_compute.accelerator_failure(error)):
                raise
        if result is None:
            release()
            notify(13, "analysis", "显卡容量或驱动受限，正在用 CPU 计算相同的 Nested 深度")
            result = predict(proxy, "cpu")
        z, meta = result
        key, _ = identity(photo)
        meta["record_path"] = str(Path(folder).parent.parent/"analysis"/key/"manifest.json")
        return z, meta
    return load
