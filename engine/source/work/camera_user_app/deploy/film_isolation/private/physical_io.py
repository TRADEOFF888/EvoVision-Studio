"""Physical image-file operations for the private film workstation."""
import atexit
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

process=None
work_directory=None
on_stage=None
base_y_file=None


def profile(r,spatial,grain,chart):
    before={
        'camera.auto_exposure':False,'camera.exposure_compensation_ev':0.,
        'camera.film_format_mm':r['film_format_mm'],'camera.lens_blur_um':0.,
        'camera.diffusion_filter.active':spatial and r['diffusion_strength']>0,
        'camera.diffusion_filter.strength':r['diffusion_strength'],
        'film_render.density_curve_gamma':r['development_gamma'],
        'enlarger.print_exposure':2**r['print_exposure_ev'],'enlarger.print_exposure_compensation':False,
        'enlarger.normalize_print_exposure':True,'enlarger.y_filter_shift':r['print_y'],'enlarger.m_filter_shift':r['print_m'],
        'enlarger.preflash_exposure':r['preflash'],'enlarger.lens_blur':0.,'enlarger.diffusion_filter.active':False,
        'print_render.density_curves_morph.active':r['paper_gamma']!=1 or r['paper_exhaustion']!=0,
        'print_render.density_curves_morph.gamma_factor':r['paper_gamma'],
        'print_render.density_curves_morph.developer_exhaustion':r['paper_exhaustion'],
        'scanner.lens_blur':r['scan_softness'] if spatial else 0.,
        'scanner.unsharp_mask':(r['scan_sharp_radius'],r['scan_sharp_amount'] if spatial else 0.),
        'scanner.white_correction':r['scan_white_correction'],'scanner.black_correction':r['scan_black_correction'],
        'io.input_color_space':'sRGB','io.input_cctf_decoding':False,'io.output_color_space':'sRGB',
        'io.output_cctf_encoding':False,'io.crop':False,'io.upscale_factor':1.,'io.scan_film':r['effective_process']=='film_scan',
        'io.output_gamut_compress.lightness_compression':None,'settings.use_fast_stats':True,'settings.preview_mode':False,
        'settings.use_enlarger_lut':False,'settings.use_scanner_lut':False,'settings.neutral_print_filters_from_database':True,
        'debug.deactivate_spatial_effects':chart,'debug.deactivate_stochastic_effects':chart,
    }
    after={
        'film_render.grain.active':grain and r['grain'] and r['grain_strength']>0,
        'film_render.halation.active':spatial and (r['halation'] or r['scatter_strength']>0),
        'film_render.halation.halation_amount':r['halation_strength'] if r['halation'] else 0.,
        'film_render.halation.halation_spatial_scale':r['halation_radius'],
        'film_render.halation.scatter_amount':r['scatter_strength'] if spatial else 0.,
        'film_render.dir_couplers.active':r['coupler_strength']>0,'film_render.dir_couplers.amount':r['coupler_strength'],
        'film_render.dir_couplers.diffusion_size_um':r['coupler_diffusion_um'] if not chart else 0.,
        'film_render.glare.active':False,'print_render.glare.active':spatial and r['glare_percent']>0,
        'print_render.glare.percent':r['glare_percent'],
    }
    return dict(film_stock=r['film_profile'],print_stock=r['print_profile'],profile_settings=before,render_settings=after,
                render_scales={'film_render.grain.particle_area_um2':r['grain_size']**2,'film_render.grain.blur_dye_clouds_um':r['grain_size']})


def close():
    global process
    if process is not None:
        process.stdin.close()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        finally:
            process.stdout.close()
            process=None


atexit.register(close)


