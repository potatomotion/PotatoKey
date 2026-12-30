"""A shelf of easing curves. It lives in Blender's config folder, so every file and every update shares it."""
import json
import math
import os
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path
import re
import bpy
from . import motion_tools as mt

FILE='potatokey_curves.json'
STARTER=[('缓起缓停',(.333,0,.667,1)),('快起慢停',(.2,0,0,1)),('慢起快停',(1,0,.8,1)),('中间急冲',(.8,0,.2,1)),
         ('急起缓停',(0,0,.35,1)),('缓起急停',(.65,0,1,1)),('冲过再回',(.3,0,.3,1.25)),('先退再冲',(.7,-.25,.7,1)),('匀速',(1/3,1/3,2/3,2/3))]
_cache=None


def path():
    return Path(bpy.utils.user_resource('CONFIG',create=True))/FILE

def clean(curve):
    x1,y1,x2,y2=(float(v) for v in curve)
    if not all(map(math.isfinite,(x1,y1,x2,y2))):raise ValueError('曲线数值无效')
    return (min(1.,max(0.,x1)),min(10.,max(-10.,y1)),min(1.,max(0.,x2)),min(10.,max(-10.,y2)))

def load():
    """[(name, (x1, y1, x2, y2)), …]. Another Blender window may have changed the file."""
    global _cache
    file=path()
    try:stamp=file.stat().st_mtime_ns
    except OSError:return list(STARTER)
    if _cache and _cache[0]==stamp:return list(_cache[1])
    try:
        data=json.loads(file.read_text('utf8'))
        rows=[(str(r['name']),clean(r['bezier'])) for r in data['curves']]
    except (ValueError,KeyError,TypeError,OSError):
        # Never write over a file that could not be read.
        try:file.replace(file.with_suffix('.broken.json'))
        except OSError:pass
        return list(STARTER)
    _cache=stamp,rows
    return list(rows)

def save(rows):
    global _cache
    file=path()
    temp=file.with_suffix('.tmp')
    body={'version':1,'curves':[{'name':n,'bezier':[round(v,4) for v in c]} for n,c in rows]}
    temp.write_text(json.dumps(body,ensure_ascii=False,indent=1),'utf8')
    os.replace(temp,file)
    _cache=None

def parse(text):
    found=re.findall(r'[-+]?(?:\d+\.?\d*|\.\d+)',text.replace('−','-').replace('，',','))
    if len(found)!=4:raise ValueError('请输入四个数，例如 0.28, 0, 0, 1')
    return clean(found)


@lru_cache(maxsize=512)
def samples(curve,speed,width=60,height=40):
    """[(time, value)] of the whole move, or its speed where 1 is the average, sampled as the graph editor does."""
    from . import cubic_samples
    x1,y1,x2,y2=(v*100 for v in curve)
    ts,vs=cubic_samples((0.,0.),(x1,y1),(x2,y2),(100.,100.),1.,speed,width,height)
    return tuple((a/100,b if speed else b/100) for a,b in zip(ts,vs))

def span(curve,speed):
    """Lowest and highest value or speed to show, handles included."""
    values=[v for _,v in samples(curve,speed)]
    if speed:return 0.,max(.01,*values)
    return min(0.,*values,curve[1],curve[3]),max(1.,*values,curve[1],curve[3])

def ends(curve):
    """Speed at the start and at the end."""
    x1,y1,x2,y2=curve
    pts=samples(curve,True)
    return y1/x1 if x1>.001 else pts[0][1],(1-y2)/(1-x2) if x2<.999 else pts[-1][1]

def grab(curve,key,t,v):
    """Move one handle of the speed graph: t across, v up."""
    x1,y1,x2,y2=curve
    if key=='p1':
        x1=max(.01,t)
        y1=v*x1
    else:
        x2=min(.99,t)
        y2=1-v*(1-x2)
    return clean((x1,y1,x2,y2))

