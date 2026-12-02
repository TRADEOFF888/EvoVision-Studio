"""Apply equivalent scheduling optimizations only to the standalone client copy."""

def optimize(name,code):
    if name.endswith('/m2/depth_composition.py'):
        before='kernel_fft = torch.fft.rfft2(psfs.float(), s=fft_shape, dim=(-2, -1))'
        assert code.count(before)==1
        code=code.replace(before,'from gpu_runtime import kernel_spectrum\n    kernel_fft = kernel_spectrum(psfs, fft_shape)')
        # The same tensor is intentionally listed once per spatial tile.
        code=code.replace('for kernel in kernels:', 'for kernel in {id(k):k for k in kernels}.values():')
        code=code.replace('fixed_depth = diopters.detach().cpu().numpy()',
                          'fixed_depth = plan.get("_host_diopters")\n    if fixed_depth is None:\n        fixed_depth = diopters.detach().cpu().numpy()')
    if name.endswith('/surface_v2.py'):
        before="    nodes = plan['centres']"
        assert code.count(before)==1
        code=code.replace(before,"    plan['_host_diopters'] = d\n"+before)
    return code
