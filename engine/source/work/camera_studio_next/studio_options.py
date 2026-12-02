"""Shared UI/API film controls. Scalar controls map to real upstream parameters."""
FILM_OPTIONS=[
 ('exposure_ev','胶片曝光 EV',0,-6,6,.1,'曝光与显影'),
 ('development_gamma','显影曲线倍率',1,.5,2,.05,'曝光与显影'),
 ('film_format_mm','画幅长边 mm',36,7,80,.1,'曝光与显影'),
 ('coupler_strength','层间耦合强度',1,0,2,.05,'曝光与显影'),
 ('coupler_diffusion_um','耦合扩散 μm',20,0,100,1,'曝光与显影'),
 ('grain_strength','颗粒强度',.5,0,2,.05,'颗粒与光晕'),
 ('grain_size','颗粒尺寸倍率',1,.25,3,.05,'颗粒与光晕'),
 ('halation_strength','背反射光晕强度',1,0,2,.05,'颗粒与光晕'),
 ('halation_radius','光晕半径倍率',1,.25,3,.05,'颗粒与光晕'),
 ('scatter_strength','乳剂散射强度',0,0,1,.05,'颗粒与光晕'),
 ('diffusion_strength','胶片前扩散强度',0,0,2,.05,'颗粒与光晕'),
 ('print_exposure_ev','印放曝光 EV',0,-4,4,.1,'印放与相纸'),
 ('print_y','印放黄色滤片偏移',0,-100,100,1,'印放与相纸'),
 ('print_m','印放品红滤片偏移',0,-100,100,1,'印放与相纸'),
 ('preflash','相纸预闪曝光',0,0,.5,.005,'印放与相纸'),
 ('paper_gamma','相纸曲线倍率',1,.5,2,.05,'印放与相纸'),
 ('paper_exhaustion','显影液耗竭',0,0,1,.05,'印放与相纸'),
 ('glare_percent','印片眩光 %',0,0,5,.05,'印放与相纸'),
 ('scan_softness','扫描柔化 px',0,0,3,.05,'扫描与输出'),
 ('scan_sharp_amount','扫描锐化量',0,0,2,.05,'扫描与输出'),
 ('scan_sharp_radius','扫描锐化半径 px',.7,.1,3,.05,'扫描与输出'),
 ('tone_strength','照片适配曲线强度',.5,0,1,.05,'照片适配'),
 ('color_strength','片种颜色强度',1,0,1,.05,'照片适配'),
]

def public_options():
 return [{'id':k,'label':n,'default':d,'min':lo,'max':hi,'step':step,'group':g} for k,n,d,lo,hi,step,g in FILM_OPTIONS]

def validate_film_options(body):
 import math
 result={}
 for key,title,default,lower,upper,step,group in FILM_OPTIONS:
  value=body.get(key,default)
  if type(value) not in (float,int) or not math.isfinite(value) or not lower<=value<=upper:raise ValueError(title+'超出允许范围。')
  result[key]=float(value)
 for key in ['grain','halation','scan_white_correction','scan_black_correction']:
  value=body.get(key,False)
  if type(value) is not bool:raise ValueError(key+'必须为开关。')
  result[key]=value
 for key,default,allowed in [('response_mode','photo_balanced',['photo_balanced','stock']),('color_mode','preserve',['preserve','stock']),
   ('process_mode','auto',['auto','print','film_scan']),('grain_model','structure_preserving',['structure_preserving','upstream'])]:
  value=body.get(key,default)
  if value not in allowed:raise ValueError('不支持的 '+key)
  result[key]=value
 seed=body.get('seed',20261103)
 if type(seed) is not int or not 0<=seed<2**32:raise ValueError('颗粒种子必须是0–4294967295的整数。')
 result['seed']=seed;result['max_edge']=body.get('max_edge',2048)
 if result['max_edge'] not in (1024,2048):raise ValueError('输出上限仅支持1024或2048。')
 return result
