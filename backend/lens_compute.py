"""Execution schedule for the installed, spatially constant central-pupil lens."""
import gc

import cv2
import numpy as np


def accelerator_failure(error):
    import torch
    while error is not None:
        if isinstance(error, torch.cuda.OutOfMemoryError):
            return True
        if isinstance(error, RuntimeError) and any(tag in str(error).lower()
                for tag in ('cuda', 'cufft', 'cudnn', 'cublas', 'no kernel image')):
            return True
        error = error.__cause__
    return False


def opencl_gpu():
    try:
        return bool(cv2.ocl.useOpenCL() and cv2.ocl.Device_getDefault().type() & cv2.ocl.DEVICE_TYPE_GPU)
    except (AttributeError, cv2.error):
        return False


def release_cuda_memory():
    import torch
    gc.collect()
    try:
        torch.cuda.empty_cache()
    except RuntimeError as error:
        # A lost device may reject even allocator cleanup. CPU retry is independent.
        if not accelerator_failure(error):
            raise


def attach(surface, composition, auto, notify):
    """The adapter owns a private compositor instance in one isolated job process."""
    import torch
    import torch.nn.functional as F

    old_render = surface.render
    old_compose = surface.compose_torch
    old_numpy = composition._numpy_layer_convolution
    old_torch = composition._torch_layer_convolution
    execution = {}

    def numpy_layer(rgb, mask, psfs):
        # Surface V2 creates exactly identical R/G/B kernels. Keep the general
        # convolution available if that contract ever changes.
        if not np.array_equal(psfs[0], psfs[1]) or not np.array_equal(psfs[0], psfs[2]):
            return old_numpy(rgb, mask, psfs)
        sources = np.empty((*mask.shape, 4), dtype=np.float32)
        sources[..., :3] = rgb * mask[..., None]
        sources[..., 3] = mask
        if psfs.shape[-1] == 1:
            filtered = sources * psfs[0, 0, 0]
        else:
            # OpenCV correlates; reverse both kernel axes for true convolution.
            kernel = np.ascontiguousarray(psfs[0, ::-1, ::-1])
            gpu = execution['opencl'] and mask.size >= 256 * 1024
            try:
                src = cv2.UMat(sources) if gpu else sources
                filtered = cv2.filter2D(src, -1, kernel, borderType=cv2.BORDER_REPLICATE)
                if gpu:
                    filtered = filtered.get()
                    execution['umatCalls'] += 1
            except cv2.error:
                if not gpu:
                    raise
                execution['opencl'] = False
                notify(35, 'lens', 'OpenCL 设备不可用，使用 CPU 继续镜头卷积')
                filtered = cv2.filter2D(sources, -1, kernel, borderType=cv2.BORDER_REPLICATE)
        np.maximum(filtered, 0, out=filtered)
        alpha = np.broadcast_to(filtered[..., 3:4], rgb.shape)
        return filtered[..., :3], alpha

    def cuda_layer(rgb, mask, psfs):
        # This implementation is used only after RGB kernel equality has been
        # checked for all unique PSFs in compose(). Pack alpha and RGB in one FFT.
        radius = psfs.shape[-1] // 2
        sources = torch.cat((mask[None], rgb * mask[None]), dim=0)
        if radius == 0:
            result = sources * psfs[0, 0, 0]
        else:
            h, w = mask.shape
            fft_hw = tuple(composition._fast_len(n + 4*radius) for n in (h, w))
            padded = F.pad(sources, (radius, radius, radius, radius), mode='replicate')
            frequency = torch.fft.rfft2(padded, s=fft_hw)
            spectrum = torch.fft.rfft2(psfs[0], s=fft_hw)
            frequency.mul_(spectrum)
            result = torch.fft.irfft2(frequency, s=fft_hw)[:, 2*radius:2*radius+h, 2*radius:2*radius+w].clamp_min_(0)
        return result[1:], result[:1].expand_as(result[1:])

    def compose(rgb, depth, quality, kernels, plan, *, quality_conservative):
        n = len(plan['centres'])
        # For a common spatial PSF, convolution is linear in the tile weights
        # and their sum is one. Keep each depth knot and each occluding surface.
        shared = len(kernels) == n * len(plan['tiles']) and all(k is kernels[i % n] for i,k in enumerate(kernels))
        if not shared or torch.is_grad_enabled():
            return old_compose(rgb, depth, quality, kernels, plan, quality_conservative=quality_conservative)
        original = kernels[:n]
        if not all(torch.equal(k[0], k[1]) and torch.equal(k[0], k[2]) for k in original):
            return old_compose(rgb, depth, quality, kernels, plan, quality_conservative=quality_conservative)
        execution['optimized'] = True
        h, w = depth.shape
        margin = max(k.shape[-1]//2 for k in original)*4
        # For a large FFT on a small GPU keep the original overlapping tiles.
        collapse = rgb.device.type == 'cpu' or (h+margin)*(w+margin)*128 < min(
            512*1024**2, torch.cuda.mem_get_info(rgb.device)[0]//3)
        if collapse:
            plan = dict(plan, xweights=np.ones((1,w),np.float32), yweights=np.ones((1,h),np.float32),
                        tiles=((0,0,0,h,0,w),))
            kernels = original
        execution['collapsed'] = collapse
        if rgb.device.type == 'cuda':
            composition._torch_layer_convolution = cuda_layer
            try:
                return old_compose(rgb, depth, quality, kernels, plan, quality_conservative=quality_conservative)
            finally:
                composition._torch_layer_convolution = old_torch
        composition._numpy_layer_convolution = numpy_layer
        try:
            arr, stats = composition.compose_numpy(rgb.permute(1,2,0).numpy(), depth.numpy(),
                    quality.permute(1,2,0).numpy(), [k.numpy() for k in kernels], plan,
                    quality_conservative=quality_conservative)
            return torch.from_numpy(arr).permute(2,0,1), stats
        finally:
            composition._numpy_layer_convolution = old_numpy

    def render(*args, device, **kwargs):
        execution.update(opencl=auto and opencl_gpu() if device=='cpu' else False, umatCalls=0, collapsed=False, optimized=False)
        try:
            result = old_render(*args, device=device, **kwargs)
        except (RuntimeError, ValueError) as error:
            if device != 'cuda' or not auto or not accelerator_failure(error):
                raise
            result = None
        # Retry outside the exception scope so the traceback doesn't pin tensors.
        if result is None:
            release_cuda_memory()
            notify(32, 'lens', 'CUDA 设备未能完成镜头计算，正在用 CPU 重算相同画幅')
            device = 'cpu'
            execution.update(opencl=False, umatCalls=0, collapsed=False, optimized=False)
            result = old_render(*args, device=device, **kwargs)
        output, meta, maps = result
        meta.update(algebraic_central_tile_collapse=execution['collapsed'],
                    historical_plan_spatial_tiles_collapsed=execution['collapsed'],
                    historical_compositor_called_unchanged=bool(meta.get('historical_compositor_called_unchanged')) and not execution['optimized'],
                    composition_backend=('opencv-umat-auto' if execution['umatCalls'] else device),
                    opencl_umat_convolutions=execution['umatCalls'])
        return output, meta, maps

    surface.compose_torch = compose
    surface.render = render