def convert(request,phase,total,callback):
    global process
    if process is None:
        program=Path(__file__).resolve().parent/'vendor/spektrafilm-cli/convert.py'
        interpreter_flags=['-I','-B']
        cache_root=os.environ.get('EVOVISION_CACHE_ROOT')
        if cache_root and os.environ.get('EVOVISION_FILM_NATIVE_ONLY')=='1' and not os.environ.get('EVOVISION_FILM_FROZEN_IMPORTS'):
            # Python validates each entry against the source and interpreter.
            # Keep its compiled imports in user storage, even on read-only installs.
            interpreter_flags=['-I','-X','pycache_prefix='+str(Path(cache_root)/'film-python')]
        # Give the converter its own diagnostic handle. On cancellation the
        # controller waits for this handle before removing scratch on Windows.
        log_path=work_directory/'converter-error.log' if work_directory is not None else os.devnull
        with open(log_path,'a',encoding='utf8') as errors:
            process=subprocess.Popen([sys.executable,*interpreter_flags,str(program),'--batch','--watch-parent',str(os.getpid())],
                                     stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=errors,
                                     text=True,encoding='utf8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    request = {**request, 'job_directory':str(work_directory),
               'compute_device':os.environ.get('EVOVISION_FILM_COMPUTE','cpu')}
    process.stdin.write(json.dumps(request,ensure_ascii=True,allow_nan=False)+'\n')
    process.stdin.flush()
    for line in process.stdout:
        msg=json.loads(line)
        if 'stage' in msg:
            if on_stage:on_stage(phase,total,msg['stage'])
            if callback:callback(msg['stage'])
        elif 'complete' in msg:
            return msg['complete']
        elif 'error' in msg:
            raise ValueError(msg['error'])
    raise RuntimeError('胶片处理程序意外退出。')


def structure(folder,base,sampled,info,strength):
    import tifffile
    from scipy.ndimage import gaussian_filter
    if not info['sublayers']:
        raise ValueError('此颗粒模型要求三个感光子层。')
    maxima=np.asarray(info['layer_max'])
    minimum=np.asarray(info['density_min'])
    low=maxima/maxima.sum(axis=0,keepdims=True)*minimum[None,:]
    high=maxima+low
    # Reconstruct a few image rows at a time so a 2K frame does not allocate
    # several full-size arrays for nine emulsion separations simultaneously.
    planes=[tifffile.memmap(folder/f'separation-{i}.tif',mode='r') for i in range(3)]
    residual=np.empty_like(base)
    bias=0.
    for y in range(0,base.shape[0],64):
        band=slice(y,y+64)
        layers=np.stack([p[band] for p in planes],axis=2)
        expected=(np.clip((layers+low)/high,1e-6,1-1e-6)*high).sum(axis=2)-minimum
        residual[band]=sampled[band]-expected
        bias+=float(np.abs(expected-base[band]).sum())
    del planes
    sigma=info['blur_pixels']
    if sigma>0:residual=gaussian_filter(residual,sigma=(sigma,sigma,0),mode='reflect')
    residual-=residual.mean(axis=(0,1),keepdims=True)
    residual*=strength
    return base+residual,residual,dict(enabled=True,strength=strength,residual_smoothing_sigma_native_px=sigma,
        base_density_blurred=False,residual_mean_cmy=residual.mean(axis=(0,1)).tolist(),
        residual_rms_cmy=np.sqrt(np.mean(residual**2,axis=(0,1))).tolist(),
        upstream_profile_expected_reconstruction_mae=bias/base.size,
        algorithm='Centered stochastic dye density residual, applied to the untouched density image.',
        physical_claim='Stock-informed stochastic texture with adapter amplitude/shape control, not measured film MTF.')


def spectral(image,r,spatial=True,grain=True,chart=False,on_node=None):
    from film_pass_cache import spectral as cached_spectral
    phase='calibration' if chart else 'grain' if grain else 'spatial' if spatial else 'base'
    total=4 if r['effective_process']=='film_scan' else 6
    def notify(node):
        if on_stage:on_stage(phase,total,'cache')
    state,settings,timings=cached_spectral(image,r,spatial,grain,chart,profile,
        lambda:_spectral_uncached(image,r,spatial,grain,chart,on_node),notify,
        lambda developed:_spectral_uncached(image,r,spatial,grain,chart,on_node,developed))
    if phase=='base' and base_y_file is not None:
        np.save(base_y_file,(state['rgb_out']@np.array([.2126,.7152,.0722])).astype(np.float32),allow_pickle=False)
    return state,settings,timings


