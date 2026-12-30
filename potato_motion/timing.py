"""Change a composition's frame rate and keep every moment at the same second.

Blender stores frame numbers. New frame = start + (old - start) * ratio, for everything a
composition plays, including nested compositions, which run on their parent's clock."""
import bpy, math, re
from collections import defaultdict
from contextlib import ExitStack
import numpy as np
from . import workarea

LAST=1048573
NUM=r'-?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?'
MEDIA={'MOVIE','SEQUENCE'}
SIMULATED={'CLOTH','SOFT_BODY','FLUID','DYNAMIC_PAINT','PARTICLE_SYSTEM','MESH_CACHE',
           'GREASE_PENCIL_TIME','GREASE_PENCIL_BUILD'}


def whole(x):return math.floor(x+.5+1e-6)


class Clock:
    def __init__(self,start,ratio):self.s,self.r=start,ratio
    def at(self,x):return self.s+(x-self.s)*self.r
    def frame(self,x):return whole(self.at(x))
    def span(self,a,b):
        # The last frame lasts until the next one begins.
        first=self.frame(a)
        return first,max(first,self.frame(b+1)-1)
    @property
    def back(self):return 1/self.r,self.s-self.s/self.r


def rate(scene):return scene.render.fps/scene.render.fps_base


def shorten(names):
    names=list(dict.fromkeys(names))
    return '、'.join(names[:3])+(f' 等 {len(names)} 项' if len(names)>3 else '')


# --- What a composition plays -------------------------------------------------

def dependencies():
    uses=defaultdict(list)
    for block,users in bpy.data.user_map().items():
        for user in users:uses[user].append(block)
    return uses

SKIP=(bpy.types.Action,bpy.types.WindowManager,bpy.types.Screen,bpy.types.WorkSpace,bpy.types.Text,
      bpy.types.Library,bpy.types.Brush)

def closure(scene,uses):
    from .compositions import root
    homes={col:s for s in bpy.data.scenes if (col:=root(s))}
    found={scene:None}
    scenes=[scene]
    pending=[scene]
    while pending:
        block=pending.pop()
        near=list(uses.get(block,()))
        if isinstance(block,bpy.types.Object) and block.instance_type=='COLLECTION' and block.instance_collection:
            child=homes.get(block.instance_collection)
            if child and child not in scenes:scenes.append(child);near.append(child)
        for item in near:
            if item in found or isinstance(item,SKIP):continue
            if isinstance(item,bpy.types.Scene) and item not in scenes and item!=getattr(block,'background_set',None):continue
            found[item]=None
            pending.append(item)
    return scenes,list(found)

def owners(block):
    yield block
    tree=getattr(block,'node_tree',None)
    if tree and tree.is_embedded_data:yield tree

def strips_of(tracks):
    pending=[st for track in tracks for st in track.strips]
    while pending:
        st=pending.pop()
        yield st
        pending.extend(st.strips)

def slots(block):
    ad=getattr(block,'animation_data',None)
    if not ad:return
    if ad.action and ad.action_slot:yield ad.action,ad.action_slot
    for st in strips_of(ad.nla_tracks):
        if st.action and st.action_slot:yield st.action,st.action_slot

def bags(action):
    for layer in action.layers:
        for strip in layer.strips:
            for bag in getattr(strip,'channelbags',()):yield bag


