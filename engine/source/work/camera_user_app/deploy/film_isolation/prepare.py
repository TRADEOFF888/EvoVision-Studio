"""Create isolated public converter + native compilation inputs for protected film processing."""
import argparse
import ast
from pathlib import Path
import shutil

HERE=Path(__file__).resolve().parent


def selected(source,names):
    tree=ast.parse(source)
    return '\n\n'.join(ast.get_source_segment(source,node) for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in names)


def prepare(app,target,public):
    root=app.resolve().parents[1]
    engine=root/'work/camera_studio_next'
    dest=target/'work/camera_studio_next'
    dest.mkdir(parents=True,exist_ok=True)
    app_out=target/'work/camera_user_app'
    app_out.mkdir(parents=True,exist_ok=True)
    old=(engine/'film_runtime.py').read_text('utf8')
    io=(HERE/'private/physical_io.py').read_text('utf8')
    io+='\nimport hashlib\nfrom PIL import Image\n'
    io+='\nCOMMIT="3bb2c2d2801ff68b92019cf1dbcbb133d60832bc"\nVERSION="0.3.4"\n'
    io+= selected(old,{'_fit','_save_png','srgb_encode','_sha','_json'})
    (dest/'film_runtime.py').write_text(io,encoding='utf8')
    v4=(engine/'film_v4_runtime.py').read_text('utf8')
    begin=v4.index('def build(')
    end=v4.index('@functools.lru_cache',begin)
    v4=v4[:begin]+'spectral=old.spectral\n\n'+v4[end:]
    effective="{k:dataclasses.asdict(getattr(params,k)) for k in ('camera','film_render','print_render','enlarger','scanner','io','settings')}"
    assert effective in v4
    v4=v4.replace(effective,'params')
    (dest/'film_v4_runtime.py').write_text(v4,encoding='utf8')
    runner=(app/'film_runner.py').read_text('utf8')
    runner=runner[:runner.index('from spektrafilm.model')] + runner[runner.index('_NODE_NAMES ='):]
    start=runner.index('@contextmanager')
    end=runner.index('def write(',start)
    runner=runner[:start]+'''@contextmanager
def user_film_job(job, report):
    seen=set()
    def notify(pct,phase,message):
        report(dict(progress=pct,phase_id=phase,message=message,phase_started_epoch=time.time()))
    def stage(phase,total,node):
        key=(phase,node)
        if key in seen:return
        title,start,end=_PASSES[phase]
        count=sum(1 for tag,_ in seen if tag==phase)
        seen.add(key)
        notify(start+count/total*(end-start),'film.'+phase+'.'+node,title+' · '+_NODE_NAMES.get(node,node))
    engine.old.on_stage=stage
    engine.old.work_directory=Path(os.environ.get('EVOVISION_FILM_SCRATCH',job['output_dir']))
    engine.old.base_y_file=None if job.get('native_only') else Path(job['output_dir'])/'stock_base_y.npy'
    original=engine.render_array
    def render(*args,**kwargs):
        result=original(*args,**kwargs)
        notify(.86,'film.write','写入胶片成片与诊断文件')
        return result
    engine.render_array=render
    try:
        notify(0,'film.start','启动光谱冲洗')
        yield
    finally:
        engine.render_array=original
        engine.old.on_stage=None
        if '--batch' not in sys.argv:engine.old.close()
\n\n'''+runner[end:]
    (app_out/'film_runner.py').write_text(runner,encoding='utf8')
    cli=public/'work/camera_studio_next/vendor/spektrafilm-cli'
    cli.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(HERE/'public/convert.py',cli/'convert.py')
    shutil.copyfile(engine/'vendor/spektrafilm/LICENSE',cli/'LICENSE')
    shutil.copyfile(HERE/'public/README.md',cli/'README.md')
    source=engine/'vendor/spektrafilm/src/spektrafilm/utils/fast_stats.py'
    third_party=public/'work/camera_studio_next/vendor/spektrafilm/src/spektrafilm/utils/fast_stats.py'
    third_party.parent.mkdir(parents=True,exist_ok=True)
    stats=source.read_text('utf8')
    marker='                    prob = (1.0 - p_val) ** n_val'
    assert stats.count(marker)==1
    stats=stats.replace(marker,'''                    # 2026-11-06: evaluate the inverse CDF on the opposite
                    # tail if its initial term underflows in float64.
                    flip = p_val > 0.5 and (1.0-p_val)**n_val < 2.2250738585072014e-308
                    if flip:
                        p_val = 1.0-p_val
'''+marker)
    marker='                    flat_result[i] = k - 1'
    assert stats.count(marker)==1
    stats=stats.replace(marker,'                    flat_result[i] = n_val - (k-1) if flip else k-1')
    third_party.write_text(stats,encoding='utf8')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for name in ('app','target','public'):p.add_argument(name,type=Path)
    a=p.parse_args()
    prepare(a.app,a.target,a.public)