def _developed_event(phase,record,info):
    value=info.get('developed')
    if value is None or work_directory is None:return
    try:
        with (work_directory/'developed-cache.jsonl').open('a',encoding='utf8') as stream:
            stream.write(json.dumps(dict(phase=phase,key=record['key'],**value))+'\n')
    except OSError:
        pass


def _spectral_uncached(image,r,spatial=True,grain=True,chart=False,on_node=None,developed=None):
    import tifffile
    grain_on=grain and r['grain'] and r['grain_strength']>0
    phase='calibration' if chart else 'grain' if grain else 'spatial' if spatial else 'base'
    total=4 if r['effective_process']=='film_scan' else 6
    with TemporaryDirectory(dir=work_directory,prefix='processing-') as tmp:
        folder=Path(tmp)
        input_path=folder/'input.tif'
        config=profile(r,spatial,grain,chart)
        if developed and Path(developed['path']).is_file():
            cached=convert(dict(operation='scan_density',read_developed=developed,output=str(folder),
                                profile=config,seed=r['seed'],outputs=['rgb_out']),phase,total,on_node)
            _developed_event(phase,developed,cached)
            if not cached.get('cache_miss'):
                state={'rgb_out':tifffile.imread(folder/'rgb_out.tif')}
                if cached.get('grain_metadata') is not None:state['grain_metadata']=cached['grain_metadata']
                return state,cached['settings'],cached['timings']
        tifffile.imwrite(input_path,np.asarray(image,np.float64),photometric='rgb',metadata=None)
        request=dict(operation='develop' if grain_on else 'render',input=str(input_path),output=str(folder),
                     profile=config,seed=r['seed'])
        if developed and not grain_on:request['write_developed']=developed
        diagnostics=['log_e_film','cmy_film','log_e_print','cmy_print','rgb_out']
        native_only=os.environ.get('EVOVISION_FILM_NATIVE_ONLY')=='1'
        if native_only:
            diagnostics=['rgb_out']
        request['outputs']=diagnostics
        if grain_on:
            special=r['grain_model']=='structure_preserving'
            request.update(grain_sample='unblurred' if special else 'native',outputs=['log_e_film','cmy_film','sampled_density']+(['separations'] if special else []))
            if native_only:request['outputs'].remove('log_e_film')
        info=convert(request,phase,total,on_node)
        if developed:_developed_event(phase,developed,info)
        state={}
        if grain_on or not native_only:
            base=tifffile.imread(folder/'cmy_film.tif')
            if not native_only:state['cmy_film_base']=base
        timings=info['timings']
        if grain_on:
            sampled=tifffile.imread(folder/'sampled_density.tif')
            if special:
                density,residual,meta=structure(folder,base,sampled,info,r['grain_strength'])
                state['grain_metadata']=meta
            else:
                density=sampled if r['grain_strength']==1 else base+r['grain_strength']*(sampled-base)
                residual=density-base
            if not native_only:state['cmy_grain_residual']=residual
            tifffile.imwrite(folder/'cmy_film.tif',density,photometric='rgb',metadata=None)
            scan=dict(operation='scan_density',input=str(folder/'cmy_film.tif'),output=str(folder),
                      profile=config,outputs=['rgb_out'] if native_only else ['log_e_print','cmy_print','rgb_out'])
            if developed:scan['write_developed']=dict(developed,grain=state.get('grain_metadata'))
            scanned=convert(scan,phase,total,on_node)
            if developed:_developed_event(phase,developed,scanned)
            timings.update(scanned['timings'])
        elif not native_only:
            state['cmy_grain_residual']=np.zeros_like(base)
        for name in diagnostics:
            path=folder/(name+'.tif')
            if path.is_file():state[name]=tifffile.imread(path)
        return state,info['settings'],timings