class Plan:
    """Everything that has to move, and every reason not to start."""
    def __init__(self,scene):
        self.scene=scene
        uses=dependencies()
        self.scenes,self.blocks=closure(scene,uses)
        self.slots={}      # (action, slot handle) -> an owner to look properties up on
        self.errors=[]
        self.notes=[]
        units=set()
        for block in self.blocks:
            for owner in owners(block):
                for action,slot in slots(owner):
                    self.slots.setdefault((action,slot.handle),owner)
                    units.add((action.session_uid,slot.handle))
                if self.moves(owner):units.add(owner.as_pointer())
        self.check()
        self.others=[]
        for other in bpy.data.scenes:
            if other in self.scenes:continue
            _,blocks=closure(other,uses)
            editor=other.sequence_editor
            if (editor and any(getattr(st,'scene',None) in self.scenes for st in editor.strips_all)) or any(
                    owner.as_pointer() in units or any((a.session_uid,slot.handle) in units for a,slot in slots(owner))
                    for block in blocks for owner in owners(block)):
                self.others.append(other.name)

    def moves(self,owner):
        """Frame numbers kept outside of an action."""
        ad=getattr(owner,'animation_data',None)
        if ad and (ad.nla_tracks or any(timed(fc,self.scenes) for fc in ad.drivers)):return True
        if isinstance(owner,bpy.types.Object):
            return bool(owner.pm_span or owner.pm_tags or any(m.type in ('BUILD','WAVE') for m in owner.modifiers))
        return isinstance(owner,bpy.types.GreasePencil)

    def check(self):
        locked,linked,baked,other=[],[],[],[]
        notes=set()
        for block in self.blocks:
            for owner in owners(block):
                ad=getattr(owner,'animation_data',None)
                if ad and ad.use_tweak_mode:other.append(block.name+' · 请先退出 NLA 编辑')
                if (block.library or not block.is_editable) and self.moves(owner):linked.append(block.name)
            if isinstance(block,bpy.types.Object):
                if any(m.type in SIMULATED for m in block.modifiers):notes.add('粒子和模拟')
            elif isinstance(block,(bpy.types.Image,bpy.types.MovieClip)):
                if getattr(block,'source','MOVIE') in MEDIA:notes.add('视频和序列贴图')
            elif isinstance(block,bpy.types.GeometryNodeTree):
                for node in block.nodes:
                    if node.bl_idname=='GeometryNodeSimulationInput':notes.add('粒子和模拟')
                    if node.bl_idname=='GeometryNodeInputSceneTime' and node.outputs[1].is_linked:notes.add('几何节点里的帧号')
        for (action,handle),owner in self.slots.items():
            if action.library or not action.is_editable:
                linked.append(action.name)
                continue
            for bag in bags(action):
                if bag.slot_handle!=handle:continue
                for fc in bag.fcurves:
                    name=owner_name(owner)+' · '+fc.data_path
                    if fc.lock or (fc.group and fc.group.lock):locked.append(name)
                    if len(fc.sampled_points):baked.append(name)
                    for mod in fc.modifiers:
                        if mod.type=='STEPPED' and mod.use_restricted_range:other.append(name+' · 步进修改器限制了范围')
                        if mod.type=='SMOOTH':notes.add('平滑修改器（有轻微误差）')
                        if mod.type=='NOISE' and mod.use_legacy_noise:notes.add('旧版噪波修改器（有轻微误差）')
        for s in self.scenes:
            if s.library or not s.is_editable:linked.append(s.name)
            if s.render.frame_map_old!=s.render.frame_map_new:other.append(s.name+' · 请先关闭时间伸缩')
            if s.rigidbody_world:notes.add('粒子和模拟')
            editor=s.sequence_editor
            for st in editor.strips_all if editor else ():
                if st.type in ('SCENE','CLIP') or st.type=='IMAGE' and len(st.elements)>1:notes.add('序列里的场景和图片序列')
        for title,names in (('动画曲线已锁定，请先解锁：',locked),('链接的数据不能修改：',linked),
                            ('请先把采样曲线转为关键帧：',baked),('',other)):
            if names:self.errors.append(title+shorten(names))
        self.notes=sorted(notes)


def owner_name(owner):
    return getattr(owner.id_data,'name','') if owner.is_embedded_data else owner.name


# --- Drivers reading the clock ------------------------------------------------

def number(v):return format(v,'.12g')

def linear(a,b):
    """Shortest text for frame*a+b, always readable by itself."""
    n=1/a
    text='frame' if abs(n-1)<1e-7 else 'frame/'+number(n)
    if abs(b)<1e-7:return text if text=='frame' else '('+text+')'
    return '('+text+format(b,'+.12g')+')'

