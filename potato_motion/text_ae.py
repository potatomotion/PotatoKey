"""Text animation to and from After Effects.

PotatoDrop carries the numbers: names, units and signs are AE's own on the way,
so the panel only has to read or write properties. Everything about how the two
programs differ is decided here.

A value travels as {'v': value} or, when it moves, {'k': [{'t': seconds, 'v': value,
'l': side, 'r': side}]}. A side is None (linear), 'hold', or one [speed, influence]
per component, in AE units. 'baked' marks keys that were sampled frame by frame.
"""
import bpy, json, math, os, struct

from . import text_anim as T
from .text_build import UNITS,BASIS,MODES,SHAPES,TRACK,RANGE,CELL,GROUPING,ORDER

VERSION=1
UNIT=.01                 # One AE pixel in Blender units.
DEG=math.pi/180
LIMIT=1296               # The largest font size AE takes.

# AE property: (our setting, component or None for all, one AE unit in ours per component)
D=UNIT
PROPS={
 'ADBE Text Anchor Point 3D':('anchor',None,(D,-D,-D)),
 'ADBE Text Position 3D':('position',None,(D,-D,-D)),
 'ADBE Text Scale 3D':('scale',None,(1,1,1)),
 'ADBE Text Skew':('skew',None,DEG),
 'ADBE Text Skew Axis':('skew_axis',None,DEG),
 'ADBE Text Rotation X':('rotation',0,DEG),
 'ADBE Text Rotation Y':('rotation',1,-DEG),
 'ADBE Text Rotation':('rotation',2,-DEG),
 'ADBE Text Opacity':('opacity',None,1),
 'ADBE Text Fill Color':('fill_color',None,'color'),
 'ADBE Text Fill Hue':('fill_hue',None,DEG),
 'ADBE Text Fill Saturation':('fill_sat',None,1),
 'ADBE Text Fill Brightness':('fill_val',None,1),
 'ADBE Text Fill Opacity':('fill_opacity',None,1),
 'ADBE Text Stroke Color':('stroke_color',None,'color'),
 'ADBE Text Stroke Hue':('stroke_hue',None,DEG),
 'ADBE Text Stroke Saturation':('stroke_sat',None,1),
 'ADBE Text Stroke Brightness':('stroke_val',None,1),
 'ADBE Text Stroke Opacity':('stroke_opacity',None,1),
 'ADBE Text Stroke Width':('stroke_width',None,D),
 'ADBE Text Line Anchor':('line_anchor',None,1),
 'ADBE Text Line Spacing':('line_spacing',None,(D,D)),
 'ADBE Text Track Type':('track_type',None,TRACK),
 'ADBE Text Tracking Amount':('track',None,D),
 'ADBE Text Character Change Type':('char_align',None,CELL),
 'ADBE Text Character Range':('char_range',None,RANGE),
 'ADBE Text Character Replace':('char_value',None,1),
 'ADBE Text Character Offset':('char_offset',None,1),
}
KINDS={
 'range':('ADBE Text Selector',{
  'ADBE Text Percent Start':('start',None,1),'ADBE Text Percent End':('end',None,1),'ADBE Text Percent Offset':('offset',None,1),
  'ADBE Text Index Start':('istart',None,1),'ADBE Text Index End':('iend',None,1),'ADBE Text Index Offset':('ioffset',None,1),
  'ADBE Text Range Units':('units',None,UNITS),'ADBE Text Range Type2':('on',None,BASIS),'ADBE Text Selector Mode':('mode',None,MODES),
  'ADBE Text Selector Max Amount':('amount',None,1),'ADBE Text Range Shape':('shape',None,SHAPES),'ADBE Text Selector Smoothness':('smooth',None,1),
  'ADBE Text Levels Max Ease':('high',None,1),'ADBE Text Levels Min Ease':('low',None,1),
  'ADBE Text Randomize Order':('random',None,bool),'ADBE Text Random Seed':('seed',None,int)}),
 'wiggly':('ADBE Text Wiggly Selector',{
  'ADBE Text Selector Mode':('mode',None,MODES),'ADBE Text Wiggly Max Amount':('max',None,1),'ADBE Text Wiggly Min Amount':('min',None,1),
  'ADBE Text Range Type2':('on',None,BASIS),'ADBE Text Temporal Freq':('freq',None,1),'ADBE Text Character Correlation':('corr',None,1),
  'ADBE Text Temporal Phase':('tphase',None,DEG),'ADBE Text Spatial Phase':('sphase',None,DEG),
  'ADBE Text Wiggly Lock Dim':('lock',None,bool),'ADBE Text Wiggly Random Seed':('seed',None,int)}),
 'expression':('ADBE Text Expressible Selector',{'ADBE Text Range Type2':('on',None,BASIS)}),
}
MORE={
 'ADBE Text Anchor Point Option':('group',None,GROUPING),
}
PATH={
 'ADBE Text Reverse Path':('reverse',None,bool),'ADBE Text Perpendicular To Path':('upright',None,bool),
 'ADBE Text Force Align Path':('force',None,bool),'ADBE Text First Margin':('first',None,D),'ADBE Text Last Margin':('last',None,D),
}


# What AE lets these values be.
LIMITS={'start':(-100,100),'end':(-100,100),'offset':(-100,100),'amount':(-100,100),'smooth':(0,100),'high':(-100,100),'low':(-100,100),
        'max':(-100,100),'min':(-100,100),'corr':(0,100),'skew':(-70*DEG,70*DEG),'line_anchor':(0,100),
        **{a+b:c for a in ('','fill_','stroke_') for b,c in (('opacity',(0,100)),('sat',(-100,100)),('val',(-100,100)))}}

def linear(c):return c/12.92 if c<=.04045 else ((c+.055)/1.055)**2.4
def display(c):return c*12.92 if c<=.0031308 else 1.055*c**(1/2.4)-.055


# ---- fonts

