"""Versioned authored PSF registry; the three historical generators stay frozen."""
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'work/camera_style_20261103'),str(ROOT/'work/camera_psf_styles_20261104')]
import style_psf as legacy
import authored_styles as expanded

STYLES={**legacy.STYLES,**expanded.STYLES}
at_field=legacy.at_field

def profile(style,n=1024):
    return legacy.profile(style,n) if style in legacy.STYLES else expanded.profile(style,n)

def public_styles():
    descriptions={
        'clean':'集中平稳的能量主体，连续边缘衰减；历史核原样保留。',
        'soft':'高斯型中心及长尾；同RMS下核心与尾部不同，历史核原样保留。',
        'vintage':'圆角六边形与轻微边缘能量增强；历史核原样保留。',
    }
    result=[]
    for key,meta in STYLES.items():
        result.append({'id':key,'name':meta['name'],
            'family':meta.get('family','历史自研'),
            'description':meta.get('description',descriptions.get(key,'')),
            'status':'解析自研 · 非实测复刻','samples':1024,'trained':False,
            'preview_url':'/references/studio/psf_expansion_20261104/kernels/'+key+'.png',
            'report_url':'/references/studio/psf_expansion_20261104/index.html',
            'scope':'中央光斑形状与能量；不等于完整镜头、场曲或炫光复刻'})
    return result