CLOCK=re.compile(r'\(frame/('+NUM+r')([+-]'+NUM.lstrip('-?')+r')?\)|\(frame([+-]'+NUM.lstrip('-?')+r')\)|(?<![\w.])frame(?!\w)')

def reclock(text,clock):
    """Make a formula written for old frame numbers give the same result on new ones."""
    a,b=clock.back
    def swap(m):
        scale=1/float(m[1]) if m[1] else 1.
        shift=float(m[2] or m[3] or 0)
        return linear(scale*a,scale*b+shift)
    return CLOCK.sub(swap,text)

WRAP=re.compile(r'\(\((.*)\)\*('+NUM+r')([+-]'+NUM.lstrip('-?')+r')\)')

def balanced(text):
    depth=0
    for c in text:
        depth+=(c=='(')-(c==')')
        if depth<0:return False
    return not depth

def rewrap(text,clock):
    """A sampler answers with a frame number, so its result moves as well."""
    m=WRAP.fullmatch(text)
    inner,scale,shift=(m[1],float(m[2]),float(m[3])) if m and balanced(m[1]) else (text,1.,0.)
    scale,shift=scale*clock.r,shift*clock.r+clock.s-clock.s*clock.r
    if abs(scale-1)<1e-9 and abs(shift)<1e-6:return inner
    return f'(({inner})*{number(scale)}{shift:+.12g})'

NOW={'frame_current','frame_current_final','frame_float'}

def clock_variables(fc,scenes):
    for v in fc.driver.variables:
        if v.type not in ('SINGLE_PROP','CONTEXT_PROP'):continue
        t=v.targets[0]
        if v.type=='SINGLE_PROP' and t.id not in scenes:continue
        if t.data_path in NOW or (t.data_path in ('render.fps','render.fps_base') and not v.name.startswith('pmx_')):
            yield v.name,t.data_path

def sampler(fc):
    return isinstance(fc.id_data,bpy.types.Object) and '_pm_sampler' in fc.id_data

def timed(fc,scenes):
    if fc.driver.type!='SCRIPTED':return sampler(fc)
    names={v.name for v in fc.driver.variables}
    return (sampler(fc) or ('frame' not in names and re.search(r'(?<![\w.])frame(?!\w)',fc.driver.expression) is not None)
            or any(True for _ in clock_variables(fc,scenes)))

def formula(fc,clock,scenes,rates):
    text=fc.driver.expression
    names={v.name for v in fc.driver.variables}
    if 'frame' not in names:text=reclock(text,clock)
    a,b=clock.back
    for name,path in clock_variables(fc,scenes):
        if path in NOW:put=f'({name}*{number(a)}{b:+.12g})'
        else:
            k=rates[path]
            put=name if abs(k-1)<1e-9 else f'({name}*{number(k)})'
        # Undo an earlier conversion of the same variable before adding this one.
        old=re.compile(r'\('+re.escape(name)+r'\*('+NUM+r')([+-]'+NUM.lstrip('-?')+r')?\)')
        m=old.search(text)
        if m:
            k,shift=float(m[1]),float(m[2] or 0)
            if path in NOW:ka,kb=k*a,k*b+shift
            else:ka,kb=k*rates[path],shift
            put=name if abs(ka-1)<1e-7 and abs(kb)<1e-7 else f'({name}*{number(ka)}'+(f'{kb:+.12g}' if abs(kb)>1e-7 else '')+')'
            text=old.sub(lambda _:put,text)
        else:text=re.sub(r'(?<![\w.])'+re.escape(name)+r'(?!\w)',lambda _:put,text)
    return rewrap(text,clock) if sampler(fc) else text


# --- Writing, with a way back -------------------------------------------------

def assign(undo,ob,name,value):
    old=getattr(ob,name)
    undo.callback(setattr,ob,name,old)
    setattr(ob,name,value)