def _tables(path,want):
    """The first font of a file, as {tag: bytes}."""
    out={}
    with open(path,'rb') as f:
        head=f.read(16)
        at=struct.unpack('>I',head[12:16])[0] if head[:4]==b'ttcf' else 0
        f.seek(at)
        count=struct.unpack('>4xH6x',f.read(12))[0]
        for tag,_,pos,size in struct.iter_unpack('>4sIII',f.read(16*count)):
            if tag.decode('latin1') in want:out[tag.decode('latin1')]=(pos,size)
        for tag,(pos,size) in out.items():
            f.seek(pos)
            out[tag]=f.read(size)
    return out

def _file(font):
    if not font or font.filepath=='<builtin>':return None
    path=bpy.path.abspath(font.filepath,library=font.library)
    return path if os.path.isfile(path) else None

_known={}
def _font(font):
    """(PostScript name, Blender size of a 1 unit em). Blender scales a font by its whole bounding box."""
    path=_file(font)
    data=None
    if not path and font and font.packed_file:
        import tempfile
        path=os.path.join(tempfile.gettempdir(),'pk_font_%d.bin'%os.getpid())
        with open(path,'wb') as f:f.write(font.packed_file.data)
        data=path
    if not path:return None,1.36426
    key=(path,os.path.getmtime(path),os.path.getsize(path))
    if key not in _known or data:
        name,ratio=None,1.36426
        try:
            t=_tables(path,('head','name'))
            em,x0,y0,x1,y1=struct.unpack('>18xH16x4h',t['head'][:44])
            ratio=(y1-y0)/em
            raw=t['name']
            count,start=struct.unpack('>2xHH',raw[:6])
            for row in struct.iter_unpack('>6H',raw[6:6+12*count]):
                if row[3]==6:
                    text=raw[start+row[5]:start+row[5]+row[4]].decode('utf-16-be' if row[0] in (0,3) else 'latin1','ignore')
                    if text:name=text
                    if row[0]==3:break
        except (KeyError,struct.error,OSError,ZeroDivisionError):pass
        _known[key]=name,ratio
    if data:
        try:os.remove(data)
        except OSError:pass
    return _known[key]


# ---- keys: AE to Blender

def _hold_jumps(keys):
    """AE jumps at the start of a segment whose next key arrives on hold."""
    out=[]
    for k,after in zip(keys,keys[1:]+[{}]):
        if after.get('l')=='hold' and k.get('r')!='hold':
            out+=[dict(k,r='hold'),dict(t=k['t']+.0005,v=after['v'],l=None,r='hold')]
        else:out.append(k)
    return out

def _split(p,u):
    """Two halves of a cubic given as four (x, y) points."""
    mix=lambda a,b:(a[0]+(b[0]-a[0])*u,a[1]+(b[1]-a[1])*u)
    a,b,c=mix(p[0],p[1]),mix(p[1],p[2]),mix(p[2],p[3])
    d,e=mix(a,b),mix(b,c)
    m=mix(d,e)
    return [p[0],a,d,m],[m,e,c,p[3]]

def _write(ob,path,index,points):
    """points: [(x, y, segment)], segment None at the end, 'hold', 'linear' or two handle points."""
    ob.keyframe_insert(path,index=index,frame=points[0][0])
    fc=next(c for c in T._curves(ob) if c.data_path==path and c.array_index==max(0,index))
    rows=fc.keyframe_points
    rows.clear()
    rows.add(len(points))
    for k,(x,y,_) in zip(rows,points):
        k.co=x,y
        k.interpolation='LINEAR'
        k.handle_left_type=k.handle_right_type='FREE'
    for i,(x,y,seg) in enumerate(points):
        k=rows[i]
        k.handle_left,k.handle_right=(x-1,y),(x+1,y)
    for i,(x,y,seg) in enumerate(points[:-1]):
        if seg=='hold':rows[i].interpolation='CONSTANT'
        elif seg!='linear':
            rows[i].interpolation='BEZIER'
            rows[i].handle_right,rows[i+1].handle_left=seg
    if points[-1][2]=='hold':rows[-1].interpolation='CONSTANT'
    fc.update()
    return fc

def _span(a,b,k,kind,count):
    """How far the value travels for AE's speed: one number for positions and colors, else per component."""
    if kind=='color':return 255*math.dist(a['v'][:3],b['v'][:3])
    if kind=='path':return math.dist(a['v'],b['v'])
    return b['v'][k]-a['v'][k]

def _keys_in(ob,path,index,keys,k,convert,kind,frame):
    """One component of an AE property as an F-Curve."""
    pts=[]
    for a,b in zip(keys,keys[1:]):
        x0,x1=frame(a['t']),frame(b['t'])
        y0,y1=convert(a['v'][k]),convert(b['v'][k])
        if a.get('r')=='hold':
            pts.append((x0,y0,'hold'))
            continue
        if not isinstance(a.get('r'),list) and not isinstance(b.get('l'),list):
            pts.append((x0,y0,'linear'))
            continue
        span=_span(a,b,k,kind,len(a['v']))
        def side(ease):
            if not isinstance(ease,list):return 1/3,1/3
            speed,influence=ease[min(k,len(ease)-1)]
            wide=max(.001,min(1,influence/100))
            if kind=='value' and abs(span)<1e-9:
                # Nothing to travel, yet the ease can still swing out and back.
                return wide,speed*(b['t']-a['t'])*wide,True
            return wide,(speed*(b['t']-a['t'])/span if abs(span)>1e-9 else 0)*wide
        def place(ease,x,y,sign):
            wide,rise,*own=side(ease)
            return x+sign*wide*(x1-x0),y+sign*(rise*(convert(1)-convert(0)) if own else rise*(y1-y0))
        cubic=[(x0,y0),place(a.get('r'),x0,y0,1),place(b.get('l'),x1,y1,-1),(x1,y1)]
        pts.append((x0,y0,(cubic[1],cubic[2])))
    last=keys[-1]
    pts.append((frame(last['t']),convert(last['v'][k]),'hold' if last.get('r')=='hold' else None))
    return _write(ob,path,index,pts)

