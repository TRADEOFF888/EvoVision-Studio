"""Procedural image-space lens styles, independent of measured lens snapshots.

These are authored PSF distributions, not replicas of Canon/Cooke/ZEISS.
All pupils are centred and normalized to identical radial RMS. Near/far use
the same style so a depth-sign boundary cannot switch the shape abruptly.
"""
from pathlib import Path
import sys,math
import numpy as np
from scipy.integrate import cumulative_trapezoid
from scipy.stats import qmc
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'work/camera_unified_20261103'))
import unified_optics as optical

SCHEMA='authored_2d_psf_styles_v1'
STYLES={
 'clean':{'name':'清晰克制','power':4.,'rim':0.,'polygon':0.,'field_compression':.04,
          'description':'集中、平稳的光斑主体，边缘连续衰减；画面四周仅轻微变化。'},
 'soft':{'name':'柔和过渡','power':2.,'rim':0.,'polygon':0.,'field_compression':.02,
         'description':'高斯型中心与长尾，光斑向外平滑衰减；同RMS下仍有不同的核心与尾部。'},
 'vintage':{'name':'复古光斑','power':8.,'rim':.55,'polygon':.65,'field_compression':.23,
            'description':'圆角六边形，轻微边缘能量增强；四周沿径向适度压扁。'},
}

def _inverse_cdf(x,density,u):
 c=np.concatenate([[0.],cumulative_trapezoid(density,x)])
 c/=c[-1]
 return np.interp(u,c,x)

def center_pupils(style,n=1024):
 if style not in STYLES or n<16 or n&(n-1):raise ValueError('Known style and power-of-two samples >=16 required')
 s=STYLES[style]
 # Antithetic pairs give exact centrosymmetry. Shared deterministic Sobol
 # samples provide correspondence across fields, not repeated texel centres.
 uv=qmc.Sobol(2,scramble=True,seed=20261103).random_base2(int(math.log2(n))-1)
 theta=np.linspace(0,2*np.pi,32769)
 polygon=np.cos(np.pi/6)/np.cos((theta+np.pi/6)%(np.pi/3)-np.pi/6)
 boundary=(1-s['polygon'])+s['polygon']*polygon
 angle=_inverse_cdf(theta,boundary**2,uv[:,0])
 angle_boundary=np.interp(angle,theta,boundary)
 rho=np.linspace(0,np.log(1e10)**(1/s['power']),32769)
 intensity=np.exp(-rho**s['power'])*(1+s['rim']*np.exp(-.5*((rho-.88)/.10)**2))
 radial=_inverse_cdf(rho,rho*intensity,uv[:,1])*angle_boundary
 xy=np.stack([np.cos(angle)*radial,np.sin(angle)*radial],-1)
 xy=np.concatenate([xy,-xy])
 xy/=np.sqrt(np.mean(np.sum(xy*xy,-1)))
 return xy.astype(np.float32)

def profile(style,n=1024):
 points=center_pupils(style,n);s=STYLES[style]
 bank=np.empty((n,2,3,3,2),np.float32)
 for y in range(3):
  for x in range(3):
   f=np.array([x-1,y-1],np.float64);strength=float(np.dot(f,f)/2)
   radial=f/np.linalg.norm(f) if strength else np.array([1.,0.])
   matrix=np.eye(2)-s['field_compression']*strength*np.outer(radial,radial)
   p=points@matrix.T;p-=p.mean(0);p/=np.sqrt(np.mean(np.sum(p*p,-1)))
   bank[:,:,y,x]=p[:,None]
 coef,lower=optical.field_coefficients(bank)
 meta={'schema':SCHEMA,'style_id':style,**s,'samples':n,'unit_shapes_sha256':optical.array_sha(bank),
       'code_sha256':optical.sha(__file__),'native_lens_sample_extraction':False,'trained_model_used':False,
       'unit_energy':True,'nonnegative_intensity':True,'same_RGB_kernel':True,'centred':True,
       'RMS_gauge':'radial RMS, exactly normalized at every destination by the shared 2D operator',
       'near_far_shapes_identical':True,'sample_rule':'continuous analytic radial CDF, antithetic Sobol, finite tail at exp(-r^p)=1e-10',
       'reference_lens_replication_claimed':False}
 return {'unit_shapes':bank,'field_rms_coefficients':coef,'field_squared_rms_lower_bound':lower},meta

def at_field(profile,fx,fy,side=0):
 p=profile['unit_shapes'][:,side];x=np.clip(fx+1,0,2);y=np.clip(fy+1,0,2)
 ix=min(int(x),1);iy=min(int(y),1);u=x-ix;v=y-iy
 q=(p[:,iy,ix]*(1-u)+p[:,iy,ix+1]*u)*(1-v)+(p[:,iy+1,ix]*(1-u)+p[:,iy+1,ix+1]*u)*v
 q=q.astype(np.float64);q-=q.mean(0);q/=np.sqrt(np.mean(np.sum(q*q,-1)))
 return q