def pair(undo,ob,first,last,a,b):
    """Two ends that may not cross while they move."""
    old=getattr(ob,first),getattr(ob,last)
    def write(x,y):
        setattr(ob,last,y);setattr(ob,first,x);setattr(ob,last,y)
    undo.callback(write,*old)
    write(a,b)

def discrete(owner,fc):
    """On/off, whole-number and enum properties can only change on a frame."""
    try:
        value=owner.path_resolve(fc.data_path)
        if hasattr(value,'__len__') and not isinstance(value,str):value=value[fc.array_index]
    except (ValueError,IndexError,KeyError,TypeError):return False
    return isinstance(value,(bool,int,str))

def landing(x,snap,clock):
    """New times, and which keys survive. The later state wins on one frame."""
    new=clock.s+(x-clock.s)*clock.r
    n=len(x)
    if not snap.any():return new,np.ones(n,bool)
    out=new.copy()
    fixed=np.zeros(n,bool)
    for i in np.flatnonzero(snap):
        t=whole(new[i])
        # Rounding must not jump over a neighbour that keeps its exact time.
        if i and not snap[i-1] and t<=new[i-1]+1e-3:continue
        if i+1<n and not snap[i+1] and t>=new[i+1]-1e-3:continue
        out[i]=t
        fixed[i]=True
    keep=np.ones(n,bool)
    for i in range(n-1):
        if fixed[i] and out[i+1]<=out[i]+1e-3:keep[i]=False
    return out,keep

def rebuild(fc,rows):
    from . import write_key
    keys=fc.keyframe_points
    keys.clear()
    keys.add(len(rows))
    for k,row in zip(keys,rows):write_key(k,row,row[0][0])
    fc.update()
    for k,row in zip(keys,rows):k.handle_left,k.handle_right=row[1],row[2]

def write_points(fc,data):
    for name,values in data.items():fc.keyframe_points.foreach_set(name,values)
    fc.update()

def curve(undo,fc,clock,stepped=False,fixed=None):
    from . import key_data
    keys=fc.keyframe_points
    n=len(keys)
    if n:
        data={name:np.empty(n*2,np.float32) for name in ('co','handle_left','handle_right')}
        data['period']=np.empty(n,np.float32)  # Elastic easing counts frames too.
        for name,values in data.items():keys.foreach_get(name,values)
        points={name:values.astype(np.float64).reshape(n,-1) for name,values in data.items()}
        x=points['co'][:,0].copy()
        if fixed is not None:new,keep=np.array(fixed,float),np.ones(n,bool)
        else:
            snap=np.ones(n,bool) if stepped else np.array([k.interpolation=='CONSTANT' for k in keys])
            new,keep=landing(x,snap,clock)
        if new[0]<-LAST or new[-1]>LAST:raise ValueError('换算后超出了可用的帧范围')
        if keep.all():undo.callback(write_points,fc,data)
        else:undo.callback(rebuild,fc,[key_data(k) for k in keys])
        for name in ('handle_left','handle_right'):points[name][:,0]=new+(points[name][:,0]-x)*clock.r
        points['co'][:,0]=new
        points['period']*=clock.r
        for i in np.flatnonzero(~keep)[::-1]:keys.remove(keys[int(i)],fast=True)
        write_points(fc,{name:values[keep].astype(np.float32).ravel() for name,values in points.items()})
    from . import extras
    for mod in extras(fc):modifier(undo,mod,clock)