def _thin(rows,tolerance):
    """Drop sampled keys that a straight line between their neighbours already gives."""
    keep=[0]
    i=0
    while i<len(rows)-1:
        j=i+1
        while j+1<len(rows):
            (x0,a),(x1,b)=rows[i],rows[j+1]
            if any(abs(a[k]+(b[k]-a[k])*(rows[m][0]-x0)/(x1-x0)-rows[m][1][k])>tolerance for m in range(i+1,j+1) for k in range(len(a))):break
            j+=1
        keep.append(j)
        i=j
    return [rows[i] for i in keep]


class _In:
    def __init__(self,ob,mod,frame,warnings):
        self.ob,self.mod,self.frame,self.warnings=ob,mod,frame,warnings
        self.baked=False
    def put(self,ident,rule,data):
        """An AE value, still or moving, on one of our inputs."""
        _,part,unit=rule
        h=T.holder(self.mod,ident)
        vec=lambda v:list(v) if isinstance(v,(list,tuple)) else [v]
        if isinstance(unit,tuple) and isinstance(unit[0],str):       # A menu.
            h.value=unit[max(0,min(len(unit)-1,int(round(vec(self.first(data))[0]))-1))]
            return
        if unit is bool or unit is int:
            h.value=unit(round(vec(self.first(data))[0]))
            return
        def maker(k):
            if unit=='color':return linear
            s=unit[k] if isinstance(unit,tuple) else unit
            return lambda v:v*s
        value=vec(self.first(data))
        size=3 if unit=='color' else len(unit) if isinstance(unit,tuple) else 1
        value=(value+[0,0,0])[:size]
        done=[maker(k)(v) for k,v in enumerate(value)]
        if part is not None:h.value[part]=done[0]
        elif unit=='color':h.value=(*done,1.)
        elif isinstance(unit,tuple):h.value=(*done,*list(h.value)[len(done):])
        else:h.value=done[0]
        keys=[dict(k,v=vec(k['v'])) for k in data.get('k') or []]
        if not keys:return
        path=T.value_path(self.mod,ident)
        if data.get('baked'):
            self.baked=True
            rows=_thin([(k['t'],k['v']) for k in keys],1e-4*max(1,*(abs(x) for k in keys for x in k['v'])))
            keys=[dict(t=t,v=v) for t,v in rows]
        keys=_hold_jumps(keys)
        kind='color' if unit=='color' else 'path' if self.spatial(rule) else 'value'
        for k in range(size):
            if len(keys)>1 and size>1 and all(abs(a['v'][k]-keys[0]['v'][k])<1e-9 for a in keys) and k:continue
            index=part if part is not None else k if size>1 else -1
            _keys_in(self.ob,path,index,keys,k,maker(k),kind,self.frame)
    @staticmethod
    def first(data):return data['v'] if data.get('v') is not None else data['k'][0]['v']
    @staticmethod
    def spatial(rule):return rule[0] in ('anchor','position') and rule[2]==(D,-D,-D)


