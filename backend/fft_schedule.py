"""Choose a small family of zero-padding lengths on CUDA. Optical kernels remain untouched."""
from contextvars import ContextVar
from functools import wraps
import numpy as np

ENABLED = ContextVar("evovision_grouped_fft_shapes", default=False)
VERSION = "cuda-fft-grid-2"
MIB = 1024**2
PADDING_HEADROOM = 2048 * MIB
LAST_TRIM = {}


def grouped_length(required):
    if required < 64:
        return required
    unit = 1 << (int(required).bit_length() - 3)
    return ((int(required) + unit - 1) // unit) * unit


def available_for_render(cuda, device, target):
    free = cuda.mem_get_info(device)[0]
    before = free
    trimmed = False
    if free < target:
        stats = cuda.memory_stats(device)
        reserved = stats["reserved_bytes.all.current"]
        # Split blocks can be reused by Torch but cannot be returned to the driver.
        idle = reserved - stats["active_bytes.all.current"] - stats["inactive_split_bytes.all.current"]
        can_change_schedule = free + idle >= (PADDING_HEADROOM if free < PADDING_HEADROOM else target)
        # Skip a repeat attempt until another substantial pool has accumulated.
        if idle >= 512 * MIB and can_change_schedule and reserved >= LAST_TRIM.get(device, 0) + 512 * MIB:
            with cuda.device(device):
                cuda.empty_cache()
            free = cuda.mem_get_info(device)[0]
            LAST_TRIM[device] = cuda.memory_reserved(device)
            trimmed = True
    return free, {"free_before": before, "free_after": free, "released_idle_blocks": trimmed}


def install(surface, composition, *, group_lengths=True, allow_full_frame=True):
    if getattr(surface.compose_torch, "_grouped_fft_shapes", False):
        return
    original_length = composition._fast_len
    if not getattr(original_length, "_grouped_fft_shapes", False):
        def fft_length(required):
            if ENABLED.get() and required >= 64:
                return grouped_length(required)
            return original_length(required)
        fft_length._grouped_fft_shapes = True
        composition._fast_len = fft_length
    original_compose = surface.compose_torch

    @wraps(original_compose)
    def compose(rgb, depth, quality, kernels, plan, **kwargs):
        import torch
        eligible = (rgb.device.type == "cuda" and not torch.is_grad_enabled()
                    and plan.get("protocol") == "depth_psf_composition_v2")
        joined = False
        bound = 0
        target = PADDING_HEADROOM
        if eligible and allow_full_frame and len(plan["tiles"]) > 1:
            n = len(plan["centres"])
            h, w = depth.shape
            margin = 4 * max(k.shape[-1]//2 for k in kernels[:n])
            bound = (h+margin)*(w+margin)*128
            shared = len(kernels)==n*len(plan["tiles"]) and all(k is kernels[i%n] for i,k in enumerate(kernels))
            if 512*MIB <= bound < 1536*MIB and shared:
                target = max(target, 4*(bound+1))
            else:
                bound = 0
        free, memory = available_for_render(torch.cuda, rgb.device, target) if eligible else (0, {})
        enabled = eligible and free >= PADDING_HEADROOM
        fallback_plan, fallback_kernels = plan, kernels
        if enabled and bound and bound < free//4:
            # The original spatial tiles sum to one and carry the identical PSF.
            kernels = kernels[:n]
            plan = dict(plan, xweights=np.ones((1,w),np.float32),yweights=np.ones((1,h),np.float32),
                        tiles=((0,0,0,h,0,w),))
            joined = True
        token = ENABLED.set(enabled and group_lengths)
        retry = False
        try:
            out, meta = original_compose(rgb, depth, quality, kernels, plan, **kwargs)
        except torch.OutOfMemoryError:
            if not enabled or not (joined or group_lengths):
                raise
            retry = True
        finally:
            ENABLED.reset(token)
        if retry:
            # The failed frame's temporaries are out of scope. Retry the established
            # tiled sizes on the same device before the outer device fallback.
            with torch.cuda.device(rgb.device):
                torch.cuda.empty_cache()
            out, meta = original_compose(rgb, depth, quality, fallback_kernels, fallback_plan, **kwargs)
            joined = enabled = False
        return out, {**meta, "fft_schedule": {"version": VERSION, "grouped_cuda_padding": enabled and group_lengths,
                                             "joined_large_shared_tiles": joined, "allocator": memory,
                                             "retried_original_schedule": retry}}
    compose._grouped_fft_shapes = True
    surface.compose_torch = compose