def modifier(undo,mod,clock):
    a,b=clock.back
    r=clock.r
    kind=mod.type
    pair(undo,mod,'frame_start','frame_end',clock.at(mod.frame_start),clock.at(mod.frame_end))
    if kind!='STEPPED':
        for name in ('blend_in','blend_out'):assign(undo,mod,name,getattr(mod,name)*r)
    if kind=='NOISE':
        assign(undo,mod,'offset',clock.at(mod.offset))
        if mod.use_legacy_noise:assign(undo,mod,'phase',mod.phase*r)
        assign(undo,mod,'scale',mod.scale*r)
    elif kind=='STEPPED':
        assign(undo,mod,'frame_offset',clock.at(mod.frame_offset))
        assign(undo,mod,'frame_step',mod.frame_step*r)
    elif kind=='LIMITS':pair(undo,mod,'min_x','max_x',clock.at(mod.min_x),clock.at(mod.max_x))
    elif kind=='ENVELOPE':
        for p in sorted(mod.control_points,key=lambda p:p.frame,reverse=r>1):assign(undo,p,'frame',clock.at(p.frame))
    elif kind=='SMOOTH':
        assign(undo,mod,'sigma',mod.sigma*r)
        assign(undo,mod,'filter_width',max(1,whole(mod.filter_width*r)))
    elif kind=='FNGENERATOR':
        assign(undo,mod,'phase_offset',mod.phase_offset+mod.phase_multiplier*b)
        assign(undo,mod,'phase_multiplier',mod.phase_multiplier*a)
    elif kind=='GENERATOR':
        old=list(mod.coefficients)
        if mod.mode=='POLYNOMIAL':
            new=np.zeros(1)
            for c in reversed(old):new=np.polynomial.polynomial.polyadd(np.polynomial.polynomial.polymul(new,[b,a]),[c])
            new=[*new,*[0.]*len(old)][:len(old)]
        else:
            new=old[:]
            for i in range(0,len(old)-1,2):new[i],new[i+1]=old[i]*a,old[i]*b+old[i+1]
        undo.callback(setattr,mod,'coefficients',old)
        mod.coefficients=[float(v) for v in new]

def nla(undo,st,clock):
    names=('action_frame_start','action_frame_end') if st.action else ()
    edge=[(name,getattr(st,name)) for name in ('frame_start_raw','frame_end_raw','scale','repeat','blend_in','blend_out')]
    old=[(name,getattr(st,name)) for name in names]
    target=dict(edge)
    for name in ('frame_start_raw','frame_end_raw'):target[name]=clock.at(target[name])
    for name in ('blend_in','blend_out'):target[name]*=clock.r
    def write(rows):
        for name,value in rows:setattr(st,name,value)
    undo.callback(write,[*old[::-1],*old,*edge])
    ends=[(name,clock.at(value)) for name,value in old]
    write([*ends[::-1],*ends,*target.items()])
    for fc in st.fcurves:
        curve(undo,fc,clock)
        if fc.data_path=='strip_time':
            for k in fc.keyframe_points:
                for name in ('co','handle_left','handle_right'):
                    p=getattr(k,name)
                    undo.callback(setattr,k,name,tuple(p))
                    setattr(k,name,(p[0],clock.at(p[1])))
            fc.update()
    if any(abs(getattr(st,name)-value)>.01*max(1,clock.r) for name,value in target.items()):
        raise ValueError('NLA 片段无法换算：'+st.name)

def drawings(undo,layer,clock):
    frames=layer.frames
    old=[f.frame_number for f in frames]
    new=[clock.frame(f) for f in old]
    if len(set(new))!=len(new):raise ValueError('换算后手绘帧会重叠，请用更高的帧率：'+layer.name)
    def order(rows):
        right=sorted((r for r in rows if r[1]>r[0]),reverse=True)
        return right+sorted(r for r in rows if r[1]<r[0])
    def write(rows):
        for a,b in order(rows):frames.move(a,b)
    undo.callback(write,list(zip(new,old)))
    write(list(zip(old,new)))