def apply(ob,data,scene=None,clock=None,warnings=None,collection=None):
    """Rebuild an AE text layer on a Blender text object. The object keeps its transform."""
    warnings=[] if warnings is None else warnings
    scene=scene or bpy.context.scene
    clock=clock or scene
    if data.get('version',0)>VERSION:warnings.append(ob.name+'：文字动画来自更新的版本，部分内容可能缺失')
    fps=clock.render.fps/clock.render.fps_base
    frame=lambda t:clock.frame_start+t*fps
    cu,doc=ob.data,data.get('doc') or {}
    _,ratio=_font(cu.font)
    size=doc['size']
    cu.size=size*UNIT*ratio
    cu.align_y='TOP_BASELINE'
    cu.space_character=max(0,min(10,1+2*doc.get('tracking',0)/1000/ratio))
    leading=doc.get('leading')
    cu.space_line=max(0,min(10,(leading/size if leading else 1.2)/ratio))
    if doc.get('italic'):cu.shear=.2126
    if doc.get('font') and _file(cu.font):cu['_pm_ae_font']=json.dumps([doc['font'],_file(cu.font)])
    box=doc.get('box')
    if box:
        cu.text_boxes[0].width=box[0]*UNIT
        cu.text_boxes[0].x=box[1]*UNIT
        cu.text_boxes[0].y=-box[2]*UNIT
    rows=data.get('animators') or []
    known=[(a,[p for p in a.get('props') or [] if p[0] in PROPS],[(s,next((k for k,v in KINDS.items() if v[0]==s.get('kind')),None)) for s in a.get('selectors') or []]) for a in rows]
    stroke=doc.get('stroke')
    source=data.get('source') or []
    masks=data.get('path')
    kern=doc.get('kern')
    def change(spec):
        if kern:
            cuts=doc.get('breaks') or []
            spec['kern']=dict(auto=bool(kern.get('auto')),**{'for':cut(words(doc.get('text') or ''),cuts),'set':{str(k+sum(b<=k for b in cuts)):v/1000 for k,v in kern.get('set') or []}})
        for (a,props,sels) in known:
            keys=[]
            for name,_ in props:
                for key in T.ALONG.get(PROPS[name][0],(PROPS[name][0],)):
                    if key not in keys:keys.append(key)
            row={'id':T._next(spec),'name':str(a.get('name') or '动画制作工具')[:60],'on':a.get('on') is not False,'props':dict.fromkeys(keys,''),'selectors':[]}
            rest=[p for p in a.get('props') or [] if p[0] not in PROPS]
            if rest:row['extra']=rest       # Not shown here, but handed back to AE.
            spec['animators'].append(row)
            for s,kind in sels:
                if not kind:continue
                new=T.new_selector(spec,kind)
                new['name']=str(s.get('name') or new['name'])[:60]
                new['on']=s.get('on') is not False
                if kind=='expression':new['code']=str(s.get('code') or '')
                row['selectors'].append(new)
        if source:spec['texts']=['']*len(source)
    whole={}
    def lines(row):
        """The words with AE's own line ends in a box. What AE had is kept for the way back."""
        text=words(row['text'])
        out=cut(text,row.get('breaks') or [])
        if out!=text:whole[out]=text
        return out
    if source:ob.data.body=lines(source[0])
    elif doc.get('breaks'):
        flags=[f.material_index for f in cu.body_format[:len(cu.body)]]
        if len(flags)==len(words(doc['text'])):
            cu.body=lines(doc)
            for k,n in enumerate(flags):cu.body_format[k+sum(b<=k for b in doc['breaks'])].material_index=n
    T.edit(ob,change)
    mod=T.modifier(ob)
    spec=T.spec_of(mod.node_group)
    zero=T.holder(mod,spec['mirror']['zero'])
    zero.value=clock.frame_start/fps
    into=_In(ob,mod,frame,warnings)
    for (a,props,sels),row in zip(known,spec['animators']):
        for name,value in props:into.put(row['props'][PROPS[name][0]],PROPS[name],value)
        for (s,kind),new in zip([x for x in sels if x[1]],row['selectors']):
            table=KINDS[kind][1]
            for name,value in s.get('props') or []:
                if name in table:into.put(new['props'][table[name][0]],table[name],value)
            if kind=='expression':
                from . import text_expr
                why=text_expr.problem(new['code'] or text_expr.DEFAULT)
                if why:warnings.append(f"{ob.name}：{new['name']} 的表达式暂不支持（{why}），已保留原文")
        lost=[n for n,_ in a.get('props') or [] if n not in PROPS]
        if 'ADBE Text Blur' in lost:warnings.append(ob.name+'：逐字模糊在 Blender 里不显示，数值已保留，传回 AE 仍然有效')
        far=next((v for n,v in a.get('props') or [] if n=='ADBE Text Character Offset'),{})
        if any(abs(v or 0)>T.REACH for v in [far.get('v'),*(k['v'] for k in far.get('k') or [])]) and any(not words(x).isascii() for x in ([r['text'] for r in source] or [ob.data.body])):
            warnings.append(f'{ob.name}：中文的字符位移在 Blender 里最多换到前后 {T.REACH} 个字，超出部分显示的字会和 AE 不同，数值不受影响')
        if any('3DText' in n for n in lost):warnings.append(ob.name+'：AE 三维文字的材质动画未显示')
    more=spec['more']
    for name,value in data.get('more') or []:
        if name in MORE:into.put(more[MORE[name][0]],MORE[name],value)
        elif name=='ADBE Text Anchor Point Align':
            for k,key in enumerate(('group_x','group_y')):
                part={'v':value['v'][k]} if value.get('v') is not None else {}
                if value.get('k'):
                    part['k']=[dict(p,v=p['v'][k],**{s:([p[s][min(k,len(p[s])-1)]] if isinstance(p.get(s),list) else p.get(s)) for s in ('l','r')}) for p in value['k']]
                    part['baked']=value.get('baked')
                into.put(more[key],(key,None,1),part)
        elif name=='ADBE Text Character Blend Mode' and value['v']!=1:warnings.append(ob.name+'：字符间混合模式未传输')
    order=next((v['v'] for n,v in data.get('more') or [] if n=='ADBE Text Render Order'),1)
    if stroke:
        T.holder(mod,more['stroke']).value=stroke['width']*UNIT
        T.holder(mod,more['stroke_color']).value=(*(linear(c) for c in stroke['color'][:3]),1)
        T.holder(mod,more['order']).value=ORDER[1 if order==3 or order==1 and stroke.get('over') else 0]
    if masks:
        guide=path_object(ob,masks,collection)
        T.holder(mod,spec['path']['path']).value=guide
        for name,value in masks.get('props') or []:
            if name in PATH:into.put(spec['path'][PATH[name][0]],PATH[name],value)
        if masks.get('moves'):warnings.append(ob.name+'：路径本身的形变只保留当前帧')
    if source:
        for ident,row in zip(spec['texts'],source):T.holder(mod,ident).value=lines(row)
        if len(source)>1 or source[0].get('t') is not None:
            _write(ob,T.value_path(mod,spec['text']['text']),-1,[(frame(k.get('t') or 0),n,'hold') for n,k in enumerate(source)])
        ob.data[T.SHOWN]=T.index_of(mod,spec,scene)
        T.holder(mod,spec['text']['text']).value=ob.data[T.SHOWN]
        ob.data.body=lines(source[ob.data[T.SHOWN]])
        # Characters that only appear later need their place in the scramble table too.
        T.edit(ob,lambda spec:None,False)
        mod=T.modifier(ob)
    if whole:cu[LINES]=json.dumps(whole,ensure_ascii=False)
    T.sync(ob,mod,True,scene)
    if into.baked:warnings.append(ob.name+'：带表达式或弯曲路径的文字属性按逐帧数值导入')
    ob.update_tag()
    return mod

LINES='_pm_ae_lines'
def cut(text,places):
    out,at='',0
    for p in places:
        out+=text[at:p]+'\n'
        at=p
    return out+text[at:]

def uncut(cu,text):
    """(the words as AE had them, the places of the line ends that were added)"""
    try:old=json.loads(cu.get(LINES) or '{}').get(text)
    except ValueError:old=None
    if old is None:return text,()
    added,k=[],0
    for i,ch in enumerate(text):
        if k<len(old) and old[k]==ch:k+=1
        else:added.append(i)
    return old,added

def words(s):return s.replace('\r\n','\n').replace('\r','\n').replace('\x03','\n')

