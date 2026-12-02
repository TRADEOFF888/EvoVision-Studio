"""Per-render, bounded FFT reuse. Preserve the established float32 convolution."""
from contextlib import contextmanager
import gc
import sys
import threading
import logging

_state=threading.local()


@contextmanager
def session(mode):
    previous=getattr(_state,'cache',None)
    previous_bytes=getattr(_state,'bytes',0)
    previous_limit=getattr(_state,'limit',0)
    _state.cache={}
    _state.bytes=0
    _state.limit={'memory':32,'auto':128,'performance':512}[mode]*1024**2
    try:
        yield
    finally:
        _state.cache.clear()
        _state.cache=previous
        _state.bytes=previous_bytes
        _state.limit=previous_limit


def release_unused():
    """Release unreferenced task tensors without loading CUDA for CPU-only work."""
    gc.collect()
    torch=sys.modules.get('torch')
    if torch is not None and torch.cuda.is_initialized():
        # Live tensors remain owned by their task; this frees only allocator
        # reservations. The desktop process tree owns hard crash recovery.
        torch.cuda.empty_cache()


def release_after_task(data):
    """A cancelled/failed task retires retained models once focus is also idle."""
    from compute_settings import when_idle
    def cleanup():
        from depth_worker import close
        try:
            close(wait=False)
        except Exception as error:
            logging.getLogger(__name__).warning('无法释放空闲深度进程：%s',type(error).__name__)
        try:
            release_unused()
        except Exception as error:
            logging.getLogger(__name__).warning('无法释放空闲显存：%s',type(error).__name__)
    when_idle(data,'cancelled-task-resources',cleanup)


def kernel_spectrum(kernel,shape):
    import torch
    cache=getattr(_state,'cache',None)
    if cache is None or torch.is_grad_enabled():
        return torch.fft.rfft2(kernel.float(),s=shape,dim=(-2,-1))
    key=(id(kernel),tuple(shape))
    if key in cache:
        return cache[key][1]
    spectrum=torch.fft.rfft2(kernel.float(),s=shape,dim=(-2,-1))
    size=spectrum.numel()*spectrum.element_size()
    if _state.bytes+size<=_state.limit:
        cache[key]=(kernel,spectrum)
        _state.bytes+=size
    return spectrum