def sequence(undo,scene,clock,before):
    """Blender has already resized sound for the new rate. Only put strips back in time."""
    rows=[r for r in before if not getattr(r[0],'input_count',0)]
    def place(rows):
        def move(row):
            st,left,right,_,cut=row
            if abs(st.left_handle-left)>.01:st.content_start+=left-st.left_handle
            # An uncut sound ends where Blender says the file ends.
            if st.right_handle!=right and (cut or abs(st.right_handle-right)>1.01):st.right_handle=right
        ahead=[r for r in rows if r[1]>=r[0].left_handle]
        for row in sorted(ahead,key=lambda r:r[1],reverse=True):move(row)
        for row in sorted((r for r in rows if r not in ahead),key=lambda r:r[1]):move(row)
        for st,_,_,channel,_ in rows:
            if st.channel!=channel:st.channel=channel
    want=[(st,clock.frame(left),clock.frame(right),channel,cut) for st,left,right,channel,cut in rows]
    undo.callback(place,rows)
    # Contents of a meta strip first; it takes its length from them.
    inner={child for st,*_ in rows if st.type=='META' for child in st.strips}
    place([r for r in want if r[0] in inner])
    place([r for r in want if r[0] not in inner])
    for st,left,right,channel,_ in want:
        if abs(st.left_handle-left)>1.01 or abs(st.right_handle-right)>1.01 or st.channel!=channel:
            raise ValueError('序列片段无法换算：'+st.name)

def handles(scene):
    editor=scene.sequence_editor
    return [(st,st.left_handle,st.right_handle,st.channel,st.type not in ('SOUND','MOVIE') or st.content_end-st.right_handle>.5)
            for st in editor.strips_all] if editor else []

def set_rate(render,fps):
    render.fps=max(1,round(fps))
    render.fps_base=render.fps/fps


def preview(scene,fps):
    """Old and new length for the settings dialog."""
    a,b=workarea.comp(scene)
    n=b-a+1
    first,last=Clock(a,fps/rate(scene)).span(a,b)
    return n,last-first+1,n/rate(scene)


def convert(plan,fps,start=None,end=None):
    """All or nothing. Explicit start and end come from the dialog."""
    if plan.errors:raise ValueError(plan.errors[0])
    scene=plan.scene
    base=rate(scene)
    old={s:(s.render.fps,s.render.fps_base) for s in plan.scenes}
    with ExitStack() as undo:
        undo.callback(settle,plan,scene.frame_current,scene.frame_subframe)
        order={s:handles(s) for s in plan.scenes}
        for s in plan.scenes:
            def back(s=s):s.render.fps,s.render.fps_base=old[s]
            undo.callback(back)
            set_rate(s.render,fps if abs(rate(s)-base)<1e-4 else rate(s)*fps/base)
        # The stored rate decides, not the rounded number in the dialog.
        clock=Clock(workarea.comp(scene)[0],rate(scene)/base)
        rates={path:old[scene][i]/getattr(scene.render,name) for i,(path,name) in
               enumerate((('render.fps','fps'),('render.fps_base','fps_base')))}
        for s in plan.scenes:timeline(undo,s,clock,s==scene,start,end)
        trimmed={}
        for block in plan.blocks:
            if isinstance(block,bpy.types.Object):trimmed.update(layer(undo,block,clock))
            elif isinstance(block,bpy.types.GreasePencil):
                for item in block.layers:drawings(undo,item,clock)
            for owner in owners(block):
                ad=getattr(owner,'animation_data',None)
                if not ad:continue
                for fc in ad.drivers:
                    if not timed(fc,plan.scenes):continue
                    if sampler(fc):curve(undo,fc,clock)
                    if fc.driver.type!='SCRIPTED':continue
                    text=formula(fc,clock,plan.scenes,rates)
                    if len(text)>255:raise ValueError('表达式太长，无法换算：'+owner_name(owner))
                    assign(undo,fc.driver,'expression',text)
                    if fc.driver.expression!=text:raise ValueError('表达式无法换算：'+owner_name(owner))
                for st in strips_of(ad.nla_tracks):nla(undo,st,clock)
        done=set()
        for (action,handle),owner in plan.slots.items():
            for bag in bags(action):
                if bag.slot_handle!=handle:continue
                for fc in bag.fcurves:
                    curve(undo,fc,clock,discrete(owner,fc),trimmed.get((owner,fc.data_path)))
            if action in done:continue
            done.add(action)
            if action.use_frame_range:pair(undo,action,'frame_start','frame_end',clock.at(action.frame_start),clock.at(action.frame_end))
            for marker in action.pose_markers:assign(undo,marker,'frame',clock.frame(marker.frame))
        for block in plan.blocks:
            if isinstance(block,bpy.types.Object):
                for con in block.constraints:
                    if con.type=='ACTION' and con.action in done:
                        pair(undo,con,'frame_start','frame_end',clock.frame(con.frame_start),clock.frame(con.frame_end))
        for s in plan.scenes:sequence(undo,s,clock,order[s])
        for col in {c for s in plan.scenes for c in s.collection.children_recursive}:
            for tag in col.pm_tags:assign(undo,tag,'frame',clock.frame(tag.frame))
        settle(plan,clock.frame(scene.frame_current_final))
        undo.pop_all()
    return clock