def path_object(ob,data,collection=None):
    """The AE mask the text runs along, as a curve that moves with the text."""
    cu=bpy.data.curves.new(ob.name+' 路径','CURVE')
    cu.dimensions='3D'
    cu.resolution_u=24
    sp=cu.splines.new('BEZIER')
    pts=data['points']
    sp.bezier_points.add(len(pts)-1)
    to=lambda x,y:(x*UNIT,-y*UNIT,0)
    for p,(v,i,o) in zip(sp.bezier_points,pts):
        p.handle_left_type=p.handle_right_type='FREE'
        p.co=to(*v)
        p.handle_left,p.handle_right=to(v[0]+i[0],v[1]+i[1]),to(v[0]+o[0],v[1]+o[1])
    sp.use_cyclic_u=bool(data.get('closed'))
    guide=bpy.data.objects.new(ob.name+' 路径',cu)
    guide.hide_render=True
    guide.parent=ob
    for col in ([collection] if collection else ob.users_collection):col.objects.link(guide)
    return guide


# ---- Blender to AE

class _Out:
    def __init__(self,ob,mod,fps,start,end,scale):
        self.ob,self.mod,self.fps,self.start,self.end,self.scale=ob,mod,fps,start,end,scale
        self.curves={}
        for fc in T._curves(ob):
            if not fc.mute and not fc.is_empty:self.curves.setdefault(fc.data_path,{})[fc.array_index]=fc
        self.driven={d.data_path for d in ob.animation_data.drivers} if ob.animation_data else set()
        self.baked=False
    def time(self,x):return (x-self.start)/self.fps

    def segments(self,fc):
        """[(x, y, segment)] with the handles Blender really uses, or None for what AE has no curve for."""
        if fc.modifiers or fc.sampled_points:return None
        pts=fc.keyframe_points
        out=[]
        for i,a in enumerate(pts):
            if i==len(pts)-1:
                out.append((a.co.x,a.co.y,'hold' if a.interpolation=='CONSTANT' else None))
                break
            b=pts[i+1]
            if a.interpolation=='CONSTANT':seg='hold'
            elif a.interpolation=='LINEAR':seg='linear'
            elif a.interpolation=='BEZIER':
                x0,x1=a.co.x,b.co.x
                h1,h2=[a.handle_right.x-x0,a.handle_right.y-a.co.y],[x1-b.handle_left.x,b.co.y-b.handle_left.y]
                # A handle ends with its segment. Two of them may pass each other, as in AE.
                for h in (h1,h2):
                    if h[0]>x1-x0:h[1]*=(x1-x0)/h[0]
                    h[0]=max(0,min(x1-x0,h[0]))
                seg=((x0+h1[0],a.co.y+h1[1]),(x1-h2[0],b.co.y-h2[1]))
            else:return None
            out.append((a.co.x,a.co.y,seg))
        if fc.extrapolation=='LINEAR' and len(pts)>1:return None
        return out

    def at(self,rows,times):
        """The same curve with a key at every one of these times."""
        rows=list(rows)
        for t in times:
            if any(abs(r[0]-t)<1e-4 for r in rows):continue
            if t<rows[0][0]:
                rows.insert(0,(t,rows[0][1],'hold'))
                continue
            if t>rows[-1][0]:
                rows.append((t,rows[-1][1],None))
                rows[-2]=(*rows[-2][:2],'hold')
                continue
            i=next(i for i in range(len(rows)-1) if rows[i][0]<t<rows[i+1][0])
            (x0,y0,seg),(x1,y1,_)=rows[i],rows[i+1]
            if seg=='hold':rows.insert(i+1,(t,y0,'hold'))
            elif seg=='linear':rows.insert(i+1,(t,y0+(y1-y0)*(t-x0)/(x1-x0),'linear'))
            else:
                cubic=[(x0,y0),*seg,(x1,y1)]
                lo,hi=0.,1.
                for _ in range(50):
                    u=(lo+hi)/2
                    if _split(cubic,u)[0][3][0]<t:lo=u
                    else:hi=u
                one,two=_split(cubic,(lo+hi)/2)
                rows[i:i+1]=[(x0,y0,(one[1],one[2])),(t,two[0][1],(two[1],two[2]))]
        return rows

    def capped(self,rows,low,high):
        """Keys beyond what AE takes stop at the limit, at the moment the curve reaches it."""
        if all(low<=r[1]<=high for r in rows):return rows
        cap=lambda y:max(low,min(high,y))
        def y(a,b,x):
            if a[2]=='hold':return a[1]
            if a[2]=='linear':return a[1]+(b[1]-a[1])*(x-a[0])/(b[0]-a[0])
            return self.at([a,b],[x])[1][1]
        cross=[]
        for a,b in zip(rows,rows[1:]):
            if a[2]=='hold' or a[1]==b[1]:continue
            spots=[a[0]+(b[0]-a[0])*k/48 for k in range(49)]
            seen=[a[1],*(y(a,b,x) for x in spots[1:-1]),b[1]]
            for x0,x1,y0,y1 in zip(spots,spots[1:],seen,seen[1:]):
                for edge in (low,high):
                    if (y0-edge)*(y1-edge)<0:cross.append(x0+(x1-x0)*(edge-y0)/(y1-y0))
        rows=self.at(rows,sorted(cross))
        out=[]
        for a,b in zip(rows,rows[1:]+[None]):
            seg=a[2]
            if b and seg!='hold' and not low-1e-6<=y(a,b,(a[0]+b[0])/2)<=high+1e-6:seg='linear'
            out.append((a[0],cap(a[1]),seg))
        return out

    def take(self,ident,rule,kind=None):
        """One of our inputs as an AE value."""
        _,part,unit=rule
        h=T.holder(self.mod,ident)
        value=h.value
        if isinstance(unit,tuple) and isinstance(unit[0],str):return {'v':unit.index(value)+1 if value in unit else 1}
        if unit is bool or unit is int:return {'v':int(value)}
        scaled=(rule[2] is D or isinstance(rule[2],tuple) and rule[2][0]==D) and self.scale or 1
        def maker(k):
            if unit=='color':return display
            s=unit[k] if isinstance(unit,tuple) else unit
            return lambda v:v/s*scaled
        size=3 if unit=='color' else len(unit) if isinstance(unit,tuple) else 1
        axes=[part] if part is not None else list(range(size)) if size>1 else [0]
        still=[value[a] if hasattr(value,'__len__') else value for a in axes]
        path=T.value_path(self.mod,ident)
        curves=self.curves.get(path,{})
        curves=[curves.get(a) for a in axes]
        now=[maker(k)(v) for k,v in enumerate(still)]
        one=lambda v:v[0] if size==1 or part is not None else v
        if path in self.driven or self.ob.animation_data and self.ob.animation_data.nla_tracks:
            return self.sample(path,axes,maker,one,None)
        if not any(curves):return {'v':one(now)}
        kind='color' if unit=='color' else 'path' if _In.spatial(rule) else 'value'
        rows=[self.segments(fc) if fc else [(0,v,None)] for fc,v in zip(curves,still)]
        if None in rows:return self.sample(path,axes,maker,one,curves)
        if len(rows)==1 and rule[0] in LIMITS:rows=[self.capped(rows[0],*LIMITS[rule[0]])]
        times=sorted({r[0] for row,fc in zip(rows,curves) if fc for r in row})
        times=[t for i,t in enumerate(times) if not i or t-times[i-1]>1e-3]
        rows=[self.at(row,times) if fc else [(t,v,'linear') for t in times] for row,fc,v in zip(rows,curves,still)]
        keys=[dict(t=self.time(t),v=[maker(k)(row[i][1]) for k,row in enumerate(rows)],l=None,r=None) for i,t in enumerate(times)]
        for i in range(len(times)):
            segs=[row[i][2] for row in rows]
            if i==len(times)-1:
                if any(s=='hold' for s in segs):keys[i]['r']='hold'
                break
            moves=[abs(keys[i]['v'][k]-keys[i+1]['v'][k])>1e-9 for k in range(len(rows))]
            held=[s=='hold' for s in segs]
            busy=[k for k in range(len(rows)) if curves[k] and (moves[k] or not isinstance(segs[k],str))]
            if held and all(h or not curves[k] for k,h in enumerate(held)):
                keys[i]['r']='hold'
                keys[i+1]['l']='hold'
                continue
            if any(held[k] and moves[k] for k in range(len(rows))):return self.sample(path,axes,maker,one,curves)
            if all(segs[k]=='linear' for k in busy):continue
            span=times[i+1]-times[i]
            sides=[]
            for k,row in enumerate(rows):
                y0,y1=row[i][1],row[i+1][1]
                seg=segs[k]
                if isinstance(seg,str) or not curves[k]:seg=((times[i]+span/3,y0+(y1-y0)/3),(times[i+1]-span/3,y1-(y1-y0)/3))
                w1,w2=max(.001,(seg[0][0]-times[i])/span),max(.001,(times[i+1]-seg[1][0])/span)
                if kind=='value':
                    f=lambda y,k=k:maker(k)(y)-maker(k)(0)
                    sides.append((w1,f(seg[0][1]-y0)/w1,w2,f(y1-seg[1][1])/w2))
                else:sides.append((w1,(seg[0][1]-y0)/(y1-y0)/w1 if y1!=y0 else None,w2,(y1-seg[1][1])/(y1-y0)/w2 if y1!=y0 else None))
            seconds=span/self.fps
            if kind=='value':
                keys[i]['r']=[[s[1]/seconds,min(100,s[0]*100)] for s in sides]
                keys[i+1]['l']=[[s[3]/seconds,min(100,s[2]*100)] for s in sides]
                continue
            # One ease drives every component of a position or a color.
            lead=[sides[k] for k in busy if moves[k]]
            if not lead or any(s[1] is None for s in lead) or any(abs(a-b)>2e-3 for s in lead for a,b in zip(s,lead[0])):
                if not lead and not any(not isinstance(segs[k],str) and max(abs(p[1]-rows[k][i][1]) for p in segs[k])>1e-7 for k in busy):continue
                return self.sample(path,axes,maker,one,curves)
            way=math.dist(keys[i]['v'],keys[i+1]['v'])*(255 if kind=='color' else 1)
            w1,s1,w2,s2=lead[0]
            keys[i]['r'],keys[i+1]['l']=[[s1*way/seconds,min(100,w1*100)]],[[s2*way/seconds,min(100,w2*100)]]
        if kind=='color' and not self.close(keys,curves,still,maker):return self.sample(path,axes,maker,one,curves)
        for k in keys:k['v']=one(k['v'])
        return {'v':one(now),'k':keys}

    def close(self,keys,curves,still,maker):
        """AE blends display colors, Blender linear ones. Say whether that can be seen."""
        for a,b in zip(keys,keys[1:]):
            if a['r']=='hold':continue
            x=(a['t']+b['t'])/2*self.fps+self.start
            mid=[maker(k)(fc.evaluate(x) if fc else v) for k,(fc,v) in enumerate(zip(curves,still))]
            way=[(m-p)/(q-p) for m,p,q in zip(mid,a['v'],b['v']) if abs(q-p)>.02]
            # Only the path of the color counts, not its timing: a straight line in display values.
            if way and max(way)-min(way)>.35:return False
        return True

    def sample(self,path,axes,maker,one,curves):
        """Frame by frame: drivers, other interpolations, and components that move apart."""
        self.baked=True
        rows=[]
        scene=bpy.context.scene
        old,sub=scene.frame_current,scene.frame_subframe
        ident=path.rpartition('.inputs.')[2].partition('.')[0]
        try:
            for x in range(self.start,self.end+1):
                if curves:
                    value=T.holder(self.mod,ident).value
                    now=[fc.evaluate(x) if fc else (value[a] if hasattr(value,'__len__') else value) for fc,a in zip(curves,axes)]
                else:
                    scene.frame_set(x)
                    value=T.holder(self.mod,ident).value
                    now=[value[a] if hasattr(value,'__len__') else value for a in axes]
                rows.append((self.time(x),[maker(k)(v) for k,v in enumerate(now)]))
        finally:
            if not curves:scene.frame_set(old,subframe=sub)
        rows=_thin(rows,1e-4*max(1,*(abs(x) for _,v in rows for x in v))) if len(rows)>1 else rows
        if len(rows)==2 and rows[0][1]==rows[1][1]:rows=rows[:1]
        if len(rows)==1:return {'v':one(rows[0][1])}
        return {'v':one(rows[0][1]),'k':[dict(t=t,v=one(v),l=None,r=None) for t,v in rows]}


