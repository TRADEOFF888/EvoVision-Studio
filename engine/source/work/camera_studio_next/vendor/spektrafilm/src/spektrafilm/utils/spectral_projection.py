# SPDX-License-Identifier: GPL-3.0-only
"""FP64 spectral integration used by EvoVision's isolated film converter.

One work item integrates one pixel over all wavelengths. The same profile
samples and illuminant are used on both paths; CPU work is row-banded to
avoid allocating a full image-sized spectral cube on machines without FP64.
"""
import atexit
import ctypes as ct
import os
import sys

import numpy as np
from opt_einsum import contract


_KERNEL = r"""
#pragma OPENCL EXTENSION cl_khr_fp64 : enable
#pragma OPENCL FP_CONTRACT OFF
__kernel void project(__global const double *pixels, __global const double *profile,
                      int bands, __global double *output) {
    size_t pos = 3 * get_global_id(0);
    double c=pixels[pos], m=pixels[pos+1], y=pixels[pos+2];
    double x=0.0, g=0.0, b=0.0;
    for (int k=0; k<bands; ++k) {
        __global const double *s=profile+8*k;
        double density=((c*s[0]+m*s[1])+y*s[2])+s[3];
        double light=pow(10.0, -density)*s[4];
        if (isnan(light)) light=0.0;
        x+=light*s[5]; g+=light*s[6]; b+=light*s[7];
    }
    output[pos]=x; output[pos+1]=g; output[pos+2]=b;
}
"""

P = ct.c_void_p
S = ct.c_size_t
I = ct.c_int32
U = ct.c_uint32
UL = ct.c_uint64
ptr = ct.POINTER
_BACKEND = None
_TRIED = False
_GPU_PIXELS = 16384
_TILE_PIXELS = 131072
_gpu_passes = 0
_last_device = ''


def checked(status):
    if status:
        raise RuntimeError('OpenCL status '+str(status))


def bindings():
    lib = ct.WinDLL('OpenCL.dll', winmode=0x800) if os.name=='nt' else ct.CDLL('libOpenCL.so.1')
    def bind(name, result, *args):
        fn=getattr(lib,name)
        fn.restype,fn.argtypes=result,args
    bind('clGetPlatformIDs',I,U,ptr(P),ptr(U))
    bind('clGetDeviceIDs',I,P,UL,U,ptr(P),ptr(U))
    bind('clGetDeviceInfo',I,P,U,S,P,ptr(S))
    bind('clCreateContext',P,P,U,ptr(P),P,P,ptr(I))
    bind('clCreateCommandQueue',P,P,P,UL,ptr(I))
    bind('clCreateProgramWithSource',P,P,U,ptr(ct.c_char_p),ptr(S),ptr(I))
    bind('clBuildProgram',I,P,U,ptr(P),ct.c_char_p,P,P)
    bind('clCreateKernel',P,P,ct.c_char_p,ptr(I))
    bind('clCreateBuffer',P,P,UL,S,P,ptr(I))
    bind('clSetKernelArg',I,P,U,S,P)
    bind('clEnqueueNDRangeKernel',I,P,P,U,ptr(S),ptr(S),ptr(S),U,P,P)
    bind('clEnqueueReadBuffer',I,P,P,U,S,S,P,U,P,P)
    for kind in ('MemObject','Kernel','Program','CommandQueue','Context'):
        bind('clRelease'+kind,I,P)
    return lib


def info(lib, device, key, dtype):
    value=dtype()
    checked(lib.clGetDeviceInfo(device,key,ct.sizeof(value),ct.byref(value),None))
    return value.value


def devices(lib):
    count=U()
    checked(lib.clGetPlatformIDs(0,None,ct.byref(count)))
    platforms=(P*count.value)()
    checked(lib.clGetPlatformIDs(count,platforms,None))
    results=[]
    for platform in platforms:
        count=U()
        if lib.clGetDeviceIDs(platform,4,0,None,ct.byref(count)) or not count.value:
            continue
        ids=(P*count.value)()
        checked(lib.clGetDeviceIDs(platform,4,count,ids,None))
        for device in ids:
            try:
                if not info(lib,device,0x1032,UL): # CL_DEVICE_DOUBLE_FP_CONFIG
                    continue
                shared=info(lib,device,0x1035,U)
                units=info(lib,device,0x1002,U)
                name=info(lib,device,0x102b,ct.c_char*1024).decode('utf8','replace')
                results.append((shared,-units,name,device))
            except RuntimeError:
                continue
    return sorted(results)