def influence(curve,side,value):
    """Set one influence and keep the speed at that end."""
    if not math.isfinite(value):raise ValueError('曲线数值无效')
    value=min(1.,max(.01,value))
    a,b=ends(curve)
    return grab(curve,'p1',value,a) if side=='start' else clean((curve[0],curve[1],1-value,1-b*value))


def intervals(ids,count):
    pairs=[a for a,b in zip(ids,ids[1:]) if b==a+1]
    if pairs:return pairs
    # A single key stands for the segment after it, or before when it is the last.
    if len(ids)==1:return [min(ids[0],count-2)]
    return [j for j in ids if j+1<count]

def capture(view,ctx):
    """The easing of the selected segment that moves the most."""
    if not view.marked:raise ValueError('请先选中一段曲线两头的关键帧')
    best=None
    for fc,channel,ids,data in mt.key_groups(ctx.scene,view.marked,view.axes,True):
        if len(data)<2:continue
        for j in intervals(ids,len(data)):
            seg=mt.segment(data,j)
            if seg and (best is None or seg[3]>best[3]):best=seg
    if best is None:raise ValueError('该通道只有一帧，没有缓动曲线')
    if best[0][0]=='LINEAR' or best[3]<=1e-9:return (1/3,1/3,2/3,2/3) if best[0][0]=='LINEAR' else clean((best[1][0],0,1-best[2][0],1))
    if best[0][0]!='BEZIER':raise ValueError('这一段不是贝塞尔曲线，不能存')
    (_,(a,b),(c,d),_)=best
    return clean((a,b,1-c,1-d))

def hold(view,ctx):
    """The selected curves as they are, for a drag that may be cancelled."""
    from . import CHANNEL_ERRORS
    if not view.marked:return []
    try:return [(fc,data) for fc,_,_,data in mt.key_groups(ctx.scene,view.marked,view.axes)]
    except CHANNEL_ERRORS:return []

def let_go(view,ctx,held):
    for fc,data in held:
        mt.restore(fc,data)
        fc.id_data.update_tag()
    view.speed_view=view.value_view=None
    view.sync_handle()

def alike(a,b):
    """Whether two results of hold are the same keys and handles."""
    return len(a)==len(b) and all(len(p)==len(q) and all(k[3]==n[3] and all(math.isclose(u,v,rel_tol=1e-5,abs_tol=1e-4) for s,t in zip(k[:3],n[:3]) for u,v in zip(s,t))
        for k,n in zip(p,q)) for (_,p),(_,q) in zip(a,b))

def apply(view,ctx,curve,final=True,once=False):
    """Give the selected segments this easing. Not final: follow a handle without an undo step.
    Once: no undo step either when the segments had this easing already."""
    from . import path_keys,update_graph_curve,CHANNEL_ERRORS
    x1,y1,x2,y2=clean(curve)
    try:
        if not view.marked:raise ValueError('请先选中关键帧，再点应用')
        style=('BEZIER','AUTO',0.,0.,0.),(x1,y1),(1-x2,1-y2),1.
        if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
        before=hold(view,ctx) if once else None
        done=0
        with ExitStack() as undo:
            for fc,channel,ids,data in list(mt.key_groups(ctx.scene,view.marked,view.axes)):
                if len(data)<2:continue
                spans=intervals(ids,len(data))
                undo.callback(mt.restore,fc,data)
                for j in spans:mt.set_segment(fc.keyframe_points,j,style)
                update_graph_curve(fc,set(spans))
                fc.id_data.update_tag()
                done+=len(spans)
            if not done:raise ValueError('目标通道至少需要两个关键帧')
            undo.pop_all()
        if final:path_keys.seat_all(ctx.scene)
        view.speed_view=view.value_view=None
        view.sync_handle()
        if final and not (once and alike(before,hold(view,ctx))):bpy.ops.ed.undo_push(message='PotatoKey · 套用曲线')
        return True
    except CHANNEL_ERRORS as exc:
        if final:view.say(str(exc))
        return False