def _shader_color(mat):
    """The plain color of a material, in display values."""
    if not mat:return [display(.8)]*3
    out=list(mat.diffuse_color[:3])
    tree=mat.node_tree
    for n in tree.nodes if tree else ():
        if not n.type.startswith(('BSDF_','EMISSION')) or n.type=='BSDF_TRANSPARENT':continue
        socket=n.inputs.get('Base Color') or n.inputs.get('Color')
        glow=n.inputs.get('Emission Color')
        if glow and n.inputs['Emission Strength'].default_value>0 and max(socket.default_value[:3])<1e-4:socket=glow
        if not socket:continue
        while socket.is_linked:
            before=socket.links[0].from_node
            if before.type=='GROUP' and before.node_tree and before.node_tree.name.startswith('PM · 文字颜色'):socket=before.inputs[0]
            elif before.type=='RGB':
                socket=before.outputs[0]
                break
            else:return [max(0,min(1,display(c))) for c in out]
        out=list(socket.default_value[:3])
        break
    return [max(0,min(1,display(c))) for c in out]

def _baseline(ob):
    """Where the first baseline starts, seen from the object's origin."""
    cu=ob.data
    made=[]
    try:
        corner=[]
        for plain in (True,False):
            new=cu.copy()
            twin=bpy.data.objects.new('pk',new)
            made.append((twin,new))
            new.extrude=new.bevel_depth=new.offset=0
            if plain:
                new.align_y='TOP_BASELINE'
                new.offset_x=new.offset_y=0
                new.text_boxes[0].x=new.text_boxes[0].y=0
            bpy.context.scene.collection.objects.link(twin)
        bpy.context.view_layer.update()
        graph=bpy.context.evaluated_depsgraph_get()
        for twin,_ in made:
            e=twin.evaluated_get(graph)
            corner.append((min(c[0] for c in e.bound_box),max(c[1] for c in e.bound_box)))
        return corner[1][0]-corner[0][0],corner[1][1]-corner[0][1]
    finally:
        for twin,new in made:
            bpy.data.objects.remove(twin)
            bpy.data.curves.remove(new)