class Projector:
    def __init__(self, lib, device, name):
        self.lib,self.name=lib,name
        self.release=[]
        err=I()
        def keep(kind,handle):
            checked(err.value)
            self.release.append((getattr(lib,'clRelease'+kind),handle))
            return handle
        try:
            dev=P(device)
            self.ctx=keep('Context',lib.clCreateContext(None,1,ct.byref(dev),None,None,ct.byref(err)))
            self.queue=keep('CommandQueue',lib.clCreateCommandQueue(self.ctx,dev,0,ct.byref(err)))
            code=ct.c_char_p(_KERNEL.encode('ascii'))
            program=keep('Program',lib.clCreateProgramWithSource(self.ctx,1,ct.byref(code),None,ct.byref(err)))
            checked(lib.clBuildProgram(program,1,ct.byref(dev),None,None,None))
            self.kernel=keep('Kernel',lib.clCreateKernel(program,b'project',ct.byref(err)))
        except Exception:
            self.close()
            raise

    def close(self):
        while self.release:
            fn,handle=self.release.pop()
            fn(handle)

    def apply(self, density, table):
        pixels=np.ascontiguousarray(density,dtype=np.float64).reshape(-1,3)
        out=np.empty_like(pixels)
        err=I()
        def allocate(flags, length, host=None):
            handle=self.lib.clCreateBuffer(self.ctx,flags,length,host,ct.byref(err))
            checked(err.value)
            return P(handle)
        def arg(index,value):
            checked(self.lib.clSetKernelArg(self.kernel,index,ct.sizeof(value),ct.byref(value)))
        # READ_ONLY|COPY_HOST_PTR makes host lifetimes independent of the command queue.
        profile=allocate(36,table.nbytes,table.ctypes.data)
        try:
            arg(1,profile)
            arg(2,I(len(table)))
            for start in range(0,len(pixels),_TILE_PIXELS):
                source=pixels[start:start+_TILE_PIXELS]
                dest=out[start:start+len(source)]
                buf=allocate(36,source.nbytes,source.ctypes.data)
                try:
                    result=allocate(2,dest.nbytes)
                    try:
                        arg(0,buf)
                        arg(3,result)
                        checked(self.lib.clEnqueueNDRangeKernel(self.queue,self.kernel,1,None,ct.byref(S(len(source))),None,0,None,None))
                        checked(self.lib.clEnqueueReadBuffer(self.queue,result,1,0,dest.nbytes,dest.ctypes.data,0,None,None))
                    finally:
                        self.lib.clReleaseMemObject(result)
                finally:
                    self.lib.clReleaseMemObject(buf)
        finally:
            self.lib.clReleaseMemObject(profile)
        if not np.isfinite(out).all():
            raise ValueError('Nonfinite OpenCL spectral projection')
        return out.reshape(density.shape)


def cpu(density, dyes, base, lamp, weights):
    rows=max(1,32768//max(1,density.shape[1]))
    out=np.empty(density.shape,np.float64)
    for y in range(0,density.shape[0],rows):
        section=density[y:y+rows]
        spectral=contract('ijk,lk->ijl',section,dyes)
        if base is not None:
            spectral+=base
        light=10**(-spectral)
        light*=lamp
        light[np.isnan(light)]=0
        out[y:y+rows]=contract('ijk,kl->ijl',light,weights)
    return out


def backend():
    global _BACKEND,_TRIED
    if not _TRIED:
        _TRIED=True
        try:
            lib=bindings()
            for _,__,name,device in devices(lib):
                candidate=None
                try:
                    candidate=Projector(lib,device,name)
                    rng=np.random.default_rng(518)
                    pixels=rng.uniform(-.1,3,(12,11,3))
                    table=rng.uniform(.01,1,(81,8))
                    table[0,0]=np.nan
                    reference=cpu(pixels,table[:,:3],table[:,3],table[:,4],table[:,5:])
                    if not np.allclose(candidate.apply(pixels,table),reference,rtol=3e-12,atol=3e-13):
                        raise ValueError('OpenCL FP64 self-test differed from CPU')
                    _BACKEND=candidate
                    atexit.register(candidate.close)
                    break
                except (OSError,RuntimeError,ValueError) as ex:
                    if candidate: candidate.close()
                    print('Film GPU unavailable:',name,ex,file=sys.stderr)
        except (AttributeError,OSError,RuntimeError) as ex:
            print('Film GPU unavailable:',ex,file=sys.stderr)
    return _BACKEND


def probe():
    gpu=backend()
    return {'available':gpu is not None,'device':gpu.name if gpu else '', 'backend':'OpenCL FP64' if gpu else 'CPU'}


def usage():
    return {'device':'opencl' if _gpu_passes else 'cpu', 'deviceName':_last_device, 'spectralProjections':_gpu_passes}


def project_density(density, dyes, base, lamp, weights):
    global _BACKEND,_gpu_passes,_last_device
    pref=os.environ.get('EVOVISION_FILM_COMPUTE','cpu')
    if pref!='cpu' and density.size>=3*_GPU_PIXELS:
        gpu=backend()
        if gpu:
            try:
                table=np.ascontiguousarray(np.column_stack((dyes,np.zeros(len(dyes)) if base is None else base,lamp,weights)),dtype=np.float64)
                result=gpu.apply(density,table)
                _gpu_passes+=1
                _last_device=gpu.name
                return result
            except (RuntimeError,ValueError,OSError,MemoryError) as ex:
                print('Falling back to CPU spectral projection:',ex,file=sys.stderr)
                gpu.close()
                _BACKEND=None
    return cpu(density,dyes,base,lamp,weights)