def layer(undo,ob,clock):
    """In and out points, layer markers and modifiers that count frames."""
    from . import VIS,CLIPS,clips,motion_tools,curves
    tracks={}
    for tag in ob.pm_tags:assign(undo,tag,'frame',clock.frame(tag.frame))
    if ob.pm_span:
        a,b=ob.pm_in,ob.pm_out
        first,last=clock.span(a,b)
        for fc in curves(ob):
            if fc.data_path in VIS and [k.co.x for k in fc.keyframe_points]==[a-1,a,b+1]:
                tracks[ob,fc.data_path]=(first-1,first,last+1)
            if fc.data_path in VIS:
                for mod in clips(fc):
                    if mod.name==CLIPS[0]:assign(undo,mod,'frame_end',first-1/256)
                    else:assign(undo,mod,'frame_start',last+1)
        assign(undo,ob,'pm_in',first)
        assign(undo,ob,'pm_out',last)
        if motion_tools.SOURCE in ob:
            saved=list(ob[motion_tools.SOURCE])
            undo.callback(ob.__setitem__,motion_tools.SOURCE,saved)
            ob[motion_tools.SOURCE]=clock.span(*saved)
    for mod in ob.modifiers:
        if mod.type=='BUILD':
            assign(undo,mod,'frame_start',clock.at(mod.frame_start))
            assign(undo,mod,'frame_duration',mod.frame_duration*clock.r)
        elif mod.type=='WAVE':
            assign(undo,mod,'time_offset',clock.at(mod.time_offset))
            for name in ('lifetime','damping_time'):assign(undo,mod,name,getattr(mod,name)*clock.r)
            assign(undo,mod,'speed',mod.speed/clock.r)
    return tracks

def timeline(undo,s,clock,main,start,end):
    for marker in s.timeline_markers:assign(undo,marker,'frame',clock.frame(marker.frame))
    work=workarea.stored(s)
    first,last=clock.span(*workarea.comp(s))
    if main:first,last=first if start is None else start,last if end is None else end
    if last>LAST:raise ValueError('换算后超出了可用的帧范围')
    last=max(first,last)
    if work:
        # The work area keeps its place in the retimed composition.
        a,b=clock.span(s.frame_start,s.frame_end)
        undo.callback(s.__setitem__,workarea.COMP,work)
        s[workarea.COMP]=[first,last,a,b]
        first,last=a,b
    pair(undo,s,'frame_start','frame_end',first,last)
    pair(undo,s,'frame_preview_start','frame_preview_end',*((first,last) if work else clock.span(s.frame_preview_start,s.frame_preview_end)))
    if not main:assign(undo,s,'frame_current',clock.frame(s.frame_current))

def settle(plan,frame,subframe=0.):
    for action in {a for a,_ in plan.slots}:action.update_tag()
    for block in plan.blocks:
        if getattr(block,'animation_data',None):block.update_tag()
    plan.scene.frame_set(frame,subframe=subframe)