def supported(ob):
    """A text whose animation can go to AE as a real text layer."""
    mod=T.modifier(ob)
    return bool(mod and mod.show_viewport and ob.data.body.strip() and not any(m.show_viewport and m!=mod for m in ob.modifiers))

def export(ob,start,end,fps,warnings=None):
    """Everything After Effects needs to build this text layer. Times are seconds after `start`."""
    warnings=[] if warnings is None else warnings
    mod=T.modifier(ob)
    T.sync(ob,mod)
    spec=T.spec_of(mod.node_group)
    cu=ob.data
    name,ratio=_font(cu.font)
    kept=cu.get('_pm_ae_font')
    if kept:
        was,path=json.loads(kept)
        if path==_file(cu.font):name=was
    if not name:warnings.append(ob.name+'：没有字体文件，AE 里使用默认字体')
    size=cu.size/ratio/UNIT
    fit=1.
    if size>LIMIT:fit=LIMIT/size
    out=_Out(ob,mod,fps,start,end,fit)
    size*=fit
    x,y=_baseline(ob)
    box=cu.text_boxes[0]
    doc=dict(font=name,size=size,color=_shader_color(ob.material_slots[0].material if ob.material_slots else None),
             tracking=(cu.space_character-1)*ratio*500,leading=cu.space_line*ratio*size,
             align={'CENTER':'CENTER','RIGHT':'RIGHT','JUSTIFY':'JUSTIFY','FLUSH':'FLUSH'}.get(cu.align_x,'LEFT'),
             origin=[x/UNIT*fit,-y/UNIT*fit])
    kern=spec.get('kern') or {}
    doc['kern']=dict(auto=bool(kern.get('auto')))
    if kern.get('set') and kern.get('for')==cu.body:
        from . import text_kern
        doc['kern']['each']=[round(v*1000) for i,v in enumerate(text_kern.of(kern,_file(cu.font),cu.body)) if i not in uncut(cu,cu.body)[1]]
    if box.width>0:doc['box']=[box.width/UNIT*fit,max(box.height/UNIT*fit,size*1.3*max(2,len(cu.body)*size/max(1,box.width/UNIT*fit)+cu.body.count('\n')+2))]
    if abs(cu.shear)>.01:doc['italic']=True
    if cu.extrude or cu.bevel_depth:warnings.append(ob.name+'：文字厚度不带到 AE')
    runs=[]
    if len(ob.material_slots)>1:
        for i,f in enumerate(cu.body_format[:len(cu.body)]):
            if cu.body[i]=='\n':continue
            if not runs or runs[-1][2]!=f.material_index:runs.append([i,i+1,f.material_index])
            else:runs[-1][1]=i+1
        extra=uncut(cu,cu.body)[1]
        runs=[[a-sum(e<a for e in extra),b-sum(e<b for e in extra),k] for a,b,k in runs]
        doc['runs']=[[a,b,_shader_color(ob.material_slots[min(k,len(ob.material_slots)-1)].material)] for a,b,k in runs]
    more=spec['more']
    width=T.holder(mod,more['stroke']).value
    if width>0:
        doc['stroke']=dict(width=width/UNIT*fit,color=[display(c) for c in T.holder(mod,more['stroke_color']).value[:3]],
                           over=T.holder(mod,more['order']).value==ORDER[1])
        if T.value_path(mod,more['stroke']) in out.curves or T.value_path(mod,more['stroke_color']) in out.curves:
            warnings.append(ob.name+'：更多选项里的描边动画按当前值传输，请改用描边宽度 / 描边颜色属性')
    animators=[]
    deep=False
    for a in spec['animators']:
        props=[]
        for match,rule in PROPS.items():
            ident=a['props'].get(rule[0])
            if not ident:continue
            value=out.take(ident,rule)
            if match in ('ADBE Text Rotation X','ADBE Text Rotation Y'):
                if not value.get('k') and abs(value['v'])<1e-6:continue
                deep=True
            if match in ('ADBE Text Anchor Point 3D','ADBE Text Position 3D') and any(abs(v[2])>1e-5 for v in [value['v'],*(k['v'] for k in value.get('k') or [])]):deep=True
            props.append([match,value])
        props+=a.get('extra') or []
        chosen=[]
        for s in a['selectors']:
            kind,table=KINDS[s['kind']]
            # Off-duty percent or index values are hidden in AE and refuse to be written.
            rows=[[match,out.take(s['props'][rule[0]],rule)] for match,rule in table.items()]
            if s['kind']=='range':
                index=dict(rows)['ADBE Text Range Units']['v']==2
                rows=[r for r in rows if ('Index' in r[0])==index or not ('Index' in r[0] or 'Percent' in r[0])]
            row=dict(kind=kind,name=s['name'],on=s.get('on',True),props=rows)
            if s['kind']=='expression':
                from . import text_expr
                row['code']=s.get('code') or text_expr.DEFAULT
            chosen.append(row)
        animators.append(dict(name=a['name'],on=a.get('on',True),props=props,selectors=chosen))
    result=dict(version=VERSION,doc=doc,animators=animators,fit=1/fit)
    if deep:result['deep']=True
    result['more']=[['ADBE Text Anchor Point Option',out.take(more['group'],MORE['ADBE Text Anchor Point Option'])]]
    pair=[out.take(more[k],(k,None,1)) for k in ('group_x','group_y')]
    if any(p.get('k') for p in pair):
        times=sorted({k['t'] for p in pair for k in p.get('k') or []})
        if all(not p.get('k') or [k['t'] for k in p['k']]==times for p in pair):
            get=lambda p,i:p['k'][i] if p.get('k') else dict(v=p['v'],l=None,r=None)
            keys=[]
            for i,t in enumerate(times):
                both=[get(p,i) for p in pair]
                row=dict(t=t,v=[b['v'] for b in both])
                for s in 'lr':
                    sides=[b[s] for b in both]
                    row[s]='hold' if 'hold' in sides else [(x or [[0,33.333]])[0] for x in sides] if any(sides) else None
                keys.append(row)
            result['more'].append(['ADBE Text Anchor Point Align',{'v':[p['v'] for p in pair],'k':keys}])
        else:
            result['more'].append(['ADBE Text Anchor Point Align',{'v':[p['v'] for p in pair]}])
            warnings.append(ob.name+'：分组对齐的两个方向关键帧时间不同，按当前值传输')
    else:result['more'].append(['ADBE Text Anchor Point Align',{'v':[p['v'] for p in pair]}])
    texts=[uncut(cu,T.holder(mod,i).value or '')[0] for i in spec['texts']]
    curve=out.curves.get(T.value_path(mod,spec['text']['text']),{}).get(0)
    if curve and len(texts)>=1:
        result['source']=[dict(t=out.time(k.co.x),text=texts[max(0,min(len(texts)-1,round(k.co.y)))]) for k in curve.keyframe_points]
    else:result['source']=[dict(text=uncut(cu,cu.body)[0])]
    guide=T.holder(mod,spec['path']['path']).value
    if guide and guide.type=='CURVE' and guide.data.splines:
        result['path']=_mask(ob,guide,fit,(x,y),warnings)
        if result['path']:result['path']['props']=[[match,out.take(spec['path'][rule[0]],rule)] for match,rule in PATH.items()]
        else:result.pop('path')
    if out.baked:warnings.append(ob.name+'：部分曲线 AE 没有对应的写法，已按逐帧关键帧传输')
    return result

def _mask(ob,guide,fit,origin,warnings):
    """The curve under the text as an AE mask path, in the layer's own pixels."""
    if len(guide.data.splines)>1:warnings.append(ob.name+'：路径有多条曲线，只用第一条')
    if guide.animation_data and guide.animation_data.action or guide.data.animation_data or guide.data.shape_keys:
        warnings.append(ob.name+'：路径本身的动画只保留当前帧')
    m=ob.matrix_world.inverted()@guide.matrix_world
    from mathutils import Vector
    def to(p):
        v=m@Vector(p[:3])
        return [v.x/UNIT*fit,-v.y/UNIT*fit]
    sp=guide.data.splines[0]
    pts=[]
    if sp.type=='BEZIER':
        for p in sp.bezier_points:
            v,a,b=to(p.co),to(p.handle_left),to(p.handle_right)
            pts.append([v,[a[0]-v[0],a[1]-v[1]],[b[0]-v[0],b[1]-v[1]]])
    else:
        rows=[p.co for p in sp.points]
        if sp.type=='NURBS':
            # Follow what is drawn: AE has no NURBS.
            twin=guide.evaluated_get(bpy.context.evaluated_depsgraph_get())
            mesh=twin.to_mesh()
            rows=[v.co.copy() for v in mesh.vertices]
            twin.to_mesh_clear()
        pts=[[to(p),[0,0],[0,0]] for p in rows]
    if len(pts)<2:return None
    return dict(points=pts,closed=sp.use_cyclic_u)
